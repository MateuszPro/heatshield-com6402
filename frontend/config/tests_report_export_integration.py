"""Download real Flask reports through a signed-in Django client and isolated SQLite."""

import csv
import io
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from secrets import token_hex
from tempfile import TemporaryDirectory
from unittest.mock import patch

import jwt
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils.http import parse_header_parameters

from backend.heatshield_api import create_app
from .api_tokens import EDITORS_GROUP, REQUEST_EDITORS_GROUP
from .tests_integration import flask_response


@override_settings(
    HEATSHIELD_API_JWT_SECRET=token_hex(32),
    HEATSHIELD_FLASK_API_URL="http://127.0.0.1:5000",
)
class ReportExportIntegrationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.password = token_hex(24)
        cls.staff = get_user_model().objects.create_user(
            username="fictional-export-editor", password=cls.password, is_staff=True
        )
        cls.staff.groups.add(
            Group.objects.create(name=EDITORS_GROUP),
            Group.objects.create(name=REQUEST_EDITORS_GROUP),
        )

    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.database = Path(directory) / "fictional.sqlite3"
        self.flask = create_app(
            {
                "TESTING": True,
                "DATABASE": str(self.database),
                "API_JWT_SECRET": settings.HEATSHIELD_API_JWT_SECRET,
            }
        )
        self.addCleanup(self.flask.extensions["heatshield_engine"].dispose)
        self.assertTrue(
            self.client.login(username=self.staff.username, password=self.password)
        )
        self.transport = self.enterContext(
            patch("urllib.request.OpenerDirector.open", side_effect=self.dispatch)
        )

    def dispatch(self, outgoing, timeout):
        # Replace the socket only. The real Flask route verifies the bearer and
        # produces the body that Django must validate and deliver byte for byte.
        self.bearer = outgoing.get_header("Authorization").removeprefix("Bearer ")
        claims = jwt.decode(
            self.bearer,
            settings.HEATSHIELD_API_JWT_SECRET,
            algorithms=["HS256"],
            issuer="heatshield-django",
            audience="heatshield-flask",
        )
        self.assertCountEqual(claims["permissions"], ["requests:read", "bookings:read"])
        self.assertEqual(claims["sub"], str(self.staff.pk))
        self.assertEqual(claims["exp"] - claims["iat"], 300)
        upstream = flask_response(self.flask, outgoing)
        self.upstream_body = upstream.fp.getvalue()
        return upstream

    def populate(self):
        stamp = "2026-07-01T10:00:00.000Z"
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("PRAGMA foreign_keys = ON")
            db.execute(
                "INSERT INTO cooling_centres (id, name, capacity, is_open) VALUES "
                "(1, 'Fictional open centre', 10, 1), "
                "(2, 'Fictional closed centre', 8, 0)"
            )
            db.executemany(
                "INSERT INTO support_requests (id, status, category, deleted_at, "
                "resident_name, phone_number, town_city, area, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, 'Fictional Resident', '07700 900123', "
                "'Fictional Town', 'Fictional Area', ?, ?)",
                [
                    (1, "open", "cooling_space", None, stamp, stamp),
                    (2, "open", "cooling_space", None, stamp, stamp),
                    (3, "in_progress", "cooling_space", None, stamp, stamp),
                    (4, "resolved", "practical_assistance", None, stamp, stamp),
                    (5, "cancelled", "welfare_visit", None, stamp, stamp),
                    (6, "open", "cooling_space", stamp, stamp, stamp),
                ],
            )
            db.executemany(
                "INSERT INTO bookings (request_id, centre_id, status, "
                "needs_reassignment, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (1, 1, "active", 0, stamp, stamp),
                    (3, 2, "active", 1, stamp, stamp),
                    # A historical flag on a cancellation does not count as active.
                    (6, 2, "cancelled", 1, stamp, stamp),
                ],
            )

    def snapshot(self):
        with closing(sqlite3.connect(self.database)) as db:
            return tuple(db.iterdump())

    def download(self, fmt, media_type):
        response = self.client.get(reverse("report-export"), {"format": fmt})
        self.assertEqual(response.status_code, 200)
        self.transport.assert_called_once()
        outgoing = self.transport.call_args.args[0]
        self.assertEqual(outgoing.get_method(), "GET")
        self.assertEqual(
            outgoing.full_url,
            f"http://127.0.0.1:5000/api/reports/summary?format={fmt}",
        )
        self.transport.reset_mock()
        self.assertEqual(response["Content-Type"].split(";")[0], media_type)
        self.assertEqual(
            parse_header_parameters(response["Content-Disposition"]),
            ("attachment", {"filename": f"heatshield-summary.{fmt}"}),
        )
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
        self.assertEqual(response.content, self.upstream_body)
        self.assertFalse(self.bearer.encode() in response.content)
        return response

    def assert_reports(self, total, statuses, categories, bookings):
        # Expected counts are specified by each test independently of ReportService.
        before = self.snapshot()
        summary = json.loads(self.download("json", "application/json").content)
        self.assertRegex(summary.pop("generated_at"), r"^\d{4}-.+\.\d{3}Z$")
        booking_total, active, cancelled, flagged = bookings
        self.assertEqual(
            summary,
            {
                "requests": {
                    "total": total,
                    "by_status": statuses,
                    "by_category": categories,
                },
                "bookings": {
                    "total": booking_total,
                    "by_status": {"active": active, "cancelled": cancelled},
                    "needs_reassignment": flagged,
                },
            },
        )
        expected = [
            ("requests", "total", total),
            *(("requests.by_status", key, value) for key, value in statuses.items()),
            *(
                ("requests.by_category", key, value)
                for key, value in categories.items()
            ),
            ("bookings", "total", booking_total),
            ("bookings.by_status", "active", active),
            ("bookings.by_status", "cancelled", cancelled),
            ("bookings", "needs_reassignment", flagged),
        ]
        csv_body = self.download("csv", "text/csv").content.decode("utf-8")
        rows = list(csv.reader(io.StringIO(csv_body)))
        self.assertEqual(rows[0], ["metric", "category", "count"])
        self.assertEqual(
            rows[1:],
            [[metric, category, str(count)] for metric, category, count in expected],
        )
        self.assertEqual(self.snapshot(), before)

    def test_empty_database_delivers_all_zero_counts_in_both_formats(self):
        self.assert_reports(
            0,
            {"open": 0, "in_progress": 0, "resolved": 0, "cancelled": 0, "unknown": 0},
            {
                "cooling_space": 0,
                "welfare_visit": 0,
                "practical_assistance": 0,
                "unknown": 0,
            },
            (0, 0, 0, 0),
        )

    def test_exports_exclude_deleted_requests_and_retain_their_booking_history(self):
        self.populate()
        self.assert_reports(
            5,
            {"open": 2, "in_progress": 1, "resolved": 1, "cancelled": 1, "unknown": 0},
            {
                "cooling_space": 3,
                "welfare_visit": 1,
                "practical_assistance": 1,
                "unknown": 0,
            },
            (3, 2, 1, 1),
        )

    def test_upstream_headers_do_not_control_the_download(self):
        def upstream_with_headers(outgoing, timeout):
            stream = self.dispatch(outgoing, timeout)
            stream.headers["Content-Disposition"] = 'inline; filename="upstream.html"'
            stream.headers["Cache-Control"] = "public"
            stream.headers["Set-Cookie"] = "upstream=private"
            stream.headers["X-Internal"] = "fictional internal metadata"
            return stream

        self.transport.side_effect = upstream_with_headers
        response = self.download("json", "application/json")
        self.assertFalse(response.has_header("X-Internal"))
        self.assertNotIn("upstream", response.cookies)
        self.assertFalse(response.has_header("Set-Cookie"))

    def test_flask_rejects_an_untrusted_signature_without_delivering_a_download(self):
        self.flask.config["API_JWT_SECRET"] = token_hex(32)
        response = self.client.get(reverse("report-export"), {"format": "csv"})
        self.transport.assert_called_once()
        self.assertGreaterEqual(response.status_code, 400)
        self.assertFalse(response.has_header("Content-Disposition"))
        self.assertIn("no-store", response["Cache-Control"])
        self.assertFalse(self.bearer.encode() in response.content)
