"""Add an archival marker without rebuilding or rewriting historical records.

Revision ID: hs_0006
Revises: hs_0005

The hs_0005 schema includes emergency flag history and description revisions.
Alembic owns the BEGIN IMMEDIATE transaction, including its revision update.
Existing tables, indexes, triggers and sequence stay intact.
"""

import re
import sqlite3
from contextlib import closing

from alembic import op
from db_migrations.versions.hs_0004_opening_hours_and_booking_indexes import (
    COOLING_CENTRES_DDL as PREVIOUS_CENTRES_DDL,
)
from db_migrations.versions.hs_0005_emergency_flags import CURRENT_DDL as PREVIOUS_DDL

revision = "hs_0006"
down_revision = "hs_0005"
branch_labels = None
depends_on = None

ARCHIVAL_CHECK = (
    "deleted_at IS NULL OR (is_open = 0 AND typeof(deleted_at) = 'text' "
    "AND length(CAST(deleted_at AS BLOB)) = 24 "
    "AND deleted_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T"
    "[0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9]Z' "
    "AND substr(deleted_at, 1, 4) BETWEEN '0001' AND '9999' "
    "AND strftime('%Y-%m-%dT%H:%M:%fZ', deleted_at, '+0 seconds') IS deleted_at)"
)
ARCHIVAL_COLUMN = (
    "deleted_at TEXT CONSTRAINT ck_cooling_centres_archival CHECK ("
    + ARCHIVAL_CHECK
    + ")"
)
# hs_0005 inherited the centre table unchanged from hs_0004.
if (
    PREVIOUS_DDL.count(PREVIOUS_CENTRES_DDL) != 1
    or PREVIOUS_CENTRES_DDL.count("    closes_at_minutes INTEGER,") != 1
):
    raise RuntimeError(f"{revision}: unexpected frozen cooling_centres definition.")
COOLING_CENTRES_DDL = PREVIOUS_CENTRES_DDL.replace(
    "    closes_at_minutes INTEGER,",
    "    closes_at_minutes INTEGER,\n    " + ARCHIVAL_COLUMN + ",",
    1,
)
CURRENT_DDL = tuple(
    COOLING_CENTRES_DDL if statement == PREVIOUS_CENTRES_DDL else statement
    for statement in PREVIOUS_DDL
)
VERSION_DDL = (
    "CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL, "
    "CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num))"
)
SCHEMA_QUERY = "SELECT type, name, tbl_name, sql FROM main.sqlite_schema"


def _normalise(sql):
    if sql is None:
        return None
    tokens = re.findall(r"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|[^\s]", sql)
    return "".join(
        token if token.startswith(("'", '"')) else token.casefold() for token in tokens
    ).rstrip(";")


def _schema(rows):
    return {(kind, name): (table, _normalise(sql)) for kind, name, table, sql in rows}


def _validate_schema(connection, definitions):
    with closing(sqlite3.connect(":memory:")) as reference:
        for statement in (*definitions, VERSION_DDL):
            reference.execute(statement)
        expected = _schema(reference.execute(SCHEMA_QUERY))
    if _schema(connection.exec_driver_sql(SCHEMA_QUERY)) != expected:
        raise RuntimeError(
            f"{revision} refused: incompatible or incomplete database schema."
        )


def _validate_integrity(connection):
    if connection.exec_driver_sql("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise RuntimeError(f"{revision} refused: SQLite integrity_check failed.")
    if connection.exec_driver_sql("PRAGMA foreign_key_check").first() is not None:
        raise RuntimeError(f"{revision} refused: foreign key violations found.")


def _require_safe_transaction(connection):
    if (
        connection.dialect.name != "sqlite"
        or not connection.connection.driver_connection.in_transaction
    ):
        raise RuntimeError(f"{revision} requires the Alembic SQLite transaction.")
    if connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one() != 1:
        raise RuntimeError(
            f"{revision} requires foreign-key enforcement to remain enabled."
        )
    if connection.exec_driver_sql("PRAGMA recursive_triggers").scalar_one() != 1:
        raise RuntimeError(
            f"{revision} requires recursive-trigger protection to remain enabled."
        )
    if connection.exec_driver_sql("PRAGMA journal_mode").scalar_one() in (
        "off",
        "memory",
    ):
        raise RuntimeError(f"{revision} requires a durable SQLite journal.")


def _sequence(connection):
    rows = connection.exec_driver_sql(
        "SELECT name,seq,typeof(name),typeof(seq) FROM main.sqlite_sequence ORDER BY name"
    ).fetchall()
    maximum = connection.exec_driver_sql(
        "SELECT max(id) FROM support_requests"
    ).scalar_one()
    if rows:
        if (
            len(rows) != 1
            or rows[0][0] != "support_requests"
            or rows[0][2:] != ("text", "integer")
            or type(rows[0][1]) is not int
            or rows[0][1] < max(maximum or 0, 0)
        ):
            raise RuntimeError(
                f"{revision} refused: invalid support request autoincrement sequence."
            )
    elif maximum is not None:
        raise RuntimeError(
            f"{revision} refused: missing support request autoincrement sequence."
        )
    return rows


def upgrade():
    connection = op.get_bind()
    _require_safe_transaction(connection)
    _validate_schema(connection, PREVIOUS_DDL)
    if connection.exec_driver_sql(
        "SELECT version_num FROM alembic_version"
    ).fetchall() != [(down_revision,)]:
        raise RuntimeError(
            f"{revision} requires the registered {down_revision} revision."
        )
    _validate_integrity(connection)
    sequence = _sequence(connection)
    user_version = connection.exec_driver_sql("PRAGMA user_version").scalar_one()

    # A nullable trailing column with a NULL default needs no table rebuild or
    # record update. SQLite validates the new CHECK against historical rows.
    # Retaining every original B-tree also preserves foreign keys and history.
    connection.exec_driver_sql(
        "ALTER TABLE cooling_centres ADD COLUMN " + ARCHIVAL_COLUMN
    )

    if _sequence(connection) != sequence:
        raise RuntimeError(f"{revision} autoincrement metadata changed.")
    if connection.exec_driver_sql("PRAGMA user_version").scalar_one() != user_version:
        raise RuntimeError(f"{revision} user_version changed.")
    _validate_schema(connection, CURRENT_DDL)
    _validate_integrity(connection)
    # Alembic updates its revision in this same outer transaction.


def downgrade():
    raise RuntimeError(
        "Refusing automatic downgrade of centre archival history. "
        "Review an explicit data-preserving recovery plan instead."
    )
