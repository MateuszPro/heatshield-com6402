"""Centre workspace permissions, forms, confirmations and transport contracts."""

import json
import sqlite3
import tempfile
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.response import addinfourl
from contextlib import ExitStack, closing
from unittest.mock import patch

import jwt
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied
from django.test import Client, SimpleTestCase, TestCase, override_settings

from . import api, api_tokens, forms
from .api import APIError, APIUnavailable


MANAGERS = "HeatShield Centre Managers"
VIEWERS = "HeatShield Booking Viewers"
EDITORS = "HeatShield Booking Editors"


def centre(**values):
    return {
        "id": 7,
        "name": "Fictional Centre",
        "capacity": 10,
        "area": "Test Ward",
        "opening_hours": "09:00-18:00",
        "is_open": False,
        "available_places": 0,
        "is_archived": False,
        **values,
    }


@override_settings(
    HEATSHIELD_API_JWT_SECRET="fictional-centre-management-token-key-123456789"
)
class CentrePermissionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_user(
            username="fictional_centre_manager",
            is_staff=True,
        )
        cls.staff.groups.add(Group.objects.create(name=MANAGERS))

    def claims(self, token):
        return jwt.decode(
            token,
            settings.HEATSHIELD_API_JWT_SECRET,
            algorithms=["HS256"],
            issuer="heatshield-django",
            audience="heatshield-flask",
        )

    def test_general_issuer_grants_only_explicit_centre_permission(self):
        claims = self.claims(api_tokens.issue_api_token(self.staff))
        self.assertEqual(claims["permissions"], ["centres:write"])
        self.assertEqual(claims["sub"], str(self.staff.pk))
        self.assertEqual(claims["exp"] - claims["iat"], 300)
        with self.assertRaises(PermissionDenied):
            api_tokens.issue_booking_token(self.staff)
        with self.assertRaises(PermissionDenied):
            api_tokens.issue_request_token(self.staff)

    def test_scoped_issuer_does_not_leak_other_group_permissions(self):
        self.staff.groups.add(Group.objects.create(name=EDITORS))
        self.staff.groups.add(Group.objects.create(name="HeatShield Request Editors"))
        self.assertTrue(hasattr(api_tokens, "issue_centre_token"))
        claims = self.claims(api_tokens.issue_centre_token(self.staff))
        self.assertEqual(claims["permissions"], ["centres:write"])

    def test_nonmanager_and_inactive_accounts_are_refused(self):
        self.assertTrue(hasattr(api_tokens, "issue_centre_token"))
        self.staff.groups.clear()
        self.staff.groups.add(Group.objects.create(name=EDITORS))
        self.staff.is_superuser = True
        with self.assertRaises(PermissionDenied):
            api_tokens.issue_centre_token(self.staff)
        self.staff.groups.add(Group.objects.get(name=MANAGERS))
        self.staff.is_active = False
        with self.assertRaises(PermissionDenied):
            api_tokens.issue_centre_token(self.staff)


class CentreFormTests(SimpleTestCase):
    def form(self, **changes):
        self.assertTrue(hasattr(forms, "CentreForm"))
        return forms.CentreForm(
            {
                "name": "  Fictional Centre  ",
                "capacity": "10",
                "area": "  Test Ward  ",
                "opens_at": "09:00",
                "closes_at": "18:00",
                **changes,
            }
        )

    def test_form_normalises_fields_and_uses_native_time_inputs(self):
        form = self.form()
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(
            form.api_values(),
            {
                "name": "Fictional Centre",
                "capacity": 10,
                "area": "Test Ward",
                "opening_hours": "09:00-18:00",
            },
        )
        self.assertIn('type="time"', str(form["opens_at"]))
        self.assertIn('type="time"', str(form["closes_at"]))

    def test_overnight_equal_and_blank_time_pairs(self):
        for opens, closes, expected in (
            ("22:00", "06:00", "22:00-06:00"),
            ("09:00", "09:00", "09:00-09:00"),
            ("", "", None),
        ):
            with self.subTest(opens=opens, closes=closes):
                form = self.form(opens_at=opens, closes_at=closes, area="")
                self.assertTrue(form.is_valid(), form.errors)
                self.assertEqual(form.api_values()["opening_hours"], expected)
                self.assertIsNone(form.api_values()["area"])

    def test_half_pairs_and_invalid_fields_are_rejected(self):
        for values, field in (
            ({"name": " "}, "name"),
            ({"name": "x" * 101}, "name"),
            ({"name": "bad\x00value"}, "name"),
            ({"area": "bad\ud800"}, "area"),
            ({"capacity": "-1"}, "capacity"),
            ({"capacity": "1.5"}, "capacity"),
            ({"capacity": "9223372036854775808"}, "capacity"),
            ({"opens_at": "24:00"}, "opens_at"),
            ({"opens_at": "09:00:01"}, "opens_at"),
            ({"closes_at": ""}, "closes_at"),
        ):
            with self.subTest(field=field, values=ascii(values)):
                form = self.form(**values)
                self.assertFalse(form.is_valid())
                self.assertIn(field, form.errors)


class CentreWorkspaceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model()
        groups = {
            name: Group.objects.create(name=name)
            for name in (MANAGERS, VIEWERS, EDITORS)
        }
        cls.manager = users.objects.create_user(
            username="centre_manager", is_staff=True
        )
        cls.manager.groups.add(groups[MANAGERS], groups[VIEWERS])
        cls.manager_only = users.objects.create_user(
            username="manager_only", is_staff=True
        )
        cls.manager_only.groups.add(groups[MANAGERS])
        cls.viewer = users.objects.create_user(username="centre_viewer", is_staff=True)
        cls.viewer.groups.add(groups[VIEWERS])
        cls.editor = users.objects.create_user(username="booking_editor", is_staff=True)
        cls.editor.groups.add(groups[EDITORS])

    def setUp(self):
        self.client.force_login(self.manager)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.listing = self.stack.enter_context(
            patch("config.views.get_cooling_centres", return_value=[centre()])
        )
        self.active = self.stack.enter_context(
            patch("config.views.fetch_active_bookings", return_value=[])
        )
        self.stack.enter_context(
            patch("config.views.fetch_reassignment_bookings", return_value=[])
        )
        self.detail = self.stack.enter_context(
            patch("config.views.fetch_centre", return_value=centre(), create=True)
        )
        self.create = self.stack.enter_context(
            patch(
                "config.views.create_centre",
                return_value=centre(is_open=True, available_places=10),
                create=True,
            )
        )
        self.update = self.stack.enter_context(
            patch("config.views.update_centre", return_value=centre(), create=True)
        )
        self.reopen = self.stack.enter_context(
            patch(
                "config.views.reopen_centre",
                return_value=centre(is_open=True, available_places=10),
                create=True,
            )
        )
        self.archive = self.stack.enter_context(
            patch("config.views.archive_centre", return_value=None, create=True)
        )
        self.data = {
            "name": "Fictional Centre",
            "capacity": "10",
            "area": "Test Ward",
            "opens_at": "09:00",
            "closes_at": "18:00",
        }

    def test_request_navigation_on_centre_pages_respects_request_permissions(self):
        groups = [
            Group.objects.create(name=name)
            for name in (
                api_tokens.REQUEST_VIEWERS_GROUP,
                api_tokens.REQUEST_EDITORS_GROUP,
            )
        ]
        for group in (None, *groups):
            self.manager.groups.remove(*groups)
            if group is not None:
                self.manager.groups.add(group)
            for path in (
                "/centres/new/",
                "/centres/7/edit/",
                "/centres/7/reopen/",
                "/centres/7/archive/",
            ):
                for method, status in (("get", 200), ("post", 400)):
                    with self.subTest(group=group, path=path, method=method):
                        response = getattr(self.client, method)(path)
                        self.assertEqual(response.status_code, status)
                        if group is None:
                            self.assertNotContains(
                                response, 'href="/requests/"', status_code=status
                            )
                        else:
                            self.assertContains(
                                response, 'href="/requests/"', status_code=status
                            )
                            self.assertContains(
                                response, "Support requests", status_code=status
                            )
        self.create.assert_not_called()
        self.update.assert_not_called()
        self.reopen.assert_not_called()
        self.archive.assert_not_called()

    def test_request_navigation_survives_centre_api_errors(self):
        for name in (
            api_tokens.REQUEST_VIEWERS_GROUP,
            api_tokens.REQUEST_EDITORS_GROUP,
        ):
            group = Group.objects.create(name=name)
            self.manager.groups.add(group)
            for error in (
                APIError("centre_not_found", "private", 404),
                APIUnavailable(),
            ):
                self.detail.side_effect = error
                for operation in ("edit", "reopen", "archive"):
                    with self.subTest(
                        group=name, error=error.status, operation=operation
                    ):
                        response = self.client.get(f"/centres/7/{operation}/")
                        self.assertContains(
                            response, 'href="/requests/"', status_code=error.status
                        )
                        self.assertContains(
                            response, "Support requests", status_code=error.status
                        )
            self.manager.groups.remove(group)

    def test_manager_controls_are_independent_of_booking_write(self):
        response = self.client.get("/centres/")
        self.assertContains(response, "Add centre")
        self.assertContains(response, "Edit centre")
        self.assertContains(response, "Reopen centre")
        self.assertContains(response, "Archive centre")
        self.assertNotContains(response, "Confirm booking")
        self.assertNotContains(response, "Close centre")

    def test_reassignment_table_handles_a_missing_centre_and_an_open_full_centre(self):
        self.client.force_login(self.viewer)
        self.listing.return_value = [centre(is_open=True, available_places=0)]
        flagged = [
            {"id": 23, "request_id": 40, "centre_id": 7, "needs_reassignment": True},
            {"id": 24, "request_id": 41, "centre_id": 9, "needs_reassignment": True},
        ]
        with patch("config.views.fetch_reassignment_bookings", return_value=flagged):
            page = self.client.get("/centres/")
        self.assertContains(page, '<th scope="col">Current centre</th>', html=True)
        self.assertContains(page, '<th scope="col">Centre status</th>', html=True)
        self.assertNotContains(page, '<th scope="col">Closed centre</th>', html=True)
        self.assertContains(
            page,
            "Closing a centre flags its active bookings. Reopening clears the flags "
            "on active bookings still assigned to that centre.",
        )
        self.assertContains(
            page,
            '<tr><td data-label="Booking"><strong>Booking #23</strong></td>'
            '<td data-label="Support request">Request #40</td>'
            '<td data-label="Current centre">Fictional Centre</td>'
            '<td data-label="Centre status"><span class="request-badge centre-status-open">Open</span></td></tr>',
            html=True,
        )
        self.assertContains(
            page,
            '<tr><td data-label="Booking"><strong>Booking #24</strong></td>'
            '<td data-label="Support request">Request #41</td>'
            '<td data-label="Current centre">Centre #9</td>'
            '<td data-label="Centre status"><span class="text-secondary">Unavailable</span></td></tr>',
            html=True,
        )

    def test_viewer_and_booking_editor_do_not_receive_centre_management_controls(self):
        for user in (self.viewer, self.editor):
            self.client.force_login(user)
            response = self.client.get("/centres/")
            self.assertNotContains(response, "Add centre")
            self.assertNotContains(response, "Edit centre")
            for path in (
                "/centres/new/",
                "/centres/7/edit/",
                "/centres/7/reopen/",
                "/centres/7/archive/",
            ):
                self.assertEqual(self.client.get(path).status_code, 403)
                self.assertEqual(self.client.post(path, self.data).status_code, 403)
        self.create.assert_not_called()
        self.update.assert_not_called()
        self.reopen.assert_not_called()
        self.archive.assert_not_called()

    def test_manager_requires_explicit_booking_read_workspace_membership(self):
        self.client.force_login(self.manager_only)
        for path in (
            "/centres/",
            "/centres/new/",
            "/centres/7/edit/",
            "/centres/7/reopen/",
            "/centres/7/archive/",
        ):
            self.assertEqual(self.client.get(path).status_code, 403)
        self.listing.assert_not_called()
        self.create.assert_not_called()

    def test_create_form_and_successful_post_redirect(self):
        response = self.client.get("/centres/new/")
        self.assertTemplateUsed(response, "centre_form.html")
        self.assertContains(response, "heatshield.css")
        self.assertContains(response, "csrfmiddlewaretoken")
        response = self.client.post("/centres/new/", self.data)
        self.assertRedirects(response, "/centres/", fetch_redirect_response=False)
        self.assertEqual(
            self.create.call_args.args[1],
            {
                "name": "Fictional Centre",
                "capacity": 10,
                "area": "Test Ward",
                "opening_hours": "09:00-18:00",
            },
        )

    def edit_data(self):
        response = self.client.get("/centres/7/edit/")
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "centre_form.html")
        return {**self.data, "baseline": response.context["form"]["baseline"].value()}

    def test_edit_sends_only_changed_fields_and_preserves_untouched_concurrent_values(
        self,
    ):
        data = self.edit_data()
        self.detail.return_value = centre(name="Another staff edit")
        response = self.client.post(
            "/centres/7/edit/", {**data, "capacity": "12", "area": ""}
        )
        self.assertRedirects(response, "/centres/", fetch_redirect_response=False)
        self.assertEqual(self.update.call_args.args[2], {"capacity": 12, "area": None})

    def test_unchanged_form_does_not_send_an_empty_patch(self):
        data = self.edit_data()
        self.assertEqual(self.client.post("/centres/7/edit/", data).status_code, 302)
        self.update.assert_not_called()

    def test_edit_rejects_tampered_or_missing_baseline(self):
        for baseline in ("", "invented"):
            self.assertEqual(
                self.client.post(
                    "/centres/7/edit/", {**self.data, "baseline": baseline}
                ).status_code,
                400,
            )
        self.update.assert_not_called()

    def test_validation_and_capacity_conflicts_keep_entered_values(self):
        response = self.client.post("/centres/new/", {**self.data, "name": ""})
        self.assertEqual(response.status_code, 400)
        self.create.assert_not_called()
        data = self.edit_data()
        self.update.side_effect = APIError(
            "centre_capacity_conflict", "Private upstream text", 409
        )
        response = self.client.post("/centres/7/edit/", {**data, "capacity": "2"})
        self.assertContains(response, "active bookings", status_code=409)
        self.assertContains(response, 'value="2"', status_code=409)
        self.assertNotContains(response, "Private upstream text", status_code=409)

    def test_uncertain_create_and_edit_are_not_automatically_retried(self):
        self.create.side_effect = APIUnavailable()
        response = self.client.post("/centres/new/", self.data)
        self.assertRedirects(response, "/centres/", fetch_redirect_response=False)
        self.assertEqual(self.create.call_count, 1)
        self.assertTrue(
            any(
                "could not be confirmed" in str(message)
                for message in response.wsgi_request._messages
            )
        )
        data = self.edit_data()
        self.update.side_effect = APIUnavailable()
        response = self.client.post("/centres/7/edit/", {**data, "capacity": "12"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.update.call_count, 1)
        for operation, mocked in (("reopen", self.reopen), ("archive", self.archive)):
            mocked.side_effect = APIUnavailable()
            response = self.client.post(f"/centres/7/{operation}/", {"confirm": "on"})
            self.assertEqual(response.status_code, 302)
            mocked.assert_called_once()

    def test_reopen_and_archive_require_explicit_confirmation(self):
        for operation, text, mocked in (
            ("reopen", "reassignment flags", self.reopen),
            ("archive", "Historical bookings", self.archive),
        ):
            response = self.client.get(f"/centres/7/{operation}/")
            self.assertContains(response, text)
            self.assertContains(response, "csrfmiddlewaretoken")
            self.assertEqual(
                self.client.post(f"/centres/7/{operation}/", {}).status_code, 400
            )
            mocked.assert_not_called()
            self.assertEqual(
                self.client.post(
                    f"/centres/7/{operation}/", {"confirm": "on"}
                ).status_code,
                302,
            )
            mocked.assert_called_once()

    def test_archival_is_not_presented_as_safe_when_occupancy_unknown_or_active(self):
        self.listing.return_value = [centre(can_archive=True)]
        self.active.side_effect = APIUnavailable()
        response = self.client.get("/centres/")
        self.assertNotContains(response, "Archive centre")
        self.assertEqual(self.client.get("/centres/7/archive/").status_code, 503)
        self.assertEqual(
            self.client.post("/centres/7/archive/", {"confirm": "on"}).status_code, 503
        )
        self.archive.assert_not_called()
        self.active.side_effect = None
        self.active.return_value = [{"centre_id": 7}]
        self.assertNotContains(self.client.get("/centres/"), "Archive centre")
        self.assertEqual(
            self.client.post("/centres/7/archive/", {"confirm": "on"}).status_code, 409
        )
        self.archive.assert_not_called()

    def test_archived_filter_cards_have_no_mutation_controls(self):
        self.listing.return_value = [centre(is_archived=True)]
        response = self.client.get("/centres/?archived=true")
        self.assertContains(response, "Archived")
        self.listing.assert_called_once_with(self.manager, archived=True)
        for label in (
            "Edit centre",
            "Reopen centre",
            "Archive centre",
            "Close centre",
            "Confirm booking",
        ):
            self.assertNotContains(response, label)
        for query in ("archived=maybe", "archived=true&archived=false"):
            self.assertEqual(self.client.get("/centres/?" + query).status_code, 400)

    def test_archived_detail_rejects_edit_and_reopen(self):
        self.detail.return_value = centre(is_archived=True)
        for operation in ("edit", "reopen"):
            self.assertEqual(
                self.client.get(f"/centres/7/{operation}/").status_code, 409
            )
        self.update.assert_not_called()
        self.reopen.assert_not_called()

    def test_csrf_is_required_for_all_centre_writes(self):
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.manager)
        for path in (
            "/centres/new/",
            "/centres/7/edit/",
            "/centres/7/reopen/",
            "/centres/7/archive/",
        ):
            self.assertEqual(csrf_client.post(path, self.data).status_code, 403)
        self.create.assert_not_called()
        self.update.assert_not_called()
        self.reopen.assert_not_called()
        self.archive.assert_not_called()

    def test_missing_and_unavailable_details_are_reported_without_controls(self):
        for error in (APIError("centre_not_found", "private", 404), APIUnavailable()):
            self.detail.side_effect = error
            response = self.client.get("/centres/7/edit/")
            self.assertEqual(response.status_code, error.status)
            self.assertNotContains(response, "Save centre", status_code=error.status)


class ReassignmentDestinationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.editor = get_user_model().objects.create_user(
            username="reassignment_editor", is_staff=True
        )
        cls.editor.groups.add(Group.objects.create(name=EDITORS))

    def setUp(self):
        self.client.force_login(self.editor)
        self.listing = self.enterContext(
            patch(
                "config.views.get_cooling_centres",
                return_value=[
                    centre(
                        id=1, name="Reopened centre", is_open=True, available_places=1
                    ),
                    centre(
                        id=2, name="Other open centre", is_open=True, available_places=2
                    ),
                    centre(id=3, name="Closed centre"),
                    centre(id=4, name="Full centre", is_open=True),
                ],
            )
        )
        self.enterContext(
            patch(
                "config.views.fetch_reassignment_bookings",
                return_value=[
                    {"id": 11, "request_id": 31, "centre_id": 1},
                    {"id": 12, "request_id": 32, "centre_id": 2},
                    {"id": 13, "request_id": 33, "centre_id": 3},
                    {"id": 14, "request_id": 34, "centre_id": 4},
                ],
            )
        )
        self.enterContext(patch("config.views.fetch_active_bookings", return_value=[]))
        self.move = self.enterContext(
            patch("config.views.reassign_booking", return_value={"id": 11})
        )

    def refresh(self, booking_id, **extra):
        return self.client.post(
            "/centres/",
            {
                "action": "show_destinations",
                "booking_id": booking_id,
                **extra,
            },
        )

    def test_server_renders_booking_specific_destinations_without_javascript(self):
        page = self.client.get("/centres/")
        form = page.context["reassignment_form"]
        self.assertEqual(
            list(form.fields["new_centre_id"].choices),
            [("", "Select a destination centre")],
        )
        self.assertContains(page, 'value="show_destinations"')
        self.assertContains(page, 'name="booking_id"')
        self.assertContains(page, 'name="new_centre_id"')
        for booking_id, centre_id in ((11, 1), (12, 2), (13, 3)):
            self.assertContains(
                page, f'<option value="{booking_id}" data-current-centre="{centre_id}">'
            )
        self.assertContains(page, "<template data-reassignment-destinations>")
        self.assertContains(page, "config/reassignment.js")
        for booking_id, expected in (("11", ["2"]), ("12", ["1"]), ("13", ["1", "2"])):
            with self.subTest(booking=booking_id):
                page = self.refresh(booking_id, new_centre_id="2")
                self.assertEqual(page.status_code, 200)
                form = page.context["reassignment_form"]
                self.assertFalse(form.errors)
                self.assertEqual(form["booking_id"].value(), booking_id)
                self.assertFalse(form["new_centre_id"].value())
                self.assertEqual(
                    [
                        value
                        for value, _ in form.fields["new_centre_id"].choices
                        if value
                    ],
                    expected,
                )
        self.move.assert_not_called()

    def test_current_centre_is_rejected_with_precise_message_even_if_closed_or_full(
        self,
    ):
        for booking_id, current_id in (("11", "1"), ("13", "3"), ("14", "4")):
            with self.subTest(booking=booking_id):
                page = self.client.post(
                    "/centres/",
                    {
                        "action": "reassign_booking",
                        "booking_id": booking_id,
                        "new_centre_id": current_id,
                    },
                )
                self.assertContains(
                    page,
                    "Choose a different destination. This booking is already at that centre.",
                    status_code=400,
                )
                self.assertNotContains(
                    page, "This booking is no longer eligible", status_code=400
                )
        self.move.assert_not_called()

    def test_only_current_centre_has_space(self):
        self.listing.return_value = self.listing.return_value[:1]
        page = self.refresh("11")
        self.assertContains(
            page, "No alternative destination has places available for this booking."
        )
        form = page.context["reassignment_form"]
        self.assertEqual(len(form.fields["new_centre_id"].choices), 1)
        self.assertIn("disabled", form.fields["new_centre_id"].widget.attrs)
        self.assertContains(page, "data-reassign-submit disabled")
        self.move.assert_not_called()

    def test_valid_direct_post_rechecks_the_pair_and_moves_once(self):
        page = self.client.post(
            "/centres/",
            {
                "action": "reassign_booking",
                "booking_id": "11",
                "new_centre_id": "2",
            },
        )
        self.assertRedirects(page, "/centres/", fetch_redirect_response=False)
        self.move.assert_called_once_with(self.editor, 11, 2)

    def test_ambiguous_submissions_and_unknown_refresh_do_not_move(self):
        payload = {
            "action": "reassign_booking",
            "booking_id": "11",
            "new_centre_id": "2",
        }
        for changes in (
            {"action": ["show_destinations", "reassign_booking"]},
            {"booking_id": ["12", "11"]},
            {"new_centre_id": ["1", "2"]},
            {"action": "show_destinations", "booking_id": "99"},
        ):
            with self.subTest(changes=changes):
                self.assertEqual(
                    self.client.post("/centres/", {**payload, **changes}).status_code,
                    400,
                )
        self.move.assert_not_called()

    def test_flask_conflict_after_selection_preserves_reason(self):
        for message, expected in (
            (
                "Choose a different cooling centre.",
                forms.ReassignmentForm.same_centre_error,
            ),
            (
                "Only an active booking flagged for reassignment can be moved.",
                "This booking is no longer eligible",
            ),
        ):
            with self.subTest(message=message):
                self.move.side_effect = APIError("invalid_reassignment", message, 409)
                response = self.client.post(
                    "/centres/",
                    {
                        "action": "reassign_booking",
                        "booking_id": "11",
                        "new_centre_id": "2",
                    },
                )
                self.assertContains(response, expected, status_code=409)


