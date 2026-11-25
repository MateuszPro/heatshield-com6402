from django.conf import settings
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.dateparse import parse_datetime
from django.views.decorators.http import require_POST

from .ai_review_api import (
    WriteConfirmationError, decide_suggestion, edit_suggestion, fetch_pending_suggestion,
    fetch_suggestion, fetch_suggestions, generate_suggestion,
)
from .api import APIError, APIUnavailable, fetch_request
from .api_tokens import EDITORS_GROUP, REQUEST_EDITORS_GROUP, REQUEST_VIEWERS_GROUP
from .flask_client import FlaskAPIError, get_cooling_centres
from .forms import (
    CATEGORIES, PRIORITIES, SuggestionApprovalForm, SuggestionEditForm,
    SuggestionRejectionForm,
)


def _detail_url(request_id, suggestion_id=None):
    url = reverse("request-detail", args=[request_id])
    return f"{url}?suggestion={suggestion_id}" if suggestion_id else url


def _remember_uncertain(request, request_id, suggestion_id):
    pending = request.session.get("ai_uncertain", {})
    pending[str(request_id)] = suggestion_id
    request.session["ai_uncertain"] = pending


def _clear_uncertain(request, request_id):
    pending = request.session.get("ai_uncertain", {})
    pending.pop(str(request_id), None)
    request.session["ai_uncertain"] = pending


def _positive_id(value):
    if not isinstance(value, str) or not value.isascii() or not value.isdigit() or len(value) > 18:
        return None
    result = int(value)
    return result if result > 0 else None


def _effective_value(suggestion, field):
    staff = suggestion["staff_values"] or {}
    return staff[field] if staff.get(field) is not None else suggestion[field]


def _present_suggestion(suggestion):
    staff = suggestion["staff_values"]
    category = _effective_value(suggestion, "category")
    priority = _effective_value(suggestion, "priority")
    return {
        "data": suggestion,
        "category": dict(CATEGORIES).get(suggestion["category"], "Not assessed"),
        "priority": dict(PRIORITIES).get(suggestion["priority"], "Not assessed"),
        "staff_category": dict(CATEGORIES).get((staff or {}).get("category"), "Not amended"),
        "staff_priority": dict(PRIORITIES).get((staff or {}).get("priority"), "Not amended"),
        "effective_category": dict(CATEGORIES).get(category, "Not assessed"),
        "effective_priority": dict(PRIORITIES).get(priority, "Not assessed"),
        "source": {"recorded_ai_output": "Recorded AI output",
                   "test_fixture": "Team-written test fixture"}[suggestion["source"]],
        "created": parse_datetime(suggestion["created_at"]),
        "reviewed": parse_datetime(suggestion["reviewed_at"]) if suggestion["reviewed_at"] else None,
        "edited": parse_datetime(suggestion["edited_at"]) if suggestion["edited_at"] else None,
    }


