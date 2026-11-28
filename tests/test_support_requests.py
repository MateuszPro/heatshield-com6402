import pytest

from backend.heatshield_api import create_app
from db_helpers import as_stored

URL = "/api/requests"
REQUIRED_FIELDS = ["resident_name", "phone_number", "town_city", "area", "category"]


@pytest.fixture(autouse=True)
def authenticated_request_operations(authorised_client):
    """Use authorised staff for request behaviour tests."""


def assert_invalid_request(response, field=None):
    assert response.status_code == 400
    error = response.get_json()["error"]
    assert error["code"] == "invalid_request"
    assert error["message"]
    if field:
        assert field in error["fields"]


def test_create_request_returns_created_request(client, valid_payload):
    response = client.post(URL, json=valid_payload)

    assert response.status_code == 201
    body = response.get_json()
    assert isinstance(body["id"], int)
    for field, value in valid_payload.items():
        assert body[field] == value
    assert body["status"] == "open"
    assert body["priority"] == "medium"
    assert body["created_at"].endswith("Z")
    assert body["updated_at"] == body["created_at"]
    assert "deleted_at" not in body


@pytest.mark.parametrize(
    "category", ["cooling_space", "welfare_visit", "practical_assistance"]
)
def test_all_three_categories_are_accepted(client, valid_payload, category):
    valid_payload["category"] = category

    response = client.post(URL, json=valid_payload)

    assert response.status_code == 201
    assert response.get_json()["category"] == category


def test_priority_can_be_supplied(client, valid_payload):
    valid_payload["priority"] = "high"

    response = client.post(URL, json=valid_payload)

    assert response.status_code == 201
    assert response.get_json()["priority"] == "high"


def test_surrounding_whitespace_is_removed(client, valid_payload):
    valid_payload["resident_name"] = "  Test Resident  "

    response = client.post(URL, json=valid_payload)

    assert response.get_json()["resident_name"] == "Test Resident"


def test_valid_request_is_saved_in_sqlite(client, valid_payload, saved_requests):
    created = client.post(URL, json=valid_payload).get_json()

    rows = saved_requests()

    assert len(rows) == 1
    assert rows[0]["id"] == created["id"]
    assert rows[0]["resident_name"] == "Test Resident"
    assert rows[0]["category"] == "cooling_space"
    assert rows[0]["status"] == "open"
    assert rows == [as_stored(created)]


def test_saved_request_persists_for_a_new_app_instance(
    app, client, db_path, valid_payload, saved_requests, auth_headers
):
    client.post(URL, json=valid_payload)

    restarted_app = create_app({
        "TESTING": True,
        "DATABASE": str(db_path),
        "API_JWT_SECRET": app.config["API_JWT_SECRET"],
        "API_JWT_ISSUER": app.config["API_JWT_ISSUER"],
        "API_JWT_AUDIENCE": app.config["API_JWT_AUDIENCE"],
    })
    response = restarted_app.test_client().post(
        URL, json=valid_payload, headers=auth_headers
    )
    assert response.status_code == 201

    assert len(saved_requests()) == 2


def test_each_request_gets_a_unique_id(client, valid_payload):
    first = client.post(URL, json=valid_payload).get_json()
    second = client.post(URL, json=valid_payload).get_json()

    assert first["id"] != second["id"]


@pytest.mark.parametrize("field", REQUIRED_FIELDS)
def test_missing_required_field_is_rejected(client, valid_payload, field):
    del valid_payload[field]

    assert_invalid_request(client.post(URL, json=valid_payload), field)


@pytest.mark.parametrize("field", REQUIRED_FIELDS)
def test_blank_required_field_is_rejected(client, valid_payload, field):
    valid_payload[field] = "   "

    assert_invalid_request(client.post(URL, json=valid_payload), field)


def test_unknown_category_is_rejected(client, valid_payload):
    valid_payload["category"] = "free_pizza"

    assert_invalid_request(client.post(URL, json=valid_payload), "category")


def test_unknown_priority_is_rejected(client, valid_payload):
    valid_payload["priority"] = "whenever"

    assert_invalid_request(client.post(URL, json=valid_payload), "priority")


@pytest.mark.parametrize(
    "phone_number",
    [
        "call me",
        "123",
        "0770090012!",
        "-------",
        "() - ()",
        "+ - +",
        "123-45 6",
        "1234567890123456",
        "+44 7700 900123 4567",
        "0770+900123",
    ],
)
def test_invalid_phone_number_is_rejected(client, valid_payload, phone_number):
    valid_payload["phone_number"] = phone_number

    assert_invalid_request(client.post(URL, json=valid_payload), "phone_number")


@pytest.mark.parametrize(
    "phone_number",
    [
        "07700 900123",
        "07700900123",
        "+44 7700 900123",
        "(01204) 900-123",
        "+44 (0)20 7946 0958",
        "123-4567",
        "123456789012345",
    ],
)
def test_formatted_phone_numbers_are_accepted(client, valid_payload, phone_number):
    valid_payload["phone_number"] = phone_number

    response = client.post(URL, json=valid_payload)

    assert response.status_code == 201
    assert response.get_json()["phone_number"] == phone_number


def test_non_text_value_is_rejected(client, valid_payload):
    valid_payload["resident_name"] = 12345

    assert_invalid_request(client.post(URL, json=valid_payload), "resident_name")


def test_overlong_value_is_rejected(client, valid_payload):
    valid_payload["town_city"] = "x" * 101

    assert_invalid_request(client.post(URL, json=valid_payload), "town_city")


@pytest.mark.parametrize(
    "field", ["resident_name", "phone_number", "town_city", "area"]
)
def test_nul_character_in_stored_free_text_is_rejected(
    client, valid_payload, field
):
    valid_payload[field] = f"Invalid\x00{field}"

    assert_invalid_request(client.post(URL, json=valid_payload), field)


@pytest.mark.parametrize("field", ["id", "status", "created_at", "nonsense"])
def test_fields_set_by_the_server_or_unknown_are_rejected(
    client, valid_payload, field
):
    valid_payload[field] = "open" if field == "status" else 1

    assert_invalid_request(client.post(URL, json=valid_payload), field)


def test_body_that_is_not_json_is_rejected(client):
    response = client.post(URL, data="not json", content_type="application/json")

    assert_invalid_request(response)


def test_json_body_that_is_not_an_object_is_rejected(client):
    assert_invalid_request(client.post(URL, json=["resident_name"]))


def test_missing_body_is_rejected(client):
    assert_invalid_request(client.post(URL))


def test_rejected_request_is_not_saved(client, valid_payload, saved_requests):
    valid_payload["category"] = "free_pizza"
    client.post(URL, json=valid_payload)

    assert saved_requests() == []
