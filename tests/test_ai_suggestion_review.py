# This file tests saving and reading AI suggestions for staff review (US08b, part 1).
# A saved suggestion is pending until staff decide; saving it never changes the
# support request, its bookings or the audit history. Only one suggestion per
# request may be pending at a time. All residents and requests here are fictional.

import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

from auth_helpers import staff_headers
from db_helpers import database_state

AI_FIELDS = (
    "summary", "category", "priority", "reason", "support_option", "missing_information", "source",
)
SUGGESTION_FIELDS = {
    "id", "request_id", "status", *AI_FIELDS, "staff_values", "created_at", "created_by",
    "edited_by", "edited_at", "reviewed_by", "reviewed_at", "rejection_reason",
    "request_updated_at", "safety_flags",
}
VALID_OUTPUT = {
    "summary": "Resident asks for help during a heatwave.",
    "category": "cooling_space",
    "priority": "medium",
    "reason": "Heat at home.",
    "support_option": "Staff to choose a cooling centre.",
    "missing_information": ["exact address or current location"],
    "source": "test_fixture",
}
DESCRIPTION = "My flat is very hot and I would like somewhere cooler to sit."


class StaticAdapter:
    def __init__(self, output):
        self.output = output
        self.calls = 0

    def suggest(self, ai_input):
        self.calls += 1
        return self.output


class TimeoutAdapter:
    def suggest(self, ai_input):
        raise TimeoutError("simulated AI timeout")


@pytest.fixture
def adapter(app):
    chosen = StaticAdapter(VALID_OUTPUT)
    app.config["AI_ADAPTER"] = chosen
    return chosen


@pytest.fixture
def request_id(authorised_client, make_request):
    return make_request(description=DESCRIPTION)["id"]


def create(client, request_id):
    return client.post("/api/ai/suggestions", json={"request_id": request_id})


def saved_suggestions(db_path):
    """Read saved suggestions straight from the SQLite file."""
    with closing(sqlite3.connect(db_path)) as connection:
        connection.row_factory = sqlite3.Row
        return [dict(row) for row in connection.execute("SELECT * FROM ai_suggestions ORDER BY id")]


def set_status(db_path, suggestion_id, status):
    """Set a decision directly, so filter tests do not depend on the decision endpoints."""
    with closing(sqlite3.connect(db_path)) as connection:
        connection.execute(
            "UPDATE ai_suggestions SET status = ? WHERE id = ?", (status, suggestion_id)
        )
        connection.commit()


# --- Saving a suggestion -----------------------------------------------------


def test_a_suggestion_is_saved_as_pending_for_staff_review(
    authorised_client, adapter, request_id, db_path
):
    response = create(authorised_client, request_id)

    assert response.status_code == 201
    body = response.get_json()
    assert set(body) == SUGGESTION_FIELDS
    assert response.headers["Location"] == f"/api/ai/suggestions/{body['id']}"
    assert body["request_id"] == request_id
    assert body["status"] == "pending"
    assert {field: body[field] for field in AI_FIELDS} == VALID_OUTPUT
    assert body["staff_values"] is None
    assert body["created_by"] == "test-staff-1"  # the verified token identity
    assert body["created_at"].endswith("Z")
    for field in ("edited_by", "edited_at", "reviewed_by", "reviewed_at", "rejection_reason"):
        assert body[field] is None
    # Approval never books a centre (team decision on PR #23), so there is no booking link.
    assert "booking_id" not in body
    assert [row["id"] for row in saved_suggestions(db_path)] == [body["id"]]


def test_saving_a_suggestion_never_changes_requests_bookings_or_audit(
    authorised_client, adapter, request_id, db_path
):
    before = database_state(db_path)

    assert create(authorised_client, request_id).status_code == 201

    assert database_state(db_path) == before


def test_not_assessed_values_are_saved_as_empty(app, authorised_client, request_id):
    app.config["AI_ADAPTER"] = StaticAdapter(dict(
        VALID_OUTPUT, category=None, priority=None,
        missing_information=["type of support needed"],
    ))

    body = create(authorised_client, request_id).get_json()

    assert body["category"] is None and body["priority"] is None
    assert body["missing_information"] == ["type of support needed"]


def test_only_one_pending_suggestion_per_request(
    authorised_client, adapter, request_id, db_path
):
    first = create(authorised_client, request_id).get_json()

    response = create(authorised_client, request_id)

    assert response.status_code == 409
    error = response.get_json()["error"]
    assert error["code"] == "suggestion_already_pending"
    assert error["existing_suggestion_id"] == first["id"]
    assert adapter.calls == 1  # the AI is not asked again
    assert len(saved_suggestions(db_path)) == 1


