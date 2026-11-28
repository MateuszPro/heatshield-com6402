# This file tests staff decisions on saved AI suggestions (US08b, part 2):
# editing, approving and rejecting. Staff make the final decision; approval
# applies the agreed category and priority to the request but never creates a
# booking (team decision on PR #23). A booking is a separate call to the booking
# API, and if it fails the approval stands. Every decision sends back the
# suggestion's edited_at as staff saw it (expected_edited_at), so nobody acts on
# a version that someone else has changed since. All residents and requests here
# are fictional.

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

from auth_helpers import staff_headers
from backend.heatshield_api.db import get_session
from backend.heatshield_api.routes import ai_suggestions as ai_routes
from backend.heatshield_api.routes import requests as request_routes
from backend.heatshield_api.seed import seed_cooling_centres
from db_helpers import database_state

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
STAFF = "test-staff-1"  # the verified identity of the authorised client


class StaticAdapter:
    def __init__(self, output):
        self.output = output

    def suggest(self, ai_input):
        return self.output


@pytest.fixture
def adapter(app):
    app.config["AI_ADAPTER"] = StaticAdapter(VALID_OUTPUT)


@pytest.fixture
def request_id(authorised_client, make_request):
    # The request starts with different values from the AI's, so approval is visible.
    return make_request(
        description=DESCRIPTION, category="welfare_visit", priority="low"
    )["id"]


@pytest.fixture
def suggestion(authorised_client, adapter, request_id):
    response = authorised_client.post("/api/ai/suggestions", json={"request_id": request_id})
    assert response.status_code == 201, response.get_json()
    return response.get_json()


def path(suggestion_id, action=""):
    return f"/api/ai/suggestions/{suggestion_id}" + (f"/{action}" if action else "")


def seen(client, suggestion_id, body):
    """Add the version staff are looking at, as the review screen would."""
    if not isinstance(body, dict) or "expected_edited_at" in body:
        return body
    current = client.get(path(suggestion_id))
    edited_at = current.get_json()["edited_at"] if current.status_code == 200 else None
    return {**body, "expected_edited_at": edited_at}


def edit(client, suggestion_id, body):
    return client.patch(path(suggestion_id), json=seen(client, suggestion_id, body))


def approve(client, suggestion_id, body=None):
    body = {} if body is None else body
    return client.post(path(suggestion_id, "approve"), json=seen(client, suggestion_id, body))


def reject(client, suggestion_id, body):
    return client.post(path(suggestion_id, "reject"), json=seen(client, suggestion_id, body))


def read_request(client, request_id):
    return client.get(f"/api/requests/{request_id}").get_json()


def stored_suggestion(db_path, suggestion_id):
    with closing(sqlite3.connect(db_path)) as connection:
        connection.row_factory = sqlite3.Row
        row = connection.execute(
            "SELECT * FROM ai_suggestions WHERE id = ?", (suggestion_id,)
        ).fetchone()
        return dict(row)


def audit_events(db_path, entity_type):
    with closing(sqlite3.connect(db_path)) as connection:
        connection.row_factory = sqlite3.Row
        return [
            {
                "action": row["action"],
                "entity_id": row["entity_id"],
                "staff_user_id": row["staff_user_id"],
                "before": json.loads(row["before_json"]) if row["before_json"] else None,
                "after": json.loads(row["after_json"]),
            }
            for row in connection.execute(
                "SELECT * FROM audit_logs WHERE entity_type = ? ORDER BY id", (entity_type,)
            )
        ]


def set_status(db_path, suggestion_id, status):
    with closing(sqlite3.connect(db_path)) as connection:
        connection.execute(
            "UPDATE ai_suggestions SET status = ? WHERE id = ?", (status, suggestion_id)
        )
        connection.commit()


def code(response):
    return response.get_json()["error"]["code"]


# --- Editing a suggestion ----------------------------------------------------


def test_staff_can_correct_category_priority_and_support_option(
    authorised_client, suggestion, request_id, db_path
):
    before = database_state(db_path)["support_requests"]

    response = edit(authorised_client, suggestion["id"], {
        "category": "practical_assistance",
        "priority": "high",
        "support_option": "  Staff to arrange a fan delivery.  ",
    })

    assert response.status_code == 200
    body = response.get_json()
    assert body["staff_values"] == {
        "category": "practical_assistance",
        "priority": "high",
        "support_option": "Staff to arrange a fan delivery.",
    }
    # The AI's original values are kept; the suggestion is still waiting for a decision.
    assert {field: body[field] for field in ("category", "priority", "support_option")} == {
        "category": "cooling_space", "priority": "medium",
        "support_option": "Staff to choose a cooling centre.",
    }
    assert body["status"] == "pending"
    assert body["edited_by"] == STAFF
    assert body["edited_at"].endswith("Z")
    assert body["reviewed_by"] is None
    # Editing never changes the request.
    assert database_state(db_path)["support_requests"] == before
    assert authorised_client.get(path(suggestion["id"])).get_json() == body


