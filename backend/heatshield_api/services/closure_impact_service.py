"""Read one bounded centre-closure snapshot and publish two advisory plans."""

from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
import logging
import sqlite3
from threading import BoundedSemaphore
from time import monotonic, perf_counter_ns

from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError

from backend.centre_location import coordinate
from backend.timestamps import utc_now

from backend.allocation import (
    BookingInput,
    DestinationInput,
    Problem,
    geographical_pair,
    greedy,
    optimise,
    public_metres,
)
from ..db import get_session, transaction
from ..errors import ApplicationError
from ..models import Booking, CoolingCentre, SupportRequest
from ..request_values import PRIORITIES, cooling_booking_ineligibility
from .request_location import coordinates_for_requests

MAX_AFFECTED = 128
MAX_DESTINATIONS = 32
MAX_PAIRS = 2048
MAX_EDGE_INSPECTIONS = 400_000
MAX_RESPONSE_BYTES = 512 * 1024
WORK_SECONDS = 3
_SLOT = BoundedSemaphore(1)
_LOG = logging.getLogger(__name__)
Position = tuple[float, float] | None


def _limit():
    raise ApplicationError(
        "simulation_limit_exceeded",
        "This centre population exceeds the supported simulation limits.",
        409,
    )


def _check_deadline(deadline):
    if monotonic() >= deadline:
        raise ApplicationError(
            "simulation_timeout", "The simulation exceeded its time budget.", 503
        )


@contextmanager
def _bounded_reads(session, deadline):
    """NullPool supplies a fresh connection with no pre-existing progress callback."""
    connection = session.connection().connection.driver_connection
    previous_timeout = connection.execute("PRAGMA busy_timeout").fetchone()[0]
    interrupted = False

    def interrupt_expired_query():
        nonlocal interrupted
        interrupted = monotonic() >= deadline
        return int(interrupted)

    try:
        connection.execute("PRAGMA busy_timeout=250")
        connection.set_progress_handler(interrupt_expired_query, 1000)
        yield
    except OperationalError as error:
        if (
            interrupted
            and getattr(error.orig, "sqlite_errorcode", None)
            == sqlite3.SQLITE_INTERRUPT
        ):
            raise ApplicationError(
                "simulation_timeout", "The simulation exceeded its time budget.", 503
            ) from None
        raise
    finally:
        connection.set_progress_handler(None, 0)
        connection.execute(f"PRAGMA busy_timeout={int(previous_timeout)}")


@dataclass(frozen=True, slots=True)
class _Centre:
    id: int
    name: str
    position: Position

    def public(self):
        position = None
        if self.position is not None:
            position = {"latitude": self.position[0], "longitude": self.position[1]}
        return {"id": self.id, "name": self.name, "position": position}


@dataclass(frozen=True, slots=True)
class _Destination:
    centre: _Centre
    capacity: int
    active: int

    @property
    def available(self):
        return self.capacity - self.active

    def public(self):
        return {
            **self.centre.public(),
            "capacity": self.capacity,
            "active": self.active,
            "available": self.available,
        }


@dataclass(frozen=True, slots=True)
class _Affected:
    booking_id: int
    request_id: int
    priority: str | None
    flagged: bool
    ineligibility: str | None

    def public(self):
        return {
            "booking_id": self.booking_id,
            "request_id": self.request_id,
            "priority": self.priority,
            "flagged": self.flagged,
            "ineligibility": self.ineligibility,
        }


@dataclass(frozen=True, slots=True)
class _Snapshot:
    observed_at: str
    source: _Centre
    source_open: bool
    affected: tuple[_Affected, ...]
    destinations: tuple[_Destination, ...]
    has_open_alternative: bool
    resident_positions: tuple[tuple[int, Position], ...]


def _position(pair):
    if pair is None or pair == (None, None):
        return None
    try:
        return coordinate(pair[0], "latitude"), coordinate(pair[1], "longitude")
    except ValueError:
        _LOG.warning("Unusable stored position in closure simulation.")
        return None


def _centre(row):
    # Older databases only constrained the SQLite trim/length of the name.
    # Preserve usable historical labels without publishing malformed values.
    name = row.name
    if (
        not isinstance(name, str)
        or not name.strip()
        or len(name) > 100
        or "\x00" in name
    ):
        name = f"Centre #{row.id}"
    return _Centre(row.id, name, _position((row.latitude, row.longitude)))


