"""Historical fixtures for opening-hours migration verification.

The schema comes from the released hs_0003 migration, never current ORM metadata.
The combined successor is pinned explicitly. Callers supply isolated temporary
paths; all records are fictional and no demonstration database is used.
"""

import sqlite3
from contextlib import closing
from pathlib import Path

from alembic import command
from alembic.config import Config

from backend.heatshield_api.db import normalise_schema_sql


ROOT = Path(__file__).resolve().parents[1]
HISTORICAL_REVISION = "hs_0003"
OPENING_HOURS_REVISION = "hs_0004"
TABLES = (
    "support_requests", "cooling_centres", "bookings", "audit_logs",
    "duplicate_reviews", "ai_suggestions",
)
CREATED = "2026-11-25T10:11:12.123Z"
UPDATED = "2026-11-26T11:12:13.456Z"
HOURS_CASES = {
    5: ("09:00-18:00", 540, 1080),
    9: ("22:00-06:00", 1320, 360),
    17: ("09:00-09:00", 540, 540),
    29: (None, None, None),
    37: ("00:00-00:00", 0, 0),
    43: ("00:00-23:59", 0, 1439),
    61: ("23:59-00:00", 1439, 0),
    73: ("08:05-17:09", 485, 1029),
}


def migration_config(path):
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["database_path"] = str(path)
    return config


def query(path, statement, parameters=()):
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)) as db:
        return db.execute(statement, parameters).fetchall()


def _identifier(value):
    """Quote names read from SQLite, including deliberately unknown test objects."""
    return '"' + value.replace('"', '""') + '"'


def snapshot(path):
    """Read complete values, storage classes and schema metadata independently."""
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)) as db:
        # Preserve invalid UTF-8 losslessly in rejection fixtures; valid text is
        # unchanged. File-byte equality additionally checks rollback exactly.
        db.text_factory = lambda value: value.decode("utf-8", errors="surrogateescape")
        raw_schema = {
            (kind, name): (table, sql)
            for kind, name, table, sql in db.execute(
                "SELECT type, name, tbl_name, sql FROM sqlite_schema ORDER BY type, name"
            )
        }
        tables = sorted(name for kind, name in raw_schema if kind == "table")
        data, types, columns, column_metadata, foreign_keys = {}, {}, {}, {}, {}
        for table in tables:
            quoted_table = _identifier(table)
            metadata = db.execute(f"PRAGMA table_xinfo({quoted_table})").fetchall()
            column_metadata[table] = metadata
            columns[table] = [row[1] for row in metadata if row[6] != 1]
            projection = ", ".join(_identifier(name) for name in columns[table])
            type_projection = ", ".join(f"typeof({_identifier(name)})" for name in columns[table])
            primary_key = sorted((row[5], row[1]) for row in metadata if row[5])
            ordering = ", ".join(_identifier(name) for _position, name in primary_key) or "rowid"
            data[table] = db.execute(
                f"SELECT {projection} FROM {quoted_table} ORDER BY {ordering}"
            ).fetchall()
            types[table] = db.execute(
                f"SELECT {type_projection} FROM {quoted_table} ORDER BY {ordering}"
            ).fetchall()
            foreign_keys[table] = db.execute(f"PRAGMA foreign_key_list({quoted_table})").fetchall()
        return {
            "schema": {
                key: (table, normalise_schema_sql(sql) if sql else None)
                for key, (table, sql) in raw_schema.items()
            },
            "raw_schema": raw_schema,
            "columns": columns,
            "column_metadata": column_metadata,
            "data": data,
            "types": types,
            "foreign_keys": foreign_keys,
            "user_version": db.execute("PRAGMA user_version").fetchone(),
            "schema_version": db.execute("PRAGMA schema_version").fetchone(),
        }


