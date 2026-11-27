"""Run every Bandit rule and require exact, reviewed security exceptions."""

import argparse
from collections import Counter
import hashlib
from importlib.metadata import version
import json
import logging
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCOPES = ("backend", "frontend", "scripts", "db_migrations")
BASELINE = ROOT / "quality" / "bandit-baseline.json"
IDENTITY_FIELDS = (
    "path",
    "line",
    "rule",
    "severity",
    "confidence",
    "code_sha256",
)


def source_digest(path):
    """Ignore checkout newline differences, but preserve every source character."""
    return hashlib.sha256(path.read_text(encoding="utf-8").encode("utf-8")).hexdigest()


def source_files(root):
    """Include future modules in every application and maintenance source tree."""
    return sorted(
        path
        for scope in SCOPES
        for path in (root / scope).rglob("*.py")
        if "tests" not in path.relative_to(root).parts
        and path.name != "tests.py"
        and not path.name.startswith(("test_", "tests_"))
    )


class _ScanErrors(logging.Handler):
    def __init__(self):
        super().__init__(logging.ERROR)
        self.count = 0

    def emit(self, record):
        self.count += 1


def scan_sources(root):
    # Bandit is a development dependency; importing this module alone is inert.
    from bandit.core.config import BanditConfig
    from bandit.core.manager import BanditManager

    paths = source_files(root)
    scanner = BanditManager(BanditConfig(), "file", quiet=True, ignore_nosec=True)
    errors = _ScanErrors()
    logger = logging.getLogger("bandit")
    logger.addHandler(errors)
    try:
        scanner.discover_files([str(path) for path in paths])
        scanner.run_tests()
    finally:
        logger.removeHandler(errors)
    findings = []
    for issue in scanner.results:
        path = Path(issue.fname).resolve()
        lines = path.read_text(encoding="utf-8").splitlines()
        code = "\n".join(lines[line - 1] for line in issue.linerange)
        findings.append(
            {
                "path": path.relative_to(root).as_posix(),
                "line": issue.lineno,
                "rule": issue.test_id,
                "severity": issue.severity,
                "confidence": issue.confidence,
                "code_sha256": hashlib.sha256(code.encode("utf-8")).hexdigest(),
            }
        )
    return {
        "bandit_version": version("bandit"),
        "files_scanned": len(scanner.files_list),
        "scan_errors": errors.count + len(scanner.get_skipped()),
        "discovery_complete": all((root / scope).is_dir() for scope in SCOPES)
        and {Path(path).resolve() for path in scanner.files_list} == set(paths),
        "findings": findings,
    }


def review_findings(root, scan, baseline):
    """Reject additions, moved duplicates, stale waivers and changed safeguards."""
    problems = []
    if baseline.get("schema_version") != 1:
        problems.append("Unsupported security baseline format.")
    if scan["bandit_version"] != baseline["bandit_version"]:
        problems.append("Bandit version changed; review the security baseline.")
    if scan["scan_errors"] or not scan["discovery_complete"]:
        problems.append("Bandit did not completely scan the source files.")
    if scan["files_scanned"] == 0:
        problems.append("Bandit scanned no source files.")
    for name, reviewed in baseline["files"].items():
        path = root / name
        if (
            not reviewed.get("reason", "").strip()
            or not path.is_file()
            or source_digest(path) != reviewed["source_sha256"]
        ):
            problems.append(f"Reviewed source changed or lacks justification: {name}")
    for finding in baseline["findings"]:
        if (
            finding["path"] not in baseline["files"]
            or not finding.get("reason", "").strip()
        ):
            problems.append(
                "Every exception needs a reviewed source and justification."
            )
    expected = Counter(
        tuple(finding[field] for field in IDENTITY_FIELDS)
        for finding in baseline["findings"]
    )
    actual = Counter(
        tuple(finding[field] for field in IDENTITY_FIELDS)
        for finding in scan["findings"]
    )
    for identity, count in sorted((actual - expected).items()):
        problems.append(
            f"Unreviewed {identity[2]} at {identity[0]}:{identity[1]} ({count} finding(s))."
        )
    for identity, count in sorted((expected - actual).items()):
        problems.append(
            f"Stale exception {identity[2]} at {identity[0]}:{identity[1]} ({count} finding(s))."
        )
    return problems


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, help="Optional external JSON evidence path"
    )
    args = parser.parse_args()
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    scan = scan_sources(ROOT)
    problems = review_findings(ROOT, scan, baseline)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps({**scan, "problems": problems}, indent=2) + "\n",
            encoding="utf-8",
        )
    for problem in problems:
        print(problem)
    print(
        f"Bandit: {scan['files_scanned']} files, {len(scan['findings'])} findings, "
        f"{len(baseline['findings'])} reviewed exceptions, {len(problems)} problem(s)."
    )
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
