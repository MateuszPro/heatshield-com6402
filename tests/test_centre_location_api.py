"""Fictional location proposals, staff provenance and atomic centre mutations."""

import json

import pytest

from auth_helpers import staff_headers
from db_helpers import database_state
from test_centre_lifecycle import error

URL = "/api/centres"
LOOKUP = URL + "/location/lookup"
BASIC = {"name": "Fictional Location Centre", "capacity": 2}
MANUAL = {
    "latitude": 0,
    "longitude": -180,
    "location_source": "manual",
    "location_confirmed": True,
}


LOCATION_KEYS = ("address", "postcode", "latitude", "longitude", "location_source")
CLEAR_POINT = {"latitude": None, "longitude": None, "location_source": None}


def location_snapshot(centre):
    return {key: centre[key] for key in LOCATION_KEYS}


@pytest.fixture
def located_centre(client, manager):
    created = client.post(
        URL,
        headers=manager,
        json={
            **BASIC,
            **MANUAL,
            "address": "Fictional Station Annex",
            "postcode": "BL3 5AB",
            "latitude": 53.456,
            "longitude": -2.726,
        },
    )
    assert created.status_code == 201
    return f"{URL}/{created.json['id']}", location_snapshot(created.json)


@pytest.fixture
def manager(app):
    return staff_headers(app, "location-tester", ["centres:write"])


@pytest.mark.parametrize(
    "text,canonical",
    [
        ("  bl3   5ab  ", "BL3 5AB"),
        ("gir0aa", "GIR 0AA"),
        ("ec1a1bb", "EC1A 1BB"),
        ("w1a0ax", "W1A 0AX"),
        ("n1p3xh", "N1P 3XH"),
        ("b338th", "B33 8TH"),
        ("CR2 6XH", "CR2 6XH"),
        (" dn55 1pt ", "DN55 1PT"),
        ("  ", None),
    ],
)
def test_address_and_postcode_without_coordinates(client, manager, text, canonical):
    response = client.post(
        URL,
        headers=manager,
        json={**BASIC, "address": "  Fictional Łódź – Unit 3  ", "postcode": text},
    )
    assert response.status_code == 201
    centre = response.get_json()
    assert centre["postcode"] == canonical
    assert centre["address"] == "Fictional Łódź – Unit 3"
    assert [centre[k] for k in ("latitude", "longitude", "location_source")] == [
        None
    ] * 3


@pytest.mark.parametrize(
    "changes",
    [
        {"address": []},
        {"address": "a" * 251},
        {"address": "bad\x00"},
        {"address": "bad\ud800"},
        {"postcode": "BL3"},
        {"postcode": 72},
        {"postcode": "BL3 5CI"},
        {"postcode": "ß1 2AB"},
        {"postcode": "A" * 65},
        {"postcode": "⚑"},
        {"postcode": "AB1\x00 2CD"},
        {"postcode": "B L3 5AB"},
        {"latitude": 0},
        {"longitude": 0},
        {"latitude": False, "longitude": 0},
        {"latitude": "10", "longitude": 0},
        {"latitude": float("nan"), "longitude": 0},
        {"latitude": 0, "longitude": float("inf")},
        {"latitude": -float("inf"), "longitude": 0},
        {"latitude": 10**1000, "longitude": 0},
        {"latitude": 90.01, "longitude": 0},
        {"latitude": 0, "longitude": -181},
        {"latitude": 1, "longitude": None},
        {"location_source": "manual"},
        {"latitude": 0, "longitude": 0},
        {**MANUAL, "location_confirmed": 1},
        {**MANUAL, "location_confirmed": False},
        {**MANUAL, "location_source": "verified"},
        {**MANUAL, "location_source": "postcode"},
        {**MANUAL, "lookup_receipt": "unused"},
        {"location_confirmed": True},
    ],
)
def test_invalid_location_writes_are_private_and_atomic(
    client, manager, db_path, changes
):
    before = database_state(db_path)
    response = client.post(URL, headers=manager, json={**BASIC, **changes})
    error(response, 400, "invalid_request")
    assert response.get_json()["error"]["fields"]
    assert database_state(db_path) == before


