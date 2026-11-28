
from collections import Counter
from datetime import timezone as datetime_timezone
from secrets import token_urlsafe
from zoneinfo import ZoneInfo

from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.core import signing
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.http import require_http_methods

from .ai_review import suggestion_context
from .api import APIError, APIUnavailable, RequestNotFound
from .api import close_cooling_centre, create_booking, create_support_request
from .api import fetch_active_booking_request_ids, fetch_active_bookings, fetch_reassignment_bookings
from .api import fetch_request, fetch_requests, reassign_booking, update_request_status
from .api_tokens import EDITORS_GROUP, VIEWERS_GROUP, REQUEST_EDITORS_GROUP, REQUEST_VIEWERS_GROUP, CENTRE_MANAGERS_GROUP
from .api import archive_centre, create_centre, fetch_centre, reopen_centre, update_centre
from .flask_client import FlaskAPIError, get_cooling_centres
from .forms import (
    BookingForm, CloseCentreForm, ReassignmentForm, SupportRequestForm,
    CATEGORIES, PRIORITIES, CentreForm, CentreConfirmationForm,
)


STATUSES = (
    ("open", "Open"),
    ("in_progress", "In progress"),
    ("resolved", "Resolved"),
    ("cancelled", "Cancelled"),
)
FILTER_FIELDS = {
    "category": CATEGORIES,
    "status": STATUSES,
    "priority": PRIORITIES,
}
ALLOWED_FORM_FIELDS = {"q", "area", *FILTER_FIELDS, "csrfmiddlewaretoken"}


def _remember_filters(request, filters):
    if not filters:
        return ""
    saved = request.session.get("request_list_views", {})
    key = token_urlsafe(16)
    saved[key] = filters
    request.session["request_list_views"] = dict(list(saved.items())[-20:])
    return key


@staff_member_required(login_url="login")
def home(request):
    can_create = request.user.groups.filter(name=REQUEST_EDITORS_GROUP).exists()
    can_view_requests = request.user.groups.filter(
        name__in=(REQUEST_VIEWERS_GROUP, REQUEST_EDITORS_GROUP)
    ).exists()
    if not can_view_requests:
        return render(
            request,
            "home.html",
            {
                "can_view_requests": False,
                "dashboard_error": (
                    "You have cooling-centre access but not support-request access. "
                    "Use Cooling centres to manage availability and bookings."
                ),
            },
            status=403,
        )

    try:
        records = fetch_requests(request.user)
    except APIError as error:
        return render(
            request,
            "home.html",
            {
                "can_view_requests": True,
                "can_create": can_create,
                "dashboard_error": (
                    "Support request totals are temporarily unavailable. "
                    "Refresh and try again."
                ),
            },
            status=_status_for_api_error(error),
        )

    statuses = Counter(record["status"] for record in records)
    outstanding = statuses["open"] + statuses["in_progress"]
    completed = statuses["resolved"]
    non_cancelled = len(records) - statuses["cancelled"]
    return render(
        request,
        "home.html",
        {
            "can_view_requests": True,
            "can_create": can_create,
            "request_counts": {
                "open": statuses["open"],
                "in_progress": statuses["in_progress"],
                "outstanding": outstanding,
                "completed": completed,
                "total": len(records),
                "non_cancelled": non_cancelled,
                "open_percent": round(statuses["open"] * 100 / outstanding) if outstanding else 0,
                "resolution_percent": round(completed * 100 / non_cancelled) if non_cancelled else None,
            },
        },
    )


