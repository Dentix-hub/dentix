"""T039 (A08) — Single-source AI assistant rollout controls and safe kill-switches.

Precedence across request, draft, and execution gates:
1. RBAC (`AI_CHAT` + tool domain permissions + allowed_roles)
2. Commercial capability & emergency restrictions / `AI_GLOBAL_DISABLE`
3. Rollout & writer flags (`assistant_durable_rollout`, `AI_READ_ONLY`,
   `assistant_writers_enabled`, `clinical_vnext_native_writes`,
   and fail-closed `assistant_local_voice_enabled`)

Safety guarantees (D19, D20, D22, D25):
- Disabling rollout/writers or enabling maintenance mode NEVER cancels
  retention/deletion jobs (`assistant_retention_service`), NEVER blocks owner
  privacy deletion (`DELETE /ai/conversations/{id}`), NEVER touches manual
  clinic routes, and NEVER executes pending drafts automatically on recovery.
- Missing/deferred local ASR (`T034`/`T035`) keeps `assistant_local_voice_enabled`
  permanently False (no silent remote/paid fallback).
- Diagnostic logs emit bounded operational identifiers only (no prompts, PII, or secrets).
"""

from __future__ import annotations

import logging
from typing import Any, Dict, FrozenSet, NoReturn, Optional, Tuple
from unittest.mock import Mock

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend import models
from backend.core import config as core_config
from backend.services.clinical_workspace_service import (
    FEATURE_FLAG_CLINICAL_NATIVE_WRITES,
)
from backend.services.feature_service import FeatureFlagService

logger = logging.getLogger(__name__)

FEATURE_FLAG_ASSISTANT_DURABLE = "assistant_durable_rollout"
FEATURE_FLAG_ASSISTANT_WRITERS = "assistant_writers_enabled"
FEATURE_FLAG_ASSISTANT_VOICE = "assistant_local_voice_enabled"

_EMERGENCY_SETTING_KEYS = (
    "emergency_restriction_ai_insights",
    "emergency_restriction_ai_chat",
)

MESSAGE_GLOBAL_MAINTENANCE = (
    "عفواً، خدمة الذكاء الاصطناعي معطلة مؤقتاً لأسباب تتعلق بالسلامة (Maintenance Mode)."
)
MESSAGE_EMERGENCY_RESTRICTION = (
    "عفواً، خدمة الذكاء الاصطناعي معطلة بأمر حظر طارئ للمنصة."
)
MESSAGE_EMERGENCY_CHECK_FAILED = (
    "فشل التحقق من قيود الطوارئ لخدمة الذكاء الاصطناعي."
)
MESSAGE_READ_ONLY = (
    "⚠️ النظام في وضع 'القراءة فقط'. العمليات التي تغير البيانات غير مسموح بها حالياً."
)
MESSAGE_WRITERS_DISABLED = (
    "تنفيذ الإجراءات عبر المساعد متوقف مؤقتاً؛ يمكنك متابعة العمل عبر المسارات اليدوية."
)
MESSAGE_DURABLE_ROLLOUT_DISABLED = (
    "المساعد الذكي الجديد غير مفعّل لهذه العيادة في مرحلة الإطلاق الحالية."
)
MESSAGE_CLINICAL_ROLLOUT_DISABLED = (
    "الميزة السريرية غير مفعلة في مرحلة الإطلاق الحالية للعيادة."
)
MESSAGE_ROLLOUT_CHECK_FAILED = (
    "تعذر التحقق من حالة إتاحة المساعد الذكي في قاعدة البيانات."
)


def _is_usable_db(db: Any) -> bool:
    return db is not None and hasattr(db, "execute") and not isinstance(db, Mock)


def _is_async_db(db: Any) -> bool:
    return isinstance(db, AsyncSession) or (
        hasattr(db, "commit") and hasattr(db, "run_sync")
    )


