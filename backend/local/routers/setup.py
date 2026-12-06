"""First-run setup wizard API endpoints for Local Edition (/api/v1/local/setup)."""

from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import uuid

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend import auth, crud, models
from backend.core.response import success_response
from backend.local.licensing.policy import LocalLicensePolicy, generate_request_code, get_installation_id
from backend.local.licensing.verifier import LicenseFormatError
from backend.local.qr import make_qr_svg_data_uri
from backend.local.routers.license import _support_whatsapp_url
from backend.local.state import delete_local_setting, get_local_setting, set_local_setting
from backend.routers.auth.dependencies import get_async_db, get_current_user, validate_password
from backend.routers.auth.login import (
    _request_client_ip,
    _set_auth_cookies,
    _set_csrf_cookie,
)
from backend.services.auth_bootstrap import clinic_registration_scope
from backend.services.auth_service import AuthService

router = APIRouter(prefix="/local/setup", tags=["Local Setup"])


class SetupClinicRequest(BaseModel):
    clinic_name: str = Field(..., min_length=1, max_length=200)
    contact_phone: str = Field(..., min_length=3, max_length=60)
    owner_username: str = Field(..., min_length=2, max_length=100)
    owner_email: str | None = Field(default=None, max_length=320)
    owner_password: str = Field(..., min_length=1, max_length=128)
    owner_full_name: str | None = Field(default=None, max_length=200)


class ConfirmRecoveryRequest(BaseModel):
    confirmed: bool = False


class BackupDestinationRequest(BaseModel):
    secondary_dir: str | None = Field(default=None, max_length=500)


async def _is_setup_completed() -> bool:
    return (await get_local_setting("local.setup_completed")) == "true"


async def _require_setup_owner(
    current_user: models.User = Depends(get_current_user),
) -> models.User:
    """Require an authenticated clinic admin while setup is still incomplete."""
    if await _is_setup_completed():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="تم إكمال الإعداد الأولي مسبقاً وتم قفل معالج التثبيت.",
        )
    if current_user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="هذه الخطوة متاحة لمدير العيادة فقط.",
        )
    return current_user


async def _count_tenants_via_system_or_db(db: AsyncSession) -> int:
    async with clinic_registration_scope(db) as scope_db:
        return int(
            (await scope_db.execute(select(func.count(models.Tenant.id)))).scalar() or 0
        )


@router.get("/status")
async def get_local_setup_status(db: AsyncSession = Depends(get_async_db)):
    """Return non-sensitive first-run setup progress."""
    setup_completed = await _is_setup_completed()
    has_tenant = (await _count_tenants_via_system_or_db(db)) > 0
    lic_status = LocalLicensePolicy.evaluate_status()
    has_license = lic_status.state in {"active", "hw_mismatch_grace"}
    recovery_confirmed = bool(await get_local_setting("local.recovery_sheet_confirmed_at"))
    backup_secondary_dir = await get_local_setting("local.backup_secondary_dir")

    if setup_completed:
        current_step = 0
    elif not has_tenant:
        current_step = 1
    elif not has_license:
        current_step = 2
    elif not recovery_confirmed:
        current_step = 3
    else:
        current_step = 4

    return success_response(
        data={
            "setup_completed": setup_completed,
            "has_tenant": has_tenant,
            "has_license": has_license,
            "recovery_sheet_confirmed": recovery_confirmed,
            "backup_secondary_dir": backup_secondary_dir,
            "current_step": current_step,
        }
    )