def _affected_bookings(session, centre_id, source_open):
    # A deleted request deliberately has the same public representation as a missing one.
    statement = (
        select(
            Booking.id,
            Booking.request_id,
            Booking.needs_reassignment,
            SupportRequest.priority,
            SupportRequest.category,
            SupportRequest.status,
        )
        .select_from(Booking)
        .outerjoin(
            SupportRequest,
            (SupportRequest.id == Booking.request_id)
            & SupportRequest.deleted_at.is_(None),
        )
        .where(Booking.centre_id == centre_id, Booking.status == "active")
        .order_by(Booking.id)
        .limit(MAX_AFFECTED + 1)
    )
    rows = session.execute(statement).all()
    if len(rows) > MAX_AFFECTED:
        _limit()
    affected = []
    for row in rows:
        reason = (
            "request_unavailable"
            if row.priority is None
            else cooling_booking_ineligibility(row.category, row.status)
        )
        if reason is None and not source_open and not row.needs_reassignment:
            reason = "not_flagged"
        affected.append(
            _Affected(
                row.id, row.request_id, row.priority, row.needs_reassignment, reason
            )
        )
    return tuple(affected)


def _snapshot(session, centre_id, deadline):
    with transaction(session, write=False), _bounded_reads(session, deadline):
        centre_columns = (
            CoolingCentre.id,
            func.substr(CoolingCentre.name, 1, 101).label("name"),
            CoolingCentre.latitude,
            CoolingCentre.longitude,
        )
        row = session.execute(
            select(
                *centre_columns,
                CoolingCentre.is_open,
                CoolingCentre.deleted_at.is_not(None).label("archived"),
            ).where(CoolingCentre.id == centre_id)
        ).one_or_none()
        observed_at = utc_now()
        if row is None:
            raise ApplicationError(
                "centre_not_found", "Cooling centre does not exist.", 404
            )
        if row.archived:
            raise ApplicationError(
                "centre_archived", "This cooling centre is archived.", 409
            )
        affected = _affected_bookings(session, centre_id, row.is_open)
        alternatives = (
            CoolingCentre.id != centre_id,
            CoolingCentre.is_open.is_(True),
            CoolingCentre.deleted_at.is_(None),
        )
        active = func.count(Booking.id)
        statement = (
            select(*centre_columns, CoolingCentre.capacity, active.label("active"))
            .select_from(CoolingCentre)
            .outerjoin(
                Booking,
                (Booking.centre_id == CoolingCentre.id) & (Booking.status == "active"),
            )
            .where(*alternatives, CoolingCentre.capacity > 0)
            .group_by(CoolingCentre.id)
            .having(CoolingCentre.capacity > active)
            .order_by(CoolingCentre.id)
            .limit(MAX_DESTINATIONS + 1)
        )
        centres = session.execute(statement).all()
        if len(centres) > MAX_DESTINATIONS:
            _limit()
        destinations = tuple(
            _Destination(_centre(c), c.capacity, c.active) for c in centres
        )
        has_open = (
            bool(destinations)
            or session.scalar(select(CoolingCentre.id).where(*alternatives).limit(1))
            is not None
        )
        request_ids = [b.request_id for b in affected if b.ineligibility is None]
        n, c = len(request_ids), len(destinations)
        pairs = n * c
        flow = min(n, sum(d.available for d in destinations))
        if pairs > MAX_PAIRS or 2 * (flow + 1) * (n + c + pairs) > MAX_EDGE_INSPECTIONS:
            _limit()
        # The affected-booking guard also bounds this IN clause below SQLite's
        # historical parameter limit. No coordinates are read for an empty graph.
        positions = (
            coordinates_for_requests(session, request_ids)
            if request_ids and destinations
            else {}
        )
        snapshot = _Snapshot(
            observed_at,
            _centre(row),
            row.is_open,
            affected,
            destinations,
            has_open,
            tuple((k, _position(v)) for k, v in positions.items()),
        )
        _check_deadline(deadline)
        return snapshot


def _problem(snapshot, check_budget):
    positions = dict(snapshot.resident_positions)
    eligible = [b for b in snapshot.affected if b.ineligibility is None]
    pairs = []
    for booking in eligible:
        check_budget()
        for destination in snapshot.destinations:
            pairs.append(
                geographical_pair(
                    booking.booking_id,
                    destination.centre.id,
                    positions.get(booking.request_id),
                    destination.centre.position,
                )
            )
    return Problem(
        tuple(BookingInput(b.booking_id, b.priority) for b in eligible),
        tuple(
            DestinationInput(d.centre.id, d.available) for d in snapshot.destinations
        ),
        tuple(pairs),
    )


