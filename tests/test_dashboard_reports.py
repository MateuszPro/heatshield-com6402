"""US12 reports use fictional requests and bookings in the test app's temporary DB."""

from contextlib import closing
from datetime import datetime, timedelta, timezone
import sqlite3

import jwt
import pytest
from sqlalchemy import event

from auth_helpers import staff_headers
from db_helpers import database_state, get_db
from backend.heatshield_api.db import get_engine, get_session
from backend.heatshield_api.models import CoolingCentre
from backend.heatshield_api.services.report_service import ReportService


AT = "2026-11-29T12:00:00.000Z"
DEMAND = "/api/reports/demand"
OCCUPANCY = "/api/reports/occupancy"


def add_request(
    db,
    *,
    town="Fictional Town",
    area="North",
    category="cooling_space",
    status="open",
    created=AT,
    deleted=None,
):
    return db.execute(
        """INSERT INTO support_requests (resident_name, phone_number, town_city, area,
           category, status, created_at, updated_at, deleted_at, description)
           VALUES ('Private resident', '07700 900987', ?, ?, ?, ?, ?, ?, ?, 'Private description')""",
        (town, area, category, status, created, AT, deleted),
    ).lastrowid


@pytest.fixture
def worked_example(app, monkeypatch):
    from backend.heatshield_api.services import report_service

    monkeypatch.setattr(report_service, "utc_now", lambda: AT)
    with app.app_context():
        db = get_db()
        a = add_request(db, created="2026-11-29T10:00:00Z")
        b = add_request(db, status="in_progress", created="2026-11-29T11:30:00")
        add_request(
            db,
            area="South",
            category="practical_assistance",
            created="2026-11-29T12:00:00+01:00",
        )
        add_request(db, area="South", category="welfare_visit", status="resolved")
        add_request(db, area="South", category="welfare_visit", status="cancelled")
        add_request(db, deleted=AT)
        db.executemany(
            "INSERT INTO cooling_centres(id,name,capacity,is_open,deleted_at) VALUES (?,?,?,?,?)",
            [
                (1, "Open Hall", 4, 1, None),
                (2, "Closed Hall", 5, 0, None),
                (3, "Empty Hall", 0, 1, None),
                (4, "Past Hall", 8, 0, AT),
            ],
        )
        db.executemany(
            """INSERT INTO bookings(request_id,centre_id,status,needs_reassignment,created_at,updated_at)
                        VALUES (?,?,?,?,?,?)""",
            [
                (a, 1, "cancelled", 0, AT, AT),
                (a, 1, "active", 0, AT, AT),
                (b, 2, "active", 1, AT, AT),
            ],
        )
        db.commit()


def test_worked_example_is_private_read_only_and_reconciles(
    worked_example, authorised_client, db_path
):
    before = database_state(db_path)
    demand = authorised_client.get(DEMAND).get_json()
    assert demand == {
        "generated_at": AT,
        "kpis": {
            "total": 5,
            "open": 2,
            "in_progress": 1,
            "completed": 1,
            "cancelled": 1,
            "outstanding": 3,
            "non_cancelled": 4,
            "open_percent": 67,
            "resolution_percent": 25,
        },
        "areas": [
            {
                "town_city": "Fictional Town",
                "area": "North",
                "total": 2,
                "outstanding": 2,
            },
            {
                "town_city": "Fictional Town",
                "area": "South",
                "total": 3,
                "outstanding": 1,
            },
        ],
        "categories": {
            "cooling_space": {"total": 2, "outstanding": 2},
            "welfare_visit": {"total": 2, "outstanding": 0},
            "practical_assistance": {"total": 1, "outstanding": 1},
            "unknown": {"total": 0, "outstanding": 0},
        },
        "age": {
            "sample_count": 3,
            "excluded_count": 0,
            "mean_seconds": 4200,
            "oldest_seconds": 7200,
        },
    }
    usage = authorised_client.get(OCCUPANCY).get_json()
    assert usage["generated_at"] == AT
    assert usage["centres"] == [
        {
            "id": 1,
            "name": "Open Hall",
            "is_open": True,
            "capacity": 4,
            "active_bookings": 1,
            "available_places": 3,
            "occupancy_percent": 25,
            "over_capacity": False,
        },
        {
            "id": 2,
            "name": "Closed Hall",
            "is_open": False,
            "capacity": 5,
            "active_bookings": 1,
            "available_places": 0,
            "occupancy_percent": 20,
            "over_capacity": False,
        },
        {
            "id": 3,
            "name": "Empty Hall",
            "is_open": True,
            "capacity": 0,
            "active_bookings": 0,
            "available_places": 0,
            "occupancy_percent": None,
            "over_capacity": False,
        },
    ]
    assert database_state(db_path) == before


