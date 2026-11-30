from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.messages import get_messages
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from .api import APIError, APIUnavailable, RequestNotFound
from .api_tokens import (
    AUDIT_VIEWERS_GROUP,
    REQUEST_EDITORS_GROUP,
    REQUEST_VIEWERS_GROUP,
)


@override_settings(HEATSHIELD_AI_REVIEW_ENABLED=False)
class DuplicateReviewInterfaceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model()
        cls.editor = users.objects.create_user(
            username="duplicate-editor", is_staff=True
        )
        cls.editor.groups.add(Group.objects.create(name=REQUEST_EDITORS_GROUP))
        cls.reader = users.objects.create_user(
            username="duplicate-reader", is_staff=True
        )
        cls.reader.groups.add(Group.objects.create(name=REQUEST_VIEWERS_GROUP))
        cls.auditor = users.objects.create_user(username="audit-only", is_staff=True)
        cls.auditor.groups.add(Group.objects.create(name=AUDIT_VIEWERS_GROUP))

    def setUp(self):
        self.client.force_login(self.editor)
        self.detail = reverse("request-detail", args=[5])
        self.action = reverse("duplicate-review-action", args=[5])
        self.source = {
            "id": 5,
            "resident_name": "Fictional resident",
            "phone_number": "07700900123",
            "town_city": "Fictional town",
            "area": "Ward",
            "category": "welfare_visit",
            "status": "open",
            "priority": "high",
            "description": "Source description",
            "created_at": "2026-06-01T10:00:00Z",
            "updated_at": "revision 5:α",
        }
        self.detail_read = self.enterContext(
            patch("config.views.fetch_request", return_value=self.source)
        )
        self.candidates = self.enterContext(
            patch(
                "config.duplicate_review.fetch_duplicate_candidates",
                return_value={
                    "request_id": 5,
                    "request_updated_at": self.source["updated_at"],
                    "candidates": [{"id": 14, "updated_at": "  version:14  "}],
                },
            )
        )
        self.history = self.enterContext(
            patch(
                "config.duplicate_review.fetch_duplicate_reviews",
                return_value={
                    "request_id": 5,
                    "request_updated_at": self.source["updated_at"],
                    "reviews": [],
                },
            )
        )
        self.candidate = self.enterContext(
            patch(
                "config.duplicate_review.fetch_duplicate_candidate",
                return_value={
                    "id": 14,
                    "updated_at": "  version:14  ",
                    "category": "welfare_visit",
                    "status": "in_progress",
                    "town_city": "<Town>",
                    "created_at": "2026-05-30T09:00:00Z",
                },
            )
        )
        self.submit = self.enterContext(
            patch("config.duplicate_review.submit_duplicate_review")
        )
        self.data = {
            "candidate_request_id": "14",
            "decision": "accepted",
            "expected_request_updated_at": self.source["updated_at"],
            "expected_candidate_updated_at": "  version:14  ",
            "confirm": "on",
        }

    def test_page_shows_candidate_and_criteria_using_existing_detail(self):
        response = self.client.get(self.detail)
        for text in (
            "Possible Duplicate Requests",
            "Request information",
            "Source description",
            "Accept Match",
            "Reject Match",
            "resident name",
            "telephone number",
            "town or city",
            "category",
            "In progress",
            "Welfare visit",
            "30 May 2026",
            "&lt;Town&gt;",
            'value="  version:14  "',
            f'href="{reverse("request-detail", args=[14])}"',
        ):
            self.assertContains(response, text)
        self.assertNotContains(response, "<Town>")
        self.assertIn("no-store", response["Cache-Control"])
        self.candidate.assert_called_once_with(self.editor, 14)

    def test_no_candidates_or_history(self):
        self.candidates.return_value["candidates"] = []
        response = self.client.get(self.detail)
        self.assertContains(response, "No possible duplicates")
        self.assertContains(response, "No duplicate decisions")
        self.assertNotContains(response, "Accept Match")
        self.candidate.assert_not_called()

    def test_only_the_requested_page_of_candidates_is_hydrated(self):
        self.candidates.return_value["candidates"] = [
            {"id": i, "updated_at": f"version{i}"} for i in range(20, 34)
        ]
        self.candidate.side_effect = lambda user, i: {
            **self.candidate.return_value,
            "id": i,
            "updated_at": f"version{i}",
        }
        page = self.client.get(self.detail)
        self.assertContains(page, "Page 1 of 2")
        self.assertContains(page, "Next matches")
        self.assertEqual(
            [call.args[1] for call in self.candidate.call_args_list],
            list(range(20, 30)),
        )
        self.candidate.reset_mock()
        page = self.client.get(self.detail, {"duplicate_page": 2})
        self.assertContains(page, "Page 2 of 2")
        self.assertContains(page, "Previous matches")
        self.assertEqual(
            [call.args[1] for call in self.candidate.call_args_list],
            list(range(30, 34)),
        )

    def test_history_is_authoritative_for_currentness_and_a_concurrent_decision(self):
        historical = {
            "id": 1,
            "request_id_low": 2,
            "request_id_high": 5,
            "version_low": "old",
            "version_high": "older",
            "decision": "rejected",
            "staff_user_id": "28",
            "created_at": "2026-06-01 12:00:00",
            "is_current": False,
        }
        current = {
            **historical,
            "id": 2,
            "request_id_low": 5,
            "request_id_high": 14,
            "version_low": self.source["updated_at"],
            "version_high": "  version:14  ",
            "decision": "accepted",
            "staff_user_id": "36",
            "is_current": True,
        }
        self.history.return_value["reviews"] = [historical, current]
        page = self.client.get(self.detail)
        self.assertNotContains(page, "Accept Match")
        for text in (
            'href="/requests/2/"',
            'href="/requests/14/"',
            "Staff ID 28",
            "Staff ID 36",
            "1 June 2026, 13:00",
            "Rejected",
            "Accepted",
            "Historical",
            "Current",
        ):
            self.assertContains(page, text)
        self.assertNotContains(page, "older")

    def test_reader_can_read_but_cannot_submit_and_auditor_cannot_read(self):
        self.client.force_login(self.reader)
        response = self.client.get(self.detail)
        self.assertContains(response, "&lt;Town&gt;")
        self.assertNotContains(response, "Accept Match")
        self.assertNotContains(response, "Reject Match")
        for user in (self.reader, self.auditor):
            self.client.force_login(user)
            rejection = self.client.post(self.action, self.data)
            self.assertEqual(rejection.status_code, 403)
            self.assertIn("no-store", rejection["Cache-Control"])
        self.assertEqual(self.client.get(self.detail).status_code, 403)
        self.candidates.assert_called_once()
        self.history.assert_called_once()
        self.submit.assert_not_called()

    def test_staff_login_post_and_csrf_are_required(self):
        secured = Client(enforce_csrf_checks=True)
        secured.force_login(self.editor)
        self.assertEqual(secured.get(self.action).status_code, 405)
        response = secured.post(self.action, self.data)
        self.assertEqual(response.status_code, 403)
        self.assertIn("no-store", response["Cache-Control"])
        self.client.logout()
        self.assertEqual(self.client.post(self.action, self.data).status_code, 302)
        for username, active, staff in (
            ("former", False, True),
            ("ordinary", True, False),
        ):
            account = get_user_model().objects.create_user(
                username=username, is_active=active, is_staff=staff
            )
            account.groups.add(Group.objects.get(name=REQUEST_EDITORS_GROUP))
            self.client.force_login(account)
            self.assertEqual(self.client.post(self.action, self.data).status_code, 302)
        self.submit.assert_not_called()

    def test_invalid_action_path_ids_receive_private_errors_without_upstream_requests(
        self,
    ):
        for source in ("0", "9223372036854775808", "-1", "bad"):
            path = f"/requests/{source}/duplicate-reviews/"
            response = self.client.post(path, self.data)
            self.assertEqual(response.status_code, 404)
            self.assertIn("no-store", response["Cache-Control"])
            self.assertEqual(response["Referrer-Policy"], "no-referrer")
        self.submit.assert_not_called()

    def test_hidden_or_changed_candidate_never_exposes_its_details_or_controls(self):
        for reason in ("changed", "deleted", "failure"):
            with self.subTest(reason=reason):
                self.candidate.side_effect = {
                    "changed": None,
                    "deleted": RequestNotFound(),
                    "failure": APIUnavailable("internal"),
                }[reason]
                self.candidate.return_value["updated_at"] = "later revision"
                page = self.client.get(self.detail)
                self.assertNotContains(page, "Accept Match")
                self.assertNotContains(page, "&lt;Town&gt;")
                self.assertNotContains(page, reverse("request-detail", args=[14]))
                self.assertNotContains(page, "internal")
                self.assertContains(page, "Refresh")

    def test_mismatched_source_versions_block_review(self):
        for endpoint in (self.candidates, self.history):
            with self.subTest(endpoint=endpoint):
                endpoint.return_value["request_updated_at"] = "updated"
                response = self.client.get(self.detail)
                self.assertContains(response, "changed")
                self.assertNotContains(response, "Accept Match")
                self.assertNotContains(response, "&lt;Town&gt;")
                endpoint.return_value["request_updated_at"] = self.source["updated_at"]

    def test_out_of_range_local_times_cannot_break_the_details_page(self):
        self.source["created_at"] = "0001-01-01T00:00:00+23:59"
        self.candidate.return_value["created_at"] = "0001-01-01T00:00:00Z"
        page = self.client.get(self.detail)
        self.assertContains(page, "Unavailable")
        self.assertContains(page, "Some candidates changed or could not be retrieved")
        self.assertNotContains(page, "Accept Match")

    def test_unavailable_panel_is_distinct_from_empty_results(self):
        for endpoint in (self.candidates, self.history):
            with self.subTest(endpoint=endpoint):
                endpoint.side_effect = APIUnavailable("sensitive upstream error")
                page = self.client.get(self.detail)
                self.assertContains(page, "Refresh")
                self.assertNotContains(page, "Accept Match")
                self.assertNotContains(page, "sensitive upstream error")
                self.assertNotContains(page, "No possible duplicates")
                endpoint.side_effect = None

    def test_late_source_deletion_or_access_denial_discards_the_initial_record(self):
        for endpoint in (self.candidates, self.history):
            for error in (
                RequestNotFound(),
                APIError("unauthenticated", "sensitive upstream error", 401),
                APIError("forbidden", "sensitive upstream error", 403),
            ):
                with self.subTest(endpoint=endpoint, error=error):
                    endpoint.side_effect = error
                    page = self.client.get(self.detail)
                    self.assertEqual(page.status_code, error.status)
                    self.assertIn("no-store", page["Cache-Control"])
                    for private in (
                        "Fictional resident",
                        "Accept Match",
                        "&lt;Town&gt;",
                        "sensitive upstream error",
                        "Save status",
                    ):
                        self.assertNotContains(page, private, status_code=error.status)
                    endpoint.side_effect = None

    def test_unconfirmed_malformed_ambiguous_and_unexpected_input_cannot_write(self):
        for changes in (
            {"decision": "yes"},
            {"confirm": "false"},
            {"confirm": "yes"},
            {"candidate_request_id": "5"},
            {"candidate_request_id": "1.0"},
            {"candidate_request_id": "0"},
            {"candidate_request_id": "9" * 25},
            {"expected_request_updated_at": " "},
            {"expected_candidate_updated_at": ""},
            {"decision": ["accepted", "rejected"]},
            {"next": "https://other.invalid"},
        ):
            with self.subTest(changes=changes):
                self.client.post(self.action, {**self.data, **changes})
        for key in self.data:
            self.client.post(
                self.action, {k: v for k, v in self.data.items() if k != key}
            )
        self.submit.assert_not_called()

    def test_accepted_rejected_and_replay_keep_versions_exact(self):
        for decision, created, message in (
            ("accepted", True, "Match accepted."),
            ("rejected", True, "Match rejected."),
            ("accepted", False, "This decision was already recorded."),
        ):
            with self.subTest(decision=decision, created=created):
                self.submit.return_value = created
                response = self.client.post(
                    self.action, {**self.data, "decision": decision}
                )
                self.assertEqual(response.url, self.detail + "#duplicate-requests")
                self.assertIn(
                    message, [str(m) for m in get_messages(response.wsgi_request)]
                )
                self.submit.assert_called_once_with(
                    self.editor,
                    5,
                    {
                        "candidate_request_id": 14,
                        "decision": decision,
                        "expected_request_updated_at": "revision 5:α",
                        "expected_candidate_updated_at": "  version:14  ",
                    },
                )
                self.submit.reset_mock()
        self.candidates.assert_not_called()
        self.detail_read.assert_not_called()

    def test_conflicts_missing_records_and_uncertain_outcomes(self):
        for status, code, expected in (
            (409, "stale_review", "A request changed"),
            (
                409,
                "duplicate_review_conflict",
                "A different decision was already recorded",
            ),
            (409, "not_duplicate_candidate", "no longer a possible match"),
            (404, "request_not_found", "no longer available"),
            (503, "api_unavailable", "The decision may have been recorded"),
            (502, "invalid_api_response", "The decision may have been recorded"),
        ):
            with self.subTest(code=code):
                self.submit.side_effect = APIError(
                    code, "private upstream error", status
                )
                page = self.client.post(self.action, self.data, follow=True)
                self.assertContains(page, expected)
                self.assertNotContains(page, "private upstream error")
                self.assertNotContains(page, "Match accepted.")
                self.submit.assert_called_once()
                self.candidates.assert_called_once()
                self.history.assert_called_once()
                for mock in (self.submit, self.candidates, self.history):
                    mock.reset_mock()
