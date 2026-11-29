"""Validate the public, rounded closure simulation contract at the Django boundary."""

from collections import Counter
from datetime import datetime
import re

from .api import APIError, request_json
from .api_tokens import issue_closure_impact_token
from .centre_locations import valid_coordinates


PRIORITIES = ("urgent", "high", "medium", "low")
INELIGIBILITY = (
    None,
    "request_unavailable",
    "not_cooling_space",
    "request_not_bookable",
    "not_flagged",
)
MISSING = ("resident_missing", "destination_missing", "both_missing")
LIMITATIONS = ["snapshot_only", "straight_line_distance", "manual_location_review"]
MAX_DISTANCE = 20_100_000
MAX_RESPONSE_BYTES = 512 * 1024


def _require(condition):
    if not condition:
        raise APIError(
            "invalid_api_response",
            "The simulation response could not be verified.",
            502,
        )


def _shape(value, keys):
    _require(type(value) is dict and value.keys() == set(keys.split()))


def _count(value):
    return type(value) is int and value >= 0


def is_valid_id(value):
    return type(value) is int and 1 <= value <= 9223372036854775807


def _counts(row, fields):
    _require(all(_count(row[field]) for field in fields.split()))


def _index(rows, key, maximum):
    _require(type(rows) is list and len(rows) <= maximum)
    indexed = {}
    for row in rows:
        _require(type(row) is dict and is_valid_id(row.get(key)))
        _require(row[key] not in indexed)
        indexed[row[key]] = row
    return indexed


def _timestamp(value):
    _require(
        type(value) is str
        and re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z", value
        )
    )
    try:
        datetime.fromisoformat(value)
    except ValueError:
        _require(False)


def _centre(row):
    _require(
        is_valid_id(row["id"])
        and type(row["name"]) is str
        and 0 < len(row["name"]) <= 100
    )
    try:
        row["name"].encode("utf-8")
    except UnicodeEncodeError:
        _require(False)
    _require(bool(row["name"].strip()) and "\x00" not in row["name"])
    position = row["position"]
    if position is not None:
        _shape(position, "latitude longitude")
        _require(valid_coordinates(position["latitude"], position["longitude"]))


def _check_plan(plan, name, bookings, destinations, impact):
    _shape(
        plan,
        "allocated unallocated allocated_by_priority known_count unknown_count approx_known_total_m capacity_violations elapsed_us projections outcomes graph",
    )
    _counts(
        plan,
        "allocated unallocated known_count unknown_count approx_known_total_m capacity_violations elapsed_us",
    )
    _require(
        plan["allocated"] + plan["unallocated"] == len(bookings)
        and plan["capacity_violations"] == 0
    )
    _require(plan["allocated"] == min(impact["eligible"], impact["available_places"]))
    by_priority = plan["allocated_by_priority"]
    _shape(by_priority, " ".join(PRIORITIES))
    _counts(by_priority, " ".join(PRIORITIES))
    outcomes = _index(plan["outcomes"], "booking_id", len(bookings))
    _require(outcomes.keys() == bookings.keys())
    counts, incoming = Counter(), Counter()
    known = []
    for identifier, row in outcomes.items():
        _shape(row, "booking_id destination_id approx_distance_m distance_state reason")
        booking = bookings[identifier]
        destination = row["destination_id"]
        distance, state = row["approx_distance_m"], row["distance_state"]
        if destination is None:
            expected = (
                "ineligible"
                if booking["ineligibility"]
                else "insufficient_capacity"
                if impact["has_open_alternative"]
                else "no_feasible_destination"
            )
            _require(
                row["reason"] == expected
                and distance is None
                and state == "not_assigned"
            )
            continue
        _require(
            is_valid_id(destination)
            and destination in destinations
            and booking["ineligibility"] is None
        )
        _require(row["reason"] == "recommended")
        missing_centre = destinations[destination]["position"] is None
        if state == "known":
            _require(
                not missing_centre
                and _count(distance)
                and distance <= MAX_DISTANCE
                and distance % 100 == 0
            )
            known.append(distance)
        else:
            _require(state in MISSING and distance is None)
            _require(
                missing_centre == (state in ("destination_missing", "both_missing"))
            )
        counts[booking["priority"]] += 1
        incoming[destination] += 1
    _require(all(by_priority[p] == counts[p] for p in PRIORITIES))
    _require(
        plan["allocated"] == sum(incoming.values())
        and plan["known_count"] == len(known)
    )
    _require(plan["unknown_count"] == plan["allocated"] - len(known))
    # Each published value r is compatible with integer metres in [r-50,r+49].
    # Intersect the aggregate's own bin with the sum of all individual bins.
    total = plan["approx_known_total_m"]
    _require(total % 100 == 0 and total <= len(known) * MAX_DISTANCE)
    _require(
        sum(max(0, r - 50) for r in known) <= total + 49
        and sum(min(MAX_DISTANCE, r + 49) for r in known) >= total - 50
    )
    projections = _index(plan["projections"], "centre_id", len(destinations))
    _require(projections.keys() == destinations.keys())
    for identifier, row in projections.items():
        _shape(row, "centre_id incoming projected_active projected_available")
        _counts(row, "incoming projected_active projected_available")
        centre = destinations[identifier]
        _require(row["incoming"] == incoming[identifier])
        _require(row["projected_active"] == centre["active"] + row["incoming"])
        _require(row["projected_available"] == centre["available"] - row["incoming"])
    graph = plan["graph"]
    if name == "greedy_v1":
        _require(graph is None)
    else:
        _shape(
            graph, "vertices forward_edges residual_edges maximum_flow augmentations"
        )
        _counts(
            graph, "vertices forward_edges residual_edges maximum_flow augmentations"
        )
        _require(graph["residual_edges"] == 2 * graph["forward_edges"])
        _require(graph["maximum_flow"] == graph["augmentations"] == plan["allocated"])