@staff_member_required(login_url="login")
def cooling_centres(request):
    if not request.user.groups.filter(name__in=(VIEWERS_GROUP, EDITORS_GROUP)).exists():
        raise PermissionDenied("Booking read access has not been granted.")
    can_manage_centres = request.user.groups.filter(name=CENTRE_MANAGERS_GROUP).exists()
    archived_values = request.GET.getlist("archived")
    if len(archived_values) > 1 or (archived_values and archived_values[0] not in ("true", "false")):
        return render(request, "centres.html", {"error": "Choose Current centres or Archived centres."}, status=400)
    archived = archived_values == ["true"]
    can_book = request.user.groups.filter(name=EDITORS_GROUP).exists() and not archived
    can_view_requests = request.user.groups.filter(
        name__in=(REQUEST_VIEWERS_GROUP, REQUEST_EDITORS_GROUP)
    ).exists()
    if request.method == "POST" and not can_book:
        raise PermissionDenied("Booking editor access has not been granted.")

    booking_error = None
    management_error = None
    eligible_requests_error = None
    affected_bookings_error = None
    status = 200
    action = request.POST.get("action", "create_booking") if request.method == "POST" else None
    if request.method == "POST":
        if action == "create_booking":
            submitted = BookingForm(request.POST, centres=[])
            if submitted.is_valid():
                try:
                    create_booking(request.user, **submitted.cleaned_data)
                except APIError as error:
                    booking_error = {
                        "centre_full": "No places are available at this centre.",
                        "centre_closed": "This cooling centre is closed.",
                        "duplicate_active_booking": "This request already has an active booking.",
                        "request_not_cooling_space": "This request is not for cooling-space assistance.",
                        "request_not_bookable": "Only open or in-progress support requests can be booked.",
                        "request_not_found": "Support request does not exist.",
                        "centre_not_found": "Cooling centre does not exist.",
                        "invalid_request": "Choose valid request and centre IDs.",
                        "forbidden": "Your staff account is not authorised to make bookings.",
                        "unauthenticated": "Booking authentication failed. Please sign in again.",
                    }.get(error.code, "The booking could not be confirmed. Check before trying again.")
                    status = _status_for_api_error(error)
                else:
                    messages.success(
                        request,
                        "Booking confirmed. Centre availability has been updated.",
                    )
                    return redirect("centres")
            else:
                status = 400
        elif action not in ("close_centre", "reassign_booking"):
            management_error = "Choose a valid cooling-centre action."
            status = 400

    try:
        centres = get_cooling_centres(request.user, archived=True) if archived else get_cooling_centres(request.user)
    except FlaskAPIError:
        return render(
            request,
            "centres.html",
            {"centres": [], "error": "The cooling centre API is unavailable.",
             "booking_error": booking_error, "management_error": management_error,
             "can_view_requests": can_view_requests, "can_manage_centres": can_manage_centres, "archived": archived},
            status=503,
        )

    available = [
        centre for centre in centres
        if centre["is_open"] and centre["available_places"] > 0
    ] if can_book else []
    affected_bookings = None
    try:
        affected_bookings = _annotate_reassignment_bookings(
            fetch_reassignment_bookings(request.user) if not archived else [], centres
        )
    except APIError as error:
        affected_bookings_error = "Affected bookings could not be loaded."
        status = _status_for_api_error(error)

    if request.method == "POST" and action == "close_centre":
        submitted = CloseCentreForm(request.POST)
        if submitted.is_valid():
            try:
                close_cooling_centre(
                    request.user,
                    submitted.cleaned_data["centre_id"],
                )
            except APIError as error:
                if error.status >= 500:
                    messages.warning(
                        request,
                        "The centre closure outcome could not be confirmed. "
                        "The page is refreshing centre and booking information; "
                        "verify the centre status and affected bookings before retrying.",
                    )
                    return redirect("centres")
                management_error = _management_error_message(error)
                status = _status_for_api_error(error)
            else:
                messages.success(
                    request,
                    "Centre closed. Affected active bookings are ready for reassignment.",
                )
                return redirect("centres")
        else:
            management_error = (
                submitted.errors.get("confirm_closure", ["Choose a valid centre to close."])[0]
            )
            status = 400

    if request.method == "POST" and action == "reassign_booking":
        submitted = ReassignmentForm(
            request.POST,
            bookings=affected_bookings or [],
            centres=available,
        )
        if affected_bookings_error:
            management_error = "Affected bookings could not be loaded. Refresh and try again."
            status = 503
        elif submitted.is_valid():
            try:
                moved = reassign_booking(
                    request.user,
                    int(submitted.cleaned_data["booking_id"]),
                    int(submitted.cleaned_data["new_centre_id"]),
                )
            except APIError as error:
                if error.status >= 500:
                    messages.warning(
                        request,
                        "The reassignment outcome could not be confirmed. "
                        "The page is refreshing centre and booking information; "
                        "verify the booking's centre before retrying.",
                    )
                    return redirect("centres")
                management_error = _management_error_message(error)
                status = _status_for_api_error(error)
                try:
                    centres = get_cooling_centres(request.user)
                    available = [
                        centre for centre in centres
                        if centre["is_open"] and centre["available_places"] > 0
                    ]
                except FlaskAPIError:
                    available = []
                    affected_bookings = None
                    affected_bookings_error = (
                        "Affected bookings could not be refreshed because the "
                        "latest centre availability is unavailable."
                    )
                    management_error += (
                        " The latest centre availability could not be loaded; "
                        "refresh to verify the result."
                    )
                else:
                    try:
                        affected_bookings = _annotate_reassignment_bookings(
                            fetch_reassignment_bookings(request.user), centres
                        )
                    except APIError:
                        affected_bookings_error = (
                            "Affected bookings could not be loaded after the failed reassignment."
                        )
                        affected_bookings = None
            else:
                messages.success(
                    request,
                    f"Booking #{moved['id']} reassigned. Centre availability has been updated.",
                )
                return redirect("centres")
        else:
            status = 400
            management_error = (
                "The booking or destination may no longer be available. "
                "Refresh and choose from the current options."
            )

    occupancy_error = None
    try:
        counts = Counter(booking["centre_id"] for booking in fetch_active_bookings(request.user))
        centres = [
            {
                **centre,
                "active_count": counts[centre["id"]],
                "can_archive": not centre["is_open"] and centre.get("is_archived") is False and counts[centre["id"]] == 0,
                "occupancy_percent": min(100, round(counts[centre["id"]] * 100 / centre["capacity"]))
                if centre["capacity"] else 0,
            }
            for centre in centres
        ]
    except APIError:
        occupancy_error = "Active booking counts are temporarily unavailable."

    requests = None
    requests_unavailable = False
    if can_book and can_view_requests:
        try:
            booked_ids = fetch_active_booking_request_ids(request.user)
            requests = [
                record for record in fetch_requests(request.user, {"category": "cooling_space"})
                if record["status"] in ("open", "in_progress") and record["id"] not in booked_ids
            ]
        except APIError as error:
            eligible_requests_error = "Eligible cooling-space requests could not be loaded."
            requests_unavailable = True
            status = _status_for_api_error(error)
    form = BookingForm(
        request.POST if request.method == "POST" and action == "create_booking" else None,
        centres=available,
        requests=requests,
    ) if can_book and not requests_unavailable else None
    reassignment_form = ReassignmentForm(
        request.POST if request.method == "POST" and action == "reassign_booking" else None,
        bookings=affected_bookings or [],
        centres=available,
    ) if can_book else None
    return render(
        request, "centres.html",
        {"centres": centres, "form": form, "booking_error": booking_error,
         "management_error": management_error,
         "eligible_requests_error": eligible_requests_error,
         "affected_bookings_error": affected_bookings_error,
         "occupancy_error": occupancy_error,
         "can_view_requests": can_view_requests, "can_manage_bookings": can_book,
         "can_manage_centres": can_manage_centres, "archived": archived,
         "available_centres": available, "eligible_requests": requests,
         "affected_bookings": affected_bookings,
         "reassignment_form": reassignment_form},
        status=status,
    )


