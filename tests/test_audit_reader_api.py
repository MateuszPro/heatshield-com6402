"""Exercise the protected audit API against isolated SQLite history."""

from contextlib import closing
from datetime import datetime, timedelta, timezone
import logging
import sqlite3

import jwt
import pytest
from flask import g
from sqlalchemy import event
from werkzeug.serving import WSGIRequestHandler

from auth_helpers import staff_headers
from backend.audit_query import parse_audit_query
from backend.heatshield_api.db import get_session, transaction
from backend.heatshield_api.services.audit_service import record_audit_event
from db_helpers import database_state


URL = "/api/audit"
LEGACY_INSERT = """INSERT INTO audit_logs
    (action,entity_type,entity_id,staff_user_id,created_at,before_json,after_json)
    VALUES ('request.status_changed','support_request',1,'7',?, '{"status":"open"}', '{"status":"resolved"}')"""


@pytest.fixture
def viewer(app):
    return staff_headers(app, "7", ["audit:read"])


def check_error(response, status, code):
    assert response.status_code == status
    assert response.json["error"]["code"] == code
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["X-Content-Type-Options"] == "nosniff"


@pytest.mark.parametrize("url", [URL, URL + "/1"])
def test_jwt_and_permission_boundaries(app, client, viewer, auth_headers, url):
    for headers in ({}, {"Authorization": "Bearer invalid"}):
        check_error(client.get(url, headers=headers), 401, "unauthenticated")
    legacy_identity = staff_headers(
        app, "unsupported-private-identifier", ["audit:read"]
    )
    response = client.get(url, headers=legacy_identity)
    check_error(response, 401, "unauthenticated")
    assert b"unsupported-private" not in response.data
    check_error(client.get(url, headers=auth_headers), 403, "forbidden")
    now = datetime.now(timezone.utc)
    claims = {
        "sub": "7",
        "iss": app.config["API_JWT_ISSUER"],
        "aud": app.config["API_JWT_AUDIENCE"],
        "iat": now,
        "exp": now + timedelta(minutes=5),
        "permissions": ["audit:read"],
    }
    for changes, secret in [
        ({"exp": now - timedelta(minutes=1)}, app.config["API_JWT_SECRET"]),
        ({"iss": "other"}, app.config["API_JWT_SECRET"]),
        ({"aud": "other"}, app.config["API_JWT_SECRET"]),
        ({}, "fictional-other-signing-key-for-tests"),
    ]:
        token = jwt.encode({**claims, **changes}, secret, algorithm="HS256")
        check_error(
            client.get(url, headers={"Authorization": "Bearer " + token}),
            401,
            "unauthenticated",
        )
    operational = [
        "requests:read",
        "requests:write",
        "bookings:read",
        "bookings:write",
        "centres:write",
    ]
    for grants in ([], operational):
        check_error(
            client.get(url, headers=staff_headers(app, "7", grants)), 403, "forbidden"
        )
    for path in ("/api/requests", "/api/bookings", "/api/centres"):
        assert client.post(path, headers=viewer, json={}).status_code == 403
    app.config["API_JWT_SECRET"] = None
    check_error(client.get(url, headers=viewer), 503, "auth_unavailable")


def test_empty_missing_and_unsupported_writes_preserve_database(
    client, viewer, db_path
):
    before = database_state(db_path)
    response = client.get(URL, headers=viewer)
    assert response.json == {
        "events": [],
        "pagination": {"page": 1, "page_size": 25, "total": 0},
    }
    assert response.headers["Cache-Control"] == "no-store"
    check_error(client.get(URL + "/1", headers=viewer), 404, "not_found")
    for path in (URL, URL + "/1"):
        for method in ("POST", "PATCH", "DELETE", "PUT"):
            result = client.open(path, method=method, headers=viewer)
            assert (
                result.status_code == 405
                and result.headers["Cache-Control"] == "no-store"
            )
    assert database_state(db_path) == before


