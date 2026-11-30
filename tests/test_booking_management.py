
# This file tests booking retrieval, filtering and cancellation.
# It checks successful operations and invalid requests.
# It verifies that cancellation releases capacity.
# It also checks that cancelling twice does not change a booking again.
# All tests use fictional residents and a temporary SQLite database.

from datetime import datetime, timezone
from unittest.mock import patch

import pytest

from auth_helpers import staff_headers
from db_helpers import database_state, get_db
from backend.heatshield_api.db import get_session
from backend.heatshield_api.seed import seed_cooling_centres

# Use the shared authorised client for booking behaviour tests.
pytestmark = pytest.mark.usefixtures("authorised_client")

@pytest.fixture
def booking_records(app, client, valid_payload):
    """Create two bookings for testing management operations."""

    # Prepare two cooling centres.
    with app.app_context():
        seed_cooling_centres(get_session())

        rows = get_db().execute(
            "SELECT id, name FROM cooling_centres"
        ).fetchall()

        centres = {row["name"]: row["id"] for row in rows}

    bookings = []

    # Create two fictional support requests and bookings.
    for centre_name in ("Cooling Centre A", "Cooling Centre B"):
        request_response = client.post(
            "/api/requests",
            json=valid_payload,
        )
        assert request_response.status_code == 201

        request_id = request_response.get_json()["id"]

        response = client.post(
            "/api/bookings",
            json={
                "request_id": request_id,
                "centre_id": centres[centre_name],
            },
        )

        assert response.status_code == 201
        bookings.append(response.get_json())

    return bookings


def test_list_bookings_returns_empty_list(client):
    """Return an empty list when there are no bookings."""

    response = client.get("/api/bookings")

    assert response.status_code == 200
    assert response.get_json() == []


def test_list_bookings_returns_saved_records(client, booking_records):
    """Return the saved bookings in ID order."""

    response = client.get("/api/bookings")

    assert response.status_code == 200

    bookings = response.get_json()

    assert len(bookings) == 2
    assert [b["id"] for b in bookings] == [
        b["id"] for b in booking_records
    ]
    assert all(type(b["needs_reassignment"]) is bool for b in bookings)


def test_get_single_booking(client, booking_records):
    """Retrieve a booking using its ID."""

    booking = booking_records[0]

    response = client.get(f"/api/bookings/{booking['id']}")

    assert response.status_code == 200
    assert response.get_json() == booking


def test_get_unknown_booking_returns_404(client):
    """Return a JSON error when a booking does not exist."""

    response = client.get("/api/bookings/999")

    assert response.status_code == 404
    assert response.get_json()["error"]["code"] == "booking_not_found"


def test_filter_bookings_by_request_id(client, booking_records):
    """Return only bookings linked to the selected request."""

    booking = booking_records[0]

    response = client.get(
        f"/api/bookings?request_id={booking['request_id']}"
    )

    assert response.status_code == 200
    assert [b["id"] for b in response.get_json()] == [booking["id"]]


def test_filter_bookings_by_centre_id(client, booking_records):
    """Return only bookings at the selected centre."""

    booking = booking_records[1]

    response = client.get(
        f"/api/bookings?centre_id={booking['centre_id']}"
    )

    assert response.status_code == 200
    assert [b["id"] for b in response.get_json()] == [booking["id"]]


def test_status_filters_preserve_history_and_combine_with_existing_filters(
    app, client, db_path, booking_records,
):
    first, second = booking_records
    centre_id = first["centre_id"]
    request_id = first["request_id"]
    before = database_state(db_path)
    places = client.get(f"/api/centres/{centre_id}").json["available_places"]

    cancelled = client.patch(f"/api/bookings/{first['id']}", json={"status": "cancelled"})
    assert cancelled.status_code == 200
    assert client.get(f"/api/centres/{centre_id}").json["available_places"] == places + 1
    after = database_state(db_path)
    assert after["support_requests"] == before["support_requests"]
    assert len(after["bookings"]) == len(before["bookings"])
    new_audit = after["audit_logs"][len(before["audit_logs"]):]
    assert [(row["action"], row["entity_id"]) for row in new_audit] == [("booking.cancelled", first["id"])]

    # Keep both the cancelled row and its active replacement on the same request.
    replacement = client.post("/api/bookings", json={"request_id": request_id, "centre_id": centre_id})
    assert replacement.status_code == 201
    assert client.post(f"/api/centres/{second['centre_id']}/close").status_code == 200
    flagged = client.get(f"/api/bookings/{second['id']}").json
    assert flagged["needs_reassignment"] is True

    history, active = cancelled.json, replacement.json
    snapshot = database_state(db_path)
    reader = staff_headers(app, "synthetic-booking-reader", ["bookings:read"])
    for filters, expected in (
        ({}, [history, flagged, active]),
        ({"status": "active"}, [flagged, active]),
        ({"status": "cancelled"}, [history]),
        ({"status": "active", "centre_id": centre_id}, [active]),
        ({"status": "cancelled", "request_id": request_id}, [history]),
        ({"status": "active", "needs_reassignment": "true"}, [flagged]),
        ({"status": "active", "centre_id": centre_id, "request_id": request_id,
          "needs_reassignment": "false"}, [active]),
        ({"status": "cancelled", "centre_id": second["centre_id"]}, []),
    ):
        response = client.get("/api/bookings", query_string=filters, headers=reader)
        assert response.status_code == 200, filters
        assert response.json == expected, filters
    assert database_state(db_path) == snapshot


