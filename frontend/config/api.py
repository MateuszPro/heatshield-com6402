import json
import re
from contextlib import closing
from functools import partial
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener

from backend.centre_location import canonical_postcode
from backend.validation import is_valid_id
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from .centre_locations import valid_location_record
from .api_tokens import issue_booking_token, issue_request_token, issue_centre_token
from .flask_client import CENTRE_PUBLIC_FIELDS, _api_endpoint, _NoRedirects
from .forms import CATEGORIES, STATUSES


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
EMERGENCY_STATUSES = ("open", "escalated", "dismissed")
# Location writes may include a bounded 3-second lookup and two SQLite lock waits.
LOCATION_WRITE_TIMEOUT = 20
LOCATION_LOOKUP_OUTCOMES = ("resolved", "not_found", "unavailable", "invalid_response")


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
    except (ValueError, RecursionError) as error:
        raise APIError(
            "invalid_api_response", "Unexpected response from the Flask API.", 502
        ) from error


def _read_response(stream, byte_limit):
    if byte_limit is None:
        return stream.read()
    body = stream.read(byte_limit + 1)
    if len(body) > byte_limit:
        raise _invalid_api_response()
    return body


def request_json(user, path, method="GET", params=None, payload=None, token_issuer=None, expected_status=None, *, timeout=None, lookup_outcome=False, response_byte_limit=None, explicit_empty_body=False, include_status=False):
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
    if explicit_empty_body:
        headers["Content-Length"] = "0"
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"

    outgoing = Request(url, data=data, headers=headers, method=method)
    handlers = [_NoRedirects()]
    if direct_http:
        handlers.append(ProxyHandler({}))
    opener = build_opener(*handlers)
    try:
        with opener.open(outgoing, timeout=settings.HEATSHIELD_API_TIMEOUT if timeout is None else timeout) as response:
            body = _read_response(response, response_byte_limit)
            actual_status = getattr(response, "status", None)
            if lookup_outcome:
                outcome = getattr(response, "headers", {}).get("X-HeatShield-Location-Lookup")
    except HTTPError as error:
        try:
            with closing(error):
                error_body = _read_response(error, response_byte_limit)
        except (URLError, TimeoutError, OSError, HTTPException) as transport_error:
            raise APIUnavailable() from transport_error
        try:
            decoded = _decode_json(error_body)
        except APIError:
            decoded = {}
        api_error = decoded.get("error", {}) if isinstance(decoded, dict) else {}
        if not isinstance(api_error, dict):
            api_error = {}
        code = api_error.get("code")
        raise APIError(
            code if isinstance(code, str) else "api_error",
            api_error.get("message", "The Flask API rejected the request."),
            error.code,
            api_error.get("fields"),
        ) from error
    except (URLError, TimeoutError, OSError, HTTPException) as error:
        raise APIUnavailable() from error

    if expected_status is not None and actual_status != expected_status:
        raise APIError("invalid_api_response", "The operation could not be confirmed.", 502)
    if expected_status == 204:
        if body:
            raise APIError("invalid_api_response", "Unexpected response from the Flask API.", 502)
        return None
    decoded = _decode_json(body)
    if include_status:
        return decoded, actual_status
    if lookup_outcome:
        if outcome is not None and outcome not in LOCATION_LOOKUP_OUTCOMES:
            raise _invalid_api_response()
        return decoded, outcome
    return decoded


def _invalid_api_response():
    return APIError(
        "invalid_api_response", "Unexpected response from the Flask API.", 502
    )


def valid_response_text(value):
    """HTML and UTF-8 responses cannot represent NUL or unpaired JSON surrogates."""
    return isinstance(value, str) and re.search(r"[\x00\ud800-\udfff]", value) is None


def _validated_emergency(flag, history=False):
    """Validate one emergency flag; request responses omit notes."""
    if not isinstance(flag, dict):
        raise _invalid_api_response()
    status = flag.get("status")
    closed = status in ("escalated", "dismissed")
    if (
        type(flag.get("id")) is not int
        or flag["id"] <= 0
        or status not in EMERGENCY_STATUSES
        or not isinstance(flag.get("groups"), list)
        or not flag["groups"]
        or any(not valid_response_text(group) or not group.strip() for group in flag["groups"])
        or type(flag.get("raised_for_revision")) is not int
        or flag["raised_for_revision"] < 1
        or not valid_response_text(flag.get("raised_at"))
        or not flag["raised_at"]
    ):
        raise _invalid_api_response()

    if closed:
        if (
            not valid_response_text(flag.get("closed_by"))
            or not flag["closed_by"]
            or not valid_response_text(flag.get("closed_at"))
            or not flag["closed_at"]
            or type(flag.get("closed_for_revision")) is not int
            or flag["closed_for_revision"] < 1
        ):
            raise _invalid_api_response()
    elif any(flag.get(field) is not None for field in (
        "closed_by", "closed_at", "closed_for_revision",
    )):
        raise _invalid_api_response()

    if history:
        note = flag.get("note")
        if status != "open" and (not isinstance(note, str) or not note.strip()):
            raise _invalid_api_response()
        if note is not None and not valid_response_text(note):
            raise _invalid_api_response()
    return flag