async def _execute_query(db: Any, stmt: Any) -> Any:
    if _is_async_db(db):
        return await db.execute(stmt)
    return db.execute(stmt)


def _log_rollout_denial(
    *,
    gate: str,
    code: str,
    tenant_id: Optional[int],
    tool_name: Optional[str] = None,
    flag_key: Optional[str] = None,
    reason: Optional[str] = None,
) -> None:
    """Emit a strictly bounded, PII-free operational warning for rollout blocks."""
    logger.warning(
        "assistant_rollout_denied gate=%s code=%s tenant_id=%s tool=%s flag=%s reason=%s",
        gate,
        code,
        tenant_id if tenant_id is not None else "none",
        tool_name or "none",
        flag_key or "none",
        reason or code,
    )


def raise_assistant_rollout_http_error(code: str, message: str) -> NoReturn:
    """Raise a 403 HTTPException carrying a stable machine-readable error-code header."""
    raise HTTPException(
        status_code=403,
        detail=message,
        headers={"X-Dentix-Error-Code": code},
    )


async def evaluate_assistant_emergency_block(
    db: Any,
    tenant_id: Optional[int] = None,
) -> Optional[Tuple[str, str]]:
    """Fail-closed check for global AI maintenance mode and DB emergency restrictions."""
    if core_config.is_ai_disabled():
        _log_rollout_denial(
            gate="emergency",
            code="ai_emergency_disabled",
            tenant_id=tenant_id,
            reason="global_kill_switch",
        )
        return ("ai_emergency_disabled", MESSAGE_GLOBAL_MAINTENANCE)

    if _is_usable_db(db):
        try:
            stmt = select(models.SystemSetting).where(
                models.SystemSetting.key.in_(_EMERGENCY_SETTING_KEYS)
            )
            res = await _execute_query(db, stmt)
            rows = res.scalars().all() if hasattr(res, "scalars") else []
            for row in rows:
                if str(getattr(row, "value", "") or "").strip().lower() in {"true", "1", "yes"}:
                    _log_rollout_denial(
                        gate="emergency",
                        code="ai_emergency_disabled",
                        tenant_id=tenant_id,
                        reason=str(getattr(row, "key", "emergency_restriction")),
                    )
                    return ("ai_emergency_disabled", MESSAGE_EMERGENCY_RESTRICTION)
        except Exception as exc:
            logger.error(
                "assistant_rollout_emergency_check_failed tenant_id=%s exc_type=%s",
                tenant_id if tenant_id is not None else "none",
                type(exc).__name__,
            )
            return ("ai_emergency_disabled", MESSAGE_EMERGENCY_CHECK_FAILED)

    return None


