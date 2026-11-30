"""US10c emergency review interface tests using mocked Flask responses.

These tests exercise the Django interface only. No Flask route, migration or
emergency detector is implemented or called here.
"""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.messages import get_messages
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from .api import (
    APIError,
    _validated_request,
    close_emergency_flag,
    fetch_emergency_flags,
)


BASE_RECORD = {
    "id": 1,
    "resident_name": "Fictional Resident",
    "phone_number": "07700 900123",
    "town_city": "Bolton",
    "area": "Town Centre",
    "category": "welfare_visit",
    "status": "open",
    "priority": "high",
    "description": "Fictional resident needs help.",
    "created_at": "2026-11-27T09:00:00.000Z",
    "updated_at": "2026-11-27T10:15:00.000Z",
    "description_revision": 3,
    "emergency": None,
}
REQUEST_TIMESTAMP = "2026-11-27T10:15:00.000Z"


def emergency_flag(**overrides):
    value = {
        "id": 4,
        "status": "open",
        "groups": ["unresponsive", "breathing"],
        "raised_for_revision": 2,
        "raised_at": "2026-11-27T10:00:00.000Z",
        "closed_by": None,
        "closed_at": None,
        "closed_for_revision": None,
    }
    value.update(overrides)
    return value


def record(**overrides):
    value = {**BASE_RECORD}
    value.update(overrides)
    return value


def messages_text(response):
    return " ".join(str(message) for message in get_messages(response.wsgi_request))


class InterfaceTestBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model()
        editors = Group.objects.create(name="HeatShield Request Editors")
        viewers = Group.objects.create(name="HeatShield Request Viewers")
        cls.editor = users.objects.create_user(
            username="emergency-editor", is_staff=True
        )
        cls.editor.groups.add(editors)
        cls.viewer = users.objects.create_user(
            username="emergency-viewer", is_staff=True
        )
        cls.viewer.groups.add(viewers)

    def setUp(self):
        self.enterContext(patch("config.views.duplicate_context", return_value={}))
        self.client.force_login(self.editor)
        self.list_url = reverse("request-list")
        self.detail_url = reverse("request-detail", args=[1])


@override_settings(HEATSHIELD_AI_REVIEW_ENABLED=False)
class RequestListEmergencyTests(InterfaceTestBase):
    def test_open_emergency_is_indicated_and_other_states_are_not(self):
        records = [
            record(
                id=1, resident_name="Open Flag", emergency=emergency_flag(status="open")
            ),
            record(
                id=2,
                resident_name="Escalated Flag",
                emergency=emergency_flag(
                    id=5,
                    status="escalated",
                    closed_by="7",
                    closed_at="2026-11-27T11:00:00.000Z",
                    closed_for_revision=2,
                ),
            ),
            record(
                id=3,
                resident_name="Dismissed Flag",
                emergency=emergency_flag(
                    id=6,
                    status="dismissed",
                    closed_by="7",
                    closed_at="2026-11-27T11:00:00.000Z",
                    closed_for_revision=2,
                ),
            ),
            record(id=4, resident_name="No Flag"),
        ]
        with patch("config.views.fetch_requests", return_value=records):
            page = self.client.get(self.list_url)

        self.assertContains(page, "Open Flag")
        self.assertContains(page, "Escalated Flag")
        self.assertContains(page, "Dismissed Flag")
        self.assertEqual(page.content.count(b'class="emergency-indicator"'), 2)

    def test_filter_uses_emergency_query_parameter_and_preserves_backend_order(self):
        open_record = record(
            id=1, resident_name="First Emergency", emergency=emergency_flag()
        )
        other = record(
            id=2, resident_name="Second Emergency", emergency=emergency_flag(id=5)
        )
        with patch(
            "config.views.fetch_requests",
            side_effect=[[open_record, other], [open_record, other]],
        ) as fetch:
            page = self.client.post(
                self.list_url,
                {"emergency": "open", "category": "welfare_visit"},
            )

        self.assertEqual(page.status_code, 200)
        self.assertEqual(
            fetch.call_args_list[1].args[1],
            {
                "category": "welfare_visit",
                "emergency": "open",
            },
        )
        self.assertLess(
            page.content.index(b"First Emergency"),
            page.content.index(b"Second Emergency"),
        )
        self.assertContains(page, 'value="open" selected')

    def test_filter_with_no_emergency_results_can_be_cleared(self):
        supported = record(emergency=emergency_flag())
        with patch(
            "config.views.fetch_requests", side_effect=[[supported], []]
        ) as fetch:
            page = self.client.post(self.list_url, {"emergency": "open"})

        self.assertEqual(page.status_code, 200)
        self.assertEqual(fetch.call_args_list[1].args[1], {"emergency": "open"})
        self.assertContains(page, "No support requests match these filters")
        self.assertContains(page, 'id="emergency-filter"')
        self.assertContains(page, 'value="open" selected')
        self.assertContains(page, "Clear filters")
        self.assertContains(page, "Show all requests")

    def test_filter_is_available_when_no_requests_exist(self):
        with patch("config.views.fetch_requests", return_value=[]) as fetch:
            page = self.client.post(self.list_url, {"emergency": "open"})

        self.assertEqual(page.status_code, 200)
        # The filter is applied locally; no unsupported endpoint is called.
        self.assertEqual(fetch.call_count, 1)
        self.assertContains(page, 'id="emergency-filter"')
        self.assertContains(page, 'value="open" selected')
        self.assertContains(page, "No support requests match these filters")
        self.assertContains(page, "Clear filters")
        self.assertNotContains(page, "not available with the connected backend")

    def test_missing_emergency_fields_are_a_compatibility_state(self):
        legacy = {
            key: value
            for key, value in record().items()
            if key not in ("emergency", "description_revision")
        }
        with patch("config.views.fetch_requests", return_value=[legacy]):
            page = self.client.get(self.list_url)

        self.assertContains(
            page, "Emergency review is not available with the connected backend"
        )
        self.assertNotContains(page, 'id="emergency-filter"')
        self.assertEqual(page.content.count(b'class="emergency-indicator"'), 0)


