# This file returns AI suggestions to authorised staff for review (US08a).
# A suggestion is a recommendation only: this route never writes to the database.
# The AI receives the stored description, category, area and town, never the
# resident's name or phone number. Emails and phone numbers typed into the
# description are removed first, but names or addresses typed there are not.
# Storing suggestions and staff approval come later (US08b).

from flask import Blueprint, current_app, jsonify, request

from ..auth import require_permission
from ..db import get_session, transaction
from ..services.ai_suggestion_service import (
    NOTICE,
    AiUnavailableError,
    InvalidAiResponseError,
    RecordedOutputAdapter,
    build_ai_input,
    generate_suggestion,
)
from .requests import error_response, find_request, request_not_found
from .validation import is_valid_id

ai_suggestions_bp = Blueprint("ai_suggestions", __name__)

ACCEPTED_FIELDS = ("request_id",)


def validate_body(data):
    """Return (request_id, problems) for a suggestion request body.

    Only the request ID is accepted. The AI input always comes from the stored
    request, so a client cannot send its own text to the AI through this route.
    """
    problems = {}
    for field in data:
        if field not in ACCEPTED_FIELDS:
            problems[field] = "This field is not accepted."

    request_id = data.get("request_id")
    if not is_valid_id(request_id):
        problems["request_id"] = "Must be a positive whole number."

    return request_id, problems


@ai_suggestions_bp.post("/api/ai/suggestions")
@require_permission("requests:read")
def create_ai_suggestion():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return error_response("Request body must be a JSON object.")

    request_id, problems = validate_body(data)
    if problems:
        return error_response("Some fields are missing or invalid.", problems)

    # Read only: the support request is never changed by an AI suggestion.
    session = get_session()
    with transaction(session, write=False):
        row = find_request(session, str(request_id))
        if row is None:
            return request_not_found()
        if not row.description:
            return error_response(
                "This support request has no description for the AI to read. "
                "Add a description or manage the request manually.",
                status=409,
                code="request_description_missing",
            )
        ai_input = build_ai_input(row)

    # The database snapshot is released before the AI is called, so a slow AI
    # service cannot block other staff from saving bookings or requests.
    adapter = current_app.config.get("AI_ADAPTER") or RecordedOutputAdapter()
    try:
        suggestion = generate_suggestion(adapter, ai_input)
    except AiUnavailableError:
        return error_response(
            "AI suggestions are unavailable. Continue to manage this request manually.",
            status=503,
            code="ai_unavailable",
        )
    except InvalidAiResponseError as error:
        return error_response(
            "The AI response was not valid and has been discarded. "
            "Continue to manage this request manually.",
            error.problems,
            status=502,
            code="ai_invalid_response",
        )

    return jsonify({
        "request_id": request_id,
        "status": "proposed",
        "notice": NOTICE,
        "suggestion": suggestion,
    })
