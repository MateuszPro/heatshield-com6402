"""Staff dashboard aggregate contracts, permissions and independent panel states."""

from copy import deepcopy
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
import jwt

from .api import APIError, APIUnavailable, _decode_json
from .api_tokens import EDITORS_GROUP, REQUEST_EDITORS_GROUP, REQUEST_VIEWERS_GROUP
from .dashboard_reports import fetch_demand, fetch_occupancy
from .forms import CATEGORIES


def empty_demand():
    return {
        "generated_at": "2026-11-29T12:00:00.000Z",
        "kpis": dict(
            total=0,
            open=0,
            in_progress=0,
            completed=0,
            cancelled=0,
            outstanding=0,
            non_cancelled=0,
            open_percent=0,
            resolution_percent=None,
        ),
        "categories": {
            key: {"total": 0, "outstanding": 0}
            for key, _ in (*CATEGORIES, ("unknown", ""))
        },
        "areas": [],
        "age": dict(
            sample_count=0, excluded_count=0, mean_seconds=None, oldest_seconds=None
        ),
    }


def demand():
    data = empty_demand()
    data["kpis"].update(
        total=3,
        open=2,
        outstanding=2,
        non_cancelled=3,
        completed=1,
        open_percent=100,
        resolution_percent=33,
    )
    data["categories"]["cooling_space"].update(total=2, outstanding=2)
    data["categories"]["unknown"].update(total=1)
    data["areas"] = [
        dict(
            town_city="Demo town", area="<script>North</script>", total=2, outstanding=2
        ),
        dict(town_city=None, area=None, total=1, outstanding=0),
    ]
    data["age"].update(
        sample_count=1, excluded_count=1, mean_seconds=4200, oldest_seconds=4200
    )
    return data


def occupancy():
    return {
        "generated_at": "2026-11-29T12:03:45.100Z",
        "centres": [
            dict(
                id=3,
                name="Hall <east>",
                is_open=False,
                capacity=2,
                active_bookings=3,
                available_places=0,
                over_capacity=True,
                occupancy_percent=150.0,
            ),
            dict(
                id=9,
                name="Summer library",
                is_open=True,
                capacity=0,
                active_bookings=0,
                available_places=0,
                over_capacity=False,
                occupancy_percent=None,
            ),
        ],
    }


