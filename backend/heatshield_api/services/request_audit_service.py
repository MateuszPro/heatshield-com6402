# This file records the permitted audit details for support-request edits.
# It receives safe values and private field names, never resident details.
# It uses the request update's connection without owning its transaction.

from .audit_service import record_audit_event


def record_request_changes(
    connection, request_id, *, before, after, changed_private_fields
):
    """Record status and other actual changes inside the caller's transaction."""
    if "status" in after:
        record_audit_event(
            connection,
            action="request.status_changed",
            entity_type="support_request",
            entity_id=request_id,
            before={"status": before["status"]},
            after={"status": after["status"]},
        )

    update_before = {
        field: before[field] for field in ("category", "priority") if field in after
    }
    update_after = {field: after[field] for field in update_before}
    if changed_private_fields:
        update_after["changed_fields"] = changed_private_fields

    if update_after:
        # Private-only edits have no permitted before-values to retain.
        record_audit_event(
            connection,
            action="request.updated",
            entity_type="support_request",
            entity_id=request_id,
            before=update_before or None,
            after=update_after,
        )
