
# This client sends staff tokens only to validated Flask URLs, without redirects.
# Loopback HTTP stays direct; remote servers require verified HTTPS.

import json
import logging
import re
from http.client import HTTPException
from ipaddress import ip_address
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from backend.centre_location import LOCATION_FIELDS
from django.conf import settings

from .api_tokens import issue_booking_token
from .centre_locations import valid_location_record


_LOGGER = logging.getLogger(__name__)
_CORE_CENTRE_FIELDS = ("id", "name", "area", "capacity", "opening_hours", "is_open",
                       "available_places", "is_archived")
CENTRE_PUBLIC_FIELDS = (*_CORE_CENTRE_FIELDS, *LOCATION_FIELDS)


class FlaskAPIError(Exception):
    """Represent a problem communicating with Flask."""


class _NoRedirects(HTTPRedirectHandler):
    """Keep authenticated requests at their original destination."""

    def http_error_302(self, req, fp, code, msg, headers):
        """Leave the original stream to urllib's HTTPError handler, without parsing Location."""
        return None

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


def _api_endpoint(base_url, path):
    """Validate the base URL and identify direct loopback HTTP requests."""
    if (
        not isinstance(base_url, str)
        or not base_url
        or not base_url.isascii()
        or any(ord(character) <= 32 or ord(character) == 127 for character in base_url)
        or any(character in base_url for character in "\\?#")
        or re.search(r"%(?![0-9a-fA-F]{2})", base_url)
    ):
        raise ValueError("Invalid API URL.")

    parts = urlsplit(base_url)
    hostname = parts.hostname
    if (
        parts.scheme not in ("http", "https")
        or not hostname
        or parts.username is not None
        or parts.password is not None
        or "%" in hostname
        or not re.fullmatch(r"(?:\[[^\]]+\]|[^:\[\]]+)(?::[0-9]+)?", parts.netloc)
        or (parts.port is not None and not 1 <= parts.port <= 65535)
    ):
        raise ValueError("Invalid API URL.")

    try:
        address = ip_address(hostname)
    except ValueError:
        dns_name = hostname.removesuffix(".")
        if (
            parts.netloc.startswith("[")
            or len(dns_name) > 253
            or dns_name.replace(".", "").isdigit()
            or any(not re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
                   for label in dns_name.split("."))
        ):
            raise ValueError("Invalid API hostname.") from None
        loopback = hostname == "localhost"
    else:
        loopback = address.is_loopback

    if parts.scheme == "http" and not loopback:
        raise ValueError("HTTPS is required for remote API servers.")

    return base_url.rstrip("/") + path, parts.scheme == "http" and loopback


def _centres_endpoint(base_url):
    return _api_endpoint(base_url, "/api/centres")


def get_cooling_centres(user, archived=False):
    """Retrieve cooling centres using the Django staff identity."""

    try:
        endpoint, direct_http = _centres_endpoint(settings.HEATSHIELD_FLASK_API_URL)
        if archived:
            endpoint += "?archived=true"
        api_request = Request(endpoint)
        handlers = [_NoRedirects()]
        if direct_http:
            handlers.append(ProxyHandler({}))
        opener = build_opener(*handlers)
    except ValueError:
        raise FlaskAPIError(
            "Cooling centre information is currently unavailable."
        ) from None

    token = issue_booking_token(user)
    api_request.add_header("Authorization", f"Bearer {token}")

    try:
        with opener.open(api_request, timeout=5) as response:
            centres = json.load(response)

    except (OSError, HTTPException, ValueError):
        raise FlaskAPIError(
            "Cooling centre information is currently unavailable."
        ) from None

    if not isinstance(centres, list) or any(
        not isinstance(centre, dict)
        or type(centre.get("id")) is not int
        or not isinstance(centre.get("name"), str)
        or type(centre.get("capacity")) is not int
        or type(centre.get("available_places")) is not int
        or type(centre.get("is_open")) is not bool
        or ("is_archived" in centre and type(centre["is_archived"]) is not bool)
        or (archived and centre.get("is_archived") is not True)
        or (not archived and centre.get("is_archived") is True)
        or (centre.get("is_archived") and centre["is_open"])
        or centre["capacity"] < 0
        or centre["available_places"] < 0
        or centre["available_places"] > centre["capacity"]
        or (not centre["is_open"] and centre["available_places"] != 0)
        or any(
            centre.get(field) is not None and not isinstance(centre[field], str)
            for field in ("area", "opening_hours")
        )
        for centre in centres
    ):
        raise FlaskAPIError("Unexpected response from the Flask API.")

    listed = []
    invalid_location = False
    for centre in centres:
        fields = CENTRE_PUBLIC_FIELDS
        if not valid_location_record(centre):
            fields = _CORE_CENTRE_FIELDS
            invalid_location = True
        # Links, markers and occupancy are derived locally from public fields.
        listed.append({field: centre[field] for field in fields if field in centre})
    if invalid_location:
        _LOGGER.warning("Invalid optional location data omitted from the cooling centre list.")
    return listed
