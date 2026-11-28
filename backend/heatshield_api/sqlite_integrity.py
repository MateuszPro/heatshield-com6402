
# This module defines SQLite integrity triggers.
# The triggers protect saved audit and duplicate-review history.
# They prevent existing history records from being changed
# or deleted directly through the database.
# This provides an additional safeguard beyond API permissions.
# The rules are installed with the SQLAlchemy database schema.
#
# Test protection against modifying audit history.
# python -m pytest tests/test_audit_integrity.py::test_previous_audit_records_cannot_be_modified -v



AUDIT_HISTORY_TRIGGERS = (
    """
    CREATE TRIGGER audit_logs_no_update
    BEFORE UPDATE ON audit_logs
    BEGIN
        SELECT RAISE(
            ABORT,
            'Audit records cannot be changed'
        );
    END
    """,
    """
    CREATE TRIGGER audit_logs_no_delete
    BEFORE DELETE ON audit_logs
    BEGIN
        SELECT RAISE(
            ABORT,
            'Audit records cannot be deleted'
        );
    END
    """,
)


DUPLICATE_REVIEW_HISTORY_TRIGGERS = (
    """
    CREATE TRIGGER duplicate_reviews_no_update
    BEFORE UPDATE ON duplicate_reviews
    BEGIN
        SELECT RAISE(ABORT, 'Duplicate reviews cannot be changed');
    END
    """,
    """
    CREATE TRIGGER duplicate_reviews_no_delete
    BEFORE DELETE ON duplicate_reviews
    BEGIN
        SELECT RAISE(ABORT, 'Duplicate reviews cannot be deleted');
    END
    """,
)


# Emergency flags (US10c): how a flag was raised never changes, a closed flag is
# final, and no flag is deleted, so the record of a staff decision is kept.
EMERGENCY_FLAG_TRIGGERS = (
    """
    CREATE TRIGGER emergency_flags_closed_are_final
    BEFORE UPDATE ON emergency_flags
    WHEN OLD.status <> 'open'
    BEGIN
        SELECT RAISE(ABORT, 'Closed emergency flags cannot be changed');
    END
    """,
    """
    CREATE TRIGGER emergency_flags_raised_fields_are_fixed
    BEFORE UPDATE ON emergency_flags
    WHEN OLD.status = 'open' AND (
        NEW.id IS NOT OLD.id OR NEW.request_id IS NOT OLD.request_id
        OR NEW.groups IS NOT OLD.groups
        OR NEW.raised_for_revision IS NOT OLD.raised_for_revision
        OR NEW.raised_at IS NOT OLD.raised_at
    )
    BEGIN
        SELECT RAISE(ABORT, 'How an emergency flag was raised cannot be changed');
    END
    """,
    """
    CREATE TRIGGER emergency_flags_no_delete
    BEFORE DELETE ON emergency_flags
    BEGIN
        SELECT RAISE(ABORT, 'Emergency flags cannot be deleted');
    END
    """,
)
