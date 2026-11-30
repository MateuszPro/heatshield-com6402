# Django booking management and cancellation.
# Reads and writes go through the Flask booking API with a scoped staff token.
# Flask remains authoritative for permissions, capacity and booking rules.

from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from backend.validation import parse_path_id

from .api import (
    APIError,
    RequestNotFound,
    cancel_booking,
    fetch_booking,
    fetch_bookings,
    fetch_request,
)
from .api_tokens import request_staff_permissions
from .display import status_for_api_error, uk_timestamp
from .flask_client import FlaskAPIError, get_cooling_centres
from .forms import CATEGORIES

BOOKING_STATUSES = (("active", "Active"), ("cancelled", "Cancelled"))
REQUEST_STATUS_LABELS = {
    "open": "Open",
    "in_progress": "In progress",
    "resolved": "Resolved",
    "cancelled": "Cancelled",
}
REASSIGNMENT_FILTERS = (
    ("true", "Needs reassignment"),
    ("false", "No reassignment"),
)
ALLOWED_FILTERS = {"status", "centre_id", "needs_reassignment"}


def _booking_filters(query):
    """Validate the documented booking filters before any API call."""
    errors = []
    if set(query) - ALLOWED_FILTERS:
        errors.append("Remove unsupported booking filters.")
    for field in ALLOWED_FILTERS:
        if len(query.getlist(field)) > 1:
            errors.append(f"Supply {field} only once.")

    filters = {}
    status = query.get("status", "").strip()
    if status and status not in dict(BOOKING_STATUSES):
        errors.append("Choose a valid booking status.")
    elif status:
        filters["status"] = status

    reassignment = query.get("needs_reassignment", "").strip()
    if reassignment and reassignment not in ("true", "false"):
        errors.append("Choose a valid reassignment filter.")
    elif reassignment:
        filters["needs_reassignment"] = reassignment == "true"

    centre_id = query.get("centre_id", "").strip()
    if centre_id:
        parsed_centre_id = parse_path_id(centre_id)
        if parsed_centre_id is None:
            errors.append("Choose a valid cooling centre.")
        else:
            filters["centre_id"] = parsed_centre_id
    return filters, errors


def _centre_catalogue(user):
    """Return every current and archived centre so history keeps its name."""
    centres = get_cooling_centres(user)
    try:
        centres = centres + get_cooling_centres(user, archived=True)
    except FlaskAPIError:
        # Archived names are optional; current centres still load.
        pass
    return {centre["id"]: centre for centre in centres}, centres


def _annotate_bookings(bookings, centres, request_details=None):
    request_details = request_details or {}
    rows = []
    for booking in bookings:
        centre = centres.get(booking["centre_id"])
        rows.append(
            {
                **booking,
                "status_label": dict(BOOKING_STATUSES)[booking["status"]],
                "centre_name": (
                    centre["name"] if centre else f"Centre #{booking['centre_id']}"
                ),
                "centre_open": centre["is_open"] if centre else None,
                "centre_available_places": (
                    centre["available_places"] if centre else None
                ),
                "centre_capacity": centre["capacity"] if centre else None,
                "created_display": uk_timestamp(booking["created_at"]),
                "updated_display": uk_timestamp(booking["updated_at"]),
                "request_details": request_details.get(booking["request_id"]),
            }
        )
    return rows


def _list_error(error):
    if error.code == "invalid_api_response":
        return "Booking information could not be verified. Refresh and try again."
    if error.status == 403:
        return "Booking access was denied."
    if error.status == 401:
        return "Staff authentication failed. Please sign in again."
    return "Booking information is temporarily unavailable. Refresh and try again."


def _cancellation_error(error):
    return {
        "booking_not_found": "Booking not found.",
        "forbidden": "Your staff account is not authorised to cancel bookings.",
        "unauthenticated": "Booking authentication failed. Please sign in again.",
        "invalid_request": "The cancellation request was not accepted. Refresh and try again.",
    }.get(
        error.code,
        "The booking could not be cancelled. Refresh and check its status before retrying.",
    )


