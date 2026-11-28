# This file tests the API behaviour of emergency-language flags (US10c).
# A flag is raised from fixed word patterns when a request is created, its
# description changes or it is reopened. Staff close it as escalated (simulated)
# or dismissed, with a note. While a flag is open, the request cannot be resolved,
# cancelled or deleted, and its AI suggestion cannot be approved.
# All residents and descriptions here are fictional.

import json
import sqlite3
from contextlib import closing

import pytest

from auth_helpers import staff_headers
from db_helpers import database_state

STAFF = "test-staff-1"  # the verified identity of the authorised client
URGENT = "My neighbour collapsed and is confused."  # unresponsive + confusion
ORDINARY = "My flat is very hot and I would like somewhere cooler to sit."
NOTE = "Phoned the resident and passed the details to the duty manager."

AI_OUTPUT = {
    "summary": "Resident asks for help during a heatwave.",
    "category": "cooling_space",
    "priority": "medium",
    "reason": "Heat at home.",
    "support_option": "Staff to choose a cooling centre.",
    "missing_information": ["exact address or current location"],
    "source": "test_fixture",
}


class StaticAdapter:
    def suggest(self, ai_input):
        return AI_OUTPUT


def code(response):
    return response.get_json()["error"]["code"]


def read_request(client, request_id):
    response = client.get(f"/api/requests/{request_id}")
    assert response.status_code == 200, response.get_json()
    return response.get_json()


def update(client, request_id, **changes):
    return client.patch(f"/api/requests/{request_id}", json=changes)


def history(client, request_id):
    response = client.get(f"/api/requests/{request_id}/emergency-flags")
    assert response.status_code == 200, response.get_json()
    return response.get_json()


def close_flag(client, request_id, outcome="escalated", note=NOTE, **overrides):
    current = read_request(client, request_id)
    body = {
        "outcome": outcome,
        "note": note,
        "expected_request_updated_at": current["updated_at"],
        **overrides,
    }
    return client.post(
        f"/api/emergency-flags/{current['emergency']['id']}/close", json=body
    )


def stored_flags(db_path):
    with closing(sqlite3.connect(db_path)) as connection:
        connection.row_factory = sqlite3.Row
        return [
            dict(row)
            for row in connection.execute("SELECT * FROM emergency_flags ORDER BY id")
        ]


def audit_rows(db_path):
    with closing(sqlite3.connect(db_path)) as connection:
        connection.row_factory = sqlite3.Row
        return [
            dict(row)
            for row in connection.execute("SELECT * FROM audit_logs ORDER BY id")
        ]


def everything(db_path):
    return database_state(db_path), stored_flags(db_path)


@pytest.fixture
def urgent(authorised_client, make_request):
    return make_request(description=URGENT)


@pytest.fixture
def ordinary(authorised_client, make_request):
    return make_request(description=ORDINARY)


# --- Raising a flag ------------------------------------------------------------


def test_a_new_request_with_emergency_words_gets_an_open_flag(urgent, db_path):
    assert urgent["description_revision"] == 1
    flag = urgent["emergency"]
    assert flag["status"] == "open"
    assert flag["groups"] == ["unresponsive", "confusion"]
    assert flag["raised_for_revision"] == 1
    assert flag["raised_at"]
    assert flag["closed_by"] is None
    assert flag["closed_at"] is None
    assert flag["closed_for_revision"] is None
    assert "note" not in flag
    # Only the group names are stored, never the resident's words.
    [stored] = stored_flags(db_path)
    assert json.loads(stored["groups"]) == ["unresponsive", "confusion"]
    assert "collapsed" not in json.dumps(stored)


@pytest.mark.parametrize("description", [ORDINARY, None])
def test_a_new_request_without_emergency_words_has_no_flag(
    authorised_client, make_request, db_path, description
):
    created = make_request(
        **({} if description is None else {"description": description})
    )
    assert created["emergency"] is None
    assert created["description_revision"] == 1
    assert stored_flags(db_path) == []


def test_changing_the_description_raises_its_revision_and_can_raise_a_flag(
    authorised_client, ordinary
):
    response = update(authorised_client, ordinary["id"], description=URGENT)
    assert response.status_code == 200
    body = response.get_json()
    assert body["description_revision"] == 2
    assert body["emergency"]["status"] == "open"
    assert body["emergency"]["raised_for_revision"] == 2


