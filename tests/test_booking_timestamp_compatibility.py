"""Historical booking timestamps through real Flask operations.

Timezone-naive historical values mean UTC, as they do for support requests.
Only the clock is controlled; booking validation, persistence and auditing are
real. Fixture edits and independent inspection use isolated fictional databases.
"""

from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from sqlalchemy.exc import IntegrityError

from backend.heatshield_api.db import get_session
from backend.heatshield_api.seed import seed_cooling_centres
from db_helpers import database_state, get_db


@pytest.fixture
def historical_bookings(app, authorised_client, valid_payload):
    """Create fictional bookings through the API before installing old times."""
    with app.app_context():
        seed_cooling_centres(get_session())

    def book(centre_id=1):
        response = authorised_client.post('/api/requests', json=valid_payload)
        assert response.status_code == 201
        response = authorised_client.post('/api/bookings', json={
            'request_id': response.get_json()['id'], 'centre_id': centre_id,
        })
        assert response.status_code == 201
        return response.get_json()

    return book


def install_history(app, booking, timestamp, *, flagged=False, cancelled=False):
    """Simulate preserved historical text without exercising a repair path."""
    with app.app_context():
        db = get_db()
        db.execute(
            'UPDATE bookings SET created_at = ?, updated_at = ?, '
            'needs_reassignment = ?, status = ? WHERE id = ?',
            (timestamp, timestamp, int(flagged),
             'cancelled' if cancelled else 'active', booking['id']),
        )
        db.commit()


def state(db_path, client):
    """Inspect complete business rows independently and public availability."""
    result = database_state(db_path)
    response = client.get('/api/centres')
    assert response.status_code == 200
    result['availability'] = response.get_json()
    return result


def as_utc(value):
    """Interpret the original test value independently of the production helper."""
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def perform(client, operation, booking):
    if operation == 'cancel':
        return client.patch(f"/api/bookings/{booking['id']}", json={'status': 'cancelled'})
    if operation == 'reassign':
        return client.post(f"/api/bookings/{booking['id']}/reassign", json={'new_centre_id': 2})
    assert operation == 'close'
    return client.post(f"/api/centres/{booking['centre_id']}/close", json={})


TIMESTAMP_CASES = [
    pytest.param('2020-01-02T03:04:05', '2020-01-02T03:04:06.987654Z',
                 '2020-01-02T03:04:06.987Z', id='naive-forward'),
    pytest.param('2020-01-02T03:04:05.123456', '2020-01-02T03:04:05.123456Z',
                 '2020-01-02T03:04:05.124Z', id='naive-frozen-submillisecond'),
    pytest.param('2020-01-02T23:59:59.999999', '2019-12-31T00:00:00Z',
                 '2020-01-03T00:00:00.000Z', id='naive-backwards-midnight'),
    pytest.param('2020-01-02T03:04:05Z', '2020-01-02T03:04:06.987654Z',
                 '2020-01-02T03:04:06.987Z', id='utc-forward'),
    pytest.param('2020-01-02T03:04:05.123+00:00', '2020-01-02T03:04:05.123Z',
                 '2020-01-02T03:04:05.124Z', id='utc-offset-frozen'),
    pytest.param('2020-01-03T01:59:59.999999+02:00', '2019-12-31T00:00:00Z',
                 '2020-01-03T00:00:00.000Z', id='positive-offset-backwards-midnight'),
    pytest.param('2020-01-02T00:04:05.123456-03:00', '2020-01-02T03:04:05.123456Z',
                 '2020-01-02T03:04:05.124Z', id='negative-offset-frozen'),
    pytest.param('2020-01-02T03:04:05.123456Z', '2020-01-02T03:04:05.123999Z',
                 '2020-01-02T03:04:05.124Z', id='later-clock-same-millisecond'),
    pytest.param('2020-01-02T03:04:05Z', '2019-12-31T00:00:00Z',
                 '2020-01-02T03:04:05.001Z', id='utc-backwards'),
]


