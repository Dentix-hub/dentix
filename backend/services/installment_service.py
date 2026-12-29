"""Installments scheduling and locked payment-allocation service (Phase 4A).

Design invariants:
- V1 is a schedule + allocation layer ONLY; no new money path, no change to
  patient balance math. Emergency cash payments are never auto-allocated.
- Lock order inside every allocation transaction on PostgreSQL is strictly:
  ``Payment`` row first (``SELECT ... FOR UPDATE``), then targeted
  ``InstallmentItem`` rows ordered by ascending ``id``.
- ``Payment`` hard-delete cascades ``installment_payment_allocations``.
- Refund adjustments (``PatientAccountAdjustment``) do NOT alter installment
  item status in V1 (Decision R4).
"""

from __future__ import annotations

import calendar
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_DOWN
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend import models, schemas
from backend.core.money import as_decimal, quantize_money
from backend.schemas.installments import (
    AllocationSpec,
    InstallmentAllocateExistingRequest,
    InstallmentCollectRequest,
    InstallmentItemsUpdateRequest,
    InstallmentPlanCreate,
)
from backend.services.billing_service import BillingService
from backend.services.feature_service import FeatureFlagService
from backend.services.installment_flags import FEATURE_FLAG_INSTALLMENTS
from backend.services.patient_access_service import (
    ensure_patient_visible,
    visible_patient_ids_query,
)
from backend.services.tenant_time_service import get_tenant_timezone
from backend.utils.audit_logger import log_admin_action
from backend.utils.tenant_time import tenant_local_now

REFUND_NOTICE_KEY = "installments.refund_notice"


def _add_months(base: date, months: int) -> date:
    """Add calendar months clamped to the target month's last valid day."""
    year = base.year + (base.month - 1 + months) // 12
    month = (base.month - 1 + months) % 12 + 1
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(base.day, last_day))


def _fmt_money(amount: Decimal | None) -> str:
    return str(quantize_money(as_decimal(amount or Decimal("0.00"))))


def generate_equal_split_schedule(
    *,
    total_amount: Decimal,
    down_payment: Decimal,
    num_installments: int,
    first_due_date: date,
    clinic_today: date,
) -> list[dict[str, Any]]:
    """Split ``total_amount`` into optional down payment + equal installments.

    Rounding remainder lands strictly on the **last** installment so
    ``sum(row['amount']) == total_amount`` exactly.
    """
    total = quantize_money(as_decimal(total_amount))
    down = quantize_money(as_decimal(down_payment))
    if total <= Decimal("0.00"):
        raise HTTPException(status_code=422, detail="total_amount must be greater than zero")
    if down < Decimal("0.00") or down > total:
        raise HTTPException(status_code=422, detail="down_payment must be between 0 and total_amount")
    if num_installments < 1 or num_installments > 60:
        raise HTTPException(status_code=422, detail="num_installments must be between 1 and 60")

    remaining = total - down
    if down == total:
        return [
            {
                "sequence_no": 1,
                "due_date": clinic_today,
                "amount": down,
                "is_down_payment": True,
            }
        ]

    rows: list[dict[str, Any]] = []
    seq = 1
    if down > Decimal("0.00"):
        rows.append(
            {
                "sequence_no": seq,
                "due_date": clinic_today,
                "amount": down,
                "is_down_payment": True,
            }
        )
        seq += 1

    base_installment = (remaining / Decimal(num_installments)).quantize(
        Decimal("0.01"), rounding=ROUND_DOWN
    )
    if base_installment <= Decimal("0.00"):
        raise HTTPException(
            status_code=422,
            detail="Remaining balance is too small to split into the requested number of installments",
        )

    running = Decimal("0.00")
    for idx in range(num_installments):
        if idx == num_installments - 1:
            amount = quantize_money(remaining - running)
        else:
            amount = base_installment
            running += amount
        rows.append(
            {
                "sequence_no": seq,
                "due_date": _add_months(first_due_date, idx),
                "amount": amount,
                "is_down_payment": False,
            }
        )
        seq += 1
    return rows


def derive_item_status(
    *,
    plan_status: str,
    amount: Decimal,
    paid_amount: Decimal,
    due_date: date,
    clinic_today: date,
) -> str:
    """Derive installment item status from allocations and clinic-local date."""
    if plan_status == "cancelled":
        return "cancelled"
    due_amt = quantize_money(as_decimal(amount))
    paid_amt = quantize_money(as_decimal(paid_amount))
    if paid_amt >= due_amt:
        return "paid"
    if due_date < clinic_today:
        return "overdue"
    if paid_amt > Decimal("0.00"):
        return "partial"
    return "pending"


