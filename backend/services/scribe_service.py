import logging
import json
import time
import uuid
from typing import Dict, Any, List, Optional
from sqlalchemy import text
from sqlalchemy.orm import Session
from backend import models
from backend.ai.config import get_complex_model
from backend.ai.provider_gateway import (
    ProviderDispatchError,
    ProviderGatewayDeniedError,
    ProviderGatewayError,
    ProviderOutcome,
    ProviderRequest,
    ProviderResult,
    get_provider_gateway,
)
from backend.services.ai_egress_policy import AIEgressDenied, prepare_ai_messages
from backend.services.commercial_ai_guard import evaluate_commercial_ai_access
from backend.services.ai_quota_service import (
    AIQuotaExhaustedError,
    AIQuotaService,
    IdempotencyConflictError,
    QuotaSettlementEvidence,
    QuotaSettlementOutcome,
    ScopeMismatchError,
    isolated_accounting_session,
)
from backend.models.ai_accounting import ReservationStatus

logger = logging.getLogger(__name__)


class ScribeService:
    """
    Handles Medical Dictation Analysis using LLMs (Groq).
    """

    SYSTEM_PROMPT = """You are an expert AI Dental Scribe for "Smart Dent Clinic". Your task is to extract dental procedures and diagnoses from unstructured natural language and convert them into a strict JSON format.

OUTPUT FORMAT:
Return a SINGLE JSON object containing a list called "procedures".
{
  "procedures": [
    {
      "tooth_fdi": integer,        // ISO 3950 (FDI).
      "diagnosis": string,         // e.g., "Caries".
      "treatment": string,         // e.g., "Restoration".
      "surfaces": string,          // e.g., "MOD".
      "status": string             // "planned" or "completed".
    }
  ]
}

RULES:
1. Parse Arabic/English/Franco.
2. Convert Universal/Quadrants to FDI.
3. Default status is "completed".
"""

    def __init__(self):
        self.client = None
        self.gateway = get_provider_gateway()
        self.last_provider_result: Optional[ProviderResult] = None
        self.system_bind: Any = None

    @staticmethod
    def _record_safe_diagnostic(
        *,
        tenant_id: int | None,
        user_id: int | None,
        session: Any,
        status: str,
        error_type: str | None,
        model_used: str | None,
        tokens_in: int | None,
        tokens_out: int | None,
        execution_time_ms: int,
        policy_check: bool,
        trace_id: str,
    ) -> None:
        """Persist bounded, content-free Scribe diagnostic metadata in an isolated transaction."""
        if tenant_id is None:
            return
        safe_error = (
            AIQuotaService._safe_code(error_type, default="scribe_error")
            if error_type is not None
            else None
        )
        entry_kwargs = dict(
            trace_id=trace_id[:50],
            tenant_id=tenant_id,
            user_id=user_id,
            intent="scribe",
            tool="parse_medical_dictation",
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
            status=status,
            error_type=safe_error[:50] if safe_error else None,
            error_details=None,
            policy_check=policy_check,
            scribe_mode=True,
        )
        try:
            if session is not None and hasattr(session, "get_bind"):
                bind = session.get_bind()
                with Session(bind=bind, expire_on_commit=False) as diag_sess:
                    if getattr(bind, "dialect", None) and bind.dialect.name == "postgresql":
                        diag_sess.execute(
                            text("SELECT set_config('rls.tenant_id', :tid, true)"),
                            {"tid": str(tenant_id)},
                        )
                    diag_sess.add(models.AILog(**entry_kwargs))
                    diag_sess.commit()
            else:
                with isolated_accounting_session(tenant_id=tenant_id) as diag_sess:
                    diag_sess.add(models.AILog(**entry_kwargs))
                    diag_sess.commit()
        except Exception as exc:
            logger.warning("Failed to persist safe Scribe diagnostic (%s)", type(exc).__name__)

    @staticmethod
    def _settle_reservation(
        reservation_id: str,
        *,
        tenant_id: int | None,
        user_id: int | None,
        session: Any,
        evidence: QuotaSettlementEvidence,
        error_reason: str | None = None,
        reconciliation_notes: str | None = None,
    ) -> None:
        if session is not None:
            try:
                if (
                    tenant_id is not None
                    and hasattr(session, "execute")
                    and session.get_bind().dialect.name == "postgresql"
                ):
                    session.execute(
                        text("SELECT set_config('rls.tenant_id', :tid, true)"),
                        {"tid": str(tenant_id)},
                    )
            except Exception:
                pass
            AIQuotaService.settle_reservation(
                session,
                reservation_id=reservation_id,
                evidence=evidence,
                error_reason=error_reason,
                reconciliation_notes=reconciliation_notes,
                tenant_id=tenant_id,
                user_id=user_id,
            )
        else:
            with isolated_accounting_session(tenant_id=tenant_id) as acct_session:
                AIQuotaService.settle_reservation(
                    acct_session,
                    reservation_id=reservation_id,
                    evidence=evidence,
                    error_reason=error_reason,
                    reconciliation_notes=reconciliation_notes,
                    tenant_id=tenant_id,
                    user_id=user_id,
                )

    def analyze_dictation(
        self,
        text: str,
        *,
        tenant_id: int | None = None,
        user_id: int | None = None,
        parent_reservation_id: str | None = None,
        idempotency_key: str | None = None,
        session: Any = None,
    ) -> List[Dict[str, Any]]:
        """Parse text into structured dental procedures with commercial admission and accounting."""
        t0 = time.monotonic()
        trace_id = str(uuid.uuid4())
        diag_status = "FAILURE"
        diag_error: Optional[str] = None
        diag_model: Optional[str] = None
        diag_tokens_in: Optional[int] = 0
        diag_tokens_out: Optional[int] = 0
        diag_policy_check = True
        reservation_id: Optional[str] = None
        reservation_is_replay = False
        reservation_status: Optional[str] = None
        reservation_notes: Optional[str] = None
        self.last_provider_result = None

        try:
            # 1. AI Egress & PHI protection check
            try:
                messages = prepare_ai_messages(
                    [
                        {"role": "system", "content": self.SYSTEM_PROMPT},
                        {"role": "user", "content": text},
                    ],
                    tenant_id=tenant_id,
                )
            except AIEgressDenied:
                diag_error = "ai_egress_denied"
                diag_policy_check = False
                raise

            if tenant_id is not None:
                try:
                    if session is not None:
                        tenant = session.get(models.Tenant, tenant_id)
                        denial = evaluate_commercial_ai_access(tenant, db_session=session)
                        if denial:
                            diag_error = denial[0]
                            diag_policy_check = False
                            raise ValueError(f"commercial_denied: {denial[0]}")
                        reservation = AIQuotaService.reserve_quota(
                            session,
                            tenant_id=tenant_id,
                            user_id=user_id,
                            operation="scribe",
                            payload=text,
                            idempotency_key=idempotency_key,
                            parent_reservation_id=parent_reservation_id,
                        )
                        if reservation is not None:
                            try:
                                if (
                                    hasattr(session, "execute")
                                    and session.get_bind().dialect.name == "postgresql"
                                ):
                                    session.execute(
                                        text("SELECT set_config('rls.tenant_id', :tid, true)"),
                                        {"tid": str(tenant_id)},
                                    )
                            except Exception:
                                pass
                            reservation_id = reservation.reservation_id
                            reservation_is_replay = bool(getattr(reservation, "is_replay", False))
                            reservation_status = reservation.status
                            reservation_notes = reservation.reconciliation_notes
                    else:
                        with isolated_accounting_session(tenant_id=tenant_id) as acct_session:
                            tenant = acct_session.get(models.Tenant, tenant_id)
                            denial = evaluate_commercial_ai_access(tenant, db_session=acct_session)
                            if denial:
                                diag_error = denial[0]
                                diag_policy_check = False
                                raise ValueError(f"commercial_denied: {denial[0]}")
                            reservation = AIQuotaService.reserve_quota(
                                acct_session,
                                tenant_id=tenant_id,
                                user_id=user_id,
                                operation="scribe",
                                payload=text,
                                idempotency_key=idempotency_key,
                                parent_reservation_id=parent_reservation_id,
                            )
                            if reservation is not None:
                                reservation_id = reservation.reservation_id
                                reservation_is_replay = bool(getattr(reservation, "is_replay", False))
                                reservation_status = reservation.status
                                reservation_notes = reservation.reconciliation_notes
                except AIQuotaExhaustedError:
                    diag_error = "limit_exceeded"
                    diag_policy_check = False
                    raise
                except (IdempotencyConflictError, ScopeMismatchError):
                    diag_error = "idempotency_conflict"
                    raise

            if reservation_is_replay:
                if reservation_status == ReservationStatus.CONSUMED.value:
                    try:
                        cached = json.loads(reservation_notes or "null")
                        if (
                            isinstance(cached, dict)
                            and cached.get("kind") == "scribe_result_v1"
                            and isinstance(cached.get("procedures"), list)
                        ):
                            diag_status = "SUCCESS"
                            return cached["procedures"]
                    except (ValueError, TypeError):
                        pass
                    diag_error = "result_unavailable"
                    raise ValueError("request_already_processed")
                if reservation_status == ReservationStatus.RELEASED.value:
                    diag_error = "request_released"
                    raise ValueError("request_released")
                # Re-execution is unsafe even when a previous provider result was lost.
                diag_error = "request_pending"
                raise ValueError("request_pending")
            request = ProviderRequest(
                messages=messages,
                model=get_complex_model(),
                scope="scribe",
                tenant_id=tenant_id,
                user_id=user_id,
                ai_reservation_id=reservation_id,
                client_request_id=idempotency_key,
                app_bind=session,
                system_bind=getattr(self, "system_bind", None),
                temperature=0.0,
                response_format={"type": "json_object"},
                expect_json=True,
                endpoint=self.gateway.default_endpoint,
                timeout_seconds=self.gateway.default_timeout_seconds,
            )

            try:
                result = self.gateway.invoke_sync(request, transport_client=self.client)
                self.last_provider_result = result
                if result.dispatched:
                    diag_model = result.model or request.model
                    if result.usage is not None:
                        diag_tokens_in = result.usage.prompt_tokens
                        diag_tokens_out = result.usage.completion_tokens
                    else:
                        diag_tokens_in = None
                        diag_tokens_out = None
                parsed = result.parsed_json if isinstance(result.parsed_json, dict) else None
                procedures = parsed.get("procedures") if parsed is not None else None
                if not isinstance(procedures, list) or not all(isinstance(p, dict) for p in procedures):
                    diag_error = "invalid_scribe_output"
                    if reservation_id:
                        try:
                            self._settle_reservation(
                                reservation_id,
                                tenant_id=tenant_id,
                                user_id=user_id,
                                session=session,
                                evidence=QuotaSettlementEvidence(
                                    outcome=QuotaSettlementOutcome.CONFIRMED_FAILURE_NO_RESULT,
                                    source="scribe_validation",
                                    provider_outcome=ProviderOutcome.SUCCEEDED.value,
                                    error_code="invalid_scribe_output",
                                    dispatched=True,
                                ),
                                error_reason="invalid_scribe_output",
                            )
                        except Exception:
                            pass
                    raise ValueError("Scribe provider response 'procedures' must be a list.")

                if reservation_id:
                    self._settle_reservation(
                        reservation_id,
                        tenant_id=tenant_id,
                        user_id=user_id,
                        session=session,
                        evidence=AIQuotaService.evidence_from_provider_outcome(
                            result.outcome,
                            dispatched=result.dispatched,
                            source="scribe_gateway",
                        ),
                        reconciliation_notes=json.dumps({"kind": "scribe_result_v1", "procedures": procedures}),
                    )

                diag_status = "SUCCESS"
                return procedures

            except ProviderGatewayDeniedError as exc:
                self.last_provider_result = exc.result
                diag_error = exc.result.error_code or "provider_denied"
                diag_policy_check = diag_error != "ai_egress_denied"
                diag_tokens_in = 0 if not exc.result.dispatched else None
                diag_tokens_out = 0 if not exc.result.dispatched else None
                diag_model = (exc.result.model or request.model) if exc.result.dispatched else None
                if reservation_id:
                    try:
                        self._settle_reservation(
                            reservation_id,
                            tenant_id=tenant_id,
                            user_id=user_id,
                            session=session,
                            evidence=AIQuotaService.evidence_from_provider_outcome(
                                exc.result.outcome,
                                error_code=exc.result.error_code,
                                status_code=exc.result.status_code,
                                dispatched=exc.result.dispatched,
                                proven_not_executed=exc.result.proven_not_executed,
                                source="scribe_gateway_denied",
                            ),
                            error_reason=diag_error,
                        )
                    except Exception:
                        pass
                raise

            except ProviderDispatchError as exc:
                self.last_provider_result = exc.result
                diag_error = exc.result.error_code or "provider_dispatch_error"
                diag_status = (
                    "UNCERTAIN"
                    if exc.result.outcome == ProviderOutcome.MAYBE_DISPATCHED
                    else "FAILURE"
                )
                if exc.result.dispatched:
                    diag_model = exc.result.model or request.model
                    if exc.result.usage is not None:
                        diag_tokens_in = exc.result.usage.prompt_tokens
                        diag_tokens_out = exc.result.usage.completion_tokens
                    else:
                        diag_tokens_in = None
                        diag_tokens_out = None
                else:
                    diag_model = None
                    diag_tokens_in = 0
                    diag_tokens_out = 0
                logger.error(
                    "Scribe provider dispatch error (%s/%s)",
                    exc.result.outcome.value,
                    diag_error,
                )
                if reservation_id:
                    try:
                        self._settle_reservation(
                            reservation_id,
                            tenant_id=tenant_id,
                            user_id=user_id,
                            session=session,
                            evidence=AIQuotaService.evidence_from_provider_outcome(
                                exc.result.outcome,
                                error_code=exc.result.error_code,
                                status_code=exc.result.status_code,
                                dispatched=exc.result.dispatched,
                                proven_not_executed=exc.result.proven_not_executed,
                                source="scribe_gateway_dispatch",
                            ),
                            error_reason=diag_error,
                        )
                    except Exception:
                        pass
                raise

            except ValueError:
                if diag_error is None:
                    diag_error = "validation_error"
                raise

            except Exception as e:
                if isinstance(e, ProviderGatewayError):
                    self.last_provider_result = e.result
                diag_status = "UNCERTAIN"
                diag_error = "scribe_error"
                diag_model = request.model
                diag_tokens_in = None
                diag_tokens_out = None
                logger.error("Scribe LLM Error (%s)", type(e).__name__)
                if reservation_id:
                    try:
                        self._settle_reservation(
                            reservation_id,
                            tenant_id=tenant_id,
                            user_id=user_id,
                            session=session,
                            evidence=QuotaSettlementEvidence(
                                outcome=QuotaSettlementOutcome.DISPATCH_UNCERTAIN,
                                source="scribe_exception",
                                provider_outcome=ProviderOutcome.MAYBE_DISPATCHED.value,
                                error_code=type(e).__name__,
                                dispatched=True,
                            ),
                            error_reason="scribe_error",
                        )
                    except Exception:
                        pass
                raise e
        finally:
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            self._record_safe_diagnostic(
                tenant_id=tenant_id,
                user_id=user_id,
                session=session,
                status=diag_status,
                error_type=diag_error,
                model_used=diag_model,
                tokens_in=diag_tokens_in,
                tokens_out=diag_tokens_out,
                execution_time_ms=elapsed_ms,
                policy_check=diag_policy_check,
                trace_id=trace_id,
            )
