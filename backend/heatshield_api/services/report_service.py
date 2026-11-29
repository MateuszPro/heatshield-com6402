"""Calculate operational reports in the caller's request-local SQLite database."""

from datetime import date, timedelta
import unicodedata

from sqlalchemy import LargeBinary, case, cast, func, select

from backend.report_metrics import area_key, occupancy_percent, whole_percent
from backend.timestamps import parse_utc, utc_now

from ..db import get_session, transaction
from ..models import Booking, SupportRequest
from ..request_values import CATEGORIES, OPEN_REQUEST_STATUSES, STATUSES
from .centre_service import centre_usage


REQUEST_STATUSES = (*STATUSES, "unknown")
REQUEST_CATEGORIES = (*CATEGORIES, "unknown")
BOOKING_STATUSES = ("active", "cancelled")


def _request_breakdown(session):
    """Group visible requests directly so historical bookings cannot multiply them."""
    grouped = session.execute(
        select(
            SupportRequest.status, SupportRequest.category, func.count().label("total")
        )
        .where(SupportRequest.deleted_at.is_(None))
        .group_by(SupportRequest.status, SupportRequest.category)
    )
    statuses = dict.fromkeys(REQUEST_STATUSES, 0)
    categories = {key: {"total": 0, "outstanding": 0} for key in REQUEST_CATEGORIES}
    for row in grouped:
        status = row.status if row.status in STATUSES else "unknown"
        category = row.category if row.category in CATEGORIES else "unknown"
        statuses[status] += row.total
        categories[category]["total"] += row.total
        if status in OPEN_REQUEST_STATUSES:
            categories[category]["outstanding"] += row.total
    return statuses, categories


def _kpis(statuses):
    total = sum(statuses.values())
    outstanding = sum(statuses[key] for key in OPEN_REQUEST_STATUSES)
    non_cancelled = total - statuses["cancelled"]
    completed = statuses["resolved"]
    return {
        "total": total,
        "open": statuses["open"],
        "in_progress": statuses["in_progress"],
        "outstanding": outstanding,
        "completed": completed,
        "cancelled": statuses["cancelled"],
        "non_cancelled": non_cancelled,
        "open_percent": whole_percent(statuses["open"], outstanding, empty=0),
        "resolution_percent": whole_percent(completed, non_cancelled, empty=None),
    }


def _area_demand(session):
    # Aggregate raw spellings in SQLite; fold only distinct locality pairs in Python.
    grouped = session.execute(
        select(
            SupportRequest.town_city,
            SupportRequest.area,
            func.count().label("total"),
            func.sum(
                case((SupportRequest.status.in_(OPEN_REQUEST_STATUSES), 1), else_=0)
            ).label("outstanding"),
        )
        .where(SupportRequest.deleted_at.is_(None))
        .group_by(SupportRequest.town_city, SupportRequest.area)
    )
    areas = {}
    for town, area, total, outstanding in grouped:
        labels = tuple(
            unicodedata.normalize("NFC", (part or "").strip()) for part in (town, area)
        )
        key = area_key(*labels)
        if key not in areas:
            areas[key] = {
                "town_city": labels[0] or None,
                "area": labels[1] or None,
                "total": 0,
                "outstanding": 0,
            }
        entry = areas[key]
        # Choose a deterministic display spelling without touching any request.
        entry["town_city"] = min(entry["town_city"] or "", labels[0]) or None
        entry["area"] = min(entry["area"] or "", labels[1]) or None
        entry["total"] += total
        entry["outstanding"] += outstanding
    return [
        areas[key] for key in sorted(areas, key=lambda k: (-areas[k]["outstanding"], k))
    ]


def _creation_instant(value):
    text = value.decode("utf-8") if value is not None else ""
    # ISO dates (including week dates) have no colon. datetime.fromisoformat
    # silently supplies midnight for them, which cannot establish a creation age.
    if ":" not in text:
        try:
            date.fromisoformat(text)
        except ValueError:
            pass  # A compact date-time may still contain a clock time.
        else:
            raise ValueError("Missing creation time")
    return parse_utc(text)


def _outstanding_age(session, as_of):
    timestamps = session.scalars(
        # Read bytes so malformed legacy UTF-8 excludes just its own row.
        select(cast(SupportRequest.created_at, LargeBinary))
        .where(
            SupportRequest.deleted_at.is_(None),
            SupportRequest.status.in_(OPEN_REQUEST_STATUSES),
        )
        .execution_options(yield_per=512)
    )
    count = excluded = 0
    total_us = oldest_us = 0
    for value in timestamps:
        try:
            elapsed = as_of - _creation_instant(value)
        except (TypeError, ValueError, OverflowError):
            excluded += 1
            continue
        if elapsed.days < 0:
            excluded += 1
            continue
        microseconds = elapsed // timedelta(microseconds=1)
        count += 1
        total_us += microseconds
        oldest_us = max(oldest_us, microseconds)
    return {
        "sample_count": count,
        "excluded_count": excluded,
        "mean_seconds": total_us // (count * 1_000_000) if count else None,
        "oldest_seconds": oldest_us // 1_000_000 if count else None,
    }


class ReportService:
    """Read the current aggregate state without changing any business record."""

    def demand(self):
        session = get_session()
        with transaction(session, write=False):
            statuses, categories = _request_breakdown(session)
            # A deferred SQLite BEGIN establishes its snapshot on this first read.
            generated_at = utc_now()
            return {
                "generated_at": generated_at,
                "kpis": _kpis(statuses),
                "categories": categories,
                "areas": _area_demand(session),
                "age": _outstanding_age(session, parse_utc(generated_at)),
            }

    def occupancy(self):
        session = get_session()
        with transaction(session, write=False):
            centres = []
            for centre, active, available in centre_usage(session, occupancy_only=True):
                centres.append(
                    {
                        "id": centre.id,
                        "name": centre.name,
                        "is_open": centre.is_open,
                        "capacity": centre.capacity,
                        "active_bookings": active,
                        "available_places": available,
                        "occupancy_percent": occupancy_percent(active, centre.capacity),
                        "over_capacity": active > centre.capacity,
                    }
                )
            return {"generated_at": utc_now(), "centres": centres}

    def summary(self):
        """Compute and detach all report values from one explicit read transaction."""
        session = get_session()
        if session.in_transaction():
            raise RuntimeError("Report generation requires a free connection.")

        with transaction(session, write=False):
            statuses, categories = _request_breakdown(session)
            request_counts = {
                "total": sum(statuses.values()), "by_status": statuses,
                "by_category": {key: counts["total"] for key, counts in categories.items()},
            }

            # Preserve all booking history independently of request visibility.
            # Only active flagged bookings require operational reassignment.
            bookings = session.execute(select(
                func.count().label("total"),
                func.coalesce(func.sum(case((Booking.status == "active", 1), else_=0)), 0).label("active"),
                func.coalesce(func.sum(case((Booking.status == "cancelled", 1), else_=0)), 0).label("cancelled"),
                func.coalesce(func.sum(case((
                    (Booking.status == "active") & Booking.needs_reassignment.is_(True), 1
                ), else_=0)), 0).label("flagged"),
            ).select_from(Booking)).one()
            summary = {
                "generated_at": utc_now(),
                "requests": request_counts,
                "bookings": {
                    "total": bookings.total,
                    "by_status": {status: getattr(bookings, status) for status in BOOKING_STATUSES},
                    "needs_reassignment": bookings.flagged,
                },
            }
            return summary
