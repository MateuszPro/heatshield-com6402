# This file provides shared fixtures for automated tests.
# Each test uses a temporary SQLite database.
# Behaviour tests can use a fictional authenticated staff member.
# Security tests can still use the normal unauthenticated client.

from datetime import datetime, timedelta, timezone

import jwt
import sqlite3

import pytest

from backend.heatshield_api import create_app


@pytest.fixture
def db_path(tmp_path):
    """Give every test its own temporary SQLite file."""
    return tmp_path / "test.sqlite3"


@pytest.fixture
def app(db_path):
    """Create a Flask application with test-only settings."""

    return create_app({
        "TESTING": True,
        "DATABASE": str(db_path),
        "API_JWT_SECRET": "heatshield-test-secret-not-for-production",
        "API_JWT_ISSUER": "heatshield-django",
        "API_JWT_AUDIENCE": "heatshield-flask",
    })


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def valid_payload():
    """A fictional resident, as required by the API contract's privacy rules."""
    return {
        "resident_name": "Test Resident",
        "phone_number": "07700 900123",
        "town_city": "Bolton",
        "area": "Town Centre",
        "category": "cooling_space",
    }


@pytest.fixture
def make_request(client, valid_payload):
    """Create a fictional support request through the API and return its JSON."""

    def create(**overrides):
        response = client.post("/api/requests", json={**valid_payload, **overrides})
        assert response.status_code == 201, response.get_json()
        return response.get_json()

    return create


@pytest.fixture
def saved_requests(db_path):
    """Read support requests straight from the SQLite file."""

    def read():
        connection = sqlite3.connect(db_path)
        connection.row_factory = sqlite3.Row
        try:
            return [
                dict(row)
                for row in connection.execute(
                    "SELECT * FROM support_requests ORDER BY id"
                )
            ]
        finally:
            connection.close()

    return read



@pytest.fixture
def auth_headers(app):
    """Create authentication headers for a fictional staff member."""

    now = datetime.now(timezone.utc)

    # Create a short-lived token with request and booking permissions.
    token = jwt.encode(
        {
            "sub": "test-staff-1",
            "iss": app.config["API_JWT_ISSUER"],
            "aud": app.config["API_JWT_AUDIENCE"],
            "iat": now,
            "exp": now + timedelta(minutes=5),
            "permissions": [
                "bookings:read",
                "bookings:write",
                "requests:read",
                "requests:write",
            ],
        },
        app.config["API_JWT_SECRET"],
        algorithm="HS256",
    )

    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def authorised_client(client, auth_headers):
    """Add valid staff authentication to a Flask test client."""

    # All requests from this client include the staff token.
    client.environ_base["HTTP_AUTHORIZATION"] = (
        auth_headers["Authorization"]
    )

    return client
