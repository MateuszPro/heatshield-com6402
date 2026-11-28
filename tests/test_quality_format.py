"""The incremental formatting gate must reject new debt and scanner failures."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import check_format


def configure(tmp_path, monkeypatch, *, deferred=(), frozen=(), findings=(), code=None):
    paths = set(deferred) | set(frozen) | set(findings)
    for name in paths:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x= 1\n", encoding="utf-8")
    (tmp_path / "quality").mkdir(exist_ok=True)
    (tmp_path / "quality/formatting-baseline.json").write_text(
        json.dumps({"version": 1, "deferred": list(deferred), "frozen": list(frozen)}),
        encoding="utf-8",
    )
    output = json.dumps(
        [{"code": "unformatted", "filename": str(tmp_path / p)} for p in findings]
    )
    result = SimpleNamespace(
        stdout=output, returncode=bool(findings) if code is None else code
    )

    def run(arguments, **options):
        assert arguments[1:4] == ["-m", "ruff", "format"]
        assert Path(arguments[0]).is_absolute()
        assert arguments[-1] == "."
        assert options["cwd"] == tmp_path
        assert "shell" not in options
        assert options["encoding"] == "utf-8"
        return result

    monkeypatch.setattr(check_format.subprocess, "run", run)
    return result


def test_new_file_and_new_migration_cannot_inherit_existing_exemptions(
    tmp_path, monkeypatch, capsys
):
    configure(
        tmp_path,
        monkeypatch,
        deferred=("backend/legacy.py",),
        frozen=("db_migrations/versions/hs_0001.py",),
        findings=(
            "backend/legacy.py",
            "db_migrations/versions/hs_0001.py",
            "backend/new.py",
            "db_migrations/versions/new_revision.py",
        ),
    )
    assert check_format.check(tmp_path) == 1
    output = capsys.readouterr().out
    assert "Formatting required: backend/new.py" in output
    assert "Formatting required: db_migrations/versions/new_revision.py" in output
    assert "Formatting required: backend/legacy.py" not in output


def test_only_exact_reviewed_formatting_debt_is_accepted(tmp_path, monkeypatch):
    configure(
        tmp_path,
        monkeypatch,
        deferred=("backend/legacy.py",),
        frozen=("db_migrations/versions/hs_0001.py",),
        findings=("backend/legacy.py", "db_migrations/versions/hs_0001.py"),
    )
    assert check_format.check(tmp_path) == 0


def test_adopted_file_must_leave_the_debt_baseline(tmp_path, monkeypatch, capsys):
    configure(tmp_path, monkeypatch, deferred=("backend/adopted.py",))
    assert check_format.check(tmp_path) == 1
    assert "Remove adopted file" in capsys.readouterr().out


def test_missing_debt_file_is_not_silently_retained(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch, deferred=("backend/missing.py",))
    (tmp_path / "backend/missing.py").unlink()
    assert check_format.check(tmp_path) == 2


@pytest.mark.parametrize("path", ["../outside.py", "backend/*.py", "C:/outside.py"])
def test_baseline_rejects_paths_that_could_exempt_unreviewed_files(tmp_path, path):
    with pytest.raises(ValueError, match="Invalid or missing"):
        check_format.baseline_paths(
            tmp_path, {"version": 1, "deferred": [path], "frozen": []}
        )


@pytest.mark.parametrize("code", [2, -1])
def test_scanner_errors_cannot_be_reported_as_a_pass(tmp_path, monkeypatch, code):
    configure(tmp_path, monkeypatch, code=code)
    assert check_format.check(tmp_path) == 2


@pytest.mark.parametrize("output", ["not JSON", "{}", '[{"code": "syntax-error"}]'])
def test_invalid_scanner_reports_cannot_be_reported_as_a_pass(
    tmp_path, monkeypatch, output
):
    result = configure(tmp_path, monkeypatch)
    result.stdout = output
    assert check_format.check(tmp_path) == 2


def test_scanner_exit_status_must_match_report(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch, findings=("backend/new.py",), code=0)
    assert check_format.check(tmp_path) == 2
