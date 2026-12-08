"""Local Edition endpoints for importing a `.dmig` Cloud -> Local clinic migration bundle."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import uuid

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from backend import auth, models
from backend.core.response import success_response
from backend.local.migration_import import (
    import_local_migration_bundle,
    preview_local_migration_bundle,
)
from backend.local.routers.backup import _require_clinic_admin
from backend.routers.auth.dependencies import get_async_db
from backend.routers.auth.login import (
    _request_client_ip,
    _set_auth_cookies,
    _set_csrf_cookie,
)
from backend.services.auth_service import AuthService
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
    request: Request,
    file: UploadFile = File(...),
    transfer_key: str = Form(...),
    password: str = Form(...),
    confirm_text: str = Form(...),
    preserve_local_admin: bool = Form(True),
    current_user: models.User = Depends(_require_clinic_admin),
    db: AsyncSession = Depends(get_async_db),
):
    """Verify admin credentials & confirmation, atomically import `.dmig`, and preserve/reset session."""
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

    acting_admin_id = int(current_user.id)
    await db.rollback()

    try:
        result = await asyncio.to_thread(
            import_local_migration_bundle,
            raw,
            transfer_key,
            acting_admin_user_id=acting_admin_id,
            preserve_local_admin=preserve_local_admin,
        )
    except MigrationBundleError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if result.get("preserved_local_admin") and result.get("preserved_admin_user_id") is not None:
        preserved_username = str(result["preserved_admin_username"])
        preserved_uid = int(result["preserved_admin_user_id"])
        session_id = str(uuid.uuid4())
        access_token = auth.create_access_token(
            data={
                "sub": preserved_username,
                "role": "admin",
                "tenant_id": 1,
                "sid": session_id,
            }
        )
        refresh_token = auth.create_refresh_token(
            data={"sub": preserved_username, "sid": session_id}
        )
        refresh_claims = auth.jwt.get_unverified_claims(refresh_token)
        expires_at = datetime.fromtimestamp(
            refresh_claims["exp"], tz=timezone.utc
        ).replace(tzinfo=None)

        await AuthService.create_session(
            db,
            preserved_uid,
            refresh_token,
            ip_address=_request_client_ip(request),
            user_agent=request.headers.get("user-agent"),
            device_info=session_id,
            commit=True,
            remember_me=True,
            expires_at=expires_at,
        )

        response = JSONResponse(
            content=success_response(
                data=result,
                message="تم استيراد بيانات العيادة بنجاح مع الإبقاء على حساب المدير المحلي الحالي.",
            )
        )
        _set_auth_cookies(response, access_token, refresh_token, remember_me=True)
        _set_csrf_cookie(response, remember_me=True)
        return response

    response = JSONResponse(
        content=success_response(
            data=result,
            message="تم استيراد بيانات العيادة بنجاح. يرجى تسجيل الدخول بحساب العيادة من النسخة الأونلاين.",
        )
    )
    response.delete_cookie("access_token")
    response.delete_cookie("refresh_token")
    return response
