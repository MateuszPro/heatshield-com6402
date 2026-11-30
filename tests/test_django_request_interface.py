import json
import os
import sys
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import ANY, Mock, patch
from urllib.error import URLError

import pytest


FRONTEND_DIR = Path(__file__).resolve().parents[1] / "frontend"
sys.path.insert(0, str(FRONTEND_DIR))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
os.environ.setdefault("DJANGO_SECRET_KEY", "test-only-django-secret")

# Django must be imported after its path and settings are configured.
import django  # noqa: E402

django.setup()

# These imports require the initialised Django application registry.
from django.test import Client, override_settings  # noqa: E402

from config import api  # noqa: E402
from config.api import APIError, APIUnavailable, RequestNotFound  # noqa: E402
from config.tests_dashboard import empty_demand  # noqa: E402


@pytest.fixture(autouse=True)
def staff_authentication():
    staff = Mock()
    staff.pk = 17
    staff.username = "test_editor"
    staff.is_authenticated = True
    staff.is_active = True
    staff.is_staff = True
    staff.is_superuser = False
    def group_filter(**kwargs):
        names = {kwargs["name"]} if "name" in kwargs else set(kwargs["name__in"])
        return Mock(exists=Mock(return_value="HeatShield Request Editors" in names))

    staff.groups.filter.side_effect = group_filter
    staff.groups.values_list.return_value = ["HeatShield Request Editors"]
    with (
        override_settings(SESSION_ENGINE="django.contrib.sessions.backends.signed_cookies"),
        patch("django.contrib.auth.middleware.get_user", return_value=staff),
        patch("config.api.issue_request_token", return_value="test-token"),
        patch("config.views.duplicate_context", return_value={}),
    ):
        yield staff


@pytest.fixture
def client():
    return Client(SERVER_NAME="127.0.0.1")


@pytest.fixture
def fictional_request():
    return {
        "id": 17,
        "resident_name": "Casey Example",
        "phone_number": "07700 900123",
        "town_city": "Bolton",
        "area": "Town Centre",
        "category": "cooling_space",
        "status": "open",
        "priority": "high",
        "created_at": "2026-11-20T10:00:00.000Z",
        "updated_at": "2026-11-20T10:00:00.000Z",
    }


def test_home_displays_staff_dashboard(client):
    with patch("config.dashboard_reports.request_json", return_value=empty_demand()):
        response = client.get("/")

    assert response.status_code == 200
    assert b"Staff Dashboard" in response.content
    assert b"Outstanding requests" in response.content
    assert b"Completed requests" in response.content


def test_request_list_renders_fields_and_bootstrap(client, fictional_request):
    with patch("config.views.fetch_requests", return_value=[fictional_request]):
        response = client.get("/requests/")

    assert response.status_code == 200
    assert b"Casey Example" in response.content
    assert b"cooling_space" in response.content
    assert b"Town Centre" in response.content
    assert b"cdn.jsdelivr.net/npm/bootstrap@5.3.3" in response.content
    assert b"phone_number" not in response.content
    assert fictional_request["phone_number"].encode() not in response.content
    assert b'name="csrfmiddlewaretoken"' in response.content


def test_list_and_detail_use_consistent_status_and_priority_labels(
    client, fictional_request
):
    with (
        patch("config.views.fetch_requests", return_value=[fictional_request]),
        patch("config.views.fetch_request", return_value=fictional_request),
    ):
        list_response = client.get("/requests/")
        detail_response = client.get("/requests/17/")

    for response in (list_response, detail_response):
        assert b'class="request-badge status-open">Open</span>' in response.content
        assert b'class="request-badge priority-high">High</span>' in response.content
    assert b'class="request-mobile-list d-lg-none"' in list_response.content
    assert b'aria-describedby="search-help"' in list_response.content


