"""Exact Decimal patient account position calculations (partition-before-summing).

Matches the authoritative ``FinanceSummaryService._patient_balance_total``
semantics so Dashboard API and legacy CRUD stats agree with
``/api/v1/accounting/comprehensive-stats`` without netting patient credits
against other patients' receivables or introducing binary float drift.
"""

from __future__ import annotations

from collections.abc import Iterable
from decimal import Decimal

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend import models
from backend.core.money import as_decimal, quantize_money
from backend.services.patient_account_adjustment_service import (
    active_adjustment_filter,
    cash_delta_amount_expr,
    general_discount_amount_expr,
)

ZERO_MONEY = Decimal("0.00")


def partition_patient_balances(balances: Iterable[Decimal]) -> dict[str, Decimal]:
    """Partition per-patient signed balances BEFORE summing in exact Decimal.

    Positive balances (patient owes clinic) accumulate into ``gross_receivables``.
    Negative balances (clinic owes patient credit) accumulate as positive
    magnitudes into ``patient_credit_liabilities``.
    ``net_position`` is signed: ``gross_receivables - patient_credit_liabilities``.
    """
    gross_receivables = ZERO_MONEY
    patient_credit_liabilities = ZERO_MONEY
    for raw_balance in balances:
        balance = quantize_money(as_decimal(raw_balance))
        if balance > ZERO_MONEY:
            gross_receivables += balance
        elif balance < ZERO_MONEY:
            patient_credit_liabilities += -balance
    gross_receivables = quantize_money(gross_receivables)
    patient_credit_liabilities = quantize_money(patient_credit_liabilities)
    return {
        "gross_receivables": gross_receivables,
        "patient_credit_liabilities": patient_credit_liabilities,
        "net_position": quantize_money(gross_receivables - patient_credit_liabilities),
    }


async def get_patient_position_totals(
    db: AsyncSession,
    tenant_id: int,
    *,
    doctor_patient_scope_id: int | None = None,
    doctor_id: int | None = None,
) -> dict[str, Decimal]:
    """Compute exact Decimal all-time active patient position totals in one query.

    Historical event rows may have NULL event-level ``tenant_id``; tenant
    ownership follows the tenant-owned ``Patient`` relationship, matching
    ``FinanceSummaryService`` and ``crud/reporting.py``.
    """
    treatments_stmt = (
        select(
            models.Treatment.patient_id.label("patient_id"),
            func.sum(
                func.coalesce(models.Treatment.cost, 0)
                - func.coalesce(models.Treatment.discount, 0)
            ).label("invoiced"),
        )
        .join(models.Patient, models.Treatment.patient_id == models.Patient.id)
        .where(
            models.Patient.tenant_id == tenant_id,
            models.Patient.is_deleted.is_(False),
            models.Treatment.is_deleted.is_(False),
        )
    )
    if doctor_patient_scope_id is not None:
        treatments_stmt = treatments_stmt.where(
            models.Patient.assigned_doctor_id == doctor_patient_scope_id
        )
    if doctor_id is not None:
        treatments_stmt = treatments_stmt.where(models.Treatment.doctor_id == doctor_id)
    treatments = treatments_stmt.group_by(models.Treatment.patient_id).subquery()

    payments_stmt = (
        select(
            models.Payment.patient_id.label("patient_id"),
            func.sum(func.coalesce(models.Payment.amount, 0)).label("paid"),
        )
        .join(models.Patient, models.Payment.patient_id == models.Patient.id)
        .where(
            models.Patient.tenant_id == tenant_id,
            models.Patient.is_deleted.is_(False),
            models.Payment.is_voided.is_(False),
        )
    )
    if doctor_patient_scope_id is not None:
        payments_stmt = payments_stmt.where(
            models.Patient.assigned_doctor_id == doctor_patient_scope_id
        )
    if doctor_id is not None:
        payments_stmt = payments_stmt.where(models.Payment.doctor_id == doctor_id)
    payments = payments_stmt.group_by(models.Payment.patient_id).subquery()

    adjustments_stmt = (
        select(
            models.PatientAccountAdjustment.patient_id.label("patient_id"),
            func.sum(general_discount_amount_expr()).label("general_discounts"),
            func.sum(cash_delta_amount_expr()).label("cash_delta"),
        )
        .join(
            models.Patient,
            models.PatientAccountAdjustment.patient_id == models.Patient.id,
        )
        .where(
            models.Patient.tenant_id == tenant_id,
            models.Patient.is_deleted.is_(False),
            models.PatientAccountAdjustment.tenant_id == tenant_id,
            active_adjustment_filter(),
        )
    )
    if doctor_patient_scope_id is not None:
        adjustments_stmt = adjustments_stmt.where(
            models.Patient.assigned_doctor_id == doctor_patient_scope_id
        )
    if doctor_id is not None:
        adjustments_stmt = adjustments_stmt.where(
            models.PatientAccountAdjustment.doctor_id == doctor_id
        )
    adjustments = adjustments_stmt.group_by(
        models.PatientAccountAdjustment.patient_id
    ).subquery()

    invoiced = func.coalesce(treatments.c.invoiced, 0) - func.coalesce(
        adjustments.c.general_discounts, 0
    )
    paid = func.coalesce(payments.c.paid, 0) + func.coalesce(
        adjustments.c.cash_delta, 0
    )
    balance = invoiced - paid

    stmt = (
        select(
            func.coalesce(
                func.sum(case((balance > 0, balance), else_=0)),
                0,
            ).label("gross_receivables"),
            func.coalesce(
                func.sum(case((balance < 0, -balance), else_=0)),
                0,
            ).label("patient_credit_liabilities"),
        )
        .select_from(models.Patient)
        .outerjoin(treatments, treatments.c.patient_id == models.Patient.id)
        .outerjoin(payments, payments.c.patient_id == models.Patient.id)
        .outerjoin(adjustments, adjustments.c.patient_id == models.Patient.id)
        .where(
            models.Patient.tenant_id == tenant_id,
            models.Patient.is_deleted.is_(False),
        )
    )
    if doctor_patient_scope_id is not None:
        stmt = stmt.where(
            models.Patient.assigned_doctor_id == doctor_patient_scope_id
        )

    row = (await db.execute(stmt)).one()
    gross_receivables = quantize_money(as_decimal(row.gross_receivables))
    patient_credit_liabilities = quantize_money(
        as_decimal(row.patient_credit_liabilities)
    )
    return {
        "gross_receivables": gross_receivables,
        "patient_credit_liabilities": patient_credit_liabilities,
        "net_position": quantize_money(gross_receivables - patient_credit_liabilities),
    }
