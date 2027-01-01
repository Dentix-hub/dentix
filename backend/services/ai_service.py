from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import Text, and_, cast, func, or_, select
from sqlalchemy.exc import IntegrityError
from datetime import datetime, timedelta, timezone
import inspect
import json
import logging
import os
import re
import time
import uuid
from fastapi import HTTPException
from types import SimpleNamespace
from unittest.mock import Mock
from typing import Optional, List, Dict, Any

from backend import models
from backend.schemas.ai import AIQueryResponse
from backend.schemas.assistant_conversations import (
    AssistantActionDraftPreview,
    AssistantSourceRef,
    AssistantTurnResult,
    ConversationSendRequest,
)
from backend.ai.agent.core import get_agent
from backend.ai.config import get_fast_model
from backend.ai.read_provenance import project_read_result
from backend.ai.provider_gateway import (
    ProviderDispatchError,
    ProviderGatewayDeniedError,
    ProviderOutcome,
    _extract_usage,
)
from backend.ai.executor import CLINICAL_NATIVE_WRITE_TOOLS, ToolExecutor
from backend.ai.tools.security import get_tool_risk
from backend.ai.validation_layer import AIValidationLayer
from backend.ai.security.sanitizer import AISanitizer
from backend.ai.errors import AIException, AIValidationError
from backend.ai.privacy.scrubber import contains_decodable_json_payload
from backend.ai.policy.execution_policy import policy_engine
from backend.ai.agent.state_manager import state_manager
from backend.ai.tools.definitions import APPROVED_CATALOG_TOOL_NAMES
from backend.ai.tools.registry import tool_registry
from backend.core.money import (
    extract_author_payment_amount,
    format_canonical_money,
    format_canonical_nonnegative_money,
    parse_exact_egp_money,
    parse_nonnegative_egp_money,
)
from backend.core.permissions import Permission, has_permission
from backend.services.visibility_service import get_visibility_service
from backend.services.ai_egress_policy import AIEgressDenied
from backend.services.commercial_ai_guard import (
    evaluate_commercial_ai_access,
    async_evaluate_commercial_ai_access,
)
from backend.services.ai_quota_service import (
    AIQuotaService,
    AIQuotaExhaustedError,
    IdempotencyConflictError,
    InvalidReservationTransitionError,
    QuotaSettlementEvidence,
    QuotaSettlementOutcome,
    ReservationNotFoundError,
    ScopeMismatchError,
)
from backend.models.ai_accounting import ReservationStatus
from backend.models.assistant import (
    CONFIRMATION_TTL_MINUTES,
    CONVERSATION_RETENTION_DAYS,
    AssistantActionDraft,
    AssistantConversation,
    AssistantDeletionRecord,
    AssistantExecution,
    AssistantMessage,
    AssistantRequestRun,
    default_conversation_expires_at,
    default_diagnostic_expires_at,
)
from backend.services.assistant_conversations_service import (
    _bind_postgres_rls_context,
    _extract_public_source_refs,
    _merge_message_source_refs,
    _validate_and_canonicalize_source_refs,
    is_message_provider_excluded,
)
from backend.services.assistant_rollout_service import (
    evaluate_assistant_emergency_block,
    evaluate_assistant_surface_access,
)
from backend.services.assistant_storage import (
    persisted_message_anchor,
    read_assistant_draft_parameters,
    read_assistant_message_content,
    store_assistant_action_draft,
    store_assistant_message,
)
from backend.services.assistant_application_service import (
    AssistantApplicationService,
    BLOCKING_INTAKE_WARNINGS,
    TURN_PAYLOAD_MARKER,
    _as_utc,
    _derive_freshness_and_missing,
    _derive_trusted_source_refs,
    _display_client_request_id,
    _sanitize_draft_params_for_storage,
    _turn_result_to_safe_receipt_refs,
    build_draft_preview,
    build_patient_registration_turn_message,
    compute_turn_fingerprint,
    draft_needs_age_or_dob,
    extract_referenced_patient_ids,
    is_encryption_key_present,
    is_registration_summary_text,
    normalize_run_client_request_id,
    require_assistant_cipher,
    sanitize_suggestions,
    should_attempt_registration_followup,
    turn_result_to_ai_query_response,
    validate_authoritative_tool_scope,
)
from backend.utils.patient_search_normalization import (
    escaped_like_pattern,
    normalize_patient_name_for_search,
)
from backend.ai.clinical_note_semantics import (
    derive_author_origin_clinical_note,
    extract_anchored_note_command,
    extract_explicit_procedure_target_ids,
    extract_header_tooth_targets,
    normalize_clinical_text,
    normalize_fdi_tooth_key,
)
from backend.ai.clinical_treatment_semantics import (
    ALLOWED_TREATMENT_STATUSES,
    extract_author_tooth_status_intent,
    extract_author_treatment_intent,
    extract_payment_recipient_ref,
    normalize_clinical_tooth_key,
    verify_authored_clinical_field,
    verify_procedure_grounding,
    verify_treatment_text_semantics,
)

logger = logging.getLogger(__name__)

_POLICY_DENIAL_ERROR_CODES = frozenset(
    {
        "ai_egress_denied",
        "permission_denied",
        "patient_visibility_denied",
        "knowledge_ownership_denied",
        "security_risk",
        "untrusted_role_rejected",
        "context_sanitization_depth_exceeded",
        "plan_restricted",
        "limit_exceeded",
        "quota_exceeded",
        "commercial_denied",
        "subscription_expired",
        "subscription_cancelled",
        "tenant_suspended",
        "emergency_restriction_active",
        "rollout_restricted",
        "read_only_mode",
        "patient_scope_mismatch",
        "provider_denied",
    }
)

_PATIENT_PRONOUN_OR_ANTECEDENT_RE = re.compile(
    r"(?:احجز\s*ل(?:ه|ها)|سجل\s*ل(?:ه|ها)|افتح\s*ل(?:ه|ها)|"
    r"(?:^|\s)(?:له|لها|عليه|عليها|عنده|عندها|لهذا|لهذه|هذا المريض|هذه المريضة|المريض ده|المريض هذا|نفس المريض)(?=\s|$|[.,!؟?])|"
    r"\b(?:for\s+him|for\s+her|for\s+them|him|her|this\s+patient|that\s+patient|same\s+patient)\b)",
    re.IGNORECASE,
)