@pytest.mark.parametrize(
    "suffix",
    [
        "?unknown_private=1",
        "?action=private",
        "?entity_type=private",
        "?page=-1",
        "?page=0",
        "?page=2147483648",
        "?page_size=101",
        "?page_size=",
        "?page_size=1.0",
        "?entity_id=9223372036854775808",
        "?entity_id=0",
        "?entity_id=-2",
        "?staff_user_id=7%27",
        "?staff_user_id=07",
        "?start_date=2026-02-29",
        "?start_date=2026-02-01&end_date=2026-01-31",
        "?end_date=20260101",
        "?end_date=2026-01-01T00:00:00Z",
        "?entity_id=&entity_id=",
        "?page_size=1&page_size=1",
        "?action=" + "x" * 65,
        "?action=" + "x" * 2049,
        "/-1",
        "/0",
        "/%EF%BC%91",
        "/9223372036854775808",
        "/1?private=1",
    ],
)
def test_invalid_inputs_are_private(client, viewer, suffix):
    response = client.get(URL + suffix, headers=viewer)
    check_error(response, 400, "invalid_request")
    assert b"private" not in response.data and b"xxxx" not in response.data


@pytest.mark.parametrize("query", [None, {"page": 1}, {"page": [1]}, {"end_date": []}])
def test_unexpected_query_shapes_rejected(query):
    with pytest.raises(ValueError):
        parse_audit_query(query)


def test_private_inputs_and_read_failures_are_absent_from_diagnostics(
    app, client, viewer, caplog, monkeypatch
):
    from backend.heatshield_api.routes import audit

    marker = "fictional-private-marker"
    check_error(
        client.get(URL, query_string={"entity_id": marker}, headers=viewer),
        400,
        "invalid_request",
    )
    check_error(client.get(URL + "/" + marker, headers=viewer), 400, "invalid_request")
    unmatched = client.get(URL + "/missing/" + marker, headers=viewer)
    assert (
        unmatched.status_code == 404
        and unmatched.headers["Cache-Control"] == "no-store"
    )

    def fail_read(_query):
        raise ValueError(marker)

    app.config["PROPAGATE_EXCEPTIONS"] = False
    monkeypatch.setattr(audit, "list_events", fail_read)
    response = client.get(URL, headers=viewer)
    check_error(response, 500, "internal_error")
    records = [record for record in caplog.records if record.name == app.logger.name]
    assert {record.route for record in records} == {
        URL,
        URL + "/<event_id>",
        "<unmatched>",
    }
    for value in (marker, viewer["Authorization"].split()[1]):
        assert value not in response.get_data(as_text=True)
        assert all(value not in repr(record.__dict__) for record in records)


def test_werkzeug_access_log_redacts_only_audit_targets(app, caplog):
    handler = object.__new__(WSGIRequestHandler)
    handler.client_address = ("127.0.0.1", 12345)
    handler.command = "GET"
    handler.request_version = "HTTP/1.1"
    marker = "fictional-private-target"
    with caplog.at_level(logging.INFO, logger="werkzeug"):
        for target in ("/api/audit?staff_user_id=", "/api/audit/", "/%61pi/audit?key="):
            handler.path = target + marker
            handler.log_request(404, 100)
        handler.path = "/api/health"
        handler.log_request(200, 10)
    records = [record for record in caplog.records if record.name == "werkzeug"]
    assert [r.getMessage() for r in records[:-1]] == [
        "Audit request /api/audit (HTTP 404)"
    ] * 3
    assert marker not in repr([r.__dict__ for r in records])
    assert "GET /api/health HTTP/1.1" in records[-1].getMessage()


def test_utc_boundaries_invalid_times_and_ties(db_path, client, viewer):
    times = [
        "2024-02-28T23:59:59.999999Z",
        "2024-02-29 01:00:00+01:00",
        "2024-02-29T00:00:00",
        "2024-02-29T23:59:59.999999Z",
        "2024-03-01T00:00:00Z",
        "2024-02-30",
        "2024-02-29",
        "2024-02-29T23:59:59.999998Z",
        "9999-12-31T23:59:59.999999Z",
    ]
    with closing(sqlite3.connect(db_path)) as writer, writer:
        writer.executemany(LEGACY_INSERT, ((value,) for value in times))

    def ids(**query):
        rows = client.get(URL, query_string=query, headers=viewer).json["events"]
        return [row["id"] for row in rows]

    assert ids() == [9, 5, 4, 8, 3, 2, 1, 7, 6]
    assert ids(start_date="2024-02-29", end_date="2024-02-29") == [4, 8, 3, 2]
    assert ids(start_date="2024-03-01") == [9, 5]
    assert ids(end_date="2024-02-28") == [1]
    assert ids(end_date="9999-12-31") == [9, 5, 4, 8, 3, 2, 1]
    assert ids(start_date="9999-12-31", end_date="9999-12-31") == [9]
    assert client.get(URL + "/7", headers=viewer).json["created_at"] is None
    assert (
        client.get(URL + "/2", headers=viewer).json["created_at"]
        == "2024-02-29T00:00:00.000000Z"
    )


