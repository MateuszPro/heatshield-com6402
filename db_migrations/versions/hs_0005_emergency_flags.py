"""Add emergency-language flags and the description revision (US10c).

Revision ID: hs_0005
Revises: hs_0004

Adds support_requests.description_revision (every existing request starts at 1)
and the emergency_flags table, then raises an open flag for each open or
in-progress, undeleted request whose description matches the patterns frozen
below. The flags store group names only. Nothing is audited and no request
value changes, so pending AI suggestions stay valid.

SQLite cannot add a named table-level CHECK to an existing table, so
support_requests is rebuilt, which means its three child tables are rebuilt
too (foreign keys stay ON; children are dropped before the parent). Audit logs
and cooling centres are never rebuilt. Alembic owns one BEGIN IMMEDIATE
transaction, including the revision update; this module never commits.
All definitions are frozen independently of the ORM. Unknown schemas are
rejected before the first write.
"""

import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone

from alembic import op
from db_migrations.versions.hs_0004_opening_hours_and_booking_indexes import (
    CURRENT_DDL as PREVIOUS_DDL,
)


revision = "hs_0005"
down_revision = "hs_0004"
branch_labels = None
depends_on = None

_OLD_LAST_COLUMN = "\n\tdeleted_at TEXT, \n"
_OLD_LAST_CONSTRAINT = (
    "CONSTRAINT ck_support_requests_priority "
    "CHECK (priority IN ('low', 'medium', 'high', 'urgent'))\n)"
)


def _new_support_requests(statement):
    """Amend the frozen predecessor: one column and its named constraint."""
    if statement.count(_OLD_LAST_COLUMN) != 1 or not statement.endswith(
        _OLD_LAST_CONSTRAINT
    ):
        raise RuntimeError(
            f"{revision}: unexpected frozen support_requests definition."
        )
    statement = statement.replace(
        _OLD_LAST_COLUMN,
        "\n\tdeleted_at TEXT, \n\tdescription_revision INTEGER DEFAULT 1 NOT NULL, \n",
    )
    return statement[:-2] + (
        ", \n\tCONSTRAINT ck_support_requests_description_revision "
        "CHECK (typeof(description_revision) = 'integer' AND description_revision >= 1)\n)"
    )


EMERGENCY_FLAGS_DDL = (
    "CREATE TABLE emergency_flags (\n\tid INTEGER NOT NULL, \n\trequest_id INTEGER NOT NULL, \n\tgroups TEXT NOT NULL, \n\traised_for_revision INTEGER NOT NULL, \n\traised_at TEXT NOT NULL, \n\tstatus TEXT DEFAULT 'open' NOT NULL, \n\tclosed_by TEXT, \n\tclosed_at TEXT, \n\tclosed_for_revision INTEGER, \n\tnote TEXT, \n\tPRIMARY KEY (id), \n\tCONSTRAINT ck_emergency_flags_status CHECK (status IN ('open', 'escalated', 'dismissed')), \n\tCONSTRAINT ck_emergency_flags_closing_fields CHECK ((status = 'open' AND closed_by IS NULL AND closed_at IS NULL AND closed_for_revision IS NULL AND note IS NULL) OR (status IN ('escalated', 'dismissed') AND closed_by IS NOT NULL AND length(trim(closed_by)) > 0 AND closed_at IS NOT NULL AND length(trim(closed_at)) > 0 AND typeof(closed_for_revision) = 'integer' AND closed_for_revision >= 1 AND typeof(note) = 'text' AND length(trim(note)) > 0 AND length(note) <= 500)), \n\tCONSTRAINT ck_emergency_flags_groups CHECK (json_valid(groups) AND json_type(groups) = 'array' AND json_array_length(groups) > 0), \n\tCONSTRAINT ck_emergency_flags_raised_for_revision CHECK (typeof(raised_for_revision) = 'integer' AND raised_for_revision >= 1), \n\tCONSTRAINT ck_emergency_flags_raised_at CHECK (length(trim(raised_at)) > 0), \n\tFOREIGN KEY(request_id) REFERENCES support_requests (id)\n)",
    "CREATE UNIQUE INDEX idx_emergency_flags_one_open_per_request ON emergency_flags (request_id) WHERE status = 'open'",
    "CREATE INDEX idx_emergency_flags_request ON emergency_flags (request_id, id)",
    """CREATE TRIGGER emergency_flags_closed_are_final
    BEFORE UPDATE ON emergency_flags
    WHEN OLD.status <> 'open'
    BEGIN
        SELECT RAISE(ABORT, 'Closed emergency flags cannot be changed');
    END""",
    """CREATE TRIGGER emergency_flags_raised_fields_are_fixed
    BEFORE UPDATE ON emergency_flags
    WHEN OLD.status = 'open' AND (
        NEW.id IS NOT OLD.id OR NEW.request_id IS NOT OLD.request_id
        OR NEW.groups IS NOT OLD.groups
        OR NEW.raised_for_revision IS NOT OLD.raised_for_revision
        OR NEW.raised_at IS NOT OLD.raised_at
    )
    BEGIN
        SELECT RAISE(ABORT, 'How an emergency flag was raised cannot be changed');
    END""",
    """CREATE TRIGGER emergency_flags_no_delete
    BEFORE DELETE ON emergency_flags
    BEGIN
        SELECT RAISE(ABORT, 'Emergency flags cannot be deleted');
    END""",
)
CURRENT_DDL = (
    tuple(
        _new_support_requests(statement)
        if statement.startswith("CREATE TABLE support_requests ")
        else statement
        for statement in PREVIOUS_DDL
    )
    + EMERGENCY_FLAGS_DDL
)

