"""Real, bounded SQLite contention and transaction recovery.

Only isolated fictional databases are used. Tests shorten the DBAPI busy timeout
on their own engine connections; no production timeout or transaction is mocked.
The 503 response must preserve rollback, recovery and the timeout contract.
"""

import sqlite3
from contextlib import closing, contextmanager

import pytest
from flask import g
from sqlalchemy import event
from sqlalchemy.exc import OperationalError

from backend.heatshield_api.db import get_session
from backend.heatshield_api.seed import seed_cooling_centres
from backend.heatshield_api.services.request_service import RequestService
from db_helpers import database_state
from test_ai_suggestion_review import DESCRIPTION, StaticAdapter, VALID_OUTPUT, saved_suggestions


def complete_state(db_path):
    """Independently inspect every business entity, including private AI fields."""
    return {**database_state(db_path), 'ai_suggestions': saved_suggestions(db_path)}


@pytest.fixture
def populated_history(app, authorised_client, valid_payload):
    with app.app_context():
        seed_cooling_centres(get_session())

    def create(**changes):
        response = authorised_client.post('/api/requests', json={**valid_payload, **changes})
        assert response.status_code == 201
        return response.get_json()

    mutable = create(resident_name='Fictional Mutable Resident')
    booked = create(resident_name='Fictional Booked Resident')
    target = create(resident_name='Fictional Booking Target')
    pair = [create(resident_name='Fictional Duplicate Resident') for _ in range(3)]
    ai_request = create(resident_name='Fictional AI Resident', description=DESCRIPTION,
                        category='welfare_visit', priority='low')
    booking = authorised_client.post('/api/bookings', json={
        'request_id': booked['id'], 'centre_id': 1,
    })
    assert booking.status_code == 201

    def review_payload(candidate):
        return {
            'candidate_request_id': candidate['id'], 'decision': 'rejected',
            'expected_request_updated_at': pair[0]['updated_at'],
            'expected_candidate_updated_at': candidate['updated_at'],
        }

    review_path = f"/api/requests/{pair[0]['id']}/duplicate-reviews"
    review = authorised_client.post(review_path, json=review_payload(pair[1]))
    assert review.status_code == 201
    app.config['AI_ADAPTER'] = StaticAdapter(VALID_OUTPUT)
    suggestion = authorised_client.post('/api/ai/suggestions', json={'request_id': ai_request['id']})
    assert suggestion.status_code == 201
    return {
        'mutable': mutable,
        'operations': {
            'request-update': ('PATCH', f"/api/requests/{mutable['id']}",
                               {'status': 'in_progress', 'priority': 'urgent'}, 200),
            'booking-create': ('POST', '/api/bookings',
                               {'request_id': target['id'], 'centre_id': 2}, 201),
            'centre-close': ('POST', '/api/centres/1/close', {}, 200),
            'duplicate-review': ('POST', review_path, review_payload(pair[2]), 201),
            'ai-approval': ('POST', f"/api/ai/suggestions/{suggestion.get_json()['id']}/approve",
                            {'expected_edited_at': None}, 200),
        },
    }


@pytest.fixture
def bounded_contention(app):
    """Use SQLite's immediate busy result instead of sleeps or timing assertions."""
    engine = app.extensions['heatshield_engine']

    def no_wait(connection, _record):
        connection.execute('PRAGMA busy_timeout = 0')

    event.listen(engine, 'connect', no_wait)
    try:
        yield engine
    finally:
        event.remove(engine, 'connect', no_wait)


@contextmanager
def independent_lock(db_path, stage):
    """A writer blocks BEGIN IMMEDIATE; a reader blocks a later rollback-mode commit."""
    with closing(sqlite3.connect(db_path, timeout=0, isolation_level=None)) as blocker:
        assert blocker.execute('PRAGMA journal_mode').fetchone()[0] == 'delete'
        try:
            if stage == 'begin':
                blocker.execute('BEGIN IMMEDIATE')
            else:
                blocker.execute('BEGIN')
                blocker.execute('SELECT id FROM support_requests').fetchall()
            assert blocker.in_transaction
            yield blocker
        finally:
            blocker.rollback()


