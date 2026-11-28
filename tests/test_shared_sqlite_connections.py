"""The shared writer policy does not acquire framework or transaction ownership."""

import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from backend.sqlite_connections import configure_sqlite_writer


@pytest.mark.parametrize("isolation_level", [None, ""])
def test_writer_settings_preserve_connection_policy_and_application_functions(isolation_level):
    """Enable integrity settings without altering caller-specific configuration."""
    with closing(sqlite3.connect(":memory:", isolation_level=isolation_level)) as connection:
        connection.execute("PRAGMA foreign_keys=OFF")
        connection.execute("PRAGMA recursive_triggers=OFF")
        connection.execute("PRAGMA synchronous=NORMAL")
        connection.create_function("fictional_application_function", 0, lambda: "retained")
        original_journal = connection.execute("PRAGMA journal_mode").fetchone()
        statements = []
        connection.set_trace_callback(statements.append)

        configure_sqlite_writer(connection)
        configure_sqlite_writer(connection)  # Reconfiguration of an idle writer is harmless.

        assert connection.execute("PRAGMA foreign_keys").fetchone() == (1,)
        assert connection.execute("PRAGMA recursive_triggers").fetchone() == (1,)
        assert connection.execute("PRAGMA synchronous").fetchone() == (1,)
        assert connection.execute("PRAGMA journal_mode").fetchone() == original_journal
        assert connection.execute("SELECT fictional_application_function()").fetchone() == ("retained",)
        assert connection.isolation_level == isolation_level
        assert not connection.in_transaction
        assert not [
            statement for statement in statements
            if statement.split(None, 1)[0].upper() in {"BEGIN", "COMMIT", "ROLLBACK"}
        ]


def test_writer_configuration_refuses_active_transaction_without_touching_caller_work():
    """An incorrectly timed setup call must neither commit nor discard a write."""
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as connection:
        connection.execute("PRAGMA foreign_keys=OFF")
        connection.execute("PRAGMA recursive_triggers=OFF")
        connection.execute("CREATE TABLE fictional_work (id INTEGER PRIMARY KEY)")
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("INSERT INTO fictional_work VALUES (1)")
        statements = []
        connection.set_trace_callback(statements.append)

        with pytest.raises(RuntimeError, match="requires an idle connection"):
            configure_sqlite_writer(connection)

        assert statements == []
        assert connection.in_transaction
        assert connection.execute("SELECT id FROM fictional_work").fetchall() == [(1,)]
        assert connection.execute("PRAGMA foreign_keys").fetchone() == (0,)
        assert connection.execute("PRAGMA recursive_triggers").fetchone() == (0,)
        connection.rollback()
        assert connection.execute("SELECT id FROM fictional_work").fetchall() == []


def test_shared_utilities_import_without_initialising_flask_or_sqlalchemy():
    """Use a clean interpreter because pytest fixtures already import Flask."""
    script = """
import sys
from backend.sqlite_connections import configure_sqlite_writer
from backend.timestamps import next_version, utc_now
assert callable(configure_sqlite_writer)
assert callable(next_version)
assert callable(utc_now)
assert 'backend.heatshield_api' not in sys.modules
assert not any(name == 'flask' or name.startswith('flask.') for name in sys.modules)
assert not any(name == 'sqlalchemy' or name.startswith('sqlalchemy.') for name in sys.modules)
"""
    result = subprocess.run(
        [sys.executable, "-B", "-c", script],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
