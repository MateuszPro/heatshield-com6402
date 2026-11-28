"""Contracts for private request diagnostics and correlation.

Real routes and isolated fictional databases exercise success and failure.
Sanitised diagnostics must exclude SQLAlchemy parameter values and captured
private markers while preserving correlation and useful failure metadata.
"""

import logging
import math
from uuid import UUID

import pytest

from auth_helpers import staff_headers
from db_helpers import database_state, get_db
from test_ai_suggestion_review import StaticAdapter, VALID_OUTPUT, saved_suggestions
from test_reliability_database import independent_lock
# Explicit re-export keeps the shared fixture visible to pytest discovery.
from test_reliability_database import bounded_contention as bounded_contention


PRIVATE_PAYLOAD = {
    'resident_name': 'Fictional Observability Resident',
    'phone_number': '07700 900456',
    'town_city': 'Bolton',
    'area': 'Fictional Diagnostic Area',
    'category': 'cooling_space',
    'description': 'Fictional private description for diagnostic privacy testing.',
}
PRIVATE_AI_OUTPUT = {
    **VALID_OUTPUT,
    'summary': 'Fictional confidential generated summary.',
    'reason': 'Fictional confidential generated explanation.',
    'support_option': 'Fictional confidential staff option from the test fixture.',
    'missing_information': ['Fictional confidential missing-information item'],
}


def persisted_state(db_path):
    """Include all six entities when checking failure-side effects."""
    return {**database_state(db_path), 'ai_suggestions': saved_suggestions(db_path)}


def correlation_id(response):
    value = response.headers.get('X-Request-ID')
    assert value, 'Responses need a server-generated correlation identifier'
    parsed = UUID(value)
    assert parsed.version == 4
    assert str(parsed) == value
    return value


def completed_events(caplog):
    """Assert structured fields independently of logger name or text formatter."""
    return [record for record in caplog.records
            if getattr(record, 'event', None) == 'request.completed']


def assert_completion(record, response, method, route):
    assert record.request_id == correlation_id(response)
    assert record.method == method
    assert record.route == route  # Registered template, not a raw path/query string.
    assert record.status_code == response.status_code
    duration = record.duration_ms
    assert type(duration) in (int, float) and math.isfinite(duration) and duration >= 0
    assert record.levelno == (logging.ERROR if response.status_code >= 500 else logging.INFO)


def assert_private_values_absent(records, values):
    """Inspect formatted tracebacks and structured extras, not only log messages."""
    formatter = logging.Formatter('%(message)s')
    rendered = '\n'.join(formatter.format(record) + repr(vars(record)) for record in records)
    assert not any(value and value in rendered for value in values), (
        'Application diagnostic output disclosed a fictional private value'
    )


def fail_insert(app, table):
    assert table in {'support_requests', 'ai_suggestions'}
    with app.app_context():
        db = get_db()
        db.execute(f"""
            CREATE TRIGGER reject_observability_insert BEFORE INSERT ON {table}
            BEGIN SELECT RAISE(ABORT, 'fictional diagnostic failure'); END
        """)
        db.commit()


@pytest.fixture(autouse=True)
def production_error_responses(app):
    app.config.update(TESTING=False, DEBUG=False, PROPAGATE_EXCEPTIONS=False)


def test_success_diagnostic_matches_response_without_private_input(
    app, authorised_client, auth_headers, caplog, db_path,
):
    before = persisted_state(db_path)
    with caplog.at_level(logging.INFO):
        response = authorised_client.post('/api/requests', json=PRIVATE_PAYLOAD)
    assert response.status_code == 201
    after = persisted_state(db_path)
    assert len(after['support_requests']) == len(before['support_requests']) + 1
    assert after['audit_logs'] == before['audit_logs']  # Diagnostics are not business audits.
    events = completed_events(caplog)
    assert len(events) == 1, 'Successful requests need one structured completion diagnostic'
    assert_completion(events[0], response, 'POST', '/api/requests')
    assert_private_values_absent(events, [
        PRIVATE_PAYLOAD['resident_name'], PRIVATE_PAYLOAD['phone_number'],
        PRIVATE_PAYLOAD['description'], app.config['API_JWT_SECRET'],
        auth_headers['Authorization'], auth_headers['Authorization'].split()[1],
    ])


@pytest.mark.parametrize('incoming', [
    'fictional-untrusted-value', 'x' * 512, '\r\nInjected: fictional', 'value\x00tail',
], ids=['non-identifier', 'too-long', 'line-injection', 'nul'])
def test_malformed_incoming_correlation_ids_are_replaced(
    authorised_client, incoming, caplog,
):
    with caplog.at_level(logging.INFO):
        response = authorised_client.get('/api/requests',
                                         environ_overrides={'HTTP_X_REQUEST_ID': incoming})
    assert response.status_code == 200
    generated = correlation_id(response)
    assert generated != incoming
    events = completed_events(caplog)
    assert len(events) == 1
    assert_completion(events[0], response, 'GET', '/api/requests')
    assert_private_values_absent(events, [incoming])


def test_server_ids_are_distinct_across_success_and_authentication_failure(
    app, authorised_client, caplog,
):
    incoming = '97360cd9-768e-4ae6-b6f6-926fd2e7be86'
    with caplog.at_level(logging.INFO):
        successful = authorised_client.get('/api/requests', headers={'X-Request-ID': incoming})
        refused = app.test_client().get('/api/requests', headers={'X-Request-ID': incoming})
        next_success = authorised_client.get('/api/requests', headers={'X-Request-ID': incoming})
    assert [successful.status_code, refused.status_code, next_success.status_code] == [200, 401, 200]
    identifiers = [correlation_id(response) for response in (successful, refused, next_success)]
    assert len(set(identifiers)) == 3
    assert incoming not in identifiers  # This proposal never trusts caller-provided identifiers.
    events = completed_events(caplog)
    assert len(events) == 3
    assert [record.request_id for record in events] == identifiers


