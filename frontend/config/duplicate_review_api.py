"""Read candidate snapshots and verify immutable duplicate-decision receipts from Flask."""

from backend.audit_representation import audit_timestamp
from backend.validation import is_valid_id

from .api import (
    APIError,
    fetch_request,
    read_request_json,
    request_json,
    valid_response_text,
)
from .api_tokens import issue_request_write_token


DECISIONS = ("accepted", "rejected")
_REVIEW_FIELDS = {
    "id",
    "request_id_low",
    "request_id_high",
    "version_low",
    "version_high",
    "decision",
    "staff_user_id",
    "created_at",
}
_SUBMISSION_FIELDS = {
    "candidate_request_id",
    "decision",
    "expected_request_updated_at",
    "expected_candidate_updated_at",
}


def _nonblank_text(value):
    return valid_response_text(value) and bool(value.strip())


def valid_review_version(value):
    """HTML form submission normalises line endings. Only offer lossless versions."""
    return _nonblank_text(value) and "\r" not in value and "\n" not in value


def _require(condition):
    if not condition:
        raise APIError(
            "invalid_api_response",
            "Duplicate review information could not be verified.",
            502,
        )


def _read_snapshot(user, request_id, key):
    data = read_request_json(user, request_id, f"/duplicate-{key}")
    _require(
        isinstance(data, dict)
        and data.keys() == {"request_id", "request_updated_at", key}
        and is_valid_id(data["request_id"])
        and data["request_id"] == request_id
        and valid_review_version(data["request_updated_at"])
        and isinstance(data[key], list)
    )
    return data


def fetch_duplicate_candidates(user, request_id):
    data = _read_snapshot(user, request_id, "candidates")
    seen = {request_id}
    for row in data["candidates"]:
        _require(
            isinstance(row, dict)
            and row.keys() == {"id", "updated_at"}
            and is_valid_id(row["id"])
            and row["id"] not in seen
            and valid_review_version(row["updated_at"])
        )
        seen.add(row["id"])
    return data


def fetch_duplicate_candidate(user, request_id):
    record = fetch_request(user, request_id)
    _require(
        _nonblank_text(record["town_city"])
        and valid_review_version(record["updated_at"])
        and audit_timestamp(record["created_at"]) is not None
    )
    fields = ("id", "updated_at", "category", "status", "town_city", "created_at")
    return {field: record[field] for field in fields}


def _check_review(row, request_id, *, history):
    fields = _REVIEW_FIELDS | {"is_current"} if history else _REVIEW_FIELDS
    _require(
        isinstance(row, dict)
        and row.keys() == fields
        and is_valid_id(row["id"])
        and is_valid_id(row["request_id_low"])
        and is_valid_id(row["request_id_high"])
        and row["request_id_low"] < row["request_id_high"]
        and request_id in (row["request_id_low"], row["request_id_high"])
        and row["decision"] in DECISIONS
        and _nonblank_text(row["staff_user_id"])
        and valid_review_version(row["version_low"])
        and valid_review_version(row["version_high"])
        and audit_timestamp(row["created_at"]) is not None
    )
    if history:
        _require(type(row["is_current"]) is bool)


def fetch_duplicate_reviews(user, request_id):
    data = _read_snapshot(user, request_id, "reviews")
    previous_id = 0
    current_counterparts = set()
    for row in data["reviews"]:
        _check_review(row, request_id, history=True)
        _require(row["id"] > previous_id)
        previous_id = row["id"]
        if row["is_current"]:
            source_is_low = request_id == row["request_id_low"]
            counterpart = (
                row["request_id_high"] if source_is_low else row["request_id_low"]
            )
            source_version = (
                row["version_low"] if source_is_low else row["version_high"]
            )
            _require(
                source_version == data["request_updated_at"]
                and counterpart not in current_counterparts
            )
            current_counterparts.add(counterpart)
    return data


def submit_duplicate_review(user, request_id, payload):
    """Return True for creation and False for a verified idempotent replay."""
    if not (
        is_valid_id(request_id)
        and isinstance(payload, dict)
        and payload.keys() == _SUBMISSION_FIELDS
        and is_valid_id(payload["candidate_request_id"])
        and payload["candidate_request_id"] != request_id
        and payload["decision"] in DECISIONS
        and valid_review_version(payload["expected_request_updated_at"])
        and valid_review_version(payload["expected_candidate_updated_at"])
    ):
        raise APIError("invalid_request", "Invalid duplicate review fields.", 400)
    row, status = request_json(
        user,
        f"/api/requests/{request_id}/duplicate-reviews",
        method="POST",
        payload=payload,
        token_issuer=issue_request_write_token,
        include_status=True,
        response_byte_limit=64 * 1024,
    )
    _require(status in (200, 201))
    _check_review(row, request_id, history=False)
    # ID and version travel together even when the detail page is the higher ID.
    versions = {
        request_id: payload["expected_request_updated_at"],
        payload["candidate_request_id"]: payload["expected_candidate_updated_at"],
    }
    _require(
        versions.get(row["request_id_low"]) == row["version_low"]
        and versions.get(row["request_id_high"]) == row["version_high"]
        and row["decision"] == payload["decision"]
        and (status == 200 or row["staff_user_id"] == str(user.pk))
    )
    return status == 201
