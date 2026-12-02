# These tests keep the OpenAPI contract aligned with the existing Flask API.
# Examples and real responses use fictional data in the shared temporary database.
# Business-rule tests remain in their existing suites; these checks detect schema drift.

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import jwt
import pytest
from openapi_schema_validator import OAS30Validator, oas30_format_checker
from openapi_spec_validator import OpenAPIV30SpecValidator

from auth_helpers import staff_headers
from backend.audit_values import AUDIT_ACTIONS
from backend.heatshield_api.db import get_session
from backend.heatshield_api.seed import seed_cooling_centres


METHODS = {"get", "post", "put", "patch", "delete", "head", "options", "trace"}


@pytest.fixture(scope="module")
def specification():
    path = Path(__file__).resolve().parents[1] / "docs" / "openapi.json"
    return json.loads(path.read_text(encoding="utf-8"))


def resolve(specification, value):
    """Resolve a document-local JSON pointer without a network request."""
    while isinstance(value, dict) and "$ref" in value:
        reference = value["$ref"]
        assert reference.startswith("#/"), reference
        value = specification
        for part in reference[2:].split("/"):
            value = value[part.replace("~1", "/").replace("~0", "~")]
    return value


def expanded_schema(specification, value):
    """Expand this contract's non-recursive local schemas for instance validation."""
    value = resolve(specification, value)
    if isinstance(value, dict):
        return {key: expanded_schema(specification, child) for key, child in value.items()}
    if isinstance(value, list):
        return [expanded_schema(specification, child) for child in value]
    return value


def validate_value(specification, schema, value):
    OAS30Validator(
        expanded_schema(specification, schema), format_checker=oas30_format_checker
    ).validate(value)


