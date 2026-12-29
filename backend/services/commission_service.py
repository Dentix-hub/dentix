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
from decimal import Decimal, InvalidOperation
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
from backend.services.tenant_time_service import get_tenant_timezone
from backend.utils.tenant_time import tenant_local_date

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
INELIGIBLE_TREATMENT_STATUSES = frozenset(
    {"pending", "planned", "proposed", "cancelled", "canceled", "voided"}
)
COMPLETED_TREATMENT_STATUSES = frozenset({"done", "completed"})

_PERIOD_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def _is_postgres_session(db: AsyncSession) -> bool:
    bind = getattr(db, "bind", None)
    if bind is None:
        sync_sess = getattr(db, "sync_session", None)
        bind = getattr(sync_sess, "bind", None) if sync_sess is not None else None
    dialect = getattr(bind, "dialect", None) if bind is not None else None
    return getattr(dialect, "name", None) == "postgresql"


def _parse_money_strict(raw_amt: Decimal | str | float | int, label: str) -> Decimal:
    if isinstance(raw_amt, bool) or raw_amt is None:
        raise CommissionServiceError(422, f"{label} must be a valid decimal amount.")
    try:
        dec = as_decimal(raw_amt)
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise CommissionServiceError(422, f"{label} must be a valid decimal amount.") from exc
    if not dec.is_finite():
        raise CommissionServiceError(422, f"{label} must be finite.")
    try:
        return quantize_money(dec)
    except (InvalidOperation, ValueError) as exc:
        raise CommissionServiceError(422, f"{label} must be a valid decimal amount.") from exc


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
        from backend.services.payment_period import lock_payment_period

        month = _validate_period_month(period_month)
        await lock_payment_period(self.db, self.tenant_id, month, closing=True)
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

    # --- Helpers (eligibility, totals, lock-safe lookups) ---

    async def _clinic_today(self) -> date:
        try:
            tz_name = await get_tenant_timezone(self.db, self.tenant_id)
            return tenant_local_date(tz_name)
        except Exception:
            return datetime.now(timezone.utc).date()

    @staticmethod
    def _is_treatment_eligible(
        treatment: models.Treatment,
        *,
        cutoff: date,
        zone: str,
    ) -> Tuple[bool, str]:
        if bool(getattr(treatment, "is_deleted", False)):
            return False, f"Treatment {treatment.id} is deleted."
        status_norm = (getattr(treatment, "status", None) or "Done").strip().lower()
        if status_norm in INELIGIBLE_TREATMENT_STATUSES:
            return False, f"Treatment {treatment.id} has ineligible status '{treatment.status}'."
        tx_raw_date = getattr(treatment, "date", None)
        if tx_raw_date is not None:
            tx_date = (tenant_local_date(zone, now_utc=tx_raw_date)
                       if isinstance(tx_raw_date, datetime) else tx_raw_date)
            if tx_date > cutoff:
                return False, f"Treatment {treatment.id} is future-dated ({tx_date.isoformat()})."
        return True, ""

    @staticmethod
    def _treatment_net(treatment: models.Treatment) -> Decimal:
        gross = quantize_money(as_decimal(treatment.cost))
        discount = quantize_money(as_decimal(treatment.discount))
        return max(Decimal("0.00"), quantize_money(gross - discount))

    async def _active_allocated_by_treatment(
        self, treatment_ids: Sequence[int]
    ) -> Dict[int, Decimal]:
        ordered = sorted({int(tid) for tid in treatment_ids})
        if not ordered:
            return {}
        rows = (
            await self.db.execute(
                select(
                    PaymentAllocation.treatment_id,
                    func.coalesce(func.sum(PaymentAllocation.amount), 0),
                )
                .join(models.Payment, PaymentAllocation.payment_id == models.Payment.id)
                .where(
                    PaymentAllocation.tenant_id == self.tenant_id,
                    PaymentAllocation.treatment_id.in_(ordered),
                    PaymentAllocation.is_reversed.is_(False),
                    models.Payment.tenant_id == self.tenant_id,
                    models.Payment.is_voided.is_(False),
                )
                .group_by(PaymentAllocation.treatment_id)
            )
        ).all()
        return {int(tid): quantize_money(as_decimal(total)) for tid, total in rows}

    async def _active_allocated_for_treatment(self, treatment_id: int) -> Decimal:
        return (await self._active_allocated_by_treatment([treatment_id])).get(
            int(treatment_id), Decimal("0.00")
        )

    async def _patient_general_discounts(self, patient_id: int) -> Decimal:
        total = (
            await self.db.execute(
                select(func.coalesce(func.sum(models.PatientAccountAdjustment.amount), 0)).where(
                    models.PatientAccountAdjustment.tenant_id == self.tenant_id,
                    models.PatientAccountAdjustment.patient_id == patient_id,
                    models.PatientAccountAdjustment.adjustment_type == "general_discount",
                    models.PatientAccountAdjustment.is_voided.is_(False),
                )
            )
        ).scalar()
        return quantize_money(as_decimal(total or 0))

    async def _compute_patient_cash_and_allocation_state(
        self, patient_id: int
    ) -> Dict[str, Decimal]:
        """Authoritative tenant/patient net cash & active allocation totals.

        Must be called while holding the Patient lock (and Treatment locks in id ASC order).
        Shares ``query_adjustment_summary_totals`` with ``BillingService.void_payment`` and
        ``PatientAccountAdjustmentService``.
        """
        from backend.services.patient_account_adjustment_service import (
            query_adjustment_summary_totals,
        )

        active_paid = quantize_money(
            as_decimal(
                (
                    await self.db.execute(
                        select(func.coalesce(func.sum(models.Payment.amount), 0)).where(
                            models.Payment.tenant_id == self.tenant_id,
                            models.Payment.patient_id == patient_id,
                            models.Payment.is_voided.is_(False),
                        )
                    )
                ).scalar()
                or 0
            )
        )
        adj = await query_adjustment_summary_totals(
            self.db, self.tenant_id, patient_id=patient_id
        )
        patient_total_active_allocs = quantize_money(
            as_decimal(
                (
                    await self.db.execute(
                        select(func.coalesce(func.sum(PaymentAllocation.amount), 0))
                        .join(
                            models.Payment,
                            PaymentAllocation.payment_id == models.Payment.id,
                        )
                        .where(
                            PaymentAllocation.tenant_id == self.tenant_id,
                            PaymentAllocation.is_reversed.is_(False),
                            models.Payment.tenant_id == self.tenant_id,
                            models.Payment.patient_id == patient_id,
                            models.Payment.is_voided.is_(False),
                        )
                    )
                ).scalar()
                or 0
            )
        )
        cash_delta = adj["cash_delta"]
        general_discounts = adj["general_discounts"]
        patient_net_cash = max(Decimal("0.00"), quantize_money(active_paid + cash_delta))
        patient_unallocated_net_cash = max(
            Decimal("0.00"),
            quantize_money(patient_net_cash - patient_total_active_allocs),
        )
        return {
            "active_paid": active_paid,
            "cash_delta": cash_delta,
            "general_discounts": general_discounts,
            "patient_net_cash": patient_net_cash,
            "patient_total_active_allocs": patient_total_active_allocs,
            "patient_unallocated_net_cash": patient_unallocated_net_cash,
        }

    def _patient_eligible_collectible_remaining(
        self,
        eligible_treatments: Sequence[models.Treatment],
        active_alloc_map: Dict[int, Decimal],
        general_discounts: Decimal,
    ) -> Decimal:
        total_eligible_net = sum(
            (self._treatment_net(t) for t in eligible_treatments),
            Decimal("0.00"),
        )
        total_active_alloc = sum(
            (active_alloc_map.get(int(t.id), Decimal("0.00")) for t in eligible_treatments),
            Decimal("0.00"),
        )
        return max(
            Decimal("0.00"),
            quantize_money(total_eligible_net - general_discounts - total_active_alloc),
        )

    async def _resolve_original_posting_for_allocation(
        self, alloc: PaymentAllocation
    ) -> Optional[DoctorCommissionPosting]:
        cur_id: Optional[int] = alloc.id
        visited: set[int] = set()
        for _ in range(20):
            if cur_id is None or cur_id in visited:
                break
            visited.add(cur_id)
            posting = (
                await self.db.execute(
                    select(DoctorCommissionPosting)
                    .where(
                        DoctorCommissionPosting.tenant_id == self.tenant_id,
                        DoctorCommissionPosting.payment_allocation_id == cur_id,
                        DoctorCommissionPosting.basis_type.in_(
                            ("allocation", "held_exception")
                        ),
                    )
                    .order_by(DoctorCommissionPosting.id.asc())
                )
            ).scalars().first()
            if posting is None:
                posting = (
                    await self.db.execute(
                        select(DoctorCommissionPosting)
                        .where(
                            DoctorCommissionPosting.tenant_id == self.tenant_id,
                            DoctorCommissionPosting.payment_allocation_id == cur_id,
                        )
                        .order_by(DoctorCommissionPosting.id.asc())
                    )
                ).scalars().first()
            if posting is not None:
                return posting
            parent_id = (
                await self.db.execute(
                    select(PaymentAllocation.reversal_of_id).where(
                        PaymentAllocation.tenant_id == self.tenant_id,
                        PaymentAllocation.id == cur_id,
                    )
                )
            ).scalar_one_or_none()
            cur_id = int(parent_id) if parent_id is not None else None
        return None

    async def _lock_patient_treatments(
        self, patient_id: int
    ) -> List[models.Treatment]:
        stmt = (
            select(models.Treatment)
            .where(
                models.Treatment.tenant_id == self.tenant_id,
                models.Treatment.patient_id == patient_id,
            )
            .order_by(models.Treatment.id.asc())
            .execution_options(populate_existing=True)
        )
        if _is_postgres_session(self.db):
            stmt = stmt.with_for_update()
        return list((await self.db.execute(stmt)).scalars().all())

    # --- Allocations ---

    async def _receipt_credit(self, payment: models.Payment) -> Decimal:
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
        return quantize_money(as_decimal(payment.amount) - existing_allocated)

    async def credit_options(self, payment_id: int, patient_id: int) -> dict:
        """Read-only preview. Allocation repeats the checks under row locks."""
        payment = await self.db.scalar(select(models.Payment).where(
            models.Payment.tenant_id == self.tenant_id, models.Payment.id == payment_id,
            models.Payment.patient_id == patient_id, models.Payment.is_voided.is_(False),
        ))
        if payment is None:
            raise CommissionServiceError(404, "Payment not found.")
        from backend.services.billing_service import lock_patients_in_order

        await lock_patients_in_order(self.db, self.tenant_id, [patient_id])
        rows = await self._lock_patient_treatments(patient_id)
        state = await self._compute_patient_cash_and_allocation_state(patient_id)
        available = min(await self._receipt_credit(payment), state["patient_unallocated_net_cash"])
        zone = await get_tenant_timezone(self.db, self.tenant_id)
        today = tenant_local_date(zone, now_utc=_utc_now_naive())
        if available <= 0 or tenant_local_date(zone, now_utc=payment.date) > today:
            return {}
        eligible = [t for t in rows if self._is_treatment_eligible(t, cutoff=today, zone=zone)[0]]
        active = await self._active_allocated_by_treatment([t.id for t in eligible])
        budget = min(available, self._patient_eligible_collectible_remaining(
            eligible, active, state["general_discounts"],
        ))
        options = {}
        for treatment in eligible:
            limit = min(budget, self._treatment_net(treatment) - active.get(treatment.id, Decimal("0.00")))
            if limit > 0:
                options[str(treatment.id)] = str(limit)
        return options

    async def allocate_payment(
        self,
        payment_id: int,
        *,
        allocation_date: Optional[date] = None,
        expected_patient_id: Optional[int] = None,
        explicit_splits: Optional[Sequence[Tuple[int, Decimal | str | float]]] = None,
        created_by_user_id: Optional[int] = None,
        notes: Optional[str] = None,
        commit: bool = True,
    ) -> List[PaymentAllocation]:
        """Allocate a payment across patient treatments (oldest-unpaid-first or explicit splits).

        Canonical lock order (PostgreSQL):
        Patient (id ASC) -> Payment (id ASC) -> Treatment (id ASC).
        """
        from backend.services.billing_service import lock_patients_in_order

        # Pre-lock validation & aggregation for explicit splits (rejects whole request on any error).
        requested_by_tid: Dict[int, Decimal] = {}
        total_split = Decimal("0.00")
        if explicit_splits is not None:
            if len(explicit_splits) == 0:
                raise CommissionServiceError(422, "Explicit splits cannot be empty.")
            for raw_tid, raw_amt in explicit_splits:
                if isinstance(raw_tid, bool) or not isinstance(raw_tid, int) or raw_tid <= 0:
                    raise CommissionServiceError(422, f"Invalid treatment_id '{raw_tid}'.")
                amt = _parse_money_strict(raw_amt, "Split allocation amount")
                if amt <= Decimal("0.00"):
                    raise CommissionServiceError(422, "Split allocation amounts must be positive.")
                requested_by_tid[raw_tid] = quantize_money(
                    requested_by_tid.get(raw_tid, Decimal("0.00")) + amt
                )
            total_split = quantize_money(sum(requested_by_tid.values(), Decimal("0.00")))

        # 1. Non-locking lookup to discover patient_id for canonical lock ordering.
        owner_patient_id = (
            await self.db.execute(
                select(models.Payment.patient_id).where(
                    models.Payment.id == payment_id,
                    models.Payment.tenant_id == self.tenant_id,
                )
            )
        ).scalar_one_or_none()
        if owner_patient_id is None or (expected_patient_id is not None and owner_patient_id != expected_patient_id):
            raise CommissionServiceError(404, "Payment not found.")

        # 2. Acquire locks strictly in canonical order: Patient -> Payment -> Treatments (id ASC).
        await lock_patients_in_order(self.db, self.tenant_id, [int(owner_patient_id)])

        pay_stmt = (
            select(models.Payment)
            .where(
                models.Payment.id == payment_id,
                models.Payment.tenant_id == self.tenant_id,
            )
            .execution_options(populate_existing=True)
        )
        if _is_postgres_session(self.db):
            pay_stmt = pay_stmt.with_for_update()
        payment = (await self.db.execute(pay_stmt)).scalars().first()
        if not payment:
            raise CommissionServiceError(404, "Payment not found.")
        if payment.patient_id != owner_patient_id:
            raise CommissionServiceError(409, "Payment patient ownership changed concurrently.")
        if payment.is_voided:
            raise CommissionServiceError(409, "Cannot allocate a voided payment.")

        locked_treatments = await self._lock_patient_treatments(int(payment.patient_id))

        # 3. Re-read all mutable totals strictly under locks.
        payment_available = await self._receipt_credit(payment)
        if payment_available <= Decimal("0.00"):
            raise CommissionServiceError(409, "Payment is already fully allocated.")

        zone = await get_tenant_timezone(self.db, self.tenant_id)
        today = tenant_local_date(zone, now_utc=_utc_now_naive())
        paid_on = tenant_local_date(zone, now_utc=payment.date)
        eff_date = allocation_date or paid_on
        # A late entry cannot earn commission against work performed after collection.
        # Only an explicit allocation can use the credit on a subsequent clinic day.
        cutoff = min(today, eff_date if explicit_splits is not None else paid_on)
        if expected_patient_id is not None and paid_on > eff_date:
            raise CommissionServiceError(422, "Payment is dated after allocation.")
        cash_state = await self._compute_patient_cash_and_allocation_state(
            int(payment.patient_id)
        )
        effective_available = min(
            payment_available,
            cash_state["patient_unallocated_net_cash"],
        )
        active_alloc_map = await self._active_allocated_by_treatment([t.id for t in locked_treatments])
        general_discounts = cash_state["general_discounts"]

        allocations_to_create: List[Tuple[models.Treatment, Decimal, str]] = []

        if explicit_splits is not None:
            if total_split > effective_available:
                raise CommissionServiceError(
                    422,
                    f"Explicit split total ({total_split}) exceeds allocatable funds ({effective_available}).",
                )
            treatments_by_id = {int(t.id): t for t in locked_treatments}
            for tid in sorted(requested_by_tid):
                tx = treatments_by_id.get(tid)
                if tx is None:
                    raise CommissionServiceError(
                        422,
                        f"Treatment {tid} is not eligible for payment patient/tenant.",
                    )
                eligible, reason = self._is_treatment_eligible(
                    tx, cutoff=cutoff, zone=zone
                )
                if not eligible:
                    raise CommissionServiceError(422, reason)
                tx_net = self._treatment_net(tx)
                unpaid = max(
                    Decimal("0.00"),
                    quantize_money(tx_net - active_alloc_map.get(tid, Decimal("0.00"))),
                )
                req_amt = requested_by_tid[tid]
                if req_amt > unpaid:
                    raise CommissionServiceError(
                        422,
                        f"Explicit split ({req_amt}) for treatment {tid} exceeds unpaid net ({unpaid}).",
                    )
                allocations_to_create.append((tx, req_amt, "explicit_split"))

            eligible_all = [
                t
                for t in locked_treatments
                if self._is_treatment_eligible(
                    t, cutoff=cutoff, zone=zone
                )[0]
            ]
            collectible_rem = self._patient_eligible_collectible_remaining(
                eligible_all, active_alloc_map, general_discounts
            )
            if total_split > collectible_rem:
                raise CommissionServiceError(
                    422,
                    f"Explicit split total ({total_split}) exceeds patient collectible balance ({collectible_rem}).",
                )
        else:
            eligible_treatments = [
                t
                for t in locked_treatments
                if self._is_treatment_eligible(
                    t, cutoff=cutoff, zone=zone
                )[0]
            ]
            eligible_treatments.sort(key=lambda t: (t.date or datetime.min, int(t.id)))
            collectible_rem = self._patient_eligible_collectible_remaining(
                eligible_treatments, active_alloc_map, general_discounts
            )
            remaining = min(effective_available, collectible_rem)
            for treatment in eligible_treatments:
                if remaining <= Decimal("0.00"):
                    break
                tx_net = self._treatment_net(treatment)
                already_alloc = active_alloc_map.get(int(treatment.id), Decimal("0.00"))
                unpaid = max(Decimal("0.00"), quantize_money(tx_net - already_alloc))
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

            # Strictly attribute to performing doctor (treatment.doctor_id), never assigned/payment doctor.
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
        if bool(getattr(treatment, "is_deleted", False)):
            return None
        status_norm = (getattr(treatment, "status", None) or "Done").strip().lower()
        if status_norm not in COMPLETED_TREATMENT_STATUSES:
            return None

        eff_policy = policy or await self.resolve_effective_policy(
            treatment.doctor_id, completion_date
        )
        if not eff_policy or eff_policy.model not in COMPLETION_MODELS:
            return None

        # Prevent duplicate completion postings on replay or repeated hooks.
        existing_comp = (
            await self.db.execute(
                select(DoctorCommissionPosting)
                .where(
                    DoctorCommissionPosting.tenant_id == self.tenant_id,
                    DoctorCommissionPosting.treatment_id == treatment.id,
                    DoctorCommissionPosting.basis_type == "completion",
                    DoctorCommissionPosting.status == "posted",
                )
                .order_by(DoctorCommissionPosting.id.desc())
            )
        ).scalars().first()
        if existing_comp is not None:
            return existing_comp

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

        # Cumulative net allocations INCLUDING this allocation (already flushed),
        # excluding voided payments and reversed allocations.
        cum_after = await self._active_allocated_for_treatment(int(treatment.id))
        ev_amount = quantize_money(as_decimal(allocation.amount))
        cum_before = max(Decimal("0.00"), quantize_money(cum_after - ev_amount))

        prior_base = max(Decimal("0.00"), quantize_money(cum_before - cost_deduction))
        new_base = max(Decimal("0.00"), quantize_money(cum_after - cost_deduction))

        # Check prior posted rows across ALL earned models for this treatment and doctor so
        # model switches never double-count active base or re-price earlier unposted/held slices.
        used_policy_ref = (
            eff_policy.post_departure_policy_ref
            if (is_post_departure and eff_policy.post_departure_policy_ref)
            else eff_policy.policy_ref
        )
        state = await self._load_treatment_earned_state(
            treatment_id=int(treatment.id),
            doctor_id=int(treatment.doctor_id),
            model=eff_policy.model,
        )
        bucket_key = (eff_policy.model, rate, used_policy_ref)
        delta_base = max(Decimal("0.00"), quantize_money(new_base - prior_base))
        posted_base_after = quantize_money(state["last_base_after"] + delta_base)
        if delta_base == Decimal("0.00"):
            delta = Decimal("0.00")
        else:
            b_base_after = quantize_money(
                state["bucket_base"].get(bucket_key, Decimal("0.00")) + delta_base
            )
            target_b = quantize_money(b_base_after * rate)
            delta = quantize_money(
                target_b - state["bucket_net"].get(bucket_key, Decimal("0.00"))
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
            base_amount_after=posted_base_after,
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

    async def _load_treatment_earned_state(
        self,
        *,
        treatment_id: int,
        doctor_id: int,
        model: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Load append-only posted state per (model, rate, policy_ref) bucket and per root allocation slice.

        For earned models (or ``model=None``), loads across ALL ``EARNED_MODELS`` so model switches
        share a single commissionable base timeline without double-counting or cross-model stranding.
        """
        alloc_rows = (
            await self.db.execute(
                select(PaymentAllocation.id, PaymentAllocation.reversal_of_id)
                .where(
                    PaymentAllocation.tenant_id == self.tenant_id,
                    PaymentAllocation.treatment_id == treatment_id,
                )
                .order_by(PaymentAllocation.id.asc())
            )
        ).all()
        parent_of: Dict[int, Optional[int]] = {
            int(aid): (int(pid) if pid is not None else None) for aid, pid in alloc_rows
        }
        root_of: Dict[int, int] = {}
        for aid in parent_of:
            cur: Optional[int] = aid
            visited: set[int] = set()
            while cur is not None and cur not in visited:
                visited.add(cur)
                nxt = parent_of.get(cur)
                if nxt is None:
                    break
                cur = nxt
            root_of[aid] = cur if cur is not None else aid

        model_filter = (
            DoctorCommissionPosting.model.in_(EARNED_MODELS)
            if (model is None or model in EARNED_MODELS)
            else DoctorCommissionPosting.model == model
        )
        postings = list(
            (
                await self.db.execute(
                    select(DoctorCommissionPosting)
                    .where(
                        DoctorCommissionPosting.tenant_id == self.tenant_id,
                        DoctorCommissionPosting.treatment_id == treatment_id,
                        DoctorCommissionPosting.doctor_id == doctor_id,
                        DoctorCommissionPosting.status == "posted",
                        model_filter,
                    )
                    .order_by(DoctorCommissionPosting.id.asc())
                )
            ).scalars().all()
        )

        prev_base = Decimal("0.00")
        current_net_posted = Decimal("0.00")
        bucket_base: Dict[Tuple[str, Decimal, str], Decimal] = {}
        bucket_net: Dict[Tuple[str, Decimal, str], Decimal] = {}
        bucket_rep_posting: Dict[Tuple[str, Decimal, str], DoctorCommissionPosting] = {}
        bucket_latest_id: Dict[Tuple[str, Decimal, str], int] = {}
        slice_base: Dict[int, Decimal] = {}
        slice_net: Dict[int, Decimal] = {}
        slice_key: Dict[int, Tuple[str, Decimal, str]] = {}
        slice_orig_posting: Dict[int, DoctorCommissionPosting] = {}
        slice_latest_id: Dict[int, int] = {}

        for p in postings:
            b_after = max(Decimal("0.00"), quantize_money(as_decimal(p.base_amount_after)))
            base_change = quantize_money(b_after - prev_base)
            prev_base = b_after
            p_delta = quantize_money(as_decimal(p.delta_amount))
            current_net_posted = quantize_money(current_net_posted + p_delta)

            key = (p.model, as_decimal(p.rate_snapshot), p.policy_ref)
            bucket_base[key] = max(
                Decimal("0.00"),
                quantize_money(bucket_base.get(key, Decimal("0.00")) + base_change),
            )
            bucket_net[key] = quantize_money(bucket_net.get(key, Decimal("0.00")) + p_delta)
            bucket_rep_posting[key] = p
            bucket_latest_id[key] = int(p.id)

            if p.payment_allocation_id is not None:
                raw_aid = int(p.payment_allocation_id)
                rid = root_of.get(raw_aid, raw_aid)
                slice_base[rid] = max(
                    Decimal("0.00"),
                    quantize_money(slice_base.get(rid, Decimal("0.00")) + base_change),
                )
                slice_net[rid] = quantize_money(slice_net.get(rid, Decimal("0.00")) + p_delta)
                if p.basis_type == "allocation" or rid not in slice_orig_posting:
                    slice_orig_posting[rid] = p
                    slice_key[rid] = key
                slice_latest_id[rid] = int(p.id)

        return {
            "postings": postings,
            "root_of": root_of,
            "current_net_posted": current_net_posted,
            "last_base_after": prev_base,
            "bucket_base": bucket_base,
            "bucket_net": bucket_net,
            "bucket_rep_posting": bucket_rep_posting,
            "bucket_latest_id": bucket_latest_id,
            "slice_base": slice_base,
            "slice_net": slice_net,
            "slice_key": slice_key,
            "slice_orig_posting": slice_orig_posting,
            "slice_latest_id": slice_latest_id,
        }

    async def _post_earned_reversals(
        self,
        *,
        treatment: models.Treatment,
        doctor_id: int,
        eff_model: str,
        eff_rate: Decimal,
        eff_policy_ref: str,
        policy_id: Optional[int],
        original_allocation_id: Optional[int],
        base_before: Decimal,
        base_after: Decimal,
        event_date: date,
        basis_type: str,
        cum_after_rev: Optional[Decimal] = None,
        emit_zero_if_noop: bool = False,
    ) -> List[DoctorCommissionPosting]:
        """Post append-only cumulative reversals preserving original model/rate/policy and zero-base closure."""
        state = await self._load_treatment_earned_state(
            treatment_id=int(treatment.id),
            doctor_id=doctor_id,
            model=eff_model,
        )
        posting_period = await self.resolve_open_posting_period(event_date)
        created: List[DoctorCommissionPosting] = []

        def _emit(
            alloc_id: Optional[int],
            pol_id: Optional[int],
            row_model: str,
            pol_ref: str,
            rate_snap: Decimal,
            base_val: Decimal,
            delta_val: Decimal,
        ) -> None:
            row = DoctorCommissionPosting(
                tenant_id=self.tenant_id,
                doctor_id=doctor_id,
                treatment_id=treatment.id,
                payment_allocation_id=alloc_id,
                policy_id=pol_id,
                policy_ref=pol_ref,
                model=row_model,
                basis_date=event_date,
                posting_period=posting_period,
                basis_type=basis_type,
                rate_snapshot=rate_snap,
                base_amount_after=quantize_money(base_val),
                delta_amount=quantize_money(delta_val),
                status="posted",
            )
            self.db.add(row)
            created.append(row)

        current_net = state["current_net_posted"]
        posted_base_before = state["last_base_after"]
        needed_drop = max(Decimal("0.00"), quantize_money(base_before - base_after))
        if cum_after_rev is not None and cum_after_rev == Decimal("0.00"):
            posted_base_after = Decimal("0.00")
        elif base_after == Decimal("0.00") and all(
            k[0] == eff_model for k, net in state["bucket_net"].items() if net > Decimal("0.00")
        ):
            posted_base_after = Decimal("0.00")
        else:
            posted_base_after = max(Decimal("0.00"), quantize_money(posted_base_before - needed_drop))
        effective_drop = max(Decimal("0.00"), quantize_money(posted_base_before - posted_base_after))

        target_key = (eff_model, eff_rate, eff_policy_ref)
        existing_keys = set(state["bucket_net"].keys())
        root_of = state["root_of"]
        target_root = (
            root_of.get(int(original_allocation_id), int(original_allocation_id))
            if original_allocation_id is not None
            else None
        )

        # Rule 1: Zero-base closure guarantees exact 0.00 residual on every positive bucket.
        if posted_base_after == Decimal("0.00"):
            pos_buckets = [
                k for k, net in state["bucket_net"].items() if net > Decimal("0.00")
            ]
            pos_buckets.sort(
                key=lambda k: (1 if k == target_key else 0, state["bucket_latest_id"].get(k, 0)),
                reverse=True,
            )
            running_base = posted_base_before
            n = len(pos_buckets)
            for idx, k in enumerate(pos_buckets):
                b_model, b_rate, b_ref = k
                b_net = state["bucket_net"][k]
                b_drop = state["bucket_base"].get(k, Decimal("0.00"))
                running_base = (
                    Decimal("0.00")
                    if idx == n - 1
                    else max(Decimal("0.00"), quantize_money(running_base - b_drop))
                )
                rep = state["bucket_rep_posting"][k]
                alloc_id = (
                    original_allocation_id
                    if (k == target_key and original_allocation_id is not None)
                    else rep.payment_allocation_id
                )
                _emit(alloc_id, rep.policy_id, b_model, b_ref, b_rate, running_base, quantize_money(-b_net))
            if not created and emit_zero_if_noop:
                _emit(
                    original_allocation_id,
                    policy_id,
                    eff_model,
                    eff_policy_ref,
                    eff_rate,
                    Decimal("0.00"),
                    Decimal("0.00"),
                )
            if created:
                await self.db.flush()
            return created

        # Rule 2: No positive earned base drop or nothing posted -> zero clawback.
        if effective_drop <= Decimal("0.00") or current_net <= Decimal("0.00"):
            if emit_zero_if_noop:
                _emit(
                    original_allocation_id,
                    policy_id,
                    eff_model,
                    eff_policy_ref,
                    eff_rate,
                    posted_base_after,
                    Decimal("0.00"),
                )
                await self.db.flush()
            return created

        # Rule 3: Single-bucket cumulative reversal mirrors forward rounding in any order.
        if existing_keys == {target_key}:
            target_cum = quantize_money(posted_base_after * eff_rate)
            raw_delta = quantize_money(target_cum - current_net)
            delta = max(quantize_money(-current_net), min(Decimal("0.00"), raw_delta))
            _emit(
                original_allocation_id,
                policy_id,
                eff_model,
                eff_policy_ref,
                eff_rate,
                posted_base_after,
                delta,
            )
            await self.db.flush()
            return created

        # Rule 4: Mixed-model / mixed-rate / cost-recovery-spill attributed deterministically
        # (PROVISIONAL target-slice-then-LIFO pending owner decision on early cost-recovery void order)
        # at each slice's original model, rate_snapshot, and policy_ref.
        rem_drop = effective_drop
        running_base = posted_base_before
        b_base = dict(state["bucket_base"])
        b_net = dict(state["bucket_net"])
        s_base = dict(state["slice_base"])
        s_net = dict(state["slice_net"])

        candidates: List[Tuple[int, Optional[int]]] = []
        if target_root is not None and s_base.get(target_root, Decimal("0.00")) > Decimal("0.00"):
            candidates.append((target_root, original_allocation_id))

        other_rids = [
            rid
            for rid in state["slice_orig_posting"]
            if rid != target_root
            and (
                s_base.get(rid, Decimal("0.00")) > Decimal("0.00")
                or s_net.get(rid, Decimal("0.00")) > Decimal("0.00")
            )
        ]
        other_rids.sort(key=lambda rid: state["slice_latest_id"].get(rid, 0), reverse=True)
        for rid in other_rids:
            orig_p = state["slice_orig_posting"][rid]
            candidates.append((rid, orig_p.payment_allocation_id))

        for rid, alloc_id_for_row in candidates:
            if rem_drop <= Decimal("0.00"):
                break
            avail_base = s_base.get(rid, Decimal("0.00"))
            if avail_base <= Decimal("0.00"):
                continue
            take_base = min(rem_drop, avail_base)
            k = state["slice_key"].get(rid)
            orig_p = state["slice_orig_posting"].get(rid)
            if k is None or orig_p is None:
                continue
            k_model, k_rate, k_ref = k
            cur_b_base = b_base.get(k, Decimal("0.00"))
            cur_b_net = b_net.get(k, Decimal("0.00"))
            new_b_base = max(Decimal("0.00"), quantize_money(cur_b_base - take_base))
            target_b_net = (
                Decimal("0.00")
                if new_b_base == Decimal("0.00")
                else quantize_money(new_b_base * k_rate)
            )
            delta = max(
                quantize_money(-cur_b_net),
                min(Decimal("0.00"), quantize_money(target_b_net - cur_b_net)),
            )
            rem_drop = quantize_money(rem_drop - take_base)
            running_base = (
                posted_base_after
                if rem_drop <= Decimal("0.00")
                else max(posted_base_after, quantize_money(running_base - take_base))
            )
            b_base[k] = new_b_base
            b_net[k] = quantize_money(cur_b_net + delta)
            s_base[rid] = max(Decimal("0.00"), quantize_money(avail_base - take_base))
            s_net[rid] = max(Decimal("0.00"), quantize_money(s_net.get(rid, Decimal("0.00")) + delta))
            _emit(alloc_id_for_row, orig_p.policy_id, k_model, k_ref, k_rate, running_base, delta)

        # Fallback if remaining drop was not covered by slice-linked postings (e.g. explicit override).
        if rem_drop > Decimal("0.00"):
            pos_buckets = [k for k, net in b_net.items() if net > Decimal("0.00")]
            pos_buckets.sort(
                key=lambda k: (1 if k == target_key else 0, state["bucket_latest_id"].get(k, 0)),
                reverse=True,
            )
            for k in pos_buckets:
                if rem_drop <= Decimal("0.00"):
                    break
                cur_b_base = b_base.get(k, Decimal("0.00"))
                cur_b_net = b_net.get(k, Decimal("0.00"))
                take_base = min(rem_drop, cur_b_base) if cur_b_base > Decimal("0.00") else rem_drop
                k_model, k_rate, k_ref = k
                new_b_base = max(Decimal("0.00"), quantize_money(cur_b_base - take_base))
                target_b_net = (
                    Decimal("0.00")
                    if new_b_base == Decimal("0.00")
                    else quantize_money(new_b_base * k_rate)
                )
                delta = max(
                    quantize_money(-cur_b_net),
                    min(Decimal("0.00"), quantize_money(target_b_net - cur_b_net)),
                )
                rem_drop = quantize_money(rem_drop - take_base)
                running_base = (
                    posted_base_after
                    if rem_drop <= Decimal("0.00")
                    else max(posted_base_after, quantize_money(running_base - take_base))
                )
                b_base[k] = new_b_base
                b_net[k] = quantize_money(cur_b_net + delta)
                rep = state["bucket_rep_posting"][k]
                _emit(
                    rep.payment_allocation_id,
                    rep.policy_id,
                    k_model,
                    k_ref,
                    k_rate,
                    running_base,
                    delta,
                )

        if not created and emit_zero_if_noop:
            _emit(
                original_allocation_id,
                policy_id,
                eff_model,
                eff_policy_ref,
                eff_rate,
                posted_base_after,
                Decimal("0.00"),
            )
        if created:
            await self.db.flush()
        return created

    async def _post_reversal_for_slice(
        self,
        *,
        treatment: models.Treatment,
        orig_posting: DoctorCommissionPosting,
        original_allocation_id: int,
        reversal_amount: Decimal,
        event_date: date,
        basis_type: str,
        cum_after_override: Optional[Decimal] = None,
    ) -> List[DoctorCommissionPosting]:
        """Post clawback/reversal row(s) preserving original slice doctor, model, rate, policy_ref, and exact rounding."""
        rev_amt = quantize_money(as_decimal(reversal_amount))
        eff_model = orig_posting.model
        eff_rate = as_decimal(orig_posting.rate_snapshot)
        eff_policy_ref = orig_posting.policy_ref

        if eff_model in EARNED_MODELS:
            _, lab_cost, material_cost = await self._treatment_costs(treatment)
            cost_deduction = self._cost_deduction_for_model(eff_model, lab_cost, material_cost)
            cum_after_rev = (
                quantize_money(cum_after_override)
                if cum_after_override is not None
                else await self._active_allocated_for_treatment(int(treatment.id))
            )
            cum_before_rev = quantize_money(cum_after_rev + rev_amt)
            base_before = max(Decimal("0.00"), quantize_money(cum_before_rev - cost_deduction))
            base_after = max(Decimal("0.00"), quantize_money(cum_after_rev - cost_deduction))
            return await self._post_earned_reversals(
                treatment=treatment,
                doctor_id=int(orig_posting.doctor_id),
                eff_model=eff_model,
                eff_rate=eff_rate,
                eff_policy_ref=eff_policy_ref,
                policy_id=orig_posting.policy_id,
                original_allocation_id=original_allocation_id,
                base_before=base_before,
                base_after=base_after,
                event_date=event_date,
                basis_type=basis_type,
                cum_after_rev=cum_after_rev,
                emit_zero_if_noop=True,
            )

        state = await self._load_treatment_earned_state(
            treatment_id=int(treatment.id),
            doctor_id=int(orig_posting.doctor_id),
            model=eff_model,
        )
        base_after = Decimal("0.00")
        delta = quantize_money(-rev_amt * eff_rate)
        cur_net = state["current_net_posted"]
        if cur_net >= Decimal("0.00"):
            delta = max(quantize_money(-cur_net), delta)

        posting_period = await self.resolve_open_posting_period(event_date)
        posting = DoctorCommissionPosting(
            tenant_id=self.tenant_id,
            doctor_id=orig_posting.doctor_id,
            treatment_id=treatment.id,
            payment_allocation_id=original_allocation_id,
            policy_id=orig_posting.policy_id,
            policy_ref=eff_policy_ref,
            model=eff_model,
            basis_date=event_date,
            posting_period=posting_period,
            basis_type=basis_type,
            rate_snapshot=eff_rate,
            base_amount_after=base_after,
            delta_amount=delta,
            status="posted",
        )
        self.db.add(posting)
        await self.db.flush()
        return [posting]

    async def _reduce_allocations_lifo(
        self,
        allocations: Sequence[PaymentAllocation],
        reduce_amount: Decimal,
        *,
        treatments_by_id: Dict[int, models.Treatment],
        event_date: date,
        reason_mode: str,
        basis_type: str,
    ) -> List[DoctorCommissionPosting]:
        """Reduce active allocations LIFO, preserving historical rows via reversal_of_id remainders."""
        remaining = quantize_money(as_decimal(reduce_amount))
        postings: List[DoctorCommissionPosting] = []
        for alloc in allocations:
            if remaining <= Decimal("0.00"):
                break
            if alloc.is_reversed:
                continue
            alloc_amt = quantize_money(as_decimal(alloc.amount))
            take = min(alloc_amt, remaining)
            alloc.is_reversed = True
            alloc.reversed_at = _utc_now_naive()
            if alloc_amt > take:
                remainder = PaymentAllocation(
                    tenant_id=self.tenant_id,
                    payment_id=alloc.payment_id,
                    treatment_id=alloc.treatment_id,
                    amount=quantize_money(alloc_amt - take),
                    allocation_date=alloc.allocation_date,
                    allocation_mode=reason_mode,
                    reversal_of_id=alloc.id,
                    created_by_user_id=alloc.created_by_user_id,
                    notes=f"Remainder after {reason_mode} ({take})",
                )
                self.db.add(remainder)
            await self.db.flush()

            orig_posting = await self._resolve_original_posting_for_allocation(alloc)
            if orig_posting is not None and orig_posting.status == "posted":
                tx = treatments_by_id.get(int(alloc.treatment_id))
                if tx is not None:
                    rev_postings = await self._post_reversal_for_slice(
                        treatment=tx,
                        orig_posting=orig_posting,
                        original_allocation_id=int(alloc.id),
                        reversal_amount=take,
                        event_date=event_date,
                        basis_type=basis_type,
                    )
                    postings.extend(rev_postings)
            remaining = quantize_money(remaining - take)
        return postings

    async def reverse_allocations_for_voided_payment(
        self,
        payment: models.Payment,
        *,
        event_date: date,
        commit: bool = False,
    ) -> List[DoctorCommissionPosting]:
        """Reverse all active payment_allocations for a voided payment and reconcile patient excess.

        Caller holds Patient -> Payment locks on PostgreSQL and has already flushed
        ``payment.is_voided = True``. Locks ALL patient Treatments in ascending id order,
        then PaymentAllocations in ascending id order, and posts compensating original-rate
        reversals for both the voided payment's own slices and any remaining patient-level
        allocation excess across other active payments (e.g. after prior refunds/transfers).
        """
        locked_treatments = await self._lock_patient_treatments(int(payment.patient_id))
        treatments_by_id = {int(t.id): t for t in locked_treatments}

        alloc_stmt = (
            select(PaymentAllocation)
            .where(
                PaymentAllocation.tenant_id == self.tenant_id,
                PaymentAllocation.payment_id == payment.id,
                PaymentAllocation.is_reversed.is_(False),
            )
            .order_by(PaymentAllocation.id.asc())
            .execution_options(populate_existing=True)
        )
        if _is_postgres_session(self.db):
            alloc_stmt = alloc_stmt.with_for_update()
        locked_allocs = list((await self.db.execute(alloc_stmt)).scalars().all())

        # Process LIFO (highest id first) after acquiring deadlock-free ascending locks.
        # Because payment.is_voided = True is already flushed, track unprocessed slices on the
        # same treatment so each reversal steps cum_after cleanly instead of jumping straight to 0.
        postings: List[DoctorCommissionPosting] = []
        sorted_allocs = sorted(locked_allocs, key=lambda a: int(a.id), reverse=True)
        for idx, alloc in enumerate(sorted_allocs):
            alloc_amt = quantize_money(as_decimal(alloc.amount))
            alloc.is_reversed = True
            alloc.reversed_at = _utc_now_naive()
            await self.db.flush()

            orig_posting = await self._resolve_original_posting_for_allocation(alloc)
            if orig_posting is not None and orig_posting.status == "posted":
                tx = treatments_by_id.get(int(alloc.treatment_id))
                if tx is not None:
                    remaining_unprocessed_on_tx = quantize_money(
                        sum(
                            (
                                as_decimal(later.amount)
                                for later in sorted_allocs[idx + 1 :]
                                if int(later.treatment_id) == int(tx.id)
                                and not later.is_reversed
                            ),
                            Decimal("0.00"),
                        )
                    )
                    active_now = await self._active_allocated_for_treatment(int(tx.id))
                    cum_after_override = quantize_money(active_now + remaining_unprocessed_on_tx)
                    rev_postings = await self._post_reversal_for_slice(
                        treatment=tx,
                        orig_posting=orig_posting,
                        original_allocation_id=int(alloc.id),
                        reversal_amount=alloc_amt,
                        event_date=event_date,
                        basis_type="reversal",
                        cum_after_override=cum_after_override,
                    )
                    postings.extend(rev_postings)

        # Unconditionally reconcile any remaining patient-level excess above net cash
        # (covers multi-payment + refund/transfer histories where voided payment held 0 or partial allocs).
        postings.extend(
            await self.reconcile_patient_allocations_after_adjustment(
                int(payment.patient_id),
                event_date=event_date,
                reason_mode="void_remainder",
                basis_type="reversal",
                commit=False,
            )
        )

        if commit:
            await self.db.commit()
        return postings

    async def reconcile_patient_allocations_after_adjustment(
        self,
        patient_id: int,
        *,
        event_date: date,
        preferred_doctor_id: Optional[int] = None,
        reason_mode: str = "refund_remainder",
        basis_type: str = "refund_clawback",
        commit: bool = False,
    ) -> List[DoctorCommissionPosting]:
        """Reconcile active payment_allocations after a patient adjustment or void is flushed.

        Caller already holds the Patient row lock. Locks Treatments -> PaymentAllocations (id ASC).
        """
        locked_treatments = await self._lock_patient_treatments(int(patient_id))
        if not locked_treatments:
            return []
        treatments_by_id = {int(t.id): t for t in locked_treatments}

        alloc_stmt = (
            select(PaymentAllocation)
            .join(models.Payment, PaymentAllocation.payment_id == models.Payment.id)
            .where(
                PaymentAllocation.tenant_id == self.tenant_id,
                PaymentAllocation.is_reversed.is_(False),
                models.Payment.tenant_id == self.tenant_id,
                models.Payment.patient_id == patient_id,
                models.Payment.is_voided.is_(False),
            )
            .order_by(PaymentAllocation.id.asc())
            .execution_options(populate_existing=True)
        )
        if _is_postgres_session(self.db):
            alloc_stmt = alloc_stmt.with_for_update(of=PaymentAllocation)
        active_allocs = list((await self.db.execute(alloc_stmt)).scalars().all())
        if not active_allocs:
            return []

        cash_state = await self._compute_patient_cash_and_allocation_state(int(patient_id))
        net_paid = cash_state["patient_net_cash"]

        eligible_treatments = [
            t
            for t in locked_treatments
            if not bool(getattr(t, "is_deleted", False))
            and (getattr(t, "status", None) or "Done").strip().lower()
            not in INELIGIBLE_TREATMENT_STATUSES
        ]
        eligible_net_total = sum(
            (self._treatment_net(t) for t in eligible_treatments),
            Decimal("0.00"),
        )
        eligible_after_discounts = max(
            Decimal("0.00"),
            quantize_money(eligible_net_total - cash_state["general_discounts"]),
        )
        max_allowed = max(Decimal("0.00"), min(net_paid, eligible_after_discounts))
        total_active = cash_state["patient_total_active_allocs"]
        if total_active <= max_allowed:
            return []

        excess = quantize_money(total_active - max_allowed)
        ordered_lifo = sorted(
            active_allocs,
            key=lambda a: (
                1
                if (
                    preferred_doctor_id is not None
                    and treatments_by_id.get(int(a.treatment_id)) is not None
                    and treatments_by_id[int(a.treatment_id)].doctor_id == preferred_doctor_id
                )
                else 0,
                a.allocation_date,
                int(a.id),
            ),
            reverse=True,
        )
        postings = await self._reduce_allocations_lifo(
            ordered_lifo,
            excess,
            treatments_by_id=treatments_by_id,
            event_date=event_date,
            reason_mode=reason_mode,
            basis_type=basis_type,
        )
        if commit:
            await self.db.commit()
        return postings

    async def reconcile_treatment_correction(
        self,
        treatment: models.Treatment,
        *,
        event_date: date,
        force_zero: bool = False,
        commit: bool = False,
    ) -> List[DoctorCommissionPosting]:
        """Reconcile allocations and completion postings when a treatment is corrected or deleted.

        Acquires canonical locks: Patient -> Treatment -> PaymentAllocations (id ASC).
        Preserves historical rows and closed periods by posting adjustments into the open period.
        """
        from backend.services.billing_service import lock_patients_in_order

        if treatment.patient_id is not None:
            await lock_patients_in_order(self.db, self.tenant_id, [int(treatment.patient_id)])

        tx_stmt = (
            select(models.Treatment)
            .where(
                models.Treatment.id == treatment.id,
                models.Treatment.tenant_id == self.tenant_id,
            )
            .execution_options(populate_existing=True)
        )
        if _is_postgres_session(self.db):
            tx_stmt = tx_stmt.with_for_update()
        locked_tx = (await self.db.execute(tx_stmt)).scalars().first()
        if locked_tx is None:
            return []

        status_norm = (getattr(locked_tx, "status", None) or "Done").strip().lower()
        if force_zero or bool(locked_tx.is_deleted) or status_norm in INELIGIBLE_TREATMENT_STATUSES:
            new_eligible_net = Decimal("0.00")
        else:
            new_eligible_net = self._treatment_net(locked_tx)

        alloc_stmt = (
            select(PaymentAllocation)
            .join(models.Payment, PaymentAllocation.payment_id == models.Payment.id)
            .where(
                PaymentAllocation.tenant_id == self.tenant_id,
                PaymentAllocation.treatment_id == locked_tx.id,
                PaymentAllocation.is_reversed.is_(False),
                models.Payment.tenant_id == self.tenant_id,
                models.Payment.is_voided.is_(False),
            )
            .order_by(PaymentAllocation.id.asc())
            .execution_options(populate_existing=True)
        )
        if _is_postgres_session(self.db):
            alloc_stmt = alloc_stmt.with_for_update(of=PaymentAllocation)
        active_allocs = list((await self.db.execute(alloc_stmt)).scalars().all())

        postings: List[DoctorCommissionPosting] = []
        total_active = quantize_money(
            sum((as_decimal(a.amount) for a in active_allocs), Decimal("0.00"))
        )
        if total_active > new_eligible_net:
            excess = quantize_money(total_active - new_eligible_net)
            ordered_lifo = sorted(
                active_allocs,
                key=lambda a: (a.allocation_date, int(a.id)),
                reverse=True,
            )
            postings.extend(
                await self._reduce_allocations_lifo(
                    ordered_lifo,
                    excess,
                    treatments_by_id={int(locked_tx.id): locked_tx},
                    event_date=event_date,
                    reason_mode="correction_remainder",
                    basis_type="reversal",
                )
            )

        # Reconcile completion-bound commission postings (models 1 & 2), if any exist.
        comp_postings = list(
            (
                await self.db.execute(
                    select(DoctorCommissionPosting)
                    .where(
                        DoctorCommissionPosting.tenant_id == self.tenant_id,
                        DoctorCommissionPosting.treatment_id == locked_tx.id,
                        DoctorCommissionPosting.basis_type.in_(
                            ("completion", "completion_correction")
                        ),
                        DoctorCommissionPosting.status == "posted",
                    )
                    .order_by(DoctorCommissionPosting.id.asc())
                )
            ).scalars().all()
        )
        if comp_postings:
            orig_comp = comp_postings[0]
            already_posted = quantize_money(
                sum((as_decimal(p.delta_amount) for p in comp_postings), Decimal("0.00"))
            )
            orig_rate = as_decimal(orig_comp.rate_snapshot)
            if new_eligible_net == Decimal("0.00"):
                new_base = Decimal("0.00")
            elif orig_comp.model == "net_production":
                new_base = new_eligible_net
            else:
                _, lab_cost, _ = await self._treatment_costs(locked_tx)
                new_base = max(Decimal("0.00"), quantize_money(new_eligible_net - lab_cost))
            target = quantize_money(new_base * orig_rate)
            delta = quantize_money(target - already_posted)
            if delta != Decimal("0.00"):
                posting_period = await self.resolve_open_posting_period(event_date)
                corr_posting = DoctorCommissionPosting(
                    tenant_id=self.tenant_id,
                    doctor_id=orig_comp.doctor_id,
                    treatment_id=locked_tx.id,
                    policy_id=orig_comp.policy_id,
                    policy_ref=orig_comp.policy_ref,
                    model=orig_comp.model,
                    basis_date=event_date,
                    posting_period=posting_period,
                    basis_type="completion_correction",
                    rate_snapshot=orig_rate,
                    base_amount_after=new_base,
                    delta_amount=delta,
                    status="posted",
                )
                self.db.add(corr_posting)
                await self.db.flush()
                postings.append(corr_posting)

        if commit:
            await self.db.commit()
        return postings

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
        from backend.services.billing_service import lock_patients_in_order

        rev_amt = _parse_money_strict(reversal_amount, "reversal_amount")
        if rev_amt <= Decimal("0.00"):
            raise CommissionServiceError(422, "reversal_amount must be positive.")

        # Discover patient_id / payment_id for canonical lock order:
        # Patient -> Payment (if alloc) -> Treatment -> PaymentAllocation (if alloc).
        tx_owner_patient_id = (
            await self.db.execute(
                select(models.Treatment.patient_id).where(
                    models.Treatment.id == treatment_id,
                    models.Treatment.tenant_id == self.tenant_id,
                )
            )
        ).scalar_one_or_none()
        if tx_owner_patient_id is None:
            return None

        alloc_payment_id: Optional[int] = None
        if original_allocation_id is not None:
            alloc_preview = (
                await self.db.execute(
                    select(PaymentAllocation.payment_id, PaymentAllocation.treatment_id).where(
                        PaymentAllocation.id == original_allocation_id,
                        PaymentAllocation.tenant_id == self.tenant_id,
                    )
                )
            ).first()
            if alloc_preview is not None:
                if int(alloc_preview.treatment_id) != int(treatment_id):
                    raise CommissionServiceError(
                        422, "Allocation does not belong to the specified treatment."
                    )
                alloc_payment_id = int(alloc_preview.payment_id)

        await lock_patients_in_order(self.db, self.tenant_id, [int(tx_owner_patient_id)])

        if alloc_payment_id is not None and _is_postgres_session(self.db):
            await self.db.execute(
                select(models.Payment.id)
                .where(
                    models.Payment.id == alloc_payment_id,
                    models.Payment.tenant_id == self.tenant_id,
                )
                .with_for_update()
            )

        tx_stmt = (
            select(models.Treatment)
            .where(
                models.Treatment.id == treatment_id,
                models.Treatment.tenant_id == self.tenant_id,
            )
            .execution_options(populate_existing=True)
        )
        if _is_postgres_session(self.db):
            tx_stmt = tx_stmt.with_for_update()
        treatment = (await self.db.execute(tx_stmt)).scalars().first()
        if not treatment:
            return None

        alloc_row: Optional[PaymentAllocation] = None
        if original_allocation_id is not None:
            alloc_stmt = (
                select(PaymentAllocation)
                .where(
                    PaymentAllocation.id == original_allocation_id,
                    PaymentAllocation.tenant_id == self.tenant_id,
                )
                .execution_options(populate_existing=True)
            )
            if _is_postgres_session(self.db):
                alloc_stmt = alloc_stmt.with_for_update()
            alloc_row = (await self.db.execute(alloc_stmt)).scalars().first()
            if alloc_row is not None and alloc_row.is_reversed:
                raise CommissionServiceError(409, "Payment allocation is already reversed.")

        # Resolve original rate/policy_ref/doctor_id from original allocation posting if available.
        orig_posting: Optional[DoctorCommissionPosting] = None
        if alloc_row is not None:
            orig_posting = await self._resolve_original_posting_for_allocation(alloc_row)
            if orig_posting is not None and orig_posting.status == "held_for_review":
                alloc_row.is_reversed = True
                alloc_row.reversed_at = _utc_now_naive()
                if commit:
                    await self.db.commit()
                else:
                    await self.db.flush()
                return None

        if orig_posting is None and original_allocation_id is None:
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

        target_doctor_id = (
            orig_posting.doctor_id if orig_posting is not None else treatment.doctor_id
        )
        if target_doctor_id is None:
            if alloc_row is not None:
                alloc_row.is_reversed = True
                alloc_row.reversed_at = _utc_now_naive()
                if commit:
                    await self.db.commit()
                else:
                    await self.db.flush()
            return None

        eff_model = model or (orig_posting.model if orig_posting else None)
        if not eff_model:
            eff_policy = await self.resolve_effective_policy(target_doctor_id, event_date)
            if not eff_policy:
                if alloc_row is not None:
                    alloc_row.is_reversed = True
                    alloc_row.reversed_at = _utc_now_naive()
                    if commit:
                        await self.db.commit()
                    else:
                        await self.db.flush()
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

        if alloc_row is not None:
            alloc_row.is_reversed = True
            alloc_row.reversed_at = _utc_now_naive()
            await self.db.flush()

        # Compute earned base reduction obeying cost-first recovery (zero clawback on unearned portion).
        basis_type = "refund_clawback" if original_allocation_id is None else "reversal"
        if eff_model in EARNED_MODELS:
            _, lab_cost, material_cost = await self._treatment_costs(treatment)
            cost_deduction = self._cost_deduction_for_model(eff_model, lab_cost, material_cost)
            cum_after_rev = await self._active_allocated_for_treatment(int(treatment.id))
            if alloc_row is None:
                state = await self._load_treatment_earned_state(
                    treatment_id=int(treatment.id),
                    doctor_id=int(target_doctor_id),
                    model=eff_model,
                )
                if state["postings"]:
                    base_before = state["last_base_after"]
                    base_after = max(Decimal("0.00"), quantize_money(base_before - rev_amt))
                else:
                    cum_before_rev = cum_after_rev
                    cum_after_rev = max(Decimal("0.00"), quantize_money(cum_before_rev - rev_amt))
                    base_before = max(Decimal("0.00"), quantize_money(cum_before_rev - cost_deduction))
                    base_after = max(Decimal("0.00"), quantize_money(cum_after_rev - cost_deduction))
            else:
                cum_before_rev = quantize_money(cum_after_rev + rev_amt)
                base_before = max(Decimal("0.00"), quantize_money(cum_before_rev - cost_deduction))
                base_after = max(Decimal("0.00"), quantize_money(cum_after_rev - cost_deduction))

            created = await self._post_earned_reversals(
                treatment=treatment,
                doctor_id=int(target_doctor_id),
                eff_model=eff_model,
                eff_rate=eff_rate,
                eff_policy_ref=eff_policy_ref,
                policy_id=policy_id,
                original_allocation_id=original_allocation_id,
                base_before=base_before,
                base_after=base_after,
                event_date=event_date,
                basis_type=basis_type,
                cum_after_rev=(None if alloc_row is None else cum_after_rev),
                emit_zero_if_noop=True,
            )
            posting = created[0]
            if commit:
                await self.db.commit()
                await self.db.refresh(posting)
            return posting

        state = await self._load_treatment_earned_state(
            treatment_id=int(treatment.id),
            doctor_id=int(target_doctor_id),
            model=eff_model,
        )
        base_after = Decimal("0.00")
        delta = quantize_money(-rev_amt * eff_rate)
        cur_net = state["current_net_posted"]
        if cur_net >= Decimal("0.00"):
            delta = max(quantize_money(-cur_net), delta)

        posting_period = await self.resolve_open_posting_period(event_date)
        posting = DoctorCommissionPosting(
            tenant_id=self.tenant_id,
            doctor_id=target_doctor_id,
            treatment_id=treatment.id,
            payment_allocation_id=original_allocation_id,
            policy_id=policy_id,
            policy_ref=eff_policy_ref,
            model=eff_model,
            basis_date=event_date,
            posting_period=posting_period,
            basis_type=basis_type,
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
