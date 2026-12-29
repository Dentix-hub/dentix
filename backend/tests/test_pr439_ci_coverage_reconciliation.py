"""PR439 local CI coverage reconciliation tests & negative controls.

Verifies without touching any live DB, browser, or GitHub API that:
1. Every PR-numbered, Phase 1, and R005/R012 PG suite is explicitly registered
   in mandatory CI paths and kept disjoint from diagnostic-only suites.
2. Zero backend/ci_tests/test_*.py files are orphaned from mandatory CI or
   diagnostic-only tracking.
3. Scheduled/manual/full PG resolution includes all 45 mandatory PG suites and
   refuses diagnostic-only suites, empty specs, and missing paths.
4. Service/domain routing and direct backend/ci_tests/ edits route properly and
   fail closed for unknown/conftest/diagnostic edits.
5. All 24 real-app E2E correction specs are assigned across 7 isolated groups
   (fresh DB for phase0 hardcoded IDs 200/202, isolated split-origin CORS env
   for r006), dynamically picking up future pr439*.spec.ts files.
6. Multi-group E2E runner fails closed on nonzero exit, missing/invalid JSON,
   zero-collected/omitted specs, unexpected skips, and non-empty gate_failures,
   while keeping diagnostic_synthetic distinct from release_gate.
7. .github/workflows/ci.yml parses cleanly, preserves job display names and
   mandatory release gates, and uploads sanitized artifacts only.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CLASSIFIER_PATH = PROJECT_ROOT / ".github" / "scripts" / "classify_ci_scope.py"
LEDGER_PATH = PROJECT_ROOT / ".github" / "scripts" / "run_ci_test_ledger.py"
CI_WORKFLOW_PATH = PROJECT_ROOT / ".github" / "workflows" / "ci.yml"


def _load_module(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


classifier = _load_module("classify_ci_scope_pr439_mod", CLASSIFIER_PATH)
ledger = _load_module("run_ci_test_ledger_pr439_mod", LEDGER_PATH)


def test_pr_phase1_and_remediation_pg_registries_cover_all_disk_files():
    ci_tests_dir = PROJECT_ROOT / "backend" / "ci_tests"

    disk_pr = sorted(
        str(p.relative_to(PROJECT_ROOT))
        for p in ci_tests_dir.glob("test_pr*.py")
        if re.match(r"^test_pr\d+", p.name)
    )
    disk_phase0 = sorted(
        str(p.relative_to(PROJECT_ROOT))
        for p in ci_tests_dir.glob("test_phase0*_pg.py")
    )
    disk_phase1 = sorted(
        str(p.relative_to(PROJECT_ROOT))
        for p in ci_tests_dir.glob("test_phase1*_pg.py")
    )
    disk_remediation = sorted(
        str(p.relative_to(PROJECT_ROOT))
        for p in ci_tests_dir.glob("test_r*.py")
        if re.match(r"^test_r\d+", p.name)
    )

    pr_release = set(classifier.PR_RELEASE_GATE_PG_SUITES)
    diag = set(classifier.DIAGNOSTIC_BASELINE_PG_SUITES)
    phase0 = set(classifier.PHASE0_REGRESSION_PG_SUITES)
    phase1 = set(classifier.PHASE1_REGRESSION_PG_SUITES)
    remediation = set(classifier.REMEDIATION_PG_SUITES)
    all_mandatory = set(classifier.ALL_MANDATORY_RELEASE_GATE_PG_SUITES)

    assert len(classifier.PR_RELEASE_GATE_PG_SUITES) == 30
    assert len(classifier.PHASE0_REGRESSION_PG_SUITES) == 1
    assert len(classifier.PHASE1_REGRESSION_PG_SUITES) == 9
    assert len(classifier.REMEDIATION_PG_SUITES) == 2
    assert len(classifier.ALL_MANDATORY_RELEASE_GATE_PG_SUITES) == 45
    assert len(all_mandatory) == 45, "Duplicate entry in ALL_MANDATORY_RELEASE_GATE_PG_SUITES"

    assert set(classifier.AUTH_PERFORMANCE_PG_SUITES) == {
        "backend/ci_tests/test_auth_login_responsiveness_pg.py",
        "backend/ci_tests/test_t070_latency_optimizations_pg.py",
    }
    assert set(disk_pr) == (pr_release | diag)
    assert set(disk_phase0) == phase0
    assert set(disk_phase1) == phase1
    assert set(disk_remediation) == remediation
    assert pr_release.isdisjoint(diag)
    assert all_mandatory.isdisjoint(diag)
    assert classifier.ANNUAL_PG_SUITES == ["backend/ci_tests/test_t072_real_annual_acceptance_pg.py"]
    assert all_mandatory == (pr_release | phase0 | phase1 | remediation | set(classifier.AUTH_PERFORMANCE_PG_SUITES) | set(classifier.ANNUAL_PG_SUITES))


def test_zero_orphaned_backend_ci_tests_anywhere():
    ci_tests_dir = PROJECT_ROOT / "backend" / "ci_tests"
    ci_yml_text = CI_WORKFLOW_PATH.read_text(encoding="utf-8")

    all_disk = sorted(
        str(p.relative_to(PROJECT_ROOT))
        for p in ci_tests_dir.glob("test_*.py")
    )
    tracked = set(classifier.ALL_MANDATORY_RELEASE_GATE_PG_SUITES) | set(
        classifier.DIAGNOSTIC_BASELINE_PG_SUITES
    )
    orphaned = [rel for rel in all_disk if rel not in tracked and rel not in ci_yml_text]
    assert orphaned == [], f"Orphaned backend/ci_tests files: {orphaned}"


def test_resolve_pg_suites_full_and_negative_controls():
    resolved_full = ledger.resolve_pg_suites("full", PROJECT_ROOT)
    assert len(resolved_full) == 45
    assert set(resolved_full) == set(classifier.ALL_MANDATORY_RELEASE_GATE_PG_SUITES)
    assert "backend/ci_tests/test_pr02_tier_a_baseline_pg.py" not in resolved_full

    for expected in (
        "backend/ci_tests/test_pr439_expenses_stats_pg.py",
        "backend/ci_tests/test_pr439_m5_payroll_containment_pg.py",
        "backend/ci_tests/test_pr439_r006_ai_payment_confirm_pg.py",
        "backend/ci_tests/test_pr439_r013_cash_reporting_pg.py",
        "backend/ci_tests/test_pr439_r014_accrual_reporting_pg.py",
        "backend/ci_tests/test_phase0_red_regressions_pg.py",
        "backend/ci_tests/test_phase1_commission_integrity_pg.py",
        "backend/ci_tests/test_phase1_r001_r002_identity_pg.py",
        "backend/ci_tests/test_phase1_r003_r006_epoch_discovery_pg.py",
        "backend/ci_tests/test_phase1_r004_adjustment_identity_pg.py",
        "backend/ci_tests/test_phase1_r006_fenced_intent_migration_pg.py",
        "backend/ci_tests/test_phase1_r006_server_restore_race_pg.py",
        "backend/ci_tests/test_phase1_r007_atomic_commits_pg.py",
        "backend/ci_tests/test_phase1_r008_exact_replay_pg.py",
        "backend/ci_tests/test_phase1_r009_patient_safety_pg.py",
        "backend/ci_tests/test_r005_payment_void_pg.py",
        "backend/ci_tests/test_r012_patient_position_pg.py",
    ):
        assert expected in resolved_full, f"Missing from full resolution: {expected}"

    # Negative controls: diagnostic-only, empty, and missing suites must fail closed.
    with pytest.raises(RuntimeError, match="[Dd]iagnostic"):
        ledger.resolve_pg_suites("backend/ci_tests/test_pr02_tier_a_baseline_pg.py", PROJECT_ROOT)
    with pytest.raises(RuntimeError, match="[Dd]iagnostic"):
        ledger.resolve_pg_suites(
            "backend/ci_tests/test_r005_payment_void_pg.py,backend/ci_tests/test_pr02_tier_a_baseline_pg.py",
            PROJECT_ROOT,
        )
    with pytest.raises(RuntimeError):
        ledger.resolve_pg_suites("", PROJECT_ROOT)
    with pytest.raises(RuntimeError):
        ledger.resolve_pg_suites("backend/ci_tests/test_does_not_exist_pg.py", PROJECT_ROOT)


def test_service_routing_covers_all_16_new_pg_suites_and_key_paths():
    mapped_union = {
        suite
        for suites in classifier.SERVICE_PG_SUITE_MAP.values()
        for suite in suites
    }
    expected_new = (
        set(classifier.PHASE1_REGRESSION_PG_SUITES)
        | set(classifier.REMEDIATION_PG_SUITES)
        | set(classifier.AUTH_PERFORMANCE_PG_SUITES)
        | {
            "backend/ci_tests/test_pr05_t016_writer_fence_pg.py",
            "backend/ci_tests/test_pr439_attachment_restore_pg.py",
            "backend/ci_tests/test_pr439_restore_number_start_pg.py",
            "backend/ci_tests/test_pr439_http_gaps_pg.py",
            "backend/ci_tests/test_pr439_recovery_pg.py",
            "backend/ci_tests/test_pr439_expenses_stats_pg.py",
            "backend/ci_tests/test_pr439_m5_payroll_containment_pg.py",
            "backend/ci_tests/test_pr439_r006_ai_payment_confirm_pg.py",
            "backend/ci_tests/test_pr439_r013_cash_reporting_pg.py",
            "backend/ci_tests/test_pr439_r014_accrual_reporting_pg.py",
        }
    )
    assert expected_new.issubset(mapped_union), (
        f"New suites missing from SERVICE_PG_SUITE_MAP: {sorted(expected_new - mapped_union)}"
    )

    for rel in mapped_union:
        assert (PROJECT_ROOT / rel).exists(), f"SERVICE_PG_SUITE_MAP references missing path: {rel}"

    # All 8 core areas + AI route cleanly.
    for path, expected_flag in (
        ("backend/services/accounting_service.py", "accounting"),
        ("backend/services/inventory_service.py", "inventory"),
        ("backend/services/lab_service.py", "lab"),
        ("backend/services/onboarding_service.py", "onboarding"),
        ("backend/crud/appointment.py", "appointment"),
        ("backend/services/patient_service.py", "patient"),
        ("backend/services/treatment_service.py", "treatment"),
        ("backend/services/installment_service.py", "installment"),
        ("backend/ai/service.py", "ai"),
    ):
        res = classifier.classify_files([path], event_name="pull_request")
        assert res[expected_flag] is True
        assert res["pg_required"] is True

    # Newly hardened financial/reporting/payroll/restore paths force full + accounting.
    for path in (
        "backend/routers/payroll.py",
        "backend/services/payroll_service.py",
        "backend/crud/reporting.py",
        "backend/services/reporting_service.py",
        "backend/services/restore_service.py",
    ):
        res = classifier.classify_files([path], event_name="pull_request")
        assert res["backend"] is True
        assert res["accounting"] is True
        assert res["pg_required"] is True
        assert res["pg_suites"] == ["full"]

    # Direct edits to every mandatory PG suite always schedule pg_required and include itself (or full).
    for suite in classifier.ALL_MANDATORY_RELEASE_GATE_PG_SUITES:
        res = classifier.classify_files([suite], event_name="pull_request")
        assert res["backend"] is True
        assert res["pg_required"] is True
        assert res["pg_suites"] == ["full"] or suite in res["pg_suites"]

    # Direct edits to conftest, diagnostic baseline, or unregistered future numbered tests fail closed.
    for fail_closed_path in (
        "backend/ci_tests/conftest.py",
        "backend/ci_tests/test_pr02_tier_a_baseline_pg.py",
        "backend/ci_tests/test_pr999_future_pg.py",
        "backend/ci_tests/test_phase2_future_pg.py",
        "backend/ci_tests/test_r999_future_pg.py",
    ):
        res = classifier.classify_files([fail_closed_path], event_name="pull_request")
        assert res["backend"] is True
        assert res["force_full"] is True
        assert res["pg_required"] is True
        assert res["pg_suites"] == ["full"]


def test_real_app_e2e_groups_cover_all_24_specs_and_isolate_db_and_cors():
    groups = ledger.resolve_real_app_e2e_groups(PROJECT_ROOT)
    by_name = {g["name"]: g for g in groups}
    assert list(by_name.keys()) == [
        "phase0-baseline",
        "phase1-regressions",
        "r005-remediation",
        "r006-split-origin-cors",
        "annual-acceptance",
        "t041-controls",
        "pr439-remediation",
    ]

    all_specs = [s for g in groups for s in g["specs"]]
    assert len(all_specs) == len(set(all_specs)), "Specs must be disjoint across groups"
    assert len(all_specs) == 24

    # Phase 0 baseline isolated for hardcoded patient IDs 200 and 202.
    assert by_name["phase0-baseline"]["specs"] == [
        "frontend/e2e/real-app-smoke.spec.ts",
        "frontend/e2e/phase0-red-regressions.spec.ts",
    ]
    assert "200" in by_name["phase0-baseline"]["isolation_reason"]

    # Split-origin CORS spec isolated in its own group.
    assert by_name["r006-split-origin-cors"]["specs"] == [
        "frontend/e2e/r006-split-origin-cors-epoch-refresh.spec.ts",
    ]
    assert "cors" in by_name["r006-split-origin-cors"]["isolation_reason"].lower()

    # Phase 1, R005, and PR439 specs fully represented.
    assert by_name["annual-acceptance"]["specs"] == ["frontend/e2e/t072-real-annual-acceptance.spec.ts"]
    assert by_name["t041-controls"]["specs"] == ["frontend/e2e/pr439-t041-controls.spec.ts"]
    assert len(by_name["phase1-regressions"]["specs"]) == 8
    assert by_name["r005-remediation"]["specs"] == ["frontend/e2e/r005-payment-void.spec.ts"]
    assert len(by_name["pr439-remediation"]["specs"]) == 10

    for rel in all_specs:
        assert (PROJECT_ROOT / rel).is_file(), f"Missing E2E spec: {rel}"

    # CLI listing succeeds and reports all 7 groups.
    proc = subprocess.run(
        [sys.executable, str(LEDGER_PATH), "--list-real-app-e2e-groups"],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    cli_payload = json.loads(proc.stdout)
    assert cli_payload["groups_count"] == 7
    assert cli_payload["files_count"] == 24


def test_real_app_e2e_groups_dynamic_pr439_discovery_and_missing_spec_rejection(tmp_path):
    e2e_dir = tmp_path / "frontend" / "e2e"
    e2e_dir.mkdir(parents=True)

    # Seed every explicitly registered spec in tmp_path.
    all_registered = (
        list(classifier.REAL_APP_E2E_PHASE0_SPECS)
        + list(classifier.REAL_APP_E2E_PHASE1_SPECS)
        + list(classifier.REAL_APP_E2E_REMEDIATION_SPECS)
        + list(classifier.REAL_APP_E2E_ANNUAL_SPECS)
        + list(classifier.REAL_APP_E2E_T041_SPECS)
        + list(classifier.REAL_APP_E2E_PR439_SPECS)
    )
    for rel in all_registered:
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("// stub spec\n", encoding="utf-8")

    # Add a future pr439*.spec.ts file to verify dynamic pickup.
    future_spec = "frontend/e2e/pr439-future-slice.spec.ts"
    (tmp_path / future_spec).write_text("// future spec\n", encoding="utf-8")

    groups = ledger.resolve_real_app_e2e_groups(tmp_path)
    by_name = {g["name"]: g for g in groups}
    assert future_spec in by_name["pr439-remediation"]["specs"]
    assert len(by_name["pr439-remediation"]["specs"]) == 11

    # Negative control: deleting any mandatory registered spec fails closed.
    (tmp_path / "frontend/e2e/pr439-expenses-stats.spec.ts").unlink()
    with pytest.raises(RuntimeError, match="Missing mandatory real-app E2E"):
        ledger.resolve_real_app_e2e_groups(tmp_path)


def _write_fake_e2e_runner(path: Path, body: str) -> Path:
    path.write_text(body, encoding="utf-8")
    return path


def _make_fake_project(tmp_path: Path) -> Path:
    proj = tmp_path / "proj"
    all_registered = (
        list(classifier.REAL_APP_E2E_PHASE0_SPECS)
        + list(classifier.REAL_APP_E2E_PHASE1_SPECS)
        + list(classifier.REAL_APP_E2E_REMEDIATION_SPECS)
        + list(classifier.REAL_APP_E2E_ANNUAL_SPECS)
        + list(classifier.REAL_APP_E2E_T041_SPECS)
        + list(classifier.REAL_APP_E2E_PR439_SPECS)
    )
    for rel in all_registered:
        p = proj / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("// stub\n", encoding="utf-8")
    return proj


def test_run_real_app_e2e_groups_positive_and_negative_controls(tmp_path):
    proj = _make_fake_project(tmp_path)

    # Positive control: all 7 groups succeed with verified per-spec counts.
    ok_runner = _write_fake_e2e_runner(
        tmp_path / "runner_ok.py",
        """
