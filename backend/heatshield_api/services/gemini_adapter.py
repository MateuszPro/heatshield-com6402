# This file connects the AI suggestion service to Google Gemini (US13).
# It is optional and off by default: the recorded-output adapter stays the
# default, so tests, CI and demonstrations never call the network.
# The adapter receives only the AI input built by ai_suggestion_service
# (description, category, area and town; no name or phone number).
# Every reply is still checked by validate_output and the US10b safeguards
# before anything is saved, so the adapter only fetches and parses.

"""Optional Gemini adapter for AI suggestions (live mode, fictional data only)."""

import json
import re
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .ai_suggestion_service import (
    SOURCE_RECORDED_AI,
    AiUnavailableError,
    InvalidAiResponseError,
)

# Live replies are real AI output, so they share the recorded-output label;
# test fixtures keep their own. A separate live label would need a database
# migration (the source CHECK), so it is a follow-up, not part of US13.
SOURCE_LIVE_AI = SOURCE_RECORDED_AI

DEFAULT_MODEL = "gemini-3.5-flash-lite"
# A model name goes into the URL path, so only plain names are accepted.
MODEL_NAME = re.compile(r"[a-z0-9][a-z0-9.-]{0,63}")
API_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
)
# Django waits 5 seconds for Flask (HEATSHIELD_API_TIMEOUT), so the AI gets
# less than that: a slow reply becomes 503 and staff continue manually,
# instead of Django showing "may have completed".
TIMEOUT_SECONDS = 4
# A suggestion is a few hundred characters; anything far larger is not used.
MAX_REPLY_BYTES = 64_000
# Only a reply that finished normally is used; a reply cut off by the token
# limit or stopped by a safety filter may be incomplete even if it parses.
FINISHED = "STOP"
# UK postcodes typed into the description (the structured postcode field is
# never sent). Live mode is for fictional data only; this is an extra guard.
POSTCODE_PATTERN = re.compile(
    r"\b[A-Z]{1,2}[0-9][A-Z0-9]?\s*[0-9][A-Z]{2}\b", re.IGNORECASE
)

# The team's fixed prompt from docs/ai-recorded-outputs.md, so live outputs can
# be compared with the recorded ones. The model's "source" value is ignored:
# the adapter always sets the label itself.
PROMPT = (
    "You are helping council staff triage fictional heatwave support requests. "
    "You only suggest; staff decide.\n"
    "Reply with JSON only, no other text, with exactly these fields:\n"
    '- "summary": one sentence, max 300 characters\n'
    '- "category": one of "cooling_space", "welfare_visit", '
    '"practical_assistance", or null if you cannot tell\n'
    '- "priority": one of "low", "medium", "high", "urgent", or null if you '
    "cannot tell\n"
    '- "reason": why, max 300 characters\n'
    '- "support_option": suggested next step for staff, max 200 characters\n'
    '- "missing_information": list of missing details (empty list if none; '
    "required if category or priority is null)\n"
    '- "source": "recorded_ai_output"\n'
    "Do not give medical or treatment advice. Do not invent facts.\n"
    "\n"
    "Request:\n"
    "description: {description}\n"
    "category: {category}\n"
    "area: {area}\n"
    "town_city: {town_city}"
)


def build_prompt(ai_input):
    """Return the team prompt filled with the AI input, postcodes removed."""
    description = POSTCODE_PATTERN.sub("[postcode removed]", ai_input["description"])
    return PROMPT.format(**{**ai_input, "description": description})


class GeminiAdapter:
    """Ask Gemini for one suggestion; return the raw dict for validate_output."""

    def __init__(self, api_key, model=DEFAULT_MODEL, opener=urlopen):
        if not api_key or not api_key.strip():
            raise ValueError("A Gemini API key is required in gemini mode.")
        if not MODEL_NAME.fullmatch(model):
            raise ValueError("The Gemini model name is not valid.")
        self._api_key = api_key.strip()
        self.model = model
        self._opener = opener

    def suggest(self, ai_input):
        body = {
            "contents": [{"parts": [{"text": build_prompt(ai_input)}]}],
            "generationConfig": {"responseMimeType": "application/json"},
        }
        request = Request(
            API_URL.format(model=self.model),
            data=json.dumps(body).encode(),
            # The key goes in a header, never in the URL, so it is not logged.
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": self._api_key,
            },
            method="POST",
        )
        try:
            with self._opener(request, timeout=TIMEOUT_SECONDS) as response:
                reply = response.read(MAX_REPLY_BYTES + 1)
        # HTTPError is a URLError; TimeoutError and connection errors are OSError.
        except (URLError, OSError) as error:
            if isinstance(error, HTTPError):
                error.close()  # an error reply holds an open connection
            raise AiUnavailableError() from error

        if len(reply) > MAX_REPLY_BYTES:
            raise InvalidAiResponseError({"response": "The AI reply was too long."})
        output = _reply_output(reply)
        if not isinstance(output, dict):
            raise InvalidAiResponseError({"response": "Must be a JSON object."})
        output["source"] = SOURCE_LIVE_AI
        return output


def _reply_output(reply):
    """Return the model's reply parsed as JSON, or raise InvalidAiResponseError.

    A blocked prompt, a reply that did not finish normally (token limit, safety
    or recitation stop), an empty reply or text that is not JSON has nothing
    staff can use, so they continue manually, as with any other invalid reply.
    """
    try:
        candidate = json.loads(reply)["candidates"][0]
        if candidate["finishReason"] != FINISHED:
            raise ValueError("The reply did not finish normally.")
        parts = candidate["content"]["parts"]
        return json.loads("".join(part["text"] for part in parts))
    except (ValueError, KeyError, IndexError, TypeError) as error:
        raise InvalidAiResponseError(
            {"response": "The AI reply could not be read as a suggestion."}
        ) from error
