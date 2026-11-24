
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect, render

from .api import APIError, APIUnavailable, RequestNotFound
from .api import create_booking, fetch_active_booking_request_ids, fetch_request
from .api import fetch_requests, update_request_status
from .api_tokens import EDITORS_GROUP, REQUEST_EDITORS_GROUP, REQUEST_VIEWERS_GROUP
from .flask_client import FlaskAPIError, get_cooling_centres
from .forms import BookingForm


CATEGORIES = (
    ("cooling_space", "Cooling space"),
    ("welfare_visit", "Welfare visit"),
    ("practical_assistance", "Practical assistance"),
)
STATUSES = (
    ("open", "Open"),
    ("in_progress", "In progress"),
    ("resolved", "Resolved"),
    ("cancelled", "Cancelled"),
)
PRIORITIES = (
    ("low", "Low"),
    ("medium", "Medium"),
    ("high", "High"),
    ("urgent", "Urgent"),
)
FILTER_FIELDS = {
    "category": CATEGORIES,
    "status": STATUSES,
    "priority": PRIORITIES,
}
ALLOWED_FORM_FIELDS = {"q", "area", *FILTER_FIELDS, "csrfmiddlewaretoken"}


@staff_member_required(login_url="login")
def home(request):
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
                    "Request Viewer or Request Editor access is required."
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
                "dashboard_error": (
                    "Support request totals are temporarily unavailable. "
                    "Refresh and try again."
                ),
            },
            status=_status_for_api_error(error),
        )

    outstanding = sum(
        record["status"] in ("open", "in_progress") for record in records
    )
    completed = sum(record["status"] == "resolved" for record in records)
    return render(
        request,
        "home.html",
        {
            "can_view_requests": True,
            "request_counts": {
                "outstanding": outstanding,
                "completed": completed,
                "total": len(records),
            },
        },
    )


@staff_member_required(login_url="login")
def cooling_centres(request):
    can_book = request.user.groups.filter(name=EDITORS_GROUP).exists()
    can_view_requests = request.user.groups.filter(
        name__in=(REQUEST_VIEWERS_GROUP, REQUEST_EDITORS_GROUP)
    ).exists()
    if request.method == "POST" and not can_book:
        raise PermissionDenied("Booking editor access has not been granted.")

    booking_error = None
    status = 200
    if request.method == "POST":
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
                messages.success(request, "Booking confirmed. Centre availability has been updated.")
                return redirect("centres")
        else:
            status = 400

    try:
        centres = get_cooling_centres(request.user)
    except FlaskAPIError:
        return render(
            request,
            "centres.html",
            {"centres": [], "error": "The cooling centre API is unavailable.",
             "booking_error": booking_error, "can_view_requests": can_view_requests},
            status=503,
        )

    available = [
        centre for centre in centres
        if centre["is_open"] and centre["available_places"] > 0
    ] if can_book else []
    requests = None
    if can_book and can_view_requests:
        try:
            booked_ids = fetch_active_booking_request_ids(request.user)
            requests = [
                record for record in fetch_requests(request.user, {"category": "cooling_space"})
                if record["status"] in ("open", "in_progress") and record["id"] not in booked_ids
            ]
        except APIError as error:
            return render(
                request, "centres.html",
                {"centres": centres, "booking_error": booking_error,
                 "load_error": "Eligible requests could not be loaded.",
                 "can_view_requests": can_view_requests},
                status=_status_for_api_error(error),
            )
    form = BookingForm(
        request.POST if request.method == "POST" else None,
        centres=available,
        requests=requests,
    ) if can_book else None
    return render(
        request, "centres.html",
        {"centres": centres, "form": form, "booking_error": booking_error,
         "can_view_requests": can_view_requests, "available_centres": available,
         "eligible_requests": requests},
        status=status,
    )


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
        else:
            status_values = request.GET.getlist("status")
            if request.GET and (
                set(request.GET.keys()) != {"status"}
                or len(status_values) != 1
                or status_values[0] not in {value for value, _label in STATUSES}
            ):
                errors.append("Choose one valid request status.")
            if not errors:
                records = fetch_requests(request.user)
                locations = _known_locations(records, ("town_city", "area"))
                areas = _known_locations(records, ("area",))
                if status_values:
                    filters["status"] = status_values[0]
                    records = [
                        record for record in records
                        if record["status"] == status_values[0]
                    ]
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

    return render(
        request,
        "config/request_list.html",
        {
            "requests": records,
            "filters": filters,
            "categories": CATEGORIES,
            "statuses": STATUSES,
            "priorities": PRIORITIES,
            "locations": locations,
            "areas": areas,
            "errors": errors,
            "has_filters": bool(filters),
            "field_errors": api_error.fields if api_error else {},
        },
        status=error_status or (400 if errors else 200),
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
                    "selected_status": status,
                    "can_edit": request.user.groups.filter(name=REQUEST_EDITORS_GROUP).exists(),
                    "categories": CATEGORIES,
                    "statuses": STATUSES,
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
        },
    )
