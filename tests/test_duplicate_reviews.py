# This file tests exact duplicate candidates and immutable staff decisions.
# It uses real Flask endpoints, fictional requests and temporary SQLite data.
# Reviews must preserve private data, business records and audit history.

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone

import jwt
import pytest


@pytest.fixture
def requests_pair(authorised_client, valid_payload):
    """Create two fictional matching requests through the existing API."""
    first = authorised_client.post("/api/requests", json=valid_payload)
    second = authorised_client.post("/api/requests", json={**valid_payload, "area": "Other area"})
    assert first.status_code == second.status_code == 201
    return first.get_json(), second.get_json()


def review_body(source, candidate, decision="accepted"):
    """Copy the exact server versions without interpreting timestamps."""
    return {
        "candidate_request_id": candidate["id"],
        "decision": decision,
        "expected_request_updated_at": source["updated_at"],
        "expected_candidate_updated_at": candidate["updated_at"],
    }


def candidates(client, source):
    return client.get(f"/api/requests/{source['id']}/duplicate-candidates")


def decide(client, source, candidate, decision="accepted", **overrides):
    return client.post(
        f"/api/requests/{source['id']}/duplicate-reviews",
        json={**review_body(source, candidate, decision), **overrides},
    )


def snapshot(db_path):
    """Read every relevant persisted row using an independent connection."""
    with closing(sqlite3.connect(db_path)) as db:
        db.row_factory = sqlite3.Row
        return {
            table: [dict(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY id")]
            for table in ("support_requests", "bookings", "cooling_centres", "duplicate_reviews", "audit_logs")
        }


def replace_fields(db_path, request_id, **fields):
    """Seed explicit legacy/corrupt values without an API change or audit."""
    allowed = {"resident_name", "phone_number", "town_city", "area", "category", "status", "updated_at", "id"}
    assert set(fields) <= allowed
    with closing(sqlite3.connect(db_path)) as db:
        columns = ", ".join(f"{field} = ?" for field in fields)
        db.execute(f"UPDATE support_requests SET {columns} WHERE id = ?", (*fields.values(), request_id))
        db.commit()


def headers_for(app, permissions):
    now = datetime.now(timezone.utc)
    token = jwt.encode({
        "sub": "duplicate-reviewer", "permissions": permissions,
        "iss": app.config["API_JWT_ISSUER"], "aud": app.config["API_JWT_AUDIENCE"],
        "iat": now, "exp": now + timedelta(minutes=5),
    }, app.config["API_JWT_SECRET"], algorithm="HS256")
    return {"Authorization": f"Bearer {token}"}


def test_detail_get_returns_existing_request_without_changes(authorised_client, requests_pair):
    source, _ = requests_pair
    response = authorised_client.get(f"/api/requests/{source['id']}")
    assert response.status_code == 200
    assert response.get_json() == source
    assert response.headers["Cache-Control"] == "no-store"


def test_normalized_match_has_exact_versions_and_no_private_values(
    authorised_client, requests_pair, db_path
):
    source, candidate = requests_pair
    replace_fields(db_path, source["id"], resident_name="  José   Example ", town_city=" Åtown ", phone_number="07700 900123")
    replace_fields(db_path, candidate["id"], resident_name="JOSE\u0301\tEXAMPLE", town_city="A\u030atown", phone_number="(07700)-900123", status="in_progress")
    response = candidates(authorised_client, source)
    assert response.status_code == 200
    assert response.get_json() == {
        "request_id": source["id"], "request_updated_at": source["updated_at"],
        "candidates": [{"id": candidate["id"], "updated_at": candidate["updated_at"]}],
    }
    for value in ("José", "Example", "07700", "Åtown", "area", "resident_name", "phone_number"):
        assert value not in response.get_data(as_text=True)
    assert response.headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize("source_status,candidate_status", [
    ("open", "open"), ("open", "in_progress"), ("in_progress", "open"), ("in_progress", "in_progress"),
])
def test_both_eligible_statuses_can_match(authorised_client, requests_pair, db_path, source_status, candidate_status):
    source, candidate = requests_pair
    replace_fields(db_path, source["id"], status=source_status)
    replace_fields(db_path, candidate["id"], status=candidate_status)
    assert candidates(authorised_client, source).get_json()["candidates"] == [
        {"id": candidate["id"], "updated_at": candidate["updated_at"]}
    ]


@pytest.mark.parametrize("field,value", [
    ("resident_name", "Different Person"), ("resident_name", "Test-Resident"),
    ("resident_name", "Tést Resident"), ("phone_number", "+44 7700 900123"),
    ("phone_number", "7700900123"), ("phone_number", "07700\t900123"),
    ("phone_number", "07700.900123"), ("town_city", "Bólton"),
    ("town_city", "Other Town"), ("category", "welfare_visit"),
    ("status", "resolved"), ("status", "cancelled"),
])
def test_nonmatching_values_are_not_candidates(authorised_client, requests_pair, db_path, field, value):
    source, candidate = requests_pair
    replace_fields(db_path, candidate["id"], **{field: value})
    assert candidates(authorised_client, source).get_json()["candidates"] == []
    # Pair ordering does not change matching eligibility.
    assert candidates(authorised_client, candidate).get_json()["candidates"] == []


@pytest.mark.parametrize("field,value", [
    ("resident_name", " \t\n"), ("phone_number", " ()-- "), ("phone_number", "\t\n"),
    ("town_city", "\u00a0 \n"),
])
def test_equal_blank_legacy_fields_never_match(authorised_client, requests_pair, db_path, field, value):
    source, candidate = requests_pair
    for row in (source, candidate):
        replace_fields(db_path, row["id"], **{field: value})
    assert candidates(authorised_client, source).get_json()["candidates"] == []


def test_review_leaves_existing_bookings_and_availability_unchanged(
    app, authorised_client, requests_pair, db_path
):
    """An accepted possible match is a decision, never a booking mutation."""
    from backend.heatshield_api.db import get_db
    from backend.heatshield_api.seed import seed_cooling_centres

    with app.app_context():
        seed_cooling_centres(get_db())
    source, candidate = requests_pair
    centre = authorised_client.get("/api/centres").get_json()[0]
    booking = authorised_client.post(
        "/api/bookings", json={"request_id": source["id"], "centre_id": centre["id"]}
    )
    assert booking.status_code == 201
    before = snapshot(db_path)
    availability = authorised_client.get("/api/centres").get_json()
    response = decide(authorised_client, source, candidate)
    assert response.status_code == 201
    after = snapshot(db_path)
    for table in ("support_requests", "bookings", "cooling_centres"):
        assert after[table] == before[table]
    assert authorised_client.get("/api/centres").get_json() == availability
    assert after["audit_logs"][:-1] == before["audit_logs"]


def test_candidate_order_is_stable_and_excludes_self(authorised_client, requests_pair, valid_payload):
    source, candidate = requests_pair
    third = authorised_client.post("/api/requests", json=valid_payload).get_json()
    assert candidates(authorised_client, source).get_json()["candidates"] == [
        {"id": row["id"], "updated_at": row["updated_at"]} for row in (candidate, third)
    ]
    assert decide(authorised_client, source, candidate).status_code == 201
    assert candidates(authorised_client, source).get_json()["candidates"] == [
        {"id": third["id"], "updated_at": third["updated_at"]}
    ]


@pytest.mark.parametrize("suffix,method,permission", [
    ("", "get", "requests:read"), ("/duplicate-candidates", "get", "requests:read"),
    ("/duplicate-reviews", "get", "requests:read"), ("/duplicate-reviews", "post", "requests:write"),
])
def test_request_permissions_are_required(app, requests_pair, suffix, method, permission):
    source, candidate = requests_pair
    url = f"/api/requests/{source['id']}{suffix}"
    client = app.test_client()
    options = {"json": review_body(source, candidate)} if method == "post" else {}
    assert getattr(client, method)(url, **options).status_code == 401
    assert getattr(client, method)(url, headers={"Authorization": "Bearer invalid"}, **options).status_code == 401
    assert getattr(client, method)(url, headers=headers_for(app, ["bookings:read", "bookings:write"]), **options).status_code == 403
    wrong = "requests:write" if permission == "requests:read" else "requests:read"
    assert getattr(client, method)(url, headers=headers_for(app, [wrong]), **options).status_code == 403
    result = getattr(client, method)(url, headers=headers_for(app, [permission]), **options)
    assert result.status_code == (201 if method == "post" else 200)


@pytest.mark.parametrize("request_id", ["0", "-1", "1.0", "+1", "true", "abc", "١", "9223372036854775808", "9" * 5000])
@pytest.mark.parametrize("suffix", ["", "/duplicate-candidates", "/duplicate-reviews"])
def test_invalid_path_ids_return_json_error(authorised_client, request_id, suffix):
    response = authorised_client.get(f"/api/requests/{request_id}{suffix}")
    assert response.status_code == 400
    assert response.get_json()["error"]["code"] == "invalid_request"


@pytest.mark.parametrize("suffix", ["", "/duplicate-candidates", "/duplicate-reviews"])
def test_missing_request_is_404(authorised_client, suffix):
    response = authorised_client.get(f"/api/requests/9223372036854775807{suffix}")
    assert response.status_code == 404
    assert response.get_json()["error"]["code"] == "request_not_found"


def test_maximum_and_zero_padded_ids_are_supported(authorised_client, requests_pair, db_path):
    source, _ = requests_pair
    maximum = 9223372036854775807
    replace_fields(db_path, source["id"], id=maximum)
    response = authorised_client.get(f"/api/requests/000{maximum}")
    assert response.status_code == 200
    assert response.get_json()["id"] == maximum


@pytest.mark.parametrize("decision", ["accepted", "rejected"])
def test_decision_is_immutable_private_free_and_suppresses_both_pair_orders(
    app, authorised_client, requests_pair, db_path, decision
):
    source, candidate = requests_pair
    before = snapshot(db_path)
    client = app.test_client()
    response = client.post(
        f"/api/requests/{source['id']}/duplicate-reviews", json=review_body(source, candidate, decision),
        headers=headers_for(app, ["requests:write"]),
    )
    assert response.status_code == 201
    saved = response.get_json()
    after = snapshot(db_path)
    assert saved == after["duplicate_reviews"][0]
    assert saved["staff_user_id"] == "duplicate-reviewer"
    assert saved["request_id_low"] == source["id"]
    assert saved["request_id_high"] == candidate["id"]
    assert saved["version_low"] == source["updated_at"]
    assert saved["version_high"] == candidate["updated_at"]
    assert saved["decision"] == decision
    assert datetime.fromisoformat(saved["created_at"]).utcoffset() == timedelta(0)
    for table in ("support_requests", "bookings", "cooling_centres"):
        assert after[table] == before[table]
    assert len(after["audit_logs"]) == len(before["audit_logs"]) + 1
    audit = after["audit_logs"][-1]
    assert (audit["action"], audit["entity_type"], audit["entity_id"], audit["staff_user_id"]) == (
        "duplicate.reviewed", "duplicate_review", saved["id"], "duplicate-reviewer"
    )
    assert audit["before_json"] is None
    assert json.loads(audit["after_json"]) == {
        "request_id_low": source["id"], "request_id_high": candidate["id"], "decision": decision,
    }
    assert all(value not in json.dumps(after["audit_logs"]) for value in (source["resident_name"], source["phone_number"], source["town_city"], source["area"]))
    for first, second in ((source, candidate), (candidate, source)):
        assert candidates(authorised_client, first).get_json()["candidates"] == []
        retry = decide(authorised_client, first, second, decision)
        assert retry.status_code == 200
        assert retry.get_json() == saved
        history = authorised_client.get(f"/api/requests/{first['id']}/duplicate-reviews").get_json()
        assert history == {"request_id": first["id"], "request_updated_at": first["updated_at"], "reviews": [{**saved, "is_current": True}]}
    assert snapshot(db_path) == after


def test_reversed_ids_keep_corresponding_versions_together(authorised_client, requests_pair, db_path):
    low, high = requests_pair
    low["updated_at"] = "2026-11-22T09:00:00Z"
    high["updated_at"] = "2026-11-22T11:00:00.123000+01:00"
    for row in (low, high):
        replace_fields(db_path, row["id"], updated_at=row["updated_at"])
    response = decide(authorised_client, high, low)
    assert response.status_code == 201
    saved = response.get_json()
    assert (saved["request_id_low"], saved["version_low"]) == (low["id"], low["updated_at"])
    assert (saved["request_id_high"], saved["version_high"]) == (high["id"], high["updated_at"])


@pytest.mark.parametrize("first_decision", ["accepted", "rejected"])
def test_opposite_decision_for_same_versions_conflicts(authorised_client, requests_pair, db_path, first_decision):
    source, candidate = requests_pair
    assert decide(authorised_client, source, candidate, first_decision).status_code == 201
    before = snapshot(db_path)
    opposite = "rejected" if first_decision == "accepted" else "accepted"
    response = decide(authorised_client, candidate, source, opposite)
    assert response.status_code == 409
    assert response.get_json()["error"]["code"] == "duplicate_review_conflict"
    assert snapshot(db_path) == before


@pytest.mark.parametrize("changed_side", [0, 1])
@pytest.mark.parametrize("decision", ["accepted", "rejected"])
def test_unreviewed_stale_versions_reject_both_decisions(authorised_client, requests_pair, db_path, changed_side, decision):
    source, candidate = requests_pair
    changed = requests_pair[changed_side]
    assert authorised_client.patch(f"/api/requests/{changed['id']}", json={"priority": "urgent"}).status_code == 200
    before = snapshot(db_path)
    response = decide(authorised_client, source, candidate, decision)
    assert response.status_code == 409
    assert response.get_json()["error"]["code"] == "stale_review"
    assert snapshot(db_path) == before


def test_versions_are_opaque_and_must_match_exactly(authorised_client, requests_pair, db_path):
    source, candidate = requests_pair
    same_instant = source["updated_at"].replace("Z", "+00:00")
    before = snapshot(db_path)
    response = decide(authorised_client, source, candidate, expected_request_updated_at=same_instant)
    assert response.status_code == 409
    assert response.get_json()["error"]["code"] == "stale_review"
    assert snapshot(db_path) == before


@pytest.mark.parametrize("field,value", [("priority", "urgent"), ("area", "New area")])
def test_genuine_change_requeues_and_preserves_historical_retries(authorised_client, requests_pair, db_path, field, value):
    source, candidate = requests_pair
    saved = decide(authorised_client, source, candidate).get_json()
    changed = authorised_client.patch(f"/api/requests/{candidate['id']}", json={field: value}).get_json()
    assert changed["updated_at"] != candidate["updated_at"]
    assert candidates(authorised_client, source).get_json()["candidates"] == [{"id": changed["id"], "updated_at": changed["updated_at"]}]
    before = snapshot(db_path)
    retry = decide(authorised_client, candidate, source)
    assert retry.status_code == 200 and retry.get_json() == saved
    assert snapshot(db_path) == before
    conflict = decide(authorised_client, source, candidate, "rejected")
    assert conflict.status_code == 409
    assert conflict.get_json()["error"]["code"] == "duplicate_review_conflict"
    assert snapshot(db_path) == before
    history = authorised_client.get(f"/api/requests/{source['id']}/duplicate-reviews").get_json()
    assert history["reviews"] == [{**saved, "is_current": False}]
    reviewed = decide(authorised_client, changed, source, "rejected")
    assert reviewed.status_code == 201
    assert candidates(authorised_client, source).get_json()["candidates"] == []
    history = authorised_client.get(f"/api/requests/{source['id']}/duplicate-reviews").get_json()
    assert [row["is_current"] for row in history["reviews"]] == [False, True]


def test_noop_and_rejected_changes_do_not_requeue(authorised_client, requests_pair, db_path):
    source, candidate = requests_pair
    assert decide(authorised_client, source, candidate).status_code == 201
    before = snapshot(db_path)
    unchanged = authorised_client.patch(f"/api/requests/{source['id']}", json={"priority": source["priority"]})
    assert unchanged.status_code == 200 and unchanged.get_json()["updated_at"] == source["updated_at"]
    assert authorised_client.patch(f"/api/requests/{candidate['id']}", json={"priority": "invalid"}).status_code == 400
    assert candidates(authorised_client, source).get_json()["candidates"] == []
    assert snapshot(db_path) == before


@pytest.mark.parametrize("field,value", [("resident_name", "Different Name"), ("status", "resolved"), ("category", "welfare_visit")])
@pytest.mark.parametrize("decision", ["accepted", "rejected"])
def test_changed_pair_must_still_be_eligible(authorised_client, requests_pair, db_path, field, value, decision):
    source, candidate = requests_pair
    original = decide(authorised_client, source, candidate, decision).get_json()
    changed = authorised_client.patch(f"/api/requests/{candidate['id']}", json={field: value}).get_json()
    before = snapshot(db_path)
    assert candidates(authorised_client, source).get_json()["candidates"] == []
    response = decide(authorised_client, source, changed)
    assert response.status_code == 409
    assert response.get_json()["error"]["code"] == "not_duplicate_candidate"
    assert snapshot(db_path) == before
    retry = decide(authorised_client, candidate, source, decision)
    assert retry.status_code == 200 and retry.get_json() == original
    assert snapshot(db_path) == before
    opposite = "rejected" if decision == "accepted" else "accepted"
    conflict = decide(authorised_client, source, candidate, opposite)
    assert conflict.status_code == 409
    assert conflict.get_json()["error"]["code"] == "duplicate_review_conflict"
    assert snapshot(db_path) == before


@pytest.mark.parametrize("changes", [
    {"candidate_request_id": True}, {"candidate_request_id": "2"}, {"candidate_request_id": 0},
    {"candidate_request_id": -1}, {"candidate_request_id": 1.5}, {"candidate_request_id": 9223372036854775808},
    {"decision": "accept"}, {"decision": None}, {"decision": True},
    {"expected_request_updated_at": None}, {"expected_candidate_updated_at": 1},
    {"expected_request_updated_at": ""}, {"expected_candidate_updated_at": " "},
    {"staff_user_id": "forged"}, {"extra": "ignored?"},
])
def test_invalid_review_payload_does_not_write(authorised_client, requests_pair, db_path, changes):
    source, candidate = requests_pair
    before = snapshot(db_path)
    response = decide(authorised_client, source, candidate, **changes)
    assert response.status_code == 400
    assert response.get_json()["error"]["code"] == "invalid_request"
    assert snapshot(db_path) == before


@pytest.mark.parametrize("body", [None, [], "text", {}, {"candidate_request_id": 2}, False])
def test_missing_or_nonobject_review_body_is_rejected(authorised_client, requests_pair, db_path, body):
    source, _ = requests_pair
    before = snapshot(db_path)
    response = authorised_client.post(f"/api/requests/{source['id']}/duplicate-reviews", json=body)
    assert response.status_code == 400
    assert response.get_json()["error"]["code"] == "invalid_request"
    assert snapshot(db_path) == before


def test_malformed_json_self_match_and_missing_reference_are_rejected(authorised_client, requests_pair, db_path):
    source, candidate = requests_pair
    before = snapshot(db_path)
    malformed = authorised_client.post(f"/api/requests/{source['id']}/duplicate-reviews", data="{", content_type="application/json")
    assert malformed.status_code == 400
    assert decide(authorised_client, source, source).status_code == 400
    absent = decide(authorised_client, source, candidate, candidate_request_id=9223372036854775807)
    assert absent.status_code == 404 and absent.get_json()["error"]["code"] == "request_not_found"
    missing_source = authorised_client.post(
        "/api/requests/9223372036854775807/duplicate-reviews", json=review_body(source, candidate)
    )
    assert missing_source.status_code == 404
    invalid_source = authorised_client.post(
        "/api/requests/" + "9" * 5000 + "/duplicate-reviews", json=review_body(source, candidate)
    )
    assert invalid_source.status_code == 400
    assert snapshot(db_path) == before


def test_sqlite_audit_failure_rolls_back_inserted_review(authorised_client, requests_pair, db_path):
    source, candidate = requests_pair
    with closing(sqlite3.connect(db_path)) as db:
        db.executescript("""
            CREATE TRIGGER reject_duplicate_audit BEFORE INSERT ON audit_logs
            WHEN NEW.action = 'duplicate.reviewed'
            BEGIN SELECT RAISE(ABORT, 'duplicate audit failure'); END;
        """)
    before = snapshot(db_path)
    with pytest.raises(sqlite3.IntegrityError, match="duplicate audit failure"):
        decide(authorised_client, source, candidate)
    assert snapshot(db_path) == before
    assert candidates(authorised_client, source).get_json()["candidates"] == [{"id": candidate["id"], "updated_at": candidate["updated_at"]}]


def test_rolled_back_request_edit_does_not_requeue(authorised_client, requests_pair, db_path):
    source, candidate = requests_pair
    assert decide(authorised_client, source, candidate).status_code == 201
    with closing(sqlite3.connect(db_path)) as db:
        db.executescript("""
            CREATE TRIGGER reject_request_update_audit BEFORE INSERT ON audit_logs
            WHEN NEW.action = 'request.updated'
            BEGIN SELECT RAISE(ABORT, 'request audit failure'); END;
        """)
    before = snapshot(db_path)
    with pytest.raises(sqlite3.IntegrityError, match="request audit failure"):
        authorised_client.patch(f"/api/requests/{candidate['id']}", json={"priority": "urgent"})
    assert snapshot(db_path) == before
    assert candidates(authorised_client, source).get_json()["candidates"] == []
