"""Uncovered JWT boundary cases using only locally signed fictional credentials.

Existing request/booking access tests already cover expiry, wrong issuer/audience,
wrong signing keys and basic permissions. These cases extend, not replace, them.
Never print the generated token or actual environment configuration.
"""

import base64
import json
from datetime import datetime, timedelta, timezone

import jwt
import pytest

from db_helpers import database_state


def claims_for(app):
    now = datetime.now(timezone.utc)
    return {
        'sub': 'fictional-security-staff', 'iss': app.config['API_JWT_ISSUER'],
        'aud': app.config['API_JWT_AUDIENCE'], 'iat': now,
        'exp': now + timedelta(minutes=5), 'permissions': ['requests:write'],
    }


def exercise_token(app, db_path, valid_payload, claims, *, algorithm='HS256', tamper=False):
    before = database_state(db_path)
    token = jwt.encode(claims, None if algorithm == 'none' else app.config['API_JWT_SECRET'],
                       algorithm=algorithm)
    if tamper:
        header, body, signature = token.split('.')
        payload = json.loads(base64.urlsafe_b64decode(body + '=' * (-len(body) % 4)))
        payload['sub'] = 'different-fictional-staff'
        encoded = base64.urlsafe_b64encode(json.dumps(payload).encode()).rstrip(b'=').decode()
        token = '.'.join((header, encoded, signature))
    try:
        response = app.test_client().post('/api/requests', json=valid_payload,
                                          headers={'Authorization': 'Bearer ' + token})
    finally:
        assert database_state(db_path) == before
    return response


@pytest.mark.parametrize('missing', ['sub', 'iss', 'aud', 'iat', 'exp', 'permissions'])
def test_missing_required_authentication_claim_is_rejected(app, db_path, valid_payload, missing):
    claims = claims_for(app)
    del claims[missing]
    response = exercise_token(app, db_path, valid_payload, claims)
    assert response.status_code == 401
    assert response.get_json()['error']['code'] == 'unauthenticated'


@pytest.mark.parametrize('subject', ['', '   ', 42, ['fictional-staff']],
                         ids=['empty', 'whitespace', 'integer', 'list'])
def test_invalid_staff_identity_is_rejected(app, db_path, valid_payload, subject):
    claims = {**claims_for(app), 'sub': subject}
    response = exercise_token(app, db_path, valid_payload, claims)
    assert response.status_code == 401
    assert response.get_json()['error']['code'] == 'unauthenticated'


@pytest.mark.parametrize('permissions', [None, 'requests:write', {'requests:write': True},
                                        [1], ['requests:write', None]],
                         ids=['null', 'string', 'mapping', 'integer-item', 'mixed-items'])
def test_malformed_permissions_are_rejected(app, db_path, valid_payload, permissions):
    claims = {**claims_for(app), 'permissions': permissions}
    response = exercise_token(app, db_path, valid_payload, claims)
    assert response.status_code == 401
    assert response.get_json()['error']['code'] == 'unauthenticated'


@pytest.mark.parametrize('permissions', [[], ['unknown:permission']], ids=['empty', 'unknown'])
def test_well_formed_but_insufficient_permissions_remain_forbidden(
    app, db_path, valid_payload, permissions,
):
    response = exercise_token(app, db_path, valid_payload,
                              {**claims_for(app), 'permissions': permissions})
    assert response.status_code == 403
    assert response.get_json()['error']['code'] == 'forbidden'


@pytest.mark.parametrize('algorithm', ['HS384', 'none'], ids=['unsupported-hmac', 'unsigned'])
def test_unapproved_signing_algorithms_are_rejected(app, db_path, valid_payload, algorithm):
    if algorithm == 'HS384':
        # Satisfy HS384's key length so only the unsupported algorithm is tested.
        app.config['API_JWT_SECRET'] = 'fictional-hs384-signing-key-for-algorithm-rejection-only-0123456789'
    response = exercise_token(app, db_path, valid_payload, claims_for(app), algorithm=algorithm)
    assert response.status_code == 401
    assert response.get_json()['error']['code'] == 'unauthenticated'


def test_payload_tampering_invalidates_the_signature(app, db_path, valid_payload):
    response = exercise_token(app, db_path, valid_payload, claims_for(app), tamper=True)
    assert response.status_code == 401
    assert response.get_json()['error']['code'] == 'unauthenticated'


@pytest.mark.parametrize('claim, invalid', [('iat', []), ('exp', {}), ('nbf', [])])
def test_malformed_numeric_dates_return_401_instead_of_internal_errors(
    app, db_path, valid_payload, claim, invalid,
):
    """Even correctly signed malformed issuer data must be an auth rejection."""
    response = exercise_token(app, db_path, valid_payload,
                              {**claims_for(app), claim: invalid})
    assert response.status_code == 401
    assert response.get_json()['error']['code'] == 'unauthenticated'
