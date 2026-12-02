"""Approved fields and values shared by audit recording and the read-only viewer."""

from datetime import datetime, timezone

from .validation import MAX_RECORD_ID, is_valid_id, valid_opening_hours


# Define the supported actions and fields for each record type.
# Unknown actions and fields must be rejected.
AUDIT_ACTIONS = {
    "booking.created": (
        "booking",
        {"request_id", "centre_id", "status", "needs_reassignment"},
    ),
    "booking.cancelled": (
        "booking",
        {"status", "needs_reassignment"},
    ),
    "booking.reassigned": (
        "booking",
        {"centre_id", "needs_reassignment"},
    ),
    "booking.reassignment_required": (
        "booking",
        {"centre_id", "needs_reassignment"},
    ),
    "booking.reassignment_cleared": (
        "booking",
        {"centre_id", "needs_reassignment"},
    ),
    "centre.created": (
        "cooling_centre",
        {"capacity", "opening_hours", "is_open", "changed_fields"},
    ),
    "centre.updated": (
        "cooling_centre",
        {"capacity", "opening_hours", "changed_fields"},
    ),
    "centre.reopened": ("cooling_centre", {"is_open"}),
    "centre.archived": ("cooling_centre", {"deleted_at"}),
    "centre.closed": (
        "cooling_centre",
        {"is_open"},
    ),
    "request.status_changed": (
        "support_request",
        {"status"},
    ),
    "request.updated": (
        "support_request",
        {"category", "priority", "changed_fields"},
    ),
    "request.deleted": (
        "support_request",
        {"deleted_at"},
    ),
    "duplicate.reviewed": (
        "duplicate_review",
        {"request_id_low", "request_id_high", "decision"},
    ),
    "suggestion.approved": (
        "ai_suggestion",
        {"status", "booking_id"},
    ),
    "suggestion.rejected": (
        "ai_suggestion",
        {"status"},
    ),
    "suggestion.edited": (
        "ai_suggestion",
        {"status", "category", "priority", "centre_id"},
    ),
    # US10c: the staff note is never audited, only the outcome.
    "emergency_flag.closed": (
        "emergency_flag",
        {"status", "request_id"},
    ),
}


# Each pair lists the approved before and after statuses for the action.
_REQUEST_STATUSES = {"open", "in_progress", "resolved", "cancelled"}
_STATUS_VALUES = {
    "booking.created": (set(), {"active"}),
    "booking.cancelled": ({"active"}, {"cancelled"}),
    "request.status_changed": (_REQUEST_STATUSES, _REQUEST_STATUSES),
    "suggestion.approved": ({"pending"}, {"approved"}),
    "suggestion.rejected": ({"pending"}, {"rejected"}),
    "suggestion.edited": ({"pending"}, {"pending"}),
    "emergency_flag.closed": ({"open"}, {"escalated", "dismissed"}),
}

CREATION_ACTIONS = {"booking.created", "duplicate.reviewed", "centre.created"}
_BOOKING_FLAG_ACTIONS = (
    "booking.reassignment_required",
    "booking.reassignment_cleared",
)
# These actions each permit one boolean field. None leaves that side
# unconstrained (the boolean type is always checked).
_BOOLEAN_VALUES = {
    "booking.created": (None, False),
    "booking.cancelled": (None, False),
    "booking.reassigned": (None, False),
    "booking.reassignment_required": (False, True),
    "booking.reassignment_cleared": (True, False),
    "centre.created": (None, True),
    "centre.closed": (True, False),
    "centre.reopened": (False, True),
}

ALLOWED_CATEGORIES = {
    "cooling_space",
    "welfare_visit",
    "practical_assistance",
}

ALLOWED_PRIORITIES = {
    "low",
    "medium",
    "high",
    "urgent",
}

ID_FIELDS = {
    "request_id",
    "request_id_low",
    "request_id_high",
    "centre_id",
    "booking_id",
}

BOOLEAN_FIELDS = {
    "is_open",
    "needs_reassignment",
}