def test_a_new_suggestion_is_allowed_after_a_decision(
    authorised_client, adapter, request_id, db_path
):
    first = create(authorised_client, request_id).get_json()
    set_status(db_path, first["id"], "rejected")

    second = create(authorised_client, request_id)

    assert second.status_code == 201
    assert second.get_json()["id"] != first["id"]


def test_the_database_allows_only_one_pending_suggestion_per_request(
    authorised_client, adapter, request_id, db_path
):
    create(authorised_client, request_id)
    row = saved_suggestions(db_path)[0]
    row.pop("id")

    with closing(sqlite3.connect(db_path)) as connection, pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            f"INSERT INTO ai_suggestions ({', '.join(row)}) VALUES ({', '.join('?' for _ in row)})",
            tuple(row.values()),
        )


@pytest.mark.parametrize("failing", [StaticAdapter({"summary": "incomplete"}), TimeoutAdapter()],
                         ids=["invalid_output", "timeout"])
def test_nothing_is_saved_when_the_ai_fails(app, authorised_client, request_id, db_path, failing):
    app.config["AI_ADAPTER"] = failing

    response = create(authorised_client, request_id)

    assert response.status_code in (502, 503)
    assert saved_suggestions(db_path) == []


def test_a_request_deleted_while_the_ai_runs_is_not_given_a_suggestion(
    app, authorised_client, request_id, db_path
):
    class DeletingAdapter(StaticAdapter):
        def suggest(self, ai_input):
            # Another staff member deletes the request during the AI call.
            with closing(sqlite3.connect(db_path)) as connection:
                connection.execute(
                    "UPDATE support_requests SET deleted_at = '2026-11-26T09:00:00.000Z' WHERE id = ?",
                    (request_id,),
                )
                connection.commit()
            return super().suggest(ai_input)

    app.config["AI_ADAPTER"] = DeletingAdapter(VALID_OUTPUT)

    response = create(authorised_client, request_id)

    assert response.status_code == 404
    assert response.get_json()["error"]["code"] == "request_not_found"
    assert saved_suggestions(db_path) == []


def staff_client(app):
    """A separate client, as another staff member's browser would be."""
    client = app.test_client()
    client.environ_base["HTTP_AUTHORIZATION"] = staff_headers(
        app, "other-staff", ["requests:read", "requests:write"]
    )["Authorization"]
    return client


@pytest.mark.parametrize("change", [
    {"description": "My flat is very hot and I now need a home visit instead."},
    {"category": "welfare_visit"},
    {"status": "resolved"},
])
def test_a_request_changed_while_the_ai_runs_is_not_given_a_suggestion(
    app, authorised_client, request_id, db_path, change
):
    class ChangingAdapter(StaticAdapter):
        def suggest(self, ai_input):
            # Another staff member updates the request through the normal API
            # while the AI is still working on the old version.
            response = staff_client(app).patch(f"/api/requests/{request_id}", json=change)
            assert response.status_code == 200, response.get_json()
            return super().suggest(ai_input)

    app.config["AI_ADAPTER"] = ChangingAdapter(VALID_OUTPUT)

    response = create(authorised_client, request_id)

    assert response.status_code == 409
    assert response.get_json()["error"]["code"] == "request_changed"
    assert saved_suggestions(db_path) == []
    # Nothing blocks a new attempt on the current version.
    app.config["AI_ADAPTER"] = StaticAdapter(VALID_OUTPUT)
    expected = 201 if change.get("status") != "resolved" else 409
    assert create(authorised_client, request_id).status_code == expected


def test_the_saved_suggestion_records_the_assessed_request_version(
    authorised_client, adapter, request_id, db_path
):
    request_version = authorised_client.get(f"/api/requests/{request_id}").get_json()["updated_at"]

    body = create(authorised_client, request_id).get_json()

    assert body["request_updated_at"] == request_version
    assert saved_suggestions(db_path)[0]["request_updated_at"] == request_version


@pytest.mark.parametrize("status", ["resolved", "cancelled"])
def test_closed_requests_are_not_sent_to_the_ai(authorised_client, adapter, request_id, db_path, status):
    assert authorised_client.patch(
        f"/api/requests/{request_id}", json={"status": status}
    ).status_code == 200

    response = create(authorised_client, request_id)

    assert response.status_code == 409
    assert response.get_json()["error"]["code"] == "request_not_open"
    assert adapter.calls == 0
    assert saved_suggestions(db_path) == []