def _annotate_reassignment_bookings(bookings, centres):
    centre_names = {centre["id"]: centre["name"] for centre in centres}
    return [
        {
            **booking,
            "centre_name": centre_names.get(
                booking["centre_id"], f"Centre #{booking['centre_id']}"
            ),
        }
        for booking in bookings
    ]


def _management_error_message(error):
    return {
        "centre_full": "No places are available at the selected centre.",
        "centre_closed": "The selected centre is closed.",
        "centre_not_found": "The selected cooling centre does not exist.",
        "booking_not_found": "The affected booking does not exist.",
        "invalid_reassignment": "This booking is no longer eligible for reassignment. Refresh the page.",
        "request_not_found": "The support request for this booking no longer exists.",
        "request_not_bookable": "The support request is no longer eligible for a cooling-space booking.",
        "request_not_cooling_space": "This booking is not for cooling-space assistance.",
        "invalid_request": "Choose a valid booking and destination centre.",
        "forbidden": "Your staff account is not authorised to manage bookings.",
        "unauthenticated": "Booking authentication failed. Please sign in again.",
    }.get(error.code, "The operation could not be completed. Refresh and try again.")


def _filters_from_form(form):
    filters = {}
    errors = []
    unknown = set(form.keys()) - ALLOWED_FORM_FIELDS
    if unknown:
        errors.append("Remove unsupported search or filter fields.")

    for field in ALLOWED_FORM_FIELDS - {"csrfmiddlewaretoken"}:
        if len(form.getlist(field)) > 1:
            errors.append(f"Supply {field} only once.")

    query = form.get("q", "").strip()
    area = form.get("area", "").strip()
    if len(query) > 100:
        errors.append("Search text must be 100 characters or fewer.")
    elif query:
        filters["q"] = query
    if len(area) > 100:
        errors.append("Area must be 100 characters or fewer.")
    elif area:
        filters["area"] = area

    for field, choices in FILTER_FIELDS.items():
        value = form.get(field, "").strip()
        if value and value not in {choice[0] for choice in choices}:
            errors.append(f"Choose a valid {field}.")
        elif value:
            filters[field] = value
    return filters, errors


