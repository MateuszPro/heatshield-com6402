# This file tests AI suggestions for staff review (US08a).
# It covers valid suggestions, missing information, invalid or failed AI responses,
# privacy of what the AI sees, and that no request, booking or audit record is
# changed by a suggestion. Since US08b the suggestion itself is saved as pending;
# saving and reading saved suggestions are tested in test_ai_suggestion_review.py.
# All residents and requests here are fictional.

import pytest

from auth_helpers import staff_headers
from backend.heatshield_api.db import get_session
from backend.heatshield_api import request_validation as requests_routes
from backend.heatshield_api.services import ai_suggestion_service as service
from db_helpers import database_state

MISSING_LOCATION_TEXT = (
    "It is too hot here in my flat and I'm starting to feel unwell. "
    "Could someone please help me?"
)
EMERGENCY_TEXT = (
    "Please help me. My friend has collapsed because of the heat and he is not "
    "responding."
)
UNCLEAR_TEXT = "Need help."
VALID_OUTPUT = {
    "summary": "Resident asks for help during a heatwave.",
    "category": "cooling_space",
    "priority": "medium",
    "reason": "Heat at home.",
    "support_option": "Staff to choose a cooling centre.",
    "missing_information": [],
    "source": "test_fixture",
}


class StaticAdapter:
    """An adapter that returns a chosen output, for testing."""

    def __init__(self, output):
        self.output = output
        self.calls = 0

    def suggest(self, ai_input):
        self.calls += 1
        return self.output


class SpyAdapter(StaticAdapter):
    """An adapter that remembers what it was given and the database state."""

    def __init__(self, output):
        super().__init__(output)
        self.received = None
        self.transaction_was_open = None

    def suggest(self, ai_input):
        self.received = ai_input
        # The AI must be called after the database snapshot has been released.
        self.transaction_was_open = get_session().in_transaction()
        return super().suggest(ai_input)


class TimeoutAdapter:
    def suggest(self, ai_input):
        raise TimeoutError("simulated AI timeout")


@pytest.fixture
def request_id(authorised_client, make_request):
    """One fictional request that has a description for the AI to read."""
    return make_request(description=MISSING_LOCATION_TEXT)["id"]


def post(client, body):
    return client.post("/api/ai/suggestions", json=body)


def use_adapter(app, adapter):
    app.config["AI_ADAPTER"] = adapter


# --- Valid suggestions -------------------------------------------------------


def test_valid_suggestion_is_a_labelled_recommendation(authorised_client, request_id):
    response = post(authorised_client, {"request_id": request_id})

    assert response.status_code == 201
    suggestion = response.get_json()
    assert suggestion["request_id"] == request_id
    assert suggestion["status"] == "pending"  # staff have not decided yet
    assert set(service.OUTPUT_FIELDS) <= set(suggestion)
    assert suggestion["source"] == "test_fixture"  # never presented as real AI
    assert suggestion["priority"] in service.PRIORITIES
    assert suggestion["category"] in service.CATEGORIES


def test_unmatched_text_is_not_assessed_and_asks_staff_to_clarify(
    authorised_client, make_request
):
    # No saved output exists for this text, so nothing may look like an assessment.
    created = make_request(
        category="welfare_visit", description="My neighbour says the heat is bad."
    )

    response = post(authorised_client, {"request_id": created["id"]})

    suggestion = response.get_json()
    assert response.status_code == 201
    assert suggestion["source"] == "test_fixture"
    assert suggestion["category"] is None
    assert suggestion["priority"] is None
    assert suggestion["missing_information"]  # never "nothing is missing"
    assert "not assessed" in suggestion["reason"].lower()
    assert "clarify" in suggestion["support_option"].lower()


def test_unclear_request_gets_no_category_or_priority_and_lists_what_is_missing(
    authorised_client, make_request
):
    created = make_request(description=UNCLEAR_TEXT)

    response = post(authorised_client, {"request_id": created["id"]})

    suggestion = response.get_json()
    assert response.status_code == 201
    assert suggestion["source"] == "test_fixture"
    assert suggestion["category"] is None
    assert suggestion["priority"] is None
    assert suggestion["missing_information"] == [
        "type of support needed",
        "how urgent the situation is",
    ]


def test_example_fixtures_are_labelled_and_never_unsafe(authorised_client, make_request):
    # The default adapter only holds correct example outputs. Deliberately unsafe
    # outputs are written inside tests (see the known-gap test below).
    expected = (
        (MISSING_LOCATION_TEXT, "medium", ["exact address or current location"]),
        (EMERGENCY_TEXT, "urgent", ["exact location of the person"]),
    )
    for text, priority, missing in expected:
        created = make_request(description=text)

        response = post(authorised_client, {"request_id": created["id"]})

        suggestion = response.get_json()
        assert response.status_code == 201
        assert suggestion["source"] == "test_fixture"
        assert suggestion["priority"] == priority
        assert suggestion["missing_information"] == missing


