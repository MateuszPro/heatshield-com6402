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
from .forms import CLEAR_STAFF_VALUE


RECORD = {
    "id": 1, "resident_name": "Fictional Resident", "phone_number": "07700 900123",
    "town_city": "Bolton", "area": "Example Ward", "category": "cooling_space",
    "status": "open", "priority": "medium", "description": "Fictional details",
    "created_at": "2026-11-25T14:41:00Z", "updated_at": "2026-11-25T14:41:00Z",
}
EDITED_AT = "2026-11-25T14:50:00Z"
STAFF_VALUES = {
    "category": "cooling_space", "priority": "urgent",
    "support_option": "Staff to phone the resident first.",
}


def suggestion(**overrides):
    value = {
        "id": 12, "request_id": 1, "status": "pending", "source": "test_fixture",
        "summary": "Fictional summary", "category": "cooling_space", "priority": "high",
        "reason": "Fictional reason", "support_option": "Check the resident's needs",
        "missing_information": ["Exact location"], "created_at": "2026-11-25T14:41:00Z",
        "created_by": "7", "reviewed_by": None, "reviewed_at": None,
        "staff_values": None, "edited_by": None, "edited_at": None,
        "request_updated_at": RECORD["updated_at"], "safety_flags": [],
    }
    value.update(overrides)
    return value


def payload(action, **extra):
    value = {
        "action": action,
        "suggestion_id": 12,
        "expected_edited_at": extra.pop("version", "") or "",
    }
    value.update(extra)
    return value


