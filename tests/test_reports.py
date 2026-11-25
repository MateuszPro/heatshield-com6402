# This file tests the protected summary report using temporary SQLite data.
# Reports must contain only aggregate counts and use one consistent snapshot.
# JSON and CSV share the same fixed metrics without exposing resident details.

import csv
import json
import sqlite3
from datetime import datetime, timedelta
from io import StringIO

import pytest
from sqlalchemy import event

from auth_helpers import staff_headers
from db_helpers import get_db
from backend.heatshield_api.db import get_engine, get_session
from backend.heatshield_api.models import SupportRequest


REQUEST_STATUSES = ("open", "in_progress", "resolved", "cancelled", "unknown")
REQUEST_CATEGORIES = ("cooling_space", "welfare_visit", "practical_assistance", "unknown")
BOOKING_STATUSES = ("active", "cancelled")
TIMESTAMP = "2026-11-22T10:00:00.000Z"


def insert_request(db, *, status="open", category="cooling_space"):
    """Insert fictional resident fields that must never appear in reports."""
    return db.execute(
        "INSERT INTO support_requests "
        "(resident_name, phone_number, town_city, area, category, status, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        ("Private Fictional Resident", "07700 900987", "Private Fictional Town",
         "Private Fictional Area", category, status, TIMESTAMP, TIMESTAMP),
    ).lastrowid


def assert_totals(summary):
    """Every bucket is present and agrees with the independent entity total."""
    requests = summary["requests"]
    bookings = summary["bookings"]
    assert set(requests["by_status"]) == set(REQUEST_STATUSES)
    assert set(requests["by_category"]) == set(REQUEST_CATEGORIES)
    assert set(bookings["by_status"]) == set(BOOKING_STATUSES)
    assert sum(requests["by_status"].values()) == requests["total"]
    assert sum(requests["by_category"].values()) == requests["total"]
    assert sum(bookings["by_status"].values()) == bookings["total"]
    assert 0 <= bookings["needs_reassignment"] <= bookings["by_status"]["active"]


def expected_csv_rows(summary):
    """Describe the public CSV order independently of its implementation."""
    requests = summary["requests"]
    bookings = summary["bookings"]
    return [
        ["metric", "category", "count"],
        ["requests", "total", str(requests["total"])],
        *[["requests.by_status", key, str(requests["by_status"][key])]
          for key in REQUEST_STATUSES],
        *[["requests.by_category", key, str(requests["by_category"][key])]
          for key in REQUEST_CATEGORIES],
        ["bookings", "total", str(bookings["total"])],
        *[["bookings.by_status", key, str(bookings["by_status"][key])]
          for key in BOOKING_STATUSES],
        ["bookings", "needs_reassignment", str(bookings["needs_reassignment"])],
    ]


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer malformed"}])
def test_report_requires_authentication(client, headers):
    """Reject missing or invalid credentials before returning any report."""
    response = client.get("/api/reports/summary", headers=headers)
    assert response.status_code == 401
    assert response.get_json()["error"]["code"] == "unauthenticated"


@pytest.mark.parametrize(
    "permissions",
    [["requests:read"], ["bookings:read"], ["requests:write", "bookings:write"], []],
)
def test_report_requires_both_read_permissions(app, client, permissions):
    """Neither resource's read permission substitutes for the other."""
    response = client.get("/api/reports/summary", headers=staff_headers(app, "fictional-report-reader", permissions))
    assert response.status_code == 403
    assert response.get_json()["error"]["code"] == "forbidden"


@pytest.mark.parametrize("suffix", ["", "?format=json"])
def test_empty_report_includes_all_zero_buckets(app, client, suffix):
    """A user with both read permissions can retrieve an empty JSON summary."""
    response = client.get(
        "/api/reports/summary" + suffix,
        headers=staff_headers(app, "fictional-report-reader", ["requests:read", "bookings:read"]),
    )
    assert response.status_code == 200
    assert response.mimetype == "application/json"
    assert response.headers["Cache-Control"] == "no-store"
    summary = response.get_json()
    assert set(summary) == {"generated_at", "requests", "bookings"}
    assert summary["generated_at"].endswith("Z")
    assert datetime.fromisoformat(summary["generated_at"]).utcoffset() == timedelta(0)
    assert summary["requests"] == {
        "total": 0,
        "by_status": dict.fromkeys(REQUEST_STATUSES, 0),
        "by_category": dict.fromkeys(REQUEST_CATEGORIES, 0),
    }
    assert summary["bookings"] == {
        "total": 0,
        "by_status": dict.fromkeys(BOOKING_STATUSES, 0),
        "needs_reassignment": 0,
    }
    assert_totals(summary)