class AIService:
    def __init__(self, db: AsyncSession, user: models.User, *, system_bind: Any = None):
        self.db = db
        self.user = user
        self.system_bind = system_bind
        if hasattr(user, "_sa_instance_state"):
            self.tenant = user.__dict__.get("tenant")
        else:
            self.tenant = getattr(user, "tenant", None)
        self.agent = get_agent()
        self.executor = ToolExecutor(db, user)

    async def _ensure_tenant_and_plan(self):
        """Asynchronously load tenant and subscription plan if not already in memory."""
        if not self.tenant and getattr(self.user, "tenant_id", None) and hasattr(self.db, "get"):
            try:
                self.tenant = await self.db.get(models.Tenant, self.user.tenant_id)
            except Exception:
                pass

        if self.tenant and getattr(self.tenant, "plan_id", None) and hasattr(self.db, "get"):
            if not hasattr(self.tenant, "__dict__") or "subscription_plan" not in self.tenant.__dict__:
                try:
                    plan = await self.db.get(models.SubscriptionPlan, self.tenant.plan_id)
                    self.tenant.subscription_plan = plan
                except Exception:
                    pass

        if self.tenant and getattr(self.tenant, "future_plan_id", None) and hasattr(self.db, "get"):
            if "future_plan" not in self.tenant.__dict__:
                self.tenant.future_plan = await self.db.get(models.SubscriptionPlan, self.tenant.future_plan_id)

    async def _reserve_quota(
        self,
        operation: str,
        payload: Any,
        idempotency_key: Optional[str] = None,
        parent_reservation_id: Optional[str] = None,
    ):
        """Asynchronously reserve quota in an isolated transaction."""
        if not hasattr(self.db, "execute") or isinstance(self.db, Mock):
            return SimpleNamespace(
                id="mock_reservation",
                reservation_id="mock_reservation",
                status=ReservationStatus.RESERVED.value,
                units=1,
            )
        return await AIQuotaService.async_reserve_quota(
            bind=self.db,
            tenant_id=self.user.tenant_id,
            user_id=self.user.id,
            operation=operation,
            payload=payload,
            idempotency_key=idempotency_key,
            parent_reservation_id=parent_reservation_id,
        )

    async def _finalize_reservation(
        self,
        reservation_id: Optional[str],
        status: Any,
        error_reason: Optional[str] = None,
        reconciliation_notes: Optional[str] = None,
        *,
        raise_on_error: bool = False,
    ):
        """Asynchronously finalize quota reservation in an isolated transaction."""
        if not reservation_id or not hasattr(self.db, "execute") or isinstance(self.db, Mock):
            return None
        try:
            return await AIQuotaService.async_finalize_reservation(
                bind=self.db,
                tenant_id=self.user.tenant_id,
                user_id=getattr(self.user, "id", None),
                reservation_id=reservation_id,
                status=status,
                error_reason=error_reason,
                reconciliation_notes=reconciliation_notes,
            )
        except Exception as exc:
            logger.warning("Failed to finalize AI reservation (%s)", type(exc).__name__)
            if raise_on_error:
                raise
            return None

    async def _get_reservation(self, reservation_id: str) -> Optional[models.AIReservation]:
        if not reservation_id or not hasattr(self.db, "execute") or isinstance(self.db, Mock):
            return None
        try:
            stmt = select(models.AIReservation).where(models.AIReservation.reservation_id == reservation_id, models.AIReservation.tenant_id == self.user.tenant_id, models.AIReservation.user_id == self.user.id)
            res = await self.db.execute(stmt)
            return res.scalar_one_or_none()
        except Exception:
            return None

    async def _settle_reservation(
        self,
        reservation_id: Optional[str],
        *,
        evidence: QuotaSettlementEvidence,
        error_reason: Optional[str] = None,
        reconciliation_notes: Optional[str] = None,
        raise_on_error: bool = False,
    ):
        """Route all reservation settlements through AIQuotaService's single transition truth."""
        target_status = AIQuotaService.resolve_status_from_evidence(evidence)
        sig = inspect.signature(self._finalize_reservation)
        if "raise_on_error" in sig.parameters:
            return await self._finalize_reservation(
                reservation_id,
                target_status,
                error_reason=error_reason or evidence.error_code,
                reconciliation_notes=reconciliation_notes,
                raise_on_error=raise_on_error,
            )
        return await self._finalize_reservation(
            reservation_id,
            target_status,
            error_reason=error_reason or evidence.error_code,
            reconciliation_notes=reconciliation_notes,
        )

    def _chat_receipt(
        self,
        response: Dict[str, Any],
        *,
        patient_id: Optional[int] = None,
        action_state: Optional[str] = None,
        has_patient_scope: Optional[bool] = None,
    ) -> str:
        """Build a closed metadata-only accounting receipt (no clinical text, drafts, or suggestions)."""
        validated = AIQueryResponse(**response)
        state = "failure" if not validated.success else (
            "confirmation_required" if validated.risk_level == "CONFIRMATION_REQUIRED" else "success"
        )
        safe_data: Optional[Dict[str, Any]] = None
        if isinstance(validated.data, dict):
            # Only closed boolean / enum / canonical-tool metadata keys may enter AIReservation.
            allowed_keys = (
                "required_confirmation",
                "pending_tool",
                "action",
                "status",
                "saved",
                "scribe_blocked",
                "original_tool",
                "action_state",
            )
            extracted = {k: validated.data[k] for k in allowed_keys if k in validated.data}
            if extracted:
                safe_data = extracted
        return AIQuotaService.build_chat_receipt(
            state,
            tool=validated.tool,
            error_code=validated.error,
            risk_level=validated.risk_level,
            action_state=action_state,
            patient_id=patient_id,
            tenant_id=getattr(self.user, "tenant_id", None),
            has_patient_scope=has_patient_scope,
            safe_data=safe_data,
        )

    async def _recheck_replay_authorization(
        self,
        *,
        tool: Optional[str] = None,
        tools: Optional[List[str]] = None,
        patient_id: Optional[int] = None,
        patient_scope_digest: Optional[str] = None,
        has_patient_scope: bool = False,
    ) -> Optional[AIQueryResponse]:
        """Recheck AI_CHAT, tool RBAC, and doctor patient visibility before disclosing any saved receipt."""
        chat_perm_err = self.executor._permission_error("response")
        if chat_perm_err:
            return AIQueryResponse(
                success=False,
                error=chat_perm_err.get("error_code", "permission_denied"),
                message=chat_perm_err.get("message", "ليس لديك صلاحية استخدام المساعد الذكي."),
            )
        check_tools: List[str] = []
        for candidate in ([tool] if tool else []) + list(tools or []):
            if candidate and candidate not in {"response", "greeting", "unknown"} and candidate not in check_tools:
                check_tools.append(candidate)
        for check_tool in check_tools:
            if check_tool in APPROVED_CATALOG_TOOL_NAMES or tool_registry.get_definition(check_tool) is not None:
                perm_err = self.executor._permission_error(check_tool)
                if perm_err:
                    return AIQueryResponse(
                        success=False,
                        error=perm_err.get("error_code", "permission_denied"),
                        message=perm_err.get("message", "ليس لديك صلاحية للوصول إلى هذا الإجراء."),
                    )
        if getattr(self.user, "role", None) == "doctor":
            if has_patient_scope and patient_id is None and patient_scope_digest is None:
                return AIQueryResponse(
                    success=False,
                    error="patient_visibility_denied",
                    message="عذراً، لم يعد لديك صلاحية للوصول إلى هذا المريض.",
                )
            if (
                (patient_id is not None or patient_scope_digest is not None)
                and getattr(self.user, "tenant_id", None)
                and hasattr(self.db, "execute")
                and not isinstance(self.db, Mock)
            ):
                vis_service = get_visibility_service(self.db, self.user, self.user.tenant_id)
                can_view = False
                if patient_id is not None:
                    can_view = await vis_service.can_view_patient(int(patient_id))
                elif patient_scope_digest is not None:
                    visible_ids = await vis_service.get_visible_patient_ids()
                    can_view = any(
                        AIQuotaService.patient_scope_digest(self.user.tenant_id, pid) == patient_scope_digest
                        for pid in visible_ids
                    )
                if not can_view:
                    return AIQueryResponse(
                        success=False,
                        error="patient_visibility_denied",
                        message="عذراً، لم يعد لديك صلاحية للوصول إلى هذا المريض.",
                    )
        return None

    async def _has_current_durable_binding(
        self, pending: Optional[Dict[str, Any]]
    ) -> Optional[bool]:
        """Validate a pending pointer against the live, exact-scoped durable draft.

        A pointer that merely claims ``action_id``/``draft_id`` is not authority.
        Every identifier it carries (action id, draft id, version, canonical tool)
        must agree with the *latest* live draft under this tenant/owner, the draft
        must be in an active state, and its conversation must still be usable
        (not deleted, tombstoned or expired).  Absent/mismatched/stale paths are
        ``False``; a database failure is ``None`` (indeterminate — it must never
        be read as proof that a valid pointer expired).  Read-only: writes nothing.
        """
        from backend.services.assistant_legacy_cutover import is_current_durable_pending

        if not is_current_durable_pending(pending):
            return False
        tenant_id = getattr(self.user, "tenant_id", None)
        user_id = getattr(self.user, "id", None)
        can_query_db = hasattr(self.db, "execute") and not isinstance(self.db, Mock)
        if not (can_query_db and tenant_id and user_id):
            # No authoritative store available: a claim cannot be promoted, but
            # pure-call-site tests still treat it as a non-current legacy pointer.
            return False
        action_id = pending.get("action_id")
        draft_id = pending.get("draft_id")
        version = pending.get("version")
        pending_tool = pending.get("tool")
        now = datetime.now(timezone.utc)
        try:
            await _bind_postgres_rls_context(
                self.db, tenant_id=int(tenant_id), user_id=int(user_id)
            )
            stmt = (
                select(AssistantActionDraft)
                .where(
                    AssistantActionDraft.tenant_id == int(tenant_id),
                    AssistantActionDraft.owner_user_id == int(user_id),
                )
                .execution_options(populate_existing=True)
            )
            if action_id:
                stmt = stmt.where(AssistantActionDraft.action_id == str(action_id))
            elif draft_id:
                stmt = stmt.where(AssistantActionDraft.id == str(draft_id))
            else:  # defensive; is_current_durable_pending already excluded this
                return False
            draft = (
                await self.db.execute(
                    stmt.order_by(AssistantActionDraft.version.desc()).limit(1)
                )
            ).scalars().first()
            if draft is not None and draft_id and not action_id:
                # A draft-id-only pointer must also be the newest version of its
                # action, otherwise it is a stale binding.
                newer = (
                    await self.db.execute(
                        select(AssistantActionDraft.id)
                        .where(
                            AssistantActionDraft.tenant_id == int(tenant_id),
                            AssistantActionDraft.owner_user_id == int(user_id),
                            AssistantActionDraft.action_id == draft.action_id,
                            AssistantActionDraft.version > draft.version,
                        )
                        .limit(1)
                    )
                ).first()
                if newer is not None:
                    return False
        except Exception:
            return None
        if draft is None:
            return False
        # Every supplied identifier must agree with the latest exact live draft;
        # a stale version/draft id never authorises the current binding.
        if action_id and draft.action_id != str(action_id):
            return False
        if draft_id and draft.id != str(draft_id):
            return False
        if version is not None:
            try:
                if int(draft.version) != int(version):
                    return False
            except (TypeError, ValueError):
                return False
        if pending_tool:
            from backend.services.ai_quota_service import AIQuotaService

            if AIQuotaService._safe_tool(pending_tool) != draft.tool_name:
                return False
        if draft.state not in ("collecting", "ready"):
            return False
        if draft.invalidated_at is not None:
            return False
        if draft.state == "ready":
            from backend.services.assistant_actions_service import (
                effective_confirmation_deadline,
            )

            deadline = effective_confirmation_deadline(draft)
            if deadline is None or deadline <= now:
                return False
        # The bound conversation must still be usable under the same scope.
        try:
            conv = (
                await self.db.execute(
                    select(AssistantConversation)
                    .where(
                        AssistantConversation.id == draft.conversation_id,
                        AssistantConversation.tenant_id == int(tenant_id),
                        AssistantConversation.owner_user_id == int(user_id),
                    )
                    .execution_options(populate_existing=True)
                )
            ).scalars().first()
            if conv is None or conv.deleted_at is not None:
                return False
            expires_utc = _as_utc(conv.expires_at)
            if expires_utc is None or expires_utc <= now:
                return False
            tombstone = (
                await self.db.execute(
                    select(AssistantDeletionRecord.id).where(
                        AssistantDeletionRecord.tenant_id == int(tenant_id),
                        AssistantDeletionRecord.owner_user_id == int(user_id),
                        AssistantDeletionRecord.conversation_id == draft.conversation_id,
                    )
                )
            ).first()
            if tombstone is not None:
                return False
        except Exception:
            return None
        return True

    async def _replay_chat_response(self, reservation) -> AIQueryResponse:
        receipt = AIQuotaService.parse_chat_receipt(reservation) or {}
        safe_data_raw = receipt.get("safe_data") if isinstance(receipt.get("safe_data"), dict) else {}
        candidate_tools = [
            t
            for t in (
                AIQuotaService._safe_tool(receipt.get("action_tool")),
                AIQuotaService._safe_tool(safe_data_raw.get("original_tool")),
                AIQuotaService._safe_tool(safe_data_raw.get("pending_tool")),
                AIQuotaService._safe_tool(receipt.get("tool")),
            )
            if t and t not in {"response", "greeting", "unknown"}
        ]
        receipt_tool = candidate_tools[0] if candidate_tools else AIQuotaService._safe_tool(receipt.get("tool"))
        # Enforce current RBAC and visibility BEFORE disclosing any saved receipt data
        # across RELEASED, RESERVED, UNCERTAIN, and CONSUMED replay paths.
        auth_denial = await self._recheck_replay_authorization(
            tools=candidate_tools,
            patient_scope_digest=receipt.get("patient_scope_digest"),
            has_patient_scope=bool(receipt.get("has_patient_scope")),
        )
        if auth_denial is not None:
            return auth_denial

        data: Dict[str, Any] = {"request_status": reservation.status, "replayed": True}
        if reservation.status in {
            ReservationStatus.RESERVED.value,
            ReservationStatus.UNCERTAIN.value,
        }:
            return AIQueryResponse(
                success=False,
                error="request_pending",
                message="الطلب السابق قيد المعالجة أو نتيجته غير مؤكدة.",
                data=data,
            )

        if reservation.status == ReservationStatus.RELEASED.value:
            saved_error = (
                AIQuotaService._safe_code(receipt.get("error_code"))
                or AIQuotaService._safe_code(reservation.error_reason)
                or "request_failed"
            )
            return AIQueryResponse(
                success=False,
                error=saved_error,
                message="تعذر إكمال الطلب السابق ولم يتم خصم وحدة من رصيد العيادة.",
                tool=AIQuotaService._safe_tool(receipt.get("tool")),
                data=data,
            )

        outcome = AIQuotaService.chat_outcome(reservation)
        action_state = receipt.get("action_state")
        if outcome == "failure":
            if action_state in AIQuotaService.VALID_ACTION_STATES:
                data["action_state"] = action_state
            return AIQueryResponse(
                success=False,
                error=AIQuotaService._safe_code(receipt.get("error_code"), default="request_failed"),
                message="تعذر إكمال الطلب السابق ولن يعاد تنفيذه تلقائيًا.",
                tool=AIQuotaService._safe_tool(receipt.get("tool")),
                data=data,
            )
        if outcome == "pending":
            if action_state in AIQuotaService.VALID_ACTION_STATES:
                data["action_state"] = action_state
            return AIQueryResponse(
                success=False,
                error="request_pending",
                message="الطلب السابق قيد التنفيذ أو تعذر التحقق من اكتمال الحفظ؛ لن يُعاد إرساله تلقائيًا.",
                data=data,
            )
        if outcome == "confirmation_required":
            if action_state == "executed_succeeded":
                data["action_state"] = "executed_succeeded"
                return AIQueryResponse(
                    success=True,
                    tool=receipt_tool or "response",
                    message="تم تنفيذ الإجراء بنجاح.",
                    risk_level="SAFE",
                    data=data,
                )
            if action_state == "executed_failed":
                data["action_state"] = "executed_failed"
                return AIQueryResponse(
                    success=False,
                    error=AIQuotaService._safe_code(receipt.get("action_error_code"), default="execution_failed"),
                    message="تعذر إكمال تنفيذ الإجراء.",
                    tool=receipt_tool,
                    data=data,
                )
            if action_state == "cancelled":
                data["action_state"] = "cancelled"
                return AIQueryResponse(
                    success=True,
                    tool="response",
                    message="تم إلغاء الأمر.",
                    data=data,
                )
            if action_state in {"permission_denied", "visibility_denied"}:
                data["action_state"] = action_state
                return AIQueryResponse(
                    success=False,
                    error=AIQuotaService._safe_code(receipt.get("action_error_code"), default="permission_denied"),
                    message="عذراً، لم يعد لديك صلاحية للوصول إلى هذا المريض.",
                    data=data,
                )
            # An in-flight confirmation may already be executing.  It stays
            # request_pending with its explicit state: never project it as an
            # expired, never-executed legacy command and never re-request or
            # mutate the receipt.  Terminal outcomes above stay authoritative.
            if action_state == "executing":
                data["action_state"] = action_state
                return AIQueryResponse(
                    success=False,
                    error="request_pending",
                    message="الطلب السابق قيد التنفيذ أو تعذر التحقق من اكتمال الحفظ؛ لن يُعاد إرساله تلقائيًا.",
                    data=data,
                )

            # T038 (A08, D28): prove whether a pointer is a current, scoped
            # durable draft BEFORE ending anything.  A replay of an older
            # reservation must never remove a different/current pointer; the old
            # receipt is correlated by its exact parent/reservation reference.
            from backend.services.assistant_legacy_cutover import (
                build_legacy_pending_expired_response,
                expire_legacy_pending_for_turn,
                is_legacy_cutover_active,
            )

            cutover_active = is_legacy_cutover_active()
            state = state_manager.get_session(self.user.tenant_id, self.user.id)
            pending = (
                state.pending_confirmation
                if isinstance(state.pending_confirmation, dict)
                else None
            )
            correlated = bool(
                pending and pending.get("parent_reservation_id") == reservation.reservation_id
            )
            current_durable = (
                await self._has_current_durable_binding(pending)
                if cutover_active and correlated
                else False
            )

            # An existing current durable-run replay stays authoritative: keep
            # current RBAC/visibility checks and direct the client to the card.
            if correlated and (current_durable or not cutover_active):
                tool = AIQuotaService._safe_tool(pending.get("tool")) or receipt_tool or "response"
                pending_denial = await self._recheck_replay_authorization(
                    tool=tool,
                    patient_id=pending.get("patient_id"),
                    patient_scope_digest=receipt.get("patient_scope_digest"),
                    has_patient_scope=bool(receipt.get("has_patient_scope")),
                )
                if pending_denial is not None:
                    return pending_denial
                return AIQueryResponse(
                    success=True,
                    tool="response",
                    message=f"⚠️ هذا الإجراء ({tool}) يتطلب تأكيدك من بطاقة المعاينة المعتمدة.",
                    risk_level="CONFIRMATION_REQUIRED",
                    data={
                        **data,
                        "required_confirmation": True,
                        "pending_tool": tool,
                        "saved": False,
                        "approved": False,
                    },
                )

            if cutover_active and current_durable is not None:
                # No current durable run backs this receipt.  End ONLY the exact
                # legacy pointer correlated with this old reservation, using a
                # compare-and-clear of the object inspected above so a pointer
                # installed during the awaited lookup survives. The stored
                # receipt supplies the same expiry status after a cold restart.
                if pending and current_durable is False and correlated:
                    expire_legacy_pending_for_turn(
                        tenant_id=self.user.tenant_id,
                        user_id=self.user.id,
                        session_manager=state_manager,
                        replayed=True,
                        request_status=getattr(reservation, "status", None),
                        expected_pointer=pending,
                    )
                canonical_tool = AIQuotaService._safe_tool(receipt_tool)
                return build_legacy_pending_expired_response(
                    {"tool": canonical_tool} if canonical_tool else None,
                    replayed=True,
                    request_status=getattr(reservation, "status", None),
                )

            return AIQueryResponse(
                success=False,
                error="confirmation_state_unavailable",
                message="حالة التأكيد السابقة لم تعد متاحة؛ لم تتم إعادة تنفيذ الإجراء.",
                data=data,
            )
        if outcome != "success":
            return AIQueryResponse(
                success=False,
                error="request_pending",
                message="الطلب السابق قيد المعالجة أو نتيجته غير مؤكدة.",
                data=data,
            )
        # Re-project closed safe metadata only (ignoring any legacy free-text fields in historical rows)
        safe_data = AIQuotaService._project_safe_chat_data(receipt.get("safe_data"))
        if isinstance(safe_data, dict):
            data.update(safe_data)
        if isinstance(safe_data, dict) and safe_data.get("scribe_blocked"):
            replay_msg = "تم إنشاء مسودة غير محفوظة في وضع الإملاء السريري؛ لن يُعاد إرسال الطلب تلقائيًا."
        elif action_state == "executed_succeeded":
            replay_msg = "تم تنفيذ الإجراء بنجاح."
        elif action_state == "executed_failed":
            replay_msg = "تعذر إكمال تنفيذ الإجراء."
        else:
            replay_msg = "تمت معالجة هذا الطلب بالفعل."
        return AIQueryResponse(
            success=True,
            tool=(
                AIQuotaService._safe_tool(receipt.get("tool"), default="unrecognized_tool")
                if receipt.get("tool") is not None
                else None
            ),
            message=replay_msg,
            risk_level=AIQuotaService._safe_risk_level(receipt.get("risk_level")),
            suggestions=None,
            data=data,
        )

    async def _log_safe_diagnostic(
        self,
        *,
        trace_id: str,
        intent: Optional[str],
        tool: Optional[str],
        model_used: Optional[str],
        execution_time_ms: int,
        tokens_in: Optional[int],
        tokens_out: Optional[int],
        status: str,
        error_type: Optional[str],
        policy_check: bool,
        scribe_mode: bool,
    ) -> None:
        """Persist bounded, content-free diagnostic metadata to AILog without fabricating metrics."""
        if not self.user or not hasattr(self.db, "add") or isinstance(self.db, Mock):
            return
        try:
            if getattr(self.user, "tenant_id", None) is not None and hasattr(self.db, "execute"):
                await _bind_postgres_rls_context(
                    self.db,
                    tenant_id=int(self.user.tenant_id),
                    user_id=int(getattr(self.user, "id", 0) or 0),
                )
            safe_tool = AIQuotaService._safe_tool(tool) if tool else None
            if safe_tool is None and tool in {"direct_analysis", "scribe"}:
                safe_tool = tool
            safe_err = (
                AIQuotaService._safe_code(error_type, default="request_failed")
                if error_type
                else None
            )
            log_entry = models.AILog(
                trace_id=(trace_id or str(uuid.uuid4()))[:50],
                tenant_id=getattr(self.user, "tenant_id", None),
                user_id=getattr(self.user, "id", None),
                username=getattr(self.user, "username", None),
                intent=(intent or "chat")[:100],
                tool=safe_tool[:100] if safe_tool else None,
                model=model_used[:50] if model_used else None,
                input_text=None,
                output_text=None,
                tool_params=None,
                tool_result=None,
                execution_time_ms=max(0, int(execution_time_ms)),
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                cost=None,
                confidence=None,
                status=status[:20],
                error_type=safe_err[:50] if safe_err else None,
                error_details=None,
                policy_check=policy_check,
                scribe_mode=bool(scribe_mode),
            )
            self.db.add(log_entry)
            await self.db.commit()
        except Exception as e:
            try:
                if hasattr(self.db, "rollback"):
                    await self.db.rollback()
            except Exception:
                pass
            logger.error("Failed to log AI usage (%s)", type(e).__name__)

    async def analyze_direct(
        self,
        prompt: str,
        reservation_id: Optional[str] = None,
        idempotency_key: Optional[str] = None,
    ) -> AIQueryResponse:
        """Direct simplified analysis skipping the full agent loop."""
        t0 = time.monotonic()
        trace_id = str(uuid.uuid4())
        diag_status = "FAILURE"
        diag_error: Optional[str] = None
        diag_model: Optional[str] = None
        diag_tokens_in: Optional[int] = 0
        diag_tokens_out: Optional[int] = 0
        diag_policy_check = True
        direct_analysis_succeeded = False

        try:
            await self._ensure_tenant_and_plan()
            denial = await async_evaluate_commercial_ai_access(self.tenant, db=self.db)
            if denial:
                err_code, err_msg = denial
                diag_error = err_code
                diag_policy_check = False
                return AIQueryResponse(success=False, error=err_code, message=err_msg)
            # A server-supplied reservation never bypasses current policy.
            if reservation_id is None:
                try:
                    res = await self._reserve_quota(
                        operation="analyze_direct",
                        payload={"prompt": prompt},
                        idempotency_key=idempotency_key,
                    )
                    if getattr(res, "is_replay", False) and res.status == ReservationStatus.RELEASED.value:
                        diag_error = res.error_reason or "request_failed"
                        return AIQueryResponse(
                            success=False,
                            error=res.error_reason or "request_failed",
                            message="تعذر إكمال التحليل السابق ولم يتم خصم وحدة من رصيد العيادة.",
                        )
                    if getattr(res, "is_replay", False) and res.status != ReservationStatus.CONSUMED.value:
                        diag_status = "UNCERTAIN" if res.status == ReservationStatus.UNCERTAIN.value else "FAILURE"
                        diag_error = "request_pending"
                        return AIQueryResponse(success=False, error="request_pending", message="الطلب السابق قيد المعالجة أو نتيجته غير مؤكدة.")
                    if getattr(res, "is_replay", False) or getattr(res, "status", None) == ReservationStatus.CONSUMED.value:
                        cached_msg = AIQuotaService.cached_analysis(res)
                        diag_status = "SUCCESS" if cached_msg is not None else "FAILURE"
                        diag_error = None if cached_msg is not None else "result_unavailable"
                        return AIQueryResponse(
                            success=cached_msg is not None,
                            message=cached_msg or "النتيجة السابقة غير متاحة؛ لن يتكرر التنفيذ.",
                            tool="response",
                            risk_level="SAFE",
                        )
                    reservation_id = res.reservation_id
                except AIQuotaExhaustedError:
                    diag_error = "limit_exceeded"
                    diag_policy_check = False
                    return AIQueryResponse(
                        success=False,
                        error="limit_exceeded",
                        message="عفواً، استهلكت الحد اليومي للاستخدام الذكي.",
                    )
                except (IdempotencyConflictError, ScopeMismatchError):
                    diag_error = "idempotency_conflict"
                    return AIQueryResponse(
                        success=False,
                        error="idempotency_conflict",
                        message="تعارض في مفتاح عدم التكرار للطلب.",
                    )
            else:
                # Caller supplied reservation_id: check if already CONSUMED on a replay
                res_obj = await self._get_reservation(reservation_id)
                if not isinstance(self.db, Mock) and (res_obj is None or res_obj.operation not in {"analyze_clinic", "analyze_direct"}):
                    diag_error = "reservation_scope_mismatch"
                    return AIQueryResponse(success=False, error="reservation_scope_mismatch", message="حجز غير صالح لهذا الطلب.")
                if res_obj and res_obj.status == ReservationStatus.RELEASED.value:
                    diag_error = res_obj.error_reason or "request_failed"
                    return AIQueryResponse(
                        success=False,
                        error=res_obj.error_reason or "request_failed",
                        message="تعذر إكمال التحليل السابق ولم يتم خصم وحدة من رصيد العيادة.",
                    )
                if res_obj and res_obj.status == ReservationStatus.UNCERTAIN.value:
                    diag_status = "UNCERTAIN"
                    diag_error = "request_pending"
                    return AIQueryResponse(success=False, error="request_pending", message="لا يمكن إعادة تنفيذ هذا الحجز.")
                if res_obj and (res_obj.status == ReservationStatus.CONSUMED.value or getattr(res_obj, "is_replay", False)):
                    cached_msg = AIQuotaService.cached_analysis(res_obj)
                    diag_status = "SUCCESS" if cached_msg is not None else "FAILURE"
                    diag_error = None if cached_msg is not None else "result_unavailable"
                    return AIQueryResponse(
                        success=cached_msg is not None,
                        message=cached_msg or "النتيجة السابقة غير متاحة؛ لن يتكرر التنفيذ.",
                        tool="response",
                        risk_level="SAFE",
                    )

            if hasattr(self.agent, "mock_mode") and self.agent.mock_mode:
                await self._settle_reservation(
                    reservation_id,
                    evidence=QuotaSettlementEvidence(
                        outcome=QuotaSettlementOutcome.PRE_DISPATCH_DENIED,
                        source="mock_mode",
                        dispatched=False,
                        proven_not_executed=True,
                    ),
                )
                diag_status = "SUCCESS"
                return AIQueryResponse(
                    success=True,
                    message="⚠️ **وضع المحاكاة (Demo Mode)**\n\nتحليل سريع (Mock):\n1. الإيرادات ممتازة.\n2. التكاليف تحت السيطرة.\n3. يرجى تفعيل مفتاح API للحصول على تحليل حقيقي.",
                    tool="response",
                )

            target_model = get_fast_model()
            try:
                messages = [
                    {
                        "role": "system",
                        "content": "You are a senior financial advisor for a dental clinic in Egypt. Provide concise, actionable insights in Arabic. Format as a clean Markdown list. Keep it under 200 words.",
                    },
                    {
                        "role": "user",
                        "content": f"{prompt}\n\nIMPORTANT: Respond in Arabic language only.",
                    },
                ]
                # Release database connection back to the pool before slow external model call
                if hasattr(self.db, "commit"):
                    try:
                        await self.db.commit()
                    except Exception:
                        if hasattr(self.db, "rollback"):
                            await self.db.rollback()

                call_kwargs: Dict[str, Any] = {"tenant_id": self.user.tenant_id}
                try:
                    sig = inspect.signature(self.agent._call_llm_safe)
                    for opt_k, opt_v in (
                        ("scope", "direct_analysis"),
                        ("user_id", getattr(self.user, "id", None)),
                        ("ai_reservation_id", reservation_id),
                        ("client_request_id", idempotency_key),
                        ("app_bind", self.db),
                        ("system_bind", getattr(self, "system_bind", None)),
                    ):
                        if opt_k in sig.parameters and opt_v is not None:
                            call_kwargs[opt_k] = opt_v
                except (TypeError, ValueError):
                    pass
                response = await self.agent._call_llm_safe(
                    target_model,
                    messages,
                    **call_kwargs,
                )
                p_res = getattr(self.agent, "last_provider_result", None)
                if p_res is not None:
                    diag_model = (p_res.model or target_model) if p_res.dispatched else None
                    if not p_res.dispatched:
                        diag_tokens_in = 0
                        diag_tokens_out = 0
                    elif p_res.usage is not None:
                        diag_tokens_in = p_res.usage.prompt_tokens
                        diag_tokens_out = p_res.usage.completion_tokens
                    else:
                        diag_tokens_in = None
                        diag_tokens_out = None
                else:
                    diag_model = target_model
                    extracted_usage = _extract_usage(response)
                    if extracted_usage is not None:
                        diag_tokens_in = extracted_usage.prompt_tokens
                        diag_tokens_out = extracted_usage.completion_tokens
                    else:
                        diag_tokens_in = None
                        diag_tokens_out = None

                content = response.choices[0].message.content
                if not isinstance(content, str) or not content.strip():
                    diag_error = "empty_content"
                    await self._settle_reservation(
                        reservation_id,
                        evidence=QuotaSettlementEvidence(
                            outcome=QuotaSettlementOutcome.CONFIRMED_FAILURE_NO_RESULT,
                            source="direct_output_validation",
                            provider_outcome=ProviderOutcome.SUCCEEDED.value,
                            error_code="empty_content",
                            dispatched=True,
                        ),
                        error_reason="empty_content",
                    )
                    return AIQueryResponse(
                        success=False,
                        error="empty_content",
                        message="تعذر التحقق من نتيجة التحليل.",
                    )
                direct_analysis_succeeded = True
                await self._settle_reservation(
                    reservation_id,
                    evidence=QuotaSettlementEvidence(
                        outcome=QuotaSettlementOutcome.ANALYSIS_SUCCEEDED,
                        source="direct_analysis",
                        provider_outcome=ProviderOutcome.SUCCEEDED.value,
                        dispatched=True,
                    ),
                    reconciliation_notes=json.dumps(
                        {"kind": "analysis_result_v1", "message": AISanitizer.mask_sensitive_data(content)},
                        ensure_ascii=False,
                    ),
                )
                diag_status = "SUCCESS"
                return AIQueryResponse(
                    success=True, message=content, tool="response", risk_level="SAFE"
                )
            except (AIEgressDenied, ProviderGatewayDeniedError) as exc:
                err_code = (
                    exc.result.error_code
                    if isinstance(exc, ProviderGatewayDeniedError) and exc.result.error_code
                    else "ai_egress_denied"
                )
                err_msg = (
                    exc.result.error_message
                    if isinstance(exc, ProviderGatewayDeniedError) and exc.result.error_message
                    else "تم رفض الطلب وفق سياسة حماية البيانات."
                )
                diag_error = err_code
                diag_policy_check = err_code != "ai_egress_denied"
                diag_tokens_in = 0
                diag_tokens_out = 0
                diag_model = None
                await self._settle_reservation(
                    reservation_id,
                    evidence=QuotaSettlementEvidence(
                        outcome=QuotaSettlementOutcome.PRE_DISPATCH_DENIED,
                        source="provider_gateway"
                        if isinstance(exc, ProviderGatewayDeniedError)
                        else "egress_policy",
                        provider_outcome=ProviderOutcome.NOT_DISPATCHED.value,
                        error_code=err_code,
                        dispatched=False,
                        proven_not_executed=True,
                    ),
                    error_reason=err_code,
                )
                return AIQueryResponse(
                    success=False, error=err_code, message=err_msg
                )
            except ProviderDispatchError as exc:
                dispatched_flag = bool(exc.result.dispatched)
                diag_error = exc.result.error_code or "analysis_failed"
                diag_status = (
                    "UNCERTAIN"
                    if exc.result.outcome == ProviderOutcome.MAYBE_DISPATCHED
                    else "FAILURE"
                )
                diag_model = (exc.result.model or target_model) if dispatched_flag else None
                if not dispatched_flag:
                    diag_tokens_in = 0
                    diag_tokens_out = 0
                elif exc.result.usage is not None:
                    diag_tokens_in = exc.result.usage.prompt_tokens
                    diag_tokens_out = exc.result.usage.completion_tokens
                else:
                    diag_tokens_in = None
                    diag_tokens_out = None
                evidence = AIQuotaService.evidence_from_provider_outcome(
                    exc.result.outcome,
                    error_code=exc.result.error_code,
                    status_code=exc.result.status_code,
                    dispatched=exc.result.dispatched,
                    proven_not_executed=exc.result.proven_not_executed,
                    source="provider_gateway_direct",
                )
                await self._settle_reservation(
                    reservation_id,
                    evidence=evidence,
                    error_reason=exc.result.error_code or "analysis_failed",
                )
                if exc.result.outcome == ProviderOutcome.CONFIRMED_FAILURE:
                    return AIQueryResponse(
                        success=False,
                        error=exc.result.error_code or "analysis_failed",
                        message=exc.result.error_message or "تعذر إكمال التحليل.",
                    )
                return AIQueryResponse(
                    success=False, error="analysis_failed", message="تعذر إكمال التحليل. يرجى المحاولة لاحقاً."
                )
            except Exception as e:
                logger.error("Direct Analysis Failed (%s)", type(e).__name__)
                diag_model = target_model
                diag_tokens_in = None
                diag_tokens_out = None
                if direct_analysis_succeeded:
                    diag_error = "analysis_settlement_failed"
                    await self._settle_reservation(
                        reservation_id,
                        evidence=QuotaSettlementEvidence(
                            outcome=QuotaSettlementOutcome.ANALYSIS_SUCCEEDED,
                            source="direct_post_analysis_error",
                            provider_outcome=ProviderOutcome.SUCCEEDED.value,
                            error_code="analysis_settlement_failed",
                            dispatched=True,
                        ),
                        error_reason="analysis_settlement_failed",
                    )
                else:
                    diag_status = "UNCERTAIN"
                    diag_error = "analysis_failed"
                    await self._settle_reservation(
                        reservation_id,
                        evidence=QuotaSettlementEvidence(
                            outcome=QuotaSettlementOutcome.DISPATCH_UNCERTAIN,
                            source="direct_exception",
                            provider_outcome=ProviderOutcome.MAYBE_DISPATCHED.value,
                            error_code="analysis_failed",
                            dispatched=True,
                        ),
                        error_reason="analysis_failed",
                    )
                return AIQueryResponse(
                    success=False, error="analysis_failed", message="تعذر إكمال التحليل. يرجى المحاولة لاحقاً."
                )
        finally:
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            await self._log_safe_diagnostic(
                trace_id=trace_id,
                intent="direct_analysis",
                tool="direct_analysis",
                model_used=diag_model,
                execution_time_ms=elapsed_ms,
                tokens_in=diag_tokens_in,
                tokens_out=diag_tokens_out,
                status=diag_status,
                error_type=diag_error,
                policy_check=diag_policy_check,
                scribe_mode=False,
            )

    @staticmethod
    def _is_write_tool(tool_name: Optional[str]) -> bool:
        if not tool_name:
            return False
        defn = tool_registry.get_definition(tool_name)
        if defn is not None and (getattr(defn, "is_write", False) or getattr(defn, "requires_confirmation", False)):
            return True
        return policy_engine.check_requires_confirmation(tool_name)

    @staticmethod
    def _sanitize_client_context(context: Optional[List[Dict]]) -> Optional[List[Dict]]:
        """Keep only bounded user/assistant text turns and drop client tool_calls/role/approval claims."""
        if not isinstance(context, list):
            return None
        cleaned: List[Dict[str, Any]] = []
        for item in context[-12:]:
            if not isinstance(item, dict):
                continue
            role = item.get("role")
            if role not in {"user", "assistant"}:
                continue
            content = item.get("content")
            if isinstance(content, str) and content.strip():
                max_len = 16384 if contains_decodable_json_payload(content) else 1500
                cleaned.append({"role": role, "content": content[:max_len]})
        return cleaned or None

    _MAX_LOCAL_EXCLUSION_SCAN = 500

    async def _filter_registration_client_context(
        self, context: Optional[List[Dict[str, Any]]]
    ) -> Optional[List[Dict[str, Any]]]:
        """Exclude known local patient-registration turns and summaries from legacy client compatibility context."""
        if not context:
            return None

        from backend.ai.agent.intent_detector import get_intent_detector
        from backend.core.security import DecryptionError, EncryptionError

        scan_limit = int(getattr(self, "_MAX_LOCAL_EXCLUSION_SCAN", 500))

        def _norm_ctx_text(value: str) -> str:
            return value.replace("\r\n", "\n").strip()

        excluded_texts: set[str] = set()
        can_query_db = hasattr(self.db, "execute") and not isinstance(self.db, Mock)
        tenant_id = getattr(self.user, "tenant_id", None) if self.user else None
        user_id = getattr(self.user, "id", None) if self.user else None

        if can_query_db and is_encryption_key_present() and tenant_id and user_id:
            await _bind_postgres_rls_context(self.db, tenant_id=int(tenant_id), user_id=int(user_id))
            bind = self.db.get_bind() if hasattr(self.db, "get_bind") else None
            dialect_name = getattr(getattr(bind, "dialect", None), "name", None)

            run_stmt = select(AssistantRequestRun.execution_receipt_refs).where(
                AssistantRequestRun.tenant_id == int(tenant_id),
                AssistantRequestRun.owner_user_id == int(user_id),
                AssistantRequestRun.provider_profile_id == "local",
                AssistantRequestRun.execution_receipt_refs.isnot(None),
            )
            if dialect_name == "postgresql":
                run_stmt = run_stmt.where(
                    or_(
                        AssistantRequestRun.execution_receipt_refs.op("->>")("provider_excluded") == "true",
                        AssistantRequestRun.execution_receipt_refs.op("->>")("tool") == "create_patient",
                        AssistantRequestRun.execution_receipt_refs.op("->")("safe_data").op("->>")("original_tool")
                        == "create_patient",
                    )
                )
            else:
                run_stmt = run_stmt.where(
                    or_(
                        cast(AssistantRequestRun.execution_receipt_refs, Text).contains('"provider_excluded"'),
                        cast(AssistantRequestRun.execution_receipt_refs, Text).contains('"create_patient"'),
                    )
                )

            run_refs_rows = (
                await self.db.execute(
                    run_stmt.order_by(AssistantRequestRun.created_at.desc()).limit(scan_limit + 1)
                )
            ).scalars().all()
            if len(run_refs_rows) > scan_limit:
                # Never treat a truncated exclusion scan as safe to forward unverified legacy context.
                return None

            excluded_msg_ids: set[str] = set()
            for r_refs in run_refs_rows:
                if not isinstance(r_refs, dict):
                    continue
                safe_d = r_refs.get("safe_data") if isinstance(r_refs.get("safe_data"), dict) else {}
                if (
                    r_refs.get("provider_excluded") is True
                    or r_refs.get("tool") == "create_patient"
                    or safe_d.get("original_tool") == "create_patient"
                ):
                    for key in ("user_message_id", "assistant_message_id"):
                        mid = r_refs.get(key)
                        if isinstance(mid, str) and mid:
                            excluded_msg_ids.add(mid)

            msg_predicates: List[Any] = []
            if dialect_name == "postgresql":
                msg_predicates.append(
                    and_(
                        AssistantMessage.source_refs.isnot(None),
                        AssistantMessage.source_refs.op("->>")("provider_excluded") == "true",
                    )
                )
            else:
                msg_predicates.append(
                    and_(
                        AssistantMessage.source_refs.isnot(None),
                        cast(AssistantMessage.source_refs, Text).contains('"provider_excluded"'),
                    )
                )
            if excluded_msg_ids:
                excluded_id_list = sorted(excluded_msg_ids)
                for offset in range(0, len(excluded_id_list), 200):
                    msg_predicates.append(
                        AssistantMessage.id.in_(excluded_id_list[offset : offset + 200])
                    )

            msg_rows = (
                await self.db.execute(
                    select(AssistantMessage)
                    .join(
                        AssistantConversation,
                        AssistantMessage.conversation_id == AssistantConversation.id,
                    )
                    .where(
                        AssistantConversation.tenant_id == int(tenant_id),
                        AssistantConversation.owner_user_id == int(user_id),
                        AssistantMessage.tenant_id == int(tenant_id),
                        AssistantMessage.author.in_(("user", "assistant")),
                        or_(*msg_predicates),
                    )
                    .order_by(AssistantMessage.created_at.desc())
                    .limit(scan_limit + 1)
                )
            ).scalars().all()
            if len(msg_rows) > scan_limit:
                return None

            for msg in msg_rows:
                if msg.id not in excluded_msg_ids and not is_message_provider_excluded(msg.source_refs):
                    continue
                try:
                    plaintext = read_assistant_message_content(msg)
                except (EncryptionError, DecryptionError) as exc:
                    raise HTTPException(
                        status_code=503,
                        detail="Conversation content cannot be decrypted.",
                    ) from exc
                norm_full = _norm_ctx_text(plaintext)
                if norm_full:
                    excluded_texts.add(norm_full)
                    excluded_texts.add(_norm_ctx_text(norm_full[:1500]))
                    excluded_texts.add(_norm_ctx_text(plaintext[:1500]))

        detector = get_intent_detector()
        filtered: List[Dict[str, Any]] = []
        skip_next_assistant = False
        for item in context:
            role = item.get("role")
            content = item.get("content")
            if not isinstance(content, str):
                continue
            stripped_content = _norm_ctx_text(content)
            if role == "user":
                det = detector.detect(content)
                is_reg_user = bool(
                    stripped_content in excluded_texts
                    or (det is not None and det.intent == "patient_registration")
                )
                if is_reg_user:
                    skip_next_assistant = True
                    continue
                skip_next_assistant = False
                filtered.append(item)
            elif role == "assistant":
                if (
                    stripped_content in excluded_texts
                    or skip_next_assistant
                    or is_registration_summary_text(content)
                ):
                    skip_next_assistant = False
                    continue
                skip_next_assistant = False
                filtered.append(item)
        return filtered or None

    def _prepare_record_medical_note_draft_params(
        self,
        *,
        source_text: str,
        params: Dict[str, Any],
        bound_patient_id: Optional[int],
        bound_care_session_id: Optional[int],
    ) -> tuple[Dict[str, Any], Optional[str], Optional[str]]:
        """Enforce author-origin wording and trusted target provenance for model-initiated note drafts."""
        cleaned = dict(params or {})
        # Raw provider patient_id / reason are never authoritative target bindings.
        cleaned.pop("patient_id", None)
        cleaned.pop("reason", None)

        src_norm = normalize_clinical_text(source_text or "")
        cmd_parts = extract_anchored_note_command(src_norm)
        cmd_header = cmd_parts[0] if cmd_parts is not None else ""

        # Bind tooth metadata exclusively from unique explicit anchored header (never body or provider guess).
        header_teeth = extract_header_tooth_targets(cmd_header)
        if len(header_teeth) == 1:
            cleaned["tooth_number"] = next(iter(header_teeth))
        else:
            cleaned.pop("tooth_number", None)

        # Bind procedure / addendum scope from trusted author header before semantic verification & storage.
        explicit_proc_ids = extract_explicit_procedure_target_ids(source_text)
        header_clause = src_norm.split(":", 1)[0].split("：", 1)[0]
        is_addendum_header = bool(
            re.match(
                r"^\s*(?:please\s+)?(?:add\s+)?(?:an?\s+)?(?:addendum|amendment|amend|ملحق|استدراك|إلحاق)\b",
                header_clause,
                re.IGNORECASE,
            )
        )
        if bound_care_session_id is None:
            # Outside a bound session, model-only destination/procedure hints cannot authorize target selection.
            cleaned.pop("storage_location", None)
            cleaned.pop("work_item_id", None)
        else:
            if len(explicit_proc_ids) == 1:
                cleaned["storage_location"] = "session_procedure"
                cleaned["work_item_id"] = next(iter(explicit_proc_ids))
            elif len(explicit_proc_ids) > 1:
                # Multiple explicit procedures in header must remain non-confirmable until clinician PATCH.
                cleaned.pop("work_item_id", None)
                cleaned["storage_location"] = "session_procedure"
            else:
                cleaned.pop("work_item_id", None)
                if is_addendum_header:
                    cleaned["storage_location"] = "session_addendum"
                elif cleaned.get("storage_location") == "session_addendum":
                    cleaned.pop("storage_location", None)

        allowed_ids: set[str] = set()
        if bound_patient_id is not None:
            allowed_ids.add(str(int(bound_patient_id)))
        if bound_care_session_id is not None:
            allowed_ids.add(str(int(bound_care_session_id)))

        auth_res = derive_author_origin_clinical_note(
            source_text=source_text,
            params=cleaned,
            allowed_numeric_ids=allowed_ids,
        )
        if auth_res.status == "rejected":
            return (
                cleaned,
                "semantic_rewrite_detected",
                "تم رفض مسودة الملاحظة لأن الصياغة المقترحة غيّرت المعنى السريري الأصلي؛ يرجى مراجعة النص وإعادة المحاولة.",
            )
        if auth_res.status == "unclear":
            # Strip unauthored model text so clinician entry is required via PATCH before confirmation.
            cleaned.pop("content", None)
        elif auth_res.authored_content is not None:
            cleaned["content"] = auth_res.authored_content

        return cleaned, None, None

    @staticmethod
    def _payment_recipient_matches(
        supplied_name: Optional[str], authoritative_name: Optional[str]
    ) -> bool:
        """Require exact or full-token subset match so distinct payment recipients never inherit bound patient."""
        if not supplied_name or not authoritative_name:
            return False
        from backend.services.assistant_actions_service import (
            normalize_patient_name_for_search,
        )

        norm_sup = normalize_patient_name_for_search(supplied_name)
        norm_auth = normalize_patient_name_for_search(authoritative_name)
        if not norm_sup or not norm_auth:
            return False
        if norm_sup == norm_auth:
            return True
        sup_tokens = set(norm_sup.split())
        auth_tokens = set(norm_auth.split())
        return bool(sup_tokens) and sup_tokens.issubset(auth_tokens)

    def _prepare_create_payment_draft_params(
        self,
        *,
        source_text: str,
        params: Dict[str, Any],
        bound_patient_id: Optional[int],
        bound_patient_name: Optional[str],
    ) -> tuple[Dict[str, Any], Optional[str], Optional[str]]:
        """Bind exact author EGP amount and authoritative patient target for create_payment drafts."""
        cleaned = dict(params or {})
        cleaned.pop("patient_id", None)

        for forbidden_field in ("doctor_id", "date", "commission", "recipient"):
            if forbidden_field in cleaned and cleaned[forbidden_field] is not None:
                return (
                    cleaned,
                    "invalid_tool_arguments",
                    "لا يُسمح للنموذج بتحديد الطبيب أو التاريخ أو العمولة أو المستلم تلقائياً للدفعة.",
                )
            cleaned.pop(forbidden_field, None)

        if "currency" in cleaned:
            raw_cur = cleaned.pop("currency")
            if raw_cur is not None and str(raw_cur).strip().upper() not in (
                "",
                "EGP",
                "L.E",
                "L.E.",
                "ج.م",
                "ج.م.",
                "جنيه",
                "جنيه مصري",
            ):
                return (
                    cleaned,
                    "unsupported_currency",
                    "العملة غير مدعومة؛ يُدعم الجنيه المصري (EGP) فقط للدفعات.",
                )

        amount_status, auth_amount = extract_author_payment_amount(source_text)
        if amount_status == "non_affirmative":
            return (
                cleaned,
                "non_affirmative_payment",
                "لم يتم تجهيز دفعة لأن الصياغة تحتوي على نفي أو شرط أو استفهام؛ لن يتم تنفيذ أي قيد مالي تلقائياً.",
            )
        if amount_status == "non_write_instruction":
            return (
                cleaned,
                "payment_instruction_required",
                "النص يبدو استعلاماً أو وصفاً سابقاً وليس طلباً صريحاً لتسجيل دفعة جديدة.",
            )
        if amount_status == "unsupported_instruction":
            return (
                cleaned,
                "unsupported_payment_instruction",
                "التعليمات تتضمن تاريخاً مخصصاً أو تخصيصاً لفاتورة/علاج أو عمولة لا يدعمها قيد الدفعة الحالي؛ يرجى التسجيل من شاشة الفواتير.",
            )
        if amount_status == "unsupported_currency":
            return (
                cleaned,
                "unsupported_currency",
                "العملة غير مدعومة؛ يُدعم الجنيه المصري (EGP) فقط للدفعات.",
            )
        if amount_status == "ambiguous":
            return (
                cleaned,
                "ambiguous_payment_amount",
                "تم ذكر أكثر من مبلغ أو قيمة غير محددة؛ يرجى تحديد مبلغ دفعة واحد دقيق بالجنيه المصري.",
            )
        if amount_status == "invalid":
            return (
                cleaned,
                "invalid_payment_amount",
                "المبلغ المذكور غير صالح؛ يرجى إدخال مبلغ صحيح أكبر من صفر بحد أقصى خانتين عشريتين.",
            )
        if amount_status == "none":
            # Provider cannot invent a payable amount when the author did not supply one.
            cleaned.pop("amount", None)
        elif auth_amount is not None:
            raw_provider_amount = cleaned.get("amount")
            if raw_provider_amount not in (None, ""):
                try:
                    provider_dec = parse_exact_egp_money(raw_provider_amount)
                except ValueError:
                    return (
                        cleaned,
                        "invalid_payment_amount",
                        "المبلغ المقترح غير صالح؛ يرجى إدخال مبلغ دقيق بالجنيه المصري.",
                    )
                if provider_dec != auth_amount:
                    return (
                        cleaned,
                        "conflicting_payment_amount",
                        "المبلغ المقترح يختلف عن المبلغ الذي طلبه المستخدم؛ لم يتم إنشاء مسودة الدفع.",
                    )
            cleaned["amount"] = format_canonical_money(auth_amount)

        if bound_patient_id is None:
            # Provider-guessed patient_name alone cannot select a payable patient target.
            cleaned.pop("patient_name", None)
        elif bound_patient_name:
            pay_ref_id, pay_ref_name = extract_payment_recipient_ref(source_text)
            if pay_ref_id is not None and int(pay_ref_id) != int(bound_patient_id):
                return (
                    cleaned,
                    "target_scope_invalid",
                    "المريض المذكور في طلب الدفع يختلف عن المريض المحدد؛ لم يتم إنشاء مسودة الدفع.",
                )
            if pay_ref_name is not None and not self._payment_recipient_matches(
                pay_ref_name, bound_patient_name
            ):
                return (
                    cleaned,
                    "target_scope_invalid",
                    "اسم المستلم المذكور في طلب الدفع يختلف عن المريض المحدد؛ لم يتم إنشاء مسودة الدفع.",
                )
            raw_pname = cleaned.get("patient_name")
            if isinstance(raw_pname, str) and raw_pname.strip():
                from backend.services.assistant_actions_service import (
                    _patient_names_compatible,
                )

                if not _patient_names_compatible(raw_pname, bound_patient_name):
                    return (
                        cleaned,
                        "target_scope_invalid",
                        "اسم المريض المقترح لا يطابق المريض المحدد؛ لم يتم إنشاء مسودة الدفع.",
                    )
            cleaned["patient_name"] = bound_patient_name

        if "notes" in cleaned:
            raw_notes = cleaned.get("notes")
            if raw_notes is None:
                cleaned.pop("notes", None)
            elif not isinstance(raw_notes, str):
                return (
                    cleaned,
                    "invalid_tool_arguments",
                    "ملاحظات الدفعة يجب أن تكون نصاً صالحاً.",
                )
            else:
                trimmed_notes = raw_notes.strip()
                if not trimmed_notes:
                    cleaned.pop("notes", None)
                elif len(trimmed_notes) > 1000:
                    return (
                        cleaned,
                        "invalid_tool_arguments",
                        "ملاحظات الدفعة تجاوزت الحد الأقصى المسموح.",
                    )
                else:
                    cleaned["notes"] = trimmed_notes

        return cleaned, None, None

    async def _prepare_add_treatment_draft_params(
        self,
        *,
        source_text: str,
        params: Dict[str, Any],
        bound_patient_id: Optional[int],
        bound_patient_name: Optional[str],
    ) -> tuple[
        Dict[str, Any],
        Optional[str],
        Optional[str],
        Optional[Dict[str, Any]],
        Optional[str],
        List[str],
    ]:
        """Bind authored clinical treatment meaning, prevent chart/cost/tooth hallucination, and separate paid_amount."""
        cleaned = dict(params or {})
        cleaned.pop("patient_id", None)
        cleaned.pop("paid_amount", None)
        extra_warnings: List[str] = []

        actor_role = str(getattr(self.user, "role", "") or "").strip().lower()
        if not has_permission(actor_role, Permission.TREATMENT_PLAN_WRITE):
            return (
                cleaned,
                "permission_denied",
                "ليس لديك صلاحية تسجيل الخطط العلاجية.",
                None,
                None,
                [],
            )

        intent = extract_author_treatment_intent(source_text)
        if intent.non_affirmative:
            return (
                cleaned,
                "non_affirmative_treatment",
                "لم يتم تجهيز إجراء علاجي لأن الصياغة تحتوي على نفي أو إلغاء أو عدم تنفيذ.",
                None,
                None,
                [],
            )
        if intent.suspected_action:
            return (
                cleaned,
                "suspected_treatment_not_actionable",
                "الإجراء المذكور محتمل أو مشتبه به فقط؛ يرجى التأكيد السريري الصريح قبل التسجيل.",
                None,
                None,
                [],
            )
        if intent.non_write:
            return (
                cleaned,
                "treatment_instruction_required",
                "النص يبدو استعلاماً أو وصفاً تاريخياً وليس طلباً صريحاً لتسجيل إجراء علاجي.",
                None,
                None,
                [],
            )
        if intent.has_conflicting_fields:
            return (
                cleaned,
                "conflicting_clinical_fields",
                "تتضمن التعليمات حقولاً سريرية متعارضة لنفس الإجراء؛ يرجى توضيح القيمة المقصودة قبل الحفظ.",
                None,
                None,
                [],
            )

        # Preserve or validate tooth targeting strictly; never promote incidental numbers to a tooth.
        if intent.has_ambiguous_tooth or intent.has_invalid_tooth or len(intent.tooth_keys) > 1:
            cleaned.pop("tooth_number", None)
            extra_warnings.append("invalid_tooth_number")
        elif len(intent.tooth_keys) == 1:
            authored_tooth = next(iter(intent.tooth_keys))
            raw_provider_tooth = cleaned.get("tooth_number")
            if raw_provider_tooth not in (None, ""):
                norm_provider_tooth = normalize_clinical_tooth_key(raw_provider_tooth)
                if norm_provider_tooth is not None and norm_provider_tooth != authored_tooth:
                    return (
                        cleaned,
                        "tooth_target_mismatch",
                        "رقم السن المقترح يختلف عن السن المحدد في كلامك؛ لم يتم حفظ أي مسودة.",
                        None,
                        None,
                        [],
                    )
            cleaned["tooth_number"] = authored_tooth
        else:
            # Author did not explicitly cite an FDI/Palmer/tooth-prefixed target: strip any guessed tooth.
            cleaned.pop("tooth_number", None)

        # Preserve authored treatment lifecycle state (Done / Pending / In Progress); omitted/unclear stays collecting.
        if intent.status == "ambiguous":
            cleaned.pop("status", None)
            extra_warnings.append("unclear_treatment_status")
        elif intent.status in ALLOWED_TREATMENT_STATUSES:
            cleaned["status"] = intent.status
        else:
            # Never default unstated treatment lifecycle to Done or let provider invent completion.
            cleaned.pop("status", None)

        # Procedure grounding: bind strictly to active treatment clause + owned procedure slot; never substitute materials/qualifiers.
        authored_proc_slot = intent.authored_procedure
        proc_grounding_source = authored_proc_slot or intent.active_treatment_text or source_text
        if authored_proc_slot is not None:
            raw_provider_proc = cleaned.get("procedure")
            if isinstance(raw_provider_proc, str) and raw_provider_proc.strip():
                proc_issue = verify_procedure_grounding(proc_grounding_source, raw_provider_proc)
                if proc_issue in (
                    "procedure_concept_mismatch",
                    "unauthored_procedure_added",
                    "unauthored_procedure_qualifier",
                ):
                    return (
                        cleaned,
                        proc_issue,
                        "الإجراء المقترح لا يطابق أو يضيف إجراءً غير مذكور في النص الأصلي.",
                        None,
                        None,
                        [],
                    )
            cleaned["procedure"] = authored_proc_slot
        else:
            raw_proc = cleaned.get("procedure")
            if raw_proc not in (None, ""):
                if not isinstance(raw_proc, str):
                    cleaned.pop("procedure", None)
                else:
                    proc_issue = verify_procedure_grounding(proc_grounding_source, raw_proc)
                    if proc_issue in (
                        "procedure_concept_mismatch",
                        "unauthored_procedure_added",
                        "unauthored_procedure_qualifier",
                    ):
                        return (
                            cleaned,
                            proc_issue,
                            "الإجراء المقترح لا يطابق أو يضيف إجراءً أو وصفاً غير مذكور في النص.",
                            None,
                            None,
                            [],
                        )
                    if proc_issue == "unauthored_procedure_fabricated":
                        cleaned.pop("procedure", None)

        # Diagnosis & notes: preserve ONLY metadata owned by the active treatment clause (never separate note/other ops).
        authored_diag_slot = intent.authored_diagnosis
        raw_diag = cleaned.get("diagnosis")
        if isinstance(raw_diag, str):
            norm_diag = raw_diag.strip()
            src_lower = normalize_clinical_text(source_text or "").lower()
            if (
                not norm_diag
                or (norm_diag.lower() in {"general", "unspecified", "routine", "عام"} and norm_diag.lower() not in src_lower)
            ):
                cleaned.pop("diagnosis", None)
            else:
                cleaned["diagnosis"] = norm_diag
        elif raw_diag is not None:
            cleaned.pop("diagnosis", None)

        if cleaned.get("diagnosis") and verify_authored_clinical_field(
            authored_diag_slot, cleaned.get("diagnosis"), field_name="diagnosis"
        ):
            return (
                cleaned,
                "unauthored_clinical_fact_detected",
                "تم رفض المسودة لأن التشخيص المقترح يحتوي على معلومات غير موثقة في النص الأصلي.",
                None,
                None,
                [],
            )
        if authored_diag_slot is not None:
            cleaned["diagnosis"] = authored_diag_slot

        authored_notes_slot = intent.authored_notes
        raw_notes = cleaned.get("notes")
        if isinstance(raw_notes, str):
            trimmed_n = raw_notes.strip()
            if trimmed_n:
                cleaned["notes"] = trimmed_n
            else:
                cleaned.pop("notes", None)
        elif raw_notes is not None:
            cleaned.pop("notes", None)

        if cleaned.get("notes") and verify_authored_clinical_field(
            authored_notes_slot, cleaned.get("notes"), field_name="notes"
        ):
            return (
                cleaned,
                "unauthored_clinical_fact_detected",
                "تم رفض المسودة لأن الملاحظات المقترحة تحتوي على معلومات غير موثقة في النص الأصلي.",
                None,
                None,
                [],
            )
        if authored_notes_slot is not None:
            cleaned["notes"] = authored_notes_slot

        text_issue = verify_treatment_text_semantics(
            source_text=source_text,
            diagnosis=cleaned.get("diagnosis"),
            notes=cleaned.get("notes"),
            tooth_number=cleaned.get("tooth_number"),
            authored_diagnosis=authored_diag_slot,
            authored_notes=authored_notes_slot,
        )
        if text_issue is not None:
            return (
                cleaned,
                "semantic_rewrite_detected",
                "تم رفض المسودة لأن التشخيص أو الملاحظات المقترحة تغيّر المعنى السريري الأصلي.",
                None,
                None,
                [],
            )

        # Cost: accept only exact EGP non-negative authored fee; never promote foreign/ambiguous cost or paid_amount.
        if intent.cost_status == "unsupported_currency":
            return (
                cleaned,
                "unsupported_currency",
                "العملة غير مدعومة؛ يُدعم الجنيه المصري (EGP) فقط.",
                None,
                None,
                [],
            )
        if intent.cost_status in ("ambiguous", "invalid"):
            return (
                cleaned,
                "invalid_treatment_cost",
                "تكلفة العلاج المذكورة غير واضحة أو غير صالحة؛ يرجى تحديد رقم واحد دقيق بالجنيه المصري.",
                None,
                None,
                [],
            )
        if intent.cost_status == "exact" and intent.cost_decimal is not None:
            cleaned["cost"] = format_canonical_nonnegative_money(intent.cost_decimal)
        else:
            cleaned.pop("cost", None)

        # Separate legacy paid_amount from clinical write completely.
        companion_payment_spec: Optional[Dict[str, Any]] = None
        deferred_payment_amount: Optional[str] = None
        if intent.paid_status == "unsupported_currency":
            return (
                cleaned,
                "unsupported_currency",
                "عملة الدفعة غير مدعومة؛ يُدعم الجنيه المصري (EGP) فقط للدفعات.",
                None,
                None,
                [],
            )
        if intent.paid_status == "unsupported_instruction":
            extra_warnings.append("payment_requires_authorized_review")
        elif intent.paid_status in ("ambiguous", "invalid"):
            return (
                cleaned,
                "invalid_payment_amount",
                "المبلغ المدفوع المذكور غير واضح أو غير صالح؛ يرجى تحديد مبلغ دفعة دقيق بالجنيه المصري.",
                None,
                None,
                [],
            )
        if intent.paid_status == "exact" and intent.paid_decimal is not None:
            paid_str = format_canonical_money(intent.paid_decimal)
            pay_perm_err = self.executor._permission_error("create_payment")
            pay_cap_err = await self.executor._commercial_capability_error("create_payment")
            pay_roll_err = await self.executor._rollout_error("create_payment")
            recipient_mismatch = False
            if intent.paid_target_patient_id is not None and (
                bound_patient_id is None or int(intent.paid_target_patient_id) != int(bound_patient_id)
            ):
                recipient_mismatch = True
            elif intent.paid_target_patient_name is not None and not self._payment_recipient_matches(
                intent.paid_target_patient_name, bound_patient_name
            ):
                recipient_mismatch = True

            if recipient_mismatch:
                extra_warnings.append("payment_requires_authorized_review")
            elif (
                pay_perm_err is None
                and pay_cap_err is None
                and pay_roll_err is None
                and bound_patient_id is not None
            ):
                pay_params: Dict[str, Any] = {
                    "patient_id": int(bound_patient_id),
                    "amount": paid_str,
                }
                if bound_patient_name:
                    pay_params["patient_name"] = bound_patient_name
                companion_payment_spec = {
                    "tool_name": "create_payment",
                    "params": pay_params,
                    "patient_id": int(bound_patient_id),
                    "patient_name": bound_patient_name,
                }
            else:
                deferred_payment_amount = paid_str
                extra_warnings.append("payment_requires_authorized_review")

        if bound_patient_name and bound_patient_id is not None:
            raw_pname = cleaned.get("patient_name")
            if isinstance(raw_pname, str) and raw_pname.strip():
                from backend.services.assistant_actions_service import (
                    _patient_names_compatible,
                )

                if not _patient_names_compatible(raw_pname, bound_patient_name):
                    return (
                        cleaned,
                        "target_scope_invalid",
                        "اسم المريض المقترح لا يطابق المريض المحدد.",
                        None,
                        None,
                        [],
                    )
            cleaned["patient_name"] = bound_patient_name

        return (
            cleaned,
            None,
            None,
            companion_payment_spec,
            deferred_payment_amount,
            extra_warnings,
        )

    def _prepare_update_tooth_status_draft_params(
        self,
        *,
        source_text: str,
        params: Dict[str, Any],
        bound_patient_id: Optional[int],
        bound_patient_name: Optional[str],
    ) -> tuple[Dict[str, Any], Optional[str], Optional[str], List[str]]:
        """Preserve authored chart status semantics; block suspicion/negation/incidental numbers."""
        cleaned = dict(params or {})
        cleaned.pop("patient_id", None)
        extra_warnings: List[str] = []

        intent = extract_author_tooth_status_intent(source_text)
        if intent.non_affirmative:
            return (
                cleaned,
                "non_affirmative_tooth_status",
                "لم يتم تجهيز تعديل حالة السن لأن الصياغة تحتوي على نفي أو إلغاء.",
                [],
            )
        if intent.suspected:
            return (
                cleaned,
                "suspected_tooth_status_not_actionable",
                "لا يمكن تعديل مخطط الأسنان بناءً على اشتباه أو احتمال؛ يرجى التوثيق كملاحظة سريرية أو تأكيد التشخيص صراحةً.",
                [],
            )
        if intent.non_write:
            return (
                cleaned,
                "tooth_status_instruction_required",
                "النص يبدو استعلاماً أو وصفاً تاريخياً وليس طلباً صريحاً لتعديل مخطط الأسنان.",
                [],
            )
        if intent.has_conflicting_fields:
            return (
                cleaned,
                "conflicting_clinical_fields",
                "تتضمن التعليمات حقولاً متعارضة لنفس تحديث حالة السن.",
                [],
            )

        if intent.has_ambiguous_tooth or intent.has_invalid_tooth or len(intent.tooth_keys) != 1:
            cleaned.pop("tooth_number", None)
            if intent.has_ambiguous_tooth or intent.has_invalid_tooth or len(intent.tooth_keys) > 1:
                extra_warnings.append("invalid_tooth_number")
        else:
            authored_tooth = next(iter(intent.tooth_keys))
            raw_provider_tooth = cleaned.get("tooth_number")
            if raw_provider_tooth not in (None, ""):
                norm_provider_tooth = normalize_clinical_tooth_key(raw_provider_tooth)
                if norm_provider_tooth is not None and norm_provider_tooth != authored_tooth:
                    return (
                        cleaned,
                        "tooth_target_mismatch",
                        "رقم السن المقترح يختلف عن السن المحدد في النص الأصلي.",
                        [],
                    )
            cleaned["tooth_number"] = authored_tooth

        # Never allow provider-defaulted "Healthy" or unauthored condition.
        if intent.explicit_condition is not None:
            cleaned["condition"] = intent.explicit_condition
        else:
            cleaned.pop("condition", None)

        authored_notes_slot = intent.authored_notes
        raw_notes = cleaned.get("notes")
        if isinstance(raw_notes, str):
            trimmed_n = raw_notes.strip()
            if trimmed_n:
                cleaned["notes"] = trimmed_n
            else:
                cleaned.pop("notes", None)
        elif raw_notes is not None:
            cleaned.pop("notes", None)

        if cleaned.get("notes") and verify_authored_clinical_field(
            authored_notes_slot, cleaned.get("notes"), field_name="notes"
        ):
            return (
                cleaned,
                "unauthored_clinical_fact_detected",
                "تم رفض المسودة لأن الملاحظات المقترحة تحتوي على معلومات غير موثقة في النص الأصلي.",
                [],
            )
        if authored_notes_slot is not None:
            cleaned["notes"] = authored_notes_slot

        text_issue = verify_treatment_text_semantics(
            source_text=source_text,
            notes=cleaned.get("notes"),
            tooth_number=cleaned.get("tooth_number"),
            authored_notes=authored_notes_slot,
        )
        if text_issue is not None:
            return (
                cleaned,
                "semantic_rewrite_detected",
                "تم رفض المسودة لأن الملاحظات المقترحة تغيّر المعنى السريري الأصلي.",
                [],
            )

        if bound_patient_name and bound_patient_id is not None:
            raw_pname = cleaned.get("patient_name")
            if isinstance(raw_pname, str) and raw_pname.strip():
                from backend.services.assistant_actions_service import (
                    _patient_names_compatible,
                )

                if not _patient_names_compatible(raw_pname, bound_patient_name):
                    return (
                        cleaned,
                        "target_scope_invalid",
                        "اسم المريض المقترح لا يطابق المريض المحدد.",
                        [],
                    )
            cleaned["patient_name"] = bound_patient_name

        return cleaned, None, None, extra_warnings

    async def _prepare_t027_clinical_turn_draft(
        self,
        *,
        tool_name: str,
        source_text: str,
        params: Dict[str, Any],
        bound_patient_id: Optional[int],
        bound_patient_name: Optional[str] = None,
    ) -> tuple[
        Dict[str, Any],
        Optional[str],
        Optional[str],
        Optional[Dict[str, Any]],
        Optional[str],
        List[str],
    ]:
        """Unified bounded author-intent draft preparation for T027 clinical tools across all entry points."""
        eff_patient_name = bound_patient_name
        if (
            eff_patient_name is None
            and bound_patient_id is not None
            and getattr(self.user, "tenant_id", None)
            and hasattr(self.db, "execute")
            and not isinstance(self.db, Mock)
        ):
            eff_patient_name = (
                await self.db.execute(
                    select(models.Patient.name).where(
                        models.Patient.id == int(bound_patient_id),
                        models.Patient.tenant_id == int(self.user.tenant_id),
                        models.Patient.is_deleted.is_(False),
                    )
                )
            ).scalar_one_or_none()

        if tool_name in ("add_treatment_voice", "add_treatment"):
            return await self._prepare_add_treatment_draft_params(
                source_text=source_text,
                params=params,
                bound_patient_id=bound_patient_id,
                bound_patient_name=eff_patient_name,
            )

        cleaned, prep_err, prep_msg, warnings = self._prepare_update_tooth_status_draft_params(
            source_text=source_text,
            params=params,
            bound_patient_id=bound_patient_id,
            bound_patient_name=eff_patient_name,
        )
        return cleaned, prep_err, prep_msg, None, None, warnings

    async def _prepare_t028_knowledge_turn_draft(
        self,
        *,
        tool_name: str,
        source_text: str,
        params: Dict[str, Any],
        conv_kind: str,
        bound_patient_id: Optional[int],
        validated_client_refs: Optional[List[Dict[str, Any]]],
    ) -> tuple[Dict[str, Any], Optional[str], Optional[str]]:
        """Validate user-origin, non-PII, and target selection for T028 knowledge write drafts."""
        from backend.ai.knowledge_semantics import (
            FORGET_KNOWLEDGE_TOOL,
            LEARN_KNOWLEDGE_TOOL,
            detect_untrusted_or_pii_knowledge_content,
            normalize_knowledge_category,
            resolve_forget_knowledge_selection,
            validate_knowledge_item_ownership,
            verify_learn_knowledge_origin,
        )
        from backend.services.knowledge_service import (
            KnowledgePersistenceUnavailableError,
            KnowledgeService,
        )

        if conv_kind == "patient" or bound_patient_id is not None or any(
            isinstance(ref, dict)
            and ref.get("kind")
            in {"patient", "appointment", "care_session", "treatment", "treatment_plan", "payment"}
            for ref in (validated_client_refs or [])
        ):
            return (
                {},
                "target_scope_invalid",
                "لا يمكن حفظ أو حذف معرفة العيادة العامة داخل محادثة مرتبطة بمريض؛ استخدم المحادثة العامة.",
            )

        tenant_id = getattr(self.user, "tenant_id", None) if self.user else None
        if not tenant_id:
            return {}, "tenant_required", "عفواً، لا يمكن تنفيذ هذا الإجراء بدون عيادة مرتبطة."

        cleaned = dict(params or {})

        if tool_name == LEARN_KNOWLEDGE_TOOL:
            ksvc = KnowledgeService(int(tenant_id))
            try:
                ksvc.require_real_store()
            except KnowledgePersistenceUnavailableError:
                return {}, "unavailable_persistence", "مخزن معرفة العيادة الدائم غير متاح حالياً."

            patient_names: List[str] = []
            if hasattr(self.db, "execute") and not isinstance(self.db, Mock):
                patient_names = list(
                    (
                        await self.db.execute(
                            select(models.Patient.name).where(
                                models.Patient.tenant_id == int(tenant_id),
                                models.Patient.is_deleted.is_(False),
                            )
                        )
                    )
                    .scalars()
                    .all()
                )

            src_err = detect_untrusted_or_pii_knowledge_content(
                source_text, patient_names=patient_names
            )
            if src_err is not None:
                return {}, src_err[0], src_err[1]

            raw_info = cleaned.get("info_text")
            if raw_info is not None and not isinstance(raw_info, str):
                return {}, "invalid_tool_arguments", "نص المعلومة يجب أن يكون نصاً صالحاً."

            clean_info = raw_info.strip() if isinstance(raw_info, str) else ""
            origin_err = verify_learn_knowledge_origin(source_text, clean_info)
            if origin_err is not None:
                return {}, origin_err[0], origin_err[1]

            if clean_info:
                info_err = detect_untrusted_or_pii_knowledge_content(
                    clean_info, patient_names=patient_names
                )
                if info_err is not None:
                    return {}, info_err[0], info_err[1]
                cleaned["info_text"] = clean_info
            else:
                cleaned.pop("info_text", None)

            norm_cat = normalize_knowledge_category(cleaned.get("category"))
            if norm_cat is None:
                return (
                    {},
                    "invalid_tool_arguments",
                    "التصنيف يجب أن يكون أحد القيم المعتمدة: general أو pricing أو hours أو policy.",
                )
            cleaned["category"] = norm_cat
            return cleaned, None, None

        if tool_name == FORGET_KNOWLEDGE_TOOL:
            ksvc = KnowledgeService(int(tenant_id))
            try:
                ksvc.require_real_store()
                tenant_items = ksvc.list_knowledge()
            except KnowledgePersistenceUnavailableError:
                return {}, "unavailable_persistence", "مخزن معرفة العيادة الدائم غير متاح حالياً."
            except Exception:
                return {}, "unavailable_persistence", "تعذر قراءة مخزن معرفة العيادة الدائم."

            raw_item_id = cleaned.get("item_id")
            if raw_item_id is not None and not isinstance(raw_item_id, str):
                return {}, "invalid_tool_arguments", "معرف المعلومة يجب أن يكون نصاً."

            proposed_id = raw_item_id.strip() if isinstance(raw_item_id, str) else ""
            resolved_item, sel_err, sel_msg, cand_items = resolve_forget_knowledge_selection(
                source_text=source_text,
                proposed_item_id=proposed_id or None,
                tenant_items=tenant_items,
            )
            if sel_err is not None:
                # Allow empty omission to remain a non-confirmable collecting draft for explicit selection
                if sel_err == "knowledge_item_selection_required" and not proposed_id:
                    cleaned.pop("item_id", None)
                    return cleaned, None, None
                if sel_err == "ambiguous_knowledge_item" and cand_items:
                    preview_lines = []
                    for ci in cand_items[:5]:
                        cid_short = str(ci.get("id") or "")
                        ctext = str(ci.get("text") or "")[:80]
                        preview_lines.append(f"- [{cid_short}] {ctext}")
                    detail_msg = (sel_msg or "") + "\n" + "\n".join(preview_lines)
                    return {}, sel_err, detail_msg
                return {}, sel_err, sel_msg

            assert resolved_item is not None
            own_err = validate_knowledge_item_ownership(resolved_item, current_user=self.user)
            if own_err is not None:
                return {}, own_err[0], own_err[1]

            cleaned["item_id"] = str(resolved_item["id"])
            return cleaned, None, None

        return cleaned, None, None

    @staticmethod
    def _build_action_preview_dict(
        *,
        tool_name: str,
        params: Dict[str, Any],
        draft: Any = None,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "required_confirmation": True,
            "pending_tool": tool_name,
            "action": "draft_created",
            "status": "unsaved_draft",
            "saved": False,
            "approved": False,
        }
        if draft is not None:
            draft_id = getattr(draft, "draft_id", None) or getattr(draft, "id", None)
            payload.update(
                {
                    "draft_id": draft_id,
                    "action_id": draft.action_id,
                    "draft_version": draft.version,
                    "draft_state": draft.state,
                    "expires_at": draft.expires_at.isoformat(),
                    "parameters": params,
                    "missing_fields": list(getattr(draft, "missing_fields", None) or []),
                    "warnings": list(getattr(draft, "warnings", None) or []),
                    "duplicate_candidates": list(
                        getattr(draft, "duplicate_candidates", None) or []
                    ),
                }
            )
            if getattr(draft, "clinic_timezone", None) is not None:
                payload["clinic_timezone"] = draft.clinic_timezone
            if getattr(draft, "scheduled_at_local", None) is not None:
                payload["scheduled_at_local"] = draft.scheduled_at_local
            if getattr(draft, "duration_minutes", None) is not None:
                payload["duration_minutes"] = draft.duration_minutes
            if getattr(draft, "doctor_id", None) is not None:
                payload["doctor_id"] = draft.doctor_id
            if getattr(draft, "doctor_name", None) is not None:
                payload["doctor_name"] = draft.doctor_name
            if getattr(draft, "storage_location", None) is not None:
                payload["storage_location"] = draft.storage_location
            if getattr(draft, "storage_location_label", None) is not None:
                payload["storage_location_label"] = draft.storage_location_label
            if getattr(draft, "work_item_id", None) is not None:
                payload["work_item_id"] = draft.work_item_id
            if getattr(draft, "procedure_code", None) is not None:
                payload["procedure_code"] = draft.procedure_code
            if getattr(draft, "tooth_key", None) is not None:
                payload["tooth_key"] = draft.tooth_key
            if getattr(draft, "reviewed_note_content", None) is not None:
                payload["reviewed_note_content"] = draft.reviewed_note_content
            if getattr(draft, "addendum_reason", None) is not None:
                payload["addendum_reason"] = draft.addendum_reason
            if getattr(draft, "amount", None) is not None:
                payload["amount"] = draft.amount
            if getattr(draft, "currency", None) is not None:
                payload["currency"] = draft.currency
            if getattr(draft, "payment_notes", None) is not None:
                payload["payment_notes"] = draft.payment_notes
            if getattr(draft, "current_patient_due", None) is not None:
                payload["current_patient_due"] = draft.current_patient_due
            if getattr(draft, "treatment_procedure", None) is not None:
                payload["treatment_procedure"] = draft.treatment_procedure
            if getattr(draft, "treatment_status", None) is not None:
                payload["treatment_status"] = draft.treatment_status
            if getattr(draft, "treatment_cost", None) is not None:
                payload["treatment_cost"] = draft.treatment_cost
            if getattr(draft, "treatment_diagnosis", None) is not None:
                payload["treatment_diagnosis"] = draft.treatment_diagnosis
            if getattr(draft, "tooth_condition", None) is not None:
                payload["tooth_condition"] = draft.tooth_condition
            if getattr(draft, "clinical_notes", None) is not None:
                payload["clinical_notes"] = draft.clinical_notes
            if getattr(draft, "deferred_payment_amount", None) is not None:
                payload["deferred_payment_amount"] = draft.deferred_payment_amount
            if getattr(draft, "knowledge_text", None) is not None:
                payload["knowledge_text"] = draft.knowledge_text
            if getattr(draft, "knowledge_category", None) is not None:
                payload["knowledge_category"] = draft.knowledge_category
            if getattr(draft, "knowledge_item_id", None) is not None:
                payload["knowledge_item_id"] = draft.knowledge_item_id
            if getattr(draft, "knowledge_source", None) is not None:
                payload["knowledge_source"] = draft.knowledge_source
            if getattr(draft, "knowledge_created_at", None) is not None:
                payload["knowledge_created_at"] = draft.knowledge_created_at
            if getattr(draft, "knowledge_actor_name", None) is not None:
                payload["knowledge_actor_name"] = draft.knowledge_actor_name
            if getattr(draft, "knowledge_actor_id", None) is not None:
                payload["knowledge_actor_id"] = draft.knowledge_actor_id
        return payload

    @staticmethod
    def _extract_diag_metrics(
        ai_result: Dict[str, Any],
        *,
        dispatched_flag: Any,
        failed_flag: bool,
        confirmed_failure_flag: bool,
        output_invalid_flag: bool,
        provider_outcome_val: Optional[str],
        response_data: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Derive truthful bounded diagnostic fields distinguishing 0, None, and UNCERTAIN."""
        if dispatched_flag is False:
            dispatched = False
        elif dispatched_flag is True:
            dispatched = True
        else:
            dispatched = bool(
                ai_result.get("_model_used")
                or ai_result.get("_usage_present")
                or failed_flag
                or confirmed_failure_flag
                or output_invalid_flag
            )

        if not dispatched:
            tokens_in: Optional[int] = 0
            tokens_out: Optional[int] = 0
            model_used: Optional[str] = None
        else:
            usage = ai_result.get("usage") if isinstance(ai_result.get("usage"), dict) else None
            if usage is not None and (
                ai_result.get("_usage_present") is True
                or "prompt_tokens" in usage
                or "completion_tokens" in usage
            ):
                raw_in = usage.get("prompt_tokens")
                raw_out = usage.get("completion_tokens")
                tokens_in = int(raw_in) if isinstance(raw_in, (int, float)) else None
                tokens_out = int(raw_out) if isinstance(raw_out, (int, float)) else None
            else:
                tokens_in = None
                tokens_out = None
            raw_model = ai_result.get("_model_used")
            model_used = str(raw_model)[:50] if raw_model and str(raw_model) != "unknown" else None

        if provider_outcome_val == ProviderOutcome.MAYBE_DISPATCHED.value or (
            failed_flag and not confirmed_failure_flag and not output_invalid_flag
        ):
            status = "UNCERTAIN"
        elif response_data.get("success"):
            status = "SUCCESS"
        else:
            status = "FAILURE"

        err_type = response_data.get("error") if not response_data.get("success") else None
        return {
            "model_used": model_used,
            "tokens_in": tokens_in,
            "tokens_out": tokens_out,
            "status": status,
            "error_type": err_type,
        }

    async def _create_group_drafts(
        self,
        *,
        conv: AssistantConversation,
        tenant_id: int,
        user_id: int,
        specs: List[Dict[str, Any]],
    ) -> tuple[List[AssistantActionDraftPreview], Dict[str, Any], List[Any]]:
        """Materialize a bounded compound plan as ordered, independently reviewable drafts (T029)."""
        from backend.services.assistant_actions_service import (
            ALL_BLOCKING_ACTION_WARNINGS,
            build_action_group_preview,
            validate_action_target_and_authority,
        )

        if not specs or len(specs) > 5:
            raise HTTPException(
                status_code=422, detail="Compound action plan must contain 2 to 5 steps."
            )
        issued_at = datetime.now(timezone.utc)
        shared_group_id = str(uuid.uuid4())
        created: Dict[int, AssistantActionDraft] = {}
        previews: List[AssistantActionDraftPreview] = []
        rows: List[AssistantActionDraft] = []

        for index, spec in enumerate(specs):
            tool_name = str(spec.get("tool_name") or "").strip()
            if not tool_name:
                raise HTTPException(status_code=422, detail="Compound plan step tool is required.")
            depends_on_step = spec.get("depends_on_step")
            if depends_on_step is not None and (
                not isinstance(depends_on_step, int)
                or isinstance(depends_on_step, bool)
                or depends_on_step < 0
                or depends_on_step >= index
            ):
                raise HTTPException(
                    status_code=422,
                    detail="Compound plan dependency must reference an earlier step.",
                )

            raw_params = dict(spec.get("params") or {})
            # Untrusted proposals may never bind a patient/appointment/session target directly.
            for forbidden_key in ("patient_id", "appointment_id", "care_session_id"):
                raw_params.pop(forbidden_key, None)
            if depends_on_step is not None:
                # Identity is resolved exclusively from the predecessor's committed receipt.
                raw_params.pop("patient_name", None)
                bound_pid = None
                bound_pname = None
            else:
                bound_pid = spec.get("patient_id")
                bound_pname = spec.get("patient_name")
                if bound_pid is not None:
                    # The conversation/scope binding is authoritative, not the proposal text.
                    raw_params.pop("patient_name", None)
            cleaned_params, _ = _sanitize_draft_params_for_storage(
                tool_name,
                raw_params,
                bound_patient_id=bound_pid,
                bound_patient_name=bound_pname,
            )
            validated = await validate_action_target_and_authority(
                self.db,
                current_user=self.user,
                tenant_id=tenant_id,
                conv=conv,
                tool_name=tool_name,
                params=cleaned_params,
                patient_id=bound_pid,
                care_session_id=None,
                require_complete=False,
            )
            warnings = list(validated.warnings)
            has_blocking = any(w in ALL_BLOCKING_ACTION_WARNINGS for w in warnings)
            requires_patient = (
                tool_name != "create_patient"
                and tool_registry.get_definition(tool_name) is not None
                and tool_registry.get_definition(tool_name).input_schema is not None
                and "patient_name"
                in tool_registry.get_definition(tool_name).input_schema.model_fields
                and tool_registry.get_definition(tool_name)
                .input_schema.model_fields["patient_name"]
                .is_required()
            )
            can_be_ready = (
                validated.missing_fields_count == 0
                and not has_blocking
                and (not requires_patient or validated.patient_id is not None)
            )
            # Dependent steps stay collecting until their receipt-bound patient is materialized.
            state = "ready" if (depends_on_step is None and can_be_ready) else "collecting"
            expires_at = (
                issued_at + timedelta(minutes=CONFIRMATION_TTL_MINUTES)
                if state == "ready"
                else default_conversation_expires_at()
            )
            predecessor = created.get(depends_on_step) if depends_on_step is not None else None
            row = store_assistant_action_draft(
                self.db,
                tenant_id=tenant_id,
                owner_user_id=user_id,
                conversation_id=conv.id,
                action_id=str(uuid.uuid4()),
                group_id=shared_group_id,
                step_index=index,
                depends_on_draft_id=predecessor.id if predecessor is not None else None,
                depends_on_action_id=predecessor.action_id if predecessor is not None else None,
                tool_name=tool_name,
                tool_version="1",
                parameters=validated.params,
                patient_id=validated.patient_id,
                care_session_id=validated.care_session_id,
                missing_fields_count=validated.missing_fields_count,
                expires_at=expires_at,
                created_at=issued_at,
                state=state,
                version=1,
            )
            await self.db.flush()
            created[index] = row
            rows.append(row)
            dependency_status = "waiting" if depends_on_step is not None else "not_applicable"
            previews.append(
                build_draft_preview(
                    row,
                    now=issued_at,
                    patient_name=(
                        validated.patient.name
                        if validated.patient is not None
                        else spec.get("patient_name")
                    ),
                    missing_fields=validated.missing_fields,
                    warnings=warnings,
                    duplicate_candidates=validated.duplicate_candidates,
                    clinic_timezone=validated.clinic_timezone,
                    scheduled_at_local=validated.scheduled_at_local,
                    duration_minutes=validated.duration_minutes,
                    doctor_id=validated.doctor_id,
                    doctor_name=validated.doctor_name,
                    amount=validated.amount,
                    currency=validated.currency,
                    payment_notes=validated.payment_notes,
                    current_patient_due=validated.current_patient_due,
                    dependency_status=dependency_status,
                    dependency_message=(
                        "الخطوة السابقة لم تكتمل بعد؛ لا يمكن تأكيد الخطوة التابعة الآن."
                        if depends_on_step is not None
                        else None
                    ),
                )
            )

        group_preview = await build_action_group_preview(
            self.db,
            current_user=self.user,
            tenant_id=tenant_id,
            drafts=rows,
            group_id=shared_group_id,
            draft_previews=previews,
        )
        first_draft = previews[0]
        safe_data = self._build_action_preview_dict(
            tool_name=first_draft.tool_name,
            params=first_draft.parameters,
            draft=first_draft,
        )
        safe_data["group_id"] = shared_group_id
        safe_data["group_status"] = group_preview.status if group_preview is not None else "collecting"
        safe_data["group_step_count"] = len(rows)
        return previews, safe_data, ([group_preview] if group_preview is not None else [])

    async def _persist_durable_turn(
        self,
        *,
        conversation: Optional[AssistantConversation],
        resolved_patient_id: Optional[int],
        text_input: str,
        outcome_type: str,
        message_text: str,
        tool_name: Optional[str],
        params: Dict[str, Any],
        tool_result: Any,
        risk_level: Optional[str],
        safe_error: Optional[str],
        suggestions: Optional[List[str]],
        validated_client_refs: Optional[List[Dict[str, Any]]],
        request_id: str,
        client_request_id: Optional[str] = None,
        run_client_req_id: str,
        req_fingerprint: str,
        operation: str,
        has_patient_scope: bool,
        dispatched: bool,
        clarification: Optional[Dict[str, Any]] = None,
        write_draft_spec: Optional[Dict[str, Any]] = None,
        extra_safe_data: Optional[Dict[str, Any]] = None,
        provider_excluded: bool = False,
    ) -> AssistantTurnResult:
        """Persist encrypted messages, optional action drafts, and AssistantRequestRun atomically."""
        require_assistant_cipher()
        tenant_id = int(self.user.tenant_id)
        user_id = int(self.user.id)
        await _bind_postgres_rls_context(self.db, tenant_id=tenant_id, user_id=user_id)

        now = datetime.now(timezone.utc)
        conv: Optional[AssistantConversation] = None
        if conversation is not None:
            conv_stmt = (
                select(AssistantConversation)
                .where(
                    AssistantConversation.id == conversation.id,
                    AssistantConversation.tenant_id == tenant_id,
                    AssistantConversation.owner_user_id == user_id,
                    AssistantConversation.deleted_at.is_(None),
                    AssistantConversation.expires_at > now,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            conv = (await self.db.execute(conv_stmt)).scalars().first()
            tombstone = (
                await self.db.execute(
                    select(AssistantDeletionRecord.id).where(
                        AssistantDeletionRecord.tenant_id == tenant_id,
                        AssistantDeletionRecord.owner_user_id == user_id,
                        AssistantDeletionRecord.conversation_id == conversation.id,
                    )
                )
            ).first()
            if conv is None or tombstone is not None:
                raise HTTPException(status_code=404, detail="Conversation not found")
        else:
            conv = AssistantConversation(
                id=str(uuid.uuid4()),
                tenant_id=tenant_id,
                owner_user_id=user_id,
                kind="patient" if resolved_patient_id is not None else "general",
                patient_id=resolved_patient_id,
                version=1,
                expires_at=default_conversation_expires_at(),
            )
            self.db.add(conv)
            await self.db.flush()

        trusted_refs = _derive_trusted_source_refs(
            tool_name,
            tool_result,
            bound_patient_id=conv.patient_id if conv.kind == "patient" else resolved_patient_id,
            validated_client_refs=validated_client_refs,
        )
        trusted_ref_dicts = (
            [{"kind": r.kind, "id": r.id} for r in trusted_refs]
            if trusted_refs
            else None
        )
        referenced_pids = extract_referenced_patient_ids(
            bound_patient_id=conv.patient_id if conv.kind == "patient" else None,
            resolved_patient_id=resolved_patient_id,
            trusted_refs=trusted_refs,
            tool_result=tool_result,
            clarification=clarification,
        )

        # Post-I/O live authorization & visibility revalidation under the conversation lock BEFORE any writes
        check_tools = [t for t in (tool_name, write_draft_spec.get("tool_name") if write_draft_spec else None) if t]
        if write_draft_spec:
            for group_step in write_draft_spec.get("group_draft_specs") or []:
                step_tool = group_step.get("tool_name") if isinstance(group_step, dict) else None
                if step_tool and step_tool not in check_tools:
                    check_tools.append(step_tool)
        auth_denial = await self._recheck_replay_authorization(
            tools=check_tools,
            patient_id=conv.patient_id if conv.kind == "patient" else resolved_patient_id,
            has_patient_scope=bool(
                has_patient_scope
                or (referenced_pids and outcome_type != "clarification")
            ),
        )
        if auth_denial is not None:
            raise HTTPException(
                status_code=403,
                detail=auth_denial.message or "ليس لديك صلاحية للوصول إلى هذا المريض.",
            )

        vis = get_visibility_service(self.db, self.user, tenant_id)
        if conv.kind == "patient":
            if conv.patient_id is None or not await vis.can_view_patient(conv.patient_id):
                raise HTTPException(
                    status_code=403,
                    detail="Patient access is no longer available for this conversation.",
                )
            p_exists = (
                await self.db.execute(
                    select(models.Patient.id).where(
                        models.Patient.id == conv.patient_id,
                        models.Patient.tenant_id == tenant_id,
                        models.Patient.is_deleted.is_(False),
                    )
                )
            ).scalar_one_or_none()
            if p_exists is None:
                raise HTTPException(
                    status_code=403,
                    detail="Patient access is no longer available for this conversation.",
                )

        for pid in referenced_pids:
            if not await vis.can_view_patient(pid):
                raise HTTPException(
                    status_code=403,
                    detail="Patient access is no longer available for this conversation.",
                )

        if trusted_refs:
            await _validate_and_canonicalize_source_refs(
                self.db,
                current_user=self.user,
                tenant_id=tenant_id,
                source_refs=trusted_refs,
            )

        clean_suggestions = sanitize_suggestions(suggestions)
        freshness, missing_data = _derive_freshness_and_missing(tool_name, params, tool_result)

        safe_data: Optional[Dict[str, Any]] = dict(extra_safe_data) if extra_safe_data else None
        if write_draft_spec is None and isinstance(tool_result, dict) and outcome_type == "answer":
            # T032: only actor/patient-authorized, source-backed fields may reach
            # the client payload or encrypted restored history.  The raw tool
            # result (which can contain clinic-wide finance data) is never copied
            # verbatim.  Projection fails closed when patient identity is absent.
            # Pass the *verified* visible patient-id set: each id in
            # `referenced_pids` was already rechecked with the visibility
            # service above.  Projection never infers visibility from mere
            # presence of an id in the raw result.
            safe_data = project_read_result(
                tool_name,
                tool_result,
                user=self.user,
                patient_authorized=bool(
                    referenced_pids
                    or (conv.patient_id if conv.kind == "patient" else None)
                    or resolved_patient_id
                ),
                authorized_patient_ids=set(referenced_pids),
            )
            # If projection replaced the message because finance fields were
            # redacted, the redacted text (not the raw financial wording) is
            # what is stored as history and exposed as model-facing text.
            if isinstance(safe_data, dict) and (
                "message_en" in safe_data or "message" in (safe_data.get("redacted_fields") or [])
            ):
                message_text = safe_data.get("message") or message_text

        user_msg = store_assistant_message(
            self.db,
            conversation_id=conv.id,
            tenant_id=tenant_id,
            author="user",
            content=text_input,
            source_refs=_merge_message_source_refs(
                validated_client_refs or None,
                provider_excluded=provider_excluded,
            ),
        )
        assistant_msg = store_assistant_message(
            self.db,
            conversation_id=conv.id,
            tenant_id=tenant_id,
            author="assistant",
            content=message_text or "تمت معالجة الطلب.",
            source_refs=_merge_message_source_refs(
                trusted_ref_dicts,
                provider_excluded=provider_excluded,
            ),
        )
        await self.db.flush()

        draft_previews: List[AssistantActionDraftPreview] = []
        group_previews: List[Any] = []
        group_specs = list((write_draft_spec or {}).get("group_draft_specs") or [])
        if write_draft_spec is not None and group_specs:
            draft_previews, group_safe_data, group_previews = await self._create_group_drafts(
                conv=conv,
                tenant_id=tenant_id,
                user_id=user_id,
                specs=group_specs,
            )
            safe_data = {**(safe_data or {}), **group_safe_data}
        elif write_draft_spec is not None:
            draft_tool = write_draft_spec["tool_name"]
            cleaned_params, missing_cnt = _sanitize_draft_params_for_storage(
                draft_tool,
                write_draft_spec.get("params") or {},
                bound_patient_id=write_draft_spec.get("patient_id"),
                bound_patient_name=write_draft_spec.get("patient_name"),
            )
            draft_patient_id = write_draft_spec.get("patient_id")
            draft_care_session_id = write_draft_spec.get("care_session_id")
            if draft_care_session_id is None and validated_client_refs and draft_tool == "record_medical_note":
                cs_refs = [
                    int(r["id"])
                    for r in validated_client_refs
                    if isinstance(r, dict) and r.get("kind") == "care_session"
                ]
                if len(cs_refs) == 1:
                    draft_care_session_id = cs_refs[0]
                elif len(cs_refs) > 1:
                    raise HTTPException(
                        status_code=409,
                        detail="Ambiguous care_session references; specify a single target care session.",
                    )

            from backend.services.assistant_actions_service import (
                ALL_BLOCKING_ACTION_WARNINGS,
                validate_action_target_and_authority,
            )

            validated_ctx = await validate_action_target_and_authority(
                self.db,
                current_user=self.user,
                tenant_id=tenant_id,
                conv=conv,
                tool_name=draft_tool,
                params=cleaned_params,
                patient_id=draft_patient_id,
                care_session_id=draft_care_session_id,
                require_complete=False,
            )
            cleaned_params = validated_ctx.params
            missing_cnt = validated_ctx.missing_fields_count
            bound_pid_final = validated_ctx.patient_id
            bound_csid_final = validated_ctx.care_session_id
            bound_pname_final = (
                validated_ctx.patient.name
                if validated_ctx.patient is not None
                else (
                    None
                    if draft_tool == "create_payment"
                    else write_draft_spec.get("patient_name")
                )
            )

            intake_warnings = [
                str(w)
                for w in (write_draft_spec.get("intake_warnings") or [])
                if isinstance(w, str) and w
            ]
            combined_warnings: List[str] = []
            for w in intake_warnings + list(validated_ctx.warnings):
                if w not in combined_warnings:
                    combined_warnings.append(w)
            has_blocking_intake = any(w in BLOCKING_INTAKE_WARNINGS for w in intake_warnings)
            has_blocking_booking = any(
                w in ALL_BLOCKING_ACTION_WARNINGS for w in validated_ctx.warnings
            )
            has_blocking_warning = has_blocking_intake or has_blocking_booking

            defn_draft = tool_registry.get_definition(draft_tool)
            requires_patient = (
                draft_tool != "create_patient"
                and defn_draft is not None
                and defn_draft.input_schema is not None
                and "patient_name" in defn_draft.input_schema.model_fields
                and defn_draft.input_schema.model_fields["patient_name"].is_required()
            )
            if has_blocking_intake:
                missing_cnt = max(missing_cnt, 1)
            is_ready_draft = (
                missing_cnt == 0
                and not has_blocking_warning
                and (not requires_patient or bound_pid_final is not None)
            )
            draft_state = "ready" if is_ready_draft else "collecting"
            issued_at = datetime.now(timezone.utc)
            draft_expires_at = (
                issued_at + timedelta(minutes=CONFIRMATION_TTL_MINUTES)
                if is_ready_draft
                else default_conversation_expires_at()
            )

            action_id = str(uuid.uuid4())
            draft_version = 1
            supersede_draft_id = write_draft_spec.get("supersede_draft_id")
            if isinstance(supersede_draft_id, str) and supersede_draft_id:
                expected_aid = write_draft_spec.get("expected_supersede_action_id")
                expected_ver = write_draft_spec.get("expected_supersede_version")
                prev_draft = (
                    await self.db.execute(
                        select(AssistantActionDraft)
                        .where(
                            AssistantActionDraft.id == supersede_draft_id,
                            AssistantActionDraft.tenant_id == tenant_id,
                            AssistantActionDraft.owner_user_id == user_id,
                            AssistantActionDraft.conversation_id == conv.id,
                            AssistantActionDraft.tool_name == draft_tool,
                            AssistantActionDraft.state == "collecting",
                            AssistantActionDraft.invalidated_at.is_(None),
                        )
                        .with_for_update()
                        .execution_options(populate_existing=True)
                    )
                ).scalars().first()
                if prev_draft is None:
                    raise HTTPException(
                        status_code=409,
                        detail="Target collecting action draft is no longer eligible to supersede.",
                    )
                if (expected_aid is not None and prev_draft.action_id != str(expected_aid)) or (
                    expected_ver is not None and int(prev_draft.version) != int(expected_ver)
                ):
                    raise HTTPException(
                        status_code=409,
                        detail="Target collecting action draft version changed concurrently.",
                    )
                prev_exec = (
                    await self.db.execute(
                        select(AssistantExecution.id).where(
                            AssistantExecution.tenant_id == tenant_id,
                            AssistantExecution.owner_user_id == user_id,
                            AssistantExecution.action_id == prev_draft.action_id,
                            AssistantExecution.draft_version == int(prev_draft.version),
                        )
                    )
                ).first()
                if prev_exec is not None:
                    raise HTTPException(
                        status_code=409,
                        detail="Target action draft already has an execution record.",
                    )
                prev_draft.state = "superseded"
                prev_draft.invalidated_at = issued_at
                action_id = prev_draft.action_id
                draft_version = int(prev_draft.version) + 1
                await self.db.flush()

            companion_specs = list(write_draft_spec.get("companion_draft_specs") or [])
            shared_group_id = str(uuid.uuid4()) if companion_specs else None

            draft_row = store_assistant_action_draft(
                self.db,
                tenant_id=tenant_id,
                owner_user_id=user_id,
                conversation_id=conv.id,
                action_id=action_id,
                group_id=shared_group_id,
                step_index=0,
                tool_name=draft_tool,
                tool_version="1",
                parameters=cleaned_params,
                patient_id=bound_pid_final,
                care_session_id=bound_csid_final,
                missing_fields_count=missing_cnt,
                expires_at=draft_expires_at,
                created_at=issued_at,
                state=draft_state,
                version=draft_version,
            )
            await self.db.flush()
            deferred_pay_amt = write_draft_spec.get("deferred_payment_amount")
            draft_previews.append(
                build_draft_preview(
                    draft_row,
                    now=issued_at,
                    patient_name=bound_pname_final,
                    missing_fields=validated_ctx.missing_fields,
                    warnings=combined_warnings,
                    duplicate_candidates=validated_ctx.duplicate_candidates,
                    clinic_timezone=validated_ctx.clinic_timezone,
                    scheduled_at_local=validated_ctx.scheduled_at_local,
                    duration_minutes=validated_ctx.duration_minutes,
                    doctor_id=validated_ctx.doctor_id,
                    doctor_name=validated_ctx.doctor_name,
                    storage_location=validated_ctx.storage_location,
                    storage_location_label=validated_ctx.storage_location_label,
                    work_item_id=validated_ctx.work_item_id,
                    procedure_code=validated_ctx.procedure_code,
                    tooth_key=validated_ctx.tooth_key,
                    reviewed_note_content=validated_ctx.reviewed_note_content,
                    addendum_reason=validated_ctx.addendum_reason,
                    amount=validated_ctx.amount,
                    currency=validated_ctx.currency,
                    payment_notes=validated_ctx.payment_notes,
                    current_patient_due=validated_ctx.current_patient_due,
                    treatment_procedure=validated_ctx.treatment_procedure,
                    treatment_status=validated_ctx.treatment_status,
                    treatment_cost=validated_ctx.treatment_cost,
                    treatment_diagnosis=validated_ctx.treatment_diagnosis,
                    tooth_condition=validated_ctx.tooth_condition,
                    clinical_notes=validated_ctx.clinical_notes,
                    knowledge_text=validated_ctx.knowledge_text,
                    knowledge_category=validated_ctx.knowledge_category,
                    knowledge_item_id=validated_ctx.knowledge_item_id,
                    knowledge_source=validated_ctx.knowledge_source,
                    knowledge_created_at=validated_ctx.knowledge_created_at,
                    knowledge_actor_name=validated_ctx.knowledge_actor_name,
                    knowledge_actor_id=validated_ctx.knowledge_actor_id,
                    deferred_payment_amount=deferred_pay_amt,
                )
            )
            for comp_idx, comp_spec in enumerate(companion_specs, start=1):
                comp_tool = comp_spec["tool_name"]
                comp_cleaned, _ = _sanitize_draft_params_for_storage(
                    comp_tool,
                    comp_spec.get("params") or {},
                    bound_patient_id=comp_spec.get("patient_id"),
                    bound_patient_name=comp_spec.get("patient_name"),
                )
                comp_validated = await validate_action_target_and_authority(
                    self.db,
                    current_user=self.user,
                    tenant_id=tenant_id,
                    conv=conv,
                    tool_name=comp_tool,
                    params=comp_cleaned,
                    patient_id=comp_spec.get("patient_id"),
                    care_session_id=None,
                    require_complete=False,
                )
                comp_warnings = [
                    str(w)
                    for w in (comp_spec.get("intake_warnings") or [])
                    if isinstance(w, str) and w
                ]
                for w in comp_validated.warnings:
                    if w not in comp_warnings:
                        comp_warnings.append(w)
                comp_missing_cnt = comp_validated.missing_fields_count
                comp_defn = tool_registry.get_definition(comp_tool)
                comp_req_patient = (
                    comp_tool != "create_patient"
                    and comp_defn is not None
                    and comp_defn.input_schema is not None
                    and "patient_name" in comp_defn.input_schema.model_fields
                    and comp_defn.input_schema.model_fields["patient_name"].is_required()
                )
                comp_blocking = any(
                    w in ALL_BLOCKING_ACTION_WARNINGS for w in comp_validated.warnings
                )
                comp_ready = (
                    comp_missing_cnt == 0
                    and not comp_blocking
                    and (not comp_req_patient or comp_validated.patient_id is not None)
                )
                comp_state = "ready" if comp_ready else "collecting"
                comp_expires = (
                    issued_at + timedelta(minutes=CONFIRMATION_TTL_MINUTES)
                    if comp_ready
                    else default_conversation_expires_at()
                )
                comp_row = store_assistant_action_draft(
                    self.db,
                    tenant_id=tenant_id,
                    owner_user_id=user_id,
                    conversation_id=conv.id,
                    action_id=str(uuid.uuid4()),
                    group_id=shared_group_id,
                    step_index=comp_idx,
                    tool_name=comp_tool,
                    tool_version="1",
                    parameters=comp_validated.params,
                    patient_id=comp_validated.patient_id,
                    care_session_id=comp_validated.care_session_id,
                    missing_fields_count=comp_missing_cnt,
                    expires_at=comp_expires,
                    created_at=issued_at,
                    state=comp_state,
                    version=1,
                )
                await self.db.flush()
                draft_previews.append(
                    build_draft_preview(
                        comp_row,
                        now=issued_at,
                        patient_name=(
                            comp_validated.patient.name
                            if comp_validated.patient is not None
                            else comp_spec.get("patient_name")
                        ),
                        missing_fields=comp_validated.missing_fields,
                        warnings=comp_warnings,
                        duplicate_candidates=comp_validated.duplicate_candidates,
                        amount=comp_validated.amount,
                        currency=comp_validated.currency,
                        payment_notes=comp_validated.payment_notes,
                        current_patient_due=comp_validated.current_patient_due,
                    )
                )
            first_draft = draft_previews[0]
            draft_meta = self._build_action_preview_dict(
                tool_name=first_draft.tool_name,
                params=first_draft.parameters,
                draft=first_draft,
            )
            safe_data = {**(safe_data or {}), **draft_meta}

        if provider_excluded:
            safe_data = {**(safe_data or {}), "provider_excluded": True}

        has_extra_payload = bool(
            clean_suggestions
            or clarification
            or freshness
            or missing_data
            or safe_data
            or draft_previews
        )
        payload_msg_id: Optional[str] = None
        if has_extra_payload:
            stored_payload_data = dict(safe_data) if isinstance(safe_data, dict) else safe_data
            if isinstance(stored_payload_data, dict):
                # Keep duplicate candidate identities exclusively in live-visibility structured projections
                stored_payload_data.pop("duplicate_candidates", None)
            product_payload = {
                TURN_PAYLOAD_MARKER: True,
                "message": message_text or "تمت معالجة الطلب.",
                "suggestions": clean_suggestions,
                "clarification": clarification,
                "freshness": freshness,
                "missing_data": missing_data,
                "data": stored_payload_data,
                "source_refs": trusted_ref_dicts,
                "referenced_patient_ids": referenced_pids,
            }
            if provider_excluded:
                product_payload["provider_excluded"] = True
            payload_msg = store_assistant_message(
                self.db,
                conversation_id=conv.id,
                tenant_id=tenant_id,
                author="tool",
                content=json.dumps(product_payload, ensure_ascii=False, default=str),
                source_refs=_merge_message_source_refs(
                    trusted_ref_dicts,
                    provider_excluded=provider_excluded,
                ),
            )
            await self.db.flush()
            payload_msg_id = payload_msg.id

        conv.version = int(conv.version or 1) + 1
        # T036/R3: anchor at the EXACT persisted latest message timestamp, never
        # a fresh clock reading taken while updating the conversation.  The
        # 30-day contract measures from the last persisted user/assistant/tool
        # payload row (or created_at for an empty conversation).
        anchor = await persisted_message_anchor(
            self.db, conversation_id=conv.id, tenant_id=tenant_id
        ) or _as_utc(conv.created_at) or datetime.now(timezone.utc)
        conv.last_message_at = anchor
        conv.expires_at = anchor + timedelta(days=CONVERSATION_RETENTION_DAYS)

        turn_result = AssistantTurnResult(
            request_id=request_id,
            client_request_id=client_request_id or _display_client_request_id(run_client_req_id),
            conversation_id=conv.id,
            conversation_version=conv.version,
            request_status="committed",
            outcome_type=outcome_type,  # type: ignore[arg-type]
            replayed=False,
            success=(outcome_type != "error" and safe_error is None),
            message=message_text,
            tool=tool_name,
            risk_level=risk_level,
            error=safe_error,
            user_message_id=user_msg.id,
            assistant_message_id=assistant_msg.id,
            clarification=clarification,
            action_drafts=draft_previews,
            action_groups=group_previews,
            source_refs=trusted_refs,
            freshness=freshness,
            missing_data=missing_data,
            data=safe_data,
            suggestions=clean_suggestions,
        )

        receipt_refs = _turn_result_to_safe_receipt_refs(
            turn_result,
            request_fingerprint=req_fingerprint,
            operation=operation,
            request_status="committed",
            patient_id=conv.patient_id if conv.kind == "patient" else resolved_patient_id,
            tenant_id=tenant_id,
            has_patient_scope=bool(
                has_patient_scope
                or (conv.kind == "patient" and conv.patient_id is not None)
                or resolved_patient_id is not None
                or referenced_pids
            ),
            payload_message_id=payload_msg_id,
            referenced_patient_ids=referenced_pids,
            provider_excluded=provider_excluded,
        )

        existing_run = (
            await self.db.execute(
                select(AssistantRequestRun)
                .where(
                    AssistantRequestRun.tenant_id == tenant_id,
                    AssistantRequestRun.owner_user_id == user_id,
                    AssistantRequestRun.client_request_id == run_client_req_id,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalars().first()
        if existing_run is not None:
            existing_refs = (
                existing_run.execution_receipt_refs
                if isinstance(existing_run.execution_receipt_refs, dict)
                else {}
            )
            if (
                (existing_run.conversation_id is not None and existing_run.conversation_id != conv.id)
                or (existing_refs.get("operation") is not None and existing_refs.get("operation") != operation)
                or (existing_refs.get("request_fingerprint") is not None and existing_refs.get("request_fingerprint") != req_fingerprint)
            ):
                await self.db.rollback()
                raise HTTPException(
                    status_code=409,
                    detail="Conflicting replay for client_request_id.",
                )
            if existing_refs.get("request_status") == "committed":
                existing_run_id = existing_run.id
                await self.db.rollback()
                await _bind_postgres_rls_context(self.db, tenant_id=tenant_id, user_id=user_id)
                reloaded_run = (
                    await self.db.execute(
                        select(AssistantRequestRun)
                        .where(
                            AssistantRequestRun.id == existing_run_id,
                            AssistantRequestRun.tenant_id == tenant_id,
                            AssistantRequestRun.owner_user_id == user_id,
                        )
                        .execution_options(populate_existing=True)
                    )
                ).scalars().first()
                if reloaded_run is not None:
                    app_svc = AssistantApplicationService(
                        self.db,
                        self.user,
                        tenant_id=tenant_id,
                        system_bind=getattr(self, "system_bind", None),
                    )
                    return await app_svc._reconstruct_turn_from_run(
                        reloaded_run, conv=None, raw_client_request_id=client_request_id
                    )
            merged_refs = dict(existing_refs)
            merged_refs.update(receipt_refs)
            existing_run.conversation_id = conv.id
            existing_run.dispatch_state = "succeeded"
            existing_run.safe_error_code = safe_error
            existing_run.execution_receipt_refs = merged_refs
            turn_result.request_id = existing_run.id
        else:
            run_row = AssistantRequestRun(
                id=request_id,
                tenant_id=tenant_id,
                owner_user_id=user_id,
                conversation_id=conv.id,
                client_request_id=run_client_req_id,
                provider_profile_id="local",
                limit_group="local",
                model_name="local",
                dispatch_state="succeeded",
                safe_error_code=safe_error,
                execution_receipt_refs=receipt_refs,
                diagnostic_expires_at=default_diagnostic_expires_at(),
            )
            self.db.add(run_row)

        try:
            await self.db.commit()
        except IntegrityError:
            await self.db.rollback()
            await _bind_postgres_rls_context(self.db, tenant_id=tenant_id, user_id=user_id)
            winner = (
                await self.db.execute(
                    select(AssistantRequestRun)
                    .where(
                        AssistantRequestRun.tenant_id == tenant_id,
                        AssistantRequestRun.owner_user_id == user_id,
                        AssistantRequestRun.client_request_id == run_client_req_id,
                    )
                    .execution_options(populate_existing=True)
                )
            ).scalars().first()
            if winner is not None:
                w_refs = (
                    winner.execution_receipt_refs
                    if isinstance(winner.execution_receipt_refs, dict)
                    else {}
                )
                if (
                    (winner.conversation_id is not None and winner.conversation_id != conv.id)
                    or (w_refs.get("operation") is not None and w_refs.get("operation") != operation)
                    or (w_refs.get("request_fingerprint") is not None and w_refs.get("request_fingerprint") != req_fingerprint)
                ):
                    raise HTTPException(
                        status_code=409,
                        detail="Conflicting replay for client_request_id.",
                    )
                app_svc = AssistantApplicationService(
                    self.db,
                    self.user,
                    tenant_id=tenant_id,
                    system_bind=getattr(self, "system_bind", None),
                )
                return await app_svc._reconstruct_turn_from_run(
                    winner, conv=None, raw_client_request_id=client_request_id
                )
            raise
        return turn_result

    async def _record_noncommitted_request_run(
        self,
        *,
        request_id: str,
        conversation_id: Optional[str],
        eff_patient_id: Optional[int],
        tenant_id: int,
        user_id: int,
        run_client_req_id: str,
        req_fingerprint: str,
        operation: str,
        request_status: str,
        safe_error_code: Optional[str],
        dispatched: bool,
        tool_name: Optional[str],
        has_patient_scope: bool,
    ) -> str:
        """Record/update content-free operational AssistantRequestRun for non-committed states."""
        if not hasattr(self.db, "execute") or isinstance(self.db, Mock) or not tenant_id:
            return request_id
        try:
            await _bind_postgres_rls_context(self.db, tenant_id=tenant_id, user_id=user_id)
            existing_run = (
                await self.db.execute(
                    select(AssistantRequestRun)
                    .where(
                        AssistantRequestRun.tenant_id == tenant_id,
                        AssistantRequestRun.owner_user_id == user_id,
                        AssistantRequestRun.client_request_id == run_client_req_id,
                    )
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            ).scalars().first()
            if existing_run is not None:
                existing_refs = (
                    existing_run.execution_receipt_refs
                    if isinstance(existing_run.execution_receipt_refs, dict)
                    else {}
                )
                if existing_refs.get("request_status") == "committed":
                    return existing_run.id

            refs = dict(existing_run.execution_receipt_refs or {}) if existing_run else {}
            refs.update(
                {
                    "version": 1,
                    "operation": operation,
                    "request_fingerprint": req_fingerprint,
                    "request_status": request_status,
                    "outcome_type": "error",
                    "tool": AIQuotaService._safe_tool(tool_name) if tool_name else None,
                    "safe_error_code": safe_error_code,
                    "has_patient_scope": bool(has_patient_scope or eff_patient_id is not None),
                }
            )
            if eff_patient_id is not None:
                refs["patient_scope_digest"] = AIQuotaService.patient_scope_digest(tenant_id, eff_patient_id)

            if existing_run is not None:
                if conversation_id is not None:
                    existing_run.conversation_id = conversation_id
                existing_run.safe_error_code = safe_error_code
                existing_run.execution_receipt_refs = refs
                await self.db.commit()
                return existing_run.id

            dispatch_state = (
                "uncertain"
                if request_status == "uncertain"
                else ("capacity_blocked" if request_status == "capacity_blocked" else "failed")
            )
            run_row = AssistantRequestRun(
                id=request_id,
                tenant_id=tenant_id,
                owner_user_id=user_id,
                conversation_id=conversation_id,
                client_request_id=run_client_req_id,
                provider_profile_id="local",
                limit_group="local",
                model_name="local",
                dispatch_state=dispatch_state,
                safe_error_code=safe_error_code,
                execution_receipt_refs=refs,
                diagnostic_expires_at=default_diagnostic_expires_at(),
            )
            self.db.add(run_row)
            try:
                await self.db.commit()
            except IntegrityError:
                await self.db.rollback()
                winner = (
                    await self.db.execute(
                        select(AssistantRequestRun).where(
                            AssistantRequestRun.tenant_id == tenant_id,
                            AssistantRequestRun.owner_user_id == user_id,
                            AssistantRequestRun.client_request_id == run_client_req_id,
                        )
                    )
                ).scalars().first()
                if winner is not None:
                    return winner.id
                raise
            return request_id
        except Exception as exc:
            try:
                await self.db.rollback()
            except Exception:
                pass
            logger.warning("Failed to record operational AssistantRequestRun (%s)", type(exc).__name__)
            return request_id

    async def _execute_wired_turn(
        self,
        *,
        text_input: str,
        conversation: Optional[AssistantConversation],
        bound_patient: Optional[models.Patient],
        server_history: Optional[List[Dict[str, Any]]],
        validated_client_refs: Optional[List[Dict[str, Any]]],
        client_request_id: Optional[str],
        run_client_req_id: str,
        req_fingerprint: str,
        operation: str,
        scribe_mode: bool = False,
        trace_id: Optional[str] = None,
    ) -> AssistantTurnResult:
        """Execute a complete T016-T020 conversation turn with encrypted durable persistence."""
        require_assistant_cipher()
        t0 = time.monotonic()
        trace_id = trace_id or str(uuid.uuid4())
        request_id = str(uuid.uuid4())
        reservation = None
        ai_result: Dict[str, Any] = {}
        final_response_data: Dict[str, Any] = {}
        diag_metrics: Dict[str, Any] = {
            "model_used": None,
            "tokens_in": 0,
            "tokens_out": 0,
            "status": "FAILURE",
            "error_type": None,
        }
        diag_policy_check = True
        settlement_evidence: Optional[QuotaSettlementEvidence] = None
        analysis_phase = "pre_dispatch"
        resolved_patient_id: Optional[int] = bound_patient.id if bound_patient is not None else None
        resolved_patient_name: Optional[str] = bound_patient.name if bound_patient is not None else None
        has_patient_scope = resolved_patient_id is not None
        tool_name: Optional[str] = None

        owner_tenant_id = int(getattr(self.user, "tenant_id", 0) or 0)
        owner_user_id = int(getattr(self.user, "id", 0) or 0)
        conv_id: Optional[str] = conversation.id if conversation is not None else None
        conv_version: Optional[int] = conversation.version if conversation is not None else None
        conv_kind: Optional[str] = conversation.kind if conversation is not None else None
        conv_patient_id: Optional[int] = conversation.patient_id if conversation is not None else None
        bound_patient_id_val: Optional[int] = bound_patient.id if bound_patient is not None else None

        quota_idem_key = f"{operation}:{run_client_req_id}" if client_request_id else None

        def _error_turn(
            *,
            req_id: str,
            request_status: str,
            safe_error: str,
            message: str,
            replayed: bool = False,
            tool: Optional[str] = None,
        ) -> AssistantTurnResult:
            return AssistantTurnResult(
                request_id=req_id,
                client_request_id=run_client_req_id,
                conversation_id=conv_id,
                conversation_version=conv_version,
                request_status=request_status,  # type: ignore[arg-type]
                outcome_type="error",
                replayed=replayed,
                success=False,
                message=message,
                tool=tool,
                error=safe_error,
            )

        try:
            await self._ensure_tenant_and_plan()
            AIValidationLayer.validate_request(text_input)

            # Guard against races with local zero-reservation runs committed concurrently
            if client_request_id and hasattr(self.db, "execute") and not isinstance(self.db, Mock):
                await _bind_postgres_rls_context(
                    self.db, tenant_id=owner_tenant_id, user_id=owner_user_id
                )
                pre_existing_run = (
                    await self.db.execute(
                        select(AssistantRequestRun)
                        .where(
                            AssistantRequestRun.tenant_id == owner_tenant_id,
                            AssistantRequestRun.owner_user_id == owner_user_id,
                            AssistantRequestRun.client_request_id == run_client_req_id,
                        )
                        .execution_options(populate_existing=True)
                    )
                ).scalars().first()
                if pre_existing_run is not None:
                    p_refs = (
                        pre_existing_run.execution_receipt_refs
                        if isinstance(pre_existing_run.execution_receipt_refs, dict)
                        else {}
                    )
                    if (
                        (conv_id is not None and pre_existing_run.conversation_id != conv_id)
                        or (p_refs.get("operation") is not None and p_refs.get("operation") != operation)
                        or (p_refs.get("request_fingerprint") is not None and p_refs.get("request_fingerprint") != req_fingerprint)
                    ):
                        raise HTTPException(
                            status_code=409,
                            detail="Conflicting replay for client_request_id.",
                        )
                    app_svc = AssistantApplicationService(
                        self.db,
                        self.user,
                        tenant_id=owner_tenant_id,
                        system_bind=getattr(self, "system_bind", None),
                    )
                    return await app_svc._reconstruct_turn_from_run(
                        pre_existing_run,
                        conv=None,
                        raw_client_request_id=client_request_id,
                    )

            quota_error = await self._check_commercial_access()
            if quota_error:
                diag_policy_check = False
                final_response_data = {"success": False, "error": quota_error.error, "message": quota_error.message}
                diag_metrics["error_type"] = quota_error.error
                return _error_turn(
                    req_id=request_id,
                    request_status="denied",
                    safe_error=quota_error.error or "plan_restricted",
                    message=quota_error.message or "الخدمة غير متاحة حالياً.",
                )

            surface_block = await evaluate_assistant_surface_access(
                self.db,
                tenant_id=owner_tenant_id,
                require_durable_rollout=True,
                check_emergency=True,
            )
            if surface_block:
                block_code, block_msg = surface_block
                diag_policy_check = False
                final_response_data = {"success": False, "error": block_code, "message": block_msg}
                diag_metrics["error_type"] = block_code
                return _error_turn(
                    req_id=request_id,
                    request_status="denied",
                    safe_error=block_code,
                    message=block_msg,
                )

            # Reserve quota atomically (also guards concurrent duplicate client_request_id)
            try:
                reservation = await self._reserve_quota(
                    operation=operation,
                    payload={"fingerprint": req_fingerprint},
                    idempotency_key=quota_idem_key,
                )
                if getattr(reservation, "is_replay", False):
                    await _bind_postgres_rls_context(
                        self.db,
                        tenant_id=int(self.user.tenant_id),
                        user_id=int(self.user.id),
                    )
                    app_svc = AssistantApplicationService(
                        self.db,
                        self.user,
                        tenant_id=int(self.user.tenant_id),
                        system_bind=getattr(self, "system_bind", None),
                    )
                    existing_run = (
                        await self.db.execute(
                            select(AssistantRequestRun).where(
                                AssistantRequestRun.tenant_id == int(self.user.tenant_id),
                                AssistantRequestRun.owner_user_id == int(self.user.id),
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
                        stored_op = refs.get("operation")
                        stored_fp = refs.get("request_fingerprint")
                        if (stored_op is not None and stored_op != operation) or (
                            stored_fp is not None and stored_fp != req_fingerprint
                        ):
                            raise HTTPException(
                                status_code=409,
                                detail="Conflicting replay for client_request_id.",
                            )
                        return await app_svc._reconstruct_turn_from_run(
                            existing_run,
                            conv=None,
                            raw_client_request_id=client_request_id,
                        )
                    if conv_id:
                        await app_svc._load_active_conversation(
                            conv_id, for_update=False, require_patient_visibility=True
                        )
                    req_status = (
                        "uncertain"
                        if reservation.status == ReservationStatus.UNCERTAIN.value
                        else ("pending" if reservation.status == ReservationStatus.RESERVED.value else "failed")
                    )
                    return _error_turn(
                        req_id=request_id,
                        request_status=req_status,
                        safe_error="request_pending" if req_status in {"pending", "uncertain"} else "request_failed",
                        message="الطلب السابق قيد المعالجة أو نتيجته غير مؤكدة؛ لن يُعاد إرساله تلقائياً.",
                        replayed=True,
                    )
            except AIQuotaExhaustedError:
                final_response_data = {
                    "success": False,
                    "error": "limit_exceeded",
                    "message": "عفواً، استهلكت الحد اليومي للاستخدام الذكي.",
                }
                diag_metrics["error_type"] = "limit_exceeded"
                return _error_turn(
                    req_id=request_id,
                    request_status="failed",
                    safe_error="limit_exceeded",
                    message="عفواً، استهلكت الحد اليومي للاستخدام الذكي.",
                )
            except (IdempotencyConflictError, ScopeMismatchError) as exc:
                raise HTTPException(status_code=409, detail="Conflicting replay for client_request_id.") from exc

            # Authoritative local patient identity resolution (ignores any client last_patient_name)
            from backend.ai.privacy.context_resolver import ContextResolver, PatientResolution

            resolver = ContextResolver(self.db, self.user, self.user.tenant_id)
            resolution = await resolver.resolve_patient(
                text=text_input,
                active_patient_id=resolved_patient_id,
                active_patient_name=resolved_patient_name,
                last_patient_name=None,
            )

            # A patient-bound conversation can never be redirected to a different patient
            if (
                conv_kind == "patient"
                and bound_patient_id_val is not None
                and resolution.status == "resolved"
                and resolution.patient_id is not None
                and resolution.patient_id != bound_patient_id_val
            ):
                diag_policy_check = False
                err_msg = "هذه المحادثة مرتبطة بمريض محدد ولا يمكن تبديل نطاق المريض."
                final_response_data = {"success": False, "error": "patient_scope_mismatch", "message": err_msg}
                diag_metrics["error_type"] = "patient_scope_mismatch"
                await self._settle_reservation(
                    reservation.reservation_id,
                    evidence=QuotaSettlementEvidence(
                        outcome=QuotaSettlementOutcome.PRE_DISPATCH_DENIED,
                        source="patient_scope_mismatch",
                        error_code="patient_scope_mismatch",
                        dispatched=False,
                        proven_not_executed=True,
                    ),
                    error_reason="patient_scope_mismatch",
                )
                return _error_turn(
                    req_id=request_id,
                    request_status="denied",
                    safe_error="patient_scope_mismatch",
                    message=err_msg,
                )

            if resolution.status == "ambiguous" and validated_client_refs:
                ref_pids = [
                    int(r["id"])
                    for r in validated_client_refs
                    if isinstance(r, dict) and r.get("kind") == "patient"
                ]
                if len(ref_pids) == 1:
                    cand_ids = {
                        int(c["id"])
                        for c in (resolution.candidates or [])
                        if isinstance(c, dict) and c.get("id") is not None
                    }
                    if ref_pids[0] in cand_ids:
                        vis_ref = get_visibility_service(self.db, self.user, owner_tenant_id)
                        if await vis_ref.can_view_patient(ref_pids[0]):
                            selected_ref_patient = (
                                await self.db.execute(
                                    select(models.Patient).where(
                                        models.Patient.id == ref_pids[0],
                                        models.Patient.tenant_id == owner_tenant_id,
                                        models.Patient.is_deleted.is_(False),
                                    )
                                )
                            ).scalars().first()
                            if selected_ref_patient is not None:
                                resolution = PatientResolution(
                                    status="resolved",
                                    patient_id=selected_ref_patient.id,
                                    patient_name=selected_ref_patient.name,
                                )

            if resolution.status in {"ambiguous", "unresolved_explicit"}:
                clar_msg = resolution.clarification_message or "يرجى تحديد المريض المطلوب بدقة."
                clar_obj = {"needed": True, "candidates": resolution.candidates or []}
                await self._settle_reservation(
                    reservation.reservation_id,
                    evidence=QuotaSettlementEvidence(
                        outcome=QuotaSettlementOutcome.PRE_DISPATCH_DENIED,
                        source="context_resolution",
                        error_code=f"patient_resolution_{resolution.status}",
                        dispatched=False,
                        proven_not_executed=True,
                    ),
                    error_reason=f"patient_resolution_{resolution.status}",
                )
                final_response_data = {"success": True, "tool": "response", "message": clar_msg}
                diag_metrics["status"] = "SUCCESS"
                try:
                    return await self._persist_durable_turn(
                        conversation=conversation,
                        resolved_patient_id=resolved_patient_id,
                        text_input=text_input,
                        outcome_type="clarification",
                        message_text=AISanitizer.mask_sensitive_data(AISanitizer.sanitize_html(clar_msg)),
                        tool_name="response",
                        params={},
                        tool_result=None,
                        risk_level="SAFE",
                        safe_error=None,
                        suggestions=None,
                        validated_client_refs=validated_client_refs,
                        request_id=request_id,
                        client_request_id=client_request_id,
                        run_client_req_id=run_client_req_id,
                        req_fingerprint=req_fingerprint,
                        operation=operation,
                        has_patient_scope=has_patient_scope,
                        dispatched=False,
                        clarification=clar_obj,
                        extra_safe_data={"clarification_needed": True, "candidates": resolution.candidates or []},
                    )
                except HTTPException as http_exc:
                    if hasattr(self.db, "rollback"):
                        await self.db.rollback()
                    err_code = (
                        "patient_visibility_denied"
                        if http_exc.status_code == 403
                        else (
                            "target_scope_invalid"
                            if http_exc.status_code in (409, 422)
                            else "conversation_deleted"
                        )
                    )
                    await self._record_noncommitted_request_run(
                        request_id=request_id,
                        conversation_id=conv_id,
                        eff_patient_id=conv_patient_id if conv_kind == "patient" else resolved_patient_id,
                        tenant_id=owner_tenant_id,
                        user_id=owner_user_id,
                        run_client_req_id=run_client_req_id,
                        req_fingerprint=req_fingerprint,
                        operation=operation,
                        request_status="denied" if http_exc.status_code == 403 else "failed",
                        safe_error_code=err_code,
                        dispatched=False,
                        tool_name="response",
                        has_patient_scope=has_patient_scope,
                    )
                    diag_metrics["status"] = "FAILURE"
                    diag_metrics["error_type"] = err_code
                    if http_exc.status_code == 403:
                        diag_policy_check = False
                    raise

            if resolution.status in {"denied", "not_found"}:
                diag_policy_check = False
                err_code = "patient_visibility_denied" if resolution.status == "denied" else "patient_not_found"
                err_msg = resolution.clarification_message or "تعذر الوصول إلى المريض المطلوب."
                final_response_data = {"success": False, "error": err_code, "message": err_msg}
                diag_metrics["error_type"] = err_code
                await self._settle_reservation(
                    reservation.reservation_id,
                    evidence=QuotaSettlementEvidence(
                        outcome=QuotaSettlementOutcome.PRE_DISPATCH_DENIED,
                        source="context_resolution",
                        error_code=err_code,
                        dispatched=False,
                        proven_not_executed=True,
                    ),
                    error_reason=f"patient_resolution_{resolution.status}",
                )
                return _error_turn(
                    req_id=request_id,
                    request_status="denied",
                    safe_error=err_code,
                    message=err_msg,
                )

            if resolution.status == "resolved" and resolution.patient_id:
                resolved_patient_id = resolution.patient_id
                resolved_patient_name = resolution.patient_name
                has_patient_scope = True
            elif bound_patient is not None:
                resolution = PatientResolution(
                    status="resolved",
                    patient_id=bound_patient.id,
                    patient_name=bound_patient.name,
                )
            elif validated_client_refs:
                ref_pids = [
                    int(r["id"])
                    for r in validated_client_refs
                    if isinstance(r, dict) and r.get("kind") == "patient"
                ]
                if len(ref_pids) == 1:
                    ref_patient = (
                        await self.db.execute(
                            select(models.Patient).where(
                                models.Patient.id == ref_pids[0],
                                models.Patient.tenant_id == owner_tenant_id,
                                models.Patient.is_deleted.is_(False),
                            )
                        )
                    ).scalars().first()
                    if ref_patient is not None:
                        resolved_patient_id = ref_patient.id
                        resolved_patient_name = ref_patient.name
                        has_patient_scope = True
                        resolution = PatientResolution(
                            status="resolved",
                            patient_id=ref_patient.id,
                            patient_name=ref_patient.name,
                        )
            elif (
                resolved_patient_id is None
                and conv_id
                and _PATIENT_PRONOUN_OR_ANTECEDENT_RE.search(text_input or "")
            ):
                receipt_rows = (
                    await self.db.execute(
                        select(AssistantExecution.target_entity_id)
                        .where(
                            AssistantExecution.tenant_id == owner_tenant_id,
                            AssistantExecution.owner_user_id == owner_user_id,
                            AssistantExecution.conversation_id == conv_id,
                            AssistantExecution.tool_name == "create_patient",
                            AssistantExecution.state == "succeeded",
                            AssistantExecution.target_entity_type == "patient",
                            AssistantExecution.target_entity_id.is_not(None),
                        )
                        .order_by(AssistantExecution.created_at.desc())
                    )
                ).scalars().all()
                distinct_receipt_pids: List[int] = []
                for raw_eid in receipt_rows:
                    try:
                        eid_int = int(raw_eid)
                    except (TypeError, ValueError):
                        continue
                    if eid_int > 0 and eid_int not in distinct_receipt_pids:
                        distinct_receipt_pids.append(eid_int)
                if distinct_receipt_pids:
                    vis_receipt = get_visibility_service(self.db, self.user, owner_tenant_id)
                    visible_receipt_patients: List[models.Patient] = []
                    for r_pid in distinct_receipt_pids:
                        if await vis_receipt.can_view_patient(r_pid):
                            r_patient = (
                                await self.db.execute(
                                    select(models.Patient).where(
                                        models.Patient.id == r_pid,
                                        models.Patient.tenant_id == owner_tenant_id,
                                        models.Patient.is_deleted.is_(False),
                                    )
                                )
                            ).scalars().first()
                            if r_patient is not None:
                                visible_receipt_patients.append(r_patient)
                    if len(distinct_receipt_pids) == 1 and len(visible_receipt_patients) == 1:
                        r_patient = visible_receipt_patients[0]
                        resolved_patient_id = r_patient.id
                        resolved_patient_name = r_patient.name
                        has_patient_scope = True
                        resolution = PatientResolution(
                            status="resolved",
                            patient_id=r_patient.id,
                            patient_name=r_patient.name,
                        )
                    else:
                        clar_msg = (
                            "يرجى تحديد المريض المطلوب بدقة."
                            if len(visible_receipt_patients) != 1
                            else "تعذر تأكيد صلاحية الوصول إلى المريض المسجل مسبقاً؛ يرجى تحديد المريض المطلوب بدقة."
                        )
                        cands = [
                            {"id": p.id, "name": p.name, "phone": p.phone}
                            for p in visible_receipt_patients
                        ]
                        clar_obj = {"needed": True, "candidates": cands}
                        await self._settle_reservation(
                            reservation.reservation_id,
                            evidence=QuotaSettlementEvidence(
                                outcome=QuotaSettlementOutcome.PRE_DISPATCH_DENIED,
                                source="context_resolution",
                                error_code="patient_resolution_ambiguous",
                                dispatched=False,
                                proven_not_executed=True,
                            ),
                            error_reason="patient_antecedent_clarification",
                        )
                        diag_metrics["status"] = "SUCCESS"
                        return await self._persist_durable_turn(
                            conversation=conversation,
                            resolved_patient_id=None,
                            text_input=text_input,
                            outcome_type="clarification",
                            message_text=clar_msg,
                            tool_name="response",
                            params={},
                            tool_result=None,
                            risk_level="SAFE",
                            safe_error=None,
                            suggestions=None,
                            validated_client_refs=validated_client_refs,
                            request_id=request_id,
                            client_request_id=client_request_id,
                            run_client_req_id=run_client_req_id,
                            req_fingerprint=req_fingerprint,
                            operation=operation,
                            has_patient_scope=False,
                            dispatched=False,
                            clarification=clar_obj,
                            extra_safe_data={"clarification_needed": True, "candidates": cands},
                        )

            # Release DB transaction before external provider network I/O
            if hasattr(self.db, "commit"):
                try:
                    await self.db.commit()
                except Exception:
                    if hasattr(self.db, "rollback"):
                        await self.db.rollback()

            process_kwargs: Dict[str, Any] = {
                "user_input": text_input,
                "history": server_history,
                "last_entity": resolved_patient_name,
                "tenant_id": self.user.tenant_id,
                "user_id": self.user.id,
                "scribe_mode": scribe_mode,
                "authoritative_patient": resolution,
            }
            try:
                proc_sig = inspect.signature(self.agent.process)
                for opt_k, opt_v in (
                    ("ai_reservation_id", getattr(reservation, "reservation_id", None)),
                    ("client_request_id", run_client_req_id),
                    ("conversation_id", conversation.id if conversation is not None else None),
                    ("app_bind", self.db),
                    ("system_bind", getattr(self, "system_bind", None)),
                ):
                    if opt_k in proc_sig.parameters and opt_v is not None:
                        process_kwargs[opt_k] = opt_v
            except (TypeError, ValueError):
                pass

            analysis_phase = "provider_call"
            ai_result = await self.agent.process(**process_kwargs)
            analysis_phase = "post_analysis"

            dispatched_flag = ai_result.get("_provider_dispatched")
            failed_flag = ai_result.get("_provider_failed") is True
            confirmed_failure_flag = ai_result.get("_provider_confirmed_failure") is True
            output_invalid_flag = ai_result.get("_output_invalid") is True
            provider_outcome_val = ai_result.get("provider_outcome")
            proven_not_exec_flag = ai_result.get("_proven_not_executed") is True
            status_code_val = ai_result.get("status_code")

            # Compute honest diagnostics before stripping internal keys
            temp_resp_for_diag = {
                "success": "error" not in ai_result,
                "error": ai_result.get("error"),
            }
            diag_metrics = self._extract_diag_metrics(
                ai_result,
                dispatched_flag=dispatched_flag,
                failed_flag=failed_flag,
                confirmed_failure_flag=confirmed_failure_flag,
                output_invalid_flag=output_invalid_flag,
                provider_outcome_val=provider_outcome_val,
                response_data=temp_resp_for_diag,
            )

            for internal_key in (
                "_provider_dispatched",
                "_provider_failed",
                "_provider_confirmed_failure",
                "_output_invalid",
                "_proven_not_executed",
                "_model_used",
                "_usage_present",
                "_provider_attempts",
                "_provider_retries",
                "provider_outcome",
                "status_code",
            ):
                ai_result.pop(internal_key, None)

            if dispatched_flag is False:
                settlement_evidence = QuotaSettlementEvidence(
                    outcome=QuotaSettlementOutcome.PRE_DISPATCH_DENIED,
                    source="agent_pre_dispatch",
                    provider_outcome=provider_outcome_val or ProviderOutcome.NOT_DISPATCHED.value,
                    error_code=ai_result.get("error"),
                    dispatched=False,
                    proven_not_executed=proven_not_exec_flag or True,
                )
            elif confirmed_failure_flag or output_invalid_flag:
                settlement_evidence = QuotaSettlementEvidence(
                    outcome=QuotaSettlementOutcome.CONFIRMED_FAILURE_NO_RESULT,
                    source="output_validation" if output_invalid_flag else "provider_gateway",
                    provider_outcome=provider_outcome_val
                    or (
                        ProviderOutcome.SUCCEEDED.value
                        if output_invalid_flag
                        else ProviderOutcome.CONFIRMED_FAILURE.value
                    ),
                    error_code=ai_result.get("error"),
                    status_code=status_code_val,
                    dispatched=True,
                )
            elif failed_flag:
                settlement_evidence = QuotaSettlementEvidence(
                    outcome=QuotaSettlementOutcome.DISPATCH_UNCERTAIN,
                    source="provider_gateway",
                    provider_outcome=provider_outcome_val or ProviderOutcome.MAYBE_DISPATCHED.value,
                    error_code=ai_result.get("error"),
                    status_code=status_code_val,
                    dispatched=True,
                )
            else:
                settlement_evidence = QuotaSettlementEvidence(
                    outcome=QuotaSettlementOutcome.ANALYSIS_SUCCEEDED,
                    source="agent_process",
                    provider_outcome=provider_outcome_val or ProviderOutcome.SUCCEEDED.value,
                    dispatched=True,
                )

            if "error" in ai_result:
                tool_name = ai_result.get("tool")
                safe_err = AIQuotaService._safe_code(ai_result.get("error"), default="request_failed")
                err_msg = ai_result.get("message", "حدث خطأ في النظام الذكي.")
                if safe_err in _POLICY_DENIAL_ERROR_CODES:
                    diag_policy_check = False
                final_response_data = {"success": False, "error": safe_err, "message": err_msg}
                diag_metrics["error_type"] = safe_err
                await self._settle_reservation(
                    reservation.reservation_id,
                    evidence=settlement_evidence,
                    reconciliation_notes=self._chat_receipt(
                        final_response_data,
                        patient_id=resolved_patient_id,
                        has_patient_scope=has_patient_scope,
                    ),
                )
                req_status = (
                    "capacity_blocked"
                    if safe_err == "provider_capacity_unavailable"
                    else (
                        "uncertain"
                        if settlement_evidence.outcome == QuotaSettlementOutcome.DISPATCH_UNCERTAIN
                        else ("denied" if safe_err in _POLICY_DENIAL_ERROR_CODES else "failed")
                    )
                )
                rec_id = await self._record_noncommitted_request_run(
                    request_id=request_id,
                    conversation_id=conv_id,
                    eff_patient_id=conv_patient_id if conv_kind == "patient" else resolved_patient_id,
                    tenant_id=owner_tenant_id,
                    user_id=owner_user_id,
                    run_client_req_id=run_client_req_id,
                    req_fingerprint=req_fingerprint,
                    operation=operation,
                    request_status=req_status,
                    safe_error_code=safe_err,
                    dispatched=bool(settlement_evidence.dispatched),
                    tool_name=tool_name,
                    has_patient_scope=has_patient_scope,
                )
                return _error_turn(
                    req_id=rec_id,
                    request_status=req_status,
                    safe_error=safe_err,
                    message=err_msg,
                    tool=tool_name,
                )

            tool_name = ai_result.get("tool") or "response"
            suggestions = ai_result.get("suggestions") if isinstance(ai_result.get("suggestions"), list) else None

            if tool_name in {"greeting", "response"}:
                raw_msg = str(ai_result.get("message") or "")
                clean_msg = AISanitizer.mask_sensitive_data(AISanitizer.sanitize_html(raw_msg))
                extra_safe = None
                if tool_name == "response" and ai_result.get("_scribe_blocked") is True:
                    extra_safe = {
                        "action": "draft_created",
                        "status": "unsaved_draft",
                        "saved": False,
                        "approved": False,
                        "scribe_blocked": True,
                        "original_tool": ai_result.get("_original_tool"),
                        "draft_note": ai_result.get("_draft_note"),
                    }
                final_response_data = {
                    "success": True,
                    "message": clean_msg,
                    "tool": tool_name,
                    "risk_level": "SAFE",
                    **({"data": extra_safe} if extra_safe else {}),
                }
                diag_metrics["status"] = "SUCCESS"
                await self._settle_reservation(
                    reservation.reservation_id,
                    evidence=settlement_evidence,
                    reconciliation_notes=self._chat_receipt(
                        final_response_data,
                        patient_id=resolved_patient_id,
                        has_patient_scope=has_patient_scope,
                    ),
                    raise_on_error=True,
                )
                try:
                    return await self._persist_durable_turn(
                        conversation=conversation,
                        resolved_patient_id=resolved_patient_id,
                        text_input=text_input,
                        outcome_type="answer",
                        message_text=clean_msg,
                        tool_name=tool_name,
                        params={},
                        tool_result=None,
                        risk_level="SAFE",
                        safe_error=None,
                        suggestions=suggestions,
                        validated_client_refs=validated_client_refs,
                        request_id=request_id,
                        client_request_id=client_request_id,
                        run_client_req_id=run_client_req_id,
                        req_fingerprint=req_fingerprint,
                        operation=operation,
                        has_patient_scope=has_patient_scope,
                        dispatched=True,
                        extra_safe_data=extra_safe,
                    )
                except HTTPException as http_exc:
                    if hasattr(self.db, "rollback"):
                        await self.db.rollback()
                    err_code = (
                        "patient_visibility_denied"
                        if http_exc.status_code == 403
                        else (
                            "target_scope_invalid"
                            if http_exc.status_code in (409, 422)
                            else "conversation_deleted"
                        )
                    )
                    await self._record_noncommitted_request_run(
                        request_id=request_id,
                        conversation_id=conv_id,
                        eff_patient_id=conv_patient_id if conv_kind == "patient" else resolved_patient_id,
                        tenant_id=owner_tenant_id,
                        user_id=owner_user_id,
                        run_client_req_id=run_client_req_id,
                        req_fingerprint=req_fingerprint,
                        operation=operation,
                        request_status="denied" if http_exc.status_code == 403 else "failed",
                        safe_error_code=err_code,
                        dispatched=True,
                        tool_name=tool_name,
                        has_patient_scope=has_patient_scope,
                    )
                    diag_metrics["status"] = "FAILURE"
                    diag_metrics["error_type"] = err_code
                    if http_exc.status_code == 403:
                        diag_policy_check = False
                    raise
                except Exception as persist_exc:
                    if hasattr(self.db, "rollback"):
                        await self.db.rollback()
                    logger.error("Failed to persist conversation turn (%s)", type(persist_exc).__name__)
                    rec_id = await self._record_noncommitted_request_run(
                        request_id=request_id,
                        conversation_id=conv_id,
                        eff_patient_id=conv_patient_id if conv_kind == "patient" else resolved_patient_id,
                        tenant_id=owner_tenant_id,
                        user_id=owner_user_id,
                        run_client_req_id=run_client_req_id,
                        req_fingerprint=req_fingerprint,
                        operation=operation,
                        request_status="failed",
                        safe_error_code="persistence_failed",
                        dispatched=True,
                        tool_name=tool_name,
                        has_patient_scope=has_patient_scope,
                    )
                    diag_metrics["status"] = "FAILURE"
                    diag_metrics["error_type"] = "persistence_failed"
                    return _error_turn(
                        req_id=rec_id,
                        request_status="failed",
                        safe_error="persistence_failed",
                        message="اكتمل التحليل لكن تعذر حفظ النتيجة؛ لن يُعاد إرسال الطلب تلقائياً.",
                        tool=tool_name,
                    )

            # Tool call path: validate canonical definition, arguments, RBAC, capability, rollout & patient scope
            params = ai_result.get("parameters")
            if params is None:
                params = {}
            scope_err, validated_pid = await validate_authoritative_tool_scope(
                self.db,
                current_user=self.user,
                tenant_id=int(self.user.tenant_id),
                executor=self.executor,
                tool_name=tool_name,
                params=params,
                bound_patient_id=resolved_patient_id,
            )
            if scope_err is not None:
                err_code = AIQuotaService._safe_code(scope_err.get("error"), default="tool_validation_failed")
                err_msg = scope_err.get("message", "تعذر التحقق من صلاحية أو معاملات الأداة المطلوبة.")
                if err_code in _POLICY_DENIAL_ERROR_CODES:
                    diag_policy_check = False
                final_response_data = {
                    "success": False,
                    "error": err_code,
                    "message": err_msg,
                    "tool": tool_name,
                }
                diag_metrics["status"] = "FAILURE"
                diag_metrics["error_type"] = err_code
                invalid_model_output = err_code in {"unknown_tool", "invalid_tool_arguments"}
                settle_ev = (
                    QuotaSettlementEvidence(
                        outcome=QuotaSettlementOutcome.CONFIRMED_FAILURE_NO_RESULT,
                        source="output_validation",
                        provider_outcome=ProviderOutcome.SUCCEEDED.value,
                        error_code=err_code,
                        dispatched=True,
                    )
                    if invalid_model_output and dispatched_flag is not False
                    else settlement_evidence
                )
                await self._settle_reservation(
                    reservation.reservation_id,
                    evidence=settle_ev,
                    reconciliation_notes=self._chat_receipt(
                        final_response_data,
                        patient_id=resolved_patient_id,
                        has_patient_scope=has_patient_scope,
                    ),
                )
                req_status = "denied" if err_code in _POLICY_DENIAL_ERROR_CODES else "failed"
                rec_id = await self._record_noncommitted_request_run(
                    request_id=request_id,
                    conversation_id=conv_id,
                    eff_patient_id=conv_patient_id if conv_kind == "patient" else resolved_patient_id,
                    tenant_id=owner_tenant_id,
                    user_id=owner_user_id,
                    run_client_req_id=run_client_req_id,
                    req_fingerprint=req_fingerprint,
                    operation=operation,
                    request_status=req_status,
                    safe_error_code=err_code,
                    dispatched=bool(settlement_evidence.dispatched),
                    tool_name=tool_name,
                    has_patient_scope=has_patient_scope,
                )
                return _error_turn(
                    req_id=rec_id,
                    request_status=req_status,
                    safe_error=err_code,
                    message=err_msg,
                    tool=tool_name,
                )

            if validated_pid is not None:
                resolved_patient_id = validated_pid
                has_patient_scope = True

            # Write tools: NEVER execute; create an encrypted AssistantActionDraft (saved=False, approved=False)
            if self._is_write_tool(tool_name):
                if (
                    tool_name in ("create_appointment", "smart_book_appointment")
                    and resolved_patient_id is None
                    and not str(params.get("patient_name") or "").strip()
                    and conv_id
                ):
                    await _bind_postgres_rls_context(
                        self.db, tenant_id=owner_tenant_id, user_id=owner_user_id
                    )
                    receipt_rows = (
                        await self.db.execute(
                            select(AssistantExecution.target_entity_id)
                            .where(
                                AssistantExecution.tenant_id == owner_tenant_id,
                                AssistantExecution.owner_user_id == owner_user_id,
                                AssistantExecution.conversation_id == conv_id,
                                AssistantExecution.tool_name == "create_patient",
                                AssistantExecution.state == "succeeded",
                                AssistantExecution.target_entity_type == "patient",
                                AssistantExecution.target_entity_id.is_not(None),
                            )
                            .order_by(AssistantExecution.created_at.desc())
                        )
                    ).scalars().all()
                    distinct_receipt_pids = []
                    for raw_eid in receipt_rows:
                        try:
                            eid_int = int(raw_eid)
                        except (TypeError, ValueError):
                            continue
                        if eid_int > 0 and eid_int not in distinct_receipt_pids:
                            distinct_receipt_pids.append(eid_int)
                    if distinct_receipt_pids:
                        vis_receipt = get_visibility_service(self.db, self.user, owner_tenant_id)
                        visible_receipt_patients = []
                        for r_pid in distinct_receipt_pids:
                            if await vis_receipt.can_view_patient(r_pid):
                                r_patient = (
                                    await self.db.execute(
                                        select(models.Patient).where(
                                            models.Patient.id == r_pid,
                                            models.Patient.tenant_id == owner_tenant_id,
                                            models.Patient.is_deleted.is_(False),
                                        )
                                    )
                                ).scalars().first()
                                if r_patient is not None:
                                    visible_receipt_patients.append(r_patient)
                        if len(distinct_receipt_pids) == 1 and len(visible_receipt_patients) == 1:
                            r_patient = visible_receipt_patients[0]
                            resolved_patient_id = r_patient.id
                            resolved_patient_name = r_patient.name
                            has_patient_scope = True
                        else:
                            clar_msg = "يرجى تحديد المريض المطلوب بدقة."
                            cands = [
                                {"id": p.id, "name": p.name, "phone": p.phone}
                                for p in visible_receipt_patients
                            ]
                            clar_obj = {"needed": True, "candidates": cands}
                            await self._settle_reservation(
                                reservation.reservation_id,
                                evidence=settlement_evidence,
                                reconciliation_notes=self._chat_receipt(
                                    {"success": True, "tool": "response", "message": clar_msg},
                                    patient_id=None,
                                    has_patient_scope=False,
                                ),
                            )
                            diag_metrics["status"] = "SUCCESS"
                            return await self._persist_durable_turn(
                                conversation=conversation,
                                resolved_patient_id=None,
                                text_input=text_input,
                                outcome_type="clarification",
                                message_text=clar_msg,
                                tool_name="response",
                                params={},
                                tool_result=None,
                                risk_level="SAFE",
                                safe_error=None,
                                suggestions=None,
                                validated_client_refs=validated_client_refs,
                                request_id=request_id,
                                client_request_id=client_request_id,
                                run_client_req_id=run_client_req_id,
                                req_fingerprint=req_fingerprint,
                                operation=operation,
                                has_patient_scope=False,
                                dispatched=True,
                                clarification=clar_obj,
                                extra_safe_data={"clarification_needed": True, "candidates": cands},
                            )

                if tool_name == "create_payment":
                    params, prep_err, prep_msg = self._prepare_create_payment_draft_params(
                        source_text=text_input,
                        params=params,
                        bound_patient_id=resolved_patient_id,
                        bound_patient_name=resolved_patient_name,
                    )
                    if prep_err is not None:
                        await self._settle_reservation(
                            reservation.reservation_id,
                            evidence=QuotaSettlementEvidence(
                                outcome=QuotaSettlementOutcome.CONFIRMED_FAILURE_NO_RESULT,
                                source="output_validation",
                                provider_outcome=ProviderOutcome.SUCCEEDED.value,
                                error_code=prep_err,
                                dispatched=True,
                            ),
                            error_reason=prep_err,
                        )
                        rec_id = await self._record_noncommitted_request_run(
                            request_id=request_id,
                            conversation_id=conv_id,
                            eff_patient_id=conv_patient_id if conv_kind == "patient" else resolved_patient_id,
                            tenant_id=owner_tenant_id,
                            user_id=owner_user_id,
                            run_client_req_id=run_client_req_id,
                            req_fingerprint=req_fingerprint,
                            operation=operation,
                            request_status="failed",
                            safe_error_code=prep_err,
                            dispatched=True,
                            tool_name=tool_name,
                            has_patient_scope=has_patient_scope,
                        )
                        diag_metrics["status"] = "FAILURE"
                        diag_metrics["error_type"] = prep_err
                        return _error_turn(
                            req_id=rec_id,
                            request_status="failed",
                            safe_error=prep_err,
                            message=prep_msg or "تم رفض مسودة الدفع.",
                            tool=tool_name,
                        )

                if (
                    tool_name
                    in (
                        "create_appointment",
                        "smart_book_appointment",
                        "record_medical_note",
                        "create_payment",
                        "add_treatment_voice",
                        "add_treatment",
                        "update_tooth_status",
                    )
                    and resolved_patient_id is None
                    and isinstance(params.get("patient_name"), str)
                    and params["patient_name"].strip()
                ):
                    await _bind_postgres_rls_context(
                        self.db, tenant_id=owner_tenant_id, user_id=owner_user_id
                    )
                    vis_ambig = get_visibility_service(self.db, self.user, owner_tenant_id)
                    vis_q = await vis_ambig.get_visible_patient_query()
                    norm_target = normalize_patient_name_for_search(params["patient_name"].strip())
                    pat_target = escaped_like_pattern(norm_target)
                    cand_rows = (
                        await self.db.execute(
                            vis_q.where(
                                or_(
                                    models.Patient.name_search_normalized.ilike(pat_target, escape="\\"),
                                    (
                                        models.Patient.name_search_normalized.is_(None)
                                        & models.Patient.name.ilike(f"%{params['patient_name'].strip()}%")
                                    ),
                                )
                            ).limit(5)
                        )
                    ).scalars().all()
                    if len(cand_rows) > 1:
                        clar_msg = "تم العثور على أكثر من مريض بنفس الاسم؛ يرجى اختيار المريض المطلوب بدقة."
                        cands = [
                            {"id": p.id, "name": p.name, "phone": p.phone}
                            for p in cand_rows
                        ]
                        clar_obj = {"needed": True, "candidates": cands}
                        await self._settle_reservation(
                            reservation.reservation_id,
                            evidence=settlement_evidence,
                            reconciliation_notes=self._chat_receipt(
                                {"success": True, "tool": "response", "message": clar_msg},
                                patient_id=None,
                                has_patient_scope=False,
                            ),
                        )
                        diag_metrics["status"] = "SUCCESS"
                        return await self._persist_durable_turn(
                            conversation=conversation,
                            resolved_patient_id=None,
                            text_input=text_input,
                            outcome_type="clarification",
                            message_text=clar_msg,
                            tool_name="response",
                            params={},
                            tool_result=None,
                            risk_level="SAFE",
                            safe_error=None,
                            suggestions=None,
                            validated_client_refs=validated_client_refs,
                            request_id=request_id,
                            client_request_id=client_request_id,
                            run_client_req_id=run_client_req_id,
                            req_fingerprint=req_fingerprint,
                            operation=operation,
                            has_patient_scope=False,
                            dispatched=True,
                            clarification=clar_obj,
                            extra_safe_data={"clarification_needed": True, "candidates": cands},
                        )

                t027_intake_warnings: List[str] = []
                t027_companion_payment_spec: Optional[Dict[str, Any]] = None
                t027_deferred_payment_amount: Optional[str] = None
                if tool_name == "record_medical_note":
                    cs_ref_ids = [
                        int(r["id"])
                        for r in (validated_client_refs or [])
                        if isinstance(r, dict) and r.get("kind") == "care_session"
                    ]
                    if len(cs_ref_ids) > 1:
                        await self._settle_reservation(
                            reservation.reservation_id,
                            evidence=QuotaSettlementEvidence(
                                outcome=QuotaSettlementOutcome.CONFIRMED_FAILURE_NO_RESULT,
                                source="output_validation",
                                provider_outcome=ProviderOutcome.SUCCEEDED.value,
                                error_code="target_scope_invalid",
                                dispatched=True,
                            ),
                            error_reason="ambiguous_care_session_refs",
                        )
                        rec_id = await self._record_noncommitted_request_run(
                            request_id=request_id,
                            conversation_id=conv_id,
                            eff_patient_id=conv_patient_id if conv_kind == "patient" else resolved_patient_id,
                            tenant_id=owner_tenant_id,
                            user_id=owner_user_id,
                            run_client_req_id=run_client_req_id,
                            req_fingerprint=req_fingerprint,
                            operation=operation,
                            request_status="failed",
                            safe_error_code="target_scope_invalid",
                            dispatched=True,
                            tool_name=tool_name,
                            has_patient_scope=has_patient_scope,
                        )
                        diag_metrics["status"] = "FAILURE"
                        diag_metrics["error_type"] = "target_scope_invalid"
                        return _error_turn(
                            req_id=rec_id,
                            request_status="failed",
                            safe_error="target_scope_invalid",
                            message="تمت الإشارة إلى أكثر من جلسة علاج؛ يرجى تحديد جلسة واحدة فقط.",
                            tool=tool_name,
                        )

                    bound_cs_id = cs_ref_ids[0] if len(cs_ref_ids) == 1 else None
                    params, prep_err, prep_msg = self._prepare_record_medical_note_draft_params(
                        source_text=text_input,
                        params=params,
                        bound_patient_id=resolved_patient_id,
                        bound_care_session_id=bound_cs_id,
                    )
                    if prep_err is not None:
                        await self._settle_reservation(
                            reservation.reservation_id,
                            evidence=QuotaSettlementEvidence(
                                outcome=QuotaSettlementOutcome.CONFIRMED_FAILURE_NO_RESULT,
                                source="output_validation",
                                provider_outcome=ProviderOutcome.SUCCEEDED.value,
                                error_code=prep_err,
                                dispatched=True,
                            ),
                            error_reason=prep_err,
                        )
                        rec_id = await self._record_noncommitted_request_run(
                            request_id=request_id,
                            conversation_id=conv_id,
                            eff_patient_id=conv_patient_id if conv_kind == "patient" else resolved_patient_id,
                            tenant_id=owner_tenant_id,
                            user_id=owner_user_id,
                            run_client_req_id=run_client_req_id,
                            req_fingerprint=req_fingerprint,
                            operation=operation,
                            request_status="failed",
                            safe_error_code=prep_err,
                            dispatched=True,
                            tool_name=tool_name,
                            has_patient_scope=has_patient_scope,
                        )
                        diag_metrics["status"] = "FAILURE"
                        diag_metrics["error_type"] = prep_err
                        return _error_turn(
                            req_id=rec_id,
                            request_status="failed",
                            safe_error=prep_err,
                            message=prep_msg or "تم رفض مسودة الملاحظة.",
                            tool=tool_name,
                        )
                elif tool_name in ("add_treatment_voice", "add_treatment", "update_tooth_status"):
                    (
                        params,
                        prep_err,
                        prep_msg,
                        t027_companion_payment_spec,
                        t027_deferred_payment_amount,
                        t027_intake_warnings,
                    ) = await self._prepare_t027_clinical_turn_draft(
                        tool_name=tool_name,
                        source_text=text_input,
                        params=params,
                        bound_patient_id=resolved_patient_id,
                        bound_patient_name=resolved_patient_name,
                    )
                    if prep_err is not None:
                        await self._settle_reservation(
                            reservation.reservation_id,
                            evidence=QuotaSettlementEvidence(
                                outcome=QuotaSettlementOutcome.CONFIRMED_FAILURE_NO_RESULT,
                                source="output_validation",
                                provider_outcome=ProviderOutcome.SUCCEEDED.value,
                                error_code=prep_err,
                                dispatched=True,
                            ),
                            error_reason=prep_err,
                        )
                        rec_id = await self._record_noncommitted_request_run(
                            request_id=request_id,
                            conversation_id=conv_id,
                            eff_patient_id=conv_patient_id if conv_kind == "patient" else resolved_patient_id,
                            tenant_id=owner_tenant_id,
                            user_id=owner_user_id,
                            run_client_req_id=run_client_req_id,
                            req_fingerprint=req_fingerprint,
                            operation=operation,
                            request_status="failed",
                            safe_error_code=prep_err,
                            dispatched=True,
                            tool_name=tool_name,
                            has_patient_scope=has_patient_scope,
                        )
                        diag_metrics["status"] = "FAILURE"
                        diag_metrics["error_type"] = prep_err
                        return _error_turn(
                            req_id=rec_id,
                            request_status="failed",
                            safe_error=prep_err,
                            message=prep_msg
                            or (
                                "تم رفض مسودة تحديث حالة السن."
                                if tool_name == "update_tooth_status"
                                else "تم رفض مسودة العلاج."
                            ),
                            tool=tool_name,
                        )
                elif tool_name in ("learn_clinic_info", "forget_info"):
                    params, prep_err, prep_msg = await self._prepare_t028_knowledge_turn_draft(
                        tool_name=tool_name,
                        source_text=text_input,
                        params=params,
                        conv_kind=conv_kind,
                        bound_patient_id=resolved_patient_id,
                        validated_client_refs=validated_client_refs,
                    )
                    if prep_err is not None:
                        is_perm_err = prep_err in {"knowledge_ownership_denied"}
                        await self._settle_reservation(
                            reservation.reservation_id,
                            evidence=QuotaSettlementEvidence(
                                outcome=(
                                    QuotaSettlementOutcome.PRE_DISPATCH_DENIED
                                    if is_perm_err
                                    else QuotaSettlementOutcome.CONFIRMED_FAILURE_NO_RESULT
                                ),
                                source="output_validation",
                                provider_outcome=ProviderOutcome.SUCCEEDED.value,
                                error_code=prep_err,
                                dispatched=True,
                            ),
                            error_reason=prep_err,
                        )
                        rec_id = await self._record_noncommitted_request_run(
                            request_id=request_id,
                            conversation_id=conv_id,
                            eff_patient_id=conv_patient_id if conv_kind == "patient" else resolved_patient_id,
                            tenant_id=owner_tenant_id,
                            user_id=owner_user_id,
                            run_client_req_id=run_client_req_id,
                            req_fingerprint=req_fingerprint,
                            operation=operation,
                            request_status="denied" if is_perm_err else "failed",
                            safe_error_code=prep_err,
                            dispatched=True,
                            tool_name=tool_name,
                            has_patient_scope=has_patient_scope,
                        )
                        diag_metrics["status"] = "FAILURE"
                        diag_metrics["error_type"] = prep_err
                        if is_perm_err:
                            diag_policy_check = False
                        return _error_turn(
                            req_id=rec_id,
                            request_status="denied" if is_perm_err else "failed",
                            safe_error=prep_err,
                            message=prep_msg or "تم رفض مسودة معرفة العيادة.",
                            tool=tool_name,
                        )

                raw_draft_msg = (
                    ai_result.get("message")
                    or f"⚠️ تم إعداد مسودة إجراء ({tool_name}) وتحتاج إلى مراجعتك وتأكيدك قبل الحفظ."
                )
                if t027_companion_payment_spec is not None:
                    raw_draft_msg = (
                        f"⚠️ تم إعداد مسودة العلاج ({tool_name}) ومسودة دفعة منفصلة بقيمة "
                        f"{t027_companion_payment_spec['params']['amount']} EGP؛ كل إجراء يحتاج تأكيداً مستقلاً ولا يتم تسجيل أي دفعة تلقائياً عند تأكيد العلاج."
                    )
                elif t027_deferred_payment_amount is not None:
                    raw_draft_msg = (
                        f"⚠️ تم إعداد مسودة العلاج ({tool_name}) فقط. المبلغ المدفوع المطلوب "
                        f"({t027_deferred_payment_amount} EGP) يتطلب مراجعة وتأكيداً مالياً منفصلاً بصلاحية دفع مخصصة (PAYMENT_CREATE)، ولن يتم تسجيل أي دفعة تلقائياً."
                    )
                draft_msg = AISanitizer.mask_sensitive_data(
                    AISanitizer.sanitize_html(raw_draft_msg)
                )
                preview_stub = self._build_action_preview_dict(tool_name=tool_name, params=params)
                if t027_intake_warnings:
                    preview_stub["warnings"] = list(t027_intake_warnings)
                if t027_deferred_payment_amount is not None:
                    preview_stub["deferred_payment_amount"] = t027_deferred_payment_amount
                final_response_data = {
                    "success": True,
                    "tool": "response",
                    "message": draft_msg,
                    "data": preview_stub,
                    "risk_level": "CONFIRMATION_REQUIRED",
                }
                diag_metrics["status"] = "SUCCESS"
                await self._settle_reservation(
                    reservation.reservation_id,
                    evidence=settlement_evidence,
                    reconciliation_notes=self._chat_receipt(
                        final_response_data,
                        patient_id=resolved_patient_id,
                        action_state="pending_confirmation",
                        has_patient_scope=has_patient_scope,
                    ),
                    raise_on_error=True,
                )
                wired_write_draft_spec: Dict[str, Any] = {
                    "tool_name": tool_name,
                    "params": params,
                    "patient_id": resolved_patient_id,
                    "patient_name": resolved_patient_name,
                }
                if t027_intake_warnings:
                    wired_write_draft_spec["intake_warnings"] = t027_intake_warnings
                if t027_companion_payment_spec is not None:
                    wired_write_draft_spec["companion_draft_specs"] = [t027_companion_payment_spec]
                if t027_deferred_payment_amount is not None:
                    wired_write_draft_spec["deferred_payment_amount"] = t027_deferred_payment_amount
                try:
                    return await self._persist_durable_turn(
                        conversation=conversation,
                        resolved_patient_id=resolved_patient_id,
                        text_input=text_input,
                        outcome_type="action_draft",
                        message_text=draft_msg,
                        tool_name="response",
                        params=params,
                        tool_result=None,
                        risk_level="CONFIRMATION_REQUIRED",
                        safe_error=None,
                        suggestions=suggestions,
                        validated_client_refs=validated_client_refs,
                        request_id=request_id,
                        client_request_id=client_request_id,
                        run_client_req_id=run_client_req_id,
                        req_fingerprint=req_fingerprint,
                        operation=operation,
                        has_patient_scope=has_patient_scope,
                        dispatched=True,
                        write_draft_spec=wired_write_draft_spec,
                    )
                except HTTPException as http_exc:
                    if hasattr(self.db, "rollback"):
                        await self.db.rollback()
                    err_code = (
                        "patient_visibility_denied"
                        if http_exc.status_code == 403
                        else (
                            "target_scope_invalid"
                            if http_exc.status_code in (409, 422)
                            else "conversation_deleted"
                        )
                    )
                    await self._record_noncommitted_request_run(
                        request_id=request_id,
                        conversation_id=conv_id,
                        eff_patient_id=conv_patient_id if conv_kind == "patient" else resolved_patient_id,
                        tenant_id=owner_tenant_id,
                        user_id=owner_user_id,
                        run_client_req_id=run_client_req_id,
                        req_fingerprint=req_fingerprint,
                        operation=operation,
                        request_status="denied" if http_exc.status_code == 403 else "failed",
                        safe_error_code=err_code,
                        dispatched=True,
                        tool_name=tool_name,
                        has_patient_scope=has_patient_scope,
                    )
                    diag_metrics["status"] = "FAILURE"
                    diag_metrics["error_type"] = err_code
                    if http_exc.status_code == 403:
                        diag_policy_check = False
                    raise
                except Exception as persist_exc:
                    if hasattr(self.db, "rollback"):
                        await self.db.rollback()
                    logger.error("Failed to persist action draft turn (%s)", type(persist_exc).__name__)
                    rec_id = await self._record_noncommitted_request_run(
                        request_id=request_id,
                        conversation_id=conv_id,
                        eff_patient_id=conv_patient_id if conv_kind == "patient" else resolved_patient_id,
                        tenant_id=owner_tenant_id,
                        user_id=owner_user_id,
                        run_client_req_id=run_client_req_id,
                        req_fingerprint=req_fingerprint,
                        operation=operation,
                        request_status="failed",
                        safe_error_code="persistence_failed",
                        dispatched=True,
                        tool_name=tool_name,
                        has_patient_scope=has_patient_scope,
                    )
                    diag_metrics["status"] = "FAILURE"
                    diag_metrics["error_type"] = "persistence_failed"
                    return _error_turn(
                        req_id=rec_id,
                        request_status="failed",
                        safe_error="persistence_failed",
                        message="اكتمل التحليل لكن تعذر حفظ المسودة؛ لن يُعاد إرسال الطلب تلقائياً.",
                        tool=tool_name,
                    )

            # Read-only validated tool: commit analysis consumption BEFORE executing read lookup
            analysis_phase = "post_analysis_settlement"
            await self._settle_reservation(
                reservation.reservation_id,
                evidence=settlement_evidence,
                reconciliation_notes=AIQuotaService.build_chat_receipt(
                    "pending",
                    tool=tool_name,
                    action_state="executing",
                    patient_id=resolved_patient_id,
                    tenant_id=getattr(self.user, "tenant_id", None),
                    has_patient_scope=has_patient_scope,
                ),
                raise_on_error=True,
            )
            analysis_phase = "post_analysis_execution"
            tool_result = await self.executor.execute(
                tool_name,
                params,
                parent_reservation_id=reservation.reservation_id,
            )
            if resolved_patient_id is None and isinstance(tool_result, dict):
                p_obj = tool_result.get("patient")
                if isinstance(p_obj, dict) and isinstance(p_obj.get("id"), int):
                    resolved_patient_id = p_obj["id"]
                    has_patient_scope = True

            if not tool_result.get("success"):
                err_code = AIQuotaService._safe_code(tool_result.get("error_code"), default="execution_error")
                if err_code in _POLICY_DENIAL_ERROR_CODES:
                    diag_policy_check = False
                err_msg = tool_result.get("message", "فشل تنفيذ الاستعلام")
                final_response_data = {
                    "success": False,
                    "error": err_code,
                    "message": err_msg,
                    "tool": tool_name,
                }
                diag_metrics["status"] = "FAILURE"
                diag_metrics["error_type"] = err_code
                await self._settle_reservation(
                    reservation.reservation_id,
                    evidence=settlement_evidence,
                    reconciliation_notes=self._chat_receipt(
                        final_response_data,
                        patient_id=resolved_patient_id,
                        action_state="executed_failed",
                        has_patient_scope=has_patient_scope,
                    ),
                )
                req_status = "denied" if err_code in _POLICY_DENIAL_ERROR_CODES else "failed"
                rec_id = await self._record_noncommitted_request_run(
                    request_id=request_id,
                    conversation_id=conv_id,
                    eff_patient_id=conv_patient_id if conv_kind == "patient" else resolved_patient_id,
                    tenant_id=owner_tenant_id,
                    user_id=owner_user_id,
                    run_client_req_id=run_client_req_id,
                    req_fingerprint=req_fingerprint,
                    operation=operation,
                    request_status=req_status,
                    safe_error_code=err_code,
                    dispatched=bool(settlement_evidence.dispatched),
                    tool_name=tool_name,
                    has_patient_scope=has_patient_scope,
                )
                return _error_turn(
                    req_id=rec_id,
                    request_status=req_status,
                    safe_error=err_code,
                    message=err_msg,
                    tool=tool_name,
                )

            answer_msg = AISanitizer.mask_sensitive_data(
                AISanitizer.sanitize_html(
                    str(tool_result.get("message") or ai_result.get("message") or "تم استرجاع البيانات.")
                )
            )
            risk_level = get_tool_risk(tool_name)
            final_response_data = {
                "success": True,
                "message": answer_msg,
                "tool": tool_name,
                "risk_level": risk_level,
            }
            diag_metrics["status"] = "SUCCESS"
            await self._settle_reservation(
                reservation.reservation_id,
                evidence=settlement_evidence,
                reconciliation_notes=self._chat_receipt(
                    final_response_data,
                    patient_id=resolved_patient_id,
                    action_state="executed_succeeded",
                    has_patient_scope=has_patient_scope,
                ),
            )
            try:
                return await self._persist_durable_turn(
                    conversation=conversation,
                    resolved_patient_id=resolved_patient_id,
                    text_input=text_input,
                    outcome_type="answer",
                    message_text=answer_msg,
                    tool_name=tool_name,
                    params=params,
                    tool_result=tool_result,
                    risk_level=risk_level,
                    safe_error=None,
                    suggestions=tool_result.get("suggestions") or suggestions,
                    validated_client_refs=validated_client_refs,
                    request_id=request_id,
                    client_request_id=client_request_id,
                    run_client_req_id=run_client_req_id,
                    req_fingerprint=req_fingerprint,
                    operation=operation,
                    has_patient_scope=has_patient_scope,
                    dispatched=bool(settlement_evidence.dispatched),
                    provider_excluded=dispatched_flag is False,
                )
            except HTTPException as http_exc:
                if hasattr(self.db, "rollback"):
                    await self.db.rollback()
                err_code = (
                    "patient_visibility_denied" if http_exc.status_code == 403 else "conversation_deleted"
                )
                await self._record_noncommitted_request_run(
                    request_id=request_id,
                    conversation_id=conv_id,
                    eff_patient_id=conv_patient_id if conv_kind == "patient" else resolved_patient_id,
                    tenant_id=owner_tenant_id,
                    user_id=owner_user_id,
                    run_client_req_id=run_client_req_id,
                    req_fingerprint=req_fingerprint,
                    operation=operation,
                    request_status="denied" if http_exc.status_code == 403 else "failed",
                    safe_error_code=err_code,
                    dispatched=bool(settlement_evidence.dispatched),
                    tool_name=tool_name,
                    has_patient_scope=has_patient_scope,
                )
                diag_metrics["status"] = "FAILURE"
                diag_metrics["error_type"] = err_code
                if http_exc.status_code == 403:
                    diag_policy_check = False
                raise
            except Exception as persist_exc:
                if hasattr(self.db, "rollback"):
                    await self.db.rollback()
                logger.error("Failed to persist read tool turn (%s)", type(persist_exc).__name__)
                rec_id = await self._record_noncommitted_request_run(
                    request_id=request_id,
                    conversation_id=conv_id,
                    eff_patient_id=conv_patient_id if conv_kind == "patient" else resolved_patient_id,
                    tenant_id=owner_tenant_id,
                    user_id=owner_user_id,
                    run_client_req_id=run_client_req_id,
                    req_fingerprint=req_fingerprint,
                    operation=operation,
                    request_status="failed",
                    safe_error_code="persistence_failed",
                    dispatched=bool(settlement_evidence.dispatched),
                    tool_name=tool_name,
                    has_patient_scope=has_patient_scope,
                )
                diag_metrics["status"] = "FAILURE"
                diag_metrics["error_type"] = "persistence_failed"
                return _error_turn(
                    req_id=rec_id,
                    request_status="failed",
                    safe_error="persistence_failed",
                    message="اكتمل الاستعلام لكن تعذر حفظ النتيجة؛ لن يُعاد إرسال الطلب تلقائياً.",
                    tool=tool_name,
                )

        except HTTPException as http_exc:
            if not diag_metrics.get("error_type"):
                diag_metrics["status"] = "FAILURE"
                diag_metrics["error_type"] = (
                    "patient_visibility_denied"
                    if http_exc.status_code == 403
                    else ("conversation_not_found" if http_exc.status_code == 404 else "http_error")
                )
            if http_exc.status_code == 403:
                diag_policy_check = False
            raise
        except AIException as e:
            safe_err = (
                e.code
                if isinstance(e.code, str) and re.fullmatch(r"[a-z0-9_]{1,50}", e.code)
                else AIQuotaService._safe_code(e.code, default="ai_exception")
            )
            logger.warning("AI Service Exception (%s)", safe_err)
            final_response_data = {"success": False, "error": safe_err, "message": e.message}
            diag_metrics["error_type"] = safe_err
            if reservation:
                if settlement_evidence is not None and settlement_evidence.outcome == QuotaSettlementOutcome.ANALYSIS_SUCCEEDED:
                    await self._settle_reservation(
                        reservation.reservation_id,
                        evidence=settlement_evidence,
                        error_reason=safe_err,
                    )
                elif settlement_evidence is not None:
                    await self._settle_reservation(
                        reservation.reservation_id,
                        evidence=settlement_evidence,
                        error_reason=safe_err,
                    )
                elif analysis_phase == "pre_dispatch":
                    await self._settle_reservation(
                        reservation.reservation_id,
                        evidence=QuotaSettlementEvidence(
                            outcome=QuotaSettlementOutcome.PRE_DISPATCH_DENIED,
                            source="pre_dispatch_ai_exception",
                            error_code=safe_err,
                            dispatched=False,
                            proven_not_executed=True,
                        ),
                        error_reason=safe_err,
                    )
                else:
                    diag_metrics["status"] = "UNCERTAIN"
                    await self._settle_reservation(
                        reservation.reservation_id,
                        evidence=QuotaSettlementEvidence(
                            outcome=QuotaSettlementOutcome.DISPATCH_UNCERTAIN,
                            source="ai_exception",
                            error_code=safe_err,
                        ),
                        error_reason=safe_err,
                    )
            return _error_turn(
                req_id=request_id,
                request_status="uncertain" if diag_metrics["status"] == "UNCERTAIN" else "failed",
                safe_error=safe_err,
                message=e.message,
                tool=tool_name,
            )
        except Exception as e:
            logger.error("AI Service Critical Error (%s)", type(e).__name__)
            safe_err = "internal_server_error"
            final_response_data = {
                "success": False,
                "error": safe_err,
                "message": "تعذر إكمال الطلب الذكي بسبب خطأ داخلي. يرجى المحاولة لاحقاً.",
            }
            diag_metrics["error_type"] = safe_err
            if reservation:
                if settlement_evidence is not None and settlement_evidence.outcome == QuotaSettlementOutcome.ANALYSIS_SUCCEEDED:
                    await self._settle_reservation(
                        reservation.reservation_id,
                        evidence=settlement_evidence,
                        error_reason=safe_err,
                    )
                elif analysis_phase == "pre_dispatch":
                    await self._settle_reservation(
                        reservation.reservation_id,
                        evidence=QuotaSettlementEvidence(
                            outcome=QuotaSettlementOutcome.PRE_DISPATCH_DENIED,
                            source="pre_dispatch_exception",
                            error_code=safe_err,
                            dispatched=False,
                            proven_not_executed=True,
                        ),
                        error_reason=safe_err,
                    )
                else:
                    diag_metrics["status"] = "UNCERTAIN"
                    await self._settle_reservation(
                        reservation.reservation_id,
                        evidence=QuotaSettlementEvidence(
                            outcome=QuotaSettlementOutcome.DISPATCH_UNCERTAIN,
                            source="unexpected_exception",
                            error_code=safe_err,
                        ),
                        error_reason=safe_err,
                    )
            return _error_turn(
                req_id=request_id,
                request_status="uncertain" if diag_metrics["status"] == "UNCERTAIN" else "failed",
                safe_error=safe_err,
                message="تعذر إكمال الطلب الذكي بسبب خطأ داخلي. يرجى المحاولة لاحقاً.",
                tool=tool_name,
            )
        finally:
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            await self._log_safe_diagnostic(
                trace_id=trace_id,
                intent=tool_name or "chat",
                tool=tool_name,
                model_used=diag_metrics["model_used"],
                execution_time_ms=elapsed_ms,
                tokens_in=diag_metrics["tokens_in"],
                tokens_out=diag_metrics["tokens_out"],
                status=diag_metrics["status"],
                error_type=diag_metrics["error_type"],
                policy_check=diag_policy_check,
                scribe_mode=scribe_mode,
            )

    async def process_query(
        self,
        text: str,
        context: Optional[List[Dict]] = None,
        last_patient_name: Optional[str] = None,
        trace_id: Optional[str] = None,
        scribe_mode: bool = False,
        idempotency_key: Optional[str] = None,
        conversation_id: Optional[str] = None,
        source_refs: Optional[List[Any]] = None,
        confirmed: Optional[bool] = None,
    ) -> AIQueryResponse:
        """Process user query through AI pipeline with structured error handling."""
        start_time = datetime.now()
        trace_id = trace_id or str(uuid.uuid4())

        # Client confirmed=true and last_patient_name can NEVER authorize context or confirm writes.
        _ = confirmed
        _ = last_patient_name

        # 1. Explicit conversation_id: route strictly through AssistantApplicationService
        if conversation_id:
            require_assistant_cipher()
            parsed_refs: Optional[List[AssistantSourceRef]] = None
            if source_refs:
                parsed_refs = []
                for item in source_refs:
                    if isinstance(item, AssistantSourceRef):
                        parsed_refs.append(item)
                    elif isinstance(item, dict) and "kind" in item and "id" in item:
                        parsed_refs.append(
                            AssistantSourceRef(kind=item["kind"], id=item["id"])
                        )
            app_svc = AssistantApplicationService(
                self.db,
                self.user,
                tenant_id=getattr(self.user, "tenant_id", None),
                system_bind=getattr(self, "system_bind", None),
            )
            turn = await app_svc.send_conversation_message(
                conversation_id,
                ConversationSendRequest(
                    text=text,
                    source_refs=parsed_refs,
                    client_request_id=idempotency_key,
                    scribe_mode=scribe_mode,
                ),
                trace_id=trace_id,
            )
            elapsed = (datetime.now() - start_time).total_seconds()
            return turn_result_to_ai_query_response(turn, latency=elapsed)

        # If ENCRYPTION_KEY is configured on a non-testing env (or explicitly set), fail closed on invalid key
        if is_encryption_key_present() or os.getenv("ENVIRONMENT", "testing") != "testing":
            require_assistant_cipher()

        sanitized_context = self._sanitize_client_context(context)

        ai_result = {}
        final_response_data = {}
        diag_metrics: Dict[str, Any] = {
            "model_used": None,
            "tokens_in": 0,
            "tokens_out": 0,
            "status": "FAILURE",
            "error_type": None,
        }
        diag_policy_check = True
        tool_name = None
        reservation = None
        settlement_evidence: Optional[QuotaSettlementEvidence] = None
        analysis_phase = "pre_dispatch"
        committed_pre_execution = False
        resolved_patient_id: Optional[int] = None
        has_patient_scope = False

        try:
            await self._ensure_tenant_and_plan()
            AIValidationLayer.validate_request(text)

            emergency_block = await evaluate_assistant_emergency_block(
                self.db,
                getattr(self.user, "tenant_id", None) if self.user else None,
            )
            if emergency_block:
                block_code, block_msg = emergency_block
                diag_policy_check = False
                final_response_data = {"success": False, "error": block_code, "message": block_msg}
                diag_metrics["error_type"] = block_code
                return AIQueryResponse(
                    success=False,
                    error=block_code,
                    message=block_msg,
                )

            # 1. Zero-provider textual confirmation/cancellation path (NEVER runs domain writers)
            detect_sig = inspect.signature(self._detect_confirmation)
            if "idempotency_key" in detect_sig.parameters:
                confirmation_response = await self._detect_confirmation(
                    text, sanitized_context, idempotency_key=idempotency_key
                )
            else:
                confirmation_response = await self._detect_confirmation(text, sanitized_context)
            if confirmation_response:
                final_response_data = confirmation_response.model_dump()
                diag_metrics["status"] = "SUCCESS" if confirmation_response.success else "FAILURE"
                diag_metrics["error_type"] = confirmation_response.error if not confirmation_response.success else None
                return confirmation_response

            # 2. Zero-provider skip-LLM intent path on raw text BEFORE scrubbing
            intent_response = await self._handle_local_patient_registration_query(
                text,
                idempotency_key=idempotency_key,
                scribe_mode=scribe_mode,
            )
            if intent_response:
                final_response_data = intent_response.model_dump()
                diag_metrics["status"] = "SUCCESS" if intent_response.success else "FAILURE"
                diag_metrics["error_type"] = intent_response.error if not intent_response.success else None
                if intent_response.error in _POLICY_DENIAL_ERROR_CODES:
                    diag_policy_check = False
                return intent_response

            # 3. Provider admission: check commercial availability & lifecycle state
            quota_error = await self._check_subscription_quota()
            if quota_error:
                diag_policy_check = False
                final_response_data = quota_error.model_dump()
                diag_metrics["error_type"] = quota_error.error
                return quota_error

            # Project a separate privacy-filtered outbound context while keeping
            # the canonical pre-filter sanitized_context as the quota idempotency input.
            outbound_context = await self._filter_registration_client_context(sanitized_context)

            # 4. PR-07 atomic quota reservation (bind payload without trusting client last_patient_name)
            try:
                reservation = await self._reserve_quota(
                    operation="ai_chat",
                    payload={"text": text, "context": sanitized_context},
                    idempotency_key=idempotency_key,
                )
                if getattr(reservation, "is_replay", False):
                    can_query_db = hasattr(self.db, "execute") and not isinstance(self.db, Mock)
                    if can_query_db and idempotency_key and is_encryption_key_present() and getattr(self.user, "tenant_id", None):
                        await _bind_postgres_rls_context(
                            self.db,
                            tenant_id=int(self.user.tenant_id),
                            user_id=int(self.user.id),
                        )
                        req_run_id = normalize_run_client_request_id(
                            idempotency_key, operation="ai_chat"
                        )
                        existing_run = (
                            await self.db.execute(
                                select(AssistantRequestRun).where(
                                    AssistantRequestRun.tenant_id == int(self.user.tenant_id),
                                    AssistantRequestRun.owner_user_id == int(self.user.id),
                                    AssistantRequestRun.client_request_id == req_run_id,
                                )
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
                            expected_fp = compute_turn_fingerprint(
                                tenant_id=int(self.user.tenant_id),
                                user_id=int(self.user.id),
                                conversation_id=None,
                                operation="ai_chat",
                                text_value=text,
                                scribe_mode=scribe_mode,
                                source_refs=None,
                            )
                            if (stored_op is not None and stored_op != "ai_chat") or (
                                stored_fp is not None and stored_fp != expected_fp
                            ):
                                raise HTTPException(
                                    status_code=409,
                                    detail="Conflicting replay for idempotency_key.",
                                )
                            app_svc = AssistantApplicationService(
                                self.db,
                                self.user,
                                tenant_id=int(self.user.tenant_id),
                                system_bind=getattr(self, "system_bind", None),
                            )
                            turn = await app_svc._reconstruct_turn_from_run(
                                existing_run,
                                conv=None,
                                raw_client_request_id=idempotency_key,
                            )
                            resp = turn_result_to_ai_query_response(turn)
                            final_response_data = resp.model_dump()
                            diag_metrics["status"] = "SUCCESS" if resp.success else "FAILURE"
                            diag_metrics["error_type"] = resp.error if not resp.success else None
                            return resp
                    replay_resp = await self._replay_chat_response(reservation)
                    final_response_data = replay_resp.model_dump()
                    diag_metrics["status"] = "SUCCESS" if replay_resp.success else "FAILURE"
                    diag_metrics["error_type"] = replay_resp.error if not replay_resp.success else None
                    return replay_resp
            except AIQuotaExhaustedError:
                final_response_data = {
                    "success": False,
                    "error": "limit_exceeded",
                    "message": "عفواً، استهلكت الحد اليومي للاستخدام الذكي.",
                }
                diag_metrics["error_type"] = "limit_exceeded"
                return AIQueryResponse(**final_response_data)
            except (IdempotencyConflictError, ScopeMismatchError) as exc:
                final_response_data = {
                    "success": False,
                    "error": "idempotency_conflict",
                    "message": str(exc),
                }
                diag_metrics["error_type"] = "idempotency_conflict"
                return AIQueryResponse(**final_response_data)

            # Revalidate session state against canonical visibility & active status (never client last_patient_name)
            if (
                self.user.tenant_id
                and hasattr(self.db, "execute")
                and not isinstance(self.db, Mock)
            ):
                vis_service = get_visibility_service(self.db, self.user, self.user.tenant_id)
                session = state_manager.get_session(self.user.tenant_id, self.user.id)
                if session.active_patient_id:
                    active_pat_exists = (
                        await self.db.execute(
                            select(models.Patient.id).where(
                                models.Patient.id == session.active_patient_id,
                                models.Patient.tenant_id == self.user.tenant_id,
                                models.Patient.is_deleted.is_(False),
                            )
                        )
                    ).scalar_one_or_none()
                    if active_pat_exists is None or not await vis_service.can_view_patient(
                        session.active_patient_id
                    ):
                        state_manager.update_session(
                            self.user.tenant_id,
                            self.user.id,
                            {
                                "active_patient_id": None,
                                "active_patient_name": None,
                                "pending_confirmation": None,
                            },
                        )
                elif session.active_patient_name and getattr(self.user, "role", None) == "doctor":
                    if not await self._has_visible_patient_matching_name(
                        vis_service, session.active_patient_name
                    ):
                        state_manager.update_session(
                            self.user.tenant_id,
                            self.user.id,
                            {
                                "active_patient_id": None,
                                "active_patient_name": None,
                                "pending_confirmation": None,
                            },
                        )

            # Local identity resolution (ID / single visible match / ambiguity clarification)
            compat_validated_refs: Optional[List[dict[str, Any]]] = None
            if (
                source_refs
                and self.user.tenant_id
                and hasattr(self.db, "execute")
                and not isinstance(self.db, Mock)
            ):
                from backend.services.assistant_conversations_service import (
                    _validate_and_canonicalize_source_refs,
                )

                parsed_compat_refs: List[AssistantSourceRef] = []
                for item in source_refs:
                    if isinstance(item, AssistantSourceRef):
                        parsed_compat_refs.append(item)
                    elif isinstance(item, dict) and "kind" in item and "id" in item:
                        parsed_compat_refs.append(
                            AssistantSourceRef(kind=item["kind"], id=item["id"])
                        )
                if parsed_compat_refs:
                    try:
                        compat_validated_refs = await _validate_and_canonicalize_source_refs(
                            self.db,
                            current_user=self.user,
                            tenant_id=int(self.user.tenant_id),
                            source_refs=parsed_compat_refs,
                        )
                    except HTTPException as ref_exc:
                        if reservation:
                            await self._settle_reservation(
                                reservation.reservation_id,
                                evidence=QuotaSettlementEvidence(
                                    outcome=QuotaSettlementOutcome.PRE_DISPATCH_DENIED,
                                    source="context_resolution",
                                    error_code="target_scope_invalid",
                                    dispatched=False,
                                    proven_not_executed=True,
                                ),
                                error_reason="source_ref_invalid",
                            )
                        raise ref_exc

            authoritative_resolution = None
            resolved_server_patient_name: Optional[str] = None
            if (
                self.user.tenant_id
                and hasattr(self.db, "execute")
                and not isinstance(self.db, Mock)
            ):
                from backend.ai.privacy.context_resolver import ContextResolver

                session = state_manager.get_session(self.user.tenant_id, self.user.id)
                resolver = ContextResolver(self.db, self.user, self.user.tenant_id)
                resolution = await resolver.resolve_patient(
                    text=text,
                    active_patient_id=session.active_patient_id,
                    active_patient_name=session.active_patient_name,
                    last_patient_name=None,
                )
                authoritative_resolution = resolution
                if resolution.status in {"ambiguous", "unresolved_explicit"}:
                    if reservation:
                        await self._settle_reservation(
                            reservation.reservation_id,
                            evidence=QuotaSettlementEvidence(
                                outcome=QuotaSettlementOutcome.PRE_DISPATCH_DENIED,
                                source="context_resolution",
                                error_code=f"patient_resolution_{resolution.status}",
                                dispatched=False,
                                proven_not_executed=True,
                            ),
                            error_reason=f"patient_resolution_{resolution.status}",
                        )
                    final_response_data = {
                        "success": True,
                        "tool": "response",
                        "message": resolution.clarification_message,
                        "data": {"clarification_needed": True, "candidates": resolution.candidates},
                        "risk_level": "SAFE",
                    }
                    diag_metrics["status"] = "SUCCESS"
                    return AIQueryResponse(**final_response_data)
                if resolution.status in {"denied", "not_found"}:
                    diag_policy_check = False
                    err_code = (
                        "patient_visibility_denied"
                        if resolution.status == "denied"
                        else "patient_not_found"
                    )
                    err_msg = (
                        resolution.clarification_message
                        or "تعذر الوصول إلى المريض المطلوب."
                    )
                    denied_payload = {
                        "success": False,
                        "error": err_code,
                        "message": err_msg,
                    }
                    if reservation:
                        await self._settle_reservation(
                            reservation.reservation_id,
                            evidence=QuotaSettlementEvidence(
                                outcome=QuotaSettlementOutcome.PRE_DISPATCH_DENIED,
                                source="context_resolution",
                                error_code=err_code,
                                dispatched=False,
                                proven_not_executed=True,
                            ),
                            error_reason=f"patient_resolution_{resolution.status}",
                            reconciliation_notes=self._chat_receipt(denied_payload),
                        )
                    final_response_data = denied_payload
                    diag_metrics["error_type"] = err_code
                    return AIQueryResponse(**denied_payload)
                if resolution.status == "resolved" and resolution.patient_id:
                    resolved_server_patient_name = resolution.patient_name
                    state_manager.update_session(
                        self.user.tenant_id,
                        self.user.id,
                        {
                            "active_patient_id": resolution.patient_id,
                            "active_patient_name": resolution.patient_name,
                        },
                    )

            # Release database connection back to the pool before slow external model call
            if hasattr(self.db, "commit"):
                try:
                    await self.db.commit()
                except Exception:
                    if hasattr(self.db, "rollback"):
                        await self.db.rollback()

            process_kwargs: Dict[str, Any] = {
                "user_input": text,
                "history": outbound_context,
                "last_entity": resolved_server_patient_name,
                "tenant_id": self.user.tenant_id,
                "user_id": self.user.id,
                "scribe_mode": scribe_mode,
                "authoritative_patient": authoritative_resolution,
            }
            try:
                proc_sig = inspect.signature(self.agent.process)
                for opt_k, opt_v in (
                    ("ai_reservation_id", getattr(reservation, "reservation_id", None)),
                    ("client_request_id", idempotency_key or trace_id),
                    ("app_bind", self.db),
                    ("system_bind", getattr(self, "system_bind", None)),
                ):
                    if opt_k in proc_sig.parameters and opt_v is not None:
                        process_kwargs[opt_k] = opt_v
            except (TypeError, ValueError):
                pass
            analysis_phase = "provider_call"
            ai_result = await self.agent.process(**process_kwargs)
            analysis_phase = "post_analysis"

            resolved_patient_id = (
                getattr(authoritative_resolution, "patient_id", None)
                if authoritative_resolution is not None
                and getattr(authoritative_resolution, "status", None) == "resolved"
                else None
            )
            if resolved_patient_id is None and compat_validated_refs:
                compat_pat_refs = [
                    int(r["id"])
                    for r in compat_validated_refs
                    if isinstance(r, dict) and r.get("kind") == "patient"
                ]
                if len(compat_pat_refs) == 1:
                    resolved_patient_id = compat_pat_refs[0]
                else:
                    compat_cs_ids = [
                        int(r["id"])
                        for r in compat_validated_refs
                        if isinstance(r, dict) and r.get("kind") == "care_session"
                    ]
                    if len(compat_cs_ids) == 1:
                        cs_pid = (
                            await self.db.execute(
                                select(models.CareSession.patient_id).where(
                                    models.CareSession.id == compat_cs_ids[0],
                                    models.CareSession.tenant_id == int(self.user.tenant_id),
                                )
                            )
                        ).scalar_one_or_none()
                        if cs_pid is not None:
                            resolved_patient_id = int(cs_pid)
            has_patient_scope = resolved_patient_id is not None
            dispatched_flag = ai_result.get("_provider_dispatched")
            failed_flag = ai_result.get("_provider_failed") is True
            confirmed_failure_flag = ai_result.get("_provider_confirmed_failure") is True
            output_invalid_flag = ai_result.get("_output_invalid") is True
            provider_outcome_val = ai_result.get("provider_outcome")
            proven_not_exec_flag = ai_result.get("_proven_not_executed") is True
            status_code_val = ai_result.get("status_code")

            diag_metrics = self._extract_diag_metrics(
                ai_result,
                dispatched_flag=dispatched_flag,
                failed_flag=failed_flag,
                confirmed_failure_flag=confirmed_failure_flag,
                output_invalid_flag=output_invalid_flag,
                provider_outcome_val=provider_outcome_val,
                response_data={"success": "error" not in ai_result, "error": ai_result.get("error")},
            )

            for internal_key in (
                "_provider_dispatched",
                "_provider_failed",
                "_provider_confirmed_failure",
                "_output_invalid",
                "_proven_not_executed",
                "_model_used",
                "_usage_present",
                "_provider_attempts",
                "_provider_retries",
                "provider_outcome",
                "status_code",
            ):
                ai_result.pop(internal_key, None)

            if dispatched_flag is False:
                settlement_evidence = QuotaSettlementEvidence(
                    outcome=QuotaSettlementOutcome.PRE_DISPATCH_DENIED,
                    source="agent_pre_dispatch",
                    provider_outcome=provider_outcome_val or ProviderOutcome.NOT_DISPATCHED.value,
                    error_code=ai_result.get("error"),
                    dispatched=False,
                    proven_not_executed=proven_not_exec_flag or True,
                )
            elif confirmed_failure_flag or output_invalid_flag:
                settlement_evidence = QuotaSettlementEvidence(
                    outcome=QuotaSettlementOutcome.CONFIRMED_FAILURE_NO_RESULT,
                    source="output_validation" if output_invalid_flag else "provider_gateway",
                    provider_outcome=provider_outcome_val
                    or (
                        ProviderOutcome.SUCCEEDED.value
                        if output_invalid_flag
                        else ProviderOutcome.CONFIRMED_FAILURE.value
                    ),
                    error_code=ai_result.get("error"),
                    status_code=status_code_val,
                    dispatched=True,
                )
            elif failed_flag:
                settlement_evidence = QuotaSettlementEvidence(
                    outcome=QuotaSettlementOutcome.DISPATCH_UNCERTAIN,
                    source="provider_gateway",
                    provider_outcome=provider_outcome_val or ProviderOutcome.MAYBE_DISPATCHED.value,
                    error_code=ai_result.get("error"),
                    status_code=status_code_val,
                    dispatched=True,
                )
            else:
                settlement_evidence = QuotaSettlementEvidence(
                    outcome=QuotaSettlementOutcome.ANALYSIS_SUCCEEDED,
                    source="agent_process",
                    provider_outcome=provider_outcome_val or ProviderOutcome.SUCCEEDED.value,
                    dispatched=True,
                )

            if "error" in ai_result:
                tool_name = ai_result.get("tool", "unknown")
                final_response_data = {
                    "success": False,
                    "error": ai_result.get("error"),
                    "message": ai_result.get("message", "حدث خطأ في النظام الذكي."),
                }
                if reservation:
                    await self._settle_reservation(
                        reservation.reservation_id,
                        evidence=settlement_evidence,
                        reconciliation_notes=self._chat_receipt(
                            final_response_data,
                            patient_id=resolved_patient_id,
                        ),
                    )
            else:
                tool_name = ai_result.get("tool")
                if tool_name:
                    if tool_name in ["greeting", "response"]:
                        final_response_data = {
                            "success": True,
                            "message": ai_result.get("message"),
                            "tool": tool_name,
                            "risk_level": "SAFE",
                            "suggestions": ai_result.get("suggestions"),
                        }
                        # Propagate server-enforced scribe draft state without accepting unverified model write claims
                        if (
                            tool_name == "response"
                            and ai_result.get("_scribe_blocked") is True
                        ):
                            final_response_data["data"] = {
                                "action": "draft_created",
                                "status": "unsaved_draft",
                                "saved": False,
                                "approved": False,
                                "scribe_blocked": True,
                                "original_tool": ai_result.get("_original_tool"),
                                "draft_note": ai_result.get("_draft_note"),
                            }
                        if reservation:
                            await self._settle_reservation(
                                reservation.reservation_id,
                                evidence=settlement_evidence,
                                reconciliation_notes=self._chat_receipt(
                                    final_response_data,
                                    patient_id=resolved_patient_id,
                                    has_patient_scope=has_patient_scope,
                                ),
                                raise_on_error=True,
                            )
                        can_query_db = hasattr(self.db, "execute") and not isinstance(self.db, Mock)
                        if can_query_db and is_encryption_key_present() and getattr(self.user, "tenant_id", None):
                            req_run_id = normalize_run_client_request_id(
                                idempotency_key, operation="ai_chat"
                            )
                            req_fp = compute_turn_fingerprint(
                                tenant_id=int(self.user.tenant_id),
                                user_id=int(self.user.id),
                                conversation_id=None,
                                operation="ai_chat",
                                text_value=text,
                                scribe_mode=scribe_mode,
                                source_refs=None,
                            )
                            turn = await self._persist_durable_turn(
                                conversation=None,
                                resolved_patient_id=resolved_patient_id,
                                text_input=text,
                                outcome_type="answer",
                                message_text=AISanitizer.mask_sensitive_data(
                                    AISanitizer.sanitize_html(str(final_response_data.get("message") or ""))
                                ),
                                tool_name=tool_name,
                                params={},
                                tool_result=None,
                                risk_level="SAFE",
                                safe_error=None,
                                suggestions=ai_result.get("suggestions"),
                                validated_client_refs=None,
                                request_id=str(uuid.uuid4()),
                                client_request_id=idempotency_key,
                                run_client_req_id=req_run_id,
                                req_fingerprint=req_fp,
                                operation="ai_chat",
                                has_patient_scope=has_patient_scope,
                                dispatched=True,
                                extra_safe_data=final_response_data.get("data"),
                            )
                            return turn_result_to_ai_query_response(turn)
                    else:
                        params = ai_result.get("parameters", {})
                        if (
                            not tool_name
                            or tool_registry.is_unavailable_tool(tool_name)
                            or tool_name not in APPROVED_CATALOG_TOOL_NAMES
                            or tool_registry.get_definition(tool_name) is None
                        ):
                            final_response_data = {
                                "success": False,
                                "error": "unknown_tool",
                                "message": f"الأداة '{tool_name}' غير معروفة أو غير مصرح بها",
                                "tool": tool_name,
                            }
                            if reservation:
                                invalid_ev = QuotaSettlementEvidence(
                                    outcome=QuotaSettlementOutcome.CONFIRMED_FAILURE_NO_RESULT,
                                    source="output_validation",
                                    provider_outcome=ProviderOutcome.SUCCEEDED.value,
                                    error_code="unknown_tool",
                                    dispatched=True,
                                )
                                settlement_evidence = invalid_ev
                                await self._settle_reservation(
                                    reservation.reservation_id,
                                    evidence=invalid_ev,
                                    reconciliation_notes=self._chat_receipt(
                                        final_response_data,
                                        patient_id=resolved_patient_id,
                                        has_patient_scope=has_patient_scope,
                                    ),
                                )
                            return AIQueryResponse(**final_response_data)

                        if self._is_write_tool(tool_name):
                            if not self.tenant:
                                diag_policy_check = False
                                if reservation:
                                    await self._settle_reservation(
                                        reservation.reservation_id,
                                        evidence=QuotaSettlementEvidence(
                                            outcome=QuotaSettlementOutcome.PRE_DISPATCH_DENIED,
                                            source="tenant_required",
                                            error_code="tenant_required",
                                            dispatched=False,
                                            proven_not_executed=True,
                                        ),
                                        error_reason="tenant_required",
                                    )
                                final_response_data = {
                                    "success": False,
                                    "error": "tenant_required",
                                    "message": "عفواً، لا يمكن تنفيذ هذا الإجراء بدون عيادة مرتبطة.",
                                }
                                diag_metrics["status"] = "FAILURE"
                                diag_metrics["error_type"] = "tenant_required"
                                return AIQueryResponse(**final_response_data)

                            can_query_db = hasattr(self.db, "execute") and not isinstance(self.db, Mock)
                            if can_query_db and getattr(self.user, "tenant_id", None):
                                scope_err, validated_pid = await validate_authoritative_tool_scope(
                                    self.db,
                                    current_user=self.user,
                                    tenant_id=int(self.user.tenant_id),
                                    executor=self.executor,
                                    tool_name=tool_name,
                                    params=params,
                                    bound_patient_id=resolved_patient_id,
                                )
                                if scope_err is not None:
                                    err_code = AIQuotaService._safe_code(scope_err.get("error"), default="tool_validation_failed")
                                    if err_code in _POLICY_DENIAL_ERROR_CODES:
                                        diag_policy_check = False
                                    final_response_data = {
                                        "success": False,
                                        "error": err_code,
                                        "message": scope_err.get("message", "تعذر التحقق من صلاحية أو معاملات الأداة المطلوبة."),
                                        "tool": tool_name,
                                    }
                                    diag_metrics["status"] = "FAILURE"
                                    diag_metrics["error_type"] = err_code
                                    if reservation:
                                        settle_ev = (
                                            QuotaSettlementEvidence(
                                                outcome=QuotaSettlementOutcome.CONFIRMED_FAILURE_NO_RESULT,
                                                source="output_validation",
                                                provider_outcome=ProviderOutcome.SUCCEEDED.value,
                                                error_code=err_code,
                                                dispatched=True,
                                            )
                                            if err_code in {"unknown_tool", "invalid_tool_arguments"}
                                            else settlement_evidence
                                        )
                                        await self._settle_reservation(
                                            reservation.reservation_id,
                                            evidence=settle_ev,
                                            reconciliation_notes=self._chat_receipt(
                                                final_response_data,
                                                patient_id=resolved_patient_id,
                                                has_patient_scope=has_patient_scope,
                                            ),
                                        )
                                    return AIQueryResponse(**final_response_data)
                                if validated_pid is not None:
                                    resolved_patient_id = validated_pid
                                    has_patient_scope = True

                                compat_t027_warnings: List[str] = []
                                compat_t027_companion: Optional[Dict[str, Any]] = None
                                compat_t027_deferred: Optional[str] = None
                                if tool_name == "create_payment":
                                    compat_bound_pname: Optional[str] = None
                                    if (
                                        resolved_patient_id is not None
                                        and self.user.tenant_id
                                        and hasattr(self.db, "execute")
                                        and not isinstance(self.db, Mock)
                                    ):
                                        compat_bound_pname = (
                                            await self.db.execute(
                                                select(models.Patient.name).where(
                                                    models.Patient.id == int(resolved_patient_id),
                                                    models.Patient.tenant_id == int(self.user.tenant_id),
                                                    models.Patient.is_deleted.is_(False),
                                                )
                                            )
                                        ).scalar_one_or_none()
                                    params, prep_err, prep_msg = self._prepare_create_payment_draft_params(
                                        source_text=text,
                                        params=params,
                                        bound_patient_id=resolved_patient_id,
                                        bound_patient_name=compat_bound_pname,
                                    )
                                    if prep_err is not None:
                                        if reservation:
                                            await self._settle_reservation(
                                                reservation.reservation_id,
                                                evidence=QuotaSettlementEvidence(
                                                    outcome=QuotaSettlementOutcome.CONFIRMED_FAILURE_NO_RESULT,
                                                    source="output_validation",
                                                    provider_outcome=ProviderOutcome.SUCCEEDED.value,
                                                    error_code=prep_err,
                                                    dispatched=True,
                                                ),
                                                error_reason=prep_err,
                                            )
                                        diag_metrics["status"] = "FAILURE"
                                        diag_metrics["error_type"] = prep_err
                                        return AIQueryResponse(
                                            success=False,
                                            error=prep_err,
                                            message=prep_msg or "تم رفض مسودة الدفع.",
                                            tool=tool_name,
                                        )
                                elif tool_name == "record_medical_note":
                                    compat_cs_refs = [
                                        int(r["id"])
                                        for r in (compat_validated_refs or [])
                                        if isinstance(r, dict) and r.get("kind") == "care_session"
                                    ]
                                    if len(compat_cs_refs) > 1:
                                        if reservation:
                                            await self._settle_reservation(
                                                reservation.reservation_id,
                                                evidence=QuotaSettlementEvidence(
                                                    outcome=QuotaSettlementOutcome.CONFIRMED_FAILURE_NO_RESULT,
                                                    source="output_validation",
                                                    provider_outcome=ProviderOutcome.SUCCEEDED.value,
                                                    error_code="target_scope_invalid",
                                                    dispatched=True,
                                                ),
                                                error_reason="ambiguous_care_session_refs",
                                            )
                                        diag_metrics["status"] = "FAILURE"
                                        diag_metrics["error_type"] = "target_scope_invalid"
                                        return AIQueryResponse(
                                            success=False,
                                            error="target_scope_invalid",
                                            message="تمت الإشارة إلى أكثر من جلسة علاج؛ يرجى تحديد جلسة واحدة فقط.",
                                            tool=tool_name,
                                        )
                                    bound_cs_id = compat_cs_refs[0] if len(compat_cs_refs) == 1 else None
                                    params, prep_err, prep_msg = self._prepare_record_medical_note_draft_params(
                                        source_text=text,
                                        params=params,
                                        bound_patient_id=resolved_patient_id,
                                        bound_care_session_id=bound_cs_id,
                                    )
                                    if prep_err is not None:
                                        if reservation:
                                            await self._settle_reservation(
                                                reservation.reservation_id,
                                                evidence=QuotaSettlementEvidence(
                                                    outcome=QuotaSettlementOutcome.CONFIRMED_FAILURE_NO_RESULT,
                                                    source="output_validation",
                                                    provider_outcome=ProviderOutcome.SUCCEEDED.value,
                                                    error_code=prep_err,
                                                    dispatched=True,
                                                ),
                                                error_reason=prep_err,
                                            )
                                        diag_metrics["status"] = "FAILURE"
                                        diag_metrics["error_type"] = prep_err
                                        return AIQueryResponse(
                                            success=False,
                                            error=prep_err,
                                            message=prep_msg or "تم رفض مسودة الملاحظة.",
                                            tool=tool_name,
                                        )
                                elif tool_name in ("add_treatment_voice", "add_treatment", "update_tooth_status"):
                                    (
                                        params,
                                        prep_err,
                                        prep_msg,
                                        compat_t027_companion,
                                        compat_t027_deferred,
                                        compat_t027_warnings,
                                    ) = await self._prepare_t027_clinical_turn_draft(
                                        tool_name=tool_name,
                                        source_text=text,
                                        params=params,
                                        bound_patient_id=resolved_patient_id,
                                        bound_patient_name=None,
                                    )
                                    if prep_err is not None:
                                        if reservation:
                                            await self._settle_reservation(
                                                reservation.reservation_id,
                                                evidence=QuotaSettlementEvidence(
                                                    outcome=QuotaSettlementOutcome.CONFIRMED_FAILURE_NO_RESULT,
                                                    source="output_validation",
                                                    provider_outcome=ProviderOutcome.SUCCEEDED.value,
                                                    error_code=prep_err,
                                                    dispatched=True,
                                                ),
                                                error_reason=prep_err,
                                            )
                                        diag_metrics["status"] = "FAILURE"
                                        diag_metrics["error_type"] = prep_err
                                        return AIQueryResponse(
                                            success=False,
                                            error=prep_err,
                                            message=prep_msg
                                            or (
                                                "تم رفض مسودة تحديث حالة السن."
                                                if tool_name == "update_tooth_status"
                                                else "تم رفض مسودة العلاج."
                                            ),
                                            tool=tool_name,
                                        )
                                elif tool_name in ("learn_clinic_info", "forget_info"):
                                    params, prep_err, prep_msg = await self._prepare_t028_knowledge_turn_draft(
                                        tool_name=tool_name,
                                        source_text=text,
                                        params=params,
                                        conv_kind="patient" if resolved_patient_id is not None else "general",
                                        bound_patient_id=resolved_patient_id,
                                        validated_client_refs=compat_validated_refs,
                                    )
                                    if prep_err is not None:
                                        if prep_err == "knowledge_ownership_denied":
                                            diag_policy_check = False
                                        if reservation:
                                            await self._settle_reservation(
                                                reservation.reservation_id,
                                                evidence=QuotaSettlementEvidence(
                                                    outcome=QuotaSettlementOutcome.CONFIRMED_FAILURE_NO_RESULT,
                                                    source="output_validation",
                                                    provider_outcome=ProviderOutcome.SUCCEEDED.value,
                                                    error_code=prep_err,
                                                    dispatched=True,
                                                ),
                                                error_reason=prep_err,
                                            )
                                        diag_metrics["status"] = "FAILURE"
                                        diag_metrics["error_type"] = prep_err
                                        return AIQueryResponse(
                                            success=False,
                                            error=prep_err,
                                            message=prep_msg or "تم رفض مسودة معرفة العيادة.",
                                            tool=tool_name,
                                        )

                            preview_msg = ai_result.get("message") or f"⚠️ هذا الإجراء ({tool_name}) يتطلب مراجعتك وتأكيدك الصريح. لم يتم حفظ أي تعديل."
                            if compat_t027_companion is not None:
                                preview_msg = (
                                    f"⚠️ تم إعداد مسودة العلاج ({tool_name}) ومسودة دفعة منفصلة بقيمة "
                                    f"{compat_t027_companion['params']['amount']} EGP؛ كل إجراء يحتاج تأكيداً مستقلاً."
                                )
                            elif compat_t027_deferred is not None:
                                preview_msg = (
                                    f"⚠️ تم إعداد مسودة العلاج ({tool_name}) فقط. المبلغ المدفوع المطلوب "
                                    f"({compat_t027_deferred} EGP) يتطلب مراجعة وتأكيداً مالياً منفصلاً بصلاحية دفع مخصصة (PAYMENT_CREATE)."
                                )
                            preview_data = self._build_action_preview_dict(tool_name=tool_name, params=params)
                            if compat_t027_warnings:
                                preview_data["warnings"] = list(compat_t027_warnings)
                            if compat_t027_deferred is not None:
                                preview_data["deferred_payment_amount"] = compat_t027_deferred
                            final_response_data = dict(
                                success=True,
                                tool="response",
                                message=preview_msg,
                                data=preview_data,
                                risk_level="CONFIRMATION_REQUIRED",
                            )
                            diag_metrics["status"] = "SUCCESS"
                            if reservation:
                                await self._settle_reservation(
                                    reservation.reservation_id,
                                    evidence=settlement_evidence,
                                    reconciliation_notes=self._chat_receipt(
                                        final_response_data,
                                        patient_id=resolved_patient_id,
                                        action_state="pending_confirmation",
                                        has_patient_scope=has_patient_scope,
                                    ),
                                    raise_on_error=True,
                                )
                            if can_query_db and is_encryption_key_present() and getattr(self.user, "tenant_id", None):
                                req_run_id = normalize_run_client_request_id(
                                    idempotency_key, operation="ai_chat"
                                )
                                req_fp = compute_turn_fingerprint(
                                    tenant_id=int(self.user.tenant_id),
                                    user_id=int(self.user.id),
                                    conversation_id=None,
                                    operation="ai_chat",
                                    text_value=text,
                                    scribe_mode=scribe_mode,
                                    source_refs=None,
                                )
                                compat_write_draft_spec: Dict[str, Any] = {
                                    "tool_name": tool_name,
                                    "params": params,
                                    "patient_id": resolved_patient_id,
                                    "patient_name": resolved_server_patient_name,
                                }
                                if compat_t027_warnings:
                                    compat_write_draft_spec["intake_warnings"] = compat_t027_warnings
                                if compat_t027_companion is not None:
                                    compat_write_draft_spec["companion_draft_specs"] = [compat_t027_companion]
                                if compat_t027_deferred is not None:
                                    compat_write_draft_spec["deferred_payment_amount"] = compat_t027_deferred
                                turn = await self._persist_durable_turn(
                                    conversation=None,
                                    resolved_patient_id=resolved_patient_id,
                                    text_input=text,
                                    outcome_type="action_draft",
                                    message_text=AISanitizer.mask_sensitive_data(AISanitizer.sanitize_html(preview_msg)),
                                    tool_name="response",
                                    params=params,
                                    tool_result=None,
                                    risk_level="CONFIRMATION_REQUIRED",
                                    safe_error=None,
                                    suggestions=ai_result.get("suggestions"),
                                    validated_client_refs=compat_validated_refs,
                                    request_id=str(uuid.uuid4()),
                                    client_request_id=idempotency_key,
                                    run_client_req_id=req_run_id,
                                    req_fingerprint=req_fp,
                                    operation="ai_chat",
                                    has_patient_scope=has_patient_scope,
                                    dispatched=True,
                                    write_draft_spec=compat_write_draft_spec,
                                )
                                if turn.action_drafts:
                                    d0 = turn.action_drafts[0]
                                    state_manager.update_session(
                                        self.user.tenant_id,
                                        self.user.id,
                                        {
                                            "pending_confirmation": {
                                                "tool": d0.tool_name,
                                                "params": d0.parameters,
                                                "parent_reservation_id": reservation.reservation_id if reservation else None,
                                                "patient_id": d0.patient_id,
                                                "action_id": d0.action_id,
                                                "draft_id": d0.draft_id,
                                            }
                                        },
                                    )
                                return turn_result_to_ai_query_response(turn)
                            state_manager.update_session(
                                self.user.tenant_id,
                                self.user.id,
                                {
                                    "pending_confirmation": {
                                        "tool": tool_name,
                                        "params": params,
                                        "parent_reservation_id": reservation.reservation_id if reservation else None,
                                        "patient_id": resolved_patient_id,
                                    }
                                },
                            )
                            return AIQueryResponse(**final_response_data)

                        can_query_db = hasattr(self.db, "execute") and not isinstance(self.db, Mock)
                        defn_read = tool_registry.get_definition(tool_name)
                        if isinstance(params, dict) and defn_read is not None and defn_read.input_schema is not None:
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
                            schema_fields = set(defn_read.input_schema.model_fields.keys())
                            allowed_keys = schema_fields | {"patient_id"}
                            bad_arg = any(k in forbidden_keys or k not in allowed_keys for k in params.keys())
                            if not bad_arg:
                                from pydantic import ValidationError as _PydValidationError
                                try:
                                    defn_read.input_schema.model_validate(
                                        {k: v for k, v in params.items() if k in schema_fields}
                                    )
                                except _PydValidationError as _p_exc:
                                    bad_arg = any(err.get("type") != "missing" for err in _p_exc.errors())
                            if bad_arg:
                                final_response_data = {
                                    "success": False,
                                    "error": "invalid_tool_arguments",
                                    "message": "تحتوي معاملات الأداة على حقول أو قيم غير صالحة.",
                                    "tool": tool_name,
                                }
                                diag_metrics["status"] = "FAILURE"
                                diag_metrics["error_type"] = "invalid_tool_arguments"
                                if reservation:
                                    invalid_arg_ev = QuotaSettlementEvidence(
                                        outcome=QuotaSettlementOutcome.CONFIRMED_FAILURE_NO_RESULT,
                                        source="output_validation",
                                        provider_outcome=ProviderOutcome.SUCCEEDED.value,
                                        error_code="invalid_tool_arguments",
                                        dispatched=True,
                                    )
                                    await self._settle_reservation(
                                        reservation.reservation_id,
                                        evidence=invalid_arg_ev,
                                        reconciliation_notes=self._chat_receipt(
                                            final_response_data,
                                            patient_id=resolved_patient_id,
                                            has_patient_scope=has_patient_scope,
                                        ),
                                    )
                                return AIQueryResponse(**final_response_data)

                        # Commit valid analysis consumption BEFORE downstream domain read lookup and
                        # require durable commit acknowledgement; abort execution on accounting failure.
                        analysis_phase = "post_analysis_settlement"
                        if reservation:
                            await self._settle_reservation(
                                reservation.reservation_id,
                                evidence=settlement_evidence,
                                reconciliation_notes=AIQuotaService.build_chat_receipt(
                                    "pending",
                                    tool=tool_name,
                                    action_state="executing",
                                    patient_id=resolved_patient_id,
                                    tenant_id=getattr(self.user, "tenant_id", None),
                                    has_patient_scope=has_patient_scope,
                                ),
                                raise_on_error=True,
                            )
                            committed_pre_execution = True
                        analysis_phase = "post_analysis_execution"

                        tool_result = await self.executor.execute(
                            tool_name,
                            params,
                            parent_reservation_id=reservation.reservation_id if reservation else None,
                        )
                        if resolved_patient_id is None and isinstance(tool_result, dict):
                            p_obj = tool_result.get("patient")
                            if isinstance(p_obj, dict) and isinstance(p_obj.get("id"), int):
                                resolved_patient_id = p_obj["id"]
                                has_patient_scope = True
                        if not tool_result.get("success"):
                            final_response_data = {
                                "success": False,
                                "error": tool_result.get("error_code", "execution_error"),
                                "message": tool_result.get("message", "فشل تنفيذ الأمر"),
                                "tool": tool_name,
                                "data": tool_result,
                            }
                            action_state = "executed_failed"
                            diag_metrics["status"] = "FAILURE"
                            diag_metrics["error_type"] = final_response_data["error"]
                        else:
                            clean_ai_result = {k: v for k, v in ai_result.items() if not str(k).startswith("_")}
                            clean_ai_result.update(tool_result)
                            risk_level = get_tool_risk(tool_name)
                            final_response_data = {
                                "success": True,
                                "message": clean_ai_result.get("message"),
                                "data": clean_ai_result,
                                "tool": tool_name,
                                "risk_level": risk_level,
                                "suggestions": clean_ai_result.get("suggestions"),
                            }
                            action_state = "executed_succeeded"
                            diag_metrics["status"] = "SUCCESS"
                        if reservation:
                            await self._settle_reservation(
                                reservation.reservation_id,
                                evidence=settlement_evidence,
                                reconciliation_notes=self._chat_receipt(
                                    final_response_data,
                                    patient_id=resolved_patient_id,
                                    action_state=action_state,
                                    has_patient_scope=has_patient_scope,
                                ),
                            )
                        if (
                            tool_result.get("success")
                            and can_query_db
                            and is_encryption_key_present()
                            and getattr(self.user, "tenant_id", None)
                        ):
                            req_run_id = normalize_run_client_request_id(
                                idempotency_key, operation="ai_chat"
                            )
                            req_fp = compute_turn_fingerprint(
                                tenant_id=int(self.user.tenant_id),
                                user_id=int(self.user.id),
                                conversation_id=None,
                                operation="ai_chat",
                                text_value=text,
                                scribe_mode=scribe_mode,
                                source_refs=None,
                            )
                            turn = await self._persist_durable_turn(
                                conversation=None,
                                resolved_patient_id=resolved_patient_id,
                                text_input=text,
                                outcome_type="answer",
                                message_text=AISanitizer.mask_sensitive_data(
                                    AISanitizer.sanitize_html(str(final_response_data.get("message") or ""))
                                ),
                                tool_name=tool_name,
                                params=params,
                                tool_result=tool_result,
                                risk_level=final_response_data.get("risk_level"),
                                safe_error=None,
                                suggestions=final_response_data.get("suggestions"),
                                validated_client_refs=None,
                                request_id=str(uuid.uuid4()),
                                client_request_id=idempotency_key,
                                run_client_req_id=req_run_id,
                                req_fingerprint=req_fp,
                                operation="ai_chat",
                                has_patient_scope=has_patient_scope,
                                dispatched=True,
                            )
                            return turn_result_to_ai_query_response(turn)
                else:
                    final_response_data = {
                        "success": True,
                        "message": ai_result.get("message", "لم أفهم الطلب."),
                        "data": ai_result,
                    }
                    if reservation:
                        await self._settle_reservation(
                            reservation.reservation_id,
                            evidence=settlement_evidence,
                            reconciliation_notes=self._chat_receipt(
                                final_response_data,
                                patient_id=resolved_patient_id,
                                has_patient_scope=has_patient_scope,
                            ),
                        )

        except HTTPException as http_exc:
            diag_metrics["status"] = "FAILURE"
            diag_metrics["error_type"] = (
                "patient_visibility_denied"
                if http_exc.status_code == 403
                else ("conversation_not_found" if http_exc.status_code == 404 else "http_error")
            )
            if http_exc.status_code == 403:
                diag_policy_check = False
            raise
        except AIException as e:
            safe_err = (
                e.code
                if isinstance(e.code, str) and re.fullmatch(r"[a-z0-9_]{1,50}", e.code)
                else AIQuotaService._safe_code(e.code, default="ai_exception")
            )
            logger.warning("AI Service Exception (%s)", safe_err)
            final_response_data = {
                "success": False,
                "error": safe_err,
                "message": e.message,
            }
            diag_metrics["status"] = "FAILURE"
            diag_metrics["error_type"] = safe_err
            if reservation:
                if settlement_evidence is not None and settlement_evidence.outcome == QuotaSettlementOutcome.ANALYSIS_SUCCEEDED:
                    pre_exec_commit_failed = analysis_phase == "post_analysis_settlement" and not committed_pre_execution
                    settled_err = "accounting_commit_failed" if pre_exec_commit_failed else safe_err
                    await self._settle_reservation(
                        reservation.reservation_id,
                        evidence=settlement_evidence,
                        error_reason=settled_err,
                        reconciliation_notes=AIQuotaService.build_chat_receipt(
                            "failure",
                            tool=tool_name,
                            error_code=settled_err,
                            action_state="executed_failed" if committed_pre_execution else None,
                            patient_id=resolved_patient_id,
                            tenant_id=getattr(self.user, "tenant_id", None),
                            has_patient_scope=has_patient_scope,
                        ),
                    )
                elif settlement_evidence is not None:
                    await self._settle_reservation(
                        reservation.reservation_id,
                        evidence=settlement_evidence,
                        error_reason=safe_err,
                    )
                elif analysis_phase == "pre_dispatch":
                    await self._settle_reservation(
                        reservation.reservation_id,
                        evidence=QuotaSettlementEvidence(
                            outcome=QuotaSettlementOutcome.PRE_DISPATCH_DENIED,
                            source="pre_dispatch_ai_exception",
                            error_code=safe_err,
                            dispatched=False,
                            proven_not_executed=True,
                        ),
                        error_reason=safe_err,
                    )
                else:
                    diag_metrics["status"] = "UNCERTAIN"
                    await self._settle_reservation(
                        reservation.reservation_id,
                        evidence=QuotaSettlementEvidence(
                            outcome=QuotaSettlementOutcome.DISPATCH_UNCERTAIN,
                            source="ai_exception",
                            error_code=safe_err,
                        ),
                        error_reason=safe_err,
                    )
        except Exception as e:
            logger.error("AI Service Critical Error (%s)", type(e).__name__)
            is_post_analysis = (
                settlement_evidence is not None
                and settlement_evidence.outcome == QuotaSettlementOutcome.ANALYSIS_SUCCEEDED
            )
            pre_exec_commit_failed = is_post_analysis and analysis_phase == "post_analysis_settlement" and not committed_pre_execution
            if pre_exec_commit_failed:
                safe_err = "accounting_commit_failed"
                err_msg = "تعذر تثبيت سجل المحاسبة قبل تنفيذ الإجراء؛ تم إيقاف التنفيذ ولن يُعاد الإرسال تلقائياً."
            elif is_post_analysis and committed_pre_execution:
                safe_err = "execution_error"
                err_msg = "حدث خطأ أثناء تنفيذ أو حفظ الإجراء بعد اكتمال التحليل؛ لن يُعاد إرسال الطلب تلقائياً."
            elif is_post_analysis:
                safe_err = "execution_error"
                err_msg = "حدث خطأ أثناء معالجة نتيجة التحليل؛ لن يُعاد إرسال الطلب تلقائياً."
            else:
                safe_err = "internal_server_error"
                err_msg = "تعذر إكمال الطلب الذكي بسبب خطأ داخلي. يرجى المحاولة لاحقاً."
            final_response_data = {
                "success": False,
                "error": safe_err,
                "message": err_msg,
            }
            diag_metrics["status"] = "FAILURE" if is_post_analysis or analysis_phase == "pre_dispatch" else "UNCERTAIN"
            diag_metrics["error_type"] = safe_err
            if reservation:
                if is_post_analysis:
                    await self._settle_reservation(
                        reservation.reservation_id,
                        evidence=settlement_evidence,
                        error_reason=safe_err,
                        reconciliation_notes=AIQuotaService.build_chat_receipt(
                            "failure",
                            tool=tool_name,
                            error_code=safe_err,
                            action_state="executed_failed" if committed_pre_execution else None,
                            patient_id=resolved_patient_id,
                            tenant_id=getattr(self.user, "tenant_id", None),
                            has_patient_scope=has_patient_scope,
                        ),
                    )
                elif settlement_evidence is not None:
                    await self._settle_reservation(
                        reservation.reservation_id,
                        evidence=settlement_evidence,
                        error_reason=safe_err,
                    )
                elif analysis_phase == "pre_dispatch":
                    await self._settle_reservation(
                        reservation.reservation_id,
                        evidence=QuotaSettlementEvidence(
                            outcome=QuotaSettlementOutcome.PRE_DISPATCH_DENIED,
                            source="pre_dispatch_exception",
                            error_code=safe_err,
                            dispatched=False,
                            proven_not_executed=True,
                        ),
                        error_reason=safe_err,
                    )
                else:
                    await self._settle_reservation(
                        reservation.reservation_id,
                        evidence=QuotaSettlementEvidence(
                            outcome=QuotaSettlementOutcome.DISPATCH_UNCERTAIN,
                            source="unexpected_exception",
                            error_code=safe_err,
                        ),
                        error_reason=safe_err,
                    )
        finally:
            duration = (datetime.now() - start_time).total_seconds() * 1000
            if final_response_data.get("message"):
                final_response_data["message"] = AISanitizer.sanitize_html(
                    final_response_data["message"]
                )
                final_response_data["message"] = AISanitizer.mask_sensitive_data(
                    final_response_data["message"]
                )
            if final_response_data.get("error") and diag_metrics.get("error_type") is None:
                diag_metrics["error_type"] = final_response_data.get("error")
            if final_response_data.get("error") in _POLICY_DENIAL_ERROR_CODES:
                diag_policy_check = False
            await self._log_safe_diagnostic(
                trace_id=trace_id,
                intent=tool_name or "chat",
                tool=final_response_data.get("tool") or tool_name,
                model_used=diag_metrics["model_used"],
                execution_time_ms=int(duration),
                tokens_in=diag_metrics["tokens_in"],
                tokens_out=diag_metrics["tokens_out"],
                status=diag_metrics["status"],
                error_type=diag_metrics["error_type"],
                policy_check=diag_policy_check,
                scribe_mode=scribe_mode,
            )

        return AIQueryResponse(**final_response_data)

    async def _check_subscription_quota(self) -> Optional[AIQueryResponse]:
        """Legacy helper for backwards compatibility and unit test mocking.

        Delegates to _check_commercial_access.
        """
        return await self._check_commercial_access()

    async def _check_commercial_access(self) -> Optional[AIQueryResponse]:
        """Check commercial availability, lifecycle state, and emergency restrictions."""
        await self._ensure_tenant_and_plan()
        denial = await async_evaluate_commercial_ai_access(self.tenant, db=self.db)
        if denial:
            err_code, err_msg = denial
            return AIQueryResponse(
                success=False,
                error=err_code,
                message=err_msg,
            )
        return None

    async def _has_visible_patient_matching_name(
        self, vis_service, name: str
    ) -> bool:
        """Check whether a name (full or partial) resolves to at least one canonically visible patient."""
        clean_name = (name or "").strip()
        if not clean_name:
            return False
        normalized_name = normalize_patient_name_for_search(clean_name)
        pattern = escaped_like_pattern(normalized_name)
        vis_query = await vis_service.get_visible_patient_query()
        stmt = vis_query.where(
            or_(
                models.Patient.name_search_normalized.ilike(pattern, escape="\\"),
                (
                    models.Patient.name_search_normalized.is_(None)
                    & models.Patient.name.ilike(f"%{clean_name}%")
                ),
            )
        ).limit(1)
        res_p = await self.db.execute(stmt)
        return res_p.scalars().first() is not None

    async def _legacy_query_cancel(
        self,
        text: str,
        *,
        idempotency_key: Optional[str],
        pending: Optional[Dict[str, Any]] = None,
    ) -> Optional[AIQueryResponse]:
        """Cancel an exact current draft or replay a scoped cancellation receipt."""
        from backend.services.assistant_actions_service import AssistantActionsService

        action_service = AssistantActionsService(
            self.db, self.user, tenant_id=int(self.user.tenant_id)
        )
        try:
            if pending is None:
                if idempotency_key is None:
                    return None
                outcome = await action_service.replay_legacy_query_cancel(
                    idempotency_key=idempotency_key, text=text
                )
                if outcome is None:
                    return None
            else:
                outcome = await action_service.cancel_action_draft(
                    str(pending["draft_id"]),
                    header_idempotency_key=idempotency_key,
                    legacy_query_text=text,
                )
        except HTTPException as exc:
            conflict = exc.status_code == 409 and exc.detail == "Conflicting replay for idempotency_key."
            return AIQueryResponse(
                success=False,
                error="idempotency_conflict" if conflict else "cancel_not_applied",
                message=(
                    "المفتاح مستخدم لطلب مختلف."
                    if conflict
                    else "تعذر إلغاء المسودة أو التحقق من الإلغاء."
                ),
            )

        status, result = outcome
        if status == 200 and result.cancelled and result.state == "cancelled":
            if pending is not None:
                state_manager.clear_pending_confirmation_if_unchanged(
                    self.user.tenant_id, self.user.id, pending
                )
            return AIQueryResponse(
                success=True,
                tool="response",
                message=result.message or "تم إلغاء الأمر.",
                data={
                    "action_state": result.state,
                    "version": result.version,
                    "replayed": result.replayed,
                },
            )
        return AIQueryResponse(
            success=False,
            error="cancel_not_applied",
            message=result.message or "تعذر إلغاء المسودة.",
            data={"action_state": result.state, "version": result.version},
        )

    async def _cutover_text_ack(
        self,
        text: str,
        *,
        idempotency_key: Optional[str] = None,
        is_no: bool = False,
    ) -> Optional[AIQueryResponse]:
        """Answer a short text acknowledgement under the local cutover (D28).

        Precedence, always scoped to the served tenant/user:
          1. an exact persisted acknowledgement receipt (same key + body) is
             replayed, with changed-body idempotency conflicts preserved, even
             if a different stale pointer is resident;
          2. a live current durable draft is preserved: a positive token gets a
             zero-charge reply, while a rejection cancels the exact draft through
             the version-bound canonical service with its authoritative status;
          3. a confirmed legacy pointer is ended with an explicit, truthful
             expiry via compare-and-clear of the exact inspected object;
          4. an unbound repeat (no memory, no receipt) is a zero-charge reply and
             never claims a stored replay just because a key was supplied.

        Returns ``None`` when the cutover is inactive so the supported legacy
        preview/cancel path is untouched.  No branch dispatches a provider.
        """
        from backend.services.assistant_legacy_cutover import (
            build_unbound_ack_response,
            expire_legacy_pending_for_turn,
            is_legacy_cutover_active,
        )

        if not is_legacy_cutover_active():
            return None
        tenant_id = getattr(self.user, "tenant_id", None)
        user_id = getattr(self.user, "id", None)
        if not tenant_id:
            return None
        can_query_db = hasattr(self.db, "execute") and not isinstance(self.db, Mock)

        # 1. Exact persisted acknowledgement replay is authoritative, including
        #    changed-body conflict handling, regardless of a resident pointer.
        if idempotency_key and can_query_db and user_id:
            try:
                existing_child = (
                    await AIQuotaService.async_lookup_reservation_by_idempotency_key(
                        self.db,
                        tenant_id=tenant_id,
                        user_id=user_id,
                        idempotency_key=idempotency_key,
                        allowed_operations=frozenset({"ai_chat_confirm", "ai_chat_cancel"}),
                        payload={"text": text},
                    )
                )
                if existing_child is not None:
                    return await self._replay_chat_response(existing_child)
            except (IdempotencyConflictError, ScopeMismatchError) as exc:
                return AIQueryResponse(
                    success=False,
                    error="idempotency_conflict",
                    message=str(exc),
                )

            stored_cancel = await self._legacy_query_cancel(
                text, idempotency_key=idempotency_key
            )
            if stored_cancel is not None:
                return stored_cancel

        # 2/3. Classify the in-memory pointer.  A current, scoped durable draft
        #      is never consumed by the legacy boundary.
        pending = None
        if user_id:
            session = state_manager.get_session(tenant_id, user_id)
            pending = (
                session.pending_confirmation
                if isinstance(session.pending_confirmation, dict)
                else None
            )
        current_durable = (
            await self._has_current_durable_binding(pending)
            if pending is not None
            else False
        )
        if pending is not None and current_durable is True:
            # Keep the intended positive/negative compatibility of the legacy
            # route; never cancel from a stale memory pointer.
            current = state_manager.get_session(tenant_id, user_id).pending_confirmation
            if is_no and pending.get("draft_id") and current is pending:
                return await self._legacy_query_cancel(
                    text, idempotency_key=idempotency_key, pending=pending
                )
            return build_unbound_ack_response()
        if pending is not None and current_durable is False:
            expired = expire_legacy_pending_for_turn(
                tenant_id=tenant_id,
                user_id=user_id,
                session_manager=state_manager,
                expected_pointer=pending,
            )
            if expired is not None:
                return expired
        # A database failure (current_durable is None) is not proof of expiry:
        # no pointer is cleared and no durable mutation is attempted here.

        # 4. Unbound repeat (including after a cold restart): a zero-charge
        #    compatible reply with no pointer, receipt, provider or draft work.
        #    A fresh key is not a stored receipt — never claim replayed=True.
        return build_unbound_ack_response(replayed=False)

    async def _detect_confirmation(
        self,
        text: str,
        context: Optional[List[Dict]],
        *,
        idempotency_key: Optional[str] = None,
    ) -> Optional[AIQueryResponse]:
        """Detect user confirmation or cancellation for pending actions (0 clinic units)."""
        CONFIRMATION_WORDS = {
            "اه", "نعم", "تمام", "اوكي", "ok", "yes", "ايوه", "ايوا", "احفظ", "سجل", "confirm",
        }
        REJECTION_WORDS = {"لا", "no", "cancel", "الغاء", "إلغاء", "رجوع"}
        FILLER_WORDS = {
            "من", "فضلك", "لو", "سمحت", "برجاء", "تأكيد", "تاكيد", "الطلب", "المسودة",
            "الاجراء", "الإجراء", "please", "it", "this", "that", "the", "action", "draft",
        }
        user_text_lower = text.strip().lower()
        token_list = re.findall(r"\w+", user_text_lower)
        user_tokens = set(token_list)
        is_short_phrase = bool(token_list) and len(token_list) <= 4 and not any(ch.isdigit() for ch in user_text_lower)
        is_yes = is_short_phrase and any(word in user_tokens for word in CONFIRMATION_WORDS) and user_tokens.issubset(CONFIRMATION_WORDS | FILLER_WORDS)
        is_no = is_short_phrase and any(word in user_tokens for word in REJECTION_WORDS) and user_tokens.issubset(REJECTION_WORDS | FILLER_WORDS)

        if not self.user or not getattr(self.user, "tenant_id", None):
            return None

        # T038 (A08, D28): with the cutover active a short text acknowledgement
        # is answered locally.  An exact persisted acknowledgement replay stays
        # authoritative, a current scoped durable draft is preserved (a text
        # token cannot confirm it), a legacy pointer is ended explicitly, and an
        # unbound repeat is zero-charge.  Nothing falls through to provider,
        # quota, intent write or draft preparation.  Default legacy is a no-op.
        if (is_yes and not is_no) or (is_no and not is_yes):
            cutover_reply = await self._cutover_text_ack(
                text, idempotency_key=idempotency_key, is_no=is_no
            )
            if cutover_reply is not None:
                return cutover_reply

        can_query_db = hasattr(self.db, "execute") and not isinstance(self.db, Mock)
        if can_query_db and getattr(self.user, "id", None) and getattr(self.user, "tenant_id", None):
            await _bind_postgres_rls_context(
                self.db, tenant_id=int(self.user.tenant_id), user_id=int(self.user.id)
            )
        session = state_manager.get_session(self.user.tenant_id, self.user.id)

        if not session.pending_confirmation and idempotency_key and can_query_db:
            try:
                existing_child = await AIQuotaService.async_lookup_reservation_by_idempotency_key(
                    self.db,
                    tenant_id=self.user.tenant_id,
                    user_id=self.user.id,
                    idempotency_key=idempotency_key,
                    allowed_operations=frozenset({"ai_chat_confirm", "ai_chat_cancel"}),
                    payload={"text": text},
                )
                if existing_child is not None:
                    return await self._replay_chat_response(existing_child)
            except (IdempotencyConflictError, ScopeMismatchError) as exc:
                return AIQueryResponse(
                    success=False,
                    error="idempotency_conflict",
                    message=str(exc),
                )

        if session.pending_confirmation and can_query_db and session.pending_confirmation.get("action_id"):
            pending_aid = session.pending_confirmation["action_id"]
            now_check = datetime.now(timezone.utc)
            latest_db_draft = (
                await self.db.execute(
                    select(AssistantActionDraft)
                    .where(
                        AssistantActionDraft.tenant_id == int(self.user.tenant_id),
                        AssistantActionDraft.owner_user_id == int(self.user.id),
                        AssistantActionDraft.action_id == str(pending_aid),
                    )
                    .order_by(AssistantActionDraft.version.desc())
                )
            ).scalars().first()
            if latest_db_draft is not None:
                from backend.services.assistant_actions_service import (
                    effective_confirmation_deadline,
                )

                exp_dt = effective_confirmation_deadline(latest_db_draft)
                if (
                    latest_db_draft.state not in ("collecting", "ready")
                    or latest_db_draft.invalidated_at is not None
                    or (latest_db_draft.state == "ready" and (exp_dt is None or exp_dt <= now_check))
                ):
                    state_manager.update_session(
                        self.user.tenant_id, self.user.id, {"pending_confirmation": None}
                    )
                    session = state_manager.get_session(self.user.tenant_id, self.user.id)

        if session.pending_confirmation:
            if is_yes and not is_no:
                pending = session.pending_confirmation
                tool_name = pending["tool"]
                params = pending["params"]
                parent_reservation_id = pending.get("parent_reservation_id")
                pending_patient_id = pending.get("patient_id")
                if pending_patient_id is None and isinstance(params, dict) and isinstance(params.get("patient_id"), int):
                    pending_patient_id = params.get("patient_id")

                child_reservation = None
                if parent_reservation_id and idempotency_key and can_query_db:
                    try:
                        child_reservation = await self._reserve_quota(
                            operation="ai_chat_confirm",
                            payload={"text": text},
                            idempotency_key=idempotency_key,
                            parent_reservation_id=parent_reservation_id,
                        )
                        if getattr(child_reservation, "is_replay", False):
                            return await self._replay_chat_response(child_reservation)
                    except (
                        IdempotencyConflictError,
                        ScopeMismatchError,
                        ReservationNotFoundError,
                        InvalidReservationTransitionError,
                    ) as exc:
                        return AIQueryResponse(
                            success=False,
                            error="idempotency_conflict",
                            message=str(exc),
                        )

                if getattr(self.user, "role", None) == "doctor":
                    vis_service = get_visibility_service(self.db, self.user, self.user.tenant_id)
                    if tool_name == "create_patient":
                        # Creating a new patient does not target an existing patient record;
                        # only scrub stale active session patient if no longer visible.
                        if session.active_patient_id and not await vis_service.can_view_patient(
                            session.active_patient_id
                        ):
                            state_manager.update_session(
                                self.user.tenant_id,
                                self.user.id,
                                {"active_patient_id": None, "active_patient_name": None},
                            )
                    else:
                        param_p_id = params.get("patient_id")
                        param_p_name = params.get("patient_name")
                        denied = False

                        if param_p_id is not None:
                            if not await vis_service.can_view_patient(param_p_id):
                                denied = True
                        elif param_p_name:
                            if not await self._has_visible_patient_matching_name(
                                vis_service, param_p_name
                            ):
                                denied = True

                        if not denied and session.active_patient_id is not None:
                            if not await vis_service.can_view_patient(session.active_patient_id):
                                denied = True
                        elif (
                            not denied
                            and not param_p_id
                            and not param_p_name
                            and session.active_patient_name
                        ):
                            if not await self._has_visible_patient_matching_name(
                                vis_service, session.active_patient_name
                            ):
                                denied = True

                        if denied:
                            state_manager.update_session(
                                self.user.tenant_id,
                                self.user.id,
                                {
                                    "active_patient_id": None,
                                    "active_patient_name": None,
                                    "pending_confirmation": None,
                                },
                            )
                            denied_resp = {
                                "success": False,
                                "error": "permission_denied",
                                "message": "عذراً، لم يعد لديك صلاحية للوصول إلى هذا المريض.",
                            }
                            if parent_reservation_id and can_query_db:
                                try:
                                    await AIQuotaService.async_record_chat_action_state(
                                        self.db,
                                        parent_reservation_id,
                                        tenant_id=self.user.tenant_id,
                                        user_id=self.user.id,
                                        action_state="visibility_denied",
                                        tool=tool_name,
                                        message=denied_resp["message"],
                                        error_code="permission_denied",
                                    )
                                except Exception:
                                    pass
                            if child_reservation is not None:
                                await self._settle_reservation(
                                    child_reservation.reservation_id,
                                    evidence=QuotaSettlementEvidence(
                                        outcome=QuotaSettlementOutcome.ANALYSIS_SUCCEEDED,
                                        source="confirm_visibility_denied",
                                        dispatched=False,
                                    ),
                                    reconciliation_notes=self._chat_receipt(
                                        denied_resp,
                                        patient_id=pending_patient_id,
                                        action_state="visibility_denied",
                                    ),
                                )
                            return AIQueryResponse(**denied_resp)

                defn = tool_registry.get_definition(tool_name)
                if defn is not None and getattr(defn, "availability_status", "available") == "unavailable_external_integration":
                    unavail_resp = {
                        "success": False,
                        "error": "unavailable_external_integration",
                        "message": "خدمة التواصل الخارجي غير مفعّلة حالياً في العيادة؛ لم يتم إرسال أي رسالة.",
                        "data": {"status": "unavailable", "sent": False},
                    }
                    if child_reservation is not None:
                        await self._settle_reservation(
                            child_reservation.reservation_id,
                            evidence=QuotaSettlementEvidence(
                                outcome=QuotaSettlementOutcome.ANALYSIS_SUCCEEDED,
                                source="text_confirmation_unavailable_tool",
                                dispatched=False,
                            ),
                            reconciliation_notes=self._chat_receipt(
                                unavail_resp,
                                patient_id=pending_patient_id,
                                action_state="executed_failed",
                            ),
                        )
                    return AIQueryResponse(**unavail_resp)

                preview_resp = {
                    "success": True,
                    "tool": "response",
                    "message": (
                        f"⚠️ هذا الإجراء ({tool_name}) يتطلب تأكيداً صريحاً عبر بطاقة المعاينة؛ "
                        "التأكيد النصي لا ينفذ تعديلات تلقائياً ولم يتم حفظ أي بيانات."
                    ),
                    "data": self._build_action_preview_dict(tool_name=tool_name, params=params),
                    "risk_level": "CONFIRMATION_REQUIRED",
                }
                if child_reservation is not None:
                    await self._settle_reservation(
                        child_reservation.reservation_id,
                        evidence=QuotaSettlementEvidence(
                            outcome=QuotaSettlementOutcome.ANALYSIS_SUCCEEDED,
                            source="text_confirmation_preview_only",
                            dispatched=False,
                        ),
                        reconciliation_notes=self._chat_receipt(
                            preview_resp,
                            patient_id=pending_patient_id,
                            action_state="pending_confirmation",
                        ),
                    )
                return AIQueryResponse(**preview_resp)
            elif is_no and not is_yes:
                pending = session.pending_confirmation
                parent_reservation_id = pending.get("parent_reservation_id")
                pending_patient_id = pending.get("patient_id")
                child_reservation = None
                if parent_reservation_id and idempotency_key and can_query_db:
                    try:
                        child_reservation = await self._reserve_quota(
                            operation="ai_chat_cancel",
                            payload={"text": text},
                            idempotency_key=idempotency_key,
                            parent_reservation_id=parent_reservation_id,
                        )
                        if getattr(child_reservation, "is_replay", False):
                            return await self._replay_chat_response(child_reservation)
                    except (
                        IdempotencyConflictError,
                        ScopeMismatchError,
                        ReservationNotFoundError,
                        InvalidReservationTransitionError,
                    ) as exc:
                        return AIQueryResponse(
                            success=False,
                            error="idempotency_conflict",
                            message=str(exc),
                        )
                state_manager.update_session(
                    self.user.tenant_id, self.user.id, {"pending_confirmation": None}
                )
                if can_query_db and pending.get("action_id"):
                    try:
                        from backend.services.assistant_actions_service import AssistantActionsService

                        act_svc = AssistantActionsService(
                            self.db, self.user, tenant_id=int(self.user.tenant_id)
                        )
                        await act_svc.cancel_action_draft(str(pending["action_id"]))
                    except Exception:
                        pass
                cancel_resp = {
                    "success": True,
                    "tool": "response",
                    "message": "تم إلغاء الأمر.",
                    "data": {"action_state": "cancelled"},
                }
                if parent_reservation_id and can_query_db:
                    try:
                        await AIQuotaService.async_record_chat_action_state(
                            self.db,
                            parent_reservation_id,
                            tenant_id=self.user.tenant_id,
                            user_id=self.user.id,
                            action_state="cancelled",
                            tool=pending.get("tool"),
                            message=cancel_resp["message"],
                        )
                    except Exception:
                        pass
                if child_reservation is not None:
                    await self._settle_reservation(
                        child_reservation.reservation_id,
                        evidence=QuotaSettlementEvidence(
                            outcome=QuotaSettlementOutcome.ANALYSIS_SUCCEEDED,
                            source="cancel_confirmed_draft",
                            dispatched=False,
                        ),
                        reconciliation_notes=self._chat_receipt(
                            cancel_resp,
                            patient_id=pending_patient_id,
                            action_state="cancelled",
                        ),
                    )
                return AIQueryResponse(**cancel_resp)

        # If no server-side pending confirmation is staged, never execute from client-fabricated context (T008)
        return None

    async def _handle_local_patient_registration_query(
        self,
        text: str,
        *,
        idempotency_key: Optional[str] = None,
        scribe_mode: bool = False,
    ) -> Optional[AIQueryResponse]:
        """Handle local patient registration on /api/v1/ai/query before any provider scrubbing or quota reservation."""
        from backend.ai.agent.intent_detector import get_intent_detector
        from backend.core.security import DecryptionError, EncryptionError

        detector = get_intent_detector()
        detected = detector.detect(text)
        is_direct_reg = bool(detected and detected.skip_llm and detected.intent == "patient_registration")

        can_query_db = hasattr(self.db, "execute") and not isinstance(self.db, Mock)
        tenant_id = getattr(self.user, "tenant_id", None) if self.user else None
        user_id = getattr(self.user, "id", None) if self.user else None

        req_run_id = normalize_run_client_request_id(idempotency_key, operation="ai_chat")
        req_fp: Optional[str] = None
        existing_non_local_run = False
        if can_query_db and tenant_id and user_id:
            req_fp = compute_turn_fingerprint(
                tenant_id=int(tenant_id),
                user_id=int(user_id),
                conversation_id=None,
                operation="ai_chat",
                text_value=text,
                scribe_mode=scribe_mode,
                source_refs=None,
            )
            if idempotency_key and is_encryption_key_present():
                await _bind_postgres_rls_context(self.db, tenant_id=int(tenant_id), user_id=int(user_id))
                existing_run = (
                    await self.db.execute(
                        select(AssistantRequestRun).where(
                            AssistantRequestRun.tenant_id == int(tenant_id),
                            AssistantRequestRun.owner_user_id == int(user_id),
                            AssistantRequestRun.client_request_id == req_run_id,
                        )
                    )
                ).scalars().first()
                if existing_run is not None:
                    refs = (
                        existing_run.execution_receipt_refs
                        if isinstance(existing_run.execution_receipt_refs, dict)
                        else {}
                    )
                    safe_run_data = (
                        refs.get("safe_data") if isinstance(refs.get("safe_data"), dict) else {}
                    )
                    is_local_reg_run = (
                        existing_run.provider_profile_id == "local"
                        and (
                            refs.get("provider_excluded") is True
                            or refs.get("tool") == "create_patient"
                            or safe_run_data.get("original_tool") == "create_patient"
                        )
                    )
                    if is_local_reg_run:
                        stored_op = refs.get("operation")
                        stored_fp = refs.get("request_fingerprint")
                        if (stored_op is not None and stored_op != "ai_chat") or (
                            stored_fp is not None and stored_fp != req_fp
                        ):
                            return AIQueryResponse(
                                success=False,
                                error="idempotency_conflict",
                                message="تعارض في مفتاح عدم التكرار للطلب.",
                            )
                        app_svc = AssistantApplicationService(
                            self.db,
                            self.user,
                            tenant_id=int(tenant_id),
                            system_bind=getattr(self, "system_bind", None),
                        )
                        turn = await app_svc._reconstruct_turn_from_run(
                            existing_run,
                            conv=None,
                            raw_client_request_id=idempotency_key,
                        )
                        return turn_result_to_ai_query_response(turn)
                    # Leave provider-backed requests under AIQuotaService's full text+context fingerprint
                    existing_non_local_run = True

        active_collecting_draft: Optional[AssistantActionDraft] = None
        active_conv: Optional[AssistantConversation] = None
        existing_params: Dict[str, Any] = {}
        is_followup = False
        allow_bare_dob = False
        allow_bare_age = False
        stale_continuation = False

        # Explicit new registration MUST start a brand new action with its own fields;
        # only an actual, unambiguous follow-up may continue an eligible collecting draft.
        if (
            not is_direct_reg
            and can_query_db
            and is_encryption_key_present()
            and tenant_id
            and user_id
        ):
            session = state_manager.get_session(tenant_id, user_id)
            pending = session.pending_confirmation if isinstance(session.pending_confirmation, dict) else None
            if (
                pending
                and pending.get("tool") == "create_patient"
                and pending.get("action_id")
                and should_attempt_registration_followup(
                    detector, text, allow_bare_dob=True, allow_bare_age=True
                )
            ):
                await _bind_postgres_rls_context(self.db, tenant_id=int(tenant_id), user_id=int(user_id))
                now_utc = datetime.now(timezone.utc)
                cand_conv_id = (
                    await self.db.execute(
                        select(AssistantActionDraft.conversation_id)
                        .where(
                            AssistantActionDraft.tenant_id == int(tenant_id),
                            AssistantActionDraft.owner_user_id == int(user_id),
                            AssistantActionDraft.action_id == str(pending["action_id"]),
                            AssistantActionDraft.tool_name == "create_patient",
                        )
                        .order_by(AssistantActionDraft.version.desc())
                        .limit(1)
                    )
                ).scalar_one_or_none()

                locked_conv: Optional[AssistantConversation] = None
                latest_draft: Optional[AssistantActionDraft] = None
                if cand_conv_id:
                    locked_conv = (
                        await self.db.execute(
                            select(AssistantConversation)
                            .where(
                                AssistantConversation.id == cand_conv_id,
                                AssistantConversation.tenant_id == int(tenant_id),
                                AssistantConversation.owner_user_id == int(user_id),
                                AssistantConversation.deleted_at.is_(None),
                                AssistantConversation.expires_at > now_utc,
                            )
                            .with_for_update()
                            .execution_options(populate_existing=True)
                        )
                    ).scalars().first()
                    tombstone = (
                        await self.db.execute(
                            select(AssistantDeletionRecord.id).where(
                                AssistantDeletionRecord.tenant_id == int(tenant_id),
                                AssistantDeletionRecord.owner_user_id == int(user_id),
                                AssistantDeletionRecord.conversation_id == cand_conv_id,
                            )
                        )
                    ).first()
                    if locked_conv is not None and tombstone is None:
                        locked_drafts = list(
                            (
                                await self.db.execute(
                                    select(AssistantActionDraft)
                                    .where(
                                        AssistantActionDraft.conversation_id == locked_conv.id,
                                        AssistantActionDraft.tenant_id == int(tenant_id),
                                        AssistantActionDraft.owner_user_id == int(user_id),
                                    )
                                    .order_by(AssistantActionDraft.id.asc())
                                    .with_for_update()
                                    .execution_options(populate_existing=True)
                                )
                            ).scalars().all()
                        )
                        matching = [
                            d for d in locked_drafts if d.action_id == str(pending["action_id"])
                        ]
                        if matching:
                            latest_draft = max(matching, key=lambda d: int(d.version))

                expected_draft_id = pending.get("draft_id")
                expected_version = pending.get("version")
                has_exec = False
                if latest_draft is not None:
                    has_exec = (
                        await self.db.execute(
                            select(AssistantExecution.id).where(
                                AssistantExecution.tenant_id == int(tenant_id),
                                AssistantExecution.owner_user_id == int(user_id),
                                AssistantExecution.action_id == latest_draft.action_id,
                                AssistantExecution.draft_version == int(latest_draft.version),
                            )
                        )
                    ).first() is not None

                draft_eligible = (
                    locked_conv is not None
                    and latest_draft is not None
                    and latest_draft.tool_name == "create_patient"
                    and latest_draft.state == "collecting"
                    and latest_draft.invalidated_at is None
                    and (_as_utc(latest_draft.expires_at) or now_utc) > now_utc
                    and not has_exec
                    and (expected_draft_id is None or str(expected_draft_id) == str(latest_draft.id))
                    and (expected_version is None or int(expected_version) == int(latest_draft.version))
                )

                if draft_eligible:
                    try:
                        existing_params = read_assistant_draft_parameters(latest_draft)
                    except (EncryptionError, DecryptionError) as exc:
                        raise HTTPException(
                            status_code=503,
                            detail="Action draft parameters cannot be decrypted.",
                        ) from exc
                    needs_age = draft_needs_age_or_dob(existing_params)
                    allow_bare_dob = needs_age
                    allow_bare_age = needs_age
                    if should_attempt_registration_followup(
                        detector,
                        text,
                        allow_bare_dob=allow_bare_dob,
                        allow_bare_age=allow_bare_age,
                    ):
                        active_collecting_draft = latest_draft
                        active_conv = locked_conv
                        is_followup = True
                else:
                    if should_attempt_registration_followup(
                        detector, text, allow_bare_dob=False, allow_bare_age=False
                    ):
                        state_manager.update_session(
                            int(tenant_id), int(user_id), {"pending_confirmation": None}
                        )
                        stale_continuation = True

        if stale_continuation:
            return AIQueryResponse(
                success=False,
                error="stale_action_draft",
                message=(
                    "⚠️ لا توجد مسودة تسجيل مريض نشطة قيد الاستكمال حالياً؛ "
                    "يرجى بدء تسجيل مريض جديد صراحةً أو تعديل البطاقة المعروضة."
                ),
                tool="create_patient",
            )

        if not is_direct_reg and not is_followup:
            return None

        if existing_non_local_run:
            return AIQueryResponse(
                success=False,
                error="idempotency_conflict",
                message="تعارض في مفتاح عدم التكرار للطلب.",
            )

        if not can_query_db or not is_encryption_key_present() or not tenant_id or not user_id:
            return self._detect_intent(text)

        quota_error = await self._check_subscription_quota()
        if quota_error:
            return quota_error

        chat_perm_err = self.executor._permission_error("response")
        if chat_perm_err:
            return AIQueryResponse(
                success=False,
                error=chat_perm_err.get("error_code", "permission_denied"),
                message=chat_perm_err.get("message", "ليس لديك صلاحية استخدام المساعد الذكي."),
            )
        perm_err = self.executor._permission_error("create_patient")
        if perm_err:
            return AIQueryResponse(
                success=False,
                error=perm_err.get("error_code", "permission_denied"),
                message=perm_err.get("message", "ليس لديك صلاحية لتسجيل مريض جديد."),
                tool="create_patient",
            )
        actor_role = str(getattr(self.user, "role", "") or "").strip().lower()
        if not policy_engine.check_permission("patient_registration", actor_role):
            return AIQueryResponse(
                success=False,
                error="permission_denied",
                message="ليس لديك صلاحية لتسجيل مريض جديد.",
                tool="create_patient",
            )
        cap_err = await self.executor._commercial_capability_error("create_patient")
        if cap_err:
            return AIQueryResponse(
                success=False,
                error=cap_err.get("error_code", "plan_restricted"),
                message=cap_err.get("message", "الخدمة غير متاحة وفق الباقة الحالية."),
                tool="create_patient",
            )
        emergency_block = await evaluate_assistant_emergency_block(self.db, tenant_id)
        if emergency_block:
            return AIQueryResponse(
                success=False,
                error=emergency_block[0],
                message=emergency_block[1],
                tool="create_patient",
            )
        rollout_err = await self.executor._rollout_error("create_patient")
        if rollout_err:
            return AIQueryResponse(
                success=False,
                error=rollout_err.get("error_code", "rollout_restricted"),
                message=rollout_err.get("message", "الميزة غير متاحة في مرحلة الإطلاق الحالية."),
                tool="create_patient",
            )

        await _bind_postgres_rls_context(self.db, tenant_id=int(tenant_id), user_id=int(user_id))
        assert req_fp is not None

        if scribe_mode:
            msg_text = (
                "📝 **وضع التوثيق (مسودة غير محفوظة):**\n"
                "⚠️ لا يمكن تسجيل مريض جديد أثناء تفعيل وضع التوثيق السريري. "
                "لتنفيذ الإجراء، اخرج من وضع التوثيق أولاً."
            )
            turn = await self._persist_durable_turn(
                conversation=active_conv,
                resolved_patient_id=None,
                text_input=text,
                outcome_type="answer",
                message_text=msg_text,
                tool_name="response",
                params={},
                tool_result=None,
                risk_level="SAFE",
                safe_error=None,
                suggestions=None,
                validated_client_refs=None,
                request_id=str(uuid.uuid4()),
                client_request_id=idempotency_key,
                run_client_req_id=req_run_id,
                req_fingerprint=req_fp,
                operation="ai_chat",
                has_patient_scope=False,
                dispatched=False,
                provider_excluded=True,
                extra_safe_data={
                    "action": "draft_created",
                    "status": "unsaved_draft",
                    "saved": False,
                    "approved": False,
                    "scribe_blocked": True,
                    "original_tool": "create_patient",
                },
            )
            return turn_result_to_ai_query_response(turn)

        intake = detector.extract_registration_fields(
            text,
            base_data=existing_params if active_collecting_draft is not None else None,
            allow_bare_dob=allow_bare_dob,
            allow_bare_age=allow_bare_age,
        )
        extracted_data = intake["extracted_data"]
        intake_warnings = list(intake["warnings"] or [])
        draft_params: Dict[str, Any] = {
            k: v for k, v in extracted_data.items() if v is not None and v != ""
        }

        from backend.services.assistant_actions_service import validate_action_target_and_authority

        validated_preview = await validate_action_target_and_authority(
            self.db,
            current_user=self.user,
            tenant_id=int(tenant_id),
            conv=active_conv,
            tool_name="create_patient",
            params=draft_params,
            patient_id=None,
            care_session_id=None,
            require_complete=False,
        )
        all_warnings: List[str] = []
        for w in intake_warnings + list(validated_preview.warnings):
            if w not in all_warnings:
                all_warnings.append(w)

        msg_text = build_patient_registration_turn_message(
            params=validated_preview.params,
            missing_fields=validated_preview.missing_fields,
            warnings=all_warnings,
            duplicate_candidates=validated_preview.duplicate_candidates,
        )

        turn = await self._persist_durable_turn(
            conversation=active_conv,
            resolved_patient_id=None,
            text_input=text,
            outcome_type="action_draft",
            message_text=msg_text,
            tool_name="response",
            params=validated_preview.params,
            tool_result=None,
            risk_level="CONFIRMATION_REQUIRED",
            safe_error=None,
            suggestions=None,
            validated_client_refs=None,
            request_id=str(uuid.uuid4()),
            client_request_id=idempotency_key,
            run_client_req_id=req_run_id,
            req_fingerprint=req_fp,
            operation="ai_chat",
            has_patient_scope=False,
            dispatched=False,
            provider_excluded=True,
            write_draft_spec={
                "tool_name": "create_patient",
                "params": validated_preview.params,
                "patient_id": None,
                "patient_name": validated_preview.params.get("patient_name"),
                "intake_warnings": intake_warnings,
                "supersede_draft_id": (
                    active_collecting_draft.id if active_collecting_draft is not None else None
                ),
                "expected_supersede_action_id": (
                    active_collecting_draft.action_id if active_collecting_draft is not None else None
                ),
                "expected_supersede_version": (
                    int(active_collecting_draft.version) if active_collecting_draft is not None else None
                ),
            },
            extra_safe_data={
                "_intent": (
                    "patient_registration_confirm"
                    if not validated_preview.missing_fields and not intake_warnings
                    else "patient_registration"
                ),
                "_collected": extracted_data,
            },
        )
        if turn.action_drafts:
            d0 = turn.action_drafts[0]
            state_manager.update_session(
                int(tenant_id),
                int(user_id),
                {
                    "pending_confirmation": {
                        "tool": d0.tool_name,
                        "params": d0.parameters,
                        "parent_reservation_id": None,
                        "patient_id": d0.patient_id,
                        "action_id": d0.action_id,
                        "draft_id": d0.draft_id,
                        "version": d0.version,
                    }
                },
            )
        return turn_result_to_ai_query_response(turn)

    def _detect_intent(self, text: str) -> Optional[AIQueryResponse]:
        """Use lightweight intent detector to bypass LLM."""
        from backend.ai.agent.intent_detector import get_intent_detector
        try:
            detector = get_intent_detector()
            detected = detector.detect(text)
            if detected and detected.skip_llm:
                if detected.intent == "patient_registration":
                    data = detected.extracted_data
                    warnings = list(getattr(detected, "warnings", None) or [])
                    missing_fields = list(getattr(detected, "missing_fields", None) or [])
                    msg = build_patient_registration_turn_message(
                        params=data,
                        missing_fields=missing_fields,
                        warnings=warnings,
                        duplicate_candidates=[],
                    )
                    if missing_fields or warnings:
                        return AIQueryResponse(
                            success=True,
                            tool="response",
                            message=msg,
                            data={
                                "_intent": "patient_registration",
                                "_collected": data,
                                "missing_fields": missing_fields,
                                "warnings": warnings,
                            },
                        )
                    return AIQueryResponse(
                        success=True,
                        tool="response",
                        message=msg,
                        data={
                            "_intent": "patient_registration_confirm",
                            "_collected": data,
                            "missing_fields": [],
                            "warnings": [],
                        },
                    )
        except Exception as e:
            logger.error(f"Intent detection error: {e}")
        return None

    async def _log_usage(
        self,
        query,
        response_data,
        ai_result,
        duration,
        trace_id,
        context,
        last_entity,
        scribe_mode=False,
    ):
        """Delegate legacy telemetry hook strictly to content-free diagnostic persistence."""
        _ = (query, context, last_entity)
        resp_dict = response_data if isinstance(response_data, dict) else {}
        ai_dict = ai_result if isinstance(ai_result, dict) else {}
        usage = ai_dict.get("usage") if isinstance(ai_dict.get("usage"), dict) else None
        raw_model = ai_dict.get("_model_used")
        dispatched = bool(raw_model or usage or ai_dict.get("_provider_dispatched"))
        if not dispatched:
            tokens_in: Optional[int] = 0
            tokens_out: Optional[int] = 0
            model_used: Optional[str] = None
        else:
            tokens_in = usage.get("prompt_tokens") if usage and isinstance(usage.get("prompt_tokens"), int) else None
            tokens_out = usage.get("completion_tokens") if usage and isinstance(usage.get("completion_tokens"), int) else None
            model_used = str(raw_model) if raw_model and str(raw_model) != "unknown" else None
        status = "SUCCESS" if resp_dict.get("success") else "FAILURE"
        error_type = resp_dict.get("error") if not resp_dict.get("success") else None
        await self._log_safe_diagnostic(
            trace_id=trace_id or str(uuid.uuid4()),
            intent=ai_dict.get("tool") or "chat",
            tool=resp_dict.get("tool"),
            model_used=model_used,
            execution_time_ms=int(duration or 0),
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            status=status,
            error_type=error_type,
            policy_check=error_type not in _POLICY_DENIAL_ERROR_CODES,
            scribe_mode=bool(scribe_mode),
        )
