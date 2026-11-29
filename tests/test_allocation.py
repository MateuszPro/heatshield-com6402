"""Independent tuple oracle and geographical/structural witnesses on fictional data."""

from collections import Counter
from itertools import product
from random import Random

import pytest

from backend.allocation import (
    BookingInput,
    DestinationInput,
    Pair,
    Problem,
    geographical_pair,
    greedy,
    optimise,
    public_metres,
)


PRIORITIES = ("urgent", "high", "medium", "low")


def make_problem(priorities, capacities, matrix):
    """A dash means infeasible. None means feasible with unknown distance."""
    return Problem(
        tuple(BookingInput(i + 1, p) for i, p in enumerate(priorities)),
        tuple(DestinationInput(j + 10, cap) for j, cap in enumerate(capacities)),
        tuple(
            Pair(i + 1, j + 10, d, "both_missing" if d is None else "known")
            for i, row in enumerate(matrix)
            for j, d in enumerate(row)
            if d != "-"
        ),
    )


def objective(problem, chosen):
    priorities = {b.id: b.priority for b in problem.bookings}
    counts = Counter(priorities[pair.booking_id] for pair in chosen)
    known = [p.distance_m for p in chosen if p.distance_m is not None]
    return (
        len(chosen),
        counts["urgent"],
        counts["high"],
        counts["medium"],
        len(known) - len(chosen),
        -sum(known),
    )


def verify_feasible(problem, chosen):
    assert set(chosen).issubset(problem.pairs)
    assert len({pair.booking_id for pair in chosen}) == len(chosen)
    used = Counter(p.centre_id for p in chosen)
    assert all(used[c.id] <= c.available for c in problem.destinations)


def oracle(problem):
    choices = [
        (None,) + tuple(pair for pair in problem.pairs if pair.booking_id == booking.id)
        for booking in problem.bookings
    ]
    best = (0,) * 6
    capacity = {c.id: c.available for c in problem.destinations}
    for options in product(*choices):
        chosen = [p for p in options if p is not None]
        if any(
            count > capacity[c]
            for c, count in Counter(p.centre_id for p in chosen).items()
        ):
            continue
        best = max(best, objective(problem, chosen))
    return best


def test_exhaustive_oracle_seeded_dense_and_sparse():
    random = Random(108)
    for trial in range(1200):
        n, c = random.randrange(6), random.randrange(4)
        priorities = random.choices(PRIORITIES, k=n)
        capacities = random.choices((1, 2, 3), k=c)
        values = (0, 1, 10, 20_100_000, None)
        if trial % 2:
            values += ("-", "-")
        problem = make_problem(
            priorities, capacities, [random.choices(values, k=c) for _ in range(n)]
        )
        result, baseline = optimise(problem), greedy(problem)
        verify_feasible(problem, result.assignments)
        verify_feasible(problem, baseline.assignments)
        assert objective(problem, result.assignments) == oracle(problem), trial


def test_reversing_an_assignment_is_essential():
    p = make_problem(["high", "high"], [1, 1], [[1, 2], [2, 5]])
    result = optimise(p)
    assert [a.centre_id for a in result.assignments] == [11, 10]
    assert objective(p, result.assignments)[-1] == -4
    assert objective(p, greedy(p).assignments)[-1] == -6
    assert (
        result.graph.vertices,
        result.graph.forward_edges,
        result.graph.residual_edges,
    ) == (6, 8, 16)
    assert result.graph.augmentations == result.graph.maximum_flow == 2


@pytest.mark.parametrize(
    ("matrix", "best"),
    [
        ([[None], [0], [0], [0]], (1, 1, 0, 0, -1, 0)),
        ([["-"], [20_100_000], [0], [0]], (1, 0, 1, 0, 0, -20_100_000)),
        ([["-"], ["-"], [None], [0]], (1, 0, 0, 1, -1, 0)),
        ([["-"], ["-"], ["-"], [0]], (1, 0, 0, 0, 0, 0)),
    ],
)
def test_priority_precedes_every_geographical_cost(matrix, best):
    problem = make_problem(PRIORITIES, [1], matrix)
    assert objective(problem, optimise(problem).assignments) == best


