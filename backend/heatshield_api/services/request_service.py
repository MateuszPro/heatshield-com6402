"""Support-request use cases and audited mutation inside caller-owned transactions."""

from sqlalchemy import func, or_, select

from backend.timestamps import next_version, utc_now

from ..db import get_session, transaction
from ..errors import ApplicationError
from ..models import Booking, SupportRequest
from ..representations import request_location_response
from ..request_validation import (
    LOCALITY_FIELDS, SEARCH_FIELDS, clean_location_edit, clean_request_filters, clean_request_values,
    require_current_version,
)
from ..validation import is_valid_id, parse_path_id
from .audit_service import PRIVATE_REQUEST_FIELDS
from .emergency_service import (
    CLOSED_REQUEST_STATUSES, emergency_review_required, has_open_flag, matched_groups,
    open_flag_exists, raise_flag_if_needed, request_response, request_responses,
)
from .request_audit_service import record_request_changes, record_request_deletion
from .request_location import LOOKUP_FAILURES, lookup_position, require_editable_location


ACTIVE_BOOKING_MESSAGE = (
    "Cancel the active booking before changing its request category or closing the request."
)


def find_request(session, request_id):
    """Load an undeleted request freshly within the caller's snapshot or lock."""
    parsed_id = request_id if is_valid_id(request_id) else (
        parse_path_id(request_id) if isinstance(request_id, str) else None
    )
    if parsed_id is None:
        return None
    return session.scalar(select(SupportRequest).where(
        SupportRequest.id == parsed_id, SupportRequest.deleted_at.is_(None),
    ).execution_options(populate_existing=True))


def require_request(session, request_id):
    row = find_request(session, request_id)
    if row is None:
        raise ApplicationError('request_not_found', 'Support request not found.', 404)
    return row


def has_active_booking(session, request_id):
    return session.scalar(select(Booking.id).where(
        Booking.request_id == request_id, Booking.status == 'active',
    )) is not None


def apply_request_changes(session, row, values):
    """Validate and audit actual changes without starting or ending a transaction.

    The caller must obtain the write lock and load the current request first.
    Manual updates and AI approval share these invariants, while AI-specific
    readiness, safety and stale-version policy remains with its workflow.
    """
    if not session.in_transaction():
        raise RuntimeError('Request mutation requires a caller-owned write transaction.')
    _apply_validated_changes(session, row, clean_request_values(values))


def _apply_validated_changes(session, row, clean):
    """Apply trusted service values in an existing write transaction."""
    changes = {field: value for field, value in clean.items() if getattr(row, field) != value}
    incompatible_change = (
        ('category' in changes and changes['category'] != 'cooling_space')
        or changes.get('status') in ('resolved', 'cancelled')
    )
    if incompatible_change and has_active_booking(session, row.id):
        raise ApplicationError('active_booking_conflict', ACTIVE_BOOKING_MESSAGE, 409)
    # US10c: an open flag, or one this change would raise, cannot be hidden by
    # closing the request.
    if changes.get('status') in CLOSED_REQUEST_STATUSES and (
        has_open_flag(session, row.id)
        or ('description' in changes and matched_groups(changes['description']))
    ):
        raise emergency_review_required('closing the request')
    if not changes.keys().isdisjoint(LOCALITY_FIELDS):
        require_editable_location(row)
    if not changes:
        return
    # The check runs again when the description changes or a closed request reopens.
    check_emergency = 'description' in changes or (
        row.status in CLOSED_REQUEST_STATUSES
        and changes.get('status') not in (None, *CLOSED_REQUEST_STATUSES)
    )
    # Detect actual changes once, including private fields. Future request
    # lifecycle policy belongs here, within the same transaction as the save.
    audit_before = {
        field: getattr(row, field) for field in ('status', 'category', 'priority')
        if field in changes
    }
    audit_after = {field: changes[field] for field in audit_before}
    private_fields = sorted(PRIVATE_REQUEST_FIELDS.intersection(changes))
    version = next_version(row.updated_at)
    for field, value in changes.items():
        setattr(row, field, value)
    if 'description' in changes:
        row.description_revision += 1
    row.updated_at = version
    session.flush()
    if check_emergency:
        raise_flag_if_needed(session, row, version)
    record_request_changes(
        session, row.id, before=audit_before, after=audit_after,
        changed_private_fields=private_fields,
    )