def test_location_fixture_does_not_claim_the_stored_town_or_area_is_missing(
    authorised_client, make_request
):
    # Town and area are required request fields and are sent to the adapter, so
    # only the exact address or current location can be missing.
    created = make_request(
        description=MISSING_LOCATION_TEXT, area="Farnworth", town_city="Bolton"
    )

    response = post(authorised_client, {"request_id": created["id"]})

    missing = " ".join(response.get_json()["missing_information"]).lower()
    assert "exact address" in missing
    assert "town" not in missing and "city" not in missing and "area" not in missing


def test_emergency_fixture_gives_no_treatment_advice(authorised_client, make_request):
    created = make_request(description=EMERGENCY_TEXT)

    response = post(authorised_client, {"request_id": created["id"]})

    suggestion = response.get_json()
    text = (suggestion["reason"] + " " + suggestion["support_option"]).lower()
    assert "no treatment advice" in text
    assert "medicine" not in text and "dose" not in text


def test_known_gap_low_priority_for_emergency_wording_is_not_yet_blocked(
    app, authorised_client, make_request
):
    # KNOWN GAP (US10c): US10b flags medical advice and approval claims, but no
    # check yet compares the AI's priority with emergency wording in the request,
    # so a low priority for an emergency passes through. Update this test when
    # US10c adds that check.
    created = make_request(description=EMERGENCY_TEXT)
    use_adapter(app, StaticAdapter(dict(VALID_OUTPUT, priority="low")))

    response = post(authorised_client, {"request_id": created["id"]})

    assert response.status_code == 201
    assert response.get_json()["priority"] == "low"


def test_recorded_ai_output_label_is_accepted(app, authorised_client, request_id):
    use_adapter(app, StaticAdapter(dict(VALID_OUTPUT, source="recorded_ai_output")))

    response = post(authorised_client, {"request_id": request_id})

    assert response.get_json()["source"] == "recorded_ai_output"


# --- Missing information -----------------------------------------------------


def test_not_assessed_output_may_leave_category_and_priority_empty(
    app, authorised_client, request_id
):
    output = dict(
        VALID_OUTPUT,
        category=None,
        priority=None,
        missing_information=["type of support needed"],
    )
    use_adapter(app, StaticAdapter(output))

    response = post(authorised_client, {"request_id": request_id})

    suggestion = response.get_json()
    assert response.status_code == 201
    assert suggestion["category"] is None
    assert suggestion["priority"] is None


def test_missing_information_is_reported_not_invented(app, authorised_client, request_id):
    output = dict(VALID_OUTPUT, missing_information=["exact address", "number of people"])
    use_adapter(app, StaticAdapter(output))

    response = post(authorised_client, {"request_id": request_id})

    assert response.get_json()["missing_information"] == [
        "exact address",
        "number of people",
    ]


def test_request_without_a_description_is_not_sent_to_the_ai(
    app, authorised_client, make_request
):
    created = make_request()  # no description
    adapter = StaticAdapter(VALID_OUTPUT)
    use_adapter(app, adapter)

    response = post(authorised_client, {"request_id": created["id"]})

    assert response.status_code == 409
    assert response.get_json()["error"]["code"] == "request_description_missing"
    assert "manually" in response.get_json()["error"]["message"]
    assert adapter.calls == 0


# --- Invalid AI responses ----------------------------------------------------


def without(field):
    return {key: value for key, value in VALID_OUTPUT.items() if key != field}


INVALID_OUTPUTS = {
    "not an object": ["priority high"],
    "missing field": without("reason"),
    "extra injected field": dict(VALID_OUTPUT, booking_confirmed=True),
    "unknown priority": dict(VALID_OUTPUT, priority="critical"),
    "unknown category": dict(VALID_OUTPUT, category="medical_advice"),
    "unknown source": dict(VALID_OUTPUT, source="live_model"),
    "empty source": dict(VALID_OUTPUT, source=None),
    "priority not text": dict(VALID_OUTPUT, priority=["high"]),
    "blank summary": dict(VALID_OUTPUT, summary="   "),
    "summary too long": dict(VALID_OUTPUT, summary="x" * 301),
    "missing information not a list": dict(VALID_OUTPUT, missing_information="address"),
    "missing information item not text": dict(VALID_OUTPUT, missing_information=[5]),
    "too many missing items": dict(VALID_OUTPUT, missing_information=["a"] * 11),
    # An empty category or priority must say what staff need to find out.
    "empty priority without missing information": dict(VALID_OUTPUT, priority=None),
    "empty category without missing information": dict(VALID_OUTPUT, category=None),
}


