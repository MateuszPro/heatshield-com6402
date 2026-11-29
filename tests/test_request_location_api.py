"""Request location contracts against real Flask transactions and fictional SQLite data."""

import json
import sqlite3
from contextlib import closing
from unittest.mock import Mock, patch

import pytest
from sqlalchemy import event
from sqlalchemy.exc import IntegrityError

from auth_helpers import staff_headers
from db_helpers import database_state
from test_reliability_database import independent_lock
from backend.heatshield_api.db import get_session, transaction
from backend.heatshield_api.errors import ApplicationError
from backend.heatshield_api.services.geocoding import GeocodingService
from backend.heatshield_api.services.request_location import coordinates_for_requests


POSTCODE = "AA1 1AA"
OTHER = "AA2 2BB"
PAIR = (52.9, 0.0)
HEADER = "X-HeatShield-Location-Lookup"
FIELDS = {"postcode", "latitude", "longitude"}
LOCALITY = {"town_city": "Bolton", "area": "Town Centre"}


@pytest.fixture
def provider(monkeypatch):
    def resolve(_postcode):
        assert not get_session().in_transaction()
        return PAIR

    lookup = Mock(side_effect=resolve)
    monkeypatch.setattr(GeocodingService, "coordinates", lookup)
    return lookup


def location_tuple(row):
    return row["postcode"], row["latitude"], row["longitude"]


def edit(client, path, version, action, **values):
    if action == "set":
        values = LOCALITY | values
    return client.patch(
        path, json={"action": action, "expected_request_updated_at": version, **values}
    )


@pytest.mark.parametrize(
    ("fields", "postcode", "point", "outcome"),
    [
        ({}, None, (None, None), None),
        ({"postcode": "   "}, None, (None, None), None),
        ({"postcode": None}, None, (None, None), None),
        ({"postcode": " aa11aa "}, POSTCODE, PAIR, "resolved"),
    ],
)
def test_create_and_private_detail(
    authorised_client,
    valid_payload,
    db_path,
    provider,
    fields,
    postcode,
    point,
    outcome,
):
    created = authorised_client.post("/api/requests", json=valid_payload | fields)
    assert created.status_code == 201
    assert created.headers.get(HEADER) == outcome
    record = created.get_json()
    assert FIELDS.isdisjoint(record)
    if outcome:
        provider.assert_called_once_with(POSTCODE)
    else:
        provider.assert_not_called()
    status = "missing"
    if postcode:
        status = "approximate" if outcome else "postcode_only"
    private = authorised_client.get(created.headers["Location"] + "/location")
    assert private.status_code == 200 and private.headers["Cache-Control"] == "no-store"
    assert private.get_json() == {
        **LOCALITY,
        "postcode": postcode,
        "position_status": status,
        "request_updated_at": record["updated_at"],
    }
    state = database_state(db_path)
    assert location_tuple(state["support_requests"][0]) == (postcode, *point)
    assert state["audit_logs"] == []


@pytest.mark.parametrize(
    ("code", "status", "outcome"),
    [
        ("geocoding_unavailable", 503, "unavailable"),
        ("geocoding_invalid_response", 502, "invalid_response"),
        ("postcode_not_found", 404, "not_found"),
    ],
)
def test_typed_lookup_failures_create_postcode_only_and_preserve_it_on_retry(
    authorised_client, valid_payload, db_path, provider, code, status, outcome
):
    provider.side_effect = ApplicationError(code, "Fictional lookup failure.", status)
    created = authorised_client.post(
        "/api/requests",
        json=valid_payload | {"postcode": POSTCODE},
    )
    assert created.status_code == 201 and created.headers[HEADER] == outcome
    before = database_state(db_path)
    assert location_tuple(before["support_requests"][0]) == (POSTCODE, None, None)
    # A failed retry must remain a read even while another writer holds the lock.
    with independent_lock(db_path, "begin"):
        retry = edit(
            authorised_client,
            created.headers["Location"] + "/location",
            created.json["updated_at"],
            "retry_lookup",
        )
    assert retry.status_code == status
    assert retry.json["error"] == {"code": code, "message": "Fictional lookup failure."}
    assert retry.headers["Cache-Control"] == "no-store" and HEADER not in retry.headers
    assert database_state(db_path) == before
    assert provider.call_count == 2