def _validated_request(record):
    if not isinstance(record, dict) or type(record.get("id")) is not int:
        raise _invalid_api_response()
    if {"postcode", "latitude", "longitude"}.intersection(record):
        raise _invalid_api_response()
    if any(not valid_response_text(record.get(field)) for field in REQUEST_FIELDS):
        raise _invalid_api_response()
    if record.get("description") is not None and not valid_response_text(record["description"]):
        raise _invalid_api_response()

    # Both fields are optional together for compatibility with the currently
    # merged backend. If the backend provides either, the full pair is required.
    has_emergency = "emergency" in record
    has_revision = "description_revision" in record
    if has_emergency != has_revision:
        raise _invalid_api_response()
    if has_revision:
        if type(record["description_revision"]) is not int or record["description_revision"] < 1:
            raise _invalid_api_response()
        if record["emergency"] is not None:
            _validated_emergency(record["emergency"])
    return record


def fetch_emergency_flags(user, request_id):
    """Return the request's emergency flags, preserving newest-first order."""
    payload = request_json(user, f"/api/requests/{request_id}/emergency-flags")
    if (
        not isinstance(payload, dict)
        or type(payload.get("count")) is not int
        or payload["count"] < 0
        or not isinstance(payload.get("results"), list)
        or payload["count"] != len(payload["results"])
    ):
        raise _invalid_api_response()
    return [_validated_emergency(flag, history=True) for flag in payload["results"]]


def close_emergency_flag(
    user, flag_id, outcome, note, expected_request_updated_at,
):
    """Close one emergency flag using only the agreed request fields."""
    if outcome not in ("escalated", "dismissed"):
        raise ValueError("Unknown emergency outcome.")
    payload = request_json(
        user,
        f"/api/emergency-flags/{flag_id}/close",
        method="POST",
        payload={
            "outcome": outcome,
            "note": note,
            "expected_request_updated_at": expected_request_updated_at,
        },
    )
    flag = _validated_emergency(payload)
    if flag["id"] != flag_id or flag["status"] != outcome:
        raise _invalid_api_response()
    return flag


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


def read_request_json(user, request_id, suffix=""):
    """Use a read-only token for one support request or its duplicate-review data."""
    if not is_valid_id(request_id):
        raise APIError("invalid_request", "Invalid support request ID.", 400)
    return request_json(
        user, f"/api/requests/{request_id}{suffix}",
        expected_status=200, token_issuer=partial(issue_request_token, read_only=True),
        response_byte_limit=1024 * 1024,
    )


def fetch_request(user, request_id):
    try:
        payload = read_request_json(user, request_id)
    except APIUnavailable as error:
        raise APIUnavailable("Support request details are temporarily unavailable.") from error
    except APIError as error:
        if error.status == 404:
            raise RequestNotFound() from error
        raise APIError(error.code, "Support request details could not be loaded.", error.status) from error
    record = _validated_request(payload)
    if (
        record["id"] != request_id or record["category"] not in dict(CATEGORIES)
        or record["status"] not in dict(STATUSES)
    ):
        raise _invalid_api_response()
    return record


def create_support_request(user, values):
    outcome = None
    if values.get("postcode"):
        payload, outcome = request_json(
            user, "/api/requests", method="POST", payload=values,
            expected_status=201, timeout=LOCATION_WRITE_TIMEOUT, lookup_outcome=True,
        )
        if outcome is None:
            raise _invalid_api_response()
    else:
        payload = request_json(user, "/api/requests", method="POST", payload=values)
    record = _validated_request(payload)
    if record["id"] <= 0 or record["status"] != "open":
        raise APIError(
            "invalid_api_response", "Unexpected response from the Flask API.", 502
        )
    return {**record, "lookup_outcome": outcome} if outcome else record


