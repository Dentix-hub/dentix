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

import asyncio
import hashlib
import inspect
import logging
import re
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from types import MappingProxyType
from typing import Any, AsyncIterator, Awaitable, Callable, Dict, List, Literal, Mapping, Optional

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy import event, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from sqlalchemy.orm import selectinload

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
from backend.services.assistant_rollout_service import (
    evaluate_assistant_emergency_block,
    raise_assistant_rollout_http_error,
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
        "knowledge_learned",
        "knowledge_forgotten",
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
        "unavailable_persistence",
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
            supplier="backend/crud/appointment.py:create_appointment",
            supports_commit_false=True,
            has_internal_commit=False,
            has_external_io=False,
            target_card="T024",
            notes="Supports commit=False via crud.appointment.create_appointment(..., commit=False); wired in T024 with deferred post-commit cache/precompute hooks.",
        ),
        "smart_book_appointment": SupplierComposabilityEntry(
            tool_name="smart_book_appointment",
            supplier="backend/crud/appointment.py:create_appointment",
            supports_commit_false=True,
            has_internal_commit=False,
            has_external_io=False,
            target_card="T024",
            notes="Unified with create_appointment via crud.appointment.create_appointment(..., commit=False) in T024; legacy handler direct write disabled.",
        ),
        "record_medical_note": SupplierComposabilityEntry(
            tool_name="record_medical_note",
            supplier=(
                "backend/services/care_session_service.py:CareSessionService "
                "& backend/services/clinical_service.py:ClinicalService.record_medical_note"
            ),
            supports_commit_false=True,
            has_internal_commit=False,
            has_external_io=False,
            target_card="T025",
            notes="Unified in T025 across session note, procedure note, addendum, and patient_file via commit=False and shared locks.",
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
            supplier="backend/services/treatment_service.py:TreatmentService.create_treatment",
            supports_commit_false=True,
            has_internal_commit=False,
            has_external_io=False,
            target_card="T027",
            notes="Unified in T027 via TreatmentService.create_treatment(..., commit=False); legacy handler sealed and paid_amount separated.",
        ),
        "add_treatment": SupplierComposabilityEntry(
            tool_name="add_treatment",
            supplier="backend/services/treatment_service.py:TreatmentService.create_treatment",
            supports_commit_false=True,
            has_internal_commit=False,
            has_external_io=False,
            target_card="T027",
            notes="Alias of add_treatment_voice unified in T027 via TreatmentService.create_treatment(..., commit=False).",
        ),
        "update_tooth_status": SupplierComposabilityEntry(
            tool_name="update_tooth_status",
            supplier="backend/crud/patient.py:update_tooth_status",
            supports_commit_false=True,
            has_internal_commit=False,
            has_external_io=False,
            target_card="T027",
            notes="Wired in T027 via crud.patient.update_tooth_status(..., commit=False) with per-tooth advisory + row lock.",
        ),
        "learn_clinic_info": SupplierComposabilityEntry(
            tool_name="learn_clinic_info",
            supplier="backend/services/knowledge_service.py:KnowledgeService.learn_info",
            supports_commit_false=False,
            has_internal_commit=False,
            has_external_io=True,
            target_card="T028",
            notes=(
                "Audited two-phase seam (tx_mode='external_two_phase'): durable PostgreSQL claim "
                "+ deterministic UUIDv5 ChromaDB PersistentClient write + read-back verification "
                "+ PG receipt reconciliation; does not claim PostgreSQL root-tx atomicity."
            ),
        ),
        "forget_info": SupplierComposabilityEntry(
            tool_name="forget_info",
            supplier="backend/services/knowledge_service.py:KnowledgeService.forget_info",
            supports_commit_false=False,
            has_internal_commit=False,
            has_external_io=True,
            target_card="T028",
            notes=(
                "Audited two-phase seam (tx_mode='external_two_phase'): snapshot-digest/ownership-bound "
                "PostgreSQL claim + tenant-scoped ChromaDB delete + read-back verification + PG receipt "
                "reconciliation; never replays deletion or re-deletes replacements."
            ),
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
    post_commit_hooks: Optional[List[Callable[[], Any]]] = None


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
        if self.tx_mode == "external_two_phase":
            if self.tool_name not in {"learn_clinic_info", "forget_info"}:
                raise WriterContractError(
                    f"Writer '{self.tool_name}' is not authorized for 'external_two_phase' mode."
                )
            if self.supports_commit_false is not False:
                raise WriterContractError(
                    f"External two-phase writer '{self.tool_name}' must declare supports_commit_false=False."
                )
            if self.no_internal_commit is not False:
                raise WriterContractError(
                    f"External two-phase writer '{self.tool_name}' must declare no_internal_commit=False."
                )
            if self.no_external_io is not False:
                raise WriterContractError(
                    f"External two-phase writer '{self.tool_name}' must declare no_external_io=False."
                )
            if self.reviewed is not True:
                raise WriterContractError(f"Writer '{self.tool_name}' must be explicitly reviewed.")
            if not inspect.iscoroutinefunction(self.handler):
                raise WriterContractError(
                    f"Writer '{self.tool_name}' handler must be an async coroutine."
                )
            return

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


async def _enforce_live_emergency_and_rollout_gates(
    db: AsyncSession,
    *,
    live_executor: ToolExecutor,
    tenant_id: int,
    tool_name: str,
) -> None:
    """Enforce emergency/global kill-switches and rollout/writer gates inside the live write lock."""
    emergency_block = await evaluate_assistant_emergency_block(db, tenant_id)
    if emergency_block:
        raise_assistant_rollout_http_error(*emergency_block)
    rollout_err = await live_executor._rollout_error(tool_name)
    if rollout_err:
        raise_assistant_rollout_http_error(
            str(rollout_err.get("error_code") or "rollout_restricted"),
            str(rollout_err.get("message") or "الميزة غير متاحة في مرحلة الإطلاق الحالية."),
        )


async def _verify_live_booking_authority_under_slot_lock(
    ctx: ActionExecutionContext,
    *,
    doctor_id: int,
    price_list_id: Optional[int],
    reviewed_timezone: str,
) -> None:
    """Re-read and share-lock live booking authority after acquiring `appt_lock`.

    Lock order after `appt_lock:{tenant_id}:{doctor_id}`:
    1. `tenants` (FOR SHARE) -> active clinic + unchanged reviewed `clinic_timezone`
    2. `users` ordered by `id ASC` (FOR SHARE) -> active actor RBAC/commercial/rollout + eligible doctor
    3. `patients` (FOR SHARE) -> active patient + canonical scoped visibility before Appointment insert
    4. `price_lists` (FOR SHARE, when selected) -> active same-tenant price list
    """
    from backend.services.assistant_actions_service import _patient_names_compatible
    from backend.services.patient_service import DOCTOR_ELIGIBLE_ROLES
    from backend.utils.tenant_time import resolve_canonical_timezone_name

    live_tenant = (
        await ctx.db.execute(
            select(models.Tenant)
            .options(
                selectinload(models.Tenant.subscription_plan),
                selectinload(models.Tenant.future_plan),
            )
            .where(models.Tenant.id == int(ctx.tenant_id))
            .with_for_update(read=True)
            .execution_options(populate_existing=True)
        )
    ).scalars().first()
    if (
        live_tenant is None
        or getattr(live_tenant, "is_deleted", False)
        or not getattr(live_tenant, "is_active", True)
    ):
        raise HTTPException(
            status_code=403,
            detail="Clinic is no longer active for appointment booking.",
        )
    locked_clinic_timezone = resolve_canonical_timezone_name(live_tenant.timezone)
    if reviewed_timezone != locked_clinic_timezone:
        raise HTTPException(
            status_code=409,
            detail="Clinic timezone changed since this appointment draft was reviewed; please create a new draft.",
        )

    user_ids_to_lock = sorted({int(ctx.user_id), doctor_id})
    locked_users = {
        int(u.id): u
        for u in (
            await ctx.db.execute(
                select(models.User)
                .where(
                    models.User.tenant_id == int(ctx.tenant_id),
                    models.User.id.in_(user_ids_to_lock),
                )
                .order_by(models.User.id.asc())
                .with_for_update(read=True)
                .execution_options(populate_existing=True)
            )
        ).scalars().all()
    }
    live_actor = locked_users.get(int(ctx.user_id))
    if (
        live_actor is None
        or not getattr(live_actor, "is_active", False)
        or getattr(live_actor, "is_deleted", False)
    ):
        raise HTTPException(
            status_code=403,
            detail="Actor is no longer authorized in this clinic.",
        )

    live_executor = ToolExecutor(ctx.db, live_actor)
    chat_perm_err = live_executor._permission_error("response")
    if chat_perm_err:
        raise HTTPException(
            status_code=403,
            detail=chat_perm_err.get("message", "ليس لديك صلاحية استخدام المساعد الذكي."),
        )
    perm_err = live_executor._permission_error(ctx.tool_name)
    if perm_err:
        raise HTTPException(
            status_code=403,
            detail=perm_err.get("message", "ليس لديك صلاحية لتنفيذ هذا الإجراء."),
        )
    cap_err = await live_executor._commercial_capability_error(ctx.tool_name)
    if cap_err:
        raise HTTPException(
            status_code=403,
            detail=cap_err.get("message", "الخدمة غير متاحة وفق الباقة الحالية."),
        )
    await _enforce_live_emergency_and_rollout_gates(
        ctx.db,
        live_executor=live_executor,
        tenant_id=ctx.tenant_id,
        tool_name=ctx.tool_name,
    )

    live_actor_role = str(getattr(live_actor, "role", "") or "").strip().lower()
    if live_actor_role == "doctor" and doctor_id != int(live_actor.id):
        raise HTTPException(
            status_code=403,
            detail="Doctors can only schedule appointments for themselves.",
        )

    target_doctor = locked_users.get(doctor_id)
    if (
        target_doctor is None
        or not getattr(target_doctor, "is_active", False)
        or getattr(target_doctor, "is_deleted", False)
        or str(getattr(target_doctor, "role", "") or "").strip().lower()
        not in DOCTOR_ELIGIBLE_ROLES
    ):
        raise HTTPException(
            status_code=422,
            detail="Invalid or unauthorized doctor_id for tenant.",
        )

    live_patient = (
        await ctx.db.execute(
            select(models.Patient)
            .where(
                models.Patient.id == int(ctx.patient_id),
                models.Patient.tenant_id == int(ctx.tenant_id),
            )
            .with_for_update(read=True)
            .execution_options(populate_existing=True)
        )
    ).scalars().first()
    if live_patient is None or getattr(live_patient, "is_deleted", False):
        raise HTTPException(
            status_code=404,
            detail="Target patient no longer exists in this clinic.",
        )

    # Check visibility BEFORE inserting the candidate Appointment so appointments_only/mixed
    # visibility cannot bootstrap from the uncommitted row.
    vis = get_visibility_service(ctx.db, live_actor, int(ctx.tenant_id))
    if not await vis.can_view_patient(int(ctx.patient_id)):
        raise HTTPException(
            status_code=403,
            detail="Patient access is no longer available for this action.",
        )

    raw_pname = ctx.params.get("patient_name")
    if isinstance(raw_pname, str) and raw_pname.strip():
        if not _patient_names_compatible(raw_pname, live_patient.name or ""):
            raise HTTPException(
                status_code=409,
                detail="Parameter patient_name mismatches the bound authoritative patient.",
            )

    if price_list_id is not None:
        live_pl = (
            await ctx.db.execute(
                select(models.PriceList)
                .where(
                    models.PriceList.id == price_list_id,
                    models.PriceList.tenant_id == int(ctx.tenant_id),
                )
                .with_for_update(read=True)
                .execution_options(populate_existing=True)
            )
        ).scalars().first()
        if live_pl is None or not getattr(live_pl, "is_active", False):
            raise HTTPException(
                status_code=422,
                detail="Invalid or inactive price_list_id for tenant.",
            )


async def _execute_book_appointment_writer(
    ctx: ActionExecutionContext,
) -> ActionWriteOutcome:
    """T024 reviewed writer for `create_appointment` & `smart_book_appointment` in caller's root PG tx."""
    from backend import schemas
    from backend.crud import appointment as appointment_crud
    from backend.crud.billing import schedule_dashboard_precompute
    from backend.services.cache_service import invalidate_dashboard_cache
    from backend.utils.tenant_time import (
        parse_clinic_appointment_datetime,
        resolve_canonical_timezone_name,
    )

    if ctx.patient_id is None or ctx.patient is None:
        raise HTTPException(
            status_code=409,
            detail="Authoritative patient_id is required to confirm appointment booking.",
        )

    params = ctx.params
    raw_param_pid = params.get("patient_id")
    if raw_param_pid is not None:
        if isinstance(raw_param_pid, bool):
            raise HTTPException(status_code=422, detail="Invalid patient_id parameter.")
        try:
            param_pid = int(raw_param_pid)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail="Invalid patient_id parameter.") from exc
        if param_pid != int(ctx.patient_id):
            raise HTTPException(
                status_code=409,
                detail="Parameter patient_id mismatches bound patient.",
            )

    raw_duration = params.get("duration")
    if raw_duration is None:
        duration_minutes = 30
    else:
        if isinstance(raw_duration, (bool, float)):
            raise HTTPException(
                status_code=422,
                detail="Appointment duration must be an integer between 1 and 480 minutes.",
            )
        try:
            duration_minutes = int(raw_duration)
        except (TypeError, ValueError) as exc:
            raise HTTPException(
                status_code=422,
                detail="Appointment duration must be an integer between 1 and 480 minutes.",
            ) from exc
        if duration_minutes < 1 or duration_minutes > 480:
            raise HTTPException(
                status_code=422,
                detail="Appointment duration must be between 1 and 480 minutes.",
            )

    actor_role = str(getattr(ctx.user, "role", "") or "").strip().lower()
    raw_doctor_id = params.get("doctor_id")
    if raw_doctor_id is None or isinstance(raw_doctor_id, bool):
        raise HTTPException(
            status_code=422,
            detail="Authoritative doctor_id is required before confirming this appointment.",
        )
    try:
        doctor_id = int(raw_doctor_id)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="Invalid doctor_id.") from exc
    if doctor_id <= 0:
        raise HTTPException(status_code=422, detail="Invalid doctor_id.")
    if actor_role == "doctor" and doctor_id != int(ctx.user_id):
        raise HTTPException(
            status_code=403,
            detail="Doctors can only schedule appointments for themselves.",
        )

    price_list_id = params.get("price_list_id")
    if price_list_id is not None:
        if isinstance(price_list_id, bool):
            raise HTTPException(status_code=422, detail="Invalid price_list_id.")
        try:
            price_list_id = int(price_list_id)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail="Invalid price_list_id.") from exc
        if price_list_id <= 0:
            raise HTTPException(status_code=422, detail="Invalid price_list_id.")

    reviewed_tz_raw = params.get("clinic_timezone")
    if not isinstance(reviewed_tz_raw, str) or not reviewed_tz_raw.strip():
        raise HTTPException(
            status_code=409,
            detail="Appointment draft lacks bound clinic timezone provenance; please create a new draft.",
        )
    reviewed_timezone = resolve_canonical_timezone_name(reviewed_tz_raw)

    tenant_tz_raw = (
        await ctx.db.execute(
            select(models.Tenant.timezone).where(models.Tenant.id == int(ctx.tenant_id))
        )
    ).scalar_one_or_none()
    live_clinic_timezone = resolve_canonical_timezone_name(tenant_tz_raw)
    if reviewed_timezone != live_clinic_timezone:
        raise HTTPException(
            status_code=409,
            detail="Clinic timezone changed since this appointment draft was reviewed; please create a new draft.",
        )

    raw_date = params.get("date") if isinstance(params.get("date"), str) else None
    raw_time = params.get("time") if isinstance(params.get("time"), str) else None
    parsed_dt = parse_clinic_appointment_datetime(
        raw_date,
        raw_time,
        reviewed_timezone,
    )
    if parsed_dt.warnings or parsed_dt.local_naive_dt is None:
        raise HTTPException(
            status_code=422,
            detail="Appointment date/time requires clarification before booking.",
        )
    if (
        (parsed_dt.canonical_date is not None and raw_date != parsed_dt.canonical_date)
        or (parsed_dt.canonical_time is not None and raw_time != parsed_dt.canonical_time)
    ):
        raise HTTPException(
            status_code=409,
            detail="Appointment draft lacks canonicalized date/time provenance; please create a new draft.",
        )

    reason_str = (
        params["reason"].strip()
        if isinstance(params.get("reason"), str) and params["reason"].strip()
        else None
    )
    notes_str = (
        params["notes"].strip()
        if isinstance(params.get("notes"), str) and params["notes"].strip()
        else None
    )
    final_notes: Optional[str] = None
    if reason_str and notes_str:
        final_notes = notes_str if reason_str == notes_str else f"{reason_str} | {notes_str}"
    elif notes_str:
        final_notes = notes_str
    elif reason_str:
        final_notes = reason_str

    try:
        appt_create = schemas.AppointmentCreate(
            patient_id=int(ctx.patient_id),
            doctor_id=doctor_id,
            price_list_id=price_list_id,
            date_time=parsed_dt.local_naive_dt,
            duration_minutes=duration_minutes,
            status="Scheduled",
            notes=final_notes,
        )
    except ValidationError as exc:
        raise HTTPException(
            status_code=422,
            detail="Appointment booking parameters failed validation.",
        ) from exc

    # Enter the canonical manual slot advisory lock first, then share-lock and re-verify
    # all dynamic booking targets (tenant timezone/status, actor permissions, doctor eligibility,
    # patient visibility, and price list) before slot conflict checking and appointment insert.
    await appointment_crud._acquire_appointment_lock(
        ctx.db, int(ctx.tenant_id), doctor_id
    )
    await _verify_live_booking_authority_under_slot_lock(
        ctx,
        doctor_id=doctor_id,
        price_list_id=price_list_id,
        reviewed_timezone=reviewed_timezone,
    )

    try:
        created_appt = await appointment_crud.create_appointment(
            ctx.db,
            appt_create,
            ctx.tenant_id,
            commit=False,
            check_unassigned_conflict=False,
        )
    except appointment_crud.AppointmentConflictError:
        return ActionWriteOutcome(
            state="failed",
            outcome_code="slot_conflict",
            safe_error_code="slot_conflict",
        )
    except ValueError as exc:
        err_msg = str(exc)
        if "Patient not found" in err_msg:
            raise HTTPException(
                status_code=404,
                detail="Target patient no longer exists in this clinic.",
            ) from exc
        raise HTTPException(
            status_code=422,
            detail="Appointment booking parameters failed domain validation.",
        ) from exc

    if ctx.post_commit_hooks is not None:
        tid = int(ctx.tenant_id)
        ctx.post_commit_hooks.append(lambda tid=tid: invalidate_dashboard_cache(tid))
        ctx.post_commit_hooks.append(lambda tid=tid: schedule_dashboard_precompute(tid))

    return ActionWriteOutcome(
        state="succeeded",
        target_entity_type="appointment",
        target_entity_id=str(int(created_appt.id)),
        outcome_code="appointment_created",
    )


