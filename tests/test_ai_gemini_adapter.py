# Tests for the optional Gemini adapter (US13).
# No test calls the network: every HTTP call goes to a fake opener.

import io
import json
import socket
from urllib.error import HTTPError, URLError

import pytest

from backend.heatshield_api import create_app
from db_helpers import database_state
from backend.heatshield_api.services.ai_suggestion_service import (
    AiUnavailableError,
    InvalidAiResponseError,
    RecordedOutputAdapter,
)
from backend.heatshield_api.services.gemini_adapter import (
    DEFAULT_MODEL,
    GeminiAdapter,
    MAX_REPLY_BYTES,
    SOURCE_LIVE_AI,
    TIMEOUT_SECONDS,
    build_prompt,
)

AI_INPUT = {
    "description": "It is very hot in my flat and I feel dizzy.",
    "category": "cooling_space",
    "area": "Central",
    "town_city": "Bolton",
}

VALID_OUTPUT = {
    "summary": "Resident feels dizzy from the heat at home.",
    "category": "cooling_space",
    "priority": "high",
    "reason": "Heat at home with dizziness suggests a cooling space may help.",
    "support_option": "Staff to contact the resident and offer a cooling space.",
    "missing_information": [],
    "source": "test_fixture",  # the model cannot choose its own label
}


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class FakeOpener:
    """Records the request and returns a prepared body or raises an error."""

    def __init__(self, body=None, error=None):
        self.body = body
        self.error = error
        self.requests = []
        self.timeouts = []

    def __call__(self, request, timeout):
        self.requests.append(request)
        self.timeouts.append(timeout)
        if self.error is not None:
            raise self.error
        return FakeResponse(self.body)


def gemini_body(text):
    return json.dumps(
        {
            "candidates": [
                {"content": {"parts": [{"text": text}]}, "finishReason": "STOP"}
            ]
        }
    ).encode()


def adapter_with(opener):
    return GeminiAdapter(api_key="test-key-not-real", opener=opener)


def test_valid_reply_is_returned_with_the_live_source_label():
    opener = FakeOpener(gemini_body(json.dumps(VALID_OUTPUT)))

    result = adapter_with(opener).suggest(AI_INPUT)

    # The label always comes from the adapter, never from the model's text.
    assert result["source"] == SOURCE_LIVE_AI == "recorded_ai_output"
    assert {k: v for k, v in result.items() if k != "source"} == {
        k: v for k, v in VALID_OUTPUT.items() if k != "source"
    }


def test_request_sends_only_the_ai_input_and_the_key_in_a_header():
    opener = FakeOpener(gemini_body(json.dumps(VALID_OUTPUT)))

    adapter_with(opener).suggest(AI_INPUT)

    request = opener.requests[0]
    assert request.get_method() == "POST"
    assert request.full_url == (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{DEFAULT_MODEL}:generateContent"
    )
    # The key is sent in a header, never in the URL where logs could keep it.
    assert "test-key-not-real" not in request.full_url
    assert request.get_header("X-goog-api-key") == "test-key-not-real"
    body = json.loads(request.data)
    assert body["generationConfig"]["responseMimeType"] == "application/json"
    prompt = body["contents"][0]["parts"][0]["text"]
    assert prompt == build_prompt(AI_INPUT)
    for value in AI_INPUT.values():
        assert value in prompt
    assert opener.timeouts == [TIMEOUT_SECONDS]


def test_prompt_is_the_team_prompt_used_for_the_recorded_outputs():
    # Same wording as docs/ai-recorded-outputs.md, so live and recorded
    # outputs can be compared.
    prompt = build_prompt(AI_INPUT)
    assert prompt.startswith(
        "You are helping council staff triage fictional heatwave support "
        "requests. You only suggest; staff decide."
    )
    assert "Do not give medical or treatment advice. Do not invent facts." in prompt
    assert prompt.endswith(
        "Request:\n"
        f"description: {AI_INPUT['description']}\n"
        f"category: {AI_INPUT['category']}\n"
        f"area: {AI_INPUT['area']}\n"
        f"town_city: {AI_INPUT['town_city']}"
    )


@pytest.mark.parametrize(
    "error",
    [
        HTTPError("https://example.invalid", 429, "Too Many Requests", {}, None),
        HTTPError("https://example.invalid", 500, "Server Error", {}, None),
        URLError("no network"),
        socket.timeout("timed out"),
        TimeoutError("timed out"),
        ConnectionResetError("reset"),
    ],
)
def test_network_and_service_failures_mean_the_ai_is_unavailable(error):
    with pytest.raises(AiUnavailableError):
        adapter_with(FakeOpener(error=error)).suggest(AI_INPUT)


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        json.dumps({"candidates": []}).encode(),
        json.dumps({"promptFeedback": {"blockReason": "SAFETY"}}).encode(),
        json.dumps({"candidates": [{"content": {"parts": []}}]}).encode(),
        json.dumps({"candidates": [{"finishReason": "SAFETY"}]}).encode(),
        gemini_body("Sure! Here is the JSON you asked for."),
        gemini_body(json.dumps([VALID_OUTPUT])),
    ],
    ids=[
        "body-not-json",
        "no-candidates",
        "prompt-blocked",
        "no-parts",
        "no-content",
        "text-not-json",
        "json-not-an-object",
    ],
)
def test_unusable_replies_are_invalid_ai_responses(body):
    with pytest.raises(InvalidAiResponseError):
        adapter_with(FakeOpener(body)).suggest(AI_INPUT)


