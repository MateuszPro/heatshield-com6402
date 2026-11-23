# Test current audit storage and immutable history using temporary databases.
# Immutable records and caller-owned transactions must remain protected.

import sqlite3
from contextlib import closing

import pytest

from backend.heatshield_api.db import get_engine, initialise_database


TIMESTAMP = "2026-11-22T10:00:00Z"


def insert_audit_record(connection):
    """Insert a fictional audit record and return its ID."""

    cursor = connection.execute(
        """
        INSERT INTO audit_logs (
            action,
            entity_type,
            entity_id,
            staff_user_id,
            created_at,
            before_json,
            after_json
        )
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "booking.cancelled",
            "booking",
            1,
            "test-staff-1",
            TIMESTAMP,
            '{"status":"active"}',
            '{"status":"cancelled"}',
        ),
    )

    connection.commit()
    return cursor.lastrowid


def test_audit_indexes_and_triggers_exist(app, db_path):
    """Check that the audit table has its supporting protections."""

    with closing(sqlite3.connect(db_path)) as connection:

        objects = {
            row[0]
            for row in connection.execute(
                """
                SELECT name
                FROM sqlite_master
                WHERE type IN ('index', 'trigger')
                """
            )
        }

    assert "idx_audit_logs_entity" in objects
    assert "idx_audit_logs_staff" in objects
    assert "audit_logs_no_update" in objects
    assert "audit_logs_no_delete" in objects


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE audit_logs SET action = 'changed' WHERE id = ?",
        "DELETE FROM audit_logs WHERE id = ?",
    ],
)
def test_previous_audit_records_cannot_be_modified(
    app, db_path, statement
):
    """Reject attempts to update or delete an existing audit event."""

    with closing(sqlite3.connect(db_path)) as connection:

        audit_id = insert_audit_record(connection)

        before = connection.execute(
            "SELECT * FROM audit_logs WHERE id = ?",
            (audit_id,),
        ).fetchone()

        with pytest.raises(
            sqlite3.IntegrityError,
            match="Audit records cannot",
        ):
            connection.execute(statement, (audit_id,))

        connection.rollback()

        after = connection.execute(
            "SELECT * FROM audit_logs WHERE id = ?",
            (audit_id,),
        ).fetchone()

        assert after == before


@pytest.mark.parametrize(
    "field, invalid_value",
    [
        ("action", "   "),
        ("entity_type", ""),
        ("entity_id", 0),
        ("staff_user_id", "   "),
        ("created_at", ""),
    ],
)
def test_database_rejects_invalid_audit_fields(
    app, db_path, field, invalid_value
):
    """Check that required audit fields have valid basic values."""

    values = {
        "action": "booking.created",
        "entity_type": "booking",
        "entity_id": 1,
        "staff_user_id": "test-staff-1",
        "created_at": TIMESTAMP,
    }

    values[field] = invalid_value

    with closing(sqlite3.connect(db_path)) as connection:

        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                """
                INSERT INTO audit_logs (
                    action,
                    entity_type,
                    entity_id,
                    staff_user_id,
                    created_at
                )
                VALUES (?, ?, ?, ?, ?)
                """,
                tuple(values.values()),
            )

        connection.rollback()

        count = connection.execute(
            "SELECT COUNT(*) FROM audit_logs"
        ).fetchone()[0]

        assert count == 0


def test_initialisation_refuses_an_existing_transaction(app):
    """Prevent initialisation from interfering with other transactions."""

    with app.app_context(), get_engine().connect() as connection:
        connection = connection.execution_options(heatshield_write=True)
        connection.begin()
        connection.exec_driver_sql("CREATE TABLE caller_probe (value TEXT)")
        connection.exec_driver_sql("INSERT INTO caller_probe VALUES ('caller work')")

        with pytest.raises(
            RuntimeError,
            match="free connection",
        ):
            initialise_database(connection)

        # Initialisation must not commit someone else's transaction.
        assert connection.in_transaction() is True
        assert connection.exec_driver_sql("SELECT value FROM caller_probe").scalar_one() == "caller work"

        connection.rollback()

        assert connection.in_transaction() is False
        assert connection.exec_driver_sql(
            "SELECT name FROM sqlite_schema WHERE name = 'caller_probe'"
        ).scalar_one_or_none() is None
