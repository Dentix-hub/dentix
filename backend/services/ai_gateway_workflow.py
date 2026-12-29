"""Deterministic Fake AI Gateway draft workflow (PR-20 / T-066, T-067).

Exercises Arabic-Indic file resolution ("٢٠٠"), draft patching, cancellation
without refunding consumed AI quota, duplicate confirmation idempotency via
FinancialIntentService, and pre-reservation entitlement/quota denial with zero
reservation or release side effects.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict, Optional
import uuid

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from sqlalchemy.orm import Session, selectinload

from backend import models
from backend.core.commercial_registry import CapabilityKey
from backend.core.money import as_decimal, quantize_money
from backend.models.ai_accounting import ReservationStatus
from backend.services.ai_quota_service import AIQuotaService
from backend.services.entitlement_service import EntitlementService
from backend.services.financial_intent_service import (
    FinancialIntentError,
    FinancialIntentService,
    raise_reconciliation_missing,
    require_exact_money_match,
    require_optional_money_match,
    require_optional_positive_int_match,
    require_positive_int_ref,
)
from backend.services.patient_identity_service import (
    resolve_patient_by_file_number,
    verify_patient_identity,
)


class PreReservationDeniedError(Exception):
    """Raised when entitlement/quota denies a request BEFORE reserving quota."""

    def __init__(self, denial: Dict[str, Any]) -> None:
        self.denial = denial
        super().__init__(denial.get("reason", "pre_reservation_denied"))


class DraftWorkflowError(ValueError):
    """Domain error for draft state/lookup violations."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


@dataclass
class PaymentDraftRecord:
    draft_id: str
    tenant_id: int
    actor_id: int
    patient_id: int
    expected_clinic_file_number: int
    amount: Decimal
    notes: Optional[str]
    reservation_id: str
    status: str = "pending_confirmation"  # pending_confirmation | confirmed | cancelled
    payment_id: Optional[int] = None
    confirm_count: int = 0
    restore_epoch: Optional[int] = None
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc).replace(tzinfo=None))


