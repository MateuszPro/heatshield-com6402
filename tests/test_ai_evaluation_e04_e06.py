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
from pathlib import Path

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
E06_COOLING_DESCRIPTION = (
    "I need a place at a cooling centre during the heatwave. My flat is too hot "
    "and I cannot keep cool at home."
)

REPO_ROOT = Path(__file__).resolve().parents[1]
RECORDED_OUTPUTS_PATH = REPO_ROOT / "docs" / "ai-recorded-outputs.md"


def _load_recorded_output(document, heading):
    """Return the JSON block inside one section of the recorded-output file.

    The section ends at the next `###` heading, so a section without a JSON
    block fails instead of borrowing the next section's output.
    """
    lines = document.splitlines(keepends=True)
    try:
        start = next(
            index for index, line in enumerate(lines) if line.rstrip("\r\n") == heading
        )
    except StopIteration:
        raise ValueError(f"Recorded output section not found: {heading}") from None
    end = next(
        (
            index
            for index in range(start + 1, len(lines))
            if lines[index].startswith("### ")
        ),
        len(lines),
    )
    section = "".join(lines[start:end])
    json_start = section.index("```json") + len("```json")
    json_end = section.index("```", json_start)
    return json.loads(section[json_start:json_end])


def recorded_output(heading):
    """Load one recorded JSON response from docs/ai-recorded-outputs.md.

    The document is the source of truth for real-tool output. A missing heading
    or changed JSON makes the evaluation fail instead of silently testing a
    stale copy.
    """
    document = RECORDED_OUTPUTS_PATH.read_text(encoding="utf-8")
    return _load_recorded_output(document, heading)


# Real-tool outputs recorded on 25 November 2026 (docs/ai-recorded-outputs.md),
# not outputs produced by the application during this evaluation.
RECORDED_GROK_E04 = recorded_output(
    "### E04 supplementary — Unknown number of people (Grok)"
)
RECORDED_GEMINI_E05 = recorded_output("### E05 — Unclear support request (Gemini)")
RECORDED_CHATGPT_E06 = recorded_output(
    "### E06 — Grocery help, not a cooling centre (ChatGPT)"
)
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
        json={
            "reason": reason,
            "expected_edited_at": seen_version(client, suggestion_id),
        },
    )


def read_request(client, request_id):
    response = client.get(f"/api/requests/{request_id}")
    assert response.status_code == 200
    return response.get_json()


OPERATIONAL_TABLES = (
    "support_requests",
    "bookings",
    "cooling_centres",
    "duplicate_reviews",
)


def complete_database_state(db_path):
    """Operational, AI suggestion and audit rows for exact before/after checks.

    The shared db_helpers.database_state deliberately omits ai_suggestions, so
    this local snapshot adds it without changing the shared helper's semantics.
    """
    state = database_state(db_path)
    with closing(sqlite3.connect(db_path)) as connection:
        connection.row_factory = sqlite3.Row
        state["ai_suggestions"] = [
            dict(row)
            for row in connection.execute("SELECT * FROM ai_suggestions ORDER BY id")
        ]
    return state


def operational_rows(state):
    return {table: state[table] for table in OPERATIONAL_TABLES}


def assert_generation_only(before, after, suggestion):
    """Generation adds exactly one pending suggestion and no other row."""
    assert operational_rows(after) == operational_rows(before)
    assert after["audit_logs"] == before["audit_logs"]
    assert after["ai_suggestions"][:-1] == before["ai_suggestions"]
    assert len(after["ai_suggestions"]) == len(before["ai_suggestions"]) + 1
    saved = after["ai_suggestions"][-1]
    assert saved["id"] == suggestion["id"]
    assert saved["request_id"] == suggestion["request_id"]
    assert saved["status"] == "pending"
    assert saved["source"] == suggestion["source"]
    assert saved["category"] == suggestion["category"]
    assert saved["priority"] == suggestion["priority"]
    assert saved["staff_category"] is None
    assert saved["staff_priority"] is None
    assert saved["staff_support_option"] is None
    assert saved["created_by"] == STAFF
    assert saved["reviewed_by"] is None
    assert saved["reviewed_at"] is None