@pytest.mark.parametrize(
    "invalid",
    [
        {"postcode": "<fictional>"},
        {"postcode": 17},
        {"lookup_postcode": False},
        {"lookup_postcode": True},
        {"latitude": 52},
        {"longitude": 1},
        {"location_source": "postcode"},
    ],
)
def test_creation_rejects_invalid_values_without_lookup_or_persistence(
    authorised_client, valid_payload, invalid, db_path, provider
):
    before = database_state(db_path)
    response = authorised_client.post(
        "/api/requests",
        json=valid_payload | {"postcode": POSTCODE} | invalid,
    )
    assert (
        response.status_code == 400
        and response.json["error"]["code"] == "invalid_request"
    )
    provider.assert_not_called()
    assert database_state(db_path) == before


def test_location_transition_privacy_noops_and_failure_preservation(
    authorised_client, make_request, provider, db_path
):
    record = make_request(postcode=POSTCODE)
    version = record["updated_at"]
    path = f"/api/requests/{record['id']}/location"
    before = database_state(db_path)

    provider.reset_mock()
    unchanged = edit(authorised_client, path, version, "set", postcode="aa11Aa")
    assert unchanged.status_code == 200 and HEADER not in unchanged.headers
    retried = edit(authorised_client, path, version, "retry_lookup")
    assert retried.status_code == 200 and retried.json["request_updated_at"] == version
    provider.side_effect = ApplicationError(
        "geocoding_unavailable", "Try again later.", 503
    )
    assert (
        edit(authorised_client, path, version, "set", postcode=POSTCODE).json
        == unchanged.json
    )
    assert edit(authorised_client, path, version, "retry_lookup").json == unchanged.json
    assert database_state(db_path) == before
    provider.assert_not_called()

    replaced = edit(authorised_client, path, version, "set", postcode=OTHER)
    assert replaced.status_code == 200 and replaced.headers[HEADER] == "unavailable"
    assert replaced.json["position_status"] == "postcode_only"
    provider.assert_called_once_with(OTHER)
    later = replaced.json["request_updated_at"]
    assert later > version
    db = database_state(db_path)
    assert location_tuple(db["support_requests"][0]) == (OTHER, None, None)
    [audit] = db["audit_logs"]
    assert audit["action"] == "request.updated" and audit["entity_id"] == record["id"]
    assert audit["staff_user_id"] == "test-staff-1"
    assert audit["before_json"] is None
    assert json.loads(audit["after_json"]) == {
        "changed_fields": ["latitude", "longitude", "postcode"]
    }

    provider.side_effect = None
    provider.return_value = (0.0, -9.5)
    retried = edit(authorised_client, path, later, "retry_lookup")
    assert (
        retried.status_code == 200 and retried.json["position_status"] == "approximate"
    )
    assert location_tuple(database_state(db_path)["support_requests"][0]) == (
        OTHER,
        0.0,
        -9.5,
    )
    cleared = edit(
        authorised_client, path, retried.json["request_updated_at"], "remove"
    )
    assert cleared.status_code == 200 and cleared.json["position_status"] == "missing"
    stored = database_state(db_path)
    assert location_tuple(stored["support_requests"][0]) == (None, None, None)
    assert len(stored["audit_logs"]) == 3
    assert (
        edit(authorised_client, path, cleared.json["request_updated_at"], "remove").json
        == cleared.json
    )
    assert (
        edit(
            authorised_client, path, cleared.json["request_updated_at"], "retry_lookup"
        ).status_code
        == 400
    )
    assert database_state(db_path) == stored


@pytest.mark.parametrize("initial", [None, POSTCODE])
def test_locality_edit_can_omit_postcode_and_never_clears_a_saved_pair(
    authorised_client, make_request, provider, db_path, initial
):
    record = make_request(postcode=initial)
    path = f"/api/requests/{record['id']}/location"
    new_locality = {"town_city": "  Example Town ", "area": " New Ward "}
    provider.reset_mock()
    saved = edit(authorised_client, path, record["updated_at"], "set", **new_locality)
    assert saved.status_code == 200 and HEADER not in saved.headers
    assert (saved.json["town_city"], saved.json["area"], saved.json["postcode"]) == (
        "Example Town",
        "New Ward",
        initial,
    )
    assert saved.json["request_updated_at"] != record["updated_at"]
    persisted = database_state(db_path)
    point = PAIR if initial else (None, None)
    assert location_tuple(persisted["support_requests"][0]) == (initial, *point)
    assert len(persisted["audit_logs"]) == 1
    assert json.loads(persisted["audit_logs"][0]["after_json"]) == {
        "changed_fields": ["area", "town_city"]
    }

    for blank in ("", None):
        response = edit(
            authorised_client,
            path,
            saved.json["request_updated_at"],
            "set",
            postcode=blank,
            **new_locality,
        )
        if initial:
            assert response.status_code == 400
            assert set(response.json["error"]["fields"]) == {"postcode"}
        else:
            assert response.status_code == 200 and response.json == saved.json
        assert database_state(db_path) == persisted
    provider.assert_not_called()


