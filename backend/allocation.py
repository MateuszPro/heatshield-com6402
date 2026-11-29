"""Deterministic minimum-cost maximum flow and priority-first greedy allocation.

Distances and objective costs are private integers. The service is responsible
for geographical disclosure and retains ownership of its elapsed-time budget.
Neither algorithm performs I/O or changes its input.
"""

from collections.abc import Callable
from dataclasses import dataclass
from heapq import heappop, heappush
from math import atan2, cos, floor, radians, sin, sqrt

from backend.centre_location import coordinate

EARTH_RADIUS_M = 6_371_000
MAX_DISTANCE_M = 20_100_000
PRIORITY_ORDER = ("urgent", "high", "medium", "low")
MISSING_STATES = ("resident_missing", "destination_missing", "both_missing")


@dataclass(frozen=True, slots=True)
class BookingInput:
    id: int
    priority: str


@dataclass(frozen=True, slots=True)
class DestinationInput:
    id: int
    available: int


@dataclass(frozen=True, slots=True)
class Pair:
    booking_id: int
    centre_id: int
    distance_m: int | None
    distance_state: str


@dataclass(frozen=True, slots=True)
class Problem:
    bookings: tuple[BookingInput, ...]
    destinations: tuple[DestinationInput, ...]
    pairs: tuple[Pair, ...]

    def __post_init__(self):
        bookings = tuple(sorted(self.bookings, key=lambda item: item.id))
        destinations = tuple(sorted(self.destinations, key=lambda item: item.id))
        pairs = tuple(sorted(self.pairs, key=lambda p: (p.booking_id, p.centre_id)))
        booking_ids = {b.id for b in bookings}
        centre_ids = {c.id for c in destinations}
        if len(booking_ids) != len(bookings) or len(centre_ids) != len(destinations):
            raise ValueError("Each booking and destination identifier must be unique.")
        if any(
            type(b.id) is not int or b.id < 1 or b.priority not in PRIORITY_ORDER
            for b in bookings
        ):
            raise ValueError("Invalid booking identifier or priority.")
        if any(
            type(c.id) is not int
            or c.id < 1
            or type(c.available) is not int
            or c.available <= 0
            for c in destinations
        ):
            raise ValueError("Invalid destination identifier or availability.")
        previous = None
        for p in pairs:
            key = (p.booking_id, p.centre_id)
            if (
                key == previous
                or type(p.booking_id) is not int
                or type(p.centre_id) is not int
                or p.booking_id not in booking_ids
                or p.centre_id not in centre_ids
            ):
                raise ValueError("Invalid or duplicate feasible pair.")
            if p.distance_state == "known":
                if (
                    type(p.distance_m) is not int
                    or not 0 <= p.distance_m <= MAX_DISTANCE_M
                ):
                    raise ValueError("Known distance outside the integer cost bound.")
            elif p.distance_state not in MISSING_STATES or p.distance_m is not None:
                raise ValueError("Invalid unknown-distance state.")
            previous = key
        object.__setattr__(self, "bookings", bookings)
        object.__setattr__(self, "destinations", destinations)
        object.__setattr__(self, "pairs", pairs)


def _valid_position(position):
    if not isinstance(position, (tuple, list)) or len(position) != 2:
        return False
    try:
        coordinate(position[0], "latitude")
        coordinate(position[1], "longitude")
    except ValueError:
        return False
    return True


def geographical_pair(booking_id, centre_id, resident, destination) -> Pair:
    """Use the resident support position and destination, never the source centre."""
    resident_known = _valid_position(resident)
    destination_known = _valid_position(destination)
    if not resident_known or not destination_known:
        if resident_known:
            state = "destination_missing"
        elif destination_known:
            state = "resident_missing"
        else:
            state = "both_missing"
        return Pair(booking_id, centre_id, None, state)

    lat1, lon1 = map(radians, resident)
    lat2, lon2 = map(radians, destination)
    h = (
        sin((lat2 - lat1) / 2) ** 2
        + cos(lat1) * cos(lat2) * sin((lon2 - lon1) / 2) ** 2
    )
    h = min(1.0, max(0.0, h))
    metres = floor(2 * EARTH_RADIUS_M * atan2(sqrt(h), sqrt(1 - h)) + 0.5)
    return Pair(booking_id, centre_id, metres, "known")


