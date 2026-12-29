"""Laboratory and lab-order management."""

from decimal import Decimal
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from .. import models, schemas
from ..cache import cache_response, invalidate_cache
from backend.clinical.lab_fsm import resolve_lab_fsm_mode
from backend.clinical.lab_alerts import get_upcoming_late_lab_alerts
from backend.clinical.lab_performance import compute_lab_performance_metrics
from backend.services.tenant_time_service import get_tenant_timezone
from backend.core.client_contract import (
    enforce_v2_financial_write_contract,
    parse_restore_epoch_header,
)
from backend.core.money import as_decimal, quantize_money
from backend.core.permissions import DOCTOR_ROLES, Permission, require_permission
from backend.core.response import success_response
from backend.database import get_async_db
from backend.services.lab_service import (
    LabService,
    LabServiceError,
    format_lab_order_dict,
    get_order_payment_map,
    get_unpaid_orders_count,
    get_unallocated_payments_stats,
)
from backend.services.patient_access_service import (
    ensure_patient_visible,
    visible_patient_ids_query,
)
from backend.services.cache_service import invalidate_dashboard_cache
from backend.core.tenant_context import require_tenant_id
from backend.services.financial_intent_service import (
    FinancialIntentError,
    FinancialIntentService,
    raise_reconciliation_missing,
    require_exact_money_match,
    require_optional_datetime_match,
    require_optional_money_match,
    require_optional_positive_int_match,
    require_positive_int_ref,
)

router = APIRouter()
TREATMENT_LINK_PREFIX = "Link:LabOrder:"


def _get_lab_procedure_name(work_type: str, material: str = None) -> str:
    if material:
        return f"عمل معمل: {work_type} - {material}"
    return f"عمل معمل: {work_type}"


def _linked_treatment_stmt(tenant_id: int, order_id: int):
    """Return the exact treatment link query for one lab order."""
    return select(models.Treatment).where(
        models.Treatment.tenant_id == tenant_id,
        models.Treatment.notes == f"{TREATMENT_LINK_PREFIX}{order_id}",
    )


async def _valid_provider_id(db: AsyncSession, tenant_id: int, user_id: int | None):
    if not user_id:
        return None
    stmt = select(models.User.id).where(
        models.User.id == user_id,
        models.User.tenant_id == tenant_id,
        models.User.role.in_(DOCTOR_ROLES),
        models.User.is_active == True,  # noqa: E712
        models.User.is_deleted == False,  # noqa: E712
    )
    return (await db.execute(stmt)).scalar_one_or_none()


async def _resolve_lab_provider_id(
    db: AsyncSession,
    current_user: models.User,
    patient: models.Patient,
):
    """Resolve the clinical provider without attributing nurse/staff activity as doctor revenue.

    Priority is the patient's explicit assigned provider, then a provider actor, then the
    most recent active treating provider. If none is trustworthy, leave attribution empty.
    """
    tenant_id = current_user.tenant_id

    assigned = await _valid_provider_id(db, tenant_id, patient.assigned_doctor_id)
    if assigned is not None:
        return assigned

    actor_role = str(getattr(current_user, "role", "")).lower()
    if actor_role in DOCTOR_ROLES:
        actor = await _valid_provider_id(db, tenant_id, current_user.id)
        if actor is not None:
            return actor

    stmt = (
        select(models.Treatment.doctor_id)
        .join(models.User, models.Treatment.doctor_id == models.User.id)
        .where(
            models.Treatment.patient_id == patient.id,
            models.Treatment.is_deleted == False,  # noqa: E712
            models.Treatment.doctor_id.isnot(None),
            models.User.tenant_id == tenant_id,
            models.User.role.in_(DOCTOR_ROLES),
            models.User.is_active == True,  # noqa: E712
            models.User.is_deleted == False,  # noqa: E712
        )
        .order_by(models.Treatment.date.desc(), models.Treatment.id.desc())
        .limit(1)
    )
    return (await db.execute(stmt)).scalar_one_or_none()


@cache_response(ttl_seconds=300)
async def _get_cached_laboratories(db: AsyncSession, tenant_id: int):
    stmt = (
        select(models.Laboratory)
        .where(models.Laboratory.tenant_id == tenant_id)
        .order_by(models.Laboratory.name)
    )
    result = await db.execute(stmt)
    return list(result.scalars().all())


