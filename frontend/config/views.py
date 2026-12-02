
from collections import Counter
from secrets import token_urlsafe

from backend.centre_location import LOCATION_FIELDS
from backend.report_metrics import occupancy_percent
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.core import signing
from django.core.exceptions import ValidationError
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from .ai_review import suggestion_context
from .dashboard_reports import fetch_demand, fetch_occupancy
from .display import status_for_api_error, uk_timestamp
from .duplicate_review import duplicate_context
from .request_location import detail_location_url, location_context, report_lookup_outcome, request_location_action
from .centre_maps import render_location_preview, render_workspace_map
from .api import APIError, APIUnavailable, RequestNotFound
from .api import close_cooling_centre, create_booking, create_support_request
from .api import close_emergency_flag, fetch_emergency_flags
from .api import fetch_active_booking_request_ids, fetch_active_bookings, fetch_reassignment_bookings
from .api import fetch_request, fetch_requests, reassign_booking, update_request_status
from .api_tokens import EDITORS_GROUP, VIEWERS_GROUP, REQUEST_EDITORS_GROUP, REQUEST_VIEWERS_GROUP, CENTRE_MANAGERS_GROUP
from .api_tokens import request_staff_permissions
from .centre_locations import confirm_preview, preview_is_confirmed, read_preview
from .centre_locations import CentreLocationForm, PROPOSAL_SALT, display_location, map_configuration, maps_links
from .api import lookup_centre_location
from .api import archive_centre, create_centre, fetch_centre, reopen_centre, update_centre
from .flask_client import FlaskAPIError, get_cooling_centres
from .forms import (
    BookingForm, CloseCentreForm, EmergencyCloseForm, ReassignmentForm,
    SupportRequestForm, CATEGORIES, PRIORITIES, STATUSES, CentreForm, CentreConfirmationForm,
)


