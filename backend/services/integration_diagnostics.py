"""Super-admin checks. Never expose provider payloads, identifiers or raw logs."""
import asyncio
import hashlib
import logging
import os
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from sqlalchemy import case, select

from backend import models
from backend.ai.config import get_fast_model
from backend.ai.provider_gateway import ProviderOutcome, ProviderRequest, get_provider_gateway
from backend.core.tenancy import clear_tenant_context, set_current_tenant_id, set_super_admin_bypass
from backend.database import AsyncSessionLocal, RlsContext
from backend.services.clinic_drive_provider import ClinicDriveProvider, DriveFailure
from backend.services.clinic_google_connection import drive_io
from backend.services.clinic_google_oauth import GoogleConnectionError, frontend_url, oauth_config
from backend.services.tenant_archive import configured_keys
from backend.services.tenant_backup_config import archive_max_bytes

logger = logging.getLogger(__name__)
_DRIVE_CODES = {
    "oauth_client", "oauth_redirect", "oauth_timeout", "encryption_key_invalid",
    "drive_reconnect", "drive_permission", "drive_not_found", "drive_transient",
    "drive_quota", "drive_bad_request", "drive_conflict", "drive_rate_limit", "drive_changed", "drive_disconnected",
    "drive_incomplete", "drive_timeout", "oauth_browser", "oauth_exchange",
    "oauth_consent", "oauth_folders", "oauth_account", "oauth_scope",
    "oauth_identity", "oauth_offline", "installation_missing", "drive_config",
}
_CAPACITY_CODES = {
    "capacity_store", "capacity_size", "capacity_minute", "capacity_day", "capacity_busy", "capacity_cooldown",
}
_AI_CODES = _CAPACITY_CODES | {
    "provider_timeout", "provider_connection_error", "provider_auth_error",
    "provider_server_error", "provider_http_error", "provider_capacity_unavailable", "provider_denied",
    "rate_limited", "ai_egress_denied", "model_not_allowlisted", "profile_scope_denied",
    "ai_response", "plan_restricted", "quota_exceeded", "permission_denied",
    "provider_key_missing", "provider_key_must_be_single", "encryption_key_invalid",
    "encryption_key_missing", "phi_mode_invalid", "phi_mode_denied", "provider_profile_expired",
    "provider_profile_key_fingerprint_mismatch", "provider_profile_sha256_mismatch",
    "provider_profile_path_missing", "provider_profile_ambiguous_config",
    "ai_globally_disabled", "ai_read_only_mode", "ai_config", "ai_uncertain",
}
_AI_REASON_ALIASES = {
    "limit_exceeded": "quota_exceeded",
    "provider_deadline_exceeded": "provider_timeout",
    "pre_send_connect_error": "provider_connection_error",
    "response_truncated": "ai_response",
    "empty_content": "ai_response",
    "invalid_json_output": "ai_response",
    "non_object_json_output": "ai_response",
    "empty_choices": "ai_response",
    "invalid_provider_output": "ai_response",
}
_ACTIONS = {"drive": "DRIVE_DIAGNOSTIC", "ai": "AI_DIAGNOSTIC", "oauth": "DRIVE_LINK_FAILED"}


@asynccontextmanager
async def clinic_session(tenant_id: int):
    # A super-admin request normally uses the system connection. Bind both
    # the ORM and PostgreSQL to exactly the selected clinic instead.
    tenant = set_current_tenant_id(tenant_id)
    admin = set_super_admin_bypass(False)
    try:
        async with AsyncSessionLocal(context=RlsContext(tenant_id=tenant_id)) as db:
            yield db
    finally:
        clear_tenant_context(tenant_token=tenant, admin_token=admin)


def _drive_failure(exc: Exception, fallback: str) -> str:
    if isinstance(exc, DriveFailure):
        code = f"drive_{exc.category}"
    elif isinstance(exc, GoogleConnectionError):
        code = exc.reason
    elif isinstance(exc, TimeoutError):
        code = "drive_timeout"
    else:
        code = None
    return code if code in _DRIVE_CODES else fallback


