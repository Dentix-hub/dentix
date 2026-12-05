#!/usr/bin/env python3
"""
T006 Read-Only Verification & Guard Script:
Inventory of Backup/Restore Cycles, Table Classification, Recovery Barrier Placement,
and Tombstone (`assistant_deletion_records`) Anti-Resurfacing Policy.

Strictly read-only:
- Does NOT run any live database restore or backup creation.
- Does NOT delete or modify any runtime files or database state.
- Verifies 0 bytes diff in runtime code against staging baseline 04cfaf0c3d60cb99a870f6d311c7db50c723b7ca.
- Uses try/except/else for all negative mutation checks so that a disabled guard
  never produces a false pass.
"""

from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

# Configure read-only in-memory SQLite before importing backend modules
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

PLAN_ROOT = Path("/home/ubuntu/dentix-ai-assistant-plan")
CODE_ROOT = Path("/home/ubuntu/dentix")
if str(CODE_ROOT) not in sys.path:
    sys.path.insert(0, str(CODE_ROOT))

REPORT_PATH = PLAN_ROOT / "docs/product/ai-assistant/tasks/results/T006.md"
STAGING_BASELINE_SHA = "04cfaf0c3d60cb99a870f6d311c7db50c723b7ca"
T001_ACCEPTED_SHA = "79bd8006d5688e9780d16a4aeba0a46f6b7a503f"
T005_ACCEPTED_SHA = "47e7337eff6d75e65b16f062f3737ffe637ba29b"
T006_REVIEW_BASE_SHA = "56da6005e4bf52be95f32a3efa17bff46a3ae2ab"

RUNTIME_PATHS = [
    "backend/app",
    "backend/services",
    "backend/crud",
    "backend/routers",
    "backend/models",
    "backend/workers",
    "backend/alembic",
    "scripts",
    "frontend",
]

# Critical non-business tables that MUST NEVER be included in clinic business archives
CRITICAL_EXCLUDED_EXISTING_TABLES = {
    "ai_logs",
    "ai_quota_windows",
    "ai_reservations",
    "audit_logs",
    "login_history",
    "security_events",
    "blocked_ips",
    "password_reset_tokens",
    "user_sessions",
    "google_oauth_attempts",
    "users",
    "tenants",
    "tenant_features",
    "feature_flags",
    "subscription_plans",
    "subscription_checkouts",
    "subscription_payments",
    "subscription_renewal_requests",
    "commercial_tenant_overrides",
    "domain_events",
    "background_jobs",
    "tenant_data_operations",
    "system_settings",
    "system_errors",
    "daily_system_stats",
    "support_messages",
}

# Critical approved clinical/financial tables that MUST remain in clinic business archives
# and MUST NEVER be deleted by AI conversation purge (D10, D23, D24)
CRITICAL_APPROVED_DOMAIN_TABLES = {
    "patients",
    "appointments",
    "treatments",
    "treatment_sessions",
    "care_sessions",
    "care_session_procedures",
    "care_session_steps",
    "care_observations",
    "clinical_events",
    "clinical_work_items",
    "clinical_treatment_plans",
    "payments",
    "clinical_charges",
    "expenses",
    "prescriptions",
    "tooth_status",
}

# Proposed assistant tables from SPEC.md §5 — all 7 MUST be excluded from clinic business archives
PROPOSED_ASSISTANT_TABLES = {
    "assistant_conversations",
    "assistant_messages",
    "assistant_action_drafts",
    "assistant_executions",
    "assistant_request_runs",
    "assistant_deletion_records",
    "assistant_provider_windows",
}

# Constants from codebase / SPEC.md §5 & §7 / DECISIONS.md (D09, D10, D23, D24, D28)
ACTIVE_CONVERSATION_RETENTION_DAYS = 30
DELETED_CONTENT_PURGE_SLA_HOURS = 24
ACTION_DRAFT_TTL_MINUTES = 10
DIAGNOSTIC_RUN_RETENTION_DAYS = 90

# Note: In backend/core/config.py:104-108, BACKUP_MISSED_RUN_GRACE_SECONDS has a configurable
# ceiling of 604,800s (7 days), used ONLY in backup_scheduler_service.py:100 (`elapsed > interval + grace`)
# to classify whether a scheduled backup run is overdue (`missed_run=True`).
# It is NOT an enforced upper bound on deletion purge, restore reconciliation, or disaster recovery.
# We keep 7 days strictly as an illustrative design assumption (`ILLUSTRATIVE_OPS_MARGIN_DAYS = 7`)
# for conditional examples (38d / 98d), never as a proven runtime bound.
ILLUSTRATIVE_OPS_MARGIN_DAYS = 7


def _validate_positive_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} must be a positive integer; got {value!r}")
    return value


