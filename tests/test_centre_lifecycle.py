"""Real cooling-centre lifecycle operations on isolated fictional databases."""

import json
from datetime import datetime, timezone

import pytest
from sqlalchemy.exc import IntegrityError

from auth_helpers import staff_headers
from backend.heatshield_api.db import get_session, transaction
from backend.heatshield_api.models import CoolingCentre
from db_helpers import database_state, get_db


MAX_ID = 9223372036854775807
CENTRE_FIELDS = {
    "id",
    "name",
    "capacity",
    "is_open",
    "available_places",
    "area",
    "opening_hours",
    "is_archived",
    "address",
    "postcode",
    "latitude",
    "longitude",
    "location_source",
}


@pytest.fixture
def manager_headers(app):
    return staff_headers(app, "fictional-centre-manager", ["centres:write"])


@pytest.fixture
def centre(app):
    def create(**values):
        with app.app_context():
            session = get_session()
            with transaction(session, write=True):
                row = CoolingCentre(
                    **{"name": "Fictional Centre", "capacity": 3, **values}
                )
                session.add(row)
                session.flush()
                return row.id

    return create


def error(response, status, code):
    assert response.status_code == status, response.get_data(as_text=True)
    assert response.get_json()["error"]["code"] == code
    assert response.headers["X-Request-ID"]


def events(db_path, action):
    return [
        row for row in database_state(db_path)["audit_logs"] if row["action"] == action
    ]


def book(client, valid_payload, centre_id):
    response = client.post("/api/requests", json=valid_payload)
    assert response.status_code == 201
    response = client.post(
        "/api/bookings",
        json={
            "request_id": response.get_json()["id"],
            "centre_id": centre_id,
        },
    )
    assert response.status_code == 201
    return response.get_json()


@pytest.mark.parametrize(
    "capacity,hours",
    [
        (0, None),
        (1, "09:00-18:00"),
        (10, "22:15-06:30"),
        (MAX_ID, "09:00-09:00"),
        (2, ""),
    ],
)
def test_create_centre_normalises_values_without_granting_booking_permissions(
    client, manager_headers, db_path, capacity, hours
):
    response = client.post(
        "/api/centres",
        headers=manager_headers,
        json={
            "name": "  Fictional Łódź Centre  ",
            "capacity": capacity,
            "area": "  Fictional North  ",
            "opening_hours": hours,
        },
    )
    assert response.status_code == 201, response.get_data(as_text=True)
    body = response.get_json()
    assert set(body) == CENTRE_FIELDS
    assert body == {
        "id": body["id"],
        "name": "Fictional Łódź Centre",
        "capacity": capacity,
        "is_open": True,
        "available_places": capacity,
        "area": "Fictional North",
        "opening_hours": hours or None,
        "is_archived": False,
        "address": None,
        "postcode": None,
        "latitude": None,
        "longitude": None,
        "location_source": None,
    }
    assert response.headers["Location"] == f"/api/centres/{body['id']}"
    state = database_state(db_path)
    row = state["cooling_centres"][0]
    assert row["name"] == body["name"] and row["capacity"] == capacity
    assert row["deleted_at"] is None and row["is_open"] == 1
    assert state["bookings"] == []
    saved = events(db_path, "centre.created")
    assert len(saved) == 1
    assert saved[0]["before_json"] is None
    assert saved[0]["staff_user_id"] == "fictional-centre-manager"
    assert saved[0]["entity_id"] == body["id"]
    assert saved[0]["entity_type"] == "cooling_centre"
    assert json.loads(saved[0]["after_json"])["capacity"] == capacity
    assert "Fictional" not in saved[0]["after_json"]
    assert "Łódź" not in saved[0]["after_json"]
    error(
        client.post("/api/centres/1/close", headers=manager_headers), 403, "forbidden"
    )


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"name": "Fictional Centre"},
        {"capacity": 1},
        {"name": "", "capacity": 1},
        {"name": " \t ", "capacity": 1},
        {"name": 3, "capacity": 1},
        {"name": "x" * 101, "capacity": 1},
        {"name": "bad\x00name", "capacity": 1},
        {"name": "bad\ud800name", "capacity": 1},
        *[
            {"name": "Fictional", "capacity": value}
            for value in (-1, True, False, 1.5, "1", MAX_ID + 1, None)
        ],
        *[
            {"name": "Fictional", "capacity": 1, "area": value}
            for value in (1, "x" * 101, "bad\x00area", "bad\udfffarea")
        ],
        *[
            {"name": "Fictional", "capacity": 1, "opening_hours": value}
            for value in (
                "24:00-09:00",
                "09:60-10:00",
                "9:00-18:00",
                "09:00",
                900,
                "09:00-18:00\x00hidden",
            )
        ],
        *[
            {"name": "Fictional", "capacity": 1, field: value}
            for field, value in (
                ("id", 9),
                ("available_places", 9),
                ("is_open", False),
                ("deleted_at", "2026-11-28T10:00:00.000Z"),
                ("is_archived", True),
                ("opens_at_minutes", 9),
                ("staff_user_id", "invented"),
            )
        ],
    ],
)
def test_invalid_centre_creation_preserves_all_records(
    client, manager_headers, db_path, payload
):
    before = database_state(db_path)
    error(
        client.post("/api/centres", json=payload, headers=manager_headers),
        400,
        "invalid_request",
    )
    assert database_state(db_path) == before