EMERGENCY_FILTERS = (("open", "Emergency review required"),)
# Staff-facing labels for the fixed backend group keys. Unknown keys fall back
# to a readable form so a newer backend does not show raw identifiers.
EMERGENCY_GROUP_LABELS = {
    "unresponsive": "Unresponsive or not responding",
    "seizure": "Seizure or fit",
    "breathing": "Breathing difficulty",
    "confusion": "Confusion or disorientation",
    "heatstroke": "Heatstroke signs",
    "chest_pain": "Chest pain",
    "explicit_emergency": "Explicit emergency",
}
FILTER_FIELDS = {
    "category": CATEGORIES,
    "status": STATUSES,
    "priority": PRIORITIES,
    "emergency": EMERGENCY_FILTERS,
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


def _dashboard_error(error, subject):
    if error.code == "invalid_api_response":
        return f"{subject} could not be verified. Refresh and try again."
    if error.status == 403:
        return f"Access to {subject.lower()} was denied."
    if error.status == 401:
        return "Staff authentication failed. Please sign in again."
    return f"{subject} are temporarily unavailable. Refresh and try again."


@never_cache
@staff_member_required(login_url="login")
def home(request):
    permissions = request_staff_permissions(request)
    if permissions == ["audit:read"]:
        return redirect("audit-list")
    can_view_requests = "requests:read" in permissions
    can_view_bookings = "bookings:read" in permissions
    context = {
        "can_view_requests": can_view_requests,
        "can_view_bookings": can_view_bookings,
        "can_create": "requests:write" in permissions,
    }
    if not can_view_requests:
        context["dashboard_error"] = (
            "You have cooling-centre access but not support-request access. "
            "Use Cooling centres to manage availability and bookings."
            if can_view_bookings else "Support request access has not been granted."
        )
        return render(request, "home.html", context, status=403)

    status = 200
    try:
        demand = fetch_demand(request.user)
        context["demand"] = demand
        context["request_counts"] = {key: value for key, value in demand["kpis"].items() if key != "cancelled"}
    except APIError as error:
        status = 503 if error.status == 503 else _status_for_api_error(error)
        context["dashboard_error"] = _dashboard_error(error, "Support request totals")
    except PermissionDenied:
        context.update(can_view_requests=False, can_create=False,
                       dashboard_error="Support request access has not been granted.")
        return render(request, "home.html", context, status=403)

    if can_view_bookings:
        try:
            context["occupancy"] = fetch_occupancy(request.user)
        except APIError as error:
            context["occupancy_error"] = _dashboard_error(error, "Cooling-centre figures")
        except PermissionDenied:
            # The user's booking grant can be revoked between the two reads.
            context["can_view_bookings"] = False
    return render(request, "home.html", context, status=status)


@staff_member_required(login_url="login")
@never_cache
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
    actions = request.POST.getlist("action")
    if len(actions) > 1 and {"show_destinations", "reassign_booking"}.intersection(actions):
        return render(request, "centres.html", {"error": "Choose one cooling-centre action."}, status=400)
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
        elif action not in ("close_centre", "reassign_booking", "show_destinations"):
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
            if "booking_id" in submitted.errors:
                management_error = (
                    "The booking or destination may no longer be available. "
                    "Refresh and choose from the current options."
                )
            else:
                management_error = submitted.errors["new_centre_id"][0]

    occupancy_error = None
    try:
        counts = Counter(booking["centre_id"] for booking in fetch_active_bookings(request.user))
        centres = [_centre_with_occupancy(centre, counts[centre["id"]]) for centre in centres]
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
        initial={"booking_id": request.POST.get("booking_id")}
        if action == "show_destinations" and len(request.POST.getlist("booking_id")) == 1 else None,
    ) if can_book else None
    selection_error = None
    if action == "show_destinations" and not affected_bookings_error and not reassignment_form.has_booking:
        selection_error = "Choose a booking from the current reassignment list."
        status = 400
    cards = [display_location(centre) for centre in centres]
    card_previews_enabled = bool(map_configuration())
    requested_preview = request.GET.getlist("preview")
    if card_previews_enabled and len(requested_preview) == 1:
        for card in cards:
            if requested_preview[0] == str(card["id"]) and card.get("directions_url"):
                card["preview_frame"] = render_location_preview(
                    request, card["latitude"], card["longitude"], card["accuracy"]
                )
                break
    return render(
        request, "centres.html",
        {"centres": cards, "card_previews_enabled": card_previews_enabled,
         "form": form, "booking_error": booking_error,
         "management_error": management_error,
         "eligible_requests_error": eligible_requests_error,
         "affected_bookings_error": affected_bookings_error,
         "occupancy_error": occupancy_error,
         "can_view_requests": can_view_requests, "can_manage_bookings": can_book,
         "can_manage_centres": can_manage_centres, "archived": archived,
         "available_centres": available, "eligible_requests": requests,
         "affected_bookings": affected_bookings,
         "reassignment_form": reassignment_form, "selection_error": selection_error},
        status=status,
    )


def _centre_with_occupancy(centre, active):
    percent = occupancy_percent(active, centre["capacity"])
    return {
        **centre,
        "active_count": active,
        "can_archive": not centre["is_open"] and centre.get("is_archived") is False and active == 0,
        "occupancy_percent": percent,
        "occupancy_gauge": min(100, percent) if percent is not None else None,
        "over_capacity": active > centre["capacity"],
    }


def _annotate_reassignment_bookings(bookings, centres):
    centres_by_id = {centre["id"]: centre for centre in centres}
    annotated = []
    for booking in bookings:
        centre_id = booking["centre_id"]
        centre = centres_by_id.get(centre_id, {})
        annotated.append({
            **booking,
            "centre_name": centre.get("name", f"Centre #{centre_id}"),
            "centre_open": centre.get("is_open"),
        })
    return annotated


def _management_error_message(error):
    if error.code == "invalid_reassignment" and error.message == "Choose a different cooling centre.":
        return ReassignmentForm.same_centre_error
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
    return status_for_api_error(error)


