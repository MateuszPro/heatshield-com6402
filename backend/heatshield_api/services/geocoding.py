"""Bounded, credential-free Postcodes.io lookups and staff-bound confirmation receipts."""

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from contextlib import closing
import http.client
import json
import socket
import ssl
from threading import BoundedSemaphore, Lock
from time import monotonic
from urllib.parse import quote

from flask import current_app, g
from itsdangerous import BadData, URLSafeTimedSerializer

from backend.centre_location import canonical_postcode, coordinate
from ..errors import ApplicationError


LOOKUP_BUDGET = 3.0
_MAX_BODY = 16 * 1024
# No waiting queue: slow name resolution cannot consume unbounded workers.
_WORKERS = ThreadPoolExecutor(max_workers=4, thread_name_prefix="centre-geocoding")
_SLOTS = BoundedSemaphore(4)
_RECEIPT_AGE = 600


def _unavailable():
    return ApplicationError(
        "geocoding_unavailable", "Postcode lookup is temporarily unavailable.", 503
    )


def _invalid_response():
    return ApplicationError(
        "geocoding_invalid_response",
        "The postcode service returned an invalid response.",
        502,
    )


def _not_found():
    return ApplicationError(
        "postcode_not_found", "No current location was found for this postcode.", 404
    )


class _Deadline:
    """Interrupt an active socket when the overall DNS/TLS/HTTP budget expires."""

    def __init__(self):
        self.end = monotonic() + LOOKUP_BUDGET
        self.lock = Lock()
        self.socket = None
        self.cancelled = False

    def remaining(self):
        seconds = self.end - monotonic()
        if seconds <= 0:
            raise _unavailable()
        return seconds

    def attach(self, sock):
        with self.lock:
            if self.cancelled:
                raise _unavailable()
            self.socket = sock

    def cancel(self):
        with self.lock:
            self.cancelled = True
            if self.socket is not None:
                try:
                    self.socket.shutdown(socket.SHUT_RDWR)
                except OSError:
                    # The worker may have closed the socket at the deadline.
                    return


def _invalid_json_number(_value):
    raise ValueError("Non-finite value in provider JSON.")


def _content_length(headers):
    length = headers.get("Content-Length")
    if length is None:
        return None
    if (
        len(length) > 10
        or not length.isascii()
        or not length.isdigit()
        or int(length) > _MAX_BODY
        or headers.get("Transfer-Encoding") is not None
    ):
        raise _invalid_response()
    return int(length)


def _decode_reply(reply, postcode, deadline):
    if reply.status == 429 or 500 <= reply.status <= 599:
        raise _unavailable()
    if reply.status not in (200, 404):
        raise _invalid_response()
    if (
        reply.headers.get("Content-Type", "").split(";")[0].strip().lower()
        != "application/json"
    ):
        raise _invalid_response()

    if reply.headers.get("Content-Encoding", "identity").lower() != "identity":
        raise _invalid_response()
    length = _content_length(reply.headers)
    body = bytearray()
    while len(body) <= _MAX_BODY:
        deadline.remaining()
        chunk = reply.read1(_MAX_BODY + 1 - len(body))
        if not chunk:
            break
        body.extend(chunk)
    if len(body) > _MAX_BODY or (length is not None and len(body) != length):
        raise _invalid_response()
    try:
        payload = json.loads(body.decode("utf-8"), parse_constant=_invalid_json_number)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise _invalid_response() from None
    if (
        not isinstance(payload, dict)
        or type(payload.get("status")) is not int
        or payload["status"] != reply.status
    ):
        raise _invalid_response()
    if reply.status == 404 or "terminated" in payload:
        raise _not_found()
    result = payload.get("result")
    if not isinstance(result, dict):
        raise _invalid_response()
    if result.get("date_of_termination") is not None:
        raise _not_found()
    try:
        if canonical_postcode(result.get("postcode")) != postcode:
            raise _invalid_response()
        pair = tuple(
            coordinate(result.get(field), field) for field in ("latitude", "longitude")
        )
    except ValueError:
        raise _invalid_response() from None
    deadline.remaining()
    return pair


def _read_provider(postcode, deadline):
    # Direct HTTPSConnection uses certificate/hostname verification and neither
    # follows redirects nor forwards environment proxy or application credentials.
    try:
        with closing(
            http.client.HTTPSConnection(
                "api.postcodes.io",
                timeout=min(1.5, deadline.remaining()),
                context=ssl.create_default_context(),
            )
        ) as connection:
            connection.connect()
            deadline.attach(connection.sock)
            deadline.remaining()
            connection.request(
                "GET",
                "/postcodes/" + quote(postcode, safe=""),
                headers={"Accept": "application/json", "Accept-Encoding": "identity"},
            )
            with closing(connection.getresponse()) as reply:
                return _decode_reply(reply, postcode, deadline)
    except (OSError, http.client.HTTPException):
        raise _unavailable() from None


def _signer():
    return URLSafeTimedSerializer(
        current_app.config["API_JWT_SECRET"],
        salt="heatshield.centre.postcode-receipt.v1",
    )


def verify_receipt(receipt, postcode, latitude, longitude):
    """Accept only this staff member's recent proposal for the effective postcode."""
    if isinstance(receipt, str) and len(receipt) <= 2048 and receipt.isascii():
        try:
            claims = _signer().loads(receipt, max_age=_RECEIPT_AGE)
        except BadData:
            pass
        else:
            if claims == [g.staff_user_id, postcode, latitude, longitude]:
                return
    raise ApplicationError(
        "invalid_request",
        "A new postcode lookup is required.",
        400,
        fields={
            "lookup_receipt": "Repeat the lookup and confirm the matching coordinates."
        },
    )


class GeocodingService:
    """Return proposals without opening a database transaction or saving a centre."""

    def coordinates(self, postcode):
        postcode = self._required_postcode(postcode)
        deadline = _Deadline()
        if not _SLOTS.acquire(blocking=False):
            raise _unavailable()
        try:
            future = _WORKERS.submit(_read_provider, postcode, deadline)
        except RuntimeError:
            _SLOTS.release()
            raise _unavailable() from None
        future.add_done_callback(lambda _completed: _SLOTS.release())
        try:
            return future.result(timeout=deadline.remaining())
        except FutureTimeout:
            raise _unavailable() from None
        finally:
            # Also closes an unfinished header/body read following slow progress.
            deadline.cancel()

    @staticmethod
    def _required_postcode(raw):
        try:
            postcode = canonical_postcode(raw)
        except ValueError:
            postcode = None
        if not postcode:
            raise ApplicationError(
                "invalid_request",
                "Supply a full UK postcode.",
                400,
                fields={"postcode": "Enter a full UK unit postcode."},
            )
        return postcode

    def lookup(self, data):
        if not isinstance(data, dict) or set(data) != {"postcode"}:
            raise ApplicationError(
                "invalid_request",
                "Supply only the postcode.",
                400,
                fields={"postcode": "A postcode is required as the only field."},
            )
        postcode = self._required_postcode(data["postcode"])
        latitude, longitude = self.coordinates(postcode)
        return {
            "postcode": postcode,
            "latitude": latitude,
            "longitude": longitude,
            "location_source": "postcode",
            "lookup_receipt": _signer().dumps(
                [g.staff_user_id, postcode, latitude, longitude]
            ),
        }
