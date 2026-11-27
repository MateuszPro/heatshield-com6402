"""Unicode boundary tests using fictional data and real persistence.

Invalid client text should be a validation error, not a SQLite/UTF-8 failure.
Only AI output is controlled, using clearly labelled test_fixture responses.
"""

from copy import deepcopy

import pytest

from db_helpers import database_state
from test_ai_suggestion_review import DESCRIPTION, StaticAdapter, VALID_OUTPUT, saved_suggestions


@pytest.fixture(autouse=True)
def production_error_responses(app):
    """Observe HTTP failures without allowing a test exception to replace a response."""
    app.config.update(PROPAGATE_EXCEPTIONS=False, DEBUG=False)


def persisted_state(db_path):
    """Include AI rows as well as all the independently inspected business tables."""
    return {**database_state(db_path), 'ai_suggestions': saved_suggestions(db_path)}


@pytest.mark.parametrize('field, value', [
    pytest.param('resident_name', 'Fictional\ud800Resident', id='name-high-surrogate'),
    pytest.param('town_city', 'Fictional\udfffTown', id='town-low-surrogate'),
    pytest.param('area', 'Fictional\ud800Area', id='area-high-surrogate'),
])
@pytest.mark.parametrize('operation', ['create', 'update'])
def test_unpaired_surrogates_in_request_fields_are_validation_errors(
    authorised_client, make_request, valid_payload, db_path, field, value, operation,
):
    existing = make_request()
    before = persisted_state(db_path)
    if operation == 'create':
        response = authorised_client.post('/api/requests', json={**valid_payload, field: value})
    else:
        response = authorised_client.patch(f"/api/requests/{existing['id']}", json={field: value})
    # Verify persistence remains unchanged after rejected input.
    assert persisted_state(db_path) == before
    assert response.status_code == 400
    assert response.get_json()['error']['code'] == 'invalid_request'
    assert field in response.get_json()['error']['fields']


@pytest.mark.parametrize('value', ['Text\ud800tail', 'Text\udfffend', 'Text\x00tail'],
                         ids=['high-surrogate', 'low-surrogate', 'embedded-nul'])
def test_description_already_rejects_unpersistable_or_nul_text(
    authorised_client, make_request, db_path, value,
):
    existing = make_request(description=DESCRIPTION)
    before = persisted_state(db_path)
    response = authorised_client.patch(f"/api/requests/{existing['id']}", json={'description': value})
    assert response.status_code == 400
    assert response.get_json()['error']['code'] == 'invalid_request'
    assert 'description' in response.get_json()['error']['fields']
    assert persisted_state(db_path) == before


@pytest.mark.parametrize('field', ['summary', 'reason', 'support_option'])
@pytest.mark.parametrize('invalid_text', ['Fictional\ud800text', '\x00fictional text'],
                         ids=['unpaired-surrogate', 'leading-nul'])
def test_invalid_ai_text_is_rejected_before_database_persistence(
    app, authorised_client, make_request, db_path, field, invalid_text,
):
    existing = make_request(description=DESCRIPTION)
    output = deepcopy(VALID_OUTPUT)
    output[field] = invalid_text
    app.config['AI_ADAPTER'] = StaticAdapter(output)
    before = persisted_state(db_path)
    response = authorised_client.post('/api/ai/suggestions', json={'request_id': existing['id']})
    assert persisted_state(db_path) == before
    assert response.status_code == 502
    assert response.get_json()['error']['code'] == 'ai_invalid_response'
    assert field in response.get_json()['error']['fields']


