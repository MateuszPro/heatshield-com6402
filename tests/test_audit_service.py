# This file tests the shared HeatShield audit service.
# It checks the audit records used by bookings, requests, centres and AI decisions.
# It verifies that staff identity comes from an authenticated JWT.
# It rejects private information and incorrect audit values.
# It checks that audit records use the caller's SQLite transaction.
# It also checks that failed audits do not leave business changes behind.
# Every test uses a temporary database and fictional data.

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from sqlalchemy.exc import IntegrityError

from backend.heatshield_api.auth import require_permission
from backend.heatshield_api.db import get_session, transaction
from backend.heatshield_api.models import CoolingCentre
from backend.heatshield_api.services.audit_service import record_audit_event


CREATED = {
    "action": "booking.created",
    "entity_type": "booking",
    "entity_id": 1,
    "before": None,
    "after": {
        "request_id": 2,
        "centre_id": 3,
        "status": "active",
        "needs_reassignment": False,
    },
}

CANCELLED = {
    "action": "booking.cancelled",
    "entity_type": "booking",
    "entity_id": 1,
    "before": {"status": "active"},
    "after": {"status": "cancelled"},
}

CLOSED = {
    "action": "centre.closed",
    "entity_type": "cooling_centre",
    "entity_id": 1,
    "before": {"is_open": True},
    "after": {"is_open": False},
}


REASSIGNMENT_REQUIRED = {
    "action": "booking.reassignment_required",
    "entity_type": "booking",
    "entity_id": 1,
    "before": {"centre_id": 2, "needs_reassignment": False},
    "after": {"centre_id": 2, "needs_reassignment": True},
}

REASSIGNMENT_CLEARED = {
    **REASSIGNMENT_REQUIRED,
    "action": "booking.reassignment_cleared",
    "before": {"centre_id": 2, "needs_reassignment": True},
    "after": {"centre_id": 2, "needs_reassignment": False},
}


DUPLICATE_REVIEWED = {
    "action": "duplicate.reviewed",
    "entity_type": "duplicate_review",
    "entity_id": 1,
    "before": None,
    "after": {"request_id_low": 2, "request_id_high": 3, "decision": "accepted"},
}


REQUEST_DELETED = {
    "action": "request.deleted",
    "entity_type": "support_request",
    "entity_id": 1,
    "before": {"deleted_at": None},
    "after": {"deleted_at": "2026-11-23T12:00:00.123Z"},
}


@pytest.fixture
def as_staff(app, auth_headers):
    """Run a function through the real JWT permission decorator."""

    def call(operation, *, headers=None, body=None):
        options = {
            "method": "POST",
            "headers": auth_headers if headers is None else headers,
        }
        if body is not None:
            options["json"] = body

        # This creates a test request, not an application endpoint.
        with app.test_request_context("/api/bookings", **options):
            @require_permission("bookings:write")
            def protected_operation():
                return operation()

            return protected_operation()

    return call


def audit_rows(db_path):
    """Read committed audit records using a separate SQLite connection."""

    with closing(sqlite3.connect(db_path)) as connection:
        connection.row_factory = sqlite3.Row
        return [
            dict(row)
            for row in connection.execute(
                "SELECT * FROM audit_logs ORDER BY id"
            ).fetchall()
        ]


def save_event(as_staff, *, headers=None, body=None, **event):
    """Save an audit event inside a caller-owned transaction."""

    def operation():
        db = get_session()
        with transaction(db, write=True):
            return record_audit_event(db, **event)

    return as_staff(operation, headers=headers, body=body)