def _serialize_plan(plan: models.InstallmentPlan, clinic_today: date) -> dict[str, Any]:
    serialized_items: list[dict[str, Any]] = []
    paid_total = Decimal("0.00")
    overdue_count = 0

    for item in sorted(plan.items or [], key=lambda r: r.sequence_no):
        active_allocs = [a for a in (item.allocations or []) if not getattr(a, "is_voided", False)]
        item_paid = sum(
            (as_decimal(alloc.amount) for alloc in active_allocs),
            Decimal("0.00"),
        )
        item_paid = quantize_money(item_paid)
        item_amount = quantize_money(as_decimal(item.amount))
        item_remaining = quantize_money(max(Decimal("0.00"), item_amount - item_paid))
        derived_status = derive_item_status(
            plan_status=plan.status,
            amount=item_amount,
            paid_amount=item_paid,
            due_date=item.due_date,
            clinic_today=clinic_today,
        )
        if derived_status == "overdue":
            overdue_count += 1
        paid_total += item_paid
        serialized_items.append(
            {
                "id": item.id,
                "plan_id": item.plan_id,
                "sequence_no": item.sequence_no,
                "due_date": item.due_date.isoformat(),
                "amount": _fmt_money(item_amount),
                "paid_amount": _fmt_money(item_paid),
                "remaining_amount": _fmt_money(item_remaining),
                "is_down_payment": bool(item.is_down_payment),
                "status": derived_status,
                "notes": item.notes,
                "allocations": [
                    {
                        "id": a.id,
                        "payment_id": a.payment_id,
                        "amount": _fmt_money(a.amount),
                        "is_voided": bool(getattr(a, "is_voided", False)),
                        "created_at": a.created_at.isoformat() if a.created_at else None,
                    }
                    for a in sorted(item.allocations or [], key=lambda r: r.id)
                ],
            }
        )

    total_amount = quantize_money(as_decimal(plan.total_amount))
    paid_total = quantize_money(paid_total)
    remaining_total = quantize_money(max(Decimal("0.00"), total_amount - paid_total))

    return {
        "id": plan.id,
        "patient_id": plan.patient_id,
        "treatment_plan_id": plan.treatment_plan_id,
        "title": plan.title,
        "total_amount": _fmt_money(total_amount),
        "down_payment": _fmt_money(plan.down_payment),
        "paid_amount": _fmt_money(paid_total),
        "remaining_amount": _fmt_money(remaining_total),
        "status": plan.status,
        "overdue_count": overdue_count,
        "notes": plan.notes,
        "cancelled_at": plan.cancelled_at.isoformat() if plan.cancelled_at else None,
        "created_at": plan.created_at.isoformat() if plan.created_at else None,
        "items": serialized_items,
    }


def _is_postgres(db: AsyncSession) -> bool:
    bind = getattr(db, "bind", None)
    return getattr(getattr(bind, "dialect", None), "name", None) == "postgresql"


async def _ensure_enabled(db: AsyncSession, tenant_id: int | None) -> int:
    if tenant_id is None:
        raise HTTPException(status_code=404, detail="Installments feature is disabled")
    enabled = await FeatureFlagService.is_feature_enabled(
        db, FEATURE_FLAG_INSTALLMENTS, tenant_id
    )
    if not enabled:
        raise HTTPException(status_code=404, detail="Installments feature is disabled")
    return tenant_id


async def _clinic_today(db: AsyncSession, tenant_id: int) -> date:
    tz_name = await get_tenant_timezone(db, tenant_id)
    return tenant_local_now(tz_name).date()


async def _load_plan(
    db: AsyncSession, tenant_id: int, plan_id: int
) -> models.InstallmentPlan:
    stmt = (
        select(models.InstallmentPlan)
        .options(
            selectinload(models.InstallmentPlan.items).selectinload(
                models.InstallmentItem.allocations
            )
        )
        .where(
            models.InstallmentPlan.id == plan_id,
            models.InstallmentPlan.tenant_id == tenant_id,
        )
        .execution_options(populate_existing=True)
    )
    plan = (await db.execute(stmt)).scalars().first()
    if plan is None:
        raise HTTPException(status_code=404, detail="Installment plan not found")
    return plan


