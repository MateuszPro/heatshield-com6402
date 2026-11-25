import json
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from .api_tokens import issue_booking_token, issue_request_token
from .flask_client import _api_endpoint, _NoRedirects


REQUEST_FIELDS = (
    "resident_name",
    "phone_number",
    "town_city",
    "area",
    "category",
    "status",
    "priority",
    "created_at",
    "updated_at",
)


class APIError(Exception):
    def __init__(self, code, message, status=502, fields=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.fields = fields or {}


class APIUnavailable(APIError):
    def __init__(self, message="The Flask API is unavailable."):
        super().__init__("api_unavailable", message, 503)


class RequestNotFound(APIError):
    def __init__(self):
        super().__init__("request_not_found", "Support request not found.", 404)


def _decode_json(body):
    try:
        return json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise APIError(
            "invalid_api_response", "Unexpected response from the Flask API.", 502
        ) from error


def request_json(user, path, method="GET", params=None, payload=None, token_issuer=None):
    try:
        url, direct_http = _api_endpoint(settings.HEATSHIELD_FLASK_API_URL, path)
    except ValueError as error:
        raise APIUnavailable("The Flask API address is invalid.") from error
    if params:
        url += "?" + urlencode(params)

    data = None
    try:
        token = (token_issuer or issue_request_token)(user)
    except ImproperlyConfigured as error:
        raise APIUnavailable("Flask API authentication is not configured.") from error
    headers = {"Accept": "application/json", "Authorization": f"Bearer {token}"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"

    outgoing = Request(url, data=data, headers=headers, method=method)
    handlers = [_NoRedirects()]
    if direct_http:
        handlers.append(ProxyHandler({}))
    opener = build_opener(*handlers)
    try:
        with opener.open(outgoing, timeout=settings.HEATSHIELD_API_TIMEOUT) as response:
            body = response.read()
    except HTTPError as error:
        error_body = error.read()
        try:
            decoded = _decode_json(error_body)
        except APIError:
            decoded = {}
        api_error = decoded.get("error", {}) if isinstance(decoded, dict) else {}
        if not isinstance(api_error, dict):
            api_error = {}
        raise APIError(
            api_error.get("code", "api_error"),
            api_error.get("message", "The Flask API rejected the request."),
            error.code,
            api_error.get("fields"),
        ) from error
    except (URLError, TimeoutError, OSError, HTTPException) as error:
        raise APIUnavailable() from error

    return _decode_json(body)


def _validated_request(record):
    if not isinstance(record, dict) or type(record.get("id")) is not int:
        raise APIError(
            "invalid_api_response", "Unexpected response from the Flask API.", 502
        )
    if any(not isinstance(record.get(field), str) for field in REQUEST_FIELDS):
        raise APIError(
            "invalid_api_response", "Unexpected response from the Flask API.", 502
        )
    if record.get("description") is not None and not isinstance(record["description"], str):
        raise APIError(
            "invalid_api_response", "Unexpected response from the Flask API.", 502
        )
    return record


def fetch_requests(user, params=None):
    payload = request_json(user, "/api/requests", params=params)
    if (
        not isinstance(payload, dict)
        or type(payload.get("count")) is not int
        or payload["count"] < 0
        or not isinstance(payload.get("results"), list)
        or payload["count"] != len(payload["results"])
    ):
        raise APIError(
            "invalid_api_response", "Unexpected response from the Flask API.", 502
        )
    return [_validated_request(record) for record in payload["results"]]


def fetch_request(user, request_id):
    for record in fetch_requests(user):
        if record["id"] == request_id:
            return record
    raise RequestNotFound()


def create_support_request(user, values):
    payload = request_json(user, "/api/requests", method="POST", payload=values)
    record = _validated_request(payload)
    if record["id"] <= 0 or record["status"] != "open":
        raise APIError(
            "invalid_api_response", "Unexpected response from the Flask API.", 502
        )
    return record


def update_request_status(user, request_id, status):
    payload = request_json(
        user,
        f"/api/requests/{request_id}",
        method="PATCH",
        payload={"status": status},
    )
    return _validated_request(payload)


def create_booking(user, request_id, centre_id):
    payload = request_json(
        user,
        "/api/bookings",
        method="POST",
        payload={"request_id": request_id, "centre_id": centre_id},
        token_issuer=issue_booking_token,
    )
    if (
        not isinstance(payload, dict)
        or type(payload.get("id")) is not int
        or payload.get("request_id") != request_id
        or payload.get("centre_id") != centre_id
        or payload.get("status") != "active"
    ):
        raise APIError(
            "invalid_api_response", "Unexpected response from the Flask API.", 502
        )
    return payload


def fetch_active_booking_request_ids(user):
    bookings = request_json(user, "/api/bookings", token_issuer=issue_booking_token)
    if not isinstance(bookings, list) or any(
        not isinstance(booking, dict)
        or type(booking.get("request_id")) is not int
        or booking.get("status") not in ("active", "cancelled")
        for booking in bookings
    ):
        raise APIError(
            "invalid_api_response", "Unexpected response from the Flask API.", 502
        )
    return {
        booking["request_id"] for booking in bookings if booking["status"] == "active"
    }


def _validated_booking(record):
    if (
        not isinstance(record, dict)
        or type(record.get("id")) is not int
        or type(record.get("request_id")) is not int
        or type(record.get("centre_id")) is not int
        or record.get("status") not in ("active", "cancelled")
        or type(record.get("needs_reassignment")) is not bool
        or not isinstance(record.get("created_at"), str)
        or not isinstance(record.get("updated_at"), str)
    ):
        raise APIError(
            "invalid_api_response", "Unexpected response from the Flask API.", 502
        )
    return record


def fetch_active_bookings(user, request_id=None):
    params = {"request_id": request_id} if request_id is not None else None
    payload = request_json(
        user, "/api/bookings", params=params, token_issuer=issue_booking_token
    )
    if not isinstance(payload, list):
        raise APIError(
            "invalid_api_response", "Unexpected response from the Flask API.", 502
        )
    bookings = [_validated_booking(record) for record in payload]
    if request_id is not None and any(b["request_id"] != request_id for b in bookings):
        raise APIError(
            "invalid_api_response", "Unexpected response from the Flask API.", 502
        )
    return [booking for booking in bookings if booking["status"] == "active"]


def fetch_reassignment_bookings(user):
    payload = request_json(
        user,
        "/api/bookings",
        params={"needs_reassignment": "true"},
        token_issuer=issue_booking_token,
    )
    if not isinstance(payload, list):
        raise APIError(
            "invalid_api_response", "Unexpected response from the Flask API.", 502
        )
    bookings = [_validated_booking(record) for record in payload]
    return [
        booking for booking in bookings
        if booking["status"] == "active" and booking["needs_reassignment"]
    ]


def close_cooling_centre(user, centre_id):
    payload = request_json(
        user,
        f"/api/centres/{centre_id}/close",
        method="POST",
        token_issuer=issue_booking_token,
    )
    if (
        not isinstance(payload, dict)
        or type(payload.get("id")) is not int
        or payload["id"] != centre_id
        or not isinstance(payload.get("name"), str)
        or type(payload.get("capacity")) is not int
        or payload.get("is_open") is not False
        or type(payload.get("available_places")) is not int
        or payload["available_places"] != 0
    ):
        raise APIError(
            "invalid_api_response", "Unexpected response from the Flask API.", 502
        )
    return payload


def reassign_booking(user, booking_id, new_centre_id):
    payload = request_json(
        user,
        f"/api/bookings/{booking_id}/reassign",
        method="POST",
        payload={"new_centre_id": new_centre_id},
        token_issuer=issue_booking_token,
    )
    booking = _validated_booking(payload)
    if (
        booking["id"] != booking_id
        or booking["centre_id"] != new_centre_id
        or booking["status"] != "active"
        or booking["needs_reassignment"]
    ):
        raise APIError(
            "invalid_api_response", "Unexpected response from the Flask API.", 502
        )
    return booking
