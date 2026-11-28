"""Refuse supported writers when recursive-trigger configuration cannot stick.

The fault adapter changes only the target connection's PRAGMA behaviour. Real
Flask/Alembic/maintenance code, SQLite storage and validation remain in use.
All databases contain fictional records and live in pytest's temporary folder.
"""

import sqlite3
from contextlib import closing

import pytest
from alembic import command

from backend.heatshield_api import create_app
from opening_hours_migration_helpers import create_historical_database, migration_config, snapshot
from scripts.migrate_legacy_database import migrate
from scripts.stamp_current_schema import adopt
from test_legacy_database_migration import create_legacy


ERROR = "SQLite recursive_triggers could not be enabled; refusing database access."
MUTATIONS = {"BEGIN", "CREATE", "DROP", "ALTER", "INSERT", "UPDATE", "DELETE", "REPLACE", "VACUUM", "REINDEX"}


def current_database(path):
    app = create_app({"TESTING": True, "DATABASE": str(path)})
    app.extensions["heatshield_engine"].dispose()
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "INSERT INTO audit_logs (action,entity_type,entity_id,staff_user_id,created_at) "
            "VALUES ('request.updated','support_request',1,'fictional-staff','2026-11-27T12:00:00Z')"
        )
    return path


@pytest.mark.parametrize("entry_point", ["flask", "alembic", "registration", "legacy"])
@pytest.mark.parametrize("failure", ["ignored-enable", "unavailable-readback"])
def test_writer_refuses_unverified_recursive_triggers_before_any_transaction(
    tmp_path, monkeypatch, entry_point, failure,
):
    path = tmp_path / "fictional_unverified_history.sqlite3"
    if entry_point == "alembic":
        create_historical_database(path)
    elif entry_point == "legacy":
        create_legacy(path)
    else:
        current_database(path)
    before, original_bytes = snapshot(path), path.read_bytes()
    calls, statements, connections = [], [], []
    original_connect = sqlite3.connect
    writer_targets = {str(path.resolve()), path.resolve().as_uri() + "?mode=rw"}

    class UnconfigurableConnection(sqlite3.Connection):
        def execute(self, statement, *args, **kwargs):
            normal = "".join(statement.upper().split()).rstrip(";")
            if normal == "PRAGMARECURSIVE_TRIGGERS=ON":
                assert not self.in_transaction
                calls.append("enable")
                # Simulate a runtime silently ignoring this connection setting.
                return self.cursor()
            if normal == "PRAGMARECURSIVE_TRIGGERS":
                assert not self.in_transaction
                calls.append("verify")
                if failure == "unavailable-readback":
                    # Unsupported PRAGMAs may have no result row. Return a real
                    # SQLite cursor rather than a mocked business operation.
                    return super().execute("SELECT 0 WHERE 0")
            return super().execute(statement, *args, **kwargs)

    def connect(database, *args, **kwargs):
        target_writer = str(database) in writer_targets
        if target_writer:
            assert "factory" not in kwargs
            kwargs["factory"] = UnconfigurableConnection
        raw = original_connect(database, *args, **kwargs)
        if target_writer:
            # Make the simulated failure independent of SQLite's build default.
            sqlite3.Connection.execute(raw, "PRAGMA recursive_triggers=OFF")
            raw.set_trace_callback(statements.append)
            connections.append(raw)
        return raw

    try:
        with monkeypatch.context() as patch:
            # SQLAlchemy uses dbapi2; the legacy utility uses sqlite3 directly.
            # Read-only registration preflight and in-memory schemas are excluded.
            patch.setattr(sqlite3, "connect", connect)
            patch.setattr(sqlite3.dbapi2, "connect", connect)
            with pytest.raises(RuntimeError, match="recursive_triggers could not be enabled") as rejected:
                if entry_point == "flask":
                    create_app({"TESTING": True, "DATABASE": str(path)})
                elif entry_point == "alembic":
                    command.upgrade(migration_config(path), "hs_0004")
                elif entry_point == "registration":
                    adopt(path)
                else:
                    migrate(path)
            assert str(rejected.value) == ERROR
    finally:
        # Failed connect hooks must not leave test-owned handles open on Windows.
        for connection in connections:
            connection.close()

    assert len(connections) == 1, "The actual business writer must encounter the injected fault"
    assert calls == ["enable", "verify"], "Setting the PRAGMA alone is insufficient"
    assert not [sql for sql in statements if sql.lstrip().split(None, 1)[0].upper() in MUTATIONS]
    assert snapshot(path) == before
    assert path.read_bytes() == original_bytes