def test_an_ordinary_description_change_raises_the_revision_only(
    authorised_client, ordinary
):
    body = update(
        authorised_client, ordinary["id"], description="Still hot today."
    ).get_json()
    assert body["description_revision"] == 2
    assert body["emergency"] is None


def test_sending_the_same_description_does_not_change_the_revision(
    authorised_client, ordinary
):
    body = update(authorised_client, ordinary["id"], description=ORDINARY).get_json()
    assert body["description_revision"] == 1


def test_an_open_flag_is_not_duplicated_when_the_description_changes(
    authorised_client, urgent, db_path
):
    body = update(
        authorised_client,
        urgent["id"],
        description="Now not breathing well, ambulance?",
    ).get_json()
    assert body["description_revision"] == 2
    assert body["emergency"]["id"] == urgent["emergency"]["id"]
    assert body["emergency"]["raised_for_revision"] == 1
    assert len(stored_flags(db_path)) == 1


def test_a_new_flag_is_raised_for_a_changed_description_after_closing(
    authorised_client, urgent
):
    assert close_flag(authorised_client, urgent["id"]).status_code == 200
    body = update(
        authorised_client, urgent["id"], description="Having a fit now."
    ).get_json()
    assert body["emergency"]["status"] == "open"
    assert body["emergency"]["groups"] == ["seizure"]
    assert body["emergency"]["raised_for_revision"] == 2
    assert history(authorised_client, urgent["id"])["count"] == 2


def test_changing_other_fields_does_not_run_the_check(
    authorised_client, urgent, db_path
):
    assert (
        close_flag(authorised_client, urgent["id"], outcome="dismissed").status_code
        == 200
    )
    body = update(
        authorised_client, urgent["id"], priority="high", status="in_progress"
    ).get_json()
    assert body["emergency"]["status"] == "dismissed"
    assert len(stored_flags(db_path)) == 1


@pytest.mark.parametrize("closed_status", ["resolved", "cancelled"])
@pytest.mark.parametrize("reopened_status", ["open", "in_progress"])
def test_reopening_a_closed_request_runs_the_check_again(
    authorised_client, urgent, closed_status, reopened_status
):
    assert (
        close_flag(authorised_client, urgent["id"], outcome="dismissed").status_code
        == 200
    )
    assert (
        update(authorised_client, urgent["id"], status=closed_status).status_code == 200
    )
    body = update(authorised_client, urgent["id"], status=reopened_status).get_json()
    assert body["emergency"]["status"] == "open"
    assert body["emergency"]["raised_for_revision"] == 1
    assert history(authorised_client, urgent["id"])["count"] == 2


def test_reopening_an_ordinary_request_raises_no_flag(authorised_client, ordinary):
    assert (
        update(authorised_client, ordinary["id"], status="resolved").status_code == 200
    )
    body = update(authorised_client, ordinary["id"], status="open").get_json()
    assert body["emergency"] is None


def test_moving_between_open_and_in_progress_does_not_run_the_check(
    authorised_client, urgent, db_path
):
    assert (
        close_flag(authorised_client, urgent["id"], outcome="dismissed").status_code
        == 200
    )
    update(authorised_client, urgent["id"], status="in_progress")
    update(authorised_client, urgent["id"], status="open")
    assert len(stored_flags(db_path)) == 1


# --- Request responses -----------------------------------------------------------


def test_a_single_request_shows_its_latest_flag_without_the_note(
    authorised_client, urgent
):
    close_flag(authorised_client, urgent["id"])
    shown = read_request(authorised_client, urgent["id"])
    assert shown["description_revision"] == 1
    assert shown["emergency"]["status"] == "escalated"
    assert shown["emergency"]["closed_by"] == STAFF
    assert shown["emergency"]["closed_for_revision"] == 1
    assert "note" not in shown["emergency"]
    assert NOTE not in json.dumps(shown)


def test_the_list_shows_requests_with_an_open_flag_first(
    authorised_client, make_request
):
    first = make_request(description=ORDINARY)
    second = make_request(description=URGENT)
    third = make_request(description=ORDINARY)
    fourth = make_request(description="Call an ambulance please.")
    listed = authorised_client.get("/api/requests").get_json()
    assert [row["id"] for row in listed["results"]] == [
        second["id"],
        fourth["id"],
        first["id"],
        third["id"],
    ]
    assert all("note" not in (row["emergency"] or {}) for row in listed["results"])


