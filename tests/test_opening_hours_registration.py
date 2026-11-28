"""Register frozen historical and combined hs_0004 schemas accurately.

Every database is temporary and contains fictional records. Historical schema
definitions come from released Alembic revisions, independently of current ORM
metadata; registration never invents a migration or repairs the stored schema.
"""

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

from backend.heatshield_api import create_app
from scripts.stamp_current_schema import adopt


ROOT = Path(__file__).resolve().parents[1]
TABLES = (
    "support_requests",
    "cooling_centres",
    "bookings",
    "audit_logs",
    "duplicate_reviews",
    "ai_suggestions",
    "sqlite_sequence",
)
TIMESTAMP = "2026-11-27T12:00:00.000Z"


def business_state(path):
    """Exclude only registration metadata; retain all business rows and DDL."""
    with closing(sqlite3.connect(path)) as connection:
        return {
            "schema": connection.execute(
                "SELECT type, name, tbl_name, sql FROM sqlite_schema "
                "WHERE tbl_name != 'alembic_version' ORDER BY type, name"
            ).fetchall(),
            "rows": {
                table: connection.execute(
                    f'SELECT * FROM "{table}" ORDER BY rowid'
                ).fetchall()
                for table in TABLES
            },
            "foreign_key_check": connection.execute(
                "PRAGMA foreign_key_check"
            ).fetchall(),
            "integrity_check": connection.execute("PRAGMA integrity_check").fetchall(),
        }


@pytest.fixture
def unversioned_integrity_database(tmp_path):
    """Reproduce a populated, unversioned hs_0003 schema without using the ORM."""
    path = tmp_path / "fictional_hs0003.sqlite3"
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["database_path"] = str(path)
    command.upgrade(config, "hs_0003")
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("DROP TABLE alembic_version")
        connection.execute(
            "INSERT INTO cooling_centres (id, name, capacity, opening_hours) "
            "VALUES (7, 'Fictional Historical Hours Hall', 10, '22:00-06:00')"
        )
        connection.execute(
            "INSERT INTO support_requests "
            "(id, resident_name, phone_number, town_city, area, category, created_at, updated_at) "
            "VALUES (11, 'Fictional Historical Resident', '07700 900123', 'Bolton', "
            "'Fictional Ward', 'cooling_space', ?, ?)",
            (TIMESTAMP, TIMESTAMP),
        )
        connection.execute(
            "INSERT INTO bookings (id, request_id, centre_id, created_at, updated_at) "
            "VALUES (13, 11, 7, ?, ?)",
            (TIMESTAMP, TIMESTAMP),
        )
        connection.execute(
            "UPDATE sqlite_sequence SET seq = 50 WHERE name = 'support_requests'"
        )
    return path


@pytest.fixture
def unversioned_structured_database(tmp_path):
    """Pin the historical structured schema independently of current ORM fields."""
    path = tmp_path / "fictional_hs0004.sqlite3"
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["database_path"] = str(path)
    command.upgrade(config, "hs_0004")
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("DROP TABLE alembic_version")
    return path


def test_structured_historical_schema_is_registered_as_hs0004_not_hs0003(
    unversioned_structured_database,
):
    assert_registration_preserves_structured_hours(
        unversioned_structured_database, "hs_0004"
    )


def test_structured_orm_schema_is_registered_at_the_current_revision_not_hs0003(
    app, db_path
):
    head = ScriptDirectory.from_config(
        Config(str(ROOT / "alembic.ini"))
    ).get_current_head()
    assert_registration_preserves_structured_hours(db_path, head)


def assert_registration_preserves_structured_hours(db_path, revision):
    with closing(sqlite3.connect(db_path)) as connection, connection:
        connection.execute(
            "INSERT INTO cooling_centres "
            "(name, capacity, opens_at_minutes, closes_at_minutes) "
            "VALUES ('Fictional Structured Hours Hall', 10, 1320, 360)"
        )
    before_state = business_state(db_path)
    adopt(db_path)
    assert business_state(db_path) == before_state
    with closing(sqlite3.connect(db_path)) as connection:
        assert connection.execute(
            "SELECT version_num FROM alembic_version"
        ).fetchall() == [(revision,)]


def test_partially_structured_schema_cannot_be_registered_as_hs0004(
    unversioned_structured_database,
):
    db_path = unversioned_structured_database
    with closing(sqlite3.connect(db_path)) as connection, connection:
        connection.execute("DROP INDEX idx_bookings_request")
    before_bytes = db_path.read_bytes()
    before_state = business_state(db_path)
    with pytest.raises(
        RuntimeError, match="no recognised frozen Alembic revision matches"
    ):
        adopt(db_path)
    assert db_path.read_bytes() == before_bytes
    assert business_state(db_path) == before_state


def test_frozen_hs0003_registration_preserves_records_schema_and_sequence(
    unversioned_integrity_database,
):
    path = unversioned_integrity_database
    before = business_state(path)
    assert before["rows"]["cooling_centres"][0][-1] == "22:00-06:00"
    assert before["rows"]["bookings"]
    assert before["rows"]["sqlite_sequence"] == [("support_requests", 50)]

    adopt(path)

    assert business_state(path) == before
    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute(
            "SELECT version_num FROM alembic_version"
        ).fetchall() == [
            ("hs_0003",),
        ]


@pytest.mark.parametrize("registered", [False, True], ids=["unversioned", "registered"])
def test_startup_refuses_historical_hours_without_repair(
    unversioned_integrity_database,
    registered,
):
    path = unversioned_integrity_database
    if registered:
        adopt(path)
    before_bytes = path.read_bytes()
    before_state = business_state(path)

    with pytest.raises(
        RuntimeError, match="incompatible or incomplete.*cooling_centres"
    ):
        create_app({"TESTING": True, "DATABASE": str(path)})

    assert path.read_bytes() == before_bytes
    assert business_state(path) == before_state
