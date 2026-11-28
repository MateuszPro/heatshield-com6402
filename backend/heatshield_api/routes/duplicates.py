
# Duplicate Detection API - Flask Blueprint.
# This API allows staff to find and review possible duplicates.
# It validates request IDs, staff permissions and review data.
# DuplicateService performs matching and records decisions.
# The API returns protected JSON responses.
# Sensitive responses are not cached.



from flask import Blueprint, jsonify, request

from ..auth import require_permission
from ..services.duplicate_service import DuplicateReviewError, DuplicateService
from .responses import error_response
from .validation import is_valid_id, parse_path_id


duplicates_bp = Blueprint("duplicates", __name__)
REVIEW_FIELDS = {
    "candidate_request_id", "decision",
    "expected_request_updated_at", "expected_candidate_updated_at",
}


@duplicates_bp.after_request
def prevent_cached_reviews(response):
    response.headers["Cache-Control"] = "no-store"
    return response


def _invalid_request():
    return error_response("Invalid request ID or duplicate-review fields.")


def _respond(operation):
    """Render only expected service errors; database failures must propagate."""
    try:
        result = operation()
    except DuplicateReviewError as error:
        return error_response(str(error), status=error.http_status, code=error.code)
    return jsonify(result), 200


@duplicates_bp.get("/api/requests/<request_id>/duplicate-candidates")
@require_permission("requests:read")
def list_duplicate_candidates(request_id):
    parsed = parse_path_id(request_id)
    if parsed is None:
        return _invalid_request()
    return _respond(lambda: DuplicateService().list_candidates(parsed))


@duplicates_bp.get("/api/requests/<request_id>/duplicate-reviews")
@require_permission("requests:read")
def list_duplicate_reviews(request_id):
    parsed = parse_path_id(request_id)
    if parsed is None:
        return _invalid_request()
    return _respond(lambda: DuplicateService().list_reviews(parsed))


@duplicates_bp.post("/api/requests/<request_id>/duplicate-reviews")
@require_permission("requests:write")
def create_duplicate_review(request_id):
    parsed = parse_path_id(request_id)
    data = request.get_json(silent=True)
    if (
        parsed is None
        or not isinstance(data, dict)
        or set(data) != REVIEW_FIELDS
        or not is_valid_id(data["candidate_request_id"])
        or data["candidate_request_id"] == parsed
        or data["decision"] not in ("accepted", "rejected")
        or not isinstance(data["expected_request_updated_at"], str)
        or not data["expected_request_updated_at"].strip()
        or not isinstance(data["expected_candidate_updated_at"], str)
        or not data["expected_candidate_updated_at"].strip()
    ):
        return _invalid_request()
    try:
        saved, created = DuplicateService().review(parsed, **data)
    except DuplicateReviewError as error:
        return error_response(str(error), status=error.http_status, code=error.code)
    return jsonify(saved), 201 if created else 200
