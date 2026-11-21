# This file contains the main booking business logic.
# It creates, retrieves, filters and cancels bookings.
# It checks business rules before changing database records.
# It uses SQLite transactions to protect booking changes.
# Flask and AI approval can use the same booking service.

from datetime import datetime, timedelta, timezone

from ..db import get_db


def _booking_timestamp(previous=None):
    """Return UTC milliseconds, advancing beyond a previous stored time."""
    now = datetime.now(timezone.utc)
    now = now.replace(microsecond=now.microsecond // 1000 * 1000)
    if previous is not None:
        previous_time = datetime.fromisoformat(previous)
        if now <= previous_time:
            now = previous_time.replace(
                microsecond=previous_time.microsecond // 1000 * 1000
            ) + timedelta(milliseconds=1)
    return now.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace(
        "+00:00", "Z"
    )


class BookingError(Exception):
    """Represent a booking error with an HTTP status and code."""

    def __init__(self, code, message, http_status):
        super().__init__(message)
        self.code = code
        self.http_status = http_status


class BookingService:
    """Manage cooling-space bookings using shared validation rules."""

    def create_booking(self, request_id, centre_id):
        """Validate a booking and save it if a place is available."""

        db = get_db()

        try:
            # Lock the database for this write transaction.
            db.execute("BEGIN IMMEDIATE")

            # Check that the support request exists.
            support_request = db.execute(
                "SELECT id, category, status FROM support_requests WHERE id = ?",
                (request_id,),
            ).fetchone()

            if support_request is None:
                raise BookingError(
                    "request_not_found",
                    "Support request does not exist.",
                    404,
                )

            # Only cooling-space requests can have a centre booking.
            if support_request["category"] != "cooling_space":
                raise BookingError(
                    "request_not_cooling_space",
                    "This request is not for cooling-space assistance.",
                    409,
                )

            if support_request["status"] not in ("open", "in_progress"):
                raise BookingError(
                    "request_not_bookable",
                    "Only open or in-progress support requests can be booked.",
                    409,
                )

            # Check that the selected centre exists and is open.
            centre = db.execute(
                "SELECT id, capacity, is_open FROM cooling_centres WHERE id = ?",
                (centre_id,),
            ).fetchone()

            if centre is None:
                raise BookingError(
                    "centre_not_found",
                    "Cooling centre does not exist.",
                    404,
                )

            if not centre["is_open"]:
                raise BookingError(
                    "centre_closed",
                    "This cooling centre is closed.",
                    409,
                )

            # Prevent two active bookings for the same request.
            existing = db.execute(
                """
                SELECT id FROM bookings
                WHERE request_id = ? AND status = 'active'
                """,
                (request_id,),
            ).fetchone()

            if existing:
                raise BookingError(
                    "duplicate_active_booking",
                    "This request already has an active booking.",
                    409,
                )

            # Count the centre's active bookings.
            active_bookings = db.execute(
                """
                SELECT COUNT(*) FROM bookings
                WHERE centre_id = ? AND status = 'active'
                """,
                (centre_id,),
            ).fetchone()[0]

            if active_bookings >= centre["capacity"]:
                raise BookingError(
                    "centre_full",
                    "No places are available at this centre.",
                    409,
                )

            # Save the booking using the current UTC time.
            now = _booking_timestamp()

            cursor = db.execute(
                """
                INSERT INTO bookings
                    (request_id, centre_id, created_at, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                (request_id, centre_id, now, now),
            )

            booking = dict(
                db.execute(
                    "SELECT * FROM bookings WHERE id = ?",
                    (cursor.lastrowid,),
                ).fetchone()
            )

            db.commit()

            # SQLite stores booleans as integers.
            booking["needs_reassignment"] = bool(
                booking["needs_reassignment"]
            )

            return booking

        except Exception:
            # Undo any changes if booking creation fails.
            db.rollback()
            raise


    @staticmethod
    def _booking_from_row(row):
        """Convert a SQLite booking record into a Python dictionary."""
        booking = dict(row)
        booking["needs_reassignment"] = bool(
            booking["needs_reassignment"]
        )
        return booking

    def list_bookings(
        self,
        request_id=None,
        centre_id=None,
        needs_reassignment=None,
    ):
        """Return bookings using the selected filters."""

        db = get_db()
        conditions = []
        values = []

        if request_id is not None:
            conditions.append("request_id = ?")
            values.append(request_id)

        if centre_id is not None:
            conditions.append("centre_id = ?")
            values.append(centre_id)

        if needs_reassignment is not None:
            conditions.append("needs_reassignment = ?")
            values.append(int(needs_reassignment))

        sql = "SELECT * FROM bookings"

        if conditions:
            sql += " WHERE " + " AND ".join(conditions)

        sql += " ORDER BY id"

        rows = db.execute(sql, values).fetchall()

        return [self._booking_from_row(row) for row in rows]

    def get_booking(self, booking_id):
        """Return one booking or raise an error if it does not exist."""

        db = get_db()

        row = db.execute(
            "SELECT * FROM bookings WHERE id = ?",
            (booking_id,),
        ).fetchone()

        if row is None:
            raise BookingError(
                "booking_not_found",
                "Booking does not exist.",
                404,
            )

        return self._booking_from_row(row)

    def cancel_booking(self, booking_id):
        """Cancel a booking and release its reserved place."""

        db = get_db()

        try:
            db.execute("BEGIN IMMEDIATE")

            row = db.execute(
                "SELECT * FROM bookings WHERE id = ?",
                (booking_id,),
            ).fetchone()

            if row is None:
                raise BookingError(
                    "booking_not_found",
                    "Booking does not exist.",
                    404,
                )

            if row["status"] == "cancelled":
                db.rollback()
                return self._booking_from_row(row)

            now = _booking_timestamp(row["updated_at"])

            db.execute(
                """
                UPDATE bookings
                SET status = 'cancelled',
                    needs_reassignment = 0,
                    updated_at = ?
                WHERE id = ?
                """,
                (now, booking_id),
            )

            updated = db.execute(
                "SELECT * FROM bookings WHERE id = ?",
                (booking_id,),
            ).fetchone()

            db.commit()

            return self._booking_from_row(updated)

        except Exception:
            db.rollback()
            raise
