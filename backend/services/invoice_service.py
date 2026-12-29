"""Invoice service — assembles the authoritative printable invoice document.

The invoice is computed server-side from tenant-scoped data so printed
documents can never diverge from the patient's account, and clinic identity
always matches the requesting tenant. Clients render this DTO verbatim and
must not recompute financial figures.
"""

from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models
from ..core.money import as_decimal, quantize_money
from .patient_account_adjustment_service import PatientAccountAdjustmentService

# Platform currency for printed documents (Egyptian Pound).
INVOICE_CURRENCY = "EGP"


def build_invoice_number(
    tenant_id: int,
    patient_id: int,
    clinic_file_number: int | None = None,
) -> str:
    """Deterministic invoice number — identical on every reprint.

    The tenant is already implied by the authenticated request, so the number
    never exposes the internal ``tenant_id``. ``patient_id`` remains the
    backward-compatible fallback when no clinic file number is available.
    """
    del tenant_id  # kept in the signature for backward compatibility
    return f"INV-{clinic_file_number if clinic_file_number is not None else patient_id}"


class InvoiceService:
    """Strictly initialized with (db, tenant_id) per project standards."""

    def __init__(self, db: AsyncSession, tenant_id: int):
        self.db = db
        self.tenant_id = tenant_id

    async def get_patient_invoice(self, patient_id: int) -> dict | None:
        """Build the printable invoice DTO for one patient of this tenant."""
        patient_result = await self.db.execute(
            select(models.Patient).where(
                models.Patient.id == patient_id,
                models.Patient.tenant_id == self.tenant_id,
            )
        )
        patient = patient_result.scalars().first()
        if not patient:
            return None

        tenant = await self.db.get(models.Tenant, self.tenant_id)

        treatments_result = await self.db.execute(
            select(models.Treatment)
            .where(
                models.Treatment.patient_id == patient_id,
                models.Treatment.tenant_id == self.tenant_id,
                models.Treatment.is_deleted.is_(False),
            )
            .order_by(models.Treatment.date.asc(), models.Treatment.id.asc())
        )
        treatments = treatments_result.scalars().all()

        payments_result = await self.db.execute(
            select(models.Payment)
            .where(
                models.Payment.patient_id == patient_id,
                models.Payment.tenant_id == self.tenant_id,
                models.Payment.is_voided.is_(False),
            )
            .order_by(models.Payment.date.asc(), models.Payment.id.asc())
        )
        payments = payments_result.scalars().all()

        line_items: list[dict] = []
        gross_total = Decimal("0")
        net_total = Decimal("0")
        discount_total = Decimal("0")
        latest_activity: datetime | None = None

        for treatment in treatments:
            cost = quantize_money(as_decimal(treatment.cost))
            discount = quantize_money(as_decimal(treatment.discount))
            net = cost - discount
            gross_total += cost
            discount_total += discount
            net_total += net
            line_items.append(
                {
                    "id": treatment.id,
                    "date": treatment.date,
                    "procedure": treatment.procedure,
                    "diagnosis": treatment.diagnosis,
                    "tooth_number": treatment.tooth_number,
                    "tooth_numbers": treatment.tooth_numbers,
                    "status": treatment.status,
                    "cost": cost,
                    "discount": discount,
                    "net_amount": net,
                }
            )
            if treatment.date and (
                latest_activity is None or treatment.date > latest_activity
            ):
                latest_activity = treatment.date

        payment_items: list[dict] = []
        paid_total = Decimal("0")
        for payment in payments:
            amount = quantize_money(as_decimal(payment.amount))
            paid_total += amount
            payment_items.append(
                {
                    "id": payment.id,
                    "date": payment.date,
                    "amount": amount,
                    "notes": payment.notes,
                }
            )
            if payment.date and (
                latest_activity is None or payment.date > latest_activity
            ):
                latest_activity = payment.date

        adj_rows = await PatientAccountAdjustmentService(
            self.db, self.tenant_id
        ).list_patient_adjustments(patient_id, include_voided=False)
        adjustment_items = sorted(
            adj_rows,
            key=lambda item: (item["date"], item["id"]),
        )
        general_discount_total = Decimal("0.00")
        refund_total = Decimal("0.00")
        transfer_net = Decimal("0.00")
        for adj in adjustment_items:
            amount = quantize_money(as_decimal(adj["amount"]))
            adj_type = adj["adjustment_type"]
            if adj_type == "general_discount":
                general_discount_total += amount
            elif adj_type == "refund":
                refund_total += amount
            elif adj_type == "transfer_in":
                transfer_net += amount
            elif adj_type == "transfer_out":
                transfer_net -= amount
            adj_date = adj.get("date")
            if adj_date and (
                latest_activity is None or adj_date > latest_activity
            ):
                latest_activity = adj_date

        discount_total = quantize_money(discount_total + general_discount_total)
        net_total = quantize_money(gross_total - discount_total)
        paid_total = quantize_money(paid_total + transfer_net - refund_total)
        remaining_total = quantize_money(net_total - paid_total)

        return {
            "invoice_number": build_invoice_number(
                self.tenant_id, patient_id, patient.clinic_file_number
            ),
            "currency": INVOICE_CURRENCY,
            "clinic_name": (tenant.name if tenant else "") or "",
            "clinic_tagline": getattr(tenant, "doctor_name", None),
            "clinic_address": getattr(tenant, "clinic_address", None),
            "clinic_phone": getattr(tenant, "clinic_phone", None)
            or getattr(tenant, "contact_phone", None),
            "patient_id": patient.id,
            "patient_name": patient.name,
            "clinic_file_number": patient.clinic_file_number,
            "patient_phone": getattr(patient, "phone", None),
            # Immutable as-of stamp derived from data, not from wall clock,
            # so reprints carry the same date.
            "data_as_of": latest_activity,
            "line_items": line_items,
            "payments": payment_items,
            "adjustments": adjustment_items,
            "totals": {
                "gross_total": quantize_money(gross_total),
                "discount_total": discount_total,
                "net_total": net_total,
                "paid_total": paid_total,
                "remaining_total": remaining_total,
                "general_discount_total": quantize_money(general_discount_total),
                "refund_total": quantize_money(refund_total),
                "transfer_net": quantize_money(transfer_net),
            },
        }