def test_a_closed_flag_does_not_move_a_request_to_the_top(
    authorised_client, make_request
):
    first = make_request(description=ORDINARY)
    second = make_request(description=URGENT)
    close_flag(authorised_client, second["id"], outcome="dismissed")
    listed = authorised_client.get("/api/requests").get_json()
    assert [row["id"] for row in listed["results"]] == [first["id"], second["id"]]
    assert listed["results"][1]["emergency"]["status"] == "dismissed"


def test_the_list_can_show_only_requests_with_an_open_flag(
    authorised_client, make_request
):
    make_request(description=ORDINARY)
    urgent = make_request(description=URGENT)
    closed = make_request(description="Chest pain since this morning.")
    close_flag(authorised_client, closed["id"], outcome="dismissed")
    listed = authorised_client.get("/api/requests?emergency=open").get_json()
    assert listed["count"] == 1
    assert [row["id"] for row in listed["results"]] == [urgent["id"]]


def test_the_emergency_filter_combines_with_other_filters(
    authorised_client, make_request
):
    make_request(description=URGENT, priority="low")
    wanted = make_request(description=URGENT, priority="urgent")
    listed = authorised_client.get(
        "/api/requests?emergency=open&priority=urgent"
    ).get_json()
    assert [row["id"] for row in listed["results"]] == [wanted["id"]]


@pytest.mark.parametrize(
    "query",
    [
        "emergency=closed",
        "emergency=",
        "emergency=OPEN",
        "emergency=open&emergency=open",
    ],
)
def test_an_invalid_emergency_filter_is_rejected(authorised_client, query):
    response = authorised_client.get(f"/api/requests?{query}")
    assert response.status_code == 400
    assert code(response) == "invalid_request"
    assert "emergency" in response.get_json()["error"]["fields"]


# --- Flag history ------------------------------------------------------------------


def test_the_history_lists_every_flag_newest_first_with_notes(
    authorised_client, urgent
):
    close_flag(
        authorised_client, urgent["id"], outcome="dismissed", note="  False alarm.  "
    )
    update(authorised_client, urgent["id"], description="Unconscious on the floor.")
    listed = history(authorised_client, urgent["id"])
    assert listed["count"] == 2
    newest, oldest = listed["results"]
    assert newest["status"] == "open"
    assert newest["note"] is None
    assert newest["raised_for_revision"] == 2
    assert oldest["status"] == "dismissed"
    assert oldest["note"] == "False alarm."
    assert oldest["closed_for_revision"] == 1


def test_a_request_without_flags_has_an_empty_history(authorised_client, ordinary):
    assert history(authorised_client, ordinary["id"]) == {"count": 0, "results": []}


def test_the_history_of_a_deleted_or_unknown_request_is_not_found(
    authorised_client, ordinary
):
    assert (
        authorised_client.delete(f"/api/requests/{ordinary['id']}").status_code == 204
    )
    for request_id in (ordinary["id"], 9999):
        response = authorised_client.get(f"/api/requests/{request_id}/emergency-flags")
        assert response.status_code == 404
        assert code(response) == "request_not_found"


def test_the_history_rejects_an_invalid_request_id(authorised_client):
    response = authorised_client.get("/api/requests/abc/emergency-flags")
    assert response.status_code == 400
    assert code(response) == "invalid_request"


def test_the_history_needs_read_permission(app, client, urgent):
    client.environ_base.pop("HTTP_AUTHORIZATION", None)
    assert (
        client.get(f"/api/requests/{urgent['id']}/emergency-flags").status_code == 401
    )
    headers = staff_headers(app, "writer", ["requests:write"])
    response = client.get(
        f"/api/requests/{urgent['id']}/emergency-flags", headers=headers
    )
    assert response.status_code == 403


# --- Closing a flag ------------------------------------------------------------------


