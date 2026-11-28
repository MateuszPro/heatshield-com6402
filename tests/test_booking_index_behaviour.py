"""Exercise booking safeguards on fresh and reopened implemented ORM schemas."""

import json
import sqlite3

import pytest

from backend.heatshield_api import create_app
from booking_index_helpers import inspect_candidate_schema, inspection_connection
from db_helpers import database_state, get_db


@pytest.fixture(params=[False, True], ids=["fresh-orm", "reopened-orm"])
def booking_index_client(request, app, authorised_client, auth_headers, db_path):
    """Use actual ORM indexes and normal startup validation, without fixture DDL."""
    with inspection_connection(db_path.resolve()) as db:
        inspect_candidate_schema(db)
    if not request.param:
        yield authorised_client
        return
    reopened = create_app(dict(app.config))
    try:
        client = reopened.test_client()
        client.environ_base["HTTP_AUTHORIZATION"] = auth_headers["Authorization"]
        yield client
    finally:
        reopened.extensions["heatshield_engine"].dispose()


@pytest.fixture
def index_centres(app, booking_index_client):
    """Create two fictional centres without depending on demonstration seeds."""
    with app.app_context():
        db = get_db()
        centres = [
            db.execute(
                "INSERT INTO cooling_centres (name, capacity, is_open) VALUES (?, ?, 1)",
                (name, capacity),
            ).lastrowid
            for name, capacity in (("Fictional Index Centre A", 3),
                                   ("Fictional Index Centre B", 2))
        ]
        db.commit()
    return centres


def _create_booking(client, request_id, centre_id):
    response = client.post(
        "/api/bookings", json={"request_id": request_id, "centre_id": centre_id},
    )
    assert response.status_code == 201, response.get_json()
    return response.get_json()


def _cancel_booking(client, booking):
    response = client.patch(
        f"/api/bookings/{booking['id']}", json={"status": "cancelled"},
    )
    assert response.status_code == 200, response.get_json()
    return response.get_json()


def _centre(client, centre_id):
    """Keep detail and list availability representations in agreement."""
    detail = client.get(f"/api/centres/{centre_id}")
    listing = client.get("/api/centres")
    assert detail.status_code == listing.status_code == 200
    assert detail.get_json() == next(
        centre for centre in listing.get_json() if centre["id"] == centre_id
    )
    return detail.get_json()


def test_index_portfolio_preserves_active_uniqueness_and_complete_request_history(
    app, booking_index_client, index_centres, make_request, db_path,
):
    """The full history index must neither replace nor weaken active uniqueness."""
    client = booking_index_client
    source, alternative = index_centres
    request_id = make_request()["id"]
    first = _create_booking(client, request_id, source)
    before = database_state(db_path)

    rejected = client.post(
        "/api/bookings", json={"request_id": request_id, "centre_id": alternative},
    )
    assert rejected.status_code == 409
    assert rejected.get_json()["error"]["code"] == "duplicate_active_booking"
    assert database_state(db_path) == before

    with app.app_context():
        db = get_db()
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint failed"):
            db.execute(
                "INSERT INTO bookings (request_id, centre_id, created_at, updated_at) "
                "VALUES (?, ?, ?, ?)",
                (request_id, alternative, first["created_at"], first["updated_at"]),
            )
        db.rollback()
    assert database_state(db_path) == before

    cancelled = _cancel_booking(client, first)
    unrelated = _create_booking(client, make_request()["id"], source)
    replacement = _create_booking(client, request_id, alternative)
    history = client.get(f"/api/bookings?request_id={request_id}")
    assert history.status_code == 200
    assert history.get_json() == [cancelled, replacement]
    assert cancelled["id"] < unrelated["id"] < replacement["id"]
    assert cancelled["created_at"] == first["created_at"]
    assert [row for row in database_state(db_path)["bookings"]
            if row["request_id"] == request_id] == history.get_json()
    assert _centre(client, source)["available_places"] == 2
    assert _centre(client, alternative)["available_places"] == 1