import json, sys
from pathlib import Path

args = sys.argv[1:]
json_out = Path(args[args.index("--json-output") + 1])
specs = [a for i, a in enumerate(args) if a.endswith(".spec.ts")]
per_file = []
for s in specs:
    key = s.replace("frontend/e2e/", "")
    per_file.append({
        "file": key, "collected": 1, "executed": 1, "passed": 1,
        "failed": 0, "skipped": 0, "runtime_seconds": 0.1, "failures": [],
    })
json_out.parent.mkdir(parents=True, exist_ok=True)
json_out.write_text(json.dumps({
    "runner": "real_app_e2e", "playwright_returncode": 0, "runtime_seconds": 0.5,
    "collected": len(specs), "executed": len(specs), "passed": len(specs),
    "failed": 0, "skipped": 0, "zero_collected_targets": [],
    "per_file": per_file, "gate_failures": [],
}), encoding="utf-8")
sys.exit(0)
""",
    )
    res_ok = ledger.run_real_app_e2e_groups(
        project_root=proj,
        log_dir=tmp_path / "logs_ok",
        artifacts_dir=tmp_path / "art_ok",
        python_bin=sys.executable,
        runner_script=ok_runner,
    )
    assert res_ok["returncode"] == 0
    assert res_ok["gate_failures"] == []
    assert res_ok["collected"] == 24
    assert res_ok["passed"] == 24
    assert res_ok["failed"] == 0
    assert res_ok["skipped"] == 0
    assert res_ok["run_kind"] == "release_gate"
    assert res_ok["release_assertion"] is True
    assert len(res_ok["groups"]) == 7

    # Diagnostic synthetic labeling stays distinct from release_gate.
    res_diag = ledger.run_real_app_e2e_groups(
        project_root=proj,
        log_dir=tmp_path / "logs_diag",
        artifacts_dir=tmp_path / "art_diag",
        python_bin=sys.executable,
        diagnostic_synthetic=True,
        runner_script=ok_runner,
    )
    assert res_diag["returncode"] == 0
    assert res_diag["run_kind"] == "diagnostic_synthetic"
    assert res_diag["release_assertion"] is False

    # Negative control 1: nonzero exit in one group is NOT swallowed.
    fail_runner = _write_fake_e2e_runner(
        tmp_path / "runner_fail.py",
        """
