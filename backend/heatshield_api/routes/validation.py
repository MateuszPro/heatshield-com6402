
# Shared API Validation Utilities.
# These functions validate record IDs used by Flask routes.
# They reject invalid, negative or oversized identifiers.
# IDs must fit the supported SQLite integer range.
# Shared validation keeps behaviour consistent across APIs.


MAX_RECORD_ID = 9223372036854775807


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
