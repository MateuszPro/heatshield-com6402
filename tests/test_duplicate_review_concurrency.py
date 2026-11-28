# This file checks concurrent duplicate reviews and request edits.
# Real Flask endpoints use separate SQLite connections with deterministic ordering.
# Candidate and history reads must retain one consistent database snapshot.

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Event, Lock, local

import pytest
from sqlalchemy import event

from backend.heatshield_api.db import get_engine
from db_helpers import database_state


@pytest.fixture
def pair(authorised_client, valid_payload):
    responses = [authorised_client.post("/api/requests", json=valid_payload) for _ in range(2)]
    assert all(response.status_code == 201 for response in responses)
    return tuple(response.get_json() for response in responses)


def body(source, candidate, decision="accepted"):
    return {
        "candidate_request_id": candidate["id"], "decision": decision,
        "expected_request_updated_at": source["updated_at"],
        "expected_candidate_updated_at": candidate["updated_at"],
    }


def race(app, auth_headers, operations, first):
    """Hold the first real write lock until the competing endpoint reaches BEGIN."""
    first_locked = Event()
    second_attempting = Event()
    worker_context = local()
    connections = set()
    connection_lock = Lock()

    def before_execute(connection, cursor, statement, parameters, context, many):
        if statement.strip().upper() != "BEGIN IMMEDIATE":
            return
        with connection_lock:
            connections.add(id(connection.connection.dbapi_connection))
        if worker_context.operation != first:
            assert first_locked.wait(timeout=10)
            second_attempting.set()

    def after_execute(connection, cursor, statement, parameters, context, many):
        if statement.strip().upper() == "BEGIN IMMEDIATE" and worker_context.operation == first:
            first_locked.set()
            assert second_attempting.wait(timeout=10)

    def perform(operation):
        worker_context.operation = operation
        method, url, payload = operations[operation]
        with app.test_client() as client:
            response = getattr(client, method)(url, json=payload, headers=auth_headers)
            return response.status_code, response.get_json()

    second = next(name for name in operations if name != first)
    with app.app_context():
        engine = get_engine()
    event.listen(engine, "before_cursor_execute", before_execute)
    event.listen(engine, "after_cursor_execute", after_execute)
    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            first_future = executor.submit(perform, first)
            assert first_locked.wait(timeout=10)
            second_future = executor.submit(perform, second)
            results = {first: first_future.result(timeout=15), second: second_future.result(timeout=15)}
    finally:
        event.remove(engine, "before_cursor_execute", before_execute)
        event.remove(engine, "after_cursor_execute", after_execute)
    assert len(connections) == 2
    return results


@pytest.mark.parametrize("first", ["accepted", "rejected"])
def test_concurrent_opposite_reversed_reviews_save_one_decision(
    app, auth_headers, pair, db_path, first
):
    low, high = pair
    before = database_state(db_path)
    operations = {
        "accepted": ("post", f"/api/requests/{low['id']}/duplicate-reviews", body(low, high, "accepted")),
        "rejected": ("post", f"/api/requests/{high['id']}/duplicate-reviews", body(high, low, "rejected")),
    }
    results = race(app, auth_headers, operations, first)
    second = "accepted" if first == "rejected" else "rejected"
    assert results[first][0] == 201
    assert results[second][0] == 409
    assert results[second][1]["error"]["code"] == "duplicate_review_conflict"
    after = database_state(db_path)
    assert after["support_requests"] == before["support_requests"]
    assert after["bookings"] == before["bookings"]
    assert after["cooling_centres"] == before["cooling_centres"]
    assert after["duplicate_reviews"] == [results[first][1]]
    assert len(after["audit_logs"]) == 1
    event = after["audit_logs"][0]
    assert (event["action"], event["entity_type"], event["entity_id"], event["staff_user_id"]) == (
        "duplicate.reviewed", "duplicate_review", results[first][1]["id"], "test-staff-1"
    )
    assert json.loads(event["after_json"]) == {"request_id_low": low["id"], "request_id_high": high["id"], "decision": first}


@pytest.mark.parametrize("first", ["low", "high"])
def test_concurrent_exact_reversed_retries_return_same_saved_row(
    app, auth_headers, pair, db_path, first
):
    low, high = pair
    operations = {
        "low": ("post", f"/api/requests/{low['id']}/duplicate-reviews", body(low, high)),
        "high": ("post", f"/api/requests/{high['id']}/duplicate-reviews", body(high, low)),
    }
    results = race(app, auth_headers, operations, first)
    assert sorted(value[0] for value in results.values()) == [200, 201]
    assert results["low"][1] == results["high"][1]
    after = database_state(db_path)
    assert after["duplicate_reviews"] == [results[first][1]]
    assert len(after["audit_logs"]) == 1