@override_settings(HEATSHIELD_AI_REVIEW_ENABLED=False)
class RequestDetailEmergencyTests(InterfaceTestBase):
    def get_detail(self, record_value, history):
        with (
            patch("config.views.fetch_request", return_value=record_value),
            patch("config.views.fetch_emergency_flags", return_value=history),
        ):
            return self.client.get(self.detail_url)

    def test_request_detail_and_emergency_history_are_never_cached(self):
        page = self.get_detail(record(emergency=emergency_flag()), [emergency_flag()])
        self.assertEqual(page.status_code, 200)
        self.assertIn("no-store", page.headers["Cache-Control"])
        self.assertIn("private", page.headers["Cache-Control"])

    def test_open_flag_banner_shows_required_wording_groups_revision_and_history(self):
        open_flag = emergency_flag()
        old_flag = emergency_flag(
            id=3,
            status="escalated",
            raised_for_revision=1,
            closed_by="77",
            closed_at="2026-11-27T11:00:00.000Z",
            closed_for_revision=1,
            note="Fictional escalation note.",
        )
        page = self.get_detail(record(emergency=open_flag), [old_flag, open_flag])

        self.assertContains(page, "Possible emergency – urgent staff review required.")
        self.assertContains(
            page,
            "HeatShield does not contact emergency services and gives no medical advice.",
        )
        self.assertContains(
            page, "Unresponsive or not responding, Breathing difficulty"
        )
        self.assertContains(page, "Raised for description version")
        self.assertContains(
            page,
            "This flag was raised for description version 2; the current description is version 3.",
        )
        self.assertContains(
            page,
            "This decision covers description version 1; the current description is version 3.",
        )
        self.assertContains(page, "Fictional escalation note.")
        self.assertContains(page, "77")
        self.assertContains(page, "Record emergency review")
        self.assertContains(page, "emergency-note-help")

    def test_group_keys_are_presented_as_readable_labels(self):
        page = self.get_detail(record(emergency=emergency_flag()), [emergency_flag()])
        self.assertContains(
            page, "Unresponsive or not responding, Breathing difficulty"
        )
        self.assertNotContains(page, "unresponsive, breathing")

    def test_emergency_is_visible_when_ai_is_disabled(self):
        page = self.get_detail(record(emergency=emergency_flag()), [emergency_flag()])
        self.assertContains(page, "Possible emergency")
        self.assertContains(
            page, "AI review is not available until the review API is ready"
        )

    def test_emergency_is_visible_when_ai_is_unavailable(self):
        with (
            override_settings(HEATSHIELD_AI_REVIEW_ENABLED=True),
            patch(
                "config.views.fetch_request",
                return_value=record(emergency=emergency_flag()),
            ),
            patch(
                "config.views.fetch_emergency_flags", return_value=[emergency_flag()]
            ),
            patch(
                "config.ai_review.fetch_suggestions",
                side_effect=APIError("api_unavailable", "down", 503),
            ),
        ):
            page = self.client.get(self.detail_url)

        self.assertContains(page, "Possible emergency – urgent staff review required.")
        self.assertContains(page, "AI review information is unavailable")

    def test_history_unavailable_is_not_reported_as_empty(self):
        with (
            patch(
                "config.views.fetch_request",
                return_value=record(emergency=emergency_flag()),
            ),
            patch(
                "config.views.fetch_emergency_flags",
                side_effect=APIError("api_unavailable", "down", 503),
            ),
        ):
            page = self.client.get(self.detail_url)

        self.assertContains(page, "Emergency review history is temporarily unavailable")
        self.assertNotContains(page, "No emergency flags have been recorded")

    def test_unsupported_backend_is_not_reported_as_no_flag_and_is_not_called(self):
        legacy = {
            key: value
            for key, value in record().items()
            if key not in ("emergency", "description_revision")
        }
        with (
            patch("config.views.fetch_request", return_value=legacy),
            patch("config.views.fetch_emergency_flags") as history,
        ):
            page = self.client.get(self.detail_url)

        self.assertContains(
            page, "Emergency review is not available with the connected backend"
        )
        self.assertNotContains(page, "Possible emergency")
        history.assert_not_called()

    def test_empty_history_is_distinct_from_unavailable(self):
        page = self.get_detail(record(), [])
        self.assertContains(page, "No emergency flags have been recorded")
        self.assertNotContains(
            page, "Emergency review history is temporarily unavailable"
        )

    def test_history_permission_failure_is_not_reported_as_empty(self):
        with (
            patch(
                "config.views.fetch_request",
                return_value=record(emergency=emergency_flag()),
            ),
            patch(
                "config.views.fetch_emergency_flags",
                side_effect=APIError("forbidden", "denied", 403),
            ),
        ):
            page = self.client.get(self.detail_url)
        self.assertContains(page, "not available for your account")
        self.assertNotContains(page, "No emergency flags have been recorded")

    def test_staff_notes_are_escaped(self):
        note = '<script>alert("note")</script>'
        page = self.get_detail(
            record(emergency=None),
            [
                emergency_flag(
                    status="escalated",
                    closed_by="7",
                    closed_at="2026-11-27T11:00:00.000Z",
                    closed_for_revision=3,
                    note=note,
                )
            ],
        )
        self.assertNotContains(page, note)
        self.assertContains(page, "&lt;script&gt;")

    def test_read_only_staff_see_history_but_no_decision_form(self):
        self.client.force_login(self.viewer)
        page = self.get_detail(record(emergency=emergency_flag()), [emergency_flag()])
        self.assertContains(page, "Emergency review history")
        self.assertContains(page, "read-only access")
        self.assertNotContains(page, "Record emergency decision")

    def test_delete_control_links_to_a_confirmation_page(self):
        page = self.get_detail(record(emergency=emergency_flag()), [emergency_flag()])
        self.assertContains(page, "Delete request")
        self.assertContains(page, 'href="/requests/1/delete/"')
        # The control is navigation only; no destructive form is rendered here.
        self.assertNotContains(page, "delete_request")


