"""Common SQLite writer settings, independent of Flask and SQLAlchemy.

Callers own connection creation, transaction boundaries and durability settings.
This module configures an idle raw DBAPI connection without beginning, committing
or rolling back a transaction.
"""


def configure_sqlite_writer(connection):
    """Enable foreign keys and verified recursive triggers before transactions."""
    if connection.in_transaction:
        raise RuntimeError("SQLite writer configuration requires an idle connection.")

    connection.execute("PRAGMA foreign_keys = ON")
    # REPLACE must invoke the existing immutable-history DELETE triggers too.
    connection.execute("PRAGMA recursive_triggers = ON")
    if connection.execute("PRAGMA recursive_triggers").fetchone() != (1,):
        raise RuntimeError(
            "SQLite recursive_triggers could not be enabled; refusing database access."
        )
