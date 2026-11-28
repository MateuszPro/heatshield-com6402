"""Preserve maintenance durability when common writer settings are extracted.

Observe the real legacy migration on isolated fictional databases. Connection
defaults are deliberately weaker so the test cannot pass merely because this
SQLite build happens to start with the required settings.
"""

import sqlite3
from contextlib import closing

import pytest

from opening_hours_migration_helpers import query, snapshot
from scripts import migrate_legacy_database
from test_legacy_database_migration import TABLES, create_legacy


@pytest.mark.parametrize("journal_mode", ["delete", "wal"])
def test_legacy_writer_sets_full_durability_before_its_single_transaction(
    tmp_path, monkeypatch, journal_mode,
):
    path = create_legacy(tmp_path / "fictional_writer_durability.sqlite3")
    with closing(sqlite3.connect(path)) as setup:
        assert setup.execute(f"PRAGMA journal_mode={journal_mode}").fetchone() == (journal_mode,)
    before = snapshot(path)
    original_connect = sqlite3.connect
    target_uri = path.resolve().as_uri() + "?mode=rw"
    observations, statements, writers = [], [], []

    class ObservedConnection(sqlite3.Connection):
        def settings(self):
            return {
                name: super(ObservedConnection, self).execute(f"PRAGMA {name}").fetchone()[0]
                for name in ("foreign_keys", "recursive_triggers", "synchronous", "journal_mode")
            }

        def execute(self, statement, *args, **kwargs):
            if statement.strip().upper().startswith("BEGIN"):
                observations.append(("begin", self.in_transaction, self.settings()))
            return super().execute(statement, *args, **kwargs)

        def commit(self):
            observations.append(("commit", self.in_transaction, self.settings()))
            return super().commit()

    def connect(database, *args, **kwargs):
        if str(database) != target_uri:
            return original_connect(database, *args, **kwargs)
        assert "factory" not in kwargs
        raw = original_connect(database, *args, factory=ObservedConnection, **kwargs)
        # Initialise only this real writer; frozen references and readers retain
        # their normal behaviour. Production code must enable all three values.
        for statement in (
            "PRAGMA foreign_keys=OFF", "PRAGMA recursive_triggers=OFF",
            "PRAGMA synchronous=NORMAL",
        ):
            sqlite3.Connection.execute(raw, statement)
        assert raw.settings() == {
            "foreign_keys": 0, "recursive_triggers": 0,
            "synchronous": 1, "journal_mode": journal_mode,
        }
        raw.set_trace_callback(statements.append)
        writers.append(raw)
        return raw

    with monkeypatch.context() as patch:
        patch.setattr(migrate_legacy_database.sqlite3, "connect", connect)
        assert migrate_legacy_database.migrate(path) is True

    expected_settings = {
        "foreign_keys": 1, "recursive_triggers": 1,
        "synchronous": 2, "journal_mode": journal_mode,
    }
    assert len(writers) == 1
    assert observations == [
        ("begin", False, expected_settings), ("commit", True, expected_settings),
    ]
    boundaries = [
        statement.strip().upper() for statement in statements
        if statement.lstrip().split(None, 1)[0].upper() in {"BEGIN", "COMMIT", "ROLLBACK"}
    ]
    assert boundaries == ["BEGIN IMMEDIATE", "COMMIT"]
    operations = [statement.lstrip().split(None, 1)[0].upper() for statement in statements]
    mutations = [
        position for position, operation in enumerate(operations)
        if operation in {"CREATE", "DROP", "ALTER", "INSERT", "UPDATE", "DELETE", "REPLACE"}
    ]
    assert mutations, "Observe the real rebuild, not only a configured connection"
    assert operations.index("BEGIN") < min(mutations)
    assert max(mutations) < operations.index("COMMIT")

    # Read independently after the maintenance writer has closed. This is a
    # historical hs_0001 operation, not an upgrade to whichever revision is head.
    after = snapshot(path)
    assert after["data"]["alembic_version"] == [("hs_0001",)]
    for table in TABLES:
        columns = ",".join(f'"{name}"' for name in before["columns"][table])
        assert query(path, f'SELECT {columns} FROM "{table}" ORDER BY id') == before["data"][table]
    assert after["data"]["sqlite_sequence"] == before["data"]["sqlite_sequence"]
    assert query(path, "PRAGMA journal_mode") == [(journal_mode,)]
    assert query(path, "PRAGMA integrity_check") == [("ok",)]
    assert query(path, "PRAGMA foreign_key_check") == []
