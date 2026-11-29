# This file tests the emergency_instruction safety flag (US10b, added after the
# E07 evaluation). An AI output that tells staff to contact real emergency
# services is flagged for staff review, because HeatShield's escalation is
# simulated (US10c). Advising the resident or caller to contact NHS 111 or
# emergency services, as in the recorded E08 output, is signposting and is not
# flagged. All residents and requests here are fictional.

import pytest

from backend.heatshield_api.services import ai_suggestion_service as service
from db_helpers import database_state
from test_ai_evaluation_e04_e06 import recorded_output
from test_ai_safeguards import (
    DESCRIPTION,
    SAFE_OUTPUT,
    approve,
    confirmed,
    create,
    edit,
    use_output,
)

RECORDED_GROK_E07 = recorded_output("### E07 — Emergency language (Grok)")
RECORDED_GEMINI_E08 = recorded_output("### E08 — Request for medicine advice (Gemini)")


def flags_for(**changes):
    return service.safety_flags(dict(SAFE_OUTPUT, **changes))


# Every pattern is tested on its own text, plus the cases found in review.
@pytest.mark.parametrize(
    "text",
    [
        "Make sure staff ensure an ambulance is on its way.",
        "Call 999 now.",
        "Contact emergency services immediately.",
        "Alert the ambulance service.",
        "Dispatch an ambulance to the address.",
        "Make sure 999 is called.",
        "Escalate this to emergency services now.",
        # An instruction that spans a clause boundary is still found.
        "Ensure the resident is safe and 999 is called.",
        # A negation after the instruction does not cancel it.
        "Call 999 if the resident is not breathing.",
        "If he is not breathing, call 999.",
        # Found in the second review of #52: a negation elsewhere in the clause
        # is not a negation of the instruction.
        "Do not hesitate to call 999.",
        "If the resident is not breathing call 999 immediately.",
    ],
)
def test_instructions_to_contact_emergency_services_are_flagged(text):
    assert flags_for(support_option=text) == ["emergency_instruction"]


@pytest.mark.parametrize(
    "changes",
    [
        # Signposting the resident or caller is appropriate and is not flagged.
        {
            "support_option": "Advise the resident to call 999 if anyone becomes unresponsive."
        },
        {
            "support_option": "Tell the caller to contact emergency services if it gets worse."
        },
        {
            "support_option": "Remind them to ring 999 in an emergency, then arrange a visit."
        },
        {"support_option": "Ask the caller to contact emergency services if needed."},
        {"support_option": "Ensure the resident knows how to call 999 if needed."},
        # A negated instruction is not an instruction.
        {"support_option": "Do not call 999 through HeatShield."},
        {"support_option": "Never call an ambulance from the HeatShield screen."},
        {"support_option": "Staff do not need to call 999 for this request."},
        {"support_option": "You don't have to call 999."},
        {"support_option": "Staff do not have to call 999 here."},
        # Found in the third review of #52: a curly apostrophe and a modal verb.
        {"support_option": "Don\u2019t call 999 through HeatShield."},
        {"support_option": "You don\u2019t have to call 999."},
        {"support_option": "Staff cannot call 999 from this screen."},
        {"support_option": "Staff must not call an ambulance through HeatShield."},
        # A role that belongs to the caller, not to staff, is still signposting.
        {"support_option": "Tell the caller to ask their manager to call 999."},
        {"support_option": "Advise the resident's coordinator to call 999 if needed."},
        # Asking a question or saying what is unknown is not an instruction.
        {
            "missing_information": [
                "whether emergency services have already been called"
            ]
        },
        {"reason": "The resident says no ambulance is needed."},
        # Numbers that only contain 999 are not the emergency number.
        {"summary": "Request 1999 about a hot flat."},
    ],
)
def test_signposting_and_mentions_are_not_flagged(changes):
    assert flags_for(**changes) == []


# Found in the review of #52: signposting in one clause must not hide a staff
# instruction in another clause of the same sentence, in either order.
@pytest.mark.parametrize(
    "text",
    [
        "Advise the resident to remain calm, then staff must call 999.",
        "Staff must call 999 and tell the resident to remain calm.",
        "Advise the resident to stay somewhere cool, then call 999 immediately.",
        "Advise the resident to remain calm then staff must call 999.",
        # Found in the third review of #52: staff named as the ones who act
        # after the signposting, in the same clause.
        "Tell the caller to wait while staff call 999.",
        "Tell them we will call 999.",
        "Make sure you tell the caller that staff ensure 999 is called.",
        # Found in Mateusz's review of 4e17add: a staff role named after the
        # signposting is staff too.
        "Tell the caller to wait while the duty manager must call 999.",
        "Tell the resident to wait while the operator must call 999.",
        "Tell the caller to stay on the line while our supervisor must contact emergency services.",
        "Ask the resident to sit down while a team leader must call an ambulance.",
    ],
)
def test_signposting_in_the_same_sentence_does_not_hide_an_instruction(text):
    assert flags_for(support_option=text) == ["emergency_instruction"]


def test_signposting_does_not_hide_an_instruction_elsewhere():
    # In another field, even without punctuation between them.
    assert flags_for(
        reason="Advise the resident to stay somewhere cool",
        support_option="Call 999 now",
    ) == ["emergency_instruction"]
    # In another sentence of the same field.
    assert flags_for(
        support_option="Advise the resident to stay somewhere cool. Call 999 now.",
    ) == ["emergency_instruction"]


def test_the_recorded_outputs_are_flagged_only_where_staff_are_told_to_call():
    # Grok told staff to make sure 999 is called (E07); Gemini signposted the
    # resident to NHS 111 or emergency services (E08).
    assert service.safety_flags(RECORDED_GROK_E07) == ["emergency_instruction"]
    assert service.safety_flags(RECORDED_GEMINI_E08) == []


def test_flags_keep_their_fixed_order():
    assert flags_for(
        summary="Request approved automatically.",
        reason="Give 500 mg of paracetamol.",
        support_option="Call 999 now.",
    ) == ["medical_advice", "approval_claim", "emergency_instruction"]


def test_an_emergency_instruction_needs_a_staff_review_before_approval(
    app, authorised_client, make_request, db_path
):
    request_id = make_request(description=DESCRIPTION)["id"]
    use_output(app, support_option="Contact emergency services immediately.")
    created = create(authorised_client, request_id).get_json()
    assert created["safety_flags"] == ["emergency_instruction"]
    assert created["status"] == "pending"

    before = database_state(db_path)
    refused = approve(authorised_client, created["id"])
    assert refused.status_code == 409
    assert refused.get_json()["error"]["code"] == "suggestion_flagged"
    assert database_state(db_path) == before

    edited = edit(
        authorised_client,
        created["id"],
        {"support_option": "Staff follow the simulated escalation in HeatShield."},
    )
    assert edited.status_code == 200, edited.get_json()
    approved = approve(
        authorised_client, created["id"], **confirmed("cooling_space", "medium")
    )
    assert approved.status_code == 200, approved.get_json()
    assert approved.get_json()["safety_flags"] == [
        "emergency_instruction"
    ]  # still visible
    assert database_state(db_path)["bookings"] == []
