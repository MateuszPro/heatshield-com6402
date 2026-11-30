"""Django dashboard links, download authorisation and safe failure responses."""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied
from django.test import Client, TestCase
from django.urls import reverse

from .api import APIError
from .api_tokens import (
    AUDIT_VIEWERS_GROUP,
    EDITORS_GROUP,
    REQUEST_EDITORS_GROUP,
    REQUEST_VIEWERS_GROUP,
    VIEWERS_GROUP,
)
from .tests_dashboard import empty_demand, occupancy


class ReportExportAccessTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_user("export-staff", is_staff=True)
        cls.groups = {
            name: Group.objects.create(name=name)
            for name in (
                REQUEST_VIEWERS_GROUP,
                REQUEST_EDITORS_GROUP,
                VIEWERS_GROUP,
                EDITORS_GROUP,
                AUDIT_VIEWERS_GROUP,
            )
        }

    def setUp(self):
        self.client.force_login(self.staff)
        self.url = reverse("report-export")
        self.fetch = self.enterContext(patch("config.report_export.download_summary"))
        self.fetch.return_value = b"validated report bytes"

    def grant(self, *names):
        self.staff.groups.set([self.groups[name] for name in names])

    def assert_private(self, response):
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(response["Referrer-Policy"], "no-referrer")
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")

    def test_dashboard_visibility_and_all_read_grant_combinations(self):
        def panel(user, path, **kwargs):
            return {
                "/api/reports/demand": empty_demand,
                "/api/reports/occupancy": occupancy,
            }[path]()

        with patch(
            "config.dashboard_reports.request_json", side_effect=panel
        ) as panels:
            for request_group in (REQUEST_VIEWERS_GROUP, REQUEST_EDITORS_GROUP):
                for booking_group in (VIEWERS_GROUP, EDITORS_GROUP):
                    with self.subTest(groups=(request_group, booking_group)):
                        self.grant(request_group, booking_group)
                        page = self.client.get(reverse("home"))
                        for fmt in ("csv", "json"):
                            self.assertContains(page, f'href="{self.url}?format={fmt}"')
                        self.assertContains(page, "Export Reports")
                        self.assertContains(page, "Cooling-centre occupancy")
                        self.assertContains(page, "Outstanding requests")
                        self.assertEqual(panels.call_count, 2)
                        self.fetch.assert_not_called()
                        response = self.client.get(self.url, {"format": "csv"})
                        self.fetch.assert_called_once_with(self.staff, "csv")
                        self.assertEqual(response.content, self.fetch.return_value)
                        self.assert_private(response)
                        panels.reset_mock()
                        self.fetch.reset_mock()

    def test_restricted_staff_and_revocation_apply_on_next_request(self):
        self.grant(REQUEST_VIEWERS_GROUP, VIEWERS_GROUP)
        self.assertEqual(self.client.get(self.url, {"format": "json"}).status_code, 200)
        self.fetch.reset_mock()
        for names in (
            (REQUEST_VIEWERS_GROUP,),
            (VIEWERS_GROUP,),
            (AUDIT_VIEWERS_GROUP,),
            (),
        ):
            with self.subTest(names=names):
                self.grant(*names)
                with patch(
                    "config.dashboard_reports.request_json", return_value=empty_demand()
                ):
                    page = self.client.get(reverse("home"))
                self.assertNotIn(b"Download CSV", page.content)
                self.assertNotIn(b"Download JSON", page.content)
                if names == (AUDIT_VIEWERS_GROUP,):
                    self.assertRedirects(
                        page, reverse("audit-list"), fetch_redirect_response=False
                    )
                denied = self.client.get(self.url, {"format": "json"})
                self.assertEqual(denied.status_code, 403)
                self.assert_private(denied)
        self.staff.is_superuser = True
        self.staff.save(update_fields=["is_superuser"])
        self.assertEqual(self.client.get(self.url, {"format": "csv"}).status_code, 403)
        self.fetch.assert_not_called()

    def test_panel_outage_does_not_fetch_or_hide_authorised_downloads(self):
        self.grant(REQUEST_VIEWERS_GROUP, VIEWERS_GROUP)
        with patch(
            "config.dashboard_reports.request_json",
            side_effect=[empty_demand(), APIError("api_unavailable", "private", 503)],
        ):
            page = self.client.get(reverse("home"))
        self.assertContains(page, "Outstanding requests")
        self.assertContains(page, "Cooling-centre figures are temporarily unavailable")
        self.assertContains(page, "Download CSV")
        self.assertContains(page, "Download JSON")
        self.fetch.assert_not_called()

    def test_anonymous_inactive_and_non_staff_follow_staff_login(self):
        self.grant(REQUEST_VIEWERS_GROUP, VIEWERS_GROUP)
        self.client.logout()
        anonymous = self.client.get(self.url, {"format": "csv"})
        self.assertEqual(anonymous.status_code, 302)
        self.assertTrue(anonymous.url.startswith(reverse("login") + "?"))
        self.assert_private(anonymous)
        for staff, active in ((False, True), (True, False)):
            with self.subTest(staff=staff, active=active):
                self.staff.is_staff, self.staff.is_active = staff, active
                self.staff.save(update_fields=["is_staff", "is_active"])
                self.client.force_login(self.staff)
                response = self.client.get(self.url, {"format": "csv"})
                self.assertEqual(response.status_code, 302)
                self.assertTrue(response.url.startswith(reverse("login") + "?"))
                self.assert_private(response)
        self.fetch.assert_not_called()

    def test_invalid_parameters_and_methods_never_fetch_a_report(self):
        self.grant(REQUEST_EDITORS_GROUP, EDITORS_GROUP)
        for query in (
            "",
            "format=",
            "format=pdf",
            "x=json",
            "format=csv&format=json",
            "format=csv&format=csv",
            "format=json&other=1",
            "format=%ff",
            "format=%",
            "format=json&",
            "format=" + "x" * 200,
        ):
            with self.subTest(query=query):
                response = self.client.get(self.url, QUERY_STRING=query)
                self.assertEqual(response.status_code, 400)
                self.assertFalse(response.has_header("Content-Disposition"))
                self.assert_private(response)
        for method in ("HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"):
            with self.subTest(method=method):
                response = self.client.generic(method, self.url + "?format=json")
                self.assertEqual(response.status_code, 405)
                self.assertEqual(response["Allow"], "GET")
                self.assert_private(response)
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.staff)
        csrf_error = csrf_client.post(self.url, {})
        self.assertEqual(csrf_error.status_code, 403)
        self.assert_private(csrf_error)
        self.fetch.assert_not_called()

    def test_export_errors_are_private_dashboard_links_without_attachments(self):
        self.grant(REQUEST_EDITORS_GROUP, EDITORS_GROUP)
        for error, status in (
            (PermissionDenied("private identity"), 403),
            (APIError("forbidden", "private upstream", 403), 403),
            (APIError("invalid_api_response", "private upstream", 502), 502),
            (APIError("api_unavailable", "private upstream", 503), 503),
        ):
            with self.subTest(error=error):
                self.fetch.side_effect = error
                response = self.client.get(self.url, {"format": "csv"})
                self.assertContains(response, "Return to dashboard", status_code=status)
                self.assertNotContains(response, str(error), status_code=status)
                self.assertFalse(response.has_header("Content-Disposition"))
                self.assert_private(response)
