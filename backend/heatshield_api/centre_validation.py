"""Pure centre input rules shared by lifecycle operations."""

from backend.centre_location import LOCATION_FIELDS

from .errors import ApplicationError
from .models import format_opening_hours, optional_text, parse_opening_hours
from .validation import MAX_RECORD_ID, unicode_text_problem

CENTRE_FIELDS = ("name", "capacity", "area", "opening_hours")
CONFIRMATION_FIELDS = ("location_confirmed", "lookup_receipt", "expected_location")
CENTRE_INPUT_FIELDS = (*CENTRE_FIELDS, *LOCATION_FIELDS, *CONFIRMATION_FIELDS)


def clean_centre_values(data, *, creating=False):
    """Validate all supplied fields before a caller changes any stored value."""
    if not isinstance(data, dict):
        raise ApplicationError(
            "invalid_request", "Request body must be a JSON object.", 400
        )
    if not creating and not data:
        raise ApplicationError(
            "invalid_request", "Supply at least one field to update.", 400
        )
    problems = {
        key: "This field is not accepted."
        for key in data
        if key not in CENTRE_INPUT_FIELDS
    }
    clean = {}
    if creating:
        for field in ("name", "capacity"):
            if field not in data:
                problems[field] = "This field is required."
    for field in CENTRE_FIELDS:
        if field not in data:
            continue
        value = data[field]
        if field == "name":
            if not isinstance(value, str):
                problems[field] = "Must be text."
            elif problem := unicode_text_problem(value):
                problems[field] = problem
            elif not value.strip():
                problems[field] = "Must not be blank."
            elif len(value.strip()) > 100:
                problems[field] = "Must be at most 100 characters."
            else:
                clean[field] = value.strip()
        elif field == "capacity":
            if type(value) is not int or not 0 <= value <= MAX_RECORD_ID:
                problems[field] = f"Must be an integer from 0 to {MAX_RECORD_ID}."
            else:
                clean[field] = value
        else:
            try:
                clean[field] = (
                    optional_text(value, field, 100)
                    if field == "area"
                    else format_opening_hours(*parse_opening_hours(value))
                )
            except ValueError as error:
                problems[field] = str(error)
    if problems:
        raise ApplicationError(
            "invalid_request",
            "Some centre fields are missing or invalid.",
            400,
            fields=problems,
        )
    return clean


def clean_archive_filter(parameters):
    """Accept exactly one explicit lowercase boolean; keep ordinary lists operational."""
    if not parameters:
        return False
    if set(parameters) != {"archived"} or parameters["archived"] not in (
        ["true"],
        ["false"],
    ):
        raise ApplicationError(
            "invalid_request", "Use archived=true or archived=false only once.", 400
        )
    return parameters["archived"] == ["true"]
