"""Structure opening hours and add the three approved booking indexes.

Revision ID: hs_0004
Revises: hs_0003

All definitions are frozen independently of the ORM. Alembic owns one
BEGIN IMMEDIATE transaction, including hours conversion, index creation and the
revision update. This module never commits or disables foreign-key enforcement.
Unknown schemas and incompatible historical values are rejected before writes.
"""

import re
import sqlite3
from contextlib import closing

from alembic import op
from db_migrations.versions.hs_0003_database_integrity import CURRENT_DDL as PREVIOUS_DDL


revision = "hs_0004"
down_revision = "hs_0003"
branch_labels = None
depends_on = None

COOLING_CENTRES_DDL = """CREATE TABLE cooling_centres (
    id INTEGER NOT NULL,
    name TEXT NOT NULL,
    capacity INTEGER NOT NULL,
    is_open INTEGER DEFAULT 1 NOT NULL,
    area TEXT,
    opens_at_minutes INTEGER,
    closes_at_minutes INTEGER,
    PRIMARY KEY (id),
    CHECK (length(trim(name)) > 0),
    CONSTRAINT ck_cooling_centres_capacity CHECK (typeof(capacity) = 'integer' AND capacity >= 0),
    CHECK (is_open IN (0, 1)),
    CHECK (area IS NULL OR (typeof(area) = 'text' AND length(area) <= 100 AND instr(area, char(0)) = 0)),
    CONSTRAINT ck_cooling_centres_opening_hours_pair CHECK ((opens_at_minutes IS NULL) = (closes_at_minutes IS NULL)),
    CONSTRAINT ck_cooling_centres_opens_at_minutes CHECK (opens_at_minutes IS NULL OR (typeof(opens_at_minutes) = 'integer' AND opens_at_minutes BETWEEN 0 AND 1439)),
    CONSTRAINT ck_cooling_centres_closes_at_minutes CHECK (closes_at_minutes IS NULL OR (typeof(closes_at_minutes) = 'integer' AND closes_at_minutes BETWEEN 0 AND 1439))
)"""
INDEX_DDL = (
    "CREATE INDEX idx_bookings_active_centre ON bookings (centre_id) WHERE status = 'active'",
    "CREATE INDEX idx_bookings_request ON bookings (request_id)",
    "CREATE INDEX idx_bookings_reassignment ON bookings (id) WHERE needs_reassignment = 1",
)
CURRENT_DDL = tuple(
    COOLING_CENTRES_DDL if statement.startswith("CREATE TABLE cooling_centres ") else statement
    for statement in PREVIOUS_DDL
) + INDEX_DDL
REBUILD_DDL = tuple(statement for statement in CURRENT_DDL if statement.startswith((
    "CREATE TABLE cooling_centres ", "CREATE TABLE bookings ",
    "CREATE UNIQUE INDEX idx_bookings_one_active_per_request ",
)))
BUSINESS_TABLES = (
    "support_requests", "cooling_centres", "bookings", "audit_logs",
    "duplicate_reviews", "ai_suggestions",
)
HOURS = re.compile(rb"(?:[01][0-9]|2[0-3]):[0-5][0-9]-(?:[01][0-9]|2[0-3]):[0-5][0-9]")


VERSION_DDL = (
    "CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL, "
    "CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num))"
)
SCHEMA_QUERY = "SELECT type, name, tbl_name, sql FROM main.sqlite_schema"


def _normalise(sql):
    if sql is None:
        return None
    tokens = re.findall(r"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|[^\s]", sql)
    return "".join(token if token.startswith(("'", '\"')) else token.casefold()
                   for token in tokens).rstrip(";")


def _schema(rows):
    return {(kind, name): (table, _normalise(sql)) for kind, name, table, sql in rows}


def _validate_schema(connection, definitions):
    with closing(sqlite3.connect(":memory:")) as reference:
        for statement in (*definitions, VERSION_DDL):
            reference.execute(statement)
        expected = _schema(reference.execute(SCHEMA_QUERY))
    actual = _schema(connection.exec_driver_sql(SCHEMA_QUERY))
    if actual != expected:
        raise RuntimeError(f"{revision} refused: incompatible or incomplete database schema.")


