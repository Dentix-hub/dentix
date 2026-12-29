"""PR-01 & Phase 0.1 acceptance tests for CI scope selection, ledger, PG15 guard & workflow decoupling."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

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
        ("backend/ai/service.py", "ai"),
    ],
)
def test_t003_each_service_and_ai_schedules_relevant_pg_suite(changed_path, expected_flag):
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
    assert "pg_check_failed" in missing.stderr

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
    art_dir = tmp_path / "artifacts"
    stats = ledger.run_pytest_with_ledger(
        [str(sample_test)],
        python_bin=sys.executable,
        cwd=tmp_path,
        env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")},
        extra_args=["--noconftest", "--no-cov", "-o", "addopts="],
        artifacts_dir=art_dir,
    )
    assert stats["collected"] == 3
    assert stats["executed"] == 2
    assert stats["skipped"] == 1
    assert stats["passed"] == 1
    assert stats["failed"] == 1
    assert stats["setup_collection_errors"] == 0
    assert stats["runtime_seconds"] >= 0.0
    assert len(stats["skipped_nodeids"]) == 1
    assert len(stats["per_file"]) == 1
    assert len(stats["failure_reasons"]) == 1
    assert stats["failure_reasons"][0]["phase"] == "call"
    assert stats["returncode"] != 0
    assert any(p.name.endswith(".junit.xml") for p in art_dir.iterdir())
    assert any(p.name.endswith(".failure.txt") for p in art_dir.iterdir())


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


def test_phase0_schedule_workflow_dispatch_and_protected_push():
    for evt in ("schedule", "workflow_dispatch"):
        result = classifier.classify_files([], event_name=evt)
        assert result["force_full"] is True
        assert result["pg_required"] is True
        assert result["pg_suites"] == ["full"]

    for branch in ("staging", "main"):
        push_res = classifier.classify_files([], event_name="push", target_branch=branch)
        assert push_res["force_full"] is False
        assert push_res["pg_required"] is False


def test_phase0_all_pr_numbered_pg_files_have_explicit_ci_registry():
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


def test_phase0_ci_workflow_decouples_mandatory_gates_and_enforces_pg15():
    wf = yaml.load((PROJECT_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    assert "schedule" in wf["on"]
    assert "workflow_dispatch" in wf["on"]

    jobs = wf["jobs"]
    # Mandatory independent jobs exist with no blocking dependency on red PG/AI/backend.
    for jid in ("pg-release-gate", "ai-tests", "real-app-e2e", "ci-release-gate"):
        assert jid in jobs, f"Missing decoupled job: {jid}"

    # Existing e2e job must NOT be suppressed by red backend/pg/ai.
    e2e_needs = set(jobs["e2e"]["needs"])
    assert "backend" not in e2e_needs
    assert "pg-release-gate" not in e2e_needs
    assert "ai-tests" not in e2e_needs
    e2e_step_names = [s.get("name", "") for s in jobs["e2e"]["steps"]]
    assert "Run UI visual regression" in e2e_step_names
    assert not any("real-app E2E" in n for n in e2e_step_names)

    # PG release-gate job has clean PR-23 Playwright deps, strict PG15, and no continue-on-error.
    pg_steps = jobs["pg-release-gate"]["steps"]
    assert any("playwright install chromium" in str(s.get("run", "")) for s in pg_steps)
    pr_pg_step = next(s for s in pg_steps if "PR PostgreSQL release-gate suites" in s.get("name", ""))
    assert "continue-on-error" not in pr_pg_step
    assert "needs.classify-scope.outputs.pg_suites" in pr_pg_step.get("env", {}).get("PG_SUITES_SPEC", "")
    assert "--require-pg-major 15" in pr_pg_step["run"]
    assert "--fail-on-zero-collected" in pr_pg_step["run"]
    assert "--fail-on-unexpected-skip" in pr_pg_step["run"]
    assert "--artifacts-dir" in pr_pg_step["run"]

    tier_a_step = next(s for s in pg_steps if "Tier A baseline" in s.get("name", ""))
    assert "--diagnostic-synthetic" in tier_a_step["run"]

    # AI job is mandatory and decoupled.
    ai_step = next(s for s in jobs["ai-tests"]["steps"] if s.get("name") == "AI tests (mandatory)")
    assert "continue-on-error" not in ai_step
    assert "--allow-known-failures" not in ai_step["run"]
    assert "--fail-on-zero-collected" in ai_step["run"]

    # Real-app E2E job is mandatory and decoupled; sanitized artifact upload excludes raw Playwright reports.
    real_step = next(s for s in jobs["real-app-e2e"]["steps"] if s.get("name", "").startswith("Run real-app E2E"))
    assert "continue-on-error" not in real_step
    assert "--json-output" in real_step["run"]
    real_upload = next(s for s in jobs["real-app-e2e"]["steps"] if "Upload sanitized real-app E2E" in s.get("name", ""))
    upload_path = str(real_upload.get("with", {}).get("path", ""))
    assert "playwright-report" not in upload_path
    assert "frontend/test-results" not in upload_path
    assert "/tmp/ci-ledger-real-app-e2e.json" in upload_path

    # ci-release-gate includes production-container and validates skips against classify-scope.
    gate_needs = set(jobs["ci-release-gate"]["needs"])
    assert "production-container" in gate_needs
    assert "classify-scope" in gate_needs
    assert "pg-release-gate" in gate_needs
    assert "real-app-e2e" in gate_needs
    gate_run = "\n".join(str(s.get("run", "")) for s in jobs["ci-release-gate"]["steps"])
    assert "--evaluate-release-gate" in gate_run

    # production-container and e2e both guard against upstream cancelled jobs.
    assert "!contains(needs.*.result, 'cancelled')" in jobs["production-container"]["if"]
    assert "!contains(needs.*.result, 'cancelled')" in jobs["e2e"]["if"]

    # Backend job retains coverage gate and no longer embeds red PG/AI steps.
    backend_steps = jobs["backend"]["steps"]
    assert any("Run tests with coverage" in s.get("name", "") for s in backend_steps)
    assert not any("PR PostgreSQL release-gate suites" in s.get("name", "") for s in backend_steps)
    assert not any(s.get("name") == "AI tests (mandatory)" for s in backend_steps)


def test_phase01_ledger_positive_and_negative_controls(tmp_path):
    pass_file = tmp_path / "test_pass_pc.py"
    pass_file.write_text("def test_ok():\n    assert 2 + 2 == 4\n", encoding="utf-8")
    empty_file = tmp_path / "test_empty_nc.py"
    empty_file.write_text("# intentionally empty\n", encoding="utf-8")
    skip_file = tmp_path / "test_skip_nc.py"
    skip_file.write_text(
        "import pytest\n\n@pytest.mark.skip(reason='nc')\ndef test_s():\n    assert True\n",
        encoding="utf-8",
    )
    syntax_file = tmp_path / "test_syntax_nc.py"
    syntax_file.write_text("def broken(:\n    pass\n", encoding="utf-8")

    # Positive control: passing file exits 0 and emits sanitized artifacts.
    out_pass = tmp_path / "pass.json"
    art_pass = tmp_path / "art_pass"
    proc_pass = subprocess.run(
        [
            sys.executable, str(LEDGER_PATH),
            "--run-lane", "pc-pass",
            "--fail-on-zero-collected",
            "--fail-on-unexpected-skip",
            "--json-output", str(out_pass),
            "--artifacts-dir", str(art_pass),
            "--", str(pass_file),
        ],
        cwd=PROJECT_ROOT, capture_output=True, text=True,
    )
    assert proc_pass.returncode == 0
    data_pass = json.loads(out_pass.read_text(encoding="utf-8"))
    assert data_pass["collected"] == 1
    assert data_pass["passed"] == 1
    assert data_pass["run_kind"] == "release_gate"
    assert data_pass["release_assertion"] is True
    assert (art_pass / "summary.json").is_file()

    # Negative control: empty file alone fails closed.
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

    # Negative control: MIXED passing + empty MUST fail closed on per-target check!
    out_mixed = tmp_path / "mixed.json"
    art_mixed = tmp_path / "art_mixed"
    proc_mixed = subprocess.run(
        [
            sys.executable, str(LEDGER_PATH),
            "--run-lane", "nc-mixed",
            "--fail-on-zero-collected",
            "--json-output", str(out_mixed),
            "--artifacts-dir", str(art_mixed),
            "--", str(pass_file), str(empty_file),
        ],
        cwd=PROJECT_ROOT, capture_output=True, text=True,
    )
    assert proc_mixed.returncode != 0
    data_mixed = json.loads(out_mixed.read_text(encoding="utf-8"))
    assert data_mixed["passed"] == 1
    assert str(empty_file) in data_mixed["zero_collected_targets"]
    assert any(f.startswith("zero_tests_collected_per_target:") for f in data_mixed["gate_failures"])
    assert (art_mixed / "summary.json").is_file()

    # Negative control: unexpected skip fails closed.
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

    # Negative control: collection/syntax error separated from executed body failures.
    out_syn = tmp_path / "syntax.json"
    proc_syn = subprocess.run(
        [
            sys.executable, str(LEDGER_PATH),
            "--run-lane", "nc-syntax",
            "--json-output", str(out_syn),
            "--", str(syntax_file),
        ],
        cwd=PROJECT_ROOT, capture_output=True, text=True,
    )
    assert proc_syn.returncode != 0
    data_syn = json.loads(out_syn.read_text(encoding="utf-8"))
    assert data_syn["setup_collection_errors"] >= 1
    assert data_syn["executed"] == 0
    assert any(f.startswith("setup_or_collection_errors:") for f in data_syn["gate_failures"])

    # Negative control: missing target path fails closed.
    out_miss = tmp_path / "missing.json"
    proc_miss = subprocess.run(
        [
            sys.executable, str(LEDGER_PATH),
            "--run-lane", "nc-missing",
            "--json-output", str(out_miss),
            "--", str(tmp_path / "does_not_exist.py"),
        ],
        cwd=PROJECT_ROOT, capture_output=True, text=True,
    )
    assert proc_miss.returncode != 0
    data_miss = json.loads(out_miss.read_text(encoding="utf-8"))
    assert any(f.startswith("missing_target:") for f in data_miss["gate_failures"])

    # Diagnostic synthetic labeling.
    out_diag = tmp_path / "diag.json"
    proc_diag = subprocess.run(
        [
            sys.executable, str(LEDGER_PATH),
            "--run-lane", "diag-synth",
            "--diagnostic-synthetic",
            "--json-output", str(out_diag),
            "--", str(pass_file),
        ],
        cwd=PROJECT_ROOT, capture_output=True, text=True,
    )
    assert proc_diag.returncode == 0
    data_diag = json.loads(out_diag.read_text(encoding="utf-8"))
    assert data_diag["run_kind"] == "diagnostic_synthetic"
    assert data_diag["release_assertion"] is False

    # Empty pg_suites spec fails closed.
    proc_empty_spec = subprocess.run(
        [
            sys.executable, str(LEDGER_PATH),
            "--run-lane", "nc-empty-spec",
            "--resolve-pg-suites", "",
        ],
        cwd=PROJECT_ROOT, capture_output=True, text=True,
    )
    assert proc_empty_spec.returncode == 2


def test_phase01_ci_release_gate_validates_skipped_jobs_against_scope():
    def _base_outputs(**overrides):
        base = {
            "backend": "false",
            "frontend": "false",
            "mobile": "false",
            "dependencies": "false",
            "pwa": "false",
            "container": "false",
            "auth": "false",
            "tenancy": "false",
            "finance": "false",
            "security": "false",
            "clinical_ui": "false",
            "pg_required": "false",
            "ai": "false",
            "force_full": "false",
        }
        base.update(overrides)
        return base

    def _run_gate(needs_map):
        return subprocess.run(
            [sys.executable, str(LEDGER_PATH), "--evaluate-release-gate"],
            cwd=PROJECT_ROOT,
            env={**os.environ, "NEEDS_JSON": json.dumps(needs_map)},
            capture_output=True,
            text=True,
        )

    # Positive control: frontend-only PR where exempted backend/pg/container jobs are legitimately skipped.
    fe_only = {
        "classify-scope": {"result": "success", "outputs": _base_outputs(frontend="true")},
        "dependency-reproducibility": {"result": "skipped"},
        "backend": {"result": "skipped"},
        "pg-release-gate": {"result": "skipped"},
        "ai-tests": {"result": "skipped"},
        "frontend": {"result": "success"},
        "e2e": {"result": "skipped"},
        "real-app-e2e": {"result": "success"},
        "rls-concurrency": {"result": "skipped"},
        "stale-deployment-recovery": {"result": "success"},
        "responsive": {"result": "success"},
        "production-container": {"result": "skipped"},
    }
    pc = _run_gate(fe_only)
    assert pc.returncode == 0, pc.stdout + pc.stderr
    assert json.loads(pc.stdout)["ok"] is True

    # Negative control 1: required pg-release-gate silently skipped MUST fail.
    bad_pg = {
        **fe_only,
        "classify-scope": {"result": "success", "outputs": _base_outputs(frontend="true", pg_required="true")},
    }
    nc_pg = _run_gate(bad_pg)
    assert nc_pg.returncode == 1
    assert "pg-release-gate:required_but_skipped" in json.loads(nc_pg.stdout)["violations"]

    # Negative control 2: required production-container silently skipped MUST fail.
    bad_ctr = {
        **fe_only,
        "classify-scope": {"result": "success", "outputs": _base_outputs(frontend="true", container="true")},
    }
    nc_ctr = _run_gate(bad_ctr)
    assert nc_ctr.returncode == 1
    assert "production-container:required_but_skipped" in json.loads(nc_ctr.stdout)["violations"]

    # Negative control 3: classify-scope failure fails closed even if all other jobs skipped.
    bad_cls = {**fe_only, "classify-scope": {"result": "failure", "outputs": {}}}
    nc_cls = _run_gate(bad_cls)
    assert nc_cls.returncode == 1
    assert any(v.startswith("classify-scope:") for v in json.loads(nc_cls.stdout)["violations"])
