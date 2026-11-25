# This file tests the cooling-space booking API.
# It checks whether a valid booking can be created.
# A booking must reference an existing request and centre.
# A successful booking must reduce the available places.
# The tests use a temporary SQLite database.

import json

import pytest
from db_helpers import get_db
from backend.heatshield_api.db import get_session
from backend.heatshield_api.seed import seed_cooling_centres

# Use the shared authorised client for booking behaviour tests.
pytestmark = pytest.mark.usefixtures("authorised_client")


def test_create_booking_reserves_a_place(app, client, valid_payload):
    """Check that a valid booking reserves one place."""

    # Add the fictional cooling centres.
    with app.app_context():
        connection = get_db()
        seed_cooling_centres(get_session())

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


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"request_id": 1},
        {"centre_id": 1},
        {"request_id": 1, "centre_id": 1, "status": "active"},
    ],
)
def test_invalid_booking_data_returns_400(client, payload):
    """Reject missing, invalid or unexpected booking fields."""

    response = client.post("/api/bookings", json=payload)

    assert response.status_code == 400
    assert response.get_json()["error"]["code"] == "invalid_request"


@pytest.mark.parametrize("body, content_type", [
    (None, "application/json"),
    (b"{invalid", "application/json"),
    (b"null", "application/json"),
    (b"[]", "application/json"),
    (None, "text/plain"),
], ids=["missing", "malformed-json", "null", "list", "wrong-content-type"])
def test_booking_creation_requires_json_object(
    app, client, valid_payload, body, content_type,
):
    """Reject invalid bodies before creating bookings or successful audit events."""
    with app.app_context():
        seed_cooling_centres(get_session())
        centre_id = get_db().execute(
            "SELECT id FROM cooling_centres WHERE is_open = 1 ORDER BY id"
        ).fetchone()[0]
    created = client.post("/api/requests", json=valid_payload)
    assert created.status_code == 201
    if content_type == "text/plain":
        # The body would otherwise make a valid booking, so only the media type
        # prevents this write; a missing record cannot disguise that failure.
        body = json.dumps({"request_id": created.get_json()["id"], "centre_id": centre_id})

    response = client.post("/api/bookings", data=body, content_type=content_type)

    assert response.status_code == 400
    assert response.get_json()["error"]["code"] == "invalid_request"
    with app.app_context():
        db = get_db()
        assert db.execute("SELECT * FROM bookings").fetchall() == []
        assert db.execute("SELECT * FROM audit_logs").fetchall() == []
