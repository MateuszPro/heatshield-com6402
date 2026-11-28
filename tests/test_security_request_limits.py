"""Bounded HTTP bodies are separate from field validation.

The default limit is 32 KiB. Controlled bodies stay below 64 KiB: these are
contract tests, not a load test or a demonstration of production exhaustion.
Only fictional records and pytest's isolated databases are used.
"""

import json

import pytest

from backend.heatshield_api.db import get_session
from backend.heatshield_api.seed import seed_cooling_centres
from db_helpers import database_state


EXPECTED_BODY_LIMIT = 32 * 1024


def encoded_body(payload, size=None):
    """JSON whitespace changes wire size without bypassing domain validation."""
    body = json.dumps(payload, ensure_ascii=True).encode('ascii')
    if size is not None:
        assert len(body) <= size
        body += b' ' * (size - len(body))
    return body


@pytest.fixture
def transport_request(app, authorised_client, valid_payload):
    with app.app_context():
        seed_cooling_centres(get_session())
    response = authorised_client.post('/api/requests', json=valid_payload)
    assert response.status_code == 201
    return response.get_json()


def operation_request(operation, record, valid_payload):
    if operation == 'create-request':
        return 'POST', '/api/requests', valid_payload
    if operation == 'update-request':
        return 'PATCH', f"/api/requests/{record['id']}", {'priority': 'urgent'}
    if operation == 'delete-request':
        return 'DELETE', f"/api/requests/{record['id']}", {}
    if operation == 'create-booking':
        return 'POST', '/api/bookings', {'request_id': record['id'], 'centre_id': 1}
    assert operation == 'close-centre'
    return 'POST', '/api/centres/1/close', {}


OPERATIONS = ['create-request', 'update-request', 'delete-request', 'create-booking', 'close-centre']


@pytest.mark.parametrize('operation', OPERATIONS)
def test_default_limit_rejects_oversized_valid_json_before_business_writes(
    authorised_client, transport_request, valid_payload, db_path, operation,
):
    """A large valid body must not create records, change state or create audits."""
    method, path, payload = operation_request(operation, transport_request, valid_payload)
    before = database_state(db_path)
    response = authorised_client.open(
        path, method=method, data=encoded_body(payload, EXPECTED_BODY_LIMIT + 1),
        content_type='application/json',
    )
    after = database_state(db_path)
    # This diagnostic distinguishes an accepted write from a wrong error format.
    changed_tables = [table for table in before if before[table] != after[table]]
    assert response.status_code == 413, (
        f'HTTP {response.status_code}; persisted tables changed: {changed_tables}'
    )
    assert after == before


def test_oversized_field_is_rejected_at_transport_boundary(
    authorised_client, valid_payload, db_path,
):
    """Field validation must not replace a bounded HTTP body policy."""
    before = database_state(db_path)
    response = authorised_client.post(
        '/api/requests', data=encoded_body({**valid_payload, 'description': 'x' * (48 * 1024)}),
        content_type='application/json',
    )
    assert database_state(db_path) == before
    assert response.status_code == 413


@pytest.mark.parametrize('operation', OPERATIONS)
def test_configured_limit_returns_a_json_413_and_preserves_state(
    app, authorised_client, transport_request, valid_payload, db_path, operation,
):
    """Exercise Flask's actual limit, including a route that ignores its body."""
    app.config['MAX_CONTENT_LENGTH'] = EXPECTED_BODY_LIMIT
    method, path, payload = operation_request(operation, transport_request, valid_payload)
    before = database_state(db_path)
    response = authorised_client.open(
        path, method=method, data=encoded_body(payload, EXPECTED_BODY_LIMIT + 1),
        content_type='application/json',
    )
    after = database_state(db_path)
    changed_tables = [table for table in before if before[table] != after[table]]
    assert response.status_code == 413, (
        f'HTTP {response.status_code}; persisted tables changed: {changed_tables}'
    )
    assert after == before
    assert response.is_json, 'Transport errors must retain the API JSON error envelope'
    body = response.get_json()
    assert set(body) == {'error'}
    assert set(body['error']) == {'code', 'message'}
    assert isinstance(body['error']['code'], str) and body['error']['code']
    assert isinstance(body['error']['message'], str) and body['error']['message']


def test_maximum_supported_unicode_request_fits_default_limit(
    app, authorised_client, valid_payload, db_path,
):
    """Escaped non-BMP characters retain the largest supported field lengths."""
    payload = {
        **valid_payload, 'resident_name': '\U0001f642' * 100,
        'town_city': '\U0001f642' * 100, 'area': '\U0001f642' * 100,
        'description': '\U0001f642' * 2000, 'priority': 'urgent',
    }
    body = encoded_body(payload)
    assert len(body) < EXPECTED_BODY_LIMIT
    app.config['MAX_CONTENT_LENGTH'] = EXPECTED_BODY_LIMIT
    response = authorised_client.post('/api/requests', data=body, content_type='application/json')
    assert response.status_code == 201
    stored = database_state(db_path)
    assert len(stored['support_requests']) == 1
    for field, value in payload.items():
        assert response.get_json()[field] == value
        assert stored['support_requests'][0][field] == value
    assert stored['audit_logs'] == []  # Existing creation contract has no audit event.


def test_field_length_validation_still_applies_below_transport_limit(
    app, authorised_client, valid_payload, db_path,
):
    app.config['MAX_CONTENT_LENGTH'] = EXPECTED_BODY_LIMIT
    body = encoded_body({**valid_payload, 'description': 'x' * 2001})
    assert len(body) < EXPECTED_BODY_LIMIT
    before = database_state(db_path)
    response = authorised_client.post('/api/requests', data=body, content_type='application/json')
    assert response.status_code == 400
    assert response.get_json()['error']['code'] == 'invalid_request'
    assert 'description' in response.get_json()['error']['fields']
    assert database_state(db_path) == before


@pytest.mark.parametrize('difference', [-1, 0, 1], ids=['below', 'exact', 'above'])
def test_custom_limit_enforces_the_actual_body_byte_boundary(
    app, authorised_client, valid_payload, db_path, difference,
):
    """Overrides are supported; exact-limit data remains a valid request."""
    app.config['MAX_CONTENT_LENGTH'] = 1024
    before = database_state(db_path)
    response = authorised_client.post(
        '/api/requests', data=encoded_body(valid_payload, 1024 + difference),
        content_type='application/json',
    )
    if difference > 0:
        assert response.status_code == 413
        assert database_state(db_path) == before
    else:
        assert response.status_code == 201
        assert len(database_state(db_path)['support_requests']) == 1


def test_explicit_larger_limit_allows_larger_valid_json(
    app, authorised_client, valid_payload, db_path,
):
    app.config['MAX_CONTENT_LENGTH'] = 64 * 1024
    response = authorised_client.post(
        '/api/requests', data=encoded_body(valid_payload, 48 * 1024),
        content_type='application/json',
    )
    assert response.status_code == 201
    assert len(database_state(db_path)['support_requests']) == 1


def test_authentication_precedes_reading_an_oversized_protected_body(
    app, valid_payload, db_path,
):
    """A size guard must not turn a missing credential into permission to write."""
    app.config['MAX_CONTENT_LENGTH'] = EXPECTED_BODY_LIMIT
    before = database_state(db_path)
    response = app.test_client().post(
        '/api/requests', data=encoded_body(valid_payload, EXPECTED_BODY_LIMIT + 1),
        content_type='application/json',
    )
    assert response.status_code == 401
    assert response.get_json()['error']['code'] == 'unauthenticated'
    assert database_state(db_path) == before
