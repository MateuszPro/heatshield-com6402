"""Run explicitly: python -B tests/benchmark_booking_indexes.py.

This is an optional experiment, not a timing-sensitive pytest test. All databases
and JSON output are created in a new system temporary directory and retained for
inspection. No database path is accepted from the command line.
"""

import argparse
import hashlib
import json
import platform
import sqlite3
import statistics
import sys
import tempfile
import textwrap
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# Standalone execution must establish the repository import path first.
import sqlalchemy  # noqa: E402

from booking_index_helpers import (  # noqa: E402
    BUSINESS_TABLES, INDEX_DEFINITIONS, NOW, business_snapshot,
    explain, inspect_experiment_pair, inspection_connection, prepare_experiment,
    rows_for_comparison,
)


def connection_settings(db):
    """Record runtime planner settings; unavailable QPSG inspection is explicit."""
    settings = {name: db.execute(f"PRAGMA {name}").fetchall() for name in (
        "journal_mode", "synchronous", "cache_size", "page_size", "automatic_index",
        "foreign_keys", "compile_options",
    )}
    qpsg = getattr(sqlite3, "SQLITE_DBCONFIG_ENABLE_QPSG", None)
    settings["qpsg_enabled"] = db.getconfig(qpsg) if qpsg is not None and hasattr(db, "getconfig") else None
    return settings


def paired_measurement(left, right, operation, rounds, warmups):
    for _ in range(warmups):
        operation(left)
        operation(right)
    samples = [[], []]
    for round_id in range(rounds):
        for index in ((0, 1) if round_id % 2 == 0 else (1, 0)):
            started = time.perf_counter_ns()
            operation((left, right)[index])
            samples[index].append((time.perf_counter_ns() - started) / 1_000_000)
    return {
        "baseline_median_ms": statistics.median(samples[0]),
        "candidate_median_ms": statistics.median(samples[1]),
        "baseline_samples_ms": samples[0], "candidate_samples_ms": samples[1],
    }


def allocated_bytes(db):
    return db.execute("PRAGMA page_size").fetchone()[0] * (
        db.execute("PRAGMA page_count").fetchone()[0]
        - db.execute("PRAGMA freelist_count").fetchone()[0]
    )


def write_measurements(left, right, rounds, warmups):
    """Isolate maintenance costs; every timed batch rolls back completely."""
    available = left.execute(
        "SELECT id FROM support_requests WHERE category='cooling_space' "
        "AND status IN ('open','in_progress') AND deleted_at IS NULL "
        "AND NOT EXISTS (SELECT 1 FROM bookings WHERE request_id=support_requests.id "
        "AND status='active') ORDER BY id LIMIT 200"
    ).fetchall()
    active = left.execute("SELECT id FROM bookings WHERE status='active' ORDER BY id LIMIT 200").fetchall()
    flagged = left.execute(
        "SELECT id FROM bookings WHERE status='active' AND needs_reassignment=1 "
        "AND centre_id != 2 ORDER BY id LIMIT 200"
    ).fetchall()
    work = {
        "insert_active": (
            "INSERT INTO bookings (request_id,centre_id,status,needs_reassignment,created_at,updated_at) "
            "VALUES (?,2,'active',0,?,?)", [(row[0], NOW, NOW) for row in available],
        ),
        "cancel_active": ("UPDATE bookings SET status='cancelled',needs_reassignment=0 WHERE id=?", active),
        "reassign_flagged": ("UPDATE bookings SET centre_id=2,needs_reassignment=0 WHERE id=?", flagged),
    }
    results = {}
    for name, (sql, parameters) in work.items():
        assert parameters
        def operation(db):
            db.execute("BEGIN IMMEDIATE")
            try:
                db.executemany(sql, parameters)
            finally:
                db.rollback()
        results[name] = {
            "rows": len(parameters), "sql": sql,
            "parameters": parameters,
            **paired_measurement(left, right, operation, rounds, warmups),
        }
    return results