@pytest.mark.parametrize(
    "method,path,body",
    [
        ("POST", "/api/centres", {"name": "Fictional", "capacity": 1}),
        ("PATCH", "/api/centres/1", {"capacity": 2}),
        ("POST", "/api/centres/1/reopen", {}),
        ("DELETE", "/api/centres/1", {}),
    ],
)
@pytest.mark.parametrize(
    "identity,status", [("missing", 401), ("invalid", 401), ("booking-editor", 403)]
)
def test_lifecycle_permissions_preserve_persisted_state(
    app, client, centre, db_path, method, path, body, identity, status
):
    centre(is_open=False)
    headers = (
        {}
        if identity == "missing"
        else (
            {"Authorization": "Bearer invalid-fictional-token"}
            if identity == "invalid"
            else staff_headers(
                app, "fictional-booking-editor", ["bookings:read", "bookings:write"]
            )
        )
    )
    before = database_state(db_path)
    error(
        client.open(path, method=method, json=body, headers=headers),
        status,
        "unauthenticated" if status == 401 else "forbidden",
    )
    assert database_state(db_path) == before


def test_patch_metadata_normalisation_clearing_and_no_op_are_audited_privately(
    client, authorised_client, manager_headers, centre, db_path
):
    identifier = centre(area="Original fictional area", opening_hours="22:00-06:00")
    path = f"/api/centres/{identifier}"
    response = client.patch(
        path,
        headers=manager_headers,
        json={"name": " Renamed Fictional Centre ", "area": None},
    )
    assert response.status_code == 200
    body = response.get_json()
    assert body["name"] == "Renamed Fictional Centre" and body["area"] is None
    assert body["opening_hours"] == "22:00-06:00"
    saved = events(db_path, "centre.updated")
    assert len(saved) == 1
    assert saved[0]["before_json"] != saved[0]["after_json"]
    assert set(json.loads(saved[0]["after_json"])["changed_fields"]) == {"name", "area"}
    assert "Fictional" not in str(saved[0])
    before = database_state(db_path)
    repeated = client.patch(
        path, headers=manager_headers, json={"name": body["name"], "area": None}
    )
    assert repeated.status_code == 200 and repeated.get_json() == body
    assert database_state(db_path) == before
    assert authorised_client.post(path + "/close").status_code == 200
    cleared = client.patch(
        path, headers=manager_headers, json={"opening_hours": None, "capacity": 0}
    )
    assert cleared.status_code == 200
    assert cleared.get_json()["opening_hours"] is None
    assert cleared.get_json()["is_open"] is False


