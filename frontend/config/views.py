
from django.contrib import messages
from django.shortcuts import redirect, render

from .api import APIError, APIUnavailable, RequestNotFound
from .api import fetch_request, fetch_requests, update_request_status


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


def home(request):
    return redirect("request-list")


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


def _contains_personal_search(query, records):
    folded_query = query.casefold()
    if any(character.isdigit() for character in query):
        return True
    return any(
        folded_query in record["resident_name"].casefold()
        for record in records
    )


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
    if error.status == 400:
        return 400
    return 502


def _display_request(record):
    record["category_label"] = dict(CATEGORIES)[record["category"]]
    record["status_label"] = dict(STATUSES)[record["status"]]
    return record


def request_list(request):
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
                records = fetch_requests()
                locations = _known_locations(records, ("town_city", "area"))
                areas = _known_locations(records, ("area",))
                if filters.get("q"):
                    location = _search_location(filters["q"], locations)
                    if location is None or _contains_personal_search(
                        location or filters["q"], records
                    ):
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
                        records = fetch_requests(filters)
        else:
            records = fetch_requests()
            locations = _known_locations(records, ("town_city", "area"))
            areas = _known_locations(records, ("area",))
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


def request_detail(request, request_id):
    try:
        record = fetch_request(request_id)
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
                    "categories": CATEGORIES,
                    "statuses": STATUSES,
                },
                status=400,
            )
        try:
            update_request_status(request_id, status)
        except APIError as error:
            return render(
                request,
                "config/request_detail.html",
                {
                    "record": record,
                    "error": error.message,
                    "field_errors": error.fields,
                    "selected_status": status,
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
            "categories": CATEGORIES,
            "statuses": STATUSES,
        },
    )
