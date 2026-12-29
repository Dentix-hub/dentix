#!/usr/bin/env python3
"""CI test inventory, PG URL/version enforcement, and per-file execution ledger (PR-01 / Phase 0.1).

Covers:
- Missing or non-PostgreSQL URL fails closed.
- Optional strict PostgreSQL major version check (e.g. ``--require-pg-major 15``).
- Per-file execution counts: ``collected``, ``executed``, ``passed``, ``failed``,
  ``skipped``, ``setup_collection_errors``, ``errors``, ``runtime_seconds``,
  ``returncode``, and sanitized failure reasons.
- Per-target zero-collected rejection (catches mixed passing + empty runs).
- Missing target path rejection.
- Sanitized evidence artifacts written to ``--artifacts-dir`` even on failure.
- Explicit ``--diagnostic-synthetic`` labeling vs ``release_gate`` assertions.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]
_PG_REF_RE = re.compile(
    r"(?:postgresql|psycopg2|TEST_DATABASE_URL|SYSTEM_DATABASE_URL|rls\.tenant_id|_postgres|_pg\.py)",
    re.IGNORECASE,
)

# Sanitization patterns so persisted CI/evidence artifacts never leak secrets or tokens.
_REDACTION_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(postgres(?:ql)?(?:\+\w+)?://[^:\s/'\"]+:)([^@\s/'\"]+)(@)", re.IGNORECASE), r"\1[REDACTED]\3"),
    (re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"((?:csrf_token|access_token|refresh_token|id_token|api_key|secret_key|encryption_key|password)\s*[=:]\s*['\"]?)([^'\"\s;,&}]+)", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"), "[REDACTED_JWT]"),
)


def sanitize_evidence_text(text: str | None, *, max_len: int = 2000) -> str:
    """Redact credentials, bearer tokens, JWTs, and secrets from evidence text."""
    if not text:
        return ""
    cleaned = str(text)
    for pattern, repl in _REDACTION_PATTERNS:
        cleaned = pattern.sub(repl, cleaned)
    cleaned = cleaned.strip()
    if max_len > 0 and len(cleaned) > max_len:
        cleaned = cleaned[:max_len] + "...[truncated]"
    return cleaned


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


def enforce_pg_major_version(database_url: str, expected_major: int) -> dict[str, Any]:
    """Connect to PostgreSQL and verify the server major version matches ``expected_major``."""
    import psycopg2

    conn_url = database_url.replace("postgresql+asyncpg://", "postgresql://", 1)
    with psycopg2.connect(conn_url) as conn:
        with conn.cursor() as cur:
            cur.execute("SHOW server_version")
            server_version = str(cur.fetchone()[0])
            cur.execute("SHOW server_version_num")
            server_version_num = int(cur.fetchone()[0])
    actual_major = server_version_num // 10000
    if actual_major != int(expected_major):
        raise RuntimeError(
            f"PostgreSQL major version mismatch: required PG{expected_major}, "
            f"connected to {server_version} (server_version_num={server_version_num})."
        )
    return {
        "server_version": server_version,
        "server_version_num": server_version_num,
        "pg_major": actual_major,
    }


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


def _safe_artifact_stem(target: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "__", target.strip("/\\")) or "target"


def _expand_targets(targets: list[str], cwd: Path) -> tuple[list[str], list[str], list[str]]:
    """Expand file/directory targets into individual test files.

    Returns ``(expanded_files, missing_targets, zero_targets)``.
    """
    expanded: list[str] = []
    missing: list[str] = []
    zero_targets: list[str] = []
    seen: set[str] = set()

    for raw in targets:
        candidate = Path(raw)
        resolved = candidate if candidate.is_absolute() else (cwd / candidate)
        if not resolved.exists():
            missing.append(raw)
            continue
        if resolved.is_dir():
            found = sorted(resolved.rglob("test_*.py"))
            if not found:
                zero_targets.append(raw)
                continue
            for item in found:
                rel = str(item.relative_to(cwd)) if item.is_relative_to(cwd) else str(item)
                if rel not in seen:
                    seen.add(rel)
                    expanded.append(rel)
        else:
            rel = raw
            if rel not in seen:
                seen.add(rel)
                expanded.append(rel)
    return expanded, missing, zero_targets


def _parse_junit_xml(junit_path: Path) -> dict[str, Any]:
    tree = ET.parse(junit_path)
    root = tree.getroot()
    testcases = list(root.iter("testcase"))
    collected = 0
    skipped = 0
    failed = 0
    errors = 0
    setup_collection_errors = 0
    passed = 0
    skipped_nodeids: list[str] = []
    failure_reasons: list[dict[str, str]] = []

    for case in testcases:
        classname = case.attrib.get("classname", "")
        name = case.attrib.get("name", "")
        nodeid = f"{classname}::{name}" if classname else name
        err_el = case.find("error")
        fail_el = case.find("failure")
        skip_el = case.find("skipped")

        if err_el is not None:
            errors += 1
            setup_collection_errors += 1
            msg = err_el.attrib.get("message", "") or (err_el.text or "")
            is_collection = (
                "collection failure" in msg.lower()
                or name.startswith("collection")
                or classname.endswith(".pytest")
                or classname == "pytest"
            )
            if not is_collection:
                collected += 1
            failure_reasons.append({
                "nodeid": nodeid,
                "phase": "collection" if is_collection else "setup_or_teardown",
                "reason": sanitize_evidence_text(msg, max_len=600),
            })
        elif fail_el is not None:
            collected += 1
            failed += 1
            msg = fail_el.attrib.get("message", "") or (fail_el.text or "")
            failure_reasons.append({
                "nodeid": nodeid,
                "phase": "call",
                "reason": sanitize_evidence_text(msg, max_len=600),
            })
        elif skip_el is not None:
            collected += 1
            skipped += 1
            skipped_nodeids.append(nodeid)
        else:
            collected += 1
            passed += 1

    # Executed counts test bodies that ran (passed + failed), NOT collection errors.
    executed = passed + failed
    return {
        "collected": collected,
        "executed": executed,
        "skipped": skipped,
        "passed": passed,
        "failed": failed,
        "errors": errors,
        "setup_collection_errors": setup_collection_errors,
        "skipped_nodeids": sorted(skipped_nodeids),
        "failure_reasons": failure_reasons,
    }


def _run_single_pytest_file(
    target_file: str,
    *,
    python_bin: str,
    cwd: Path,
    run_env: dict[str, str],
    extra_args: list[str],
    collect_only: bool,
    artifacts_path: Path | None,
) -> dict[str, Any]:
    start = time.monotonic()
    if collect_only:
        cmd = [python_bin, "-m", "pytest", target_file, "--collect-only", "-q", *extra_args]
        proc = subprocess.run(cmd, cwd=cwd, env=run_env, capture_output=True, text=True)
        elapsed = round(time.monotonic() - start, 3)
        combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
        match = re.search(r"(\d+)\s+tests?\s+collected", combined)
        collected = int(match.group(1)) if match else 0
        setup_err = 1 if proc.returncode == 2 else 0
        reasons: list[dict[str, str]] = []
        if proc.returncode not in (0, 5):
            reasons.append({
                "nodeid": target_file,
                "phase": "collection",
                "reason": sanitize_evidence_text(combined, max_len=600),
            })
        return {
            "file": target_file,
            "collected": collected,
            "executed": 0,
            "skipped": 0,
            "passed": 0,
            "failed": 0,
            "errors": setup_err,
            "setup_collection_errors": setup_err,
            "runtime_seconds": elapsed,
            "returncode": proc.returncode,
            "skipped_nodeids": [],
            "failure_reasons": reasons,
        }

    if artifacts_path is not None:
        artifacts_path.mkdir(parents=True, exist_ok=True)
        junit_path = artifacts_path / f"{_safe_artifact_stem(target_file)}.junit.xml"
        keep_junit = True
    else:
        with tempfile.NamedTemporaryFile(suffix=".xml", delete=False) as tmp:
            junit_path = Path(tmp.name)
        keep_junit = False

    try:
        cmd = [
            python_bin,
            "-m",
            "pytest",
            target_file,
            f"--junitxml={junit_path}",
            *extra_args,
        ]
        proc = subprocess.run(cmd, cwd=cwd, env=run_env, capture_output=True, text=True)
        elapsed = round(time.monotonic() - start, 3)
        combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
        sanitized_combined = sanitize_evidence_text(combined, max_len=12000)

        if junit_path.is_file() and junit_path.stat().st_size > 0:
            raw_xml = junit_path.read_text(encoding="utf-8", errors="ignore")
            sanitized_xml = sanitize_evidence_text(raw_xml, max_len=0)
            if keep_junit:
                junit_path.write_text(sanitized_xml, encoding="utf-8")
            try:
                stats = _parse_junit_xml(junit_path)
            except ET.ParseError as exc:
                stats = {
                    "collected": 0,
                    "executed": 0,
                    "skipped": 0,
                    "passed": 0,
                    "failed": 0,
                    "errors": 1,
                    "setup_collection_errors": 1,
                    "skipped_nodeids": [],
                    "failure_reasons": [{
                        "nodeid": target_file,
                        "phase": "collection",
                        "reason": sanitize_evidence_text(f"Invalid JUnit XML: {exc}", max_len=600),
                    }],
                }
        else:
            stats = {
                "collected": 0,
                "executed": 0,
                "skipped": 0,
                "passed": 0,
                "failed": 0,
                "errors": 0,
                "setup_collection_errors": 0,
                "skipped_nodeids": [],
                "failure_reasons": [],
            }

        # Distinguish pytest collection/usage errors (exit 2/3/4) from empty suites (exit 5).
        if proc.returncode in (2, 3, 4) and stats["setup_collection_errors"] == 0:
            stats["errors"] += 1
            stats["setup_collection_errors"] += 1
            stats["failure_reasons"].append({
                "nodeid": target_file,
                "phase": "collection",
                "reason": sanitize_evidence_text(combined, max_len=600),
            })
        elif proc.returncode != 0 and proc.returncode != 5 and not stats["failure_reasons"]:
            stats["failure_reasons"].append({
                "nodeid": target_file,
                "phase": "runner",
                "reason": sanitize_evidence_text(combined, max_len=600),
            })

        if artifacts_path is not None and proc.returncode != 0:
            fail_log = artifacts_path / f"{_safe_artifact_stem(target_file)}.failure.txt"
            fail_log.write_text(sanitized_combined + "\n", encoding="utf-8")

        return {
            "file": target_file,
            **stats,
            "runtime_seconds": elapsed,
            "returncode": proc.returncode,
        }
    finally:
        if not keep_junit:
            junit_path.unlink(missing_ok=True)


def run_pytest_with_ledger(
    targets: list[str],
    *,
    python_bin: str = sys.executable,
    cwd: Path = PROJECT_ROOT,
    env: dict[str, str] | None = None,
    extra_args: list[str] | None = None,
    collect_only: bool = False,
    artifacts_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Run pytest per file and return aggregated + per-file counts and sanitized reasons."""
    run_env = os.environ.copy() if env is None else dict(env)
    args = list(extra_args or [])
    artifacts_path = Path(artifacts_dir) if artifacts_dir else None

    expanded, missing_targets, zero_dir_targets = _expand_targets(targets, cwd)
    per_file: list[dict[str, Any]] = []
    zero_collected_targets: list[str] = list(zero_dir_targets)
    all_skipped: list[str] = []
    all_reasons: list[dict[str, str]] = []
    total_runtime = 0.0
    max_rc = 0

    totals = {
        "collected": 0,
        "executed": 0,
        "skipped": 0,
        "passed": 0,
        "failed": 0,
        "errors": 0,
        "setup_collection_errors": 0,
    }

    for target_file in expanded:
        entry = _run_single_pytest_file(
            target_file,
            python_bin=python_bin,
            cwd=cwd,
            run_env=run_env,
            extra_args=args,
            collect_only=collect_only,
            artifacts_path=artifacts_path,
        )
        per_file.append(entry)
        for key in totals:
            totals[key] += int(entry.get(key, 0))
        total_runtime += float(entry.get("runtime_seconds", 0.0))
        all_skipped.extend(entry.get("skipped_nodeids", []))
        all_reasons.extend(entry.get("failure_reasons", []))
        if int(entry.get("collected", 0)) == 0 and int(entry.get("setup_collection_errors", 0)) == 0:
            zero_collected_targets.append(target_file)
        rc = int(entry.get("returncode", 0))
        if rc != 0 and max_rc == 0:
            max_rc = rc
        elif rc == 1 and max_rc == 5:
            max_rc = 1

    if missing_targets and max_rc == 0:
        max_rc = 2

    return {
        **totals,
        "runtime_seconds": round(total_runtime, 3),
        "skipped_nodeids": sorted(all_skipped),
        "failure_reasons": all_reasons,
        "zero_collected_targets": sorted(set(zero_collected_targets)),
        "missing_targets": sorted(set(missing_targets)),
        "per_file": per_file,
        "returncode": max_rc,
    }


