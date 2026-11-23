# This file checks audit events for authenticated support-request updates.
# It uses real Flask endpoints and temporary SQLite databases.
# It checks privacy, rejected updates, rollback and concurrent edits.

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from threading import Event, Lock

import pytest
from flask import g
from sqlalchemy import event as sqlalchemy_event
from sqlalchemy.exc import IntegrityError

from auth_helpers import staff_headers
from db_helpers import database_state, get_db
from backend.heatshield_api.db import get_engine, get_session
from backend.heatshield_api.seed import seed_cooling_centres


@pytest.fixture
def saved_request(client, auth_headers, valid_payload):
    """Create a fictional request without generating a creation audit."""
    response = client.post("/api/requests", json=valid_payload, headers=auth_headers)
    assert response.status_code == 201
    return response.get_json()


def event_states(events):
    """Decode the stored before and after values for exact comparisons."""
    return [
        (
            event["action"],
            json.loads(event["before_json"]) if event["before_json"] else None,
            json.loads(event["after_json"]),
        )
        for event in events
    ]


@pytest.mark.parametrize(
    "changes, expected",
    [
        (
            {"status": "in_progress"},
            [("request.status_changed", {"status": "open"}, {"status": "in_progress"})],
        ),
        (
            {"category": "welfare_visit"},
            [("request.updated", {"category": "cooling_space"}, {"category": "welfare_visit"})],
        ),
        (
            {"priority": "urgent", "status": "open", "area": "Town Centre"},
            [("request.updated", {"priority": "medium"}, {"priority": "urgent"})],
        ),
        (
            {"category": "practical_assistance", "priority": "high"},
            [("request.updated", {"category": "cooling_space", "priority": "medium"},
              {"category": "practical_assistance", "priority": "high"})],
        ),
        (
            {"resident_name": "Other Fictional Resident", "phone_number": "07700 900456",
             "town_city": "Fictional Town", "area": "Fictional District"},
            [("request.updated", None,
              {"changed_fields": ["area", "phone_number", "resident_name", "town_city"]})],
        ),
        (
            {"priority": "urgent", "area": "Fictional District"},
            [("request.updated", {"priority": "medium"},
              {"priority": "urgent", "changed_fields": ["area"]})],
        ),
        (
            {"status": "resolved", "area": "Fictional District"},
            [("request.status_changed", {"status": "open"}, {"status": "resolved"}),
             ("request.updated", None, {"changed_fields": ["area"]})],
        ),
        (
            {"status": "in_progress", "category": "welfare_visit", "priority": "urgent",
             "resident_name": "Other Fictional Resident", "area": "Fictional District"},
            [("request.status_changed", {"status": "open"}, {"status": "in_progress"}),
             ("request.updated", {"category": "cooling_space", "priority": "medium"},
              {"category": "welfare_visit", "priority": "urgent",
               "changed_fields": ["area", "resident_name"]})],
        ),
    ],
)
def test_request_update_records_only_actual_approved_changes(
    app, client, saved_request, valid_payload, db_path, changes, expected
):
    """Record the verified actor and exact safe changes, never private values."""
    assert database_state(db_path)["audit_logs"] == []
    headers = staff_headers(app, "request-editor-42", ["requests:write"])
    response = client.patch(
        f"/api/requests/{saved_request['id']}", json=changes, headers=headers
    )

    assert response.status_code == 200
    saved = database_state(db_path)
    assert "deleted_at" not in response.get_json()
    assert saved["support_requests"] == [{**response.get_json(), "deleted_at": None}]
    assert response.get_json()["updated_at"] > saved_request["updated_at"]
    assert response.get_json()["created_at"] == saved_request["created_at"]
    assert event_states(saved["audit_logs"]) == expected
    for event in saved["audit_logs"]:
        assert event["entity_type"] == "support_request"
        assert event["entity_id"] == saved_request["id"]
        assert event["staff_user_id"] == "request-editor-42"
        assert event["created_at"].endswith("Z")
        assert datetime.fromisoformat(event["created_at"]).tzinfo == timezone.utc
    serialized = json.dumps(saved["audit_logs"])
    for field in ("resident_name", "phone_number", "town_city", "area"):
        assert valid_payload[field] not in serialized
        if field in changes:
            assert changes[field] not in serialized
    assert headers["Authorization"].removeprefix("Bearer ") not in serialized
    assert "updated_at" not in serialized

    # A retry must preserve the whole database, including the first events.
    repeated = client.patch(
        f"/api/requests/{saved_request['id']}", json=changes, headers=headers
    )
    assert repeated.status_code == 200
    assert repeated.get_json() == response.get_json()
    assert database_state(db_path) == saved


