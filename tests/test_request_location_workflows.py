"""Cross-workflow contracts for a fictional resident's private support location."""

import json
from unittest.mock import Mock

from backend.heatshield_api.db import get_session
from backend.heatshield_api.seed import seed_cooling_centres
from backend.heatshield_api.services.geocoding import GeocodingService
from db_helpers import database_state
from test_ai_suggestion_decisions import VALID_OUTPUT, approve
from test_duplicate_reviews import candidates, decide


def test_location_change_preserves_booking_and_review_history_but_invalidates_stale_decisions(
    app, authorised_client, make_request, monkeypatch, caplog
):
    postcode = "GIR 0AA"
    pair = (52.123456, -2.234567)
    lookup = Mock(return_value=pair)
    monkeypatch.setattr(GeocodingService, "coordinates", lookup)
    source = make_request(
        description="A fictional resident needs a cool place to sit.",
        postcode=postcode.lower(),
    )
    lookup.assert_called_once_with(postcode)
    candidate = make_request()
    detail = f"/api/requests/{source['id']}"
    read = authorised_client.get
    location = read(f"{detail}/location").get_json()
    assert location["position_status"] == "approximate"

    with app.app_context():
        seed_cooling_centres(get_session())
    centre = next(
        row for row in read("/api/centres").get_json() if row["available_places"] > 0
    )
    booking = authorised_client.post(
        "/api/bookings", json={"request_id": source["id"], "centre_id": centre["id"]}
    )
    assert booking.status_code == 201
    bookings_before = read("/api/bookings").get_json()
    centres_before = read("/api/centres").get_json()

    adapter = Mock()
    adapter.suggest.return_value = VALID_OUTPUT
    app.config["AI_ADAPTER"] = adapter
    suggestion = authorised_client.post(
        "/api/ai/suggestions", json={"request_id": source["id"]}
    )
    assert suggestion.status_code == 201
    (ai_input,) = adapter.suggest.call_args.args
    assert set(ai_input) == {"description", "category", "area", "town_city"}
    assert all(value not in str(ai_input) for value in (postcode, *map(str, pair)))

    review = decide(authorised_client, source, candidate)
    assert review.status_code == 201
    assert candidates(authorised_client, source).get_json()["candidates"] == []
    expected = {"expected_request_updated_at": source["updated_at"]}
    noop = authorised_client.patch(
        f"{detail}/location",
        json={
            **expected,
            "action": "set",
            "postcode": postcode,
            "town_city": source["town_city"],
            "area": source["area"],
        },
    )
    assert noop.get_json() == location
    assert read(f"{detail}/duplicate-reviews").get_json()["reviews"][0]["is_current"]
    changed = authorised_client.patch(
        f"{detail}/location", json={**expected, "action": "remove"}
    )
    assert changed.status_code == 200
    assert changed.get_json()["request_updated_at"] != source["updated_at"]

    history = read(f"{detail}/duplicate-reviews").get_json()["reviews"]
    assert history == [{**review.get_json(), "is_current": False}]
    assert candidates(authorised_client, source).get_json()["candidates"] == [
        {"id": candidate["id"], "updated_at": candidate["updated_at"]}
    ]
    suggestion_id = suggestion.get_json()["id"]
    rejected = approve(authorised_client, suggestion_id)
    assert (
        rejected.status_code == 409
        and rejected.get_json()["error"]["code"] == "request_changed"
    )
    assert (
        read(f"/api/ai/suggestions/{suggestion_id}").get_json()["status"] == "pending"
    )
    assert read("/api/bookings").get_json() == bookings_before
    assert read("/api/centres").get_json() == centres_before
    for surface in (
        source,
        bookings_before,
        centres_before,
        history,
        suggestion.get_json(),
    ):
        assert all(value not in str(surface) for value in (postcode, *map(str, pair)))

    completed = [
        record
        for record in caplog.records
        if record.name == app.logger.name
        and getattr(record, "event", None) == "request.completed"
    ]
    assert any(
        record.route == "/api/requests/<request_id>/location" for record in completed
    )
    assert any(record.status_code == 409 for record in completed)
    for record in completed:
        assert all(
            value not in str(vars(record)) for value in (postcode, *map(str, pair))
        )


