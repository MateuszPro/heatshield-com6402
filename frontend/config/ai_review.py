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
from .api_tokens import EDITORS_GROUP, REQUEST_EDITORS_GROUP
from .forms import (
    CATEGORIES, PRIORITIES, SuggestionApprovalForm, SuggestionEditForm,
    SuggestionRejectionForm,
)


SAFETY_LABELS = {
    "medical_advice": "Medical or treatment advice",
    "approval_claim": "Claims the request was already approved or booked",
    "emergency_instruction": "Tells staff to contact emergency services (escalation here is simulated)",
}


# AI failures that Flask reports when generating, before anything is saved.
GENERATION_REFUSED = frozenset({(503, "ai_unavailable"), (502, "ai_invalid_response")})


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
    flags = suggestion["safety_flags"]
    return {
        "data": suggestion,
        "category": dict(CATEGORIES).get(suggestion["category"], "Not assessed"),
        "priority": dict(PRIORITIES).get(suggestion["priority"], "Not assessed"),
        "staff_category": dict(CATEGORIES).get((staff or {}).get("category"), "Not amended"),
        "staff_priority": dict(PRIORITIES).get((staff or {}).get("priority"), "Not amended"),
        "effective_category": dict(CATEGORIES).get(category, "Not assessed"),
        "effective_priority": dict(PRIORITIES).get(priority, "Not assessed"),
        # recorded_ai_output covers saved and live replies of a real model (US13).
        "source": {"recorded_ai_output": "AI model output",
                   "test_fixture": "Team-written test fixture"}[suggestion["source"]],
        "created": parse_datetime(suggestion["created_at"]),
        "reviewed": parse_datetime(suggestion["reviewed_at"]) if suggestion["reviewed_at"] else None,
        "edited": parse_datetime(suggestion["edited_at"]) if suggestion["edited_at"] else None,
        "safety_flags": [{"code": flag, "label": SAFETY_LABELS[flag]} for flag in flags],
        "flagged": bool(flags),
        "has_staff_support_option": bool(staff and staff.get("support_option") is not None),
        "effective_support_option": (
            staff.get("support_option")
            if staff and staff.get("support_option") is not None
            else suggestion["support_option"]
        ),
        "request_version": parse_datetime(suggestion["request_updated_at"]),
    }


def suggestion_context(request, record, bookings_available=False, has_active_booking=False):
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
    context["ai_request_active"] = record.get("status") in ("open", "in_progress")
    context["ai_can_generate"] = (
        context["ai_can_edit"]
        and not pending
        and context["ai_request_active"]
        and bool(record.get("description"))
    )
    if not suggestion:
        return context
    context["ai_display"] = _present_suggestion(suggestion)
    context["ai_stale"] = suggestion["request_updated_at"] != record.get("updated_at")
    emergency = record.get("emergency")
    context["ai_emergency_blocked"] = bool(
        emergency and emergency.get("status") == "open"
    )
    context["ai_can_approve"] = (
        context["ai_can_edit"]
        and suggestion["status"] == "pending"
        and context["ai_request_active"]
        and not context["ai_stale"]
        and not context["ai_emergency_blocked"]
    )
    context["ai_can_book_separately"] = (
        suggestion["status"] == "approved"
        and _effective_value(suggestion, "category") == "cooling_space"
        and record.get("category") == "cooling_space"
        and context["ai_request_active"]
        and bookings_available
        and not has_active_booking
        and request.user.groups.filter(name=EDITORS_GROUP).exists()
    )
    if suggestion["status"] != "pending" or not context["ai_can_edit"]:
        return context

    version = suggestion["edited_at"] or ""
    context["ai_edit_form"] = SuggestionEditForm(
        initial={"expected_edited_at": version}
    )
    context["ai_reject_form"] = SuggestionRejectionForm(
        initial={"expected_edited_at": version}
    )
    context["ai_approve_form"] = SuggestionApprovalForm(
        initial={"expected_edited_at": version},
        category=_effective_value(suggestion, "category"),
        priority=_effective_value(suggestion, "priority"),
        flagged=context["ai_display"]["flagged"],
        has_staff_support_option=context["ai_display"]["has_staff_support_option"],
    )
    return context


def _error_message(error):
    if error.code == "suggestion_flagged":
        fields = error.fields or {}
        needs = []
        if "support_option" in fields:
            # The API sends this field when the option is missing and when it
            # copies the AI's flagged text (US10b), so the message covers both.
            needs.append(
                "a staff support option of your own (a copy of the AI's text is not accepted)"
            )
        if "safety_review" in fields:
            needs.append("an explicit category and priority confirmation")
        return (
            "This suggestion has safety flags. Approval requires "
            + " and ".join(needs or ["a completed staff safety review"])
            + "."
        )
    return {
        "centre_full": "The selected cooling centre is full. The suggestion's approval is unchanged.",
        "centre_closed": "The selected cooling centre is closed. The suggestion's approval is unchanged.",
        "centre_not_found": "The selected cooling centre was not found. Refresh availability.",
        "duplicate_active_booking": "This request already has an active booking. Check the request details.",
        "request_not_bookable": "This request is no longer eligible for a booking.",
        "request_not_cooling_space": "This request is not eligible for a cooling-space booking.",
        "request_not_open": "Only open or in-progress requests can be assessed or approved.",
        "request_changed": (
            "The request changed after this suggestion was assessed. Refresh it, "
            "reject the stale suggestion and ask for a new one, or manage it manually."
        ),
        "suggestion_not_ready": "Save an assessed category and priority before approval.",
        "emergency_review_required": (
            "Review and close the open emergency flag before approving this suggestion."
        ),
        "suggestion_changed": (
            "The suggestion changed after you opened it. Refresh it and check the "
            "current values before acting again."
        ),
        "safety_review_mismatch": (
            "The confirmed category and priority do not match the values approval "
            "would apply. Refresh the suggestion and review them again."
        ),
        "active_booking_conflict": "The request has an active booking. Check it before changing the request category.",
        "suggestion_not_found": "The suggestion no longer exists. Refresh the request.",
        "suggestion_not_pending": "This suggestion is no longer pending. Refresh its review status.",
        "request_description_missing": "This request has no description for AI review. Manage it manually.",
        "unauthenticated": "AI review authentication failed. Sign in again or contact an administrator.",
        "forbidden": "Your account is not authorised for this AI review action.",
        "ai_unavailable": "The AI service is unavailable. Continue managing the request manually.",
        "ai_invalid_response": "The AI service returned an invalid response. Continue managing the request manually.",
    }.get(error.code, "The AI review action was rejected. Refresh the suggestion and check the details.")