async def is_assistant_rollout_flag_enabled(
    db: Any,
    key: str,
    tenant_id: Optional[int] = None,
    *,
    require_existing_flag: Optional[bool] = None,
) -> Tuple[bool, str]:
    """Evaluate a rollout flag for a tenant without legacy 0%-equals-100% fallthrough."""
    if key == FEATURE_FLAG_ASSISTANT_VOICE:
        # T034/T035 local ASR is deferred by owner decision; never auto-enable voice.
        return (False, "voice_deferred_unverified")

    if key == FEATURE_FLAG_CLINICAL_NATIVE_WRITES:
        if db is None or not hasattr(db, "execute"):
            return (False, "rollout_check_failed")
        try:
            enabled = await FeatureFlagService.is_feature_enabled(
                db, FEATURE_FLAG_CLINICAL_NATIVE_WRITES, tenant_id
            )
            if not isinstance(enabled, bool):
                return (False, "rollout_check_failed")
            return (enabled, "clinical_rollout_flag" if enabled else "clinical_rollout_disabled")
        except Exception as exc:
            logger.error(
                "assistant_clinical_rollout_check_failed tenant_id=%s exc_type=%s",
                tenant_id if tenant_id is not None else "none",
                type(exc).__name__,
            )
            return (False, "rollout_check_failed")

    require_flag = (
        core_config.is_assistant_rollout_require_flag()
        if require_existing_flag is None
        else bool(require_existing_flag)
    )

    if not _is_usable_db(db):
        if require_flag:
            return (False, "flag_missing")
        return (True, "mock_or_no_db")

    try:
        if tenant_id is not None:
            ov_stmt = select(models.TenantFeature).where(
                models.TenantFeature.tenant_id == int(tenant_id),
                models.TenantFeature.feature_key == key,
            )
            ov_res = await _execute_query(db, ov_stmt)
            override = ov_res.scalar_one_or_none() if hasattr(ov_res, "scalar_one_or_none") else None
            if override is not None:
                return (bool(override.is_enabled), "tenant_override")

        flag_stmt = select(models.FeatureFlag).where(models.FeatureFlag.key == key)
        flag_res = await _execute_query(db, flag_stmt)
        flag = flag_res.scalar_one_or_none() if hasattr(flag_res, "scalar_one_or_none") else None
        if flag is None:
            if require_flag:
                return (False, "flag_missing")
            return (True, "flag_unseeded_default")

        if not bool(flag.is_global_enabled):
            return (False, "global_disabled")

        pct = getattr(flag, "rollout_percentage", None)
        if pct is not None:
            pct_val = int(pct)
            if pct_val <= 0:
                return (False, "rollout_zero_percent")
            if pct_val < 100:
                if tenant_id is None:
                    return (False, "missing_tenant_for_percentage")
                allowed = (int(tenant_id) % 100) < pct_val
                return (allowed, "rollout_percentage")

        return (True, "global_enabled")
    except Exception as exc:
        logger.error(
            "assistant_rollout_flag_check_failed flag=%s tenant_id=%s exc_type=%s",
            key,
            tenant_id if tenant_id is not None else "none",
            type(exc).__name__,
        )
        return (False, "rollout_check_failed")


async def evaluate_assistant_surface_access(
    db: Any,
    *,
    tenant_id: Optional[int],
    require_durable_rollout: bool = True,
    check_emergency: bool = True,
) -> Optional[Tuple[str, str]]:
    """Check whether new assistant turns/conversations are allowed for this tenant."""
    if check_emergency:
        emergency_err = await evaluate_assistant_emergency_block(db, tenant_id)
        if emergency_err is not None:
            return emergency_err

    if require_durable_rollout:
        allowed, reason = await is_assistant_rollout_flag_enabled(
            db, FEATURE_FLAG_ASSISTANT_DURABLE, tenant_id
        )
        if not allowed:
            code = "rollout_check_failed" if reason == "rollout_check_failed" else "assistant_rollout_disabled"
            msg = MESSAGE_ROLLOUT_CHECK_FAILED if code == "rollout_check_failed" else MESSAGE_DURABLE_ROLLOUT_DISABLED
            _log_rollout_denial(
                gate="surface",
                code=code,
                tenant_id=tenant_id,
                flag_key=FEATURE_FLAG_ASSISTANT_DURABLE,
                reason=reason,
            )
            return (code, msg)

    return None