def test_non_utf8_or_binary_metadata_and_payload_are_unavailable(
    db_path, client, viewer
):
    with closing(sqlite3.connect(db_path)) as writer, writer:
        writer.execute("""INSERT INTO audit_logs(action,entity_type,entity_id,staff_user_id,created_at,after_json)
                       VALUES ('request.updated','support_request', CAST(x'FFFF' AS TEXT), x'37', CAST(x'FFFF' AS TEXT),
                               '{"priority":"high","unknown":"' || CAST(x'FFFF' AS TEXT) || '"}')""")
        writer.execute("""INSERT INTO audit_logs(action,entity_type,entity_id,staff_user_id,created_at,after_json)
                       VALUES ('centre.created','support_request',1,'7','date-only','{}')""")
    first = client.get(URL + "/1", headers=viewer).json
    assert first["created_at"] is first["entity_id"] is first["staff_user_id"] is None
    assert first["after"] == {"status": "redacted", "fields": {}}
    assert first["before"] == {"status": "missing", "fields": {}}
    second = client.get(URL + "/2", headers=viewer).json
    assert second["action"] is second["entity_type"] is None
    assert (
        client.get(URL + "?action=centre.created", headers=viewer).json["events"] == []
    )
    assert (
        len(
            client.get(URL + "?entity_type=support_request", headers=viewer).json[
                "events"
            ]
        )
        == 1
    )


def test_invalid_legacy_event_ids_remain_visible_without_a_detail_url(
    db_path, client, viewer
):
    with closing(sqlite3.connect(db_path)) as writer, writer:
        writer.executemany(
            """INSERT INTO audit_logs(id,action,entity_type,entity_id,staff_user_id,created_at)
            VALUES (?, 'request.updated', 'support_request', ?, 'private-legacy-staff', ?)""",
            [
                (-1, 1, "2023-01-01 00:00:00"),
                (0, 2, "2024-01-01 00:00:00"),
                (1, 3, "2023-06-01 00:00:00"),
            ],
        )
    response = client.get(URL, headers=viewer)
    assert response.status_code == 200 and b"private-legacy" not in response.data
    page = response.json
    assert page["pagination"]["total"] == 3
    assert [(r["id"], r["entity_id"], r["staff_user_id"]) for r in page["events"]] == [
        (None, 2, None),
        (1, 3, None),
        (None, 1, None),
    ]
    for event_id in (0, -1):
        check_error(
            client.get(f"{URL}/{event_id}", headers=viewer), 400, "invalid_request"
        )


