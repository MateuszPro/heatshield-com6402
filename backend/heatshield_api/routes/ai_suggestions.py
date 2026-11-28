# This file creates and shows AI suggestions for staff review (US08a, US08b).
# A suggestion is a recommendation only. It is saved as "pending" so staff can
# review it, but saving it never changes the support request, its bookings or
# the audit history. Only one suggestion per request can be pending at a time.
# The AI receives the stored description, category, area and town, never the
# resident's name or phone number. Emails and phone numbers typed into the
# description are removed first, but names or addresses typed there are not.
# Only open or in-progress requests are sent to the AI, and a suggestion is
# saved only if the request did not change while the AI was working.
# Staff can then edit, approve or reject a pending suggestion (US08b part 2).
# Approval applies the agreed category and priority to the request, with its
# audit event, but never books a centre: staff book separately through the
# booking API, and a failed booking leaves the approval in place (PR #23).
# Each decision sends back the suggestion's edited_at as staff saw it, so a
# decision made on a version that someone has changed since is refused.
# A suggestion with safety flags is approved only after staff replace its
# support option and confirm the category and priority it applies (US10b).

import json

from flask import Blueprint, current_app, g, jsonify, request
from sqlalchemy import select

from ..auth import require_permission
from ..db import get_session, transaction
from ..models import AiSuggestion, Booking, SupportRequest
from ..services.ai_suggestion_service import (
    MAX_SUPPORT_OPTION_LENGTH,
    AiUnavailableError,
    InvalidAiResponseError,
    RecordedOutputAdapter,
    build_ai_input,
    generate_suggestion,
    redact_personal_data,
    safety_flags,
)
from ..services.audit_service import record_audit_event
from ..services.emergency_service import has_open_flag
from ..services.request_audit_service import record_request_changes
from .requests import (
    CATEGORIES, PRIORITIES, choices_message, emergency_review_required, error_response,
    find_request, newer_than, request_not_found, utc_now,
)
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
    """Return the API representation of a saved suggestion.

    Contact details are hidden from the AI's text when it is shown (US10b). New
    output with contact details is never saved, but a suggestion saved before
    that check may hold some; the stored text itself is kept, not rewritten.
    """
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
        "summary": redact_personal_data(row.summary),
        "category": row.category,
        "priority": row.priority,
        "reason": redact_personal_data(row.reason),
        "support_option": redact_personal_data(row.support_option),
        "missing_information": [
            redact_personal_data(item) for item in json.loads(row.missing_information)
        ],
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
        "safety_flags": flags_for(row),
    }


def flags_for(row):
    """Safety flags for the AI's saved text (US10b).

    Worked out each time, so no stored value can drift from the text it describes.
    """
    return safety_flags({
        "summary": row.summary,
        "reason": row.reason,
        "support_option": row.support_option,
        "missing_information": json.loads(row.missing_information),
    })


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


# --- Staff decisions (US08b part 2) ------------------------------------------

EDIT_FIELDS = ("category", "priority", "support_option")
VERSION_FIELD = "expected_edited_at"
SAFETY_REVIEW_FIELD = "safety_review"
SAFETY_REVIEW_KEYS = ("category", "priority")
MAX_REJECTION_REASON_LENGTH = 500


def json_object_body():
    """Return (body, error) for a request body that must be a JSON object."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return None, error_response("Request body must be a JSON object.")
    return data, None


def version_problems(data):
    """Check that the body says which version of the suggestion staff saw.

    The value is the suggestion's edited_at as staff read it: null if it had
    never been edited, otherwise the text exactly as returned.
    """
    if VERSION_FIELD not in data:
        return {VERSION_FIELD: (
            "Required: the suggestion's edited_at as you saw it (null if never edited)."
        )}
    if data[VERSION_FIELD] is not None and not isinstance(data[VERSION_FIELD], str):
        return {VERSION_FIELD: "Must be text or null."}
    return {}


def safety_review_problems(data):
    """Check the optional safety review: the category and priority staff confirm."""
    if SAFETY_REVIEW_FIELD not in data:
        return {}
    review = data[SAFETY_REVIEW_FIELD]
    if (
        not isinstance(review, dict)
        or set(review) != set(SAFETY_REVIEW_KEYS)
        or not all(isinstance(review[key], str) for key in SAFETY_REVIEW_KEYS)
    ):
        return {SAFETY_REVIEW_FIELD: (
            "Must be an object with exactly the category and priority approval will apply."
        )}
    return {}


def clean_text(value, max_length):
    """Return (trimmed_text, problem) for staff-written text."""
    if not isinstance(value, str):
        return None, "Must be text."
    text = value.strip()
    if not text:
        return None, "Must not be blank."
    if len(text) > max_length:
        return None, f"Must be at most {max_length} characters."
    return text, None


def validate_edit(data):
    """Return (changes, problems) for an edit; None clears a staff value."""
    changes, problems = {}, version_problems(data)
    if not any(field in data for field in EDIT_FIELDS):
        problems["body"] = "Supply at least one of: " + ", ".join(EDIT_FIELDS) + "."
    for field, value in data.items():
        if field == VERSION_FIELD:
            continue
        if field not in EDIT_FIELDS:
            problems[field] = "This field is not accepted."
        elif value is None:
            changes[field] = None
        elif field == "support_option":
            text, problem = clean_text(value, MAX_SUPPORT_OPTION_LENGTH)
            if problem:
                problems[field] = problem
            else:
                changes[field] = text
        else:
            choices = CATEGORIES if field == "category" else PRIORITIES
            if value not in choices:  # also rejects non-text values
                problems[field] = choices_message(choices)
            else:
                changes[field] = value
    return changes, problems


def effective(row, field):
    """The staff value where there is one, otherwise the AI's value."""
    staff_value = getattr(row, f"staff_{field}")
    return staff_value if staff_value is not None else getattr(row, field)