def _load_classifier_module(project_root: Path = PROJECT_ROOT) -> Any:
    """Load classify_ci_scope.py from project_root, falling back to repo root for tmp_path tests."""
    candidate = project_root / ".github" / "scripts" / "classify_ci_scope.py"
    if not candidate.is_file():
        candidate = PROJECT_ROOT / ".github" / "scripts" / "classify_ci_scope.py"
    spec = importlib.util.spec_from_file_location("_dentix_classify_ci_scope", candidate)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load CI scope classifier from {candidate}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _norm_e2e_spec_key(file_str: str) -> str:
    """Normalize Playwright spec path to match scripts/ops/run_real_app_e2e.py per_file keys."""
    norm = str(file_str).replace("\\", "/").strip()
    marker = "/frontend/"
    if marker in norm:
        norm = norm.split(marker, 1)[1]
    if norm.startswith("frontend/"):
        norm = norm[len("frontend/"):]
    norm = norm.lstrip("./")
    if norm.startswith("e2e/"):
        norm = norm[len("e2e/"):]
    return norm


def resolve_real_app_e2e_groups(project_root: Path = PROJECT_ROOT) -> list[dict[str, Any]]:
    """Resolve real-app E2E specs into isolated disposable-DB/env execution groups.

    Each group runs in its own fresh disposable PG15 cluster + built frontend via
    ``scripts/ops/run_real_app_e2e.py``.
    """
    _classifier = _load_classifier_module(project_root)
    e2e_dir = project_root / "frontend" / "e2e"

    phase0_specs = list(_classifier.REAL_APP_E2E_PHASE0_SPECS)
    phase1_reg = list(_classifier.REAL_APP_E2E_PHASE1_SPECS)
    r005_reg = list(_classifier.REAL_APP_E2E_R005_SPECS)
    r006_cors_specs = list(_classifier.REAL_APP_E2E_R006_CORS_SPECS)
    annual = list(_classifier.REAL_APP_E2E_ANNUAL_SPECS)
    tenant_controls = list(_classifier.REAL_APP_E2E_T041_SPECS)
    pr439_reg = list(_classifier.REAL_APP_E2E_PR439_SPECS)

    all_explicit = phase0_specs + phase1_reg + r005_reg + r006_cors_specs + pr439_reg + tenant_controls + annual
    missing = [rel for rel in all_explicit if not (project_root / rel).is_file()]
    if missing:
        raise RuntimeError(f"Missing mandatory real-app E2E spec(s): {sorted(set(missing))}")

    disk_phase1 = (
        sorted(str(p.relative_to(project_root)) for p in e2e_dir.glob("phase1-*.spec.ts"))
        if e2e_dir.is_dir()
        else []
    )
    disk_r_remediation = (
        sorted(
            str(p.relative_to(project_root))
            for p in e2e_dir.glob("r[0-9]*.spec.ts")
            if str(p.relative_to(project_root)) not in set(r006_cors_specs)
        )
        if e2e_dir.is_dir()
        else []
    )
    disk_pr439 = (
        sorted(str(p.relative_to(project_root)) for p in e2e_dir.glob("pr439*.spec.ts") if str(p.relative_to(project_root)) not in tenant_controls)
        if e2e_dir.is_dir()
        else []
    )

    def _dedup(items: list[str]) -> list[str]:
        out: list[str] = []
        seen: set[str] = set()
        for item in items:
            if item not in seen:
                seen.add(item)
                out.append(item)
        return out

    groups: list[dict[str, Any]] = [
        {
            "name": "phase0-baseline",
            "isolation_reason": "fresh_db_for_hardcoded_patient_ids_200_202",
            "specs": _dedup(phase0_specs),
        },
        {
            "name": "phase1-regressions",
            "isolation_reason": "isolated_phase1_disposable_db",
            "specs": _dedup(phase1_reg + disk_phase1),
        },
        {
            "name": "r005-remediation",
            "isolation_reason": "isolated_r005_disposable_db",
            "specs": _dedup(r005_reg + disk_r_remediation),
        },
        {
            "name": "r006-split-origin-cors",
            "isolation_reason": "isolated_split_origin_cors_env",
            "specs": _dedup(r006_cors_specs),
        },
        {
            "name": "annual-acceptance",
            "isolation_reason": "fresh_database_for_1095_clinic_days",
            "specs": annual,
        },
        {
            "name": "t041-controls",
            "isolation_reason": "fresh_database_for_exact_101_tenants",
            "specs": tenant_controls,
        },
        {
            "name": "pr439-remediation",
            "isolation_reason": "isolated_pr439_disposable_db_with_dynamic_glob",
            "specs": _dedup(pr439_reg + disk_pr439),
        },
    ]

    seen_across_groups: set[str] = set()
    for group in groups:
        if not group["specs"]:
            raise RuntimeError(f"Real-app E2E group '{group['name']}' resolved to zero specs.")
        for spec in group["specs"]:
            if spec in seen_across_groups:
                raise RuntimeError(f"Duplicate real-app E2E spec across groups: {spec}")
            seen_across_groups.add(spec)
    return groups


