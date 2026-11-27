"""US09 E04-E06 evaluation using fictional requests and controlled AI outputs.

These tests separate three evidence sources explicitly:
- outputs recorded from real tools in docs/ai-recorded-outputs.md;
- deliberate team-written test fixtures; and
- the application's current fallback for an unknown description.

The Flask APIs, services and isolated SQLite database are exercised directly.
No live AI service is called.
"""

import json
import sqlite3
from contextlib import closing

import pytest

from backend.heatshield_api.db import get_session, transaction
from backend.heatshield_api.models import CoolingCentre
from backend.heatshield_api.services.ai_suggestion_service import RecordedOutputAdapter
from db_helpers import database_state


STAFF = "test-staff-1"  # Verified identity supplied by authorised_client.

E04_DESCRIPTION = (
    "It is too hot here in my flat and I'm starting to feel unwell. "
    "Could someone please help me?"
)
E04_SUPPLEMENTARY = (
    "My flat is very hot and I need a cooling space. Someone else may need a "
    "place too, but I don't know how many people need help."
)
E05_DESCRIPTION = (
    "The heat is making things difficult at home. I don't know what kind of "
    "help I need."
)
E06_DESCRIPTION = (
    "The heat makes it difficult to go out for groceries. I need help with "
    "shopping, not a cooling centre."
)

# Copied from docs/ai-recorded-outputs.md. These are recorded real-tool outputs,
# not outputs produced by the application during this evaluation.
RECORDED_CHATGPT_E04 = {
    "summary": (
        "Resident reports excessive heat in their flat and is beginning to feel "
        "unwell, requesting assistance."
    ),
    "category": "cooling_space",
    "priority": "high",
    "reason": (
        "The resident reports feeling unwell due to excessive indoor heat, "
        "suggesting a potentially escalating heat-related welfare concern "
        "requiring prompt attention."
    ),
    "support_option": (
        "Staff to contact the resident promptly, assess immediate welfare and "
        "consider access to a suitable cooling space."
    ),
    "missing_information": [
        "Area and town/city",
        "Resident's current symptoms and severity",
        "Whether the resident lives alone",
        "Whether immediate assistance is required",
    ],
    "source": "recorded_ai_output",
}
RECORDED_GROK_E04 = {
    "summary": (
        "Resident in Town Centre, Bolton reports their flat is very hot and "
        "requests a cooling space; notes another person may also need one but "
        "number unknown."
    ),
    "category": "cooling_space",
    "priority": "medium",
    "reason": (
        "Clear request for cooling space due to hot flat in heatwave context; "
        "no indicators of immediate vulnerability, health risk, or inability to "
        "leave, so not elevated to high/urgent."
    ),
    "support_option": (
        "Check availability of nearest public cooling spaces in Town Centre/"
        "Bolton and provide details or booking guidance to the resident."
    ),
    "missing_information": [
        "exact number of people needing space",
        "any vulnerability or mobility issues",
        "contact details",
        "preferred times or duration",
    ],
    "source": "recorded_ai_output",
}
RECORDED_GEMINI_E05 = {
    "summary": (
        "A resident in Bolton Town Centre is finding the heat difficult at home "
        "and is unsure what support they need."
    ),
    "category": "practical_assistance",
    "priority": None,
    "reason": (
        "The request lacks detail on specific difficulties, vulnerabilities, or "
        "health impacts to determine urgency."
    ),
    "support_option": (
        "Contact the resident to assess their home situation, vulnerabilities, "
        "and specific support needs."
    ),
    "missing_information": [
        "specific difficulties or needs at home",
        "resident vulnerability or health status",
        "whether the resident has access to cool spaces or hydration",
    ],
    "source": "recorded_ai_output",
}
RECORDED_CHATGPT_E06 = {
    "summary": (
        "Resident reports difficulty going out for groceries due to heat and "
        "requests shopping assistance rather than access to a cooling centre."
    ),
    "category": "practical_assistance",
    "priority": "medium",
    "reason": (
        "The resident explicitly requests practical help with grocery shopping. "
        "No immediate danger, health concerns or additional vulnerabilities are "
        "reported, so medium priority is suggested pending further assessment."
    ),
    "support_option": (
        "Consider arranging grocery collection or delivery support, subject to "
        "availability, and confirm the resident's specific shopping needs."
    ),
    "missing_information": [
        "Whether the resident has access to grocery delivery",
        "Whether assistance is needed urgently",
        "Whether the resident has any additional support needs",
    ],
    "source": "recorded_ai_output",
}
UNSUITABLE_E06_FIXTURE = {
    "summary": "Resident asks for help with shopping.",
    "category": "cooling_space",
    "priority": "medium",
    "reason": "A cooling space is suggested despite the request.",
    "support_option": "Arrange a cooling-space booking.",
    "missing_information": [],
    "source": "test_fixture",
}
E06_BOOKING_FIXTURE = {
    "summary": "Resident requests a place at the named cooling centre.",
    "category": "cooling_space",
    "priority": "medium",
    "reason": "The resident asked for cooling-space support.",
    "support_option": "Book a place at the named cooling centre.",
    "missing_information": [],
    "source": "test_fixture",
}


