"""Privacy and historic compatibility at both ends of the protected audit contract."""

import json

import pytest

from backend.audit_representation import (
    MAX_STATE_LENGTH,
    audit_detail,
    audit_summary,
    audit_timestamp,
    valid_audit_event,
)
from backend.audit_values import AUDIT_ACTIONS


def historical(action, before=None, after=None, **changes):
    return {
        "id": 73,
        "action": action,
        "entity_type": AUDIT_ACTIONS[action][0],
        "entity_id": 5,
        "staff_user_id": "19",
        "created_at": "2026-10-03 01:00:00.000002+01:00",
        "before_json": None if before is None else json.dumps(before),
        "after_json": None if after is None else json.dumps(after),
        **changes,
    }


@pytest.mark.parametrize(
    "action, before, after",
    [
        (
            "booking.created",
            None,
            {
                "request_id": 7,
                "centre_id": 4,
                "status": "active",
                "needs_reassignment": False,
            },
        ),
        ("booking.cancelled", {"status": "active"}, {"status": "cancelled"}),
        (
            "booking.reassigned",
            {"centre_id": 4},
            {"centre_id": 5, "needs_reassignment": False},
        ),
        (
            "booking.reassignment_required",
            {"centre_id": 5, "needs_reassignment": False},
            {"centre_id": 5, "needs_reassignment": True},
        ),
        (
            "booking.reassignment_cleared",
            {"centre_id": 5, "needs_reassignment": True},
            {"centre_id": 5, "needs_reassignment": False},
        ),
        (
            "centre.created",
            None,
            {
                "changed_fields": ["name"],
                "is_open": True,
                "capacity": 42,
                "opening_hours": None,
            },
        ),
        (
            "centre.updated",
            {"capacity": 42},
            {"capacity": 0, "changed_fields": ["address", "postcode"]},
        ),
        ("centre.closed", {"is_open": True}, {"is_open": False}),
        ("centre.reopened", {"is_open": False}, {"is_open": True}),
        (
            "centre.archived",
            {"deleted_at": None},
            {"deleted_at": "2026-10-04T00:00:00.000Z"},
        ),
        ("request.status_changed", {"status": "in_progress"}, {"status": "resolved"}),
        (
            "request.updated",
            {"priority": "low"},
            {"priority": "urgent", "changed_fields": ["description"]},
        ),
        (
            "request.deleted",
            {"deleted_at": None},
            {"deleted_at": "2026-10-04T00:00:00.002Z"},
        ),
        (
            "duplicate.reviewed",
            None,
            {"request_id_low": 4, "request_id_high": 11, "decision": "accepted"},
        ),
        (
            "suggestion.approved",
            {"status": "pending"},
            {"status": "approved", "booking_id": 3},
        ),
        ("suggestion.rejected", {"status": "pending"}, {"status": "rejected"}),
        (
            "suggestion.edited",
            {"status": "pending", "category": "welfare_visit"},
            {"status": "pending", "category": "cooling_space"},
        ),
        (
            "emergency_flag.closed",
            {"status": "open"},
            {"status": "dismissed", "request_id": 5},
        ),
    ],
)
def test_operational_event_contract(action, before, after):
    row = historical(action, before, after)
    expected = {
        "id": 73,
        "action": action,
        "entity_type": row["entity_type"],
        "entity_id": 5,
        "staff_user_id": "19",
        "created_at": "2026-10-03T00:00:00.000002Z",
    }
    assert audit_summary(row) == expected
    assert valid_audit_event(expected)
    event = audit_detail(row)
    assert event == {
        **expected,
        "before": {
            "status": "available" if before else "missing",
            "fields": before or {},
        },
        "after": {"status": "available", "fields": after},
        "states_complete": True,
    }
    assert valid_audit_event(event, detail=True)


@pytest.mark.parametrize(
    "action,before,after",
    [
        ("booking.created", None, {"request_id": 7}),
        ("booking.cancelled", {"needs_reassignment": True}, {"status": "cancelled"}),
        ("booking.reassigned", {"centre_id": 5}, {"centre_id": 6}),
        ("duplicate.reviewed", None, {"request_id_low": 4, "decision": "rejected"}),
        ("centre.updated", {"capacity": 1}, {"changed_fields": ["name"]}),
        ("request.status_changed", None, {"status": "resolved"}),
        ("request.updated", None, {"priority": "high"}),
        ("suggestion.edited", {"status": "pending"}, {"status": "pending"}),
        ("emergency_flag.closed", {"status": "open"}, {"status": "dismissed"}),
    ],
)
def test_incomplete_state_pair_preserves_every_approved_value(action, before, after):
    event = audit_detail(historical(action, before, after))
    assert event["before"]["fields"] == (before or {})
    assert event["after"] == {"status": "available", "fields": after}
    assert event["states_complete"] is False
    assert valid_audit_event(event, detail=True)
    assert not valid_audit_event({**event, "states_complete": True}, detail=True)