def test_capacity_counts_active_flagged_bookings_but_excludes_cancelled_history(
    client, authorised_client, manager_headers, centre, valid_payload, db_path
):
    identifier = centre()
    first = book(authorised_client, valid_payload, identifier)
    second = book(authorised_client, valid_payload, identifier)
    cancelled = book(authorised_client, valid_payload, identifier)
    assert (
        authorised_client.patch(
            f"/api/bookings/{cancelled['id']}", json={"status": "cancelled"}
        ).status_code
        == 200
    )
    path = f"/api/centres/{identifier}"
    assert authorised_client.post(path + "/close").status_code == 200
    before = database_state(db_path)
    assert {r["id"] for r in before["bookings"] if r["needs_reassignment"]} == {
        first["id"],
        second["id"],
    }
    error(
        client.patch(path, headers=manager_headers, json={"capacity": 1}),
        409,
        "centre_capacity_conflict",
    )
    assert database_state(db_path) == before
    response = client.patch(path, headers=manager_headers, json={"capacity": 2})
    assert response.status_code == 200 and response.get_json()["capacity"] == 2
    assert database_state(db_path)["bookings"] == before["bookings"]
    reopened = client.post(path + "/reopen", headers=manager_headers)
    assert reopened.status_code == 200
    assert (
        reopened.get_json()["is_open"] is True
        and reopened.get_json()["available_places"] == 0
    )
    after = database_state(db_path)
    for old, saved in zip(before["bookings"], after["bookings"], strict=True):
        if old["status"] == "cancelled":
            assert saved == old
        else:
            assert saved == {
                **old,
                "needs_reassignment": 0,
                "updated_at": saved["updated_at"],
            }
            assert datetime.fromisoformat(saved["updated_at"]) > datetime.fromisoformat(
                old["updated_at"]
            )
    cleared = events(db_path, "booking.reassignment_cleared")
    assert [row["entity_id"] for row in cleared] == [first["id"], second["id"]]
    for row in cleared:
        assert (row["entity_type"], row["staff_user_id"]) == (
            "booking",
            "fictional-centre-manager",
        )
        assert json.loads(row["before_json"]) == {
            "centre_id": identifier,
            "needs_reassignment": True,
        }
        assert json.loads(row["after_json"]) == {
            "centre_id": identifier,
            "needs_reassignment": False,
        }
    event = events(db_path, "centre.reopened")[0]
    assert json.loads(event["before_json"]) == {"is_open": False}
    assert json.loads(event["after_json"]) == {"is_open": True}
    assert (
        client.post(path + "/reopen", headers=manager_headers, json={}).get_json()
        == reopened.get_json()
    )
    assert database_state(db_path) == after


def test_explicit_reopen_reconciles_only_legacy_flags_at_this_open_centre(
    app, client, authorised_client, manager_headers, centre, valid_payload, db_path
):
    source, other = centre(capacity=4), centre(capacity=1)
    remaining, moved, cancelled = [
        book(authorised_client, valid_payload, source) for _ in range(3)
    ]
    path = f"/api/centres/{source}"
    assert authorised_client.post(path + "/close").status_code == 200
    assert (
        authorised_client.post(
            f"/api/bookings/{moved['id']}/reassign", json={"new_centre_id": other}
        ).status_code
        == 200
    )
    assert authorised_client.post(f"/api/centres/{other}/close").status_code == 200
    assert (
        authorised_client.patch(
            f"/api/bookings/{cancelled['id']}", json={"status": "cancelled"}
        ).status_code
        == 200
    )
    # A centre reopened by the previous implementation. Include a cancelled
    # legacy row with a residual flag and a new, unflagged booking at this site.
    with app.app_context(), get_db() as db:
        db.execute("UPDATE cooling_centres SET is_open=1 WHERE id=?", (source,))
        db.execute(
            "UPDATE bookings SET needs_reassignment=1 WHERE id=?", (cancelled["id"],)
        )
        db.execute(
            "UPDATE bookings SET updated_at='2099-01-01T02:00:00.123456+02:00' WHERE id=?",
            (remaining["id"],),
        )
    book(authorised_client, valid_payload, source)
    before = database_state(db_path)
    detail = authorised_client.get(path).get_json()
    assert detail["is_open"] is True and detail["available_places"] == 2
    read_only = staff_headers(app, "fictional-viewer", ["bookings:read"])
    error(client.post(path + "/reopen", headers=read_only), 403, "forbidden")
    assert database_state(db_path) == before
    reconciled = client.post(path + "/reopen", headers=manager_headers)
    assert reconciled.status_code == 200 and reconciled.get_json() == detail
    after = database_state(db_path)
    assert after["support_requests"] == before["support_requests"]
    assert after["cooling_centres"] == before["cooling_centres"]
    assert after["bookings"] == [
        {**row, "updated_at": "2099-01-01T00:00:00.124Z", "needs_reassignment": 0}
        if row["id"] == remaining["id"]
        else row
        for row in before["bookings"]
    ]
    changes = after["audit_logs"][len(before["audit_logs"]) :]
    assert [(r["action"], r["entity_id"]) for r in changes] == [
        ("booking.reassignment_cleared", remaining["id"])
    ]
    assert changes[0]["staff_user_id"] == "fictional-centre-manager"
    queue = authorised_client.get(
        "/api/bookings?needs_reassignment=true&status=active"
    ).get_json()
    assert [row["id"] for row in queue] == [moved["id"]]
    assert client.post(path + "/reopen", headers=manager_headers).status_code == 200
    assert database_state(db_path) == after