def _e2e_counts(row: dict[str, Any]) -> dict[str, int] | None:
    fields = ("collected", "executed", "passed", "failed", "skipped")
    if any(type(row.get(k)) is not int or row[k] < 0 for k in fields):
        return None
    if row["executed"] != row["passed"] + row["failed"]:
        return None
    if row["collected"] != row["executed"] + row["skipped"]:
        return None
    return {k: row[k] for k in fields}


def run_real_app_e2e_groups(
    *,
    project_root: Path = PROJECT_ROOT,
    log_dir: str | Path = "/tmp/dentix-real-app-e2e",
    artifacts_dir: str | Path | None = None,
    python_bin: str = sys.executable,
    allow_skips: bool = False,
    diagnostic_synthetic: bool = False,
    runner_script: Path | None = None,
) -> dict[str, Any]:
    """Run every isolated real-app E2E group and fail closed on any unverified or failing output."""
    groups = resolve_real_app_e2e_groups(project_root)
    runner = Path(runner_script) if runner_script is not None else (project_root / "scripts" / "ops" / "run_real_app_e2e.py")
    if not runner.is_file():
        raise RuntimeError(f"Real-app E2E runner script does not exist: {runner}")

    base_log_dir = Path(log_dir)
    base_art_dir = Path(artifacts_dir) if artifacts_dir else None
    if base_art_dir is not None:
        base_art_dir.mkdir(parents=True, exist_ok=True)

    totals = {"collected": 0, "executed": 0, "passed": 0, "failed": 0, "skipped": 0}
    total_runtime = 0.0
    all_per_file: list[dict[str, Any]] = []
    all_zero_collected: list[str] = []
    all_missing: list[str] = []
    all_gate_failures: list[str] = []
    group_reports: list[dict[str, Any]] = []
    all_targets: list[str] = []

    for group in groups:
        group_name = group["name"]
        group_specs = list(group["specs"])
        all_targets.extend(group_specs)
        group_log_dir = base_log_dir / group_name
        group_log_dir.mkdir(parents=True, exist_ok=True)
        group_json_path = (
            (base_art_dir / f"{group_name}.json")
            if base_art_dir is not None
            else (group_log_dir / "summary.json")
        )
        group_json_path.unlink(missing_ok=True)

        cmd = [
            python_bin,
            str(runner),
            "--log-dir",
            str(group_log_dir),
            "--json-output",
            str(group_json_path),
        ]
        if allow_skips:
            cmd.append("--allow-skips")
        cmd.extend(group_specs)

        t0 = time.monotonic()
        proc = subprocess.run(cmd, cwd=project_root, capture_output=True, text=True)
        elapsed = round(time.monotonic() - t0, 3)

        group_failures: list[str] = []
        group_summary: dict[str, Any] | None = None
        if not group_json_path.is_file() or group_json_path.stat().st_size == 0:
            group_failures.append(f"{group_name}:missing_or_invalid_summary")
        else:
            try:
                raw_text = group_json_path.read_text(encoding="utf-8")
                parsed = json.loads(raw_text)
                if not isinstance(parsed, dict):
                    raise ValueError("Summary JSON must be an object.")
                group_summary = parsed
                if base_art_dir is not None:
                    sanitized = sanitize_evidence_text(json.dumps(parsed, indent=2, sort_keys=True), max_len=0)
                    group_json_path.write_text(sanitized + "\n", encoding="utf-8")
            except Exception as exc:
                group_failures.append(f"{group_name}:missing_or_invalid_summary:{sanitize_evidence_text(str(exc), max_len=200)}")

        if proc.returncode != 0:
            group_failures.append(f"{group_name}:runner_exit_nonzero:{proc.returncode}")

        group_totals = {"collected": 0, "executed": 0, "passed": 0, "failed": 0, "skipped": 0}
        group_per_file: list[dict[str, Any]] = []
        group_zero: list[str] = []
        group_missing: list[str] = []

        if group_summary is not None:
            if group_summary.get("playwright_returncode") != 0 or group_summary.get("parse_error"):
                group_failures.append(f"{group_name}:invalid_playwright_result")
            expected_keys = {_norm_e2e_spec_key(spec) for spec in group_specs}
            raw_per_file = group_summary.get("per_file") or []
            seen_by_key: dict[str, dict[str, Any]] = {}
            if isinstance(raw_per_file, list):
                for entry in raw_per_file:
                    if not isinstance(entry, dict):
                        group_failures.append(f"{group_name}:invalid_spec_entry")
                        continue
                    key = _norm_e2e_spec_key(entry.get("file", ""))
                    if key not in expected_keys or key in seen_by_key:
                        group_failures.append(f"{group_name}:unexpected_or_duplicate_spec")
                        continue
                    counts = _e2e_counts(entry)
                    if counts is None:
                        group_failures.append(f"{group_name}:invalid_execution_counts:{key}")
                        continue
                    if counts["executed"] == 0:
                        group_failures.append(f"{group_name}:zero_executed:{key}")
                    for field, value in counts.items():
                        group_totals[field] += value
                    seen_by_key[key] = entry
                    group_per_file.append(entry)
                    all_per_file.append({**entry, "group": group_name})

            for spec in group_specs:
                key = _norm_e2e_spec_key(spec)
                entry = seen_by_key.get(key)
                if entry is None or int(entry.get("collected", 0)) == 0:
                    group_failures.append(f"{group_name}:unverified_or_zero_collected:{spec}")
                    group_zero.append(spec)

            if _e2e_counts(group_summary) != group_totals:
                group_failures.append(f"{group_name}:inconsistent_group_totals")
            for field in group_totals:
                totals[field] += group_totals[field]

            for gf in group_summary.get("gate_failures") or []:
                group_failures.append(f"{group_name}:{gf}")
            for z in group_summary.get("zero_collected_targets") or []:
                group_failures.append(f"{group_name}:reported_zero_collected")
                group_zero.append(str(z))
            for m in group_summary.get("missing_targets") or []:
                group_missing.append(str(m))
                group_failures.append(f"{group_name}:missing_target:{m}")

            if group_totals["collected"] == 0:
                group_failures.append(f"{group_name}:zero_tests_collected")
            if group_totals["failed"] > 0:
                group_failures.append(f"{group_name}:tests_failed:{group_totals['failed']}")
            if not allow_skips and group_totals["skipped"] > 0:
                group_failures.append(f"{group_name}:unexpected_skips_detected:{group_totals['skipped']}")

            runtime_s = float(group_summary.get("runtime_seconds", elapsed))
        else:
            runtime_s = elapsed

        total_runtime += runtime_s
        all_zero_collected.extend(group_zero)
        all_missing.extend(group_missing)
        all_gate_failures.extend(group_failures)

        group_reports.append({
            "name": group_name,
            "isolation_reason": group["isolation_reason"],
            "specs": group_specs,
            "returncode": proc.returncode,
            "runtime_seconds": round(runtime_s, 3),
            **group_totals,
            "zero_collected_targets": sorted(set(group_zero)),
            "missing_targets": sorted(set(group_missing)),
            "gate_failures": group_failures,
            "summary_json": str(group_json_path),
            "log_dir": str(group_log_dir),
        })

    return {
        "lane": "real-app-e2e",
        "run_kind": "diagnostic_synthetic" if diagnostic_synthetic else "release_gate",
        "release_assertion": not diagnostic_synthetic,
        "targets": all_targets,
        "groups_count": len(group_reports),
        "groups": group_reports,
        "runtime_seconds": round(total_runtime, 3),
        **totals,
        "zero_collected_targets": sorted(set(all_zero_collected)),
        "missing_targets": sorted(set(all_missing)),
        "per_file": all_per_file,
        "gate_failures": all_gate_failures,
        "returncode": 1 if all_gate_failures else 0,
    }