def _known_locations(records, field_names):
    return list(
        dict.fromkeys(
            record[field_name]
            for record in records
            for field_name in field_names
        )
    )


def _canonical_location(value, options):
    folded_value = value.casefold()
    return next(
        (option for option in options if option.casefold() == folded_value),
        None,
    )


def _search_location(value, options):
    exact = _canonical_location(value, options)
    if exact:
        return exact
    matches = [
        option for option in options if value.casefold() in option.casefold()
    ]
    return matches[0] if len(matches) == 1 else None


def _status_for_api_error(error):
    if isinstance(error, APIUnavailable):
        return 503
    if error.status == 404:
        return 404
    if error.status in (400, 401, 403, 409):
        return error.status
    return 502


def _display_request(record):
    record["category_label"] = dict(CATEGORIES)[record["category"]]
    record["status_label"] = dict(STATUSES)[record["status"]]
    return record


def _uk_timestamp(value):
    try:
        parsed = parse_datetime(value)
    except ValueError:
        parsed = None
    if parsed is None:
        return None
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed, datetime_timezone.utc)
    return parsed.astimezone(ZoneInfo("Europe/London"))


def _require_request_access(user):
    if not user.groups.filter(
        name__in=(REQUEST_VIEWERS_GROUP, REQUEST_EDITORS_GROUP)
    ).exists():
        raise PermissionDenied("Support request access has not been granted.")


