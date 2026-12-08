"""Local Edition endpoints for importing a `.dmig` Cloud -> Local clinic migration bundle."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import JSONResponse

from backend import auth, models
from backend.core.response import success_response
from backend.local.migration_import import (
    import_local_migration_bundle,
    preview_local_migration_bundle,
)
from backend.local.routers.backup import _require_clinic_admin
from backend.services.local_migration_bundle import MigrationBundleError

router = APIRouter(tags=["Local Migration"])


@router.post("/local/migrations/preview")
async def preview_local_migration(
    file: UploadFile = File(...),
    transfer_key: str = Form(...),
    current_user: models.User = Depends(_require_clinic_admin),
):
    """Decrypt and inspect a `.dmig` clinic migration bundle without applying writes."""
    del current_user
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="ملف النقل فارغ")

    try:
        info = await asyncio.to_thread(preview_local_migration_bundle, raw, transfer_key)
    except MigrationBundleError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return success_response(data=info)


@router.post("/local/migrations/import")
async def import_local_migration(
    file: UploadFile = File(...),
    transfer_key: str = Form(...),
    password: str = Form(...),
    confirm_text: str = Form(...),
    current_user: models.User = Depends(_require_clinic_admin),
):
    """Verify admin credentials & confirmation, atomically import `.dmig`, and clear session."""
    if not auth.verify_password(password, current_user.hashed_password):
        raise HTTPException(status_code=403, detail="كلمة مرور المدير غير صحيحة")

    if confirm_text.strip() not in {"IMPORT", "استيراد"}:
        raise HTTPException(
            status_code=400,
            detail="يرجى كتابة كلمة 'استيراد' أو 'IMPORT' للتأكيد.",
        )

    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="ملف النقل فارغ")

    try:
        result = await asyncio.to_thread(import_local_migration_bundle, raw, transfer_key)
    except MigrationBundleError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    response = JSONResponse(
        content=success_response(
            data=result,
            message="تم استيراد بيانات العيادة بنجاح. يرجى تسجيل الدخول بحساب العيادة من النسخة الأونلاين.",
        )
    )
    response.delete_cookie("access_token")
    response.delete_cookie("refresh_token")
    return response
