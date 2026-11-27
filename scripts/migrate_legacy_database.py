"""Upgrade the complete pre-ORM HeatShield SQLite database without losing data.

The recognised legacy schema is frozen from main, rather than guessed from
table names. Temporary copies keep every original value while the five tables
are rebuilt to Alembic's frozen baseline. One explicit transaction covers
validation, copying, integrity checks and revision registration. Django's
database and unknown schema versions are never adopted by this command.
"""

import argparse
import sqlite3
from contextlib import closing
from pathlib import Path

from backend.heatshield_api.db import normalise_schema_sql
from backend.sqlite_connections import configure_sqlite_writer
from db_migrations.versions.hs_0001_initial_schema import BASELINE_DDL, revision

BASELINE_REVISION = revision
LEGACY_SCHEMA = Path(__file__).resolve().parents[1] / "db_migrations" / "legacy_schema.sql"
# Parents precede children when copying back; reverse order is safe for DROP.
TABLES = ("audit_logs", "cooling_centres", "support_requests", "bookings", "duplicate_reviews")
NEW_COLUMNS = {
    "support_requests": ("description", "deleted_at"),
    "cooling_centres": ("area", "opening_hours"),
}
VERSION_DDL = (
    "CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL, "
    "CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num))"
)


def _schema(connection):
    """Include constraints, indexes, trigger bodies and internal schema objects."""
    return {
        (kind, name): (table, normalise_schema_sql(sql) if sql else None)
        for kind, name, table, sql in connection.execute(
            "SELECT type, name, tbl_name, sql FROM main.sqlite_schema"
        )
    }


def _expected_schemas():
    """Build reference schemas in memory, never in the selected database."""
    with closing(sqlite3.connect(":memory:")) as legacy:
        legacy.executescript(LEGACY_SCHEMA.read_text(encoding="utf-8"))
        legacy_schema = _schema(legacy)
    with closing(sqlite3.connect(":memory:")) as baseline:
        for statement in BASELINE_DDL:
            baseline.execute(statement)
        baseline_schema = _schema(baseline)
        baseline.execute(VERSION_DDL)
        registered_schema = _schema(baseline)
    return legacy_schema, baseline_schema, registered_schema


def _validate_schema(connection, expected):
    actual = _schema(connection)
    if actual != expected:
        raise RuntimeError(
            "The database schema is incompatible or incomplete. Only the complete "
            "legacy version 2 or the registered hs_0001 schema is supported."
        )


def _validate_integrity(connection):
    if connection.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise RuntimeError("SQLite integrity_check failed; migration refused.")
    if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise RuntimeError("Foreign key violations found; migration refused.")


def _sequence(connection):
    """Reject damaged sequence metadata instead of silently reusing old IDs."""
    rows = connection.execute("SELECT name, seq FROM main.sqlite_sequence").fetchall()
    maximum = connection.execute("SELECT max(id) FROM main.support_requests").fetchone()[0]
    if rows:
        if (len(rows) != 1 or rows[0][0] != "support_requests"
                or type(rows[0][1]) is not int or rows[0][1] < max(maximum or 0, 0)):
            raise RuntimeError("Invalid auto-increment sequence; migration refused.")
    elif maximum is not None:
        raise RuntimeError("Missing auto-increment sequence; migration refused.")
    return rows


def _assert_preserved(connection, table, columns):
    """Compare counts, values and SQLite storage types without logging records."""
    original = f'temp."legacy_{table}"'
    current = f'main."{table}"'
    old_count = connection.execute(f"SELECT count(*) FROM {original}").fetchone()[0]
    new_count = connection.execute(f"SELECT count(*) FROM {current}").fetchone()[0]
    differences = " OR ".join(
        f'new."{column}" IS NOT old."{column}" '
        f'OR typeof(new."{column}") != typeof(old."{column}")'
        for column in columns
    )
    changed = connection.execute(
        f"SELECT 1 FROM {current} AS new LEFT JOIN {original} AS old "
        f"ON new.id = old.id WHERE old.id IS NULL OR {differences} LIMIT 1"
    ).fetchone()
    if old_count != new_count or changed is not None:
        raise RuntimeError(f"Record preservation check failed for {table}.")


