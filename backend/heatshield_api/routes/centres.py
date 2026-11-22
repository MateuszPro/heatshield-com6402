
# This file provides the cooling centre API.
# It allows authorised staff to view cooling centres.
# It validates staff closure requests before calling the centre service.
# Centre information is retrieved from SQLite.
# Available places are calculated using active bookings.
# Closed centres always show zero available places.

from flask import Blueprint, jsonify, request

from ..auth import require_permission
from ..services.booking_service import BookingError
from ..services.centre_service import CentreService
from .validation import is_valid_id


centres_bp = Blueprint("centres", __name__)


@centres_bp.get("/api/centres")
@require_permission("bookings:read")
def list_centres():
    """Return cooling centres with their current availability."""

    return jsonify(CentreService().list_centres()), 200


@centres_bp.post("/api/centres/<int:centre_id>/close")
@require_permission("bookings:write")
def close_centre(centre_id):
    """Close one centre after validating its ID and optional empty JSON body."""
    # Distinguish an absent body from malformed or non-object supplied JSON.
    if not is_valid_id(centre_id) or (
        request.get_data() and request.get_json(silent=True) != {}
    ):
        return jsonify({
            "error": {
                "code": "invalid_request",
                "message": "A closure accepts only an empty JSON object or no body.",
            }
        }), 400

    try:
        centre = CentreService().close_centre(centre_id)
    except BookingError as error:
        return jsonify({
            "error": {"code": error.code, "message": str(error)}
        }), error.http_status

    return jsonify(centre), 200