def test_mobile_list_is_not_inside_desktop_only_container(client, fictional_request):
    class ContainerParser(HTMLParser):
        def __init__(self):
            super().__init__()
            self.div_classes = []
            self.mobile_ancestors = None

        def handle_starttag(self, tag, attrs):
            if tag == "div":
                classes = dict(attrs).get("class", "").split()
                if "request-mobile-list" in classes:
                    self.mobile_ancestors = list(self.div_classes)
                self.div_classes.append(classes)

        def handle_endtag(self, tag):
            if tag == "div":
                self.div_classes.pop()

    with patch("config.views.fetch_requests", return_value=[fictional_request]):
        response = client.get("/requests/")

    parser = ContainerParser()
    parser.feed(response.content.decode())
    assert parser.mobile_ancestors is not None
    assert all("d-none" not in classes for classes in parser.mobile_ancestors)


def test_request_list_shows_empty_state(client):
    with patch("config.views.fetch_requests", return_value=[]):
        response = client.get("/requests/")

    assert response.status_code == 200
    assert b"No support requests have been created yet" in response.content


def test_details_load_only_the_requested_record(
    client, fictional_request
):
    with patch("config.api.request_json", return_value=fictional_request) as request_json:
        response = client.get("/requests/17/")

    assert response.status_code == 200
    assert b"Casey Example" in response.content
    assert b"07700 900123" in response.content
    assert b'name="csrfmiddlewaretoken"' in response.content
    request_json.assert_called_once()
    assert request_json.call_args.args == (ANY, "/api/requests/17")


def test_missing_detail_returns_branded_404(client):
    with patch("config.views.fetch_request", side_effect=RequestNotFound):
        response = client.get("/requests/404/")

    assert response.status_code == 404
    assert b"request not found" in response.content


def test_successful_status_update_posts_json_to_flask(
    client, fictional_request
):
    changed = {**fictional_request, "status": "in_progress"}
    with (
        patch("config.views.fetch_request", side_effect=[fictional_request, changed]),
        patch("config.views.update_request_status", return_value=changed) as update,
    ):
        response = client.post(
            "/requests/17/", {"status": "in_progress"}, follow=True
        )

    assert response.status_code == 200
    assert response.redirect_chain == [("/requests/17/", 302)]
    assert b"Support request status updated" in response.content
    update.assert_called_once_with(ANY, 17, "in_progress")


def test_rejected_status_is_not_sent_to_flask(client, fictional_request):
    with (
        patch("config.views.fetch_request", return_value=fictional_request),
        patch("config.views.update_request_status") as update,
    ):
        response = client.post("/requests/17/", {"status": "not-a-status"})

    assert response.status_code == 400
    assert b"Choose a valid status" in response.content
    update.assert_not_called()


def test_status_update_requires_csrf_token(fictional_request):
    csrf_client = Client(SERVER_NAME="127.0.0.1", enforce_csrf_checks=True)
    with (
        patch("config.views.fetch_request", return_value=fictional_request),
        patch("config.views.update_request_status") as update,
    ):
        response = csrf_client.post(
            "/requests/17/", {"status": "in_progress"}
        )

    assert response.status_code == 403
    update.assert_not_called()


def test_api_validation_error_is_shown_on_details_page(
    client, fictional_request
):
    with (
        patch("config.views.fetch_request", return_value=fictional_request),
        patch(
            "config.views.update_request_status",
            side_effect=APIError(
                "invalid_request",
                "Status was rejected.",
                400,
                {"status": "Choose a supported status."},
            ),
        ),
    ):
        response = client.post("/requests/17/", {"status": "resolved"})

    assert response.status_code == 400
    assert b"Status was rejected" in response.content
    assert b"Choose a supported status" in response.content
    assert b'aria-invalid="true"' in response.content
    assert b'status-help update-error field-errors' in response.content
    # A rejected update must leave the persisted status selected.
    assert b'<option value="open" selected>' in response.content
    assert b'<option value="resolved" selected>' not in response.content