def viewer_headers(app):
    """Create a valid token without the required write permission."""

    now = datetime.now(timezone.utc)
    token = jwt.encode(
        {
            "sub": "test-viewer-2",
            "iss": app.config["API_JWT_ISSUER"],
            "aud": app.config["API_JWT_AUDIENCE"],
            "iat": now,
            "exp": now + timedelta(minutes=5),
            "permissions": ["bookings:read"],
        },
        app.config["API_JWT_SECRET"],
        algorithm="HS256",
    )
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.parametrize(
    "event",
    [
        pytest.param(CREATED, id="booking-created"),
        pytest.param(CANCELLED, id="booking-cancelled"),
        pytest.param(REASSIGNMENT_REQUIRED, id="booking-reassignment-required"),
        pytest.param(REASSIGNMENT_CLEARED, id="booking-reassignment-cleared"),
        pytest.param(DUPLICATE_REVIEWED, id="duplicate-reviewed"),
        pytest.param(REQUEST_DELETED, id="request-deleted"),
        pytest.param(
            {
                "action": "booking.reassigned",
                "entity_type": "booking",
                "entity_id": 1,
                "before": {"centre_id": 2, "needs_reassignment": True},
                "after": {"centre_id": 3, "needs_reassignment": False},
            },
            id="booking-reassigned",
        ),
        pytest.param(CLOSED, id="centre-closed"),
        pytest.param(
            {
                "action": "request.status_changed",
                "entity_type": "support_request",
                "entity_id": 2,
                "before": {"status": "open"},
                "after": {"status": "in_progress"},
            },
            id="request-status-changed",
        ),
        pytest.param(
            {
                "action": "request.updated",
                "entity_type": "support_request",
                "entity_id": 2,
                "before": None,
                "after": {"changed_fields": ["phone_number", "resident_name"]},
            },
            id="private-request-fields-changed",
        ),
        pytest.param(
            {
                "action": "suggestion.approved",
                "entity_type": "ai_suggestion",
                "entity_id": 4,
                "before": {"status": "pending"},
                "after": {"status": "approved", "booking_id": 1},
            },
            id="suggestion-approved",
        ),
        pytest.param(
            {
                "action": "suggestion.rejected",
                "entity_type": "ai_suggestion",
                "entity_id": 4,
                "before": {"status": "pending"},
                "after": {"status": "rejected"},
            },
            id="suggestion-rejected",
        ),
        pytest.param(
            {
                "action": "suggestion.edited",
                "entity_type": "ai_suggestion",
                "entity_id": 4,
                "before": {"status": "pending", "category": "welfare_visit"},
                "after": {"status": "pending", "category": "cooling_space"},
            },
            id="suggestion-edited",
        ),
    ],
)
def test_all_supported_events_save_approved_values(as_staff, db_path, event):
    """Check that each team feature can use the same audit function."""

    audit_id = save_event(as_staff, **event)
    row = audit_rows(db_path)[0]

    assert row["id"] == audit_id
    assert row["action"] == event["action"]
    assert row["entity_type"] == event["entity_type"]
    assert row["entity_id"] == event["entity_id"]
    assert row["staff_user_id"] == "test-staff-1"
    assert json.loads(row["after_json"]) == event["after"]
    assert (
        json.loads(row["before_json"])
        if row["before_json"] is not None
        else None
    ) == event["before"]

    # The service must generate a real timezone-aware UTC timestamp.
    assert row["created_at"].endswith("Z")
    assert datetime.fromisoformat(
        row["created_at"].replace("Z", "+00:00")
    ).utcoffset() == timedelta(0)


def test_staff_id_comes_from_jwt_not_request_json(as_staff, db_path):
    """Ignore any staff identity claimed in the request body."""

    save_event(
        as_staff,
        body={"staff_user_id": "forged-staff", "staff_id": "another-user"},
        **CANCELLED,
    )

    assert audit_rows(db_path)[0]["staff_user_id"] == "test-staff-1"


def test_duplicate_rejection_is_an_audited_review_decision(as_staff, db_path):
    """An immutable rejected decision is still a successful review operation."""
    event = {**DUPLICATE_REVIEWED, "after": {
        **DUPLICATE_REVIEWED["after"], "decision": "rejected"
    }}
    save_event(as_staff, **event)
    assert json.loads(audit_rows(db_path)[0]["after_json"]) == event["after"]