async def _apply_locked_allocations(
    db: AsyncSession,
    *,
    tenant_id: int,
    plan: models.InstallmentPlan,
    payment_id: int,
    allocations: list[AllocationSpec],
    actor_user_id: int | None,
) -> None:
    """Enforce strict lock order: Payment row FIRST, then InstallmentItem ASC id."""
    if plan.status == "cancelled":
        raise HTTPException(status_code=422, detail="Cannot allocate payment to a cancelled plan")

    # 1) Lock Payment FIRST
    pay_stmt = select(models.Payment).where(
        models.Payment.id == payment_id,
        models.Payment.tenant_id == tenant_id,
    )
    if _is_postgres(db):
        pay_stmt = pay_stmt.with_for_update()
    payment = (await db.execute(pay_stmt)).scalars().first()
    if payment is None:
        raise HTTPException(status_code=404, detail="Payment not found")
    if getattr(payment, "is_voided", False):
        raise HTTPException(status_code=422, detail="Cannot allocate a voided payment")
    if payment.patient_id != plan.patient_id:
        raise HTTPException(status_code=422, detail="Payment belongs to a different patient")

    # Aggregate requested allocations per item_id (ascending order prevents deadlocks).
    requested_by_item: dict[int, Decimal] = defaultdict(lambda: Decimal("0.00"))
    for spec in allocations:
        amt = quantize_money(as_decimal(spec.amount))
        if amt <= Decimal("0.00"):
            raise HTTPException(status_code=422, detail="Allocation amount must be positive")
        requested_by_item[int(spec.installment_item_id)] += amt

    ordered_item_ids = sorted(requested_by_item)
    total_requested = quantize_money(sum(requested_by_item.values(), Decimal("0.00")))

    # Check total allocations for this payment <= payment.amount
    existing_pay_alloc = (
        await db.execute(
            select(func.coalesce(func.sum(models.InstallmentPaymentAllocation.amount), 0)).where(
                models.InstallmentPaymentAllocation.tenant_id == tenant_id,
                models.InstallmentPaymentAllocation.payment_id == payment_id,
                models.InstallmentPaymentAllocation.is_voided.is_(False),
            )
        )
    ).scalar_one()
    existing_pay_total = quantize_money(as_decimal(existing_pay_alloc))
    payment_amount = quantize_money(as_decimal(payment.amount))
    if existing_pay_total + total_requested > payment_amount:
        raise HTTPException(
            status_code=422,
            detail="Total allocations exceed payment amount",
        )

    # 2) Lock targeted InstallmentItem rows in ASCENDING id order
    items_stmt = (
        select(models.InstallmentItem)
        .where(
            models.InstallmentItem.tenant_id == tenant_id,
            models.InstallmentItem.plan_id == plan.id,
            models.InstallmentItem.id.in_(ordered_item_ids),
        )
        .order_by(models.InstallmentItem.id.asc())
    )
    if _is_postgres(db):
        items_stmt = items_stmt.with_for_update()
    locked_items = (await db.execute(items_stmt)).scalars().all()
    if len(locked_items) != len(ordered_item_ids):
        raise HTTPException(status_code=404, detail="One or more installment items not found in plan")

    items_by_id = {it.id: it for it in locked_items}
    existing_by_item_rows = (
        await db.execute(
            select(
                models.InstallmentPaymentAllocation.installment_item_id,
                func.coalesce(func.sum(models.InstallmentPaymentAllocation.amount), 0),
            )
            .where(
                models.InstallmentPaymentAllocation.tenant_id == tenant_id,
                models.InstallmentPaymentAllocation.installment_item_id.in_(ordered_item_ids),
                models.InstallmentPaymentAllocation.is_voided.is_(False),
            )
            .group_by(models.InstallmentPaymentAllocation.installment_item_id)
        )
    ).all()
    existing_by_item = {int(iid): quantize_money(as_decimal(total)) for iid, total in existing_by_item_rows}

    for item_id in ordered_item_ids:
        item = items_by_id[item_id]
        req_amt = quantize_money(requested_by_item[item_id])
        already = existing_by_item.get(item_id, Decimal("0.00"))
        if already + req_amt > quantize_money(as_decimal(item.amount)):
            raise HTTPException(
                status_code=422,
                detail=f"Allocation exceeds remaining amount for installment #{item.sequence_no}",
            )
        db.add(
            models.InstallmentPaymentAllocation(
                tenant_id=tenant_id,
                payment_id=payment_id,
                installment_item_id=item_id,
                amount=req_amt,
                created_by_user_id=actor_user_id,
            )
        )

    await db.flush()

    # Update plan status to 'completed' when every item is fully paid.
    all_items = (
        await db.execute(
            select(models.InstallmentItem.id, models.InstallmentItem.amount).where(
                models.InstallmentItem.tenant_id == tenant_id,
                models.InstallmentItem.plan_id == plan.id,
            )
        )
    ).all()
    all_allocs = dict(
        (
            await db.execute(
                select(
                    models.InstallmentPaymentAllocation.installment_item_id,
                    func.coalesce(func.sum(models.InstallmentPaymentAllocation.amount), 0),
                )
                .join(
                    models.InstallmentItem,
                    models.InstallmentPaymentAllocation.installment_item_id == models.InstallmentItem.id,
                )
                .where(
                    models.InstallmentItem.tenant_id == tenant_id,
                    models.InstallmentItem.plan_id == plan.id,
                    models.InstallmentPaymentAllocation.is_voided.is_(False),
                )
                .group_by(models.InstallmentPaymentAllocation.installment_item_id)
            )
        ).all()
    )
    if all_items and all(
        quantize_money(as_decimal(all_allocs.get(iid, 0))) >= quantize_money(as_decimal(amt))
        for iid, amt in all_items
    ):
        plan.status = "completed"


