"""Bounded server-side transport for dashboard downloads."""

import json
from email.message import Message
from http.client import IncompleteRead
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, build_opener
from urllib.response import addinfourl

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, override_settings

from .api import APIError, APIUnavailable
from .report_export_api import MAX_REPORT_BYTES, download_summary
from .tests_integration import synthetic_transport


class RecordingStream(BytesIO):
    def __init__(self, data):
        super().__init__(data)
        self.read_sizes = []

    def read(self, size=-1):
        self.read_sizes.append(size)
        return super().read(size)


@override_settings(
    HEATSHIELD_FLASK_API_URL="http://127.0.0.1:5000", HEATSHIELD_API_TIMEOUT=7
)
class SummaryTransportTests(SimpleTestCase):
    def setUp(self):
        self.user = object()
        self.issue = self.enterContext(
            patch("config.report_export_api.issue_report_token", return_value="scoped")
        )
        self.build = self.enterContext(patch("config.report_export_api.build_opener"))
        self.opener = self.build.return_value

    def response(self, body, status, headers):
        stream = RecordingStream(body)
        message = Message()
        for key, value in headers:
            message[key] = value
        self.opener.open.side_effect = None
        if status >= 300:
            self.opener.open.side_effect = HTTPError(
                "http://127.0.0.1", status, "private upstream reason", message, stream
            )
        else:
            self.opener.open.return_value = addinfourl(
                stream, message, "upstream", status
            )
        return stream

    def test_fixed_authenticated_get_returns_original_validated_bytes(self):
        spec_path = Path(__file__).resolve().parents[2] / "docs" / "openapi.json"
        paths = json.loads(spec_path.read_text("utf-8"))["paths"]
        operation = paths["/api/reports/summary"]["get"]
        examples = operation["responses"]["200"]["content"]
        json_data = json.dumps(examples["application/json"]["example"], indent=3)
        for fmt, media, data in (
            ("json", "application/json", json_data),
            ("csv", "text/csv", examples["text/csv"]["example"]),
        ):
            with self.subTest(fmt=fmt):
                body = data.encode("utf-8")
                stream = self.response(
                    body, 200, [("Content-Type", media + "; charset=UTF-8")]
                )
                self.assertEqual(download_summary(self.user, fmt), body)
                self.assertTrue(stream.closed)
                self.assertEqual(stream.read_sizes, [MAX_REPORT_BYTES + 1])
                outgoing = self.opener.open.call_args.args[0]
                self.assertEqual(outgoing.get_method(), "GET")
                self.assertEqual(
                    outgoing.full_url,
                    f"http://127.0.0.1:5000/api/reports/summary?format={fmt}",
                )
                self.assertEqual(outgoing.get_header("Authorization"), "Bearer scoped")
                self.assertEqual(outgoing.get_header("Accept"), media)
                self.assertEqual(self.opener.open.call_args.kwargs["timeout"], 7)
                proxies = [
                    handler.proxies
                    for handler in self.build.call_args.args
                    if isinstance(handler, ProxyHandler)
                ]
                self.assertEqual(proxies, [{}])

    def test_invalid_format_or_destination_does_not_issue_token(self):
        with self.assertRaises(APIError) as unsupported:
            download_summary(self.user, "pdf")
        self.assertEqual(unsupported.exception.status, 400)
        with self.settings(HEATSHIELD_FLASK_API_URL="http://remote.example"):
            with self.assertRaises(APIUnavailable):
                download_summary(self.user, "json")
        self.issue.assert_not_called()
        self.issue.side_effect = ImproperlyConfigured("private setting")
        with self.assertRaises(APIUnavailable) as failure:
            download_summary(self.user, "json")
        self.assertNotIn("private", str(failure.exception))
        self.build.assert_not_called()

    def test_upstream_statuses_have_local_errors_and_close_streams(self):
        for status in (201, 204, 400, 401, 403, 404, 500, 503):
            with self.subTest(status=status):
                stream = self.response(b"private upstream body", status, [])
                with self.assertRaises(APIError) as failure:
                    download_summary(self.user, "csv")
                expected = {403: 403, 503: 503}.get(status, 502)
                self.assertEqual(failure.exception.status, expected)
                self.assertNotIn("private", str(failure.exception))
                self.assertTrue(stream.closed)
                self.assertEqual(stream.read_sizes, [MAX_REPORT_BYTES + 1])

    def test_oversize_success_and_error_are_bounded_without_trusting_length(self):
        for status in (200, 403):
            for lengths in ([], [("Content-Length", "12")]):
                with self.subTest(status=status, lengths=lengths):
                    stream = self.response(
                        b"x" * (2 * MAX_REPORT_BYTES), status, lengths
                    )
                    with self.assertRaises(APIError) as failure:
                        download_summary(self.user, "json")
                    self.assertEqual(failure.exception.status, 502)
                    self.assertTrue(stream.closed)
                    self.assertEqual(stream.read_sizes, [MAX_REPORT_BYTES + 1])

    def test_rejects_ambiguous_or_wrong_media_encoding_length_and_malformed_body(self):
        for headers in (
            [],
            [("Content-Type", "text/csv")],
            [("Content-Type", "application/json; charset=latin-1")],
            [("Content-Type", "application/json")] * 2,
            [("Content-Type", "application/json"), ("Content-Encoding", "gzip")],
            [("Content-Type", "application/json"), ("Content-Length", "999")],
        ):
            with self.subTest(headers=headers):
                stream = self.response(b"{}", 200, headers)
                with patch("config.report_export_api.validate_report") as validate:
                    with self.assertRaises(APIError):
                        download_summary(self.user, "json")
                    validate.assert_not_called()
                self.assertTrue(stream.closed)
        stream = self.response(b"\xff", 200, [("Content-Type", "application/json")])
        with self.assertRaises(APIError) as failure:
            download_summary(self.user, "json")
        self.assertEqual(failure.exception.status, 502)
        self.assertTrue(stream.closed)

    def test_redirects_never_issue_a_second_request(self):
        self.build.side_effect = build_opener
        for status in (301, 302, 303, 307, 308):
            for target in ("/elsewhere", "https://other.example/", "https://[invalid"):
                with (
                    self.subTest(status=status, target=target),
                    synthetic_transport(status, target) as calls,
                ):
                    with self.assertRaises(APIError) as failure:
                        download_summary(self.user, "json")
                    self.assertEqual(failure.exception.status, 502)
                    self.assertEqual(len(calls), 1)

    def test_connection_and_stream_read_failures_use_local_unavailable_error(self):
        for error in (TimeoutError("private timeout"), URLError("private connection")):
            with self.subTest(error=error):
                self.opener.open.side_effect = error
                with self.assertRaises(APIUnavailable) as failure:
                    download_summary(self.user, "json")
                self.assertNotIn("private", str(failure.exception))
        for status in (200, 500):
            with self.subTest(status=status):
                stream = self.response(b"", status, [])
                with patch.object(stream, "read", side_effect=IncompleteRead(b"")):
                    with self.assertRaises(APIUnavailable):
                        download_summary(self.user, "json")
                self.assertTrue(stream.closed)
