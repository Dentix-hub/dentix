"""Payment allocations, doctor compensation policies, period locks, and commission postings (PR-17 / M-10, M-11).

Implements Eslam's 3 approved commission rules using exact Decimal (ROUND_HALF_UP to 0.01):
1. Cost-first recovery for models 4 (`earned_less_lab`) and 5 (`earned_less_lab_and_materials`).
2. Models 3-5 bind to payment allocation date; models 1-2 bind to completion date.
   Reversals/rate changes preserve original slice rate & policy_ref.
   Cumulative rounding prevents drift on constant-rate tiny payments (3 x 0.01 @ 30% -> 0.01).
   Refund on unearned portion yields 0.00 clawback.
   Closed periods are immutable; corrections post into the next open period.
3. Preserve earned rights on pre-departure collections; post-departure collections require
   an explicit `post_departure_policy_ref`, otherwise persist `held_for_review`.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend import models
from backend.core.money import as_decimal, quantize_money
from backend.models import inventory as inv_models
from backend.models.commission import (
    CommissionPeriodLock,
    DoctorCommissionPosting,
    DoctorCompensationPolicy,
    PaymentAllocation,
)

ALLOWED_COMPENSATION_MODELS = frozenset(
    {
        "net_production",
        "net_less_lab",
        "earned_allocations",
        "earned_less_lab",
        "earned_less_lab_and_materials",
        "fixed_salary",
    }
)
EARNED_MODELS = frozenset(
    {
        "earned_allocations",
        "earned_less_lab",
        "earned_less_lab_and_materials",
    }
)
COMPLETION_MODELS = frozenset({"net_production", "net_less_lab"})

_PERIOD_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


class CommissionServiceError(ValueError):
    """Domain error carrying an HTTP status code."""

    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _validate_period_month(period_month: str) -> str:
    cleaned = (period_month or "").strip()
    if not _PERIOD_MONTH_RE.match(cleaned):
        raise CommissionServiceError(422, f"Invalid period_month '{period_month}'; expected YYYY-MM.")
    return cleaned


def _next_month(period_month: str) -> str:
    year, month = map(int, period_month.split("-"))
    if month == 12:
        return f"{year + 1:04d}-01"
    return f"{year:04d}-{month + 1:02d}"


def _utc_now_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class CommissionService:
    """Authoritative allocation, policy, period-lock, and commission posting service."""

    def __init__(self, db: AsyncSession, tenant_id: int) -> None:
        self.db = db
        self.tenant_id = tenant_id

    # --- Policies ---

    async def create_policy(
        self,
        *,
        doctor_id: int,
        model: str,
        rate: Decimal | str | float = Decimal("0.0000"),
        monthly_base: Decimal | str | float = Decimal("0.00"),
        effective_from: date,
        effective_to: Optional[date] = None,
        policy_ref: Optional[str] = None,
        doctor_departed_on: Optional[date] = None,
        post_departure_policy_ref: Optional[str] = None,
        created_by_user_id: Optional[int] = None,
        commit: bool = True,
    ) -> DoctorCompensationPolicy:
        model_key = (model or "").strip().lower()
        if model_key not in ALLOWED_COMPENSATION_MODELS:
            raise CommissionServiceError(
                422,
                f"Invalid compensation model '{model}'. Allowed: {sorted(ALLOWED_COMPENSATION_MODELS)}",
            )
        rate_d = as_decimal(rate).quantize(Decimal("0.0001"))
        if rate_d < Decimal("0.0000") or rate_d > Decimal("1.0000"):
            raise CommissionServiceError(422, "Rate must be between 0 and 1.")
        monthly_base_d = quantize_money(as_decimal(monthly_base))
        if monthly_base_d < Decimal("0.00"):
            raise CommissionServiceError(422, "monthly_base must be non-negative.")
        if effective_to is not None and effective_to < effective_from:
            raise CommissionServiceError(422, "effective_to must be on or after effective_from.")

        doctor = (
            await self.db.execute(
                select(models.User).where(
                    models.User.id == doctor_id,
                    models.User.tenant_id == self.tenant_id,
                )
            )
        ).scalars().first()
        if not doctor:
            raise CommissionServiceError(404, "Doctor not found in tenant.")

        ref = (policy_ref or f"{model_key}:{doctor_id}:{effective_from.isoformat()}").strip()
        policy = DoctorCompensationPolicy(
            tenant_id=self.tenant_id,
            doctor_id=doctor_id,
            model=model_key,
            rate=rate_d,
            monthly_base=monthly_base_d,
            effective_from=effective_from,
            effective_to=effective_to,
            policy_ref=ref,
            doctor_departed_on=doctor_departed_on,
            post_departure_policy_ref=(post_departure_policy_ref.strip() if post_departure_policy_ref else None),
            created_by_user_id=created_by_user_id,
        )
        self.db.add(policy)
        if commit:
            await self.db.commit()
            await self.db.refresh(policy)
        else:
            await self.db.flush()
        return policy

    async def list_policies(
        self, *, doctor_id: Optional[int] = None
    ) -> List[DoctorCompensationPolicy]:
        stmt = select(DoctorCompensationPolicy).where(
            DoctorCompensationPolicy.tenant_id == self.tenant_id
        )
        if doctor_id is not None:
            stmt = stmt.where(DoctorCompensationPolicy.doctor_id == doctor_id)
        stmt = stmt.order_by(
            DoctorCompensationPolicy.doctor_id.asc(),
            DoctorCompensationPolicy.effective_from.desc(),
            DoctorCompensationPolicy.id.desc(),
        )
        return list((await self.db.execute(stmt)).scalars().all())

    async def resolve_effective_policy(
        self, doctor_id: int, as_of_date: date
    ) -> Optional[DoctorCompensationPolicy]:
        stmt = (
            select(DoctorCompensationPolicy)
            .where(
                DoctorCompensationPolicy.tenant_id == self.tenant_id,
                DoctorCompensationPolicy.doctor_id == doctor_id,
                DoctorCompensationPolicy.effective_from <= as_of_date,
                or_(
                    DoctorCompensationPolicy.effective_to.is_(None),
                    DoctorCompensationPolicy.effective_to >= as_of_date,
                ),
            )
            .order_by(
                DoctorCompensationPolicy.effective_from.desc(),
                DoctorCompensationPolicy.id.desc(),
            )
        )
        return (await self.db.execute(stmt)).scalars().first()

    # --- Period Locks ---

    async def close_period(
        self,
        period_month: str,
        *,
        closed_by_user_id: Optional[int] = None,
        notes: Optional[str] = None,
        commit: bool = True,
    ) -> CommissionPeriodLock:
        month = _validate_period_month(period_month)
        existing = (
            await self.db.execute(
                select(CommissionPeriodLock).where(
                    CommissionPeriodLock.tenant_id == self.tenant_id,
                    CommissionPeriodLock.period_month == month,
                )
            )
        ).scalars().first()
        if existing:
            if existing.is_closed:
                return existing
            existing.is_closed = True
            existing.closed_at = _utc_now_naive()
            existing.closed_by_user_id = closed_by_user_id
            if notes is not None:
                existing.notes = notes
            lock = existing
        else:
            lock = CommissionPeriodLock(
                tenant_id=self.tenant_id,
                period_month=month,
                is_closed=True,
                closed_at=_utc_now_naive(),
                closed_by_user_id=closed_by_user_id,
                notes=notes,
            )
            self.db.add(lock)

        if commit:
            await self.db.commit()
            await self.db.refresh(lock)
        else:
            await self.db.flush()
        return lock

    async def list_period_locks(self) -> List[CommissionPeriodLock]:
        stmt = (
            select(CommissionPeriodLock)
            .where(CommissionPeriodLock.tenant_id == self.tenant_id)
            .order_by(CommissionPeriodLock.period_month.desc())
        )
        return list((await self.db.execute(stmt)).scalars().all())

    async def resolve_open_posting_period(self, basis_date: date) -> str:
        """Return basis_date's YYYY-MM if open, otherwise advance to the next open YYYY-MM."""
        closed_months = set(
            (
                await self.db.execute(
                    select(CommissionPeriodLock.period_month).where(
                        CommissionPeriodLock.tenant_id == self.tenant_id,
                        CommissionPeriodLock.is_closed.is_(True),
                    )
                )
            ).scalars().all()
        )
        candidate = basis_date.strftime("%Y-%m")
        guard = 0
        while candidate in closed_months and guard < 120:
            candidate = _next_month(candidate)
            guard += 1
        return candidate

    # --- Treatment Cost Helpers ---

    async def _treatment_costs(self, treatment: models.Treatment) -> Tuple[Decimal, Decimal, Decimal]:
        """Return (net_charge, lab_cost, material_cost) as quantized Decimals."""
        gross = quantize_money(as_decimal(treatment.cost))
        discount = quantize_money(as_decimal(treatment.discount))
        net = max(Decimal("0.00"), quantize_money(gross - discount))

        lab_cost = quantize_money(
            as_decimal(
                (
                    await self.db.execute(
                        select(func.coalesce(func.sum(models.LabOrder.cost), 0)).where(
                            models.LabOrder.tenant_id == self.tenant_id,
                            models.LabOrder.treatment_id == treatment.id,
                            or_(
                                models.LabOrder.status.is_(None),
                                models.LabOrder.status != "cancelled",
                            ),
                        )
                    )
                ).scalar()
                or 0
            )
        )
        material_cost = quantize_money(
            as_decimal(
                (
                    await self.db.execute(
                        select(
                            func.coalesce(
                                func.sum(inv_models.TreatmentMaterialUsage.cost_calculated), 0
                            )
                        ).where(
                            inv_models.TreatmentMaterialUsage.tenant_id == self.tenant_id,
                            inv_models.TreatmentMaterialUsage.treatment_id == treatment.id,
                        )
                    )
                ).scalar()
                or 0
            )
        )
        return net, lab_cost, material_cost

    @staticmethod
    def _cost_deduction_for_model(model: str, lab_cost: Decimal, material_cost: Decimal) -> Decimal:
        if model == "earned_allocations":
            return Decimal("0.00")
        if model == "earned_less_lab":
            return lab_cost
        if model == "earned_less_lab_and_materials":
            return quantize_money(lab_cost + material_cost)
        raise CommissionServiceError(422, f"Not an earned model: {model}")

    # --- Allocations ---

    async def allocate_payment(
        self,
        payment_id: int,
        *,
        allocation_date: Optional[date] = None,
        explicit_splits: Optional[Sequence[Tuple[int, Decimal | str | float]]] = None,
        created_by_user_id: Optional[int] = None,
        notes: Optional[str] = None,
        commit: bool = True,
    ) -> List[PaymentAllocation]:
        """Allocate a payment across patient treatments (oldest-unpaid-first or explicit splits)."""
        payment = (
            await self.db.execute(
                select(models.Payment).where(
                    models.Payment.id == payment_id,
                    models.Payment.tenant_id == self.tenant_id,
                )
            )
        ).scalars().first()
        if not payment:
            raise CommissionServiceError(404, "Payment not found.")
        if payment.is_voided:
            raise CommissionServiceError(409, "Cannot allocate a voided payment.")

        existing_allocated = quantize_money(
            as_decimal(
                (
                    await self.db.execute(
                        select(func.coalesce(func.sum(PaymentAllocation.amount), 0)).where(
                            PaymentAllocation.tenant_id == self.tenant_id,
                            PaymentAllocation.payment_id == payment.id,
                            PaymentAllocation.is_reversed.is_(False),
                        )
                    )
                ).scalar()
                or 0
            )
        )
        available = quantize_money(as_decimal(payment.amount) - existing_allocated)
        if available <= Decimal("0.00"):
            raise CommissionServiceError(409, "Payment is already fully allocated.")

        eff_date = allocation_date or (
            payment.date.date() if isinstance(payment.date, datetime) else date.today()
        )
        allocations_to_create: List[Tuple[models.Treatment, Decimal, str]] = []

        if explicit_splits is not None:
            total_split = Decimal("0.00")
            for tid, raw_amt in explicit_splits:
                amt = quantize_money(as_decimal(raw_amt))
                if amt <= Decimal("0.00"):
                    raise CommissionServiceError(422, "Split allocation amounts must be positive.")
                treatment = (
                    await self.db.execute(
                        select(models.Treatment).where(
                            models.Treatment.id == tid,
                            models.Treatment.tenant_id == self.tenant_id,
                            models.Treatment.patient_id == payment.patient_id,
                            models.Treatment.is_deleted.is_(False),
                        )
                    )
                ).scalars().first()
                if not treatment:
                    raise CommissionServiceError(
                        404, f"Treatment {tid} not found for payment patient."
                    )
                total_split = quantize_money(total_split + amt)
                allocations_to_create.append((treatment, amt, "explicit_split"))
            if total_split > available:
                raise CommissionServiceError(
                    422,
                    f"Explicit split total ({total_split}) exceeds unallocated payment amount ({available}).",
                )
        else:
            treatments = list(
                (
                    await self.db.execute(
                        select(models.Treatment)
                        .where(
                            models.Treatment.tenant_id == self.tenant_id,
                            models.Treatment.patient_id == payment.patient_id,
                            models.Treatment.is_deleted.is_(False),
                        )
                        .order_by(models.Treatment.date.asc(), models.Treatment.id.asc())
                    )
                ).scalars().all()
            )
            remaining = available
            for treatment in treatments:
                if remaining <= Decimal("0.00"):
                    break
                net = max(
                    Decimal("0.00"),
                    quantize_money(as_decimal(treatment.cost) - as_decimal(treatment.discount)),
                )
                already_alloc = quantize_money(
                    as_decimal(
                        (
                            await self.db.execute(
                                select(func.coalesce(func.sum(PaymentAllocation.amount), 0)).where(
                                    PaymentAllocation.tenant_id == self.tenant_id,
                                    PaymentAllocation.treatment_id == treatment.id,
                                    PaymentAllocation.is_reversed.is_(False),
                                )
                            )
                        ).scalar()
                        or 0
                    )
                )
                unpaid = quantize_money(net - already_alloc)
                if unpaid <= Decimal("0.00"):
                    continue
                slice_amt = min(remaining, unpaid)
                allocations_to_create.append((treatment, slice_amt, "oldest_unpaid_first"))
                remaining = quantize_money(remaining - slice_amt)

        created: List[PaymentAllocation] = []
        for treatment, amt, mode in allocations_to_create:
            alloc = PaymentAllocation(
                tenant_id=self.tenant_id,
                payment_id=payment.id,
                treatment_id=treatment.id,
                amount=amt,
                allocation_date=eff_date,
                allocation_mode=mode,
                created_by_user_id=created_by_user_id,
                notes=notes,
            )
            self.db.add(alloc)
            await self.db.flush()
            created.append(alloc)

            if treatment.doctor_id is not None:
                policy = await self.resolve_effective_policy(treatment.doctor_id, eff_date)
                if policy is not None and policy.model in EARNED_MODELS:
                    await self.post_allocation_commission(
                        treatment_id=treatment.id,
                        allocation=alloc,
                        policy=policy,
                        commit=False,
                    )

        if commit:
            await self.db.commit()
            for row in created:
                await self.db.refresh(row)
        return created

    # --- Commission Postings ---

    async def post_completion_commission(
        self,
        treatment_id: int,
        completion_date: date,
        *,
        policy: Optional[DoctorCompensationPolicy] = None,
        commit: bool = True,
    ) -> Optional[DoctorCommissionPosting]:
        """Post completion-bound commission for models 1 (`net_production`) and 2 (`net_less_lab`)."""
        treatment = (
            await self.db.execute(
                select(models.Treatment).where(
                    models.Treatment.id == treatment_id,
                    models.Treatment.tenant_id == self.tenant_id,
                )
            )
        ).scalars().first()
        if not treatment or treatment.doctor_id is None:
            return None

        eff_policy = policy or await self.resolve_effective_policy(
            treatment.doctor_id, completion_date
        )
        if not eff_policy or eff_policy.model not in COMPLETION_MODELS:
            return None

        net, lab_cost, _ = await self._treatment_costs(treatment)
        base = net if eff_policy.model == "net_production" else max(
            Decimal("0.00"), quantize_money(net - lab_cost)
        )
        rate = as_decimal(eff_policy.rate)
        delta = quantize_money(base * rate)
        posting_period = await self.resolve_open_posting_period(completion_date)

        posting = DoctorCommissionPosting(
            tenant_id=self.tenant_id,
            doctor_id=treatment.doctor_id,
            treatment_id=treatment.id,
            policy_id=eff_policy.id,
            policy_ref=eff_policy.policy_ref,
            model=eff_policy.model,
            basis_date=completion_date,
            posting_period=posting_period,
            basis_type="completion",
            rate_snapshot=rate,
            base_amount_after=base,
            delta_amount=delta,
            status="posted",
        )
        self.db.add(posting)
        if commit:
            await self.db.commit()
            await self.db.refresh(posting)
        else:
            await self.db.flush()
        return posting

    async def post_fixed_salary_entitlement(
        self,
        doctor_id: int,
        period_month: str,
        *,
        active_days: int,
        calendar_days: int,
        policy: Optional[DoctorCompensationPolicy] = None,
        commit: bool = True,
    ) -> DoctorCommissionPosting:
        """Post prorated fixed-salary entitlement (model 6)."""
        month = _validate_period_month(period_month)
        if calendar_days <= 0 or active_days < 0 or active_days > calendar_days:
            raise CommissionServiceError(422, "Invalid active_days / calendar_days.")

        year, mon = map(int, month.split("-"))
        basis_date = date(year, mon, 1)
        eff_policy = policy or await self.resolve_effective_policy(doctor_id, basis_date)
        if not eff_policy or eff_policy.model != "fixed_salary":
            raise CommissionServiceError(422, "Effective policy is not fixed_salary.")

        entitlement = quantize_money(
            as_decimal(eff_policy.monthly_base) * Decimal(active_days) / Decimal(calendar_days)
        )
        posting_period = await self.resolve_open_posting_period(basis_date)

        posting = DoctorCommissionPosting(
            tenant_id=self.tenant_id,
            doctor_id=doctor_id,
            policy_id=eff_policy.id,
            policy_ref=eff_policy.policy_ref,
            model="fixed_salary",
            basis_date=basis_date,
            posting_period=posting_period,
            basis_type="fixed_salary",
            rate_snapshot=Decimal("0.0000"),
            base_amount_after=entitlement,
            delta_amount=entitlement,
            status="posted",
        )
        self.db.add(posting)
        if commit:
            await self.db.commit()
            await self.db.refresh(posting)
        else:
            await self.db.flush()
        return posting

    async def post_allocation_commission(
        self,
        *,
        treatment_id: int,
        allocation: PaymentAllocation,
        policy: Optional[DoctorCompensationPolicy] = None,
        commit: bool = True,
    ) -> Optional[DoctorCommissionPosting]:
        """Post earned commission for one allocation slice obeying Eslam's 3 rules."""
        treatment = (
            await self.db.execute(
                select(models.Treatment).where(
                    models.Treatment.id == treatment_id,
                    models.Treatment.tenant_id == self.tenant_id,
                )
            )
        ).scalars().first()
        if not treatment or treatment.doctor_id is None:
            return None

        eff_date = allocation.allocation_date
        eff_policy = policy or await self.resolve_effective_policy(treatment.doctor_id, eff_date)
        if not eff_policy or eff_policy.model not in EARNED_MODELS:
            return None

        # Rule 3: post-departure collections require an explicit settlement policy.
        is_post_departure = bool(
            eff_policy.doctor_departed_on and eff_date > eff_policy.doctor_departed_on
        )
        posting_period = await self.resolve_open_posting_period(eff_date)
        rate = as_decimal(eff_policy.rate)

        if is_post_departure and not eff_policy.post_departure_policy_ref:
            held = DoctorCommissionPosting(
                tenant_id=self.tenant_id,
                doctor_id=treatment.doctor_id,
                treatment_id=treatment.id,
                payment_allocation_id=allocation.id,
                policy_id=eff_policy.id,
                policy_ref=eff_policy.policy_ref,
                model=eff_policy.model,
                basis_date=eff_date,
                posting_period=posting_period,
                basis_type="held_exception",
                rate_snapshot=rate,
                base_amount_after=Decimal("0.00"),
                delta_amount=Decimal("0.00"),
                status="held_for_review",
                hold_reason="missing_post_departure_settlement_policy",
            )
            self.db.add(held)
            if commit:
                await self.db.commit()
                await self.db.refresh(held)
            else:
                await self.db.flush()
            return held

        _, lab_cost, material_cost = await self._treatment_costs(treatment)
        cost_deduction = self._cost_deduction_for_model(eff_policy.model, lab_cost, material_cost)

        # Cumulative net allocations INCLUDING this allocation (already flushed).
        cum_after = quantize_money(
            as_decimal(
                (
                    await self.db.execute(
                        select(func.coalesce(func.sum(PaymentAllocation.amount), 0)).where(
                            PaymentAllocation.tenant_id == self.tenant_id,
                            PaymentAllocation.treatment_id == treatment.id,
                            PaymentAllocation.is_reversed.is_(False),
                        )
                    )
                ).scalar()
                or 0
            )
        )
        ev_amount = quantize_money(as_decimal(allocation.amount))
        cum_before = max(Decimal("0.00"), quantize_money(cum_after - ev_amount))

        prior_base = max(Decimal("0.00"), quantize_money(cum_before - cost_deduction))
        new_base = max(Decimal("0.00"), quantize_money(cum_after - cost_deduction))

        # Check prior posted rows for this treatment to detect constant-rate vs rate-change.
        prior_postings = list(
            (
                await self.db.execute(
                    select(DoctorCommissionPosting).where(
                        DoctorCommissionPosting.tenant_id == self.tenant_id,
                        DoctorCommissionPosting.treatment_id == treatment.id,
                        DoctorCommissionPosting.status == "posted",
                        DoctorCommissionPosting.model == eff_policy.model,
                    )
                )
            ).scalars().all()
        )
        prior_rates = {as_decimal(p.rate_snapshot) for p in prior_postings}
        cum_earned_before = quantize_money(
            sum((as_decimal(p.delta_amount) for p in prior_postings), Decimal("0.00"))
        )

        if not prior_rates or prior_rates == {rate}:
            # Constant-rate cumulative rounding prevents penny drift (3 x 0.01 @ 30% -> 0.01 total).
            target_cum = quantize_money(new_base * rate)
            delta = quantize_money(target_cum - cum_earned_before)
        else:
            # Rate change preserves each slice's effective rate & policy_ref.
            delta_base = quantize_money(new_base - prior_base)
            delta = quantize_money(delta_base * rate)

        used_policy_ref = (
            eff_policy.post_departure_policy_ref
            if (is_post_departure and eff_policy.post_departure_policy_ref)
            else eff_policy.policy_ref
        )
        posting = DoctorCommissionPosting(
            tenant_id=self.tenant_id,
            doctor_id=treatment.doctor_id,
            treatment_id=treatment.id,
            payment_allocation_id=allocation.id,
            policy_id=eff_policy.id,
            policy_ref=used_policy_ref,
            model=eff_policy.model,
            basis_date=eff_date,
            posting_period=posting_period,
            basis_type="allocation",
            rate_snapshot=rate,
            base_amount_after=new_base,
            delta_amount=delta,
            status="posted",
        )
        self.db.add(posting)
        if commit:
            await self.db.commit()
            await self.db.refresh(posting)
        else:
            await self.db.flush()
        return posting

    async def post_refund_or_reversal(
        self,
        *,
        treatment_id: int,
        reversal_amount: Decimal | str | float,
        event_date: date,
        original_allocation_id: Optional[int] = None,
        original_rate: Optional[Decimal | str | float] = None,
        original_policy_ref: Optional[str] = None,
        model: Optional[str] = None,
        commit: bool = True,
    ) -> Optional[DoctorCommissionPosting]:
        """Post a refund/reversal clawback respecting cost-first recovery, original rate, and closed periods."""
        rev_amt = quantize_money(as_decimal(reversal_amount))
        if rev_amt <= Decimal("0.00"):
            raise CommissionServiceError(422, "reversal_amount must be positive.")

        treatment = (
            await self.db.execute(
                select(models.Treatment).where(
                    models.Treatment.id == treatment_id,
                    models.Treatment.tenant_id == self.tenant_id,
                )
            )
        ).scalars().first()
        if not treatment or treatment.doctor_id is None:
            return None

        # Resolve original rate/policy_ref from original allocation posting if available.
        orig_posting: Optional[DoctorCommissionPosting] = None
        if original_allocation_id is not None:
            orig_posting = (
                await self.db.execute(
                    select(DoctorCommissionPosting)
                    .where(
                        DoctorCommissionPosting.tenant_id == self.tenant_id,
                        DoctorCommissionPosting.payment_allocation_id == original_allocation_id,
                        DoctorCommissionPosting.status == "posted",
                    )
                    .order_by(DoctorCommissionPosting.id.desc())
                )
            ).scalars().first()

        if orig_posting is None:
            orig_posting = (
                await self.db.execute(
                    select(DoctorCommissionPosting)
                    .where(
                        DoctorCommissionPosting.tenant_id == self.tenant_id,
                        DoctorCommissionPosting.treatment_id == treatment_id,
                        DoctorCommissionPosting.status == "posted",
                    )
                    .order_by(DoctorCommissionPosting.id.desc())
                )
            ).scalars().first()

        eff_model = model or (orig_posting.model if orig_posting else None)
        if not eff_model:
            eff_policy = await self.resolve_effective_policy(treatment.doctor_id, event_date)
            if not eff_policy:
                return None
            eff_model = eff_policy.model
            eff_rate = as_decimal(original_rate if original_rate is not None else eff_policy.rate)
            eff_policy_ref = original_policy_ref or eff_policy.policy_ref
            policy_id = eff_policy.id
        else:
            eff_rate = as_decimal(
                original_rate
                if original_rate is not None
                else (orig_posting.rate_snapshot if orig_posting else Decimal("0.0000"))
            )
            eff_policy_ref = original_policy_ref or (
                orig_posting.policy_ref if orig_posting else f"{eff_model}:reversal"
            )
            policy_id = orig_posting.policy_id if orig_posting else None

        if original_allocation_id is not None:
            alloc_row = await self.db.get(PaymentAllocation, original_allocation_id)
            if alloc_row and alloc_row.tenant_id == self.tenant_id:
                alloc_row.is_reversed = True
                alloc_row.reversed_at = _utc_now_naive()
                await self.db.flush()

        # Compute earned base reduction obeying cost-first recovery (zero clawback on unearned portion).
        if eff_model in EARNED_MODELS:
            _, lab_cost, material_cost = await self._treatment_costs(treatment)
            cost_deduction = self._cost_deduction_for_model(eff_model, lab_cost, material_cost)
            cum_after_rev = quantize_money(
                as_decimal(
                    (
                        await self.db.execute(
                            select(func.coalesce(func.sum(PaymentAllocation.amount), 0)).where(
                                PaymentAllocation.tenant_id == self.tenant_id,
                                PaymentAllocation.treatment_id == treatment.id,
                                PaymentAllocation.is_reversed.is_(False),
                            )
                        )
                    ).scalar()
                    or 0
                )
            )
            # If caller didn't mark an allocation reversed (partial refund), subtract rev_amt directly.
            if original_allocation_id is None:
                cum_before_rev = cum_after_rev
                cum_after_rev = max(Decimal("0.00"), quantize_money(cum_before_rev - rev_amt))
            else:
                cum_before_rev = quantize_money(cum_after_rev + rev_amt)

            base_before = max(Decimal("0.00"), quantize_money(cum_before_rev - cost_deduction))
            base_after = max(Decimal("0.00"), quantize_money(cum_after_rev - cost_deduction))
            delta_base = quantize_money(base_after - base_before)  # <= 0
            delta = quantize_money(delta_base * eff_rate)
        else:
            base_after = Decimal("0.00")
            delta = quantize_money(-rev_amt * eff_rate)

        posting_period = await self.resolve_open_posting_period(event_date)
        posting = DoctorCommissionPosting(
            tenant_id=self.tenant_id,
            doctor_id=treatment.doctor_id,
            treatment_id=treatment.id,
            payment_allocation_id=original_allocation_id,
            policy_id=policy_id,
            policy_ref=eff_policy_ref,
            model=eff_model,
            basis_date=event_date,
            posting_period=posting_period,
            basis_type="refund_clawback" if original_allocation_id is None else "reversal",
            rate_snapshot=eff_rate,
            base_amount_after=base_after,
            delta_amount=delta,
            status="posted",
        )
        self.db.add(posting)
        if commit:
            await self.db.commit()
            await self.db.refresh(posting)
        else:
            await self.db.flush()
        return posting

    async def list_postings(
        self,
        *,
        doctor_id: Optional[int] = None,
        posting_period: Optional[str] = None,
        status: Optional[str] = None,
    ) -> List[DoctorCommissionPosting]:
        stmt = select(DoctorCommissionPosting).where(
            DoctorCommissionPosting.tenant_id == self.tenant_id
        )
        if doctor_id is not None:
            stmt = stmt.where(DoctorCommissionPosting.doctor_id == doctor_id)
        if posting_period is not None:
            stmt = stmt.where(DoctorCommissionPosting.posting_period == posting_period)
        if status is not None:
            stmt = stmt.where(DoctorCommissionPosting.status == status)
        stmt = stmt.order_by(DoctorCommissionPosting.id.asc())
        return list((await self.db.execute(stmt)).scalars().all())
