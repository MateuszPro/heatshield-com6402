"""Additional body-limit boundaries using fictional records and bounded streams."""

from io import BytesIO
import json
from pathlib import Path

import pytest
from flask import request
from werkzeug.exceptions import RequestEntityTooLarge

import backend.heatshield_api as application
from backend.heatshield_api.db import get_session
from backend.heatshield_api.seed import seed_cooling_centres
from auth_helpers import staff_headers
from db_helpers import database_state
from test_ai_suggestion_review import DESCRIPTION, StaticAdapter, VALID_OUTPUT, saved_suggestions
from test_security_request_limits import encoded_body


def persisted_state(db_path):
    """Read all six business entities independently, including private AI fields."""
    return {**database_state(db_path), 'ai_suggestions': saved_suggestions(db_path)}


class BoundedInput(BytesIO):
    """Fail the test on unbounded reads, and simulate short WSGI stream reads."""

    def __init__(self, body, limit):
        super().__init__(body)
        self.limit = limit
        self.read_sizes = []

    def read(self, size=-1):
        assert 0 < size <= self.limit + 1, 'Body reads must have a bounded positive size'
        self.read_sizes.append(size)
        return super().read(min(size, 37))


@pytest.fixture
def protected_history(app, authorised_client, valid_payload):
    """Populate AI, audit and booking history before exercising rejected writes."""
    with app.app_context():
        seed_cooling_centres(get_session())
    response = authorised_client.post('/api/requests', json={
        **valid_payload, 'description': DESCRIPTION,
    })
    assert response.status_code == 201
    record = response.get_json()
    app.config['AI_ADAPTER'] = StaticAdapter(VALID_OUTPUT)
    suggestion = authorised_client.post('/api/ai/suggestions', json={'request_id': record['id']})
    assert suggestion.status_code == 201
    updated = authorised_client.patch(f"/api/requests/{record['id']}", json={'priority': 'high'})
    assert updated.status_code == 200
    other = authorised_client.post('/api/requests', json={
        **valid_payload, 'resident_name': 'Another Fictional Resident',
    })
    assert other.status_code == 201
    booking = authorised_client.post('/api/bookings', json={
        'request_id': other.get_json()['id'], 'centre_id': 1,
    })
    assert booking.status_code == 201
    return record


@pytest.mark.parametrize('limit', [
    None, False, True, 0, -1, 1.5, '', ' ', 'invalid', '32KiB', '1.5', [], {},
], ids=[
    'none', 'false', 'true', 'zero', 'negative', 'fraction', 'empty', 'blank',
    'text', 'units', 'fraction-text', 'list', 'mapping',
])
def test_invalid_body_limit_is_rejected_before_database_initialisation(tmp_path, monkeypatch, limit):
    def unexpected_initialisation(_app):
        pytest.fail('Invalid request-size configuration reached database initialisation')

    monkeypatch.setattr(application, 'init_db', unexpected_initialisation)
    path = tmp_path / 'must-not-be-created.sqlite3'
    with pytest.raises(ValueError, match='MAX_CONTENT_LENGTH must be a positive integer'):
        application.create_app({
            'TESTING': True, 'API_JWT_SECRET': 'fictional-body-limit-test-key-only',
            'DATABASE': str(path), 'MAX_CONTENT_LENGTH': limit,
        })
    assert not path.exists()


def test_decimal_environment_body_limit_is_normalised(tmp_path, monkeypatch):
    monkeypatch.setenv('HEATSHIELD_MAX_CONTENT_LENGTH', '65536')
    app = application.create_app({
        'TESTING': True, 'API_JWT_SECRET': 'fictional-body-limit-test-key-only',
        'DATABASE': str(tmp_path / 'environment-limit.sqlite3'),
    })
    try:
        assert app.config['MAX_CONTENT_LENGTH'] == 65536
        assert type(app.config['MAX_CONTENT_LENGTH']) is int
    finally:
        app.extensions['heatshield_engine'].dispose()


