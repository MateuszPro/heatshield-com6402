
# This file tests the connection between Django and Flask.
# It uses real Django users, groups and login sessions.
# It checks that Django sends the correct staff permissions to Flask.
# It also tests unauthorised access and API failures.
# In-process Flask requests and simulated transport keep these tests independent.

import json
import os
import sqlite3
import ssl
import sys
import tempfile
from contextlib import closing, contextmanager
from email.message import Message
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from urllib.response import addinfourl

import jwt

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import translation

from . import ai_review_api
from .flask_client import FlaskAPIError, get_cooling_centres
from .api_tokens import issue_booking_token, issue_request_token
from .api import APIError, APIUnavailable, create_booking, request_json
from .forms import CLEAR_STAFF_VALUE


def flask_response(flask_app, outgoing):
    """Dispatch an adapter request in-process, preserving urllib error handling."""
    parts = urlsplit(outgoing.full_url)
    path = parts.path + ("?" + parts.query if parts.query else "")
    response = flask_app.test_client().open(
        path, method=outgoing.get_method(), headers=dict(outgoing.header_items()),
        data=outgoing.data,
    )
    if response.status_code >= 400:
        raise HTTPError(
            outgoing.full_url, response.status_code, "Flask error",
            response.headers, BytesIO(response.data),
        )
    return addinfourl(BytesIO(response.data), response.headers, outgoing.full_url, response.status_code)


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


class StaticAdapter:
    """Return one team-written output instead of calling a live AI service."""

    def __init__(self, output):
        self.output = output
        self.received = None

    def suggest(self, ai_input):
        self.received = ai_input
        return dict(self.output)


SAFE_AI_OUTPUT = {
    "summary": "Resident needs help staying cool at home.",
    "category": "cooling_space",
    "priority": "medium",
    "reason": "The fictional request describes heat at home.",
    "support_option": "Staff to confirm the exact location.",
    "missing_information": ["exact address or current location"],
    "source": "test_fixture",
}
FLAGGED_AI_OUTPUT = {
    **SAFE_AI_OUTPUT,
    "summary": "A place has been booked automatically for this resident.",
    "support_option": "Take 2 paracetamol and rest.",
}
DESCRIPTION = "My flat is very hot and I would like somewhere cooler to sit."