async def list_patient_installments(
    db: AsyncSession,
    current_user: models.User,
    patient_id: int,
) -> dict[str, Any]:
    if current_user.tenant_id is None:
        return {"enabled": False, "plans": [], "refund_adjustment_notice_key": REFUND_NOTICE_KEY}
    await ensure_patient_visible(db, current_user, patient_id)
    enabled = await FeatureFlagService.is_feature_enabled(
        db, FEATURE_FLAG_INSTALLMENTS, current_user.tenant_id
    )
    if not enabled:
        return {"enabled": False, "plans": [], "refund_adjustment_notice_key": REFUND_NOTICE_KEY}

    clinic_today = await _clinic_today(db, current_user.tenant_id)
    stmt = (
        select(models.InstallmentPlan)
        .options(
            selectinload(models.InstallmentPlan.items).selectinload(
                models.InstallmentItem.allocations
            )
        )
        .where(
            models.InstallmentPlan.tenant_id == current_user.tenant_id,
            models.InstallmentPlan.patient_id == patient_id,
        )
        .order_by(models.InstallmentPlan.created_at.desc(), models.InstallmentPlan.id.desc())
        .execution_options(populate_existing=True)
    )
    plans = (await db.execute(stmt)).scalars().all()
    return {
        "enabled": True,
        "plans": [_serialize_plan(p, clinic_today) for p in plans],
        "refund_adjustment_notice_key": REFUND_NOTICE_KEY,
    }


async def create_installment_plan(
    db: AsyncSession,
    current_user: models.User,
    payload: InstallmentPlanCreate,
    *,
    commit: bool = True,
    defer_post_commit_effects: bool = False,
) -> dict[str, Any]:
    tenant_id = await _ensure_enabled(db, current_user.tenant_id)
    await ensure_patient_visible(db, current_user, payload.patient_id)

    if payload.treatment_plan_id is not None:
        tp = (
            await db.execute(
                select(models.ClinicalTreatmentPlan).where(
                    models.ClinicalTreatmentPlan.id == payload.treatment_plan_id,
                    models.ClinicalTreatmentPlan.tenant_id == tenant_id,
                    models.ClinicalTreatmentPlan.patient_id == payload.patient_id,
                )
            )
        ).scalars().first()
        if tp is None:
            raise HTTPException(status_code=404, detail="Treatment plan not found")

    clinic_today = await _clinic_today(db, tenant_id)
    schedule = generate_equal_split_schedule(
        total_amount=payload.total_amount,
        down_payment=payload.down_payment,
        num_installments=payload.num_installments,
        first_due_date=payload.first_due_date,
        clinic_today=clinic_today,
    )

    plan = models.InstallmentPlan(
        tenant_id=tenant_id,
        patient_id=payload.patient_id,
        treatment_plan_id=payload.treatment_plan_id,
        title=payload.title.strip(),
        total_amount=quantize_money(as_decimal(payload.total_amount)),
        down_payment=quantize_money(as_decimal(payload.down_payment)),
        status="active",
        notes=payload.notes.strip() if payload.notes else None,
        created_by_user_id=current_user.id,
    )
    db.add(plan)
    await db.flush()

    for entry in schedule:
        db.add(
            models.InstallmentItem(
                tenant_id=tenant_id,
                plan_id=plan.id,
                sequence_no=entry["sequence_no"],
                due_date=entry["due_date"],
                amount=entry["amount"],
                is_down_payment=entry["is_down_payment"],
            )
        )
    log_admin_action(
        db=db,
        admin_user=current_user,
        action="create",
        entity_type="installment_plan",
        entity_id=plan.id,
        details=f"Installment plan #{plan.id} for patient {payload.patient_id} total={plan.total_amount}",
    )
    if commit:
        await db.commit()
    else:
        await db.flush()
    loaded = await _load_plan(db, tenant_id, plan.id)
    return _serialize_plan(loaded, clinic_today)


