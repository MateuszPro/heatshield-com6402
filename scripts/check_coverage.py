"""Check independent application line/branch metrics, initially provisionally."""

import argparse
import json
from pathlib import Path, PurePosixPath


POLICIES = {
    "backend": ("backend", 98, 96),
    "django": ("frontend", 91, 83),
}


def application_files(repository_root, directory):
    """Keep unexecuted application modules in the denominator, including entrypoints."""
    return {
        path.relative_to(repository_root).as_posix()
        for path in (repository_root / directory).rglob("*.py")
        if not any(part in {"tests", "__pycache__", ".venv"} for part in path.parts)
        and path.name != "tests.py"
        and not path.name.startswith(("test_", "tests_"))
    }


def measure(report, scope, repository_root):
    """Validate coverage scope and aggregate counts, never rounded combined scores."""
    directory, line_floor, branch_floor = POLICIES[scope]
    if report.get("meta", {}).get("branch_coverage") is not True:
        raise ValueError("A branch-enabled coverage JSON report is required.")
    files = report.get("files")
    if not isinstance(files, dict):
        raise ValueError("The coverage report has no file mapping.")
    selected = {}
    for name, entry in files.items():
        name = str(PurePosixPath(name.replace("\\", "/")))
        if name.startswith(directory + "/"):
            if name in selected:
                raise ValueError("Duplicate application paths in coverage report.")
            selected[name] = entry
    expected = application_files(repository_root, directory)
    if not expected or set(selected) != expected:
        raise ValueError(
            "Coverage files do not match the complete application source scope."
        )
    counts = dict.fromkeys(
        ("covered_lines", "num_statements", "covered_branches", "num_branches"), 0
    )
    for entry in selected.values():
        summary = entry.get("summary", {})
        values = {key: summary.get(key) for key in counts}
        if any(type(value) is not int or value < 0 for value in values.values()):
            raise ValueError("Coverage counts must be non-negative integers.")
        if (
            values["covered_lines"] > values["num_statements"]
            or values["covered_branches"] > values["num_branches"]
        ):
            raise ValueError("Covered counts exceed the measured source counts.")
        for key in counts:
            counts[key] += values[key]
    if not counts["num_statements"] or not counts["num_branches"]:
        raise ValueError("Application line and branch denominators must be positive.")
    # Integer comparisons prevent rounding a value below the floor into a pass.
    passed = (
        100 * counts["covered_lines"] >= line_floor * counts["num_statements"]
        and 100 * counts["covered_branches"] >= branch_floor * counts["num_branches"]
    )
    return {
        **counts,
        "line_percent": 100 * counts["covered_lines"] / counts["num_statements"],
        "branch_percent": 100 * counts["covered_branches"] / counts["num_branches"],
        "line_floor": line_floor,
        "branch_floor": branch_floor,
        "passed": passed,
    }


def main(argv=None, *, repository_root=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scope", choices=POLICIES)
    parser.add_argument("report", type=Path)
    parser.add_argument(
        "--enforce",
        action="store_true",
        help="Fail below the floors; enable in CI only after Linux baseline review.",
    )
    args = parser.parse_args(argv)
    root = repository_root or Path(__file__).resolve().parents[1]
    try:
        report = json.loads(args.report.read_text(encoding="utf-8"))
        result = measure(report, args.scope, root)
    except (OSError, ValueError, TypeError, AttributeError) as error:
        print(f"Coverage verification failed: {error}")
        return 2
    mode = "enforced" if args.enforce else "provisional (not a mandatory CI gate)"
    outcome = "PASS" if result["passed"] else "BELOW PROVISIONAL FLOORS"
    print(
        f"{args.scope}: {outcome}; {mode}; "
        f"lines {result['covered_lines']}/{result['num_statements']} "
        f"= {result['line_percent']:.2f}% (floor {result['line_floor']}%); "
        f"branches {result['covered_branches']}/{result['num_branches']} "
        f"= {result['branch_percent']:.2f}% (floor {result['branch_floor']}%)."
    )
    return 1 if args.enforce and not result["passed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