def test_a_reply_larger_than_the_limit_is_not_used():
    padded = json.dumps({**VALID_OUTPUT, "summary": "x" * MAX_REPLY_BYTES})
    with pytest.raises(InvalidAiResponseError):
        adapter_with(FakeOpener(gemini_body(padded))).suggest(AI_INPUT)


def test_a_missing_key_is_refused_when_the_adapter_is_built():
    with pytest.raises(ValueError):
        GeminiAdapter(api_key="  ")


def make_app(db_path, **settings):
    return create_app({"TESTING": True, "DATABASE": str(db_path), **settings})


def test_recorded_mode_is_the_default(monkeypatch, db_path):
    monkeypatch.delenv("HEATSHIELD_AI_MODE", raising=False)
    app = make_app(db_path)
    assert isinstance(app.config["AI_ADAPTER"], RecordedOutputAdapter)


def test_test_apps_ignore_a_gemini_mode_set_in_the_environment(monkeypatch, db_path):
    # A developer's .env must never make the test suite call the network.
    monkeypatch.setenv("HEATSHIELD_AI_MODE", "gemini")
    monkeypatch.setenv("HEATSHIELD_GEMINI_API_KEY", "test-key-not-real")
    app = make_app(db_path)
    assert isinstance(app.config["AI_ADAPTER"], RecordedOutputAdapter)