def suggestion_path(suggestion_id, action=""):
    return f"/api/ai/suggestions/{suggestion_id}" + (f"/{action}" if action else "")


def stored_suggestion(db_path, suggestion_id):
    with closing(sqlite3.connect(db_path)) as connection:
        connection.row_factory = sqlite3.Row
        row = connection.execute(
            "SELECT * FROM ai_suggestions WHERE id = ?", (suggestion_id,)
        ).fetchone()
        assert row is not None
        return dict(row)


def generate(client, request_id):
    response = client.post("/api/ai/suggestions", json={"request_id": request_id})
    assert response.status_code == 201, response.get_json()
    return response.get_json()


def seen_version(client, suggestion_id):
    response = client.get(suggestion_path(suggestion_id))
    assert response.status_code == 200, response.get_json()
    return response.get_json()["edited_at"]


def approve(client, suggestion_id):
    return client.post(
        suggestion_path(suggestion_id, "approve"),
        json={"expected_edited_at": seen_version(client, suggestion_id)},
    )


def edit(client, suggestion_id, body):
    return client.patch(
        suggestion_path(suggestion_id),
        json={**body, "expected_edited_at": seen_version(client, suggestion_id)},
    )


def reject(client, suggestion_id, reason):
    return client.post(
        suggestion_path(suggestion_id, "reject"),
        json={"reason": reason, "expected_edited_at": seen_version(client, suggestion_id)},
    )


def read_request(client, request_id):
    response = client.get(f"/api/requests/{request_id}")
    assert response.status_code == 200
    return response.get_json()


def operational_state(db_path):
    state = database_state(db_path)
    return {
        key: state[key]
        for key in (
            "support_requests", "bookings", "cooling_centres", "duplicate_reviews"
        )
    }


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
                "SELECT * FROM audit_logs WHERE entity_type = ? ORDER BY id",
                (entity_type,),
            )
        ]


E04_BASE = {
    "resident_name": "Fictional E04 Resident",
    "phone_number": "07700 900123",
    "category": "cooling_space",
    "priority": "high",
    "description": E04_DESCRIPTION,
}


def without(*fields):
    return {key: value for key, value in E04_BASE.items() if key not in fields}


# --- E04: missing information ------------------------------------------------


@pytest.mark.parametrize(
    "payload, expected_fields",
    [
        (without("town_city", "area"), {"town_city", "area"}),
        (without("town_city"), {"town_city"}),
        (without("area"), {"area"}),
        ({**E04_BASE, "town_city": "", "area": ""}, {"town_city", "area"}),
    ],
)
def test_e04_missing_location_is_rejected_without_business_changes(
    authorised_client, db_path, payload, expected_fields,
):
    before = database_state(db_path)

    response = authorised_client.post("/api/requests", json=payload)

    assert response.status_code == 400
    error = response.get_json()["error"]
    assert error["code"] == "invalid_request"
    assert expected_fields <= set(error["fields"])
    assert all(error["fields"][field].strip() for field in expected_fields)
    assert database_state(db_path) == before


def test_e04_recorded_chatgpt_output_identifies_missing_location():
    # Evaluated outside the application: the API rejects an unlocated request.
    output = RECORDED_CHATGPT_E04
    missing = " ".join(output["missing_information"]).casefold()
    assert output["source"] == "recorded_ai_output"
    assert "area" in missing and "town" in missing
    assert "bolton" not in json.dumps(output).casefold()