# We can record that these fields changed.
# Their actual values must never appear in the audit.
PRIVATE_REQUEST_FIELDS = {
    "resident_name",
    "phone_number",
    "town_city",
    "area",
    "description",
    "postcode",
    "latitude",
    "longitude",
}


PRIVATE_CENTRE_FIELDS = {
    "name",
    "area",
    "address",
    "postcode",
    "latitude",
    "longitude",
    "location_source",
}


def inconsistent_fields(action, before, after) -> set[str]:
    """Identify contradictory relationships only when both operands were recorded."""
    if (
        action == "duplicate.reviewed"
        and {"request_id_low", "request_id_high"} <= after.keys()
    ):
        if after["request_id_low"] >= after["request_id_high"]:
            return {"request_id_low", "request_id_high"}
    if "centre_id" in before and "centre_id" in after:
        moved = before["centre_id"] != after["centre_id"]
        if (action in _BOOKING_FLAG_ACTIONS and moved) or (
            action == "booking.reassigned" and not moved
        ):
            return {"centre_id"}
    if (
        action == "request.status_changed"
        and "status" in before
        and before["status"] == after.get("status")
    ):
        return {"status"}
    if action == "centre.updated":
        return {
            key for key in before.keys() & after.keys() if before[key] == after[key]
        }
    return set()


def validate_audit_field(action: str, side: str, field: str, value: object) -> None:
    """Check that an audit field contains an approved value."""

    entity_type, allowed_fields = AUDIT_ACTIONS[action]
    if field not in allowed_fields:
        raise ValueError("Audit state contains an unapproved field.")
    if side == "before" and action in CREATION_ACTIONS:
        raise ValueError("A creation event must not have a before state.")

    if field in ID_FIELDS:
        if not is_valid_id(value):
            raise ValueError("Invalid audit record reference.")

    elif field in BOOLEAN_FIELDS:
        expected = _BOOLEAN_VALUES[action][0 if side == "before" else 1]
        if type(value) is not bool or (expected is not None and value is not expected):
            raise ValueError("Invalid audit boolean value.")

    elif field == "capacity":
        if type(value) is not int or not 0 <= value <= MAX_RECORD_ID:
            raise ValueError("Invalid centre capacity.")

    elif field == "opening_hours":
        if value is not None and not valid_opening_hours(value):
            raise ValueError("Invalid canonical opening hours.")

    elif field == "status":
        allowed = _STATUS_VALUES[action][0 if side == "before" else 1]

        if type(value) is not str or value not in allowed:
            raise ValueError("Invalid audit status value.")

    elif field == "category":
        if type(value) is not str or value not in ALLOWED_CATEGORIES:
            raise ValueError("Invalid audit category value.")

    elif field == "priority":
        if type(value) is not str or value not in ALLOWED_PRIORITIES:
            raise ValueError("Invalid audit priority value.")

    elif field == "deleted_at":
        # Null is the undeleted before-state. Only canonical UTC timestamps may
        # follow it, preventing arbitrary text or personal details in history.
        if (value is None) != (side == "before"):
            raise ValueError("Invalid deletion transition.")
        if value is not None:
            try:
                parsed = datetime.fromisoformat(value) if type(value) is str else None
                valid = (
                    parsed is not None
                    and parsed.tzinfo == timezone.utc
                    and parsed.isoformat(timespec="milliseconds").replace("+00:00", "Z")
                    == value
                )
            except ValueError:
                valid = False
            if not valid:
                raise ValueError("Invalid deletion timestamp.")

    elif field == "decision":
        if type(value) is not str or value not in {"accepted", "rejected"}:
            raise ValueError("Invalid duplicate review decision.")

    elif field == "changed_fields":
        # Store only approved names, not private values.
        if type(value) is not list or not value:
            raise ValueError("Invalid changed-fields list.")

        if not all(
            type(item) is str
            and item
            in (
                PRIVATE_CENTRE_FIELDS
                if entity_type == "cooling_centre"
                else PRIVATE_REQUEST_FIELDS
            )
            for item in value
        ):
            raise ValueError("Unapproved changed field.")

        if len(value) != len(set(value)):
            raise ValueError("Duplicate changed fields.")

    else:
        raise ValueError("Unapproved audit field.")