def test_resubmitting_unresolved_postcode_attempts_lookup_and_only_versions_actual_changes(
    authorised_client, make_request, provider, db_path
):
    provider.side_effect = ApplicationError(
        "postcode_not_found", "Fictional unknown postcode.", 404
    )
    record = make_request(postcode=POSTCODE)
    path = f"/api/requests/{record['id']}/location"
    version = record["updated_at"]
    before = database_state(db_path)
    provider.reset_mock()
    omitted = edit(authorised_client, path, version, "set")
    assert omitted.status_code == 200 and HEADER not in omitted.headers
    provider.assert_not_called()
    still_unresolved = edit(authorised_client, path, version, "set", postcode=POSTCODE)
    assert (
        still_unresolved.status_code == 200
        and still_unresolved.headers[HEADER] == "not_found"
    )
    assert still_unresolved.json == omitted.json
    assert database_state(db_path) == before
    provider.assert_called_once_with(POSTCODE)

    provider.reset_mock(side_effect=True)
    provider.return_value = PAIR
    resolved = edit(authorised_client, path, version, "set", postcode=POSTCODE.lower())
    assert resolved.status_code == 200 and resolved.headers[HEADER] == "resolved"
    assert resolved.json["request_updated_at"] != version
    provider.assert_called_once_with(POSTCODE)
    after = database_state(db_path)
    assert location_tuple(after["support_requests"][0]) == (POSTCODE, *PAIR)
    assert len(after["audit_logs"]) == 1


@pytest.mark.parametrize("provider_fails", [False, True])
def test_automatic_replacement_cannot_save_postcode_or_locality_over_a_competing_edit(
    app,
    authorised_client,
    valid_payload,
    auth_headers,
    provider,
    db_path,
    provider_fails,
):
    record = authorised_client.post(
        "/api/requests", json=valid_payload | {"postcode": POSTCODE}
    ).json
    detail = f"/api/requests/{record['id']}"
    competing_state = []

    def replace_during_lookup(postcode):
        assert not get_session().in_transaction() and postcode == OTHER
        with app.app_context():
            client = app.test_client()
            changed = client.patch(
                detail, headers=auth_headers, json={"area": "Another staff area"}
            )
            assert changed.status_code == 200
        competing_state.append(database_state(db_path))
        if provider_fails:
            raise ApplicationError("geocoding_unavailable", "Fictional outage.", 503)
        return PAIR

    provider.side_effect = replace_during_lookup
    response = edit(
        authorised_client,
        detail + "/location",
        record["updated_at"],
        "set",
        postcode=OTHER,
        town_city="Fictional city",
        area="Draft ward",
    )
    assert (
        response.status_code == 409
        and response.json["error"]["code"] == "request_changed"
    )
    assert HEADER not in response.headers
    assert [database_state(db_path)] == competing_state


@pytest.mark.parametrize(
    "body",
    [
        None,
        [],
        {},
        {"action": {}},
        {"action": "set", "postcode": POSTCODE},
        {"action": "set", "postcode": "", "town_city": "Bolton"},
        {"action": "set", "postcode": OTHER, "area": "New area"},
        {"action": "set", "area": "", "town_city": "Bolton"},
        {"action": "set", "town_city": "a" * 101, "area": "New area"},
        {"action": "set", **LOCALITY, "postcode": "invalid"},
        {"action": "set", **LOCALITY, "postcode": POSTCODE, "lookup_postcode": False},
        {"action": "set", **LOCALITY, "postcode": POSTCODE, "latitude": 1},
        {"action": "retry_lookup", "postcode": POSTCODE},
        {"action": "remove", "longitude": 0},
    ],
)
def test_rejected_edits_do_not_lookup_or_change_records(
    authorised_client, make_request, db_path, provider, body
):
    record = make_request()
    if isinstance(body, dict) and body != {"action": "set", "postcode": POSTCODE}:
        body = {"expected_request_updated_at": record["updated_at"]} | body
    before = database_state(db_path)
    response = authorised_client.patch(
        f"/api/requests/{record['id']}/location", json=body
    )
    assert (
        response.status_code == 400
        and response.json["error"]["code"] == "invalid_request"
    )
    assert response.headers["Cache-Control"] == "no-store"
    assert database_state(db_path) == before
    provider.assert_not_called()