def validate_closure_impact(data, centre_id):
    """Return only complete v1 responses with reconciled, displayable values."""
    _shape(
        data,
        "policy_version snapshot_at generated_at advisory_only mode source impact bookings destinations plans limitations",
    )
    _require(
        data["policy_version"] == "closure-impact-v1" and data["advisory_only"] is True
    )
    _timestamp(data["snapshot_at"])
    _timestamp(data["generated_at"])
    source = data["source"]
    _shape(source, "id name is_open position")
    _centre(source)
    _require(source["id"] == centre_id and type(source["is_open"]) is bool)
    _require(
        data["mode"]
        == ("prospective_closure" if source["is_open"] else "existing_closure")
    )
    impact = data["impact"]
    _shape(impact, "affected eligible ineligible has_open_alternative available_places")
    _counts(impact, "affected eligible ineligible available_places")
    _require(type(impact["has_open_alternative"]) is bool)
    bookings = _index(data["bookings"], "booking_id", 128)
    for row in bookings.values():
        _shape(row, "booking_id request_id priority flagged ineligibility")
        _require(is_valid_id(row["request_id"]) and type(row["flagged"]) is bool)
        _require(row["ineligibility"] in INELIGIBILITY)
        _require(
            row["priority"] is None
            if row["ineligibility"] == "request_unavailable"
            else row["priority"] in PRIORITIES
        )
        if row["ineligibility"] == "not_flagged":
            _require(not source["is_open"] and not row["flagged"])
        if not source["is_open"] and row["ineligibility"] is None:
            _require(row["flagged"])
    _require(
        impact["affected"] == len(bookings) == impact["eligible"] + impact["ineligible"]
    )
    _require(
        impact["eligible"]
        == sum(row["ineligibility"] is None for row in bookings.values())
    )
    destinations = _index(data["destinations"], "id", 32)
    _require(
        centre_id not in destinations
        and (not destinations or impact["has_open_alternative"])
    )
    for row in destinations.values():
        _shape(row, "id name position capacity active available")
        _centre(row)
        _counts(row, "capacity active available")
        _require(row["available"] == row["capacity"] - row["active"] > 0)
    _require(
        impact["available_places"]
        == sum(row["available"] for row in destinations.values())
    )
    _require(data["limitations"] == LIMITATIONS)
    _shape(data["plans"], "ssap_v1 greedy_v1")
    for name, plan in data["plans"].items():
        _check_plan(plan, name, bookings, destinations, impact)
    return data


def fetch_closure_impact(user, centre_id):
    if not is_valid_id(centre_id):
        raise APIError(
            "invalid_request", "The centre ID is outside the supported range.", 400
        )
    data = request_json(
        user,
        f"/api/centres/{centre_id}/closure-impact",
        token_issuer=issue_closure_impact_token,
        expected_status=200,
        response_byte_limit=MAX_RESPONSE_BYTES,
        explicit_empty_body=True,
    )
    return validate_closure_impact(data, centre_id)