def test_confirm_normalise_invalidate_and_clear(client, manager, db_path):
    record = client.post(
        URL, headers=manager, json={**BASIC, **MANUAL, "postcode": "bl35ab"}
    ).get_json()
    assert record["latitude"] == 0 and record["longitude"] == -180
    path = URL + "/" + str(record["id"])
    before = database_state(db_path)
    assert (
        client.patch(path, headers=manager, json={"postcode": " bl3  5Ab "}).get_json()
        == record
    )
    assert database_state(db_path) == before
    changed = client.patch(
        path, headers=manager, json={"address": "Fictional Lane"}
    ).get_json()
    assert [changed[k] for k in ("latitude", "longitude", "location_source")] == [
        None
    ] * 3
    audit = json.loads(database_state(db_path)["audit_logs"][-1]["after_json"])
    assert audit == {
        "changed_fields": ["address", "latitude", "location_source", "longitude"]
    }
    context = {"address": None, "postcode": "BL3 5AB"}
    before = database_state(db_path)
    stale = client.patch(
        path,
        headers=manager,
        json={**MANUAL, "address": "Earlier address", "expected_location": context},
    )
    error(stale, 409, "stale_location")
    assert database_state(db_path) == before
    error(client.patch(path, headers=manager, json=MANUAL), 400, "invalid_request")
    fixed = client.patch(
        path,
        headers=manager,
        json={
            **MANUAL,
            "latitude": 90,
            "longitude": 180,
            "expected_location": {**context, "address": "Fictional Lane"},
        },
    )
    assert fixed.get_json()["latitude"] == 90
    cleared = client.patch(
        path,
        headers=manager,
        json={
            "latitude": None,
            "longitude": None,
            "expected_location": location_snapshot(fixed.json),
        },
    )
    assert cleared.status_code == 200
    assert cleared.get_json()["location_source"] is None
    assert cleared.get_json()["postcode"] == "BL3 5AB"


def test_receipt_is_only_a_staff_bound_proposal(
    client, app, manager, db_path, monkeypatch
):
    from backend.heatshield_api.services.geocoding import GeocodingService
    from itsdangerous import TimestampSigner

    sent = []

    def proposal(self, postcode):
        sent.append(postcode)
        # An independent write lock is immediately available during the external call.
        import sqlite3
        from contextlib import closing

        with closing(sqlite3.connect(db_path, timeout=0)) as connection:
            connection.execute("BEGIN IMMEDIATE")
        return 53.5, -2.4

    monkeypatch.setattr(GeocodingService, "coordinates", proposal)
    before = database_state(db_path)
    for headers, code, status in [
        ({}, "unauthenticated", 401),
        (staff_headers(app, "reader", ["bookings:read"]), "forbidden", 403),
    ]:
        error(
            client.post(LOOKUP, headers=headers, json={"postcode": "BL3 5AB"}),
            status,
            code,
        )
    for payload in (
        {"postcode": "BL3"},
        {"postcode": "  "},
        {"postcode": "BL3 5AB", "url": "https://example.invalid/"},
        ["BL3 5AB"],
    ):
        error(
            client.post(LOOKUP, headers=manager, json=payload), 400, "invalid_request"
        )
    assert not sent
    response = client.post(LOOKUP, headers=manager, json={"postcode": "bl35ab"})
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert sent == ["BL3 5AB"]
    proposal = response.get_json()
    assert set(proposal) == {
        "postcode",
        "latitude",
        "longitude",
        "location_source",
        "lookup_receipt",
    }
    assert database_state(db_path) == before
    data = {**BASIC, **proposal, "location_confirmed": True}
    for changes, headers in [
        ({"lookup_receipt": "invalid"}, manager),
        ({"lookup_receipt": "\ud800"}, manager),
        ({"latitude": -90}, manager),
        ({"postcode": "GIR 0AA"}, manager),
        ({}, staff_headers(app, "other", ["centres:write"])),
        ({"location_confirmed": False}, manager),
    ]:
        error(
            client.post(URL, headers=headers, json={**data, **changes}),
            400,
            "invalid_request",
        )
    now = TimestampSigner.get_timestamp
    with monkeypatch.context() as m:
        m.setattr(TimestampSigner, "get_timestamp", lambda self: now(self) + 601)
        error(client.post(URL, headers=manager, json=data), 400, "invalid_request")
    assert database_state(db_path) == before
    response = client.post(URL, headers=manager, json=data)
    assert response.status_code == 201
    assert response.json["location_source"] == "postcode"
    assert (
        "lookup_receipt" not in response.json
        and "location_confirmed" not in response.json
    )
    audit = database_state(db_path)["audit_logs"][0]
    assert json.loads(audit["after_json"])["changed_fields"] == [
        "latitude",
        "location_source",
        "longitude",
        "name",
        "postcode",
    ]
    assert proposal["lookup_receipt"] not in audit["after_json"]
    assert "BL3" not in audit["after_json"] and "53.5" not in audit["after_json"]


