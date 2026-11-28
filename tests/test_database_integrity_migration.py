"""Exercise the integrity migration against isolated, populated historical schemas.

The predecessor schema comes from released Alembic revisions, not today's ORM.
Snapshots include storage types, history, relationships and sequence metadata.
"""

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import event
from sqlalchemy.engine import Engine

from backend.heatshield_api import create_app
from backend.heatshield_api.db import normalise_schema_sql


ROOT = Path(__file__).resolve().parents[1]
PREVIOUS = "hs_0002"
REVISION = "hs_0003"
CURRENT_REVISION = ScriptDirectory.from_config(
    Config(str(ROOT / "alembic.ini"))
).get_current_head()
TABLES = (
    "support_requests",
    "cooling_centres",
    "bookings",
    "audit_logs",
    "duplicate_reviews",
    "ai_suggestions",
)
CREATED = "2026-11-25T10:11:12.123Z"
UPDATED = "2026-11-26T11:12:13.456Z"


def migration_config(path):
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["database_path"] = str(path)
    return config


def query(path, statement, parameters=()):
    with closing(sqlite3.connect(path)) as db:
        return db.execute(statement, parameters).fetchall()


def snapshot(path):
    """Inspect full values and storage types independently of the migration."""
    with closing(sqlite3.connect(path)) as db:
        tables = [
            row[0]
            for row in db.execute(
                "SELECT name FROM sqlite_schema WHERE type = 'table' ORDER BY name"
            )
        ]
        data, types, foreign_keys = {}, {}, {}
        for table in tables:
            columns = [row[1] for row in db.execute(f'PRAGMA table_info("{table}")')]
            data[table] = db.execute(
                f'SELECT * FROM "{table}" ORDER BY rowid'
            ).fetchall()
            projection = ", ".join(f'typeof("{column}")' for column in columns)
            types[table] = db.execute(
                f'SELECT {projection} FROM "{table}" ORDER BY rowid'
            ).fetchall()
            foreign_keys[table] = db.execute(
                f'PRAGMA foreign_key_list("{table}")'
            ).fetchall()
        return {
            "schema": {
                (kind, name): (table, normalise_schema_sql(sql) if sql else None)
                for kind, name, table, sql in db.execute(
                    "SELECT type, name, tbl_name, sql FROM sqlite_schema ORDER BY type, name"
                )
            },
            "data": data,
            "types": types,
            "foreign_keys": foreign_keys,
            "user_version": db.execute("PRAGMA user_version").fetchone(),
        }


