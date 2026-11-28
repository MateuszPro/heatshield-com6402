"""Observed lifecycle wire contracts supplement all-route OpenAPI parity tests."""

import json

import pytest

from auth_helpers import staff_headers
from db_helpers import database_state
from test_centre_lifecycle import centre as centre
from test_centre_lifecycle import manager_headers as manager_headers
from test_interactive_documentation import configuration
from test_openapi_contract import assert_response, resolve, validate_value
from test_openapi_contract import specification as specification


OPERATIONS = [
    ("post", "/api/centres", {"name": "Fictional", "capacity": 1}),
    ("patch", "/api/centres/{centre_id}", {"capacity": 2}),
    ("post", "/api/centres/{centre_id}/reopen", {}),
    ("delete", "/api/centres/{centre_id}", {}),
]


@pytest.mark.parametrize("method,path,body", OPERATIONS)
def test_management_contract_preserves_authentication_and_transport_errors(
    app, client, manager_headers, centre, db_path, specification, method, path, body
):
    identifier = centre(is_open=False)
    url = path.format(centre_id=identifier)
    operation = specification["paths"][path][method]
    schema = operation["requestBody"]["content"]["application/json"]["schema"]
    validate_value(specification, schema, body)
    before = database_state(db_path)
    response = client.open(url, method=method)
    assert_response(specification, path, method, response, 401)
    viewer = staff_headers(app, "fictional-booking-viewer", ["bookings:read"])
    response = client.open(url, method=method, json=body, headers=viewer)
    assert_response(specification, path, method, response, 403)
    oversized = json.dumps(body).encode() + b" " * 32769
    response = client.open(
        url,
        method=method,
        data=oversized,
        content_type="application/json",
        headers=manager_headers,
    )
    assert_response(specification, path, method, response, 413)
    app.config["API_JWT_SECRET"] = None
    response = client.open(url, method=method, json=body, headers=manager_headers)
    assert_response(specification, path, method, response, 503)
    assert response.get_json()["error"]["code"] == "auth_unavailable"
    assert database_state(db_path) == before


def test_management_business_conflicts_and_empty_archive_response_match_schema(
    client, authorised_client, manager_headers, centre, db_path, specification
):
    identifier = centre()
    path = "/api/centres/{centre_id}"
    url = path.format(centre_id=identifier)
    response = client.patch(url, json={"capacity": -1}, headers=manager_headers)
    assert_response(specification, path, "patch", response, 400)
    response = client.delete(url, headers=manager_headers)
    assert_response(specification, path, "delete", response, 409)
    assert response.get_json()["error"]["code"] == "centre_must_be_closed"
    assert authorised_client.post(url + "/close").status_code == 200
    response = client.delete(url, headers=manager_headers)
    assert_response(specification, path, "delete", response, 204)
    assert response.get_data() == b""
    archived_response = resolve(
        specification, specification["paths"][path]["delete"]["responses"]["204"]
    )
    assert "content" not in archived_response
    header = resolve(specification, archived_response["headers"]["X-Request-ID"])
    validate_value(specification, header["schema"], response.headers["X-Request-ID"])
    before = database_state(db_path)
    response = client.post(url + "/reopen", headers=manager_headers)
    assert_response(specification, path + "/reopen", "post", response, 409)
    assert response.get_json()["error"]["code"] == "centre_archived"
    assert database_state(db_path) == before


def test_failed_creation_rolls_back_and_matches_safe_internal_error_schema(
    app, client, manager_headers, monkeypatch, db_path, specification
):
    from backend.heatshield_api.services import centre_service

    app.config["PROPAGATE_EXCEPTIONS"] = False
    before = database_state(db_path)
    reached = []

    def fail_audit(*args, **kwargs):
        reached.append(kwargs["action"])
        raise RuntimeError("Fictional private centre diagnostics must not escape")

    monkeypatch.setattr(centre_service, "record_audit_event", fail_audit)
    response = client.post(
        "/api/centres",
        json={"name": "Fictional", "capacity": 1},
        headers=manager_headers,
    )
    assert_response(specification, "/api/centres", "post", response, 500)
    assert response.get_json()["error"]["code"] == "internal_error"
    assert "private" not in response.get_data(as_text=True)
    assert reached == ["centre.created"]
    assert database_state(db_path) == before


def test_interactive_allowlist_contains_all_four_management_operations_and_archive_filter(
    app, client
):
    app.config.update(API_DOCS_ENABLED=True, API_DOCS_INTERACTIVE=True, DEBUG=True)
    with client.get("/api/docs/") as response:
        assert response.status_code == 200
        config = configuration(response)
    operations = {(item["path"], item["method"]): item for item in config["operations"]}
    for method, path, _body in OPERATIONS:
        assert operations[path, method] == {
            "path": path,
            "method": method,
            "protected": True,
            "query": [],
        }
    assert operations["/api/centres", "get"]["query"] == ["archived"]
    assert config["persistAuthorization"] is False
    assert config["queryConfigEnabled"] is False
    assert config["withCredentials"] is False
