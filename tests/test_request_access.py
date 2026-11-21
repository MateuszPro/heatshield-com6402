# Check request permissions with signed fictional staff tokens and temporary data.

from datetime import datetime, timedelta, timezone

import jwt
import pytest
from flask import g


def request_headers(app, permissions=None, *, expired=False, wrong_key=False):
    """Sign a request token without relying on the shared booking client."""
    now = datetime.now(timezone.utc)
    claims = {
        "sub": "request-test-staff",
        "iss": app.config["API_JWT_ISSUER"],
        "aud": app.config["API_JWT_AUDIENCE"],
        "iat": now,
        "exp": now - timedelta(minutes=1) if expired else now + timedelta(minutes=5),
        "permissions": permissions if permissions is not None else [
            "requests:read", "requests:write",
        ],
    }
    secret = "wrong-test-signing-secret-not-for-production" if wrong_key else app.config["API_JWT_SECRET"]
    token = jwt.encode(claims, secret, algorithm="HS256")
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def existing_request(app, valid_payload):
    """Create one request using an independent authorised test client."""
    response = app.test_client().post(
        "/api/requests", json=valid_payload, headers=request_headers(app)
    )
    assert response.status_code == 201
    return response.get_json()


def request_operation(client, method, record, valid_payload, headers):
    """Call the real request route for the selected operation."""
    if method == "GET":
        return client.get("/api/requests", headers=headers)
    if method == "POST":
        return client.post("/api/requests", json=valid_payload, headers=headers)
    return client.patch(
        f"/api/requests/{record['id']}", json={"priority": "high"}, headers=headers
    )


@pytest.mark.parametrize("method", ["GET", "POST", "PATCH"])
@pytest.mark.parametrize("credential", ["missing", "malformed", "expired", "wrong-signature"])
def test_request_routes_reject_missing_or_invalid_tokens(
    app, existing_request, valid_payload, saved_requests, method, credential
):
    """Return 401 without reading or changing requests for invalid credentials."""
    if credential == "missing":
        headers = {}
    elif credential == "malformed":
        headers = {"Authorization": "Bearer not-a-valid-token"}
    else:
        headers = request_headers(
            app, expired=credential == "expired", wrong_key=credential == "wrong-signature"
        )
    before = saved_requests()

    response = request_operation(
        app.test_client(), method, existing_request, valid_payload, headers
    )

    assert response.status_code == 401
    assert response.get_json()["error"]["code"] == "unauthenticated"
    assert saved_requests() == before


@pytest.mark.parametrize("method", ["GET", "POST", "PATCH"])
@pytest.mark.parametrize(
    "permissions",
    [
        pytest.param(["requests:read"], id="request-viewer"),
        pytest.param(["requests:read", "requests:write"], id="request-editor"),
        pytest.param(["bookings:read", "bookings:write"], id="booking-only"),
        pytest.param([], id="no-permissions"),
    ],
)
def test_request_routes_require_their_own_permission(
    app, existing_request, valid_payload, saved_requests, method, permissions
):
    """Keep request read/write access separate from booking permissions."""
    before = saved_requests()
    required = "requests:read" if method == "GET" else "requests:write"

    response = request_operation(
        app.test_client(), method, existing_request, valid_payload,
        request_headers(app, permissions),
    )

    if required not in permissions:
        assert response.status_code == 403
        assert response.get_json()["error"]["code"] == "forbidden"
        assert saved_requests() == before
    elif method == "GET":
        assert response.status_code == 200
        assert response.get_json() == {"count": 1, "results": [existing_request]}
        assert saved_requests() == before
    elif method == "POST":
        assert response.status_code == 201
        assert response.get_json()["resident_name"] == valid_payload["resident_name"]
        assert len(saved_requests()) == 2
    else:
        assert response.status_code == 200
        assert response.get_json()["priority"] == "high"
        assert saved_requests()[0]["priority"] == "high"


def test_request_authentication_keeps_verified_staff_identity(app):
    """Keep the verified subject available in Flask's authentication context."""
    with app.test_client() as client:
        response = client.get("/api/requests", headers=request_headers(app))
        assert response.status_code == 200
        assert g.staff_user_id == "request-test-staff"


def test_request_permission_precedes_update_validation(app):
    """Reject a booking-only token before parsing an invalid request update."""
    response = app.test_client().patch(
        "/api/requests/not-an-id",
        json={"unknown": "value"},
        headers=request_headers(app, ["bookings:read", "bookings:write"]),
    )
    assert response.status_code == 403
    assert response.get_json()["error"]["code"] == "forbidden"
