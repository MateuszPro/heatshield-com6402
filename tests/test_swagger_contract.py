"""Keep the downloaded contract safe for same-origin interactive execution.

Existing contract tests already compare every route, permission and response.
These checks cover execution configuration and an observed transport rejection.
"""

import json

from db_helpers import database_state
from test_openapi_contract import METHODS, assert_response, resolve
from test_openapi_contract import specification as specification


def test_interactive_contract_has_no_external_execution_configuration(specification):
    assert [server["url"] for server in specification["servers"]] == ["/"]
    assert all("variables" not in server for server in specification["servers"])
    for path, item in specification["paths"].items():
        assert path.startswith("/api/")
        assert "servers" not in item
        for method, operation in item.items():
            if method in METHODS:
                assert "servers" not in operation
                assert "callbacks" not in operation


def test_interactive_parameters_cannot_supply_cookies_or_authorisation(specification):
    for item in specification["paths"].values():
        parameters = list(item.get("parameters", []))
        for method, operation in item.items():
            if method in METHODS:
                parameters.extend(operation.get("parameters", []))
        for parameter in parameters:
            parameter = resolve(specification, parameter)
            assert parameter["in"] in {"path", "query"}
            assert parameter["name"].lower() not in {"authorization", "cookie"}


def test_wire_size_rejection_matches_downloaded_contract_without_writing(
    app, client, authorised_client, valid_payload, db_path
):
    app.config["API_DOCS_ENABLED"] = True
    with client.get("/api/openapi.json") as response:
        assert response.status_code == 200
        contract = response.get_json()
    before = database_state(db_path)
    body = json.dumps(valid_payload).encode("ascii")
    limit = app.config["MAX_CONTENT_LENGTH"]
    assert len(body) < limit
    body += b" " * (limit + 1 - len(body))
    with authorised_client.post(
        "/api/requests", data=body, content_type="application/json"
    ) as response:
        result = assert_response(contract, "/api/requests", "post", response, 413)
        assert result["error"]["code"] == "request_too_large"
        assert response.headers["X-Request-ID"]
    assert database_state(db_path) == before
