# This file tests competing centre closures and booking changes.
# Real API requests use separate SQLite connections and verified staff tokens.
# Events control write-lock order without sleeps or mocked business operations.
# Persisted records, capacity and audit history must describe the same outcome.

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Event, Lock, local

import pytest

from backend.heatshield_api.db import get_db
from backend.heatshield_api.services import booking_service


@pytest.fixture
def race_centres(app):
    """Provide one source and two destinations using fictional test records."""
    with app.app_context():
        db = get_db()
        db.executemany(
            "INSERT INTO cooling_centres (id, name, capacity, is_open) VALUES (?, ?, ?, ?)",
            [(1, "Race Source", 5, 1), (2, "Race Destination A", 1, 1),
             (3, "Race Destination B", 1, 1)],
        )
        db.commit()
    return 1, 2, 3


def make_booking(client, payload, centre_id=1):
    """Create a request and booking through their authorised endpoints."""
    request = client.post("/api/requests", json=payload)
    assert request.status_code == 201
    response = client.post(
        "/api/bookings", json={"request_id": request.get_json()["id"], "centre_id": centre_id}
    )
    assert response.status_code == 201
    return response.get_json()


def prepare_closed_source(app):
    """Set up pre-existing flagged bookings without using the operation under test."""
    with app.app_context():
        db = get_db()
        db.execute("UPDATE cooling_centres SET is_open = 0 WHERE id = ?", (1,))
        db.execute(
            "UPDATE bookings SET needs_reassignment = 1 WHERE centre_id = ? AND status = 'active'",
            (1,),
        )
        db.commit()


