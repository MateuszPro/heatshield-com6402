import re
from datetime import datetime, timezone

from flask import Blueprint, jsonify, request

from ..db import get_db

requests_bp = Blueprint("requests", __name__)

CATEGORIES = ("cooling_space", "welfare_visit", "practical_assistance")
PRIORITIES = ("low", "medium", "high", "urgent")
REQUIRED_FIELDS = ("resident_name", "phone_number", "town_city", "area", "category")
ALLOWED_FIELDS = REQUIRED_FIELDS + ("priority",)
MAX_LENGTH = 100
PHONE_FORMAT = re.compile(r"^\+?[0-9 ()-]+$")
MIN_PHONE_DIGITS = 7
MAX_PHONE_DIGITS = 15


def is_valid_phone(value):
    """Allow an optional leading +, spaces, hyphens and brackets, with 7-15 digits."""
    digits = sum(character.isdigit() for character in value)
    return bool(PHONE_FORMAT.match(value)) and (
        MIN_PHONE_DIGITS <= digits <= MAX_PHONE_DIGITS
    )


def error_response(message, fields=None, status=400):
    error = {"code": "invalid_request", "message": message}
    if fields:
        error["fields"] = fields
    return jsonify({"error": error}), status


def validate(data):
    """Return (clean_values, problems) for a submitted request body."""
    problems = {}
    clean = {}

    for field in data:
        if field not in ALLOWED_FIELDS:
            problems[field] = "This field is not accepted."

    for field in REQUIRED_FIELDS:
        if field not in data:
            problems[field] = "This field is required."

    values = {f: data[f] for f in ALLOWED_FIELDS if f in data}
    for field, value in values.items():
        if field in problems:
            continue
        if not isinstance(value, str):
            problems[field] = "Must be text."
            continue
        value = value.strip()
        if not value:
            problems[field] = "Must not be blank."
        elif len(value) > MAX_LENGTH:
            problems[field] = f"Must be at most {MAX_LENGTH} characters."
        else:
            clean[field] = value

    if "category" in clean and clean["category"] not in CATEGORIES:
        problems["category"] = "Must be one of: " + ", ".join(CATEGORIES) + "."
    if "priority" in clean and clean["priority"] not in PRIORITIES:
        problems["priority"] = "Must be one of: " + ", ".join(PRIORITIES) + "."
    if "phone_number" in clean and not is_valid_phone(clean["phone_number"]):
        problems["phone_number"] = "Must be a valid phone number with 7 to 15 digits."

    return clean, problems


@requests_bp.post("/api/requests")
def create_request():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return error_response("Request body must be a JSON object.")

    clean, problems = validate(data)
    if problems:
        return error_response("Some fields are missing or invalid.", problems)

    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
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
