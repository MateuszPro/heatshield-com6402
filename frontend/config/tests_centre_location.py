"""Verify the staff location form, protected map and encoded keyless links."""

import json
from html.parser import HTMLParser
from unittest.mock import patch

from django.core import signing
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import Client, TestCase, override_settings

from . import api
from .centre_locations import PROPOSAL_SALT
from .tests_centre_management import MANAGERS, VIEWERS, centre


class LocationPage(HTMLParser):
    """Read submitted form controls and isolated frame data from the rendered page."""

    def __init__(self, response):
        super().__init__()
        self.fields = {}
        self.actions = set()
        self.frames = []
        self.in_form = False
        self.feed(response.content.decode(response.charset))

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "iframe":
            self.frames.append(attrs)
        if tag == "form":
            self.in_form = "data-centre-location-form" in attrs
        name = attrs.get("name")
        if self.in_form and name and "disabled" not in attrs:
            if tag == "button" and name == "action":
                self.actions.add(attrs["value"])
            if tag == "input" and (
                attrs.get("type") != "checkbox" or "checked" in attrs
            ):
                self.fields[name] = attrs.get("value", "")

    def handle_endtag(self, tag):
        if tag == "form":
            self.in_form = False


class FrameMarkers(HTMLParser):
    def read(self, srcdoc):
        self.points = None
        self.in_data = False
        self.feed(srcdoc)
        return self.points

    def handle_starttag(self, tag, attrs):
        self.in_data = tag == "script" and dict(attrs).get("id") == "markers"

    def handle_endtag(self, tag):
        self.in_data = False

    def handle_data(self, data):
        if self.in_data:
            self.points = json.loads(data)


class LocationWorkspaceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.manager = get_user_model().objects.create_user(
            "fictional_mapper", is_staff=True
        )
        cls.reader = get_user_model().objects.create_user(
            "fictional_reader", is_staff=True
        )
        readers = Group.objects.create(name=VIEWERS)
        cls.manager.groups.add(readers, Group.objects.create(name=MANAGERS))
        cls.reader.groups.add(readers)

    def setUp(self):
        self.client.force_login(self.manager)
        self.values = {
            "name": "Fictional Hall",
            "capacity": "4",
            "area": "Demo ward",
            "address": "Fictional public hall",
            "postcode": "bl3 5ab",
        }
        self.proposal = {
            "postcode": "BL3 5AB",
            "latitude": 0,
            "longitude": -2.2,
            "location_source": "postcode",
            "lookup_receipt": "fictional-receipt",
        }

    @patch("config.views.create_centre")
    @patch("config.views.lookup_centre_location")
    def test_lookup_preserves_form_then_requires_explicit_confirmation(
        self, lookup, create
    ):
        lookup.return_value = self.proposal
        response = self.client.post(
            "/centres/new/", {**self.values, "action": "lookup"}
        )
        self.assertContains(response, "Fictional public hall")
        self.assertContains(response, "Approximate location")
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertEqual(response.context["form"]["capacity"].value(), "4")
        self.assertEqual(response.context["form"]["area"].value(), "Demo ward")
        create.assert_not_called()
        location = response.context["location_form"]
        fields = {
            **self.values,
            "location_mode": "proposal",
            "proposal": location["proposal"].value(),
            "latitude": "0",
            "longitude": "-2.2",
        }
        self.assertEqual(self.client.post("/centres/new/", fields).status_code, 400)
        stale = self.client.post(
            "/centres/new/",
            {**fields, "address": "Other fictional hall", "location_confirmed": "on"},
        )
        self.assertEqual(stale.status_code, 400)
        self.assertFalse(stale.context["location_form"]["proposal"].value())
        self.assertFalse(stale.context["location_form"]["location_confirmed"].value())
        create.assert_not_called()
        confirmed = self.post_form(
            "/centres/new/", response, "confirm_location", location_confirmed="on"
        )
        self.assertEqual(confirmed.status_code, 200)
        self.assertEqual(
            self.post_form("/centres/new/", confirmed, "save_centre").status_code, 302
        )
        self.assertEqual(
            create.call_args.args[1]["lookup_receipt"], "fictional-receipt"
        )
        self.assertEqual(create.call_args.args[1]["latitude"], 0)
        self.assertEqual(create.call_args.args[1]["location_source"], "postcode")
        correction = self.post_form("/centres/new/", response, "correct", latitude="1")
        reconfirmed = self.post_form(
            "/centres/new/", correction, "confirm_location", location_confirmed="on"
        )
        self.assertEqual(
            self.post_form("/centres/new/", reconfirmed, "save_centre").status_code, 302
        )
        self.assertEqual(create.call_args.args[1]["location_source"], "manual")
        self.assertNotIn("lookup_receipt", create.call_args.args[1])

    def test_invalid_coordinates_do_not_generate_navigation(self):
        from .centre_locations import maps_links, valid_location_record

        for lat, lon in (
            (None, 0),
            (False, 1),
            (1, float("nan")),
            (float("inf"), 0),
            ("42", -20),
            (-91, 0),
            (0, 181),
        ):
            with self.subTest(lat=lat, lon=lon):
                self.assertEqual(maps_links(lat, lon), {})
                self.assertFalse(
                    valid_location_record(
                        {"latitude": lat, "longitude": lon, "location_source": "manual"}
                    )
                )
        for pair in ((-90, 180), (90, -180), (0, 0)):
            urls = maps_links(*pair)
            for field, key in (
                ("directions_url", "destination"),
                ("search_url", "query"),
            ):
                from urllib.parse import parse_qs, urlsplit

                parsed = urlsplit(urls[field])
                self.assertEqual(
                    (parsed.scheme, parsed.hostname), ("https", "www.google.com")
                )
                self.assertEqual(
                    parse_qs(parsed.query),
                    {"api": ["1"], key: [",".join(map(str, pair))]},
                )

    @patch("config.views.get_cooling_centres")
    def test_superuser_without_booking_membership_cannot_open_map(self, listing):
        user = get_user_model().objects.create_superuser(
            username="fictional_admin", password=None
        )
        self.client.force_login(user)
        self.assertEqual(self.client.get("/centres/map/").status_code, 403)
        listing.assert_not_called()

    @patch("config.views.create_centre")
    @patch("config.views.lookup_centre_location")
    def test_failed_lookup_retains_values_and_allows_save_without_coordinates(
        self, lookup, create
    ):
        lookup.side_effect = api.APIUnavailable()
        response = self.client.post(
            "/centres/new/", {**self.values, "action": "lookup"}
        )
        self.assertContains(response, "Fictional public hall", status_code=503)
        create.assert_not_called()
        self.assertEqual(
            self.client.post("/centres/new/", self.values).status_code, 302
        )
        self.assertEqual(create.call_args.args[1]["postcode"], "BL3 5AB")
        self.assertNotIn("latitude", create.call_args.args[1])

    @patch("config.views.lookup_centre_location")
    def test_lookup_requires_centre_management_and_csrf(self, lookup):
        self.client.force_login(self.reader)
        self.assertEqual(
            self.client.post(
                "/centres/new/", {**self.values, "action": "lookup"}
            ).status_code,
            403,
        )
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.manager)
        self.assertEqual(
            csrf.post("/centres/new/", {**self.values, "action": "lookup"}).status_code,
            403,
        )
        lookup.assert_not_called()

    @patch("config.views.get_cooling_centres")
    def test_keyless_map_is_available_to_booking_readers_and_excludes_archived_centres(
        self, listing
    ):
        self.client.force_login(self.reader)
        listing.return_value = [
            centre(
                name="Fictional zero",
                latitude=0,
                longitude=-2.5,
                location_source="manual",
            ),
            centre(name="Fictional missing"),
            centre(
                name="Fictional archive",
                is_archived=True,
                latitude=4,
                longitude=5,
                location_source="manual",
            ),
        ]
        response = self.client.get("/centres/map/")
        self.assertContains(response, "Fictional zero")
        self.assertContains(response, "Location not available")
        self.assertNotContains(response, "Fictional archive")
        self.assertNotContains(response, "<iframe")
        for kind, field in (("search", "query"), ("dir", "destination")):
            self.assertContains(
                response,
                f"https://www.google.com/maps/{kind}/?api=1&amp;{field}=0%2C-2.5",
            )
        self.assertContains(response, 'rel="noopener noreferrer"')
        self.assertContains(response, 'referrerpolicy="no-referrer"')

    @override_settings(
        HEATSHIELD_MAPS_ENABLED=True,
        HEATSHIELD_GOOGLE_MAPS_API_KEY="fictional-browser-key",
        HEATSHIELD_GOOGLE_MAPS_MAP_ID="DEMO_MAP_ID",
    )
    @patch("config.views.get_cooling_centres")
    def test_optional_frame_contains_only_centre_display_data(self, listing):
        listing.return_value = [
            centre(
                name="Fictional <hall>",
                latitude=1,
                longitude=2,
                location_source="manual",
                private_note="secret-value",
            )
        ]
        response = self.client.get("/centres/map/")
        self.assertContains(response, 'sandbox="allow-scripts"')
        self.assertNotContains(response, "allow-same-origin")
        self.assertNotContains(response, "secret-value")
        self.assertNotContains(response, '<script src="https://maps')
        self.assertIn("no-store", response.headers["Cache-Control"])
        with self.settings(HEATSHIELD_GOOGLE_MAPS_MAP_ID='unsafe"src='):
            self.assertNotContains(self.client.get("/centres/map/"), "<iframe")

    def signed_preview(self, *, expired=False, staff=None):
        snapshot = {
            **self.proposal,
            "address": self.values["address"],
            "centre": None,
            "staff": self.manager.pk if staff is None else staff,
        }
        if expired:
            with patch("django.core.signing.time.time", return_value=1000):
                return signing.dumps(snapshot, salt=PROPOSAL_SALT)
        return signing.dumps(snapshot, salt=PROPOSAL_SALT)

    def unused_location_inputs(self):
        return {
            "latitude": "not a latitude",
            "longitude": "181",
            "proposal": self.signed_preview(expired=True),
            "location_confirmed": "on",
        }

    @patch("config.views.create_centre")
    def test_keep_discards_unused_location_inputs_when_creating(self, create):
        response = self.client.post(
            "/centres/new/",
            {
                **self.values,
                **self.unused_location_inputs(),
                "location_mode": "keep",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            create.call_args.args[1],
            {
                "name": "Fictional Hall",
                "capacity": 4,
                "area": "Demo ward",
                "opening_hours": None,
                "address": "Fictional public hall",
                "postcode": "BL3 5AB",
            },
        )

    def edit_location_data(self):
        initial = self.client.get("/centres/7/edit/")
        self.assertEqual(initial.status_code, 200)
        return {
            **self.values,
            "baseline": initial.context["form"]["baseline"].value(),
            **self.unused_location_inputs(),
        }

    @patch("config.views.update_centre")
    @patch("config.views.fetch_centre")
    def test_keep_with_unchanged_fields_is_a_genuine_no_op(self, fetch, update):
        fetch.return_value = centre(
            name="Fictional Hall",
            capacity=4,
            area="Demo ward",
            opening_hours=None,
            postcode="BL3 5AB",
            address=self.values["address"],
            latitude=0,
            longitude=10,
            location_source="manual",
        )
        response = self.client.post(
            "/centres/7/edit/",
            {
                **self.edit_location_data(),
                "location_mode": "keep",
                "proposal": "x" * 4097,
            },
        )
        self.assertEqual(response.status_code, 302)
        update.assert_not_called()

    @patch("config.views.update_centre")
    @patch("config.views.fetch_centre")
    def test_clear_discards_unused_inputs_and_sends_only_removals(self, fetch, update):
        fetch.return_value = centre(
            name="Fictional Hall",
            capacity=4,
            area="Demo ward",
            opening_hours=None,
            postcode="BL3 5AB",
            address=self.values["address"],
            latitude=0,
            longitude=10,
            location_source="manual",
        )
        path = "/centres/7/edit/"
        requested = self.post_form(path, self.client.get(path), "remove_location")
        self.assertEqual(requested.status_code, 200)
        response = self.post_form(
            path, requested, "save_centre", **self.unused_location_inputs()
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            update.call_args.args[2],
            {
                "latitude": None,
                "longitude": None,
                "location_source": None,
                "expected_location": {
                    "address": self.values["address"],
                    "postcode": "BL3 5AB",
                    "latitude": 0,
                    "longitude": 10,
                    "location_source": "manual",
                },
            },
        )

    @patch("config.views.create_centre")
    def test_fresh_manual_point_can_be_confirmed_after_discarding_an_expired_proposal(
        self, create
    ):
        data = {
            **self.values,
            "location_mode": "manual",
            "latitude": "0",
            "longitude": "-5.5",
            "proposal": self.signed_preview(expired=True),
        }
        for change in (
            {},
            {"location_confirmed": "on", "latitude": ""},
            {"location_confirmed": "on", "longitude": "inf"},
        ):
            with self.subTest(change=change):
                self.assertEqual(
                    self.client.post("/centres/new/", {**data, **change}).status_code,
                    400,
                )
        create.assert_not_called()
        path = "/centres/new/"
        stale = self.client.post(path, {**data, "action": "correct"})
        self.assertEqual(stale.status_code, 400)
        self.assertFalse(LocationPage(stale).fields.get("proposal"))
        manual = self.post_form(path, stale, "correct", latitude="0", longitude="-5.5")
        self.assertEqual(manual.status_code, 200)
        confirmed = self.post_form(
            path, manual, "confirm_location", location_confirmed="on"
        )
        self.assertEqual(
            self.post_form(path, confirmed, "save_centre").status_code, 302
        )
        payload = create.call_args.args[1]
        self.assertEqual(
            (
                payload["latitude"],
                payload["longitude"],
                payload["location_source"],
                payload["location_confirmed"],
            ),
            (0, -5.5, "manual", True),
        )
        self.assertNotIn("lookup_receipt", payload)
        self.assertNotIn("proposal", payload)

    @patch("config.views.create_centre")
    def test_proposal_requires_live_matching_snapshot_and_valid_pair(self, create):
        data = {
            **self.values,
            "action": "confirm_location",
            "location_mode": "proposal",
            "latitude": "0",
            "longitude": "-2.2",
            "location_confirmed": "on",
            "proposal": self.signed_preview(),
        }
        for change in (
            {"latitude": "91"},
            {"longitude": ""},
            {"location_confirmed": ""},
            {"proposal": self.signed_preview(expired=True)},
            {"proposal": self.signed_preview(staff=self.reader.pk)},
            {"proposal": "invalid"},
        ):
            with self.subTest(fields=tuple(change)):
                self.assertEqual(
                    self.client.post("/centres/new/", {**data, **change}).status_code,
                    400,
                )
        create.assert_not_called()

    @patch("config.views.create_centre")
    def test_keep_and_clear_still_validate_address_and_postcode(self, create):
        for mode in ("keep", "clear"):
            for bad in ({"address": "a" * 251}, {"postcode": "BL3"}):
                with self.subTest(mode=mode, field=tuple(bad)):
                    response = self.client.post(
                        "/centres/new/", {**self.values, **bad, "location_mode": mode}
                    )
                    self.assertEqual(response.status_code, 400)
        create.assert_not_called()

    def test_inactive_coordinates_cannot_block_native_form_submission(self):
        response = self.client.get("/centres/new/")
        for key in ("latitude", "longitude"):
            with self.subTest(key=key):
                control = str(response.context["location_form"][key])
                self.assertIn('type="text"', control)
                self.assertIn('inputmode="decimal"', control)
                self.assertNotIn(" required", control)

    def post_form(self, path, page, action, **changes):
        """Submit the clicked button with the controls a non-JavaScript client receives."""
        rendered = LocationPage(page)
        self.assertIn(action, rendered.actions)
        return self.client.post(path, {**rendered.fields, **changes, "action": action})

    def assert_preview(self, page, expected):
        frames = LocationPage(page).frames
        self.assertEqual(len(frames), 1)
        self.assertEqual(frames[0]["sandbox"], "allow-scripts")
        self.assertEqual(frames[0]["referrerpolicy"], "origin")
        document = frames[0]["srcdoc"]
        self.assertIn("Content-Security-Policy", document)
        self.assertEqual(FrameMarkers().read(document), [expected])

    @override_settings(
        HEATSHIELD_MAPS_ENABLED=True,
        HEATSHIELD_GOOGLE_MAPS_API_KEY="fictional-browser-key",
        HEATSHIELD_GOOGLE_MAPS_MAP_ID="DEMO_MAP_ID",
    )
    @patch("config.views.create_centre")
    @patch("config.views.lookup_centre_location")
    def test_lookup_correct_confirm_and_save_without_javascript(self, lookup, create):
        lookup.return_value = self.proposal
        path = "/centres/new/"
        initial = self.client.get(path)
        self.assertNotContains(initial, '<select name="location_mode"')
        found = self.post_form(path, initial, "lookup", **self.values)
        for text in (
            "Location found",
            "Please check the approximate location before saving.",
            "Advanced location settings",
            "Find location again",
            "I confirm this location is correct",
        ):
            self.assertContains(found, text)
        self.assert_preview(
            found, {"latitude": 0, "longitude": -2.2, "label": "Approximate location"}
        )
        self.assertNotIn("remove_location", LocationPage(found).actions)

        unconfirmed = self.post_form(path, found, "save_centre")
        self.assertEqual(unconfirmed.status_code, 400)

        invalid = self.post_form(
            path, found, "correct", latitude="unknown", longitude="-4.5"
        )
        self.assertEqual(invalid.status_code, 400)
        self.assertTrue(invalid.context["location_form"]["latitude"].errors)
        self.assertFalse(LocationPage(invalid).frames)
        corrected = self.post_form(
            path, found, "correct", latitude="1.25", longitude="-4.5"
        )
        self.assertEqual(corrected.status_code, 200)
        manual = {"latitude": 1.25, "longitude": -4.5, "label": "Corrected location"}
        self.assert_preview(corrected, manual)
        self.assertContains(corrected, "query=1.25%2C-4.5")
        self.assertNotContains(corrected, "query=0%2C-2.2")
        self.assertEqual(
            self.post_form(path, corrected, "confirm_location").status_code, 400
        )
        stale = self.post_form(
            path, corrected, "confirm_location", location_confirmed="on", latitude="2"
        )
        self.assertEqual(stale.status_code, 400)
        self.assert_preview(stale, {**manual, "latitude": 2})
        self.assertFalse(LocationPage(stale).fields.get("confirmed_preview"))
        confirmed = self.post_form(
            path, corrected, "confirm_location", location_confirmed="on"
        )
        self.assertEqual(confirmed.status_code, 200)
        create.assert_not_called()
        self.assertEqual(
            self.post_form(path, confirmed, "save_centre").status_code, 302
        )
        payload = create.call_args.args[1]
        self.assertEqual(
            (
                payload["latitude"],
                payload["longitude"],
                payload["location_source"],
                payload["location_confirmed"],
            ),
            (1.25, -4.5, "manual", True),
        )
        self.assertNotIn("lookup_receipt", payload)

    @patch("config.views.create_centre")
    @patch("config.views.lookup_centre_location")
    def test_omitting_action_and_form_marker_cannot_bypass_confirmation(
        self, lookup, create
    ):
        lookup.return_value = self.proposal
        path = "/centres/new/"
        found = self.post_form(path, self.client.get(path), "lookup", **self.values)
        confirmed = self.post_form(
            path, found, "confirm_location", location_confirmed="on"
        )
        for page, changes in (
            (found, {}),
            (found, {"location_mode": "manual"}),
            (confirmed, {"longitude": "-5"}),
            (confirmed, {"confirmed_preview": "bad-confirmation"}),
        ):
            with self.subTest(changes=changes):
                post = {
                    **LocationPage(page).fields,
                    "location_confirmed": "on",
                    **changes,
                }
                post.pop("location_workflow", None)
                self.assertNotIn("action", post)
                self.assertEqual(self.client.post(path, post).status_code, 400)
        create.assert_not_called()

    @override_settings(HEATSHIELD_MAPS_ENABLED=False)
    @patch("config.views.create_centre")
    @patch("config.views.lookup_centre_location")
    def test_keyless_lookup_confirms_but_address_or_postcode_changes_invalidate_it(
        self, lookup, create
    ):
        lookup.return_value = self.proposal
        path = "/centres/new/"
        found = self.post_form(path, self.client.get(path), "lookup", **self.values)
        self.assertContains(found, "Preview on Google Maps")
        self.assertContains(found, "Map preview unavailable")
        self.assertContains(found, "https://www.google.com/maps/search/")
        self.assertEqual(LocationPage(found).frames, [])
        equivalent = self.post_form(
            path, found, "correct", latitude="0.00", longitude="-2.200"
        )
        self.assertContains(equivalent, "Approximate location")
        confirmed = self.post_form(
            path, equivalent, "confirm_location", location_confirmed="on"
        )
        self.assertEqual(confirmed.status_code, 200)
        for change in ({"address": "Other fictional venue"}, {"postcode": "M1 1AA"}):
            with self.subTest(change=change):
                rejected = self.post_form(path, confirmed, "save_centre", **change)
                self.assertEqual(rejected.status_code, 400)
                fields = LocationPage(rejected).fields
                self.assertFalse(fields.get("proposal"))
                self.assertFalse(fields.get("confirmed_preview"))
                self.assertFalse(fields.get("location_confirmed"))
                self.assertNotIn("confirm_location", LocationPage(rejected).actions)
                self.assertNotContains(
                    rejected, "https://www.google.com/maps/search/", status_code=400
                )
        create.assert_not_called()
        self.assertEqual(
            self.post_form(path, confirmed, "save_centre").status_code, 302
        )
        payload = create.call_args.args[1]
        self.assertEqual(payload["lookup_receipt"], self.proposal["lookup_receipt"])
        self.assertEqual(payload["location_source"], "postcode")

    @patch("config.views.create_centre")
    @patch("config.views.lookup_centre_location")
    def test_correct_cannot_renew_an_expired_or_context_mismatched_preview(
        self, lookup, create
    ):
        lookup.return_value = self.proposal
        path = "/centres/new/"
        found = self.post_form(path, self.client.get(path), "lookup", **self.values)
        for change in (
            {"proposal": self.signed_preview(expired=True)},
            {"address": "Another fictional hall"},
            {"postcode": "M1 1AA"},
            {"proposal": self.signed_preview(staff=self.reader.pk)},
        ):
            with self.subTest(changed_field=next(iter(change))):
                rejected = self.post_form(path, found, "correct", **change)
                self.assertEqual(rejected.status_code, 400)
                form = LocationPage(rejected)
                self.assertFalse(form.fields.get("proposal"))
                self.assertFalse(form.fields.get("confirmed_preview"))
                self.assertNotIn("confirm_location", form.actions)
                self.assertNotContains(
                    rejected, "Preview on Google Maps", status_code=400
                )
        lookup.assert_called_once()
        manual = self.post_form(path, rejected, "correct", latitude="1", longitude="-3")
        self.assertContains(manual, "Corrected location")
        consent = self.post_form(
            path, manual, "confirm_location", location_confirmed="on"
        )
        create.assert_not_called()
        self.assertEqual(self.post_form(path, consent, "save_centre").status_code, 302)
        self.assertEqual(create.call_args.args[1]["location_source"], "manual")
        self.assertNotIn("lookup_receipt", create.call_args.args[1])

    @patch("config.views.update_centre")
    @patch("config.views.fetch_centre")
    def test_correcting_saved_postcode_coordinates_requires_a_changed_point(
        self, fetch, update
    ):
        fetch.return_value = centre(
            **{**self.values, "capacity": 4, "postcode": "BL3 5AB"},
            latitude=0,
            longitude=-2.2,
            location_source="postcode",
        )
        path = "/centres/7/edit/"
        saved = self.client.get(path)
        self.assertFalse(LocationPage(saved).fields.get("proposal"))
        unchanged = self.post_form(
            path, saved, "correct", latitude="0.00", longitude="-2.200"
        )
        self.assertContains(unchanged, "Approximate location", status_code=400)
        self.assertFalse(LocationPage(unchanged).fields.get("proposal"))
        self.assertNotIn("confirm_location", LocationPage(unchanged).actions)
        self.assertEqual(
            self.post_form(path, unchanged, "save_centre").status_code, 302
        )
        update.assert_not_called()
        corrected = self.post_form(path, saved, "correct", latitude="1", longitude="-3")
        self.assertContains(corrected, "Corrected location")
        consent = self.post_form(
            path, corrected, "confirm_location", location_confirmed="on"
        )
        update.assert_not_called()
        self.assertEqual(self.post_form(path, consent, "save_centre").status_code, 302)
        payload = update.call_args.args[2]
        self.assertEqual(
            (payload["latitude"], payload["longitude"], payload["location_source"]),
            (1, -3, "manual"),
        )
        self.assertNotIn("lookup_receipt", payload)

    @patch("config.views.update_centre")
    @patch("config.views.lookup_centre_location")
    @patch("config.views.fetch_centre")
    def test_cancel_preview_preserves_saved_point_and_only_deliberate_removal_clears_it(
        self, fetch, lookup, update
    ):
        fetch.return_value = centre(
            **{**self.values, "capacity": 4, "postcode": "BL3 5AB"},
            latitude=0,
            longitude=10,
            location_source="manual",
        )
        lookup.return_value = self.proposal
        path = "/centres/7/edit/"
        saved = self.client.get(path)
        self.assertContains(saved, "Confirmed location")
        self.assertContains(saved, "Remove saved location")
        found = self.post_form(path, saved, "lookup")
        cancelled = self.post_form(path, found, "cancel_preview")
        self.assertContains(cancelled, "Confirmed location")
        self.assertEqual(
            self.post_form(path, cancelled, "save_centre").status_code, 302
        )
        remove = self.post_form(path, saved, "remove_location")
        self.assertEqual(remove.status_code, 200)
        self.assertEqual(LocationPage(remove).fields["location_mode"], "clear")
        self.assertEqual(
            self.post_form(path, remove, "save_centre", removal="").status_code, 409
        )
        restored = self.post_form(path, remove, "cancel_preview")
        self.assertEqual(self.post_form(path, restored, "save_centre").status_code, 302)
        update.assert_not_called()
        self.assertEqual(self.post_form(path, remove, "save_centre").status_code, 302)
        self.assertEqual(
            update.call_args.args[2],
            {
                "latitude": None,
                "longitude": None,
                "location_source": None,
                "expected_location": {
                    "address": self.values["address"],
                    "postcode": "BL3 5AB",
                    "latitude": 0,
                    "longitude": 10,
                    "location_source": "manual",
                },
            },
        )

        fetch.return_value = {**fetch.return_value, "latitude": 1}
        update.reset_mock()
        self.assertEqual(self.post_form(path, remove, "save_centre").status_code, 409)
        update.assert_not_called()

        # A competing clear also invalidates the pending removal and its accompanying edits.
        fetch.return_value = {
            **fetch.return_value,
            "latitude": None,
            "longitude": None,
            "location_source": None,
        }
        rejected = self.post_form(
            path, remove, "save_centre", name="Uncommitted fictional rename"
        )
        self.assertEqual(rejected.status_code, 409)
        update.assert_not_called()
        empty = self.client.get(path)
        self.assertEqual(
            self.post_form(
                path, empty, "save_centre", location_mode="clear"
            ).status_code,
            302,
        )
        update.assert_not_called()

    @override_settings(
        HEATSHIELD_MAPS_ENABLED=True,
        HEATSHIELD_GOOGLE_MAPS_API_KEY="fictional-browser-key",
        HEATSHIELD_GOOGLE_MAPS_MAP_ID="DEMO_MAP_ID",
    )
    @patch("config.views.fetch_active_bookings", return_value=[])
    @patch("config.views.fetch_reassignment_bookings", return_value=[])
    @patch("config.views.get_cooling_centres")
    def test_card_preview_loads_only_the_selected_valid_centre(
        self, listing, reassignment, active
    ):
        listing.return_value = [
            centre(
                name="North Hall",
                id=7,
                latitude=1,
                longitude=-2,
                location_source="manual",
            ),
            centre(
                name="South Hall",
                id=8,
                latitude=2,
                longitude=-3,
                postcode="BL3 5AB",
                location_source="postcode",
            ),
            centre(name="East Hall", id=9),
        ]
        path = "/centres/"
        collapsed = self.client.get(path)
        self.assertEqual(LocationPage(collapsed).frames, [])
        self.assertContains(collapsed, 'name="preview"', count=2)
        self.assertContains(collapsed, "Get directions", count=2)
        for centre_id in ("7", "8", "9", "wrong", "999"):
            with self.subTest(centre_id=centre_id):
                selected = self.client.get(path, {"preview": centre_id})
                self.assertContains(selected, "East Hall")
                if centre_id in ("7", "8"):
                    lat, lon, label = (
                        (1, -2, "Confirmed location")
                        if centre_id == "7"
                        else (2, -3, "Approximate location")
                    )
                    self.assert_preview(
                        selected, {"latitude": lat, "longitude": lon, "label": label}
                    )
                else:
                    self.assertEqual(LocationPage(selected).frames, [])
        with self.settings(HEATSHIELD_GOOGLE_MAPS_API_KEY=""):
            fallback = self.client.get(path, {"preview": "7"})
        self.assertEqual(LocationPage(fallback).frames, [])
        self.assertContains(fallback, "https://www.google.com/maps/dir/")

    @override_settings(
        HEATSHIELD_MAPS_ENABLED=True,
        HEATSHIELD_GOOGLE_MAPS_API_KEY="fictional-browser-key",
        HEATSHIELD_GOOGLE_MAPS_MAP_ID="DEMO_MAP_ID",
    )
    @patch("config.views.get_cooling_centres")
    def test_workspace_markers_match_the_eligible_centres_and_their_current_status(
        self, listing
    ):
        records = [
            centre(id=3, name="North Hall", is_open=True, available_places=4),
            centre(id=5, name="South Hall", is_open=True),
            centre(id=7, name="West Hall"),
            centre(id=9, name="Archive Hall", is_archived=True),
        ]
        listing.return_value = [
            dict(row, latitude=index, longitude=-2, location_source="manual")
            for index, row in enumerate(records)
        ] + [centre(name="East Hall")]
        page = self.client.get("/centres/map/")
        frames = LocationPage(page).frames
        self.assertEqual(len(frames), 1)
        points = FrameMarkers().read(frames[0]["srcdoc"])
        self.assertEqual(
            [(p["name"], p["map_status"], p["available_places"]) for p in points],
            [
                ("North Hall", "Open", 4),
                ("South Hall", "Full", 0),
                ("West Hall", "Closed", 0),
            ],
        )
        for index in range(3):
            self.assertContains(page, f'id="directions-{index}"')
        self.assertContains(page, "East Hall")
        self.assertNotContains(page, "Archive Hall")
