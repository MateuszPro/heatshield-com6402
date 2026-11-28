"""Verify booking indexes within the combined hs_0004 migration from hs_0003.

Historical records come from the frozen hs_0003 fixture. Only isolated fictional
databases are used; expected historical schemas never come from current models.
"""

import re
import sqlite3
from contextlib import closing, contextmanager

import pytest
from alembic import command
from sqlalchemy import event
from sqlalchemy.engine import Engine

from backend.heatshield_api import create_app
from backend.heatshield_api.db import normalise_schema_sql
from db_migrations.versions.hs_0004_opening_hours_and_booking_indexes import INDEX_DDL
from opening_hours_migration_helpers import (
    CREATED,
    HISTORICAL_REVISION,
    HOURS_CASES,
    TABLES,
    UPDATED,
    create_historical_database,
    migration_config,
    query,
    snapshot,
)
from scripts.stamp_current_schema import adopt
from test_booking_index_schema import assert_index
from test_opening_hours_migration import assert_hours_preserved


PREVIOUS = "hs_0003"
REVISION = "hs_0004"
INDEX_NAMES = tuple(statement.split()[2] for statement in INDEX_DDL)


@pytest.fixture
def predecessor_database(tmp_path):
    path = create_historical_database(tmp_path / "fictional_index_predecessor.sqlite3")
    assert query(path, "SELECT version_num FROM alembic_version") == [(PREVIOUS,)]
    assert "opening_hours" in snapshot(path)["columns"]["cooling_centres"]
    return path


def normal_sql(statement):
    return " ".join(statement.replace('"', "").split()).upper()


def assert_integrity(path):
    assert query(path, "PRAGMA integrity_check") == [("ok",)]
    assert query(path, "PRAGMA foreign_key_check") == []


def assert_only_hours_and_indexes_changed(before, after):
    """Permit the exact hours conversion and three indexes, preserving all else."""
    assert_hours_preserved(before, after, REVISION)
    index_objects = {
        ("index", statement.split()[2]): ("bookings", normalise_schema_sql(statement))
        for statement in INDEX_DDL
    }
    assert set(after["schema"]) == set(before["schema"]) | set(index_objects)
    for key, expected in index_objects.items():
        assert after["schema"][key] == expected
    assert {
        key: value
        for key, value in after["schema"].items()
        if key not in index_objects and key != ("table", "cooling_centres")
    } == {
        key: value
        for key, value in before["schema"].items()
        if key != ("table", "cooling_centres")
    }
    assert {
        key: value
        for key, value in after["raw_schema"].items()
        if key not in index_objects and key != ("table", "cooling_centres")
    } == {
        key: value
        for key, value in before["raw_schema"].items()
        if key != ("table", "cooling_centres")
    }
    old_columns = before["columns"]["cooling_centres"]
    new_columns = after["columns"]["cooling_centres"]
    old_rows = {
        row[old_columns.index("id")]: dict(zip(old_columns, row))
        for row in before["data"]["cooling_centres"]
    }
    for row in after["data"]["cooling_centres"]:
        centre = dict(zip(new_columns, row))
        opens, closes = centre["opens_at_minutes"], centre["closes_at_minutes"]
        reconstructed = (
            None
            if opens is None
            else (
                f"{opens // 60:02d}:{opens % 60:02d}-{closes // 60:02d}:{closes % 60:02d}"
            )
        )
        assert reconstructed == old_rows[centre["id"]]["opening_hours"]


@contextmanager
def observe_foreign_keys():
    enabled = []

    def inspect(connection, _cursor, _sql, _parameters, _context, _many):
        value = connection.connection.driver_connection.execute(
            "PRAGMA foreign_keys"
        ).fetchone()[0]
        enabled.append(value)
        assert value == 1, (
            "Foreign-key enforcement must remain enabled throughout migration."
        )

    for event_name in ("before_cursor_execute", "after_cursor_execute"):
        event.listen(Engine, event_name, inspect)
    try:
        yield enabled
    finally:
        for event_name in ("before_cursor_execute", "after_cursor_execute"):
            event.remove(Engine, event_name, inspect)


def test_populated_combined_migration_adds_only_hours_and_the_three_indexes(
    predecessor_database,
):
    path = predecessor_database
    before = snapshot(path)
    assert all(before["data"][table] for table in TABLES)
    with observe_foreign_keys() as checks:
        command.upgrade(migration_config(path), REVISION)
    assert checks
    assert_only_hours_and_indexes_changed(before, snapshot(path))
    assert query(
        path, "SELECT status,needs_reassignment FROM bookings ORDER BY id"
    ) == [
        ("active", 0),
        ("cancelled", 0),
        ("active", 1),
    ]
    assert_integrity(path)

    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        for name, columns, predicate in (
            ("idx_bookings_active_centre", ["centre_id"], ("status", "=", "'active'")),
            ("idx_bookings_request", ["request_id"], ()),
            ("idx_bookings_reassignment", ["id"], ("needs_reassignment", "=", "1")),
        ):
            assert_index(db, name, columns, unique=False, predicate=predicate)
        assert_index(
            db,
            "idx_bookings_one_active_per_request",
            ["request_id"],
            unique=True,
            predicate=("status", "=", "'active'"),
        )