@pytest.mark.parametrize("after", [
    {"request_id_low": 2, "request_id_high": 3, "decision": "invalid"},
    {"request_id_low": 2, "request_id_high": 2, "decision": "accepted"},
    {"request_id_low": 3, "request_id_high": 2, "decision": "accepted"},
    {"request_id_low": True, "request_id_high": 3, "decision": "accepted"},
    {"request_id_low": 2, "request_id_high": 3, "decision": True},
    {"request_id_low": 2, "decision": "accepted"},
    {**DUPLICATE_REVIEWED["after"], "resident_name": "Private Resident"},
    {**DUPLICATE_REVIEWED["after"], "version_low": "submitted opaque value"},
])
def test_duplicate_audit_only_accepts_canonical_ids_and_decision(as_staff, db_path, after):
    """Reject private values, versions and inconsistent identifiers."""
    with pytest.raises(ValueError):
        save_event(as_staff, **{**DUPLICATE_REVIEWED, "after": after})
    assert audit_rows(db_path) == []


def test_duplicate_review_creation_audit_has_no_before_state(as_staff, db_path):
    with pytest.raises(ValueError):
        save_event(as_staff, **{
            **DUPLICATE_REVIEWED,
            "before": {"request_id_low": 2, "request_id_high": 3, "decision": "rejected"},
        })
    assert audit_rows(db_path) == []


@pytest.mark.parametrize("timestamp", [
    pytest.param("Fictional Resident", id="resident-name"),
    pytest.param("07700 900123", id="telephone-number"),
    pytest.param("Fictional private support details", id="description"),
    pytest.param("2026-11-23T12:00:00.123+00:00", id="explicit-zero-offset"),
    pytest.param("2026-11-23T13:00:00.123+01:00", id="nonzero-offset"),
    pytest.param("2026-11-23T12:00:00.123", id="naive-time"),
    pytest.param("2026-11-23 12:00:00.123Z", id="space-separator"),
    pytest.param("2026-11-23T12:00:00Z", id="missing-milliseconds"),
    pytest.param("2026-11-23T12:00:00.123456Z", id="microsecond-precision"),
    pytest.param("2026-11-23T25:00:00.123Z", id="invalid-hour"),
    pytest.param(True, id="boolean"),
    pytest.param(123, id="number"),
    pytest.param({"resident_name": "Fictional Resident"}, id="nested-private-value"),
    pytest.param(None, id="null-deletion-time"),
])
def test_deletion_audit_rejects_private_or_noncanonical_timestamps(as_staff, db_path, timestamp):
    """Only the canonical UTC millisecond timestamp may enter deletion history."""
    with pytest.raises(ValueError):
        save_event(as_staff, **{**REQUEST_DELETED, "after": {"deleted_at": timestamp}})
    assert audit_rows(db_path) == []


@pytest.mark.parametrize("changes", [
    pytest.param({"before": None}, id="missing-before-state"),
    pytest.param({"after": None}, id="missing-after-state"),
    pytest.param({"before": {"deleted_at": "2026-11-23T11:00:00.000Z"}},
                 id="already-deleted-before-state"),
])
def test_deletion_audit_requires_an_undeleted_to_deleted_transition(as_staff, db_path, changes):
    with pytest.raises(ValueError):
        save_event(as_staff, **{**REQUEST_DELETED, **changes})
    assert audit_rows(db_path) == []


@pytest.mark.parametrize("state", ["before", "after"])
@pytest.mark.parametrize("field,value", [
    ("resident_name", "Fictional Resident"),
    ("phone_number", "07700 900123"),
    ("description", "Fictional private support details"),
])
def test_deletion_audit_rejects_extra_private_fields(as_staff, db_path, state, field, value):
    event = {**REQUEST_DELETED, state: {**REQUEST_DELETED[state], field: value}}
    with pytest.raises(ValueError, match="unapproved field"):
        save_event(as_staff, **event)
    assert audit_rows(db_path) == []


