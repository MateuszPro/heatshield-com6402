"""UTC timestamp formatting and per-record versions, without framework imports."""

from datetime import datetime, timedelta, timezone


def _format_utc(value):
    return (
        value.astimezone(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def utc_now():
    """Return the current UTC millisecond timestamp, without advancing a version."""
    return _format_utc(datetime.now(timezone.utc))


def parse_utc(value):
    """Read an ISO timestamp, interpreting historical naive values as UTC."""
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def next_version(previous):
    """Return a UTC millisecond version strictly later than the stored timestamp.

    Historical naive values mean UTC. Compare the complete historical precision
    before choosing the next representable millisecond, even after clock rollback.
    Invalid or unrepresentable values raise rather than silently repairing history.
    """
    now = datetime.now(timezone.utc)
    now = now.replace(microsecond=now.microsecond // 1000 * 1000)
    stored = parse_utc(previous)
    if now <= stored:
        now = stored.replace(microsecond=stored.microsecond // 1000 * 1000) + timedelta(
            milliseconds=1
        )
    return _format_utc(now)
