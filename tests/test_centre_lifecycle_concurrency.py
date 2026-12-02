"""Deterministic write-lock ordering for real lifecycle and booking races."""

import pytest

from auth_helpers import staff_headers
from db_helpers import database_state
from test_centre_lifecycle import book
from test_centre_lifecycle import centre as centre
from test_centre_operation_concurrency import ordered_requests


@pytest.fixture
def race_headers(app):
    return staff_headers(
        app,
        "fictional-centre-race",
        [
            "centres:write",
            "bookings:read",
            "bookings:write",
            "requests:write",
        ],
    )


def race(app, headers, operations, first):
    second = next(name for name in operations if name != first)
    return dict(
        zip(
            (first, second),
            ordered_requests(app, headers, operations[first], operations[second]),
        )
    )


def new_events(before, after):
    assert after["audit_logs"][: len(before["audit_logs"])] == before["audit_logs"]
    rows = after["audit_logs"][len(before["audit_logs"]) :]
    assert all(row["staff_user_id"] == "fictional-centre-race" for row in rows)
    return [row["action"] for row in rows]


@pytest.mark.parametrize("first", ["reopen", "reassign"])
def test_reopen_and_reassignment_resolve_each_booking_only_once(
    app, authorised_client, valid_payload, centre, race_headers, db_path, first
):
    source, destination = centre(capacity=1), centre(capacity=1)
    booking = book(authorised_client, valid_payload, source)
    assert authorised_client.post(f"/api/centres/{source}/close").status_code == 200
    before = database_state(db_path)
    results = race(
        app,
        race_headers,
        {
            "reopen": ("POST", f"/api/centres/{source}/reopen", {}),
            "reassign": (
                "POST",
                f"/api/bookings/{booking['id']}/reassign",
                {"new_centre_id": destination},
            ),
        },
        first,
    )
    assert results["reopen"][0] == 200
    after = database_state(db_path)
    if first == "reopen":
        assert results["reassign"][0] == 409
        assert results["reassign"][1]["error"]["code"] == "invalid_reassignment"
        assigned = source
        assert new_events(before, after) == [
            "centre.reopened",
            "booking.reassignment_cleared",
        ]
    else:
        assert results["reassign"][0] == 200
        assigned = destination
        assert new_events(before, after) == ["booking.reassigned", "centre.reopened"]
    assert after["support_requests"] == before["support_requests"]
    (saved,) = after["bookings"]
    assert saved == {
        **before["bookings"][0],
        "centre_id": assigned,
        "needs_reassignment": 0,
        "updated_at": saved["updated_at"],
    }
    assert saved["updated_at"] > before["bookings"][0]["updated_at"]
    for site in (source, destination):
        detail = authorised_client.get(f"/api/centres/{site}").get_json()
        assert detail["is_open"] and detail["available_places"] == (
            0 if site == assigned else 1
        )


@pytest.mark.parametrize("first", ["close", "reopen"])
def test_competing_close_and_reopen_leave_flags_consistent_with_last_operation(
    app, authorised_client, valid_payload, centre, race_headers, db_path, first
):
    source = centre(capacity=1)
    book(authorised_client, valid_payload, source)
    path = f"/api/centres/{source}"
    assert authorised_client.post(path + "/close").status_code == 200
    before = database_state(db_path)
    results = race(
        app,
        race_headers,
        {
            "close": ("POST", path + "/close", {}),
            "reopen": ("POST", path + "/reopen", {}),
        },
        first,
    )
    assert results["close"][0] == results["reopen"][0] == 200
    after = database_state(db_path)
    opened_last = first == "close"
    assert bool(after["cooling_centres"][0]["is_open"]) == opened_last
    (saved,) = after["bookings"]
    assert saved == {
        **before["bookings"][0],
        "needs_reassignment": not opened_last,
        "updated_at": saved["updated_at"],
    }
    assert saved["updated_at"] > before["bookings"][0]["updated_at"]
    actions = ["centre.reopened", "booking.reassignment_cleared"]
    if not opened_last:
        actions += ["centre.closed", "booking.reassignment_required"]
    assert new_events(before, after) == actions


@pytest.mark.parametrize("first", ["capacity", "booking"])
def test_capacity_reduction_and_booking_creation_serialise(
    app, authorised_client, valid_payload, centre, race_headers, db_path, first
):
    identifier = centre(capacity=1)
    created = authorised_client.post("/api/requests", json=valid_payload).get_json()
    before = database_state(db_path)
    results = race(
        app,
        race_headers,
        {
            "capacity": ("PATCH", f"/api/centres/{identifier}", {"capacity": 0}),
            "booking": (
                "POST",
                "/api/bookings",
                {"request_id": created["id"], "centre_id": identifier},
            ),
        },
        first,
    )
    after = database_state(db_path)
    assert after["support_requests"] == before["support_requests"]
    if first == "capacity":
        assert results["capacity"][0] == 200
        assert results["booking"][0] == 409
        assert results["booking"][1]["error"]["code"] == "centre_full"
        assert after["cooling_centres"][0]["capacity"] == 0
        assert after["bookings"] == []
        assert new_events(before, after) == ["centre.updated"]
    else:
        assert results["booking"][0] == 201
        assert results["capacity"][0] == 409
        assert results["capacity"][1]["error"]["code"] == "centre_capacity_conflict"
        assert after["cooling_centres"][0]["capacity"] == 1
        assert len(after["bookings"]) == 1
        assert after["bookings"][0]["status"] == "active"
        assert new_events(before, after) == ["booking.created"]
    detail = authorised_client.get(f"/api/centres/{identifier}").get_json()
    assert detail["available_places"] == 0


