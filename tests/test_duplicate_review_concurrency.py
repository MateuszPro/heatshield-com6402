# This file checks concurrent duplicate reviews and request edits.
# Real Flask endpoints use separate SQLite connections with deterministic ordering.
# Candidate and history reads must retain one consistent database snapshot.

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Event, Lock, local

import pytest

from backend.heatshield_api.db import get_db
from backend.heatshield_api.routes import requests as request_routes
from backend.heatshield_api.services import duplicate_service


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


def state(db_path):
    with closing(sqlite3.connect(db_path)) as db:
        db.row_factory = sqlite3.Row
        return {
            table: [dict(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY id")]
            for table in ("support_requests", "bookings", "cooling_centres", "duplicate_reviews", "audit_logs")
        }


def race(app, auth_headers, monkeypatch, operations, first):
    """Hold the first real write lock until the competing endpoint reaches BEGIN."""
    first_locked = Event()
    second_attempting = Event()
    worker_context = local()
    connections = set()
    connection_lock = Lock()

    class CoordinatedConnection:
        def __init__(self, connection, operation):
            self.connection = connection
            self.operation = operation

        def __getattr__(self, name):
            return getattr(self.connection, name)

        def __enter__(self):
            self.connection.__enter__()
            return self

        def __exit__(self, *args):
            return self.connection.__exit__(*args)

        def execute(self, sql, parameters=()):
            if sql.strip().upper() == "BEGIN IMMEDIATE":
                if self.operation == first:
                    cursor = self.connection.execute(sql, parameters)
                    first_locked.set()
                    assert second_attempting.wait(timeout=10)
                    return cursor
                assert first_locked.wait(timeout=10)
                second_attempting.set()
            return self.connection.execute(sql, parameters)

    def connection():
        db = get_db()
        with connection_lock:
            connections.add(id(db))
        return CoordinatedConnection(db, worker_context.operation)

    monkeypatch.setattr(duplicate_service, "get_db", connection)
    monkeypatch.setattr(request_routes, "get_db", connection)

    def perform(operation):
        worker_context.operation = operation
        method, url, payload = operations[operation]
        with app.test_client() as client:
            response = getattr(client, method)(url, json=payload, headers=auth_headers)
            return response.status_code, response.get_json()

    second = next(name for name in operations if name != first)
    with ThreadPoolExecutor(max_workers=2) as executor:
        first_future = executor.submit(perform, first)
        assert first_locked.wait(timeout=10)
        second_future = executor.submit(perform, second)
        results = {first: first_future.result(timeout=15), second: second_future.result(timeout=15)}
    assert len(connections) == 2
    return results


@pytest.mark.parametrize("first", ["accepted", "rejected"])
def test_concurrent_opposite_reversed_reviews_save_one_decision(
    app, auth_headers, pair, db_path, monkeypatch, first
):
    low, high = pair
    before = state(db_path)
    operations = {
        "accepted": ("post", f"/api/requests/{low['id']}/duplicate-reviews", body(low, high, "accepted")),
        "rejected": ("post", f"/api/requests/{high['id']}/duplicate-reviews", body(high, low, "rejected")),
    }
    results = race(app, auth_headers, monkeypatch, operations, first)
    second = "accepted" if first == "rejected" else "rejected"
    assert results[first][0] == 201
    assert results[second][0] == 409
    assert results[second][1]["error"]["code"] == "duplicate_review_conflict"
    after = state(db_path)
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
    app, auth_headers, pair, db_path, monkeypatch, first
):
    low, high = pair
    operations = {
        "low": ("post", f"/api/requests/{low['id']}/duplicate-reviews", body(low, high)),
        "high": ("post", f"/api/requests/{high['id']}/duplicate-reviews", body(high, low)),
    }
    results = race(app, auth_headers, monkeypatch, operations, first)
    assert sorted(value[0] for value in results.values()) == [200, 201]
    assert results["low"][1] == results["high"][1]
    after = state(db_path)
    assert after["duplicate_reviews"] == [results[first][1]]
    assert len(after["audit_logs"]) == 1


@pytest.mark.parametrize("first", ["review", "update"])
@pytest.mark.parametrize("decision", ["accepted", "rejected"])
@pytest.mark.parametrize("changed_side", [0, 1])
def test_review_request_update_race_uses_locked_versions(
    app, auth_headers, pair, db_path, monkeypatch, first, decision, changed_side
):
    source, candidate = pair
    changed = pair[changed_side]
    before = state(db_path)
    operations = {
        "review": ("post", f"/api/requests/{source['id']}/duplicate-reviews", body(source, candidate, decision)),
        "update": ("patch", f"/api/requests/{changed['id']}", {"priority": "urgent"}),
    }
    results = race(app, auth_headers, monkeypatch, operations, first)
    assert results["update"][0] == 200
    assert results["update"][1]["updated_at"] != changed["updated_at"]
    after = state(db_path)
    assert after["bookings"] == before["bookings"]
    assert after["cooling_centres"] == before["cooling_centres"]
    expected_requests = [results["update"][1] if row["id"] == changed["id"] else row for row in before["support_requests"]]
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
    for event in after["audit_logs"]:
        assert event["staff_user_id"] == "test-staff-1"


@pytest.mark.parametrize("kind", ["duplicate-candidates", "duplicate-reviews"])
def test_read_snapshot_does_not_mix_request_and_review_versions(
    app, authorised_client, auth_headers, pair, db_path, monkeypatch, kind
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

    class SnapshotConnection:
        def __init__(self, connection):
            self.connection = connection

        def __getattr__(self, name):
            return getattr(self.connection, name)

        def execute(self, sql, parameters=()):
            cursor = self.connection.execute(sql, parameters)
            if sql == "SELECT * FROM support_requests WHERE id = ?" and not source_read.is_set():
                observed_read_transaction.append(self.connection.in_transaction)
                source_read.set()
                assert writer_finished.wait(timeout=10)
            return cursor

    def reader_connection():
        db = get_db()
        with connection_lock:
            connections.add(id(db))
        return SnapshotConnection(db)

    original_writer_db = request_routes.get_db

    def writer_connection():
        db = original_writer_db()
        with connection_lock:
            connections.add(id(db))
        return db

    monkeypatch.setattr(duplicate_service, "get_db", reader_connection)
    monkeypatch.setattr(request_routes, "get_db", writer_connection)

    def read():
        with app.test_client() as client:
            return client.get(f"/api/requests/{source['id']}/{kind}", headers=auth_headers)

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