@pytest.mark.parametrize(
    "flag, expected_index",
    [
        ("true", 0),
        ("false", 1),
    ],
)
def test_filter_bookings_by_reassignment(
    app, client, booking_records, flag, expected_index
):
    """Filter bookings by their reassignment status."""

    first_booking = booking_records[0]

    # Mark the first booking as requiring reassignment.
    with app.app_context():
        db = get_db()
        db.execute(
            "UPDATE bookings SET needs_reassignment = 1 WHERE id = ?",
            (first_booking["id"],),
        )
        db.commit()

    response = client.get(
        f"/api/bookings?needs_reassignment={flag}"
    )

    assert response.status_code == 200
    assert [b["id"] for b in response.get_json()] == [
        booking_records[expected_index]["id"]
    ]


@pytest.mark.parametrize(
    "query",
    [
        "request_id=abc",
        "request_id=0",
        "needs_reassignment=maybe",
        "unknown=123",
        "status=",
        "status=ACTIVE",
        "status=unknown",
        "status=active%20",
        "status=active&status=active",
        "status=active%20OR%201%3D1",
    ],
)
def test_invalid_booking_filters_return_400(client, query):
    """Reject invalid or unsupported booking filters."""

    response = client.get(f"/api/bookings?{query}")

    assert response.status_code == 400
    assert response.get_json()["error"] == {
        "code": "invalid_request", "message": "Invalid booking request or filter."
    }


def test_cancel_unknown_booking_returns_404(client):
    """Reject cancellation when the booking does not exist."""

    response = client.patch(
        "/api/bookings/999",
        json={"status": "cancelled"},
    )

    assert response.status_code == 404
    assert response.get_json()["error"]["code"] == "booking_not_found"


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"status": "active"},
        {"status": "unknown"},
        {"status": 123},
        {"status": "cancelled", "centre_id": 2},
        [],
    ],
)
def test_invalid_cancellation_is_rejected(
    client, booking_records, payload
):
    """Reject invalid updates without modifying the booking."""

    booking = booking_records[0]
    url = f"/api/bookings/{booking['id']}"

    response = client.patch(url, json=payload)

    assert response.status_code == 400
    assert response.get_json()["error"]["code"] == "invalid_request"

    # The booking must still be active.
    with_client = client.get(f"/api/bookings/{booking['id']}")

    assert with_client.status_code == 200
    assert with_client.get_json()["status"] == "active"


def test_invalid_json_cancellation_returns_400(client, booking_records):
    """Reject malformed JSON without changing the booking."""

    booking_id = booking_records[0]["id"]

    response = client.patch(
        f"/api/bookings/{booking_id}",
        data="{invalid",
        content_type="application/json",
    )

    assert response.status_code == 400
    assert response.get_json()["error"]["code"] == "invalid_request"


def test_cancelled_request_can_be_booked_again(client, booking_records):
    """A cancelled booking must not block a later valid booking."""

    booking = booking_records[0]

    cancelled = client.patch(
        f"/api/bookings/{booking['id']}",
        json={"status": "cancelled"},
    )

    assert cancelled.status_code == 200

    # Book the same request at the second centre.
    response = client.post(
        "/api/bookings",
        json={
            "request_id": booking["request_id"],
            "centre_id": booking_records[1]["centre_id"],
        },
    )

    assert response.status_code == 201
    assert response.get_json()["status"] == "active"


def create_timestamp_booking(app, client, valid_payload):
    """Create a fictional booking for deterministic clock tests."""
    with app.app_context():
        db = get_db()
        seed_cooling_centres(get_session())
        centre_id = db.execute(
            "SELECT id FROM cooling_centres WHERE name = ?",
            ("Cooling Centre A",),
        ).fetchone()["id"]

    support_request = client.post("/api/requests", json=valid_payload)
    assert support_request.status_code == 201
    response = client.post(
        "/api/bookings",
        json={
            "request_id": support_request.get_json()["id"],
            "centre_id": centre_id,
        },
    )
    assert response.status_code == 201
    return response.get_json()


def timestamp_booking_state(app, client, booking):
    """Read the persisted booking and its centre's available places."""
    with app.app_context():
        stored = dict(get_db().execute(
            "SELECT * FROM bookings WHERE id = ?", (booking["id"],)
        ).fetchone())
    response = client.get("/api/centres")
    assert response.status_code == 200
    centre = next(
        centre for centre in response.get_json()
        if centre["id"] == booking["centre_id"]
    )
    return stored, centre["available_places"]