async def _audit(db, tenant_id, source, reason, actor=None):
    db.add(models.AuditLog(
        action=_ACTIONS[source], entity_type="integration", entity_id=tenant_id,
        tenant_id=tenant_id, performed_by_id=actor.id if actor else None,
        performed_by_username=actor.username if actor else "system", details=reason,
    ))
    await db.commit()


async def record_callback_failure(tenant_id: int | None, stage: str, exc: Exception):
    reason = _drive_failure(exc, stage)
    logger.warning("Clinic Google connection failed (%s)", reason)
    if tenant_id is None:
        return
    try:
        async with clinic_session(tenant_id) as db:
            await _audit(db, tenant_id, "oauth", reason)
    except Exception:
        # Never change the OAuth redirect or log exception context on audit failure.
        logger.warning("Could not save Google connection diagnostic")


def _gate(ok: bool, reason: str) -> dict:
    return {"ready": ok, "reason": "ok" if ok else reason}


def _drive_gates(row) -> dict:
    try:
        oauth_config()
        oauth = _gate(True, "")
    except Exception as exc:
        oauth = _gate(False, _drive_failure(exc, "drive_config"))
    try:
        frontend_url()
        frontend = _gate(True, "")
    except Exception:
        frontend = _gate(False, "oauth_frontend")
    try:
        configured_keys()
        archive_max_bytes()
        archive = _gate(True, "")
    except Exception:
        archive = _gate(False, "archive_config")
    linked = row.google_connection_status == "connected"
    complete = all((row.has_token, row.google_account_sub, row.google_root_folder_id,
                    row.google_image_folder_id, row.google_backup_folder_id))
    return {
        "oauth": oauth,
        "frontend": frontend,
        "installation": _gate(0 < len(os.getenv("DENTIX_INSTALLATION_ID", "").strip()) <= 100,
                              "installation_missing"),
        "connection": _gate(linked and complete, "drive_incomplete" if linked else
                            "drive_reconnect" if row.google_connection_status == "needs_reconnect"
                            else "drive_disconnected"),
        # Archive encryption is independent of permission to read Drive folders.
        "archive": archive,
    }


