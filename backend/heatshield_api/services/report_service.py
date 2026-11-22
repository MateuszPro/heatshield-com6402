# This file calculates aggregate request and booking counts for staff reports.
# Every count comes from one SQLite read snapshot without loading resident data.
# The returned summary contains only fixed buckets, counts and a server timestamp.

from datetime import datetime, timezone

from ..db import get_db


REQUEST_STATUSES = ("open", "in_progress", "resolved", "cancelled", "unknown")
REQUEST_CATEGORIES = ("cooling_space", "welfare_visit", "practical_assistance", "unknown")
BOOKING_STATUSES = ("active", "cancelled")


class ReportService:
    """Read the current aggregate state without changing any business record."""

    def summary(self):
        """Compute and detach all report values from one explicit read transaction."""
        db = get_db()
        if db.in_transaction:
            raise RuntimeError("Report generation requires a free connection.")

        db.execute("BEGIN")
        try:
            # Read requests directly so historical bookings cannot multiply them.
            grouped_requests = db.execute(
                "SELECT status, category, COUNT(*) AS total "
                "FROM support_requests GROUP BY status, category"
            ).fetchall()
            request_counts = {
                "total": 0,
                "by_status": dict.fromkeys(REQUEST_STATUSES, 0),
                "by_category": dict.fromkeys(REQUEST_CATEGORIES, 0),
            }
            for row in grouped_requests:
                status = row["status"] if row["status"] in REQUEST_STATUSES else "unknown"
                category = row["category"] if row["category"] in REQUEST_CATEGORIES else "unknown"
                request_counts["total"] += row["total"]
                request_counts["by_status"][status] += row["total"]
                request_counts["by_category"][category] += row["total"]

            # Only active flagged bookings require operational reassignment.
            bookings = db.execute(
                "SELECT COUNT(*) AS total, "
                "COALESCE(SUM(status = 'active'), 0) AS active, "
                "COALESCE(SUM(status = 'cancelled'), 0) AS cancelled, "
                "COALESCE(SUM(status = 'active' AND needs_reassignment = 1), 0) AS flagged "
                "FROM bookings"
            ).fetchone()
            summary = {
                "generated_at": datetime.now(timezone.utc).isoformat(
                    timespec="milliseconds"
                ).replace("+00:00", "Z"),
                "requests": request_counts,
                "bookings": {
                    "total": bookings["total"],
                    "by_status": {status: bookings[status] for status in BOOKING_STATUSES},
                    "needs_reassignment": bookings["flagged"],
                },
            }
            db.commit()
            return summary
        except Exception:
            db.rollback()
            raise
