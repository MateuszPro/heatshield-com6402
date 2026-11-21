import json
from ipaddress import ip_address
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from django.conf import settings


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


def _local_api_url():
    base_url = settings.HEATSHIELD_API_URL.rstrip("/")
    parsed = urlsplit(base_url)
    if parsed.scheme != "http" or not parsed.hostname or parsed.username or parsed.password:
        raise APIUnavailable("The Flask API must use a local HTTP address.")
    try:
        is_loopback = parsed.hostname == "localhost" or ip_address(
            parsed.hostname
        ).is_loopback
    except ValueError:
        is_loopback = False
    if not is_loopback or parsed.query or parsed.fragment:
        raise APIUnavailable("The Flask API must be bound to this computer.")
    return base_url


def _decode_json(body):
    try:
        return json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise APIError(
            "invalid_api_response", "Unexpected response from the Flask API.", 502
        ) from error


def request_json(path, method="GET", params=None, payload=None):
    url = _local_api_url() + path
    if params:
        url += "?" + urlencode(params)

    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"

    outgoing = Request(url, data=data, headers=headers, method=method)
    try:
        with urlopen(outgoing, timeout=settings.HEATSHIELD_API_TIMEOUT) as response:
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
    except (URLError, TimeoutError, OSError) as error:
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
    return record


def fetch_requests(params=None):
    payload = request_json("/api/requests", params=params)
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


def fetch_request(request_id):
    for record in fetch_requests():
        if record["id"] == request_id:
            return record
    raise RequestNotFound()


def update_request_status(request_id, status):
    payload = request_json(
        f"/api/requests/{request_id}",
        method="PATCH",
        payload={"status": status},
    )
    return _validated_request(payload)