def _validated_request_location(payload):
    fields = {"town_city", "area", "postcode", "position_status", "request_updated_at"}
    if not isinstance(payload, dict) or set(payload) != fields:
        raise _invalid_api_response()
    if any(not isinstance(payload[name], str) for name in ("town_city", "area")):
        raise _invalid_api_response()
    postcode = payload["postcode"]
    try:
        canonical = canonical_postcode(postcode)
    except ValueError:
        raise _invalid_api_response() from None
    valid_states = ("missing",) if postcode is None else ("postcode_only", "approximate")
    if (
        canonical != postcode or payload["position_status"] not in valid_states
        or not isinstance(payload["request_updated_at"], str) or not payload["request_updated_at"]
    ):
        raise _invalid_api_response()
    return payload


def fetch_request_location(user, request_id):
    return _validated_request_location(request_json(
        user, f"/api/requests/{request_id}/location", expected_status=200,
    ))


def update_request_location(user, request_id, values):
    reply = request_json(
        user, f"/api/requests/{request_id}/location", method="PATCH", payload=values,
        expected_status=200, timeout=LOCATION_WRITE_TIMEOUT, lookup_outcome=True,
    )
    payload, outcome = reply
    location = _validated_request_location(payload)
    if (
        (values["action"] == "set" and any(
            location[name] != values[name] for name in ("town_city", "area", "postcode") if name in values
        ))
        or (values.get("postcode") and location["position_status"] == "postcode_only" and outcome is None)
        or (outcome and values["action"] != "set")
        or (outcome in ("not_found", "unavailable", "invalid_response") and location["position_status"] != "postcode_only")
        or (values["action"] == "remove" and location["position_status"] != "missing")
        or ((values["action"] == "retry_lookup" or outcome == "resolved")
            and location["position_status"] != "approximate")
    ):
        raise _invalid_api_response()
    return location, outcome


def update_request_status(user, request_id, status):
    payload = request_json(
        user,
        f"/api/requests/{request_id}",
        method="PATCH",
        payload={"status": status},
    )
    return _validated_request(payload)


def update_request(user, request_id, values, expected_version):
    """Save edited request fields against the staff-reviewed version."""
    if not is_valid_id(request_id):
        raise APIError("invalid_request", "Invalid support request ID.", 400)
    payload = request_json(
        user,
        f"/api/requests/{request_id}",
        method="PATCH",
        payload={**values, "expected_request_updated_at": expected_version},
        expected_status=200,
    )
    record = _validated_request(payload)
    if record["id"] != request_id:
        raise _invalid_api_response()
    return record


def delete_request(user, request_id, expected_version):
    """Soft-delete one request; the body is omitted as the API requires."""
    if not is_valid_id(request_id):
        raise APIError("invalid_request", "Invalid support request ID.", 400)
    request_json(
        user,
        f"/api/requests/{request_id}",
        method="DELETE",
        params={"expected_request_updated_at": expected_version},
        expected_status=204,
    )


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


def fetch_bookings(user, filters=None):
    """Return bookings using the documented server-side filters.

    Filter values are checked again here so a malformed reply is never shown
    as a valid result for the filters the staff member asked for.
    """
    filters = filters or {}
    params = {}
    for field in ("request_id", "centre_id"):
        if filters.get(field) is not None:
            params[field] = filters[field]
    if filters.get("status") is not None:
        params["status"] = filters["status"]
    if filters.get("needs_reassignment") is not None:
        params["needs_reassignment"] = (
            "true" if filters["needs_reassignment"] else "false"
        )
    payload = request_json(
        user,
        "/api/bookings",
        params=params or None,
        token_issuer=issue_booking_token,
        expected_status=200,
    )
    if not isinstance(payload, list):
        raise APIError(
            "invalid_api_response", "Unexpected response from the Flask API.", 502
        )
    bookings = [_validated_booking(record) for record in payload]
    for field in ("request_id", "centre_id"):
        if filters.get(field) is not None and any(
            booking[field] != filters[field] for booking in bookings
        ):
            raise APIError(
                "invalid_api_response", "Unexpected response from the Flask API.", 502
            )
    for field in ("status", "needs_reassignment"):
        if filters.get(field) is not None and any(
            booking[field] != filters[field] for booking in bookings
        ):
            raise APIError(
                "invalid_api_response", "Unexpected response from the Flask API.", 502
            )
    return bookings


def fetch_booking(user, booking_id):
    """Return one booking, rejecting a reply that identifies another record."""
    booking = _validated_booking(request_json(
        user,
        f"/api/bookings/{booking_id}",
        token_issuer=issue_booking_token,
        expected_status=200,
    ))
    if booking["id"] != booking_id:
        raise APIError(
            "invalid_api_response", "Unexpected response from the Flask API.", 502
        )
    return booking