def test_capacity_precedes_priority_and_known_precedes_total_distance():
    # Sacrificing a cheap urgent edge is necessary to achieve flow two.
    p = make_problem(["urgent", "low"], [1, 1], [[0, None], [20_100_000, "-"]])
    assert objective(p, optimise(p).assignments) == (2, 1, 0, 0, -1, -20_100_000)
    q = make_problem(
        ["medium", "medium"], [1, 1], [[0, 20_100_000], [20_100_000, None]]
    )
    assert objective(q, optimise(q).assignments) == (2, 0, 0, 2, 0, -40_200_000)


def test_stable_permutations_and_agreement_on_ties():
    p = make_problem(["low"] * 4, [1, 2, 1], [[10] * 3] * 4)
    q = Problem(
        tuple(reversed(p.bookings)),
        tuple(reversed(p.destinations)),
        tuple(reversed(p.pairs)),
    )
    assert optimise(p) == optimise(q)
    assert greedy(p) == greedy(q)
    assert objective(p, optimise(p).assignments) == objective(p, greedy(p).assignments)


@pytest.mark.parametrize(
    ("priorities", "capacities", "matrix"),
    [([], [], []), (["urgent"], [], [[]]), (["urgent"], [1], [["-"]])],
)
def test_empty_problem_constructs_no_residual_network(priorities, capacities, matrix):
    p = make_problem(priorities, capacities, matrix)
    assert optimise(p).assignments == greedy(p).assignments == ()
    assert optimise(p).graph.vertices == 0


@pytest.mark.parametrize(
    ("origin", "destination", "state"),
    [
        ((0, 0), (0, 0), "known"),
        (None, (0, 0), "resident_missing"),
        ((0, 0), None, "destination_missing"),
        (None, None, "both_missing"),
        ((float("nan"), 0), (0, 0), "resident_missing"),
        ((0, 0), (90.1, 0), "destination_missing"),
    ],
)
def test_positions_are_nullable_and_zero_is_valid(origin, destination, state):
    p = geographical_pair(1, 10, origin, destination)
    assert p.distance_state == state
    assert p.distance_m == (0 if state == "known" else None)


def test_haversine_extremes_and_disclosure():
    def distance(a, b):
        return geographical_pair(1, 10, a, b).distance_m

    assert distance((0, 0), (0, 180)) == distance((90, 180), (-90, -180)) == 20_015_087
    assert distance((0, -180), (0, 180)) == 0
    assert distance((0, 0), (1, 0)) == 111_195
    assert [public_metres(i) for i in (0, 1, 49, 50, 99, 149, 150)] == [
        0,
        0,
        0,
        100,
        100,
        100,
        200,
    ]


def test_only_validated_unique_problem_records_reach_solver():
    b, d = BookingInput(1, "urgent"), DestinationInput(10, 1)
    p = Pair(1, 10, 0, "known")
    for bookings, centres, pairs in (
        ((b, b), (d,), (p,)),
        ((b,), (d, d), (p,)),
        ((b,), (d,), (p, p)),
        ((), (d,), (p,)),
        ((b,), (), (p,)),
        ((BookingInput(1, "other"),), (d,), (p,)),
        ((b,), (DestinationInput(10, 0),), (p,)),
        ((b,), (d,), (Pair(1, 10, True, "known"),)),
        ((b,), (d,), (Pair(1, 10, None, "known"),)),
        ((b,), (d,), (Pair(1, 10, 0, "destination_missing"),)),
    ):
        with pytest.raises(ValueError):
            Problem(bookings, centres, pairs)


@pytest.mark.parametrize("method", [optimise, greedy])
def test_budget_interruption_propagates_without_partial_result(method):
    def interrupted():
        raise TimeoutError

    with pytest.raises(TimeoutError):
        method(make_problem(["low"], [1], [[0]]), check_budget=interrupted)