def _form_errors(form):
    return " ".join(
        message for messages in form.errors.values() for message in messages
    )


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
            if record.get("status") not in ("open", "in_progress"):
                messages.error(request, "Only open or in-progress requests can generate a suggestion.")
                return redirect(_detail_url(request_id))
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

        # The version staff saw is a hidden form value, not the version just
        # fetched here. A never-edited suggestion legitimately submits a blank
        # value, but the field must still be present exactly once so a missing
        # version cannot be mistaken for a null one.
        versions = request.POST.getlist("expected_edited_at")
        if len(versions) != 1:
            messages.error(
                request,
                "Refresh the suggestion and submit exactly one version before acting.",
            )
            return redirect(_detail_url(request_id, suggestion_id))
        expected = versions[0] or None

        suggestion = fetch_suggestion(request.user, request_id, suggestion_id)
        if suggestion["status"] != "pending":
            messages.error(request, "This suggestion is no longer pending. Review its current status.")
            return redirect(_detail_url(request_id, suggestion_id))

        if suggestion["edited_at"] != expected:
            messages.error(
                request,
                "The suggestion changed after you opened it. Refresh it and check "
                "the current values before acting again.",
            )
            return redirect(_detail_url(request_id, suggestion_id))

        if action == "edit":
            form = SuggestionEditForm(request.POST)
            if not form.is_valid():
                messages.error(request, _form_errors(form))
                return redirect(_detail_url(request_id, suggestion_id))
            values = {
                **form.cleaned_data["changes"],
                "expected_edited_at": expected,
            }
            edit_suggestion(request.user, request_id, suggestion_id, values)
            messages.success(request, "Suggestion edits saved. Staff approval is still required.")
        elif action == "reject":
            form = SuggestionRejectionForm(request.POST)
            if not form.is_valid():
                messages.error(request, _form_errors(form))
                return redirect(_detail_url(request_id, suggestion_id))
            values = {
                "reason": form.cleaned_data["reason"],
                "expected_edited_at": expected,
            }
            decide_suggestion(request.user, request_id, suggestion_id, action, values)
            messages.success(request, "Suggestion rejected. The request was not changed by this decision.")
        else:
            if "centre_id" in request.POST:
                messages.error(request, "Approval does not create a booking. Approve first, then book separately.")
                return redirect(_detail_url(request_id, suggestion_id))
            emergency = record.get("emergency")
            if emergency and emergency.get("status") == "open":
                messages.error(
                    request,
                    "Review and close the open emergency flag before approving this suggestion.",
                )
                return redirect(_detail_url(request_id, suggestion_id))
            if record.get("status") not in ("open", "in_progress"):
                messages.error(request, "Only open or in-progress requests can be approved.")
                return redirect(_detail_url(request_id, suggestion_id))
            if suggestion["request_updated_at"] != record["updated_at"]:
                messages.error(
                    request,
                    "This suggestion was assessed against an older version of the "
                    "request. Refresh it, reject the stale suggestion and ask for a "
                    "new one, or manage the request manually.",
                )
                return redirect(_detail_url(request_id, suggestion_id))
            display = _present_suggestion(suggestion)
            form = SuggestionApprovalForm(
                request.POST,
                category=_effective_value(suggestion, "category"),
                priority=_effective_value(suggestion, "priority"),
                flagged=display["flagged"],
                has_staff_support_option=display["has_staff_support_option"],
            )
            if not form.is_valid():
                messages.error(request, _form_errors(form))
                return redirect(_detail_url(request_id, suggestion_id))
            values = {
                "expected_edited_at": expected,
                "safety_review": form.cleaned_data["safety_review"],
            }
            decide_suggestion(request.user, request_id, suggestion_id, action, values)
            messages.success(request, "Suggestion approved. Booking, if needed, is a separate staff action.")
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
        elif action == "generate" and (error.status, error.code) in GENERATION_REFUSED:
            # Flask returns these before saving anything, so the outcome is
            # known: nothing was created and staff continue manually (US10a).
            messages.error(request, _error_message(error))
        elif isinstance(error, APIUnavailable) or error.status >= 500 or 300 <= error.status < 400:
            _remember_uncertain(request, request_id, suggestion_id)
            messages.warning(request, "The AI action could not be confirmed and may have completed. The latest state must be retrieved before another attempt; check it carefully.")
        else:
            messages.error(request, _error_message(error))
    return redirect(_detail_url(request_id, suggestion_id))
