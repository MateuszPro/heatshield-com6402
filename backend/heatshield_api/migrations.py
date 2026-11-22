
# This file applies versioned changes to the shared SQLite database.
# It rejects newer database versions and rolls back failed migrations.

"""Apply versioned migrations to the Flask SQLite database."""

import sqlite3


LATEST_VERSION = 1


# Migration 1 adds audit logging without changing existing tables.
AUDIT_MIGRATION_V1 = (
    """
    CREATE TABLE audit_logs (
        id INTEGER PRIMARY KEY,
        action TEXT NOT NULL
            CHECK (length(trim(action)) > 0),
        entity_type TEXT NOT NULL
            CHECK (length(trim(entity_type)) > 0),
        entity_id INTEGER NOT NULL
            CHECK (entity_id > 0),
        staff_user_id TEXT NOT NULL
            CHECK (length(trim(staff_user_id)) > 0),
        created_at TEXT NOT NULL
            CHECK (length(trim(created_at)) > 0),
        before_json TEXT,
        after_json TEXT
    )
    """,
    """
    CREATE INDEX idx_audit_logs_entity
    ON audit_logs(entity_type, entity_id, id)
    """,
    """
    CREATE INDEX idx_audit_logs_staff
    ON audit_logs(staff_user_id, id)
    """,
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


def validate_database_version(connection: sqlite3.Connection) -> int:
    """Return the supported version without changing the database."""
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    if version > LATEST_VERSION:
        raise RuntimeError(
            f"Database version {version} is newer than "
            f"this application (version {LATEST_VERSION})."
        )
    return version


def apply_migrations(connection: sqlite3.Connection) -> None:
    """Apply pending migrations in one transaction."""

    if connection.in_transaction:
        raise RuntimeError(
            "Database migrations require a free connection."
        )

    connection.execute("BEGIN IMMEDIATE")

    try:
        # Recheck the version while holding the migration write lock.
        version = validate_database_version(connection)

        # Apply only migrations that have not run before.
        if version < 1:
            for statement in AUDIT_MIGRATION_V1:
                connection.execute(statement)

            connection.execute("PRAGMA user_version = 1")

        # Save the schema and version together.
        connection.commit()

    except Exception:
        # Undo the entire migration if anything fails.
        connection.rollback()
        raise
