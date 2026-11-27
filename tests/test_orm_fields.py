"""Additive ORM field contracts, using fictional information and temporary DBs."""

import json
import sqlite3
from contextlib import closing

import pytest


def test_description_create_read_update_and_clear(authorised_client, valid_payload):
    client = authorised_client
    created = client.post('/api/requests', json={
        **valid_payload, 'description': '  Fictional resident needs a cool room.  ',
    })
    assert created.status_code == 201
    body = created.get_json()
    assert body['description'] == 'Fictional resident needs a cool room.'
    url = f"/api/requests/{body['id']}"
    assert client.get(url).get_json()['description'] == body['description']
    assert client.get('/api/requests').get_json()['results'][0]['description'] == body['description']
    updated = client.patch(url, json={'description': 'Fictional mobility support.'})
    assert updated.status_code == 200
    assert updated.get_json()['description'] == 'Fictional mobility support.'
    assert updated.get_json()['updated_at'] > body['updated_at']
    for empty in (None, '', '   '):
        response = client.patch(url, json={'description': empty})
        assert response.status_code == 200
        assert response.get_json()['description'] is None


def test_description_optional_for_existing_consumers(authorised_client, valid_payload):
    response = authorised_client.post('/api/requests', json=valid_payload)
    assert response.status_code == 201
    assert response.get_json()['description'] is None


def test_description_preserves_valid_unicode(authorised_client, valid_payload):
    description = 'Fictional resident Jos\u00e9 needs water \U0001f4a7.\nQuiet seating requested.'
    response = authorised_client.post('/api/requests', json={
        **valid_payload, 'description': description,
    })
    assert response.status_code == 201
    assert response.get_json()['description'] == description


@pytest.mark.parametrize('description', [42, True, [], {}, 'x' * 2001, 'invalid\x00text', '\ud800', '\udfff'])
@pytest.mark.parametrize('method', ['post', 'patch'])
def test_description_invalid_values_leave_record_unchanged(
    authorised_client, valid_payload, saved_requests, description, method,
):
    client = authorised_client
    if method == 'patch':
        created = client.post('/api/requests', json=valid_payload).get_json()
        url = f"/api/requests/{created['id']}"
        payload = {'description': description}
    else:
        url = '/api/requests'
        payload = {**valid_payload, 'description': description}
    before = saved_requests()
    response = getattr(client, method)(url, json=payload)
    assert response.status_code == 400
    assert 'description' in response.get_json()['error']['fields']
    assert saved_requests() == before


def test_description_length_boundary_and_privacy(authorised_client, valid_payload, db_path):
    client = authorised_client
    private = 'Fictional private support details.'
    created = client.post('/api/requests', json={**valid_payload, 'description': 'x' * 2000})
    assert created.status_code == 201
    request_id = created.get_json()['id']
    updated = client.patch(f'/api/requests/{request_id}', json={'description': private})
    assert updated.status_code == 200
    with closing(sqlite3.connect(db_path)) as connection, connection:
        audit = connection.execute('SELECT before_json, after_json FROM audit_logs').fetchall()
    assert audit
    assert private not in json.dumps(audit)
    assert 'description' in json.dumps(audit)
    reports = client.get('/api/reports/summary')
    assert reports.status_code == 200
    assert private not in reports.get_data(as_text=True)


def test_centre_optional_fields_returned_without_changing_availability(
    authorised_client, db_path,
):
    with closing(sqlite3.connect(db_path)) as connection, connection:
        connection.execute(
            'INSERT INTO cooling_centres '
            '(name, capacity, is_open, area, opens_at_minutes, closes_at_minutes) '
            'VALUES (?, ?, ?, ?, ?, ?)',
            ('Fictional Horwich Hall', 4, 1, 'Horwich', 540, 1080),
        )
        connection.execute(
            'INSERT INTO cooling_centres (name, capacity, is_open) VALUES (?, ?, ?)',
            ('Fictional Legacy Hall', 2, 0),
        )
    response = authorised_client.get('/api/centres')
    assert response.status_code == 200
    centres = response.get_json()
    assert isinstance(centres, list)
    assert centres[0]['area'] == 'Horwich'
    assert centres[0]['opening_hours'] == '09:00-18:00'
    assert centres[0]['available_places'] == 4
    assert centres[1]['area'] is None
    assert centres[1]['opening_hours'] is None
    assert centres[1]['available_places'] == 0


def test_opening_hours_do_not_restrict_booking(authorised_client, valid_payload, db_path):
    with closing(sqlite3.connect(db_path)) as connection, connection:
        centre_id = connection.execute(
            'INSERT INTO cooling_centres '
            '(name, capacity, is_open, opens_at_minutes, closes_at_minutes) '
            'VALUES (?, ?, ?, ?, ?)', ('Fictional Overnight Hall', 1, 1, 0, 0),
        ).lastrowid
    created = authorised_client.post('/api/requests', json=valid_payload).get_json()
    booking = authorised_client.post('/api/bookings', json={
        'request_id': created['id'], 'centre_id': centre_id,
    })
    assert booking.status_code == 201
    assert booking.get_json()['status'] == 'active'


def test_description_excluded_from_duplicate_history_and_exports(authorised_client, valid_payload):
    client = authorised_client
    secrets = ['Fictional private need alpha.', 'Fictional private need beta.']
    first, second = [client.post('/api/requests', json={
        **valid_payload, 'description': description,
    }).get_json() for description in secrets]
    base_url = f"/api/requests/{first['id']}"
    candidates = client.get(base_url + '/duplicate-candidates')
    assert candidates.status_code == 200
    assert candidates.get_json()['candidates'] == [
        {'id': second['id'], 'updated_at': second['updated_at']},
    ]
    decision = client.post(base_url + '/duplicate-reviews', json={
        'candidate_request_id': second['id'], 'decision': 'accepted',
        'expected_request_updated_at': first['updated_at'],
        'expected_candidate_updated_at': second['updated_at'],
    })
    assert decision.status_code == 201
    responses = [candidates, decision, client.get(base_url + '/duplicate-reviews'),
                 client.get('/api/reports/summary'), client.get('/api/reports/summary?format=csv')]
    for response in responses:
        assert response.status_code in (200, 201)
        for description in secrets:
            assert description not in response.get_data(as_text=True)
        assert 'description' not in response.get_data(as_text=True)
