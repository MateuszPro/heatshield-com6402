"""Unicode validation boundaries and international-text compatibility."""

from copy import deepcopy

import pytest

from backend.heatshield_api.db import get_session
from backend.heatshield_api.errors import ApplicationError
from backend.heatshield_api.services.request_service import RequestService
from test_ai_suggestion_review import DESCRIPTION, StaticAdapter, VALID_OUTPUT, saved_suggestions
from test_security_unicode import persisted_state


@pytest.mark.parametrize('item', ['Fictional\ud800item', 'Fictional\udfffitem', 'Fictional\x00item'],
                         ids=['high-surrogate', 'low-surrogate', 'embedded-nul'])
def test_invalid_ai_missing_information_items_are_rejected_before_saving(
    app, authorised_client, make_request, db_path, item,
):
    existing = make_request(description=DESCRIPTION)
    output = deepcopy(VALID_OUTPUT)
    output['missing_information'] = ['Valid fictional item', item]
    app.config['AI_ADAPTER'] = StaticAdapter(output)
    before = persisted_state(db_path)

    response = authorised_client.post('/api/ai/suggestions', json={'request_id': existing['id']})

    assert response.status_code == 502
    assert response.get_json()['error']['code'] == 'ai_invalid_response'
    assert set(response.get_json()['error']['fields']) == {'missing_information'}
    assert persisted_state(db_path) == before


@pytest.mark.parametrize('value', ['\x00Fictional text', 'Fictional\x00text'],
                         ids=['leading-nul', 'embedded-nul'])
@pytest.mark.parametrize('operation, field', [('edit', 'support_option'), ('reject', 'reason')])
def test_staff_ai_nul_text_is_rejected_without_a_decision_or_audit(
    app, authorised_client, make_request, db_path, operation, field, value,
):
    existing = make_request(description=DESCRIPTION)
    app.config['AI_ADAPTER'] = StaticAdapter(VALID_OUTPUT)
    created = authorised_client.post('/api/ai/suggestions', json={'request_id': existing['id']})
    assert created.status_code == 201
    suggestion = created.get_json()
    before = persisted_state(db_path)
    path = f"/api/ai/suggestions/{suggestion['id']}"
    payload = {field: value, 'expected_edited_at': None}

    response = (authorised_client.patch(path, json=payload) if operation == 'edit'
                else authorised_client.post(path + '/reject', json=payload))

    assert response.status_code == 400
    assert response.get_json()['error']['code'] == 'invalid_request'
    assert response.get_json()['error']['fields'] == {field: 'Must not contain NUL characters.'}
    assert persisted_state(db_path) == before


@pytest.mark.parametrize('parameter', ['q', 'area'])
def test_search_rejects_encoded_nul_without_querying_or_changing_records(
    authorised_client, make_request, db_path, parameter,
):
    make_request()
    before = persisted_state(db_path)
    response = authorised_client.get('/api/requests', query_string={parameter: 'Fictional\x00area'})
    assert response.status_code == 400
    assert response.get_json()['error'] == {
        'code': 'invalid_request', 'message': 'Some search or filter parameters are invalid.',
        'fields': {parameter: 'Must not contain NUL characters.'},
    }
    assert persisted_state(db_path) == before


@pytest.mark.parametrize('parameter', ['q', 'area'])
@pytest.mark.parametrize('value', ['Fictional\ud800area', 'Fictional\udfffarea'],
                         ids=['high-surrogate', 'low-surrogate'])
def test_service_search_rejects_unencodable_text_before_sql(
    app, authorised_client, make_request, db_path, parameter, value,
):
    """Protect the parsed-value boundary without inventing invalid HTTP decoding."""
    make_request()
    before = persisted_state(db_path)
    with app.app_context():
        with pytest.raises(ApplicationError) as rejected:
            RequestService().list_requests({parameter: [value]})
        assert rejected.value.http_status == 400
        assert rejected.value.code == 'invalid_request'
        assert rejected.value.fields == {parameter: 'Must contain valid Unicode text.'}
        assert not get_session().in_transaction()
    assert persisted_state(db_path) == before


def test_emoji_non_latin_and_multiline_text_preserve_response_and_storage(
    app, authorised_client, make_request, db_path,
):
    description = 'Fictional prośba — 李.\n\tChłodne miejsce 🏠.\r\nDruga linia.'
    existing = make_request(
        resident_name='Żaneta 李 – O’Connor 👩🏽‍💻', town_city='Łódź',
        area='Fictional Śródmieście 🌳', description=description,
    )
    assert existing['description'] == description
    assert existing['resident_name'] == 'Żaneta 李 – O’Connor 👩🏽‍💻'
    output = deepcopy(VALID_OUTPUT)
    output.update(summary='Fictional summary 🌳 — 李.', reason='Fictional reason — Łódź 🏠.',
                  support_option='Fictional option 👩🏽‍💻.', missing_information=['Fictional item 🌳 李'])
    app.config['AI_ADAPTER'] = StaticAdapter(output)
    created = authorised_client.post('/api/ai/suggestions', json={'request_id': existing['id']})
    assert created.status_code == 201
    suggestion = created.get_json()
    assert {field: suggestion[field] for field in output} == output
    option = 'Fictional 🌳 option.\nDruga linia — 李.\tZażółć.'
    edited = authorised_client.patch(f"/api/ai/suggestions/{suggestion['id']}", json={
        'support_option': option, 'expected_edited_at': None,
    })
    assert edited.status_code == 200
    assert edited.get_json()['staff_values']['support_option'] == option
    reason = 'Fictional 🌳 reason.\r\nDruga linia — 李.'
    rejected = authorised_client.post(f"/api/ai/suggestions/{suggestion['id']}/reject", json={
        'reason': reason, 'expected_edited_at': edited.get_json()['edited_at'],
    })
    assert rejected.status_code == 200
    assert rejected.get_json()['rejection_reason'] == reason
    stored = saved_suggestions(db_path)[0]
    assert stored['staff_support_option'] == option
    assert stored['rejection_reason'] == reason
    assert persisted_state(db_path)['support_requests'][0]['description'] == description


def test_unicode_description_keeps_character_limit_and_nullable_policy(
    authorised_client, make_request, db_path,
):
    existing = make_request(description='🏠' * 2000)
    assert existing['description'] == '🏠' * 2000
    before = persisted_state(db_path)
    url = f"/api/requests/{existing['id']}"
    oversized = authorised_client.patch(url, json={'description': '🏠' * 2001})
    assert oversized.status_code == 400
    assert oversized.get_json()['error']['fields'] == {
        'description': 'description must be 2000 characters or fewer.',
    }
    assert persisted_state(db_path) == before
    blank = authorised_client.patch(url, json={'description': ' \t\r\n '})
    assert blank.status_code == 200
    assert blank.get_json()['description'] is None
    unchanged = persisted_state(db_path)
    null = authorised_client.patch(url, json={'description': None})
    assert null.status_code == 200
    assert null.get_json() == blank.get_json()
    assert persisted_state(db_path) == unchanged
