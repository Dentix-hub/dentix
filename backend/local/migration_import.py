"""Local Edition importer for `.dmig` v1 Cloud -> Local clinic migration bundles."""

from __future__ import annotations

from datetime import datetime, timezone
import logging
import os
from pathlib import Path
import shutil
import tempfile
from typing import Any
import uuid

from sqlalchemy import create_engine, inspect, select, text

from backend import models  # noqa: F401
from backend.database import Base
from backend.local.backup import (
    BackupRestoreError,
    _normalize_pg_url,
    check_bundle_schema_compatibility,
    create_local_backup,
)
from backend.local.licensing.policy import LocalLicensePolicy
from backend.services.file_service import get_upload_root
from backend.services.local_migration_bundle import (
    EXCLUDED_TENANT_CLEARED_FIELDS,
    MIGRATION_TABLES,
    USER_CLEARED_FIELDS,
    MigrationBundleError,
    deserialize_row_for_table,
    unpack_migration_bundle,
)
from backend.services.tenant_archive_import import GATE_NAMESPACE

logger = logging.getLogger("dentix.local.migration_import")

_TRANSIENT_CLEANUP_ORDER: tuple[str, ...] = (
    "system_errors",
    "assistant_request_runs",
    "assistant_executions",
    "assistant_action_drafts",
    "assistant_messages",
    "assistant_conversations",
    "assistant_deletion_records",
    "ai_reservations",
    "ai_quota_windows",
    "ai_logs",
    "notification_reads",
    "notifications",
    "user_sessions",
    "password_reset_tokens",
    "login_history",
    "security_events",
    "audit_logs",
    "push_subscriptions",
    "user_onboarding_state",
    "tenant_data_operations",
    "domain_events",
    "background_jobs",
    "support_messages",
    "google_oauth_attempts",
    "commercial_tenant_overrides",
    "tenant_features",
    "subscription_renewal_requests",
    "subscription_checkouts",
    "subscription_payments",
)


def _resolve_sync_db_url(db_url: str | None = None) -> str:
    chosen = (
        (db_url or "").strip()
        or os.getenv("SYSTEM_DATABASE_URL", "").strip()
        or os.getenv("DATABASE_URL", "").strip()
    )
    if not chosen:
        raise MigrationBundleError("لم يتم ضبط رابط قاعدة البيانات SYSTEM_DATABASE_URL أو DATABASE_URL.")
    normalized = _normalize_pg_url(chosen)
    return normalized.replace("sqlite+aiosqlite://", "sqlite://", 1)


def _check_schema(rev: str, *, allow_unknown: bool = True) -> str:
    clean = (rev or "").strip()
    if clean == "unknown" and allow_unknown:
        return "exact"
    try:
        return check_bundle_schema_compatibility(clean)
    except BackupRestoreError as exc:
        raise MigrationBundleError(str(exc)) from exc


def preview_local_migration_bundle(bundle_bytes: bytes, transfer_key: str) -> dict[str, Any]:
    """Authenticate and inspect a `.dmig` bundle without modifying the local clinic database."""
    header, db_payload, _ = unpack_migration_bundle(bundle_bytes, transfer_key)
    compat = _check_schema(str(header.get("alembic_revision") or ""))

    tables = db_payload.get("tables") or {}
    users_rows = tables.get("users") or []
    active_users_count = sum(
        1
        for u in users_rows
        if u.get("role") != "super_admin"
        and bool(u.get("is_active", True))
        and not bool(u.get("is_deleted", False))
    )
    seat_limit = LocalLicensePolicy.get_seat_limit()
    seat_warning = None
    if active_users_count > seat_limit:
        seat_warning = (
            f"عدد المستخدمين النشطين ({active_users_count}) يتجاوز حد المقاعد الحالي ({seat_limit}). "
            "قد تحتاج إلى ترقية فئة الترخيص أو تعطيل بعض المستخدمين."
        )

    return {
        "format_version": header.get("format_version"),
        "alembic_revision": header.get("alembic_revision"),
        "schema_compatibility": compat,
        "created_at": header.get("created_at"),
        "source_tenant_id": header.get("source_tenant_id"),
        "clinic_name": header.get("clinic_name"),
        "counts": header.get("counts") or {},
        "attachments_summary": header.get("attachments_summary") or {},
        "warnings": header.get("warnings") or [],
        "active_users_count": active_users_count,
        "seat_limit": seat_limit,
        "seat_warning": seat_warning,
    }