def test_real_workflow_filters_pagination_archival_and_snapshots(
    app, client, viewer, db_path
):
    headers = staff_headers(app, "15", ["centres:write", "bookings:write"])
    for name in ("Fictional East", "Fictional West"):
        assert (
            client.post(
                "/api/centres", headers=headers, json={"name": name, "capacity": 32}
            ).status_code
            == 201
        )
    for capacity in range(1, 27):
        assert (
            client.patch(
                "/api/centres/1", headers=headers, json={"capacity": capacity}
            ).status_code
            == 200
        )
    assert client.post("/api/centres/2/close", headers=headers).status_code == 200
    assert client.delete("/api/centres/2", headers=headers).status_code == 204
    before = database_state(db_path)

    def listing(**query):
        response = client.get(URL, query_string=query, headers=viewer)
        assert (
            response.status_code == 200
            and response.headers["Cache-Control"] == "no-store"
        )
        return response.json

    page = listing()
    assert page["pagination"] == {"page": 1, "page_size": 25, "total": 30}
    assert len(page["events"]) == 25
    assert len(listing(page=2)["events"]) == 5
    assert len(listing(page_size=100)["events"]) == 30
    assert listing(page=2147483647)["events"] == []
    assert listing(staff_user_id="15")["pagination"]["total"] == 30
    assert listing(staff_user_id="16")["events"] == []
    assert listing(entity_id=2)["pagination"]["total"] == 3
    assert listing(entity_type="cooling_centre")["pagination"]["total"] == 30
    assert listing(entity_type="booking")["events"] == []
    assert listing(action="") == page
    assert len(listing(action="centre.updated", page=2)["events"]) == 1
    filtered = listing(
        action="centre.created",
        entity_type="cooling_centre",
        entity_id=2,
        staff_user_id="15",
    )
    assert filtered["pagination"]["total"] == 1
    (row,) = filtered["events"]
    assert set(row) == {
        "id",
        "action",
        "entity_type",
        "entity_id",
        "staff_user_id",
        "created_at",
    }
    detail = client.get(URL + f"/{row['id']}", headers=viewer).json
    assert detail == {
        **row,
        "states_complete": True,
        "before": {"status": "missing", "fields": {}},
        "after": {
            "status": "available",
            "fields": {
                "capacity": 32,
                "is_open": True,
                "changed_fields": ["name"],
                "opening_hours": None,
            },
        },
    }
    assert database_state(db_path) == before


def test_only_committed_history_and_two_bounded_selects(app, client, db_path, viewer):
    with closing(sqlite3.connect(db_path)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute(LEGACY_INSERT, ("2024-01-01 00:00:00",))
        assert client.get(URL, headers=viewer).json["events"] == []
        writer.rollback()
        assert client.get(URL, headers=viewer).json["events"] == []
        writer.execute(LEGACY_INSERT, ("2024-01-01 00:00:00",))
        writer.commit()
        statements = []

        def observe(conn, cursor, statement, params, context, many):
            if statement.startswith("SELECT"):
                statements.append(statement.lower())
                if len(statements) == 1:
                    writer.execute(LEGACY_INSERT, ("2024-01-02 00:00:00",))
                    writer.commit()

        engine = app.extensions["heatshield_engine"]
        event.listen(engine, "after_cursor_execute", observe)
        try:
            page = client.get(URL, headers=viewer).json
        finally:
            event.remove(engine, "after_cursor_execute", observe)
    assert page["pagination"]["total"] == len(page["events"]) == 1
    assert len(statements) == 2 and "limit" in statements[-1]
    assert all(
        not any(private in q for private in ("before_json", "after_json", " join "))
        for q in statements
    )
    assert client.get(URL, headers=viewer).json["pagination"]["total"] == 2


def test_representative_history_query_plans(app, client, viewer):
    """Exercise real writer output and report local plans with pytest -s."""
    with app.test_request_context():
        session = get_session()
        with transaction(session):
            for i in range(2400):
                g.staff_user_id = str(1 + i % 20)
                record_audit_event(
                    session,
                    action="centre.updated",
                    entity_type="cooling_centre",
                    entity_id=1 + i % 120,
                    before={"capacity": i},
                    after={"capacity": i + 1},
                )
    plans = []

    def inspect(conn, cursor, statement, params, context, many):
        if statement.startswith("SELECT"):
            rows = conn.connection.driver_connection.execute(
                "EXPLAIN QUERY PLAN " + statement, params
            )
            plans.append([row[3] for row in rows])

    engine = app.extensions["heatshield_engine"]
    event.listen(engine, "before_cursor_execute", inspect)
    try:
        for query, expected in [
            ({}, 2400),
            ({"staff_user_id": "7"}, 120),
            ({"entity_id": "27", "entity_type": "cooling_centre"}, 20),
        ]:
            page = client.get(URL, query_string=query, headers=viewer).json
            assert page["pagination"]["total"] == expected
            assert len(page["events"]) == min(25, expected)
            assert len(plans) == 2
            print(f"Matches {expected}; count and page plans {plans}")
            plans.clear()
    finally:
        event.remove(engine, "before_cursor_execute", inspect)
