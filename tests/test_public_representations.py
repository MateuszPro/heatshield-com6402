"""Public fields are API contracts, independent of generic ORM serialisation.

The optional internal-field fixture simulates a future expansion of generic ORM
output without changing metadata or SQLite schema. Its failures describe the
unimplemented projection boundary, not a currently exposed production field.
"""

import pytest

from backend.heatshield_api.db import get_session, transaction
from backend.heatshield_api.models import Base, CoolingCentre
from backend.heatshield_api.seed import seed_cooling_centres
from db_helpers import database_state
from test_duplicate_reviews import decide, review_body


REQUEST_FIELDS = {
    'id', 'resident_name', 'phone_number', 'town_city', 'area', 'category',
    'status', 'priority', 'created_at', 'updated_at', 'description',
    # US10c agreed contract: the description version and the latest emergency flag.
    'description_revision', 'emergency',
}
BOOKING_FIELDS = {
    'id', 'request_id', 'centre_id', 'status', 'needs_reassignment',
    'created_at', 'updated_at',
}
CENTRE_FIELDS = {
    'id', 'name', 'capacity', 'is_open', 'available_places', 'area', 'opening_hours', 'is_archived',
    "address",
    "postcode",
    "latitude",
    "longitude",
    "location_source",
}
REVIEW_FIELDS = {
    'id', 'request_id_low', 'request_id_high', 'version_low', 'version_high',
    'decision', 'staff_user_id', 'created_at',
}


@pytest.fixture(params=[False, True], ids=['current-model-output', 'extra-internal-model-field'])
def internal_model_field(request, monkeypatch):
    if request.param:
        original = Base.as_dict

        def extended_output(row):
            return {**original(row), 'internal_test_marker': 'fictional-private-value'}

        monkeypatch.setattr(Base, 'as_dict', extended_output)


@pytest.fixture
def centres(app):
    with app.app_context():
        seed_cooling_centres(get_session())


def assert_public(row, fields):
    assert set(row) == fields
    assert type(row['id']) is int
    assert 'internal_test_marker' not in row
    assert 'deleted_at' not in row
    assert 'opens_at_minutes' not in row
    assert 'closes_at_minutes' not in row
    for field in fields & {'created_at', 'updated_at', 'version_low', 'version_high'}:
        assert type(row[field]) is str


@pytest.mark.parametrize('description', [None, 'Fictional request description'])
def test_request_public_fields_survive_create_read_update_and_no_op(
    authorised_client, valid_payload, db_path, internal_model_field, description,
):
    response = authorised_client.post('/api/requests', json={
        **valid_payload, 'description': description,
    })
    assert response.status_code == 201
    created = response.get_json()
    assert_public(created, REQUEST_FIELDS)
    assert created['description'] == description
    assert response.headers['Location'] == f"/api/requests/{created['id']}"

    detail = authorised_client.get(f"/api/requests/{created['id']}")
    assert detail.status_code == 200
    assert detail.get_json() == created
    assert detail.headers['Cache-Control'] == 'no-store'
    listing = authorised_client.get('/api/requests')
    assert listing.status_code == 200
    assert listing.get_json() == {'count': 1, 'results': [created]}

    updated = authorised_client.patch(f"/api/requests/{created['id']}", json={'priority': 'high'})
    assert updated.status_code == 200
    saved = updated.get_json()
    assert_public(saved, REQUEST_FIELDS)
    assert saved['description'] == description
    assert saved['created_at'] == created['created_at']
    before = database_state(db_path)
    repeated = authorised_client.patch(f"/api/requests/{created['id']}", json={'priority': 'high'})
    assert repeated.status_code == 200
    assert repeated.get_json() == saved
    assert database_state(db_path) == before


