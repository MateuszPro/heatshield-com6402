# Check booking ID limits using fictional records and temporary SQLite databases.

import jwt
import pytest

from db_helpers import get_db
from backend.heatshield_api.db import get_session
from backend.heatshield_api.seed import seed_cooling_centres


MAX_ID = 9223372036854775807


@pytest.fixture
def booking_setup(app, authorised_client, valid_payload):
    """Create two bookings and another eligible support request."""
    with app.app_context():
        db = get_db()
        seed_cooling_centres(get_session())
        centre_ids = [
            row["id"] for row in db.execute(
                "SELECT id FROM cooling_centres WHERE is_open = 1 ORDER BY id"
            ).fetchall()
        ]
        assert len(centre_ids) >= 2

    request_ids = []
    for _ in range(3):
        response = authorised_client.post("/api/requests", json=valid_payload)
        assert response.status_code == 201
        request_ids.append(response.get_json()["id"])

    bookings = []
    for request_id, centre_id in zip(request_ids[:2], centre_ids[:2]):
        response = authorised_client.post(
            "/api/bookings",
            json={"request_id": request_id, "centre_id": centre_id},
        )
        assert response.status_code == 201
        bookings.append(response.get_json())

    return {
        "booking": bookings[0],
        "request_id": request_ids[2],
        "centre_id": centre_ids[0],
    }


def read_booking_state(client):
    """Read complete booking records and centre availability."""
    bookings = client.get("/api/bookings")
    centres = client.get("/api/centres")
    assert bookings.status_code == 200
    assert centres.status_code == 200
    return bookings.get_json(), centres.get_json()


@pytest.mark.parametrize("field", ["request_id", "centre_id"])
@pytest.mark.parametrize(
    "invalid_id",
    [
        pytest.param(MAX_ID + 1, id="over-maximum"),
        pytest.param(0, id="zero"),
        pytest.param(-1, id="negative"),
        pytest.param(True, id="boolean"),
        pytest.param(1.0, id="float"),
        pytest.param("1", id="numeric-string"),
    ],
)
def test_invalid_creation_id_preserves_bookings(
    authorised_client, booking_setup, field, invalid_id
):
    """Reject invalid JSON IDs without changing bookings or availability."""
    before = read_booking_state(authorised_client)
    payload = {
        "request_id": booking_setup["request_id"],
        "centre_id": booking_setup["centre_id"],
    }
    payload[field] = invalid_id

    response = authorised_client.post("/api/bookings", json=payload)

    assert response.status_code == 400
    assert response.get_json()["error"]["code"] == "invalid_request"
    assert read_booking_state(authorised_client) == before


@pytest.mark.parametrize(
    "field, error_code",
    [("request_id", "request_not_found"), ("centre_id", "centre_not_found")],
)
def test_maximum_creation_id_reaches_missing_record(
    authorised_client, booking_setup, field, error_code
):
    """Allow the maximum ID through validation before checking existence."""
    before = read_booking_state(authorised_client)
    payload = {
        "request_id": booking_setup["request_id"],
        "centre_id": booking_setup["centre_id"],
    }
    payload[field] = MAX_ID

    response = authorised_client.post("/api/bookings", json=payload)

    assert response.status_code == 404
    assert response.get_json()["error"]["code"] == error_code
    assert read_booking_state(authorised_client) == before


@pytest.mark.parametrize("method", ["GET", "PATCH"])
@pytest.mark.parametrize("booking_id", [0, MAX_ID + 1])
def test_invalid_booking_path_id_preserves_bookings(
    authorised_client, booking_setup, method, booking_id
):
    """Reject invalid path IDs without cancelling or changing bookings."""
    before = read_booking_state(authorised_client)
    response = authorised_client.open(
        f"/api/bookings/{booking_id}",
        method=method,
        json={"status": "cancelled"} if method == "PATCH" else None,
    )

    assert response.status_code == 400
    assert response.get_json()["error"]["code"] == "invalid_request"
    assert read_booking_state(authorised_client) == before