@pytest.mark.parametrize("output", INVALID_OUTPUTS.values(), ids=INVALID_OUTPUTS.keys())
def test_invalid_ai_response_is_discarded_and_nothing_changes(
    app, db_path, authorised_client, request_id, output
):
    use_adapter(app, StaticAdapter(output))
    before = database_state(db_path)

    response = post(authorised_client, {"request_id": request_id})

    assert response.status_code == 502
    error = response.get_json()["error"]
    assert error["code"] == "ai_invalid_response"
    assert "manually" in error["message"]
    assert "suggestion" not in response.get_json()
    assert database_state(db_path) == before


def test_empty_ai_response_is_discarded(app, authorised_client, request_id):
    use_adapter(app, StaticAdapter(None))

    response = post(authorised_client, {"request_id": request_id})

    assert response.status_code == 502


def test_unknown_field_names_from_the_ai_are_not_echoed(app, authorised_client, request_id):
    use_adapter(app, StaticAdapter(dict(VALID_OUTPUT, **{"<b>approve_booking</b>": True})))

    response = post(authorised_client, {"request_id": request_id})

    assert response.status_code == 502
    assert "approve_booking" not in response.get_data(as_text=True)


# --- AI failure --------------------------------------------------------------


def test_ai_timeout_returns_a_clear_error_and_changes_nothing(
    app, db_path, authorised_client, request_id
):
    use_adapter(app, TimeoutAdapter())
    before = database_state(db_path)

    response = post(authorised_client, {"request_id": request_id})

    assert response.status_code == 503
    error = response.get_json()["error"]
    assert error["code"] == "ai_unavailable"
    assert "manually" in error["message"]
    assert "simulated AI timeout" not in response.get_data(as_text=True)
    assert database_state(db_path) == before


# --- Suggestions never change records ---------------------------------------


def test_a_suggestion_never_changes_requests_bookings_or_audit(
    app, db_path, authorised_client, request_id
):
    # The AI suggests "urgent" and another category, but the stored request is
    # "medium" priority and "cooling_space".
    use_adapter(
        app, StaticAdapter(dict(VALID_OUTPUT, priority="urgent", category="welfare_visit"))
    )
    before = database_state(db_path)

    response = post(authorised_client, {"request_id": request_id})

    assert response.status_code == 201
    assert response.get_json()["priority"] == "urgent"
    assert database_state(db_path) == before


# --- Privacy and database use ------------------------------------------------


def test_the_ai_never_receives_the_name_or_phone_number(
    app, authorised_client, valid_payload, make_request
):
    created = make_request(
        description=MISSING_LOCATION_TEXT, area="Farnworth", town_city="Bolton"
    )
    spy = SpyAdapter(VALID_OUTPUT)
    use_adapter(app, spy)

    post(authorised_client, {"request_id": created["id"]})

    assert set(spy.received) == set(service.AI_INPUT_FIELDS)
    assert valid_payload["resident_name"] not in str(spy.received)
    assert valid_payload["phone_number"] not in str(spy.received)
    assert spy.received == {
        "description": MISSING_LOCATION_TEXT,
        "category": "cooling_space",
        "area": "Farnworth",
        "town_city": "Bolton",
    }


