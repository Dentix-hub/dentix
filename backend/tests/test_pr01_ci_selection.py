"""PR-01 acceptance tests for CI scope selection, skip ledger, and PG URL guard (T-003, T-004)."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CLASSIFIER_PATH = PROJECT_ROOT / ".github" / "scripts" / "classify_ci_scope.py"
LEDGER_PATH = PROJECT_ROOT / ".github" / "scripts" / "run_ci_test_ledger.py"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


classifier = _load_module("classify_ci_scope_test_mod", CLASSIFIER_PATH)
ledger = _load_module("run_ci_test_ledger_test_mod", LEDGER_PATH)


@pytest.mark.parametrize(
    "changed_path,expected_flag",
    [
        ("backend/services/accounting_service.py", "accounting"),
        ("backend/services/inventory_service.py", "inventory"),
        ("backend/services/lab_service.py", "lab"),
        ("backend/services/onboarding_service.py", "onboarding"),
        ("backend/crud/appointment.py", "appointment"),
        ("backend/services/patient_service.py", "patient"),
        ("backend/services/treatment_service.py", "treatment"),
        ("backend/services/installment_service.py", "installment"),
    ],
)
def test_t003_each_of_eight_services_schedules_relevant_pg_suite(changed_path, expected_flag):
    result = classifier.classify_files([changed_path], event_name="pull_request")
    assert result["backend"] is True
    assert result[expected_flag] is True
    assert result["pg_required"] is True
    suites = result["pg_suites"]
    assert isinstance(suites, list) and len(suites) > 0
    if suites != ["full"]:
        for rel in suites:
            assert (PROJECT_ROOT / rel).exists(), f"Mapped suite missing: {rel}"


def test_t003_empty_diff_and_unrecognized_path_fall_back_to_full():
    empty_res = classifier.classify_files([], event_name="pull_request")
    assert empty_res["force_full"] is True
    assert empty_res["pg_required"] is True
    assert empty_res["pg_suites"] == ["full"]

    unknown_res = classifier.classify_files(["custom/unmapped_file.xyz"], event_name="pull_request")
    assert unknown_res["force_full"] is True
    assert unknown_res["pg_required"] is True
    assert unknown_res["pg_suites"] == ["full"]


def test_t003_missing_or_non_pg_url_fails_required_job():
    env_missing = {k: v for k, v in os.environ.items() if k not in {"DATABASE_URL", "TEST_DATABASE_URL"}}
    missing = subprocess.run(
        [sys.executable, str(LEDGER_PATH), "--check-pg-url"],
        cwd=PROJECT_ROOT,
        env=env_missing,
        capture_output=True,
        text=True,
    )
    assert missing.returncode == 2
    assert "missing_pg_url" in missing.stderr

    env_sqlite = {**env_missing, "DATABASE_URL": "sqlite:///:memory:"}
    sqlite = subprocess.run(
        [sys.executable, str(LEDGER_PATH), "--check-pg-url"],
        cwd=PROJECT_ROOT,
        env=env_sqlite,
        capture_output=True,
        text=True,
    )
    assert sqlite.returncode == 2

    env_pg = {
        **env_missing,
        "DATABASE_URL": "postgresql://u:p@127.0.0.1:55432/dentix_synth_abc123",
        "TEST_DATABASE_URL": "postgresql://u:p@127.0.0.1:55432/dentix_synth_abc123",
    }
    valid = subprocess.run(
        [sys.executable, str(LEDGER_PATH), "--check-pg-url", "--require-test-database-url"],
        cwd=PROJECT_ROOT,
        env=env_pg,
        capture_output=True,
        text=True,
    )
    assert valid.returncode == 0
    assert json.loads(valid.stdout)["pg_url_verified"] is True


def test_t004_inventory_discovers_ai_35_pg_candidates_and_browser_specs():
    inventory = ledger.discover_test_inventory(PROJECT_ROOT)
    assert len(inventory["ai_test_files"]) >= 8
    assert len(inventory["pg_candidate_files"]) >= 35
    assert len(inventory["browser_spec_files"]) >= 15


def test_t004_ledger_reports_collected_executed_skipped_passed_failed_separately(tmp_path):
    sample_test = tmp_path / "test_ledger_sample.py"
    sample_test.write_text(
        """
import pytest

def test_pass():
    assert 1 + 1 == 2

@pytest.mark.skip(reason="intentional skip control")
def test_skip():
    assert True

def test_fail():
    assert False
