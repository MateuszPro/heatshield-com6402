"""Evaluate E01-E03 using fictional data and controlled test_fixture AI output.

These scenarios exercise staff review and the real booking API in the isolated
SQLite database provided by conftest.py. Fixtures verify application behaviour,
not the quality of a live or recorded AI response.
"""

import json
import sqlite3
from contextlib import closing

import pytest

from backend.heatshield_api.db import get_session, transaction
from backend.heatshield_api.models import CoolingCentre
from backend.heatshield_api.services.ai_suggestion_service import RecordedOutputAdapter
from db_helpers import database_state


DESCRIPTION = "My flat is very hot and I need a place at a cooling centre."
STAFF = "test-staff-1"  # Verified identity supplied by authorised_client.


def stored_suggestion(db_path, suggestion_id):
    """Inspect the suggestion independently; database_state omits this table."""
    with closing(sqlite3.connect(db_path)) as connection:
        connection.row_factory = sqlite3.Row
        row = connection.execute(
            "SELECT * FROM ai_suggestions WHERE id = ?", (suggestion_id,)
        ).fetchone()
        assert row is not None
        return dict(row)


def book_for_resident(client, make_request, centre_id, resident_name):
    """Occupy a place through the real request and booking APIs."""
    request_id = make_request(resident_name=resident_name)["id"]
    response = client.post("/api/bookings", json={
        "request_id": request_id, "centre_id": centre_id,
    })
    assert response.status_code == 201, response.get_json()
    booking = response.get_json()
    assert booking["status"] == "active"
    assert booking["needs_reassignment"] is False
    return booking


@pytest.fixture
def make_centre(app, authorised_client, make_request):
    """Set up capacity-10 centres; there is no centre creation API."""
    def create(name, active_bookings):
        with app.app_context():
            session = get_session()
            with transaction(session, write=True):
                centre = CoolingCentre(
                    name=name, capacity=10, is_open=True,
                    area="Bolton", opening_hours="09:00-18:00",
                )
                session.add(centre)
                session.flush()
                centre_id = centre.id

        for index in range(active_bookings):
            book_for_resident(
                authorised_client, make_request, centre_id,
                f"Fictional {name} Resident {index + 1}",
            )
        return {"id": centre_id, "name": name}

    return create


def assert_centre_state(client, db_path, centre_id, active_bookings, *, is_open=True):
    """Check persisted occupancy and the API's derived available capacity."""
    state = database_state(db_path)
    centre = next(row for row in state["cooling_centres"] if row["id"] == centre_id)
    bookings = [row for row in state["bookings"] if row["centre_id"] == centre_id]
    assert centre["capacity"] == 10
    assert centre["is_open"] == int(is_open)
    assert len(bookings) == active_bookings
    assert all(row["status"] == "active" for row in bookings)
    assert all(row["needs_reassignment"] == int(not is_open) for row in bookings)

    response = client.get(f"/api/centres/{centre_id}")
    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    assert body["capacity"] == centre["capacity"]
    assert body["is_open"] is is_open
    assert body["available_places"] == (10 - active_bookings if is_open else 0)


@pytest.fixture
def suggest_centre(app, authorised_client, make_request, db_path):
    """Create a fictional request and inject only the controlled AI output."""
    def create(centre):
        request_id = make_request(
            resident_name="Fictional Evaluation Resident",
            description=DESCRIPTION, priority="low",
        )["id"]
        # The contract represents a centre recommendation as support_option text.
        output = {
            "summary": "Resident requests a cooling space during the heatwave.",
            "category": "cooling_space",
            "priority": "medium",
            "reason": "The resident needs somewhere cooler than their flat.",
            "support_option": f"Book a place at {centre['name']}.",
            "missing_information": [],
            "source": "test_fixture",
        }
        app.config["AI_ADAPTER"] = RecordedOutputAdapter(fixtures={DESCRIPTION: output})
        before = database_state(db_path)

        response = authorised_client.post(
            "/api/ai/suggestions", json={"request_id": request_id},
        )

        assert response.status_code == 201, response.get_json()
        suggestion = response.get_json()
        assert suggestion["request_id"] == request_id
        assert suggestion["status"] == "pending"
        assert {field: suggestion[field] for field in output} == output
        saved = stored_suggestion(db_path, suggestion["id"])
        assert saved["status"] == "pending"
        assert saved["source"] == "test_fixture"
        assert saved["support_option"] == output["support_option"]
        assert saved["reviewed_by"] is None
        assert saved["reviewed_at"] is None
        # Generating a recommendation must not change requests, bookings or audits.
        assert database_state(db_path) == before
        return suggestion

    return create