def test_an_edit_changes_only_the_fields_sent(authorised_client, suggestion):
    edit(authorised_client, suggestion["id"], {"category": "practical_assistance"})

    body = edit(authorised_client, suggestion["id"], {"priority": "urgent"}).get_json()

    assert body["staff_values"] == {
        "category": "practical_assistance", "priority": "urgent", "support_option": None,
    }


def test_null_clears_a_staff_value_and_clearing_all_resets_staff_values(
    authorised_client, suggestion
):
    edit(authorised_client, suggestion["id"], {"category": "practical_assistance", "priority": "high"})

    one_cleared = edit(authorised_client, suggestion["id"], {"category": None}).get_json()
    all_cleared = edit(authorised_client, suggestion["id"], {"priority": None}).get_json()

    assert one_cleared["staff_values"] == {
        "category": None, "priority": "high", "support_option": None,
    }
    assert all_cleared["staff_values"] is None


def test_an_edit_is_audited_without_free_text(authorised_client, suggestion, db_path):
    edit(authorised_client, suggestion["id"], {
        "priority": "high", "support_option": "Staff to phone the resident's neighbour.",
    })

    assert audit_events(db_path, "ai_suggestion") == [{
        "action": "suggestion.edited",
        "entity_id": suggestion["id"],
        "staff_user_id": STAFF,
        "before": {"status": "pending", "category": "cooling_space", "priority": "medium"},
        "after": {"status": "pending", "category": "cooling_space", "priority": "high"},
    }]


def test_a_support_option_edit_alone_is_not_audited(authorised_client, suggestion, db_path):
    body = edit(authorised_client, suggestion["id"], {"support_option": "Staff to phone first."}).get_json()

    assert body["edited_by"] == STAFF  # the edit is still recorded on the suggestion
    assert audit_events(db_path, "ai_suggestion") == []


@pytest.mark.parametrize("body", [
    {},
    [],
    "text",
    {"category": "medical"},
    {"category": 1},
    {"priority": "critical"},
    {"support_option": ""},
    {"support_option": "   "},
    {"support_option": "x" * 201},
    {"support_option": 5},
    {"status": "approved"},
    {"summary": "Staff rewrite of the AI summary."},
    {"priority": "high", "reviewed_by": "someone-else"},
])
def test_invalid_edits_are_rejected_and_change_nothing(authorised_client, suggestion, db_path, body):
    before = stored_suggestion(db_path, suggestion["id"])

    response = edit(authorised_client, suggestion["id"], body)

    assert response.status_code == 400
    assert code(response) == "invalid_request"
    assert stored_suggestion(db_path, suggestion["id"]) == before


def test_a_support_option_of_200_characters_is_accepted(authorised_client, suggestion):
    response = edit(authorised_client, suggestion["id"], {"support_option": "x" * 200})

    assert response.status_code == 200


# --- Approving a suggestion --------------------------------------------------


def test_approval_applies_the_values_and_records_the_decision(
    authorised_client, suggestion, request_id, db_path
):
    before_request = read_request(authorised_client, request_id)

    response = approve(authorised_client, suggestion["id"])

    assert response.status_code == 200
    body = response.get_json()
    assert body["status"] == "approved"
    assert body["reviewed_by"] == STAFF
    assert body["reviewed_at"].endswith("Z")
    assert body["rejection_reason"] is None
    after_request = read_request(authorised_client, request_id)
    assert after_request["category"] == "cooling_space"
    assert after_request["priority"] == "medium"
    assert after_request["status"] == before_request["status"]  # status is never changed
    assert after_request["description"] == before_request["description"]
    assert after_request["updated_at"] > before_request["updated_at"]


def test_approval_never_creates_a_booking(authorised_client, suggestion, db_path):
    approve(authorised_client, suggestion["id"])

    assert database_state(db_path)["bookings"] == []


