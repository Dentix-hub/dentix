#!/usr/bin/env python3
"""Read-only, aggregate-only pre-release audit for Dentix Phase 0 (PR-00).

Produces aggregate counts, buckets, ratios, and schema-constraint metadata only.
Never outputs patient names, phones, emails, notes, raw row IDs, or credentials,
and never mutates or auto-corrects any database row.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.core.disposable_target_guard import (
    _normalize_postgres_url,
    assert_no_pii_in_payload,
    validate_disposable_url,
    verify_disposable_postgres_target,
)
from backend.core.target_guard import UnsafeTargetError, sanitize_target_url
from backend.services.tenant_backup_config import supported_archive_revisions

EXPECTED_ALEMBIC_HEAD = "20261226a001"
ARCHIVE_OMITTED_TABLES: tuple[str, ...] = (
    "patient_account_adjustments",
    "installment_plans",
    "installment_items",
    "installment_payment_allocations",
    "medical_alert_confirmations",
)
IMAGE_OPERATION_KINDS: tuple[str, ...] = (
    "drive_image_upload",
    "drive_image_delete",
    "drive_image_cleanup",
)
_FK_ACTION_MAP = {
    "a": "NO ACTION",
    "r": "RESTRICT",
    "c": "CASCADE",
    "n": "SET NULL",
    "d": "SET DEFAULT",
}


def _constraint_is_valid(cur, table_name: str, constraint_name: str) -> bool:
    cur.execute(
        """
        SELECT c.convalidated AND COALESCE(i.indisvalid, TRUE)
        FROM pg_constraint c
        LEFT JOIN pg_index i ON i.indexrelid = c.conindid
        WHERE c.conrelid = to_regclass(%s)
          AND c.conname = %s
          AND c.contype IN ('u', 'p', 'c')
        """,
        (f"public.{table_name}", constraint_name),
    )
    row = cur.fetchone()
    return bool(row and row[0])


def _fk_delete_rules(cur, target_table: str) -> list[dict[str, str]]:
    cur.execute(
        """
        SELECT
            src.relname AS source_table,
            c.conname AS constraint_name,
            c.confdeltype::text AS delete_code
        FROM pg_constraint c
        JOIN pg_class src ON src.oid = c.conrelid
        WHERE c.contype = 'f'
          AND c.confrelid = to_regclass(%s)
        ORDER BY src.relname, c.conname
        """,
        (f"public.{target_table}",),
    )
    return [
        {
            "table": str(table_name),
            "constraint": str(con_name),
            "delete_rule": _FK_ACTION_MAP.get(str(code), str(code)),
        }
        for table_name, con_name, code in cur.fetchall()
    ]


def _precision_overflow_count(cur, table_name: str, column_name: str) -> int:
    # Nested CASE guarantees non-finite float8 values never reach ::numeric.
    cur.execute(
        f"""
        SELECT COUNT(*)
        FROM public.{table_name}
        WHERE CASE
            WHEN {column_name} IS NULL THEN FALSE
            WHEN {column_name}::float8 IN ('NaN'::float8, 'Infinity'::float8, '-Infinity'::float8) THEN TRUE
            ELSE CASE
                WHEN ABS({column_name}::float8) >= 10000000000 THEN TRUE
                ELSE ABS(({column_name}::float8)::numeric - ROUND(({column_name}::float8)::numeric, 4)) > 0.000000001
            END
        END
        """
    )
    return int(cur.fetchone()[0])


def _pg_dump_client_major(pg_bin_dir: str | None = None) -> int | None:
    if pg_bin_dir:
        candidate = Path(pg_bin_dir) / "pg_dump"
        binary = str(candidate) if candidate.is_file() else None
    else:
        binary = shutil.which("pg_dump")
    if not binary:
        return None
    try:
        res = subprocess.run([binary, "--version"], capture_output=True, text=True, check=True)
        match = re.search(r"(\d+)\.\d+", res.stdout)
        return int(match.group(1)) if match else None
    except Exception:
        return None


def _audit_overlaps(cur) -> dict[str, Any]:
    cur.execute(
        """
        SELECT
            COUNT(*) FILTER (WHERE clinic_file_number IS NOT NULL AND clinic_file_number <> id),
            COUNT(*) FILTER (WHERE clinic_file_number IS NULL),
            COUNT(*) FILTER (WHERE NOT COALESCE(is_deleted, FALSE)),
            COUNT(*) FILTER (WHERE COALESCE(is_deleted, FALSE))
        FROM public.patients
        """
    )
    differs_count, unassigned_count, active_count, deleted_count = (int(v or 0) for v in cur.fetchone())

    # T-002: flag same-tenant id == other patient's clinic_file_number with or without payments.
    cur.execute(
        """
        WITH collisions AS (
            SELECT
                p1.id AS p1_id,
                p2.id AS p2_id,
                (
                    EXISTS (SELECT 1 FROM public.payments pay WHERE pay.patient_id = p1.id)
                    OR EXISTS (SELECT 1 FROM public.payments pay WHERE pay.patient_id = p2.id)
                ) AS has_payments
            FROM public.patients p1
            JOIN public.patients p2
              ON p1.tenant_id = p2.tenant_id
             AND p1.id <> p2.id
             AND p1.id = p2.clinic_file_number
        )
        SELECT
            COUNT(*),
            COUNT(*) FILTER (WHERE NOT has_payments),
            COUNT(*) FILTER (WHERE has_payments)
        FROM collisions
        """
    )
    coll_total, coll_no_pay, coll_with_pay = (int(v or 0) for v in cur.fetchone())

    cur.execute(
        """
        WITH active_appts AS (
            SELECT
                id,
                tenant_id,
                doctor_id,
                patient_id,
                date_time AS start_ts,
                date_time + make_interval(mins => GREATEST(COALESCE(duration_minutes, 30), 1)) AS end_ts
            FROM public.appointments
            WHERE NOT COALESCE(is_deleted, FALSE)
              AND LOWER(COALESCE(status, '')) NOT IN ('cancelled', 'canceled')
              AND date_time IS NOT NULL
        )
        SELECT
            (
                SELECT COUNT(*)
                FROM active_appts a
                JOIN active_appts b
                  ON a.tenant_id = b.tenant_id
                 AND a.doctor_id IS NOT NULL
                 AND a.doctor_id = b.doctor_id
                 AND a.id < b.id
                 AND a.start_ts < b.end_ts
                 AND b.start_ts < a.end_ts
            ),
            (
                SELECT COUNT(*)
                FROM active_appts a
                JOIN active_appts b
                  ON a.tenant_id = b.tenant_id
                 AND a.patient_id IS NOT NULL
                 AND a.patient_id = b.patient_id
                 AND a.id < b.id
                 AND a.start_ts < b.end_ts
                 AND b.start_ts < a.end_ts
            )
        """
    )
    doc_overlaps, pat_overlaps = (int(v or 0) for v in cur.fetchone())

    cur.execute(
        """
        SELECT
            COUNT(*) FILTER (WHERE duration_minutes IS NULL OR duration_minutes <= 0),
            COUNT(*) FILTER (WHERE doctor_id IS NULL)
        FROM public.appointments
        WHERE NOT COALESCE(is_deleted, FALSE)
          AND LOWER(COALESCE(status, '')) NOT IN ('cancelled', 'canceled')
        """
    )
    invalid_dur_count, unassigned_doc_count = (int(v or 0) for v in cur.fetchone())

    return {
        "patients_id_differs_from_file_count": differs_count,
        "patients_id_differs_note": "informational_only_does_not_prove_misposting",
        "possible_id_file_collision_pairs": coll_total,
        "collision_pairs_without_payments": coll_no_pay,
        "collision_pairs_with_payments": coll_with_pay,
        "unassigned_file_number_count": unassigned_count,
        "active_patients_count": active_count,
        "deleted_patients_count": deleted_count,
        "unique_file_constraint_valid": _constraint_is_valid(
            cur, "patients", "uq_patients_tenant_clinic_file_number"
        ),
        "disposition": "flag_only",
        "auto_correction_applied": False,
        "appointment_doctor_overlap_pairs": doc_overlaps,
        "appointment_patient_overlap_pairs": pat_overlaps,
        "appointment_invalid_duration_count": invalid_dur_count,
        "appointment_unassigned_doctor_count": unassigned_doc_count,
    }


def _audit_gaps(cur) -> dict[str, Any]:
    cur.execute(
        """
        WITH per_tenant AS (
            SELECT
                tenant_id,
                MAX(clinic_file_number) FILTER (WHERE COALESCE(is_deleted, FALSE)) AS deleted_max,
                MAX(clinic_file_number) FILTER (WHERE NOT COALESCE(is_deleted, FALSE)) AS active_max,
                MAX(clinic_file_number) AS overall_max,
                COUNT(DISTINCT clinic_file_number) AS distinct_files
            FROM public.patients
            WHERE tenant_id IS NOT NULL
            GROUP BY tenant_id
        )
        SELECT
            COUNT(*) FILTER (
                WHERE deleted_max IS NOT NULL
                  AND deleted_max >= COALESCE(active_max, 0)
            ),
            COALESCE(SUM(GREATEST(COALESCE(overall_max, 0) - distinct_files, 0)), 0)
        FROM per_tenant
        """
    )
    tenants_deleted_max, file_gap_total = (int(v or 0) for v in cur.fetchone())

    cur.execute("SELECT COUNT(*) FROM public.patients WHERE clinic_file_number IS NULL")
    patients_null_file = int(cur.fetchone()[0])

    cur.execute(
        """
        WITH per_tenant AS (
            SELECT
                tenant_id,
                MAX(receipt_number) AS max_rcpt,
                COUNT(DISTINCT receipt_number) AS distinct_rcpts
            FROM public.payments
            WHERE tenant_id IS NOT NULL
            GROUP BY tenant_id
        )
        SELECT COALESCE(SUM(GREATEST(COALESCE(max_rcpt, 0) - distinct_rcpts, 0)), 0)
        FROM per_tenant
        """
    )
    receipt_gap_total = int(cur.fetchone()[0])

    cur.execute("SELECT COUNT(*) FROM public.payments WHERE receipt_number IS NULL")
    payments_null_receipt = int(cur.fetchone()[0])

    archive_omitted: dict[str, int | None] = {}
    for table_name in ARCHIVE_OMITTED_TABLES:
        cur.execute("SELECT to_regclass(%s) IS NOT NULL", (f"public.{table_name}",))
        exists = bool(cur.fetchone()[0])
        if exists:
            cur.execute(f"SELECT COUNT(*) FROM public.{table_name}")
            archive_omitted[table_name] = int(cur.fetchone()[0])
        else:
            archive_omitted[table_name] = None

    return {
        "tenants_with_deleted_max_file_number_count": tenants_deleted_max,
        "patients_null_file_number_count": patients_null_file,
        "patients_file_number_gap_total": file_gap_total,
        "payments_null_receipt_number_count": payments_null_receipt,
        "payments_receipt_number_gap_total": receipt_gap_total,
        "unique_receipt_constraint_valid": _constraint_is_valid(
            cur, "payments", "uq_payments_tenant_receipt_number"
        ),
        "archive_omitted_tables": archive_omitted,
        "fk_delete_rules_referencing_patients": _fk_delete_rules(cur, "patients"),
        "fk_delete_rules_referencing_payments": _fk_delete_rules(cur, "payments"),
    }


def _audit_stock(cur) -> dict[str, Any]:
    cur.execute(
        """
        SELECT
            COUNT(*) FILTER (
                WHERE quantity IS NOT NULL
                  AND quantity NOT IN ('NaN'::float8, 'Infinity'::float8, '-Infinity'::float8)
                  AND quantity < 0
            ),
            COUNT(*) FILTER (
                WHERE quantity IS NOT NULL
                  AND quantity IN ('NaN'::float8, 'Infinity'::float8, '-Infinity'::float8)
            )
        FROM public.stock_items
        """
    )
    negative_stock, non_finite_stock = (int(v or 0) for v in cur.fetchone())

    precision_overflow = {
        "stock_items.quantity": _precision_overflow_count(cur, "stock_items", "quantity"),
        "stock_movements.change_amount": _precision_overflow_count(
            cur, "stock_movements", "change_amount"
        ),
        "treatment_material_usages.quantity_used": _precision_overflow_count(
            cur, "treatment_material_usages", "quantity_used"
        ),
        "material_sessions.remaining_est": _precision_overflow_count(
            cur, "material_sessions", "remaining_est"
        ),
        "material_sessions.total_amount_consumed": _precision_overflow_count(
            cur, "material_sessions", "total_amount_consumed"
        ),
    }

    cur.execute(
        """
        WITH dup_groups AS (
            SELECT
                ms.tenant_id,
                ms.stock_item_id,
                UPPER(COALESCE(m.type, '')) AS mat_type,
                COUNT(*) AS cnt
            FROM public.material_sessions ms
            JOIN public.stock_items si ON si.id = ms.stock_item_id
            JOIN public.batches b ON b.id = si.batch_id
            JOIN public.materials m ON m.id = b.material_id
            WHERE UPPER(COALESCE(ms.status, '')) = 'ACTIVE'
            GROUP BY ms.tenant_id, ms.stock_item_id, UPPER(COALESCE(m.type, ''))
            HAVING COUNT(*) > 1
        )
        SELECT
            COUNT(*),
            COUNT(*) FILTER (WHERE mat_type = 'DIVISIBLE'),
            COUNT(*) FILTER (WHERE mat_type = 'NON_DIVISIBLE')
        FROM dup_groups
        """
    )
    dup_total, dup_div, dup_non_div = (int(v or 0) for v in cur.fetchone())

    cur.execute(
        "SELECT COUNT(*) FROM public.materials WHERE packaging_ratio IS NULL OR packaging_ratio <= 0"
    )
    invalid_ratio_count = int(cur.fetchone()[0])

    cur.execute(
        "SELECT COUNT(*) FROM public.batches WHERE cost_per_unit IS NULL OR cost_per_unit < 0"
    )
    invalid_batch_cost_count = int(cur.fetchone()[0])

    cur.execute(
        """
        WITH mov_sum AS (
            SELECT
                stock_item_id,
                SUM(change_amount) AS net_change
            FROM public.stock_movements
            WHERE change_amount IS NOT NULL
              AND change_amount NOT IN ('NaN'::float8, 'Infinity'::float8, '-Infinity'::float8)
            GROUP BY stock_item_id
        )
        SELECT COUNT(*)
        FROM public.stock_items si
        LEFT JOIN mov_sum ms ON ms.stock_item_id = si.id
        WHERE si.quantity IS NOT NULL
          AND si.quantity NOT IN ('NaN'::float8, 'Infinity'::float8, '-Infinity'::float8)
          AND ABS(si.quantity - COALESCE(ms.net_change, 0)) > 0.000001
        """
    )
    movement_drift_count = int(cur.fetchone()[0])

    cur.execute(
        r"""
        SELECT COUNT(*)
        FROM public.stock_movements
        WHERE reference_id IS NOT NULL
          AND reference_id !~ '^(REVERSE:)?(TREATMENT|TREATMENT_MATERIALS|CARE_SESSION):[0-9]+$'
        """
    )
    unmapped_ref_count = int(cur.fetchone()[0])

    return {
        "negative_stock_items_count": negative_stock,
        "non_finite_stock_items_count": non_finite_stock,
        "precision_overflow_counts": precision_overflow,
        "duplicate_active_sessions_groups": {
            "total": dup_total,
            "divisible": dup_div,
            "non_divisible": dup_non_div,
        },
        "invalid_packaging_ratio_count": invalid_ratio_count,
        "negative_or_null_batch_cost_count": invalid_batch_cost_count,
        "stock_movement_reconciliation_drift_count": movement_drift_count,
        "unmapped_movement_reference_count": unmapped_ref_count,
        "auto_zeroing_applied": False,
    }


def _audit_recovery_capacity(cur, *, pg_bin_dir: str | None = None) -> dict[str, Any]:
    cur.execute("SELECT to_regclass('public.alembic_version') IS NOT NULL")
    if cur.fetchone()[0]:
        cur.execute("SELECT version_num FROM public.alembic_version LIMIT 1")
        row = cur.fetchone()
        alembic_version = str(row[0]) if row else None
    else:
        alembic_version = None

    supported_revs = supported_archive_revisions(EXPECTED_ALEMBIC_HEAD)

    cur.execute(
        """
        SELECT COALESCE(backup_frequency, 'unknown'), COUNT(*)
        FROM public.tenants
        GROUP BY COALESCE(backup_frequency, 'unknown')
        ORDER BY 1
        """
    )
    backup_freq = {str(k): int(v) for k, v in cur.fetchall()}

    cur.execute(
        """
        SELECT COALESCE(google_connection_status, 'unknown'), COUNT(*)
        FROM public.tenants
        GROUP BY COALESCE(google_connection_status, 'unknown')
        ORDER BY 1
        """
    )
    google_status = {str(k): int(v) for k, v in cur.fetchall()}

    cur.execute(
        """
        SELECT
            COUNT(*) FILTER (WHERE last_backup_at >= NOW() - INTERVAL '24 hours'),
            COUNT(*) FILTER (
                WHERE last_backup_at < NOW() - INTERVAL '24 hours'
                  AND last_backup_at >= NOW() - INTERVAL '7 days'
            ),
            COUNT(*) FILTER (WHERE last_backup_at < NOW() - INTERVAL '7 days'),
            COUNT(*) FILTER (WHERE last_backup_at IS NULL)
        FROM public.tenants
        """
    )
    lt_24h, d1_to_7, gt_7d, never = (int(v or 0) for v in cur.fetchone())

    cur.execute(
        """
        SELECT
            COALESCE(storage_provider, 'unknown') || ':' || COALESCE(storage_status, 'unknown'),
            COUNT(*)
        FROM public.attachments
        GROUP BY 1
        ORDER BY 1
        """
    )
    attachments_by_provider_status = {str(k): int(v) for k, v in cur.fetchall()}

    cur.execute(
        """
        SELECT
            COUNT(*) FILTER (WHERE original_sha256 IS NULL OR original_sha256 = ''),
            COALESCE(SUM(COALESCE(original_size, 0)), 0)
        FROM public.attachments
        """
    )
    missing_sha256, total_att_bytes = (int(v or 0) for v in cur.fetchone())

    cur.execute(
        """
        SELECT COUNT(*)
        FROM public.tenant_data_operations
        WHERE kind = ANY(%s)
          AND status IN ('queued', 'running')
        """,
        (list(IMAGE_OPERATION_KINDS),),
    )
    active_image_ops = int(cur.fetchone()[0])

    cur.execute("SELECT pg_database_size(current_database())")
    db_size_bytes = int(cur.fetchone()[0] or 0)

    cur.execute("SHOW server_version_num")
    server_version_num = int(cur.fetchone()[0])
    pg_server_major = server_version_num // 10000

    disk_free_bytes = int(shutil.disk_usage("/").free)
    headroom_ratio = round(disk_free_bytes / max(db_size_bytes, 1), 2)
    pg_dump_major = _pg_dump_client_major(pg_bin_dir=pg_bin_dir)

    return {
        "alembic_version": alembic_version,
        "expected_head": EXPECTED_ALEMBIC_HEAD,
        "matches_expected_head": alembic_version == EXPECTED_ALEMBIC_HEAD,
        "in_supported_archive_revisions": bool(alembic_version in supported_revs),
        "tenant_backup_frequency_counts": backup_freq,
        "tenant_google_connection_status_counts": google_status,
        "tenant_backup_staleness_buckets": {
            "lt_24h": lt_24h,
            "d1_to_7": d1_to_7,
            "gt_7d": gt_7d,
            "never": never,
        },
        "attachments_by_provider_status": attachments_by_provider_status,
        "attachments_missing_sha256_count": missing_sha256,
        "attachments_total_original_bytes": total_att_bytes,
        "active_image_operations_count": active_image_ops,
        "database_size_bytes": db_size_bytes,
        "disk_free_bytes": disk_free_bytes,
        "disk_headroom_ratio": headroom_ratio,
        "has_3x_restore_headroom": disk_free_bytes >= db_size_bytes * 3,
        "pg_server_major": pg_server_major,
        "pg_dump_client_major": pg_dump_major,
        "toolchain_major_match": pg_dump_major == pg_server_major if pg_dump_major is not None else False,
    }


def run_aggregate_audits(
    db_url: str,
    *,
    require_disposable_sentinel: bool = True,
    expected_sha: str | None = None,
    pg_bin_dir: str | None = None,
) -> dict[str, Any]:
    """Run all 4 read-only aggregate audit sections on ``db_url``."""
    sentinel_meta: dict[str, Any] | None = None
    if require_disposable_sentinel:
        sentinel_meta = verify_disposable_postgres_target(db_url, expected_sha=expected_sha)
        _, info = validate_disposable_url(db_url)
        conn_url = info["normalized_url"]
        sanitized_url = sentinel_meta["sanitized_url"]
    else:
        conn_url = _normalize_postgres_url(db_url)
        sanitized_url = sanitize_target_url(db_url)

    import psycopg2

    conn = psycopg2.connect(
        conn_url,
        connect_timeout=5,
        options="-c default_transaction_read_only=on",
    )
    try:
        conn.set_session(readonly=True, autocommit=False)
        with conn.cursor() as cur:
            cur.execute("SET LOCAL statement_timeout = '15000'")
            overlaps = _audit_overlaps(cur)
            gaps = _audit_gaps(cur)
            stock = _audit_stock(cur)
            recovery_capacity = _audit_recovery_capacity(cur, pg_bin_dir=pg_bin_dir)
        conn.rollback()
    finally:
        conn.close()

    report: dict[str, Any] = {
        "target": {
            "sanitized_url": sanitized_url,
            "disposable_sentinel_verified": require_disposable_sentinel,
            "cluster_name": sentinel_meta["cluster_name"] if sentinel_meta else None,
            "pinned_sha": sentinel_meta["pinned_sha"] if sentinel_meta else None,
        },
        "read_only": True,
        "aggregate_only": True,
        "overlaps": overlaps,
        "gaps": gaps,
        "stock": stock,
        "recovery_capacity": recovery_capacity,
    }
    assert_no_pii_in_payload(json.dumps(report))
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Aggregate-only release readiness audit (PR-00)")
    parser.add_argument("--database-url", required=True, help="Explicit synthetic PostgreSQL URL")
    parser.add_argument("--expected-sha", default=None, help="Require matching sentinel pinned_sha")
    parser.add_argument("--pg-bin-dir", default=None, help="PG client binary directory for pg_dump check")
    args = parser.parse_args()

    try:
        report = run_aggregate_audits(
            args.database_url,
            require_disposable_sentinel=True,
            expected_sha=args.expected_sha,
            pg_bin_dir=args.pg_bin_dir,
        )
    except UnsafeTargetError as exc:
        print(json.dumps({"error": "unsafe_target", "detail": str(exc)}), file=sys.stderr)
        return 2
    except Exception as exc:
        print(json.dumps({"error": "audit_failed", "detail": type(exc).__name__}), file=sys.stderr)
        return 1

    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