def test_postcode_confirmation_on_edit_uses_locked_effective_context(
    client, manager, db_path, monkeypatch
):
    from backend.heatshield_api.services.geocoding import GeocodingService

    monkeypatch.setattr(
        GeocodingService, "coordinates", lambda self, postcode: (50, -2)
    )
    stored = client.post(
        URL, headers=manager, json={**BASIC, "postcode": "GIR 0AA"}
    ).json
    path = URL + "/" + str(stored["id"])
    expected = {"postcode": stored["postcode"], "address": stored["address"]}
    lookup = client.post(LOOKUP, headers=manager, json={"postcode": "BL3 5AB"}).json
    payload = {**lookup, "location_confirmed": True, "expected_location": expected}

    # Omitting the new postcode would try to associate a receipt with GIR 0AA.
    without_new_postcode = {k: v for k, v in payload.items() if k != "postcode"}
    before = database_state(db_path)
    error(
        client.patch(path, headers=manager, json=without_new_postcode),
        400,
        "invalid_request",
    )
    for context in (
        {"postcode": stored["postcode"]},
        [],
        {"address": None, "postcode": True},
    ):
        error(
            client.patch(
                path, headers=manager, json={**payload, "expected_location": context}
            ),
            400,
            "invalid_request",
        )
    assert database_state(db_path) == before

    update = client.patch(
        path, headers=manager, json={**payload, "address": "Fictional Pavilion"}
    )
    assert update.status_code == 200
    assert (update.json["postcode"], update.json["location_source"]) == (
        "BL3 5AB",
        "postcode",
    )
    before = database_state(db_path)
    error(client.patch(path, headers=manager, json=payload), 409, "stale_location")
    error(
        client.patch(
            path,
            headers=manager,
            json={"latitude": None, "longitude": None, "location_source": "manual"},
        ),
        400,
        "invalid_request",
    )
    assert database_state(db_path) == before


def test_archived_location_cannot_be_changed_or_cleared(client, app, manager, db_path):
    centre = client.post(URL, headers=manager, json={**BASIC, **MANUAL}).json
    path = URL + "/" + str(centre["id"])
    operator = staff_headers(
        app, "fictional-booker", ["bookings:read", "bookings:write"]
    )
    assert client.post(path + "/close", headers=operator).status_code == 200
    assert client.delete(path, headers=manager).status_code == 204
    before = database_state(db_path)
    for payload in (
        {"address": "New fictional address"},
        {"latitude": None, "longitude": None},
        {**MANUAL, "expected_location": {"address": None, "postcode": None}},
    ):
        error(client.patch(path, headers=manager, json=payload), 409, "centre_archived")
    row = client.get(path, headers=operator).json
    assert row["latitude"] == 0 and row["longitude"] == -180 and row["is_archived"]
    assert database_state(db_path) == before


def test_failed_location_audit_rolls_back(client, manager, db_path, monkeypatch):
    response = client.post(URL, headers=manager, json=BASIC)
    assert response.status_code == 201
    before = database_state(db_path)

    def fail(*args, **kwargs):
        raise RuntimeError("fictional location audit failure")

    monkeypatch.setattr(
        "backend.heatshield_api.services.centre_service.record_audit_event", fail
    )
    with pytest.raises(RuntimeError, match="fictional location audit failure"):
        client.patch(
            URL + "/" + str(response.json["id"]),
            headers=manager,
            json={**MANUAL, "expected_location": {"address": None, "postcode": None}},
        )
    assert database_state(db_path) == before


def test_removal_requires_a_complete_location_snapshot(
    client, manager, located_centre, db_path
):
    path, snapshot = located_centre
    before = database_state(db_path)
    for guard in [
        {},
        *(
            {"expected_location": {k: v for k, v in snapshot.items() if k != missing}}
            for missing in LOCATION_KEYS
        ),
        {"expected_location": {**snapshot, "unrecognised": "fictional-private-value"}},
        {"expected_location": None},
        {"expected_location": []},
    ]:
        response = client.patch(path, headers=manager, json={**CLEAR_POINT, **guard})
        error(response, 400, "invalid_request")
        assert "expected_location" in response.json["error"]["fields"]
        assert "fictional-private-value" not in response.get_data(as_text=True)
        assert database_state(db_path) == before


@pytest.mark.parametrize(
    "invalid",
    [
        {"address": []},
        {"address": "bad\x00"},
        {"postcode": 5},
        {"postcode": "not a postcode"},
        {"latitude": False},
        {"latitude": "53.456"},
        {"latitude": 91},
        {"longitude": float("nan")},
        {"longitude": 181},
        {"location_source": "other"},
        {"location_source": None},
        {"latitude": None},
        {"longitude": None},
        {"latitude": None, "longitude": None},
        {"postcode": None, "location_source": "postcode"},
        {"postcode": " ", "location_source": "postcode"},
    ],
)
def test_malformed_removal_snapshot_is_atomic(
    client, manager, located_centre, db_path, invalid
):
    path, snapshot = located_centre
    before = database_state(db_path)
    response = client.patch(
        path,
        headers=manager,
        json={
            **CLEAR_POINT,
            "area": "Fictional Pending Area",
            "expected_location": {**snapshot, **invalid},
        },
    )
    error(response, 400, "invalid_request")
    assert "expected_location" in response.json["error"]["fields"]
    assert database_state(db_path) == before


