"""Unified billing service enforcing tenant-business-day and active-treatment semantics."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Iterable, Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend import models, schemas
from backend.core.money import as_decimal, quantize_money
from backend.core.permissions import DOCTOR_ROLES
from backend.crud import billing as billing_crud
from backend.crud import reporting as reporting_crud
from backend.services.patient_account_adjustment_service import (
    query_adjustment_summary_totals,
)
from backend.services.tenant_time_service import (
    TenantTimeContext,
    get_tenant_time_context,
)
from backend.utils.audit_logger import log_admin_action
from backend.utils.tenant_time import tenant_day_utc_bounds_naive, utc_now_naive


class PaymentAlreadyVoidedError(Exception):
    """Raised when attempting to void an already-voided payment."""

    code = "payment_already_voided"


class PaymentVoidConflictError(Exception):
    """Raised when voiding a payment would violate unspent paid balance."""

    code = "payment_void_exceeds_unspent_paid_balance"


def _is_postgres_session(db: AsyncSession) -> bool:
    bind = getattr(db, "bind", None)
    if bind is None:
        sync_sess = getattr(db, "sync_session", None)
        bind = getattr(sync_sess, "bind", None) if sync_sess is not None else None
    dialect = getattr(bind, "dialect", None) if bind is not None else None
    return getattr(dialect, "name", None) == "postgresql"


async def lock_patients_in_order(
    db: AsyncSession,
    tenant_id: int,
    patient_ids: Iterable[int],
) -> list[models.Patient]:
    """Acquire row locks on participating patients in deterministic ascending id order."""
    ordered_ids = sorted({int(pid) for pid in patient_ids if pid is not None})
    if not ordered_ids:
        return []
    stmt = (
        select(models.Patient)
        .where(
            models.Patient.tenant_id == tenant_id,
            models.Patient.id.in_(ordered_ids),
        )
        .order_by(models.Patient.id.asc())
    )
    if _is_postgres_session(db):
        stmt = stmt.with_for_update()
    return list((await db.execute(stmt)).scalars().all())


class BillingService:
    """Service layer for billing and financial operations.

    ``doctor_patient_scope_id`` follows the established DENTIX financial
    visibility rule: doctor financial data is scoped by
    ``Patient.assigned_doctor_id`` rather than ``Payment.doctor_id``.
    """

    def __init__(
        self,
        db: AsyncSession,
        tenant_id: int,
        *,
        doctor_patient_scope_id: int | None = None,
        is_doctor: bool = False,
    ):
        self.db = db
        self.tenant_id = tenant_id
        self.doctor_patient_scope_id = doctor_patient_scope_id
        self.is_doctor = is_doctor
        self._time_context: TenantTimeContext | None = None

    async def _get_time_context(self) -> TenantTimeContext:
        if self._time_context is None:
            self._time_context = await get_tenant_time_context(
                self.db,
                self.tenant_id,
            )
        return self._time_context

    def _apply_patient_scope(self, stmt):
        if self.doctor_patient_scope_id is not None:
            stmt = stmt.where(
                models.Patient.assigned_doctor_id == self.doctor_patient_scope_id
            )
        return stmt

    async def _scalar(self, query) -> float:
        res = await self.db.scalar(query)
        return float(res or 0.0)

    async def ensure_commercial_writes_enabled(self) -> None:
        """Enforce commercial entitlement for financial/billing writes."""
        from fastapi import HTTPException
        from sqlalchemy.orm import selectinload
        from backend.core.config import get_subscription_enforcement_mode
        from backend.core.commercial_registry import CapabilityKey
        from backend.services.entitlement_service import EntitlementService

        mode = get_subscription_enforcement_mode()
        if mode in {"off", "observe"}:
            return
        if not self.tenant_id or not hasattr(self.db, "get"):
            return
        stmt = (
            select(models.Tenant)
            .options(selectinload(models.Tenant.subscription_plan))
            .where(models.Tenant.id == self.tenant_id)
        )
        res = await self.db.execute(stmt)
        tenant = res.scalar_one_or_none()
        if tenant:
            emergency_restrictions, commercial_overrides = (
                await EntitlementService.async_resolve_restrictions_and_overrides(
                    self.db, self.tenant_id
                )
            )
            eval_res = EntitlementService.evaluate_tenant_entitlements(
                tenant,
                override_mode=mode,
                emergency_restrictions=emergency_restrictions,
                commercial_overrides=commercial_overrides,
            )
            if not eval_res.can_write_billable:
                billing_dec = eval_res.commercial_decisions.get(CapabilityKey.BILLING.value, {})
                detail_msg = (
                    billing_dec.get("explanation_ar")
                    or billing_dec.get("explanation_en")
                    or eval_res.reason
                    or "انتهت صلاحية الاشتراك أو الباقة لا تتضمن خاصية الفواتير. يرجى التجديد للتمكن من الإضافة أو التعديل."
                )
                raise HTTPException(
                    status_code=403,
                    detail=detail_msg,
                )

    # --- Payment Operations ---
    async def create_payment(
        self,
        payment: schemas.PaymentCreate,
        doctor_id: int = None,
        commit: bool = True,
        *,
        defer_post_commit_effects: bool = False,
    ):
        await self.ensure_commercial_writes_enabled()
        if payment.amount <= 0:
            raise ValueError("Payment amount must be greater than zero")

        await lock_patients_in_order(self.db, self.tenant_id, [payment.patient_id])

        patient_stmt = select(models.Patient).where(
            models.Patient.id == payment.patient_id,
            models.Patient.tenant_id == self.tenant_id,
            models.Patient.is_deleted == False,  # noqa: E712
        )
        patient = (await self.db.execute(patient_stmt)).scalars().first()
        if not patient:
            raise ValueError("Patient not found")

        expected_file = getattr(payment, "expected_clinic_file_number", None)
        if expected_file is not None:
            from backend.services.patient_identity_service import verify_patient_identity

            await verify_patient_identity(
                self.db,
                self.tenant_id,
                payment.patient_id,
                expected_clinic_file_number=expected_file,
            )

        # Payment.date is optional in the API. Materialize it here instead of
        # relying on a SQLAlchemy column default after PaymentCreate has already
        # supplied an explicit None. Persist instant-like timestamps as UTC-naive
        # per the established DENTIX database convention.
        payment_date = payment.date
        if payment_date is None:
            payment_date = utc_now_naive()
        elif payment_date.tzinfo is not None:
            payment_date = payment_date.astimezone(timezone.utc).replace(tzinfo=None)
        payment = payment.model_copy(update={"date": payment_date})

        resolved_doctor_id = doctor_id if doctor_id is not None else payment.doctor_id
        if resolved_doctor_id is not None:
            # A provider may be a doctor or an owner/admin who also treats
            # patients, but never a receptionist/nurse/other non-provider and
            # never a user from another tenant.
            provider_stmt = select(models.User.id).where(
                models.User.id == resolved_doctor_id,
                models.User.tenant_id == self.tenant_id,
                models.User.role.in_(DOCTOR_ROLES),
            )
            provider_id = (await self.db.execute(provider_stmt)).scalar_one_or_none()
            if provider_id is None:
                raise ValueError("Doctor not found")
        else:
            doctor_stmt = (
                select(models.Treatment.doctor_id)
                .join(models.Patient, models.Treatment.patient_id == models.Patient.id)
                .join(models.User, models.Treatment.doctor_id == models.User.id)
                .where(
                    models.Treatment.patient_id == payment.patient_id,
                    models.Patient.tenant_id == self.tenant_id,
                    models.Patient.is_deleted == False,  # noqa: E712
                    models.Treatment.is_deleted == False,  # noqa: E712
                    models.Treatment.doctor_id.isnot(None),
                    models.User.tenant_id == self.tenant_id,
                    models.User.role.in_(DOCTOR_ROLES),
                )
                .order_by(models.Treatment.date.desc(), models.Treatment.id.desc())
                .limit(1)
            )
            resolved_doctor_id = (await self.db.execute(doctor_stmt)).scalar_one_or_none()

        crud_kwargs = {
            "db": self.db,
            "payment": payment,
            "tenant_id": self.tenant_id,
            "doctor_id": resolved_doctor_id,
            "commit": False if isinstance(self.db, AsyncSession) else commit,
        }
        if isinstance(self.db, AsyncSession) or defer_post_commit_effects:
            crud_kwargs["defer_post_commit_effects"] = True

        if not isinstance(self.db, AsyncSession):
            return await billing_crud.create_payment(**crud_kwargs)

        from backend.services.cache_service import invalidate_dashboard_cache
        from backend.services.commission_service import CommissionService

        try:
            created_payment = await billing_crud.create_payment(**crud_kwargs)
            if isinstance(created_payment, models.Payment):
                await CommissionService(self.db, self.tenant_id).allocate_payment(
                    created_payment.id,
                    commit=False,
                )
            if commit:
                await self.db.commit()
                if isinstance(created_payment, models.Payment):
                    await self.db.refresh(created_payment, attribute_names=["patient"])
                    _ = created_payment.patient.name if created_payment.patient else None
                if not defer_post_commit_effects:
                    invalidate_dashboard_cache(self.tenant_id)
                    billing_crud.schedule_dashboard_precompute(self.tenant_id)
            return created_payment
        except Exception:
            if commit:
                await self.db.rollback()
            raise

    async def void_payment(
        self,
        payment_id: int,
        actor_user: models.User,
        *,
        reason: str | None = None,
        commit: bool = True,
    ) -> models.Payment:
        """Auditably void a payment, reversing linked installment allocations once."""
        from backend.services.cache_service import invalidate_dashboard_cache

        await self.ensure_commercial_writes_enabled()

        # First locate patient_id so we lock Patient BEFORE Payment (matches refund/transfer lock order).
        owner_stmt = select(models.Payment.patient_id).where(
            models.Payment.id == payment_id,
            models.Payment.tenant_id == self.tenant_id,
        )
        patient_id = (await self.db.execute(owner_stmt)).scalar_one_or_none()
        if patient_id is None:
            raise LookupError("Payment not found")

        await lock_patients_in_order(self.db, self.tenant_id, [patient_id])

        pay_stmt = select(models.Payment).where(
            models.Payment.id == payment_id,
            models.Payment.tenant_id == self.tenant_id,
        )
        if _is_postgres_session(self.db):
            pay_stmt = pay_stmt.with_for_update()
        payment = (await self.db.execute(pay_stmt)).scalars().first()
        if payment is None:
            raise LookupError("Payment not found")
        if bool(payment.is_voided):
            raise PaymentAlreadyVoidedError("Payment is already voided.")

        # Compute unspent paid balance strictly from active payments and adjustments.
        active_pay_stmt = select(func.coalesce(func.sum(models.Payment.amount), 0)).where(
            models.Payment.tenant_id == self.tenant_id,
            models.Payment.patient_id == patient_id,
            models.Payment.is_voided.is_(False),
        )
        active_paid = quantize_money(as_decimal((await self.db.execute(active_pay_stmt)).scalar()))
        adj = await query_adjustment_summary_totals(
            self.db,
            self.tenant_id,
            patient_id=patient_id,
        )
        net_paid = quantize_money(active_paid + adj["cash_delta"])
        payment_amount = quantize_money(as_decimal(payment.amount))
        if net_paid - payment_amount < Decimal("0.00"):
            raise PaymentVoidConflictError(
                "Cannot void payment because its funds have already been refunded or transferred."
            )

        now_naive = utc_now_naive()
        now_aware = datetime.now(timezone.utc)
        payment.is_voided = True
        payment.voided_at = now_naive
        payment.voided_by_user_id = getattr(actor_user, "id", None)
        payment.void_reason = reason

        # Reverse active treatment commission allocations & reconcile patient-level excess
        # inside the same transaction while Patient -> Payment locks are held.
        # Flush first because AsyncSessionLocal uses autoflush=False and SQL net-cash sums
        # must observe payment.is_voided = TRUE.
        if isinstance(self.db, AsyncSession):
            from backend.services.commission_service import CommissionService

            await self.db.flush()
            comm_svc = CommissionService(self.db, self.tenant_id)
            await comm_svc.reverse_allocations_for_voided_payment(
                payment,
                event_date=await comm_svc._clinic_today(),
                commit=False,
            )

        # Reverse active installment allocations once (keep original records for audit trail).
        alloc_stmt = (
            select(models.InstallmentPaymentAllocation)
            .where(
                models.InstallmentPaymentAllocation.tenant_id == self.tenant_id,
                models.InstallmentPaymentAllocation.payment_id == payment.id,
                models.InstallmentPaymentAllocation.is_voided.is_(False),
            )
            .order_by(models.InstallmentPaymentAllocation.id.asc())
        )
        if _is_postgres_session(self.db):
            alloc_stmt = alloc_stmt.with_for_update()
        active_allocs = list((await self.db.execute(alloc_stmt)).scalars().all())
        affected_item_ids: set[int] = set()
        for alloc in active_allocs:
            alloc.is_voided = True
            alloc.voided_at = now_aware
            alloc.void_reason = reason
            affected_item_ids.add(int(alloc.installment_item_id))

        await self.db.flush()

        # Re-open completed plans whose active allocations no longer cover all items.
        if affected_item_ids:
            plan_ids = list(
                (
                    await self.db.execute(
                        select(models.InstallmentItem.plan_id)
                        .where(
                            models.InstallmentItem.tenant_id == self.tenant_id,
                            models.InstallmentItem.id.in_(affected_item_ids),
                        )
                        .distinct()
                    )
                ).scalars().all()
            )
            if plan_ids:
                plan_stmt = (
                    select(models.InstallmentPlan)
                    .where(
                        models.InstallmentPlan.tenant_id == self.tenant_id,
                        models.InstallmentPlan.id.in_(sorted(plan_ids)),
                        models.InstallmentPlan.status == "completed",
                    )
                    .order_by(models.InstallmentPlan.id.asc())
                )
                if _is_postgres_session(self.db):
                    plan_stmt = plan_stmt.with_for_update()
                for plan in (await self.db.execute(plan_stmt)).scalars().all():
                    plan_items = (
                        await self.db.execute(
                            select(models.InstallmentItem.id, models.InstallmentItem.amount).where(
                                models.InstallmentItem.tenant_id == self.tenant_id,
                                models.InstallmentItem.plan_id == plan.id,
                            )
                        )
                    ).all()
                    alloc_totals = dict(
                        (
                            await self.db.execute(
                                select(
                                    models.InstallmentPaymentAllocation.installment_item_id,
                                    func.coalesce(func.sum(models.InstallmentPaymentAllocation.amount), 0),
                                )
                                .join(
                                    models.InstallmentItem,
                                    models.InstallmentPaymentAllocation.installment_item_id == models.InstallmentItem.id,
                                )
                                .where(
                                    models.InstallmentItem.tenant_id == self.tenant_id,
                                    models.InstallmentItem.plan_id == plan.id,
                                    models.InstallmentPaymentAllocation.is_voided.is_(False),
                                )
                                .group_by(models.InstallmentPaymentAllocation.installment_item_id)
                            )
                        ).all()
                    )
                    if not all(
                        quantize_money(as_decimal(alloc_totals.get(iid, 0))) >= quantize_money(as_decimal(amt))
                        for iid, amt in plan_items
                    ):
                        plan.status = "active"

        log_admin_action(
            db=self.db,
            admin_user=actor_user,
            action="void",
            entity_type="payment",
            entity_id=payment.id,
            details=f"Voided payment #{payment.id} (receipt #{payment.receipt_number}) amount={payment_amount}",
            old_value={"is_voided": False, "amount": str(payment_amount)},
            new_value={"is_voided": True, "void_reason": reason},
            tenant_id=self.tenant_id,
        )

        if commit:
            await self.db.commit()
            await self.db.refresh(payment)
            invalidate_dashboard_cache(self.tenant_id)
        else:
            await self.db.flush()
        return payment

    # --- Revenue Calculations ---
    async def _calculate_revenue(self, for_today: bool = False) -> float:
        stmt = (
            select(func.sum(models.Treatment.cost - models.Treatment.discount))
            .join(models.Patient)
            .where(
                models.Patient.tenant_id == self.tenant_id,
                models.Patient.is_deleted == False,  # noqa: E712
                models.Treatment.is_deleted == False,  # noqa: E712
            )
        )
        stmt = self._apply_patient_scope(stmt)
        adj_kwargs = {"patient_assigned_doctor_id": self.doctor_patient_scope_id}
        if for_today:
            context = await self._get_time_context()
            stmt = stmt.where(
                models.Treatment.date >= context.utc_start,
                models.Treatment.date < context.utc_end,
            )
            adj_kwargs.update({
                "start": context.utc_start,
                "end": context.utc_end,
                "end_exclusive": True,
            })
        adj = await query_adjustment_summary_totals(self.db, self.tenant_id, **adj_kwargs)
        return (await self._scalar(stmt)) - float(adj["general_discounts"])

    async def _calculate_total_cost(self) -> float:
        stmt = (
            select(func.sum(models.Treatment.cost))
            .join(models.Patient)
            .where(
                models.Patient.tenant_id == self.tenant_id,
                models.Patient.is_deleted == False,  # noqa: E712
                models.Treatment.is_deleted == False,  # noqa: E712
            )
        )
        return await self._scalar(self._apply_patient_scope(stmt))

    async def _calculate_total_discount(self) -> float:
        stmt = (
            select(func.sum(models.Treatment.discount))
            .join(models.Patient)
            .where(
                models.Patient.tenant_id == self.tenant_id,
                models.Patient.is_deleted == False,  # noqa: E712
                models.Treatment.is_deleted == False,  # noqa: E712
            )
        )
        adj = await query_adjustment_summary_totals(
            self.db,
            self.tenant_id,
            patient_assigned_doctor_id=self.doctor_patient_scope_id,
        )
        return (await self._scalar(self._apply_patient_scope(stmt))) + float(
            adj["general_discounts"]
        )

    async def _calculate_monthly_revenue(self) -> float:
        context = await self._get_time_context()
        first_day = date(context.business_date.year, context.business_date.month, 1)
        utc_start, _ = tenant_day_utc_bounds_naive(
            context.timezone_name,
            local_date=first_day,
        )
        stmt = (
            select(func.sum(models.Treatment.cost - models.Treatment.discount))
            .join(models.Patient)
            .where(
                models.Patient.tenant_id == self.tenant_id,
                models.Patient.is_deleted == False,  # noqa: E712
                models.Treatment.is_deleted == False,  # noqa: E712
                models.Treatment.date >= utc_start,
                models.Treatment.date < context.utc_end,
            )
        )
        adj = await query_adjustment_summary_totals(
            self.db,
            self.tenant_id,
            start=utc_start,
            end=context.utc_end,
            end_exclusive=True,
            patient_assigned_doctor_id=self.doctor_patient_scope_id,
        )
        return (await self._scalar(self._apply_patient_scope(stmt))) - float(
            adj["general_discounts"]
        )

    # --- Payment Calculations ---
    async def _calculate_payments(self, for_today: bool = False) -> float:
        stmt = (
            select(func.sum(models.Payment.amount))
            .join(models.Patient)
            .where(
                models.Patient.tenant_id == self.tenant_id,
                models.Patient.is_deleted == False,  # noqa: E712
                models.Payment.is_voided.is_(False),
            )
        )
        stmt = self._apply_patient_scope(stmt)

        if for_today:
            context = await self._get_time_context()
            stmt = stmt.where(
                models.Payment.date >= context.utc_start,
                models.Payment.date < context.utc_end,
            )

        return await self._scalar(stmt)

    # --- Expense Calculations ---
    async def _calculate_expenses(self, for_today: bool = False) -> dict:
        context = await self._get_time_context() if for_today else None

        if self.doctor_patient_scope_id is not None:
            lab_stmt = (
                select(func.sum(models.LabPayment.amount))
                .join(models.LabOrder, models.LabPayment.lab_order_id == models.LabOrder.id)
                .join(models.Patient, models.LabOrder.patient_id == models.Patient.id)
                .where(
                    models.LabPayment.tenant_id == self.tenant_id,
                    models.LabOrder.tenant_id == self.tenant_id,
                    models.Patient.tenant_id == self.tenant_id,
                    models.Patient.is_deleted == False,  # noqa: E712
                    models.Patient.assigned_doctor_id == self.doctor_patient_scope_id,
                )
            )
        else:
            lab_stmt = select(func.sum(models.LabPayment.amount)).where(
                models.LabPayment.tenant_id == self.tenant_id,
            )
        if context is not None:
            lab_stmt = lab_stmt.where(
                models.LabPayment.date >= context.utc_start,
                models.LabPayment.date < context.utc_end,
            )
        lab_costs = await self._scalar(lab_stmt)

        if self.is_doctor:
            other_expenses = 0.0
        else:
            expense_stmt = select(func.sum(models.Expense.cost)).where(
                models.Expense.tenant_id == self.tenant_id
            )
            if context is not None:
                expense_stmt = expense_stmt.where(
                    models.Expense.date == context.business_date
                )
            other_expenses = await self._scalar(expense_stmt)

        return {
            "lab_costs": lab_costs,
            "other_expenses": other_expenses,
            "total": lab_costs + other_expenses,
        }

    # --- Aggregate Statistics ---
    async def get_financial_stats(self) -> dict:
        context = await self._get_time_context()
        return await reporting_crud.get_financial_stats(
            self.db,
            self.tenant_id,
            timezone_name=context.timezone_name,
            business_date=context.business_date,
            doctor_patient_scope_id=self.doctor_patient_scope_id,
            is_doctor=self.is_doctor,
        )

    async def get_outstanding_balance(
        self,
        patient_id: Optional[int] = None,
    ) -> float:
        revenue_stmt = (
            select(func.sum(models.Treatment.cost - models.Treatment.discount))
            .join(models.Patient)
            .where(
                models.Patient.tenant_id == self.tenant_id,
                models.Patient.is_deleted == False,  # noqa: E712
                models.Treatment.is_deleted == False,  # noqa: E712
            )
        )
        payment_stmt = (
            select(func.sum(models.Payment.amount))
            .join(models.Patient)
            .where(
                models.Patient.tenant_id == self.tenant_id,
                models.Patient.is_deleted == False,  # noqa: E712
                models.Payment.is_voided.is_(False),
            )
        )
        revenue_stmt = self._apply_patient_scope(revenue_stmt)
        payment_stmt = self._apply_patient_scope(payment_stmt)
        if patient_id:
            revenue_stmt = revenue_stmt.where(models.Treatment.patient_id == patient_id)
            payment_stmt = payment_stmt.where(models.Payment.patient_id == patient_id)
        adj = await query_adjustment_summary_totals(
            self.db,
            self.tenant_id,
            patient_id=patient_id,
            patient_assigned_doctor_id=self.doctor_patient_scope_id,
        )
        revenue = (await self._scalar(revenue_stmt)) - float(adj["general_discounts"])
        payments = (await self._scalar(payment_stmt)) + float(adj["cash_delta"])
        return max(0.0, revenue - payments)

    async def get_credit_balance(
        self,
        patient_id: Optional[int] = None,
    ) -> Decimal:
        """Overpayment held on account: ``max(0, total_paid - net_charges)``."""
        revenue_stmt = (
            select(func.sum(models.Treatment.cost - models.Treatment.discount))
            .join(models.Patient)
            .where(
                models.Patient.tenant_id == self.tenant_id,
                models.Patient.is_deleted == False,  # noqa: E712
                models.Treatment.is_deleted == False,  # noqa: E712
            )
        )
        payment_stmt = (
            select(func.sum(models.Payment.amount))
            .join(models.Patient)
            .where(
                models.Patient.tenant_id == self.tenant_id,
                models.Patient.is_deleted == False,  # noqa: E712
                models.Payment.is_voided.is_(False),
            )
        )
        revenue_stmt = self._apply_patient_scope(revenue_stmt)
        payment_stmt = self._apply_patient_scope(payment_stmt)
        if patient_id:
            revenue_stmt = revenue_stmt.where(
                models.Treatment.patient_id == patient_id
            )
            payment_stmt = payment_stmt.where(models.Payment.patient_id == patient_id)
        adj = await query_adjustment_summary_totals(
            self.db,
            self.tenant_id,
            patient_id=patient_id,
            patient_assigned_doctor_id=self.doctor_patient_scope_id,
        )
        net_charges = as_decimal(await self._scalar(revenue_stmt)) - as_decimal(
            adj["general_discounts"]
        )
        total_paid = as_decimal(await self._scalar(payment_stmt)) + as_decimal(
            adj["cash_delta"]
        )
        return quantize_money(max(Decimal("0.00"), total_paid - net_charges))

    async def get_today_payments_list(self) -> list:
        context = await self._get_time_context()
        return await reporting_crud.get_today_payments(
            self.db,
            self.tenant_id,
            timezone_name=context.timezone_name,
            business_date=context.business_date,
            doctor_patient_scope_id=self.doctor_patient_scope_id,
        )

    async def get_today_debtors_list(self) -> list:
        context = await self._get_time_context()
        return await reporting_crud.get_today_debtors(
            self.db,
            self.tenant_id,
            timezone_name=context.timezone_name,
            business_date=context.business_date,
            doctor_patient_scope_id=self.doctor_patient_scope_id,
        )