def run_profile(directory, request_count, history_per_request, rounds, warmups):
    baseline_path, candidate_path, queries = prepare_experiment(directory, request_count, history_per_request)
    with inspection_connection(baseline_path) as left, inspection_connection(candidate_path) as right:
        # Independently inspect both stored schemas before collecting timings.
        # The candidate must have the real ORM indexes; the baseline differs
        # only by removal of the three approved indexes from a temporary copy.
        schema_inspections = inspect_experiment_pair(left, right)
        baseline_settings, candidate_settings = connection_settings(left), connection_settings(right)
        assert baseline_settings == candidate_settings, "Planner settings must match across the comparison."
        original = business_snapshot(left)
        assert business_snapshot(right) == original
        record = {
            "request_count": request_count, "history_per_request": history_per_request,
            "schema_inspections_before_measurement": schema_inspections,
            "counts": {table: len(original[table]) for table in BUSINESS_TABLES},
            "booking_distribution": left.execute(
                "SELECT status,needs_reassignment,count(*) FROM bookings GROUP BY status,needs_reassignment"
            ).fetchall(),
            "request_distribution": left.execute(
                "SELECT category,status,deleted_at IS NOT NULL,count(*) FROM support_requests "
                "GROUP BY category,status,deleted_at IS NOT NULL"
            ).fetchall(),
            "settings": baseline_settings,
            "candidate_settings": candidate_settings,
            "baseline_indexes": left.execute(
                "SELECT name,sql FROM sqlite_schema WHERE type='index' ORDER BY name"
            ).fetchall(),
            "candidate_indexes": right.execute(
                "SELECT name,sql FROM sqlite_schema WHERE type='index' ORDER BY name"
            ).fetchall(),
            "baseline_allocated_bytes": allocated_bytes(left),
            "candidate_extra_allocated_bytes": allocated_bytes(right) - allocated_bytes(left),
            "queries": queries, "phases": {},
        }
        result_checks, ordering_checks = [], []
        for phase in ("unanalysed", "analysed"):
            if phase == "analysed":
                for db in (left, right):
                    with db:
                        db.execute("ANALYZE")
            measurements = {}
            for query in queries:
                expected = rows_for_comparison(left, query)
                matches = rows_for_comparison(right, query) == expected
                assert matches, query["name"]
                result_checks.append(matches)
                if query["ordered"]:
                    ordering_checks.append(matches)
                def operation(db):
                    db.execute(query["sql"], query["parameters"]).fetchall()
                measurements[query["name"]] = {
                    "rows": len(expected), "baseline_plan": explain(left, query),
                    "candidate_plan": explain(right, query),
                    **paired_measurement(left, right, operation, rounds, warmups),
                }
            record["phases"][phase] = measurements
        record["writes_after_analyse"] = write_measurements(left, right, rounds, warmups)
        database_checks = {}
        for name, db in (("baseline", left), ("candidate", right)):
            records_match = business_snapshot(db) == original
            integrity = db.execute("PRAGMA integrity_check").fetchall()
            foreign_key_errors = db.execute("PRAGMA foreign_key_check").fetchall()
            assert db.execute("PRAGMA foreign_keys").fetchone() == (1,)
            assert records_match and integrity == [("ok",)] and not foreign_key_errors
            database_checks[name] = {
                "records_preserved": records_match,
                "integrity_check": [row[0] for row in integrity],
                "foreign_key_violations": len(foreign_key_errors),
            }
        record["verification"] = {
            "all_query_results_equal": all(result_checks),
            "query_result_comparisons": len(result_checks),
            "ordered_results_equal": all(ordering_checks),
            "ordered_result_comparisons": len(ordering_checks),
            "all_business_records_preserved": all(check["records_preserved"] for check in database_checks.values()),
            "integrity_check": database_checks["candidate"]["integrity_check"][0],
            "foreign_key_violations": sum(check["foreign_key_violations"] for check in database_checks.values()),
            "databases": database_checks,
        }
        return record