@pytest.mark.parametrize(
    "difference",
    [
        {"address": "Fictional Changed Annex"},
        {"address": " Fictional Station Annex "},
        {"postcode": "bl35ab"},
        {"postcode": "M1 1AA"},
        {"latitude": 53.4560000001},
        {"longitude": -2.7260000001},
        {"location_source": "postcode"},
    ],
)
def test_removal_checks_each_part_of_the_saved_location(
    client, manager, located_centre, db_path, difference
):
    path, snapshot = located_centre
    before = database_state(db_path)
    response = client.patch(
        path,
        headers=manager,
        json={
            **CLEAR_POINT,
            "capacity": 10,
            "expected_location": {**snapshot, **difference},
        },
    )
    error(response, 409, "stale_location")
    for private in (
        "Fictional Station Annex",
        "Fictional Changed Annex",
        "BL3 5AB",
        "M1 1AA",
        "53.456",
        "-2.726",
    ):
        assert private not in response.get_data(as_text=True)
    assert database_state(db_path) == before


def test_independent_coordinate_edit_survives_stale_removal(
    client, app, manager, located_centre, db_path
):
    path, previous = located_centre
    other = app.test_client()
    changed = other.patch(
        path,
        headers=staff_headers(app, "another-location-manager", ["centres:write"]),
        json={
            **MANUAL,
            "latitude": 52.517,
            "longitude": -2.727,
            "expected_location": {
                key: previous[key] for key in ("address", "postcode")
            },
        },
    )
    assert changed.status_code == 200
    current = {**previous, "latitude": 52.517, "longitude": -2.727}
    assert location_snapshot(changed.json) == current
    before = database_state(db_path)
    assert location_snapshot(before["cooling_centres"][0]) == current
    response = client.patch(
        path,
        headers=manager,
        json={
            **CLEAR_POINT,
            "capacity": 9,
            "expected_location": previous,
        },
    )
    error(response, 409, "stale_location")
    assert database_state(db_path) == before


def test_matching_removal_is_audited_once_and_cannot_be_replayed(
    client, manager, located_centre, db_path
):
    path, saved = located_centre
    before = database_state(db_path)
    guard = {**CLEAR_POINT, "expected_location": saved}
    result = client.patch(path, headers=manager, json=guard)
    assert result.status_code == 200
    cleared = {**saved, **CLEAR_POINT}
    assert location_snapshot(result.json) == cleared
    after = database_state(db_path)
    assert after["cooling_centres"] == [{**before["cooling_centres"][0], **CLEAR_POINT}]
    assert after["audit_logs"][:-1] == before["audit_logs"]
    event = after["audit_logs"][-1]
    assert (event["action"], event["entity_id"]) == (
        "centre.updated",
        result.json["id"],
    )
    assert event["before_json"] is None
    assert json.loads(event["after_json"]) == {
        "changed_fields": ["latitude", "location_source", "longitude"]
    }
    for key in ("support_requests", "bookings", "duplicate_reviews"):
        assert after[key] == before[key]

    # A stale intent still conflicts when another action has already removed the point.
    error(client.patch(path, headers=manager, json=guard), 409, "stale_location")
    for noop in (CLEAR_POINT, {**CLEAR_POINT, "expected_location": cleared}):
        response = client.patch(path, headers=manager, json=noop)
        assert response.status_code == 200
        assert response.json == result.json
    assert database_state(db_path) == after


def test_guarded_removal_and_metadata_roll_back_if_audit_fails(
    client, manager, located_centre, db_path, monkeypatch
):
    path, saved = located_centre
    before = database_state(db_path)

    def fail(*args, **kwargs):
        assert kwargs["action"] == "centre.updated"
        raise RuntimeError("fictional removal audit failure")

    monkeypatch.setattr(
        "backend.heatshield_api.services.centre_service.record_audit_event", fail
    )
    with pytest.raises(RuntimeError, match="fictional removal audit failure"):
        client.patch(
            path,
            headers=manager,
            json={
                **CLEAR_POINT,
                "capacity": 6,
                "expected_location": saved,
            },
        )
    assert database_state(db_path) == before