@pytest.mark.parametrize("already_open", [False, True])
def test_second_booking_audit_failure_rolls_back_reopen_and_every_flag(
    app,
    client,
    authorised_client,
    manager_headers,
    centre,
    valid_payload,
    db_path,
    already_open,
):
    identifier = centre()
    for _ in range(2):
        book(authorised_client, valid_payload, identifier)
    path = f"/api/centres/{identifier}"
    assert authorised_client.post(path + "/close").status_code == 200
    with app.app_context(), get_db() as db:
        if already_open:
            db.execute("UPDATE cooling_centres SET is_open=1 WHERE id=?", (identifier,))
        db.execute("""
            CREATE TRIGGER fail_second_clear BEFORE INSERT ON audit_logs
            WHEN NEW.action='booking.reassignment_cleared' AND EXISTS (
                SELECT 1 FROM audit_logs WHERE action='booking.reassignment_cleared'
            )
            BEGIN SELECT RAISE(ABORT, 'failed second clearance audit'); END;
        """)
    before = database_state(db_path)
    with pytest.raises(IntegrityError, match="failed second clearance audit"):
        client.post(path + "/reopen", headers=manager_headers)
    assert database_state(db_path) == before


def test_archive_preserves_cancelled_history_and_remains_readable_but_immutable(
    client, authorised_client, manager_headers, centre, valid_payload, db_path
):
    identifier = centre()
    booking = book(authorised_client, valid_payload, identifier)
    assert (
        authorised_client.patch(
            f"/api/bookings/{booking['id']}", json={"status": "cancelled"}
        ).status_code
        == 200
    )
    path = f"/api/centres/{identifier}"
    assert authorised_client.post(path + "/close").status_code == 200
    before = database_state(db_path)
    response = client.delete(path, headers=manager_headers, json={})
    assert response.status_code == 204 and response.get_data() == b""
    assert response.headers["X-Request-ID"]
    after = database_state(db_path)
    assert after["bookings"] == before["bookings"]
    assert after["support_requests"] == before["support_requests"]
    assert after["audit_logs"][:-1] == before["audit_logs"]
    stored = after["cooling_centres"][0]
    assert stored["id"] == identifier and stored["is_open"] == 0
    timestamp = stored["deleted_at"]
    parsed = datetime.fromisoformat(timestamp)
    assert parsed.tzinfo == timezone.utc
    assert parsed.isoformat(timespec="milliseconds").replace("+00:00", "Z") == timestamp
    archived = authorised_client.get(path).get_json()
    assert set(archived) == CENTRE_FIELDS
    assert archived["is_archived"] is True and archived["available_places"] == 0
    assert authorised_client.get("/api/centres").get_json() == []
    assert authorised_client.get("/api/centres?archived=false").get_json() == []
    assert authorised_client.get("/api/centres?archived=true").get_json() == [archived]
    assert authorised_client.get(f"/api/bookings/{booking['id']}").status_code == 200
    assert client.delete(path, headers=manager_headers).status_code == 204
    assert database_state(db_path) == after
    for method, suffix, body, headers in [
        ("PATCH", "", {"name": "Forbidden"}, manager_headers),
        ("POST", "/reopen", {}, manager_headers),
        ("POST", "/close", {}, None),
    ]:
        response = client.open(
            path + suffix, method=method, json=body, headers=headers or {}
        )
        error(response, 409, "centre_archived")
        assert database_state(db_path) == after
    event = events(db_path, "centre.archived")[0]
    assert json.loads(event["before_json"]) == {"deleted_at": None}
    assert json.loads(event["after_json"]) == {"deleted_at": timestamp}