def _display_request(record):
    record["category_label"] = dict(CATEGORIES)[record["category"]]
    record["status_label"] = dict(STATUSES)[record["status"]]
    return record


def _uk_timestamp(value):
    return uk_timestamp(value)


def _emergency_supported(records):
    return any("emergency" in record for record in records)


def _emergency_open(record):
    emergency = record.get("emergency")
    return emergency if emergency and emergency.get("status") == "open" else None


def _annotate_emergency_flag(flag, current_revision):
    flag["raised_display"] = _uk_timestamp(flag["raised_at"])
    flag["closed_display"] = (
        _uk_timestamp(flag["closed_at"]) if flag.get("closed_at") else None
    )
    flag["group_labels"] = [
        EMERGENCY_GROUP_LABELS.get(group, group.replace("_", " ").capitalize())
        for group in flag["groups"]
    ]
    raised_revision = flag["raised_for_revision"]
    closed_revision = flag.get("closed_for_revision")
    flag["raised_revision_mismatch"] = (
        current_revision is not None and raised_revision != current_revision
    )
    flag["closed_revision_mismatch"] = (
        closed_revision is not None
        and current_revision is not None
        and closed_revision != current_revision
    )
    if flag["closed_revision_mismatch"]:
        flag["revision_message"] = (
            f"This decision covers description version {closed_revision}; "
            f"the current description is version {current_revision}."
        )
    elif flag["raised_revision_mismatch"]:
        flag["revision_message"] = (
            f"This flag was raised for description version {raised_revision}; "
            f"the current description is version {current_revision}."
        )
    else:
        flag["revision_message"] = ""
    return flag


def _emergency_context(request, record, can_edit):
    """Build emergency visibility, history and decision form for one request."""
    supported = "emergency" in record
    current_revision = record.get("description_revision")
    emergency = record.get("emergency")
    if emergency is not None:
        _annotate_emergency_flag(emergency, current_revision)
    open_flag = _emergency_open(record)
    context = {
        "emergency_supported": supported,
        "emergency": emergency,
        "emergency_open": open_flag,
        "description_revision": current_revision,
        "emergency_history": [],
        "emergency_history_state": "unsupported",
        "emergency_history_error": "",
        "emergency_form": None,
    }
    if supported:
        try:
            history = fetch_emergency_flags(request.user, record["id"])
        except APIError as error:
            context["emergency_history_state"] = "unavailable"
            if error.status in (401, 403):
                context["emergency_history_error"] = (
                    "Emergency review history is not available for your account."
                )
            else:
                context["emergency_history_error"] = (
                    "Emergency review history is temporarily unavailable. "
                    "Refresh before deciding whether a flag exists."
                )
        else:
            context["emergency_history"] = [
                _annotate_emergency_flag(flag, current_revision) for flag in history
            ]
            context["emergency_history_state"] = "available" if history else "empty"
        if open_flag and can_edit:
            context["emergency_form"] = EmergencyCloseForm(initial={
                "flag_id": open_flag["id"],
                "expected_request_updated_at": record["updated_at"],
            })
    return context


