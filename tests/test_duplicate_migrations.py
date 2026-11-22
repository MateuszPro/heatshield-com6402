# This file tests duplicate-review storage through real application startup.
# Existing version-one records survive migration and failed upgrades roll back.
# Review history is immutable and its request/version pair is unique.

import sqlite3
from contextlib import closing

import pytest

from backend.heatshield_api import create_app, migrations
from backend.heatshield_api.db import SCHEMA


STAMP = "2026-11-22T10:00:00.123Z"


def database_state(path):
    """Read every table, schema object and version through a separate connection."""
    with closing(sqlite3.connect(path)) as db:
        schema = db.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name"
        ).fetchall()
        tables = [row[1] for row in schema if row[0] == "table"]
        records = {name: db.execute(f'SELECT * FROM "{name}" ORDER BY rowid').fetchall()
                   for name in tables}
        return schema, records, db.execute("PRAGMA user_version").fetchone()[0]


@pytest.fixture
def version_one_db(db_path):
    """Build the previous real schema without invoking future migrations."""
    with closing(sqlite3.connect(db_path)) as db:
        db.executescript(SCHEMA)
        for statement in migrations.AUDIT_MIGRATION_V1:
            db.execute(statement)
        db.executemany(
            "INSERT INTO support_requests (id, resident_name, phone_number, town_city, "
            "area, category, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [(i, "Fictional Resident", "07700 900001", "Bolton", "Test Area",
              "cooling_space", STAMP, STAMP) for i in (1, 2)],
        )
        db.execute("INSERT INTO cooling_centres VALUES (1, 'Fictional Centre', 5, 1)")
        db.execute(
            "INSERT INTO bookings (id, request_id, centre_id, created_at, updated_at) "
            "VALUES (1, 1, 1, ?, ?)", (STAMP, STAMP)
        )
        db.execute(
            "INSERT INTO audit_logs (id, action, entity_type, entity_id, staff_user_id, "
            "created_at, after_json) VALUES (1, 'booking.created', 'booking', 1, "
            "'fictional-staff', ?, ?)",
            (STAMP, '{"request_id":1,"centre_id":1,"status":"active","needs_reassignment":false}'),
        )
        db.execute("PRAGMA user_version = 1")
        db.commit()
    return db_path


def start(path):
    return create_app({"TESTING": True, "DATABASE": str(path)})


def insert_review(db):
    db.execute(
        "INSERT INTO duplicate_reviews (request_id_low, request_id_high, version_low, "
        "version_high, decision, staff_user_id, created_at) VALUES (1, 2, ?, ?, "
        "'accepted', 'fictional-staff', ?)", (STAMP, STAMP, STAMP)
    )


def test_fresh_startup_creates_version_two_reviews(db_path):
    start(db_path)
    with closing(sqlite3.connect(db_path)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 2
        assert [row[1] for row in db.execute("PRAGMA table_info(duplicate_reviews)")] == [
            "id", "request_id_low", "request_id_high", "version_low", "version_high",
            "decision", "staff_user_id", "created_at",
        ]
        assert db.execute("SELECT * FROM duplicate_reviews").fetchall() == []


def test_version_one_upgrade_preserves_existing_records(version_one_db):
    before_schema, before_records, _ = database_state(version_one_db)
    start(version_one_db)
    after_schema, after_records, version = database_state(version_one_db)
    assert version == 2
    for name, records in before_records.items():
        assert after_records[name] == records
    assert all(item in after_schema for item in before_schema)


def test_repeated_startup_preserves_review_and_audit_history(version_one_db):
    start(version_one_db)
    with closing(sqlite3.connect(version_one_db)) as db:
        insert_review(db)
        db.commit()
    before = database_state(version_one_db)
    start(version_one_db)
    start(version_one_db)
    assert database_state(version_one_db) == before


def test_failed_v2_startup_rolls_back_schema_and_version(version_one_db, monkeypatch):
    before = database_state(version_one_db)
    monkeypatch.setattr(migrations, "DUPLICATE_MIGRATION_V2", (
        "CREATE TABLE migration_probe (id INTEGER)", "CREATE TABLE deliberately_broken("
    ), raising=False)
    with pytest.raises(sqlite3.OperationalError):
        start(version_one_db)
    assert database_state(version_one_db) == before


def test_newer_database_startup_leaves_sentinel_schema_unchanged(db_path):
    with closing(sqlite3.connect(db_path)) as db:
        db.executescript(
            "CREATE TABLE sentinel (id INTEGER PRIMARY KEY, value TEXT);"
            "INSERT INTO sentinel VALUES (1, 'fictional future data');"
            "PRAGMA user_version = 999;"
        )
    before = database_state(db_path)
    with pytest.raises(RuntimeError, match="newer than"):
        start(db_path)
    assert database_state(db_path) == before


def test_failed_fresh_v2_startup_also_rolls_back_v1(db_path, monkeypatch):
    """All pending migrations share the same atomic schema/version transaction."""
    monkeypatch.setattr(migrations, "DUPLICATE_MIGRATION_V2", (
        "CREATE TABLE migration_probe (id INTEGER)", "CREATE TABLE deliberately_broken("
    ))
    with pytest.raises(sqlite3.OperationalError):
        start(db_path)
    with closing(sqlite3.connect(db_path)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 0
        names = {row[0] for row in db.execute("SELECT name FROM sqlite_master")}
        assert "audit_logs" not in names
        assert "duplicate_reviews" not in names
        assert "migration_probe" not in names


@pytest.mark.parametrize("statement", [
    "UPDATE duplicate_reviews SET decision = 'rejected' WHERE id = 1",
    "DELETE FROM duplicate_reviews WHERE id = 1",
])
def test_saved_reviews_are_immutable(version_one_db, statement):
    start(version_one_db)
    with closing(sqlite3.connect(version_one_db)) as db:
        insert_review(db)
        db.commit()
        before = db.execute("SELECT * FROM duplicate_reviews").fetchall()
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(statement)
        db.rollback()
        assert db.execute("SELECT * FROM duplicate_reviews").fetchall() == before


def test_review_constraints_and_versioned_pair_uniqueness(version_one_db):
    start(version_one_db)
    with closing(sqlite3.connect(version_one_db)) as db:
        db.execute("PRAGMA foreign_keys = ON")
        insert_review(db)
        db.commit()
        with pytest.raises(sqlite3.IntegrityError):
            insert_review(db)
        db.rollback()
        sql = (
            "INSERT INTO duplicate_reviews (request_id_low, request_id_high, version_low, "
            "version_high, decision, staff_user_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)"
        )
        for values in [
            (1, 1, STAMP, STAMP, "accepted", "staff", STAMP),
            (2, 1, STAMP, STAMP, "accepted", "staff", STAMP),
            (1, 999, STAMP, STAMP, "accepted", "staff", STAMP),
            (1, 2, STAMP, "new", "invalid", "staff", STAMP),
        ]:
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(sql, values)
            db.rollback()
        db.execute(sql, (1, 2, STAMP, "new exact version", "rejected", "staff", STAMP))
        db.commit()
        assert db.execute("SELECT COUNT(*) FROM duplicate_reviews").fetchone()[0] == 2
