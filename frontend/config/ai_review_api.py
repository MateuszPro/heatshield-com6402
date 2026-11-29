from django.utils.dateparse import parse_datetime

from .api import APIError, request_json
from .forms import CATEGORIES, PRIORITIES


class WriteConfirmationError(APIError):
    def __init__(self):
        super().__init__("write_confirmation_failed", "The updated state could not be confirmed.", 502)


def _invalid_response():
    return APIError("invalid_api_response", "The AI review API returned an invalid response.", 502)


def _suggestion(value, request_id, suggestion_id=None):
    if not isinstance(value, dict):
        raise _invalid_response()
    if (
        type(value.get("id")) is not int or value["id"] <= 0
        or type(value.get("request_id")) is not int or value["request_id"] != request_id
        or (suggestion_id is not None and value["id"] != suggestion_id)
        or value.get("status") not in ("pending", "approved", "rejected")
        or value.get("source") not in ("recorded_ai_output", "test_fixture")
        or "category" not in value or "priority" not in value
        or value.get("category") not in (None, *(key for key, _ in CATEGORIES))
        or value.get("priority") not in (None, *(key for key, _ in PRIORITIES))
        or not all(isinstance(value.get(key), str) and value[key].strip()
                   for key in ("summary", "reason", "support_option", "created_at"))
        or not isinstance(value.get("missing_information"), list)
        or not all(isinstance(item, str) and item.strip() for item in value["missing_information"])
        or "reviewed_by" not in value or type(value["reviewed_by"]) not in (str, int, type(None))
        or "reviewed_at" not in value or not isinstance(value["reviewed_at"], (str, type(None)))
        or "edited_by" not in value or type(value["edited_by"]) not in (str, int, type(None))
        or "edited_at" not in value or not isinstance(value["edited_at"], (str, type(None)))
        or "staff_values" not in value or not isinstance(value["staff_values"], (dict, type(None)))
        or "created_by" not in value or type(value["created_by"]) not in (str, int)
        or "request_updated_at" not in value or not isinstance(value["request_updated_at"], str)
        or "safety_flags" not in value or not isinstance(value["safety_flags"], list)
        or not all(flag in ("medical_advice", "approval_claim", "emergency_instruction")
                   for flag in value["safety_flags"])
    ):
        raise _invalid_response()
    staff = value["staff_values"]
    if staff is not None and (
        set(staff) != {"category", "priority", "support_option"}
        or staff.get("category") not in (None, *(key for key, _ in CATEGORIES))
        or staff.get("priority") not in (None, *(key for key, _ in PRIORITIES))
        or (staff.get("support_option") is not None and
            (not isinstance(staff["support_option"], str) or not staff["support_option"].strip()))
    ):
        raise _invalid_response()
    if "rejection_reason" in value and not isinstance(value["rejection_reason"], (str, type(None))):
        raise _invalid_response()
    try:
        if parse_datetime(value["created_at"]) is None or (
            value["reviewed_at"] and parse_datetime(value["reviewed_at"]) is None
        ) or (
            value["edited_at"] and parse_datetime(value["edited_at"]) is None
        ) or parse_datetime(value["request_updated_at"]) is None:
            raise _invalid_response()
    except ValueError as error:
        raise _invalid_response() from error
    return value


def fetch_suggestion(user, request_id, suggestion_id):
    payload = request_json(user, f"/api/ai/suggestions/{suggestion_id}")
    return _suggestion(payload, request_id, suggestion_id)


def fetch_suggestions(user, request_id):
    payload = request_json(
        user, "/api/ai/suggestions", params={"request_id": request_id}
    )
    if (not isinstance(payload, dict) or type(payload.get("count")) is not int
            or payload["count"] < 0 or not isinstance(payload.get("results"), list)
            or payload["count"] != len(payload["results"])):
        raise _invalid_response()
    suggestions = [_suggestion(item, request_id) for item in payload["results"]]
    if (len({item["id"] for item in suggestions}) != len(suggestions)
            or sum(item["status"] == "pending" for item in suggestions) > 1):
        raise _invalid_response()
    return suggestions


def fetch_pending_suggestion(user, request_id):
    return next((item for item in fetch_suggestions(user, request_id)
                 if item["status"] == "pending"), None)


def generate_suggestion(user, request_id):
    payload = request_json(
        user, "/api/ai/suggestions", method="POST", payload={"request_id": request_id}
    )
    suggestion = _suggestion(payload, request_id)
    if suggestion["status"] != "pending":
        raise _invalid_response()
    return suggestion


def edit_suggestion(user, request_id, suggestion_id, values):
    """PATCH the explicit staff changes and confirm them from an authoritative read."""
    changes = {
        key: value for key, value in values.items()
        if key in ("category", "priority", "support_option")
    }
    payload = request_json(
        user, f"/api/ai/suggestions/{suggestion_id}", method="PATCH", payload=values
    )
    try:
        updated = _suggestion(payload, request_id, suggestion_id)
        suggestion = fetch_suggestion(user, request_id, suggestion_id)
    except APIError as error:
        raise WriteConfirmationError() from error
    for item in (updated, suggestion):
        # Flask collapses an all-null staff_values object to null, so an
        # empty dict is the correct representation when every value is cleared.
        staff = item["staff_values"] or {}
        if (item["status"] != "pending"
                or any(staff.get(key) != value for key, value in changes.items())):
            raise WriteConfirmationError()
    return suggestion


def decide_suggestion(user, request_id, suggestion_id, action, values):
    request_json(
        user, f"/api/ai/suggestions/{suggestion_id}/{action}",
        method="POST", payload=values,
    )
    try:
        suggestion = fetch_suggestion(user, request_id, suggestion_id)
    except APIError as error:
        raise WriteConfirmationError() from error
    expected = "approved" if action == "approve" else "rejected"
    if suggestion["status"] != expected:
        raise WriteConfirmationError()
    return suggestion
