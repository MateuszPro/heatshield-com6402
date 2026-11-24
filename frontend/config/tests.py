
# This file tests the HeatShield staff login system.
# It checks login, logout and access to protected pages.
# Only active staff members should be able to sign in.
# The tests use fictional accounts and a temporary database.

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import Client, SimpleTestCase, TestCase
from django.urls import reverse
from unittest.mock import patch

from .forms import CloseCentreForm, ReassignmentForm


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

        with patch("config.views.fetch_requests", return_value=[]):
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

        with patch("config.views.fetch_requests", return_value=[]):
            response = self.client.get(reverse("home"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["request_counts"]["outstanding"], 0)
        self.assertEqual(response.context["request_counts"]["completed"], 0)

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

    def test_logout_ends_staff_session(self):
        """Remove the staff session when the user logs out."""

        self.client.force_login(self.staff)

        response = self.client.post(reverse("logout"))

        self.assertRedirects(response, reverse("login"))
        self.assertNotIn("_auth_user_id", self.client.session)
