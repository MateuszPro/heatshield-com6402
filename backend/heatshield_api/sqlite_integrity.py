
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
