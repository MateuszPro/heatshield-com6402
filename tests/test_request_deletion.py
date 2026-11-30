"""Exercise soft deletion, privacy, atomic audit and real competing SQLite writers."""

import csv
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from io import StringIO
from threading import Event

import pytest
from flask import g
from sqlalchemy import event
from sqlalchemy.exc import IntegrityError

from backend.heatshield_api.db import get_engine, get_session
from backend.heatshield_api.seed import seed_cooling_centres
from auth_helpers import staff_headers
from db_helpers import database_state


@pytest.fixture
def request_record(authorised_client, valid_payload):
    response = authorised_client.post('/api/requests', json={
        **valid_payload, 'description': 'Fictional private support details',
    })
    assert response.status_code == 201
    return response.get_json()


@pytest.fixture
def centre_id(app, authorised_client):
    with app.app_context():
        seed_cooling_centres(get_session())
    return next(row['id'] for row in authorised_client.get('/api/centres').get_json()
                if row['is_open'])


def delete(client, record, **kwargs):
    return client.delete(f"/api/requests/{record['id']}", **kwargs)


def test_delete_retains_record_and_records_private_safe_actor_audit(
    app, authorised_client, request_record, db_path,
):
    before = database_state(db_path)['support_requests'][0]
    started = datetime.now(timezone.utc)
    started = started.replace(microsecond=started.microsecond // 1000 * 1000)
    response = delete(authorised_client, request_record, headers=staff_headers(
        app, 'deleting-staff-42', ['requests:write'],
    ))
    assert response.status_code == 204
    assert response.data == b''
    state = database_state(db_path)
    saved = state['support_requests'][0]
    deleted_at = saved['deleted_at']
    assert started <= datetime.fromisoformat(deleted_at) <= datetime.now(timezone.utc)
    assert deleted_at.endswith('Z')
    assert saved['updated_at'] > before['updated_at']
    assert {k: v for k, v in saved.items() if k not in ('deleted_at', 'updated_at')} == {
        k: v for k, v in before.items() if k not in ('deleted_at', 'updated_at')
    }
    audit, = state['audit_logs']
    assert audit['action'] == 'request.deleted'
    assert audit['entity_type'] == 'support_request'
    assert audit['entity_id'] == request_record['id']
    assert audit['staff_user_id'] == 'deleting-staff-42'
    assert json.loads(audit['before_json']) == {'deleted_at': None}
    assert json.loads(audit['after_json']) == {'deleted_at': deleted_at}
    for field in ('resident_name', 'phone_number', 'description'):
        assert request_record[field] not in json.dumps(audit)
    assert delete(authorised_client, request_record).status_code == 404
    assert database_state(db_path) == state


@pytest.mark.parametrize('request_id', ['0', '-1', '+1', '1.0', 'abc', '１',
                                        '9223372036854775808', '9' * 100,
                                        pytest.param('9' * 5000, id='5000-digits')])
def test_delete_invalid_id_is_safe_400(authorised_client, request_record, db_path, request_id):
    before = database_state(db_path)
    response = authorised_client.delete(f'/api/requests/{request_id}')
    assert response.status_code == 400
    assert response.get_json()['error']['code'] == 'invalid_request'
    assert database_state(db_path) == before


def test_delete_missing_request(authorised_client, db_path):
    response = authorised_client.delete('/api/requests/98765')
    assert response.status_code == 404
    assert response.get_json()['error']['code'] == 'request_not_found'
    assert database_state(db_path)['audit_logs'] == []


@pytest.mark.parametrize('permissions', [None, [], ['requests:read'], ['bookings:write']])
def test_delete_requires_authenticated_request_writer(app, request_record, db_path, permissions):
    before = database_state(db_path)
    headers = {} if permissions is None else staff_headers(app, 'restricted', permissions)
    response = delete(app.test_client(), request_record, headers=headers)
    assert response.status_code == (401 if permissions is None else 403)
    assert database_state(db_path) == before


def test_active_booking_blocks_deletion_and_cancelled_history_survives(
    authorised_client, request_record, centre_id, db_path,
):
    booking = authorised_client.post('/api/bookings', json={
        'request_id': request_record['id'], 'centre_id': centre_id,
    }).get_json()
    before = database_state(db_path)
    response = delete(authorised_client, request_record)
    assert response.status_code == 409
    assert response.get_json()['error']['code'] == 'active_booking_conflict'
    assert database_state(db_path) == before
    cancelled = authorised_client.patch(f"/api/bookings/{booking['id']}",
                                        json={'status': 'cancelled'}).get_json()
    assert cancelled['status'] == 'cancelled'
    assert delete(authorised_client, request_record).status_code == 204
    assert database_state(db_path)['bookings'] == [cancelled]
    assert authorised_client.get(f"/api/bookings/{booking['id']}").get_json() == cancelled


@pytest.mark.parametrize('query', ['', '?q=Bolton', '?area=Town%20Centre',
                                  '?status=open', '?category=cooling_space', '?priority=medium'])
def test_deleted_request_hidden_from_lists_and_searches(authorised_client, request_record, query):
    assert delete(authorised_client, request_record).status_code == 204
    assert authorised_client.get('/api/requests' + query).get_json() == {'count': 0, 'results': []}


@pytest.mark.parametrize('suffix', ['', '/duplicate-candidates', '/duplicate-reviews'])
def test_deleted_request_unavailable_from_detail_routes(authorised_client, request_record, suffix):
    assert delete(authorised_client, request_record).status_code == 204
    response = authorised_client.get(f"/api/requests/{request_record['id']}{suffix}")
    assert response.status_code == 404
    assert request_record['resident_name'] not in response.get_data(as_text=True)


def test_deleted_request_cannot_be_updated_or_booked(
    authorised_client, request_record, centre_id, db_path,
):
    assert delete(authorised_client, request_record).status_code == 204
    before = database_state(db_path)
    assert authorised_client.patch(f"/api/requests/{request_record['id']}",
                                   json={'priority': 'urgent'}).status_code == 404
    response = authorised_client.post('/api/bookings', json={
        'request_id': request_record['id'], 'centre_id': centre_id,
    })
    assert response.status_code == 404
    assert response.get_json()['error']['code'] == 'request_not_found'
    assert database_state(db_path) == before


@pytest.mark.parametrize('delete_source', [False, True])
@pytest.mark.parametrize('versioned', [False, True])
def test_deleted_duplicate_pair_is_hidden_but_history_remains(
    authorised_client, request_record, valid_payload, db_path, delete_source, versioned,
):
    other = authorised_client.post('/api/requests', json=valid_payload).get_json()
    third = authorised_client.post('/api/requests', json=valid_payload).get_json()
    review_body = {
        'candidate_request_id': other['id'], 'decision': 'accepted',
        'expected_request_updated_at': request_record['updated_at'],
        'expected_candidate_updated_at': other['updated_at'],
    }
    route = f"/api/requests/{request_record['id']}/duplicate-reviews"
    review = authorised_client.post(route, json=review_body)
    assert review.status_code == 201
    deleted, survivor = (request_record, other) if delete_source else (other, request_record)
    query = {'expected_request_updated_at': deleted['updated_at']} if versioned else {}
    assert delete(authorised_client, deleted, query_string=query).status_code == 204
    assert authorised_client.get(f"/api/requests/{survivor['id']}/duplicate-reviews").get_json()['reviews'] == []
    assert authorised_client.get(f"/api/requests/{deleted['id']}/duplicate-reviews").status_code == 404
    assert authorised_client.post(route, json=review_body).status_code == 404
    candidates = authorised_client.get(
        f"/api/requests/{third['id']}/duplicate-candidates"
    ).get_json()['candidates']
    assert [row['id'] for row in candidates] == [survivor['id']]
    with closing(sqlite3.connect(db_path)) as db:
        db.row_factory = sqlite3.Row
        assert [dict(row) for row in db.execute('SELECT * FROM duplicate_reviews')] == [review.get_json()]
        assert db.execute("SELECT count(*) FROM audit_logs WHERE action='duplicate.reviewed'").fetchone()[0] == 1


def test_deleted_requests_excluded_from_reports_but_booking_totals_retained(
    authorised_client, request_record, centre_id, valid_payload,
):
    booking = authorised_client.post('/api/bookings', json={
        'request_id': request_record['id'], 'centre_id': centre_id,
    }).get_json()
    authorised_client.patch(f"/api/bookings/{booking['id']}", json={'status': 'cancelled'})
    assert delete(authorised_client, request_record).status_code == 204
    authorised_client.post('/api/requests', json={**valid_payload, 'category': 'welfare_visit'})
    summary = authorised_client.get('/api/reports/summary').get_json()
    assert summary['requests']['total'] == 1
    assert sum(summary['requests']['by_status'].values()) == 1
    assert sum(summary['requests']['by_category'].values()) == 1
    assert summary['requests']['by_category']['cooling_space'] == 0
    assert summary['bookings']['total'] == 1
    assert summary['bookings']['by_status'] == {'active': 0, 'cancelled': 1}
    assert summary['bookings']['needs_reassignment'] == 0
    assert request_record['resident_name'] not in json.dumps(summary)
    exported = authorised_client.get('/api/reports/summary?format=json').get_json()
    assert exported['requests'] == summary['requests']
    assert exported['bookings'] == summary['bookings']
    csv_response = authorised_client.get('/api/reports/summary?format=csv')
    assert csv_response.status_code == 200
    csv_text = csv_response.get_data(as_text=True)
    counts = {(row['metric'], row['category']): int(row['count'])
              for row in csv.DictReader(StringIO(csv_text))}
    assert counts['requests', 'total'] == 1
    assert counts['requests.by_category', 'cooling_space'] == 0
    assert counts['bookings', 'total'] == 1
    assert counts['bookings.by_status', 'cancelled'] == 1
    assert request_record['resident_name'] not in csv_text


@pytest.mark.parametrize('status', ['open', 'in_progress', 'resolved', 'cancelled'])
def test_deletion_preserves_status_and_cannot_be_set_through_edit(
    authorised_client, request_record, db_path, status,
):
    url = f"/api/requests/{request_record['id']}"
    assert authorised_client.patch(url, json={'status': status}).status_code == 200
    assert authorised_client.patch(url, json={'deleted_at': '2026-11-23T00:00:00.000Z'}).status_code == 400
    assert delete(authorised_client, request_record).status_code == 204
    assert database_state(db_path)['support_requests'][0]['status'] == status


@pytest.mark.parametrize('versioned', [False, True])
def test_sqlite_audit_failure_rolls_back_deletion(authorised_client, request_record, db_path, versioned):
    with closing(sqlite3.connect(db_path)) as db:
        db.executescript("CREATE TRIGGER fail_delete_audit BEFORE INSERT ON audit_logs "
                         "WHEN NEW.action = 'request.deleted' BEGIN "
                         "SELECT RAISE(ABORT, 'simulated deletion audit failure'); END;")
    before = database_state(db_path)
    with pytest.raises(IntegrityError, match='simulated deletion audit failure'):
        query = {'expected_request_updated_at': request_record['updated_at']} if versioned else {}
        delete(authorised_client, request_record, query_string=query)
    assert database_state(db_path) == before
    assert authorised_client.get(f"/api/requests/{request_record['id']}").status_code == 200


@pytest.mark.parametrize('first_operation', ['delete', 'book'])
def test_competing_deletion_and_booking_use_independent_locked_connections(
    app, request_record, centre_id, db_path, first_operation,
):
    first_locked, second_attempting = Event(), Event()
    connection_ids = set()

    def before_execute(connection, cursor, statement, parameters, context, many):
        if statement == 'BEGIN IMMEDIATE':
            connection_ids.add(id(connection.connection.dbapi_connection))
            if g.staff_user_id == 'second':
                assert first_locked.wait(10)
                second_attempting.set()

    def after_execute(connection, cursor, statement, parameters, context, many):
        if statement == 'BEGIN IMMEDIATE' and g.staff_user_id == 'first':
            first_locked.set()
            assert second_attempting.wait(10)

    def run(operation, actor):
        with app.test_client() as worker:
            headers = staff_headers(app, actor, ['requests:write', 'bookings:write'])
            if operation == 'delete':
                return delete(worker, request_record, headers=headers).status_code
            return worker.post('/api/bookings', headers=headers, json={
                'request_id': request_record['id'], 'centre_id': centre_id,
            }).status_code

    with app.app_context():
        engine = get_engine()
    event.listen(engine, 'before_cursor_execute', before_execute)
    event.listen(engine, 'after_cursor_execute', after_execute)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(run, first_operation, 'first')
            assert first_locked.wait(10)
            second = pool.submit(run, 'book' if first_operation == 'delete' else 'delete', 'second')
            results = first.result(15), second.result(15)
    finally:
        event.remove(engine, 'before_cursor_execute', before_execute)
        event.remove(engine, 'after_cursor_execute', after_execute)
    assert len(connection_ids) == 2
    assert results == ((204, 404) if first_operation == 'delete' else (201, 409))
    state = database_state(db_path)
    assert (state['support_requests'][0]['deleted_at'] is not None) == (first_operation == 'delete')
    assert len(state['bookings']) == (0 if first_operation == 'delete' else 1)
    assert [row['action'] for row in state['audit_logs']] == [
        'request.deleted' if first_operation == 'delete' else 'booking.created'
    ]
