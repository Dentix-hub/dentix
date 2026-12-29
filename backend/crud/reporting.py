"""Unified tenant-business-day financial reporting queries.

Treatment-derived totals exclude soft-deleted rows while event ownership
continues to follow the tenant-owned Patient relationship so historical NULL
event tenant IDs remain visible only to their owning clinic.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import and_, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend import models
from backend.core.money import as_decimal, quantize_money
from backend.services.patient_account_adjustment_service import (
    active_adjustment_filter,
    query_adjustment_summary_totals,
    query_patient_adjustment_totals_map,
)
from backend.services.patient_position_service import get_patient_position_totals
from backend.utils.tenant_time import (
    serialize_utc_datetime,
    tenant_day_local_naive_bounds,
    tenant_day_utc_bounds_naive,
)


def _patient_scope(stmt, doctor_patient_scope_id: int | None):
    if doctor_patient_scope_id is not None:
        stmt = stmt.where(models.Patient.assigned_doctor_id == doctor_patient_scope_id)
    return stmt


async def get_today_debtors(
    db: AsyncSession,
    tenant_id: int,
    *,
    timezone_name: str,
    business_date: date,
    doctor_patient_scope_id: int | None = None,
) -> list[dict]:
    utc_start, utc_end = tenant_day_utc_bounds_naive(
        timezone_name,
        local_date=business_date,
    )
    cost_stmt = (
        select(
            models.Treatment.patient_id,
            func.sum(models.Treatment.cost - models.Treatment.discount).label("total_cost"),
        )
        .join(models.Patient, models.Treatment.patient_id == models.Patient.id)
        .where(
            models.Patient.tenant_id == tenant_id,
            models.Patient.is_deleted == False,  # noqa: E712
            models.Treatment.is_deleted == False,  # noqa: E712
            models.Treatment.date >= utc_start,
            models.Treatment.date < utc_end,
        )
        .group_by(models.Treatment.patient_id)
    )
    cost_stmt = _patient_scope(cost_stmt, doctor_patient_scope_id)
    cost_rows = (await db.execute(cost_stmt)).all()
    costs = {row.patient_id: float(row.total_cost or 0.0) for row in cost_rows}
    if not costs:
        return []

    paid_stmt = (
        select(
            models.Payment.patient_id,
            func.sum(models.Payment.amount).label("total_paid"),
        )
        .join(models.Patient, models.Payment.patient_id == models.Patient.id)
        .where(
            models.Patient.tenant_id == tenant_id,
            models.Patient.is_deleted == False,  # noqa: E712
            models.Payment.is_voided.is_(False),
            models.Payment.patient_id.in_(list(costs)),
            models.Payment.date >= utc_start,
            models.Payment.date < utc_end,
        )
        .group_by(models.Payment.patient_id)
    )
    paid_stmt = _patient_scope(paid_stmt, doctor_patient_scope_id)
    paid_rows = (await db.execute(paid_stmt)).all()
    paid = {row.patient_id: float(row.total_paid or 0.0) for row in paid_rows}

    adj_map = await query_patient_adjustment_totals_map(
        db,
        tenant_id,
        start=utc_start,
        end=utc_end,
        end_exclusive=True,
    )
    for pid in list(costs):
        if pid in adj_map:
            costs[pid] = costs[pid] - float(adj_map[pid]["general_discounts"])
            paid[pid] = paid.get(pid, 0.0) + float(adj_map[pid]["cash_delta"])

    debtor_ids = [
        patient_id
        for patient_id, total_cost in costs.items()
        if total_cost - paid.get(patient_id, 0.0) > 0
    ]
    if not debtor_ids:
        return []

    patient_stmt = select(models.Patient).where(
        models.Patient.tenant_id == tenant_id,
        models.Patient.is_deleted == False,  # noqa: E712
        models.Patient.id.in_(debtor_ids),
    )
    patient_stmt = _patient_scope(patient_stmt, doctor_patient_scope_id)
    patients = {
        patient.id: patient
        for patient in (await db.execute(patient_stmt)).scalars().all()
    }

    rows = []
    for patient_id in debtor_ids:
        patient = patients.get(patient_id)
        if patient is None:
            continue
        total_cost = costs[patient_id]
        total_paid = paid.get(patient_id, 0.0)
        rows.append(
            {
                "id": patient.id,
                "name": patient.name,
                "phone": str(patient.phone or ""),
                "amount": total_cost - total_paid,
                "total_cost": total_cost,
                "total_paid": total_paid,
            }
        )
    rows.sort(key=lambda row: (-row["amount"], row["name"] or "", row["id"]))
    return rows


async def get_today_payments(
    db: AsyncSession,
    tenant_id: int,
    *,
    timezone_name: str,
    business_date: date,
    doctor_patient_scope_id: int | None = None,
) -> list[dict]:
    """Return payments inside the tenant business day with explicit UTC dates."""
    utc_start, utc_end = tenant_day_utc_bounds_naive(
        timezone_name,
        local_date=business_date,
    )
    stmt = (
        select(models.Payment, models.Patient.name)
        .join(models.Patient, models.Payment.patient_id == models.Patient.id)
        .where(
            models.Patient.tenant_id == tenant_id,
            models.Patient.is_deleted == False,  # noqa: E712
            models.Payment.is_voided.is_(False),
            models.Payment.date >= utc_start,
            models.Payment.date < utc_end,
        )
        .order_by(models.Payment.date.desc(), models.Payment.id.desc())
    )
    stmt = _patient_scope(stmt, doctor_patient_scope_id)
    rows = (await db.execute(stmt)).all()
    return [
        {
            "id": payment.id,
            "amount": float(payment.amount or 0.0),
            "date": serialize_utc_datetime(payment.date),
            "patient_name": patient_name,
            "notes": payment.notes,
            "payment_method": payment.payment_method or "cash",
            "receipt_number": payment.receipt_number,
        }
        for payment, patient_name in rows
    ]


async def get_financial_stats(
    db: AsyncSession,
    tenant_id: int,
    *,
    timezone_name: str,
    business_date: date,
    doctor_patient_scope_id: int | None = None,
    is_doctor: bool = False,
) -> dict:
    utc_start, utc_end = tenant_day_utc_bounds_naive(
        timezone_name,
        local_date=business_date,
    )
    treatment_stmt = (
        select(
            func.sum(models.Treatment.cost).label("total_cost"),
            func.sum(models.Treatment.discount).label("total_discount"),
            func.sum(
                case(
                    (
                        and_(
                            models.Treatment.date >= utc_start,
                            models.Treatment.date < utc_end,
                        ),
                        models.Treatment.cost - models.Treatment.discount,
                    ),
                    else_=0,
                )
            ).label("today_revenue"),
        )
        .join(models.Patient, models.Treatment.patient_id == models.Patient.id)
        .where(
            models.Patient.tenant_id == tenant_id,
            models.Patient.is_deleted == False,  # noqa: E712
            models.Treatment.is_deleted == False,  # noqa: E712
        )
    )
    treatment_stmt = _patient_scope(treatment_stmt, doctor_patient_scope_id)
    treatment_row = (await db.execute(treatment_stmt)).first()
    total_cost = as_decimal(treatment_row.total_cost)
    total_discount = as_decimal(treatment_row.total_discount)
    total_revenue = total_cost - total_discount
    today_revenue = as_decimal(treatment_row.today_revenue)

    payment_stmt = (
        select(
            func.sum(models.Payment.amount).label("total_received"),
            func.sum(
                case(
                    (
                        and_(
                            models.Payment.date >= utc_start,
                            models.Payment.date < utc_end,
                        ),
                        models.Payment.amount,
                    ),
                    else_=0,
                )
            ).label("today_received"),
        )
        .join(models.Patient, models.Payment.patient_id == models.Patient.id)
        .where(
            models.Patient.tenant_id == tenant_id,
            models.Payment.is_voided.is_(False),
        )
    )
    payment_stmt = _patient_scope(payment_stmt, doctor_patient_scope_id)
    payment_row = (await db.execute(payment_stmt)).first()
    total_received = as_decimal(payment_row.total_received)
    today_received = as_decimal(payment_row.today_received)

    all_adj = await query_adjustment_summary_totals(
        db,
        tenant_id,
        patient_assigned_doctor_id=doctor_patient_scope_id,
    )
    today_adj = await query_adjustment_summary_totals(
        db,
        tenant_id,
        start=utc_start,
        end=utc_end,
        end_exclusive=True,
        patient_assigned_doctor_id=doctor_patient_scope_id,
    )
    all_cash_adj = await query_adjustment_summary_totals(
        db,
        tenant_id,
        patient_assigned_doctor_id=doctor_patient_scope_id,
        include_archived_patients=True,
    )
    today_cash_adj = await query_adjustment_summary_totals(
        db,
        tenant_id,
        start=utc_start,
        end=utc_end,
        end_exclusive=True,
        patient_assigned_doctor_id=doctor_patient_scope_id,
        include_archived_patients=True,
    )
    total_discount += all_adj["general_discounts"]
    total_revenue = total_cost - total_discount
    today_revenue -= today_adj["general_discounts"]
    total_received += all_cash_adj["external_cash_delta"]
    today_received += today_cash_adj["external_cash_delta"]

    if doctor_patient_scope_id is None:
        lab_stmt = select(
            func.sum(models.LabPayment.amount).label("total_lab"),
            func.sum(
                case(
                    (
                        and_(
                            models.LabPayment.date >= utc_start,
                            models.LabPayment.date < utc_end,
                        ),
                        models.LabPayment.amount,
                    ),
                    else_=0,
                )
            ).label("today_lab"),
        ).where(
            models.LabPayment.tenant_id == tenant_id,
        )
    else:
        lab_stmt = (
            select(
                func.sum(models.LabOrder.cost).label("total_lab"),
                func.sum(
                    case(
                        (
                            and_(
                                models.LabOrder.order_date >= utc_start,
                                models.LabOrder.order_date < utc_end,
                            ),
                            models.LabOrder.cost,
                        ),
                        else_=0,
                    )
                ).label("today_lab"),
            )
            .join(models.Patient, models.LabOrder.patient_id == models.Patient.id)
            .where(
                models.LabOrder.tenant_id == tenant_id,
                models.Patient.tenant_id == tenant_id,
                models.Patient.is_deleted == False,  # noqa: E712
                (models.LabOrder.status.is_(None)) | (models.LabOrder.status != "cancelled"),
            )
        )
        lab_stmt = _patient_scope(lab_stmt, doctor_patient_scope_id)
    lab_row = (await db.execute(lab_stmt)).first()
    total_lab_costs = as_decimal(lab_row.total_lab)
    today_lab_costs = as_decimal(lab_row.today_lab)

    if is_doctor:
        total_expenses = Decimal("0.00")
        today_expenses = Decimal("0.00")
    else:
        expense_stmt = select(
            func.sum(models.Expense.cost).label("total_expenses"),
            func.sum(
                case(
                    (models.Expense.date == business_date, models.Expense.cost),
                    else_=0,
                )
            ).label("today_expenses"),
        ).where(models.Expense.tenant_id == tenant_id)
        expense_row = (await db.execute(expense_stmt)).first()
        total_expenses = as_decimal(expense_row.total_expenses)
        today_expenses = as_decimal(expense_row.today_expenses)

    debtors = await get_today_debtors(
        db,
        tenant_id,
        timezone_name=timezone_name,
        business_date=business_date,
        doctor_patient_scope_id=doctor_patient_scope_id,
    )
    today_outstanding = sum(
        (as_decimal(row["amount"]) for row in debtors),
        Decimal("0.00"),
    )
    position = await get_patient_position_totals(
        db,
        tenant_id,
        doctor_patient_scope_id=doctor_patient_scope_id,
    )
    net_profit = total_received - total_expenses - total_lab_costs
    return {
        "total_revenue": float(quantize_money(total_revenue)),
        "total_received": float(quantize_money(total_received)),
        "outstanding": position["gross_receivables"],
        "gross_receivables": position["gross_receivables"],
        "patient_credit_liabilities": position["patient_credit_liabilities"],
        "net_position": position["net_position"],
        "total_expenses": float(quantize_money(total_expenses + total_lab_costs)),
        "net_profit": float(quantize_money(net_profit)),
        "monthly_revenue": 0.0,
        "today_revenue": float(quantize_money(today_revenue)),
        "today_received": float(quantize_money(today_received)),
        "today_outstanding": float(quantize_money(today_outstanding)),
        "today_expenses": float(quantize_money(today_expenses + today_lab_costs)),
    }


async def get_dashboard_stats(
    db: AsyncSession,
    tenant_id: int,
    *,
    timezone_name: str,
    business_date: date,
    doctor_patient_scope_id: int | None = None,
    appointment_doctor_id: int | None = None,
    is_doctor: bool = False,
) -> dict:
    """Return dashboard metrics for one explicit tenant business date."""
    utc_start, utc_end = tenant_day_utc_bounds_naive(
        timezone_name,
        local_date=business_date,
    )
    local_start, local_end = tenant_day_local_naive_bounds(
        timezone_name,
        local_date=business_date,
    )

    financial = await get_financial_stats(
        db,
        tenant_id,
        timezone_name=timezone_name,
        business_date=business_date,
        doctor_patient_scope_id=doctor_patient_scope_id,
        is_doctor=is_doctor,
    )

    patient_stmt = select(func.count(models.Patient.id)).where(
        models.Patient.tenant_id == tenant_id,
        models.Patient.is_deleted == False,  # noqa: E712
    )
    patient_stmt = _patient_scope(patient_stmt, doctor_patient_scope_id)
    total_patients = int((await db.execute(patient_stmt)).scalar() or 0)

    new_patient_stmt = select(func.count(models.Patient.id)).where(
        models.Patient.tenant_id == tenant_id,
        models.Patient.is_deleted == False,  # noqa: E712
        models.Patient.created_at >= utc_start,
        models.Patient.created_at < utc_end,
    )
    new_patient_stmt = _patient_scope(new_patient_stmt, doctor_patient_scope_id)
    new_patients_today = int((await db.execute(new_patient_stmt)).scalar() or 0)

    appointment_stmt = (
        select(func.count(models.Appointment.id))
        .join(models.Patient, models.Appointment.patient_id == models.Patient.id)
        .where(
            models.Appointment.tenant_id == tenant_id,
            models.Patient.tenant_id == tenant_id,
            models.Patient.is_deleted == False,  # noqa: E712
            models.Appointment.is_deleted == False,  # noqa: E712
            models.Appointment.status != "Cancelled",
            models.Appointment.date_time >= local_start,
            models.Appointment.date_time < local_end,
        )
    )
    if appointment_doctor_id is not None:
        appointment_stmt = appointment_stmt.where(
            models.Appointment.doctor_id == appointment_doctor_id
        )
    total_appointments_today = int(
        (await db.execute(appointment_stmt)).scalar() or 0
    )

    chart_dates = [business_date - timedelta(days=offset) for offset in range(6, -1, -1)]
    chart_columns = []
    refund_columns = []
    for index, chart_date in enumerate(chart_dates):
        day_start, day_end = tenant_day_utc_bounds_naive(
            timezone_name,
            local_date=chart_date,
        )
        chart_columns.append(
            func.sum(
                case(
                    (
                        and_(
                            models.Payment.date >= day_start,
                            models.Payment.date < day_end,
                        ),
                        models.Payment.amount,
                    ),
                    else_=0,
                )
            ).label(f"day_{index}")
        )
        refund_columns.append(
            func.sum(
                case(
                    (
                        and_(
                            models.PatientAccountAdjustment.date >= day_start,
                            models.PatientAccountAdjustment.date < day_end,
                        ),
                        models.PatientAccountAdjustment.amount,
                    ),
                    else_=0,
                )
            ).label(f"day_{index}")
        )

    chart_stmt = (
        select(*chart_columns)
        .select_from(models.Payment)
        .join(models.Patient, models.Payment.patient_id == models.Patient.id)
        .where(
            models.Patient.tenant_id == tenant_id,
            models.Payment.is_voided.is_(False),
        )
    )
    chart_stmt = _patient_scope(chart_stmt, doctor_patient_scope_id)
    chart_row = (await db.execute(chart_stmt)).first()

    refund_stmt = (
        select(*refund_columns)
        .select_from(models.PatientAccountAdjustment)
        .join(
            models.Patient,
            models.PatientAccountAdjustment.patient_id == models.Patient.id,
        )
        .where(
            models.Patient.tenant_id == tenant_id,
            models.PatientAccountAdjustment.tenant_id == tenant_id,
            active_adjustment_filter(),
            models.PatientAccountAdjustment.adjustment_type == "refund",
        )
    )
    refund_stmt = _patient_scope(refund_stmt, doctor_patient_scope_id)
    refund_row = (await db.execute(refund_stmt)).first()

    chart_data = [
        {
            "name": chart_date.isoformat(),
            "revenue": float(
                quantize_money(
                    as_decimal(getattr(chart_row, f"day_{index}", 0))
                    - as_decimal(getattr(refund_row, f"day_{index}", 0))
                )
            ),
        }
        for index, chart_date in enumerate(chart_dates)
    ]

    return {
        **financial,
        "total_patients": total_patients,
        "new_patients_today": new_patients_today,
        "total_appointments_today": total_appointments_today,
        "revenue_chart": chart_data,
        "business_date": business_date.isoformat(),
        "tenant_timezone": timezone_name,
    }