@pytest.mark.parametrize("outcome", ["escalated", "dismissed"])
def test_staff_can_close_a_flag_with_a_note(
    authorised_client, urgent, db_path, outcome
):
    before = read_request(authorised_client, urgent["id"])
    response = close_flag(
        authorised_client, urgent["id"], outcome=outcome, note=f"  {NOTE}\n"
    )
    assert response.status_code == 200
    closed = response.get_json()
    assert closed["id"] == urgent["emergency"]["id"]
    assert closed["status"] == outcome
    assert closed["closed_by"] == STAFF
    assert closed["closed_at"]
    assert closed["closed_for_revision"] == 1
    assert closed["note"] == NOTE
    assert closed["groups"] == ["unresponsive", "confusion"]
    # Closing does not change the request, so a pending AI suggestion stays valid.
    after = read_request(authorised_client, urgent["id"])
    assert after["updated_at"] == before["updated_at"]
    assert after["emergency"]["status"] == outcome


def test_closing_is_audited_without_the_note(authorised_client, urgent, db_path):
    close_flag(authorised_client, urgent["id"])
    events = [
        row for row in audit_rows(db_path) if row["entity_type"] == "emergency_flag"
    ]
    assert len(events) == 1
    event = events[0]
    assert event["action"] == "emergency_flag.closed"
    assert event["entity_id"] == urgent["emergency"]["id"]
    assert event["staff_user_id"] == STAFF
    assert json.loads(event["before_json"]) == {"status": "open"}
    assert json.loads(event["after_json"]) == {
        "request_id": urgent["id"],
        "status": "escalated",
    }
    assert all(NOTE not in json.dumps(row) for row in audit_rows(db_path))


def test_the_decision_records_the_current_description_revision(
    authorised_client, urgent
):
    update(authorised_client, urgent["id"], description="She is fine now, just hot.")
    closed = close_flag(authorised_client, urgent["id"], outcome="dismissed").get_json()
    assert closed["raised_for_revision"] == 1
    assert closed["closed_for_revision"] == 2


def test_a_note_of_500_characters_is_accepted(authorised_client, urgent):
    assert (
        close_flag(authorised_client, urgent["id"], note="x" * 500).status_code == 200
    )


@pytest.mark.parametrize(
    "body, field",
    [
        ({"outcome": None}, "outcome"),
        ({"outcome": "resolved"}, "outcome"),
        ({"outcome": "open"}, "outcome"),
        ({"note": None}, "note"),
        ({"note": "   "}, "note"),
        ({"note": 5}, "note"),
        ({"note": "x" * 501}, "note"),
        ({"note": "bad\x00note"}, "note"),
        # A lone surrogate cannot be stored as UTF-8; it must be a 400, not a 500.
        ({"note": "bad \ud800 note"}, "note"),
        ({"expected_request_updated_at": None}, "expected_request_updated_at"),
        ({"expected_request_updated_at": ""}, "expected_request_updated_at"),
        ({"expected_request_updated_at": 3}, "expected_request_updated_at"),
        ({"closed_for_revision": 1}, "closed_for_revision"),
        ({"closed_by": "someone-else"}, "closed_by"),
    ],
)
def test_invalid_close_bodies_are_rejected_and_change_nothing(
    authorised_client, urgent, db_path, body, field
):
    state = everything(db_path)
    response = close_flag(authorised_client, urgent["id"], **body)
    assert response.status_code == 400
    assert code(response) == "invalid_request"
    assert field in response.get_json()["error"]["fields"]
    assert everything(db_path) == state


@pytest.mark.parametrize("missing", ["outcome", "note", "expected_request_updated_at"])
def test_every_close_field_is_required(authorised_client, urgent, missing):
    body = {
        "outcome": "escalated",
        "note": NOTE,
        "expected_request_updated_at": urgent["updated_at"],
    }
    del body[missing]
    response = authorised_client.post(
        f"/api/emergency-flags/{urgent['emergency']['id']}/close", json=body
    )
    assert response.status_code == 400
    assert missing in response.get_json()["error"]["fields"]


@pytest.mark.parametrize("body", [None, [], "text"])
def test_a_close_body_must_be_a_json_object(authorised_client, urgent, body):
    response = authorised_client.post(
        f"/api/emergency-flags/{urgent['emergency']['id']}/close", json=body
    )
    assert response.status_code == 400
    assert code(response) == "invalid_request"


def test_an_unknown_flag_is_not_found(authorised_client, urgent):
    response = authorised_client.post(
        "/api/emergency-flags/9999/close",
        json={
            "outcome": "escalated",
            "note": NOTE,
            "expected_request_updated_at": urgent["updated_at"],
        },
    )
    assert response.status_code == 404
    assert code(response) == "flag_not_found"


