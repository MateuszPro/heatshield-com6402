"""Audit query parameters shared by the API and its Django consumer."""

from datetime import date, timedelta
from operator import eq, ge, lt, ne

from backend.audit_values import AUDIT_ACTIONS
from backend.validation import MAX_RECORD_ID, parse_canonical_id


DEFAULT_PAGE_SIZE = 25
MAX_PAGE_SIZE = 100
MAX_QUERY_BYTES = 2048
MAX_PAGE = 2**31 - 1
ENTITY_TYPES = frozenset(entity for entity, _ in AUDIT_ACTIONS.values())
_CHOICES = {"action": AUDIT_ACTIONS, "entity_type": ENTITY_TYPES}
_MAXIMA = {
    "entity_id": MAX_RECORD_ID,
    "staff_user_id": MAX_RECORD_ID,
    "page": MAX_PAGE,
    "page_size": MAX_PAGE_SIZE,
}
_DATES = {"start_date", "end_date"}
_PARAMETERS = _CHOICES.keys() | _MAXIMA.keys() | _DATES


def parse_audit_id(value: str, maximum: int = MAX_RECORD_ID) -> int:
    """Parse a canonical, positive ASCII integer before binding it to SQLite."""
    number = parse_canonical_id(value)
    if number is None or number > maximum:
        raise ValueError("Enter a positive whole number in the supported range.")
    return number


def parse_audit_query(parameters: dict) -> dict:
    """Consume uncollapsed query values. Messages never contain rejected input."""
    if not isinstance(parameters, dict) or parameters.keys() - _PARAMETERS:
        raise ValueError("Unknown audit filter.")
    clean = {"page": 1, "page_size": DEFAULT_PAGE_SIZE}
    for name, values in parameters.items():
        if not isinstance(values, list) or len(values) != 1:
            raise ValueError("Supply each audit parameter only once.")
        value = values[0]
        if not isinstance(value, str) or len(value) > 64:
            raise ValueError("Invalid audit parameter.")
        if value == "" and name not in {"page", "page_size"}:
            continue
        if name in _CHOICES and value not in _CHOICES[name]:
            raise ValueError("Choose a supported audit action or entity type.")
        if name in _MAXIMA:
            number = parse_audit_id(value, _MAXIMA[name])
            value = value if name == "staff_user_id" else number
        if name in _DATES:
            try:
                if date.fromisoformat(value).isoformat() != value:
                    raise ValueError
            except ValueError:
                raise ValueError("Enter a valid date in YYYY-MM-DD format.") from None
        clean[name] = value
    if (
        "start_date" in clean
        and "end_date" in clean
        and clean["start_date"] > clean["end_date"]
    ):
        raise ValueError("Start date must be on or before end date.")
    return clean


def audit_filter_terms(query: dict):
    """Yield fixed comparisons for both SQL selection and response verification.

    Both boundaries compare normalised UTC instants at microsecond precision.
    Only these named metadata fields can be selected by an audit query.
    """
    for field in ("action", "entity_type", "entity_id", "staff_user_id"):
        if field in query:
            yield field, eq, query[field]
    if "start_date" in query:
        yield "created_at", ge, query["start_date"] + "T00:00:00.000000Z"
    if "end_date" in query:
        end = date.fromisoformat(query["end_date"])
        if end == date.max:
            yield "created_at", ne, None
        else:
            tomorrow = (end + timedelta(days=1)).isoformat()
            yield "created_at", lt, tomorrow + "T00:00:00.000000Z"