@pytest.mark.parametrize(
    "before, after",
    [
        ({"centre_id": 2, "needs_reassignment": False},
         {"centre_id": 3, "needs_reassignment": True}),
        ({"needs_reassignment": False}, {"needs_reassignment": True}),
        ({"needs_reassignment": False}, {"centre_id": 2, "needs_reassignment": True}),
        ({"centre_id": 2, "needs_reassignment": False}, {"needs_reassignment": True}),
        ({"centre_id": 2}, {"centre_id": 2, "needs_reassignment": True}),
        ({"centre_id": 2, "needs_reassignment": False}, {"centre_id": 2}),
        ({"centre_id": 2, "needs_reassignment": True},
         {"centre_id": 2, "needs_reassignment": False}),
        ({"centre_id": 2, "needs_reassignment": True},
         {"centre_id": 2, "needs_reassignment": True}),
        ({"centre_id": 2, "needs_reassignment": 0},
         {"centre_id": 2, "needs_reassignment": True}),
        ({"centre_id": 2, "needs_reassignment": False},
         {"centre_id": 2, "needs_reassignment": 1}),
    ],
)
def test_reassignment_required_event_needs_a_real_flag_change(
    as_staff, db_path, before, after
):
    """Only audit a false-to-true flag change at the same centre."""
    with pytest.raises(ValueError):
        save_event(as_staff, **{**REASSIGNMENT_REQUIRED, "before": before, "after": after})
    assert audit_rows(db_path) == []


@pytest.mark.parametrize("side,state", [
    ("before", None),
    ("before", {"centre_id": 2}),
    ("after", {"needs_reassignment": False}),
    ("after", {"centre_id": 3, "needs_reassignment": False}),
    ("before", {"centre_id": 2, "needs_reassignment": False}),
    ("after", {"centre_id": 2, "needs_reassignment": True}),
    ("after", {"centre_id": 2, "needs_reassignment": 0}),
    ("after", {"centre_id": 2, "needs_reassignment": False, "resident_name": "Private"}),
])
def test_clearing_reassignment_requires_a_true_to_false_transition_at_the_same_centre(
    as_staff, db_path, side, state
):
    with pytest.raises(ValueError):
        save_event(as_staff, **{**REASSIGNMENT_CLEARED, side: state})
    assert audit_rows(db_path) == []


@pytest.mark.parametrize(
    "headers, status, code",
    [
        pytest.param({}, 401, "unauthenticated", id="no-token"),
        pytest.param(
            {"Authorization": "Bearer invalid"},
            401, "unauthenticated", id="invalid-token"
        ),
    ],
)
def test_unauthenticated_users_cannot_write_audit(
    as_staff, db_path, headers, status, code
):
    """Reject audit operations before entering the service."""

    result = save_event(as_staff, headers=headers, **CREATED)

    assert result[1] == status
    assert result[0].get_json()["error"]["code"] == code
    assert audit_rows(db_path) == []


def test_read_only_staff_cannot_write_audit(app, as_staff, db_path):
    """Check permissions using a correctly signed read-only JWT."""

    result = save_event(
        as_staff, headers=viewer_headers(app), **CREATED
    )

    assert result[1] == 403
    assert result[0].get_json()["error"]["code"] == "forbidden"
    assert audit_rows(db_path) == []


def test_service_rejects_calls_outside_a_request(app):
    """An application context alone is not proof of staff identity."""

    with app.app_context():
        db = get_session()
        db.connection(execution_options={"heatshield_write": True})
        with pytest.raises(PermissionError):
            record_audit_event(db, **CREATED)
        db.rollback()