def same_text(first, second):
    """Equal apart from letter case and spacing."""
    return " ".join(first.split()).casefold() == " ".join(second.split()).casefold()


def copies_ai_support_option(row):
    """Whether the staff support option repeats the AI's, as stored or as shown.

    Older suggestions can hold contact details that are hidden when shown, so a
    copy of the shown text is refused as well as a copy of the stored text.
    """
    staff_text = row.staff_support_option
    return any(
        same_text(staff_text, ai_text)
        for ai_text in (row.support_option, redact_personal_data(row.support_option))
    )


def assessed_values(row):
    """Category and priority as staff would approve them now, for the audit log."""
    values = {"status": row.status}
    for field in ("category", "priority"):
        value = effective(row, field)
        if value is not None:  # a value that was not assessed is left out
            values[field] = value
    return values


def load_pending(session, suggestion_id, expected_edited_at):
    """Return (suggestion, request, error) inside the caller's write transaction.

    The suggestion must still be pending and must still be the version staff saw.
    """
    parsed_id = parse_path_id(suggestion_id)
    row = session.get(AiSuggestion, parsed_id, populate_existing=True) if parsed_id else None
    if row is None:
        return None, None, suggestion_not_found()
    support_request = find_request(session, str(row.request_id))
    if support_request is None:
        return None, None, request_not_found()
    if row.status != "pending":
        return None, None, error_response(
            "This AI suggestion has already been decided and cannot be changed.",
            status=409,
            code="suggestion_not_pending",
        )
    if row.edited_at != expected_edited_at:
        return None, None, error_response(
            "This AI suggestion was changed by someone else after you opened it. "
            "Reload it and check the current values.",
            status=409,
            code="suggestion_changed",
        )
    return row, support_request, None


@ai_suggestions_bp.patch("/api/ai/suggestions/<suggestion_id>")
@require_permission("requests:write")
def edit_ai_suggestion(suggestion_id):
    data, error = json_object_body()
    if error:
        return error
    changes, problems = validate_edit(data)
    if problems:
        return error_response("Some fields are missing or invalid.", problems)

    session = get_session()
    with transaction(session, write=True):
        row, _, error = load_pending(session, suggestion_id, data[VERSION_FIELD])
        if error:
            return error
        before = assessed_values(row)
        for field, value in changes.items():
            setattr(row, f"staff_{field}", value)
        row.edited_by = g.staff_user_id
        # Always later than the previous version, even within one millisecond,
        # because edited_at is the version that staff send back.
        row.edited_at = newer_than(row.edited_at or row.created_at)
        session.flush()
        # Free text written by staff is never copied into the audit log, so an
        # edit of the support option alone is kept only in edited_by/edited_at.
        after = assessed_values(row)
        if after != before:
            record_audit_event(
                session, action="suggestion.edited", entity_type="ai_suggestion",
                entity_id=row.id, before=before, after=after,
            )
        return jsonify(as_response(row))