def test_two_simultaneous_requests_save_only_one_suggestion(app, request_id, db_path):
    both_running = threading.Barrier(2, timeout=10)

    class WaitingAdapter(StaticAdapter):
        def suggest(self, ai_input):
            # Both calls have passed the first check before either saves.
            both_running.wait()
            return super().suggest(ai_input)

    app.config["AI_ADAPTER"] = WaitingAdapter(VALID_OUTPUT)

    def call(_):
        return create(staff_client(app), request_id)

    with ThreadPoolExecutor(max_workers=2) as executor:
        responses = list(executor.map(call, range(2)))

    codes = sorted(response.status_code for response in responses)
    assert codes == [201, 409]
    conflict = next(r for r in responses if r.status_code == 409).get_json()["error"]
    saved = saved_suggestions(db_path)
    assert len(saved) == 1
    assert conflict == {
        "code": "suggestion_already_pending",
        "message": conflict["message"],
        "existing_suggestion_id": saved[0]["id"],
    }


def test_saving_requires_requests_write(app, adapter, request_id):
    headers = staff_headers(app, "read-only-staff", ["requests:read"])

    response = app.test_client().post(
        "/api/ai/suggestions", json={"request_id": request_id}, headers=headers
    )

    assert response.status_code == 403
    assert adapter.calls == 0


# --- Reading suggestions -----------------------------------------------------


def test_one_suggestion_can_be_read(authorised_client, adapter, request_id):
    created = create(authorised_client, request_id).get_json()

    response = authorised_client.get(f"/api/ai/suggestions/{created['id']}")

    assert response.status_code == 200
    assert response.get_json() == created


@pytest.mark.parametrize("suggestion_id", ["999", "0", "abc", "-1", "9" * 30])
def test_unknown_suggestion_returns_404(authorised_client, suggestion_id):
    response = authorised_client.get(f"/api/ai/suggestions/{suggestion_id}")

    assert response.status_code == 404
    assert response.get_json()["error"]["code"] == "suggestion_not_found"


def test_suggestions_of_a_deleted_request_are_hidden(authorised_client, adapter, request_id):
    created = create(authorised_client, request_id).get_json()
    assert authorised_client.delete(f"/api/requests/{request_id}").status_code == 204

    one = authorised_client.get(f"/api/ai/suggestions/{created['id']}")
    listed = authorised_client.get("/api/ai/suggestions")

    assert one.status_code == 404
    assert one.get_json()["error"]["code"] == "request_not_found"
    assert listed.get_json() == {"count": 0, "results": []}


def test_suggestions_are_listed_newest_first_and_filtered(
    authorised_client, adapter, make_request, request_id, db_path
):
    other_id = make_request(description=DESCRIPTION)["id"]
    first = create(authorised_client, request_id).get_json()
    set_status(db_path, first["id"], "rejected")
    second = create(authorised_client, request_id).get_json()
    other = create(authorised_client, other_id).get_json()

    everything = authorised_client.get("/api/ai/suggestions").get_json()
    for_request = authorised_client.get(f"/api/ai/suggestions?request_id={request_id}").get_json()
    pending = authorised_client.get(
        f"/api/ai/suggestions?request_id={request_id}&status=pending"
    ).get_json()

    assert [row["id"] for row in everything["results"]] == [other["id"], second["id"], first["id"]]
    assert everything["count"] == 3
    assert [row["id"] for row in for_request["results"]] == [second["id"], first["id"]]
    assert for_request["results"][1]["status"] == "rejected"  # review history is kept
    assert [row["id"] for row in pending["results"]] == [second["id"]]


@pytest.mark.parametrize("query", [
    "status=proposed", "request_id=abc", "request_id=0", "unknown=1",
    "status=pending&status=rejected", "request_id=",
])
def test_invalid_list_filters_are_rejected(authorised_client, query):
    response = authorised_client.get(f"/api/ai/suggestions?{query}")

    assert response.status_code == 400
    assert response.get_json()["error"]["code"] == "invalid_request"


@pytest.mark.parametrize("path", ["/api/ai/suggestions", "/api/ai/suggestions/1"])
def test_reading_requires_requests_read(app, path):
    headers = staff_headers(app, "booking-staff", ["bookings:read"])

    assert app.test_client().get(path).status_code == 401
    assert app.test_client().get(path, headers=headers).status_code == 403
