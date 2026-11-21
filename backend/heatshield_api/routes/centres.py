
# This file provides the cooling centre API.
# It allows authorised staff to view cooling centres.
# Centre information is retrieved from SQLite.
# Available places are calculated using active bookings.
# Closed centres always show zero available places.

from flask import Blueprint, jsonify

from ..auth import require_permission
from ..db import get_db


centres_bp = Blueprint("centres", __name__)


@centres_bp.get("/api/centres")
@require_permission("bookings:read")
def list_centres():
    """Return cooling centres with their current availability."""

    rows = get_db().execute(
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
        GROUP BY c.id, c.name, c.capacity, c.is_open
        ORDER BY c.id
        """
    ).fetchall()

    centres = [
        {
            "id": row["id"],
            "name": row["name"],
            "capacity": row["capacity"],
            "is_open": bool(row["is_open"]),
            "available_places": row["available_places"],
        }
        for row in rows
    ]

    return jsonify(centres), 200