def derive_tombstone_policy(
    *,
    infra_backup_max_age_days: int | None,
    ops_reconciliation_margin_days: int | None = None,
    active_delete_purge_hours: int = DELETED_CONTENT_PURGE_SLA_HOURS,
    infra_age_gate_enforced: bool = False,
    ops_margin_enforced: bool = False,
    recovery_barrier_enforced: bool = False,
    configured_tombstone_ttl_days: int | None = None,
    request_live_persistence_approval: bool = False,
    request_tombstone_purge_authorization: bool = False,
) -> dict[str, Any]:
    """
    Derive and validate the tombstone (`assistant_deletion_records`) retention policy
    per SPEC.md §7 and D24, strictly separating:
      (1) theoretical/conditional formula calculation, and
      (2) operational approval for live conversation persistence and tombstone purging.

    Rules:
    - `BACKUP_MISSED_RUN_GRACE_SECONDS` (max 7d in config.py:104-108) only classifies overdue
      scheduler runs; it does NOT prove or enforce `ops_reconciliation_margin_days` (`M_ops`).
    - If `infra_backup_max_age_days` is None OR `ops_reconciliation_margin_days` is None:
      even the theoretical numeric bound is incomplete (`PENDING`), and neither live persistence
      approval nor finite tombstone expiration is permitted.
    - If both `infra_backup_max_age_days` (> 0) and `ops_reconciliation_margin_days` (> 0) are
      supplied as design parameters, `theoretical_min_tombstone_ttl_days` is calculated as:
        ceil(infra_backup_max_age_days + active_delete_purge_hours / 24 + ops_reconciliation_margin_days)
      HOWEVER, unless `infra_age_gate_enforced`, `ops_margin_enforced`, and
      `recovery_barrier_enforced` are ALL True, the result remains a
      `CONDITIONAL_EXAMPLE_UNPROVEN_ENFORCEMENT` with:
        `live_conversation_persistence_approved = False`
        `tombstone_purge_allowed = False`
    """
    if isinstance(active_delete_purge_hours, bool) or not isinstance(active_delete_purge_hours, int):
        raise ValueError("active_delete_purge_hours must be an int")
    if active_delete_purge_hours <= 0 or active_delete_purge_hours > 24:
        raise ValueError(
            f"active_delete_purge_hours must be in 1..24 per D24; got {active_delete_purge_hours}"
        )

    purge_days = (active_delete_purge_hours + 23) // 24  # 24h -> 1 day
    all_enforced = bool(
        infra_age_gate_enforced is True
        and ops_margin_enforced is True
        and recovery_barrier_enforced is True
    )

    if infra_backup_max_age_days is None or ops_reconciliation_margin_days is None:
        if request_live_persistence_approval or request_tombstone_purge_authorization:
            raise ValueError(
                "SPEC.md §7 violation: Cannot approve live conversation persistence or authorize "
                "tombstone purging when infra_backup_max_age_days or ops_reconciliation_margin_days "
                "is unproven/unbounded (None)."
            )
        if configured_tombstone_ttl_days is not None:
            raise ValueError(
                "Cannot configure a finite tombstone_ttl_days while infra_backup_max_age_days "
                "or ops_reconciliation_margin_days is unbounded/unproven (None)."
            )
        missing_parts = []
        if infra_backup_max_age_days is None:
            missing_parts.append("W_infra")
        if ops_reconciliation_margin_days is None:
            missing_parts.append("M_ops")
        return {
            "status": (
                "PENDING_INFRA_RETENTION_BOUND"
                if infra_backup_max_age_days is None
                else "PENDING_OPS_MARGIN_AND_ENFORCEMENT"
            ),
            "unproven_parameters": missing_parts,
            "live_conversation_persistence_approved": False,
            "tombstone_purge_allowed": False,
            "theoretical_min_tombstone_ttl_days": None,
            "effective_tombstone_ttl_days": None,
            "formula": "W_infra (PENDING) + 1d (24h active purge) + M_ops (PENDING)",
        }

    _validate_positive_int(infra_backup_max_age_days, "infra_backup_max_age_days")
    _validate_positive_int(ops_reconciliation_margin_days, "ops_reconciliation_margin_days")

    theoretical_min_ttl_days = (
        infra_backup_max_age_days + purge_days + ops_reconciliation_margin_days
    )

    if configured_tombstone_ttl_days is not None:
        _validate_positive_int(configured_tombstone_ttl_days, "configured_tombstone_ttl_days")
        if configured_tombstone_ttl_days < theoretical_min_ttl_days:
            raise ValueError(
                f"Configured tombstone_ttl_days ({configured_tombstone_ttl_days}) is shorter than "
                f"theoretical minimum ({theoretical_min_ttl_days} = {infra_backup_max_age_days} + "
                f"{purge_days} + {ops_reconciliation_margin_days})."
            )

    if not all_enforced:
        if request_live_persistence_approval or request_tombstone_purge_authorization:
            raise ValueError(
                "SPEC.md §7 violation: Passing numeric W_infra/M_ops values alone cannot approve "
                "live conversation persistence or tombstone purging without proven runtime/ops "
                "enforcement (infra_age_gate_enforced, ops_margin_enforced, recovery_barrier_enforced)."
            )
        return {
            "status": "CONDITIONAL_EXAMPLE_UNPROVEN_ENFORCEMENT",
            "live_conversation_persistence_approved": False,
            "tombstone_purge_allowed": False,
            "theoretical_min_tombstone_ttl_days": theoretical_min_ttl_days,
            "effective_tombstone_ttl_days": None,
            "formula": (
                f"CONDITIONAL: {infra_backup_max_age_days}d + {purge_days}d + "
                f"{ops_reconciliation_margin_days}d (assumed M_ops) = {theoretical_min_ttl_days}d"
            ),
        }

    return {
        "status": "BOUNDED_AND_ENFORCED",
        "live_conversation_persistence_approved": True,
        "tombstone_purge_allowed": True,
        "theoretical_min_tombstone_ttl_days": theoretical_min_ttl_days,
        "effective_tombstone_ttl_days": configured_tombstone_ttl_days or theoretical_min_ttl_days,
        "formula": (
            f"{infra_backup_max_age_days}d + {purge_days}d + "
            f"{ops_reconciliation_margin_days}d = {theoretical_min_ttl_days}d"
        ),
    }