@pytest.mark.parametrize("first", ["review", "update"])
@pytest.mark.parametrize("decision", ["accepted", "rejected"])
@pytest.mark.parametrize("changed_side", [0, 1])
def test_review_request_update_race_uses_locked_versions(
    app, auth_headers, pair, db_path, first, decision, changed_side
):
    source, candidate = pair
    changed = pair[changed_side]
    before = database_state(db_path)
    operations = {
        "review": ("post", f"/api/requests/{source['id']}/duplicate-reviews", body(source, candidate, decision)),
        "update": ("patch", f"/api/requests/{changed['id']}", {"priority": "urgent"}),
    }
    results = race(app, auth_headers, operations, first)
    assert results["update"][0] == 200
    assert results["update"][1]["updated_at"] != changed["updated_at"]
    after = database_state(db_path)
    assert after["bookings"] == before["bookings"]
    assert after["cooling_centres"] == before["cooling_centres"]
    assert "deleted_at" not in results["update"][1]
    expected_requests = [
        {**results["update"][1], "deleted_at": None} if row["id"] == changed["id"] else row
        for row in before["support_requests"]
    ]
    assert after["support_requests"] == expected_requests
    if first == "update":
        assert results["review"][0] == 409
        assert results["review"][1]["error"]["code"] == "stale_review"
        assert after["duplicate_reviews"] == []
        assert [event["action"] for event in after["audit_logs"]] == ["request.updated"]
    else:
        assert results["review"][0] == 201
        assert after["duplicate_reviews"] == [results["review"][1]]
        assert [event["action"] for event in after["audit_logs"]] == ["duplicate.reviewed", "request.updated"]
        saved = after["duplicate_reviews"][0]
        assert saved["version_low"] == source["updated_at"]
        assert saved["version_high"] == candidate["updated_at"]
    for audit_event in after["audit_logs"]:
        assert audit_event["staff_user_id"] == "test-staff-1"


@pytest.mark.parametrize("kind", ["duplicate-candidates", "duplicate-reviews"])
def test_read_snapshot_does_not_mix_request_and_review_versions(
    app, authorised_client, auth_headers, pair, db_path, kind
):
    source, candidate = pair
    if kind == "duplicate-reviews":
        saved = authorised_client.post(
            f"/api/requests/{source['id']}/duplicate-reviews", json=body(source, candidate)
        ).get_json()
    # WAL lets the writer commit while the reader retains its older snapshot.
    with closing(sqlite3.connect(db_path)) as db:
        assert db.execute("PRAGMA journal_mode = WAL").fetchone()[0] == "wal"
    source_read = Event()
    writer_finished = Event()
    connections = set()
    connection_lock = Lock()
    observed_read_transaction = []

    worker_context = local()

    def after_execute(connection, cursor, statement, parameters, context, many):
        raw_connection = connection.connection.dbapi_connection
        if (getattr(worker_context, "reading", False)
                or statement.strip().upper() == "BEGIN IMMEDIATE"):
            with connection_lock:
                connections.add(id(raw_connection))
        if (getattr(worker_context, "reading", False)
                and "FROM support_requests" in statement and not source_read.is_set()):
            observed_read_transaction.append(raw_connection.in_transaction)
            source_read.set()
            assert writer_finished.wait(timeout=10)

    def read():
        worker_context.reading = True
        with app.test_client() as client:
            return client.get(f"/api/requests/{source['id']}/{kind}", headers=auth_headers)

    with app.app_context():
        engine = get_engine()
    event.listen(engine, "after_cursor_execute", after_execute)
    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            reader = executor.submit(read)
            assert source_read.wait(timeout=10)
            try:
                update = authorised_client.patch(f"/api/requests/{candidate['id']}", json={"priority": "urgent"})
                assert update.status_code == 200
                assert update.get_json()["updated_at"] != candidate["updated_at"]
            finally:
                writer_finished.set()
            response = reader.result(timeout=15)
    finally:
        event.remove(engine, "after_cursor_execute", after_execute)
    assert len(connections) == 2
    assert observed_read_transaction == [True]
    assert response.status_code == 200
    if kind == "duplicate-candidates":
        assert response.get_json() == {
            "request_id": source["id"], "request_updated_at": source["updated_at"],
            "candidates": [{"id": candidate["id"], "updated_at": candidate["updated_at"]}],
        }
    else:
        assert response.get_json()["reviews"] == [{**saved, "is_current": True}]
        fresh = authorised_client.get(f"/api/requests/{source['id']}/duplicate-reviews")
        assert fresh.get_json()["reviews"] == [{**saved, "is_current": False}]