def test_approval_is_audited_for_the_request_and_the_suggestion(
    authorised_client, suggestion, request_id, db_path
):
    approve(authorised_client, suggestion["id"])

    assert audit_events(db_path, "ai_suggestion") == [{
        "action": "suggestion.approved",
        "entity_id": suggestion["id"],
        "staff_user_id": STAFF,
        "before": {"status": "pending"},
        "after": {"status": "approved"},
    }]
    request_events = [
        event for event in audit_events(db_path, "support_request")
        if event["action"] == "request.updated"
    ]
    assert request_events == [{
        "action": "request.updated",
        "entity_id": request_id,
        "staff_user_id": STAFF,
        "before": {"category": "welfare_visit", "priority": "low"},
        "after": {"category": "cooling_space", "priority": "medium"},
    }]


def test_staff_values_are_used_field_by_field(authorised_client, suggestion, request_id):
    edit(authorised_client, suggestion["id"], {"priority": "urgent"})

    assert approve(authorised_client, suggestion["id"]).status_code == 200

    after = read_request(authorised_client, request_id)
    assert (after["category"], after["priority"]) == ("cooling_space", "urgent")


def test_approval_with_values_equal_to_the_request_changes_nothing_on_it(
    authorised_client, adapter, make_request, db_path
):
    same_id = make_request(description=DESCRIPTION, priority="medium")["id"]
    created = authorised_client.post("/api/ai/suggestions", json={"request_id": same_id}).get_json()
    before = read_request(authorised_client, same_id)

    response = approve(authorised_client, created["id"])

    assert response.status_code == 200
    assert read_request(authorised_client, same_id) == before
    assert [event["action"] for event in audit_events(db_path, "support_request")] == []


@pytest.mark.usefixtures("adapter")
def test_a_suggestion_without_category_or_priority_cannot_be_approved(
    app, authorised_client, request_id, db_path
):
    app.config["AI_ADAPTER"] = StaticAdapter(dict(VALID_OUTPUT, category=None, priority=None))
    created = authorised_client.post("/api/ai/suggestions", json={"request_id": request_id}).get_json()
    before = database_state(db_path)

    response = approve(authorised_client, created["id"])

    assert response.status_code == 409
    assert code(response) == "suggestion_not_ready"
    assert database_state(db_path) == before
    assert stored_suggestion(db_path, created["id"])["status"] == "pending"
    # Staff can complete the missing values and then approve.
    edit(authorised_client, created["id"], {"category": "welfare_visit", "priority": "high"})
    assert approve(authorised_client, created["id"]).status_code == 200


def test_a_request_changed_after_the_suggestion_cannot_be_approved(
    authorised_client, suggestion, request_id, db_path
):
    # Evaluation risk: the AI assessed an older version of the request.
    assert authorised_client.patch(
        f"/api/requests/{request_id}", json={"description": "I now need a home visit instead."}
    ).status_code == 200
    before = read_request(authorised_client, request_id)

    response = approve(authorised_client, suggestion["id"])

    assert response.status_code == 409
    assert code(response) == "request_changed"
    assert read_request(authorised_client, request_id) == before
    assert stored_suggestion(db_path, suggestion["id"])["status"] == "pending"


@pytest.mark.parametrize("status", ["resolved", "cancelled"])
def test_a_closed_request_reports_not_open_before_changed(
    authorised_client, suggestion, request_id, status
):
    # Closing the request also changes its version; the more useful error comes first.
    assert authorised_client.patch(
        f"/api/requests/{request_id}", json={"status": status}
    ).status_code == 200

    response = approve(authorised_client, suggestion["id"])

    assert response.status_code == 409
    assert code(response) == "request_not_open"


def test_an_in_progress_request_can_be_approved_if_unchanged(
    authorised_client, adapter, make_request
):
    in_progress = make_request(description=DESCRIPTION, category="welfare_visit")["id"]
    authorised_client.patch(f"/api/requests/{in_progress}", json={"status": "in_progress"})
    created = authorised_client.post("/api/ai/suggestions", json={"request_id": in_progress}).get_json()

    assert approve(authorised_client, created["id"]).status_code == 200


def test_approval_respects_an_active_booking(app, authorised_client, adapter, make_request, db_path):
    with app.app_context():
        seed_cooling_centres(get_session())
    booked = make_request(description=DESCRIPTION)["id"]  # cooling_space
    centre = next(c for c in authorised_client.get("/api/centres").get_json() if c["is_open"])
    assert authorised_client.post(
        "/api/bookings", json={"request_id": booked, "centre_id": centre["id"]}
    ).status_code == 201
    app.config["AI_ADAPTER"] = StaticAdapter(dict(VALID_OUTPUT, category="welfare_visit"))
    created = authorised_client.post("/api/ai/suggestions", json={"request_id": booked}).get_json()
    before = database_state(db_path)

    response = approve(authorised_client, created["id"])

    assert response.status_code == 409
    assert code(response) == "active_booking_conflict"
    assert database_state(db_path) == before
    assert stored_suggestion(db_path, created["id"])["status"] == "pending"


