# Django edit and soft-delete flows for support requests.
# Flask validates permissions, versions and business rules; these views only
# collect staff input and present safe outcomes.

from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from .api import (
    APIError,
    RequestNotFound,
    delete_request,
    fetch_request,
    update_request,
)
from .api_tokens import REQUEST_EDITORS_GROUP
from .display import status_for_api_error, uk_timestamp
from .forms import CATEGORIES, STATUSES, RequestEditForm

EDIT_ERRORS = {
    "active_booking_conflict": (
        "This request has an active booking. Cancel its booking before changing "
        "the category."
    ),
    "emergency_review_required": (
        "This request has an open emergency flag. Review and close it before "
        "making this change."
    ),
    "request_closed": (
        "This request is closed and its details can no longer be changed."
    ),
}
DELETE_ERRORS = {
    "active_booking_conflict": (
        "This request has an active booking. Cancel the booking before deleting "
        "the request."
    ),
    "emergency_review_required": (
        "This request has an open emergency flag. Review and close it before "
        "deleting the request."
    ),
}
CONFLICT_MESSAGE = (
    "This request changed since you opened it. Nothing was saved. Review the "
    "latest information below, then submit again if your changes are still needed."
)
DELETE_CONFLICT_MESSAGE = (
    "This request changed since you opened it. Nothing was deleted. Review the "
    "latest information below, then confirm again if it should still be deleted."
)
UNCONFIRMED_WRITE = (
    "The outcome could not be confirmed. The request page is refreshing; check "
    "the current information before trying again."
)


def _require_editor(user):
    if not user.groups.filter(name=REQUEST_EDITORS_GROUP).exists():
        raise PermissionDenied("Support request editor access has not been granted.")


def _decorate(record):
    record["category_label"] = dict(CATEGORIES).get(
        record["category"], record["category"]
    )
    record["status_label"] = dict(STATUSES).get(record["status"], record["status"])
    record["updated_display"] = uk_timestamp(record["updated_at"])
    return record


def _initial(record):
    return {
        "resident_name": record["resident_name"],
        "phone_number": record["phone_number"],
        "description": record["description"] or "",
        "category": record["category"],
        "priority": record["priority"],
        "expected_request_updated_at": record["updated_at"],
    }


def _render_edit(
    request, request_id, form, *, error=None, status=200, latest=None, conflict=False
):
    return render(
        request,
        "config/request_edit.html",
        {
            "request_id": request_id,
            "form": form,
            "error": error,
            "conflict": conflict,
            "latest": _decorate(latest) if latest else None,
            "conflict_message": CONFLICT_MESSAGE,
        },
        status=status,
    )


def _render_delete(
    request, request_id, record, *, error=None, status=200, conflict=False
):
    return render(
        request,
        "config/request_delete.html",
        {
            "request_id": request_id,
            "record": _decorate(record) if record else None,
            "error": error,
            "conflict": conflict,
            "conflict_message": DELETE_CONFLICT_MESSAGE,
        },
        status=status,
    )


@staff_member_required(login_url="login")
@never_cache
@require_http_methods(["GET", "POST"])
def request_edit(request, request_id):
    _require_editor(request.user)

    if request.method == "GET":
        try:
            record = fetch_request(request.user, request_id)
        except RequestNotFound:
            return _render_edit(
                request,
                request_id,
                RequestEditForm(),
                error="Support request not found.",
                status=404,
            )
        except APIError as error:
            return _render_edit(
                request,
                request_id,
                RequestEditForm(),
                error="Support request details are temporarily unavailable.",
                status=status_for_api_error(error),
            )
        return _render_edit(
            request, request_id, RequestEditForm(initial=_initial(record))
        )

    # Validate before any API call so an invalid form cannot cause a write.
    form = RequestEditForm(request.POST)
    if not form.is_valid():
        return _render_edit(
            request,
            request_id,
            form,
            error="Check the highlighted fields.",
            status=400,
        )

    try:
        saved = update_request(
            request.user,
            request_id,
            form.api_values(),
            form.cleaned_data["expected_request_updated_at"],
        )
    except APIError as error:
        return _edit_failure(request, request_id, form, error)

    if saved["updated_at"] == form.cleaned_data["expected_request_updated_at"]:
        messages.info(request, "No changes were made to the support request.")
    else:
        messages.success(request, f"Support request #{request_id} updated.")
    return redirect("request-detail", request_id=request_id)


