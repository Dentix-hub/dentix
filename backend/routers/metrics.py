"""Unified Metrics API router with Decimal-safe profitability and tenant-local trends."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend import models
from backend.core.money import as_decimal, quantize_money
from backend.core.monitoring import metrics
from backend.core.permissions import Permission, require_permission
from backend.core.response import success_response
from backend.core.tenant_context import require_tenant_id
from backend.database import get_async_db
from backend.models import User
from backend.services.accounting_service import build_period_active_payment_predicate
from backend.services.inventory_service import inventory_service
from backend.services.patient_account_adjustment_service import active_adjustment_filter
from backend.services.tenant_time_service import get_tenant_timezone
from backend.utils.tenant_time import (
    resolve_timezone,
    tenant_day_utc_bounds_naive,
    tenant_local_date,
)

router = APIRouter(prefix="/metrics", tags=["Metrics"])


def _require_platform_metrics(current_user: User) -> None:
    """Global process telemetry is a platform-admin surface, not clinic analytics."""
    if current_user.role != "super_admin":
        raise HTTPException(status_code=403, detail="Insufficient permissions")


def _parse_local_date(value: str, field_name: str):
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid {field_name}; expected YYYY-MM-DD",
        ) from exc


def _money_json(value) -> float:
    return float(quantize_money(as_decimal(value)))


def build_profitability_payload(
    period: str,
    revenue,
    expenses,
    lab_costs,
    material_costs,
) -> dict:
    revenue_d = as_decimal(revenue)
    expenses_d = as_decimal(expenses)
    lab_costs_d = as_decimal(lab_costs)
    material_costs_d = as_decimal(material_costs)
    # Material consumption is analytical only to avoid double-counting inventory purchases in expenses.
    total_costs = expenses_d + lab_costs_d
    net_profit = revenue_d - total_costs
    margin_percent = (
        net_profit / revenue_d * Decimal("100")
        if revenue_d > 0
        else Decimal("0")
    )
    return {
        "period": period,
        "revenue": _money_json(revenue_d),
        "breakdown": {
            "expenses": _money_json(expenses_d),
            "lab_costs": _money_json(lab_costs_d),
            "material_costs": _money_json(material_costs_d),
        },
        "material_costs_included_in_total": False,
        "total_costs": _money_json(total_costs),
        "net_profit": _money_json(net_profit),
        "margin_percent": float(margin_percent.quantize(Decimal("0.1"))),
    }


@router.get("/stats")
async def get_metrics_stats(
    current_user: User = Depends(require_permission(Permission.FINANCIAL_READ)),
):
    """Get global application telemetry for platform administration."""
    _require_platform_metrics(current_user)
    return success_response(data=metrics.get_stats())


@router.get("/alerts")
async def get_active_alerts(
    current_user: User = Depends(require_permission(Permission.FINANCIAL_READ)),
):
    """Get current global monitoring alerts."""
    _require_platform_metrics(current_user)
    alerts = metrics.check_alerts()
    return success_response(data={"alerts": alerts, "count": len(alerts)})


@router.get("/business")
async def get_business_metrics(
    current_user: User = Depends(require_permission(Permission.FINANCIAL_READ)),
):
    """Get global in-process business counters for platform administration."""
    # MetricsCollector business counters are process-global and have no tenant
    # dimension. Exposing them to clinic users would leak cross-tenant counts and
    # payment totals, so this endpoint is intentionally platform-only.
    _require_platform_metrics(current_user)
    stats = metrics.get_stats()
    return success_response(data={
        "business_metrics": stats.get("business_metrics", {}),
        "timestamp": stats.get("timestamp"),
    })


@router.get("/profitability")
async def get_profitability(
    period: str = "30d",
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(require_permission(Permission.FINANCIAL_READ)),
):
    """Get tenant-scoped Net Profit Breakdown using Decimal-safe money math."""
    if current_user.role not in ["admin", "super_admin"]:
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    tenant_id = require_tenant_id(current_user)
    now_utc = datetime.now(timezone.utc)
    now = now_utc.replace(tzinfo=None)
    if period == "24h":
        start_utc = now_utc - timedelta(hours=24)
    elif period == "7d":
        start_utc = now_utc - timedelta(days=7)
    elif period == "90d":
        start_utc = now_utc - timedelta(days=90)
    else:
        start_utc = now_utc - timedelta(days=30)
    start_date = start_utc.replace(tzinfo=None)

    timezone_name = await get_tenant_timezone(db, tenant_id)
    expense_start_date = tenant_local_date(timezone_name, now_utc=start_utc)
    expense_end_date = tenant_local_date(timezone_name, now_utc=now_utc)

    refund_subquery = (
        select(func.coalesce(func.sum(models.PatientAccountAdjustment.amount), 0))
        .join(
            models.Patient,
            models.PatientAccountAdjustment.patient_id == models.Patient.id,
        )
        .where(
            models.Patient.tenant_id == tenant_id,
            models.PatientAccountAdjustment.tenant_id == tenant_id,
            active_adjustment_filter(),
            models.PatientAccountAdjustment.adjustment_type == "refund",
            models.PatientAccountAdjustment.date >= start_date,
            models.PatientAccountAdjustment.date <= now,
        )
        .scalar_subquery()
    )

    revenue = as_decimal(
        (
            await db.execute(
                select(
                    func.coalesce(func.sum(models.Payment.amount), 0) - refund_subquery
                )
                .join(models.Patient, models.Payment.patient_id == models.Patient.id)
                .where(
                    models.Payment.date >= start_date,
                    models.Payment.date <= now,
                    models.Patient.tenant_id == tenant_id,
                    models.Payment.is_voided.is_(False),
                )
            )
        ).scalar()
    )
    expenses = as_decimal(
        (
            await db.execute(
                select(func.sum(models.Expense.cost)).where(
                    models.Expense.date >= expense_start_date,
                    models.Expense.date <= expense_end_date,
                    models.Expense.tenant_id == tenant_id,
                )
            )
        ).scalar()
    )
    lab_costs = as_decimal(
        (
            await db.execute(
                select(func.sum(models.LabPayment.amount)).where(
                    models.LabPayment.date >= start_date,
                    models.LabPayment.date <= now,
                    models.LabPayment.tenant_id == tenant_id,
                )
            )
        ).scalar()
    )
    material_costs = await inventory_service.get_cogs_summary(
        start_date=start_date,
        end_date=now,
        tenant_id=tenant_id,
        db=db,
    )
    return success_response(
        data=build_profitability_payload(
            period,
            revenue,
            expenses,
            lab_costs,
            material_costs,
        )
    )


@router.get("/profitability/trend")
async def get_profitability_trend(
    period: str = "30d",
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(require_permission(Permission.FINANCIAL_READ)),
):
    """Return daily Collected vs Manual Expenses for the exact tenant-local range."""
    if current_user.role not in {"admin", "super_admin", "manager", "accountant"}:
        raise HTTPException(status_code=403, detail="Insufficient permissions")

    tenant_id = require_tenant_id(current_user)
    timezone_name = await get_tenant_timezone(db, tenant_id)
    tenant_tz = resolve_timezone(timezone_name)

    if bool(start_date) != bool(end_date):
        raise HTTPException(
            status_code=400,
            detail="Both start_date and end_date are required when filtering by date",
        )

    if start_date and end_date:
        start_day = _parse_local_date(start_date, "start_date")
        end_day = _parse_local_date(end_date, "end_date")
        if end_day < start_day:
            raise HTTPException(status_code=400, detail="end_date must be on or after start_date")
    else:
        days = {"7d": 7, "30d": 30, "90d": 90}.get(period, 30)
        end_day = tenant_local_date(timezone_name)
        start_day = end_day - timedelta(days=days - 1)

    utc_start, _ = tenant_day_utc_bounds_naive(
        timezone_name,
        local_date=start_day,
    )
    _, utc_end_exclusive = tenant_day_utc_bounds_naive(
        timezone_name,
        local_date=end_day,
    )

    active_payment_predicate = await build_period_active_payment_predicate(
        db,
        tenant_id,
        timezone_name=timezone_name,
        local_start=start_day,
        local_end=end_day,
    )

    payment_rows = (
        await db.execute(
            select(models.Payment.date, models.Payment.amount)
            .join(models.Patient, models.Payment.patient_id == models.Patient.id)
            .where(
                models.Patient.tenant_id == tenant_id,
                active_payment_predicate,
                models.Payment.date >= utc_start,
                models.Payment.date < utc_end_exclusive,
            )
        )
    ).all()

    refund_rows = (
        await db.execute(
            select(
                models.PatientAccountAdjustment.date,
                models.PatientAccountAdjustment.amount,
            )
            .join(
                models.Patient,
                models.PatientAccountAdjustment.patient_id == models.Patient.id,
            )
            .where(
                models.Patient.tenant_id == tenant_id,
                models.PatientAccountAdjustment.tenant_id == tenant_id,
                active_adjustment_filter(),
                models.PatientAccountAdjustment.adjustment_type == "refund",
                models.PatientAccountAdjustment.date >= utc_start,
                models.PatientAccountAdjustment.date < utc_end_exclusive,
            )
        )
    ).all()

    collected_by_day: dict[str, Decimal] = {}
    for timestamp, amount in payment_rows:
        if timestamp is None:
            continue
        aware_utc = (
            timestamp.replace(tzinfo=timezone.utc)
            if timestamp.tzinfo is None
            else timestamp.astimezone(timezone.utc)
        )
        key = aware_utc.astimezone(tenant_tz).date().isoformat()
        collected_by_day[key] = collected_by_day.get(key, Decimal("0")) + as_decimal(amount)

    for timestamp, amount in refund_rows:
        if timestamp is None:
            continue
        aware_utc = (
            timestamp.replace(tzinfo=timezone.utc)
            if timestamp.tzinfo is None
            else timestamp.astimezone(timezone.utc)
        )
        key = aware_utc.astimezone(tenant_tz).date().isoformat()
        collected_by_day[key] = collected_by_day.get(key, Decimal("0")) - as_decimal(amount)

    expense_rows = (
        await db.execute(
            select(
                models.Expense.date.label("day"),
                func.coalesce(func.sum(models.Expense.cost), 0).label("amount"),
            )
            .where(
                models.Expense.tenant_id == tenant_id,
                models.Expense.date >= start_day,
                models.Expense.date <= end_day,
            )
            .group_by(models.Expense.date)
        )
    ).all()
    expenses_by_day = {
        day.isoformat(): as_decimal(amount)
        for day, amount in expense_rows
        if day is not None
    }

    timeline = []
    day = start_day
    while day <= end_day:
        key = day.isoformat()
        collected = collected_by_day.get(key, Decimal("0"))
        expenses = expenses_by_day.get(key, Decimal("0"))
        timeline.append(
            {
                "date": key,
                "revenue": _money_json(collected),
                "expenses": _money_json(expenses),
                "net_profit": _money_json(collected - expenses),
            }
        )
        day += timedelta(days=1)

    return success_response(
        data={
            "period": period,
            "start_date": start_day.isoformat(),
            "end_date": end_day.isoformat(),
            "timeline": timeline,
        }
    )