def _swap_tenant_uploads(staged_dir: Path, target_tenant_dir: Path) -> None:
    target_parent = target_tenant_dir.parent
    target_parent.mkdir(parents=True, exist_ok=True)
    new_dir = target_parent / f"tenant_1.import_new_{uuid.uuid4().hex[:8]}"
    prev_dir = target_parent / f"tenant_1.import_prev_{uuid.uuid4().hex[:8]}"

    if staged_dir.is_dir():
        shutil.copytree(staged_dir, new_dir)
    else:
        new_dir.mkdir(parents=True, exist_ok=True)

    had_existing = target_tenant_dir.exists()
    if had_existing:
        target_tenant_dir.rename(prev_dir)
    try:
        new_dir.rename(target_tenant_dir)
    except Exception:
        if had_existing and prev_dir.exists() and not target_tenant_dir.exists():
            prev_dir.rename(target_tenant_dir)
        raise
    finally:
        shutil.rmtree(prev_dir, ignore_errors=True)
        shutil.rmtree(new_dir, ignore_errors=True)


def _prepare_rows_for_table(
    *,
    table_name: str,
    table: Any,
    raw_rows: list[dict[str, Any]],
    attachment_manifest: dict[str, Any],
    branding_manifest: dict[str, Any],
) -> list[dict[str, Any]]:
    prepared: list[dict[str, Any]] = []
    for raw in raw_rows:
        row = dict(raw)
        if table_name == "tenants":
            row["id"] = 1
            row.update(EXCLUDED_TENANT_CLEARED_FIELDS)
            if "plan" in table.c:
                row["plan"] = LocalLicensePolicy.evaluate_status().tier or "local"
            for b_field, b_info in branding_manifest.items():
                if b_field in table.c and isinstance(b_info, dict) and b_info.get("target_rel_path"):
                    row[b_field] = b_info["target_rel_path"]
        elif table_name == "users":
            if row.get("role") == "super_admin":
                continue
            row["tenant_id"] = 1
            row.update(USER_CLEARED_FIELDS)
        elif table_name == "attachments":
            row["tenant_id"] = 1
            att_entry = attachment_manifest.get(str(row.get("id")))
            if isinstance(att_entry, dict) and att_entry.get("target_rel_path"):
                row["storage_provider"] = "legacy"
                row["file_path"] = att_entry["target_rel_path"]
                row["storage_status"] = "ready"
            elif row.get("storage_provider") == "google_drive":
                row["storage_provider"] = "legacy"
                row["file_path"] = f"tenant_1/missing_{row.get('id')}_{row.get('filename') or 'file'}"
                row["storage_status"] = "failed"
            for cloud_col in (
                "storage_uuid",
                "drive_original_id",
                "drive_thumbnail_id",
                "original_size",
                "original_sha256",
                "thumbnail_sha256",
                "google_account_sub",
                "connection_generation",
            ):
                if cloud_col in row:
                    row[cloud_col] = None
        elif "tenant_id" in table.c:
            row["tenant_id"] = 1

        prepared.append(deserialize_row_for_table(table, row))
    return prepared


def _reconcile_preserved_local_admin(
    prepared_users: list[dict[str, Any]],
    local_admin: dict[str, Any],
    users_table: Any,
    warnings: list[str],
) -> tuple[list[dict[str, Any]], int, str]:
    """Preserve the acting local admin credentials while keeping imported user FKs valid."""
    local_username = str(local_admin.get("username") or "").strip()
    local_username_key = local_username.lower()
    raw_local_email = str(local_admin.get("email") or "").strip().lower()
    local_email = raw_local_email or None

    matched: dict[str, Any] | None = None
    if local_username_key:
        for row in prepared_users:
            if str(row.get("username") or "").strip().lower() == local_username_key:
                matched = row
                break
    if matched is None and local_email is not None:
        for row in prepared_users:
            if (
                row.get("role") == "admin"
                and str(row.get("email") or "").strip().lower() == local_email
            ):
                matched = row
                break

    collision_cleared = False
    for row in prepared_users:
        if row is matched:
            continue
        if local_email is not None and str(row.get("email") or "").strip().lower() == local_email:
            row["email"] = None
            collision_cleared = True
        if row.get("role") == "admin":
            row["role"] = "doctor"
            row["is_active"] = False

    if collision_cleared:
        warnings.append("preserved_admin_email_collision_cleared")

    if matched is not None:
        matched["username"] = local_username
        matched["email"] = local_email
        matched["full_name"] = local_admin.get("full_name")
        matched["hashed_password"] = local_admin.get("hashed_password")
        matched["role"] = "admin"
        matched["is_active"] = True
        matched["is_deleted"] = False
        matched["deleted_at"] = None
        matched["is_2fa_enabled"] = bool(local_admin.get("is_2fa_enabled", False))
        matched["otp_secret"] = local_admin.get("otp_secret")
        for field_name, field_val in USER_CLEARED_FIELDS.items():
            if field_name in users_table.c:
                matched[field_name] = field_val
        return prepared_users, int(matched["id"]), local_username

    used_ids = {int(r["id"]) for r in prepared_users if r.get("id") is not None}
    raw_local_id = local_admin.get("id")
    preserved_id = (
        int(raw_local_id)
        if raw_local_id is not None and int(raw_local_id) not in used_ids
        else (max(used_ids, default=0) + 1)
    )
    new_row = {col: local_admin[col] for col in users_table.c.keys() if col in local_admin}
    new_row["id"] = preserved_id
    new_row["tenant_id"] = 1
    new_row["username"] = local_username
    new_row["email"] = local_email
    new_row["role"] = "admin"
    new_row["is_active"] = True
    new_row["is_deleted"] = False
    new_row["deleted_at"] = None
    for field_name, field_val in USER_CLEARED_FIELDS.items():
        if field_name in users_table.c:
            new_row[field_name] = field_val
    prepared_users.append(deserialize_row_for_table(users_table, new_row))
    return prepared_users, preserved_id, local_username


