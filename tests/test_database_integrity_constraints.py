"""Phase 1 database integrity regressions, independent of API input validation.

Raw SQLite writes exercise both INSERT and UPDATE against the application's
actual schema. Every case uses fictional data in the shared isolated database.
Capacity is checked after SQLite affinity: whole numeric strings and floats may
be stored as integers, but fractional values and non-numeric text must not be.
"""

import sqlite3

import pytest

from db_helpers import database_state, get_db


TIMESTAMP = "2026-11-27T12:00:00.000Z"
REQUEST_CHOICES = [
    ("status", "open"),
    ("status", "in_progress"),
    ("status", "resolved"),
    ("status", "cancelled"),
    ("priority", "low"),
    ("priority", "medium"),
    ("priority", "high"),
    ("priority", "urgent"),
]


@pytest.fixture
def integrity_db(app, valid_payload):
    """Commit valid starting rows before testing database-enforced constraints."""
    with app.app_context():
        db = get_db()
        db.execute(
            "INSERT INTO cooling_centres (id, name, capacity) VALUES (1, ?, ?)",
            ("Fictional Integrity Centre", 10),
        )
        db.execute(
            """
            INSERT INTO support_requests (
                id, resident_name, phone_number, town_city, area, category,
                created_at, updated_at
            ) VALUES (
                1, :resident_name, :phone_number, :town_city, :area, :category,
                :timestamp, :timestamp
            )
            """,
            {**valid_payload, "timestamp": TIMESTAMP},
        )
        db.commit()
        yield db


def write_capacity(db, operation, capacity):
    """Return the affected centre ID without application-level coercion."""
    if operation == "insert":
        return db.execute(
            "INSERT INTO cooling_centres (name, capacity) VALUES (?, ?)",
            ("Fictional Additional Centre", capacity),
        ).lastrowid
    db.execute("UPDATE cooling_centres SET capacity = ? WHERE id = 1", (capacity,))
    return 1


def write_request_choice(db, operation, field, value):
    """Copy valid fictional fields for inserts; vary only the tested choice."""
    assert field in ("status", "priority")
    if operation == "insert":
        return db.execute(
            """
            INSERT INTO support_requests (
                resident_name, phone_number, town_city, area, category,
                status, priority, created_at, updated_at
            )
            SELECT resident_name, phone_number, town_city, area, category,
                   :status, :priority, created_at, updated_at
            FROM support_requests WHERE id = 1
            """,
            {"status": "open", "priority": "medium", field: value},
        ).lastrowid
    # The column comes only from the fixed allow-list above; values are bound.
    db.execute(f"UPDATE support_requests SET {field} = ? WHERE id = 1", (value,))
    return 1


@pytest.mark.parametrize("operation", ["insert", "update"])
@pytest.mark.parametrize("capacity", [
    pytest.param(1.5, id="fractional-real"),
    pytest.param("1.5", id="fractional-numeric-text"),
    pytest.param("many", id="non-numeric-text"),
    pytest.param(-1, id="negative-integer"),
])
def test_capacity_rejects_non_integer_or_negative_storage(
    integrity_db, db_path, operation, capacity,
):
    before = database_state(db_path)

    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        with integrity_db:
            write_capacity(integrity_db, operation, capacity)

    assert database_state(db_path) == before


@pytest.mark.parametrize("operation", ["insert", "update"])
@pytest.mark.parametrize("capacity, expected", [
    pytest.param(0, 0, id="zero"),
    pytest.param(1, 1, id="one"),
    pytest.param(10, 10, id="ordinary-integer"),
    pytest.param(2**63 - 1, 2**63 - 1, id="largest-sqlite-integer"),
    pytest.param(10.0, 10, id="whole-real-affinity"),
    pytest.param("10", 10, id="numeric-text-affinity"),
    pytest.param("10.0", 10, id="whole-decimal-text-affinity"),
])
def test_capacity_accepts_non_negative_integer_storage_after_affinity(
    integrity_db, db_path, operation, capacity, expected,
):
    with integrity_db:
        centre_id = write_capacity(integrity_db, operation, capacity)

    stored = integrity_db.execute(
        "SELECT capacity, typeof(capacity) FROM cooling_centres WHERE id = ?",
        (centre_id,),
    ).fetchone()
    assert tuple(stored) == (expected, "integer")
    persisted = next(
        row for row in database_state(db_path)["cooling_centres"] if row["id"] == centre_id
    )
    assert persisted["capacity"] == expected


@pytest.mark.parametrize("operation", ["insert", "update"])
@pytest.mark.parametrize("field, value", [
    pytest.param("status", "unsupported_status", id="unsupported-status"),
    pytest.param("priority", "unsupported_priority", id="unsupported-priority"),
])
def test_support_request_rejects_unsupported_status_or_priority(
    integrity_db, db_path, operation, field, value,
):
    before = database_state(db_path)

    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        with integrity_db:
            write_request_choice(integrity_db, operation, field, value)

    assert database_state(db_path) == before


@pytest.mark.parametrize("operation", ["insert", "update"])
@pytest.mark.parametrize(
    "field, value", REQUEST_CHOICES,
    ids=[f"{field}-{value}" for field, value in REQUEST_CHOICES],
)
def test_support_request_accepts_supported_status_and_priority(
    integrity_db, db_path, operation, field, value,
):
    with integrity_db:
        request_id = write_request_choice(integrity_db, operation, field, value)

    persisted = next(
        row for row in database_state(db_path)["support_requests"] if row["id"] == request_id
    )
    expected = {"status": "open", "priority": "medium", field: value}
    assert {choice: persisted[choice] for choice in expected} == expected


def test_support_request_defaults_remain_open_and_medium(integrity_db, db_path):
    persisted = database_state(db_path)["support_requests"]
    assert len(persisted) == 1
    assert persisted[0]["status"] == "open"
    assert persisted[0]["priority"] == "medium"