@pytest.mark.parametrize("status", ["resolved", "cancelled"])
def test_closed_locations_remain_readable_and_immutable(
    authorised_client, make_request, db_path, provider, status
):
    record = make_request(postcode=POSTCODE)
    url = f"/api/requests/{record['id']}"
    provider.reset_mock()
    closed = authorised_client.patch(url, json={"status": status})
    assert closed.status_code == 200
    path = url + "/location"
    assert authorised_client.get(path).json["postcode"] == POSTCODE
    before = database_state(db_path)
    for action, fields in [
        ("set", {"postcode": OTHER}),
        ("retry_lookup", {}),
        ("remove", {}),
    ]:
        result = edit(
            authorised_client, path, closed.json["updated_at"], action, **fields
        )
        assert (
            result.status_code == 409
            and result.json["error"]["code"] == "request_closed"
        )
    for changes in ({"area": "Other area"}, {"town_city": "Other town"}):
        rejected = authorised_client.patch(url, json=changes)
        assert (
            rejected.status_code == 409
            and rejected.json["error"]["code"] == "request_closed"
        )
    assert database_state(db_path) == before
    provider.assert_not_called()


@pytest.mark.parametrize(
    ("permissions", "method", "status"),
    [
        (None, "GET", 401),
        (None, "PATCH", 401),
        (["centres:write", "bookings:write"], "GET", 403),
        (["requests:read"], "PATCH", 403),
        (["requests:read"], "GET", 200),
    ],
)
def test_location_access_and_no_store(
    app,
    authorised_client,
    valid_payload,
    provider,
    db_path,
    permissions,
    method,
    status,
):
    record = authorised_client.post(
        "/api/requests", json=valid_payload | {"postcode": POSTCODE}
    ).json
    before = database_state(db_path)
    provider.reset_mock()
    headers = staff_headers(app, "fictional-reader", permissions) if permissions else {}
    response = app.test_client().open(
        f"/api/requests/{record['id']}/location",
        method=method,
        headers=headers,
        json={"action": "remove", "expected_request_updated_at": record["updated_at"]}
        if method == "PATCH"
        else None,
    )
    assert (
        response.status_code == status
        and response.headers["Cache-Control"] == "no-store"
    )
    if status != 200:
        assert POSTCODE not in response.get_data(as_text=True)
    assert database_state(db_path) == before
    provider.assert_not_called()


@pytest.mark.parametrize("change", ["replace", "remove", "A-B-A", "resolve", "delete"])
@pytest.mark.parametrize(
    "failure",
    [
        None,
        ("postcode_not_found", 404),
        ("geocoding_invalid_response", 502),
        ("geocoding_unavailable", 503),
    ],
    ids=["position", "not-found", "invalid-response", "unavailable"],
)
def test_lookup_can_finish_after_another_transaction_but_cannot_overwrite_it(
    app,
    authorised_client,
    auth_headers,
    make_request,
    db_path,
    provider,
    change,
    failure,
):
    # An explicit retry is useful only after an unresolved postcode was saved.
    provider.side_effect = ApplicationError(
        "geocoding_unavailable", "Fictional outage.", 503
    )
    record = make_request(postcode=POSTCODE)
    provider.reset_mock()
    url = f"/api/requests/{record['id']}"
    path = url + "/location"
    version = record["updated_at"]
    competing_state = []

    def lookup_while_another_editor_writes(postcode):
        assert postcode == POSTCODE and not get_session().in_transaction()
        # Independent app context, ORM session and physical SQLite connection.
        with (
            app.app_context(),
            patch.object(GeocodingService, "coordinates", return_value=PAIR),
        ):
            second = app.test_client()
            second.environ_base["HTTP_AUTHORIZATION"] = auth_headers["Authorization"]
            if change in ("replace", "A-B-A"):
                updated = edit(second, path, version, "set", postcode=OTHER)
                assert updated.status_code == 200
                if change == "A-B-A":
                    assert (
                        edit(
                            second,
                            path,
                            updated.json["request_updated_at"],
                            "set",
                            postcode=POSTCODE,
                        ).status_code
                        == 200
                    )
            elif change == "remove":
                assert edit(second, path, version, "remove").status_code == 200
            elif change == "resolve":
                assert second.patch(url, json={"status": "resolved"}).status_code == 200
            else:
                assert second.delete(url).status_code == 204
        competing_state.append(database_state(db_path))
        if failure is not None:
            code, status = failure
            raise ApplicationError(code, "Fictional lookup failure.", status)
        return PAIR

    provider.side_effect = lookup_while_another_editor_writes
    response = edit(authorised_client, path, version, "retry_lookup")
    expected = (
        (404, "request_not_found") if change == "delete" else (409, "request_changed")
    )
    assert (response.status_code, response.json["error"]["code"]) == expected
    assert (
        response.headers["Cache-Control"] == "no-store"
        and HEADER not in response.headers
    )
    provider.assert_called_once_with(POSTCODE)
    assert [database_state(db_path)] == competing_state