def test_booking_creation_uses_millisecond_utc(app, client, valid_payload):
    """Store identical millisecond UTC timestamps when creating a booking."""
    with patch(
        "backend.timestamps.datetime",
        wraps=datetime,
    ) as clock:
        clock.now.return_value = datetime(
            2026, 1, 2, 3, 4, 5, 123456, tzinfo=timezone.utc
        )
        booking = create_timestamp_booking(app, client, valid_payload)

    assert booking["created_at"] == "2026-01-02T03:04:05.123Z"
    assert booking["updated_at"] == booking["created_at"]
    stored, available = timestamp_booking_state(app, client, booking)
    assert stored == booking
    assert available == 9


@pytest.mark.parametrize(
    "created_time, cancelled_time, legacy_timestamp, expected",
    [
        (
            "2026-01-02T03:04:05.100100Z",
            "2026-01-02T03:04:05.200900Z",
            None,
            "2026-01-02T03:04:05.200Z",
        ),
        (
            "2026-01-02T03:04:05.123100Z",
            "2026-01-02T03:04:05.123900Z",
            None,
            "2026-01-02T03:04:05.124Z",
        ),
        (
            "2026-01-02T03:04:05.123456Z",
            "2026-01-02T03:04:05.123456Z",
            None,
            "2026-01-02T03:04:05.124Z",
        ),
        (
            "2026-01-02T03:04:05.123456Z",
            "2026-01-02T03:04:04.999999Z",
            None,
            "2026-01-02T03:04:05.124Z",
        ),
        (
            "2026-01-02T03:04:05Z",
            "2026-01-02T03:04:05.000900Z",
            "2026-01-02T03:04:05Z",
            "2026-01-02T03:04:05.001Z",
        ),
    ],
    ids=[
        "same-second",
        "same-millisecond",
        "unchanged-clock",
        "backwards-clock",
        "legacy-whole-seconds",
    ],
)
def test_cancellation_timestamp_advances(
    app, client, valid_payload,
    created_time, cancelled_time, legacy_timestamp, expected,
):
    """Advance persisted cancellation time without changing creation time."""
    with patch(
        "backend.timestamps.datetime",
        wraps=datetime,
    ) as clock:
        clock.now.return_value = datetime.fromisoformat(created_time)
        booking = create_timestamp_booking(app, client, valid_payload)

        if legacy_timestamp is not None:
            with app.app_context():
                db = get_db()
                db.execute(
                    "UPDATE bookings SET created_at = ?, updated_at = ? WHERE id = ?",
                    (legacy_timestamp, legacy_timestamp, booking["id"]),
                )
                db.commit()

        before, available_before = timestamp_booking_state(app, client, booking)
        clock.now.return_value = datetime.fromisoformat(cancelled_time)
        response = client.patch(
            f"/api/bookings/{booking['id']}", json={"status": "cancelled"}
        )

    assert response.status_code == 200
    cancelled = response.get_json()
    stored, available_after = timestamp_booking_state(app, client, booking)
    assert cancelled["updated_at"] == expected
    assert datetime.fromisoformat(cancelled["updated_at"]) > datetime.fromisoformat(
        before["updated_at"]
    )
    assert cancelled["created_at"] == before["created_at"]
    assert cancelled["status"] == "cancelled"
    assert cancelled["id"] == booking["id"]
    assert stored == cancelled
    assert available_before == 9
    assert available_after == available_before + 1


def test_repeated_cancellation_preserves_time_and_capacity(
    app, client, valid_payload,
):
    """Keep the full cancelled record unchanged even when the clock advances."""
    with patch(
        "backend.timestamps.datetime",
        wraps=datetime,
    ) as clock:
        clock.now.return_value = datetime(
            2026, 1, 2, 3, 4, 5, 100000, tzinfo=timezone.utc
        )
        booking = create_timestamp_booking(app, client, valid_payload)
        _, available_before = timestamp_booking_state(app, client, booking)
        url = f"/api/bookings/{booking['id']}"

        clock.now.return_value = datetime(
            2026, 1, 2, 3, 4, 6, 200000, tzinfo=timezone.utc
        )
        first = client.patch(url, json={"status": "cancelled"})
        assert first.status_code == 200
        first_stored, available_first = timestamp_booking_state(app, client, booking)

        clock.now.return_value = datetime(
            2030, 1, 2, 3, 4, 5, tzinfo=timezone.utc
        )
        second = client.patch(url, json={"status": "cancelled"})

    assert second.status_code == 200
    second_stored, available_second = timestamp_booking_state(app, client, booking)
    assert second.get_json() == first.get_json()
    assert second_stored == first_stored == first.get_json()
    assert second_stored["created_at"] == booking["created_at"]
    assert available_first == available_before + 1 == 10
    assert available_second == available_first
