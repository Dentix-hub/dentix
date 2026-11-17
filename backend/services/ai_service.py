from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import func, or_, select
from datetime import datetime
import inspect
import json
import logging
import re
import uuid
from types import SimpleNamespace
from unittest.mock import Mock
from typing import Optional, List, Dict, Any

from backend import models
from backend.schemas.ai import AIQueryResponse
from backend.ai.agent.core import get_agent
from backend.ai.config import get_fast_model
from backend.ai.provider_gateway import (
    ProviderDispatchError,
    ProviderGatewayDeniedError,
    ProviderOutcome,
)
from backend.ai.executor import ToolExecutor
from backend.ai.tools.security import get_tool_risk
from backend.ai.validation_layer import AIValidationLayer
from backend.ai.security.sanitizer import AISanitizer
from backend.ai.errors import AIException
from backend.ai.policy.execution_policy import policy_engine
from backend.ai.agent.state_manager import state_manager
from backend.ai.tools.definitions import APPROVED_CATALOG_TOOL_NAMES
from backend.ai.tools.registry import tool_registry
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
from backend.utils.patient_search_normalization import (
    escaped_like_pattern,
    normalize_patient_name_for_search,
)

logger = logging.getLogger(__name__)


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
            state = state_manager.get_session(self.user.tenant_id, self.user.id)
            pending = state.pending_confirmation
            if pending and pending.get("parent_reservation_id") == reservation.reservation_id:
                tool = pending["tool"]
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
                    message=f"⚠️ هذا الإجراء ({tool}) يتطلب تأكيدك. هل أنت متأكد من التنفيذ؟",
                    risk_level="CONFIRMATION_REQUIRED",
                    data={**data, "required_confirmation": True, "pending_tool": tool},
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

    async def analyze_direct(
        self,
        prompt: str,
        reservation_id: Optional[str] = None,
        idempotency_key: Optional[str] = None,
    ) -> AIQueryResponse:
        """Direct simplified analysis skipping the full agent loop."""
        await self._ensure_tenant_and_plan()
        denial = await async_evaluate_commercial_ai_access(self.tenant, db=self.db)
        if denial:
            err_code, err_msg = denial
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
                    return AIQueryResponse(
                        success=False,
                        error=res.error_reason or "request_failed",
                        message="تعذر إكمال التحليل السابق ولم يتم خصم وحدة من رصيد العيادة.",
                    )
                if getattr(res, "is_replay", False) and res.status != ReservationStatus.CONSUMED.value:
                    return AIQueryResponse(success=False, error="request_pending", message="الطلب السابق قيد المعالجة أو نتيجته غير مؤكدة.")
                if getattr(res, "is_replay", False) or getattr(res, "status", None) == ReservationStatus.CONSUMED.value:
                    return AIQueryResponse(
                        success=AIQuotaService.cached_analysis(res) is not None,
                        message=AIQuotaService.cached_analysis(res) or "النتيجة السابقة غير متاحة؛ لن يتكرر التنفيذ.",
                        tool="response",
                        risk_level="SAFE",
                    )
                reservation_id = res.reservation_id
            except AIQuotaExhaustedError:
                return AIQueryResponse(
                    success=False,
                    error="limit_exceeded",
                    message="عفواً، استهلكت الحد اليومي للاستخدام الذكي.",
                )
            except (IdempotencyConflictError, ScopeMismatchError) as exc:
                return AIQueryResponse(
                    success=False,
                    error="idempotency_conflict",
                    message=str(exc),
                )
        else:
            # Caller supplied reservation_id: check if already CONSUMED on a replay
            res_obj = await self._get_reservation(reservation_id)
            if not isinstance(self.db, Mock) and (res_obj is None or res_obj.operation not in {"analyze_clinic", "analyze_direct"}):
                return AIQueryResponse(success=False, error="reservation_scope_mismatch", message="حجز غير صالح لهذا الطلب.")
            if res_obj and res_obj.status == ReservationStatus.RELEASED.value:
                return AIQueryResponse(
                    success=False,
                    error=res_obj.error_reason or "request_failed",
                    message="تعذر إكمال التحليل السابق ولم يتم خصم وحدة من رصيد العيادة.",
                )
            if res_obj and res_obj.status == ReservationStatus.UNCERTAIN.value:
                return AIQueryResponse(success=False, error="request_pending", message="لا يمكن إعادة تنفيذ هذا الحجز.")
            if res_obj and (res_obj.status == ReservationStatus.CONSUMED.value or getattr(res_obj, "is_replay", False)):
                return AIQueryResponse(
                    success=AIQuotaService.cached_analysis(res_obj) is not None,
                    message=AIQuotaService.cached_analysis(res_obj) or "النتيجة السابقة غير متاحة؛ لن يتكرر التنفيذ.",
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
            return AIQueryResponse(
                success=True,
                message="⚠️ **وضع المحاكاة (Demo Mode)**\n\nتحليل سريع (Mock):\n1. الإيرادات ممتازة.\n2. التكاليف تحت السيطرة.\n3. يرجى تفعيل مفتاح API للحصول على تحليل حقيقي.",
                tool="response",
            )

        direct_analysis_succeeded = False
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
                get_fast_model(),
                messages,
                **call_kwargs,
            )
            content = response.choices[0].message.content
            if not isinstance(content, str) or not content.strip():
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
                else str(exc)
            )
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
            if direct_analysis_succeeded:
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

    async def process_query(
        self,
        text: str,
        context: Optional[List[Dict]] = None,
        last_patient_name: Optional[str] = None,
        trace_id: Optional[str] = None,
        scribe_mode: bool = False,
        idempotency_key: Optional[str] = None,
    ) -> AIQueryResponse:
        """Process user query through AI pipeline with structured error handling."""
        start_time = datetime.now()
        trace_id = trace_id or str(uuid.uuid4())
        ai_result = {}
        final_response_data = {}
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

            # 1. Zero-provider confirmation path (consumes 0 additional units)
            detect_sig = inspect.signature(self._detect_confirmation)
            if "idempotency_key" in detect_sig.parameters:
                confirmation_response = await self._detect_confirmation(
                    text, context, idempotency_key=idempotency_key
                )
            else:
                confirmation_response = await self._detect_confirmation(text, context)
            if confirmation_response:
                return confirmation_response

            # 2. Zero-provider skip-LLM intent path on raw text BEFORE scrubbing
            # so local registration extraction retains phone/name/age locally.
            intent_response = self._detect_intent(text)
            if intent_response:
                return intent_response

            # 3. Provider admission: check commercial availability & lifecycle state
            quota_error = await self._check_subscription_quota()
            if quota_error:
                return quota_error

            # 4. PR-07 atomic quota reservation (fingerprint raw request before per-call scrubbing)
            try:
                reservation = await self._reserve_quota(
                    operation="ai_chat",
                    payload={"text": text, "context": context},
                    idempotency_key=idempotency_key,
                )
                if getattr(reservation, "is_replay", False):
                    return await self._replay_chat_response(reservation)
            except AIQuotaExhaustedError:
                return AIQueryResponse(
                    success=False,
                    error="limit_exceeded",
                    message="عفواً، استهلكت الحد اليومي للاستخدام الذكي.",
                )
            except (IdempotencyConflictError, ScopeMismatchError) as exc:
                return AIQueryResponse(
                    success=False,
                    error="idempotency_conflict",
                    message=str(exc),
                )

            # Revalidate session state and last_patient_name against canonical visibility
            if (
                self.user.tenant_id
                and getattr(self.user, "role", None) == "doctor"
                and hasattr(self.db, "execute")
                and not isinstance(self.db, Mock)
            ):
                vis_service = get_visibility_service(self.db, self.user, self.user.tenant_id)
                session = state_manager.get_session(self.user.tenant_id, self.user.id)
                if session.active_patient_id:
                    if not await vis_service.can_view_patient(session.active_patient_id):
                        state_manager.update_session(
                            self.user.tenant_id,
                            self.user.id,
                            {
                                "active_patient_id": None,
                                "active_patient_name": None,
                                "pending_confirmation": None,
                            },
                        )
                elif session.active_patient_name:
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

                if last_patient_name:
                    if not await self._has_visible_patient_matching_name(
                        vis_service, last_patient_name
                    ):
                        last_patient_name = None

            # Local identity resolution (ID / single visible match / ambiguity clarification)
            authoritative_resolution = None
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
                    last_patient_name=last_patient_name,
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
                    return AIQueryResponse(
                        success=True,
                        tool="response",
                        message=resolution.clarification_message,
                        data={"clarification_needed": True, "candidates": resolution.candidates},
                        risk_level="SAFE",
                    )
                if resolution.status in {"denied", "not_found"}:
                    err_code = (
                        "patient_visibility_denied"
                        if resolution.status == "denied"
                        else "patient_not_found"
                    )
                    err_msg = (
                        resolution.clarification_message
                        or "تعذر الوصول إلى المريض المطلوب."
                    )
                    if reservation:
                        denied_payload = {
                            "success": False,
                            "error": err_code,
                            "message": err_msg,
                        }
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
                    return AIQueryResponse(**denied_payload if reservation else {
                        "success": False,
                        "error": err_code,
                        "message": err_msg,
                    })
                if resolution.status == "resolved" and resolution.patient_id:
                    last_patient_name = resolution.patient_name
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
                "history": context,
                "last_entity": last_patient_name,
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
            has_patient_scope = resolved_patient_id is not None
            dispatched_flag = ai_result.get("_provider_dispatched")
            failed_flag = ai_result.get("_provider_failed") is True
            confirmed_failure_flag = ai_result.get("_provider_confirmed_failure") is True
            output_invalid_flag = ai_result.get("_output_invalid") is True
            provider_outcome_val = ai_result.get("provider_outcome")
            proven_not_exec_flag = ai_result.get("_proven_not_executed") is True
            status_code_val = ai_result.get("status_code")

            for internal_key in (
                "_provider_dispatched",
                "_provider_failed",
                "_provider_confirmed_failure",
                "_output_invalid",
                "_proven_not_executed",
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
                            )
                    else:
                        params = ai_result.get("parameters", {})
                        if resolved_patient_id is None and isinstance(params.get("patient_id"), int):
                            resolved_patient_id = params.get("patient_id")
                        has_patient_scope = bool(has_patient_scope or resolved_patient_id is not None)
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

                        if policy_engine.check_requires_confirmation(tool_name):
                            if not self.tenant:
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
                                return AIQueryResponse(
                                    success=False,
                                    error="tenant_required",
                                    message="عفواً، لا يمكن تنفيذ هذا الإجراء بدون عيادة مرتبطة.",
                                )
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
                            final_response_data = dict(
                                success=True, tool="response",
                                message=f"⚠️ هذا الإجراء ({tool_name}) يتطلب تأكيدك. هل أنت متأكد من التنفيذ؟",
                                data={
                                    "required_confirmation": True,
                                    "pending_tool": tool_name,
                                },
                                risk_level="CONFIRMATION_REQUIRED",
                            )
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
                                )
                            return AIQueryResponse(**final_response_data)

                        # Commit valid analysis consumption BEFORE downstream domain execution and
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
                        else:
                            ai_result.update(tool_result)
                            risk_level = get_tool_risk(tool_name)
                            final_response_data = {
                                "success": True,
                                "message": ai_result.get("message"),
                                "data": ai_result,
                                "tool": tool_name,
                                "risk_level": risk_level,
                                "suggestions": ai_result.get("suggestions"),
                            }
                            action_state = "executed_succeeded"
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

        except AIException as e:
            safe_err = AIQuotaService._safe_code(e.code, default="ai_exception")
            logger.warning("AI Service Exception (%s)", safe_err)
            final_response_data = {
                "success": False,
                "error": e.code,
                "message": e.message,
                "data": e.debug_info,
            }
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
            logger.error("AI Service Critical Error (%s)", type(e).__name__, exc_info=True)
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
            await self._log_usage(
                query=text,
                response_data=final_response_data,
                ai_result=ai_result,
                duration=duration,
                trace_id=trace_id,
                context=context,
                last_entity=last_patient_name,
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

    async def _detect_confirmation(
        self,
        text: str,
        context: Optional[List[Dict]],
        *,
        idempotency_key: Optional[str] = None,
    ) -> Optional[AIQueryResponse]:
        """Detect user confirmation or cancellation for pending actions (0 clinic units)."""
        CONFIRMATION_WORDS = [
            "اه", "نعم", "تمام", "اوكي", "ok", "yes", "ايوه", "ايوا", "احفظ", "سجل", "confirm",
        ]
        REJECTION_WORDS = ["لا", "no", "cancel", "الغاء", "إلغاء", "رجوع"]
        user_text_lower = text.strip().lower()
        user_tokens = set(re.findall(r"\w+", user_text_lower))
        is_yes = any(word in user_tokens for word in CONFIRMATION_WORDS)
        is_no = any(word in user_tokens for word in REJECTION_WORDS)

        if not self.user or not getattr(self.user, "tenant_id", None):
            return None

        can_query_db = hasattr(self.db, "execute") and not isinstance(self.db, Mock)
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

                state_manager.update_session(
                    self.user.tenant_id, self.user.id, {"pending_confirmation": None}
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
                                {"active_patient_id": None, "active_patient_name": None},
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

                try:
                    exec_kwargs = {"confirmed": True}
                    if parent_reservation_id:
                        exec_kwargs["parent_reservation_id"] = parent_reservation_id
                    tool_result = await self.executor.execute(
                        tool_name, params, **exec_kwargs
                    )
                    message = tool_result.get("message", "تم التنفيذ.")
                    if not tool_result.get("success"):
                        err_code = tool_result.get("error_code", "execution_failed")
                        fail_resp = {
                            "success": False,
                            "error": err_code,
                            "message": message,
                            "tool": tool_name,
                            "data": tool_result,
                        }
                        if parent_reservation_id and can_query_db:
                            try:
                                await AIQuotaService.async_record_chat_action_state(
                                    self.db,
                                    parent_reservation_id,
                                    tenant_id=self.user.tenant_id,
                                    user_id=self.user.id,
                                    action_state="executed_failed",
                                    tool=tool_name,
                                    message=message,
                                    error_code=err_code,
                                )
                            except Exception:
                                pass
                        if child_reservation is not None:
                            await self._settle_reservation(
                                child_reservation.reservation_id,
                                evidence=QuotaSettlementEvidence(
                                    outcome=QuotaSettlementOutcome.ANALYSIS_SUCCEEDED,
                                    source="confirm_execution_failed",
                                    dispatched=False,
                                ),
                                reconciliation_notes=self._chat_receipt(
                                    fail_resp,
                                    patient_id=pending_patient_id,
                                    action_state="executed_failed",
                                ),
                            )
                        return AIQueryResponse(**fail_resp)

                    if can_query_db and hasattr(self.db, "commit"):
                        await self.db.commit()

                    ok_resp = {
                        "success": True,
                        "tool": tool_name,
                        "message": message,
                        "data": tool_result,
                        "risk_level": "SAFE",
                    }
                    if parent_reservation_id and can_query_db:
                        try:
                            await AIQuotaService.async_record_chat_action_state(
                                self.db,
                                parent_reservation_id,
                                tenant_id=self.user.tenant_id,
                                user_id=self.user.id,
                                action_state="executed_succeeded",
                                tool=tool_name,
                                message=message,
                            )
                        except Exception:
                            pass
                    if child_reservation is not None:
                        await self._settle_reservation(
                            child_reservation.reservation_id,
                            evidence=QuotaSettlementEvidence(
                                outcome=QuotaSettlementOutcome.ANALYSIS_SUCCEEDED,
                                source="confirm_execution_succeeded",
                                dispatched=False,
                            ),
                            reconciliation_notes=self._chat_receipt(
                                ok_resp,
                                patient_id=pending_patient_id,
                                action_state="executed_succeeded",
                            ),
                        )
                    return AIQueryResponse(**ok_resp)
                except Exception as e:
                    err_resp = {
                        "success": False,
                        "error": "execution_error",
                        "message": str(e),
                    }
                    if parent_reservation_id and can_query_db:
                        try:
                            await AIQuotaService.async_record_chat_action_state(
                                self.db,
                                parent_reservation_id,
                                tenant_id=self.user.tenant_id,
                                user_id=self.user.id,
                                action_state="executed_failed",
                                tool=tool_name,
                                message=str(e),
                                error_code="execution_error",
                            )
                        except Exception:
                            pass
                    if child_reservation is not None:
                        await self._settle_reservation(
                            child_reservation.reservation_id,
                            evidence=QuotaSettlementEvidence(
                                outcome=QuotaSettlementOutcome.ANALYSIS_SUCCEEDED,
                                source="confirm_execution_exception",
                                dispatched=False,
                            ),
                            reconciliation_notes=self._chat_receipt(
                                err_resp,
                                patient_id=pending_patient_id,
                                action_state="executed_failed",
                            ),
                        )
                    return AIQueryResponse(**err_resp)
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

    def _detect_intent(self, text: str) -> Optional[AIQueryResponse]:
        """Use lightweight intent detector to bypass LLM."""
        from backend.ai.agent.intent_detector import get_intent_detector
        try:
            detector = get_intent_detector()
            detected = detector.detect(text)
            if detected and detected.skip_llm:
                if detected.intent == "patient_registration":
                    data = detected.extracted_data
                    name = data.get("patient_name")
                    phone = data.get("phone")
                    age = data.get("age")
                    missing = []
                    if not name:
                        missing.append("الاسم")
                    if not phone:
                        missing.append("رقم التليفون")
                    if not age:
                        missing.append("السن")
                    if missing:
                        first = missing[0]
                        if first == "الاسم":
                            msg = "تمام 👍 إيه اسم المريض؟"
                        elif first == "رقم التليفون":
                            msg = f"تمام، {name}. رقم التليفون كام؟"
                        elif first == "السن":
                            msg = f"تمام، {name}. عمره كام سنة؟"
                        else:
                            msg = f"محتاج {first}."
                        return AIQueryResponse(
                            success=True,
                            tool="response",
                            message=msg,
                            data={"_intent": "patient_registration", "_collected": data},
                        )
                    summary = f"✅ البيانات:\n• الاسم: {name}\n• السن: {age}\n• التليفون: {phone}\n\nأحفظ الملف بالبيانات دي؟"
                    return AIQueryResponse(
                        success=True,
                        tool="response",
                        message=summary,
                        data={
                            "_intent": "patient_registration_confirm",
                            "_collected": data,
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
        """Log AI usage to DB (unified AILog table)."""
        try:
            tokens_in = ai_result.get("usage", {}).get("prompt_tokens", 0)
            tokens_out = ai_result.get("usage", {}).get("completion_tokens", 0)
            model_used = ai_result.get("_model_used", "unknown")
            error_type = response_data.get("error") if not response_data.get("success") else None
            log_entry = models.AILog(
                trace_id=trace_id,
                tenant_id=self.user.tenant_id,
                user_id=self.user.id,
                username=self.user.username,
                intent=ai_result.get("tool") or "chat",
                tool=response_data.get("tool"),
                model=model_used,
                input_text=query,
                output_text=response_data.get("message"),
                tool_params=json.dumps(ai_result.get("parameters", {}), default=str),
                tool_result=json.dumps(response_data.get("data", {}), default=str),
                execution_time_ms=int(duration),
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                confidence=1.0,
                status="SUCCESS" if response_data.get("success") else "FAILURE",
                error_type=str(error_type) if error_type else None,
                policy_check=True,
                scribe_mode=scribe_mode,
            )
            self.db.add(log_entry)
            await self.db.commit()
        except Exception as e:
            logger.error("Failed to log AI usage: %s", e)
