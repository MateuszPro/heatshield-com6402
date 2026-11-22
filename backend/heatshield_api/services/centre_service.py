# This file reads cooling-centre availability and closes centres for staff.
# Closure, booking flags and their audit events use one SQLite transaction.
# Active bookings keep their identity and history until explicitly moved or cancelled.

from ..db import get_db
from .audit_service import record_audit_event
from .booking_service import BookingError, _booking_timestamp


def _read_centres(db, centre_id=None):
    """Use one representation for centre lists and closure responses."""
    condition = "WHERE c.id = ?" if centre_id is not None else ""
    rows = db.execute(
        """
        SELECT
            c.id,
            c.name,
            c.capacity,
            c.is_open,
            CASE
                WHEN c.is_open = 0 THEN 0
                ELSE MAX(0, c.capacity - COUNT(b.id))
            END AS available_places
        FROM cooling_centres AS c
        LEFT JOIN bookings AS b
            ON b.centre_id = c.id
            AND b.status = 'active'
        """ + condition + """
        GROUP BY c.id, c.name, c.capacity, c.is_open
        ORDER BY c.id
        """,
        (centre_id,) if centre_id is not None else (),
    ).fetchall()
    return [
        {
            "id": row["id"],
            "name": row["name"],
            "capacity": row["capacity"],
            "is_open": bool(row["is_open"]),
            "available_places": row["available_places"],
        }
        for row in rows
    ]


class CentreService:
    """Manage centre availability and atomic closure."""

    def list_centres(self):
        """Return all centres with availability derived from active bookings."""
        return _read_centres(get_db())

    def close_centre(self, centre_id):
        """Close a centre and flag affected bookings without altering history."""
        db = get_db()
        try:
            # Serialise closure with arrivals, reassignment and cancellation.
            db.execute("BEGIN IMMEDIATE")
            centre = db.execute(
                "SELECT id, is_open FROM cooling_centres WHERE id = ?", (centre_id,)
            ).fetchone()
            if centre is None:
                raise BookingError(
                    "centre_not_found", "Cooling centre does not exist.", 404
                )
            if not centre["is_open"]:
                current = _read_centres(db, centre_id)[0]
                db.rollback()
                return current

            db.execute("UPDATE cooling_centres SET is_open = 0 WHERE id = ?", (centre_id,))
            record_audit_event(
                db,
                action="centre.closed",
                entity_type="cooling_centre",
                entity_id=centre_id,
                before={"is_open": True},
                after={"is_open": False},
            )

            # Only newly flagged active rows receive a new timestamp and event.
            affected = db.execute(
                "SELECT id, updated_at FROM bookings "
                "WHERE centre_id = ? AND status = 'active' AND needs_reassignment = 0 "
                "ORDER BY id",
                (centre_id,),
            ).fetchall()
            for booking in affected:
                db.execute(
                    "UPDATE bookings SET needs_reassignment = 1, updated_at = ? WHERE id = ?",
                    (_booking_timestamp(booking["updated_at"]), booking["id"]),
                )
                record_audit_event(
                    db,
                    action="booking.reassignment_required",
                    entity_type="booking",
                    entity_id=booking["id"],
                    before={"centre_id": centre_id, "needs_reassignment": False},
                    after={"centre_id": centre_id, "needs_reassignment": True},
                )

            closed = _read_centres(db, centre_id)[0]
            db.commit()
            return closed
        except Exception:
            # A later audit error also rolls back every earlier change and event.
            db.rollback()
            raise
