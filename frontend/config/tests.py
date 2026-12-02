
# This file tests the HeatShield staff login system.
# It checks login, logout and access to protected pages.
# Only active staff members should be able to sign in.
# The tests use fictional accounts and a temporary database.

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import Client, SimpleTestCase, TestCase
from django.urls import reverse
from unittest.mock import patch

from .api import APIError
from .forms import CloseCentreForm, ReassignmentForm, SupportRequestForm
from .tests_dashboard import empty_demand


class SupportRequestFormTests(SimpleTestCase):
    def setUp(self):
        self.data = {
            "resident_name": "Fictional Resident",
            "phone_number": "+44 (7700) 900-123",
            "town_city": "Bolton",
            "area": "Test Ward",
            "category": "cooling_space",
            "priority": "medium",
            "description": "",
        }

    def test_all_categories_and_priorities_are_accepted(self):
        for category in ("cooling_space", "welfare_visit", "practical_assistance"):
            for priority in ("low", "medium", "high", "urgent"):
                with self.subTest(category=category, priority=priority):
                    form = SupportRequestForm({**self.data, "category": category, "priority": priority})
                    self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(SupportRequestForm()["priority"].value(), "medium")

    def test_required_fields_and_invalid_inputs(self):
        for field in ("resident_name", "phone_number", "town_city", "area", "category", "priority"):
            with self.subTest(field=field):
                form = SupportRequestForm({**self.data, field: ""})
                self.assertFalse(form.is_valid())
                self.assertIn(field, form.errors)
        for field, value in (
            ("phone_number", "07700x900123"),
            ("phone_number", "123456"),
            ("phone_number", "1234567890123456"),
            ("resident_name", "x" * 101),
            ("town_city", "x" * 101),
            ("area", "x" * 101),
            ("description", "x" * 2001),
            ("description", "bad\x00text"),
            ("category", "unsupported"),
            ("priority", "unsupported"),
        ):
            with self.subTest(field=field, value=value[:20]):
                form = SupportRequestForm({**self.data, field: value})
                self.assertFalse(form.is_valid())
                self.assertIn(field, form.errors)


class CloseCentreFormTests(SimpleTestCase):
    def test_form_requires_explicit_confirmation(self):
        form = CloseCentreForm({"centre_id": "4"})

        self.assertFalse(form.is_valid())
        self.assertEqual(
            form.errors["confirm_closure"],
            ["Confirm the centre closure before continuing."],
        )

    def test_form_accepts_confirmed_closure(self):
        form = CloseCentreForm({"centre_id": "4", "confirm_closure": "on"})

        self.assertTrue(form.is_valid(), form.errors)
        self.assertTrue(form.cleaned_data["confirm_closure"])


class ReassignmentFormTests(SimpleTestCase):
    """Validate the staff-only reassignment selections."""

    def setUp(self):
        self.bookings = [{
            "id": 8,
            "request_id": 12,
            "centre_id": 3,
            "centre_name": "Fictional Closed Centre",
        }]
        self.centres = [{
            "id": 4,
            "name": "Fictional Open Centre",
            "available_places": 2,
        }]

    def test_form_accepts_an_affected_booking_and_available_centre(self):
        form = ReassignmentForm(
            {"booking_id": "8", "new_centre_id": "4"},
            bookings=self.bookings,
            centres=self.centres,
        )

        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data, {
            "booking_id": "8",
            "new_centre_id": "4",
        })

    def test_form_rejects_unknown_booking_and_unavailable_centre(self):
        form = ReassignmentForm(
            {"booking_id": "999", "new_centre_id": "3"},
            bookings=self.bookings,
            centres=self.centres,
        )

        self.assertFalse(form.is_valid())
        self.assertEqual(
            form.errors["booking_id"], ["Choose an affected booking."]
        )
        self.assertEqual(
            form.errors["new_centre_id"],
            [
                "This centre may be closed, full or no longer available. "
                "Refresh to see the current destinations."
            ],
        )