def snapshot(app, client):
    """Read every relevant persisted row and the API's calculated availability."""
    with app.app_context():
        db = get_db()
        state = {
            table: [dict(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY id")]
            for table in ("support_requests", "cooling_centres", "bookings", "audit_logs")
        }
    for booking in state["bookings"]:
        booking["needs_reassignment"] = bool(booking["needs_reassignment"])
    response = client.get("/api/centres")
    assert response.status_code == 200
    state["availability"] = {row["id"]: row for row in response.get_json()}
    return state


def event(action, entity_id, before, after):
    """Describe an expected event without depending on its generated timestamp."""
    return {
        "action": action,
        "entity_type": "cooling_centre" if action == "centre.closed" else "booking",
        "entity_id": entity_id,
        "staff_user_id": "test-staff-1",
        "before": before,
        "after": after,
    }


def assert_events(before, after, expected):
    """Require exact new events while preserving every earlier audit record."""
    assert after["audit_logs"][:len(before["audit_logs"])] == before["audit_logs"]
    actual = []
    for row in after["audit_logs"][len(before["audit_logs"]):]:
        actual.append({
            "action": row["action"], "entity_type": row["entity_type"],
            "entity_id": row["entity_id"], "staff_user_id": row["staff_user_id"],
            "before": json.loads(row["before_json"]) if row["before_json"] else None,
            "after": json.loads(row["after_json"]),
        })
    # JSON comparisons distinguish boolean flags from SQLite integers.
    assert sorted(json.dumps(row, sort_keys=True) for row in actual) == sorted(
        json.dumps(row, sort_keys=True) for row in expected
    )


def assert_identity_and_time(original, updated):
    """Keep booking identity and creation history while advancing update time."""
    for field in ("id", "request_id", "created_at"):
        assert updated[field] == original[field]
    assert datetime.fromisoformat(updated["updated_at"]) > datetime.fromisoformat(
        original["updated_at"]
    )


def close_operation(centre_id):
    return "POST", f"/api/centres/{centre_id}/close", {}


def move_operation(booking_id, centre_id):
    return "POST", f"/api/bookings/{booking_id}/reassign", {"new_centre_id": centre_id}


def ordered_requests(app, auth_headers, monkeypatch, first, second):
    """Run real requests while holding the first write lock until its rival arrives."""
    first_ready = Event()
    second_ready = Event()
    first_locked = Event()
    thread_state = local()
    connection_ids = set()
    beginnings = set()
    guard = Lock()

    class CoordinatedConnection:
        """Delegate real SQLite operations, coordinating only BEGIN IMMEDIATE."""

        def __init__(self, connection, position):
            self.connection = connection
            self.position = position

        def __getattr__(self, name):
            return getattr(self.connection, name)

        def __enter__(self):
            self.connection.__enter__()
            return self

        def __exit__(self, *args):
            return self.connection.__exit__(*args)

        def execute(self, sql, parameters=()):
            if sql.strip().upper() == "BEGIN IMMEDIATE":
                with guard:
                    beginnings.add(self.position)
                if self.position == 0:
                    cursor = self.connection.execute(sql, parameters)
                    first_locked.set()
                    first_ready.set()
                    assert second_ready.wait(timeout=10)
                    return cursor
                assert first_locked.wait(timeout=10)
                second_ready.set()
            return self.connection.execute(sql, parameters)

    def coordinated_db():
        connection = get_db()
        with guard:
            connection_ids.add(id(connection))
        return CoordinatedConnection(connection, thread_state.position)

    def perform(position, operation):
        thread_state.position = position
        try:
            method, url, body = operation
            with app.test_client() as worker:
                response = worker.open(url, method=method, json=body, headers=auth_headers)
            return response.status_code, response.get_json()
        finally:
            # Missing pre-implementation endpoints must fail promptly, not hang.
            (first_ready if position == 0 else second_ready).set()

    with monkeypatch.context() as patches:
        patches.setattr(booking_service, "get_db", coordinated_db)
        centre_service = sys.modules.get("backend.heatshield_api.services.centre_service")
        if centre_service is not None:
            patches.setattr(centre_service, "get_db", coordinated_db)
        with ThreadPoolExecutor(max_workers=2) as executor:
            first_result = executor.submit(perform, 0, first)
            assert first_ready.wait(timeout=10)
            if not first_locked.is_set():
                pytest.fail(f"First endpoint did not acquire its write lock: {first_result.result()}")
            second_result = executor.submit(perform, 1, second)
            results = first_result.result(timeout=15), second_result.result(timeout=15)

    assert beginnings == {0, 1}, results
    assert len(connection_ids) == 2
    return results


@pytest.mark.parametrize("first", ["closure", "creation"])
def test_closure_and_booking_creation_are_consistent(
    app, authorised_client, auth_headers, valid_payload, race_centres, monkeypatch, first
):
    """A booking wins before closure and is flagged, or loses to the closed centre."""
    created = authorised_client.post("/api/requests", json=valid_payload)
    assert created.status_code == 201
    request_id = created.get_json()["id"]
    before = snapshot(app, authorised_client)
    operations = {
        "closure": close_operation(1),
        "creation": ("POST", "/api/bookings", {"request_id": request_id, "centre_id": 1}),
    }
    second = "creation" if first == "closure" else "closure"
    results = dict(zip((first, second), ordered_requests(
        app, auth_headers, monkeypatch, operations[first], operations[second]
    )))
    after = snapshot(app, authorised_client)

    assert results["closure"][0] == 200
    assert after["support_requests"] == before["support_requests"]
    assert after["cooling_centres"][1:] == before["cooling_centres"][1:]
    assert after["availability"][1]["is_open"] is False
    assert after["availability"][1]["available_places"] == 0
    expected = [event("centre.closed", 1, {"is_open": True}, {"is_open": False})]
    if first == "closure":
        assert results["creation"][0] == 409
        assert results["creation"][1]["error"]["code"] == "centre_closed"
        assert after["bookings"] == []
    else:
        assert results["creation"][0] == 201
        booking = results["creation"][1]
        saved = after["bookings"][0]
        assert_identity_and_time(booking, saved)
        assert saved["centre_id"] == 1 and saved["status"] == "active"
        assert saved["needs_reassignment"] is True
        assert len(after["bookings"]) == 1
        expected.extend([
            event("booking.created", booking["id"], None, {
                "request_id": request_id, "centre_id": 1,
                "status": "active", "needs_reassignment": False,
            }),
            event("booking.reassignment_required", booking["id"],
                  {"centre_id": 1, "needs_reassignment": False},
                  {"centre_id": 1, "needs_reassignment": True}),
        ])
    assert_events(before, after, expected)


@pytest.mark.parametrize("first", ["closure", "move"])
def test_destination_closure_and_reassignment_are_consistent(
    app, authorised_client, auth_headers, valid_payload, race_centres, monkeypatch, first
):
    """A completed move can be flagged by closure; a later move must be rejected."""
    booking = make_booking(authorised_client, valid_payload)
    prepare_closed_source(app)
    before = snapshot(app, authorised_client)
    operations = {"closure": close_operation(2), "move": move_operation(booking["id"], 2)}
    second = "move" if first == "closure" else "closure"
    results = dict(zip((first, second), ordered_requests(
        app, auth_headers, monkeypatch, operations[first], operations[second]
    )))
    after = snapshot(app, authorised_client)

    assert results["closure"][0] == 200
    assert after["support_requests"] == before["support_requests"]
    assert after["availability"][1] == before["availability"][1]
    assert after["availability"][3] == before["availability"][3]
    assert after["availability"][2]["is_open"] is False
    assert after["availability"][2]["available_places"] == 0
    expected = [event("centre.closed", 2, {"is_open": True}, {"is_open": False})]
    if first == "closure":
        assert results["move"][0] == 409
        assert results["move"][1]["error"]["code"] == "centre_closed"
        assert after["bookings"] == before["bookings"]
    else:
        assert results["move"][0] == 200
        moved = results["move"][1]
        saved = after["bookings"][0]
        assert_identity_and_time(before["bookings"][0], moved)
        assert_identity_and_time(moved, saved)
        assert saved["centre_id"] == 2 and saved["status"] == "active"
        assert saved["needs_reassignment"] is True
        expected.extend([
            event("booking.reassigned", booking["id"],
                  {"centre_id": 1, "needs_reassignment": True},
                  {"centre_id": 2, "needs_reassignment": False}),
            event("booking.reassignment_required", booking["id"],
                  {"centre_id": 2, "needs_reassignment": False},
                  {"centre_id": 2, "needs_reassignment": True}),
        ])
    assert_events(before, after, expected)


@pytest.mark.parametrize("winner_index", [0, 1])
def test_two_moves_cannot_take_the_same_final_place(
    app, authorised_client, auth_headers, valid_payload, race_centres, monkeypatch, winner_index
):
    """Capacity is checked under the write lock and the losing booking stays intact."""
    bookings = [make_booking(authorised_client, valid_payload) for _ in range(2)]
    prepare_closed_source(app)
    before = snapshot(app, authorised_client)
    winner, loser = bookings[winner_index], bookings[1 - winner_index]
    won, lost = ordered_requests(
        app, auth_headers, monkeypatch,
        move_operation(winner["id"], 2), move_operation(loser["id"], 2),
    )
    after = snapshot(app, authorised_client)

    assert won[0] == 200
    assert lost[0] == 409 and lost[1]["error"]["code"] == "centre_full"
    assert after["support_requests"] == before["support_requests"]
    assert after["cooling_centres"] == before["cooling_centres"]
    assert len(after["bookings"]) == 2
    assert after["bookings"][winner_index] == won[1]
    assert_identity_and_time(before["bookings"][winner_index], won[1])
    assert after["bookings"][1 - winner_index] == before["bookings"][1 - winner_index]
    assert won[1]["centre_id"] == 2 and won[1]["needs_reassignment"] is False
    assert won[1]["status"] == "active"
    assert after["availability"][2]["available_places"] == 0
    assert after["availability"][1] == before["availability"][1]
    assert after["availability"][3] == before["availability"][3]
    assert_events(before, after, [event(
        "booking.reassigned", winner["id"],
        {"centre_id": 1, "needs_reassignment": True},
        {"centre_id": 2, "needs_reassignment": False},
    )])


@pytest.mark.parametrize("first_destination", [2, 3])
def test_two_moves_of_one_booking_cannot_both_succeed(
    app, authorised_client, auth_headers, valid_payload, race_centres, monkeypatch,
    first_destination,
):
    """The second move rechecks the cleared flag and cannot relocate the booking again."""
    booking = make_booking(authorised_client, valid_payload)
    prepare_closed_source(app)
    before = snapshot(app, authorised_client)
    other_destination = 3 if first_destination == 2 else 2
    won, lost = ordered_requests(
        app, auth_headers, monkeypatch, move_operation(booking["id"], first_destination),
        move_operation(booking["id"], other_destination),
    )
    after = snapshot(app, authorised_client)

    assert won[0] == 200
    assert lost[0] == 409 and lost[1]["error"]["code"] == "invalid_reassignment"
    assert after["support_requests"] == before["support_requests"]
    assert after["cooling_centres"] == before["cooling_centres"]
    assert after["bookings"] == [won[1]]
    assert_identity_and_time(before["bookings"][0], won[1])
    assert won[1]["centre_id"] == first_destination
    assert won[1]["needs_reassignment"] is False and won[1]["status"] == "active"
    assert after["availability"][first_destination]["available_places"] == 0
    assert after["availability"][other_destination] == before["availability"][other_destination]
    assert after["availability"][1] == before["availability"][1]
    assert_events(before, after, [event(
        "booking.reassigned", booking["id"],
        {"centre_id": 1, "needs_reassignment": True},
        {"centre_id": first_destination, "needs_reassignment": False},
    )])


@pytest.mark.parametrize("first", ["cancellation", "move"])
def test_cancellation_and_reassignment_keep_booking_and_audit_consistent(
    app, authorised_client, auth_headers, valid_payload, race_centres, monkeypatch, first
):
    """Cancellation either prevents a move or cancels its newly saved destination."""
    booking = make_booking(authorised_client, valid_payload)
    prepare_closed_source(app)
    before = snapshot(app, authorised_client)
    operations = {
        "cancellation": ("PATCH", f"/api/bookings/{booking['id']}", {"status": "cancelled"}),
        "move": move_operation(booking["id"], 2),
    }
    second = "move" if first == "cancellation" else "cancellation"
    results = dict(zip((first, second), ordered_requests(
        app, auth_headers, monkeypatch, operations[first], operations[second]
    )))
    after = snapshot(app, authorised_client)

    assert results["cancellation"][0] == 200
    saved = results["cancellation"][1]
    assert after["bookings"] == [saved]
    assert_identity_and_time(before["bookings"][0], saved)
    assert saved["status"] == "cancelled" and saved["needs_reassignment"] is False
    assert after["support_requests"] == before["support_requests"]
    assert after["cooling_centres"] == before["cooling_centres"]
    assert after["availability"] == before["availability"]
    expected = []
    if first == "cancellation":
        assert results["move"][0] == 409
        assert results["move"][1]["error"]["code"] == "invalid_reassignment"
        assert saved["centre_id"] == 1
    else:
        assert results["move"][0] == 200
        assert saved["centre_id"] == 2
        assert_identity_and_time(results["move"][1], saved)
        expected.append(event(
            "booking.reassigned", booking["id"],
            {"centre_id": 1, "needs_reassignment": True},
            {"centre_id": 2, "needs_reassignment": False},
        ))
    expected.append(event(
        "booking.cancelled", booking["id"],
        {"status": "active", "needs_reassignment": first == "cancellation"},
        {"status": "cancelled", "needs_reassignment": False},
    ))
    assert_events(before, after, expected)
