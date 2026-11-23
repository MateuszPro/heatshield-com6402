"""Sign fictional staff tokens for behaviour tests, independently of the issuer."""

from datetime import datetime, timedelta, timezone

import jwt


def staff_headers(app, subject, permissions):
    """Give a test actor exactly the requested permissions for five minutes."""
    now = datetime.now(timezone.utc)
    token = jwt.encode(
        {
            "sub": subject,
            "iss": app.config["API_JWT_ISSUER"],
            "aud": app.config["API_JWT_AUDIENCE"],
            "iat": now,
            "exp": now + timedelta(minutes=5),
            "permissions": permissions,
        },
        app.config["API_JWT_SECRET"],
        algorithm="HS256",
    )
    return {"Authorization": f"Bearer {token}"}