@router.get("/laboratories")
async def get_laboratories(
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.LAB_READ)),
):
    labs = await _get_cached_laboratories(db, current_user.tenant_id)
    return success_response(labs)


@router.post("/laboratories")
async def create_laboratory(
    lab: schemas.LaboratoryCreate,
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.LAB_WRITE)),
):
    db_lab = await LabService(db, current_user.tenant_id).create_laboratory(lab)
    invalidate_dashboard_cache(current_user.tenant_id)
    invalidate_cache("_get_cached_laboratories")
    return success_response(db_lab)


# Register static performance route before /laboratories/{lab_id}.
@router.get("/laboratories/performance/summary")
async def get_laboratories_performance_summary(
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.LAB_READ)),
):
    tenant_tz = await get_tenant_timezone(db, current_user.tenant_id)
    lab_ids = (
        await db.execute(
            select(models.Laboratory.id).where(
                models.Laboratory.tenant_id == current_user.tenant_id,
            )
        )
    ).scalars().all()
    order_rows = (
        await db.execute(
            select(
                models.LabOrder.laboratory_id,
                models.LabOrder.status,
                models.LabOrder.delivery_date,
                models.LabOrder.received_date,
                models.LabOrder.revision_count,
            ).where(
                models.LabOrder.tenant_id == current_user.tenant_id,
                models.LabOrder.laboratory_id.isnot(None),
            )
        )
    ).all()
    grouped: dict[int, list] = {int(lab_id): [] for lab_id in lab_ids}
    for row in order_rows:
        grouped.setdefault(int(row.laboratory_id), []).append(row)
    summary = {
        str(lab_id): compute_lab_performance_metrics(rows, tenant_tz)
        for lab_id, rows in grouped.items()
    }
    return success_response(summary)


@router.get("/laboratories/{lab_id}")
async def get_laboratory(
    lab_id: int,
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.LAB_READ)),
):
    lab = (
        await db.execute(
            select(models.Laboratory).where(
                models.Laboratory.id == lab_id,
                models.Laboratory.tenant_id == current_user.tenant_id,
            )
        )
    ).scalars().first()
    if not lab:
        raise HTTPException(status_code=404, detail="Laboratory not found")
    return success_response(lab)


@router.put("/laboratories/{lab_id}")
async def update_laboratory(
    lab_id: int,
    lab_update: schemas.LaboratoryUpdate,
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.LAB_WRITE)),
):
    try:
        lab = await LabService(db, current_user.tenant_id).update_laboratory(lab_id, lab_update)
    except LabServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    invalidate_dashboard_cache(current_user.tenant_id)
    invalidate_cache("_get_cached_laboratories")
    return success_response(lab)


@router.delete("/laboratories/{lab_id}")
async def delete_laboratory(
    lab_id: int,
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.LAB_WRITE)),
):
    try:
        await LabService(db, current_user.tenant_id).delete_laboratory(lab_id)
    except LabServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    invalidate_dashboard_cache(current_user.tenant_id)
    invalidate_cache("_get_cached_laboratories")
    return success_response(message="Laboratory deleted successfully")


@router.get("/lab-orders")
async def get_lab_orders(
    laboratory_id: int = None,
    status: str = None,
    patient_id: int | None = None,
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.LAB_READ)),
):
    visible_ids = await visible_patient_ids_query(db, current_user)
    stmt = (
        select(models.LabOrder)
        .join(models.Patient, models.LabOrder.patient_id == models.Patient.id)
        .options(
            selectinload(models.LabOrder.patient),
            selectinload(models.LabOrder.laboratory),
        )
        .where(
            models.LabOrder.tenant_id == current_user.tenant_id,
            models.Patient.is_deleted == False,  # noqa: E712
            models.LabOrder.patient_id.in_(visible_ids),
        )
    )
    if laboratory_id:
        stmt = stmt.where(models.LabOrder.laboratory_id == laboratory_id)
    if status:
        stmt = stmt.where(models.LabOrder.status == status)
    if patient_id is not None:
        stmt = stmt.where(models.LabOrder.patient_id == patient_id)
    stmt = stmt.order_by(models.LabOrder.order_date.desc(), models.LabOrder.id.desc()).offset(skip).limit(limit)
    orders = (await db.execute(stmt)).scalars().all()

    order_ids = [o.id for o in orders]
    payment_map = await get_order_payment_map(db, current_user.tenant_id, order_ids)
    fsm_mode = await resolve_lab_fsm_mode(db, current_user.tenant_id)

    result = [
        format_lab_order_dict(
            order,
            paid_amount=payment_map.get(order.id, Decimal("0.00")),
            patient_name=order.patient.name if order.patient else None,
            laboratory_name=order.laboratory.name if order.laboratory else None,
            fsm_mode=fsm_mode,
        )
        for order in orders
    ]
    return success_response(result)


