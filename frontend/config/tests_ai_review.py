import json
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError

import jwt
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.messages import get_messages
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from . import ai_review_api
from .api import APIError, APIUnavailable


RECORD = {
    "id": 1, "resident_name": "Fictional Resident", "phone_number": "07700 900123",
    "town_city": "Bolton", "area": "Example Ward", "category": "cooling_space",
    "status": "open", "priority": "medium", "description": "Fictional details",
    "created_at": "2026-11-25T14:41:00Z", "updated_at": "2026-11-25T14:41:00Z",
}
SUGGESTION = {
    "id": 12, "request_id": 1, "status": "pending", "source": "test_fixture",
    "summary": "Fictional summary", "category": "cooling_space", "priority": "high",
    "reason": "Fictional reason", "support_option": "Check the resident's needs",
    "missing_information": ["Exact location"], "created_at": "2026-11-25T14:41:00Z",
    "reviewed_by": None, "reviewed_at": None, "booking_id": None,
    "staff_values": None, "edited_by": None, "edited_at": None,
}
CENTRES = [{"id": 2, "name": "Fictional centre", "is_open": True, "available_places": 1}]


@override_settings(HEATSHIELD_AI_REVIEW_ENABLED=True)
class AIReviewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model()
        request_editors = Group.objects.create(name="HeatShield Request Editors")
        request_viewers = Group.objects.create(name="HeatShield Request Viewers")
        booking_editors = Group.objects.create(name="HeatShield Booking Editors")
        cls.editor = users.objects.create_user(username="ai-editor", is_staff=True)
        cls.editor.groups.add(request_editors)
        cls.both = users.objects.create_user(username="ai-booker", is_staff=True)
        cls.both.groups.add(request_editors, booking_editors)
        cls.viewer = users.objects.create_user(username="ai-viewer", is_staff=True)
        cls.viewer.groups.add(request_viewers)

    def setUp(self):
        self.client.force_login(self.editor)
        self.detail = reverse("request-detail", args=[1])
        self.action = reverse("suggestion-action", args=[1])
        self.record_patch = patch("config.views.fetch_request", return_value=RECORD.copy())
        self.record_patch.start()
        self.addCleanup(self.record_patch.stop)
        self.action_record_patch = patch("config.ai_review.fetch_request", return_value=RECORD.copy())
        self.action_record_patch.start()
        self.addCleanup(self.action_record_patch.stop)

    def test_suggestion_fields_sources_and_nullable_values(self):
        for source, label in (("test_fixture", "Team-written test fixture"),
                              ("recorded_ai_output", "Recorded AI output")):
            suggestion = {**SUGGESTION, "category": None, "priority": None, "source": source}
            with self.subTest(source=source), patch(
                "config.ai_review.fetch_suggestions", return_value=[suggestion]
            ):
                response = self.client.get(self.detail)
            for text in ("Fictional summary", "Fictional reason", "Check the resident&#x27;s needs",
                         "Exact location", "25 November 2026, 14:41", label):
                self.assertContains(response, text)
            self.assertContains(response, "Not assessed")
            self.assertContains(response, "Approve suggestion")

    def test_viewer_sees_read_only_suggestion_and_cannot_post(self):
        self.client.force_login(self.viewer)
        with patch("config.ai_review.fetch_suggestions", return_value=[SUGGESTION]):
            page = self.client.get(self.detail)
        self.assertContains(page, "Fictional summary")
        self.assertNotContains(page, "Approve suggestion")
        self.assertNotContains(page, "Save edits")
        with patch("config.ai_review.generate_suggestion") as generate:
            self.assertEqual(self.client.post(self.action, {"action": "generate"}).status_code, 403)
            generate.assert_not_called()
        self.client.logout()
        self.assertEqual(self.client.post(self.action, {"action": "generate"}).status_code, 302)

    @override_settings(HEATSHIELD_AI_REVIEW_ENABLED=False)
    def test_disabled_feature_never_calls_ai_api(self):
        with patch("config.ai_review.fetch_suggestions") as pending:
            response = self.client.get(self.detail)
            self.assertContains(response, "AI review is not available")
            self.assertEqual(self.client.post(self.action, {"action": "generate"}).status_code, 403)
            pending.assert_not_called()

    def test_generate_and_duplicate_pending(self):
        with patch("config.ai_review.fetch_pending_suggestion", return_value=None), patch(
            "config.ai_review.generate_suggestion", return_value=SUGGESTION
        ) as generate:
            response = self.client.post(self.action, {"action": "generate"})
        self.assertEqual(response["Location"], self.detail + "?suggestion=12")
        generate.assert_called_once()
        with patch("config.ai_review.fetch_pending_suggestion", return_value=SUGGESTION), patch(
            "config.ai_review.generate_suggestion"
        ) as generate:
            response = self.client.post(self.action, {"action": "generate"})
        self.assertEqual(response["Location"], self.detail + "?suggestion=12")
        generate.assert_not_called()

    def test_duplicate_conflict_retrieves_existing_by_id(self):
        error = APIError("suggestion_already_pending", "Conflict", 409)
        with patch("config.ai_review.fetch_pending_suggestion", side_effect=[None, SUGGESTION]), patch(
            "config.ai_review.generate_suggestion", side_effect=error
        ), patch("config.ai_review.fetch_suggestion", return_value=SUGGESTION) as fetch:
            response = self.client.post(self.action, {"action": "generate"})
        self.assertEqual(response["Location"], self.detail + "?suggestion=12")
        self.assertEqual(fetch.call_args.args[1:], (1, 12))

    def test_missing_description_blocks_generation(self):
        with patch("config.ai_review.fetch_request", return_value={**RECORD, "description": None}), patch(
            "config.ai_review.generate_suggestion"
        ) as generate:
            response = self.client.post(self.action, {"action": "generate"}, follow=True)
        self.assertContains(response, "A request description is required")
        generate.assert_not_called()

    def test_edit_requires_assessed_values_and_saves_explicit_fields(self):
        with patch("config.ai_review.fetch_suggestion", return_value=SUGGESTION), patch(
            "config.ai_review.edit_suggestion"
        ) as edit:
            self.client.post(self.action, {
                "action": "edit", "suggestion_id": 12, "category": "", "priority": "",
                "support_option": "Clarify",
            })
            edit.assert_not_called()
            self.client.post(self.action, {
                "action": "edit", "suggestion_id": 12, "category": "welfare_visit",
                "priority": "urgent", "support_option": "Check needs",
            })
        self.assertEqual(edit.call_args.args[1:], (1, 12, {
            "category": "welfare_visit", "priority": "urgent", "support_option": "Check needs",
        }))

    def test_approval_requires_confirmation_and_assessed_fields(self):
        with patch("config.ai_review.fetch_suggestion", return_value={**SUGGESTION, "priority": None}), patch(
            "config.ai_review.decide_suggestion"
        ) as decide:
            self.client.post(self.action, {"action": "approve", "suggestion_id": 12, "confirm": "on"})
            decide.assert_not_called()
        with patch("config.ai_review.fetch_suggestion", return_value=SUGGESTION), patch(
            "config.ai_review.decide_suggestion"
        ) as decide:
            self.client.post(self.action, {"action": "approve", "suggestion_id": 12})
            decide.assert_not_called()
            self.client.post(self.action, {"action": "approve", "suggestion_id": 12, "confirm": "on"})
        self.assertEqual(decide.call_args.args[1:], (1, 12, "approve", {}))

    def test_staff_amendments_determine_approval_and_booking_category(self):
        self.client.force_login(self.both)
        payload = {"action": "approve", "suggestion_id": 12, "confirm": "on", "centre_id": 2}
        amended = {
            **SUGGESTION, "category": "welfare_visit", "priority": None,
            "staff_values": {"category": "cooling_space", "priority": "urgent"},
            "edited_by": "7", "edited_at": "2026-11-25T14:50:00Z",
        }
        with patch("config.ai_review.fetch_suggestion", return_value=amended), patch(
            "config.ai_review.get_cooling_centres", return_value=CENTRES
        ), patch("config.ai_review.decide_suggestion") as decide:
            self.client.post(self.action, payload)
            decide.assert_called_once()
        amended["staff_values"] = {"category": "welfare_visit", "priority": "urgent"}
        with patch("config.ai_review.fetch_suggestion", return_value=amended), patch(
            "config.ai_review.decide_suggestion"
        ) as decide:
            self.client.post(self.action, payload)
            decide.assert_not_called()
        amended["staff_values"] = {"category": "cooling_space", "priority": None}
        with patch("config.ai_review.fetch_suggestion", return_value=amended), patch(
            "config.ai_review.decide_suggestion"
        ) as decide:
            self.client.post(self.action, {**payload, "centre_id": ""})
            decide.assert_not_called()

    def test_history_shows_original_amendments_and_review_metadata(self):
        self.client.force_login(self.viewer)
        pending = {**SUGGESTION, "category": None, "staff_values": {"category": "welfare_visit"},
                   "edited_by": "Editor One", "edited_at": "2026-11-25T15:00:00Z"}
        rejected = {
            **SUGGESTION, "id": 11, "status": "rejected", "summary": "Original history summary",
            "category": "cooling_space", "priority": "low",
            "staff_values": {"category": "welfare_visit", "priority": "urgent",
                             "support_option": "Amended history option"},
            "edited_by": "Editor Two", "edited_at": "2026-11-25T14:45:00Z",
            "reviewed_by": "Reviewer One", "reviewed_at": "2026-11-25T15:20:00Z",
            "rejection_reason": "Different need",
        }
        with patch("config.ai_review_api.request_json", return_value=[pending, rejected]) as api:
            page = self.client.get(self.detail)
        self.assertEqual(api.call_args.kwargs["params"], {"request_id": 1})
        for text in ("Review history", "Suggestion #12: Pending", "Suggestion #11: Rejected",
                     "Original history summary", "Amended history option", "Editor Two",
                     "Reviewer One", "25 November 2026, 15:20", "Different need",
                     "Original suggestion", "Staff amendments", "Effective values for approval"):
            self.assertContains(page, text)
        self.assertLess(page.content.index(b"Suggestion #12: Pending"),
                        page.content.index(b"Suggestion #11: Rejected"))
        self.assertNotContains(page, "Approve suggestion")
        self.assertContains(page, "Not assessed")
        self.assertContains(page, "Welfare visit")
        self.assertEqual(page.context["ai_display"]["effective_priority"], "High")

    def test_effective_values_prefill_editor_and_select_booking_controls(self):
        self.client.force_login(self.both)
        suggestion = {**SUGGESTION, "category": "welfare_visit", "priority": None,
                      "staff_values": {"category": "cooling_space", "priority": "urgent",
                                       "support_option": "Amended option"},
                      "edited_by": "Editor One", "edited_at": "2026-11-25T14:50:00Z"}
        with patch("config.ai_review.fetch_suggestions", return_value=[suggestion]), patch(
            "config.views.fetch_active_bookings", return_value=[]
        ), patch("config.ai_review.get_cooling_centres", return_value=CENTRES):
            page = self.client.get(self.detail)
        self.assertEqual(page.context["ai_edit_form"].initial, {
            "category": "cooling_space", "priority": "urgent", "support_option": "Amended option",
        })
        self.assertEqual(page.context["ai_display"]["category"], "Welfare visit")
        self.assertEqual(page.context["ai_display"]["priority"], "Not assessed")
        self.assertEqual(page.context["ai_display"]["effective_category"], "Cooling space")
        self.assertEqual(page.context["ai_display"]["effective_priority"], "Urgent")
        self.assertContains(page, "Fictional centre")

    def test_booking_permission_and_availability_are_enforced(self):
        payload = {"action": "approve", "suggestion_id": 12, "confirm": "on", "centre_id": 2}
        with patch("config.ai_review.fetch_suggestion", return_value=SUGGESTION), patch(
            "config.ai_review.decide_suggestion"
        ) as decide:
            self.assertEqual(self.client.post(self.action, payload).status_code, 403)
            decide.assert_not_called()
            self.client.force_login(self.both)
            with patch("config.ai_review.get_cooling_centres", return_value=CENTRES):
                self.client.post(self.action, payload)
            self.assertEqual(decide.call_args.args[1:], (1, 12, "approve", {"centre_id": 2}))
            decide.reset_mock()
            for centre in ({**CENTRES[0], "is_open": False}, {**CENTRES[0], "available_places": 0}):
                with patch("config.ai_review.get_cooling_centres", return_value=[centre]):
                    self.client.post(self.action, payload)
                decide.assert_not_called()

    def test_reject_reason_validation_and_reviewed_read_only(self):
        with patch("config.ai_review.fetch_suggestion", return_value=SUGGESTION), patch(
            "config.ai_review.decide_suggestion"
        ) as decide:
            for reason in ("", " " * 4, "x" * 501):
                self.client.post(self.action, {"action": "reject", "suggestion_id": 12, "reason": reason})
            decide.assert_not_called()
            self.client.post(self.action, {"action": "reject", "suggestion_id": 12, "reason": "Different need"})
            self.assertEqual(decide.call_args.args[1:], (1, 12, "reject", {"reason": "Different need"}))
        reviewed = {**SUGGESTION, "status": "rejected", "reviewed_by": "7",
                    "reviewed_at": "2026-11-25T15:00:00Z", "rejection_reason": "Different need"}
        with patch("config.ai_review.fetch_suggestions", return_value=[reviewed]), patch(
            "config.ai_review.fetch_suggestion", return_value=reviewed
        ):
            response = self.client.get(self.detail, {"suggestion": 12})
        self.assertContains(response, "Different need")
        self.assertContains(response, "Rejected")
        self.assertNotContains(response, "Approve suggestion")

    def test_reviewed_booking_id_requires_booking_read_permission(self):
        self.client.force_login(self.viewer)
        reviewed = {**SUGGESTION, "status": "approved", "booking_id": 81}
        with patch("config.ai_review.fetch_suggestions", return_value=[reviewed]), patch(
            "config.ai_review.fetch_suggestion", return_value=reviewed
        ), patch("config.views.fetch_active_bookings", return_value=[]):
            page = self.client.get(self.detail, {"suggestion": 12})
            self.assertContains(page, "Approved")
            self.assertNotContains(page, "#81")
            self.viewer.groups.add(Group.objects.get(name="HeatShield Booking Editors"))
            page = self.client.get(self.detail, {"suggestion": 12})
            self.assertContains(page, "#81")

    def test_conflicts_and_uncertain_outcomes_do_not_repeat_writes(self):
        payload = {"action": "approve", "suggestion_id": 12, "confirm": "on"}
        for code in ("centre_full", "centre_closed"):
            with self.subTest(code=code), patch("config.ai_review.fetch_suggestion", return_value=SUGGESTION), patch(
                "config.ai_review.decide_suggestion", side_effect=APIError(code, "conflict", 409)
            ) as decide:
                response = self.client.post(self.action, payload)
                self.assertEqual(decide.call_count, 1)
                self.assertIn("suggestion remains pending", " ".join(
                    str(message) for message in get_messages(response.wsgi_request)
                ))
        with patch("config.ai_review.fetch_suggestion", return_value=SUGGESTION), patch(
            "config.ai_review.decide_suggestion", side_effect=APIUnavailable()
        ) as decide:
            self.client.post(self.action, payload)
            self.client.post(self.action, payload)
            self.assertEqual(decide.call_count, 1)
        with patch("config.ai_review.fetch_suggestions", side_effect=APIUnavailable()):
            page = self.client.get(self.detail)
        self.assertContains(page, "AI review information is unavailable")
        self.assertIn("1", self.client.session["ai_uncertain"])
        with patch("config.ai_review.fetch_suggestions", return_value=[SUGGESTION]), patch(
            "config.ai_review.fetch_suggestion", return_value=SUGGESTION
        ):
            page = self.client.get(self.detail)
        self.assertContains(page, "latest available review state has been retrieved")
        self.assertNotIn("1", self.client.session["ai_uncertain"])

    @override_settings(
        HEATSHIELD_API_JWT_SECRET="test-only-ai-review-secret-at-least-32",
        HEATSHIELD_FLASK_API_URL="http://127.0.0.1:5000",
    )
    def test_successful_write_followed_by_failed_confirmation_is_uncertain(self):
        edits = {"category": "welfare_visit", "priority": "urgent", "support_option": "Amended"}
        cases = {
            "approve": ({"confirm": "on"}, {}),
            "reject": ({"reason": "Different need"}, {}),
            "edit": (edits, {**SUGGESTION, "staff_values": edits,
                             "edited_by": 7, "edited_at": "2026-11-25T14:50:00Z"}),
        }
        for action, (fields, write_response) in cases.items():
            for failure in ("404", "503", "timeout"):
                with self.subTest(action=action, failure=failure):
                    self.client = Client()
                    self.client.force_login(self.editor)
                    if failure == "timeout":
                        error = TimeoutError("confirmation timed out")
                    else:
                        error = HTTPError(
                            "http://127.0.0.1:5000/api/ai/suggestions/12",
                            int(failure), "confirmation failed", {},
                            BytesIO(b'{"error":{"code":"suggestion_not_found"}}'),
                        )
                    payload = {"action": action, "suggestion_id": 12, **fields}
                    with patch("config.ai_review.fetch_suggestion", return_value=SUGGESTION), patch(
                        "urllib.request.OpenerDirector.open",
                        side_effect=[BytesIO(json.dumps(write_response).encode()), error],
                    ) as transport:
                        response = self.client.post(self.action, payload)
                        messages_text = " ".join(
                            str(message) for message in get_messages(response.wsgi_request)
                        )
                        self.assertIn("accepted", messages_text)
                        self.assertIn("could not be confirmed", messages_text)
                        self.assertIn("request and booking", messages_text)
                        self.assertNotIn("no longer exists", messages_text)
                        self.assertEqual(self.client.session["ai_uncertain"]["1"], 12)
                        self.client.post(self.action, payload)
                        self.assertEqual(transport.call_count, 2)

    def test_suggestion_from_other_request_or_no_longer_pending_is_not_modified(self):
        reviewed = {**SUGGESTION, "status": "approved"}
        with patch("config.ai_review.fetch_suggestion", return_value=reviewed), patch(
            "config.ai_review.decide_suggestion"
        ) as decide:
            response = self.client.post(self.action, {
                "action": "approve", "suggestion_id": 12, "confirm": "on",
            })
        self.assertEqual(response["Location"], self.detail + "?suggestion=12")
        decide.assert_not_called()
        with patch("config.ai_review.fetch_suggestion", side_effect=APIError("invalid_api_response", "invalid", 502)), patch(
            "config.ai_review.decide_suggestion"
        ) as decide:
            self.client.post(self.action, {"action": "approve", "suggestion_id": 13, "confirm": "on"})
        decide.assert_not_called()

    def test_csrf_and_manual_status_remain_independent(self):
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.editor)
        self.assertEqual(csrf.post(self.action, {"action": "generate"}).status_code, 403)
        with patch("config.ai_review.fetch_suggestions", side_effect=APIUnavailable()), patch(
            "config.views.update_request_status", return_value={**RECORD, "status": "in_progress"}
        ) as update:
            response = self.client.post(self.detail, {"status": "in_progress"})
        self.assertEqual(response.status_code, 302)
        update.assert_called_once()

    def test_invalid_suggestion_identifier_is_rejected(self):
        long_id = "9" * 5000
        with patch("config.ai_review.fetch_suggestion") as fetch:
            response = self.client.post(self.action, {
                "action": "approve", "suggestion_id": long_id, "confirm": "on",
            })
            self.assertEqual(response.status_code, 302)
            page = self.client.get(self.detail, {"suggestion": long_id})
            self.assertContains(page, "Invalid suggestion identifier.")
            fetch.assert_not_called()