@pytest.mark.parametrize('operation', ['cancel', 'reassign', 'close'])
@pytest.mark.parametrize('historical, now, expected', TIMESTAMP_CASES)
def test_historical_booking_mutation_advances_only_its_version(
    app, authorised_client, db_path, historical_bookings,
    operation, historical, now, expected,
):
    """Changed bookings advance in UTC; identity and creation text survive exactly."""
    booking = historical_bookings()
    historical_bookings(2)  # An unrelated booking must remain byte-for-byte equal.
    install_history(app, booking, historical, flagged=operation == 'reassign')
    before = state(db_path, authorised_client)

    with patch('backend.timestamps.datetime', wraps=datetime) as clock:
        clock.now.return_value = as_utc(now)
        try:
            response = perform(authorised_client, operation, booking)
        except Exception:
            # A failed closure must not leave partial booking or audit changes.
            assert state(db_path, authorised_client) == before
            raise

    assert response.status_code == 200, response.get_json()
    after = state(db_path, authorised_client)
    original = before['bookings'][0]
    current = after['bookings'][0]
    changes = {'updated_at': expected}
    if operation == 'cancel':
        changes.update(status='cancelled', needs_reassignment=0)
    elif operation == 'reassign':
        changes.update(centre_id=2, needs_reassignment=0)
    else:
        changes.update(needs_reassignment=1)
    assert current == {**original, **changes}
    assert current['created_at'] == historical
    assert as_utc(current['updated_at']) > as_utc(historical)
    assert after['bookings'][1:] == before['bookings'][1:]
    assert after['support_requests'] == before['support_requests']
    assert after['duplicate_reviews'] == before['duplicate_reviews']
    expected_centres = [dict(row) for row in before['cooling_centres']]
    if operation == 'close':
        expected_centres[0]['is_open'] = 0
        assert response.get_json() == after['availability'][0]
    else:
        assert response.get_json() == current
    assert after['cooling_centres'] == expected_centres
    source_free, destination_free = [
        centre['available_places'] for centre in before['availability'][:2]
    ]
    assert [centre['available_places'] for centre in after['availability'][:2]] == {
        'cancel': [source_free + 1, destination_free],
        'reassign': [source_free + 1, destination_free - 1],
        'close': [0, destination_free],
    }[operation]
    assert after['audit_logs'][:len(before['audit_logs'])] == before['audit_logs']
    events = after['audit_logs'][len(before['audit_logs']):]
    assert [(event['action'], event['entity_id']) for event in events] == {
        'cancel': [('booking.cancelled', booking['id'])],
        'reassign': [('booking.reassigned', booking['id'])],
        'close': [('centre.closed', booking['centre_id']),
                  ('booking.reassignment_required', booking['id'])],
    }[operation]
    assert all(event['staff_user_id'] == 'test-staff-1' for event in events)


@pytest.mark.parametrize('historical', [
    '2020-01-02T03:04:05.123456', '2020-01-02T04:04:05.123456+01:00',
], ids=['naive', 'offset'])
def test_successive_booking_operations_advance_under_frozen_and_backwards_clocks(
    app, authorised_client, db_path, historical_bookings, historical,
):
    """Closure, reassignment and cancellation each advance the persisted version."""
    booking = historical_bookings()
    install_history(app, booking, historical)
    previous = as_utc(historical)
    with patch('backend.timestamps.datetime', wraps=datetime) as clock:
        for operation, now, expected in [
            ('close', '2020-01-02T03:04:05.123456Z', '2020-01-02T03:04:05.124Z'),
            ('reassign', '2020-01-02T03:04:05.123456Z', '2020-01-02T03:04:05.125Z'),
            ('cancel', '2019-12-31T00:00:00Z', '2020-01-02T03:04:05.126Z'),
        ]:
            clock.now.return_value = as_utc(now)
            response = perform(authorised_client, operation, booking)
            assert response.status_code == 200, response.get_json()
            persisted = database_state(db_path)['bookings'][0]
            assert persisted['updated_at'] == expected
            assert as_utc(persisted['updated_at']) > previous
            assert persisted['created_at'] == historical
            previous = as_utc(persisted['updated_at'])
    assert persisted['status'] == 'cancelled'
    assert persisted['centre_id'] == 2
    assert persisted['needs_reassignment'] == 0