@pytest.mark.parametrize(
    "closed,active,code",
    [
        (False, False, "centre_must_be_closed"),
        (False, True, "centre_must_be_closed"),
        (True, True, "centre_has_active_bookings"),
    ],
)
def test_archive_requires_closed_centre_without_active_bookings(
    client,
    authorised_client,
    manager_headers,
    centre,
    valid_payload,
    db_path,
    closed,
    active,
    code,
):
    identifier = centre()
    if active:
        book(authorised_client, valid_payload, identifier)
    if closed:
        assert (
            authorised_client.post(f"/api/centres/{identifier}/close").status_code
            == 200
        )
    before = database_state(db_path)
    error(
        client.delete(f"/api/centres/{identifier}", headers=manager_headers), 409, code
    )
    assert database_state(db_path) == before


@pytest.mark.parametrize(
    "query",
    [
        "archived=1",
        "archived=TRUE",
        "archived=",
        "archived=true&archived=false",
        "unexpected=true",
    ],
)
def test_archive_list_filter_rejects_invalid_or_repeated_values(
    authorised_client, query
):
    error(authorised_client.get("/api/centres?" + query), 400, "invalid_request")


@pytest.mark.parametrize("operation", ["create", "update", "reopen", "archive"])
def test_centre_mutations_roll_back_when_audit_insertion_fails(
    monkeypatch, client, manager_headers, centre, db_path, operation
):
    from backend.heatshield_api.services import centre_service

    identifier = centre(is_open=False)
    called = []

    def fail_audit(*args, **kwargs):
        called.append(kwargs["action"])
        raise RuntimeError("Fictional centre audit failure")

    monkeypatch.setattr(centre_service, "record_audit_event", fail_audit)
    before = database_state(db_path)
    method, path, body = {
        "create": ("POST", "/api/centres", {"name": "Fictional new", "capacity": 1}),
        "update": ("PATCH", f"/api/centres/{identifier}", {"capacity": 2}),
        "reopen": ("POST", f"/api/centres/{identifier}/reopen", {}),
        "archive": ("DELETE", f"/api/centres/{identifier}", {}),
    }[operation]
    with pytest.raises(RuntimeError, match="Fictional centre audit failure"):
        client.open(path, method=method, json=body, headers=manager_headers)
    assert called == [
        f"centre.{ {'create': 'created', 'update': 'updated', 'reopen': 'reopened', 'archive': 'archived'}[operation] }"
    ]
    assert database_state(db_path) == before


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"capacity": -1},
        {"capacity": True},
        {"capacity": "2"},
        {"opening_hours": "noon"},
        {"name": "changed", "capacity": -1},
        {"deleted_at": None},
        {"is_open": True},
    ],
)
def test_patch_validates_every_field_before_mutation(
    client, manager_headers, centre, db_path, payload
):
    identifier = centre()
    before = database_state(db_path)
    error(
        client.patch(
            f"/api/centres/{identifier}", json=payload, headers=manager_headers
        ),
        400,
        "invalid_request",
    )
    assert database_state(db_path) == before


@pytest.mark.parametrize(
    "method,suffix", [("PATCH", ""), ("POST", "/reopen"), ("DELETE", "")]
)
@pytest.mark.parametrize("identifier", ["0", "-1", "invalid", "9223372036854775808"])
def test_management_ids_are_bounded(
    client, manager_headers, db_path, method, suffix, identifier
):
    before = database_state(db_path)
    error(
        client.open(
            f"/api/centres/{identifier}{suffix}",
            method=method,
            json={"capacity": 1} if method == "PATCH" else {},
            headers=manager_headers,
        ),
        400,
        "invalid_request",
    )
    assert database_state(db_path) == before


@pytest.mark.parametrize(
    "method,suffix", [("PATCH", ""), ("POST", "/reopen"), ("DELETE", "")]
)
def test_management_missing_centre_returns_404(client, manager_headers, method, suffix):
    error(
        client.open(
            f"/api/centres/{MAX_ID}{suffix}",
            method=method,
            json={"capacity": 1} if method == "PATCH" else {},
            headers=manager_headers,
        ),
        404,
        "centre_not_found",
    )


