"""Public precision, shape and transport boundaries for staff simulation data."""

import json
from copy import deepcopy
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from django.test import SimpleTestCase, override_settings

from .api import APIError, request_json
from .closure_impact_api import validate_closure_impact


class PublicClosureContractTests(SimpleTestCase):
    def setUp(self):
        specification = json.loads(
            (Path(__file__).resolve().parents[2] / "docs/openapi.json").read_text(
                "utf-8"
            )
        )
        operation = specification["paths"]["/api/centres/{centre_id}/closure-impact"][
            "get"
        ]
        self.payload = operation["responses"]["200"]["content"]["application/json"][
            "example"
        ]

    def test_accepts_documented_public_contract(self):
        self.assertIs(validate_closure_impact(self.payload, 4), self.payload)

    def test_rejects_a_complete_looking_plan_that_leaves_a_free_place_unused(self):
        plan = self.payload["plans"]["ssap_v1"]
        plan.update(allocated=0, unallocated=1, unknown_count=0)
        plan["allocated_by_priority"]["urgent"] = 0
        plan["projections"][0].update(
            incoming=0, projected_active=0, projected_available=2
        )
        plan["outcomes"][0].update(
            destination_id=None,
            distance_state="not_assigned",
            reason="insufficient_capacity",
        )
        plan["graph"].update(maximum_flow=0, augmentations=0)
        with self.assertRaises(APIError):
            validate_closure_impact(self.payload, 4)

    def test_refuses_private_or_inconsistent_data(self):
        for path, key, value in (
            ((), "postcode", "FICTIONAL"),
            (("source",), "is_open", 1),
            (("bookings", 0), "latitude", 0.0),
            (("bookings", 0), "priority", {}),
            (("impact",), "affected", 0),
            (("destinations", 0), "id", 4),
            (("plans", "ssap_v1", "projections", 0), "projected_active", True),
            (("plans", "greedy_v1", "outcomes", 0), "destination_id", 404),
            (("plans", "greedy_v1", "outcomes", 0), "distance_m", 123),
            (("plans", "ssap_v1"), "approx_known_total_m", 100),
            (("plans", "ssap_v1", "graph"), "maximum_flow", 0),
            ((), "generated_at", "0000-00-00T00:00:00.000Z"),
        ):
            with self.subTest(path=path, key=key):
                copy = deepcopy(self.payload)
                row = copy
                for part in path:
                    row = row[part]
                row[key] = value
                with self.assertRaises(APIError):
                    validate_closure_impact(copy, 4)

    def test_known_zero_and_independently_rounded_total(self):
        data = self.payload
        data["impact"].update(affected=2, eligible=2)
        data["destinations"][0]["position"] = {"latitude": 0, "longitude": 0}
        data["bookings"].append(
            dict(data["bookings"][0], booking_id=22, request_id=102)
        )
        for plan in data["plans"].values():
            plan.update(
                allocated=2, known_count=2, unknown_count=0, approx_known_total_m=100
            )
            plan["allocated_by_priority"]["urgent"] = 2
            plan["projections"][0].update(
                incoming=2, projected_active=2, projected_available=0
            )
            plan["outcomes"][0].update(distance_state="known", approx_distance_m=0)
            plan["outcomes"].append(dict(plan["outcomes"][0], booking_id=22))
            if plan["graph"]:
                plan["graph"].update(
                    vertices=5,
                    forward_edges=5,
                    residual_edges=10,
                    maximum_flow=2,
                    augmentations=2,
                )
        validate_closure_impact(
            data, 4
        )  # Two private 49 m journeys can publish as 0, 0 and 100.
        data["plans"]["ssap_v1"]["approx_known_total_m"] = 200
        with self.assertRaises(APIError):
            validate_closure_impact(data, 4)

    @override_settings(HEATSHIELD_FLASK_API_URL="http://127.0.0.1:5000")
    def test_limits_both_success_and_error_streams(self):
        for status in (200, 503):
            stream = Mock(wraps=BytesIO(b"a" * 150))
            opener = Mock()
            if status == 200:
                from contextlib import nullcontext

                opener.open.return_value = nullcontext(stream)
            else:
                opener.open.side_effect = HTTPError(
                    "http://127.0.0.1/", status, "Error", {}, stream
                )
            with (
                patch("config.api.build_opener", return_value=opener),
                self.assertRaises(APIError) as error,
            ):
                request_json(
                    None,
                    "/api/centres/4/closure-impact",
                    token_issuer=lambda _: "fictional",
                    expected_status=200,
                    response_byte_limit=100,
                )
            self.assertEqual(error.exception.code, "invalid_api_response")
            stream.read.assert_called_once_with(101)
