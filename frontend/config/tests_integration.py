
# This file tests the connection between Django and Flask.
# It uses real Django users, groups and login sessions.
# It checks that Django sends the correct staff permissions to Flask.
# It also tests unauthorised access and API failures.
# Flask responses are simulated to keep these tests independent.

import json
import os
import ssl
from contextlib import contextmanager
from email.message import Message
from io import BytesIO
from unittest.mock import patch
from urllib.error import URLError
from urllib.response import addinfourl

import jwt

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from .flask_client import FlaskAPIError, get_cooling_centres


@contextmanager
def synthetic_transport(status=200, location=None):
    """Replace socket transport while keeping urllib's response handlers real."""
    calls = []

    def do_open(handler, connection_class, request, **kwargs):
        """Return a synthetic response and record each outbound request."""
        calls.append((request, kwargs))
        headers = Message()
        code = status if len(calls) == 1 else 200
        if location is not None and len(calls) == 1:
            headers["Location"] = location
        response = addinfourl(BytesIO(b"[]"), headers, request.full_url, code)
        response.msg = "Synthetic response"
        return response

    with (
        patch("urllib.request._opener", None),
        patch("urllib.request.AbstractHTTPHandler.do_open", autospec=True,
              side_effect=do_open),
    ):
        yield calls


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

        request_viewers = Group.objects.create(
            name="HeatShield Request Viewers"
        )
        request_editors = Group.objects.create(
            name="HeatShield Request Editors"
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

        cls.request_viewer = user_model.objects.create_user(
            username="test_request_viewer",
            password="TestPassword123!",
            is_staff=True,
        )
        cls.request_viewer.groups.add(request_viewers)

        cls.request_editor = user_model.objects.create_user(
            username="test_request_editor",
            password="TestPassword123!",
            is_staff=True,
        )
        cls.request_editor.groups.add(request_editors)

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
            "urllib.request.OpenerDirector.open",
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
            "urllib.request.OpenerDirector.open",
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

        with patch("urllib.request.OpenerDirector.open") as mocked_api:
            response = self.client.get(reverse("centres"))

        self.assertEqual(response.status_code, 302)
        self.assertIn("/login/", response["Location"])
        mocked_api.assert_not_called()

    def test_non_staff_user_is_redirected(self):
        """Prevent ordinary users from accessing staff pages."""

        self.client.force_login(self.ordinary_user)

        with patch("urllib.request.OpenerDirector.open") as mocked_api:
            response = self.client.get(reverse("centres"))

        self.assertEqual(response.status_code, 302)
        mocked_api.assert_not_called()

    def test_staff_without_booking_group_is_rejected(self):
        """Reject staff who have no booking permissions."""

        self.client.force_login(self.staff_without_group)

        with patch("urllib.request.OpenerDirector.open") as mocked_api:
            response = self.client.get(reverse("centres"))

        self.assertEqual(response.status_code, 403)
        mocked_api.assert_not_called()

    def assert_request_only_staff_cannot_view_centres(self, user):
        """Reject a real request-only account before any outbound request."""
        self.assertTrue(self.client.login(
            username=user.username, password="TestPassword123!"
        ))

        # Before the compatibility fix this transport returns Flask's 403,
        # which the Django centres view incorrectly presents as a 503.
        with synthetic_transport(status=403) as calls:
            response = self.client.get(reverse("centres"))

        self.assertEqual(response.status_code, 403)
        self.assertEqual(calls, [])

    def test_request_only_viewer_is_rejected_without_api_call(self):
        """Request viewing permission does not grant booking access."""
        self.assert_request_only_staff_cannot_view_centres(self.request_viewer)

    def test_request_only_editor_is_rejected_without_api_call(self):
        """Request editing permission does not grant booking access."""
        self.assert_request_only_staff_cannot_view_centres(self.request_editor)

    def test_booking_viewer_with_request_editor_keeps_read_only_booking_access(self):
        """Keep mixed-group staff access scoped to their booking membership."""
        self.viewer.groups.add(Group.objects.get(name="HeatShield Request Editors"))
        self.assertTrue(self.client.login(
            username=self.viewer.username, password="TestPassword123!"
        ))

        with synthetic_transport() as calls:
            response = self.client.get(reverse("centres"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(calls), 1)
        token = calls[0][0].get_header("Authorization").removeprefix("Bearer ")
        claims = jwt.decode(
            token,
            settings.HEATSHIELD_API_JWT_SECRET,
            algorithms=["HS256"],
            issuer="heatshield-django",
            audience="heatshield-flask",
        )
        self.assertEqual(claims["sub"], str(self.viewer.pk))
        self.assertEqual(claims["permissions"], ["bookings:read"])

    def test_flask_connection_failure_returns_503(self):
        """Display a safe error when Flask is unavailable."""

        self.client.force_login(self.editor)

        with patch(
            "urllib.request.OpenerDirector.open",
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

    def test_authorised_staff_receives_503_for_flask_http_error(self):
        """Keep genuine upstream rejection separate from local access checks."""
        self.client.force_login(self.editor)
        with synthetic_transport(status=403) as calls:
            response = self.client.get(reverse("centres"))

        self.assertEqual(len(calls), 1)
        self.assertContains(
            response, "The cooling centre API is unavailable.", status_code=503
        )

    def test_invalid_flask_json_returns_503(self):
        """Handle an invalid JSON response from Flask."""

        self.client.force_login(self.editor)

        with patch(
            "urllib.request.OpenerDirector.open",
            return_value=BytesIO(b"not valid JSON"),
        ):
            response = self.client.get(reverse("centres"))

        self.assertEqual(response.status_code, 503)

    def test_unexpected_flask_response_returns_503(self):
        """Reject responses that are not lists of centres."""

        self.client.force_login(self.editor)

        with patch(
            "urllib.request.OpenerDirector.open",
            return_value=BytesIO(b'{"status": "ok"}'),
        ):
            response = self.client.get(reverse("centres"))

        self.assertEqual(response.status_code, 503)

    @override_settings(HEATSHIELD_FLASK_API_URL="http://remote.example")
    def test_unsafe_flask_configuration_returns_safe_503(self):
        """Hide unsafe API configuration and avoid issuing a token."""
        self.client.force_login(self.editor)
        with (
            patch("config.flask_client.issue_booking_token") as issue_token,
            patch("urllib.request.OpenerDirector.open",
                  return_value=BytesIO(b"[]")) as transport,
        ):
            response = self.client.get(reverse("centres"))

        issue_token.assert_not_called()
        transport.assert_not_called()
        self.assertContains(response, "The cooling centre API is unavailable.",
                            status_code=503)
        self.assertNotContains(response, "remote.example", status_code=503)

    @override_settings(HEATSHIELD_FLASK_API_URL="https://api.example")
    def test_flask_redirect_returns_safe_503(self):
        """Reject a synthetic redirect without making another request."""
        self.client.force_login(self.editor)
        with (
            patch("urllib.request.getproxies", return_value={}),
            synthetic_transport(307, "http://other.example/private") as calls,
        ):
            response = self.client.get(reverse("centres"))

        self.assertEqual(len(calls), 1)
        self.assertContains(response, "The cooling centre API is unavailable.",
                            status_code=503)
        self.assertNotContains(response, "other.example", status_code=503)
        self.assertNotContains(response, calls[0][0].get_header("Authorization"),
                               status_code=503)


class FlaskTransportPolicyTests(SimpleTestCase):
    """Check authenticated URL and transport policy without network requests."""

    def setUp(self):
        """Use a fictional token rather than a live staff identity."""
        self.user = object()
        self.token = "fictional-transport-test-token"
        token_patch = patch("config.flask_client.issue_booking_token",
                            return_value=self.token)
        self.issue_token = token_patch.start()
        self.addCleanup(token_patch.stop)

    def test_invalid_urls_fail_before_token_or_transport(self):
        """Reject malformed, deceptive and unencrypted remote destinations."""
        invalid_urls = [
            None, "", " ", "/relative", "//api.example", "https:///missing",
            "ftp://api.example", "http://remote.example",
            "http://localhost.example", "http://127.0.0.1.example",
            "http://localhost@remote.example", "https://user:password@api.example",
            "https://@api.example", "https://api.example:",
            "https://api.example:0", "https://api.example:65536",
            "https://api.example:bad", "https://[::1", "https://[::1]junk",
            "https://api..example", "https://-api.example", "https://api_example",
            "https://api.example\\path", "https://api.example/has space",
            "https://api.example/\npath", "https://api.example/\tpath",
            "https://api.example/\x00path", "https://api.example/\x7fpath",
            "https://api.example/?query=1", "https://api.example/?",
            "https://api.example/#fragment", "https://api.example/#",
            "https://%6cocalhost", "https://api.example/%not-encoded",
        ]
        for base_url in invalid_urls:
            with self.subTest(base_url=base_url):
                self.issue_token.reset_mock()
                with (
                    self.settings(HEATSHIELD_FLASK_API_URL=base_url),
                    patch("urllib.request.OpenerDirector.open",
                          return_value=BytesIO(b"[]")) as transport,
                ):
                    with self.assertRaises(FlaskAPIError):
                        get_cooling_centres(self.user)
                self.issue_token.assert_not_called()
                transport.assert_not_called()

    def test_allowed_urls_preserve_endpoint_header_and_timeout(self):
        """Allow literal loopback HTTP and HTTPS while retaining base paths."""
        cases = [
            ("http://localhost:5000/", "http://localhost:5000/api/centres"),
            ("http://127.0.0.1:5000", "http://127.0.0.1:5000/api/centres"),
            ("http://127.0.0.2:5000", "http://127.0.0.2:5000/api/centres"),
            ("http://[::1]:5000/", "http://[::1]:5000/api/centres"),
            ("https://api.example", "https://api.example/api/centres"),
            ("https://api.example:8443/service/",
             "https://api.example:8443/service/api/centres"),
        ]
        for base_url, endpoint in cases:
            with self.subTest(base_url=base_url):
                with (
                    self.settings(HEATSHIELD_FLASK_API_URL=base_url),
                    patch("urllib.request.getproxies", return_value={}),
                    patch("urllib.request.install_opener") as install,
                    synthetic_transport() as calls,
                ):
                    self.assertEqual(get_cooling_centres(self.user), [])
                self.assertEqual(len(calls), 1)
                request, _ = calls[0]
                self.assertEqual(request.full_url, endpoint)
                self.assertEqual(request.get_header("Authorization"),
                                 f"Bearer {self.token}")
                self.assertEqual(request.timeout, 5)
                install.assert_not_called()

    def test_loopback_http_stays_direct_with_environment_proxy(self):
        """Do not send loopback bearer requests to an environment proxy."""
        for host in ("localhost:5000", "127.0.0.1:5000", "[::1]:5000"):
            with self.subTest(host=host):
                with (
                    self.settings(HEATSHIELD_FLASK_API_URL=f"http://{host}"),
                    patch.dict(os.environ, {"http_proxy": "http://proxy.example:8080",
                                            "no_proxy": ""}, clear=True),
                    patch("urllib.request.proxy_bypass", return_value=False),
                    synthetic_transport() as calls,
                ):
                    self.assertEqual(get_cooling_centres(self.user), [])
                self.assertEqual(len(calls), 1)
                request, _ = calls[0]
                self.assertEqual(request.host, host)
                self.assertEqual(request.selector, "/api/centres")
                self.assertIsNone(request._tunnel_host)
                self.assertIsNone(request.get_header("Proxy-authorization"))

    @override_settings(HEATSHIELD_FLASK_API_URL="https://api.example")
    def test_https_keeps_proxy_support_and_certificate_verification(self):
        """Keep standard HTTPS proxy tunnelling and certificate checks."""
        with (
            patch.dict(os.environ, {"https_proxy": "http://proxy.example:8080",
                                    "no_proxy": ""}, clear=True),
            patch("urllib.request.proxy_bypass", return_value=False),
            synthetic_transport() as calls,
        ):
            self.assertEqual(get_cooling_centres(self.user), [])
        self.assertEqual(len(calls), 1)
        request, options = calls[0]
        self.assertEqual(request.host, "proxy.example:8080")
        self.assertEqual(request._tunnel_host, "api.example")
        self.assertEqual(request.timeout, 5)
        self.assertTrue(options["context"].check_hostname)
        self.assertEqual(options["context"].verify_mode, ssl.CERT_REQUIRED)

    @override_settings(HEATSHIELD_FLASK_API_URL="https://api.example")
    def test_redirects_never_make_a_second_outbound_request(self):
        """Exercise urllib's real redirect path for all supported codes."""
        targets = [
            "https://api.example/elsewhere",
            "https://other.example/elsewhere",
            "http://api.example/elsewhere",
        ]
        for status in (301, 302, 303, 307, 308):
            for target in targets:
                with self.subTest(status=status, target=target):
                    with (
                        patch("urllib.request.getproxies", return_value={}),
                        synthetic_transport(status, target) as calls,
                    ):
                        failure = None
                        try:
                            get_cooling_centres(self.user)
                        except FlaskAPIError as error:
                            failure = error
                    self.assertEqual(len(calls), 1)
                    self.assertIsNotNone(failure)
                    self.assertNotIn(target, str(failure))
                    self.assertNotIn(self.token, str(failure))

    @override_settings(HEATSHIELD_FLASK_API_URL="https://api.example")
    def test_request_construction_failure_uses_safe_error(self):
        """Convert a request-construction failure without leaking its detail."""
        with (
            patch("config.flask_client.Request",
                  side_effect=ValueError("private configuration detail")),
            patch("urllib.request.OpenerDirector.open") as transport,
        ):
            with self.assertRaises(FlaskAPIError) as failure:
                get_cooling_centres(self.user)
        transport.assert_not_called()
        self.assertNotIn("private configuration detail", str(failure.exception))
        self.assertNotIn(self.token, str(failure.exception))