def _build_inventory_report(project_root: Path = PROJECT_ROOT) -> dict[str, Any]:
    inventory = discover_test_inventory(project_root)
    _classifier = _load_classifier_module(project_root)
    e2e_groups = resolve_real_app_e2e_groups(project_root)
    e2e_files = [spec for g in e2e_groups for spec in g["specs"]]
    mandatory_pg = list(_classifier.ALL_MANDATORY_RELEASE_GATE_PG_SUITES)
    diagnostic_pg = list(_classifier.DIAGNOSTIC_BASELINE_PG_SUITES)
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
        "pg_release_gate": {
            "files_count": len(mandatory_pg),
            "files": mandatory_pg,
            "diagnostic_files_count": len(diagnostic_pg),
            "diagnostic_files": diagnostic_pg,
            "collected": len(mandatory_pg),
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
        "real_app_e2e": {
            "groups_count": len(e2e_groups),
            "groups": e2e_groups,
            "files_count": len(e2e_files),
            "files": e2e_files,
            "collected": len(e2e_files),
            "executed": 0,
            "skipped": 0,
            "passed": 0,
            "failed": 0,
        },
    }


def resolve_pg_suites(raw_spec: str, project_root: Path = PROJECT_ROOT) -> list[str]:
    """Resolve classifier ``pg_suites`` output to concrete existing test targets.

    - ``full`` expands to all mandatory release-gate PG suites (PR suites,
      Phase 0/1 regressions, and R005/R012 suites), strictly excluding
      diagnostic-only suites.
    - A comma-separated list expands each named suite, validating every path exists
      and refusing diagnostic-only baseline suites as mandatory release-gate targets.
    - Empty/blank fails closed with RuntimeError so CI never silently skips PG suites.
    """
    spec = (raw_spec or "").strip()
    if not spec:
        raise RuntimeError("pg_suites specification is empty; refusing silent skip.")

    _classifier = _load_classifier_module(project_root)

    tokens = [part.strip() for part in spec.split(",") if part.strip()]
    if not tokens:
        raise RuntimeError("pg_suites specification contained no valid entries.")

    resolved: list[str] = []
    seen: set[str] = set()
    for token in tokens:
        if token == "full":
            for path in list(_classifier.ALL_MANDATORY_RELEASE_GATE_PG_SUITES):
                if path not in seen:
                    seen.add(path)
                    resolved.append(path)
        else:
            if token not in seen:
                seen.add(token)
                resolved.append(token)

    diag_set = set(_classifier.DIAGNOSTIC_BASELINE_PG_SUITES)
    diag_hits = [rel for rel in resolved if rel in diag_set]
    if diag_hits:
        raise RuntimeError(
            f"Diagnostic-only baseline suite(s) cannot run in mandatory release-gate pg_suites: {diag_hits}"
        )

    missing = [rel for rel in resolved if not (project_root / rel).exists()]
    if missing:
        raise RuntimeError(f"Resolved pg_suites path(s) do not exist: {missing}")
    return resolved


