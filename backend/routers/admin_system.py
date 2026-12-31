from fastapi import APIRouter, Depends, HTTPException, BackgroundTasks, Query, Request, Response, Path as PathParam
from ..core.response import success_response, error_response
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import func, or_, select
from sqlalchemy.orm import joinedload
from typing import Annotated, List, Literal
from datetime import datetime, timezone
from pathlib import Path
import base64
import binascii
import hashlib
import json
import os
import re

from backend import models, schemas
from backend.core.limiter import limiter
from backend.services.integration_diagnostics import inspect_clinic
from backend.database import get_async_db
from backend.core.permissions import require_super_admin
from backend.utils.audit_logger import log_admin_action
from backend.services.backup_service import run_backup_task
from backend.services.auth_service import AuthService
from backend.routers.settings import _create_backup_oauth_state
from backend.services.secret_service import (
    GOOGLE_SUPER_ADMIN_TOKEN_KEY,
    SENSITIVE_SYSTEM_SETTING_KEYS,
    decrypt_secret,
)
from backend.services.clinical_drift_observer_service import ClinicalDriftObserverService

router = APIRouter(
    prefix="/admin",
    tags=["System Admin"],
    responses={404: {"description": "Not found"}},
)

_drive_client = None

_SENSITIVE_SETTING_KEY_MARKERS = (
    "secret",
    "token",
    "password",
    "passwd",
    "credential",
    "private",
    "api_key",
    "apikey",
    "key",
)


def _is_sensitive_setting_key(key: str) -> bool:
    lowered = key.lower()
    return key in SENSITIVE_SYSTEM_SETTING_KEYS or any(
        marker in lowered for marker in _SENSITIVE_SETTING_KEY_MARKERS
    )


def get_drive_client():
    global _drive_client
    if _drive_client is None:
        from backend.main import drive_client
        _drive_client = drive_client
    return _drive_client


_AI_READINESS_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_AI_READINESS_ALLOWED_PHI_MODES = frozenset({"deidentified", "contracted"})
_AI_READINESS_KNOWN_PHI_MODES = frozenset({"deny", "deidentified", "contracted"})
_AI_READINESS_MAX_PROFILE_BYTES = 1_000_000


def _readiness_gate(ready: bool, reason: str) -> dict:
    """Return a boolean gate plus a safe, secret-free reason code."""
    return {"ready": bool(ready), "reason": reason}


def _encryption_key_readiness_gate() -> dict:
    from cryptography.fernet import Fernet

    raw_key = os.getenv("ENCRYPTION_KEY", "").strip()
    if not raw_key:
        return _readiness_gate(False, "encryption_key_missing")
    try:
        Fernet(raw_key.encode("ascii"))
    except Exception:
        return _readiness_gate(False, "encryption_key_invalid")
    return _readiness_gate(True, "encryption_key_valid")


def _provider_key_readiness_gate() -> dict:
    raw_key = os.getenv("GROQ_API_KEY", "").strip()
    if not raw_key:
        return _readiness_gate(False, "provider_key_missing")
    if any(sep in raw_key for sep in (",", ";", "\n", "\r")) or " " in raw_key:
        return _readiness_gate(False, "provider_key_must_be_single")
    return _readiness_gate(True, "provider_key_present")


def _phi_mode_readiness_gate() -> dict:
    raw_mode = os.getenv("EXTERNAL_AI_PHI_MODE", "deny").strip().lower()
    if raw_mode not in _AI_READINESS_KNOWN_PHI_MODES:
        return _readiness_gate(False, "phi_mode_invalid")
    if raw_mode not in _AI_READINESS_ALLOWED_PHI_MODES:
        return _readiness_gate(False, "phi_mode_denied")
    return _readiness_gate(True, "phi_mode_external_ai_allowed")


