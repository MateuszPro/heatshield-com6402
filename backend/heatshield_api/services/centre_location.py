"""Apply geographical edits to the centre state read under its write lock."""

from backend.centre_location import LOCATION_FIELDS, canonical_postcode, coordinate

from ..centre_validation import CONFIRMATION_FIELDS
from ..errors import ApplicationError
from ..models import optional_text
from .geocoding import verify_receipt


PAIR = ("latitude", "longitude")
CONTEXT = ("address", "postcode")


def _reject(field, message):
    raise ApplicationError(
        "invalid_request",
        "Some centre fields are missing or invalid.",
        400,
        fields={field: message},
    )


def _context_fields(data, *, error_field=None):
    result = {}
    for field in CONTEXT:
        if field in data:
            try:
                result[field] = (
                    canonical_postcode(data[field])
                    if field == "postcode"
                    else optional_text(data[field], field, 250)
                )
            except ValueError as error:
                _reject(error_field or field, str(error))
    return result


def _require_match(previous, centre):
    if any(value != getattr(centre, field) for field, value in previous.items()):
        raise ApplicationError(
            "stale_location",
            "The centre location has changed. Reload the centre and confirm again.",
            409,
        )


def _check_context(expected, centre):
    if not isinstance(expected, dict) or set(expected) != set(CONTEXT):
        _reject("expected_location", "Supply the previously read address and postcode.")
    _require_match(_context_fields(expected), centre)


def _check_removal(data, centre):
    """Compare the full reviewed location before clearing it under the write lock."""
    if "expected_location" not in data:
        if centre.latitude is None:
            return
        _reject("expected_location", "Supply the complete previously read location.")

    previous = data["expected_location"]
    if not isinstance(previous, dict) or set(previous) != set(LOCATION_FIELDS):
        _reject("expected_location", "Supply the complete previously read location.")
    context = _context_fields(previous, error_field="expected_location")
    source = previous["location_source"]
    if any(previous[field] is not None for field in (*PAIR, "location_source")):
        if source not in ("manual", "postcode") or (
            source == "postcode" and context["postcode"] is None
        ):
            _reject(
                "expected_location", "Supply a valid previously read location source."
            )
        for field in PAIR:
            try:
                coordinate(previous[field], field)
            except ValueError as error:
                _reject("expected_location", str(error))

    # Compared as read: editing inputs may be normalised, a snapshot may not.
    _require_match(previous, centre)


def _reject_unused(data, fields):
    for field in fields:
        if field in data:
            _reject(field, "This field is not applicable to the submitted location.")


def location_changes(data, centre=None):
    """Return only persisted fields. A caller editing a centre must hold its write lock."""
    edits = _context_fields(data)
    empty_pair = {"latitude": None, "longitude": None, "location_source": None}
    if not any(key in data for key in PAIR):
        _reject_unused(data, ("location_source", *CONFIRMATION_FIELDS))
        if centre is not None and any(
            value != getattr(centre, field) for field, value in edits.items()
        ):
            edits.update(empty_pair)
        return edits

    if not all(key in data for key in PAIR):
        _reject("latitude", "Supply latitude and longitude together.")
    if all(data[key] is None for key in PAIR):
        if data.get("location_source") is not None:
            _reject("location_source", "Clear the source when removing coordinates.")
        _reject_unused(data, ("location_confirmed", "lookup_receipt"))
        if centre is None:
            _reject_unused(data, ("expected_location",))
        else:
            _check_removal(data, centre)
        return {**edits, **empty_pair}

    for field in PAIR:
        try:
            edits[field] = coordinate(data[field], field)
        except ValueError as error:
            _reject(field, str(error))
    if data.get("location_confirmed") is not True:
        _reject("location_confirmed", "Explicitly confirm the coordinates.")
    source = data.get("location_source")
    if source not in ("manual", "postcode"):
        _reject(
            "location_source", "Choose manual or postcode for a confirmed location."
        )
    if centre is None:
        _reject_unused(data, ("expected_location",))
    else:
        _check_context(data.get("expected_location"), centre)
    if source == "postcode":
        postcode = edits.get("postcode", getattr(centre, "postcode", None))
        if not postcode:
            _reject(
                "postcode", "A postcode is required for postcode-derived coordinates."
            )
        verify_receipt(
            data.get("lookup_receipt"), postcode, edits["latitude"], edits["longitude"]
        )
    else:
        _reject_unused(data, ("lookup_receipt",))
    return {**edits, "location_source": source}