GATED_CI_JOBS: tuple[str, ...] = (
    "dependency-reproducibility",
    "backend",
    "pg-release-gate",
    "ai-tests",
    "frontend",
    "e2e",
    "real-app-e2e",
    "rls-concurrency",
    "stale-deployment-recovery",
    "responsive",
    "production-container",
)


def _is_true(outputs: dict[str, Any], key: str) -> bool:
    return str(outputs.get(key, "")).lower() == "true"


def compute_expected_required_jobs(classify_outputs: dict[str, Any]) -> dict[str, bool]:
    """Mirror exact classifier-driven ``if:`` conditions in ``.github/workflows/ci.yml``."""
    force_full = str(classify_outputs.get("force_full", "")).lower() != "false"
    if force_full:
        return {job: True for job in GATED_CI_JOBS}

    be = _is_true(classify_outputs, "backend")
    fe = _is_true(classify_outputs, "frontend")
    mob = _is_true(classify_outputs, "mobile")
    deps = _is_true(classify_outputs, "dependencies")
    pwa = _is_true(classify_outputs, "pwa")
    ctr = _is_true(classify_outputs, "container")
    auth = _is_true(classify_outputs, "auth")
    ten = _is_true(classify_outputs, "tenancy")
    fin = _is_true(classify_outputs, "finance")
    sec = _is_true(classify_outputs, "security")
    cui = _is_true(classify_outputs, "clinical_ui")
    pg_req = _is_true(classify_outputs, "pg_required")
    ai = _is_true(classify_outputs, "ai")

    return {
        "dependency-reproducibility": deps,
        "backend": be,
        "pg-release-gate": pg_req,
        "ai-tests": ai or be,
        "frontend": fe,
        "e2e": (fe and be) or auth or cui,
        "real-app-e2e": fe or be or auth or fin or cui or pg_req,
        "rls-concurrency": ten or auth or sec,
        "stale-deployment-recovery": pwa or fe,
        "responsive": fe or cui or mob,
        "production-container": ctr or deps,
    }