def _emergency_error_message(error):
    return {
        "flag_not_open": (
            "Another staff member has already reviewed this emergency flag. "
            "The latest request information will be reloaded."
        ),
        "flag_not_found": "This emergency flag no longer exists. Refresh the request.",
        "request_changed": (
            "The request changed after you opened it. Review the latest request "
            "information before recording an emergency decision."
        ),
        "request_not_found": "The support request no longer exists.",
        "emergency_review_required": (
            "Review and close the open emergency flag before changing this request."
        ),
        "invalid_request": "Check the emergency decision and staff note.",
        "forbidden": (
            "Your staff account is not authorised to record emergency decisions."
        ),
        "unauthenticated": (
            "Emergency review authentication failed. Sign in again or contact an administrator."
        ),
    }.get(
        error.code,
        "The emergency decision could not be recorded. Refresh and try again.",
    )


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
    emergency_supported = False
    emergency_filter_available = False

    try:
        if request.method == "POST":
            filters, errors = _filters_from_form(request.POST)
            if not errors:
                records = fetch_requests(request.user)
                emergency_supported = _emergency_supported(records)
                # With no records the backend's support cannot be inferred, but
                # the result is provably empty. Keep the filter usable without
                # calling an endpoint an older backend may not provide.
                emergency_filter_available = emergency_supported or not records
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
                if filters.get("emergency") and not emergency_filter_available:
                    errors.append(
                        "Emergency review filtering is not available with the "
                        "connected backend."
                    )
                    filters.pop("emergency")
                if errors:
                    records = []
                else:
                    if "q" in filters:
                        filters["q"] = location
                    if "area" in filters:
                        filters["area"] = area
                    if filters and records:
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
                emergency_supported = _emergency_supported(records)
                emergency_filter_available = emergency_supported or not records
                locations = _known_locations(records, ("town_city", "area"))
                areas = _known_locations(records, ("area",))
                if filters.get("emergency") and not emergency_filter_available:
                    errors.append(
                        "Emergency review filtering is not available with the "
                        "connected backend."
                    )
                    filters.pop("emergency", None)
                    records = []
                elif status_values:
                    filters["status"] = status_values[0]
                    view_key = _remember_filters(request, filters)
                    records = [
                        record for record in records
                        if record["status"] == status_values[0]
                    ]
                elif view_values:
                    if filters and records:
                        records = fetch_requests(request.user, filters)
    except APIError as error:
        api_error = error
        errors.append(error.message)
        error_status = _status_for_api_error(error)
        records = []
        locations = []
        areas = []
        emergency_filter_available = False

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
            "emergency_supported": emergency_supported,
            "emergency_filter_available": emergency_filter_available,
            "emergency_filters": EMERGENCY_FILTERS,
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
                record = create_support_request(request.user, form.api_values())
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
                if form.cleaned_data["postcode"]:
                    report_lookup_outcome(request, record.get("lookup_outcome"))
                    return redirect(detail_location_url(record["id"]))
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
@never_cache
def request_detail(request, request_id, location_action=False):
    _require_request_access(request.user)
    if location_action or (request.method == "POST" and request.GET.get("location") == "show"):
        return request_location_action(request, request_id, _render_request_detail)
    return _render_request_detail(request, request_id)


