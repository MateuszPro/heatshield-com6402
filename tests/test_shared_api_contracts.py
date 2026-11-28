"""Characterise transport contracts before sharing error and ID helpers.

Exact messages, optional members and precedence belong to each endpoint. These
checks use fictional records in isolated databases and do not invent US10c fields.
"""

import pytest

from db_helpers import database_state
from test_ai_suggestion_review import DESCRIPTION, StaticAdapter, VALID_OUTPUT


@pytest.mark.parametrize('method, path, body, status, error, no_store', [
    ('POST', '/api/requests', [], 400,
     {'code': 'invalid_request', 'message': 'Request body must be a JSON object.'}, False),
    ('POST', '/api/bookings', [], 400,
     {'code': 'invalid_request', 'message': 'A JSON object is required.'}, False),
    ('POST', '/api/bookings', {}, 400,
     {'code': 'invalid_request', 'message': 'Request ID and centre ID are required.'}, False),
    ('POST', '/api/bookings', {'request_id': True, 'centre_id': 1}, 400,
     {'code': 'invalid_request', 'message': 'Both IDs must be integers from 1 to 9223372036854775807.'}, False),
    ('GET', '/api/bookings?request_id=1&request_id=2', None, 400,
     {'code': 'invalid_request', 'message': 'Invalid booking request or filter.'}, False),
    ('GET', '/api/centres/not-an-id', None, 400,
     {'code': 'invalid_request', 'message': 'Centre ID must be a positive integer in the supported range.'}, False),
    ('POST', '/api/centres/0/close', {}, 400,
     {'code': 'invalid_request', 'message': 'A closure accepts only an empty JSON object or no body.'}, False),
    ('GET', '/api/requests/not-an-id', None, 400,
     {'code': 'invalid_request', 'message': 'Invalid request ID or duplicate-review fields.'}, True),
    ('GET', '/api/requests/999', None, 404,
     {'code': 'request_not_found', 'message': 'Support request not found.'}, True),
    # A missing request takes precedence over the malformed update body.
    ('PATCH', '/api/requests/999', [], 404,
     {'code': 'request_not_found', 'message': 'Support request not found.'}, False),
    ('DELETE', '/api/requests/not-an-id', None, 400,
     {'code': 'invalid_request', 'message': 'Request ID must be a positive integer in the supported range.'}, False),
    ('GET', '/api/requests?priority=urgent&priority=low', None, 400,
     {'code': 'invalid_request', 'message': 'Some search or filter parameters are invalid.',
      'fields': {'priority': 'Supply this parameter only once.'}}, False),
])
def test_endpoint_error_contracts_remain_distinct(
    authorised_client, db_path, method, path, body, status, error, no_store,
):
    before = database_state(db_path)
    response = authorised_client.open(path, method=method, json=body)
    assert response.status_code == status
    assert response.get_json() == {'error': error}
    if no_store:
        assert response.headers['Cache-Control'] == 'no-store'
    assert database_state(db_path) == before


def test_pending_suggestion_error_preserves_its_extra_identifier(
    app, authorised_client, make_request, db_path,
):
    app.config['AI_ADAPTER'] = StaticAdapter(VALID_OUTPUT)
    support_request = make_request(description=DESCRIPTION)
    payload = {'request_id': support_request['id']}
    first = authorised_client.post('/api/ai/suggestions', json=payload)
    assert first.status_code == 201
    before = database_state(db_path)

    response = authorised_client.post('/api/ai/suggestions', json=payload)

    assert response.status_code == 409
    assert response.get_json() == {'error': {
        'code': 'suggestion_already_pending',
        'message': 'This request already has a pending AI suggestion. Review it before asking for another.',
        'existing_suggestion_id': first.get_json()['id'],
    }}
    assert database_state(db_path) == before


def test_unexpected_service_failure_is_not_converted_to_a_client_error(
    authorised_client, monkeypatch,
):
    from backend.heatshield_api.services.booking_service import BookingService

    def fail(_self, _booking_id):
        raise RuntimeError('simulated unexpected service failure')

    monkeypatch.setattr(BookingService, 'get_booking', fail)
    with pytest.raises(RuntimeError, match='simulated unexpected service failure'):
        authorised_client.get('/api/bookings/1')