def suggestion_context(request, record):
    context = {"ai_enabled": settings.HEATSHIELD_AI_REVIEW_ENABLED}
    if not context["ai_enabled"]:
        return context

    request_id = record["id"]
    uncertain = request.session.get("ai_uncertain", {})
    locked = str(request_id) in uncertain
    selected = request.GET.get("suggestion")
    if selected and _positive_id(selected) is None:
        context["ai_error"] = "Invalid suggestion identifier."
        return context

    try:
        history = fetch_suggestions(request.user, request_id)
        pending = next((item for item in history if item["status"] == "pending"), None)
        suggestion_id = _positive_id(selected) if selected else None
        if locked and uncertain[str(request_id)] is not None:
            suggestion_id = uncertain[str(request_id)]
        suggestion = (
            fetch_suggestion(request.user, request_id, suggestion_id)
            if suggestion_id else pending
        )
    except APIError:
        context["ai_error"] = (
            "AI review information is unavailable. Manage this request manually; "
            "refresh before attempting an AI action."
        )
        return context

    if locked:
        _clear_uncertain(request, request_id)
        context["ai_refreshed"] = True
    context["ai_suggestion"] = suggestion
    context["ai_pending"] = pending
    context["ai_history"] = [_present_suggestion(item) for item in history]
    context["ai_can_edit"] = request.user.groups.filter(name=REQUEST_EDITORS_GROUP).exists()
    if not suggestion:
        return context
    context["ai_display"] = _present_suggestion(suggestion)
    if suggestion["status"] != "pending" or not context["ai_can_edit"]:
        return context

    context["ai_edit_form"] = SuggestionEditForm(initial={
        "category": _effective_value(suggestion, "category"),
        "priority": _effective_value(suggestion, "priority"),
        "support_option": _effective_value(suggestion, "support_option"),
    })
    context["ai_reject_form"] = SuggestionRejectionForm()
    can_book = request.user.groups.filter(name=EDITORS_GROUP).exists()
    centres = []
    if can_book and _effective_value(suggestion, "category") == "cooling_space":
        try:
            centres = [
                centre for centre in get_cooling_centres(request.user)
                if centre["is_open"] and centre["available_places"] > 0
            ]
        except FlaskAPIError:
            context["ai_centres_error"] = "Centre availability is unavailable; approve without a booking or manage bookings manually."
    context["ai_can_book"] = can_book and _effective_value(suggestion, "category") == "cooling_space"
    context["ai_approve_form"] = SuggestionApprovalForm(centres=centres)
    return context


def _error_message(error):
    return {
        "centre_full": "The selected cooling centre is full. The suggestion remains pending; refresh availability.",
        "centre_closed": "The selected cooling centre is closed. The suggestion remains pending; refresh availability.",
        "centre_not_found": "The selected cooling centre was not found. Refresh availability.",
        "duplicate_active_booking": "This request already has an active booking. Check the request details.",
        "request_not_bookable": "This request is no longer eligible for a booking.",
        "request_not_cooling_space": "This request is not eligible for a cooling-space booking.",
        "suggestion_not_found": "The suggestion no longer exists. Refresh the request.",
        "suggestion_not_pending": "This suggestion is no longer pending. Refresh its review status.",
        "request_description_missing": "This request has no description for AI review. Manage it manually.",
        "unauthenticated": "AI review authentication failed. Sign in again or contact an administrator.",
        "forbidden": "Your account is not authorised for this AI review action.",
        "ai_unavailable": "The AI service is unavailable. Continue managing the request manually.",
        "ai_invalid_response": "The AI service returned an invalid response. Continue managing the request manually.",
    }.get(error.code, "The AI review action was rejected. Refresh the suggestion and check the details.")


