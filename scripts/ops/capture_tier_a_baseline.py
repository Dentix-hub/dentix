#!/usr/bin/env python3
"""Capture Tier A baseline gaps on an isolated disposable PG 15 target (PR-02).

Compares the pinned staging schema/state against the independent oracle's Tier A
contract and records expected pre-fix gaps separately from CI pass/fail status.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.core.disposable_target_guard import (
    assert_no_pii_in_payload,
    validate_disposable_url,
    verify_disposable_postgres_target,
)
from backend.testing.oracle.event_oracle import IndependentEventOracle

EXPECTED_FUTURE_TABLES: tuple[str, ...] = (
    "number_counters",
    "financial_intents",
    "payment_allocations",
    "doctor_commission_policies",
    "doctor_commission_entries",
    "accounting_period_locks",
)
EXPECTED_FUTURE_COLUMNS: tuple[tuple[str, str], ...] = (
    ("patients", "version"),
    ("payments", "is_voided"),
    ("payments", "voided_at"),
    ("stock_movements", "base_quantity"),
    ("stock_movements", "unit_cost_snapshot"),
)
EXPECTED_ARCHIVE_OMISSIONS: tuple[str, ...] = (
    "patient_account_adjustments",
    "installment_plans",
    "installment_items",
    "installment_payment_allocations",
    "medical_alert_confirmations",
)


def _oracle_reference_snapshot() -> dict[str, str]:
    oracle = IndependentEventOracle()
    m5 = oracle.compute_model_entitlement(
        model="earned_less_lab_and_materials",
        gross="10000.00",
        discount="1000.00",
        lab_cost="1500.00",
        material_cost="500.00",
        rate="0.30",
        allocation_events=[
            {"date": date(2025, 1, 10), "amount": "6000.00"},
            {"date": date(2025, 2, 10), "amount": "3000.00"},
        ],
    )
    return {
        "model_5_first_accrual": f"{m5['postings'][0]['delta']:.2f}",
        "model_5_second_accrual": f"{m5['postings'][1]['delta']:.2f}",
        "model_5_total": f"{m5['total']:.2f}",
        "expected_decimal_total": f"{Decimal('2100.00'):.2f}",
    }


def capture_tier_a_baseline(
    db_url: str,
    *,
    expected_sha: str | None = None,
) -> dict[str, Any]:
    sentinel_meta = verify_disposable_postgres_target(db_url, expected_sha=expected_sha)
    _, info = validate_disposable_url(db_url)

    import psycopg2

    missing_tables: list[str] = []
    missing_columns: list[str] = []
    existing_archive_omissions: list[str] = []

    conn = psycopg2.connect(
        info["normalized_url"],
        connect_timeout=5,
        options="-c default_transaction_read_only=on",
    )
    try:
        conn.set_session(readonly=True, autocommit=False)
        with conn.cursor() as cur:
            for tbl in EXPECTED_FUTURE_TABLES:
                cur.execute("SELECT to_regclass(%s) IS NOT NULL", (f"public.{tbl}",))
                if not cur.fetchone()[0]:
                    missing_tables.append(tbl)

            for tbl, col in EXPECTED_FUTURE_COLUMNS:
                cur.execute(
                    """
                    SELECT EXISTS (
                        SELECT 1 FROM information_schema.columns
                        WHERE table_schema = 'public'
                          AND table_name = %s
                          AND column_name = %s
                    )
                    """,
                    (tbl, col),
                )
                if not cur.fetchone()[0]:
                    missing_columns.append(f"{tbl}.{col}")

            for tbl in EXPECTED_ARCHIVE_OMISSIONS:
                cur.execute("SELECT to_regclass(%s) IS NOT NULL", (f"public.{tbl}",))
                if cur.fetchone()[0]:
                    existing_archive_omissions.append(tbl)
        conn.rollback()
    finally:
        conn.close()

    report: dict[str, Any] = {
        "lane": "tier_a_baseline_red_findings",
        "blocking_ci": False,
        "pinned_sha": sentinel_meta["pinned_sha"],
        "cluster_name": sentinel_meta["cluster_name"],
        "pg_version_num": sentinel_meta["pg_version_num"],
        "oracle_reference": _oracle_reference_snapshot(),
        "known_gaps": {
            "missing_tables": missing_tables,
            "missing_columns": missing_columns,
            "db_tables_omitted_from_v1_archive_registry": existing_archive_omissions,
        },
        "known_gap_count": len(missing_tables) + len(missing_columns) + len(existing_archive_omissions),
    }
    assert_no_pii_in_payload(json.dumps(report))
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Capture Tier A baseline findings separately from CI gate")
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--expected-sha", default=None)
    args = parser.parse_args()
    report = capture_tier_a_baseline(args.database_url, expected_sha=args.expected_sha)
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
