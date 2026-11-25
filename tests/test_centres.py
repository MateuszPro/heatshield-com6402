# This file tests the cooling centre API.
# It checks that Flask returns centre information from SQLite.
# It also checks that closed centres have no available places.
# The tests use a temporary database.

import pytest

from db_helpers import get_db
from backend.heatshield_api.db import get_session
from backend.heatshield_api.seed import seed_cooling_centres

# Use the shared authorised client for centre behaviour tests.
pytestmark = pytest.mark.usefixtures("authorised_client")

def test_get_centres_returns_empty_list(client):
    """Return an empty list when no centres exist."""

    response = client.get("/api/centres")

    assert response.status_code == 200
    assert response.get_json() == []


def test_get_centres_returns_seeded_centres(app, client):
    """Return the fictional centres with their availability."""

    with app.app_context():
        seed_cooling_centres(get_session())

    response = client.get("/api/centres")

    assert response.status_code == 200

    centres = response.get_json()

    assert len(centres) == 3

    assert centres[0]["name"] == "Cooling Centre A"
    assert centres[0]["capacity"] == 10
    assert centres[0]["available_places"] == 10

    assert centres[2]["name"] == "Cooling Centre C"
    assert centres[2]["is_open"] is False
    assert centres[2]["available_places"] == 0


def test_availability_counts_only_active_bookings(app, client, valid_payload):
    """Check that only active bookings reduce available places."""

    with app.app_context():
        seed_cooling_centres(get_session())

        centre_id = get_db().execute(
            "SELECT id FROM cooling_centres WHERE name = ?",
            ("Cooling Centre A",),
        ).fetchone()["id"]

    # Create two fictional support requests.
    first = client.post("/api/requests", json=valid_payload).get_json()
    second = client.post("/api/requests", json=valid_payload).get_json()

    with app.app_context():
        connection = get_db()
        timestamp = "2026-11-20T12:00:00Z"

        connection.executemany(
            """
            INSERT INTO bookings
            (request_id, centre_id, status, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            [
                (first["id"], centre_id, "active", timestamp, timestamp),
                (second["id"], centre_id, "cancelled", timestamp, timestamp),
            ],
        )

        connection.commit()

    response = client.get("/api/centres")

    centre = next(
        centre
        for centre in response.get_json()
        if centre["id"] == centre_id
    )

    assert response.status_code == 200
    assert centre["available_places"] == 9
