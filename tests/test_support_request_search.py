import pytest

URL = "/api/requests"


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


def ids(response):
    assert response.status_code == 200
    return [item["id"] for item in response.get_json()["results"]]


@pytest.fixture
def seeded(client, make_request):
    """Four fictional requests with different values. Returns them in id order."""
    first = make_request(
        resident_name="Alice Test",
        phone_number="07700 900001",
        town_city="Bolton",
        area="Town Centre",
        category="cooling_space",
        priority="high",
    )
    second = make_request(
        resident_name="Bob Example",
        phone_number="07700 900002",
        town_city="Bolton",
        area="Harwood",
        category="welfare_visit",
        priority="low",
    )
    third = make_request(
        resident_name="Carol Sample",
        phone_number="07700 900003",
        town_city="Salford",
        area="Town Centre",
        category="practical_assistance",
        priority="urgent",
    )
    fourth = make_request(
        resident_name="Dave Fiction",
        phone_number="07700 900004",
        town_city="Salford",
        area="Pendleton",
        category="cooling_space",
        priority="medium",
    )
    client.patch(f"{URL}/{second['id']}", json={"status": "in_progress"})
    client.patch(f"{URL}/{fourth['id']}", json={"status": "resolved"})
    return [first["id"], second["id"], third["id"], fourth["id"]]


def test_empty_database_returns_an_empty_list(client):
    response = client.get(URL)

    assert response.status_code == 200
    assert response.get_json() == {"count": 0, "results": []}


def test_list_returns_all_requests_with_count_in_id_order(client, seeded):
    response = client.get(URL)

    body = response.get_json()
    assert body["count"] == 4
    assert ids(response) == seeded
    assert set(body["results"][0]) == {
        "id",
        "resident_name",
        "phone_number",
        "town_city",
        "area",
        "category",
        "status",
        "priority",
        "created_at",
        "updated_at",
        "description",
        "description_revision",
        "emergency",
    }


@pytest.mark.parametrize(
    "query, expected",
    [
        ("category=cooling_space", [0, 3]),
        ("category=welfare_visit", [1]),
        ("category=practical_assistance", [2]),
        ("status=open", [0, 2]),
        ("status=in_progress", [1]),
        ("status=resolved", [3]),
        ("priority=high", [0]),
        ("priority=urgent", [2]),
        ("area=Town Centre", [0, 2]),
        ("area=Harwood", [1]),
    ],
)
def test_individual_filters(client, seeded, query, expected):
    assert ids(client.get(f"{URL}?{query}")) == [seeded[i] for i in expected]


def test_area_filter_ignores_case_and_surrounding_spaces(client, seeded):
    assert ids(client.get(f"{URL}?area=%20town%20CENTRE%20")) == [seeded[0], seeded[2]]


def test_multiple_filters_are_combined(client, seeded):
    response = client.get(f"{URL}?category=cooling_space&status=open&area=Town Centre")

    assert ids(response) == [seeded[0]]


def test_all_four_filters_together(client, seeded):
    response = client.get(
        f"{URL}?category=cooling_space&status=resolved&priority=medium&area=Pendleton"
    )

    assert ids(response) == [seeded[3]]


def test_filters_that_match_nothing_return_an_empty_result(client, seeded):
    response = client.get(f"{URL}?category=welfare_visit&priority=urgent")

    assert response.status_code == 200
    assert response.get_json() == {"count": 0, "results": []}


def test_unknown_area_returns_an_empty_result_not_an_error(client, seeded):
    response = client.get(f"{URL}?area=Atlantis")

    assert response.status_code == 200
    assert response.get_json()["count"] == 0


@pytest.mark.parametrize(
    "query, expected",
    [
        ("q=sal", [2, 3]),
        ("q=pendle", [3]),
    ],
)
def test_search_matches_town_and_area(client, seeded, query, expected):
    assert ids(client.get(f"{URL}?{query}")) == [seeded[i] for i in expected]


