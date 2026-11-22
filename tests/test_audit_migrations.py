
# This file tests the database migrations used by HeatShield.
# It checks that the new audit table is created correctly.
# It checks that existing requests, centres and bookings are preserved.
# It checks that running a migration again does not lose data.
# It checks that previous audit records cannot be changed or deleted.
# It also tests migration errors and database rollback.
# Every test uses a temporary SQLite database.

import sqlite3
from contextlib import closing

import pytest

from backend.heatshield_api import create_app
from backend.heatshield_api import migrations
from backend.heatshield_api.db import SCHEMA


TIMESTAMP = "2026-11-21T12:00:00Z"


def read_business_data(connection):
    """Read the original application records for comparison."""

    return {
        "requests": connection.execute(
            "SELECT * FROM support_requests ORDER BY id"
        ).fetchall(),
        "centres": connection.execute(
            "SELECT * FROM cooling_centres ORDER BY id"
        ).fetchall(),
        "bookings": connection.execute(
            "SELECT * FROM bookings ORDER BY id"
        ).fetchall(),
    }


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


@pytest.fixture
def legacy_database(db_path):
    """Create an older database containing real application tables."""

    with closing(sqlite3.connect(db_path)) as connection:

        # Create the original tables without the audit migration.
        connection.executescript(SCHEMA)

        # Insert a fictional support request.
        request_cursor = connection.execute(
            """
            INSERT INTO support_requests (
                resident_name,
                phone_number,
                town_city,
                area,
                category,
                created_at,
                updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "Test Resident",
                "07700 900123",
                "Bolton",
                "Town Centre",
                "cooling_space",
                TIMESTAMP,
                TIMESTAMP,
            ),
        )

        # Insert an existing cooling centre.
        centre_cursor = connection.execute(
            """
            INSERT INTO cooling_centres (
                name, capacity, is_open
            )
            VALUES (?, ?, ?)
            """,
            ("Cooling Centre A", 10, 1),
        )

        # Insert a booking referencing the existing records.
        connection.execute(
            """
            INSERT INTO bookings (
                request_id,
                centre_id,
                created_at,
                updated_at
            )
            VALUES (?, ?, ?, ?)
            """,
            (
                request_cursor.lastrowid,
                centre_cursor.lastrowid,
                TIMESTAMP,
                TIMESTAMP,
            ),
        )

        connection.commit()

    return db_path


def test_fresh_database_contains_audit_table(app, db_path):
    """Check that application setup creates the audit table."""

    with closing(sqlite3.connect(db_path)) as connection:

        columns = {
            row[1]
            for row in connection.execute(
                "PRAGMA table_info(audit_logs)"
            )
        }

        assert columns == {
            "id",
            "action",
            "entity_type",
            "entity_id",
            "staff_user_id",
            "created_at",
            "before_json",
            "after_json",
        }

        version = connection.execute(
            "PRAGMA user_version"
        ).fetchone()[0]

        assert version == migrations.LATEST_VERSION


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


def test_migration_preserves_existing_records(legacy_database):
    """Check that adding audit logging does not remove older data."""

    database_path = legacy_database

    with closing(sqlite3.connect(database_path)) as connection:
        before = read_business_data(connection)

        assert len(before["requests"]) == 1
        assert len(before["centres"]) == 1
        assert len(before["bookings"]) == 1

        assert connection.execute(
            "PRAGMA user_version"
        ).fetchone()[0] == 0

    # Starting the new application applies the migration.
    create_app({
        "TESTING": True,
        "DATABASE": str(database_path),
    })

    with closing(sqlite3.connect(database_path)) as connection:
        after = read_business_data(connection)

        assert after == before

        assert connection.execute(
            "PRAGMA user_version"
        ).fetchone()[0] == migrations.LATEST_VERSION

        # Check that the database is structurally consistent.
        assert connection.execute(
            "PRAGMA integrity_check"
        ).fetchone()[0] == "ok"


def test_running_migration_again_preserves_audit_history(app, db_path):
    """Check that restarting the application keeps previous events."""

    with closing(sqlite3.connect(db_path)) as connection:
        audit_id = insert_audit_record(connection)

        original = connection.execute(
            "SELECT * FROM audit_logs WHERE id = ?",
            (audit_id,),
        ).fetchone()

    # This starts the application against the same database.
    create_app({
        "TESTING": True,
        "DATABASE": str(db_path),
    })

    with closing(sqlite3.connect(db_path)) as connection:

        saved = connection.execute(
            "SELECT * FROM audit_logs WHERE id = ?",
            (audit_id,),
        ).fetchone()

        total = connection.execute(
            "SELECT COUNT(*) FROM audit_logs"
        ).fetchone()[0]

        assert saved == original
        assert total == 1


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


def test_failed_migration_rolls_back_everything(
    legacy_database, monkeypatch
):
    """Check that a broken migration leaves the old database intact."""

    database_path = legacy_database

    with closing(sqlite3.connect(database_path)) as connection:
        before = read_business_data(connection)

    # Simulate a migration with a valid first statement,
    # followed by SQL that cannot be executed.
    broken_statements = (
        migrations.AUDIT_MIGRATION_V1[0],
        "CREATE TABLE deliberately_broken(",
    )

    monkeypatch.setattr(
        migrations,
        "AUDIT_MIGRATION_V1",
        broken_statements,
    )

    with closing(sqlite3.connect(database_path)) as connection:

        with pytest.raises(sqlite3.OperationalError):
            migrations.apply_migrations(connection)

        # The failed migration must not leave a partial table.
        audit_table = connection.execute(
            """
            SELECT name
            FROM sqlite_master
            WHERE type = 'table'
              AND name = 'audit_logs'
            """
        ).fetchone()

        version = connection.execute(
            "PRAGMA user_version"
        ).fetchone()[0]

        after = read_business_data(connection)

        assert audit_table is None
        assert version == 0
        assert after == before
        assert connection.in_transaction is False


def test_migration_refuses_newer_database_version(db_path):
    """Avoid changing a database created by a newer application."""

    with closing(sqlite3.connect(db_path)) as connection:

        connection.execute("PRAGMA user_version = 999")

        with pytest.raises(
            RuntimeError,
            match="newer than",
        ):
            migrations.apply_migrations(connection)

        version = connection.execute(
            "PRAGMA user_version"
        ).fetchone()[0]

        assert version == 999
        assert connection.in_transaction is False


def test_startup_rejects_future_version_without_creating_application_tables(db_path):
    """Reject a newer database before startup changes its schema or records."""
    with closing(sqlite3.connect(db_path)) as connection:
        connection.executescript(
            "CREATE TABLE future_records (id INTEGER PRIMARY KEY, value TEXT);"
            "INSERT INTO future_records VALUES (1, 'fictional sentinel');"
            "CREATE INDEX future_value ON future_records(value);"
            "PRAGMA user_version = 999;"
        )
        before_schema = connection.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name"
        ).fetchall()
        before_records = connection.execute("SELECT * FROM future_records").fetchall()

    with pytest.raises(RuntimeError, match="newer than"):
        create_app({"TESTING": True, "DATABASE": str(db_path)})

    with closing(sqlite3.connect(db_path)) as connection:
        assert connection.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name"
        ).fetchall() == before_schema
        assert connection.execute("SELECT * FROM future_records").fetchall() == before_records
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 999


def test_migration_refuses_an_existing_transaction(db_path):
    """Prevent a migration from interfering with other transactions."""

    with closing(sqlite3.connect(db_path)) as connection:

        connection.execute("BEGIN IMMEDIATE")

        with pytest.raises(
            RuntimeError,
            match="free connection",
        ):
            migrations.apply_migrations(connection)

        # The migration must not commit someone else's transaction.
        assert connection.in_transaction is True

        connection.rollback()

        assert connection.in_transaction is False