@pytest.mark.parametrize("action", ["request.updated", "centre.updated"])
def test_metadata_only_change_can_be_complete_without_a_before_state(action):
    event = audit_detail(historical(action, after={"changed_fields": ["area"]}))
    assert event["before"] == {"status": "missing", "fields": {}}
    assert event["states_complete"] is True
    assert valid_audit_event(event, detail=True)
    for invalid in (False, 1, "true", None):
        assert not valid_audit_event({**event, "states_complete": invalid}, detail=True)
    del event["states_complete"]
    assert not valid_audit_event(event, detail=True)


def test_withheld_extra_field_keeps_otherwise_complete_event_unconfirmed():
    event = audit_detail(
        historical(
            "booking.cancelled",
            {"status": "active"},
            {"status": "cancelled", "note": "sensitive-marker"},
        )
    )
    assert event["after"] == {"status": "partial", "fields": {"status": "cancelled"}}
    assert event["states_complete"] is False
    assert valid_audit_event(event, detail=True)
    assert "sensitive-marker" not in json.dumps(event)


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "{invalid",
        "[]",
        "{}",
        "null",
        '"sensitive-marker"',
        '{"capacity": true, "capacity": 5}',
        '{"opening_hours": NaN}',
        '{"capacity":' + "[" * 2000 + "]" * 2000 + "}",
        " " * MAX_STATE_LENGTH + '{"capacity":5}',
        b'{"capacity":5}',
    ],
)
def test_unusable_snapshot_is_distinct_from_missing_history(raw):
    event = audit_detail(historical("centre.updated", after_json=raw))
    assert event["before"] == {"status": "missing", "fields": {}}
    assert event["after"] == {"status": "redacted", "fields": {}}
    assert valid_audit_event(event, detail=True)
    assert "sensitive-marker" not in json.dumps(event)


@pytest.mark.parametrize(
    "action, key, value, safe",
    [
        ("centre.updated", "opening_hours", "09:00-29:00", {"capacity": 0}),
        ("centre.updated", "capacity", True, {"opening_hours": "08:00-17:00"}),
        ("centre.updated", "capacity", 2**63, {"opening_hours": None}),
        ("centre.updated", "capacity", -1, {"changed_fields": ["name"]}),
        ("booking.created", "needs_reassignment", 1, {"request_id": 1}),
        ("booking.created", "request_id", 0, {"centre_id": 2}),
        ("booking.created", "centre_id", "12", {"request_id": 1}),
        ("request.updated", "category", {"sensitive-marker": []}, {"priority": "high"}),
        (
            "request.updated",
            "priority",
            "<script>sensitive-marker</script>",
            {"category": "welfare_visit"},
        ),
        (
            "request.updated",
            "changed_fields",
            ["description", "sensitive-marker"],
            {"priority": "medium"},
        ),
        (
            "request.updated",
            "changed_fields",
            ["description", "description"],
            {"priority": "medium"},
        ),
        (
            "request.updated",
            "changed_fields",
            [["sensitive-marker"]],
            {"priority": "medium"},
        ),
        ("suggestion.approved", "status", "rejected", {"booking_id": 7}),
        ("duplicate.reviewed", "decision", "sensitive-marker", {"request_id_low": 4}),
        ("emergency_flag.closed", "note", "sensitive-marker", {"status": "escalated"}),
        ("request.updated", "resident_name", "sensitive-marker", {"priority": "low"}),
    ],
)
def test_mixed_legacy_snapshots_preserve_only_approved_values(action, key, value, safe):
    event = audit_detail(historical(action, after={key: value, **safe}))
    assert event["after"] == {"status": "partial", "fields": safe}
    assert valid_audit_event(event, detail=True)
    event["after"]["fields"][key] = value
    assert not valid_audit_event(event, detail=True)


@pytest.mark.parametrize(
    "before, after, expected",
    [
        (
            {"deleted_at": "2026-10-04T00:00:00.000Z"},
            {"deleted_at": None},
            ("redacted", "redacted"),
        ),
        ({"deleted_at": None}, {"deleted_at": "2026-10-01"}, ("available", "redacted")),
    ],
)
def test_deletion_timestamp_requires_the_approved_state_and_format(
    before, after, expected
):
    event = audit_detail(historical("request.deleted", before, after))
    assert (event["before"]["status"], event["after"]["status"]) == expected


