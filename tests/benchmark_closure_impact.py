"""Reproduce card 108 measurements using only fresh, fictional temporary data.

Run from the repository root with python -B tests/benchmark_closure_impact.py
and optionally --workspace to include Django rendering and loopback transport.
Results are printed to stdout. No existing database path is accepted.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import platform
from random import Random
import secrets
import sqlite3
import statistics
import sys
from tempfile import TemporaryDirectory
from threading import Barrier, Thread
from time import perf_counter_ns
import tracemalloc
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "frontend"))

from auth_helpers import staff_headers  # noqa: E402
from backend.allocation import (  # noqa: E402
    BookingInput,
    DestinationInput,
    Problem,
    geographical_pair,
    greedy,
    optimise,
)
from backend.heatshield_api import create_app  # noqa: E402
from backend.heatshield_api.services import closure_impact_service as simulation  # noqa: E402

URL = "/api/centres/1/closure-impact"
NOW = "2026-06-01T09:00:00.000Z"
PRIORITIES = ("urgent", "high", "medium", "low")


@dataclass(frozen=True)
class Profile:
    name: str
    bookings: int
    centres: int
    places: int
    geography: str
    uneven: bool = False


PROFILES = (
    Profile("empty", 0, 0, 0, "known"),
    Profile("typical", 18, 6, 20, "known"),
    Profile("scarce", 64, 32, 32, "mixed"),
    Profile("dense-tied", 64, 32, 64, "tied"),
    Profile("dense-unknown", 64, 32, 64, "unknown"),
    Profile("max-bookings-pairs", 128, 16, 90, "mixed", True),
    Profile("work-boundary", 115, 14, 114, "known"),
)


def geometry(profile):
    rng = Random(108)

    def point(i, period):
        coordinate = (51 + rng.uniform(-0.2, 0.2), -1 + rng.uniform(-0.2, 0.2))
        if (
            profile.geography == "unknown"
            or profile.geography == "mixed"
            and i % period == 0
        ):
            return None
        return (51.0, -1.0) if profile.geography == "tied" else coordinate

    residents = [point(i, 5) for i in range(profile.bookings)]
    centres = [point(i, 7) for i in range(profile.centres)]
    capacities = [1] * profile.centres
    for i in range(profile.places - profile.centres):
        capacities[0 if profile.uneven else i % profile.centres] += 1
    return residents, centres, capacities


def make_problem(data):
    residents, centres, capacities = data
    return Problem(
        tuple(BookingInput(i + 1, PRIORITIES[i % 4]) for i in range(len(residents))),
        tuple(DestinationInput(i + 2, value) for i, value in enumerate(capacities)),
        tuple(
            geographical_pair(i + 1, j + 2, r, c)
            for i, r in enumerate(residents)
            for j, c in enumerate(centres)
        ),
    )


def seed(db_path, profile, data):
    residents, centres, capacities = data
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute("PRAGMA foreign_keys = ON")
        db.execute(
            "INSERT INTO cooling_centres (id,name,capacity) VALUES (1,'Fictional source',?)",
            (profile.bookings,),
        )
        for i, (point, places) in enumerate(zip(centres, capacities, strict=True), 2):
            lat, lon = point or (None, None)
            db.execute(
                "INSERT INTO cooling_centres (id,name,capacity,latitude,longitude,location_source) "
                "VALUES (?,?,?,?,?,?)",
                (
                    i,
                    f"Fictional centre {i}",
                    places,
                    lat,
                    lon,
                    "manual" if point else None,
                ),
            )
        # One additional resident is reserved for the real create/cancel workload.
        for i, point in enumerate([*residents, None], 1):
            lat, lon = point or (None, None)
            db.execute(
                "INSERT INTO support_requests "
                "(id,resident_name,phone_number,town_city,area,category,priority,created_at,updated_at,postcode,latitude,longitude) "
                "VALUES (?,'Fictional resident','','Fictional town','Test area','cooling_space',?,?,?,?,?,?)",
                (
                    i,
                    PRIORITIES[(i - 1) % 4],
                    NOW,
                    NOW,
                    "AA1 1AA" if point else None,
                    lat,
                    lon,
                ),
            )
            if i <= len(residents):
                db.execute(
                    "INSERT INTO bookings (request_id,centre_id,created_at,updated_at) VALUES (?,1,?,?)",
                    (i, NOW, NOW),
                )
        if profile.name == "max-bookings-pairs":
            db.executemany(
                "INSERT INTO cooling_centres (name,capacity,is_open) VALUES (?,0,?)",
                ((f"Fictional excluded {i}", i % 2) for i in range(1000)),
            )
            db.executemany(
                "INSERT INTO bookings (request_id,centre_id,status,created_at,updated_at) "
                "VALUES (1,1,'cancelled',?,?)",
                ((NOW, NOW) for _ in range(5000)),
            )
        return db.execute("PRAGMA journal_mode").fetchone()[0]


def timed(fn):
    start = perf_counter_ns()
    value = fn()
    return value, (perf_counter_ns() - start) / 1_000_000


def summary(samples):
    return {
        "median_ms": round(statistics.median(samples), 3),
        "p95_ms": round(sorted(samples)[math.ceil(0.95 * len(samples)) - 1], 3),
    }


def pure_run(data, rounds):
    p = make_problem(data)
    optimise(p)
    greedy(p)
    samples = {"prepare": [], "ssap": [], "greedy": []}
    costs = {}
    for i in range(rounds):
        p, ms = timed(lambda: make_problem(data))
        samples["prepare"].append(ms)
        ordered = (("ssap", optimise), ("greedy", greedy))
        for name, solver in ordered if i % 2 == 0 else reversed(ordered):
            plan, ms = timed(lambda: solver(p))
            samples[name].append(ms)
            priorities = {b.id: b.priority for b in p.bookings}
            costs[name] = {
                "flow": len(plan.assignments),
                "priority_counts": [
                    sum(priorities[a.booking_id] == level for a in plan.assignments)
                    for level in PRIORITIES
                ],
                "unknown": sum(a.distance_m is None for a in plan.assignments),
                "known_m": sum(
                    a.distance_m for a in plan.assignments if a.distance_m is not None
                ),
            }
    # Separate pass. Allocation tracing would distort the timed work.
    tracemalloc.start()
    try:
        optimise(make_problem(data))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    return {
        **{k: summary(v) for k, v in samples.items()},
        "objectives": costs,
        "prepare_ssap_peak_bytes": peak,
    }


def require(response, expected=200):
    if response.status_code != expected:
        raise RuntimeError(
            f"Unexpected fictional response {response.status_code}, expected {expected}."
        )
    return response


def flask_run(app, headers, rounds):
    client = app.test_client()

    def read():
        return require(client.get(URL, headers=headers))

    read()
    stage_times = {}

    def instrument(label, original):
        stage_times[label] = []

        def measured(*args, **kwargs):
            result, ms = timed(lambda: original(*args, **kwargs))
            stage_times[label].append(ms)
            return result

        return measured

    with ExitStack() as stack:
        # Transparent timers around production functions, leaving validation,
        # authentication, SQL, conversion, graph work and serialisation intact.
        for owner, attribute, label in (
            (simulation, "_snapshot", "snapshot"),
            (simulation, "_problem", "pairs"),
            (app.json, "dumps", "serialise"),
        ):
            stack.enter_context(
                patch.object(
                    owner, attribute, instrument(label, getattr(owner, attribute))
                )
            )
        samples = []
        for _ in range(rounds):
            result, ms = timed(read)
            samples.append(ms)
    return {
        "total": summary(samples),
        "json_bytes": len(result.data),
        **{k: summary(v) for k, v in stage_times.items()},
    }


def booking_query_plans(app, headers):
    """Explain actual bound SQL once, independently of the timing samples."""
    from sqlalchemy import event

    plans = []
    engine = app.extensions["heatshield_engine"]

    def capture(conn, cursor, statement, parameters, context, many):
        if statement.lstrip().upper().startswith("SELECT") and "bookings" in statement:
            with closing(sqlite3.connect(app.config["DATABASE"])) as reader:
                plan = reader.execute("EXPLAIN QUERY PLAN " + statement, parameters)
                plans.append([row[3] for row in plan])

    event.listen(engine, "after_cursor_execute", capture)
    try:
        require(app.test_client().get(URL, headers=headers))
    finally:
        event.remove(engine, "after_cursor_execute", capture)
    return plans


def concurrent_run(app, headers, resident_id, rounds):
    """Start two real Flask operations together, then undo the test booking via the API."""
    simulation_ms, write_ms, isolated_ms, overlaps = [], [], [], []

    def book():
        return require(
            app.test_client().post(
                "/api/bookings",
                headers=headers,
                json={"request_id": resident_id, "centre_id": 2},
            ),
            201,
        ).get_json()["id"]

    def cancel(booking_id):
        require(
            app.test_client().patch(
                f"/api/bookings/{booking_id}",
                headers=headers,
                json={"status": "cancelled"},
            )
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        for _ in range(rounds):
            booking_id, ms = timed(book)
            isolated_ms.append(ms)
            cancel(booking_id)
            start_gate = Barrier(2, timeout=5)

            def participant(operation):
                start_gate.wait()
                start = perf_counter_ns()
                result = operation()
                return start, perf_counter_ns(), result

            sim = pool.submit(
                participant,
                lambda: require(app.test_client().get(URL, headers=headers)),
            )
            writer = pool.submit(participant, book)
            s0, s1, _ = sim.result(timeout=10)
            w0, w1, booking_id = writer.result(timeout=10)
            simulation_ms.append((s1 - s0) / 1_000_000)
            write_ms.append((w1 - w0) / 1_000_000)
            overlaps.append(min(s1, w1) > max(s0, w0))
            cancel(booking_id)
    return {
        "overlapping_pairs": sum(overlaps),
        "simulator": summary(simulation_ms),
        "booking": summary(write_ms),
        "booking_alone": summary(isolated_ms),
    }


@contextmanager
def django_client(directory, signing_key):
    import django

    os.environ.update(
        DJANGO_DATABASE_PATH=str(directory / "django.sqlite3"),
        DJANGO_SETTINGS_MODULE="config.settings",
        DJANGO_SECRET_KEY=secrets.token_urlsafe(48),
        HEATSHIELD_API_JWT_SECRET=signing_key,
    )
    django.setup()
    from django.contrib.auth.models import Group, User
    from django.core.management import call_command
    from django.db import connections
    from django.test import Client
    from config.api_tokens import VIEWERS_GROUP, REQUEST_VIEWERS_GROUP

    try:
        call_command("migrate", verbosity=0, interactive=False)
        user = User.objects.create(username="fictional-reviewer", is_staff=True)
        user.groups.add(
            *(
                Group.objects.get_or_create(name=name)[0]
                for name in (VIEWERS_GROUP, REQUEST_VIEWERS_GROUP)
            )
        )
        client = Client(HTTP_HOST="localhost")
        client.force_login(user)
        yield client
    finally:
        connections.close_all()


def workspace_run(app, client, rounds):
    from django.test import override_settings
    from werkzeug.serving import make_server, WSGIRequestHandler

    class QuietHandler(WSGIRequestHandler):
        def log_request(self, code="-", size="-"):
            pass

    server = make_server("127.0.0.1", 0, app, request_handler=QuietHandler)
    thread = Thread(target=server.serve_forever)
    thread.start()
    try:
        with override_settings(
            HEATSHIELD_FLASK_API_URL=f"http://127.0.0.1:{server.server_port}"
        ):

            def render():
                return require(client.get("/centres/1/closure-impact/"))

            render()
            samples = []
            for _ in range(rounds):
                result, ms = timed(render)
                samples.append(ms)
        return {"total": summary(samples), "html_bytes": len(result.content)}
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", action="store_true")
    parser.add_argument("--rounds", type=int, default=9)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("Use at least one measured round.")
    key = secrets.token_urlsafe(48)
    print(
        json.dumps(
            {
                "os": platform.platform(),
                "python": platform.python_version(),
                "sqlite": sqlite3.sqlite_version,
                "cpu": platform.processor(),
                "rounds": args.rounds,
            }
        )
    )
    with (
        TemporaryDirectory(prefix="heatshield-108-benchmark-") as folder,
        ExitStack() as stack,
    ):
        directory = Path(folder)
        web = (
            stack.enter_context(django_client(directory, key))
            if args.workspace
            else None
        )
        for profile in PROFILES:
            data = geometry(profile)
            path = directory / f"{profile.name}.sqlite3"
            app = create_app(
                {"TESTING": True, "DATABASE": str(path), "API_JWT_SECRET": key}
            )
            try:
                journal = seed(path, profile, data)
                headers = staff_headers(
                    app,
                    "fictional-benchmark",
                    ["bookings:read", "requests:read", "bookings:write"],
                )
                result = {
                    "profile": profile.name,
                    "journal": journal,
                    "pure": pure_run(data, args.rounds),
                    "flask": flask_run(app, headers, args.rounds),
                }
                if profile.name == "max-bookings-pairs":
                    result["booking_query_plans"] = booking_query_plans(app, headers)
                if profile.name == "work-boundary":
                    result["concurrent"] = concurrent_run(
                        app, headers, profile.bookings + 1, args.rounds
                    )
                if web is not None:
                    result["workspace"] = workspace_run(app, web, args.rounds)
                print(json.dumps(result), flush=True)
            finally:
                app.extensions["heatshield_engine"].dispose()


if __name__ == "__main__":
    main()
