
# This file tests database protection for cooling-space bookings.
# It checks that one request cannot have two active bookings.
# It checks that bookings must reference existing records.
# It also tests two staff requests competing for the last place.
# All tests use a temporary SQLite database.

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock, local

import pytest
from sqlalchemy import event

from db_helpers import get_db
from backend.heatshield_api.db import get_engine, get_session
from backend.heatshield_api.seed import seed_cooling_centres


@pytest.fixture(autouse=True)
def authenticated_booking_operations(authorised_client):
    """Use authorised staff when preparing booking integrity tests."""


def test_database_rejects_duplicate_active_booking(
    app, client, valid_payload
):
    """Prevent two active bookings for the same support request."""

    with app.app_context():
        seed_cooling_centres(get_session())

        centres = get_db().execute(
            """
            SELECT id FROM cooling_centres
            WHERE name IN (?, ?)
            ORDER BY name
            """,
            ("Cooling Centre A", "Cooling Centre B"),
        ).fetchall()

    request_id = client.post(
        "/api/requests",
        json=valid_payload,
    ).get_json()["id"]

    with app.app_context():
        db = get_db()
        now = "2026-11-20T12:00:00Z"

        sql = """
            INSERT INTO bookings
            (request_id, centre_id, created_at, updated_at)
            VALUES (?, ?, ?, ?)
        """

        db.execute(
            sql,
            (request_id, centres[0]["id"], now, now),
        )
        db.commit()

        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                sql,
                (request_id, centres[1]["id"], now, now),
            )

        db.rollback()

        count = db.execute(
            "SELECT COUNT(*) FROM bookings"
        ).fetchone()[0]

        assert count == 1


def test_database_rejects_unknown_request(app):
    """Reject bookings linked to a nonexistent support request."""

    with app.app_context():
        seed_cooling_centres(get_session())
        db = get_db()

        assert db.execute(
            "PRAGMA foreign_keys"
        ).fetchone()[0] == 1

        centre_id = db.execute(
            "SELECT id FROM cooling_centres LIMIT 1"
        ).fetchone()["id"]

        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                """
                INSERT INTO bookings
                (request_id, centre_id, created_at, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                (
                    999999,
                    centre_id,
                    "2026-11-20T12:00:00Z",
                    "2026-11-20T12:00:00Z",
                ),
            )

        db.rollback()


def test_competing_bookings_cannot_overbook(
    app, client, valid_payload, auth_headers
):
    """Allow only one booking for the final available place."""

    with app.app_context():
        seed_cooling_centres(get_session())
        db = get_db()

        db.execute(
            """
            UPDATE cooling_centres
            SET capacity = 1
            WHERE name = ?
            """,
            ("Cooling Centre A",),
        )
        db.commit()

        centre_id = db.execute(
            "SELECT id FROM cooling_centres WHERE name = ?",
            ("Cooling Centre A",),
        ).fetchone()["id"]

    request_ids = []

    for _ in range(2):
        response = client.post(
            "/api/requests",
            json=valid_payload,
        )
        assert response.status_code == 201
        request_ids.append(response.get_json()["id"])

    first_locked, second_attempting = Event(), Event()
    state, guard = local(), Lock()
    connection_ids = set()

    def before_execute(connection, _cursor, statement, _parameters, _context, _many):
        if statement != 'BEGIN IMMEDIATE':
            return
        with guard:
            connection_ids.add(id(connection.connection.driver_connection))
        if state.position == 1:
            assert first_locked.wait(timeout=10)
            second_attempting.set()

    def after_execute(_connection, _cursor, statement, _parameters, _context, _many):
        if statement == 'BEGIN IMMEDIATE' and state.position == 0:
            # Keep the first real SQLite lock until the other connection is
            # attempting the same lock, rather than merely starting two clients.
            first_locked.set()
            assert second_attempting.wait(timeout=10)

    def make_booking(position, request_id):
        """Create a booking from an independent test client."""
        state.position = position

        with app.test_client() as worker_client:
            response = worker_client.post(
                "/api/bookings",
                json={
                    "request_id": request_id,
                    "centre_id": centre_id,
                },
                headers=auth_headers,
            )

            return (
                response.status_code,
                response.get_json(),
            )

    with app.app_context():
        engine = get_engine()
    event.listen(engine, 'before_cursor_execute', before_execute)
    event.listen(engine, 'after_cursor_execute', after_execute)
    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(make_booking, 0, request_ids[0])
            assert first_locked.wait(timeout=10)
            second = executor.submit(make_booking, 1, request_ids[1])
            results = [first.result(timeout=15), second.result(timeout=15)]
    finally:
        event.remove(engine, 'before_cursor_execute', before_execute)
        event.remove(engine, 'after_cursor_execute', after_execute)

    # One request succeeds and the other is rejected.
    assert sorted(status for status, _ in results) == [201, 409]
    assert len(connection_ids) == 2
    assert results[0][0] == 201

    rejected = next(
        body for status, body in results if status == 409
    )

    assert rejected["error"]["code"] == "centre_full"

    with app.app_context():
        count = get_db().execute(
            """
            SELECT COUNT(*) FROM bookings
            WHERE centre_id = ? AND status = 'active'
            """,
            (centre_id,),
        ).fetchone()[0]

    assert count == 1