@pytest.mark.parametrize('chunked', [False, True], ids=['content-length', 'chunked'])
@pytest.mark.parametrize('difference', [-1, 0, 1], ids=['below', 'exact', 'above'])
def test_runtime_decimal_string_limit_applies_to_flask_body_processing(
    app, authorised_client, protected_history, valid_payload, db_path, chunked, difference,
):
    """The guard and Flask must share an integer limit without changing app config."""
    limit = 1024
    app.config.update(MAX_CONTENT_LENGTH=str(limit), PROPAGATE_EXCEPTIONS=False)
    body = encoded_body(valid_payload, limit + difference)
    before = persisted_state(db_path)
    if chunked:
        stream = BoundedInput(body, limit)
        response = authorised_client.post('/api/requests', content_type='application/json',
                                          environ_overrides={
                                              'wsgi.input': stream, 'CONTENT_LENGTH': '',
                                              'wsgi.input_terminated': True,
                                              'HTTP_TRANSFER_ENCODING': 'chunked',
                                          })
        assert stream.read_sizes
        assert stream.tell() == limit + difference
    else:
        response = authorised_client.post('/api/requests', data=body,
                                          content_type='application/json')

    assert app.config['MAX_CONTENT_LENGTH'] == str(limit)
    after = persisted_state(db_path)
    if difference > 0:
        assert response.status_code == 413
        assert response.get_json()['error']['code'] == 'request_too_large'
        assert after == before
    else:
        assert response.status_code == 201
        assert after['support_requests'][:-1] == before['support_requests']
        for field, value in valid_payload.items():
            assert response.get_json()[field] == value
            assert after['support_requests'][-1][field] == value
        for table in before.keys() - {'support_requests'}:
            assert after[table] == before[table]


@pytest.mark.parametrize('method', ['POST', 'DELETE'])
@pytest.mark.parametrize('identity', ['missing', 'read-only'])
def test_access_rejection_precedes_reading_oversized_terminated_stream(
    app, protected_history, valid_payload, db_path, method, identity,
):
    app.config['MAX_CONTENT_LENGTH'] = 1024
    stream = BoundedInput(encoded_body(valid_payload, 2048), 1024)
    headers = {} if identity == 'missing' else staff_headers(
        app, 'fictional-read-only-staff', ['requests:read'],
    )
    path = '/api/requests' if method == 'POST' else f"/api/requests/{protected_history['id']}"
    before = persisted_state(db_path)
    response = app.test_client().open(path, method=method, headers=headers,
                                    content_type='application/json', environ_overrides={
                                        'wsgi.input': stream, 'CONTENT_LENGTH': '',
                                        'wsgi.input_terminated': True,
                                    })
    assert response.status_code == (401 if identity == 'missing' else 403)
    assert response.get_json()['error']['code'] == (
        'unauthenticated' if identity == 'missing' else 'forbidden'
    )
    assert stream.read_sizes == []
    assert persisted_state(db_path) == before


@pytest.mark.parametrize('method', ['POST', 'DELETE'])
@pytest.mark.parametrize('difference', [-1, 0, 1], ids=['below', 'exact', 'above'])
def test_terminated_stream_without_content_length_obeys_exact_byte_boundary(
    app, authorised_client, protected_history, valid_payload, db_path, method, difference,
):
    limit = 1024
    app.config['MAX_CONTENT_LENGTH'] = limit
    stream = BoundedInput(encoded_body(valid_payload, limit + difference), limit)
    path = '/api/requests' if method == 'POST' else f"/api/requests/{protected_history['id']}"
    before = persisted_state(db_path)
    assert before['ai_suggestions'] and before['audit_logs'] and before['bookings']
    response = authorised_client.open(path, method=method, content_type='application/json',
                                      environ_overrides={
                                          'wsgi.input': stream, 'CONTENT_LENGTH': '',
                                          'wsgi.input_terminated': True,
                                          'HTTP_TRANSFER_ENCODING': 'chunked',
                                      })
    assert stream.read_sizes
    assert stream.tell() == limit + difference
    after = persisted_state(db_path)
    if difference > 0:
        assert response.status_code == 413
        assert response.get_json() == {'error': {
            'code': 'request_too_large',
            'message': 'Request body exceeds the configured size limit.',
        }}
        assert after == before
    else:
        assert response.status_code == (201 if method == 'POST' else 204)
        assert after['ai_suggestions'] == before['ai_suggestions']
        assert after['bookings'] == before['bookings']
        if method == 'POST':
            assert len(after['support_requests']) == len(before['support_requests']) + 1
            for field, value in valid_payload.items():
                assert response.get_json()[field] == value
                assert after['support_requests'][-1][field] == value
        else:
            stored = next(row for row in after['support_requests']
                          if row['id'] == protected_history['id'])
            assert stored['deleted_at'] is not None