@pytest.fixture
def historical_database(tmp_path):
    path = tmp_path / "historical.sqlite3"
    command.upgrade(migration_config(path), PREVIOUS)
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA foreign_keys = ON")
        db.executemany(
            """
            INSERT INTO support_requests (
                id, resident_name, phone_number, town_city, area, category,
                status, priority, created_at, updated_at, description, deleted_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    identifier,
                    f"Fictional Resident {identifier}",
                    "07700 900123",
                    "Bolton",
                    "Fictional District",
                    category,
                    status,
                    priority,
                    CREATED,
                    UPDATED,
                    description,
                    deleted_at,
                )
                for identifier, category, status, priority, description, deleted_at in (
                    (
                        3,
                        "cooling_space",
                        "open",
                        "high",
                        "A fictional cooling request.",
                        None,
                    ),
                    (11, "cooling_space", "in_progress", "medium", None, None),
                    (
                        23,
                        "practical_assistance",
                        "resolved",
                        "low",
                        "Groceries needed.",
                        None,
                    ),
                    (
                        41,
                        "welfare_visit",
                        "cancelled",
                        "urgent",
                        "Fictional deleted request.",
                        UPDATED,
                    ),
                    (999, "welfare_visit", "resolved", "low", None, None),
                )
            ],
        )
        # A deleted high ID must not become available for reuse after rebuilding.
        db.execute("DELETE FROM support_requests WHERE id = 999")
        db.executemany(
            "INSERT INTO cooling_centres VALUES (?, ?, ?, ?, ?, ?)",
            [
                (5, "Fictional Open Hall", 10, 1, "Bolton", "09:00-18:00"),
                (9, "Fictional Closed Hall", 4, 0, None, None),
            ],
        )
        db.executemany(
            "INSERT INTO bookings VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (4, 3, 5, "active", 0, CREATED, UPDATED),
                (15, 3, 5, "cancelled", 0, CREATED, UPDATED),
                (35, 11, 9, "active", 1, CREATED, UPDATED),
            ],
        )
        db.executemany(
            "INSERT INTO audit_logs VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    2,
                    "booking.created",
                    "booking",
                    4,
                    "fictional-staff",
                    CREATED,
                    None,
                    '{ "status": "active", "centre_id": 5 }',
                ),
                (
                    22,
                    "request.updated",
                    "support_request",
                    999,
                    "fictional-staff",
                    UPDATED,
                    '{"priority":"medium"}',
                    '{"priority":"high"}',
                ),
            ],
        )
        db.executemany(
            "INSERT INTO duplicate_reviews VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (7, 3, 11, CREATED, CREATED, "accepted", "fictional-staff", CREATED),
                (
                    19,
                    3,
                    11,
                    UPDATED,
                    UPDATED,
                    "rejected",
                    "fictional-reviewer",
                    UPDATED,
                ),
            ],
        )
        db.executemany(
            """
            INSERT INTO ai_suggestions (
                id, request_id, status, source, summary, category, priority, reason,
                support_option, missing_information, staff_category, staff_priority,
                staff_support_option, created_at, created_by, request_updated_at,
                edited_by, edited_at, reviewed_by, reviewed_at, rejection_reason
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    8,
                    3,
                    "pending",
                    "test_fixture",
                    "Fictional pending request.",
                    "cooling_space",
                    "medium",
                    "Fictional reason.",
                    "Staff to choose a centre.",
                    '["exact location"]',
                    None,
                    "high",
                    None,
                    CREATED,
                    "fictional-staff",
                    UPDATED,
                    "fictional-editor",
                    UPDATED,
                    None,
                    None,
                    None,
                ),
                (
                    12,
                    11,
                    "approved",
                    "test_fixture",
                    "Fictional approved request.",
                    "cooling_space",
                    "medium",
                    "Fictional reason.",
                    "Staff to arrange cooling.",
                    "[]",
                    None,
                    None,
                    None,
                    CREATED,
                    "fictional-staff",
                    UPDATED,
                    None,
                    None,
                    "fictional-reviewer",
                    UPDATED,
                    None,
                ),
                (
                    30,
                    23,
                    "rejected",
                    "test_fixture",
                    "Fictional rejected request.",
                    None,
                    None,
                    "Staff assessment needed.",
                    "Staff to clarify the request.",
                    '["support needed"]',
                    None,
                    None,
                    "Staff to arrange groceries.",
                    CREATED,
                    "fictional-staff",
                    UPDATED,
                    "fictional-editor",
                    UPDATED,
                    "fictional-reviewer",
                    UPDATED,
                    "Fictional reason for rejection.",
                ),
            ],
        )
        db.execute("PRAGMA user_version = 2")
        db.commit()
    return path


