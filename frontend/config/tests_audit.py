"""Audit access, transport validation, private responses and read-only presentation."""

from io import BytesIO
import logging
from secrets import token_hex
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from urllib.response import addinfourl

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied
from django.test import Client, TestCase, override_settings
from django.urls import reverse
import jwt

from .api import APIError
from .api_tokens import (
    AUDIT_VIEWERS_GROUP,
    REQUEST_EDITORS_GROUP,
    issue_api_token,
    issue_audit_token,
    issue_booking_token,
    issue_request_token,
)


EVENT = {
    "id": 34,
    "action": "request.status_changed",
    "entity_type": "support_request",
    "entity_id": 17,
    "staff_user_id": "81",
    "created_at": "2026-06-30T19:01:23.001000Z",
}
DETAIL = {
    **EVENT,
    "states_complete": True,
    "before": {"status": "available", "fields": {"status": "open"}},
    "after": {"status": "available", "fields": {"status": "in_progress"}},
}


def page(events=(), page=1, size=25, total=0):
    return {
        "events": list(events),
        "pagination": {"page": page, "page_size": size, "total": total},
    }


def claims(token):
    return jwt.decode(
        token,
        settings.HEATSHIELD_API_JWT_SECRET,
        algorithms=["HS256"],
        issuer="heatshield-django",
        audience="heatshield-flask",
    )