@staff_member_required(login_url="login")
def request_list(request):
    _require_request_access(request.user)
    records = []
    filters = {}
    errors = []
    error_status = None
    api_error = None
    locations = []
    areas = []
    view_key = ""

    try:
        if request.method == "POST":
            filters, errors = _filters_from_form(request.POST)
            if not errors:
                records = fetch_requests(request.user)
                locations = _known_locations(records, ("town_city", "area"))
                areas = _known_locations(records, ("area",))
                if filters.get("q"):
                    location = _search_location(filters["q"], locations)
                    if location is None:
                        errors.append(
                            "Choose a known town/city or area from the suggestions. "
                            "Names, phone numbers, and custom text are not searchable."
                        )
                        filters.pop("q")
                if filters.get("area"):
                    area = _canonical_location(filters["area"], areas)
                    if area is None:
                        errors.append("Choose a known area from the list.")
                        filters.pop("area")
                if errors:
                    records = []
                else:
                    if "q" in filters:
                        filters["q"] = location
                    if "area" in filters:
                        filters["area"] = area
                    if filters:
                        records = fetch_requests(request.user, filters)
                    view_key = _remember_filters(request, filters)
        else:
            status_values = request.GET.getlist("status")
            page_values = request.GET.getlist("page")
            view_values = request.GET.getlist("view")
            if (
                set(request.GET.keys()) - {"status", "page", "view"}
                or len(status_values) > 1
                or len(page_values) > 1
                or len(view_values) > 1
                or (status_values and view_values)
                or (view_values and not page_values)
                or status_values and status_values[0] not in {value for value, _label in STATUSES}
            ):
                errors.append("Choose one valid request status.")
            if view_values:
                view_key = view_values[0]
                filters = request.session.get("request_list_views", {}).get(view_key)
                if filters is None:
                    errors.append("These filters have expired. Apply them again.")
                    filters = {}
            if not errors:
                records = fetch_requests(request.user)
                locations = _known_locations(records, ("town_city", "area"))
                areas = _known_locations(records, ("area",))
                if status_values:
                    filters["status"] = status_values[0]
                    view_key = _remember_filters(request, filters)
                    records = [
                        record for record in records
                        if record["status"] == status_values[0]
                    ]
                elif view_values:
                    if filters:
                        records = fetch_requests(request.user, filters)
    except APIError as error:
        api_error = error
        errors.append(error.message)
        error_status = _status_for_api_error(error)
        records = []
        locations = []
        areas = []

    if not locations:
        locations = _known_locations(records, ("town_city", "area"))
    if not areas:
        areas = _known_locations(records, ("area",))
    records = [_display_request(record) for record in records]
    paginator = Paginator(records, 10)
    page = paginator.get_page(request.GET.get("page") if request.method == "GET" else 1)

    return render(
        request,
        "config/request_list.html",
        {
            "requests": page.object_list,
            "page": page,
            "page_range": paginator.get_elided_page_range(page.number, on_each_side=1, on_ends=1),
            "view_key": view_key,
            "filters": filters,
            "categories": CATEGORIES,
            "statuses": STATUSES,
            "priorities": PRIORITIES,
            "locations": locations,
            "areas": areas,
            "errors": errors,
            "has_filters": bool(filters),
            "field_errors": api_error.fields if api_error else {},
            "can_create": request.user.groups.filter(name=REQUEST_EDITORS_GROUP).exists(),
        },
        status=error_status or (400 if errors else 200),
    )


@staff_member_required(login_url="login")
@require_http_methods(["GET", "POST"])
def request_create(request):
    if not request.user.groups.filter(name=REQUEST_EDITORS_GROUP).exists():
        raise PermissionDenied("Support request editor access is required.")

    form = SupportRequestForm(request.POST if request.method == "POST" else None)
    error_message = None
    status = 200
    if request.method == "POST":
        if form.is_valid():
            try:
                record = create_support_request(request.user, form.cleaned_data)
            except APIError as error:
                status = _status_for_api_error(error)
                if isinstance(error, APIUnavailable) or error.status >= 500 or 300 <= error.status < 400:
                    error_message = (
                        "The request could not be confirmed. It may have been saved. "
                        "Check the support request list before submitting again."
                    )
                elif error.status == 400:
                    if isinstance(error.fields, dict):
                        for name, message in error.fields.items():
                            if name in form.fields and isinstance(message, str):
                                form.add_error(name, message)
                    error_message = "The API rejected the request. Review the fields and try again."
                elif error.status in (401, 403):
                    error_message = "The API did not authorise this request. Contact an administrator."
                else:
                    error_message = "The API rejected the request. Check the details before trying again."
            else:
                messages.success(request, "Support request created successfully.")
                return redirect("request-detail", request_id=record["id"])
        else:
            status = 400
        form.mark_invalid_fields()

    return render(
        request, "config/request_create.html",
        {"form": form, "error_message": error_message, "can_view_requests": True},
        status=status,
    )