def test_service_rejects_unverified_staff(app, db_path):
    """Do not accept a request that bypasses authentication."""

    with app.test_request_context("/api/bookings"):
        db = get_session()
        db.connection(execution_options={"heatshield_write": True})
        with pytest.raises(PermissionError):
            record_audit_event(db, **CREATED)
        db.rollback()

    assert audit_rows(db_path) == []


@pytest.mark.parametrize(
    "event",
    [
        pytest.param({**CANCELLED, "action": "not.real"}, id="unknown-action"),
        pytest.param({**CANCELLED, "entity_type": "support_request"}, id="wrong-type"),
        pytest.param({**CREATED, "entity_id": True}, id="boolean-id"),
        pytest.param({**CREATED, "entity_id": 0}, id="zero-id"),
        pytest.param({**CREATED, "entity_id": "1"}, id="string-id"),
        pytest.param({**CREATED, "entity_id": 9223372036854775808}, id="oversized-id"),
        pytest.param({**CANCELLED, "before": None}, id="missing-before"),
        pytest.param({**CREATED, "before": {"status": "active"}}, id="create-with-before"),
        pytest.param({**CANCELLED, "after": None}, id="missing-after"),
        pytest.param({**CANCELLED, "after": {"status": "active"}}, id="no-change"),
    ],
)
def test_invalid_event_is_rejected_without_a_record(
    as_staff, db_path, event
):
    """Reject invalid events without saving partial audit history."""

    with pytest.raises(ValueError):
        save_event(as_staff, **event)

    assert audit_rows(db_path) == []


@pytest.mark.parametrize(
    "invalid_after",
    [
        pytest.param({"status": "unknown"}, id="unknown-status"),
        pytest.param({"status": 3}, id="non-text-status"),
        pytest.param({"status": "cancelled", "resident_name": "Private"}, id="name"),
        pytest.param({"status": "cancelled", "phone_number": "07700 900123"}, id="phone"),
        pytest.param({"status": "cancelled", "token": "private-token"}, id="token"),
        pytest.param({"status": "cancelled", "staff_id": "forged"}, id="staff-id"),
        pytest.param({"status": "cancelled", "description": "Private notes"}, id="notes"),
        pytest.param({"status": "cancelled", "extra": {"phone_number": "private"}}, id="nested-data"),
    ],
)
def test_personal_or_invalid_values_are_not_recorded(
    as_staff, db_path, invalid_after
):
    """Reject unknown values instead of storing entire request bodies."""

    with pytest.raises(ValueError):
        save_event(as_staff, **{**CANCELLED, "after": invalid_after})

    assert audit_rows(db_path) == []


@pytest.mark.parametrize(
    "invalid_after",
    [
        pytest.param({"changed_fields": ["password"]}, id="unapproved-field"),
        pytest.param({"changed_fields": ["phone_number", "phone_number"]}, id="duplicate-fields"),
        pytest.param({"changed_fields": "phone_number"}, id="not-a-list"),
        pytest.param({"changed_fields": []}, id="empty-list"),
        pytest.param({"changed_fields": ["phone_number"], "resident_name": "Private"}, id="mixed-private-value"),
    ],
)
def test_request_updates_cannot_store_private_values(
    as_staff, db_path, invalid_after
):
    """Store only approved field names for private request changes."""

    event = {
        "action": "request.updated",
        "entity_type": "support_request",
        "entity_id": 1,
        "before": None,
        "after": invalid_after,
    }

    with pytest.raises(ValueError):
        save_event(as_staff, **event)

    assert audit_rows(db_path) == []


def test_audit_requires_a_caller_owned_transaction(as_staff, db_path):
    """The audit service must not start transactions itself."""

    def operation():
        return record_audit_event(get_session(), **CREATED)

    with pytest.raises(RuntimeError, match="active database transaction"):
        as_staff(operation)

    assert audit_rows(db_path) == []


