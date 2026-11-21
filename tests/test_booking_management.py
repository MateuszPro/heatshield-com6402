
# This file tests booking retrieval, filtering and cancellation.
# It checks successful operations and invalid requests.
# It verifies that cancellation releases capacity.
# It also checks that cancelling twice does not change a booking again.
# All tests use fictional residents and a temporary SQLite database.

import pytest

from backend.heatshield_api.db import get_db
from backend.heatshield_api.seed import seed_cooling_centres

@pytest.fixture(autouse=True)
def authenticated_booking_requests(authorised_client):
    """Use an authorised client for booking behaviour tests."""

@pytest.fixture
def booking_records(app, client, valid_payload):
    """Create two bookings for testing management operations."""

    # Prepare two cooling centres.
    with app.app_context():
        seed_cooling_centres(get_db())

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
        "centre_id=-1",
        "needs_reassignment=maybe",
        "unknown=123",
        "request_id=" + "9" * 5000,
        "centre_id=" + "9" * 5000,
    ],
)
def test_invalid_booking_filters_return_400(client, query):
    """Reject invalid or unsupported booking filters."""

    response = client.get(f"/api/bookings?{query}")

    assert response.status_code == 400
    assert response.get_json()["error"]["code"] == "invalid_request"


def test_cancel_booking_releases_capacity(
    app, client, booking_records
):
    """Cancel a booking and release its reserved place."""

    booking = booking_records[0]

    # The first booking uses one place at Centre A.
    before = client.get("/api/centres").get_json()
    centre_before = next(
        c for c in before if c["id"] == booking["centre_id"]
    )

    assert centre_before["available_places"] == 9

    response = client.patch(
        f"/api/bookings/{booking['id']}",
        json={"status": "cancelled"},
    )

    assert response.status_code == 200

    cancelled = response.get_json()

    assert cancelled["status"] == "cancelled"
    assert cancelled["id"] == booking["id"]

    # Cancellation restores the available place.
    after = client.get("/api/centres").get_json()
    centre_after = next(
        c for c in after if c["id"] == booking["centre_id"]
    )

    assert centre_after["available_places"] == 10

    # The original booking remains in the database.
    with app.app_context():
        row = get_db().execute(
            "SELECT status FROM bookings WHERE id = ?",
            (booking["id"],),
        ).fetchone()

    assert row["status"] == "cancelled"


def test_cancelling_twice_returns_same_booking(client, booking_records):
    """Repeated cancellation must not change the booking again."""

    booking_id = booking_records[0]["id"]
    url = f"/api/bookings/{booking_id}"

    first = client.patch(url, json={"status": "cancelled"})
    second = client.patch(url, json={"status": "cancelled"})

    assert first.status_code == 200
    assert second.status_code == 200
    assert second.get_json() == first.get_json()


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


def test_cancellation_clears_reassignment_flag(
    app, client, booking_records
):
    """Cancelled bookings should no longer require reassignment."""

    booking_id = booking_records[0]["id"]

    with app.app_context():
        db = get_db()
        db.execute(
            "UPDATE bookings SET needs_reassignment = 1 WHERE id = ?",
            (booking_id,),
        )
        db.commit()

    response = client.patch(
        f"/api/bookings/{booking_id}",
        json={"status": "cancelled"},
    )

    assert response.status_code == 200
    assert response.get_json()["needs_reassignment"] is False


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