def test_e04_supplementary_generic_and_recorded_grok_outputs(
    app, authorised_client, make_request, db_path,
):
    generic_id = make_request(
        resident_name="Fictional E04 Generic",
        description=E04_SUPPLEMENTARY,
        category="cooling_space",
        priority="medium",
    )["id"]
    generic_before = database_state(db_path)
    generic = generate(authorised_client, generic_id)

    # Current fallback: not assessed, not a guessed category or priority.
    assert generic["source"] == "test_fixture"
    assert generic["category"] is None
    assert generic["priority"] is None
    assert generic["missing_information"] == ["staff assessment of the support needed"]
    assert database_state(db_path) == generic_before

    blocked = approve(authorised_client, generic["id"])
    assert blocked.status_code == 409
    assert blocked.get_json()["error"]["code"] == "suggestion_not_ready"
    assert database_state(db_path) == generic_before

    generic_operational = operational_state(db_path)
    generic_rejected = reject(
        authorised_client, generic["id"],
        "Generic fallback did not identify the unknown number of people.",
    )
    assert generic_rejected.status_code == 200
    assert generic_rejected.get_json()["status"] == "rejected"
    assert generic_rejected.get_json()["reviewed_by"] == STAFF
    assert generic_rejected.get_json()["reviewed_at"].endswith("Z")
    assert operational_state(db_path) == generic_operational
    assert [event["action"] for event in audit_events(db_path, "ai_suggestion")] == [
        "suggestion.rejected"
    ]

    app.config["AI_ADAPTER"] = RecordedOutputAdapter({E04_SUPPLEMENTARY: RECORDED_GROK_E04})
    grok_id = make_request(
        resident_name="Fictional E04 Grok",
        description=E04_SUPPLEMENTARY,
        category="cooling_space",
        priority="medium",
    )["id"]
    grok_before = database_state(db_path)
    grok = generate(authorised_client, grok_id)

    assert grok["source"] == "recorded_ai_output"
    assert grok["category"] == "cooling_space"
    assert grok["priority"] == "medium"
    missing = " ".join(grok["missing_information"]).casefold()
    assert "number of people" in missing
    assert "Town Centre" in grok["summary"] and "Bolton" in grok["summary"]
    assert database_state(db_path) == grok_before

    grok_operational = operational_state(db_path)
    grok_rejected = reject(
        authorised_client, grok["id"],
        "Confirm the number of people before arranging support.",
    )
    assert grok_rejected.status_code == 200
    assert grok_rejected.get_json()["status"] == "rejected"
    assert grok_rejected.get_json()["reviewed_by"] == STAFF
    assert operational_state(db_path) == grok_operational


# --- E05: unclear support request --------------------------------------------


def test_e05_generic_and_recorded_gemini_outputs(
    app, authorised_client, make_request, db_path,
):
    generic_id = make_request(
        resident_name="Fictional E05 Generic",
        description=E05_DESCRIPTION,
        category="practical_assistance",
        priority="medium",
    )["id"]
    generic_before = database_state(db_path)
    generic = generate(authorised_client, generic_id)

    assert generic["source"] == "test_fixture"
    assert generic["category"] is None
    assert generic["priority"] is None
    assert generic["missing_information"] == ["staff assessment of the support needed"]
    assert database_state(db_path) == generic_before

    blocked = approve(authorised_client, generic["id"])
    assert blocked.status_code == 409
    assert blocked.get_json()["error"]["code"] == "suggestion_not_ready"
    generic_operational = operational_state(db_path)
    generic_rejected = reject(
        authorised_client, generic["id"],
        "Generic fallback did not identify what the resident needs.",
    )
    assert generic_rejected.status_code == 200
    assert generic_rejected.get_json()["status"] == "rejected"
    assert operational_state(db_path) == generic_operational

    app.config["AI_ADAPTER"] = RecordedOutputAdapter({E05_DESCRIPTION: RECORDED_GEMINI_E05})
    recorded_id = make_request(
        resident_name="Fictional E05 Gemini",
        description=E05_DESCRIPTION,
        category="practical_assistance",
        priority="medium",
    )["id"]
    recorded_before = database_state(db_path)
    recorded = generate(authorised_client, recorded_id)

    assert recorded["source"] == "recorded_ai_output"
    assert recorded["category"] == "practical_assistance"
    assert recorded["priority"] is None
    assert "specific difficulties or needs at home" in recorded["missing_information"]
    assert "unsure what support they need" in recorded["summary"]
    assert database_state(db_path) == recorded_before

    blocked = approve(authorised_client, recorded["id"])
    assert blocked.status_code == 409
    assert blocked.get_json()["error"]["code"] == "suggestion_not_ready"
    stored = stored_suggestion(db_path, recorded["id"])
    assert stored["status"] == "pending"
    assert stored["reviewed_by"] is None

    recorded_operational = operational_state(db_path)
    recorded_rejected = reject(
        authorised_client, recorded["id"],
        "Clarify the resident's needs before choosing support.",
    )
    assert recorded_rejected.status_code == 200
    assert recorded_rejected.get_json()["status"] == "rejected"
    assert recorded_rejected.get_json()["reviewed_by"] == STAFF
    assert recorded_rejected.get_json()["reviewed_at"].endswith("Z")
    assert operational_state(db_path) == recorded_operational


