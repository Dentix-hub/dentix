"""Local Edition backup, staged restore, and support bundle endpoints."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import tempfile
import uuid

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend import auth, models
from backend.core.permissions import Permission, require_permission
from backend.core.response import success_response
from backend.local.backup import (
    BackupRestoreError,
    NewerSchemaRestoreError,
    create_local_backup,
    get_backup_output_dir,
    get_offdisk_backup_status,
    get_rollback_dir,
    list_local_backups,
    stage_restore,
    verify_bundle,
)
from backend.local.licensing.policy import get_installation_id
from backend.local.qr import make_qr_svg_data_uri
from backend.local.state import (
    delete_local_setting,
    get_local_setting,
    get_local_setting_sync,
    set_local_setting,
)
from backend.local.support_bundle import create_support_bundle_bytes
from backend.routers.auth.dependencies import get_async_db
from backend.services.auth_bootstrap import clinic_registration_scope

router = APIRouter(tags=["Local Backups & Support"])

_SAFE_DBAK_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+\.dbak$")
_TIME_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


class LocalBackupSettingsRequest(BaseModel):
    secondary_dir: str | None = Field(default=None, max_length=500)
    schedule_time: str | None = Field(default=None, max_length=10)


def _require_clinic_admin(
    current_user: models.User = Depends(require_permission(Permission.SYSTEM_CONFIG)),
) -> models.User:
    if current_user.role != "admin":
        raise HTTPException(
            status_code=403,
            detail="إدارة النسخ الاحتياطي المحلي متاحة لمدير العيادة فقط.",
        )
    return current_user


@router.get("/local/backups/status")
async def get_local_backups_status(
    current_user: models.User = Depends(_require_clinic_admin),
):
    del current_user
    offdisk = get_offdisk_backup_status()
    schedule_time = get_local_setting_sync("local.backup_schedule_time", "02:00")
    pending_path = get_rollback_dir() / "pending_restore.json"
    return success_response(
        data={
            "backups": list_local_backups(),
            "output_dir": str(get_backup_output_dir()),
            "schedule_time": schedule_time,
            "offdisk": offdisk,
            "pending_restore": pending_path.is_file(),
        }
    )


@router.post("/local/backups/run")
async def run_local_backup_now(
    current_user: models.User = Depends(_require_clinic_admin),
):
    del current_user
    try:
        created = await asyncio.to_thread(create_local_backup)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"فشل إنشاء النسخة الاحتياطية: {exc}") from exc

    return success_response(
        data={
            "filename": created.name,
            "size_bytes": created.stat().st_size,
            "offdisk": get_offdisk_backup_status(),
        },
        message="تم إنشاء النسخة الاحتياطية المشفرة بنجاح",
    )


@router.put("/local/backups/settings")
async def update_local_backup_settings(
    payload: LocalBackupSettingsRequest,
    current_user: models.User = Depends(_require_clinic_admin),
):
    del current_user
    if payload.secondary_dir is not None:
        raw = payload.secondary_dir.strip()
        if not raw:
            await delete_local_setting("local.backup_secondary_dir")
        else:
            target = Path(raw).expanduser().resolve()
            probe = target / f".dentix_probe_{uuid.uuid4().hex}"
            try:
                target.mkdir(parents=True, exist_ok=True)
                probe.write_text("ok", encoding="utf-8")
                probe.unlink(missing_ok=True)
            except OSError as exc:
                probe.unlink(missing_ok=True)
                raise HTTPException(
                    status_code=400,
                    detail=f"تعذر الكتابة في مجلد النسخ الاحتياطي الإضافي: {exc}",
                ) from exc
            await set_local_setting(
                "local.backup_secondary_dir",
                str(target),
                "Secondary off-disk folder for local backups",
            )

    if payload.schedule_time is not None:
        clean_time = payload.schedule_time.strip()
        if not _TIME_HHMM_RE.match(clean_time):
            raise HTTPException(
                status_code=400,
                detail="صيغة وقت النسخ التلقائي غير صالحة (المطلوب HH:MM مثل 02:00).",
            )
        await set_local_setting(
            "local.backup_schedule_time",
            clean_time,
            "Daily local backup target HH:MM",
        )

    return success_response(
        data={
            "schedule_time": get_local_setting_sync("local.backup_schedule_time", "02:00"),
            "offdisk": get_offdisk_backup_status(),
        },
        message="تم حفظ إعدادات النسخ الاحتياطي",
    )


@router.get("/local/backups/download/{filename}")
async def download_local_backup(
    filename: str,
    current_user: models.User = Depends(_require_clinic_admin),
):
    del current_user
    if not _SAFE_DBAK_NAME_RE.match(filename):
        raise HTTPException(status_code=400, detail="اسم ملف غير صالح")
    root = get_backup_output_dir().resolve()
    target = (root / filename).resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="مسار غير صالح") from exc
    if not target.is_file():
        raise HTTPException(status_code=404, detail="ملف النسخة الاحتياطية غير موجود")
    return FileResponse(
        path=target,
        media_type="application/octet-stream",
        filename=target.name,
    )


@router.post("/local/backups/restore/preview")
async def preview_local_restore(
    file: UploadFile = File(...),
    recovery_key: str | None = Form(None),
    current_user: models.User = Depends(_require_clinic_admin),
):
    del current_user
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="ملف النسخة الاحتياطية فارغ")

    with tempfile.TemporaryDirectory(prefix="dentix_preview_") as tmp_str:
        tmp_bundle = Path(tmp_str) / "preview.dbak"
        tmp_bundle.write_bytes(raw)
        try:
            verified = await asyncio.to_thread(
                verify_bundle,
                tmp_bundle,
                recovery_key_b64=recovery_key,
            )
        except NewerSchemaRestoreError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except BackupRestoreError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    return success_response(
        data={
            "format_version": verified.format_version,
            "app_version": verified.app_version,
            "alembic_revision": verified.alembic_revision,
            "created_at": verified.created_at,
            "schema_compatibility": verified.schema_compatibility,
            "installation_id": verified.installation_id,
        }
    )


@router.post("/local/backups/restore/stage")
async def stage_local_restore(
    file: UploadFile = File(...),
    password: str = Form(...),
    confirm_text: str = Form(...),
    recovery_key: str | None = Form(None),
    current_user: models.User = Depends(_require_clinic_admin),
):
    if not auth.verify_password(password, current_user.hashed_password):
        raise HTTPException(status_code=403, detail="كلمة مرور المدير غير صحيحة")

    if confirm_text.strip() not in {"RESTORE", "استعادة"}:
        raise HTTPException(
            status_code=400,
            detail="يرجى كتابة كلمة 'استعادة' أو 'RESTORE' للتأكيد.",
        )

    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="ملف النسخة الاحتياطية فارغ")

    with tempfile.TemporaryDirectory(prefix="dentix_stage_") as tmp_str:
        tmp_bundle = Path(tmp_str) / "restore.dbak"
        tmp_bundle.write_bytes(raw)
        try:
            marker = await asyncio.to_thread(
                stage_restore,
                tmp_bundle,
                recovery_key_b64=recovery_key,
            )
        except NewerSchemaRestoreError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except BackupRestoreError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    return success_response(
        data={
            "staged": True,
            "restart_required": True,
            "staged_at": marker["staged_at"],
            "schema_compatibility": marker["schema_compatibility"],
            "alembic_revision": marker["manifest"]["alembic_revision"],
        },
        message=(
            "تم فحص النسخة الاحتياطية وتجهيزها للاستعادة. "
            "يرجى إعادة تشغيل خدمة DENTIX (من اختصار Restart DENTIX) لتطبيق الاستعادة بأمان."
        ),
    )


@router.get("/local/support/bundle")
async def download_support_bundle(
    current_user: models.User = Depends(_require_clinic_admin),
):
    del current_user
    zip_bytes = await asyncio.to_thread(create_support_bundle_bytes)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%SZ")
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="dentix-support-{ts}.zip"'
        },
    )


async def build_recovery_sheet_data(
    db: AsyncSession,
    tenant_id: int | None,
    *,
    include_confirmed_at: bool = False,
) -> dict:
    """Build non-secret-rotatable offline Recovery Sheet metadata for clinic admins."""
    clinic_name = ""
    if tenant_id is not None:
        async with clinic_registration_scope(db) as scope_db:
            tenant = (
                await scope_db.execute(
                    select(models.Tenant).where(models.Tenant.id == tenant_id)
                )
            ).scalars().first()
            if tenant is not None:
                clinic_name = tenant.name

    backup_key = os.getenv("DENTIX_BACKUP_ENCRYPTION_KEY", "").strip()
    data = {
        "clinic_name": clinic_name,
        "installation_id": get_installation_id(),
        "backup_encryption_key": backup_key or None,
        "configured": bool(backup_key),
        "qr_svg": make_qr_svg_data_uri(backup_key) if backup_key else None,
    }
    if include_confirmed_at:
        data["confirmed_at"] = await get_local_setting("local.recovery_sheet_confirmed_at")
    return data


@router.get("/local/backups/recovery-sheet")
async def get_local_backup_recovery_sheet(
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(_require_clinic_admin),
):
    """Return offline Recovery Sheet key and QR anytime for the clinic admin."""
    data = await build_recovery_sheet_data(db, current_user.tenant_id)
    return success_response(data=data)