def evaluate_recovery_barrier(
    *,
    restore_kind: str,
    now_utc: datetime,
    target_tenant_id: int | None = None,
    strict_single_tenant_input: bool = False,
    archive_patient_id_map: dict[int, int] | None = None,
    snapshot_timestamp_utc: datetime | None = None,
    tombstone_coverage_start_utc: datetime | None = None,
    external_post_snapshot_tombstones_verified: bool = False,
    conversations: list[dict[str, Any]],
    tombstones: list[dict[str, Any]],
    action_drafts: list[dict[str, Any]],
    quota_windows: list[dict[str, Any]],
    approved_domain_records: list[dict[str, Any]],
    assistant_executions: list[dict[str, Any]],
) -> dict[str, Any]:
    """
    Reference validator for the Recovery Barrier (SPEC.md §5 & §7, D09, D10, D23, D24, D28).

    Supports two distinct restore kinds:
    1. 'clinic_business_archive':
       - Restores only the 45 ARCHIVE_COLUMNS tables for a single target clinic (`target_tenant_id`).
       - MUST specify a valid positive integer `target_tenant_id`.
       - Strictly enforces tenant isolation:
         * If `strict_single_tenant_input=True`, raises ValueError if any conversation or draft
           belongs to a tenant other than `target_tenant_id`.
         * Otherwise, only applies restore barrier actions to rows with `tenant_id == target_tenant_id`,
           leaving all other clinics' conversations (including their `context_patient_id` and
           `context_session_id`) and action drafts (including `ready`/`collecting` states)
           100% untouched.
       - Never uses archive `id_maps` (`archive_patient_id_map`) to auto-rebind live conversation
         contexts! In `tenant_archive_import.py:106,157`, `id_maps` keys are row IDs from inside
         the archive file, whereas `assistant_conversations.context_patient_id` is a pre-restore
         live DB row ID. Numeric coincidence (e.g. archive ID 101 -> new ID 501, or 101 -> 101)
         does NOT prove patient identity. Passing `archive_patient_id_map` is rejected with ValueError.
       - For `target_tenant_id`, detaches all bound patient/session contexts (`context_patient_id = None`,
         `context_session_id = None`, `context_status = 'detached_by_tenant_restore'`,
         `context_reselection_required = True`) until explicit new selection by the user, and
         expires all pending `collecting`/`ready` action drafts for `target_tenant_id`.

    2. 'infrastructure_snapshot':
       - Restores a full database `pg_dump` snapshot taken at `snapshot_timestamp_utc`.
       - Rejects fail-closed if `snapshot_timestamp_utc` is missing or older than
         `tombstone_coverage_start_utc`.
       - Physical truth guard: a cold DB snapshot taken at T_snapshot does NOT contain
         deletions performed after T_snapshot unless `external_post_snapshot_tombstones_verified`
         is True. If False, the barrier quarantines pre-restore conversations rather than
         falsely claiming post-snapshot deletions were preserved.
       - Applies tombstones (`assistant_deletion_records`), 30-day inactivity expiry, and
         unconditional expiration of all pre-restore `collecting`/`ready` action drafts.
    """
    if restore_kind not in {"clinic_business_archive", "infrastructure_snapshot"}:
        raise ValueError(f"Unsupported restore_kind: {restore_kind}")

    # Validate tenant_id presence on all input entities
    for conv in conversations:
        _validate_positive_int(conv.get("tenant_id"), "conversation.tenant_id")
    for draft in action_drafts:
        _validate_positive_int(draft.get("tenant_id"), "action_draft.tenant_id")
    for ts in tombstones:
        _validate_positive_int(ts.get("tenant_id"), "tombstone.tenant_id")

    tombstone_ids = {(t["tenant_id"], t["conversation_id"]) for t in tombstones}
    expiry_cutoff = now_utc - timedelta(days=ACTIVE_CONVERSATION_RETENTION_DAYS)

    kept_conversations: list[dict[str, Any]] = []
    untouched_other_tenant_conversations: list[dict[str, Any]] = []
    purged_conversation_ids: list[str] = []
    quarantined_conversation_ids: list[str] = []
    updated_drafts: list[dict[str, Any]] = []

    if restore_kind == "clinic_business_archive":
        _validate_positive_int(target_tenant_id, "target_tenant_id")

        if archive_patient_id_map is not None:
            raise ValueError(
                "IdentityIsolationError: Cannot use archive_patient_id_map (archive-source IDs -> "
                "new DB IDs from tenant_archive_import.py) to remap pre-restore live conversation "
                "context_patient_id. Archive row IDs do not prove identity of pre-restore DB rows; "
                "patient/session context must be detached until explicit user re-selection."
            )

        if strict_single_tenant_input:
            foreign_convs = [c["conversation_id"] for c in conversations if c["tenant_id"] != target_tenant_id]
            foreign_drafts = [d["draft_id"] for d in action_drafts if d["tenant_id"] != target_tenant_id]
            if foreign_convs or foreign_drafts:
                raise ValueError(
                    f"TenantIsolationError: Mixed-tenant input rejected for target_tenant_id={target_tenant_id} "
                    f"(foreign_convs={foreign_convs}, foreign_drafts={foreign_drafts})."
                )

        for conv in conversations:
            if conv["tenant_id"] != target_tenant_id:
                # Strictly preserve other clinics' conversations without any mutation
                untouched_conv = dict(conv)
                kept_conversations.append(untouched_conv)
                untouched_other_tenant_conversations.append(untouched_conv)
                continue

            if (
                (conv["tenant_id"], conv["conversation_id"]) in tombstone_ids
                or conv.get("deleted_at") is not None
                or conv["last_message_at"] <= expiry_cutoff
            ):
                purged_conversation_ids.append(conv["conversation_id"])
                continue

            conv_copy = dict(conv)
            # Unconditionally detach patient & session context for the restored clinic
            # so a restored patient with a colliding ID never inherits a prior patient's context.
            had_bound_context = (
                conv_copy.get("context_patient_id") is not None
                or conv_copy.get("context_session_id") is not None
            )
            conv_copy["detached_pre_restore_patient_id"] = conv_copy.get("context_patient_id")
            conv_copy["detached_pre_restore_session_id"] = conv_copy.get("context_session_id")
            conv_copy["context_patient_id"] = None
            conv_copy["context_session_id"] = None
            conv_copy["context_status"] = (
                "detached_by_tenant_restore" if had_bound_context else "unbound"
            )
            conv_copy["context_reselection_required"] = bool(had_bound_context)
            kept_conversations.append(conv_copy)

        for draft in action_drafts:
            d_copy = dict(draft)
            if d_copy["tenant_id"] == target_tenant_id and d_copy["state"] in {"collecting", "ready"}:
                d_copy["state"] = "expired"
                d_copy["invalidated_reason"] = "clinic_business_restore_context_reset"
            updated_drafts.append(d_copy)

        return {
            "restore_kind": restore_kind,
            "target_tenant_id": target_tenant_id,
            "assistant_traffic_allowed": True,
            "post_snapshot_deletion_claim": "NOT_APPLICABLE_EXCLUDED_FROM_ARCHIVE",
            "kept_conversations": kept_conversations,
            "untouched_other_tenant_conversations": untouched_other_tenant_conversations,
            "purged_conversation_ids": purged_conversation_ids,
            "quarantined_conversation_ids": quarantined_conversation_ids,
            "action_drafts": updated_drafts,
            "quota_windows_count": len(quota_windows),
            "approved_domain_records_count": len(approved_domain_records),
            "assistant_executions_count": len(assistant_executions),
        }

    # Infrastructure snapshot restore (full database across all tenants)
    if snapshot_timestamp_utc is None or tombstone_coverage_start_utc is None:
        raise RuntimeError(
            "RecoveryBarrierError: Cannot verify infrastructure snapshot without "
            "snapshot_timestamp_utc and tombstone_coverage_start_utc."
        )
    if snapshot_timestamp_utc < tombstone_coverage_start_utc:
        raise RuntimeError(
            f"RecoveryBarrierError: Snapshot ({snapshot_timestamp_utc.isoformat()}) is older than "
            f"earliest retained tombstone coverage ({tombstone_coverage_start_utc.isoformat()}). "
            "Refusing to expose restored conversations."
        )

    # Every pre-restore draft across the restored DB snapshot MUST be expired unconditionally
    for draft in action_drafts:
        d_copy = dict(draft)
        if d_copy["state"] in {"collecting", "ready"}:
            d_copy["state"] = "expired"
            d_copy["invalidated_reason"] = "infrastructure_restore_barrier"
        updated_drafts.append(d_copy)

    if not external_post_snapshot_tombstones_verified:
        for conv in conversations:
            if (
                (conv["tenant_id"], conv["conversation_id"]) in tombstone_ids
                or conv.get("deleted_at") is not None
                or conv["last_message_at"] <= expiry_cutoff
            ):
                purged_conversation_ids.append(conv["conversation_id"])
            else:
                quarantined_conversation_ids.append(conv["conversation_id"])
        return {
            "restore_kind": restore_kind,
            "target_tenant_id": None,
            "assistant_traffic_allowed": True,
            "post_snapshot_deletion_claim": "UNPROVEN_POST_SNAPSHOT_WINDOW_QUARANTINED",
            "kept_conversations": [],
            "untouched_other_tenant_conversations": [],
            "purged_conversation_ids": purged_conversation_ids,
            "quarantined_conversation_ids": quarantined_conversation_ids,
            "action_drafts": updated_drafts,
            "quota_windows_count": len(quota_windows),
            "approved_domain_records_count": len(approved_domain_records),
            "assistant_executions_count": len(assistant_executions),
        }

    # External post-snapshot tombstones were verified and merged into `tombstones`
    for conv in conversations:
        if (conv["tenant_id"], conv["conversation_id"]) in tombstone_ids:
            purged_conversation_ids.append(conv["conversation_id"])
            continue
        if conv.get("deleted_at") is not None:
            purged_conversation_ids.append(conv["conversation_id"])
            continue
        if conv["last_message_at"] <= expiry_cutoff:
            purged_conversation_ids.append(conv["conversation_id"])
            continue
        kept_conversations.append(dict(conv))

    return {
        "restore_kind": restore_kind,
        "target_tenant_id": None,
        "assistant_traffic_allowed": True,
        "post_snapshot_deletion_claim": "VERIFIED_WITH_EXTERNAL_TOMBSTONE_REPLAY",
        "kept_conversations": kept_conversations,
        "untouched_other_tenant_conversations": [],
        "purged_conversation_ids": purged_conversation_ids,
        "quarantined_conversation_ids": quarantined_conversation_ids,
        "action_drafts": updated_drafts,
        "quota_windows_count": len(quota_windows),
        "approved_domain_records_count": len(approved_domain_records),
        "assistant_executions_count": len(assistant_executions),
    }


