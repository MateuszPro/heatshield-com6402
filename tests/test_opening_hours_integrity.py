"""Structured opening-hours requirements, using fictional SQLite data.

The shared app fixture creates an isolated database from the real ORM metadata.
Missing minute columns are reported as an unimplemented schema requirement before
any validation assertion: an OperationalError is never evidence of rejection by
a constraint. Existing API contract tests remain separate compatibility controls.
"""

import sqlite3
from contextlib import closing

import pytest

from db_helpers import database_state


MINUTE_COLUMNS = {"opens_at_minutes", "closes_at_minutes"}


@pytest.fixture
def hours_db(app, db_path):
    """Commit a fictional centre using fields shared by both schema versions."""
    with closing(sqlite3.connect(db_path)) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        with connection:
            connection.execute(
                "INSERT INTO cooling_centres (id, name, capacity, area) "
                "VALUES (1, ?, 5, ?)",
                ("Fictional Opening Hours Hall", "Fictional Ward"),
            )
        yield connection


def centre_columns(connection):
    # Include generated columns so a stored derived string cannot evade checks.
    return {
        row["name"]: dict(row)
        for row in connection.execute("PRAGMA table_xinfo(cooling_centres)")
    }


def require_structured_columns(connection):
    """Fail explicitly at the schema prerequisite, without masking SQL errors."""
    columns = centre_columns(connection)
    missing = MINUTE_COLUMNS - columns.keys()
    assert not missing, (
        "Unimplemented structured opening-hours storage: missing columns "
        f"{', '.join(sorted(missing))}. Minute validation and derived API "
        "behaviour have not been reached; this is not a validation defect."
    )
    return columns


def prepare_structured_hours(connection):
    """Start updates from a committed, valid pair, then inspect failures alone."""
    require_structured_columns(connection)
    with connection:
        connection.execute(
            "UPDATE cooling_centres SET opens_at_minutes = 540, "
            "closes_at_minutes = 1080 WHERE id = 1"
        )


def write_hours(connection, operation, opens, closes):
    """Use bound raw writes so application coercion cannot hide storage defects."""
    if operation == "insert":
        return connection.execute(
            "INSERT INTO cooling_centres "
            "(name, capacity, opens_at_minutes, closes_at_minutes) "
            "VALUES (?, 5, ?, ?)",
            ("Fictional Additional Hours Hall", opens, closes),
        ).lastrowid
    assert operation == "update"
    connection.execute(
        "UPDATE cooling_centres SET opens_at_minutes = ?, "
        "closes_at_minutes = ? WHERE id = 1",
        (opens, closes),
    )
    return 1


def assert_persisted_hours(connection, db_path, centre_id, opens, closes):
    stored = connection.execute(
        "SELECT opens_at_minutes, closes_at_minutes, "
        "typeof(opens_at_minutes), typeof(closes_at_minutes) "
        "FROM cooling_centres WHERE id = ?",
        (centre_id,),
    ).fetchone()
    assert tuple(stored) == (
        opens, closes,
        "null" if opens is None else "integer",
        "null" if closes is None else "integer",
    )
    # A separate connection verifies that the transaction was actually committed.
    centre = next(
        row for row in database_state(db_path)["cooling_centres"]
        if row["id"] == centre_id
    )
    assert (centre["opens_at_minutes"], centre["closes_at_minutes"]) == (opens, closes)


def test_opening_hours_columns_are_nullable_integers(hours_db):
    columns = require_structured_columns(hours_db)
    for name in sorted(MINUTE_COLUMNS):
        assert columns[name]["type"].upper() == "INTEGER", name
        assert columns[name]["notnull"] == 0, name
        assert columns[name]["dflt_value"] is None, name


def test_opening_hours_text_is_not_a_stored_column(hours_db):
    stored_columns = {
        name for name, column in centre_columns(hours_db).items()
        if column["hidden"] != 2  # A virtual generated column is not stored.
    }
    assert "opening_hours" not in stored_columns, (
        "Unimplemented schema replacement: opening_hours is still a stored "
        "column; the API value must be derived from the minute pair."
    )