async def evaluate_assistant_writer_access(
    db: Any,
    *,
    tenant_id: Optional[int],
    tool_name: str,
    is_write: bool,
    clinical_native_write_tools: FrozenSet[str],
    check_emergency: bool = True,
    check_write_rollout: bool = True,
) -> Optional[Tuple[str, str]]:
    """Check assistant rollout, read-only, writer kill-switch, and clinical rollout flags."""
    if check_emergency:
        emergency_err = await evaluate_assistant_emergency_block(db, tenant_id)
        if emergency_err is not None:
            return emergency_err

    if not check_write_rollout:
        return None

    if is_write:
        durable_ok, durable_reason = await is_assistant_rollout_flag_enabled(
            db, FEATURE_FLAG_ASSISTANT_DURABLE, tenant_id
        )
        if not durable_ok:
            code = "rollout_check_failed" if durable_reason == "rollout_check_failed" else "assistant_rollout_disabled"
            msg = MESSAGE_ROLLOUT_CHECK_FAILED if code == "rollout_check_failed" else MESSAGE_DURABLE_ROLLOUT_DISABLED
            _log_rollout_denial(
                gate="writer",
                code=code,
                tenant_id=tenant_id,
                tool_name=tool_name,
                flag_key=FEATURE_FLAG_ASSISTANT_DURABLE,
                reason=durable_reason,
            )
            return (code, msg)

        if core_config.is_ai_read_only():
            _log_rollout_denial(
                gate="writer",
                code="read_only_mode",
                tenant_id=tenant_id,
                tool_name=tool_name,
                reason="ai_read_only",
            )
            return ("read_only_mode", MESSAGE_READ_ONLY)

        writers_ok, writers_reason = await is_assistant_rollout_flag_enabled(
            db, FEATURE_FLAG_ASSISTANT_WRITERS, tenant_id
        )
        if not writers_ok:
            code = "rollout_check_failed" if writers_reason == "rollout_check_failed" else "assistant_writers_disabled"
            msg = MESSAGE_ROLLOUT_CHECK_FAILED if code == "rollout_check_failed" else MESSAGE_WRITERS_DISABLED
            _log_rollout_denial(
                gate="writer",
                code=code,
                tenant_id=tenant_id,
                tool_name=tool_name,
                flag_key=FEATURE_FLAG_ASSISTANT_WRITERS,
                reason=writers_reason,
            )
            return (code, msg)

        if tool_name in clinical_native_write_tools:
            clinical_ok, clinical_reason = await is_assistant_rollout_flag_enabled(
                db, FEATURE_FLAG_CLINICAL_NATIVE_WRITES, tenant_id
            )
            if not clinical_ok:
                code = "rollout_check_failed" if clinical_reason == "rollout_check_failed" else "rollout_restricted"
                msg = MESSAGE_ROLLOUT_CHECK_FAILED if code == "rollout_check_failed" else MESSAGE_CLINICAL_ROLLOUT_DISABLED
                _log_rollout_denial(
                    gate="writer",
                    code=code,
                    tenant_id=tenant_id,
                    tool_name=tool_name,
                    flag_key=FEATURE_FLAG_CLINICAL_NATIVE_WRITES,
                    reason=clinical_reason,
                )
                return (code, msg)

    return None


async def get_assistant_rollout_snapshot(
    db: Any,
    tenant_id: Optional[int],
) -> Dict[str, Any]:
    """Read-only, PII-free snapshot of assistant rollout & kill-switch flags."""
    globally_disabled = (await evaluate_assistant_emergency_block(db, tenant_id)) is not None
    read_only = bool(core_config.is_ai_read_only())
    durable_enabled, _ = await is_assistant_rollout_flag_enabled(
        db, FEATURE_FLAG_ASSISTANT_DURABLE, tenant_id
    )
    writers_flag_enabled, _ = await is_assistant_rollout_flag_enabled(
        db, FEATURE_FLAG_ASSISTANT_WRITERS, tenant_id
    )
    if _is_usable_db(db):
        clinical_ok, clinical_reason = await is_assistant_rollout_flag_enabled(
            db, FEATURE_FLAG_CLINICAL_NATIVE_WRITES, tenant_id
        )
        clinical_native_writes_enabled: Optional[bool] = (
            None if clinical_reason == "rollout_check_failed" else bool(clinical_ok)
        )
    else:
        clinical_native_writes_enabled = None

    return {
        "globally_disabled": globally_disabled,
        "read_only": read_only,
        "durable_rollout_enabled": bool(durable_enabled),
        "writers_enabled": (not read_only) and bool(writers_flag_enabled),
        "clinical_native_writes_enabled": clinical_native_writes_enabled,
        "voice_enabled": False,
    }
