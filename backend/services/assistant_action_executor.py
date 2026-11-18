"""Composable transactional ActionExecutor and bounded receipt pipeline (T022 / Slice A05).

Responsibilities:
- Define the narrow `ActionWriterSpec` / `ActionWriterRegistry` contract requiring
  caller-session composability (`tx_mode="caller_session"`, `supports_commit_false=True`,
  `no_internal_commit=True`, `no_external_io=True`, `reviewed=True`).
- Keep `PRODUCTION_ACTION_WRITER_REGISTRY` empty and frozen in T022 so production
  confirmations remain `execution_deferred` until T023-T029 business writers are
  individually reviewed and registered.
- Reuse T021's authorization gate and established lock ordering
  (`AssistantConversation FOR UPDATE` -> `AssistantActionDraft FOR UPDATE`),
  claim once in PostgreSQL (`AssistantExecution(state="executing")`) and `flush()`
  BEFORE invoking any local writer.
- Guard the active `AsyncSession` with SQLAlchemy transaction listeners so any hidden
  internal `commit()` or `rollback()` inside a writer fails closed and rolls back.
- Commit domain effect and bounded content-free `AssistantExecution` receipt in the
  same PostgreSQL transaction; handle commit acknowledgement uncertainty via
  authorized fresh-session lookup or explicit ambiguity without auto-retry.
"""

from __future__ import annotations

import hashlib
import inspect
import logging
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from types import MappingProxyType
from typing import Any, Awaitable, Callable, Dict, Literal, Mapping, Optional

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy import event, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from backend import models
from backend.ai.executor import ToolExecutor
from backend.ai.tools.definitions import APPROVED_CATALOG_TOOL_NAMES
from backend.ai.tools.registry import tool_registry
from backend.core.security import DecryptionError, EncryptionError
from backend.models.assistant import (
    AssistantActionDraft,
    AssistantConversation,
    AssistantExecution,
    AssistantRequestRun,
    default_diagnostic_expires_at,
)
from backend.schemas.assistant_actions import (
    ActionConfirmResult,
    ActionDraftConfirmRequest,
)
from backend.services.ai_quota_service import AIQuotaService
from backend.services.assistant_conversations_service import (
    _bind_postgres_rls_context,
    _require_tenant_and_user,
)
from backend.services.assistant_storage import (
    compute_payload_digest,
    read_assistant_draft_parameters,
)
from backend.services.visibility_service import get_visibility_service

logger = logging.getLogger(__name__)

# Strict identity shape: positive 64-bit integer ID or lowercase canonical UUID only.
_STRICT_ENTITY_ID_RE = re.compile(
    r"^(?:[1-9][0-9]{0,18}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$"
)

TOOL_ALLOWED_ENTITY_TYPES: Mapping[str, frozenset[str]] = MappingProxyType(
    {
        "create_patient": frozenset({"patient"}),
        "create_appointment": frozenset({"appointment"}),
        "smart_book_appointment": frozenset({"appointment"}),
        "record_medical_note": frozenset({"medical_note", "care_session"}),
        "create_payment": frozenset({"payment", "invoice"}),
        "add_treatment_voice": frozenset({"treatment"}),
        "add_treatment": frozenset({"treatment"}),
        "update_tooth_status": frozenset({"tooth_status", "patient"}),
        "learn_clinic_info": frozenset({"knowledge_entry"}),
        "forget_info": frozenset({"knowledge_entry"}),
    }
)

ALLOWED_TARGET_ENTITY_TYPES: frozenset[str] = frozenset().union(*TOOL_ALLOWED_ENTITY_TYPES.values())

ALLOWED_EXECUTION_OUTCOME_CODES: frozenset[str] = frozenset(
    {
        "execution_succeeded",
        "execution_failed",
        "execution_in_progress",
        "execution_uncertain",
        "confirmation_validated_not_executed",
        "patient_created",
        "appointment_created",
        "medical_note_recorded",
        "payment_recorded",
        "treatment_added",
        "tooth_status_updated",
        "slot_conflict",
        "validation_rejected",
        "target_not_found",
        "target_conflict",
        "permission_denied",
        "writer_failed",
    }
)

ALLOWED_SAFE_ERROR_CODES: frozenset[str] = frozenset(
    {
        "execution_failed",
        "execution_uncertain",
        "commit_acknowledgement_uncertain",
        "prior_uncertain",
        "slot_conflict",
        "validation_rejected",
        "target_not_found",
        "target_conflict",
        "permission_denied",
        "writer_failed",
        "writer_contract_violation",
        "persistence_failed",
    }
)

_SQL_LEADING_COMMENT_RE = re.compile(r"^(?:\s|--[^\n]*\n|/\*[\s\S]*?\*/)+")
_FORBIDDEN_RAW_SQL_TX_RE = re.compile(
    r"^(?:COMMIT|END|ABORT|BEGIN|START\s+TRANSACTION|ROLLBACK(?!\s+TO\b))\b",
    re.IGNORECASE,
)