@override_settings(HEATSHIELD_FLASK_API_URL="http://127.0.0.1:5000")
class CentreClientTests(SimpleTestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.issue = self.stack.enter_context(
            patch(
                "config.api.issue_centre_token",
                return_value="fictional-token",
                create=True,
            )
        )
        self.booking = self.stack.enter_context(
            patch("config.api.issue_booking_token", return_value="fictional-read-token")
        )
        self.opener = self.stack.enter_context(patch("config.api.build_opener"))
        self.response = (
            self.opener.return_value.open.return_value.__enter__.return_value
        )
        self.response.status = 200
        self.response.read.return_value = json.dumps(centre()).encode()

    def test_centre_writes_use_scoped_token_and_expected_http_methods(self):
        self.assertTrue(hasattr(api, "create_centre"))
        for function, method, suffix, code, args, body in (
            (
                api.create_centre,
                "POST",
                "/api/centres",
                201,
                ({"name": "New", "capacity": 0},),
                centre(name="New", capacity=0, is_open=True),
            ),
            (
                api.update_centre,
                "PATCH",
                "/api/centres/7",
                200,
                (7, {"capacity": 12}),
                centre(capacity=12),
            ),
            (
                api.reopen_centre,
                "POST",
                "/api/centres/7/reopen",
                200,
                (7,),
                centre(is_open=True, available_places=10),
            ),
            (api.archive_centre, "DELETE", "/api/centres/7", 204, (7,), None),
        ):
            with self.subTest(method=method):
                self.response.status = code
                self.response.read.return_value = (
                    b"" if body is None else json.dumps(body).encode()
                )
                function(object(), *args)
                request = self.opener.return_value.open.call_args.args[0]
                self.assertEqual(request.get_method(), method)
                self.assertTrue(request.full_url.endswith(suffix))
                self.assertEqual(
                    request.get_header("Authorization"), "Bearer fictional-token"
                )
        self.booking.assert_not_called()

    def test_unrecognised_submitted_values_cannot_confirm_a_write(self):
        self.response.read.return_value = json.dumps(
            centre(capacity=0, is_open=True)
        ).encode()
        for method, status, args in (
            (api.create_centre, 201, ()),
            (api.update_centre, 200, (7,)),
        ):
            self.response.status = status
            for value in (None, "fictional-value"):
                with self.subTest(method=method.__name__, value=value):
                    with self.assertRaises(APIError) as error:
                        method(object(), *args, {"unknown_field": value})
                    self.assertEqual(error.exception.code, "invalid_api_response")

    def test_detail_rejects_noncanonical_opening_hours_before_form_population(self):
        for hours in ("not-a-time", "24:00-18:00", "09:00-18:00-extra"):
            self.response.read.return_value = json.dumps(
                centre(opening_hours=hours)
            ).encode()
            with self.assertRaises(APIError):
                api.fetch_centre(object(), 7)

    def test_archive_requires_exact_empty_204_confirmation(self):
        self.assertTrue(hasattr(api, "archive_centre"))
        for code, body in ((200, b"{}"), (204, b"{}"), (202, b"")):
            self.response.status, self.response.read.return_value = code, body
            with self.assertRaises(APIError):
                api.archive_centre(object(), 7)

    def test_malformed_or_unconfirmed_writes_do_not_claim_success(self):
        self.assertTrue(hasattr(api, "reopen_centre"))
        for record in (centre(), centre(id=8, is_open=True), {"id": 7}):
            self.response.read.return_value = json.dumps(record).encode()
            with self.assertRaises(APIError):
                api.reopen_centre(object(), 7)


@override_settings(
    HEATSHIELD_API_JWT_SECRET="fictional-centre-integration-key-1234567890",
    HEATSHIELD_FLASK_API_URL="http://127.0.0.1:5000",
)
class CentreLifecycleIntegrationTests(TestCase):
    """Real Django staff/group decisions and Flask business transactions."""

    @classmethod
    def setUpTestData(cls):
        users = get_user_model()
        manager_group = Group.objects.create(name=MANAGERS)
        viewer_group = Group.objects.create(name=VIEWERS)
        booking_group = Group.objects.create(name=EDITORS)
        request_group = Group.objects.create(name="HeatShield Request Editors")
        cls.manager = users.objects.create_user(
            username="integrated_centre_manager", is_staff=True
        )
        cls.manager.groups.add(manager_group, viewer_group)
        cls.operator = users.objects.create_user(
            username="integrated_booking_editor", is_staff=True
        )
        cls.operator.groups.add(booking_group, request_group)
        cls.viewer = users.objects.create_user(
            username="integrated_centre_viewer", is_staff=True
        )
        cls.viewer.groups.add(viewer_group)

    def setUp(self):
        from backend.heatshield_api import create_app

        directory = tempfile.TemporaryDirectory(prefix="fictional-centre-integration-")
        self.addCleanup(directory.cleanup)
        self.database = Path(directory.name) / "fictional.sqlite3"
        self.flask = create_app(
            {
                "TESTING": True,
                "PROPAGATE_EXCEPTIONS": False,
                "DATABASE": str(self.database),
                "API_JWT_SECRET": settings.HEATSHIELD_API_JWT_SECRET,
            }
        )
        self.addCleanup(self.flask.extensions["heatshield_engine"].dispose)
        self.sent = []
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for target in ("config.api.build_opener", "config.flask_client.build_opener"):
            mocked = self.stack.enter_context(patch(target))
            mocked.return_value.open.side_effect = self.transport
        self.client.force_login(self.manager)
        self.data = {
            "name": "Fictional Lifecycle Centre",
            "capacity": "10",
            "area": "Test Ward",
            "opens_at": "22:00",
            "closes_at": "06:00",
        }

    def transport(self, outgoing, timeout):
        parts = urlsplit(outgoing.full_url)
        path = parts.path + ("?" + parts.query if parts.query else "")
        self.sent.append((outgoing.get_method(), path))
        with self.flask.test_client().open(
            path,
            method=outgoing.get_method(),
            headers=dict(outgoing.header_items()),
            data=outgoing.data,
        ) as response:
            body, headers, status = (
                response.data,
                response.headers,
                response.status_code,
            )
        if status >= 400:
            raise HTTPError(
                outgoing.full_url, status, "Fictional API error", headers, BytesIO(body)
            )
        return addinfourl(BytesIO(body), headers, outgoing.full_url, status)

    def records(self, table):
        self.assertIn(table, ("cooling_centres", "bookings", "audit_logs"))
        with closing(sqlite3.connect(self.database)) as database:
            database.row_factory = sqlite3.Row
            return [
                dict(row)
                for row in database.execute(f"SELECT * FROM {table} ORDER BY id")
            ]

    def headers(self, user):
        return {"Authorization": "Bearer " + api_tokens.issue_api_token(user)}

    def create(self):
        response = self.client.post("/centres/new/", self.data)
        self.assertRedirects(response, "/centres/", fetch_redirect_response=False)
        records = self.records("cooling_centres")
        self.assertEqual(len(records), 1)
        return records[0]["id"]

    def close(self, centre_id):
        with self.flask.test_client().post(
            f"/api/centres/{centre_id}/close",
            headers=self.headers(self.operator),
            json={},
        ) as response:
            self.assertEqual(response.status_code, 200)

    def confirm_preview(self, path, preview, values):
        self.assertEqual(preview.status_code, 200)
        location = preview.context["location_form"]
        pending = {
            **values,
            "location_mode": "proposal",
            "proposal": location["proposal"].value(),
            "latitude": location["latitude"].value(),
            "longitude": location["longitude"].value(),
        }
        confirmed = self.client.post(
            path, {**pending, "action": "confirm_location", "location_confirmed": "on"}
        )
        self.assertEqual(confirmed.status_code, 200)
        return {
            **pending,
            "action": "save_centre",
            "confirmed_preview": confirmed.context["location_form"][
                "confirmed_preview"
            ].value(),
        }

    def test_removal_rejects_coordinate_replacement_after_django_final_read(self):
        reviewed = {
            "address": None,
            "postcode": None,
            "latitude": 0,
            "longitude": -2.5,
            "location_source": "manual",
        }
        created = api.create_centre(
            self.manager,
            {
                "name": self.data["name"],
                "capacity": 10,
                "area": self.data["area"],
                "opening_hours": "22:00-06:00",
                **reviewed,
                "location_confirmed": True,
            },
        )
        centre_id = created["id"]
        path = f"/centres/{centre_id}/edit/"
        api_path = f"/api/centres/{centre_id}"
        edit = self.client.get(path)
        self.assertEqual(edit.status_code, 200)
        fields = {**self.data, "baseline": edit.context["form"]["baseline"].value()}
        staged = self.client.post(path, {**fields, "action": "remove_location"})
        self.assertEqual(staged.status_code, 200)
        ticket = staged.context["location_form"]["removal"].value()
        self.viewer.groups.add(Group.objects.get(name=MANAGERS))
        self.sent.clear()
        outgoing_clears = []
        committed_rows = []
        committed_audit = []

        def replace_then_forward(outgoing, timeout):
            if outgoing.get_method() == "PATCH":
                self.assertEqual(self.sent, [("GET", api_path)])
                outgoing_clears.append(json.loads(outgoing.data))
                with self.flask.test_client().patch(
                    api_path,
                    headers=self.headers(self.viewer),
                    json={
                        "latitude": 1,
                        "longitude": -2.5,
                        "location_source": "manual",
                        "location_confirmed": True,
                        "expected_location": {"address": None, "postcode": None},
                    },
                ) as replacement:
                    self.assertEqual(replacement.status_code, 200)
                committed_rows.extend(self.records("cooling_centres"))
                committed_audit.extend(self.records("audit_logs"))
            return self.transport(outgoing, timeout)

        with patch("config.api.build_opener") as opener:
            opener.return_value.open.side_effect = replace_then_forward
            result = self.client.post(
                path,
                {
                    **fields,
                    "action": "save_centre",
                    "location_mode": "clear",
                    "removal": ticket,
                    "name": "Uncommitted fictional rename",
                    "expected_location": "untrusted browser input",
                },
            )
        self.assertContains(
            result, "Another staff member changed the centre location", status_code=409
        )
        self.assertEqual(self.sent, [("GET", api_path), ("PATCH", api_path)])
        self.assertEqual(
            outgoing_clears,
            [
                {
                    "name": "Uncommitted fictional rename",
                    "latitude": None,
                    "longitude": None,
                    "location_source": None,
                    "expected_location": reviewed,
                }
            ],
        )
        self.assertEqual(len(committed_rows), 1)
        self.assertEqual(committed_rows[0]["name"], self.data["name"])
        self.assertEqual(
            {key: committed_rows[0][key] for key in reviewed},
            {**reviewed, "latitude": 1},
        )
        self.assertEqual(
            [row["action"] for row in committed_audit],
            ["centre.created", "centre.updated"],
        )
        self.assertEqual(committed_audit[-1]["staff_user_id"], str(self.viewer.pk))
        self.assertEqual(self.records("cooling_centres"), committed_rows)
        self.assertEqual(self.records("audit_logs"), committed_audit)

    def test_confirmed_postcode_lookup_uses_real_flask_and_preserves_permissions(self):
        form_data = {
            **self.data,
            "address": "Fictional demonstration hall",
            "postcode": "bl35ab",
        }
        with patch(
            "backend.heatshield_api.services.geocoding.GeocodingService.coordinates",
            return_value=(53.57, -2.44),
        ) as provider:
            preview = self.client.post(
                "/centres/new/", {**form_data, "action": "lookup"}
            )
            self.assertContains(preview, "Approximate location")
            provider.assert_called_once()
        self.assertEqual(self.records("cooling_centres"), [])
        self.assertEqual(self.records("audit_logs"), [])
        path = "/centres/new/"
        confirmed = self.confirm_preview(path, preview, form_data)
        self.assertEqual(self.records("cooling_centres"), [])
        self.assertEqual(self.records("audit_logs"), [])
        response = self.client.post(path, confirmed)
        self.assertRedirects(response, "/centres/", fetch_redirect_response=False)
        (record,) = self.records("cooling_centres")
        self.assertEqual(
            (
                record["postcode"],
                record["latitude"],
                record["longitude"],
                record["location_source"],
            ),
            ("BL3 5AB", 53.57, -2.44, "postcode"),
        )
        self.client.force_login(self.viewer)
        self.assertContains(self.client.get("/centres/"), "Get directions")
        self.assertContains(self.client.get("/centres/map/"), "Approximate location")
        self.assertEqual(
            self.client.post(
                "/centres/new/", {**form_data, "action": "lookup"}
            ).status_code,
            403,
        )
        self.assertEqual(len(self.records("cooling_centres")), 1)

    def test_manual_confirmation_rejects_concurrent_address_change_with_signed_baseline(
        self,
    ):
        centre_id = self.create()
        url = f"/centres/{centre_id}/edit/"
        edit = self.client.get(url)
        baseline = edit.context["form"]["baseline"].value()
        data = {
            **self.data,
            "action": "correct",
            "latitude": "0",
            "longitude": "0",
            "baseline": baseline,
        }
        confirmed = self.confirm_preview(url, self.client.post(url, data), data)
        with self.flask.test_client().patch(
            f"/api/centres/{centre_id}",
            headers=self.headers(self.manager),
            json={"address": "Fictional new hall"},
        ) as changed:
            self.assertEqual(changed.status_code, 200)
        before = self.records("audit_logs")
        self.assertContains(
            self.client.post(url, confirmed), "Reload the centre", status_code=409
        )
        self.assertEqual(self.records("audit_logs"), before)
        current = self.client.get(url).context["form"]["baseline"].value()
        updated = {**data, "baseline": current, "address": "Fictional new hall"}
        accepted = self.confirm_preview(url, self.client.post(url, updated), updated)
        self.assertEqual(self.client.post(url, accepted).status_code, 302)
        (record,) = self.records("cooling_centres")
        self.assertEqual(
            (
                record["address"],
                record["latitude"],
                record["longitude"],
                record["location_source"],
            ),
            ("Fictional new hall", 0.0, 0.0, "manual"),
        )

    def test_optional_location_failure_preserves_real_bookings_and_reassignment(self):
        from backend.heatshield_api.representations import centre_response

        flask = self.flask.test_client()
        ids = []
        for name, latitude in (
            ("Fictional North Hall", 52),
            ("Fictional South Hall", 53),
        ):
            result = flask.post(
                "/api/centres",
                headers=self.headers(self.manager),
                json={
                    "name": name,
                    "capacity": 3,
                    "address": "Fictional venue",
                    "latitude": latitude,
                    "longitude": -2,
                    "location_source": "manual",
                    "location_confirmed": True,
                },
            )
            self.assertEqual(result.status_code, 201)
            ids.append(result.json["id"])
        source, destination = ids
        support = flask.post(
            "/api/requests",
            headers=self.headers(self.operator),
            json={
                "resident_name": "Fictional Resident",
                "phone_number": "07700 900123",
                "town_city": "Bolton",
                "area": "Fictional Ward",
                "category": "cooling_space",
            },
        )
        self.assertEqual(support.status_code, 201)
        core_failure = False

        def corrupt_representation(row, **kw):
            record = centre_response(row, **kw)
            if row.id == destination:
                record.update(
                    address="Fictional private address",
                    postcode="Bad private postcode",
                    directions_url="https://example.invalid/private",
                    search_url="https://example.invalid/private",
                )
                if core_failure:
                    record["available_places"] = record["capacity"] + 1
            return record

        self.client.force_login(self.operator)
        with patch(
            "backend.heatshield_api.services.centre_service.centre_response",
            side_effect=corrupt_representation,
        ):
            with self.assertLogs("config.flask_client", level="WARNING") as log:
                listed = self.client.get("/centres/")
                self.assertEqual(listed.status_code, 200)
            self.assertNotIn("Fictional private address", str(log.output))
            self.assertNotIn("Bad private postcode", str(log.output))
            self.assertNotIn("example.invalid", str(log.output))
            self.assertContains(listed, "Location not available", count=1)
            self.assertContains(listed, "View on Google Maps", count=1)
            self.assertNotContains(listed, "Fictional private address")
            self.assertNotContains(listed, "example.invalid")
            self.assertEqual(
                [c["id"] for c in listed.context["available_centres"]], ids
            )
            with self.settings(
                HEATSHIELD_MAPS_ENABLED=True,
                HEATSHIELD_GOOGLE_MAPS_API_KEY="fictional",
                HEATSHIELD_GOOGLE_MAPS_MAP_ID="DEMO_MAP_ID",
            ):
                mapped = self.client.get("/centres/map/")
            self.assertContains(mapped, "Location not available", count=1)
            self.assertIn("Fictional North Hall", mapped.context["map_frame"])
            self.assertNotIn("Fictional South Hall", mapped.context["map_frame"])
            self.assertNotContains(mapped, "example.invalid")

            booked = self.client.post(
                "/centres/",
                {
                    "action": "create_booking",
                    "centre_id": source,
                    "request_id": support.json["id"],
                },
            )
            self.assertRedirects(booked, "/centres/", fetch_redirect_response=False)
            booking = self.records("bookings")[0]
            self.close(source)
            moved = self.client.post(
                "/centres/",
                {
                    "action": "reassign_booking",
                    "booking_id": booking["id"],
                    "new_centre_id": destination,
                },
            )
            self.assertRedirects(moved, "/centres/", fetch_redirect_response=False)
            booking = self.records("bookings")[0]
            self.assertEqual(
                (booking["centre_id"], booking["needs_reassignment"]), (destination, 0)
            )
            refreshed = self.client.get("/centres/")
            row = next(
                c for c in refreshed.context["centres"] if c["id"] == destination
            )
            self.assertTrue(row["is_open"])
            self.assertEqual((row["active_count"], row["available_places"]), (1, 2))
            persisted = self.records("cooling_centres")[1]
            self.assertEqual(
                (persisted["address"], persisted["latitude"]), ("Fictional venue", 53)
            )
            # A malformed successful management response still fails its full contract.
            with self.assertRaises(APIError) as rejected:
                api.update_centre(self.manager, destination, {"capacity": 3})
            self.assertEqual(rejected.exception.code, "invalid_api_response")
            core_failure = True
            self.assertContains(
                self.client.get("/centres/"),
                "cooling centre API is unavailable",
                status_code=503,
            )
            self.assertEqual(self.client.get("/centres/map/").status_code, 503)

    def test_create_edit_reopen_archive_and_historical_read_round_trip(self):
        centre_id = self.create()
        self.assertEqual(self.records("cooling_centres")[0]["opens_at_minutes"], 1320)
        edit = self.client.get(f"/centres/{centre_id}/edit/")
        baseline = edit.context["form"]["baseline"].value()
        response = self.client.post(
            f"/centres/{centre_id}/edit/",
            {
                **self.data,
                "capacity": "12",
                "baseline": baseline,
            },
        )
        self.assertEqual(response.status_code, 302)
        self.close(centre_id)
        self.assertContains(
            self.client.get(f"/centres/{centre_id}/reopen/"), "reassignment flags"
        )
        self.assertEqual(
            self.client.post(
                f"/centres/{centre_id}/reopen/", {"confirm": "on"}
            ).status_code,
            302,
        )
        self.assertEqual(self.records("cooling_centres")[0]["is_open"], 1)
        self.close(centre_id)
        self.assertEqual(
            self.client.post(
                f"/centres/{centre_id}/archive/", {"confirm": "on"}
            ).status_code,
            302,
        )
        archived = self.records("cooling_centres")[0]
        self.assertEqual(archived["capacity"], 12)
        self.assertIsNotNone(archived["deleted_at"])
        self.assertEqual(archived["is_open"], 0)
        self.assertNotContains(
            self.client.get("/centres/"), "Fictional Lifecycle Centre"
        )
        response = self.client.get("/centres/?archived=true")
        self.assertContains(response, "Fictional Lifecycle Centre")
        self.assertContains(response, "Archived")
        self.assertNotContains(response, "Edit centre")
        detail = api.fetch_centre(self.manager, centre_id)
        self.assertTrue(detail["is_archived"])
        self.assertEqual(detail["opening_hours"], "22:00-06:00")
        actions = [record["action"] for record in self.records("audit_logs")]
        self.assertEqual(
            actions,
            [
                "centre.created",
                "centre.updated",
                "centre.closed",
                "centre.reopened",
                "centre.closed",
                "centre.archived",
            ],
        )
        for record in self.records("audit_logs"):
            if record["action"] != "centre.closed":
                self.assertEqual(record["staff_user_id"], str(self.manager.pk))
        self.assertEqual(self.records("bookings"), [])

    def test_read_only_and_rejected_writes_preserve_complete_state(self):
        centre_id = self.create()
        before = (self.records("cooling_centres"), self.records("audit_logs"))
        self.client.force_login(self.viewer)
        self.assertEqual(
            self.client.post(f"/centres/{centre_id}/edit/", self.data).status_code, 403
        )
        self.assertEqual(
            self.client.post(
                f"/centres/{centre_id}/archive/", {"confirm": "on"}
            ).status_code,
            403,
        )
        self.client.force_login(self.manager)
        self.assertEqual(
            self.client.post(
                f"/centres/{centre_id}/archive/", {"confirm": "on"}
            ).status_code,
            409,
        )
        with self.flask.test_client().post(
            f"/api/centres/{centre_id}/close",
            headers=self.headers(self.manager),
            json={},
        ) as response:
            self.assertEqual(response.status_code, 403)
        self.assertEqual(
            (self.records("cooling_centres"), self.records("audit_logs")), before
        )

    def book_and_close_centre(self):
        centre_id = self.create()
        client = self.flask.test_client()
        with client.post(
            "/api/requests",
            headers=self.headers(self.operator),
            json={
                "resident_name": "Fictional Resident",
                "phone_number": "07700 900123",
                "town_city": "Bolton",
                "area": "Test Ward",
                "category": "cooling_space",
            },
        ) as response:
            self.assertEqual(response.status_code, 201)
            request_id = response.get_json()["id"]
        with client.post(
            "/api/bookings",
            headers=self.headers(self.operator),
            json={"request_id": request_id, "centre_id": centre_id},
        ) as response:
            self.assertEqual(response.status_code, 201)
            booking_id = response.get_json()["id"]
        self.close(centre_id)
        return centre_id, request_id, booking_id

    def test_reopening_resolves_table_row_and_archival_preserves_cancelled_history(
        self,
    ):
        centre_id, request_id, booking_id = self.book_and_close_centre()
        flagged = self.records("bookings")
        self.assertEqual(flagged[0]["needs_reassignment"], 1)
        self.assertContains(
            self.client.get("/centres/"),
            f'<tr><td data-label="Booking"><strong>Booking #{booking_id}</strong></td>'
            f'<td data-label="Support request">Request #{request_id}</td>'
            '<td data-label="Current centre">Fictional Lifecycle Centre</td>'
            '<td data-label="Centre status"><span class="request-badge centre-status-closed">Closed</span></td></tr>',
            html=True,
        )
        refreshed = self.client.post(
            f"/centres/{centre_id}/reopen/", {"confirm": "on"}, follow=True
        )
        self.assertRedirects(refreshed, "/centres/")
        self.assertContains(
            refreshed,
            "The centre is open. Its active bookings have no outstanding reassignment flags.",
        )
        self.assertContains(
            refreshed, "No active bookings currently need reassignment."
        )
        self.assertNotContains(refreshed, f"Booking #{booking_id}")
        (cleared,) = self.records("bookings")
        self.assertGreater(cleared["updated_at"], flagged[0]["updated_at"])
        self.assertEqual(
            cleared,
            {
                **flagged[0],
                "needs_reassignment": 0,
                "updated_at": cleared["updated_at"],
            },
        )
        self.close(centre_id)
        before = (
            self.records("cooling_centres"),
            self.records("bookings"),
            self.records("audit_logs"),
        )
        self.assertEqual(
            self.client.post(
                f"/centres/{centre_id}/archive/", {"confirm": "on"}
            ).status_code,
            409,
        )
        self.assertEqual(
            (
                self.records("cooling_centres"),
                self.records("bookings"),
                self.records("audit_logs"),
            ),
            before,
        )
        with self.flask.test_client().patch(
            f"/api/bookings/{booking_id}",
            headers=self.headers(self.operator),
            json={"status": "cancelled"},
        ) as response:
            self.assertEqual(response.status_code, 200)
        cancelled = self.records("bookings")
        self.assertEqual(
            self.client.post(
                f"/centres/{centre_id}/archive/", {"confirm": "on"}
            ).status_code,
            302,
        )
        self.assertEqual(self.records("bookings"), cancelled)
        self.assertEqual(cancelled[0]["centre_id"], centre_id)

    def test_legacy_flag_stays_visible_until_confirmed_reopen_of_already_open_centre(
        self,
    ):
        centre_id, _, booking_id = self.book_and_close_centre()
        # Reproduce the former reopening rule only in this test's temporary Flask database.
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute(
                "UPDATE cooling_centres SET is_open = 1 WHERE id = ?", (centre_id,)
            )
        flagged = self.records("bookings")
        events = self.records("audit_logs")
        path = f"/centres/{centre_id}/reopen/"

        page = self.client.get("/centres/")
        self.assertContains(page, f"Booking #{booking_id}")
        self.assertContains(
            page,
            '<td data-label="Centre status"><span class="request-badge centre-status-open">Open</span></td>',
            html=True,
        )
        self.assertContains(self.client.get(path), "This centre is already open.")
        self.assertEqual(self.client.post(path, {}).status_code, 400)

        editor = Client()
        editor.force_login(self.operator)
        self.assertEqual(editor.post(path, {"confirm": "on"}).status_code, 403)
        rejected = editor.post(
            "/centres/",
            {
                "action": "reassign_booking",
                "booking_id": booking_id,
                "new_centre_id": centre_id,
            },
        )
        self.assertContains(
            rejected,
            "Choose a different destination. This booking is already at that centre.",
            status_code=400,
        )
        self.assertEqual(self.records("bookings"), flagged)
        self.assertEqual(self.records("audit_logs"), events)

        page = self.client.post(path, {"confirm": "on"}, follow=True)
        self.assertContains(page, "No active bookings currently need reassignment.")
        self.assertNotContains(page, f"Booking #{booking_id}")
        cleared = self.records("bookings")
        self.assertEqual(cleared[0]["needs_reassignment"], 0)
        after = self.records("audit_logs")
        self.assertEqual(
            [event["action"] for event in after[len(events) :]],
            ["booking.reassignment_cleared"],
        )
        self.assertEqual(self.client.post(path, {"confirm": "on"}).status_code, 302)
        self.assertEqual(self.records("bookings"), cleared)
        self.assertEqual(self.records("audit_logs"), after)

    def test_lost_create_response_does_not_automatically_duplicate_the_write(self):
        original = self.transport

        def lost_response(outgoing, timeout):
            response = original(outgoing, timeout)
            if outgoing.get_method() == "POST":
                response.close()
                raise URLError("Fictional response loss after commit")
            return response

        with patch("config.api.build_opener") as opener:
            opener.return_value.open.side_effect = lost_response
            response = self.client.post("/centres/new/", self.data)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            any(
                "could not be confirmed" in str(message)
                for message in response.wsgi_request._messages
            )
        )
        self.assertEqual(self.sent.count(("POST", "/api/centres")), 1)
        self.assertEqual(len(self.records("cooling_centres")), 1)
        self.assertEqual(
            [row["action"] for row in self.records("audit_logs")], ["centre.created"]
        )

    def test_injected_audit_failure_reaches_real_api_and_rolls_back_completely(self):
        with patch(
            "backend.heatshield_api.services.centre_service.record_audit_event",
            side_effect=RuntimeError("Fictional audit failure"),
        ) as audit:
            response = self.client.post("/centres/new/", self.data)
        self.assertEqual(response.status_code, 302)
        audit.assert_called_once()
        self.assertEqual(self.records("cooling_centres"), [])
        self.assertEqual(self.records("audit_logs"), [])
        self.assertEqual(self.sent.count(("POST", "/api/centres")), 1)