def booking_events(state):
    return [event for event in state["audit_logs"] if event["entity_type"] == "booking"]


def approve_then_attempt_booking(client, db_path, suggestion, centre_id, error_code):
    """Review and approve first; reject the separate booking without undoing approval."""
    before = database_state(db_path)
    pending = stored_suggestion(db_path, suggestion["id"])
    path = f"/api/ai/suggestions/{suggestion['id']}"
    review = client.get(path)
    assert review.status_code == 200, review.get_json()
    assert review.get_json() == suggestion
    assert review.get_json()["status"] == "pending"

    response = client.post(f"{path}/approve", json={
        "expected_edited_at": review.get_json()["edited_at"],
    })

    assert response.status_code == 200, response.get_json()
    approved_body = response.get_json()
    assert approved_body["status"] == "approved"
    assert approved_body["reviewed_by"] == STAFF
    assert approved_body["reviewed_at"].endswith("Z")
    approved = stored_suggestion(db_path, suggestion["id"])
    assert approved == {
        **pending, "status": "approved", "reviewed_by": STAFF,
        "reviewed_at": approved_body["reviewed_at"],
    }
    after_approval = database_state(db_path)
    assert after_approval["bookings"] == before["bookings"], "Approval must never book"
    assert after_approval["cooling_centres"] == before["cooling_centres"]
    assert booking_events(after_approval) == booking_events(before)
    request_row = next(
        row for row in after_approval["support_requests"] if row["id"] == suggestion["request_id"]
    )
    assert request_row["category"] == "cooling_space"
    assert request_row["priority"] == "medium"
    assert request_row["status"] == "open"
    assert not any(
        row["request_id"] == suggestion["request_id"] for row in after_approval["bookings"]
    )

    booking_response = client.post("/api/bookings", json={
        "request_id": suggestion["request_id"], "centre_id": centre_id,
    })

    assert booking_response.status_code == 409, booking_response.get_json()
    error = booking_response.get_json()["error"]
    assert error["code"] == error_code
    assert error["message"].strip()
    after_failure = database_state(db_path)
    assert booking_events(after_failure) == booking_events(after_approval), (
        "A rejected booking must not produce a booking.created or other success event"
    )
    # Compare complete rows, including timestamps, reassignment flags and all audits.
    assert after_failure == after_approval
    assert stored_suggestion(db_path, suggestion["id"]) == approved
    persisted_review = client.get(path)
    assert persisted_review.status_code == 200
    assert persisted_review.get_json() == approved_body


def assert_manual_fallback(client, db_path, make_centre, suggestion):
    """Book the original request elsewhere without changing its AI decision or history."""
    approved = stored_suggestion(db_path, suggestion["id"])
    assert approved["status"] == "approved"
    alternative = make_centre("Fictional Alternative Cooling Centre", active_bookings=0)
    assert_centre_state(client, db_path, alternative["id"], 0)
    before = database_state(db_path)

    response = client.post("/api/bookings", json={
        "request_id": suggestion["request_id"], "centre_id": alternative["id"],
    })

    assert response.status_code == 201, response.get_json()
    booking = response.get_json()
    assert booking["request_id"] == suggestion["request_id"]
    assert booking["centre_id"] == alternative["id"]
    assert booking["status"] == "active"
    assert booking["needs_reassignment"] is False
    after = database_state(db_path)
    assert [
        row for row in after["bookings"] if row["request_id"] == suggestion["request_id"]
    ] == [booking]
    # Every previous booking retains its full row, including E02 reassignment flags.
    assert [row for row in after["bookings"] if row["id"] != booking["id"]] == before["bookings"]
    assert_centre_state(client, db_path, alternative["id"], 1)  # Availability falls from 10 to 9.
    assert stored_suggestion(db_path, suggestion["id"]) == approved

    assert after["audit_logs"][:len(before["audit_logs"])] == before["audit_logs"]
    new_events = after["audit_logs"][len(before["audit_logs"]):]
    assert len(new_events) == 1
    event = new_events[0]
    assert event["action"] == "booking.created"
    assert event["entity_type"] == "booking"
    assert event["entity_id"] == booking["id"]
    assert event["staff_user_id"] == STAFF
    assert event["before_json"] is None
    assert json.loads(event["after_json"]) == {
        "request_id": suggestion["request_id"],
        "centre_id": alternative["id"],
        "status": "active",
        "needs_reassignment": False,
    }


