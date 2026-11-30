"""Pure input validation shared by services and HTTP routes."""

from backend.validation import MAX_RECORD_ID, is_valid_id, parse_path_id

__all__ = ["MAX_RECORD_ID", "is_valid_id", "parse_path_id", "unicode_text_problem"]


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