@staff_member_required(login_url="login")
def request_detail(request, request_id):
    _require_request_access(request.user)
    try:
        record = fetch_request(request.user, request_id)
    except RequestNotFound:
        return render(
            request,
            "config/request_detail.html",
            {
                "error": "Support request not found.",
                "categories": CATEGORIES,
                "statuses": STATUSES,
            },
            status=404,
        )
    except APIError as error:
        return render(
            request,
            "config/request_detail.html",
            {
                "error": error.message,
                "field_errors": error.fields,
                "categories": CATEGORIES,
                "statuses": STATUSES,
            },
            status=_status_for_api_error(error),
        )

    record = _display_request(record)
    record["created_display"] = _uk_timestamp(record["created_at"])
    record["updated_display"] = _uk_timestamp(record["updated_at"])
    booking_context = {}
    if request.user.groups.filter(name__in=(VIEWERS_GROUP, EDITORS_GROUP)).exists():
        booking_context["can_view_bookings"] = True
        try:
            bookings = fetch_active_bookings(request.user, request_id)
            centres = get_cooling_centres(request.user) if bookings else []
            booking_context["bookings"] = _annotate_reassignment_bookings(bookings, centres)
        except (APIError, FlaskAPIError):
            booking_context["booking_error"] = "Booking information is temporarily unavailable."
    bookings_available = (
        bool(booking_context.get("can_view_bookings"))
        and "booking_error" not in booking_context
    )
    has_active_booking = bool(booking_context.get("bookings"))
    ai_context = suggestion_context(
        request, record, bookings_available, has_active_booking
    )
    if request.method == "POST":
        status = request.POST.get("status", "")
        if status not in {choice[0] for choice in STATUSES}:
            return render(
                request,
                "config/request_detail.html",
                {
                    "record": record,
                    "error": "Choose a valid status.",
                    "status_invalid": True,
                    "can_edit": request.user.groups.filter(name=REQUEST_EDITORS_GROUP).exists(),
                    "categories": CATEGORIES,
                    "statuses": STATUSES,
                    **booking_context,
                    **ai_context,
                },
                status=400,
            )
        try:
            update_request_status(request.user, request_id, status)
        except APIError as error:
            return render(
                request,
                "config/request_detail.html",
                {
                    "record": record,
                    "error": error.message,
                    "field_errors": error.fields,
                    "can_edit": request.user.groups.filter(name=REQUEST_EDITORS_GROUP).exists(),
                    "categories": CATEGORIES,
                    "statuses": STATUSES,
                    **booking_context,
                    **ai_context,
                },
                status=_status_for_api_error(error),
            )
        messages.success(request, "Support request status updated.")
        return redirect("request-detail", request_id=request_id)

    return render(
        request,
        "config/request_detail.html",
        {
            "record": record,
            "can_edit": request.user.groups.filter(name=REQUEST_EDITORS_GROUP).exists(),
            "categories": CATEGORIES,
            "statuses": STATUSES,
            **booking_context,
            **ai_context,
        },
    )


_CENTRE_EDIT_SALT = "heatshield.centre-edit"
_CENTRE_EDIT_FIELDS = ("name", "capacity", "area", "opening_hours")


def _require_centre_management(user):
    if not user.groups.filter(name=CENTRE_MANAGERS_GROUP).exists() or not user.groups.filter(
        name__in=(VIEWERS_GROUP, EDITORS_GROUP)
    ).exists():
        raise PermissionDenied("Centre management and booking read access are required.")


def _centre_error_message(error):
    return {
        "centre_capacity_conflict": "Capacity cannot be lower than the current number of active bookings.",
        "centre_archived": "This centre is archived and cannot be changed or reopened.",
        "centre_must_be_closed": "Close this centre before archiving it.",
        "centre_has_active_bookings": "Active bookings remain. Resolve them before archiving this centre.",
        "centre_not_found": "This cooling centre does not exist.",
        "invalid_request": "Review the supplied centre values and try again.",
        "forbidden": "Your staff account is not authorised to manage centres.",
        "unauthenticated": "Centre authentication failed. Please sign in again.",
    }.get(error.code, "Centre information is currently unavailable. Refresh before continuing.")


def _centre_initial(record):
    hours = record.get("opening_hours")
    opens, closes = hours.split("-") if hours else ("", "")
    values = {field: record.get(field) for field in _CENTRE_EDIT_FIELDS}
    return {
        **values, "opens_at": opens, "closes_at": closes,
        "baseline": signing.dumps({"id": record["id"], "values": values}, salt=_CENTRE_EDIT_SALT),
    }


