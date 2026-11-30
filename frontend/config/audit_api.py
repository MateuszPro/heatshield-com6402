"""Retrieve bounded audit pages through the authenticated Flask client."""

from itertools import groupby, pairwise
from operator import itemgetter

from backend.audit_query import audit_filter_terms
from backend.audit_representation import valid_audit_event
from backend.audit_values import MAX_RECORD_ID

from .api import APIError, request_json
from .api_tokens import issue_audit_token


def _invalid_response():
    return APIError("invalid_api_response", "Audit data could not be verified.", 502)


def _ordered_page(events: list) -> bool:
    # Canonical UTC strings sort by instant, and the empty key puts nulls last.
    instants = (event["created_at"] or "" for event in events)
    if any(first < second for first, second in pairwise(instants)):
        return False
    for _, tied in groupby(events, key=itemgetter("created_at")):
        known = (event["id"] for event in tied if event["id"] is not None)
        if any(first < second for first, second in pairwise(known)):
            return False
    return True


def fetch_audit_events(user, params: dict) -> dict:
    payload = request_json(
        user,
        "/api/audit",
        params=params,
        token_issuer=issue_audit_token,
        expected_status=200,
        response_byte_limit=128 * 1024,
    )
    if not isinstance(payload, dict) or set(payload) != {"events", "pagination"}:
        raise _invalid_response()
    events, meta = payload["events"], payload["pagination"]
    if (
        not isinstance(meta, dict)
        or set(meta) != {"page", "page_size", "total"}
        or any(type(value) is not int for value in meta.values())
        or meta["page"] != params["page"]
        or meta["page_size"] != params["page_size"]
        or not 0 <= meta["total"] <= MAX_RECORD_ID
    ):
        raise _invalid_response()
    start = (meta["page"] - 1) * meta["page_size"]
    expected_count = min(meta["page_size"], max(0, meta["total"] - start))
    if (
        not isinstance(events, list)
        or len(events) != expected_count
        or any(not valid_audit_event(event) for event in events)
    ):
        raise _invalid_response()
    known_ids = [event["id"] for event in events if event["id"] is not None]
    if len(set(known_ids)) != len(known_ids) or not _ordered_page(events):
        raise _invalid_response()
    for field, compare, value in audit_filter_terms(params):
        if any(
            event[field] is None or not compare(event[field], value) for event in events
        ):
            raise _invalid_response()
    return payload


def fetch_audit_event(user, event_id: int) -> dict:
    event = request_json(
        user,
        f"/api/audit/{event_id}",
        token_issuer=issue_audit_token,
        expected_status=200,
        response_byte_limit=16 * 1024,
    )
    if not valid_audit_event(event, detail=True) or event["id"] != event_id:
        raise _invalid_response()
    return event