def test_booking_public_fields_survive_all_management_responses(
    authorised_client, valid_payload, centres, db_path, internal_model_field,
):
    request = authorised_client.post('/api/requests', json=valid_payload)
    assert request.status_code == 201
    response = authorised_client.post('/api/bookings', json={
        'request_id': request.get_json()['id'], 'centre_id': 1,
    })
    assert response.status_code == 201
    created = response.get_json()
    assert_public(created, BOOKING_FIELDS)
    assert type(created['needs_reassignment']) is bool
    assert authorised_client.get('/api/bookings').get_json() == [created]
    assert authorised_client.get(f"/api/bookings/{created['id']}").get_json() == created

    assert authorised_client.post('/api/centres/1/close').status_code == 200
    reassigned = authorised_client.post(f"/api/bookings/{created['id']}/reassign", json={
        'new_centre_id': 2,
    })
    assert reassigned.status_code == 200
    assert_public(reassigned.get_json(), BOOKING_FIELDS)
    assert reassigned.get_json()['needs_reassignment'] is False
    cancelled = authorised_client.patch(f"/api/bookings/{created['id']}", json={'status': 'cancelled'})
    assert cancelled.status_code == 200
    assert_public(cancelled.get_json(), BOOKING_FIELDS)
    assert cancelled.get_json()['created_at'] == created['created_at']
    before = database_state(db_path)
    repeated = authorised_client.patch(f"/api/bookings/{created['id']}", json={'status': 'cancelled'})
    assert repeated.status_code == 200
    assert repeated.get_json() == cancelled.get_json()
    assert database_state(db_path) == before


@pytest.mark.parametrize('area, hours', [('Bolton', '09:00-18:00'), (None, None)])
def test_centre_public_fields_keep_nullable_values_and_live_availability(
    app, authorised_client, valid_payload, centres, internal_model_field, area, hours,
):
    with app.app_context():
        session = get_session()
        with transaction(session, write=True):
            centre = session.get(CoolingCentre, 1)
            centre.area, centre.opening_hours = area, hours

    response = authorised_client.get('/api/centres/1')
    assert response.status_code == 200
    centre = response.get_json()
    assert_public(centre, CENTRE_FIELDS)
    assert centre['area'] == area
    assert centre['opening_hours'] == hours
    assert type(centre['is_open']) is bool
    assert type(centre['capacity']) is int
    assert centre['available_places'] == 10
    assert authorised_client.get('/api/centres').get_json()[0] == centre

    request = authorised_client.post('/api/requests', json=valid_payload)
    assert request.status_code == 201
    booking = authorised_client.post('/api/bookings', json={
        'request_id': request.get_json()['id'], 'centre_id': 1,
    })
    assert booking.status_code == 201
    assert authorised_client.get('/api/centres/1').get_json() == {**centre, 'available_places': 9}
    closed = authorised_client.post('/api/centres/1/close')
    assert closed.status_code == 200
    assert closed.get_json() == {**centre, 'is_open': False, 'available_places': 0}


def test_duplicate_review_public_fields_preserve_replay_and_history_only_current_flag(
    authorised_client, valid_payload, db_path, internal_model_field,
):
    responses = [authorised_client.post('/api/requests', json=valid_payload) for _ in range(2)]
    assert all(response.status_code == 201 for response in responses)
    source, candidate = [response.get_json() for response in responses]
    response = decide(authorised_client, source, candidate)
    assert response.status_code == 201
    review = response.get_json()
    assert_public(review, REVIEW_FIELDS)
    assert review['version_low'] == source['updated_at']
    assert review['version_high'] == candidate['updated_at']
    assert review['staff_user_id'] == 'test-staff-1'

    before = database_state(db_path)
    replay = decide(authorised_client, source, candidate)
    assert replay.status_code == 200
    assert replay.get_json() == review
    assert database_state(db_path) == before
    history = authorised_client.get(f"/api/requests/{source['id']}/duplicate-reviews")
    assert history.status_code == 200
    current = history.get_json()['reviews'][0]
    assert_public(current, REVIEW_FIELDS | {'is_current'})
    assert current == {**review, 'is_current': True}

    updated = authorised_client.patch(f"/api/requests/{source['id']}", json={'priority': 'high'})
    assert updated.status_code == 200
    history = authorised_client.get(f"/api/requests/{source['id']}/duplicate-reviews").get_json()
    assert history['request_updated_at'] == updated.get_json()['updated_at']
    assert history['reviews'] == [{**review, 'is_current': False}]
    # A historical retry still returns only the original decision fields.
    replay = authorised_client.post(f"/api/requests/{source['id']}/duplicate-reviews", json=review_body(source, candidate))
    assert replay.status_code == 200
    assert replay.get_json() == review