@pytest.mark.parametrize(
    "query",
    ["format=xml", "format=CSV", "format=", "format=json&format=csv",
     "format=json&format=json", "area=private", "format=csv&extra=1"],
)
def test_bad_report_parameters_use_existing_error_envelope(authorised_client, query):
    """Reject ambiguous or unsupported report requests instead of echoing input."""
    response = authorised_client.get("/api/reports/summary?" + query)
    assert response.status_code == 400
    assert response.get_json()["error"]["code"] == "invalid_request"
    assert response.headers["Cache-Control"] == "no-store"
    assert "private" not in response.get_data(as_text=True)


@pytest.fixture
def populated_report(app):
    """Include every request bucket and multiple historical bookings per request."""
    with app.app_context():
        db = get_db()
        db.execute("INSERT INTO cooling_centres (id, name, capacity, is_open) VALUES (1, 'Fictional Centre', 10, 1)")
        first = insert_request(db)
        second = insert_request(db, status="in_progress", category="welfare_visit")
        insert_request(db, status="resolved", category="practical_assistance")
        insert_request(db, status="cancelled")
        # Legacy unexpected values belong in the fixed unknown buckets, never output names.
        db.execute("PRAGMA ignore_check_constraints = ON")
        insert_request(db, status="=PRIVATE_STATUS()", category="Private Legacy Category")
        db.execute("PRAGMA ignore_check_constraints = OFF")
        db.executemany(
            "INSERT INTO bookings "
            "(request_id, centre_id, status, needs_reassignment, created_at, updated_at) "
            "VALUES (?, 1, ?, ?, ?, ?)",
            [(first, "active", 1, TIMESTAMP, TIMESTAMP),
             (first, "cancelled", 1, TIMESTAMP, TIMESTAMP),
             (first, "cancelled", 0, TIMESTAMP, TIMESTAMP),
             (second, "active", 0, TIMESTAMP, TIMESTAMP)],
        )
        db.commit()


def test_report_counts_current_entities_without_join_multiplication(
    authorised_client, populated_report
):
    """Count requests once and count reassignment only for active bookings."""
    response = authorised_client.get("/api/reports/summary")
    assert response.status_code == 200
    summary = response.get_json()
    assert summary["requests"] == {
        "total": 5,
        "by_status": dict.fromkeys(REQUEST_STATUSES, 1),
        "by_category": {"cooling_space": 2, "welfare_visit": 1,
                        "practical_assistance": 1, "unknown": 1},
    }
    assert summary["bookings"] == {
        "total": 4, "by_status": {"active": 2, "cancelled": 2}, "needs_reassignment": 1,
    }
    assert_totals(summary)
    text = response.get_data(as_text=True)
    for private_value in ("Private", "07700", "PRIVATE_STATUS", "request_id", "centre_id"):
        assert private_value not in text


@pytest.mark.parametrize("populated", [False, True])
def test_csv_has_every_metric_and_matches_json_for_unchanged_data(
    authorised_client, populated, request
):
    """Return a deterministic safe download with the same counts as JSON."""
    if populated:
        request.getfixturevalue("populated_report")
    json_response = authorised_client.get("/api/reports/summary")
    csv_response = authorised_client.get("/api/reports/summary?format=csv")
    assert json_response.status_code == csv_response.status_code == 200
    assert csv_response.mimetype == "text/csv"
    assert csv_response.headers["Content-Disposition"] == 'attachment; filename="heatshield-summary.csv"'
    assert csv_response.headers["Cache-Control"] == "no-store"
    rows = list(csv.reader(StringIO(csv_response.get_data(as_text=True))))
    assert rows == expected_csv_rows(json_response.get_json())
    assert len(rows) == 15
    assert all(int(row[2]) >= 0 for row in rows[1:])
    assert "generated_at" not in csv_response.get_data(as_text=True)
    assert "Private" not in csv_response.get_data(as_text=True)
    assert authorised_client.get("/api/reports/summary?format=csv").data == csv_response.data


