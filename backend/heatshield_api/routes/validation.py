# This file shares ID validation between booking and centre write routes.
# IDs must fit SQLite's positive signed 64-bit integer range.

MAX_RECORD_ID = 9223372036854775807


def is_valid_id(value):
    """Check that an ID is an integer in the supported range."""
    return type(value) is int and 1 <= value <= MAX_RECORD_ID