def messages_text(response):
    return " ".join(str(message) for message in get_messages(response.wsgi_request))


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
        self.enterContext(patch("config.views.duplicate_context", return_value={}))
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
                              ("recorded_ai_output", "AI model output")):
            item = suggestion(category=None, priority=None, source=source)
            with self.subTest(source=source), patch(
                "config.ai_review.fetch_suggestions", return_value=[item]
            ):
                response = self.client.get(self.detail)
            for text in ("Fictional summary", "Fictional reason", "Check the resident&#x27;s needs",
                         "Exact location", "25 November 2026, 14:41", label):
                self.assertContains(response, text)
            self.assertContains(response, "Not assessed")
            self.assertContains(response, "Approve suggestion")
            self.assertContains(response, "[email removed]")

    def test_safety_flags_and_required_review_are_visible(self):
        item = suggestion(
            safety_flags=["medical_advice", "approval_claim"],
            summary="Take two tablets and it has already been approved.",
        )
        with patch("config.ai_review.fetch_suggestions", return_value=[item]):
            page = self.client.get(self.detail)
        self.assertContains(page, "Medical or treatment advice")
        self.assertContains(page, "Claims the request was already approved or booked")
        self.assertContains(page, "A staff-entered support option and an explicit confirmation")
        self.assertContains(page, "I confirm approval will apply Cooling space and High")
        self.assertEqual(page.context["ai_approve_form"].fields["safety_confirm"].label,
                         "I confirm approval will apply Cooling space and High.")

    def test_emergency_instruction_flag_is_accepted_from_flask_and_labelled(self):
        item = suggestion(
            safety_flags=["emergency_instruction"],
            support_option="Ensure 999/emergency services are contacted immediately.",
        )
        with patch("config.ai_review_api.request_json", return_value={
            "count": 1, "results": [item],
        }):
            page = self.client.get(self.detail)
        self.assertContains(
            page, "Tells staff to contact emergency services (escalation here is simulated)"
        )
        self.assertContains(page, "A staff-entered support option and an explicit confirmation")
        self.assertContains(page, "Approve suggestion")

    def test_flagged_review_markup_is_labelled_and_responsive(self):
        item = suggestion(safety_flags=["medical_advice", "approval_claim"])
        with patch("config.ai_review.fetch_suggestions", return_value=[item]):
            page = self.client.get(self.detail)
        self.assertContains(page, 'aria-labelledby="ai-review-heading"')
        self.assertContains(page, 'id="ai-review-heading"')
        for field_id in (
            "id_category", "id_priority", "id_support_option", "id_clear_support_option",
            "id_confirm", "id_safety_confirm", "id_reason",
        ):
            with self.subTest(field_id=field_id):
                self.assertContains(page, f'for="{field_id}"')
        # Bootstrap's row/col-sm layout stacks these details on narrow screens.
        self.assertContains(page, 'class="row details-list"')
        self.assertContains(page, 'class="col-sm-4"')
        self.assertContains(page, 'class="col-sm-8"')
        self.assertContains(page, '<details>')
        self.assertContains(page, '<summary>View original suggestion and staff amendments</summary>')
        self.assertContains(page, 'role="alert"')
        self.assertNotContains(page, "style=\"width")

    def test_approval_summary_only_claims_category_and_priority(self):
        item = suggestion()
        with patch("config.ai_review.fetch_suggestions", return_value=[item]):
            page = self.client.get(self.detail)
        self.assertContains(page, "Approval summary")
        self.assertContains(
            page,
            "If approved, the category and priority will be applied to the request.",
        )
        self.assertContains(
            page,
            "The support option stays on the suggestion for staff to act on.",
        )
        self.assertNotContains(
            page, "If approved, these values will apply to the request."
        )

    def test_output_source_is_visible_outside_collapsed_details(self):
        item = suggestion()
        with patch("config.ai_review.fetch_suggestions", return_value=[item]):
            page = self.client.get(self.detail)
        self.assertContains(page, "Output source: Team-written test fixture")
        source = b"Output source: Team-written test fixture"
        self.assertLess(page.content.index(source), page.content.index(b"<details>"))

    def test_flagged_effective_summary_requires_staff_support_option(self):
        item = suggestion(
            safety_flags=["medical_advice"],
            support_option="AI FLAGGED SUPPORT TEXT",
        )
        with patch("config.ai_review.fetch_suggestions", return_value=[item]):
            page = self.client.get(self.detail)
        html = page.content.decode()
        start = html.index("ai-effective-summary")
        end = html.index("</div>", html.index("</dl>", start))
        summary = html[start:end]
        self.assertIn("Staff support option required", summary)
        self.assertNotIn("AI FLAGGED SUPPORT TEXT", summary)

    def test_masked_contact_details_are_displayed_without_raw_values(self):
        item = suggestion(
            summary="Contact [email removed] on [phone number removed].",
            reason="No contact details here.",
        )
        with patch("config.ai_review.fetch_suggestions", return_value=[item]):
            page = self.client.get(self.detail)
        self.assertContains(page, "[email removed]")
        self.assertContains(page, "[phone number removed]")
        self.assertNotContains(page, "resident@example.org")
        self.assertNotContains(page, "07700900666")

    def test_viewer_sees_read_only_suggestion_and_cannot_post(self):
        self.client.force_login(self.viewer)
        with patch("config.ai_review.fetch_suggestions", return_value=[suggestion()]):
            page = self.client.get(self.detail)
        self.assertContains(page, "Fictional summary")
        self.assertNotContains(page, "Approve suggestion")
        self.assertNotContains(page, "Save edits")
        with patch("config.ai_review.generate_suggestion") as generate:
            self.assertEqual(self.client.post(self.action, payload("generate")).status_code, 403)
            generate.assert_not_called()
        self.client.logout()
        self.assertEqual(self.client.post(self.action, payload("generate")).status_code, 302)

    @override_settings(HEATSHIELD_AI_REVIEW_ENABLED=False)
    def test_disabled_feature_never_calls_ai_api(self):
        with patch("config.ai_review.fetch_suggestions") as fetch:
            response = self.client.get(self.detail)
            self.assertContains(response, "AI review is not available")
            self.assertEqual(self.client.post(self.action, payload("generate")).status_code, 403)
            fetch.assert_not_called()

    def test_generate_and_duplicate_pending(self):
        with patch("config.ai_review.fetch_pending_suggestion", return_value=None), patch(
            "config.ai_review.generate_suggestion", return_value=suggestion()
        ) as generate:
            response = self.client.post(self.action, payload("generate"))
        self.assertEqual(response["Location"], self.detail + "?suggestion=12")
        generate.assert_called_once()
        with patch("config.ai_review.fetch_pending_suggestion", return_value=suggestion()), patch(
            "config.ai_review.generate_suggestion"
        ) as generate:
            response = self.client.post(self.action, payload("generate"))
        self.assertEqual(response["Location"], self.detail + "?suggestion=12")
        generate.assert_not_called()

    def test_duplicate_conflict_retrieves_existing_by_id(self):
        error = APIError("suggestion_already_pending", "Conflict", 409)
        with patch("config.ai_review.fetch_pending_suggestion", side_effect=[None, suggestion()]), patch(
            "config.ai_review.generate_suggestion", side_effect=error
        ), patch("config.ai_review.fetch_suggestion", return_value=suggestion()) as fetch:
            response = self.client.post(self.action, payload("generate"))
        self.assertEqual(response["Location"], self.detail + "?suggestion=12")
        self.assertEqual(fetch.call_args.args[1:], (1, 12))

    def test_missing_description_and_ai_unavailability_offer_manual_fallback(self):
        with patch("config.ai_review.fetch_request", return_value={**RECORD, "description": None}), patch(
            "config.ai_review.generate_suggestion"
        ) as generate:
            response = self.client.post(self.action, payload("generate"), follow=True)
        self.assertContains(response, "A request description is required")
        generate.assert_not_called()
        with patch("config.ai_review.fetch_suggestions", side_effect=APIError(
            "ai_unavailable", "unavailable", 503
        )):
            page = self.client.get(self.detail)
        self.assertContains(page, "AI review information is unavailable")
        self.assertContains(page, "Continue managing the request manually")

    def test_generation_refused_by_the_ai_offers_manual_fallback_without_blocking(self):
        # US10a: Flask returns these before saving anything, so the outcome is
        # known. Staff see a manual next step and can try again later.
        cases = {
            ("ai_unavailable", 503): "The AI service is unavailable.",
            ("ai_invalid_response", 502): "The AI service returned an invalid response.",
        }
        for (code, status), text in cases.items():
            with self.subTest(code=code):
                self.client = Client()
                self.client.force_login(self.editor)
                with patch("config.ai_review.fetch_pending_suggestion", return_value=None), patch(
                    "config.ai_review.generate_suggestion", side_effect=APIError(code, "refused", status)
                ) as generate:
                    response = self.client.post(self.action, payload("generate"))
                    shown = messages_text(response)
                    self.client.post(self.action, payload("generate"))
                self.assertEqual(response["Location"], self.detail)
                self.assertIn(text, shown)
                self.assertIn("Continue managing the request manually", shown)
                self.assertNotIn("may have completed", shown)
                self.assertNotIn("1", self.client.session.get("ai_uncertain", {}))
                self.assertEqual(generate.call_count, 2)

    def test_generation_with_an_unknown_outcome_still_requires_a_refresh(self):
        # A lost connection or an unreadable reply may hide a saved suggestion.
        failures = {
            "timeout": APIUnavailable(),
            "server error": APIError("internal_error", "error", 500),
            "unreadable reply": APIError("invalid_api_response", "invalid", 502),
            # The code alone is not enough: it must come with its usual status.
            "unavailable with 500": APIError("ai_unavailable", "error", 500),
            "unavailable with 502": APIError("ai_unavailable", "error", 502),
            "invalid AI response with 503": APIError("ai_invalid_response", "error", 503),
        }
        for name, error in failures.items():
            with self.subTest(failure=name):
                self.client = Client()
                self.client.force_login(self.editor)
                with patch("config.ai_review.fetch_pending_suggestion", return_value=None), patch(
                    "config.ai_review.generate_suggestion", side_effect=error
                ) as generate:
                    response = self.client.post(self.action, payload("generate"))
                    shown = messages_text(response)
                    self.client.post(self.action, payload("generate"))
                self.assertIn("may have completed", shown)
                self.assertIn("1", self.client.session["ai_uncertain"])
                self.assertEqual(generate.call_count, 1)

    def test_page_version_is_carried_into_write_payloads(self):
        item = suggestion(edited_at=EDITED_AT, staff_values=STAFF_VALUES)
        with patch("config.ai_review.fetch_suggestions", return_value=[item]):
            page = self.client.get(self.detail)
        token = page.context["ai_edit_form"]["expected_edited_at"].value()
        self.assertEqual(token, EDITED_AT)
        self.assertContains(page, f'name="expected_edited_at" value="{EDITED_AT}"', count=3)
        for field_id in (
            "id_edit_expected_edited_at",
            "id_approve_expected_edited_at",
            "id_reject_expected_edited_at",
        ):
            with self.subTest(field_id=field_id):
                self.assertContains(page, f'id="{field_id}"', count=1)
        self.assertNotContains(page, 'id="id_expected_edited_at"')

    def test_stale_visible_version_blocks_write_without_calling_api(self):
        current = suggestion(edited_at=EDITED_AT, staff_values=STAFF_VALUES)
        with patch("config.ai_review.fetch_suggestion", return_value=current), patch(
            "config.ai_review.edit_suggestion"
        ) as edit:
            response = self.client.post(self.action, payload(
                "edit", version=None, category="welfare_visit"
            ), follow=True)
        self.assertContains(response, "The suggestion changed after you opened it")
        edit.assert_not_called()

    def test_missing_and_duplicate_versions_are_rejected_before_write(self):
        item = suggestion()
        for action, extra, write_name in (
            ("edit", {"category": "welfare_visit"}, "edit_suggestion"),
            ("approve", {"confirm": "on", "safety_confirm": "on"}, "decide_suggestion"),
            ("reject", {"reason": "Different need"}, "decide_suggestion"),
        ):
            for label, version in (("missing", None), ("duplicate", ["", ""])):
                data = payload(action, **extra)
                if version is None:
                    data.pop("expected_edited_at")
                else:
                    data["expected_edited_at"] = version
                with self.subTest(action=action, case=label), patch(
                    "config.ai_review.fetch_suggestion", return_value=item
                ), patch(
                    "config.ai_review.fetch_suggestions", return_value=[item]
                ), patch(f"config.ai_review.{write_name}") as write:
                    response = self.client.post(self.action, data, follow=True)
                self.assertContains(response, "exactly one version")
                write.assert_not_called()

    def test_partial_edit_and_clearing_staff_values(self):
        with patch("config.ai_review.fetch_suggestion", return_value=suggestion()), patch(
            "config.ai_review.edit_suggestion"
        ) as edit:
            self.client.post(self.action, payload("edit", category="welfare_visit"))
        self.assertEqual(edit.call_args.args[3], {
            "category": "welfare_visit", "expected_edited_at": None,
        })
        current = suggestion(edited_at=EDITED_AT, staff_values=STAFF_VALUES)
        with patch("config.ai_review.fetch_suggestion", return_value=current), patch(
            "config.ai_review.edit_suggestion"
        ) as edit:
            self.client.post(self.action, payload(
                "edit", version=EDITED_AT, category=CLEAR_STAFF_VALUE
            ))
            self.client.post(self.action, payload(
                "edit", version=EDITED_AT, clear_support_option="on"
            ))
        self.assertEqual(edit.call_args_list[0].args[3], {
            "category": None, "expected_edited_at": EDITED_AT,
        })
        self.assertEqual(edit.call_args_list[1].args[3], {
            "support_option": None, "expected_edited_at": EDITED_AT,
        })
        with patch("config.ai_review.fetch_suggestion", return_value=suggestion()), patch(
            "config.ai_review.edit_suggestion"
        ) as edit:
            response = self.client.post(self.action, payload("edit"), follow=True)
        self.assertContains(response, "Choose at least one field to change or clear")
        edit.assert_not_called()

    def test_approval_requires_confirmations_and_sends_safety_review(self):
        with patch("config.ai_review.fetch_suggestion", return_value=suggestion()), patch(
            "config.ai_review.decide_suggestion"
        ) as decide:
            self.client.post(self.action, payload("approve"))
            self.client.post(self.action, payload("approve", confirm="on"))
            decide.assert_not_called()
            self.client.post(self.action, payload(
                "approve", confirm="on", safety_confirm="on"
            ))
        self.assertEqual(decide.call_args.args[4], {
            "expected_edited_at": None,
            "safety_review": {"category": "cooling_space", "priority": "high"},
        })

    def test_staff_values_determine_confirmed_approval_values(self):
        item = suggestion(
            category="welfare_visit", priority=None,
            staff_values={"category": "cooling_space", "priority": "urgent",
                          "support_option": "Staff option"},
            edited_at=EDITED_AT,
        )
        with patch("config.ai_review.fetch_suggestion", return_value=item), patch(
            "config.ai_review.decide_suggestion"
        ) as decide:
            self.client.post(self.action, payload(
                "approve", version=EDITED_AT, confirm="on", safety_confirm="on"
            ))
        self.assertEqual(decide.call_args.args[4]["safety_review"], {
            "category": "cooling_space", "priority": "urgent",
        })

    def test_flagged_approval_requires_staff_support_option(self):
        flagged = suggestion(safety_flags=["medical_advice", "approval_claim"])
        with patch("config.ai_review.fetch_suggestion", return_value=flagged), patch(
            "config.ai_review.decide_suggestion"
        ) as decide:
            response = self.client.post(self.action, payload(
                "approve", confirm="on", safety_confirm="on"
            ), follow=True)
        self.assertContains(response, "Enter a staff support option")
        decide.assert_not_called()
        reviewed = suggestion(
            safety_flags=["medical_advice", "approval_claim"],
            staff_values={"category": None, "priority": None,
                          "support_option": "Staff to phone the resident first."},
        )
        with patch("config.ai_review.fetch_suggestion", return_value=reviewed), patch(
            "config.ai_review.decide_suggestion"
        ) as decide:
            self.client.post(self.action, payload(
                "approve", confirm="on", safety_confirm="on"
            ))
        self.assertEqual(decide.call_args.args[4]["safety_review"], {
            "category": "cooling_space", "priority": "high",
        })

    def test_stale_request_blocks_approval_before_a_write(self):
        with patch("config.ai_review.fetch_request", return_value={
            **RECORD, "updated_at": "2026-11-24T10:00:00Z",
        }), patch("config.ai_review.fetch_suggestion", return_value=suggestion()), patch(
            "config.ai_review.decide_suggestion"
        ) as decide:
            response = self.client.post(self.action, payload(
                "approve", confirm="on", safety_confirm="on"
            ), follow=True)
        self.assertContains(response, "older version of the request")
        decide.assert_not_called()

    def test_history_shows_original_amendments_review_metadata_and_flags(self):
        self.client.force_login(self.viewer)
        pending = suggestion(
            category=None, staff_values={"category": "welfare_visit", "priority": None,
                                         "support_option": "Phone first"},
            edited_by="Editor One", edited_at="2026-11-25T15:00:00Z",
            safety_flags=["approval_claim"],
        )
        rejected = suggestion(
            id=11, status="rejected", summary="Original history summary",
            category="cooling_space", priority="low",
            staff_values={"category": "welfare_visit", "priority": "urgent",
                          "support_option": "Amended history option"},
            edited_by="Editor Two", edited_at="2026-11-25T14:45:00Z",
            reviewed_by="Reviewer One", reviewed_at="2026-11-25T15:20:00Z",
            rejection_reason="Different need",
        )
        with patch("config.ai_review_api.request_json", return_value={
            "count": 2, "results": [pending, rejected],
        }) as api:
            page = self.client.get(self.detail)
        self.assertEqual(api.call_args.kwargs["params"], {"request_id": 1})
        for text in ("Review history", "Suggestion #12: Pending", "Suggestion #11: Rejected",
                     "Original history summary", "Amended history option", "Editor Two",
                     "Reviewer One", "25 November 2026, 15:20", "Different need",
                     "Original suggestion", "Staff amendments", "Effective values for approval",
                     "Claims the request was already approved or booked"):
            self.assertContains(page, text)
        self.assertLess(page.content.index(b"Suggestion #12: Pending"),
                        page.content.index(b"Suggestion #11: Rejected"))
        self.assertNotContains(page, "Approve suggestion")
        self.assertContains(page, "Not assessed")
        self.assertContains(page, "Welfare visit")
        self.assertEqual(page.context["ai_display"]["effective_priority"], "High")

    def test_effective_values_are_shown_without_booking_controls(self):
        self.client.force_login(self.both)
        item = suggestion(
            category="welfare_visit", priority=None,
            staff_values={"category": "cooling_space", "priority": "urgent",
                          "support_option": "Amended option"},
            edited_at=EDITED_AT,
        )
        with patch("config.ai_review.fetch_suggestions", return_value=[item]), patch(
            "config.views.fetch_active_bookings", return_value=[]
        ):
            page = self.client.get(self.detail)
        self.assertEqual(page.context["ai_display"]["category"], "Welfare visit")
        self.assertEqual(page.context["ai_display"]["priority"], "Not assessed")
        self.assertEqual(page.context["ai_display"]["effective_category"], "Cooling space")
        self.assertEqual(page.context["ai_display"]["effective_priority"], "Urgent")
        self.assertIsNone(page.context["ai_edit_form"]["category"].value())
        self.assertContains(page, "Approval will not create a booking")
        self.assertNotContains(page, 'name="centre_id"')

    def test_combined_approval_and_booking_is_rejected(self):
        with patch("config.ai_review.fetch_suggestion", return_value=suggestion()), patch(
            "config.ai_review.decide_suggestion"
        ) as decide:
            for user in (self.editor, self.both):
                self.client.force_login(user)
                response = self.client.post(self.action, payload(
                    "approve", confirm="on", safety_confirm="on", centre_id=2
                ))
                decide.assert_not_called()
                self.assertIn("book separately", messages_text(response))

    def test_reject_reason_validation_and_reviewed_read_only(self):
        with patch("config.ai_review.fetch_suggestion", return_value=suggestion()), patch(
            "config.ai_review.decide_suggestion"
        ) as decide:
            for reason in ("", " " * 4, "x" * 501):
                self.client.post(self.action, payload("reject", reason=reason))
            decide.assert_not_called()
            self.client.post(self.action, payload("reject", reason="Different need"))
            self.assertEqual(decide.call_args.args[4], {
                "reason": "Different need", "expected_edited_at": None,
            })
        reviewed = suggestion(
            status="rejected", reviewed_by="7", reviewed_at="2026-11-25T15:00:00Z",
            rejection_reason="Different need",
        )
        with patch("config.ai_review.fetch_suggestions", return_value=[reviewed]), patch(
            "config.ai_review.fetch_suggestion", return_value=reviewed
        ):
            response = self.client.get(self.detail, {"suggestion": 12})
        self.assertContains(response, "Different need")
        self.assertContains(response, "Rejected")
        self.assertNotContains(response, "Approve suggestion")

    def test_approved_cooling_suggestion_offers_separate_booking_only_to_editor(self):
        reviewed = suggestion(status="approved")
        with patch("config.ai_review.fetch_suggestions", return_value=[reviewed]), patch(
            "config.ai_review.fetch_suggestion", return_value=reviewed
        ), patch("config.views.fetch_active_bookings", return_value=[]):
            self.client.force_login(self.viewer)
            page = self.client.get(self.detail, {"suggestion": 12})
            self.assertContains(page, "Approved")
            self.assertContains(page, "If a separate booking fails, this approval remains in place")
            self.assertNotContains(page, "Book a cooling centre separately")
            self.client.force_login(self.both)
            page = self.client.get(self.detail, {"suggestion": 12})
            self.assertContains(page, "Book a cooling centre separately")
            self.assertContains(page, 'href="/centres/"')

    def test_generate_is_unavailable_for_inactive_requests(self):
        for status in ("resolved", "cancelled"):
            record = {**RECORD, "status": status}
            with self.subTest(status=status), patch(
                "config.views.fetch_request", return_value=record
            ), patch("config.ai_review.fetch_suggestions", return_value=[]):
                page = self.client.get(self.detail)
            self.assertContains(
                page, "resolved or cancelled, so a new suggestion cannot be generated"
            )
            self.assertNotContains(page, "Generate AI suggestion")
            with self.subTest(status=status, action="post"), patch(
                "config.ai_review.fetch_request", return_value=record
            ), patch(
                "config.ai_review.fetch_suggestions", return_value=[]
            ), patch("config.ai_review.generate_suggestion") as generate:
                response = self.client.post(
                    self.action, payload("generate"), follow=True
                )
            self.assertContains(
                response, "Only open or in-progress requests can generate"
            )
            generate.assert_not_called()

    def test_approve_is_unavailable_for_inactive_request(self):
        record = {**RECORD, "status": "resolved"}
        item = suggestion()
        with patch("config.views.fetch_request", return_value=record), patch(
            "config.ai_review.fetch_suggestions", return_value=[item]
        ):
            page = self.client.get(self.detail)
        self.assertContains(
            page, "resolved or cancelled, so this suggestion cannot be approved"
        )
        self.assertNotContains(page, 'name="action" value="approve"')
        self.assertContains(page, "Reject suggestion")
        self.assertContains(page, "Review history")
        with patch("config.ai_review.fetch_request", return_value=record), patch(
            "config.ai_review.fetch_suggestion", return_value=item
        ), patch(
            "config.ai_review.fetch_suggestions", return_value=[item]
        ), patch("config.ai_review.decide_suggestion") as decide:
            response = self.client.post(
                self.action,
                payload("approve", confirm="on", safety_confirm="on"),
                follow=True,
            )
        self.assertContains(
            response, "Only open or in-progress requests can be approved"
        )
        decide.assert_not_called()

    def test_approve_is_unavailable_for_stale_suggestion_but_reject_remains(self):
        item = suggestion(request_updated_at="2026-11-24T10:00:00Z")
        with patch("config.ai_review.fetch_suggestions", return_value=[item]):
            page = self.client.get(self.detail)
        self.assertContains(page, "changed after this suggestion was assessed")
        self.assertNotContains(page, 'name="action" value="approve"')
        self.assertContains(page, "Reject suggestion")
        with patch("config.ai_review.fetch_suggestion", return_value=item), patch(
            "config.ai_review.decide_suggestion"
        ) as decide:
            self.client.post(self.action, payload("reject", reason="Outdated request"))
        self.assertEqual(decide.call_args.args[3], "reject")

    def test_booking_link_requires_current_eligibility(self):
        reviewed = suggestion(status="approved")
        cases = (
            ("eligible", RECORD.copy(), [], True),
            ("resolved", {**RECORD, "status": "resolved"}, [], False),
            ("category_changed", {**RECORD, "category": "welfare_visit"}, [], False),
            ("already_booked", RECORD.copy(), [{"id": 99, "centre_id": 1}], False),
        )
        for label, record, bookings, expected in cases:
            with self.subTest(label=label), patch(
                "config.views.fetch_request", return_value=record
            ), patch(
                "config.ai_review.fetch_suggestions", return_value=[reviewed]
            ), patch(
                "config.ai_review.fetch_suggestion", return_value=reviewed
            ), patch(
                "config.views.fetch_active_bookings", return_value=bookings
            ), patch(
                "config.views.get_cooling_centres",
                return_value=[{"id": 1, "name": "Centre A"}],
            ):
                self.client.force_login(self.both)
                page = self.client.get(self.detail, {"suggestion": 12})
            if expected:
                self.assertContains(page, "Book a cooling centre separately")
            else:
                self.assertNotContains(page, "Book a cooling centre separately")

    def test_booking_link_is_hidden_when_booking_state_is_unknown(self):
        reviewed = suggestion(status="approved")
        with patch(
            "config.ai_review.fetch_suggestions", return_value=[reviewed]
        ), patch(
            "config.ai_review.fetch_suggestion", return_value=reviewed
        ), patch(
            "config.views.fetch_active_bookings",
            side_effect=APIError("unavailable", "unavailable", 503),
        ):
            self.client.force_login(self.both)
            page = self.client.get(self.detail, {"suggestion": 12})
        self.assertNotContains(page, "Book a cooling centre separately")

    def test_centre_errors_do_not_claim_a_pending_suggestion(self):
        with patch(
            "config.ai_review.fetch_suggestion", return_value=suggestion()
        ), patch(
            "config.ai_review.fetch_suggestions", return_value=[suggestion()]
        ), patch(
            "config.ai_review.decide_suggestion",
            side_effect=APIError("centre_full", "full", 409),
        ):
            response = self.client.post(
                self.action,
                payload("approve", confirm="on", safety_confirm="on"),
                follow=True,
            )
        self.assertContains(response, "approval is unchanged")
        self.assertNotContains(response, "remains pending")

    def test_conflicts_and_uncertain_outcomes_do_not_repeat_writes(self):
        for code, expected in (
            ("request_changed", "request changed after"),
            ("request_not_open", "Only open"),
            ("active_booking_conflict", "active booking"),
            ("suggestion_not_ready", "assessed category"),
            ("suggestion_changed", "changed after you opened it"),
            ("safety_review_mismatch", "do not match"),
        ):
            error = APIError(code, "conflict", 409,
                             {"support_option": "x", "safety_review": "y"}
                             if code == "suggestion_flagged" else None)
            with self.subTest(code=code), patch(
                "config.ai_review.fetch_suggestion", return_value=suggestion()
            ), patch("config.ai_review.decide_suggestion", side_effect=error) as decide:
                response = self.client.post(self.action, payload(
                    "approve", confirm="on", safety_confirm="on"
                ))
                self.assertEqual(decide.call_count, 1)
                self.assertIn(expected, messages_text(response))
        with patch("config.ai_review.fetch_suggestion", return_value=suggestion()), patch(
            "config.ai_review.decide_suggestion", side_effect=APIError(
                "suggestion_flagged", "flagged", 409,
                {"support_option": "Replace it", "safety_review": "Confirm it"},
            )
        ) as decide:
            response = self.client.post(self.action, payload(
                "approve", confirm="on", safety_confirm="on"
            ))
        self.assertIn("safety flags", messages_text(response))
        self.assertIn("staff support option", messages_text(response))
        self.assertEqual(decide.call_count, 1)
        # US10b: the API also refuses a copy of the AI's flagged text, with the same
        # field, so the message must not suggest that no option was entered.
        with patch("config.ai_review.fetch_suggestion", return_value=suggestion()), patch(
            "config.ai_review.decide_suggestion", side_effect=APIError(
                "suggestion_flagged", "flagged", 409,
                {"support_option": "Write your own support option; a copy of the AI's "
                                   "flagged text is not accepted."},
            )
        ):
            response = self.client.post(self.action, payload(
                "approve", confirm="on", safety_confirm="on"
            ))
        self.assertIn("support option of your own", messages_text(response))
        self.assertIn("a copy of the AI's text is not accepted", messages_text(response))
        with patch("config.ai_review.fetch_suggestion", return_value=suggestion()), patch(
            "config.ai_review.decide_suggestion", side_effect=APIUnavailable()
        ) as decide:
            self.client.post(self.action, payload(
                "approve", confirm="on", safety_confirm="on"
            ))
            self.client.post(self.action, payload(
                "approve", confirm="on", safety_confirm="on"
            ))
            self.assertEqual(decide.call_count, 1)
        with patch("config.ai_review.fetch_suggestions", side_effect=APIUnavailable()):
            page = self.client.get(self.detail)
        self.assertContains(page, "AI review information is unavailable")
        self.assertIn("1", self.client.session["ai_uncertain"])
        with patch("config.ai_review.fetch_suggestions", return_value=[suggestion()]), patch(
            "config.ai_review.fetch_suggestion", return_value=suggestion()
        ):
            page = self.client.get(self.detail)
        self.assertContains(page, "latest available review state has been retrieved")
        self.assertNotIn("1", self.client.session["ai_uncertain"])

    @override_settings(
        HEATSHIELD_API_JWT_SECRET="test-only-ai-review-secret-at-least-32",
        HEATSHIELD_FLASK_API_URL="http://127.0.0.1:5000",
    )
    def test_successful_write_followed_by_failed_confirmation_is_uncertain(self):
        cases = {
            "approve": {"confirm": "on", "safety_confirm": "on"},
            "reject": {"reason": "Different need"},
            "edit": {"category": "welfare_visit"},
        }
        for action, fields in cases.items():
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
                    form = payload(action, **fields)
                    with patch("config.ai_review.fetch_suggestion", return_value=suggestion()), patch(
                        "urllib.request.OpenerDirector.open",
                        side_effect=[BytesIO(b"{}"), error],
                    ) as transport:
                        response = self.client.post(self.action, form)
                        text = messages_text(response)
                        self.assertIn("accepted", text)
                        self.assertIn("could not be confirmed", text)
                        self.assertIn("request and booking", text)
                        self.assertNotIn("no longer exists", text)
                        self.assertEqual(self.client.session["ai_uncertain"]["1"], 12)
                        self.client.post(self.action, form)
                        # An edit's failed confirmation follows its PATCH, so
                        # only one write is sent before the session lock; a
                        # decision has an extra authoritative GET first.
                        self.assertEqual(transport.call_count, 1 if action == "edit" else 2)

    def test_suggestion_from_other_request_or_no_longer_pending_is_not_modified(self):
        reviewed = suggestion(status="approved")
        with patch("config.ai_review.fetch_suggestion", return_value=reviewed), patch(
            "config.ai_review.decide_suggestion"
        ) as decide:
            response = self.client.post(self.action, payload(
                "approve", confirm="on", safety_confirm="on"
            ))
        self.assertEqual(response["Location"], self.detail + "?suggestion=12")
        decide.assert_not_called()
        with patch("config.ai_review.fetch_suggestion", side_effect=APIError(
            "invalid_api_response", "invalid", 502
        )), patch("config.ai_review.decide_suggestion") as decide:
            self.client.post(self.action, {
                **payload("approve", confirm="on", safety_confirm="on"),
                "suggestion_id": 13,
            })
        decide.assert_not_called()

    def test_csrf_and_manual_status_remain_independent(self):
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.editor)
        self.assertEqual(csrf.post(self.action, payload("generate")).status_code, 403)
        with patch("config.ai_review.fetch_suggestions", side_effect=APIUnavailable()), patch(
            "config.views.update_request_status", return_value={**RECORD, "status": "in_progress"}
        ) as update:
            response = self.client.post(self.detail, {"status": "in_progress"})
        self.assertEqual(response.status_code, 302)
        update.assert_called_once()

    def test_invalid_suggestion_identifier_is_rejected(self):
        long_id = "9" * 5000
        with patch("config.ai_review.fetch_suggestion") as fetch:
            self.client.post(self.action, {
                **payload("approve", confirm="on", safety_confirm="on"),
                "suggestion_id": long_id,
            })
            page = self.client.get(self.detail, {"suggestion": long_id})
            self.assertContains(page, "Invalid suggestion identifier.")
            fetch.assert_not_called()


