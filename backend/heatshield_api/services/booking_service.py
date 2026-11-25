
# This service manages cooling-space bookings.
# Staff can create, view, cancel and manually reassign bookings.
# It validates the support request and checks centre availability.
# It prevents duplicate active bookings and overbooking.
# SQLAlchemy transactions protect simultaneous booking attempts.
# Booking changes and audit records are committed together.
# Failed operations are rolled back to keep the data consistent.



from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select

from ..db import get_session, transaction
from ..models import Booking, CoolingCentre, SupportRequest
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
    def _require_eligible_request(session, request_id):
        """Recheck request eligibility inside the caller's write transaction."""
        support_request = session.get(SupportRequest, request_id)
        if support_request is None or support_request.deleted_at is not None:
            raise BookingError(
                "request_not_found", "Support request does not exist.", 404
            )
        if support_request.category != "cooling_space":
            raise BookingError(
                "request_not_cooling_space",
                "This request is not for cooling-space assistance.",
                409,
            )
        if support_request.status not in ("open", "in_progress"):
            raise BookingError(
                "request_not_bookable",
                "Only open or in-progress support requests can be booked.",
                409,
            )

    @staticmethod
    def _require_open_centre(session, centre_id):
        """Read the destination centre while the write lock is held."""
        centre = session.get(CoolingCentre, centre_id)
        if centre is None:
            raise BookingError(
                "centre_not_found", "Cooling centre does not exist.", 404
            )
        if not centre.is_open:
            raise BookingError(
                "centre_closed", "This cooling centre is closed.", 409
            )
        return centre

    @staticmethod
    def _require_capacity(session, centre):
        """Derive free places from active bookings without an occupancy counter."""
        active_bookings = session.scalar(
            select(func.count(Booking.id)).where(
                Booking.centre_id == centre.id, Booking.status == "active"
            )
        )
        if active_bookings >= centre.capacity:
            raise BookingError(
                "centre_full", "No places are available at this centre.", 409
            )

    def create_booking(self, request_id, centre_id):
        """Validate, create and audit a cooling-space booking."""
        session = get_session()

        # Lock the database for the entire booking operation.
        # This protects the capacity check and the write.
        # If validation, booking or audit fails,
        # undo the whole transaction.
        with transaction(session, write=True):
            self._require_eligible_request(session, request_id)
            centre = self._require_open_centre(session, centre_id)

            # Prevent a request from having two active bookings.
            existing = session.scalar(select(Booking.id).where(
                Booking.request_id == request_id, Booking.status == "active"
            ))
            if existing is not None:
                raise BookingError(
                    "duplicate_active_booking",
                    "This request already has an active booking.",
                    409,
                )
            self._require_capacity(session, centre)

            # Generate the booking timestamp on the server.
            now = _booking_timestamp()
            # Insert the new booking into SQLite through the ORM.
            booking = Booking(
                request_id=request_id, centre_id=centre_id,
                created_at=now, updated_at=now,
            )
            session.add(booking)
            session.flush()
            # Read the saved booking before committing.
            result = booking.as_dict()

            # Record the successful booking creation.
            # The audit service reads the verified staff identity.
            # Only approved non-sensitive values are included.
            # This uses the same database transaction.
            record_audit_event(
                session,
                action="booking.created",
                entity_type="booking",
                entity_id=booking.id,
                before=None,
                after={
                    "request_id": booking.request_id,
                    "centre_id": booking.centre_id,
                    "status": booking.status,
                    "needs_reassignment": booking.needs_reassignment,
                },
            )
            # Commit both the booking and audit event together on context exit.
            return result

    def list_bookings(
        self, request_id=None, centre_id=None, needs_reassignment=None,
    ):
        """Return bookings using the selected filters."""
        # Build the query using fixed column names.
        statement = select(Booking)
        if request_id is not None:
            statement = statement.where(Booking.request_id == request_id)
        if centre_id is not None:
            statement = statement.where(Booking.centre_id == centre_id)
        if needs_reassignment is not None:
            statement = statement.where(Booking.needs_reassignment == needs_reassignment)
        # Use parameters for all supplied filter values.
        session = get_session()
        with transaction(session, write=False):
            return [booking.as_dict() for booking in session.scalars(
                statement.order_by(Booking.id)
            )]

    def reassign_booking(self, booking_id, new_centre_id):
        """Move one flagged booking and its audit event in the same transaction."""
        session = get_session()
        # Share the same lock used by closure, creation and cancellation.
        with transaction(session, write=True):
            booking = session.get(Booking, booking_id)
            if booking is None:
                raise BookingError(
                    "booking_not_found", "Booking does not exist.", 404
                )
            if booking.status != "active" or not booking.needs_reassignment:
                raise BookingError(
                    "invalid_reassignment",
                    "Only an active booking flagged for reassignment can be moved.",
                    409,
                )
            self._require_eligible_request(session, booking.request_id)
            if booking.centre_id == new_centre_id:
                raise BookingError(
                    "invalid_reassignment", "Choose a different cooling centre.", 409
                )
            centre = self._require_open_centre(session, new_centre_id)
            self._require_capacity(session, centre)
            before = {
                "centre_id": booking.centre_id,
                "needs_reassignment": booking.needs_reassignment,
            }
            # Change the existing row so its identity and creation history survive.
            booking.centre_id = new_centre_id
            booking.needs_reassignment = False
            booking.updated_at = _booking_timestamp(booking.updated_at)
            session.flush()
            record_audit_event(
                session,
                action="booking.reassigned",
                entity_type="booking",
                entity_id=booking_id,
                before=before,
                after={"centre_id": new_centre_id, "needs_reassignment": False},
            )
            return booking.as_dict()

    def get_booking(self, booking_id):
        """Return an existing booking or raise a not-found error."""
        session = get_session()
        with transaction(session, write=False):
            booking = session.get(Booking, booking_id)
            if booking is None:
                raise BookingError(
                    "booking_not_found", "Booking does not exist.", 404,
                )
            return booking.as_dict()

    def cancel_booking(self, booking_id):
        """Cancel a booking and save the change with its audit event."""
        session = get_session()
        # Lock the database while cancelling the booking.
        # A failed audit must not leave a cancelled booking.
        # Restore the original booking and audit state on any failure.
        with transaction(session, write=True):
            # Read the current booking state.
            booking = session.get(Booking, booking_id)
            if booking is None:
                raise BookingError(
                    "booking_not_found", "Booking does not exist.", 404,
                )
            # Repeated cancellation is a no-op.
            # Do not change timestamps or create another audit.
            if booking.status == "cancelled":
                return booking.as_dict()

            # Remember the original state for the audit.
            before = {
                "status": booking.status,
                "needs_reassignment": booking.needs_reassignment,
            }
            # Generate the cancellation timestamp.
            now = _booking_timestamp(booking.updated_at)
            # Cancel the booking and clear reassignment.
            # Cancelled bookings no longer use centre capacity.
            booking.status = "cancelled"
            booking.needs_reassignment = False
            booking.updated_at = now
            session.flush()
            # Read the updated booking before committing.
            result = booking.as_dict()
            # Prepare the new state using approved audit fields.
            after = {
                "status": booking.status,
                "needs_reassignment": booking.needs_reassignment,
            }
            # Save the cancellation audit in the same transaction.
            # The verified staff identity comes from authentication.
            record_audit_event(
                session, action="booking.cancelled", entity_type="booking",
                entity_id=booking_id, before=before, after=after,
            )
            # Both the cancellation and audit must succeed.
            return result