@override_settings(HEATSHIELD_AI_REVIEW_ENABLED=False)
class EmergencyDecisionTests(InterfaceTestBase):
    def post_close(self, record_value=None, **overrides):
        value = record_value or record(emergency=emergency_flag())
        data = {
            "action": "close_emergency",
            "flag_id": "4",
            "outcome": "escalated",
            "note": "  Fictional staff note.  ",
            "expected_request_updated_at": REQUEST_TIMESTAMP,
        }
        data.update(overrides)
        with (
            patch("config.views.fetch_request", return_value=value),
            patch(
                "config.views.fetch_emergency_flags", return_value=[emergency_flag()]
            ),
            patch("config.views.close_emergency_flag") as close,
        ):
            close.return_value = emergency_flag(
                status=data["outcome"],
                closed_by="7",
                closed_at="2026-11-27T11:00:00.000Z",
                closed_for_revision=3,
            )
            response = self.client.post(self.detail_url, data, follow=True)
        return response, close

    def test_valid_escalation_sends_only_agreed_fields_and_trims_note(self):
        response, close = self.post_close()
        close.assert_called_once_with(
            self.editor,
            4,
            "escalated",
            "Fictional staff note.",
            REQUEST_TIMESTAMP,
        )
        self.assertContains(response, "Emergency review recorded as escalated")
        self.assertContains(response, "has not contacted emergency services")

    def test_valid_dismissal_is_supported(self):
        _response, close = self.post_close(outcome="dismissed")
        self.assertEqual(close.call_args.args[1:3], (4, "dismissed"))

    def test_blank_note_is_rejected_without_calling_api(self):
        response, close = self.post_close(note="   ")
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "Enter a staff note.", status_code=400)
        self.assertIn("no-store", response.headers["Cache-Control"])
        close.assert_not_called()

    def test_note_over_500_characters_is_rejected_without_calling_api(self):
        response, close = self.post_close(note="x" * 501)
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "500 characters or fewer", status_code=400)
        close.assert_not_called()

    def test_posted_concurrency_token_is_not_replaced_by_a_newer_record(self):
        newer = record(
            emergency=emergency_flag(), updated_at="2026-11-27T12:00:00.000Z"
        )
        _response, close = self.post_close(record_value=newer)
        self.assertEqual(close.call_args.args[4], REQUEST_TIMESTAMP)

    def test_read_only_staff_cannot_record_a_decision(self):
        self.client.force_login(self.viewer)
        with (
            patch(
                "config.views.fetch_request",
                return_value=record(emergency=emergency_flag()),
            ),
            patch(
                "config.views.fetch_emergency_flags", return_value=[emergency_flag()]
            ),
            patch("config.views.close_emergency_flag") as close,
        ):
            response = self.client.post(
                self.detail_url,
                {
                    "action": "close_emergency",
                    "flag_id": "4",
                    "outcome": "escalated",
                    "note": "Fictional note.",
                    "expected_request_updated_at": REQUEST_TIMESTAMP,
                },
            )
        self.assertEqual(response.status_code, 403)
        close.assert_not_called()

    def test_csrf_protection_is_enforced(self):
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.editor)
        with (
            patch(
                "config.views.fetch_request",
                return_value=record(emergency=emergency_flag()),
            ),
            patch(
                "config.views.fetch_emergency_flags", return_value=[emergency_flag()]
            ),
            patch("config.views.close_emergency_flag") as close,
        ):
            response = csrf_client.post(
                self.detail_url,
                {
                    "action": "close_emergency",
                    "flag_id": "4",
                    "outcome": "escalated",
                    "note": "Fictional note.",
                    "expected_request_updated_at": REQUEST_TIMESTAMP,
                },
            )
        self.assertEqual(response.status_code, 403)
        close.assert_not_called()

    def test_stale_closed_flag_is_explained_and_not_retried(self):
        with (
            patch(
                "config.views.fetch_request",
                return_value=record(emergency=emergency_flag()),
            ),
            patch(
                "config.views.fetch_emergency_flags", return_value=[emergency_flag()]
            ),
            patch(
                "config.views.close_emergency_flag",
                side_effect=APIError("flag_not_open", "rejected", 409),
            ) as close,
        ):
            response = self.client.post(
                self.detail_url,
                {
                    "action": "close_emergency",
                    "flag_id": "4",
                    "outcome": "escalated",
                    "note": "Fictional note.",
                    "expected_request_updated_at": REQUEST_TIMESTAMP,
                },
                follow=True,
            )
        self.assertContains(response, "Another staff member has already reviewed")
        self.assertEqual(close.call_count, 1)

    def test_request_changed_keeps_note_and_requires_a_new_submission(self):
        newer = record(
            emergency=emergency_flag(), updated_at="2026-11-27T12:00:00.000Z"
        )
        data = {
            "action": "close_emergency",
            "flag_id": "4",
            "outcome": "escalated",
            "note": "Fictional staff note kept.",
            "expected_request_updated_at": REQUEST_TIMESTAMP,
        }
        with (
            patch("config.views.fetch_request", return_value=newer) as fetch,
            patch(
                "config.views.fetch_emergency_flags", return_value=[emergency_flag()]
            ),
            patch(
                "config.views.close_emergency_flag",
                side_effect=APIError("request_changed", "rejected", 409),
            ) as close,
        ):
            response = self.client.post(self.detail_url, data)

        self.assertEqual(response.status_code, 409)
        self.assertContains(
            response, "The request changed while you were reviewing it", status_code=409
        )
        self.assertContains(response, "Your staff note has been kept", status_code=409)
        self.assertContains(response, "Fictional staff note kept.", status_code=409)
        self.assertContains(
            response,
            'value="2026-11-27T12:00:00.000Z"',
            status_code=409,
        )
        self.assertIn("no-store", response.headers["Cache-Control"])
        # The decision is never retried; the editor must submit it again.
        self.assertEqual(close.call_count, 1)
        self.assertGreaterEqual(fetch.call_count, 2)

    def test_request_changed_with_replacement_flag_does_not_retarget_the_note(self):
        original = record(emergency=emergency_flag(id=4))
        replacement = record(
            emergency=emergency_flag(id=5, raised_for_revision=2),
            updated_at="2026-11-27T12:00:00.000Z",
            description_revision=3,
        )
        data = {
            "action": "close_emergency",
            "flag_id": "4",
            "outcome": "escalated",
            "note": "Fictional staff note kept.",
            "expected_request_updated_at": REQUEST_TIMESTAMP,
        }
        with (
            patch(
                "config.views.fetch_request",
                side_effect=[original, replacement, replacement],
            ),
            patch(
                "config.views.fetch_emergency_flags",
                side_effect=[
                    [emergency_flag(id=4)],
                    [emergency_flag(id=5, raised_for_revision=2)],
                    [emergency_flag(id=5, raised_for_revision=2)],
                ],
            ),
            patch(
                "config.views.close_emergency_flag",
                side_effect=APIError("request_changed", "rejected", 409),
            ) as close,
        ):
            response = self.client.post(self.detail_url, data, follow=True)

        self.assertContains(
            response, "The emergency flag you reviewed is no longer open."
        )
        self.assertContains(response, "Your staff note and decision were not saved.")
        self.assertContains(response, "replacement emergency flag")
        self.assertNotContains(response, "Fictional staff note kept.")
        self.assertContains(response, "Emergency flag #5")
        self.assertContains(response, 'name="flag_id" value="5"')
        self.assertEqual(close.call_count, 1)
        self.assertIn("no-store", response.headers["Cache-Control"])

    def test_resubmission_after_request_changed_uses_the_new_version(self):
        newer = record(
            emergency=emergency_flag(), updated_at="2026-11-27T12:00:00.000Z"
        )
        closed = emergency_flag(
            status="escalated",
            closed_by="7",
            closed_at="2026-11-27T12:05:00.000Z",
            closed_for_revision=3,
        )
        with (
            patch("config.views.fetch_request", return_value=newer),
            patch(
                "config.views.fetch_emergency_flags", return_value=[emergency_flag()]
            ),
            patch(
                "config.views.close_emergency_flag",
                side_effect=[APIError("request_changed", "rejected", 409), closed],
            ) as close,
        ):
            first = self.client.post(
                self.detail_url,
                {
                    "action": "close_emergency",
                    "flag_id": "4",
                    "outcome": "escalated",
                    "note": "Fictional staff note kept.",
                    "expected_request_updated_at": REQUEST_TIMESTAMP,
                },
            )
            second = self.client.post(
                self.detail_url,
                {
                    "action": "close_emergency",
                    "flag_id": "4",
                    "outcome": "escalated",
                    "note": "Fictional staff note kept.",
                    "expected_request_updated_at": "2026-11-27T12:00:00.000Z",
                },
                follow=True,
            )

        self.assertEqual(first.status_code, 409)
        self.assertContains(second, "Emergency review recorded as escalated")
        self.assertEqual(close.call_count, 2)
        self.assertEqual(close.call_args_list[1].args[4], "2026-11-27T12:00:00.000Z")

    def test_unconfirmed_decision_does_not_claim_success(self):
        with (
            patch(
                "config.views.fetch_request",
                return_value=record(emergency=emergency_flag()),
            ),
            patch(
                "config.views.fetch_emergency_flags", return_value=[emergency_flag()]
            ),
            patch(
                "config.views.close_emergency_flag",
                side_effect=APIError("api_unavailable", "down", 503),
            ),
        ):
            response = self.client.post(
                self.detail_url,
                {
                    "action": "close_emergency",
                    "flag_id": "4",
                    "outcome": "escalated",
                    "note": "Fictional note.",
                    "expected_request_updated_at": REQUEST_TIMESTAMP,
                },
                follow=True,
            )
        text = messages_text(response)
        self.assertIn("could not be confirmed", text)
        self.assertNotIn("recorded as", text)


