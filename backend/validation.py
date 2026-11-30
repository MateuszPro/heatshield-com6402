"""Record identifiers and opening hours shared by API, storage and audit contracts."""

import re


MAX_RECORD_ID = 9223372036854775807
_OPENING_HOURS = re.compile(
    r"(?:[01][0-9]|2[0-3]):[0-5][0-9]-(?:[01][0-9]|2[0-3]):[0-5][0-9]"
)


def valid_opening_hours(value: object) -> bool:
    return type(value) is str and _OPENING_HOURS.fullmatch(value) is not None


def is_valid_id(value):
    """Check that an ID is an integer in the supported range."""
    return type(value) is int and 1 <= value <= MAX_RECORD_ID


def parse_path_id(value):
    """Read a positive ASCII ID without converting an oversized integer."""
    if not value or not value.isascii() or not value.isdecimal():
        return None
    significant = value.lstrip("0")
    maximum = str(MAX_RECORD_ID)
    if (
        not significant
        or len(significant) > len(maximum)
        or (len(significant) == len(maximum) and significant > maximum)
    ):
        return None
    return int(significant)


def parse_canonical_id(value: object) -> int | None:
    """Read the exact positive decimal form Django uses for verified staff IDs."""
    if type(value) is not str or not 1 <= len(value) <= 19 or value[0] == "0":
        return None
    return parse_path_id(value)
