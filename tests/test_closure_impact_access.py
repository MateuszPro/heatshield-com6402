"""Exercise the simulation HTTP boundary with real signed staff claims."""

from unittest.mock import Mock

import jwt
import pytest

from auth_helpers import staff_headers
from backend.heatshield_api.seed import seed_cooling_centres
from backend.heatshield_api.db import get_session
from backend.heatshield_api.services.closure_impact_service import ClosureImpactService


URL = "/api/centres/1/closure-impact"
READS = ["bookings:read", "requests:read"]


@pytest.mark.parametrize("permissions", [[], READS[:1], READS[1:], ["centres:write"]])
def test_both_grants_precede_validation(app, client, permissions):
    response = client.get(
        URL + "?mode=open", headers=staff_headers(app, "staff", permissions)
    )
    assert response.status_code == 403
    assert response.json["error"]["code"] == "forbidden"
    assert response.cache_control.no_store


@pytest.mark.parametrize("token", ["", "Bearer malformed"])
def test_missing_or_invalid_token(client, token):
    response = client.get(URL, headers={"Authorization": token})
    assert response.status_code == 401
    assert response.cache_control.no_store


def test_single_verification_and_expiry(app, client, monkeypatch):
    headers = staff_headers(app, "fictional", READS)
    original = jwt.decode
    calls = []

    def counted(*args, **kwargs):
        calls.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(jwt, "decode", counted)
    response = client.get(URL, headers=headers)
    assert response.status_code == 404
    assert response.cache_control.no_store
    assert calls == [True]
    claims = {
        "sub": "fictional",
        "iat": 1,
        "exp": 2,
        "iss": "heatshield-django",
        "aud": "heatshield-flask",
        "permissions": READS,
    }
    expired = jwt.encode(claims, app.config["API_JWT_SECRET"], algorithm="HS256")
    assert (
        client.get(URL, headers={"Authorization": "Bearer " + expired}).status_code
        == 401
    )


@pytest.mark.parametrize(
    "path",
    [
        URL + "?priority=urgent",
        URL.replace("/1/", "/-1/"),
        URL.replace("/1/", "/9223372036854775808/"),
    ],
)
def test_rejects_invalid_input(authorised_client, path):
    response = authorised_client.get(path)
    assert response.status_code == 400
    assert response.cache_control.no_store


class UnreadableInput:
    def read(self, *args):
        pytest.fail("The simulator must never read the GET input stream")

    readinto = readline = readlines = __iter__ = read


@pytest.mark.parametrize(
    "framing",
    [
        {"CONTENT_LENGTH": "-1"},
        {"CONTENT_LENGTH": "invalid"},
        {"CONTENT_LENGTH": "0,0"},
        {"CONTENT_LENGTH": "+0"},
        {"CONTENT_LENGTH": " 0 "},
        {"CONTENT_LENGTH": "3"},
        {"wsgi.input_terminated": True},
        {"CONTENT_LENGTH": "", "wsgi.input_terminated": True},
        {"CONTENT_LENGTH": "0", "HTTP_TRANSFER_ENCODING": "chunked"},
        {"CONTENT_LENGTH": "0", "HTTP_TRANSFER_ENCODING": ""},
        {"HTTP_TRANSFER_ENCODING": "chunked", "wsgi.input_terminated": True},
    ],
)
def test_rejects_unsupported_framing_before_simulation(
    authorised_client, monkeypatch, framing
):
    simulate = Mock(return_value={})
    monkeypatch.setattr(ClosureImpactService, "simulate", simulate)
    response = authorised_client.get(
        URL, environ_overrides={"wsgi.input": UnreadableInput(), **framing}
    )
    assert response.status_code == 400
    assert response.json["error"]["code"] == "invalid_request"
    assert response.cache_control.no_store
    simulate.assert_not_called()


@pytest.mark.parametrize(
    "framing",
    [
        {},
        {"CONTENT_LENGTH": ""},
        {"CONTENT_LENGTH": "0"},
        {"CONTENT_LENGTH": "00"},
        {"CONTENT_LENGTH": "0", "wsgi.input_terminated": True},
    ],
)
def test_accepts_absent_and_zero_framing_without_reading(
    authorised_client, monkeypatch, framing
):
    simulate = Mock(return_value={})
    monkeypatch.setattr(ClosureImpactService, "simulate", simulate)
    response = authorised_client.get(
        URL, environ_overrides={"wsgi.input": UnreadableInput(), **framing}
    )
    assert response.status_code == 200
    assert response.cache_control.no_store
    simulate.assert_called_once_with(1)


@pytest.mark.parametrize("one_read_grant,status", [(False, 401), (True, 403)])
def test_malformed_framing_cannot_override_access_check(
    app, client, one_read_grant, status
):
    headers = staff_headers(app, "staff", READS[:1]) if one_read_grant else {}
    response = client.get(
        URL,
        headers=headers,
        environ_overrides={"wsgi.input": UnreadableInput(), "CONTENT_LENGTH": "-1"},
    )
    assert response.status_code == status
    assert response.cache_control.no_store


def test_success_and_method_error_have_no_store(app, authorised_client):
    with app.app_context():
        seed_cooling_centres(get_session())
    response = authorised_client.get(URL)
    assert response.status_code == 200
    assert response.cache_control.no_store
    assert response.json["advisory_only"] is True
    wrong = authorised_client.post(URL)
    assert wrong.status_code == 405
    assert wrong.cache_control.no_store


def test_serialised_size_and_elapsed_time_are_checked_before_success(
    app, authorised_client, monkeypatch
):
    from backend.heatshield_api.routes import centres

    with app.app_context():
        seed_cooling_centres(get_session())
    with monkeypatch.context() as context:
        context.setattr(centres, "MAX_RESPONSE_BYTES", 1)
        response = authorised_client.get(URL)
        assert response.status_code == 409
        assert response.json["error"]["code"] == "simulation_limit_exceeded"
        assert response.cache_control.no_store
    clock = iter((0, centres.WORK_SECONDS))
    monkeypatch.setattr(centres, "monotonic", lambda: next(clock))
    response = authorised_client.get(URL)
    assert response.status_code == 503
    assert response.json["error"]["code"] == "simulation_timeout"
    assert response.cache_control.no_store


def test_authentication_failure_cannot_be_cached(app, authorised_client):
    app.config["API_JWT_SECRET"] = None
    response = authorised_client.head(URL)
    assert response.status_code == 503
    assert response.cache_control.no_store


def test_misconfigured_permission_decorator_rejected():
    from backend.heatshield_api.auth import require_permission

    with pytest.raises(ValueError):
        require_permission("bookings:read", "")