def _render_request_detail(request, request_id, *, location_form=None, location_status=200, location_review=False):
    try:
        record = fetch_request(request.user, request_id)
        duplicates = duplicate_context(request, record, _uk_timestamp)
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
    can_edit = request.user.groups.filter(name=REQUEST_EDITORS_GROUP).exists()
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
    emergency_context = _emergency_context(request, record, can_edit)
    context = {
        "record": record,
        "can_edit": can_edit,
        "categories": CATEGORIES,
        "statuses": STATUSES,
        **booking_context,
        **ai_context,
        **emergency_context,
        **duplicates,
        **location_context(request, record, can_edit, location_form, location_review),
    }

    if location_form is not None:
        status = 409 if context.get("location_stale") else location_status
        return render(request, "config/request_detail.html", context, status=status)

    if request.method == "POST":
        if len(request.POST.getlist("action")) > 1 or {"town_city", "area", "postcode", "lookup_postcode", "confirm_remove"}.intersection(request.POST):
            context["error"] = "Use the support location form for location changes."
            return render(request, "config/request_detail.html", context, status=400)
        if request.POST.get("action") == "close_emergency":
            if not can_edit:
                raise PermissionDenied("Support request editor access is required.")
            submitted = EmergencyCloseForm(request.POST)
            if not submitted.is_valid():
                context["emergency_form"] = submitted
                context["error"] = "Check the emergency decision and staff note."
                return render(
                    request, "config/request_detail.html", context, status=400,
                )
            open_flag = emergency_context["emergency_open"]
            if not open_flag or submitted.cleaned_data["flag_id"] != open_flag["id"]:
                messages.warning(
                    request,
                    "This emergency flag has already been reviewed or is no longer open. "
                    "The latest request information will be reloaded.",
                )
                return redirect("request-detail", request_id=request_id)
            try:
                closed = close_emergency_flag(
                    request.user,
                    submitted.cleaned_data["flag_id"],
                    submitted.cleaned_data["outcome"],
                    submitted.cleaned_data["note"],
                    submitted.cleaned_data["expected_request_updated_at"],
                )
            except APIError as error:
                if error.status == 400:
                    context["emergency_form"] = submitted
                    context["error"] = _emergency_error_message(error)
                    context["field_errors"] = error.fields
                    return render(
                        request, "config/request_detail.html", context, status=400,
                    )
                if error.code == "request_changed":
                    # Show the current request, keep the staff note and let the
                    # editor decide again. Nothing is retried automatically and
                    # the refreshed version is only sent by a new submission.
                    try:
                        latest = _display_request(fetch_request(request.user, request_id))
                    except (RequestNotFound, APIError):
                        messages.error(request, _emergency_error_message(error))
                        return redirect("request-detail", request_id=request_id)
                    latest["created_display"] = _uk_timestamp(latest["created_at"])
                    latest["updated_display"] = _uk_timestamp(latest["updated_at"])
                    refreshed = _emergency_context(request, latest, can_edit)
                    refreshed_flag = refreshed["emergency_open"]
                    if (
                        not refreshed_flag
                        or refreshed_flag["id"] != submitted.cleaned_data["flag_id"]
                    ):
                        messages.warning(
                            request,
                            "The emergency flag you reviewed is no longer open. "
                            "Your staff note and decision were not saved. Review the "
                            "latest request and any replacement emergency flag before "
                            "deciding again.",
                        )
                        return redirect("request-detail", request_id=request_id)
                    context.update({"record": latest, **refreshed})
                    context["emergency_form"] = EmergencyCloseForm(initial={
                        "flag_id": refreshed_flag["id"],
                        "outcome": submitted.cleaned_data["outcome"],
                        "note": submitted.cleaned_data["note"],
                        "expected_request_updated_at": latest["updated_at"],
                    })
                    context["error"] = (
                        "The request changed while you were reviewing it. Your staff "
                        "note has been kept. Review the updated request and emergency "
                        "history, then submit the decision again."
                    )
                    return render(
                        request, "config/request_detail.html", context, status=409,
                    )
                if isinstance(error, APIUnavailable) or error.status >= 500:
                    messages.warning(
                        request,
                        "The emergency decision could not be confirmed. Reload the "
                        "request and check the flag and history before retrying; do "
                        "not assume the decision was saved.",
                    )
                else:
                    messages.error(request, _emergency_error_message(error))
                return redirect("request-detail", request_id=request_id)
            messages.success(
                request,
                f"Emergency review recorded as {closed['status']}. HeatShield has "
                "not contacted emergency services or carried out any external action.",
            )
            return redirect("request-detail", request_id=request_id)

        if "action" in request.POST:
            context["error"] = "Unknown request action."
            return render(request, "config/request_detail.html", context, status=400)
        status = request.POST.get("status", "")
        if status not in {choice[0] for choice in STATUSES}:
            context.update({"error": "Choose a valid status.", "status_invalid": True})
            return render(
                request, "config/request_detail.html", context, status=400,
            )
        if emergency_context["emergency_open"] and status in ("resolved", "cancelled"):
            context.update({
                "error": (
                    "Review and close the open emergency flag before resolving or "
                    "cancelling this request."
                ),
                "status_invalid": True,
            })
            return render(
                request, "config/request_detail.html", context, status=409,
            )
        try:
            update_request_status(request.user, request_id, status)
        except APIError as error:
            context.update({
                "error": (
                    _emergency_error_message(error)
                    if error.code == "emergency_review_required"
                    else error.message
                ),
                "field_errors": error.fields,
            })
            return render(
                request, "config/request_detail.html", context,
                status=_status_for_api_error(error),
            )
        messages.success(request, "Support request status updated.")
        return redirect("request-detail", request_id=request_id)

    return render(request, "config/request_detail.html", context)


