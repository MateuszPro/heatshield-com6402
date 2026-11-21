# This file tests the cooling-space booking API.
# It checks whether a valid booking can be created.
# A booking must reference an existing request and centre.
# A successful booking must reduce the available places.
# The tests use a temporary SQLite database.

import pytest
from backend.heatshield_api.db import get_db
from backend.heatshield_api.seed import seed_cooling_centres

@pytest.fixture(autouse=True)
def authenticated_booking_requests(authorised_client):
    """Use an authorised client for booking behaviour tests."""


def test_create_booking_reserves_a_place(app, client, valid_payload):
    """Check that a valid booking reserves one place."""

    # Add the fictional cooling centres.
    with app.app_context():
        connection = get_db()
        seed_cooling_centres(connection)

        centre = connection.execute(
            "SELECT id FROM cooling_centres WHERE name = ?",
            ("Cooling Centre A",),
        ).fetchone()

        centre_id = centre["id"]

    # Create a support request using Jude's API.
    request_response = client.post(
        "/api/requests",
        json=valid_payload,
    )

    assert request_response.status_code == 201
    request_id = request_response.get_json()["id"]

    # Create a booking linked to the request and centre.
    response = client.post(
        "/api/bookings",
        json={
            "request_id": request_id,
            "centre_id": centre_id,
        },
    )

    # Check that the booking was created successfully.
    assert response.status_code == 201

    booking = response.get_json()

    assert booking["request_id"] == request_id
    assert booking["centre_id"] == centre_id
    assert booking["status"] == "active"
    assert booking["needs_reassignment"] is False

    # Check that the booking reduced available places.
    centres_response = client.get("/api/centres")
    centres = centres_response.get_json()

    booked_centre = next(
        centre for centre in centres
        if centre["id"] == centre_id
    )

    assert booked_centre["available_places"] == 9

def test_duplicate_active_booking_is_rejected(app, client, valid_payload):
    """Reject a second active booking for the same support request."""

    with app.app_context():
        seed_cooling_centres(get_db())

        centre_id = get_db().execute(
            "SELECT id FROM cooling_centres WHERE name = ?",
            ("Cooling Centre A",),
        ).fetchone()["id"]

    request_id = client.post(
        "/api/requests",
        json=valid_payload,
    ).get_json()["id"]

    booking_data = {
        "request_id": request_id,
        "centre_id": centre_id,
    }

    first = client.post("/api/bookings", json=booking_data)
    second = client.post("/api/bookings", json=booking_data)

    assert first.status_code == 201
    assert second.status_code == 409
    assert second.get_json()["error"]["code"] == "duplicate_active_booking"

    with app.app_context():
        count = get_db().execute(
            "SELECT COUNT(*) FROM bookings"
        ).fetchone()[0]

    assert count == 1


def test_booking_at_closed_centre_is_rejected(app, client, valid_payload):
    """Reject a booking when the selected centre is closed."""

    with app.app_context():
        seed_cooling_centres(get_db())

        centre_id = get_db().execute(
            "SELECT id FROM cooling_centres WHERE name = ?",
            ("Cooling Centre C",),
        ).fetchone()["id"]

    request_id = client.post(
        "/api/requests",
        json=valid_payload,
    ).get_json()["id"]

    response = client.post(
        "/api/bookings",
        json={
            "request_id": request_id,
            "centre_id": centre_id,
        },
    )

    assert response.status_code == 409
    assert response.get_json()["error"]["code"] == "centre_closed"

    with app.app_context():
        count = get_db().execute(
            "SELECT COUNT(*) FROM bookings"
        ).fetchone()[0]

    assert count == 0

def test_booking_at_full_centre_is_rejected(app, client, valid_payload):
    """Reject bookings when a centre has no available places."""

    with app.app_context():
        connection = get_db()
        seed_cooling_centres(connection)

        # Give Centre A a capacity of just one place.
        connection.execute(
            "UPDATE cooling_centres SET capacity = 1 WHERE name = ?",
            ("Cooling Centre A",),
        )
        connection.commit()

        centre_id = connection.execute(
            "SELECT id FROM cooling_centres WHERE name = ?",
            ("Cooling Centre A",),
        ).fetchone()["id"]

    # Create two separate support requests.
    first_request = client.post(
        "/api/requests", json=valid_payload
    ).get_json()

    second_request = client.post(
        "/api/requests", json=valid_payload
    ).get_json()

    # Both requests try to book the same centre.
    first = client.post(
        "/api/bookings",
        json={"request_id": first_request["id"], "centre_id": centre_id},
    )

    second = client.post(
        "/api/bookings",
        json={"request_id": second_request["id"], "centre_id": centre_id},
    )

    assert first.status_code == 201
    assert second.status_code == 409
    assert second.get_json()["error"]["code"] == "centre_full"

    # Confirm only one booking was saved.
    with app.app_context():
        count = get_db().execute(
            "SELECT COUNT(*) FROM bookings WHERE status = 'active'"
        ).fetchone()[0]

    assert count == 1

def test_non_cooling_request_cannot_create_booking(
    app, client, valid_payload
):
    """Only cooling-space requests can reserve a centre."""

    with app.app_context():
        seed_cooling_centres(get_db())

        centre_id = get_db().execute(
            "SELECT id FROM cooling_centres WHERE name = ?",
            ("Cooling Centre A",),
        ).fetchone()["id"]

    # Change the request category to a welfare visit.
    valid_payload["category"] = "welfare_visit"

    support_request = client.post(
        "/api/requests",
        json=valid_payload,
    ).get_json()

    response = client.post(
        "/api/bookings",
        json={
            "request_id": support_request["id"],
            "centre_id": centre_id,
        },
    )

    assert response.status_code == 409
    assert response.get_json()["error"]["code"] == "request_not_cooling_space"

    # No booking should be stored.
    with app.app_context():
        count = get_db().execute(
            "SELECT COUNT(*) FROM bookings"
        ).fetchone()[0]

    assert count == 0

@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"request_id": 1},
        {"centre_id": 1},
        {"request_id": "1", "centre_id": 1},
        {"request_id": True, "centre_id": 1},
        {"request_id": 0, "centre_id": 1},
        {"request_id": 1, "centre_id": -1},
        {"request_id": 1, "centre_id": 1, "status": "active"},
    ],
)
def test_invalid_booking_data_returns_400(client, payload):
    """Reject missing, invalid or unexpected booking fields."""

    response = client.post("/api/bookings", json=payload)

    assert response.status_code == 400
    assert response.get_json()["error"]["code"] == "invalid_request"

def test_unknown_support_request_returns_404(app, client):
    """Reject a booking when the support request does not exist."""

    with app.app_context():
        seed_cooling_centres(get_db())

        centre_id = get_db().execute(
            "SELECT id FROM cooling_centres WHERE name = ?",
            ("Cooling Centre A",),
        ).fetchone()["id"]

    response = client.post(
        "/api/bookings",
        json={"request_id": 999, "centre_id": centre_id},
    )

    assert response.status_code == 404
    assert response.get_json()["error"]["code"] == "request_not_found"


def test_unknown_centre_returns_404(client, valid_payload):
    """Reject a booking when the cooling centre does not exist."""

    support_request = client.post(
        "/api/requests",
        json=valid_payload,
    ).get_json()

    response = client.post(
        "/api/bookings",
        json={
            "request_id": support_request["id"],
            "centre_id": 999,
        },
    )

    assert response.status_code == 404
    assert response.get_json()["error"]["code"] == "centre_not_found"