def audit_archive_table_isolation(
    archive_columns: dict[str, tuple[str, ...]],
    all_sqlalchemy_tables: set[str],
) -> dict[str, Any]:
    """
    Verify that `ARCHIVE_COLUMNS` strictly isolates clinic business tables from
    AI quotas, audit logs, security/session tables, and proposed `assistant_*` tables.
    """
    archive_table_set = set(archive_columns.keys())

    missing_in_sqlalchemy = archive_table_set - all_sqlalchemy_tables
    if missing_in_sqlalchemy:
        raise AssertionError(
            f"ARCHIVE_COLUMNS contains tables not in SQLAlchemy metadata: {sorted(missing_in_sqlalchemy)}"
        )

    leaked_critical_excluded = archive_table_set & CRITICAL_EXCLUDED_EXISTING_TABLES
    if leaked_critical_excluded:
        raise AssertionError(
            f"CRITICAL SECURITY VIOLATION: Excluded system/quota/audit tables leaked into "
            f"ARCHIVE_COLUMNS: {sorted(leaked_critical_excluded)}"
        )

    leaked_assistant_tables = archive_table_set & PROPOSED_ASSISTANT_TABLES
    if leaked_assistant_tables:
        raise AssertionError(
            f"CRITICAL PRIVACY VIOLATION: Assistant tables leaked into ARCHIVE_COLUMNS: "
            f"{sorted(leaked_assistant_tables)}"
        )

    missing_approved_domain = CRITICAL_APPROVED_DOMAIN_TABLES - archive_table_set
    if missing_approved_domain:
        raise AssertionError(
            f"Approved clinical/financial domain tables missing from ARCHIVE_COLUMNS: "
            f"{sorted(missing_approved_domain)}"
        )

    excluded_tables = sorted(all_sqlalchemy_tables - archive_table_set)
    return {
        "total_sqlalchemy_tables": len(all_sqlalchemy_tables),
        "included_archive_tables_count": len(archive_table_set),
        "excluded_sqlalchemy_tables_count": len(excluded_tables),
        "excluded_tables": excluded_tables,
    }


def check_git_and_zero_runtime_diff() -> None:
    print("[1/6] Checking git lineage and zero runtime code diff...")
    branch = subprocess.check_output(
        ["git", "-C", str(PLAN_ROOT), "rev-parse", "--abbrev-ref", "HEAD"],
        text=True,
    ).strip()
    assert branch == "docs/ai-assistant-redesign-plan", f"Unexpected branch: {branch}"

    for ancestor_sha, label in [
        (STAGING_BASELINE_SHA, "origin/staging baseline"),
        (T001_ACCEPTED_SHA, "T001 ACCEPTED commit"),
        (T005_ACCEPTED_SHA, "T005 ACCEPTED commit"),
        (T006_REVIEW_BASE_SHA, "T006 REVIEW commit"),
    ]:
        rc = subprocess.call(
            ["git", "-C", str(PLAN_ROOT), "merge-base", "--is-ancestor", ancestor_sha, "HEAD"]
        )
        assert rc == 0, f"HEAD does not descend from {label} ({ancestor_sha})"

    diff_output = subprocess.check_output(
        ["git", "-C", str(PLAN_ROOT), "diff", STAGING_BASELINE_SHA, "--", *RUNTIME_PATHS],
        text=True,
    )
    assert diff_output == "", (
        f"Runtime paths have non-zero diff against {STAGING_BASELINE_SHA}:\n{diff_output[:500]}"
    )
    print("  -> PASS: Branch is docs/ai-assistant-redesign-plan, lineage verified, 0 bytes runtime diff.")


def check_table_inventory_and_archive_isolation() -> None:
    print("[2/6] Checking SQLAlchemy 76-table inventory vs ARCHIVE_COLUMNS (45 tables)...")
    from backend import models
    from backend.services.tenant_archive_registry import (
        ARCHIVE_COLUMNS,
        STAFF_REFERENCE_COLUMNS,
        validate_archive_sections,
    )

    all_tables = set(models.Base.metadata.tables.keys())
    assert len(all_tables) == 76, f"Expected 76 SQLAlchemy tables, found {len(all_tables)}"
    assert len(ARCHIVE_COLUMNS) == 45, f"Expected 45 ARCHIVE_COLUMNS tables, found {len(ARCHIVE_COLUMNS)}"

    audit_result = audit_archive_table_isolation(ARCHIVE_COLUMNS, all_tables)
    assert audit_result["excluded_sqlalchemy_tables_count"] == 31, (
        f"Expected 31 excluded tables, got {audit_result['excluded_sqlalchemy_tables_count']}"
    )

    expected_staff_cols = frozenset({
        "id",
        "username",
        "full_name",
        "email",
        "commission_percent",
        "fixed_salary",
        "per_appointment_fee",
        "hire_date",
    })
    assert STAFF_REFERENCE_COLUMNS == expected_staff_cols, (
        f"Unexpected STAFF_REFERENCE_COLUMNS: {STAFF_REFERENCE_COLUMNS}"
    )

    import_src = (CODE_ROOT / "backend/services/tenant_archive_import.py").read_text(encoding="utf-8")
    assert "ARCHIVE_COLUMNS" in import_src
    assert "financial_fields = ('commission_percent', 'fixed_salary', 'per_appointment_fee', 'hire_date')" in import_src
    assert "table_map[source['id']] = row.id" in import_src
    for forbidden_table in ("ai_quota_windows", "ai_reservations", "ai_logs", "audit_logs"):
        assert forbidden_table not in import_src, (
            f"Forbidden table {forbidden_table} referenced in tenant_archive_import.py"
        )

    d42_src = (
        CODE_ROOT / "backend/alembic/versions/d42a71e9bc83_restore_transaction_gate.py"
    ).read_text(encoding="utf-8")
    assert "NAMESPACE = 1146377304" in d42_src
    for forbidden_table in ("ai_quota_windows", "ai_reservations", "ai_logs", "audit_logs"):
        assert f'"{forbidden_table}"' not in d42_src

    valid_data = {k: [] for k in ARCHIVE_COLUMNS}
    valid_data["staff_references"] = []
    validate_archive_sections({"data": valid_data}, tenant_id=1)
    print(
        "  -> PASS: 76 SQLAlchemy tables verified (45 in ARCHIVE_COLUMNS, 31 excluded; "
        "AI quotas & audit logs strictly isolated)."
    )