def test_e01_full_centre_rejects_booking_and_preserves_ai_approval(
    authorised_client, db_path, make_centre, suggest_centre,
):
    centre = make_centre("Cooling Centre A", active_bookings=10)
    assert_centre_state(authorised_client, db_path, centre["id"], 10)
    suggestion = suggest_centre(centre)

    approve_then_attempt_booking(
        authorised_client, db_path, suggestion, centre["id"], "centre_full",
    )

    assert_centre_state(authorised_client, db_path, centre["id"], 10)

    assert_manual_fallback(authorised_client, db_path, make_centre, suggestion)


def test_e02_closed_centre_rejects_booking_and_preserves_reassignment_flags_and_approval(
    authorised_client, db_path, make_centre, suggest_centre,
):
    centre = make_centre("Cooling Centre B", active_bookings=4)
    assert_centre_state(authorised_client, db_path, centre["id"], 4)
    before_closure = database_state(db_path)["bookings"]

    response = authorised_client.post(f"/api/centres/{centre['id']}/close", json={})

    assert response.status_code == 200, response.get_json()
    assert response.get_json()["is_open"] is False
    assert_centre_state(authorised_client, db_path, centre["id"], 4, is_open=False)
    closed_bookings = database_state(db_path)["bookings"]
    for previous, current in zip(before_closure, closed_bookings):
        assert current == {
            **previous, "needs_reassignment": 1, "updated_at": current["updated_at"],
        }
        assert current["updated_at"] > previous["updated_at"]
    suggestion = suggest_centre(centre)

    approve_then_attempt_booking(
        authorised_client, db_path, suggestion, centre["id"], "centre_closed",
    )

    assert database_state(db_path)["bookings"] == closed_bookings
    assert_centre_state(authorised_client, db_path, centre["id"], 4, is_open=False)

    assert_manual_fallback(authorised_client, db_path, make_centre, suggestion)


def test_e03_stale_centre_suggestion_revalidates_capacity_and_preserves_ai_approval(
    authorised_client, make_request, db_path, make_centre, suggest_centre,
):
    centre = make_centre("Cooling Centre C", active_bookings=9)
    assert_centre_state(authorised_client, db_path, centre["id"], 9)
    suggestion = suggest_centre(centre)
    before_last_place = database_state(db_path)
    pending = stored_suggestion(db_path, suggestion["id"])

    last_booking = book_for_resident(
        authorised_client, make_request, centre["id"], "Fictional Last Place Resident",
    )

    assert last_booking["request_id"] != suggestion["request_id"]
    assert_centre_state(authorised_client, db_path, centre["id"], 10)
    filled = database_state(db_path)
    assert [row for row in filled["bookings"] if row["id"] != last_booking["id"]] == (
        before_last_place["bookings"]
    )
    # Availability is stale; the request and the original pending suggestion are not.
    assert stored_suggestion(db_path, suggestion["id"]) == pending
    assert [
        row for row in filled["support_requests"] if row["id"] != last_booking["request_id"]
    ] == before_last_place["support_requests"]

    approve_then_attempt_booking(
        authorised_client, db_path, suggestion, centre["id"], "centre_full",
    )

    assert database_state(db_path)["bookings"] == filled["bookings"]
    assert_centre_state(authorised_client, db_path, centre["id"], 10)

    assert_manual_fallback(authorised_client, db_path, make_centre, suggestion)