@router.post("/lab-orders")
async def create_lab_order(
    order: schemas.LabOrderCreate,
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.LAB_WRITE)),
):
    if not order.patient_id:
        raise HTTPException(status_code=400, detail="Patient is required")
    await ensure_patient_visible(db, current_user, order.patient_id)
    fsm_mode = await resolve_lab_fsm_mode(db, current_user.tenant_id)

    patient = (
        await db.execute(
            select(models.Patient).where(
                models.Patient.id == order.patient_id,
                models.Patient.tenant_id == current_user.tenant_id,
                models.Patient.is_deleted == False,  # noqa: E712
            )
        )
    ).scalars().first()
    if not patient:
        raise HTTPException(status_code=404, detail="Patient not found")

    provider_id = await _resolve_lab_provider_id(db, current_user, patient)
    try:
        db_order, is_existing = await LabService(db, current_user.tenant_id).create_lab_order(
            order, doctor_id=provider_id, commit=True, return_meta=True, source="router"
        )
    except LabServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    if not is_existing:
        invalidate_dashboard_cache(current_user.tenant_id)

    payment_map = await get_order_payment_map(db, current_user.tenant_id, [db_order.id])
    lab_name = (
        await db.execute(
            select(models.Laboratory.name).where(
                models.Laboratory.id == db_order.laboratory_id,
                models.Laboratory.tenant_id == current_user.tenant_id,
            )
        )
    ).scalar_one_or_none()
    result = format_lab_order_dict(
        db_order,
        paid_amount=payment_map.get(db_order.id, Decimal("0.00")),
        patient_name=patient.name,
        laboratory_name=lab_name,
        is_existing=is_existing,
        fsm_mode=fsm_mode,
    )
    return success_response(result)


# Register the static stats route before /lab-orders/{order_id}.
@router.get("/lab-orders/stats/summary")
async def get_lab_orders_stats(
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.FINANCIAL_READ)),
):
    base_query_stmt = (
        select(models.LabOrder)
        .join(models.Patient, models.LabOrder.patient_id == models.Patient.id)
        .where(
            models.LabOrder.tenant_id == current_user.tenant_id,
            models.Patient.is_deleted == False,  # noqa: E712
        )
    )
    total_orders = await db.scalar(
        select(func.count()).select_from(
            base_query_stmt.where(
                or_(models.LabOrder.status.is_(None), models.LabOrder.status != "cancelled")
            ).subquery()
        )
    ) or 0
    pending_orders = await db.scalar(
        select(func.count()).select_from(
            base_query_stmt.where(models.LabOrder.status == "pending").subquery()
        )
    ) or 0
    in_progress_orders = await db.scalar(
        select(func.count()).select_from(
            base_query_stmt.where(models.LabOrder.status == "in_progress").subquery()
        )
    ) or 0
    completed_orders = await db.scalar(
        select(func.count()).select_from(
            base_query_stmt.where(models.LabOrder.status == "completed").subquery()
        )
    ) or 0
    total_cost = await db.scalar(
        select(func.coalesce(func.sum(models.LabOrder.cost), 0))
        .join(models.Patient, models.LabOrder.patient_id == models.Patient.id)
        .where(
            models.LabOrder.tenant_id == current_user.tenant_id,
            models.Patient.is_deleted == False,  # noqa: E712
            models.LabOrder.status != "cancelled",
        )
    ) or 0
    # Revenue per order: prefer the patient price; fall back to the linked
    # treatment cost when price_to_patient is 0/NULL so bogus negative profit
    # (e.g. -701) cannot appear. Cancelled orders never count.
    patient_revenue = func.coalesce(
        func.nullif(models.LabOrder.price_to_patient, 0),
        models.Treatment.cost,
        0,
    )
    total_revenue = await db.scalar(
        select(func.coalesce(func.sum(patient_revenue), 0))
        .select_from(models.LabOrder)
        .join(models.Patient, models.LabOrder.patient_id == models.Patient.id)
        .outerjoin(
            models.Treatment,
            and_(
                models.LabOrder.treatment_id == models.Treatment.id,
                models.Treatment.tenant_id == current_user.tenant_id,
                models.Treatment.is_deleted == False,  # noqa: E712
            ),
        )
        .where(
            models.LabOrder.tenant_id == current_user.tenant_id,
            models.Patient.is_deleted == False,  # noqa: E712
            or_(models.LabOrder.status.is_(None), models.LabOrder.status != "cancelled"),
        )
    ) or 0
    total_labs = await db.scalar(
        select(func.count(models.Laboratory.id)).where(
            models.Laboratory.tenant_id == current_user.tenant_id,
            models.Laboratory.is_active == True,  # noqa: E712
        )
    ) or 0
    unpaid_orders_count = await get_unpaid_orders_count(db, current_user.tenant_id)
    return success_response(
        {
            "total_orders": total_orders,
            "pending_orders": pending_orders,
            "in_progress_orders": in_progress_orders,
            "completed_orders": completed_orders,
            "total_cost": total_cost,
            "total_revenue": total_revenue,
            "profit": total_revenue - total_cost,
            "total_labs": total_labs,
            "unpaid_orders_count": unpaid_orders_count,
        }
    )


