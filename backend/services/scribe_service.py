import logging
import json
from typing import Dict, Any, List, Optional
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
from backend.services.ai_egress_policy import prepare_ai_messages
from backend.services.commercial_ai_guard import evaluate_commercial_ai_access
from backend.services.ai_quota_service import (
    AIQuotaService,
    QuotaSettlementEvidence,
    QuotaSettlementOutcome,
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
        # 1. AI Egress & PHI protection check
        messages = prepare_ai_messages(
            [
                {"role": "system", "content": self.SYSTEM_PROMPT},
                {"role": "user", "content": text},
            ],
            tenant_id=tenant_id,
        )

        reservation = None
        if tenant_id is not None:
            if session is not None:
                tenant = session.get(models.Tenant, tenant_id)
                denial = evaluate_commercial_ai_access(tenant, db_session=session)
                if denial:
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
            else:
                with isolated_accounting_session(tenant_id=tenant_id) as acct_session:
                    tenant = acct_session.get(models.Tenant, tenant_id)
                    denial = evaluate_commercial_ai_access(tenant, db_session=acct_session)
                    if denial:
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

        if reservation is not None and getattr(reservation, "is_replay", False):
            if reservation.status == ReservationStatus.CONSUMED.value:
                try:
                    cached = json.loads(reservation.reconciliation_notes or "null")
                    if isinstance(cached, dict) and cached.get("kind") == "scribe_result_v1" and isinstance(cached.get("procedures"), list):
                        return cached["procedures"]
                except (ValueError, TypeError):
                    pass
                raise ValueError("request_already_processed")
            if reservation.status == ReservationStatus.RELEASED.value:
                raise ValueError("request_released")
            # Re-execution is unsafe even when a previous provider result was lost.
            raise ValueError("request_pending")

        reservation_id = getattr(reservation, "reservation_id", None)
        self.last_provider_result = None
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
            parsed = result.parsed_json if isinstance(result.parsed_json, dict) else None
            procedures = parsed.get("procedures") if parsed is not None else None
            if not isinstance(procedures, list) or not all(isinstance(p, dict) for p in procedures):
                if reservation:
                    try:
                        self._settle_reservation(
                            reservation.reservation_id,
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
                            error_reason="Scribe provider response 'procedures' must be a list of objects.",
                        )
                    except Exception:
                        pass
                raise ValueError("Scribe provider response 'procedures' must be a list.")

            if reservation:
                self._settle_reservation(
                    reservation.reservation_id,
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

            return procedures

        except ProviderGatewayDeniedError as exc:
            self.last_provider_result = exc.result
            if reservation:
                reason = exc.result.error_code or "provider_denied"
                try:
                    self._settle_reservation(
                        reservation.reservation_id,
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
                        error_reason=reason,
                    )
                except Exception:
                    pass
            raise

        except ProviderDispatchError as exc:
            self.last_provider_result = exc.result
            logger.error(
                "Scribe provider dispatch error (%s/%s)",
                exc.result.outcome.value,
                exc.result.error_code or type(exc).__name__,
            )
            if reservation:
                try:
                    self._settle_reservation(
                        reservation.reservation_id,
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
                        error_reason=exc.result.error_message or exc.result.error_code or str(exc),
                    )
                except Exception:
                    pass
            raise

        except ValueError:
            raise

        except Exception as e:
            if isinstance(e, ProviderGatewayError):
                self.last_provider_result = e.result
            logger.error("Scribe LLM Error: %s", e, exc_info=True)
            if reservation:
                try:
                    self._settle_reservation(
                        reservation.reservation_id,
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
                        error_reason=str(e),
                    )
                except Exception:
                    pass
            raise e