def test_audit_service_never_commits_a_transaction(as_staff, db_path):
    """Uncommitted events must not be visible to another connection."""

    def operation():
        db = get_session()
        db.connection(execution_options={"heatshield_write": True})
        record_audit_event(db, **CREATED)
        assert db.in_transaction() is True
        assert audit_rows(db_path) == []
        db.rollback()

    as_staff(operation)
    assert audit_rows(db_path) == []


def test_audit_and_centre_change_commit_together(as_staff, db_path):
    """A successful change and its audit should both be saved."""

    with closing(sqlite3.connect(db_path)) as connection:
        connection.execute(
            "INSERT INTO cooling_centres (id, name, capacity) VALUES (1, 'Test Centre', 4)"
        )
        connection.commit()

    def operation():
        db = get_session()
        db.connection(execution_options={"heatshield_write": True})
        try:
            db.get(CoolingCentre, 1).is_open = False
            db.flush()
            record_audit_event(db, **CLOSED)
            db.commit()
        except Exception:
            db.rollback()
            raise

    as_staff(operation)

    with closing(sqlite3.connect(db_path)) as connection:
        state = connection.execute(
            "SELECT is_open FROM cooling_centres WHERE id = 1"
        ).fetchone()[0]

    assert state == 0
    assert audit_rows(db_path)[0]["action"] == "centre.closed"


def test_failed_audit_can_roll_back_the_business_change(as_staff, db_path):
    """An audit insertion failure must not leave a business change saved."""

    with closing(sqlite3.connect(db_path)) as connection:
        connection.execute(
            "INSERT INTO cooling_centres (id, name, capacity) VALUES (1, 'Test Centre', 4)"
        )
        connection.execute(
            """
            CREATE TRIGGER test_reject_audit
            BEFORE INSERT ON audit_logs
            BEGIN
                SELECT RAISE(ABORT, 'simulated audit failure');
            END
            """
        )
        connection.commit()

    def operation():
        db = get_session()
        db.connection(execution_options={"heatshield_write": True})
        db.get(CoolingCentre, 1).is_open = False
        db.flush()

        with pytest.raises(IntegrityError, match="simulated audit failure"):
            record_audit_event(db, **CLOSED)

        # SQLAlchemy rolls back a failed flush and leaves the caller responsible
        # for clearing the inactive session transaction. Nothing is committed.
        assert db.in_transaction() is True
        assert db.is_active is False
        db.rollback()

    as_staff(operation)

    with closing(sqlite3.connect(db_path)) as connection:
        state = connection.execute(
            "SELECT is_open FROM cooling_centres WHERE id = 1"
        ).fetchone()[0]

    assert state == 1
    assert audit_rows(db_path) == []


@pytest.mark.parametrize(
    "event",
    [
        pytest.param(
            {**CREATED, "after": {**CREATED["after"], "status": "cancelled"}},
            id="created-but-cancelled",
        ),
        pytest.param(
            {**CANCELLED, "before": {"status": "cancelled"}, "after": {"status": "active"}},
            id="cancelled-but-active",
        ),
        pytest.param(
            {**CLOSED, "before": {"is_open": False}, "after": {"is_open": True}},
            id="closed-but-open",
        ),
        pytest.param(
            {
                "action": "suggestion.approved", "entity_type": "ai_suggestion",
                "entity_id": 1, "before": {"status": "pending"},
                "after": {"status": "rejected"},
            },
            id="approved-but-rejected",
        ),
        pytest.param(
            {
                "action": "suggestion.rejected", "entity_type": "ai_suggestion",
                "entity_id": 1, "before": {"status": "pending"},
                "after": {"status": "approved"},
            },
            id="rejected-but-approved",
        ),
    ],
)
def test_action_name_must_match_the_recorded_result(as_staff, db_path, event):
    """Do not allow a success event to claim the opposite outcome."""

    with pytest.raises(ValueError):
        save_event(as_staff, **event)

    assert audit_rows(db_path) == []