async def update_installment_items(
    db: AsyncSession,
    current_user: models.User,
    plan_id: int,
    payload: InstallmentItemsUpdateRequest,
) -> dict[str, Any]:
    tenant_id = await _ensure_enabled(db, current_user.tenant_id)
    plan = await _load_plan(db, tenant_id, plan_id)
    await ensure_patient_visible(db, current_user, plan.patient_id)
    if plan.status == "cancelled":
        raise HTTPException(status_code=422, detail="Cannot edit a cancelled installment plan")

    items_by_id = {it.id: it for it in plan.items}
    edits_by_id = {e.id: e for e in payload.items}
    for edit_id in edits_by_id:
        if edit_id not in items_by_id:
            raise HTTPException(status_code=404, detail=f"Installment item #{edit_id} not found")

    new_total = Decimal("0.00")
    for item in plan.items:
        edit = edits_by_id.get(item.id)
        candidate_amount = quantize_money(as_decimal(edit.amount)) if edit else quantize_money(as_decimal(item.amount))
        already_paid = quantize_money(
            sum(
                (as_decimal(a.amount) for a in (item.allocations or []) if not getattr(a, "is_voided", False)),
                Decimal("0.00"),
            )
        )
        if candidate_amount < already_paid:
            raise HTTPException(
                status_code=422,
                detail=f"Installment #{item.sequence_no} amount cannot be less than already paid {already_paid}",
            )
        new_total += candidate_amount

    if quantize_money(new_total) != quantize_money(as_decimal(plan.total_amount)):
        raise HTTPException(
            status_code=422,
            detail=f"Edited installments must sum exactly to plan total {plan.total_amount}",
        )

    for item in plan.items:
        edit = edits_by_id.get(item.id)
        if edit is None:
            continue
        item.amount = quantize_money(as_decimal(edit.amount))
        if edit.due_date is not None:
            item.due_date = edit.due_date
        if edit.notes is not None:
            item.notes = edit.notes.strip() or None

    await db.commit()
    clinic_today = await _clinic_today(db, tenant_id)
    loaded = await _load_plan(db, tenant_id, plan.id)
    return _serialize_plan(loaded, clinic_today)


async def collect_installment_payment(
    db: AsyncSession,
    current_user: models.User,
    plan_id: int,
    payload: InstallmentCollectRequest,
    *,
    commit: bool = True,
    defer_post_commit_effects: bool = False,
) -> dict[str, Any]:
    """Create a normal Payment and allocate it inside the SAME transaction."""
    tenant_id = await _ensure_enabled(db, current_user.tenant_id)
    plan = await _load_plan(db, tenant_id, plan_id)
    await ensure_patient_visible(db, current_user, plan.patient_id)
    if plan.status == "cancelled":
        raise HTTPException(status_code=422, detail="Cannot collect against a cancelled plan")

    pay_dt = payload.payment_date or datetime.now(timezone.utc).replace(tzinfo=None)
    if pay_dt.tzinfo is not None:
        pay_dt = pay_dt.astimezone(timezone.utc).replace(tzinfo=None)

    payment_create = schemas.PaymentCreate(
        patient_id=plan.patient_id,
        amount=quantize_money(as_decimal(payload.amount)),
        date=pay_dt,
        notes=payload.notes or "",
        payment_method=payload.payment_method or "cash",
        doctor_id=payload.doctor_id,
    )
    billing = BillingService(db, tenant_id)
    payment = await billing.create_payment(
        payment_create,
        doctor_id=payload.doctor_id,
        commit=False,
        defer_post_commit_effects=True,
    )
    await _apply_locked_allocations(
        db,
        tenant_id=tenant_id,
        plan=plan,
        payment_id=payment.id,
        allocations=payload.allocations,
        actor_user_id=current_user.id,
    )
    log_admin_action(
        db=db,
        admin_user=current_user,
        action="create",
        entity_type="payment",
        entity_id=payment.id,
        details=f"Installment payment of {payment.amount} for patient {plan.patient_id} (plan #{plan.id})",
    )
    if commit:
        await db.commit()
        if not defer_post_commit_effects:
            from backend.services.cache_service import invalidate_dashboard_cache

            invalidate_dashboard_cache(tenant_id)
    else:
        await db.flush()

    clinic_today = await _clinic_today(db, tenant_id)
    loaded = await _load_plan(db, tenant_id, plan.id)
    return {
        "payment_id": payment.id,
        "plan": _serialize_plan(loaded, clinic_today),
    }