""",
        encoding="utf-8",
    )
    stats = ledger.run_pytest_with_ledger(
        [str(sample_test)],
        python_bin=sys.executable,
        cwd=tmp_path,
        env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")},
        extra_args=["--noconftest", "--no-cov", "-o", "addopts="],
    )
    assert stats["collected"] == 3
    assert stats["executed"] == 2
    assert stats["skipped"] == 1
    assert stats["passed"] == 1
    assert stats["failed"] == 1
    assert len(stats["skipped_nodeids"]) == 1
    assert stats["returncode"] != 0


def test_t004_inventory_report_cli_returns_all_lanes():
    proc = subprocess.run(
        [sys.executable, str(LEDGER_PATH), "--inventory-report"],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    for lane in ("ai", "pg_candidates", "browser"):
        assert lane in payload
        for key in ("collected", "executed", "skipped", "passed", "failed"):
            assert key in payload[lane]
            assert isinstance(payload[lane][key], int)
    assert payload["pg_candidates"]["files_count"] >= 35


def test_phase0_schedule_and_workflow_dispatch_force_full_pg():
    for evt in ("schedule", "workflow_dispatch"):
        result = classifier.classify_files([], event_name=evt)
        assert result["force_full"] is True
        assert result["pg_required"] is True
        assert result["pg_suites"] == ["full"]


def test_phase0_all_pr_numbered_pg_files_have_explicit_ci_registry():
    import re

    ci_tests = PROJECT_ROOT / "backend" / "ci_tests"
    disk_pr_files = sorted(
        str(p.relative_to(PROJECT_ROOT))
        for p in ci_tests.glob("test_pr*.py")
        if re.match(r"^test_pr\d+", p.name)
    )
    release_set = set(classifier.PR_RELEASE_GATE_PG_SUITES)
    diag_set = set(classifier.DIAGNOSTIC_BASELINE_PG_SUITES)
    assert release_set.isdisjoint(diag_set), "A PR suite cannot be both release gate and diagnostic"
    assert set(disk_pr_files) == (release_set | diag_set), (
        f"Orphaned/mismatched PR PG suites: disk-only={sorted(set(disk_pr_files) - (release_set | diag_set))}, "
        f"registry-only={sorted((release_set | diag_set) - set(disk_pr_files))}"
    )
    resolved_full = ledger.resolve_pg_suites("full", PROJECT_ROOT)
    for rel in classifier.PR_RELEASE_GATE_PG_SUITES:
        assert rel in resolved_full
    assert "backend/ci_tests/test_phase0_red_regressions_pg.py" in resolved_full


def test_phase0_ci_workflow_consumes_pg_suites_and_has_no_continue_on_error_on_mandatory_gates():
    import yaml

    wf = yaml.load((PROJECT_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    assert "schedule" in wf["on"]
    assert "workflow_dispatch" in wf["on"]

    backend_steps = wf["jobs"]["backend"]["steps"]
    pr_pg_step = next(s for s in backend_steps if "PR PostgreSQL release-gate suites" in s.get("name", ""))
    assert "continue-on-error" not in pr_pg_step
    assert "needs.classify-scope.outputs.pg_suites" in pr_pg_step.get("env", {}).get("PG_SUITES_SPEC", "")
    assert "--fail-on-zero-collected" in pr_pg_step["run"]
    assert "--fail-on-unexpected-skip" in pr_pg_step["run"]

    ai_step = next(s for s in backend_steps if s.get("name") == "AI tests (mandatory)")
    assert "continue-on-error" not in ai_step
    assert "--allow-known-failures" not in ai_step["run"]
    assert "--fail-on-zero-collected" in ai_step["run"]

    e2e_steps = wf["jobs"]["e2e"]["steps"]
    real_app_step = next(s for s in e2e_steps if "real-app E2E" in s.get("name", ""))
    assert "continue-on-error" not in real_app_step


def test_phase0_ledger_negative_controls_zero_collected_and_unexpected_skip(tmp_path):
    empty_file = tmp_path / "test_empty_nc.py"
    empty_file.write_text("# intentionally empty\n", encoding="utf-8")
    out_zero = tmp_path / "zero.json"
    proc_zero = subprocess.run(
        [
            sys.executable, str(LEDGER_PATH),
            "--run-lane", "nc-zero",
            "--fail-on-zero-collected",
            "--json-output", str(out_zero),
            "--", str(empty_file),
        ],
        cwd=PROJECT_ROOT, capture_output=True, text=True,
    )
    assert proc_zero.returncode != 0
    data_zero = json.loads(out_zero.read_text(encoding="utf-8"))
    assert data_zero["collected"] == 0
    assert "zero_tests_collected" in data_zero["gate_failures"]

    skip_file = tmp_path / "test_skip_nc.py"
    skip_file.write_text(
        "import pytest\n\n@pytest.mark.skip(reason='nc')\ndef test_s():\n    assert True\n",
        encoding="utf-8",
    )
    out_skip = tmp_path / "skip.json"
    proc_skip = subprocess.run(
        [
            sys.executable, str(LEDGER_PATH),
            "--run-lane", "nc-skip",
            "--fail-on-unexpected-skip",
            "--json-output", str(out_skip),
            "--", str(skip_file),
        ],
        cwd=PROJECT_ROOT, capture_output=True, text=True,
    )
    assert proc_skip.returncode != 0
    data_skip = json.loads(out_skip.read_text(encoding="utf-8"))
    assert data_skip["skipped"] == 1
    assert any(f.startswith("unexpected_skips_detected:") for f in data_skip["gate_failures"])

    fail_file = tmp_path / "test_fail_nc.py"
    fail_file.write_text("def test_f():\n    assert 1 == 2\n", encoding="utf-8")
    out_fail = tmp_path / "fail.json"
    proc_fail = subprocess.run(
        [
            sys.executable, str(LEDGER_PATH),
            "--run-lane", "nc-fail",
            "--json-output", str(out_fail),
            "--", str(fail_file),
        ],
        cwd=PROJECT_ROOT, capture_output=True, text=True,
    )
    assert proc_fail.returncode != 0
    data_fail = json.loads(out_fail.read_text(encoding="utf-8"))
    assert data_fail["failed"] == 1
    assert any(f.startswith("pytest_exit_nonzero:") for f in data_fail["gate_failures"])

    # Empty pg_suites spec fails closed
    proc_empty_spec = subprocess.run(
        [
            sys.executable, str(LEDGER_PATH),
            "--run-lane", "nc-empty-spec",
            "--resolve-pg-suites", "",
        ],
        cwd=PROJECT_ROOT, capture_output=True, text=True,
    )
    assert proc_empty_spec.returncode == 2

