# Check request and booking rules using real endpoints and temporary databases.

from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock, local

import pytest
from sqlalchemy import event

from db_helpers import get_db
from backend.heatshield_api.db import get_engine, get_session
from backend.heatshield_api.seed import seed_cooling_centres


INCOMPATIBLE_UPDATES = [
    pytest.param({"category": "welfare_visit"}, id="welfare-category"),
    pytest.param({"category": "practical_assistance"}, id="practical-category"),
    pytest.param({"status": "resolved"}, id="resolved-status"),
    pytest.param({"status": "cancelled"}, id="cancelled-status"),
    pytest.param(
        {"category": "welfare_visit", "status": "resolved", "priority": "urgent"},
        id="mixed-update",
    ),
]


@pytest.fixture
def request_and_centre(app, authorised_client, valid_payload):
    """Create an eligible fictional request and an open cooling centre."""
    with app.app_context():
        db = get_db()
        seed_cooling_centres(get_session())
        centre_id = db.execute(
            "SELECT id FROM cooling_centres WHERE name = ?",
            ("Cooling Centre A",),
        ).fetchone()["id"]

    response = authorised_client.post("/api/requests", json=valid_payload)
    assert response.status_code == 201
    return response.get_json(), centre_id


def create_booking(client, support_request, centre_id):
    """Create a booking through the authenticated API."""
    return client.post(
        "/api/bookings",
        json={"request_id": support_request["id"], "centre_id": centre_id},
    )


def persisted_state(app, client):
    """Read complete database records and the advertised availability."""
    with app.app_context():
        db = get_db()
        requests = [dict(row) for row in db.execute(
            "SELECT * FROM support_requests ORDER BY id"
        )]
        bookings = [dict(row) for row in db.execute(
            "SELECT * FROM bookings ORDER BY id"
        )]
    response = client.get("/api/centres")
    assert response.status_code == 200
    return requests, bookings, response.get_json()


def available_places(state, centre_id):
    """Read one centre's available places from a state snapshot."""
    return next(
        centre["available_places"] for centre in state[2]
        if centre["id"] == centre_id
    )


@pytest.mark.parametrize("status", ["open", "in_progress"])
def test_eligible_request_status_can_be_booked(
    app, authorised_client, request_and_centre, status
):
    """Book an open or in-progress request without changing the request."""
    support_request, centre_id = request_and_centre
    update = authorised_client.patch(
        f"/api/requests/{support_request['id']}", json={"status": status}
    )
    assert update.status_code == 200
    before = persisted_state(app, authorised_client)

    response = create_booking(authorised_client, support_request, centre_id)

    assert response.status_code == 201
    after = persisted_state(app, authorised_client)
    assert after[0] == before[0]
    assert after[1] == [response.get_json()]
    assert response.get_json()["status"] == "active"
    assert available_places(after, centre_id) == available_places(before, centre_id) - 1


@pytest.mark.parametrize("status", ["resolved", "cancelled"])
def test_ineligible_request_status_rejects_booking_without_changes(
    app, authorised_client, request_and_centre, status
):
    """Reject booking a closed request, including repeated attempts."""
    support_request, centre_id = request_and_centre
    response = authorised_client.patch(
        f"/api/requests/{support_request['id']}", json={"status": status}
    )
    assert response.status_code == 200
    before = persisted_state(app, authorised_client)

    for _ in range(2):
        response = create_booking(authorised_client, support_request, centre_id)
        assert response.status_code == 409
        assert response.get_json()["error"]["code"] == "request_not_bookable"
        assert persisted_state(app, authorised_client) == before


@pytest.mark.parametrize("payload", INCOMPATIBLE_UPDATES)
def test_active_booking_blocks_incompatible_request_update(
    app, authorised_client, request_and_centre, payload
):
    """Keep all fields, timestamps and availability when an update conflicts."""
    support_request, centre_id = request_and_centre
    assert create_booking(authorised_client, support_request, centre_id).status_code == 201
    before = persisted_state(app, authorised_client)

    for _ in range(2):
        response = authorised_client.patch(
            f"/api/requests/{support_request['id']}", json=payload
        )
        assert response.status_code == 409
        error = response.get_json()["error"]
        assert error["code"] == "active_booking_conflict"
        assert "cancel" in error["message"].lower()
        assert persisted_state(app, authorised_client) == before


