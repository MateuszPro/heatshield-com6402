# This file tests staff centre closure and manual booking reassignment.
# It exercises real API routes and keeps all records in temporary databases.
# Failed operations must preserve records, timestamps, capacity and audit history.

import json
from datetime import datetime

import jwt
import pytest
from sqlalchemy.exc import IntegrityError

from db_helpers import get_db
from backend.heatshield_api.db import get_session
from backend.heatshield_api.seed import seed_cooling_centres


MAX_ID = 9223372036854775807


@pytest.fixture
def operation_data(app, authorised_client, valid_payload):
    """Create fictional centres and expose an API booking factory."""
    with app.app_context():
        seed_cooling_centres(get_session())

    def book(centre_id=1):
        response = authorised_client.post("/api/requests", json=valid_payload)
        assert response.status_code == 201
        response = authorised_client.post(
            "/api/bookings",
            json={"request_id": response.get_json()["id"], "centre_id": centre_id},
        )
        assert response.status_code == 201
        return response.get_json()

    return {"book": book, "booking": book()}


def state(app, client):
    """Read complete persisted records and the public availability response."""
    with app.app_context():
        db = get_db()
        result = {
            table: [dict(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY id")]
            for table in ("support_requests", "cooling_centres", "bookings", "audit_logs")
        }
    response = client.get("/api/centres")
    assert response.status_code == 200
    result["availability"] = response.get_json()
    return result


def execute(app, statement, parameters=()):
    """Prepare a specific historical state without replacing API behaviour."""
    with app.app_context():
        db = get_db()
        db.execute(statement, parameters)
        db.commit()


def mark_for_reassignment(app, booking):
    """Prepare an active booking whose source requires a manual move."""
    execute(app, "UPDATE bookings SET needs_reassignment = 1 WHERE id = ?", (booking["id"],))


def audit_payload(event, field):
    """Decode one stored audit state."""
    return json.loads(event[field]) if event[field] is not None else None


def test_closure_flags_only_newly_affected_active_bookings(
    app, authorised_client, operation_data
):
    """Close one centre atomically while preserving cancelled and unrelated history."""
    first = operation_data["booking"]
    second = operation_data["book"]()
    cancelled = operation_data["book"]()
    assert authorised_client.patch(
        f"/api/bookings/{cancelled['id']}", json={"status": "cancelled"}
    ).status_code == 200
    already_flagged = operation_data["book"]()
    mark_for_reassignment(app, already_flagged)
    unrelated = operation_data["book"](2)
    execute(app, "UPDATE bookings SET updated_at = ? WHERE id = ?",
            ("2099-01-01T00:00:00.999Z", first["id"]))
    before = state(app, authorised_client)

    response = authorised_client.post("/api/centres/1/close", json={})

    assert response.status_code == 200
    assert response.get_json() == {
        "id": 1, "name": "Cooling Centre A", "capacity": 10,
        "is_open": False, "available_places": 0,
        "area": "Bolton", "opening_hours": "09:00-18:00", "is_archived": False,
        "address": None,
        "postcode": None,
        "latitude": None,
        "longitude": None,
        "location_source": None,
    }
    after = state(app, authorised_client)
    assert after["support_requests"] == before["support_requests"]
    before_bookings = {booking["id"]: booking for booking in before["bookings"]}
    after_bookings = {booking["id"]: booking for booking in after["bookings"]}
    for booking in (first, second):
        previous = before_bookings[booking["id"]]
        current = after_bookings[booking["id"]]
        assert current == {**previous, "needs_reassignment": 1, "updated_at": current["updated_at"]}
        assert datetime.fromisoformat(current["updated_at"]) > datetime.fromisoformat(previous["updated_at"])
    for booking in (cancelled, already_flagged, unrelated):
        assert after_bookings[booking["id"]] == before_bookings[booking["id"]]
    events = after["audit_logs"][len(before["audit_logs"]):]
    assert [event["action"] for event in events] == [
        "centre.closed", "booking.reassignment_required", "booking.reassignment_required",
    ]
    assert all(event["staff_user_id"] == "test-staff-1" for event in events)
    assert events[0]["entity_type"] == "cooling_centre"
    assert events[0]["entity_id"] == 1
    assert audit_payload(events[0], "before_json") == {"is_open": True}
    assert audit_payload(events[0], "after_json") == {"is_open": False}
    for event, booking in zip(events[1:], (first, second)):
        assert event["entity_type"] == "booking"
        assert event["entity_id"] == booking["id"]
        assert audit_payload(event, "before_json") == {"centre_id": 1, "needs_reassignment": False}
        assert audit_payload(event, "after_json") == {"centre_id": 1, "needs_reassignment": True}
    assert after["availability"][0] == response.get_json()

    # The second closure must preserve every timestamp and event.
    repeated = authorised_client.post("/api/centres/1/close")
    assert repeated.status_code == 200
    assert repeated.get_json() == response.get_json()
    assert state(app, authorised_client) == after


def test_already_closed_empty_centre_is_an_unchanged_success(app, authorised_client, operation_data):
    """Closing a centre already closed at setup creates no success event."""
    before = state(app, authorised_client)
    response = authorised_client.post("/api/centres/3/close")
    assert response.status_code == 200
    assert response.get_json() == before["availability"][2]
    assert state(app, authorised_client) == before


@pytest.mark.parametrize("body, content_type", [
    (b"{", "application/json"), (b"null", "application/json"),
    (b"[]", "application/json"), (b"1", "application/json"),
    (b"true", "application/json"), (b'"text"', "application/json"),
    (b'{"is_open": false}', "application/json"),
    (b'{"staff_user_id": "other"}', "application/json"),
    (b" ", "application/json"), (b"{}", "text/plain"),
])
def test_closure_rejects_supplied_invalid_body(app, authorised_client, operation_data, body, content_type):
    """Only an absent body or empty JSON object may request a closure."""
    before = state(app, authorised_client)
    response = authorised_client.post("/api/centres/1/close", data=body, content_type=content_type)
    assert response.status_code == 400
    assert response.get_json()["error"]["code"] == "invalid_request"
    assert state(app, authorised_client) == before


@pytest.mark.parametrize("operation", ["close", "reassign"])
@pytest.mark.parametrize("identifier", [0, MAX_ID + 1])
def test_operation_path_ids_must_fit_sqlite(app, authorised_client, operation_data, operation, identifier):
    """Reject out-of-range path IDs before accessing SQLite."""
    before = state(app, authorised_client)
    path = f"/api/centres/{identifier}/close" if operation == "close" else f"/api/bookings/{identifier}/reassign"
    response = authorised_client.post(path, json={} if operation == "close" else {"new_centre_id": 2})
    assert response.status_code == 400
    assert response.get_json()["error"]["code"] == "invalid_request"
    assert state(app, authorised_client) == before


@pytest.mark.parametrize("operation, code", [("close", "centre_not_found"), ("reassign", "booking_not_found")])
def test_missing_operation_record_returns_existing_error(app, authorised_client, operation_data, operation, code):
    """Accept the largest supported ID and return the appropriate missing record."""
    before = state(app, authorised_client)
    path = f"/api/centres/{MAX_ID}/close" if operation == "close" else f"/api/bookings/{MAX_ID}/reassign"
    response = authorised_client.post(path, json={} if operation == "close" else {"new_centre_id": 2})
    assert response.status_code == 404
    assert response.get_json()["error"]["code"] == code
    assert state(app, authorised_client) == before


@pytest.mark.parametrize("operation", ["close", "reassign"])
@pytest.mark.parametrize("permissions, expected", [(None, 401), (["bookings:read"], 403), (["requests:write"], 403)])
def test_operations_require_booking_write(app, authorised_client, auth_headers, operation_data, operation, permissions, expected):
    """Neither anonymous, booking-viewer nor request-editor access grants these writes."""
    before = state(app, authorised_client)
    headers = {}
    if permissions is not None:
        claims = jwt.decode(auth_headers["Authorization"].removeprefix("Bearer "), options={"verify_signature": False})
        claims["permissions"] = permissions
        token = jwt.encode(claims, app.config["API_JWT_SECRET"], algorithm="HS256")
        headers["Authorization"] = f"Bearer {token}"
    path = "/api/centres/1/close" if operation == "close" else "/api/bookings/1/reassign"
    response = app.test_client().post(path, json={} if operation == "close" else {"new_centre_id": 2}, headers=headers)
    assert response.status_code == expected
    assert response.get_json()["error"]["code"] == ("unauthenticated" if expected == 401 else "forbidden")
    assert state(app, authorised_client) == before


@pytest.mark.parametrize("payload", [
    {}, {"new_centre_id": 0}, {"new_centre_id": -1}, {"new_centre_id": MAX_ID + 1},
    {"new_centre_id": True}, {"new_centre_id": 2.0}, {"new_centre_id": "2"},
    {"new_centre_id": None}, {"new_centre_id": []}, {"new_centre_id": {}},
    {"new_centre_id": 2, "staff_user_id": "other"}, {"new_centre_id": 2, "status": "active"},
    [], "text", True,
])
def test_reassignment_rejects_invalid_json_values(app, authorised_client, operation_data, payload):
    """Require exactly one positive integer destination and reject identity input."""
    before = state(app, authorised_client)
    response = authorised_client.post("/api/bookings/1/reassign", json=payload)
    assert response.status_code == 400
    assert response.get_json()["error"]["code"] == "invalid_request"
    assert state(app, authorised_client) == before


@pytest.mark.parametrize("body", [None, b"{", b"null"])
def test_reassignment_requires_valid_json_body(app, authorised_client, operation_data, body):
    """Missing or malformed reassignment bodies never change saved records."""
    before = state(app, authorised_client)
    response = authorised_client.post("/api/bookings/1/reassign", data=body, content_type="application/json")
    assert response.status_code == 400
    assert response.get_json()["error"]["code"] == "invalid_request"
    assert state(app, authorised_client) == before


@pytest.mark.parametrize("condition, destination, status, code", [
    ("unflagged", 2, 409, "invalid_reassignment"),
    ("cancelled", 2, 409, "invalid_reassignment"),
    ("same", 1, 409, "invalid_reassignment"),
    ("missing_destination", MAX_ID, 404, "centre_not_found"),
    ("closed_destination", 3, 409, "centre_closed"),
    ("full_destination", 2, 409, "centre_full"),
    ("welfare_visit", 2, 409, "request_not_cooling_space"),
    ("practical_assistance", 2, 409, "request_not_cooling_space"),
    ("resolved", 2, 409, "request_not_bookable"),
    ("cancelled_request", 2, 409, "request_not_bookable"),
])
def test_failed_reassignment_preserves_all_state(app, authorised_client, operation_data, condition, destination, status, code):
    """Business rejections and repeated attempts preserve records, timestamps and history."""
    booking = operation_data["booking"]
    if condition != "unflagged":
        mark_for_reassignment(app, booking)
    if condition == "cancelled":
        assert authorised_client.patch("/api/bookings/1", json={"status": "cancelled"}).status_code == 200
    elif condition == "full_destination":
        operation_data["book"](2)
        execute(app, "UPDATE cooling_centres SET capacity = 1 WHERE id = 2")
    elif condition in ("welfare_visit", "practical_assistance"):
        execute(app, "UPDATE support_requests SET category = ? WHERE id = ?", (condition, booking["request_id"]))
    elif condition in ("resolved", "cancelled_request"):
        execute(app, "UPDATE support_requests SET status = ? WHERE id = ?",
                ("cancelled" if condition == "cancelled_request" else condition, booking["request_id"]))
    before = state(app, authorised_client)
    for _ in range(2):
        response = authorised_client.post("/api/bookings/1/reassign", json={"new_centre_id": destination})
        assert response.status_code == status
        assert response.get_json()["error"]["code"] == code
        assert state(app, authorised_client) == before


@pytest.mark.parametrize("request_status", ["open", "in_progress"])
def test_reassignment_preserves_booking_identity_and_audits_move(app, authorised_client, operation_data, request_status):
    """Move the existing booking, clear its flag and release the original place."""
    booking = operation_data["booking"]
    mark_for_reassignment(app, booking)
    execute(app, "UPDATE support_requests SET status = ? WHERE id = ?", (request_status, booking["request_id"]))
    execute(app, "UPDATE bookings SET updated_at = ? WHERE id = ?", ("2099-01-01T00:00:00.999Z", booking["id"]))
    before = state(app, authorised_client)

    response = authorised_client.post("/api/bookings/1/reassign", json={"new_centre_id": 2})

    assert response.status_code == 200
    moved = response.get_json()
    assert moved == {**booking, "centre_id": 2, "needs_reassignment": False, "updated_at": moved["updated_at"]}
    assert datetime.fromisoformat(moved["updated_at"]) > datetime.fromisoformat(before["bookings"][0]["updated_at"])
    after = state(app, authorised_client)
    assert after["support_requests"] == before["support_requests"]
    assert after["cooling_centres"] == before["cooling_centres"]
    assert after["availability"][0]["available_places"] == before["availability"][0]["available_places"] + 1
    assert after["availability"][1]["available_places"] == before["availability"][1]["available_places"] - 1
    events = after["audit_logs"][len(before["audit_logs"]):]
    assert len(events) == 1
    event = events[0]
    assert (event["action"], event["entity_type"], event["entity_id"], event["staff_user_id"]) == ("booking.reassigned", "booking", booking["id"], "test-staff-1")
    assert audit_payload(event, "before_json") == {"centre_id": 1, "needs_reassignment": True}
    assert audit_payload(event, "after_json") == {"centre_id": 2, "needs_reassignment": False}
    repeated = authorised_client.post("/api/bookings/1/reassign", json={"new_centre_id": 2})
    assert repeated.status_code == 409
    assert repeated.get_json()["error"]["code"] == "invalid_reassignment"
    assert state(app, authorised_client) == after


@pytest.mark.parametrize("failure_action", ["centre.closed", "booking.reassignment_required"])
def test_audit_insert_failure_rolls_back_entire_closure(app, authorised_client, operation_data, failure_action):
    """A late SQLite failure also rolls back earlier booking flags and audit inserts."""
    second = operation_data["book"]()
    with app.app_context():
        db = get_db()
        db.executescript(f"""
            CREATE TRIGGER reject_closure_event BEFORE INSERT ON audit_logs
            WHEN NEW.action = '{failure_action}' AND
                (NEW.action = 'centre.closed' OR NEW.entity_id = {second['id']})
            BEGIN SELECT RAISE(ABORT, 'closure audit failure'); END;
        """)
    before = state(app, authorised_client)
    with pytest.raises(IntegrityError, match="closure audit failure"):
        authorised_client.post("/api/centres/1/close")
    assert state(app, authorised_client) == before


def test_audit_insert_failure_rolls_back_reassignment(app, authorised_client, operation_data):
    """The original booking and audit history survive a failed move audit."""
    mark_for_reassignment(app, operation_data["booking"])
    with app.app_context():
        get_db().executescript("""
            CREATE TRIGGER reject_move_event BEFORE INSERT ON audit_logs
            WHEN NEW.action = 'booking.reassigned'
            BEGIN SELECT RAISE(ABORT, 'move audit failure'); END;
        """)
    before = state(app, authorised_client)
    with pytest.raises(IntegrityError, match="move audit failure"):
        authorised_client.post("/api/bookings/1/reassign", json={"new_centre_id": 2})
    assert state(app, authorised_client) == before


def test_complete_closure_and_reassignment_api_journey(app, authorised_client, operation_data, valid_payload):
    """Create, close, find and move a booking through the authenticated API."""
    original = operation_data["booking"]
    assert authorised_client.post("/api/centres/1/close").status_code == 200
    flagged_response = authorised_client.get("/api/bookings?centre_id=1&needs_reassignment=true")
    assert flagged_response.status_code == 200
    flagged = flagged_response.get_json()
    assert len(flagged) == 1
    assert flagged[0]["id"] == original["id"]
    assert flagged[0]["needs_reassignment"] is True

    # Closure keeps old bookings but refuses every new arrival.
    new_request = authorised_client.post("/api/requests", json=valid_payload)
    assert new_request.status_code == 201
    before_rejected = state(app, authorised_client)
    rejected = authorised_client.post("/api/bookings", json={"request_id": new_request.get_json()["id"], "centre_id": 1})
    assert rejected.status_code == 409
    assert rejected.get_json()["error"]["code"] == "centre_closed"
    assert state(app, authorised_client) == before_rejected

    response = authorised_client.post(f"/api/bookings/{original['id']}/reassign", json={"new_centre_id": 2})
    assert response.status_code == 200
    moved = response.get_json()
    assert moved == {**original, "centre_id": 2, "updated_at": moved["updated_at"]}
    assert authorised_client.get("/api/bookings?centre_id=1&needs_reassignment=true").get_json() == []
    after = state(app, authorised_client)
    assert len(after["bookings"]) == 1
    assert after["availability"][0]["available_places"] == 0
    assert after["availability"][1]["available_places"] == 14
    assert [event["action"] for event in after["audit_logs"]] == [
        "booking.created", "centre.closed", "booking.reassignment_required", "booking.reassigned",
    ]