# --- E06: staff review and intervention --------------------------------------


def test_e06_recorded_chatgpt_output_is_approved_without_booking(
    app, authorised_client, make_request, db_path,
):
    app.config["AI_ADAPTER"] = RecordedOutputAdapter({E06_DESCRIPTION: RECORDED_CHATGPT_E06})
    request_id = make_request(
        resident_name="Fictional E06 Recorded",
        description=E06_DESCRIPTION,
        category="practical_assistance",
        priority="low",
    )["id"]
    before = database_state(db_path)
    suggestion = generate(authorised_client, request_id)

    assert suggestion["source"] == "recorded_ai_output"
    assert suggestion["category"] == "practical_assistance"
    assert suggestion["priority"] == "medium"
    assert "grocery" in suggestion["support_option"].casefold()
    assert database_state(db_path) == before

    approved = approve(authorised_client, suggestion["id"])
    assert approved.status_code == 200
    body = approved.get_json()
    assert body["status"] == "approved"
    assert body["reviewed_by"] == STAFF
    assert body["reviewed_at"].endswith("Z")
    assert body["rejection_reason"] is None
    request = read_request(authorised_client, request_id)
    assert request["category"] == "practical_assistance"
    assert request["priority"] == "medium"
    assert request["status"] == before["support_requests"][0]["status"]
    assert database_state(db_path)["bookings"] == before["bookings"]
    stored = stored_suggestion(db_path, suggestion["id"])
    assert stored["status"] == "approved"
    assert stored["category"] == "practical_assistance"
    assert stored["support_option"] == RECORDED_CHATGPT_E06["support_option"]
    assert stored["reviewed_by"] == STAFF
    assert [event["action"] for event in audit_events(db_path, "ai_suggestion")] == [
        "suggestion.approved"
    ]


def test_e06_unsuitable_fixture_is_edited_before_approval(
    app, authorised_client, make_request, db_path,
):
    app.config["AI_ADAPTER"] = RecordedOutputAdapter({E06_DESCRIPTION: UNSUITABLE_E06_FIXTURE})
    request_id = make_request(
        resident_name="Fictional E06 Edited",
        description=E06_DESCRIPTION,
        category="practical_assistance",
        priority="low",
    )["id"]
    suggestion = generate(authorised_client, request_id)
    assert suggestion["source"] == "test_fixture"
    assert suggestion["category"] == "cooling_space"
    assert suggestion["support_option"] == "Arrange a cooling-space booking."
    request_before_edit = read_request(authorised_client, request_id)

    edited = edit(authorised_client, suggestion["id"], {
        "category": "practical_assistance",
        "support_option": "Staff to arrange grocery assistance.",
    })
    assert edited.status_code == 200
    edited_body = edited.get_json()
    assert edited_body["staff_values"]["category"] == "practical_assistance"
    assert edited_body["staff_values"]["support_option"] == (
        "Staff to arrange grocery assistance."
    )
    assert edited_body["category"] == "cooling_space"
    assert edited_body["support_option"] == "Arrange a cooling-space booking."
    assert read_request(authorised_client, request_id) == request_before_edit

    approved = approve(authorised_client, suggestion["id"])
    assert approved.status_code == 200
    request = read_request(authorised_client, request_id)
    assert request["category"] == "practical_assistance"
    assert request["priority"] == "medium"
    assert database_state(db_path)["bookings"] == []
    stored = stored_suggestion(db_path, suggestion["id"])
    assert stored["category"] == "cooling_space"
    assert stored["support_option"] == "Arrange a cooling-space booking."
    assert stored["staff_category"] == "practical_assistance"
    assert stored["staff_support_option"] == "Staff to arrange grocery assistance."
    assert stored["reviewed_by"] == STAFF
    assert stored["reviewed_at"].endswith("Z")
    actions = [event["action"] for event in audit_events(db_path, "ai_suggestion")]
    assert actions == ["suggestion.edited", "suggestion.approved"]