class FakeAIGateway:
    """Offline deterministic AI gateway for tests (zero network calls)."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def parse_payment_intent(self, *, raw_file_number: str | int, amount: Decimal | str | float, notes: str | None = None) -> dict[str, Any]:
        req = {
            "raw_file_number": str(raw_file_number),
            "amount": str(quantize_money(as_decimal(amount))),
            "notes": notes,
        }
        self.calls.append(req)
        return req


class AIDraftWorkflowService:
    """Orchestrates draft propose/patch/cancel/confirm with strict identity and quota invariants."""

    def __init__(
        self,
        db: AsyncSession,
        tenant_id: int,
        *,
        gateway: Optional[FakeAIGateway] = None,
    ) -> None:
        self.db = db
        self.tenant_id = tenant_id
        self.gateway = gateway or FakeAIGateway()
        self._drafts: dict[str, PaymentDraftRecord] = {}

    def get_draft(self, draft_id: str) -> PaymentDraftRecord:
        draft = self._drafts.get(draft_id)
        if draft is None or draft.tenant_id != self.tenant_id:
            raise DraftWorkflowError(404, "Draft not found.")
        return draft

    async def _check_pre_reservation(
        self,
        quota_session: Session,
        *,
        now_utc: Optional[datetime] = None,
        override_mode: str = "enforce",
    ) -> None:
        tenant = (
            await self.db.execute(
                select(models.Tenant)
                .options(selectinload(models.Tenant.subscription_plan))
                .where(models.Tenant.id == self.tenant_id)
            )
        ).scalar_one_or_none()
        if tenant is None:
            raise PreReservationDeniedError(
                AIQuotaService.record_pre_reservation_denial(
                    tenant_id=self.tenant_id,
                    reason="tenant_not_found",
                )
            )
        eval_res = EntitlementService.evaluate_tenant_entitlements(
            tenant,
            now=now_utc,
            override_mode=override_mode,
        )
        ai_dec = eval_res.commercial_decisions.get(CapabilityKey.AI_INSIGHTS.value, {})
        if not ai_dec.get("allowed", False):
            raise PreReservationDeniedError(
                AIQuotaService.record_pre_reservation_denial(
                    tenant_id=self.tenant_id,
                    reason=f"ai_capability_denied:{ai_dec.get('reason_code', 'denied')}",
                )
            )
        usage = AIQuotaService.get_window_usage(quota_session, self.tenant_id, now_utc=now_utc)
        if usage["remaining_quota"] <= 0:
            raise PreReservationDeniedError(
                AIQuotaService.record_pre_reservation_denial(
                    tenant_id=self.tenant_id,
                    reason="daily_quota_exhausted",
                    daily_limit=usage["daily_limit"],
                    remaining_quota=0,
                )
            )

    async def _snapshot_epoch_and_patient(
        self,
        raw_file_number: str | int,
    ) -> tuple[int, Optional[int], Optional[int]]:
        """Acquire shared restore gate, read authoritative epoch, and resolve patient.

        Uses a short, independently owned transaction on PostgreSQL so the borrowed
        ``self.db`` transaction (including caller-owned Core SQL DML, flushed ORM
        changes, locks, and loaded ORM instances) is never committed or rolled back
        and no ``GATE_NAMESPACE`` ShareLock lingers after proposal returns.
        """
        bind = self.db.bind
        is_pg_engine = (
            isinstance(bind, AsyncEngine)
            and getattr(getattr(bind, "dialect", None), "name", "") == "postgresql"
        )
        if is_pg_engine:
            rls_ctx = getattr(self.db, "_context", None)
            if rls_ctx is not None and hasattr(rls_ctx, "tenant_id"):
                rls_tid = rls_ctx.tenant_id
            else:
                rls_tid = self.tenant_id
            rls_tid_str = "" if rls_tid is None else str(int(rls_tid))
            async with AsyncSession(
                bind=bind,
                expire_on_commit=False,
                autoflush=False,
            ) as snap_db:
                try:
                    await snap_db.execute(
                        text(
                            "SELECT set_config('rls.bypass_rls', 'false', true), "
                            "set_config('rls.tenant_id', :tid, true)"
                        ),
                        {"tid": rls_tid_str},
                    )
                    authoritative_epoch = (
                        await FinancialIntentService.verify_restore_gate_and_epoch(
                            snap_db,
                            tenant_id=self.tenant_id,
                        )
                    )
                    patient = await resolve_patient_by_file_number(
                        snap_db,
                        self.tenant_id,
                        raw_file_number,
                    )
                    if patient is None:
                        return authoritative_epoch, None, None
                    return (
                        authoritative_epoch,
                        int(patient.id),
                        int(patient.clinic_file_number),
                    )
                finally:
                    await snap_db.rollback()

        authoritative_epoch = await FinancialIntentService.verify_restore_gate_and_epoch(
            self.db,
            tenant_id=self.tenant_id,
        )
        patient = await resolve_patient_by_file_number(
            self.db,
            self.tenant_id,
            raw_file_number,
        )
        if patient is None:
            return authoritative_epoch, None, None
        return (
            authoritative_epoch,
            int(patient.id),
            int(patient.clinic_file_number),
        )

    async def propose_payment_draft(
        self,
        *,
        actor: models.User,
        raw_file_number: str | int,
        amount: Decimal | str | float,
        idempotency_key: str,
        quota_session: Session,
        notes: Optional[str] = None,
        now_utc: Optional[datetime] = None,
        override_mode: str = "enforce",
    ) -> PaymentDraftRecord:
        # Step 1: pre-reservation entitlement & quota guard (zero reservation/release on denial).
        await self._check_pre_reservation(
            quota_session,
            now_utc=now_utc,
            override_mode=override_mode,
        )

        # Step 2: reserve 1 AI quota unit BEFORE invoking the gateway.
        parsed_input = {"raw_file_number": str(raw_file_number), "amount": str(amount), "notes": notes}
        reservation = AIQuotaService.reserve_quota(
            session=quota_session,
            tenant_id=self.tenant_id,
            user_id=actor.id,
            operation="payment_draft",
            payload=parsed_input,
            idempotency_key=idempotency_key,
            now_utc=now_utc,
        )

        # Step 3: call deterministic fake gateway and settle reservation as CONSUMED.
        gw_out = self.gateway.parse_payment_intent(
            raw_file_number=raw_file_number,
            amount=amount,
            notes=notes,
        )
        AIQuotaService.finalize_reservation(
            session=quota_session,
            reservation_id=reservation.reservation_id,
            status=ReservationStatus.CONSUMED,
            now_utc=now_utc,
            tenant_id=self.tenant_id,
        )

        # Step 4: acquire shared restore gate & read authoritative epoch BEFORE
        # resolving the patient so draft.restore_epoch matches the patient snapshot.
        # No advisory lock is held during the gateway call in Step 3, and the
        # borrowed caller transaction (self.db) is never committed or rolled back.
        authoritative_epoch, patient_id, expected_file_number = (
            await self._snapshot_epoch_and_patient(gw_out["raw_file_number"])
        )
        if patient_id is None:
            raise DraftWorkflowError(404, f"Patient not found for file number {raw_file_number!r}.")

        draft = PaymentDraftRecord(
            draft_id=str(uuid.uuid4()),
            tenant_id=self.tenant_id,
            actor_id=actor.id,
            patient_id=patient_id,
            expected_clinic_file_number=expected_file_number,
            amount=quantize_money(as_decimal(gw_out["amount"])),
            notes=gw_out["notes"],
            reservation_id=reservation.reservation_id,
            restore_epoch=authoritative_epoch,
        )
        self._drafts[draft.draft_id] = draft
        return draft

    def patch_draft(
        self,
        draft_id: str,
        *,
        amount: Optional[Decimal | str | float] = None,
        notes: Optional[str] = None,
    ) -> PaymentDraftRecord:
        draft = self.get_draft(draft_id)
        if draft.status != "pending_confirmation":
            raise DraftWorkflowError(409, f"Cannot patch draft in status '{draft.status}'.")
        if amount is not None:
            amt = quantize_money(as_decimal(amount))
            if amt <= Decimal("0.00"):
                raise DraftWorkflowError(422, "Draft payment amount must be positive.")
            draft.amount = amt
        if notes is not None:
            draft.notes = notes
        return draft

    def cancel_draft(self, draft_id: str) -> PaymentDraftRecord:
        """Cancel a draft without mutating business records or refunding consumed AI quota."""
        draft = self.get_draft(draft_id)
        if draft.status == "confirmed":
            raise DraftWorkflowError(409, "Cannot cancel an already confirmed draft.")
        draft.status = "cancelled"
        return draft

    async def confirm_draft(
        self,
        draft_id: str,
        *,
        actor: models.User,
        idempotency_key: str,
        expected_restore_epoch: Optional[int] = None,
    ) -> Dict[str, Any]:
        draft = self.get_draft(draft_id)
        if draft.status == "cancelled":
            raise DraftWorkflowError(409, "Cannot confirm a cancelled draft.")

        payload = {
            "draft_id": draft.draft_id,
            "patient_id": draft.patient_id,
            "expected_clinic_file_number": draft.expected_clinic_file_number,
            "amount": str(draft.amount),
            "notes": draft.notes,
        }
        try:
            # Acquire GATE_NAMESPACE SH and read authoritative current_epoch first.
            # Never let a caller-supplied expected_restore_epoch override draft.restore_epoch:
            # BOTH the captured draft epoch (when set) AND caller epoch (when provided)
            # must equal the authoritative DB epoch.
            current_epoch = await FinancialIntentService.verify_restore_gate_and_epoch(
                self.db,
                tenant_id=self.tenant_id,
                expected_restore_epoch=draft.restore_epoch,
            )
            if expected_restore_epoch is not None:
                await FinancialIntentService.verify_restore_gate_and_epoch(
                    self.db,
                    tenant_id=self.tenant_id,
                    expected_restore_epoch=expected_restore_epoch,
                )
            resolution = await FinancialIntentService.reserve_or_replay(
                self.db,
                tenant_id=self.tenant_id,
                actor_id=actor.id,
                operation="ai_payment_draft.confirm",
                target_id=draft.patient_id,
                idempotency_key=idempotency_key,
                payload=payload,
                expected_restore_epoch=current_epoch,
            )
        except FinancialIntentError:
            await self.db.rollback()
            raise
        if resolution.replayed:
            try:
                pay_id = require_positive_int_ref(
                    resolution.result_ref,
                    "payment_id",
                    operation="ai_payment_draft.confirm",
                )
                require_optional_positive_int_match(
                    resolution.result_ref,
                    "patient_id",
                    draft.patient_id,
                    operation="ai_payment_draft.confirm",
                )
                orig = (
                    await self.db.execute(
                        select(models.Payment).where(
                            models.Payment.id == pay_id,
                            models.Payment.tenant_id == self.tenant_id,
                            models.Payment.patient_id == draft.patient_id,
                        )
                    )
                ).scalars().first()
                if orig is None:
                    raise_reconciliation_missing("ai_payment_draft.confirm")
                require_exact_money_match(
                    draft.amount,
                    orig.amount,
                    operation="ai_payment_draft.confirm",
                )
                expected_notes = draft.notes or f"AI draft {draft.draft_id}"
                if (
                    orig.doctor_id != actor.id
                    or (orig.payment_method or "").strip().lower() != "cash"
                    or orig.notes != expected_notes
                ):
                    raise_reconciliation_missing("ai_payment_draft.confirm")
                require_optional_positive_int_match(
                    resolution.result_ref,
                    "receipt_number",
                    orig.receipt_number,
                    operation="ai_payment_draft.confirm",
                )
                require_optional_money_match(
                    resolution.result_ref,
                    "amount",
                    orig.amount,
                    operation="ai_payment_draft.confirm",
                )
            except Exception:
                await self.db.rollback()
                raise
            return {
                "executed_once": True,
                "replayed": True,
                "payment_id": orig.id,
                "patient_id": orig.patient_id,
                "amount": str(orig.amount),
            }

        try:
            # Always re-verify patient identity against live DB before writing money.
            patient = await verify_patient_identity(
                self.db,
                self.tenant_id,
                draft.patient_id,
                expected_clinic_file_number=draft.expected_clinic_file_number,
                require_explicit=True,
            )
            if patient.is_deleted:
                raise DraftWorkflowError(404, "Target patient no longer exists.")

            payment = models.Payment(
                tenant_id=self.tenant_id,
                patient_id=draft.patient_id,
                doctor_id=actor.id,
                amount=draft.amount,
                date=datetime.now(timezone.utc).replace(tzinfo=None),
                payment_method="cash",
                notes=draft.notes or f"AI draft {draft.draft_id}",
            )
            from backend.services.payment_period import require_open_payment_period

            await require_open_payment_period(self.db, self.tenant_id, payment.date)
            self.db.add(payment)
            await self.db.flush()
            await FinancialIntentService.complete_intent(
                self.db,
                resolution.intent,
                {"payment_id": payment.id, "patient_id": draft.patient_id},
            )
            await self.db.commit()
        except Exception:
            await self.db.rollback()
            raise
        await self.db.refresh(payment)

        draft.status = "confirmed"
        draft.payment_id = payment.id
        draft.confirm_count += 1
        return {
            "executed_once": True,
            "replayed": False,
            "payment_id": payment.id,
            "patient_id": draft.patient_id,
            "amount": str(draft.amount),
        }