@pytest.mark.parametrize("method,suffix", [("POST", "/reopen"), ("DELETE", "")])
@pytest.mark.parametrize(
    "body",
    [b"null", b"[]", b"{", b'{"deleted_at":null}', b'{"staff_user_id":"invented"}'],
)
def test_reopen_and_archive_reject_nonempty_or_invalid_json(
    client, manager_headers, centre, db_path, method, suffix, body
):
    identifier = centre(is_open=False)
    before = database_state(db_path)
    error(
        client.open(
            f"/api/centres/{identifier}{suffix}",
            method=method,
            data=body,
            content_type="application/json",
            headers=manager_headers,
        ),
        400,
        "invalid_request",
    )
    assert database_state(db_path) == before


def test_optional_fields_default_to_null_and_names_need_not_be_unique(
    client, manager_headers
):
    payload = {"name": "Fictional shared name", "capacity": 0}
    first = client.post("/api/centres", json=payload, headers=manager_headers)
    second = client.post("/api/centres", json=payload, headers=manager_headers)
    assert first.status_code == second.status_code == 201
    assert first.get_json()["id"] != second.get_json()["id"]
    assert first.get_json()["area"] is first.get_json()["opening_hours"] is None


@pytest.mark.parametrize(
    "method,path,body",
    [
        ("POST", "/api/centres", {"name": "Fictional", "capacity": 1}),
        ("PATCH", "/api/centres/1", {"capacity": 2}),
        ("POST", "/api/centres/1/reopen", {}),
        ("DELETE", "/api/centres/1", {}),
    ],
)
def test_management_writes_retain_transport_limits(
    client, manager_headers, centre, db_path, method, path, body
):
    centre(is_open=False)
    before = database_state(db_path)
    encoded = json.dumps(body).encode() + b" " * 32769
    error(
        client.open(
            path,
            method=method,
            data=encoded,
            content_type="application/json",
            headers=manager_headers,
        ),
        413,
        "request_too_large",
    )
    assert database_state(db_path) == before


@pytest.mark.parametrize("already_open", [False, True])
def test_reopen_revalidates_historical_overcapacity_without_changing_bookings(
    app,
    client,
    authorised_client,
    manager_headers,
    centre,
    valid_payload,
    db_path,
    already_open,
):
    identifier = centre()
    book(authorised_client, valid_payload, identifier)
    assert authorised_client.post(f"/api/centres/{identifier}/close").status_code == 200
    with app.app_context():
        connection = get_db()
        connection.execute(
            "UPDATE cooling_centres SET capacity = 0, is_open=? WHERE id = ?",
            (already_open, identifier),
        )
        connection.commit()
    before = database_state(db_path)
    error(
        client.post(f"/api/centres/{identifier}/reopen", headers=manager_headers),
        409,
        "centre_capacity_conflict",
    )
    assert database_state(db_path) == before


def test_archival_preserves_reports_and_refuses_booking_and_reassignment_destinations(
    client, authorised_client, manager_headers, centre, valid_payload, db_path
):
    archived_id, source_id = centre(), centre()
    historical = book(authorised_client, valid_payload, archived_id)
    assert (
        authorised_client.patch(
            f"/api/bookings/{historical['id']}", json={"status": "cancelled"}
        ).status_code
        == 200
    )
    active = book(authorised_client, valid_payload, source_id)
    for identifier in (archived_id, source_id):
        assert (
            authorised_client.post(f"/api/centres/{identifier}/close").status_code
            == 200
        )
    request = authorised_client.post("/api/requests", json=valid_payload).get_json()
    before_json = authorised_client.get("/api/reports/summary").get_json()
    before_csv = authorised_client.get("/api/reports/summary?format=csv").get_data()
    assert (
        client.delete(
            f"/api/centres/{archived_id}", headers=manager_headers
        ).status_code
        == 204
    )
    after_json = authorised_client.get("/api/reports/summary").get_json()
    assert after_json["requests"] == before_json["requests"]
    assert after_json["bookings"] == before_json["bookings"]
    assert (
        authorised_client.get("/api/reports/summary?format=csv").get_data()
        == before_csv
    )
    assert {row["id"] for row in authorised_client.get("/api/bookings").get_json()} == {
        historical["id"],
        active["id"],
    }
    before = database_state(db_path)
    error(
        authorised_client.post(
            "/api/bookings",
            json={"request_id": request["id"], "centre_id": archived_id},
        ),
        409,
        "centre_closed",
    )
    error(
        authorised_client.post(
            f"/api/bookings/{active['id']}/reassign",
            json={"new_centre_id": archived_id},
        ),
        409,
        "centre_closed",
    )
    assert database_state(db_path) == before