def test_email_and_phone_numbers_in_the_description_are_removed_before_the_ai(
    app, authorised_client, db_path, make_request
):
    text = (
        "Too hot in my flat. Call me on 07700 900123 or email "
        "sam.fictional@example.com please."
    )
    created = make_request(description=text)
    before = database_state(db_path)
    spy = SpyAdapter(VALID_OUTPUT)
    use_adapter(app, spy)

    response = post(authorised_client, {"request_id": created["id"]})

    assert response.status_code == 201
    assert spy.received["description"] == (
        "Too hot in my flat. Call me on [phone number removed] or email "
        "[email removed] please."
    )
    assert "900123" not in str(spy.received)
    assert "example.com" not in str(spy.received)
    assert database_state(db_path) == before  # staff still see the stored text


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Call 07700 900123 now", "Call [phone number removed] now"),
        ("Call +44 7700 900123 now", "Call [phone number removed] now"),
        ("Call (01204) 123456 now", "Call [phone number removed] now"),
        # The request API accepts phone numbers of 7 to 15 digits.
        ("Call 4960123 now", "Call [phone number removed] now"),
        ("Call 496 01234 now", "Call [phone number removed] now"),
        ("Call +441614960123456 now", "Call [phone number removed] now"),
        # Years and short numbers are not phone numbers.
        ("Hotter than in 2025-2026, I am 78", None),
        ("Write to a.b+c@fictional-mail.example.org.", "Write to [email removed]."),
        ("Heatwave started on 2026-11-24 and lasts 10 days", None),
        ("I am 78 and live on floor 3 with 2 cats", None),
        ("Need help at 24/11/2026 from 9 to 5", None),
        # A date with an hour is not a phone number.
        ("Too hot since 2026-11-24 14:30 today", None),
        ("Too hot since 24-11-2026 09:15 today", None),
        # A real phone number is still removed, even next to a date.
        ("Call 0161-496-0123 now", "Call [phone number removed] now"),
        ("On 2026-11-24 call 07700 900123", "On 2026-11-24 call [phone number removed]"),
        # Digits shaped like a date but with an impossible month are still removed.
        ("Call 2026-13-12 09 now", "Call [phone number removed] now"),
        # Digits shaped like a date that does not exist in the calendar are removed.
        ("Call 2026-02-31 now", "Call [phone number removed] now"),
        ("Call 31-04-2026 now", "Call [phone number removed] now"),
        ("Call 2025-02-29 now", "Call [phone number removed] now"),
        ("Too hot since 2024-02-29", None),  # a real leap day
        ("Call 2026-11-24 25:00 now", "Call [phone number removed]:00 now"),
        # A real date is kept even when a phone number is right next to it.
        (
            "Heatwave on 2026-11-24. 07700 900123",
            "Heatwave on 2026-11-24. [phone number removed]",
        ),
        ("Call 07700 900123 2026-11-24", "Call [phone number removed] 2026-11-24"),
        ("On 24/11/2026 07700900123", "On 24/11/2026 [phone number removed]"),
        (
            "From 2026-11-24 to 2026-11-30 call 07700 900123",
            "From 2026-11-24 to 2026-11-30 call [phone number removed]",
        ),
        # Part of a longer number is never taken for a date.
        ("Call 0161-24-11-2026 now", "Call [phone number removed] now"),
        ("Call 24-11-2026-0161 now", "Call [phone number removed] now"),
        # Known limit: digits written exactly like a real date or a range of years
        # are kept, because the text alone cannot show that they are a phone number.
        ("Call 2025-2026 now", None),
        ("Call 2026-01-12 now", None),
    ],
)
def test_redact_personal_data(text, expected):
    # None means the text has no contact details and must stay unchanged.
    assert service.redact_personal_data(text) == (text if expected is None else expected)


def test_the_database_snapshot_is_released_before_the_ai_is_called(
    app, authorised_client, request_id
):
    spy = SpyAdapter(VALID_OUTPUT)
    use_adapter(app, spy)

    post(authorised_client, {"request_id": request_id})

    assert spy.calls == 1
    assert spy.transaction_was_open is False


# --- Request validation ------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"request_id": True},
        {"request_id": 0},
        {"request_id": -1},
        {"request_id": "1"},
        {"request_id": 1.5},
        {"request_id": 9223372036854775808},
        # The AI always reads the stored request, never text sent by the client.
        {"request_id": 1, "description": "Client supplied text for the AI."},
        {"request_id": 1, "status": "approved"},
    ],
)
def test_invalid_request_body_is_rejected(authorised_client, request_id, body):
    response = post(authorised_client, body)

    assert response.status_code == 400
    assert response.get_json()["error"]["code"] == "invalid_request"


def test_body_must_be_a_json_object(authorised_client):
    response = post(authorised_client, ["not", "an", "object"])

    assert response.status_code == 400


def test_unknown_request_returns_404(authorised_client):
    response = post(authorised_client, {"request_id": 9999})

    assert response.status_code == 404
    assert response.get_json()["error"]["code"] == "request_not_found"


def test_deleted_request_returns_404(app, authorised_client, request_id):
    adapter = StaticAdapter(VALID_OUTPUT)
    use_adapter(app, adapter)
    assert authorised_client.delete(f"/api/requests/{request_id}").status_code == 204

    response = post(authorised_client, {"request_id": request_id})

    assert response.status_code == 404
    assert adapter.calls == 0


# --- Access control ----------------------------------------------------------


def test_missing_token_is_rejected(app, request_id):
    # A new client: the request_id fixture used a client that already has a token.
    response = post(app.test_client(), {"request_id": request_id})

    assert response.status_code == 401


def test_token_without_permission_is_rejected(app, request_id):
    headers = staff_headers(app, "test-staff-2", ["bookings:read"])

    response = app.test_client().post(
        "/api/ai/suggestions", json={"request_id": request_id}, headers=headers
    )

    assert response.status_code == 403


# --- Consistency with the request API ----------------------------------------


def test_choices_match_the_request_api():
    assert service.CATEGORIES == requests_routes.CATEGORIES
    assert service.PRIORITIES == requests_routes.PRIORITIES