@staff_member_required(login_url="login")
@never_cache
def booking_list(request):
    permissions = request_staff_permissions(request)
    if "bookings:read" not in permissions:
        raise PermissionDenied("Booking read access has not been granted.")

    filters, errors = _booking_filters(request.GET)
    context = {
        "filters": filters,
        "errors": errors,
        "statuses": BOOKING_STATUSES,
        "reassignment_filters": REASSIGNMENT_FILTERS,
        "can_cancel": "bookings:write" in permissions,
        "can_view_requests": "requests:read" in permissions,
        "has_filters": bool(filters),
        "centres": [],
        "bookings": [],
    }
    if errors:
        return render(request, "bookings.html", context, status=400)

    try:
        centres_by_id, centres = _centre_catalogue(request.user)
    except FlaskAPIError:
        context["error"] = "The cooling centre API is unavailable."
        return render(request, "bookings.html", context, status=503)

    context["centres"] = centres
    try:
        bookings = fetch_bookings(request.user, filters)
    except APIError as error:
        context["error"] = _list_error(error)
        return render(
            request, "bookings.html", context, status=status_for_api_error(error)
        )

    context["bookings"] = _annotate_bookings(bookings, centres_by_id)
    context["result_count"] = len(bookings)
    return render(request, "bookings.html", context)


def _render_booking(request, booking_id, *, error=None, status=200):
    """Load the booking, its centre and any permitted request details."""
    permissions = request_staff_permissions(request)
    can_cancel = "bookings:write" in permissions
    can_view_requests = "requests:read" in permissions
    context = {
        "statuses": BOOKING_STATUSES,
        "can_cancel": can_cancel,
        "can_view_requests": can_view_requests,
        "booking": None,
        "error": error,
    }

    try:
        booking = fetch_booking(request.user, booking_id)
    except APIError as api_error:
        if error is None:
            context["error"] = (
                "Booking not found."
                if api_error.status == 404
                else _list_error(api_error)
            )
            status = 404 if api_error.status == 404 else status_for_api_error(api_error)
        return render(request, "booking_detail.html", context, status=status)

    request_details = None
    request_error = None
    if can_view_requests:
        try:
            request_details = fetch_request(request.user, booking["request_id"])
            request_details["category_label"] = dict(CATEGORIES).get(
                request_details["category"], request_details["category"]
            )
            request_details["status_label"] = REQUEST_STATUS_LABELS.get(
                request_details["status"], request_details["status"]
            )
        except (RequestNotFound, APIError):
            request_error = "Support request details are temporarily unavailable."

    try:
        centres_by_id, _ = _centre_catalogue(request.user)
    except FlaskAPIError:
        centres_by_id = {}

    context.update(
        {
            "booking": _annotate_bookings(
                [booking],
                centres_by_id,
                {booking["request_id"]: request_details} if request_details else {},
            )[0],
            "request_error": request_error,
        }
    )
    return render(request, "booking_detail.html", context, status=status)


@staff_member_required(login_url="login")
@never_cache
@require_http_methods(["GET", "POST"])
def booking_detail(request, booking_id):
    permissions = request_staff_permissions(request)
    if "bookings:read" not in permissions:
        raise PermissionDenied("Booking read access has not been granted.")

    if request.method == "GET":
        return _render_booking(request, booking_id)

    if "bookings:write" not in permissions:
        raise PermissionDenied("Booking editor access has not been granted.")

    if request.POST.getlist("action") != ["cancel"]:
        return _render_booking(
            request,
            booking_id,
            error="Choose a valid booking action.",
            status=400,
        )

    # Read the current state first so an already cancelled booking is never
    # written again and a stale page is not reported as a success.
    try:
        booking = fetch_booking(request.user, booking_id)
    except APIError as error:
        return _render_booking(
            request,
            booking_id,
            error=_list_error(error),
            status=status_for_api_error(error),
        )

    if booking["status"] == "cancelled":
        messages.info(
            request, "This booking is already cancelled. Nothing was changed."
        )
        return redirect("booking-detail", booking_id=booking_id)

    if request.POST.getlist("confirm_cancel") != ["on"]:
        return _render_booking(
            request,
            booking_id,
            error="Confirm that you want to cancel this booking.",
            status=400,
        )

    try:
        cancel_booking(request.user, booking_id)
    except APIError as error:
        if error.status >= 500 or error.code == "invalid_api_response":
            # Flask may have completed the cancellation before the connection
            # failed, so refresh and verify rather than retrying automatically.
            messages.warning(
                request,
                "The cancellation outcome could not be confirmed. The page is "
                "refreshing the booking; check its status before trying again.",
            )
            return redirect("booking-detail", booking_id=booking_id)
        messages.error(request, _cancellation_error(error))
        return redirect("booking-detail", booking_id=booking_id)

    messages.success(
        request,
        f"Booking #{booking_id} cancelled. Its place is no longer counted as "
        "booked at the centre, and the support request status was not changed.",
    )
    return redirect("booking-detail", booking_id=booking_id)
