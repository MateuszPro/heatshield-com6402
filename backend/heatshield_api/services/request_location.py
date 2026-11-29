"""Derive private request positions and read them for local Flask calculations."""

from sqlalchemy import select

from ..errors import ApplicationError
from ..models import SupportRequest
from ..request_values import OPEN_REQUEST_STATUSES
from .geocoding import GeocodingService


LOOKUP_FAILURES = {
    "postcode_not_found": "not_found",
    "geocoding_invalid_response": "invalid_response",
    "geocoding_unavailable": "unavailable",
}


def lookup_position(postcode, *, allow_postcode_only):
    """Only known provider failures can fall back to saving a valid postcode."""
    if not postcode:
        return None, None
    try:
        return GeocodingService().coordinates(postcode), "resolved"
    except ApplicationError as error:
        if not allow_postcode_only or error.code not in LOOKUP_FAILURES:
            raise
        return None, LOOKUP_FAILURES[error.code]


def require_editable_location(row, expected_version=None):
    if expected_version is not None and row.updated_at != expected_version:
        raise ApplicationError(
            "request_changed", "The request changed. Reload it before editing.", 409
        )
    if row.status not in OPEN_REQUEST_STATUSES:
        raise ApplicationError(
            "request_closed", "A closed request's support location is read-only.", 409
        )


def coordinates_for_requests(session, request_ids):
    """Read approximate pairs inside the caller's transaction; omit deleted/missing IDs."""
    records = session.execute(
        select(
            SupportRequest.id, SupportRequest.latitude, SupportRequest.longitude
        ).where(SupportRequest.id.in_(request_ids), SupportRequest.deleted_at.is_(None))
    )
    return {
        request_id: (latitude, longitude) if latitude is not None else None
        for request_id, latitude, longitude in records
    }
