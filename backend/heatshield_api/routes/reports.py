
# Reporting API - Flask Blueprint.
# This API provides operational statistics to authorised staff.
# It supports JSON responses and CSV downloads.
# It checks permissions and validates report parameters.
# ReportService calculates the statistics.
# The API formats results without exposing personal details.



import csv
from io import StringIO

from flask import Blueprint, Response, jsonify, request

from ..auth import require_permission
from .responses import error_response
from ..services.report_service import (
    BOOKING_STATUSES,
    REQUEST_CATEGORIES,
    REQUEST_STATUSES,
    ReportService,
)


reports_bp = Blueprint("reports", __name__)


@reports_bp.after_app_request
def prevent_report_caching(response):
    """Apply the download policy to successful and rejected report requests."""
    if request.blueprint != reports_bp.name and not (
        request.url_rule is None
        and request.path.rstrip("/")
        in (
            "/api/reports/demand",
            "/api/reports/occupancy",
        )
    ):
        return response
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def summary_csv(summary):
    """Render only allowlisted labels and integer counts in a fixed order."""
    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(("metric", "category", "count"))
    writer.writerow(("requests", "total", summary["requests"]["total"]))
    for status in REQUEST_STATUSES:
        writer.writerow(("requests.by_status", status, summary["requests"]["by_status"][status]))
    for category in REQUEST_CATEGORIES:
        writer.writerow(("requests.by_category", category, summary["requests"]["by_category"][category]))
    writer.writerow(("bookings", "total", summary["bookings"]["total"]))
    for status in BOOKING_STATUSES:
        writer.writerow(("bookings.by_status", status, summary["bookings"]["by_status"][status]))
    writer.writerow(("bookings", "needs_reassignment", summary["bookings"]["needs_reassignment"]))
    return output.getvalue()


@reports_bp.get("/api/reports/summary")
@require_permission("requests:read", "bookings:read")
def report_summary():
    """Require both resource permissions before generating JSON or CSV."""
    output_format = request.args.get("format", "json")
    if (
        any(key != "format" for key in request.args)
        or len(request.args.getlist("format")) > 1
        or output_format not in ("json", "csv")
    ):
        return jsonify({
            "error": {"code": "invalid_request", "message": "Invalid report format or parameters."}
        }), 400

    summary = ReportService().summary()
    if output_format == "json":
        return jsonify(summary), 200

    return Response(
        summary_csv(summary),
        mimetype="text/csv",
        headers={"Content-Disposition": 'attachment; filename="heatshield-summary.csv"'},
    )


def _dashboard_report(generate):
    if request.args:
        return error_response("This report accepts no query parameters.")
    return jsonify(generate())


@reports_bp.get("/api/reports/demand")
@require_permission("requests:read")
def report_demand():
    return _dashboard_report(ReportService().demand)


@reports_bp.get("/api/reports/occupancy")
@require_permission("bookings:read")
def report_occupancy():
    return _dashboard_report(ReportService().occupancy)
