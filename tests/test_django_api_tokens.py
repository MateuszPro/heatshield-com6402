
# This file tests Django's booking authentication tokens.
# It checks staff permissions, token expiry and rejected users.
# It verifies that Flask accepts a valid Django-issued token.
# Tests use fictional staff accounts and a test-only secret.

from types import SimpleNamespace

import jwt
import pytest

from django.core.exceptions import ImproperlyConfigured, PermissionDenied
from frontend.config import api_tokens


TEST_SECRET = "test-only-" + "a" * 48


class FakeGroups:
    """Provide fictional Django group memberships."""

    def __init__(self, names):
        self.names = names

    def values_list(self, field, flat=False):
        return self.names


class FakeUser:
    """Represent a fictional Django staff account."""

    def __init__(
        self,
        groups=("HeatShield Booking Editors",),
        pk=7,
        is_authenticated=True,
        is_active=True,
        is_staff=True,
    ):
        self.pk = pk
        self.is_authenticated = is_authenticated
        self.is_active = is_active
        self.is_staff = is_staff
        self.groups = FakeGroups(groups)


@pytest.fixture(autouse=True)
def configure_test_secret(monkeypatch):
    """Use a fictional secret instead of production settings."""

    monkeypatch.setattr(
        api_tokens,
        "settings",
        SimpleNamespace(HEATSHIELD_API_JWT_SECRET=TEST_SECRET),
    )


def decode_token(token, secret=TEST_SECRET):
    """Verify a token and return its claims."""

    return jwt.decode(
        token,
        secret,
        algorithms=["HS256"],
        issuer="heatshield-django",
        audience="heatshield-flask",
    )


def test_editor_receives_read_and_write_permissions():
    """Allow booking editors to read and change bookings."""

    token = api_tokens.issue_booking_token(FakeUser())
    claims = decode_token(token)

    assert claims["sub"] == "7"
    assert claims["permissions"] == [
        "bookings:read",
        "bookings:write",
    ]


def test_viewer_receives_read_permission_only():
    """Prevent booking viewers from receiving write permission."""

    user = FakeUser(groups=("HeatShield Booking Viewers",))

    claims = decode_token(api_tokens.issue_booking_token(user))

    assert claims["permissions"] == ["bookings:read"]


@pytest.mark.parametrize(
    "changes",
    [
        {"is_authenticated": False},
        {"is_active": False},
        {"is_staff": False},
        {"pk": None},
    ],
)
def test_invalid_staff_accounts_are_rejected(changes):
    """Reject anonymous, disabled or non-staff accounts."""

    with pytest.raises(PermissionDenied):
        api_tokens.issue_booking_token(FakeUser(**changes))


def test_staff_without_booking_group_is_rejected():
    """Reject staff without booking access."""

    user = FakeUser(groups=())

    with pytest.raises(PermissionDenied):
        api_tokens.issue_booking_token(user)


def test_missing_signing_secret_is_rejected(monkeypatch):
    """Do not issue tokens without a configured secret."""

    monkeypatch.setattr(
        api_tokens,
        "settings",
        SimpleNamespace(HEATSHIELD_API_JWT_SECRET=None),
    )

    with pytest.raises(ImproperlyConfigured):
        api_tokens.issue_booking_token(FakeUser())


def test_token_expires_after_five_minutes():
    """Check that staff tokens have a short lifetime."""

    claims = decode_token(
        api_tokens.issue_booking_token(FakeUser())
    )

    assert claims["exp"] - claims["iat"] == 300