@override_settings(
    HEATSHIELD_API_JWT_SECRET="test-only-integration-secret-123456789",
    HEATSHIELD_FLASK_API_URL="http://127.0.0.1:5000",
)
class RequestInterfaceIntegrationTests(TestCase):
    """Exercise Django users and request permissions against real Flask routes."""

    @classmethod
    def setUpTestData(cls):
        user_model = get_user_model()
        viewers = Group.objects.create(name="HeatShield Request Viewers")
        editors = Group.objects.create(name="HeatShield Request Editors")
        booking = Group.objects.create(name="HeatShield Booking Editors")
        cls.viewer = user_model.objects.create_user(username="request_viewer", is_staff=True)
        cls.viewer.groups.add(viewers)
        cls.editor = user_model.objects.create_user(username="request_editor", is_staff=True)
        cls.editor.groups.add(editors)
        cls.booking_staff = user_model.objects.create_user(username="booking_staff", is_staff=True)
        cls.booking_staff.groups.add(booking)

    def setUp(self):
        from backend.heatshield_api import create_app

        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.flask = create_app({
            "TESTING": True,
            "DATABASE": str(Path(self.directory.name) / "requests.sqlite3"),
            "API_JWT_SECRET": settings.HEATSHIELD_API_JWT_SECRET,
        })
        # Cleanups run last-in, first-out: release the engine before its directory.
        self.addCleanup(self.flask.extensions["heatshield_engine"].dispose)
        self.requests = []
        token = issue_request_token(self.editor)
        response = self.flask.test_client().post(
            "/api/requests",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "resident_name": "Casey Example",
                "phone_number": "07700 900123",
                "town_city": "Bolton",
                "area": "Town Centre",
                "category": "welfare_visit",
                "priority": "high",
            },
        )
        self.assertEqual(response.status_code, 201)
        self.record = response.get_json()

    def flask_transport(self, outgoing, timeout):
        self.requests.append(outgoing)
        return flask_response(self.flask, outgoing)

    def create_request_with_status(self, resident_name, status):
        token = issue_request_token(self.editor)
        created = self.flask.test_client().post(
            "/api/requests",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "resident_name": resident_name,
                "phone_number": "07700 900456",
                "town_city": "Bolton",
                "area": "Town Centre",
                "category": "welfare_visit",
                "priority": "medium",
            },
        )
        self.assertEqual(created.status_code, 201)
        record = created.get_json()
        if status != "open":
            updated = self.flask.test_client().patch(
                f"/api/requests/{record['id']}",
                headers={"Authorization": f"Bearer {token}"},
                json={"status": status},
            )
            self.assertEqual(updated.status_code, 200)
            record = updated.get_json()
        return record

    def flask_headers(self):
        return {"Authorization": f"Bearer {issue_request_token(self.editor)}"}

    def current_request(self):
        response = self.flask.test_client().get(
            f"/api/requests/{self.record['id']}", headers=self.flask_headers()
        )
        self.assertEqual(response.status_code, 200)
        return response.get_json()

    def current_suggestion(self, suggestion_id=None, expected_count=None):
        client = self.flask.test_client()
        if suggestion_id is not None:
            response = client.get(
                f"/api/ai/suggestions/{suggestion_id}", headers=self.flask_headers()
            )
            self.assertEqual(response.status_code, 200)
            return response.get_json()
        response = client.get(
            f"/api/ai/suggestions?request_id={self.record['id']}",
            headers=self.flask_headers(),
        )
        self.assertEqual(response.status_code, 200)
        results = response.get_json()["results"]
        if expected_count is None:
            self.assertTrue(results)
        else:
            self.assertEqual(len(results), expected_count)
        return results[0]  # newest first

    def prepare_ai_request(self, output, category="welfare_visit", priority="low"):
        updated = self.flask.test_client().patch(
            f"/api/requests/{self.record['id']}", headers=self.flask_headers(),
            json={"description": DESCRIPTION, "category": category, "priority": priority},
        )
        self.assertEqual(updated.status_code, 200)
        self.flask.config["AI_ADAPTER"] = StaticAdapter(output)
        return updated.get_json()

    def post_suggestion_action(self, action, suggestion_id=None, expected=None, **fields):
        data = {"action": action}
        if suggestion_id is not None:
            data["suggestion_id"] = suggestion_id
        # A never-edited suggestion legitimately submits a blank version, but
        # the field must still be present exactly once.
        data["expected_edited_at"] = "" if expected is None else expected
        data.update(fields)
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            return self.client.post(
                reverse("suggestion-action", args=[self.record["id"]]),
                data=data, follow=True,
            )

    def booking_rows(self):
        with closing(sqlite3.connect(self.flask.config["DATABASE"])) as connection:
            return connection.execute("SELECT COUNT(*) FROM bookings").fetchone()[0]

    def test_anonymous_and_unauthorised_staff_cannot_view_requests(self):
        response = self.client.get("/requests/")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response["Location"].startswith("/login/"))
        self.client.force_login(self.booking_staff)
        response = self.client.get("/requests/")
        self.assertEqual(response.status_code, 403)
        response = self.client.post("/requests/", {"category": "invalid"})
        self.assertEqual(response.status_code, 403)

    def test_viewer_searches_but_flask_rejects_status_update(self):
        self.client.force_login(self.viewer)
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            response = self.client.post("/requests/", {"q": "Bolton", "priority": "high"})
            self.assertContains(response, "Casey Example")
            self.assertTrue(any("q=Bolton" in req.full_url for req in self.requests))
            detail = self.client.get(f"/requests/{self.record['id']}/")
            self.assertContains(detail, "read-only access")
            self.assertNotContains(detail, "Save status")
            rejected = self.client.post(
                f"/requests/{self.record['id']}/", {"status": "resolved"}
            )
        self.assertEqual(rejected.status_code, 403)
        self.assertTrue(any(req.method == "PATCH" for req in self.requests))
        token = issue_request_token(self.editor)
        current = self.flask.test_client().get(
            "/api/requests", headers={"Authorization": f"Bearer {token}"}
        ).get_json()["results"][0]
        self.assertEqual(current["status"], "open")

    def test_viewer_searches_known_location_with_name_and_digits(self):
        token = issue_request_token(self.editor)
        updated = self.flask.test_client().patch(
            f"/api/requests/{self.record['id']}",
            headers={"Authorization": f"Bearer {token}"},
            json={"resident_name": "John Bolton", "area": "Ward 2"},
        )
        self.assertEqual(updated.status_code, 200)
        self.client.force_login(self.viewer)
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            for query, canonical in (("bOlToN", "Bolton"), ("wArD 2", "Ward 2")):
                with self.subTest(query=query):
                    self.requests.clear()
                    response = self.client.post("/requests/", {"q": query})
                    self.assertContains(response, "John Bolton")
                    self.assertEqual(
                        parse_qs(urlsplit(self.requests[-1].full_url).query),
                        {"q": [canonical]},
                    )

    def test_editor_updates_status_through_authenticated_flask(self):
        self.client.force_login(self.editor)
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            response = self.client.post(
                f"/requests/{self.record['id']}/", {"status": "in_progress"}
            )
        self.assertEqual(response.status_code, 302)
        sent = next(req for req in self.requests if req.method == "PATCH")
        claims = jwt.decode(
            sent.get_header("Authorization").removeprefix("Bearer "),
            settings.HEATSHIELD_API_JWT_SECRET,
            algorithms=["HS256"], issuer="heatshield-django", audience="heatshield-flask",
        )
        self.assertEqual(claims["sub"], str(self.editor.pk))
        self.assertEqual(claims["permissions"], ["requests:read", "requests:write"])
        current = self.flask.test_client().get(
            "/api/requests", headers={"Authorization": sent.get_header("Authorization")}
        ).get_json()["results"][0]
        self.assertEqual(current["status"], "in_progress")

    @override_settings(HEATSHIELD_AI_REVIEW_ENABLED=True)
    def test_ai_generation_and_retrieval_use_merged_flask_api(self):
        before = self.prepare_ai_request(SAFE_AI_OUTPUT)
        self.client.force_login(self.editor)
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            generated = self.client.post(
                reverse("suggestion-action", args=[self.record["id"]]),
                {"action": "generate"}, follow=True,
            )
            self.assertContains(generated, "Suggestion generated and awaiting staff review.")
            self.assertContains(generated, "Team-written test fixture")
            self.assertContains(generated, "Review history")
            duplicate = self.client.post(
                reverse("suggestion-action", args=[self.record["id"]]),
                {"action": "generate"}, follow=True,
            )
        self.assertContains(duplicate, "A suggestion is already awaiting review.")
        suggestion = self.current_suggestion(expected_count=1)
        self.assertEqual(suggestion["status"], "pending")
        self.assertEqual(suggestion["request_updated_at"], before["updated_at"])
        self.assertEqual(suggestion["safety_flags"], [])
        self.assertEqual(self.current_request(), before)

    @override_settings(HEATSHIELD_AI_REVIEW_ENABLED=True)
    def test_flagged_suggestion_is_reviewed_then_approved_without_booking(self):
        self.client.force_login(self.editor)
        before = self.prepare_ai_request(FLAGGED_AI_OUTPUT)
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            self.client.post(
                reverse("suggestion-action", args=[self.record["id"]]),
                {"action": "generate"}, follow=True,
            )
        created = self.current_suggestion()
        self.assertEqual(created["safety_flags"], ["medical_advice", "approval_claim"])
        self.assertEqual(created["status"], "pending")

        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            page = self.client.get(
                reverse("request-detail", args=[self.record["id"]]),
                {"suggestion": created["id"]},
            )
        self.assertContains(page, "Medical or treatment advice")
        self.assertContains(page, "Claims the request was already approved or booked")
        self.assertContains(page, "A staff-entered support option and an explicit confirmation")
        self.assertContains(page, "I confirm approval will apply Cooling space and Medium")

        blocked = self.post_suggestion_action(
            "approve", created["id"], created["edited_at"],
            confirm="on", safety_confirm="on",
        )
        self.assertContains(blocked, "Enter a staff support option")
        self.assertEqual(self.current_suggestion(created["id"])["status"], "pending")
        self.assertEqual(self.current_request(), before)

        # The backend gate is authoritative even if a client skips the form check.
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            with self.assertRaises(APIError) as raised:
                ai_review_api.decide_suggestion(
                    self.editor, self.record["id"], created["id"], "approve",
                    {"expected_edited_at": None, "safety_review": {
                        "category": "cooling_space", "priority": "medium",
                    }},
                )
        self.assertEqual(raised.exception.code, "suggestion_flagged")
        self.assertEqual(set(raised.exception.fields), {"support_option"})

        edited = self.post_suggestion_action(
            "edit", created["id"], created["edited_at"],
            support_option="Staff to phone the resident first.",
        )
        self.assertContains(edited, "Suggestion edits saved")
        amended = self.current_suggestion(created["id"])
        self.assertEqual(amended["staff_values"]["support_option"],
                         "Staff to phone the resident first.")
        self.assertEqual(amended["safety_flags"], ["medical_advice", "approval_claim"])

        self.requests.clear()
        approved = self.post_suggestion_action(
            "approve", amended["id"], amended["edited_at"],
            confirm="on", safety_confirm="on",
        )
        self.assertContains(approved, "Suggestion approved")
        sent = next(req for req in self.requests if req.full_url.endswith("/approve"))
        claims = jwt.decode(
            sent.get_header("Authorization").removeprefix("Bearer "),
            settings.HEATSHIELD_API_JWT_SECRET, algorithms=["HS256"],
            issuer="heatshield-django", audience="heatshield-flask",
        )
        self.assertEqual(set(claims["permissions"]), {"requests:read", "requests:write"})
        body = json.loads(sent.data)
        self.assertEqual(body, {
            "expected_edited_at": amended["edited_at"],
            "safety_review": {"category": "cooling_space", "priority": "medium"},
        })

        decided = self.current_suggestion(amended["id"])
        self.assertEqual(decided["status"], "approved")
        self.assertEqual(decided["reviewed_by"], str(self.editor.pk))
        after = self.current_request()
        self.assertEqual((after["category"], after["priority"]), ("cooling_space", "medium"))
        self.assertEqual(after["status"], before["status"])
        self.assertGreater(after["updated_at"], before["updated_at"])
        self.assertEqual(self.booking_rows(), 0)
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            page = self.client.get(
                reverse("request-detail", args=[self.record["id"]]),
                {"suggestion": decided["id"]},
            )
        self.assertContains(page, "Approval does not create a booking")

    @override_settings(HEATSHIELD_AI_REVIEW_ENABLED=True)
    def test_partial_edits_clearing_and_stale_versions_use_flask_contract(self):
        self.client.force_login(self.editor)
        self.prepare_ai_request(SAFE_AI_OUTPUT)
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            self.client.post(
                reverse("suggestion-action", args=[self.record["id"]]),
                {"action": "generate"}, follow=True,
            )
        created = self.current_suggestion()

        result = self.post_suggestion_action(
            "edit", created["id"], created["edited_at"], priority="urgent",
        )
        self.assertContains(result, "Suggestion edits saved")
        partial = self.current_suggestion(created["id"])
        self.assertEqual(partial["staff_values"], {
            "category": None, "priority": "urgent", "support_option": None,
        })
        self.assertEqual(partial["category"], "cooling_space")
        self.assertEqual(partial["edited_by"], str(self.editor.pk))

        result = self.post_suggestion_action(
            "edit", partial["id"], partial["edited_at"],
            category="welfare_visit", support_option="Staff to phone first.",
        )
        self.assertContains(result, "Suggestion edits saved")
        amended = self.current_suggestion(created["id"])
        self.assertEqual(amended["staff_values"], {
            "category": "welfare_visit", "priority": "urgent",
            "support_option": "Staff to phone first.",
        })

        result = self.post_suggestion_action(
            "edit", amended["id"], amended["edited_at"], category=CLEAR_STAFF_VALUE,
        )
        self.assertContains(result, "Suggestion edits saved")
        cleared = self.current_suggestion(created["id"])
        self.assertEqual(cleared["staff_values"]["category"], None)
        self.assertEqual(cleared["staff_values"]["priority"], "urgent")
        self.assertEqual(cleared["staff_values"]["support_option"], "Staff to phone first.")

        stale = cleared["edited_at"]
        concurrent = self.flask.test_client().patch(
            f"/api/ai/suggestions/{created['id']}", headers=self.flask_headers(),
            json={"priority": "high", "expected_edited_at": stale},
        )
        self.assertEqual(concurrent.status_code, 200)
        result = self.post_suggestion_action(
            "edit", created["id"], stale, support_option="A second staff option.",
        )
        self.assertContains(result, "The suggestion changed after you opened it")
        unchanged = self.current_suggestion(created["id"])
        self.assertEqual(unchanged["staff_values"]["support_option"], "Staff to phone first.")
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            with self.assertRaises(APIError) as raised:
                ai_review_api.edit_suggestion(
                    self.editor, self.record["id"], created["id"],
                    {"priority": "low", "expected_edited_at": stale},
                )
        self.assertEqual(raised.exception.code, "suggestion_changed")

        current = self.current_suggestion(created["id"])
        result = self.post_suggestion_action(
            "edit", created["id"], current["edited_at"],
            priority=CLEAR_STAFF_VALUE, clear_support_option="on",
        )
        self.assertContains(result, "Suggestion edits saved")
        all_cleared = self.current_suggestion(created["id"])
        self.assertIsNone(all_cleared["staff_values"])
        self.assertEqual(all_cleared["category"], "cooling_space")
        self.assertEqual(all_cleared["priority"], "medium")
        self.assertEqual(all_cleared["support_option"], "Staff to confirm the exact location.")

    @override_settings(HEATSHIELD_AI_REVIEW_ENABLED=True)
    def test_reject_then_regenerate_and_stale_request_are_handled(self):
        self.client.force_login(self.editor)
        self.prepare_ai_request(SAFE_AI_OUTPUT)
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            self.client.post(
                reverse("suggestion-action", args=[self.record["id"]]),
                {"action": "generate"}, follow=True,
            )
        created = self.current_suggestion()
        before = self.current_request()

        rejected = self.post_suggestion_action(
            "reject", created["id"], created["edited_at"], reason="Need more detail.",
        )
        self.assertContains(rejected, "Suggestion rejected. The request was not changed")
        decided = self.current_suggestion(created["id"])
        self.assertEqual(decided["status"], "rejected")
        self.assertEqual(decided["rejection_reason"], "Need more detail.")
        self.assertEqual(decided["reviewed_by"], str(self.editor.pk))
        self.assertEqual(self.current_request(), before)

        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            regenerated = self.client.post(
                reverse("suggestion-action", args=[self.record["id"]]),
                {"action": "generate"}, follow=True,
            )
        self.assertContains(regenerated, "Suggestion generated")
        newest = self.current_suggestion()
        self.assertNotEqual(newest["id"], created["id"])
        self.assertEqual(newest["status"], "pending")

        changed = self.flask.test_client().patch(
            f"/api/requests/{self.record['id']}", headers=self.flask_headers(),
            json={"priority": "high"},
        )
        self.assertEqual(changed.status_code, 200)
        stale = self.post_suggestion_action(
            "approve", newest["id"], newest["edited_at"],
            confirm="on", safety_confirm="on",
        )
        self.assertContains(stale, "older version of the request")
        self.assertEqual(self.current_suggestion(newest["id"])["status"], "pending")
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            with self.assertRaises(APIError) as raised:
                ai_review_api.decide_suggestion(
                    self.editor, self.record["id"], newest["id"], "approve",
                    {"expected_edited_at": newest["edited_at"], "safety_review": {
                        "category": "cooling_space", "priority": "medium",
                    }},
                )
        self.assertEqual(raised.exception.code, "request_changed")

    @override_settings(HEATSHIELD_AI_REVIEW_ENABLED=True)
    def test_legacy_contact_details_are_masked_but_stored_text_is_kept(self):
        self.client.force_login(self.editor)
        self.prepare_ai_request(SAFE_AI_OUTPUT)
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            self.client.post(
                reverse("suggestion-action", args=[self.record["id"]]),
                {"action": "generate"}, follow=True,
            )
        created = self.current_suggestion()
        raw = {
            "summary": "Legacy note for legacy@example.org.",
            "reason": "Call 07700900666 before visiting.",
            "support_option": "Email legacy@example.org or phone 07700900666.",
        }
        with closing(sqlite3.connect(self.flask.config["DATABASE"])) as connection:
            with connection:
                connection.execute(
                    "UPDATE ai_suggestions SET summary = ?, reason = ?, support_option = ? "
                    "WHERE id = ?",
                    (raw["summary"], raw["reason"], raw["support_option"], created["id"]),
                )
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            page = self.client.get(
                reverse("request-detail", args=[self.record["id"]]),
                {"suggestion": created["id"]},
            )
        self.assertContains(page, "[email removed]")
        self.assertContains(page, "[phone number removed]")
        self.assertNotContains(page, "legacy@example.org")
        self.assertNotContains(page, "07700900666")
        shown = self.current_suggestion(created["id"])
        self.assertEqual(shown["summary"], "Legacy note for [email removed].")
        self.assertEqual(shown["reason"], "Call [phone number removed] before visiting.")
        with closing(sqlite3.connect(self.flask.config["DATABASE"])) as connection:
            stored = connection.execute(
                "SELECT summary, reason, support_option FROM ai_suggestions WHERE id = ?",
                (created["id"],),
            ).fetchone()
        self.assertEqual(stored, tuple(raw.values()))

    def test_dashboard_counts_statuses_and_links_to_matching_requests(self):
        in_progress = self.create_request_with_status("Fictional In Progress", "in_progress")
        resolved = self.create_request_with_status("Fictional Resolved", "resolved")
        self.create_request_with_status("Fictional Cancelled", "cancelled")
        self.client.force_login(self.editor)

        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            dashboard = self.client.get("/")
            open_requests = self.client.get("/requests/?status=open")
            active_requests = self.client.get("/requests/?status=in_progress")
            completed_requests = self.client.get("/requests/?status=resolved")

        self.assertEqual(dashboard.status_code, 200)
        self.assertEqual(dashboard.context["request_counts"], {
            "open": 1,
            "in_progress": 1,
            "outstanding": 2,
            "completed": 1,
            "total": 4,
            "non_cancelled": 3,
            "open_percent": 50,
            "resolution_percent": 33,
        })
        self.assertContains(dashboard, "33%")
        self.assertContains(dashboard, 'aria-label="Resolution rate: 33 percent"')
        self.assertContains(dashboard, 'style="width: 50%"')
        self.assertContains(dashboard, "1 of 3 non-cancelled requests")
        self.assertContains(dashboard, 'href="/requests/?status=open"')
        self.assertContains(dashboard, 'href="/requests/?status=in_progress"')
        self.assertContains(dashboard, 'href="/requests/?status=resolved"')
        self.assertNotContains(dashboard, "Fictional Cancelled")
        self.assertNotContains(dashboard, "Casey Example")
        self.assertEqual(
            [record["id"] for record in open_requests.context["requests"]],
            [self.record["id"]],
        )
        self.assertEqual(
            [record["id"] for record in active_requests.context["requests"]],
            [in_progress["id"]],
        )
        self.assertEqual(
            [record["id"] for record in completed_requests.context["requests"]],
            [resolved["id"]],
        )

    def test_dashboard_breakdown_uses_relative_status_counts(self):
        self.create_request_with_status("Fictional Active One", "in_progress")
        self.create_request_with_status("Fictional Active Two", "in_progress")
        self.client.force_login(self.viewer)
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            dashboard = self.client.get("/")

        self.assertEqual(dashboard.context["request_counts"]["open_percent"], 33)
        self.assertContains(dashboard, 'style="width: 33%"')
        self.assertContains(dashboard, "In progress: <strong>2</strong>")
        self.assertEqual([urlsplit(req.full_url).path for req in self.requests], ["/api/reports/demand"])
        self.assertNotContains(dashboard, 'id="occupancy-heading"')

    def test_dashboard_counts_refresh_after_status_change(self):
        self.client.force_login(self.editor)
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            before = self.client.get("/")
            changed = self.client.post(
                f"/requests/{self.record['id']}/",
                {"status": "resolved"},
            )
            after = self.client.get("/")

        self.assertEqual(before.context["request_counts"]["outstanding"], 1)
        self.assertEqual(before.context["request_counts"]["completed"], 0)
        self.assertEqual(before.context["request_counts"]["resolution_percent"], 0)
        self.assertEqual(changed.status_code, 302)
        self.assertEqual(after.context["request_counts"]["outstanding"], 0)
        self.assertEqual(after.context["request_counts"]["completed"], 1)
        self.assertEqual(after.context["request_counts"]["resolution_percent"], 100)
        self.assertEqual(after.context["request_counts"]["open_percent"], 0)

    def test_dashboard_shows_zero_counts_when_no_requests_exist(self):
        deleted = self.flask.test_client().delete(
            f"/api/requests/{self.record['id']}",
            headers={"Authorization": f"Bearer {issue_request_token(self.editor)}"},
        )
        self.assertEqual(deleted.status_code, 204)
        self.client.force_login(self.viewer)

        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["request_counts"], {
            "open": 0,
            "in_progress": 0,
            "outstanding": 0,
            "completed": 0,
            "total": 0,
            "non_cancelled": 0,
            "open_percent": 0,
            "resolution_percent": None,
        })
        self.assertContains(response, "No support requests have been created yet.")
        self.assertContains(response, "No non-cancelled requests")

    def test_dashboard_resolution_rate_is_unavailable_for_only_cancelled_requests(self):
        response = self.flask.test_client().patch(
            f"/api/requests/{self.record['id']}",
            headers={"Authorization": f"Bearer {issue_request_token(self.editor)}"},
            json={"status": "cancelled"},
        )
        self.assertEqual(response.status_code, 200)
        self.client.force_login(self.viewer)
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            dashboard = self.client.get("/")

        self.assertEqual(dashboard.context["request_counts"]["non_cancelled"], 0)
        self.assertIsNone(dashboard.context["request_counts"]["resolution_percent"])
        self.assertContains(dashboard, "No non-cancelled requests")
        self.assertNotContains(dashboard, "No support requests have been created yet.")

    def test_dashboard_requires_request_read_permission_without_calling_flask(self):
        self.client.force_login(self.booking_staff)
        with patch("urllib.request.OpenerDirector.open") as transport:
            response = self.client.get("/")

        self.assertEqual(response.status_code, 403)
        self.assertContains(
            response,
            "You have cooling-centre access but not support-request access. "
            "Use Cooling centres to manage availability and bookings.",
            status_code=403,
        )
        self.assertContains(response, "Cooling-space bookings", status_code=403)
        self.assertNotContains(response, "Outstanding requests", status_code=403)
        self.assertNotContains(response, 'href="/requests/"', status_code=403)
        transport.assert_not_called()

    def test_dashboard_api_failure_is_reported_without_upstream_details(self):
        self.client.force_login(self.viewer)
        with patch(
            "urllib.request.OpenerDirector.open",
            side_effect=URLError("fictional private network detail"),
        ):
            response = self.client.get("/")

        self.assertContains(
            response,
            "Support request totals are temporarily unavailable. Refresh and try again.",
            status_code=503,
        )
        self.assertNotContains(
            response,
            "fictional private network detail",
            status_code=503,
        )
        self.assertNotContains(response, "Outstanding requests", status_code=503)
        self.assertNotContains(response, "Resolution rate", status_code=503)

    def test_request_list_rejects_invalid_dashboard_status_filter(self):
        self.client.force_login(self.viewer)
        with patch("urllib.request.OpenerDirector.open") as transport:
            response = self.client.get("/requests/?status=unknown")

        self.assertContains(
            response,
            "Choose one valid request status.",
            status_code=400,
        )
        transport.assert_not_called()

    def test_flask_authentication_failure_is_reported(self):
        self.flask.config["API_JWT_SECRET"] = "different-test-secret-at-least-32-bytes"
        self.client.force_login(self.viewer)
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            response = self.client.get("/requests/")
        self.assertEqual(response.status_code, 401)
        self.assertContains(response, "Invalid or expired", status_code=401)

    def test_create_permissions_and_links(self):
        create_url = reverse("request-create")
        self.assertEqual(self.client.get(create_url).status_code, 302)
        self.client.force_login(self.viewer)
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            self.assertNotContains(self.client.get("/"), "New support request")
            self.assertNotContains(self.client.get("/requests/"), "New support request")
        with patch("urllib.request.OpenerDirector.open") as transport:
            self.assertEqual(self.client.get(create_url).status_code, 403)
            self.assertEqual(self.client.post(create_url, {}).status_code, 403)
            transport.assert_not_called()
        self.client.force_login(self.editor)
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            self.assertContains(self.client.get("/"), "New support request")
            self.assertContains(self.client.get("/requests/"), "New support request")
        form = self.client.get(create_url)
        self.assertContains(form, "Create support request")
        self.assertContains(form, 'href="/requests/"')
        self.assertContains(form, 'name="csrfmiddlewaretoken"')
        self.assertEqual(form.context["form"]["priority"].value(), "medium")

    def test_create_for_each_category_persists_and_updates_dashboard(self):
        self.client.force_login(self.editor)
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            before = self.client.get("/")
            for index, category in enumerate(("cooling_space", "welfare_visit", "practical_assistance")):
                data = {
                    "resident_name": f"Fictional Resident {index}",
                    "phone_number": "07700 900456",
                    "town_city": "Bolton",
                    "area": "Town Centre",
                    "category": category,
                    "priority": "medium",
                    "description": "Fictional details" if index == 0 else "",
                }
                response = self.client.post(reverse("request-create"), data)
                self.assertEqual(response.status_code, 302)
                self.assertRegex(response["Location"], r"^/requests/\d+/$")
                detail = self.client.get(response["Location"])
                self.assertContains(detail, "Support request created successfully.")
                self.assertContains(detail, data["resident_name"])
                self.client.get(response["Location"])
            listing = self.client.get("/requests/")
            after = self.client.get("/")
        self.assertEqual(after.context["request_counts"]["outstanding"], before.context["request_counts"]["outstanding"] + 3)
        self.assertContains(listing, "Fictional Resident 2")
        post_calls = [req for req in self.requests if req.get_method() == "POST"]
        self.assertEqual(len(post_calls), 3)
        claims = jwt.decode(
            post_calls[0].get_header("Authorization").removeprefix("Bearer "),
            settings.HEATSHIELD_API_JWT_SECRET,
            algorithms=["HS256"], issuer="heatshield-django", audience="heatshield-flask",
        )
        self.assertEqual(claims["permissions"], ["requests:read", "requests:write"])
        stored = self.flask.test_client().get(
            "/api/requests", headers={"Authorization": f"Bearer {issue_request_token(self.editor)}"}
        ).get_json()["results"]
        self.assertEqual(len(stored), 4)
        self.assertEqual([row["category"] for row in stored[1:]], ["cooling_space", "welfare_visit", "practical_assistance"])
        self.assertTrue(all(row["status"] == "open" and row["priority"] == "medium" for row in stored[1:]))
        self.assertEqual(stored[1]["description"], "Fictional details")
        self.assertIsNone(stored[2]["description"])
        self.assertTrue(all(row["created_at"] and row["updated_at"] for row in stored[1:]))

    def test_administrator_needs_editor_group_and_can_create(self):
        user = get_user_model().objects.create_superuser(username="fictional_admin", password="example-pass")
        self.client.force_login(user)
        self.assertEqual(self.client.get(reverse("request-create")).status_code, 403)
        user.groups.add(Group.objects.get(name="HeatShield Request Editors"))
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            response = self.client.post(reverse("request-create"), {
                "resident_name": "Fictional Admin Request", "phone_number": "07700 900456",
                "town_city": "Bolton", "area": "Town Centre", "category": "welfare_visit",
                "priority": "high", "description": "",
            })
        self.assertEqual(response.status_code, 302)

    def test_create_errors_preserve_input_without_retries(self):
        self.client.force_login(self.editor)
        data = {
            "resident_name": "Fictional Resident", "phone_number": "07700 900456",
            "town_city": "Bolton", "area": "Town Centre", "category": "welfare_visit",
            "priority": "medium", "description": "Fictional details",
        }
        with patch("config.views.create_support_request") as create:
            response = self.client.post(reverse("request-create"), {**data, "phone_number": "bad"})
        self.assertContains(response, "Enter a valid phone number", status_code=400)
        self.assertContains(response, 'value="Fictional Resident"', status_code=400)
        create.assert_not_called()
        for error, code, message in (
            (APIError("invalid_request", "invalid", 400, {"phone_number": "Rejected by Flask"}), 400, "Rejected by Flask"),
            (APIError("forbidden", "forbidden", 403), 403, "did not authorise"),
            (APIError("unauthenticated", "unauthenticated", 401), 401, "did not authorise"),
            (APIUnavailable(), 503, "It may have been saved"),
            (APIError("invalid_api_response", "invalid", 502), 502, "It may have been saved"),
            (APIError("redirect", "unexpected", 302), 502, "It may have been saved"),
        ):
            with self.subTest(code=code, message=message):
                with patch("config.views.create_support_request", side_effect=error) as create:
                    response = self.client.post(reverse("request-create"), data)
                self.assertContains(response, message, status_code=code)
                self.assertContains(response, 'value="Fictional Resident"', status_code=code)
                self.assertContains(response, "Fictional details", status_code=code)
                create.assert_called_once()

    def test_create_shows_flask_field_errors_from_http_response(self):
        self.client.force_login(self.editor)
        data = {
            "resident_name": "Fictional Resident", "phone_number": "07700 900456",
            "town_city": "Bolton", "area": "Town Centre", "category": "welfare_visit",
            "priority": "medium", "description": "",
        }
        error_body = json.dumps({
            "error": {"code": "invalid_request", "message": "Invalid", "fields": {
                "area": "Flask rejected this area."
            }}
        }).encode()
        with patch(
            "urllib.request.OpenerDirector.open",
            side_effect=HTTPError("http://127.0.0.1:5000/api/requests", 400, "Bad request", {}, BytesIO(error_body)),
        ) as transport:
            response = self.client.post(reverse("request-create"), data)
        self.assertContains(response, "Flask rejected this area.", status_code=400)
        self.assertContains(response, 'value="Town Centre"', status_code=400)
        transport.assert_called_once()

    def test_create_timeout_after_flask_commit_is_not_retried(self):
        self.client.force_login(self.editor)
        data = {
            "resident_name": "Fictional Timeout", "phone_number": "07700 900456",
            "town_city": "Bolton", "area": "Town Centre", "category": "cooling_space",
            "priority": "medium", "description": "",
        }
        calls = []

        def commit_then_timeout(outgoing, timeout):
            calls.append(outgoing)
            flask_response(self.flask, outgoing)
            raise TimeoutError("simulated lost response")

        with patch("urllib.request.OpenerDirector.open", side_effect=commit_then_timeout):
            response = self.client.post(reverse("request-create"), data)
        self.assertContains(response, "It may have been saved", status_code=503)
        self.assertContains(response, "Check the support request list", status_code=503)
        self.assertEqual(len(calls), 1)
        records = self.flask.test_client().get(
            "/api/requests", headers={"Authorization": f"Bearer {issue_request_token(self.editor)}"}
        ).get_json()["results"]
        self.assertEqual(sum(r["resident_name"] == "Fictional Timeout" for r in records), 1)

    def test_create_requires_csrf(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.editor)
        with patch("config.views.create_support_request") as create:
            response = client.post(reverse("request-create"), {})
        self.assertEqual(response.status_code, 403)
        create.assert_not_called()

    def test_create_from_filtered_paginated_list(self):
        for index in range(10):
            self.create_request_with_status(f"Fictional Resident {index}", "open")
        self.client.force_login(self.editor)
        data = {
            "resident_name": "Fictional New Resident", "phone_number": "07700 900456",
            "town_city": "Bolton", "area": "Town Centre", "category": "welfare_visit",
            "priority": "medium", "description": "Fictional new details",
        }
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            first = self.client.post("/requests/", {"q": "Bolton", "category": "welfare_visit"})
            self.assertContains(first, "Showing 1–10 of 11")
            self.assertContains(first, "New support request")
            view = first.context["view_key"]
            second = self.client.get("/requests/", {"page": 2, "view": view})
            self.assertContains(second, "Showing 11–11 of 11")
            self.assertContains(second, "New support request")
            self.assertEqual(second.context["filters"]["q"], "Bolton")
            created = self.client.post(reverse("request-create"), data)
            detail = self.client.get(created["Location"])
            self.assertContains(detail, "Fictional new details")
            refreshed = self.client.get("/requests/", {"page": 2, "view": view})
        self.assertContains(refreshed, "Showing 11–12 of 12")
        self.assertContains(refreshed, "Fictional New Resident")

    def test_details_show_description_and_london_timestamps(self):
        from backend.heatshield_api.db import get_session, transaction
        from backend.heatshield_api.models import SupportRequest

        with self.flask.app_context():
            with transaction(get_session()):
                record = get_session().get(SupportRequest, self.record["id"])
                record.description = "Fictional support details"
                record.created_at = "2026-07-25T13:41:00Z"
                record.updated_at = "2026-11-25T14:41:00Z"
        self.client.force_login(self.viewer)
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            response = self.client.get(f"/requests/{self.record['id']}/")
        self.assertContains(response, "Fictional support details")
        self.assertContains(response, "25 July 2026, 14:41")
        self.assertContains(response, "25 November 2026, 14:41")
        self.assertNotContains(response, "Active cooling-space booking")
        self.assertFalse(any(urlsplit(req.full_url).path == "/api/bookings" for req in self.requests))

    def test_details_empty_description_and_invalid_timestamp(self):
        record = {**self.record, "description": None, "created_at": "not-a-date"}
        self.client.force_login(self.viewer)
        with (
            patch("config.views.fetch_request", return_value=record),
            patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport),
        ):
            response = self.client.get(f"/requests/{record['id']}/")
        self.assertContains(response, "No description provided.")
        self.assertContains(response, "Unavailable")

    def test_pagination_preserves_private_filters_and_resets_on_new_search(self):
        for index in range(22):
            self.create_request_with_status(f"Fictional Resident {index}", "open")
        self.client.force_login(self.viewer)
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            first = self.client.post("/requests/", {"q": "Bolton", "category": "welfare_visit", "status": "open"})
            view = first.context["view_key"]
            second = self.client.get("/requests/", {"page": 2, "view": view})
            invalid = self.client.get("/requests/", {"page": "invalid", "view": view})
            beyond = self.client.get("/requests/", {"page": 999, "view": view})
            reset = self.client.post("/requests/?page=3", {"priority": "high"})
            old_page = self.client.get("/requests/", {"page": 2, "view": view})
        self.assertContains(first, "Showing 1–10 of 23")
        self.assertContains(first, f'href="?page=2&amp;view={view}"')
        self.assertNotContains(first, "?q=Bolton")
        self.assertEqual(len(second.context["requests"]), 10)
        self.assertEqual(second.context["filters"], {"q": "Bolton", "category": "welfare_visit", "status": "open"})
        self.assertContains(second, "Showing 11–20 of 23")
        self.assertEqual(invalid.context["page"].number, 1)
        self.assertEqual(beyond.context["page"].number, 3)
        self.assertEqual(reset.context["page"].number, 1)
        self.assertContains(reset, "Showing 1–1 of 1")
        self.assertContains(old_page, "Showing 11–20 of 23")
        with patch("urllib.request.OpenerDirector.open") as transport:
            response = self.client.get("/requests/?q=Casey")
        self.assertEqual(response.status_code, 400)
        transport.assert_not_called()
        expired = self.client.get("/requests/?page=2&view=unknown")
        self.assertContains(expired, "These filters have expired.", status_code=400)

    def test_pagination_empty_filtered_results(self):
        self.client.force_login(self.viewer)
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            response = self.client.post("/requests/", {"category": "cooling_space"})
        self.assertContains(response, "0 results")
        self.assertContains(response, "No support requests match these filters")