def test_historical_zero_booking_id_still_blocks_incompatible_update(
    app, authorised_client, request_and_centre,
):
    """SQLite permits explicitly stored zero IDs; an existing booking still counts."""
    support_request, centre_id = request_and_centre
    with app.app_context():
        db = get_db()
        db.execute(
            "INSERT INTO bookings (id, request_id, centre_id, created_at, updated_at) "
            "VALUES (0, ?, ?, ?, ?)",
            (support_request["id"], centre_id, support_request["created_at"],
             support_request["updated_at"]),
        )
        db.commit()
    before = persisted_state(app, authorised_client)
    response = authorised_client.patch(
        f"/api/requests/{support_request['id']}", json={"status": "resolved"},
    )
    assert response.status_code == 409
    assert response.get_json()["error"]["code"] == "active_booking_conflict"
    assert persisted_state(app, authorised_client) == before


@pytest.mark.parametrize(
    "payload",
    [
        {"category": "cooling_space"},
        {"status": "open"},
        {"status": "in_progress"},
        {"priority": "urgent"},
    ],
)
def test_active_booking_allows_compatible_request_updates(
    app, authorised_client, request_and_centre, payload
):
    """Keep compatible updates and repeated no-op updates working."""
    support_request, centre_id = request_and_centre
    assert create_booking(authorised_client, support_request, centre_id).status_code == 201
    before = persisted_state(app, authorised_client)
    url = f"/api/requests/{support_request['id']}"

    response = authorised_client.patch(url, json=payload)

    assert response.status_code == 200
    after = persisted_state(app, authorised_client)
    assert "deleted_at" not in response.get_json()
    assert after[0] == [{**response.get_json(), "deleted_at": None}]
    assert after[1:] == before[1:]
    assert response.get_json()["created_at"] == support_request["created_at"]
    for field, value in payload.items():
        assert response.get_json()[field] == value
    repeated = authorised_client.patch(url, json=payload)
    assert repeated.status_code == 200
    assert repeated.get_json() == response.get_json()
    assert persisted_state(app, authorised_client) == after


@pytest.mark.parametrize("payload", INCOMPATIBLE_UPDATES)
def test_cancelled_booking_history_allows_request_update(
    app, authorised_client, request_and_centre, payload
):
    """Allow a request change after explicit cancellation, preserving history."""
    support_request, centre_id = request_and_centre
    booking_response = create_booking(authorised_client, support_request, centre_id)
    assert booking_response.status_code == 201
    booking = booking_response.get_json()
    before_cancel = persisted_state(app, authorised_client)

    cancelled = authorised_client.patch(
        f"/api/bookings/{booking['id']}", json={"status": "cancelled"}
    )
    assert cancelled.status_code == 200
    before_update = persisted_state(app, authorised_client)
    assert before_update[0] == before_cancel[0]
    assert before_update[1] == [cancelled.get_json()]
    assert available_places(before_update, centre_id) == available_places(before_cancel, centre_id) + 1

    url = f"/api/requests/{support_request['id']}"
    response = authorised_client.patch(url, json=payload)
    assert response.status_code == 200
    after_update = persisted_state(app, authorised_client)
    assert "deleted_at" not in response.get_json()
    assert after_update[0] == [{**response.get_json(), "deleted_at": None}]
    assert after_update[1:] == before_update[1:]
    assert response.get_json()["created_at"] == support_request["created_at"]
    for field, value in payload.items():
        assert response.get_json()[field] == value

    repeated = authorised_client.patch(url, json=payload)
    assert repeated.status_code == 200
    assert repeated.get_json() == response.get_json()
    repeated_cancel = authorised_client.patch(
        f"/api/bookings/{booking['id']}", json={"status": "cancelled"}
    )
    assert repeated_cancel.status_code == 200
    assert repeated_cancel.get_json() == cancelled.get_json()
    assert persisted_state(app, authorised_client) == after_update