def _normalize_target_entity_type(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    return value if value in ALLOWED_TARGET_ENTITY_TYPES else None


def _normalize_target_entity_id(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    return value if _STRICT_ENTITY_ID_RE.match(value) else None


def _normalize_outcome_code(value: Optional[str], *, default: Optional[str]) -> Optional[str]:
    if value is not None and value in ALLOWED_EXECUTION_OUTCOME_CODES:
        return value
    return default


def _normalize_safe_error_code(value: Optional[str], *, default: Optional[str]) -> Optional[str]:
    if value is not None and value in ALLOWED_SAFE_ERROR_CODES:
        return value
    return default


class WriterContractError(ValueError):
    """Raised when a writer registration violates the composable transaction contract."""


class NonComposableWriterError(HTTPException):
    """Raised when a writer violates caller-session transaction boundaries at runtime."""

    def __init__(self, detail: str = "Action writer violated composable transaction contract.") -> None:
        super().__init__(status_code=500, detail=detail)


@dataclass(frozen=True)
class SupplierComposabilityEntry:
    """Audit entry for a T001 write supplier's transactional composability status."""

    tool_name: str
    supplier: str
    supports_commit_false: bool
    has_internal_commit: bool
    has_external_io: bool
    target_card: str
    notes: str


SUPPLIER_COMPOSABILITY_INVENTORY: Mapping[str, SupplierComposabilityEntry] = MappingProxyType(
    {
        "create_patient": SupplierComposabilityEntry(
            tool_name="create_patient",
            supplier="backend/services/patient_service.py:PatientService.create_patient",
            supports_commit_false=True,
            has_internal_commit=False,
            has_external_io=False,
            target_card="T023",
            notes="Supports commit=False via PatientService.create_patient(..., commit=False); wired in T023.",
        ),
        "create_appointment": SupplierComposabilityEntry(
            tool_name="create_appointment",
            supplier="backend/services/appointment_service.py:AppointmentService.create_appointment",
            supports_commit_false=False,
            has_internal_commit=True,
            has_external_io=False,
            target_card="T024",
            notes="Service commits at L85 and legacy AppointmentHandler commits at L425; T024 unifies with commit=False.",
        ),
        "smart_book_appointment": SupplierComposabilityEntry(
            tool_name="smart_book_appointment",
            supplier="backend/services/appointment_service.py:AppointmentService / AppointmentHandler",
            supports_commit_false=False,
            has_internal_commit=True,
            has_external_io=False,
            target_card="T024",
            notes="Legacy AppointmentHandler.smart_book_appointment commits at L289; T024 unifies canonically.",
        ),
        "record_medical_note": SupplierComposabilityEntry(
            tool_name="record_medical_note",
            supplier="backend/services/clinical_service.py:ClinicalService.record_medical_note",
            supports_commit_false=False,
            has_internal_commit=True,
            has_external_io=False,
            target_card="T025",
            notes="Currently commits at L117; T025 wires CareSession/addendum + commit=False.",
        ),
        "create_payment": SupplierComposabilityEntry(
            tool_name="create_payment",
            supplier="backend/services/billing_service.py:BillingService.create_payment",
            supports_commit_false=True,
            has_internal_commit=False,
            has_external_io=False,
            target_card="T026",
            notes="Supports commit=False -> billing_crud.create_payment; T026 defers post-commit cache/precompute.",
        ),
        "add_treatment_voice": SupplierComposabilityEntry(
            tool_name="add_treatment_voice",
            supplier="backend/services/clinical_service.py:ClinicalService.add_treatment",
            supports_commit_false=True,
            has_internal_commit=False,
            has_external_io=False,
            target_card="T027",
            notes="Supports commit=False (flushes & skips auto-tooth); legacy handler splits hidden payment in T027.",
        ),
        "add_treatment": SupplierComposabilityEntry(
            tool_name="add_treatment",
            supplier="backend/services/clinical_service.py:ClinicalService.add_treatment",
            supports_commit_false=True,
            has_internal_commit=False,
            has_external_io=False,
            target_card="T027",
            notes="Alias of add_treatment_voice; T027 handles canonical split.",
        ),
        "update_tooth_status": SupplierComposabilityEntry(
            tool_name="update_tooth_status",
            supplier="backend/crud/patient.py:update_tooth_status",
            supports_commit_false=False,
            has_internal_commit=True,
            has_external_io=False,
            target_card="T027",
            notes="Currently commits unconditionally at L227; T027 adds commit=False.",
        ),
        "learn_clinic_info": SupplierComposabilityEntry(
            tool_name="learn_clinic_info",
            supplier="backend/services/knowledge_service.py:KnowledgeService.learn_info",
            supports_commit_false=False,
            has_internal_commit=False,
            has_external_io=True,
            target_card="T027",
            notes="Writes to ChromaDB outside SQL transaction; non-composable until explicit boundary.",
        ),
        "forget_info": SupplierComposabilityEntry(
            tool_name="forget_info",
            supplier="backend/services/knowledge_service.py:KnowledgeService.forget_info",
            supports_commit_false=False,
            has_internal_commit=False,
            has_external_io=True,
            target_card="T027",
            notes="Deletes from ChromaDB outside SQL transaction; non-composable until explicit boundary.",
        ),
        "send_appointment_reminders": SupplierComposabilityEntry(
            tool_name="send_appointment_reminders",
            supplier="backend/ai/handlers/admin.py:AdminHandler.send_appointment_reminders",
            supports_commit_false=False,
            has_internal_commit=False,
            has_external_io=True,
            target_card="E04",
            notes="Unavailable external integration; disabled.",
        ),
        "send_whatsapp_message": SupplierComposabilityEntry(
            tool_name="send_whatsapp_message",
            supplier="backend/ai/handlers/admin.py:AdminHandler.send_whatsapp_message",
            supports_commit_false=False,
            has_internal_commit=False,
            has_external_io=True,
            target_card="E04",
            notes="Unavailable external integration; disabled.",
        ),
    }
)


def compute_idempotency_key_digest(idempotency_key: str) -> str:
    """Return deterministic SHA-256 hex digest of a validated idempotency key."""
    clean = str(idempotency_key or "").strip()
    if not clean:
        raise ValueError("idempotency_key must be non-empty.")
    return hashlib.sha256(clean.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ActionExecutionContext:
    """Authoritative, immutable execution context passed to a reviewed local writer."""

    db: AsyncSession
    user: models.User
    tenant_id: int
    user_id: int
    execution_id: str
    action_id: str
    draft_id: str
    draft_version: int
    tool_name: str
    tool_version: str
    payload_digest: str
    idempotency_key_digest: str
    patient: Optional[models.Patient]
    care_session: Optional[models.CareSession]
    patient_id: Optional[int]
    care_session_id: Optional[int]
    params: Mapping[str, Any]


class ActionWriteOutcome(BaseModel):
    """Strictly bounded content-free outcome returned by a reviewed composable writer."""

    model_config = ConfigDict(extra="forbid")

    state: Literal["succeeded", "failed"] = "succeeded"
    target_entity_type: Optional[str] = None
    target_entity_id: Optional[str] = None
    outcome_code: Optional[str] = None
    safe_error_code: Optional[str] = None

    @model_validator(mode="after")
    def _validate_bounded_fields(self) -> "ActionWriteOutcome":
        if self.target_entity_type is not None and self.target_entity_type not in ALLOWED_TARGET_ENTITY_TYPES:
            raise ValueError("target_entity_type is not in the closed receipt allowlist.")
        if self.target_entity_id is not None and not _STRICT_ENTITY_ID_RE.match(self.target_entity_id):
            raise ValueError("target_entity_id must be a positive integer ID or canonical lowercase UUID.")
        if self.outcome_code is not None and self.outcome_code not in ALLOWED_EXECUTION_OUTCOME_CODES:
            raise ValueError("outcome_code is not in the closed execution outcome allowlist.")
        if self.safe_error_code is not None and self.safe_error_code not in ALLOWED_SAFE_ERROR_CODES:
            raise ValueError("safe_error_code is not in the closed safe error code allowlist.")
        if self.state == "succeeded":
            if not self.target_entity_type or not self.target_entity_id:
                raise ValueError("Succeeded outcome must provide bounded target_entity_type and target_entity_id.")
            if self.safe_error_code is not None:
                raise ValueError("Succeeded outcome cannot carry safe_error_code.")
        else:
            if not self.safe_error_code:
                raise ValueError("Failed outcome must provide an allowlisted safe_error_code.")
            if self.target_entity_type is not None or self.target_entity_id is not None:
                raise ValueError("Failed outcome cannot carry target entity references.")
        return self


class ActionExecutionReceipt(BaseModel):
    """Bounded durable execution receipt projection (never leaks chat, params, or challenge)."""

    model_config = ConfigDict(extra="forbid")

    execution_id: str
    action_id: str
    draft_id: Optional[str] = None
    draft_version: int
    conversation_id: Optional[str] = None
    tool_name: str
    tool_version: str
    state: Literal["executing", "succeeded", "failed", "uncertain"]
    patient_id: Optional[int] = None
    care_session_id: Optional[int] = None
    target_entity_type: Optional[str] = None
    target_entity_id: Optional[str] = None
    outcome_code: Optional[str] = None
    safe_error_code: Optional[str] = None
    started_at: datetime
    completed_at: Optional[datetime] = None


ActionWriterHandler = Callable[[ActionExecutionContext], Awaitable[ActionWriteOutcome]]


@dataclass(frozen=True)
class ActionWriterSpec:
    """Reviewed composable writer registration contract."""

    tool_name: str
    writer_version: str
    handler: ActionWriterHandler
    tx_mode: str = "caller_session"
    supports_commit_false: bool = True
    no_internal_commit: bool = True
    no_external_io: bool = True
    reviewed: bool = True

    def validate_contract(self) -> None:
        defn = tool_registry.get_definition(self.tool_name)
        if defn is None or self.tool_name not in APPROVED_CATALOG_TOOL_NAMES or not defn.is_write:
            raise WriterContractError(
                f"Writer tool '{self.tool_name}' is not an approved catalog write tool."
            )
        if getattr(defn, "availability_status", "available") == "unavailable_external_integration":
            raise WriterContractError(
                f"Writer tool '{self.tool_name}' is an unavailable external integration."
            )
        if not isinstance(self.writer_version, str) or not self.writer_version.strip():
            raise WriterContractError("writer_version must be a non-empty string.")
        if self.tx_mode != "caller_session":
            raise WriterContractError(
                f"Writer '{self.tool_name}' tx_mode must be 'caller_session' (got {self.tx_mode!r})."
            )
        if self.supports_commit_false is not True:
            raise WriterContractError(f"Writer '{self.tool_name}' must support commit=False.")
        if self.no_internal_commit is not True:
            raise WriterContractError(f"Writer '{self.tool_name}' must forbid internal commit/rollback.")
        if self.no_external_io is not True:
            raise WriterContractError(f"Writer '{self.tool_name}' must forbid external network/LLM I/O.")
        if self.reviewed is not True:
            raise WriterContractError(f"Writer '{self.tool_name}' must be explicitly reviewed.")
        if not inspect.iscoroutinefunction(self.handler):
            raise WriterContractError(f"Writer '{self.tool_name}' handler must be an async coroutine.")


class ActionWriterRegistry:
    """Explicit opt-in registry for reviewed transaction-capable action writers."""

    def __init__(self, *, frozen: bool = False) -> None:
        self._writers: Dict[str, ActionWriterSpec] = {}
        self._frozen = frozen

    def register(self, spec: ActionWriterSpec) -> ActionWriterSpec:
        if self._frozen:
            raise WriterContractError("Production writer registry is frozen.")
        if not isinstance(spec, ActionWriterSpec):
            raise WriterContractError("Writer must be an ActionWriterSpec instance.")
        spec.validate_contract()
        if spec.tool_name in self._writers:
            raise WriterContractError(f"Writer already registered for '{spec.tool_name}'.")
        self._writers[spec.tool_name] = spec
        return spec

    def register_writer(
        self,
        *,
        tool_name: str,
        writer_version: str,
        handler: ActionWriterHandler,
        tx_mode: str = "caller_session",
        supports_commit_false: bool = True,
        no_internal_commit: bool = True,
        no_external_io: bool = True,
        reviewed: bool = True,
    ) -> ActionWriterSpec:
        spec = ActionWriterSpec(
            tool_name=tool_name,
            writer_version=writer_version,
            handler=handler,
            tx_mode=tx_mode,
            supports_commit_false=supports_commit_false,
            no_internal_commit=no_internal_commit,
            no_external_io=no_external_io,
            reviewed=reviewed,
        )
        return self.register(spec)

    def get(self, tool_name: str) -> Optional[ActionWriterSpec]:
        return self._writers.get(tool_name)

    def has_writer(self, tool_name: str) -> bool:
        return tool_name in self._writers

    def list_registered_tools(self) -> tuple[str, ...]:
        return tuple(sorted(self._writers.keys()))


async def _execute_create_patient_writer(ctx: ActionExecutionContext) -> ActionWriteOutcome:
    """Reviewed T023 composable writer for `create_patient` using `PatientService.create_patient(..., commit=False)`."""
    from datetime import date as _date
    from backend import schemas
    from backend.services.patient_service import PatientService

    params = dict(ctx.params or {})
    raw_name = str(params.get("patient_name") or "").strip()
    raw_phone = str(params.get("phone") or "").strip()
    raw_age = params.get("age")
    raw_dob = params.get("date_of_birth")

    parsed_dob = None
    if isinstance(raw_dob, str) and raw_dob.strip():
        try:
            parsed_dob = _date.fromisoformat(raw_dob.strip())
        except ValueError as exc:
            raise HTTPException(
                status_code=422, detail="Invalid date_of_birth parameter."
            ) from exc

    parsed_age: Optional[int] = None
    if raw_age is not None and raw_age != "":
        if isinstance(raw_age, bool):
            raise HTTPException(status_code=422, detail="Invalid age parameter.")
        try:
            parsed_age = int(raw_age)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail="Invalid age parameter.") from exc

    chief_complaint = (
        str(params["chief_complaint"]).strip()
        if isinstance(params.get("chief_complaint"), str) and params["chief_complaint"].strip()
        else None
    )
    user_notes = (
        str(params["notes"]).strip()
        if isinstance(params.get("notes"), str) and params["notes"].strip()
        else None
    )
    final_notes = ""
    if chief_complaint:
        final_notes += f"الشكوى الرئيسية: {chief_complaint}"
    if user_notes:
        if final_notes:
            final_notes += f" | ملاحظات: {user_notes}"
        else:
            final_notes = user_notes

    actor_role = str(getattr(ctx.user, "role", "") or "doctor").strip().lower()
    assigned_doctor_id = params.get("assigned_doctor_id")
    if assigned_doctor_id is not None:
        assigned_doctor_id = int(assigned_doctor_id)
    elif actor_role == "doctor":
        assigned_doctor_id = int(ctx.user_id)

    default_price_list_id = params.get("default_price_list_id")
    if default_price_list_id is not None:
        default_price_list_id = int(default_price_list_id)

    try:
        patient_create = schemas.PatientCreate(
            name=raw_name,
            phone=raw_phone,
            age=parsed_age if parsed_age is not None else 0,
            date_of_birth=parsed_dob,
            gender=params.get("gender") if params.get("gender") in ("male", "female") else None,
            email=params.get("email") or None,
            address=params.get("address") or None,
            medical_history=params.get("medical_history") or "",
            notes=final_notes,
            assigned_doctor_id=assigned_doctor_id,
            default_price_list_id=default_price_list_id,
        )
    except ValidationError as exc:
        raise HTTPException(
            status_code=422, detail="Patient registration parameters failed validation."
        ) from exc

    svc = PatientService(db=ctx.db, tenant_id=ctx.tenant_id)
    try:
        created = await svc.create_patient(
            patient_create,
            db=ctx.db,
            tenant_id=ctx.tenant_id,
            creator_role=actor_role,
            commit=False,
        )
    except PermissionError as exc:
        raise HTTPException(
            status_code=403,
            detail="Role is not allowed to register patients.",
        ) from exc
    except ValueError as exc:
        err_msg = str(exc)
        if "same name and phone already exists" in err_msg:
            raise HTTPException(
                status_code=409,
                detail="A patient with the same name and phone already exists.",
            ) from exc
        raise HTTPException(
            status_code=422,
            detail="Patient registration parameters failed domain validation.",
        ) from exc

    return ActionWriteOutcome(
        state="succeeded",
        target_entity_type="patient",
        target_entity_id=str(int(created.id)),
        outcome_code="patient_created",
    )


def _build_production_action_writer_registry() -> ActionWriterRegistry:
    reg = ActionWriterRegistry(frozen=False)
    reg.register_writer(
        tool_name="create_patient",
        writer_version="t023-v1",
        handler=_execute_create_patient_writer,
        tx_mode="caller_session",
        supports_commit_false=True,
        no_internal_commit=True,
        no_external_io=True,
        reviewed=True,
    )
    reg._frozen = True
    return reg


PRODUCTION_ACTION_WRITER_REGISTRY = _build_production_action_writer_registry()


def get_action_writer_registry() -> ActionWriterRegistry:
    """FastAPI dependency supplying the reviewed action writer registry."""
    return PRODUCTION_ACTION_WRITER_REGISTRY


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: Optional[datetime]) -> Optional[datetime]:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _message_for_execution_state(state: str, tool_name: str) -> str:
    if state == "succeeded":
        return f"تم تنفيذ وحفظ الإجراء ({tool_name}) بنجاح."
    if state == "executing":
        return f"الإجراء ({tool_name}) قيد التنفيذ حالياً؛ يرجى التحقق لاحقاً دون إعادة إرسال."
    if state == "failed":
        return f"تعذر إتمام تنفيذ الإجراء ({tool_name}) ولم يتم حفظ التعديل."
    return f"نتيجة حفظ الإجراء ({tool_name}) غير محسومة بعد انقطاع التأكيد؛ لن يُعاد التنفيذ تلقائياً."


class ActionExecutor:
    """Composable single-transaction executor & receipt verifier for confirmed action drafts."""

    def __init__(
        self,
        db: AsyncSession,
        current_user: models.User,
        *,
        tenant_id: Optional[int] = None,
        writer_registry: Optional[ActionWriterRegistry] = None,
        fresh_session_factory: Optional[Callable[[], Any]] = None,
    ) -> None:
        self.db = db
        self.user = current_user
        self.tenant_id, self.user_id = _require_tenant_and_user(current_user, tenant_id)
        self.writer_registry = writer_registry or PRODUCTION_ACTION_WRITER_REGISTRY
        self.fresh_session_factory = fresh_session_factory

    @staticmethod
    def _build_result_from_execution(
        exec_row: AssistantExecution,
        *,
        draft: Optional[AssistantActionDraft],
        idempotency_key: str,
        request_id: str,
        policy_version: str,
        replayed: bool,
    ) -> ActionConfirmResult:
        state = exec_row.state
        is_succeeded = state == "succeeded"
        is_approved = state in ("executing", "succeeded", "failed")
        outcome_map = {
            "succeeded": "execution_succeeded",
            "executing": "execution_in_progress",
            "failed": "execution_failed",
            "uncertain": "execution_uncertain",
        }
        default_outcome = outcome_map.get(state, "execution_uncertain")
        safe_outcome = (
            "execution_in_progress"
            if state == "executing"
            else _normalize_outcome_code(exec_row.outcome_code, default=default_outcome)
        )
        default_err = (
            "execution_failed"
            if state == "failed"
            else ("execution_uncertain" if state == "uncertain" else None)
        )
        safe_err = (
            None
            if state in ("succeeded", "executing")
            else _normalize_safe_error_code(exec_row.safe_error_code, default=default_err)
        )
        safe_entity_type = _normalize_target_entity_type(exec_row.target_entity_type) if is_succeeded else None
        safe_entity_id = (
            _normalize_target_entity_id(exec_row.target_entity_id)
            if (is_succeeded and safe_entity_type is not None)
            else None
        )
        return ActionConfirmResult(
            action_id=exec_row.action_id,
            draft_id=str(exec_row.draft_id or (draft.id if draft is not None else "")),
            conversation_id=str(exec_row.conversation_id or (draft.conversation_id if draft is not None else "")),
            tool_name=exec_row.tool_name,
            tool_version=exec_row.tool_version or "1",
            policy_version=policy_version,
            version=int(exec_row.draft_version),
            state=state,
            patient_id=exec_row.patient_id,
            care_session_id=exec_row.care_session_id,
            payload_digest=exec_row.payload_digest,
            confirmed=True,
            saved=is_succeeded,
            approved=is_approved,
            executed=is_succeeded,
            execution_status=state,
            outcome=safe_outcome or default_outcome,
            replayed=replayed,
            idempotency_key=idempotency_key,
            request_id=request_id,
            execution_id=exec_row.id,
            target_entity_type=safe_entity_type,
            target_entity_id=safe_entity_id,
            outcome_code=_normalize_outcome_code(exec_row.outcome_code, default=None),
            safe_error_code=safe_err,
            completed_at=_as_utc(exec_row.completed_at),
            message=_message_for_execution_state(state, exec_row.tool_name),
        )

    async def _revalidate_receipt_access(
        self,
        db: AsyncSession,
        *,
        exec_row: AssistantExecution,
        conv: Optional[AssistantConversation],
        target_draft: Optional[AssistantActionDraft],
        for_confirm_replay: bool,
    ) -> None:
        from backend.services.assistant_actions_service import (
            validate_action_target_and_authority,
        )

        if target_draft is not None and conv is not None:
            try:
                replay_params = read_assistant_draft_parameters(target_draft)
            except (EncryptionError, DecryptionError) as exc:
                raise HTTPException(
                    status_code=503, detail="Action draft parameters cannot be decrypted."
                ) from exc
            await validate_action_target_and_authority(
                db,
                current_user=self.user,
                tenant_id=self.tenant_id,
                conv=conv,
                tool_name=target_draft.tool_name,
                params=replay_params,
                patient_id=target_draft.patient_id,
                care_session_id=target_draft.care_session_id,
                require_complete=True,
                check_care_session_open=False,
                check_availability=False,
            )
        else:
            # Receipt exists even if conversation/draft was later purged: still enforce live RBAC,
            # commercial capability, and patient visibility.
            executor = ToolExecutor(db, self.user)
            chat_perm_err = executor._permission_error("response")
            if chat_perm_err:
                raise HTTPException(
                    status_code=403,
                    detail=chat_perm_err.get("message", "ليس لديك صلاحية استخدام المساعد الذكي."),
                )
            perm_err = executor._permission_error(exec_row.tool_name)
            if perm_err:
                raise HTTPException(
                    status_code=403,
                    detail=perm_err.get("message", "ليس لديك صلاحية الوصول إلى هذا الإجراء."),
                )
            cap_err = await executor._commercial_capability_error(exec_row.tool_name)
            if cap_err:
                raise HTTPException(
                    status_code=403,
                    detail=cap_err.get("message", "الخدمة غير متاحة وفق الباقة الحالية."),
                )

        # Also revalidate target patient visibility when the receipt created or points to a patient
        vis = get_visibility_service(db, self.user, self.tenant_id)
        if exec_row.patient_id is not None and not await vis.can_view_patient(int(exec_row.patient_id)):
            raise HTTPException(
                status_code=403,
                detail="Patient access is no longer available for this execution receipt.",
            )
        if exec_row.target_entity_type == "patient" and exec_row.target_entity_id:
            try:
                target_pid = int(exec_row.target_entity_id)
            except (TypeError, ValueError):
                target_pid = None
            if target_pid is not None and not await vis.can_view_patient(target_pid):
                raise HTTPException(
                    status_code=403,
                    detail="Patient access is no longer available for this execution receipt.",
                )

    async def _assert_root_transaction_ownership(self) -> Any:
        """Reject externally managed connections/savepoints before claiming or invoking a writer.

        `ActionExecutor` only guarantees durable `saved=True` acknowledgements when `self.db`
        owns a root PostgreSQL transaction backed by an `AsyncEngine` (not an externally joined
        `AsyncConnection` transaction or a pre-existing savepoint).
        """
        async_bind = getattr(self.db, "bind", None)
        if not isinstance(async_bind, AsyncEngine):
            raise HTTPException(
                status_code=500,
                detail="ActionExecutor requires an AsyncEngine-owned root session.",
            )
        sync_sess = self.db.sync_session
        if getattr(sync_sess, "join_transaction_mode", None) == "create_savepoint":
            raise HTTPException(
                status_code=500,
                detail="ActionExecutor cannot acknowledge durability inside an externally joined savepoint.",
            )
        if self.db.in_nested_transaction():
            raise HTTPException(
                status_code=500,
                detail="ActionExecutor cannot execute inside a pre-existing nested savepoint.",
            )
        async_conn = await self.db.connection()
        sync_conn = async_conn.sync_connection
        if sync_conn.in_nested_transaction():
            raise HTTPException(
                status_code=500,
                detail="ActionExecutor cannot execute when the active connection is already in a savepoint.",
            )
        return sync_conn

    @staticmethod
    def _is_forbidden_raw_sql_tx_statement(statement: str) -> bool:
        stripped = re.sub(r"'(?:''|[^'])*'", "''", str(statement or ""))
        for segment in stripped.split(";"):
            clean = _SQL_LEADING_COMMENT_RE.sub("", segment).lstrip()
            if clean and _FORBIDDEN_RAW_SQL_TX_RE.match(clean):
                return True
        return False

    async def _verify_writer_outcome_semantics(
        self,
        ctx: ActionExecutionContext,
        outcome: ActionWriteOutcome,
    ) -> None:
        """Validate closed-set entity type allowance and authoritative DB row ownership."""
        if outcome.state != "succeeded":
            return

        allowed_types = TOOL_ALLOWED_ENTITY_TYPES.get(ctx.tool_name, frozenset())
        if not outcome.target_entity_type or outcome.target_entity_type not in allowed_types:
            raise NonComposableWriterError(
                f"Action writer '{ctx.tool_name}' returned disallowed target_entity_type."
            )
        if not outcome.target_entity_id or not _STRICT_ENTITY_ID_RE.match(outcome.target_entity_id):
            raise NonComposableWriterError(
                f"Action writer '{ctx.tool_name}' returned invalid target_entity_id."
            )

        sql_models: Dict[str, tuple[Any, bool]] = {
            "patient": (models.Patient, False),
            "appointment": (models.Appointment, True),
            "payment": (models.Payment, True),
            "treatment": (models.Treatment, True),
            "care_session": (models.CareSession, True),
        }
        model_spec = sql_models.get(outcome.target_entity_type)
        if model_spec is None:
            return

        model_cls, has_patient_fk = model_spec
        try:
            int_id = int(outcome.target_entity_id)
        except (TypeError, ValueError) as exc:
            raise NonComposableWriterError(
                f"Action writer '{ctx.tool_name}' returned non-numeric ID for SQL entity."
            ) from exc

        stmt = select(model_cls.id).where(
            model_cls.id == int_id,
            model_cls.tenant_id == self.tenant_id,
        )
        if has_patient_fk and ctx.patient_id is not None:
            stmt = stmt.where(model_cls.patient_id == int(ctx.patient_id))
        elif outcome.target_entity_type == "patient" and ctx.patient_id is not None and int_id != int(ctx.patient_id):
            raise NonComposableWriterError(
                f"Action writer '{ctx.tool_name}' returned mismatched patient target_entity_id."
            )

        matched_id = (await self.db.execute(stmt)).scalar_one_or_none()
        if matched_id is None:
            raise NonComposableWriterError(
                f"Action writer '{ctx.tool_name}' returned an unverified target_entity_id."
            )

    async def _invoke_guarded_writer(
        self,
        writer: ActionWriterSpec,
        ctx: ActionExecutionContext,
    ) -> ActionWriteOutcome:
        """Invoke a reviewed writer inside a savepoint while guarding session, connection, and SQL boundaries.

        Scope of runtime isolation:
        - Intercepts supported SQLAlchemy `AsyncSession`/`Session`, `AsyncConnection`/`Connection`,
          and transaction-handle (`AsyncTransaction`/`RootTransaction`) commit/rollback/close/invalidate
          boundaries (`Connection` `commit`/`rollback` lifecycle events fire before DBAPI execution)
          plus raw SQL transaction statements (`COMMIT`, `END`, `ABORT`, `BEGIN`, `START TRANSACTION`,
          non-savepoint `ROLLBACK`) on the caller's active transaction connection.
        - Records any forbidden boundary attempt even if the writer catches the raised exception, so the
          attempted execution is discarded and rolled back cleanly.
        - Preserves executor-owned and nested savepoints (`begin_nested`, `SAVEPOINT`, `RELEASE`,
          `ROLLBACK TO`) and cleans up all hooks/listeners transaction-locally in `finally`.
        - Does not provide OS/process sandboxing against out-of-band DB engines, separate pools,
          or external HTTP/disk I/O; reviewed in-process writers are trusted under `ActionWriterSpec`
          (`tx_mode="caller_session"`, `supports_commit_false=True`, `no_internal_commit=True`,
          `no_external_io=True`, `reviewed=True`).
        """
        sync_sess = self.db.sync_session
        async_conn = await self.db.connection()
        sync_conn = async_conn.sync_connection
        guard_active = True
        root_rolled_back = False
        boundary_violation: Optional[str] = None

        def _deny_boundary(boundary: str) -> None:
            nonlocal boundary_violation
            if boundary_violation is None:
                boundary_violation = boundary
            raise NonComposableWriterError(
                f"Action writer '{writer.tool_name}' attempted forbidden {boundary} inside caller transaction."
            )

        def _on_before_commit(sess: Any) -> None:
            if guard_active and not sess.in_nested_transaction():
                _deny_boundary("session commit")

        def _on_after_rollback(sess: Any) -> None:
            nonlocal root_rolled_back
            if guard_active and not sess.in_transaction():
                root_rolled_back = True

        def _on_conn_commit(_conn: Any) -> None:
            if guard_active:
                _deny_boundary("connection root commit")

        def _on_conn_rollback(_conn: Any) -> None:
            if guard_active:
                _deny_boundary("connection root rollback")

        def _on_before_cursor_execute(
            conn: Any,
            cursor: Any,
            statement: str,
            parameters: Any,
            context: Any,
            executemany: bool,
        ) -> None:
            _ = (conn, cursor, parameters, context, executemany)
            if guard_active and self._is_forbidden_raw_sql_tx_statement(statement):
                _deny_boundary("raw SQL transaction statement")

        async def _guarded_async_tx_method(*_args: Any, **_kwargs: Any) -> None:
            _deny_boundary("AsyncSession lifecycle call")

        def _guarded_sync_session_tx_method(*_args: Any, **_kwargs: Any) -> None:
            _deny_boundary("Session lifecycle call")

        def _guarded_sync_conn_tx_method(*_args: Any, **_kwargs: Any) -> None:
            _deny_boundary("Connection lifecycle call")

        patches: list[tuple[Any, str, bool, Any, Any]] = [
            (self.db, "commit", "commit" in self.db.__dict__, self.db.__dict__.get("commit"), _guarded_async_tx_method),
            (self.db, "rollback", "rollback" in self.db.__dict__, self.db.__dict__.get("rollback"), _guarded_async_tx_method),
            (self.db, "close", "close" in self.db.__dict__, self.db.__dict__.get("close"), _guarded_async_tx_method),
            (sync_sess, "commit", "commit" in sync_sess.__dict__, sync_sess.__dict__.get("commit"), _guarded_sync_session_tx_method),
            (sync_sess, "rollback", "rollback" in sync_sess.__dict__, sync_sess.__dict__.get("rollback"), _guarded_sync_session_tx_method),
            (sync_sess, "close", "close" in sync_sess.__dict__, sync_sess.__dict__.get("close"), _guarded_sync_session_tx_method),
            (sync_conn, "commit", "commit" in sync_conn.__dict__, sync_conn.__dict__.get("commit"), _guarded_sync_conn_tx_method),
            (sync_conn, "rollback", "rollback" in sync_conn.__dict__, sync_conn.__dict__.get("rollback"), _guarded_sync_conn_tx_method),
            (sync_conn, "close", "close" in sync_conn.__dict__, sync_conn.__dict__.get("close"), _guarded_sync_conn_tx_method),
            (sync_conn, "invalidate", "invalidate" in sync_conn.__dict__, sync_conn.__dict__.get("invalidate"), _guarded_sync_conn_tx_method),
        ]

        event.listen(sync_sess, "before_commit", _on_before_commit)
        event.listen(sync_sess, "after_rollback", _on_after_rollback)
        event.listen(sync_conn, "commit", _on_conn_commit)
        event.listen(sync_conn, "rollback", _on_conn_rollback)
        event.listen(sync_conn, "before_cursor_execute", _on_before_cursor_execute)
        for target_obj, attr_name, _, _, replacement in patches:
            setattr(target_obj, attr_name, replacement)

        sp = None
        try:
            sp = await self.db.begin_nested()
            try:
                raw_outcome = await writer.handler(ctx)
                if boundary_violation is not None:
                    raise NonComposableWriterError(
                        f"Action writer '{writer.tool_name}' attempted forbidden {boundary_violation} inside caller transaction."
                    )
                if (
                    root_rolled_back
                    or not self.db.in_transaction()
                    or not sync_conn.in_transaction()
                    or sync_conn.closed
                    or sync_conn.invalidated
                ):
                    raise NonComposableWriterError(
                        f"Action writer '{writer.tool_name}' mutated or terminated the caller transaction."
                    )
                if isinstance(raw_outcome, ActionWriteOutcome):
                    try:
                        outcome = ActionWriteOutcome.model_validate(raw_outcome.model_dump())
                    except ValidationError:
                        raise HTTPException(
                            status_code=422,
                            detail="Action writer returned disallowed receipt metadata.",
                        ) from None
                elif isinstance(raw_outcome, dict):
                    try:
                        outcome = ActionWriteOutcome.model_validate(raw_outcome)
                    except ValidationError:
                        raise HTTPException(
                            status_code=422,
                            detail="Action writer returned disallowed receipt metadata.",
                        ) from None
                else:
                    raise NonComposableWriterError(
                        f"Action writer '{writer.tool_name}' returned an invalid outcome contract."
                    )
                await self._verify_writer_outcome_semantics(ctx, outcome)
                guard_active = False
                if outcome.state == "failed":
                    await sp.rollback()
                else:
                    await sp.commit()
                return outcome
            except Exception:
                guard_active = False
                if sp is not None and sp.is_active:
                    try:
                        await sp.rollback()
                    except Exception:
                        pass
                raise
        finally:
            guard_active = False
            for target_obj, attr_name, had_key, orig_val, _ in patches:
                if had_key:
                    setattr(target_obj, attr_name, orig_val)
                elif attr_name in target_obj.__dict__:
                    delattr(target_obj, attr_name)
            if event.contains(sync_conn, "before_cursor_execute", _on_before_cursor_execute):
                event.remove(sync_conn, "before_cursor_execute", _on_before_cursor_execute)
            if event.contains(sync_conn, "commit", _on_conn_commit):
                event.remove(sync_conn, "commit", _on_conn_commit)
            if event.contains(sync_conn, "rollback", _on_conn_rollback):
                event.remove(sync_conn, "rollback", _on_conn_rollback)
            if event.contains(sync_sess, "before_commit", _on_before_commit):
                event.remove(sync_sess, "before_commit", _on_before_commit)
            if event.contains(sync_sess, "after_rollback", _on_after_rollback):
                event.remove(sync_sess, "after_rollback", _on_after_rollback)

    async def _fresh_lookup_after_commit_uncertainty(
        self,
        *,
        draft_snapshot: Mapping[str, Any],
        key_digest: str,
        idempotency_key: str,
        policy_version: str,
        fallback_request_id: str,
    ) -> ActionConfirmResult:
        """Handle commit-acknowledgement ambiguity via a fresh authorized DB lookup, never auto-retrying."""
        action_id = str(draft_snapshot["action_id"])
        draft_id = str(draft_snapshot["draft_id"])
        conversation_id = str(draft_snapshot["conversation_id"])
        draft_version = int(draft_snapshot["version"])
        expected_payload_digest = str(draft_snapshot["payload_digest"])
        tool_name = str(draft_snapshot["tool_name"])
        tool_version = str(draft_snapshot["tool_version"])
        patient_id = draft_snapshot["patient_id"]
        care_session_id = draft_snapshot["care_session_id"]

        async def _query_in_session(lookup_db: AsyncSession) -> Optional[ActionConfirmResult]:
            await _bind_postgres_rls_context(
                lookup_db, tenant_id=self.tenant_id, user_id=self.user_id
            )
            exec_row = (
                await lookup_db.execute(
                    select(AssistantExecution).where(
                        AssistantExecution.tenant_id == self.tenant_id,
                        AssistantExecution.owner_user_id == self.user_id,
                        AssistantExecution.action_id == action_id,
                        AssistantExecution.draft_version == draft_version,
                        AssistantExecution.idempotency_key_digest == key_digest,
                    )
                )
            ).scalars().first()
            if exec_row is None or exec_row.state != "succeeded":
                return None
            if exec_row.payload_digest != expected_payload_digest:
                return None

            conv = (
                await lookup_db.execute(
                    select(AssistantConversation).where(
                        AssistantConversation.id == conversation_id,
                        AssistantConversation.tenant_id == self.tenant_id,
                        AssistantConversation.owner_user_id == self.user_id,
                    )
                )
            ).scalars().first()
            draft_row = (
                await lookup_db.execute(
                    select(AssistantActionDraft).where(
                        AssistantActionDraft.id == draft_id,
                        AssistantActionDraft.tenant_id == self.tenant_id,
                        AssistantActionDraft.owner_user_id == self.user_id,
                    )
                )
            ).scalars().first()
            await self._revalidate_receipt_access(
                lookup_db,
                exec_row=exec_row,
                conv=conv,
                target_draft=draft_row,
                for_confirm_replay=True,
            )
            return self._build_result_from_execution(
                exec_row,
                draft=draft_row,
                idempotency_key=idempotency_key,
                request_id=fallback_request_id,
                policy_version=policy_version,
                replayed=False,
            )

        try:
            if self.fresh_session_factory is not None:
                async with self.fresh_session_factory() as lookup_db:
                    verified = await _query_in_session(lookup_db)
                    if verified is not None:
                        return verified
            else:
                async_bind = getattr(self.db, "bind", None)
                if isinstance(async_bind, AsyncEngine):
                    async with AsyncSession(bind=async_bind, expire_on_commit=False) as lookup_db:
                        verified = await _query_in_session(lookup_db)
                        if verified is not None:
                            return verified
        except HTTPException:
            raise
        except Exception as lookup_exc:
            logger.warning(
                "Fresh lookup after commit uncertainty failed (%s) for action_id=%s",
                type(lookup_exc).__name__,
                action_id,
            )

        return ActionConfirmResult(
            action_id=action_id,
            draft_id=draft_id,
            conversation_id=conversation_id,
            tool_name=tool_name,
            tool_version=tool_version,
            policy_version=policy_version,
            version=draft_version,
            state="uncertain",
            patient_id=patient_id,
            care_session_id=care_session_id,
            payload_digest=expected_payload_digest,
            confirmed=True,
            saved=False,
            approved=False,
            executed=False,
            execution_status="uncertain",
            outcome="execution_uncertain",
            replayed=False,
            idempotency_key=idempotency_key,
            request_id=fallback_request_id,
            execution_id=None,
            safe_error_code="commit_acknowledgement_uncertain",
            message=_message_for_execution_state("uncertain", tool_name),
        )

    async def execute_confirmed_action(
        self,
        action_or_draft_id: str,
        payload: ActionDraftConfirmRequest,
        *,
        header_idempotency_key: Optional[str] = None,
        trace_id: Optional[str] = None,
        now: Optional[datetime] = None,
    ) -> ActionConfirmResult:
        """Validate, lock, claim once in PostgreSQL, run reviewed writer, and commit receipt atomically."""
        _ = trace_id
        from backend.services.assistant_actions_service import (
            AssistantActionsService,
            _normalize_action_run_id,
            _require_cipher,
            compute_tool_policy_version,
            validate_action_target_and_authority,
            verify_action_challenge,
        )

        if header_idempotency_key and header_idempotency_key.strip() != payload.idempotency_key:
            raise HTTPException(
                status_code=409, detail="Conflicting idempotency key between header and body."
            )

        await self._assert_root_transaction_ownership()

        cipher = _require_cipher()
        actions_svc = AssistantActionsService(
            self.db,
            self.user,
            tenant_id=self.tenant_id,
            writer_registry=self.writer_registry,
            fresh_session_factory=self.fresh_session_factory,
        )
        conv_id, action_id, matched_specific_draft = await actions_svc._discover_action_identity(
            action_or_draft_id
        )
        conv, action_drafts = await actions_svc._lock_conversation_and_drafts(
            conversation_id=conv_id, action_id=action_id, for_update=True
        )
        check_now = _as_utc(now) or _utcnow()
        latest = action_drafts[0]
        key_digest = compute_idempotency_key_digest(payload.idempotency_key)
        run_client_req_id = _normalize_action_run_id(payload.idempotency_key)
        confirm_fp = AssistantActionsService._confirm_fingerprint(
            tenant_id=self.tenant_id,
            user_id=self.user_id,
            action_id=action_id,
            version=payload.version,
            challenge=payload.challenge,
        )

        # Inspect existing execution rows by BOTH idempotency_key_digest and (action_id, draft_version)
        exec_rows = list(
            (
                await self.db.execute(
                    select(AssistantExecution)
                    .where(
                        AssistantExecution.tenant_id == self.tenant_id,
                        AssistantExecution.owner_user_id == self.user_id,
                        or_(
                            AssistantExecution.idempotency_key_digest == key_digest,
                            (
                                (AssistantExecution.action_id == action_id)
                                & (AssistantExecution.draft_version == int(payload.version))
                            ),
                        ),
                    )
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            ).scalars().all()
        )
        exec_by_key = next((e for e in exec_rows if e.idempotency_key_digest == key_digest), None)
        exec_by_identity = next(
            (
                e
                for e in exec_rows
                if e.action_id == action_id and int(e.draft_version) == int(payload.version)
            ),
            None,
        )

        existing_run = (
            await self.db.execute(
                select(AssistantRequestRun)
                .where(
                    AssistantRequestRun.tenant_id == self.tenant_id,
                    AssistantRequestRun.owner_user_id == self.user_id,
                    AssistantRequestRun.client_request_id == run_client_req_id,
                )
                .execution_options(populate_existing=True)
            )
        ).scalars().first()

        # 1. Existing execution matching idempotency_key_digest -> verify exact identity & replay truthfully
        if exec_by_key is not None:
            target_draft = next(
                (d for d in action_drafts if int(d.version) == int(payload.version)),
                None,
            )
            if (
                exec_by_key.action_id != action_id
                or int(exec_by_key.draft_version) != int(payload.version)
                or target_draft is None
                or exec_by_key.payload_digest != target_draft.payload_digest
                or (matched_specific_draft and target_draft.id != action_or_draft_id)
            ):
                raise HTTPException(
                    status_code=409,
                    detail="Conflicting replay for idempotency_key.",
                )
            verify_action_challenge(
                challenge=payload.challenge,
                draft=target_draft,
                tenant_id=self.tenant_id,
                owner_user_id=self.user_id,
                expected_version=payload.version,
                now=check_now,
                cipher=cipher,
                check_expiry=False,
            )
            await self._revalidate_receipt_access(
                self.db,
                exec_row=exec_by_key,
                conv=conv,
                target_draft=target_draft,
                for_confirm_replay=True,
            )
            return self._build_result_from_execution(
                exec_by_key,
                draft=target_draft,
                idempotency_key=payload.idempotency_key,
                request_id=existing_run.id if existing_run is not None else exec_by_key.id,
                policy_version=compute_tool_policy_version(target_draft.tool_name),
                replayed=True,
            )

        # 2. Existing AssistantRequestRun with this idempotency_key (e.g. T021 deferred or cancel)
        if existing_run is not None:
            refs = (
                existing_run.execution_receipt_refs
                if isinstance(existing_run.execution_receipt_refs, dict)
                else {}
            )
            if (
                refs.get("operation") != "action_confirm"
                or refs.get("action_id") != action_id
                or refs.get("draft_version") != int(payload.version)
                or refs.get("request_fingerprint") != confirm_fp
            ):
                raise HTTPException(
                    status_code=409,
                    detail="Conflicting replay for idempotency_key.",
                )
            target_row = next(
                (d for d in action_drafts if int(d.version) == int(payload.version)),
                latest,
            )
            verify_action_challenge(
                challenge=payload.challenge,
                draft=target_row,
                tenant_id=self.tenant_id,
                owner_user_id=self.user_id,
                expected_version=payload.version,
                now=check_now,
                cipher=cipher,
                check_expiry=False,
            )
            try:
                replay_params = read_assistant_draft_parameters(target_row, cipher=cipher)
            except (EncryptionError, DecryptionError) as exc:
                raise HTTPException(
                    status_code=503, detail="Action draft parameters cannot be decrypted."
                ) from exc
            await validate_action_target_and_authority(
                self.db,
                current_user=self.user,
                tenant_id=self.tenant_id,
                conv=conv,
                tool_name=target_row.tool_name,
                params=replay_params,
                patient_id=target_row.patient_id,
                care_session_id=target_row.care_session_id,
                require_complete=True,
                check_care_session_open=False,
            )
            return ActionConfirmResult(
                action_id=action_id,
                draft_id=str(refs.get("draft_id") or target_row.id),
                conversation_id=conv.id,
                tool_name=target_row.tool_name,
                tool_version=target_row.tool_version or "1",
                policy_version=str(
                    refs.get("policy_version") or compute_tool_policy_version(target_row.tool_name)
                ),
                version=int(payload.version),
                state=target_row.state,
                patient_id=target_row.patient_id,
                care_session_id=target_row.care_session_id,
                payload_digest=target_row.payload_digest,
                confirmed=True,
                saved=False,
                approved=False,
                executed=False,
                execution_status="execution_deferred",
                outcome="confirmation_validated_not_executed",
                replayed=True,
                idempotency_key=payload.idempotency_key,
                request_id=existing_run.id,
                message=(
                    f"تم التحقق من تأكيد المسودة ({target_row.tool_name})؛ "
                    "منفذ التنفيذ الآمن غير مفعّل بعد ولم يتم حفظ أي تعديل."
                ),
            )

        # 3. Different idempotency_key targeting an already-claimed (action_id, version) -> 409 fail closed
        if exec_by_identity is not None:
            raise HTTPException(
                status_code=409,
                detail=f"Action draft version is already '{exec_by_identity.state}' under another request.",
            )

        # 4. Fresh execution requires a registered, reviewed composable writer
        writer = self.writer_registry.get(latest.tool_name)
        if writer is None:
            raise HTTPException(
                status_code=409,
                detail=f"No reviewed transaction-capable writer is registered for '{latest.tool_name}'.",
            )
        try:
            writer.validate_contract()
        except WriterContractError as exc:
            raise NonComposableWriterError(str(exc)) from exc

        # 5. Full T021 confirmation gate under held Conversation -> Drafts locks
        _, validated_draft, validated, _, _ = await actions_svc._validate_locked_draft_for_confirmation(
            action_or_draft_id=action_or_draft_id,
            payload=payload,
            conv=conv,
            action_drafts=action_drafts,
            matched_specific_draft=matched_specific_draft,
            now=check_now,
            cipher=cipher,
        )

        # Re-check payload digest defensively before claim
        if compute_payload_digest(validated.params) != validated_draft.payload_digest:
            raise HTTPException(
                status_code=409, detail="Action draft payload digest verification failed."
            )

        claim_now = _utcnow()
        execution_id = str(uuid.uuid4())
        request_id = str(uuid.uuid4())
        policy_ver = compute_tool_policy_version(validated_draft.tool_name)

        exec_row = AssistantExecution(
            id=execution_id,
            tenant_id=self.tenant_id,
            owner_user_id=self.user_id,
            conversation_id=conv.id,
            draft_id=validated_draft.id,
            action_id=validated_draft.action_id,
            draft_version=int(validated_draft.version),
            group_id=validated_draft.group_id,
            depends_on_action_id=validated_draft.depends_on_action_id,
            tool_name=validated_draft.tool_name,
            tool_version=validated_draft.tool_version or "1",
            idempotency_key_digest=key_digest,
            payload_digest=validated_draft.payload_digest,
            state="executing",
            patient_id=validated.patient_id,
            care_session_id=validated.care_session_id,
            started_at=claim_now,
        )
        validated_draft.state = "executing"
        validated_draft.confirmed_at = claim_now
        self.db.add(exec_row)

        # 6. Flush exclusive claim BEFORE invoking local domain writer
        try:
            await self.db.flush()
        except IntegrityError as exc:
            await self.db.rollback()
            await _bind_postgres_rls_context(
                self.db, tenant_id=self.tenant_id, user_id=self.user_id
            )
            raise HTTPException(
                status_code=409,
                detail="Action draft execution claim conflicted with an existing execution.",
            ) from exc
        except Exception:
            await self.db.rollback()
            await _bind_postgres_rls_context(
                self.db, tenant_id=self.tenant_id, user_id=self.user_id
            )
            raise

        # 7. Execute reviewed writer on the same transaction session (with commit/rollback guard)
        exec_ctx = ActionExecutionContext(
            db=self.db,
            user=self.user,
            tenant_id=self.tenant_id,
            user_id=self.user_id,
            execution_id=execution_id,
            action_id=validated_draft.action_id,
            draft_id=validated_draft.id,
            draft_version=int(validated_draft.version),
            tool_name=validated_draft.tool_name,
            tool_version=validated_draft.tool_version or "1",
            payload_digest=validated_draft.payload_digest,
            idempotency_key_digest=key_digest,
            patient=validated.patient,
            care_session=validated.care_session,
            patient_id=validated.patient_id,
            care_session_id=validated.care_session_id,
            params=MappingProxyType(dict(validated.params)),
        )
        try:
            outcome = await self._invoke_guarded_writer(writer, exec_ctx)
        except Exception:
            try:
                await self.db.rollback()
                await _bind_postgres_rls_context(
                    self.db, tenant_id=self.tenant_id, user_id=self.user_id
                )
            except Exception:
                pass
            raise

        # 8. Update bounded receipt, draft state, and content-free run record in SAME transaction
        completed_now = _utcnow()
        if completed_now < claim_now:
            completed_now = claim_now

        if outcome.state == "failed":
            exec_row.state = "failed"
            exec_row.target_entity_type = None
            exec_row.target_entity_id = None
            exec_row.outcome_code = (
                _normalize_outcome_code(outcome.outcome_code, default="execution_failed")
                or "execution_failed"
            )
            exec_row.safe_error_code = (
                _normalize_safe_error_code(outcome.safe_error_code, default="execution_failed")
                or "execution_failed"
            )
            exec_row.completed_at = completed_now
            validated_draft.state = "failed"
            run_dispatch_state = "failed"
            run_exec_status = "failed"
            run_outcome = exec_row.outcome_code
            is_saved = False
            is_executed = False
        else:
            exec_row.state = "succeeded"
            exec_row.target_entity_type = _normalize_target_entity_type(outcome.target_entity_type)
            exec_row.target_entity_id = _normalize_target_entity_id(outcome.target_entity_id)
            if not exec_row.target_entity_type or not exec_row.target_entity_id:
                raise NonComposableWriterError(
                    "Action writer succeeded without verified allowlisted target entity ref."
                )
            exec_row.outcome_code = (
                _normalize_outcome_code(outcome.outcome_code, default="execution_succeeded")
                or "execution_succeeded"
            )
            exec_row.safe_error_code = None
            exec_row.completed_at = completed_now
            if exec_row.target_entity_type == "patient" and exec_row.patient_id is None:
                try:
                    exec_row.patient_id = int(exec_row.target_entity_id)
                except (TypeError, ValueError):
                    pass
            validated_draft.state = "succeeded"
            run_dispatch_state = "succeeded"
            run_exec_status = "succeeded"
            run_outcome = exec_row.outcome_code
            is_saved = True
            is_executed = True

        receipt_refs: Dict[str, Any] = {
            "version": 1,
            "operation": "action_confirm",
            "action_id": validated_draft.action_id,
            "draft_id": validated_draft.id,
            "draft_version": int(validated_draft.version),
            "execution_id": execution_id,
            "tool": AIQuotaService._safe_tool(validated_draft.tool_name),
            "tool_version": validated_draft.tool_version or "1",
            "policy_version": policy_ver,
            "payload_digest": validated_draft.payload_digest,
            "request_fingerprint": confirm_fp,
            "execution_status": run_exec_status,
            "outcome": run_outcome,
            "target_entity_type": exec_row.target_entity_type,
            "target_entity_id": exec_row.target_entity_id,
            "saved": is_saved,
            "executed": is_executed,
        }
        scope_pid = (
            validated.patient_id
            if validated.patient_id is not None
            else exec_row.patient_id
        )
        if scope_pid is not None:
            receipt_refs["patient_scope_digest"] = AIQuotaService.patient_scope_digest(
                self.tenant_id, int(scope_pid)
            )

        run_row = AssistantRequestRun(
            id=request_id,
            tenant_id=self.tenant_id,
            owner_user_id=self.user_id,
            conversation_id=conv.id,
            client_request_id=run_client_req_id,
            provider_profile_id="local",
            limit_group="local",
            model_name="local",
            dispatch_state=run_dispatch_state,
            safe_error_code=exec_row.safe_error_code,
            execution_receipt_refs=receipt_refs,
            diagnostic_expires_at=default_diagnostic_expires_at(),
        )
        self.db.add(run_row)

        try:
            await self.db.flush()
        except Exception:
            await self.db.rollback()
            await _bind_postgres_rls_context(
                self.db, tenant_id=self.tenant_id, user_id=self.user_id
            )
            raise

        draft_snapshot = {
            "action_id": validated_draft.action_id,
            "draft_id": validated_draft.id,
            "conversation_id": validated_draft.conversation_id,
            "tool_name": validated_draft.tool_name,
            "tool_version": validated_draft.tool_version or "1",
            "version": int(validated_draft.version),
            "patient_id": validated_draft.patient_id,
            "care_session_id": validated_draft.care_session_id,
            "payload_digest": validated_draft.payload_digest,
        }

        # 9. Commit domain write + receipt atomically; verify root Connection commit event fired
        root_commit_verified = False
        sync_conn = (await self.db.connection()).sync_connection

        def _on_root_commit(conn: Any) -> None:
            nonlocal root_commit_verified
            if not conn.in_nested_transaction():
                root_commit_verified = True

        event.listen(sync_conn, "commit", _on_root_commit)
        try:
            try:
                await self.db.commit()
            finally:
                if event.contains(sync_conn, "commit", _on_root_commit):
                    event.remove(sync_conn, "commit", _on_root_commit)
        except IntegrityError as exc:
            await self.db.rollback()
            await _bind_postgres_rls_context(
                self.db, tenant_id=self.tenant_id, user_id=self.user_id
            )
            raise HTTPException(
                status_code=409,
                detail="Action draft execution conflicted during commit.",
            ) from exc
        except Exception as commit_exc:
            logger.warning(
                "Commit acknowledgement uncertainty for action_id=%s (%s)",
                draft_snapshot["action_id"],
                type(commit_exc).__name__,
            )
            try:
                await self.db.rollback()
            except Exception:
                pass
            return await self._fresh_lookup_after_commit_uncertainty(
                draft_snapshot=draft_snapshot,
                key_digest=key_digest,
                idempotency_key=payload.idempotency_key,
                policy_version=policy_ver,
                fallback_request_id=request_id,
            )

        if not root_commit_verified:
            logger.warning(
                "Root transaction commit event was not observed after commit() for action_id=%s",
                draft_snapshot["action_id"],
            )
            return await self._fresh_lookup_after_commit_uncertainty(
                draft_snapshot=draft_snapshot,
                key_digest=key_digest,
                idempotency_key=payload.idempotency_key,
                policy_version=policy_ver,
                fallback_request_id=request_id,
            )

        return self._build_result_from_execution(
            exec_row,
            draft=validated_draft,
            idempotency_key=payload.idempotency_key,
            request_id=request_id,
            policy_version=policy_ver,
            replayed=False,
        )

    async def get_execution_receipt(
        self,
        *,
        action_id: Optional[str] = None,
        draft_version: Optional[int] = None,
        idempotency_key: Optional[str] = None,
    ) -> ActionExecutionReceipt:
        """Read a bounded durable execution receipt after live ownership, RBAC, and visibility checks."""
        if not idempotency_key and (not action_id or draft_version is None):
            raise HTTPException(
                status_code=422,
                detail="Either idempotency_key or (action_id, draft_version) is required.",
            )
        await _bind_postgres_rls_context(
            self.db, tenant_id=self.tenant_id, user_id=self.user_id
        )
        stmt = select(AssistantExecution).where(
            AssistantExecution.tenant_id == self.tenant_id,
            AssistantExecution.owner_user_id == self.user_id,
        )
        if idempotency_key is not None:
            stmt = stmt.where(
                AssistantExecution.idempotency_key_digest
                == compute_idempotency_key_digest(idempotency_key)
            )
        if action_id is not None:
            stmt = stmt.where(AssistantExecution.action_id == action_id)
        if draft_version is not None:
            stmt = stmt.where(AssistantExecution.draft_version == int(draft_version))

        exec_row = (await self.db.execute(stmt)).scalars().first()
        if exec_row is None:
            raise HTTPException(status_code=404, detail="Execution receipt not found")

        conv = None
        draft_row = None
        if exec_row.conversation_id and exec_row.draft_id:
            conv = (
                await self.db.execute(
                    select(AssistantConversation).where(
                        AssistantConversation.id == exec_row.conversation_id,
                        AssistantConversation.tenant_id == self.tenant_id,
                        AssistantConversation.owner_user_id == self.user_id,
                        AssistantConversation.deleted_at.is_(None),
                    )
                )
            ).scalars().first()
            if conv is not None:
                draft_row = (
                    await self.db.execute(
                        select(AssistantActionDraft).where(
                            AssistantActionDraft.id == exec_row.draft_id,
                            AssistantActionDraft.tenant_id == self.tenant_id,
                            AssistantActionDraft.owner_user_id == self.user_id,
                        )
                    )
                ).scalars().first()

        await self._revalidate_receipt_access(
            self.db,
            exec_row=exec_row,
            conv=conv,
            target_draft=draft_row,
            for_confirm_replay=False,
        )
        is_succeeded = exec_row.state == "succeeded"
        safe_entity_type = (
            _normalize_target_entity_type(exec_row.target_entity_type) if is_succeeded else None
        )
        safe_entity_id = (
            _normalize_target_entity_id(exec_row.target_entity_id)
            if (is_succeeded and safe_entity_type is not None)
            else None
        )
        default_err = (
            "execution_failed"
            if exec_row.state == "failed"
            else ("execution_uncertain" if exec_row.state == "uncertain" else None)
        )
        return ActionExecutionReceipt(
            execution_id=exec_row.id,
            action_id=exec_row.action_id,
            draft_id=exec_row.draft_id,
            draft_version=int(exec_row.draft_version),
            conversation_id=exec_row.conversation_id,
            tool_name=exec_row.tool_name,
            tool_version=exec_row.tool_version or "1",
            state=exec_row.state,  # type: ignore[arg-type]
            patient_id=exec_row.patient_id,
            care_session_id=exec_row.care_session_id,
            target_entity_type=safe_entity_type,
            target_entity_id=safe_entity_id,
            outcome_code=_normalize_outcome_code(exec_row.outcome_code, default=None),
            safe_error_code=(
                None
                if exec_row.state in ("succeeded", "executing")
                else _normalize_safe_error_code(exec_row.safe_error_code, default=default_err)
            ),
            started_at=_as_utc(exec_row.started_at) or exec_row.started_at,
            completed_at=_as_utc(exec_row.completed_at),
        )