def test_populated_integrity_upgrade_preserves_all_records_types_and_relationships(
    historical_database,
):
    before = snapshot(historical_database)
    assert all(before["data"][table] for table in TABLES)
    foreign_key_checks = []

    def observe_foreign_keys(
        connection, _cursor, _statement, _parameters, _context, _many
    ):
        enabled = connection.connection.driver_connection.execute(
            "PRAGMA foreign_keys"
        ).fetchone()[0]
        foreign_key_checks.append(enabled)
        assert enabled == 1, "Migration must keep foreign-key enforcement enabled"

    event.listen(Engine, "before_cursor_execute", observe_foreign_keys)
    try:
        command.upgrade(migration_config(historical_database), REVISION)
    finally:
        event.remove(Engine, "before_cursor_execute", observe_foreign_keys)

    after = snapshot(historical_database)
    assert foreign_key_checks
    for table in (*TABLES, "sqlite_sequence"):
        assert after["data"][table] == before["data"][table]
        assert after["types"][table] == before["types"][table]
    assert after["data"]["alembic_version"] == [(REVISION,)]
    assert after["foreign_keys"] == before["foreign_keys"]
    assert after["user_version"] == before["user_version"]
    # Only the two parent-table definitions should change; every index and trigger stays.
    changed_tables = {("table", "support_requests"), ("table", "cooling_centres")}
    assert {
        key: value
        for key, value in after["schema"].items()
        if key not in changed_tables
    } == {
        key: value
        for key, value in before["schema"].items()
        if key not in changed_tables
    }
    assert query(historical_database, "PRAGMA integrity_check") == [("ok",)]
    assert query(historical_database, "PRAGMA foreign_key_check") == []
    with closing(sqlite3.connect(historical_database)) as db:
        next_id = db.execute(
            """
            INSERT INTO support_requests (
                resident_name, phone_number, town_city, area, category, created_at, updated_at
            ) VALUES ('Fictional New Resident', '07700 900123', 'Bolton', 'Fictional District',
                      'welfare_visit', ?, ?)
            """,
            (CREATED, UPDATED),
        ).lastrowid
        assert next_id == 1000


def test_integrity_upgrade_matches_fresh_orm_and_alembic_schemas(
    historical_database, tmp_path
):
    command.upgrade(migration_config(historical_database), REVISION)
    fresh_orm = tmp_path / "fresh_orm.sqlite3"
    app = create_app({"TESTING": True, "DATABASE": str(fresh_orm)})
    app.extensions["heatshield_engine"].dispose()
    fresh_alembic = tmp_path / "fresh_alembic.sqlite3"
    command.upgrade(migration_config(fresh_alembic), REVISION)

    def business_schema(path):
        return {
            key: value
            for key, value in snapshot(path)["schema"].items()
            if value[0] != "alembic_version"
        }

    # Retain the frozen integrity-schema comparison at exactly hs_0003.
    assert business_schema(historical_database) == business_schema(fresh_alembic)
    # Today's ORM includes the later combined hours/index migration. Compare it
    # only after reaching head, without changing the historical test fixtures.
    for path in (historical_database, fresh_alembic):
        config = migration_config(path)
        command.upgrade(config, CURRENT_REVISION)
        assert query(path, "SELECT version_num FROM alembic_version") == [
            (CURRENT_REVISION,)
        ]
    assert business_schema(historical_database) == business_schema(fresh_orm)
    assert business_schema(historical_database) == business_schema(fresh_alembic)
    # Ordinary startup validates the migrated database without changing it.
    before = historical_database.read_bytes()
    app = create_app({"TESTING": True, "DATABASE": str(historical_database)})
    app.extensions["heatshield_engine"].dispose()
    assert historical_database.read_bytes() == before


@pytest.mark.parametrize(
    "statement, value, diagnostic",
    [
        pytest.param(
            "UPDATE cooling_centres SET capacity = ? WHERE id = 5",
            1.5,
            "capacity",
            id="fractional-real-capacity",
        ),
        pytest.param(
            "UPDATE cooling_centres SET capacity = ? WHERE id = 5",
            "1.5",
            "capacity",
            id="fractional-text-capacity",
        ),
        pytest.param(
            "UPDATE cooling_centres SET capacity = ? WHERE id = 5",
            "many",
            "capacity",
            id="non-numeric-capacity",
        ),
        pytest.param(
            "UPDATE support_requests SET status = ? WHERE id = 3",
            "unsupported_status",
            "status",
            id="unsupported-status",
        ),
        pytest.param(
            "UPDATE support_requests SET priority = ? WHERE id = 3",
            "unsupported_priority",
            "priority",
            id="unsupported-priority",
        ),
    ],
)
def test_incompatible_historical_values_are_rejected_before_schema_changes(
    historical_database,
    statement,
    value,
    diagnostic,
):
    with closing(sqlite3.connect(historical_database)) as db:
        db.execute(statement, (value,))
        db.commit()
    before = snapshot(historical_database)
    original_bytes = historical_database.read_bytes()
    mutations = []

    def observe_mutations(_connection, _cursor, sql, _parameters, _context, _many):
        if (
            sql.lstrip()
            .upper()
            .startswith(("CREATE ", "DROP ", "ALTER ", "INSERT ", "UPDATE ", "DELETE "))
        ):
            mutations.append(sql)

    event.listen(Engine, "before_cursor_execute", observe_mutations)
    try:
        with pytest.raises(RuntimeError, match=diagnostic):
            command.upgrade(migration_config(historical_database), REVISION)
    finally:
        event.remove(Engine, "before_cursor_execute", observe_mutations)

    assert mutations == [], (
        "Invalid data must be diagnosed before schema or record writes"
    )
    assert snapshot(historical_database) == before
    assert historical_database.read_bytes() == original_bytes


