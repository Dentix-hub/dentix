"""Containment guards blocking destructive deletion of financial history (PR-03 / T-007)."""

from __future__ import annotations

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend import models


class PaymentDeletionBlockedError(ValueError):
    """Raised whenever direct hard deletion of a payment receipt is attempted."""

    code = "payment_delete_disabled_use_void"

    def __init__(
        self,
        message: str = "Direct payment deletion is disabled; use dated void/reversal instead.",
    ) -> None:
        super().__init__(message)
        self.message = message


class SalaryPaymentDeletionBlockedError(ValueError):
    """Raised whenever direct hard deletion of a salary payment is attempted."""

    code = "salary_payment_delete_disabled_use_reverse"

    def __init__(
        self,
        message: str = (
            "Direct salary payment deletion is disabled; "
            "use POST /api/v1/accounting/salaries/{payment_id}/reverse instead."
        ),
    ) -> None:
        super().__init__(message)
        self.message = message


class LinkedPatientDeletionBlockedError(ValueError):
    """Raised when permanent deletion is attempted on a patient with financial history."""

    code = "patient_has_linked_financial_history"

    def __init__(
        self,
        message: str = "Patient has linked financial history and cannot be permanently deleted.",
    ) -> None:
        super().__init__(message)
        self.message = message


async def patient_has_financial_history(
    db: AsyncSession,
    patient_id: int,
    tenant_id: int,
) -> bool:
    """Return True if any financial row references ``patient_id`` within ``tenant_id``.

    Includes soft-deleted and voided rows so historical financial auditability is
    always preserved.
    """
    checks = (
        select(models.Payment.id).where(
            models.Payment.tenant_id == tenant_id,
            models.Payment.patient_id == patient_id,
        ),
        select(models.PatientAccountAdjustment.id).where(
            models.PatientAccountAdjustment.tenant_id == tenant_id,
            or_(
                models.PatientAccountAdjustment.patient_id == patient_id,
                models.PatientAccountAdjustment.counterparty_patient_id == patient_id,
            ),
        ),
        select(models.InstallmentPlan.id).where(
            models.InstallmentPlan.tenant_id == tenant_id,
            models.InstallmentPlan.patient_id == patient_id,
        ),
        select(models.Treatment.id).where(
            models.Treatment.tenant_id == tenant_id,
            models.Treatment.patient_id == patient_id,
        ),
        select(models.ClinicalCharge.id).where(
            models.ClinicalCharge.tenant_id == tenant_id,
            models.ClinicalCharge.patient_id == patient_id,
        ),
        select(models.LabOrder.id).where(
            models.LabOrder.tenant_id == tenant_id,
            models.LabOrder.patient_id == patient_id,
        ),
    )
    for stmt in checks:
        if (await db.execute(stmt.limit(1))).first() is not None:
            return True
    return False
