# This file provides shared fixtures for automated tests.
# Each test uses a temporary SQLite database.
# Behaviour tests can use a fictional authenticated staff member.
# Security tests can still use the normal unauthenticated client.

import sqlite3

import pytest

from backend.heatshield_api import create_app
from auth_helpers import staff_headers
from db_helpers import close_inspection_db


@pytest.fixture
def db_path(tmp_path):
    """Give every test its own temporary SQLite file."""
    return tmp_path / "test.sqlite3"


@pytest.fixture
def app(db_path):
    """Create a Flask application with test-only settings."""

    application = create_app({
        "TESTING": True,
        "DATABASE": str(db_path),
        "API_JWT_SECRET": "heatshield-test-secret-not-for-production",
        "API_JWT_ISSUER": "heatshield-django",
        "API_JWT_AUDIENCE": "heatshield-flask",
    })
    application.teardown_appcontext(close_inspection_db)
    try:
        yield application
    finally:
        application.extensions['heatshield_engine'].dispose()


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

    # Create a short-lived token with request and booking permissions.
    return staff_headers(
        app, "test-staff-1",
        ["bookings:read", "bookings:write", "requests:read", "requests:write"],
    )


@pytest.fixture
def authorised_client(client, auth_headers):
    """Add valid staff authentication to a Flask test client."""

    # All requests from this client include the staff token.
    client.environ_base["HTTP_AUTHORIZATION"] = (
        auth_headers["Authorization"]
    )

    return client