# Register the static upcoming alerts route before /lab-orders/{order_id} (Amendment A3).
@router.get("/lab-orders/alerts/upcoming")
async def get_lab_orders_upcoming_alerts(
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.LAB_READ)),
):
    alerts = await get_upcoming_late_lab_alerts(db, current_user)
    return success_response(alerts)


@router.get("/lab-orders/{order_id}")
async def get_lab_order(
    order_id: int,
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.LAB_READ)),
):
    order = (
        await db.execute(
            select(models.LabOrder)
            .options(
                selectinload(models.LabOrder.patient),
                selectinload(models.LabOrder.laboratory),
            )
            .where(
                models.LabOrder.id == order_id,
                models.LabOrder.tenant_id == current_user.tenant_id,
            )
        )
    ).scalars().first()
    if not order:
        raise HTTPException(status_code=404, detail="Lab order not found")
    await ensure_patient_visible(db, current_user, order.patient_id, detail="Lab order not found")

    payment_map = await get_order_payment_map(db, current_user.tenant_id, [order.id])
    fsm_mode = await resolve_lab_fsm_mode(db, current_user.tenant_id)
    result = format_lab_order_dict(
        order,
        paid_amount=payment_map.get(order.id, Decimal("0.00")),
        patient_name=order.patient.name if order.patient else None,
        laboratory_name=order.laboratory.name if order.laboratory else None,
        fsm_mode=fsm_mode,
    )
    return success_response(result)


@router.put("/lab-orders/{order_id}")
async def update_lab_order(
    order_id: int,
    order_update: schemas.LabOrderUpdate,
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.LAB_WRITE)),
):
    existing = (
        await db.execute(
            select(models.LabOrder)
            .options(selectinload(models.LabOrder.patient))
            .where(
                models.LabOrder.id == order_id,
                models.LabOrder.tenant_id == current_user.tenant_id,
            )
        )
    ).scalars().first()
    if not existing:
        raise HTTPException(status_code=404, detail="Lab order not found")
    await ensure_patient_visible(db, current_user, existing.patient_id, detail="Lab order not found")

    valid_existing_provider = await _valid_provider_id(
        db, current_user.tenant_id, existing.doctor_id
    )
    resolved_doctor_id = (
        None
        if valid_existing_provider is not None
        else await _resolve_lab_provider_id(db, current_user, existing.patient)
    )

    try:
        order = await LabService(db, current_user.tenant_id).update_lab_order(
            order_id,
            order_update,
            actor_user_id=current_user.id,
            current_user=current_user,
            resolved_doctor_id=resolved_doctor_id,
            source="router",
            linked_treatment_stmt_fn=_linked_treatment_stmt,
        )
    except LabServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    invalidate_dashboard_cache(current_user.tenant_id)
    fsm_mode = await resolve_lab_fsm_mode(db, current_user.tenant_id)
    patient_name = (
        await db.execute(
            select(models.Patient.name).where(
                models.Patient.id == order.patient_id,
                models.Patient.tenant_id == current_user.tenant_id,
            )
        )
    ).scalar_one_or_none()
    lab_name = (
        await db.execute(
            select(models.Laboratory.name).where(
                models.Laboratory.id == order.laboratory_id,
                models.Laboratory.tenant_id == current_user.tenant_id,
            )
        )
    ).scalar_one_or_none()
    payment_map = await get_order_payment_map(db, current_user.tenant_id, [order.id])
    result = format_lab_order_dict(
        order,
        paid_amount=payment_map.get(order.id, Decimal("0.00")),
        patient_name=patient_name,
        laboratory_name=lab_name,
        fsm_mode=fsm_mode,
    )
    return success_response(result)


