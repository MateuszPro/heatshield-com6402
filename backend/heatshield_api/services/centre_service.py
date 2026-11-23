

# This service manages cooling centres and their availability.
# It calculates free places using capacity and active bookings.
# Authorised staff can close a centre when it becomes unavailable.
# Closing a centre flags affected bookings for manual reassignment.
# Existing bookings are preserved and never moved automatically.
# SQLAlchemy transactions save centre changes and audit records
# together, preventing partially completed operations.




from sqlalchemy import func, select

from ..db import get_session, transaction
from ..models import Booking, CoolingCentre
from .audit_service import record_audit_event
from .booking_service import BookingError, _booking_timestamp


def _read_centres(session, centre_id=None):
    """Use one representation for centre lists, details and closure responses."""
    statement = (
        select(CoolingCentre, func.count(Booking.id))
        .outerjoin(Booking, (Booking.centre_id == CoolingCentre.id)
                   & (Booking.status == "active"))
        .group_by(CoolingCentre.id)
        .order_by(CoolingCentre.id)
    )
    if centre_id is not None:
        statement = statement.where(CoolingCentre.id == centre_id)
    return [
        {
            "id": centre.id,
            "name": centre.name,
            "capacity": centre.capacity,
            "is_open": centre.is_open,
            "available_places": max(0, centre.capacity - active_count)
                if centre.is_open else 0,
            "area": centre.area,
            "opening_hours": centre.opening_hours,
        }
        for centre, active_count in session.execute(statement)
    ]


class CentreService:
    """Manage centre availability and atomic closure."""

    def list_centres(self):
        """Return all centres with availability derived from active bookings."""
        session = get_session()
        with transaction(session, write=False):
            return _read_centres(session)

    def get_centre(self, centre_id):
        """Read one centre and its availability without changing stored data."""
        session = get_session()
        with transaction(session, write=False):
            centres = _read_centres(session, centre_id)
            if not centres:
                raise BookingError(
                    "centre_not_found", "Cooling centre does not exist.", 404
                )
            return centres[0]

    def close_centre(self, centre_id):
        """Close a centre and flag affected bookings without altering history."""
        session = get_session()
        # Serialise closure with arrivals, reassignment and cancellation.
        # A later audit error also rolls back every earlier change and event.
        with transaction(session, write=True):
            centre = session.get(CoolingCentre, centre_id)
            if centre is None:
                raise BookingError(
                    "centre_not_found", "Cooling centre does not exist.", 404
                )
            if not centre.is_open:
                return _read_centres(session, centre_id)[0]

            centre.is_open = False
            session.flush()
            record_audit_event(
                session, action="centre.closed", entity_type="cooling_centre",
                entity_id=centre_id, before={"is_open": True},
                after={"is_open": False},
            )

            # Only newly flagged active rows receive a new timestamp and event.
            affected = session.scalars(select(Booking).where(
                Booking.centre_id == centre_id,
                Booking.status == "active",
                Booking.needs_reassignment.is_(False),
            ).order_by(Booking.id)).all()
            for booking in affected:
                booking.needs_reassignment = True
                booking.updated_at = _booking_timestamp(booking.updated_at)
                session.flush()
                record_audit_event(
                    session, action="booking.reassignment_required",
                    entity_type="booking", entity_id=booking.id,
                    before={"centre_id": centre_id, "needs_reassignment": False},
                    after={"centre_id": centre_id, "needs_reassignment": True},
                )
            return _read_centres(session, centre_id)[0]