def test_unchanged_request_has_no_audit_or_timestamp_change(
    client, auth_headers, saved_request, valid_payload, db_path
):
    """Ignore unchanged fields after normal input trimming."""
    before = database_state(db_path)
    response = client.patch(
        f"/api/requests/{saved_request['id']}",
        json={**valid_payload, "area": " Town Centre ", "status": "open", "priority": "medium"},
        headers=auth_headers,
    )
    assert response.status_code == 200
    assert response.get_json() == saved_request
    assert database_state(db_path) == before
    assert before["audit_logs"] == []


@pytest.mark.parametrize(
    "case, status, code",
    [
        ("missing-token", 401, "unauthenticated"),
        ("invalid-token", 401, "unauthenticated"),
        ("request-viewer", 403, "forbidden"),
        ("booking-editor", 403, "forbidden"),
        ("malformed-json", 400, "invalid_request"),
        ("empty-update", 400, "invalid_request"),
        ("invalid-value", 400, "invalid_request"),
        ("client-actor", 400, "invalid_request"),
        ("missing-request", 404, "request_not_found"),
    ],
)
def test_rejected_request_updates_preserve_audit_and_business_state(
    app, client, auth_headers, saved_request, db_path, case, status, code
):
    """Keep failed authentication, permissions and validation out of success history."""
    before = database_state(db_path)
    headers = auth_headers
    request_id = saved_request["id"]
    body = {"json": {"status": "in_progress"}}
    if case == "missing-token":
        headers = {}
    elif case == "invalid-token":
        headers = {"Authorization": "Bearer not-a-valid-token"}
    elif case == "request-viewer":
        headers = staff_headers(app, "viewer", ["requests:read"])
    elif case == "booking-editor":
        headers = staff_headers(app, "booker", ["bookings:read", "bookings:write"])
    elif case == "malformed-json":
        body = {"data": "{", "content_type": "application/json"}
    elif case == "empty-update":
        body = {"json": {}}
    elif case == "invalid-value":
        body = {"json": {"status": "in_progress", "category": "not-a-category"}}
    elif case == "client-actor":
        body = {"json": {"status": "in_progress", "staff_user_id": "spoofed-actor"}}
    elif case == "missing-request":
        request_id += 1000

    response = client.patch(f"/api/requests/{request_id}", headers=headers, **body)

    assert response.status_code == status
    assert response.get_json()["error"]["code"] == code
    assert database_state(db_path) == before


@pytest.mark.parametrize("changes", [{"status": "resolved"}, {"status": "cancelled"},
                                      {"category": "welfare_visit", "priority": "urgent"}])
def test_active_booking_conflict_creates_no_request_audit(
    app, client, auth_headers, saved_request, db_path, changes
):
    """Reject the entire conflicting update without adding any success events."""
    with app.app_context():
        db = get_db()
        seed_cooling_centres(get_session())
        centre_id = db.execute("SELECT id FROM cooling_centres WHERE is_open = 1 ORDER BY id").fetchone()[0]
    created = client.post(
        "/api/bookings", json={"request_id": saved_request["id"], "centre_id": centre_id},
        headers=auth_headers,
    )
    assert created.status_code == 201
    before = database_state(db_path)

    response = client.patch(
        f"/api/requests/{saved_request['id']}", json=changes, headers=auth_headers
    )

    assert response.status_code == 409
    assert response.get_json()["error"]["code"] == "active_booking_conflict"
    assert database_state(db_path) == before


