# This file tests authenticated support-request updates and validation.
# It checks atomic changes, UTC versions, no-op behaviour and concurrent edits.

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Lock, local

import pytest

from backend.heatshield_api import create_app
from backend.heatshield_api.db import get_db
from backend.heatshield_api.routes import requests as request_routes

STATUSES = ["open", "in_progress", "resolved", "cancelled"]


@pytest.fixture(autouse=True)
def authenticated_request_operations(authorised_client):
    """Use authorised staff for request behaviour tests."""


def url(request_id):
    return f"/api/requests/{request_id}"


def assert_invalid_request(response, field=None):
    assert response.status_code == 400
    error = response.get_json()["error"]
    assert error["code"] == "invalid_request"
    assert error["message"]
    if field:
        assert field in error["fields"]


@pytest.fixture
def fixed_clock(monkeypatch):
    """Make the 'current time' controllable so timestamp changes are testable."""
    clock = {"now": "2026-11-20T10:00:00.000Z"}
    monkeypatch.setattr(
        "backend.heatshield_api.routes.requests.utc_now", lambda: clock["now"]
    )
    return clock


def test_update_changes_only_the_supplied_field(client, make_request):
    created = make_request()

    response = client.patch(url(created["id"]), json={"priority": "urgent"})

    assert response.status_code == 200
    body = response.get_json()
    assert body["priority"] == "urgent"
    for field in ["resident_name", "phone_number", "town_city", "area", "category"]:
        assert body[field] == created[field]


def test_several_fields_can_be_updated_at_once(client, make_request):
    created = make_request()

    response = client.patch(
        url(created["id"]),
        json={
            "resident_name": "Updated Resident",
            "phone_number": "+44 7700 900999",
            "town_city": "Salford",
            "area": "Pendleton",
            "category": "welfare_visit",
            "priority": "low",
            "status": "in_progress",
        },
    )

    body = response.get_json()
    assert response.status_code == 200
    assert body["resident_name"] == "Updated Resident"
    assert body["phone_number"] == "+44 7700 900999"
    assert body["town_city"] == "Salford"
    assert body["area"] == "Pendleton"
    assert body["category"] == "welfare_visit"
    assert body["priority"] == "low"
    assert body["status"] == "in_progress"


@pytest.mark.parametrize("status", STATUSES)
def test_every_status_in_the_list_is_accepted(client, make_request, status):
    created = make_request()

    response = client.patch(url(created["id"]), json={"status": status})

    assert response.status_code == 200
    assert response.get_json()["status"] == status


@pytest.mark.parametrize(
    "category", ["cooling_space", "welfare_visit", "practical_assistance"]
)
def test_category_can_be_changed_to_any_supported_category(
    client, make_request, category
):
    created = make_request(category="welfare_visit")

    response = client.patch(url(created["id"]), json={"category": category})

    assert response.get_json()["category"] == category


def test_surrounding_whitespace_is_removed(client, make_request):
    created = make_request()

    response = client.patch(url(created["id"]), json={"town_city": "  Salford  "})

    assert response.get_json()["town_city"] == "Salford"


def test_update_is_saved_in_sqlite(client, make_request, saved_requests):
    created = make_request()

    client.patch(url(created["id"]), json={"status": "resolved", "area": "Harwood"})

    row = saved_requests()[0]
    assert row["status"] == "resolved"
    assert row["area"] == "Harwood"


def test_update_persists_for_a_new_app_instance(
    app, client, db_path, make_request, auth_headers
):
    created = make_request()
    client.patch(url(created["id"]), json={"status": "resolved"})

    restarted = create_app({
        "TESTING": True,
        "DATABASE": str(db_path),
        "API_JWT_SECRET": app.config["API_JWT_SECRET"],
        "API_JWT_ISSUER": app.config["API_JWT_ISSUER"],
        "API_JWT_AUDIENCE": app.config["API_JWT_AUDIENCE"],
    })
    response = restarted.test_client().get("/api/requests", headers=auth_headers)
    assert response.status_code == 200
    results = response.get_json()["results"]

    assert results[0]["status"] == "resolved"


def test_id_and_created_at_never_change(client, make_request, fixed_clock):
    created = make_request()
    fixed_clock["now"] = "2026-11-21T09:30:00Z"

    body = client.patch(url(created["id"]), json={"priority": "high"}).get_json()

    assert body["id"] == created["id"]
    assert body["created_at"] == created["created_at"]


def test_updated_at_changes_when_something_changes(client, make_request, fixed_clock):
    created = make_request()
    fixed_clock["now"] = "2026-11-21T09:30:00Z"

    body = client.patch(url(created["id"]), json={"priority": "high"}).get_json()

    assert body["updated_at"] == "2026-11-21T09:30:00.000Z"
    assert body["updated_at"] != created["updated_at"]


def test_updated_at_is_new_even_when_update_follows_creation_immediately(
    client, make_request
):
    created = make_request()

    body = client.patch(url(created["id"]), json={"priority": "urgent"}).get_json()

    assert body["updated_at"] > created["updated_at"]
    assert body["created_at"] == created["created_at"]


