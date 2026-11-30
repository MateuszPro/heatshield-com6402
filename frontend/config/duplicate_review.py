"""Display Flask's duplicate candidates on request details and record staff decisions."""

from backend.validation import is_valid_id, parse_canonical_id
from django import forms
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.http import Http404
from django.shortcuts import redirect
from django.urls import reverse
from django.views.decorators.http import require_POST

from .api import APIError, RequestNotFound
from .api_tokens import request_staff_permissions
from .duplicate_review_api import (
    fetch_duplicate_candidate,
    fetch_duplicate_candidates,
    fetch_duplicate_reviews,
    submit_duplicate_review,
    valid_review_version,
)
from .forms import CATEGORIES, STATUSES


class DuplicateReviewForm(forms.Form):
    candidate_request_id = forms.CharField(strip=False, max_length=19)
    decision = forms.ChoiceField(
        choices=(("accepted", "Accept Match"), ("rejected", "Reject Match"))
    )
    expected_request_updated_at = forms.CharField(strip=False)
    expected_candidate_updated_at = forms.CharField(strip=False)
    confirm = forms.ChoiceField(choices=(("on", "Confirm"),))

    def clean_candidate_request_id(self):
        candidate_id = parse_canonical_id(self.cleaned_data["candidate_request_id"])
        if candidate_id is None:
            raise forms.ValidationError("Select a valid candidate.")
        return candidate_id

    def clean(self):
        values = super().clean()
        allowed = {*self.fields, "csrfmiddlewaretoken"}
        if (
            self.files
            or set(self.data) - allowed
            or any(len(self.data.getlist(key)) != 1 for key in self.data)
        ):
            raise forms.ValidationError("Unexpected or repeated review fields.")
        for key in ("expected_request_updated_at", "expected_candidate_updated_at"):
            if key in values and not valid_review_version(values[key]):
                self.add_error(key, "Refresh to get the request version.")
        return values

    def api_values(self):
        return {key: self.cleaned_data[key] for key in self.fields if key != "confirm"}


_CHANGED = "This request changed while its duplicate information was loading. Refresh and review it again."
_MISSING = "A request is no longer available. Refresh the request details."


def _check_source_access(error):
    # A later read can revoke the initial detail snapshot's visibility.
    if error.status == 404 and error.code == "request_not_found":
        raise RequestNotFound() from error
    if error.status in (401, 403):
        raise APIError(
            "request_access_denied",
            "Access to this support request was denied.",
            error.status,
        ) from error


def _candidate_context(request, record, display_timestamp):
    snapshot = fetch_duplicate_candidates(request.user, record["id"])
    if snapshot["request_updated_at"] != record["updated_at"]:
        return {"duplicate_refresh": _CHANGED}
    # Each candidate needs one authorised detail read. Bound this fan-out per page.
    page = Paginator(snapshot["candidates"], 10).get_page(
        request.GET.get("duplicate_page", 1)
    )
    candidates = []
    unavailable = False
    for reference in page:
        try:
            detail = fetch_duplicate_candidate(request.user, reference["id"])
        except APIError as error:
            unavailable = True
            if error.status >= 500:
                break
            continue
        created = display_timestamp(detail["created_at"])
        if detail["updated_at"] != reference["updated_at"] or created is None:
            unavailable = True
            continue
        candidates.append(
            {
                "id": reference["id"],
                "updated_at": reference["updated_at"],
                "town_city": detail["town_city"],
                "category_label": dict(CATEGORIES)[detail["category"]],
                "status_label": dict(STATUSES)[detail["status"]],
                "status": detail["status"],
                "created": created,
            }
        )
    return {
        "duplicate_candidates": candidates,
        "duplicate_page": page,
        "duplicates_unavailable": unavailable,
    }


def duplicate_context(request, record, display_timestamp):
    if request.method != "GET":
        return {
            "duplicate_refresh": "Refresh the request details to review possible duplicates."
        }
    try:
        context = _candidate_context(request, record, display_timestamp)
    except APIError as error:
        _check_source_access(error)
        context = {
            "duplicate_candidates_error": "Possible duplicates could not be loaded. Refresh to try again."
        }

    if "duplicate_refresh" in context:
        return context
    try:
        history = fetch_duplicate_reviews(request.user, record["id"])
    except APIError as error:
        _check_source_access(error)
        return {
            "duplicate_refresh": "Duplicate review history is unavailable. Refresh before reviewing a match."
        }
    if history["request_updated_at"] != record["updated_at"]:
        return {"duplicate_refresh": _CHANGED}

    reviews = []
    reviewed_ids = set()
    for row in history["reviews"]:
        other = (
            row["request_id_high"]
            if row["request_id_low"] == record["id"]
            else row["request_id_low"]
        )
        reviews.append(
            {
                "other": other,
                "decision": row["decision"],
                "staff": row["staff_user_id"],
                "timestamp": row["created_at"],
                "created": display_timestamp(row["created_at"]),
                "current": row["is_current"],
            }
        )
        if row["is_current"]:
            reviewed_ids.add(other)
    # A colleague may have recorded a decision between the two Flask snapshots.
    context["duplicate_candidates"] = [
        item
        for item in context.get("duplicate_candidates", [])
        if item["id"] not in reviewed_ids
    ]
    context["duplicate_reviews"] = reviews
    return context


@staff_member_required(login_url="login")
@require_POST
def duplicate_review_action(request, request_id):
    if "requests:write" not in request_staff_permissions(request):
        raise PermissionDenied("Support request editor access is required.")
    if not is_valid_id(request_id):
        raise Http404

    destination = reverse(
        "request-detail", args=[request_id], fragment="duplicate-requests"
    )
    form = DuplicateReviewForm(request.POST, request.FILES)
    if (
        not form.is_valid()
        or form.cleaned_data["candidate_request_id"] == request_id
        or request.GET
    ):
        if "confirm" in form.errors:
            messages.error(
                request, "Confirm your decision before accepting or rejecting a match."
            )
        else:
            messages.error(
                request,
                "The submitted review was invalid. Refresh and check both requests.",
            )
        return redirect(destination)

    try:
        created = submit_duplicate_review(request.user, request_id, form.api_values())
    except APIError as error:
        conflicts = {
            "stale_review": "A request changed. Review the refreshed details before deciding again.",
            "duplicate_review_conflict": "A different decision was already recorded. Check the review history.",
            "not_duplicate_candidate": "These requests are no longer a possible match. Check the refreshed details.",
        }
        if error.status == 409 and error.code in conflicts:
            messages.warning(request, conflicts[error.code])
        elif error.status in (401, 403):
            messages.error(request, "You are not authorised to record this decision.")
        elif error.status == 404:
            messages.warning(request, _MISSING)
        elif error.status >= 500 or error.status == 408 or 300 <= error.status < 400:
            messages.warning(
                request,
                "The decision may have been recorded. Check the latest review history before trying again.",
            )
        else:
            messages.error(
                request, "The decision was rejected. Refresh and check both requests."
            )
    else:
        if created:
            messages.success(request, f"Match {form.cleaned_data['decision']}.")
        else:
            messages.info(request, "This decision was already recorded.")
    return redirect(destination)
