# This file contains the main booking business logic for HeatShield.
# It creates, retrieves, filters, cancels and reassigns cooling-space bookings.
# It checks support requests, centre status and available capacity.
# It uses SQLite transactions to prevent invalid booking changes.
# It records successful booking changes using the shared AuditService.
# It gets staff identity from existing Flask authentication.
# Booking changes and audit events are saved in the same transaction.
# If an operation fails, both the booking change and audit are rolled back.
# The same booking rules can be reused by other HeatShield features.

from datetime import datetime, timedelta, timezone

from ..db import get_db
from .audit_service import record_audit_event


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
    """Manage cooling-space bookings using shared business rules."""

    @staticmethod
    def _booking_from_row(row):
        """Convert a SQLite booking record into a Python dictionary."""

        booking = dict(row)

        # SQLite stores boolean values as integers.
        booking["needs_reassignment"] = bool(
            booking["needs_reassignment"]
        )

        return booking

    @staticmethod
    def _require_eligible_request(db, request_id):
        """Recheck request eligibility inside the caller's write transaction."""
        support_request = db.execute(
            "SELECT id, category, status FROM support_requests WHERE id = ?",
            (request_id,),
        ).fetchone()
        if support_request is None:
            raise BookingError(
                "request_not_found", "Support request does not exist.", 404
            )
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

    @staticmethod
    def _require_open_centre(db, centre_id):
        """Read the destination centre while the write lock is held."""
        centre = db.execute(
            "SELECT id, capacity, is_open FROM cooling_centres WHERE id = ?",
            (centre_id,),
        ).fetchone()
        if centre is None:
            raise BookingError(
                "centre_not_found", "Cooling centre does not exist.", 404
            )
        if not centre["is_open"]:
            raise BookingError(
                "centre_closed", "This cooling centre is closed.", 409
            )
        return centre

    @staticmethod
    def _require_capacity(db, centre):
        """Derive free places from active bookings without an occupancy counter."""
        active_bookings = db.execute(
            "SELECT COUNT(*) FROM bookings WHERE centre_id = ? AND status = 'active'",
            (centre["id"],),
        ).fetchone()[0]
        if active_bookings >= centre["capacity"]:
            raise BookingError(
                "centre_full", "No places are available at this centre.", 409
            )

    def create_booking(self, request_id, centre_id):
        """Validate, create and audit a cooling-space booking."""

        db = get_db()

        try:
            # Lock the database for the entire booking operation.
            # This protects the capacity check and the write.
            db.execute("BEGIN IMMEDIATE")

            self._require_eligible_request(db, request_id)
            centre = self._require_open_centre(db, centre_id)

            # Prevent a request from having two active bookings.
            existing = db.execute(
                """
                SELECT id
                FROM bookings
                WHERE request_id = ?
                  AND status = 'active'
                """,
                (request_id,),
            ).fetchone()

            if existing is not None:
                raise BookingError(
                    "duplicate_active_booking",
                    "This request already has an active booking.",
                    409,
                )

            self._require_capacity(db, centre)

            # Generate the booking timestamp on the server.
            now = _booking_timestamp()

            # Insert the new booking into SQLite.
            cursor = db.execute(
                """
                INSERT INTO bookings (
                    request_id,
                    centre_id,
                    created_at,
                    updated_at
                )
                VALUES (?, ?, ?, ?)
                """,
                (
                    request_id,
                    centre_id,
                    now,
                    now,
                ),
            )

            # Read the saved booking before committing.
            row = db.execute(
                """
                SELECT *
                FROM bookings
                WHERE id = ?
                """,
                (cursor.lastrowid,),
            ).fetchone()

            booking = self._booking_from_row(row)

            # Record the successful booking creation.
            # The audit service reads the verified staff identity.
            # Only approved non-sensitive values are included.
            # This uses the same database transaction.
            record_audit_event(
                db,
                action="booking.created",
                entity_type="booking",
                entity_id=booking["id"],
                before=None,
                after={
                    "request_id": booking["request_id"],
                    "centre_id": booking["centre_id"],
                    "status": booking["status"],
                    "needs_reassignment": booking[
                        "needs_reassignment"
                    ],
                },
            )

            # Commit both the booking and audit event together.
            db.commit()

            return booking

        except Exception:
            # If validation, booking or audit fails,
            # undo the whole transaction.
            db.rollback()
            raise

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

        # Build the query using fixed column names.
        sql = "SELECT * FROM bookings"

        if conditions:
            sql += " WHERE " + " AND ".join(conditions)

        sql += " ORDER BY id"

        # Use parameters for all supplied filter values.
        rows = db.execute(sql, values).fetchall()

        return [
            self._booking_from_row(row)
            for row in rows
        ]

    def reassign_booking(self, booking_id, new_centre_id):
        """Move one flagged booking and its audit event in the same transaction."""
        db = get_db()
        try:
            # Share the same lock used by closure, creation and cancellation.
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM bookings WHERE id = ?", (booking_id,)
            ).fetchone()
            if row is None:
                raise BookingError(
                    "booking_not_found", "Booking does not exist.", 404
                )
            if row["status"] != "active" or not row["needs_reassignment"]:
                raise BookingError(
                    "invalid_reassignment",
                    "Only an active booking flagged for reassignment can be moved.",
                    409,
                )

            self._require_eligible_request(db, row["request_id"])
            if row["centre_id"] == new_centre_id:
                raise BookingError(
                    "invalid_reassignment", "Choose a different cooling centre.", 409
                )
            centre = self._require_open_centre(db, new_centre_id)
            self._require_capacity(db, centre)

            before = {
                "centre_id": row["centre_id"],
                "needs_reassignment": bool(row["needs_reassignment"]),
            }
            # Change the existing row so its identity and creation history survive.
            db.execute(
                "UPDATE bookings SET centre_id = ?, needs_reassignment = 0, "
                "updated_at = ? WHERE id = ?",
                (new_centre_id, _booking_timestamp(row["updated_at"]), booking_id),
            )
            updated = self._booking_from_row(db.execute(
                "SELECT * FROM bookings WHERE id = ?", (booking_id,)
            ).fetchone())
            record_audit_event(
                db,
                action="booking.reassigned",
                entity_type="booking",
                entity_id=booking_id,
                before=before,
                after={"centre_id": new_centre_id, "needs_reassignment": False},
            )
            db.commit()
            return updated
        except Exception:
            db.rollback()
            raise

    def get_booking(self, booking_id):
        """Return an existing booking or raise a not-found error."""

        db = get_db()

        row = db.execute(
            """
            SELECT *
            FROM bookings
            WHERE id = ?
            """,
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
        """Cancel a booking and save the change with its audit event."""

        db = get_db()

        try:
            # Lock the database while cancelling the booking.
            db.execute("BEGIN IMMEDIATE")

            # Read the current booking state.
            row = db.execute(
                """
                SELECT *
                FROM bookings
                WHERE id = ?
                """,
                (booking_id,),
            ).fetchone()

            if row is None:
                raise BookingError(
                    "booking_not_found",
                    "Booking does not exist.",
                    404,
                )

            # Repeated cancellation is a no-op.
            # Do not change timestamps or create another audit.
            if row["status"] == "cancelled":
                db.rollback()
                return self._booking_from_row(row)

            # Remember the original state for the audit.
            before = {
                "status": row["status"],
                "needs_reassignment": bool(
                    row["needs_reassignment"]
                ),
            }

            # Generate the cancellation timestamp.
            now = _booking_timestamp(row["updated_at"])

            # Cancel the booking and clear reassignment.
            # Cancelled bookings no longer use centre capacity.
            db.execute(
                """
                UPDATE bookings
                SET status = 'cancelled',
                    needs_reassignment = 0,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    now,
                    booking_id,
                ),
            )

            # Read the updated booking before committing.
            updated_row = db.execute(
                """
                SELECT *
                FROM bookings
                WHERE id = ?
                """,
                (booking_id,),
            ).fetchone()

            updated = self._booking_from_row(updated_row)

            # Prepare the new state using approved audit fields.
            after = {
                "status": updated["status"],
                "needs_reassignment": updated[
                    "needs_reassignment"
                ],
            }

            # Save the cancellation audit in the same transaction.
            # The verified staff identity comes from authentication.
            record_audit_event(
                db,
                action="booking.cancelled",
                entity_type="booking",
                entity_id=booking_id,
                before=before,
                after=after,
            )

            # Both the cancellation and audit must succeed.
            db.commit()

            return updated

        except Exception:
            # A failed audit must not leave a cancelled booking.
            # Restore the original booking and audit state.
            db.rollback()
            raise
