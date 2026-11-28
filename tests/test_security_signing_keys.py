"""Boundary checks for shared signing-key validation and safe failures.

Credentials are fictional and subprocesses receive isolated database paths.
Separate authentication-contract tests also exercise real Flask requests.
"""

import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest
from django.core.exceptions import ImproperlyConfigured

from backend.heatshield_api import create_app
from backend.signing_keys import SigningKeyError, validate_signing_key
from frontend.config import api_tokens
from auth_helpers import staff_headers
from db_helpers import database_state


FICTIONAL_KEY = "fictional-shared-signing-key-for-tests-9f712a6c"
INVALID_KEYS = [
    pytest.param(None, id="missing"),
    pytest.param("", id="empty"),
    pytest.param(" \t\n", id="blank"),
    pytest.param(123, id="integer"),
    pytest.param(True, id="boolean"),
    pytest.param(b"fictional-bytes-key-with-at-least-32-bytes", id="bytes"),
    pytest.param(["fictional-key"], id="list"),
    pytest.param("f" * 31, id="31-ascii-bytes"),
    pytest.param("\u0142" * 15, id="30-utf8-bytes"),
    pytest.param("fictional-invalid-unicode-" + "\ud800" * 32, id="surrogate"),
    pytest.param("replace-with-a-separate-shared-api-secret", id="api-placeholder"),
    pytest.param("replace-with-a-unique-django-secret", id="django-placeholder"),
    pytest.param(" REPLACE-WITH-A-SEPARATE-SHARED-API-SECRET ",
                 id="padded-casefolded-placeholder"),
]


@pytest.mark.parametrize("secret", INVALID_KEYS)
def test_shared_key_validation_rejects_invalid_values_without_disclosure(secret):
    with pytest.raises(SigningKeyError) as error:
        validate_signing_key(secret)
    assert str(error.value) == (
        "JWT signing secret must be a non-blank string containing at least "
        "32 UTF-8 bytes and must not be a documented placeholder."
    )


@pytest.mark.parametrize("secret", [
    pytest.param("f" * 32, id="32-ascii-bytes"),
    pytest.param("\u0142" * 16, id="32-utf8-bytes"),
    pytest.param(FICTIONAL_KEY, id="long-fictional-key"),
    pytest.param(" " + FICTIONAL_KEY + " ", id="preserves-original-key"),
])
def test_shared_key_validation_uses_utf8_bytes_without_changing_valid_keys(secret):
    assert validate_signing_key(secret) == secret


@pytest.mark.parametrize("testing", [False, 1, "true"], ids=["false", "integer", "string"])
def test_only_explicit_boolean_testing_allows_short_fictional_keys(tmp_path, testing):
    path = tmp_path / "fictional-testing-setting.sqlite3"
    with pytest.raises(SigningKeyError):
        create_app({"TESTING": testing, "DEBUG": True, "DATABASE": str(path),
                    "API_JWT_SECRET": "fictional-short-key"})
    assert not path.exists()


@pytest.mark.parametrize("secret", INVALID_KEYS)
def test_runtime_key_changes_fail_closed_without_records_or_audit_events(
    app, db_path, valid_payload, secret,
):
    headers = staff_headers(app, "fictional-staff", ["requests:write"])
    app.config.update(TESTING=False, API_JWT_SECRET=secret)
    before = database_state(db_path)
    response = app.test_client().post("/api/requests", json=valid_payload, headers=headers)
    assert response.status_code == 503
    assert response.get_json() == {"error": {
        "code": "auth_unavailable", "message": "Authentication is not configured.",
    }}
    assert database_state(db_path) == before


def test_missing_bearer_header_keeps_401_precedence_with_invalid_runtime_key(app, db_path):
    app.config.update(TESTING=False, API_JWT_SECRET=None)
    before = database_state(db_path)
    response = app.test_client().get("/api/requests")
    assert response.status_code == 401
    assert response.get_json() == {"error": {
        "code": "unauthenticated", "message": "Staff authentication is required.",
    }}
    assert database_state(db_path) == before


@pytest.mark.parametrize("secret", INVALID_KEYS)
def test_django_debug_does_not_bypass_key_validation(monkeypatch, secret):
    monkeypatch.setattr(api_tokens, "settings", SimpleNamespace(
        DEBUG=True, TESTING=True, HEATSHIELD_API_JWT_SECRET=secret,
    ))
    groups = SimpleNamespace(values_list=lambda *args, **kwargs: [
        "HeatShield Request Editors",
    ])
    user = SimpleNamespace(is_authenticated=True, is_active=True, is_staff=True,
                           pk="fictional-staff", groups=groups)
    with pytest.raises(ImproperlyConfigured) as error:
        api_tokens.issue_api_token(user)
    assert str(error.value) == "HEATSHIELD_API_JWT_SECRET is not securely configured."


@pytest.mark.parametrize("entry_point", ["manage", "wsgi", "asgi"])
def test_standalone_django_entry_points_import_shared_utility_without_pythonpath(
    tmp_path, entry_point,
):
    """Deployment entry points must not rely on test-runner sys.path changes."""
    root = Path(__file__).resolve().parents[1]
    environment = os.environ.copy()
    environment.pop("PYTHONPATH", None)
    environment.update({
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHON_DOTENV_DISABLED": "1",
        "DJANGO_SECRET_KEY": "fictional-django-subprocess-secret-71ab",
        "HEATSHIELD_API_JWT_SECRET": FICTIONAL_KEY,
        "DJANGO_SETTINGS_MODULE": "config.settings",
        "DJANGO_DEBUG": "false",
        "DJANGO_DATABASE_PATH": str(tmp_path / "fictional-django.sqlite3"),
    })
    if entry_point == "manage":
        command = [sys.executable, "-B", "manage.py", "check"]
        expected = "System check identified no issues"
    else:
        command = [sys.executable, "-B", "-c",
                   f"import config.{entry_point}; print('Django entry point loaded')"]
        expected = "Django entry point loaded"
    result = subprocess.run(command, cwd=root / "frontend", env=environment,
                            capture_output=True, text=True, timeout=30, check=False)
    assert result.returncode == 0, result.stderr
    assert expected in result.stdout
    assert not (tmp_path / "fictional-django.sqlite3").exists()
