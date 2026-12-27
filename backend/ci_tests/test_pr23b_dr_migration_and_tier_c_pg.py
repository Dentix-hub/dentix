"""PR-23b PG 15 tests: DR cold restore, migration/rollback rehearsal, and Tier C benchmark (T-073, T-074)."""

from __future__ import annotations

import json
import os
from pathlib import Path

from backend.testing.simulation.tier_c_dr_and_benchmark import (
    run_dr_cold_restore_rehearsal,
    run_migration_and_rollback_rehearsal,
    run_tier_c_benchmark,
)


def test_pr23b_dr_rollback_and_tier_c_benchmark_pg15() -> None:
    dr_report = run_dr_cold_restore_rehearsal()
    assert dr_report["ready_to_reopen"] is True
    assert dr_report["next_file_number"] == 501
    assert dr_report["next_receipt_number"] == 801
    assert dr_report["former_staff_login_disabled"] is True

    rollback_report = run_migration_and_rollback_rehearsal()
    assert rollback_report["retained_counter_floor"] == 900
    assert rollback_report["floor_after_reupgrade"] == 900

    tier_c_report = run_tier_c_benchmark()
    assert tier_c_report["state_drift"] == "0.00"
    assert all(t["unexpected_failures"] == 0 for t in tier_c_report["tiers"])
    assert len(tier_c_report["tiers"]) == 3

    combined = {
        "dr_cold_restore": dr_report,
        "migration_rollback": rollback_report,
        "tier_c_benchmark": tier_c_report,
    }
    print("\nPR23B_EVIDENCE_JSON=" + json.dumps(combined, sort_keys=True))

    out_path = os.getenv("PR23B_EVIDENCE_PATH")
    if out_path:
        target = Path(out_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(combined, indent=2, sort_keys=True), encoding="utf-8")