def _validate_integrity(connection):
    if connection.exec_driver_sql("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise RuntimeError(f"{revision} refused: SQLite integrity_check failed.")
    if connection.exec_driver_sql("PRAGMA foreign_key_check").first() is not None:
        raise RuntimeError(f"{revision} refused: foreign key violations found.")


def _require_safe_transaction(connection):
    if connection.dialect.name != "sqlite" or not connection.connection.driver_connection.in_transaction:
        raise RuntimeError(f"{revision} requires the Alembic SQLite transaction.")
    if connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one() != 1:
        raise RuntimeError(f"{revision} requires foreign-key enforcement to remain enabled.")
    if connection.exec_driver_sql("PRAGMA journal_mode").scalar_one() in ("off", "memory"):
        raise RuntimeError(f"{revision} requires a durable SQLite journal.")


def _converted_hours(connection):
    """Inspect full stored bytes, including embedded NULs and malformed UTF-8.

    Fetching TEXT directly can fail in the DBAPI decoder before a clear field
    diagnostic is available. CAST AS BLOB avoids that decoder and SQLite's
    NUL-sensitive text-length functions; fullmatch permits only canonical ASCII.
    """
    converted, invalid = {}, 0
    for identifier, storage_type, value in connection.exec_driver_sql(
        "SELECT id,typeof(opening_hours),CAST(opening_hours AS BLOB) "
        "FROM cooling_centres ORDER BY id"
    ):
        if value is None and storage_type == "null":
            converted[identifier] = (None, None)
        elif storage_type == "text" and type(value) is bytes and HOURS.fullmatch(value):
            # No trimming, truncation, coercion or interpretation of duration.
            converted[identifier] = (
                int(value[:2]) * 60 + int(value[3:5]),
                int(value[6:8]) * 60 + int(value[9:11]),
            )
        else:
            invalid += 1
    if invalid:
        raise RuntimeError(
            f"{revision} refused before schema changes: cooling_centres.opening_hours has "
            f"{invalid} incompatible record(s); expected NULL or exact HH:MM-HH:MM text "
            "with ASCII digits, hours 00-23 and minutes 00-59."
        )
    return converted


def _sequence(connection):
    rows = connection.exec_driver_sql(
        "SELECT name,seq,typeof(name),typeof(seq) FROM main.sqlite_sequence ORDER BY name"
    ).fetchall()
    maximum = connection.exec_driver_sql("SELECT max(id) FROM support_requests").scalar_one()
    if rows:
        if (len(rows) != 1 or rows[0][0] != "support_requests"
                or rows[0][2:] != ("text", "integer") or type(rows[0][1]) is not int
                or rows[0][1] < max(maximum or 0, 0)):
            raise RuntimeError(f"{revision} refused: invalid support request autoincrement sequence.")
    elif maximum is not None:
        raise RuntimeError(f"{revision} refused: missing support request autoincrement sequence.")
    return rows


def _assert_preserved(connection, table, columns):
    original = f'temp."hs0004_{table}"'
    current = f'main."{table}"'
    count = connection.exec_driver_sql(f"SELECT count(*) FROM {original}").scalar_one()
    if connection.exec_driver_sql(f"SELECT count(*) FROM {current}").scalar_one() != count:
        raise RuntimeError(f"{revision} record preservation failed for {table}.")
    differences = " OR ".join(
        f'new."{column}" IS NOT old."{column}" '
        f'OR typeof(new."{column}") != typeof(old."{column}")'
        for column in columns
    )
    if connection.exec_driver_sql(
        f"SELECT 1 FROM {current} AS new LEFT JOIN {original} AS old "
        f"ON new.id = old.id WHERE old.id IS NULL OR {differences} LIMIT 1"
    ).first() is not None:
        raise RuntimeError(f"{revision} record preservation failed for {table}.")


def _assert_converted(connection, converted):
    actual = {}
    for identifier, opens, closes, opens_type, closes_type, historical in connection.exec_driver_sql(
        "SELECT new.id,new.opens_at_minutes,new.closes_at_minutes,"
        "typeof(new.opens_at_minutes),typeof(new.closes_at_minutes),old.opening_hours "
        "FROM main.cooling_centres AS new JOIN temp.hs0004_cooling_centres AS old "
        "ON new.id=old.id ORDER BY new.id"
    ):
        actual[identifier] = (opens, closes)
        expected_types = ("null", "null") if historical is None else ("integer", "integer")
        if (opens_type, closes_type) != expected_types:
            raise RuntimeError(f"{revision} opening_hours storage conversion failed.")
        reconstructed = None if opens is None else (
            f"{opens // 60:02d}:{opens % 60:02d}-{closes // 60:02d}:{closes % 60:02d}"
        )
        if reconstructed != historical:
            raise RuntimeError(f"{revision} opening_hours exact reconstruction failed.")
    if actual != converted:
        raise RuntimeError(f"{revision} opening_hours conversion changed centre records.")


def upgrade():
    connection = op.get_bind()
    _require_safe_transaction(connection)
    _validate_schema(connection, PREVIOUS_DDL)
    if connection.exec_driver_sql("SELECT version_num FROM alembic_version").fetchall() != [(down_revision,)]:
        raise RuntimeError(f"{revision} requires the registered {down_revision} revision.")
    converted = _converted_hours(connection)
    _validate_integrity(connection)
    sequence = _sequence(connection)
    user_version = connection.exec_driver_sql("PRAGMA user_version").scalar_one()

    columns = {}
    for table in BUSINESS_TABLES:
        columns[table] = [row[1] for row in connection.exec_driver_sql(f'PRAGMA table_info("{table}")')]
        names = ", ".join(f'"{column}"' for column in columns[table])
        # Untyped TEMP columns preserve the original SQLite storage classes.
        connection.exec_driver_sql(f'CREATE TEMP TABLE "hs0004_{table}" ({names})')
        connection.exec_driver_sql(
            f'INSERT INTO temp."hs0004_{table}" SELECT {names} FROM main."{table}"'
        )
        _assert_preserved(connection, table, columns[table])

    # Bookings are the only recognised child of cooling_centres. Other parents,
    # immutable histories and sqlite_sequence are never rebuilt or updated.
    connection.exec_driver_sql('DROP TABLE main."bookings"')
    connection.exec_driver_sql('DROP TABLE main."cooling_centres"')
    for statement in REBUILD_DDL:
        connection.exec_driver_sql(statement)
    unchanged = [column for column in columns["cooling_centres"] if column != "opening_hours"]
    names = ", ".join(f'"{column}"' for column in unchanged)
    if converted:
        connection.exec_driver_sql(
            f'INSERT INTO main."cooling_centres" ({names},opens_at_minutes,closes_at_minutes) '
            f'SELECT {names},?,? FROM temp."hs0004_cooling_centres" WHERE id=?',
            [(opens, closes, identifier) for identifier, (opens, closes) in converted.items()],
        )
    names = ", ".join(f'"{column}"' for column in columns["bookings"])
    connection.exec_driver_sql(
        f'INSERT INTO main."bookings" ({names}) SELECT {names} FROM temp."hs0004_bookings"'
    )

    # Build the new indexes only after restoring every booking. A failure at
    # any CREATE INDEX or at the later revision update also rolls back hours.
    for statement in INDEX_DDL:
        connection.exec_driver_sql(statement)

    for table in BUSINESS_TABLES:
        retained = unchanged if table == "cooling_centres" else columns[table]
        _assert_preserved(connection, table, retained)
    _assert_converted(connection, converted)
    if _sequence(connection) != sequence:
        raise RuntimeError(f"{revision} autoincrement metadata changed.")
    if connection.exec_driver_sql("PRAGMA user_version").scalar_one() != user_version:
        raise RuntimeError(f"{revision} user_version changed.")
    _validate_schema(connection, CURRENT_DDL)
    _validate_integrity(connection)
    for table in BUSINESS_TABLES:
        connection.exec_driver_sql(f'DROP TABLE temp."hs0004_{table}"')
    # Alembic advances alembic_version inside the same outer transaction.


def downgrade():
    raise RuntimeError(
        "Refusing automatic downgrade of structured hours and booking indexes. "
        "Review an explicit data-preserving recovery plan instead."
    )
