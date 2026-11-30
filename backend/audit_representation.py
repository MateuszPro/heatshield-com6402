"""Project untrusted audit history and verify the same contract at the Django boundary."""

import json
import re
from collections.abc import Mapping

from .audit_values import (
    AUDIT_ACTIONS,
    inconsistent_fields,
    validate_action_result,
    validate_audit_field,
    validate_state_presence,
)
from .timestamps import parse_utc
from .validation import is_valid_id, parse_canonical_id

# The writer's largest canonical state is under 512 characters. Bound legacy
# JSON before parsing, including whitespace, nested data and integer literals.
MAX_STATE_LENGTH = 8192
_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])?"
)
_SUMMARY_KEYS = {
    "id",
    "action",
    "entity_type",
    "entity_id",
    "staff_user_id",
    "created_at",
}


def audit_timestamp(value: object) -> str | None:
    """Produce a sortable UTC instant, preserving all supported historical precision."""
    if type(value) is not str or not _TIMESTAMP.fullmatch(value):
        return None
    try:
        return (
            parse_utc(value).isoformat(timespec="microseconds").replace("+00:00", "Z")
        )
    except (ValueError, OverflowError):
        return None


def valid_staff_id(value: object) -> bool:
    """Check the historical attribution's numeric format without an account lookup."""
    return parse_canonical_id(value) is not None


def _known_event(action, entity_type) -> bool:
    return (
        type(action) is str
        and action in AUDIT_ACTIONS
        and AUDIT_ACTIONS[action][0] == entity_type
    )


def audit_summary(row: Mapping) -> dict:
    """Project allowed metadata. A numeric attribution does not prove account existence."""
    action, entity_type = row["action"], row["entity_type"]
    if not _known_event(action, entity_type):
        action = entity_type = None
    return {
        "id": row["id"] if is_valid_id(row["id"]) else None,
        "action": action,
        "entity_type": entity_type,
        "entity_id": row["entity_id"] if is_valid_id(row["entity_id"]) else None,
        "staff_user_id": row["staff_user_id"]
        if valid_staff_id(row["staff_user_id"])
        else None,
        "created_at": audit_timestamp(row["created_at"]),
    }


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Ambiguous audit object.")
    return result


def _reject_constant(_value):
    raise ValueError("Unsupported JSON number.")


def _safe_field(action, side, field, value):
    if action is None:
        return False
    try:
        validate_audit_field(action, side, field, value)
    except ValueError:
        return False
    return True


def _state(action, side, raw):
    if raw is None:
        return {"status": "missing", "fields": {}}
    withheld = {"status": "redacted", "fields": {}}
    if action is None or type(raw) is not str or len(raw) > MAX_STATE_LENGTH:
        return withheld
    try:
        data = json.loads(
            raw, object_pairs_hook=_unique_object, parse_constant=_reject_constant
        )
    except (ValueError, RecursionError):
        return withheld
    if type(data) is not dict:
        return withheld
    fields = {k: v for k, v in data.items() if _safe_field(action, side, k, v)}
    if not fields:
        return withheld
    return {
        "status": "available" if len(fields) == len(data) else "partial",
        "fields": fields,
    }


def _inconsistent_fields(event):
    return inconsistent_fields(
        event["action"], event["before"]["fields"], event["after"]["fields"]
    )


def _states_complete(event):
    """Confirm the visible state pair satisfies today's recording requirements."""
    action, before, after = event["action"], event["before"], event["after"]
    if (
        action is None
        or before["status"] not in ("available", "missing")
        or after["status"] != "available"
    ):
        return False
    previous = before["fields"] if before["status"] == "available" else None
    try:
        validate_state_presence(action, previous, after["fields"])
        validate_action_result(action, previous, after["fields"])
    except ValueError:
        return False
    return True


def audit_detail(row: Mapping) -> dict:
    event = audit_summary(row)
    for side in ("before", "after"):
        event[side] = _state(event["action"], side, row[side + "_json"])
    invalid = _inconsistent_fields(event)
    for side in ("before", "after"):
        state = event[side]
        if invalid & state["fields"].keys():
            for field in invalid:
                state["fields"].pop(field, None)
            state["status"] = "partial" if state["fields"] else "redacted"
    event["states_complete"] = _states_complete(event)
    return event


def _valid_state(action, side, state):
    if type(state) is not dict or state.keys() != {"status", "fields"}:
        return False
    fields = state["fields"]
    if type(fields) is not dict:
        return False
    if not fields:
        return state["status"] in ("missing", "redacted")
    return state["status"] in ("available", "partial") and all(
        _safe_field(action, side, key, value) for key, value in fields.items()
    )


def valid_audit_event(event: object, *, detail: bool = False) -> bool:
    """Reject malformed upstream responses before any value enters the template."""
    keys = (
        _SUMMARY_KEYS | {"before", "after", "states_complete"}
        if detail
        else _SUMMARY_KEYS
    )
    if type(event) is not dict or event.keys() != keys:
        return False
    if (detail or event["id"] is not None) and not is_valid_id(event["id"]):
        return False
    action, entity = event["action"], event["entity_type"]
    if not ((action is None and entity is None) or _known_event(action, entity)):
        return False
    if event["entity_id"] is not None and not is_valid_id(event["entity_id"]):
        return False
    if event["staff_user_id"] is not None and not valid_staff_id(
        event["staff_user_id"]
    ):
        return False
    timestamp = event["created_at"]
    if timestamp is not None and timestamp != audit_timestamp(timestamp):
        return False
    return not detail or (
        all(_valid_state(action, side, event[side]) for side in ("before", "after"))
        and not _inconsistent_fields(event)
        and event["states_complete"] is _states_complete(event)
    )
