"""Read-only audit history HTTP boundary."""

from flask import Blueprint, jsonify, request

from backend.audit_query import MAX_QUERY_BYTES, parse_audit_id, parse_audit_query

from ..auth import require_permission
from ..services.audit_reader import get_event, list_events
from .responses import error_response


audit_bp = Blueprint("audit", __name__)


@audit_bp.after_app_request
def prevent_audit_caching(response):
    # Flask dispatches routing failures (including 405) outside the blueprint.
    if request.path == "/api/audit" or request.path.startswith("/api/audit/"):
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@audit_bp.get("/api/audit")
@require_permission("audit:read", canonical_staff_id=True)
def audit_list():
    if len(request.query_string) > MAX_QUERY_BYTES:
        return error_response("Audit parameters exceed the supported length.")
    try:
        query = parse_audit_query(request.args.to_dict(flat=False))
    except ValueError as error:
        return error_response(str(error))
    return jsonify(list_events(query))


@audit_bp.get("/api/audit/<event_id>")
@require_permission("audit:read", canonical_staff_id=True)
def audit_event(event_id):
    if request.query_string:
        return error_response("Audit event details accept no query parameters.")
    try:
        identifier = parse_audit_id(event_id)
    except ValueError:
        return error_response("Enter a valid audit event ID.")
    event = get_event(identifier)
    if event is None:
        return error_response("Audit event not found.", status=404, code="not_found")
    return jsonify(event)
