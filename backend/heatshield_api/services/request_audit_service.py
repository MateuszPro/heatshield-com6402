
# This service prepares audit records for support-request changes.
# It records permitted status updates, field changes and deletion.
# Private resident information is excluded from saved audit data.
# It uses the same SQLAlchemy session as the request operation.
# The request operation controls the database transaction.
# This keeps request changes and their audit history consistent.



from .audit_service import record_audit_event


def record_request_deletion(session, request_id, *, deleted_at):
    """Record only the server timestamp; the verified actor comes from auth."""
    record_audit_event(
        session, action="request.deleted", entity_type="support_request",
        entity_id=request_id, before={"deleted_at": None},
        after={"deleted_at": deleted_at},
    )


def record_request_changes(
    session, request_id, *, before, after, changed_private_fields
):
    """Record status and other actual changes inside the caller's transaction."""
    if "status" in after:
        record_audit_event(
            session,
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
            session,
            action="request.updated",
            entity_type="support_request",
            entity_id=request_id,
            before=update_before or None,
            after=update_after,
        )
