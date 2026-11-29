"""Exercise the numerical chart layouts and rendered staff workspace with fictional data."""

from collections import Counter
from copy import deepcopy
from unittest.mock import patch

from config.api import APIError
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from . import closure_impact as workspace
from .api_tokens import EDITORS_GROUP, REQUEST_VIEWERS_GROUP, VIEWERS_GROUP
from .closure_impact_charts import geographical_plot, sankey_layout


def example():
    source = {
        "id": 8,
        "name": "Fictional Orchard",
        "is_open": False,
        "position": {"latitude": 0, "longitude": 179.9},
    }
    dest = {
        "id": 9007199254740993,
        "name": "<Fictional Willow>",
        "capacity": 4,
        "active": 1,
        "available": 3,
        "position": {"latitude": 0, "longitude": -179.9},
    }
    bookings = [
        {
            "booking_id": 2,
            "request_id": 8,
            "priority": "high",
            "flagged": True,
            "ineligibility": None,
        },
        {
            "booking_id": 3,
            "request_id": 9,
            "priority": None,
            "flagged": True,
            "ineligibility": "request_unavailable",
        },
    ]
    plan = {
        "allocated": 1,
        "unallocated": 1,
        "allocated_by_priority": {"urgent": 0, "high": 1, "medium": 0, "low": 0},
        "known_count": 0,
        "unknown_count": 1,
        "approx_known_total_m": 0,
        "capacity_violations": 0,
        "elapsed_us": 102,
        "projections": [
            {
                "centre_id": dest["id"],
                "incoming": 1,
                "projected_active": 2,
                "projected_available": 2,
            }
        ],
        "outcomes": [
            {
                "booking_id": 2,
                "destination_id": dest["id"],
                "approx_distance_m": None,
                "distance_state": "resident_missing",
                "reason": "recommended",
            },
            {
                "booking_id": 3,
                "destination_id": None,
                "approx_distance_m": None,
                "distance_state": "not_assigned",
                "reason": "ineligible",
            },
        ],
        "graph": {
            "vertices": 4,
            "forward_edges": 3,
            "residual_edges": 6,
            "maximum_flow": 1,
            "augmentations": 1,
        },
    }
    greedy = deepcopy(plan)
    greedy["graph"] = None
    return {
        "mode": "existing_closure",
        "policy_version": "closure-impact-v1",
        "advisory_only": True,
        "snapshot_at": "2026-07-01T09:00:00.000Z",
        "generated_at": "2026-07-01T09:00:00.001Z",
        "bookings": bookings,
        "destinations": [dest],
        "source": source,
        "impact": {
            "affected": 2,
            "eligible": 1,
            "ineligible": 1,
            "available_places": 3,
            "has_open_alternative": True,
        },
        "plans": {"ssap_v1": plan, "greedy_v1": greedy},
        "limitations": [
            "snapshot_only",
            "straight_line_distance",
            "manual_location_review",
        ],
    }


