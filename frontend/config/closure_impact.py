"""Render both advisory plans from a single protected Flask response."""

from collections import Counter
from zoneinfo import ZoneInfo

from django.contrib.admin.views.decorators import staff_member_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import render
from django.utils.dateparse import parse_datetime
from django.views.decorators.http import require_GET

from .api import APIError
from .api_tokens import (
    EDITORS_GROUP,
    REQUEST_EDITORS_GROUP,
    REQUEST_VIEWERS_GROUP,
    VIEWERS_GROUP,
)
from .centre_locations import map_configuration
from .closure_impact_api import fetch_closure_impact
from .closure_impact_charts import PRIORITIES, geographical_plot, sankey_layout


PLAN_NAMES = {"ssap_v1": "Optimised", "greedy_v1": "Greedy"}
REASONS = {
    "insufficient_capacity": "Alternative capacity is exhausted.",
    "no_feasible_destination": "No open alternative centre is available.",
    "not_flagged": "This active booking has no reassignment flag.",
    "request_unavailable": "Support request unavailable.",
    "not_cooling_space": "The request is outside the cooling-space category.",
    "request_not_bookable": "The request status prevents a cooling-space booking.",
    "known": "Recommended from this snapshot.",
    "resident_missing": "Resident position unavailable.",
    "destination_missing": "Destination position unavailable.",
    "both_missing": "Resident and destination positions unavailable.",
}
ERROR_MESSAGES = {
    "forbidden": "Booking and support request read access are both required.",
    "unauthenticated": "The staff token could not be verified. Sign in again to recalculate.",
    "centre_not_found": "This cooling centre could not be found.",
    "centre_archived": "Archived centres are outside the operational simulation.",
    "simulation_limit_exceeded": "This centre exceeds the supported simulation size. Review current bookings in the centre workspace.",
    "simulation_busy": "Another simulation is running. Recalculate when it has finished.",
    "simulation_timeout": "The simulation exceeded its time budget. Recalculate when the service is available.",
    "invalid_request": "The simulation request was invalid.",
}


def _percent(part, total):
    return (200 * part + total) // (2 * total) if total else None


def _distance(metres):
    if metres == 0:
        return "Under 0.04 mi"
    # Convert only the public, privacy-rounded metres. An international mile is
    # exactly 1,609,344 mm; two decimals preserve distinct 100 m rounding bins.
    hundredths = (metres * 100_000 + 804_672) // 1_609_344
    return f"≈ {hundredths // 100}.{hundredths % 100:02d} mi"


def _known_total(plan):
    return (
        _distance(plan["approx_known_total_m"])
        if plan["known_count"]
        else "No known distances"
    )


def _known_mean(plan):
    count = plan["known_count"]
    if not count:
        return "Not applicable"
    # Derive a display estimate only from the public total, rounded again to 100 m.
    hundred_metres = (plan["approx_known_total_m"] + 50 * count) // (100 * count)
    return _distance(100 * hundred_metres)


def distance_comparison(optimised, greedy):
    def known_bookings(plan):
        return {
            r["booking_id"] for r in plan["outcomes"] if r["distance_state"] == "known"
        }

    if (
        not optimised["known_count"]
        or optimised["allocated"] != greedy["allocated"]
        or optimised["allocated_by_priority"] != greedy["allocated_by_priority"]
        or known_bookings(optimised) != known_bookings(greedy)
    ):
        return (
            "A distance saving cannot be compared for these known booking populations."
        )
    best, baseline = optimised["approx_known_total_m"], greedy["approx_known_total_m"]
    if best == baseline:
        return "Both plans have the same total at the displayed precision."
    if best < baseline and best > 0:
        percent = _percent(baseline - best, baseline)
        if percent == 0:
            amount = "Less than 1%"
        elif percent == 100:
            amount = "More than 99%"
        else:
            amount = f"Approximately {percent}%"
        return f"{amount} reduction in known distance in the optimised plan, using rounded totals."
    if best < baseline:
        return "The optimised total is lower and is displayed as under 0.04 mi."
    return "The greedy plan has a lower displayed known-distance total."