def terminal_report(output, phase="unanalysed"):
    """Render live measurements, complete observed plans and all-profile checks."""
    profiles = output["profiles"]
    profile = max(
        (item for item in profiles if item["history_per_request"] > 0),
        key=lambda item: item["request_count"],
    )
    stats = "without ANALYZE" if phase == "unanalysed" else "with ANALYZE"
    lines = [
        f"HeatShield live booking benchmark | SQLite {output['sqlite']}",
        f"Per query, per side, per statistics regime: {output['warmups']} warm-ups; "
        f"{output['rounds']} measured executions.",
        "Datasets: requests / centres / bookings / audit records / duplicate reviews / AI suggestions",
    ]
    for number, item in enumerate(profiles, 1):
        counts = item["counts"]
        sizes = " / ".join(f"{counts[table]:,}" for table in (
            "support_requests", "cooling_centres", "bookings", "audit_logs", "duplicate_reviews", "ai_suggestions",
        ))
        lines.append(f"  D{number} (history/request={item['history_per_request']}): {sizes}")
    lines.extend([
        f"Detailed results: D{profiles.index(profile) + 1}, {stats}; medians; ratio=before/after (>1 faster).",
        "Query                 Before ms   After ms   Ratio   Observed plan: before -> after",
    ])
    plans = {}
    def plan_id(steps):
        key = tuple(steps)
        if key not in plans:
            plans[key] = f"P{len(plans) + 1}"
        return plans[key]

    rows = (
        ("Request history", "request_history", None),
        ("Capacity ordinary", "create_cold", "count(bookings.id)"),
        ("Capacity hot", "create_hot", "count(bookings.id)"),
        ("Centre availability", "centre_list", None),
        ("Closure selection", "closure", "from bookings"),
        ("Reassignment queue", "reassignment_queue", None),
        ("Unfiltered bookings", "unfiltered_bookings", None),
        ("Booking totals", "report", "from bookings"),
    )
    for label, source, fragment in rows:
        matches = [query for query in profile["queries"] if query["source"] == source
                   and (fragment is None or fragment in query["sql"].lower())]
        assert len(matches) == 1, (label, matches)
        result = profile["phases"][phase][matches[0]["name"]]
        before, after = result["baseline_median_ms"], result["candidate_median_ms"]
        lines.append(
            f"{label:<21} {before:>9.3f} {after:>10.3f} {before / after:>7.2f}x   "
            f"{plan_id(result['baseline_plan'])} -> {plan_id(result['candidate_plan'])}"
        )
    for steps, name in plans.items():
        lines.extend(textwrap.wrap("; ".join(steps), width=100, initial_indent=f"{name}: ", subsequent_indent="    "))
    lines.append("Write batches after ANALYZE: include rollback; exclude durable commit/API/audit costs.")
    for name, label in (("insert_active", "Insert active"), ("cancel_active", "Cancel active"),
                        ("reassign_flagged", "Reassign flagged")):
        result = profile["writes_after_analyse"][name]
        before, after = result["baseline_median_ms"], result["candidate_median_ms"]
        overhead = (after / before - 1) * 100
        lines.append(f"  {label:<17} {result['rows']:>3} rows: {before:>7.3f} -> {after:>7.3f} ms "
                     f"({before / after:.2f}x; {overhead:+.1f}% time)")
    lines.append("Allocated storage before -> after (KiB; physical files may retain free pages):")
    for number, item in enumerate(profiles, 1):
        before = item["baseline_allocated_bytes"]
        extra = item["candidate_extra_allocated_bytes"]
        lines.append(f"  D{number}: {before / 1024:,.0f} -> {(before + extra) / 1024:,.0f} "
                     f"({extra / 1024:+,.0f} KiB; {extra / before * 100:+.2f}%)")
    verifications = [item["verification"] for item in profiles]
    assert all(check["all_query_results_equal"] and check["ordered_results_equal"]
               and check["all_business_records_preserved"] for check in verifications)
    databases = [db for check in verifications for db in check["databases"].values()]
    assert all(db["records_preserved"] and db["integrity_check"] == ["ok"]
               and db["foreign_key_violations"] == 0 for db in databases)
    comparisons = sum(check["query_result_comparisons"] for check in verifications)
    ordered = sum(check["ordered_result_comparisons"] for check in verifications)
    violations = sum(db["foreign_key_violations"] for db in databases)
    lines.extend([
        f"Checks: {comparisons} result comparisons equal; {ordered} ordered comparisons equal.",
        f"All {len(databases)} databases: records preserved, integrity OK, foreign-key violations={violations}.",
        f"Total benchmark: {output['elapsed_seconds']:.2f} s (setup + measurements + checks; excludes report rendering).",
        "Temporary DBs only. Reads measure SQL + full fetch, not HTTP latency. Full evidence saved separately.",
    ])
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request-counts", nargs="+", type=int, default=[5000, 50000])
    parser.add_argument("--rounds", type=int, default=9)
    parser.add_argument("--warmups", type=int, default=3)
    parser.add_argument("--report-phase", choices=("unanalysed", "analysed"), default="unanalysed",
                        help="Choose which statistics regime from this execution to show in detail.")
    args = parser.parse_args()
    if min(args.request_counts) < 1000 or args.rounds < 3 or args.warmups < 1:
        parser.error("Use at least 1000 requests, 3 rounds and 1 warm-up.")
    if len(set(args.request_counts)) != len(args.request_counts):
        parser.error("Request counts must be distinct so each profile has its own directory.")
    started = time.perf_counter()
    directory = Path(tempfile.mkdtemp(prefix="heatshield-three-index-benchmark-"))
    source_paths = [
        Path(__file__), Path(__file__).with_name("booking_index_helpers.py"),
        ROOT / "backend/heatshield_api/models.py", ROOT / "backend/heatshield_api/db.py",
        *sorted((ROOT / "backend/heatshield_api/services").glob("*.py")),
        *sorted((ROOT / "backend/heatshield_api/routes").glob("*.py")),
    ]
    output = {
        "python": sys.version, "sqlite": sqlite3.sqlite_version,
        "sqlalchemy": sqlalchemy.__version__, "platform": platform.platform(),
        "rounds": args.rounds, "warmups": args.warmups,
        "index_definitions": INDEX_DEFINITIONS,
        "method": "Actual ORM candidate; baseline copy minus only the three approved indexes; "
                  "both schemas independently inspected; actual API SQL and DBAPI bindings; full fetch; alternating paired "
                  "executions; statistics phases separate; writes include rollback, exclude durable commit/API/audit costs.",
        "source_sha256": {str(path.relative_to(ROOT)).replace('\\', '/'): hashlib.sha256(path.read_bytes()).hexdigest()
                          for path in source_paths},
        "profiles": [],
    }
    profiles = [(count, 2) for count in args.request_counts] + [(min(args.request_counts), 0)]
    for count, history in profiles:
        profile_dir = directory / f"requests-{count}-history-{history}"
        profile_dir.mkdir()
        output["profiles"].append(run_profile(profile_dir, count, history, args.rounds, args.warmups))
        (directory / "results.json").write_text(json.dumps(output, indent=2) + "\n", encoding="utf-8")
        print(f"Verified {count} requests, {history} historical bookings per request", flush=True)
    output["elapsed_seconds"] = time.perf_counter() - started
    (directory / "results.json").write_text(json.dumps(output, indent=2) + "\n", encoding="utf-8")
    print(f"Evidence: {directory / 'results.json'}", flush=True)
    report = terminal_report(output, args.report_phase)
    print(report, end="", flush=True)


if __name__ == "__main__":
    main()
