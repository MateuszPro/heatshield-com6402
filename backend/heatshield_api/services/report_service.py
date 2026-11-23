
# This service calculates operational statistics for HeatShield.
# It counts support requests by category and status.
# It also summarises bookings and reassignment requirements.
# All figures come from one consistent SQLite read snapshot.
# Only aggregated information is returned, without personal data.
# The service does not modify any database records.




from datetime import datetime, timezone

from sqlalchemy import case, func, select

from ..db import get_session, transaction
from ..models import Booking, SupportRequest


REQUEST_STATUSES = ("open", "in_progress", "resolved", "cancelled", "unknown")
REQUEST_CATEGORIES = ("cooling_space", "welfare_visit", "practical_assistance", "unknown")
BOOKING_STATUSES = ("active", "cancelled")


class ReportService:
    """Read the current aggregate state without changing any business record."""

    def summary(self):
        """Compute and detach all report values from one explicit read transaction."""
        session = get_session()
        if session.in_transaction():
            raise RuntimeError("Report generation requires a free connection.")

        with transaction(session, write=False):
            # Count only visible requests in every status/category bucket.
            # Read them directly so historical bookings cannot multiply them.
            grouped_requests = session.execute(select(
                SupportRequest.status, SupportRequest.category, func.count().label("total"),
            ).where(SupportRequest.deleted_at.is_(None))
              .group_by(SupportRequest.status, SupportRequest.category))
            request_counts = {
                "total": 0,
                "by_status": dict.fromkeys(REQUEST_STATUSES, 0),
                "by_category": dict.fromkeys(REQUEST_CATEGORIES, 0),
            }
            for row in grouped_requests:
                status = row.status if row.status in REQUEST_STATUSES else "unknown"
                category = row.category if row.category in REQUEST_CATEGORIES else "unknown"
                request_counts["total"] += row.total
                request_counts["by_status"][status] += row.total
                request_counts["by_category"][category] += row.total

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
                "generated_at": datetime.now(timezone.utc).isoformat(
                    timespec="milliseconds"
                ).replace("+00:00", "Z"),
                "requests": request_counts,
                "bookings": {
                    "total": bookings.total,
                    "by_status": {status: getattr(bookings, status) for status in BOOKING_STATUSES},
                    "needs_reassignment": bookings.flagged,
                },
            }
            return summary