@router.post("/lab-orders/{order_id}/cancel")
async def cancel_lab_order(
    order_id: int,
    payload: schemas.LabOrderCancelRequest,
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.LAB_WRITE)),
):
    existing = (
        await db.execute(
            select(models.LabOrder).where(
                models.LabOrder.id == order_id,
                models.LabOrder.tenant_id == current_user.tenant_id,
            )
        )
    ).scalars().first()
    if not existing:
        raise HTTPException(status_code=404, detail="Lab order not found")
    await ensure_patient_visible(db, current_user, existing.patient_id, detail="Lab order not found")

    try:
        order = await LabService(db, current_user.tenant_id).cancel_lab_order(
            order_id,
            settlement_decision=payload.settlement_decision,
            supplier_credit_amount=payload.supplier_credit_amount,
            reason=payload.reason,
            actor_user_id=current_user.id,
            current_user=current_user,
            source="router",
        )
    except LabServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    invalidate_dashboard_cache(current_user.tenant_id)
    fsm_mode = await resolve_lab_fsm_mode(db, current_user.tenant_id)
    payment_map = await get_order_payment_map(db, current_user.tenant_id, [order.id])
    return success_response(
        format_lab_order_dict(
            order,
            paid_amount=payment_map.get(order.id, Decimal("0.00")),
            fsm_mode=fsm_mode,
        )
    )


@router.get("/laboratories/{lab_id}/payable")
async def get_lab_payable_summary(
    lab_id: int,
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.LAB_READ)),
):
    svc = LabService(db, current_user.tenant_id)
    lab = await svc.get_laboratory(lab_id)
    if not lab:
        raise HTTPException(status_code=404, detail="Laboratory not found")
    summary = await svc.get_lab_payable_and_credit(laboratory_id=lab_id)
    return success_response({k: float(v) for k, v in summary.items()})


@router.delete("/lab-orders/{order_id}")
async def delete_lab_order(
    order_id: int,
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.LAB_WRITE)),
):
    order = (
        await db.execute(
            select(models.LabOrder).where(
                models.LabOrder.id == order_id,
                models.LabOrder.tenant_id == current_user.tenant_id,
            )
        )
    ).scalars().first()
    if not order:
        raise HTTPException(status_code=404, detail="Lab order not found")
    await ensure_patient_visible(db, current_user, order.patient_id, detail="Lab order not found")

    try:
        await LabService(db, current_user.tenant_id).delete_lab_order(order_id, current_user=current_user)
    except LabServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    invalidate_dashboard_cache(current_user.tenant_id)
    return success_response(message="Lab order deleted successfully")


@router.get("/patients/{patient_id}/lab_orders")
async def get_patient_lab_orders(
    patient_id: int,
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.LAB_READ)),
):
    await ensure_patient_visible(db, current_user, patient_id)
    patient = (
        await db.execute(
            select(models.Patient).where(
                models.Patient.id == patient_id,
                models.Patient.tenant_id == current_user.tenant_id,
                models.Patient.is_deleted == False,  # noqa: E712
            )
        )
    ).scalars().first()
    if not patient:
        raise HTTPException(status_code=404, detail="Patient not found")

    orders = (
        await db.execute(
            select(models.LabOrder)
            .options(selectinload(models.LabOrder.laboratory))
            .where(
                models.LabOrder.patient_id == patient_id,
                models.LabOrder.tenant_id == current_user.tenant_id,
            )
            .order_by(models.LabOrder.order_date.desc())
        )
    ).scalars().all()

    order_ids = [o.id for o in orders]
    payment_map = await get_order_payment_map(db, current_user.tenant_id, order_ids)
    fsm_mode = await resolve_lab_fsm_mode(db, current_user.tenant_id)

    result = [
        format_lab_order_dict(
            order,
            paid_amount=payment_map.get(order.id, Decimal("0.00")),
            patient_name=patient.name,
            laboratory_name=order.laboratory.name if order.laboratory else None,
            fsm_mode=fsm_mode,
        )
        for order in orders
    ]
    return success_response(result)


