"""Canonical AI Assistant Application Service (T020 / Slice A04 / SPEC §1, §2, §3, §8).

Coordinates:
- Authenticated tenant + owner scoping with PostgreSQL RLS (`rls.tenant_id`, `rls.user_id`).
- Authoritative patient visibility & conversation scope enforcement (server-stored history).
- T016 context sanitization & local identity resolution.
- T017/T018/T019 ProviderGateway + capacity + atomic quota reservation chain (zero DB locks across I/O).
- Fail-closed encrypted product result & action-draft persistence (`assistant_storage`) and replay
  across fresh workers without re-dispatch, extra clinic charges, or duplicate writes.
- Strict no-write-from-LLM-suggestion / no-textual-confirmation execution invariant.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend import models
from backend.ai.errors import AIException, AIValidationError
from backend.ai.executor import ToolExecutor
from backend.ai.policy.execution_policy import policy_engine
from backend.ai.privacy.context_resolver import ContextResolver, PatientResolution
from backend.ai.security.sanitizer import AISanitizer
from backend.ai.tools.definitions import APPROVED_CATALOG_TOOL_NAMES
from backend.ai.tools.registry import tool_registry
from backend.ai.tools.security import get_tool_risk
from backend.ai.validation_layer import AIValidationLayer
from backend.core.security import (
    DecryptionError,
    EncryptionError,
    get_assistant_content_encryption,
)
from backend.models.ai_accounting import AIReservation, ReservationStatus
from backend.models.assistant import (
    CONVERSATION_RETENTION_DAYS,
    AssistantActionDraft,
    AssistantConversation,
    AssistantDeletionRecord,
    AssistantMessage,
    AssistantRequestRun,
    default_conversation_expires_at,
    default_diagnostic_expires_at,
)
from backend.schemas.ai import AIQueryResponse
from backend.schemas.assistant_conversations import (
    AssistantActionDraftPreview,
    AssistantSourceRef,
    AssistantTurnResult,
    ConversationSendRequest,
)
from backend.services.ai_quota_service import (
    AIQuotaExhaustedError,
    AIQuotaService,
    IdempotencyConflictError,
    QuotaSettlementEvidence,
    QuotaSettlementOutcome,
    ScopeMismatchError,
)
from backend.services.assistant_conversations_service import (
    _bind_postgres_rls_context,
    _extract_public_source_refs,
    _require_tenant_and_user,
    _validate_and_canonicalize_source_refs,
)
from backend.services.assistant_storage import (
    read_assistant_draft_parameters,
    read_assistant_message_content,
    store_assistant_action_draft,
    store_assistant_message,
)
from backend.services.visibility_service import get_visibility_service

logger = logging.getLogger(__name__)

_LOCAL_SENTINEL = "local_none"
_MAX_HISTORY_MESSAGES = 10
_MAX_HISTORY_CHARS = 12000
TURN_PAYLOAD_MARKER = "__dentix_turn_payload_v1"
_VALID_RISK_LEVELS = frozenset({"SAFE", "LOW", "MEDIUM", "HIGH", "CRITICAL", "CONFIRMATION_REQUIRED"})
_OP_RUN_PREFIXES = {
    "conversation_send": "send",
    "ai_chat": "chat",
    "action_transition": "act",
}
_CONFIRMATION_WORDS = frozenset(
    {"اه", "نعم", "تمام", "اوكي", "ok", "yes", "ايوه", "ايوا", "احفظ", "سجل", "confirm"}
)
_REJECTION_WORDS = frozenset({"لا", "no", "cancel", "الغاء", "إلغاء", "رجوع"})
_CONFIRMATION_FILLER = frozenset(
    {
        "من",
        "فضلك",
        "لو",
        "سمحت",
        "برجاء",
        "تأكيد",
        "تاكيد",
        "الطلب",
        "المسودة",
        "الاجراء",
        "الإجراء",
        "please",
        "it",
        "this",
        "that",
        "the",
        "action",
        "draft",
    }
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def normalize_run_client_request_id(
    raw: Optional[str], *, operation: Optional[str] = None
) -> str:
    """Return a deterministic <=64-char operation-isolated client_request_id for AssistantRequestRun."""
    if not raw or not str(raw).strip():
        return str(uuid.uuid4())
    clean = str(raw).strip()
    if operation:
        prefix = _OP_RUN_PREFIXES.get(
            operation, re.sub(r"[^a-z0-9]", "", operation.lower())[:8] or "op"
        )
        tagged = f"{prefix}:{clean}"
        if len(tagged) <= 64:
            return tagged
        return f"{prefix}:{hashlib.sha256(tagged.encode('utf-8')).hexdigest()[:58]}"
    if len(clean) <= 64:
        return clean
    return hashlib.sha256(clean.encode("utf-8")).hexdigest()


def _display_client_request_id(
    stored: Optional[str], raw_override: Optional[str] = None
) -> Optional[str]:
    if raw_override is not None:
        return raw_override
    if isinstance(stored, str) and (stored.startswith("send:") or stored.startswith("chat:")):
        return stored.split(":", 1)[1]
    return stored


def sanitize_suggestions(raw_suggestions: Any) -> Optional[List[str]]:
    """Validate and sanitize suggestion strings before encrypted persistence or response."""
    if not isinstance(raw_suggestions, list):
        return None
    cleaned: List[str] = []
    for item in raw_suggestions[:5]:
        if not isinstance(item, str):
            continue
        safe = AISanitizer.mask_sensitive_data(AISanitizer.sanitize_html(item)).strip()
        if safe:
            cleaned.append(safe[:240])
    return cleaned or None


def extract_referenced_patient_ids(
    *,
    bound_patient_id: Optional[int] = None,
    resolved_patient_id: Optional[int] = None,
    trusted_refs: Optional[Sequence[AssistantSourceRef]] = None,
    tool_result: Any = None,
    clarification: Optional[Dict[str, Any]] = None,
) -> List[int]:
    """Collect every positive patient_id referenced by a turn result for live access checks."""
    pids: set[int] = set()

    def _add(val: Any) -> None:
        if isinstance(val, int) and not isinstance(val, bool) and val > 0:
            pids.add(val)

    _add(bound_patient_id)
    _add(resolved_patient_id)
    for ref in trusted_refs or ():
        if getattr(ref, "kind", None) == "patient":
            _add(getattr(ref, "id", None))
    if isinstance(clarification, dict):
        for cand in clarification.get("candidates") or []:
            if isinstance(cand, dict):
                _add(cand.get("id"))
    if isinstance(tool_result, dict):
        p_obj = tool_result.get("patient")
        if isinstance(p_obj, dict):
            _add(p_obj.get("id"))
        _add(tool_result.get("patient_id"))
        for p_item in tool_result.get("patients") or []:
            if isinstance(p_item, dict):
                _add(p_item.get("id"))
        for key in ("appointments", "treatments", "recent_treatments", "payments"):
            for item in tool_result.get(key) or []:
                if isinstance(item, dict):
                    _add(item.get("patient_id"))
    return sorted(pids)


def compute_turn_fingerprint(
    *,
    tenant_id: int,
    user_id: int,
    conversation_id: Optional[str],
    operation: str,
    text_value: str,
    scribe_mode: bool,
    source_refs: Optional[List[Dict[str, Any]]],
) -> str:
    """Compute a deterministic fingerprint binding tenant, actor, scope, and payload."""
    payload = {
        "tenant_id": int(tenant_id),
        "user_id": int(user_id),
        "conversation_id": conversation_id or None,
        "operation": operation,
        "text": (text_value or "").strip(),
        "scribe_mode": bool(scribe_mode),
        "source_refs": source_refs or [],
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def is_encryption_key_present() -> bool:
    return bool(os.getenv("ENCRYPTION_KEY", "").strip())


def require_assistant_cipher():
    """Fail closed when ENCRYPTION_KEY is missing or invalid."""
    try:
        return get_assistant_content_encryption()
    except EncryptionError as exc:
        raise HTTPException(
            status_code=503,
            detail="Assistant content encryption is unavailable.",
        ) from exc


def build_draft_preview(
    draft: AssistantActionDraft,
    *,
    now: Optional[datetime] = None,
    patient_name: Optional[str] = None,
) -> AssistantActionDraftPreview:
    """Decrypt a persisted AssistantActionDraft and return a non-approved preview."""
    from backend.services.assistant_actions_service import build_action_draft_preview

    return build_action_draft_preview(draft, now=now, patient_name=patient_name)


def _derive_trusted_source_refs(
    tool_name: Optional[str],
    tool_result: Any,
    *,
    bound_patient_id: Optional[int],
    validated_client_refs: Optional[List[Dict[str, Any]]],
) -> Optional[List[AssistantSourceRef]]:
    """Derive closed typed source_refs strictly from verified server DB outputs and validated refs."""
    seen: set[tuple[str, int]] = set()
    refs: List[AssistantSourceRef] = []

    def _add(kind: str, raw_id: Any) -> None:
        if isinstance(raw_id, bool) or not isinstance(raw_id, int) or raw_id <= 0:
            return
        key = (kind, raw_id)
        if key not in seen:
            seen.add(key)
            refs.append(AssistantSourceRef(kind=kind, id=raw_id))  # type: ignore[arg-type]

    if bound_patient_id is not None:
        _add("patient", int(bound_patient_id))

    for item in validated_client_refs or []:
        if isinstance(item, dict) and "kind" in item and "id" in item:
            _add(str(item["kind"]), int(item["id"]))

    if isinstance(tool_result, dict):
        p_obj = tool_result.get("patient")
        if isinstance(p_obj, dict):
            _add("patient", p_obj.get("id"))
        if isinstance(tool_result.get("patient_id"), int):
            _add("patient", tool_result.get("patient_id"))
        for p_item in tool_result.get("patients") or []:
            if isinstance(p_item, dict):
                _add("patient", p_item.get("id"))
        for t_item in tool_result.get("recent_treatments") or []:
            if isinstance(t_item, dict):
                _add("treatment", t_item.get("id"))
        for t_item in tool_result.get("treatments") or []:
            if isinstance(t_item, dict):
                _add("treatment", t_item.get("id"))
        for a_item in tool_result.get("appointments") or []:
            if isinstance(a_item, dict):
                _add("appointment", a_item.get("id"))
        for pay_item in tool_result.get("payments") or []:
            if isinstance(pay_item, dict):
                _add("payment", pay_item.get("id"))

    return refs or None


def _derive_freshness_and_missing(
    tool_name: Optional[str],
    params: Dict[str, Any],
    tool_result: Any,
) -> Tuple[Optional[Dict[str, Any]], Optional[List[str]]]:
    """Preserve explicit freshness and missing-field semantics without fabricating zeroes."""
    if not tool_name or tool_name in {"response", "greeting"}:
        return None, None

    freshness: Dict[str, Any] = {
        "source": tool_name,
        "fetched_at": _utcnow().isoformat(),
    }
    if isinstance(params, dict):
        if params.get("period"):
            freshness["period"] = str(params["period"])
        if params.get("date"):
            freshness["date"] = str(params["date"])

    missing: List[str] = []
    if isinstance(tool_result, dict):
        p_obj = tool_result.get("patient")
        if isinstance(p_obj, dict):
            for fld in ("age", "phone", "medical_history"):
                val = p_obj.get(fld)
                if val is None or val == "" or val == "None":
                    missing.append(f"patient.{fld}")
        if tool_name == "summarize_patient" and "total_due" not in tool_result:
            missing.append("financial_receivables")
        if isinstance(tool_result.get("missing_fields"), list):
            for mf in tool_result["missing_fields"]:
                if isinstance(mf, str) and mf not in missing:
                    missing.append(mf)

    return freshness, (missing or None)


async def validate_authoritative_tool_scope(
    db: AsyncSession,
    *,
    current_user: models.User,
    tenant_id: int,
    executor: ToolExecutor,
    tool_name: str,
    params: Dict[str, Any],
    bound_patient_id: Optional[int] = None,
) -> Tuple[Optional[Dict[str, Any]], Optional[int]]:
    """Enforce ToolCatalog, RBAC, commercial capability, rollout, visibility, and patient binding."""
    await _bind_postgres_rls_context(
        db, tenant_id=tenant_id, user_id=int(getattr(current_user, "id", 0) or 0)
    )
    defn = tool_registry.get_definition(tool_name)
    if defn is None or tool_name not in APPROVED_CATALOG_TOOL_NAMES:
        return {
            "error": "unknown_tool",
            "message": f"الأداة '{tool_name}' غير معروفة أو غير مصرح بها",
        }, None

    if getattr(defn, "availability_status", "available") == "unavailable_external_integration":
        return {
            "error": "unavailable_external_integration",
            "message": "خدمة التواصل الخارجي غير مفعّلة حالياً في العيادة؛ لم يتم إرسال أي رسالة.",
            "data": {"status": "unavailable", "sent": False, "integration_status": "not_configured"},
        }, None

    perm_err = executor._permission_error(tool_name)
    if perm_err:
        return {
            "error": perm_err.get("error_code", "permission_denied"),
            "message": perm_err.get("message", "ليس لديك صلاحية لتنفيذ هذا الإجراء."),
        }, None

    cap_err = await executor._commercial_capability_error(tool_name)
    if cap_err:
        return {
            "error": cap_err.get("error_code", "plan_restricted"),
            "message": cap_err.get("message", "الخدمة غير متاحة وفق الباقة الحالية."),
        }, None

    rollout_err = await executor._rollout_error(tool_name)
    if rollout_err:
        return {
            "error": rollout_err.get("error_code", "rollout_restricted"),
            "message": rollout_err.get("message", "الميزة غير متاحة في مرحلة الإطلاق الحالية."),
        }, None

    vis_err = await executor._patient_visibility_error(tool_name, params)
    if vis_err:
        return {
            "error": vis_err.get("error_code", "patient_visibility_denied"),
            "message": vis_err.get("message", "ليس لديك صلاحية للوصول إلى بيانات هذا المريض."),
        }, None

    resolved_pid: Optional[int] = None
    if isinstance(params, dict):
        raw_pid = params.get("patient_id")
        if raw_pid is not None and not isinstance(raw_pid, bool):
            try:
                pid_int = int(raw_pid)
            except (TypeError, ValueError):
                return {
                    "error": "validation_error",
                    "message": "معرف المريض غير صالح.",
                }, None
            # Verify patient belongs to tenant and is visible
            vis = get_visibility_service(db, current_user, tenant_id)
            if not await vis.can_view_patient(pid_int):
                return {
                    "error": "patient_visibility_denied",
                    "message": "ليس لديك صلاحية للوصول إلى بيانات هذا المريض.",
                }, None
            stmt = select(models.Patient.id).where(
                models.Patient.id == pid_int,
                models.Patient.tenant_id == tenant_id,
                models.Patient.is_deleted.is_(False),
            )
            exists = (await db.execute(stmt)).scalar_one_or_none()
            if exists is None:
                return {
                    "error": "patient_not_found",
                    "message": "لم يتم العثور على المريض المطلوب في العيادة.",
                }, None
            resolved_pid = pid_int

        param_pname = params.get("patient_name")
        if isinstance(param_pname, str) and param_pname.strip() and tool_name != "create_patient":
            # Ensure patient_name does not cross out of bound_patient_id scope
            if bound_patient_id is not None:
                bound_patient = (
                    await db.execute(
                        select(models.Patient).where(
                            models.Patient.id == bound_patient_id,
                            models.Patient.tenant_id == tenant_id,
                            models.Patient.is_deleted.is_(False),
                        )
                    )
                ).scalars().first()
                if bound_patient is None:
                    return {
                        "error": "patient_not_found",
                        "message": "لم يتم العثور على المريض المرتبط بهذه المحادثة.",
                    }, None
                if (
                    param_pname.strip().lower() != (bound_patient.name or "").strip().lower()
                    and param_pname.strip().lower() not in (bound_patient.name or "").strip().lower()
                ):
                    return {
                        "error": "patient_scope_mismatch",
                        "message": "المعاملات المقترحة لا تطابق المريض المرتبط بهذه المحادثة.",
                    }, None

    if bound_patient_id is not None:
        if resolved_pid is not None and resolved_pid != bound_patient_id:
            return {
                "error": "patient_scope_mismatch",
                "message": "المعاملات المقترحة تشير إلى مريض مختلف عن مريض هذه المحادثة.",
            }, None
        resolved_pid = bound_patient_id

    if params is not None and not isinstance(params, dict):
        return {
            "error": "invalid_tool_arguments",
            "message": "معاملات الأداة غير صالحة.",
        }, None

    if isinstance(params, dict) and defn.input_schema is not None:
        forbidden_keys = {
            "confirmed",
            "approved",
            "saved",
            "tenant_id",
            "user_id",
            "role",
            "roles",
            "source_refs",
        }
        schema_fields = set(defn.input_schema.model_fields.keys())
        allowed_keys = schema_fields | {"patient_id"}
        for k in params.keys():
            if k in forbidden_keys or k not in allowed_keys:
                return {
                    "error": "invalid_tool_arguments",
                    "message": "تحتوي معاملات الأداة على حقول غير مصرح بها.",
                }, None
        schema_params = {k: v for k, v in params.items() if k in schema_fields}
        try:
            defn.input_schema.model_validate(schema_params)
        except ValidationError as exc:
            non_missing_errors = [e for e in exc.errors() if e.get("type") != "missing"]
            if non_missing_errors:
                return {
                    "error": "invalid_tool_arguments",
                    "message": "قيم معاملات الأداة غير متوافقة مع التعريف المعتمد.",
                }, None

    return None, resolved_pid


def _sanitize_draft_params_for_storage(
    tool_name: str,
    params: Dict[str, Any],
    *,
    bound_patient_id: Optional[int],
    bound_patient_name: Optional[str],
) -> Tuple[Dict[str, Any], int]:
    """Bind authoritative patient metadata into draft parameters without inventing missing fields."""
    cleaned = dict(params or {})
    if bound_patient_id is not None and "patient_id" in cleaned:
        cleaned["patient_id"] = int(bound_patient_id)
    if bound_patient_name and "patient_name" in cleaned and not str(cleaned.get("patient_name") or "").strip():
        cleaned["patient_name"] = bound_patient_name
    defn = tool_registry.get_definition(tool_name)
    missing_count = 0
    if defn is not None and defn.input_schema is not None:
        for fname, finfo in defn.input_schema.model_fields.items():
            if finfo.is_required() and (fname not in cleaned or cleaned[fname] in (None, "")):
                missing_count += 1
    return cleaned, missing_count


def _turn_result_to_safe_receipt_refs(
    turn: AssistantTurnResult,
    *,
    request_fingerprint: str,
    operation: str,
    request_status: str,
    patient_id: Optional[int],
    tenant_id: int,
    has_patient_scope: bool,
    payload_message_id: Optional[str] = None,
    referenced_patient_ids: Sequence[int] = (),
    existing_refs: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Build strictly content-free operational execution_receipt_refs for AssistantRequestRun."""
    refs = dict(existing_refs) if isinstance(existing_refs, dict) else {}
    # Strip any legacy product fields if updating an existing row
    for forbidden_key in ("suggestions", "freshness", "missing_data", "clarification", "source_refs"):
        refs.pop(forbidden_key, None)

    safe_tool = AIQuotaService._safe_tool(turn.tool) if turn.tool else None
    safe_risk = turn.risk_level if turn.risk_level in _VALID_RISK_LEVELS else None
    safe_err = AIQuotaService._safe_code(turn.error) if turn.error else None
    all_pids = sorted(
        {
            int(pid)
            for pid in ([patient_id] if patient_id is not None else []) + list(referenced_patient_ids)
            if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0
        }
    )

    refs.update(
        {
            "version": 2,
            "durable_turn": True,
            "operation": operation,
            "request_fingerprint": request_fingerprint,
            "request_status": request_status,
            "outcome_type": turn.outcome_type,
            "tool": safe_tool,
            "risk_level": safe_risk,
            "safe_error_code": safe_err,
            "user_message_id": turn.user_message_id,
            "assistant_message_id": turn.assistant_message_id,
            "payload_message_id": payload_message_id,
            "draft_ids": [d.draft_id for d in turn.action_drafts],
            "has_patient_scope": bool(has_patient_scope or all_pids),
        }
    )
    if patient_id is not None:
        refs["patient_scope_digest"] = AIQuotaService.patient_scope_digest(tenant_id, patient_id)
    if all_pids:
        refs["patient_scope_digests"] = [
            AIQuotaService.patient_scope_digest(tenant_id, pid) for pid in all_pids
        ]
    if turn.clarification is not None:
        refs["clarification_needed"] = bool(turn.clarification.get("needed", True))
    if turn.data is not None and turn.outcome_type != "action_draft":
        safe_meta: Dict[str, Any] = {}
        for k in ("saved", "approved", "scribe_blocked", "required_confirmation"):
            if k in turn.data and isinstance(turn.data[k], bool):
                safe_meta[k] = turn.data[k]
        if isinstance(turn.data.get("action"), str) and turn.data["action"] in {"draft_created"}:
            safe_meta["action"] = turn.data["action"]
        if isinstance(turn.data.get("status"), str) and turn.data["status"] in {"unsaved_draft", "unavailable"}:
            safe_meta["status"] = turn.data["status"]
        if isinstance(turn.data.get("action_state"), str) and turn.data["action_state"] in AIQuotaService.VALID_ACTION_STATES:
            safe_meta["action_state"] = turn.data["action_state"]
        if isinstance(turn.data.get("original_tool"), str):
            safe_meta["original_tool"] = AIQuotaService._safe_tool(turn.data["original_tool"])
        if safe_meta:
            refs["safe_data"] = safe_meta
        else:
            refs.pop("safe_data", None)
    else:
        refs.pop("safe_data", None)
    return refs


