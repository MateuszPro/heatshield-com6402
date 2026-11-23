"""Exercise ORM relationships, validation, constraints and session ownership."""

import pytest
from sqlalchemy import event, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.heatshield_api.db import get_engine, get_session, transaction
from backend.heatshield_api.models import AuditLog, Booking, CoolingCentre, DuplicateReview, SupportRequest


def request_model(**changes):
    return SupportRequest(
        resident_name='Fictional Resident', phone_number='07700 900123',
        town_city='Bolton', area='Centre', category='cooling_space',
        created_at='2026-11-23T12:00:00.000Z', updated_at='2026-11-23T12:00:00.000Z',
        **changes,
    )


def test_relationships_round_trip_through_independent_sessions(app):
    with app.app_context():
        session = get_session()
        assert isinstance(session, Session)
        with transaction(session):
            first, second = request_model(), request_model()
            centre = CoolingCentre(name='Fictional Hall', capacity=2, area=' Bolton ',
                                   opening_hours='09:00-18:00')
            booking = Booking(request=first, centre=centre, created_at=first.created_at,
                              updated_at=first.updated_at)
            review = DuplicateReview(request_low=first, request_high=second,
                                     version_low=first.updated_at, version_high=second.updated_at,
                                     decision='accepted', staff_user_id='fictional-staff',
                                     created_at=first.created_at)
            session.add_all([first, second, centre, booking, review])
            session.flush()
            booking_id, review_id = booking.id, review.id
        with Session(get_engine()) as independent:
            saved = independent.get(Booking, booking_id)
            assert saved.request.resident_name == 'Fictional Resident'
            assert saved in saved.request.bookings
            assert saved in saved.centre.bookings
            assert saved.centre.area == 'Bolton'
            assert saved.centre.opening_hours == '09:00-18:00'
            history = independent.get(DuplicateReview, review_id)
            assert history.request_low.id < history.request_high.id
            assert history in history.request_low.reviews_as_low
            assert history in history.request_high.reviews_as_high


@pytest.mark.parametrize('field,value', [
    ('area', 3), ('area', 'x'*101), ('area', 'x\x00y'), ('area', '\ud800'),
    ('opening_hours', 12), ('opening_hours', '24:00-18:00'),
    ('opening_hours', '09:60-18:00'), ('opening_hours', '9:00-18:00'),
    ('opening_hours', '09:00-25:00'), ('opening_hours', '09:00-18:60'),
])
def test_invalid_centre_metadata_rejected(field, value):
    with pytest.raises(ValueError):
        CoolingCentre(name='Fictional Hall', capacity=1, **{field: value})


@pytest.mark.parametrize('field', ['area', 'opening_hours'])
@pytest.mark.parametrize('value', [None, '', '   '])
def test_optional_centre_metadata_normalises_blank_to_null(field, value):
    centre = CoolingCentre(name='Fictional Hall', capacity=1, **{field: value})
    assert getattr(centre, field) is None


def test_overnight_hours_remain_informational():
    centre = CoolingCentre(name='Fictional Hall', capacity=1, opening_hours='22:00-06:00')
    assert centre.opening_hours == '22:00-06:00'


def test_database_rejects_invalid_foreign_key_and_session_can_recover(app):
    with app.app_context():
        session = get_session()
        with pytest.raises(IntegrityError):
            with transaction(session):
                session.add(Booking(request_id=123, centre_id=456, created_at='x', updated_at='x'))
                session.flush()
        assert not session.in_transaction()
        with transaction(session):
            session.add(CoolingCentre(name='Fictional Valid Hall', capacity=1))
        assert session.scalar(select(CoolingCentre.name)) == 'Fictional Valid Hall'


def test_transaction_takes_write_lock_before_first_business_query(app):
    with app.app_context():
        statements = []
        engine = get_engine()
        def record(_conn, _cursor, statement, _params, _context, _many):
            statements.append(statement)
        event.listen(engine, 'before_cursor_execute', record)
        try:
            session = get_session()
            with transaction(session):
                session.scalars(select(CoolingCentre)).all()
            write_statements = statements.copy()
            statements.clear()
            with transaction(session, write=False):
                session.scalars(select(CoolingCentre)).all()
        finally:
            event.remove(engine, 'before_cursor_execute', record)
        assert write_statements[0] == 'BEGIN IMMEDIATE'
        assert statements[0] == 'BEGIN'


def test_nested_transaction_rejected_without_losing_caller_changes(app):
    with app.app_context():
        session = get_session()
        with transaction(session):
            session.add(CoolingCentre(name='Fictional Hall', capacity=1))
            with pytest.raises(RuntimeError):
                with transaction(session):
                    pass
        assert session.scalar(select(CoolingCentre.name)) == 'Fictional Hall'


def test_flask_teardown_rolls_back_uncommitted_changes(app):
    with app.app_context():
        session = get_session()
        session.add(CoolingCentre(name='Fictional Unsaved Hall', capacity=1))
        session.flush()
    with app.app_context():
        assert get_session() is not session
        assert get_session().scalars(select(CoolingCentre)).all() == []


@pytest.mark.parametrize('model', [AuditLog, DuplicateReview])
@pytest.mark.parametrize('operation', ['update', 'delete'])
def test_immutable_history_cannot_be_changed_through_orm(app, model, operation):
    with app.app_context():
        session = get_session()
        with transaction(session):
            if model is AuditLog:
                record = AuditLog(action='request.updated', entity_type='support_request',
                                  entity_id=1, staff_user_id='fictional-staff', created_at='x')
            else:
                first, second = request_model(), request_model()
                session.add_all([first, second])
                session.flush()
                record = DuplicateReview(request_low=first, request_high=second,
                                         version_low='v1', version_high='v1', decision='accepted',
                                         staff_user_id='fictional-staff', created_at='x')
            session.add(record)
            session.flush()
            record_id = record.id
        with pytest.raises(IntegrityError, match='cannot be'):
            with transaction(session):
                saved = session.get(model, record_id)
                if operation == 'update':
                    saved.staff_user_id = 'changed-staff'
                else:
                    session.delete(saved)
                session.flush()
        with transaction(session, write=False):
            assert session.get(model, record_id).staff_user_id == 'fictional-staff'
