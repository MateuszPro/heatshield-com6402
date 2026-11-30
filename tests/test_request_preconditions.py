"""Optional request versions at the HTTP boundary and under real SQLite contention."""

import json
import sqlite3
from contextlib import closing
from urllib.parse import urlencode

import pytest

from auth_helpers import staff_headers
from backend.timestamps import parse_utc
from db_helpers import database_state
from test_centre_operation_concurrency import ordered_requests
from test_request_deletion import centre_id as centre_id


VERSION = "expected_request_updated_at"


@pytest.fixture
def resource(authorised_client, valid_payload):
    response = authorised_client.post("/api/requests", json=valid_payload)
    assert response.status_code == 201
    record = response.get_json()
    return f"/api/requests/{record['id']}", record["updated_at"]


def snapshot(db_path):
    """Include private fields, flags, versions, history and related records."""
    with closing(sqlite3.connect(db_path)) as connection:
        return tuple(connection.iterdump())


def assert_stale(response):
    assert response.status_code == 409
    error = response.get_json()["error"]
    assert error["code"] == "request_changed" and "reload" in error["message"].lower()
    assert response.headers["Cache-Control"] == "no-store"


def test_matching_and_stale_noops_preserve_state(authorised_client, resource, db_path):
    path, version = resource
    before = snapshot(db_path)
    body = {VERSION: version, "priority": "medium"}
    noop = authorised_client.patch(path, json=body)
    assert noop.status_code == 200 and noop.get_json()["updated_at"] == version
    assert noop.headers["Cache-Control"] == "no-store"
    assert snapshot(db_path) == before

    # An existing, unversioned client edits the request after the form was shown.
    saved = authorised_client.patch(path, json={"priority": "high"})
    assert saved.status_code == 200 and saved.get_json()["updated_at"] != version
    before = snapshot(db_path)
    for changes in (
        {"priority": "high"},
        {"description": "Synthetic resident collapsed."},
    ):
        assert_stale(authorised_client.patch(path, json={VERSION: version, **changes}))
        assert snapshot(db_path) == before


@pytest.mark.parametrize("method", ["PATCH", "DELETE"])
def test_opaque_historical_version_round_trips(
    authorised_client, resource, db_path, method
):
    path, _ = resource
    previous = "2026-11-22 12:00:00.123456+02:00"
    with closing(sqlite3.connect(db_path)) as db:
        db.execute("UPDATE support_requests SET updated_at = ?", (previous,))
        db.commit()

    def submit(version):
        if method == "PATCH":
            return authorised_client.patch(
                path, json={VERSION: version, "priority": "high"}
            )
        return authorised_client.delete(path, query_string={VERSION: version})

    before = snapshot(db_path)
    for stale in ("2026-11-22T10:00:00.123456Z", " " + previous, "v" * 128):
        assert_stale(submit(stale))
        assert snapshot(db_path) == before
    result = submit(previous)
    assert result.headers["Cache-Control"] == "no-store"
    state = database_state(db_path)
    row = state["support_requests"][0]
    assert parse_utc(row["updated_at"]) > parse_utc(previous)
    (audit,) = state["audit_logs"]
    if method == "PATCH":
        assert result.status_code == 200
        assert result.get_json()["updated_at"] == row["updated_at"]
        assert row["priority"] == "high" and row["deleted_at"] is None
        assert json.loads(audit["after_json"]) == {"priority": "high"}
    else:
        assert result.status_code == 204 and result.data == b""
        assert row["deleted_at"] and audit["action"] == "request.deleted"


@pytest.mark.parametrize(
    "value", [None, False, 3, {}, [], "", " ", "v" * 129, "private\x00tag", "\ud800"]
)
def test_invalid_patch_versions_have_private_errors(
    authorised_client, resource, db_path, value
):
    path, _ = resource
    before = snapshot(db_path)
    invalid = authorised_client.patch(path, json={"priority": "urgent", VERSION: value})
    assert invalid.status_code == 400
    assert invalid.json["error"]["code"] == "invalid_request"
    assert VERSION in invalid.json["error"]["fields"]
    assert b"private" not in invalid.data and b"v" * 129 not in invalid.data
    assert invalid.headers["Cache-Control"] == "no-store"
    assert snapshot(db_path) == before


def test_empty_edit_and_invalid_delete_parameters(authorised_client, resource, db_path):
    path, version = resource
    before = snapshot(db_path)
    assert authorised_client.patch(path, json={VERSION: version}).status_code == 400
    for values in ([version, version], [""], ["  "], ["v" * 129], ["private\x00tag"]):
        response = authorised_client.delete(
            path, query_string=[(VERSION, value) for value in values]
        )
        assert (
            response.status_code == 400
            and response.json["error"]["code"] == "invalid_request"
        )
        assert b"private" not in response.data and b"v" * 129 not in response.data
        assert response.headers["Cache-Control"] == "no-store"
    assert snapshot(db_path) == before