@pytest.mark.parametrize("status", ["open", "in_progress"])
def test_cancelling_booking_does_not_change_request_status(
    app, authorised_client, request_and_centre, status
):
    """Release a place without automatically changing its support request."""
    support_request, centre_id = request_and_centre
    assert authorised_client.patch(
        f"/api/requests/{support_request['id']}", json={"status": status}
    ).status_code == 200
    response = create_booking(authorised_client, support_request, centre_id)
    assert response.status_code == 201
    booking = response.get_json()
    before = persisted_state(app, authorised_client)

    cancelled = authorised_client.patch(
        f"/api/bookings/{booking['id']}", json={"status": "cancelled"}
    )

    assert cancelled.status_code == 200
    after = persisted_state(app, authorised_client)
    assert after[0] == before[0]
    assert after[0][0]["status"] == status
    assert available_places(after, centre_id) == available_places(before, centre_id) + 1


@pytest.mark.parametrize("first", ["booking", "update"])
@pytest.mark.parametrize(
    "payload, booking_error",
    [
        ({"category": "welfare_visit"}, "request_not_cooling_space"),
        ({"status": "resolved"}, "request_not_bookable"),
        ({"status": "cancelled"}, "request_not_bookable"),
    ],
    ids=["category", "resolved", "cancelled"],
)
def test_concurrent_booking_and_request_update_remain_consistent(
    app, authorised_client, auth_headers, request_and_centre,
    first, payload, booking_error,
):
    """Serialise competing endpoint writes on independent SQLite connections."""
    support_request, centre_id = request_and_centre
    before = persisted_state(app, authorised_client)
    first_locked = Event()
    second_attempting = Event()
    connection_ids = set()
    connection_ids_lock = Lock()
    worker_context = local()

    def before_execute(connection, cursor, statement, parameters, context, many):
        """Observe real SQLite transactions without replacing database operations."""
        if statement.strip().upper() != "BEGIN IMMEDIATE":
            return
        with connection_ids_lock:
            connection_ids.add(id(connection.connection.dbapi_connection))
        if worker_context.operation != first:
            assert first_locked.wait(timeout=10)
            second_attempting.set()

    def after_execute(connection, cursor, statement, parameters, context, many):
        if statement.strip().upper() == "BEGIN IMMEDIATE" and worker_context.operation == first:
            first_locked.set()
            assert second_attempting.wait(timeout=10)

    def perform(operation):
        """Send one authenticated request from its own Flask client."""
        worker_context.operation = operation
        with app.test_client() as worker:
            if operation == "booking":
                response = worker.post(
                    "/api/bookings",
                    json={"request_id": support_request["id"], "centre_id": centre_id},
                    headers=auth_headers,
                )
            else:
                response = worker.patch(
                    f"/api/requests/{support_request['id']}",
                    json=payload,
                    headers=auth_headers,
                )
            return response.status_code, response.get_json()

    second = "update" if first == "booking" else "booking"
    with app.app_context():
        engine = get_engine()
    event.listen(engine, "before_cursor_execute", before_execute)
    event.listen(engine, "after_cursor_execute", after_execute)
    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            first_result = executor.submit(perform, first)
            assert first_locked.wait(timeout=10)
            second_result = executor.submit(perform, second)
            results = {first: first_result.result(timeout=15), second: second_result.result(timeout=15)}
    finally:
        event.remove(engine, "before_cursor_execute", before_execute)
        event.remove(engine, "after_cursor_execute", after_execute)

    assert len(connection_ids) == 2
    after = persisted_state(app, authorised_client)
    if first == "booking":
        assert results["booking"][0] == 201
        assert results["update"][0] == 409
        assert results["update"][1]["error"]["code"] == "active_booking_conflict"
        assert after[0] == before[0]
        assert after[1] == [results["booking"][1]]
        assert available_places(after, centre_id) == available_places(before, centre_id) - 1
    else:
        assert results["update"][0] == 200
        assert results["booking"][0] == 409
        assert results["booking"][1]["error"]["code"] == booking_error
        assert "deleted_at" not in results["update"][1]
        assert after[0] == [{**results["update"][1], "deleted_at": None}]
        assert after[1:] == before[1:]

    assert after[0][0]["created_at"] == support_request["created_at"]
    assert not any(
        booking["status"] == "active" and (
            after[0][0]["category"] != "cooling_space"
            or after[0][0]["status"] not in ("open", "in_progress")
        )
        for booking in after[1]
    )