def _money_json(value) -> float:
    return float(quantize_money(as_decimal(value)))


def build_lab_stats_payload(
    *,
    lab_id: int,
    lab_name: str,
    total_orders: int,
    pending_orders: int,
    completed_orders: int,
    total_cost,
    total_revenue,
    total_paid,
    unpaid_orders_count: int = 0,
    unallocated_payments_total=0,
    unallocated_payments_count: int = 0,
    performance: dict | None = None,
) -> dict:
    total_cost_d = as_decimal(total_cost)
    total_revenue_d = as_decimal(total_revenue)
    total_paid_d = as_decimal(total_paid)
    unallocated_total_d = as_decimal(unallocated_payments_total)
    perf = performance or {}
    return {
        "lab_id": lab_id,
        "lab_name": lab_name,
        "total_orders": int(total_orders),
        "pending_orders": int(pending_orders),
        "completed_orders": int(completed_orders),
        "total_cost": _money_json(total_cost_d),
        "total_revenue": _money_json(total_revenue_d),
        "total_paid": _money_json(total_paid_d),
        "balance": _money_json(total_cost_d - total_paid_d),
        "unpaid_orders_count": int(unpaid_orders_count),
        "unallocated_payments_total": _money_json(unallocated_total_d),
        "unallocated_payments_count": int(unallocated_payments_count),
        "average_delay_days": perf.get("average_delay_days"),
        "delay_sample_size": int(perf.get("delay_sample_size", 0)),
        "revision_rate": float(perf.get("revision_rate", 0.0)),
        "revised_orders_count": int(perf.get("revised_orders_count", 0)),
        "non_cancelled_orders_count": int(perf.get("non_cancelled_orders_count", 0)),
    }


@router.get("/laboratories/{lab_id}/stats")
async def get_lab_stats(
    lab_id: int,
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.FINANCIAL_READ)),
):
    lab = (
        await db.execute(
            select(models.Laboratory).where(
                models.Laboratory.id == lab_id,
                models.Laboratory.tenant_id == current_user.tenant_id,
            )
        )
    ).scalars().first()
    if not lab:
        raise HTTPException(status_code=404, detail="Laboratory not found")

    base_query_stmt = select(models.LabOrder).where(
        models.LabOrder.laboratory_id == lab_id,
        models.LabOrder.tenant_id == current_user.tenant_id,
    )
    total_orders = await db.scalar(
        select(func.count()).select_from(
            base_query_stmt.where(
                or_(models.LabOrder.status.is_(None), models.LabOrder.status != "cancelled")
            ).subquery()
        )
    ) or 0
    pending_orders = await db.scalar(
        select(func.count()).select_from(
            base_query_stmt.where(models.LabOrder.status == "pending").subquery()
        )
    ) or 0
    completed_orders = await db.scalar(
        select(func.count()).select_from(
            base_query_stmt.where(models.LabOrder.status == "completed").subquery()
        )
    ) or 0
    total_cost = as_decimal(
        await db.scalar(
            select(func.sum(models.LabOrder.cost)).where(
                models.LabOrder.laboratory_id == lab_id,
                models.LabOrder.tenant_id == current_user.tenant_id,
                or_(models.LabOrder.status.is_(None), models.LabOrder.status != "cancelled"),
            )
        )
    )
    patient_revenue = func.coalesce(
        func.nullif(models.LabOrder.price_to_patient, 0),
        models.Treatment.cost,
        0,
    )
    total_revenue = as_decimal(
        await db.scalar(
            select(func.coalesce(func.sum(patient_revenue), 0))
            .select_from(models.LabOrder)
            .outerjoin(
                models.Treatment,
                and_(
                    models.LabOrder.treatment_id == models.Treatment.id,
                    models.Treatment.tenant_id == current_user.tenant_id,
                    models.Treatment.is_deleted == False,  # noqa: E712
                ),
            )
            .where(
                models.LabOrder.laboratory_id == lab_id,
                models.LabOrder.tenant_id == current_user.tenant_id,
                or_(models.LabOrder.status.is_(None), models.LabOrder.status != "cancelled"),
            )
        )
    )
    total_paid = as_decimal(
        await db.scalar(
            select(func.sum(models.LabPayment.amount)).where(
                models.LabPayment.laboratory_id == lab_id,
                models.LabPayment.tenant_id == current_user.tenant_id,
            )
        )
    )
    unpaid_orders_count = await get_unpaid_orders_count(db, current_user.tenant_id, lab_id)
    unallocated_total, unallocated_count = await get_unallocated_payments_stats(
        db, current_user.tenant_id, lab_id
    )
    tenant_tz = await get_tenant_timezone(db, current_user.tenant_id)
    perf_rows = (
        await db.execute(
            select(
                models.LabOrder.status,
                models.LabOrder.delivery_date,
                models.LabOrder.received_date,
                models.LabOrder.revision_count,
            ).where(
                models.LabOrder.laboratory_id == lab_id,
                models.LabOrder.tenant_id == current_user.tenant_id,
            )
        )
    ).all()
    performance = compute_lab_performance_metrics(perf_rows, tenant_tz)
    return build_lab_stats_payload(
        lab_id=lab_id,
        lab_name=lab.name,
        total_orders=total_orders,
        pending_orders=pending_orders,
        completed_orders=completed_orders,
        total_cost=total_cost,
        total_revenue=total_revenue,
        total_paid=total_paid,
        unpaid_orders_count=unpaid_orders_count,
        unallocated_payments_total=unallocated_total,
        unallocated_payments_count=unallocated_count,
        performance=performance,
    )


