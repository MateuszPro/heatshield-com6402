"""Exercise private support-location controls through real Django and Flask requests."""

from contextlib import closing
from http.client import IncompleteRead
from io import BytesIO
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlsplit

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from . import api
from .api_tokens import (
    CENTRE_MANAGERS_GROUP,
    REQUEST_EDITORS_GROUP,
    REQUEST_VIEWERS_GROUP,
    VIEWERS_GROUP,
)
from .tests_integration import flask_response


@override_settings(
    HEATSHIELD_API_JWT_SECRET="fictional-request-location-integration-credential",
    HEATSHIELD_FLASK_API_URL="http://127.0.0.1:5000",
)
class SupportLocationInterfaceTests(TestCase):
    values = {
        "resident_name": "Fictional Resident",
        "phone_number": "07700 900123",
        "town_city": "Example Town",
        "area": "Example Ward",
        "category": "cooling_space",
        "priority": "medium",
    }

    @classmethod
    def setUpTestData(cls):
        def staff(name, group):
            user = get_user_model().objects.create_user(name, is_staff=True)
            user.groups.add(Group.objects.create(name=group))
            return user

        cls.editor = staff("location_editor", REQUEST_EDITORS_GROUP)
        cls.viewer = staff("location_viewer", REQUEST_VIEWERS_GROUP)
        cls.booking_viewer = staff("booking_viewer", VIEWERS_GROUP)

    def setUp(self):
        from backend.heatshield_api import create_app

        directory = TemporaryDirectory(prefix="fictional-support-location-")
        self.addCleanup(directory.cleanup)
        self.database = Path(directory.name) / "requests.sqlite3"
        self.flask = create_app(
            {
                "TESTING": True,
                "DATABASE": str(self.database),
                "API_JWT_SECRET": settings.HEATSHIELD_API_JWT_SECRET,
            }
        )
        self.addCleanup(self.flask.extensions["heatshield_engine"].dispose)
        self.calls = []
        self.transport = self.enterContext(
            patch("urllib.request.OpenerDirector.open", side_effect=self.dispatch)
        )
        self.provider = self.enterContext(
            patch(
                "backend.heatshield_api.services.geocoding.GeocodingService.coordinates",
                return_value=(53.512345, -2.412345),
            )
        )
        self.client.force_login(self.editor)

    def dispatch(self, outgoing, timeout):
        self.calls.append(
            (outgoing.get_method(), urlsplit(outgoing.full_url).path, timeout)
        )
        return flask_response(self.flask, outgoing)

    def create(self, **location):
        response = self.client.post(
            reverse("request-create"), {**self.values, **location}
        )
        self.assertEqual(response.status_code, 302)
        with closing(sqlite3.connect(self.database)) as db:
            (request_id,) = db.execute(
                "SELECT max(id) FROM support_requests"
            ).fetchone()
        self.detail = reverse("request-detail", args=[request_id])
        self.action_url = self.detail + "?location=show"
        self.location_alias = reverse("request-location-action", args=[request_id])
        return response

    def detail_location(self):
        response = self.client.get(self.detail, {"location": "show"})
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response.headers["Cache-Control"])
        return response

    def action(self, action, version, **extra):
        if action == "set":
            extra = {
                "town_city": self.values["town_city"],
                "area": self.values["area"],
                **extra,
            }
        return self.client.post(
            self.action_url,
            {
                "action": action,
                "expected_request_updated_at": version,
                **extra,
            },
        )

    def test_creation_can_omit_location_and_ordinary_detail_does_not_fetch_it(self):
        created = self.create()
        self.assertEqual(created.url, self.detail)
        self.assertContains(self.client.get(self.detail), "View support location")
        self.assertFalse(any(path.endswith("/location") for _, path, _ in self.calls))
        self.assertContains(self.detail_location(), "No postcode recorded.")
        self.assertTrue(
            all(
                timeout == settings.HEATSHIELD_API_TIMEOUT
                for _, _, timeout in self.calls
            )
        )
        blank = self.create(postcode="   ")
        self.assertEqual(blank.url, self.detail)
        self.assertEqual(
            self.detail_location().context["support_location"]["position_status"],
            "missing",
        )
        self.provider.assert_not_called()

    def test_create_lookup_shows_canonical_postcode_and_only_approximate_state(self):
        form = self.client.get(reverse("request-create"))
        self.assertContains(form, "Postcodes.io")
        self.assertNotContains(form, "lookup_postcode")
        response = self.create(postcode="bl11aa")
        self.assertIn("?location=show", response.url)
        self.provider.assert_called_once_with("BL1 1AA")
        self.assertEqual(self.calls, [("POST", "/api/requests", 20)])
        page = self.detail_location()
        self.assertContains(page, "BL1 1AA")
        self.assertContains(page, "Approximate postcode position available.")
        self.assertNotContains(page, "53.512345")
        self.assertNotContains(page, "-2.412345")
        self.assertNotContains(page, "google.com/maps")
        self.assertContains(page, "Postcodes.io")
        self.assertNotContains(page, "lookup_postcode")
        self.assertNotContains(page, "Retry postcode lookup")
        self.assertContains(page, "Remove postcode")
        self.assertNotContains(self.client.get(reverse("request-list")), "BL1 1AA")

    def test_provider_failure_after_create_is_a_confirmed_postcode_only_save(self):
        from backend.heatshield_api.errors import ApplicationError

        self.provider.side_effect = ApplicationError(
            "geocoding_unavailable", "private upstream detail", 503
        )
        self.create(postcode="bl11aa")
        page = self.detail_location()
        self.assertContains(page, "Postcode lookup is temporarily unavailable.")
        self.assertContains(page, "Postcode recorded without an approximate position.")
        self.assertContains(page, "Retry postcode lookup")
        self.assertNotContains(page, "private upstream detail")
        self.assertEqual(page.context["support_location"]["postcode"], "BL1 1AA")

    def test_set_retry_then_explicit_remove(self):
        from backend.heatshield_api.errors import ApplicationError

        self.create()
        page = self.detail_location()
        initial = page.context["support_location"]
        self.assertNotContains(page, "Retry postcode lookup")
        self.assertNotContains(page, "Remove postcode")
        self.provider.side_effect = ApplicationError(
            "postcode_not_found", "Fictional missing postcode.", 404
        )
        saved = self.action("set", initial["request_updated_at"], postcode="bl11aa")
        self.assertEqual(saved.status_code, 302)
        missing = self.detail_location()
        self.assertContains(missing, "No current position was found for this postcode.")
        self.assertContains(missing, "Retry postcode lookup")
        self.assertContains(missing, "Remove postcode")
        postcode_only = missing.context["support_location"]
        self.provider.side_effect = None
        self.assertEqual(
            (postcode_only["postcode"], postcode_only["position_status"]),
            ("BL1 1AA", "postcode_only"),
        )
        self.assertEqual(
            self.action(
                "retry_lookup", postcode_only["request_updated_at"]
            ).status_code,
            302,
        )
        positioned = self.detail_location().context["support_location"]
        self.assertEqual(positioned["position_status"], "approximate")
        for confirmation in ("", "no"):
            with self.subTest(confirmation=confirmation):
                denied = self.action(
                    "remove",
                    positioned["request_updated_at"],
                    confirm_remove=confirmation,
                )
                self.assertContains(denied, "Confirm removal", status_code=400)
                self.assertIn("no-store", denied.headers["Cache-Control"])
        self.assertEqual(
            self.action(
                "remove", positioned["request_updated_at"], confirm_remove="on"
            ).status_code,
            302,
        )
        self.assertContains(self.detail_location(), "No postcode recorded.")
        writes = [
            (method, timeout) for method, _, timeout in self.calls if method == "PATCH"
        ]
        self.assertEqual(writes, [("PATCH", 20)] * 3)
        self.assertEqual(self.provider.call_count, 2)

    def test_stale_postcode_change_displays_conflict_and_preserves_saved_location(self):
        self.create(postcode="bl11aa")
        version = self.detail_location().context["support_location"][
            "request_updated_at"
        ]
        self.assertEqual(
            self.action("set", version, postcode="M1 1AA").status_code, 302
        )
        conflict = self.action("remove", version, confirm_remove="on")
        self.assertContains(conflict, "The request changed.", status_code=409)
        self.assertContains(conflict, "M1 1AA", status_code=409)
        self.assertContains(
            conflict, "Review current support location", status_code=409
        )
        self.assertNotContains(conflict, "Save support location", status_code=409)
        self.assertTemplateUsed(conflict, "config/request_detail.html")
        self.assertIn("no-store", conflict.headers["Cache-Control"])
        self.assertEqual(
            self.detail_location().context["support_location"]["postcode"], "M1 1AA"
        )

    def test_invalid_postcode_shows_one_inline_error_and_preserves_draft_and_saved_location(
        self,
    ):
        self.create(postcode="BL1 1AA")
        saved = self.detail_location().context["support_location"]
        self.calls.clear()
        page = self.action(
            "set",
            saved["request_updated_at"],
            town_city="London",
            area="Fictional Borough",
            postcode="not-a-postcode",
        )
        self.assertEqual(page.request["PATH_INFO"], self.detail)
        self.assertTemplateUsed(page, "config/request_detail.html")
        self.assertContains(page, "Enter a full UK postcode.", count=1, status_code=400)
        self.assertContains(page, "Unsaved changes", status_code=400)
        self.assertContains(page, "Saved location:", status_code=400)
        self.assertContains(page, "BL1 1AA", status_code=400)
        self.assertContains(page, 'value="not-a-postcode"', status_code=400)
        self.assertContains(page, 'value="London"', status_code=400)
        self.assertContains(page, 'aria-invalid="true"', status_code=400)
        self.assertContains(page, 'id="support-postcode_error"', status_code=400)
        self.assertRegex(
            str(page.context["location_set_form"]["postcode"]),
            r'aria-describedby="[^"]*\bsupport-postcode_error\b[^"]*"',
        )
        self.assertFalse(any(method == "PATCH" for method, _, _ in self.calls))
        self.assertEqual(page.context["support_location"], saved)
        self.provider.assert_called_once_with("BL1 1AA")

        fixed = self.action(
            "set",
            saved["request_updated_at"],
            town_city="London",
            area="Fictional Borough",
            postcode="sw1a1aa",
        )
        self.assertEqual(fixed.status_code, 302)
        current = self.detail_location().context["support_location"]
        self.assertEqual(
            (current["town_city"], current["area"], current["postcode"]),
            ("London", "Fictional Borough", "SW1A 1AA"),
        )
        self.assertNotEqual(current["request_updated_at"], saved["request_updated_at"])
        self.assertEqual(self.provider.call_count, 2)

    def test_clearing_existing_postcode_inline_requires_explicit_removal(self):
        self.create(postcode="BL1 1AA")
        before = self.detail_location().context["support_location"]
        error = self.action(
            "set", before["request_updated_at"], town_city="Other Town", postcode=""
        )
        self.assertContains(
            error,
            "Use Remove postcode to clear the saved postcode.",
            count=1,
            status_code=400,
        )
        self.assertEqual(error.context["support_location"], before)
        self.assertContains(error, 'value="Other Town"', status_code=400)
        self.assertEqual(self.provider.call_count, 1)

    def test_expanded_detail_separates_location_status_and_emergency_submissions(self):
        self.create(
            description="Fictional neighbour collapsed in the heat.", postcode="BL1 1AA"
        )
        page = self.detail_location()
        forms = re.findall(r"<form\b[^>]*>.*?</form>", page.content.decode(), re.DOTALL)
        for control in ('name="status"', 'value="close_emergency"'):
            (form,) = (f for f in forms if control in f)
            self.assertIn(f'action="{self.detail}"', form)
        for control in ('value="set"', 'value="remove"'):
            (form,) = (f for f in forms if control in f)
            self.assertIn(f'action="{self.action_url}#support-location"', form)
        self.calls.clear()
        malicious = self.client.post(
            self.action_url, {"action": "close_emergency", "status": "resolved"}
        )
        self.assertEqual(malicious.status_code, 400)
        self.assertFalse(
            any(method in ("PATCH", "POST") for method, _, _ in self.calls)
        )
        self.assertContains(self.detail_location(), "Possible emergency")

    def test_invalid_location_versions_require_review_without_reporting_a_conflict(
        self,
    ):
        self.create(postcode="BL1 1AA")
        self.calls.clear()
        for token in (None, "", "   ", "x" * 101, ["first", "second"]):
            with self.subTest(token=token):
                data = {
                    "action": "set",
                    "town_city": "Other Town",
                    "area": "Other Ward",
                    "postcode": "M1 1AA",
                }
                if token is not None:
                    data["expected_request_updated_at"] = token
                page = self.client.post(self.action_url, data)
                self.assertContains(
                    page, "Review current support location", status_code=400
                )
                self.assertNotContains(page, "Save support location", status_code=400)
                self.assertFalse(page.context["location_stale"])
                self.assertEqual(
                    page.context["support_location"]["postcode"], "BL1 1AA"
                )
        self.assertFalse(any(method == "PATCH" for method, _, _ in self.calls))

    def test_invalid_draft_cannot_adopt_a_newer_request_version(self):
        self.create(postcode="BL1 1AA")
        stale = self.detail_location().context["support_location"]["request_updated_at"]
        self.assertEqual(self.action("set", stale, postcode="M1 1AA").status_code, 302)
        page = self.action("set", stale, postcode="invalid")
        self.assertContains(page, "Review current support location", status_code=409)
        self.assertContains(page, "M1 1AA", status_code=409)
        self.assertNotContains(page, 'value="invalid"', status_code=409)
        self.assertNotContains(page, "Save support location", status_code=409)
        self.assertContains(self.detail_location(), "Save support location")

    def test_unchanged_valid_location_skips_provider_and_reports_no_change(self):
        self.create(postcode="BL1 1AA")
        before = self.detail_location().context["support_location"]
        self.assertEqual(
            self.action(
                "set", before["request_updated_at"], postcode="bl11aa"
            ).status_code,
            302,
        )
        page = self.detail_location()
        self.assertContains(page, "No changes to support location.")
        self.assertEqual(page.context["support_location"], before)
        self.provider.assert_called_once_with("BL1 1AA")

    def test_failed_retry_is_distinct_from_uncertain_write(self):
        from backend.heatshield_api.errors import ApplicationError

        self.provider.side_effect = ApplicationError(
            "postcode_not_found", "Fictional miss.", 404
        )
        self.create(postcode="BL1 1AA")
        before = self.detail_location().context["support_location"]
        for code, status, wording in (
            ("geocoding_unavailable", 503, "temporarily unavailable"),
            ("geocoding_invalid_response", 502, "unusable position"),
            ("postcode_not_found", 404, "No current position was found"),
        ):
            with self.subTest(code=code):
                self.provider.side_effect = ApplicationError(
                    code, "fictional private detail", status
                )
                response = self.action("retry_lookup", before["request_updated_at"])
                self.assertContains(response, wording, status_code=status)
                self.assertContains(
                    response, "This lookup made no changes.", status_code=status
                )
                self.assertNotContains(
                    response, "fictional private detail", status_code=status
                )
                self.assertEqual(
                    self.detail_location().context["support_location"], before
                )

        def timeout_after_commit(outgoing, timeout):
            result = self.dispatch(outgoing, timeout)
            result.close()
            raise TimeoutError

        self.transport.side_effect = timeout_after_commit
        self.transport.reset_mock()
        uncertain = self.action("set", before["request_updated_at"], postcode="M1 1AA")
        self.assertContains(uncertain, "could not be confirmed", status_code=503)
        self.assertIn("no-store", uncertain.headers["Cache-Control"])
        self.transport.assert_called_once()
        self.transport.side_effect = self.dispatch
        self.assertEqual(
            self.detail_location().context["support_location"]["postcode"], "M1 1AA"
        )

    def test_truncated_or_inconsistent_write_error_reports_uncertainty_without_retry(
        self,
    ):
        class InterruptedBody(BytesIO):
            def read(self, *args):
                raise IncompleteRead(b"")

        self.create(postcode="BL1 1AA")
        version = self.detail_location().context["support_location"][
            "request_updated_at"
        ]
        for action, status, body in (
            ("remove", 503, InterruptedBody()),
            ("remove", 502, BytesIO(b'{"error":{"code":[]}}')),
            ("retry_lookup", 503, BytesIO(b'{"error":{"code":"postcode_not_found"}}')),
            ("remove", 503, BytesIO(b'{"error":{"code":"geocoding_unavailable"}}')),
        ):
            with self.subTest(action=action, status=status, body=body):
                self.transport.side_effect = HTTPError(
                    "http://127.0.0.1/", status, "test response", {}, body
                )
                self.transport.reset_mock()
                values = {"confirm_remove": "on"} if action == "remove" else {}
                page = self.action(action, version, **values)
                self.assertContains(page, "could not be confirmed", status_code=status)
                self.assertIn("no-store", page.headers["Cache-Control"])
                self.transport.assert_called_once()

    def test_closed_and_read_only_access_enforces_permissions_and_csrf(self):
        self.create(postcode="BL1 1AA")
        version = self.detail_location().context["support_location"][
            "request_updated_at"
        ]
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.editor)
        payload = {
            "action": "remove",
            "expected_request_updated_at": version,
            "confirm_remove": "on",
        }
        for url in (self.action_url, self.detail, reverse("request-create")):
            with self.subTest(url=url):
                rejected = csrf.post(url, payload)
                self.assertEqual(rejected.status_code, 403)
                self.assertIn("no-store", rejected.headers["Cache-Control"])
        self.assertEqual(self.client.get(self.location_alias).status_code, 405)
        self.client.force_login(self.viewer)
        page = self.detail_location()
        self.assertContains(page, "BL1 1AA")
        self.assertNotContains(page, "Save support location")
        self.assertEqual(self.client.post(self.action_url, payload).status_code, 403)
        self.client.force_login(self.booking_viewer)
        for denied in (
            self.client.get(self.detail, {"location": "show"}),
            self.client.post(self.action_url, payload),
            self.client.post(reverse("request-create"), self.values),
        ):
            self.assertEqual(denied.status_code, 403)
            self.assertIn("no-store", denied.headers["Cache-Control"])
        self.client.force_login(self.editor)
        self.assertEqual(
            self.client.post(self.detail, {"status": "resolved"}).status_code, 302
        )
        closed = self.detail_location()
        self.assertContains(closed, "BL1 1AA")
        self.assertNotContains(closed, "Save support location")
        rejected = self.action(
            "remove",
            closed.context["support_location"]["request_updated_at"],
            confirm_remove="on",
        )
        self.assertContains(rejected, "This request is closed", status_code=409)
        self.assertEqual(
            self.detail_location().context["support_location"]["postcode"], "BL1 1AA"
        )

    def test_location_forms_reject_coordinates_and_cannot_submit_unrelated_mutations(
        self,
    ):
        for extra in (
            {"latitude": "0"},
            {"longitude": "0"},
            {"postcode": "invalid"},
        ):
            with self.subTest(extra=extra):
                response = self.client.post(
                    reverse("request-create"), {**self.values, **extra}
                )
                self.assertEqual(response.status_code, 400)
                self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertFalse(self.calls)
        self.create(postcode="BL1 1AA")
        version = self.detail_location().context["support_location"][
            "request_updated_at"
        ]
        for payload in (
            {"action": "set", "status": "resolved"},
            {"postcode": "M1 1AA", "status": "resolved"},
            {"action": "close_emergency", "postcode": "M1 1AA"},
        ):
            with self.subTest(payload=payload):
                self.assertEqual(
                    self.client.post(self.detail, payload).status_code, 400
                )
        for extra in ({"status": "resolved"}, {"latitude": "0"}, {"flag_id": "2"}):
            with self.subTest(extra=extra):
                self.assertEqual(
                    self.action("set", version, postcode="M1 1AA", **extra).status_code,
                    400,
                )
        self.assertFalse(any(method == "PATCH" for method, _, _ in self.calls))
        self.assertEqual(
            self.detail_location().context["support_location"]["request_updated_at"],
            version,
        )

    @override_settings(
        HEATSHIELD_MAPS_ENABLED=True,
        HEATSHIELD_GOOGLE_MAPS_API_KEY="fictional-map-rendering",
        HEATSHIELD_GOOGLE_MAPS_MAP_ID="DEMO_MAP_ID",
    )
    def test_map_workspace_fetches_only_centres_and_never_receives_resident_location(
        self,
    ):
        self.create(postcode="BL1 1AA")
        self.client.force_login(self.booking_viewer)
        self.editor.groups.add(Group.objects.create(name=CENTRE_MANAGERS_GROUP))
        api.create_centre(
            self.editor,
            {
                "name": "Fictional Map Hall",
                "area": "Example Ward",
                "capacity": 2,
                "latitude": 51.5,
                "longitude": -2.5,
                "location_source": "manual",
                "location_confirmed": True,
            },
        )
        self.calls.clear()
        response = self.client.get(reverse("centre-map"))
        self.assertContains(response, 'sandbox="allow-scripts"')
        self.assertContains(response, "Fictional Map Hall")
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "BL1 1AA")
        self.assertNotContains(response, "53.512345")
        self.assertNotContains(response, "-2.412345")
        self.assertEqual([path for _, path, _ in self.calls], ["/api/centres"])

    def test_private_or_malformed_location_responses_fail_closed(self):
        self.create(postcode="BL1 1AA")
        private = {
            "town_city": self.values["town_city"],
            "area": self.values["area"],
            "postcode": "BL1 1AA",
            "position_status": "approximate",
            "request_updated_at": "2026-01-01T00:00:00.000Z",
        }
        for changed in (
            {"town_city": 42},
            {"area": None},
            {"latitude": 53.5},
            {"longitude": 0},
            {"postcode": None},
            {"postcode": "bl11aa"},
            {"position_status": "unknown"},
            {"request_updated_at": None},
        ):
            with self.subTest(changed=changed):
                with self.assertRaises(api.APIError):
                    api._validated_request_location({**private, **changed})

        def unavailable(outgoing, timeout):
            if urlsplit(outgoing.full_url).path.endswith("/location"):
                raise TimeoutError
            return self.dispatch(outgoing, timeout)

        self.transport.side_effect = unavailable
        page = self.detail_location()
        self.assertContains(
            page, "Support location information is temporarily unavailable."
        )
        self.assertNotContains(page, "BL1 1AA")