@pytest.mark.parametrize("operation", ["insert", "update"])
@pytest.mark.parametrize("opens, closes", [
    pytest.param(540, 1080, id="ordinary"),
    pytest.param(0, 1439, id="lower-and-upper-boundaries"),
    pytest.param(1439, 0, id="upper-and-lower-boundaries"),
    pytest.param(1320, 360, id="overnight"),
    pytest.param(540, 540, id="equal-endpoints"),
    pytest.param(0, 0, id="equal-midnight"),
])
def test_opening_hours_accept_valid_integer_pairs(
    hours_db, db_path, operation, opens, closes,
):
    prepare_structured_hours(hours_db)
    with hours_db:
        centre_id = write_hours(hours_db, operation, opens, closes)
    assert_persisted_hours(hours_db, db_path, centre_id, opens, closes)


@pytest.mark.parametrize("operation", ["insert", "update"])
def test_opening_hours_accept_paired_nulls(hours_db, db_path, operation):
    prepare_structured_hours(hours_db)
    with hours_db:
        centre_id = write_hours(hours_db, operation, None, None)
    assert_persisted_hours(hours_db, db_path, centre_id, None, None)


@pytest.mark.parametrize("operation", ["insert", "update"])
@pytest.mark.parametrize("opens, closes", [
    pytest.param(None, 1080, id="missing-opening"),
    pytest.param(540, None, id="missing-closing"),
])
def test_opening_hours_reject_half_null_pairs_without_changing_records(
    hours_db, db_path, operation, opens, closes,
):
    prepare_structured_hours(hours_db)
    before = database_state(db_path)
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        with hours_db:
            write_hours(hours_db, operation, opens, closes)
    assert database_state(db_path) == before


@pytest.mark.parametrize("operation", ["insert", "update"])
@pytest.mark.parametrize("endpoint", ["opens_at_minutes", "closes_at_minutes"])
@pytest.mark.parametrize("value", [
    pytest.param(-1, id="negative"),
    pytest.param(1440, id="past-last-minute"),
])
def test_opening_hours_reject_out_of_range_minutes_without_changing_records(
    hours_db, db_path, operation, endpoint, value,
):
    prepare_structured_hours(hours_db)
    pair = {"opens_at_minutes": 540, "closes_at_minutes": 1080, endpoint: value}
    before = database_state(db_path)
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        with hours_db:
            write_hours(hours_db, operation, pair["opens_at_minutes"], pair["closes_at_minutes"])
    assert database_state(db_path) == before


@pytest.mark.parametrize("operation", ["insert", "update"])
@pytest.mark.parametrize("endpoint", ["opens_at_minutes", "closes_at_minutes"])
@pytest.mark.parametrize("value", [
    pytest.param(540.5, id="fractional-real"),
    pytest.param("540.5", id="fractional-numeric-text"),
    pytest.param("later", id="non-numeric-text"),
    pytest.param(b"540", id="numeric-looking-blob"),
])
def test_opening_hours_reject_non_integer_storage_without_changing_records(
    hours_db, db_path, operation, endpoint, value,
):
    prepare_structured_hours(hours_db)
    pair = {"opens_at_minutes": 540, "closes_at_minutes": 1080, endpoint: value}
    before = database_state(db_path)
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        with hours_db:
            write_hours(hours_db, operation, pair["opens_at_minutes"], pair["closes_at_minutes"])
    assert database_state(db_path) == before


@pytest.mark.parametrize("operation", ["insert", "update"])
@pytest.mark.parametrize("opens, closes", [
    pytest.param(540.0, 1080.0, id="whole-real-affinity"),
    pytest.param("540", "1080", id="integer-text-affinity"),
    pytest.param("540.0", "1080.0", id="whole-decimal-text-affinity"),
    pytest.param("5.4e2", "1.08e3", id="whole-exponent-text-affinity"),
])
def test_opening_hours_accept_legitimate_sqlite_integer_affinity(
    hours_db, db_path, operation, opens, closes,
):
    prepare_structured_hours(hours_db)
    with hours_db:
        centre_id = write_hours(hours_db, operation, opens, closes)
    assert_persisted_hours(hours_db, db_path, centre_id, 540, 1080)


