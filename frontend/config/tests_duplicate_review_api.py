"""Check the Django boundary with Flask's documented duplicate-review representation."""

from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from .api import APIError, APIUnavailable, RequestNotFound, fetch_request
from .duplicate_review_api import (
    fetch_duplicate_candidate,
    fetch_duplicate_candidates,
    fetch_duplicate_reviews,
    submit_duplicate_review,
)


SOURCE_VERSION = "  source/version+00:00  "
CANDIDATE_VERSION = "candidate/version+01:00"
TIMESTAMP = "2026-11-22T10:03:00.000Z"
REVIEW = {
    "id": 1,
    "request_id_low": 3,
    "request_id_high": 8,
    "version_low": CANDIDATE_VERSION,
    "version_high": SOURCE_VERSION,
    "decision": "accepted",
    "staff_user_id": "original-reviewer",
    "created_at": TIMESTAMP,
}
SUBMISSION = {
    "decision": "accepted",
    "candidate_request_id": 3,
    "expected_request_updated_at": SOURCE_VERSION,
    "expected_candidate_updated_at": CANDIDATE_VERSION,
}


class DuplicateReviewAPITests(SimpleTestCase):
    def setUp(self):
        self.user = Mock(pk=27)

    def test_candidate_envelope_verifies_source_and_unique_other_ids(self):
        row = {"id": 3, "updated_at": CANDIDATE_VERSION}
        envelope = {
            "request_id": 8,
            "request_updated_at": SOURCE_VERSION,
            "candidates": [row],
        }
        with patch("config.api.request_json", return_value=envelope) as read:
            self.assertEqual(fetch_duplicate_candidates(self.user, 8), envelope)
            self.assertEqual(
                read.call_args.args[1], "/api/requests/8/duplicate-candidates"
            )
            for changes in (
                {"request_id": True},
                {"request_id": 9},
                {"request_updated_at": "  "},
                {"candidates": None},
                {"candidates": [row, row]},
                {"candidates": [dict(row, resident_name="Private")]},
                {"candidates": [dict(row, id=8)]},
                {"candidates": [dict(row, id=False)]},
                {"candidates": [dict(row, id=2**63)]},
                {"candidates": [dict(row, updated_at=None)]},
                {"candidates": [dict(row, updated_at="x\u0000")]},
                {"candidates": [dict(row, updated_at="old\nversion")]},
                {"request_updated_at": "old\rversion"},
                {"candidates": [dict(row, updated_at="\ud800")]},
            ):
                with self.subTest(changes=changes), self.assertRaises(APIError):
                    read.return_value = {**envelope, **changes}
                    fetch_duplicate_candidates(self.user, 8)

    def test_candidate_detail_projects_only_display_fields(self):
        detail = {
            "id": 3,
            "updated_at": CANDIDATE_VERSION,
            "category": "welfare_visit",
            "status": "in_progress",
            "town_city": "Bolton",
            "created_at": TIMESTAMP,
        }
        response = {
            **detail,
            "resident_name": "Private",
            "phone_number": "+447700900001",
            "area": "Private area",
            "priority": "low",
            "description": "Private note",
        }
        with patch("config.api.request_json", return_value=response) as read:
            self.assertEqual(fetch_duplicate_candidate(self.user, 3), detail)
            self.assertEqual(read.call_args.args[1], "/api/requests/3")
            for changes in (
                {"id": 4},
                {"id": True},
                {"status": "invented"},
                {"category": "invented"},
                {"created_at": "invalid"},
                {"town_city": None},
                {"resident_name": "broken\ud800"},
                {"description": "broken\udc00"},
                {"latitude": 53.5},
            ):
                with self.subTest(changes=changes), self.assertRaises(APIError):
                    read.return_value = {**response, **changes}
                    fetch_duplicate_candidate(self.user, 3)
            read.side_effect = APIError("request_not_found", "private error", 404)
            with self.assertRaises(RequestNotFound):
                fetch_duplicate_candidate(self.user, 3)

    def test_source_detail_errors_omit_upstream_fields_and_messages(self):
        for error in (
            APIUnavailable("private transport diagnostics"),
            APIError(
                "invalid_request",
                "private SQL diagnostics",
                400,
                {"status": "private field value"},
            ),
            APIError("request_not_found", "private missing resident", 404),
        ):
            with (
                self.subTest(status=error.status),
                patch("config.api.request_json", side_effect=error),
                self.assertRaises(APIError) as result,
            ):
                fetch_request(self.user, 8)
            self.assertEqual(result.exception.status, error.status)
            self.assertNotIn("private", result.exception.message)
            self.assertEqual(result.exception.fields, {})

    def test_history_validates_membership_attribution_and_currentness(self):
        current = {**REVIEW, "is_current": True}
        past = {**current, "id": 2, "version_low": "older version", "is_current": False}
        envelope = {
            "request_id": 8,
            "request_updated_at": SOURCE_VERSION,
            "reviews": [current, past],
        }
        with patch("config.api.request_json", return_value=envelope) as read:
            self.assertEqual(fetch_duplicate_reviews(self.user, 8), envelope)
            for changes in (
                {"request_id_low": 9},
                {"request_id_high": 7},
                {"is_current": 1},
                {"version_high": "older than source"},
                {"version_low": " "},
                {"decision": []},
                {"created_at": "2025-19-01T00:00:00Z"},
                {"staff_user_id": ""},
                {"resident_name": "Private"},
            ):
                with self.subTest(changes=changes), self.assertRaises(APIError):
                    read.return_value = {
                        **envelope,
                        "reviews": [{**current, **changes}],
                    }
                    fetch_duplicate_reviews(self.user, 8)
            with self.assertRaises(APIError):
                read.return_value = {**envelope, "reviews": [current, current]}
                fetch_duplicate_reviews(self.user, 8)

    def test_new_and_replayed_decisions_confirm_exact_versions_in_both_orders(self):
        for source, candidate, low_version, high_version in (
            (8, 3, CANDIDATE_VERSION, SOURCE_VERSION),
            (3, 8, SOURCE_VERSION, CANDIDATE_VERSION),
        ):
            for decision in ("accepted", "rejected"):
                payload = {
                    **SUBMISSION,
                    "candidate_request_id": candidate,
                    "decision": decision,
                }
                for status in (200, 201):
                    row = {
                        **REVIEW,
                        "decision": decision,
                        "version_low": low_version,
                        "version_high": high_version,
                        "staff_user_id": "27" if status == 201 else "original-reviewer",
                    }
                    with (
                        self.subTest(source=source, status=status, decision=decision),
                        patch(
                            "config.duplicate_review_api.request_json",
                            return_value=(row, status),
                        ) as write,
                    ):
                        self.assertIs(
                            submit_duplicate_review(self.user, source, payload),
                            status == 201,
                        )
                        write.assert_called_once()
                        self.assertEqual(
                            write.call_args.args,
                            (self.user, f"/api/requests/{source}/duplicate-reviews"),
                        )
                        self.assertEqual(write.call_args.kwargs["method"], "POST")
                        self.assertEqual(write.call_args.kwargs["payload"], payload)

    def test_unverified_receipt_is_uncertain_and_never_retried(self):
        for row, status in (
            (REVIEW, 202),
            ({**REVIEW, "request_id_high": 9}, 200),
            ({**REVIEW, "version_low": SOURCE_VERSION}, 200),
            ({**REVIEW, "decision": "rejected"}, 200),
            (
                REVIEW,
                201,
            ),  # newly created decision attributed to a different staff user
            ({**REVIEW, "is_current": True}, 200),
        ):
            with (
                self.subTest(row=row, status=status),
                patch(
                    "config.duplicate_review_api.request_json",
                    return_value=(row, status),
                ) as write,
                self.assertRaises(APIError) as failure,
            ):
                submit_duplicate_review(self.user, 8, SUBMISSION)
            self.assertEqual(failure.exception.status, 502)
            write.assert_called_once()

    def test_invalid_submissions_are_refused_before_transport(self):
        with patch("config.duplicate_review_api.request_json") as write:
            for source, changes in (
                (True, {}),
                (0, {}),
                (2**63, {}),
                (8, {"candidate_request_id": "3"}),
                (8, {"candidate_request_id": 8}),
                (8, {"decision": {"accepted": True}}),
                (8, {"expected_request_updated_at": " "}),
                (8, {"expected_request_updated_at": "nonblank\n"}),
                (8, {"expected_candidate_updated_at": "\rnonblank"}),
                (8, {"expected_candidate_updated_at": None}),
                (8, {"staff_user_id": "27"}),
            ):
                with (
                    self.subTest(source=source, changes=changes),
                    self.assertRaises(APIError),
                ):
                    submit_duplicate_review(
                        self.user, source, {**SUBMISSION, **changes}
                    )
            write.assert_not_called()