def test_migrated_active_uniqueness_still_rejects_a_second_active_booking(
    predecessor_database,
):
    path = predecessor_database
    command.upgrade(migration_config(path), REVISION)
    before, original_bytes = snapshot(path), path.read_bytes()
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint failed"):
            db.execute(
                "INSERT INTO bookings (request_id,centre_id,created_at,updated_at) VALUES (3,17,?,?)",
                (CREATED, UPDATED),
            )
        db.rollback()
    assert snapshot(path) == before
    assert path.read_bytes() == original_bytes


@pytest.mark.parametrize("stage", [*INDEX_NAMES, "revision_update"])
def test_index_failure_rolls_back_every_index_record_and_revision(
    predecessor_database, stage
):
    path = predecessor_database
    before, original_bytes = snapshot(path), path.read_bytes()
    injected = []

    def inject(connection, _cursor, sql, _parameters, _context, _many):
        normal = normal_sql(sql)
        matches = (
            normal.startswith(f"CREATE INDEX {stage.upper()} ")
            if stage != "revision_update"
            else bool(re.match(r"UPDATE (?:MAIN\.)?ALEMBIC_VERSION\s", normal))
        )
        if matches:
            assert connection.connection.driver_connection.in_transaction
            injected.append(stage)
            raise RuntimeError(f"Injected index migration failure: {stage}")

    event.listen(Engine, "after_cursor_execute", inject)
    try:
        with pytest.raises(
            RuntimeError, match=f"Injected index migration failure: {stage}"
        ):
            command.upgrade(migration_config(path), REVISION)
    finally:
        event.remove(Engine, "after_cursor_execute", inject)
    assert injected == [stage]
    assert snapshot(path) == before
    assert path.read_bytes() == original_bytes
    assert_integrity(path)


@pytest.mark.parametrize(
    "change",
    [
        "CREATE TABLE fictional_extra (id INTEGER PRIMARY KEY)",
        "CREATE VIEW fictional_bookings AS SELECT id FROM bookings",
        "CREATE INDEX fictional_booking_centre ON bookings(centre_id)",
        "CREATE TRIGGER fictional_booking_trigger AFTER UPDATE ON bookings BEGIN SELECT 1; END",
        "DROP INDEX idx_bookings_one_active_per_request",
        "DROP TRIGGER audit_logs_no_delete",
    ],
)
def test_index_migration_rejects_unrecognised_schema_before_any_writes(
    predecessor_database, change
):
    path = predecessor_database
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(change)
    before, original_bytes = snapshot(path), path.read_bytes()
    mutations = []

    def observe(_connection, _cursor, sql, _parameters, _context, _many):
        if normal_sql(sql).startswith(
            (
                "CREATE ",
                "DROP ",
                "ALTER ",
                "INSERT ",
                "UPDATE ",
                "DELETE ",
                "REPLACE ",
                "VACUUM",
                "REINDEX ",
            )
        ):
            mutations.append(sql)

    event.listen(Engine, "before_cursor_execute", observe)
    try:
        with pytest.raises(RuntimeError, match="schema|incompatible|incomplete"):
            command.upgrade(migration_config(path), REVISION)
    finally:
        event.remove(Engine, "before_cursor_execute", observe)
    assert mutations == []
    assert snapshot(path) == before
    assert path.read_bytes() == original_bytes


def test_late_index_failure_rolls_back_hours_conversion_and_indexes_to_hs0003(tmp_path):
    path = create_historical_database(tmp_path / "fictional_chain_failure.sqlite3")
    before, original_bytes = snapshot(path), path.read_bytes()
    injected = []

    def inject(connection, _cursor, sql, _parameters, _context, _many):
        if normal_sql(sql).startswith("CREATE INDEX IDX_BOOKINGS_REQUEST "):
            assert connection.connection.driver_connection.in_transaction
            assert connection.exec_driver_sql(
                "SELECT version_num FROM alembic_version"
            ).fetchall() == [(PREVIOUS,)]
            assert connection.exec_driver_sql(
                "SELECT opens_at_minutes,closes_at_minutes FROM cooling_centres WHERE id=5"
            ).fetchall() == [(540, 1080)]
            injected.append(sql)
            raise RuntimeError(
                "Injected failure after structured hours and the second booking index"
            )

    event.listen(Engine, "after_cursor_execute", inject)
    try:
        with pytest.raises(
            RuntimeError, match="Injected failure after structured hours"
        ):
            command.upgrade(migration_config(path), REVISION)
    finally:
        event.remove(Engine, "after_cursor_execute", inject)
    assert len(injected) == 1
    assert snapshot(path) == before
    assert path.read_bytes() == original_bytes
    assert query(path, "SELECT version_num FROM alembic_version") == [
        (HISTORICAL_REVISION,)
    ]
    assert_integrity(path)