@router.post("/clinic", status_code=status.HTTP_201_CREATED)
async def setup_create_clinic_and_owner(
    request: Request,
    payload: SetupClinicRequest,
    db: AsyncSession = Depends(get_async_db),
):
    """Step 1: Create the single local clinic tenant + owner admin account and sign in."""
    if await _is_setup_completed():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="تم إكمال الإعداد الأولي مسبقاً وتم قفل معالج التثبيت.",
        )

    clinic_name = payload.clinic_name.strip()
    contact_phone = payload.contact_phone.strip()
    clean_username = crud.normalize_username(payload.owner_username)
    clean_email = payload.owner_email.strip().lower() if payload.owner_email else None
    if clean_email == "":
        clean_email = None
    if not clinic_name or not contact_phone or not clean_username:
        raise HTTPException(status_code=400, detail="يرجى استيفاء جميع الحقول المطلوبة.")
    if clean_email and "@" not in clean_email:
        raise HTTPException(status_code=400, detail="البريد الإلكتروني غير صالح.")

    validate_password(payload.owner_password, username=clean_username)

    async with clinic_registration_scope(db) as setup_db:
        existing_tenants = int(
            (await setup_db.execute(select(func.count(models.Tenant.id)))).scalar() or 0
        )
        if existing_tenants > 0:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="تم إنشاء العيادة وحساب المدير مسبقاً.",
            )

        existing_user = (
            await setup_db.execute(
                select(models.User).where(
                    or_(
                        func.lower(models.User.username) == clean_username,
                        models.User.email == clean_email if clean_email else False,
                    )
                )
            )
        ).scalars().first()
        if existing_user is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="اسم المستخدم أو البريد الإلكتروني مستخدم مسبقاً.",
            )

        default_plan = (
            await setup_db.execute(
                select(models.SubscriptionPlan)
                .where(models.SubscriptionPlan.is_active.is_(True))
                .order_by(
                    models.SubscriptionPlan.is_default.desc(),
                    models.SubscriptionPlan.id.asc(),
                )
                .limit(1)
            )
        ).scalars().first()

        new_tenant = models.Tenant(
            name=clinic_name,
            is_active=True,
            plan_id=default_plan.id if default_plan else None,
            plan=default_plan.name if default_plan else "local",
            subscription_status="active",
            contact_phone=contact_phone,
            clinic_phone=contact_phone,
        )
        setup_db.add(new_tenant)
        await setup_db.flush()

        await crud.seed_tenant_default_procedures(setup_db, new_tenant.id)

        full_name = (payload.owner_full_name or clinic_name).strip()
        new_user = models.User(
            username=clean_username,
            email=clean_email,
            full_name=full_name,
            hashed_password=auth.get_password_hash(payload.owner_password),
            role="admin",
            tenant_id=new_tenant.id,
            is_active=True,
        )
        setup_db.add(new_user)
        await setup_db.flush()

        session_id = str(uuid.uuid4())
        access_token = auth.create_access_token(
            data={
                "sub": new_user.username,
                "role": new_user.role,
                "tenant_id": new_tenant.id,
                "sid": session_id,
            }
        )
        refresh_token = auth.create_refresh_token(
            data={"sub": new_user.username, "sid": session_id}
        )
        refresh_claims = auth.jwt.get_unverified_claims(refresh_token)
        expires_at = datetime.fromtimestamp(
            refresh_claims["exp"], tz=timezone.utc
        ).replace(tzinfo=None)

        await AuthService.create_session(
            setup_db,
            new_user.id,
            refresh_token,
            ip_address=_request_client_ip(request),
            user_agent=request.headers.get("user-agent"),
            device_info=session_id,
            commit=False,
            remember_me=True,
            expires_at=expires_at,
        )
        await setup_db.commit()
        await setup_db.refresh(new_user)

    res = JSONResponse(
        status_code=status.HTTP_201_CREATED,
        content={
            "status": "success",
            "message": "تم إنشاء العيادة وحساب المدير بنجاح",
            "data": {
                "tenant_id": new_tenant.id,
                "clinic_name": new_tenant.name,
                "access_token": access_token,
                "token_type": "bearer",
                "user": {
                    "id": str(new_user.id),
                    "name": new_user.full_name or new_user.username,
                    "username": new_user.username,
                    "email": new_user.email,
                    "role": new_user.role,
                    "tenant_id": str(new_tenant.id),
                },
            },
        },
    )
    _set_auth_cookies(res, access_token, refresh_token, remember_me=True)
    _set_csrf_cookie(res, remember_me=True)
    return res


@router.get("/activation-info")
async def setup_activation_info(
    current_user: models.User = Depends(_require_setup_owner),
):
    """Step 2: Request Code, WhatsApp link, and offline QR for the clinic owner."""
    del current_user
    code, installation_id, _hw = generate_request_code()
    wa_url = _support_whatsapp_url(code)
    license_status = LocalLicensePolicy.evaluate_status()
    return success_response(
        data={
            "request_code": code,
            "installation_id": installation_id,
            "whatsapp_url": wa_url,
            "qr_svg": make_qr_svg_data_uri(wa_url),
            "code_qr_svg": make_qr_svg_data_uri(code),
            "license_status": license_status.to_dict(),
        }
    )


@router.post("/activate")
async def setup_activate_license(
    file: UploadFile = File(...),
    current_user: models.User = Depends(_require_setup_owner),
):
    """Step 2: Upload and verify the `.dlic` license during initial setup."""
    del current_user
    raw = await file.read()
    if not raw or len(raw) > 256 * 1024:
        raise HTTPException(status_code=400, detail="حجم ملف الترخيص غير صالح")

    try:
        lic_status = LocalLicensePolicy.install_license_bytes(raw)
    except LicenseFormatError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if lic_status.state not in {"active", "hw_mismatch_grace"}:
        raise HTTPException(status_code=400, detail=lic_status.message_ar)

    return success_response(
        data=lic_status.to_dict(),
        message="تم تفعيل الترخيص بنجاح",
    )


