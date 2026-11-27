# These tests keep the local API reference opt-in and read-only.
# They use the existing temporary Flask database and never load browser assets.

import json
import re
from pathlib import Path

import pytest

from backend.heatshield_api import create_app


@pytest.mark.parametrize("path", ["/api/docs/", "/api/openapi.json"])
@pytest.mark.parametrize("settings,expected", [
    ({}, 404),
    ({"API_DOCS_ENABLED": True, "TESTING": False, "DEBUG": False}, 404),
    ({"API_DOCS_ENABLED": False, "DEBUG": True}, 404),
    ({"API_DOCS_ENABLED": True}, 200),
    ({"API_DOCS_ENABLED": True, "TESTING": False, "DEBUG": True}, 200),
])
def test_docs_require_opt_in_and_development_or_testing(app, client, path, settings, expected):
    app.config.update(API_DOCS_ENABLED=False, DEBUG=False)
    app.config.update(settings)
    with client.get(path) as response:
        assert response.status_code == expected
        if expected == 200:
            assert response.headers["Cache-Control"] == "no-store"
            assert response.headers["X-Content-Type-Options"] == "nosniff"


def test_docs_environment_opt_in_is_read_at_app_creation(monkeypatch, db_path):
    monkeypatch.setenv("HEATSHIELD_API_DOCS", "1")
    app = create_app({"TESTING": True, "DATABASE": str(db_path)})
    with app.test_client().get("/api/docs/") as response:
        assert response.status_code == 200
    # Turning off debug/testing must close documentation even after startup.
    app.config.update(TESTING=False, DEBUG=False)
    with app.test_client().get("/api/docs/") as response:
        assert response.status_code == 404
    with app.test_client().get("/api/openapi.json") as response:
        assert response.status_code == 404


def test_spec_serves_only_the_static_contract(app, client):
    app.config["API_DOCS_ENABLED"] = True
    path = Path(__file__).resolve().parents[1] / "docs" / "openapi.json"
    with client.get("/api/openapi.json") as response:
        assert response.status_code == 200
        assert response.mimetype == "application/json"
        assert response.get_json() == json.loads(path.read_text(encoding="utf-8"))
        assert app.config["API_JWT_SECRET"] not in response.get_data(as_text=True)


def test_swagger_is_read_only_and_does_not_send_specs_to_an_external_validator(app, client):
    app.config["API_DOCS_ENABLED"] = True
    with client.get("/api/docs/?url=https://example.invalid/untrusted.json") as response:
        assert response.status_code == 200
        html = response.get_data(as_text=True)
        match = re.search(r'<script id="swagger-config" type="application/json">(.*?)</script>', html, re.S)
        assert match
        config = json.loads(match.group(1))
        assert config["url"] == "/api/openapi.json"
        assert config["supportedSubmitMethods"] == []
        assert config["tryItOutEnabled"] is False
        assert config["validatorUrl"] is None
        assert config["persistAuthorization"] is False
        assert config["queryConfigEnabled"] is False
        assert config["withCredentials"] is False
        assert "authorizeBtn: () => null" in html
        assert "authorizeOperationBtn: () => null" in html
        assert "authorizationPopup: () => null" in html
        assert "requestInterceptor" in html and 'request.credentials = "omit"' in html
        assert 'request.method = "GET"' in html
        assert 'request.headers = {Accept: "application/json"}' in html
        assert 'integrity="sha384-' in html
        assert "swagger-ui-dist@5.34.1" in html
        assert "untrusted.json" not in html
        assert app.config["API_JWT_SECRET"] not in html
        policy = response.headers["Content-Security-Policy"]
        assert "connect-src 'self'" in policy
        assert "frame-ancestors 'none'" in policy
        assert "object-src 'none'" in policy
        assert "'nonce-" in policy
        assert response.headers["Referrer-Policy"] == "no-referrer"


def test_opening_documentation_does_not_authorise_api_requests(app, client):
    app.config["API_DOCS_ENABLED"] = True
    with client.get("/api/docs/") as response:
        assert response.status_code == 200
    for path in ("/api/requests", "/api/reports/summary"):
        with client.get(path) as response:
            assert response.status_code == 401
            assert response.get_json()["error"]["code"] == "unauthenticated"
