"""Exercise documentation opt-ins and local boundaries without granting API access."""

import json
import re
import sqlite3
from contextlib import closing

import pytest

from auth_helpers import staff_headers
from backend.heatshield_api import create_app


@pytest.fixture
def interactive(app):
    app.config.update(API_DOCS_ENABLED=True, API_DOCS_INTERACTIVE=True, DEBUG=True)
    return app


def configuration(response):
    match = re.search(
        r'<script id="swagger-config" type="application/json">(.*?)</script>',
        response.get_data(as_text=True),
        re.S,
    )
    assert match
    return json.loads(match.group(1))


@pytest.mark.parametrize(
    "docs,interactive,debug,testing,expected",
    [
        (False, False, False, True, 404),
        (False, True, True, True, 404),
        (True, False, False, True, 200),
        (True, False, True, False, 200),
        (True, True, True, True, 200),
        (True, True, True, False, 200),
        (True, True, False, True, 404),
        (True, True, False, False, 404),
        (True, False, False, False, 404),
    ],
)
@pytest.mark.parametrize("path", ["/api/docs/", "/api/openapi.json"])
def test_interactive_requires_both_opt_ins_and_real_debug_mode(
    app, client, docs, interactive, debug, testing, expected, path
):
    app.config.update(
        API_DOCS_ENABLED=docs,
        API_DOCS_INTERACTIVE=interactive,
        DEBUG=debug,
        TESTING=testing,
    )
    with client.get(path) as response:
        assert response.status_code == expected
        assert response.headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize(
    "peer,host",
    [
        ("127.0.0.1", "localhost"),
        ("127.0.0.1", "localhost:5000"),
        ("127.2.3.4", "127.2.3.4:5000"),
        ("::1", "[::1]:5000"),
        ("::1", "localhost:5000"),
    ],
)
def test_interactive_accepts_real_loopback_connections(interactive, client, peer, host):
    with client.get(
        "/api/docs/", environ_overrides={"REMOTE_ADDR": peer, "HTTP_HOST": host}
    ) as response:
        assert response.status_code == 200
        config = configuration(response)
        assert config["interactive"] is True
        assert set(config["supportedSubmitMethods"]) == {
            "get",
            "post",
            "patch",
            "delete",
        }
        assert config["persistAuthorization"] is False
        assert config["queryConfigEnabled"] is False
        assert config["withCredentials"] is False
        assert config["validatorUrl"] is None


@pytest.mark.parametrize(
    "peer,host",
    [
        ("192.0.2.10", "localhost"),
        ("198.51.100.2", "127.0.0.1"),
        ("::", "[::1]"),
        ("2001:db8::1", "[::1]"),
        ("", "localhost"),
        ("127.0.0.1, 192.0.2.1", "localhost"),
        ("127.1", "localhost"),
        ("127.0.0.1", "rebinding.example"),
        ("127.0.0.1", "localhost.example"),
        ("127.0.0.1", "localhost."),
        ("127.0.0.1", "localhost@evil.example"),
        ("127.0.0.1", "evil@localhost"),
        ("127.0.0.1", "127.0.0.1.evil.example"),
        ("127.0.0.1", "127.1"),
        ("127.0.0.1", "2130706433"),
        ("127.0.0.1", "0177.0.0.1"),
        ("127.0.0.1", "0.0.0.0"),
        ("127.0.0.1", "[::1]junk"),
        ("127.0.0.1", "[::1%25lo0]"),
        ("127.0.0.1", "localhost:0"),
        ("127.0.0.1", "localhost:65536"),
        ("127.0.0.1", "localhost:abc"),
        ("127.0.0.1", "localhost:5000:6000"),
        ("127.0.0.1", " localhost"),
        ("127.0.0.1", "localhost "),
        ("127.0.0.1", "localhost,evil.example"),
        ("127.0.0.1", ""),
    ],
)
@pytest.mark.parametrize("path", ["/api/docs/", "/api/openapi.json"])
def test_interactive_refuses_nonlocal_or_malformed_origin(
    interactive, client, peer, host, path
):
    with client.get(
        path, environ_overrides={"REMOTE_ADDR": peer, "HTTP_HOST": host}
    ) as response:
        assert response.status_code == 404


@pytest.mark.parametrize(
    "header,value",
    [
        ("Forwarded", "for=127.0.0.1;host=localhost;proto=http"),
        ("X-Forwarded-For", "127.0.0.1"),
        ("X-Forwarded-Host", "localhost"),
        ("X-Forwarded-Proto", "http"),
        ("X-Forwarded-Port", "5000"),
        ("X-Forwarded-Prefix", "/"),
        ("X-Real-IP", "127.0.0.1"),
        ("Origin", "http://evil.example"),
        ("Origin", "null"),
    ],
)
def test_interactive_never_accepts_forwarding_headers_as_local_evidence(
    interactive, client, header, value
):
    for peer in ("127.0.0.1", "192.0.2.1"):
        with client.get(
            "/api/docs/",
            headers={header: value},
            environ_overrides={"REMOTE_ADDR": peer},
        ) as response:
            assert response.status_code == 404


def test_interactive_environment_flag_does_not_replace_docs_opt_in(
    monkeypatch, db_path
):
    monkeypatch.setenv("HEATSHIELD_API_DOCS_INTERACTIVE", "1")
    monkeypatch.delenv("HEATSHIELD_API_DOCS", raising=False)
    application = create_app({"TESTING": True, "DEBUG": True, "DATABASE": str(db_path)})
    try:
        assert application.config["API_DOCS_INTERACTIVE"] is True
        with application.test_client().get("/api/docs/") as response:
            assert response.status_code == 404
    finally:
        application.extensions["heatshield_engine"].dispose()