@router.get("/recovery-sheet")
async def setup_get_recovery_sheet(
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(_require_setup_owner),
):
    """Step 3: Return Recovery Sheet payload including DENTIX_BACKUP_ENCRYPTION_KEY and offline QR."""
    clinic_name = ""
    async with clinic_registration_scope(db) as scope_db:
        tenant = (
            await scope_db.execute(
                select(models.Tenant).where(models.Tenant.id == current_user.tenant_id)
            )
        ).scalars().first()
        if tenant is not None:
            clinic_name = tenant.name

    backup_key = os.getenv("DENTIX_BACKUP_ENCRYPTION_KEY", "").strip()
    installation_id = get_installation_id()
    confirmed_at = await get_local_setting("local.recovery_sheet_confirmed_at")

    return success_response(
        data={
            "clinic_name": clinic_name,
            "installation_id": installation_id,
            "backup_encryption_key": backup_key or None,
            "configured": bool(backup_key),
            "qr_svg": make_qr_svg_data_uri(backup_key) if backup_key else None,
            "confirmed_at": confirmed_at,
        }
    )


@router.post("/confirm-recovery")
async def setup_confirm_recovery_sheet(
    payload: ConfirmRecoveryRequest,
    current_user: models.User = Depends(_require_setup_owner),
):
    """Step 3: Require explicit owner confirmation that the Recovery Sheet was saved."""
    del current_user
    if not payload.confirmed:
        raise HTTPException(
            status_code=400,
            detail="يجب تأكيد حفظ أو طباعة ورقة الاسترداد قبل المتابعة.",
        )
    now_iso = datetime.now(timezone.utc).isoformat()
    await set_local_setting(
        "local.recovery_sheet_confirmed_at",
        now_iso,
        "Timestamp when clinic owner confirmed saving the offline recovery sheet",
    )
    return success_response(
        data={"confirmed_at": now_iso},
        message="تم تأكيد حفظ ورقة الاسترداد",
    )


@router.post("/backup-destination")
async def setup_set_backup_destination(
    payload: BackupDestinationRequest,
    current_user: models.User = Depends(_require_setup_owner),
):
    """Step 4: Optionally configure an external/secondary folder for backup copies."""
    del current_user
    raw = (payload.secondary_dir or "").strip()
    if not raw:
        await delete_local_setting("local.backup_secondary_dir")
        return success_response(
            data={"secondary_dir": None},
            message="تم تخطي المجلد الإضافي للنسخ الاحتياطي",
        )

    target_dir = Path(raw).expanduser().resolve()
    probe_file = target_dir / f".dentix_write_probe_{uuid.uuid4().hex}"
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        probe_file.write_text("ok", encoding="utf-8")
        probe_file.unlink(missing_ok=True)
    except OSError as exc:
        try:
            probe_file.unlink(missing_ok=True)
        except OSError:
            pass
        raise HTTPException(
            status_code=400,
            detail=f"تعذر الكتابة في مجلد النسخ الاحتياطي المحدد: {exc}",
        ) from exc

    stored_path = str(target_dir)
    await set_local_setting(
        "local.backup_secondary_dir",
        stored_path,
        "Secondary off-disk folder/drive for local backup copies",
    )
    return success_response(
        data={"secondary_dir": stored_path},
        message="تم حفظ مجلد النسخ الاحتياطي الخارجي بنجاح",
    )


@router.post("/complete")
async def setup_complete_wizard(
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(_require_setup_owner),
):
    """Complete the initial setup wizard and permanently lock all setup write endpoints."""
    del current_user
    if (await _count_tenants_via_system_or_db(db)) < 1:
        raise HTTPException(status_code=400, detail="يرجى إنشاء بيانات العيادة والمدير أولاً.")

    lic_status = LocalLicensePolicy.evaluate_status()
    if lic_status.state not in {"active", "hw_mismatch_grace"}:
        raise HTTPException(status_code=400, detail="يرجى تثبيت ملف ترخيص صالح أولاً.")

    if not await get_local_setting("local.recovery_sheet_confirmed_at"):
        raise HTTPException(
            status_code=400,
            detail="يرجى تأكيد حفظ ورقة الاسترداد قبل إنهاء الإعداد.",
        )

    completed_at = datetime.now(timezone.utc).isoformat()
    await set_local_setting(
        "local.setup_completed_at",
        completed_at,
        "Timestamp when first-run local setup completed",
    )
    await set_local_setting(
        "local.setup_completed",
        "true",
        "Locks the first-run local setup wizard permanently",
    )
    return success_response(
        data={"setup_completed": True, "completed_at": completed_at},
        message="تم إكمال إعداد العيادة بنجاح",
    )