@override_settings(
    HEATSHIELD_API_JWT_SECRET="test-only-integration-secret-123456789",
    HEATSHIELD_FLASK_API_URL="http://127.0.0.1:5000",
)
class BookingInterfaceFixture(TestCase):
    """Provide isolated Django staff, Flask requests, cooling centres and transport."""

    @classmethod
    def setUpTestData(cls):
        users = get_user_model()
        booking_editors = Group.objects.create(name="HeatShield Booking Editors")
        booking_viewers = Group.objects.create(name="HeatShield Booking Viewers")
        request_viewers = Group.objects.create(name="HeatShield Request Viewers")
        request_editors = Group.objects.create(name="HeatShield Request Editors")
        cls.editor = users.objects.create_user(username="booking_editor", is_staff=True)
        cls.editor.groups.add(booking_editors, request_viewers)
        cls.request_creator = users.objects.create_user(username="request_creator", is_staff=True)
        cls.request_creator.groups.add(request_editors)
        cls.ai_booker = users.objects.create_user(username="ai_booker", is_staff=True)
        cls.ai_booker.groups.add(request_editors, booking_editors)
        cls.booking_only = users.objects.create_user(username="booking_only", is_staff=True)
        cls.booking_only.groups.add(booking_editors)
        cls.viewer = users.objects.create_user(username="booking_viewer", is_staff=True)
        cls.viewer.groups.add(booking_viewers)

    def setUp(self):
        from backend.heatshield_api import create_app
        from backend.heatshield_api.db import get_session, transaction
        from backend.heatshield_api.models import CoolingCentre

        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.flask = create_app({
            "TESTING": True,
            "DATABASE": str(Path(self.directory.name) / "bookings.sqlite3"),
            "API_JWT_SECRET": settings.HEATSHIELD_API_JWT_SECRET,
        })
        self.addCleanup(self.flask.extensions["heatshield_engine"].dispose)
        with self.flask.app_context():
            session = get_session()
            with transaction(session):
                session.add_all([
                    CoolingCentre(id=1, name="Centre A", capacity=1, is_open=True),
                    CoolingCentre(id=2, name="Centre Full", capacity=0, is_open=True),
                    CoolingCentre(id=3, name="Centre Closed", capacity=4, is_open=False),
                ])
        token = issue_request_token(self.request_creator)
        self.records = []
        for category in ("cooling_space", "cooling_space", "welfare_visit", "cooling_space"):
            result = self.flask.test_client().post(
                "/api/requests",
                headers={"Authorization": f"Bearer {token}"},
                json={"resident_name": "Casey Example", "phone_number": "07700 900123",
                      "town_city": "Bolton", "area": "Town Centre",
                      "category": category, "priority": "high"},
            )
            self.assertEqual(result.status_code, 201)
            self.records.append(result.get_json())
        resolved = self.flask.test_client().patch(
            f"/api/requests/{self.records[3]['id']}",
            headers={"Authorization": f"Bearer {token}"},
            json={"status": "resolved"},
        )
        self.assertEqual(resolved.status_code, 200)
        self.outgoing = []

    def flask_transport(self, outgoing, timeout):
        self.outgoing.append(outgoing)
        return flask_response(self.flask, outgoing)

    def add_destination_centre(self, capacity=2):
        from backend.heatshield_api.db import get_session, transaction
        from backend.heatshield_api.models import CoolingCentre

        with self.flask.app_context():
            with transaction(get_session()):
                get_session().add(CoolingCentre(
                    id=4, name="Centre Destination", capacity=capacity, is_open=True,
                ))


