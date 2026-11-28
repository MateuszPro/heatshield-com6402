"""Privacy, correlation and clock boundaries for application-owned diagnostics."""

from concurrent.futures import ThreadPoolExecutor
import logging
import math
import sqlite3
import threading
from uuid import UUID

import pytest
from flask import g
from sqlalchemy.exc import OperationalError
from werkzeug.routing import MapAdapter

from backend.heatshield_api import observability
from backend.heatshield_api.services import request_service
from test_reliability_observability import PRIVATE_PAYLOAD, assert_private_values_absent, persisted_state


class RecordingHandler(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []
        self.rendered = []
        self.setFormatter(logging.Formatter('%(message)s'))

    def emit(self, record):
        self.records.append(record)
        self.rendered.append(self.format(record))


@pytest.fixture
def diagnostics(app):
    """Capture ordinary application output without enabling INFO through pytest."""
    handler = RecordingHandler()
    app.logger.addHandler(handler)
    try:
        yield handler
    finally:
        app.logger.removeHandler(handler)
        handler.close()


def completions(diagnostics):
    return [record for record in diagnostics.records
            if getattr(record, 'event', None) == 'request.completed']


def test_normal_configuration_emits_information_and_renders_correlation(
    app, authorised_client, diagnostics,
):
    assert app.logger.isEnabledFor(logging.INFO)
    response = authorised_client.get('/api/requests')
    assert response.status_code == 200
    events = completions(diagnostics)
    assert len(events) == 1
    record = events[0]
    assert record.levelno == logging.INFO
    assert record.request_id == response.headers['X-Request-ID']
    assert UUID(record.request_id).version == 4
    assert record.request_id in diagnostics.rendered[0]
    assert 'status_code=200' in diagnostics.rendered[0]
    assert 'route=/api/requests' in diagnostics.rendered[0]
    assert record.exc_info is None and record.exc_text is None


def test_concurrent_requests_keep_identifiers_in_their_own_contexts(
    app, auth_headers, diagnostics, db_path,
):
    barrier = threading.Barrier(2)
    observed = []

    @app.before_request
    def rendezvous():
        before = g.request_id
        barrier.wait(timeout=5)
        observed.append((before, g.request_id))

    before = persisted_state(db_path)

    def send():
        with app.test_client() as client:
            response = client.get('/api/requests', headers={
                **auth_headers, 'X-Request-ID': 'f0f91a2f-bfa7-41d6-aa37-9fe9b4d88e36',
            })
            assert response.status_code == 200
            assert g.request_id == response.headers['X-Request-ID']
            return response.headers['X-Request-ID']

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = [future.result(timeout=10) for future in [workers.submit(send), workers.submit(send)]]
    assert len(set(results)) == 2
    assert all(UUID(identifier).version == 4 for identifier in results)
    assert all(first == second for first, second in observed)
    assert {first for first, _second in observed} == set(results)
    assert {record.request_id for record in completions(diagnostics)} == set(results)
    assert len(completions(diagnostics)) == 2
    assert persisted_state(db_path) == before
    with app.app_context():
        assert not hasattr(g, 'request_id')


@pytest.mark.parametrize('method', ['GET', 'FICTIONAL-PRIVATE-METHOD'])
def test_unmatched_routes_log_safe_metadata_without_raw_path_query_or_method(
    app, diagnostics, db_path, method,
):
    before = persisted_state(db_path)
    path_marker = 'fictional-private-path-marker'
    query_marker = 'fictional-private-query-marker'
    response = app.test_client().open(
        f'/api/{path_marker}?description={query_marker}',
        environ_overrides={'REQUEST_METHOD': method},
    )
    assert response.status_code == 404
    assert persisted_state(db_path) == before
    events = completions(diagnostics)
    assert len(events) == 1
    record = events[0]
    assert record.route == '<unmatched>'
    assert record.method == ('GET' if method == 'GET' else 'OTHER')
    assert record.request_id == response.headers['X-Request-ID']
    forbidden = [path_marker, query_marker]
    if method != 'GET':
        forbidden.append(method)
    assert_private_values_absent(diagnostics.records, forbidden)


def test_registered_route_template_excludes_identifier_and_query_text(
    authorised_client, diagnostics,
):
    created = authorised_client.post('/api/requests', json=PRIVATE_PAYLOAD)
    assert created.status_code == 201
    diagnostics.records.clear()
    diagnostics.rendered.clear()
    response = authorised_client.get(
        f"/api/requests/{created.get_json()['id']}",
        query_string={'private': PRIVATE_PAYLOAD['description']},
    )
    assert response.status_code == 200
    events = completions(diagnostics)
    assert len(events) == 1
    assert events[0].route == '/api/requests/<request_id>'
    assert_private_values_absent(diagnostics.records, [
        PRIVATE_PAYLOAD['resident_name'], PRIVATE_PAYLOAD['phone_number'],
        PRIVATE_PAYLOAD['town_city'], PRIVATE_PAYLOAD['area'], PRIVATE_PAYLOAD['description'],
    ])


@pytest.mark.parametrize('finish, expected', [
    (100.125, 125.0), (100.0, 0.0), (99.0, 0.0), (float('inf'), 0.0), (float('nan'), 0.0),
], ids=['elapsed', 'frozen', 'backwards', 'infinite', 'not-a-number'])
def test_request_durations_use_a_monotonic_clock_and_remain_finite(
    authorised_client, diagnostics, monkeypatch, finish, expected,
):
    ticks = iter([100.0, finish])
    monkeypatch.setattr(observability, 'monotonic', lambda: next(ticks))
    response = authorised_client.get('/api/requests')
    assert response.status_code == 200
    events = completions(diagnostics)
    assert len(events) == 1
    assert events[0].duration_ms == expected
    assert math.isfinite(events[0].duration_ms) and events[0].duration_ms >= 0


@pytest.mark.parametrize('sqlite_code, expected_status, expected_category', [
    (sqlite3.SQLITE_BUSY_SNAPSHOT, 503, 'sqlite_busy'),
    (sqlite3.SQLITE_LOCKED_SHAREDCACHE, 500, 'database_operational'),
])
def test_error_diagnostics_use_codes_without_private_exception_messages_or_parameters(
    app, authorised_client, auth_headers, diagnostics, db_path, monkeypatch,
    sqlite_code, expected_status, expected_category,
):
    created = authorised_client.post('/api/requests', json=PRIVATE_PAYLOAD)
    assert created.status_code == 201
    before = persisted_state(db_path)
    diagnostics.records.clear()
    diagnostics.rendered.clear()
    forbidden = [
        *PRIVATE_PAYLOAD.values(), app.config['API_JWT_SECRET'],
        auth_headers['Authorization'], auth_headers['Authorization'].split()[1],
        'fictional-private-sql-statement',
    ]
    error = sqlite3.OperationalError(' '.join(forbidden))
    error.sqlite_errorcode = sqlite_code

    def fail_after_flush(*_args, **_kwargs):
        raise OperationalError('fictional-private-sql-statement', tuple(forbidden), error)

    monkeypatch.setattr(request_service, 'record_request_changes', fail_after_flush)
    app.config.update(TESTING=False, DEBUG=False, PROPAGATE_EXCEPTIONS=False)
    response = authorised_client.patch(f"/api/requests/{created.get_json()['id']}",
                                       json={'priority': 'urgent'})
    assert response.status_code == expected_status
    assert persisted_state(db_path) == before
    records = diagnostics.records
    assert records
    completed = completions(diagnostics)
    assert len(completed) == 1
    assert all(record.failure_category == expected_category for record in records)
    assert all(record.sqlite_errorcode == sqlite_code for record in records)
    assert all(record.request_id == response.headers['X-Request-ID'] for record in records)
    assert all(record.exc_info is None and record.exc_text is None for record in records)
    assert not any(isinstance(value, BaseException)
                   for record in records for value in vars(record).values())
    assert_private_values_absent(records, forbidden)


def test_repeated_response_hook_failure_remains_private_and_has_one_completion(
    app, authorised_client, diagnostics, db_path,
):
    marker = 'fictional-private-response-hook-marker'
    calls = []

    @app.after_request
    def fail_response(_response):
        calls.append(True)
        raise RuntimeError(marker)

    app.config.update(TESTING=False, DEBUG=False, PROPAGATE_EXCEPTIONS=False)
    before = persisted_state(db_path)
    response = authorised_client.get('/api/requests')
    assert response.status_code == 500
    assert response.get_json() == {'error': {
        'code': 'internal_error', 'message': 'An internal error occurred.',
    }}
    assert len(calls) == 2  # Normal response and Flask's second error finalisation.
    assert persisted_state(db_path) == before
    events = completions(diagnostics)
    assert len(events) == 1
    assert events[0].status_code == 500
    assert events[0].request_id == response.headers['X-Request-ID']
    assert all(record.failure_category == 'programming' for record in diagnostics.records)
    assert all(record.exc_info is None and record.exc_text is None for record in diagnostics.records)
    assert_private_values_absent(diagnostics.records, [marker])


def test_failure_before_request_hooks_initialises_fresh_private_correlation(
    app, diagnostics, db_path, monkeypatch,
):
    marker = 'fictional-private-routing-marker'

    def fail_matching(*_args, **_kwargs):
        raise RuntimeError(marker)

    monkeypatch.setattr(MapAdapter, 'match', fail_matching)
    app.config.update(TESTING=False, DEBUG=False, PROPAGATE_EXCEPTIONS=False)
    before = persisted_state(db_path)
    # A reused app context must not cause an early failure to reuse a previous ID.
    with app.app_context():
        first = app.test_client().get('/api/requests')
        second = app.test_client().get('/api/requests')
    assert first.status_code == second.status_code == 500
    identifiers = [response.headers['X-Request-ID'] for response in (first, second)]
    assert len(set(identifiers)) == 2
    assert all(UUID(identifier).version == 4 for identifier in identifiers)
    assert persisted_state(db_path) == before
    events = completions(diagnostics)
    assert len(events) == 2
    assert [record.request_id for record in events] == identifiers
    assert all(record.route == '<unmatched>' for record in events)
    assert all(record.failure_category == 'programming' for record in diagnostics.records)
    assert all(record.exc_info is None and record.exc_text is None for record in diagnostics.records)
    assert_private_values_absent(diagnostics.records, [marker])