def dictionaries(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from dictionaries(child)
    elif isinstance(value, list):
        for child in value:
            yield from dictionaries(child)


def assert_response(specification, path, method, response, status):
    """Validate an observed body, media type and documented response headers."""
    assert response.status_code == status, response.get_data(as_text=True)
    documented = resolve(specification, specification["paths"][path][method]["responses"][str(status)])
    if status == 204:
        assert "content" not in documented
        assert response.get_data() == b""
        return None
    media = documented["content"][response.mimetype]
    body = response.get_json() if response.is_json else response.get_data(as_text=True)
    validate_value(specification, media["schema"], body)
    for name, header in documented.get("headers", {}).items():
        header = resolve(specification, header)
        # For example, the report's download header applies to CSV, not JSON.
        if name in response.headers:
            validate_value(specification, header["schema"], response.headers[name])
        else:
            assert not header.get("required", False)
    return body


def test_openapi_is_valid_and_all_references_are_local(specification):
    assert specification["openapi"] == "3.0.3"
    for value in dictionaries(specification):
        if "$ref" in value:
            resolve(specification, value)
    OpenAPIV30SpecValidator(specification).validate()


def test_documented_operations_match_routes_permissions_and_path_parameters(app, specification):
    documented = {
        (path, method)
        for path, item in specification["paths"].items()
        for method in item if method in METHODS
    }
    actual = set()
    bearer = specification["security"]
    assert len(bearer) == 1
    scheme_name, scopes = next(iter(bearer[0].items()))
    scheme = specification["components"]["securitySchemes"][scheme_name]
    assert (scheme["type"], scheme["scheme"], scheme["bearerFormat"]) == ("http", "bearer", "JWT")
    assert scopes == []  # Existing custom JWT permissions are not OAuth scopes.

    for rule in app.url_map.iter_rules():
        if rule.endpoint == "static" or rule.endpoint.startswith("documentation."):
            continue
        path = re.sub(r"<(?:(?:[^:<>]+):)?([^<>]+)>", r"{\1}", rule.rule)
        view = app.view_functions[rule.endpoint]
        permissions = getattr(view, "required_permissions", ())
        for method in rule.methods - {"HEAD", "OPTIONS"}:
            method = method.lower()
            actual.add((path, method))
            operation = specification["paths"][path][method]
            assert sorted(operation["x-required-permissions"]) == sorted(permissions)
            assert operation.get("security", bearer) == (bearer if permissions else [])
            parameters = specification["paths"][path].get("parameters", []) + operation.get("parameters", [])
            path_parameters = [resolve(specification, parameter) for parameter in parameters]
            path_parameters = [parameter for parameter in path_parameters if parameter["in"] == "path"]
            assert {parameter["name"] for parameter in path_parameters} == rule.arguments
            assert all(parameter["required"] for parameter in path_parameters)
            if permissions:
                assert {"401", "403", "503"} <= operation["responses"].keys()
    assert actual == documented


def test_documented_examples_match_their_schemas(specification):
    checked = 0
    for value in dictionaries(specification):
        if "schema" in value:
            examples = [value["example"]] if "example" in value else []
            for example in value.get("examples", {}).values():
                examples.append(resolve(specification, example)["value"])
            for example in examples:
                validate_value(specification, value["schema"], example)
                checked += 1
    for schema in specification["components"]["schemas"].values():
        for value in dictionaries(schema):
            if "example" in value:
                validate_value(specification, value, value["example"])
                checked += 1
    assert checked > 0


def test_centre_patch_distinguishes_removal_and_replacement_preconditions(specification):
    media = specification["paths"]["/api/centres/{centre_id}"]["patch"]["requestBody"]["content"]["application/json"]
    validator = OAS30Validator(expanded_schema(specification, media["schema"]))
    context = {"address": None, "postcode": "BL3 5AB"}
    point = {"latitude": 0, "longitude": -2.43, "location_source": "manual"}
    reviewed = {**context, **point}
    clear = {"latitude": None, "longitude": None}
    replacement = {**point, "location_confirmed": True, "expected_location": context}
    assert validator.is_valid({**clear, "expected_location": reviewed})
    assert validator.is_valid(replacement)
    assert not validator.is_valid({**clear, "expected_location": context})
    assert not validator.is_valid({**replacement, "expected_location": reviewed})
    assert not validator.is_valid({**clear, "expected_location": {**reviewed, "latitude": None}})
    assert not validator.is_valid({**clear, "lookup_receipt": "unused", "expected_location": reviewed})


def test_request_location_actions_require_a_version_and_exclude_untrusted_fields(specification, valid_payload):
    schemas = specification["components"]["schemas"]
    creation = OAS30Validator(expanded_schema(specification, schemas["CreateRequest"]))
    assert creation.is_valid({**valid_payload, "postcode": "bl3 5ab"})
    assert not creation.is_valid({**valid_payload, "postcode": "bl3 5ab", "lookup_postcode": False})

    validator = OAS30Validator(expanded_schema(specification, schemas["UpdateRequestLocation"]))
    version = {"expected_request_updated_at": "2026-01-01T00:00:00.000Z"}
    locality = {"town_city": "Bolton", "area": "Fictional Ward"}
    for action in ("set", "retry_lookup", "remove"):
        fields = locality if action == "set" else {}
        valid = {**version, "action": action, **fields}
        assert validator.is_valid(valid)
        assert not validator.is_valid({"action": action, **fields})
        for extra in ({"latitude": 0}, {"longitude": 0}, {"status": "resolved"}, {"lookup_postcode": True}):
            assert not validator.is_valid({**valid, **extra})
        if action == "set":
            for key in locality:
                assert not validator.is_valid({k: v for k, v in valid.items() if k != key})
                assert not validator.is_valid({**valid, key: ""})
            for postcode in ("bl3 5ab", "", None):
                assert validator.is_valid({**valid, "postcode": postcode})
        else:
            for extra in ({"postcode": "BL3 5AB"}, locality):
                assert not validator.is_valid({**valid, **extra})


def test_reviewed_request_versions_match_contract(specification, authorised_client, valid_payload):
    path = "/api/requests/{request_id}"
    operations = specification["paths"][path]
    field = "expected_request_updated_at"
    update = operations["patch"]["requestBody"]["content"]["application/json"]["schema"]
    validator = OAS30Validator(expanded_schema(specification, update))
    assert validator.is_valid({"priority": "high"})
    assert not validator.is_valid({field: "reviewed"})
    for invalid in (None, 42, "", "  ", "x" * 129, "a\x00b", "\ud800", "\udfff"):
        assert not validator.is_valid({"priority": "high", field: invalid})
    assert validator.is_valid({"priority": "high", field: "\U0001f321"})
    version_query = next(p for p in operations["delete"]["parameters"] if p["name"] == field)
    assert version_query["in"] == "query" and not version_query["required"]
    validate_value(specification, version_query["schema"], "2026-11-30T13:00:00+01:00")

    record = authorised_client.post("/api/requests", json=valid_payload).get_json()
    url = path.format(request_id=record["id"])
    original = {field: record["updated_at"]}
    edit = {"priority": "high", **original}
    assert validator.is_valid(edit)
    updated = assert_response(specification, path, "patch", authorised_client.patch(url, json=edit), 200)
    assert updated["updated_at"] != record["updated_at"]
    for method, response in (
        ("patch", authorised_client.patch(url, json=edit)),
        ("delete", authorised_client.delete(url, query_string=original)),
    ):
        body = assert_response(specification, path, method, response, 409)
        examples = operations[method]["responses"]["409"]["content"]["application/json"]["examples"]
        assert body == examples["request_changed"]["value"]
    deleted = authorised_client.delete(url, query_string={field: updated["updated_at"]})
    assert_response(specification, path, "delete", deleted, 204)
    assert deleted.headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize("method", ["patch", "delete"])
def test_request_write_query_and_cache_contract(method, specification, authorised_client, valid_payload):
    path = "/api/requests/{request_id}"
    operation = specification["paths"][path][method]
    query = [p["name"] for p in operation["parameters"] if p["in"] == "query"]
    assert query == (["expected_request_updated_at"] if method == "delete" else [])
    for response in operation["responses"].values():
        headers = resolve(specification, response)["headers"]
        assert resolve(specification, headers["Cache-Control"]) == {
            "required": True, "schema": {"type": "string", "enum": ["no-store"]},
        }

    record = authorised_client.post("/api/requests", json=valid_payload).get_json()
    url = path.format(request_id=record["id"])
    if method == "patch":
        rejected = authorised_client.patch(url, query_string={"expected_request_updated_at": record["updated_at"]},
                                           json={"priority": "high"})
    else:
        rejected = authorised_client.delete(url, query_string={"expected_request_update_at": record["updated_at"]})
    error = assert_response(specification, path, method, rejected, 400)
    examples = operation["responses"]["400"]["content"]["application/json"]["examples"]
    assert error == examples["unexpected_query"]["value"]


def test_real_success_responses_match_every_documented_operation(
    app, authorised_client, valid_payload, specification, monkeypatch
):
    """Exercise each representation once, including review replay and CSV output."""
    with app.app_context():
        seed_cooling_centres(get_session())
    covered = set()

    def call(path, method="get", *, identifiers=None, status=200, **options):
        actual_path = path.format(**(identifiers or {}))
        response = authorised_client.open(actual_path, method=method.upper(), **options)
        body = assert_response(specification, path, method, response, status)
        covered.add((path, method))
        return body

    call("/api/health")
    source = call("/api/requests", "post", json={
        **valid_payload, "description": "Fictional resident needs a quiet seat."
    }, status=201)
    assert source["description"] == "Fictional resident needs a quiet seat."
    candidate = call("/api/requests", "post", json={**valid_payload, "area": "Fictional Ward"}, status=201)
    identifiers = {"request_id": source["id"]}
    location_path = "/api/requests/{request_id}/location"
    location = call(location_path, identifiers=identifiers)
    assert (location["town_city"], location["area"], location["position_status"]) == (
        source["town_city"], source["area"], "missing"
    )
    # Both location resources exercise the real Flask boundary with a fictional provider.
    monkeypatch.setattr(
        "backend.heatshield_api.services.geocoding.GeocodingService.coordinates",
        lambda *args: (53.50, -2.43),
    )
    saved = call(location_path, "patch", identifiers=identifiers, json={
        "action": "set", "town_city": source["town_city"], "area": "Fictional District",
        "postcode": "bl3 5ab", "expected_request_updated_at": source["updated_at"],
    })
    assert (saved["town_city"], saved["area"], saved["postcode"], saved["position_status"]) == (
        source["town_city"], "Fictional District", "BL3 5AB", "approximate"
    )
    # US10c: emergency wording raises an open flag, so the list and detail
    # responses below also validate a non-null `emergency` object.
    urgent = call("/api/requests", "post", json={
        **valid_payload, "resident_name": "Fictional Flag Resident", "phone_number": "07700 900456",
        "description": "Fictional neighbour collapsed in the heat.",
    }, status=201)
    assert urgent["emergency"]["status"] == "open"
    call("/api/requests")
    call("/api/requests/{request_id}", identifiers={"request_id": urgent["id"]})
    flags = call("/api/requests/{request_id}/emergency-flags", identifiers={"request_id": urgent["id"]})
    assert flags["count"] == 1 and flags["results"][0]["note"] is None
    closed = call("/api/emergency-flags/{flag_id}/close", "post",
                  identifiers={"flag_id": urgent["emergency"]["id"]},
                  json={"outcome": "dismissed", "note": "Fictional contract check.",
                        "expected_request_updated_at": urgent["updated_at"]})
    assert closed["status"] == "dismissed"
    call("/api/requests/{request_id}", identifiers=identifiers)
    source = call("/api/requests/{request_id}", "patch", identifiers=identifiers, json={"priority": "high"})
    # No saved output exists for this text, so the real response is "not assessed"
    # and the nullable category and priority are checked against the schema.
    unassessed = call("/api/ai/suggestions", "post", json={"request_id": source["id"]}, status=201)
    assert unassessed["category"] is None
    assert unassessed["priority"] is None
    assert unassessed["status"] == "pending"
    listed = call("/api/ai/suggestions", query_string={"request_id": source["id"]})
    assert [row["id"] for row in listed["results"]] == [unassessed["id"]]
    assert call("/api/ai/suggestions/{suggestion_id}",
                identifiers={"suggestion_id": unassessed["id"]}) == unassessed
    # Staff complete the missing values with the request's own, so approval
    # leaves the request (and the duplicate-review versions below) unchanged.
    suggestion_ids = {"suggestion_id": unassessed["id"]}
    edited = call("/api/ai/suggestions/{suggestion_id}", "patch", identifiers=suggestion_ids,
                  json={"category": source["category"], "priority": source["priority"],
                        "expected_edited_at": unassessed["edited_at"]})
    assert edited["staff_values"]["priority"] == source["priority"]
    approved = call("/api/ai/suggestions/{suggestion_id}/approve", "post",
                    identifiers=suggestion_ids, json={"expected_edited_at": edited["edited_at"]})
    assert approved["status"] == "approved"
    another = call("/api/ai/suggestions", "post", json={"request_id": source["id"]}, status=201)
    rejected = call("/api/ai/suggestions/{suggestion_id}/reject", "post",
                    identifiers={"suggestion_id": another["id"]}, json={"reason": "Not needed.", "expected_edited_at": None})
    assert rejected["status"] == "rejected"
    call("/api/requests/{request_id}/duplicate-candidates", identifiers=identifiers)
    decision = {
        "candidate_request_id": candidate["id"], "decision": "accepted",
        "expected_request_updated_at": source["updated_at"],
        "expected_candidate_updated_at": candidate["updated_at"],
    }
    review_path = "/api/requests/{request_id}/duplicate-reviews"
    call(review_path, "post", identifiers=identifiers, json=decision, status=201)
    call(review_path, "post", identifiers=identifiers, json=decision)
    call(review_path, identifiers=identifiers)

    centres = call("/api/centres")
    assert all({"area", "opening_hours"} <= centre.keys() for centre in centres)
    first, second = [centre for centre in centres if centre["is_open"]]
    detail = call("/api/centres/{centre_id}", identifiers={"centre_id": first["id"]})
    assert detail == first
    booking = call(
        "/api/bookings", "post", status=201,
        json={"request_id": source["id"], "centre_id": first["id"]},
    )
    call("/api/bookings")
    booking_filters = specification["paths"]["/api/bookings"]["get"]["parameters"]
    status_filter = next(p for p in booking_filters if p["name"] == "status")
    assert set(status_filter["schema"]["enum"]) == {"active", "cancelled"}
    assert call("/api/bookings", query_string={"status": "active", "centre_id": first["id"]}) == [booking]
    assert call("/api/bookings", query_string={"status": "cancelled"}) == []
    call("/api/bookings/{booking_id}", identifiers={"booking_id": booking["id"]})
    call("/api/centres/{centre_id}/close", "post", identifiers={"centre_id": first["id"]})
    call("/api/centres/{centre_id}/closure-impact", identifiers={"centre_id": first["id"]})
    call("/api/reports/summary")
    call("/api/reports/summary", query_string={"format": "csv"})
    call("/api/reports/demand", headers=staff_headers(app, "fictional-request-viewer", ["requests:read"]))
    call("/api/reports/occupancy", headers=staff_headers(app, "fictional-booking-viewer", ["bookings:read"]))
    call(
        "/api/bookings/{booking_id}/reassign", "post",
        identifiers={"booking_id": booking["id"]}, json={"new_centre_id": second["id"]},
    )
    cancelled = call(
        "/api/bookings/{booking_id}", "patch",
        identifiers={"booking_id": booking["id"]}, json={"status": "cancelled"},
    )
    assert call("/api/bookings", query_string={"status": "cancelled", "request_id": source["id"]}) == [cancelled]
    call("/api/requests/{request_id}", "delete", identifiers=identifiers, status=204)
    # Exercise the new centre operations with their independently granted permission.
    centre_manager = staff_headers(app, "fictional-contract-manager", ["centres:write"])
    # The authenticated receipt and subsequent confirmation use the real Flask boundary.
    proposed = call("/api/centres/location/lookup", "post", headers=centre_manager,
                    json={"postcode": "bl35ab"})
    assert proposed["postcode"] == "BL3 5AB"
    managed = call("/api/centres", "post", status=201, headers=centre_manager,
                   json={"name": "Fictional Managed Centre", "capacity": 2,
                         "area": None, "opening_hours": "22:00-06:00",
                         **proposed, "location_confirmed": True})
    managed_ids = {"centre_id": managed["id"]}
    assert managed["is_archived"] is False
    assert (managed["latitude"], managed["longitude"], managed["location_source"]) == (53.50, -2.43, "postcode")
    assert "lookup_receipt" not in managed
    call("/api/centres/{centre_id}", "patch", identifiers=managed_ids,
         headers=centre_manager, json={"capacity": 3})
    call("/api/centres/{centre_id}/close", "post", identifiers=managed_ids)
    reopened = call("/api/centres/{centre_id}/reopen", "post", identifiers=managed_ids,
                    headers=centre_manager, json={})
    assert reopened["is_open"] is True and reopened["available_places"] == 3
    call("/api/centres/{centre_id}/close", "post", identifiers=managed_ids)
    call("/api/centres/{centre_id}", "delete", identifiers=managed_ids,
         headers=centre_manager, status=204)
    archived = call("/api/centres", query_string={"archived": "true"})
    assert [row["id"] for row in archived] == [managed["id"]]
    assert archived[0]["is_archived"] is True
    audit_headers = staff_headers(app, "41", ["audit:read"])
    audit = call("/api/audit", headers=audit_headers, query_string={"page_size": 100})
    assert audit["pagination"] == {"page": 1, "page_size": 100, "total": len(audit["events"])}
    assert {"booking.created", "centre.archived", "request.deleted", "duplicate.reviewed",
            "suggestion.approved", "emergency_flag.closed"} <= {e["action"] for e in audit["events"]}
    for summary in audit["events"]:
        detail = call("/api/audit/{event_id}", identifiers={"event_id": summary["id"]}, headers=audit_headers)
        assert {k: detail[k] for k in summary} == summary
        assert detail["after"]["status"] == "available"
        assert detail["states_complete"] is True
    expected = {
        (path, method) for path, item in specification["paths"].items()
        for method in item if method in METHODS
    }
    assert covered == expected


def test_audit_errors_match_private_contract(app, client, specification):
    audit = staff_headers(app, "42", ["audit:read"])
    operational = staff_headers(app, "42", ["requests:read"])
    parameters = {p["name"]: p for p in specification["paths"]["/api/audit"]["get"]["parameters"]}
    assert set(parameters["action"]["schema"]["enum"]) == set(AUDIT_ACTIONS)
    for schema_name in ("AuditSummary", "AuditDetail"):
        properties = specification["components"]["schemas"][schema_name]["properties"]
        assert set(properties["action"]["enum"]) == {*AUDIT_ACTIONS, None}
    assert set(parameters["entity_type"]["schema"]["enum"]) == {entity for entity, _ in AUDIT_ACTIONS.values()}
    for path, actual in [("/api/audit", "/api/audit"), ("/api/audit/{event_id}", "/api/audit/4")]:
        for status, response in [
            (401, client.get(actual)),
            (403, client.get(actual, headers=operational)),
            (400, client.get(actual, headers=audit, query_string={"unknown": "synthetic"})),
        ]:
            assert_response(specification, path, "get", response, status)
    assert_response(specification, "/api/audit/{event_id}", "get", client.get("/api/audit/4", headers=audit), 404)
    app.config["API_JWT_SECRET"] = None
    assert_response(specification, "/api/audit", "get", client.get("/api/audit", headers=audit), 503)


def test_observed_error_bodies_match_documented_statuses(
    app, authorised_client, auth_headers, valid_payload, specification
):
    """Check the shared error representation without repeating business-rule matrices."""
    path = "/api/requests"
    assert_response(specification, path, "get", app.test_client().get(path), 401)
    now = datetime.now(timezone.utc)
    token = jwt.encode({
        "sub": "documentation-viewer", "permissions": [],
        "iss": app.config["API_JWT_ISSUER"], "aud": app.config["API_JWT_AUDIENCE"],
        "iat": now, "exp": now + timedelta(minutes=5),
    }, app.config["API_JWT_SECRET"], algorithm="HS256")
    denied = app.test_client().get(path, headers={"Authorization": f"Bearer {token}"})
    assert_response(specification, path, "get", denied, 403)
    assert_response(specification, path, "post", authorised_client.post(path, json={}), 400)
    for aggregate in ("/api/reports/demand", "/api/reports/occupancy"):
        rejected = authorised_client.get(aggregate, query_string={"format": "csv"})
        assert_response(specification, aggregate, "get", rejected, 400)

    detail = "/api/requests/{request_id}"
    assert_response(specification, detail, "get", authorised_client.get("/api/requests/999"), 404)
    assert_response(specification, detail, "get", authorised_client.get("/api/requests/not-an-id"), 400)
    assert_response(specification, detail, "delete", authorised_client.delete("/api/requests/not-an-id"), 400)
    assert_response(specification, detail, "delete", authorised_client.delete("/api/requests/999"), 404)
    centre_detail = "/api/centres/{centre_id}"
    assert_response(specification, centre_detail, "get", authorised_client.get("/api/centres/not-an-id"), 400)
    assert_response(specification, centre_detail, "get", authorised_client.get("/api/centres/999"), 404)
    invalid_update = authorised_client.patch("/api/requests/not-an-id", json={"priority": "high"})
    assert_response(specification, detail, "patch", invalid_update, 404)
    unmatched_booking = app.test_client().get("/api/bookings/not-an-id")
    assert_response(specification, "/api/bookings/{booking_id}", "get", unmatched_booking, 404)

    source = authorised_client.post(path, json=valid_payload).get_json()
    candidate = authorised_client.post(path, json=valid_payload).get_json()
    review_path = "/api/requests/{request_id}/duplicate-reviews"
    stale = authorised_client.post(review_path.format(request_id=source["id"]), json={
        "candidate_request_id": candidate["id"], "decision": "rejected",
        "expected_request_updated_at": "opaque-old-version",
        "expected_candidate_updated_at": candidate["updated_at"],
    })
    assert_response(specification, review_path, "post", stale, 409)
    # US10c: an open emergency flag blocks deletion with a documented 409.
    flagged = authorised_client.post(path, json={
        **valid_payload, "description": "Fictional resident is unconscious.",
    }).get_json()
    blocked = authorised_client.delete(f"/api/requests/{flagged['id']}")
    assert blocked.get_json()["error"]["code"] == "emergency_review_required"
    assert_response(specification, detail, "delete", blocked, 409)
    app.config["API_JWT_SECRET"] = None
    unavailable = app.test_client().get(path, headers=auth_headers)
    assert_response(specification, path, "get", unavailable, 503)
