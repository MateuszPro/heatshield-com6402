# Test immutable duplicate-review storage and versioned pair uniqueness.
# Each fixture starts a current database through real application startup.

import sqlite3
from contextlib import closing

import pytest

from backend.heatshield_api import create_app


STAMP = "2026-11-22T10:00:00.123Z"


@pytest.fixture
def review_database(app, db_path):
    with closing(sqlite3.connect(db_path)) as db:
        db.executemany(
            "INSERT INTO support_requests (id, resident_name, phone_number, town_city, "
            "area, category, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [(i, "Fictional Resident", "07700 900001", "Bolton", "Test Area",
              "cooling_space", STAMP, STAMP) for i in (1, 2)],
        )
        db.execute(
            "INSERT INTO audit_logs (action, entity_type, entity_id, staff_user_id, created_at) "
            "VALUES ('request.created', 'support_request', 1, 'fictional-staff', ?)", (STAMP,),
        )
        db.commit()
    return db_path


def database_state(path):
    """Read every table and schema object through a separate connection."""
    with closing(sqlite3.connect(path)) as db:
        schema = db.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name"
        ).fetchall()
        tables = [row[1] for row in schema if row[0] == "table"]
        records = {name: db.execute(f'SELECT * FROM "{name}" ORDER BY rowid').fetchall()
                   for name in tables}
        return schema, records


def start(path):
    return create_app({"TESTING": True, "DATABASE": str(path)})


def insert_review(db):
    db.execute(
        "INSERT INTO duplicate_reviews (request_id_low, request_id_high, version_low, "
        "version_high, decision, staff_user_id, created_at) VALUES (1, 2, ?, ?, "
        "'accepted', 'fictional-staff', ?)", (STAMP, STAMP, STAMP)
    )


def test_repeated_startup_preserves_review_and_audit_history(review_database):
    start(review_database)
    with closing(sqlite3.connect(review_database)) as db:
        insert_review(db)
        db.commit()
    before = database_state(review_database)
    start(review_database)
    start(review_database)
    assert database_state(review_database) == before


@pytest.mark.parametrize("statement", [
    "UPDATE duplicate_reviews SET decision = 'rejected' WHERE id = 1",
    "DELETE FROM duplicate_reviews WHERE id = 1",
])
def test_saved_reviews_are_immutable(review_database, statement):
    start(review_database)
    with closing(sqlite3.connect(review_database)) as db:
        insert_review(db)
        db.commit()
        before = db.execute("SELECT * FROM duplicate_reviews").fetchall()
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(statement)
        db.rollback()
        assert db.execute("SELECT * FROM duplicate_reviews").fetchall() == before


def test_review_constraints_and_versioned_pair_uniqueness(review_database):
    start(review_database)
    with closing(sqlite3.connect(review_database)) as db:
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
