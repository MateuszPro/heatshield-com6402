"""Exercise the implemented indexes together using SQL from real API calls.

The baseline omits only the three new indexes on an identical temporary copy.
Timings belong in the reproducible benchmark;
automated assertions concern results and structural query-plan properties.
"""

import pytest

from booking_index_helpers import (
    INDEX_DEFINITIONS, assert_integrity, business_snapshot, explain,
    inspect_experiment_pair, inspection_connection, prepare_experiment, rows_for_comparison,
)


@pytest.fixture(params=[0, 2], ids=["active-heavy", "history-heavy"])
def workload(tmp_path, request):
    return prepare_experiment(tmp_path, history_per_request=request.param)


@pytest.mark.parametrize("analysed", [False, True], ids=["without-statistics", "with-statistics"])
def test_combined_indexes_preserve_results_and_benefit_captured_queries(workload, analysed):
    baseline_path, candidate_path, queries = workload
    with inspection_connection(baseline_path) as baseline, inspection_connection(candidate_path) as candidate:
        inspect_experiment_pair(baseline, candidate)
        original = business_snapshot(baseline)
        assert business_snapshot(candidate) == original
        baseline_indexes = {row[1] for row in baseline.execute("PRAGMA index_list(bookings)")}
        candidate_indexes = {row[1] for row in candidate.execute("PRAGMA index_list(bookings)")}
        assert candidate_indexes - baseline_indexes == set(INDEX_DEFINITIONS)
        assert baseline_indexes <= candidate_indexes
        if analysed:
            for db in (baseline, candidate):
                with db:
                    db.execute("ANALYZE")

        used = set()
        for query in queries:
            assert rows_for_comparison(candidate, query) == rows_for_comparison(baseline, query), query["name"]
            before, after = explain(baseline, query), explain(candidate, query)
            # Whole EQP strings are SQLite-version-dependent. Detect newly
            # introduced sorting/automatic indexes rather than freezing a plan.
            for extra_work in ("TEMP B-TREE FOR ORDER BY", "AUTOMATIC"):
                assert sum(extra_work in step for step in after) <= sum(
                    extra_work in step for step in before
                ), (query["name"], before, after)
            source, sql = query["source"], query["sql"].lower()
            expected = None
            if source == "request_history":
                expected = "idx_bookings_request"
                assert query["parameters"] == (101,) and "?" in sql
            elif source == "reassignment_queue":
                expected = "idx_bookings_reassignment"
            elif source in ("centre_list", "centre_detail"):
                expected = "idx_bookings_active_centre"
                assert "active" in query["parameters"] and "?" in sql
            elif source in ("create_cold", "create_hot") and "count(bookings.id)" in sql:
                expected = "idx_bookings_active_centre"
                assert query["parameters"] == (42 if source == "create_cold" else 1, "active")
            elif source == "closure" and "from bookings" in sql:
                expected = "idx_bookings_active_centre"
                assert query["parameters"] == (42, "active")
            if expected:
                assert any(expected in step for step in after), (query["name"], after)
                used.add(source)

        assert used == {
            "request_history", "reassignment_queue", "centre_list", "centre_detail",
            "create_cold", "create_hot", "closure",
        }, "Every intended application query must actually be captured and checked."
        for db in (baseline, candidate):
            assert business_snapshot(db) == original
            assert_integrity(db)
