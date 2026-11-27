"""Support-request use cases and audited mutation inside caller-owned transactions."""

from sqlalchemy import func, or_, select

from backend.timestamps import next_version, utc_now

from ..db import get_session, transaction
from ..errors import ApplicationError
from ..models import Booking, SupportRequest
from ..representations import support_request_response
from ..request_validation import SEARCH_FIELDS, clean_request_filters, clean_request_values
from ..validation import is_valid_id, parse_path_id
from .audit_service import PRIVATE_REQUEST_FIELDS
from .request_audit_service import record_request_changes, record_request_deletion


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
    clean = clean_request_values(values)
    changes = {field: value for field, value in clean.items() if getattr(row, field) != value}
    incompatible_change = (
        ('category' in changes and changes['category'] != 'cooling_space')
        or changes.get('status') in ('resolved', 'cancelled')
    )
    if incompatible_change and has_active_booking(session, row.id):
        raise ApplicationError('active_booking_conflict', ACTIVE_BOOKING_MESSAGE, 409)
    if not changes:
        return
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
    row.updated_at = version
    session.flush()
    record_request_changes(
        session, row.id, before=audit_before, after=audit_after,
        changed_private_fields=private_fields,
    )


class RequestService:
    """Own request transactions; HTTP parsing, permissions and headers stay outside."""

    def create_request(self, data):
        clean = clean_request_values(data, creating=True)
        clean.setdefault('priority', 'medium')
        now = utc_now()
        session = get_session()
        with transaction(session, write=True):
            row = SupportRequest(**clean, created_at=now, updated_at=now)
            session.add(row)
            session.flush()
            # Creation intentionally retains the existing no-creation-audit contract.
            return support_request_response(row)

    def get_request(self, request_id):
        session = get_session()
        with transaction(session, write=False):
            return support_request_response(require_request(session, request_id))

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
        session = get_session()
        with transaction(session, write=False):
            rows = session.scalars(select(SupportRequest).where(*conditions).order_by(SupportRequest.id))
            results = [support_request_response(row) for row in rows]
            return {'count': len(results), 'results': results}

    def update_request(self, request_id, data):
        # The route checks existence before parsing the body, retaining precedence.
        # Validation precedes the write lock; the locked read refreshes current state.
        clean = clean_request_values(data)
        session = get_session()
        with transaction(session, write=True):
            row = require_request(session, request_id)
            apply_request_changes(session, row, clean)
            return support_request_response(row)

    def delete_request(self, request_id):
        session = get_session()
        with transaction(session, write=True):
            row = require_request(session, request_id)
            if has_active_booking(session, row.id):
                raise ApplicationError(
                    'active_booking_conflict',
                    'Cancel the active booking before deleting its support request.', 409,
                )
            row.deleted_at = utc_now()
            row.updated_at = next_version(row.updated_at)
            session.flush()
            record_request_deletion(session, row.id, deleted_at=row.deleted_at)
