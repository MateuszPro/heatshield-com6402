"""Protect the implemented-index benchmark against misleading comparisons."""

import pytest

from backend.heatshield_api import create_app
from booking_index_helpers import (
    INDEX_DEFINITIONS, copy_database, inspect_experiment_pair,
    inspection_connection, remove_new_indexes_from_baseline,
)


@pytest.fixture
def pair(app, db_path, tmp_path, authorised_client, make_request):
    make_request(resident_name="Fictional Index Comparison Resident")
    baseline, candidate = tmp_path / "baseline.sqlite3", tmp_path / "candidate.sqlite3"
    copy_database(db_path, candidate)
    copy_database(candidate, baseline)
    remove_new_indexes_from_baseline(baseline)
    return baseline, candidate


def inspect_pair(paths):
    baseline, candidate = paths
    with inspection_connection(baseline) as left, inspection_connection(candidate) as right:
        return inspect_experiment_pair(left, right)


def test_candidate_passes_normal_startup_but_pre_index_control_is_rejected(app, pair):
    baseline, candidate = pair
    inspections = inspect_pair(pair)
    assert inspections["only_removed_indexes"] == list(INDEX_DEFINITIONS)
    candidate_before, baseline_before = candidate.read_bytes(), baseline.read_bytes()
    reopened = create_app({**app.config, "DATABASE": str(candidate)})
    reopened.extensions["heatshield_engine"].dispose()
    with pytest.raises(RuntimeError, match="incompatible or incomplete"):
        create_app({**app.config, "DATABASE": str(baseline)})
    assert candidate.read_bytes() == candidate_before
    assert baseline.read_bytes() == baseline_before
    inspect_pair(pair)


def test_comparison_rejects_identical_indexed_copies_instead_of_reporting_no_op(pair, tmp_path):
    _baseline, candidate = pair
    identical = tmp_path / "identical.sqlite3"
    copy_database(candidate, identical)
    with pytest.raises(AssertionError, match="no-op comparison"):
        inspect_pair((identical, candidate))


@pytest.mark.parametrize("sql, message", [
    ("DROP INDEX idx_audit_logs_staff", "Index difference"),
    ("UPDATE support_requests SET priority='high'", "Business records or storage types differ"),
    ("UPDATE sqlite_sequence SET seq=1000 WHERE name='support_requests'", "Autoincrement metadata differs"),
], ids=["existing-index-removed", "business-record-changed", "sequence-changed"])
def test_comparison_rejects_changes_beyond_the_three_indexes(pair, sql, message):
    baseline, _candidate = pair
    with inspection_connection(baseline) as db, db:
        db.execute(sql)
    with pytest.raises(AssertionError, match=message):
        inspect_pair(pair)


@pytest.mark.parametrize("replacement", [None, "CREATE INDEX idx_bookings_active_centre ON bookings(centre_id)"],
                         ids=["missing-candidate-index", "wrong-partial-predicate"])
def test_comparison_rejects_missing_or_incorrect_orm_candidate_index(pair, replacement):
    _baseline, candidate = pair
    with inspection_connection(candidate) as db, db:
        db.execute("DROP INDEX idx_bookings_active_centre")
        if replacement:
            db.execute(replacement)
    with pytest.raises(AssertionError, match="idx_bookings_active_centre"):
        inspect_pair(pair)
