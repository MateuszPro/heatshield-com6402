"""Coverage gates must use complete source scopes and independent exact counts."""

import json

import pytest

from scripts.check_coverage import main, measure


def coverage_report(tmp_path, lines=98, branches=96):
    (tmp_path / "backend").mkdir()
    (tmp_path / "backend" / "application.py").write_text("pass\n", encoding="utf-8")
    return {
        "meta": {"branch_coverage": True},
        "files": {
            "backend/application.py": {
                "summary": {
                    "covered_lines": lines,
                    "num_statements": 100,
                    "covered_branches": branches,
                    "num_branches": 100,
                    # Deliberately misleading; this is never a line/branch metric.
                    "percent_covered": 100,
                }
            }
        },
    }


@pytest.mark.parametrize("lines,branches", [(100, 95), (97, 100)])
def test_each_metric_must_meet_its_own_floor(tmp_path, lines, branches):
    report = coverage_report(tmp_path, lines, branches)
    result = measure(report, "backend", tmp_path)
    assert result["passed"] is False
    assert result["line_percent"] == lines
    assert result["branch_percent"] == branches


def test_exact_floors_pass_but_rounding_cannot_promote_a_failure(tmp_path):
    report = coverage_report(tmp_path)
    assert measure(report, "backend", tmp_path)["passed"] is True
    summary = report["files"]["backend/application.py"]["summary"]
    summary.update(covered_lines=97999, num_statements=100000)
    result = measure(report, "backend", tmp_path)
    assert f"{result['line_percent']:.2f}" == "98.00"
    assert result["passed"] is False


def test_new_unmeasured_application_module_cannot_shrink_the_scope(tmp_path):
    report = coverage_report(tmp_path)
    (tmp_path / "backend" / "new_service.py").write_text("pass\n", encoding="utf-8")
    with pytest.raises(ValueError, match="complete application source scope"):
        measure(report, "backend", tmp_path)


def test_counts_are_weighted_and_platform_paths_are_normalised(tmp_path):
    report = coverage_report(tmp_path, lines=100, branches=100)
    (tmp_path / "backend" / "small.py").write_text("pass\n", encoding="utf-8")
    report["files"]["backend\\small.py"] = {
        "summary": {
            "covered_lines": 0,
            "num_statements": 1,
            "covered_branches": 0,
            "num_branches": 2,
        }
    }
    (tmp_path / "backend" / "test_fixture.py").write_text("pass\n", encoding="utf-8")
    report["files"]["scripts/maintenance.py"] = {"summary": {}}
    result = measure(report, "backend", tmp_path)
    assert result["covered_lines"] == 100
    assert result["num_statements"] == 101
    assert result["num_branches"] == 102
    assert result["passed"] is True


@pytest.mark.parametrize("invalid", [True, -1, 101, "98", None])
def test_invalid_coverage_counts_fail_closed(tmp_path, invalid):
    report = coverage_report(tmp_path)
    report["files"]["backend/application.py"]["summary"]["covered_lines"] = invalid
    with pytest.raises(ValueError):
        measure(report, "backend", tmp_path)


def test_line_only_measurement_is_not_branch_coverage(tmp_path):
    report = coverage_report(tmp_path)
    report["meta"]["branch_coverage"] = False
    with pytest.raises(ValueError, match="branch-enabled"):
        measure(report, "backend", tmp_path)


def test_provisional_reporting_and_opt_in_enforcement_are_explicit(tmp_path, capsys):
    report = coverage_report(tmp_path, branches=90)
    path = tmp_path / "coverage.json"
    path.write_text(json.dumps(report), encoding="utf-8")
    assert main(["backend", str(path)], repository_root=tmp_path) == 0
    assert "BELOW PROVISIONAL FLOORS" in capsys.readouterr().out
    assert main(["backend", str(path), "--enforce"], repository_root=tmp_path) == 1
    path.write_text("{}", encoding="utf-8")
    assert main(["backend", str(path)], repository_root=tmp_path) == 2