def _edit_failure(request, request_id, form, error):
    if error.status == 404:
        return _render_edit(
            request,
            request_id,
            form,
            error="Support request not found.",
            status=404,
        )
    if error.code == "request_changed":
        try:
            latest = fetch_request(request.user, request_id)
        except (RequestNotFound, APIError):
            messages.warning(request, UNCONFIRMED_WRITE)
            return redirect("request-detail", request_id=request_id)
        data = request.POST.copy()
        # Show the reviewed record again, but keep the staff member's values.
        data["expected_request_updated_at"] = latest["updated_at"]
        return _render_edit(
            request,
            request_id,
            RequestEditForm(data),
            status=409,
            latest=latest,
            conflict=True,
        )
    if error.status >= 500 or error.code == "invalid_api_response":
        messages.warning(request, UNCONFIRMED_WRITE)
        return redirect("request-detail", request_id=request_id)
    if error.status in (401, 403):
        raise PermissionDenied("Support request editor access has not been granted.")

    fields = error.fields if isinstance(error.fields, dict) else {}
    for name, message in fields.items():
        if name in form.fields and isinstance(message, str) and message.strip():
            form.add_error(name, message)
    if not form.errors:
        form.add_error(
            None,
            EDIT_ERRORS.get(
                error.code,
                "The request could not be updated. Nothing was saved; review the "
                "values and try again.",
            ),
        )
    return _render_edit(
        request,
        request_id,
        form,
        error="Check the highlighted fields.",
        status=error.status if error.status in (400, 409) else 502,
    )


@staff_member_required(login_url="login")
@never_cache
@require_http_methods(["GET", "POST"])
def request_delete(request, request_id):
    _require_editor(request.user)

    if request.method == "GET":
        try:
            record = fetch_request(request.user, request_id)
        except RequestNotFound:
            return _render_delete(
                request,
                request_id,
                None,
                error="Support request not found.",
                status=404,
            )
        except APIError as error:
            return _render_delete(
                request,
                request_id,
                None,
                error="Support request details are temporarily unavailable.",
                status=status_for_api_error(error),
            )
        return _render_delete(request, request_id, record)

    confirmation = request.POST.getlist("confirm_delete")
    versions = request.POST.getlist("expected_request_updated_at")
    error = None
    if confirmation != ["on"]:
        error = "Confirm that you want to delete this request."
    elif len(versions) != 1 or not versions[0].strip():
        error = (
            "The reviewed request version is missing or invalid. Reload the "
            "request and try again."
        )
    if error:
        try:
            record = fetch_request(request.user, request_id)
        except (RequestNotFound, APIError):
            record = None
        return _render_delete(
            request,
            request_id,
            record,
            error=error,
            status=400,
        )

    try:
        delete_request(request.user, request_id, versions[0])
    except APIError as error:
        return _delete_failure(request, request_id, error)

    messages.success(
        request,
        f"Support request #{request_id} deleted. It is hidden from lists and "
        "totals; audit and booking history are preserved.",
    )
    return redirect("request-list")


def _delete_failure(request, request_id, error):
    if error.status == 404:
        return _render_delete(
            request,
            request_id,
            None,
            error="Support request not found.",
            status=404,
        )
    if error.code == "request_changed":
        try:
            latest = fetch_request(request.user, request_id)
        except (RequestNotFound, APIError):
            messages.warning(request, UNCONFIRMED_WRITE)
            return redirect("request-detail", request_id=request_id)
        return _render_delete(
            request,
            request_id,
            latest,
            status=409,
            conflict=True,
        )
    if error.status >= 500 or error.code == "invalid_api_response":
        messages.warning(request, UNCONFIRMED_WRITE)
        return redirect("request-detail", request_id=request_id)
    if error.status in (401, 403):
        raise PermissionDenied("Support request editor access has not been granted.")
    try:
        record = fetch_request(request.user, request_id)
    except (RequestNotFound, APIError):
        record = None
    return _render_delete(
        request,
        request_id,
        record,
        error=DELETE_ERRORS.get(
            error.code,
            "The request could not be deleted. Nothing was changed; review it "
            "and try again.",
        ),
        status=error.status if error.status in (400, 409) else 502,
    )