def cancel_booking(user, booking_id):
    """Cancel one active booking without retrying an uncertain write."""
    booking = _validated_booking(request_json(
        user,
        f"/api/bookings/{booking_id}",
        method="PATCH",
        payload={"status": "cancelled"},
        token_issuer=issue_booking_token,
        expected_status=200,
    ))
    if booking["id"] != booking_id or booking["status"] != "cancelled":
        raise APIError(
            "invalid_api_response", "Unexpected response from the Flask API.", 502
        )
    return booking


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


def _validated_centre(record, centre_id=None):
    if (
        not isinstance(record, dict)
        or type(record.get("id")) is not int or record["id"] <= 0
        or (centre_id is not None and record["id"] != centre_id)
        or not isinstance(record.get("name"), str)
        or type(record.get("capacity")) is not int or record["capacity"] < 0
        or type(record.get("available_places")) is not int
        or not 0 <= record["available_places"] <= record["capacity"]
        or type(record.get("is_open")) is not bool
        or type(record.get("is_archived")) is not bool
        or (not record["is_open"] and record["available_places"] != 0)
        or (record["is_archived"] and record["is_open"])
        or any(record.get(field) is not None and not isinstance(record[field], str)
               for field in ("area", "opening_hours", "address", "postcode"))
        or not valid_location_record(record)
        or (record.get("opening_hours") is not None and re.fullmatch(
            r"(?:[01][0-9]|2[0-3]):[0-5][0-9]-(?:[01][0-9]|2[0-3]):[0-5][0-9]",
            record["opening_hours"],
        ) is None)
    ):
        raise APIError("invalid_api_response", "Unexpected response from the Flask API.", 502)
    return {field: record.get(field) for field in CENTRE_PUBLIC_FIELDS}


def lookup_centre_location(user, postcode):
    """Send only the normalised postcode and confirm the limited proposal contract."""
    proposal = request_json(
        user,
        "/api/centres/location/lookup",
        method="POST",
        payload={"postcode": postcode},
        token_issuer=issue_centre_token,
        expected_status=200,
    )
    if (
        not isinstance(proposal, dict)
        or proposal.get("postcode") != postcode
        or proposal.get("location_source") != "postcode"
        or not valid_location_record(proposal)
        or not isinstance(proposal.get("lookup_receipt"), str)
        or not 0 < len(proposal["lookup_receipt"]) <= 2048
    ):
        raise APIError(
            "invalid_api_response", "Unexpected location lookup response.", 502
        )
    return {
        key: proposal[key]
        for key in (
            "postcode",
            "latitude",
            "longitude",
            "location_source",
            "lookup_receipt",
        )
    }


def _saved_values_match(centre, values):
    """Verify persisted fields while keeping transport-only confirmation out of responses."""
    return all(
        field in centre and centre[field] == value
        for field, value in values.items()
        if field not in {"location_confirmed", "lookup_receipt", "expected_location"}
    )


def fetch_centre(user, centre_id):
    return _validated_centre(request_json(
        user, f"/api/centres/{centre_id}", token_issuer=issue_booking_token,
        expected_status=200,
    ), centre_id)


def create_centre(user, values):
    centre = _validated_centre(request_json(
        user, "/api/centres", method="POST", payload=values,
        token_issuer=issue_centre_token, expected_status=201,
    ))
    if not centre["is_open"] or centre["is_archived"] or not _saved_values_match(centre, values) or centre["available_places"] != centre["capacity"]:
        raise APIError("invalid_api_response", "Centre creation could not be confirmed.", 502)
    return centre


def update_centre(user, centre_id, values):
    centre = _validated_centre(request_json(
        user, f"/api/centres/{centre_id}", method="PATCH", payload=values,
        token_issuer=issue_centre_token, expected_status=200,
    ), centre_id)
    if centre["is_archived"] or not _saved_values_match(centre, values):
        raise APIError("invalid_api_response", "Centre update could not be confirmed.", 502)
    return centre


def reopen_centre(user, centre_id):
    centre = _validated_centre(request_json(
        user, f"/api/centres/{centre_id}/reopen", method="POST", payload={},
        token_issuer=issue_centre_token, expected_status=200,
    ), centre_id)
    if not centre["is_open"] or centre["is_archived"]:
        raise APIError("invalid_api_response", "Centre reopening could not be confirmed.", 502)
    return centre


def archive_centre(user, centre_id):
    return request_json(
        user, f"/api/centres/{centre_id}", method="DELETE", payload={},
        token_issuer=issue_centre_token, expected_status=204,
    )
