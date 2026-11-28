"""Require recursive history protection on supported business-writing connections.

These tests observe real configured connections without setting the pragma.
Reference databases in memory and read-only inspection handles are not writers.
All files are isolated fictional fixtures; no demonstration database is opened.
"""

import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy import event
from sqlalchemy.engine import Engine

from backend.heatshield_api import create_app
from opening_hours_migration_helpers import (
    create_historical_database, migration_config, query, snapshot,
)
from scripts import migrate_legacy_database
from scripts.stamp_current_schema import adopt
from test_legacy_database_migration import TABLES, create_legacy


WRITE_OPERATIONS = {"CREATE", "DROP", "ALTER", "INSERT", "UPDATE", "DELETE", "REPLACE"}


def operation(statement):
    return statement.lstrip().split(None, 1)[0].upper()


def observe_settings(raw, statement):
    return {
        "operation": operation(statement),
        "recursive_triggers": raw.execute("PRAGMA recursive_triggers").fetchone()[0],
        "foreign_keys": raw.execute("PRAGMA foreign_keys").fetchone()[0],
    }


@contextmanager
def observe_sqlalchemy_writer(path):
    """Observe after connect configuration, before the real transaction/write."""
    observations = []

    def inspect(connection, _cursor, statement, _parameters, _context, _many):
        database = connection.engine.url.database
        if (database and Path(database).resolve() == Path(path).resolve()
                and operation(statement) in WRITE_OPERATIONS | {"BEGIN"}):
            observations.append(observe_settings(connection.connection.driver_connection, statement))

    event.listen(Engine, "before_cursor_execute", inspect)
    try:
        yield observations
    finally:
        event.remove(Engine, "before_cursor_execute", inspect)


def assert_writer_configured(observations, *, writes=True):
    assert observations, "The real business connection must have been observed"
    assert any(row["operation"] == "BEGIN" for row in observations)
    if writes:
        assert any(row["operation"] in WRITE_OPERATIONS for row in observations)
    assert {row["foreign_keys"] for row in observations} == {1}
    assert {row["recursive_triggers"] for row in observations} == {1}, (
        "Supported writers must enable recursive_triggers before beginning work; "
        f"observed {sorted({row['recursive_triggers'] for row in observations})}"
    )


def assert_integrity(path):
    assert query(path, "PRAGMA integrity_check") == [("ok",)]
    assert query(path, "PRAGMA foreign_key_check") == []


@pytest.mark.parametrize("existing", [False, True], ids=["fresh-startup", "existing-startup"])
def test_application_startup_configures_recursive_triggers_before_schema_work(tmp_path, existing):
    path = tmp_path / "fictional_startup.sqlite3"
    if existing:
        initial = create_app({"TESTING": True, "DATABASE": str(path)})
        initial.extensions["heatshield_engine"].dispose()
        before = path.read_bytes()
    with observe_sqlalchemy_writer(path) as observations:
        app = create_app({"TESTING": True, "DATABASE": str(path)})
        app.extensions["heatshield_engine"].dispose()
    assert query(path, "SELECT count(*) FROM audit_logs") == [(0,)]
    assert_integrity(path)
    if existing:
        assert path.read_bytes() == before
    assert_writer_configured(observations, writes=not existing)


def test_independent_and_reopened_application_writers_enable_recursive_triggers(app, db_path):
    engine = app.extensions["heatshield_engine"]
    with observe_sqlalchemy_writer(db_path) as observations:
        with engine.connect() as first, engine.connect() as second:
            first_raw = first.connection.driver_connection
            second_raw = second.connection.driver_connection
            assert first_raw is not second_raw
            settings = [observe_settings(raw, "BEGIN") for raw in (first_raw, second_raw)]
            for connection, name in ((first, "Fictional First Hall"), (second, "Fictional Second Hall")):
                with connection.execution_options(heatshield_write=True).begin():
                    connection.exec_driver_sql(
                        "INSERT INTO cooling_centres (name,capacity) VALUES (?,10)", (name,),
                    )
        engine.dispose()
        with engine.connect() as reopened:
            assert reopened.connection.driver_connection not in (first_raw, second_raw)
            settings.append(observe_settings(reopened.connection.driver_connection, "BEGIN"))
            with reopened.execution_options(heatshield_write=True).begin():
                reopened.exec_driver_sql(
                    "INSERT INTO cooling_centres (name,capacity) VALUES ('Fictional Reopened Hall',10)"
                )
    assert query(db_path, "SELECT name,capacity FROM cooling_centres ORDER BY id") == [
        ("Fictional First Hall", 10), ("Fictional Second Hall", 10), ("Fictional Reopened Hall", 10),
    ]
    assert_integrity(db_path)
    assert_writer_configured(observations)
    assert {row["recursive_triggers"] for row in settings} == {1}