import json, sys
from pathlib import Path

args = sys.argv[1:]
json_out = Path(args[args.index("--json-output") + 1])
specs = [a for a in args if a.endswith(".spec.ts")]
is_bad = any("r005-payment-void" in s for s in specs)
per_file = [{
    "file": s.replace("frontend/e2e/", ""), "collected": 1, "executed": 1,
    "passed": 0 if is_bad else 1, "failed": 1 if is_bad else 0,
    "skipped": 0, "runtime_seconds": 0.1, "failures": [],
} for s in specs]
json_out.parent.mkdir(parents=True, exist_ok=True)
json_out.write_text(json.dumps({
    "runner": "real_app_e2e", "playwright_returncode": 1 if is_bad else 0,
    "runtime_seconds": 0.5, "collected": len(specs), "executed": len(specs),
    "passed": 0 if is_bad else len(specs), "failed": len(specs) if is_bad else 0,
    "skipped": 0, "zero_collected_targets": [], "per_file": per_file,
    "gate_failures": ["tests_failed:1"] if is_bad else [],
}), encoding="utf-8")
sys.exit(1 if is_bad else 0)
""",
    )
    res_fail = ledger.run_real_app_e2e_groups(
        project_root=proj,
        log_dir=tmp_path / "logs_fail",
        artifacts_dir=tmp_path / "art_fail",
        python_bin=sys.executable,
        runner_script=fail_runner,
    )
    assert res_fail["returncode"] == 1
    assert len(res_fail["groups"]) == 7, "All groups must still run to collect full evidence"
    assert any("r005-remediation" in f for f in res_fail["gate_failures"])

    # Negative control 2: exit 0 with missing JSON summary fails closed.
    missing_json_runner = _write_fake_e2e_runner(
        tmp_path / "runner_nojson.py",
        "import sys; sys.exit(0)\n",
    )
    res_nojson = ledger.run_real_app_e2e_groups(
        project_root=proj,
        log_dir=tmp_path / "logs_nojson",
        artifacts_dir=tmp_path / "art_nojson",
        python_bin=sys.executable,
        runner_script=missing_json_runner,
    )
    assert res_nojson["returncode"] == 1
    assert any("missing_or_invalid_summary" in f for f in res_nojson["gate_failures"])

    # Negative control 3: exit 0 with omitted/zero-collected spec fails closed.
    zero_runner = _write_fake_e2e_runner(
        tmp_path / "runner_zero.py",
        """
