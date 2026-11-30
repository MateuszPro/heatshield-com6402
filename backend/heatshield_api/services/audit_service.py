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

from backend.audit_values import (
    AUDIT_ACTIONS,
    PRIVATE_CENTRE_FIELDS,
    PRIVATE_REQUEST_FIELDS,
    validate_action_result,
    validate_audit_field,
    validate_state_presence,
)
from backend.validation import is_valid_id

from ..models import AuditLog

__all__ = [
    "AUDIT_ACTIONS",
    "PRIVATE_CENTRE_FIELDS",
    "PRIVATE_REQUEST_FIELDS",
    "record_audit_event",
]


def _encode_state(state, action, side):
    """Validate approved state values and convert them to JSON."""

    if state is None:
        return None

    if type(state) is not dict or not state:
        raise ValueError("Audit state must be a non-empty dictionary.")

    for field, value in state.items():
        validate_audit_field(action, side, field, value)

    # Store JSON with a consistent field order.
    return json.dumps(
        state,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )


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

    expected_type, _ = event

    if entity_type != expected_type:
        raise ValueError("Audit action and record type do not match.")

    # IDs must fit the SQLite integer range.
    if not is_valid_id(entity_id):
        raise ValueError("Invalid audit record ID.")

    validate_state_presence(action, before, after)

    # First check that all stored values are permitted.
    before_json = _encode_state(before, action, "before")
    after_json = _encode_state(after, action, "after")

    # Then verify that the action describes the actual result.
    validate_action_result(action, before, after)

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
