# Shared presentation helpers for Django staff pages.
# Timestamps are shown in UK local time and API failures map to page statuses.

from datetime import timezone as datetime_timezone
from zoneinfo import ZoneInfo

from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .api import APIUnavailable


def uk_timestamp(value):
    """Return a parsed API timestamp in UK local time, or None."""
    try:
        parsed = parse_datetime(value)
        if parsed is None:
            return None
        if timezone.is_naive(parsed):
            parsed = timezone.make_aware(parsed, datetime_timezone.utc)
        return parsed.astimezone(ZoneInfo("Europe/London"))
    except (ValueError, OverflowError):
        return None


def status_for_api_error(error):
    """Map a Flask client error to a safe Django response status."""
    if isinstance(error, APIUnavailable):
        return 503
    if error.status == 404:
        return 404
    if error.status in (400, 401, 403, 409):
        return error.status
    return 502