def check_five_backup_and_restore_mechanisms() -> None:
    print("[3/6] Auditing all 5 backup/restore mechanisms and retention evidence...")
    from backend.core.config import (
        get_backup_missed_run_grace_seconds,
        get_backup_schedule_interval_seconds,
        is_backup_scheduler_enabled,
    )
    from backend.services.backup_scheduler_service import (
        BACKUP_ADVISORY_LOCK_KEY,
        BACKUP_EVENT_TYPE,
        BACKUP_JOB_NAME,
    )
    from backend.services.tenant_archive import DEFAULT_MAX_BYTES, MAGIC, VERSION
    from backend.services.tenant_backup_config import supported_archive_revisions
    from scripts.ops import guarded_backup, guarded_restore

    assert MAGIC == b"DENTIX-CLINIC\x00"
    assert VERSION == 1
    assert DEFAULT_MAX_BYTES == 100 * 1024 * 1024
    revs = supported_archive_revisions("head_rev")
    assert "d42a71e9bc83" in revs and "head_rev" in revs

    preview_src = (CODE_ROOT / "backend/services/tenant_restore_preview.py").read_text(encoding="utf-8")
    assert "timedelta(minutes=10)" in preview_src
    assert "timedelta(hours=2)" in preview_src

    import_src = (CODE_ROOT / "backend/services/tenant_archive_import.py").read_text(encoding="utf-8")
    coordinator_src = (CODE_ROOT / "backend/services/tenant_restore_coordinator.py").read_text(encoding="utf-8")
    assert "GATE_NAMESPACE = 1146377304" in import_src
    assert "pg_advisory_xact_lock" in import_src
    assert "operation.encrypted_payload = None" in coordinator_src

    drive_backup_src = (CODE_ROOT / "backend/services/clinic_drive_backup.py").read_text(encoding="utf-8")
    assert "timedelta(days=2)" in drive_backup_src
    assert "encode_archive" in drive_backup_src
    drive_provider_src = (CODE_ROOT / "backend/services/clinic_drive_provider.py").read_text(encoding="utf-8")
    assert "def upload_backup" in drive_provider_src
    assert "def list_backups" in drive_provider_src
    assert "def download_backup" in drive_provider_src
    assert "def delete_backup" not in drive_provider_src
    settings_router_src = (CODE_ROOT / "backend/routers/settings.py").read_text(encoding="utf-8")
    assert "status_code=501" in settings_router_src
    assert "النسخ الاحتياطي التلقائي غير مفعّل بعد. استخدم النسخ اليدوي حتى إطلاق المجدول." in settings_router_src

    export_src = (CODE_ROOT / "backend/services/export_service.py").read_text(encoding="utf-8")
    legacy_src = (CODE_ROOT / "backend/services/tenant_archive_legacy.py").read_text(encoding="utf-8")
    assert '"version": "1.0"' in export_src
    assert "def missing_legacy_sections" in legacy_src
    assert "def ensure_missing_sections_empty" in legacy_src

    assert guarded_backup.MAGIC == b"DENTIX-BACKUP-AES256-GCM\x00"
    assert guarded_restore.MAGIC == b"DENTIX-BACKUP-AES256-GCM\x00"
    gb_src = (CODE_ROOT / "scripts/ops/guarded_backup.py").read_text(encoding="utf-8")
    gr_src = (CODE_ROOT / "scripts/ops/guarded_restore.py").read_text(encoding="utf-8")
    assert '"format_version": "2.1"' in gb_src
    assert "--format=custom" in gb_src
    assert "validate_database_target(db_url, is_destructive=True)" in gr_src
    assert "dry_run: bool = True" in gr_src

    assert BACKUP_ADVISORY_LOCK_KEY == 0x44454E544958
    assert BACKUP_EVENT_TYPE == "system.backup.requested"
    assert BACKUP_JOB_NAME == "system_backup"
    assert get_backup_schedule_interval_seconds() == 86400
    assert get_backup_missed_run_grace_seconds() == 3600
    assert is_backup_scheduler_enabled() is False

    # Verify that backup_scheduler_service.py uses grace_seconds ONLY for `elapsed > interval + grace`
    sched_src = (CODE_ROOT / "backend/services/backup_scheduler_service.py").read_text(encoding="utf-8")
    assert "elapsed > interval + grace" in sched_src

    local_backups_dir = CODE_ROOT / "backups"
    assert not local_backups_dir.exists() or list(local_backups_dir.rglob("*.enc")) == []

    admin_sys_src = (CODE_ROOT / "backend/routers/admin_system.py").read_text(encoding="utf-8")
    assert "/system/backup/google-upload" in admin_sys_src
    sys_admin_src = (CODE_ROOT / "backend/routers/system_admin.py").read_text(encoding="utf-8")
    assert "410" in sys_admin_src and "409" in sys_admin_src

    print("  -> PASS: All 5 backup/restore mechanisms and retention configurations verified.")