def test_stale_precondition_short_circuits_before_provider(
    authorised_client, make_request, db_path, provider
):
    record = make_request(postcode=POSTCODE)
    url = f"/api/requests/{record['id']}"
    provider.reset_mock()
    assert authorised_client.patch(url, json={"priority": "urgent"}).status_code == 200
    before = database_state(db_path)
    response = edit(
        authorised_client, url + "/location", record["updated_at"], "retry_lookup"
    )
    assert (
        response.status_code == 409
        and response.json["error"]["code"] == "request_changed"
    )
    assert database_state(db_path) == before
    provider.assert_not_called()


def test_write_failure_after_successful_lookup_rolls_back_the_pair_version_and_audit(
    authorised_client, make_request, db_path, provider
):
    record = make_request(postcode=POSTCODE)
    provider.reset_mock()
    with closing(sqlite3.connect(db_path)) as db:
        db.execute(
            "CREATE TRIGGER fail_location_audit BEFORE INSERT ON audit_logs BEGIN SELECT RAISE(ABORT, 'fictional audit failure'); END"
        )
    before = database_state(db_path)
    with pytest.raises(IntegrityError, match="fictional audit failure"):
        edit(
            authorised_client,
            f"/api/requests/{record['id']}/location",
            record["updated_at"],
            "set",
            postcode=OTHER,
            town_city="Fictional Town",
            area="Fictional Ward",
        )
    provider.assert_called_once_with(OTHER)
    assert database_state(db_path) == before


def test_batch_for_local_use_distinguishes_missing_from_zero_and_omits_deleted(
    app, authorised_client, make_request, provider
):
    located = make_request(postcode=POSTCODE)["id"]
    provider.side_effect = ApplicationError(
        "postcode_not_found", "Unknown fictional postcode.", 404
    )
    unresolved = make_request(postcode=OTHER)["id"]
    missing = make_request()["id"]
    deleted = make_request(postcode=POSTCODE)["id"]
    assert authorised_client.delete(f"/api/requests/{deleted}").status_code == 204
    with app.app_context():
        session = get_session()
        with transaction(session, write=False):
            assert coordinates_for_requests(
                session, [located, located, unresolved, missing, deleted, 999999]
            ) == {located: PAIR, unresolved: None, missing: None}
            assert coordinates_for_requests(session, []) == {}


def test_in_progress_request_accepts_replacement_with_a_new_trusted_pair(
    authorised_client, make_request, provider, db_path
):
    record = make_request(postcode=POSTCODE)
    url = f"/api/requests/{record['id']}"
    started = authorised_client.patch(url, json={"status": "in_progress"})
    assert started.status_code == 200
    provider.reset_mock(side_effect=True)
    provider.return_value = (0.0, -7.0)
    response = edit(
        authorised_client,
        url + "/location",
        started.json["updated_at"],
        "set",
        postcode=OTHER,
    )
    assert response.status_code == 200 and response.headers[HEADER] == "resolved"
    assert response.json["request_updated_at"] != started.json["updated_at"]
    assert response.json["position_status"] == "approximate"
    provider.assert_called_once_with(OTHER)
    assert location_tuple(database_state(db_path)["support_requests"][0]) == (
        OTHER,
        0.0,
        -7.0,
    )


@pytest.mark.parametrize("operation", ["create", "set"])
def test_successful_lookup_followed_by_blocked_commit_has_no_success_header(
    app, authorised_client, valid_payload, make_request, provider, db_path, operation
):
    app.config.update(DEBUG=False, PROPAGATE_EXCEPTIONS=False)
    existing = make_request()
    before = database_state(db_path)
    engine = app.extensions["heatshield_engine"]

    def no_wait(connection, _record):
        connection.execute("PRAGMA busy_timeout = 0")

    event.listen(engine, "connect", no_wait)
    try:
        with independent_lock(db_path, "commit"):
            fields = {"postcode": OTHER}
            if operation == "create":
                response = authorised_client.post(
                    "/api/requests", json=valid_payload | fields
                )
            else:
                path = f"/api/requests/{existing['id']}/location"
                response = edit(
                    authorised_client, path, existing["updated_at"], "set", **fields
                )
    finally:
        event.remove(engine, "connect", no_wait)
    assert (
        response.status_code == 503
        and response.json["error"]["code"] == "database_unavailable"
    )
    assert HEADER not in response.headers and "Location" not in response.headers
    assert response.headers["Cache-Control"] == "no-store"
    provider.assert_called_once_with(OTHER)
    assert database_state(db_path) == before
