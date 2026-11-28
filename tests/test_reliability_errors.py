"""Private internal errors remain distinct from temporary contention.

Real SQLite failures and one injected programming error exercise existing API
transactions. All records, error markers and database paths are fictional.
"""

from contextlib import closing, contextmanager
import sqlite3

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import IntegrityError, OperationalError

from backend.heatshield_api.services import request_service
from test_security_request_limits_streams import persisted_state
# Explicit re-export keeps the shared fixture visible to pytest discovery.
from test_security_request_limits_streams import protected_history as protected_history


FAILURES = [
    pytest.param('constraint', IntegrityError, sqlite3.SQLITE_CONSTRAINT, id='constraint'),
    pytest.param('invalid-sql', OperationalError, sqlite3.SQLITE_ERROR, id='invalid-sql'),
    pytest.param('read-only', OperationalError, sqlite3.SQLITE_READONLY, id='read-only'),
    pytest.param('programming', RuntimeError, None, id='programming'),
]
CHANGES = {'status': 'in_progress', 'priority': 'urgent',
           'resident_name': 'Fictional Reliability Resident'}


@contextmanager
def database_failure(app, db_path, monkeypatch, failure):
    """Observe actual SQLite result codes; never classify by exception text."""
    engine = app.extensions['heatshield_engine']
    codes = []

    def observe_error(context):
        code = getattr(context.original_exception, 'sqlite_errorcode', None)
        codes.append(None if code is None else code & 0xff)

    def read_only(connection, _record):
        connection.execute('PRAGMA query_only = ON')

    def fail_after_request_flush(session, *_args, **_kwargs):
        if failure == 'invalid-sql':
            session.execute(text('SELECT no_such_reliability_column FROM support_requests'))
        else:
            raise RuntimeError('fictional-internal-programming-marker')

    event.listen(engine, 'handle_error', observe_error)
    try:
        with monkeypatch.context() as patch:
            if failure == 'constraint':
                with closing(sqlite3.connect(db_path)) as connection:
                    connection.execute("""
                        CREATE TRIGGER reliability_reject_audit BEFORE INSERT ON audit_logs
                        WHEN NEW.action = 'request.updated'
                        BEGIN SELECT RAISE(ABORT, 'fictional-internal-constraint-marker'); END
                    """)
                    connection.commit()
            elif failure == 'read-only':
                event.listen(engine, 'connect', read_only)
            else:
                patch.setattr(request_service, 'record_request_changes', fail_after_request_flush)
            yield codes
    finally:
        event.remove(engine, 'handle_error', observe_error)
        if failure == 'read-only':
            event.remove(engine, 'connect', read_only)
        elif failure == 'constraint':
            with closing(sqlite3.connect(db_path)) as connection:
                connection.execute('DROP TRIGGER IF EXISTS reliability_reject_audit')
                connection.commit()


@pytest.mark.parametrize('failure, exception_type, sqlite_code', FAILURES)
def test_non_transient_internal_errors_return_private_json_and_preserve_recovery(
    app, authorised_client, protected_history, db_path, monkeypatch,
    failure, exception_type, sqlite_code,
):
    """Internal errors must preserve JSON privacy, rollback and request recovery."""
    app.config.update(TESTING=False, DEBUG=False, PROPAGATE_EXCEPTIONS=False)
    path = f"/api/requests/{protected_history['id']}"
    before = persisted_state(db_path)
    with database_failure(app, db_path, monkeypatch, failure) as codes:
        response = authorised_client.patch(path, json=CHANGES)
    assert codes == ([] if sqlite_code is None else [sqlite_code])
    assert response.status_code == 500  # None of these errors is temporary contention.
    assert persisted_state(db_path) == before
    body = response.get_data(as_text=True)
    sensitive = (
        'fictional-internal-', CHANGES['resident_name'], 'Traceback',
        'sqlalchemy', 'sqlite3', 'audit_logs', 'no_such_reliability_column',
        str(db_path), app.config['API_JWT_SECRET'],
    )
    assert not any(value in body for value in sensitive), 'Internal HTTP error disclosed private data'

    # Verify subsequent request recovery independently of the error envelope.
    detail = authorised_client.get(path)
    assert detail.status_code == 200
    assert detail.get_json()['status'] == 'open'
    retried = authorised_client.patch(path, json=CHANGES)
    assert retried.status_code == 200
    after = persisted_state(db_path)
    assert after['ai_suggestions'] == before['ai_suggestions']
    assert after['bookings'] == before['bookings']
    assert len(after['audit_logs']) == len(before['audit_logs']) + 2

    assert response.is_json, 'Internal API errors need a consistent private JSON envelope'
    assert response.get_json() == {'error': {
        'code': 'internal_error', 'message': 'An internal error occurred.',
    }}


@pytest.mark.parametrize('propagate', [None, True], ids=['testing-default', 'explicit'])
@pytest.mark.parametrize('failure, exception_type, sqlite_code', FAILURES)
def test_internal_failures_still_propagate_in_tests_and_roll_back(
    app, authorised_client, protected_history, db_path, monkeypatch,
    failure, exception_type, sqlite_code, propagate,
):
    """A production JSON handler must not hide failures from test callers."""
    app.config.update(TESTING=True, DEBUG=False, PROPAGATE_EXCEPTIONS=propagate)
    path = f"/api/requests/{protected_history['id']}"
    before = persisted_state(db_path)
    with database_failure(app, db_path, monkeypatch, failure) as codes:
        with pytest.raises(exception_type):
            authorised_client.patch(path, json=CHANGES)
    assert codes == ([] if sqlite_code is None else [sqlite_code])
    assert persisted_state(db_path) == before
    assert authorised_client.get(path).status_code == 200
    assert authorised_client.patch(path, json=CHANGES).status_code == 200