@router.post("/laboratories/{lab_id}/payments")
async def create_lab_payment(
    request: Request,
    lab_id: int,
    payment: schemas.LabPaymentCreate,
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.FINANCIAL_WRITE)),
):
    tenant_id = require_tenant_id(current_user)
    idempotency_key = enforce_v2_financial_write_contract(
        request,
        operation="lab_payment.create",
    )
    expected_restore_epoch = parse_restore_epoch_header(request)
    intent = None
    explicit_date = payment.date if "date" in payment.model_fields_set else None
    intent_payload = payment.model_dump(mode="python")
    if explicit_date is None:
        intent_payload["date"] = None
    if idempotency_key:
        try:
            resolution = await FinancialIntentService.reserve_or_replay(
                db,
                tenant_id=tenant_id,
                actor_id=current_user.id,
                operation="lab_payment.create",
                target_id=str(lab_id),
                idempotency_key=idempotency_key,
                payload=intent_payload,
                expected_restore_epoch=expected_restore_epoch,
            )
        except FinancialIntentError as exc:
            await db.rollback()
            raise HTTPException(status_code=exc.status_code, detail=exc.to_detail()) from exc
        if resolution.replayed:
            try:
                lp_id = require_positive_int_ref(
                    resolution.result_ref,
                    "lab_payment_id",
                    operation="lab_payment.create",
                )
                require_optional_positive_int_match(
                    resolution.result_ref,
                    "laboratory_id",
                    lab_id,
                    operation="lab_payment.create",
                )
                orig = (
                    await db.execute(
                        select(models.LabPayment).where(
                            models.LabPayment.id == lp_id,
                            models.LabPayment.tenant_id == tenant_id,
                            models.LabPayment.laboratory_id == lab_id,
                        )
                    )
                ).scalars().first()
                if orig is None:
                    raise_reconciliation_missing("lab_payment.create")
                require_exact_money_match(
                    payment.amount,
                    orig.amount,
                    operation="lab_payment.create",
                )
                require_optional_datetime_match(
                    explicit_date,
                    orig.date,
                    operation="lab_payment.create",
                )
                if (orig.method or "").strip().lower() != (payment.method or "").strip().lower():
                    raise_reconciliation_missing("lab_payment.create")
                if orig.notes != payment.notes:
                    raise_reconciliation_missing("lab_payment.create")
                require_optional_money_match(
                    resolution.result_ref,
                    "amount",
                    orig.amount,
                    operation="lab_payment.create",
                )
            except FinancialIntentError as exc:
                await db.rollback()
                raise HTTPException(status_code=exc.status_code, detail=exc.to_detail()) from exc
            return success_response(orig)
        intent = resolution.intent
    elif expected_restore_epoch is not None:
        try:
            await FinancialIntentService.verify_restore_gate_and_epoch(
                db,
                tenant_id=tenant_id,
                expected_restore_epoch=expected_restore_epoch,
            )
        except FinancialIntentError as exc:
            await db.rollback()
            raise HTTPException(
                status_code=exc.status_code,
                detail=exc.to_detail(),
            ) from exc

    lab_service = LabService(db, tenant_id)
    try:
        if intent is not None:
            db_payment = await lab_service.create_lab_payment(
                lab_id,
                payment,
                commit=False,
                defer_post_commit_effects=True,
            )
            await lab_service.complete_financial_intent(
                intent,
                {
                    "lab_payment_id": db_payment.id,
                    "laboratory_id": lab_id,
                    "amount": str(db_payment.amount),
                },
                commit=True,
                defer_post_commit_effects=True,
            )
        else:
            db_payment = await lab_service.create_lab_payment(
                lab_id,
                payment,
                commit=True,
                defer_post_commit_effects=True,
            )
    except LabServiceError as exc:
        await db.rollback()
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    except Exception:
        await db.rollback()
        raise
    invalidate_dashboard_cache(tenant_id)
    return success_response(db_payment)