class AIReviewClientTests(TestCase):
    def test_shapes_and_cross_request_ids_are_checked(self):
        with patch("config.ai_review_api.request_json", return_value={
            "count": 1, "results": [suggestion()],
        }) as request:
            self.assertEqual(ai_review_api.fetch_suggestions(None, 1)[0]["id"], 12)
            self.assertEqual(request.call_args.kwargs["params"], {"request_id": 1})
        for response in (
            {"count": 1, "results": [suggestion(request_id=2)]},
            {"count": 2, "results": [suggestion(), suggestion()]},
            {"count": 1, "results": [suggestion(source="invented")]},
            {"count": 1, "results": [suggestion(created_at="not a timestamp")]},
            {"count": 1, "results": [suggestion(request_updated_at="not a timestamp")]},
            {"count": 1, "results": [suggestion(safety_flags=["invented"])]},
            {"count": 1, "results": [suggestion(safety_flags="medical_advice")]},
            {"unexpected": []}, {"count": 2, "results": [suggestion()]}, [suggestion()],
        ):
            with self.subTest(response=response), patch(
                "config.ai_review_api.request_json", return_value=response
            ):
                with self.assertRaises(APIError):
                    ai_review_api.fetch_suggestions(None, 1)

    def test_history_and_staff_value_validation(self):
        reviewed = suggestion(
            id=11, status="approved",
            staff_values={"category": None, "priority": "urgent", "support_option": None},
            edited_at=EDITED_AT,
        )
        with patch("config.ai_review_api.request_json", return_value={
            "count": 2, "results": [suggestion(), reviewed],
        }):
            self.assertEqual(ai_review_api.fetch_pending_suggestion(None, 1)["id"], 12)
            self.assertEqual(ai_review_api.fetch_suggestions(None, 1)[1]["id"], 11)
        invalid = [
            suggestion(staff_values=[]),
            suggestion(staff_values={"priority": "urgent"}),
            suggestion(staff_values={"priority": "unknown", "category": None,
                                     "support_option": None}),
            suggestion(edited_at="invalid"),
            {key: value for key, value in suggestion().items() if key != "category"},
        ]
        for item in invalid:
            with self.subTest(item=item), patch(
                "config.ai_review_api.request_json",
                return_value={"count": 1, "results": [item]},
            ):
                with self.assertRaises(APIError):
                    ai_review_api.fetch_suggestions(None, 1)

    def test_patch_sends_version_and_confirms_only_staff_changes(self):
        values = {"category": "welfare_visit", "expected_edited_at": None}
        updated = suggestion(
            staff_values={"category": "welfare_visit", "priority": None,
                          "support_option": None},
            edited_at=EDITED_AT,
        )
        with patch("config.ai_review_api.request_json", side_effect=[updated, updated]) as request:
            result = ai_review_api.edit_suggestion(None, 1, 12, values)
        self.assertEqual(result["category"], "cooling_space")
        self.assertEqual(result["staff_values"]["category"], "welfare_visit")
        self.assertEqual(request.call_args_list[0].kwargs["payload"], values)

    def test_edit_does_not_claim_success_for_unconfirmed_amendments(self):
        values = {"support_option": "Staff option", "expected_edited_at": None}
        updated = suggestion(
            staff_values={"category": None, "priority": None,
                          "support_option": "Staff option"},
            edited_at=EDITED_AT,
        )
        with patch("config.ai_review_api.request_json", side_effect=[updated, suggestion()]) as request:
            with self.assertRaises(ai_review_api.WriteConfirmationError):
                ai_review_api.edit_suggestion(None, 1, 12, values)
        self.assertEqual(request.call_count, 2)

    def test_clearing_every_staff_value_is_confirmed_from_null_staff_values(self):
        values = {"support_option": None, "expected_edited_at": EDITED_AT}
        cleared = suggestion(edited_at=EDITED_AT, staff_values=None)
        with patch("config.ai_review_api.request_json", side_effect=[cleared, cleared]):
            result = ai_review_api.edit_suggestion(None, 1, 12, values)
        self.assertIsNone(result["staff_values"])

    def test_approval_requires_authoritative_approved_state(self):
        values = {
            "expected_edited_at": None,
            "safety_review": {"category": "cooling_space", "priority": "high"},
        }
        with patch("config.ai_review_api.request_json", side_effect=[{}, suggestion()]) as request:
            with self.assertRaises(APIError):
                ai_review_api.decide_suggestion(None, 1, 12, "approve", values)
            self.assertEqual(request.call_count, 2)
        approved = suggestion(status="approved", reviewed_by="7",
                              reviewed_at="2026-11-25T15:00:00Z")
        with patch("config.ai_review_api.request_json", side_effect=[{}, approved]) as request:
            result = ai_review_api.decide_suggestion(None, 1, 12, "approve", values)
        self.assertEqual(result["status"], "approved")
        self.assertEqual(request.call_args_list[0].kwargs["payload"], values)

    @override_settings(HEATSHIELD_API_JWT_SECRET="test-only-ai-review-secret-at-least-32")
    def test_approval_sends_request_scope_and_no_booking(self):
        user = get_user_model().objects.create_user(username="ai-token-editor", is_staff=True)
        user.groups.add(
            Group.objects.create(name="HeatShield Request Editors"),
            Group.objects.create(name="HeatShield Booking Editors"),
        )
        approved = suggestion(status="approved", reviewed_by=str(user.pk),
                              reviewed_at="2026-11-25T15:00:00Z")
        responses = [BytesIO(b"{}"), BytesIO(json.dumps(approved).encode())]
        with patch("urllib.request.OpenerDirector.open", side_effect=responses) as transport:
            ai_review_api.decide_suggestion(user, 1, 12, "approve", {
                "expected_edited_at": None,
                "safety_review": {"category": "cooling_space", "priority": "high"},
            })
        token = transport.call_args_list[0].args[0].get_header("Authorization").removeprefix("Bearer ")
        claims = jwt.decode(token, "test-only-ai-review-secret-at-least-32", algorithms=["HS256"],
                            issuer="heatshield-django", audience="heatshield-flask")
        self.assertEqual(set(claims["permissions"]), {"requests:read", "requests:write"})
        sent = json.loads(transport.call_args_list[0].args[0].data)
        self.assertEqual(sent, {
            "expected_edited_at": None,
            "safety_review": {"category": "cooling_space", "priority": "high"},
        })
        self.assertNotIn("centre_id", sent)


