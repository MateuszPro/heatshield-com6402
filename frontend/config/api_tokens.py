
# This file creates authentication tokens for Django staff.
# Only logged-in, active staff members can receive a token.
# Staff permissions are taken from their Django groups.
# Tokens are signed and expire after five minutes.
# Django sends these tokens to Flask through server-side requests.

from datetime import datetime, timedelta, timezone

import jwt

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured, PermissionDenied

from backend.signing_keys import SigningKeyError, validate_signing_key
from backend.audit_representation import valid_staff_id


VIEWERS_GROUP = "HeatShield Booking Viewers"
EDITORS_GROUP = "HeatShield Booking Editors"
REQUEST_VIEWERS_GROUP = "HeatShield Request Viewers"
REQUEST_EDITORS_GROUP = "HeatShield Request Editors"
CENTRE_MANAGERS_GROUP = "HeatShield Centre Managers"
AUDIT_VIEWERS_GROUP = "HeatShield Audit Viewers"


def issue_api_token(user):
    """Create a token with all API permissions granted by staff groups."""
    return _sign_token(user, _staff_permissions(user))


def issue_audit_token(user):
    """Issue only the audit read grant for an explicitly authorised staff member."""
    if "audit:read" not in _staff_permissions(user):
        raise PermissionDenied("Audit access has not been granted.")
    return _sign_token(user, ["audit:read"])


def request_staff_permissions(request):
    """Read current group grants once for access checks and navigation on this request."""
    if not hasattr(request, "_staff_api_permissions"):
        try:
            request._staff_api_permissions = _staff_permissions(getattr(request, "user", None))
        except PermissionDenied:
            request._staff_api_permissions = []
    return request._staff_api_permissions


def audit_navigation(request):
    permissions = request_staff_permissions(request)
    navigation = {"can_view_audit": "audit:read" in permissions, "audit_only": permissions == ["audit:read"]}
    if request.resolver_match and request.resolver_match.url_name in {"audit-list", "audit-detail"}:
        navigation["can_view_requests"] = "requests:read" in permissions
    return navigation


def booking_navigation(request):
    """Expose the booking-read grant so the workspace navigation stays scoped."""
    return {
        "can_view_bookings": "bookings:read" in request_staff_permissions(request),
    }


def issue_booking_token(user, *, read_only=False):
    """Require booking-read access and issue only booking permissions."""
    permissions = _staff_permissions(user)
    if "bookings:read" not in permissions:
        raise PermissionDenied("Booking access has not been granted.")
    if read_only:
        return _sign_token(user, ["bookings:read"])

    booking_permissions = [
        permission for permission in permissions
        if permission in ("bookings:read", "bookings:write")
    ]
    return _sign_token(user, booking_permissions)


def issue_request_token(user, *, read_only=False):
    """Require request-read access and issue only request permissions."""
    permissions = _staff_permissions(user)
    if "requests:read" not in permissions:
        raise PermissionDenied("Support request access has not been granted.")
    if read_only:
        return _sign_token(user, ["requests:read"])
    return _sign_token(
        user,
        [permission for permission in permissions
         if permission in ("requests:read", "requests:write")],
    )


def issue_request_write_token(user):
    """Issue just the write grant for a confirmed duplicate decision."""
    if "requests:write" not in _staff_permissions(user):
        raise PermissionDenied("Support request write access has not been granted.")
    return _sign_token(user, ["requests:write"])


def issue_report_token(user):
    """Issue only the read grants required for combined request and booking data."""
    required = ["bookings:read", "requests:read"]
    if not set(required).issubset(_staff_permissions(user)):
        raise PermissionDenied("Booking and support request access are required.")
    return _sign_token(user, required)


def issue_closure_impact_token(user):
    """Closure impact uses the same two read grants as the summary report."""
    return issue_report_token(user)


def issue_centre_token(user):
    """Issue only centre-write access after checking the explicit staff group."""
    permissions = _staff_permissions(user)
    if "centres:write" not in permissions:
        raise PermissionDenied("Centre management access has not been granted.")
    return _sign_token(user, ["centres:write"])


def _staff_permissions(user):
    """Validate staff identity and map explicit Django group membership."""

    # Check that the user is an active, logged-in staff member.
    if (
        not getattr(user, "is_authenticated", False)
        or not getattr(user, "is_active", False)
        or not getattr(user, "is_staff", False)
        or getattr(user, "pk", None) is None
    ):
        raise PermissionDenied("An active staff account is required.")

    # Read the groups assigned to the user in Django.
    groups = set(user.groups.values_list("name", flat=True))

    permissions = []
    if EDITORS_GROUP in groups:
        permissions.extend(["bookings:read", "bookings:write"])

    elif VIEWERS_GROUP in groups:
        permissions.append("bookings:read")

    if REQUEST_EDITORS_GROUP in groups:
        permissions.extend(["requests:read", "requests:write"])

    elif REQUEST_VIEWERS_GROUP in groups:
        permissions.append("requests:read")

    if CENTRE_MANAGERS_GROUP in groups:
        permissions.append("centres:write")

    if AUDIT_VIEWERS_GROUP in groups and valid_staff_id(str(user.pk)):
        permissions.append("audit:read")

    if not permissions:
        raise PermissionDenied("Staff API access has not been granted.")

    return permissions


def _sign_token(user, permissions):
    """Sign the validated staff identity and permissions for five minutes."""
    # Read the signing secret from the environment.
    try:
        secret = validate_signing_key(settings.HEATSHIELD_API_JWT_SECRET)
    except SigningKeyError:
        raise ImproperlyConfigured(
            "HEATSHIELD_API_JWT_SECRET is not securely configured."
        ) from None

    now = datetime.now(timezone.utc)

    # Create a short-lived token with verified staff permissions.
    payload = {
        "sub": str(user.pk),
        "iss": "heatshield-django",
        "aud": "heatshield-flask",
        "iat": now,
        "exp": now + timedelta(minutes=5),
        "permissions": permissions,
    }

    return jwt.encode(payload, secret, algorithm="HS256")