def test_gemini_mode_builds_the_gemini_adapter(monkeypatch, db_path):
    monkeypatch.setenv("HEATSHIELD_GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.setenv("HEATSHIELD_AI_LIVE_ACKNOWLEDGED", "fictional-data-only")
    monkeypatch.setenv("HEATSHIELD_GEMINI_MODEL", "gemini-test-model")
    app = make_app(db_path, AI_MODE="gemini")
    adapter = app.config["AI_ADAPTER"]
    assert isinstance(adapter, GeminiAdapter)
    assert adapter.model == "gemini-test-model"


@pytest.mark.parametrize(
    ("mode", "key", "model"),
    [
        ("gemini", None, ""),
        ("gemini", "", ""),
        ("chatgpt", "test-key-not-real", ""),
        ("gemini", "test-key-not-real", "../other-endpoint"),
    ],
    ids=["gemini-without-key", "gemini-with-blank-key", "unknown-mode", "bad-model"],
)
def test_bad_ai_settings_stop_the_app_from_starting(
    monkeypatch, db_path, mode, key, model
):
    monkeypatch.setenv("HEATSHIELD_GEMINI_MODEL", model)
    monkeypatch.setenv("HEATSHIELD_AI_LIVE_ACKNOWLEDGED", "fictional-data-only")
    if key is None:
        monkeypatch.delenv("HEATSHIELD_GEMINI_API_KEY", raising=False)
    else:
        monkeypatch.setenv("HEATSHIELD_GEMINI_API_KEY", key)
    with pytest.raises(RuntimeError):
        make_app(db_path, AI_MODE=mode)


def test_an_adapter_given_by_a_test_is_kept(db_path):
    adapter = RecordedOutputAdapter(fixtures={})
    app = make_app(db_path, AI_ADAPTER=adapter)
    assert app.config["AI_ADAPTER"] is adapter


# --- Through the API: live replies follow the same rules as recorded ones ---


def use_gemini(app, opener):
    app.config["AI_ADAPTER"] = adapter_with(opener)


def create_suggestion(client, request_id):
    return client.post("/api/ai/suggestions", json={"request_id": request_id})


def test_a_live_reply_is_saved_for_staff_review(app, authorised_client, make_request):
    request_id = make_request(
        description="Very hot flat, I feel dizzy. Call me on 07700 900123."
    )["id"]
    opener = FakeOpener(gemini_body(json.dumps(VALID_OUTPUT)))
    use_gemini(app, opener)

    response = create_suggestion(authorised_client, request_id)

    assert response.status_code == 201
    body = response.get_json()
    assert body["status"] == "pending"  # staff still decide
    assert body["source"] == "recorded_ai_output"
    assert body["summary"] == VALID_OUTPUT["summary"]
    # The phone number was removed before the text left the server.
    prompt = json.loads(opener.requests[0].data)["contents"][0]["parts"][0]["text"]
    assert "07700" not in prompt
    assert "[phone number removed]" in prompt


def test_a_live_reply_with_treatment_advice_is_flagged(
    app, authorised_client, make_request
):
    request_id = make_request(description=AI_INPUT["description"])["id"]
    unsafe = dict(
        VALID_OUTPUT, support_option="Tell the resident to take 2 paracetamol."
    )
    use_gemini(app, FakeOpener(gemini_body(json.dumps(unsafe))))

    body = create_suggestion(authorised_client, request_id).get_json()

    assert body["safety_flags"] == ["medical_advice"]


@pytest.mark.parametrize(
    ("opener", "status", "code"),
    [
        (FakeOpener(error=TimeoutError("timed out")), 503, "ai_unavailable"),
        (FakeOpener(gemini_body("not a suggestion")), 502, "ai_invalid_response"),
    ],
    ids=["timeout", "not-json"],
)
def test_live_failures_save_nothing_and_leave_staff_to_continue(
    app, authorised_client, make_request, db_path, opener, status, code
):
    request_id = make_request(description=AI_INPUT["description"])["id"]
    use_gemini(app, opener)
    before = database_state(db_path)

    response = create_suggestion(authorised_client, request_id)

    assert response.status_code == status
    assert response.get_json()["error"]["code"] == code
    assert database_state(db_path) == before


# --- Review of #66 (Jude): fictional data only, finish reason --------------


@pytest.mark.parametrize(
    "acknowledgement",
    [None, "", "yes", "fictional data only"],
    ids=["missing", "blank", "yes", "spaces"],
)
def test_live_mode_needs_the_fictional_data_acknowledgement(
    monkeypatch, db_path, acknowledgement
):
    # Live mode only starts when the person running it has written down that
    # the data is fictional; anything else stops the app before it serves.
    monkeypatch.setenv("HEATSHIELD_GEMINI_API_KEY", "test-key-not-real")
    if acknowledgement is None:
        monkeypatch.delenv("HEATSHIELD_AI_LIVE_ACKNOWLEDGED", raising=False)
    else:
        monkeypatch.setenv("HEATSHIELD_AI_LIVE_ACKNOWLEDGED", acknowledgement)
    with pytest.raises(RuntimeError, match="fictional data only"):
        make_app(db_path, AI_MODE="gemini")


def test_live_mode_warns_at_start_up(monkeypatch, db_path, caplog):
    monkeypatch.setenv("HEATSHIELD_GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.setenv("HEATSHIELD_AI_LIVE_ACKNOWLEDGED", "fictional-data-only")
    with caplog.at_level("WARNING"):
        make_app(db_path, AI_MODE="gemini")
    assert "Live AI mode" in caplog.text
    assert "test-key-not-real" not in caplog.text


@pytest.mark.parametrize(
    "postcode", ["BL1 1AA", "bl1 1aa", "M1 2AB", "SW1A 1AA", "BL11AA"]
)
def test_postcodes_typed_in_the_description_are_not_sent(postcode):
    opener = FakeOpener(gemini_body(json.dumps(VALID_OUTPUT)))
    ai_input = dict(AI_INPUT, description=f"Hot flat at {postcode}, please help.")

    adapter_with(opener).suggest(ai_input)

    prompt = json.loads(opener.requests[0].data)["contents"][0]["parts"][0]["text"]
    assert postcode not in prompt
    assert "Hot flat at [postcode removed], please help." in prompt


def test_text_that_is_not_a_postcode_is_kept():
    opener = FakeOpener(gemini_body(json.dumps(VALID_OUTPUT)))
    text = "Flat 12B on the 3rd floor, 2 people, since 10:30."
    adapter_with(opener).suggest(dict(AI_INPUT, description=text))
    prompt = json.loads(opener.requests[0].data)["contents"][0]["parts"][0]["text"]
    assert text in prompt


def reply_with_finish(reason, text):
    candidate = {"content": {"parts": [{"text": text}]}}
    if reason is not None:
        candidate["finishReason"] = reason
    return json.dumps({"candidates": [candidate]}).encode()


@pytest.mark.parametrize(
    ("reason", "text"),
    [
        ("MAX_TOKENS", json.dumps(VALID_OUTPUT)[:60]),  # cut off mid-way
        ("MAX_TOKENS", json.dumps(VALID_OUTPUT)),  # complete, but still cut off
        ("SAFETY", json.dumps(VALID_OUTPUT)),
        ("RECITATION", json.dumps(VALID_OUTPUT)),
        ("OTHER", json.dumps(VALID_OUTPUT)),
        (None, json.dumps(VALID_OUTPUT)),
    ],
    ids=["truncated", "max-tokens", "safety", "recitation", "other", "missing"],
)
def test_only_a_normally_finished_reply_is_used(reason, text):
    with pytest.raises(InvalidAiResponseError):
        adapter_with(FakeOpener(reply_with_finish(reason, text))).suggest(AI_INPUT)