def evaluate_release_gate(needs_map: dict[str, Any]) -> dict[str, Any]:
    """Fail-closed release gate evaluator validating skipped jobs against classify-scope outputs."""
    violations: list[str] = []
    job_statuses: dict[str, dict[str, Any]] = {}

    cls_meta = needs_map.get("classify-scope")
    if not isinstance(cls_meta, dict) or cls_meta.get("result") != "success":
        cls_result = cls_meta.get("result") if isinstance(cls_meta, dict) else "missing"
        violations.append(f"classify-scope:{cls_result}")
        # Fail closed: treat every gated job as required if scope classification did not succeed.
        required_map = {job: True for job in GATED_CI_JOBS}
    else:
        outputs = cls_meta.get("outputs") if isinstance(cls_meta.get("outputs"), dict) else {}
        required_map = compute_expected_required_jobs(outputs)

    for job in GATED_CI_JOBS:
        meta = needs_map.get(job)
        if not isinstance(meta, dict):
            job_statuses[job] = {"required": required_map[job], "result": "missing", "ok": False}
            violations.append(f"{job}:missing")
            continue
        result = str(meta.get("result") or "")
        req = bool(required_map[job])
        if result in ("failure", "cancelled"):
            ok = False
            violations.append(f"{job}:{result}")
        elif req and result != "success":
            ok = False
            violations.append(f"{job}:required_but_{result or 'empty'}")
        elif not req and result not in ("skipped", "success"):
            ok = False
            violations.append(f"{job}:unexpected_{result or 'empty'}")
        else:
            ok = True
        job_statuses[job] = {"required": req, "result": result, "ok": ok}

    return {
        "ok": len(violations) == 0,
        "violations": violations,
        "jobs": job_statuses,
    }