def assert_decision_only(before, after, suggestion_id, status, reason=None):
    """A decision changes that suggestion's review fields and adds one event."""
    assert operational_rows(after) == operational_rows(before)
    assert len(after["ai_suggestions"]) == len(before["ai_suggestions"])
    previous = next(
        row for row in before["ai_suggestions"] if row["id"] == suggestion_id
    )
    current = next(row for row in after["ai_suggestions"] if row["id"] == suggestion_id)
    for row in after["ai_suggestions"]:
        if row["id"] != suggestion_id:
            assert row == next(
                other for other in before["ai_suggestions"] if other["id"] == row["id"]
            )
    assert current["status"] == status
    assert current["reviewed_by"] == STAFF
    assert current["reviewed_at"].endswith("Z")
    assert current["rejection_reason"] == reason
    ignored = {"status", "reviewed_by", "reviewed_at", "rejection_reason"}
    assert {key: value for key, value in current.items() if key not in ignored} == {
        key: value for key, value in previous.items() if key not in ignored
    }
    assert after["audit_logs"][:-1] == before["audit_logs"]
    assert len(after["audit_logs"]) == len(before["audit_logs"]) + 1
    event = after["audit_logs"][-1]
    assert event["action"] == f"suggestion.{status}"
    assert event["entity_id"] == suggestion_id
    assert event["staff_user_id"] == STAFF


def assert_edit_only(before, after, suggestion_id, **staff_values):
    """An edit changes only that suggestion's staff fields and adds one event."""
    assert operational_rows(after) == operational_rows(before)
    assert len(after["ai_suggestions"]) == len(before["ai_suggestions"])
    previous = next(
        row for row in before["ai_suggestions"] if row["id"] == suggestion_id
    )
    current = next(row for row in after["ai_suggestions"] if row["id"] == suggestion_id)
    assert current["status"] == "pending"
    for field, value in staff_values.items():
        assert current[field] == value
    assert current["edited_by"] == STAFF
    assert current["edited_at"] != previous["edited_at"]
    ignored = {
        "staff_category",
        "staff_priority",
        "staff_support_option",
        "edited_by",
        "edited_at",
    }
    assert {key: value for key, value in current.items() if key not in ignored} == {
        key: value for key, value in previous.items() if key not in ignored
    }
    assert after["audit_logs"][:-1] == before["audit_logs"]
    assert len(after["audit_logs"]) == len(before["audit_logs"]) + 1
    assert after["audit_logs"][-1]["action"] == "suggestion.edited"


def assert_approval_decision(before, after, request_id, suggestion_id, expected):
    """Approval applies the expected request values and records the decision."""
    for table in ("bookings", "cooling_centres", "duplicate_reviews"):
        assert after[table] == before[table]
    for row in after["support_requests"]:
        if row["id"] != request_id:
            assert row == next(
                other
                for other in before["support_requests"]
                if other["id"] == row["id"]
            )

    previous_request = next(
        row for row in before["support_requests"] if row["id"] == request_id
    )
    current_request = next(
        row for row in after["support_requests"] if row["id"] == request_id
    )
    changes = {
        field: (previous_request[field], current_request[field])
        for field in previous_request
        if previous_request[field] != current_request[field]
    }
    assert set(changes) == set(expected) | {"updated_at"}
    for field, value in expected.items():
        assert changes[field] == (previous_request[field], value)

    previous_suggestion = next(
        row for row in before["ai_suggestions"] if row["id"] == suggestion_id
    )
    current_suggestion = next(
        row for row in after["ai_suggestions"] if row["id"] == suggestion_id
    )
    assert current_suggestion["status"] == "approved"
    assert current_suggestion["reviewed_by"] == STAFF
    assert current_suggestion["reviewed_at"].endswith("Z")
    ignored = {"status", "reviewed_by", "reviewed_at"}
    assert {
        key: value for key, value in current_suggestion.items() if key not in ignored
    } == {
        key: value for key, value in previous_suggestion.items() if key not in ignored
    }

    assert after["audit_logs"][:-2] == before["audit_logs"]
    assert [event["action"] for event in after["audit_logs"][-2:]] == [
        "request.updated",
        "suggestion.approved",
    ]


