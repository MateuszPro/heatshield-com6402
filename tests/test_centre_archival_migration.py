"""Verify archival constraints and the hs_0005 to hs_0006 upgrade on fictional data."""

from contextlib import closing
import sqlite3

from alembic import command
from alembic.script import ScriptDirectory
import pytest
from sqlalchemy import event
from sqlalchemy.engine import Engine

from backend.heatshield_api import create_app
from backend.heatshield_api.models import CoolingCentre
from opening_hours_migration_helpers import (
    TABLES,
    create_historical_database,
    migration_config,
    query,
    snapshot,
)
from scripts.stamp_current_schema import adopt


REVISION = "hs_0006"
PREDECESSOR = "hs_0005"
TIMESTAMP = "2026-11-28T10:11:12.123Z"


@pytest.fixture
def historical(tmp_path):
    path = create_historical_database(tmp_path / "fictional_archival.sqlite3")
    command.upgrade(migration_config(path), PREDECESSOR)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("UPDATE support_requests SET description_revision=3 WHERE id=3")
        db.executemany(
            "INSERT INTO emergency_flags (request_id,groups,raised_for_revision,raised_at,"
            "status,closed_by,closed_at,closed_for_revision,note) VALUES (?,?,?,?,?,?,?,?,?)",
            [
                (
                    3,
                    '["breathing"]',
                    1,
                    TIMESTAMP,
                    "dismissed",
                    "fictional-staff",
                    TIMESTAMP,
                    1,
                    "Fictional staff dismissal.",
                ),
                (
                    3,
                    '["heatstroke"]',
                    2,
                    TIMESTAMP,
                    "escalated",
                    "fictional-reviewer",
                    TIMESTAMP,
                    2,
                    "Fictional simulated escalation.",
                ),
                (3, '["confusion"]', 3, TIMESTAMP, "open", None, None, None, None),
            ],
        )
    return path


def upgrade(path):
    command.upgrade(migration_config(path), REVISION)


def assert_integrity(path):
    assert query(path, "PRAGMA integrity_check") == [("ok",)]
    assert query(path, "PRAGMA foreign_key_check") == []


def assert_preserved(before, after):
    assert set(after["data"]) == set(before["data"])
    for table in before["data"]:
        if table == "cooling_centres":
            assert after["columns"][table] == [*before["columns"][table], "deleted_at"]
            assert (
                after["column_metadata"][table][:-1] == before["column_metadata"][table]
            )
            assert after["data"][table] == [
                (*row, None) for row in before["data"][table]
            ]
            assert after["types"][table] == [
                (*row, "null") for row in before["types"][table]
            ]
        else:
            assert after["columns"][table] == before["columns"][table]
            assert after["column_metadata"][table] == before["column_metadata"][table]
            assert after["types"][table] == before["types"][table]
            if table != "alembic_version":
                assert after["data"][table] == before["data"][table]
    assert after["data"]["alembic_version"] == [(REVISION,)]
    assert after["foreign_keys"] == before["foreign_keys"]
    assert after["user_version"] == before["user_version"]
    assert {
        key: value
        for key, value in after["raw_schema"].items()
        if key != ("table", "cooling_centres")
    } == {
        key: value
        for key, value in before["raw_schema"].items()
        if key != ("table", "cooling_centres")
    }


def test_archival_schema_has_nullable_marker_and_named_constraint(app, db_path):
    columns = query(db_path, "PRAGMA table_info(cooling_centres)")
    assert columns[7][1:4] == ("deleted_at", "TEXT", 0)
    sql = query(db_path, "SELECT sql FROM sqlite_schema WHERE name='cooling_centres'")[
        0
    ][0]
    assert "ck_cooling_centres_archival" in sql
    centre = CoolingCentre(name="Fictional Archive", capacity=0)
    assert centre.deleted_at is None
    assert centre.is_archived is False
    centre.deleted_at = TIMESTAMP
    assert centre.is_archived is True
    assert "deleted_at" not in centre.as_dict()
    assert centre.as_dict()["is_archived"] is True