def test_booking_conflict_is_shown_on_status_update(client, fictional_request):
    with (
        patch("config.views.fetch_request", return_value=fictional_request),
        patch(
            "config.views.update_request_status",
            side_effect=APIError("booking_conflict", "Active bookings prevent this update.", 409),
        ),
    ):
        response = client.post("/requests/17/", {"status": "resolved"})

    assert response.status_code == 409
    assert b"Active bookings prevent this update." in response.content
    # A rejected update must leave the persisted status selected.
    assert b'<option value="open" selected>' in response.content
    assert b'<option value="resolved" selected>' not in response.content
    assert b"Save status" in response.content


def test_missing_request_after_status_form_submission_returns_404(
    client, fictional_request
):
    with (
        patch("config.views.fetch_request", return_value=fictional_request),
        patch("config.views.update_request_status", side_effect=RequestNotFound),
    ):
        response = client.post("/requests/17/", {"status": "resolved"})

    assert response.status_code == 404
    assert b"Support request not found" in response.content


def test_api_unavailable_is_shown_without_breaking_request_list(client):
    with patch(
        "config.views.fetch_requests",
        side_effect=APIUnavailable("The Flask API is unavailable."),
    ):
        response = client.get("/requests/")

    assert response.status_code == 503
    assert b"The Flask API is unavailable" in response.content
    assert b"0 results" not in response.content


def test_malformed_api_response_is_reported_as_bad_gateway(client):
    with patch(
        "config.views.fetch_requests",
        side_effect=APIError("invalid_api_response", "Unexpected response from the Flask API.", 502),
    ):
        response = client.get("/requests/")

    assert response.status_code == 502
    assert b"Unexpected response from the Flask API" in response.content


def test_search_posts_town_query_and_combined_filters_to_api(
    client, fictional_request
):
    filtered = {**fictional_request, "status": "in_progress"}
    with (
        patch("config.views.fetch_requests", side_effect=[[fictional_request], [filtered]]) as fetch,
    ):
        response = client.post(
            "/requests/",
            {
                "q": "Bolton",
                "category": "cooling_space",
                "status": "in_progress",
                "priority": "high",
                "area": "Town Centre",
            },
        )

    assert response.status_code == 200
    assert b"Casey Example" in response.content
    assert len(fetch.call_args_list[0].args) == 1
    assert fetch.call_args_list[1].args[1] == {
        "q": "Bolton",
        "category": "cooling_space",
        "status": "in_progress",
        "priority": "high",
        "area": "Town Centre",
    }


@pytest.mark.parametrize(
    "query, forwarded_query",
    [
        ("Bolton", "Bolton"),
        ("bOlToN", "Bolton"),
        ("Town Centre", "Town Centre"),
        ("Bol", "Bolton"),
    ],
)
def test_search_supports_town_and_area_terms(
    client, fictional_request, query, forwarded_query
):
    with patch(
        "config.views.fetch_requests",
        side_effect=[[fictional_request], [fictional_request]],
    ) as fetch:
        response = client.post("/requests/", {"q": query})

    assert response.status_code == 200
    assert fetch.call_args_list[1].args[1] == {"q": forwarded_query}


@pytest.mark.parametrize(
    "resident_name, area, query, expected",
    [
        ("John Bolton", "Town Centre", "Bolton", "Bolton"),
        ("Casey Example", "Ward 2", "wArD 2", "Ward 2"),
        ("John Bolton", "Ward 2", "ward", "Ward 2"),
    ],
)
def test_known_location_is_accepted_despite_name_or_digits(
    client, fictional_request, resident_name, area, query, expected
):
    record = {**fictional_request, "resident_name": resident_name, "area": area}
    with patch(
        "config.views.fetch_requests", side_effect=[[record], [record]]
    ) as fetch:
        response = client.post("/requests/", {"q": query})

    assert response.status_code == 200
    assert fetch.call_args_list[1].args[1] == {"q": expected}