def test_interactive_uses_only_pinned_local_assets_and_security_headers(
    interactive, client
):
    with client.get(
        "/api/docs/?url=https://evil.example/spec&configUrl=https://evil.example/config"
    ) as response:
        assert response.status_code == 200
        html = response.get_data(as_text=True)
        config = configuration(response)
        assert config["url"] == "/api/openapi.json"
        assert "evil.example" not in html
        assert "https://cdn" not in html
        assert "development database" in html
        assert "fictional" in html and "production" in html
        assert "persistAuthorization" in html
        assert interactive.config["API_JWT_SECRET"] not in html
        assert (
            "curl: () => null" in html
        )  # Do not expose bearer tokens in evidence snippets.
        policy = response.headers["Content-Security-Policy"]
        assert "'nonce-" in policy and "'unsafe-eval'" not in policy
        assert "connect-src 'self'" in policy
        assert "frame-ancestors 'none'" in policy
        assert "base-uri 'none'" in policy
        assert response.headers["Referrer-Policy"] == "no-referrer"
        assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert response.headers["X-Frame-Options"] == "DENY"
        assert response.headers["Cache-Control"] == "no-store"
        assert response.headers["X-Request-ID"]
        assets = re.findall(r'(?:src|href)="(/api/docs/assets/[^"]+)"', html)
        assert len(assets) == 3
    for path in assets:
        with client.get(path) as response:
            assert response.status_code == 200
            assert response.headers["Cache-Control"] == "no-store"
        with client.get(
            path, environ_overrides={"REMOTE_ADDR": "192.0.2.1"}
        ) as response:
            assert response.status_code == 404
        interactive.config["API_DOCS_ENABLED"] = False
        with client.get(path) as response:
            assert response.status_code == 404
        interactive.config["API_DOCS_ENABLED"] = True
    with client.get("/api/docs/assets/unknown.js") as response:
        assert response.status_code == 404


def test_interactive_execution_preserves_real_api_permissions_and_database_state(
    interactive, client, db_path, valid_payload
):
    with client.get("/api/docs/") as response:
        assert response.status_code == 200
    with client.get("/api/health") as response:
        assert response.status_code == 200

    def snapshot():
        with closing(sqlite3.connect(db_path)) as connection:
            return (
                connection.execute("SELECT * FROM support_requests").fetchall(),
                connection.execute("SELECT * FROM audit_logs").fetchall(),
            )

    original = snapshot()
    viewer = staff_headers(interactive, "fictional-viewer", ["requests:read"])
    editor = staff_headers(
        interactive, "fictional-editor", ["requests:read", "requests:write"]
    )
    for headers, payload, status in [
        ({}, valid_payload, 401),
        ({"Authorization": "Bearer fictional-invalid"}, valid_payload, 401),
        (viewer, valid_payload, 403),
        (editor, {**valid_payload, "resident_name": ""}, 400),
    ]:
        with client.post("/api/requests", headers=headers, json=payload) as response:
            assert response.status_code == status
            assert response.headers["X-Request-ID"]
        assert snapshot() == original
    with client.post("/api/requests", headers=editor, json=valid_payload) as response:
        assert response.status_code == 201
        request_id = response.get_json()["id"]
    with client.get(f"/api/requests/{request_id}", headers=viewer) as response:
        assert response.status_code == 200
        assert response.get_json()["resident_name"] == valid_payload["resident_name"]
    current = snapshot()
    assert len(current[0]) == 1
    assert (
        current[1] == original[1]
    )  # Request creation has no audit event in this contract.
    with client.get(f"/api/requests/{request_id}") as response:
        assert response.status_code == 401
    assert snapshot() == current


@pytest.mark.parametrize(
    "path",
    ["/api/docs", "/api/docs/", "/api/openapi.json", "/api/docs/assets/swagger-ui.css"],
)
def test_documentation_aliases_do_not_redirect_around_access_checks(
    interactive, client, path
):
    with client.get(
        path,
        environ_overrides={"REMOTE_ADDR": "192.0.2.1", "HTTP_HOST": "evil.example"},
    ) as response:
        assert response.status_code == 404
        assert "Location" not in response.headers
        assert response.headers["Cache-Control"] == "no-store"
    interactive.config["API_DOCS_ENABLED"] = False
    with client.get(path) as response:
        assert response.status_code == 404
        assert "Location" not in response.headers


@pytest.mark.parametrize(
    "path", ["/api/docs/assets//swagger-ui.css", "/api//docs/", "/api//openapi.json"]
)
def test_malformed_documentation_paths_never_redirect_credentials(
    interactive, client, path
):
    with client.get(path) as response:
        assert response.status_code == 404
        assert "Location" not in response.headers


@pytest.mark.parametrize("debug", ["false", "true", 1])
def test_interactive_requires_boolean_development_configuration(
    interactive, client, debug
):
    interactive.config["DEBUG"] = debug
    with client.get("/api/docs/") as response:
        assert response.status_code == 404


def test_head_and_proxy_middleware_cannot_bypass_local_documentation_gate(
    interactive, client
):
    with client.head(
        "/api/docs/", environ_overrides={"REMOTE_ADDR": "192.0.2.1"}
    ) as response:
        assert response.status_code == 404
    with client.get(
        "/api/docs/",
        environ_overrides={"werkzeug.proxy_fix.orig": {"REMOTE_ADDR": "192.0.2.1"}},
    ) as response:
        assert response.status_code == 404
    with client.get("/api/docs/", headers={"Origin": "http://localhost"}) as response:
        assert response.status_code == 200