def create_historical_database(path):
    """Populate all six entities, retaining deleted IDs and varied history."""
    path = Path(path)
    command.upgrade(migration_config(path), HISTORICAL_REVISION)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA foreign_keys = ON")
        db.executemany(
            """
            INSERT INTO support_requests (
                id, resident_name, phone_number, town_city, area, category,
                status, priority, created_at, updated_at, description, deleted_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (identifier, f"Fictional Resident {identifier}", "07700 900123", "Bolton",
                 "Fictional District", category, status, priority, CREATED, UPDATED,
                 description, deleted_at)
                for identifier, category, status, priority, description, deleted_at in (
                    (3, "cooling_space", "open", "high", "A fictional cooling request.", None),
                    (11, "cooling_space", "in_progress", "medium", None, None),
                    (23, "practical_assistance", "resolved", "low", "Fictional groceries needed.", None),
                    (41, "welfare_visit", "cancelled", "urgent", "Fictional deleted request.", UPDATED),
                    (999, "welfare_visit", "resolved", "low", None, None),
                )
            ],
        )
        # The high-water mark must survive even though its record no longer does.
        db.execute("DELETE FROM support_requests WHERE id = 999")
        db.executemany(
            "INSERT INTO cooling_centres (id, name, capacity, is_open, area, opening_hours) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [
                (identifier, f"Fictional Hours Hall {identifier}", 4 if identifier == 9 else 10,
                 0 if identifier == 9 else 1,
                 None if identifier in (9, 29) else "Fictional Ward", historical)
                for identifier, (historical, _opens, _closes) in HOURS_CASES.items()
            ],
        )
        db.executemany(
            "INSERT INTO bookings "
            "(id, request_id, centre_id, status, needs_reassignment, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (4, 3, 5, "active", 0, CREATED, UPDATED),
                (15, 3, 17, "cancelled", 0, CREATED, UPDATED),
                (35, 11, 9, "active", 1, CREATED, UPDATED),
            ],
        )
        db.executemany(
            "INSERT INTO audit_logs "
            "(id, action, entity_type, entity_id, staff_user_id, created_at, before_json, after_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (2, "booking.created", "booking", 4, "fictional-staff", CREATED,
                 None, '{ "status": "active", "centre_id": 5 }'),
                # SQLite permits BLOB JSON here. Preserve its bytes and storage class.
                (22, "request.updated", "support_request", 999, "fictional-staff", UPDATED,
                 b'{"priority":"medium"}', '{"priority":"high"}'),
                (31, "centre.closed", "cooling_centre", 9, "fictional-reviewer", UPDATED,
                 '{ "is_open": true }', '{ "is_open": false }'),
            ],
        )
        db.executemany(
            "INSERT INTO duplicate_reviews "
            "(id, request_id_low, request_id_high, version_low, version_high, decision, "
            "staff_user_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (7, 3, 11, CREATED, CREATED, "accepted", "fictional-staff", CREATED),
                (19, 3, 11, UPDATED, UPDATED, "rejected", "fictional-reviewer", UPDATED),
            ],
        )
        db.executemany(
            """
            INSERT INTO ai_suggestions (
                id, request_id, status, source, summary, category, priority, reason,
                support_option, missing_information, staff_category, staff_priority,
                staff_support_option, created_at, created_by, request_updated_at,
                edited_by, edited_at, reviewed_by, reviewed_at, rejection_reason
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (8, 3, "pending", "test_fixture", "Fictional pending request.",
                 "cooling_space", "medium", "Fictional reason.",
                 "Fictional centre hours are 09:00-18:00; staff must review.",
                 '["exact location"]', None, "high", None, CREATED, "fictional-staff", UPDATED,
                 "fictional-editor", UPDATED, None, None, None),
                (12, 11, "approved", "test_fixture", "Fictional approved request.",
                 "cooling_space", "medium", "Fictional reason.", "Staff to arrange cooling.",
                 "[]", None, None, None, CREATED, "fictional-staff", UPDATED,
                 None, None, "fictional-reviewer", UPDATED, None),
                (30, 23, "rejected", "test_fixture", "Fictional rejected request.",
                 None, None, "Staff assessment needed.", "Staff to clarify the request.",
                 '["support needed"]', None, None, "Staff to arrange groceries.",
                 CREATED, "fictional-staff", UPDATED, "fictional-editor", UPDATED,
                 "fictional-reviewer", UPDATED, "Fictional reason for rejection."),
            ],
        )
        db.execute("PRAGMA user_version = 27")
    return path
