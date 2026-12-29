"""Service & shared ledger query helpers for Patient Account Adjustments.

Supports three manager/admin-only patient financial operations:
- ``general_discount``: patient-level discount reducing net invoiced receivable.
- ``refund``: cash returned to a patient (capped by net actually paid balance).
- ``transfer_out`` / ``transfer_in``: atomic patient-to-patient credit transfer
  preserving clinic-wide cash invariance (net clinic cash delta == 0) while
  strictly capping transfers to the source patient's actually-paid balance and
  updating provider/doctor commission attribution via optional doctor selection.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional
import uuid

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend import models, schemas
from backend.core.money import as_decimal, quantize_money
from backend.core.permissions import DOCTOR_ROLES
from backend.services.cache_service import invalidate_dashboard_cache
from backend.utils.audit_logger import log_admin_action
from backend.utils.tenant_time import utc_now_naive


# ============================================
# Shared SQLAlchemy Ledger Expressions (Single Source of Truth)
# ============================================

def active_adjustment_filter():
    """Return SQL predicate excluding voided adjustment rows."""
    return models.PatientAccountAdjustment.is_voided.is_(False)


def general_discount_amount_expr():
    """Return signed amount contributing to patient/period discounts."""
    return case(
        (
            models.PatientAccountAdjustment.adjustment_type == "general_discount",
            models.PatientAccountAdjustment.amount,
        ),
        else_=0,
    )


def cash_delta_amount_expr():
    """Return signed cash contribution (+transfer_in, -refund, -transfer_out, 0 discount)."""
    return case(
        (
            models.PatientAccountAdjustment.adjustment_type == "transfer_in",
            models.PatientAccountAdjustment.amount,
        ),
        (
            models.PatientAccountAdjustment.adjustment_type.in_(("refund", "transfer_out")),
            -models.PatientAccountAdjustment.amount,
        ),
        else_=0,
    )


def refund_amount_expr():
    """Return amount contributing to refunds."""
    return case(
        (
            models.PatientAccountAdjustment.adjustment_type == "refund",
            models.PatientAccountAdjustment.amount,
        ),
        else_=0,
    )


def adjustment_cash_sign(adjustment_type: str) -> Decimal:
    """Python-side cash sign multiplier for doctor revenue attribution and reporting."""
    if adjustment_type == "transfer_in":
        return Decimal("1")
    if adjustment_type in ("refund", "transfer_out"):
        return Decimal("-1")
    return Decimal("0")


async def query_patient_adjustment_totals_map(
    db: AsyncSession,
    tenant_id: int,
    *,
    patient_id: Optional[int] = None,
    start: Optional[datetime] = None,
    end: Optional[datetime] = None,
    end_exclusive: bool = False,
) -> Dict[int, Dict[str, Decimal]]:
    """Aggregate active adjustment totals per patient_id with Decimal precision."""
    stmt = (
        select(
            models.PatientAccountAdjustment.patient_id,
            func.coalesce(func.sum(general_discount_amount_expr()), 0).label("general_discounts"),
            func.coalesce(func.sum(cash_delta_amount_expr()), 0).label("cash_delta"),
            func.coalesce(func.sum(refund_amount_expr()), 0).label("refunds"),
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
    if patient_id is not None:
        stmt = stmt.where(models.PatientAccountAdjustment.patient_id == patient_id)
    if start is not None:
        stmt = stmt.where(models.PatientAccountAdjustment.date >= start)
    if end is not None:
        if end_exclusive:
            stmt = stmt.where(models.PatientAccountAdjustment.date < end)
        else:
            stmt = stmt.where(models.PatientAccountAdjustment.date <= end)
    stmt = stmt.group_by(models.PatientAccountAdjustment.patient_id)

    rows = (await db.execute(stmt)).all()
    return {
        int(row.patient_id): {
            "general_discounts": quantize_money(as_decimal(row.general_discounts)),
            "cash_delta": quantize_money(as_decimal(row.cash_delta)),
            "refunds": quantize_money(as_decimal(row.refunds)),
        }
        for row in rows
    }


async def query_adjustment_summary_totals(
    db: AsyncSession,
    tenant_id: int,
    *,
    patient_id: Optional[int] = None,
    start: Optional[datetime] = None,
    end: Optional[datetime] = None,
    end_exclusive: bool = False,
    doctor_id: Optional[int] = None,
    patient_assigned_doctor_id: Optional[int] = None,
    include_archived_patients: bool = False,
) -> Dict[str, Decimal]:
    """Return aggregated active adjustment totals across a scope or period."""
    transfers_out_expr = case(
        (
            models.PatientAccountAdjustment.adjustment_type == "transfer_out",
            models.PatientAccountAdjustment.amount,
        ),
        else_=0,
    )
    transfers_in_expr = case(
        (
            models.PatientAccountAdjustment.adjustment_type == "transfer_in",
            models.PatientAccountAdjustment.amount,
        ),
        else_=0,
    )
    where_clauses = [
        models.Patient.tenant_id == tenant_id,
        models.PatientAccountAdjustment.tenant_id == tenant_id,
        active_adjustment_filter(),
    ]
    if not include_archived_patients:
        where_clauses.append(models.Patient.is_deleted.is_(False))
    stmt = (
        select(
            func.coalesce(func.sum(general_discount_amount_expr()), 0).label("general_discounts"),
            func.coalesce(func.sum(cash_delta_amount_expr()), 0).label("cash_delta"),
            func.coalesce(func.sum(refund_amount_expr()), 0).label("refunds"),
            func.coalesce(func.sum(transfers_out_expr), 0).label("transfers_out"),
            func.coalesce(func.sum(transfers_in_expr), 0).label("transfers_in"),
        )
        .join(
            models.Patient,
            models.PatientAccountAdjustment.patient_id == models.Patient.id,
        )
        .where(*where_clauses)
    )
    if patient_id is not None:
        stmt = stmt.where(models.PatientAccountAdjustment.patient_id == patient_id)
    if doctor_id is not None:
        stmt = stmt.where(models.PatientAccountAdjustment.doctor_id == doctor_id)
    if patient_assigned_doctor_id is not None:
        stmt = stmt.where(models.Patient.assigned_doctor_id == patient_assigned_doctor_id)
    if start is not None:
        stmt = stmt.where(models.PatientAccountAdjustment.date >= start)
    if end is not None:
        if end_exclusive:
            stmt = stmt.where(models.PatientAccountAdjustment.date < end)
        else:
            stmt = stmt.where(models.PatientAccountAdjustment.date <= end)

    row = (await db.execute(stmt)).one()
    refunds = quantize_money(as_decimal(row.refunds))
    return {
        "general_discounts": quantize_money(as_decimal(row.general_discounts)),
        "cash_delta": quantize_money(as_decimal(row.cash_delta)),
        "external_cash_delta": quantize_money(-refunds),
        "refunds": refunds,
        "transfers_out": quantize_money(as_decimal(row.transfers_out)),
        "transfers_in": quantize_money(as_decimal(row.transfers_in)),
    }


async def query_doctor_general_discounts(
    db: AsyncSession,
    tenant_id: int,
    start: datetime,
    end: datetime,
    doctor_ids: List[int],
    *,
    patient_id: Optional[int] = None,
) -> Dict[int, Decimal]:
    """Return period active general_discount totals per doctor_id."""
    stmt = (
        select(
            models.PatientAccountAdjustment.doctor_id,
            func.coalesce(func.sum(models.PatientAccountAdjustment.amount), 0),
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
            models.PatientAccountAdjustment.adjustment_type == "general_discount",
            models.PatientAccountAdjustment.doctor_id.isnot(None),
            models.PatientAccountAdjustment.date >= start,
            models.PatientAccountAdjustment.date <= end,
        )
    )
    if doctor_ids:
        stmt = stmt.where(models.PatientAccountAdjustment.doctor_id.in_(doctor_ids))
    if patient_id is not None:
        stmt = stmt.where(models.PatientAccountAdjustment.patient_id == patient_id)
    rows = (await db.execute(stmt.group_by(models.PatientAccountAdjustment.doctor_id))).all()
    return {
        int(doc_id): quantize_money(as_decimal(total))
        for doc_id, total in rows
        if doc_id is not None
    }


async def apply_doctor_cash_adjustments(
    db: AsyncSession,
    tenant_id: int,
    start: datetime,
    end: datetime,
    user_ids: List[int],
    direct: Dict[int, float],
    unassigned: Dict[int, float],
    *,
    patient_id: Optional[int] = None,
) -> None:
    """Apply period refunds and credit transfers to doctor direct/unassigned cash buckets."""
    stmt = (
        select(
            models.PatientAccountAdjustment.doctor_id,
            models.PatientAccountAdjustment.patient_id,
            models.PatientAccountAdjustment.adjustment_type,
            models.PatientAccountAdjustment.amount,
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
            models.PatientAccountAdjustment.adjustment_type.in_(
                ("refund", "transfer_out", "transfer_in")
            ),
            models.PatientAccountAdjustment.date >= start,
            models.PatientAccountAdjustment.date <= end,
        )
    )
    if patient_id is not None:
        stmt = stmt.where(models.PatientAccountAdjustment.patient_id == patient_id)

    user_id_set = set(user_ids)
    rows = (await db.execute(stmt)).all()
    for doc_id, pat_id, adj_type, amount in rows:
        signed_value = float(quantize_money(as_decimal(amount)) * adjustment_cash_sign(adj_type))
        if doc_id in user_id_set:
            direct[doc_id] += signed_value
        else:
            unassigned[pat_id] += signed_value


def patient_has_period_adjustment_expr(
    tenant_id: int,
    start: datetime,
    end: datetime,
):
    """Return SQL predicate for patients having an active adjustment in [start, end]."""
    return models.Patient.id.in_(
        select(models.PatientAccountAdjustment.patient_id).where(
            models.PatientAccountAdjustment.tenant_id == tenant_id,
            active_adjustment_filter(),
            models.PatientAccountAdjustment.date >= start,
            models.PatientAccountAdjustment.date <= end,
        )
    )


# ============================================
# Patient Account Adjustment Write & Ledger Service
# ============================================

class PatientAccountAdjustmentService:
    """Enforces tenant isolation, balance caps, atomic transfers, and commission attribution."""

    def __init__(self, db: AsyncSession, tenant_id: int) -> None:
        self.db = db
        self.tenant_id = tenant_id

    async def _ensure_commercial_writes(self) -> None:
        from backend.services.billing_service import BillingService

        await BillingService(self.db, self.tenant_id).ensure_commercial_writes_enabled()

    @staticmethod
    def _normalize_date(value: Optional[datetime]) -> datetime:
        if value is None:
            return utc_now_naive()
        if value.tzinfo is not None:
            return value.astimezone(timezone.utc).replace(tzinfo=None)
        return value

    def _is_postgres(self) -> bool:
        try:
            bind = self.db.get_bind()
            return bool(bind and bind.dialect.name == "postgresql")
        except Exception:
            return False

    async def _get_or_lock_patients(
        self,
        patient_ids: List[int],
        *,
        for_update: bool = False,
    ) -> Dict[int, models.Patient]:
        ordered_ids = sorted(set(int(pid) for pid in patient_ids))
        stmt = select(models.Patient).where(
            models.Patient.tenant_id == self.tenant_id,
            models.Patient.is_deleted.is_(False),
            models.Patient.id.in_(ordered_ids),
        )
        if for_update:
            stmt = stmt.execution_options(populate_existing=True)
            if self._is_postgres():
                stmt = stmt.order_by(models.Patient.id.asc()).with_for_update()

        rows = (await self.db.execute(stmt)).scalars().all()
        found = {int(p.id): p for p in rows}
        for pid in ordered_ids:
            if pid not in found:
                raise LookupError("Patient not found")
        return found

    async def _validate_doctor_id(self, doctor_id: Optional[int]) -> Optional[int]:
        if doctor_id is None:
            return None
        stmt = select(models.User.id).where(
            models.User.id == doctor_id,
            models.User.tenant_id == self.tenant_id,
            models.User.role.in_(DOCTOR_ROLES),
        )
        resolved = (await self.db.execute(stmt)).scalar_one_or_none()
        if resolved is None:
            raise ValueError("Doctor not found")
        return int(resolved)

    async def _suggest_doctor_id(self, patient_id: int) -> Optional[int]:
        """Suggest provider from most recent same-tenant Payment, fallback to Treatment."""
        pay_doc_stmt = (
            select(models.Payment.doctor_id)
            .join(models.Patient, models.Payment.patient_id == models.Patient.id)
            .join(models.User, models.Payment.doctor_id == models.User.id)
            .where(
                models.Payment.patient_id == patient_id,
                models.Patient.tenant_id == self.tenant_id,
                models.Patient.is_deleted.is_(False),
                models.Payment.is_voided.is_(False),
                models.Payment.doctor_id.isnot(None),
                models.User.tenant_id == self.tenant_id,
                models.User.role.in_(DOCTOR_ROLES),
            )
            .order_by(models.Payment.date.desc(), models.Payment.id.desc())
            .limit(1)
        )
        doc_id = (await self.db.execute(pay_doc_stmt)).scalar_one_or_none()
        if doc_id is not None:
            return int(doc_id)

        tr_doc_stmt = (
            select(models.Treatment.doctor_id)
            .join(models.Patient, models.Treatment.patient_id == models.Patient.id)
            .join(models.User, models.Treatment.doctor_id == models.User.id)
            .where(
                models.Treatment.patient_id == patient_id,
                models.Patient.tenant_id == self.tenant_id,
                models.Patient.is_deleted.is_(False),
                models.Treatment.is_deleted.is_(False),
                models.Treatment.doctor_id.isnot(None),
                models.User.tenant_id == self.tenant_id,
                models.User.role.in_(DOCTOR_ROLES),
            )
            .order_by(models.Treatment.date.desc(), models.Treatment.id.desc())
            .limit(1)
        )
        tr_doc_id = (await self.db.execute(tr_doc_stmt)).scalar_one_or_none()
        return int(tr_doc_id) if tr_doc_id is not None else None

    async def _compute_patient_summary(self, patient_id: int) -> Dict[str, Any]:
        tr_stmt = (
            select(
                func.coalesce(func.sum(models.Treatment.cost), 0),
                func.coalesce(func.sum(models.Treatment.discount), 0),
            )
            .join(models.Patient, models.Treatment.patient_id == models.Patient.id)
            .where(
                models.Patient.id == patient_id,
                models.Patient.tenant_id == self.tenant_id,
                models.Patient.is_deleted.is_(False),
                models.Treatment.is_deleted.is_(False),
            )
        )
        gross_raw, treat_disc_raw = (await self.db.execute(tr_stmt)).one()

        pay_stmt = (
            select(func.coalesce(func.sum(models.Payment.amount), 0))
            .join(models.Patient, models.Payment.patient_id == models.Patient.id)
            .where(
                models.Patient.id == patient_id,
                models.Patient.tenant_id == self.tenant_id,
                models.Patient.is_deleted.is_(False),
                models.Payment.is_voided.is_(False),
            )
        )
        gross_paid_raw = (await self.db.execute(pay_stmt)).scalar()

        adj_stmt = select(
            models.PatientAccountAdjustment.adjustment_type,
            func.coalesce(func.sum(models.PatientAccountAdjustment.amount), 0),
        ).where(
            models.PatientAccountAdjustment.tenant_id == self.tenant_id,
            models.PatientAccountAdjustment.patient_id == patient_id,
            active_adjustment_filter(),
        ).group_by(models.PatientAccountAdjustment.adjustment_type)
        adj_rows = (await self.db.execute(adj_stmt)).all()
        by_type = {str(t): quantize_money(as_decimal(val)) for t, val in adj_rows}

        gross_treatments = quantize_money(as_decimal(gross_raw))
        treatment_discounts = quantize_money(as_decimal(treat_disc_raw))
        general_discounts = by_type.get("general_discount", Decimal("0.00"))
        total_discounts = quantize_money(treatment_discounts + general_discounts)
        net_invoiced = quantize_money(gross_treatments - total_discounts)

        gross_paid = quantize_money(as_decimal(gross_paid_raw))
        refunds = by_type.get("refund", Decimal("0.00"))
        transfers_out = by_type.get("transfer_out", Decimal("0.00"))
        transfers_in = by_type.get("transfer_in", Decimal("0.00"))
        net_paid = quantize_money(gross_paid - refunds - transfers_out + transfers_in)

        account_balance = quantize_money(net_invoiced - net_paid)
        outstanding_balance = account_balance if account_balance > 0 else Decimal("0.00")
        credit_balance = -account_balance if account_balance < 0 else Decimal("0.00")

        suggested_doctor_id = await self._suggest_doctor_id(patient_id)

        return {
            "patient_id": patient_id,
            "gross_treatments": gross_treatments,
            "treatment_discounts": treatment_discounts,
            "general_discounts": general_discounts,
            "total_discounts": total_discounts,
            "net_invoiced": net_invoiced,
            "gross_paid": gross_paid,
            "refunds": refunds,
            "transfers_out": transfers_out,
            "transfers_in": transfers_in,
            "net_paid": net_paid,
            "account_balance": account_balance,
            "outstanding_balance": outstanding_balance,
            "credit_balance": credit_balance,
            "suggested_doctor_id": suggested_doctor_id,
        }

    async def _serialize_rows(
        self,
        rows: List[models.PatientAccountAdjustment],
    ) -> List[Dict[str, Any]]:
        if not rows:
            return []
        cp_ids = {int(r.counterparty_patient_id) for r in rows if r.counterparty_patient_id}
        doc_ids = {int(r.doctor_id) for r in rows if r.doctor_id}

        cp_names: Dict[int, str] = {}
        if cp_ids:
            cp_res = (
                await self.db.execute(
                    select(models.Patient.id, models.Patient.name).where(
                        models.Patient.tenant_id == self.tenant_id,
                        models.Patient.id.in_(cp_ids),
                    )
                )
            ).all()
            cp_names = {int(pid): name for pid, name in cp_res}

        doc_names: Dict[int, str] = {}
        if doc_ids:
            doc_res = (
                await self.db.execute(
                    select(models.User.id, models.User.username).where(
                        models.User.tenant_id == self.tenant_id,
                        models.User.id.in_(doc_ids),
                    )
                )
            ).all()
            doc_names = {int(uid): uname for uid, uname in doc_res}

        return [
            {
                "id": row.id,
                "tenant_id": row.tenant_id,
                "patient_id": row.patient_id,
                "adjustment_type": row.adjustment_type,
                "amount": quantize_money(as_decimal(row.amount)),
                "doctor_id": row.doctor_id,
                "doctor_name": doc_names.get(row.doctor_id) if row.doctor_id else None,
                "counterparty_patient_id": row.counterparty_patient_id,
                "counterparty_patient_name": (
                    cp_names.get(row.counterparty_patient_id)
                    if row.counterparty_patient_id
                    else None
                ),
                "transfer_group_id": row.transfer_group_id,
                "date": row.date,
                "notes": row.notes,
                "created_by_user_id": row.created_by_user_id,
                "is_voided": bool(row.is_voided),
                "voided_at": row.voided_at,
                "void_reason": row.void_reason,
                "created_at": row.created_at,
            }
            for row in rows
        ]

    async def get_patient_account_summary(self, patient_id: int) -> Dict[str, Any]:
        await self._get_or_lock_patients([patient_id], for_update=False)
        return await self._compute_patient_summary(patient_id)

    async def list_patient_adjustments(
        self,
        patient_id: int,
        *,
        include_voided: bool = False,
        start: Optional[datetime] = None,
        end: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        await self._get_or_lock_patients([patient_id], for_update=False)
        stmt = select(models.PatientAccountAdjustment).where(
            models.PatientAccountAdjustment.tenant_id == self.tenant_id,
            models.PatientAccountAdjustment.patient_id == patient_id,
        )
        if not include_voided:
            stmt = stmt.where(active_adjustment_filter())
        if start is not None:
            stmt = stmt.where(models.PatientAccountAdjustment.date >= start)
        if end is not None:
            stmt = stmt.where(models.PatientAccountAdjustment.date <= end)
        stmt = stmt.order_by(
            models.PatientAccountAdjustment.date.desc(),
            models.PatientAccountAdjustment.id.desc(),
        )
        rows = list((await self.db.execute(stmt)).scalars().all())
        return await self._serialize_rows(rows)

    async def get_patient_adjustment_breakdown(
        self,
        patient_id: int,
        *,
        start: Optional[datetime] = None,
        end: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """Return serialized active adjustments plus float totals for patient reports."""
        adjustments = await self.list_patient_adjustments(
            patient_id,
            include_voided=False,
            start=start,
            end=end,
        )
        totals = await query_adjustment_summary_totals(
            self.db,
            self.tenant_id,
            patient_id=patient_id,
            start=start,
            end=end,
        )
        return {
            "adjustments": adjustments,
            "general_discounts": float(totals["general_discounts"]),
            "refunds": float(totals["refunds"]),
            "transfers_net": float(totals["transfers_in"] - totals["transfers_out"]),
            "cash_delta": float(totals["cash_delta"]),
        }

    async def get_patient_ledger(
        self,
        patient_id: int,
        *,
        include_voided: bool = False,
    ) -> Dict[str, Any]:
        summary = await self.get_patient_account_summary(patient_id)
        adjustments = await self.list_patient_adjustments(
            patient_id, include_voided=include_voided
        )
        return {"summary": summary, "adjustments": adjustments}

    async def create_general_discount(
        self,
        payload: schemas.PatientDiscountCreate,
        current_user: models.User,
        *,
        commit: bool = True,
        defer_post_commit_effects: bool = False,
    ) -> Dict[str, Any]:
        await self._ensure_commercial_writes()
        amount = quantize_money(as_decimal(payload.amount))
        if amount <= 0:
            raise ValueError("Discount amount must be greater than zero")

        await self._get_or_lock_patients([payload.patient_id], for_update=True)
        expected_file = getattr(payload, "expected_clinic_file_number", None)
        if expected_file is not None:
            from backend.services.patient_identity_service import verify_patient_identity

            await verify_patient_identity(
                self.db,
                self.tenant_id,
                payload.patient_id,
                expected_clinic_file_number=expected_file,
            )
        doctor_id = await self._validate_doctor_id(payload.doctor_id)
        summary = await self._compute_patient_summary(payload.patient_id)

        if amount > summary["net_invoiced"]:
            raise ValueError(
                "الخصم العام لا يمكن أن يتجاوز صافي إجمالي العلاجات المستحق على المريض"
            )

        entry = models.PatientAccountAdjustment(
            tenant_id=self.tenant_id,
            patient_id=payload.patient_id,
            adjustment_type="general_discount",
            amount=amount,
            doctor_id=doctor_id,
            date=self._normalize_date(payload.date),
            notes=payload.notes,
            created_by_user_id=getattr(current_user, "id", None),
        )
        self.db.add(entry)
        await self.db.flush()

        if isinstance(self.db, AsyncSession):
            from backend.services.commission_service import CommissionService

            comm_svc = CommissionService(self.db, self.tenant_id)
            await comm_svc.reconcile_patient_allocations_after_adjustment(
                payload.patient_id,
                event_date=entry.date.date() if isinstance(entry.date, datetime) else await comm_svc._clinic_today(),
                preferred_doctor_id=doctor_id,
                reason_mode="discount_remainder",
                commit=False,
            )

        log_admin_action(
            db=self.db,
            admin_user=current_user,
            action="create",
            entity_type="patient_account_adjustment",
            entity_id=entry.id,
            details=f"General discount of {amount} for patient {payload.patient_id}",
            new_value={
                "adjustment_type": "general_discount",
                "patient_id": payload.patient_id,
                "amount": str(amount),
                "doctor_id": doctor_id,
            },
            tenant_id=self.tenant_id,
        )
        if commit:
            await self.db.commit()
            await self.db.refresh(entry)
            if not defer_post_commit_effects:
                invalidate_dashboard_cache(self.tenant_id)
        else:
            await self.db.flush()
            await self.db.refresh(entry)
        return (await self._serialize_rows([entry]))[0]

    async def create_refund(
        self,
        payload: schemas.PatientRefundCreate,
        current_user: models.User,
        *,
        commit: bool = True,
        defer_post_commit_effects: bool = False,
    ) -> Dict[str, Any]:
        await self._ensure_commercial_writes()
        amount = quantize_money(as_decimal(payload.amount))
        if amount <= 0:
            raise ValueError("Refund amount must be greater than zero")

        await self._get_or_lock_patients([payload.patient_id], for_update=True)
        expected_file = getattr(payload, "expected_clinic_file_number", None)
        if expected_file is not None:
            from backend.services.patient_identity_service import verify_patient_identity

            await verify_patient_identity(
                self.db,
                self.tenant_id,
                payload.patient_id,
                expected_clinic_file_number=expected_file,
            )
        summary = await self._compute_patient_summary(payload.patient_id)

        if amount > summary["net_paid"]:
            raise ValueError(
                "لا يمكن رد مبلغ أكبر من صافي المبالغ المدفوعة فعلياً من المريض"
            )

        doctor_id = (
            await self._validate_doctor_id(payload.doctor_id)
            if payload.doctor_id is not None
            else summary["suggested_doctor_id"]
        )

        entry = models.PatientAccountAdjustment(
            tenant_id=self.tenant_id,
            patient_id=payload.patient_id,
            adjustment_type="refund",
            amount=amount,
            doctor_id=doctor_id,
            date=self._normalize_date(payload.date),
            notes=payload.notes,
            created_by_user_id=getattr(current_user, "id", None),
        )
        self.db.add(entry)
        await self.db.flush()

        if isinstance(self.db, AsyncSession):
            from backend.services.commission_service import CommissionService

            comm_svc = CommissionService(self.db, self.tenant_id)
            await comm_svc.reconcile_patient_allocations_after_adjustment(
                payload.patient_id,
                event_date=entry.date.date() if isinstance(entry.date, datetime) else await comm_svc._clinic_today(),
                preferred_doctor_id=doctor_id,
                reason_mode="refund_remainder",
                commit=False,
            )

        log_admin_action(
            db=self.db,
            admin_user=current_user,
            action="create",
            entity_type="patient_account_adjustment",
            entity_id=entry.id,
            details=f"Refund of {amount} for patient {payload.patient_id}",
            new_value={
                "adjustment_type": "refund",
                "patient_id": payload.patient_id,
                "amount": str(amount),
                "doctor_id": doctor_id,
            },
            tenant_id=self.tenant_id,
        )
        if commit:
            await self.db.commit()
            await self.db.refresh(entry)
            if not defer_post_commit_effects:
                invalidate_dashboard_cache(self.tenant_id)
        else:
            await self.db.flush()
            await self.db.refresh(entry)
        return (await self._serialize_rows([entry]))[0]

    async def create_credit_transfer(
        self,
        payload: schemas.PatientCreditTransferCreate,
        current_user: models.User,
        *,
        commit: bool = True,
        defer_post_commit_effects: bool = False,
    ) -> List[Dict[str, Any]]:
        await self._ensure_commercial_writes()
        amount = quantize_money(as_decimal(payload.amount))
        if amount <= 0:
            raise ValueError("Transfer amount must be greater than zero")
        if payload.source_patient_id == payload.destination_patient_id:
            raise ValueError("لا يمكن تحويل الرصيد من المريض إلى نفس الحساب")

        await self._get_or_lock_patients(
            [payload.source_patient_id, payload.destination_patient_id],
            for_update=True,
        )
        from backend.services.patient_identity_service import verify_patient_identity

        source_expected = getattr(payload, "source_expected_clinic_file_number", None)
        dest_expected = getattr(payload, "destination_expected_clinic_file_number", None)
        if source_expected is not None:
            await verify_patient_identity(
                self.db,
                self.tenant_id,
                payload.source_patient_id,
                expected_clinic_file_number=source_expected,
            )
        if dest_expected is not None:
            await verify_patient_identity(
                self.db,
                self.tenant_id,
                payload.destination_patient_id,
                expected_clinic_file_number=dest_expected,
            )
        source_summary = await self._compute_patient_summary(payload.source_patient_id)
        if amount > source_summary["net_paid"]:
            raise ValueError(
                "لا يمكن نقل مبلغ يتجاوز صافي المبالغ المدفوعة فعلياً من حساب المريض المحوِّل"
            )

        source_doctor_id = (
            await self._validate_doctor_id(payload.source_doctor_id)
            if payload.source_doctor_id is not None
            else source_summary["suggested_doctor_id"]
        )
        dest_doctor_id = (
            await self._validate_doctor_id(payload.destination_doctor_id)
            if payload.destination_doctor_id is not None
            else await self._suggest_doctor_id(payload.destination_patient_id)
        )

        adj_date = self._normalize_date(payload.date)
        group_id = str(uuid.uuid4())
        actor_id = getattr(current_user, "id", None)

        out_entry = models.PatientAccountAdjustment(
            tenant_id=self.tenant_id,
            patient_id=payload.source_patient_id,
            adjustment_type="transfer_out",
            amount=amount,
            doctor_id=source_doctor_id,
            counterparty_patient_id=payload.destination_patient_id,
            transfer_group_id=group_id,
            date=adj_date,
            notes=payload.notes,
            created_by_user_id=actor_id,
        )
        in_entry = models.PatientAccountAdjustment(
            tenant_id=self.tenant_id,
            patient_id=payload.destination_patient_id,
            adjustment_type="transfer_in",
            amount=amount,
            doctor_id=dest_doctor_id,
            counterparty_patient_id=payload.source_patient_id,
            transfer_group_id=group_id,
            date=adj_date,
            notes=payload.notes,
            created_by_user_id=actor_id,
        )
        self.db.add_all([out_entry, in_entry])
        await self.db.flush()

        if isinstance(self.db, AsyncSession):
            from backend.services.commission_service import CommissionService

            comm_svc = CommissionService(self.db, self.tenant_id)
            await comm_svc.reconcile_patient_allocations_after_adjustment(
                payload.source_patient_id,
                event_date=adj_date.date() if isinstance(adj_date, datetime) else await comm_svc._clinic_today(),
                preferred_doctor_id=source_doctor_id,
                reason_mode="transfer_remainder",
                commit=False,
            )

        log_admin_action(
            db=self.db,
            admin_user=current_user,
            action="create",
            entity_type="patient_account_transfer",
            entity_id=out_entry.id,
            details=(
                f"Credit transfer of {amount} from patient {payload.source_patient_id} "
                f"to patient {payload.destination_patient_id}"
            ),
            new_value={
                "transfer_group_id": group_id,
                "source_patient_id": payload.source_patient_id,
                "destination_patient_id": payload.destination_patient_id,
                "amount": str(amount),
                "source_doctor_id": source_doctor_id,
                "destination_doctor_id": dest_doctor_id,
            },
            tenant_id=self.tenant_id,
        )
        if commit:
            await self.db.commit()
            await self.db.refresh(out_entry)
            await self.db.refresh(in_entry)
            if not defer_post_commit_effects:
                invalidate_dashboard_cache(self.tenant_id)
        else:
            await self.db.flush()
            await self.db.refresh(out_entry)
            await self.db.refresh(in_entry)
        return await self._serialize_rows([out_entry, in_entry])

    async def void_adjustment(
        self,
        adjustment_id: int,
        current_user: models.User,
        *,
        reason: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        await self._ensure_commercial_writes()
        stmt = select(models.PatientAccountAdjustment).where(
            models.PatientAccountAdjustment.id == adjustment_id,
            models.PatientAccountAdjustment.tenant_id == self.tenant_id,
        )
        target = (await self.db.execute(stmt)).scalar_one_or_none()
        if target is None:
            raise LookupError("Adjustment not found")
        if target.is_voided:
            raise ValueError("Adjustment is already voided")

        rows_to_void: List[models.PatientAccountAdjustment]
        if target.transfer_group_id:
            group_stmt = select(models.PatientAccountAdjustment).where(
                models.PatientAccountAdjustment.tenant_id == self.tenant_id,
                models.PatientAccountAdjustment.transfer_group_id == target.transfer_group_id,
            )
            rows_to_void = list((await self.db.execute(group_stmt)).scalars().all())
            if any(r.is_voided for r in rows_to_void):
                raise ValueError("Transfer adjustment is already voided")

            patient_ids = [int(r.patient_id) for r in rows_to_void]
            await self._get_or_lock_patients(patient_ids, for_update=True)

            for r in rows_to_void:
                if r.adjustment_type == "transfer_in":
                    dest_summary = await self._compute_patient_summary(int(r.patient_id))
                    if dest_summary["net_paid"] < quantize_money(as_decimal(r.amount)):
                        raise ValueError(
                            "لا يمكن إلغاء التحويل لأن المريض المستلم تم صرف أو تحويل رصيده بالفعل"
                        )
        else:
            await self._get_or_lock_patients([int(target.patient_id)], for_update=True)
            rows_to_void = [target]

        now = utc_now_naive()
        actor_id = getattr(current_user, "id", None)
        for row in rows_to_void:
            row.is_voided = True
            row.voided_at = now
            row.voided_by_user_id = actor_id
            row.void_reason = reason
        await self.db.flush()

        # Voiding a transfer_in reduces the destination patient's net cash; reconcile any
        # allocation excess without auto-restoring allocations on refund/discount/transfer_out voids.
        if isinstance(self.db, AsyncSession):
            transfer_in_rows = sorted(
                (r for r in rows_to_void if r.adjustment_type == "transfer_in"),
                key=lambda r: int(r.patient_id),
            )
            if transfer_in_rows:
                from backend.services.commission_service import CommissionService

                comm_svc = CommissionService(self.db, self.tenant_id)
                event_date = await comm_svc._clinic_today()
                for row in transfer_in_rows:
                    await comm_svc.reconcile_patient_allocations_after_adjustment(
                        int(row.patient_id),
                        event_date=event_date,
                        preferred_doctor_id=row.doctor_id,
                        reason_mode="transfer_void_remainder",
                        basis_type="reversal",
                        commit=False,
                    )

        log_admin_action(
            db=self.db,
            admin_user=current_user,
            action="delete",
            entity_type="patient_account_adjustment",
            entity_id=target.id,
            details=f"Voided patient account adjustment #{target.id} ({target.adjustment_type})",
            old_value={
                "adjustment_type": target.adjustment_type,
                "patient_id": target.patient_id,
                "amount": str(target.amount),
                "transfer_group_id": target.transfer_group_id,
            },
            new_value={"is_voided": True, "void_reason": reason},
            tenant_id=self.tenant_id,
        )
        await self.db.commit()
        for row in rows_to_void:
            await self.db.refresh(row)
        invalidate_dashboard_cache(self.tenant_id)
        return await self._serialize_rows(rows_to_void)