import json, sys
from pathlib import Path

args = sys.argv[1:]
json_out = Path(args[args.index("--json-output") + 1])
specs = [a for a in args if a.endswith(".spec.ts")]
per_file = []
for s in specs:
    if "r006-split-origin" in s:
        continue
    per_file.append({
        "file": s.replace("frontend/e2e/", ""), "collected": 1, "executed": 1,
        "passed": 1, "failed": 0, "skipped": 0, "runtime_seconds": 0.1, "failures": [],
    })
json_out.parent.mkdir(parents=True, exist_ok=True)
json_out.write_text(json.dumps({
    "runner": "real_app_e2e", "playwright_returncode": 0, "runtime_seconds": 0.1,
    "collected": len(per_file), "executed": len(per_file), "passed": len(per_file),
    "failed": 0, "skipped": 0, "zero_collected_targets": [], "per_file": per_file,
    "gate_failures": [],
}), encoding="utf-8")
sys.exit(0)
""",
    )
    res_zero = ledger.run_real_app_e2e_groups(
        project_root=proj,
        log_dir=tmp_path / "logs_zero",
        artifacts_dir=tmp_path / "art_zero",
        python_bin=sys.executable,
        runner_script=zero_runner,
    )
    assert res_zero["returncode"] == 1
    assert any("unverified_or_zero_collected" in f and "r006-split-origin" in f for f in res_zero["gate_failures"])

    # Negative control 4: exit 0 with unexpected skip fails closed.
    skip_runner = _write_fake_e2e_runner(
        tmp_path / "runner_skip.py",
        """