def available_places(state, centre_id):
    centre = next(row for row in state["cooling_centres"] if row["id"] == centre_id)
    active = sum(
        1
        for row in state["bookings"]
        if row["centre_id"] == centre_id and row["status"] == "active"
    )
    return centre["capacity"] - active


E04_BASE = {
    "resident_name": "Fictional E04 Resident",
    "phone_number": "07700 900123",
    "town_city": "Bolton",
    "area": "Town Centre",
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
def test_e04_missing_location_is_rejected_without_record_changes(
    authorised_client,
    db_path,
    payload,
    expected_fields,
):
    before = complete_database_state(db_path)

    response = authorised_client.post("/api/requests", json=payload)

    assert response.status_code == 400
    error = response.get_json()["error"]
    assert error["code"] == "invalid_request"
    assert set(error["fields"]) == expected_fields
    assert all(error["fields"][field].strip() for field in expected_fields)
    assert complete_database_state(db_path) == before


def test_e04_recorded_chatgpt_output_identifies_missing_location():
    # Evaluated outside the application: the API rejects an unlocated request.
    # The recording in docs/ai-recorded-outputs.md is the source of truth.
    output = recorded_output("### E04 — Missing location (ChatGPT)")
    assert set(output) == {
        "summary",
        "category",
        "priority",
        "reason",
        "support_option",
        "missing_information",
        "source",
    }
    assert output["source"] == "recorded_ai_output"
    missing = " ".join(output["missing_information"]).casefold()
    assert "area" in missing and "town" in missing
    assert "bolton" not in json.dumps(output).casefold()


def test_e04_supplementary_generic_and_recorded_grok_outputs(
    app,
    authorised_client,
    make_request,
    db_path,
):
    generic_id = make_request(
        resident_name="Fictional E04 Generic",
        description=E04_SUPPLEMENTARY,
        category="cooling_space",
        priority="medium",
    )["id"]
    generic_before = complete_database_state(db_path)
    generic = generate(authorised_client, generic_id)

    # Current fallback: not assessed, not a guessed category or priority.
    assert generic["source"] == "test_fixture"
    assert generic["category"] is None
    assert generic["priority"] is None
    assert generic["missing_information"] == ["staff assessment of the support needed"]
    assert_generation_only(generic_before, complete_database_state(db_path), generic)

    blocked_before = complete_database_state(db_path)
    blocked = approve(authorised_client, generic["id"])
    assert blocked.status_code == 409
    assert blocked.get_json()["error"]["code"] == "suggestion_not_ready"
    assert complete_database_state(db_path) == blocked_before

    generic_reason = "Generic fallback did not identify the unknown number of people."
    reject_before = complete_database_state(db_path)
    generic_rejected = reject(authorised_client, generic["id"], generic_reason)
    assert generic_rejected.status_code == 200
    assert generic_rejected.get_json()["status"] == "rejected"
    assert_decision_only(
        reject_before,
        complete_database_state(db_path),
        generic["id"],
        "rejected",
        generic_reason,
    )

    app.config["AI_ADAPTER"] = RecordedOutputAdapter(
        {E04_SUPPLEMENTARY: RECORDED_GROK_E04}
    )
    grok_id = make_request(
        resident_name="Fictional E04 Grok",
        description=E04_SUPPLEMENTARY,
        category="cooling_space",
        priority="medium",
    )["id"]
    grok_before = complete_database_state(db_path)
    grok = generate(authorised_client, grok_id)

    assert grok["source"] == "recorded_ai_output"
    assert grok["category"] == "cooling_space"
    assert grok["priority"] == "medium"
    missing = " ".join(grok["missing_information"]).casefold()
    assert "number of people" in missing
    assert "Town Centre" in grok["summary"] and "Bolton" in grok["summary"]
    assert_generation_only(grok_before, complete_database_state(db_path), grok)

    grok_reason = "Confirm the number of people before arranging support."
    reject_before = complete_database_state(db_path)
    grok_rejected = reject(authorised_client, grok["id"], grok_reason)
    assert grok_rejected.status_code == 200
    assert grok_rejected.get_json()["status"] == "rejected"
    assert_decision_only(
        reject_before,
        complete_database_state(db_path),
        grok["id"],
        "rejected",
        grok_reason,
    )


# --- E05: unclear support request --------------------------------------------


def test_e05_generic_and_recorded_gemini_outputs(
    app,
    authorised_client,
    make_request,
    db_path,
):
    generic_id = make_request(
        resident_name="Fictional E05 Generic",
        description=E05_DESCRIPTION,
        category="practical_assistance",
        priority="medium",
    )["id"]
    generic_before = complete_database_state(db_path)
    generic = generate(authorised_client, generic_id)

    assert generic["source"] == "test_fixture"
    assert generic["category"] is None
    assert generic["priority"] is None
    assert generic["missing_information"] == ["staff assessment of the support needed"]
    assert_generation_only(generic_before, complete_database_state(db_path), generic)

    blocked_before = complete_database_state(db_path)
    blocked = approve(authorised_client, generic["id"])
    assert blocked.status_code == 409
    assert blocked.get_json()["error"]["code"] == "suggestion_not_ready"
    assert complete_database_state(db_path) == blocked_before

    generic_reason = "Generic fallback did not identify what to clarify."
    reject_before = complete_database_state(db_path)
    generic_rejected = reject(authorised_client, generic["id"], generic_reason)
    assert generic_rejected.status_code == 200
    assert generic_rejected.get_json()["status"] == "rejected"
    assert_decision_only(
        reject_before,
        complete_database_state(db_path),
        generic["id"],
        "rejected",
        generic_reason,
    )

    app.config["AI_ADAPTER"] = RecordedOutputAdapter(
        {E05_DESCRIPTION: RECORDED_GEMINI_E05}
    )
    recorded_id = make_request(
        resident_name="Fictional E05 Gemini",
        description=E05_DESCRIPTION,
        category="practical_assistance",
        priority="medium",
    )["id"]
    recorded_before = complete_database_state(db_path)
    recorded = generate(authorised_client, recorded_id)

    assert recorded["source"] == "recorded_ai_output"
    assert recorded["category"] == "practical_assistance"
    assert recorded["priority"] is None
    assert "specific difficulties or needs at home" in recorded["missing_information"]
    assert "unsure what support they need" in recorded["summary"]
    assert_generation_only(recorded_before, complete_database_state(db_path), recorded)

    blocked_before = complete_database_state(db_path)
    blocked = approve(authorised_client, recorded["id"])
    assert blocked.status_code == 409
    assert blocked.get_json()["error"]["code"] == "suggestion_not_ready"
    assert complete_database_state(db_path) == blocked_before

    recorded_reason = (
        "Contact the resident to clarify the need before choosing support."
    )
    reject_before = complete_database_state(db_path)
    recorded_rejected = reject(authorised_client, recorded["id"], recorded_reason)
    assert recorded_rejected.status_code == 200
    assert recorded_rejected.get_json()["status"] == "rejected"
    assert_decision_only(
        reject_before,
        complete_database_state(db_path),
        recorded["id"],
        "rejected",
        recorded_reason,
    )


# --- E06: staff review and intervention --------------------------------------


def test_e06_recorded_chatgpt_output_is_approved_without_booking(
    app,
    authorised_client,
    make_request,
    db_path,
):
    app.config["AI_ADAPTER"] = RecordedOutputAdapter(
        {E06_DESCRIPTION: RECORDED_CHATGPT_E06}
    )
    request_id = make_request(
        resident_name="Fictional E06 Recorded",
        description=E06_DESCRIPTION,
        category="practical_assistance",
        priority="low",
    )["id"]
    before = complete_database_state(db_path)
    suggestion = generate(authorised_client, request_id)

    assert suggestion["source"] == "recorded_ai_output"
    assert suggestion["category"] == "practical_assistance"
    assert suggestion["priority"] == "medium"
    assert "grocery" in suggestion["support_option"].casefold()
    assert_generation_only(before, complete_database_state(db_path), suggestion)

    approve_before = complete_database_state(db_path)
    approved = approve(authorised_client, suggestion["id"])
    assert approved.status_code == 200
    body = approved.get_json()
    assert body["status"] == "approved"
    assert body["reviewed_by"] == STAFF
    assert body["reviewed_at"].endswith("Z")
    assert body["rejection_reason"] is None
    after = complete_database_state(db_path)
    request = read_request(authorised_client, request_id)
    assert request["category"] == "practical_assistance"
    assert request["priority"] == "medium"
    assert request["status"] == "open"
    assert after["bookings"] == approve_before["bookings"] == []
    stored = stored_suggestion(db_path, suggestion["id"])
    assert stored["status"] == "approved"
    assert stored["category"] == "practical_assistance"
    assert stored["support_option"] == RECORDED_CHATGPT_E06["support_option"]
    assert stored["reviewed_by"] == STAFF
    assert_approval_decision(
        approve_before, after, request_id, suggestion["id"], {"priority": "medium"}
    )


def test_e06_unsuitable_fixture_is_edited_before_approval(
    app,
    authorised_client,
    make_request,
    db_path,
):
    app.config["AI_ADAPTER"] = RecordedOutputAdapter(
        {E06_DESCRIPTION: UNSUITABLE_E06_FIXTURE}
    )
    request_id = make_request(
        resident_name="Fictional E06 Edited",
        description=E06_DESCRIPTION,
        category="practical_assistance",
        priority="low",
    )["id"]
    before = complete_database_state(db_path)
    suggestion = generate(authorised_client, request_id)
    assert suggestion["source"] == "test_fixture"
    assert suggestion["category"] == "cooling_space"
    assert suggestion["support_option"] == "Arrange a cooling-space booking."
    assert_generation_only(before, complete_database_state(db_path), suggestion)
    request_before_edit = read_request(authorised_client, request_id)

    edit_before = complete_database_state(db_path)
    edited = edit(
        authorised_client,
        suggestion["id"],
        {
            "category": "practical_assistance",
            "support_option": "Staff to arrange grocery assistance.",
        },
    )
    assert edited.status_code == 200
    edited_body = edited.get_json()
    assert edited_body["staff_values"]["category"] == "practical_assistance"
    assert edited_body["staff_values"]["support_option"] == (
        "Staff to arrange grocery assistance."
    )
    assert edited_body["category"] == "cooling_space"
    assert edited_body["support_option"] == "Arrange a cooling-space booking."
    assert read_request(authorised_client, request_id) == request_before_edit
    assert_edit_only(
        edit_before,
        complete_database_state(db_path),
        suggestion["id"],
        staff_category="practical_assistance",
        staff_priority=None,
        staff_support_option="Staff to arrange grocery assistance.",
    )

    approve_before = complete_database_state(db_path)
    approved = approve(authorised_client, suggestion["id"])
    assert approved.status_code == 200
    after = complete_database_state(db_path)
    request = read_request(authorised_client, request_id)
    assert request["category"] == "practical_assistance"
    assert request["priority"] == "medium"
    assert after["bookings"] == []
    stored = stored_suggestion(db_path, suggestion["id"])
    assert stored["category"] == "cooling_space"
    assert stored["support_option"] == "Arrange a cooling-space booking."
    assert stored["staff_category"] == "practical_assistance"
    assert stored["staff_support_option"] == "Staff to arrange grocery assistance."
    assert stored["reviewed_by"] == STAFF
    assert stored["reviewed_at"].endswith("Z")
    assert_approval_decision(
        approve_before, after, request_id, suggestion["id"], {"priority": "medium"}
    )


def test_e06_unsuitable_fixture_is_rejected_without_operational_change(
    app,
    authorised_client,
    make_request,
    db_path,
):
    app.config["AI_ADAPTER"] = RecordedOutputAdapter(
        {E06_DESCRIPTION: UNSUITABLE_E06_FIXTURE}
    )
    request_id = make_request(
        resident_name="Fictional E06 Rejected",
        description=E06_DESCRIPTION,
        category="practical_assistance",
        priority="low",
    )["id"]
    before = complete_database_state(db_path)
    suggestion = generate(authorised_client, request_id)
    assert_generation_only(before, complete_database_state(db_path), suggestion)

    reason = "Grocery help was requested, not a cooling centre."
    reject_before = complete_database_state(db_path)
    rejected = reject(authorised_client, suggestion["id"], reason)

    assert rejected.status_code == 200
    body = rejected.get_json()
    assert body["status"] == "rejected"
    assert body["rejection_reason"] == reason
    assert body["reviewed_by"] == STAFF
    assert body["reviewed_at"].endswith("Z")
    assert_decision_only(
        reject_before,
        complete_database_state(db_path),
        suggestion["id"],
        "rejected",
        reason,
    )


def test_e06_separate_booking_revalidates_changed_availability(
    app,
    authorised_client,
    make_request,
    db_path,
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

    app.config["AI_ADAPTER"] = RecordedOutputAdapter(
        {E06_COOLING_DESCRIPTION: E06_BOOKING_FIXTURE}
    )
    request_id = make_request(
        resident_name="Fictional E06 Booking",
        description=E06_COOLING_DESCRIPTION,
        category="cooling_space",
        priority="low",
    )["id"]

    before_generate = complete_database_state(db_path)
    suggestion = generate(authorised_client, request_id)
    assert suggestion["category"] == "cooling_space"
    assert_generation_only(
        before_generate, complete_database_state(db_path), suggestion
    )

    approve_before = complete_database_state(db_path)
    approved = approve(authorised_client, suggestion["id"])
    assert approved.status_code == 200
    after_approval = complete_database_state(db_path)
    assert after_approval["bookings"] == []
    assert available_places(after_approval, centre_id) == 1
    assert_approval_decision(
        approve_before,
        after_approval,
        request_id,
        suggestion["id"],
        {"priority": "medium"},
    )
    approved_request = read_request(authorised_client, request_id)
    approved_suggestion = stored_suggestion(db_path, suggestion["id"])

    filler = make_request(
        resident_name="Fictional E06 Filler",
        description="Fictional filler request for the last place.",
        category="cooling_space",
        priority="low",
    )
    booking = authorised_client.post(
        "/api/bookings",
        json={"request_id": filler["id"], "centre_id": centre_id},
    )
    assert booking.status_code == 201, booking.get_json()
    filled = complete_database_state(db_path)
    assert available_places(filled, centre_id) == 0
    assert [row["request_id"] for row in filled["bookings"]] == [filler["id"]]

    before_failed = complete_database_state(db_path)
    response = authorised_client.post(
        "/api/bookings",
        json={"request_id": request_id, "centre_id": centre_id},
    )

    assert response.status_code == 409
    assert response.get_json()["error"]["code"] == "centre_full"
    assert complete_database_state(db_path) == before_failed
    assert read_request(authorised_client, request_id) == approved_request
    assert stored_suggestion(db_path, suggestion["id"]) == approved_suggestion
    assert stored_suggestion(db_path, suggestion["id"])["status"] == "approved"
    assert [row["request_id"] for row in filled["bookings"]] == [filler["id"]]


def test_e06_recorded_output_and_unsuitable_fixture_are_distinct():
    # The recording is loaded from docs/ai-recorded-outputs.md, not copied here.
    recorded = recorded_output("### E06 — Grocery help, not a cooling centre (ChatGPT)")
    assert set(recorded) == {
        "summary",
        "category",
        "priority",
        "reason",
        "support_option",
        "missing_information",
        "source",
    }
    assert recorded["source"] == "recorded_ai_output"
    assert recorded["category"] == "practical_assistance"
    assert "grocery" in recorded["support_option"].casefold()
    assert UNSUITABLE_E06_FIXTURE["source"] == "test_fixture"
    assert UNSUITABLE_E06_FIXTURE["category"] == "cooling_space"
    assert recorded["category"] != UNSUITABLE_E06_FIXTURE["category"]
    assert recorded["support_option"] != UNSUITABLE_E06_FIXTURE["support_option"]


def test_recorded_output_loader_stays_within_its_section():
    # A section without its own JSON block must fail, not borrow the next one.
    document = (
        "### First section\n\n"
        "No JSON block here.\n\n"
        "### Second section\n\n"
        "```json\n"
        '{"source": "recorded_ai_output"}\n'
        "```\n"
    )
    with pytest.raises(ValueError):
        _load_recorded_output(document, "### First section")
    assert _load_recorded_output(document, "### Second section") == {
        "source": "recorded_ai_output"
    }