@pytest.mark.parametrize('stage', ['begin', 'commit'], ids=['writer-at-begin', 'reader-at-commit'])
@pytest.mark.parametrize('operation', [
    'request-update', 'booking-create', 'centre-close', 'duplicate-review', 'ai-approval',
])
def test_temporary_sqlite_contention_returns_503_after_complete_rollback_and_recovers(
    app, authorised_client, populated_history, bounded_contention, db_path, stage, operation,
):
    """Check real database preservation, recovery and the contention response."""
    engine = bounded_contention
    errors, writes = [], []

    def observe_error(context):
        error = context.original_exception
        errors.append((getattr(error, 'sqlite_errorcode', None), context.statement))

    def observe_write(connection, cursor, statement, parameters, context, many):
        command = statement.lstrip().split(None, 1)[0].upper()
        if command in {'INSERT', 'UPDATE', 'DELETE'}:
            writes.append(command)

    event.listen(engine, 'handle_error', observe_error)
    event.listen(engine, 'after_cursor_execute', observe_write)
    app.config.update(DEBUG=False, PROPAGATE_EXCEPTIONS=False)
    before = complete_state(db_path)
    assert all(before.values()), 'Every business entity must have existing records'
    available_before = authorised_client.get('/api/centres').get_json()
    method, path, payload, success_status = populated_history['operations'][operation]
    try:
        with independent_lock(db_path, stage):
            rejected = authorised_client.open(path, method=method, json=payload)
        assert len(errors) == 1
        assert errors[0][0] & 0xff == sqlite3.SQLITE_BUSY
        if stage == 'begin':
            assert errors[0][1] == 'BEGIN IMMEDIATE'
            assert writes == []
        else:
            assert errors[0][1] is None, 'The failure must occur in the real DBAPI commit'
            assert writes, 'Late failure must follow successful uncommitted business writes'
    finally:
        event.remove(engine, 'handle_error', observe_error)
        event.remove(engine, 'after_cursor_execute', observe_write)

    assert complete_state(db_path) == before
    assert authorised_client.get('/api/centres').get_json() == available_before
    recovered = authorised_client.open(path, method=method, json=payload)
    assert recovered.status_code == success_status
    after = complete_state(db_path)
    assert after != before
    assert after['audit_logs'][:len(before['audit_logs'])] == before['audit_logs']
    assert len(after['audit_logs']) > len(before['audit_logs'])
    # Failed attempts cannot create a success response or a successful audit event.
    assert rejected.status_code == 503
    assert rejected.get_json() == {'error': {
        'code': 'database_unavailable',
        'message': 'Database temporarily unavailable. Please try again.',
    }}


@pytest.mark.parametrize('stage', ['begin', 'commit'])
def test_same_session_recovers_after_real_sqlite_contention(
    app, populated_history, bounded_contention, db_path, stage,
):
    """Rollback leaves the original session usable, not merely the next request."""
    before = complete_state(db_path)
    request_id = populated_history['mutable']['id']
    with app.test_request_context():
        g.staff_user_id = 'fictional-recovery-staff'
        session = get_session()
        service = RequestService()
        with independent_lock(db_path, stage):
            with pytest.raises(OperationalError) as raised:
                service.update_request(request_id, {'priority': 'urgent'})
        assert raised.value.orig.sqlite_errorcode & 0xff == sqlite3.SQLITE_BUSY
        assert session.is_active
        assert not session.in_transaction()
        assert get_session() is session
        assert complete_state(db_path) == before
        restored = service.get_request(request_id)
        assert restored == populated_history['mutable']
        recovered = service.update_request(request_id, {'priority': 'urgent'})
        assert recovered['priority'] == 'urgent'
        assert not session.in_transaction()
    assert complete_state(db_path)['support_requests'] != before['support_requests']


def test_application_connections_have_five_second_busy_timeout(app):
    """Characterise the existing DBAPI timeout without waiting for it in tests."""
    engine = app.extensions['heatshield_engine']
    with engine.connect() as connection:
        assert connection.exec_driver_sql('PRAGMA busy_timeout').scalar_one() == 5000
        assert connection.exec_driver_sql('PRAGMA foreign_keys').scalar_one() == 1
        assert connection.exec_driver_sql('PRAGMA recursive_triggers').scalar_one() == 1
