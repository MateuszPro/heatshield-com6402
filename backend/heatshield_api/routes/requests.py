# This file validates, creates, updates, soft-deletes and searches support requests.
# It enforces staff permissions and active-booking restrictions.
# Request edits and their privacy-safe audit events share one transaction.

import re
from datetime import datetime, timedelta, timezone

from flask import Blueprint, jsonify, request
from sqlalchemy import func, or_, select

from ..auth import require_permission
from ..db import get_session, transaction
from ..models import Booking, SupportRequest, optional_text
from ..services.audit_service import PRIVATE_REQUEST_FIELDS
from ..services.emergency_service import (
    CLOSED_REQUEST_STATUSES, has_open_flag, matched_groups, open_flag_exists,
    raise_flag_if_needed, request_response, request_responses,
)
from ..services.request_audit_service import record_request_changes, record_request_deletion
from .validation import parse_path_id

requests_bp = Blueprint("requests", __name__)

CATEGORIES = ("cooling_space", "welfare_visit", "practical_assistance")
PRIORITIES = ("low", "medium", "high", "urgent")
# Support request lifecycle values used by the booking eligibility rules.
STATUSES = ("open", "in_progress", "resolved", "cancelled")
REQUIRED_FIELDS = ("resident_name", "phone_number", "town_city", "area", "category")
CREATE_FIELDS = REQUIRED_FIELDS + ("priority", "description")
# Status can only be set by an update; every new request starts as "open".
UPDATE_FIELDS = CREATE_FIELDS + ("status",)
SEARCH_FIELDS = ("town_city", "area")
FILTER_CHOICES = {"category": CATEGORIES, "status": STATUSES, "priority": PRIORITIES}
# US10c: "emergency=open" lists only requests with an open emergency flag.
LIST_PARAMETERS = ("q", "area", "emergency") + tuple(FILTER_CHOICES)
MAX_LENGTH = 100
MAX_DESCRIPTION_LENGTH = 2000
PHONE_FORMAT = re.compile(r"^\+?[0-9 ()-]+$")
MIN_PHONE_DIGITS = 7
MAX_PHONE_DIGITS = 15