def import_local_migration_bundle(
    bundle_bytes: bytes,
    transfer_key: str,
    *,
    db_url: str | None = None,
    upload_root: Path | None = None,
    auto_backup: bool = True,
    acting_admin_user_id: int | None = None,
    preserve_local_admin: bool = True,
) -> dict[str, Any]:
    """Atomically import a validated `.dmig` clinic bundle into this Local Edition instance."""
    resolved_url = _resolve_sync_db_url(db_url)
    uploads_base = Path(upload_root).resolve() if upload_root else get_upload_root()
    is_pg_url = resolved_url.startswith("postgresql")

    with tempfile.TemporaryDirectory(prefix="dentix_mig_import_") as tmp_str:
        staged_files_dir = Path(tmp_str) / "files"
        header, db_payload, extracted_files = unpack_migration_bundle(
            bundle_bytes,
            transfer_key,
            extract_files_dir=staged_files_dir,
        )

        tables_data: dict[str, list[dict[str, Any]]] = db_payload["tables"]
        attachment_manifest = db_payload.get("attachment_manifest") or {}
        branding_manifest = db_payload.get("branding_manifest") or {}
        warnings = list(header.get("warnings") or [])

        tenant_rows = tables_data.get("tenants") or []
        if len(tenant_rows) != 1:
            raise MigrationBundleError("ملف النقل يجب أن يحتوي على بيانات عيادة واحدة فقط")

        users_rows = [u for u in (tables_data.get("users") or []) if u.get("role") != "super_admin"]
        has_active_admin = any(
            u.get("role") == "admin" and bool(u.get("is_active", True)) and not bool(u.get("is_deleted", False))
            for u in users_rows
        )
        can_snapshot_local_admin = bool(preserve_local_admin and acting_admin_user_id is not None)
        if not has_active_admin and not can_snapshot_local_admin:
            raise MigrationBundleError("ملف النقل لا يحتوي على حساب مدير نشط للعيادة")

        compat = _check_schema(
            str(header.get("alembic_revision") or ""),
            allow_unknown=(not is_pg_url),
        )
        if is_pg_url and compat == "older":
            warnings.append("schema_older_than_local_head")

        if auto_backup and is_pg_url:
            try:
                create_local_backup(database_url=resolved_url, upload_root=uploads_base, copy_offdisk=False)
            except Exception as exc:
                warnings.append(f"pre_import_backup_skipped_{type(exc).__name__}")

        engine = create_engine(resolved_url)
        preserved_admin_id: int | None = None
        preserved_admin_username: str | None = None
        local_admin_snapshot: dict[str, Any] | None = None
        try:
            imported_counts: dict[str, int] = {}
            with engine.begin() as conn:
                if conn.dialect.name == "postgresql":
                    conn.execute(
                        text("SELECT pg_advisory_xact_lock(:ns, 1)"),
                        {"ns": GATE_NAMESPACE},
                    )

                existing_tables = set(inspect(conn).get_table_names())

                if can_snapshot_local_admin and "users" in existing_tables and "users" in Base.metadata.tables:
                    users_table = Base.metadata.tables["users"]
                    snap_row = (
                        conn.execute(
                            select(users_table).where(users_table.c.id == int(acting_admin_user_id))
                        )
                        .mappings()
                        .first()
                    )
                    if snap_row is not None:
                        local_admin_snapshot = dict(snap_row)

                if not has_active_admin and local_admin_snapshot is None:
                    raise MigrationBundleError("ملف النقل لا يحتوي على حساب مدير نشط للعيادة")

                for t_name in _TRANSIENT_CLEANUP_ORDER:
                    if t_name in existing_tables and t_name in Base.metadata.tables:
                        conn.execute(Base.metadata.tables[t_name].delete())

                for t_name in reversed(MIGRATION_TABLES):
                    if t_name in existing_tables and t_name in Base.metadata.tables:
                        conn.execute(Base.metadata.tables[t_name].delete())

                for t_name in MIGRATION_TABLES:
                    if t_name not in Base.metadata.tables or t_name not in existing_tables:
                        continue
                    sa_table = Base.metadata.tables[t_name]
                    rows = _prepare_rows_for_table(
                        table_name=t_name,
                        table=sa_table,
                        raw_rows=tables_data.get(t_name) or [],
                        attachment_manifest=attachment_manifest,
                        branding_manifest=branding_manifest,
                    )
                    if t_name == "users" and local_admin_snapshot is not None:
                        rows, preserved_admin_id, preserved_admin_username = _reconcile_preserved_local_admin(
                            rows,
                            local_admin_snapshot,
                            sa_table,
                            warnings,
                        )
                    if t_name == "users" and rows:
                        first_keys = set(rows[0].keys())
                        if all(set(r.keys()) == first_keys for r in rows):
                            conn.execute(sa_table.insert(), rows)
                        else:
                            for single_row in rows:
                                conn.execute(sa_table.insert(), single_row)
                    elif rows:
                        conn.execute(sa_table.insert(), rows)
                    imported_counts[t_name] = len(rows)

                if conn.dialect.name == "postgresql":
                    for t_name in MIGRATION_TABLES:
                        if t_name not in existing_tables or t_name not in Base.metadata.tables:
                            continue
                        sa_table = Base.metadata.tables[t_name]
                        if "id" not in sa_table.c:
                            continue
                        seq_name = conn.execute(
                            text("SELECT pg_get_serial_sequence(:tbl, 'id')"),
                            {"tbl": t_name},
                        ).scalar()
                        if seq_name:
                            stats = conn.execute(
                                text(
                                    f'SELECT COALESCE(MAX(id), 1) AS max_id, '
                                    f'COUNT(*) > 0 AS has_rows FROM "{t_name}"'
                                )
                            ).one()
                            conn.execute(
                                text("SELECT setval(:seq, :val, :is_called)"),
                                {
                                    "seq": seq_name,
                                    "val": int(stats.max_id),
                                    "is_called": bool(stats.has_rows),
                                },
                            )

                if "system_settings" in existing_tables:
                    now_ts = datetime.now(timezone.utc).replace(tzinfo=None)
                    upd = conn.execute(
                        text(
                            "UPDATE system_settings SET value = 'true', updated_at = :now "
                            "WHERE key = 'local.setup_completed'"
                        ),
                        {"now": now_ts},
                    )
                    if upd.rowcount == 0:
                        conn.execute(
                            text(
                                "INSERT INTO system_settings (key, value, description, updated_at) "
                                "VALUES ('local.setup_completed', 'true', "
                                "'First-run setup completion flag (migrated from cloud)', :now)"
                            ),
                            {"now": now_ts},
                        )

            _swap_tenant_uploads(staged_files_dir, uploads_base / "tenant_1")
        finally:
            engine.dispose()

        LocalLicensePolicy.invalidate_cache()
        clinic_name = str(tenant_rows[0].get("name") or header.get("clinic_name") or "")
        logger.info(
            "[LOCAL_MIGRATION_IMPORT] Imported clinic=%r patients=%s attachments=%s preserved_local_admin=%s",
            clinic_name,
            imported_counts.get("patients", 0),
            len(extracted_files),
            local_admin_snapshot is not None,
        )
        return {
            "clinic_name": clinic_name,
            "counts": imported_counts,
            "attachments_restored": len(extracted_files),
            "warnings": warnings[:50],
            "preserved_local_admin": local_admin_snapshot is not None,
            "preserved_admin_user_id": preserved_admin_id,
            "preserved_admin_username": preserved_admin_username,
            "relogin_required": local_admin_snapshot is None,
        }
