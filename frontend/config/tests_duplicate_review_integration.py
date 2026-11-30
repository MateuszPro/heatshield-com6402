"""Review the displayed pair through Django sessions and the real Flask API."""

import json
import sqlite3
from contextlib import closing
from html.parser import HTMLParser
from unittest.mock import patch
from urllib.parse import urlsplit

import jwt
from django.conf import settings
from django.test import Client
from django.urls import reverse

from .api_tokens import issue_booking_token, issue_request_token
from .tests_integration import BookingInterfaceFixture


class ReviewFormInputs(HTMLParser):
    """Read the actual hidden values and CSRF token from a rendered review form."""

    def __init__(self, page, action):
        super().__init__()
        self.action = action
        self.active = False
        self.fields = {}
        self.feed(page.content.decode(page.charset))

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form":
            self.active = attrs.get("action") == self.action
        if self.active and tag == "input" and attrs.get("type") == "hidden":
            self.fields[attrs["name"]] = attrs["value"]

    def handle_endtag(self, tag):
        if tag == "form":
            self.active = False


class DuplicateReviewIntegrationTests(BookingInterfaceFixture):
    def setUp(self):
        super().setUp()
        self.api = self.flask.test_client()
        self.headers = {
            "Authorization": f"Bearer {issue_request_token(self.request_creator)}"
        }
        self.source, self.candidate = self.records[:2]
        self.detail = reverse("request-detail", args=[self.source["id"]])
        self.action = reverse("duplicate-review-action", args=[self.source["id"]])
        self.candidate_path = f"/api/requests/{self.candidate['id']}"
        self.client = Client(enforce_csrf_checks=True)
        self.client.force_login(self.request_creator)
        self.transport = self.enterContext(
            patch(
                "urllib.request.OpenerDirector.open", side_effect=self.flask_transport
            )
        )

    def change_candidate(self, **fields):
        updated = self.api.patch(self.candidate_path, headers=self.headers, json=fields)
        self.assertEqual(updated.status_code, 200)
        self.candidate = updated.json

    def displayed_form(self):
        page = self.client.get(self.detail)
        self.assertContains(page, "Possible Duplicate Requests")
        form = ReviewFormInputs(page, self.action).fields
        self.assertEqual(form["candidate_request_id"], str(self.candidate["id"]))
        self.assertEqual(form["expected_request_updated_at"], self.source["updated_at"])
        self.assertEqual(
            form["expected_candidate_updated_at"], self.candidate["updated_at"]
        )
        self.assertIn("csrfmiddlewaretoken", form)
        return form

    def decide(self, form, decision):
        return self.client.post(
            self.action, {**form, "decision": decision, "confirm": "on"}, follow=True
        )

    def history(self):
        response = self.api.get(
            f"/api/requests/{self.source['id']}/duplicate-reviews", headers=self.headers
        )
        self.assertEqual(response.status_code, 200)
        return response.json["reviews"]

    def operational_rows(self):
        with closing(sqlite3.connect(self.flask.config["DATABASE"])) as db:
            return (
                db.execute("SELECT * FROM support_requests ORDER BY id").fetchall(),
                db.execute("SELECT * FROM bookings ORDER BY id").fetchall(),
                db.execute("SELECT * FROM cooling_centres ORDER BY id").fetchall(),
            )

    def review_audits(self):
        with closing(sqlite3.connect(self.flask.config["DATABASE"])) as db:
            return db.execute(
                "SELECT entity_type, entity_id, staff_user_id, after_json "
                "FROM audit_logs WHERE action = 'duplicate.reviewed' ORDER BY id"
            ).fetchall()

    def assert_scoped_token(self, request, page, permission, staff):
        token = request.get_header("Authorization").removeprefix("Bearer ")
        claims = jwt.decode(
            token,
            settings.HEATSHIELD_API_JWT_SECRET,
            algorithms=["HS256"],
            audience="heatshield-flask",
            issuer="heatshield-django",
        )
        self.assertEqual(claims["sub"], str(staff.pk))
        self.assertEqual(claims["permissions"], [permission])
        self.assertEqual(claims["exp"] - claims["iat"], 300)
        self.assertNotContains(page, token)

    def test_acceptance_preserves_both_requests_and_their_active_bookings(self):
        self.change_candidate(
            resident_name="CASEY EXAMPLE",
            phone_number="(07700)-900123",
            town_city="BOLTON",
            status="in_progress",
            description="Private candidate narrative",
        )
        bookings = {"Authorization": f"Bearer {issue_booking_token(self.ai_booker)}"}
        self.add_destination_centre()
        for record, centre_id in ((self.source, 1), (self.candidate, 4)):
            booked = self.api.post(
                "/api/bookings",
                headers=bookings,
                json={"request_id": record["id"], "centre_id": centre_id},
            )
            self.assertEqual(booked.status_code, 201)
        before = self.operational_rows()
        candidate_detail = reverse("request-detail", args=[self.candidate["id"]])
        page = self.client.get(self.detail)
        self.assertContains(page, candidate_detail)
        self.assertNotContains(page, "Private candidate narrative")
        form = self.displayed_form()
        saved = self.decide(form, "accepted")
        (write,) = [request for request in self.outgoing if request.method == "POST"]
        self.assert_scoped_token(write, saved, "requests:write", self.request_creator)
        self.assertContains(saved, "Accepted")
        self.assertContains(saved, "Current")
        self.assertNotContains(saved, "Accept Match")
        self.assertIn("no-store", saved["Cache-Control"])
        self.assertEqual(self.operational_rows(), before)
        (review,) = self.history()
        self.assertEqual(review["decision"], "accepted")
        self.assertEqual(review["staff_user_id"], str(self.request_creator.pk))
        self.assertContains(saved, f"Staff ID {review['staff_user_id']}")
        self.assertContains(saved, f'datetime="{review["created_at"]}"')
        self.assertEqual(
            (review["version_low"], review["version_high"]),
            (self.source["updated_at"], self.candidate["updated_at"]),
        )
        (audit,) = self.review_audits()
        self.assertEqual(
            audit[:3], ("duplicate_review", review["id"], review["staff_user_id"])
        )
        self.assertEqual(
            json.loads(audit[3]),
            {
                "request_id_low": self.source["id"],
                "request_id_high": self.candidate["id"],
                "decision": "accepted",
            },
        )
        counterpart = self.client.get(candidate_detail)
        self.assertContains(counterpart, self.detail)
        self.assertContains(counterpart, "Accepted")
        self.assertNotContains(counterpart, "Reject Match")

    def test_stale_version_is_reconsidered_and_historical_decision_is_private(self):
        original = self.displayed_form()
        self.change_candidate(priority="urgent")
        stale = self.decide(original, "accepted")
        self.assertContains(stale, "A request changed")
        self.assertEqual(self.history(), [])
        fresh = self.displayed_form()
        rejected = self.decide(fresh, "rejected")
        self.assertContains(rejected, "Rejected")
        self.assertContains(rejected, "Current")
        # The existing Django status editor redirects to the same details page.
        # Its next GET must reflect the changed version on both duplicate reads.
        requeued = self.client.post(
            self.detail,
            {
                "status": "in_progress",
                "csrfmiddlewaretoken": fresh["csrfmiddlewaretoken"],
            },
            follow=True,
        )
        self.assertContains(requeued, "Historical")
        self.assertContains(requeued, "Accept Match")
        self.assertEqual([review["is_current"] for review in self.history()], [False])
        deleted = self.api.delete(self.candidate_path, headers=self.headers)
        self.assertEqual(deleted.status_code, 204)
        survived = self.client.get(self.detail)
        self.assertNotContains(
            survived, reverse("request-detail", args=[self.candidate["id"]])
        )
        self.assertNotContains(survived, "Historical")
        self.assertNotContains(survived, "Reject Match")
        self.assertEqual(self.history(), [])
        self.assertEqual(len(self.review_audits()), 1)

    def test_replay_and_conflicting_staff_decision_do_not_append_another_audit(self):
        form = self.displayed_form()
        self.decide(form, "rejected")
        # A second editor still has a copy of the first version pair open.
        self.client.force_login(self.ai_booker)
        form["csrfmiddlewaretoken"] = self.client.cookies["csrftoken"].value
        replay = self.decide(form, "rejected")
        self.assertContains(replay, "This decision was already recorded.")
        conflict = self.decide(form, "accepted")
        self.assertContains(conflict, "A different decision was already recorded")
        (stored,) = self.history()
        self.assertEqual(stored["staff_user_id"], str(self.request_creator.pk))
        self.assertEqual(stored["decision"], "rejected")
        self.assertEqual(len(self.review_audits()), 1)

    def test_lost_commit_response_is_not_retried_and_history_reconciles_it(self):
        form = self.displayed_form()
        attempts = []

        def lose_receipt(outgoing, timeout):
            response = self.flask_transport(outgoing, timeout)
            if outgoing.method == "POST":
                attempts.append(json.loads(outgoing.data))
                self.assertEqual(response.status, 201)
                response.close()
                raise TimeoutError("fictional private transport detail")
            return response

        self.transport.side_effect = lose_receipt
        page = self.decide(form, "accepted")
        self.assertContains(page, "The decision may have been recorded.")
        self.assertNotContains(page, "Match accepted.")
        self.assertNotContains(page, "fictional private transport detail")
        self.assertEqual(
            attempts,
            [
                {
                    "candidate_request_id": self.candidate["id"],
                    "decision": "accepted",
                    "expected_request_updated_at": form["expected_request_updated_at"],
                    "expected_candidate_updated_at": form[
                        "expected_candidate_updated_at"
                    ],
                }
            ],
        )
        self.assertEqual(len(self.review_audits()), 1)
        refreshed = self.client.get(self.detail)
        self.assertContains(refreshed, "Accepted")
        self.assertNotContains(refreshed, "Accept Match")

    def test_edit_during_candidate_lookup_suppresses_stale_decision_controls(self):
        def edit_before_detail(outgoing, timeout):
            if urlsplit(outgoing.full_url).path == self.candidate_path:
                self.change_candidate(
                    priority="urgent", description="New private details"
                )
            return self.flask_transport(outgoing, timeout)

        self.transport.side_effect = edit_before_detail
        page = self.client.get(self.detail)
        self.assertNotContains(page, "Accept Match")
        self.assertNotContains(page, "New private details")
        self.assertEqual(ReviewFormInputs(page, self.action).fields, {})
        self.transport.side_effect = self.flask_transport
        self.displayed_form()

    def test_request_viewer_reads_both_endpoints_with_no_audit_or_write_access(self):
        self.client.force_login(self.editor)  # Booking editor with request-read access.
        page = self.client.get(self.detail)
        self.assertContains(
            page, reverse("request-detail", args=[self.candidate["id"]])
        )
        self.assertNotContains(page, "Accept Match")
        calls = [req for req in self.outgoing if "/duplicate-" in req.full_url]
        self.assertCountEqual(
            [urlsplit(req.full_url).path.split("/")[-1] for req in calls],
            ["duplicate-candidates", "duplicate-reviews"],
        )
        for req in calls:
            self.assert_scoped_token(req, page, "requests:read", self.editor)

    def test_source_deleted_while_loading_history_discards_all_resident_details(self):
        source_path = f"/api/requests/{self.source['id']}"

        def delete_before_history(outgoing, timeout):
            if urlsplit(outgoing.full_url).path == source_path + "/duplicate-reviews":
                # Both request records have already been read in this page load.
                reads = [urlsplit(req.full_url).path for req in self.outgoing]
                self.assertIn(source_path, reads)
                self.assertIn(self.candidate_path, reads)
                deleted = self.api.delete(source_path, headers=self.headers)
                self.assertEqual(deleted.status_code, 204)
            return self.flask_transport(outgoing, timeout)

        self.transport.side_effect = delete_before_history
        page = self.client.get(self.detail)
        self.assertContains(page, "Support request not found.", status_code=404)
        for private_value in (
            self.source["resident_name"],
            self.source["phone_number"],
            reverse("request-detail", args=[self.candidate["id"]]),
            "Accept Match",
            "Save status",
        ):
            self.assertNotContains(page, private_value, status_code=404)
        self.assertIn("no-store", page["Cache-Control"])