@pytest.mark.parametrize("field", ["town_city", "area"])
def test_search_matches_accented_text_without_case_sensitivity(
    client, make_request, field
):
    created = make_request(**{field: "DÔL"})

    response = client.get(URL, query_string={"q": "dôl"})

    assert ids(response) == [created["id"]]


def test_search_uses_unicode_casefolding(client, make_request):
    created = make_request(town_city="Straße")

    response = client.get(URL, query_string={"q": "STRASSE"})

    assert ids(response) == [created["id"]]


def test_search_normalizes_canonically_equivalent_unicode(client, make_request):
    created = make_request(town_city="Cafe\u0301")

    response = client.get(URL, query_string={"q": "CAFÉ"})

    assert ids(response) == [created["id"]]


def test_area_filter_matches_accented_text_without_case_sensitivity(
    client, make_request
):
    created = make_request(area="DÔL")

    response = client.get(URL, query_string={"area": "dôl"})

    assert ids(response) == [created["id"]]


@pytest.mark.parametrize(
    "query", ["q=Alice", "q=EXAMPLE", "q=900003", "q=07700", "q=07700%20900003"]
)
def test_search_does_not_match_names_or_phone_numbers(client, seeded, query):
    response = client.get(f"{URL}?{query}")

    assert response.status_code == 200
    assert response.get_json() == {"count": 0, "results": []}


def test_phone_numbers_are_still_returned_in_results(client, seeded):
    results = client.get(f"{URL}?q=Bolton").get_json()["results"]

    assert results[0]["phone_number"] == "07700 900001"


def test_search_with_no_match_returns_an_empty_result(client, seeded):
    response = client.get(f"{URL}?q=nobody")

    assert response.status_code == 200
    assert response.get_json() == {"count": 0, "results": []}


def test_search_and_filters_work_together(client, seeded):
    response = client.get(f"{URL}?q=salford&category=cooling_space")

    assert ids(response) == [seeded[3]]


def test_search_treats_wildcards_as_ordinary_text(client, seeded):
    assert ids(client.get(f"{URL}?q=%25")) == []
    assert ids(client.get(f"{URL}?q=_")) == []


def test_search_is_safe_against_sql_injection(client, seeded):
    response = client.get(f"{URL}?q=x'%20OR%20'1'='1")

    assert ids(response) == []
    assert client.get(URL).get_json()["count"] == 4


def test_filters_see_the_result_of_an_update(client, seeded):
    client.patch(f"{URL}/{seeded[0]}", json={"status": "resolved"})

    assert ids(client.get(f"{URL}?status=resolved")) == [seeded[0], seeded[3]]
    assert ids(client.get(f"{URL}?status=open")) == [seeded[2]]


@pytest.mark.parametrize(
    "query, field",
    [
        ("category=free_pizza", "category"),
        ("status=done", "status"),
        ("priority=whenever", "priority"),
        ("category=", "category"),
        ("area=", "area"),
        ("area=%20%20", "area"),
        ("q=", "q"),
        ("nonsense=1", "nonsense"),
        ("status=open&status=resolved", "status"),
    ],
)
def test_invalid_parameters_are_rejected(client, seeded, query, field):
    assert_invalid_request(client.get(f"{URL}?{query}"), field)


def test_several_invalid_parameters_are_all_reported(client, seeded):
    response = client.get(f"{URL}?category=x&status=y")

    fields = response.get_json()["error"]["fields"]
    assert "category" in fields and "status" in fields


@pytest.mark.parametrize(
    "query, field",
    [
        ("q=%00", "q"),
        ("q=Bolton%00nonexistent", "q"),
        ("area=%00", "area"),
        ("area=Town%00Centre", "area"),
    ],
)
def test_nul_character_in_search_parameters_is_rejected(client, seeded, query, field):
    assert_invalid_request(client.get(f"{URL}?{query}"), field)