def test_unexpected_write_queries_preserve_state(authorised_client, resource, db_path):
    path, original = resource
    edit = authorised_client.patch(path, json={"priority": "high"})
    assert edit.status_code == 200
    current = edit.json["updated_at"]
    assert current != original
    before = snapshot(db_path)

    # A successful PATCH with this description would create an emergency flag.
    change = {"description": "Synthetic resident collapsed."}
    for method, query, body in (
        ("DELETE", {"expected_request_update_at": original}, None),
        ("DELETE", {VERSION: current, "extra": "unexpected"}, None),
        ("DELETE", "&&", None),
        ("PATCH", {VERSION: original}, change),
        ("PATCH", {VERSION: current}, {VERSION: current, **change}),
        ("PATCH", {"extra": "unexpected"}, {VERSION: current, **change}),
    ):
        response = authorised_client.open(
            path, method=method, query_string=query, json=body
        )
        assert response.status_code == 400, (method, query)
        assert response.json["error"]["code"] == "invalid_request"
        assert response.headers["Cache-Control"] == "no-store"
        assert snapshot(db_path) == before


def test_versioned_writes_to_missing_or_deleted_requests(
    authorised_client, resource, db_path
):
    path, _ = resource
    assert authorised_client.delete(path).status_code == 204
    before = snapshot(db_path)
    for unavailable in (path, "/api/requests/9999"):
        for response in (
            authorised_client.patch(
                unavailable, json={VERSION: "stale", "priority": "high"}
            ),
            authorised_client.delete(unavailable, query_string={VERSION: "stale"}),
        ):
            assert (
                response.status_code == 404
                and response.json["error"]["code"] == "request_not_found"
            )
            assert response.headers["Cache-Control"] == "no-store"
    assert snapshot(db_path) == before


def test_write_authentication_precedes_private_version_validation(
    app, resource, db_path
):
    path, _ = resource
    before = snapshot(db_path)
    client = app.test_client()
    read_only = staff_headers(app, "read-only", ["requests:read"])
    for headers, expected in (({}, 401), (read_only, 403)):
        for response in (
            client.patch(path, json={VERSION: None}, headers=headers),
            client.delete(path, query_string={VERSION: ""}, headers=headers),
            client.patch(
                path,
                query_string={VERSION: "old"},
                json={"priority": "high"},
                headers=headers,
            ),
            client.delete(
                path,
                query_string={"expected_request_update_at": "old"},
                headers=headers,
            ),
        ):
            assert response.status_code == expected
            assert response.headers["Cache-Control"] == "no-store"
    assert snapshot(db_path) == before


def test_stale_precedes_booking_and_emergency_conflicts(
    authorised_client, resource, db_path, centre_id
):
    path, stale = resource
    flagged = authorised_client.patch(
        path, json={"description": "Synthetic resident collapsed."}
    )
    assert flagged.status_code == 200 and flagged.json["emergency"]["status"] == "open"
    version = flagged.json["updated_at"]
    booking = authorised_client.post(
        "/api/bookings", json={"request_id": flagged.json["id"], "centre_id": centre_id}
    )
    assert booking.status_code == 201

    def protected_writes(expected):
        return (
            authorised_client.patch(
                path, json={VERSION: expected, "status": "resolved"}
            ),
            authorised_client.delete(path, query_string={VERSION: expected}),
        )

    before = snapshot(db_path)
    for response in protected_writes(stale):
        assert_stale(response)
    for response in protected_writes(version):
        assert (
            response.status_code == 409
            and response.json["error"]["code"] == "active_booking_conflict"
        )
    assert snapshot(db_path) == before
    cancelled = authorised_client.patch(
        f"/api/bookings/{booking.json['id']}", json={"status": "cancelled"}
    )
    assert cancelled.status_code == 200
    before = snapshot(db_path)
    for response in protected_writes(version):
        assert (
            response.status_code == 409
            and response.json["error"]["code"] == "emergency_review_required"
        )
    assert snapshot(db_path) == before


@pytest.mark.parametrize("competitor", ["PATCH", "DELETE"])
def test_two_staff_writing_same_reviewed_version(app, resource, db_path, competitor):
    path, reviewed = resource
    edit = ("PATCH", path, {VERSION: reviewed, "priority": "high"})
    if competitor == "DELETE":
        second = ("DELETE", path + "?" + urlencode({VERSION: reviewed}), None)
    else:
        second = (
            "PATCH",
            path,
            {
                VERSION: reviewed,
                "priority": "urgent",
                "description": "Synthetic resident collapsed.",
            },
        )
    first_headers = staff_headers(app, "first-editor", ["requests:write"])
    second_headers = staff_headers(app, "second-editor", ["requests:write"])
    winner, rejected = ordered_requests(
        app, first_headers, edit, second, second_headers=second_headers
    )
    assert winner[0] == 200
    assert rejected[0] == 409 and rejected[1]["error"]["code"] == "request_changed"
    state = database_state(db_path)
    (row,) = state["support_requests"]
    assert (
        row["deleted_at"] is None
        and row["priority"] == "high"
        and row["description"] is None
    )
    assert row["updated_at"] == winner[1]["updated_at"]
    assert parse_utc(row["updated_at"]) > parse_utc(reviewed)
    (audit,) = state["audit_logs"]
    assert (audit["action"], audit["staff_user_id"]) == (
        "request.updated",
        "first-editor",
    )
    assert json.loads(audit["before_json"]) == {"priority": "medium"}
    assert json.loads(audit["after_json"]) == {"priority": "high"}
    with closing(sqlite3.connect(db_path)) as db:
        assert db.execute("SELECT count(*) FROM emergency_flags").fetchone()[0] == 0
