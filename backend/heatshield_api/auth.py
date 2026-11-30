

# This module protects the Flask API using JWT authentication.
# Staff sign in through Django, which issues short-lived tokens.
# Flask verifies each token's signature, expiry and permissions.
# Unauthorised users cannot perform protected operations.
# Verified staff identity is also used for audit logging.
# Different permissions control reading and changing records.



from functools import wraps

import jwt
from flask import current_app, g, jsonify, request

from backend.signing_keys import SigningKeyError, validate_signing_key
from backend.validation import parse_canonical_id

from .request_limits import enforce_request_body_limit

def access_error(code, message, status):
    """Return a standard authentication or permission error."""

    return jsonify({
        "error": {
            "code": code,
            "message": message,
        }
    }), status


def require_permission(permission, *additional, canonical_staff_id=False):
    """Verify the token once and require every declared permission."""
    required = (permission, *additional)
    if any(not isinstance(value, str) or not value.strip() for value in required):
        raise ValueError("A protected route requires named permissions.")

    def decorator(view_function):

        @wraps(view_function)
        def protected_view(*args, **kwargs):

            # Read the Bearer token from the HTTP headers.
            authorisation = request.headers.get("Authorization", "")
            parts = authorisation.split()

            if len(parts) != 2 or parts[0].lower() != "bearer":
                return access_error(
                    "unauthenticated",
                    "Staff authentication is required.",
                    401,
                )

            # The signing secret must be configured securely.
            try:
                secret = validate_signing_key(
                    current_app.config.get("API_JWT_SECRET"),
                    allow_insecure_testing=current_app.config.get("TESTING") is True,
                )
            except SigningKeyError:
                return access_error(
                    "auth_unavailable",
                    "Authentication is not configured.",
                    503,
                )

            try:
                # Verify the token's signature and required claims.
                claims = jwt.decode(
                    parts[1],
                    secret,
                    algorithms=["HS256"],
                    issuer=current_app.config["API_JWT_ISSUER"],
                    audience=current_app.config["API_JWT_AUDIENCE"],
                    options={
                        "require": [
                            "sub", "iss", "aud", "iat", "exp"
                        ]
                    },
                )

            except jwt.InvalidTokenError:
                return access_error(
                    "unauthenticated",
                    "Invalid or expired authentication token.",
                    401,
                )

            staff_id = claims.get("sub")
            permissions = claims.get("permissions")

            # Reject tokens without a valid staff identity.
            if not isinstance(staff_id, str) or not staff_id.strip():
                return access_error(
                    "unauthenticated",
                    "Invalid staff identity.",
                    401,
                )

            # Permissions must be a list of strings.
            if (
                not isinstance(permissions, list)
                or not all(isinstance(p, str) for p in permissions)
            ):
                return access_error(
                    "unauthenticated",
                    "Invalid token permissions.",
                    401,
                )

            # Reject staff who lack the required permission.
            if not all(value in permissions for value in required):
                return access_error(
                    "forbidden",
                    "You do not have permission for this action.",
                    403,
                )

            if canonical_staff_id and parse_canonical_id(staff_id) is None:
                return access_error("unauthenticated", "Invalid staff identity.", 401)

            # Store the verified identity for this request.
            g.staff_user_id = staff_id

            # Read or reject bodies only after authentication and permissions.
            enforce_request_body_limit()
            return view_function(*args, **kwargs)

        protected_view.required_permissions = required
        return protected_view

    return decorator
