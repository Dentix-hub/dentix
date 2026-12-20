#!/usr/bin/env python3
"""Read-only Phase 2 Step 0 diagnostic counts (Treatment Mining V1).

Prints aggregate, non-PHI counts only:
- total tenants & tenants with clinical_vnext_native_writes enabled
- clinical_work_items grouped by (kind, status)
- eligible VNext counts for rct_no_crown, stale_plan_item, started_no_next_visit
- legacy treatments grouped by lower(status) (Treatment.status defaults to 'Done')

Uses a strictly read-only transaction on PostgreSQL (`SET TRANSACTION READ ONLY`).
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import os

from sqlalchemy import create_engine, text


def _sync_url(raw_url: str) -> str:
    if raw_url.startswith("postgresql+asyncpg://"):
        return raw_url.replace("postgresql+asyncpg://", "postgresql://", 1)
    if raw_url.startswith("sqlite+aiosqlite://"):
        return raw_url.replace("sqlite+aiosqlite://", "sqlite://", 1)
    return raw_url


def run_step0_check(database_url: str, *, days_threshold: int = 14) -> dict:
    engine = create_engine(_sync_url(database_url))
    now_utc = datetime.now(timezone.utc)
    cutoff_utc = now_utc - timedelta(days=days_threshold)
    cutoff_naive = cutoff_utc.replace(tzinfo=None)

    with engine.connect() as conn:
        if conn.dialect.name == "postgresql":
            conn.execute(text("SET TRANSACTION READ ONLY"))

        tenants_total = conn.execute(text("SELECT count(*) FROM tenants")).scalar_one()
        flag_row = conn.execute(
            text(
                "SELECT is_global_enabled, rollout_percentage "
                "FROM feature_flags WHERE key = 'clinical_vnext_native_writes'"
            )
        ).first()
        global_enabled = bool(flag_row[0]) if flag_row else False
        rollout_pct = int(flag_row[1] or 0) if flag_row else 0

        overrides = conn.execute(
            text(
                "SELECT tenant_id, is_enabled FROM tenant_features "
                "WHERE feature_key = 'clinical_vnext_native_writes'"
            )
        ).all()
        override_map = {int(tid): bool(enabled) for tid, enabled in overrides}
        tenant_ids = [int(r[0]) for r in conn.execute(text("SELECT id FROM tenants")).all()]
        vnext_tenants = 0
        for tid in tenant_ids:
            if tid in override_map:
                vnext_tenants += int(override_map[tid])
            elif global_enabled:
                if 0 < rollout_pct < 100:
                    vnext_tenants += int((tid % 100) < rollout_pct)
                else:
                    vnext_tenants += 1

        wi_groups = [
            {"kind": r[0], "status": r[1], "count": int(r[2])}
            for r in conn.execute(
                text(
                    "SELECT kind, status, count(*) "
                    "FROM clinical_work_items "
                    "GROUP BY kind, status "
                    "ORDER BY kind, status"
                )
            ).all()
        ]

        rct_no_crown = conn.execute(
            text(
                """
                SELECT count(*)
                FROM clinical_work_items wi
                JOIN clinical_work_item_targets t ON t.work_item_id = wi.id
                JOIN patients p ON p.id = wi.patient_id AND p.is_deleted = false
                WHERE wi.kind = 'procedure'
                  AND wi.code = 'ENDO_RCT'
                  AND wi.status = 'completed'
                  AND wi.updated_at <= :cutoff_utc
                  AND NOT EXISTS (
                    SELECT 1
                    FROM clinical_work_items cwi
                    JOIN clinical_work_item_targets ct ON ct.work_item_id = cwi.id
                    WHERE cwi.tenant_id = wi.tenant_id
                      AND cwi.patient_id = wi.patient_id
                      AND cwi.kind = 'procedure'
                      AND cwi.code IN ('PROS_CROWN', 'PROS_BRIDGE')
                      AND cwi.status NOT IN ('cancelled', 'entered_in_error', 'superseded')
                      AND ct.tooth_key = t.tooth_key
                  )
                  AND NOT EXISTS (
                    SELECT 1 FROM appointments a
                    WHERE a.patient_id = wi.patient_id
                      AND a.is_deleted = false
                      AND a.date_time >= :now_naive
                      AND lower(coalesce(a.status, '')) NOT IN ('cancelled', 'canceled', 'no show', 'no_show')
                  )
                """
            ),
            {"cutoff_utc": cutoff_utc, "now_naive": now_utc.replace(tzinfo=None)},
        ).scalar_one()

        stale_plan_items = conn.execute(
            text(
                """
                SELECT count(*)
                FROM clinical_work_items wi
                JOIN patients p ON p.id = wi.patient_id AND p.is_deleted = false
                WHERE wi.kind = 'procedure'
                  AND wi.status IN ('proposed', 'planned')
                  AND wi.updated_at <= :cutoff_utc
                """
            ),
            {"cutoff_utc": cutoff_utc},
        ).scalar_one()

        started_active_wi = conn.execute(
            text(
                """
                SELECT count(*)
                FROM clinical_work_items wi
                JOIN patients p ON p.id = wi.patient_id AND p.is_deleted = false
                WHERE wi.kind = 'procedure'
                  AND wi.status = 'active'
                  AND wi.updated_at <= :cutoff_utc
                  AND NOT EXISTS (
                    SELECT 1 FROM appointments a
                    WHERE a.patient_id = wi.patient_id
                      AND a.is_deleted = false
                      AND a.date_time >= :now_naive
                      AND lower(coalesce(a.status, '')) NOT IN ('cancelled', 'canceled', 'no show', 'no_show')
                  )
                """
            ),
            {"cutoff_utc": cutoff_utc, "now_naive": now_utc.replace(tzinfo=None)},
        ).scalar_one()

        open_nvr = conn.execute(
            text(
                """
                SELECT count(*)
                FROM next_visit_requests nvr
                JOIN patients p ON p.id = nvr.patient_id AND p.is_deleted = false
                WHERE nvr.status = 'requested'
                  AND nvr.created_at <= :cutoff_utc
                  AND NOT EXISTS (
                    SELECT 1 FROM appointments a
                    WHERE a.patient_id = nvr.patient_id
                      AND a.is_deleted = false
                      AND a.date_time >= :now_naive
                      AND lower(coalesce(a.status, '')) NOT IN ('cancelled', 'canceled', 'no show', 'no_show')
                  )
                """
            ),
            {"cutoff_utc": cutoff_utc, "now_naive": now_utc.replace(tzinfo=None)},
        ).scalar_one()

        legacy_groups = [
            {"status_lower": r[0], "count": int(r[1])}
            for r in conn.execute(
                text(
                    "SELECT lower(coalesce(status, '')), count(*) "
                    "FROM treatments "
                    "WHERE is_deleted = false "
                    "GROUP BY lower(coalesce(status, '')) "
                    "ORDER BY 1"
                )
            ).all()
        ]
        legacy_eligible = conn.execute(
            text(
                """
                SELECT count(*)
                FROM treatments tr
                JOIN patients p ON p.id = tr.patient_id AND p.is_deleted = false
                WHERE tr.is_deleted = false
                  AND tr.date <= :cutoff_naive
                  AND lower(coalesce(tr.status, '')) IN ('pending', 'in progress', 'in_progress', 'planned', 'proposed')
                  AND NOT EXISTS (
                    SELECT 1 FROM appointments a
                    WHERE a.patient_id = tr.patient_id
                      AND a.is_deleted = false
                      AND a.date_time >= :now_naive
                      AND lower(coalesce(a.status, '')) NOT IN ('cancelled', 'canceled', 'no show', 'no_show')
                  )
                """
            ),
            {"cutoff_naive": cutoff_naive, "now_naive": now_utc.replace(tzinfo=None)},
        ).scalar_one()

        if conn.dialect.name == "postgresql":
            conn.rollback()

    return {
        "checked_at_utc": now_utc.isoformat(),
        "days_threshold": days_threshold,
        "tenants_total": int(tenants_total),
        "tenants_vnext_native_writes_enabled": int(vnext_tenants),
        "clinical_work_items_by_kind_status": wi_groups,
        "eligible_vnext": {
            "rct_no_crown": int(rct_no_crown),
            "stale_plan_item": int(stale_plan_items),
            "started_no_next_visit_active_work_items": int(started_active_wi),
            "started_no_next_visit_open_nvr": int(open_nvr),
        },
        "legacy_treatments_by_status": legacy_groups,
        "legacy_note": "Treatment.status defaults to 'Done', so legacy fallback may under-count.",
        "eligible_legacy_pending_treatment": int(legacy_eligible),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Read-only Phase 2 Step 0 aggregate counts")
    parser.add_argument(
        "--database-url",
        default=os.environ.get("DATABASE_URL", ""),
        help="PostgreSQL or SQLite connection URL (read-only transaction on PG)",
    )
    parser.add_argument("--days-threshold", type=int, default=14)
    args = parser.parse_args()
    if not args.database_url:
        raise SystemExit("Provide --database-url or set DATABASE_URL")
    print(json.dumps(run_step0_check(args.database_url, days_threshold=args.days_threshold), indent=2))


if __name__ == "__main__":
    main()