def test_legacy_buckets_and_unicode_place_identity(app, authorised_client):
    with app.app_context():
        db = get_db()
        add_request(db, town="  Cité", area="Straße")
        add_request(db, town="CITE\u0301", area="STRASSE", status="in_progress")
        add_request(db, town="Elsewhere", area="Straße")
        db.execute("PRAGMA ignore_check_constraints = ON")
        add_request(
            db,
            town=" ",
            area="\t",
            category="UNEXPECTED PRIVATE WORD",
            status="UNSEEN STATUS",
        )
        add_request(db, town=" ", area="\t", category="UNEXPECTED PRIVATE WORD")
        db.execute("PRAGMA ignore_check_constraints = OFF")
        db.commit()
    response = authorised_client.get(DEMAND)
    assert b"UNEXPECTED" not in response.data and b"UNSEEN" not in response.data
    data = response.get_json()
    assert data["kpis"]["total"] == 5 and data["kpis"]["outstanding"] == 4
    assert data["categories"]["unknown"] == {"total": 2, "outstanding": 1}
    assert data["categories"]["welfare_visit"] == {"total": 0, "outstanding": 0}
    assert data["areas"] == [
        {"town_city": "CITÉ", "area": "STRASSE", "total": 2, "outstanding": 2},
        {"town_city": None, "area": None, "total": 2, "outstanding": 1},
        {"town_city": "Elsewhere", "area": "Straße", "total": 1, "outstanding": 1},
    ]


def test_age_excludes_date_only_rows_but_accepts_recorded_clock_times(
    app, authorised_client, monkeypatch
):
    from backend.heatshield_api.services import report_service

    monkeypatch.setattr(report_service, "utc_now", lambda: AT)
    date_only = (
        "2026-11-29",
        "20261129",
        "2026-W48-7",
        "2026W487",
        "2026-W48",
        "2026W48",
    )
    with app.app_context():
        db = get_db()
        for value in date_only:
            add_request(db, created=value)
        db.commit()
        data = authorised_client.get(DEMAND).get_json()
        assert data["kpis"]["outstanding"] == len(date_only)
        assert data["age"] == {
            "sample_count": 0,
            "excluded_count": len(date_only),
            "mean_seconds": None,
            "oldest_seconds": None,
        }

        # Naive midnight is a recorded time. Compact noon here is genuine zero age.
        for value in ("2026-11-29 00:00:00", "20261129T120000"):
            add_request(db, created=value)
        db.commit()
        data = authorised_client.get(DEMAND).get_json()
        assert data["kpis"]["outstanding"] == len(date_only) + 2
        assert data["age"] == {
            "sample_count": 2,
            "excluded_count": len(date_only),
            "mean_seconds": 21600,
            "oldest_seconds": 43200,
        }


def test_age_excludes_future_invalid_overflow_and_non_utf8(
    app, authorised_client, monkeypatch
):
    from backend.heatshield_api.services import report_service

    monkeypatch.setattr(report_service, "utc_now", lambda: AT)
    with app.app_context():
        db = get_db()
        for value in (
            "2026-11-29T12:00:00.000001Z",
            "",
            "in the past",
            "0001-01-01T00:00:00+01:00",
        ):
            add_request(db, created=value)
        broken = add_request(db)
        db.execute(
            "UPDATE support_requests SET created_at=CAST(x'80' AS TEXT) WHERE id=?",
            (broken,),
        )
        db.commit()
        first = authorised_client.get(DEMAND).get_json()
        assert first["kpis"]["outstanding"] == 5
        assert first["age"] == {
            "sample_count": 0,
            "excluded_count": 5,
            "mean_seconds": None,
            "oldest_seconds": None,
        }
        add_request(db, created=AT)
        db.commit()
        zero = authorised_client.get(DEMAND).get_json()["age"]
        assert zero == {
            "sample_count": 1,
            "excluded_count": 5,
            "mean_seconds": 0,
            "oldest_seconds": 0,
        }
        # Two older fractional samples ensure the mean is floored only after dividing.
        for value in ("2026-11-29T11:59:58.100000Z", "2026-11-29T11:59:58.800000Z"):
            add_request(db, created=value)
        db.commit()
        assert authorised_client.get(DEMAND).get_json()["age"] == {
            "sample_count": 3,
            "excluded_count": 5,
            "mean_seconds": 1,
            "oldest_seconds": 1,
        }


def test_empty_includes_all_zero_buckets_and_null_age(authorised_client):
    data = authorised_client.get(DEMAND).get_json()
    assert (
        data["kpis"]["open_percent"] == 0 and data["kpis"]["resolution_percent"] is None
    )
    assert data["kpis"]["total"] == 0 and data["areas"] == []
    assert set(data["categories"]) == {
        "unknown",
        "welfare_visit",
        "cooling_space",
        "practical_assistance",
    }
    assert all(
        row == {"total": 0, "outstanding": 0} for row in data["categories"].values()
    )
    assert data["age"] == {
        "sample_count": 0,
        "excluded_count": 0,
        "mean_seconds": None,
        "oldest_seconds": None,
    }
    assert authorised_client.get(OCCUPANCY).get_json()["centres"] == []