@pytest.mark.parametrize("opens, closes, formatted", [
    pytest.param(540, 1080, "09:00-18:00", id="ordinary"),
    pytest.param(1320, 360, "22:00-06:00", id="overnight"),
    pytest.param(540, 540, "09:00-09:00", id="equal-endpoints"),
    pytest.param(0, 0, "00:00-00:00", id="equal-midnight"),
    pytest.param(0, 1, "00:00-00:01", id="opening-at-midnight"),
    pytest.param(1439, 0, "23:59-00:00", id="closing-at-midnight"),
    pytest.param(None, None, None, id="unspecified"),
])
def test_structured_hours_round_trip_through_unchanged_list_and_detail_contract(
    hours_db, db_path, authorised_client, opens, closes, formatted,
):
    prepare_structured_hours(hours_db)
    with hours_db:
        write_hours(hours_db, "update", opens, closes)
    before = database_state(db_path)
    expected = {
        "id": 1, "name": "Fictional Opening Hours Hall", "capacity": 5,
        "area": "Fictional Ward", "is_open": True, "available_places": 5,
        "opening_hours": formatted, "is_archived": False,
        "address": None,
        "postcode": None,
        "latitude": None,
        "longitude": None,
        "location_source": None,
    }

    listed = authorised_client.get("/api/centres")
    detail = authorised_client.get("/api/centres/1")

    assert listed.status_code == 200, listed.get_json()
    assert detail.status_code == 200, detail.get_json()
    # Exact equality also prevents exposing internal minute columns in the API.
    assert listed.get_json() == [expected]
    assert detail.get_json() == expected
    assert database_state(db_path) == before
    assert_persisted_hours(hours_db, db_path, 1, opens, closes)


def test_structured_hours_do_not_gate_booking_or_override_operational_closure(
    hours_db, db_path, authorised_client, valid_payload,
):
    prepare_structured_hours(hours_db)
    bookings = []
    for index, (opens, closes) in enumerate(((0, 1), (720, 721), (540, 540), (None, None))):
        # Both disjoint short intervals must permit booking without clock mocks.
        # Equal and unspecified hours must also retain informational semantics.
        with hours_db:
            write_hours(hours_db, "update", opens, closes)
        request = authorised_client.post("/api/requests", json={
            **valid_payload, "resident_name": f"Fictional Hours Resident {index}",
        })
        assert request.status_code == 201, request.get_json()
        response = authorised_client.post("/api/bookings", json={
            "request_id": request.get_json()["id"], "centre_id": 1,
        })
        assert response.status_code == 201, response.get_json()
        booking = response.get_json()
        assert booking["status"] == "active"
        assert booking["request_id"] == request.get_json()["id"]
        assert booking["centre_id"] == 1
        persisted = next(row for row in database_state(db_path)["bookings"] if row["id"] == booking["id"])
        assert persisted["status"] == "active"
        assert persisted["request_id"] == booking["request_id"]
        assert persisted["centre_id"] == 1
        bookings.append(booking)
        detail = authorised_client.get("/api/centres/1")
        assert detail.status_code == 200
        assert detail.get_json()["is_open"] is True
        assert detail.get_json()["available_places"] == 4 - index
        assert_persisted_hours(hours_db, db_path, 1, opens, closes)

    # Retain an overnight interval across closure, with one place still free.
    with hours_db:
        write_hours(hours_db, "update", 1320, 360)
    before_closure = database_state(db_path)
    closed = authorised_client.post("/api/centres/1/close", json={})
    assert closed.status_code == 200, closed.get_json()
    assert closed.get_json() == {
        "id": 1, "name": "Fictional Opening Hours Hall", "capacity": 5,
        "area": "Fictional Ward", "is_open": False, "available_places": 0,
        "opening_hours": "22:00-06:00", "is_archived": False,
        "address": None,
        "postcode": None,
        "latitude": None,
        "longitude": None,
        "location_source": None,
    }
    after_closure = database_state(db_path)
    assert after_closure["cooling_centres"] == [
        {**before_closure["cooling_centres"][0], "is_open": 0},
    ]
    assert after_closure["support_requests"] == before_closure["support_requests"]
    assert len(after_closure["bookings"]) == len(bookings) == 4
    for previous, current in zip(before_closure["bookings"], after_closure["bookings"]):
        assert current == {
            **previous, "needs_reassignment": 1, "updated_at": current["updated_at"],
        }
        assert current["updated_at"] > previous["updated_at"]
    assert_persisted_hours(hours_db, db_path, 1, 1320, 360)

    request = authorised_client.post("/api/requests", json={
        **valid_payload, "resident_name": "Fictional Resident After Closure",
    })
    assert request.status_code == 201, request.get_json()
    before_rejection = database_state(db_path)
    rejected = authorised_client.post("/api/bookings", json={
        "request_id": request.get_json()["id"], "centre_id": 1,
    })
    assert rejected.status_code == 409, rejected.get_json()
    assert rejected.get_json()["error"]["code"] == "centre_closed"
    # Includes audit rows: a rejected booking must not create a success event.
    assert database_state(db_path) == before_rejection
