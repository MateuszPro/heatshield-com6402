"""Check both summary formats at the download boundary using independent fixtures."""

import json

from django.test import SimpleTestCase

from .report_export_validation import validate_report


# Historical bookings can outnumber the currently visible requests.
JSON_REPORT = b"""{
    "generated_at": "2024-02-29T14:30:00.001Z",
    "requests": {"total": 2,
        "by_status": {"open": 1, "in_progress": 0, "resolved": 0, "cancelled": 0, "unknown": 1},
        "by_category": {"cooling_space": 1, "welfare_visit": 0, "practical_assistance": 0, "unknown": 1}},
    "bookings": {"total": 3, "by_status": {"active": 1, "cancelled": 2}, "needs_reassignment": 1}
}"""
CSV_REPORT = b"""metric,category,count
requests,total,2
requests.by_status,open,1
requests.by_status,in_progress,0
requests.by_status,resolved,0
requests.by_status,cancelled,0
requests.by_status,unknown,1
requests.by_category,cooling_space,1
requests.by_category,welfare_visit,0
requests.by_category,practical_assistance,0
requests.by_category,unknown,1
bookings,total,3
bookings.by_status,active,1
bookings.by_status,cancelled,2
bookings,needs_reassignment,1
"""


class SummaryValidationTests(SimpleTestCase):
    def assert_rejected(self, body, fmt):
        with self.assertRaisesMessage(ValueError, "Invalid summary report."):
            validate_report(body, fmt)

    def test_valid_summary_includes_unknown_request_buckets_and_history(self):
        validate_report(JSON_REPORT, "json")
        validate_report(CSV_REPORT.replace(b"\n", b"\r\n"), "csv")

    def test_json_requires_exact_fields_in_every_object(self):
        for section in (
            (),
            ("requests",),
            ("requests", "by_status"),
            ("requests", "by_category"),
            ("bookings",),
            ("bookings", "by_status"),
        ):
            with self.subTest(section=section):
                report = json.loads(JSON_REPORT)
                target = report
                for field in section:
                    target = target[field]
                target["resident_name"] = "Private fictional example"
                self.assert_rejected(json.dumps(report).encode(), "json")
                del target["resident_name"]
                del target[next(iter(target))]
                self.assert_rejected(json.dumps(report).encode(), "json")

    def test_json_rejects_malformed_documents_and_duplicate_keys_at_any_depth(self):
        for body in (
            b"[]",
            b"{",
            b"\xff",
            b"[" * 1500 + b"]" * 1500,
            JSON_REPORT + b"{}",
            JSON_REPORT.replace(b'"requests":', b'"requests":"Private","requests":'),
            JSON_REPORT.replace(b'"active":', rb'"act\u0069ve":"Private","active":'),
        ):
            with self.subTest(body=body[:40]):
                self.assert_rejected(body, "json")

    def test_json_requires_utc_calendar_timestamp_with_milliseconds(self):
        for stamp in (
            None,
            "2025-02-29T14:30:00.001Z",
            "2024-02-29",
            "2024-02-29T14:30:00Z",
            "2024-02-29T14:30:00.001+00:00",
            "Private fictional note",
        ):
            with self.subTest(stamp=stamp):
                report = json.loads(JSON_REPORT)
                report["generated_at"] = stamp
                self.assert_rejected(json.dumps(report).encode(), "json")

    def test_json_rejects_non_integer_and_out_of_range_counts(self):
        for number in (
            b"true",
            b'"1"',
            b"-1",
            b"1.0",
            b"1e0",
            b"NaN",
            b"Infinity",
            b"-Infinity",
            b"9223372036854775808",
        ):
            with self.subTest(number=number):
                body = JSON_REPORT.replace(b'"open": 1', b'"open": ' + number)
                self.assert_rejected(body, "json")

    def test_both_formats_reject_inconsistent_counts(self):
        for fmt, body, marker in (
            ("json", JSON_REPORT, b'"total": 2'),
            ("json", JSON_REPORT, b'"cooling_space": 1'),
            ("json", JSON_REPORT, b'"active": 1'),
            ("json", JSON_REPORT, b'"needs_reassignment": 1'),
            ("csv", CSV_REPORT, b"requests,total,2"),
            ("csv", CSV_REPORT, b"requests.by_category,cooling_space,1"),
            ("csv", CSV_REPORT, b"bookings.by_status,active,1"),
            ("csv", CSV_REPORT, b"bookings,needs_reassignment,1"),
        ):
            with self.subTest(fmt=fmt, marker=marker):
                self.assert_rejected(body.replace(marker, marker[:-1] + b"4"), fmt)

    def test_csv_requires_all_rows_once_in_contract_order_with_three_columns(self):
        row = b"requests.by_status,open,1\n"
        for replacement in (
            b"",
            row + row,
            b"requests.by_status,in_progress,1\n",
            b"requests.by_status,open\n",
            b"requests.by_status,open,1,Private fictional example\n",
            b'requests.by_status,"open,1\n',
            b"requests.by_status,=SUM(1),1\n",
        ):
            with self.subTest(replacement=replacement):
                self.assert_rejected(CSV_REPORT.replace(row, replacement), "csv")
        swapped = row + b"requests.by_status,in_progress,0\n"
        for body in (
            CSV_REPORT.replace(swapped, b"requests.by_status,in_progress,0\n" + row),
            CSV_REPORT.replace(b"metric,category,count", b"metric,category,notes"),
            CSV_REPORT + b"staff,token,1\n",
            CSV_REPORT + b"\n",
            CSV_REPORT + b"\xff",
        ):
            with self.subTest(body=body[:65]):
                self.assert_rejected(body, "csv")

    def test_csv_accepts_only_plain_unsigned_decimal_counts(self):
        for value in (
            b"=1",
            b"@SUM(1)",
            b"+1",
            b"-1",
            b"1.0",
            b"01",
            b"\t1",
            b"9223372036854775808",
            "１".encode(),
        ):
            with self.subTest(value=value):
                body = CSV_REPORT.replace(b",open,1\n", b",open," + value + b"\n")
                self.assert_rejected(body, "csv")
