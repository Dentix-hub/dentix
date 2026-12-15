"""SuperAdmin exporter for packaging one SaaS clinic + media into a `.dmig` v1 bundle."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
import os
from pathlib import Path, PurePosixPath
from typing import Any, Callable
from urllib.parse import urlparse
import uuid

import httpx
from sqlalchemy import and_, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from backend import models
from backend.core.tenancy import clear_tenant_context, set_current_tenant_id
from backend.services.file_service import ALLOWED_EXTENSIONS, get_file_path
from backend.services.local_migration_bundle import (
    DEFAULT_MAX_BUNDLE_BYTES,
    EXCLUDED_TENANT_CLEARED_FIELDS,
    MAX_SINGLE_FILE_BYTES,
    MIGRATION_TABLES,
    USER_CLEARED_FIELDS,
    MigrationBundleError,
    generate_transfer_key,
    pack_migration_bundle,
    serialize_row_value,
)

logger = logging.getLogger(__name__)

_MIME_EXT_MAP = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/bmp": ".bmp",
    "image/tiff": ".tiff",
    "application/pdf": ".pdf",
    "application/dicom": ".dcm",
    "application/msword": ".doc",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/vnd.ms-excel": ".xls",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
}


def _safe_extension(filename: str | None, content_type: str | None = None) -> str:
    ext = Path(filename or "").suffix.lower()
    if ext in ALLOWED_EXTENSIONS:
        return ext
    mime = (content_type or "").split(";")[0].strip().lower()
    return _MIME_EXT_MAP.get(mime, ".bin")


def _validate_cloudinary_url(url: str, tenant_id: int) -> None:
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname != "res.cloudinary.com":
        raise ValueError("blocked_non_cloudinary_host")
    if parsed.username or parsed.password:
        raise ValueError("blocked_url_credentials")
    if f"/tenant_{tenant_id}/" not in parsed.path:
        raise ValueError("blocked_cross_tenant_url")


def _download_cloudinary_url(url: str, tenant_id: int, max_bytes: int) -> bytes:
    _validate_cloudinary_url(url, tenant_id)
    cap = min(max_bytes, MAX_SINGLE_FILE_BYTES)
    buf = bytearray()
    with httpx.Client(follow_redirects=False, timeout=15.0) as client:
        with client.stream("GET", url) as resp:
            if resp.status_code != 200:
                raise ValueError(f"http_status_{resp.status_code}")
            for chunk in resp.iter_bytes(65536):
                if len(buf) + len(chunk) > cap:
                    raise ValueError("attachment_exceeds_size_cap")
                buf.extend(chunk)
    return bytes(buf)


def _download_local_upload(
    rel_path: str,
    tenant_id: int,
    max_bytes: int,
    *,
    upload_root: Path | None = None,
) -> bytes:
    parts = PurePosixPath(rel_path).parts
    if not parts or parts[0] != f"tenant_{tenant_id}" or ".." in parts or "\\" in rel_path or rel_path.startswith("/"):
        raise ValueError("invalid_local_upload_path")
    env_upload = os.getenv("UPLOAD_DIR", "").strip()
    base_root = upload_root or (Path(env_upload).expanduser() if env_upload else None)
    if base_root is not None:
        base_resolved = base_root.resolve()
        resolved = (base_resolved / rel_path).resolve()
        resolved.relative_to(base_resolved)
        if not resolved.is_file():
            raise FileNotFoundError("local_upload_missing")
    else:
        resolved = get_file_path(rel_path)
    size = resolved.stat().st_size
    if size > min(max_bytes, MAX_SINGLE_FILE_BYTES):
        raise ValueError("attachment_exceeds_size_cap")
    return resolved.read_bytes()


def _download_attachment_bytes(
    *,
    row: dict[str, Any],
    tenant_id: int,
    installation_id: str,
    drive_provider: Any | None,
    image_folder_id: str | None,
    cloudinary_downloader: Callable[[str, int, int], bytes],
    upload_root: Path | None,
    max_bytes: int,
) -> tuple[bytes | None, str | None]:
    provider = row.get("storage_provider") or "legacy"
    file_path = str(row.get("file_path") or "")
    cap = min(max_bytes, MAX_SINGLE_FILE_BYTES)

    try:
        if provider == "google_drive":
            if row.get("storage_status") != "ready":
                return None, "drive_image_not_ready"
            file_id = row.get("drive_original_id")
            storage_uuid = row.get("storage_uuid")
            digest = row.get("original_sha256")
            if not (drive_provider and image_folder_id and file_id and storage_uuid and digest):
                return None, "drive_provider_unavailable"
            content = drive_provider.download_image(
                file_id=file_id,
                folder_id=image_folder_id,
                tenant_id=tenant_id,
                installation_id=installation_id,
                storage_uuid=storage_uuid,
                variant="original",
                digest=digest,
                max_bytes=cap,
            )
            return content, None

        if provider == "legacy":
            if not file_path:
                return None, "missing_file_path"
            if file_path.startswith("https://"):
                _validate_cloudinary_url(file_path, tenant_id)
                return cloudinary_downloader(file_path, tenant_id, cap), None
            if file_path.startswith("http://"):
                return None, "blocked_insecure_url"
            return _download_local_upload(file_path, tenant_id, cap, upload_root=upload_root), None

        return None, f"unsupported_provider_{provider}"
    except Exception as exc:
        return None, type(exc).__name__


async def _localize_branding_fields(
    *,
    tenant_row_dict: dict[str, Any],
    tenant_id: int,
    files: dict[str, bytes],
    cloudinary_downloader: Callable[[str, int, int], bytes],
    upload_root: Path | None,
    remaining_budget: list[int],
    warnings: list[str],
) -> dict[str, dict[str, str]]:
    branding_manifest: dict[str, dict[str, str]] = {}
    for field in ("logo", "print_header_image", "print_footer_image"):
        val = tenant_row_dict.get(field)
        if not val or not isinstance(val, str):
            continue
        cleaned = val.strip()
        if not cleaned or cleaned.startswith("data:") or cleaned == "/logo.webp":
            continue
        cap = min(remaining_budget[0], MAX_SINGLE_FILE_BYTES)
        if cap <= 0:
            warnings.append(f"branding_skipped_budget_{field}")
            continue
        content: bytes | None = None
        ext = _safe_extension(urlparse(cleaned).path if cleaned.startswith("https://") else cleaned)
        try:
            if cleaned.startswith("https://"):
                _validate_cloudinary_url(cleaned, tenant_id)
                content = await asyncio.to_thread(cloudinary_downloader, cleaned, tenant_id, cap)
            elif not cleaned.startswith("http://") and not cleaned.startswith("/"):
                content = await asyncio.to_thread(
                    _download_local_upload, cleaned, tenant_id, cap, upload_root=upload_root
                )
        except Exception:
            warnings.append(f"branding_unavailable_{field}")
            continue

        if content is not None and len(content) <= remaining_budget[0]:
            bundle_name = f"files/branding_{field}_{uuid.uuid4().hex[:8]}{ext}"
            files[bundle_name] = content
            remaining_budget[0] -= len(content)
            branding_manifest[field] = {
                "bundle_path": bundle_name,
                "target_rel_path": f"tenant_1/{Path(bundle_name).name}",
            }
    return branding_manifest


async def _read_alembic_revision(db: AsyncSession) -> str:
    try:
        if db.bind is not None and db.bind.dialect.name == "sqlite":
            chk = await db.execute(
                text("SELECT name FROM sqlite_master WHERE type='table' AND name='alembic_version'")
            )
            if not chk.scalar_one_or_none():
                return "unknown"
        res = await db.execute(text("SELECT version_num FROM alembic_version LIMIT 1"))
        rev = res.scalar_one_or_none()
        if rev:
            return str(rev)
    except Exception:
        return "unknown"
    return "unknown"


async def export_tenant_for_local(
    db: AsyncSession,
    tenant_id: int,
    *,
    include_attachments: bool = True,
    drive_provider_factory: Callable[[str], Any] | None = None,
    cloudinary_downloader: Callable[[str, int, int], bytes] | None = None,
    upload_root: Path | None = None,
    max_bundle_bytes: int | None = None,
) -> tuple[bytes, str, dict[str, Any]]:
    """Export one tenant's complete business data + media into a portable `.dmig` bundle."""
    bundle_cap = max_bundle_bytes or int(
        os.getenv("LOCAL_MIGRATION_MAX_BYTES", str(DEFAULT_MAX_BUNDLE_BYTES))
    )
    downloader = cloudinary_downloader or _download_cloudinary_url

    token = set_current_tenant_id(tenant_id)
    try:
        tenant_obj = (
            await db.execute(select(models.Tenant).where(models.Tenant.id == tenant_id))
        ).scalar_one_or_none()
        if tenant_obj is None:
            raise MigrationBundleError("العيادة المطلوبة غير موجودة")

        refresh_token = tenant_obj.google_refresh_token
        image_folder_id = tenant_obj.google_image_folder_id
        alembic_revision = await _read_alembic_revision(db)

        mappers = {
            mapper.local_table.name: mapper.class_
            for mapper in models.Base.registry.mappers
        }
        raw_tables: dict[str, list[dict[str, Any]]] = {}

        for table_name in MIGRATION_TABLES:
            if table_name == "material_categories":
                continue  # Computed right after `materials` and `procedure_material_weights`

            model_cls = mappers[table_name]
            table = model_cls.__table__
            stmt = select(*table.columns)

            if table_name == "tenants":
                stmt = stmt.where(table.c.id == tenant_id)
            elif table_name == "users":
                stmt = stmt.where(table.c.tenant_id == tenant_id, table.c.role != "super_admin")
            elif table_name == "price_list_items":
                price_lists_tbl = models.PriceList.__table__
                stmt = stmt.join(
                    price_lists_tbl,
                    table.c.price_list_id == price_lists_tbl.c.id,
                ).where(price_lists_tbl.c.tenant_id == tenant_id)
            elif "tenant_id" in table.c:
                stmt = stmt.where(table.c.tenant_id == tenant_id)
            else:
                raise MigrationBundleError(f"جدول غير مدعوم للتصدير: {table_name}")

            if "id" in table.c:
                stmt = stmt.order_by(table.c.id.asc())

            rows = (await db.execute(stmt)).mappings().all()
            exported_rows: list[dict[str, Any]] = []
            for mapping in rows:
                row_dict = {col: serialize_row_value(mapping[col]) for col in table.columns.keys()}
                if table_name == "tenants":
                    if row_dict.get("id") != tenant_id:
                        raise MigrationBundleError("رصد تسرب بيانات عيادة أخرى في التصدير")
                    row_dict.update(EXCLUDED_TENANT_CLEARED_FIELDS)
                elif table_name == "users":
                    if row_dict.get("tenant_id") != tenant_id or row_dict.get("role") == "super_admin":
                        raise MigrationBundleError("رصد مستخدم غير مصرح بتصديره")
                    row_dict.update(USER_CLEARED_FIELDS)
                elif "tenant_id" in table.c and row_dict.get("tenant_id") != tenant_id:
                    raise MigrationBundleError(f"رصد صف يخص عيادة أخرى في جدول {table_name}")
                exported_rows.append(row_dict)
            raw_tables[table_name] = exported_rows

        # Export every tenant-owned category plus only the shared global
        # categories referenced by this clinic's materials or weights.
        cat_ids: set[int] = set()
        for src_table in ("materials", "procedure_material_weights"):
            for row in raw_tables.get(src_table, ()):
                cid = row.get("category_id")
                if isinstance(cid, int):
                    cat_ids.add(cid)

        mc_table = mappers["material_categories"].__table__
        category_conditions = [mc_table.c.tenant_id == tenant_id]
        if cat_ids:
            category_conditions.append(
                and_(
                    mc_table.c.tenant_id.is_(None),
                    mc_table.c.id.in_(sorted(cat_ids)),
                )
            )
        mc_rows = (
            await db.execute(
                select(*mc_table.columns)
                .where(or_(*category_conditions))
                .order_by(mc_table.c.id.asc())
            )
        ).mappings().all()
        raw_tables["material_categories"] = [
            {col: serialize_row_value(r[col]) for col in mc_table.columns.keys()}
            for r in mc_rows
        ]

        ordered_tables = {name: raw_tables[name] for name in MIGRATION_TABLES}
        counts = {name: len(rows) for name, rows in ordered_tables.items()}

        files: dict[str, bytes] = {}
        attachment_manifest: dict[str, dict[str, str]] = {}
        branding_manifest: dict[str, dict[str, str]] = {}
        warnings: list[str] = []
        att_summary = {
            "total": len(ordered_tables["attachments"]),
            "downloaded": 0,
            "missing": 0,
            "skipped": 0,
        }

        remaining_budget = [max(bundle_cap - 1024 * 1024, MAX_SINGLE_FILE_BYTES)]

        if include_attachments and ordered_tables["attachments"]:
            drive_provider = None
            has_drive = any(
                (r.get("storage_provider") == "google_drive")
                for r in ordered_tables["attachments"]
            )
            if has_drive and refresh_token:
                try:
                    if drive_provider_factory is not None:
                        drive_provider = drive_provider_factory(refresh_token)
                    else:
                        from backend.services.clinic_drive_provider import ClinicDriveProvider

                        drive_provider = ClinicDriveProvider(refresh_token)
                except Exception as exc:
                    warnings.append(f"drive_init_failed_{type(exc).__name__}")
            elif has_drive and not refresh_token:
                warnings.append("drive_not_connected")

            installation_id = os.getenv("DENTIX_INSTALLATION_ID", "").strip()
            for row in ordered_tables["attachments"]:
                att_id = row["id"]
                if remaining_budget[0] <= 0:
                    att_summary["skipped"] += 1
                    warnings.append(f"attachment_{att_id}_budget_exceeded")
                    continue

                content, reason = await asyncio.to_thread(
                    _download_attachment_bytes,
                    row=row,
                    tenant_id=tenant_id,
                    installation_id=installation_id,
                    drive_provider=drive_provider,
                    image_folder_id=image_folder_id,
                    cloudinary_downloader=downloader,
                    upload_root=upload_root,
                    max_bytes=remaining_budget[0],
                )
                if content is None:
                    att_summary["missing"] += 1
                    if reason:
                        warnings.append(f"attachment_{att_id}_{reason}")
                    continue

                ext = _safe_extension(row.get("filename"), row.get("file_type"))
                safe_target_name = f"att_{att_id}_{uuid.uuid4().hex[:8]}{ext}"
                bundle_path = f"files/{safe_target_name}"
                files[bundle_path] = content
                remaining_budget[0] -= len(content)
                att_summary["downloaded"] += 1
                attachment_manifest[str(att_id)] = {
                    "bundle_path": bundle_path,
                    "target_rel_path": f"tenant_1/{safe_target_name}",
                }
        elif not include_attachments and ordered_tables["attachments"]:
            att_summary["skipped"] = len(ordered_tables["attachments"])

        if include_attachments and ordered_tables["tenants"]:
            branding_manifest = await _localize_branding_fields(
                tenant_row_dict=ordered_tables["tenants"][0],
                tenant_id=tenant_id,
                files=files,
                cloudinary_downloader=downloader,
                upload_root=upload_root,
                remaining_budget=remaining_budget,
                warnings=warnings,
            )

        created_at = datetime.now(timezone.utc).isoformat()
        clinic_name = tenant_obj.name
        database_payload = {
            "tables": ordered_tables,
            "attachment_manifest": attachment_manifest,
            "branding_manifest": branding_manifest,
        }
        summary = {
            "source_tenant_id": tenant_id,
            "clinic_name": clinic_name,
            "alembic_revision": alembic_revision,
            "created_at": created_at,
            "counts": counts,
            "attachments_summary": att_summary,
            "warnings": warnings[:50],
        }
        transfer_key = generate_transfer_key()
        bundle_bytes = pack_migration_bundle(
            database_payload=database_payload,
            files=files,
            header_meta=summary,
            transfer_key_b64=transfer_key,
            max_bytes=bundle_cap,
        )
        logger.info(
            "[LOCAL_MIGRATION_EXPORT] tenant_id=%s patients=%s attachments_downloaded=%s missing=%s",
            tenant_id,
            counts.get("patients", 0),
            att_summary["downloaded"],
            att_summary["missing"],
        )
        return bundle_bytes, transfer_key, summary
    finally:
        clear_tenant_context(tenant_token=token)