def utc_now():
    """Current UTC time as ISO 8601 with millisecond precision, e.g. 2026-11-20T10:00:00.123Z."""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def newer_than(previous):
    """Advance the real UTC version, including legacy ISO representations."""
    now = datetime.fromisoformat(utc_now().replace("Z", "+00:00"))
    stored = datetime.fromisoformat(previous.replace("Z", "+00:00"))
    # Historical naive values represent UTC under the existing request contract.
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    if stored.tzinfo is None:
        stored = stored.replace(tzinfo=timezone.utc)
    now = now.astimezone(timezone.utc)
    stored = stored.astimezone(timezone.utc)
    now = now.replace(microsecond=now.microsecond // 1000 * 1000)
    if now <= stored:
        # Advance to the next representable millisecond, even after a clock rollback.
        now = stored.replace(
            microsecond=stored.microsecond // 1000 * 1000
        ) + timedelta(milliseconds=1)
    return now.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def is_valid_phone(value):
    """Allow an optional leading +, spaces, hyphens and brackets, with 7-15 digits."""
    digits = sum(character.isdigit() for character in value)
    return bool(PHONE_FORMAT.match(value)) and (
        MIN_PHONE_DIGITS <= digits <= MAX_PHONE_DIGITS
    )


def error_response(message, fields=None, status=400, code="invalid_request"):
    error = {"code": code, "message": message}
    if fields:
        error["fields"] = fields
    return jsonify({"error": error}), status


def request_not_found():
    return error_response("Support request not found.", None, 404, "request_not_found")


def choices_message(choices):
    return "Must be one of: " + ", ".join(choices) + "."


def validate(data, allowed_fields, require_all):
    """Return (clean_values, problems) for a submitted request body.

    Creating needs every required field; updating accepts any subset.
    """
    problems = {}
    clean = {}

    for field in data:
        if field not in allowed_fields:
            problems[field] = "This field is not accepted."

    if require_all:
        for field in REQUIRED_FIELDS:
            if field not in data:
                problems[field] = "This field is required."

    values = {f: data[f] for f in allowed_fields if f in data}
    for field, value in values.items():
        if field in problems:
            continue
        if field == "description":
            try:
                clean[field] = optional_text(value, field, MAX_DESCRIPTION_LENGTH)
            except ValueError as error:
                problems[field] = str(error)
            continue
        if not isinstance(value, str):
            problems[field] = "Must be text."
            continue
        if "\x00" in value:
            problems[field] = "Must not contain NUL characters."
            continue
        value = value.strip()
        if not value:
            problems[field] = "Must not be blank."
        elif len(value) > MAX_LENGTH:
            problems[field] = f"Must be at most {MAX_LENGTH} characters."
        else:
            clean[field] = value

    for field, choices in FILTER_CHOICES.items():
        if field in clean and clean[field] not in choices:
            problems[field] = choices_message(choices)
    if "phone_number" in clean and not is_valid_phone(clean["phone_number"]):
        problems["phone_number"] = "Must be a valid phone number with 7 to 15 digits."

    return clean, problems


def emergency_review_required(action):
    return error_response(
        f"This request has an open emergency flag. Escalate or dismiss the flag before {action}.",
        status=409,
        code="emergency_review_required",
    )


def find_request(session, request_id):
    """Return the model for a valid SQLite URL ID, or None if invalid or missing."""
    parsed_id = parse_path_id(request_id)
    if parsed_id is None:
        return None
    return session.scalar(select(SupportRequest).where(
        SupportRequest.id == parsed_id, SupportRequest.deleted_at.is_(None),
    ).execution_options(populate_existing=True))


@requests_bp.post("/api/requests")
@require_permission("requests:write")
def create_request():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return error_response("Request body must be a JSON object.")

    clean, problems = validate(data, CREATE_FIELDS, require_all=True)
    if problems:
        return error_response("Some fields are missing or invalid.", problems)

    now = utc_now()
    clean.setdefault("priority", "medium")
    session = get_session()
    with transaction(session, write=True):
        row = SupportRequest(**clean, created_at=now, updated_at=now)
        session.add(row)
        session.flush()
        raise_flag_if_needed(session, row, now)
        saved = request_response(session, row)
    response = jsonify(saved)
    response.status_code = 201
    response.headers["Location"] = f"/api/requests/{saved['id']}"
    return response


@requests_bp.patch("/api/requests/<request_id>")
@require_permission("requests:write")
def update_request(request_id):
    session = get_session()
    with transaction(session, write=False):
        row = find_request(session, request_id)
        if row is None:
            return request_not_found()

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return error_response("Request body must be a JSON object.")
    if not data:
        return error_response("Supply at least one field to update.")

    clean, problems = validate(data, UPDATE_FIELDS, require_all=False)
    if problems:
        return error_response("Some fields are invalid.", problems)

    # The initial existence check preserves error precedence. The locked read must
    # refresh ORM state so another writer's committed values cannot remain cached.
    session.expire_all()
    with transaction(session, write=True):
        row = find_request(session, request_id)
        if row is None:
            return request_not_found()

        # Compare against the locked current row so concurrent updates serialize.
        changes = {
            field: value for field, value in clean.items() if getattr(row, field) != value
        }
        incompatible_change = (
            ("category" in changes and changes["category"] != "cooling_space")
            or changes.get("status") in ("resolved", "cancelled")
        )
        if incompatible_change:
            # Check while holding the same write lock as booking creation.
            active_booking = session.scalar(select(Booking.id).where(
                Booking.request_id == row.id, Booking.status == "active"
            ))
            if active_booking is not None:
                return error_response(
                    "Cancel the active booking before changing its request "
                    "category or closing the request.",
                    status=409,
                    code="active_booking_conflict",
                )
        # US10c: an open flag, or one this change would raise, cannot be hidden
        # by closing the request.
        if changes.get("status") in CLOSED_REQUEST_STATUSES and (
            has_open_flag(session, row.id)
            or ("description" in changes and matched_groups(changes["description"]))
        ):
            return emergency_review_required("closing the request")
        # The check runs again when the description changes or a closed request reopens.
        check_emergency = "description" in changes or (
            row.status in CLOSED_REQUEST_STATUSES
            and changes.get("status") not in (None, *CLOSED_REQUEST_STATUSES)
        )
        if "description" in changes:
            changes["description_revision"] = row.description_revision + 1
        if changes:
            # Retain the locked row and project only approved audit values.
            # Private values and the server timestamp never reach the audit writer.
            audit_before = {
                field: getattr(row, field)
                for field in ("status", "category", "priority") if field in changes
            }
            audit_after = {field: changes[field] for field in audit_before}
            private_fields = sorted(PRIVATE_REQUEST_FIELDS.intersection(changes))
            changes["updated_at"] = newer_than(row.updated_at)
            # Column names come from the fixed field lists above, never from the client.
            for field, value in changes.items():
                setattr(row, field, value)
            session.flush()
            if check_emergency:
                raise_flag_if_needed(session, row, changes["updated_at"])
            record_request_changes(
                session,
                row.id,
                before=audit_before,
                after=audit_after,
                changed_private_fields=private_fields,
            )

        return jsonify(request_response(session, row))


@requests_bp.get("/api/requests")
@require_permission("requests:read")
def list_requests():
    problems = {}
    conditions = [SupportRequest.deleted_at.is_(None)]

    for name in request.args:
        if name not in LIST_PARAMETERS:
            problems[name] = "This parameter is not accepted."
        elif len(request.args.getlist(name)) > 1:
            problems[name] = "Supply this parameter only once."

    for name, choices in FILTER_CHOICES.items():
        if name in request.args and name not in problems:
            value = request.args[name].strip()
            if value not in choices:
                problems[name] = choices_message(choices)
            else:
                conditions.append(getattr(SupportRequest, name) == value)

    if "emergency" in request.args and "emergency" not in problems:
        if request.args["emergency"].strip() != "open":
            problems["emergency"] = "Must be open."
        else:
            conditions.append(open_flag_exists(SupportRequest.id))

    for name in ("area", "q"):
        if name not in request.args or name in problems:
            continue
        value = request.args[name].strip()
        if "\x00" in value:
            problems[name] = "Must not contain NUL characters."
        elif not value:
            problems[name] = "Must not be blank."
        elif len(value) > MAX_LENGTH:
            problems[name] = f"Must be at most {MAX_LENGTH} characters."
        elif name == "area":
            conditions.append(
                func.heatshield_casefold(SupportRequest.area) == func.heatshield_casefold(value)
            )
        else:
            conditions.append(or_(
                *(func.instr(
                    func.heatshield_casefold(getattr(SupportRequest, field)),
                    func.heatshield_casefold(value),
                ) > 0 for field in SEARCH_FIELDS)
            ))

    if problems:
        return error_response("Some search or filter parameters are invalid.", problems)

    session = get_session()
    with transaction(session, write=False):
        # Requests with an open emergency flag come first (US10c).
        rows = session.scalars(select(SupportRequest).where(*conditions).order_by(
            open_flag_exists(SupportRequest.id).desc(), SupportRequest.id,
        ))
        results = request_responses(session, rows)
    return jsonify({"count": len(results), "results": results})


@requests_bp.delete("/api/requests/<request_id>")
@require_permission("requests:write")
def delete_request(request_id):
    """Hide a request and audit the deletion without removing its history."""
    parsed_id = parse_path_id(request_id)
    if parsed_id is None:
        return error_response("Request ID must be a positive integer in the supported range.")

    session = get_session()
    # Booking creation takes this same write lock before checking eligibility.
    # Whichever operation commits first determines the other's valid outcome.
    with transaction(session, write=True):
        row = find_request(session, request_id)
        if row is None:
            return request_not_found()
        active_booking = session.scalar(select(Booking.id).where(
            Booking.request_id == parsed_id, Booking.status == "active",
        ))
        if active_booking is not None:
            return error_response(
                "Cancel the active booking before deleting its support request.",
                status=409, code="active_booking_conflict",
            )
        if has_open_flag(session, row.id):
            return emergency_review_required("deleting the request")
        row.deleted_at = utc_now()
        row.updated_at = newer_than(row.updated_at)
        session.flush()
        record_request_deletion(session, row.id, deleted_at=row.deleted_at)
    return "", 204