@pytest.mark.parametrize("body", [{"centre_id": 2}, {"booking": True}, [], "approve"])
def test_approval_accepts_no_fields(authorised_client, suggestion, db_path, body):
    before = database_state(db_path)

    response = approve(authorised_client, suggestion["id"], body)

    assert response.status_code == 400
    assert code(response) == "invalid_request"
    assert database_state(db_path) == before


@pytest.mark.parametrize("action, body", [
    ("", {"priority": "high"}),
    ("approve", {}),
    ("reject", {"reason": "Not useful."}),
])
def test_the_version_staff_saw_is_required(authorised_client, suggestion, db_path, action, body):
    method = "PATCH" if action == "" else "POST"
    before = stored_suggestion(db_path, suggestion["id"])

    missing = authorised_client.open(path(suggestion["id"], action), method=method, json=body)
    wrong_type = authorised_client.open(
        path(suggestion["id"], action), method=method, json={**body, "expected_edited_at": 5}
    )
    no_body = authorised_client.open(path(suggestion["id"], action), method=method)

    for response in (missing, wrong_type, no_body):
        assert response.status_code == 400
        assert code(response) == "invalid_request"
    assert "expected_edited_at" in missing.get_json()["error"]["fields"]
    assert stored_suggestion(db_path, suggestion["id"]) == before


@pytest.mark.parametrize("action, body", [
    ("", {"priority": "urgent"}),
    ("approve", {}),
    ("reject", {"reason": "Not useful."}),
])
def test_a_decision_on_an_outdated_view_is_refused(
    app, authorised_client, suggestion, request_id, db_path, action, body
):
    # Staff A opened the suggestion before staff B corrected it.
    seen_by_a = suggestion["edited_at"]
    other = staff_headers(app, "other-staff", ["requests:read", "requests:write"])
    assert app.test_client().patch(
        path(suggestion["id"]), json={"priority": "low", "expected_edited_at": seen_by_a},
        headers=other,
    ).status_code == 200
    before = database_state(db_path)
    stored_before = stored_suggestion(db_path, suggestion["id"])
    method = "PATCH" if action == "" else "POST"

    response = authorised_client.open(
        path(suggestion["id"], action), method=method,
        json={**body, "expected_edited_at": seen_by_a},
    )

    assert response.status_code == 409
    assert code(response) == "suggestion_changed"
    assert database_state(db_path) == before
    assert stored_suggestion(db_path, suggestion["id"]) == stored_before


def test_every_edit_gives_a_new_version(authorised_client, suggestion, monkeypatch):
    # A frozen clock: both edits happen "in the same millisecond".
    frozen = "2026-11-26T12:00:00.000Z"
    monkeypatch.setattr(ai_routes, "utc_now", lambda: frozen)
    monkeypatch.setattr(request_routes, "utc_now", lambda: frozen)

    first = edit(authorised_client, suggestion["id"], {"priority": "high"}).get_json()
    second = edit(authorised_client, suggestion["id"], {"priority": "high"}).get_json()

    assert suggestion["edited_at"] is None
    assert first["edited_at"] is not None
    assert second["edited_at"] > first["edited_at"]  # even within the same millisecond