class AggregateContractTests(SimpleTestCase):
    def assert_invalid(self, fetch, initial, path, value):
        payload = deepcopy(initial)
        row = payload
        for key in path[:-1]:
            row = row[key]
        row[path[-1]] = value
        with (
            self.subTest(path=path, value=value),
            patch("config.dashboard_reports.request_json", return_value=payload),
        ):
            with self.assertRaises(APIError) as raised:
                fetch(object())
            self.assertEqual(
                (raised.exception.code, raised.exception.status),
                ("invalid_api_response", 502),
            )

    def test_demand_rejects_wrong_types_buckets_age_and_unreconciled_groups(self):
        duplicate = dict(
            town_city="DEMO TOWN", area="<SCRIPT>North</SCRIPT>", total=1, outstanding=0
        )
        for path, value in [
            (["generated_at"], "2026-02-30T12:00:00.000Z"),
            (["generated_at"], "2026-11-29T12:00:00"),
            (["categories", "other"], {"total": 0, "outstanding": 0}),
            (["categories", "cooling_space", "outstanding"], True),
            (["private_records"], []),
            (["kpis", "open_percent"], 999),
            (["kpis", "resolution_percent"], False),
            (["kpis", "total"], 4),
            (["areas", 1, "total"], 2),
            (["areas", 1], duplicate),
            (["areas", 1, "town_city"], "  "),
            (["areas", 1, "area"], "x\0y"),
            (["areas", 1, "area"], "unencodable\ud800"),
            (["age", "excluded_count"], 2),
            (["age", "mean_seconds"], 1.5),
            (["age", "oldest_seconds"], 4201),
        ]:
            self.assert_invalid(fetch_demand, demand(), path, value)
        self.assert_invalid(fetch_demand, empty_demand(), ["age", "mean_seconds"], 0)

    def test_mean_age_reconciles_with_the_oldest_sample_after_flooring(self):
        payload = demand()
        payload["age"].update(
            sample_count=2, excluded_count=0, mean_seconds=0, oldest_seconds=1
        )
        # Two ages of 0 and 1 seconds legitimately yield a floored mean of 0.
        with patch("config.dashboard_reports.request_json", return_value=payload):
            self.assertEqual(fetch_demand(object())["mean_label"], "0 s")
        self.assert_invalid(fetch_demand, payload, ["age", "oldest_seconds"], 4201)

    def test_occupancy_rejects_untrusted_schema_ids_and_inconsistent_values(self):
        for path, value in [
            (["centres"], {}),
            (["centres", 1, "id"], 3),
            (["centres", 1, "id"], -1),
            (["centres", 0, "capacity"], True),
            (["centres", 0, "active_bookings"], -1),
            (["centres", 0, "name"], None),
            (["centres", 0, "over_capacity"], 1),
            (["centres", 0, "available_places"], 1),
            (["centres", 0, "is_open"], 0),
            (["centres", 0, "occupancy_percent"], float("inf")),
            (["centres", 0, "occupancy_percent"], float("nan")),
            (["centres", 0, "occupancy_percent"], 100),
            (["centres", 1, "occupancy_percent"], 0),
            (["centres", 0, "address"], "private upstream field"),
        ]:
            self.assert_invalid(fetch_occupancy, occupancy(), path, value)

    def test_numeric_or_nesting_decoder_limits_are_controlled(self):
        for body in (b"1" * 10000, b"[" * 10000 + b"]" * 10000):
            with self.subTest(size=len(body)), self.assertRaises(APIError):
                _decode_json(body)


class DashboardPanelTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_user(
            "fictional-analyst", is_staff=True
        )
        cls.readers = Group.objects.create(name=REQUEST_VIEWERS_GROUP)
        cls.request_editors = Group.objects.create(name=REQUEST_EDITORS_GROUP)
        cls.booking_editors = Group.objects.create(name=EDITORS_GROUP)

    def setUp(self):
        self.client.force_login(self.staff)

    def test_request_only_staff_get_safe_demand_with_no_occupancy_or_record_reads(self):
        self.staff.groups.add(self.readers)
        with (
            patch(
                "config.dashboard_reports.request_json", return_value=demand()
            ) as transport,
            patch("config.views.fetch_requests") as record_list,
        ):
            page = self.client.get(reverse("home"))
        record_list.assert_not_called()
        self.assertEqual(
            [c.args[1] for c in transport.call_args_list], ["/api/reports/demand"]
        )
        self.assertContains(page, "&lt;script&gt;North&lt;/script&gt;")
        for label in [
            "Unknown category",
            "Area not recorded",
            "Town or city not recorded",
            "1 h 10 min",
            "Requests sampled",
            "Excluded timestamps",
            "Refresh dashboard",
            'scope="row"',
        ]:
            self.assertContains(page, label)
        self.assertNotContains(page, "Cooling-centre occupancy")
        self.assertNotContains(page, "New support request")
        self.assertIn("no-store", page.headers["Cache-Control"])

    def test_combined_editors_get_narrow_tokens_two_times_and_true_occupancy(self):
        self.staff.groups.add(self.request_editors, self.booking_editors)
        grants = []

        def transport(user, path, expected_status, token_issuer):
            self.assertEqual(expected_status, 200)
            token = token_issuer(user)
            grants.append(
                jwt.decode(
                    token,
                    settings.HEATSHIELD_API_JWT_SECRET,
                    algorithms=["HS256"],
                    audience="heatshield-flask",
                    issuer="heatshield-django",
                )["permissions"]
            )
            return demand() if path.endswith("/demand") else occupancy()

        with patch("config.dashboard_reports.request_json", side_effect=transport):
            page = self.client.get("/")
        self.assertEqual(grants, [["requests:read"], ["bookings:read"]])
        for label in (
            "150%",
            "Over capacity",
            "Closed",
            "Not available",
            "Hall &lt;east&gt;",
            "New support request",
            'datetime="2026-11-29T12:00:00.000Z"',
            'datetime="2026-11-29T12:03:45.100Z"',
        ):
            self.assertContains(page, label)

    def test_zero_age_empty_sample_and_empty_centres_render_distinctly(self):
        self.staff.groups.add(self.readers, self.booking_editors)
        for payload, label in [(demand(), "0 s"), (empty_demand(), "Not available")]:
            if payload["age"]["sample_count"]:
                payload["age"].update(mean_seconds=0, oldest_seconds=0)
            with patch(
                "config.dashboard_reports.request_json",
                side_effect=[payload, {**occupancy(), "centres": []}],
            ):
                page = self.client.get("/")
            self.assertContains(page, label)
            self.assertContains(page, "There are no current cooling centres.")
            self.assertEqual(
                page.context["request_counts"]["total"], payload["kpis"]["total"]
            )

    def test_partial_occupancy_failures_keep_request_metrics(self):
        self.staff.groups.add(self.readers, self.booking_editors)
        for bad, label in [
            ({}, "could not be verified"),
            (APIUnavailable("private host"), "temporarily unavailable"),
            (APIError("forbidden", "private grant", 403), "was denied"),
        ]:
            with patch(
                "config.dashboard_reports.request_json", side_effect=[demand(), bad]
            ):
                page = self.client.get("/")
            self.assertContains(page, "Outstanding requests")
            self.assertContains(page, label)
            self.assertNotContains(page, "private ")
            self.assertIn("no-store", page.headers["Cache-Control"])

    def test_authentication_outage_and_revoked_grants_fail_closed(self):
        self.staff.groups.add(self.readers, self.booking_editors)
        with patch(
            "config.dashboard_reports.request_json",
            side_effect=[
                APIError("auth_unavailable", "private key", 503),
                APIError("unauthenticated", "private token", 401),
            ],
        ):
            page = self.client.get("/")
        self.assertContains(
            page, "Support request totals are temporarily unavailable", status_code=503
        )
        self.assertContains(page, "Please sign in again", status_code=503)
        self.assertNotContains(page, "private key", status_code=503)
        with (
            patch("config.views.fetch_demand", side_effect=PermissionDenied),
            patch("config.views.fetch_occupancy") as call,
        ):
            page = self.client.get("/")
        call.assert_not_called()
        self.assertContains(
            page, "Support request access has not been granted", status_code=403
        )
        with patch(
            "config.dashboard_reports.request_json",
            side_effect=[demand(), PermissionDenied()],
        ):
            page = self.client.get("/")
        self.assertContains(page, "Outstanding requests")
        self.assertNotContains(page, "Cooling-centre occupancy")

    def test_malformed_demand_does_not_hide_successful_authorised_occupancy(self):
        self.staff.groups.add(self.readers, self.booking_editors)
        with patch(
            "config.dashboard_reports.request_json", side_effect=[{}, occupancy()]
        ):
            page = self.client.get("/")
        self.assertContains(
            page, "Support request totals could not be verified", status_code=502
        )
        self.assertContains(page, "Summer library", status_code=502)
        self.assertNotContains(page, "Outstanding requests", status_code=502)
        self.assertIn("no-store", page.headers["Cache-Control"])

    def test_staff_and_superuser_without_group_get_no_report(self):
        for superuser in (False, True):
            self.staff.is_superuser = superuser
            self.staff.save(update_fields=["is_superuser"])
            with patch("config.dashboard_reports.request_json") as transport:
                page = self.client.get("/")
            transport.assert_not_called()
            self.assertContains(
                page, "Support request access has not been granted", status_code=403
            )
            self.assertNotContains(page, "Cooling-centre occupancy", status_code=403)
            self.assertIn("no-store", page.headers["Cache-Control"])