# The parent precedes its children when created; children are dropped first.
REBUILT_TABLES = ("support_requests", "bookings", "duplicate_reviews", "ai_suggestions")
CHILD_TABLES = REBUILT_TABLES[1:]
PRESERVED_TABLES = ("cooling_centres", "audit_logs")
_OWNER = re.compile(
    r"CREATE (?:UNIQUE )?(?:TABLE (\w+)|INDEX \w+ ON (\w+)|TRIGGER \w+\s+BEFORE \w+ ON (\w+))"
)


def _table_of(statement):
    match = _OWNER.match(statement)
    if match is None:
        raise RuntimeError(f"{revision}: unrecognised frozen statement.")
    return next(name for name in match.groups() if name)


REBUILD_DDL = tuple(s for s in CURRENT_DDL if _table_of(s) in REBUILT_TABLES)
NEW_DDL = tuple(s for s in CURRENT_DDL if _table_of(s) == "emergency_flags")


# --- Frozen emergency-language patterns (US10c, 27 November 2026) -------------------
# A copy of backend/heatshield_api/services/emergency_service.py at this revision.
# Later pattern changes apply to new checks only, never to this backfill.
GROUPS = {
    "unresponsive": (
        "not responding",
        "unresponsive",
        "unconscious",
        "passed out",
        "collapsed",
        "won't wake up",
    ),
    "seizure": ("seizure", "having a fit", "fitting", "convulsing"),
    "breathing": (
        "can't breathe",
        "cannot breathe",
        "struggling to breathe",
        "short of breath",
        "breathing very fast",
    ),
    "confusion": ("confused", "disorientated", "not making sense", "slurred speech"),
    "heatstroke": (
        "heatstroke",
        "heat stroke",
        "not sweating",
        "stopped sweating",
        "very high temperature",
    ),
    "chest_pain": ("chest pain", "pain in my chest"),
    "explicit_emergency": ("emergency", "ambulance", "999", "dying"),
}
_APOSTROPHES = str.maketrans({"‘": "'", "’": "'"})
_PATTERNS = {
    group: tuple(
        re.compile(
            r"(?<!\w)"
            + r"\s+".join(re.escape(word) for word in phrase.split())
            + r"(?!\w)"
        )
        for phrase in phrases
    )
    for group, phrases in GROUPS.items()
}


def matched_groups(text):
    """Names of the groups the text matches, each once, in the fixed order."""
    if not text:
        return []
    normalised = text.translate(_APOSTROPHES).casefold()
    return [
        group
        for group, patterns in _PATTERNS.items()
        if any(pattern.search(normalised) for pattern in patterns)
    ]


# --- Checks shared with hs_0004 ------------------------------------------------------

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
    actual = _schema(connection.exec_driver_sql(SCHEMA_QUERY))
    if actual != expected:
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


