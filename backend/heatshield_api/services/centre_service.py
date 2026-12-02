"""Centre lifecycle and derived availability under the shared SQLite write lock."""

from sqlalchemy import func, select
from sqlalchemy.orm import load_only

from backend.report_metrics import available_places
from backend.timestamps import next_version, utc_now

from ..centre_validation import clean_centre_values
from ..db import get_session, transaction
from ..errors import ApplicationError
from ..models import Booking, CoolingCentre
from ..representations import centre_response
from .audit_service import PRIVATE_CENTRE_FIELDS, record_audit_event
from .centre_location import location_changes


def centre_usage(session, centre_id=None, *, archived=False, occupancy_only=False):
    """Yield centre, active bookings and available places in the caller's transaction."""
    statement = (
        select(CoolingCentre, func.count(Booking.id))
        .outerjoin(
            Booking,
            (Booking.centre_id == CoolingCentre.id) & (Booking.status == "active"),
        )
        .group_by(CoolingCentre.id)
        .order_by(CoolingCentre.id)
    )
    if centre_id is not None:
        statement = statement.where(CoolingCentre.id == centre_id)
    else:
        statement = statement.where(
            CoolingCentre.deleted_at.is_not(None)
            if archived
            else CoolingCentre.deleted_at.is_(None)
        )
    if occupancy_only:
        statement = statement.options(
            load_only(
                CoolingCentre.name,
                CoolingCentre.capacity,
                CoolingCentre.is_open,
                CoolingCentre.deleted_at,
                raiseload=True,
            )
        )
    for centre, active in session.execute(statement):
        available = available_places(
            centre.capacity,
            active,
            bookable=centre.is_open and centre.deleted_at is None,
        )
        yield centre, active, available


def _read_centres(session, centre_id=None, *, archived=False):
    """Keep historical detail reads while filtering operational lists explicitly."""
    return [
        centre_response(centre, available_places=available)
        for centre, _, available in centre_usage(session, centre_id, archived=archived)
    ]


def _require_centre(session, centre_id, *, mutable=False):
    centre = session.get(CoolingCentre, centre_id)
    if centre is None:
        raise ApplicationError(
            "centre_not_found", "Cooling centre does not exist.", 404
        )
    if mutable and centre.deleted_at is not None:
        raise ApplicationError(
            "centre_archived", "This cooling centre is archived.", 409
        )
    return centre


def _active_count(session, centre_id):
    """Flagged active bookings still occupy a place; cancelled bookings do not."""
    return session.scalar(
        select(func.count(Booking.id)).where(
            Booking.centre_id == centre_id, Booking.status == "active"
        )
    )


def _require_sufficient_capacity(session, centre_id, capacity):
    if capacity < _active_count(session, centre_id):
        raise ApplicationError(
            "centre_capacity_conflict",
            "Capacity cannot be below the number of active bookings.",
            409,
        )


def _active_bookings_with_flag(session, centre_id, *, flagged):
    return session.scalars(
        select(Booking)
        .where(
            Booking.centre_id == centre_id,
            Booking.status == "active",
            Booking.needs_reassignment.is_(flagged),
        )
        .order_by(Booking.id)
    ).all()


def _set_reassignment_flags(session, bookings, *, required):
    """Version and audit each changed booking under the centre's write lock."""
    action = (
        "booking.reassignment_required" if required else "booking.reassignment_cleared"
    )
    for booking in bookings:
        before = {
            "centre_id": booking.centre_id,
            "needs_reassignment": booking.needs_reassignment,
        }
        booking.needs_reassignment = required
        booking.updated_at = next_version(booking.updated_at)
        session.flush()
        record_audit_event(
            session,
            action=action,
            entity_type="booking",
            entity_id=booking.id,
            before=before,
            after={"centre_id": booking.centre_id, "needs_reassignment": required},
        )