def _rebuild(connection):
    sequence = _sequence(connection)
    columns = {}
    for table in TABLES:
        columns[table] = [row[1] for row in connection.execute(f'PRAGMA main.table_info("{table}")')]
        names = ", ".join(f'"{column}"' for column in columns[table])
        # No declared types: these copies preserve SQLite storage types without
        # applying affinity or converting unusual historical values.
        connection.execute(f'CREATE TEMP TABLE "legacy_{table}" ({names})')
        connection.execute(
            f'INSERT INTO temp."legacy_{table}" SELECT {names} FROM main."{table}"'
        )
        _assert_preserved(connection, table, columns[table])

    # Removing children first allows foreign keys to remain ON throughout.
    # DROP removes each table's triggers; INSERT restores history verbatim.
    # No executescript here: it could commit the transaction prematurely.
    for table in reversed(TABLES):
        connection.execute(f'DROP TABLE main."{table}"')
    for statement in BASELINE_DDL:
        connection.execute(statement)
    for table in TABLES:
        names = ", ".join(f'"{column}"' for column in columns[table])
        connection.execute(
            f'INSERT INTO main."{table}" ({names}) SELECT {names} FROM temp."legacy_{table}"'
        )
        _assert_preserved(connection, table, columns[table])
        for column in NEW_COLUMNS.get(table, ()):
            if connection.execute(
                f'SELECT 1 FROM main."{table}" WHERE "{column}" IS NOT NULL LIMIT 1'
            ).fetchone() is not None:
                raise RuntimeError(f"Unexpected backfill for {table}.{column}.")

    # INSERT SELECT can create a zero sequence even for an empty request table.
    # Restore the original row (or its absence), including deleted high IDs.
    connection.execute("DELETE FROM main.sqlite_sequence")
    connection.executemany("INSERT INTO main.sqlite_sequence (name, seq) VALUES (?, ?)", sequence)
    if _sequence(connection) != sequence:
        raise RuntimeError("Auto-increment sequence preservation check failed.")


def _register_revision(connection):
    # Use Alembic's standard table on this same locked connection. Calling a
    # separate stamp command would split the migration into two transactions.
    connection.execute(VERSION_DDL)
    connection.execute("INSERT INTO alembic_version (version_num) VALUES (?)", (BASELINE_REVISION,))


def migrate(path):
    """Return True after upgrading, or False for a validated, registered baseline."""
    path = Path(path).expanduser().resolve()
    if not path.is_file():
        raise RuntimeError(f"The existing database does not exist: {path}")
    legacy_schema, baseline_schema, registered_schema = _expected_schemas()
    # mode=rw cannot create a database accidentally; as_uri escapes # and ?.
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, isolation_level=None)) as connection:
        try:
            configure_sqlite_writer(connection)
            connection.execute("PRAGMA synchronous = FULL")
            if connection.execute("PRAGMA journal_mode").fetchone()[0] in ("off", "memory"):
                raise RuntimeError("A durable SQLite journal is required for migration.")
            connection.execute("BEGIN IMMEDIATE")
            # Classification happens after obtaining the lock, including on a
            # retry. A concurrent migration cannot invalidate these checks.
            if ("table", "alembic_version") in _schema(connection):
                _validate_schema(connection, registered_schema)
                if connection.execute("SELECT version_num FROM alembic_version").fetchall() != [(BASELINE_REVISION,)]:
                    raise RuntimeError("Unknown Alembic revision; migration refused.")
                _validate_integrity(connection)
                _sequence(connection)
                connection.rollback()  # A genuine no-op, with no metadata writes.
                return False

            _validate_schema(connection, legacy_schema)
            if connection.execute("PRAGMA user_version").fetchone()[0] != 2:
                raise RuntimeError("Only complete legacy database version 2 can be migrated.")
            _validate_integrity(connection)
            _rebuild(connection)
            _validate_schema(connection, baseline_schema)
            _validate_integrity(connection)
            _register_revision(connection)
            _validate_schema(connection, registered_schema)
            if connection.execute("SELECT version_num FROM alembic_version").fetchall() != [(BASELINE_REVISION,)]:
                raise RuntimeError("Alembic revision registration failed.")
            connection.commit()
            return True
        except BaseException:
            connection.rollback()
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True, help="Existing legacy Flask SQLite database path")
    options = parser.parse_args()
    try:
        changed = migrate(options.database)
    except (OSError, RuntimeError, sqlite3.Error) as error:
        parser.exit(1, f"Migration refused; no migration committed: {error}\n")
    if changed:
        print(f"Migrated and verified legacy HeatShield database as Alembic {BASELINE_REVISION}.")
    else:
        print(f"Verified Alembic {BASELINE_REVISION}; database already migrated, no changes made.")


if __name__ == "__main__":
    main()
