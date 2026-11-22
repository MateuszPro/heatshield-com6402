# This file validates, creates, updates and searches support requests.
# It enforces staff permissions and active-booking restrictions.
# Request edits and their privacy-safe audit events share one transaction.

import re
from datetime import datetime, timedelta, timezone

from flask import Blueprint, jsonify, request

from ..auth import require_permission
from ..db import get_db
from ..services.audit_service import PRIVATE_REQUEST_FIELDS
from ..services.request_audit_service import record_request_changes
from .validation import parse_path_id

requests_bp = Blueprint("requests", __name__)

CATEGORIES = ("cooling_space", "welfare_visit", "practical_assistance")
PRIORITIES = ("low", "medium", "high", "urgent")
# Support request lifecycle values used by the booking eligibility rules.
STATUSES = ("open", "in_progress", "resolved", "cancelled")
REQUIRED_FIELDS = ("resident_name", "phone_number", "town_city", "area", "category")
CREATE_FIELDS = REQUIRED_FIELDS + ("priority",)
# Status can only be set by an update; every new request starts as "open".
UPDATE_FIELDS = CREATE_FIELDS + ("status",)
SEARCH_FIELDS = ("town_city", "area")
FILTER_CHOICES = {"category": CATEGORIES, "status": STATUSES, "priority": PRIORITIES}
LIST_PARAMETERS = ("q", "area") + tuple(FILTER_CHOICES)
MAX_LENGTH = 100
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


def find_request(db, request_id):
    """Return the row for a valid SQLite URL ID, or None if invalid or missing."""
    parsed_id = parse_path_id(request_id)
    if parsed_id is None:
        return None
    return db.execute(
        "SELECT * FROM support_requests WHERE id = ?", (parsed_id,)
    ).fetchone()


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
    db = get_db()
    cursor = db.execute(
        "INSERT INTO support_requests (resident_name, phone_number, town_city, area,"
        " category, priority, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            clean["resident_name"],
            clean["phone_number"],
            clean["town_city"],
            clean["area"],
            clean["category"],
            clean["priority"],
            now,
            now,
        ),
    )
    db.commit()

    row = db.execute(
        "SELECT * FROM support_requests WHERE id = ?", (cursor.lastrowid,)
    ).fetchone()
    response = jsonify(dict(row))
    response.status_code = 201
    response.headers["Location"] = f"/api/requests/{row['id']}"
    return response


@requests_bp.patch("/api/requests/<request_id>")
@require_permission("requests:write")
def update_request(request_id):
    db = get_db()
    row = find_request(db, request_id)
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

    db.execute("BEGIN IMMEDIATE")
    try:
        with db:
            row = find_request(db, request_id)
            if row is None:
                return request_not_found()

            # Compare against the locked current row so concurrent updates serialize.
            changes = {
                field: value for field, value in clean.items() if row[field] != value
            }
            incompatible_change = (
                ("category" in changes and changes["category"] != "cooling_space")
                or changes.get("status") in ("resolved", "cancelled")
            )
            if incompatible_change:
                # Check while holding the same write lock as booking creation.
                active_booking = db.execute(
                    "SELECT 1 FROM bookings WHERE request_id = ? AND status = 'active'",
                    (row["id"],),
                ).fetchone()
                if active_booking:
                    return error_response(
                        "Cancel the active booking before changing its request "
                        "category or closing the request.",
                        status=409,
                        code="active_booking_conflict",
                    )
            if changes:
                # Retain the locked row and project only approved audit values.
                # Private values and the server timestamp never reach the audit writer.
                previous_row = row
                audit_before = {
                    field: previous_row[field]
                    for field in ("status", "category", "priority") if field in changes
                }
                audit_after = {field: changes[field] for field in audit_before}
                private_fields = sorted(PRIVATE_REQUEST_FIELDS.intersection(changes))
                changes["updated_at"] = newer_than(row["updated_at"])
                # Column names come from the fixed field lists above, never from the client.
                assignments = ", ".join(f"{column} = ?" for column in changes)
                db.execute(
                    f"UPDATE support_requests SET {assignments} WHERE id = ?",
                    (*changes.values(), row["id"]),
                )
                row = find_request(db, request_id)
                record_request_changes(
                    db,
                    previous_row["id"],
                    before=audit_before,
                    after=audit_after,
                    changed_private_fields=private_fields,
                )

            return jsonify(dict(row))
    except Exception:
        if db.in_transaction:
            db.rollback()
        raise


@requests_bp.get("/api/requests")
@require_permission("requests:read")
def list_requests():
    problems = {}
    conditions = []
    params = []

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
                conditions.append(f"{name} = ?")
                params.append(value)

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
            conditions.append("heatshield_casefold(area) = heatshield_casefold(?)")
            params.append(value)
        else:
            conditions.append(
                "("
                + " OR ".join(
                    f"INSTR(heatshield_casefold({field}), "
                    "heatshield_casefold(?)) > 0"
                    for field in SEARCH_FIELDS
                )
                + ")"
            )
            params.extend([value] * len(SEARCH_FIELDS))

    if problems:
        return error_response("Some search or filter parameters are invalid.", problems)

    where = f" WHERE {' AND '.join(conditions)}" if conditions else ""
    rows = get_db().execute(
        f"SELECT * FROM support_requests{where} ORDER BY id", params
    ).fetchall()
    return jsonify({"count": len(rows), "results": [dict(row) for row in rows]})