def _plan_panel(key, plan, data):
    bookings = {booking["booking_id"]: booking for booking in data["bookings"]}
    projections = {p["centre_id"]: p for p in plan["projections"]}
    centres = {}
    for index, destination in enumerate(data["destinations"], 1):
        centre = {**destination, **projections[destination["id"]], "key": f"D{index}"}
        centre["current_percent"] = _percent(centre["active"], centre["capacity"])
        centre["projected_percent"] = _percent(
            centre["projected_active"], centre["capacity"]
        )
        centre["incoming_percent"] = (
            centre["projected_percent"] - centre["current_percent"]
        )
        centres[centre["id"]] = centre
    affected = Counter(b["priority"] or "unavailable" for b in bookings.values())
    flow = Counter()
    rows = []
    for outcome in plan["outcomes"]:
        booking = bookings[outcome["booking_id"]]
        centre_id = outcome["destination_id"]
        state = outcome["distance_state"]
        reason = booking["ineligibility"] or outcome["reason"]
        priority = booking["priority"] or "unavailable"
        flow[priority, centre_id] += 1
        rows.append(
            {
                **booking,
                "priority": priority,
                "destination": centres.get(centre_id),
                "allocated": centre_id is not None,
                "review": state not in ("known", "not_assigned"),
                "distance": _distance(outcome["approx_distance_m"])
                if state == "known"
                else "Unknown"
                if centre_id is not None
                else "—",
                "explanation": REASONS[state if reason == "recommended" else reason],
                "request_available": booking["ineligibility"] != "request_unavailable",
                "manual": booking["flagged"] and booking["ineligibility"] is None,
            }
        )
    coverage = []
    for priority in (*PRIORITIES, "unavailable"):
        if priority == "unavailable" and not affected[priority]:
            continue
        allocated = plan["allocated_by_priority"].get(priority, 0)
        coverage.append(
            {
                "priority": priority,
                "allocated": allocated,
                "affected": affected[priority],
                "percent": _percent(allocated, affected[priority]) or 0,
                "unallocated": affected[priority] - allocated,
            }
        )
    return {
        **plan,
        "key": key,
        "label": PLAN_NAMES[key],
        "rows": rows,
        "coverage": coverage,
        "centres": list(centres.values()),
        "distance": _known_total(plan),
        "mean": _known_mean(plan),
        "affected_percent": _percent(plan["allocated"], data["impact"]["affected"]),
        "eligible_percent": _percent(plan["allocated"], data["impact"]["eligible"]),
        "unplaced": data["impact"]["eligible"] - plan["allocated"],
        "sankey": sankey_layout(
            flow, {key: f"{c['key']} · {c['name']}" for key, c in centres.items()}
        ),
        "geography": geographical_plot(data["source"], centres.values()),
    }


def _comparison(panels):
    left, right = panels
    rows = []

    def add(label, a, b, a_text=None, b_text=None):
        maximum = max(a, b, 1)
        rows.append(
            {
                "label": label,
                "left": a if a_text is None else a_text,
                "right": b if b_text is None else b_text,
                "left_width": _percent(a, maximum),
                "right_width": _percent(b, maximum),
            }
        )

    for label, field in (
        ("Allocated", "allocated"),
        ("Unallocated", "unallocated"),
        ("Unknown distances", "unknown_count"),
        ("Known distances", "known_count"),
    ):
        add(label, left[field], right[field])
    add(
        "Approximate known total",
        left["approx_known_total_m"],
        right["approx_known_total_m"],
        left["distance"],
        right["distance"],
    )
    add("Solver time (µs)", left["elapsed_us"], right["elapsed_us"])
    for priority in PRIORITIES:
        add(
            f"{priority.title()} allocated",
            left["allocated_by_priority"][priority],
            right["allocated_by_priority"][priority],
        )
    return rows


@staff_member_required(login_url="login")
@require_GET
def closure_impact(request, centre_id):
    groups = set(request.user.groups.values_list("name", flat=True))
    request_read = bool(groups & {REQUEST_VIEWERS_GROUP, REQUEST_EDITORS_GROUP})
    context = {
        "can_view_requests": request_read,
        "can_move": EDITORS_GROUP in groups,
        "centre_id": centre_id,
    }

    def failure(code, status):
        context["error"] = ERROR_MESSAGES.get(
            code,
            "The complete simulation could not be loaded. Recalculate to try again.",
        )
        context["sign_in"] = status == 401
        return render(request, "closure_impact.html", context, status=status)

    if not request_read or not groups & {VIEWERS_GROUP, EDITORS_GROUP}:
        return failure("forbidden", 403)
    if request.GET:
        return failure("invalid_request", 400)
    try:
        data = fetch_closure_impact(request.user, centre_id)
    except PermissionDenied:
        return failure("forbidden", 403)
    except APIError as error:
        return failure(
            error.code,
            error.status if error.status in (400, 401, 403, 404, 409, 503) else 502,
        )

    panels = [_plan_panel(key, data["plans"][key], data) for key in PLAN_NAMES]
    utilisation = [
        {
            "id": left["id"],
            "name": left["name"],
            "capacity": left["capacity"],
            "left": left["projected_active"],
            "right": right["projected_active"],
        }
        for left, right in zip(panels[0]["centres"], panels[1]["centres"], strict=True)
    ]
    local_zone = ZoneInfo("Europe/London")
    return render(
        request,
        "closure_impact.html",
        {
            **context,
            "simulation": data,
            "panels": panels,
            "basemap_enabled": bool(map_configuration()),
            "comparison": _comparison(panels),
            "utilisation": utilisation,
            "distance_comparison": distance_comparison(*panels),
            "snapshot_time": parse_datetime(data["snapshot_at"]).astimezone(local_zone),
            "generation_time": parse_datetime(data["generated_at"]).astimezone(
                local_zone
            ),
        },
    )