class StaffLoginTests(TestCase):
    """Test staff authentication and Django session access."""

    @classmethod
    def setUpTestData(cls):
        """Create fictional accounts for the tests."""

        user_model = get_user_model()

        cls.staff = user_model.objects.create_user(
            username="test_staff",
            password="TestPassword123!",
            is_staff=True,
        )
        cls.staff.groups.add(Group.objects.create(name="HeatShield Request Viewers"))

        cls.non_staff = user_model.objects.create_user(
            username="test_resident",
            password="TestPassword123!",
            is_staff=False,
        )

        cls.inactive_staff = user_model.objects.create_user(
            username="inactive_staff",
            password="TestPassword123!",
            is_staff=True,
            is_active=False,
        )

    def test_login_page_is_available(self):
        """Display the login page to visitors."""

        response = self.client.get(reverse("login"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="username"')
        self.assertContains(response, 'name="password"')

    def test_login_page_has_split_layout_and_labelled_form(self):
        """Render the branded split layout with a compact, labelled form."""

        response = self.client.get(reverse("login"))

        self.assertContains(response, 'class="login-split"')
        self.assertContains(response, 'class="login-brand"')
        self.assertContains(response, 'aria-labelledby="login-heading"')
        self.assertContains(response, "Welcome back.")
        self.assertContains(
            response, "Sign in to your HeatShield staff account."
        )
        self.assertContains(response, '<label for="id_username"')
        self.assertContains(response, '<label for="id_password"')
        self.assertContains(response, "skyline.svg")

    def test_login_page_has_accessible_password_toggle(self):
        """Provide a keyboard-accessible password visibility control."""

        response = self.client.get(reverse("login"))

        self.assertContains(response, 'id="password-toggle"')
        self.assertContains(response, 'type="button"')
        self.assertContains(response, 'aria-controls="id_password"')
        self.assertContains(response, 'aria-pressed="false"')
        self.assertContains(response, 'aria-label="Show password"')

    def test_login_page_has_no_unsupported_account_actions(self):
        """Do not offer registration, recovery or remember-me features."""

        response = self.client.get(reverse("login"))
        content = response.content.decode().lower()

        for unsupported in ("forgot password", "remember me", "create account"):
            self.assertNotIn(unsupported, content)

    def test_login_form_has_csrf_protection(self):
        """Render the token and reject valid credentials submitted without it."""

        csrf_client = Client(enforce_csrf_checks=True)
        response = csrf_client.get(reverse("login"))

        self.assertContains(response, "csrfmiddlewaretoken")
        rejected = csrf_client.post(
            reverse("login"),
            {"username": "test_staff", "password": "TestPassword123!"},
        )
        self.assertEqual(rejected.status_code, 403)
        self.assertNotIn("_auth_user_id", csrf_client.session)

    def test_anonymous_user_cannot_access_home(self):
        """Redirect anonymous visitors to the login page."""

        response = self.client.get(reverse("home"))

        self.assertRedirects(response, "/login/?next=/")

    def test_staff_can_log_in(self):
        """Allow an active staff member to log in."""

        with patch("config.dashboard_reports.request_json", return_value=empty_demand()):
            response = self.client.post(
                reverse("login"),
                {
                    "username": "test_staff",
                    "password": "TestPassword123!",
                },
            )
            self.assertRedirects(response, reverse("home"))
        self.assertIn("_auth_user_id", self.client.session)

    def test_staff_can_access_home(self):
        """Allow logged-in staff to view the application."""

        self.client.force_login(self.staff)

        with patch("config.dashboard_reports.request_json", return_value=empty_demand()):
            response = self.client.get(reverse("home"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["request_counts"]["outstanding"], 0)
        self.assertEqual(response.context["request_counts"]["completed"], 0)
        self.assertContains(response, "Support request overview")

    def test_non_staff_login_is_rejected(self):
        """Prevent ordinary users from logging into the staff UI."""

        response = self.client.post(
            reverse("login"),
            {
                "username": "test_resident",
                "password": "TestPassword123!",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_inactive_staff_login_is_rejected(self):
        """Prevent disabled staff accounts from logging in."""

        response = self.client.post(
            reverse("login"),
            {
                "username": "inactive_staff",
                "password": "TestPassword123!",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_incorrect_password_is_rejected(self):
        """Reject incorrect login credentials."""

        response = self.client.post(
            reverse("login"),
            {
                "username": "test_staff",
                "password": "wrong-password",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertContains(response, 'class="alert alert-danger login-alert"')
        self.assertContains(response, "Invalid credentials")

    def test_logout_ends_staff_session(self):
        """Remove the staff session when the user logs out."""

        self.client.force_login(self.staff)

        response = self.client.post(reverse("logout"))

        self.assertRedirects(response, reverse("login"))
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_staff_menu_shows_email_and_logout_remains_csrf_protected(self):
        self.staff.email = "staff@example.invalid"
        self.staff.save(update_fields=["email"])
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.staff)
        with patch("config.dashboard_reports.request_json", return_value=empty_demand()):
            response = csrf_client.get(reverse("home"))

        self.assertContains(response, "staff@example.invalid")
        self.assertContains(response, "test_staff")
        self.assertContains(response, 'data-bs-toggle="dropdown"')
        self.assertContains(response, f'method="post" action="{reverse("logout")}"')
        self.assertEqual(csrf_client.post(reverse("logout")).status_code, 403)
        token = csrf_client.cookies["csrftoken"].value
        self.assertRedirects(
            csrf_client.post(reverse("logout"), {"csrfmiddlewaretoken": token}),
            reverse("login"),
        )

    def test_staff_menu_explains_missing_email(self):
        self.client.force_login(self.staff)
        with patch("config.dashboard_reports.request_json", return_value=empty_demand()):
            response = self.client.get(reverse("home"))

        self.assertContains(response, "No email provided")

    def test_rejected_status_update_resets_selector_to_persisted_status(self):
        editor = get_user_model().objects.create_user(
            username="test_editor",
            password="TestPassword123!",
            is_staff=True,
        )
        editor.groups.add(
            Group.objects.get_or_create(name="HeatShield Request Editors")[0]
        )
        self.client.force_login(editor)
        record = {
            "id": 9,
            "resident_name": "Fictional Resident",
            "phone_number": "07700 900123",
            "town_city": "Bolton",
            "area": "Town Centre",
            "category": "cooling_space",
            "status": "in_progress",
            "priority": "high",
            "description": "",
            "created_at": "2026-11-25T14:41:00",
            "updated_at": "2026-11-25T14:41:00",
        }
        with patch("config.views.fetch_request", return_value=record), patch(
            "config.views.update_request_status",
            side_effect=APIError("invalid_status", "Conflict", status=409),
        ):
            response = self.client.post(
                reverse("request-detail", args=[9]), {"status": "resolved"}
            )

        self.assertEqual(response.status_code, 409)
        self.assertContains(
            response, '<option value="in_progress" selected>', status_code=409
        )
        self.assertNotContains(
            response, '<option value="resolved" selected>', status_code=409
        )