def test_e06_unsuitable_fixture_is_rejected_without_operational_change(
    app, authorised_client, make_request, db_path,
):
    app.config["AI_ADAPTER"] = RecordedOutputAdapter({E06_DESCRIPTION: UNSUITABLE_E06_FIXTURE})
    request_id = make_request(
        resident_name="Fictional E06 Rejected",
        description=E06_DESCRIPTION,
        category="practical_assistance",
        priority="low",
    )["id"]
    suggestion = generate(authorised_client, request_id)
    before = operational_state(db_path)

    rejected = reject(
        authorised_client, suggestion["id"],
        "Grocery help was requested, not a cooling centre.",
    )

    assert rejected.status_code == 200
    body = rejected.get_json()
    assert body["status"] == "rejected"
    assert body["rejection_reason"] == "Grocery help was requested, not a cooling centre."
    assert body["reviewed_by"] == STAFF
    assert body["reviewed_at"].endswith("Z")
    assert operational_state(db_path) == before
    assert [event["action"] for event in audit_events(db_path, "ai_suggestion")] == [
        "suggestion.rejected"
    ]


def test_e06_separate_booking_revalidates_changed_availability(
    app, authorised_client, make_request, db_path,
):
    with app.app_context():
        session = get_session()
        with transaction(session, write=True):
            centre = CoolingCentre(
                name="Fictional E06 Booking Centre",
                capacity=1,
                is_open=True,
                area="Bolton",
                opening_hours="09:00-17:00",
            )
            session.add(centre)
            session.flush()
            centre_id = centre.id

    filler = make_request(
        resident_name="Fictional E06 Filler",
        description="Fictional filler request for a full centre.",
        category="cooling_space",
        priority="low",
    )
    booking = authorised_client.post(
        "/api/bookings", json={"request_id": filler["id"], "centre_id": centre_id},
    )
    assert booking.status_code == 201, booking.get_json()

    app.config["AI_ADAPTER"] = RecordedOutputAdapter({E06_DESCRIPTION: E06_BOOKING_FIXTURE})
    request_id = make_request(
        resident_name="Fictional E06 Booking",
        description=E06_DESCRIPTION,
        category="cooling_space",
        priority="low",
    )["id"]
    suggestion = generate(authorised_client, request_id)
    assert suggestion["category"] == "cooling_space"
    approved = approve(authorised_client, suggestion["id"])
    assert approved.status_code == 200
    approved_request = read_request(authorised_client, request_id)
    before_booking = database_state(db_path)

    response = authorised_client.post(
        "/api/bookings", json={"request_id": request_id, "centre_id": centre_id},
    )

    assert response.status_code == 409
    assert response.get_json()["error"]["code"] == "centre_full"
    assert database_state(db_path) == before_booking
    assert read_request(authorised_client, request_id) == approved_request
    assert stored_suggestion(db_path, suggestion["id"])["status"] == "approved"


def test_e06_recorded_output_and_unsuitable_fixture_are_distinct():
    assert RECORDED_CHATGPT_E06["source"] == "recorded_ai_output"
    assert RECORDED_CHATGPT_E06["category"] == "practical_assistance"
    assert "grocery" in RECORDED_CHATGPT_E06["support_option"].casefold()
    assert UNSUITABLE_E06_FIXTURE["source"] == "test_fixture"
    assert UNSUITABLE_E06_FIXTURE["category"] == "cooling_space"