def test_django_token_is_accepted_by_flask(app, monkeypatch):
    """Verify that Flask accepts a Django-style signed token."""

    # Use the same test secret as Flask.
    secret = app.config["API_JWT_SECRET"]

    monkeypatch.setattr(
        api_tokens,
        "settings",
        SimpleNamespace(HEATSHIELD_API_JWT_SECRET=secret),
    )

    user = FakeUser(groups=("HeatShield Booking Viewers",))
    token = api_tokens.issue_booking_token(user)

    response = app.test_client().get(
        "/api/centres",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200


def test_viewer_cannot_create_booking(app, monkeypatch):
    """Verify that Flask refuses write access to a viewer."""

    secret = app.config["API_JWT_SECRET"]

    monkeypatch.setattr(
        api_tokens,
        "settings",
        SimpleNamespace(HEATSHIELD_API_JWT_SECRET=secret),
    )

    user = FakeUser(groups=("HeatShield Booking Viewers",))
    token = api_tokens.issue_booking_token(user)

    response = app.test_client().post(
        "/api/bookings",
        json={"request_id": 1, "centre_id": 1},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 403
    assert response.get_json()["error"]["code"] == "forbidden"


@pytest.mark.parametrize(
    "groups, permissions",
    [
        (("HeatShield Request Viewers",), ["requests:read"]),
        (("HeatShield Request Editors",), ["requests:read", "requests:write"]),
        (
            ("HeatShield Request Viewers", "HeatShield Request Editors"),
            ["requests:read", "requests:write"],
        ),
        (
            ("HeatShield Booking Viewers", "HeatShield Request Viewers"),
            ["bookings:read", "requests:read"],
        ),
        (
            ("HeatShield Booking Editors", "HeatShield Request Viewers"),
            ["bookings:read", "bookings:write", "requests:read"],
        ),
        (
            ("HeatShield Booking Viewers", "HeatShield Request Editors"),
            ["bookings:read", "requests:read", "requests:write"],
        ),
        (
            ("HeatShield Booking Editors", "HeatShield Request Editors"),
            ["bookings:read", "bookings:write", "requests:read", "requests:write"],
        ),
        (
            (
                "HeatShield Booking Viewers", "HeatShield Booking Editors",
                "HeatShield Request Viewers", "HeatShield Request Editors", "Unrelated Group",
            ),
            ["bookings:read", "bookings:write", "requests:read", "requests:write"],
        ),
    ],
)
def test_request_and_booking_group_permissions_are_combined(groups, permissions):
    """Derive the exact union of request and booking group permissions."""
    claims = decode_token(api_tokens.issue_booking_token(FakeUser(groups=groups)))

    assert claims["permissions"] == permissions
    assert claims["sub"] == "7"
    assert claims["exp"] - claims["iat"] == 300


def test_supplied_permission_attributes_do_not_grant_access():
    """Ignore permission attributes that do not come from group membership."""
    user = FakeUser(groups=("HeatShield Booking Viewers",))
    user.permissions = ["requests:read", "requests:write", "bookings:write"]

    claims = decode_token(api_tokens.issue_booking_token(user))

    assert claims["permissions"] == ["bookings:read"]


def test_superuser_without_api_groups_cannot_get_token():
    """Keep group membership mandatory for superusers too."""
    user = FakeUser(groups=())
    user.is_superuser = True

    with pytest.raises(PermissionDenied):
        api_tokens.issue_booking_token(user)


@pytest.mark.parametrize(
    "groups, request_status, booking_status",
    [
        (("HeatShield Request Viewers",), 200, 403),
        (("HeatShield Request Editors",), 200, 403),
        (("HeatShield Booking Editors",), 403, 200),
        (("HeatShield Booking Editors", "HeatShield Request Editors"), 200, 200),
    ],
)
def test_group_derived_token_enforces_api_boundaries(
    app, monkeypatch, groups, request_status, booking_status
):
    """Verify Django-issued permissions at the real Flask request and booking routes."""
    monkeypatch.setattr(
        api_tokens, "settings",
        SimpleNamespace(HEATSHIELD_API_JWT_SECRET=app.config["API_JWT_SECRET"]),
    )
    token = api_tokens.issue_booking_token(FakeUser(groups=groups))
    headers = {"Authorization": f"Bearer {token}"}
    client = app.test_client()

    requests_response = client.get("/api/requests", headers=headers)
    bookings_response = client.get("/api/bookings", headers=headers)

    assert requests_response.status_code == request_status
    assert bookings_response.status_code == booking_status
    for response in (requests_response, bookings_response):
        if response.status_code == 403:
            assert response.get_json()["error"]["code"] == "forbidden"


def test_request_viewer_superuser_cannot_write_requests(app, monkeypatch, valid_payload):
    """Do not let superuser status bypass Flask's verified write permission."""
    monkeypatch.setattr(
        api_tokens, "settings",
        SimpleNamespace(HEATSHIELD_API_JWT_SECRET=app.config["API_JWT_SECRET"]),
    )
    user = FakeUser(groups=("HeatShield Request Viewers",))
    user.is_superuser = True
    token = api_tokens.issue_booking_token(user)

    response = app.test_client().post(
        "/api/requests", json=valid_payload,
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 403
    assert response.get_json()["error"]["code"] == "forbidden"