@pytest.mark.parametrize('operation, field, value', [
    ('edit', 'support_option', 'Fictional\ud800staff option'),
    ('reject', 'reason', 'Fictional\udfffstaff reason'),
])
def test_unpaired_surrogates_in_staff_ai_text_are_validation_errors(
    app, authorised_client, make_request, db_path, operation, field, value,
):
    existing = make_request(description=DESCRIPTION)
    app.config['AI_ADAPTER'] = StaticAdapter(VALID_OUTPUT)
    created = authorised_client.post('/api/ai/suggestions', json={'request_id': existing['id']})
    assert created.status_code == 201
    suggestion = created.get_json()
    before = persisted_state(db_path)
    payload = {field: value, 'expected_edited_at': suggestion['edited_at']}
    path = f"/api/ai/suggestions/{suggestion['id']}"
    response = (authorised_client.patch(path, json=payload) if operation == 'edit'
                else authorised_client.post(path + '/reject', json=payload))
    assert persisted_state(db_path) == before
    assert response.status_code == 400
    assert response.get_json()['error']['code'] == 'invalid_request'
    assert field in response.get_json()['error']['fields']


@pytest.mark.parametrize('payload', [b'{"resident_name":"\xff"}', b'{"resident_name":"\xc3"}'],
                         ids=['invalid-utf8-byte', 'truncated-utf8-sequence'])
def test_malformed_utf8_json_is_rejected_without_database_changes(
    authorised_client, db_path, payload,
):
    before = persisted_state(db_path)
    response = authorised_client.post('/api/requests', data=payload, content_type='application/json')
    assert response.status_code == 400
    assert response.get_json()['error'] == {
        'code': 'invalid_request', 'message': 'Request body must be a JSON object.',
    }
    assert persisted_state(db_path) == before


def test_international_names_punctuation_and_multiline_descriptions_survive(
    authorised_client, valid_payload, db_path,
):
    values = {
        **valid_payload,
        'resident_name': "Łukasz O’Connor – Żółć",
        'town_city': 'Łódź',
        'area': 'Śródmieście / São Paulo',
        'description': 'Zażółć gęślą jaźń.\n第二行 — Montréal.\n\tFictional resident’s request.',
    }
    response = authorised_client.post('/api/requests', json=values)
    assert response.status_code == 201
    created = response.get_json()
    assert {field: created[field] for field in values} == values
    saved = persisted_state(db_path)['support_requests'][0]
    assert {field: saved[field] for field in values} == values
    detail = authorised_client.get(f"/api/requests/{created['id']}")
    assert detail.status_code == 200
    assert detail.get_json() == created
    found = authorised_client.get('/api/requests', query_string={'q': 'ŁÓDŹ'})
    assert found.status_code == 200
    assert found.get_json() == {'count': 1, 'results': [created]}


def test_international_ai_output_and_staff_multiline_text_remain_supported(
    app, authorised_client, make_request, db_path,
):
    existing = make_request(description='Prośba o chłodne miejsce.\nFictional request.')
    output = deepcopy(VALID_OUTPUT)
    output.update(summary='Zażółć gęślą jaźń — fictional summary.', reason='Chłodniejsze miejsce.',
                  support_option='Pracownik wybierze ośrodek.', missing_information=['Fictional Łódź area'])
    app.config['AI_ADAPTER'] = StaticAdapter(output)
    created = authorised_client.post('/api/ai/suggestions', json={'request_id': existing['id']})
    assert created.status_code == 201
    suggestion = created.get_json()
    for field, value in output.items():
        assert suggestion[field] == value
    option = 'Fictional staff note: Łódź.\nDruga linia — São Paulo.'
    edited = authorised_client.patch(f"/api/ai/suggestions/{suggestion['id']}", json={
        'support_option': option, 'expected_edited_at': None,
    })
    assert edited.status_code == 200
    assert edited.get_json()['staff_values']['support_option'] == option
    reason = 'Fictional reason — zażółć.\nDruga linia.'
    rejected = authorised_client.post(f"/api/ai/suggestions/{suggestion['id']}/reject", json={
        'reason': reason, 'expected_edited_at': edited.get_json()['edited_at'],
    })
    assert rejected.status_code == 200
    assert rejected.get_json()['rejection_reason'] == reason
    saved = saved_suggestions(db_path)[0]
    assert saved['staff_support_option'] == option
    assert saved['rejection_reason'] == reason
    assert persisted_state(db_path)['support_requests'][0]['updated_at'] == existing['updated_at']
