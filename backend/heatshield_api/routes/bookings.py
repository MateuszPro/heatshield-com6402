
# Booking API - Flask Blueprint.
# This is the API layer for cooling-space bookings.
# It receives HTTP requests and validates input and permissions.
# It passes booking operations to BookingService.
# It returns JSON responses with appropriate HTTP status codes.
# Keeping business logic separate makes the API easier to test.


from flask import Blueprint, jsonify, request

from ..auth import require_permission
from ..services.booking_service import BookingError, BookingService
from .validation import MAX_RECORD_ID as MAX_BOOKING_ID, is_valid_id


bookings_bp = Blueprint("bookings", __name__)


def parse_query_id(value):
    """Read an ASCII decimal ID without converting an oversized number."""
    if not value or not value.isascii() or not value.isdecimal():
        return None

    significant = value.lstrip("0")
    maximum = str(MAX_BOOKING_ID)
    if (
        not significant
        or len(significant) > len(maximum)
        or (len(significant) == len(maximum) and significant > maximum)
    ):
        return None

    return int(significant)


@bookings_bp.post("/api/bookings")
@require_permission("bookings:write")
def create_booking():
    """Create a booking if the request and centre are valid."""

    data = request.get_json(silent=True)

    if not isinstance(data, dict):
        return jsonify({
            "error": {
                "code": "invalid_request",
                "message": "A JSON object is required."
            }
        }), 400

    if set(data) != {"request_id", "centre_id"}:
        return jsonify({
            "error": {
                "code": "invalid_request",
                "message": "Request ID and centre ID are required."
            }
        }), 400

    request_id = data["request_id"]
    centre_id = data["centre_id"]

    if not is_valid_id(request_id) or not is_valid_id(centre_id):
        return jsonify({
            "error": {
                "code": "invalid_request",
                "message": f"Both IDs must be integers from 1 to {MAX_BOOKING_ID}."
            }
        }), 400

    try:
        booking = BookingService().create_booking(
            request_id,
            centre_id
        )

    except BookingError as error:
        return jsonify({
            "error": {
                "code": error.code,
                "message": str(error)
            }
        }), error.http_status

    response = jsonify(booking)
    response.status_code = 201
    response.headers["Location"] = f"/api/bookings/{booking['id']}"

    return response


def invalid_management_request():
    """Return a standard error for invalid booking input."""

    return jsonify({
        "error": {
            "code": "invalid_request",
            "message": "Invalid booking request or filter.",
        }
    }), 400


@bookings_bp.get("/api/bookings")
@require_permission("bookings:read")
def list_bookings():
    """Return bookings using optional query parameters."""

    allowed_filters = {
        "request_id",
        "centre_id",
        "needs_reassignment",
    }

    if any(key not in allowed_filters for key in request.args):
        return invalid_management_request()

    if any(len(request.args.getlist(key)) != 1 for key in request.args):
        return invalid_management_request()

    filters = {}

    for field in ("request_id", "centre_id"):
        if field in request.args:
            value = parse_query_id(request.args[field])
            if value is None:
                return invalid_management_request()

            filters[field] = value

    if "needs_reassignment" in request.args:
        value = request.args["needs_reassignment"]

        if value not in ("true", "false"):
            return invalid_management_request()

        filters["needs_reassignment"] = value == "true"

    bookings = BookingService().list_bookings(**filters)

    return jsonify(bookings), 200


@bookings_bp.get("/api/bookings/<int:booking_id>")
@require_permission("bookings:read")
def get_booking(booking_id):
    """Retrieve one booking using its ID."""

    if not is_valid_id(booking_id):
        return invalid_management_request()

    try:
        booking = BookingService().get_booking(booking_id)

    except BookingError as error:
        return jsonify({
            "error": {
                "code": error.code,
                "message": str(error),
            }
        }), error.http_status

    return jsonify(booking), 200


@bookings_bp.patch("/api/bookings/<int:booking_id>")
@require_permission("bookings:write")
def update_booking(booking_id):
    """Cancel an existing cooling-space booking."""

    if not is_valid_id(booking_id):
        return invalid_management_request()

    data = request.get_json(silent=True)

    if data != {"status": "cancelled"}:
        return invalid_management_request()

    try:
        booking = BookingService().cancel_booking(booking_id)

    except BookingError as error:
        return jsonify({
            "error": {
                "code": error.code,
                "message": str(error),
            }
        }), error.http_status

    return jsonify(booking), 200


@bookings_bp.post("/api/bookings/<int:booking_id>/reassign")
@require_permission("bookings:write")
def reassign_booking(booking_id):
    """Move a flagged booking to the chosen destination centre."""
    if not is_valid_id(booking_id):
        return invalid_management_request()

    data = request.get_json(silent=True)
    if (
        not isinstance(data, dict)
        or set(data) != {"new_centre_id"}
        or not is_valid_id(data["new_centre_id"])
    ):
        return invalid_management_request()

    try:
        booking = BookingService().reassign_booking(
            booking_id, data["new_centre_id"]
        )
    except BookingError as error:
        return jsonify({
            "error": {"code": error.code, "message": str(error)}
        }), error.http_status

    return jsonify(booking), 200
