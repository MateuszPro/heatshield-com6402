"""Staff-only controls for the support location on one request detail page."""

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect, render
from django.urls import Resolver404, resolve, reverse
from django.utils.cache import add_never_cache_headers
from django.views.decorators.http import require_POST

from .api import APIError, fetch_request_location, update_request_location
from .api_tokens import REQUEST_EDITORS_GROUP
from .forms import SupportPostcodeField


def private_location_responses(get_response):
    """Apply private response policies after Django has handled the request."""

    def middleware(request):
        response = get_response(request)
        is_export = request.path_info in {"/reports/export", "/reports/export/"}
        is_duplicate_action = request.path_info.startswith(
            "/requests/"
        ) and request.path_info.rstrip("/").endswith("/duplicate-reviews")
        if (
            is_export
            or is_duplicate_action
            or request.path_info == "/audit"
            or request.path_info.startswith("/audit/")
        ):
            # Also cover URL resolution, middleware redirects and access/CSRF errors.
            add_never_cache_headers(response)
            response.headers["Referrer-Policy"] = "no-referrer"
            if is_export:
                response.headers["X-Content-Type-Options"] = "nosniff"
            return response
        match = request.resolver_match
        if match is None and request.path_info.endswith("/closure-impact/"):
            # A middleware redirect or error can arrive before Django resolves the URL.
            try:
                match = resolve(request.path_info, getattr(request, "urlconf", None))
            except Resolver404:
                return response
        if match and match.url_name in {
            "request-create",
            "request-detail",
            "request-location-action",
            "closure-impact",
        }:
            add_never_cache_headers(response)
            if match.url_name == "closure-impact":
                response.headers["Referrer-Policy"] = "no-referrer"
        return response

    return middleware


def detail_location_url(request_id):
    return reverse(
        "request-detail",
        args=[request_id],
        query={"location": "show"},
        fragment="support-location",
    )


def location_context(request, record, can_edit, submitted=None, require_review=False):
    if submitted is None and (
        request.method != "GET" or request.GET.get("location") != "show"
    ):
        return {}
    try:
        location = fetch_request_location(request.user, record["id"])
    except APIError:
        return {"location_unavailable": True}

    version = location["request_updated_at"]
    stale = record["updated_at"] != version
    if submitted is not None:
        expected = submitted.cleaned_data.get("expected_request_updated_at")
        if expected and len(submitted.data.getlist("expected_request_updated_at")) == 1:
            stale = stale or expected != version
        else:
            require_review = True
    review = stale or require_review
    edit_form = LocationActionForm(initial=location)
    if submitted is not None and submitted.data.get("action") == "set" and not review:
        edit_form = submitted
        for name in ("town_city", "area", "postcode"):
            if name in edit_form.errors:
                edit_form.fields[name].widget.attrs["class"] += " is-invalid"
    return {
        "support_location": location,
        "location_editable": can_edit
        and record["status"] in ("open", "in_progress")
        and not review,
        "location_stale": stale,
        "location_review": review,
        "location_set_form": edit_form,
        "location_submitted": submitted,
    }


def report_lookup_outcome(request, outcome):
    if outcome and outcome != "resolved":
        reason = {
            "not_found": "No current position was found for this postcode.",
            "unavailable": "Postcode lookup is temporarily unavailable.",
            "invalid_response": "The postcode service returned an unusable position.",
        }[outcome]
        messages.warning(request, f"Postcode recorded. {reason}")


