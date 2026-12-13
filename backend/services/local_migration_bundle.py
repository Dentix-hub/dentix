"""Portable AES-256-GCM authenticated `.dmig` clinic migration bundle codec.

Used on the SaaS side to package a single tenant's business data + media files for
offline delivery, and on Local Edition to verify, decrypt, and import it into an
isolated single-tenant database (re-encrypting `EncryptedString` fields under the
target machine's local `ENCRYPTION_KEY`).
"""

from __future__ import annotations

import base64
from datetime import date, datetime, timezone
from decimal import Decimal
import hashlib
import io
import json
import os
from pathlib import Path
import re
import struct
import tarfile
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import sqlalchemy as sa

MIGRATION_BUNDLE_MAGIC = b"DENTIX-MIGRATION-V1\x00"
MIGRATION_FORMAT_VERSION = 1
MAX_HEADER_BYTES = 64 * 1024
DEFAULT_MAX_BUNDLE_BYTES = 250 * 1024 * 1024  # 250 MiB
MAX_DATABASE_JSON_BYTES = 100 * 1024 * 1024  # 100 MiB
MAX_SINGLE_FILE_BYTES = 25 * 1024 * 1024  # 25 MiB

# Exact foreign-key topological order across all 49 clinic-relevant tables.
# Transient AI, SaaS billing, audit, session, and OAuth tables are excluded.
MIGRATION_TABLES: tuple[str, ...] = (
    "tenants",
    "material_categories",
    "users",
    "insurance_providers",
    "price_lists",
    "procedures",
    "price_list_items",
    "procedure_chart_styles",
    "saved_medications",
    "workflow_templates",
    "warehouses",
    "materials",
    "batches",
    "stock_items",
    "procedure_material_weights",
    "patients",
    "attachments",
    "tooth_status",
    "appointments",
    "prescriptions",
    "treatments",
    "treatment_sessions",
    "clinical_work_items",
    "clinical_work_item_targets",
    "clinical_treatment_plans",
    "clinical_treatment_plan_phases",
    "clinical_treatment_plan_items",
    "care_sessions",
    "care_session_steps",
    "care_session_procedures",
    "care_session_drafts",
    "care_observations",
    "clinical_events",
    "clinical_event_targets",
    "clinical_attachment_links",
    "clinical_projection_coverages",
    "next_visit_requests",
    "laboratories",
    "lab_orders",
    "lab_payments",
    "material_sessions",
    "material_learning_logs",
    "stock_movements",
    "clinical_charges",
    "treatment_material_usages",
    "payments",
    "patient_account_adjustments",
    "expenses",
    "salary_payments",
)

# Cloud-only tenant subscription and Google Drive credentials cleared on export/import.
EXCLUDED_TENANT_CLEARED_FIELDS: dict[str, Any] = {
    "plan_id": None,
    "future_plan_id": None,
    "scheduled_downgrade_plan_id": None,
    "google_refresh_token": None,
    "google_account_sub": None,
    "google_account_email": None,
    "google_connection_status": "disconnected",
    "google_connection_generation": 0,
    "google_root_folder_id": None,
    "google_backup_folder_id": None,
    "google_image_folder_id": None,
    "subscription_status": "active",
    "grace_period_until": None,
    "auto_suspend_at": None,
    "payment_failed_count": 0,
    "manual_override_reason": None,
    "subscription_start_date": None,
    "subscription_end_date": None,
    "billing_day_anchor": None,
    "future_plan_start_date": None,
    "backup_frequency": "off",
    "last_backup_at": None,
}

# Ephemeral cloud authentication/session fields cleared on migrated users.
USER_CLEARED_FIELDS: dict[str, Any] = {
    "active_session_id": None,
    "fcm_token": None,
    "failed_login_attempts": 0,
    "last_failed_login": None,
    "account_locked_until": None,
    "is_2fa_enabled": False,
    "otp_secret": None,
}

_SAFE_MEMBER_RE = re.compile(r"^files/[A-Za-z0-9._-]+$")


class MigrationBundleError(ValueError):
    """Raised when a `.dmig` bundle is malformed, corrupted, or fails key authentication."""


def generate_transfer_key() -> str:
    """Generate a fresh 256-bit URL-safe Base64 transfer key for one migration bundle."""
    return base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")


def decode_transfer_key(key_b64: str) -> bytes:
    """Decode and validate a 32-byte URL-safe Base64 transfer key."""
    cleaned = (key_b64 or "").strip()
    if not cleaned:
        raise MigrationBundleError("مفتاح النقل مطلوب")
    pad = (-len(cleaned)) % 4
    try:
        raw = base64.urlsafe_b64decode(cleaned + ("=" * pad))
    except Exception as exc:
        raise MigrationBundleError("صيغة مفتاح النقل غير صالحة") from exc
    if len(raw) != 32:
        raise MigrationBundleError("مفتاح النقل غير صالح")
    return raw