async def allocate_existing_payment(
    db: AsyncSession,
    current_user: models.User,
    plan_id: int,
    payload: InstallmentAllocateExistingRequest,
    *,
    commit: bool = True,
    defer_post_commit_effects: bool = False,
) -> dict[str, Any]:
    from backend.services.billing_service import lock_patients_in_order

    tenant_id = await _ensure_enabled(db, current_user.tenant_id)
    plan = await _load_plan(db, tenant_id, plan_id)
    await ensure_patient_visible(db, current_user, plan.patient_id)
    await lock_patients_in_order(db, tenant_id, [plan.patient_id])
    await _apply_locked_allocations(
        db,
        tenant_id=tenant_id,
        plan=plan,
        payment_id=payload.payment_id,
        allocations=payload.allocations,
        actor_user_id=current_user.id,
    )
    if commit:
        await db.commit()
    else:
        await db.flush()
    clinic_today = await _clinic_today(db, tenant_id)
    loaded = await _load_plan(db, tenant_id, plan.id)
    return _serialize_plan(loaded, clinic_today)


async def cancel_installment_plan(
    db: AsyncSession,
    current_user: models.User,
    plan_id: int,
) -> dict[str, Any]:
    tenant_id = await _ensure_enabled(db, current_user.tenant_id)
    plan = await _load_plan(db, tenant_id, plan_id)
    await ensure_patient_visible(db, current_user, plan.patient_id)
    if plan.status != "cancelled":
        plan.status = "cancelled"
        plan.cancelled_at = datetime.now(timezone.utc)
        log_admin_action(
            db=db,
            admin_user=current_user,
            action="update",
            entity_type="installment_plan",
            entity_id=plan.id,
            details=f"Cancelled installment plan #{plan.id} (historical payments preserved)",
        )
        await db.commit()
    clinic_today = await _clinic_today(db, tenant_id)
    loaded = await _load_plan(db, tenant_id, plan.id)
    return _serialize_plan(loaded, clinic_today)


async def _load_plan_optional(
    db: AsyncSession, tenant_id: int, plan_id: int
) -> models.InstallmentPlan | None:
    stmt = (
        select(models.InstallmentPlan)
        .options(
            selectinload(models.InstallmentPlan.items).selectinload(
                models.InstallmentItem.allocations
            )
        )
        .where(
            models.InstallmentPlan.id == plan_id,
            models.InstallmentPlan.tenant_id == tenant_id,
        )
        .execution_options(populate_existing=True)
    )
    return (await db.execute(stmt)).scalars().first()


def _verify_payment_allocations_exist(
    plan: models.InstallmentPlan,
    *,
    tenant_id: int,
    payment_id: int,
    requested_allocations: list[AllocationSpec],
    operation: str,
) -> None:
    from backend.services.financial_intent_service import raise_reconciliation_missing

    if not requested_allocations:
        raise_reconciliation_missing(operation)
    requested_by_item: dict[int, Decimal] = defaultdict(lambda: Decimal("0.00"))
    for spec in requested_allocations:
        requested_by_item[int(spec.installment_item_id)] += quantize_money(as_decimal(spec.amount))
    items_by_id = {int(item.id): item for item in (plan.items or [])}
    for req_item_id, expected_amt in requested_by_item.items():
        item = items_by_id.get(int(req_item_id))
        if item is None:
            raise_reconciliation_missing(operation)
        matched_total = sum(
            (
                quantize_money(as_decimal(alloc.amount))
                for alloc in (item.allocations or [])
                if int(alloc.payment_id) == int(payment_id)
                and int(alloc.tenant_id) == int(tenant_id)
            ),
            Decimal("0.00"),
        )
        matched_exists = any(
            int(alloc.payment_id) == int(payment_id)
            and int(alloc.tenant_id) == int(tenant_id)
            for alloc in (item.allocations or [])
        )
        if not matched_exists or quantize_money(matched_total) != quantize_money(expected_amt):
            raise_reconciliation_missing(operation)