def test_an_invalid_flag_id_is_rejected(authorised_client):
    response = authorised_client.post("/api/emergency-flags/abc/close", json={})
    assert response.status_code == 400
    assert code(response) == "invalid_request"


def test_a_flag_on_a_deleted_request_cannot_be_closed(
    authorised_client, urgent, db_path
):
    # The API blocks deletion while a flag is open, so the row is changed directly.
    with closing(sqlite3.connect(db_path)) as connection:
        connection.execute(
            "UPDATE support_requests SET deleted_at = '2026-11-27T11:00:00.000Z' WHERE id = ?",
            (urgent["id"],),
        )
        connection.commit()
    response = authorised_client.post(
        f"/api/emergency-flags/{urgent['emergency']['id']}/close",
        json={
            "outcome": "escalated",
            "note": NOTE,
            "expected_request_updated_at": urgent["updated_at"],
        },
    )
    assert response.status_code == 404
    assert code(response) == "request_not_found"


def test_a_flag_cannot_be_closed_if_the_request_changed_since_staff_read_it(
    authorised_client, urgent, db_path
):
    stale = urgent["updated_at"]
    update(authorised_client, urgent["id"], priority="high")
    state = everything(db_path)
    response = close_flag(
        authorised_client, urgent["id"], expected_request_updated_at=stale
    )
    assert response.status_code == 409
    assert code(response) == "request_changed"
    assert everything(db_path) == state


def test_a_closed_flag_cannot_be_closed_again(authorised_client, urgent, db_path):
    flag_id = urgent["emergency"]["id"]
    assert close_flag(authorised_client, urgent["id"]).status_code == 200
    state = everything(db_path)
    response = authorised_client.post(
        f"/api/emergency-flags/{flag_id}/close",
        json={
            "outcome": "dismissed",
            "note": "Second try.",
            "expected_request_updated_at": urgent["updated_at"],
        },
    )
    assert response.status_code == 409
    assert code(response) == "flag_not_open"
    assert everything(db_path) == state


def test_closing_needs_write_permission(app, client, urgent, db_path):
    body = {
        "outcome": "escalated",
        "note": NOTE,
        "expected_request_updated_at": urgent["updated_at"],
    }
    url = f"/api/emergency-flags/{urgent['emergency']['id']}/close"
    client.environ_base.pop("HTTP_AUTHORIZATION", None)
    assert client.post(url, json=body).status_code == 401
    reader = staff_headers(app, "reader", ["requests:read"])
    assert client.post(url, json=body, headers=reader).status_code == 403
    assert stored_flags(db_path)[0]["status"] == "open"


# --- Private responses ---------------------------------------------------------------
# Flag history and close responses can carry staff notes, so every response from
# these endpoints, including errors and authentication failures, is not cached.


def test_flag_history_and_close_responses_are_never_cached(
    app, authorised_client, urgent
):
    anonymous = app.test_client()
    request_id = urgent["id"]
    current = read_request(authorised_client, request_id)
    history_url = f"/api/requests/{request_id}/emergency-flags"
    close_url = f"/api/emergency-flags/{current['emergency']['id']}/close"
    close_body = {
        "outcome": "escalated",
        "note": NOTE,
        "expected_request_updated_at": current["updated_at"],
    }

    # Built in order: the 409 comes from closing the same flag a second time.
    responses = [
        (200, authorised_client.get(history_url)),
        (404, authorised_client.get("/api/requests/999999/emergency-flags")),
        (401, anonymous.get(history_url)),
        (400, authorised_client.post(close_url, json={"outcome": "unknown"})),
        (401, anonymous.post(close_url, json=close_body)),
        (200, authorised_client.post(close_url, json=close_body)),
        (409, authorised_client.post(close_url, json=close_body)),
    ]
    for status, response in responses:
        assert response.status_code == status, response.get_json()
        assert response.headers.get("Cache-Control") == "no-store", (
            response.request.path
        )


# --- Operations blocked while a flag is open -----------------------------------------


@pytest.mark.parametrize("status", ["resolved", "cancelled"])
def test_a_request_with_an_open_flag_cannot_be_closed(
    authorised_client, urgent, db_path, status
):
    state = everything(db_path)
    response = update(authorised_client, urgent["id"], status=status)
    assert response.status_code == 409
    assert code(response) == "emergency_review_required"
    assert everything(db_path) == state