@ai_suggestions_bp.post("/api/ai/suggestions/<suggestion_id>/approve")
@require_permission("requests:write")
def approve_ai_suggestion(suggestion_id):
    data, error = json_object_body()
    if error:
        return error
    # Approval never books, so a centre or any other field is refused.
    problems = {
        field: "This field is not accepted." for field in data
        if field not in (VERSION_FIELD, SAFETY_REVIEW_FIELD)
    }
    problems.update(version_problems(data))
    problems.update(safety_review_problems(data))
    if problems:
        return error_response(
            "Approval takes only expected_edited_at and safety_review. "
            "Book a centre separately through POST /api/bookings.",
            problems,
        )
    review = data.get(SAFETY_REVIEW_FIELD)

    session = get_session()
    with transaction(session, write=True):
        row, support_request, error = load_pending(session, suggestion_id, data[VERSION_FIELD])
        if error:
            return error
        # US10c: a person must review an open emergency flag before any approval.
        # Checked inside this write transaction, before the other approval rules,
        # as the most urgent problem.
        if has_open_flag(session, support_request.id):
            return emergency_review_required("approving an AI suggestion")
        approved = {field: effective(row, field) for field in ("category", "priority")}
        if None in approved.values():
            return error_response(
                "Set a category and a priority before approving this suggestion.",
                status=409,
                code="suggestion_not_ready",
            )
        # A flagged suggestion needs a staff safety review (US10b): staff write their
        # own support option, which must not be a copy of the AI's flagged text, and
        # confirm the category and priority that approval will apply. A different
        # text is not proof of safety; the gate records a staff decision.
        if flags_for(row):
            missing = {}
            if row.staff_support_option is None:
                missing["support_option"] = "Replace the AI's support option with your own."
            elif copies_ai_support_option(row):
                missing["support_option"] = (
                    "Write your own support option; a copy of the AI's flagged text "
                    "is not accepted."
                )
            if review is None:
                missing[SAFETY_REVIEW_FIELD] = (
                    "Confirm the category and priority that approval will apply."
                )
            if missing:
                return error_response(
                    "This AI suggestion has safety flags and needs a staff safety review "
                    "before approval.",
                    missing,
                    status=409,
                    code="suggestion_flagged",
                )
        # A safety review, when sent, must name exactly the values being applied.
        if review is not None and review != approved:
            return error_response(
                "The safety review does not match the category and priority that "
                "approval would apply. Reload the suggestion and review it again.",
                status=409,
                code="safety_review_mismatch",
            )
        # Checked in this order: a closed request also has a newer version, and
        # "not open" is the more useful message for staff.
        if support_request.status not in OPEN_STATUSES:
            return error_response(
                "Only open or in-progress support requests can be changed by an approval.",
                status=409,
                code="request_not_open",
            )
        if support_request.updated_at != row.request_updated_at:
            return error_response(
                "The support request changed after the AI assessed it. "
                "Ask for a new suggestion or update the request manually.",
                status=409,
                code="request_changed",
            )

        changes = {
            field: value for field, value in approved.items()
            if getattr(support_request, field) != value
        }
        # The same rule as PATCH /api/requests/{id}, under the same write lock.
        if changes.get("category", "cooling_space") != "cooling_space":
            active_booking = session.scalar(select(Booking.id).where(
                Booking.request_id == support_request.id, Booking.status == "active",
            ))
            if active_booking is not None:
                return error_response(
                    "Cancel the active booking before changing its request category.",
                    status=409,
                    code="active_booking_conflict",
                )

        if changes:
            before = {field: getattr(support_request, field) for field in changes}
            for field, value in changes.items():
                setattr(support_request, field, value)
            support_request.updated_at = newer_than(support_request.updated_at)
            session.flush()
            record_request_changes(
                session, support_request.id,
                before=before, after=dict(changes), changed_private_fields=[],
            )

        row.status = "approved"
        row.reviewed_by = g.staff_user_id
        row.reviewed_at = utc_now()
        session.flush()
        record_audit_event(
            session, action="suggestion.approved", entity_type="ai_suggestion",
            entity_id=row.id, before={"status": "pending"}, after={"status": "approved"},
        )
        return jsonify(as_response(row))


@ai_suggestions_bp.post("/api/ai/suggestions/<suggestion_id>/reject")
@require_permission("requests:write")
def reject_ai_suggestion(suggestion_id):
    data, error = json_object_body()
    if error:
        return error
    problems = {
        field: "This field is not accepted." for field in data
        if field not in ("reason", VERSION_FIELD)
    }
    problems.update(version_problems(data))
    reason, problem = clean_text(data.get("reason"), MAX_REJECTION_REASON_LENGTH)
    if problem:
        problems["reason"] = "A reason is required." if "reason" not in data else problem
    if problems:
        return error_response("Some fields are missing or invalid.", problems)

    session = get_session()
    with transaction(session, write=True):
        row, _, error = load_pending(session, suggestion_id, data[VERSION_FIELD])
        if error:
            return error
        # Rejection never changes the support request.
        row.status = "rejected"
        row.rejection_reason = reason
        row.reviewed_by = g.staff_user_id
        row.reviewed_at = utc_now()
        session.flush()
        record_audit_event(
            session, action="suggestion.rejected", entity_type="ai_suggestion",
            entity_id=row.id, before={"status": "pending"}, after={"status": "rejected"},
        )
        return jsonify(as_response(row))
