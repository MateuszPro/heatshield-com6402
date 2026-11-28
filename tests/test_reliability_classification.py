"""Narrow SQLite classification and private error-contract boundaries.

Extended-code objects below model real DBAPI exception types; the original
Contention tests independently exercise real SQLite BEGIN and COMMIT contention.
No test determines retryability by searching an exception message.
"""

import sqlite3
from types import SimpleNamespace

import pytest
from sqlalchemy.exc import IntegrityError, OperationalError, ProgrammingError

from backend.heatshield_api.failure_handling import is_sqlite_busy, safe_failure_details
from backend.heatshield_api.services.request_service import RequestService
from test_security_request_limits_streams import persisted_state
# Explicit re-export keeps the shared fixture visible to pytest discovery.
from test_security_request_limits_streams import protected_history as protected_history


def sqlite_exception(code, kind=sqlite3.OperationalError):
    error = kind('fictional private error text, deliberately unrelated to locking')
    error.sqlite_errorcode = code
    # Diagnostic names and messages must not be copied into logging metadata.
    error.sqlite_errorname = 'fictional-private-result-name'
    return error


def wrapped_busy(code):
    return OperationalError('fictional private SQL', {'private': 'fictional value'},
                            sqlite_exception(code))


@pytest.mark.parametrize('code', [5, 261, 517, 773],
                         ids=['busy', 'busy-recovery', 'busy-snapshot', 'busy-timeout'])
def test_busy_primary_and_extended_codes_use_the_numeric_dbapi_result(code):
    error = wrapped_busy(code)
    assert is_sqlite_busy(error)
    assert safe_failure_details(error) == {
        'failure_category': 'sqlite_busy', 'sqlite_errorcode': code,
    }


@pytest.mark.parametrize('code', [
    None, '5', True, -251, 5.0, 2 ** 63 + 5,
    sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_READONLY, sqlite3.SQLITE_ERROR,
    sqlite3.SQLITE_CONSTRAINT,
], ids=['missing', 'string', 'boolean', 'negative', 'float', 'oversized',
        'locked', 'read-only', 'sql-error', 'constraint'])
def test_unrelated_or_invalid_codes_are_not_temporary_contention(code):
    original = sqlite_exception(code)
    original.args = ('database is locked',)
    error = OperationalError(None, None, original)
    assert not is_sqlite_busy(error)
    details = safe_failure_details(error)
    assert details['failure_category'] == 'database_operational'
    if type(code) is int and 0 < code <= 0x7fffffff:
        assert details['sqlite_errorcode'] == code
    else:
        assert 'sqlite_errorcode' not in details


@pytest.mark.parametrize('kind', [
    'raw-sqlite', 'unrelated-original', 'integrity-wrapper',
    'programming-wrapper', 'wrong-sqlite-original', 'unrelated-python',
])
def test_busy_codes_on_unrelated_exception_types_do_not_become_503(kind):
    original = sqlite_exception(sqlite3.SQLITE_BUSY)
    if kind == 'raw-sqlite':
        error = original
    elif kind == 'unrelated-original':
        error = OperationalError(None, None, SimpleNamespace(sqlite_errorcode=sqlite3.SQLITE_BUSY))
    elif kind == 'integrity-wrapper':
        error = IntegrityError(None, None, sqlite_exception(sqlite3.SQLITE_BUSY, sqlite3.IntegrityError))
    elif kind == 'programming-wrapper':
        error = ProgrammingError(None, None, sqlite_exception(sqlite3.SQLITE_BUSY, sqlite3.ProgrammingError))
    elif kind == 'wrong-sqlite-original':
        error = OperationalError(None, None, sqlite_exception(sqlite3.SQLITE_BUSY, sqlite3.IntegrityError))
    else:
        error = RuntimeError('database is locked')
        error.sqlite_errorcode = sqlite3.SQLITE_BUSY
    assert not is_sqlite_busy(error)
    assert safe_failure_details(error)['failure_category'] != 'sqlite_busy'


@pytest.mark.parametrize('error, expected', [
    (IntegrityError('private SQL', ('private parameter',),
                    sqlite_exception(sqlite3.SQLITE_CONSTRAINT, sqlite3.IntegrityError)),
     {'failure_category': 'database_integrity', 'sqlite_errorcode': sqlite3.SQLITE_CONSTRAINT}),
    (OperationalError('private SQL', ('private parameter',), sqlite_exception(sqlite3.SQLITE_LOCKED)),
     {'failure_category': 'database_operational', 'sqlite_errorcode': sqlite3.SQLITE_LOCKED}),
    (ProgrammingError('private SQL', ('private parameter',), sqlite3.ProgrammingError('private message')),
     {'failure_category': 'programming'}),
    (RuntimeError('private runtime message'), {'failure_category': 'programming'}),
    (Exception('private unexpected message'), {'failure_category': 'internal_error'}),
], ids=['integrity', 'locked', 'db-programming', 'python-programming', 'unexpected'])
def test_failure_metadata_contains_only_fixed_categories_and_numeric_codes(error, expected):
    assert safe_failure_details(error) == expected


@pytest.mark.parametrize('code', [261, 517, 773],
                         ids=['busy-recovery', 'busy-snapshot', 'busy-timeout'])
def test_extended_busy_results_use_the_private_503_contract(
    app, authorised_client, protected_history, db_path, monkeypatch, code,
):
    app.config.update(TESTING=False, DEBUG=False, PROPAGATE_EXCEPTIONS=False)
    error = wrapped_busy(code)

    def unavailable(_self, _parameters):
        raise error

    monkeypatch.setattr(RequestService, 'list_requests', unavailable)
    before = persisted_state(db_path)
    response = authorised_client.get('/api/requests')
    assert response.status_code == 503
    assert response.get_json() == {'error': {
        'code': 'database_unavailable',
        'message': 'Database temporarily unavailable. Please try again.',
    }}
    assert persisted_state(db_path) == before


@pytest.mark.parametrize('propagate', [None, True], ids=['testing-default', 'explicit'])
def test_busy_exceptions_still_propagate_when_testing_requires_it(
    app, authorised_client, protected_history, db_path, monkeypatch, propagate,
):
    app.config.update(TESTING=True, DEBUG=False, PROPAGATE_EXCEPTIONS=propagate)
    error = wrapped_busy(sqlite3.SQLITE_BUSY)

    def unavailable(_self, _parameters):
        raise error

    monkeypatch.setattr(RequestService, 'list_requests', unavailable)
    before = persisted_state(db_path)
    with pytest.raises(OperationalError) as raised:
        authorised_client.get('/api/requests')
    assert raised.value is error
    assert persisted_state(db_path) == before