def _decode_profile_b64(b64_str: str) -> tuple[bytes | None, str | None]:
    compact = "".join(b64_str.split())
    if len(compact) > (_AI_READINESS_MAX_PROFILE_BYTES * 4 // 3) + 16:
        return None, "provider_profile_too_large"
    try:
        raw_bytes = base64.b64decode(compact.encode("ascii"), validate=True)
    except (ValueError, binascii.Error, UnicodeEncodeError):
        return None, "provider_profile_invalid_b64"
    if len(raw_bytes) > _AI_READINESS_MAX_PROFILE_BYTES:
        return None, "provider_profile_too_large"
    return raw_bytes, None


def _profile_path_readiness_gate() -> dict:
    from backend.core.config import (
        get_ai_provider_profile_b64,
        get_ai_provider_profile_path,
    )

    path_str = get_ai_provider_profile_path()
    b64_str = get_ai_provider_profile_b64()
    if path_str and b64_str:
        return _readiness_gate(False, "provider_profile_ambiguous_config")
    if b64_str:
        _, err = _decode_profile_b64(b64_str)
        if err:
            return _readiness_gate(False, err)
        return _readiness_gate(True, "provider_profile_b64_configured")
    if not path_str:
        return _readiness_gate(False, "provider_profile_path_missing")
    if not Path(path_str).is_file():
        return _readiness_gate(False, "provider_profile_not_found")
    return _readiness_gate(True, "provider_profile_path_configured")


def _profile_integrity_readiness_gate() -> dict:
    from backend.ai.provider_gateway import ALLOWED_PROFILE_SCHEMAS
    from backend.core.config import (
        get_ai_provider_profile_b64,
        get_ai_provider_profile_path,
        get_ai_provider_profile_sha256,
    )

    path_str = get_ai_provider_profile_path()
    b64_str = get_ai_provider_profile_b64()
    expected_sha = (get_ai_provider_profile_sha256() or "").lower()
    if path_str and b64_str:
        return _readiness_gate(False, "provider_profile_ambiguous_config")
    if not path_str and not b64_str:
        return _readiness_gate(False, "provider_profile_path_missing")
    if not expected_sha or not _AI_READINESS_HEX64.match(expected_sha):
        return _readiness_gate(False, "provider_profile_sha256_missing_or_invalid")

    if b64_str:
        raw_bytes, err = _decode_profile_b64(b64_str)
        if err or raw_bytes is None:
            return _readiness_gate(False, err or "provider_profile_invalid_b64")
    else:
        profile_path = Path(path_str)
        if not profile_path.is_file():
            return _readiness_gate(False, "provider_profile_not_found")
        try:
            raw_bytes = profile_path.read_bytes()
        except OSError:
            return _readiness_gate(False, "provider_profile_unreadable")
        if len(raw_bytes) > _AI_READINESS_MAX_PROFILE_BYTES:
            return _readiness_gate(False, "provider_profile_too_large")
    if hashlib.sha256(raw_bytes).hexdigest().lower() != expected_sha:
        return _readiness_gate(False, "provider_profile_sha256_mismatch")

    try:
        data = json.loads(raw_bytes.decode("utf-8"))
    except Exception:
        return _readiness_gate(False, "provider_profile_invalid_json")
    if not isinstance(data, dict):
        return _readiness_gate(False, "provider_profile_invalid_structure")
    if data.get("schema") not in ALLOWED_PROFILE_SCHEMAS:
        return _readiness_gate(False, "provider_profile_invalid_schema")
    if data.get("provider") != "groq":
        return _readiness_gate(False, "provider_profile_invalid_provider")
    if data.get("tier") != "free":
        return _readiness_gate(False, "provider_profile_non_free_tier")
    if data.get("inference_apis_zdr") is not True:
        return _readiness_gate(False, "provider_profile_zdr_unverified")

    allowlist = data.get("allowlist")
    if (
        not isinstance(allowlist, list)
        or not allowlist
        or not all(isinstance(model, str) and model.strip() for model in allowlist)
    ):
        return _readiness_gate(False, "provider_profile_invalid_allowlist")

    profile_key_sha = data.get("key_sha256")
    if not isinstance(profile_key_sha, str) or not _AI_READINESS_HEX64.match(profile_key_sha.lower()):
        return _readiness_gate(False, "provider_profile_invalid_key_sha256")
    provider_key = os.getenv("GROQ_API_KEY", "").strip()
    if provider_key:
        actual_key_sha = hashlib.sha256(provider_key.encode("utf-8")).hexdigest().lower()
        if actual_key_sha != profile_key_sha.lower():
            return _readiness_gate(False, "provider_profile_key_fingerprint_mismatch")

    try:
        verified_at = datetime.fromisoformat(str(data.get("verified_at_utc", "")).replace("Z", "+00:00"))
        valid_until = datetime.fromisoformat(str(data.get("valid_until_utc", "")).replace("Z", "+00:00"))
    except ValueError:
        return _readiness_gate(False, "provider_profile_invalid_timestamp")
    if verified_at.tzinfo is None or valid_until.tzinfo is None or valid_until <= verified_at:
        return _readiness_gate(False, "provider_profile_invalid_validity_window")
    now_utc = datetime.now(timezone.utc)
    if now_utc < verified_at:
        return _readiness_gate(False, "provider_profile_not_yet_valid")
    if now_utc >= valid_until:
        return _readiness_gate(False, "provider_profile_expired")
    return _readiness_gate(True, "provider_profile_verified")


def _rollout_readiness_gate() -> dict:
    from backend.core.config import is_ai_disabled, is_ai_read_only

    if is_ai_disabled():
        return _readiness_gate(False, "ai_globally_disabled")
    if is_ai_read_only():
        return _readiness_gate(False, "ai_read_only_mode")
    return _readiness_gate(True, "ai_rollout_open")


@router.get("/users", response_model=List[schemas.UserAdminView])
async def get_global_users(
    search_query: str = None,
    role: str = None,
    skip: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    current_user: models.User = Depends(require_super_admin),
    db: AsyncSession = Depends(get_async_db),
):
    stmt = (
        select(models.User)
        .where(models.User.is_deleted == False)  # noqa: E712
        .options(joinedload(models.User.tenant))
    )
    trimmed_search = search_query.strip() if isinstance(search_query, str) else ""
    if trimmed_search:
        q_lower = trimmed_search.lower()
        stmt = stmt.join(models.Tenant, isouter=True).where(
            or_(
                func.lower(func.coalesce(models.User.username, "")).contains(
                    q_lower, autoescape=True
                ),
                func.lower(func.coalesce(models.User.email, "")).contains(
                    q_lower, autoescape=True
                ),
                func.lower(func.coalesce(models.Tenant.name, "")).contains(
                    q_lower, autoescape=True
                ),
            )
        )
    if role and role != "all":
        stmt = stmt.where(models.User.role == role)
    stmt = stmt.order_by(models.User.id.asc()).offset(skip).limit(limit)
    res = await db.execute(stmt)
    users = list(res.scalars().unique().all())
    result = []
    for u in users:
        u_schema = schemas.UserAdminView.model_validate(u)
        u_schema.tenant_name = u.tenant.name if u.tenant else "System / No Clinic"
        result.append(u_schema)
    return result


@router.post("/users/{user_id}/toggle-status")
async def toggle_user_status(
    user_id: int,
    current_user: models.User = Depends(require_super_admin),
    db: AsyncSession = Depends(get_async_db),
):
    res = await db.execute(select(models.User).where(models.User.id == user_id))
    user = res.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    if user.id == current_user.id:
        raise HTTPException(status_code=400, detail="Cannot disable your own account")
    new_status = not user.is_active

    if new_status and user.tenant_id:
        from backend.services.account_admission_service import AccountAdmissionService

        await AccountAdmissionService.admit_active_account(
            db, tenant_id=user.tenant_id, target_user_id=user.id
        )

    user.is_active = new_status
    if not new_status:
        revoked_count = await AuthService.revoke_all_user_sessions(db, user.id)
        if revoked_count > 0:
            import logging
            logging.getLogger("smart_clinic").info(
                "Admin %s revoked %s sessions for disabled user %s",
                current_user.username,
                revoked_count,
                user.username,
            )
    log_admin_action(
        db,
        current_user,
        "update",
        "user",
        user.id,
        details=f"{'Enabled' if new_status else 'Disabled'} user {user.username}",
        target_user_id=user.id,
        new_value={"is_active": new_status},
    )
    await db.commit()
    return success_response({
        "message": f"User {'enabled' if new_status else 'disabled'} successfully",
        "is_active": new_status,
    })


@router.get("/settings", response_model=List[schemas.SystemSetting])
async def get_system_settings(
    current_user: models.User = Depends(require_super_admin),
    db: AsyncSession = Depends(get_async_db),
):
    res = await db.execute(
        select(models.SystemSetting).where(
            models.SystemSetting.key.not_in(SENSITIVE_SYSTEM_SETTING_KEYS)
        )
    )
    return list(res.scalars().all())


@router.put("/settings/{key}", response_model=schemas.SystemSetting)
async def update_system_setting(
    key: str,
    setting_update: schemas.SystemSetting,
    current_user: models.User = Depends(require_super_admin),
    db: AsyncSession = Depends(get_async_db),
):
    if key in SENSITIVE_SYSTEM_SETTING_KEYS:
        raise HTTPException(
            status_code=400,
            detail="Sensitive settings must be managed through their dedicated endpoint",
        )
    res = await db.execute(select(models.SystemSetting).where(models.SystemSetting.key == key))
    setting = res.scalar_one_or_none()
    is_sensitive = _is_sensitive_setting_key(key)

    if setting is None:
        action = "create"
        old_value_payload = None
        setting = models.SystemSetting(key=key, value=setting_update.value)
        db.add(setting)
    else:
        action = "update"
        old_value_payload = (
            {"key": key, "value": "[REDACTED]"}
            if is_sensitive
            else {"key": key, "value": setting.value}
        )
        setting.value = setting_update.value

    new_value_payload = (
        {"key": key, "value": "[REDACTED]"}
        if is_sensitive
        else {"key": key, "value": setting_update.value}
    )
    log_admin_action(
        db=db,
        admin_user=current_user,
        action=action,
        entity_type="system_setting",
        details=f"{'Created' if action == 'create' else 'Updated'} system setting '{key}'",
        old_value=old_value_payload,
        new_value=new_value_payload,
    )
    await db.commit()
    await db.refresh(setting)
    return setting


@router.get("/system/backup/google-status")
async def get_google_drive_status(
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_super_admin),
):
    res_setting = await db.execute(
        select(models.SystemSetting).where(models.SystemSetting.key == GOOGLE_SUPER_ADMIN_TOKEN_KEY)
    )
    setting = res_setting.scalar_one_or_none()
    res_status = await db.execute(
        select(models.SystemSetting).where(models.SystemSetting.key == "backup_last_status")
    )
    last_status = res_status.scalar_one_or_none()
    res_message = await db.execute(
        select(models.SystemSetting).where(models.SystemSetting.key == "backup_last_message")
    )
    last_message = res_message.scalar_one_or_none()
    res_run = await db.execute(
        select(models.SystemSetting).where(models.SystemSetting.key == "backup_last_run")
    )
    last_run = res_run.scalar_one_or_none()
    return success_response({
        "connected": bool(setting and setting.value),
        "last_backup": {
            "status": last_status.value if last_status else None,
            "message": last_message.value if last_message else None,
            "date": last_run.value if last_run else None,
        },
    })