def _utc(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


async def _errors(db, tenant_id: int):
    audit, ai, system = models.AuditLog, models.AILog, models.SystemError
    events = []

    def add(source, code, when):
        allowed = _AI_CODES if source == "ai" else _DRIVE_CODES
        events.append({"service": source, "reason": code if code in allowed else f"{source}_unknown",
                       "at": _utc(when)})

    entries = await db.execute(select(audit.action, audit.details, audit.created_at).where(
        audit.tenant_id == tenant_id, audit.action.in_(_ACTIONS.values()),
        audit.entity_type == "integration", audit.details != "ok",
    ).order_by(audit.created_at.desc()).limit(8))
    for action, code, when in entries:
        add("ai" if action == _ACTIONS["ai"] else "drive", code, when)
    # Only the existing safe code and timestamp. Never read conversation text.
    failures = await db.execute(select(ai.error_type, ai.created_at).where(
        ai.tenant_id == tenant_id, ai.status.in_(("FAILURE", "BLOCKED", "UNCERTAIN")),
    ).order_by(ai.created_at.desc()).limit(8))
    for code, when in failures:
        add("ai", _AI_REASON_ALIASES.get(code, code), when)
    upload_reason = case(
        (system.message.startswith("HTTP 400 response (يرجى إعادة ربط Google Drive"), "drive_reconnect"),
        (system.message.startswith("HTTP 503 response (google_drive_storage_required)"), "drive_disconnected"),
    )
    uploads = await db.execute(select(upload_reason, system.created_at).where(
        system.tenant_id == tenant_id, system.path == "/api/v1/upload", upload_reason.is_not(None),
    ).order_by(system.created_at.desc()).limit(8))
    for code, when in uploads:
        add("drive", code, when)
    return sorted(events, key=lambda event: event["at"], reverse=True)[:8]


def _check_folders(row, token: str):
    provider = ClinicDriveProvider(token, timeout_cap=4)
    common = {
        "dentix_tenant": str(row.id),
        "dentix_installation": os.environ["DENTIX_INSTALLATION_ID"].strip(),
        "dentix_account": hashlib.sha256(row.google_account_sub.encode()).hexdigest(),
    }
    # Never call ensure_folder here. Missing folders must not be recreated.
    for kind, folder in (("root", row.google_root_folder_id), ("backups", row.google_backup_folder_id),
                         ("images", row.google_image_folder_id)):
        meta = provider.get_metadata(folder, attempts=1)
        if (meta.get("id") != folder or meta.get("trashed")
                or meta.get("mimeType") != "application/vnd.google-apps.folder"
                or meta.get("appProperties") != {**common, "dentix_kind": kind}
                or (kind != "root" and row.google_root_folder_id not in (meta.get("parents") or []))):
            raise DriveFailure("permission")


async def _test_drive(db, row):
    tenant = models.Tenant
    gates = _drive_gates(row)
    for name in ("installation", "oauth", "connection"):
        if not gates[name]["ready"]:
            return gates[name]["reason"]
    token = await db.scalar(select(tenant.google_refresh_token).where(
        tenant.id == row.id, tenant.google_connection_generation == row.google_connection_generation,
        tenant.is_active.is_(True), tenant.is_deleted.is_(False), tenant.google_connection_status == "connected",
    ))
    await db.commit()
    if not token:
        return "drive_changed"
    try:
        await asyncio.wait_for(drive_io(_check_folders, row, token), timeout=18)
    except Exception as exc:
        return _drive_failure(exc, "drive_transient")
    current = await db.scalar(select(tenant.id).where(
        tenant.id == row.id, tenant.google_connection_generation == row.google_connection_generation,
        tenant.is_active.is_(True), tenant.is_deleted.is_(False), tenant.google_connection_status == "connected",
    ))
    return "ok" if current else "drive_changed"


async def _test_ai(gates):
    for gate in gates.values():
        if not gate["ready"]:
            return gate["reason"]
    # Fixed system probe. Never forward a request body, use clinic tools, or
    # charge a patient's conversation. The gateway still enforces egress & capacity.
    request = ProviderRequest(
        model=get_fast_model(), scope="chat", timeout_seconds=18, max_tokens=256,
        messages=[{"role": "user", "content": 'Reply only with the JSON object {"status":"ok"}.'}],
    )
    try:
        result = await get_provider_gateway().execute_async(request)
    except Exception:
        return "ai_uncertain"
    if result.outcome == ProviderOutcome.SUCCEEDED and result.dispatched:
        return "ok" if result.parsed_json == {"status": "ok"} else "ai_response"
    if result.error_code in _AI_REASON_ALIASES:
        return _AI_REASON_ALIASES[result.error_code]
    if result.error_code == "provider_capacity_unavailable" and result.capacity_diagnostic in _CAPACITY_CODES:
        return result.capacity_diagnostic
    if result.error_code in _AI_CODES:
        return result.error_code
    if result.outcome == ProviderOutcome.MAYBE_DISPATCHED:
        return "ai_uncertain"
    return "ai_config" if not result.dispatched else "ai_response"


async def inspect_clinic(tenant_id, actor, ai_gates, service=None):
    tenant = models.Tenant
    async with clinic_session(tenant_id) as db:
        row = (await db.execute(select(
            tenant.id, tenant.google_connection_generation, tenant.google_connection_status,
            tenant.google_refresh_token.is_not(None).label("has_token"), tenant.google_account_sub,
            tenant.google_root_folder_id, tenant.google_image_folder_id, tenant.google_backup_folder_id,
        ).where(tenant.id == tenant_id, tenant.is_active.is_(True), tenant.is_deleted.is_(False)))).one_or_none()
        if row is None:
            return None
        if service is None:
            return {"tenant_id": tenant_id, "drive": _drive_gates(row), "ai": ai_gates,
                    "errors": await _errors(db, tenant_id)}
        if service == "drive":
            reason = await _test_drive(db, row)
        else:
            await db.commit()
            reason = await _test_ai(ai_gates)
        # The gateway may return arbitrary provider error text. Only store known codes.
        await _audit(db, tenant_id, service, reason, actor)
        return {"ok": reason == "ok", "reason": reason, "at": datetime.now(timezone.utc)}