import json, sys
from pathlib import Path

args = sys.argv[1:]
json_out = Path(args[args.index("--json-output") + 1])
specs = [a for a in args if a.endswith(".spec.ts")]
is_skip = any("pr439-expenses-stats" in s for s in specs)
per_file = [{
    "file": s.replace("frontend/e2e/", ""), "collected": 1,
    "executed": 0 if (is_skip and "pr439-expenses-stats" in s) else 1,
    "passed": 0 if (is_skip and "pr439-expenses-stats" in s) else 1,
    "failed": 0, "skipped": 1 if (is_skip and "pr439-expenses-stats" in s) else 0,
    "runtime_seconds": 0.1, "failures": [],
} for s in specs]
json_out.parent.mkdir(parents=True, exist_ok=True)
json_out.write_text(json.dumps({
    "runner": "real_app_e2e", "playwright_returncode": 0, "runtime_seconds": 0.1,
    "collected": len(specs), "executed": len(specs) - (1 if is_skip else 0),
    "passed": len(specs) - (1 if is_skip else 0), "failed": 0,
    "skipped": 1 if is_skip else 0, "zero_collected_targets": [],
    "per_file": per_file, "gate_failures": [],
}), encoding="utf-8")
sys.exit(0)
""",
    )
    res_skip = ledger.run_real_app_e2e_groups(
        project_root=proj,
        log_dir=tmp_path / "logs_skip",
        artifacts_dir=tmp_path / "art_skip",
        python_bin=sys.executable,
        runner_script=skip_runner,
    )
    assert res_skip["returncode"] == 1
    assert any("unexpected_skips" in f for f in res_skip["gate_failures"])

    # Negative control 5: exit 0 with non-empty gate_failures fails closed.
    gf_runner = _write_fake_e2e_runner(
        tmp_path / "runner_gf.py",
        """
