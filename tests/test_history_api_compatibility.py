"""Preserve staff workflows while history protection changes at connection setup.

These tests use the real Flask APIs and their unmodified connection configuration.
Independent SQLite reads verify persisted records. The only additional triggers
inject audit-write failures; they are not proposed immutable-history guards.
"""

import sqlite3
from contextlib import closing

import pytest
from sqlalchemy.exc import IntegrityError

from db_helpers import database_state
from test_duplicate_reviews import decide
# Explicit re-export keeps the shared fixture visible to pytest discovery.
from test_duplicate_reviews import requests_pair as requests_pair


def test_history_protection_preserves_duplicate_retries_and_new_version_decisions(
    authorised_client, requests_pair, db_path,
):
    source, candidate = requests_pair
    before = database_state(db_path)

    created = decide(authorised_client, source, candidate)
    assert created.status_code == 201
    original = created.get_json()
    first_saved = database_state(db_path)
    assert first_saved["duplicate_reviews"] == [original]
    assert len(first_saved["audit_logs"]) == len(before["audit_logs"]) + 1
    first_event = first_saved["audit_logs"][-1]
    assert (first_event["action"], first_event["entity_type"], first_event["entity_id"]) == (
        "duplicate.reviewed", "duplicate_review", original["id"],
    )
    for table in ("support_requests", "bookings", "cooling_centres"):
        assert first_saved[table] == before[table]

    for first, second in ((source, candidate), (candidate, source)):
        retry = decide(authorised_client, first, second)
        assert retry.status_code == 200
        assert retry.get_json() == original
        assert database_state(db_path) == first_saved
    conflict = decide(authorised_client, candidate, source, "rejected")
    assert conflict.status_code == 409
    assert conflict.get_json()["error"]["code"] == "duplicate_review_conflict"
    assert database_state(db_path) == first_saved

    changed = authorised_client.patch(
        f"/api/requests/{candidate['id']}", json={"priority": "urgent"},
    )
    assert changed.status_code == 200
    current_candidate = changed.get_json()
    assert current_candidate["updated_at"] != candidate["updated_at"]
    after_edit = database_state(db_path)
    assert after_edit["duplicate_reviews"] == [original]
    assert after_edit["audit_logs"][:len(first_saved["audit_logs"])] == first_saved["audit_logs"]

    historical_retry = decide(authorised_client, candidate, source)
    assert historical_retry.status_code == 200
    assert historical_retry.get_json() == original
    assert database_state(db_path) == after_edit
    newer = decide(authorised_client, source, current_candidate, "rejected")
    assert newer.status_code == 201
    latest = newer.get_json()
    assert latest["id"] != original["id"]
    assert latest["version_high"] == current_candidate["updated_at"]
    assert latest["decision"] == "rejected"

    final = database_state(db_path)
    assert final["duplicate_reviews"] == [original, latest]
    assert final["audit_logs"][:-1] == after_edit["audit_logs"]
    assert (final["audit_logs"][-1]["action"], final["audit_logs"][-1]["entity_id"]) == (
        "duplicate.reviewed", latest["id"],
    )
    assert sum(event["action"] == "duplicate.reviewed" for event in final["audit_logs"]) == 2
    for table in ("support_requests", "bookings", "cooling_centres"):
        assert final[table] == after_edit[table]


def test_failed_review_audit_rolls_back_new_review_and_preserves_existing_history(
    authorised_client, requests_pair, valid_payload, db_path,
):
    source, candidate = requests_pair
    first = decide(authorised_client, source, candidate)
    assert first.status_code == 201
    third_response = authorised_client.post(
        "/api/requests", json={**valid_payload, "area": "Fictional Third Ward"},
    )
    assert third_response.status_code == 201
    third = third_response.get_json()

    # The failure is reached only after the new review exists in the caller's
    # transaction. A trigger error must undo it without touching older history.
    with closing(sqlite3.connect(db_path)) as connection:
        connection.execute(
            "CREATE TRIGGER fail_history_review_audit BEFORE INSERT ON audit_logs "
            "WHEN NEW.action = 'duplicate.reviewed' AND EXISTS "
            "(SELECT 1 FROM duplicate_reviews WHERE id = NEW.entity_id) "
            "BEGIN SELECT RAISE(ABORT, 'fictional history review audit failure'); END"
        )
    before = database_state(db_path)
    assert before["duplicate_reviews"] == [first.get_json()]
    assert any(event["action"] == "duplicate.reviewed" for event in before["audit_logs"])

    with pytest.raises(IntegrityError, match="fictional history review audit failure"):
        decide(authorised_client, source, third)

    assert database_state(db_path) == before


def test_failed_later_request_audit_rolls_back_update_and_earlier_audit_event(
    authorised_client, requests_pair, db_path,
):
    source, candidate = requests_pair
    saved_review = decide(authorised_client, source, candidate)
    assert saved_review.status_code == 201
    before = database_state(db_path)
    assert not any(event["action"] == "request.status_changed" for event in before["audit_logs"])

    # Reject the second event only after the first event has been inserted.
    # This distinguishes caller-owned transaction rollback from statement ABORT.
    with closing(sqlite3.connect(db_path)) as connection:
        connection.execute(
            "CREATE TRIGGER fail_history_later_request_audit BEFORE INSERT ON audit_logs "
            "WHEN NEW.action = 'request.updated' AND EXISTS "
            "(SELECT 1 FROM audit_logs WHERE action = 'request.status_changed' "
            "AND entity_id = NEW.entity_id) "
            "BEGIN SELECT RAISE(ABORT, 'fictional history later audit failure'); END"
        )

    with pytest.raises(IntegrityError, match="fictional history later audit failure"):
        authorised_client.patch(
            f"/api/requests/{source['id']}",
            json={"status": "in_progress", "priority": "urgent", "area": "Fictional Updated Ward"},
        )

    assert database_state(db_path) == before
    retry = decide(authorised_client, candidate, source)
    assert retry.status_code == 200
    assert retry.get_json() == saved_review.get_json()
    assert database_state(db_path) == before
