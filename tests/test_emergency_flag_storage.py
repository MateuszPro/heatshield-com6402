# This file tests the database rules for emergency flags (US10c).
# The rules hold even for writes that bypass the API: one open flag per request,
# closing fields that match the status, a required note when a flag is closed,
# and closed flags that can never be changed. Flags are never deleted.
# All requests here are fictional.

import sqlite3
from contextlib import closing

import pytest

OPEN = ("open", None, None, None, None)


def connect(db_path):
    connection = sqlite3.connect(db_path)
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def insert_flag(
    connection, request_id, status_fields=OPEN, groups='["unresponsive"]', revision=1
):
    status, closed_by, closed_at, closed_for_revision, note = status_fields
    cursor = connection.execute(
        "INSERT INTO emergency_flags (request_id, groups, raised_for_revision, raised_at, "
        "status, closed_by, closed_at, closed_for_revision, note) "
        "VALUES (?, ?, ?, '2026-11-27T10:00:00.000Z', ?, ?, ?, ?, ?)",
        (
            request_id,
            groups,
            revision,
            status,
            closed_by,
            closed_at,
            closed_for_revision,
            note,
        ),
    )
    return cursor.lastrowid


CLOSED = (
    "escalated",
    "staff-1",
    "2026-11-27T10:05:00.000Z",
    1,
    "Passed to the duty manager.",
)


@pytest.fixture
def request_id(authorised_client, make_request):
    # An ordinary description, so the API raises no flag of its own.
    return make_request(description="My flat is very hot.")["id"]


def test_a_new_request_starts_at_description_revision_one(
    authorised_client, make_request, db_path
):
    created = make_request(description="My flat is very hot.")
    with closing(connect(db_path)) as connection:
        stored = connection.execute(
            "SELECT description_revision, typeof(description_revision) FROM support_requests "
            "WHERE id = ?",
            (created["id"],),
        ).fetchone()
    assert stored == (1, "integer")
    assert created["description_revision"] == 1


@pytest.mark.parametrize("value", [0, -1, 1.5, "one"])
def test_the_description_revision_must_be_a_positive_integer(
    request_id, db_path, value
):
    with closing(connect(db_path)) as connection, pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            "UPDATE support_requests SET description_revision = ? WHERE id = ?",
            (value, request_id),
        )


def test_an_open_flag_and_a_closed_flag_are_accepted(request_id, db_path):
    with closing(connect(db_path)) as connection:
        insert_flag(connection, request_id, CLOSED)
        insert_flag(connection, request_id)
        connection.commit()
        assert connection.execute(
            "SELECT count(*) FROM emergency_flags"
        ).fetchone() == (2,)


def test_only_one_flag_per_request_can_be_open(request_id, db_path):
    with closing(connect(db_path)) as connection:
        insert_flag(connection, request_id)
        with pytest.raises(sqlite3.IntegrityError):
            insert_flag(connection, request_id)


@pytest.mark.parametrize(
    "fields",
    [
        ("open", "staff-1", None, None, None),
        ("open", None, None, None, "A note on an open flag."),
        ("escalated", None, "2026-11-27T10:05:00.000Z", 1, "Note."),
        ("escalated", "staff-1", None, 1, "Note."),
        ("escalated", "staff-1", "2026-11-27T10:05:00.000Z", None, "Note."),
        ("dismissed", "staff-1", "2026-11-27T10:05:00.000Z", 1, None),
        ("dismissed", "staff-1", "2026-11-27T10:05:00.000Z", 1, "   "),
        ("dismissed", "staff-1", "2026-11-27T10:05:00.000Z", 1, "x" * 501),
        ("closed", "staff-1", "2026-11-27T10:05:00.000Z", 1, "Note."),
    ],
)
def test_closing_fields_must_match_the_status(request_id, db_path, fields):
    with closing(connect(db_path)) as connection, pytest.raises(sqlite3.IntegrityError):
        insert_flag(connection, request_id, fields)


@pytest.mark.parametrize("groups", ["[]", "unresponsive", "", '{"a": 1}'])
def test_groups_must_be_a_non_empty_list(request_id, db_path, groups):
    with closing(connect(db_path)) as connection, pytest.raises(sqlite3.IntegrityError):
        insert_flag(connection, request_id, groups=groups)


@pytest.mark.parametrize("revision", [0, 1.5])
def test_the_raised_revision_must_be_a_positive_integer(request_id, db_path, revision):
    with closing(connect(db_path)) as connection, pytest.raises(sqlite3.IntegrityError):
        insert_flag(connection, request_id, revision=revision)


def test_a_flag_must_belong_to_an_existing_request(app, db_path):
    with closing(connect(db_path)) as connection, pytest.raises(sqlite3.IntegrityError):
        insert_flag(connection, 999)


def test_an_open_flag_can_be_closed_once(request_id, db_path):
    with closing(connect(db_path)) as connection:
        flag_id = insert_flag(connection, request_id)
        connection.execute(
            "UPDATE emergency_flags SET status = 'dismissed', closed_by = 'staff-1', "
            "closed_at = '2026-11-27T10:05:00.000Z', closed_for_revision = 1, "
            "note = 'False alarm.' WHERE id = ?",
            (flag_id,),
        )
        connection.commit()
        with pytest.raises(
            sqlite3.IntegrityError, match="Closed emergency flags cannot be changed"
        ):
            connection.execute(
                "UPDATE emergency_flags SET note = 'Changed.' WHERE id = ?", (flag_id,)
            )
        with pytest.raises(
            sqlite3.IntegrityError, match="Closed emergency flags cannot be changed"
        ):
            connection.execute(
                "UPDATE emergency_flags SET status = 'open', closed_by = NULL, closed_at = NULL, "
                "closed_for_revision = NULL, note = NULL WHERE id = ?",
                (flag_id,),
            )


@pytest.mark.parametrize(
    "assignment",
    [
        "groups = '[\"seizure\"]'",
        "raised_for_revision = 2",
        "raised_at = '2026-11-27T11:00:00.000Z'",
    ],
)
def test_how_an_open_flag_was_raised_cannot_be_changed(request_id, db_path, assignment):
    with closing(connect(db_path)) as connection:
        flag_id = insert_flag(connection, request_id)
        with pytest.raises(sqlite3.IntegrityError, match="cannot be changed"):
            connection.execute(
                f"UPDATE emergency_flags SET {assignment} WHERE id = ?", (flag_id,)
            )


@pytest.mark.parametrize("fields", [OPEN, CLOSED])
def test_flags_are_never_deleted(request_id, db_path, fields):
    with closing(connect(db_path)) as connection:
        flag_id = insert_flag(connection, request_id, fields)
        connection.commit()
        with pytest.raises(
            sqlite3.IntegrityError, match="Emergency flags cannot be deleted"
        ):
            connection.execute("DELETE FROM emergency_flags WHERE id = ?", (flag_id,))


def test_a_new_flag_can_be_opened_after_the_last_one_was_closed(request_id, db_path):
    with closing(connect(db_path)) as connection:
        insert_flag(connection, request_id, CLOSED)
        insert_flag(connection, request_id, revision=2)
        connection.commit()
        statuses = connection.execute(
            "SELECT status FROM emergency_flags ORDER BY id"
        ).fetchall()
    assert statuses == [("escalated",), ("open",)]