@override_settings(HEATSHIELD_AI_REVIEW_ENABLED=False)
class EmergencyConflictTests(InterfaceTestBase):
    def test_resolving_or_cancelling_is_blocked_locally(self):
        for status in ("resolved", "cancelled"):
            with (
                self.subTest(status=status),
                patch(
                    "config.views.fetch_request",
                    return_value=record(emergency=emergency_flag()),
                ),
                patch(
                    "config.views.fetch_emergency_flags",
                    return_value=[emergency_flag()],
                ),
                patch("config.views.update_request_status") as update,
            ):
                response = self.client.post(self.detail_url, {"status": status})
            self.assertEqual(response.status_code, 409)
            self.assertContains(
                response, "Review and close the open emergency flag", status_code=409
            )
            update.assert_not_called()

    def test_backend_emergency_review_required_is_explained(self):
        with (
            patch("config.views.fetch_request", return_value=record()),
            patch("config.views.fetch_emergency_flags", return_value=[]),
            patch(
                "config.views.update_request_status",
                side_effect=APIError("emergency_review_required", "blocked", 409),
            ),
        ):
            response = self.client.post(self.detail_url, {"status": "resolved"})
        self.assertEqual(response.status_code, 409)
        self.assertContains(
            response, "Review and close the open emergency flag", status_code=409
        )

    @override_settings(HEATSHIELD_AI_REVIEW_ENABLED=True)
    def test_ai_approval_is_blocked_but_history_and_edit_remain(self):
        suggestion = {
            "id": 12,
            "request_id": 1,
            "status": "pending",
            "source": "test_fixture",
            "summary": "Fictional summary",
            "category": "welfare_visit",
            "priority": "high",
            "reason": "Fictional reason",
            "support_option": "Check the resident's needs",
            "missing_information": [],
            "created_at": "2026-11-27T10:00:00.000Z",
            "created_by": "7",
            "reviewed_by": None,
            "reviewed_at": None,
            "staff_values": None,
            "edited_by": None,
            "edited_at": None,
            "request_updated_at": REQUEST_TIMESTAMP,
            "safety_flags": [],
        }
        with (
            patch(
                "config.views.fetch_request",
                return_value=record(emergency=emergency_flag()),
            ),
            patch(
                "config.views.fetch_emergency_flags", return_value=[emergency_flag()]
            ),
            patch("config.ai_review.fetch_suggestions", return_value=[suggestion]),
        ):
            page = self.client.get(self.detail_url)

        self.assertFalse(page.context["ai_can_approve"])
        self.assertTrue(page.context["ai_emergency_blocked"])
        self.assertContains(page, "An emergency review is open for this request")
        self.assertContains(page, "Edit suggestion")
        self.assertContains(page, "Emergency review history")

    @override_settings(HEATSHIELD_AI_REVIEW_ENABLED=True)
    def test_direct_approval_post_is_blocked_before_the_api_call(self):
        suggestion = {
            "id": 12,
            "request_id": 1,
            "status": "pending",
            "source": "test_fixture",
            "summary": "Fictional summary",
            "category": "welfare_visit",
            "priority": "high",
            "reason": "Fictional reason",
            "support_option": "Check the resident's needs",
            "missing_information": [],
            "created_at": "2026-11-27T10:00:00.000Z",
            "created_by": "7",
            "reviewed_by": None,
            "reviewed_at": None,
            "staff_values": None,
            "edited_by": None,
            "edited_at": None,
            "request_updated_at": REQUEST_TIMESTAMP,
            "safety_flags": [],
        }
        with (
            patch(
                "config.ai_review.fetch_request",
                return_value=record(emergency=emergency_flag()),
            ),
            patch("config.ai_review.fetch_suggestion", return_value=suggestion),
            patch("config.ai_review.decide_suggestion") as decide,
        ):
            response = self.client.post(
                reverse("suggestion-action", args=[1]),
                {
                    "action": "approve",
                    "suggestion_id": "12",
                    "expected_edited_at": "",
                    "confirm": "on",
                    "safety_confirm": "on",
                },
            )
        self.assertEqual(response.status_code, 302)
        self.assertIn(
            "Review and close the open emergency flag", messages_text(response)
        )
        decide.assert_not_called()

    def test_actions_are_available_after_the_flag_is_closed(self):
        closed = emergency_flag(
            status="escalated",
            closed_by="7",
            closed_at="2026-11-27T11:00:00.000Z",
            closed_for_revision=3,
            note="Fictional note.",
        )
        with (
            patch("config.views.fetch_request", return_value=record(emergency=closed)),
            patch("config.views.fetch_emergency_flags", return_value=[closed]),
        ):
            page = self.client.get(self.detail_url)
        self.assertFalse(page.context["emergency_open"])
        self.assertContains(page, "Save status")
        self.assertNotContains(
            page, "Possible emergency – urgent staff review required."
        )