def assert_combined_migration_preserves_business_records(before, after):
    assert_only_hours_and_indexes_changed(before, after)
    for table in (*TABLES, "sqlite_sequence"):
        if table == "cooling_centres":
            continue
        assert after["data"][table] == before["data"][table], table
        assert after["types"][table] == before["types"][table], table
    assert after["data"]["alembic_version"] == [(REVISION,)]
    assert after["foreign_keys"] == before["foreign_keys"]
    assert after["user_version"] == before["user_version"]
    old_centres = dict(
        zip(
            [row[0] for row in before["data"]["cooling_centres"]],
            before["data"]["cooling_centres"],
        )
    )
    new_columns = after["columns"]["cooling_centres"]
    for row in after["data"]["cooling_centres"]:
        centre = dict(zip(new_columns, row))
        old = dict(zip(before["columns"]["cooling_centres"], old_centres[centre["id"]]))
        historical, opens, closes = HOURS_CASES[centre["id"]]
        assert old.pop("opening_hours") == historical
        assert centre == {**old, "opens_at_minutes": opens, "closes_at_minutes": closes}
    assert set(old_centres) == {row[0] for row in after["data"]["cooling_centres"]}


def test_combined_migration_matches_fresh_orm_and_fresh_alembic_schema(tmp_path):
    migrated = create_historical_database(tmp_path / "fictional_complete_chain.sqlite3")
    before = snapshot(migrated)
    command.upgrade(migration_config(migrated), REVISION)
    assert_combined_migration_preserves_business_records(before, snapshot(migrated))
    fresh_alembic = tmp_path / "fictional_fresh_hs0004.sqlite3"
    command.upgrade(migration_config(fresh_alembic), REVISION)
    fresh_orm = tmp_path / "fictional_fresh_orm.sqlite3"
    app = create_app({"TESTING": True, "DATABASE": str(fresh_orm)})
    app.extensions["heatshield_engine"].dispose()

    def schema(path):
        return {
            key: value
            for key, value in snapshot(path)["schema"].items()
            if value[0] != "alembic_version"
        }

    assert schema(migrated) == schema(fresh_alembic)
    # The combined migration remains pinned; current ORM comparison follows head.
    for path in (migrated, fresh_alembic):
        command.upgrade(migration_config(path), "head")
    assert schema(migrated) == schema(fresh_alembic) == schema(fresh_orm)
    for path in (migrated, fresh_alembic, fresh_orm):
        assert_integrity(path)
    after, original_bytes = snapshot(migrated), migrated.read_bytes()
    app = create_app({"TESTING": True, "DATABASE": str(migrated)})
    app.extensions["heatshield_engine"].dispose()
    assert snapshot(migrated) == after
    assert migrated.read_bytes() == original_bytes


def test_historical_registration_then_combined_migration_preserves_records(tmp_path):
    path = create_historical_database(tmp_path / "fictional_registered_chain.sqlite3")
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DROP TABLE alembic_version")
    before_registration = snapshot(path)
    adopt(path)
    registered = snapshot(path)
    assert registered["data"]["alembic_version"] == [(HISTORICAL_REVISION,)]
    for table in (*TABLES, "sqlite_sequence"):
        assert registered["data"][table] == before_registration["data"][table]
        assert registered["types"][table] == before_registration["types"][table]
    command.upgrade(migration_config(path), REVISION)
    assert_combined_migration_preserves_business_records(registered, snapshot(path))
    assert_integrity(path)


def test_repeated_completed_upgrade_does_not_change_schema_or_records(
    predecessor_database,
):
    path = predecessor_database
    command.upgrade(migration_config(path), REVISION)
    before, original_bytes = snapshot(path), path.read_bytes()
    command.upgrade(migration_config(path), REVISION)
    assert snapshot(path) == before
    assert path.read_bytes() == original_bytes


def test_automatic_downgrade_is_rejected_without_changing_the_database(
    predecessor_database,
):
    path = predecessor_database
    command.upgrade(migration_config(path), REVISION)
    before, original_bytes = snapshot(path), path.read_bytes()
    with pytest.raises(RuntimeError, match="Refusing automatic downgrade"):
        command.downgrade(migration_config(path), PREVIOUS)
    assert snapshot(path) == before
    assert path.read_bytes() == original_bytes
