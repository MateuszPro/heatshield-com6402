
# This file tests the connection between Django and Flask.
# It uses real Django users, groups and login sessions.
# It checks that Django sends the correct staff permissions to Flask.
# It also tests unauthorised access and API failures.
# Flask responses are simulated to keep these tests independent.

import json
from io import BytesIO
from unittest.mock import patch
from urllib.error import URLError

import jwt

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase, override_settings
from django.urls import reverse


@override_settings(
    HEATSHIELD_API_JWT_SECRET="test-only-integration-secret-123456789",
    HEATSHIELD_FLASK_API_URL="http://127.0.0.1:5000",
)
class DjangoFlaskIntegrationTests(TestCase):
    """Test authenticated Django access with mocked Flask responses."""

    @classmethod
    def setUpTestData(cls):
        """Create fictional staff accounts and groups."""

        user_model = get_user_model()

        editors = Group.objects.create(
            name="HeatShield Booking Editors"
        )

        viewers = Group.objects.create(
            name="HeatShield Booking Viewers"
        )

        cls.editor = user_model.objects.create_user(
            username="test_editor",
            password="TestPassword123!",
            is_staff=True,
        )
        cls.editor.groups.add(editors)

        cls.viewer = user_model.objects.create_user(
            username="test_viewer",
            password="TestPassword123!",
            is_staff=True,
        )
        cls.viewer.groups.add(viewers)

        cls.staff_without_group = user_model.objects.create_user(
            username="test_no_group",
            password="TestPassword123!",
            is_staff=True,
        )

        cls.ordinary_user = user_model.objects.create_user(
            username="test_ordinary",
            password="TestPassword123!",
            is_staff=False,
        )

    def test_editor_can_log_in_and_view_centres(self):
        """Allow an editor to access centres through Django."""

        # Log in through the real Django login form.
        login_response = self.client.post(
            reverse("login"),
            {
                "username": "test_editor",
                "password": "TestPassword123!",
            },
        )

        self.assertEqual(login_response.status_code, 302)

        sample_centres = [
            {
                "id": 1,
                "name": "Cooling Centre A",
                "capacity": 10,
                "is_open": True,
                "available_places": 8,
            }
        ]

        # Simulate the response from the Flask server.
        with patch(
            "config.flask_client.urlopen",
            return_value=BytesIO(
                json.dumps(sample_centres).encode("utf-8")
            ),
        ) as mocked_api:

            response = self.client.get(reverse("centres"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Cooling Centre A")
        self.assertContains(response, "Available places: 8")

        # Inspect the token sent by Django to Flask.
        api_request = mocked_api.call_args.args[0]
        authorisation = api_request.get_header("Authorization")

        self.assertTrue(authorisation.startswith("Bearer "))

        token = authorisation.removeprefix("Bearer ")

        claims = jwt.decode(
            token,
            settings.HEATSHIELD_API_JWT_SECRET,
            algorithms=["HS256"],
            issuer="heatshield-django",
            audience="heatshield-flask",
        )

        self.assertEqual(claims["sub"], str(self.editor.pk))
        self.assertEqual(
            claims["permissions"],
            ["bookings:read", "bookings:write"],
        )

        # JWTs must not appear in the browser's HTML.
        self.assertNotIn(
            token,
            response.content.decode("utf-8"),
        )

    def test_viewer_receives_read_only_permission(self):
        """Allow viewers to see centres without write access."""

        self.client.force_login(self.viewer)

        with patch(
            "config.flask_client.urlopen",
            return_value=BytesIO(b"[]"),
        ) as mocked_api:

            response = self.client.get(reverse("centres"))

        self.assertEqual(response.status_code, 200)

        api_request = mocked_api.call_args.args[0]
        token = api_request.get_header(
            "Authorization"
        ).removeprefix("Bearer ")

        claims = jwt.decode(
            token,
            settings.HEATSHIELD_API_JWT_SECRET,
            algorithms=["HS256"],
            issuer="heatshield-django",
            audience="heatshield-flask",
        )

        self.assertEqual(
            claims["permissions"],
            ["bookings:read"],
        )

    def test_anonymous_user_is_redirected(self):
        """Prevent visitors from accessing the centres page."""

        with patch("config.flask_client.urlopen") as mocked_api:
            response = self.client.get(reverse("centres"))

        self.assertEqual(response.status_code, 302)
        self.assertIn("/login/", response["Location"])
        mocked_api.assert_not_called()

    def test_non_staff_user_is_redirected(self):
        """Prevent ordinary users from accessing staff pages."""

        self.client.force_login(self.ordinary_user)

        with patch("config.flask_client.urlopen") as mocked_api:
            response = self.client.get(reverse("centres"))

        self.assertEqual(response.status_code, 302)
        mocked_api.assert_not_called()

    def test_staff_without_booking_group_is_rejected(self):
        """Reject staff who have no booking permissions."""

        self.client.force_login(self.staff_without_group)

        with patch("config.flask_client.urlopen") as mocked_api:
            response = self.client.get(reverse("centres"))

        self.assertEqual(response.status_code, 403)
        mocked_api.assert_not_called()

    def test_flask_connection_failure_returns_503(self):
        """Display a safe error when Flask is unavailable."""

        self.client.force_login(self.editor)

        with patch(
            "config.flask_client.urlopen",
            side_effect=URLError("Internal connection failed"),
        ):
            response = self.client.get(reverse("centres"))

        self.assertEqual(response.status_code, 503)
        self.assertContains(
            response,
            "The cooling centre API is unavailable.",
            status_code=503,
        )

        # Do not display internal connection details.
        self.assertNotIn(
            "Internal connection failed",
            response.content.decode("utf-8"),
        )

    def test_invalid_flask_json_returns_503(self):
        """Handle an invalid JSON response from Flask."""

        self.client.force_login(self.editor)

        with patch(
            "config.flask_client.urlopen",
            return_value=BytesIO(b"not valid JSON"),
        ):
            response = self.client.get(reverse("centres"))

        self.assertEqual(response.status_code, 503)

    def test_unexpected_flask_response_returns_503(self):
        """Reject responses that are not lists of centres."""

        self.client.force_login(self.editor)

        with patch(
            "config.flask_client.urlopen",
            return_value=BytesIO(b'{"status": "ok"}'),
        ):
            response = self.client.get(reverse("centres"))

        self.assertEqual(response.status_code, 503)