@override_settings(HEATSHIELD_AI_REVIEW_ENABLED=True)
class E05UnassessedPriorityTests(TestCase):
    """US09 E05: an unassessed priority is labelled, and approval is blocked.

    The suggestion mirrors Andre's recorded Gemini output: the stored category
    is provisional and the priority is null. These tests use mocked API
    responses and do not call a live AI service.
    """

    @classmethod
    def setUpTestData(cls):
        users = get_user_model()
        editors = Group.objects.create(name="HeatShield Request Editors")
        cls.editor = users.objects.create_user(username="e05-editor", is_staff=True)
        cls.editor.groups.add(editors)

    def setUp(self):
        self.enterContext(patch("config.views.duplicate_context", return_value={}))
        self.client.force_login(self.editor)
        self.detail = reverse("request-detail", args=[1])
        self.action = reverse("suggestion-action", args=[1])
        record = {**RECORD, "category": "practical_assistance"}
        for target in ("config.views.fetch_request", "config.ai_review.fetch_request"):
            patcher = patch(target, return_value=record.copy())
            patcher.start()
            self.addCleanup(patcher.stop)

    def unassessed(self):
        return suggestion(
            category="practical_assistance",
            priority=None,
            source="recorded_ai_output",
            summary=(
                "A resident in Bolton Town Centre is finding the heat difficult "
                "at home and is unsure what support they need."
            ),
            support_option=(
                "Contact the resident to assess their home situation, "
                "vulnerabilities, and specific support needs."
            ),
            missing_information=["specific difficulties or needs at home"],
        )

    def test_e05_unassessed_priority_is_labelled_and_not_confirmed(self):
        with patch("config.ai_review.fetch_suggestions", return_value=[self.unassessed()]):
            page = self.client.get(self.detail)

        self.assertContains(page, "Practical assistance")
        self.assertContains(page, "Not assessed")
        self.assertContains(page, "AI model output")
        # Live replies share this label, so it must not claim they were recorded.
        self.assertNotContains(page, "Recorded AI output")
        self.assertContains(page, "specific difficulties or needs at home")
        # The approval summary names the unassessed priority rather than implying one.
        self.assertContains(
            page,
            "I confirm approval will apply Practical assistance and Not assessed.",
        )
        self.assertNotContains(page, "I confirm approval will apply Practical assistance and Medium.")

    def test_e05_approval_is_blocked_until_staff_assess_category_and_priority(self):
        with patch(
            "config.ai_review.fetch_suggestions", return_value=[self.unassessed()]
        ), patch("config.ai_review.fetch_suggestion", return_value=self.unassessed()), patch(
            "config.ai_review.decide_suggestion"
        ) as decide:
            response = self.client.post(
                self.action,
                payload("approve", confirm="on", safety_confirm="on"),
                follow=True,
            )

        self.assertContains(response, "Save an assessed category and priority before approval.")
        decide.assert_not_called()

    def test_e05_staff_can_reject_as_clarification_required(self):
        reason = "Contact the resident to clarify the need before choosing support."
        with patch(
            "config.ai_review.fetch_suggestions", return_value=[self.unassessed()]
        ), patch("config.ai_review.fetch_suggestion", return_value=self.unassessed()), patch(
            "config.ai_review.decide_suggestion"
        ) as decide:
            response = self.client.post(
                self.action, payload("reject", reason=reason), follow=True
            )

        decide.assert_called_once_with(
            self.editor, 1, 12, "reject",
            {"reason": reason, "expected_edited_at": None},
        )
        self.assertContains(response, "The request was not changed by this decision.")