@pytest.mark.parametrize("failure", ["first-event", "second-event"])
def test_sqlite_audit_failure_rolls_back_request_and_all_events(
    client, auth_headers, saved_request, db_path, failure
):
    """A real SQLite insert error must undo changes and any earlier audit event."""
    # The second trigger only fails after the first event is visible in this transaction.
    condition = "1" if failure == "first-event" else (
        "NEW.action = 'request.updated' AND EXISTS "
        "(SELECT 1 FROM audit_logs WHERE action = 'request.status_changed')"
    )
    with closing(sqlite3.connect(db_path)) as db:
        db.executescript(
            "CREATE TRIGGER fail_request_audit BEFORE INSERT ON audit_logs "
            f"WHEN {condition} BEGIN "
            "SELECT RAISE(ABORT, 'simulated request audit failure'); END;"
        )
    before = database_state(db_path)

    with pytest.raises(IntegrityError, match="simulated request audit failure"):
        client.patch(
            f"/api/requests/{saved_request['id']}",
            json={"status": "in_progress", "priority": "urgent", "area": "Fictional District"},
            headers=auth_headers,
        )

    assert database_state(db_path) == before


def test_concurrent_request_audits_use_locked_current_values(
    app, saved_request, db_path
):
    """Audit each serialised change from the row reread after acquiring its lock."""
    first_locked = Event()
    second_attempting = Event()
    connection_ids = set()
    connection_lock = Lock()
    def before_execute(connection, cursor, statement, parameters, context, many):
        """Coordinate real SQLite transactions without replacing their writes."""
        if statement.strip().upper() != "BEGIN IMMEDIATE":
            return
        with connection_lock:
            connection_ids.add(id(connection.connection.dbapi_connection))
        if g.staff_user_id != "first-editor":
            assert first_locked.wait(timeout=10)
            second_attempting.set()

    def after_execute(connection, cursor, statement, parameters, context, many):
        if statement.strip().upper() == "BEGIN IMMEDIATE" and g.staff_user_id == "first-editor":
            first_locked.set()
            assert second_attempting.wait(timeout=10)

    def update(subject, changes):
        with app.test_client() as worker:
            response = worker.patch(
                f"/api/requests/{saved_request['id']}", json=changes,
                headers=staff_headers(app, subject, ["requests:write"]),
            )
            return response.status_code, response.get_json()

    with app.app_context():
        engine = get_engine()
    sqlalchemy_event.listen(engine, "before_cursor_execute", before_execute)
    sqlalchemy_event.listen(engine, "after_cursor_execute", after_execute)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(update, "first-editor", {"status": "in_progress", "priority": "high"})
            assert first_locked.wait(timeout=10)
            second = pool.submit(update, "second-editor", {"status": "resolved", "priority": "urgent"})
            first_status, first_request = first.result(timeout=15)
            second_status, second_request = second.result(timeout=15)
    finally:
        sqlalchemy_event.remove(engine, "before_cursor_execute", before_execute)
        sqlalchemy_event.remove(engine, "after_cursor_execute", after_execute)

    assert (first_status, second_status) == (200, 200)
    assert len(connection_ids) == 2
    state = database_state(db_path)
    assert "deleted_at" not in second_request
    assert state["support_requests"] == [{**second_request, "deleted_at": None}]
    assert second_request["updated_at"] > first_request["updated_at"] > saved_request["updated_at"]
    assert event_states(state["audit_logs"]) == [
        ("request.status_changed", {"status": "open"}, {"status": "in_progress"}),
        ("request.updated", {"priority": "medium"}, {"priority": "high"}),
        ("request.status_changed", {"status": "in_progress"}, {"status": "resolved"}),
        ("request.updated", {"priority": "high"}, {"priority": "urgent"}),
    ]
    assert [event["staff_user_id"] for event in state["audit_logs"]] == [
        "first-editor", "first-editor", "second-editor", "second-editor"
    ]