def test_location_update_preserves_open_emergency_flag_and_refreshes_review_precondition(
    authorised_client, make_request, monkeypatch
):
    monkeypatch.setattr(
        GeocodingService, "coordinates", lambda self, postcode: (53.5, -2.4)
    )
    record = make_request(description="Fictional neighbour collapsed in the heat.")
    detail = f"/api/requests/{record['id']}"
    flag = record["emergency"]
    assert flag["status"] == "open"
    flags_before = authorised_client.get(f"{detail}/emergency-flags").get_json()
    version = record["updated_at"]
    saved = authorised_client.patch(
        f"{detail}/location",
        json={
            "action": "set",
            "postcode": "BL3 5AB",
            "town_city": record["town_city"],
            "area": record["area"],
            "expected_request_updated_at": version,
        },
    )
    assert saved.status_code == 200
    refreshed = authorised_client.get(detail).get_json()
    assert refreshed["updated_at"] == saved.get_json()["request_updated_at"] != version
    assert refreshed["description_revision"] == record["description_revision"]
    assert refreshed["emergency"] == flag
    assert authorised_client.get(f"{detail}/emergency-flags").get_json() == flags_before
    blocked = authorised_client.patch(detail, json={"status": "resolved"})
    assert (
        blocked.status_code == 409
        and blocked.get_json()["error"]["code"] == "emergency_review_required"
    )

    review_url = f"/api/emergency-flags/{flag['id']}/close"
    decision = {"outcome": "dismissed", "note": "Fictional staff review."}
    stale = authorised_client.post(
        review_url, json={**decision, "expected_request_updated_at": version}
    )
    assert (
        stale.status_code == 409
        and stale.get_json()["error"]["code"] == "request_changed"
    )
    current = authorised_client.post(
        review_url,
        json={**decision, "expected_request_updated_at": refreshed["updated_at"]},
    )
    assert current.status_code == 200 and current.get_json()["status"] == "dismissed"


def test_move_updates_search_duplicate_matches_and_ai_locality_in_one_audited_edit(
    app, authorised_client, db_path, make_request, monkeypatch
):
    lookup = Mock(side_effect=[(53.5, -2.5), (51.5, -0.125)])
    monkeypatch.setattr(GeocodingService, "coordinates", lookup)
    source = make_request(
        postcode="BL1 1AA", description="Fictional request for a cool place."
    )
    old_match = make_request()
    new_match = make_request(town_city="London", area="South Ward")
    before = candidates(authorised_client, source).get_json()["candidates"]
    assert [row["id"] for row in before] == [old_match["id"]]

    location = f"/api/requests/{source['id']}/location"
    response = authorised_client.patch(
        location,
        json={
            "action": "set",
            "expected_request_updated_at": source["updated_at"],
            "town_city": " London ",
            "area": " North Ward ",
            "postcode": "sw1a1aa",
        },
    )
    assert response.status_code == 200
    saved = response.get_json()
    assert saved["town_city"] == "London" and saved["area"] == "North Ward"
    assert saved["postcode"] == "SW1A 1AA" and saved["position_status"] == "approximate"
    assert saved["request_updated_at"] != source["updated_at"]
    assert [args.args for args in lookup.call_args_list] == [
        ("BL1 1AA",),
        ("SW1A 1AA",),
    ]

    def search(**filters):
        results = authorised_client.get(
            "/api/requests", query_string=filters
        ).get_json()["results"]
        return [row["id"] for row in results]

    assert search(q="Bolton") == [old_match["id"]]
    assert search(q="London", area="north ward") == [source["id"]]
    after = candidates(authorised_client, source).get_json()["candidates"]
    assert [row["id"] for row in after] == [new_match["id"]]

    state = database_state(db_path)
    stored = next(row for row in state["support_requests"] if row["id"] == source["id"])
    assert (stored["latitude"], stored["longitude"]) == (51.5, -0.125)
    assert stored["updated_at"] == saved["request_updated_at"]
    assert stored["description_revision"] == source["description_revision"]
    [event] = state["audit_logs"]
    assert event["action"] == "request.updated" and event["entity_id"] == source["id"]
    assert event["before_json"] is None
    assert json.loads(event["after_json"]) == {
        "changed_fields": ["area", "latitude", "longitude", "postcode", "town_city"]
    }

    adapter = Mock()
    adapter.suggest.return_value = VALID_OUTPUT
    app.config["AI_ADAPTER"] = adapter
    suggestion = authorised_client.post(
        "/api/ai/suggestions", json={"request_id": source["id"]}
    )
    assert suggestion.status_code == 201
    adapter.suggest.assert_called_once_with(
        {
            "category": source["category"],
            "description": source["description"],
            "town_city": "London",
            "area": "North Ward",
        }
    )