@pytest.mark.parametrize('historical', [
    '2020-01-02T03:04:05.123456', '2020-01-02T04:04:05.123456+01:00',
], ids=['naive', 'offset'])
def test_reads_and_no_ops_do_not_normalise_historical_booking_text(
    app, authorised_client, db_path, historical_bookings, historical,
):
    """Read, cancelled, already-flagged and unrelated rows keep their exact times."""
    cancelled = historical_bookings()
    flagged = historical_bookings()
    unrelated = historical_bookings(2)
    install_history(app, cancelled, historical, cancelled=True)
    install_history(app, flagged, historical, flagged=True)
    install_history(app, unrelated, historical)
    before = state(db_path, authorised_client)
    for booking in (cancelled, flagged, unrelated):
        response = authorised_client.get(f"/api/bookings/{booking['id']}")
        assert response.status_code == 200
        assert response.get_json()['created_at'] == historical
        assert response.get_json()['updated_at'] == historical
    assert authorised_client.get('/api/bookings').status_code == 200
    assert perform(authorised_client, 'cancel', cancelled).status_code == 200
    assert state(db_path, authorised_client) == before

    assert perform(authorised_client, 'close', flagged).status_code == 200
    closed = state(db_path, authorised_client)
    assert closed['bookings'] == before['bookings']
    assert closed['support_requests'] == before['support_requests']
    assert [event['action'] for event in closed['audit_logs'][len(before['audit_logs']):]] == ['centre.closed']
    assert perform(authorised_client, 'close', flagged).status_code == 200
    assert state(db_path, authorised_client) == closed


@pytest.mark.parametrize('destination, error', [(1, 'invalid_reassignment'), (3, 'centre_closed')])
def test_rejected_reassignment_preserves_naive_history_and_audits(
    app, authorised_client, db_path, historical_bookings, destination, error,
):
    """Business rejection must not repair old text or produce successful audits."""
    booking = historical_bookings()
    install_history(app, booking, '2020-01-02T03:04:05.123456', flagged=True)
    before = state(db_path, authorised_client)
    response = authorised_client.post(f"/api/bookings/{booking['id']}/reassign", json={
        'new_centre_id': destination,
    })
    assert response.status_code == 409
    assert response.get_json()['error']['code'] == error
    assert state(db_path, authorised_client) == before


@pytest.mark.parametrize('operation', ['cancel', 'reassign', 'close'])
@pytest.mark.parametrize('historical', [
    '2020-01-02T03:04:05.123456', '2020-01-02T04:04:05.123456+01:00',
], ids=['naive', 'offset'])
def test_failed_audit_rolls_back_historical_booking_mutations(
    app, authorised_client, db_path, historical_bookings, operation, historical,
):
    """A real late audit failure restores timestamps, rows, capacity and history."""
    booking = historical_bookings()
    install_history(app, booking, historical, flagged=operation == 'reassign')
    failed_booking = booking
    if operation == 'close':
        failed_booking = historical_bookings()
        install_history(app, failed_booking, historical)
    action = {'cancel': 'booking.cancelled', 'reassign': 'booking.reassigned',
              'close': 'booking.reassignment_required'}[operation]
    # For closure this fails only after the centre and first booking were audited.
    with app.app_context():
        db = get_db()
        db.execute(f"""
            CREATE TRIGGER fail_historical_booking_audit BEFORE INSERT ON audit_logs
            WHEN NEW.action = '{action}' AND NEW.entity_id = {failed_booking['id']}
            BEGIN SELECT RAISE(ABORT, 'simulated historical booking audit failure'); END
        """)
        db.commit()
    before = state(db_path, authorised_client)

    with patch('backend.timestamps.datetime', wraps=datetime) as clock:
        clock.now.return_value = as_utc('2019-12-31T00:00:00Z')
        try:
            with pytest.raises(IntegrityError, match='simulated historical booking audit failure'):
                perform(authorised_client, operation, booking)
        finally:
            # Keep this assertion active even while naive values fail before audit.
            assert state(db_path, authorised_client) == before
