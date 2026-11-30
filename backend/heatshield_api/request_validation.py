"""Support-request input rules shared by application operations."""

import re

from backend.centre_location import canonical_postcode

from .errors import ApplicationError
from .models import optional_text
from .request_values import CATEGORIES, PRIORITIES, STATUSES, choices_message
from .validation import unicode_text_problem

LOCALITY_FIELDS = ("town_city", "area")
REQUIRED_FIELDS = ("resident_name", "phone_number", *LOCALITY_FIELDS, "category")
REQUEST_FIELDS = REQUIRED_FIELDS + ("priority", "description")
CREATE_FIELDS = REQUEST_FIELDS + ("postcode",)
UPDATE_FIELDS = REQUEST_FIELDS + ("status",)
SEARCH_FIELDS = LOCALITY_FIELDS
FILTER_CHOICES = {"category": CATEGORIES, "status": STATUSES, "priority": PRIORITIES}
# US10c: "emergency=open" lists only requests with an open emergency flag.
LIST_PARAMETERS = ("q", "area", "emergency") + tuple(FILTER_CHOICES)
MAX_LENGTH = 100
MAX_DESCRIPTION_LENGTH = 2000
REQUEST_VERSION_FIELD = "expected_request_updated_at"
MAX_REQUEST_VERSION_LENGTH = 128
PHONE_FORMAT = re.compile(r"^\+?[0-9 ()-]+$")
MIN_PHONE_DIGITS = 7
MAX_PHONE_DIGITS = 15


def is_valid_phone(value):
    """Allow an optional leading +, spaces, hyphens and brackets, with 7-15 digits."""
    digits = sum(character.isdigit() for character in value)
    return bool(PHONE_FORMAT.match(value)) and (
        MIN_PHONE_DIGITS <= digits <= MAX_PHONE_DIGITS
    )


def validate(data, allowed_fields, required_fields):
    """Return (clean_values, problems) for a submitted request body.

    The caller supplies the fields accepted and required by its operation.
    """
    problems = {}
    clean = {}

    for field in data:
        if field not in allowed_fields:
            problems[field] = "This field is not accepted."

    for field in required_fields:
        if field not in data:
            problems[field] = "This field is required."

    values = {f: data[f] for f in allowed_fields if f in data}
    for field, value in values.items():
        if field in problems:
            continue
        if field == "postcode":
            try:
                clean[field] = canonical_postcode(value)
            except ValueError:
                problems[field] = "Enter a full UK postcode."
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
        problem = unicode_text_problem(value)
        if problem:
            problems[field] = problem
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


def clean_request_values(data, *, creating=False):
    """Validate domain values without producing an HTTP response."""
    if not isinstance(data, dict):
        raise ApplicationError("invalid_request", "Request body must be a JSON object.", 400)
    if not creating and not data:
        raise ApplicationError("invalid_request", "Supply at least one field to update.", 400)
    clean, problems = validate(
        data, CREATE_FIELDS if creating else UPDATE_FIELDS, REQUIRED_FIELDS if creating else (),
    )
    if problems:
        message = "Some fields are missing or invalid." if creating else "Some fields are invalid."
        raise ApplicationError("invalid_request", message, 400, fields=problems)
    return clean


def clean_request_version(value: object) -> str:
    """Accept the reviewed version verbatim for a conditional PATCH or DELETE."""
    if (
        not isinstance(value, str)
        or len(value) > MAX_REQUEST_VERSION_LENGTH
        or not value.strip()
        or unicode_text_problem(value)
    ):
        raise ApplicationError(
            "invalid_request", "Invalid request version.", 400,
            fields={
                REQUEST_VERSION_FIELD: "Send the updated_at of the request as last reviewed."
            },
        )
    return value


def require_current_version(
    current: str, expected: str | None,
    message: str = "The support request changed. Reload the current request.",
) -> None:
    """Compare the stored version exactly within the caller's current transaction."""
    if expected is not None and expected != current:
        raise ApplicationError("request_changed", message, 409)


def clean_location_edit(data):
    """Parse location-specific actions without accepting client coordinates."""
    if not isinstance(data, dict):
        raise ApplicationError("invalid_request", "Request body must be a JSON object.", 400)
    action = data.get("action")
    if action not in ("set", "retry_lookup", "remove"):
        raise ApplicationError("invalid_request", "Choose a valid location action.", 400)
    expected = data.get("expected_request_updated_at")
    if not isinstance(expected, str) or not expected.strip():
        raise ApplicationError(
            "invalid_request", "Send the request version last reviewed.", 400,
            fields={"expected_request_updated_at": "A request version is required."},
        )
    options = {
        key: value for key, value in data.items()
        if key not in ("action", "expected_request_updated_at")
    }
    if action == "set":
        values, problems = validate(options, (*LOCALITY_FIELDS, "postcode"), LOCALITY_FIELDS)
        if problems:
            raise ApplicationError("invalid_request", "Invalid location fields.", 400, fields=problems)
        return action, expected, values
    if options:
        raise ApplicationError("invalid_request", "This action accepts only the reviewed version.", 400)
    return action, expected, {}


def clean_request_filters(parameters):
    """Accept parsed query values as lists so duplicate parameters stay visible."""
    problems, clean = {}, {}
    for name, values in parameters.items():
        if name not in LIST_PARAMETERS:
            problems[name] = "This parameter is not accepted."
        elif len(values) != 1:
            problems[name] = "Supply this parameter only once."
    for name, choices in FILTER_CHOICES.items():
        if name in parameters and name not in problems:
            value = parameters[name][0].strip()
            if value not in choices:
                problems[name] = choices_message(choices)
            else:
                clean[name] = value
    if "emergency" in parameters and "emergency" not in problems:
        if parameters["emergency"][0].strip() != "open":
            problems["emergency"] = "Must be open."
        else:
            clean["emergency"] = "open"
    for name in ("area", "q"):
        if name not in parameters or name in problems:
            continue
        value = parameters[name][0].strip()
        problem = unicode_text_problem(value)
        if problem:
            problems[name] = problem
        elif not value:
            problems[name] = "Must not be blank."
        elif len(value) > MAX_LENGTH:
            problems[name] = f"Must be at most {MAX_LENGTH} characters."
        else:
            clean[name] = value
    if problems:
        raise ApplicationError("invalid_request", "Some search or filter parameters are invalid.",
                               400, fields=problems)
    return clean
