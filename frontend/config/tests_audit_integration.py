"""Exercise the staff session, scoped JWT, real Flask routes and committed SQLite data."""

import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from secrets import token_hex
from unittest.mock import PropertyMock, patch

import jwt
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.handlers.wsgi import WSGIRequest
from django.test import TestCase, override_settings
from django.urls import reverse

from backend.audit_query import MAX_QUERY_BYTES
from backend.heatshield_api import create_app
from .api_tokens import issue_booking_token, issue_centre_token, issue_request_token
from .tests_integration import flask_response


@override_settings(
    HEATSHIELD_API_JWT_SECRET=token_hex(32),
    HEATSHIELD_FLASK_API_URL="http://127.0.0.1:5000",
)
class AuditWorkflowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        staff = get_user_model().objects
        cls.operator = staff.create_user(username="synthetic-operator", is_staff=True)
        cls.operator.groups.add(
            Group.objects.create(name="HeatShield Request Editors"),
            Group.objects.create(name="HeatShield Centre Managers"),
            Group.objects.create(name="HeatShield Booking Editors"),
        )
        cls.auditor = staff.create_user(username="synthetic-auditor", is_staff=True)
        cls.auditor.groups.add(Group.objects.create(name="HeatShield Audit Viewers"))

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Path(directory.name) / "workflow.sqlite3"
        self.flask = create_app(
            {
                "TESTING": True,
                "DATABASE": str(self.db),
                "API_JWT_SECRET": settings.HEATSHIELD_API_JWT_SECRET,
            }
        )
        self.addCleanup(self.flask.extensions["heatshield_engine"].dispose)
        self.api = self.flask.test_client()
        self.requests = {
            "Authorization": f"Bearer {issue_request_token(self.operator)}"
        }
        self.centres = {"Authorization": f"Bearer {issue_centre_token(self.operator)}"}
        self.client.force_login(self.auditor)

        def dispatch(outgoing, timeout):
            token = outgoing.get_header("Authorization").removeprefix("Bearer ")
            claims = jwt.decode(
                token,
                settings.HEATSHIELD_API_JWT_SECRET,
                algorithms=["HS256"],
                issuer="heatshield-django",
                audience="heatshield-flask",
            )
            self.assertEqual(
                (claims["permissions"], claims["sub"]),
                (["audit:read"], str(self.auditor.pk)),
            )
            return flask_response(self.flask, outgoing)

        self.transport = self.enterContext(
            patch("urllib.request.OpenerDirector.open", side_effect=dispatch)
        )

    def database_contents(self):
        with closing(sqlite3.connect(self.db)) as connection:
            return tuple(connection.iterdump())

    def create_request(self, category="welfare_visit"):
        created = self.api.post(
            "/api/requests",
            headers=self.requests,
            json={
                "resident_name": "Synthetic Resident",
                "phone_number": "07700 900123",
                "town_city": "Test Town",
                "area": "Test Ward",
                "category": category,
            },
        )
        self.assertEqual(created.status_code, 201)
        return f"/api/requests/{created.json['id']}"

    def test_reopening_flag_clear_is_filterable_and_attributes_the_staff_member(self):
        resource = self.create_request("cooling_space")
        created = self.api.post(
            "/api/centres",
            headers=self.centres,
            json={"name": "Restricted test centre", "capacity": 1},
        )
        self.assertEqual(created.status_code, 201)
        centre_id = created.json["id"]
        centre_path = f"/api/centres/{centre_id}"
        bookings = {"Authorization": f"Bearer {issue_booking_token(self.operator)}"}
        booking = self.api.post(
            "/api/bookings",
            headers=bookings,
            json={
                "request_id": int(resource.rsplit("/", 1)[1]),
                "centre_id": centre_id,
            },
        )
        self.assertEqual(booking.status_code, 201)
        self.assertEqual(
            self.api.post(centre_path + "/close", headers=bookings).status_code, 200
        )

        manager = get_user_model().objects.create_user(
            "reopening-manager", is_staff=True
        )
        manager.groups.add(Group.objects.get(name="HeatShield Centre Managers"))
        reopened = self.api.post(
            centre_path + "/reopen",
            headers={"Authorization": f"Bearer {issue_centre_token(manager)}"},
        )
        self.assertEqual(reopened.status_code, 200)
        listing = self.client.get(
            reverse("audit-list"),
            {"action": "booking.reassignment_cleared", "entity_id": booking.json["id"]},
        )
        self.assertContains(listing, "Booking reassignment cleared")
        (event,) = listing.context["events"]
        self.assertEqual(event["record_id"], booking.json["id"])
        self.assertEqual(event["staff_id"], str(manager.pk))
        detail = self.client.get(event["url"])
        self.assertContains(detail, "Booking reassignment cleared")
        self.assertEqual(
            detail.context["rows"],
            [
                {
                    "label": "Centre ID",
                    "before": centre_id,
                    "after": centre_id,
                    "comparison": "Unchanged",
                },
                {
                    "label": "Needs reassignment",
                    "before": "Yes",
                    "after": "No",
                    "comparison": "Changed",
                },
            ],
        )
        self.assertTrue(detail.context["states_complete"])
        self.assertNotContains(detail, "Synthetic Resident")
        self.assertNotContains(detail, "Restricted test centre")

    @override_settings(DATA_UPLOAD_MAX_NUMBER_FIELDS=4096)
    def test_exact_raw_query_limit_accepts_a_valid_filtered_page_and_detail(self):
        # Empty separators preserve the filter while exercising the byte limit
        # independently of Django's separate maximum form-field count.
        path = self.create_request()
        self.assertEqual(
            self.api.patch(
                path, headers=self.requests, json={"status": "in_progress"}
            ).status_code,
            200,
        )
        query = "action=request.status_changed".ljust(MAX_QUERY_BYTES, "&")
        page = self.client.get(reverse("audit-list"), QUERY_STRING=query)
        self.assertContains(page, "Support request status changed")
        event_id = page.context["events"][0]["id"]
        detail = self.client.get(
            reverse("audit-detail", args=[event_id]), QUERY_STRING=query
        )
        self.assertContains(detail, "Support request status changed")
        self.assertEqual(self.transport.call_count, 2)

    def test_excess_raw_queries_are_rejected_before_decoding_and_hidden_from_logs(self):
        marker = "synthetic-private"
        query = ("action=" + marker).ljust(MAX_QUERY_BYTES + 1, "&")
        with (
            patch.object(WSGIRequest, "GET", new_callable=PropertyMock) as parsed,
            self.assertLogs("django.request", level="WARNING") as logs,
        ):
            for url in (reverse("audit-list"), reverse("audit-detail", args=[1])):
                response = self.client.get(url, QUERY_STRING=query)
                self.assertContains(
                    response,
                    "Audit parameters exceed the supported length.",
                    status_code=400,
                )
                self.assertNotContains(response, marker, status_code=400)
                self.assertIn("no-store", response["Cache-Control"])
            parsed.assert_not_called()
        self.assertNotIn(marker, " ".join(logs.output))
        self.transport.assert_not_called()

    async def test_asgi_counts_wire_bytes_for_non_ascii_query(self):
        self.async_client.cookies = self.client.cookies
        raw = b"x=" + "\u00e9".encode() * (MAX_QUERY_BYTES // 2)
        response = await self.async_client.get(reverse("audit-list"), QUERY_STRING=raw)
        self.assertContains(
            response, "Audit parameters exceed the supported length.", status_code=400
        )
        self.transport.assert_not_called()

    def test_refresh_filter_and_inspect_committed_status_after_request_deletion(self):
        resource = self.create_request()
        record_id = resource.rsplit("/", 1)[1]
        params = {
            "action": "request.status_changed",
            "entity_type": "support_request",
            "entity_id": record_id,
            "staff_user_id": str(self.operator.pk),
        }
        listing = reverse("audit-list")
        self.assertEqual(self.client.get(listing, params).status_code, 200)
        self.assertEqual(
            self.api.patch(
                resource, headers=self.requests, json={"status": "in_progress"}
            ).status_code,
            200,
        )
        self.assertEqual(
            self.api.delete(resource, headers=self.requests).status_code, 204
        )
        with closing(sqlite3.connect(self.db)) as connection:
            event_id = connection.execute(
                "SELECT id FROM audit_logs WHERE action='request.status_changed'"
            ).fetchone()[0]
        snapshot = self.database_contents()
        details = reverse("audit-detail", args=[event_id])
        page = self.client.get(listing, params)
        self.assertContains(page, details)
        detail = self.client.get(details, params)
        self.assertContains(detail, "Open")
        self.assertContains(detail, "In progress")
        self.assertNotContains(detail, "Synthetic Resident")
        self.assertIn("no-store", detail["Cache-Control"])
        self.assertEqual(self.database_contents(), snapshot)
        self.client.force_login(self.operator)
        self.transport.reset_mock()
        self.assertEqual(self.client.get(details).status_code, 403)
        self.transport.assert_not_called()

    def test_archived_centre_creation_retains_safe_initial_capacity(self):
        centre = self.api.post(
            "/api/centres",
            headers=self.centres,
            json={"name": "Synthetic restricted label", "capacity": 37},
        )
        self.assertEqual(centre.status_code, 201)
        path = f"/api/centres/{centre.json['id']}"
        self.assertEqual(
            self.api.post(
                path + "/close",
                headers={
                    "Authorization": f"Bearer {issue_booking_token(self.operator)}",
                },
            ).status_code,
            200,
        )
        self.assertEqual(self.api.delete(path, headers=self.centres).status_code, 204)
        with closing(sqlite3.connect(self.db)) as connection:
            event_id = connection.execute(
                "SELECT id FROM audit_logs WHERE action='centre.created'"
            ).fetchone()[0]
        snapshot = self.database_contents()
        response = self.client.get(reverse("audit-detail", args=[event_id]))
        self.assertContains(response, "Capacity")
        self.assertContains(response, "37")
        self.assertNotContains(response, "Synthetic restricted label")
        self.assertEqual(self.database_contents(), snapshot)

    def test_failed_second_audit_write_rolls_back_first_event_and_business_change(self):
        path = self.create_request()
        with closing(sqlite3.connect(self.db)) as connection:
            connection.execute("""
                CREATE TRIGGER synthetic_failure BEFORE INSERT ON audit_logs
                WHEN NEW.action = 'request.updated'
                BEGIN SELECT RAISE(ABORT, 'synthetic test'); END
            """)
        self.flask.config["PROPAGATE_EXCEPTIONS"] = False
        snapshot = self.database_contents()
        response = self.api.patch(
            path,
            headers=self.requests,
            json={"status": "in_progress", "priority": "high"},
        )
        self.assertEqual(response.status_code, 500)
        page = self.client.get(reverse("audit-list"))
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, reverse("audit-detail", args=[1]))
        self.assertEqual(self.database_contents(), snapshot)