@router.get("/system/backup/google-auth")
async def get_system_google_auth_url(
    current_user: models.User = Depends(require_super_admin),
):
    state = _create_backup_oauth_state(current_user)
    auth_url = get_drive_client().get_auth_url(state=state)
    return success_response(data={"url": auth_url})


@router.post("/system/backup/google-upload", status_code=202)
async def upload_to_google_drive(
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_super_admin),
):
    res_setting = await db.execute(
        select(models.SystemSetting).where(models.SystemSetting.key == GOOGLE_SUPER_ADMIN_TOKEN_KEY)
    )
    setting = res_setting.scalar_one_or_none()
    if not setting or not setting.value:
        raise HTTPException(status_code=400, detail="Google Drive not connected. Please connect first.")
    db_url = os.getenv("DATABASE_URL")
    if not db_url:
        raise HTTPException(status_code=500, detail="DATABASE_URL configuration missing")
    background_tasks.add_task(run_backup_task, decrypt_secret(setting.value), db_url)
    return success_response({
        "success": True,
        "message": "Backup started in background.",
        "status": "processing",
    })


@router.delete("/system/backup/google-auth")
async def disconnect_google_drive(
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_super_admin),
):
    res_setting = await db.execute(
        select(models.SystemSetting).where(models.SystemSetting.key == GOOGLE_SUPER_ADMIN_TOKEN_KEY)
    )
    setting = res_setting.scalar_one_or_none()
    if setting:
        await db.delete(setting)
        await db.commit()
        return success_response(data={"success": True, "message": "Google Drive disconnected successfully"})
    return success_response(data={"success": True, "message": "Google Drive was not connected"})


