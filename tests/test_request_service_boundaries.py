"""Characterise HTTP contracts and the new caller-owned request mutation boundary.

Missing RequestService is an unimplemented architectural requirement, not a
claim that the existing HTTP behaviour fails. All persisted data is fictional.
"""

import importlib
import importlib.util
import json

import pytest
from flask import g
from sqlalchemy.exc import IntegrityError

from backend.heatshield_api.auth import require_permission
from backend.heatshield_api.db import get_session, transaction
from backend.heatshield_api.models import SupportRequest
from db_helpers import database_state, get_db


def request_service_module():
    name = 'backend.heatshield_api.services.request_service'
    assert importlib.util.find_spec(name) is not None, 'RequestService boundary is not implemented yet'
    return importlib.import_module(name)


@pytest.mark.parametrize('body', [None, [], {}, {'priority': 'unsupported'}])
def test_missing_request_precedes_invalid_update_body(authorised_client, body):
    response = authorised_client.patch('/api/requests/999999', json=body)
    assert response.status_code == 404
    assert response.get_json() == {'error': {
        'code': 'request_not_found', 'message': 'Support request not found.',
    }}


def test_request_detail_retains_cache_policy_and_soft_delete_visibility(
    authorised_client, valid_payload, db_path,
):
    created = authorised_client.post('/api/requests', json=valid_payload)
    assert created.status_code == 201
    url = created.headers['Location']
    detail = authorised_client.get(url)
    assert detail.status_code == 200
    assert detail.get_json() == created.get_json()
    assert detail.headers['Cache-Control'] == 'no-store'
    assert authorised_client.delete(url).status_code == 204
    hidden = authorised_client.get(url)
    assert hidden.status_code == 404
    assert hidden.headers['Cache-Control'] == 'no-store'
    stored = database_state(db_path)
    assert len(stored['support_requests']) == 1
    assert stored['support_requests'][0]['deleted_at'] is not None
    assert 'deleted_at' not in detail.get_json()


def test_request_service_owns_lifecycle_and_business_validation(
    app, auth_headers, valid_payload, db_path,
):
    service = request_service_module().RequestService()
    with app.test_request_context(headers=auth_headers):
        @require_permission('requests:write')
        def exercise():
            created = service.create_request(valid_payload)
            assert created['status'] == 'open'
            assert created['priority'] == 'medium'
            assert not get_session().in_transaction()
            assert service.get_request(created['id']) == created
            updated = service.update_request(created['id'], {'priority': 'high'})
            assert updated['priority'] == 'high'
            assert updated['created_at'] == created['created_at']
            assert updated['updated_at'] > created['updated_at']
            assert service.update_request(created['id'], {'priority': 'high'}) == updated
            service.delete_request(created['id'])
            assert not get_session().in_transaction()
        exercise()
    stored = database_state(db_path)
    assert stored['support_requests'][0]['deleted_at'] is not None
    assert [row['action'] for row in stored['audit_logs']] == ['request.updated', 'request.deleted']


@pytest.mark.parametrize('failure', ['caller-failure', 'audit-failure'])
def test_shared_mutation_participates_in_caller_transaction_and_rolls_back(
    app, authorised_client, auth_headers, valid_payload, db_path, failure,
):
    module = request_service_module()
    response = authorised_client.post('/api/requests', json=valid_payload)
    assert response.status_code == 201
    request_id = response.get_json()['id']
    if failure == 'audit-failure':
        with app.app_context():
            db = get_db()
            db.execute("CREATE TRIGGER reject_shared_request_audit BEFORE INSERT ON audit_logs "
                       "WHEN NEW.action = 'request.updated' "
                       "BEGIN SELECT RAISE(ABORT, 'shared request audit failure'); END")
            db.commit()
    before = database_state(db_path)
    with app.test_request_context(headers=auth_headers):
        @require_permission('requests:write')
        def exercise():
            assert g.staff_user_id == 'test-staff-1'
            session = get_session()
            with transaction(session, write=True):
                row = session.get(SupportRequest, request_id)
                outer_transaction = session.get_transaction()
                module.apply_request_changes(session, row, {'priority': 'urgent', 'status': 'in_progress'})
                assert session.get_transaction() is outer_transaction
                assert row.priority == 'urgent'
                # A real second SQLite reader cannot see the caller's uncommitted changes.
                assert database_state(db_path) == before
                raise RuntimeError('later caller failure')
        if failure == 'audit-failure':
            with pytest.raises(IntegrityError, match='shared request audit failure'):
                exercise()
        else:
            with pytest.raises(RuntimeError, match='later caller failure'):
                exercise()
        assert not get_session().in_transaction()
    assert database_state(db_path) == before


def test_shared_mutation_preserves_privacy_and_no_op_versions(
    app, authorised_client, auth_headers, valid_payload, db_path,
):
    module = request_service_module()
    created = authorised_client.post('/api/requests', json=valid_payload).get_json()
    with app.test_request_context(headers=auth_headers):
        @require_permission('requests:write')
        def exercise():
            session = get_session()
            with transaction(session, write=True):
                row = session.get(SupportRequest, created['id'])
                module.apply_request_changes(session, row, {'priority': 'medium'})
                assert row.updated_at == created['updated_at']
                module.apply_request_changes(session, row, {'resident_name': 'Fictional Changed Resident'})
                assert row.created_at == created['created_at']
        exercise()
    events = database_state(db_path)['audit_logs']
    assert len(events) == 1
    assert events[0]['before_json'] is None
    assert json.loads(events[0]['after_json']) == {'changed_fields': ['resident_name']}
    assert 'Fictional Changed Resident' not in json.dumps(events)


def test_shared_mutation_rejects_missing_caller_transaction(app):
    module = request_service_module()
    with app.app_context():
        with pytest.raises(RuntimeError, match='transaction'):
            module.apply_request_changes(get_session(), SupportRequest(), {'priority': 'high'})