def test_each_genuine_update_gets_a_strictly_newer_updated_at(
    client, make_request, fixed_clock
):
    created = make_request()
    # The clock has not moved since creation, as when two edits land together.
    seen = [created["updated_at"]]
    for priority in ("high", "urgent", "low"):
        body = client.patch(url(created["id"]), json={"priority": priority}).get_json()
        seen.append(body["updated_at"])

    assert seen == sorted(seen)
    assert len(set(seen)) == len(seen)


def test_concurrent_updates_use_the_latest_record_and_timestamp(
    app, make_request, fixed_clock, monkeypatch, saved_requests, auth_headers
):
    created = make_request()
    fixed_clock["now"] = "2026-11-20T10:00:00.001Z"

    original_find_request = request_routes.find_request
    initial_reads = Barrier(2)
    thread_state = local()
    connection_ids = set()
    connection_ids_lock = Lock()

    def synchronized_find_request(db, request_id):
        row = original_find_request(db, request_id)
        if not getattr(thread_state, "initial_read_complete", False):
            thread_state.initial_read_complete = True
            with connection_ids_lock:
                connection_ids.add(id(db))
            initial_reads.wait(timeout=5)
        return row

    monkeypatch.setattr(request_routes, "find_request", synchronized_find_request)

    def update(payload):
        with app.test_client() as update_client:
            response = update_client.patch(
                url(created["id"]), json=payload, headers=auth_headers
            )
            return response.status_code, response.get_json()

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(
            executor.map(update, ({"priority": "urgent"}, {"status": "resolved"}))
        )

    assert [status for status, _ in results] == [200, 200]
    assert len(connection_ids) == 2
    timestamps = sorted(body["updated_at"] for _, body in results)
    assert timestamps == [
        "2026-11-20T10:00:00.001Z",
        "2026-11-20T10:00:00.002Z",
    ]
    persisted = saved_requests()[0]
    assert persisted["priority"] == "urgent"
    assert persisted["status"] == "resolved"
    assert persisted["updated_at"] == timestamps[-1]


def test_update_with_identical_values_is_a_no_op(
    client, make_request, fixed_clock, saved_requests
):
    created = make_request()
    before = saved_requests()
    fixed_clock["now"] = "2026-11-21T09:30:00Z"

    response = client.patch(
        url(created["id"]), json={"priority": created["priority"], "area": " Town Centre "}
    )

    assert response.status_code == 200
    assert response.get_json()["updated_at"] == created["updated_at"]
    assert saved_requests() == before


def test_update_does_not_touch_other_requests(client, make_request, saved_requests):
    first = make_request()
    second = make_request(resident_name="Second Resident")

    client.patch(url(first["id"]), json={"status": "resolved"})

    rows = {row["id"]: row for row in saved_requests()}
    assert rows[second["id"]]["status"] == "open"
    assert rows[second["id"]]["resident_name"] == "Second Resident"


def test_missing_request_returns_404(client):
    response = client.patch(url(9999), json={"status": "resolved"})

    assert response.status_code == 404
    error = response.get_json()["error"]
    assert error["code"] == "request_not_found"
    assert error["message"]


def test_non_numeric_id_returns_json_404(client):
    response = client.patch("/api/requests/abc", json={"status": "resolved"})

    assert response.status_code == 404
    assert response.get_json()["error"]["code"] == "request_not_found"


@pytest.mark.parametrize("request_id", [1000000000000000000, 9223372036854775807])
@pytest.mark.parametrize("prefix", ["", "000"])
def test_get_and_patch_support_19_digit_request_ids(
    app, client, valid_payload, saved_requests, request_id, prefix
):
    """Both routes must reach the same explicitly assigned SQLite-range ID."""
    with app.app_context():
        db = get_db()
        db.execute(
            "INSERT INTO support_requests (id, resident_name, phone_number, town_city,"
            " area, category, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                request_id, valid_payload["resident_name"], valid_payload["phone_number"],
                valid_payload["town_city"], valid_payload["area"], valid_payload["category"],
                "2026-11-20T10:00:00.000Z", "2026-11-20T10:00:00.000Z",
            ),
        )
        db.commit()

    path = url(f"{prefix}{request_id}")
    detail = client.get(path)
    assert detail.status_code == 200
    original = detail.get_json()
    assert original["id"] == request_id

    response = client.patch(path, json={"priority": "high"})
    assert response.status_code == 200
    updated = response.get_json()
    assert updated["id"] == request_id
    assert updated["priority"] == "high"
    assert updated["updated_at"] > original["updated_at"]
    for field in original.keys() - {"priority", "updated_at"}:
        assert updated[field] == original[field]
    assert saved_requests() == [updated]
    assert client.get(path).get_json() == updated
    with app.app_context():
        events = get_db().execute(
            "SELECT action, entity_id, staff_user_id FROM audit_logs ORDER BY id"
        ).fetchall()
        assert [tuple(event) for event in events] == [
            ("request.updated", request_id, "test-staff-1")
        ]