def public_metres(metres: int) -> int:
    """Disclose positive and zero distances to nearest 100 m, rounding halves up."""
    return ((metres + 50) // 100) * 100


@dataclass(frozen=True, slots=True)
class GraphStats:
    vertices: int
    forward_edges: int
    residual_edges: int
    maximum_flow: int
    augmentations: int


@dataclass(frozen=True, slots=True)
class Plan:
    assignments: tuple[Pair, ...]
    graph: GraphStats | None


@dataclass(slots=True)
class _Edge:
    target: int
    reverse: int
    capacity: int
    cost: int


def _add_edge(graph, start, end, capacity, cost):
    forward = _Edge(end, len(graph[end]), capacity, cost)
    reverse = _Edge(start, len(graph[start]), 0, -cost)
    graph[start].append(forward)
    graph[end].append(reverse)
    return forward


def _augment(graph, potentials, sink, check_budget):
    """Find one shortest residual path and send one booking along it."""
    distances = [None] * len(graph)
    parents = [None] * len(graph)
    distances[0] = 0
    heap = [(0, 0)]
    settled = 0
    while heap:
        distance, vertex = heappop(heap)
        if distance != distances[vertex]:
            continue
        if vertex == sink:
            break
        if check_budget and settled % 32 == 0:
            check_budget()
        settled += 1
        for edge in graph[vertex]:
            if not edge.capacity:
                continue
            target = edge.target
            candidate = distance + edge.cost + potentials[vertex] - potentials[target]
            if distances[target] is None or candidate < distances[target]:
                distances[target] = candidate
                parents[target] = (vertex, edge)
                heappush(heap, (candidate, target))
    else:
        return False

    # Truncate shortest distances at the settled sink distance. This remains
    # feasible for unreachable and unsettled vertices after early termination.
    cap = distances[sink]
    for vertex, distance in enumerate(distances):
        potentials[vertex] += cap if distance is None else min(distance, cap)
    target = sink
    while target:
        previous, edge = parents[target]
        edge.capacity -= 1
        graph[target][edge.reverse].capacity += 1
        target = previous
    return True


def optimise(problem: Problem, check_budget: Callable[[], None] | None = None) -> Plan:
    """Successive shortest augmenting paths with exact lexicographic cost scales."""
    if check_budget:
        check_budget()
    if not problem.pairs:
        return Plan((), GraphStats(0, 0, 0, 0, 0))
    n = len(problem.bookings)
    base = n + 1
    reward = dict(zip(PRIORITY_ORDER, (base**2, base, 1, 0), strict=True))
    unknown_cost = n * MAX_DISTANCE_M + 1
    priority_scale = n * unknown_cost + 1
    sink = n + len(problem.destinations) + 1
    graph = [[] for _ in range(sink + 1)]
    booking_vertices = {b.id: i for i, b in enumerate(problem.bookings, 1)}
    centre_vertices = {c.id: i for i, c in enumerate(problem.destinations, n + 1)}
    for b in problem.bookings:
        _add_edge(
            graph,
            0,
            booking_vertices[b.id],
            1,
            (base**2 - reward[b.priority]) * priority_scale,
        )
    pair_edges = []
    for index, pair in enumerate(problem.pairs):
        if check_budget and index % 256 == 0:
            check_budget()
        edge = _add_edge(
            graph,
            booking_vertices[pair.booking_id],
            centre_vertices[pair.centre_id],
            1,
            unknown_cost if pair.distance_m is None else pair.distance_m,
        )
        pair_edges.append(edge)
    for c in problem.destinations:
        _add_edge(graph, centre_vertices[c.id], sink, c.available, 0)

    flow = 0
    potentials = [0] * len(graph)
    while _augment(graph, potentials, sink, check_budget):
        flow += 1
    chosen = tuple(
        pair
        for pair, edge in zip(problem.pairs, pair_edges, strict=True)
        if edge.capacity == 0
    )
    forward_count = n + len(problem.destinations) + len(pair_edges)
    return Plan(
        chosen, GraphStats(len(graph), forward_count, 2 * forward_count, flow, flow)
    )


def greedy(problem: Problem, check_budget: Callable[[], None] | None = None) -> Plan:
    """Take the nearest remaining place for each booking in operational priority order."""
    if check_budget:
        check_budget()
    remaining = {d.id: d.available for d in problem.destinations}
    options = {b.id: [] for b in problem.bookings}
    for pair in problem.pairs:
        options[pair.booking_id].append(pair)
    chosen = []
    for booking in sorted(
        problem.bookings, key=lambda b: (PRIORITY_ORDER.index(b.priority), b.id)
    ):
        if check_budget:
            check_budget()
        best = min(
            (p for p in options[booking.id] if remaining[p.centre_id]),
            key=lambda p: (p.distance_m is None, p.distance_m or 0, p.centre_id),
            default=None,
        )
        if best is not None:
            remaining[best.centre_id] -= 1
            chosen.append(best)
    return Plan(tuple(sorted(chosen, key=lambda p: p.booking_id)), None)
