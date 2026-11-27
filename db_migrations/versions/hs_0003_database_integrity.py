"""Enforce capacity storage and support-request choices without losing history.

Revision ID: hs_0003
Revises: hs_0002

The Alembic environment owns one BEGIN IMMEDIATE transaction, including the
revision update. Foreign keys remain ON. Referencing children are copied and
dropped before their parents, then recreated and restored after the parents.
Audit logs are inspected for preservation but never rebuilt. No commits or
executescript calls are allowed here: any failure must roll back the whole step.

All schema definitions come from frozen revisions, never current ORM metadata.
Unknown schemas and incompatible records are refused before the first DDL write.
"""

import re
import sqlite3
from contextlib import closing

from alembic import op

from db_migrations.versions.hs_0001_initial_schema import BASELINE_DDL
from db_migrations.versions.hs_0002_ai_suggestions import AI_SUGGESTIONS_DDL


revision = "hs_0003"
down_revision = "hs_0002"
branch_labels = None
depends_on = None

PREVIOUS_DDL = BASELINE_DDL + AI_SUGGESTIONS_DDL
VERSION_DDL = (
    "CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL, "
    "CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num))"
)
# Parents precede every referencing child. Audit records have no SQL foreign keys.
REBUILT_TABLES = (
    "cooling_centres", "support_requests", "bookings", "duplicate_reviews", "ai_suggestions",
)
BUSINESS_TABLES = ("audit_logs",) + REBUILT_TABLES


def _new_definition(statement):
    """Amend only the three constraints in the immutable predecessor DDL."""
    if statement.startswith("CREATE TABLE cooling_centres "):
        return statement.replace(
            "CHECK (capacity >= 0)",
            "CONSTRAINT ck_cooling_centres_capacity "
            "CHECK (typeof(capacity) = 'integer' AND capacity >= 0)",
        )
    if statement.startswith("CREATE TABLE support_requests "):
        return statement[:-2] + (
            ", \n\tCONSTRAINT ck_support_requests_status "
            "CHECK (status IN ('open', 'in_progress', 'resolved', 'cancelled')), "
            "\n\tCONSTRAINT ck_support_requests_priority "
            "CHECK (priority IN ('low', 'medium', 'high', 'urgent'))\n)"
        )
    return statement


CURRENT_DDL = tuple(_new_definition(statement) for statement in PREVIOUS_DDL)
REBUILD_DDL = tuple(statement for statement in CURRENT_DDL if not statement.startswith((
    "CREATE TABLE audit_logs ", "CREATE INDEX idx_audit_logs_", "CREATE TRIGGER audit_logs_",
)))


def _normalise(sql):
    if sql is None:
        return None
    tokens = re.findall(r"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|[^\s]", sql)
    return "".join(token if token.startswith(("'", '"')) else token.casefold()
                   for token in tokens).rstrip(";")


SCHEMA_QUERY = "SELECT type, name, tbl_name, sql FROM main.sqlite_schema"


def _schema(rows):
    return {(kind, name): (table, _normalise(sql)) for kind, name, table, sql in rows}


def _validate_schema(connection, definitions):
    with closing(sqlite3.connect(":memory:")) as reference:
        for statement in (*definitions, VERSION_DDL):
            reference.execute(statement)
        expected = _schema(reference.execute(SCHEMA_QUERY))
    actual = _schema(connection.exec_driver_sql(SCHEMA_QUERY))
    if actual != expected:
        raise RuntimeError(
            "hs_0003 refused: incompatible or incomplete database schema; "
            "only the recognised hs_0002 schema can be upgraded."
        )


