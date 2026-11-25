
# This file tests audit logging for HeatShield bookings.
# It checks that booking creation produces an audit event.
# It checks that cancellation records the previous and new state.
# It verifies that the correct authenticated staff ID is recorded.
# It prevents duplicate or misleading audit events.
# It checks that failed bookings do not produce success events.
# It tests rollback when writing an audit event fails.
# It also checks that reading bookings never changes audit history.
# All tests use fictional records and temporary SQLite databases.

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone

import jwt
import pytest
from sqlalchemy.exc import IntegrityError

from db_helpers import get_db
from backend.heatshield_api.db import get_session
from backend.heatshield_api.seed import seed_cooling_centres
from backend.heatshield_api.services.booking_service import BookingService


TIMESTAMP = "2026-11-21T12:00:00Z"


@pytest.fixture
def booking_data(app):
    """Prepare fictional centres and requests for booking tests."""

    with app.app_context():
        db = get_db()

        # Add the existing fictional cooling centres.
        seed_cooling_centres(get_session())

        centres = {
            row["name"]: row["id"]
            for row in db.execute(
                "SELECT id, name FROM cooling_centres"
            )
        }

        def add_request(name, category):
            """Create a fictional support request directly in SQLite."""

            cursor = db.execute(
                """
                INSERT INTO support_requests (
                    resident_name,
                    phone_number,
                    town_city,
                    area,
                    category,
                    created_at,
                    updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    name,
                    "07700 900123",
                    "Bolton",
                    "Town Centre",
                    category,
                    TIMESTAMP,
                    TIMESTAMP,
                ),
            )

            return cursor.lastrowid

        first_id = add_request(
            "First Test Resident",
            "cooling_space",
        )

        second_id = add_request(
            "Second Test Resident",
            "cooling_space",
        )

        welfare_id = add_request(
            "Welfare Test Resident",
            "welfare_visit",
        )

        db.commit()

    return {
        "request_id": first_id,
        "second_request_id": second_id,
        "welfare_request_id": welfare_id,
        "centre_id": centres["Cooling Centre A"],
        "other_centre_id": centres["Cooling Centre B"],
        "closed_centre_id": centres["Cooling Centre C"],
    }


def read_rows(db_path, table):
    """Read booking or audit records from the test database."""

    if table not in {"bookings", "audit_logs"}:
        raise ValueError("Unsupported test table.")

    with closing(sqlite3.connect(db_path)) as connection:
        connection.row_factory = sqlite3.Row

        return [
            dict(row)
            for row in connection.execute(
                f"SELECT * FROM {table} ORDER BY id"
            )
        ]


def create_booking(client, headers, request_id, centre_id):
    """Send an authenticated booking creation request."""

    return client.post(
        "/api/bookings",
        json={
            "request_id": request_id,
            "centre_id": centre_id,
        },
        headers=headers,
    )


def cancel_booking(client, headers, booking_id):
    """Send an authenticated booking cancellation request."""

    return client.patch(
        f"/api/bookings/{booking_id}",
        json={"status": "cancelled"},
        headers=headers,
    )


def block_audit_inserts(db_path):
    """Simulate an SQLite failure when saving an audit event."""

    with closing(sqlite3.connect(db_path)) as connection:

        connection.executescript(
            """
            CREATE TRIGGER fail_audit_insert
            BEFORE INSERT ON audit_logs
            BEGIN
                SELECT RAISE(
                    ABORT,
                    'simulated audit write failure'
                );
            END;
            """
        )

        connection.commit()


def test_booking_creation_writes_correct_audit_event(
    client, auth_headers, booking_data, db_path
):
    """Record the booking and its verified creator."""

    response = create_booking(
        client,
        auth_headers,
        booking_data["request_id"],
        booking_data["centre_id"],
    )

    assert response.status_code == 201

    booking = response.get_json()
    events = read_rows(db_path, "audit_logs")

    assert len(events) == 1

    event = events[0]

    assert event["action"] == "booking.created"
    assert event["entity_type"] == "booking"
    assert event["entity_id"] == booking["id"]
    assert event["staff_user_id"] == "test-staff-1"
    assert event["before_json"] is None

    after = json.loads(event["after_json"])

    assert after == {
        "request_id": booking["request_id"],
        "centre_id": booking["centre_id"],
        "status": "active",
        "needs_reassignment": False,
    }

    # The timestamp must be generated in UTC.
    timestamp = datetime.fromisoformat(
        event["created_at"].replace("Z", "+00:00")
    )

    assert timestamp.tzinfo == timezone.utc

    # Personal details and authentication tokens are not stored.
    stored_event = str(event)

    assert "First Test Resident" not in stored_event
    assert "07700 900123" not in stored_event
    assert auth_headers["Authorization"] not in stored_event


def test_cancellation_records_before_and_after_values(
    client, auth_headers, booking_data, db_path
):
    """Record the correct booking state change."""

    created = create_booking(
        client,
        auth_headers,
        booking_data["request_id"],
        booking_data["centre_id"],
    )

    assert created.status_code == 201

    booking_id = created.get_json()["id"]

    response = cancel_booking(
        client,
        auth_headers,
        booking_id,
    )

    assert response.status_code == 200
    assert response.get_json()["status"] == "cancelled"

    events = read_rows(db_path, "audit_logs")

    assert len(events) == 2

    assert [event["action"] for event in events] == [
        "booking.created",
        "booking.cancelled",
    ]

    cancellation = events[1]

    assert cancellation["entity_type"] == "booking"
    assert cancellation["entity_id"] == booking_id
    assert cancellation["staff_user_id"] == "test-staff-1"

    before = json.loads(cancellation["before_json"])
    after = json.loads(cancellation["after_json"])

    assert before == {
        "status": "active",
        "needs_reassignment": False,
    }

    assert after == {
        "status": "cancelled",
        "needs_reassignment": False,
    }


def test_cancelling_twice_does_not_duplicate_audit_history(
    client, auth_headers, booking_data, db_path
):
    """Keep repeated cancellation idempotent."""

    created = create_booking(
        client,
        auth_headers,
        booking_data["request_id"],
        booking_data["centre_id"],
    )

    booking_id = created.get_json()["id"]

    first = cancel_booking(
        client, auth_headers, booking_id
    )

    events_after_first = read_rows(
        db_path, "audit_logs"
    )

    second = cancel_booking(
        client, auth_headers, booking_id
    )

    events_after_second = read_rows(
        db_path, "audit_logs"
    )

    assert first.status_code == 200
    assert second.status_code == 200

    assert second.get_json() == first.get_json()

    # One creation and one cancellation, not two cancellations.
    assert len(events_after_first) == 2
    assert events_after_second == events_after_first


@pytest.mark.parametrize(
    "scenario, status_code, error_code",
    [
        (
            "missing_request",
            404,
            "request_not_found",
        ),
        (
            "missing_centre",
            404,
            "centre_not_found",
        ),
        (
            "welfare_request",
            409,
            "request_not_cooling_space",
        ),
        (
            "closed_centre",
            409,
            "centre_closed",
        ),
    ],
)
def test_rejected_booking_creates_no_success_audit(
    client,
    auth_headers,
    booking_data,
    db_path,
    scenario,
    status_code,
    error_code,
):
    """Ensure validation failures leave no successful audit events."""

    request_id = booking_data["request_id"]
    centre_id = booking_data["centre_id"]

    if scenario == "missing_request":
        request_id = 999999

    elif scenario == "missing_centre":
        centre_id = 999999

    elif scenario == "welfare_request":
        request_id = booking_data["welfare_request_id"]

    elif scenario == "closed_centre":
        centre_id = booking_data["closed_centre_id"]

    response = create_booking(
        client,
        auth_headers,
        request_id,
        centre_id,
    )

    assert response.status_code == status_code
    assert response.get_json()["error"]["code"] == error_code

    assert read_rows(db_path, "bookings") == []
    assert read_rows(db_path, "audit_logs") == []


def test_duplicate_booking_does_not_create_another_audit(
    client, auth_headers, booking_data, db_path
):
    """Audit only the first successful booking."""

    first = create_booking(
        client,
        auth_headers,
        booking_data["request_id"],
        booking_data["centre_id"],
    )

    second = create_booking(
        client,
        auth_headers,
        booking_data["request_id"],
        booking_data["centre_id"],
    )

    assert first.status_code == 201
    assert second.status_code == 409

    assert (
        second.get_json()["error"]["code"]
        == "duplicate_active_booking"
    )

    assert len(read_rows(db_path, "bookings")) == 1
    assert len(read_rows(db_path, "audit_logs")) == 1


def test_full_centre_rejection_does_not_create_an_audit(
    app, client, auth_headers, booking_data, db_path
):
    """Avoid success events when the centre is full."""

    # Reduce the centre to one available place.
    with app.app_context():
        db = get_db()

        db.execute(
            """
            UPDATE cooling_centres
            SET capacity = 1
            WHERE id = ?
            """,
            (booking_data["centre_id"],),
        )

        db.commit()

    first = create_booking(
        client,
        auth_headers,
        booking_data["request_id"],
        booking_data["centre_id"],
    )

    second = create_booking(
        client,
        auth_headers,
        booking_data["second_request_id"],
        booking_data["centre_id"],
    )

    assert first.status_code == 201
    assert second.status_code == 409
    assert second.get_json()["error"]["code"] == "centre_full"

    # Only the successful booking gets an audit event.
    saved_bookings = read_rows(db_path, "bookings")
    assert len(saved_bookings) == 1
    assert saved_bookings[0]["status"] == "active"
    assert len(read_rows(db_path, "audit_logs")) == 1


def test_reading_bookings_does_not_create_audit_events(
    client, auth_headers, booking_data, db_path
):
    """Do not audit read-only operations as business changes."""

    created = create_booking(
        client,
        auth_headers,
        booking_data["request_id"],
        booking_data["centre_id"],
    )

    assert created.status_code == 201

    booking_id = created.get_json()["id"]

    before = read_rows(db_path, "audit_logs")

    list_response = client.get(
        "/api/bookings",
        headers=auth_headers,
    )

    detail_response = client.get(
        f"/api/bookings/{booking_id}",
        headers=auth_headers,
    )

    centres_response = client.get(
        "/api/centres",
        headers=auth_headers,
    )

    assert list_response.status_code == 200
    assert detail_response.status_code == 200
    assert centres_response.status_code == 200

    assert read_rows(db_path, "audit_logs") == before


def test_unauthenticated_booking_cannot_create_audit(
    client, booking_data, db_path
):
    """Prevent anonymous users from changing booking history."""

    response = client.post(
        "/api/bookings",
        json={
            "request_id": booking_data["request_id"],
            "centre_id": booking_data["centre_id"],
        },
    )

    assert response.status_code == 401

    assert read_rows(db_path, "bookings") == []
    assert read_rows(db_path, "audit_logs") == []


def test_read_only_staff_cannot_create_booking_audit(
    app, client, auth_headers, booking_data, db_path
):
    """Prevent staff without write permission from changing records."""

    original_token = auth_headers[
        "Authorization"
    ].removeprefix("Bearer ")

    claims = jwt.decode(
        original_token,
        app.config["API_JWT_SECRET"],
        algorithms=["HS256"],
        issuer=app.config["API_JWT_ISSUER"],
        audience=app.config["API_JWT_AUDIENCE"],
    )

    # Give this staff member read permission only.
    claims["permissions"] = ["bookings:read"]

    viewer_token = jwt.encode(
        claims,
        app.config["API_JWT_SECRET"],
        algorithm="HS256",
    )

    response = create_booking(
        client,
        {"Authorization": f"Bearer {viewer_token}"},
        booking_data["request_id"],
        booking_data["centre_id"],
    )

    assert response.status_code == 403

    assert read_rows(db_path, "bookings") == []
    assert read_rows(db_path, "audit_logs") == []


def test_client_cannot_spoof_audit_staff_identity(
    client, auth_headers, booking_data, db_path
):
    """Reject staff IDs supplied in booking request data."""

    response = client.post(
        "/api/bookings",
        json={
            "request_id": booking_data["request_id"],
            "centre_id": booking_data["centre_id"],
            "staff_id": "another-staff-member",
        },
        headers=auth_headers,
    )

    assert response.status_code == 400
    assert response.get_json()["error"]["code"] == "invalid_request"

    assert read_rows(db_path, "bookings") == []
    assert read_rows(db_path, "audit_logs") == []


def test_failed_audit_insert_rolls_back_new_booking(
    client, auth_headers, booking_data, db_path
):
    """Undo booking creation when its audit insert fails."""

    # Make SQLite reject all audit inserts.
    block_audit_inserts(db_path)

    # A failed audit must also prevent the booking from saving.
    with pytest.raises(
        IntegrityError,
        match="simulated audit write failure",
    ):
        create_booking(
            client,
            auth_headers,
            booking_data["request_id"],
            booking_data["centre_id"],
        )

    assert read_rows(db_path, "bookings") == []
    assert read_rows(db_path, "audit_logs") == []


def test_failed_audit_insert_rolls_back_cancellation(
    client, auth_headers, booking_data, db_path
):
    """Keep a booking active if its cancellation audit fails."""

    created = create_booking(
        client,
        auth_headers,
        booking_data["request_id"],
        booking_data["centre_id"],
    )

    assert created.status_code == 201

    booking_id = created.get_json()["id"]

    original_booking = read_rows(db_path, "bookings")
    original_events = read_rows(db_path, "audit_logs")

    # Allow creation but make the later cancellation audit fail.
    block_audit_inserts(db_path)

    with pytest.raises(
        IntegrityError,
        match="simulated audit write failure",
    ):
        cancel_booking(
            client,
            auth_headers,
            booking_id,
        )

    # The original booking and history must remain unchanged.
    assert read_rows(db_path, "bookings") == original_booking
    assert read_rows(db_path, "audit_logs") == original_events

    assert read_rows(
        db_path, "bookings"
    )[0]["status"] == "active"


def test_cancellation_records_reassignment_flag_change(
    app, client, auth_headers, booking_data, db_path
):
    """Record the reassignment flag cleared during cancellation."""

    created = create_booking(
        client,
        auth_headers,
        booking_data["request_id"],
        booking_data["centre_id"],
    )

    assert created.status_code == 201

    booking_id = created.get_json()["id"]

    # Simulate a booking affected by a centre closure.
    with app.app_context():
        db = get_db()

        db.execute(
            """
            UPDATE bookings
            SET needs_reassignment = 1
            WHERE id = ?
            """,
            (booking_id,),
        )

        db.commit()

    response = cancel_booking(
        client,
        auth_headers,
        booking_id,
    )

    assert response.status_code == 200
    assert response.get_json()["needs_reassignment"] is False

    events = read_rows(db_path, "audit_logs")
    assert len(events) == 2

    before = json.loads(events[-1]["before_json"])
    after = json.loads(events[-1]["after_json"])

    assert before["status"] == "active"
    assert before["needs_reassignment"] is True

    assert after["status"] == "cancelled"
    assert after["needs_reassignment"] is False


def test_booking_service_requires_verified_staff_identity(
    app, booking_data, db_path
):
    """Reject booking changes without an authenticated request."""

    # An application context is not the same as a verified staff request.
    with app.app_context():

        with pytest.raises(PermissionError):
            BookingService().create_booking(
                booking_data["request_id"],
                booking_data["centre_id"],
            )

    # The failed operation must leave no records behind.
    assert read_rows(db_path, "bookings") == []
    assert read_rows(db_path, "audit_logs") == []
