"""Real isolated PG 15 test for Tier A baseline gap capture (PR-02)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from scripts.ops.capture_tier_a_baseline import capture_tier_a_baseline
from scripts.ops.synthetic_pg_harness import DisposablePostgresCluster

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = PROJECT_ROOT / "scripts" / "ops" / "capture_tier_a_baseline.py"


def test_tier_a_baseline_captures_known_gaps_without_blocking_ci():
    with DisposablePostgresCluster(preferred_major=15) as cluster:
        cluster.run_migrations()
        report = capture_tier_a_baseline(cluster.owner_url, expected_sha=cluster.pinned_sha)
        assert report["blocking_ci"] is False
        assert report["oracle_reference"]["model_5_first_accrual"] == "1200.00"
        assert report["oracle_reference"]["model_5_second_accrual"] == "900.00"
        assert report["oracle_reference"]["model_5_total"] == "2100.00"
        assert report["known_gap_count"] > 0
        assert "patient_account_adjustments" in report["known_gaps"]["db_tables_omitted_from_v1_archive_registry"]

        proc = subprocess.run(
            [sys.executable, str(SCRIPT_PATH), "--database-url", cluster.owner_url, "--expected-sha", cluster.pinned_sha],
            cwd=PROJECT_ROOT,
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0, proc.stderr
        parsed = json.loads(proc.stdout)
        assert parsed["blocking_ci"] is False
        assert parsed["known_gap_count"] == report["known_gap_count"]