def test_alembic_upgrade_writer_enables_recursive_triggers_and_preserves_history(tmp_path):
    path = create_historical_database(tmp_path / "fictional_upgrade.sqlite3")
    before = snapshot(path)
    config = migration_config(path)
    # Keep this historical preservation fixture pinned. Future revisions may
    # legitimately add columns; the general current-schema test follows head.
    with observe_sqlalchemy_writer(path) as observations:
        command.upgrade(config, "hs_0004")
    after = snapshot(path)
    assert after["data"]["alembic_version"] == [("hs_0004",)]
    for table in ("audit_logs", "duplicate_reviews", "support_requests", "bookings", "ai_suggestions", "sqlite_sequence"):
        assert after["data"][table] == before["data"][table], table
        assert after["types"][table] == before["types"][table], table
    assert_integrity(path)
    assert_writer_configured(observations)


def test_registration_writer_enables_recursive_triggers_without_changing_business_records(app, db_path):
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute(
            "INSERT INTO audit_logs (action,entity_type,entity_id,staff_user_id,created_at) "
            "VALUES ('request.updated','support_request',1,'fictional-staff','2026-11-27T12:00:00Z')"
        )
    before = snapshot(db_path)
    with observe_sqlalchemy_writer(db_path) as observations:
        adopt(db_path)
    after = snapshot(db_path)
    head = ScriptDirectory.from_config(migration_config(db_path)).get_current_head()
    assert after["data"]["alembic_version"] == [(head,)]
    for table in before["data"]:
        assert after["data"][table] == before["data"][table], table
        assert after["types"][table] == before["types"][table], table
    assert_integrity(db_path)
    assert_writer_configured(observations)


def test_legacy_maintenance_writer_enables_recursive_triggers_before_rebuilding(tmp_path, monkeypatch):
    path = create_legacy(tmp_path / "fictional_legacy.sqlite3")
    before = snapshot(path)
    observations = []
    original_connect = sqlite3.connect
    target_uri = path.resolve().as_uri() + "?mode=rw"

    class ObservedConnection(sqlite3.Connection):
        def record(self, statement):
            if operation(statement) in WRITE_OPERATIONS | {"BEGIN"}:
                # Use the base implementation so observation never recurses.
                observations.append({
                    "operation": operation(statement),
                    "recursive_triggers": super().execute("PRAGMA recursive_triggers").fetchone()[0],
                    "foreign_keys": super().execute("PRAGMA foreign_keys").fetchone()[0],
                })

        def execute(self, statement, *args, **kwargs):
            self.record(statement)
            return super().execute(statement, *args, **kwargs)

        def executemany(self, statement, *args, **kwargs):
            self.record(statement)
            return super().executemany(statement, *args, **kwargs)

    def connect(database, *args, **kwargs):
        if str(database) == target_uri:
            assert "factory" not in kwargs
            kwargs["factory"] = ObservedConnection
        return original_connect(database, *args, **kwargs)

    # This wraps only the real legacy business writer. In-memory frozen schema
    # construction and independent read-only inspection retain normal handles.
    monkeypatch.setattr(migrate_legacy_database.sqlite3, "connect", connect)
    assert migrate_legacy_database.migrate(path) is True
    assert query(path, "SELECT version_num FROM alembic_version") == [("hs_0001",)]
    for table in TABLES:
        columns = ",".join(f'"{name}"' for name in before["columns"][table])
        assert query(path, f'SELECT {columns} FROM "{table}" ORDER BY id') == before["data"][table]
    assert query(path, "SELECT name,seq FROM sqlite_sequence") == before["data"]["sqlite_sequence"]
    assert_integrity(path)
    assert_writer_configured(observations)


def test_seed_maintenance_command_uses_a_recursively_protected_writer(app, db_path):
    with observe_sqlalchemy_writer(db_path) as observations:
        result = app.test_cli_runner().invoke(args=["seed-centres"])
    assert result.exit_code == 0, result.output
    assert query(db_path, "SELECT name,capacity FROM cooling_centres ORDER BY id") == [
        ("Cooling Centre A", 10), ("Cooling Centre B", 15), ("Cooling Centre C", 8),
    ]
    assert query(db_path, "SELECT count(*) FROM audit_logs") == [(0,)]
    assert_integrity(db_path)
    assert_writer_configured(observations)