@pytest.mark.parametrize("stage", ["after_drop", "after_copy", "after_revision_update"])
def test_injected_integrity_upgrade_failure_rolls_back_schema_data_and_revision(
    historical_database,
    stage,
):
    before = snapshot(historical_database)
    original_bytes = historical_database.read_bytes()
    injected = []

    def fail_after_write(_connection, _cursor, sql, _parameters, _context, _many):
        normal = " ".join(sql.replace('"', "").split()).upper()
        drop = normal in ("DROP TABLE AI_SUGGESTIONS", "DROP TABLE MAIN.AI_SUGGESTIONS")
        copy = normal.startswith(
            ("INSERT INTO AI_SUGGESTIONS ", "INSERT INTO MAIN.AI_SUGGESTIONS ")
        )
        revision = normal.startswith("UPDATE ALEMBIC_VERSION ")
        if {"after_drop": drop, "after_copy": copy, "after_revision_update": revision}[
            stage
        ]:
            injected.append(stage)
            raise RuntimeError(f"Injected failure {stage}")

    event.listen(Engine, "after_cursor_execute", fail_after_write)
    try:
        with pytest.raises(RuntimeError, match=f"Injected failure {stage}"):
            command.upgrade(migration_config(historical_database), REVISION)
    finally:
        event.remove(Engine, "after_cursor_execute", fail_after_write)

    assert injected == [stage]
    assert snapshot(historical_database) == before
    assert historical_database.read_bytes() == original_bytes
    assert query(historical_database, "PRAGMA foreign_key_check") == []


@pytest.mark.parametrize("sequence", [None, 0, 999, 2**60])
def test_empty_request_table_retains_its_exact_autoincrement_sequence(
    tmp_path, sequence
):
    path = tmp_path / "empty.sqlite3"
    command.upgrade(migration_config(path), PREVIOUS)
    if sequence is not None:
        with closing(sqlite3.connect(path)) as db:
            db.execute(
                "INSERT INTO sqlite_sequence (name, seq) VALUES ('support_requests', ?)",
                (sequence,),
            )
            db.commit()
    before = query(path, "SELECT name, seq, typeof(seq) FROM sqlite_sequence")

    command.upgrade(migration_config(path), REVISION)

    assert query(path, "SELECT name, seq, typeof(seq) FROM sqlite_sequence") == before
    assert query(path, "SELECT * FROM support_requests") == []


@pytest.mark.parametrize(
    "change",
    [
        "CREATE TABLE fictional_extra (id INTEGER PRIMARY KEY)",
        "DROP INDEX idx_ai_suggestions_request",
        "DROP TRIGGER duplicate_reviews_no_update",
    ],
)
def test_integrity_upgrade_refuses_unrecognised_historical_schema(
    historical_database, change
):
    with closing(sqlite3.connect(historical_database)) as db:
        db.execute(change)
        db.commit()
    before = snapshot(historical_database)
    original_bytes = historical_database.read_bytes()

    with pytest.raises(RuntimeError, match="schema|incompatible|incomplete"):
        command.upgrade(migration_config(historical_database), REVISION)

    assert snapshot(historical_database) == before
    assert historical_database.read_bytes() == original_bytes
