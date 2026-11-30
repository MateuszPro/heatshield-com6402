
# Booking API - Flask Blueprint.
# This is the API layer for cooling-space bookings.
# It receives HTTP requests and validates input and permissions.
# It passes booking operations to BookingService.
# It returns JSON responses with appropriate HTTP status codes.
# Keeping business logic separate makes the API easier to test.


from flask import Blueprint, jsonify, request

from ..auth import require_permission
from ..services.booking_service import BookingError, BookingService
from .responses import error_response
from .validation import MAX_RECORD_ID as MAX_BOOKING_ID, is_valid_id, parse_path_id


bookings_bp = Blueprint("bookings", __name__)


# Query and path strings share the same ASCII and SQLite range rules.
parse_query_id = parse_path_id


@bookings_bp.post("/api/bookings")
@require_permission("bookings:write")
def create_booking():
    """Create a booking if the request and centre are valid."""

    data = request.get_json(silent=True)

    if not isinstance(data, dict):
        return error_response("A JSON object is required.")

    if set(data) != {"request_id", "centre_id"}:
        return error_response("Request ID and centre ID are required.")

    request_id = data["request_id"]
    centre_id = data["centre_id"]

    if not is_valid_id(request_id) or not is_valid_id(centre_id):
        return error_response(f"Both IDs must be integers from 1 to {MAX_BOOKING_ID}.")

    try:
        booking = BookingService().create_booking(
            request_id,
            centre_id
        )

    except BookingError as error:
        return error_response(str(error), status=error.http_status, code=error.code)

    response = jsonify(booking)
    response.status_code = 201
    response.headers["Location"] = f"/api/bookings/{booking['id']}"

    return response


def invalid_management_request():
    """Return a standard error for invalid booking input."""

    return error_response("Invalid booking request or filter.")


@bookings_bp.get("/api/bookings")
@require_permission("bookings:read")
def list_bookings():
    """Return bookings using optional query parameters."""

    allowed_filters = {
        "request_id",
        "centre_id",
        "needs_reassignment",
        "status",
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

    if "status" in request.args:
        status = request.args["status"]
        if status not in ("active", "cancelled"):
            return invalid_management_request()
        filters["status"] = status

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
        return error_response(str(error), status=error.http_status, code=error.code)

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
        return error_response(str(error), status=error.http_status, code=error.code)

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
        return error_response(str(error), status=error.http_status, code=error.code)

    return jsonify(booking), 200