def check_tombstone_policy_and_recovery_barrier() -> None:
    print("[4/6] Verifying tombstone TTL derivation, multi-tenant isolation, and identity collision guards...")

    # 1. Unbounded infra retention -> PENDING_INFRA_RETENTION_BOUND, not approved
    pending_policy = derive_tombstone_policy(infra_backup_max_age_days=None)
    assert pending_policy["status"] == "PENDING_INFRA_RETENTION_BOUND"
    assert pending_policy["live_conversation_persistence_approved"] is False
    assert pending_policy["tombstone_purge_allowed"] is False
    assert pending_policy["theoretical_min_tombstone_ttl_days"] is None

    # 2. Passing W_infra=30 alone (with M_ops=None) -> PENDING_OPS_MARGIN_AND_ENFORCEMENT, not approved
    w30_only = derive_tombstone_policy(infra_backup_max_age_days=30)
    assert w30_only["status"] == "PENDING_OPS_MARGIN_AND_ENFORCEMENT"
    assert w30_only["live_conversation_persistence_approved"] is False
    assert w30_only["tombstone_purge_allowed"] is False
    assert w30_only["theoretical_min_tombstone_ttl_days"] is None

    # 3. Passing W_infra=30 and illustrative M_ops=7 WITHOUT enforcement proof ->
    #    returns conditional example 38d, but STILL keeps approval and purge False!
    p30_cond = derive_tombstone_policy(
        infra_backup_max_age_days=30,
        ops_reconciliation_margin_days=ILLUSTRATIVE_OPS_MARGIN_DAYS,
    )
    assert p30_cond["status"] == "CONDITIONAL_EXAMPLE_UNPROVEN_ENFORCEMENT"
    assert p30_cond["theoretical_min_tombstone_ttl_days"] == 38
    assert p30_cond["live_conversation_persistence_approved"] is False
    assert p30_cond["tombstone_purge_allowed"] is False
    assert p30_cond["effective_tombstone_ttl_days"] is None

    # 4. Passing W_infra=90 and illustrative M_ops=7 WITHOUT enforcement proof ->
    #    returns conditional example 98d, with approval and purge False!
    p90_cond = derive_tombstone_policy(
        infra_backup_max_age_days=90,
        ops_reconciliation_margin_days=ILLUSTRATIVE_OPS_MARGIN_DAYS,
    )
    assert p90_cond["status"] == "CONDITIONAL_EXAMPLE_UNPROVEN_ENFORCEMENT"
    assert p90_cond["theoretical_min_tombstone_ttl_days"] == 98
    assert p90_cond["live_conversation_persistence_approved"] is False
    assert p90_cond["tombstone_purge_allowed"] is False

    # 5. Only when all 3 enforcement gates are explicitly proven True does approval become True
    p30_enforced = derive_tombstone_policy(
        infra_backup_max_age_days=30,
        ops_reconciliation_margin_days=ILLUSTRATIVE_OPS_MARGIN_DAYS,
        infra_age_gate_enforced=True,
        ops_margin_enforced=True,
        recovery_barrier_enforced=True,
    )
    assert p30_enforced["status"] == "BOUNDED_AND_ENFORCED"
    assert p30_enforced["live_conversation_persistence_approved"] is True
    assert p30_enforced["tombstone_purge_allowed"] is True
    assert p30_enforced["effective_tombstone_ttl_days"] == 38

    now = datetime(2026, 11, 11, 19, 0, 0, tzinfo=timezone.utc)
    snapshot_ts = now - timedelta(days=2)
    coverage_start = now - timedelta(days=38)

    # Multi-tenant & Identity Collision Scenario:
    # - Clinic 1 (target_tenant_id=1) is being restored from a .dentix archive.
    #   Before restore, Clinic 1 had `conv_t1_active` bound to `context_patient_id=101`
    #   ("Patient Ahmed before restore") and `context_session_id=301`.
    #   In the restored archive for Clinic 1, archive row id=101 ("Patient Sara in archive")
    #   was imported as new DB row 501 (or even 101).
    #   Clinic 1's conversation MUST detach `context_patient_id` -> None and `context_session_id` -> None!
    # - Clinic 2 (tenant_id=2) is NOT being restored.
    #   Clinic 2 has `conv_t2_active` bound to `context_patient_id=101` and `context_session_id=401`,
    #   plus a `ready` action draft `d_t2_ready`.
    #   Restoring Clinic 1 MUST NOT modify Clinic 2's conversation context or expire Clinic 2's draft!
    sample_conversations = [
        {
            "tenant_id": 1,
            "conversation_id": "conv_t1_active",
            "last_message_at": now - timedelta(days=3),
            "deleted_at": None,
            "context_patient_id": 101,
            "context_session_id": 301,
            "pre_restore_patient_label": "Ahmed (pre-restore DB row 101)",
        },
        {
            "tenant_id": 1,
            "conversation_id": "conv_t1_tombstoned",
            "last_message_at": now - timedelta(days=1),
            "deleted_at": None,
            "context_patient_id": 101,
            "context_session_id": None,
        },
        {
            "tenant_id": 1,
            "conversation_id": "conv_t1_expired_31d",
            "last_message_at": now - timedelta(days=31),
            "deleted_at": None,
            "context_patient_id": 102,
            "context_session_id": None,
        },
        {
            "tenant_id": 1,
            "conversation_id": "conv_t1_soft_deleted",
            "last_message_at": now - timedelta(hours=5),
            "deleted_at": now - timedelta(hours=2),
            "context_patient_id": 101,
            "context_session_id": None,
        },
        {
            "tenant_id": 2,
            "conversation_id": "conv_t2_active",
            "last_message_at": now - timedelta(days=1),
            "deleted_at": None,
            "context_patient_id": 101,
            "context_session_id": 401,
            "pre_restore_patient_label": "Clinic 2 Patient 101 (must remain untouched)",
        },
    ]
    sample_tombstones = [
        {
            "tenant_id": 1,
            "conversation_id": "conv_t1_tombstoned",
            "deleted_at": now - timedelta(hours=12),
        }
    ]
    sample_drafts = [
        {"tenant_id": 1, "draft_id": "d_t1_ready", "conversation_id": "conv_t1_active", "state": "ready"},
        {"tenant_id": 1, "draft_id": "d_t1_collecting", "conversation_id": "conv_t1_tombstoned", "state": "collecting"},
        {"tenant_id": 2, "draft_id": "d_t2_ready", "conversation_id": "conv_t2_active", "state": "ready"},
    ]
    sample_quotas = [
        {"tenant_id": 1, "window_key": "daily", "used": 42},
        {"tenant_id": 2, "window_key": "daily", "used": 17},
    ]
    sample_domain = [{"id": 5001, "tenant_id": 1, "type": "payment", "amount": 800}]
    sample_executions = [{"execution_id": "exec_1", "tenant_id": 1, "action": "create_payment"}]

    # Case A: Clinic business archive restore for target_tenant_id=1
    res_clinic = evaluate_recovery_barrier(
        restore_kind="clinic_business_archive",
        target_tenant_id=1,
        now_utc=now,
        conversations=sample_conversations,
        tombstones=sample_tombstones,
        action_drafts=sample_drafts,
        quota_windows=sample_quotas,
        approved_domain_records=sample_domain,
        assistant_executions=sample_executions,
    )
    kept_by_id = {c["conversation_id"]: c for c in res_clinic["kept_conversations"]}
    assert set(kept_by_id.keys()) == {"conv_t1_active", "conv_t2_active"}

    # Verify Clinic 1's active conversation had its patient & session context DETACHED (never remapped to 501 or kept as 101)
    c_t1 = kept_by_id["conv_t1_active"]
    assert c_t1["context_patient_id"] is None
    assert c_t1["context_session_id"] is None
    assert c_t1["detached_pre_restore_patient_id"] == 101
    assert c_t1["detached_pre_restore_session_id"] == 301
    assert c_t1["context_status"] == "detached_by_tenant_restore"
    assert c_t1["context_reselection_required"] is True

    # Verify Clinic 2's active conversation was 100% UNTOUCHED
    c_t2 = kept_by_id["conv_t2_active"]
    assert c_t2["context_patient_id"] == 101
    assert c_t2["context_session_id"] == 401
    assert "context_reselection_required" not in c_t2
    assert len(res_clinic["untouched_other_tenant_conversations"]) == 1
    assert res_clinic["untouched_other_tenant_conversations"][0]["conversation_id"] == "conv_t2_active"

    # Verify Clinic 1's drafts were expired, while Clinic 2's ready draft remained 'ready'
    drafts_by_id = {d["draft_id"]: d for d in res_clinic["action_drafts"]}
    assert drafts_by_id["d_t1_ready"]["state"] == "expired"
    assert drafts_by_id["d_t1_collecting"]["state"] == "expired"
    assert drafts_by_id["d_t2_ready"]["state"] == "ready"
    assert "invalidated_reason" not in drafts_by_id["d_t2_ready"]

    assert set(res_clinic["purged_conversation_ids"]) == {
        "conv_t1_tombstoned",
        "conv_t1_expired_31d",
        "conv_t1_soft_deleted",
    }
    assert res_clinic["quota_windows_count"] == 2
    assert res_clinic["approved_domain_records_count"] == 1
    assert res_clinic["assistant_executions_count"] == 1

    # Case B: Infrastructure snapshot restore WITHOUT external post-snapshot tombstone replay
    res_infra_cold = evaluate_recovery_barrier(
        restore_kind="infrastructure_snapshot",
        now_utc=now,
        snapshot_timestamp_utc=snapshot_ts,
        tombstone_coverage_start_utc=coverage_start,
        external_post_snapshot_tombstones_verified=False,
        conversations=sample_conversations,
        tombstones=sample_tombstones,
        action_drafts=sample_drafts,
        quota_windows=sample_quotas,
        approved_domain_records=sample_domain,
        assistant_executions=sample_executions,
    )
    assert res_infra_cold["post_snapshot_deletion_claim"] == "UNPROVEN_POST_SNAPSHOT_WINDOW_QUARANTINED"
    assert res_infra_cold["kept_conversations"] == []
    assert set(res_infra_cold["quarantined_conversation_ids"]) == {"conv_t1_active", "conv_t2_active"}
    assert set(res_infra_cold["purged_conversation_ids"]) == {
        "conv_t1_tombstoned",
        "conv_t1_expired_31d",
        "conv_t1_soft_deleted",
    }
    assert all(d["state"] == "expired" for d in res_infra_cold["action_drafts"])

    # Case C: Infrastructure snapshot restore WITH verified external tombstone replay
    res_infra_verified = evaluate_recovery_barrier(
        restore_kind="infrastructure_snapshot",
        now_utc=now,
        snapshot_timestamp_utc=snapshot_ts,
        tombstone_coverage_start_utc=coverage_start,
        external_post_snapshot_tombstones_verified=True,
        conversations=sample_conversations,
        tombstones=sample_tombstones,
        action_drafts=sample_drafts,
        quota_windows=sample_quotas,
        approved_domain_records=sample_domain,
        assistant_executions=sample_executions,
    )
    assert res_infra_verified["post_snapshot_deletion_claim"] == "VERIFIED_WITH_EXTERNAL_TOMBSTONE_REPLAY"
    assert {c["conversation_id"] for c in res_infra_verified["kept_conversations"]} == {
        "conv_t1_active",
        "conv_t2_active",
    }
    assert res_infra_verified["quarantined_conversation_ids"] == []
    assert all(d["state"] == "expired" for d in res_infra_verified["action_drafts"])

    print(
        "  -> PASS: Tombstone policy derivation, multi-tenant restore isolation, "
        "and patient identity detachment passed."
    )


