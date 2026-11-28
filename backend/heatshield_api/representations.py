"""Explicit public response fields, independent of ORM column discovery.

Adding a stored field does not change an API response. Public additions require
an agreed contract and a deliberate change to these mappings and their tests.
"""


def support_request_response(row):
    return {
        'id': row.id,
        'resident_name': row.resident_name,
        'phone_number': row.phone_number,
        'town_city': row.town_city,
        'area': row.area,
        'category': row.category,
        'status': row.status,
        'priority': row.priority,
        'created_at': row.created_at,
        'updated_at': row.updated_at,
        'description': row.description,
        # US10c: part of the agreed contract; the emergency field is added by
        # emergency_service.request_responses.
        'description_revision': row.description_revision,
    }


def request_location_response(row):
    """Render the authorised detail panel without exposing resident coordinates."""
    if row.postcode is None:
        status = "missing"
    elif row.latitude is None:
        status = "postcode_only"
    else:
        status = "approximate"
    return {
        "town_city": row.town_city,
        "area": row.area,
        "postcode": row.postcode,
        "position_status": status,
        "request_updated_at": row.updated_at,
    }


def booking_response(row):
    return {
        'id': row.id,
        'request_id': row.request_id,
        'centre_id': row.centre_id,
        'status': row.status,
        'needs_reassignment': row.needs_reassignment,
        'created_at': row.created_at,
        'updated_at': row.updated_at,
    }


def centre_response(row, *, available_places):
    return {
        'id': row.id,
        'name': row.name,
        'capacity': row.capacity,
        'is_open': row.is_open,
        'is_archived': row.deleted_at is not None,
        'address': row.address,
        'postcode': row.postcode,
        'latitude': row.latitude,
        'longitude': row.longitude,
        'location_source': row.location_source,
        'available_places': available_places,
        'area': row.area,
        'opening_hours': row.opening_hours,
    }


def duplicate_review_response(row, *, is_current=None):
    response = {
        'id': row.id,
        'request_id_low': row.request_id_low,
        'request_id_high': row.request_id_high,
        'version_low': row.version_low,
        'version_high': row.version_high,
        'decision': row.decision,
        'staff_user_id': row.staff_user_id,
        'created_at': row.created_at,
    }
    # Currentness belongs only to the history response, not create/replay.
    if is_current is not None:
        response['is_current'] = is_current
    return response