class ChartTests(SimpleTestCase):
    def test_flow_conservation_and_per_booking_thickness(self):
        counts = Counter({("urgent", 7): 2, ("low", 7): 1, ("low", None): 3})
        chart = sankey_layout(counts, {7: "Fictional Centre"})
        self.assertEqual(sum(link["count"] for link in chart["links"]), 6)
        self.assertEqual(sum(node["count"] for node in chart["right"]), 6)
        self.assertEqual(
            len({link["thickness"] / link["count"] for link in chart["links"]}), 1
        )
        self.assertEqual(chart["right"][-1]["label"], "Unallocated")
        self.assertEqual(chart["right"][-1]["count"], 3)

    def test_date_line_and_collocated_markers_keep_all_centres(self):
        data = example()
        destinations = [
            {**data["destinations"][0], "id": n + 10, "incoming": 1, "key": f"D{n + 1}"}
            for n in range(32)
        ]
        plot = geographical_plot(data["source"], destinations)
        self.assertEqual(len(plot["markers"]), 33)
        self.assertEqual(len({(m["x"], m["y"]) for m in plot["markers"]}), 33)
        self.assertEqual(sum(edge["count"] for edge in plot["connections"]), 32)
        self.assertLess(plot["markers"][0]["anchor_x"], plot["markers"][1]["anchor_x"])

    def test_missing_source_or_destination_supports_partial_and_empty_plots(self):
        data = example()
        source = {**data["source"], "position": None}
        dest = {**data["destinations"][0], "incoming": 1, "key": "D1"}
        self.assertEqual(geographical_plot(source, [dest])["connections"], [])
        self.assertEqual(
            geographical_plot(source, [{**dest, "position": None}])["markers"], []
        )

    def test_distance_display_uses_privacy_rounded_miles(self):
        for metres, expected in (
            (0, "Under 0.04 mi"),
            (100, "≈ 0.06 mi"),
            (200, "≈ 0.12 mi"),
            (5_500, "≈ 3.42 mi"),
            (56_100, "≈ 34.86 mi"),
            (70_000, "≈ 43.50 mi"),
        ):
            with self.subTest(metres=metres):
                self.assertEqual(workspace._distance(metres), expected)
        self.assertEqual(
            workspace._known_total({"known_count": 0, "approx_known_total_m": 0}),
            "No known distances",
        )
        self.assertEqual(
            workspace._known_mean({"known_count": 0, "approx_known_total_m": 0}),
            "Not applicable",
        )
        self.assertEqual(
            workspace._known_mean({"known_count": 3, "approx_known_total_m": 100}),
            "Under 0.04 mi",
        )
        self.assertEqual(
            workspace._known_mean({"known_count": 2, "approx_known_total_m": 300}),
            "≈ 0.12 mi",
        )

    def test_public_distance_comparison_requires_matched_population_and_precision(self):
        data = example()
        opt, greedy = data["plans"].values()
        for plan in (opt, greedy):
            plan["known_count"] = 1
            plan["unknown_count"] = 0
            plan["outcomes"][0].update(distance_state="known", approx_distance_m=200)
            plan["approx_known_total_m"] = 200
        self.assertIn("same", workspace.distance_comparison(opt, greedy).lower())
        greedy["approx_known_total_m"] = 400
        self.assertIn("50%", workspace.distance_comparison(opt, greedy))
        opt["approx_known_total_m"] = 0
        self.assertIn("under 0.04 mi", workspace.distance_comparison(opt, greedy))
        opt["approx_known_total_m"] = 39_900
        greedy["approx_known_total_m"] = 40_000
        self.assertIn("Less than 1%", workspace.distance_comparison(opt, greedy))
        greedy["outcomes"][0]["booking_id"] = 45
        self.assertNotIn("%", workspace.distance_comparison(opt, greedy))


class WorkspaceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_user(
            "fictional_staff", is_staff=True
        )
        cls.viewer = Group.objects.create(name=VIEWERS_GROUP)
        cls.reader = Group.objects.create(name=REQUEST_VIEWERS_GROUP)
        cls.editor = Group.objects.create(name=EDITORS_GROUP)
        cls.url = reverse("closure-impact", args=[8])

    @override_settings(HEATSHIELD_MAPS_ENABLED=False)
    @patch("config.closure_impact.fetch_closure_impact")
    def test_both_plans_available_without_scripts_and_no_provider_payload(self, fetch):
        self.staff.groups.add(self.editor, self.reader)
        self.client.force_login(self.staff)
        fetch.return_value = example()
        result = self.client.get(self.url)
        self.assertEqual(result.status_code, 200)
        fetch.assert_called_once()
        for plan in ("ssap_v1", "greedy_v1"):
            self.assertContains(result, f'id="plan-{plan}"')
        self.assertContains(result, "9007199254740993")
        self.assertContains(result, "&lt;Fictional Willow&gt;")
        self.assertContains(result, "Review location suitability")
        self.assertContains(result, "/centres/#reassignment-heading")
        self.assertContains(result, 'href="/centres/map/"')
        self.assertNotContains(result, "maps.googleapis.com")
        self.assertNotContains(result, "<iframe")
        self.assertNotContains(result, "data-allocation-basemap")
        self.assertIn("no-store", result.headers["Cache-Control"])
        self.assertEqual(result.headers["Referrer-Policy"], "no-referrer")

    @override_settings(
        HEATSHIELD_MAPS_ENABLED=True,
        HEATSHIELD_GOOGLE_MAPS_API_KEY="fictional-map-test-key",
        HEATSHIELD_GOOGLE_MAPS_MAP_ID="DEMO_MAP_ID",
    )
    @patch("config.closure_impact.fetch_closure_impact")
    def test_configured_workspace_exposes_only_a_neutral_map_url(self, fetch):
        self.staff.groups.add(self.viewer, self.reader)
        self.client.force_login(self.staff)
        fetch.return_value = example()
        result = self.client.get(self.url)
        self.assertContains(
            result, 'data-allocation-basemap="/maps/allocation-basemap/"', count=1
        )
        self.assertContains(result, "allocation-flow-map.js", count=1)
        self.assertNotContains(result, "fictional-map-test-key")
        self.assertNotContains(result, "maps.googleapis.com")
        self.assertNotContains(result, "srcdoc=")
        self.assertNotContains(result, "<iframe")
        self.assertContains(result, 'class="ci-geography"', count=2)
        self.assertEqual(result.headers["Referrer-Policy"], "no-referrer")
        fetch.assert_called_once_with(self.staff, 8)

    @patch("config.closure_impact.fetch_closure_impact")
    def test_missing_group_and_unauthenticated_redirect_make_no_flask_call(self, fetch):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 302)
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertEqual(response.headers["Referrer-Policy"], "no-referrer")
        self.staff.groups.add(self.viewer)
        self.client.force_login(self.staff)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 403)
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertEqual(response.headers["Referrer-Policy"], "no-referrer")
        fetch.assert_not_called()

    @override_settings(DEBUG=False)
    @patch(
        "config.closure_impact.fetch_closure_impact",
        side_effect=RuntimeError("fictional failure"),
    )
    def test_unexpected_server_error_receives_simulation_headers(self, fetch):
        self.staff.groups.add(self.viewer, self.reader)
        client = Client(raise_request_exception=False)
        client.force_login(self.staff)
        response = client.get(self.url)
        fetch.assert_called_once()
        self.assertNotContains(response, "fictional failure", status_code=500)
        self.assertIn("no-store", response.headers.get("Cache-Control", ""))
        self.assertEqual(response.headers["Referrer-Policy"], "no-referrer")

    @override_settings(DEBUG=False)
    @patch("config.closure_impact.fetch_closure_impact")
    def test_middleware_rejections_preserve_per_resource_headers(self, fetch):
        client = Client(enforce_csrf_checks=True)
        for url, no_store, referrer in (
            (self.url, True, "no-referrer"),
            (reverse("request-location-action", args=[8]), True, "same-origin"),
            (reverse("centres"), False, "same-origin"),
        ):
            with self.subTest(url=url):
                response = client.post(url, {})
                self.assertEqual(response.status_code, 403)
                self.assertEqual(
                    "no-store" in response.headers.get("Cache-Control", ""), no_store
                )
                self.assertEqual(response.headers["Referrer-Policy"], referrer)
        fetch.assert_not_called()

    @override_settings(SECURE_SSL_REDIRECT=True)
    def test_security_redirect_before_resolution_receives_simulation_headers(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 301)
        self.assertIn("no-store", response.headers.get("Cache-Control", ""))
        self.assertEqual(response.headers["Referrer-Policy"], "no-referrer")
        unrelated = self.client.get("/unrelated/closure-impact/")
        self.assertEqual(unrelated.status_code, 301)
        self.assertNotIn("no-store", unrelated.headers.get("Cache-Control", ""))
        self.assertNotEqual(unrelated.headers.get("Referrer-Policy"), "no-referrer")

    @patch("config.closure_impact.fetch_closure_impact")
    def test_size_failure_shows_no_fabricated_empty_or_success(self, fetch):
        self.staff.groups.add(self.viewer, self.reader)
        self.client.force_login(self.staff)
        fetch.side_effect = APIError(
            "simulation_limit_exceeded", "private details", 409
        )
        result = self.client.get(self.url)
        self.assertContains(result, "supported", status_code=409)
        self.assertNotContains(result, "private details", status_code=409)
        self.assertNotContains(result, 'id="plan-ssap_v1"', status_code=409)

    @patch("config.closure_impact.fetch_closure_impact")
    def test_empty_snapshot_has_defined_coverage_and_capacity(self, fetch):
        self.staff.groups.add(self.viewer, self.reader)
        self.client.force_login(self.staff)
        data = example()
        data.update(bookings=[], destinations=[])
        data["impact"] = {
            "affected": 0,
            "eligible": 0,
            "ineligible": 0,
            "available_places": 0,
            "has_open_alternative": False,
        }
        for plan in data["plans"].values():
            plan.update(
                allocated=0, unallocated=0, unknown_count=0, projections=[], outcomes=[]
            )
            plan["allocated_by_priority"]["high"] = 0
            if plan["graph"]:
                plan["graph"] = dict.fromkeys(plan["graph"], 0)
        fetch.return_value = data
        result = self.client.get(self.url)
        self.assertContains(result, "Affected coverage not applicable")
        self.assertContains(result, "No eligible alternatives to project")
        self.assertContains(result, "No affected bookings to inspect")
        self.assertContains(result, "No known distances")
        self.assertNotContains(result, "/centres/#reassignment-heading")

    @patch("config.closure_impact.fetch_closure_impact")
    def test_open_centre_preserved_flag_and_short_known_distance(self, fetch):
        self.staff.groups.add(self.viewer, self.reader)
        self.client.force_login(self.staff)
        data = example()
        data["source"]["is_open"] = True
        data["mode"] = "prospective_closure"
        for plan in data["plans"].values():
            plan["outcomes"][0].update(distance_state="known", approx_distance_m=0)
            plan.update(known_count=1, unknown_count=0)
        fetch.return_value = data
        result = self.client.get(self.url)
        self.assertContains(result, "Prospective closure")
        self.assertContains(result, "Currently flagged.")
        self.assertContains(result, "Under 0.04 mi")
        self.assertNotContains(result, "Under 50 m")
        self.assertNotContains(result, "Review location suitability")
        self.assertNotContains(result, "/centres/#reassignment-heading")

    @patch("config.closure_impact.fetch_closure_impact")
    def test_both_plans_display_miles_in_every_distance_component(self, fetch):
        self.staff.groups.add(self.viewer, self.reader)
        self.client.force_login(self.staff)
        data = example()
        for key, metres in (("ssap_v1", 56_100), ("greedy_v1", 70_000)):
            plan = data["plans"][key]
            plan["outcomes"][0].update(
                distance_state="known", approx_distance_m=metres
            )
            plan.update(known_count=1, unknown_count=0, approx_known_total_m=metres)
        fetch.return_value = data
        result = self.client.get(self.url)
        self.assertEqual(result.status_code, 200)
        for panel, expected in zip(
            result.context["panels"], ("≈ 34.86 mi", "≈ 43.50 mi"), strict=True
        ):
            self.assertEqual(panel["distance"], expected)
            self.assertEqual(panel["mean"], expected)
            self.assertEqual(panel["rows"][0]["distance"], expected)
            self.assertContains(result, expected, count=4)
        comparison = next(
            row for row in result.context["comparison"]
            if row["label"] == "Approximate known total"
        )
        self.assertEqual(comparison["left"], "≈ 34.86 mi")
        self.assertEqual(comparison["right"], "≈ 43.50 mi")
        self.assertContains(result, "approximate straight-line measures")
        self.assertNotContains(result, " km")
        self.assertNotContains(result, "Under 50 m")
        self.assertEqual(data["plans"]["ssap_v1"]["approx_known_total_m"], 56_100)
        self.assertEqual(data["plans"]["greedy_v1"]["approx_known_total_m"], 70_000)

    @patch("config.closure_impact.fetch_closure_impact")
    def test_validation_and_auth_failures_offer_recovery_without_retries(self, fetch):
        self.staff.groups.add(self.viewer, self.reader)
        self.client.force_login(self.staff)
        for status, code, expected in [
            (401, "unauthenticated", "Sign in"),
            (502, "invalid_api_response", "complete simulation could not be loaded"),
            (503, "simulation_busy", "Another simulation is running"),
        ]:
            with self.subTest(code=code):
                fetch.reset_mock()
                fetch.side_effect = APIError(
                    code, "fictional private upstream text", status
                )
                result = self.client.get(self.url)
                self.assertContains(result, expected, status_code=status)
                self.assertNotContains(
                    result, "fictional private upstream text", status_code=status
                )
                self.assertNotContains(result, 'id="plan-ssap_v1"', status_code=status)
                self.assertIn("no-store", result.headers["Cache-Control"])
                self.assertEqual(result.headers["Referrer-Policy"], "no-referrer")
                fetch.assert_called_once()
