"""Fetch one complete, validated Flask summary for a dashboard download."""

import re
from contextlib import closing
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from .api import APIError, APIUnavailable, _invalid_api_response, _read_response
from .api_tokens import issue_report_token
from .flask_client import _api_endpoint, _NoRedirects
from .report_export_validation import validate_report


REPORT_TYPES = {"csv": "text/csv", "json": "application/json"}
MAX_REPORT_BYTES = 16 * 1024


def _header_values(response, name):
    return [value for key, value in response.headers.items() if key.lower() == name]


def _report_body(response, report_format):
    body = _read_response(response, MAX_REPORT_BYTES)
    lengths = _header_values(response, "content-length")
    if lengths and lengths != [str(len(body))]:
        raise _invalid_api_response()

    if response.status == 403:
        raise APIError("forbidden", "You do not have access to this report.", 403)
    if response.status == 503:
        raise APIUnavailable()
    if response.status != 200:
        raise _invalid_api_response()

    media = _header_values(response, "content-type")
    encodings = _header_values(response, "content-encoding")
    expected = re.escape(REPORT_TYPES[report_format])
    if (
        len(media) != 1
        or not re.fullmatch(
            expected + r'(?:[ \t]*;[ \t]*charset[ \t]*=[ \t]*(?:utf-8|"utf-8"))?',
            media[0].strip(" \t"),
            re.IGNORECASE | re.ASCII,
        )
        or [value.lower() for value in encodings] not in ([], ["identity"])
    ):
        raise _invalid_api_response()
    try:
        validate_report(body, report_format)
    except ValueError:
        raise _invalid_api_response() from None
    return body


def download_summary(user, report_format: str) -> bytes:
    """Send a scoped bearer token to the configured report endpoint."""
    if not isinstance(report_format, str) or report_format not in REPORT_TYPES:
        raise APIError("invalid_request", "Choose CSV or JSON for the download.", 400)
    try:
        endpoint, direct_http = _api_endpoint(
            settings.HEATSHIELD_FLASK_API_URL, "/api/reports/summary"
        )
        token = issue_report_token(user)
    except (ValueError, ImproperlyConfigured):
        raise APIUnavailable() from None

    request = Request(
        endpoint + "?" + urlencode({"format": report_format}),
        headers={"Accept": REPORT_TYPES[report_format]},
    )
    request.add_unredirected_header("Authorization", f"Bearer {token}")
    handlers = [_NoRedirects()]
    if direct_http:
        handlers.append(ProxyHandler({}))
    try:
        opener = build_opener(*handlers)
        try:
            stream = opener.open(request, timeout=settings.HEATSHIELD_API_TIMEOUT)
        except HTTPError as error:
            # HTTP errors own a readable stream too. Apply the same bound and cleanup.
            stream = error
        with closing(stream):
            return _report_body(stream, report_format)
    except (OSError, HTTPException):
        raise APIUnavailable() from None
