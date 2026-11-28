"""Emergency-language indicators for support request descriptions (US10c).

A description that matches any of these English word patterns is flagged so that
a member of staff reads it urgently. Groups 1-5 follow the NHS signs of
heatstroke (NHS, 2026); groups 6-7 are general emergency wording proposed by the
team. A flag is a prompt for a person, not a diagnosis, and no flag does not mean
no emergency. The check never uses the AI, so it works when the AI is off.

Matching ignores letter case and spacing, treats straight and curly apostrophes
the same, and uses whole words, so "999" inside a longer number does not match.
"""

import json
import re

from sqlalchemy import exists, func, select

from ..errors import ApplicationError
from ..models import EmergencyFlag
from ..representations import support_request_response

# Group name -> phrases. The order of the groups is the order they are reported.
GROUPS = {
    "unresponsive": (
        "not responding",
        "unresponsive",
        "unconscious",
        "passed out",
        "collapsed",
        "won't wake up",
    ),
    # A bare "fit" is left out on purpose: "fit and well" would match.
    "seizure": ("seizure", "having a fit", "fitting", "convulsing"),
    "breathing": (
        "can't breathe",
        "cannot breathe",
        "struggling to breathe",
        "short of breath",
        "breathing very fast",
    ),
    "confusion": ("confused", "disorientated", "not making sense", "slurred speech"),
    "heatstroke": (
        "heatstroke",
        "heat stroke",
        "not sweating",
        "stopped sweating",
        "very high temperature",
    ),
    "chest_pain": ("chest pain", "pain in my chest"),
    "explicit_emergency": ("emergency", "ambulance", "999", "dying"),
}

_APOSTROPHES = str.maketrans({"‘": "'", "’": "'"})


def _pattern(phrase):
    words = (re.escape(word) for word in phrase.split())
    return re.compile(r"(?<!\w)" + r"\s+".join(words) + r"(?!\w)")


_PATTERNS = {
    group: tuple(_pattern(phrase) for phrase in phrases)
    for group, phrases in GROUPS.items()
}


def matched_groups(text):
    """Names of the groups the text matches, each once, in the fixed order."""
    if not text:
        return []
    normalised = text.translate(_APOSTROPHES).casefold()
    return [
        group
        for group, patterns in _PATTERNS.items()
        if any(pattern.search(normalised) for pattern in patterns)
    ]


# --- Stored flags ----------------------------------------------------------------
# The functions below run inside the caller's database transaction.

CLOSED_REQUEST_STATUSES = ("resolved", "cancelled")
OUTCOMES = ("escalated", "dismissed")


def emergency_review_required(action):
    """The 409 for an action that would hide or bypass an open flag."""
    return ApplicationError(
        "emergency_review_required",
        f"This request has an open emergency flag. Escalate or dismiss the flag before {action}.",
        409,
    )


def open_flag_exists(request_id_column):
    """SQL condition: the request has an open flag (for filters and ordering)."""
    return exists().where(
        EmergencyFlag.request_id == request_id_column,
        EmergencyFlag.status == "open",
    )


def has_open_flag(session, request_id):
    return (
        session.scalar(
            select(EmergencyFlag.id).where(
                EmergencyFlag.request_id == request_id,
                EmergencyFlag.status == "open",
            )
        )
        is not None
    )


def raise_flag_if_needed(session, support_request, now):
    """Store an open flag when the description matches and none is open yet.

    Only the matched group names are stored, never the text.
    """
    groups = matched_groups(support_request.description)
    if not groups or has_open_flag(session, support_request.id):
        return
    session.add(
        EmergencyFlag(
            request_id=support_request.id,
            groups=json.dumps(groups),
            raised_for_revision=support_request.description_revision,
            raised_at=now,
            status="open",
        )
    )
    session.flush()


def flag_response(flag, with_note=False):
    """A flag as the API shows it. The note appears only in the flag history."""
    shown = {
        "id": flag.id,
        "status": flag.status,
        "groups": json.loads(flag.groups),
        "raised_for_revision": flag.raised_for_revision,
        "raised_at": flag.raised_at,
        "closed_by": flag.closed_by,
        "closed_at": flag.closed_at,
        "closed_for_revision": flag.closed_for_revision,
    }
    if with_note:
        shown["note"] = flag.note
    return shown


def request_responses(session, rows):
    """Request dictionaries with their latest flag, read in one query."""
    rows = list(rows)
    latest = {}
    if rows:
        newest_ids = (
            select(func.max(EmergencyFlag.id))
            .where(
                EmergencyFlag.request_id.in_([row.id for row in rows]),
            )
            .group_by(EmergencyFlag.request_id)
        )
        for flag in session.scalars(
            select(EmergencyFlag).where(EmergencyFlag.id.in_(newest_ids))
        ):
            latest[flag.request_id] = flag
    return [
        {
            **support_request_response(row),
            "emergency": flag_response(latest[row.id]) if row.id in latest else None,
        }
        for row in rows
    ]


def request_response(session, row):
    return request_responses(session, [row])[0]


def flag_history(session, request_id):
    flags = session.scalars(
        select(EmergencyFlag)
        .where(
            EmergencyFlag.request_id == request_id,
        )
        .order_by(EmergencyFlag.id.desc())
    )
    return [flag_response(flag, with_note=True) for flag in flags]