@pytest.mark.parametrize("format_name", ["json", "csv"])
def test_each_format_uses_one_computed_summary(app, authorised_client, monkeypatch, format_name):
    """Serialization must not perform another set of database reads."""
    from backend.heatshield_api.services import report_service

    calls = []
    original = report_service.ReportService.summary

    def tracked_summary(self):
        result = original(self)
        calls.append(json.loads(json.dumps(result)))
        return result

    monkeypatch.setattr(report_service.ReportService, "summary", tracked_summary)
    response = authorised_client.get("/api/reports/summary?format=" + format_name)
    assert response.status_code == 200
    assert len(calls) == 1
    if format_name == "json":
        assert response.get_json() == calls[0]
    else:
        assert list(csv.reader(StringIO(response.get_data(as_text=True)))) == expected_csv_rows(calls[0])


def test_report_keeps_one_snapshot_when_writer_commits_between_aggregations(
    app, authorised_client, db_path
):
    """A concurrent committed edit must not mix old status with new category/counts."""
    with app.app_context():
        db = get_db()
        db.execute("PRAGMA journal_mode = WAL")
        request_id = insert_request(db)
        db.execute("INSERT INTO cooling_centres (id, name, capacity, is_open) VALUES (1, 'Fictional Centre', 10, 1)")
        db.commit()
        engine = get_engine()
    statements = []
    writer_ran = []
    connection_ids = set()

    def after_execute(connection, cursor, statement, parameters, context, many):
        """Interleave a real writer after the first SELECT establishes the snapshot."""
        raw_connection = connection.connection.dbapi_connection
        connection_ids.add(id(raw_connection))
        statements.append(statement.strip().upper())
        if "FROM SUPPORT_REQUESTS" in statement.upper() and not writer_ran:
            assert raw_connection.in_transaction
            with sqlite3.connect(db_path) as writer:
                connection_ids.add(id(writer))
                writer.execute(
                    "UPDATE support_requests SET status = 'resolved', "
                    "category = 'welfare_visit' WHERE id = ?", (request_id,),
                )
                writer.execute(
                    "INSERT INTO bookings (request_id, centre_id, status, created_at, updated_at) "
                    "VALUES (?, 1, 'cancelled', ?, ?)", (request_id, TIMESTAMP, TIMESTAMP),
                )
            writer_ran.append(True)

    event.listen(engine, "after_cursor_execute", after_execute)
    try:
        response = authorised_client.get("/api/reports/summary")
    finally:
        event.remove(engine, "after_cursor_execute", after_execute)
    assert response.status_code == 200
    assert writer_ran == [True]
    assert len(connection_ids) == 2
    assert statements.count("BEGIN") == 1
    snapshot = response.get_json()
    assert snapshot["requests"]["by_status"]["open"] == 1
    assert snapshot["requests"]["by_status"]["resolved"] == 0
    assert snapshot["requests"]["by_category"]["cooling_space"] == 1
    assert snapshot["requests"]["by_category"]["welfare_visit"] == 0
    assert snapshot["bookings"]["total"] == 0
    assert_totals(snapshot)

    later = authorised_client.get("/api/reports/summary").get_json()
    assert later["requests"]["by_status"]["resolved"] == 1
    assert later["requests"]["by_category"]["welfare_visit"] == 1
    assert later["bookings"]["total"] == 1
    assert_totals(later)


def test_failed_report_read_releases_its_transaction(app):
    """A failed aggregate must not leave the caller's database locked."""
    from backend.heatshield_api.services import report_service

    with app.app_context():
        session = get_session()
        engine = get_engine()

        def fail_read(connection, cursor, statement, parameters, context, many):
            if "FROM BOOKINGS" in statement.upper():
                raise sqlite3.OperationalError("fictional read failure")

        event.listen(engine, "before_cursor_execute", fail_read)
        try:
            with pytest.raises(sqlite3.OperationalError, match="fictional read failure"):
                report_service.ReportService().summary()
        finally:
            event.remove(engine, "before_cursor_execute", fail_read)
        assert not session.in_transaction()
        # A fresh report can immediately acquire and release a read transaction.
        assert report_service.ReportService().summary()["requests"]["total"] == 0


def test_report_does_not_commit_an_existing_transaction(app):
    """The report owns only its own read transaction, never a business write."""
    from backend.heatshield_api.services import report_service

    with app.app_context():
        session = get_session()
        session.begin()
        session.add(SupportRequest(
            resident_name="Private Fictional Resident", phone_number="07700 900987",
            town_city="Private Fictional Town", area="Private Fictional Area",
            category="cooling_space", created_at=TIMESTAMP, updated_at=TIMESTAMP,
        ))
        session.flush()
        with pytest.raises(RuntimeError, match="free connection"):
            report_service.ReportService().summary()
        assert session.in_transaction()
        session.rollback()
        assert report_service.ReportService().summary()["requests"]["total"] == 0