def _assert_preserved(connection, table, columns):
    original = f'temp."hs0005_{table}"'
    current = f'main."{table}"'
    count = connection.exec_driver_sql(f"SELECT count(*) FROM {original}").scalar_one()
    if (
        connection.exec_driver_sql(f"SELECT count(*) FROM {current}").scalar_one()
        != count
    ):
        raise RuntimeError(f"{revision} record preservation failed for {table}.")
    differences = " OR ".join(
        f'new."{column}" IS NOT old."{column}" '
        f'OR typeof(new."{column}") != typeof(old."{column}")'
        for column in columns
    )
    if (
        connection.exec_driver_sql(
            f"SELECT 1 FROM {current} AS new LEFT JOIN {original} AS old "
            f"ON new.id = old.id WHERE old.id IS NULL OR {differences} LIMIT 1"
        ).first()
        is not None
    ):
        raise RuntimeError(f"{revision} record preservation failed for {table}.")


def _now():
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _backfill(connection):
    """Raise open flags for current requests; return what was raised for checking."""
    raised_at = _now()
    raised = []
    for identifier, description in connection.exec_driver_sql(
        "SELECT id, description FROM main.support_requests "
        "WHERE deleted_at IS NULL AND status IN ('open', 'in_progress') ORDER BY id"
    ):
        groups = matched_groups(description)
        if groups:
            raised.append((identifier, json.dumps(groups)))
    if raised:
        connection.exec_driver_sql(
            "INSERT INTO main.emergency_flags "
            "(request_id, groups, raised_for_revision, raised_at, status) "
            "VALUES (?, ?, 1, ?, 'open')",
            [(identifier, groups, raised_at) for identifier, groups in raised],
        )
    stored = connection.exec_driver_sql(
        "SELECT request_id, groups FROM main.emergency_flags ORDER BY id"
    ).fetchall()
    if [tuple(row) for row in stored] != raised:
        raise RuntimeError(f"{revision} emergency flag backfill verification failed.")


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

    columns = {}
    for table in REBUILT_TABLES + PRESERVED_TABLES:
        columns[table] = [
            row[1]
            for row in connection.exec_driver_sql(f'PRAGMA table_info("{table}")')
        ]
        names = ", ".join(f'"{column}"' for column in columns[table])
        # Untyped TEMP columns preserve the original SQLite storage classes.
        connection.exec_driver_sql(f'CREATE TEMP TABLE "hs0005_{table}" ({names})')
        connection.exec_driver_sql(
            f'INSERT INTO temp."hs0005_{table}" SELECT {names} FROM main."{table}"'
        )
        _assert_preserved(connection, table, columns[table])

    for table in reversed(REBUILT_TABLES):
        connection.exec_driver_sql(f'DROP TABLE main."{table}"')
    for statement in REBUILD_DDL:
        connection.exec_driver_sql(statement)
    for table in REBUILT_TABLES:
        # description_revision takes its default of 1 for every existing request.
        names = ", ".join(f'"{column}"' for column in columns[table])
        connection.exec_driver_sql(
            f'INSERT INTO main."{table}" ({names}) SELECT {names} FROM temp."hs0005_{table}"'
        )
    # Dropping an AUTOINCREMENT table removes its high-water mark: restore it exactly.
    connection.exec_driver_sql(
        "DELETE FROM main.sqlite_sequence WHERE name = 'support_requests'"
    )
    for name, value, _name_type, _value_type in sequence:
        connection.exec_driver_sql(
            "INSERT INTO main.sqlite_sequence (name, seq) VALUES (?, ?)", (name, value)
        )

    for statement in NEW_DDL:
        connection.exec_driver_sql(statement)
    _backfill(connection)

    for table in REBUILT_TABLES + PRESERVED_TABLES:
        _assert_preserved(connection, table, columns[table])
    if connection.exec_driver_sql(
        "SELECT count(*) FROM main.support_requests "
        "WHERE description_revision IS NOT 1 OR typeof(description_revision) != 'integer'"
    ).scalar_one():
        raise RuntimeError(f"{revision} description_revision initialisation failed.")
    if _sequence(connection) != sequence:
        raise RuntimeError(f"{revision} autoincrement metadata changed.")
    if connection.exec_driver_sql("PRAGMA user_version").scalar_one() != user_version:
        raise RuntimeError(f"{revision} user_version changed.")
    _validate_schema(connection, CURRENT_DDL)
    _validate_integrity(connection)
    for table in REBUILT_TABLES + PRESERVED_TABLES:
        connection.exec_driver_sql(f'DROP TABLE temp."hs0005_{table}"')
    # Alembic advances alembic_version inside the same outer transaction.


def downgrade():
    raise RuntimeError(
        "Refusing to drop emergency flags: they record staff decisions about possible "
        "emergencies. Review an explicit data-preserving recovery plan instead."
    )