class RequestService:
    """Own request transactions; HTTP parsing, permissions and headers stay outside."""

    def create_request(self, data):
        record, _outcome = self.create_request_with_location(data)
        return record

    def create_request_with_location(self, data):
        clean = clean_request_values(data, creating=True)
        pair, outcome = lookup_position(clean.get('postcode'), allow_postcode_only=True)
        if pair is not None:
            clean['latitude'], clean['longitude'] = pair
        clean.setdefault('priority', 'medium')
        now = utc_now()
        session = get_session()
        with transaction(session, write=True):
            row = SupportRequest(**clean, created_at=now, updated_at=now)
            session.add(row)
            session.flush()
            raise_flag_if_needed(session, row, now)
            # Creation intentionally retains the existing no-creation-audit contract.
            return request_response(session, row), outcome

    def get_request(self, request_id):
        session = get_session()
        with transaction(session, write=False):
            # US10c: the single-request response also shows the latest emergency flag.
            return request_response(session, require_request(session, request_id))

    def get_location(self, request_id):
        session = get_session()
        with transaction(session, write=False):
            return request_location_response(require_request(session, request_id))

    def update_location(self, request_id, data):
        session = get_session()
        with transaction(session, write=False):
            row = require_request(session, request_id)
            action, expected, values = clean_location_edit(data)
            require_editable_location(row, expected)
            if action == 'retry_lookup':
                if row.postcode is None:
                    raise ApplicationError('invalid_request', 'Record a postcode before retrying.', 400)
                values['postcode'] = row.postcode
            elif action == 'remove':
                values['postcode'] = None
            elif 'postcode' in values and values['postcode'] is None and row.postcode is not None:
                raise ApplicationError(
                    'invalid_request', 'Invalid location fields.', 400,
                    fields={'postcode': 'Use Remove postcode to clear the saved postcode.'},
                )
            lookup_postcode = values.get('postcode')
            if lookup_postcode == row.postcode and row.latitude is not None:
                lookup_postcode = None

        # Release even the read snapshot while the bounded provider call runs.
        try:
            pair, outcome = lookup_position(lookup_postcode, allow_postcode_only=action == 'set')
        except ApplicationError as error:
            if action == 'retry_lookup' and error.code in LOOKUP_FAILURES:
                # The retry will not write, but its provider error still belongs to the reviewed version.
                with transaction(session, write=False):
                    row = require_request(session, request_id)
                    require_editable_location(row, expected)
            raise
        with transaction(session, write=True):
            row = require_request(session, request_id)
            require_editable_location(row, expected)
            # Every request mutation advances its version, including a change away
            # from this postcode and back while the lookup was in progress.
            if pair is not None:
                values['latitude'], values['longitude'] = pair
            elif 'postcode' in values and values['postcode'] != row.postcode:
                values.update(latitude=None, longitude=None)
            _apply_validated_changes(session, row, values)
            return request_location_response(row), outcome if action == 'set' else None

    def list_requests(self, parameters):
        filters = clean_request_filters(parameters)
        conditions = [SupportRequest.deleted_at.is_(None)]
        for name in ('category', 'status', 'priority'):
            if name in filters:
                conditions.append(getattr(SupportRequest, name) == filters[name])
        if 'area' in filters:
            conditions.append(func.heatshield_casefold(SupportRequest.area) ==
                              func.heatshield_casefold(filters['area']))
        if 'q' in filters:
            conditions.append(or_(*(func.instr(
                func.heatshield_casefold(getattr(SupportRequest, field)),
                func.heatshield_casefold(filters['q']),
            ) > 0 for field in SEARCH_FIELDS)))
        if 'emergency' in filters:
            conditions.append(open_flag_exists(SupportRequest.id))
        session = get_session()
        with transaction(session, write=False):
            # Requests with an open emergency flag come first (US10c).
            rows = session.scalars(select(SupportRequest).where(*conditions).order_by(
                open_flag_exists(SupportRequest.id).desc(), SupportRequest.id,
            ))
            results = request_responses(session, rows)
            return {'count': len(results), 'results': results}

    def update_request(self, request_id, data, *, expected_version=None):
        # The route checks existence before parsing the body, retaining precedence.
        # Validation precedes the write lock; the locked read refreshes current state.
        clean = clean_request_values(data)
        session = get_session()
        with transaction(session, write=True):
            row = require_request(session, request_id)
            require_current_version(row.updated_at, expected_version)
            apply_request_changes(session, row, clean)
            return request_response(session, row)

    def delete_request(self, request_id, *, expected_version=None):
        session = get_session()
        with transaction(session, write=True):
            row = require_request(session, request_id)
            require_current_version(row.updated_at, expected_version)
            if has_active_booking(session, row.id):
                raise ApplicationError(
                    'active_booking_conflict',
                    'Cancel the active booking before deleting its support request.', 409,
                )
            if has_open_flag(session, row.id):
                raise emergency_review_required('deleting the request')
            row.deleted_at = utc_now()
            row.updated_at = next_version(row.updated_at)
            session.flush()
            record_request_deletion(session, row.id, deleted_at=row.deleted_at)