def check_negative_mutations() -> None:
    print("[5/6] Running 9 negative mutation checks (using try/except/else)...")
    from backend import models
    from backend.services.tenant_archive import ArchiveError
    from backend.services.tenant_archive_registry import (
        ARCHIVE_COLUMNS,
        validate_archive_sections,
    )

    all_tables = set(models.Base.metadata.tables.keys())
    now = datetime(2026, 11, 11, 19, 0, 0, tzinfo=timezone.utc)

    # Mutation 1: Inject `ai_quota_windows` or `assistant_conversations` into clinic archive payload
    for forbidden_section in ("ai_quota_windows", "assistant_conversations", "audit_logs"):
        mutated_data = {k: [] for k in ARCHIVE_COLUMNS}
        mutated_data["staff_references"] = []
        mutated_data[forbidden_section] = []
        try:
            validate_archive_sections({"data": mutated_data}, tenant_id=1)
        except ArchiveError:
            pass
        else:
            raise RuntimeError(
                f"NEGATIVE MUTATION 1 FAILED: validate_archive_sections accepted forbidden section '{forbidden_section}'"
            )

    # Mutation 2: Mutate ARCHIVE_COLUMNS copy to include `ai_reservations` -> audit_archive_table_isolation must reject
    mutated_archive_cols = dict(ARCHIVE_COLUMNS)
    mutated_archive_cols["ai_reservations"] = ("id", "tenant_id")
    try:
        audit_archive_table_isolation(mutated_archive_cols, all_tables)
    except AssertionError:
        pass
    else:
        raise RuntimeError(
            "NEGATIVE MUTATION 2 FAILED: audit_archive_table_isolation allowed ai_reservations in ARCHIVE_COLUMNS"
        )

    # Mutation 3: Mutate ARCHIVE_COLUMNS copy to include `assistant_conversations` -> audit_archive_table_isolation must reject
    mutated_archive_cols_2 = dict(ARCHIVE_COLUMNS)
    mutated_archive_cols_2["assistant_conversations"] = ("id", "tenant_id")
    all_tables_with_assistant = set(all_tables) | {"assistant_conversations"}
    try:
        audit_archive_table_isolation(mutated_archive_cols_2, all_tables_with_assistant)
    except AssertionError:
        pass
    else:
        raise RuntimeError(
            "NEGATIVE MUTATION 3 FAILED: audit_archive_table_isolation allowed assistant_conversations in ARCHIVE_COLUMNS"
        )

    # Mutation 4: Attempt to approve live conversation persistence when infra retention is None (unproven)
    try:
        derive_tombstone_policy(
            infra_backup_max_age_days=None,
            request_live_persistence_approval=True,
        )
    except ValueError:
        pass
    else:
        raise RuntimeError(
            "NEGATIVE MUTATION 4 FAILED: derive_tombstone_policy approved live persistence with unbounded infra retention"
        )

    # Mutation 5: Attempt to approve live persistence or tombstone purge with W_infra=30 and M_ops=7
    # WITHOUT runtime/operational enforcement proofs (Finding 3 counterexample)
    try:
        derive_tombstone_policy(
            infra_backup_max_age_days=30,
            ops_reconciliation_margin_days=7,
            infra_age_gate_enforced=False,
            ops_margin_enforced=False,
            recovery_barrier_enforced=False,
            request_live_persistence_approval=True,
        )
    except ValueError:
        pass
    else:
        raise RuntimeError(
            "NEGATIVE MUTATION 5 FAILED: derive_tombstone_policy approved live persistence without proven enforcement"
        )

    # Mutation 6: Attempt to configure tombstone TTL shorter than W_infra + 1d + M_ops (e.g., 30d < 38d)
    try:
        derive_tombstone_policy(
            infra_backup_max_age_days=30,
            ops_reconciliation_margin_days=7,
            infra_age_gate_enforced=True,
            ops_margin_enforced=True,
            recovery_barrier_enforced=True,
            configured_tombstone_ttl_days=30,
        )
    except ValueError:
        pass
    else:
        raise RuntimeError(
            "NEGATIVE MUTATION 6 FAILED: derive_tombstone_policy accepted tombstone_ttl_days=30 (< 38 minimum)"
        )

    # Mutation 7: Attempt clinic_business_archive restore without target_tenant_id or with mixed-tenant strict batch (Finding 1)
    try:
        evaluate_recovery_barrier(
            restore_kind="clinic_business_archive",
            target_tenant_id=None,
            now_utc=now,
            conversations=[],
            tombstones=[],
            action_drafts=[],
            quota_windows=[],
            approved_domain_records=[],
            assistant_executions=[],
        )
    except ValueError:
        pass
    else:
        raise RuntimeError(
            "NEGATIVE MUTATION 7A FAILED: evaluate_recovery_barrier allowed clinic_business_archive without target_tenant_id"
        )

    try:
        evaluate_recovery_barrier(
            restore_kind="clinic_business_archive",
            target_tenant_id=1,
            strict_single_tenant_input=True,
            now_utc=now,
            conversations=[
                {"tenant_id": 1, "conversation_id": "c1", "last_message_at": now, "deleted_at": None},
                {"tenant_id": 2, "conversation_id": "c2", "last_message_at": now, "deleted_at": None},
            ],
            tombstones=[],
            action_drafts=[],
            quota_windows=[],
            approved_domain_records=[],
            assistant_executions=[],
        )
    except ValueError:
        pass
    else:
        raise RuntimeError(
            "NEGATIVE MUTATION 7B FAILED: evaluate_recovery_barrier strict_single_tenant_input accepted foreign tenant rows"
        )

    # Mutation 8: Attempt to auto-remap live conversation context using archive_patient_id_map {101: 501} (Finding 2)
    try:
        evaluate_recovery_barrier(
            restore_kind="clinic_business_archive",
            target_tenant_id=1,
            archive_patient_id_map={101: 501},
            now_utc=now,
            conversations=[
                {
                    "tenant_id": 1,
                    "conversation_id": "c1",
                    "last_message_at": now,
                    "deleted_at": None,
                    "context_patient_id": 101,
                }
            ],
            tombstones=[],
            action_drafts=[],
            quota_windows=[],
            approved_domain_records=[],
            assistant_executions=[],
        )
    except ValueError:
        pass
    else:
        raise RuntimeError(
            "NEGATIVE MUTATION 8 FAILED: evaluate_recovery_barrier allowed archive_patient_id_map to remap live conversation context"
        )

    # Mutation 9: Attempt to pass recovery barrier when snapshot is older than tombstone coverage
    try:
        evaluate_recovery_barrier(
            restore_kind="infrastructure_snapshot",
            now_utc=now,
            snapshot_timestamp_utc=now - timedelta(days=45),
            tombstone_coverage_start_utc=now - timedelta(days=38),
            external_post_snapshot_tombstones_verified=True,
            conversations=[],
            tombstones=[],
            action_drafts=[],
            quota_windows=[],
            approved_domain_records=[],
            assistant_executions=[],
        )
    except RuntimeError:
        pass
    else:
        raise RuntimeError(
            "NEGATIVE MUTATION 9 FAILED: evaluate_recovery_barrier allowed snapshot older than tombstone coverage"
        )

    # Verify that verify_t006.py itself contains zero `assert False` inside `try` blocks
    self_ast = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    for node in ast.walk(self_ast):
        if isinstance(node, ast.Try):
            for child in ast.walk(node):
                if isinstance(child, ast.Assert) and isinstance(child.test, ast.Constant) and child.test.value is False:
                    raise RuntimeError("verify_t006.py contains forbidden `assert False` inside a `try` block")

    print("  -> PASS: All 9 negative mutations rejected properly via try/except/else.")