@pytest.mark.parametrize("method", ["GET", "PATCH"])
def test_maximum_booking_path_id_reaches_missing_record(
    authorised_client, booking_setup, method
):
    """Return the normal missing-booking response for a valid maximum ID."""
    before = read_booking_state(authorised_client)
    response = authorised_client.open(
        f"/api/bookings/{MAX_ID}",
        method=method,
        json={"status": "cancelled"} if method == "PATCH" else None,
    )

    assert response.status_code == 404
    assert response.get_json()["error"]["code"] == "booking_not_found"
    assert read_booking_state(authorised_client) == before


@pytest.mark.parametrize("field", ["request_id", "centre_id"])
@pytest.mark.parametrize(
    "value",
    [
        pytest.param(str(MAX_ID + 1), id="over-maximum"),
        pytest.param("9" * 5000, id="5000-digits"),
        pytest.param("", id="empty"),
        pytest.param("0000", id="zero"),
        pytest.param("-1", id="negative"),
        pytest.param(" 1", id="space"),
        pytest.param("1.0", id="decimal"),
        pytest.param("\u0661", id="non-ascii-digit"),
    ],
)
def test_invalid_query_id_returns_400(authorised_client, field, value):
    """Reject oversized and non-decimal query IDs safely."""
    response = authorised_client.get(
        "/api/bookings", query_string={field: value}
    )

    assert response.status_code == 400
    assert response.get_json()["error"]["code"] == "invalid_request"


@pytest.mark.parametrize("field", ["request_id", "centre_id"])
@pytest.mark.parametrize("prefix", ["", "000"], ids=["plain", "leading-zeroes"])
def test_maximum_query_id_returns_empty_list(
    authorised_client, booking_setup, field, prefix
):
    """Accept the maximum ID even when the query has leading zeroes."""
    response = authorised_client.get(
        "/api/bookings", query_string={field: prefix + str(MAX_ID)}
    )

    assert response.status_code == 200
    assert response.get_json() == []


@pytest.mark.parametrize("field", ["request_id", "centre_id"])
@pytest.mark.parametrize("zeroes", [3, 5000], ids=["short-prefix", "long-prefix"])
def test_leading_zero_filter_selects_existing_booking(
    authorised_client, booking_setup, field, zeroes
):
    """Normalise leading zeroes before applying a valid booking filter."""
    booking = booking_setup["booking"]
    response = authorised_client.get(
        "/api/bookings",
        query_string={field: "0" * zeroes + str(booking[field])},
    )

    assert response.status_code == 200
    assert response.get_json() == [booking]


@pytest.mark.parametrize("field", ["request_id", "centre_id"])
def test_duplicate_id_filter_is_rejected(authorised_client, field):
    """Reject repeated ID filters rather than selecting one value."""
    response = authorised_client.get(
        "/api/bookings", query_string=[(field, "1"), (field, "2")]
    )

    assert response.status_code == 400
    assert response.get_json()["error"]["code"] == "invalid_request"


@pytest.mark.parametrize(
    "method, path, payload",
    [
        ("POST", "/api/bookings", {"request_id": MAX_ID + 1, "centre_id": 1}),
        ("GET", f"/api/bookings?centre_id={MAX_ID + 1}", None),
        ("GET", f"/api/bookings/{MAX_ID + 1}", None),
        ("PATCH", f"/api/bookings/{MAX_ID + 1}", {"status": "cancelled"}),
    ],
    ids=["create", "filter", "retrieve", "cancel"],
)
@pytest.mark.parametrize(
    "access, status, code",
    [("missing", 401, "unauthenticated"), ("insufficient", 403, "forbidden")],
)
def test_authentication_precedes_id_validation(
    app, client, auth_headers, method, path, payload, access, status, code
):
    """Keep authentication and permissions ahead of numeric validation."""
    headers = {}
    if access == "insufficient":
        claims = jwt.decode(
            auth_headers["Authorization"].removeprefix("Bearer "),
            app.config["API_JWT_SECRET"],
            algorithms=["HS256"],
            issuer=app.config["API_JWT_ISSUER"],
            audience=app.config["API_JWT_AUDIENCE"],
        )
        claims["permissions"] = []
        token = jwt.encode(claims, app.config["API_JWT_SECRET"], algorithm="HS256")
        headers = {"Authorization": f"Bearer {token}"}

    response = client.open(path, method=method, json=payload, headers=headers)

    assert response.status_code == status
    assert response.get_json()["error"]["code"] == code
