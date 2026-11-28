"""Framework-independent validation of the shared HS256 signing secret."""


MINIMUM_SIGNING_KEY_BYTES = 32
_DOCUMENTED_PLACEHOLDERS = frozenset({
    "replace-with-a-separate-shared-api-secret",
    "replace-with-a-unique-django-secret",
})
_CONFIGURATION_ERROR = (
    "JWT signing secret must be a non-blank string containing at least "
    "32 UTF-8 bytes and must not be a documented placeholder."
)


class SigningKeyError(ValueError):
    """Report invalid configuration without including the configured value."""


def validate_signing_key(secret, *, allow_insecure_testing=False):
    """Validate, without altering, a signing key shared by Django and Flask.

    Only Flask's explicit TESTING=True setting may permit a short fictional key.
    Valid UTF-8 text is still required in that mode. Length is a minimum safety
    check, not a guarantee of entropy; deployment keys must be randomly generated.
    """
    if not isinstance(secret, str) or not secret.strip():
        raise SigningKeyError(_CONFIGURATION_ERROR)

    try:
        encoded = secret.encode("utf-8")
    except UnicodeEncodeError:
        raise SigningKeyError(_CONFIGURATION_ERROR) from None

    if allow_insecure_testing is not True and (
        len(encoded) < MINIMUM_SIGNING_KEY_BYTES
        or secret.strip().casefold() in _DOCUMENTED_PLACEHOLDERS
    ):
        raise SigningKeyError(_CONFIGURATION_ERROR)

    return secret
