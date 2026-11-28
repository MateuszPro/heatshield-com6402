"""Refuse unsafe JWT configuration outside explicit testing.

All credentials are fictional, including the publicly documented placeholder.
Startup and authenticated operations must refuse unsafe configuration.
No real environment secret is inspected or printed.
"""

from pathlib import Path
import re
from types import SimpleNamespace

import jwt
import pytest
from jwt.warnings import InsecureKeyLengthWarning

from backend.heatshield_api import create_app
from auth_helpers import staff_headers
from db_helpers import database_state


FICTIONAL_STRONG_SECRET = 'fictional-shared-testing-key-7c3b9510e8a42d6f9b107cea'
PUBLIC_PLACEHOLDER = 'replace-with-a-separate-shared-api-secret'
UNSAFE_SECRETS = [
    pytest.param(None, id='missing'),
    pytest.param('', id='empty'),
    pytest.param('   ', id='whitespace'),
    pytest.param('fictional-short-key', id='too-short'),
    pytest.param(PUBLIC_PLACEHOLDER, id='documented-placeholder'),
]


@pytest.mark.parametrize('secret', UNSAFE_SECRETS)
@pytest.mark.parametrize('debug', [False, True], ids=['normal', 'local-debug'])
def test_non_testing_flask_startup_refuses_unsafe_jwt_configuration(tmp_path, secret, debug):
    """An operator mistake should be rejected before creating business storage."""
    path = tmp_path / 'fictional_config.sqlite3'
    app = None
    try:
        with pytest.raises((ValueError, RuntimeError), match='(?i)(jwt|secret|authentication)'):
            app = create_app({'TESTING': False, 'DEBUG': debug,
                              'DATABASE': str(path), 'API_JWT_SECRET': secret})
        assert not path.exists()
    finally:
        if app is not None:
            app.extensions['heatshield_engine'].dispose()


@pytest.mark.parametrize('secret', ['fictional-short-key', PUBLIC_PLACEHOLDER],
                         ids=['predictable-short-key', 'public-placeholder'])
def test_predictable_non_testing_keys_cannot_authorise_forged_writes(tmp_path, valid_payload, secret):
    """Knowing a configured public/weak key must not permit arbitrary staff claims."""
    path = tmp_path / 'fictional_forged_write.sqlite3'
    try:
        app = create_app({'TESTING': False, 'DEBUG': False,
                          'DATABASE': str(path), 'API_JWT_SECRET': secret})
    except (ValueError, RuntimeError) as error:
        # Startup refusal is required; a runtime refusal is also safe.
        assert re.search(r'jwt|secret|authentication', str(error), re.IGNORECASE)
        assert not path.exists()
        return
    try:
        before = database_state(path)
        forged = staff_headers(app, 'invented-fictional-administrator', ['requests:write'])
        response = app.test_client().post('/api/requests', json=valid_payload, headers=forged)
        after = database_state(path)
        assert response.status_code in (401, 503), 'Unsafe configuration accepted forged staff permissions'
        assert after == before
    finally:
        app.extensions['heatshield_engine'].dispose()


@pytest.mark.parametrize('secret', [None, ''], ids=['missing', 'empty'])
def test_missing_key_already_refuses_authentication_without_writes(app, db_path, secret):
    """Retain the existing 503 distinction from invalid credentials (401)."""
    app.config['API_JWT_SECRET'] = secret
    before = database_state(db_path)
    response = app.test_client().get('/api/requests', headers={'Authorization': 'Bearer fictional-invalid-token'})
    assert response.status_code == 503
    assert response.get_json() == {'error': {
        'code': 'auth_unavailable', 'message': 'Authentication is not configured.',
    }}
    assert database_state(db_path) == before


def test_explicit_flask_testing_can_use_a_fictional_short_key(tmp_path, valid_payload):
    """A documented testing exception must not be inferred merely from DEBUG."""
    app = create_app({'TESTING': True, 'DATABASE': str(tmp_path / 'fictional_testing.sqlite3'),
                      'API_JWT_SECRET': 'fictional-test-key'})
    try:
        with pytest.warns(InsecureKeyLengthWarning, match='below the minimum recommended length of 32 bytes'):
            headers = staff_headers(app, 'fictional-staff', ['requests:read', 'requests:write'])
        with pytest.warns(InsecureKeyLengthWarning, match='below the minimum recommended length of 32 bytes'):
            response = app.test_client().post('/api/requests', json=valid_payload, headers=headers)
        assert response.status_code == 201
    finally:
        app.extensions['heatshield_engine'].dispose()


@pytest.fixture
def django_issuer(monkeypatch):
    """Load the real issuer with fictional settings and no Django database access."""
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / 'frontend'))
    monkeypatch.setenv('DJANGO_SETTINGS_MODULE', 'config.settings')
    monkeypatch.setenv('DJANGO_SECRET_KEY', 'fictional-django-secret-for-security-tests')
    import django
    django.setup()
    from config.api_tokens import issue_api_token
    groups = SimpleNamespace(values_list=lambda *args, **kwargs: ['HeatShield Request Editors'])
    user = SimpleNamespace(is_authenticated=True, is_active=True, is_staff=True,
                           pk='fictional-staff-42', groups=groups)
    return issue_api_token, user


@pytest.mark.parametrize('secret', UNSAFE_SECRETS)
def test_django_issuer_refuses_unsafe_jwt_configuration(django_issuer, secret):
    """Do not issue production-shaped tokens using short or public keys."""
    from django.core.exceptions import ImproperlyConfigured
    from django.test import override_settings
    issuer, user = django_issuer
    with override_settings(DEBUG=False, HEATSHIELD_API_JWT_SECRET=secret):
        with pytest.raises(ImproperlyConfigured, match='(?i)(jwt|secret|authentication)'):
            issuer(user)


def test_strong_fictional_key_preserves_django_to_flask_integration(
    django_issuer, tmp_path, valid_payload,
):
    from django.test import override_settings
    issuer, user = django_issuer
    path = tmp_path / 'fictional_integration.sqlite3'
    with override_settings(DEBUG=False, HEATSHIELD_API_JWT_SECRET=FICTIONAL_STRONG_SECRET):
        token = issuer(user)
    claims = jwt.decode(token, FICTIONAL_STRONG_SECRET, algorithms=['HS256'],
                        issuer='heatshield-django', audience='heatshield-flask')
    assert claims['sub'] == user.pk
    assert claims['exp'] - claims['iat'] == 300
    assert claims['permissions'] == ['requests:read', 'requests:write']
    app = create_app({'TESTING': False, 'DEBUG': False, 'DATABASE': str(path),
                      'API_JWT_SECRET': FICTIONAL_STRONG_SECRET})
    try:
        response = app.test_client().post('/api/requests', json=valid_payload,
                                          headers={'Authorization': 'Bearer ' + token})
        assert response.status_code == 201
        stored = database_state(path)
        assert len(stored['support_requests']) == 1
        assert stored['audit_logs'] == []
    finally:
        app.extensions['heatshield_engine'].dispose()