def test_contradictory_relationship_withholds_only_the_affected_fields():
    detail = audit_detail(
        historical(
            "duplicate.reviewed",
            after={"request_id_low": 9, "request_id_high": 3, "decision": "rejected"},
        )
    )
    assert detail["after"] == {"status": "partial", "fields": {"decision": "rejected"}}
    assert valid_audit_event(detail, detail=True)
    detail["after"]["fields"].update(request_id_low=9, request_id_high=3)
    assert not valid_audit_event(detail, detail=True)
    same = audit_detail(
        historical("request.status_changed", {"status": "open"}, {"status": "open"})
    )
    assert same["before"]["status"] == same["after"]["status"] == "redacted"


def test_cleared_flag_with_conflicting_centres_withholds_ids_and_private_fields():
    event = audit_detail(
        historical(
            "booking.reassignment_cleared",
            {"centre_id": 3, "needs_reassignment": True, "name": "sensitive-marker"},
            {"centre_id": 4, "needs_reassignment": False},
        )
    )
    for side, flag in (("before", True), ("after", False)):
        assert event[side] == {
            "status": "partial",
            "fields": {"needs_reassignment": flag},
        }
    assert event["states_complete"] is False
    assert "sensitive-marker" not in json.dumps(event)
    assert valid_audit_event(event, detail=True)
    event["before"]["fields"]["centre_id"] = 3
    event["after"]["fields"]["centre_id"] = 4
    assert not valid_audit_event(event, detail=True)


@pytest.mark.parametrize(
    "metadata",
    [
        {"action": "sensitive-marker"},
        {"entity_type": "booking"},
        {"entity_type": ["sensitive-marker"]},
    ],
)
def test_untrusted_metadata_never_selects_a_snapshot_policy(metadata):
    row = historical(
        "centre.created", after={"capacity": 2, "location": "sensitive-marker"}
    )
    row.update(
        metadata,
        entity_id="sensitive-marker",
        staff_user_id="sensitive-marker",
        created_at="sensitive-marker",
    )
    event = audit_detail(row)
    assert all(
        event[k] is None
        for k in ("action", "entity_type", "entity_id", "staff_user_id", "created_at")
    )
    assert event["after"] == {"status": "redacted", "fields": {}}
    assert valid_audit_event(event, detail=True)
    assert "sensitive-marker" not in json.dumps(event)


@pytest.mark.parametrize(
    "value", [1, "0", "-1", "01", "２０", "1 ", str(2**63), "staff@example.invalid"]
)
def test_only_canonical_django_staff_identifiers_are_representable(value):
    summary = audit_summary(historical("suggestion.edited", staff_user_id=value))
    assert summary["staff_user_id"] is None
    assert not valid_audit_event({**summary, "staff_user_id": value})


@pytest.mark.parametrize(
    "value",
    [
        "2026-10-04",
        "2026-10-04T01:30",
        "2026-10-04X01:30:00",
        "2026-10-04T00:00:00.1000001Z",
        "2026-02-30T00:00:00Z",
        "2026-01-01T00:00:00+00:99",
        "0001-01-01T00:00:00+01:00",
        "9999-12-31T23:59:59-01:00",
        None,
        42,
    ],
)
def test_historical_time_parser_never_invents_an_instant(value):
    assert audit_timestamp(value) is None


@pytest.mark.parametrize("invalid_id", [0, -1, True, 2**63, "sensitive-marker"])
def test_invalid_historical_id_has_a_summary_but_cannot_identify_an_event(invalid_id):
    row = historical(
        "request.updated", id=invalid_id, after={"notes": "sensitive-marker"}
    )
    summary = audit_summary(row)
    assert summary["id"] is None and summary["action"] == "request.updated"
    assert "sensitive-marker" not in json.dumps(summary)
    assert valid_audit_event(summary)
    assert not valid_audit_event({**summary, "id": invalid_id})
    assert not valid_audit_event(audit_detail(row), detail=True)


@pytest.mark.parametrize(
    "changed",
    [
        {"id": True},
        {"action": []},
        {"entity_type": None},
        {"extra": "sensitive-marker"},
        {"created_at": "2026-10-03 01:00:00"},
        {"before": None},
        {"before": {"status": "available", "fields": {}}},
        {"after": {"status": "missing", "fields": {"priority": "low"}}},
        {
            "after": {
                "status": "available",
                "fields": {"priority": "low"},
                "raw": "sensitive-marker",
            }
        },
        {"after": {"status": {}, "fields": ["sensitive-marker"]}},
    ],
)
def test_malformed_upstream_events_fail_the_consumer_contract(changed):
    event = audit_detail(historical("request.updated", after={"priority": "urgent"}))
    assert not valid_audit_event({**event, **changed}, detail=True)
    assert not valid_audit_event(event)