def test_occupancy_preserves_actual_overcapacity_and_closed_request_bookings(
    worked_example, app, authorised_client
):
    with app.app_context():
        db = get_db()
        # Reproduce legacy history independently of the current mutation guards.
        req = add_request(db, status="resolved")
        db.execute("UPDATE cooling_centres SET capacity=1 WHERE id=1")
        db.execute(
            "INSERT INTO bookings(request_id,centre_id,status,created_at,updated_at) VALUES (?,1,'active',?,?)",
            (req, AT, AT),
        )
        db.commit()
    row = authorised_client.get(OCCUPANCY).get_json()["centres"][0]
    assert (row["capacity"], row["active_bookings"], row["available_places"]) == (
        1,
        2,
        0,
    )
    assert row["occupancy_percent"] == 200 and row["over_capacity"] is True


@pytest.mark.parametrize(
    ("route", "grant", "other"),
    [
        (DEMAND, "requests:read", "bookings:read"),
        (OCCUPANCY, "bookings:read", "requests:read"),
    ],
)
def test_resource_grants_errors_parameters_and_headers(
    app, client, route, grant, other
):
    now = datetime.now(timezone.utc)
    expired = jwt.encode(
        {
            "sub": "fictional",
            "permissions": [grant],
            "iss": app.config["API_JWT_ISSUER"],
            "aud": app.config["API_JWT_AUDIENCE"],
            "iat": now - timedelta(hours=2),
            "exp": now - timedelta(hours=1),
        },
        app.config["API_JWT_SECRET"],
        algorithm="HS256",
    )
    allowed = staff_headers(app, "fictional", [grant])
    assert client.get(route, headers=allowed).status_code == 200
    for headers, query, code, error in [
        ({}, "", 401, "unauthenticated"),
        ({"Authorization": "Bearer malformed"}, "", 401, "unauthenticated"),
        ({"Authorization": "Bearer " + expired}, "", 401, "unauthenticated"),
        (staff_headers(app, "fictional", [other]), "", 403, "forbidden"),
        (
            staff_headers(app, "fictional", ["bookings:write", "requests:write"]),
            "",
            403,
            "forbidden",
        ),
        (allowed, "?area=Private", 400, "invalid_request"),
        (allowed, "?format=json&format=json", 400, "invalid_request"),
    ]:
        response = client.get(route + query, headers=headers)
        assert (
            response.status_code == code
            and response.get_json()["error"]["code"] == error
        )
        assert b"Private" not in response.data
        assert (
            response.headers["Cache-Control"] == "no-store"
            and response.headers["X-Content-Type-Options"] == "nosniff"
        )
    response = client.post(route, headers=allowed)
    assert (
        response.status_code == 405 and response.headers["Cache-Control"] == "no-store"
    )


@pytest.mark.parametrize("method", ["demand", "occupancy"])
def test_reports_leave_pending_writes_and_release_their_own_failed_read(app, method):
    with app.app_context():
        report = getattr(ReportService(), method)
        session = get_session()
        candidate = CoolingCentre(name="Unflushed Hall", capacity=2, is_open=True)
        session.add(candidate)
        with pytest.raises(RuntimeError, match="free connection"):
            report()
        assert candidate in session.new and candidate.id is None
        session.rollback()
        engine = get_engine()

        def fail(connection, cursor, statement, params, context, many):
            if statement.lstrip().startswith("SELECT"):
                raise sqlite3.OperationalError("unavailable read")

        event.listen(engine, "before_cursor_execute", fail)
        try:
            with pytest.raises(sqlite3.OperationalError, match="unavailable read"):
                report()
        finally:
            event.remove(engine, "before_cursor_execute", fail)
        assert not session.in_transaction()
        assert "generated_at" in report()