class AIReviewClientTests(TestCase):
    def test_shapes_and_cross_request_ids_are_checked(self):
        with patch("config.ai_review_api.request_json", return_value={"results": [SUGGESTION]}) as request:
            self.assertEqual(ai_review_api.fetch_suggestions(None, 1)[0]["id"], 12)
            self.assertEqual(request.call_args.kwargs["params"], {"request_id": 1})
        for response in ([{**SUGGESTION, "request_id": 2}], [SUGGESTION, SUGGESTION],
                         [{**SUGGESTION, "source": "invented"}],
                         [{**SUGGESTION, "created_at": "not a timestamp"}], {"unexpected": []}):
            with self.subTest(response=response), patch("config.ai_review_api.request_json", return_value=response):
                with self.assertRaises(APIError):
                    ai_review_api.fetch_suggestions(None, 1)

    def test_history_and_staff_value_validation(self):
        reviewed = {**SUGGESTION, "id": 11, "status": "approved",
                    "staff_values": {"priority": "urgent"},
                    "edited_by": 7, "edited_at": "2026-11-25T14:50:00Z"}
        with patch("config.ai_review_api.request_json", return_value=[SUGGESTION, reviewed]):
            self.assertEqual(ai_review_api.fetch_pending_suggestion(None, 1), SUGGESTION)
            self.assertEqual(ai_review_api.fetch_suggestions(None, 1)[1], reviewed)
        invalid = [
            {**reviewed, "staff_values": []},
            {**reviewed, "staff_values": {"priority": "unknown"}},
            {**reviewed, "edited_at": "invalid"},
            {key: value for key, value in reviewed.items() if key != "category"},
        ]
        for item in invalid:
            with self.subTest(item=item), patch("config.ai_review_api.request_json", return_value=[item]):
                with self.assertRaises(APIError):
                    ai_review_api.fetch_suggestions(None, 1)

    def test_patch_returns_original_and_separate_staff_amendments(self):
        values = {"category": "welfare_visit", "priority": "urgent", "support_option": "Amended"}
        updated = {**SUGGESTION, "staff_values": values, "edited_by": 7,
                   "edited_at": "2026-11-25T14:50:00Z"}
        with patch("config.ai_review_api.request_json", side_effect=[updated, updated]) as request:
            result = ai_review_api.edit_suggestion(None, 1, 12, values)
        self.assertEqual(result["category"], "cooling_space")
        self.assertEqual(result["priority"], "high")
        self.assertEqual(result["staff_values"], values)
        self.assertEqual(request.call_args_list[0].kwargs["payload"], values)

    def test_edit_does_not_claim_success_for_unconfirmed_amendments(self):
        values = {"category": "welfare_visit", "priority": "urgent", "support_option": "Amended"}
        updated = {**SUGGESTION, "staff_values": values, "edited_by": 7,
                   "edited_at": "2026-11-25T14:50:00Z"}
        with patch("config.ai_review_api.request_json", side_effect=[updated, SUGGESTION]) as request:
            with self.assertRaises(ai_review_api.WriteConfirmationError):
                ai_review_api.edit_suggestion(None, 1, 12, values)
        self.assertEqual(request.call_count, 2)

    def test_approval_requires_authoritative_approved_state(self):
        with patch("config.ai_review_api.request_json", side_effect=[{}, SUGGESTION]) as request:
            with self.assertRaises(APIError):
                ai_review_api.decide_suggestion(None, 1, 12, "approve", {})
            self.assertEqual(request.call_count, 2)
        approved = {**SUGGESTION, "status": "approved", "reviewed_by": "7",
                    "reviewed_at": "2026-11-25T15:00:00Z", "booking_id": 8}
        with patch("config.ai_review_api.request_json", side_effect=[{}, approved]) as request:
            result = ai_review_api.decide_suggestion(None, 1, 12, "approve", {"centre_id": 2})
        self.assertEqual(result["booking_id"], 8)
        self.assertEqual(request.call_args_list[0].kwargs["token_issuer"], ai_review_api.issue_api_token)
        with patch("config.ai_review_api.request_json", side_effect=[{}, {**approved, "booking_id": None}]):
            with self.assertRaises(APIError):
                ai_review_api.decide_suggestion(None, 1, 12, "approve", {"centre_id": 2})

    @override_settings(HEATSHIELD_API_JWT_SECRET="test-only-ai-review-secret-at-least-32")
    def test_booking_approval_sends_both_scoped_permissions(self):
        user = get_user_model().objects.create_user(username="ai-token-editor", is_staff=True)
        user.groups.add(
            Group.objects.create(name="HeatShield Request Editors"),
            Group.objects.create(name="HeatShield Booking Editors"),
        )
        approved = {**SUGGESTION, "status": "approved", "reviewed_by": str(user.pk),
                    "reviewed_at": "2026-11-25T15:00:00Z", "booking_id": 8}
        responses = [BytesIO(b"{}"), BytesIO(json.dumps(approved).encode())]
        with patch("urllib.request.OpenerDirector.open", side_effect=responses) as transport:
            ai_review_api.decide_suggestion(user, 1, 12, "approve", {"centre_id": 2})
        token = transport.call_args_list[0].args[0].get_header("Authorization").removeprefix("Bearer ")
        claims = jwt.decode(token, "test-only-ai-review-secret-at-least-32", algorithms=["HS256"],
                            issuer="heatshield-django", audience="heatshield-flask")
        self.assertEqual(set(claims["permissions"]), {
            "requests:read", "requests:write", "bookings:read", "bookings:write",
        })
        self.assertEqual(json.loads(transport.call_args_list[0].args[0].data), {"centre_id": 2})
