import sqlite3

import pytest

from backend.heatshield_api import create_app


@pytest.fixture
def db_path(tmp_path):
    """Give every test its own temporary SQLite file."""
    return tmp_path / "test.sqlite3"


@pytest.fixture
def app(db_path):
    return create_app({"TESTING": True, "DATABASE": str(db_path)})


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