@pytest.mark.parametrize("request_id", [
    "0", "-1", "1.0", "+1", "abc", "\u0661", "9223372036854775808",
    "0009223372036854775808", pytest.param("9" * 5000, id="5000-digits"),
])
def test_invalid_request_path_ids_preserve_errors_and_data(
    app, client, make_request, saved_requests, request_id
):
    created = make_request()

    detail = client.get(url(request_id))
    assert detail.status_code == 400
    assert detail.get_json()["error"]["code"] == "invalid_request"
    update = client.patch(url(request_id), json={"priority": "high"})
    assert update.status_code == 404
    assert update.get_json()["error"]["code"] == "request_not_found"
    assert saved_requests() == [created]
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0] == 0


@pytest.mark.parametrize("request_id", [1000000000000000000, 9223372036854775807])
def test_missing_19_digit_request_id_returns_404(client, request_id):
    for response in (
        client.get(url(request_id)),
        client.patch(url(request_id), json={"priority": "high"}),
    ):
        assert response.status_code == 404
        assert response.get_json()["error"]["code"] == "request_not_found"


def test_missing_request_is_not_created_by_patch(client, saved_requests):
    client.patch(url(1), json={"status": "resolved"})

    assert saved_requests() == []


def test_unknown_status_is_rejected(client, make_request):
    created = make_request()

    assert_invalid_request(
        client.patch(url(created["id"]), json={"status": "done"}), "status"
    )


def test_unknown_category_is_rejected(client, make_request):
    created = make_request()

    assert_invalid_request(
        client.patch(url(created["id"]), json={"category": "free_pizza"}), "category"
    )


def test_unknown_priority_is_rejected(client, make_request):
    created = make_request()

    assert_invalid_request(
        client.patch(url(created["id"]), json={"priority": "whenever"}), "priority"
    )


@pytest.mark.parametrize("phone_number", ["-------", "123", "1234567890123456", "call me"])
def test_phone_validation_is_reused_for_updates(client, make_request, phone_number):
    created = make_request()

    assert_invalid_request(
        client.patch(url(created["id"]), json={"phone_number": phone_number}),
        "phone_number",
    )


def test_valid_formatted_phone_number_is_accepted(client, make_request):
    created = make_request()

    response = client.patch(
        url(created["id"]), json={"phone_number": "(01204) 900-123"}
    )

    assert response.status_code == 200
    assert response.get_json()["phone_number"] == "(01204) 900-123"


@pytest.mark.parametrize("value", ["   ", "", 123, None, ["Bolton"], "x" * 101])
def test_blank_non_text_or_overlong_value_is_rejected(client, make_request, value):
    created = make_request()

    assert_invalid_request(
        client.patch(url(created["id"]), json={"town_city": value}), "town_city"
    )


@pytest.mark.parametrize(
    "field", ["id", "created_at", "updated_at", "updated_by", "staff_id", "nonsense"]
)
def test_server_controlled_and_unknown_fields_are_rejected(
    client, make_request, field
):
    created = make_request()

    assert_invalid_request(client.patch(url(created["id"]), json={field: 1}), field)


def test_empty_update_is_rejected(client, make_request):
    created = make_request()

    assert_invalid_request(client.patch(url(created["id"]), json={}))


def test_body_that_is_not_json_is_rejected(client, make_request):
    created = make_request()

    response = client.patch(
        url(created["id"]), data="not json", content_type="application/json"
    )

    assert_invalid_request(response)


def test_json_body_that_is_not_an_object_is_rejected(client, make_request):
    created = make_request()

    assert_invalid_request(client.patch(url(created["id"]), json=["status"]))


def test_missing_body_is_rejected(client, make_request):
    created = make_request()

    assert_invalid_request(client.patch(url(created["id"])))


def test_rejected_update_changes_nothing_in_the_database(
    client, make_request, saved_requests, fixed_clock
):
    created = make_request()
    before = saved_requests()
    fixed_clock["now"] = "2026-11-21T09:30:00Z"

    # One valid change mixed with one invalid change must be applied as neither.
    response = client.patch(
        url(created["id"]), json={"status": "resolved", "priority": "whenever"}
    )

    assert_invalid_request(response, "priority")
    assert saved_requests() == before


@pytest.mark.parametrize(
    "field", ["resident_name", "phone_number", "town_city", "area"]
)
def test_nul_character_in_updated_free_text_is_rejected(
    client, make_request, saved_requests, field
):
    created = make_request()
    before = saved_requests()

    response = client.patch(url(created["id"]), json={field: f"Invalid\x00{field}"})

    assert_invalid_request(response, field)
    assert saved_requests() == before


def test_missing_request_error_does_not_echo_personal_details(client):
    response = client.patch(url(9999), json={"resident_name": "Secret Name"})

    assert "Secret Name" not in response.get_data(as_text=True)