class CentreService:
    """Own each lifecycle transaction, including its business audit events."""

    def list_centres(self, *, archived=False):
        session = get_session()
        with transaction(session, write=False):
            return _read_centres(session, archived=archived)

    def get_centre(self, centre_id):
        session = get_session()
        with transaction(session, write=False):
            centres = _read_centres(session, centre_id)
            if not centres:
                raise ApplicationError(
                    "centre_not_found", "Cooling centre does not exist.", 404
                )
            return centres[0]

    def create_centre(self, data):
        values = clean_centre_values(data, creating=True)
        values.update(location_changes(data))
        session = get_session()
        with transaction(session, write=True):
            centre = CoolingCentre(**values, is_open=True)
            session.add(centre)
            session.flush()
            changed_fields = [
                field
                for field in PRIVATE_CENTRE_FIELDS
                if getattr(centre, field) is not None
            ]
            record_audit_event(
                session,
                action="centre.created",
                entity_type="cooling_centre",
                entity_id=centre.id,
                before=None,
                after={
                    "capacity": centre.capacity,
                    "opening_hours": centre.opening_hours,
                    "is_open": True,
                    "changed_fields": sorted(changed_fields),
                },
            )
            return _read_centres(session, centre.id)[0]

    def update_centre(self, centre_id, data):
        values = clean_centre_values(data)
        session = get_session()
        with transaction(session, write=True):
            centre = _require_centre(session, centre_id, mutable=True)
            values.update(location_changes(data, centre))
            if "capacity" in values:
                _require_sufficient_capacity(session, centre_id, values["capacity"])
            changed = {
                key: value
                for key, value in values.items()
                if getattr(centre, key) != value
            }
            if not changed:
                return _read_centres(session, centre_id)[0]
            approved = {key for key in changed if key in {"capacity", "opening_hours"}}
            before = {key: getattr(centre, key) for key in approved}
            after = {key: changed[key] for key in approved}
            private = sorted(set(changed) & PRIVATE_CENTRE_FIELDS)
            if private:
                after["changed_fields"] = private
            for field, value in changed.items():
                setattr(centre, field, value)
            session.flush()
            record_audit_event(
                session,
                action="centre.updated",
                entity_type="cooling_centre",
                entity_id=centre_id,
                before=before or None,
                after=after,
            )
            return _read_centres(session, centre_id)[0]

    def reopen_centre(self, centre_id):
        session = get_session()
        with transaction(session, write=True):
            centre = _require_centre(session, centre_id, mutable=True)
            flagged = _active_bookings_with_flag(session, centre_id, flagged=True)
            if centre.is_open and not flagged:
                return _read_centres(session, centre_id)[0]
            _require_sufficient_capacity(session, centre_id, centre.capacity)
            if not centre.is_open:
                centre.is_open = True
                session.flush()
                record_audit_event(
                    session,
                    action="centre.reopened",
                    entity_type="cooling_centre",
                    entity_id=centre_id,
                    before={"is_open": False},
                    after={"is_open": True},
                )
            # Explicit reopen also reconciles flags left by previous releases.
            _set_reassignment_flags(session, flagged, required=False)
            return _read_centres(session, centre_id)[0]

    def archive_centre(self, centre_id):
        session = get_session()
        with transaction(session, write=True):
            centre = _require_centre(session, centre_id)
            if centre.deleted_at is not None:
                return
            if centre.is_open:
                raise ApplicationError(
                    "centre_must_be_closed",
                    "Close this cooling centre before archiving it.",
                    409,
                )
            if _active_count(session, centre_id):
                raise ApplicationError(
                    "centre_has_active_bookings",
                    "Active bookings must be cancelled or reassigned before archival.",
                    409,
                )
            centre.deleted_at = utc_now()
            session.flush()
            record_audit_event(
                session,
                action="centre.archived",
                entity_type="cooling_centre",
                entity_id=centre_id,
                before={"deleted_at": None},
                after={"deleted_at": centre.deleted_at},
            )

    def close_centre(self, centre_id):
        """Preserve closure and flag only newly affected bookings for reassignment."""
        session = get_session()
        with transaction(session, write=True):
            centre = _require_centre(session, centre_id, mutable=True)
            if not centre.is_open:
                return _read_centres(session, centre_id)[0]
            centre.is_open = False
            session.flush()
            record_audit_event(
                session,
                action="centre.closed",
                entity_type="cooling_centre",
                entity_id=centre_id,
                before={"is_open": True},
                after={"is_open": False},
            )
            affected = _active_bookings_with_flag(session, centre_id, flagged=False)
            _set_reassignment_flags(session, affected, required=True)
            return _read_centres(session, centre_id)[0]
