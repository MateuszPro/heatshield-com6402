# Check the public health endpoint using a temporary test database.


def test_health_check_returns_ok(client):
    """Return a successful health response."""
    response = client.get("/api/health")

    assert response.status_code == 200
    assert response.get_json() == {"status": "ok"}
