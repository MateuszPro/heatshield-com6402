"""HTTP parsing, authorisation and responses for support-request operations."""

from flask import Blueprint, jsonify, request

from ..auth import require_permission
from ..errors import ApplicationError
from ..request_validation import REQUEST_VERSION_FIELD, clean_request_version
from ..services.request_service import RequestService
from .responses import error_response
from .validation import parse_path_id

requests_bp = Blueprint('requests', __name__)


@requests_bp.errorhandler(ApplicationError)
def service_error(error):
    return error_response(str(error), error.fields, error.http_status, error.code, **error.details)


@requests_bp.after_request
def prevent_cached_request_detail(response):
    # This policy covers errors as well as successful protected responses.
    if request.endpoint in (
        'requests.get_request', 'requests.create_request',
        'requests.update_request', 'requests.delete_request',
        'requests.get_location', 'requests.update_location',
    ):
        response.headers['Cache-Control'] = 'no-store'
    return response


@requests_bp.post('/api/requests')
@require_permission('requests:write')
def create_request():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return error_response('Request body must be a JSON object.')
    saved, outcome = RequestService().create_request_with_location(data)
    response = jsonify(saved)
    response.status_code = 201
    response.headers['Location'] = f"/api/requests/{saved['id']}"
    return _location_outcome(response, outcome)


def _location_outcome(response, outcome):
    if outcome is not None:
        response.headers['X-HeatShield-Location-Lookup'] = outcome
    return response


@requests_bp.get('/api/requests/<request_id>/location')
@require_permission('requests:read')
def get_location(request_id):
    parsed = parse_path_id(request_id)
    if parsed is None:
        return error_response('Request ID must be a positive integer in the supported range.')
    return jsonify(RequestService().get_location(parsed))


@requests_bp.patch('/api/requests/<request_id>/location')
@require_permission('requests:write')
def update_location(request_id):
    parsed = parse_path_id(request_id)
    if parsed is None:
        return error_response('Request ID must be a positive integer in the supported range.')
    saved, outcome = RequestService().update_location(parsed, request.get_json(silent=True))
    return _location_outcome(jsonify(saved), outcome)


@requests_bp.get('/api/requests/<request_id>')
@require_permission('requests:read')
def get_request(request_id):
    parsed = parse_path_id(request_id)
    if parsed is None:
        # Existing detail error text is retained despite the change of owner.
        return error_response('Invalid request ID or duplicate-review fields.')
    return jsonify(RequestService().get_request(parsed))


@requests_bp.patch('/api/requests/<request_id>')
@require_permission('requests:write')
def update_request(request_id):
    if request.query_string:
        return error_response('Request updates accept no query parameters.')
    service = RequestService()
    # Preserve 404-before-invalid-body precedence, then re-read under the write lock.
    service.get_request(request_id)
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return error_response('Request body must be a JSON object.')
    expected = None
    if REQUEST_VERSION_FIELD in data:
        data = data.copy()
        expected = clean_request_version(data.pop(REQUEST_VERSION_FIELD))
    return jsonify(service.update_request(request_id, data, expected_version=expected))


@requests_bp.get('/api/requests')
@require_permission('requests:read')
def list_requests():
    return jsonify(RequestService().list_requests(request.args.to_dict(flat=False)))


@requests_bp.delete('/api/requests/<request_id>')
@require_permission('requests:write')
def delete_request(request_id):
    parsed = parse_path_id(request_id)
    if parsed is None:
        return error_response('Request ID must be a positive integer in the supported range.')
    if request.query_string and set(request.args) != {REQUEST_VERSION_FIELD}:
        return error_response('Unexpected query parameter for request deletion.')
    versions = request.args.getlist(REQUEST_VERSION_FIELD)
    if len(versions) > 1:
        return error_response('Invalid request version.', {
            REQUEST_VERSION_FIELD: 'Supply this parameter only once.',
        })
    expected = clean_request_version(versions[0]) if versions else None
    RequestService().delete_request(parsed, expected_version=expected)
    return '', 204