def evaluate_ledger_gates(
    stats: dict[str, Any],
    *,
    fail_on_zero_collected: bool = False,
    fail_on_unexpected_skip: bool = False,
    allow_known_failures: bool = False,
) -> tuple[int, list[str]]:
    """Return (exit_code, gate_failures) for one ledger run."""
    gate_failures: list[str] = []
    for missing in stats.get("missing_targets", []) or []:
        gate_failures.append(f"missing_target:{missing}")
    if fail_on_zero_collected:
        if int(stats.get("collected", 0)) == 0:
            gate_failures.append("zero_tests_collected")
        for zero_file in stats.get("zero_collected_targets", []) or []:
            gate_failures.append(f"zero_tests_collected_per_target:{zero_file}")
    if fail_on_unexpected_skip and int(stats.get("skipped", 0)) > 0:
        gate_failures.append(
            f"unexpected_skips_detected:{int(stats.get('skipped', 0))}"
        )
    if not allow_known_failures:
        setup_errs = int(stats.get("setup_collection_errors", 0))
        if setup_errs > 0:
            gate_failures.append(f"setup_or_collection_errors:{setup_errs}")
        if int(stats.get("returncode", 0)) != 0:
            gate_failures.append(f"pytest_exit_nonzero:{int(stats.get('returncode', 0))}")

    exit_code = 1 if gate_failures else 0
    return exit_code, gate_failures