def test_index_portfolio_counts_active_bookings_and_releases_cancelled_capacity(
    app, booking_index_client, index_centres, make_request, db_path,
):
    """Capacity excludes history and rejects a full centre without side effects."""
    client = booking_index_client
    source, _alternative = index_centres
    with app.app_context():
        db = get_db()
        db.execute("UPDATE cooling_centres SET capacity = 1 WHERE id = ?", (source,))
        db.commit()

    first = _create_booking(client, make_request()["id"], source)
    waiting_request = make_request()["id"]
    assert _centre(client, source)["available_places"] == 0
    before_rejection = database_state(db_path)
    rejected = client.post(
        "/api/bookings", json={"request_id": waiting_request, "centre_id": source},
    )
    assert rejected.status_code == 409
    assert rejected.get_json()["error"]["code"] == "centre_full"
    assert database_state(db_path) == before_rejection

    cancelled = _cancel_booking(client, first)
    assert _centre(client, source)["available_places"] == 1
    replacement = _create_booking(client, waiting_request, source)
    assert _centre(client, source)["available_places"] == 0
    history = client.get(f"/api/bookings?centre_id={source}")
    assert history.status_code == 200
    assert history.get_json() == [cancelled, replacement]
    state = database_state(db_path)
    assert state["bookings"] == [cancelled, replacement]
    assert [event["action"] for event in state["audit_logs"]] == [
        "booking.created", "booking.cancelled", "booking.created",
    ]
    assert all(event["staff_user_id"] == "test-staff-1" for event in state["audit_logs"])


def test_index_portfolio_preserves_closure_flags_and_manual_reassignment_history(
    booking_index_client, index_centres, make_request, db_path,
):
    """Closure and reassignment maintain both partial indexes and audit history."""
    client = booking_index_client
    source, alternative = index_centres
    first = _create_booking(client, make_request()["id"], source)
    second = _create_booking(client, make_request()["id"], source)
    cancelled = _cancel_booking(
        client, _create_booking(client, make_request()["id"], source),
    )
    unrelated = _create_booking(client, make_request()["id"], alternative)
    waiting_request = make_request()["id"]
    before_closure = database_state(db_path)

    closed = client.post(f"/api/centres/{source}/close", json={})
    assert closed.status_code == 200
    assert closed.get_json()["is_open"] is False
    assert _centre(client, source)["available_places"] == 0
    after_closure = database_state(db_path)
    flagged = after_closure["bookings"][:2]
    for original, updated in zip((first, second), flagged):
        assert updated == {**original, "needs_reassignment": 1,
                           "updated_at": updated["updated_at"]}
        assert updated["updated_at"] > original["updated_at"]
    assert after_closure["bookings"][2:] == [cancelled, unrelated]
    assert after_closure["support_requests"] == before_closure["support_requests"]
    assert after_closure["audit_logs"][:len(before_closure["audit_logs"])] == before_closure["audit_logs"]
    closure_events = after_closure["audit_logs"][len(before_closure["audit_logs"]):]
    assert [(event["action"], event["entity_id"]) for event in closure_events] == [
        ("centre.closed", source),
        ("booking.reassignment_required", first["id"]),
        ("booking.reassignment_required", second["id"]),
    ]
    queue = client.get("/api/bookings?needs_reassignment=true")
    assert queue.status_code == 200
    assert queue.get_json() == flagged

    rejected = client.post(
        "/api/bookings", json={"request_id": waiting_request, "centre_id": source},
    )
    assert rejected.status_code == 409
    assert rejected.get_json()["error"]["code"] == "centre_closed"
    repeated = client.post(f"/api/centres/{source}/close", json={})
    assert repeated.status_code == 200
    assert repeated.get_json() == closed.get_json()
    assert database_state(db_path) == after_closure

    moved = client.post(
        f"/api/bookings/{first['id']}/reassign", json={"new_centre_id": alternative},
    )
    assert moved.status_code == 200
    reassigned = moved.get_json()
    assert reassigned == {**first, "centre_id": alternative,
                          "updated_at": reassigned["updated_at"]}
    assert reassigned["updated_at"] > flagged[0]["updated_at"]
    after_move = database_state(db_path)
    assert after_move["bookings"] == [reassigned, flagged[1], cancelled, unrelated]
    assert after_move["audit_logs"][:-1] == after_closure["audit_logs"]
    event = after_move["audit_logs"][-1]
    assert (event["action"], event["entity_id"], event["staff_user_id"]) == (
        "booking.reassigned", first["id"], "test-staff-1",
    )
    assert json.loads(event["before_json"]) == {
        "centre_id": source, "needs_reassignment": True,
    }
    assert json.loads(event["after_json"]) == {
        "centre_id": alternative, "needs_reassignment": False,
    }
    assert _centre(client, alternative)["available_places"] == 0
    assert client.get("/api/bookings?needs_reassignment=true").get_json() == [flagged[1]]

    rejected_move = client.post(
        f"/api/bookings/{second['id']}/reassign", json={"new_centre_id": alternative},
    )
    assert rejected_move.status_code == 409
    assert rejected_move.get_json()["error"]["code"] == "centre_full"
    assert database_state(db_path) == after_move
    cancelled_flagged = _cancel_booking(client, second)
    assert cancelled_flagged["needs_reassignment"] is False
    assert client.get("/api/bookings?needs_reassignment=true").get_json() == []
    assert database_state(db_path)["bookings"] == [
        reassigned, cancelled_flagged, cancelled, unrelated,
    ]
