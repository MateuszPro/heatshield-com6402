"""Validate the two aggregate report contracts before rendering the staff dashboard."""

from datetime import datetime
from functools import partial
import re

from backend.report_metrics import (
    area_key,
    available_places,
    occupancy_percent,
    whole_percent,
)

from .api import APIError, request_json
from .api_tokens import issue_booking_token, issue_request_token
from .forms import CATEGORIES


def _require(condition):
    if not condition:
        raise APIError("invalid_api_response", "Invalid aggregate report.", 502)


def _fields(row, names):
    _require(isinstance(row, dict) and row.keys() == set(names.split()))


def _count(value):
    return type(value) is int and 0 <= value <= 2**63 - 1


def _label(value):
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _snapshot(report):
    stamp = report["generated_at"]
    _require(
        isinstance(stamp, str)
        and re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z", stamp
        )
    )
    try:
        return datetime.fromisoformat(stamp)
    except ValueError as error:
        raise APIError(
            "invalid_api_response", "Invalid report timestamp.", 502
        ) from error


def _group(row):
    _require(
        _count(row["total"])
        and _count(row["outstanding"])
        and row["outstanding"] <= row["total"]
    )


def _duration(seconds):
    if seconds is None:
        return "Not available"
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    parts = [(days, "d"), (hours, "h"), (minutes, "min"), (seconds, "s")]
    return " ".join(f"{n} {unit}" for n, unit in parts if n) or "0 s"


def fetch_demand(user):
    report = request_json(
        user,
        "/api/reports/demand",
        expected_status=200,
        token_issuer=partial(issue_request_token, read_only=True),
    )
    _fields(report, "generated_at kpis categories areas age")
    snapshot = _snapshot(report)
    k = report["kpis"]
    _fields(
        k,
        "total open in_progress completed cancelled outstanding non_cancelled open_percent resolution_percent",
    )
    _require(
        all(_count(value) for key, value in k.items() if key != "resolution_percent")
    )
    _require(
        k["open"] + k["in_progress"] == k["outstanding"]
        and k["non_cancelled"] + k["cancelled"] == k["total"]
        and k["outstanding"] + k["completed"] <= k["non_cancelled"]
    )
    expected_open = whole_percent(k["open"], k["outstanding"], empty=0)
    _require(k["open_percent"] == expected_open)
    resolution = k["resolution_percent"]
    if k["non_cancelled"]:
        _require(
            _count(resolution)
            and resolution
            == whole_percent(k["completed"], k["non_cancelled"], empty=None)
        )
    else:
        _require(resolution is None)

    labels = dict((*CATEGORIES, ("unknown", "Unknown category")))
    categories = report["categories"]
    _require(isinstance(categories, dict) and categories.keys() == labels.keys())
    for group in categories.values():
        _fields(group, "total outstanding")
        _group(group)
    areas = report["areas"]
    _require(isinstance(areas, list))
    identities = set()
    for area in areas:
        _fields(area, "town_city area total outstanding")
        _group(area)
        _require(area["total"] > 0)
        components = (area["town_city"], area["area"])
        _require(all(value is None or _label(value) for value in components))
        key = area_key(*components)
        _require(key not in identities)
        identities.add(key)
    for field in ("total", "outstanding"):
        _require(
            sum(row[field] for row in areas) == k[field]
            and sum(row[field] for row in categories.values()) == k[field]
        )

    age = report["age"]
    _fields(age, "sample_count excluded_count mean_seconds oldest_seconds")
    sample = age["sample_count"]
    _require(
        _count(sample)
        and _count(age["excluded_count"])
        and sample + age["excluded_count"] == k["outstanding"]
    )
    mean, oldest = age["mean_seconds"], age["oldest_seconds"]
    if sample:
        _require(_count(mean) and _count(oldest) and oldest // sample <= mean <= oldest)
    else:
        _require(mean is None and oldest is None)

    return {
        **report,
        "snapshot": snapshot,
        "mean_label": _duration(mean),
        "oldest_label": _duration(oldest),
        "category_rows": [
            {"label": label, **categories[key]} for key, label in labels.items()
        ],
    }


def fetch_occupancy(user):
    report = request_json(
        user,
        "/api/reports/occupancy",
        expected_status=200,
        token_issuer=partial(issue_booking_token, read_only=True),
    )
    _fields(report, "generated_at centres")
    snapshot = _snapshot(report)
    _require(isinstance(report["centres"], list))
    seen = set()
    for centre in report["centres"]:
        _fields(
            centre,
            "id name is_open capacity active_bookings available_places occupancy_percent over_capacity",
        )
        identifier = centre["id"]
        _require(_count(identifier) and identifier > 0 and identifier not in seen)
        seen.add(identifier)
        _require(_label(centre["name"]) and type(centre["is_open"]) is bool)
        capacity, active, free = (
            centre[key] for key in ("capacity", "active_bookings", "available_places")
        )
        _require(all(_count(n) for n in (capacity, active, free)))
        _require(centre["over_capacity"] is (active > capacity))
        _require(free == available_places(capacity, active, bookable=centre["is_open"]))
        percent = centre["occupancy_percent"]
        if capacity:
            _require(
                type(percent) in (int, float)
                and percent == occupancy_percent(active, capacity)
            )
        else:
            _require(percent is None)
    return {**report, "snapshot": snapshot}