@pytest.mark.parametrize(
    "timestamp",
    [
        None,
        TIMESTAMP,
        "2024-02-29T23:59:59.999Z",
        "0001-01-01T00:00:00.000Z",
        "9999-12-31T23:59:59.999Z",
    ],
)
def test_archival_constraint_accepts_null_or_canonical_real_utc_dates(
    app, db_path, timestamp
):
    with closing(sqlite3.connect(db_path)) as connection, connection:
        connection.execute(
            "INSERT INTO cooling_centres(name,capacity,is_open,deleted_at) VALUES(?,?,?,?)",
            ("Fictional Centre", 0, 0, timestamp),
        )
    assert query(
        db_path, "SELECT deleted_at,typeof(deleted_at) FROM cooling_centres"
    ) == [(timestamp, "null" if timestamp is None else "text")]
    assert_integrity(db_path)


@pytest.mark.parametrize(
    "timestamp",
    [
        "",
        "later",
        0,
        1.5,
        b"2026-11-28T10:11:12.123Z",
        "2026-11-28T10:11:12Z",
        "2026-11-28T10:11:12.123456Z",
        "2026-11-28T10:11:12.123+00:00",
        "2026-11-28 10:11:12.123Z",
        "2026-11-28T10:11:12.123z",
        "2026-11-28T10:11:12.123Z ",
        "2026-11-28T10:11:12.123Z\x00hidden",
        "2026-11-28T10:11:12.12\x00Z",
        "2025-02-29T10:11:12.123Z",
        "2026-02-30T10:11:12.123Z",
        "2026-11-31T10:11:12.123Z",
        "2026-13-01T10:11:12.123Z",
        "2026-11-28T24:00:00.000Z",
        "2026-11-28T10:11:60.000Z",
        "0000-01-01T00:00:00.000Z",
    ],
)
def test_archival_constraint_rejects_invalid_stored_values(app, db_path, timestamp):
    before = snapshot(db_path)
    with closing(sqlite3.connect(db_path)) as connection, connection:
        with pytest.raises(sqlite3.IntegrityError, match="ck_cooling_centres_archival"):
            connection.execute(
                "INSERT INTO cooling_centres(name,capacity,is_open,deleted_at) VALUES(?,?,?,?)",
                ("Fictional Invalid", 1, 0, timestamp),
            )
    assert snapshot(db_path) == before


def test_archival_constraint_rejects_malformed_utf8_stored_as_text(app, db_path):
    before = snapshot(db_path)
    with closing(sqlite3.connect(db_path)) as connection, connection:
        with pytest.raises(sqlite3.IntegrityError, match="ck_cooling_centres_archival"):
            connection.execute(
                "INSERT INTO cooling_centres(name,capacity,is_open,deleted_at) VALUES('Fictional Invalid',1,0,CAST(? AS TEXT))",
                (b"2026-11-28T10:11:12.12\xffZ",),
            )
    assert snapshot(db_path) == before


def test_archived_centre_cannot_be_inserted_open_or_reopened_by_raw_sql(app, db_path):
    with closing(sqlite3.connect(db_path)) as connection, connection:
        with pytest.raises(sqlite3.IntegrityError, match="ck_cooling_centres_archival"):
            connection.execute(
                "INSERT INTO cooling_centres(name,capacity,is_open,deleted_at) VALUES('Fictional Open',1,1,?)",
                (TIMESTAMP,),
            )
        connection.execute(
            "INSERT INTO cooling_centres(name,capacity,is_open,deleted_at) VALUES('Fictional Closed',1,0,?)",
            (TIMESTAMP,),
        )
    before = snapshot(db_path)
    with closing(sqlite3.connect(db_path)) as connection, connection:
        with pytest.raises(sqlite3.IntegrityError, match="ck_cooling_centres_archival"):
            connection.execute("UPDATE cooling_centres SET is_open=1")
    assert snapshot(db_path) == before


def test_archival_revision_follows_emergency_flags(tmp_path):
    scripts = ScriptDirectory.from_config(migration_config(tmp_path / "unused.sqlite3"))
    assert scripts.get_revision(PREDECESSOR).down_revision == "hs_0004"
    selected = scripts.get_revision(REVISION)
    assert selected.down_revision == PREDECESSOR
    assert scripts.get_revision("hs_0007").down_revision == selected.revision
    assert selected.revision == "hs_0006"