@pytest.mark.parametrize("first", ["capacity", "reassign"])
def test_capacity_reduction_and_reassignment_recheck_destination(
    app, authorised_client, valid_payload, centre, race_headers, db_path, first
):
    source, destination = centre(), centre(capacity=1)
    booking = book(authorised_client, valid_payload, source)
    assert authorised_client.post(f"/api/centres/{source}/close").status_code == 200
    before = database_state(db_path)
    results = race(
        app,
        race_headers,
        {
            "capacity": ("PATCH", f"/api/centres/{destination}", {"capacity": 0}),
            "reassign": (
                "POST",
                f"/api/bookings/{booking['id']}/reassign",
                {"new_centre_id": destination},
            ),
        },
        first,
    )
    after = database_state(db_path)
    assert after["support_requests"] == before["support_requests"]
    if first == "capacity":
        assert results["capacity"][0] == 200
        assert results["reassign"][0] == 409
        assert results["reassign"][1]["error"]["code"] == "centre_full"
        assert after["bookings"] == before["bookings"]
        assert new_events(before, after) == ["centre.updated"]
    else:
        assert results["reassign"][0] == 200
        assert results["capacity"][0] == 409
        assert results["capacity"][1]["error"]["code"] == "centre_capacity_conflict"
        assert after["bookings"][0]["centre_id"] == destination
        assert after["bookings"][0]["needs_reassignment"] == 0
        assert after["bookings"][0]["created_at"] == before["bookings"][0]["created_at"]
        assert new_events(before, after) == ["booking.reassigned"]
    assert (
        authorised_client.get(f"/api/centres/{destination}").get_json()[
            "available_places"
        ]
        == 0
    )


@pytest.mark.parametrize(
    "operation,method,suffix,status,action",
    [
        ("reopen", "POST", "/reopen", 200, "centre.reopened"),
        ("archive", "DELETE", "", 204, "centre.archived"),
    ],
)
def test_duplicate_concurrent_lifecycle_operations_are_idempotent(
    app, centre, race_headers, db_path, operation, method, suffix, status, action
):
    identifier = centre(is_open=False)
    before = database_state(db_path)
    request = (method, f"/api/centres/{identifier}{suffix}", {})
    results = ordered_requests(app, race_headers, request, request)
    assert [row[0] for row in results] == [status, status]
    if operation == "reopen":
        assert results[0][1] == results[1][1]
    after = database_state(db_path)
    assert after["bookings"] == before["bookings"]
    assert new_events(before, after) == [action]
    assert bool(after["cooling_centres"][0]["deleted_at"]) == (operation == "archive")
    assert bool(after["cooling_centres"][0]["is_open"]) == (operation == "reopen")


@pytest.mark.parametrize("first", ["reopen", "archive"])
def test_reopening_and_archival_cannot_leave_an_open_archived_centre(
    app, centre, race_headers, db_path, first
):
    identifier = centre(is_open=False)
    before = database_state(db_path)
    results = race(
        app,
        race_headers,
        {
            "reopen": ("POST", f"/api/centres/{identifier}/reopen", {}),
            "archive": ("DELETE", f"/api/centres/{identifier}", {}),
        },
        first,
    )
    after = database_state(db_path)
    assert after["bookings"] == before["bookings"]
    if first == "reopen":
        assert results["reopen"][0] == 200
        assert results["archive"][0] == 409
        assert results["archive"][1]["error"]["code"] == "centre_must_be_closed"
        assert after["cooling_centres"][0]["is_open"] == 1
        assert after["cooling_centres"][0]["deleted_at"] is None
        assert new_events(before, after) == ["centre.reopened"]
    else:
        assert results["archive"][0] == 204
        assert results["reopen"][0] == 409
        assert results["reopen"][1]["error"]["code"] == "centre_archived"
        assert after["cooling_centres"][0]["is_open"] == 0
        assert after["cooling_centres"][0]["deleted_at"]
        assert new_events(before, after) == ["centre.archived"]


@pytest.mark.parametrize("first", ["cancel", "archive"])
def test_archival_and_last_active_booking_cancellation_preserve_history(
    app, authorised_client, valid_payload, centre, race_headers, db_path, first
):
    identifier = centre()
    booking = book(authorised_client, valid_payload, identifier)
    assert authorised_client.post(f"/api/centres/{identifier}/close").status_code == 200
    before = database_state(db_path)
    results = race(
        app,
        race_headers,
        {
            "cancel": (
                "PATCH",
                f"/api/bookings/{booking['id']}",
                {"status": "cancelled"},
            ),
            "archive": ("DELETE", f"/api/centres/{identifier}", {}),
        },
        first,
    )
    after = database_state(db_path)
    assert results["cancel"][0] == 200
    assert len(after["bookings"]) == len(before["bookings"]) == 1
    assert after["bookings"][0]["status"] == "cancelled"
    assert after["bookings"][0]["centre_id"] == identifier
    assert after["bookings"][0]["created_at"] == before["bookings"][0]["created_at"]
    if first == "cancel":
        assert results["archive"][0] == 204
        assert after["cooling_centres"][0]["deleted_at"]
        assert new_events(before, after) == ["booking.cancelled", "centre.archived"]
    else:
        assert results["archive"][0] == 409
        assert results["archive"][1]["error"]["code"] == "centre_has_active_bookings"
        assert after["cooling_centres"][0]["deleted_at"] is None
        assert new_events(before, after) == ["booking.cancelled"]
