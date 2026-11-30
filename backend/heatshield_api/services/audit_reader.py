"""Read the immutable audit table in one SQLite snapshot per request."""

from sqlalchemy import LargeBinary, and_, case, cast, func, select

from backend.audit_query import audit_filter_terms
from backend.audit_representation import MAX_STATE_LENGTH, audit_detail, audit_summary
from backend.audit_values import AUDIT_ACTIONS

from ..db import get_session, transaction
from ..models import AuditLog


def _text_bytes(column, limit):
    """Bound transport and bypass sqlite3's eager UTF-8 decoder for legacy TEXT.

    Preserve SQL NULL separately from oversized, binary or otherwise unsupported
    values. An empty string cannot pass any historical text or state validator.
    """
    raw = cast(column, LargeBinary)
    return case(
        (column.is_(None), None),
        (and_(func.typeof(column) == "text", func.length(raw) <= limit), raw),
        else_=b"",
    )


_CREATED_AT = _text_bytes(AuditLog.created_at, 64)
_INSTANT = func.heatshield_audit_timestamp(_CREATED_AT)
_SUMMARY = (
    AuditLog.id,
    _text_bytes(AuditLog.action, 64).label("action"),
    _text_bytes(AuditLog.entity_type, 64).label("entity_type"),
    case((func.typeof(AuditLog.entity_id) == "integer", AuditLog.entity_id)).label(
        "entity_id"
    ),
    _text_bytes(AuditLog.staff_user_id, 19).label("staff_user_id"),
    _CREATED_AT.label("created_at"),
)


def _decoded(row):
    result = dict(row)
    for field, value in row.items():
        if isinstance(value, bytes):
            try:
                result[field] = value.decode("utf-8")
            except UnicodeDecodeError:
                result[field] = ""  # Malformed text is withheld, including JSON.
    return result


def _conditions(query):
    conditions = []
    for field, compare, value in audit_filter_terms(query):
        column = _INSTANT if field == "created_at" else AuditLog.__table__.c[field]
        conditions.append(compare(column, value))
    # Searches on action or entity must also exclude mismatched historical pairs.
    if "action" in query:
        conditions.append(AuditLog.entity_type == AUDIT_ACTIONS[query["action"]][0])
    if "entity_type" in query:
        entity = query["entity_type"]
        actions = [
            action for action, (kind, _) in AUDIT_ACTIONS.items() if kind == entity
        ]
        conditions.append(AuditLog.action.in_(actions))
    return conditions


def list_events(query: dict) -> dict:
    conditions = _conditions(query)
    page, size = query["page"], query["page_size"]
    offset = (page - 1) * size
    session = get_session()
    with transaction(session, write=False):
        total = session.scalar(
            select(func.count()).select_from(AuditLog).where(*conditions)
        )
        events = []
        if offset < total:
            statement = (
                select(*_SUMMARY)
                .where(*conditions)
                .order_by(_INSTANT.desc(), AuditLog.id.desc())
                .limit(size)
                .offset(offset)
            )
            events = [
                audit_summary(_decoded(row))
                for row in session.execute(statement).mappings()
            ]
    return {
        "events": events,
        "pagination": {"page": page, "page_size": size, "total": total},
    }


def get_event(event_id: int) -> dict | None:
    statement = select(
        *_SUMMARY,
        _text_bytes(AuditLog.before_json, MAX_STATE_LENGTH).label("before_json"),
        _text_bytes(AuditLog.after_json, MAX_STATE_LENGTH).label("after_json"),
    ).where(AuditLog.id == event_id)
    session = get_session()
    with transaction(session, write=False):
        row = session.execute(statement).mappings().one_or_none()
        return audit_detail(_decoded(row)) if row is not None else None
