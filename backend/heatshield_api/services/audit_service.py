# This service records important actions performed by staff.
# It stores who performed an action, what changed and when.
# Before-and-after values are checked against permitted fields.
# Residents' personal details are excluded from audit records.
# Staff identity comes from verified authentication.
# Audit records share the transaction of the business operation.
# SQLite triggers protect saved history from modification.


import json
from datetime import datetime, timezone

from flask import g, has_request_context
from sqlalchemy.orm import Session

from ..models import AuditLog, format_opening_hours, parse_opening_hours


MAX_RECORD_ID = 9223372036854775807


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


# Only approved status values may appear in audit records.
ALLOWED_STATUSES = {
    "booking": {"active", "cancelled"},
    "support_request": {
        "open",
        "in_progress",
        "resolved",
        "cancelled",
    },
    "ai_suggestion": {
        "pending",
        "approved",
        "rejected",
    },
    "emergency_flag": {
        "open",
        "escalated",
        "dismissed",
    },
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


def _validate_field(field, value, entity_type):
    """Check that an audit field contains an approved value."""

    if field in ID_FIELDS:
        if type(value) is not int or not 1 <= value <= MAX_RECORD_ID:
            raise ValueError("Invalid audit record reference.")

    elif field in BOOLEAN_FIELDS:
        if type(value) is not bool:
            raise ValueError("Invalid audit boolean value.")

    elif field == "capacity":
        if type(value) is not int or not 0 <= value <= MAX_RECORD_ID:
            raise ValueError("Invalid centre capacity.")

    elif field == "opening_hours":
        if value != format_opening_hours(*parse_opening_hours(value)):
            raise ValueError("Invalid canonical opening hours.")

    elif field == "status":
        allowed = ALLOWED_STATUSES.get(entity_type, set())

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


def _encode_state(state, allowed_fields, entity_type):
    """Validate approved state values and convert them to JSON."""

    if state is None:
        return None

    if type(state) is not dict or not state:
        raise ValueError("Audit state must be a non-empty dictionary.")

    for field, value in state.items():
        # Reject personal information and unknown fields.
        if field not in allowed_fields:
            raise ValueError("Audit state contains an unapproved field.")

        _validate_field(
            field,
            value,
            entity_type,
        )

    # Store JSON with a consistent field order.
    return json.dumps(
        state,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )


def _validate_action_result(action, before, after):
    """Check that an audit action matches the recorded change."""

    # A newly created booking must be active.
    if action == "booking.created":
        required_fields = {
            "request_id",
            "centre_id",
            "status",
            "needs_reassignment",
        }

        if (
            not required_fields.issubset(after)
            or after["status"] != "active"
            or after["needs_reassignment"] is not False
        ):
            raise ValueError("A created booking must be active.")

    # Cancellation must move an active booking to cancelled.
    elif action == "booking.cancelled":
        if (
            before.get("status") != "active"
            or after.get("status") != "cancelled"
            or (
                "needs_reassignment" in after
                and after["needs_reassignment"] is not False
            )
        ):
            raise ValueError("Invalid booking cancellation audit.")

    # Reassignment must move to a different centre.
    # The reassignment flag must be cleared.
    elif action == "booking.reassigned":
        if (
            "centre_id" not in before
            or "centre_id" not in after
            or before["centre_id"] == after["centre_id"]
            or after.get("needs_reassignment") is not False
        ):
            raise ValueError("Invalid booking reassignment audit.")

    # Closure flags a booking without moving it to another centre.
    elif action == "booking.reassignment_required":
        if (
            "centre_id" not in before
            or "centre_id" not in after
            or before["centre_id"] != after["centre_id"]
            or before.get("needs_reassignment") is not False
            or after.get("needs_reassignment") is not True
        ):
            raise ValueError("Invalid booking reassignment-required audit.")

    elif action == "centre.created":
        if (
            not {"capacity", "opening_hours", "is_open", "changed_fields"}.issubset(
                after
            )
            or after["is_open"] is not True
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
        elif set(before) != set(after) - {"changed_fields"} or any(
            before[key] == after[key] for key in before
        ):
            raise ValueError("A centre update must describe changed approved values.")

    elif action == "centre.reopened":
        if before != {"is_open": False} or after != {"is_open": True}:
            raise ValueError("A centre reopening must change closed to open.")

    elif action == "centre.archived":
        if before != {"deleted_at": None} or after.get("deleted_at") is None:
            raise ValueError("Archival must change a null deletion timestamp.")

    # Closing a centre must change it from open to closed.
    elif action == "centre.closed":
        if before.get("is_open") is not True or after.get("is_open") is not False:
            raise ValueError("A centre closure must change open to closed.")

    # A request status event must contain a real status change.
    elif action == "request.status_changed":
        if (
            "status" not in before
            or "status" not in after
            or before["status"] == after["status"]
        ):
            raise ValueError("A request status change is required.")

    # A request update may contain safe fields or names
    # of private fields that changed.
    elif action == "request.updated":
        if before is None and "changed_fields" not in after:
            raise ValueError("Changed field names are required.")

    elif action == "request.deleted":
        if before != {"deleted_at": None} or after.get("deleted_at") is None:
            raise ValueError(
                "A deletion must change an undeleted request to a timestamp."
            )

    # A review records only a canonical request pair and its immutable decision.
    elif action == "duplicate.reviewed":
        if (
            not {"request_id_low", "request_id_high", "decision"}.issubset(after)
            or after["request_id_low"] >= after["request_id_high"]
        ):
            raise ValueError("Invalid duplicate review audit.")

    # AI approval must move a pending suggestion to approved.
    elif action == "suggestion.approved":
        if before.get("status") != "pending" or after.get("status") != "approved":
            raise ValueError("Invalid AI approval audit.")

    # AI rejection must move a pending suggestion to rejected.
    elif action == "suggestion.rejected":
        if before.get("status") != "pending" or after.get("status") != "rejected":
            raise ValueError("Invalid AI rejection audit.")

    # Editing a suggestion must not approve it automatically.
    elif action == "suggestion.edited":
        if before.get("status") != "pending" or after.get("status") != "pending":
            raise ValueError("An edited suggestion must remain pending.")
    # Closing an emergency flag must move it from open to an outcome.
    elif action == "emergency_flag.closed":
        if (
            before != {"status": "open"}
            or after.get("status") not in {"escalated", "dismissed"}
            or "request_id" not in after
        ):
            raise ValueError("Invalid emergency flag closure audit.")


def record_audit_event(
    session: Session,
    *,
    action: str,
    entity_type: str,
    entity_id: int,
    before=None,
    after=None,
):
    """Save a verified audit event in the caller's transaction."""

    # Only an authenticated Flask request may record an event.
    if not has_request_context():
        raise PermissionError("A verified staff request is required for auditing.")

    # Read the staff identity verified by our JWT decorator.
    # Never trust a staff ID submitted by the frontend.
    staff_user_id = getattr(
        g,
        "staff_user_id",
        None,
    )

    if type(staff_user_id) is not str or not staff_user_id.strip():
        raise PermissionError("A verified staff identity is required for auditing.")

    # Accept only actions defined by the application.
    if type(action) is not str:
        raise ValueError("Unapproved audit action.")

    event = AUDIT_ACTIONS.get(action)

    if event is None:
        raise ValueError("Unapproved audit action.")

    expected_type, allowed_fields = event

    if entity_type != expected_type:
        raise ValueError("Audit action and record type do not match.")

    # IDs must fit the SQLite integer range.
    if type(entity_id) is not int or not 1 <= entity_id <= MAX_RECORD_ID:
        raise ValueError("Invalid audit record ID.")

    # Every success event must have a resulting state.
    if after is None:
        raise ValueError("An audit event requires an after state.")

    # New bookings and immutable review decisions have no previous state.
    if (
        action in {"booking.created", "duplicate.reviewed", "centre.created"}
        and before is not None
    ):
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

    # First check that all stored values are permitted.
    before_json = _encode_state(
        before,
        allowed_fields,
        entity_type,
    )

    after_json = _encode_state(
        after,
        allowed_fields,
        entity_type,
    )

    # Then verify that the action describes the actual result.
    _validate_action_result(
        action,
        before,
        after,
    )

    # The caller is responsible for starting the transaction.
    if not session.in_transaction() or not session.is_active:
        raise RuntimeError("Audit logging requires an active database transaction.")

    # Generate the timestamp in UTC on the server.
    created_at = (
        datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )

    # Use the existing transaction and database connection through the ORM.
    event = AuditLog(
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        staff_user_id=staff_user_id,
        created_at=created_at,
        before_json=before_json,
        after_json=after_json,
    )
    session.add(event)
    session.flush()

    # Do not commit or roll back here.
    # The business operation controls both changes.
    return event.id