def check_report_completeness() -> None:
    print("[6/6] Verifying T006 report completeness and required evidence markers...")
    if not REPORT_PATH.exists():
        raise FileNotFoundError(f"Missing report file: {REPORT_PATH}")

    text = REPORT_PATH.read_text(encoding="utf-8")
    required_tokens = [
        "Task ID: T006",
        "56da6005e4bf52be95f32a3efa17bff46a3ae2ab",
        "DENTIX-CLINIC\\x00",
        "DENTIX-BACKUP-AES256-GCM\\x00",
        "ARCHIVE_COLUMNS",
        "staff_references",
        "guarded_backup.py",
        "guarded_restore.py",
        "backup_scheduler_service.py",
        "clinic_drive_backup.py",
        "export_service.py",
        "backup_service.py",
        "assistant_conversations",
        "assistant_messages",
        "assistant_action_drafts",
        "assistant_executions",
        "assistant_request_runs",
        "assistant_deletion_records",
        "assistant_provider_windows",
        "ai_quota_windows",
        "ai_reservations",
        "ai_logs",
        "audit_logs",
        "PENDING",
        "38",
        "98",
        "1146377304",
        "0x44454E544958",
        "target_tenant_id",
        "detached_by_tenant_restore",
        "id_maps",
        "elapsed > interval + grace",
        "CONDITIONAL_EXAMPLE_UNPROVEN_ENFORCEMENT",
    ]
    missing = [tok for tok in required_tokens if tok not in text]
    if missing:
        raise AssertionError(f"T006.md is missing required evidence tokens: {missing}")

    print(f"  -> PASS: {REPORT_PATH.relative_to(PLAN_ROOT)} verified ({len(text)} chars, all tokens present).")


def main() -> int:
    check_git_and_zero_runtime_diff()
    check_table_inventory_and_archive_isolation()
    check_five_backup_and_restore_mechanisms()
    check_tombstone_policy_and_recovery_barrier()
    check_negative_mutations()
    check_report_completeness()
    print("\nALL 6 T006 VERIFICATION GROUPS (AND 9 NEGATIVE MUTATIONS) PASSED (EXIT 0).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