@staff_member_required(login_url="login")
@never_cache
@require_http_methods(["GET"])
def centre_map(request):
    """Show centre-only map data and the accessible list under booking-read permissions."""
    if not request.user.groups.filter(name__in=(VIEWERS_GROUP, EDITORS_GROUP)).exists():
        raise PermissionDenied("Booking read access has not been granted.")
    context = {
        "can_view_requests": request.user.groups.filter(
            name__in=(REQUEST_VIEWERS_GROUP, REQUEST_EDITORS_GROUP)
        ).exists()
    }
    try:
        centres = [
            display_location(row)
            for row in get_cooling_centres(request.user)
            if not row.get("is_archived")
        ]
    except FlaskAPIError:
        return render(
            request,
            "centre_map.html",
            {**context, "error": "Centre information is currently unavailable."},
            status=503,
        )
    context["map_frame"], has_markers = render_workspace_map(request, centres)
    return render(
        request,
        "centre_map.html",
        {**context, "centres": centres, "has_markers": has_markers},
    )


def _location_page(request, context, data, *, error=None, status=None):
    """Re-display unsaved values. Only a validated Save can reach the centre API."""
    context["form"] = CentreForm(initial=data)
    context["location_form"] = CentreLocationForm(initial=data)
    if error:
        context["lookup_error"] = error
    return render(
        request, "centre_form.html", context, status=status or (400 if error else 200)
    )


def _discard_preview(data):
    for key in (
        "confirmed_preview",
        "proposal",
        "location_confirmed",
        "latitude",
        "longitude",
        "removal",
    ):
        data.pop(key, None)
    data["location_mode"] = "keep"


def _show_location_preview(request, context, data, preview, *, confirmed=False):
    approximate = preview["location_source"] == "postcode"
    label = "Approximate location" if approximate else "Corrected location"
    lat, lon = preview["latitude"], preview["longitude"]
    context["preview"] = {
        **maps_links(lat, lon),
        "label": label,
        "approximate": approximate,
        "frame": render_location_preview(request, lat, lon, label),
    }
    context["preview_confirmed"] = confirmed
    data.update(latitude=lat, longitude=lon, location_mode="proposal")


def _new_location_preview(request, context, data, values, point, *, error=None):
    preview = {
        **point,
        "address": values["address"],
        "postcode": values["postcode"],
        "staff": request.user.pk,
        "centre": context["centre_id"],
    }
    data["proposal"] = signing.dumps(preview, salt=PROPOSAL_SALT)
    data.pop("confirmed_preview", None)
    data.pop("location_confirmed", None)
    _show_location_preview(request, context, data, preview)
    return _location_page(request, context, data, error=error)


def _location_lookup(request, context, data, values):
    _discard_preview(data)
    postcode = values["postcode"]
    if not postcode:
        return _location_page(request, context, data, error="Enter a full UK postcode.")
    try:
        point = lookup_centre_location(request.user, postcode)
    except APIError as error:
        message = {
            "postcode_not_found": "No current location was found for this postcode.",
            "forbidden": "Your account cannot look up centre locations.",
        }.get(
            error.code,
            "Lookup is unavailable. Use Advanced location settings or save without a location.",
        )
        return _location_page(
            request,
            context,
            data,
            error=message,
            status=503 if error.status == 503 else _status_for_api_error(error),
        )
    context["location_found"] = True
    return _new_location_preview(request, context, data, values, point)


