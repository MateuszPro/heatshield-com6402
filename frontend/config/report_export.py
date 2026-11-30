"""Dashboard downloads of Flask's anonymised operational summary."""

from urllib.parse import parse_qsl

from django.contrib.admin.views.decorators import staff_member_required
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET

from .api import APIError
from .api_tokens import request_staff_permissions
from .report_export_api import download_summary


_CONTENT_TYPES = {"csv": "text/csv; charset=utf-8", "json": "application/json"}
_ERROR_MESSAGES = {
    400: "Choose CSV or JSON from the dashboard to download a report.",
    403: "You need access to both support requests and bookings to export reports.",
    502: "The summary report could not be verified. Please try again.",
    503: "The reporting service is temporarily unavailable. Please try again later.",
}


def _report_format(query: str) -> str | None:
    # Limit the raw query before decoding, including empty or repeated parameters.
    if len(query) > 128 or not query.isascii():
        return None
    try:
        pairs = parse_qsl(query, strict_parsing=True, errors="strict", max_num_fields=1)
    except ValueError:
        return None
    if len(pairs) == 1:
        key, value = pairs[0]
        if key == "format" and value in _CONTENT_TYPES:
            return value
    return None


def _failure(request, status):
    return render(
        request,
        "report_export_error.html",
        {"error": _ERROR_MESSAGES[status]},
        status=status,
    )


@staff_member_required(login_url="login")
@require_GET
def export_report(request):
    permissions = request_staff_permissions(request)
    if not {"requests:read", "bookings:read"}.issubset(permissions):
        return _failure(request, 403)
    report_format = _report_format(request.META.get("QUERY_STRING", ""))
    if report_format is None:
        return _failure(request, 400)
    try:
        content = download_summary(request.user, report_format)
    except PermissionDenied:
        return _failure(request, 403)
    except APIError as error:
        status = error.status if error.status in _ERROR_MESSAGES else 502
        return _failure(request, status)
    response = HttpResponse(content, content_type=_CONTENT_TYPES[report_format])
    response.headers["Content-Disposition"] = (
        f'attachment; filename="heatshield-summary.{report_format}"'
    )
    return response