@pytest.mark.parametrize('outcome,status', [
    ('validation', 400), ('unauthenticated', 401), ('forbidden', 403), ('size', 413),
])
def test_rejected_operations_have_correlated_diagnostics_without_writes(
    app, caplog, db_path, outcome, status,
):
    headers = staff_headers(app, 'fictional-observability-staff', ['requests:write'])
    payload = PRIVATE_PAYLOAD
    if outcome == 'validation':
        payload = {}
    elif outcome == 'unauthenticated':
        headers = {}
    elif outcome == 'forbidden':
        headers = staff_headers(app, 'fictional-read-only-staff', ['requests:read'])
    before = persisted_state(db_path)
    with caplog.at_level(logging.INFO):
        if outcome == 'size':
            response = app.test_client().post('/api/requests', headers=headers,
                                              data=b' ' * 32769, content_type='application/json')
        else:
            response = app.test_client().post('/api/requests', headers=headers, json=payload)
    assert response.status_code == status
    assert persisted_state(db_path) == before
    events = completed_events(caplog)
    assert len(events) == 1, 'Rejected requests need one structured completion diagnostic'
    assert_completion(events[0], response, 'POST', '/api/requests')


def test_failed_write_has_one_correlated_error_diagnostic_and_recovers(
    app, authorised_client, caplog, db_path,
):
    fail_insert(app, 'support_requests')
    before = persisted_state(db_path)
    with caplog.at_level(logging.INFO):
        response = authorised_client.post('/api/requests', json=PRIVATE_PAYLOAD)
    assert response.status_code == 500
    assert persisted_state(db_path) == before
    # Verify request recovery independently of the diagnostic assertions.
    with app.app_context():
        db = get_db()
        db.execute('DROP TRIGGER reject_observability_insert')
        db.commit()
    recovered = authorised_client.post('/api/requests', json=PRIVATE_PAYLOAD)
    assert recovered.status_code == 201
    events = [record for record in completed_events(caplog)
              if getattr(record, 'status_code', None) == 500]
    assert len(events) == 1, 'Unexpected failures need one structured completion diagnostic'
    assert_completion(events[0], response, 'POST', '/api/requests')


def test_real_sqlite_contention_has_private_correlated_failure_diagnostics(
    app, authorised_client, bounded_contention, caplog, db_path,
):
    """The database tests own exact 503 mapping; this checks bounded contention diagnostics."""
    before = persisted_state(db_path)
    with caplog.at_level(logging.INFO):
        with independent_lock(db_path, 'begin'):
            response = authorised_client.post('/api/requests', json=PRIVATE_PAYLOAD)
    assert 500 <= response.status_code < 600
    assert persisted_state(db_path) == before
    assert authorised_client.get('/api/requests').status_code == 200
    events = [record for record in completed_events(caplog)
              if getattr(record, 'status_code', None) == response.status_code]
    assert len(events) == 1, 'Database contention needs one structured failure diagnostic'
    record = events[0]
    assert record.request_id == correlation_id(response)
    assert record.method == 'POST'
    assert record.route == '/api/requests'
    assert record.status_code == response.status_code
    assert record.levelno >= logging.WARNING
    assert type(record.duration_ms) in (int, float)
    assert math.isfinite(record.duration_ms) and record.duration_ms >= 0
    assert_private_values_absent(events, [
        PRIVATE_PAYLOAD['resident_name'], PRIVATE_PAYLOAD['phone_number'],
        PRIVATE_PAYLOAD['description'], app.config['API_JWT_SECRET'], str(db_path),
    ])


@pytest.mark.parametrize('operation', ['request', 'ai'])
def test_failed_insert_logs_do_not_render_private_sql_parameters(
    app, authorised_client, auth_headers, caplog, db_path, operation,
):
    """Reproduce the real Flask/SQLAlchemy traceback leak separately from missing IDs."""
    if operation == 'request':
        path, payload, table = '/api/requests', PRIVATE_PAYLOAD, 'support_requests'
    else:
        created = authorised_client.post('/api/requests', json=PRIVATE_PAYLOAD)
        assert created.status_code == 201
        app.config['AI_ADAPTER'] = StaticAdapter(PRIVATE_AI_OUTPUT)
        path, payload, table = '/api/ai/suggestions', {'request_id': created.get_json()['id']}, 'ai_suggestions'
    fail_insert(app, table)
    before = persisted_state(db_path)
    caplog.clear()
    with caplog.at_level(logging.INFO):
        response = authorised_client.post(path, json=payload)
    assert response.status_code == 500
    assert persisted_state(db_path) == before
    # Include Flask's app-owned logger as well as any future structured event logger.
    records = [record for record in caplog.records
               if record.name == app.logger.name or getattr(record, 'event', None) == 'request.completed']
    assert records, 'Failure diagnostics must exist rather than be silently suppressed'
    assert_private_values_absent(records, [
        PRIVATE_PAYLOAD['resident_name'], PRIVATE_PAYLOAD['phone_number'],
        PRIVATE_PAYLOAD['description'], PRIVATE_AI_OUTPUT['summary'],
        PRIVATE_AI_OUTPUT['reason'], PRIVATE_AI_OUTPUT['support_option'],
        PRIVATE_AI_OUTPUT['missing_information'][0], app.config['API_JWT_SECRET'],
        auth_headers['Authorization'], auth_headers['Authorization'].split()[1],
    ])