@staff_member_required(login_url="login")
@require_POST
def suggestion_action(request, request_id):
    if not request.user.groups.filter(name=REQUEST_EDITORS_GROUP).exists():
        raise PermissionDenied("Support request editor access is required.")
    if not settings.HEATSHIELD_AI_REVIEW_ENABLED:
        raise PermissionDenied("AI review is not enabled.")
    if str(request_id) in request.session.get("ai_uncertain", {}):
        messages.warning(request, "Refresh the authoritative AI review state before another action.")
        return redirect(_detail_url(request_id))

    action = request.POST.get("action")
    suggestion_id = None
    try:
        record = fetch_request(request.user, request_id)
        if action == "generate":
            if not record.get("description"):
                messages.error(request, "A request description is required before generating a suggestion.")
                return redirect(_detail_url(request_id))
            existing = fetch_pending_suggestion(request.user, request_id)
            if existing:
                messages.info(request, "A suggestion is already awaiting review.")
                return redirect(_detail_url(request_id, existing["id"]))
            suggestion = generate_suggestion(request.user, request_id)
            messages.success(request, "Suggestion generated and awaiting staff review.")
            return redirect(_detail_url(request_id, suggestion["id"]))

        suggestion_id = _positive_id(request.POST.get("suggestion_id", ""))
        if action not in ("edit", "approve", "reject") or suggestion_id is None:
            messages.error(request, "Choose a valid AI review action and suggestion.")
            return redirect(_detail_url(request_id))
        suggestion = fetch_suggestion(request.user, request_id, suggestion_id)
        if suggestion["status"] != "pending":
            messages.error(request, "This suggestion is no longer pending. Review its current status.")
            return redirect(_detail_url(request_id, suggestion_id))

        if action == "edit":
            form = SuggestionEditForm(request.POST)
            if not form.is_valid():
                messages.error(request, "Choose a category and priority and enter a support option of at most 200 characters.")
                return redirect(_detail_url(request_id, suggestion_id))
            edit_suggestion(request.user, request_id, suggestion_id, form.cleaned_data)
            messages.success(request, "Suggestion edits saved. Staff approval is still required.")
        elif action == "reject":
            form = SuggestionRejectionForm(request.POST)
            if not form.is_valid():
                messages.error(request, "Enter a rejection reason between 1 and 500 characters.")
                return redirect(_detail_url(request_id, suggestion_id))
            decide_suggestion(request.user, request_id, suggestion_id, action, form.cleaned_data)
            messages.success(request, "Suggestion rejected. The request was not changed by this decision.")
        else:
            form = SuggestionApprovalForm(request.POST, centres=[])
            if not form.is_valid():
                messages.error(request, "Confirm approval and choose a valid cooling centre if needed.")
                return redirect(_detail_url(request_id, suggestion_id))
            if _effective_value(suggestion, "category") is None or _effective_value(suggestion, "priority") is None:
                messages.error(request, "Save an assessed category and priority before approval.")
                return redirect(_detail_url(request_id, suggestion_id))
            centre_id = form.cleaned_data["centre_id"]
            values = {}
            if centre_id:
                if not request.user.groups.filter(name=EDITORS_GROUP).exists():
                    raise PermissionDenied("Booking editor access is required.")
                if _effective_value(suggestion, "category") != "cooling_space":
                    messages.error(request, "A cooling-centre booking requires a cooling-space suggestion.")
                    return redirect(_detail_url(request_id, suggestion_id))
                try:
                    centres = get_cooling_centres(request.user)
                except FlaskAPIError:
                    messages.error(request, "Centre availability is unavailable. Verify it before booking.")
                    return redirect(_detail_url(request_id, suggestion_id))
                if not any(c["id"] == centre_id and c["is_open"] and c["available_places"] > 0 for c in centres):
                    messages.error(request, "The selected centre may be full, closed or unavailable. Refresh availability.")
                    return redirect(_detail_url(request_id, suggestion_id))
                values["centre_id"] = centre_id
            decide_suggestion(request.user, request_id, suggestion_id, action, values)
            messages.success(request, "Suggestion approved. Check the refreshed request and booking details.")
    except APIError as error:
        if isinstance(error, WriteConfirmationError):
            _remember_uncertain(request, request_id, suggestion_id)
            messages.warning(
                request,
                "The API accepted the AI action, but the updated state could not be confirmed. "
                "Refresh and verify the suggestion, request and booking status before another action.",
            )
        elif action == "generate" and error.code == "suggestion_already_pending":
            try:
                pending = fetch_pending_suggestion(request.user, request_id)
                if pending:
                    existing = fetch_suggestion(request.user, request_id, pending["id"])
                    messages.info(request, "A suggestion is already awaiting review.")
                    return redirect(_detail_url(request_id, existing["id"]))
            except APIError:
                pass
            messages.error(request, "A suggestion is already pending but could not be retrieved. Refresh before trying again.")
        elif isinstance(error, APIUnavailable) or error.status >= 500 or 300 <= error.status < 400:
            _remember_uncertain(request, request_id, suggestion_id)
            messages.warning(request, "The AI action could not be confirmed and may have completed. The latest state must be retrieved before another attempt; check it carefully.")
        else:
            messages.error(request, _error_message(error))
    return redirect(_detail_url(request_id, suggestion_id))