class EmergencyApiValidationTests(SimpleTestCase):
    def legacy_record(self):
        return {
            key: value
            for key, value in record().items()
            if key not in ("emergency", "description_revision")
        }

    def test_legacy_request_without_emergency_fields_is_compatible(self):
        self.assertEqual(_validated_request(self.legacy_record())["id"], 1)

    def test_partial_emergency_fields_are_rejected(self):
        for value in (
            {**self.legacy_record(), "emergency": None},
            {**self.legacy_record(), "description_revision": 2},
        ):
            with self.subTest(value=value):
                with self.assertRaises(APIError):
                    _validated_request(value)

    def test_invalid_emergency_status_and_closed_shape_are_rejected(self):
        for flag in (
            emergency_flag(status="unknown"),
            emergency_flag(closed_by="7"),
            emergency_flag(status="escalated"),
        ):
            with self.subTest(flag=flag):
                with self.assertRaises(APIError):
                    _validated_request(record(emergency=flag))

    @patch("config.api.request_json")
    def test_close_payload_is_exactly_the_agreed_fields(self, request_json):
        request_json.return_value = emergency_flag(
            status="escalated",
            closed_by="7",
            closed_at="2026-11-27T11:00:00.000Z",
            closed_for_revision=3,
        )
        close_emergency_flag(None, 4, "escalated", "Note", REQUEST_TIMESTAMP)
        self.assertEqual(
            request_json.call_args.kwargs["payload"],
            {
                "outcome": "escalated",
                "note": "Note",
                "expected_request_updated_at": REQUEST_TIMESTAMP,
            },
        )

    @patch("config.api.request_json")
    def test_history_requires_count_and_allows_absent_note(self, request_json):
        request_json.return_value = {"count": 1, "results": [emergency_flag()]}
        self.assertEqual(fetch_emergency_flags(None, 1)[0]["status"], "open")
        request_json.return_value = {"count": 2, "results": [emergency_flag()]}
        with self.assertRaises(APIError):
            fetch_emergency_flags(None, 1)

    def test_ai_emergency_conflict_message_is_defined(self):
        from .ai_review import _error_message

        message = _error_message(APIError("emergency_review_required", "blocked", 409))
        self.assertIn("emergency flag", message)
        self.assertIn("approving", message)
