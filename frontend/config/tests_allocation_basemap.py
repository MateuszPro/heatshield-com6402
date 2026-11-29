"""Exercise the neutral map document independently of any simulation."""

import json
from html.parser import HTMLParser
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase, override_settings
from django.urls import reverse

from .api_tokens import VIEWERS_GROUP
from .flask_client import FlaskAPIError


class FrameData(HTMLParser):
    def __init__(self, response):
        super().__init__()
        self.fields = {}
        self.key = None
        self.feed(response.content.decode())

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "script" and attributes.get("type") == "application/json":
            self.key = attributes["id"]

    def handle_data(self, data):
        if self.key:
            self.fields[self.key] = json.loads(data)

    def handle_endtag(self, tag):
        if tag == "script":
            self.key = None


@override_settings(
    HEATSHIELD_MAPS_ENABLED=True,
    HEATSHIELD_GOOGLE_MAPS_API_KEY="fictional-test-key",
    HEATSHIELD_GOOGLE_MAPS_MAP_ID="DEMO_MAP_ID",
)
class AllocationBasemapTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.viewer = get_user_model().objects.create_user(
            "fictional-viewer", is_staff=True
        )
        cls.viewer.groups.add(Group.objects.create(name=VIEWERS_GROUP))
        cls.url = reverse("allocation-basemap")

    @patch("config.centre_maps.get_cooling_centres")
    def test_document_has_only_configuration_parent_origin_and_coarse_catalogue_bounds(
        self, catalogue
    ):
        self.client.force_login(self.viewer)
        # Includes a closed source and a full centre. Neither status filters the camera.
        catalogue.return_value = [
            {
                "id": 73,
                "name": "private-demo-source",
                "latitude": 51.03429,
                "longitude": 179.91,
                "is_open": False,
            },
            {
                "id": 411,
                "name": "private-demo-full",
                "latitude": 51.29836,
                "longitude": -179.81,
                "available_places": 0,
            },
            {
                "id": 55,
                "name": "private-demo-missing",
                "latitude": None,
                "longitude": None,
            },
        ]
        page = self.client.get(
            self.url, HTTP_REFERER="http://testserver/centres/73/closure-impact/"
        )
        self.assertEqual(page.status_code, 200)
        catalogue.assert_called_once_with(self.viewer)
        fields = FrameData(page).fields
        self.assertEqual(
            set(fields), {"catalogue-bounds", "configuration", "parent-origin"}
        )
        self.assertEqual(
            fields["catalogue-bounds"],
            {"west": 179.75, "east": -179.75, "south": 51, "north": 51.5},
        )
        self.assertEqual(fields["parent-origin"], "http://testserver")
        for private in (
            "private-demo",
            "51.03429",
            "179.91",
            "/centres/73/",
            "booking_id",
            "greedy_v1",
            "ssap_v1",
        ):
            self.assertNotContains(page, private)
        self.assertContains(page, "default-src 'none'")
        self.assertIn("sandbox allow-scripts;", page.headers["Content-Security-Policy"])
        self.assertNotIn("allow-same-origin", page.headers["Content-Security-Policy"])
        self.assertIn("frame-ancestors 'self'", page.headers["Content-Security-Policy"])
        self.assertEqual(page.headers["X-Frame-Options"], "SAMEORIGIN")
        self.assertEqual(page.headers["Referrer-Policy"], "no-referrer")
        self.assertIn("no-store", page.headers["Cache-Control"])

    @patch("config.centre_maps.get_cooling_centres")
    def test_empty_or_unavailable_catalogue_uses_the_same_national_view(
        self, catalogue
    ):
        self.client.force_login(self.viewer)
        catalogue.return_value = []
        empty = FrameData(self.client.get(self.url)).fields
        catalogue.side_effect = FlaskAPIError("unavailable")
        failed = FrameData(self.client.get(self.url)).fields
        self.assertEqual(empty, failed)
        self.assertEqual(
            empty["catalogue-bounds"],
            {"west": -8.5, "east": 2, "south": 49.5, "north": 61},
        )

    @patch("config.centre_maps.get_cooling_centres")
    def test_requires_booking_read_and_rejects_parameters_before_retrieving_catalogue(
        self, catalogue
    ):
        self.assertEqual(self.client.get(self.url).status_code, 403)
        staff = get_user_model().objects.create_user("fictional-other", is_staff=True)
        self.client.force_login(staff)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.client.force_login(self.viewer)
        response = self.client.get(self.url, {"centre": "73"})
        self.assertNotContains(response, "maps.googleapis.com", status_code=400)
        self.assertEqual(self.client.post(self.url).status_code, 405)
        with self.settings(HEATSHIELD_MAPS_ENABLED=False):
            self.assertNotContains(
                self.client.get(self.url), "maps.googleapis.com", status_code=503
            )
        catalogue.assert_not_called()
