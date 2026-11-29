
# This file tests Django's general and booking authentication tokens.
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


@pytest.mark.parametrize(
    "groups, expected",
    [
        (("HeatShield Request Viewers",), ["requests:read"]),
        (("HeatShield Request Editors",), ["requests:read", "requests:write"]),
        (("HeatShield Request Viewers", "HeatShield Booking Editors"), ["requests:read"]),
    ],
)
def test_request_token_is_scoped_to_request_permissions(groups, expected):
    claims = decode_token(api_tokens.issue_request_token(FakeUser(groups=groups)))
    assert claims["permissions"] == expected


def test_booking_only_staff_cannot_issue_request_token():
    with pytest.raises(PermissionDenied):
        api_tokens.issue_request_token(FakeUser())


def test_simulation_token_contains_only_both_read_grants():
    user = FakeUser(groups=(api_tokens.EDITORS_GROUP, api_tokens.REQUEST_EDITORS_GROUP))
    assert decode_token(api_tokens.issue_closure_impact_token(user))["permissions"] == [
        "bookings:read", "requests:read",
    ]


@pytest.mark.parametrize("group", [api_tokens.CENTRE_MANAGERS_GROUP, api_tokens.VIEWERS_GROUP,
                                    api_tokens.REQUEST_EDITORS_GROUP])
def test_simulation_token_denies_single_domain_access(group):
    with pytest.raises(PermissionDenied):
        api_tokens.issue_closure_impact_token(FakeUser(groups=(group,)))


@pytest.fixture(params=["issue_booking_token", "issue_api_token"])
def issue_token(request):
    """Run shared authentication guarantees against both public issuers."""
    return getattr(api_tokens, request.param)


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
def test_invalid_staff_accounts_are_rejected(changes, issue_token):
    """Reject anonymous, disabled or non-staff accounts."""

    with pytest.raises(PermissionDenied):
        issue_token(FakeUser(**changes))


def test_staff_without_api_group_is_rejected(issue_token):
    """Reject staff without explicitly assigned API access."""

    user = FakeUser(groups=())

    with pytest.raises(PermissionDenied):
        issue_token(user)


def test_missing_signing_secret_is_rejected(monkeypatch, issue_token):
    """Do not issue tokens without a configured secret."""

    monkeypatch.setattr(
        api_tokens,
        "settings",
        SimpleNamespace(HEATSHIELD_API_JWT_SECRET=None),
    )

    with pytest.raises(ImproperlyConfigured):
        issue_token(FakeUser())


def test_token_expires_after_five_minutes(issue_token):
    """Check that staff tokens have a short lifetime."""

    claims = decode_token(
        issue_token(FakeUser())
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


@pytest.mark.parametrize(
    "groups",
    [
        ("HeatShield Booking Viewers",),
        ("HeatShield Booking Viewers", "HeatShield Request Editors"),
    ],
)
def test_viewer_cannot_create_booking(app, monkeypatch, issue_token, groups):
    """Request editing must not grant booking-write access through either issuer."""

    secret = app.config["API_JWT_SECRET"]

    monkeypatch.setattr(
        api_tokens,
        "settings",
        SimpleNamespace(HEATSHIELD_API_JWT_SECRET=secret),
    )

    user = FakeUser(groups=groups)
    token = issue_token(user)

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
    claims = decode_token(api_tokens.issue_api_token(FakeUser(groups=groups)))

    assert claims["permissions"] == permissions
    assert claims["sub"] == "7"
    assert claims["exp"] - claims["iat"] == 300


def test_supplied_permission_attributes_do_not_grant_access(issue_token):
    """Ignore permission attributes that do not come from group membership."""
    user = FakeUser(groups=("HeatShield Booking Viewers",))
    user.permissions = ["requests:read", "requests:write", "bookings:write"]

    claims = decode_token(issue_token(user))

    assert claims["permissions"] == ["bookings:read"]


def test_superuser_without_api_groups_cannot_get_token(issue_token):
    """Keep group membership mandatory for superusers too."""
    user = FakeUser(groups=())
    user.is_superuser = True

    with pytest.raises(PermissionDenied):
        issue_token(user)


@pytest.mark.parametrize(
    "group", ["HeatShield Request Viewers", "HeatShield Request Editors"]
)
def test_booking_issuer_rejects_request_only_staff(group):
    """Keep booking callers restricted to explicit booking group membership."""
    user = FakeUser(groups=(group,))
    user.permissions = ["bookings:read", "bookings:write"]
    user.is_superuser = True

    with pytest.raises(PermissionDenied):
        api_tokens.issue_booking_token(user)


@pytest.mark.parametrize(
    "booking_group, permissions",
    [
        ("HeatShield Booking Viewers", ["bookings:read"]),
        ("HeatShield Booking Editors", ["bookings:read", "bookings:write"]),
    ],
)
def test_booking_issuer_limits_mixed_group_token_to_booking_permissions(
    booking_group, permissions
):
    """Keep request permissions out of the compatibility token."""
    user = FakeUser(groups=(booking_group, "HeatShield Request Editors"))

    claims = decode_token(api_tokens.issue_booking_token(user))

    assert claims["permissions"] == permissions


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
    token = api_tokens.issue_api_token(FakeUser(groups=groups))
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
    token = api_tokens.issue_api_token(user)

    response = app.test_client().post(
        "/api/requests", json=valid_payload,
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 403
    assert response.get_json()["error"]["code"] == "forbidden"
