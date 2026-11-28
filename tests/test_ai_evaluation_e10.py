"""US09 E10 evaluation: the AI service fails while staff handle a request.

There is no AI output here: a test adapter simulates the failures. It raises
TimeoutError on the first call and returns an output with no "reason" field on
the second. The Flask APIs and an isolated SQLite database are exercised
directly; no live AI service is called. The same flow is evidence for US10a
(AI failure and manual fallback).
"""

import json

import pytest

from backend.heatshield_api.db import get_session, transaction
from backend.heatshield_api.models import CoolingCentre
from test_ai_evaluation_e01_e03 import assert_centre_state, book_for_resident
from test_ai_evaluation_e04_e06 import (
    STAFF,
    complete_database_state,
    read_request,
)

E10_DESCRIPTION = "I need help finding a cooling space for tomorrow."

# Team-written invalid output for the second call: every required field except
# "reason". It is never saved or shown.
OUTPUT_WITHOUT_REASON = {
    "summary": "Resident needs a cooling space tomorrow.",
    "category": "cooling_space",
    "priority": "medium",
    "support_option": "Offer a place at the nearest open cooling centre.",
    "missing_information": [],
    "source": "test_fixture",
}


@pytest.fixture
def cooling_centre_a(app, authorised_client, make_request):
    """Cooling Centre A: open, capacity 10, with 3 active bookings."""
    with app.app_context():
        session = get_session()
        with transaction(session, write=True):
            centre = CoolingCentre(
                name="Cooling Centre A",
                capacity=10,
                is_open=True,
                area="Town Centre",
                opening_hours="09:00-18:00",
            )
            session.add(centre)
            session.flush()
            centre_id = centre.id
    for index in range(3):
        book_for_resident(
            authorised_client,
            make_request,
            centre_id,
            f"Fictional E10 Resident {index + 1}",
        )
    return centre_id


class TimeoutThenInvalidAdapter:
    """First call: a timeout. Second call: an output with no reason."""

    def __init__(self):
        self.calls = 0

    def suggest(self, ai_input):
        self.calls += 1
        if self.calls == 1:
            raise TimeoutError("simulated E10 timeout at ai-adapter.internal:8443")
        return dict(OUTPUT_WITHOUT_REASON)


def request_row(state, request_id):
    (row,) = [row for row in state["support_requests"] if row["id"] == request_id]
    return row


def ask_for_suggestion(client, request_id):
    return client.post("/api/ai/suggestions", json={"request_id": request_id})


def assert_no_internal_details(response):
    text = response.get_data(as_text=True)
    for detail in ("TimeoutError", "Traceback", "ai-adapter.internal", "simulated"):
        assert detail not in text


def fail_twice(app, client, db_path, request_id):
    """Run both simulated failures and check that each one changes nothing."""
    adapter = TimeoutThenInvalidAdapter()
    app.config["AI_ADAPTER"] = adapter

    before = complete_database_state(db_path)
    timeout = ask_for_suggestion(client, request_id)
    assert timeout.status_code == 503
    error = timeout.get_json()["error"]
    assert error["code"] == "ai_unavailable"
    assert "manually" in error["message"]
    assert_no_internal_details(timeout)
    assert complete_database_state(db_path) == before

    invalid = ask_for_suggestion(client, request_id)
    assert invalid.status_code == 502
    error = invalid.get_json()["error"]
    assert error["code"] == "ai_invalid_response"
    assert "manually" in error["message"]
    assert "suggestion" not in invalid.get_json()
    assert_no_internal_details(invalid)
    assert complete_database_state(db_path) == before

    assert adapter.calls == 2
    return before


def test_e10_ai_failures_return_clear_errors_and_change_nothing(
    app, authorised_client, make_request, cooling_centre_a, db_path
):
    request_id = make_request(
        resident_name="Fictional Resident", description=E10_DESCRIPTION
    )["id"]

    before = fail_twice(app, authorised_client, db_path, request_id)

    # No suggestion was saved and nothing was booked automatically.
    assert before["ai_suggestions"] == []
    assert [row for row in before["bookings"] if row["request_id"] == request_id] == []
    assert_centre_state(authorised_client, db_path, cooling_centre_a, 3)
    assert read_request(authorised_client, request_id)["status"] == "open"


def test_e10_staff_continue_manually_after_the_ai_fails(
    app, authorised_client, make_request, cooling_centre_a, db_path
):
    request_id = make_request(
        resident_name="Fictional Resident", description=E10_DESCRIPTION
    )["id"]
    fail_twice(app, authorised_client, db_path, request_id)

    # Staff update the request by hand.
    update_before = complete_database_state(db_path)
    updated = authorised_client.patch(
        f"/api/requests/{request_id}", json={"priority": "high"}
    )
    assert updated.status_code == 200, updated.get_json()
    assert updated.get_json()["priority"] == "high"
    assert read_request(authorised_client, request_id)["priority"] == "high"

    # The stored row changed only in priority and updated_at.
    update_after = complete_database_state(db_path)
    row_before = request_row(update_before, request_id)
    row_after = request_row(update_after, request_id)
    assert row_after["priority"] == "high"
    unchanged = set(row_before) - {"priority", "updated_at"}
    assert {key: row_after[key] for key in unchanged} == {
        key: row_before[key] for key in unchanged
    }

    # One audit event, recorded against this request by the staff user.
    update_events = update_after["audit_logs"][len(update_before["audit_logs"]) :]
    assert len(update_events) == 1
    event = update_events[0]
    assert event["action"] == "request.updated"
    assert event["entity_type"] == "support_request"
    assert event["entity_id"] == request_id
    assert event["staff_user_id"] == STAFF
    assert json.loads(event["before_json"]) == {"priority": "medium"}
    assert json.loads(event["after_json"]) == {"priority": "high"}

    # Staff book Cooling Centre A by hand.
    booking_before = complete_database_state(db_path)
    response = authorised_client.post(
        "/api/bookings", json={"request_id": request_id, "centre_id": cooling_centre_a}
    )
    assert response.status_code == 201, response.get_json()
    booking = response.get_json()
    assert booking["request_id"] == request_id
    assert booking["status"] == "active"
    assert_centre_state(authorised_client, db_path, cooling_centre_a, 4)

    after = complete_database_state(db_path)
    assert after["ai_suggestions"] == []
    new_events = after["audit_logs"][len(booking_before["audit_logs"]) :]
    assert len(new_events) == 1
    event = new_events[0]
    assert event["action"] == "booking.created"
    assert event["entity_id"] == booking["id"]
    assert event["staff_user_id"] == STAFF
    assert json.loads(event["after_json"]) == {
        "request_id": request_id,
        "centre_id": cooling_centre_a,
        "status": "active",
        "needs_reassignment": False,
    }