def test_a_request_with_an_open_flag_can_still_be_worked_on(authorised_client, urgent):
    response = update(
        authorised_client, urgent["id"], status="in_progress", priority="urgent"
    )
    assert response.status_code == 200
    assert response.get_json()["emergency"]["status"] == "open"


def test_new_emergency_words_cannot_be_saved_while_closing_the_request(
    authorised_client, ordinary, db_path
):
    state = everything(db_path)
    response = update(
        authorised_client, ordinary["id"], description=URGENT, status="resolved"
    )
    assert response.status_code == 409
    assert code(response) == "emergency_review_required"
    assert everything(db_path) == state


def test_a_request_with_an_open_flag_cannot_be_deleted(
    authorised_client, urgent, db_path
):
    state = everything(db_path)
    response = authorised_client.delete(f"/api/requests/{urgent['id']}")
    assert response.status_code == 409
    assert code(response) == "emergency_review_required"
    assert everything(db_path) == state


def test_after_closing_the_flag_the_request_can_be_resolved_and_deleted(
    authorised_client, urgent
):
    close_flag(authorised_client, urgent["id"])
    assert update(authorised_client, urgent["id"], status="resolved").status_code == 200
    assert authorised_client.delete(f"/api/requests/{urgent['id']}").status_code == 204


@pytest.fixture
def suggestion_for_urgent(app, authorised_client, urgent):
    app.config["AI_ADAPTER"] = StaticAdapter()
    response = authorised_client.post(
        "/api/ai/suggestions", json={"request_id": urgent["id"]}
    )
    assert response.status_code == 201, response.get_json()
    return response.get_json()


def approve(client, suggestion):
    return client.post(
        f"/api/ai/suggestions/{suggestion['id']}/approve",
        json={"expected_edited_at": suggestion["edited_at"]},
    )


def test_an_ai_suggestion_cannot_be_approved_while_a_flag_is_open(
    authorised_client, suggestion_for_urgent, db_path
):
    state = everything(db_path)
    response = approve(authorised_client, suggestion_for_urgent)
    assert response.status_code == 409
    assert code(response) == "emergency_review_required"
    assert everything(db_path) == state
    shown = authorised_client.get(f"/api/ai/suggestions/{suggestion_for_urgent['id']}")
    assert shown.get_json()["status"] == "pending"


def test_an_ai_suggestion_can_be_approved_after_the_flag_is_closed(
    authorised_client, urgent, suggestion_for_urgent
):
    assert close_flag(authorised_client, urgent["id"]).status_code == 200
    response = approve(authorised_client, suggestion_for_urgent)
    assert response.status_code == 200, response.get_json()
    assert response.get_json()["status"] == "approved"


# --- Concurrency -------------------------------------------------------------------
# Two staff close the same flag at the same moment. The real endpoints use separate
# SQLite connections; race() holds the first write lock until the second request
# reaches BEGIN, so the order is deterministic.


@pytest.mark.parametrize("first", ["escalated", "dismissed"])
def test_two_simultaneous_closes_record_exactly_one_decision(
    app, auth_headers, authorised_client, urgent, db_path, first
):
    from test_duplicate_review_concurrency import race

    current = read_request(authorised_client, urgent["id"])
    url = f"/api/emergency-flags/{current['emergency']['id']}/close"
    operations = {
        outcome: (
            "post",
            url,
            {
                "outcome": outcome,
                "note": f"Decision recorded as {outcome}.",
                "expected_request_updated_at": current["updated_at"],
            },
        )
        for outcome in ("escalated", "dismissed")
    }
    second = "dismissed" if first == "escalated" else "escalated"

    results = race(app, auth_headers, operations, first)

    assert results[first][0] == 200
    assert results[second][0] == 409
    assert results[second][1]["error"]["code"] == "flag_not_open"
    # The first decision is kept, not overwritten by the second.
    [flag] = stored_flags(db_path)
    assert flag["status"] == first
    assert flag["note"] == f"Decision recorded as {first}."
    closed = [
        row for row in audit_rows(db_path) if row["action"] == "emergency_flag.closed"
    ]
    assert len(closed) == 1
