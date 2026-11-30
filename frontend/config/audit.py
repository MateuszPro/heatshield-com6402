"""Server-rendered audit navigation, filters and comparisons."""

from backend.audit_query import (
    DEFAULT_PAGE_SIZE,
    ENTITY_TYPES,
    MAX_PAGE,
    MAX_QUERY_BYTES,
    parse_audit_query,
)
from backend.audit_values import AUDIT_ACTIONS
from backend.validation import parse_canonical_id
from django import forms
from django.contrib.admin.views.decorators import staff_member_required
from django.core.exceptions import PermissionDenied, TooManyFieldsSent
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_safe

from .api import APIError
from .api_tokens import request_staff_permissions
from .audit_api import fetch_audit_event, fetch_audit_events


def _label(value):
    if value is None:
        return "Unavailable"
    return (
        value.replace("_", " ").capitalize().replace("Ai ", "AI ").replace(" id", " ID")
    )


def _action_label(action):
    if action is None:
        return "Unavailable"
    entity, _ = AUDIT_ACTIONS[action]
    if action == "duplicate.reviewed":
        return "Duplicate review recorded"
    return f"{_label(entity)} {action.split('.')[1].replace('_', ' ')}"


class AuditFilters(forms.Form):
    """Display canonical selections accepted by the shared API query parser."""

    action = forms.ChoiceField(
        label="Action",
        choices=[("", "All actions")]
        + [(key, _action_label(key)) for key in sorted(AUDIT_ACTIONS)],
    )
    entity_type = forms.ChoiceField(
        label="Entity",
        choices=[("", "All entities")]
        + [(key, _label(key)) for key in sorted(ENTITY_TYPES)],
    )
    entity_id = forms.CharField(
        label="Record ID",
        widget=forms.TextInput(attrs={"inputmode": "numeric", "maxlength": 19}),
    )
    staff_user_id = forms.CharField(
        label="Staff ID",
        widget=forms.TextInput(attrs={"inputmode": "numeric", "maxlength": 19}),
    )
    start_date = forms.DateField(
        label="Start date (UTC)", widget=forms.DateInput(attrs={"type": "date"})
    )
    end_date = forms.DateField(
        label="End date (UTC)", widget=forms.DateInput(attrs={"type": "date"})
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.required = False
            field.widget.attrs["class"] = (
                "form-select"
                if isinstance(field.widget, forms.Select)
                else "form-control"
            )


def _timestamp(value):
    if value is None:
        return "Unavailable"
    date, time = value[:-1].split("T")
    return f"{date} {time.rstrip('0').rstrip('.')} UTC"


def _describe(event):
    return {
        "id": event["id"],
        "action": _action_label(event["action"]),
        "entity": _label(event["entity_type"]),
        "record_id": event["entity_id"],
        "staff_id": event["staff_user_id"],
        "timestamp": _timestamp(event["created_at"]),
    }


def _value(field, value):
    if field == "changed_fields":
        return ", ".join(_label(item) for item in value)
    if value is None:
        return "Unset"
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if field == "deleted_at":
        return _timestamp(value)
    if isinstance(value, str) and field != "opening_hours":
        return _label(value)
    return value


def _comparison(event):
    before, after = (event[side]["fields"] for side in ("before", "after"))
    for field in sorted(before.keys() | after.keys()):
        comparison = "Comparison unavailable"
        if field in before and field in after:
            comparison = "Unchanged" if before[field] == after[field] else "Changed"
        yield {
            "label": "Private fields changed (names only)"
            if field == "changed_fields"
            else _label(field),
            "before": _value(field, before[field])
            if field in before
            else "Unavailable",
            "after": _value(field, after[field]) if field in after else "Unavailable",
            "comparison": comparison,
        }


def _page_context(request):
    if "audit:read" not in request_staff_permissions(request):
        raise PermissionDenied("Audit access has not been granted.")
    # ASGI supplies raw bytes. WSGI maps each incoming byte to one Latin-1 character.
    raw_query = getattr(request, "scope", {}).get(
        "query_string", request.META.get("QUERY_STRING", "")
    )
    if len(raw_query) > MAX_QUERY_BYTES:
        raise ValueError("Audit parameters exceed the supported length.")
    try:
        params = parse_audit_query(dict(request.GET.lists()))
    except TooManyFieldsSent:
        raise ValueError("Too many audit parameters.") from None
    # Only validated, non-default options travel in navigation links.
    query = params.copy()
    if query["page"] == 1:
        del query["page"]
    if query["page_size"] == DEFAULT_PAGE_SIZE:
        del query["page_size"]
    return params, {
        "query": query,
        "back_url": reverse("audit-list", query=query),
        "form": AuditFilters(initial=params),
    }


def _error(request, template, context, error, *, detail=False):
    status, message = {
        400: (400, "Check the audit filters and try again."),
        401: (401, "Staff authentication failed. Sign in again."),
        403: (403, "Audit access was denied. Check your audit group membership."),
        503: (503, "Audit history is temporarily unavailable. Refresh to try again."),
    }.get(
        error.status,
        (502, "Audit history could not be verified. Refresh to try again."),
    )
    if detail and error.status == 404:
        status, message = 404, "Audit event not found."
    return render(request, template, {**context, "error": message}, status=status)


@staff_member_required(login_url="login", redirect_field_name=None)
@require_safe
def audit_list(request):
    template = "config/audit_list.html"
    try:
        params, context = _page_context(request)
    except ValueError as error:
        return render(
            request, template, {"form": AuditFilters(), "error": str(error)}, status=400
        )
    try:
        payload = fetch_audit_events(request.user, params)
    except APIError as error:
        return _error(request, template, context, error)
    page, size, total = (
        payload["pagination"][key] for key in ("page", "page_size", "total")
    )
    events = [
        {
            **_describe(event),
            "url": reverse("audit-detail", args=[event["id"]], query=context["query"])
            if event["id"] is not None
            else None,
        }
        for event in payload["events"]
    ]
    pages = (total + size - 1) // size
    context.update(
        events=events,
        page=page,
        pages=pages,
        total=total,
        first=(page - 1) * size + 1,
        last=(page - 1) * size + len(events),
    )
    if page > 1 and pages:
        context["previous_url"] = reverse(
            "audit-list", query={**context["query"], "page": min(page - 1, pages)}
        )
    if page < min(pages, MAX_PAGE):
        context["next_url"] = reverse(
            "audit-list", query={**context["query"], "page": page + 1}
        )
    return render(request, template, context)


@staff_member_required(login_url="login", redirect_field_name=None)
@require_safe
def audit_detail(request, event_id):
    template = "config/audit_detail.html"
    try:
        _, context = _page_context(request)
    except ValueError as error:
        return render(request, template, {"error": str(error)}, status=400)
    number = parse_canonical_id(event_id)
    if number is None:
        return render(
            request,
            template,
            {**context, "error": "Audit event not found."},
            status=404,
        )
    try:
        event = fetch_audit_event(request.user, number)
    except APIError as error:
        return _error(request, template, context, error, detail=True)
    context.update(
        event=_describe(event),
        rows=list(_comparison(event)),
        states_complete=event["states_complete"],
        before_status=event["before"]["status"],
        after_status=event["after"]["status"],
    )
    return render(request, template, context)
