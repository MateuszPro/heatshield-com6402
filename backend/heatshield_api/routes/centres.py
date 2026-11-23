
# Cooling Centre API - Flask Blueprint.
# This API provides access to cooling centres and availability.
# It handles HTTP requests to view or close centres.
# It validates centre IDs and staff permissions.
# CentreService handles availability and closure operations.
# The API returns JSON data and appropriate HTTP errors.



from flask import Blueprint, jsonify, request

from ..auth import require_permission
from ..services.booking_service import BookingError
from ..services.centre_service import CentreService
from .validation import is_valid_id, parse_path_id


centres_bp = Blueprint("centres", __name__)


@centres_bp.get("/api/centres")
@require_permission("bookings:read")
def list_centres():
    """Return cooling centres with their current availability."""

    return jsonify(CentreService().list_centres()), 200


@centres_bp.get("/api/centres/<centre_id>")
@require_permission("bookings:read")
def get_centre(centre_id):
    """Return one centre with the same current availability as the list."""
    parsed_id = parse_path_id(centre_id)
    if parsed_id is None:
        return jsonify({
            "error": {
                "code": "invalid_request",
                "message": "Centre ID must be a positive integer in the supported range.",
            }
        }), 400

    try:
        centre = CentreService().get_centre(parsed_id)
    except BookingError as error:
        return jsonify({
            "error": {"code": error.code, "message": str(error)}
        }), error.http_status

    return jsonify(centre), 200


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
