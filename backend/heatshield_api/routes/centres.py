"""HTTP parsing, staff permissions and responses for centre lifecycle operations."""

from time import monotonic

from flask import Blueprint, jsonify, request

from ..auth import require_permission
from ..centre_validation import clean_archive_filter
from ..errors import ApplicationError
from ..services.centre_service import CentreService
from ..services.closure_impact_service import (
    ClosureImpactService,
    MAX_RESPONSE_BYTES,
    WORK_SECONDS,
)
from ..services.geocoding import GeocodingService
from .responses import error_response
from .validation import is_valid_id, parse_path_id

centres_bp = Blueprint("centres", __name__)


@centres_bp.errorhandler(ApplicationError)
def service_error(error):
    return error_response(
        str(error), error.fields, error.http_status, error.code, **error.details
    )


def _centre_id(value):
    parsed = parse_path_id(value)
    if parsed is None:
        raise ApplicationError(
            "invalid_request",
            "Centre ID must be a positive integer in the supported range.",
            400,
        )
    return parsed


def _empty_body():
    if request.get_data() and request.get_json(silent=True) != {}:
        raise ApplicationError(
            "invalid_request",
            "This operation accepts only an empty JSON object or no body.",
            400,
        )


@centres_bp.get("/api/centres")
@require_permission("bookings:read")
def list_centres():
    archived = clean_archive_filter(request.args.to_dict(flat=False))
    return jsonify(CentreService().list_centres(archived=archived)), 200


@centres_bp.get("/api/centres/<centre_id>")
@require_permission("bookings:read")
def get_centre(centre_id):
    return jsonify(CentreService().get_centre(_centre_id(centre_id))), 200


@centres_bp.after_app_request
def protect_closure_impact_response(response):
    # Method errors can occur before Flask assigns an endpoint or blueprint.
    if request.endpoint == "centres.closure_impact" or (
        request.url_rule is None
        and request.path.startswith("/api/centres/")
        and request.path.rstrip("/").endswith("/closure-impact")
    ):
        response.headers["Cache-Control"] = "no-store"
    return response


@centres_bp.get("/api/centres/<centre_id>/closure-impact")
@require_permission("bookings:read", "requests:read")
def closure_impact(centre_id):
    parsed = _centre_id(centre_id)
    # Werkzeug's parsed length can fold malformed values into zero. Check
    # the gateway's raw field without probing a potentially blocking stream.
    length = request.environ.get("CONTENT_LENGTH", "")
    if (
        request.query_string
        or "HTTP_TRANSFER_ENCODING" in request.environ
        or not isinstance(length, str)
        or length.strip("0") != ""
        or (not length and request.environ.get("wsgi.input_terminated"))
    ):
        raise ApplicationError(
            "invalid_request", "Supply only a centre ID and an empty GET.", 400
        )
    started = monotonic()
    response = jsonify(ClosureImpactService().simulate(parsed))
    if response.calculate_content_length() > MAX_RESPONSE_BYTES:
        raise ApplicationError(
            "simulation_limit_exceeded",
            "The complete simulation exceeds the response limit.",
            409,
        )
    if monotonic() - started >= WORK_SECONDS:
        raise ApplicationError(
            "simulation_timeout", "The simulation exceeded its time budget.", 503
        )
    return response


@centres_bp.post("/api/centres/location/lookup")
@require_permission("centres:write")
def lookup_location():
    """Propose a postcode centroid without persisting a centre or audit event."""
    response = jsonify(GeocodingService().lookup(request.get_json(silent=True)))
    response.headers["Cache-Control"] = "no-store"
    return response


@centres_bp.post("/api/centres")
@require_permission("centres:write")
def create_centre():
    centre = CentreService().create_centre(request.get_json(silent=True))
    response = jsonify(centre)
    response.status_code = 201
    response.headers["Location"] = f"/api/centres/{centre['id']}"
    return response


@centres_bp.patch("/api/centres/<centre_id>")
@require_permission("centres:write")
def update_centre(centre_id):
    parsed = _centre_id(centre_id)
    return jsonify(
        CentreService().update_centre(parsed, request.get_json(silent=True))
    ), 200


@centres_bp.post("/api/centres/<centre_id>/reopen")
@require_permission("centres:write")
def reopen_centre(centre_id):
    parsed = _centre_id(centre_id)
    _empty_body()
    return jsonify(CentreService().reopen_centre(parsed)), 200


@centres_bp.delete("/api/centres/<centre_id>")
@require_permission("centres:write")
def archive_centre(centre_id):
    parsed = _centre_id(centre_id)
    _empty_body()
    CentreService().archive_centre(parsed)
    return "", 204


@centres_bp.post("/api/centres/<int:centre_id>/close")
@require_permission("bookings:write")
def close_centre(centre_id):
    """Preserve the existing closure ID/body validation and permission contract."""
    if not is_valid_id(centre_id) or (
        request.get_data() and request.get_json(silent=True) != {}
    ):
        return error_response("A closure accepts only an empty JSON object or no body.")
    return jsonify(CentreService().close_centre(centre_id)), 200