@router.get("/laboratories/{lab_id}/payments")
async def get_lab_payments(
    lab_id: int,
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.FINANCIAL_READ)),
):
    payments = (
        await db.execute(
            select(models.LabPayment)
            .where(
                models.LabPayment.laboratory_id == lab_id,
                models.LabPayment.tenant_id == current_user.tenant_id,
            )
            .order_by(models.LabPayment.date.desc(), models.LabPayment.id.desc())
            .offset(skip)
            .limit(limit)
        )
    ).scalars().all()
    return success_response(payments)


@router.post("/laboratories/{lab_id}/payments/{payment_id}/allocate")
async def allocate_lab_payment(
    lab_id: int,
    payment_id: int,
    payload: schemas.LabPaymentAllocate,
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.FINANCIAL_WRITE)),
):
    try:
        payment = await LabService(db, current_user.tenant_id).allocate_payment(
            lab_id, payment_id, payload.lab_order_id, current_user=current_user
        )
    except LabServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    invalidate_dashboard_cache(current_user.tenant_id)
    return success_response(payment)


@router.delete("/laboratories/{lab_id}/payments/{payment_id}/allocation")
async def deallocate_lab_payment(
    lab_id: int,
    payment_id: int,
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.FINANCIAL_WRITE)),
):
    try:
        payment = await LabService(db, current_user.tenant_id).deallocate_payment(
            lab_id, payment_id, current_user=current_user
        )
    except LabServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    invalidate_dashboard_cache(current_user.tenant_id)
    return success_response(payment)


@router.post(
    "/patients/{patient_id}/clinical-work-items/{work_item_id}/lab-handoff",
    summary="1-Tap Lab Handoff for Clinical Work Item (G12-M06)",
)
async def create_clinical_lab_handoff(
    patient_id: int,
    work_item_id: int,
    payload: schemas.LabHandoffCreate,
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.LAB_WRITE)),
):
    """1-Tap Chairside Lab Handoff (Slice S28 / G12-M06) delegated to LabService."""
    await ensure_patient_visible(db, current_user, patient_id)
    patient = (
        await db.execute(
            select(models.Patient).where(
                models.Patient.id == patient_id,
                models.Patient.tenant_id == current_user.tenant_id,
                models.Patient.is_deleted == False,  # noqa: E712
            )
        )
    ).scalars().first()
    provider_id = await _resolve_lab_provider_id(db, current_user, patient) if patient else None
    try:
        db_order, is_existing, patient, lab = await LabService(
            db, current_user.tenant_id
        ).create_clinical_lab_handoff(
            patient_id,
            work_item_id,
            payload,
            current_user=current_user,
            doctor_id=provider_id,
            source="router",
        )
    except LabServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    if not is_existing:
        invalidate_dashboard_cache(current_user.tenant_id)

    fsm_mode = await resolve_lab_fsm_mode(db, current_user.tenant_id)
    payment_map = await get_order_payment_map(db, current_user.tenant_id, [db_order.id])
    result = format_lab_order_dict(
        db_order,
        paid_amount=payment_map.get(db_order.id, Decimal("0.00")),
        patient_name=patient.name,
        laboratory_name=lab.name,
        is_existing=is_existing,
        fsm_mode=fsm_mode,
    )
    return success_response(result)