async def replay_created_installment_plan(
    db: AsyncSession,
    current_user: models.User,
    *,
    payload: InstallmentPlanCreate,
    result_ref: dict[str, Any],
) -> dict[str, Any]:
    from backend.services.financial_intent_service import (
        raise_reconciliation_missing,
        require_exact_money_match,
        require_optional_money_match,
        require_optional_positive_int_match,
        require_positive_int_ref,
    )

    tenant_id = await _ensure_enabled(db, current_user.tenant_id)
    await ensure_patient_visible(db, current_user, payload.patient_id)
    plan_id = require_positive_int_ref(
        result_ref,
        "plan_id",
        operation="installment.plan.create",
    )
    require_optional_positive_int_match(
        result_ref,
        "patient_id",
        payload.patient_id,
        operation="installment.plan.create",
    )
    plan = await _load_plan_optional(db, tenant_id, plan_id)
    if plan is None or int(plan.patient_id) != int(payload.patient_id):
        raise_reconciliation_missing("installment.plan.create")
    require_exact_money_match(
        payload.total_amount,
        plan.total_amount,
        operation="installment.plan.create",
    )
    require_exact_money_match(
        payload.down_payment,
        plan.down_payment,
        operation="installment.plan.create",
        allow_zero=True,
    )
    expected_title = payload.title.strip()
    expected_notes = payload.notes.strip() if payload.notes else None
    if (
        plan.title != expected_title
        or plan.treatment_plan_id != payload.treatment_plan_id
        or plan.notes != expected_notes
        or plan.created_by_user_id != current_user.id
    ):
        raise_reconciliation_missing("installment.plan.create")
    require_optional_money_match(
        result_ref,
        "total_amount",
        plan.total_amount,
        operation="installment.plan.create",
    )
    clinic_today = await _clinic_today(db, tenant_id)
    return _serialize_plan(plan, clinic_today)


async def replay_collected_installment_payment(
    db: AsyncSession,
    current_user: models.User,
    *,
    plan_id: int,
    payload: InstallmentCollectRequest,
    result_ref: dict[str, Any],
) -> dict[str, Any]:
    from backend.services.financial_intent_service import (
        raise_reconciliation_missing,
        require_exact_money_match,
        require_optional_datetime_match,
        require_optional_money_match,
        require_positive_int_ref,
    )

    tenant_id = await _ensure_enabled(db, current_user.tenant_id)
    pay_id = require_positive_int_ref(
        result_ref,
        "payment_id",
        operation="installment.collect",
    )
    ref_plan_id = require_positive_int_ref(
        result_ref,
        "plan_id",
        operation="installment.collect",
    )
    if int(ref_plan_id) != int(plan_id):
        raise_reconciliation_missing("installment.collect")
    plan = await _load_plan_optional(db, tenant_id, plan_id)
    if plan is None:
        raise_reconciliation_missing("installment.collect")
    await ensure_patient_visible(db, current_user, plan.patient_id)
    payment = (
        await db.execute(
            select(models.Payment).where(
                models.Payment.id == pay_id,
                models.Payment.tenant_id == tenant_id,
                models.Payment.patient_id == plan.patient_id,
            )
        )
    ).scalars().first()
    if payment is None:
        raise_reconciliation_missing("installment.collect")
    require_exact_money_match(
        payload.amount,
        payment.amount,
        operation="installment.collect",
    )
    require_optional_datetime_match(
        payload.payment_date,
        payment.date,
        operation="installment.collect",
    )
    expected_method = (payload.payment_method or "cash").strip().lower()
    if (payment.payment_method or "").strip().lower() != expected_method:
        raise_reconciliation_missing("installment.collect")
    if payload.doctor_id is not None and payment.doctor_id != payload.doctor_id:
        raise_reconciliation_missing("installment.collect")
    if (payment.notes or "") != (payload.notes or ""):
        raise_reconciliation_missing("installment.collect")
    require_optional_money_match(
        result_ref,
        "amount",
        payment.amount,
        operation="installment.collect",
    )
    _verify_payment_allocations_exist(
        plan,
        tenant_id=tenant_id,
        payment_id=pay_id,
        requested_allocations=payload.allocations,
        operation="installment.collect",
    )
    clinic_today = await _clinic_today(db, tenant_id)
    return {
        "payment_id": payment.id,
        "plan": _serialize_plan(plan, clinic_today),
    }


