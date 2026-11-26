# This file creates and shows AI suggestions for staff review (US08a, US08b).
# A suggestion is a recommendation only. It is saved as "pending" so staff can
# review it, but saving it never changes the support request, its bookings or
# the audit history. Only one suggestion per request can be pending at a time.
# The AI receives the stored description, category, area and town, never the
# resident's name or phone number. Emails and phone numbers typed into the
# description are removed first, but names or addresses typed there are not.
# Only open or in-progress requests are sent to the AI, and a suggestion is
# saved only if the request did not change while the AI was working.
# Staff editing, approval and rejection follow in US08b part 2.

import json

from flask import Blueprint, current_app, g, jsonify, request
from sqlalchemy import select

from ..auth import require_permission
from ..db import get_session, transaction
from ..models import AiSuggestion, SupportRequest
from ..services.ai_suggestion_service import (
    AiUnavailableError,
    InvalidAiResponseError,
    RecordedOutputAdapter,
    build_ai_input,
    generate_suggestion,
)
from .requests import choices_message, error_response, find_request, request_not_found, utc_now
from .validation import is_valid_id, parse_path_id

ai_suggestions_bp = Blueprint("ai_suggestions", __name__)

ACCEPTED_FIELDS = ("request_id",)
STATUSES = ("pending", "approved", "rejected")
# Only requests that still need help are sent to the AI.
OPEN_STATUSES = ("open", "in_progress")
LIST_PARAMETERS = ("request_id", "status")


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


def as_response(row):
    """Return the API representation of a saved suggestion."""
    staff = {
        "category": row.staff_category,
        "priority": row.staff_priority,
        "support_option": row.staff_support_option,
    }
    return {
        "id": row.id,
        "request_id": row.request_id,
        "status": row.status,
        "source": row.source,
        "summary": row.summary,
        "category": row.category,
        "priority": row.priority,
        "reason": row.reason,
        "support_option": row.support_option,
        "missing_information": json.loads(row.missing_information),
        # Null until staff edit something, so "not edited" is easy to see.
        "staff_values": staff if any(value is not None for value in staff.values()) else None,
        "created_at": row.created_at,
        "created_by": row.created_by,
        "edited_by": row.edited_by,
        "edited_at": row.edited_at,
        "reviewed_by": row.reviewed_by,
        "reviewed_at": row.reviewed_at,
        "rejection_reason": row.rejection_reason,
        "request_updated_at": row.request_updated_at,
    }


def find_pending(session, request_id):
    return session.scalar(select(AiSuggestion).where(
        AiSuggestion.request_id == request_id, AiSuggestion.status == "pending",
    ))


def already_pending(existing):
    return jsonify({"error": {
        "code": "suggestion_already_pending",
        "message": "This request already has a pending AI suggestion. "
                   "Review it before asking for another.",
        "existing_suggestion_id": existing.id,
    }}), 409


def request_changed():
    return error_response(
        "The support request changed while the AI was working, so the suggestion "
        "was discarded. Ask again for a suggestion on the current request.",
        status=409,
        code="request_changed",
    )


def suggestion_not_found():
    return error_response("AI suggestion not found.", None, 404, "suggestion_not_found")


@ai_suggestions_bp.post("/api/ai/suggestions")
@require_permission("requests:write")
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
        if row.status not in OPEN_STATUSES:
            return error_response(
                "Only open or in-progress support requests can get an AI suggestion.",
                status=409,
                code="request_not_open",
            )
        existing = find_pending(session, request_id)
        if existing is not None:
            return already_pending(existing)
        ai_input = build_ai_input(row)
        # The version the AI assesses: a plain string, not the ORM object,
        # because the object expires when this transaction ends.
        assessed_version = row.updated_at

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

    # Check again under the write lock (BEGIN IMMEDIATE), which no other writer
    # can enter: the request may have been deleted or changed, or another
    # suggestion saved, while the AI was running. A changed request includes a
    # status change, so a request closed during the call is caught here too.
    # The database index is a last safeguard against two pending suggestions.
    with transaction(session, write=True):
        current = find_request(session, str(request_id))
        if current is None:
            return request_not_found()
        if current.updated_at != assessed_version:
            return request_changed()
        existing = find_pending(session, request_id)
        if existing is not None:
            return already_pending(existing)
        saved = AiSuggestion(
            request_id=request_id,
            status="pending",
            source=suggestion["source"],
            summary=suggestion["summary"],
            category=suggestion["category"],
            priority=suggestion["priority"],
            reason=suggestion["reason"],
            support_option=suggestion["support_option"],
            missing_information=json.dumps(suggestion["missing_information"]),
            created_at=utc_now(),
            created_by=g.staff_user_id,
            request_updated_at=assessed_version,
        )
        session.add(saved)
        session.flush()
        body = as_response(saved)

    response = jsonify(body)
    response.status_code = 201
    response.headers["Location"] = f"/api/ai/suggestions/{body['id']}"
    return response


@ai_suggestions_bp.get("/api/ai/suggestions")
@require_permission("requests:read")
def list_ai_suggestions():
    problems = {}
    conditions = [SupportRequest.deleted_at.is_(None)]

    for name in request.args:
        if name not in LIST_PARAMETERS:
            problems[name] = "This parameter is not accepted."
        elif len(request.args.getlist(name)) > 1:
            problems[name] = "Supply this parameter only once."

    if "request_id" in request.args and "request_id" not in problems:
        request_id = parse_path_id(request.args["request_id"].strip())
        if request_id is None:
            problems["request_id"] = "Must be a positive whole number."
        else:
            conditions.append(AiSuggestion.request_id == request_id)

    if "status" in request.args and "status" not in problems:
        status = request.args["status"].strip()
        if status not in STATUSES:
            problems["status"] = choices_message(STATUSES)
        else:
            conditions.append(AiSuggestion.status == status)

    if problems:
        return error_response("Some search or filter parameters are invalid.", problems)

    session = get_session()
    with transaction(session, write=False):
        rows = session.scalars(
            select(AiSuggestion)
            .join(SupportRequest, AiSuggestion.request_id == SupportRequest.id)
            .where(*conditions)
            .order_by(AiSuggestion.id.desc())
        )
        results = [as_response(row) for row in rows]
    return jsonify({"count": len(results), "results": results})


@ai_suggestions_bp.get("/api/ai/suggestions/<suggestion_id>")
@require_permission("requests:read")
def get_ai_suggestion(suggestion_id):
    parsed_id = parse_path_id(suggestion_id)
    if parsed_id is None:
        return suggestion_not_found()

    session = get_session()
    with transaction(session, write=False):
        row = session.get(AiSuggestion, parsed_id)
        if row is None:
            return suggestion_not_found()
        # A suggestion of a deleted request is hidden with its request.
        if find_request(session, str(row.request_id)) is None:
            return request_not_found()
        return jsonify(as_response(row))