@pytest.mark.parametrize(
    "field, value",
    [
        ("category", "welfare_visit"),
        ("status", "in_progress"),
        ("priority", "urgent"),
    ],
)
def test_individual_filters_are_forwarded_to_flask(
    client, fictional_request, field, value
):
    with patch("config.views.fetch_requests", return_value=[fictional_request]) as fetch:
        response = client.post("/requests/", {field: value})

    assert response.status_code == 200
    assert len(fetch.call_args_list[0].args) == 1
    assert fetch.call_args_list[1].args[1] == {field: value}


def test_filter_choices_include_all_areas_even_when_no_results_match(
    client, fictional_request
):
    with patch(
        "config.views.fetch_requests",
        side_effect=[[fictional_request], []],
    ):
        response = client.post("/requests/", {"status": "resolved"})

    assert response.status_code == 200
    assert b'<option value="Town Centre">' in response.content
    assert b'<option value="Bolton"></option>' in response.content
    assert b'<option value="resolved" selected>' in response.content
    assert b"No support requests match these filters" in response.content


def test_empty_filter_submission_loads_unfiltered_records_once(
    client, fictional_request
):
    with patch("config.views.fetch_requests", return_value=[fictional_request]) as fetch:
        response = client.post("/requests/", {})

    assert response.status_code == 200
    fetch.assert_called_once_with(ANY)
    assert b"Casey Example" in response.content


def test_area_filter_uses_a_known_area(client, fictional_request):
    with patch(
        "config.views.fetch_requests",
        side_effect=[[fictional_request], [fictional_request]],
    ) as fetch:
        response = client.post("/requests/", {"area": "Town Centre"})

    assert response.status_code == 200
    assert len(fetch.call_args_list[0].args) == 1
    assert fetch.call_args_list[1].args[1] == {"area": "Town Centre"}


@pytest.mark.parametrize(
    "query", ["Casey", "Example", "Casey Example", "07700", "900123", "07700 900123"]
)
def test_personal_search_terms_never_reach_flask(client, fictional_request, query):
    with patch(
        "config.views.fetch_requests", return_value=[fictional_request]
    ) as fetch:
        response = client.post("/requests/", {"q": query})

    assert response.status_code == 400
    assert b"Names, phone numbers, and custom text are not searchable" in response.content
    assert query.encode() not in response.content
    fetch.assert_called_once_with(ANY)


def test_ambiguous_partial_location_is_not_forwarded(client, fictional_request):
    other = {**fictional_request, "id": 18, "area": "Town Hall"}
    with patch(
        "config.views.fetch_requests", return_value=[fictional_request, other]
    ) as fetch:
        response = client.post("/requests/", {"q": "Town"})

    assert response.status_code == 400
    fetch.assert_called_once_with(ANY)


def test_invalid_filters_are_reported_without_api_call(
    client, fictional_request
):
    with patch("config.views.fetch_requests") as fetch:
        response = client.post("/requests/", {"category": "invalid"})

    assert response.status_code == 400
    assert b"Choose a valid category" in response.content
    fetch.assert_not_called()


def test_no_search_matches_shows_empty_state(client, fictional_request):
    with patch(
        "config.views.fetch_requests",
        side_effect=[[fictional_request], []],
    ):
        response = client.post("/requests/", {"q": "Bolton"})

    assert response.status_code == 200
    assert b"No support requests match these filters" in response.content


def test_api_error_during_search_is_shown_clearly(client, fictional_request):
    with patch(
        "config.views.fetch_requests",
        side_effect=[[fictional_request], APIUnavailable("The Flask API is unavailable.")],
    ):
        response = client.post("/requests/", {"q": "Bolton"})

    assert response.status_code == 503
    assert b"The Flask API is unavailable" in response.content