def test_two_simultaneous_edits_keep_only_one(app, suggestion, db_path):
    def change(priority):
        headers = staff_headers(app, f"staff-{priority}", ["requests:read", "requests:write"])
        return app.test_client().patch(
            path(suggestion["id"]),
            json={"priority": priority, "expected_edited_at": None},
            headers=headers,
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        responses = list(executor.map(change, ["high", "urgent"]))

    assert sorted(response.status_code for response in responses) == [200, 409]
    winner = next(response for response in responses if response.status_code == 200)
    assert stored_suggestion(db_path, suggestion["id"])["staff_priority"] == (
        winner.get_json()["staff_values"]["priority"]
    )


def test_a_stale_suggestion_can_be_rejected_and_asked_for_again(
    authorised_client, suggestion, request_id
):
    # The request changed after the AI assessed it, so approval is refused...
    authorised_client.patch(f"/api/requests/{request_id}", json={"description": "New details."})
    assert code(approve(authorised_client, suggestion["id"])) == "request_changed"

    # ...staff reject the outdated suggestion and ask for one on the current request.
    assert reject(authorised_client, suggestion["id"], {"reason": "Outdated."}).status_code == 200
    again = authorised_client.post("/api/ai/suggestions", json={"request_id": request_id})
    assert again.status_code == 201


def test_a_stale_suggestion_can_still_be_edited(authorised_client, suggestion, request_id, db_path):
    # Only approval checks the request; an edit never changes it.
    authorised_client.patch(f"/api/requests/{request_id}", json={"description": "New details."})
    before = read_request(authorised_client, request_id)

    response = edit(authorised_client, suggestion["id"], {"priority": "high"})

    assert response.status_code == 200
    assert response.get_json()["staff_values"]["priority"] == "high"
    assert read_request(authorised_client, request_id) == before
    assert stored_suggestion(db_path, suggestion["id"])["status"] == "pending"


@pytest.mark.parametrize("status", ["resolved", "cancelled"])
def test_a_suggestion_for_a_closed_request_can_be_edited_and_rejected(
    authorised_client, suggestion, request_id, db_path, status
):
    # Staff can still correct or close an outdated suggestion after the request
    # is closed; neither action changes the request.
    authorised_client.patch(f"/api/requests/{request_id}", json={"status": status})
    before = read_request(authorised_client, request_id)

    edited = edit(authorised_client, suggestion["id"], {"category": "practical_assistance"})
    rejected = reject(authorised_client, suggestion["id"], {"reason": "Request closed."})

    assert edited.status_code == 200
    assert rejected.status_code == 200
    assert rejected.get_json()["status"] == "rejected"
    assert read_request(authorised_client, request_id) == before
    assert stored_suggestion(db_path, suggestion["id"])["status"] == "rejected"


# --- Booking after approval (US08b items 6, 7 and 9; evaluation case E03) ----


@pytest.fixture
def centres(app, authorised_client):
    with app.app_context():
        seed_cooling_centres(get_session())
    return {c["name"]: c for c in authorised_client.get("/api/centres").get_json()}


def test_staff_book_separately_after_approval(authorised_client, suggestion, request_id, centres):
    assert approve(authorised_client, suggestion["id"]).status_code == 200

    booking = authorised_client.post("/api/bookings", json={
        "request_id": request_id, "centre_id": centres["Cooling Centre A"]["id"],
    })

    assert booking.status_code == 201


def test_a_failed_booking_leaves_the_approval_in_place(
    authorised_client, suggestion, request_id, centres, db_path
):
    assert approve(authorised_client, suggestion["id"]).status_code == 200
    approved_request = read_request(authorised_client, request_id)

    # Centre C is closed in the fictional seed data.
    booking = authorised_client.post("/api/bookings", json={
        "request_id": request_id, "centre_id": centres["Cooling Centre C"]["id"],
    })

    assert booking.status_code == 409
    assert code(booking) == "centre_closed"  # the booking API's own clear error
    assert database_state(db_path)["bookings"] == []
    assert stored_suggestion(db_path, suggestion["id"])["status"] == "approved"
    assert read_request(authorised_client, request_id) == approved_request
    # Staff can choose another centre.
    assert authorised_client.post("/api/bookings", json={
        "request_id": request_id, "centre_id": centres["Cooling Centre B"]["id"],
    }).status_code == 201


# --- Rejecting a suggestion --------------------------------------------------


def test_rejection_records_the_reason_and_never_changes_the_request(
    authorised_client, suggestion, db_path
):
    before = database_state(db_path)["support_requests"]

    response = reject(authorised_client, suggestion["id"], {"reason": "  Resident already has help.  "})

    assert response.status_code == 200
    body = response.get_json()
    assert body["status"] == "rejected"
    assert body["rejection_reason"] == "Resident already has help."
    assert body["reviewed_by"] == STAFF
    assert body["reviewed_at"].endswith("Z")
    assert database_state(db_path)["support_requests"] == before
    assert audit_events(db_path, "ai_suggestion") == [{
        "action": "suggestion.rejected",
        "entity_id": suggestion["id"],
        "staff_user_id": STAFF,
        "before": {"status": "pending"},
        "after": {"status": "rejected"},
    }]


def test_a_new_suggestion_can_be_made_after_a_rejection(authorised_client, suggestion, request_id):
    reject(authorised_client, suggestion["id"], {"reason": "Not useful."})

    again = authorised_client.post("/api/ai/suggestions", json={"request_id": request_id})

    assert again.status_code == 201


@pytest.mark.parametrize("body", [
    {}, [], {"reason": ""}, {"reason": "   "}, {"reason": "x" * 501}, {"reason": 5},
    {"reason": "Not useful.", "status": "approved"},
])
def test_invalid_rejections_change_nothing(authorised_client, suggestion, db_path, body):
    before = stored_suggestion(db_path, suggestion["id"])

    response = reject(authorised_client, suggestion["id"], body)

    assert response.status_code == 400
    assert code(response) == "invalid_request"
    assert stored_suggestion(db_path, suggestion["id"]) == before


def test_a_reason_of_500_characters_is_accepted(authorised_client, suggestion):
    assert reject(authorised_client, suggestion["id"], {"reason": "x" * 500}).status_code == 200


# --- Rules shared by all three decisions -------------------------------------


DECISIONS = [
    ("patch", "", {"priority": "high"}),
    ("post", "approve", {}),
    ("post", "reject", {"reason": "Not useful."}),
]


def call(client, suggestion_id, decision):
    method, action, body = decision
    return client.open(
        path(suggestion_id, action), method=method.upper(), json=seen(client, suggestion_id, body)
    )


@pytest.mark.parametrize("decision", DECISIONS)
@pytest.mark.parametrize("final", ["approved", "rejected"])
def test_a_decided_suggestion_is_final(authorised_client, suggestion, db_path, decision, final):
    set_status(db_path, suggestion["id"], final)
    before = database_state(db_path)

    response = call(authorised_client, suggestion["id"], decision)

    assert response.status_code == 409
    assert code(response) == "suggestion_not_pending"
    assert database_state(db_path) == before


@pytest.mark.parametrize("decision", DECISIONS)
@pytest.mark.parametrize("suggestion_id", ["999", "0", "abc", "-1", "9" * 30])
def test_unknown_suggestions_return_404(authorised_client, decision, suggestion_id):
    response = call(authorised_client, suggestion_id, decision)

    assert response.status_code == 404
    assert code(response) == "suggestion_not_found"


@pytest.mark.parametrize("decision", DECISIONS)
def test_suggestions_of_a_deleted_request_cannot_be_decided(
    authorised_client, suggestion, request_id, db_path, decision
):
    assert authorised_client.delete(f"/api/requests/{request_id}").status_code == 204

    response = call(authorised_client, suggestion["id"], decision)

    assert response.status_code == 404
    assert code(response) == "request_not_found"
    assert stored_suggestion(db_path, suggestion["id"])["status"] == "pending"


@pytest.mark.parametrize("decision", DECISIONS)
def test_decisions_require_requests_write(app, suggestion, db_path, decision):
    method, action, body = decision
    before = database_state(db_path)
    read_only = staff_headers(app, "read-only-staff", ["requests:read", "bookings:write"])

    anonymous = app.test_client().open(path(suggestion["id"], action), method=method.upper(), json=body)
    forbidden = app.test_client().open(
        path(suggestion["id"], action), method=method.upper(), json=body, headers=read_only
    )

    assert anonymous.status_code == 401
    assert forbidden.status_code == 403
    assert database_state(db_path) == before


def test_two_simultaneous_decisions_record_only_one(app, suggestion, db_path):
    # Two staff members decide at the same time: the write lock lets only one win.
    def decide(action):
        client = app.test_client()
        headers = staff_headers(app, f"staff-{action}", ["requests:read", "requests:write"])
        body = {} if action == "approve" else {"reason": "Not useful."}
        body["expected_edited_at"] = None  # both saw the unedited suggestion
        return client.post(path(suggestion["id"], action), json=body, headers=headers)

    with ThreadPoolExecutor(max_workers=2) as executor:
        responses = list(executor.map(decide, ["approve", "reject"]))

    assert sorted(response.status_code for response in responses) == [200, 409]
    loser = next(response for response in responses if response.status_code == 409)
    assert code(loser) == "suggestion_not_pending"
    assert len(audit_events(db_path, "ai_suggestion")) == 1


def test_the_staff_identity_comes_from_the_token(app, suggestion):
    other = staff_headers(app, "other-staff", ["requests:read", "requests:write"])

    body = app.test_client().post(
        path(suggestion["id"], "approve"), json={"expected_edited_at": None}, headers=other
    ).get_json()

    assert body["reviewed_by"] == "other-staff"
