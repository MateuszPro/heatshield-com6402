"""Exercise booking management and cancellation against real Flask routes."""

import sqlite3
import tempfile
from contextlib import closing
from email.message import Message
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from urllib.error import URLError
from urllib.response import addinfourl

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from backend.heatshield_api import create_app
from .api import APIError, APIUnavailable
from .api_tokens import issue_booking_token, issue_centre_token, issue_request_token
from .flask_client import FlaskAPIError
from .tests_integration import flask_response


@override_settings(
    HEATSHIELD_API_JWT_SECRET="test-only-booking-secret-1234567890",
    HEATSHIELD_FLASK_API_URL="http://127.0.0.1:5000",
)
class BookingManagementTests(TestCase):
    """Cover the list, detail, filters and cancellation of bookings."""

    @classmethod
    def setUpTestData(cls):
        def group(name):
            return Group.objects.get_or_create(name=name)[0]

        users = get_user_model().objects
        cls.editor = users.create_user(username="booking-editor", is_staff=True)
        cls.editor.groups.add(
            group("HeatShield Booking Editors"),
            group("HeatShield Request Editors"),
            group("HeatShield Centre Managers"),
        )
        cls.viewer = users.create_user(username="booking-viewer", is_staff=True)
        cls.viewer.groups.add(
            group("HeatShield Booking Viewers"),
            group("HeatShield Request Viewers"),
        )
        cls.request_only = users.create_user(username="request-only", is_staff=True)
        cls.request_only.groups.add(group("HeatShield Request Editors"))
        cls.unauthorised = users.create_user(username="no-groups", is_staff=True)

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.flask = create_app(
            {
                "TESTING": True,
                "DATABASE": str(Path(directory.name) / "bookings.sqlite3"),
                "API_JWT_SECRET": settings.HEATSHIELD_API_JWT_SECRET,
            }
        )
        self.addCleanup(self.flask.extensions["heatshield_engine"].dispose)
        self.outgoing = []

        self.centre_a = self.create_centre("Fictional Alpha Centre", 3)
        self.centre_b = self.create_centre("Fictional Beta Centre", 2)
        self.centre_c = self.create_centre("Fictional Gamma Centre", 2)

        self.requests = [
            self.create_request("Fictional Resident One"),
            self.create_request("Fictional Resident Two"),
            self.create_request("Fictional Resident Three"),
            self.create_request("Fictional Resident Four"),
        ]
        self.booking_one = self.create_booking(1, self.centre_a)
        self.booking_two = self.create_booking(2, self.centre_b)
        self.booking_three = self.create_booking(3, self.centre_b)
        self.booking_four = self.create_booking(4, self.centre_c)
        self.cancel_in_flask(self.booking_three)
        # Closing Gamma flags its active booking for the reassignment workflow.
        response = self.flask.test_client().post(
            f"/api/centres/{self.centre_c}/close",
            headers=self.booking_headers(),
            json={},
        )
        self.assertEqual(response.status_code, 200)

    # ---- helpers -------------------------------------------------------

    def booking_headers(self):
        return {"Authorization": f"Bearer {issue_booking_token(self.editor)}"}

    def request_headers(self):
        return {"Authorization": f"Bearer {issue_request_token(self.editor)}"}

    def create_centre(self, name, capacity):
        response = self.flask.test_client().post(
            "/api/centres",
            headers={"Authorization": f"Bearer {issue_centre_token(self.editor)}"},
            json={"name": name, "capacity": capacity},
        )
        self.assertEqual(response.status_code, 201)
        return response.get_json()["id"]

    def create_request(self, name):
        response = self.flask.test_client().post(
            "/api/requests",
            headers=self.request_headers(),
            json={
                "resident_name": name,
                "phone_number": "07700 900123",
                "town_city": "Bolton",
                "area": "Town Centre",
                "category": "cooling_space",
                "priority": "medium",
            },
        )
        self.assertEqual(response.status_code, 201)
        return response.get_json()

    def create_booking(self, request_id, centre_id):
        response = self.flask.test_client().post(
            "/api/bookings",
            headers=self.booking_headers(),
            json={
                "request_id": self.requests[request_id - 1]["id"],
                "centre_id": centre_id,
            },
        )
        self.assertEqual(response.status_code, 201)
        return response.get_json()

    def cancel_in_flask(self, booking):
        response = self.flask.test_client().patch(
            f"/api/bookings/{booking['id']}",
            headers=self.booking_headers(),
            json={"status": "cancelled"},
        )
        self.assertEqual(response.status_code, 200)

    def flask_transport(self, outgoing, timeout):
        self.outgoing.append(outgoing)
        return flask_response(self.flask, outgoing)

    def api(self):
        return patch(
            "urllib.request.OpenerDirector.open", side_effect=self.flask_transport
        )

    def booking_row(self, booking_id):
        with closing(sqlite3.connect(self.flask.config["DATABASE"])) as connection:
            connection.row_factory = sqlite3.Row
            return connection.execute(
                "SELECT * FROM bookings WHERE id = ?", (booking_id,)
            ).fetchone()

    def audit_actions(self):
        with closing(sqlite3.connect(self.flask.config["DATABASE"])) as connection:
            return connection.execute(
                "SELECT action, entity_id FROM audit_logs ORDER BY id"
            ).fetchall()

    def centre_available(self, centre_id):
        response = self.flask.test_client().get(
            f"/api/centres/{centre_id}", headers=self.booking_headers()
        )
        self.assertEqual(response.status_code, 200)
        return response.get_json()["available_places"]

    def request_status(self, request_id):
        response = self.flask.test_client().get(
            f"/api/requests/{self.requests[request_id - 1]['id']}",
            headers=self.request_headers(),
        )
        self.assertEqual(response.status_code, 200)
        return response.get_json()["status"]

    def cancellation_posts(self):
        return [call for call in self.outgoing if call.get_method() == "PATCH"]

    # ---- access --------------------------------------------------------

    def test_anonymous_and_unauthorised_staff_cannot_open_bookings(self):
        response = self.client.get(reverse("booking-list"))
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response["Location"].startswith("/login/"))

        for user in (self.unauthorised, self.request_only):
            self.client.force_login(user)
            with patch("urllib.request.OpenerDirector.open") as transport:
                self.assertEqual(
                    self.client.get(reverse("booking-list")).status_code, 403
                )
                self.assertEqual(
                    self.client.get(
                        reverse("booking-detail", args=[self.booking_one["id"]])
                    ).status_code,
                    403,
                )
            transport.assert_not_called()

    def test_navigation_link_follows_booking_read_permission(self):
        self.client.force_login(self.viewer)
        with self.api():
            self.assertContains(
                self.client.get(reverse("booking-list")), 'href="/bookings/"'
            )
        self.client.force_login(self.request_only)
        with self.api():
            self.assertNotContains(
                self.client.get(reverse("request-list")), 'href="/bookings/"'
            )

    # ---- list and filters ---------------------------------------------

    def test_list_shows_active_and_cancelled_bookings(self):
        self.client.force_login(self.viewer)
        with self.api():
            response = self.client.get(reverse("booking-list"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Booking #1")
        self.assertContains(response, "Booking #4")
        self.assertContains(response, "Fictional Alpha Centre")
        self.assertContains(response, "Active")
        self.assertContains(response, "Cancelled")
        self.assertContains(response, "Needs reassignment")
        self.assertContains(response, "Showing 4 bookings")
        self.assertEqual(len(response.context["bookings"]), 4)
        self.assertNotContains(response, "Cancel booking")

    def test_status_filter_returns_only_cancelled_bookings(self):
        self.client.force_login(self.viewer)
        with self.api():
            response = self.client.get(reverse("booking-list"), {"status": "cancelled"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [row["status"] for row in response.context["bookings"]], ["cancelled"]
        )
        self.assertContains(response, "Booking #3")
        self.assertNotContains(response, "Booking #1")

    def test_centre_and_reassignment_filters_combine(self):
        self.client.force_login(self.viewer)
        with self.api():
            at_alpha = self.client.get(
                reverse("booking-list"),
                {"centre_id": self.centre_a, "status": "active"},
            )
            flagged = self.client.get(
                reverse("booking-list"), {"needs_reassignment": "true"}
            )
            empty = self.client.get(
                reverse("booking-list"),
                {"centre_id": self.centre_a, "status": "cancelled"},
            )

        self.assertEqual(
            [row["id"] for row in at_alpha.context["bookings"]],
            [self.booking_one["id"]],
        )
        self.assertEqual(
            [row["id"] for row in flagged.context["bookings"]],
            [self.booking_four["id"]],
        )
        self.assertEqual(empty.status_code, 200)
        self.assertEqual(empty.context["bookings"], [])
        self.assertContains(empty, "No bookings match these filters")

    def test_reassignment_filter_remains_selected(self):
        self.client.force_login(self.viewer)
        with self.api():
            flagged = self.client.get(
                reverse("booking-list"), {"needs_reassignment": "true"}
            )
            unflagged = self.client.get(
                reverse("booking-list"), {"needs_reassignment": "false"}
            )
            default = self.client.get(reverse("booking-list"))

        self.assertContains(flagged, '<option value="true" selected>')
        self.assertContains(unflagged, '<option value="false" selected>')
        # Without a filter neither explicit choice is presented as selected.
        self.assertContains(default, '<option value="true">')
        self.assertContains(default, '<option value="false">')

    def test_invalid_filters_are_rejected_before_any_api_call(self):
        self.client.force_login(self.viewer)
        for query in (
            {"status": "archived"},
            {"centre_id": "abc"},
            {"centre_id": "0"},
            {"centre_id": "\u00b2"},
            {"centre_id": "9" * 5000},
            {"needs_reassignment": "yes"},
            {"unknown": "1"},
            {"status": ["active", "cancelled"]},
        ):
            with patch("urllib.request.OpenerDirector.open") as transport:
                response = self.client.get(reverse("booking-list"), query)
            self.assertEqual(response.status_code, 400, query)
            transport.assert_not_called()

    # ---- detail --------------------------------------------------------

    def test_detail_shows_request_centre_status_and_timestamps(self):
        self.client.force_login(self.editor)
        with self.api():
            response = self.client.get(
                reverse("booking-detail", args=[self.booking_one["id"]])
            )

        self.assertEqual(response.status_code, 200)
        booking = response.context["booking"]
        self.assertEqual(booking["centre_name"], "Fictional Alpha Centre")
        self.assertIsNotNone(booking["created_display"])
        self.assertContains(response, "Fictional Resident One")
        self.assertContains(response, "Request #1")
        self.assertContains(response, "Cancel booking")
        self.assertContains(response, 'name="csrfmiddlewaretoken"')
        self.assertContains(response, 'name="confirm_cancel"')

    def test_detail_does_not_expose_request_details_to_booking_only_staff(self):
        booking_only = get_user_model().objects.create_user(
            username="booking-only", is_staff=True
        )
        booking_only.groups.add(Group.objects.get(name="HeatShield Booking Viewers"))
        self.client.force_login(booking_only)
        with self.api():
            response = self.client.get(
                reverse("booking-detail", args=[self.booking_one["id"]])
            )
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Fictional Resident One")
        self.assertContains(response, "Request details require support-request access.")

    def test_unknown_booking_renders_not_found(self):
        self.client.force_login(self.viewer)
        with self.api():
            response = self.client.get(reverse("booking-detail", args=[99999]))
        self.assertEqual(response.status_code, 404)
        self.assertContains(response, "Booking not found.", status_code=404)

    # ---- cancellation --------------------------------------------------

    def test_viewer_cannot_cancel_a_booking(self):
        self.client.force_login(self.viewer)
        with patch("urllib.request.OpenerDirector.open") as transport:
            response = self.client.post(
                reverse("booking-detail", args=[self.booking_one["id"]]),
                {"action": "cancel", "confirm_cancel": "on"},
            )
        self.assertEqual(response.status_code, 403)
        transport.assert_not_called()
        self.assertEqual(self.booking_row(self.booking_one["id"])["status"], "active")

    def test_cancellation_requires_explicit_confirmation(self):
        self.client.force_login(self.editor)
        with self.api():
            response = self.client.post(
                reverse("booking-detail", args=[self.booking_one["id"]]),
                {"action": "cancel"},
            )
        self.assertEqual(response.status_code, 400)
        self.assertContains(
            response, "Confirm that you want to cancel", status_code=400
        )
        self.assertEqual(self.cancellation_posts(), [])
        self.assertEqual(self.booking_row(self.booking_one["id"])["status"], "active")

    def test_cancellation_requires_exactly_one_explicit_confirmation(self):
        self.client.force_login(self.editor)
        with self.api():
            for confirm in ("false", "off", "0", "on ", ["on", "on"], ["on", "off"]):
                response = self.client.post(
                    reverse("booking-detail", args=[self.booking_one["id"]]),
                    {"action": "cancel", "confirm_cancel": confirm},
                )
                self.assertEqual(response.status_code, 400, confirm)
                self.assertContains(
                    response, "Confirm that you want to cancel", status_code=400
                )
        self.assertEqual(self.cancellation_posts(), [])
        self.assertEqual(self.booking_row(self.booking_one["id"])["status"], "active")

    def test_editor_cancels_booking_and_capacity_is_restored(self):
        before_available = self.centre_available(self.centre_a)
        audit_before = self.audit_actions()

        self.client.force_login(self.editor)
        with self.api():
            response = self.client.post(
                reverse("booking-detail", args=[self.booking_one["id"]]),
                {"action": "cancel", "confirm_cancel": "on"},
                follow=True,
            )

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response, "cancelled. Its place is no longer counted as booked"
        )
        self.assertContains(response, "Cancelled")
        row = self.booking_row(self.booking_one["id"])
        self.assertEqual(row["status"], "cancelled")
        self.assertFalse(row["needs_reassignment"])
        self.assertEqual(self.centre_available(self.centre_a), before_available + 1)
        self.assertEqual(self.request_status(1), "open")
        new_audit = self.audit_actions()[len(audit_before) :]
        self.assertEqual(
            [(action, entity) for action, entity in new_audit],
            [("booking.cancelled", self.booking_one["id"])],
        )

    def test_cancelling_at_a_closed_centre_does_not_promise_capacity(self):
        self.assertEqual(self.centre_available(self.centre_c), 0)

        self.client.force_login(self.editor)
        with self.api():
            response = self.client.post(
                reverse("booking-detail", args=[self.booking_four["id"]]),
                {"action": "cancel", "confirm_cancel": "on"},
                follow=True,
            )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "no longer counted as booked")
        self.assertNotContains(response, "available again")
        self.assertEqual(
            self.booking_row(self.booking_four["id"])["status"], "cancelled"
        )
        # Gamma is still closed, so releasing the booking does not create a
        # bookable place even though the allotment is updated.
        self.assertEqual(self.centre_available(self.centre_c), 0)

    def test_cancelled_booking_remains_visible_in_history(self):
        self.client.force_login(self.editor)
        with self.api():
            self.client.post(
                reverse("booking-detail", args=[self.booking_one["id"]]),
                {"action": "cancel", "confirm_cancel": "on"},
            )
            history = self.client.get(reverse("booking-list"), {"status": "cancelled"})

        self.assertContains(history, f"Booking #{self.booking_one['id']}")
        self.assertEqual(
            {row["id"] for row in history.context["bookings"]},
            {self.booking_one["id"], self.booking_three["id"]},
        )

    def test_repeated_cancellation_does_not_write_again(self):
        self.client.force_login(self.editor)
        with self.api():
            self.client.post(
                reverse("booking-detail", args=[self.booking_one["id"]]),
                {"action": "cancel", "confirm_cancel": "on"},
            )
        updated_at = self.booking_row(self.booking_one["id"])["updated_at"]
        audit_count = len(self.audit_actions())
        self.outgoing.clear()

        with self.api():
            response = self.client.post(
                reverse("booking-detail", args=[self.booking_one["id"]]),
                {"action": "cancel", "confirm_cancel": "on"},
                follow=True,
            )

        self.assertContains(response, "already cancelled")
        self.assertEqual(self.cancellation_posts(), [])
        self.assertEqual(
            self.booking_row(self.booking_one["id"])["updated_at"], updated_at
        )
        self.assertEqual(len(self.audit_actions()), audit_count)

    def test_csrf_protection_is_enforced_for_cancellation(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.editor)
        url = reverse("booking-detail", args=[self.booking_one["id"]])
        with patch("urllib.request.OpenerDirector.open") as transport:
            response = client.post(url, {"action": "cancel", "confirm_cancel": "on"})
        self.assertEqual(response.status_code, 403)
        transport.assert_not_called()
        self.assertEqual(self.booking_row(self.booking_one["id"])["status"], "active")

        with self.api():
            client.get(url)
            token = client.cookies["csrftoken"].value
            response = client.post(
                url,
                {
                    "action": "cancel",
                    "confirm_cancel": "on",
                    "csrfmiddlewaretoken": token,
                },
            )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            self.booking_row(self.booking_one["id"])["status"], "cancelled"
        )

    def test_transport_failure_never_reports_success(self):
        def failing_patch(outgoing, timeout):
            self.outgoing.append(outgoing)
            if outgoing.get_method() == "PATCH":
                raise URLError("fictional private transport detail")
            return flask_response(self.flask, outgoing)

        self.client.force_login(self.editor)
        with patch("urllib.request.OpenerDirector.open", side_effect=failing_patch):
            response = self.client.post(
                reverse("booking-detail", args=[self.booking_one["id"]]),
                {"action": "cancel", "confirm_cancel": "on"},
                follow=True,
            )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "cancellation outcome could not be confirmed")
        self.assertNotContains(response, "fictional private transport detail")
        self.assertEqual(self.booking_row(self.booking_one["id"])["status"], "active")

    def test_malformed_cancellation_reply_is_not_shown_as_success(self):
        def malformed(outgoing, timeout):
            self.outgoing.append(outgoing)
            if outgoing.get_method() == "PATCH":
                response = addinfourl(
                    BytesIO(b'{"id": 1}'),
                    Message(),
                    outgoing.full_url,
                    200,
                )
                response.msg = "Synthetic response"
                return response
            return flask_response(self.flask, outgoing)

        self.client.force_login(self.editor)
        with patch("urllib.request.OpenerDirector.open", side_effect=malformed):
            response = self.client.post(
                reverse("booking-detail", args=[self.booking_one["id"]]),
                {"action": "cancel", "confirm_cancel": "on"},
                follow=True,
            )

        self.assertContains(response, "cancellation outcome could not be confirmed")
        self.assertEqual(self.booking_row(self.booking_one["id"])["status"], "active")

    # ---- integration with the rest of the interface --------------------

    def test_request_detail_links_to_booking_management(self):
        self.client.force_login(self.editor)
        with self.api():
            response = self.client.get(
                reverse("request-detail", args=[self.requests[0]["id"]])
            )
        self.assertContains(response, "Manage or cancel booking")
        self.assertContains(
            response, reverse("booking-detail", args=[self.booking_one["id"]])
        )

    def test_dashboard_availability_reflects_cancellation(self):
        self.client.force_login(self.editor)
        with self.api():
            before = self.client.get(reverse("home"))
            self.client.post(
                reverse("booking-detail", args=[self.booking_one["id"]]),
                {"action": "cancel", "confirm_cancel": "on"},
            )
            after = self.client.get(reverse("home"))

        def alpha_available(response):
            rows = response.context["occupancy"]["centres"]
            return next(
                row["available_places"] for row in rows if row["id"] == self.centre_a
            )

        self.assertEqual(alpha_available(after), alpha_available(before) + 1)

    # ---- failure reporting --------------------------------------------

    def test_list_reports_centre_catalogue_failure(self):
        self.client.force_login(self.viewer)
        with patch(
            "config.bookings.get_cooling_centres",
            side_effect=FlaskAPIError("unavailable"),
        ):
            response = self.client.get(reverse("booking-list"))
        self.assertEqual(response.status_code, 503)
        self.assertContains(
            response, "The cooling centre API is unavailable.", status_code=503
        )

    def test_list_keeps_current_centres_when_archived_lookup_fails(self):
        from . import bookings as booking_views

        original = booking_views.get_cooling_centres

        def catalogue(user, archived=False):
            if archived:
                raise FlaskAPIError("archived unavailable")
            return original(user)

        self.client.force_login(self.viewer)
        with (
            patch("config.bookings.get_cooling_centres", side_effect=catalogue),
            self.api(),
        ):
            response = self.client.get(reverse("booking-list"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Fictional Alpha Centre")

    def test_list_maps_booking_api_failures_to_safe_messages(self):
        cases = [
            (APIError("forbidden", "denied", 403), 403, "Booking access was denied."),
            (
                APIError("unauthenticated", "expired", 401),
                401,
                "Staff authentication failed.",
            ),
            (
                APIError("invalid_api_response", "bad", 502),
                502,
                "could not be verified",
            ),
            (APIError("api_error", "down", 502), 502, "temporarily unavailable"),
            (APIUnavailable(), 503, "temporarily unavailable"),
        ]
        self.client.force_login(self.viewer)
        for error, status, message in cases:
            with self.api(), patch("config.bookings.fetch_bookings", side_effect=error):
                response = self.client.get(reverse("booking-list"))
            self.assertEqual(response.status_code, status)
            self.assertContains(response, message, status_code=status)

    def test_detail_reports_request_and_centre_lookup_failures(self):
        self.client.force_login(self.editor)
        with (
            self.api(),
            patch(
                "config.bookings.fetch_request",
                side_effect=APIError("api_error", "down", 503),
            ),
        ):
            response = self.client.get(
                reverse("booking-detail", args=[self.booking_one["id"]])
            )
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response, "Support request details are temporarily unavailable."
        )

        with (
            self.api(),
            patch(
                "config.bookings.get_cooling_centres",
                side_effect=FlaskAPIError("down"),
            ),
        ):
            response = self.client.get(
                reverse("booking-detail", args=[self.booking_one["id"]])
            )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f"Centre #{self.centre_a}")

    def test_cancellation_conflict_shows_the_api_message(self):
        self.client.force_login(self.editor)
        with (
            self.api(),
            patch(
                "config.bookings.cancel_booking",
                side_effect=APIError("invalid_request", "rejected", 409),
            ),
        ):
            response = self.client.post(
                reverse("booking-detail", args=[self.booking_one["id"]]),
                {"action": "cancel", "confirm_cancel": "on"},
                follow=True,
            )
        self.assertContains(response, "The cancellation request was not accepted.")
        self.assertEqual(self.booking_row(self.booking_one["id"])["status"], "active")

    def test_invalid_booking_action_is_rejected(self):
        self.client.force_login(self.editor)
        with self.api():
            response = self.client.post(
                reverse("booking-detail", args=[self.booking_one["id"]]),
                {"action": "delete"},
            )
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "Choose a valid booking action.", status_code=400)
        self.assertEqual(self.cancellation_posts(), [])

    def test_write_failure_when_booking_cannot_be_reloaded(self):
        self.client.force_login(self.editor)
        with patch(
            "config.bookings.fetch_booking",
            side_effect=APIUnavailable(),
        ):
            response = self.client.post(
                reverse("booking-detail", args=[self.booking_one["id"]]),
                {"action": "cancel", "confirm_cancel": "on"},
            )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(self.cancellation_posts(), [])
