"""Decimal-safe laboratory statistics layered over the current lab router."""

from importlib import import_module

from fastapi import Depends, HTTPException
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend import models
from backend.clinical.lab_performance import compute_lab_performance_metrics
from backend.core.money import as_decimal, quantize_money
from backend.core.permissions import Permission, require_permission
from backend.database import get_async_db

from backend.services.lab_service import (
    get_unpaid_orders_count,
    get_unallocated_payments_stats,
)
from backend.services.tenant_time_service import get_tenant_timezone

_base = import_module("backend.routers.laboratories")

router = _base.router
router.routes[:] = [
    route for route in router.routes
    if not (
        getattr(route, "path", None) == "/laboratories/{lab_id}/stats"
        and "GET" in getattr(route, "methods", set())
    )
]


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
    lab = (await db.execute(select(models.Laboratory).where(
        models.Laboratory.id == lab_id,
        models.Laboratory.tenant_id == current_user.tenant_id,
    ))).scalars().first()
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
    pending_orders = await db.scalar(select(func.count()).select_from(base_query_stmt.where(models.LabOrder.status == "pending").subquery())) or 0
    completed_orders = await db.scalar(select(func.count()).select_from(base_query_stmt.where(models.LabOrder.status == "completed").subquery())) or 0
    total_cost = as_decimal(await db.scalar(select(func.sum(models.LabOrder.cost)).where(
        models.LabOrder.laboratory_id == lab_id,
        models.LabOrder.tenant_id == current_user.tenant_id,
        or_(models.LabOrder.status.is_(None), models.LabOrder.status != "cancelled"),
    )))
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
    total_paid = as_decimal(await db.scalar(select(func.sum(models.LabPayment.amount)).where(
        models.LabPayment.laboratory_id == lab_id,
        models.LabPayment.tenant_id == current_user.tenant_id,
    )))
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


for _name in dir(_base):
    if _name.startswith("_") or _name in globals():
        continue
    globals()[_name] = getattr(_base, _name)