class AssistantApplicationService:
    """Application orchestrator for conversation send, durable results, and request retrieval."""

    def __init__(
        self,
        db: AsyncSession,
        current_user: models.User,
        *,
        tenant_id: Optional[int] = None,
        system_bind: Any = None,
    ) -> None:
        self.db = db
        self.user = current_user
        self.effective_tenant_id, self.user_id = _require_tenant_and_user(
            current_user, tenant_id
        )
        self.system_bind = system_bind

    async def _load_active_conversation(
        self,
        conversation_id: str,
        *,
        for_update: bool = False,
        require_patient_visibility: bool = True,
    ) -> Tuple[AssistantConversation, Optional[models.Patient]]:
        await _bind_postgres_rls_context(
            self.db, tenant_id=self.effective_tenant_id, user_id=self.user_id
        )
        now = _utcnow()
        stmt = (
            select(AssistantConversation)
            .where(
                AssistantConversation.id == conversation_id,
                AssistantConversation.tenant_id == self.effective_tenant_id,
                AssistantConversation.owner_user_id == self.user_id,
                AssistantConversation.deleted_at.is_(None),
                AssistantConversation.expires_at > now,
            )
            .execution_options(populate_existing=True)
        )
        if for_update:
            stmt = stmt.with_for_update()
        conv = (await self.db.execute(stmt)).scalars().first()
        tombstone = (
            await self.db.execute(
                select(AssistantDeletionRecord.id).where(
                    AssistantDeletionRecord.tenant_id == self.effective_tenant_id,
                    AssistantDeletionRecord.owner_user_id == self.user_id,
                    AssistantDeletionRecord.conversation_id == conversation_id,
                )
            )
        ).first()
        if conv is None or tombstone is not None:
            raise HTTPException(status_code=404, detail="Conversation not found")

        bound_patient: Optional[models.Patient] = None
        if conv.kind == "patient":
            if conv.patient_id is None:
                raise HTTPException(
                    status_code=403,
                    detail="Patient access is no longer available for this conversation.",
                )
            if require_patient_visibility:
                vis = get_visibility_service(self.db, self.user, self.effective_tenant_id)
                if not await vis.can_view_patient(conv.patient_id):
                    raise HTTPException(
                        status_code=403,
                        detail="Patient access is no longer available for this conversation.",
                    )
            bound_patient = (
                await self.db.execute(
                    select(models.Patient).where(
                        models.Patient.id == conv.patient_id,
                        models.Patient.tenant_id == self.effective_tenant_id,
                        models.Patient.is_deleted.is_(False),
                    )
                )
            ).scalars().first()
            if bound_patient is None:
                raise HTTPException(
                    status_code=403,
                    detail="Patient access is no longer available for this conversation.",
                )
        return conv, bound_patient

    async def _load_server_history(self, conversation_id: str) -> List[Dict[str, str]]:
        """Decrypt bounded server-stored user/assistant messages; fail closed on decrypt failure."""
        stmt = (
            select(AssistantMessage)
            .where(
                AssistantMessage.conversation_id == conversation_id,
                AssistantMessage.tenant_id == self.effective_tenant_id,
            )
            .order_by(AssistantMessage.created_at.asc(), AssistantMessage.id.asc())
        )
        rows = list((await self.db.execute(stmt)).scalars().all())
        vis = get_visibility_service(self.db, self.user, self.effective_tenant_id)
        refs_to_verify: List[AssistantSourceRef] = []
        seen_ref_keys: set[tuple[str, int]] = set()
        for msg in rows:
            for ref in _extract_public_source_refs(msg.source_refs) or []:
                key = (ref.kind, ref.id)
                if key not in seen_ref_keys:
                    seen_ref_keys.add(key)
                    refs_to_verify.append(ref)
            if msg.author == "tool":
                try:
                    tool_raw = read_assistant_message_content(msg).lstrip()
                except (EncryptionError, DecryptionError) as exc:
                    raise HTTPException(
                        status_code=503,
                        detail="Conversation content cannot be decrypted.",
                    ) from exc
                if tool_raw.startswith("{"):
                    try:
                        parsed_payload = json.loads(tool_raw)
                    except (ValueError, TypeError):
                        parsed_payload = None
                    if isinstance(parsed_payload, dict) and parsed_payload.get(TURN_PAYLOAD_MARKER) is True:
                        for pid in parsed_payload.get("referenced_patient_ids") or []:
                            if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0:
                                if not await vis.can_view_patient(pid):
                                    raise HTTPException(
                                        status_code=403,
                                        detail="Patient access is no longer available for this conversation.",
                                    )
        if refs_to_verify:
            await _validate_and_canonicalize_source_refs(
                self.db,
                current_user=self.user,
                tenant_id=self.effective_tenant_id,
                source_refs=refs_to_verify,
            )

        history: List[Dict[str, str]] = []
        total_chars = 0
        for msg in rows[-_MAX_HISTORY_MESSAGES:]:
            if msg.author not in {"user", "assistant"}:
                continue
            try:
                plaintext = read_assistant_message_content(msg)
            except (EncryptionError, DecryptionError) as exc:
                logger.error(
                    "Failed to decrypt stored history message id=%s: %s",
                    msg.id,
                    type(exc).__name__,
                )
                raise HTTPException(
                    status_code=503,
                    detail="Conversation content cannot be decrypted.",
                ) from exc
            if total_chars + len(plaintext) > _MAX_HISTORY_CHARS:
                remaining = max(0, _MAX_HISTORY_CHARS - total_chars)
                if remaining == 0:
                    break
                plaintext = plaintext[:remaining]
            history.append({"role": msg.author, "content": plaintext})
            total_chars += len(plaintext)
        return history

    async def _reconstruct_turn_from_run(
        self,
        run: AssistantRequestRun,
        *,
        conv: Optional[AssistantConversation],
        raw_client_request_id: Optional[str] = None,
    ) -> AssistantTurnResult:
        """Revalidate visibility/RBAC and reconstruct saved encrypted result without provider dispatch."""
        await _bind_postgres_rls_context(
            self.db, tenant_id=self.effective_tenant_id, user_id=self.user_id
        )
        if run.conversation_id:
            conv, _ = await self._load_active_conversation(
                run.conversation_id,
                for_update=False,
                require_patient_visibility=True,
            )

        refs = run.execution_receipt_refs if isinstance(run.execution_receipt_refs, dict) else {}
        if refs.get("request_status") == "committed":
            req_status = "committed"
        else:
            req_status = refs.get("request_status")
            if not isinstance(req_status, str):
                if run.dispatch_state in {"pending", "dispatched"}:
                    req_status = "pending"
                elif run.dispatch_state == "uncertain":
                    req_status = "uncertain"
                elif run.dispatch_state == "capacity_blocked":
                    req_status = "capacity_blocked"
                else:
                    req_status = "failed"

        tool_name = refs.get("tool")
        patient_scope_digest = refs.get("patient_scope_digest")
        patient_scope_digests = refs.get("patient_scope_digests")
        has_patient_scope = bool(refs.get("has_patient_scope"))
        display_req_id = _display_client_request_id(run.client_request_id, raw_client_request_id)

        from backend.services.ai_service import AIService

        ai_svc = AIService(self.db, self.user, system_bind=self.system_bind)
        digests_to_check: List[str] = []
        if isinstance(patient_scope_digest, str) and patient_scope_digest:
            digests_to_check.append(patient_scope_digest)
        if isinstance(patient_scope_digests, list):
            for d in patient_scope_digests:
                if isinstance(d, str) and d and d not in digests_to_check:
                    digests_to_check.append(d)

        auth_denial = await ai_svc._recheck_replay_authorization(
            tool=tool_name,
            patient_id=conv.patient_id if conv and conv.kind == "patient" else None,
            patient_scope_digest=patient_scope_digest,
            has_patient_scope=has_patient_scope,
        )
        if auth_denial is None and digests_to_check:
            for digest in digests_to_check:
                auth_denial = await ai_svc._recheck_replay_authorization(
                    tool=tool_name,
                    patient_scope_digest=digest,
                    has_patient_scope=True,
                )
                if auth_denial is not None:
                    break
        if auth_denial is not None:
            raise HTTPException(
                status_code=403,
                detail=auth_denial.message or "Access to this request result is denied.",
            )

        if req_status == "pending":
            return AssistantTurnResult(
                request_id=run.id,
                client_request_id=display_req_id,
                conversation_id=run.conversation_id,
                conversation_version=conv.version if conv else None,
                request_status="pending",
                outcome_type="error",
                replayed=True,
                success=False,
                message="الطلب قيد المعالجة حالياً؛ يرجى الانتظار أو إعادة المحاولة بعد لحظات.",
                error="request_pending",
            )
        if req_status == "uncertain":
            return AssistantTurnResult(
                request_id=run.id,
                client_request_id=display_req_id,
                conversation_id=run.conversation_id,
                conversation_version=conv.version if conv else None,
                request_status="uncertain",
                outcome_type="error",
                replayed=True,
                success=False,
                message="تعذر التأكد من إتمام الطلب لدى المزود؛ لن يُعاد الإرسال تلقائياً.",
                error=run.safe_error_code or "request_uncertain",
            )
        if req_status == "capacity_blocked":
            return AssistantTurnResult(
                request_id=run.id,
                client_request_id=display_req_id,
                conversation_id=run.conversation_id,
                conversation_version=conv.version if conv else None,
                request_status="capacity_blocked",
                outcome_type="error",
                replayed=True,
                success=False,
                message="سعة مزود الذكاء الاصطناعي مشغولة حالياً؛ لم يتم خصم وحدة من رصيد العيادة.",
                error=run.safe_error_code or "provider_capacity_unavailable",
            )
        if req_status in {"failed", "denied"}:
            safe_err = refs.get("safe_error_code") or run.safe_error_code or "request_failed"
            return AssistantTurnResult(
                request_id=run.id,
                client_request_id=display_req_id,
                conversation_id=run.conversation_id,
                conversation_version=conv.version if conv else None,
                request_status=req_status,  # type: ignore[arg-type]
                outcome_type="error",
                replayed=True,
                success=False,
                message="تعذر إكمال الطلب السابق.",
                error=safe_err,
            )

        # Committed result -> require ENCRYPTION_KEY and decrypt stored product payload
        require_assistant_cipher()

        assistant_msg_id = refs.get("assistant_message_id")
        if not isinstance(assistant_msg_id, str) or not assistant_msg_id:
            raise HTTPException(
                status_code=503,
                detail="Saved assistant response is unavailable.",
            )

        msg_row = (
            await self.db.execute(
                select(AssistantMessage).where(
                    AssistantMessage.id == assistant_msg_id,
                    AssistantMessage.tenant_id == self.effective_tenant_id,
                )
            )
        ).scalars().first()
        if msg_row is None:
            raise HTTPException(
                status_code=404,
                detail="Saved assistant response is no longer available.",
            )
        try:
            decrypted_message = read_assistant_message_content(msg_row)
        except (EncryptionError, DecryptionError) as exc:
            logger.error(
                "Failed to decrypt replayed assistant message id=%s: %s",
                msg_row.id,
                type(exc).__name__,
            )
            raise HTTPException(
                status_code=503,
                detail="Conversation content cannot be decrypted.",
            ) from exc

        payload_dict: Optional[Dict[str, Any]] = None
        payload_msg_id = refs.get("payload_message_id")
        if isinstance(payload_msg_id, str) and payload_msg_id:
            payload_row = (
                await self.db.execute(
                    select(AssistantMessage).where(
                        AssistantMessage.id == payload_msg_id,
                        AssistantMessage.tenant_id == self.effective_tenant_id,
                    )
                )
            ).scalars().first()
            if payload_row is None:
                raise HTTPException(
                    status_code=404,
                    detail="Saved assistant response payload is no longer available.",
                )
            try:
                raw_payload = read_assistant_message_content(payload_row)
                parsed_payload = json.loads(raw_payload)
            except (EncryptionError, DecryptionError, ValueError, TypeError) as exc:
                logger.error(
                    "Failed to decrypt replayed payload message id=%s: %s",
                    payload_row.id,
                    type(exc).__name__,
                )
                raise HTTPException(
                    status_code=503,
                    detail="Conversation payload cannot be decrypted.",
                ) from exc
            if isinstance(parsed_payload, dict) and parsed_payload.get(TURN_PAYLOAD_MARKER) is True:
                payload_dict = parsed_payload

        # Recheck all referenced patients and source_refs BEFORE returning any stored content
        vis = get_visibility_service(self.db, self.user, self.effective_tenant_id)
        if payload_dict is not None:
            for pid in payload_dict.get("referenced_patient_ids") or []:
                if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0:
                    if not await vis.can_view_patient(pid):
                        raise HTTPException(
                            status_code=403,
                            detail="Patient access is no longer available for this request.",
                        )

        raw_src_refs = (
            payload_dict.get("source_refs")
            if payload_dict is not None and payload_dict.get("source_refs") is not None
            else (refs.get("source_refs") if refs.get("source_refs") is not None else msg_row.source_refs)
        )
        public_src_refs = _extract_public_source_refs(raw_src_refs)
        if public_src_refs:
            await _validate_and_canonicalize_source_refs(
                self.db,
                current_user=self.user,
                tenant_id=self.effective_tenant_id,
                source_refs=public_src_refs,
            )

        draft_previews: List[AssistantActionDraftPreview] = []
        draft_ids = refs.get("draft_ids") or []
        if isinstance(draft_ids, list) and draft_ids:
            from backend.services.assistant_actions_service import (
                validate_action_target_and_authority,
            )
            from backend.services.assistant_storage import read_assistant_draft_parameters

            draft_rows = list(
                (
                    await self.db.execute(
                        select(AssistantActionDraft)
                        .where(
                            AssistantActionDraft.id.in_(draft_ids),
                            AssistantActionDraft.tenant_id == self.effective_tenant_id,
                            AssistantActionDraft.owner_user_id == self.user_id,
                        )
                        .order_by(AssistantActionDraft.step_index.asc())
                    )
                ).scalars().all()
            )
            if len(draft_rows) != len(draft_ids):
                raise HTTPException(
                    status_code=404,
                    detail="Saved action draft is no longer available.",
                )
            for d_row in draft_rows:
                if d_row.patient_id is not None and not await vis.can_view_patient(d_row.patient_id):
                    raise HTTPException(
                        status_code=403,
                        detail="Patient access is no longer available for this action draft.",
                    )
                d_params = read_assistant_draft_parameters(d_row)
                await validate_action_target_and_authority(
                    self.db,
                    current_user=self.user,
                    tenant_id=self.effective_tenant_id,
                    conv=conv,
                    tool_name=d_row.tool_name,
                    params=d_params,
                    patient_id=d_row.patient_id,
                    care_session_id=d_row.care_session_id,
                    require_complete=False,
                    check_care_session_open=False,
                    check_availability=False,
                )
                draft_previews.append(build_draft_preview(d_row))

        outcome_type = refs.get("outcome_type") or (
            "action_draft" if draft_previews else "answer"
        )
        safe_err = refs.get("safe_error_code") or run.safe_error_code
        is_success = outcome_type != "error" and safe_err is None
        rehydrated_data: Optional[Dict[str, Any]] = None
        if payload_dict is not None and isinstance(payload_dict.get("data"), dict):
            rehydrated_data = dict(payload_dict["data"])
        elif isinstance(refs.get("safe_data"), dict):
            rehydrated_data = dict(refs["safe_data"])

        if draft_previews:
            first_draft = draft_previews[0]
            draft_meta = {
                "required_confirmation": first_draft.state in {"collecting", "ready"},
                "pending_tool": first_draft.tool_name,
                "draft_id": first_draft.draft_id,
                "action_id": first_draft.action_id,
                "draft_version": first_draft.version,
                "draft_state": first_draft.state,
                "policy_version": first_draft.policy_version,
                "patient_id": first_draft.patient_id,
                "patient_name": first_draft.patient_name,
                "care_session_id": first_draft.care_session_id,
                "expires_at": first_draft.expires_at.isoformat(),
                "confirmation_eligible": first_draft.confirmation_eligible,
                "parameters": first_draft.parameters,
                "saved": bool(first_draft.saved),
                "approved": bool(first_draft.approved),
            }
            rehydrated_data = {**(rehydrated_data or {}), **draft_meta}
            if not first_draft.confirmation_challenge:
                rehydrated_data.pop("confirmation_challenge", None)

        rehydrated_suggestions = (
            sanitize_suggestions(payload_dict.get("suggestions"))
            if payload_dict is not None
            else sanitize_suggestions(refs.get("suggestions"))
        )
        rehydrated_freshness = (
            payload_dict.get("freshness")
            if payload_dict is not None and isinstance(payload_dict.get("freshness"), dict)
            else refs.get("freshness")
        )
        rehydrated_missing = (
            payload_dict.get("missing_data")
            if payload_dict is not None and isinstance(payload_dict.get("missing_data"), list)
            else refs.get("missing_data")
        )
        rehydrated_clarification = (
            payload_dict.get("clarification")
            if payload_dict is not None and isinstance(payload_dict.get("clarification"), dict)
            else refs.get("clarification")
        )

        return AssistantTurnResult(
            request_id=run.id,
            client_request_id=display_req_id,
            conversation_id=run.conversation_id,
            conversation_version=conv.version if conv else None,
            request_status="committed",
            outcome_type=outcome_type,  # type: ignore[arg-type]
            replayed=True,
            success=is_success,
            message=decrypted_message,
            tool=tool_name,
            risk_level=refs.get("risk_level"),
            error=safe_err if not is_success else None,
            user_message_id=refs.get("user_message_id"),
            assistant_message_id=assistant_msg_id,
            clarification=rehydrated_clarification,
            action_drafts=draft_previews,
            source_refs=public_src_refs,
            freshness=rehydrated_freshness,
            missing_data=rehydrated_missing,
            data=rehydrated_data,
            suggestions=rehydrated_suggestions,
        )

    async def get_request_result(self, request_id: str) -> AssistantTurnResult:
        """SPEC §8: Retrieve a committed/failed/pending/uncertain request result without inference."""
        require_assistant_cipher()
        await _bind_postgres_rls_context(
            self.db, tenant_id=self.effective_tenant_id, user_id=self.user_id
        )
        run = (
            await self.db.execute(
                select(AssistantRequestRun).where(
                    AssistantRequestRun.id == request_id,
                    AssistantRequestRun.tenant_id == self.effective_tenant_id,
                    AssistantRequestRun.owner_user_id == self.user_id,
                )
            )
        ).scalars().first()
        if run is None:
            raise HTTPException(status_code=404, detail="Request not found")

        conv: Optional[AssistantConversation] = None
        if run.conversation_id:
            conv, _ = await self._load_active_conversation(
                run.conversation_id,
                for_update=False,
                require_patient_visibility=True,
            )

        return await self._reconstruct_turn_from_run(run, conv=conv)

    @staticmethod
    def _detect_local_confirmation_intent(text_value: str) -> Optional[bool]:
        """Return True for short textual confirm, False for short textual cancel, or None otherwise."""
        clean = (text_value or "").strip().lower()
        tokens = re.findall(r"\w+", clean)
        if not tokens or len(tokens) > 4 or any(ch.isdigit() for ch in clean):
            return None
        token_set = set(tokens)
        is_yes = any(w in token_set for w in _CONFIRMATION_WORDS)
        is_no = any(w in token_set for w in _REJECTION_WORDS)
        if is_yes and not is_no and token_set.issubset(_CONFIRMATION_WORDS | _CONFIRMATION_FILLER):
            return True
        if is_no and not is_yes and token_set.issubset(_REJECTION_WORDS | _CONFIRMATION_FILLER):
            return False
        return None

    async def _try_handle_local_draft_confirm_or_cancel(
        self,
        *,
        conv: AssistantConversation,
        text_input: str,
        validated_client_refs: Optional[List[Dict[str, Any]]],
        raw_client_request_id: Optional[str],
        run_client_req_id: str,
        req_fingerprint: str,
        trace_id: Optional[str],
    ) -> Optional[AssistantTurnResult]:
        """Handle local textual confirm/cancel on active unexecuted drafts with 0 charge & 0 inference."""
        intent = self._detect_local_confirmation_intent(text_input)
        if intent is None:
            return None

        from backend.services.assistant_actions_service import effective_confirmation_deadline

        now = _utcnow()
        drafts_probe_raw = list(
            (
                await self.db.execute(
                    select(AssistantActionDraft)
                    .where(
                        AssistantActionDraft.tenant_id == self.effective_tenant_id,
                        AssistantActionDraft.owner_user_id == self.user_id,
                        AssistantActionDraft.conversation_id == conv.id,
                        AssistantActionDraft.state.in_(("collecting", "ready")),
                        AssistantActionDraft.invalidated_at.is_(None),
                        AssistantActionDraft.expires_at > now,
                    )
                    .order_by(AssistantActionDraft.created_at.desc(), AssistantActionDraft.step_index.asc())
                )
            ).scalars().all()
        )
        drafts_probe = [
            d
            for d in drafts_probe_raw
            if d.state != "ready"
            or ((dl := effective_confirmation_deadline(d)) is not None and dl > now)
        ]
        if not drafts_probe:
            return None

        # Lock conversation & refresh ORM state to serialize against concurrent DELETE / duplicate keys
        locked_conv, bound_patient = await self._load_active_conversation(
            conv.id, for_update=True, require_patient_visibility=True
        )
        now = _utcnow()

        # Re-read owner-scoped run AFTER acquiring conversation lock before acting or falling through
        if raw_client_request_id:
            existing_run = (
                await self.db.execute(
                    select(AssistantRequestRun)
                    .where(
                        AssistantRequestRun.tenant_id == self.effective_tenant_id,
                        AssistantRequestRun.owner_user_id == self.user_id,
                        AssistantRequestRun.client_request_id == run_client_req_id,
                    )
                    .execution_options(populate_existing=True)
                )
            ).scalars().first()
            if existing_run is not None:
                refs = (
                    existing_run.execution_receipt_refs
                    if isinstance(existing_run.execution_receipt_refs, dict)
                    else {}
                )
                stored_op = refs.get("operation")
                stored_fp = refs.get("request_fingerprint")
                if (
                    existing_run.conversation_id != locked_conv.id
                    or (stored_op is not None and stored_op != "conversation_send")
                    or (stored_fp is not None and stored_fp != req_fingerprint)
                ):
                    raise HTTPException(
                        status_code=409,
                        detail="Conflicting replay for client_request_id.",
                    )
                return await self._reconstruct_turn_from_run(
                    existing_run,
                    conv=locked_conv,
                    raw_client_request_id=raw_client_request_id,
                )

        active_drafts_raw = list(
            (
                await self.db.execute(
                    select(AssistantActionDraft)
                    .where(
                        AssistantActionDraft.tenant_id == self.effective_tenant_id,
                        AssistantActionDraft.owner_user_id == self.user_id,
                        AssistantActionDraft.conversation_id == locked_conv.id,
                        AssistantActionDraft.state.in_(("collecting", "ready")),
                        AssistantActionDraft.invalidated_at.is_(None),
                        AssistantActionDraft.expires_at > now,
                    )
                    .order_by(AssistantActionDraft.created_at.desc(), AssistantActionDraft.step_index.asc())
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            ).scalars().all()
        )
        active_drafts = [
            d
            for d in active_drafts_raw
            if d.state != "ready"
            or ((dl := effective_confirmation_deadline(d)) is not None and dl > now)
        ]

        from backend.services.ai_service import AIService

        ai_svc = AIService(self.db, self.user, system_bind=self.system_bind)
        chat_perm_err = ai_svc.executor._permission_error("response")
        if chat_perm_err:
            raise HTTPException(
                status_code=403,
                detail=chat_perm_err.get("message", "ليس لديك صلاحية استخدام المساعد الذكي."),
            )

        vis = get_visibility_service(self.db, self.user, self.effective_tenant_id)
        for d_row in active_drafts:
            tool_perm_err = ai_svc.executor._permission_error(d_row.tool_name)
            if tool_perm_err:
                raise HTTPException(
                    status_code=403,
                    detail=tool_perm_err.get("message", "ليس لديك صلاحية للوصول إلى هذا الإجراء."),
                )
            cap_err = await ai_svc.executor._commercial_capability_error(d_row.tool_name)
            if cap_err:
                raise HTTPException(
                    status_code=403,
                    detail=cap_err.get("message", "الخدمة غير متاحة وفق الباقة الحالية."),
                )
            rollout_err = await ai_svc.executor._rollout_error(d_row.tool_name)
            if rollout_err:
                raise HTTPException(
                    status_code=403,
                    detail=rollout_err.get("message", "الميزة غير متاحة في مرحلة الإطلاق الحالية."),
                )
            if d_row.patient_id is not None and not await vis.can_view_patient(d_row.patient_id):
                raise HTTPException(
                    status_code=403,
                    detail="Patient access is no longer available for this action draft.",
                )

        trusted_refs: Optional[List[AssistantSourceRef]] = None
        seen_r: set[tuple[str, int]] = set()
        collected_r: List[AssistantSourceRef] = []
        if locked_conv.kind == "patient" and locked_conv.patient_id is not None:
            seen_r.add(("patient", locked_conv.patient_id))
            collected_r.append(AssistantSourceRef(kind="patient", id=locked_conv.patient_id))
        for cr in validated_client_refs or []:
            key = (str(cr["kind"]), int(cr["id"]))
            if key not in seen_r:
                seen_r.add(key)
                collected_r.append(AssistantSourceRef(kind=cr["kind"], id=cr["id"]))

        draft_patient_id: Optional[int] = None
        if not active_drafts:
            # Drafts existed when this request entered, then became inactive while waiting for lock;
            # resolve locally at zero quota / zero inference instead of falling through to provider/capacity.
            outcome_type = "answer"
            risk_level = "SAFE"
            msg_text = "تم إلغاء أو معالجة المسودة المعلقة بالفعل؛ لا توجد مسودة نشطة حالياً."
            turn_previews: List[AssistantActionDraftPreview] = []
            payload_data: Dict[str, Any] = {
                "action_state": "no_active_draft",
                "saved": False,
                "approved": False,
            }
        else:
            # Restrict to the latest active group or draft row so old stale steps don't pile up
            latest_group = active_drafts[0].group_id
            if latest_group:
                target_drafts = sorted(
                    [d for d in active_drafts if d.group_id == latest_group],
                    key=lambda d: d.step_index,
                )
            else:
                target_drafts = [active_drafts[0]]

            draft_previews = [build_draft_preview(d) for d in target_drafts]
            first_preview = draft_previews[0]
            draft_patient_id = first_preview.patient_id
            for d_row in target_drafts:
                if d_row.patient_id is not None and ("patient", d_row.patient_id) not in seen_r:
                    seen_r.add(("patient", d_row.patient_id))
                    collected_r.append(AssistantSourceRef(kind="patient", id=d_row.patient_id))

            if intent is True:
                # Confirm phrase NEVER executes domain writers in T020; keeps draft unsaved/unapproved
                outcome_type = "action_draft"
                risk_level = "CONFIRMATION_REQUIRED"
                msg_text = (
                    f"⚠️ هذا الإجراء ({first_preview.tool_name}) يتطلب تأكيداً صريحاً عبر بطاقة المعاينة؛ "
                    "التأكيد النصي لا ينفذ تعديلات تلقائياً ولم يتم حفظ أي بيانات."
                )
                turn_previews = draft_previews
                payload_data = ai_svc._build_action_preview_dict(
                    tool_name=first_preview.tool_name,
                    params=first_preview.parameters,
                    draft=first_preview,
                )
                payload_data["action_state"] = "pending_confirmation"
            else:
                for d_row in target_drafts:
                    d_row.state = "cancelled"
                    d_row.invalidated_at = now
                from backend.services.assistant_actions_service import (
                    _clear_legacy_state_manager_if_matching,
                )

                for d_row in target_drafts:
                    _clear_legacy_state_manager_if_matching(
                        self.effective_tenant_id, self.user_id, d_row.action_id
                    )
                outcome_type = "answer"
                risk_level = "SAFE"
                msg_text = "تم إلغاء المسودة المعلقة؛ لم يتم حفظ أي تعديل."
                turn_previews = []
                payload_data = {
                    "action_state": "cancelled",
                    "cancelled_draft_ids": [d.id for d in target_drafts],
                    "saved": False,
                    "approved": False,
                }

        trusted_refs = collected_r or None
        trusted_ref_dicts = [{"kind": r.kind, "id": r.id} for r in trusted_refs] if trusted_refs else None
        referenced_pids = extract_referenced_patient_ids(
            bound_patient_id=locked_conv.patient_id if locked_conv.kind == "patient" else None,
            resolved_patient_id=draft_patient_id,
            trusted_refs=trusted_refs,
        )

        request_id = str(uuid.uuid4())
        user_msg = store_assistant_message(
            self.db,
            conversation_id=locked_conv.id,
            tenant_id=self.effective_tenant_id,
            author="user",
            content=text_input,
            source_refs=validated_client_refs or None,
        )
        assistant_msg = store_assistant_message(
            self.db,
            conversation_id=locked_conv.id,
            tenant_id=self.effective_tenant_id,
            author="assistant",
            content=msg_text,
            source_refs=trusted_ref_dicts,
        )
        product_payload = {
            TURN_PAYLOAD_MARKER: True,
            "message": msg_text,
            "data": payload_data,
            "source_refs": trusted_ref_dicts,
            "referenced_patient_ids": referenced_pids,
        }
        payload_msg = store_assistant_message(
            self.db,
            conversation_id=locked_conv.id,
            tenant_id=self.effective_tenant_id,
            author="tool",
            content=json.dumps(product_payload, ensure_ascii=False),
            source_refs=trusted_ref_dicts,
        )
        await self.db.flush()

        locked_conv.version = int(locked_conv.version or 1) + 1
        locked_conv.last_message_at = now
        locked_conv.expires_at = default_conversation_expires_at()

        turn_result = AssistantTurnResult(
            request_id=request_id,
            client_request_id=raw_client_request_id or _display_client_request_id(run_client_req_id),
            conversation_id=locked_conv.id,
            conversation_version=locked_conv.version,
            request_status="committed",
            outcome_type=outcome_type,  # type: ignore[arg-type]
            replayed=False,
            success=True,
            message=msg_text,
            tool="response",
            risk_level=risk_level,
            user_message_id=user_msg.id,
            assistant_message_id=assistant_msg.id,
            action_drafts=turn_previews,
            source_refs=trusted_refs,
            data=payload_data,
        )
        receipt_refs = _turn_result_to_safe_receipt_refs(
            turn_result,
            request_fingerprint=req_fingerprint,
            operation="conversation_send",
            request_status="committed",
            patient_id=locked_conv.patient_id if locked_conv.kind == "patient" else draft_patient_id,
            tenant_id=self.effective_tenant_id,
            has_patient_scope=bool(referenced_pids),
            payload_message_id=payload_msg.id,
            referenced_patient_ids=referenced_pids,
        )
        run_row = AssistantRequestRun(
            id=request_id,
            tenant_id=self.effective_tenant_id,
            owner_user_id=self.user_id,
            conversation_id=locked_conv.id,
            client_request_id=run_client_req_id,
            provider_profile_id="local",
            limit_group="local",
            model_name="local",
            dispatch_state="succeeded",
            safe_error_code=None,
            execution_receipt_refs=receipt_refs,
            diagnostic_expires_at=default_diagnostic_expires_at(),
        )
        self.db.add(run_row)
        try:
            await self.db.commit()
        except IntegrityError:
            await self.db.rollback()
            await _bind_postgres_rls_context(
                self.db, tenant_id=self.effective_tenant_id, user_id=self.user_id
            )
            existing_run = (
                await self.db.execute(
                    select(AssistantRequestRun).where(
                        AssistantRequestRun.tenant_id == self.effective_tenant_id,
                        AssistantRequestRun.owner_user_id == self.user_id,
                        AssistantRequestRun.client_request_id == run_client_req_id,
                    )
                )
            ).scalars().first()
            if existing_run is not None:
                e_refs = (
                    existing_run.execution_receipt_refs
                    if isinstance(existing_run.execution_receipt_refs, dict)
                    else {}
                )
                if (
                    existing_run.conversation_id != locked_conv.id
                    or (e_refs.get("operation") is not None and e_refs.get("operation") != "conversation_send")
                    or (e_refs.get("request_fingerprint") is not None and e_refs.get("request_fingerprint") != req_fingerprint)
                ):
                    raise HTTPException(
                        status_code=409,
                        detail="Conflicting replay for client_request_id.",
                    )
                return await self._reconstruct_turn_from_run(
                    existing_run, conv=None, raw_client_request_id=raw_client_request_id
                )
            raise

        await ai_svc._log_safe_diagnostic(
            trace_id=trace_id or request_id,
            intent="local_confirm" if intent else "local_cancel",
            tool="response",
            model_used=None,
            execution_time_ms=0,
            tokens_in=0,
            tokens_out=0,
            status="SUCCESS",
            error_type=None,
            policy_check=True,
            scribe_mode=False,
        )
        return turn_result

    async def send_conversation_message(
        self,
        conversation_id: str,
        payload: ConversationSendRequest,
        *,
        trace_id: Optional[str] = None,
    ) -> AssistantTurnResult:
        """Execute a complete owner-scoped conversation turn using server history and T016-T019."""
        require_assistant_cipher()
        conv, bound_patient = await self._load_active_conversation(
            conversation_id,
            for_update=False,
            require_patient_visibility=True,
        )

        # Validate closed source_refs on input BEFORE any reservation or dispatch
        canonical_client_refs = await _validate_and_canonicalize_source_refs(
            self.db,
            current_user=self.user,
            tenant_id=self.effective_tenant_id,
            source_refs=payload.source_refs,
        )

        try:
            AIValidationLayer.validate_request(payload.text)
        except AIValidationError as exc:
            raise HTTPException(status_code=422, detail=exc.message) from exc

        run_client_req_id = normalize_run_client_request_id(
            payload.client_request_id, operation="conversation_send"
        )
        req_fingerprint = compute_turn_fingerprint(
            tenant_id=self.effective_tenant_id,
            user_id=self.user_id,
            conversation_id=conv.id,
            operation="conversation_send",
            text_value=payload.text,
            scribe_mode=payload.scribe_mode,
            source_refs=canonical_client_refs,
        )

        # Check durable idempotency BEFORE reserving quota or dispatching
        if payload.client_request_id:
            existing_run = (
                await self.db.execute(
                    select(AssistantRequestRun).where(
                        AssistantRequestRun.tenant_id == self.effective_tenant_id,
                        AssistantRequestRun.owner_user_id == self.user_id,
                        AssistantRequestRun.client_request_id == run_client_req_id,
                    )
                )
            ).scalars().first()
            if existing_run is not None:
                refs = (
                    existing_run.execution_receipt_refs
                    if isinstance(existing_run.execution_receipt_refs, dict)
                    else {}
                )
                stored_fp = refs.get("request_fingerprint")
                stored_op = refs.get("operation")
                if (
                    existing_run.conversation_id != conv.id
                    or (stored_op is not None and stored_op != "conversation_send")
                    or (stored_fp is not None and stored_fp != req_fingerprint)
                ):
                    raise HTTPException(
                        status_code=409,
                        detail="Conflicting replay for client_request_id.",
                    )
                return await self._reconstruct_turn_from_run(
                    existing_run,
                    conv=conv,
                    raw_client_request_id=payload.client_request_id,
                )

        # Zero-provider / zero-quota local handling for textual confirm/cancel on active drafts
        local_draft_turn = await self._try_handle_local_draft_confirm_or_cancel(
            conv=conv,
            text_input=payload.text,
            validated_client_refs=canonical_client_refs,
            raw_client_request_id=payload.client_request_id,
            run_client_req_id=run_client_req_id,
            req_fingerprint=req_fingerprint,
            trace_id=trace_id,
        )
        if local_draft_turn is not None:
            return local_draft_turn

        # Load server-stored encrypted history (never client history)
        server_history = await self._load_server_history(conv.id)

        from backend.services.ai_service import AIService

        ai_svc = AIService(self.db, self.user, system_bind=self.system_bind)
        return await ai_svc._execute_wired_turn(
            text_input=payload.text,
            conversation=conv,
            bound_patient=bound_patient,
            server_history=server_history,
            validated_client_refs=canonical_client_refs,
            client_request_id=payload.client_request_id,
            run_client_req_id=run_client_req_id,
            req_fingerprint=req_fingerprint,
            operation="conversation_send",
            scribe_mode=payload.scribe_mode,
            trace_id=trace_id,
        )


def turn_result_to_ai_query_response(
    turn: AssistantTurnResult, *, latency: float = 0.0
) -> AIQueryResponse:
    """Adapt an AssistantTurnResult into the legacy AIQueryResponse envelope."""
    data: Dict[str, Any] = dict(turn.data or {})
    data["request_id"] = turn.request_id
    data["request_status"] = turn.request_status
    data["outcome_type"] = turn.outcome_type
    data["replayed"] = turn.replayed
    if turn.conversation_id:
        data["conversation_id"] = turn.conversation_id
    if turn.user_message_id:
        data["user_message_id"] = turn.user_message_id
    if turn.assistant_message_id:
        data["assistant_message_id"] = turn.assistant_message_id
    if turn.clarification:
        data["clarification_needed"] = bool(turn.clarification.get("needed", True))
        if "candidates" in turn.clarification:
            data["candidates"] = turn.clarification["candidates"]
    if turn.action_drafts:
        first_draft = turn.action_drafts[0]
        data["required_confirmation"] = first_draft.state in {"collecting", "ready"}
        data["pending_tool"] = first_draft.tool_name
        data["draft_id"] = first_draft.draft_id
        data["action_id"] = first_draft.action_id
        data["draft_version"] = first_draft.version
        data["draft_state"] = first_draft.state
        data["policy_version"] = first_draft.policy_version
        data["patient_id"] = first_draft.patient_id
        data["patient_name"] = first_draft.patient_name
        data["care_session_id"] = first_draft.care_session_id
        data["expires_at"] = first_draft.expires_at.isoformat()
        data["confirmation_eligible"] = first_draft.confirmation_eligible
        if first_draft.confirmation_challenge:
            data["confirmation_challenge"] = first_draft.confirmation_challenge
        else:
            data.pop("confirmation_challenge", None)
        data["saved"] = bool(first_draft.saved)
        data["approved"] = bool(first_draft.approved)
        data["action_drafts"] = [d.model_dump(mode="json") for d in turn.action_drafts]
    if turn.source_refs:
        data["source_refs"] = [{"kind": r.kind, "id": r.id} for r in turn.source_refs]
    if turn.freshness:
        data["freshness"] = turn.freshness
    if turn.missing_data:
        data["missing_data"] = turn.missing_data

    return AIQueryResponse(
        success=turn.success,
        message=turn.message,
        tool=turn.tool,
        data=data,
        latency=latency,
        error=turn.error,
        risk_level=turn.risk_level,
        suggestions=turn.suggestions,
    )
