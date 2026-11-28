"""Check new/adopted Python files while keeping explicit legacy formatting debt.

The baseline is a list of existing files, never a directory exclusion. New files
therefore enter the check automatically, including new migration revisions.
Remove a deferred entry when adopting Ruff formatting for that file.
"""

import json
from pathlib import Path, PurePosixPath
import subprocess
import sys


def baseline_paths(root, baseline):
    """Validate exact, existing repository paths; never accept glob exemptions."""
    if baseline.get("version") != 1:
        raise ValueError("Unsupported formatting baseline version.")
    groups = {}
    for group in ("deferred", "frozen"):
        paths = baseline.get(group)
        if not isinstance(paths, list) or any(not isinstance(p, str) for p in paths):
            raise ValueError(f"Formatting baseline {group} must be a path list.")
        if len(paths) != len(set(paths)):
            raise ValueError(f"Duplicate formatting baseline {group} entries.")
        for name in paths:
            path = PurePosixPath(name)
            if (
                path.is_absolute()
                or ".." in path.parts
                or "\\" in name
                or any(character in name for character in "*?[]:")
                or path.suffix not in (".py", ".pyi")
                or not (root / name).resolve().is_relative_to(root)
                or not (root / name).is_file()
            ):
                raise ValueError(f"Invalid or missing formatting baseline path: {name}")
        groups[group] = set(paths)
    if groups["deferred"] & groups["frozen"]:
        raise ValueError("A formatting baseline path belongs to two groups.")
    return groups["deferred"], groups["frozen"]


def report_paths(root, output, returncode):
    """Fail closed for scanner errors or unexpected report entries."""
    if returncode not in (0, 1):
        raise ValueError("Ruff formatting scan failed; no passing result is available.")
    reports = json.loads(output)
    if not isinstance(reports, list):
        raise ValueError("Ruff formatting report must be a list.")
    paths = set()
    for report in reports:
        if not isinstance(report, dict) or report.get("code") != "unformatted":
            raise ValueError("Ruff returned an unexpected formatting diagnostic.")
        filename = report.get("filename")
        if not isinstance(filename, str):
            raise ValueError("Ruff formatting diagnostic has no filename.")
        path = Path(filename).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError("Ruff formatting diagnostic is outside the repository.")
        paths.add(path.relative_to(root).as_posix())
    if (returncode == 0) != (not paths):
        raise ValueError("Ruff formatting exit status disagrees with its report.")
    return paths


def check(root):
    """Run the formatter once, checking every file outside the reviewed debt."""
    root = root.resolve()
    try:
        baseline = json.loads(
            (root / "quality/formatting-baseline.json").read_text(encoding="utf-8")
        )
        if not isinstance(baseline, dict):
            raise ValueError("Formatting baseline must be an object.")
        deferred, frozen = baseline_paths(root, baseline)
        # The current interpreter and fixed module/arguments avoid shell/PATH
        # command interpretation. Ruff discovers files under this repository.
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "ruff",
                "format",
                "--check",
                "--no-cache",
                "--output-format",
                "json",
                ".",
            ],
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        unformatted = report_paths(root, result.stdout, result.returncode)
    except (OSError, ValueError) as error:
        print(f"Formatting check failed: {error}", file=sys.stderr)
        return 2
    new_findings = unformatted - deferred - frozen
    stale_entries = deferred - unformatted
    for path in sorted(new_findings):
        print(f"Formatting required: {path}")
    for path in sorted(stale_entries):
        print(f"Remove adopted file from formatting baseline: {path}")
    if new_findings or stale_entries:
        return 1
    print(
        "Formatting passed for all new/adopted files; "
        f"{len(deferred)} legacy files deferred, {len(frozen)} released revisions frozen."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(check(Path(__file__).resolve().parents[1]))