def _location_correction(request, context, data, values, previous, *, error=None):
    """Show the newly supplied point before it can be confirmed, even without JavaScript."""
    lat, lon = values["latitude"], values["longitude"]
    data.pop("confirmed_preview", None)
    data.pop("location_confirmed", None)
    if lat is None or lon is None:
        context["advanced_open"] = True
        return _location_page(
            request,
            context,
            data,
            error="Enter both latitude and longitude to preview your correction.",
        )
    if previous and (lat, lon) == (previous["latitude"], previous["longitude"]):
        # Keep the same signed token, original postcode provenance and receipt lifetime.
        _show_location_preview(request, context, data, previous)
        return _location_page(request, context, data)
    saved = context.get("saved_location") or {}
    if saved.get("location_source") == "postcode" and (lat, lon) == (
        saved.get("latitude"),
        saved.get("longitude"),
    ):
        context["advanced_open"] = True
        return _location_page(
            request,
            context,
            data,
            error="These coordinates match the saved approximate location. Change the coordinates or select Find location again.",
        )
    point = {"latitude": lat, "longitude": lon, "location_source": "manual"}
    return _new_location_preview(request, context, data, values, point, error=error)


def _review_location(request, context, data, values, action):
    token = data.get("proposal", "")
    preview = None
    if token:
        try:
            preview = read_preview(
                token,
                request.user.pk,
                context["centre_id"],
                values["address"],
                values["postcode"],
            )
        except ValidationError as error:
            _discard_preview(data)
            return _location_page(request, context, data, error=error.messages[0])
    if action == "correct":
        return _location_correction(request, context, data, values, preview)
    if not preview:
        context["advanced_open"] = True
        return _location_page(
            request,
            context,
            data,
            error="Select Correct location to preview the coordinates before confirming.",
        )
    if (values["latitude"], values["longitude"]) != (
        preview["latitude"],
        preview["longitude"],
    ):
        return _location_correction(
            request,
            context,
            data,
            values,
            preview,
            error="The location changed. Check the corrected preview before confirming.",
        )

    confirmed = preview_is_confirmed(token, data.get("confirmed_preview", ""))
    if action == "confirm_location":
        if values["location_confirmed"]:
            data["confirmed_preview"] = confirm_preview(token)
            confirmed = True
        _show_location_preview(request, context, data, preview, confirmed=confirmed)
        return _location_page(
            request,
            context,
            data,
            error=None if confirmed else "Tick the confirmation box before confirming.",
        )
    _show_location_preview(request, context, data, preview, confirmed=confirmed)
    if not confirmed:
        return _location_page(
            request,
            context,
            data,
            error="Confirm the location before saving the centre.",
        )
    data["location_confirmed"] = "on"
    return None


def _location_removal(request, context, data, action):
    saved = context.get("saved_location") or {}
    identity = [
        request.user.pk,
        context["centre_id"],
        *(saved.get(key) for key in LOCATION_FIELDS),
    ]
    salt = "heatshield.centre-location-removal"
    if action == "remove_location":
        _discard_preview(data)
        if not saved.get("search_url"):
            return _location_page(
                request, context, data, error="There is no saved location to remove."
            )
        data["location_mode"] = "clear"
        data["removal"] = signing.dumps(identity, salt=salt, compress=True)
        return _location_page(request, context, data)
    if not saved.get("search_url") and not data.get("removal"):
        data["location_mode"] = "keep"
        return None
    try:
        original = signing.loads(data.get("removal", ""), salt=salt, max_age=600)
    except signing.BadSignature:
        original = None
    if original != identity:
        _discard_preview(data)
        return _location_page(
            request,
            context,
            data,
            status=409,
            error="Check the saved location and select Remove saved location again.",
        )
    # Flask compares this signed snapshot again while holding the write lock.
    context["reviewed_removal"] = dict(zip(LOCATION_FIELDS, original[2:], strict=True))
    return None


