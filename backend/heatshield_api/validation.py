"""Pure input validation shared by services and HTTP routes."""

MAX_RECORD_ID = 9223372036854775807


def unicode_text_problem(value):
    """Reject NUL and unencodable text without altering legitimate Unicode.

    Callers keep their own type, null, blank and length policies. This check
    neither strips text nor restricts scripts, punctuation or formatting.
    """
    if "\x00" in value:
        return "Must not contain NUL characters."
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return "Must contain valid Unicode text."
    return None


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