@router.get("/backup")
async def download_backup(
    current_user: models.User = Depends(require_super_admin),
):
    raise HTTPException(
        status_code=410,
        detail=(
            "Cross-tenant JSON backup download over HTTP has been retired. "
            "Use the dedicated clinic backup flow (/api/v1/settings/backup/archive) "
            "or super-admin Google Drive backup (/api/v1/admin/system/backup/google-upload)."
        ),
    )


@router.get("/security/sessions")
async def get_global_sessions(
    current_user: models.User = Depends(require_super_admin),
    db: AsyncSession = Depends(get_async_db),
):
    from backend.services.security_service import SecurityService
    service = SecurityService(db)
    sessions = await service.get_active_sessions()
    return success_response(sessions)


@router.delete("/security/sessions/{session_id}")
async def terminate_session(
    session_id: int,
    current_user: models.User = Depends(require_super_admin),
    db: AsyncSession = Depends(get_async_db),
):
    from backend.services.security_service import SecurityService
    service = SecurityService(db)
    if await service.terminate_session(session_id):
        return success_response({"message": "Session terminated successfully"})
    raise HTTPException(status_code=404, detail="Session not found")


@router.get("/security/blocked-ips")
async def get_blocked_ips(
    current_user: models.User = Depends(require_super_admin),
    db: AsyncSession = Depends(get_async_db),
):
    res = await db.execute(select(models.BlockedIP))
    blocked = list(res.scalars().all())
    return success_response([
        {
            "id": b.id,
            "ip_address": b.ip_address,
            "reason": b.reason,
            "blocked_by": b.blocked_by,
            "created_at": b.created_at,
            "expires_at": b.expires_at,
        }
        for b in blocked
    ])