async def _verify_live_note_authority_under_lock(
    ctx: ActionExecutionContext,
    *,
    storage_location: str,
    work_item_id: Optional[int],
    tooth_key: Optional[str],
    reason: Optional[str],
) -> tuple[models.User, models.Patient]:
    """Re-verify live tenant/actor/RBAC/commercial/rollout/patient/session authority after acquiring note lock."""
    from backend.services.assistant_actions_service import (
        _ACTIVE_CARE_SESSION_STATUSES,
        _patient_names_compatible,
    )

    live_tenant = (
        await ctx.db.execute(
            select(models.Tenant)
            .options(
                selectinload(models.Tenant.subscription_plan),
                selectinload(models.Tenant.future_plan),
            )
            .where(models.Tenant.id == int(ctx.tenant_id))
            .with_for_update(read=True)
            .execution_options(populate_existing=True)
        )
    ).scalars().first()
    if (
        live_tenant is None
        or getattr(live_tenant, "is_deleted", False)
        or not getattr(live_tenant, "is_active", True)
    ):
        raise HTTPException(
            status_code=403,
            detail="Clinic is no longer active for clinical note recording.",
        )

    live_actor = (
        await ctx.db.execute(
            select(models.User)
            .where(
                models.User.tenant_id == int(ctx.tenant_id),
                models.User.id == int(ctx.user_id),
            )
            .with_for_update(read=True)
            .execution_options(populate_existing=True)
        )
    ).scalars().first()
    if (
        live_actor is None
        or not getattr(live_actor, "is_active", False)
        or getattr(live_actor, "is_deleted", False)
    ):
        raise HTTPException(
            status_code=403,
            detail="Actor is no longer authorized in this clinic.",
        )

    live_executor = ToolExecutor(ctx.db, live_actor)
    chat_perm_err = live_executor._permission_error("response")
    if chat_perm_err:
        raise HTTPException(
            status_code=403,
            detail=chat_perm_err.get("message", "ليس لديك صلاحية استخدام المساعد الذكي."),
        )
    perm_err = live_executor._permission_error(ctx.tool_name)
    if perm_err:
        raise HTTPException(
            status_code=403,
            detail=perm_err.get("message", "ليس لديك صلاحية لتنفيذ هذا الإجراء."),
        )
    cap_err = await live_executor._commercial_capability_error(ctx.tool_name)
    if cap_err:
        raise HTTPException(
            status_code=403,
            detail=cap_err.get("message", "الخدمة غير متاحة وفق الباقة الحالية."),
        )
    await _enforce_live_emergency_and_rollout_gates(
        ctx.db,
        live_executor=live_executor,
        tenant_id=ctx.tenant_id,
        tool_name=ctx.tool_name,
    )

    patient_stmt = select(models.Patient).where(
        models.Patient.id == int(ctx.patient_id),
        models.Patient.tenant_id == int(ctx.tenant_id),
    )
    if storage_location == "patient_file":
        patient_stmt = patient_stmt.with_for_update()
    else:
        patient_stmt = patient_stmt.with_for_update(read=True)
    live_patient = (
        await ctx.db.execute(patient_stmt.execution_options(populate_existing=True))
    ).scalars().first()
    if live_patient is None or getattr(live_patient, "is_deleted", False):
        raise HTTPException(
            status_code=404,
            detail="Target patient no longer exists in this clinic.",
        )

    vis = get_visibility_service(ctx.db, live_actor, int(ctx.tenant_id))
    if not await vis.can_view_patient(int(ctx.patient_id)):
        raise HTTPException(
            status_code=403,
            detail="Patient access is no longer available for this action.",
        )

    raw_pname = ctx.params.get("patient_name")
    if isinstance(raw_pname, str) and raw_pname.strip():
        if not _patient_names_compatible(raw_pname, live_patient.name or ""):
            raise HTTPException(
                status_code=409,
                detail="Parameter patient_name mismatches the bound authoritative patient.",
            )

    if storage_location in ("care_session", "session_procedure", "session_addendum"):
        if ctx.care_session_id is None:
            raise HTTPException(
                status_code=409,
                detail="Authoritative care_session_id is required.",
            )
        live_session = (
            await ctx.db.execute(
                select(models.CareSession)
                .where(
                    models.CareSession.id == int(ctx.care_session_id),
                    models.CareSession.tenant_id == int(ctx.tenant_id),
                    models.CareSession.patient_id == int(ctx.patient_id),
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalars().first()
        if live_session is None:
            raise HTTPException(
                status_code=404,
                detail="Target clinical care session was not found.",
            )
        if live_session.amends_session_id is not None:
            raise HTTPException(
                status_code=409,
                detail="Target care session is already an addendum and cannot be modified.",
            )
        if storage_location in ("care_session", "session_procedure"):
            if live_session.status not in _ACTIVE_CARE_SESSION_STATUSES:
                raise HTTPException(
                    status_code=409,
                    detail=f"Target care session is '{live_session.status}' and cannot be modified directly.",
                )
        elif storage_location == "session_addendum":
            if live_session.status != "completed":
                raise HTTPException(
                    status_code=409,
                    detail="Target care session must be completed to append an addendum.",
                )
            if not reason:
                raise HTTPException(
                    status_code=422,
                    detail="reason is required for session_addendum.",
                )

    if storage_location == "session_procedure":
        if work_item_id is None:
            raise HTTPException(
                status_code=422,
                detail="work_item_id is required for session_procedure.",
            )
        live_wi = (
            await ctx.db.execute(
                select(models.ClinicalWorkItem)
                .options(selectinload(models.ClinicalWorkItem.targets))
                .where(
                    models.ClinicalWorkItem.id == int(work_item_id),
                    models.ClinicalWorkItem.tenant_id == int(ctx.tenant_id),
                    models.ClinicalWorkItem.patient_id == int(ctx.patient_id),
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalars().first()
        if live_wi is None:
            raise HTTPException(status_code=404, detail="Clinical procedure not found.")
        if live_wi.kind != "procedure" or (live_wi.status or "").lower() in {
            "cancelled",
            "superseded",
            "entered_in_error",
            "entered-in-error",
        }:
            raise HTTPException(
                status_code=409,
                detail=f"Work item {work_item_id} is not an eligible procedure.",
            )
        wi_teeth = {
            str(t.tooth_key)
            for t in (live_wi.targets or [])
            if getattr(t, "tooth_key", None)
        }
        if tooth_key and wi_teeth and tooth_key not in wi_teeth:
            raise HTTPException(
                status_code=409,
                detail=f"Tooth '{tooth_key}' does not match the selected procedure targets.",
            )
        live_csp = (
            await ctx.db.execute(
                select(models.CareSessionProcedure)
                .where(
                    models.CareSessionProcedure.tenant_id == int(ctx.tenant_id),
                    models.CareSessionProcedure.care_session_id == int(ctx.care_session_id),
                    models.CareSessionProcedure.work_item_id == int(work_item_id),
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalars().first()
        if live_csp is None:
            raise HTTPException(
                status_code=409,
                detail="Selected procedure is no longer linked to the target care session.",
            )

    return live_actor, live_patient


async def _execute_record_medical_note_writer(
    ctx: ActionExecutionContext,
) -> ActionWriteOutcome:
    """T025 reviewed writer for `record_medical_note` in caller's root PostgreSQL transaction."""
    from backend import schemas
    from backend.ai.clinical_note_semantics import normalize_fdi_tooth_key
    from backend.services.assistant_actions_service import NOTE_STORAGE_LOCATIONS
    from backend.services.care_session_service import CareSessionService
    from backend.services.clinical_service import ClinicalService

    if ctx.patient_id is None or ctx.patient is None:
        raise HTTPException(
            status_code=409,
            detail="Authoritative patient_id is required to confirm clinical note recording.",
        )

    params = ctx.params
    raw_param_pid = params.get("patient_id")
    if raw_param_pid is not None:
        if isinstance(raw_param_pid, bool):
            raise HTTPException(status_code=422, detail="Invalid patient_id parameter.")
        try:
            param_pid = int(raw_param_pid)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail="Invalid patient_id parameter.") from exc
        if param_pid != int(ctx.patient_id):
            raise HTTPException(
                status_code=409,
                detail="Parameter patient_id mismatches bound patient.",
            )

    storage_location = str(params.get("storage_location") or "").strip()
    if storage_location not in NOTE_STORAGE_LOCATIONS:
        raise HTTPException(
            status_code=422,
            detail="Explicit valid storage_location is required.",
        )
    content = str(params.get("content") or "").strip()
    if not content:
        raise HTTPException(status_code=422, detail="Note content must not be empty.")
    note_type = str(params.get("note_type") or "general").strip().lower()
    raw_tooth = params.get("tooth_number")
    tooth_key: Optional[str] = None
    if raw_tooth not in (None, ""):
        tooth_key = normalize_fdi_tooth_key(str(raw_tooth))
        if tooth_key is None:
            raise HTTPException(status_code=422, detail="Invalid FDI tooth_number.")
    raw_wi = params.get("work_item_id")
    work_item_id: Optional[int] = int(raw_wi) if raw_wi not in (None, "") else None
    raw_reason = params.get("reason")
    reason: Optional[str] = str(raw_reason).strip() if isinstance(raw_reason, str) and raw_reason.strip() else None

    if storage_location == "patient_file" and ctx.care_session_id is not None:
        raise HTTPException(
            status_code=409,
            detail="Cannot write to 'patient_file' while bound to a care_session_id.",
        )

    # Acquire the shared domain advisory lock BEFORE share/update authority checks.
    care_session_service = CareSessionService(ctx.db, int(ctx.tenant_id), ctx.user)
    if storage_location in ("care_session", "session_procedure", "session_addendum"):
        if ctx.care_session_id is None:
            raise HTTPException(
                status_code=409,
                detail=f"care_session_id is required for storage_location='{storage_location}'.",
            )
        await care_session_service._acquire_advisory_lock(
            f"care_session_notes:{int(ctx.care_session_id)}"
        )
    else:
        bind = getattr(ctx.db, "bind", None)
        if bind is None and hasattr(ctx.db, "get_bind"):
            try:
                bind = ctx.db.get_bind()
            except Exception:
                bind = None
        if getattr(getattr(bind, "dialect", None), "name", None) == "postgresql":
            await ctx.db.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"),
                {"lock_key": f"{int(ctx.tenant_id)}:patient_notes:{int(ctx.patient_id)}"},
            )

    live_actor, live_patient = await _verify_live_note_authority_under_lock(
        ctx,
        storage_location=storage_location,
        work_item_id=work_item_id,
        tooth_key=tooth_key,
        reason=reason,
    )
    care_session_service = CareSessionService(ctx.db, int(ctx.tenant_id), live_actor)

    if storage_location == "care_session":
        updated_session = await care_session_service.append_session_note(
            int(ctx.patient_id),
            int(ctx.care_session_id),
            content,
            note_type=note_type,
            tooth_key=tooth_key,
            commit=False,
        )
        return ActionWriteOutcome(
            state="succeeded",
            target_entity_type="care_session",
            target_entity_id=str(int(updated_session.id)),
            outcome_code="medical_note_recorded",
        )

    if storage_location == "session_procedure":
        assert work_item_id is not None
        await care_session_service.append_session_procedure_note(
            int(ctx.patient_id),
            int(ctx.care_session_id),
            int(work_item_id),
            content,
            note_type=note_type,
            tooth_key=tooth_key,
            commit=False,
        )
        return ActionWriteOutcome(
            state="succeeded",
            target_entity_type="care_session",
            target_entity_id=str(int(ctx.care_session_id)),
            outcome_code="medical_note_recorded",
        )

    if storage_location == "session_addendum":
        assert reason is not None
        addendum = await care_session_service.add_session_addendum(
            int(ctx.patient_id),
            int(ctx.care_session_id),
            schemas.CareSessionAddendumCreate(notes=content, reason=reason),
            commit=False,
        )
        return ActionWriteOutcome(
            state="succeeded",
            target_entity_type="care_session",
            target_entity_id=str(int(addendum.id)),
            outcome_code="medical_note_recorded",
        )

    clinical_service = ClinicalService(ctx.db, int(ctx.tenant_id), int(live_actor.id))
    await clinical_service.record_medical_note(
        live_patient,
        content,
        note_type=note_type,
        tooth_key=tooth_key,
        commit=False,
    )
    return ActionWriteOutcome(
        state="succeeded",
        target_entity_type="medical_note",
        target_entity_id=str(int(live_patient.id)),
        outcome_code="medical_note_recorded",
    )


async def _verify_live_payment_authority_under_lock(
    ctx: ActionExecutionContext,
) -> tuple[models.User, models.Patient]:
    """Re-verify live tenant/actor/RBAC/commercial/rollout/patient visibility under payment lock."""
    from backend.services.assistant_actions_service import _patient_names_compatible
    from backend.services.visibility_service import get_visibility_service

    live_tenant = (
        await ctx.db.execute(
            select(models.Tenant)
            .options(
                selectinload(models.Tenant.subscription_plan),
                selectinload(models.Tenant.future_plan),
            )
            .where(models.Tenant.id == int(ctx.tenant_id))
            .with_for_update(read=True)
            .execution_options(populate_existing=True)
        )
    ).scalars().first()
    if (
        live_tenant is None
        or getattr(live_tenant, "is_deleted", False)
        or not getattr(live_tenant, "is_active", True)
    ):
        raise HTTPException(
            status_code=403,
            detail="Clinic is no longer active for payment recording.",
        )

    live_actor = (
        await ctx.db.execute(
            select(models.User)
            .where(
                models.User.tenant_id == int(ctx.tenant_id),
                models.User.id == int(ctx.user_id),
            )
            .with_for_update(read=True)
            .execution_options(populate_existing=True)
        )
    ).scalars().first()
    if (
        live_actor is None
        or not getattr(live_actor, "is_active", False)
        or getattr(live_actor, "is_deleted", False)
    ):
        raise HTTPException(
            status_code=403,
            detail="Actor is no longer authorized in this clinic.",
        )

    live_executor = ToolExecutor(ctx.db, live_actor)
    chat_perm_err = live_executor._permission_error("response")
    if chat_perm_err:
        raise HTTPException(
            status_code=403,
            detail=chat_perm_err.get("message", "ليس لديك صلاحية استخدام المساعد الذكي."),
        )
    perm_err = live_executor._permission_error(ctx.tool_name)
    if perm_err:
        raise HTTPException(
            status_code=403,
            detail=perm_err.get("message", "ليس لديك صلاحية لتنفيذ هذا الإجراء."),
        )
    cap_err = await live_executor._commercial_capability_error(ctx.tool_name)
    if cap_err:
        raise HTTPException(
            status_code=403,
            detail=cap_err.get("message", "الخدمة غير متاحة وفق الباقة الحالية."),
        )
    await _enforce_live_emergency_and_rollout_gates(
        ctx.db,
        live_executor=live_executor,
        tenant_id=ctx.tenant_id,
        tool_name=ctx.tool_name,
    )

    live_patient = (
        await ctx.db.execute(
            select(models.Patient)
            .where(
                models.Patient.id == int(ctx.patient_id),
                models.Patient.tenant_id == int(ctx.tenant_id),
            )
            .with_for_update(read=True)
            .execution_options(populate_existing=True)
        )
    ).scalars().first()
    if live_patient is None or getattr(live_patient, "is_deleted", False):
        raise HTTPException(
            status_code=404,
            detail="Target patient no longer exists in this clinic.",
        )

    vis = get_visibility_service(ctx.db, live_actor, int(ctx.tenant_id))
    if not await vis.can_view_patient(int(ctx.patient_id)):
        raise HTTPException(
            status_code=403,
            detail="Patient access is no longer available for this action.",
        )

    raw_pname = ctx.params.get("patient_name")
    if isinstance(raw_pname, str) and raw_pname.strip():
        if not _patient_names_compatible(raw_pname, live_patient.name or ""):
            raise HTTPException(
                status_code=409,
                detail="Parameter patient_name mismatches the bound authoritative patient.",
            )

    return live_actor, live_patient


async def _execute_create_payment_writer(
    ctx: ActionExecutionContext,
) -> ActionWriteOutcome:
    """T026 reviewed writer for `create_payment` in caller's root PostgreSQL transaction."""
    from backend import schemas
    from backend.core.money import format_canonical_money, parse_exact_egp_money
    from backend.crud.billing import schedule_dashboard_precompute
    from backend.services.billing_service import BillingService
    from backend.services.cache_service import invalidate_dashboard_cache
    from backend.services.event_service import EventService
    from backend.utils.audit_logger import log_admin_action

    if ctx.patient_id is None:
        raise HTTPException(
            status_code=409,
            detail="Authoritative patient_id is required to execute create_payment.",
        )
    if ctx.care_session_id is not None:
        raise HTTPException(
            status_code=422,
            detail="create_payment does not accept care_session_id.",
        )

    allowed_keys = {"patient_name", "amount", "notes", "patient_id"}
    extra_keys = sorted(set((ctx.params or {}).keys()) - allowed_keys)
    if extra_keys:
        raise HTTPException(
            status_code=422,
            detail=f"Unsupported payment parameter(s): {', '.join(extra_keys)}.",
        )

    if "patient_id" in ctx.params and ctx.params["patient_id"] is not None:
        raw_p = ctx.params["patient_id"]
        if isinstance(raw_p, bool):
            raise HTTPException(status_code=422, detail="Invalid patient_id parameter.")
        try:
            if int(raw_p) != int(ctx.patient_id):
                raise HTTPException(
                    status_code=409,
                    detail="Parameter patient_id mismatches the bound authoritative patient.",
                )
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail="Invalid patient_id parameter.") from exc

    try:
        dec_amount = parse_exact_egp_money(ctx.params.get("amount"))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    canonical_amount = format_canonical_money(dec_amount)

    clean_notes: Optional[str] = None
    if "notes" in ctx.params and ctx.params.get("notes") is not None:
        raw_notes = ctx.params.get("notes")
        if not isinstance(raw_notes, str):
            raise HTTPException(status_code=422, detail="Payment notes must be a string.")
        trimmed = raw_notes.strip()
        if len(trimmed) > 1000:
            raise HTTPException(
                status_code=422,
                detail="Payment notes cannot exceed 1000 characters.",
            )
        if trimmed:
            clean_notes = trimmed

    try:
        payment_payload = schemas.PaymentCreate(
            patient_id=int(ctx.patient_id),
            doctor_id=None,
            amount=dec_amount,
            date=None,
            notes=clean_notes,
        )
    except ValidationError as exc:
        raise HTTPException(
            status_code=422,
            detail="Payment parameters failed canonical schema validation.",
        ) from exc

    # Serialize concurrent payments per (tenant_id, patient_id), then share-lock and re-verify
    # live clinic status, actor permissions, commercial capability, and patient visibility.
    lock_key = f"{int(ctx.tenant_id)}:patient_payment:{int(ctx.patient_id)}"
    await ctx.db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"),
        {"lock_key": lock_key},
    )
    live_actor, live_patient = await _verify_live_payment_authority_under_lock(ctx)

    try:
        created_payment = await BillingService(
            ctx.db, int(ctx.tenant_id)
        ).create_payment(
            payment_payload,
            doctor_id=None,
            commit=False,
            defer_post_commit_effects=True,
        )
    except ValueError as exc:
        err_msg = str(exc)
        if "Patient not found" in err_msg:
            raise HTTPException(
                status_code=404,
                detail="Target patient no longer exists in this clinic.",
            ) from exc
        raise HTTPException(
            status_code=422,
            detail="Payment parameters failed domain validation.",
        ) from exc

    log_admin_action(
        db=ctx.db,
        admin_user=live_actor,
        action="create",
        entity_type="payment",
        entity_id=created_payment.id,
        details=f"Payment of {canonical_amount} for patient {int(live_patient.id)}",
    )
    EventService.emit_event(
        ctx.db,
        event_type="payment.created",
        aggregate_type="payment",
        aggregate_id=str(created_payment.id),
        payload={
            "patient_id": int(live_patient.id),
            "amount": canonical_amount,
        },
        tenant_id=int(ctx.tenant_id),
    )
    await ctx.db.flush()

    if ctx.post_commit_hooks is not None:
        tid = int(ctx.tenant_id)
        ctx.post_commit_hooks.append(lambda tid=tid: invalidate_dashboard_cache(tid))
        ctx.post_commit_hooks.append(lambda tid=tid: schedule_dashboard_precompute(tid))

    return ActionWriteOutcome(
        state="succeeded",
        target_entity_type="payment",
        target_entity_id=str(int(created_payment.id)),
        outcome_code="payment_recorded",
    )


async def _verify_live_clinical_t027_authority_under_lock(
    ctx: ActionExecutionContext,
    *,
    require_treatment_plan_write: bool,
) -> tuple[models.User, models.Patient]:
    """Re-verify live tenant/actor/RBAC/commercial/rollout/patient/session under write lock."""
    from backend.core.permissions import Permission, has_permission
    from backend.services.assistant_actions_service import (
        _ACTIVE_CARE_SESSION_STATUSES,
        _patient_names_compatible,
    )
    from backend.services.visibility_service import get_visibility_service

    live_tenant = (
        await ctx.db.execute(
            select(models.Tenant)
            .options(
                selectinload(models.Tenant.subscription_plan),
                selectinload(models.Tenant.future_plan),
            )
            .where(models.Tenant.id == int(ctx.tenant_id))
            .with_for_update(read=True)
            .execution_options(populate_existing=True)
        )
    ).scalars().first()
    if (
        live_tenant is None
        or getattr(live_tenant, "is_deleted", False)
        or not getattr(live_tenant, "is_active", True)
    ):
        raise HTTPException(
            status_code=403,
            detail="Clinic is no longer active for clinical recording.",
        )

    live_actor = (
        await ctx.db.execute(
            select(models.User)
            .where(
                models.User.tenant_id == int(ctx.tenant_id),
                models.User.id == int(ctx.user_id),
            )
            .with_for_update(read=True)
            .execution_options(populate_existing=True)
        )
    ).scalars().first()
    if (
        live_actor is None
        or not getattr(live_actor, "is_active", False)
        or getattr(live_actor, "is_deleted", False)
    ):
        raise HTTPException(
            status_code=403,
            detail="Actor is no longer authorized in this clinic.",
        )

    live_executor = ToolExecutor(ctx.db, live_actor)
    chat_perm_err = live_executor._permission_error("response")
    if chat_perm_err:
        raise HTTPException(
            status_code=403,
            detail=chat_perm_err.get("message", "ليس لديك صلاحية استخدام المساعد الذكي."),
        )
    perm_err = live_executor._permission_error(ctx.tool_name)
    if perm_err:
        raise HTTPException(
            status_code=403,
            detail=perm_err.get("message", "ليس لديك صلاحية لتنفيذ هذا الإجراء."),
        )
    if require_treatment_plan_write:
        actor_role = str(getattr(live_actor, "role", "") or "").strip().lower()
        if not has_permission(actor_role, Permission.TREATMENT_PLAN_WRITE):
            raise HTTPException(
                status_code=403,
                detail="Role does not have permission to write treatment plans.",
            )
    cap_err = await live_executor._commercial_capability_error(ctx.tool_name)
    if cap_err:
        raise HTTPException(
            status_code=403,
            detail=cap_err.get("message", "الخدمة غير متاحة وفق الباقة الحالية."),
        )
    await _enforce_live_emergency_and_rollout_gates(
        ctx.db,
        live_executor=live_executor,
        tenant_id=ctx.tenant_id,
        tool_name=ctx.tool_name,
    )

    live_patient = (
        await ctx.db.execute(
            select(models.Patient)
            .where(
                models.Patient.id == int(ctx.patient_id),
                models.Patient.tenant_id == int(ctx.tenant_id),
            )
            .with_for_update(read=True)
            .execution_options(populate_existing=True)
        )
    ).scalars().first()
    if live_patient is None or getattr(live_patient, "is_deleted", False):
        raise HTTPException(
            status_code=404,
            detail="Target patient no longer exists in this clinic.",
        )

    vis = get_visibility_service(ctx.db, live_actor, int(ctx.tenant_id))
    if not await vis.can_view_patient(int(ctx.patient_id)):
        raise HTTPException(
            status_code=403,
            detail="Patient access is no longer available for this action.",
        )

    raw_pname = ctx.params.get("patient_name")
    if isinstance(raw_pname, str) and raw_pname.strip():
        if not _patient_names_compatible(raw_pname, live_patient.name or ""):
            raise HTTPException(
                status_code=409,
                detail="Parameter patient_name mismatches the bound authoritative patient.",
            )

    if ctx.care_session_id is not None:
        live_session = (
            await ctx.db.execute(
                select(models.CareSession)
                .where(
                    models.CareSession.id == int(ctx.care_session_id),
                    models.CareSession.tenant_id == int(ctx.tenant_id),
                )
                .with_for_update(read=True)
                .execution_options(populate_existing=True)
            )
        ).scalars().first()
        if live_session is None or int(live_session.patient_id) != int(live_patient.id):
            raise HTTPException(
                status_code=409,
                detail="Target care_session_id does not belong to the bound patient.",
            )
        if live_session.status not in _ACTIVE_CARE_SESSION_STATUSES:
            raise HTTPException(
                status_code=409,
                detail=f"Target care session is '{live_session.status}' and cannot be modified directly.",
            )

    return live_actor, live_patient


def _validate_bound_patient_param(ctx: ActionExecutionContext) -> None:
    if ctx.patient_id is None:
        raise HTTPException(
            status_code=409,
            detail=f"Authoritative patient_id is required to execute {ctx.tool_name}.",
        )
    if "patient_id" in ctx.params and ctx.params["patient_id"] is not None:
        raw_p = ctx.params["patient_id"]
        if isinstance(raw_p, bool):
            raise HTTPException(status_code=422, detail="Invalid patient_id parameter.")
        try:
            if int(raw_p) != int(ctx.patient_id):
                raise HTTPException(
                    status_code=409,
                    detail="Parameter patient_id mismatches the bound authoritative patient.",
                )
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail="Invalid patient_id parameter.") from exc


async def _execute_add_treatment_writer(
    ctx: ActionExecutionContext,
) -> ActionWriteOutcome:
    """T027 reviewed writer for `add_treatment_voice` and `add_treatment` in caller session."""
    from decimal import Decimal

    from backend import schemas
    from backend.ai.clinical_treatment_semantics import normalize_clinical_tooth_key
    from backend.core.money import parse_nonnegative_egp_money
    from backend.crud.billing import schedule_dashboard_precompute
    from backend.services.assistant_actions_service import _normalize_treatment_status_param
    from backend.services.cache_service import invalidate_dashboard_cache
    from backend.services.treatment_service import TreatmentService

    _validate_bound_patient_param(ctx)

    allowed_keys = {
        "patient_name",
        "procedure",
        "tooth_number",
        "diagnosis",
        "notes",
        "cost",
        "paid_amount",
        "status",
        "patient_id",
    }
    extra_keys = sorted(set((ctx.params or {}).keys()) - allowed_keys)
    if extra_keys:
        raise HTTPException(
            status_code=422,
            detail=f"Unsupported treatment parameter(s): {', '.join(extra_keys)}.",
        )

    # Hard invariant: clinical writer NEVER executes paid_amount
    if ctx.params.get("paid_amount") not in (None, ""):
        raise HTTPException(
            status_code=422,
            detail="paid_amount is not allowed on clinical treatment actions; use a separate payment action.",
        )

    raw_proc = ctx.params.get("procedure")
    if not isinstance(raw_proc, str) or not raw_proc.strip():
        raise HTTPException(
            status_code=422, detail="Treatment procedure is required before confirmation."
        )
    clean_procedure = raw_proc.strip()
    if len(clean_procedure) > 500:
        raise HTTPException(
            status_code=422, detail="Treatment procedure cannot exceed 500 characters."
        )

    clean_diagnosis: Optional[str] = None
    if ctx.params.get("diagnosis") not in (None, ""):
        raw_diag = ctx.params.get("diagnosis")
        if not isinstance(raw_diag, str):
            raise HTTPException(status_code=422, detail="Treatment diagnosis must be a string.")
        trimmed_diag = raw_diag.strip()
        if len(trimmed_diag) > 500:
            raise HTTPException(
                status_code=422, detail="Treatment diagnosis cannot exceed 500 characters."
            )
        if trimmed_diag:
            clean_diagnosis = trimmed_diag

    clean_notes: Optional[str] = None
    if ctx.params.get("notes") not in (None, ""):
        raw_notes = ctx.params.get("notes")
        if not isinstance(raw_notes, str):
            raise HTTPException(status_code=422, detail="Treatment notes must be a string.")
        trimmed_notes = raw_notes.strip()
        if len(trimmed_notes) > 1000:
            raise HTTPException(
                status_code=422, detail="Treatment notes cannot exceed 1000 characters."
            )
        if trimmed_notes:
            clean_notes = trimmed_notes

    clean_tooth_key: Optional[str] = None
    raw_tooth = ctx.params.get("tooth_number")
    if raw_tooth not in (None, ""):
        if isinstance(raw_tooth, bool):
            raise HTTPException(status_code=422, detail="Invalid tooth_number parameter.")
        clean_tooth_key = normalize_clinical_tooth_key(raw_tooth)
        if clean_tooth_key is None:
            raise HTTPException(status_code=422, detail="Invalid tooth_number parameter.")

    resolved_status = _normalize_treatment_status_param(ctx.params.get("status"))
    if resolved_status is None:
        raise HTTPException(
            status_code=422,
            detail="Explicit treatment status (Pending, In Progress, or Done) is required before execution.",
        )

    raw_cost = ctx.params.get("cost")
    if raw_cost in (None, ""):
        dec_cost = Decimal("0.00")
    else:
        try:
            dec_cost = parse_nonnegative_egp_money(raw_cost)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    lock_key = f"{int(ctx.tenant_id)}:treatment:{int(ctx.patient_id)}"
    await ctx.db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"),
        {"lock_key": lock_key},
    )
    live_actor, _live_patient = await _verify_live_clinical_t027_authority_under_lock(
        ctx, require_treatment_plan_write=True
    )

    try:
        treatment_payload = schemas.TreatmentCreate(
            patient_id=int(ctx.patient_id),
            tooth_number=int(clean_tooth_key) if clean_tooth_key is not None else None,
            tooth_key=clean_tooth_key,
            diagnosis=clean_diagnosis,
            procedure=clean_procedure,
            doctor_id=None,
            cost=dec_cost,
            discount=Decimal("0.00"),
            notes=clean_notes,
            status=resolved_status,
        )
    except ValidationError as exc:
        raise HTTPException(
            status_code=422,
            detail="Treatment parameters failed canonical schema validation.",
        ) from exc

    created_treatment = await TreatmentService(
        ctx.db, int(ctx.tenant_id), live_actor
    ).create_treatment(treatment_payload, commit=False)
    await ctx.db.flush()

    if ctx.post_commit_hooks is not None:
        tid = int(ctx.tenant_id)
        ctx.post_commit_hooks.append(lambda tid=tid: invalidate_dashboard_cache(tid))
        ctx.post_commit_hooks.append(lambda tid=tid: schedule_dashboard_precompute(tid))

    return ActionWriteOutcome(
        state="succeeded",
        target_entity_type="treatment",
        target_entity_id=str(int(created_treatment.id)),
        outcome_code="treatment_added",
    )


async def _execute_update_tooth_status_writer(
    ctx: ActionExecutionContext,
) -> ActionWriteOutcome:
    """T027 reviewed writer for `update_tooth_status` in caller's root PostgreSQL transaction."""
    from backend import crud, schemas
    from backend.ai.clinical_treatment_semantics import (
        normalize_clinical_tooth_key,
        normalize_tooth_status_condition,
    )
    from backend.services.cache_service import invalidate_dashboard_cache
    from backend.utils.audit_logger import log_admin_action

    _validate_bound_patient_param(ctx)

    allowed_keys = {"patient_name", "tooth_number", "condition", "notes", "patient_id"}
    extra_keys = sorted(set((ctx.params or {}).keys()) - allowed_keys)
    if extra_keys:
        raise HTTPException(
            status_code=422,
            detail=f"Unsupported tooth status parameter(s): {', '.join(extra_keys)}.",
        )

    raw_tooth = ctx.params.get("tooth_number")
    if isinstance(raw_tooth, bool) or raw_tooth in (None, ""):
        raise HTTPException(
            status_code=422, detail="Canonical tooth_number is required before updating tooth status."
        )
    clean_tooth_key = normalize_clinical_tooth_key(raw_tooth)
    if clean_tooth_key is None:
        raise HTTPException(status_code=422, detail="Invalid tooth_number parameter.")

    raw_cond = ctx.params.get("condition")
    if raw_cond in (None, ""):
        raise HTTPException(
            status_code=422, detail="Explicit tooth condition is required before updating tooth status."
        )
    clean_condition = normalize_tooth_status_condition(raw_cond)
    if clean_condition is None:
        raise HTTPException(status_code=422, detail="Unsupported clinical tooth condition.")

    clean_notes: Optional[str] = None
    if ctx.params.get("notes") not in (None, ""):
        raw_notes = ctx.params.get("notes")
        if not isinstance(raw_notes, str):
            raise HTTPException(status_code=422, detail="Tooth status notes must be a string.")
        trimmed_notes = raw_notes.strip()
        if len(trimmed_notes) > 1000:
            raise HTTPException(
                status_code=422, detail="Tooth status notes cannot exceed 1000 characters."
            )
        if trimmed_notes:
            clean_notes = trimmed_notes

    try:
        tooth_payload = schemas.ToothStatusCreate(
            patient_id=int(ctx.patient_id),
            tooth_number=int(clean_tooth_key),
            tooth_key=clean_tooth_key,
            condition=clean_condition,
            notes=clean_notes,
        )
    except ValidationError as exc:
        raise HTTPException(
            status_code=422,
            detail="Tooth status parameters failed canonical schema validation.",
        ) from exc

    lock_key = f"{int(ctx.tenant_id)}:tooth_status:{int(ctx.patient_id)}:{int(clean_tooth_key)}"
    await ctx.db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"),
        {"lock_key": lock_key},
    )
    live_actor, live_patient = await _verify_live_clinical_t027_authority_under_lock(
        ctx, require_treatment_plan_write=False
    )

    updated_status = await crud.update_tooth_status(
        ctx.db, tooth_payload, int(ctx.tenant_id), commit=False
    )
    log_admin_action(
        db=ctx.db,
        admin_user=live_actor,
        action="update",
        entity_type="tooth_status",
        entity_id=updated_status.id,
        details=f"Tooth {clean_tooth_key} status updated to {clean_condition} for patient {int(live_patient.id)}",
    )
    await ctx.db.flush()

    if ctx.post_commit_hooks is not None:
        tid = int(ctx.tenant_id)
        ctx.post_commit_hooks.append(lambda tid=tid: invalidate_dashboard_cache(tid))

    return ActionWriteOutcome(
        state="succeeded",
        target_entity_type="tooth_status",
        target_entity_id=str(int(updated_status.id)),
        outcome_code="tooth_status_updated",
    )


class _ExternalOutcomeUncertainError(RuntimeError):
    """Raised when an external store call fails ambiguously after a durable claim."""


@asynccontextmanager
async def _tenant_knowledge_advisory_lock(
    async_bind: AsyncEngine,
    tenant_id: int,
    *,
    wait: bool = False,
    wait_timeout_seconds: float = 0.06,
) -> AsyncIterator[bool]:
    """Acquire a session-level PostgreSQL advisory lock via bounded nonblocking try-lock polling."""
    lock_key = f"t028:tenant:{int(tenant_id)}:knowledge"
    conn = await async_bind.connect()
    conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
    acquired = False
    try:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + (max(0.0, float(wait_timeout_seconds)) if wait else 0.0)
        while True:
            acquired = bool(
                (
                    await conn.execute(
                        text("SELECT pg_try_advisory_lock(hashtextextended(:lock_key, 0))"),
                        {"lock_key": lock_key},
                    )
                ).scalar()
            )
            if acquired or not wait or loop.time() >= deadline:
                break
            await asyncio.sleep(0.01)
        yield acquired
    finally:
        if acquired:
            try:
                unlocked = bool(
                    (
                        await asyncio.shield(
                            conn.execute(
                                text("SELECT pg_advisory_unlock(hashtextextended(:lock_key, 0))"),
                                {"lock_key": lock_key},
                            )
                        )
                    ).scalar()
                )
                if not unlocked:
                    await conn.invalidate()
            except BaseException:
                try:
                    await conn.invalidate()
                except BaseException:
                    pass
        try:
            await asyncio.shield(conn.close())
        except BaseException:
            try:
                await conn.invalidate()
            except BaseException:
                pass


async def _verify_live_knowledge_t028_authority_under_lock(
    db: AsyncSession,
    *,
    tenant_id: int,
    user_id: int,
    tool_name: str,
    check_write_rollout: bool = True,
) -> models.User:
    """Re-verify live tenant, active actor role, RBAC, capability, and rollout under serialized lock."""
    live_tenant = (
        await db.execute(
            select(models.Tenant)
            .options(
                selectinload(models.Tenant.subscription_plan),
                selectinload(models.Tenant.future_plan),
            )
            .where(models.Tenant.id == int(tenant_id))
            .with_for_update(read=True)
            .execution_options(populate_existing=True)
        )
    ).scalars().first()
    if (
        live_tenant is None
        or getattr(live_tenant, "is_deleted", False)
        or not getattr(live_tenant, "is_active", True)
    ):
        raise HTTPException(
            status_code=403,
            detail="Clinic is no longer active for knowledge updates.",
        )

    live_actor = (
        await db.execute(
            select(models.User)
            .where(
                models.User.tenant_id == int(tenant_id),
                models.User.id == int(user_id),
            )
            .with_for_update(read=True)
            .execution_options(populate_existing=True)
        )
    ).scalars().first()
    if (
        live_actor is None
        or not getattr(live_actor, "is_active", False)
        or getattr(live_actor, "is_deleted", False)
    ):
        raise HTTPException(
            status_code=403,
            detail="Actor is no longer authorized in this clinic.",
        )

    live_executor = ToolExecutor(db, live_actor)
    chat_perm_err = live_executor._permission_error("response")
    if chat_perm_err:
        raise HTTPException(
            status_code=403,
            detail=chat_perm_err.get("message", "ليس لديك صلاحية استخدام المساعد الذكي."),
        )
    perm_err = live_executor._permission_error(tool_name)
    if perm_err:
        raise HTTPException(
            status_code=403,
            detail=perm_err.get("message", "ليس لديك صلاحية لتنفيذ هذا الإجراء."),
        )
    cap_err = await live_executor._commercial_capability_error(tool_name)
    if cap_err:
        raise HTTPException(
            status_code=403,
            detail=cap_err.get("message", "الخدمة غير متاحة وفق الباقة الحالية."),
        )
    if check_write_rollout:
        await _enforce_live_emergency_and_rollout_gates(
            db,
            live_executor=live_executor,
            tenant_id=tenant_id,
            tool_name=tool_name,
        )
    else:
        emergency_block = await evaluate_assistant_emergency_block(db, tenant_id)
        if emergency_block:
            raise_assistant_rollout_http_error(*emergency_block)
    return live_actor


async def _execute_learn_clinic_info_external_writer(
    ctx: ActionExecutionContext,
) -> ActionWriteOutcome:
    """T028 audited external two-phase writer for `learn_clinic_info`."""
    from backend.ai.knowledge_semantics import (
        compute_deterministic_knowledge_doc_id,
        normalize_knowledge_category,
    )
    from backend.services.knowledge_service import (
        KnowledgePersistenceUnavailableError,
        KnowledgeService,
    )

    clean_info = str((ctx.params or {}).get("info_text") or "").strip()
    if not clean_info:
        return ActionWriteOutcome(
            state="failed",
            outcome_code="validation_rejected",
            safe_error_code="validation_rejected",
        )
    category = normalize_knowledge_category((ctx.params or {}).get("category"))
    if category is None:
        return ActionWriteOutcome(
            state="failed",
            outcome_code="validation_rejected",
            safe_error_code="validation_rejected",
        )

    target_doc_id = compute_deterministic_knowledge_doc_id(
        int(ctx.tenant_id),
        ctx.action_id,
        int(ctx.draft_version),
        ctx.payload_digest,
    )
    ksvc = KnowledgeService(int(ctx.tenant_id))
    try:
        ksvc.require_real_store()
    except KnowledgePersistenceUnavailableError as exc:
        raise _ExternalOutcomeUncertainError(str(exc)) from exc

    actor_username = (
        getattr(ctx.user, "full_name", None)
        or getattr(ctx.user, "username", None)
        or f"user-{int(ctx.user_id)}"
    )

    try:
        existing = ksvc.get_item(target_doc_id)
    except Exception as exc:
        raise _ExternalOutcomeUncertainError(
            "Unable to inspect knowledge store prior to write."
        ) from exc

    if existing is not None:
        meta = existing.get("metadata") if isinstance(existing.get("metadata"), dict) else {}
        if (
            meta.get("tenant_id") == int(ctx.tenant_id)
            and str(existing.get("text") or "").strip() == clean_info
            and meta.get("execution_id") == ctx.execution_id
            and meta.get("payload_digest") == ctx.payload_digest
        ):
            return ActionWriteOutcome(
                state="succeeded",
                target_entity_type="knowledge_entry",
                target_entity_id=target_doc_id,
                outcome_code="knowledge_learned",
            )
        return ActionWriteOutcome(
            state="failed",
            outcome_code="target_conflict",
            safe_error_code="target_conflict",
        )

    try:
        ksvc.learn_info(
            clean_info,
            category,
            source="confirmed_assistant",
            doc_id=target_doc_id,
            actor_user_id=int(ctx.user_id),
            actor_username=str(actor_username),
            extra_metadata={
                "action_id": ctx.action_id,
                "draft_version": int(ctx.draft_version),
                "execution_id": ctx.execution_id,
                "payload_digest": ctx.payload_digest,
            },
        )
    except ValueError:
        # Explicit pre-write validation failure -> verify absent before reporting failed
        try:
            if ksvc.get_item(target_doc_id) is None:
                return ActionWriteOutcome(
                    state="failed",
                    outcome_code="validation_rejected",
                    safe_error_code="validation_rejected",
                )
        except Exception as check_exc:
            raise _ExternalOutcomeUncertainError(
                "Knowledge write validation failed and post-check was unreachable."
            ) from check_exc
        raise _ExternalOutcomeUncertainError("Knowledge write threw after storing item.")
    except Exception as exc:
        raise _ExternalOutcomeUncertainError(
            "Knowledge write to persistent store failed ambiguously."
        ) from exc

    try:
        persisted = ksvc.get_item(target_doc_id)
    except Exception as exc:
        raise _ExternalOutcomeUncertainError(
            "Knowledge write read-back verification failed."
        ) from exc

    if persisted is None:
        return ActionWriteOutcome(
            state="failed",
            outcome_code="writer_failed",
            safe_error_code="writer_failed",
        )
    pmeta = persisted.get("metadata") if isinstance(persisted.get("metadata"), dict) else {}
    if (
        pmeta.get("tenant_id") != int(ctx.tenant_id)
        or str(persisted.get("text") or "").strip() != clean_info
        or pmeta.get("execution_id") != ctx.execution_id
    ):
        raise _ExternalOutcomeUncertainError(
            "Persisted knowledge entry did not match expected metadata."
        )

    return ActionWriteOutcome(
        state="succeeded",
        target_entity_type="knowledge_entry",
        target_entity_id=target_doc_id,
        outcome_code="knowledge_learned",
    )


async def _execute_forget_info_external_writer(
    ctx: ActionExecutionContext,
) -> ActionWriteOutcome:
    """T028 audited external two-phase writer for `forget_info`."""
    from backend.ai.knowledge_semantics import validate_knowledge_item_ownership
    from backend.services.knowledge_service import (
        KnowledgePersistenceUnavailableError,
        KnowledgeService,
    )

    item_id = str((ctx.params or {}).get("item_id") or "").strip()
    expected_digest = str((ctx.params or {}).get("snapshot_digest") or "").strip()
    if not item_id or not expected_digest:
        return ActionWriteOutcome(
            state="failed",
            outcome_code="validation_rejected",
            safe_error_code="validation_rejected",
        )

    ksvc = KnowledgeService(int(ctx.tenant_id))
    try:
        ksvc.require_real_store()
        existing = ksvc.get_item(item_id)
    except KnowledgePersistenceUnavailableError as exc:
        raise _ExternalOutcomeUncertainError(str(exc)) from exc
    except Exception as exc:
        raise _ExternalOutcomeUncertainError(
            "Unable to inspect knowledge store prior to deletion."
        ) from exc

    if existing is None:
        return ActionWriteOutcome(
            state="failed",
            outcome_code="target_not_found",
            safe_error_code="target_not_found",
        )

    own_err = validate_knowledge_item_ownership(existing, current_user=ctx.user)
    if own_err is not None:
        return ActionWriteOutcome(
            state="failed",
            outcome_code="permission_denied",
            safe_error_code="permission_denied",
        )

    live_digest = KnowledgeService.compute_item_snapshot_digest(int(ctx.tenant_id), existing)
    if live_digest != expected_digest:
        return ActionWriteOutcome(
            state="failed",
            outcome_code="target_conflict",
            safe_error_code="target_conflict",
        )

    try:
        deleted = ksvc.forget_info(
            item_id,
            execution_id=ctx.execution_id,
            action_id=ctx.action_id,
            draft_version=int(ctx.draft_version),
            payload_digest=ctx.payload_digest,
            snapshot_digest=expected_digest,
            actor_user_id=int(ctx.user_id),
        )
        after = ksvc.get_item(item_id)
    except Exception as exc:
        raise _ExternalOutcomeUncertainError(
            "Knowledge deletion or post-delete verification failed ambiguously."
        ) from exc

    if deleted and after is None:
        return ActionWriteOutcome(
            state="succeeded",
            target_entity_type="knowledge_entry",
            target_entity_id=item_id,
            outcome_code="knowledge_forgotten",
        )
    if not deleted and after is not None:
        return ActionWriteOutcome(
            state="failed",
            outcome_code="target_not_found",
            safe_error_code="target_not_found",
        )
    raise _ExternalOutcomeUncertainError("Knowledge deletion state could not be verified.")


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
    reg.register_writer(
        tool_name="create_appointment",
        writer_version="t024-v1",
        handler=_execute_book_appointment_writer,
        tx_mode="caller_session",
        supports_commit_false=True,
        no_internal_commit=True,
        no_external_io=True,
        reviewed=True,
    )
    reg.register_writer(
        tool_name="smart_book_appointment",
        writer_version="t024-v1",
        handler=_execute_book_appointment_writer,
        tx_mode="caller_session",
        supports_commit_false=True,
        no_internal_commit=True,
        no_external_io=True,
        reviewed=True,
    )
    reg.register_writer(
        tool_name="record_medical_note",
        writer_version="t025-v1",
        handler=_execute_record_medical_note_writer,
        tx_mode="caller_session",
        supports_commit_false=True,
        no_internal_commit=True,
        no_external_io=True,
        reviewed=True,
    )
    reg.register_writer(
        tool_name="create_payment",
        writer_version="t026-v1",
        handler=_execute_create_payment_writer,
        tx_mode="caller_session",
        supports_commit_false=True,
        no_internal_commit=True,
        no_external_io=True,
        reviewed=True,
    )
    reg.register_writer(
        tool_name="add_treatment_voice",
        writer_version="t027-v1",
        handler=_execute_add_treatment_writer,
        tx_mode="caller_session",
        supports_commit_false=True,
        no_internal_commit=True,
        no_external_io=True,
        reviewed=True,
    )
    reg.register_writer(
        tool_name="add_treatment",
        writer_version="t027-v1",
        handler=_execute_add_treatment_writer,
        tx_mode="caller_session",
        supports_commit_false=True,
        no_internal_commit=True,
        no_external_io=True,
        reviewed=True,
    )
    reg.register_writer(
        tool_name="update_tooth_status",
        writer_version="t027-v1",
        handler=_execute_update_tooth_status_writer,
        tx_mode="caller_session",
        supports_commit_false=True,
        no_internal_commit=True,
        no_external_io=True,
        reviewed=True,
    )
    reg.register_writer(
        tool_name="learn_clinic_info",
        writer_version="t028-v1",
        handler=_execute_learn_clinic_info_external_writer,
        tx_mode="external_two_phase",
        supports_commit_false=False,
        no_internal_commit=False,
        no_external_io=False,
        reviewed=True,
    )
    reg.register_writer(
        tool_name="forget_info",
        writer_version="t028-v1",
        handler=_execute_forget_info_external_writer,
        tx_mode="external_two_phase",
        supports_commit_false=False,
        no_internal_commit=False,
        no_external_io=False,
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


def _message_for_execution_state(
    state: str,
    tool_name: str,
    *,
    safe_error_code: Optional[str] = None,
) -> str:
    if state == "succeeded":
        return f"تم تنفيذ وحفظ الإجراء ({tool_name}) بنجاح."
    if state == "executing":
        return f"الإجراء ({tool_name}) قيد التنفيذ حالياً؛ يرجى التحقق لاحقاً دون إعادة إرسال."
    if state == "failed":
        if safe_error_code == "slot_conflict":
            return "تعذر حجز الموعد لوجود تعارض مع موعد آخر في نفس التوقيت؛ لم يتم حفظ الحجز أو تغييره تلقائياً."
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
            message=_message_for_execution_state(
                state, exec_row.tool_name, safe_error_code=safe_err
            ),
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
                allow_reviewed_provenance=True,
                check_write_rollout=False,
                check_emergency=True,
            )
        else:
            # Receipt exists even if conversation/draft was later purged: still enforce live RBAC,
            # commercial capability, emergency block, and patient visibility.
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
            emergency_block = await evaluate_assistant_emergency_block(db, self.tenant_id)
            if emergency_block:
                raise_assistant_rollout_http_error(*emergency_block)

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
            "medical_note": (models.Patient, False),
            "appointment": (models.Appointment, True),
            "payment": (models.Payment, True),
            "treatment": (models.Treatment, True),
            "tooth_status": (models.ToothStatus, True),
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
        elif outcome.target_entity_type in ("patient", "medical_note") and ctx.patient_id is not None and int_id != int(ctx.patient_id):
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
        expected_restore_epoch: Optional[int] = None,
        client_contract_version: Optional[str] = None,
        enforce_http_v2_contract: bool = False,
    ) -> ActionConfirmResult:
        """Validate, lock, claim once in PostgreSQL, run reviewed writer, and commit receipt atomically."""
        _ = trace_id
        from backend.core.client_contract import is_v2_financial_contract_enforced
        from backend.services.assistant_actions_service import (
            AssistantActionsService,
            PAYMENT_TOOL_NAME,
            _normalize_action_run_id,
            _require_cipher,
            _validate_recorded_ai_payment_epoch,
            compute_tool_policy_version,
            enforce_v2_ai_financial_confirm_contract,
            validate_action_target_and_authority,
            verify_action_challenge,
        )

        if header_idempotency_key and header_idempotency_key.strip() != payload.idempotency_key:
            raise HTTPException(
                status_code=409, detail="Conflicting idempotency key between header and body."
            )

        await self._assert_root_transaction_ownership()

        from backend.services.financial_intent_service import (
            FinancialIntentError,
            FinancialIntentService,
        )

        try:
            current_epoch = await FinancialIntentService.verify_restore_gate_and_epoch(
                self.db,
                tenant_id=self.tenant_id,
                expected_restore_epoch=expected_restore_epoch,
            )
        except FinancialIntentError as exc:
            await self.db.rollback()
            raise HTTPException(
                status_code=exc.status_code,
                detail=exc.to_detail(),
            ) from exc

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
        check_now = _as_utc(now) or _utcnow()

        peek_tool_name = (
            await self.db.execute(
                select(AssistantActionDraft.tool_name)
                .where(
                    AssistantActionDraft.tenant_id == self.tenant_id,
                    AssistantActionDraft.owner_user_id == self.user_id,
                    AssistantActionDraft.action_id == action_id,
                )
                .order_by(AssistantActionDraft.version.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        peek_writer = self.writer_registry.get(str(peek_tool_name or ""))
        if peek_writer is not None and peek_writer.tx_mode == "external_two_phase":
            return await self._confirm_external_two_phase_with_lock_hierarchy(
                action_or_draft_id=action_or_draft_id,
                conv_id=conv_id,
                action_id=action_id,
                matched_specific_draft=matched_specific_draft,
                writer=peek_writer,
                payload=payload,
                check_now=check_now,
                cipher=cipher,
                expected_restore_epoch=expected_restore_epoch,
            )

        conv, action_drafts = await actions_svc._lock_conversation_and_drafts(
            conversation_id=conv_id, action_id=action_id, for_update=True
        )
        latest = action_drafts[0]
        target_draft_for_contract = next(
            (d for d in action_drafts if int(d.version) == int(payload.version)),
            latest,
        )
        try:
            enforce_v2_ai_financial_confirm_contract(
                tool_name=target_draft_for_contract.tool_name,
                client_contract_version=client_contract_version,
                header_idempotency_key=header_idempotency_key,
                body_idempotency_key=payload.idempotency_key,
                expected_restore_epoch=expected_restore_epoch,
                enforce_http_v2_contract=enforce_http_v2_contract,
            )
        except HTTPException:
            await self.db.rollback()
            raise
        require_recorded_epoch = bool(
            is_v2_financial_contract_enforced()
            and (enforce_http_v2_contract or expected_restore_epoch is not None)
        )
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
            if (
                target_draft.tool_name == PAYMENT_TOOL_NAME
                or exec_by_key.tool_name == PAYMENT_TOOL_NAME
            ):
                replay_refs = (
                    existing_run.execution_receipt_refs
                    if existing_run is not None
                    and isinstance(existing_run.execution_receipt_refs, dict)
                    else None
                )
                epoch_err = _validate_recorded_ai_payment_epoch(
                    replay_refs,
                    current_epoch=current_epoch,
                    require_recorded_epoch=require_recorded_epoch,
                )
                if epoch_err is not None:
                    await self.db.rollback()
                    raise HTTPException(status_code=epoch_err[0], detail=epoch_err[1])
            await self._revalidate_receipt_access(
                self.db,
                exec_row=exec_by_key,
                conv=conv,
                target_draft=target_draft,
                for_confirm_replay=True,
            )
            replay_writer = self.writer_registry.get(target_draft.tool_name)
            if (
                replay_writer is not None
                and replay_writer.tx_mode == "external_two_phase"
                and exec_by_key.state in ("executing", "uncertain")
            ):
                return await self._reconcile_external_two_phase_replay(
                    actions_svc=actions_svc,
                    conv=conv,
                    target_draft=target_draft,
                    exec_row=exec_by_key,
                    existing_run=existing_run,
                    payload=payload,
                    confirm_fp=confirm_fp,
                    run_client_req_id=run_client_req_id,
                    cipher=cipher,
                )
            if (
                exec_by_key.state == "succeeded"
                and exec_by_key.target_entity_type == "payment"
            ):
                from backend.services.financial_intent_service import (
                    FinancialIntentError,
                    _PG_INT32_MAX,
                    require_exact_money_match,
                )

                raw_target_id = str(exec_by_key.target_entity_id or "").strip()
                parsed_pay_id = int(raw_target_id) if _STRICT_ENTITY_ID_RE.match(raw_target_id) else 0
                if parsed_pay_id <= 0 or parsed_pay_id > _PG_INT32_MAX:
                    await self.db.rollback()
                    raise HTTPException(
                        status_code=409,
                        detail={
                            "code": "financial_intent_reconciliation_required",
                            "reason": "malformed_result_reference",
                            "message": "Stored payment reference for this confirmed action is malformed; manual review is required before retrying.",
                            "reconciliation_required": True,
                            "operation": "ai_action.create_payment",
                        },
                    )
                pay_stmt = select(models.Payment).where(
                    models.Payment.id == parsed_pay_id,
                    models.Payment.tenant_id == self.tenant_id,
                )
                if exec_by_key.patient_id is not None:
                    pay_stmt = pay_stmt.where(
                        models.Payment.patient_id == int(exec_by_key.patient_id)
                    )
                orig_pay = (await self.db.execute(pay_stmt)).scalars().first()
                if orig_pay is None:
                    await self.db.rollback()
                    raise HTTPException(
                        status_code=409,
                        detail={
                            "code": "financial_intent_reconciliation_required",
                            "reason": "original_record_unavailable",
                            "message": "Original payment record for this confirmed action cannot be reconciled; manual review is required before retrying.",
                            "reconciliation_required": True,
                            "operation": "ai_action.create_payment",
                        },
                    )
                if (orig_pay.payment_method or "").strip().lower() != "cash":
                    await self.db.rollback()
                    raise HTTPException(
                        status_code=409,
                        detail={
                            "code": "financial_intent_reconciliation_required",
                            "reason": "original_record_unavailable",
                            "message": "Original payment record for this confirmed action cannot be reconciled; manual review is required before retrying.",
                            "reconciliation_required": True,
                            "operation": "ai_action.create_payment",
                        },
                    )
                if target_draft is not None:
                    replay_params = read_assistant_draft_parameters(target_draft, cipher=cipher)
                    if "amount" in replay_params:
                        try:
                            require_exact_money_match(
                                replay_params["amount"],
                                orig_pay.amount,
                                operation="ai_action.create_payment",
                            )
                        except FinancialIntentError as exc:
                            await self.db.rollback()
                            raise HTTPException(
                                status_code=exc.status_code,
                                detail=exc.to_detail(),
                            ) from exc
                    raw_notes = replay_params.get("notes")
                    expected_notes = (raw_notes.strip() or None) if isinstance(raw_notes, str) else None
                    if orig_pay.notes != expected_notes:
                        await self.db.rollback()
                        raise HTTPException(
                            status_code=409,
                            detail={
                                "code": "financial_intent_reconciliation_required",
                                "reason": "original_record_unavailable",
                                "message": "Original payment record for this confirmed action cannot be reconciled; manual review is required before retrying.",
                                "reconciliation_required": True,
                                "operation": "ai_action.create_payment",
                            },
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
            if target_row.tool_name == PAYMENT_TOOL_NAME:
                epoch_err = _validate_recorded_ai_payment_epoch(
                    existing_run.execution_receipt_refs
                    if isinstance(existing_run.execution_receipt_refs, dict)
                    else None,
                    current_epoch=current_epoch,
                    require_recorded_epoch=require_recorded_epoch,
                )
                if epoch_err is not None:
                    await self.db.rollback()
                    raise HTTPException(status_code=epoch_err[0], detail=epoch_err[1])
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
                allow_reviewed_provenance=True,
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

        if writer.tx_mode == "external_two_phase":
            return await self._execute_external_two_phase_action(
                actions_svc=actions_svc,
                writer=writer,
                conv=conv,
                validated_draft=validated_draft,
                validated=validated,
                payload=payload,
                key_digest=key_digest,
                run_client_req_id=run_client_req_id,
                confirm_fp=confirm_fp,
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
        post_commit_hooks: List[Callable[[], Any]] = []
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
            post_commit_hooks=post_commit_hooks,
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

        created_patient_id: Optional[int] = None
        created_patient_name: Optional[str] = None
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
            if exec_row.target_entity_type == "patient" and exec_row.target_entity_id:
                try:
                    created_patient_id = int(exec_row.target_entity_id)
                    created_patient_name = (
                        await self.db.execute(
                            select(models.Patient.name).where(
                                models.Patient.id == created_patient_id,
                                models.Patient.tenant_id == self.tenant_id,
                                models.Patient.is_deleted.is_(False),
                            )
                        )
                    ).scalar_one_or_none()
                except (TypeError, ValueError):
                    created_patient_id = None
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
        if validated_draft.tool_name == PAYMENT_TOOL_NAME:
            receipt_refs["restore_epoch"] = int(current_epoch)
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

        if outcome.state == "succeeded" and post_commit_hooks:
            for hook in post_commit_hooks:
                try:
                    hook_res = hook()
                    if inspect.isawaitable(hook_res):
                        await hook_res
                except Exception as hook_exc:
                    logger.warning(
                        "Post-commit hook failed after verified commit for action_id=%s (%s)",
                        draft_snapshot["action_id"],
                        type(hook_exc).__name__,
                    )

        if outcome.state == "succeeded":
            try:
                from backend.ai.agent.state_manager import state_manager

                if exec_row.target_entity_type == "patient" and created_patient_id is not None:
                    state_manager.update_session(
                        self.tenant_id,
                        self.user_id,
                        {
                            "active_patient_id": created_patient_id,
                            "active_patient_name": created_patient_name,
                            "pending_confirmation": None,
                        },
                    )
                else:
                    sess = state_manager.get_session(self.tenant_id, self.user_id)
                    pending = sess.pending_confirmation
                    if isinstance(pending, dict) and pending.get("action_id") in (
                        None,
                        validated_draft.action_id,
                    ):
                        state_manager.update_session(
                            self.tenant_id,
                            self.user_id,
                            {"pending_confirmation": None},
                        )
            except Exception:
                pass

        return self._build_result_from_execution(
            exec_row,
            draft=validated_draft,
            idempotency_key=payload.idempotency_key,
            request_id=request_id,
            policy_version=policy_ver,
            replayed=False,
        )

    async def _confirm_external_two_phase_with_lock_hierarchy(
        self,
        *,
        action_or_draft_id: str,
        conv_id: str,
        action_id: str,
        matched_specific_draft: bool,
        writer: ActionWriterSpec,
        payload: ActionDraftConfirmRequest,
        check_now: datetime,
        cipher: Any,
        expected_restore_epoch: Optional[int] = None,
    ) -> ActionConfirmResult:
        """Acquire tenant knowledge advisory lock BEFORE locking SQL rows to prevent lock inversion."""
        from backend.services.assistant_actions_service import (
            AssistantActionsService,
            _normalize_action_run_id,
            compute_tool_policy_version,
            verify_action_challenge,
        )

        try:
            writer.validate_contract()
        except WriterContractError as exc:
            raise NonComposableWriterError(str(exc)) from exc

        key_digest = compute_idempotency_key_digest(payload.idempotency_key)
        run_client_req_id = _normalize_action_run_id(payload.idempotency_key)
        confirm_fp = AssistantActionsService._confirm_fingerprint(
            tenant_id=self.tenant_id,
            user_id=self.user_id,
            action_id=action_id,
            version=payload.version,
            challenge=payload.challenge,
        )

        # Release any pre-lock read snapshot/locks before waiting on or acquiring the tenant advisory lock.
        await self.db.rollback()
        async_bind = self.db.bind
        assert isinstance(async_bind, AsyncEngine)

        async with _tenant_knowledge_advisory_lock(
            async_bind, self.tenant_id, wait=True
        ) as acquired:
            await _bind_postgres_rls_context(
                self.db, tenant_id=self.tenant_id, user_id=self.user_id
            )
            # Re-acquire Level-0 shared restore gate after the pre-lock rollback()
            # and BEFORE any row lock on users/tenants/conversations/drafts so
            # restore <-> external_two_phase lock order remains strictly acyclic.
            from backend.services.financial_intent_service import (
                FinancialIntentError,
                FinancialIntentService,
            )

            try:
                await FinancialIntentService.verify_restore_gate_and_epoch(
                    self.db,
                    tenant_id=self.tenant_id,
                    expected_restore_epoch=expected_restore_epoch,
                )
            except FinancialIntentError as exc:
                await self.db.rollback()
                raise HTTPException(
                    status_code=exc.status_code,
                    detail=exc.to_detail(),
                ) from exc
            live_actor = await _verify_live_knowledge_t028_authority_under_lock(
                self.db,
                tenant_id=self.tenant_id,
                user_id=self.user_id,
                tool_name=writer.tool_name,
                check_write_rollout=False,
            )
            self.user = live_actor

            if not acquired:
                inflight_exec = (
                    await self.db.execute(
                        select(AssistantExecution)
                        .where(
                            AssistantExecution.tenant_id == self.tenant_id,
                            AssistantExecution.owner_user_id == self.user_id,
                            AssistantExecution.idempotency_key_digest == key_digest,
                        )
                        .execution_options(populate_existing=True)
                    )
                ).scalars().first()
                if inflight_exec is not None and inflight_exec.action_id == action_id and int(inflight_exec.draft_version) == int(payload.version):
                    inflight_draft = (
                        await self.db.execute(
                            select(AssistantActionDraft).where(
                                AssistantActionDraft.tenant_id == self.tenant_id,
                                AssistantActionDraft.owner_user_id == self.user_id,
                                AssistantActionDraft.action_id == action_id,
                                AssistantActionDraft.version == int(payload.version),
                            )
                        )
                    ).scalars().first()
                    if inflight_draft is not None and inflight_exec.payload_digest == inflight_draft.payload_digest:
                        verify_action_challenge(
                            challenge=payload.challenge,
                            draft=inflight_draft,
                            tenant_id=self.tenant_id,
                            owner_user_id=self.user_id,
                            expected_version=payload.version,
                            now=check_now,
                            cipher=cipher,
                            check_expiry=False,
                        )
                        res = self._build_result_from_execution(
                            inflight_exec,
                            draft=inflight_draft,
                            idempotency_key=payload.idempotency_key,
                            request_id=inflight_exec.id,
                            policy_version=compute_tool_policy_version(inflight_draft.tool_name),
                            replayed=True,
                        )
                        await self.db.rollback()
                        return res
                await self.db.rollback()
                raise HTTPException(
                    status_code=409,
                    detail="Another clinic knowledge confirmation is currently in progress; please retry.",
                )

            actions_svc = AssistantActionsService(
                self.db,
                live_actor,
                tenant_id=self.tenant_id,
                writer_registry=self.writer_registry,
                fresh_session_factory=self.fresh_session_factory,
            )
            conv, action_drafts = await actions_svc._lock_conversation_and_drafts(
                conversation_id=conv_id, action_id=action_id, for_update=True
            )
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
            exec_by_key = next(
                (e for e in exec_rows if e.idempotency_key_digest == key_digest), None
            )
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
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            ).scalars().first()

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
                if exec_by_key.state in ("executing", "uncertain"):
                    return await self._reconcile_external_two_phase_replay(
                        actions_svc=actions_svc,
                        conv=conv,
                        target_draft=target_draft,
                        exec_row=exec_by_key,
                        existing_run=existing_run,
                        payload=payload,
                        confirm_fp=confirm_fp,
                        run_client_req_id=run_client_req_id,
                        cipher=cipher,
                        live_actor=live_actor,
                    )
                return self._build_result_from_execution(
                    exec_by_key,
                    draft=target_draft,
                    idempotency_key=payload.idempotency_key,
                    request_id=existing_run.id if existing_run is not None else exec_by_key.id,
                    policy_version=compute_tool_policy_version(target_draft.tool_name),
                    replayed=True,
                )

            if exec_by_identity is not None:
                raise HTTPException(
                    status_code=409,
                    detail=f"Action draft version is already '{exec_by_identity.state}' under another request.",
                )

            _, validated_draft, validated, _, _ = (
                await actions_svc._validate_locked_draft_for_confirmation(
                    action_or_draft_id=action_or_draft_id,
                    payload=payload,
                    conv=conv,
                    action_drafts=action_drafts,
                    matched_specific_draft=matched_specific_draft,
                    now=check_now,
                    cipher=cipher,
                )
            )
            if compute_payload_digest(validated.params) != validated_draft.payload_digest:
                raise HTTPException(
                    status_code=409, detail="Action draft payload digest verification failed."
                )

            await _enforce_live_emergency_and_rollout_gates(
                self.db,
                live_executor=ToolExecutor(self.db, live_actor),
                tenant_id=self.tenant_id,
                tool_name=writer.tool_name,
            )

            return await self._execute_external_two_phase_action(
                actions_svc=actions_svc,
                writer=writer,
                conv=conv,
                validated_draft=validated_draft,
                validated=validated,
                payload=payload,
                key_digest=key_digest,
                run_client_req_id=run_client_req_id,
                confirm_fp=confirm_fp,
                live_actor=live_actor,
            )

    async def _reconcile_external_two_phase_replay(
        self,
        *,
        actions_svc: Any,
        conv: AssistantConversation,
        target_draft: AssistantActionDraft,
        exec_row: AssistantExecution,
        existing_run: Optional[AssistantRequestRun],
        payload: ActionDraftConfirmRequest,
        confirm_fp: str,
        run_client_req_id: str,
        cipher: Any,
        live_actor: Optional[models.User] = None,
    ) -> ActionConfirmResult:
        """Recover an interrupted two-phase external knowledge execution via read-only store inspection."""
        from backend.ai.knowledge_semantics import (
            FORGET_KNOWLEDGE_TOOL,
            LEARN_KNOWLEDGE_TOOL,
            compute_deterministic_knowledge_doc_id,
        )
        from backend.services.assistant_actions_service import compute_tool_policy_version
        from backend.services.knowledge_service import (
            KnowledgePersistenceUnavailableError,
            KnowledgeService,
        )
        from backend.utils.audit_logger import log_admin_action

        _ = actions_svc
        actor = live_actor or self.user
        policy_ver = compute_tool_policy_version(target_draft.tool_name)
        req_id = existing_run.id if existing_run is not None else exec_row.id

        try:
            draft_params = read_assistant_draft_parameters(target_draft, cipher=cipher)
        except (EncryptionError, DecryptionError) as exc:
            raise HTTPException(
                status_code=503, detail="Action draft parameters cannot be decrypted."
            ) from exc

        existing_refs: Dict[str, Any] = (
            dict(existing_run.execution_receipt_refs)
            if (existing_run is not None and isinstance(existing_run.execution_receipt_refs, dict))
            else {}
        )
        recorded_internal_target = str(
            exec_row.target_entity_id
            or existing_refs.get("internal_target_entity_id")
            or ""
        ).strip()
        expected_collection_id = str(existing_refs.get("store_collection_id") or "").strip()

        target_id = recorded_internal_target
        target_valid = True
        if target_draft.tool_name == LEARN_KNOWLEDGE_TOOL:
            expected_doc_id = compute_deterministic_knowledge_doc_id(
                self.tenant_id,
                target_draft.action_id,
                int(target_draft.version),
                target_draft.payload_digest,
            )
            if not target_id:
                target_id = expected_doc_id
            elif target_id != expected_doc_id:
                target_valid = False
        elif target_draft.tool_name == FORGET_KNOWLEDGE_TOOL:
            param_item_id = str(draft_params.get("item_id") or "").strip()
            if not target_id:
                target_id = param_item_id
            elif param_item_id and target_id != param_item_id:
                target_valid = False

        ksvc = KnowledgeService(self.tenant_id)
        store_reachable = True
        live_collection_id = ""
        live_item: Optional[Dict[str, Any]] = None
        if not target_id or not target_valid:
            store_reachable = False
        else:
            try:
                store = ksvc.require_real_store()
                live_collection_id = str(
                    getattr(getattr(store, "collection", None), "id", "") or ""
                ).strip()
                if (
                    expected_collection_id
                    and live_collection_id
                    and expected_collection_id != live_collection_id
                ):
                    store_reachable = False
                else:
                    live_item = ksvc.get_item(target_id)
            except (KnowledgePersistenceUnavailableError, Exception):
                store_reachable = False

        new_state: Optional[str] = None
        new_outcome_code: Optional[str] = None
        new_error_code: Optional[str] = None
        audit_details: Optional[str] = None

        if not target_valid:
            new_state = "failed"
            new_outcome_code = "target_conflict"
            new_error_code = "target_conflict"
        elif not store_reachable:
            new_state = "uncertain"
            new_outcome_code = "execution_uncertain"
            new_error_code = "execution_uncertain"
        elif target_draft.tool_name == LEARN_KNOWLEDGE_TOOL:
            expected_text = str(draft_params.get("info_text") or "").strip()
            if live_item is not None:
                meta = (
                    live_item.get("metadata")
                    if isinstance(live_item.get("metadata"), dict)
                    else {}
                )
                if (
                    meta.get("tenant_id") == self.tenant_id
                    and str(live_item.get("text") or "").strip() == expected_text
                    and meta.get("execution_id") == exec_row.id
                    and meta.get("payload_digest") == exec_row.payload_digest
                ):
                    new_state = "succeeded"
                    new_outcome_code = "knowledge_learned"
                    audit_details = (
                        f"Reconciled clinic knowledge entry {target_id} "
                        f"(category={meta.get('category', 'general')})"
                    )
                else:
                    new_state = "failed"
                    new_outcome_code = "target_conflict"
                    new_error_code = "target_conflict"
            else:
                new_state = "failed"
                new_outcome_code = "execution_failed"
                new_error_code = "execution_failed"
        elif target_draft.tool_name == FORGET_KNOWLEDGE_TOOL:
            expected_snap = str(draft_params.get("snapshot_digest") or "").strip()
            del_record = None
            try:
                del_record = ksvc.get_deletion_record(target_id)
            except Exception:
                del_record = None
            if live_item is None:
                other_deleted = (
                    await self.db.execute(
                        select(AssistantExecution.id).where(
                            AssistantExecution.tenant_id == self.tenant_id,
                            AssistantExecution.id != exec_row.id,
                            AssistantExecution.tool_name == FORGET_KNOWLEDGE_TOOL,
                            AssistantExecution.target_entity_id == target_id,
                            AssistantExecution.state == "succeeded",
                        )
                    )
                ).scalars().first()
                if other_deleted is not None:
                    new_state = "failed"
                    new_outcome_code = "target_not_found"
                    new_error_code = "target_not_found"
                elif (
                    isinstance(del_record, dict)
                    and del_record.get("tenant_id") == self.tenant_id
                    and del_record.get("doc_id") == target_id
                    and del_record.get("execution_id") == exec_row.id
                    and del_record.get("payload_digest") == exec_row.payload_digest
                    and (not expected_snap or del_record.get("snapshot_digest") == expected_snap)
                ):
                    new_state = "succeeded"
                    new_outcome_code = "knowledge_forgotten"
                    audit_details = f"Reconciled deletion of clinic knowledge entry {target_id}"
                elif isinstance(del_record, dict) and del_record.get("execution_id") != exec_row.id:
                    new_state = "failed"
                    new_outcome_code = "target_not_found"
                    new_error_code = "target_not_found"
                else:
                    # Unchecked absence with no durable deletion attribution for this execution -> remain uncertain
                    new_state = "uncertain"
                    new_outcome_code = "execution_uncertain"
                    new_error_code = "execution_uncertain"
            else:
                live_digest = KnowledgeService.compute_item_snapshot_digest(
                    self.tenant_id, live_item
                )
                if live_digest != expected_snap:
                    new_state = "failed"
                    new_outcome_code = "target_conflict"
                    new_error_code = "target_conflict"
                else:
                    new_state = "failed"
                    new_outcome_code = "execution_failed"
                    new_error_code = "execution_failed"

        if new_state is None:
            return self._build_result_from_execution(
                exec_row,
                draft=target_draft,
                idempotency_key=payload.idempotency_key,
                request_id=req_id,
                policy_version=policy_ver,
                replayed=True,
            )

        completed_now = _utcnow()
        if completed_now < (_as_utc(exec_row.started_at) or completed_now):
            completed_now = _as_utc(exec_row.started_at) or completed_now

        exec_row.state = new_state
        exec_row.outcome_code = new_outcome_code
        exec_row.safe_error_code = new_error_code
        exec_row.completed_at = completed_now
        if new_state == "succeeded":
            exec_row.target_entity_type = "knowledge_entry"
            exec_row.target_entity_id = target_id
        elif new_state == "failed":
            exec_row.target_entity_type = None
            exec_row.target_entity_id = None
        else:
            exec_row.target_entity_type = "knowledge_entry"
            exec_row.target_entity_id = target_id or None
        target_draft.state = new_state

        if new_state == "succeeded" and audit_details:
            log_admin_action(
                db=self.db,
                admin_user=actor,
                action="delete" if target_draft.tool_name == FORGET_KNOWLEDGE_TOOL else "create",
                entity_type="knowledge_entry",
                details=audit_details,
                tenant_id=self.tenant_id,
            )

        receipt_refs: Dict[str, Any] = {
            "version": 1,
            "operation": "action_confirm",
            "action_id": target_draft.action_id,
            "draft_id": target_draft.id,
            "draft_version": int(target_draft.version),
            "execution_id": exec_row.id,
            "tool": AIQuotaService._safe_tool(target_draft.tool_name),
            "tool_version": target_draft.tool_version or "1",
            "policy_version": policy_ver,
            "payload_digest": target_draft.payload_digest,
            "request_fingerprint": confirm_fp,
            "internal_target_entity_type": "knowledge_entry" if target_id else None,
            "internal_target_entity_id": target_id or None,
            "store_collection_id": expected_collection_id or live_collection_id or None,
            "execution_status": new_state,
            "outcome": new_outcome_code,
            "target_entity_type": "knowledge_entry" if new_state == "succeeded" else None,
            "target_entity_id": target_id if new_state == "succeeded" else None,
            "saved": new_state == "succeeded",
            "executed": new_state == "succeeded",
        }
        if existing_run is None:
            run_id = str(uuid.uuid4())
            existing_run = AssistantRequestRun(
                id=run_id,
                tenant_id=self.tenant_id,
                owner_user_id=self.user_id,
                conversation_id=conv.id,
                client_request_id=run_client_req_id,
                provider_profile_id="local",
                limit_group="local",
                model_name="local",
                dispatch_state=new_state,
                safe_error_code=new_error_code,
                execution_receipt_refs=receipt_refs,
                diagnostic_expires_at=default_diagnostic_expires_at(),
            )
            self.db.add(existing_run)
            req_id = run_id
        else:
            existing_run.dispatch_state = new_state
            existing_run.safe_error_code = new_error_code
            existing_run.execution_receipt_refs = receipt_refs
            req_id = existing_run.id

        draft_snapshot = {
            "action_id": target_draft.action_id,
            "draft_id": target_draft.id,
            "conversation_id": target_draft.conversation_id,
            "tool_name": target_draft.tool_name,
            "tool_version": target_draft.tool_version or "1",
            "version": int(target_draft.version),
            "patient_id": target_draft.patient_id,
            "care_session_id": target_draft.care_session_id,
            "payload_digest": target_draft.payload_digest,
        }
        await self.db.flush()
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
        except Exception:
            try:
                await self.db.rollback()
            except Exception:
                pass
            return await self._fresh_lookup_after_commit_uncertainty(
                draft_snapshot=draft_snapshot,
                key_digest=exec_row.idempotency_key_digest,
                idempotency_key=payload.idempotency_key,
                policy_version=policy_ver,
                fallback_request_id=req_id,
            )

        if not root_commit_verified:
            return await self._fresh_lookup_after_commit_uncertainty(
                draft_snapshot=draft_snapshot,
                key_digest=exec_row.idempotency_key_digest,
                idempotency_key=payload.idempotency_key,
                policy_version=policy_ver,
                fallback_request_id=req_id,
            )

        return self._build_result_from_execution(
            exec_row,
            draft=target_draft,
            idempotency_key=payload.idempotency_key,
            request_id=req_id,
            policy_version=policy_ver,
            replayed=True,
        )

    async def _execute_external_two_phase_action(
        self,
        *,
        actions_svc: Any,
        writer: ActionWriterSpec,
        conv: AssistantConversation,
        validated_draft: AssistantActionDraft,
        validated: Any,
        payload: ActionDraftConfirmRequest,
        key_digest: str,
        run_client_req_id: str,
        confirm_fp: str,
        live_actor: Optional[models.User] = None,
    ) -> ActionConfirmResult:
        """Execute an audited two-phase external knowledge action (PG claim -> Chroma -> PG receipt)."""
        from backend.ai.knowledge_semantics import (
            FORGET_KNOWLEDGE_TOOL,
            compute_deterministic_knowledge_doc_id,
            validate_knowledge_item_ownership,
        )
        from backend.services.assistant_actions_service import compute_tool_policy_version
        from backend.services.knowledge_service import (
            KnowledgePersistenceUnavailableError,
            KnowledgeService,
        )
        from backend.utils.audit_logger import log_admin_action

        actor = live_actor or self.user
        policy_ver = compute_tool_policy_version(validated_draft.tool_name)
        action_id = validated_draft.action_id
        draft_id = validated_draft.id
        draft_version = int(validated_draft.version)
        conversation_id = conv.id
        draft_snapshot = {
            "action_id": action_id,
            "draft_id": draft_id,
            "conversation_id": conversation_id,
            "tool_name": validated_draft.tool_name,
            "tool_version": validated_draft.tool_version or "1",
            "version": draft_version,
            "patient_id": None,
            "care_session_id": None,
            "payload_digest": validated_draft.payload_digest,
        }

        # Re-verify persistent store & live target preconditions under held tenant serialization lock
        ksvc = KnowledgeService(self.tenant_id)
        try:
            store = ksvc.require_real_store()
            store_collection_id = str(
                getattr(getattr(store, "collection", None), "id", "") or ""
            ).strip()
        except KnowledgePersistenceUnavailableError as exc:
            await self.db.rollback()
            raise HTTPException(
                status_code=503,
                detail="Persistent clinic knowledge store is unavailable.",
            ) from exc

        if validated_draft.tool_name == FORGET_KNOWLEDGE_TOOL:
            target_doc_id = str(validated.params.get("item_id") or "").strip()
            try:
                live_item = ksvc.get_item(target_doc_id)
            except Exception as exc:
                await self.db.rollback()
                raise HTTPException(
                    status_code=503,
                    detail="Persistent clinic knowledge store is unavailable.",
                ) from exc
            if live_item is None:
                await self.db.rollback()
                raise HTTPException(
                    status_code=409,
                    detail="Knowledge item no longer exists in this clinic.",
                )
            own_err = validate_knowledge_item_ownership(live_item, current_user=actor)
            if own_err is not None:
                await self.db.rollback()
                raise HTTPException(status_code=403, detail=own_err[1])
            live_digest = KnowledgeService.compute_item_snapshot_digest(
                self.tenant_id, live_item
            )
            if live_digest != validated.params.get("snapshot_digest"):
                await self.db.rollback()
                raise HTTPException(
                    status_code=409,
                    detail="Knowledge item changed since preview; please create a new draft.",
                )
        else:
            target_doc_id = compute_deterministic_knowledge_doc_id(
                self.tenant_id,
                action_id,
                draft_version,
                validated_draft.payload_digest,
            )

        # Phase 1: Durable PostgreSQL 'executing' claim + pending receipt committed BEFORE external mutation
        claim_now = _utcnow()
        execution_id = str(uuid.uuid4())
        request_id = str(uuid.uuid4())
        exec_row = AssistantExecution(
            id=execution_id,
            tenant_id=self.tenant_id,
            owner_user_id=self.user_id,
            conversation_id=conversation_id,
            draft_id=draft_id,
            action_id=action_id,
            draft_version=draft_version,
            group_id=validated_draft.group_id,
            depends_on_action_id=validated_draft.depends_on_action_id,
            tool_name=validated_draft.tool_name,
            tool_version=validated_draft.tool_version or "1",
            idempotency_key_digest=key_digest,
            payload_digest=validated_draft.payload_digest,
            state="executing",
            patient_id=None,
            care_session_id=None,
            target_entity_type="knowledge_entry",
            target_entity_id=target_doc_id,
            started_at=claim_now,
        )
        phase1_refs: Dict[str, Any] = {
            "version": 1,
            "operation": "action_confirm",
            "action_id": action_id,
            "draft_id": draft_id,
            "draft_version": draft_version,
            "execution_id": execution_id,
            "tool": AIQuotaService._safe_tool(validated_draft.tool_name),
            "tool_version": validated_draft.tool_version or "1",
            "policy_version": policy_ver,
            "payload_digest": validated_draft.payload_digest,
            "request_fingerprint": confirm_fp,
            "internal_target_entity_type": "knowledge_entry",
            "internal_target_entity_id": target_doc_id,
            "store_collection_id": store_collection_id or None,
            "execution_status": "executing",
            "outcome": "execution_in_progress",
            "target_entity_type": None,
            "target_entity_id": None,
            "saved": False,
            "executed": False,
        }
        phase1_run = AssistantRequestRun(
            id=request_id,
            tenant_id=self.tenant_id,
            owner_user_id=self.user_id,
            conversation_id=conversation_id,
            client_request_id=run_client_req_id,
            provider_profile_id="local",
            limit_group="local",
            model_name="local",
            dispatch_state="pending",
            safe_error_code=None,
            execution_receipt_refs=phase1_refs,
            diagnostic_expires_at=default_diagnostic_expires_at(),
        )
        validated_draft.state = "executing"
        validated_draft.confirmed_at = claim_now
        self.db.add(exec_row)
        self.db.add(phase1_run)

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

        p1_commit_verified = False
        sync_conn_p1 = (await self.db.connection()).sync_connection

        def _on_p1_commit(conn: Any) -> None:
            nonlocal p1_commit_verified
            if not conn.in_nested_transaction():
                p1_commit_verified = True

        event.listen(sync_conn_p1, "commit", _on_p1_commit)
        try:
            try:
                await self.db.commit()
            finally:
                if event.contains(sync_conn_p1, "commit", _on_p1_commit):
                    event.remove(sync_conn_p1, "commit", _on_p1_commit)
        except IntegrityError as exc:
            await self.db.rollback()
            await _bind_postgres_rls_context(
                self.db, tenant_id=self.tenant_id, user_id=self.user_id
            )
            raise HTTPException(
                status_code=409,
                detail="Action draft execution claim conflicted during commit.",
            ) from exc
        except Exception:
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

        if not p1_commit_verified:
            return await self._fresh_lookup_after_commit_uncertainty(
                draft_snapshot=draft_snapshot,
                key_digest=key_digest,
                idempotency_key=payload.idempotency_key,
                policy_version=policy_ver,
                fallback_request_id=request_id,
            )

        # External Store Mutation (outside PG transaction, under held tenant knowledge lock)
        exec_ctx = ActionExecutionContext(
            db=self.db,
            user=actor,
            tenant_id=self.tenant_id,
            user_id=self.user_id,
            execution_id=execution_id,
            action_id=action_id,
            draft_id=draft_id,
            draft_version=draft_version,
            tool_name=validated_draft.tool_name,
            tool_version=validated_draft.tool_version or "1",
            payload_digest=validated_draft.payload_digest,
            idempotency_key_digest=key_digest,
            patient=None,
            care_session=None,
            patient_id=None,
            care_session_id=None,
            params=MappingProxyType(dict(validated.params)),
            post_commit_hooks=None,
        )

        phase2_state: str
        outcome: Optional[ActionWriteOutcome] = None
        try:
            outcome = await writer.handler(exec_ctx)
            phase2_state = outcome.state
        except _ExternalOutcomeUncertainError as exc:
            logger.warning(
                "External knowledge store outcome uncertain for action_id=%s (%s)",
                action_id,
                type(exc).__name__,
            )
            phase2_state = "uncertain"
        except Exception as exc:
            logger.warning(
                "Unexpected external knowledge store exception for action_id=%s (%s)",
                action_id,
                type(exc).__name__,
            )
            phase2_state = "uncertain"

        # Phase 2: Re-lock PG rows (under already-held tenant knowledge lock) and commit authoritative receipt
        await _bind_postgres_rls_context(
            self.db, tenant_id=self.tenant_id, user_id=self.user_id
        )
        # Phase 2 is internal settlement of a claim that was already committed
        # in phase 1.  It must succeed even if DELETE/retention soft-deleted,
        # tombstoned or purged the conversation while the external write was in
        # flight; `_lock_conversation_and_drafts` is for NEW execution/public
        # access and would wrongly reject that prior claim.  Exact
        # tenant+owner+action+version binding is preserved by the helper.
        conv_locked, locked_drafts = (
            await actions_svc._lock_conversation_and_drafts_for_settlement(
                conversation_id=conversation_id,
                action_id=action_id,
                draft_version=draft_version,
            )
        )
        locked_draft = next(
            (d for d in locked_drafts if int(d.version) == draft_version),
            locked_drafts[0],
        )
        locked_exec = (
            await self.db.execute(
                select(AssistantExecution)
                .where(
                    AssistantExecution.id == execution_id,
                    AssistantExecution.tenant_id == self.tenant_id,
                    AssistantExecution.owner_user_id == self.user_id,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalars().one()
        # R3: the internal settlement seam may only finalize the *exact* claim
        # committed in phase 1.  Re-bind every identity component plus the
        # content-free digest and the expected open state under the held lock;
        # a mismatch fails closed rather than settling an unrelated execution.
        if (
            str(locked_exec.conversation_id) != str(conversation_id)
            or str(locked_exec.action_id) != str(action_id)
            or locked_exec.draft_id != draft_id
            or int(locked_exec.draft_version) != int(draft_version)
            or locked_exec.payload_digest != exec_ctx.payload_digest
            or locked_exec.idempotency_key_digest != key_digest
            or locked_exec.state not in ("executing", "uncertain")
            or locked_draft.id != draft_id
            or locked_draft.payload_digest != exec_ctx.payload_digest
            or int(locked_draft.version) != int(draft_version)
        ):
            raise HTTPException(
                status_code=409,
                detail="Committed claim identity changed before settlement.",
            )
        locked_run = (
            await self.db.execute(
                select(AssistantRequestRun)
                .where(
                    AssistantRequestRun.id == request_id,
                    AssistantRequestRun.tenant_id == self.tenant_id,
                    AssistantRequestRun.owner_user_id == self.user_id,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalars().first()

        completed_now = _utcnow()
        if completed_now < claim_now:
            completed_now = claim_now

        if phase2_state == "succeeded" and outcome is not None:
            locked_exec.state = "succeeded"
            locked_exec.target_entity_type = _normalize_target_entity_type(
                outcome.target_entity_type
            )
            locked_exec.target_entity_id = _normalize_target_entity_id(
                outcome.target_entity_id
            )
            if not locked_exec.target_entity_type or not locked_exec.target_entity_id:
                raise NonComposableWriterError(
                    "External knowledge writer succeeded without bounded target entity ref."
                )
            locked_exec.outcome_code = (
                _normalize_outcome_code(
                    outcome.outcome_code, default="execution_succeeded"
                )
                or "execution_succeeded"
            )
            locked_exec.safe_error_code = None
            locked_exec.completed_at = completed_now
            locked_draft.state = "succeeded"
            run_dispatch_state = "succeeded"
            run_exec_status = "succeeded"
            run_outcome = locked_exec.outcome_code
            is_saved = True
            is_executed = True
            log_admin_action(
                db=self.db,
                admin_user=actor,
                action="delete" if locked_draft.tool_name == FORGET_KNOWLEDGE_TOOL else "create",
                entity_type="knowledge_entry",
                details=(
                    f"{locked_draft.tool_name} entry {locked_exec.target_entity_id} "
                    f"via execution {execution_id}"
                ),
                tenant_id=self.tenant_id,
            )
        elif phase2_state == "failed" and outcome is not None:
            locked_exec.state = "failed"
            locked_exec.target_entity_type = None
            locked_exec.target_entity_id = None
            locked_exec.outcome_code = (
                _normalize_outcome_code(outcome.outcome_code, default="execution_failed")
                or "execution_failed"
            )
            locked_exec.safe_error_code = (
                _normalize_safe_error_code(
                    outcome.safe_error_code, default="execution_failed"
                )
                or "execution_failed"
            )
            locked_exec.completed_at = completed_now
            locked_draft.state = "failed"
            run_dispatch_state = "failed"
            run_exec_status = "failed"
            run_outcome = locked_exec.outcome_code
            is_saved = False
            is_executed = False
        else:
            locked_exec.state = "uncertain"
            # Preserve internal claim target identity on AssistantExecution for replay reconciliation!
            locked_exec.target_entity_type = "knowledge_entry"
            locked_exec.target_entity_id = target_doc_id
            locked_exec.outcome_code = "execution_uncertain"
            locked_exec.safe_error_code = "execution_uncertain"
            locked_exec.completed_at = completed_now
            locked_draft.state = "uncertain"
            run_dispatch_state = "uncertain"
            run_exec_status = "uncertain"
            run_outcome = "execution_uncertain"
            is_saved = False
            is_executed = False

        receipt_refs: Dict[str, Any] = {
            "version": 1,
            "operation": "action_confirm",
            "action_id": locked_draft.action_id,
            "draft_id": locked_draft.id,
            "draft_version": int(locked_draft.version),
            "execution_id": execution_id,
            "tool": AIQuotaService._safe_tool(locked_draft.tool_name),
            "tool_version": locked_draft.tool_version or "1",
            "policy_version": policy_ver,
            "payload_digest": locked_draft.payload_digest,
            "request_fingerprint": confirm_fp,
            "internal_target_entity_type": "knowledge_entry",
            "internal_target_entity_id": target_doc_id,
            "store_collection_id": store_collection_id or None,
            "execution_status": run_exec_status,
            "outcome": run_outcome,
            "target_entity_type": locked_exec.target_entity_type if is_saved else None,
            "target_entity_id": locked_exec.target_entity_id if is_saved else None,
            "saved": is_saved,
            "executed": is_executed,
        }
        if locked_run is not None:
            locked_run.dispatch_state = run_dispatch_state
            locked_run.safe_error_code = locked_exec.safe_error_code
            locked_run.execution_receipt_refs = receipt_refs
        else:
            run_row = AssistantRequestRun(
                id=request_id,
                tenant_id=self.tenant_id,
                owner_user_id=self.user_id,
                conversation_id=conv_locked.id,
                client_request_id=run_client_req_id,
                provider_profile_id="local",
                limit_group="local",
                model_name="local",
                dispatch_state=run_dispatch_state,
                safe_error_code=locked_exec.safe_error_code,
                execution_receipt_refs=receipt_refs,
                diagnostic_expires_at=default_diagnostic_expires_at(),
            )
            self.db.add(run_row)
        await self.db.flush()

        p2_commit_verified = False
        sync_conn_p2 = (await self.db.connection()).sync_connection

        def _on_p2_commit(conn: Any) -> None:
            nonlocal p2_commit_verified
            if not conn.in_nested_transaction():
                p2_commit_verified = True

        event.listen(sync_conn_p2, "commit", _on_p2_commit)
        try:
            try:
                await self.db.commit()
            finally:
                if event.contains(sync_conn_p2, "commit", _on_p2_commit):
                    event.remove(sync_conn_p2, "commit", _on_p2_commit)
        except Exception as p2_exc:
            logger.warning(
                "Phase 2 commit uncertainty for knowledge action_id=%s (%s)",
                action_id,
                type(p2_exc).__name__,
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

        if not p2_commit_verified:
            return await self._fresh_lookup_after_commit_uncertainty(
                draft_snapshot=draft_snapshot,
                key_digest=key_digest,
                idempotency_key=payload.idempotency_key,
                policy_version=policy_ver,
                fallback_request_id=request_id,
            )

        if phase2_state == "succeeded":
            try:
                from backend.ai.agent.state_manager import state_manager

                sess = state_manager.get_session(self.tenant_id, self.user_id)
                pending = sess.pending_confirmation
                if isinstance(pending, dict) and pending.get("action_id") in (
                    None,
                    locked_draft.action_id,
                ):
                    state_manager.update_session(
                        self.tenant_id,
                        self.user_id,
                        {"pending_confirmation": None},
                    )
            except Exception:
                pass

        return self._build_result_from_execution(
            locked_exec,
            draft=locked_draft,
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
