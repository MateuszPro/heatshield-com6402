"""Security exceptions must remain exact and must never hide new findings."""

from copy import deepcopy
import hashlib

import pytest

from scripts.check_security import (
    review_findings,
    scan_sources,
    source_digest,
    source_files,
)


@pytest.fixture
def reviewed_scan(tmp_path):
    path = tmp_path / "scripts" / "fictional.py"
    path.parent.mkdir()
    path.write_text("# Reviewed local command\nimport subprocess\n", encoding="utf-8")
    finding = {
        "path": "scripts/fictional.py",
        "line": 2,
        "rule": "B404",
        "severity": "LOW",
        "confidence": "HIGH",
        "code_sha256": hashlib.sha256(b"import subprocess").hexdigest(),
    }
    scan = {
        "bandit_version": "test-version",
        "files_scanned": 1,
        "scan_errors": 0,
        "discovery_complete": True,
        "findings": [finding],
    }
    baseline = {
        "schema_version": 1,
        "bandit_version": "test-version",
        "files": {
            finding["path"]: {
                "source_sha256": source_digest(path),
                "reason": "Fictional fixture for exact exception matching.",
            }
        },
        "findings": [{**finding, "reason": "Reviewed import used by a fixed command."}],
    }
    return path, scan, baseline


def test_exact_reviewed_finding_is_accepted_across_checkout_newlines(
    tmp_path, reviewed_scan
):
    path, scan, baseline = reviewed_scan
    assert review_findings(tmp_path, scan, baseline) == []
    path.write_bytes(
        path.read_text(encoding="utf-8").replace("\n", "\r\n").encode("utf-8")
    )
    assert review_findings(tmp_path, scan, baseline) == []


def test_changed_surrounding_safeguards_invalidate_the_exception(
    tmp_path, reviewed_scan
):
    path, scan, baseline = reviewed_scan
    path.write_text("# Different command policy\nimport subprocess\n", encoding="utf-8")
    problems = review_findings(tmp_path, scan, baseline)
    assert any("Reviewed source changed" in problem for problem in problems)


@pytest.mark.parametrize(
    "field,value",
    [
        ("path", "scripts/another.py"),
        ("line", 12),
        ("rule", "B603"),
        ("severity", "HIGH"),
        ("confidence", "MEDIUM"),
        ("code_sha256", "changed-code"),
    ],
)
def test_changed_or_relocated_findings_require_review(
    tmp_path, reviewed_scan, field, value
):
    _path, scan, baseline = reviewed_scan
    scan["findings"][0][field] = value
    problems = review_findings(tmp_path, scan, baseline)
    assert any("Unreviewed" in problem for problem in problems)
    assert any("Stale exception" in problem for problem in problems)


def test_an_additional_identical_finding_cannot_reuse_an_exception(
    tmp_path, reviewed_scan
):
    _path, scan, baseline = reviewed_scan
    scan["findings"].append(deepcopy(scan["findings"][0]))
    assert any("Unreviewed" in p for p in review_findings(tmp_path, scan, baseline))


def test_removed_findings_require_removing_stale_exceptions(tmp_path, reviewed_scan):
    _path, scan, baseline = reviewed_scan
    scan["findings"] = []
    assert any(
        "Stale exception" in p for p in review_findings(tmp_path, scan, baseline)
    )


@pytest.mark.parametrize(
    "field,value",
    [
        ("bandit_version", "different-version"),
        ("scan_errors", 1),
        ("discovery_complete", False),
        ("files_scanned", 0),
    ],
)
def test_incomplete_or_changed_scanner_execution_cannot_pass(
    tmp_path, reviewed_scan, field, value
):
    _path, scan, baseline = reviewed_scan
    scan[field] = value
    assert review_findings(tmp_path, scan, baseline)


@pytest.mark.parametrize("location", ["file", "finding"])
def test_each_exception_needs_a_review_justification(tmp_path, reviewed_scan, location):
    _path, scan, baseline = reviewed_scan
    reviewed = (
        baseline["files"]["scripts/fictional.py"]
        if location == "file"
        else baseline["findings"][0]
    )
    reviewed["reason"] = ""
    assert review_findings(tmp_path, scan, baseline)


def test_new_application_and_maintenance_modules_are_discovered(tmp_path):
    expected = []
    for scope in ("backend", "frontend", "scripts", "db_migrations"):
        directory = tmp_path / scope
        directory.mkdir()
        path = directory / "new_component.py"
        path.write_text("value = 1\n", encoding="utf-8")
        expected.append(path)
    (tmp_path / "frontend" / "tests.py").write_text("", encoding="utf-8")
    (tmp_path / "frontend" / "tests_security.py").write_text("", encoding="utf-8")
    assert source_files(tmp_path) == sorted(expected)


def test_real_scan_does_not_allow_nosec_comments_to_bypass_review(tmp_path):
    path = tmp_path / "backend" / "component.py"
    path.parent.mkdir()
    path.write_text("import subprocess  # nosec B404\n", encoding="utf-8")
    scan = scan_sources(tmp_path)
    assert scan["scan_errors"] == 0
    assert [finding["rule"] for finding in scan["findings"]] == ["B404"]


def test_real_scan_reports_invalid_python_as_incomplete(tmp_path):
    path = tmp_path / "backend" / "component.py"
    path.parent.mkdir()
    path.write_text("def broken(:\n", encoding="utf-8")
    scan = scan_sources(tmp_path)
    assert scan["scan_errors"] > 0
