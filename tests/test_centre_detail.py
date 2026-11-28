"""Retrieve one centre using the same live availability as the centre list.

Every test uses the isolated database provided by the shared Flask fixtures.
"""

import jwt
import pytest

from backend.heatshield_api.db import get_session
from backend.heatshield_api.seed import seed_cooling_centres
from db_helpers import get_db


@pytest.fixture
def centres(app):
    with app.app_context():
        seed_cooling_centres(get_session())


def database_state(app):
    """Include history as well as business records when checking read-only use."""
    with app.app_context():
        connection = get_db()
        return {
            table: [tuple(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY id")]
            for table in (
                "support_requests", "cooling_centres", "bookings",
                "audit_logs", "duplicate_reviews",
            )
        }


@pytest.mark.parametrize("centre_id", [1, 2, 3])
def test_centre_detail_matches_list_without_changing_records(app, authorised_client, centres, centre_id):
    before = database_state(app)
    listed = authorised_client.get("/api/centres").get_json()

    response = authorised_client.get(f"/api/centres/{centre_id}")

    assert response.status_code == 200
    assert response.get_json() == next(centre for centre in listed if centre["id"] == centre_id)
    assert set(response.get_json()) == {
        "id", "name", "area", "opening_hours", "capacity", "is_open", "available_places", "is_archived",
        "address",
        "postcode",
        "latitude",
        "longitude",
        "location_source",
    }
    if centre_id == 3:
        assert response.get_json()["is_open"] is False
        assert response.get_json()["available_places"] == 0
    assert database_state(app) == before


@pytest.mark.parametrize("identifier", ["999", "9223372036854775807"])
def test_centre_detail_missing_id(authorised_client, centres, identifier):
    response = authorised_client.get(f"/api/centres/{identifier}")
    assert response.status_code == 404
    assert response.get_json()["error"]["code"] == "centre_not_found"


@pytest.mark.parametrize("identifier", [
    "0", "-1", "no-centre", "1.5", "true", "null", "9223372036854775808",
    "9" * 5000, "\u0661", "+1", "1e0",
], ids=["zero", "negative", "text", "decimal", "boolean", "null", "overflow",
        "oversized", "unicode-digit", "positive-sign", "exponent"])
def test_centre_detail_rejects_invalid_ids(authorised_client, identifier):
    response = authorised_client.get(f"/api/centres/{identifier}")
    assert response.status_code == 400
    assert response.get_json()["error"]["code"] == "invalid_request"


def test_centre_detail_accepts_leading_zero_id(authorised_client, centres):
    response = authorised_client.get("/api/centres/0001")
    assert response.status_code == 200
    assert response.get_json()["id"] == 1


@pytest.mark.parametrize("permissions, expected", [
    (None, 401), ([], 403), (["requests:read"], 403),
    (["bookings:write"], 403), (["bookings:read"], 200),
])
def test_centre_detail_requires_booking_read(app, auth_headers, centres, permissions, expected):
    headers = {}
    if permissions is not None:
        claims = jwt.decode(
            auth_headers["Authorization"].removeprefix("Bearer "),
            options={"verify_signature": False},
        )
        claims["permissions"] = permissions
        token = jwt.encode(claims, app.config["API_JWT_SECRET"], algorithm="HS256")
        headers["Authorization"] = f"Bearer {token}"

    response = app.test_client().get("/api/centres/1", headers=headers)

    assert response.status_code == expected
    if expected != 200:
        assert response.get_json()["error"]["code"] == (
            "unauthenticated" if expected == 401 else "forbidden"
        )


def test_centre_detail_availability_follows_active_bookings(authorised_client, centres, valid_payload):
    bookings = []
    for _ in range(2):
        request = authorised_client.post("/api/requests", json=valid_payload).get_json()
        response = authorised_client.post(
            "/api/bookings", json={"request_id": request["id"], "centre_id": 1},
        )
        assert response.status_code == 201
        bookings.append(response.get_json())

    assert authorised_client.get("/api/centres/1").get_json()["available_places"] == 8
    assert authorised_client.patch(
        f"/api/bookings/{bookings[0]['id']}", json={"status": "cancelled"},
    ).status_code == 200
    assert authorised_client.get("/api/centres/1").get_json()["available_places"] == 9

    assert authorised_client.post("/api/centres/1/close").status_code == 200
    response = authorised_client.get("/api/centres/1")
    assert response.status_code == 200
    assert response.get_json()["is_open"] is False
    assert response.get_json()["available_places"] == 0
    assert response.get_json() == authorised_client.get("/api/centres").get_json()[0]