@router.post("/security/ip-block")
async def block_ip(
    block_data: dict,
    current_user: models.User = Depends(require_super_admin),
    db: AsyncSession = Depends(get_async_db),
):
    import ipaddress
    from backend.services.security_service import SecurityService
    ip = block_data.get("ip_address")
    reason = block_data.get("reason", "Administrative block")
    if not ip or not ip.strip():
        raise HTTPException(status_code=400, detail="IP address required")
    clean_ip = ip.strip()
    try:
        ipaddress.ip_address(clean_ip)
    except ValueError:
        raise HTTPException(status_code=400, detail="عنوان IP غير صالح (Invalid IP address)")

    await SecurityService.block_ip(db, clean_ip, reason, current_user.username)
    return success_response({"message": f"IP {clean_ip} blocked successfully"})


@router.delete("/security/ip-block/{ip_address}")
async def unblock_ip(
    ip_address: str,
    current_user: models.User = Depends(require_super_admin),
    db: AsyncSession = Depends(get_async_db),
):
    from backend.services.security_service import SecurityService
    await SecurityService.unblock_ip(db, ip_address)
    return success_response({"message": f"IP {ip_address} unblocked successfully"})


@router.get(
    "/clinical-drift/{tenant_id}",
    response_model=schemas.TenantClinicalDriftReport,
    summary="Clinical Drift and Mapping Error Observer",
)
async def get_clinical_drift(
    tenant_id: int,
    limit_patients: int = 500,
    after_patient_id: int = 0,
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_super_admin),
):
    """
    Read-only clinical drift and mapping error observer endpoint (G16-M04, G16-M05).
    Super-admin only. Zero database writes.
    """
    service = ClinicalDriftObserverService(db)
    return await service.compute_tenant_drift(
        tenant_id=tenant_id,
        limit_patients=limit_patients,
        after_patient_id=after_patient_id,
    )



@router.get("/system/ai-readiness")
async def get_ai_gateway_readiness(
    current_user: models.User = Depends(require_super_admin),
):
    """Read-only SuperAdmin AI gateway readiness diagnostic.

    Inspects configuration gates only. It never returns API keys, encryption
    keys, provider account references, or profile contents.
    """
    gates = _ai_gates()
    return success_response(data={"ready": all(gate["ready"] for gate in gates.values()), "gates": gates})


def _ai_gates():
    return {
        "encryption_key": _encryption_key_readiness_gate(),
        "provider_key": _provider_key_readiness_gate(),
        "phi_mode": _phi_mode_readiness_gate(),
        "provider_profile_path": _profile_path_readiness_gate(),
        "provider_profile_integrity": _profile_integrity_readiness_gate(),
        "rollout": _rollout_readiness_gate(),
    }


async def _diagnostics_response(response, tenant_id, actor, service=None):
    response.headers["Cache-Control"] = "private, no-store"
    data = await inspect_clinic(tenant_id, actor, _ai_gates(), service)
    if data is None:
        raise HTTPException(status_code=404, detail="Active clinic not found")
    return success_response(data=data)


@router.get("/system/diagnostics/{tenant_id}")
async def get_integration_diagnostics(
    response: Response,
    tenant_id: Annotated[int, PathParam(gt=0, le=2147483647)],
    current_user: models.User = Depends(require_super_admin),
):
    return await _diagnostics_response(response, tenant_id, current_user)


@router.post("/system/diagnostics/{tenant_id}/{service}")
@limiter.limit("6/minute")
async def test_integration_connection(
    request: Request,
    response: Response,
    tenant_id: Annotated[int, PathParam(gt=0, le=2147483647)],
    service: Literal["drive", "ai"],
    current_user: models.User = Depends(require_super_admin),
):
    return await _diagnostics_response(response, tenant_id, current_user, service)