def _plan_result(snapshot, problem, plan, elapsed_us):
    chosen = {pair.booking_id: pair for pair in plan.assignments}
    incoming = Counter(pair.centre_id for pair in plan.assignments)
    allocated = len(chosen)
    expected_flow = min(
        len(problem.bookings), sum(d.available for d in snapshot.destinations)
    )
    priorities = Counter(
        b.priority for b in snapshot.affected if b.booking_id in chosen
    )
    ordered_priorities = sorted(
        (b.priority for b in problem.bookings), key=PRIORITIES.index, reverse=True
    )
    if (
        len(plan.assignments) != allocated
        or allocated != expected_flow
        or priorities != Counter(ordered_priorities[:expected_flow])
        or not set(plan.assignments).issubset(problem.pairs)
        or any(incoming[d.centre.id] > d.available for d in snapshot.destinations)
    ):
        raise RuntimeError("Closure allocation failed independent reconciliation.")
    outcomes = []
    for booking in snapshot.affected:
        pair = chosen.get(booking.booking_id)
        if pair is not None:
            reason = "recommended"
        elif booking.ineligibility is not None:
            reason = "ineligible"
        elif snapshot.has_open_alternative:
            reason = "insufficient_capacity"
        else:
            reason = "no_feasible_destination"
        outcomes.append(
            {
                "booking_id": booking.booking_id,
                "destination_id": pair.centre_id if pair else None,
                "distance_state": pair.distance_state if pair else "not_assigned",
                "approx_distance_m": public_metres(pair.distance_m)
                if pair and pair.distance_m is not None
                else None,
                "reason": reason,
            }
        )
    known = [
        pair.distance_m for pair in plan.assignments if pair.distance_m is not None
    ]
    graph = plan.graph
    return {
        "allocated": allocated,
        "unallocated": len(snapshot.affected) - allocated,
        "allocated_by_priority": {
            priority: priorities[priority] for priority in reversed(PRIORITIES)
        },
        "known_count": len(known),
        "unknown_count": allocated - len(known),
        "approx_known_total_m": public_metres(sum(known)),
        "capacity_violations": 0,
        "elapsed_us": elapsed_us,
        "outcomes": outcomes,
        "projections": [
            {
                "centre_id": d.centre.id,
                "incoming": incoming[d.centre.id],
                "projected_active": d.active + incoming[d.centre.id],
                "projected_available": d.available - incoming[d.centre.id],
            }
            for d in snapshot.destinations
        ],
        "graph": None
        if graph is None
        else {
            "vertices": graph.vertices,
            "forward_edges": graph.forward_edges,
            "residual_edges": graph.residual_edges,
            "maximum_flow": graph.maximum_flow,
            "augmentations": graph.augmentations,
        },
    }


class ClosureImpactService:
    """Authoritative read-only implementation of closure-impact-v1."""

    def simulate(self, centre_id):
        if not _SLOT.acquire(blocking=False):
            raise ApplicationError(
                "simulation_busy", "Another simulation is in progress.", 503
            )
        try:
            deadline = monotonic() + WORK_SECONDS

            def check_budget():
                _check_deadline(deadline)

            snapshot = _snapshot(get_session(), centre_id, deadline)
            problem = _problem(snapshot, check_budget)
            plans = {}
            for name, solve in (("ssap_v1", optimise), ("greedy_v1", greedy)):
                check_budget()
                start = perf_counter_ns()
                plan = solve(problem, check_budget=check_budget)
                elapsed_us = (perf_counter_ns() - start) // 1000
                plans[name] = _plan_result(snapshot, problem, plan, elapsed_us)
            affected, eligible = len(snapshot.affected), len(problem.bookings)
            result = {
                "policy_version": "closure-impact-v1",
                "advisory_only": True,
                "snapshot_at": snapshot.observed_at,
                "generated_at": utc_now(),
                "mode": "prospective_closure"
                if snapshot.source_open
                else "existing_closure",
                "source": {**snapshot.source.public(), "is_open": snapshot.source_open},
                "impact": {
                    "affected": affected,
                    "eligible": eligible,
                    "ineligible": affected - eligible,
                    "has_open_alternative": snapshot.has_open_alternative,
                    "available_places": sum(d.available for d in snapshot.destinations),
                },
                "bookings": [b.public() for b in snapshot.affected],
                "destinations": [d.public() for d in snapshot.destinations],
                "plans": plans,
                "limitations": [
                    "snapshot_only",
                    "straight_line_distance",
                    "manual_location_review",
                ],
            }
            check_budget()
            return result
        finally:
            _SLOT.release()