def validate_state_presence(
    action: str, before: dict | None, after: dict | None
) -> None:
    """Check which states may be absent and that a change was recorded."""
    # Every success event must have a resulting state.
    if after is None:
        raise ValueError("An audit event requires an after state.")

    # New bookings and immutable review decisions have no previous state.
    if action in CREATION_ACTIONS and before is not None:
        raise ValueError("A creation event must not have a before state.")

    # Most other actions must include the previous state.
    if (
        action
        not in {
            "booking.created",
            "duplicate.reviewed",
            "request.updated",
            "centre.created",
            "centre.updated",
        }
        and before is None
    ):
        raise ValueError("This audit event requires a before state.")

    # Never write an audit event when nothing changed.
    if before is not None and before == after:
        raise ValueError("An unchanged state must not be audited.")


def validate_action_result(action: str, before: dict | None, after: dict) -> None:
    """Check that an audit action matches the recorded change."""

    if inconsistent_fields(action, before or {}, after):
        raise ValueError("Inconsistent audit change.")

    # A newly created booking must be active.
    if action == "booking.created":
        required_fields = {
            "request_id",
            "centre_id",
            "status",
            "needs_reassignment",
        }

        if not required_fields.issubset(after):
            raise ValueError("A created booking must be active.")

    # Cancellation must move an active booking to cancelled.
    elif action == "booking.cancelled":
        if "status" not in before or "status" not in after:
            raise ValueError("Invalid booking cancellation audit.")

    # Reassignment must move to a different centre.
    # The reassignment flag must be cleared.
    elif action == "booking.reassigned":
        if (
            "centre_id" not in before
            or "centre_id" not in after
            or "needs_reassignment" not in after
        ):
            raise ValueError("Invalid booking reassignment audit.")

    # Closing and reopening change a flag at the same centre.
    elif action in _BOOKING_FLAG_ACTIONS:
        fields = {"centre_id", "needs_reassignment"}
        if before.keys() != fields or after.keys() != fields:
            raise ValueError("Invalid booking reassignment flag audit.")

    elif action == "centre.created":
        if (
            not {"capacity", "opening_hours", "is_open", "changed_fields"}.issubset(
                after
            )
            or "name" not in after["changed_fields"]
        ):
            raise ValueError(
                "A created centre must be open with approved initial values."
            )

    elif action == "centre.updated":
        # Metadata-only edits disclose names, without inventing an identical before-state.
        if before is None:
            if set(after) != {"changed_fields"}:
                raise ValueError("Metadata-only edits require changed field names.")
        elif set(before) != set(after) - {"changed_fields"}:
            raise ValueError("A centre update must describe changed approved values.")

    elif action in {"centre.reopened", "centre.closed"}:
        if "is_open" not in before or "is_open" not in after:
            raise ValueError("A centre opening or closure requires both states.")

    elif action in {"centre.archived", "request.deleted"}:
        if "deleted_at" not in before or "deleted_at" not in after:
            raise ValueError("A deletion or archival requires both states.")

    elif action == "request.status_changed":
        if "status" not in before or "status" not in after:
            raise ValueError("A request status change is required.")

    # A request update may contain safe fields or names
    # of private fields that changed.
    elif action == "request.updated":
        if before is None and "changed_fields" not in after:
            raise ValueError("Changed field names are required.")

    # A review records only a canonical request pair and its immutable decision.
    elif action == "duplicate.reviewed":
        if not {"request_id_low", "request_id_high", "decision"}.issubset(after):
            raise ValueError("Invalid duplicate review audit.")

    elif action in {"suggestion.approved", "suggestion.rejected", "suggestion.edited"}:
        if "status" not in before or "status" not in after:
            raise ValueError(
                "AI suggestion audit requires previous and resulting status."
            )
    # Closing an emergency flag must move it from open to an outcome.
    elif action == "emergency_flag.closed":
        if (
            set(before) != {"status"}
            or "status" not in after
            or "request_id" not in after
        ):
            raise ValueError("Invalid emergency flag closure audit.")