def _location_workflow(request, context, data):
    """Return a form response for intermediate actions; normal saves continue in centre_form."""
    action = data.get("action", "save_centre")
    mode = data.get("location_mode") or "keep"
    if action == "cancel_preview":
        _discard_preview(data)
        context["location_notice"] = "Pending location change cancelled."
        return _location_page(request, context, data)
    if action == "remove_location" or (action == "save_centre" and mode == "clear"):
        return _location_removal(request, context, data, action)
    if action == "save_centre":
        if mode == "keep":
            return None
        if mode not in ("proposal", "manual"):
            return _location_page(
                request, context, data, error="Choose a valid location action."
            )
    if action not in ("lookup", "correct", "confirm_location", "save_centre"):
        return _location_page(
            request, context, data, error="Choose a centre form action."
        )

    # Lookup only needs geographical context; other centre fields may be unfinished.
    preview_mode = "proposal" if data.get("proposal") else "manual"
    checking = {**data, "location_mode": "keep" if action == "lookup" else preview_mode}
    location = CentreLocationForm(checking)
    if not location.is_valid():
        # Retain provenance for a subsequent correction, but hide invalid previews and drop consent.
        location.data.pop("confirmed_preview", None)
        location.data.pop("location_confirmed", None)
        context["advanced_open"] = action != "lookup"
        context["form"] = CentreForm(initial=data)
        context["location_form"] = location
        return render(request, "centre_form.html", context, status=400)
    if action == "lookup":
        return _location_lookup(request, context, data, location.cleaned_data)
    return _review_location(request, context, data, location.cleaned_data, action)


_CENTRE_EDIT_SALT = "heatshield.centre-edit"
_CENTRE_EDIT_FIELDS = ("name", "capacity", "area", "opening_hours", "address", "postcode")


def _require_centre_management(user):
    if not user.groups.filter(name=CENTRE_MANAGERS_GROUP).exists() or not user.groups.filter(
        name__in=(VIEWERS_GROUP, EDITORS_GROUP)
    ).exists():
        raise PermissionDenied("Centre management and booking read access are required.")


def _centre_error_message(error):
    return {
        "centre_capacity_conflict": "Capacity cannot be lower than the current number of active bookings.",
        "stale_location": "Another staff member changed the centre location. Reload the centre and confirm the current location.",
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
        "latitude": record.get("latitude"), "longitude": record.get("longitude"),
        "baseline": signing.dumps({"id": record["id"], "values": values}, salt=_CENTRE_EDIT_SALT),
    }


def _uncertain_centre_write(request):
    messages.warning(request, "The centre operation could not be confirmed. Check the centre lists and details before trying again; the operation was not automatically retried.")
    return redirect("centres")


@staff_member_required(login_url="login")
@never_cache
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
    post = request.POST if request.method == "POST" else None
    if record:
        context["saved_location"] = display_location(record)
    if post is not None:
        post = post.dict()
        response = _location_workflow(request, context, post)
        if response is not None:
            return response
    form = CentreForm(post, initial=initial)
    location = CentreLocationForm(post, initial=initial)
    context["location_form"] = location
    status = 200
    if request.method == "POST":
        geo_valid = location.is_valid()
        geo_changes = {}
        if geo_valid:
            try:
                geo_changes = location.changes(baseline, request.user.pk, centre_id)
            except ValidationError as error:
                if error.code == "discard_preview":
                    # The preview can expire between the workflow check and API projection.
                    _discard_preview(post)
                    context.pop("preview", None)
                    context.pop("preview_confirmed", None)
                    location = CentreLocationForm(post, initial=initial)
                    location.is_valid()
                    context["location_form"] = location
                location.add_error(None, error)
                geo_valid = False
        if form.is_valid() and geo_valid:
            values = form.api_values()
            changes = {field: value for field, value in values.items() if baseline is None or value != baseline[field]}
            changes.update(geo_changes)
            if "reviewed_removal" in context:
                changes["expected_location"] = context["reviewed_removal"]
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
                if operation == "archive":
                    messages.success(request, "Centre archived. Historical bookings and audit records are preserved.")
                else:
                    messages.success(request, "The centre is open. Its active bookings have no outstanding reassignment flags.")
                return redirect("centres")
        else:
            status = 400
    return render(request, "centre_confirmation.html", {**context, "form": form}, status=status)