def test_populated_upgrade_preserves_all_seven_entities_types_relationships_and_objects(
    historical,
):
    before = snapshot(historical)
    assert all(before["data"][table] for table in (*TABLES, "emergency_flags"))
    assert query(
        historical, "SELECT status,needs_reassignment FROM bookings ORDER BY id"
    ) == [("active", 0), ("cancelled", 0), ("active", 1)]
    roots = query(
        historical, "SELECT type,name,rootpage FROM sqlite_schema ORDER BY type,name"
    )
    statements = []
    protection = []

    def observe(connection, _cursor, sql, _parameters, _context, _many):
        raw = connection.connection.driver_connection
        protection.append(
            (
                raw.execute("PRAGMA foreign_keys").fetchone()[0],
                raw.execute("PRAGMA recursive_triggers").fetchone()[0],
            )
        )
        if (
            sql.lstrip()
            .upper()
            .startswith(("ALTER ", "CREATE ", "DROP ", "INSERT ", "UPDATE ", "DELETE "))
        ):
            assert raw.in_transaction
            statements.append(sql)

    event.listen(Engine, "before_cursor_execute", observe)
    try:
        upgrade(historical)
    finally:
        event.remove(Engine, "before_cursor_execute", observe)
    assert protection and set(protection) == {(1, 1)}
    assert len(statements) == 2
    assert statements[0].upper().startswith("ALTER TABLE COOLING_CENTRES ADD COLUMN")
    assert statements[1].upper().startswith("UPDATE ALEMBIC_VERSION")
    assert roots == query(
        historical, "SELECT type,name,rootpage FROM sqlite_schema ORDER BY type,name"
    )
    assert_preserved(before, snapshot(historical))
    assert_integrity(historical)


@pytest.mark.parametrize("stage", ["after_column_addition", "after_revision_update"])
def test_archival_migration_failure_rolls_back_schema_data_and_revision(
    historical, stage
):
    before, before_bytes = snapshot(historical), historical.read_bytes()
    reached = []

    def inject(connection, _cursor, sql, _parameters, _context, _many):
        selected = (
            sql.upper().startswith("ALTER TABLE COOLING_CENTRES")
            if stage == "after_column_addition"
            else sql.upper().startswith("UPDATE ALEMBIC_VERSION")
        )
        if selected:
            assert connection.connection.driver_connection.in_transaction
            reached.append(stage)
            raise RuntimeError("Injected archival migration failure")

    event.listen(Engine, "after_cursor_execute", inject)
    try:
        with pytest.raises(RuntimeError, match="Injected archival migration failure"):
            upgrade(historical)
    finally:
        event.remove(Engine, "after_cursor_execute", inject)
    assert reached == [stage]
    assert snapshot(historical) == before
    assert historical.read_bytes() == before_bytes


@pytest.mark.parametrize(
    "statement",
    [
        "CREATE TABLE unrelated(id INTEGER PRIMARY KEY)",
        "CREATE INDEX unrelated_idx ON cooling_centres(name)",
        "CREATE TRIGGER unrelated_trigger AFTER UPDATE ON cooling_centres BEGIN SELECT 1; END",
        "CREATE VIEW unrelated_view AS SELECT id FROM cooling_centres",
        "DROP INDEX idx_bookings_request",
        "DROP TRIGGER audit_logs_no_delete",
        "DROP TRIGGER emergency_flags_closed_are_final",
        "DROP INDEX idx_emergency_flags_one_open_per_request",
    ],
)
def test_archival_upgrade_rejects_unknown_or_incomplete_schema_without_changes(
    historical, statement
):
    with closing(sqlite3.connect(historical)) as connection, connection:
        connection.execute(statement)
    before, before_bytes = snapshot(historical), historical.read_bytes()
    with pytest.raises(RuntimeError, match="schema|incompatible|incomplete"):
        upgrade(historical)
    assert snapshot(historical) == before
    assert historical.read_bytes() == before_bytes


