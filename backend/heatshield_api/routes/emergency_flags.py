# This file shows and closes emergency-language flags on support requests (US10c).
# Flags are raised by the request routes; staff close them here as escalated
# (simulated: nothing is contacted) or dismissed, with a note. Closing writes only
# the flag and an audit entry without the note, so the request does not change.

from flask import Blueprint, g, jsonify, request

from backend.timestamps import utc_now

from ..auth import require_permission
from ..db import get_session, transaction
from ..models import EmergencyFlag
from ..services.audit_service import record_audit_event
from ..services.emergency_service import OUTCOMES, flag_history, flag_response
from ..request_values import choices_message
from ..services.request_service import find_request
from ..validation import unicode_text_problem
from .responses import error_response
from .validation import parse_path_id

emergency_flags_bp = Blueprint("emergency_flags", __name__)


@emergency_flags_bp.after_request
def prevent_cached_flag_responses(response):
    # Flag history and close responses can carry staff notes, so they follow the
    # private no-store policy of request detail and duplicate review, including
    # validation errors and authentication failures.
    response.headers["Cache-Control"] = "no-store"
    return response


def request_not_found():
    return error_response("Support request not found.", None, 404, "request_not_found")


CLOSE_FIELDS = ("outcome", "note", "expected_request_updated_at")
MAX_NOTE_LENGTH = 500


def validate_close(data):
    """Return (clean values, problems) for a close request body."""
    problems = {
        field: "This field is not accepted."
        for field in data
        if field not in CLOSE_FIELDS
    }
    for field in CLOSE_FIELDS:
        if field not in data:
            problems[field] = "This field is required."

    outcome = data.get("outcome")
    if "outcome" in data and outcome not in OUTCOMES:
        problems["outcome"] = choices_message(OUTCOMES)

    note = data.get("note")
    if "note" in data:
        if not isinstance(note, str):
            problems["note"] = "Must be text."
        elif problem := unicode_text_problem(note):
            problems["note"] = problem
        else:
            note = note.strip()
            if not note:
                problems["note"] = "Must not be blank."
            elif len(note) > MAX_NOTE_LENGTH:
                problems["note"] = f"Must be at most {MAX_NOTE_LENGTH} characters."

    expected = data.get("expected_request_updated_at")
    if "expected_request_updated_at" in data and (
        not isinstance(expected, str) or not expected.strip()
    ):
        problems["expected_request_updated_at"] = (
            "Send the updated_at of the request as you last read it."
        )
    return {"outcome": outcome, "note": note, "expected": expected}, problems


@emergency_flags_bp.get("/api/requests/<request_id>/emergency-flags")
@require_permission("requests:read")
def list_emergency_flags(request_id):
    if parse_path_id(request_id) is None:
        return error_response(
            "Request ID must be a positive integer in the supported range."
        )
    session = get_session()
    with transaction(session, write=False):
        support_request = find_request(session, request_id)
        if support_request is None:
            return request_not_found()
        results = flag_history(session, support_request.id)
    return jsonify({"count": len(results), "results": results})


@emergency_flags_bp.post("/api/emergency-flags/<flag_id>/close")
@require_permission("requests:write")
def close_emergency_flag(flag_id):
    parsed_id = parse_path_id(flag_id)
    if parsed_id is None:
        return error_response(
            "Flag ID must be a positive integer in the supported range."
        )
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return error_response("Request body must be a JSON object.")
    clean, problems = validate_close(data)
    if problems:
        return error_response("Some fields are missing or invalid.", problems)

    session = get_session()
    with transaction(session, write=True):
        flag = session.get(EmergencyFlag, parsed_id, populate_existing=True)
        if flag is None:
            return error_response(
                "Emergency flag not found.", None, 404, "flag_not_found"
            )
        support_request = find_request(session, str(flag.request_id))
        if support_request is None:
            return request_not_found()
        if flag.status != "open":
            return error_response(
                "This emergency flag has already been closed.",
                status=409,
                code="flag_not_open",
            )
        if support_request.updated_at != clean["expected"]:
            return error_response(
                "The support request changed after you opened it. "
                "Reload it and read the current description before closing the flag.",
                status=409,
                code="request_changed",
            )
        flag.status = clean["outcome"]
        flag.closed_by = g.staff_user_id
        flag.closed_at = utc_now()
        # The decision covers the description as it is now, not as it was raised.
        flag.closed_for_revision = support_request.description_revision
        flag.note = clean["note"]
        session.flush()
        record_audit_event(
            session,
            action="emergency_flag.closed",
            entity_type="emergency_flag",
            entity_id=flag.id,
            before={"status": "open"},
            after={"request_id": support_request.id, "status": flag.status},
        )
        return jsonify(flag_response(flag, with_note=True))
