"""Validate Flask's bounded summary download before releasing the original bytes."""

import csv
import json
import re
from datetime import datetime
from io import StringIO


_REQUEST_STATUSES = ("open", "in_progress", "resolved", "cancelled", "unknown")
_REQUEST_CATEGORIES = (
    "cooling_space",
    "welfare_visit",
    "practical_assistance",
    "unknown",
)
_BOOKING_STATUSES = ("active", "cancelled")
_CSV_GROUPS = (
    ("requests", ("total",)),
    ("requests.by_status", _REQUEST_STATUSES),
    ("requests.by_category", _REQUEST_CATEGORIES),
    ("bookings", ("total",)),
    ("bookings.by_status", _BOOKING_STATUSES),
    ("bookings", ("needs_reassignment",)),
)
_ERROR = "Invalid summary report."


def _fields(value, keys):
    if not isinstance(value, dict) or value.keys() != set(keys):
        raise ValueError(_ERROR)


def _parse_count(text):
    # The Flask writer emits unsigned decimal counts from SQLite's signed range.
    if not re.fullmatch(r"0|[1-9][0-9]{0,18}", text):
        raise ValueError(_ERROR)
    count = int(text)
    if count > 2**63 - 1:
        raise ValueError(_ERROR)
    return count


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError(_ERROR)
    return result


def _reject_number(_text):
    raise ValueError(_ERROR)


def _json_summary(text):
    report = json.loads(
        text,
        object_pairs_hook=_unique_object,
        parse_int=_parse_count,
        parse_constant=_reject_number,
        parse_float=_reject_number,
    )
    _fields(report, ("generated_at", "requests", "bookings"))
    stamp = report["generated_at"]
    if not isinstance(stamp, str) or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z", stamp
    ):
        raise ValueError(_ERROR)
    datetime.fromisoformat(stamp)
    return report


def _csv_summary(text):
    rows = csv.reader(StringIO(text, newline=""), strict=True)
    if next(rows, None) != ["metric", "category", "count"]:
        raise ValueError(_ERROR)
    report = {"requests": {}, "bookings": {}}
    for metric, labels in _CSV_GROUPS:
        section, _, subgroup = metric.partition(".")
        target = report[section]
        if subgroup:
            target[subgroup] = {}
            target = target[subgroup]
        for label in labels:
            row = next(rows, None)
            if row is None or len(row) != 3 or row[:2] != [metric, label]:
                raise ValueError(_ERROR)
            target[label] = _parse_count(row[2])
    if next(rows, None) is not None:
        raise ValueError(_ERROR)
    return report


def validate_report(body: bytes, report_format: str) -> None:
    """Raise a content-free ValueError unless the entire download is valid."""
    try:
        text = body.decode("utf-8")
        if report_format == "json":
            report = _json_summary(text)
        elif report_format == "csv":
            report = _csv_summary(text)
        else:
            raise ValueError(_ERROR)
    except (ValueError, RecursionError, csv.Error):
        raise ValueError(_ERROR) from None

    requests = report["requests"]
    bookings = report["bookings"]
    _fields(requests, ("total", "by_status", "by_category"))
    _fields(bookings, ("total", "by_status", "needs_reassignment"))
    for group, names, total in (
        (requests["by_status"], _REQUEST_STATUSES, requests["total"]),
        (requests["by_category"], _REQUEST_CATEGORIES, requests["total"]),
        (bookings["by_status"], _BOOKING_STATUSES, bookings["total"]),
    ):
        _fields(group, names)
        if type(total) is not int or any(type(n) is not int for n in group.values()):
            raise ValueError(_ERROR)
        if sum(group.values()) != total:
            raise ValueError(_ERROR)
    flagged = bookings["needs_reassignment"]
    if type(flagged) is not int or flagged > bookings["by_status"]["active"]:
        raise ValueError(_ERROR)