import json, sys
from pathlib import Path

args = sys.argv[1:]
json_out = Path(args[args.index("--json-output") + 1])
specs = [a for a in args if a.endswith(".spec.ts")]
per_file = [{
    "file": s.replace("frontend/e2e/", ""), "collected": 1, "executed": 1,
    "passed": 1, "failed": 0, "skipped": 0, "runtime_seconds": 0.1, "failures": [],
} for s in specs]
is_gf = any("phase0-red-regressions" in s for s in specs)
json_out.parent.mkdir(parents=True, exist_ok=True)
json_out.write_text(json.dumps({
    "runner": "real_app_e2e", "playwright_returncode": 0, "runtime_seconds": 0.1,
    "collected": len(specs), "executed": len(specs), "passed": len(specs),
    "failed": 0, "skipped": 0, "zero_collected_targets": [], "per_file": per_file,
    "gate_failures": ["synthetic_gate_violation"] if is_gf else [],
}), encoding="utf-8")
sys.exit(0)
""",
    )
    res_gf = ledger.run_real_app_e2e_groups(
        project_root=proj,
        log_dir=tmp_path / "logs_gf",
        artifacts_dir=tmp_path / "art_gf",
        python_bin=sys.executable,
        runner_script=gf_runner,
    )
    assert res_gf["returncode"] == 1
    assert any("synthetic_gate_violation" in f for f in res_gf["gate_failures"])


def test_ci_workflow_preserves_gates_and_wires_grouped_real_app_e2e():
    wf = yaml.load(CI_WORKFLOW_PATH.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    jobs = wf["jobs"]

    # Job IDs and display names preserved for branch protection.
    assert jobs["pg-release-gate"]["name"] == "PostgreSQL Release-Gate Suites"
    assert jobs["real-app-e2e"]["name"] == "Real-App E2E & Phase 0 Regressions (Playwright)"
    assert jobs["ci-release-gate"]["name"] == "Phase 0 Mandatory Release Gate"
    assert len(jobs) == 13

    # PG release-gate keeps fail-closed flags and bumped timeout.
    assert int(jobs["pg-release-gate"]["timeout-minutes"]) >= 45
    pg_steps = jobs["pg-release-gate"]["steps"]
    pg_step = next(s for s in pg_steps if "PR PostgreSQL release-gate suites" in s.get("name", ""))
    assert "continue-on-error" not in pg_step
    assert "--resolve-pg-suites" in pg_step["run"]
    assert "--require-pg-major 15" in pg_step["run"]
    assert "--fail-on-zero-collected" in pg_step["run"]
    assert "--fail-on-unexpected-skip" in pg_step["run"]
    assert "Phase 0/1" in pg_step["name"]
    assert "R005/R012" in pg_step["name"]

    # Diagnostic Tier A remains strictly separate and labeled diagnostic-synthetic.
    tier_a = next(s for s in pg_steps if "Tier A baseline" in s.get("name", ""))
    assert "--diagnostic-synthetic" in tier_a["run"]
    assert "test_pr02_tier_a_baseline_pg.py" in tier_a["run"]

    # Real-app E2E uses grouped fail-closed ledger runner with bumped timeout and sanitized uploads.
    assert int(jobs["real-app-e2e"]["timeout-minutes"]) >= 50
    e2e_steps = jobs["real-app-e2e"]["steps"]
    run_step = next(s for s in e2e_steps if s.get("name", "").startswith("Run real-app E2E"))
    assert "continue-on-error" not in run_step
    assert "run_ci_test_ledger.py" in run_step["run"]
    assert "--run-real-app-e2e-groups" in run_step["run"]
    assert "--json-output /tmp/ci-ledger-real-app-e2e.json" in run_step["run"]
    assert "--artifacts-dir /tmp/ci-evidence-real-app-e2e" in run_step["run"]

    upload_step = next(s for s in e2e_steps if "Upload sanitized real-app E2E" in s.get("name", ""))
    upload_path = str(upload_step.get("with", {}).get("path", ""))
    assert "/tmp/ci-ledger-real-app-e2e.json" in upload_path
    assert "/tmp/ci-evidence-real-app-e2e" in upload_path
    assert "playwright-report" not in upload_path
    assert "frontend/test-results" not in upload_path

    # Inventory report includes pg_release_gate and real_app_e2e summaries while keeping existing keys.
    inv = ledger._build_inventory_report(PROJECT_ROOT)
    for k in ("ai", "pg_candidates", "browser", "pg_release_gate", "real_app_e2e"):
        assert k in inv
    assert inv["pg_release_gate"]["files_count"] == 45
    assert inv["pg_release_gate"]["diagnostic_files_count"] == 1
    assert inv["real_app_e2e"]["groups_count"] == 7
    assert inv["real_app_e2e"]["files_count"] == 24
    assert os.path.isfile(LEDGER_PATH)


@pytest.mark.parametrize("path", ["backend/routers/metrics.py", "backend/utils/audit_logger.py"])
def test_finance_dependencies_trigger_full_suite(path):
    res = classifier.classify_files([path], event_name="pull_request")
    assert res["pg_required"] and res["pg_suites"] == ["full"]


@pytest.mark.parametrize("fault", ["empty", "wrong_sum", "missing", "duplicate", "browser_error", "counter_type"])
def test_contradictory_e2e_evidence_is_rejected(tmp_path, fault):
    proj = _make_fake_project(tmp_path)
    runner = _write_fake_e2e_runner(tmp_path / "inconsistent.py", f"fault = {fault!r}\n" + """
import json, sys
from pathlib import Path
targets = [s for s in sys.argv if s.endswith(".spec.ts")]
n = len(targets)
rows = [dict(file=s, collected=1, executed=1, passed=1, failed=0, skipped=0) for s in targets]
result = dict(runner="real_app_e2e", playwright_returncode=0, collected=n,
              executed=n, passed=n, failed=0, skipped=0, per_file=rows)
if fault == "empty":
    for row in rows:
        row.update(executed=0, passed=0)
    result.update(executed=0, passed=0)
elif fault == "wrong_sum":
    result.update(collected=n+1, executed=n+1, passed=n+1)
elif fault == "missing":
    del rows[0]["executed"]
elif fault == "duplicate":
    rows.append(rows[0])
elif fault == "browser_error":
    result["playwright_returncode"] = 1
elif fault == "counter_type":
    rows[0]["passed"] = True
Path(sys.argv[sys.argv.index("--json-output")+1]).write_text(json.dumps(result))
""")
    res = ledger.run_real_app_e2e_groups(project_root=proj, log_dir=tmp_path / "logs", runner_script=runner)
    assert res["returncode"] == 1
    assert res["gate_failures"]
