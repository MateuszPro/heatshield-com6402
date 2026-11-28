"""Production-style HTTP failures do not disclose fictional private audit data.

HTTP privacy and rollback remain intact when sanitised diagnostics replace raw
exception logging.
"""

import logging
import sqlite3

import pytest

from db_helpers import database_state, get_db


@pytest.mark.parametrize('failed_action', ['request.status_changed', 'request.updated'])
def test_production_error_response_hides_audit_failure_details_and_rolls_back(
    app, authorised_client, valid_payload, db_path, caplog, failed_action,
):
    created = authorised_client.post('/api/requests', json={
        **valid_payload, 'description': 'Fictional private description for privacy verification.',
    })
    assert created.status_code == 201
    request_id = created.get_json()['id']
    # Fault injection affects only this test-owned database and uses no real data.
    marker = 'fictional-private-audit-failure-marker'
    with app.app_context():
        db = get_db()
        db.execute(f"""
            CREATE TRIGGER reject_private_audit BEFORE INSERT ON audit_logs
            WHEN NEW.action = '{failed_action}'
            BEGIN SELECT RAISE(ABORT, '{marker}'); END
        """)
        db.commit()
    before = database_state(db_path)
    # Exercise the HTTP error page rather than TESTING's exception propagation.
    app.config.update(TESTING=False, DEBUG=False, PROPAGATE_EXCEPTIONS=False)
    with caplog.at_level(logging.ERROR):
        response = authorised_client.patch(f'/api/requests/{request_id}', json={
            'status': 'in_progress', 'resident_name': 'Another Fictional Resident',
        })

    assert response.status_code == 500
    failures = [record for record in caplog.records
                if getattr(record, 'failure_category', None) == 'database_integrity']
    assert failures, 'The actual SQLite integrity failure must remain diagnosable'
    assert all(record.sqlite_errorcode == sqlite3.SQLITE_CONSTRAINT_TRIGGER for record in failures)
    assert all(record.exc_info is None and record.exc_text is None for record in caplog.records)
    assert not any(isinstance(value, BaseException)
                   for record in caplog.records for value in vars(record).values())
    body = response.get_data(as_text=True)
    forbidden = (
        marker, 'Traceback', 'sqlalchemy', 'sqlite3', 'audit_logs',
        valid_payload['resident_name'], valid_payload['phone_number'],
        'Another Fictional Resident', 'Fictional private description',
    )
    assert all(value not in body for value in forbidden), 'HTTP error disclosed internal or private details'
    logged = '\n'.join(logging.Formatter('%(message)s').format(record) for record in caplog.records)
    assert all(value not in logged for value in forbidden), 'Diagnostic log disclosed internal or private details'
    assert database_state(db_path) == before