def serialize_row_value(value: Any) -> Any:
    """Convert database column values to JSON-safe lossless primitives."""
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    return value


def deserialize_row_for_table(table: sa.Table, row: dict[str, Any]) -> dict[str, Any]:
    """Convert serialized JSON values back into typed SQLAlchemy column parameters."""
    prepared: dict[str, Any] = {}
    for col_name, raw_val in row.items():
        if col_name not in table.c:
            continue
        if raw_val is None:
            prepared[col_name] = None
            continue
        col_type = table.c[col_name].type
        if isinstance(col_type, sa.DateTime):
            if isinstance(raw_val, datetime):
                dt = raw_val
            else:
                dt = datetime.fromisoformat(str(raw_val).strip().replace("Z", "+00:00"))
            if getattr(col_type, "timezone", False):
                dt = (
                    dt.replace(tzinfo=timezone.utc)
                    if dt.tzinfo is None
                    else dt.astimezone(timezone.utc)
                )
            else:
                if dt.tzinfo is not None:
                    dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
            prepared[col_name] = dt
        elif isinstance(col_type, sa.Date):
            if isinstance(raw_val, date) and not isinstance(raw_val, datetime):
                prepared[col_name] = raw_val
            else:
                prepared[col_name] = date.fromisoformat(str(raw_val).strip()[:10])
        elif isinstance(col_type, sa.Numeric):
            prepared[col_name] = Decimal(str(raw_val))
        else:
            prepared[col_name] = raw_val
    return prepared