async def replay_allocated_installment_payment(
    db: AsyncSession,
    current_user: models.User,
    *,
    plan_id: int,
    payload: InstallmentAllocateExistingRequest,
    result_ref: dict[str, Any],
) -> dict[str, Any]:
    from backend.services.financial_intent_service import (
        raise_reconciliation_missing,
        require_positive_int_ref,
    )

    tenant_id = await _ensure_enabled(db, current_user.tenant_id)
    ref_plan_id = require_positive_int_ref(
        result_ref,
        "plan_id",
        operation="installment.allocate",
    )
    ref_pay_id = require_positive_int_ref(
        result_ref,
        "payment_id",
        operation="installment.allocate",
    )
    if int(ref_plan_id) != int(plan_id) or int(ref_pay_id) != int(payload.payment_id):
        raise_reconciliation_missing("installment.allocate")
    plan = await _load_plan_optional(db, tenant_id, plan_id)
    if plan is None:
        raise_reconciliation_missing("installment.allocate")
    await ensure_patient_visible(db, current_user, plan.patient_id)
    payment = (
        await db.execute(
            select(models.Payment).where(
                models.Payment.id == payload.payment_id,
                models.Payment.tenant_id == tenant_id,
                models.Payment.patient_id == plan.patient_id,
            )
        )
    ).scalars().first()
    if payment is None:
        raise_reconciliation_missing("installment.allocate")
    _verify_payment_allocations_exist(
        plan,
        tenant_id=tenant_id,
        payment_id=payload.payment_id,
        requested_allocations=payload.allocations,
        operation="installment.allocate",
    )
    clinic_today = await _clinic_today(db, tenant_id)
    return _serialize_plan(plan, clinic_today)


async def list_due_installments(
    db: AsyncSession,
    current_user: models.User,
    *,
    days_ahead: int = 7,
) -> dict[str, Any]:
    if current_user.tenant_id is None:
        return {"enabled": False, "items": []}
    enabled = await FeatureFlagService.is_feature_enabled(
        db, FEATURE_FLAG_INSTALLMENTS, current_user.tenant_id
    )
    if not enabled:
        return {"enabled": False, "items": []}

    clinic_today = await _clinic_today(db, current_user.tenant_id)
    horizon = clinic_today + timedelta(days=max(0, min(days_ahead, 90)))
    visible_subq = await visible_patient_ids_query(db, current_user)

    stmt = (
        select(models.InstallmentItem, models.InstallmentPlan, models.Patient)
        .join(models.InstallmentPlan, models.InstallmentItem.plan_id == models.InstallmentPlan.id)
        .join(models.Patient, models.InstallmentPlan.patient_id == models.Patient.id)
        .options(selectinload(models.InstallmentItem.allocations))
        .where(
            models.InstallmentPlan.tenant_id == current_user.tenant_id,
            models.InstallmentPlan.status == "active",
            models.Patient.tenant_id == current_user.tenant_id,
            models.Patient.is_deleted == False,  # noqa: E712
            models.Patient.id.in_(visible_subq),
            models.InstallmentItem.due_date <= horizon,
        )
        .order_by(models.InstallmentItem.due_date.asc(), models.InstallmentItem.id.asc())
        .execution_options(populate_existing=True)
    )
    rows = (await db.execute(stmt)).all()
    due_items: list[dict[str, Any]] = []
    for item, plan, patient in rows:
        paid_amt = quantize_money(
            sum(
                (as_decimal(a.amount) for a in (item.allocations or []) if not getattr(a, "is_voided", False)),
                Decimal("0.00"),
            )
        )
        amt = quantize_money(as_decimal(item.amount))
        status = derive_item_status(
            plan_status=plan.status,
            amount=amt,
            paid_amount=paid_amt,
            due_date=item.due_date,
            clinic_today=clinic_today,
        )
        if status == "paid":
            continue
        due_items.append(
            {
                "item_id": item.id,
                "plan_id": plan.id,
                "plan_title": plan.title,
                "patient_id": patient.id,
                "patient_name": patient.name,
                "patient_phone": patient.phone,
                "sequence_no": item.sequence_no,
                "due_date": item.due_date.isoformat(),
                "amount": _fmt_money(amt),
                "paid_amount": _fmt_money(paid_amt),
                "remaining_amount": _fmt_money(max(Decimal("0.00"), amt - paid_amt)),
                "status": status,
            }
        )
    return {"enabled": True, "items": due_items, "clinic_today": clinic_today.isoformat()}
