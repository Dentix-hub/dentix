#!/usr/bin/env python3
"""CI test inventory, PG URL enforcement, and separate executed/skipped ledger (PR-01).

Covers T-003 (missing PostgreSQL URL fails required job) and T-004 (separate
collected, executed, skipped, passed, and failed counts for AI, PG candidates,
and browser suites).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]
_PG_REF_RE = re.compile(
    r"(?:postgresql|psycopg2|TEST_DATABASE_URL|SYSTEM_DATABASE_URL|rls\.tenant_id|_postgres|_pg\.py)",
    re.IGNORECASE,
)


def _is_postgres_url(value: str | None) -> bool:
    if not value or not isinstance(value, str):
        return False
    stripped = value.strip().lower()
    return stripped.startswith(("postgresql://", "postgres://", "postgresql+asyncpg://"))


def enforce_required_pg_url(
    *,
    database_url: str | None,
    test_database_url: str | None = None,
    require_test_database_url: bool = False,
) -> None:
    """Fail closed if a required PostgreSQL URL is missing or non-PostgreSQL."""
    if not _is_postgres_url(database_url):
        raise RuntimeError(
            "Required PostgreSQL DATABASE_URL is missing or not a PostgreSQL URL."
        )
    if require_test_database_url and not _is_postgres_url(test_database_url):
        raise RuntimeError(
            "Required PostgreSQL TEST_DATABASE_URL is missing or not a PostgreSQL URL."
        )


def discover_test_inventory(project_root: Path = PROJECT_ROOT) -> dict[str, list[str]]:
    """Discover AI tests, PostgreSQL candidate test files, and browser E2E specs."""
    ai_dir = project_root / "backend" / "ai" / "tests"
    ai_test_files = sorted(
        str(p.relative_to(project_root)) for p in ai_dir.glob("test_*.py")
    ) if ai_dir.is_dir() else []

    pg_candidates: set[str] = set()
    ci_tests_dir = project_root / "backend" / "ci_tests"
    if ci_tests_dir.is_dir():
        for p in ci_tests_dir.glob("test_*.py"):
            pg_candidates.add(str(p.relative_to(project_root)))

    backend_tests_dir = project_root / "backend" / "tests"
    if backend_tests_dir.is_dir():
        for p in backend_tests_dir.rglob("test_*.py"):
            rel = str(p.relative_to(project_root))
            if rel in pg_candidates:
                continue
            try:
                content = p.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            if (
                "postgres" in p.name.lower()
                or p.name.lower().endswith("_pg.py")
                or "rls" in p.name.lower()
                or _PG_REF_RE.search(content)
            ):
                pg_candidates.add(rel)

    e2e_dir = project_root / "frontend" / "e2e"
    browser_spec_files = sorted(
        str(p.relative_to(project_root)) for p in e2e_dir.glob("*.spec.ts")
    ) if e2e_dir.is_dir() else []

    return {
        "ai_test_files": ai_test_files,
        "pg_candidate_files": sorted(pg_candidates),
        "browser_spec_files": browser_spec_files,
    }


def _parse_junit_xml(junit_path: Path) -> dict[str, Any]:
    tree = ET.parse(junit_path)
    root = tree.getroot()
    testcases = list(root.iter("testcase"))
    collected = len(testcases)
    skipped = 0
    failed = 0
    errors = 0
    passed = 0
    skipped_nodeids: list[str] = []

    for case in testcases:
        classname = case.attrib.get("classname", "")
        name = case.attrib.get("name", "")
        nodeid = f"{classname}::{name}" if classname else name
        if case.find("skipped") is not None:
            skipped += 1
            skipped_nodeids.append(nodeid)
        elif case.find("failure") is not None:
            failed += 1
        elif case.find("error") is not None:
            errors += 1
        else:
            passed += 1

    executed = passed + failed + errors
    return {
        "collected": collected,
        "executed": executed,
        "skipped": skipped,
        "passed": passed,
        "failed": failed,
        "errors": errors,
        "skipped_nodeids": sorted(skipped_nodeids),
    }


def run_pytest_with_ledger(
    targets: list[str],
    *,
    python_bin: str = sys.executable,
    cwd: Path = PROJECT_ROOT,
    env: dict[str, str] | None = None,
    extra_args: list[str] | None = None,
    collect_only: bool = False,
) -> dict[str, Any]:
    """Run pytest and return exact separate collected/executed/skipped/passed/failed counts."""
    run_env = os.environ.copy() if env is None else dict(env)
    args = list(extra_args or [])

    if collect_only:
        cmd = [python_bin, "-m", "pytest", *targets, "--collect-only", "-q", *args]
        proc = subprocess.run(cmd, cwd=cwd, env=run_env, capture_output=True, text=True)
        match = re.search(r"(\d+)\s+tests?\s+collected", proc.stdout + "\n" + proc.stderr)
        collected = int(match.group(1)) if match else 0
        return {
            "collected": collected,
            "executed": 0,
            "skipped": 0,
            "passed": 0,
            "failed": 0,
            "errors": 0,
            "skipped_nodeids": [],
            "returncode": proc.returncode,
        }

    with tempfile.NamedTemporaryFile(suffix=".xml", delete=False) as tmp:
        junit_path = Path(tmp.name)
    try:
        cmd = [
            python_bin,
            "-m",
            "pytest",
            *targets,
            f"--junitxml={junit_path}",
            *args,
        ]
        proc = subprocess.run(cmd, cwd=cwd, env=run_env, capture_output=True, text=True)
        if junit_path.is_file() and junit_path.stat().st_size > 0:
            stats = _parse_junit_xml(junit_path)
        else:
            stats = {
                "collected": 0,
                "executed": 0,
                "skipped": 0,
                "passed": 0,
                "failed": 0,
                "errors": 0,
                "skipped_nodeids": [],
            }
        stats["returncode"] = proc.returncode
        return stats
    finally:
        junit_path.unlink(missing_ok=True)


def _build_inventory_report(project_root: Path = PROJECT_ROOT) -> dict[str, Any]:
    inventory = discover_test_inventory(project_root)
    py = str(project_root / ".venv" / "bin" / "python")
    if not Path(py).is_file():
        py = sys.executable

    ai_env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "PYTHONPATH": str(project_root),
        "DATABASE_URL": "sqlite:///:memory:",
        "ENVIRONMENT": "test",
        "SECRET_KEY": "dentix-ci-ledger-synthetic-secret-key-at-least-32",
    }
    ai_collect = run_pytest_with_ledger(
        inventory["ai_test_files"],
        python_bin=py,
        cwd=project_root,
        env=ai_env,
        extra_args=["--no-cov", "-o", "addopts="],
        collect_only=True,
    ) if inventory["ai_test_files"] else {
        "collected": 0, "executed": 0, "skipped": 0, "passed": 0, "failed": 0, "errors": 0,
    }

    return {
        "ai": {
            "files_count": len(inventory["ai_test_files"]),
            "files": inventory["ai_test_files"],
            "collected": ai_collect["collected"],
            "executed": 0,
            "skipped": 0,
            "passed": 0,
            "failed": 0,
        },
        "pg_candidates": {
            "files_count": len(inventory["pg_candidate_files"]),
            "files": inventory["pg_candidate_files"],
            "collected": len(inventory["pg_candidate_files"]),
            "executed": 0,
            "skipped": 0,
            "passed": 0,
            "failed": 0,
        },
        "browser": {
            "files_count": len(inventory["browser_spec_files"]),
            "files": inventory["browser_spec_files"],
            "collected": len(inventory["browser_spec_files"]),
            "executed": 0,
            "skipped": 0,
            "passed": 0,
            "failed": 0,
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Dentix CI test ledger and PG URL guard (PR-01)")
    parser.add_argument("--check-pg-url", action="store_true", help="Fail closed if DATABASE_URL is missing/non-PG")
    parser.add_argument("--require-test-database-url", action="store_true")
    parser.add_argument("--inventory-report", action="store_true", help="Emit JSON inventory report for AI, PG, browser")
    parser.add_argument("--run-lane", default=None, help="Run pytest targets and emit JSON execution ledger")
    parser.add_argument("--require-pg-url", action="store_true")
    parser.add_argument("--allow-known-failures", action="store_true")
    parser.add_argument("targets", nargs=argparse.REMAINDER)
    args = parser.parse_args()

    if args.check_pg_url:
        try:
            enforce_required_pg_url(
                database_url=os.getenv("DATABASE_URL"),
                test_database_url=os.getenv("TEST_DATABASE_URL"),
                require_test_database_url=args.require_test_database_url,
            )
        except RuntimeError as exc:
            print(json.dumps({"error": "missing_pg_url", "detail": str(exc)}), file=sys.stderr)
            return 2
        print(json.dumps({"status": "ok", "pg_url_verified": True}))
        return 0

    if args.inventory_report:
        print(json.dumps(_build_inventory_report(PROJECT_ROOT), indent=2, sort_keys=True))
        return 0

    if args.run_lane:
        targets = [t for t in args.targets if t != "--"]
        if args.require_pg_url:
            try:
                enforce_required_pg_url(
                    database_url=os.getenv("DATABASE_URL"),
                    test_database_url=os.getenv("TEST_DATABASE_URL"),
                    require_test_database_url=args.require_test_database_url,
                )
            except RuntimeError as exc:
                print(json.dumps({"error": "missing_pg_url", "detail": str(exc)}), file=sys.stderr)
                return 2
        stats = run_pytest_with_ledger(
            targets,
            cwd=PROJECT_ROOT,
            extra_args=["--no-cov", "-o", "addopts="],
        )
        print(json.dumps({"lane": args.run_lane, **stats}, indent=2, sort_keys=True))
        if args.allow_known_failures:
            return 0
        return int(stats["returncode"])

    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