def test_bounded_queries_and_one_read_snapshot(app, authorised_client, db_path):
    with app.app_context():
        db = get_db()
        db.execute("PRAGMA journal_mode=WAL")
        request_id = add_request(db)
        for i in range(90):
            db.execute(
                "INSERT INTO cooling_centres(name,capacity,is_open) VALUES (?,4,1)",
                (f"Hall {i}",),
            )
            add_request(db, area=f"Quarter {i}")
        db.commit()
        engine = get_engine()
    queries = []

    def observed(conn, cursor, statement, params, context, many):
        if not statement.lstrip().upper().startswith("SELECT"):
            return
        queries.append(statement.lower())
        if len(queries) == 1 and "support_requests" in statement:
            with closing(sqlite3.connect(db_path)) as writer, writer:
                writer.execute(
                    "UPDATE support_requests SET status='resolved', area='Changed' WHERE id=?",
                    (request_id,),
                )

    event.listen(engine, "after_cursor_execute", observed)
    try:
        demand = authorised_client.get(DEMAND).get_json()
        assert demand["kpis"]["outstanding"] == 91
        assert (
            sum(r["outstanding"] for r in demand["areas"])
            == demand["age"]["sample_count"] + demand["age"]["excluded_count"]
            == 91
        )
        assert not any(r["area"] == "Changed" for r in demand["areas"])
        assert len(queries) == 3
        assert all(
            all(
                private not in q
                for private in (
                    "resident_name",
                    "phone_number",
                    "description",
                    "latitude",
                    "longitude",
                )
            )
            for q in queries
        )
        queries.clear()
        assert len(authorised_client.get(OCCUPANCY).get_json()["centres"]) == 90
        assert len(queries) == 1
        assert "address" not in queries[0] and "latitude" not in queries[0]
    finally:
        event.remove(engine, "after_cursor_execute", observed)
    assert authorised_client.get(DEMAND).get_json()["kpis"]["outstanding"] == 90


def test_committed_lifecycle_changes_are_visible_on_the_next_report(
    worked_example, app, authorised_client
):
    client = authorised_client
    managers = staff_headers(app, "fictional-manager", ["centres:write"])

    def usage():
        return {
            c["id"]: (c["is_open"], c["active_bookings"], c["available_places"])
            for c in client.get(OCCUPANCY).get_json()["centres"]
        }

    # Booking 3 is the flagged active booking at closed centre 2.
    assert (
        client.post("/api/bookings/3/reassign", json={"new_centre_id": 1}).status_code
        == 200
    )
    assert usage() == {1: (True, 2, 2), 2: (False, 0, 0), 3: (True, 0, 0)}
    assert client.post("/api/centres/2/reopen", headers=managers).status_code == 200
    assert usage()[2] == (True, 0, 5)
    assert (
        client.patch(
            "/api/centres/1", json={"capacity": 3}, headers=managers
        ).status_code
        == 200
    )
    assert usage()[1] == (True, 2, 1)
    assert (
        client.patch("/api/bookings/3", json={"status": "cancelled"}).status_code == 200
    )
    assert usage()[1] == (True, 1, 2)
    assert client.post("/api/centres/2/close").status_code == 200
    assert client.delete("/api/centres/2", headers=managers).status_code == 204
    assert 2 not in usage()

    # Request 2 can now leave the cooling queue and move into a different area.
    assert (
        client.patch(
            "/api/requests/2",
            json={"category": "welfare_visit", "status": "resolved", "area": "Harbour"},
        ).status_code
        == 200
    )
    updated = client.get(DEMAND).get_json()
    assert updated["kpis"]["outstanding"] == 2
    assert updated["categories"]["cooling_space"] == {"outstanding": 1, "total": 1}
    assert {
        "town_city": "Fictional Town",
        "area": "Harbour",
        "total": 1,
        "outstanding": 0,
    } in updated["areas"]
    assert client.delete("/api/requests/2").status_code == 204
    final = client.get(DEMAND).get_json()
    assert final["kpis"]["total"] == 4 and "Harbour" not in {
        row["area"] for row in final["areas"]
    }


@pytest.mark.parametrize("route", [DEMAND, OCCUPANCY])
def test_observation_clock_cannot_predate_first_snapshot_read(
    app, authorised_client, db_path, monkeypatch, route
):
    """A deferred BEGIN allows a writer to commit before the first report SELECT."""
    from backend.heatshield_api.services import report_service

    clock = ["2026-11-29T11:59:59.000Z"]
    monkeypatch.setattr(report_service, "utc_now", lambda: clock[-1])
    with app.app_context():
        engine = get_engine()

    def write_before_snapshot(conn, cursor, statement, params, context, many):
        if len(clock) == 1 and statement.lstrip().upper().startswith("SELECT"):
            with closing(sqlite3.connect(db_path)) as writer, writer:
                add_request(writer, created=AT)
                writer.execute(
                    "INSERT INTO cooling_centres(name,capacity,is_open) VALUES ('New Hall',4,1)"
                )
            clock.append(AT)

    event.listen(engine, "before_cursor_execute", write_before_snapshot)
    try:
        report = authorised_client.get(route).get_json()
    finally:
        event.remove(engine, "before_cursor_execute", write_before_snapshot)
    assert report["generated_at"] == AT
    if route == DEMAND:
        assert report["kpis"]["outstanding"] == report["age"]["sample_count"] == 1
        assert report["age"]["excluded_count"] == report["age"]["oldest_seconds"] == 0
    else:
        assert [row["name"] for row in report["centres"]] == ["New Hall"]