def pack_migration_bundle(
    *,
    database_payload: dict[str, Any],
    files: dict[str, bytes],
    header_meta: dict[str, Any],
    transfer_key_b64: str,
    max_bytes: int = DEFAULT_MAX_BUNDLE_BYTES,
) -> bytes:
    """Pack `database.json` + media binaries into a compressed, AES-256-GCM encrypted `.dmig` bundle."""
    key = decode_transfer_key(transfer_key_b64)
    db_bytes = json.dumps(
        database_payload,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    if len(db_bytes) > MAX_DATABASE_JSON_BYTES:
        raise MigrationBundleError("حجم بيانات العيادة يتجاوز الحد الأقصى المسموح")

    tar_buf = io.BytesIO()
    with tarfile.open(fileobj=tar_buf, mode="w:gz", compresslevel=6) as tar:
        db_info = tarfile.TarInfo(name="database.json")
        db_info.size = len(db_bytes)
        db_info.mode = 0o644
        tar.addfile(db_info, io.BytesIO(db_bytes))

        for member_name in sorted(files):
            if not _SAFE_MEMBER_RE.fullmatch(member_name):
                raise MigrationBundleError(f"اسم ملف مرفق غير صالح: {member_name}")
            content = files[member_name]
            if len(content) > MAX_SINGLE_FILE_BYTES:
                raise MigrationBundleError(f"حجم الملف {member_name} يتجاوز الحد المسموح")
            f_info = tarfile.TarInfo(name=member_name)
            f_info.size = len(content)
            f_info.mode = 0o644
            tar.addfile(f_info, io.BytesIO(content))

    archive_bytes = tar_buf.getvalue()
    header = {
        "format_version": MIGRATION_FORMAT_VERSION,
        "payload_sha256": hashlib.sha256(archive_bytes).hexdigest(),
        **header_meta,
    }
    header_bytes = json.dumps(
        header,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    if len(header_bytes) > MAX_HEADER_BYTES:
        raise MigrationBundleError("ترويسة ملف النقل أكبر من الحد المسموح")

    prefix = MIGRATION_BUNDLE_MAGIC + struct.pack(">I", len(header_bytes)) + header_bytes
    nonce = os.urandom(12)
    ciphertext = AESGCM(key).encrypt(nonce, archive_bytes, prefix)
    bundle = prefix + nonce + ciphertext
    if len(bundle) > max_bytes:
        raise MigrationBundleError("الحجم الإجمالي لملف النقل يتجاوز الحد المسموح")
    return bundle


def _read_bounded_member(tar: tarfile.TarFile, member: tarfile.TarInfo, cap: int) -> bytes:
    if not member.isfile():
        raise MigrationBundleError("يحتوي ملف النقل على عناصر غير مسموح بها")
    if ".." in Path(member.name).parts or member.name.startswith("/"):
        raise MigrationBundleError("مسار غير صالح داخل ملف النقل")
    if member.size < 0 or member.size > cap:
        raise MigrationBundleError("حجم عنصر داخل ملف النقل يتجاوز الحد المسموح")
    stream = tar.extractfile(member)
    if stream is None:
        raise MigrationBundleError("تعذر قراءة محتوى عنصر داخل ملف النقل")
    with stream:
        data = stream.read(cap + 1)
    if len(data) > cap:
        raise MigrationBundleError("حجم عنصر داخل ملف النقل يتجاوز الحد المسموح")
    return data


def unpack_migration_bundle(
    raw_bundle: bytes,
    transfer_key_b64: str,
    *,
    extract_files_dir: Path | None = None,
    max_bytes: int = DEFAULT_MAX_BUNDLE_BYTES,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Path]]:
    """Authenticate, decrypt, and safely extract a `.dmig` migration bundle."""
    if not raw_bundle or len(raw_bundle) > max_bytes:
        raise MigrationBundleError("حجم ملف النقل فارغ أو يتجاوز الحد المسموح")

    key = decode_transfer_key(transfer_key_b64)
    magic_len = len(MIGRATION_BUNDLE_MAGIC)
    if len(raw_bundle) < magic_len + 4 + 12 + 16:
        raise MigrationBundleError("ملف النقل غير مكتمل أو تالف")
    if not raw_bundle.startswith(MIGRATION_BUNDLE_MAGIC):
        raise MigrationBundleError("تنسيق الملف غير مدعوم — يرجى اختيار ملف .dmig صحيح")

    header_len = struct.unpack(">I", raw_bundle[magic_len : magic_len + 4])[0]
    if header_len == 0 or header_len > MAX_HEADER_BYTES:
        raise MigrationBundleError("ترويسة ملف النقل غير صالحة")
    header_end = magic_len + 4 + header_len
    if len(raw_bundle) < header_end + 12 + 16:
        raise MigrationBundleError("ملف النقل مبتور أو غير مكتمل")

    prefix = raw_bundle[:header_end]
    header_raw = raw_bundle[magic_len + 4 : header_end]
    try:
        header = json.loads(header_raw.decode("utf-8"))
    except Exception as exc:
        raise MigrationBundleError("تعذر قراءة بيانات ترويسة ملف النقل") from exc

    if not isinstance(header, dict) or header.get("format_version") != MIGRATION_FORMAT_VERSION:
        raise MigrationBundleError("إصدار ملف النقل غير مدعوم")

    nonce = raw_bundle[header_end : header_end + 12]
    ciphertext = raw_bundle[header_end + 12 :]
    try:
        archive_bytes = AESGCM(key).decrypt(nonce, ciphertext, prefix)
    except InvalidTag as exc:
        raise MigrationBundleError(
            "مفتاح النقل غير صحيح أو تم التلاعب بملف النقل"
        ) from exc

    expected_sha = header.get("payload_sha256")
    if not expected_sha or hashlib.sha256(archive_bytes).hexdigest() != expected_sha:
        raise MigrationBundleError("فشل التحقق من بصمة ملف النقل")

    if extract_files_dir is not None:
        extract_files_dir.mkdir(parents=True, exist_ok=True)

    database_payload: dict[str, Any] | None = None
    extracted_paths: dict[str, Path] = {}
    total_extracted = 0

    try:
        with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as tar:
            for member in tar.getmembers():
                if member.name == "database.json":
                    raw_db = _read_bounded_member(tar, member, MAX_DATABASE_JSON_BYTES)
                    total_extracted += len(raw_db)
                    if total_extracted > max_bytes:
                        raise MigrationBundleError("حجم البيانات المستخرجة يتجاوز الحد المسموح")
                    parsed_db = json.loads(raw_db.decode("utf-8"))
                    if not isinstance(parsed_db, dict) or not isinstance(parsed_db.get("tables"), dict):
                        raise MigrationBundleError("بنية قاعدة البيانات داخل ملف النقل غير صالحة")
                    database_payload = parsed_db
                elif _SAFE_MEMBER_RE.fullmatch(member.name):
                    content = _read_bounded_member(tar, member, MAX_SINGLE_FILE_BYTES)
                    total_extracted += len(content)
                    if total_extracted > max_bytes:
                        raise MigrationBundleError("حجم الملفات المستخرجة يتجاوز الحد المسموح")
                    if extract_files_dir is not None:
                        dest = (extract_files_dir / Path(member.name).name).resolve()
                        dest.relative_to(extract_files_dir.resolve())
                        dest.write_bytes(content)
                        extracted_paths[member.name] = dest
                else:
                    raise MigrationBundleError("يحتوي ملف النقل على ملفات غير مصرح بها")
    except MigrationBundleError:
        raise
    except Exception as exc:
        raise MigrationBundleError("فشل فك ضغط ملف النقل (.dmig)") from exc

    if database_payload is None:
        raise MigrationBundleError("ملف النقل لا يحتوي على قاعدة البيانات")

    return header, database_payload, extracted_paths
