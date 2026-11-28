"""Centre audit events expose approved values and field names, never free text."""

import json

import pytest
from flask import g

from backend.heatshield_api.db import get_session, transaction
from backend.heatshield_api.services.audit_service import record_audit_event
from db_helpers import database_state


@pytest.mark.parametrize(
    "action,before,after",
    [
        (
            "centre.created",
            None,
            {
                "capacity": 10,
                "opening_hours": "22:00-06:00",
                "is_open": True,
                "changed_fields": ["name", "area"],
            },
        ),
        (
            "centre.created",
            None,
            {
                "capacity": 0,
                "opening_hours": None,
                "is_open": True,
                "changed_fields": ["name"],
            },
        ),
        ("centre.updated", None, {"changed_fields": ["name"]}),
        (
            "centre.updated",
            {"capacity": 10},
            {"capacity": 11, "changed_fields": ["area"]},
        ),
        ("centre.updated", {"opening_hours": "09:00-09:00"}, {"opening_hours": None}),
        ("centre.reopened", {"is_open": False}, {"is_open": True}),
        (
            "centre.archived",
            {"deleted_at": None},
            {"deleted_at": "2026-01-02T03:04:05.006Z"},
        ),
    ],
)
def test_centre_audit_records_supported_privacy_preserving_transitions(
    app, db_path, action, before, after
):
    with app.test_request_context():
        g.staff_user_id = "fictional-centre-manager"
        session = get_session()
        with transaction(session):
            record_audit_event(
                session,
                action=action,
                entity_type="cooling_centre",
                entity_id=1,
                before=before,
                after=after,
            )
    event = database_state(db_path)["audit_logs"][0]
    assert event["action"] == action
    assert event["staff_user_id"] == "fictional-centre-manager"
    assert (
        json.loads(event["before_json"]) if event["before_json"] else None
    ) == before
    assert json.loads(event["after_json"]) == after


@pytest.mark.parametrize(
    "action,before,after",
    [
        (
            "centre.created",
            {"capacity": 0},
            {"capacity": 10, "is_open": True, "changed_fields": ["name"]},
        ),
        (
            "centre.created",
            None,
            {"capacity": True, "is_open": True, "changed_fields": ["name"]},
        ),
        (
            "centre.created",
            None,
            {"capacity": -1, "is_open": True, "changed_fields": ["name"]},
        ),
        (
            "centre.created",
            None,
            {
                "capacity": 9223372036854775808,
                "is_open": True,
                "changed_fields": ["name"],
            },
        ),
        ("centre.updated", None, {"name": "Fictional private centre name"}),
        ("centre.updated", None, {"changed_fields": ["resident_name"]}),
        ("centre.updated", None, {"changed_fields": ["name", "name"]}),
        (
            "centre.updated",
            {"opening_hours": None},
            {"opening_hours": "09:00-18:00\x00hidden"},
        ),
        ("centre.updated", {"opening_hours": None}, {"opening_hours": " 09:00-18:00 "}),
        ("centre.updated", None, {"capacity": 10}),
        ("centre.reopened", {"is_open": True}, {"is_open": False}),
        (
            "centre.archived",
            {"deleted_at": None},
            {"deleted_at": "2026-01-02T03:04:05Z"},
        ),
        (
            "centre.archived",
            {"deleted_at": "2026-01-02T03:04:05.006Z"},
            {"deleted_at": "2026-01-03T03:04:05.006Z"},
        ),
    ],
)
def test_invalid_centre_audit_values_leave_database_unchanged(
    app, db_path, action, before, after
):
    before_database = database_state(db_path)
    with app.test_request_context():
        g.staff_user_id = "fictional-centre-manager"
        with pytest.raises(ValueError):
            with transaction(get_session()):
                record_audit_event(
                    get_session(),
                    action=action,
                    entity_type="cooling_centre",
                    entity_id=1,
                    before=before,
                    after=after,
                )
    assert database_state(db_path) == before_database


def test_centre_field_names_do_not_expand_private_request_audit_allowlist(app, db_path):
    before = database_state(db_path)
    with app.test_request_context():
        g.staff_user_id = "fictional-centre-manager"
        with pytest.raises(ValueError):
            with transaction(get_session()):
                record_audit_event(
                    get_session(),
                    action="request.updated",
                    entity_type="support_request",
                    entity_id=1,
                    before=None,
                    after={"changed_fields": ["name"]},
                )
    assert database_state(db_path) == before