class BookingInterfaceIntegrationTests(BookingInterfaceFixture):
    """Exercise Django booking forms against the real Flask routes."""

    def test_dashboard_refreshes_demand_and_occupancy_from_real_flask_mutations(self):
        self.client.force_login(self.ai_booker)

        def dashboard():
            self.outgoing.clear()
            page = self.client.get("/")
            self.assertEqual(page.status_code, 200)
            grants = {"/api/reports/demand": "requests:read", "/api/reports/occupancy": "bookings:read"}
            self.assertCountEqual([urlsplit(req.full_url).path for req in self.outgoing], grants)
            for req in self.outgoing:
                claims = jwt.decode(
                    req.get_header("Authorization").removeprefix("Bearer "),
                    settings.HEATSHIELD_API_JWT_SECRET,
                    algorithms=["HS256"], issuer="heatshield-django", audience="heatshield-flask",
                )
                self.assertEqual(claims["permissions"], [grants[urlsplit(req.full_url).path]])
                self.assertNotContains(page, req.get_header("Authorization").removeprefix("Bearer "))
            self.assertContains(page, "Centre A")
            self.assertNotContains(page, "Casey Example")
            return page

        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            before = dashboard()
            self.assertEqual(before.context["request_counts"]["outstanding"], 3)
            first_centre = before.context["occupancy"]["centres"][0]
            self.assertEqual((first_centre["active_bookings"], first_centre["available_places"]), (0, 1))

            booking = self.client.post("/centres/", {"request_id": self.records[0]["id"], "centre_id": 1})
            self.assertEqual(booking.status_code, 302)
            updated = self.flask.test_client().patch(
                f"/api/requests/{self.records[2]['id']}",
                headers={"Authorization": f"Bearer {issue_request_token(self.request_creator)}"},
                json={"area": "Fictional Reed Quarter", "category": "practical_assistance", "status": "resolved"},
            )
            self.assertEqual(updated.status_code, 200)
            after = dashboard()
            self.assertContains(after, "Fictional Reed Quarter")
            self.assertEqual(after.context["request_counts"]["outstanding"], 2)
            self.assertEqual(after.context["request_counts"]["completed"], 2)
            row = next(row for row in after.context["demand"]["areas"] if row["area"] == "Fictional Reed Quarter")
            self.assertEqual((row["total"], row["outstanding"]), (1, 0))
            self.assertEqual(after.context["demand"]["age"]["sample_count"], 2)
            first_centre = after.context["occupancy"]["centres"][0]
            self.assertEqual(
                (first_centre["active_bookings"], first_centre["available_places"], first_centre["occupancy_percent"]),
                (1, 0, 100),
            )
            removed = self.flask.test_client().delete(
                f"/api/requests/{self.records[2]['id']}",
                headers={"Authorization": f"Bearer {issue_request_token(self.request_creator)}"},
            )
            self.assertEqual(removed.status_code, 204)
            final = dashboard()
            self.assertNotContains(final, "Fictional Reed Quarter")
            self.assertEqual(final.context["request_counts"]["total"], 3)

    def test_booking_details_and_occupancy_include_closed_centre(self):
        from backend.heatshield_api.db import get_session, transaction
        from backend.heatshield_api.models import CoolingCentre

        with self.flask.app_context():
            with transaction(get_session()):
                centre = get_session().get(CoolingCentre, 1)
                centre.area = "Fictional Ward"
                centre.opening_hours = "09:00-17:00"
        self.client.force_login(self.editor)
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            empty = self.client.get(f"/requests/{self.records[0]['id']}/")
        self.assertContains(empty, "No active cooling-space booking.")
        self.book_and_close_source_centre()
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            detail = self.client.get(f"/requests/{self.records[0]['id']}/")
            centres = self.client.get("/centres/")
        self.assertContains(detail, "Booking #1")
        self.assertContains(detail, "Centre A")
        self.assertContains(detail, "This booking needs reassignment.")
        self.assertContains(centres, "Area: Fictional Ward")
        self.assertContains(centres, "Opening hours: 09:00-17:00")
        self.assertContains(centres, ">Full</span>")
        self.assertContains(centres, "Active bookings: <strong>1</strong>")
        self.assertContains(centres, 'aria-label="Occupancy at Centre A" aria-valuenow="100"')
        self.assertContains(centres, "Closed")
        self.assertContains(centres, "Availability is zero because this centre is closed.")

    def test_closure_simulation_uses_one_scoped_call_then_existing_manual_form(self):
        self.add_destination_centre(capacity=2)
        self.book_and_close_source_centre()
        self.outgoing.clear()
        self.client.force_login(self.editor)
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            page = self.client.get("/centres/1/closure-impact/")
            self.assertContains(page, "Centre Destination")
            self.assertNotContains(page, "07700 900123")
            self.assertIn("no-store", page.headers["Cache-Control"])
            self.assertEqual(len(self.outgoing), 1)
            token = self.outgoing[0].get_header("Authorization").split()[1]
            claims = jwt.decode(token, settings.HEATSHIELD_API_JWT_SECRET,
                                algorithms=["HS256"], audience="heatshield-flask")
            self.assertEqual(set(claims["permissions"]), {"requests:read", "bookings:read"})
            self.assertContains(page, "/centres/#reassignment-heading")
            moved = self.client.post("/centres/", {"action": "reassign_booking", "booking_id": 1,
                                                   "new_centre_id": 4})
            self.assertRedirects(moved, "/centres/", fetch_redirect_response=False)
        self.assertTrue(any(request.full_url.endswith("/api/bookings/1/reassign") for request in self.outgoing))

    def test_booking_count_error_is_not_shown_as_zero(self):
        self.client.force_login(self.viewer)
        with (
            patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport),
            patch("config.views.fetch_active_bookings", side_effect=APIUnavailable()),
        ):
            response = self.client.get("/centres/")
        self.assertContains(response, "Active booking counts are temporarily unavailable.")
        self.assertNotContains(response, "Active bookings: <strong>0</strong>")
        self.assertNotContains(response, 'aria-label="Occupancy at Centre A"')

    def test_closed_centre_occupancy_uses_bookings_not_zero_availability(self):
        from backend.heatshield_api.db import get_session, transaction
        from backend.heatshield_api.models import CoolingCentre

        with self.flask.app_context():
            with transaction(get_session()):
                get_session().get(CoolingCentre, 1).capacity = 4
        page = self.book_and_close_source_centre()
        centre = next(item for item in page.context["centres"] if item["id"] == 1)
        self.assertEqual(centre["available_places"], 0)
        self.assertEqual(centre["active_count"], 1)
        self.assertEqual(centre["occupancy_percent"], 25)
        self.assertContains(page, 'aria-label="Occupancy at Centre A" aria-valuenow="25"')
        self.assertContains(page, "Availability is zero because this centre is closed.")

    def test_zero_capacity_has_no_occupancy_percentage(self):
        self.client.force_login(self.viewer)
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            page = self.client.get("/centres/")
        self.assertContains(page, "Occupancy unavailable at Centre Full: capacity is zero")
        self.assertNotContains(page, 'aria-label="Occupancy at Centre Full"')

    def test_occupancy_matches_dashboard_and_centre_gauge_in_decimal_comma_locale(self):
        from backend.heatshield_api.db import get_session, transaction
        from backend.heatshield_api.models import Booking, CoolingCentre

        self.viewer.groups.add(Group.objects.get(name="HeatShield Request Viewers"))
        self.client.force_login(self.viewer)
        with self.flask.app_context():
            session = get_session()
            with transaction(session):
                centre = session.get(CoolingCentre, 1)
                centre.is_open = False
                for booking_id in (1, 2):
                    session.add(Booking(
                        id=booking_id, centre_id=1, request_id=self.records[booking_id - 1]["id"],
                        status="active", needs_reassignment=True,
                        created_at="2026-01-01T12:00:00Z", updated_at="2026-01-01T12:00:00Z",
                    ))

        for active, capacity, percent, gauge, label in (
            (1, 3, 33.3, "33.3", "33,3%"),
            (2, 3, 66.7, "66.7", "66,7%"),
            (2, 2, 100, "100", "100%"),
            (2, 1, 200, "100", "200%"),
            (0, 0, None, None, None),
            (1, 0, None, None, None),
        ):
            with self.subTest(active=active, capacity=capacity):
                # Lowering capacity below existing bookings models inconsistent historical data.
                with self.flask.app_context():
                    session = get_session()
                    with transaction(session):
                        session.get(CoolingCentre, 1).capacity = capacity
                        for booking_id in (1, 2):
                            booking = session.get(Booking, booking_id)
                            booking.status = "active" if booking_id <= active else "cancelled"
                            booking.needs_reassignment = booking_id <= active
                with translation.override("de"), patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
                    home = self.client.get("/")
                    centres = self.client.get("/centres/")
                report = home.context["occupancy"]["centres"][0]
                card = centres.context["centres"][0]
                self.assertEqual((report["id"], card["id"]), (1, 1))
                self.assertEqual((report["active_bookings"], card["active_count"]), (active, active))
                self.assertEqual((report["occupancy_percent"], card["occupancy_percent"]), (percent, percent))
                row_html = home.content.decode().split('<th scope="row">Centre A</th>')[1].split('</tr>')[0]
                card_html = centres.content.decode().split('<article id="centre-1"')[1].split('</article>')[0]
                for html in (row_html, card_html):
                    self.assertEqual("Over capacity" in html, active > capacity)
                if percent is None:
                    self.assertIn("Not available", row_html)
                    self.assertIn("Occupancy unavailable at Centre A: capacity is zero", card_html)
                    self.assertNotIn('role="progressbar"', card_html)
                else:
                    self.assertIn(label, row_html)
                    self.assertIn(f"<strong>{label}</strong>", card_html)
                    self.assertIn(f'aria-valuenow="{gauge}" aria-valuemin="0" aria-valuemax="100"', card_html)
                    self.assertIn(f'aria-valuetext="{label} occupied', card_html)
                    self.assertIn(f'style="--occupancy: {gauge}%"', card_html)

    def test_booking_viewer_can_read_booking_but_error_is_not_empty_state(self):
        self.viewer.groups.add(Group.objects.get(name="HeatShield Request Viewers"))
        self.client.force_login(self.editor)
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            booked = self.client.post("/centres/", {"request_id": self.records[0]["id"], "centre_id": 1})
        self.assertEqual(booked.status_code, 302)
        self.client.force_login(self.viewer)
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            detail = self.client.get(f"/requests/{self.records[0]['id']}/")
        self.assertContains(detail, "Booking #1")
        self.assertContains(detail, "Centre A")
        with (
            patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport),
            patch("config.views.fetch_active_bookings", side_effect=APIUnavailable()),
        ):
            error = self.client.get(f"/requests/{self.records[0]['id']}/")
        self.assertContains(error, "Booking information is temporarily unavailable.")
        self.assertNotContains(error, "No active cooling-space booking.")

    def book_and_close_source_centre(self):
        self.client.force_login(self.editor)
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            booked = self.client.post(
                "/centres/",
                {"request_id": self.records[0]["id"], "centre_id": 1},
                follow=True,
            )
            self.assertContains(booked, "Booking confirmed")
            closed = self.client.post(
                "/centres/",
                {
                    "action": "close_centre",
                    "centre_id": 1,
                    "confirm_closure": "on",
                },
                follow=True,
            )
        return closed

    def current_request(self, request_id):
        response = self.flask.test_client().get(
            f"/api/requests/{request_id}",
            headers={"Authorization": f"Bearer {issue_request_token(self.ai_booker)}"},
        )
        self.assertEqual(response.status_code, 200)
        return response.get_json()

    def current_suggestion(self, request_id, suggestion_id):
        response = self.flask.test_client().get(
            f"/api/ai/suggestions/{suggestion_id}",
            headers={"Authorization": f"Bearer {issue_request_token(self.ai_booker)}"},
        )
        self.assertEqual(response.status_code, 200)
        return response.get_json()

    def booking_rows(self):
        with closing(sqlite3.connect(self.flask.config["DATABASE"])) as connection:
            return connection.execute("SELECT COUNT(*) FROM bookings").fetchone()[0]

    @override_settings(HEATSHIELD_AI_REVIEW_ENABLED=True)
    def test_approved_suggestion_books_separately_without_changing_approval(self):
        request_id = self.records[0]["id"]
        self.client.force_login(self.ai_booker)
        updated = self.flask.test_client().patch(
            f"/api/requests/{request_id}",
            headers={"Authorization": f"Bearer {issue_request_token(self.ai_booker)}"},
            json={"description": "Fictional cooling-space request for a separate booking."},
        )
        self.assertEqual(updated.status_code, 200)
        self.flask.config["AI_ADAPTER"] = StaticAdapter({
            **SAFE_AI_OUTPUT, "category": "cooling_space", "priority": "medium",
        })

        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            generated = self.client.post(
                reverse("suggestion-action", args=[request_id]),
                {"action": "generate"}, follow=True,
            )
        self.assertContains(generated, "Suggestion generated and awaiting staff review.")
        created = generated.context["ai_suggestion"]
        self.assertEqual(created["status"], "pending")

        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            approved = self.client.post(
                reverse("suggestion-action", args=[request_id]),
                {
                    "action": "approve",
                    "suggestion_id": created["id"],
                    "expected_edited_at": created["edited_at"] or "",
                    "confirm": "on",
                    "safety_confirm": "on",
                },
                follow=True,
            )
        self.assertContains(approved, "Suggestion approved")
        self.assertEqual(
            self.current_suggestion(request_id, created["id"])["status"], "approved"
        )
        approved_request = self.current_request(request_id)
        self.assertEqual(
            (approved_request["category"], approved_request["status"]),
            ("cooling_space", "open"),
        )
        self.assertEqual(self.booking_rows(), 0)

        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            full = self.client.post(
                "/centres/", {"request_id": request_id, "centre_id": 2}, follow=True,
            )
        self.assertContains(full, "No places are available at this centre.", status_code=409)
        self.assertEqual(
            self.current_suggestion(request_id, created["id"])["status"], "approved"
        )
        self.assertEqual(self.current_request(request_id), approved_request)
        self.assertEqual(self.booking_rows(), 0)

        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            closed = self.client.post(
                "/centres/", {"request_id": request_id, "centre_id": 3}, follow=True,
            )
        self.assertContains(closed, "This cooling centre is closed.", status_code=409)
        self.assertEqual(
            self.current_suggestion(request_id, created["id"])["status"], "approved"
        )
        self.assertEqual(self.current_request(request_id), approved_request)
        self.assertEqual(self.booking_rows(), 0)

        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            available = self.client.post(
                "/centres/", {"request_id": request_id, "centre_id": 1}, follow=True,
            )
        self.assertContains(available, "Booking confirmed")
        self.assertEqual(
            self.current_suggestion(request_id, created["id"])["status"], "approved"
        )
        booked_request = self.current_request(request_id)
        self.assertEqual(
            (booked_request["category"], booked_request["status"]),
            ("cooling_space", "open"),
        )
        self.assertEqual(self.booking_rows(), 1)

        self.client.force_login(self.request_creator)
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport) as transport:
            denied = self.client.post(
                "/centres/", {"request_id": request_id, "centre_id": 1}
            )
        self.assertEqual(denied.status_code, 403)
        transport.assert_not_called()
        self.assertEqual(self.booking_rows(), 1)

    def test_editor_books_and_availability_refreshes(self):
        from sqlalchemy import select
        from backend.heatshield_api.db import get_session, transaction
        from backend.heatshield_api.models import AuditLog

        self.client.force_login(self.editor)
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            page = self.client.get("/centres/")
            self.assertContains(page, "Book a cooling space")
            self.assertContains(
                page,
                "Centres that are closed or have no available places are not listed.",
            )
            self.assertContains(page, f"Request #{self.records[0]['id']}")
            self.assertNotContains(page, f"Request #{self.records[2]['id']}")
            self.assertNotContains(page, f"Request #{self.records[3]['id']}")
            response = self.client.post(
                "/centres/", {"request_id": self.records[0]["id"], "centre_id": 1},
                follow=True,
            )
        self.assertContains(response, "Booking confirmed")
        self.assertContains(response, "Available places: <strong>0</strong>")
        self.assertNotContains(response, f"Request #{self.records[0]['id']}")
        sent = next(item for item in self.outgoing if item.get_method() == "POST")
        self.assertEqual(json.loads(sent.data), {
            "request_id": self.records[0]["id"], "centre_id": 1,
        })
        claims = jwt.decode(
            sent.get_header("Authorization").removeprefix("Bearer "),
            settings.HEATSHIELD_API_JWT_SECRET,
            algorithms=["HS256"], issuer="heatshield-django", audience="heatshield-flask",
        )
        self.assertEqual(claims["permissions"], ["bookings:read", "bookings:write"])
        with self.flask.app_context():
            session = get_session()
            with transaction(session, write=False):
                event = session.scalar(select(AuditLog).where(
                    AuditLog.action == "booking.created", AuditLog.entity_id == 1,
                ))
        self.assertIsNotNone(event)
        self.assertEqual(event.staff_user_id, str(self.editor.pk))

    def test_closed_and_reassigned_centres_refresh_in_booking_interface(self):
        from backend.heatshield_api.db import get_session, transaction
        from backend.heatshield_api.models import CoolingCentre

        with self.flask.app_context():
            session = get_session()
            with transaction(session):
                session.add(CoolingCentre(
                    id=4, name="Centre Destination", capacity=2, is_open=True,
                ))
        self.client.force_login(self.editor)
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            booked = self.client.post(
                "/centres/", {"request_id": self.records[0]["id"], "centre_id": 1}
            )
        self.assertEqual(booked.status_code, 302)
        flask = self.flask.test_client()
        headers = {"Authorization": f"Bearer {issue_booking_token(self.editor)}"}
        self.assertEqual(flask.post("/api/centres/1/close", headers=headers).status_code, 200)
        reassigned = flask.post(
            "/api/bookings/1/reassign", headers=headers, json={"new_centre_id": 4}
        )
        self.assertEqual(reassigned.status_code, 200)
        self.assertEqual(reassigned.get_json()["centre_id"], 4)
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            page = self.client.get("/centres/")
        self.assertContains(page, "Centre Destination - 1 places")
        self.assertNotContains(page, "Centre A -")
        self.assertNotContains(page, f"Request #{self.records[0]['id']}")

    def test_booking_only_editor_can_submit_id_without_request_access(self):
        self.client.force_login(self.booking_only)
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            page = self.client.get("/centres/")
            self.assertContains(page, 'name="request_id"')
            self.assertNotContains(page, "Casey Example")
            response = self.client.post(
                "/centres/", {"request_id": self.records[0]["id"], "centre_id": 1},
                follow=True,
            )
        self.assertContains(response, "Booking confirmed")
        self.assertFalse(any(urlsplit(item.full_url).path == "/api/requests"
                             for item in self.outgoing))

    def test_request_navigation_requires_request_read_access(self):
        request_editor = get_user_model().objects.create_user(
            username="booking_viewer_request_editor", is_staff=True
        )
        request_editor.groups.add(
            Group.objects.get(name="HeatShield Booking Viewers"),
            Group.objects.get(name="HeatShield Request Editors"),
        )
        for user, link_count in (
            (self.booking_only, 0),
            (self.viewer, 0),
            (self.editor, 2),
            (request_editor, 2),
        ):
            with self.subTest(user=user.username):
                self.client.force_login(user)
                with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
                    page = self.client.get("/centres/")
                self.assertEqual(page.status_code, 200)
                self.assertEqual(page.content.decode().count('href="/requests/"'), link_count)
        self.client.force_login(self.booking_only)
        self.assertEqual(self.client.get("/requests/").status_code, 403)

    def test_request_navigation_permissions_on_api_errors(self):
        for user, link_count in ((self.booking_only, 0), (self.editor, 2)):
            with self.subTest(user=user.username, failure="centres"):
                self.client.force_login(user)
                with patch("urllib.request.OpenerDirector.open", side_effect=URLError("offline")):
                    page = self.client.get("/centres/")
                self.assertEqual(page.status_code, 503)
                self.assertEqual(page.content.decode().count('href="/requests/"'), link_count)

        def fail_bookings(outgoing, timeout):
            if urlsplit(outgoing.full_url).path == "/api/bookings":
                raise URLError("offline")
            return self.flask_transport(outgoing, timeout)

        self.client.force_login(self.editor)
        with patch("urllib.request.OpenerDirector.open", side_effect=fail_bookings):
            page = self.client.get("/centres/")
        self.assertEqual(page.status_code, 503)
        self.assertEqual(page.content.decode().count('href="/requests/"'), 2)

    def test_viewer_cannot_submit_and_csrf_is_required(self):
        response = self.client.post(
            "/centres/", {"request_id": self.records[0]["id"], "centre_id": 1}
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login/", response["Location"])
        self.client.force_login(self.viewer)
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            page = self.client.get("/centres/")
            self.assertNotContains(page, "Book a cooling space")
            response = self.client.post(
                "/centres/", {"request_id": self.records[0]["id"], "centre_id": 1}
            )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(any(item.get_method() == "POST" for item in self.outgoing))

        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.editor)
        with patch("urllib.request.OpenerDirector.open") as transport:
            response = csrf_client.post(
                "/centres/", {"request_id": self.records[0]["id"], "centre_id": 1}
            )
        self.assertEqual(response.status_code, 403)
        transport.assert_not_called()

    def test_flask_booking_errors_are_shown(self):
        self.client.force_login(self.editor)
        scenarios = [
            (self.records[0]["id"], 2, "No places are available"),
            (self.records[0]["id"], 3, "cooling centre is closed"),
            (self.records[2]["id"], 1, "not for cooling-space assistance"),
            (self.records[3]["id"], 1, "Only open or in-progress"),
        ]
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            for request_id, centre_id, message in scenarios:
                with self.subTest(message=message):
                    response = self.client.post(
                        "/centres/", {"request_id": request_id, "centre_id": centre_id}
                    )
                    self.assertContains(response, message, status_code=409)
            success = self.client.post(
                "/centres/", {"request_id": self.records[0]["id"], "centre_id": 1}
            )
            self.assertEqual(success.status_code, 302)
            duplicate = self.client.post(
                "/centres/", {"request_id": self.records[0]["id"], "centre_id": 1}
            )
            self.assertContains(duplicate, "already has an active booking", status_code=409)

    def test_invalid_input_and_booking_api_failure_are_reported(self):
        self.client.force_login(self.editor)
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            response = self.client.post("/centres/", {"request_id": "bad", "centre_id": 1})
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, 'aria-invalid="true"', status_code=400)
        self.assertFalse(any(item.get_method() == "POST" for item in self.outgoing))

        def fail_booking(outgoing, timeout):
            if outgoing.get_method() == "POST":
                raise URLError("private network detail")
            return self.flask_transport(outgoing, timeout)

        with patch("urllib.request.OpenerDirector.open", side_effect=fail_booking):
            response = self.client.post(
                "/centres/", {"request_id": self.records[0]["id"], "centre_id": 1}
            )
        self.assertContains(response, "could not be confirmed", status_code=503)
        self.assertNotContains(response, "private network detail", status_code=503)
        with patch("urllib.request.OpenerDirector.open", side_effect=URLError("offline")):
            response = self.client.post(
                "/centres/", {"request_id": self.records[0]["id"], "centre_id": 1}
            )
        self.assertContains(response, "could not be confirmed", status_code=503)
        self.assertContains(response, "cooling centre API is unavailable", status_code=503)

    def test_staff_can_close_centre_and_see_affected_booking(self):
        self.client.force_login(self.editor)
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            page = self.client.get("/centres/")
            self.assertContains(page, "Open")
            self.assertContains(page, "Close centre")
            self.assertContains(page, 'name="confirm_closure"')
            self.assertContains(
                page,
                "I understand closing Centre A flags active bookings for reassignment.",
            )
            booked = self.client.post(
                "/centres/",
                {"request_id": self.records[0]["id"], "centre_id": 1},
            )
            self.assertEqual(booked.status_code, 302)
            closed = self.client.post(
                "/centres/",
                {
                    "action": "close_centre",
                    "centre_id": 1,
                    "confirm_closure": "on",
                },
                follow=True,
            )

        self.assertContains(closed, "Centre closed")
        self.assertContains(closed, "Closed")
        self.assertContains(closed, "Available places: <strong>0</strong>")
        self.assertContains(closed, "Booking #1")
        self.assertContains(closed, f"Request #{self.records[0]['id']}")
        close_request = next(
            item for item in self.outgoing
            if urlsplit(item.full_url).path == "/api/centres/1/close"
        )
        self.assertEqual(close_request.get_method(), "POST")
        self.assertIsNone(close_request.data)
        reassignment_query = next(
            item for item in self.outgoing
            if urlsplit(item.full_url).path == "/api/bookings"
            and urlsplit(item.full_url).query == "needs_reassignment=true"
        )
        self.assertEqual(reassignment_query.get_method(), "GET")
        claims = jwt.decode(
            close_request.get_header("Authorization").removeprefix("Bearer "),
            settings.HEATSHIELD_API_JWT_SECRET,
            algorithms=["HS256"],
            issuer="heatshield-django",
            audience="heatshield-flask",
        )
        self.assertEqual(claims["permissions"], ["bookings:read", "bookings:write"])

    def test_centre_closure_requires_explicit_confirmation(self):
        self.client.force_login(self.editor)
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            response = self.client.post(
                "/centres/",
                {"action": "close_centre", "centre_id": 1},
            )

        self.assertContains(
            response,
            "Confirm the centre closure before continuing.",
            status_code=400,
        )
        self.assertFalse(any(
            urlsplit(item.full_url).path == "/api/centres/1/close"
            for item in self.outgoing
        ))

    def test_lost_close_response_refreshes_state_without_success_notice(self):
        self.client.force_login(self.editor)
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            booked = self.client.post(
                "/centres/",
                {"request_id": self.records[0]["id"], "centre_id": 1},
                follow=True,
            )
        self.assertContains(booked, "Booking confirmed")

        def close_then_lose_response(outgoing, timeout):
            response = self.flask_transport(outgoing, timeout)
            if urlsplit(outgoing.full_url).path == "/api/centres/1/close":
                raise URLError("response lost after the closure was applied")
            return response

        with patch(
            "urllib.request.OpenerDirector.open",
            side_effect=close_then_lose_response,
        ):
            response = self.client.post(
                "/centres/",
                {
                    "action": "close_centre",
                    "centre_id": 1,
                    "confirm_closure": "on",
                },
                follow=True,
            )

        self.assertContains(response, "closure outcome could not be confirmed")
        self.assertContains(response, "alert alert-warning alert-dismissible")
        self.assertNotContains(response, "alert alert-success alert-dismissible")
        self.assertNotContains(
            response,
            "Centre closed. Affected active bookings are ready for reassignment.",
        )
        self.assertContains(response, "Closed")
        self.assertContains(response, "Booking #1")

        headers = {"Authorization": f"Bearer {issue_booking_token(self.editor)}"}
        centre = self.flask.test_client().get("/api/centres/1", headers=headers)
        self.assertEqual(centre.status_code, 200)
        self.assertFalse(centre.get_json()["is_open"])
        bookings = self.flask.test_client().get(
            "/api/bookings?needs_reassignment=true",
            headers=headers,
        )
        self.assertEqual(bookings.status_code, 200)
        self.assertEqual([booking["id"] for booking in bookings.get_json()], [1])

    def test_staff_can_reassign_affected_booking_and_refresh_availability(self):
        self.add_destination_centre()
        closed = self.book_and_close_source_centre()
        self.assertContains(closed, "Booking #1")
        self.assertContains(closed, "Centre Destination - 2 places")

        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            response = self.client.post(
                "/centres/",
                {
                    "action": "reassign_booking",
                    "booking_id": 1,
                    "new_centre_id": 4,
                },
                follow=True,
            )

        self.assertContains(response, "Booking #1 reassigned")
        self.assertContains(response, "Centre Destination")
        self.assertContains(response, "Available places: <strong>1</strong>")
        self.assertContains(response, "No active bookings currently need reassignment.")
        reassign_request = next(
            item for item in self.outgoing
            if urlsplit(item.full_url).path == "/api/bookings/1/reassign"
        )
        self.assertEqual(reassign_request.get_method(), "POST")
        self.assertEqual(json.loads(reassign_request.data), {"new_centre_id": 4})

        headers = {"Authorization": f"Bearer {issue_booking_token(self.editor)}"}
        booking = self.flask.test_client().get("/api/bookings/1", headers=headers)
        self.assertEqual(booking.status_code, 200)
        self.assertEqual(booking.get_json()["centre_id"], 4)
        self.assertFalse(booking.get_json()["needs_reassignment"])
        affected = self.flask.test_client().get(
            "/api/bookings?needs_reassignment=true",
            headers=headers,
        )
        self.assertEqual(affected.status_code, 200)
        self.assertEqual(affected.get_json(), [])
        destination = self.flask.test_client().get("/api/centres/4", headers=headers)
        self.assertEqual(destination.status_code, 200)
        self.assertEqual(destination.get_json()["available_places"], 1)

    def test_lost_reassignment_response_refreshes_state_without_success_notice(self):
        self.add_destination_centre()
        closed = self.book_and_close_source_centre()
        self.assertContains(closed, "Booking #1")

        def reassign_then_lose_response(outgoing, timeout):
            response = self.flask_transport(outgoing, timeout)
            if urlsplit(outgoing.full_url).path == "/api/bookings/1/reassign":
                raise URLError("response lost after the reassignment was applied")
            return response

        with patch(
            "urllib.request.OpenerDirector.open",
            side_effect=reassign_then_lose_response,
        ):
            response = self.client.post(
                "/centres/",
                {
                    "action": "reassign_booking",
                    "booking_id": 1,
                    "new_centre_id": 4,
                },
                follow=True,
            )

        self.assertContains(response, "reassignment outcome could not be confirmed")
        self.assertContains(response, "alert alert-warning alert-dismissible")
        self.assertNotContains(response, "alert alert-success alert-dismissible")
        self.assertNotContains(
            response,
            "Booking #1 reassigned. Centre availability has been updated.",
        )
        self.assertContains(response, "Centre Destination - 1 places")
        self.assertContains(response, "Available places: <strong>1</strong>")
        self.assertContains(response, "No active bookings currently need reassignment.")

        headers = {"Authorization": f"Bearer {issue_booking_token(self.editor)}"}
        booking = self.flask.test_client().get("/api/bookings/1", headers=headers)
        self.assertEqual(booking.status_code, 200)
        self.assertEqual(booking.get_json()["centre_id"], 4)
        self.assertFalse(booking.get_json()["needs_reassignment"])
        affected = self.flask.test_client().get(
            "/api/bookings?needs_reassignment=true",
            headers=headers,
        )
        self.assertEqual(affected.status_code, 200)
        self.assertEqual(affected.get_json(), [])

    def test_affected_booking_load_error_is_separate_from_eligible_requests(self):
        self.client.force_login(self.editor)

        def fail_affected_bookings(outgoing, timeout):
            if urlsplit(outgoing.full_url).query == "needs_reassignment=true":
                raise URLError("offline")
            return self.flask_transport(outgoing, timeout)

        with patch(
            "urllib.request.OpenerDirector.open",
            side_effect=fail_affected_bookings,
        ):
            response = self.client.get("/centres/")

        self.assertContains(response, "Affected bookings could not be loaded.", status_code=503)
        self.assertNotContains(
            response,
            "Eligible cooling-space requests could not be loaded.",
            status_code=503,
        )
        self.assertContains(
            response,
            f"Request #{self.records[0]['id']}",
            status_code=503,
        )

    def test_eligible_request_load_error_is_separate_from_affected_bookings(self):
        self.client.force_login(self.editor)

        def fail_eligible_requests(outgoing, timeout):
            if (
                urlsplit(outgoing.full_url).path == "/api/bookings"
                and not urlsplit(outgoing.full_url).query
            ):
                raise URLError("offline")
            return self.flask_transport(outgoing, timeout)

        with patch(
            "urllib.request.OpenerDirector.open",
            side_effect=fail_eligible_requests,
        ):
            response = self.client.get("/centres/")

        self.assertContains(
            response,
            "Eligible cooling-space requests could not be loaded.",
            status_code=503,
        )
        self.assertNotContains(
            response,
            "Affected bookings could not be loaded.",
            status_code=503,
        )
        self.assertContains(
            response,
            "No active bookings currently need reassignment.",
            status_code=503,
        )

    def test_reassignment_capacity_conflict_preserves_booking_and_shows_error(self):
        self.add_destination_centre(capacity=1)
        self.book_and_close_source_centre()

        def fill_destination_before_reassignment(outgoing, timeout):
            if urlsplit(outgoing.full_url).path == "/api/bookings/1/reassign":
                filled = self.flask.test_client().post(
                    "/api/bookings",
                    headers={"Authorization": f"Bearer {issue_booking_token(self.editor)}"},
                    json={"request_id": self.records[1]["id"], "centre_id": 4},
                )
                self.assertEqual(filled.status_code, 201)
            return self.flask_transport(outgoing, timeout)

        with patch(
            "urllib.request.OpenerDirector.open",
            side_effect=fill_destination_before_reassignment,
        ):
            response = self.client.post(
                "/centres/",
                {
                    "action": "reassign_booking",
                    "booking_id": 1,
                    "new_centre_id": 4,
                },
            )

        self.assertContains(response, "No places are available at the selected centre.", status_code=409)
        self.assertNotContains(response, "Booking #1 reassigned", status_code=409)
        self.assertContains(response, "Available places: <strong>0</strong>", status_code=409)
        booking = self.flask.test_client().get(
            "/api/bookings/1",
            headers={"Authorization": f"Bearer {issue_booking_token(self.editor)}"},
        )
        self.assertEqual(booking.status_code, 200)
        self.assertEqual(booking.get_json()["centre_id"], 1)
        self.assertTrue(booking.get_json()["needs_reassignment"])

    def test_reassignment_closed_destination_conflict_is_not_success(self):
        self.add_destination_centre()
        self.book_and_close_source_centre()

        def close_destination_before_reassignment(outgoing, timeout):
            if urlsplit(outgoing.full_url).path == "/api/bookings/1/reassign":
                closed = self.flask.test_client().post(
                    "/api/centres/4/close",
                    headers={"Authorization": f"Bearer {issue_booking_token(self.editor)}"},
                )
                self.assertEqual(closed.status_code, 200)
            return self.flask_transport(outgoing, timeout)

        with patch(
            "urllib.request.OpenerDirector.open",
            side_effect=close_destination_before_reassignment,
        ):
            response = self.client.post(
                "/centres/",
                {
                    "action": "reassign_booking",
                    "booking_id": 1,
                    "new_centre_id": 4,
                },
            )

        self.assertContains(response, "The selected centre is closed.", status_code=409)
        self.assertNotContains(response, "Booking #1 reassigned", status_code=409)
        self.assertContains(response, "Closed", status_code=409)
        booking = self.flask.test_client().get(
            "/api/bookings/1",
            headers={"Authorization": f"Bearer {issue_booking_token(self.editor)}"},
        )
        self.assertEqual(booking.get_json()["centre_id"], 1)
        self.assertTrue(booking.get_json()["needs_reassignment"])

    def test_stale_reassignment_selection_returns_visible_error(self):
        self.client.force_login(self.editor)
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            response = self.client.post(
                "/centres/",
                {
                    "action": "reassign_booking",
                    "booking_id": 999,
                    "new_centre_id": 1,
                },
            )

        self.assertEqual(response.status_code, 400)
        self.assertContains(
            response,
            "The booking or destination may no longer be available. "
            "Refresh and choose from the current options.",
            status_code=400,
        )
        self.assertFalse(any(
            urlsplit(item.full_url).path == "/api/bookings/999/reassign"
            for item in self.outgoing
        ))

    def test_reassignment_rejects_invalid_selection_and_viewer_cannot_manage(self):
        closed = self.book_and_close_source_centre()
        self.assertContains(closed, "Booking #1")

        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            invalid = self.client.post(
                "/centres/",
                {
                    "action": "reassign_booking",
                    "booking_id": 1,
                    "new_centre_id": 999,
                },
            )
        self.assertContains(
            invalid,
            "This centre may be closed, full or no longer available. "
            "Refresh to see the current destinations.",
            status_code=400,
        )
        self.assertFalse(any(
            urlsplit(item.full_url).path == "/api/bookings/1/reassign"
            for item in self.outgoing
        ))

        self.client.force_login(self.viewer)
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            page = self.client.get("/centres/")
            self.assertContains(page, "Booking #1")
            self.assertNotContains(page, "Close centre")
            self.assertNotContains(page, "Reassign booking")
            before_posts = sum(item.get_method() == "POST" for item in self.outgoing)
            denied = self.client.post(
                "/centres/",
                {"action": "close_centre", "centre_id": 1},
            )
        self.assertEqual(denied.status_code, 403)
        self.assertEqual(
            sum(item.get_method() == "POST" for item in self.outgoing), before_posts
        )
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.editor)
        with patch("urllib.request.OpenerDirector.open") as transport:
            csrf_rejected = csrf_client.post(
                "/centres/",
                {"action": "close_centre", "centre_id": 1},
            )
        self.assertEqual(csrf_rejected.status_code, 403)
        transport.assert_not_called()

    def test_api_rejects_out_of_range_id_and_malformed_centre_data_is_safe(self):
        self.client.force_login(self.editor)
        with patch("urllib.request.OpenerDirector.open", side_effect=self.flask_transport):
            response = self.client.post(
                "/centres/", {"request_id": self.records[0]["id"], "centre_id": 0}
            )
        self.assertContains(response, "Choose valid request and centre IDs.", status_code=400)
        self.assertTrue(any(item.get_method() == "POST" for item in self.outgoing))

        with patch(
            "urllib.request.OpenerDirector.open",
            return_value=BytesIO(b'[{"name":"incomplete"}]'),
        ):
            response = self.client.get("/centres/")
        self.assertContains(
            response, "The cooling centre API is unavailable.", status_code=503
        )

    def test_booking_authentication_failure_is_reported(self):
        self.client.force_login(self.editor)

        def reject_booking(outgoing, timeout):
            if outgoing.get_method() == "POST":
                raise HTTPError(
                    outgoing.full_url, 401, "Unauthorized", {},
                    BytesIO(b'{"error":{"code":"unauthenticated","message":"Invalid token."}}'),
                )
            return self.flask_transport(outgoing, timeout)

        with patch("urllib.request.OpenerDirector.open", side_effect=reject_booking):
            response = self.client.post(
                "/centres/", {"request_id": self.records[0]["id"], "centre_id": 1}
            )
        self.assertContains(response, "Booking authentication failed", status_code=401)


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
            side_effect=[
                BytesIO(json.dumps(sample_centres).encode("utf-8")),
                BytesIO(b"[]"),
                BytesIO(b"[]"),
            ],
        ) as mocked_api:

            response = self.client.get(reverse("centres"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Cooling Centre A")
        self.assertContains(response, "Available places: <strong>8</strong>")

        # Inspect the token sent by Django to Flask.
        api_request = mocked_api.call_args_list[0].args[0]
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
            side_effect=[BytesIO(b"[]"), BytesIO(b"[]"), BytesIO(b"[]")],
        ) as mocked_api:

            response = self.client.get(reverse("centres"))

        self.assertEqual(response.status_code, 200)

        api_request = mocked_api.call_args_list[0].args[0]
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
        self.assertEqual(len(calls), 3)
        self.assertEqual(
            [urlsplit(call[0].full_url).path for call in calls],
            ["/api/centres", "/api/bookings", "/api/bookings"],
        )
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


class RequestTransportPolicyTests(SimpleTestCase):
    def setUp(self):
        self.user = object()
        token_patch = patch("config.api.issue_request_token", return_value="fictional-token")
        self.issue_token = token_patch.start()
        self.addCleanup(token_patch.stop)

    @override_settings(HEATSHIELD_FLASK_API_URL="http://remote.example")
    def test_unsafe_destination_is_rejected_before_token_is_issued(self):
        with patch("urllib.request.OpenerDirector.open") as transport:
            with self.assertRaises(APIUnavailable):
                request_json(self.user, "/api/requests")
        self.issue_token.assert_not_called()
        transport.assert_not_called()

    @override_settings(HEATSHIELD_FLASK_API_URL="https://api.example")
    def test_redirect_is_not_followed(self):
        with (
            patch("urllib.request.getproxies", return_value={}),
            synthetic_transport(302, "https://other.example/elsewhere") as calls,
        ):
            with self.assertRaises(APIError):
                request_json(self.user, "/api/requests")
        self.assertEqual(len(calls), 1)

    @override_settings(HEATSHIELD_FLASK_API_URL="http://127.0.0.1:5000")
    def test_loopback_bypasses_environment_proxy(self):
        with (
            patch.dict(os.environ, {"http_proxy": "http://proxy.example:8080",
                                    "no_proxy": ""}),
            patch("urllib.request.proxy_bypass", return_value=False),
            synthetic_transport() as calls,
        ):
            self.assertEqual(request_json(self.user, "/api/requests"), [])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0].host, "127.0.0.1:5000")
        self.assertEqual(calls[0][0].selector, "/api/requests")

    @override_settings(HEATSHIELD_FLASK_API_URL="https://api.example")
    def test_booking_redirect_does_not_forward_token(self):
        with (
            patch("config.api.issue_booking_token", return_value="fictional-booking-token"),
            patch("urllib.request.getproxies", return_value={}),
            synthetic_transport(307, "https://other.example/elsewhere") as calls,
        ):
            with self.assertRaises(APIError):
                create_booking(self.user, 1, 2)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0].get_method(), "POST")