def make_response(payload, status=200):
    response = Mock()
    response.status = status
    response.read.return_value = json.dumps(payload).encode("utf-8")
    response.__enter__ = Mock(return_value=response)
    response.__exit__ = Mock(return_value=False)
    return response


def test_http_adapter_encodes_filters_and_decodes_json(staff_authentication):
    with patch("urllib.request.OpenerDirector.open", return_value=make_response({"count": 0, "results": []})) as urlopen:
        result = api.fetch_requests(staff_authentication, {"q": "Bolton", "area": "Town Centre"})

    assert result == []
    sent_request = urlopen.call_args.args[0]
    assert sent_request.full_url.endswith(
        "/api/requests?q=Bolton&area=Town+Centre"
    )
    assert sent_request.method == "GET"
    assert sent_request.get_header("Authorization") == "Bearer test-token"


def test_http_adapter_sends_status_updates_as_json(staff_authentication):
    payload = {
        "id": 17,
        "resident_name": "Casey Example",
        "phone_number": "07700 900123",
        "town_city": "Bolton",
        "area": "Town Centre",
        "category": "cooling_space",
        "status": "resolved",
        "priority": "high",
        "created_at": "2026-11-20T10:00:00.000Z",
        "updated_at": "2026-11-20T10:01:00.000Z",
    }
    with patch("urllib.request.OpenerDirector.open", return_value=make_response(payload)) as urlopen:
        result = api.update_request_status(staff_authentication, 17, "resolved")

    assert result["status"] == "resolved"
    sent_request = urlopen.call_args.args[0]
    assert sent_request.full_url.endswith("/api/requests/17")
    assert sent_request.method == "PATCH"
    assert json.loads(sent_request.data) == {"status": "resolved"}


def test_http_adapter_reports_flask_validation_errors(staff_authentication):
    error = Mock()
    error.read.return_value = json.dumps({
        "error": {
            "code": "invalid_request",
            "message": "Some fields are invalid.",
            "fields": {"status": "Must be one of the supported statuses."},
        }
    }).encode("utf-8")
    error.code = 400
    with patch("urllib.request.OpenerDirector.open", side_effect=api.HTTPError(
        "http://127.0.0.1:5000/api/requests/17",
        400,
        "Bad Request",
        {},
        error,
    )):
        with pytest.raises(APIError) as raised:
            api.update_request_status(staff_authentication, 17, "resolved")

    assert raised.value.code == "invalid_request"
    assert "status" in raised.value.fields


def test_http_adapter_reports_api_unavailable(staff_authentication):
    with patch("urllib.request.OpenerDirector.open", side_effect=URLError("connection refused")):
        with pytest.raises(APIUnavailable):
            api.fetch_requests(staff_authentication)


def test_http_adapter_rejects_non_local_api_url(staff_authentication):
    with (
        override_settings(HEATSHIELD_FLASK_API_URL="http://example.invalid:5000"),
        patch("urllib.request.OpenerDirector.open") as urlopen,
    ):
        with pytest.raises(APIUnavailable, match="address is invalid"):
            api.fetch_requests(staff_authentication)

    urlopen.assert_not_called()


@pytest.mark.parametrize(
    "payload",
    [
        {"count": 0, "results": "not-a-list"},
        {"count": "zero", "results": []},
        {"count": 1, "results": [{"id": 17}]},
    ],
)
def test_http_adapter_rejects_malformed_list_response(payload, staff_authentication):
    with patch("urllib.request.OpenerDirector.open", return_value=make_response(payload)):
        with pytest.raises(APIError, match="Unexpected response"):
            api.fetch_requests(staff_authentication)


def test_http_adapter_rejects_malformed_status_update(staff_authentication):
    with patch("urllib.request.OpenerDirector.open", return_value=make_response({"ok": True})):
        with pytest.raises(APIError, match="Unexpected response"):
            api.update_request_status(staff_authentication, 17, "resolved")
