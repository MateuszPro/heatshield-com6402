
# This file tests access control for the booking API.
# It checks that only authorised staff can use protected endpoints.
# It tests missing, invalid and expired authentication tokens.
# It also checks that authorised staff can manage bookings.
# All tests use fictional records and temporary databases.

from datetime import datetime, timedelta, timezone

import jwt
import pytest

from backend.heatshield_api.db import get_db
from backend.heatshield_api.seed import seed_cooling_centres


@pytest.fixture
def auth_app(app):
    """Configure test-only authentication settings."""

    app.config.update(
        API_JWT_SECRET="test-only-" + "a" * 64,
        API_JWT_ISSUER="heatshield-django",
        API_JWT_AUDIENCE="heatshield-flask",
    )

    return app


def make_token(app, permissions=None, **changes):
    """Create a signed token for a fictional staff member."""

    now = datetime.now(timezone.utc)

    payload = {
        "sub": "staff-1",
        "iss": app.config["API_JWT_ISSUER"],
        "aud": app.config["API_JWT_AUDIENCE"],
        "iat": now,
        "exp": now + timedelta(minutes=5),
        "permissions": permissions if permissions is not None else [
            "bookings:read",
            "bookings:write",
        ],
    }

    payload.update(changes)

    return jwt.encode(
        payload,
        app.config["API_JWT_SECRET"],
        algorithm="HS256",
    )


def bearer(token):
    """Create an HTTP Authorisation header."""

    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def booking_data(auth_app):
    """Create a centre and support request directly in test SQLite."""

    with auth_app.app_context():
        db = get_db()

        seed_cooling_centres(db)

        centre_id = db.execute(
            """
            SELECT id FROM cooling_centres
            WHERE name = ?
            """,
            ("Cooling Centre A",),
        ).fetchone()["id"]

        timestamp = "2026-11-20T12:00:00Z"

        cursor = db.execute(
            """
            INSERT INTO support_requests
            (resident_name, phone_number, town_city, area,
             category, priority, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "Test Resident",
                "07700 900123",
                "Bolton",
                "Town Centre",
                "cooling_space",
                "medium",
                timestamp,
                timestamp,
            ),
        )

        db.commit()

        return {
            "request_id": cursor.lastrowid,
            "centre_id": centre_id,
        }


@pytest.mark.parametrize(
    "method, path, payload",
    [
        ("GET", "/api/centres", None),
        ("GET", "/api/bookings", None),
        ("GET", "/api/bookings/1", None),
        (
            "POST",
            "/api/bookings",
            {"request_id": 1, "centre_id": 1},
        ),
        (
            "PATCH",
            "/api/bookings/1",
            {"status": "cancelled"},
        ),
    ],
)
def test_booking_endpoints_require_authentication(
    auth_app, client, method, path, payload
):
    """Reject requests that have no staff authentication."""

    response = client.open(
        path,
        method=method,
        json=payload,
    )

    assert response.status_code == 401
    assert response.get_json()["error"]["code"] == "unauthenticated"


@pytest.mark.parametrize(
    "changes",
    [
        {"exp": datetime(2020, 1, 1, tzinfo=timezone.utc)},
        {"aud": "another-application"},
        {"iss": "unknown-issuer"},
        {"sub": None},
    ],
)
def test_invalid_token_claims_are_rejected(
    auth_app, client, changes
):
    """Reject expired or incorrectly issued tokens."""

    token = make_token(auth_app, **changes)

    response = client.get(
        "/api/bookings",
        headers=bearer(token),
    )

    assert response.status_code == 401
    assert response.get_json()["error"]["code"] == "unauthenticated"


def test_invalid_token_signature_is_rejected(auth_app, client):
    """Reject tokens signed with the wrong secret."""

    now = datetime.now(timezone.utc)

    token = jwt.encode(
        {
            "sub": "staff-1",
            "iss": "heatshield-django",
            "aud": "heatshield-flask",
            "iat": now,
            "exp": now + timedelta(minutes=5),
            "permissions": ["bookings:read"],
        },
        "incorrect-" + "b" * 64,
        algorithm="HS256",
    )

    response = client.get(
        "/api/bookings",
        headers=bearer(token),
    )

    assert response.status_code == 401


def test_malformed_token_is_rejected(auth_app, client):
    """Reject an invalid Bearer token."""

    response = client.get(
        "/api/bookings",
        headers=bearer("not-a-valid-jwt"),
    )

    assert response.status_code == 401


@pytest.mark.parametrize(
    "method, path, permissions, payload",
    [
        ("GET", "/api/centres", ["bookings:write"], None),
        ("GET", "/api/bookings", ["bookings:write"], None),
        (
            "POST",
            "/api/bookings",
            ["bookings:read"],
            {"request_id": 1, "centre_id": 1},
        ),
        (
            "PATCH",
            "/api/bookings/1",
            ["bookings:read"],
            {"status": "cancelled"},
        ),
    ],
)
def test_insufficient_permissions_return_403(
    auth_app, client, method, path, permissions, payload
):
    """Reject staff who do not have the required permission."""

    token = make_token(auth_app, permissions=permissions)

    response = client.open(
        path,
        method=method,
        json=payload,
        headers=bearer(token),
    )

    assert response.status_code == 403
    assert response.get_json()["error"]["code"] == "forbidden"


def test_authorised_staff_can_manage_booking(
    auth_app, client, booking_data
):
    """Allow authorised staff to create, read and cancel bookings."""

    token = make_token(auth_app)
    headers = bearer(token)

    # Create an authorised booking.
    created = client.post(
        "/api/bookings",
        json=booking_data,
        headers=headers,
    )

    assert created.status_code == 201
    booking_id = created.get_json()["id"]

    # Read the booking.
    retrieved = client.get(
        f"/api/bookings/{booking_id}",
        headers=headers,
    )

    assert retrieved.status_code == 200
    assert retrieved.get_json()["id"] == booking_id

    # Cancel the booking.
    cancelled = client.patch(
        f"/api/bookings/{booking_id}",
        json={"status": "cancelled"},
        headers=headers,
    )

    assert cancelled.status_code == 200
    assert cancelled.get_json()["status"] == "cancelled"


def test_client_cannot_supply_staff_identity(
    auth_app, client, booking_data
):
    """Do not trust staff IDs provided in booking JSON."""

    token = make_token(auth_app)

    response = client.post(
        "/api/bookings",
        json={
            **booking_data,
            "staff_id": "another-user",
        },
        headers=bearer(token),
    )

    assert response.status_code == 400
    assert response.get_json()["error"]["code"] == "invalid_request"


def test_health_endpoint_remains_public(auth_app, client):
    """Allow health checks without a staff token."""

    response = client.get("/api/health")

    assert response.status_code == 200