def test_large_terminated_ignored_body_stops_after_one_byte_of_lookahead(
    app, authorised_client, protected_history, db_path,
):
    limit = 1024
    app.config['MAX_CONTENT_LENGTH'] = limit
    stream = BoundedInput(b' ' * (64 * 1024), limit)
    before = persisted_state(db_path)
    response = authorised_client.delete(f"/api/requests/{protected_history['id']}",
                                        environ_overrides={
                                            'wsgi.input': stream, 'CONTENT_LENGTH': '',
                                            'wsgi.input_terminated': True,
                                        })
    assert response.status_code == 413
    assert response.get_json()['error']['code'] == 'request_too_large'
    assert stream.tell() == limit + 1
    assert persisted_state(db_path) == before


def test_unframed_stream_retains_werkzeug_safe_fallback(
    app, authorised_client, protected_history, valid_payload, db_path,
):
    """Without server framing, do not attempt an unsafe read of unknown length."""
    app.config['MAX_CONTENT_LENGTH'] = 1024
    stream = BoundedInput(encoded_body(valid_payload, 2048), 1024)
    before = persisted_state(db_path)
    response = authorised_client.post('/api/requests', content_type='application/json',
                                      environ_overrides={
                                          'wsgi.input': stream, 'CONTENT_LENGTH': '',
                                      })
    assert response.status_code == 400  # No safely framed JSON body is available.
    assert stream.read_sizes == []
    assert persisted_state(db_path) == before


def test_flask_read_time_enforcement_remains_enabled(app, valid_payload):
    """The route-independent Flask stream guard remains effective as well."""
    app.config['MAX_CONTENT_LENGTH'] = 1024
    with app.test_request_context('/api/requests', method='POST',
                                  data=encoded_body(valid_payload, 1025),
                                  content_type='application/json'):
        with pytest.raises(RequestEntityTooLarge):
            request.get_data()


def test_runtime_disabled_limit_fails_closed_before_mutation(
    app, authorised_client, protected_history, db_path,
):
    before = persisted_state(db_path)
    app.config['MAX_CONTENT_LENGTH'] = None
    with pytest.raises(ValueError, match='MAX_CONTENT_LENGTH must be a positive integer'):
        authorised_client.delete(f"/api/requests/{protected_history['id']}")
    assert persisted_state(db_path) == before


def test_openapi_documents_the_size_error_for_every_protected_write(
    authorised_client, valid_payload,
):
    path = Path(__file__).resolve().parents[1] / 'docs' / 'openapi.json'
    specification = json.loads(path.read_text(encoding='utf-8'))
    writes = [
        (route, method, operation)
        for route, item in specification['paths'].items()
        for method, operation in item.items()
        if method in {'post', 'put', 'patch', 'delete'}
        and operation.get('x-required-permissions')
    ]
    assert writes
    for route, method, operation in writes:
        private = route == '/api/requests/{request_id}' and method in {'patch', 'delete'}
        error = 'PrivateRequestTooLarge' if private else 'RequestTooLarge'
        assert operation['responses']['413'] == {'$ref': f'#/components/responses/{error}'}
    documented = specification['components']['responses']['RequestTooLarge']
    private_error = specification['components']['responses']['PrivateRequestTooLarge']
    assert private_error['content'] == documented['content']
    response = authorised_client.post('/api/requests', content_type='application/json',
                                      data=encoded_body(valid_payload, 32769))
    assert response.status_code == 413
    assert response.get_json() == documented['content']['application/json']['example']