def _validate_integrity(connection):
    if connection.exec_driver_sql("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise RuntimeError("hs_0003 refused: SQLite integrity_check failed.")
    if connection.exec_driver_sql("PRAGMA foreign_key_check").first() is not None:
        raise RuntimeError("hs_0003 refused: foreign key violations found.")


def _validate_records(connection):
    problems = []
    for table, field, condition, requirement in (
        ("cooling_centres", "capacity", "typeof(capacity) != 'integer' OR capacity < 0",
         "non-negative integer storage"),
        ("support_requests", "status",
         "status IS NULL OR status NOT IN ('open', 'in_progress', 'resolved', 'cancelled')",
         "open, in_progress, resolved or cancelled"),
        ("support_requests", "priority",
         "priority IS NULL OR priority NOT IN ('low', 'medium', 'high', 'urgent')",
         "low, medium, high or urgent"),
    ):
        count = connection.exec_driver_sql(
            f"SELECT count(*) FROM {table} WHERE {condition}"
        ).scalar_one()
        if count:
            # Do not expose resident data or silently coerce incompatible values.
            problems.append(f"{table}.{field}: {count} incompatible record(s); expected {requirement}")
    if problems:
        raise RuntimeError("hs_0003 refused before schema changes: " + "; ".join(problems))


def _sequence(connection):
    rows = connection.exec_driver_sql("SELECT name, seq FROM main.sqlite_sequence").fetchall()
    maximum = connection.exec_driver_sql("SELECT max(id) FROM support_requests").scalar_one()
    if rows:
        if (len(rows) != 1 or rows[0][0] != "support_requests"
                or type(rows[0][1]) is not int or rows[0][1] < max(maximum or 0, 0)):
            raise RuntimeError("hs_0003 refused: invalid support request autoincrement sequence.")
    elif maximum is not None:
        raise RuntimeError("hs_0003 refused: missing support request autoincrement sequence.")
    return rows


def _assert_preserved(connection, table, columns):
    original = f'temp."hs0003_{table}"'
    current = f'main."{table}"'
    count = connection.exec_driver_sql(f"SELECT count(*) FROM {original}").scalar_one()
    if connection.exec_driver_sql(f"SELECT count(*) FROM {current}").scalar_one() != count:
        raise RuntimeError(f"hs_0003 record preservation failed for {table}.")
    differences = " OR ".join(
        f'new."{column}" IS NOT old."{column}" '
        f'OR typeof(new."{column}") != typeof(old."{column}")'
        for column in columns
    )
    if connection.exec_driver_sql(
        f"SELECT 1 FROM {current} AS new LEFT JOIN {original} AS old "
        f"ON new.id = old.id WHERE old.id IS NULL OR {differences} LIMIT 1"
    ).first() is not None:
        raise RuntimeError(f"hs_0003 record preservation failed for {table}.")


def upgrade():
    connection = op.get_bind()
    if connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one() != 1:
        raise RuntimeError("hs_0003 requires foreign-key enforcement to remain enabled.")
    if connection.exec_driver_sql("PRAGMA journal_mode").scalar_one() in ("off", "memory"):
        raise RuntimeError("hs_0003 requires a durable SQLite journal.")
    _validate_schema(connection, PREVIOUS_DDL)
    if connection.exec_driver_sql("SELECT version_num FROM alembic_version").fetchall() != [(down_revision,)]:
        raise RuntimeError("hs_0003 requires the registered hs_0002 revision.")
    _validate_records(connection)
    _validate_integrity(connection)
    sequence = _sequence(connection)

    columns = {}
    for table in BUSINESS_TABLES:
        columns[table] = [row[1] for row in connection.exec_driver_sql(f'PRAGMA table_info("{table}")')]
        names = ", ".join(f'"{column}"' for column in columns[table])
        # Untyped temporary columns retain the original SQLite storage classes.
        connection.exec_driver_sql(f'CREATE TEMP TABLE "hs0003_{table}" ({names})')
        connection.exec_driver_sql(
            f'INSERT INTO temp."hs0003_{table}" SELECT {names} FROM main."{table}"'
        )
        _assert_preserved(connection, table, columns[table])

    for table in reversed(REBUILT_TABLES):
        connection.exec_driver_sql(f'DROP TABLE main."{table}"')
    for statement in REBUILD_DDL:
        connection.exec_driver_sql(statement)
    for table in REBUILT_TABLES:
        names = ", ".join(f'"{column}"' for column in columns[table])
        connection.exec_driver_sql(
            f'INSERT INTO main."{table}" ({names}) SELECT {names} FROM temp."hs0003_{table}"'
        )

    # Restore the exact high-water mark, including an absent row or deleted IDs.
    connection.exec_driver_sql("DELETE FROM main.sqlite_sequence WHERE name = 'support_requests'")
    for name, value in sequence:
        connection.exec_driver_sql("INSERT INTO main.sqlite_sequence (name, seq) VALUES (?, ?)", (name, value))
    if _sequence(connection) != sequence:
        raise RuntimeError("hs_0003 autoincrement sequence preservation failed.")
    for table in BUSINESS_TABLES:
        _assert_preserved(connection, table, columns[table])
    _validate_schema(connection, CURRENT_DDL)
    _validate_integrity(connection)
    for table in BUSINESS_TABLES:
        connection.exec_driver_sql(f'DROP TABLE temp."hs0003_{table}"')
    # Alembic updates alembic_version next, inside this same transaction.


def downgrade():
    raise RuntimeError(
        "Refusing to remove database integrity constraints. "
        "Create and review an explicit data-preserving recovery plan instead."
    )
