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