class LocationActionForm(forms.Form):
    action = forms.ChoiceField(
        choices=[(name, name) for name in ("set", "retry_lookup", "remove")]
    )
    expected_request_updated_at = forms.CharField(max_length=100, strip=False)
    town_city = forms.CharField(
        label="Support town/city", max_length=100, required=False
    )
    area = forms.CharField(label="Support area", max_length=100, required=False)
    postcode = SupportPostcodeField(required=False)
    confirm_remove = forms.BooleanField(required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, auto_id="support-%s", **kwargs)
        for name in ("town_city", "area"):
            self.fields[name].required = (
                not self.is_bound or self.data.get("action") == "set"
            )
            self.fields[name].widget.attrs.update(
                {"class": "form-control", "autocomplete": "off"}
            )

    def clean_expected_request_updated_at(self):
        version = self.cleaned_data["expected_request_updated_at"]
        if not version.strip():
            raise forms.ValidationError("Reopen the saved location before editing.")
        return version

    def clean(self):
        cleaned = super().clean()
        action = cleaned.get("action")
        allowed = {"csrfmiddlewaretoken", "action", "expected_request_updated_at"}
        if action == "set":
            allowed.update(("town_city", "area", "postcode"))
        elif action == "remove":
            allowed.add("confirm_remove")
            if self.data.get("confirm_remove") != "on":
                self.add_error(
                    "confirm_remove",
                    "Confirm removal of the postcode and its position.",
                )
        if set(self.data) - allowed or any(
            len(self.data.getlist(key)) != 1 for key in self.data
        ):
            raise forms.ValidationError(
                "This location form contains unexpected fields."
            )
        return cleaned

    def api_values(self):
        keys = ["action", "expected_request_updated_at"]
        if self.cleaned_data["action"] == "set":
            keys += ["town_city", "area"]
            if "postcode" in self.data:
                keys.append("postcode")
        return {name: self.cleaned_data[name] for name in keys}


@require_POST
def request_location_action(request, request_id, render_detail):
    if not request.user.groups.filter(name=REQUEST_EDITORS_GROUP).exists():
        raise PermissionDenied("Support request editor access is required.")
    form = LocationActionForm(request.POST)
    url = detail_location_url(request_id)
    if not form.is_valid():
        return render_detail(
            request, request_id, location_form=form, location_status=400
        )

    try:
        location, outcome = update_request_location(
            request.user, request_id, form.api_values()
        )
    except APIError as error:
        known = {
            (
                409,
                "request_changed",
            ): "The request changed. Review the current support location before making another decision.",
            (
                409,
                "request_closed",
            ): "This request is closed. Its support location is read-only.",
            (404, "request_not_found"): "Support request not found.",
        }
        if form.cleaned_data["action"] == "retry_lookup":
            known.update(
                {
                    (
                        404,
                        "postcode_not_found",
                    ): "No current position was found. This lookup made no changes.",
                    (
                        503,
                        "geocoding_unavailable",
                    ): "Postcode lookup is temporarily unavailable. This lookup made no changes.",
                    (
                        502,
                        "geocoding_invalid_response",
                    ): "The lookup service returned an unusable position. This lookup made no changes.",
                }
            )
        if error.status == 400 and isinstance(error.fields, dict):
            for name in ("town_city", "area", "postcode"):
                if name in error.fields:
                    if name == "postcode":
                        wording = (
                            "Enter a full UK postcode."
                            if form.cleaned_data.get(name)
                            else "Use Remove postcode to clear the saved postcode."
                        )
                    else:
                        wording = f"Enter a valid {form.fields[name].label.lower()} (up to 100 characters)."
                    form.add_error(name, wording)
            if form.errors:
                return render_detail(
                    request, request_id, location_form=form, location_status=400
                )
        if (error.status, error.code) in known:
            message = known[error.status, error.code]
            if error.code != "request_not_found":
                form.add_error(None, message)
                return render_detail(
                    request,
                    request_id,
                    location_form=form,
                    location_status=error.status,
                    location_review=error.status == 409,
                )
        elif error.status in (400, 401, 403):
            message = "The API rejected this location change. Review the request and your permissions."
        else:
            message = "The location change could not be confirmed. Check the saved location before trying again."
        status = (
            error.status if error.status in (400, 401, 403, 404, 409, 502, 503) else 502
        )
        return render(
            request,
            "config/request_location_error.html",
            {
                "location_messages": [message],
                "detail_url": url,
                "can_view_requests": True,
            },
            status=status,
        )

    changed = (
        location["request_updated_at"]
        != form.cleaned_data["expected_request_updated_at"]
    )
    if not changed:
        messages.info(request, "No changes to support location.")
    elif form.cleaned_data["action"] == "remove":
        messages.success(request, "Postcode and approximate position removed.")
    elif outcome in (None, "resolved"):
        messages.success(request, "Support location saved.")
    if outcome:
        report_lookup_outcome(request, outcome)
    return redirect(url)
