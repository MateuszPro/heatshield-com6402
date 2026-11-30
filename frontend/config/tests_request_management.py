"""Exercise support-request editing and soft deletion against real Flask routes."""

import json
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from urllib.error import URLError

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from backend.heatshield_api import create_app
from .api import APIError, APIUnavailable
from .api_tokens import issue_booking_token, issue_centre_token, issue_request_token
from .tests_integration import flask_response


@override_settings(
    HEATSHIELD_API_JWT_SECRET="test-only-request-management-secret-123456789",
    HEATSHIELD_FLASK_API_URL="http://127.0.0.1:5000",
)
class RequestManagementTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        def group(name):
            return Group.objects.get_or_create(name=name)[0]

        users = get_user_model().objects
        cls.editor = users.create_user(username="request-editor", is_staff=True)
        cls.editor.groups.add(
            group("HeatShield Request Editors"),
            group("HeatShield Booking Editors"),
            group("HeatShield Centre Managers"),
        )
        cls.viewer = users.create_user(username="request-viewer", is_staff=True)
        cls.viewer.groups.add(group("HeatShield Request Viewers"))
        cls.unauthorised = users.create_user(username="request-none", is_staff=True)

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.flask = create_app(
            {
                "TESTING": True,
                "DATABASE": str(Path(directory.name) / "requests.sqlite3"),
                "API_JWT_SECRET": settings.HEATSHIELD_API_JWT_SECRET,
            }
        )
        self.addCleanup(self.flask.extensions["heatshield_engine"].dispose)
        self.outgoing = []
        self.record = self.create_request()

    # ---- helpers -------------------------------------------------------

    def request_headers(self):
        return {"Authorization": f"Bearer {issue_request_token(self.editor)}"}

    def create_request(
        self,
        *,
        name="Fictional Resident",
        description="Needs a cool place.",
        category="welfare_visit",
        priority="medium",
    ):
        response = self.flask.test_client().post(
            "/api/requests",
            headers=self.request_headers(),
            json={
                "resident_name": name,
                "phone_number": "07700 900123",
                "town_city": "Bolton",
                "area": "Town Centre",
                "category": category,
                "priority": priority,
                "description": description,
            },
        )
        self.assertEqual(response.status_code, 201)
        return response.get_json()

    def flask_patch(self, request_id, **changes):
        response = self.flask.test_client().patch(
            f"/api/requests/{request_id}", headers=self.request_headers(), json=changes
        )
        self.assertEqual(response.status_code, 200)
        return response.get_json()

    def flask_get(self, request_id):
        response = self.flask.test_client().get(
            f"/api/requests/{request_id}", headers=self.request_headers()
        )
        self.assertEqual(response.status_code, 200)
        return response.get_json()

    def flask_transport(self, outgoing, timeout):
        self.outgoing.append(outgoing)
        return flask_response(self.flask, outgoing)

    def api(self):
        return patch(
            "urllib.request.OpenerDirector.open", side_effect=self.flask_transport
        )

    def row(self, request_id):
        with closing(sqlite3.connect(self.flask.config["DATABASE"])) as connection:
            connection.row_factory = sqlite3.Row
            return connection.execute(
                "SELECT * FROM support_requests WHERE id = ?", (request_id,)
            ).fetchone()

    def audit_actions(self):
        with closing(sqlite3.connect(self.flask.config["DATABASE"])) as connection:
            return [
                row[0]
                for row in connection.execute(
                    "SELECT action FROM audit_logs ORDER BY id"
                )
            ]

    def edit_payload(self, record, **overrides):
        values = {
            "resident_name": record["resident_name"],
            "phone_number": record["phone_number"],
            "description": record["description"] or "",
            "category": record["category"],
            "priority": record["priority"],
            "expected_request_updated_at": record["updated_at"],
        }
        values.update(overrides)
        return values

    def delete_payload(self, record, confirm=True):
        data = {"expected_request_updated_at": record["updated_at"]}
        if confirm:
            data["confirm_delete"] = "on"
        return data

    def make_centre(self, name="Fictional Centre", capacity=3):
        response = self.flask.test_client().post(
            "/api/centres",
            headers={"Authorization": f"Bearer {issue_centre_token(self.editor)}"},
            json={"name": name, "capacity": capacity},
        )
        self.assertEqual(response.status_code, 201)
        return response.get_json()["id"]

    def make_booking(self, request_id, centre_id):
        response = self.flask.test_client().post(
            "/api/bookings",
            headers={"Authorization": f"Bearer {issue_booking_token(self.editor)}"},
            json={"request_id": request_id, "centre_id": centre_id},
        )
        self.assertEqual(response.status_code, 201)
        return response.get_json()

    # ---- access and navigation ----------------------------------------

    def test_anonymous_and_read_only_staff_cannot_manage_requests(self):
        for name in ("request-edit", "request-delete"):
            url = reverse(name, args=[self.record["id"]])
            response = self.client.get(url)
            self.assertEqual(response.status_code, 302)
            self.assertTrue(response["Location"].startswith("/login/"))

        for user in (self.viewer, self.unauthorised):
            self.client.force_login(user)
            with patch("urllib.request.OpenerDirector.open") as transport:
                for name in ("request-edit", "request-delete"):
                    url = reverse(name, args=[self.record["id"]])
                    self.assertEqual(self.client.get(url).status_code, 403)
                    self.assertEqual(self.client.post(url, {}).status_code, 403)
            transport.assert_not_called()

    def test_detail_shows_edit_and_delete_only_to_request_editors(self):
        self.client.force_login(self.editor)
        with self.api():
            detail = self.client.get(
                reverse("request-detail", args=[self.record["id"]])
            )
        self.assertContains(detail, "Edit request")
        self.assertContains(detail, "Delete request")

        self.client.force_login(self.viewer)
        with self.api():
            detail = self.client.get(
                reverse("request-detail", args=[self.record["id"]])
            )
        self.assertNotContains(detail, "Edit request")
        self.assertNotContains(detail, "Delete request")

    # ---- editing --------------------------------------------------------

    def test_edit_form_is_prepopulated_with_the_current_version(self):
        self.client.force_login(self.editor)
        with self.api():
            response = self.client.get(
                reverse("request-edit", args=[self.record["id"]])
            )

        self.assertEqual(response.status_code, 200)
        form = response.context["form"]
        self.assertEqual(form.initial["resident_name"], self.record["resident_name"])
        self.assertEqual(form.initial["phone_number"], self.record["phone_number"])
        self.assertEqual(form.initial["category"], self.record["category"])
        self.assertEqual(
            form.initial["expected_request_updated_at"], self.record["updated_at"]
        )
        self.assertContains(response, f'value="{self.record["updated_at"]}"')

    def test_editor_updates_fields_and_keeps_status_and_location(self):
        before = self.row(self.record["id"])
        self.client.force_login(self.editor)
        with self.api():
            response = self.client.post(
                reverse("request-edit", args=[self.record["id"]]),
                self.edit_payload(
                    self.record,
                    resident_name="Fictional Updated Resident",
                    phone_number="07700 900999",
                    description="Updated fictional details.",
                    category="practical_assistance",
                    priority="high",
                ),
                follow=True,
            )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Support request #")
        after = self.row(self.record["id"])
        self.assertEqual(after["resident_name"], "Fictional Updated Resident")
        self.assertEqual(after["phone_number"], "07700 900999")
        self.assertEqual(after["category"], "practical_assistance")
        self.assertEqual(after["priority"], "high")
        self.assertEqual(after["status"], before["status"])
        self.assertEqual(after["town_city"], before["town_city"])
        self.assertEqual(after["area"], before["area"])
        self.assertGreater(after["updated_at"], before["updated_at"])
        self.assertIn("request.updated", self.audit_actions())

    def test_invalid_edit_is_rejected_before_the_api_call(self):
        self.client.force_login(self.editor)
        with patch("urllib.request.OpenerDirector.open") as transport:
            response = self.client.post(
                reverse("request-edit", args=[self.record["id"]]),
                self.edit_payload(
                    self.record,
                    resident_name="",
                    phone_number="abc",
                    category="unknown",
                    priority="urgent",
                ),
            )
        self.assertEqual(response.status_code, 400)
        transport.assert_not_called()
        self.assertContains(response, "Check the highlighted fields.", status_code=400)
        self.assertEqual(
            self.row(self.record["id"])["resident_name"], "Fictional Resident"
        )

    def test_unchanged_edit_reports_no_changes_and_writes_no_audit(self):
        audit_before = self.audit_actions()
        self.client.force_login(self.editor)
        with self.api():
            response = self.client.post(
                reverse("request-edit", args=[self.record["id"]]),
                self.edit_payload(self.record),
                follow=True,
            )
        self.assertContains(response, "No changes were made")
        self.assertEqual(
            self.row(self.record["id"])["updated_at"], self.record["updated_at"]
        )
        self.assertEqual(self.audit_actions(), audit_before)

    def test_stale_edit_shows_latest_information_without_retrying(self):
        self.client.force_login(self.editor)
        stale = self.record
        latest = self.flask_patch(
            stale["id"],
            priority="urgent",
            description="Latest concurrent description.",
        )
        with self.api():
            response = self.client.post(
                reverse("request-edit", args=[self.record["id"]]),
                self.edit_payload(stale, resident_name="Fictional Proposed Name"),
            )

        self.assertEqual(response.status_code, 409)
        self.assertContains(
            response,
            "This request changed since you opened it. Nothing was saved.",
            status_code=409,
        )
        self.assertContains(response, "Latest stored information", status_code=409)
        self.assertContains(response, "Latest concurrent description.", status_code=409)
        self.assertContains(
            response, "Your proposed changes (not saved)", status_code=409
        )
        self.assertContains(
            response, 'value="Fictional Proposed Name"', status_code=409
        )
        self.assertContains(
            response, f'value="{latest["updated_at"]}"', status_code=409
        )
        current = self.flask_get(stale["id"])
        self.assertEqual(current["resident_name"], "Fictional Resident")
        self.assertEqual(current["priority"], "urgent")
        self.assertEqual(current["description"], "Latest concurrent description.")
        self.assertEqual(current["updated_at"], latest["updated_at"])

    def test_description_change_runs_the_emergency_check(self):
        self.client.force_login(self.editor)
        with self.api():
            response = self.client.post(
                reverse("request-edit", args=[self.record["id"]]),
                self.edit_payload(
                    self.record,
                    description="He has chest pain and cannot breathe.",
                ),
                follow=True,
            )

        self.assertContains(response, "Possible emergency")
        current = self.flask_get(self.record["id"])
        self.assertEqual(current["emergency"]["status"], "open")
        self.assertEqual(current["description_revision"], 2)

    def test_edit_transport_failure_never_reports_success(self):
        self.client.force_login(self.editor)

        def failing_patch(outgoing, timeout):
            self.outgoing.append(outgoing)
            if outgoing.get_method() == "PATCH":
                raise URLError("fictional private transport detail")
            return flask_response(self.flask, outgoing)

        with patch("urllib.request.OpenerDirector.open", side_effect=failing_patch):
            response = self.client.post(
                reverse("request-edit", args=[self.record["id"]]),
                self.edit_payload(self.record, resident_name="Fictional Lost Update"),
                follow=True,
            )

        self.assertContains(response, "outcome could not be confirmed")
        self.assertNotContains(response, "fictional private transport detail")
        self.assertEqual(
            self.row(self.record["id"])["resident_name"], "Fictional Resident"
        )

    def test_missing_and_already_deleted_requests_cannot_be_edited(self):
        self.client.force_login(self.editor)
        with self.api():
            missing = self.client.get(reverse("request-edit", args=[9999]))
            self.assertEqual(missing.status_code, 404)
            self.assertContains(missing, "Support request not found.", status_code=404)

            self.client.post(
                reverse("request-delete", args=[self.record["id"]]),
                self.delete_payload(self.record),
            )
            deleted = self.client.get(reverse("request-edit", args=[self.record["id"]]))
        self.assertEqual(deleted.status_code, 404)

    # ---- deletion -------------------------------------------------------

    def test_delete_confirmation_explains_the_soft_delete(self):
        self.client.force_login(self.editor)
        with self.api():
            response = self.client.get(
                reverse("request-delete", args=[self.record["id"]])
            )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "soft delete")
        self.assertContains(response, "audit history")
        self.assertContains(response, 'name="confirm_delete"')
        self.assertContains(response, f'value="{self.record["updated_at"]}"')

    def test_delete_requires_explicit_confirmation(self):
        self.client.force_login(self.editor)
        with self.api():
            response = self.client.post(
                reverse("request-delete", args=[self.record["id"]]),
                self.delete_payload(self.record, confirm=False),
            )
        self.assertEqual(response.status_code, 400)
        self.assertContains(
            response, "Confirm that you want to delete", status_code=400
        )
        self.assertEqual(
            [call for call in self.outgoing if call.get_method() == "DELETE"], []
        )
        self.assertIsNone(self.row(self.record["id"])["deleted_at"])

    def test_delete_requires_exactly_one_confirmation_and_version(self):
        self.client.force_login(self.editor)
        url = reverse("request-delete", args=[self.record["id"]])
        version = self.record["updated_at"]
        cases = (
            {"confirm_delete": ["on", "on"], "expected_request_updated_at": version},
            {"confirm_delete": "false", "expected_request_updated_at": version},
            {"confirm_delete": "off", "expected_request_updated_at": version},
            {"confirm_delete": "on", "expected_request_updated_at": ""},
            {"confirm_delete": "on", "expected_request_updated_at": "   "},
            {
                "confirm_delete": "on",
                "expected_request_updated_at": [version, version],
            },
            {"confirm_delete": "on"},
        )
        for data in cases:
            self.outgoing.clear()
            with self.api():
                response = self.client.post(url, data)
            self.assertEqual(response.status_code, 400, data)
            self.assertEqual(
                [call for call in self.outgoing if call.get_method() == "DELETE"],
                [],
                data,
            )
            self.assertIsNone(self.row(self.record["id"])["deleted_at"], data)

    def test_successful_delete_hides_the_request_and_preserves_history(self):
        self.client.force_login(self.editor)
        with self.api():
            dashboard_before = self.client.get(reverse("home"))
            response = self.client.post(
                reverse("request-delete", args=[self.record["id"]]),
                self.delete_payload(self.record),
                follow=True,
            )
            dashboard_after = self.client.get(reverse("home"))
            results = self.client.get(reverse("request-list"))

        self.assertContains(response, "deleted. It is hidden from lists")
        self.assertIsNotNone(self.row(self.record["id"])["deleted_at"])
        self.assertIn("request.deleted", self.audit_actions())
        self.assertNotContains(results, self.record["resident_name"])
        self.assertEqual(
            dashboard_after.context["demand"]["kpis"]["total"],
            dashboard_before.context["demand"]["kpis"]["total"] - 1,
        )

    def test_stale_delete_shows_the_latest_version_and_requires_new_confirmation(self):
        self.client.force_login(self.editor)
        stale = self.record
        latest = self.flask_patch(
            stale["id"],
            priority="high",
            description="Changed description before deletion.",
        )
        with self.api():
            response = self.client.post(
                reverse("request-delete", args=[self.record["id"]]),
                self.delete_payload(stale),
            )
        self.assertEqual(response.status_code, 409)
        self.assertContains(response, "Nothing was deleted", status_code=409)
        self.assertContains(
            response, "Changed description before deletion.", status_code=409
        )
        self.assertContains(
            response, f'value="{latest["updated_at"]}"', status_code=409
        )
        self.assertIsNone(self.row(self.record["id"])["deleted_at"])

        with self.api():
            response = self.client.post(
                reverse("request-delete", args=[self.record["id"]]),
                self.delete_payload(latest),
            )
        self.assertEqual(response.status_code, 302)
        self.assertIsNotNone(self.row(self.record["id"])["deleted_at"])

    def test_active_booking_blocks_deletion(self):
        cooling = self.create_request(category="cooling_space")
        self.make_booking(cooling["id"], self.make_centre())

        self.client.force_login(self.editor)
        with self.api():
            response = self.client.post(
                reverse("request-delete", args=[cooling["id"]]),
                self.delete_payload(cooling),
            )
        self.assertEqual(response.status_code, 409)
        self.assertContains(
            response, "Cancel the booking before deleting the request", status_code=409
        )
        self.assertIsNone(self.row(cooling["id"])["deleted_at"])

    def test_open_emergency_flag_blocks_deletion(self):
        emergency = self.create_request(
            description="He has chest pain and cannot breathe."
        )
        self.assertEqual(self.flask_get(emergency["id"])["emergency"]["status"], "open")

        self.client.force_login(self.editor)
        with self.api():
            response = self.client.post(
                reverse("request-delete", args=[emergency["id"]]),
                self.delete_payload(emergency),
            )
        self.assertEqual(response.status_code, 409)
        self.assertContains(
            response, "Review and close it before deleting", status_code=409
        )
        self.assertIsNone(self.row(emergency["id"])["deleted_at"])

    def test_csrf_protection_is_enforced_for_edit_and_delete(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.editor)
        edit_url = reverse("request-edit", args=[self.record["id"]])
        delete_url = reverse("request-delete", args=[self.record["id"]])

        with patch("urllib.request.OpenerDirector.open") as transport:
            edit = client.post(edit_url, self.edit_payload(self.record))
            delete = client.post(delete_url, self.delete_payload(self.record))
        self.assertEqual(edit.status_code, 403)
        self.assertEqual(delete.status_code, 403)
        transport.assert_not_called()
        self.assertEqual(
            self.row(self.record["id"])["resident_name"], "Fictional Resident"
        )

    def test_uncertain_delete_does_not_retry(self):
        self.client.force_login(self.editor)

        def failing_delete(outgoing, timeout):
            self.outgoing.append(outgoing)
            if outgoing.get_method() == "DELETE":
                raise URLError("fictional private transport detail")
            return flask_response(self.flask, outgoing)

        with patch("urllib.request.OpenerDirector.open", side_effect=failing_delete):
            response = self.client.post(
                reverse("request-delete", args=[self.record["id"]]),
                self.delete_payload(self.record),
                follow=True,
            )
        self.assertContains(response, "outcome could not be confirmed")
        self.assertIsNone(self.row(self.record["id"])["deleted_at"])
        self.assertEqual(
            len([call for call in self.outgoing if call.get_method() == "DELETE"]), 1
        )

    # ---- reflected in the rest of the interface -------------------------

    def test_category_update_is_reflected_in_filtering_and_dashboard(self):
        self.client.force_login(self.editor)
        with self.api():
            updated = self.client.post(
                reverse("request-edit", args=[self.record["id"]]),
                self.edit_payload(self.record, category="cooling_space"),
            )
            results = self.client.post(
                reverse("request-list"), {"category": "cooling_space"}
            )
            dashboard = self.client.get(reverse("home"))

        self.assertEqual(updated.status_code, 302)
        self.assertContains(results, self.record["resident_name"])
        self.assertEqual(
            dashboard.context["demand"]["categories"]["cooling_space"]["total"], 1
        )

    # ---- failure paths ---------------------------------------------------

    def test_load_failures_render_safe_pages(self):
        self.client.force_login(self.editor)
        with patch(
            "config.request_management.fetch_request",
            side_effect=APIUnavailable(),
        ):
            edit = self.client.get(reverse("request-edit", args=[1]))
            delete = self.client.get(reverse("request-delete", args=[1]))
        self.assertEqual(edit.status_code, 503)
        self.assertEqual(delete.status_code, 503)
        self.assertContains(edit, "temporarily unavailable", status_code=503)
        self.assertContains(delete, "temporarily unavailable", status_code=503)

    def test_post_edit_for_missing_request_renders_not_found(self):
        self.client.force_login(self.editor)
        with self.api():
            self.client.post(
                reverse("request-delete", args=[self.record["id"]]),
                self.delete_payload(self.record),
            )
            response = self.client.post(
                reverse("request-edit", args=[self.record["id"]]),
                self.edit_payload(self.record, resident_name="Fictional Late Edit"),
            )
        self.assertEqual(response.status_code, 404)
        self.assertContains(response, "Support request not found.", status_code=404)

    def test_edit_api_field_errors_are_shown_on_the_form(self):
        self.client.force_login(self.editor)
        with patch(
            "config.request_management.update_request",
            side_effect=APIError(
                "invalid_request",
                "Some fields are invalid.",
                400,
                fields={"phone_number": "Must be a valid phone number."},
            ),
        ):
            response = self.client.post(
                reverse("request-edit", args=[self.record["id"]]),
                self.edit_payload(self.record),
            )
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "Must be a valid phone number.", status_code=400)
        self.assertIn("phone_number", response.context["form"].errors)

    def test_malformed_error_fields_do_not_crash_the_edit_page(self):
        self.client.force_login(self.editor)
        for fields in (
            ["unexpected"],
            "unexpected",
            {"phone_number": ["unexpected"]},
            {"phone_number": "   "},
            {"unknown_field": "Ignored"},
        ):
            with patch(
                "config.request_management.update_request",
                side_effect=APIError("invalid_request", "Bad", 400, fields=fields),
            ):
                response = self.client.post(
                    reverse("request-edit", args=[self.record["id"]]),
                    self.edit_payload(self.record),
                )
            self.assertEqual(response.status_code, 400, fields)
            self.assertContains(response, "could not be updated", status_code=400)

    def test_edit_business_conflict_is_explained(self):
        self.client.force_login(self.editor)
        with patch(
            "config.request_management.update_request",
            side_effect=APIError("active_booking_conflict", "Conflict", 409),
        ):
            response = self.client.post(
                reverse("request-edit", args=[self.record["id"]]),
                self.edit_payload(self.record, category="welfare_visit"),
            )
        self.assertEqual(response.status_code, 409)
        self.assertContains(
            response,
            "Cancel its booking before changing the category",
            status_code=409,
        )

    def test_edit_conflict_without_latest_information_warns(self):
        self.client.force_login(self.editor)
        with (
            self.api(),
            patch(
                "config.request_management.update_request",
                side_effect=APIError("request_changed", "Changed", 409),
            ),
            patch(
                "config.request_management.fetch_request",
                side_effect=APIUnavailable(),
            ),
        ):
            response = self.client.post(
                reverse("request-edit", args=[self.record["id"]]),
                self.edit_payload(self.record),
                follow=True,
            )
        self.assertContains(response, "outcome could not be confirmed")
        self.assertEqual(
            self.row(self.record["id"])["resident_name"], "Fictional Resident"
        )

    def test_delete_missing_request_and_confirmation_load_failure(self):
        self.client.force_login(self.editor)
        with self.api():
            missing = self.client.get(reverse("request-delete", args=[9999]))
        self.assertEqual(missing.status_code, 404)

        with patch(
            "config.request_management.fetch_request",
            side_effect=APIUnavailable(),
        ):
            response = self.client.post(
                reverse("request-delete", args=[self.record["id"]]),
                self.delete_payload(self.record, confirm=False),
            )
        self.assertEqual(response.status_code, 400)

    def test_delete_missing_after_review_renders_not_found(self):
        self.client.force_login(self.editor)
        with patch(
            "config.request_management.delete_request",
            side_effect=APIError("request_not_found", "Missing", 404),
        ):
            response = self.client.post(
                reverse("request-delete", args=[self.record["id"]]),
                self.delete_payload(self.record),
            )
        self.assertEqual(response.status_code, 404)
        self.assertContains(response, "Support request not found.", status_code=404)

    def test_delete_conflict_without_latest_information_warns(self):
        self.client.force_login(self.editor)
        with (
            self.api(),
            patch(
                "config.request_management.delete_request",
                side_effect=APIError("request_changed", "Changed", 409),
            ),
            patch(
                "config.request_management.fetch_request",
                side_effect=APIUnavailable(),
            ),
        ):
            response = self.client.post(
                reverse("request-delete", args=[self.record["id"]]),
                self.delete_payload(self.record),
                follow=True,
            )
        self.assertContains(response, "outcome could not be confirmed")
        self.assertIsNone(self.row(self.record["id"])["deleted_at"])

    def test_delete_permission_and_generic_failures_are_safe(self):
        self.client.force_login(self.editor)
        with patch(
            "config.request_management.delete_request",
            side_effect=APIError("forbidden", "Denied", 403),
        ):
            denied = self.client.post(
                reverse("request-delete", args=[self.record["id"]]),
                self.delete_payload(self.record),
            )
        self.assertEqual(denied.status_code, 403)

        with (
            patch(
                "config.request_management.delete_request",
                side_effect=APIError("invalid_request", "Bad", 400),
            ),
            patch(
                "config.request_management.fetch_request",
                side_effect=APIUnavailable(),
            ),
        ):
            failed = self.client.post(
                reverse("request-delete", args=[self.record["id"]]),
                self.delete_payload(self.record),
            )
        self.assertEqual(failed.status_code, 400)
        self.assertContains(failed, "could not be deleted", status_code=400)

    def test_edit_backend_permission_failure_is_rejected(self):
        self.client.force_login(self.editor)
        with patch(
            "config.request_management.update_request",
            side_effect=APIError("forbidden", "Denied", 403),
        ):
            response = self.client.post(
                reverse("request-edit", args=[self.record["id"]]),
                self.edit_payload(self.record),
            )
        self.assertEqual(response.status_code, 403)

    def test_patch_keeps_the_exact_version_and_tokens_stay_server_side(self):
        self.client.force_login(self.editor)
        with self.api():
            page = self.client.get(reverse("request-edit", args=[self.record["id"]]))
            detail = self.client.get(
                reverse("request-detail", args=[self.record["id"]])
            )
            response = self.client.post(
                reverse("request-edit", args=[self.record["id"]]),
                self.edit_payload(self.record, priority="high"),
            )

        self.assertEqual(response.status_code, 302)
        self.assertContains(page, f'value="{self.record["updated_at"]}"')
        patches = [call for call in self.outgoing if call.get_method() == "PATCH"]
        self.assertEqual(len(patches), 1)
        payload = json.loads(patches[0].data)
        self.assertEqual(
            payload["expected_request_updated_at"], self.record["updated_at"]
        )
        self.assertIn("Authorization", patches[0].headers)
        for body in (page.content, detail.content):
            self.assertNotIn(b"eyJ", body)
            self.assertNotIn(b"Bearer ", body)