@override_settings(HEATSHIELD_API_JWT_SECRET=token_hex(32))
class AuditViewerTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user(
            "synthetic-audit-viewer", is_staff=True
        )
        cls.group = Group.objects.create(name=AUDIT_VIEWERS_GROUP)
        cls.user.groups.add(cls.group)
        cls.listing = reverse("audit-list")
        cls.detail = reverse("audit-detail", args=[EVENT["id"]])

    def setUp(self):
        self.client.force_login(self.user)

    def test_scoped_grants_rechecked_after_group_changes(self):
        self.assertEqual(
            claims(issue_api_token(self.user))["permissions"], ["audit:read"]
        )
        with self.assertRaises(PermissionDenied):
            issue_booking_token(self.user)
        self.user.groups.add(Group.objects.create(name=REQUEST_EDITORS_GROUP))
        granted = claims(issue_audit_token(self.user))
        self.assertEqual(granted["sub"], str(self.user.pk))
        self.assertEqual(granted["exp"] - granted["iat"], 300)
        self.assertEqual(granted["permissions"], ["audit:read"])
        self.assertEqual(
            claims(issue_request_token(self.user))["permissions"],
            ["requests:read", "requests:write"],
        )
        self.user.groups.remove(self.group)
        with self.assertRaises(PermissionDenied):
            issue_audit_token(self.user)

    @patch("config.audit_api.request_json")
    def test_login_and_explicit_staff_membership_protect_both_urls(self, transport):
        self.client.logout()
        for path in (self.listing, self.detail):
            response = self.client.get(path, {"unknown": "synthetic-private"})
            self.assertEqual(response.status_code, 302)
            self.assertEqual(response["Location"], reverse("login"))
            self.assertIn("no-store", response["Cache-Control"])
        for name, flags, group, status in (
            ("inactive", {"is_active": False, "is_staff": True}, self.group, 302),
            ("nonstaff", {"is_staff": False}, self.group, 302),
            ("staff", {"is_staff": True}, None, 403),
            ("superuser", {"is_staff": True, "is_superuser": True}, None, 403),
            (
                "operator",
                {"is_staff": True},
                Group.objects.create(name=REQUEST_EDITORS_GROUP),
                403,
            ),
        ):
            with self.subTest(name=name):
                user = get_user_model().objects.create_user(name, **flags)
                if group:
                    user.groups.add(group)
                self.client.force_login(user)
                for path in (self.listing, self.detail):
                    response = self.client.get(path, {"page": "-1"})
                    self.assertEqual(response.status_code, status)
                    self.assertIn("no-store", response["Cache-Control"])
                with self.assertRaises(PermissionDenied):
                    issue_audit_token(user)
        transport.assert_not_called()

    @patch("config.audit_api.request_json", return_value=page())
    def test_audit_only_landing_navigation_and_empty_state(self, transport):
        self.assertRedirects(
            self.client.get(reverse("home")),
            self.listing,
            fetch_redirect_response=False,
        )
        response = self.client.get(self.listing)
        self.assertContains(response, f'href="{self.listing}" aria-current="page"')
        self.assertContains(response, "No recorded events match")
        self.assertNotContains(response, "Support requests</a>")
        self.assertNotContains(response, "Dashboard</a>")
        self.assertNotContains(response, "Cooling centres</a>")
        self.user.groups.add(Group.objects.create(name=REQUEST_EDITORS_GROUP))
        mixed = self.client.get(self.listing)
        for link in ("Dashboard", "Cooling centres", "Support requests", "Audit Trail"):
            self.assertContains(mixed, f"{link}</a>")
        self.user.groups.clear()
        home = self.client.get(reverse("home"))
        self.assertNotContains(home, f'href="{self.listing}"', status_code=403)
        self.assertEqual(transport.call_count, 2)

    @patch("config.audit_api.request_json")
    def test_legacy_events_without_public_ids_remain_visible(self, transport):
        legacy = {**EVENT, "id": None}
        transport.return_value = page([EVENT, legacy, legacy], total=3)
        response = self.client.get(self.listing)
        self.assertContains(response, "Showing 1–3 of 3")
        self.assertContains(response, '<th scope="row">Unavailable</th>', count=2)
        self.assertContains(response, "Inspection unavailable", count=2)
        self.assertContains(response, f'href="{self.detail}"', count=1)
        self.assertNotContains(response, "/audit/None/")

    @patch("config.audit_api.request_json")
    def test_every_requested_filter_must_match_the_returned_event(self, transport):
        for query, changed in (
            ({"action": "request.updated"}, {}),
            ({"entity_type": "booking"}, {}),
            ({"entity_id": "18"}, {}),
            ({"staff_user_id": "82"}, {}),
            ({"start_date": "2026-07-01"}, {}),
            ({"end_date": "2026-06-29"}, {}),
            ({"start_date": "2026-06-01"}, {"created_at": None}),
            ({"end_date": "9999-12-31"}, {"created_at": None}),
        ):
            with self.subTest(query=query):
                transport.return_value = page([{**EVENT, **changed}], total=1)
                response = self.client.get(self.listing, query)
                self.assertContains(response, "could not be verified", status_code=502)

    @patch("config.audit_api.request_json")
    def test_one_mismatch_discards_the_whole_combined_filter_result(self, transport):
        query = {
            "action": EVENT["action"],
            "entity_type": EVENT["entity_type"],
            "entity_id": "17",
            "staff_user_id": "81",
            "start_date": "2026-06-30",
            "end_date": "2026-06-30",
        }
        last = {**EVENT, "created_at": "2026-06-30T23:59:59.999999Z"}
        first = {**EVENT, "id": 33, "created_at": "2026-06-30T00:00:00.000000Z"}
        transport.return_value = page([last, first], total=2)
        self.assertContains(self.client.get(self.listing, query), "Showing 1–2 of 2")
        for mismatch in ({"entity_id": None}, {"staff_user_id": "82"}):
            with self.subTest(mismatch=mismatch):
                transport.return_value = page([last, {**first, **mismatch}], total=2)
                response = self.client.get(self.listing, query)
                self.assertContains(response, "could not be verified", status_code=502)
                self.assertNotContains(response, "Inspect event", status_code=502)
                self.assertNotContains(response, "Showing 1", status_code=502)

    @patch("config.audit_api.request_json")
    def test_rejects_observably_incorrect_event_order(self, transport):
        instant = EVENT["created_at"]
        later = "2026-06-30T19:01:23.001001Z"
        for ordering in (
            [(instant, 5), (later, 4)],
            [(instant, 4), (instant, 5)],
            [(None, 5), (instant, None)],
            [(instant, 4), (instant, None), (instant, 5)],
            [(None, 4), (None, 5)],
        ):
            with self.subTest(ordering=ordering):
                events = [
                    {**EVENT, "id": pk, "created_at": time} for time, pk in ordering
                ]
                transport.return_value = page(events, total=len(events))
                response = self.client.get(self.listing)
                self.assertContains(response, "could not be verified", status_code=502)
        events = [
            {**EVENT, "id": pk, "created_at": time}
            for time, pk in [
                (later, None),
                (instant, 5),
                (instant, 3),
                (instant, None),
                (None, 8),
                (None, None),
            ]
        ]
        transport.return_value = page(events, total=len(events))
        self.assertContains(self.client.get(self.listing), "Showing 1–6 of 6")

    @patch("config.audit_api.request_json")
    def test_filter_pagination_and_detail_round_trip(self, transport):
        query = {
            "action": EVENT["action"],
            "entity_type": EVENT["entity_type"],
            "entity_id": "17",
            "staff_user_id": "81",
            "page_size": "1",
            "start_date": "2026-06-01",
            "end_date": "2026-06-30",
        }
        transport.return_value = page([EVENT], size=1, total=2)
        response = self.client.get(self.listing, query)
        self.assertContains(response, "Support request status changed")
        self.assertContains(response, "2026-06-30 19:01:23.001 UTC")
        self.assertContains(response, 'value="2026-06-30"')
        self.assertContains(response, "Showing 1–1 of 2")
        self.assertEqual(
            transport.call_args.kwargs["params"],
            {**query, "page": 1, "page_size": 1, "entity_id": 17},
        )
        self.assertIs(transport.call_args.kwargs["token_issuer"], issue_audit_token)
        next_url = response.context["next_url"]
        self.assertEqual(
            parse_qs(urlsplit(next_url).query),
            {k: [v] for k, v in {**query, "page": "2"}.items()},
        )
        transport.return_value = page([EVENT], page=2, size=1, total=2)
        second = self.client.get(next_url)
        self.assertNotContains(second, "Next page")
        detail_url = second.context["events"][0]["url"]
        transport.return_value = DETAIL
        detail = self.client.get(detail_url)
        self.assertContains(detail, "In progress")
        self.assertContains(detail, "Changed")
        self.assertContains(detail, f'href="{self.listing}" aria-current="page"')
        self.assertEqual(urlsplit(detail.context["back_url"]).path, self.listing)
        self.assertEqual(
            parse_qs(urlsplit(detail.context["back_url"]).query),
            parse_qs(urlsplit(next_url).query),
        )
        self.assertNotIn("params", transport.call_args.kwargs)
        for private in (
            "before_json",
            "csrf_exempt",
            "Bearer ",
            "Edit event",
            "Delete event",
        ):
            self.assertNotContains(detail, private)

    @patch("config.audit_api.request_json")
    def test_state_messages_preserve_missing_partial_redacted_and_unchanged(
        self, transport
    ):
        event = {**EVENT, "action": "suggestion.edited", "entity_type": "ai_suggestion"}
        status = {"status": "pending"}
        for before, after, expected in (
            (
                {"status": "missing", "fields": {}},
                {"status": "redacted", "fields": {}},
                ("No before-state was recorded", "after-state was withheld"),
            ),
            (
                {"status": "partial", "fields": status},
                {"status": "available", "fields": status},
                ("Some before-state fields were withheld", "Unchanged"),
            ),
        ):
            transport.return_value = {
                **event,
                "before": before,
                "after": after,
                "states_complete": False,
            }
            response = self.client.get(self.detail)
            for message in expected:
                self.assertContains(response, message)

    @patch("config.audit_api.request_json")
    def test_incomplete_history_shows_approved_values_and_explains_the_gap(
        self, transport
    ):
        transport.return_value = {
            **EVENT,
            "action": "booking.created",
            "entity_type": "booking",
            "states_complete": False,
            "before": {"status": "missing", "fields": {}},
            "after": {"status": "available", "fields": {"request_id": 273}},
        }
        response = self.client.get(self.detail)
        self.assertContains(response, "could not be confirmed as complete")
        self.assertContains(response, "Request ID")
        self.assertContains(response, "273")
        self.assertContains(response, "No before-state was recorded")
        transport.return_value = DETAIL
        self.assertNotContains(
            self.client.get(self.detail), "could not be confirmed as complete"
        )

    @patch("config.audit_api.request_json")
    def test_invalid_filters_and_identifiers_never_reach_flask_or_reflect_input(
        self, transport
    ):
        marker = "<script>synthetic-private</script>"
        for query in (
            {"action": marker},
            {"staff_user_id": marker},
            {"page": ["1", "2"]},
            {"unknown": marker},
            {"entity_id": "0"},
            {"start_date": "2026-02-30"},
            {"start_date": "2026-02-02", "end_date": "2026-02-01"},
        ):
            for path in (self.listing, self.detail):
                response = self.client.get(path, query)
                self.assertNotContains(response, "synthetic-private", status_code=400)
                self.assertIn("no-store", response["Cache-Control"])
        for bad_id in ("0", "-1", "x", "9" * 100):
            response = self.client.get(reverse("audit-detail", args=[bad_id]))
            self.assertContains(response, "Audit event not found", status_code=404)
        transport.assert_not_called()

    def test_audit_log_records_hide_paths_filters_and_request_objects(self):
        with self.assertLogs("django.server", level="INFO") as access:
            server = logging.getLogger("django.server")
            for line in (
                "GET /audit/synthetic-private/?action=synthetic-private HTTP/1.1",
                "GET    //audit/?action=synthetic-private HTTP/1.1",
                "GET /centres/ HTTP/1.1",
            ):
                server.info(
                    '"%s" %s %s', line, "200", "123", extra={"status_code": 200}
                )
        self.assertNotIn("synthetic-private", " ".join(access.output))
        self.assertIn("GET /centres/ HTTP/1.1", access.output[-1])
        with self.assertLogs("django.request", level="WARNING") as errors:
            response = self.client.get(
                "/audit/synthetic-private/", {"page": "synthetic-private"}
            )
        self.assertEqual(response.status_code, 400)
        self.assertNotIn("synthetic-private", " ".join(errors.output))
        self.assertIsNone(getattr(errors.records[0], "request", None))

    @patch("config.audit_api.request_json")
    def test_malformed_responses_never_appear_successful_or_empty(self, transport):
        private = "<script>synthetic-private</script>"
        for payload in (
            [],
            {},
            {**page(), "private": private},
            page(total=True),
            page(size=99),
            page(page=2),
            page(total=1),
            page([{}], total=1),
            page([{**EVENT, "staff_user_id": private}], total=1),
            page([EVENT, EVENT], total=2),
        ):
            transport.return_value = payload
            response = self.client.get(self.listing)
            self.assertContains(response, "could not be verified", status_code=502)
            self.assertNotContains(response, "No recorded events", status_code=502)
            self.assertNotContains(response, "synthetic-private", status_code=502)
        for payload in (
            EVENT,
            {**DETAIL, "id": 3},
            {
                **DETAIL,
                "before": {"status": "available", "fields": {"status": private}},
            },
        ):
            transport.return_value = payload
            response = self.client.get(self.detail)
            self.assertNotContains(response, "synthetic-private", status_code=502)
            self.assertIn("no-store", response["Cache-Control"])

    @patch("config.audit_api.request_json")
    def test_rejected_requests_hide_error_bodies(self, transport):
        for upstream, expected in (
            (400, 400),
            (401, 401),
            (403, 403),
            (404, 404),
            (500, 502),
            (503, 503),
        ):
            transport.side_effect = APIError(
                "synthetic-private", "synthetic-private", upstream
            )
            response = self.client.get(self.detail)
            self.assertNotContains(response, "synthetic-private", status_code=expected)
            self.assertIn("no-store", response["Cache-Control"])

    @patch("urllib.request.OpenerDirector.open")
    def test_timeout_and_invalid_json_are_private_failures(self, transport):
        transport.side_effect = TimeoutError("synthetic-private")
        failed = self.client.get(self.listing)
        self.assertContains(failed, "temporarily unavailable", status_code=503)
        self.assertNotContains(failed, "synthetic-private", status_code=503)
        transport.side_effect = None
        transport.return_value = addinfourl(BytesIO(b"synthetic-private"), {}, "", 200)
        response = self.client.get(self.detail)
        self.assertContains(response, "could not be verified", status_code=502)
        self.assertEqual(response["Referrer-Policy"], "no-referrer")

    @patch("config.audit_api.request_json", return_value=page(page=3, size=1, total=1))
    def test_beyond_last_page_offers_recovery(self, transport):
        response = self.client.get(self.listing, {"page": 3, "page_size": 1})
        self.assertContains(response, "Last available page")
        self.assertEqual(
            parse_qs(urlsplit(response.context["previous_url"]).query)["page"], ["1"]
        )

    @patch("config.audit_api.request_json")
    def test_unsupported_methods_and_pre_view_errors_are_never_cached(self, transport):
        for response in (
            self.client.delete(self.detail),
            Client(enforce_csrf_checks=True).post(self.listing),
            self.client.get("/audit/invalid/path/"),
            self.client.get("/audit"),
        ):
            self.assertIn(response.status_code, {301, 403, 404, 405})
            self.assertIn("no-store", response["Cache-Control"])
            self.assertEqual(response["Referrer-Policy"], "no-referrer")
        transport.assert_not_called()