@pytest.mark.parametrize("mode", ["OFF", "MEMORY"])
def test_archival_upgrade_refuses_unsafe_journal_without_changes(historical, mode):
    before, before_bytes = snapshot(historical), historical.read_bytes()

    def configure(connection, _record):
        assert connection.execute(f"PRAGMA journal_mode={mode}").fetchone() == (
            mode.lower(),
        )

    event.listen(Engine, "connect", configure)
    try:
        with pytest.raises(RuntimeError, match="durable SQLite journal"):
            upgrade(historical)
    finally:
        event.remove(Engine, "connect", configure)
    assert snapshot(historical) == before
    assert historical.read_bytes() == before_bytes


def test_archival_upgrade_supports_wal_and_preserves_sequence(historical):
    with closing(sqlite3.connect(historical)) as connection:
        assert connection.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
    before = snapshot(historical)
    upgrade(historical)
    assert_preserved(before, snapshot(historical))
    assert query(historical, "SELECT name,seq FROM sqlite_sequence") == [
        ("support_requests", 999)
    ]
    assert_integrity(historical)


def test_archival_upgrade_rejects_corrupt_historical_records(historical):
    with closing(sqlite3.connect(historical)) as connection, connection:
        connection.execute("PRAGMA ignore_check_constraints=ON")
        connection.execute("UPDATE cooling_centres SET capacity=-1 WHERE id=5")
        connection.execute("PRAGMA ignore_check_constraints=OFF")
    before, before_bytes = snapshot(historical), historical.read_bytes()
    with pytest.raises(RuntimeError, match="integrity_check"):
        upgrade(historical)
    assert snapshot(historical) == before
    assert historical.read_bytes() == before_bytes


def test_historical_hs0005_registration_and_upgrade_preserve_records(historical):
    with closing(sqlite3.connect(historical)) as connection, connection:
        connection.execute("DROP TABLE alembic_version")
    before = snapshot(historical)
    adopt(historical)
    assert query(historical, "SELECT version_num FROM alembic_version") == [
        (PREDECESSOR,)
    ]
    registered = snapshot(historical)
    assert registered["data"]["cooling_centres"] == before["data"]["cooling_centres"]
    upgrade(historical)
    assert_preserved(registered, snapshot(historical))


def test_historical_archival_schema_registration_matches_hs0006(historical):
    db_path = historical
    upgrade(db_path)
    with closing(sqlite3.connect(db_path)) as connection, connection:
        connection.execute("DROP TABLE alembic_version")
    before = snapshot(db_path)
    adopt(db_path)
    assert query(db_path, "SELECT version_num FROM alembic_version") == [(REVISION,)]
    after = snapshot(db_path)
    for table in before["data"]:
        assert after["data"][table] == before["data"][table]
        assert after["types"][table] == before["types"][table]


def test_archival_migrated_schema_matches_fresh_orm_and_passes_startup(
    historical, tmp_path
):
    upgrade(historical)
    command.upgrade(migration_config(historical), "head")
    fresh = tmp_path / "fictional_fresh.sqlite3"
    app = create_app({"TESTING": True, "DATABASE": str(fresh)})
    app.extensions["heatshield_engine"].dispose()
    migrated_schema = {
        key: value
        for key, value in snapshot(historical)["schema"].items()
        if value[0] != "alembic_version"
    }
    assert migrated_schema == snapshot(fresh)["schema"]
    before, before_bytes = snapshot(historical), historical.read_bytes()
    app = create_app({"TESTING": True, "DATABASE": str(historical)})
    app.extensions["heatshield_engine"].dispose()
    assert snapshot(historical) == before
    assert historical.read_bytes() == before_bytes


def test_startup_rejects_hs0005_without_silent_migration(historical):
    before, before_bytes = snapshot(historical), historical.read_bytes()
    with pytest.raises(
        RuntimeError, match="incompatible or incomplete.*cooling_centres"
    ):
        create_app({"TESTING": True, "DATABASE": str(historical)})
    assert snapshot(historical) == before
    assert historical.read_bytes() == before_bytes