def _uncertain_centre_write(request):
    messages.warning(request, "The centre operation could not be confirmed. Check the centre lists and details before trying again; the operation was not automatically retried.")
    return redirect("centres")


@staff_member_required(login_url="login")
@require_http_methods(["GET", "POST"])
def centre_form(request, centre_id=None):
    _require_centre_management(request.user)
    context = {
        "editing": centre_id is not None,
        "centre_id": centre_id,
        "can_view_requests": request.user.groups.filter(
            name__in=(REQUEST_VIEWERS_GROUP, REQUEST_EDITORS_GROUP)
        ).exists(),
    }
    record = None
    if centre_id is not None:
        try:
            record = fetch_centre(request.user, centre_id)
            if record["is_archived"]:
                raise APIError("centre_archived", "Archived", 409)
        except APIError as error:
            return render(request, "centre_form.html", {**context, "error": _centre_error_message(error)}, status=_status_for_api_error(error))
    initial = _centre_initial(record) if record is not None else {}
    baseline = None
    if request.method == "POST" and record is not None:
        try:
            snapshot = signing.loads(request.POST.get("baseline", ""), salt=_CENTRE_EDIT_SALT, max_age=3600)
            if snapshot["id"] != centre_id or set(snapshot["values"]) != set(_CENTRE_EDIT_FIELDS):
                raise signing.BadSignature("Wrong centre snapshot")
            baseline = snapshot["values"]
        except (signing.BadSignature, KeyError, TypeError):
            return render(request, "centre_form.html", {**context, "error": "This edit form has expired or changed. Reload the current centre before editing."}, status=400)
    form = CentreForm(request.POST if request.method == "POST" else None, initial=initial)
    status = 200
    if request.method == "POST":
        if form.is_valid():
            values = form.api_values()
            changes = {field: value for field, value in values.items() if baseline is None or value != baseline[field]}
            try:
                if record is None:
                    create_centre(request.user, changes)
                elif changes:
                    update_centre(request.user, centre_id, changes)
            except APIError as error:
                if error.status >= 500:
                    return _uncertain_centre_write(request)
                form.add_error(None, _centre_error_message(error))
                status = _status_for_api_error(error)
            else:
                messages.success(request, "Centre created." if record is None else "Centre changes saved." if changes else "No centre changes to save.")
                return redirect("centres")
        else:
            status = 400
    return render(request, "centre_form.html", {**context, "form": form}, status=status)


@staff_member_required(login_url="login")
@require_http_methods(["GET", "POST"])
def centre_action(request, centre_id, operation):
    _require_centre_management(request.user)
    context = {
        "operation": operation,
        "centre_id": centre_id,
        "can_view_requests": request.user.groups.filter(
            name__in=(REQUEST_VIEWERS_GROUP, REQUEST_EDITORS_GROUP)
        ).exists(),
    }
    try:
        record = fetch_centre(request.user, centre_id)
        context["centre"] = record
        if record["is_archived"]:
            raise APIError("centre_archived", "Archived", 409)
        if operation == "archive":
            if record["is_open"]:
                raise APIError("centre_must_be_closed", "Open", 409)
            active = fetch_active_bookings(request.user)
            if any(booking["centre_id"] == centre_id for booking in active):
                raise APIError("centre_has_active_bookings", "Occupied", 409)
    except APIError as error:
        return render(request, "centre_confirmation.html", {**context, "error": _centre_error_message(error)}, status=_status_for_api_error(error))
    form = CentreConfirmationForm(request.POST if request.method == "POST" else None)
    status = 200
    if request.method == "POST":
        if form.is_valid():
            try:
                if operation == "archive":
                    archive_centre(request.user, centre_id)
                else:
                    reopen_centre(request.user, centre_id)
            except APIError as error:
                if error.status >= 500:
                    return _uncertain_centre_write(request)
                form.add_error(None, _centre_error_message(error))
                status = _status_for_api_error(error)
            else:
                messages.success(request, "Centre archived. Historical bookings and audit records are preserved." if operation == "archive" else "Centre reopened. Existing reassignment flags are unchanged.")
                return redirect("centres")
        else:
            status = 400
    return render(request, "centre_confirmation.html", {**context, "form": form}, status=status)
