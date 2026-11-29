"""Shared validation for UK unit postcodes and WGS84 centre coordinates."""

import re


LOCATION_FIELDS = ("address", "postcode", "latitude", "longitude", "location_source")


# UK outward/inward letter positions, including the exceptional GIR 0AA.
_POSTCODE = re.compile(
    r"(?:(GIR) *(0AA)|"
    r"([A-PR-UWYZ][0-9](?:[0-9]|[A-HJKPSTUW])?|"
    r"[A-PR-UWYZ][A-HK-Y][0-9](?:[0-9]|[ABEHMNPRV-Y])?) *"
    r"([0-9][ABD-HJLNP-UW-Z]{2}))"
)


def canonical_postcode(value):
    """Return a canonical full UK unit postcode, or None for an optional blank."""
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > 32 or not value.isascii():
        raise ValueError("Use a full UK postcode, up to 32 input characters.")
    value = value.strip()
    if not value:
        return None
    match = _POSTCODE.fullmatch(value.upper())
    if not match:
        raise ValueError("Enter a full UK unit postcode.")
    return " ".join(part for part in match.groups() if part is not None)


def coordinate(value, field):
    """Check the JSON number and inclusive geometric range before conversion."""
    limit = {"latitude": 90, "longitude": 180}[field]
    if type(value) not in (int, float) or not -limit <= value <= limit:
        raise ValueError(f"{field} must be a finite number from {-limit} to {limit}.")
    return float(value)