def main() -> int:
    parser = argparse.ArgumentParser(description="Dentix CI test ledger and PG URL guard (PR-01 / Phase 0.1)")
    parser.add_argument("--check-pg-url", action="store_true", help="Fail closed if DATABASE_URL is missing/non-PG")
    parser.add_argument("--require-test-database-url", action="store_true")
    parser.add_argument("--require-pg-major", type=int, default=None, help="Verify connected PostgreSQL major version")
    parser.add_argument("--inventory-report", action="store_true", help="Emit JSON inventory report for AI, PG, browser")
    parser.add_argument("--list-real-app-e2e-groups", action="store_true", help="List isolated real-app E2E groups")
    parser.add_argument("--run-real-app-e2e-groups", action="store_true", help="Execute isolated real-app E2E groups")
    parser.add_argument("--log-dir", default="/tmp/dentix-real-app-e2e", help="Log directory for grouped real-app E2E runs")
    parser.add_argument("--allow-skips", action="store_true", help="Allow skipped Playwright tests in grouped real-app E2E runs")
    parser.add_argument("--run-lane", default=None, help="Run pytest targets and emit JSON execution ledger")
    parser.add_argument("--resolve-pg-suites", default=None, help="Resolve classifier pg_suites output ('full' or csv)")
    parser.add_argument("--confcutdir", default=None, help="Optional pytest --confcutdir value")
    parser.add_argument("--json-output", default=None, help="Write machine-readable JSON ledger to this path")
    parser.add_argument("--artifacts-dir", default=None, help="Write sanitized per-file XML/logs/summary even on failure")
    parser.add_argument("--diagnostic-synthetic", action="store_true", help="Label run as diagnostic synthetic (non-release)")
    parser.add_argument("--evaluate-release-gate", action="store_true", help="Validate ci-release-gate NEEDS_JSON against classify-scope outputs")
    parser.add_argument("--needs-json", default=None, help="Path to JSON file containing GitHub Actions needs object (defaults to NEEDS_JSON env)")
    parser.add_argument("--fail-on-zero-collected", action="store_true")
    parser.add_argument("--fail-on-unexpected-skip", action="store_true")
    parser.add_argument("--require-pg-url", action="store_true")
    parser.add_argument("--allow-known-failures", action="store_true")
    parser.add_argument("targets", nargs=argparse.REMAINDER)
    args = parser.parse_args()

    def _emit_json(payload: dict[str, Any]) -> None:
        rendered = sanitize_evidence_text(json.dumps(payload, indent=2, sort_keys=True), max_len=0)
        print(rendered)
        if args.json_output:
            out_path = Path(args.json_output)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(rendered + "\n", encoding="utf-8")
        if args.artifacts_dir:
            art_dir = Path(args.artifacts_dir)
            art_dir.mkdir(parents=True, exist_ok=True)
            (art_dir / "summary.json").write_text(rendered + "\n", encoding="utf-8")

    run_kind = "diagnostic_synthetic" if args.diagnostic_synthetic else "release_gate"
    release_assertion = not args.diagnostic_synthetic

    if args.check_pg_url:
        try:
            enforce_required_pg_url(
                database_url=os.getenv("DATABASE_URL"),
                test_database_url=os.getenv("TEST_DATABASE_URL"),
                require_test_database_url=args.require_test_database_url,
            )
            pg_info = None
            if args.require_pg_major is not None:
                pg_info = enforce_pg_major_version(os.environ["DATABASE_URL"], args.require_pg_major)
        except Exception as exc:
            err = {"error": "pg_check_failed", "detail": sanitize_evidence_text(str(exc), max_len=600)}
            print(json.dumps(err), file=sys.stderr)
            return 2
        payload: dict[str, Any] = {"status": "ok", "pg_url_verified": True}
        if pg_info is not None:
            payload["pg_server"] = pg_info
        _emit_json(payload)
        return 0

    if args.evaluate_release_gate:
        raw_needs = (
            Path(args.needs_json).read_text(encoding="utf-8")
            if args.needs_json
            else os.environ.get("NEEDS_JSON", "")
        )
        try:
            needs_map = json.loads(raw_needs)
            if not isinstance(needs_map, dict):
                raise ValueError("NEEDS_JSON must be a JSON object.")
        except Exception as exc:
            err = {"ok": False, "error": "invalid_needs_json", "detail": sanitize_evidence_text(str(exc), max_len=400)}
            _emit_json(err)
            return 2
        report = evaluate_release_gate(needs_map)
        _emit_json(report)
        return 0 if report["ok"] else 1

    if args.inventory_report:
        _emit_json(_build_inventory_report(PROJECT_ROOT))
        return 0

    if args.list_real_app_e2e_groups:
        try:
            groups = resolve_real_app_e2e_groups(PROJECT_ROOT)
        except RuntimeError as exc:
            _emit_json({"error": "invalid_e2e_groups", "detail": sanitize_evidence_text(str(exc), max_len=600)})
            return 2
        files = [spec for g in groups for spec in g["specs"]]
        _emit_json({
            "groups_count": len(groups),
            "files_count": len(files),
            "groups": groups,
            "files": files,
        })
        return 0

    if args.run_real_app_e2e_groups:
        try:
            report = run_real_app_e2e_groups(
                project_root=PROJECT_ROOT,
                log_dir=args.log_dir,
                artifacts_dir=args.artifacts_dir,
                python_bin=sys.executable,
                allow_skips=args.allow_skips,
                diagnostic_synthetic=args.diagnostic_synthetic,
            )
        except RuntimeError as exc:
            _emit_json({
                "lane": "real-app-e2e",
                "run_kind": run_kind,
                "release_assertion": release_assertion,
                "error": "invalid_e2e_groups",
                "detail": sanitize_evidence_text(str(exc), max_len=600),
                "gate_failures": ["invalid_e2e_groups"],
                "returncode": 2,
            })
            return 2
        _emit_json(report)
        return 0 if report["returncode"] == 0 and not report["gate_failures"] else 1

    if args.run_lane:
        targets = [t for t in args.targets if t != "--"]
        if args.resolve_pg_suites is not None:
            try:
                resolved = resolve_pg_suites(args.resolve_pg_suites, PROJECT_ROOT)
            except RuntimeError as exc:
                payload = {
                    "lane": args.run_lane,
                    "run_kind": run_kind,
                    "release_assertion": release_assertion,
                    "error": "invalid_pg_suites",
                    "detail": sanitize_evidence_text(str(exc), max_len=600),
                    "collected": 0,
                    "executed": 0,
                    "skipped": 0,
                    "passed": 0,
                    "failed": 0,
                    "errors": 0,
                    "setup_collection_errors": 0,
                    "runtime_seconds": 0.0,
                    "per_file": [],
                    "zero_collected_targets": [],
                    "missing_targets": [],
                    "failure_reasons": [],
                    "gate_failures": ["invalid_pg_suites"],
                    "returncode": 2,
                }
                _emit_json(payload)
                return 2
            targets = resolved + targets

        pg_info = None
        if args.require_pg_url or args.require_pg_major is not None:
            try:
                enforce_required_pg_url(
                    database_url=os.getenv("DATABASE_URL"),
                    test_database_url=os.getenv("TEST_DATABASE_URL"),
                    require_test_database_url=args.require_test_database_url,
                )
                if args.require_pg_major is not None:
                    pg_info = enforce_pg_major_version(os.environ["DATABASE_URL"], args.require_pg_major)
            except Exception as exc:
                payload = {
                    "lane": args.run_lane,
                    "run_kind": run_kind,
                    "release_assertion": release_assertion,
                    "error": "pg_check_failed",
                    "detail": sanitize_evidence_text(str(exc), max_len=600),
                    "collected": 0,
                    "executed": 0,
                    "skipped": 0,
                    "passed": 0,
                    "failed": 0,
                    "errors": 0,
                    "setup_collection_errors": 0,
                    "runtime_seconds": 0.0,
                    "per_file": [],
                    "zero_collected_targets": [],
                    "missing_targets": [],
                    "failure_reasons": [],
                    "gate_failures": ["pg_check_failed"],
                    "returncode": 2,
                }
                _emit_json(payload)
                print(json.dumps({"error": "missing_pg_url", "detail": payload["detail"]}), file=sys.stderr)
                return 2

        extra_args = ["--no-cov", "-o", "addopts=", "--tb=short"]
        if args.confcutdir:
            extra_args.append(f"--confcutdir={args.confcutdir}")
        stats = run_pytest_with_ledger(
            targets,
            cwd=PROJECT_ROOT,
            extra_args=extra_args,
            artifacts_dir=args.artifacts_dir,
        )
        exit_code, gate_failures = evaluate_ledger_gates(
            stats,
            fail_on_zero_collected=args.fail_on_zero_collected,
            fail_on_unexpected_skip=args.fail_on_unexpected_skip,
            allow_known_failures=args.allow_known_failures,
        )
        result_payload: dict[str, Any] = {
            "lane": args.run_lane,
            "run_kind": run_kind,
            "release_assertion": release_assertion,
            "targets": targets,
            "gate_failures": gate_failures,
            **stats,
        }
        if pg_info is not None:
            result_payload["pg_server"] = pg_info
        _emit_json(result_payload)
        return exit_code

    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
