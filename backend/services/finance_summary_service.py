"""Authoritative Finance V2 summary and write-boundary services.

This module implements the shared financial definitions documented in
``docs/FINANCE_METRIC_CONTRACT.md`` without changing the legacy
``/metrics/profitability`` formula. The compatibility endpoint can therefore
remain stable while Finance V2 consumers migrate to one server-owned source of
truth.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from itertools import combinations
import re
from typing import Any, Dict, Optional

from sqlalchemy import case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend import models
from backend.core.money import as_decimal, quantize_money
from backend.services.accounting_service import (
    AccountingService,
    build_period_active_payment_predicate,
)
from backend.services.patient_account_adjustment_service import (
    active_adjustment_filter,
    cash_delta_amount_expr,
    general_discount_amount_expr,
    query_adjustment_summary_totals,
)
from backend.services.patient_identity_service import build_patient_account_filter_clauses
from backend.services.tenant_time_service import get_tenant_timezone
from backend.utils.audit_logger import log_admin_action
from backend.utils.tenant_time import tenant_day_utc_bounds_naive, tenant_local_date


FINANCE_DEFINITION_VERSION = "finance-summary-v2"
FINANCE_CURRENCY = "EGP"

ACCRUAL_COGS_REASONS: tuple[str, ...] = (
    "USAGE",
    "EXPIRED",
    "SESSION_OPEN",
    "DISPOSAL",
    "WASTE",
    "REVERSAL",
)
STOCK_PURCHASE_CATEGORY = "مخزن"
STOCK_PURCHASE_PREFIX = "شراء:"
BATCH_NOTE_MARKER = "باتش:"
STOCK_PURCHASE_NOTE_RE = re.compile(
    r"^استلام\s+(?P<qty>\d+(?:\.0+)?)\s+عبوة\s*-\s*باتش:\s*(?P<batch>\S(?:.*\S)?)$"
)
_MAX_DISJOINT_MOVES = 12
_MAX_DISJOINT_CANDIDATES = 8


def _can_assign_disjoint_purchase_subsets(
    candidate_subsets: list[list[int]],
) -> bool:
    """Return True iff every candidate can pick a pairwise-disjoint movement bitmask."""
    if not candidate_subsets or len(candidate_subsets) > _MAX_DISJOINT_CANDIDATES:
        return False
    # Assign the most constrained candidates first for bounded exact backtracking.
    ordered = sorted(candidate_subsets, key=len)

    def _backtrack(idx: int, used_mask: int) -> bool:
        if idx == len(ordered):
            return True
        for mask in ordered[idx]:
            if (mask & used_mask) == 0 and _backtrack(idx + 1, used_mask | mask):
                return True
        return False

    return _backtrack(0, 0)
LEGACY_LAB_EXPENSE_CATEGORIES = frozenset(
    {
        "laboratory",
        "lab",
        "معمل",
        "معامل",
        "معامل وتركيبات",
        "معامل وتركيبات خارجية",
    }
)


METRIC_DEFINITIONS: Dict[str, Dict[str, str]] = {
    "gross_production": {
        "scope": "period",
        "formula": "SUM(treatment.cost)",
        "description": "Gross treatment production before patient discounts.",
    },
    "patient_discounts": {
        "scope": "period",
        "formula": "SUM(treatment.discount)",
        "description": "Patient discounts recorded on treatments in the selected period.",
    },
    "net_invoiced": {
        "scope": "period",
        "formula": "gross_production - patient_discounts",
        "description": "Net treatment charges created in the selected period.",
    },
    "collected": {
        "scope": "period",
        "formula": "SUM(payment.amount)",
        "description": "Patient cash collections recorded in the selected period.",
    },
    "current_patient_debt": {
        "scope": "all_time_as_of_now",
        "formula": "SUM(MAX(0, all_time_net_invoiced_by_patient - all_time_paid_by_patient))",
        "description": "Current positive patient receivables. It is intentionally not period-scoped.",
    },
    "period_balance": {
        "scope": "period",
        "formula": "net_invoiced - collected",
        "description": "Selected-period treatment charges less selected-period collections.",
    },
    "doctor_dues": {
        "scope": "period",
        "formula": "SUM(doctor_commission + fixed_salary_period)",
        "description": "Calculated provider entitlement for the selected period.",
    },
    "staff_dues": {
        "scope": "period",
        "formula": "SUM(fixed_salary_period + per_appointment_fee_component)",
        "description": "Calculated non-doctor staff entitlement for the selected period.",
    },
    "manual_expenses": {
        "scope": "period",
        "formula": "SUM(expense.cost)",
        "description": "Manual operating expenses recorded in the selected period.",
    },
    "lab_costs": {
        "scope": "period",
        "formula": "SUM(lab_payment.amount)",
        "description": "Payments made to labs in the period (cash basis).",
    },
    "lab_debt": {
        "scope": "all_time",
        "formula": "SUM(non_cancelled_lab_order.cost) - SUM(lab_payment.amount)",
        "description": "Total outstanding debt owed to laboratories across all non-cancelled orders less all payments.",
    },
    "total_deductions": {
        "scope": "period",
        "formula": "doctor_dues + staff_dues + manual_expenses + lab_costs",
        "description": "Operational deductions defined by the Finance metric contract.",
    },
    "net_operational_result": {
        "scope": "period",
        "formula": "collected - total_deductions",
        "description": "Cash collections less the contract-defined operational deductions.",
    },
    "incurred_lab_costs": {
        "scope": "period",
        "formula": "SUM(non_cancelled_lab_order.cost)",
        "description": "Accrual-basis laboratory costs incurred on non-cancelled orders dated in the selected period.",
    },
    "material_cogs": {
        "scope": "period",
        "formula": "SUM((-stock_movement.change_amount) * stock_movement.unit_cost_snapshot)",
        "description": "Verified accrual-basis cost of consumed inventory using recorded base-unit cost snapshots only.",
    },
    "net_accrual_result": {
        "scope": "period",
        "formula": "net_production - doctor_dues_accrued - staff_dues_accrued - operating_expenses - incurred_lab_costs - material_cogs",
        "description": "Accrual-basis period result excluding linked inventory purchases and cash lab payments to prevent double counting.",
    },
}


@dataclass(frozen=True)
class ResolvedFinancePeriod:
    timezone: str
    local_start: date
    local_end: date
    utc_start: datetime
    utc_end_exclusive: datetime

    @property
    def accounting_start_marker(self) -> datetime:
        """Tenant-local marker consumed by the existing AccountingService."""
        return datetime.combine(self.local_start, time.min)

    @property
    def accounting_end_marker(self) -> datetime:
        """Tenant-local inclusive marker consumed by the existing service."""
        return datetime.combine(self.local_end, time(23, 59, 59))

    def metadata(self) -> Dict[str, str]:
        return {
            "kind": "period",
            "scope": "period",
            "start": self.local_start.isoformat(),
            "end": self.local_end.isoformat(),
            "timezone": self.timezone,
        }


class FinanceSummaryService:
    """One source of truth for shared Finance V2 headline metrics."""

    def __init__(
        self,
        db: AsyncSession,
        tenant_id: int,
        *,
        now_utc: Optional[datetime] = None,
    ) -> None:
        self.db = db
        self.tenant_id = tenant_id
        self.now_utc = now_utc
        self.accounting = AccountingService(db, tenant_id)

    @staticmethod
    def _parse_date(value: str, field_name: str) -> date:
        try:
            return datetime.strptime(value, "%Y-%m-%d").date()
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid {field_name}; expected YYYY-MM-DD") from exc

    async def resolve_period(
        self,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> ResolvedFinancePeriod:
        """Resolve an explicit range or the tenant-local current month."""
        if bool(start_date) != bool(end_date):
            raise ValueError(
                "Both start_date and end_date are required when filtering by date"
            )

        timezone_name = await get_tenant_timezone(self.db, self.tenant_id)
        if start_date and end_date:
            local_start = self._parse_date(start_date, "start_date")
            local_end = self._parse_date(end_date, "end_date")
            if local_end < local_start:
                raise ValueError("end_date must be on or after start_date")
        else:
            local_end = tenant_local_date(timezone_name, now_utc=self.now_utc)
            local_start = local_end.replace(day=1)

        utc_start, _ = tenant_day_utc_bounds_naive(
            timezone_name,
            local_date=local_start,
        )
        _, utc_end_exclusive = tenant_day_utc_bounds_naive(
            timezone_name,
            local_date=local_end,
        )
        return ResolvedFinancePeriod(
            timezone=timezone_name,
            local_start=local_start,
            local_end=local_end,
            utc_start=utc_start,
            utc_end_exclusive=utc_end_exclusive,
        )

    async def _patient_balance_total(
        self,
        *,
        patient_id: Optional[int] = None,
        file_number: Optional[int | str] = None,
        search: Optional[str] = None,
        credit: bool = False,
    ) -> Decimal:
        """Return current all-time receivables (or patient credit) independent of activity.

        Historical DENTIX financial rows may have a NULL event-level tenant_id.
        Tenant ownership for those rows is established through the Patient
        relationship, matching the existing Finance V2 compatibility contract.
        """
        treatments = (
            select(
                models.Treatment.patient_id.label("patient_id"),
                func.sum(models.Treatment.cost - models.Treatment.discount).label(
                    "invoiced"
                ),
            )
            .join(models.Patient, models.Treatment.patient_id == models.Patient.id)
            .where(
                models.Patient.tenant_id == self.tenant_id,
                models.Patient.is_deleted == False,  # noqa: E712
                models.Treatment.is_deleted == False,  # noqa: E712
            )
            .group_by(models.Treatment.patient_id)
            .subquery()
        )
        payments = (
            select(
                models.Payment.patient_id.label("patient_id"),
                func.sum(models.Payment.amount).label("paid"),
            )
            .join(models.Patient, models.Payment.patient_id == models.Patient.id)
            .where(
                models.Patient.tenant_id == self.tenant_id,
                models.Patient.is_deleted == False,  # noqa: E712
                models.Payment.is_voided.is_(False),
            )
            .group_by(models.Payment.patient_id)
            .subquery()
        )
        adjustments = (
            select(
                models.PatientAccountAdjustment.patient_id.label("patient_id"),
                func.sum(general_discount_amount_expr()).label("general_discounts"),
                func.sum(cash_delta_amount_expr()).label("cash_delta"),
            )
            .join(models.Patient, models.PatientAccountAdjustment.patient_id == models.Patient.id)
            .where(
                models.Patient.tenant_id == self.tenant_id,
                models.Patient.is_deleted == False,  # noqa: E712
                models.PatientAccountAdjustment.tenant_id == self.tenant_id,
                active_adjustment_filter(),
            )
            .group_by(models.PatientAccountAdjustment.patient_id)
            .subquery()
        )

        invoiced = func.coalesce(treatments.c.invoiced, 0) - func.coalesce(
            adjustments.c.general_discounts, 0
        )
        paid = func.coalesce(payments.c.paid, 0) + func.coalesce(
            adjustments.c.cash_delta, 0
        )
        balance = invoiced - paid
        selected_balance = (
            case((balance < 0, -balance), else_=0)
            if credit
            else case((balance > 0, balance), else_=0)
        )

        stmt = (
            select(func.coalesce(func.sum(selected_balance), 0))
            .select_from(models.Patient)
            .outerjoin(treatments, treatments.c.patient_id == models.Patient.id)
            .outerjoin(payments, payments.c.patient_id == models.Patient.id)
            .outerjoin(adjustments, adjustments.c.patient_id == models.Patient.id)
            .where(
                models.Patient.tenant_id == self.tenant_id,
                models.Patient.is_deleted == False,  # noqa: E712
            )
        )
        for clause in build_patient_account_filter_clauses(
            patient_id=patient_id,
            file_number=file_number,
            search=search,
        ):
            stmt = stmt.where(clause)

        return quantize_money(as_decimal((await self.db.execute(stmt)).scalar()))

    async def get_current_patient_debt(
        self,
        *,
        patient_id: Optional[int] = None,
        file_number: Optional[int | str] = None,
        search: Optional[str] = None,
    ) -> Decimal:
        return await self._patient_balance_total(
            patient_id=patient_id,
            file_number=file_number,
            search=search,
        )

    async def get_total_credit_balance(
        self,
        *,
        patient_id: Optional[int] = None,
        file_number: Optional[int | str] = None,
        search: Optional[str] = None,
    ) -> Decimal:
        """Return overpayments held as patient credit (never negative debt)."""
        return await self._patient_balance_total(
            patient_id=patient_id,
            file_number=file_number,
            search=search,
            credit=True,
        )

    async def get_patient_position_totals(
        self,
        *,
        patient_id: Optional[int] = None,
        file_number: Optional[int | str] = None,
        search: Optional[str] = None,
    ) -> Dict[str, Decimal]:
        """Return separated gross receivables, credit liabilities, and net position."""
        gross_receivables = await self.get_current_patient_debt(
            patient_id=patient_id,
            file_number=file_number,
            search=search,
        )
        patient_credit_liabilities = await self.get_total_credit_balance(
            patient_id=patient_id,
            file_number=file_number,
            search=search,
        )
        return {
            "gross_receivables": gross_receivables,
            "patient_credit_liabilities": patient_credit_liabilities,
            "net_position": quantize_money(gross_receivables - patient_credit_liabilities),
        }

    async def get_all_time_lab_debt(self, *, patient_id: Optional[int] = None) -> Decimal:
        """Calculate net outstanding payable owed to laboratories after supplier credits."""
        from backend.services.lab_service import LabService

        summary = await LabService(self.db, self.tenant_id).get_lab_payable_and_credit(
            patient_id=patient_id
        )
        return summary["net_payable"]

    async def _production_totals(
        self,
        period: ResolvedFinancePeriod,
        patient_id: Optional[int],
    ) -> tuple[Decimal, Decimal, int, int]:
        """Return period production using Patient ownership as tenant boundary."""
        stmt = (
            select(
                func.coalesce(func.sum(models.Treatment.cost), 0),
                func.coalesce(func.sum(models.Treatment.discount), 0),
                func.count(models.Treatment.id),
                func.count(models.Treatment.patient_id.distinct()),
            )
            .join(models.Patient, models.Treatment.patient_id == models.Patient.id)
            .where(
                models.Patient.tenant_id == self.tenant_id,
                models.Patient.is_deleted == False,  # noqa: E712
                models.Treatment.is_deleted == False,  # noqa: E712
                models.Treatment.date >= period.utc_start,
                models.Treatment.date < period.utc_end_exclusive,
            )
        )
        if patient_id is not None:
            stmt = stmt.where(models.Treatment.patient_id == patient_id)
        gross, discounts, treatment_count, unique_patients = (
            await self.db.execute(stmt)
        ).one()
        adj = await query_adjustment_summary_totals(
            self.db,
            self.tenant_id,
            patient_id=patient_id,
            start=period.utc_start,
            end=period.utc_end_exclusive,
            end_exclusive=True,
        )
        return (
            quantize_money(as_decimal(gross)),
            quantize_money(as_decimal(discounts) + adj["general_discounts"]),
            int(treatment_count or 0),
            int(unique_patients or 0),
        )

    async def _collected_total(
        self,
        period: ResolvedFinancePeriod,
        patient_id: Optional[int],
    ) -> Decimal:
        """Return period collections, preserving closed-period as-of payments and legacy NULL rows."""
        active_payment_predicate = await build_period_active_payment_predicate(
            self.db,
            self.tenant_id,
            timezone_name=period.timezone,
            local_start=period.local_start,
            local_end=period.local_end,
        )
        stmt = (
            select(func.coalesce(func.sum(models.Payment.amount), 0))
            .join(models.Patient, models.Payment.patient_id == models.Patient.id)
            .where(
                models.Patient.tenant_id == self.tenant_id,
                active_payment_predicate,
                models.Payment.date >= period.utc_start,
                models.Payment.date < period.utc_end_exclusive,
            )
        )
        if patient_id is not None:
            stmt = stmt.where(
                models.Patient.is_deleted == False,  # noqa: E712
                models.Payment.patient_id == patient_id,
            )
        adj = await query_adjustment_summary_totals(
            self.db,
            self.tenant_id,
            patient_id=patient_id,
            start=period.utc_start,
            end=period.utc_end_exclusive,
            end_exclusive=True,
            include_archived_patients=(patient_id is None),
        )
        # Clinic-wide external cash excludes internal patient-to-patient transfers so
        # archiving/deleting one participant never distorts external collections.
        delta = adj["external_cash_delta"] if patient_id is None else adj["cash_delta"]
        return quantize_money(as_decimal((await self.db.execute(stmt)).scalar()) + delta)

    async def _salaries_paid_total(
        self,
        period: ResolvedFinancePeriod,
    ) -> Decimal:
        """Actual salary cash outflow in the period, not the theoretical accrual."""
        stmt = select(func.coalesce(func.sum(models.SalaryPayment.net_amount), 0)).where(
            models.SalaryPayment.tenant_id == self.tenant_id,
            models.SalaryPayment.payment_date >= period.utc_start,
            models.SalaryPayment.payment_date < period.utc_end_exclusive,
            models.SalaryPayment.is_reversed.is_(False),
        )
        return quantize_money(as_decimal((await self.db.execute(stmt)).scalar()))

    async def _incurred_lab_costs(
        self,
        period: ResolvedFinancePeriod,
        patient_id: Optional[int],
    ) -> Decimal:
        """Return accrual-basis incurred lab order cost for active orders in period."""
        stmt = (
            select(func.coalesce(func.sum(models.LabOrder.cost), 0))
            .join(models.Patient, models.LabOrder.patient_id == models.Patient.id)
            .where(
                models.Patient.tenant_id == self.tenant_id,
                or_(
                    models.LabOrder.tenant_id == self.tenant_id,
                    models.LabOrder.tenant_id.is_(None),
                ),
                models.Patient.is_deleted == False,  # noqa: E712
                models.LabOrder.order_date >= period.utc_start,
                models.LabOrder.order_date < period.utc_end_exclusive,
                AccountingService._active_lab_order_filter(),
            )
        )
        if patient_id is not None:
            stmt = stmt.where(models.LabOrder.patient_id == patient_id)
        return quantize_money(as_decimal((await self.db.execute(stmt)).scalar()))

    async def _classify_period_expenses(
        self,
        period: ResolvedFinancePeriod,
    ) -> Dict[str, Any]:
        """Classify period expenses for accrual reporting without altering cash totals.

        Verification (Tier 1) strictly requires:
        - canonical note matching ``استلام <qty> عبوة - باتش: <batch>``,
        - unambiguous single tenant Material + Batch identity,
        - matching tenant-local date between Expense.date and PURCHASE StockMovement.created_at,
        - exact Decimal ``change_amount * unit_cost_snapshot`` (valid, positive, non-legacy),
        - disjoint, non-reused movement assignment across all competing expenses.

        Note-less stock expenses matching a unique tenant Material with batches and NO
        PURCHASE movement on that tenant-local date (Tier 2) are retained as provisional
        exclusions only and ALWAYS mark the period incomplete.
        """
        rows = (
            await self.db.execute(
                select(
                    models.Expense.id,
                    models.Expense.item_name,
                    models.Expense.cost,
                    models.Expense.category,
                    models.Expense.date,
                    models.Expense.notes,
                ).where(
                    models.Expense.tenant_id == self.tenant_id,
                    models.Expense.date >= period.local_start,
                    models.Expense.date <= period.local_end,
                )
            )
        ).all()

        operating_raw = Decimal("0")
        excluded_purchase_raw = Decimal("0")
        excluded_purchase_count = 0
        verified_purchase_count = 0
        verified_purchase_raw = Decimal("0")
        provisional_purchase_count = 0
        provisional_purchase_raw = Decimal("0")
        unlinked_stock_count = 0
        unlinked_stock_raw = Decimal("0")
        ambiguous_stock_count = 0
        ambiguous_stock_raw = Decimal("0")
        legacy_lab_expense_count = 0
        legacy_lab_expense_raw = Decimal("0")

        stock_expenses = []
        for row in rows:
            cat = (row.category or "").strip()
            if cat == STOCK_PURCHASE_CATEGORY:
                stock_expenses.append(row)
                continue
            cost = as_decimal(row.cost)
            operating_raw += cost
            if cat.lower() in LEGACY_LAB_EXPENSE_CATEGORIES:
                legacy_lab_expense_count += 1
                legacy_lab_expense_raw += cost

        if stock_expenses:
            # Include soft-deleted materials so historical purchase expenses remain inspectable.
            mat_rows = (
                await self.db.execute(
                    select(models.Material.id, models.Material.name).where(
                        models.Material.tenant_id == self.tenant_id
                    )
                )
            ).all()
            material_ids_by_name: Dict[str, set[int]] = {}
            for mat_id, mat_name in mat_rows:
                name_key = (mat_name or "").strip().lower()
                if name_key:
                    material_ids_by_name.setdefault(name_key, set()).add(int(mat_id))

            batch_rows = (
                await self.db.execute(
                    select(
                        models.Batch.id,
                        models.Batch.material_id,
                        models.Batch.batch_number,
                    ).where(models.Batch.tenant_id == self.tenant_id)
                )
            ).all()
            batch_ids_by_mat_and_num: Dict[tuple[int, str], set[int]] = {}
            materials_with_batches: set[int] = set()
            for batch_id, mat_id, batch_number in batch_rows:
                mid = int(mat_id)
                materials_with_batches.add(mid)
                batch_key = (batch_number or "").strip().lower()
                if batch_key:
                    batch_ids_by_mat_and_num.setdefault((mid, batch_key), set()).add(
                        int(batch_id)
                    )

            purchase_rows = (
                await self.db.execute(
                    select(
                        models.StockMovement.change_amount,
                        models.StockMovement.unit_cost_snapshot,
                        models.StockMovement.is_legacy_unknown_ratio,
                        models.StockMovement.created_at,
                        models.Batch.id.label("batch_id"),
                        models.Batch.material_id.label("material_id"),
                    )
                    .join(
                        models.StockItem,
                        models.StockItem.id == models.StockMovement.stock_item_id,
                    )
                    .join(models.Batch, models.Batch.id == models.StockItem.batch_id)
                    .join(
                        models.Material,
                        models.Material.id == models.Batch.material_id,
                    )
                    .where(
                        models.StockMovement.tenant_id == self.tenant_id,
                        models.StockItem.tenant_id == self.tenant_id,
                        models.Batch.tenant_id == self.tenant_id,
                        models.Material.tenant_id == self.tenant_id,
                        models.StockMovement.reason == "PURCHASE",
                        models.StockMovement.created_at >= period.utc_start,
                        models.StockMovement.created_at < period.utc_end_exclusive,
                    )
                )
            ).all()

            verified_moves_by_batch_date: Dict[tuple[int, date], list[Decimal]] = {}
            any_purchase_moves_by_mat_date: set[tuple[int, date]] = set()
            for mrow in purchase_rows:
                if mrow.created_at is None:
                    continue
                move_local_date = tenant_local_date(
                    period.timezone, now_utc=mrow.created_at
                )
                any_purchase_moves_by_mat_date.add(
                    (int(mrow.material_id), move_local_date)
                )
                change_amt = as_decimal(mrow.change_amount)
                if (
                    bool(mrow.is_legacy_unknown_ratio)
                    or mrow.unit_cost_snapshot is None
                    or as_decimal(mrow.unit_cost_snapshot) <= Decimal("0")
                    or change_amt <= Decimal("0")
                ):
                    continue
                unit_snap = as_decimal(mrow.unit_cost_snapshot)
                verified_moves_by_batch_date.setdefault(
                    (int(mrow.batch_id), move_local_date), []
                ).append(change_amt * unit_snap)

            tier1_candidates: Dict[
                tuple[int, date], list[tuple[Decimal, int, Decimal]]
            ] = {}
            tier2_candidates: Dict[tuple[int, date], list[Decimal]] = {}

            for row in stock_expenses:
                cost = as_decimal(row.cost)
                item_name = (row.item_name or "").strip()
                notes = (row.notes or "").strip()
                exp_date = (
                    row.date.date() if isinstance(row.date, datetime) else row.date
                )

                if not item_name.startswith(STOCK_PURCHASE_PREFIX):
                    unlinked_stock_count += 1
                    unlinked_stock_raw += cost
                    operating_raw += cost
                    continue

                mat_name_key = item_name.split(":", 1)[1].strip().lower()
                matched_mat_ids = material_ids_by_name.get(mat_name_key, set())
                if not matched_mat_ids:
                    unlinked_stock_count += 1
                    unlinked_stock_raw += cost
                    operating_raw += cost
                    continue

                if notes == "":
                    if len(matched_mat_ids) != 1:
                        unlinked_stock_count += 1
                        unlinked_stock_raw += cost
                        operating_raw += cost
                    else:
                        only_mat_id = next(iter(matched_mat_ids))
                        tier2_candidates.setdefault(
                            (only_mat_id, exp_date), []
                        ).append(cost)
                    continue

                note_match = STOCK_PURCHASE_NOTE_RE.match(notes)
                if not note_match:
                    unlinked_stock_count += 1
                    unlinked_stock_raw += cost
                    operating_raw += cost
                    continue

                pkg_count = int(Decimal(note_match.group("qty")))
                if pkg_count <= 0:
                    unlinked_stock_count += 1
                    unlinked_stock_raw += cost
                    operating_raw += cost
                    continue

                batch_key = note_match.group("batch").strip().lower()
                matching_batch_ids: set[int] = set()
                for mid in matched_mat_ids:
                    matching_batch_ids.update(
                        batch_ids_by_mat_and_num.get((mid, batch_key), set())
                    )
                if len(matching_batch_ids) != 1:
                    unlinked_stock_count += 1
                    unlinked_stock_raw += cost
                    operating_raw += cost
                    continue

                only_batch_id = next(iter(matching_batch_ids))
                tier1_candidates.setdefault(
                    (only_batch_id, exp_date), []
                ).append((cost, pkg_count, quantize_money(cost)))

            # Resolve Tier 1 candidates against authoritative PURCHASE movements (no reuse).
            for key, candidates in tier1_candidates.items():
                move_vals = verified_moves_by_batch_date.get(key, [])
                num_moves = len(move_vals)
                if num_moves == 0:
                    for cost, _, _ in candidates:
                        unlinked_stock_count += 1
                        unlinked_stock_raw += cost
                        operating_raw += cost
                    continue

                if len(set(move_vals)) == 1:
                    pkg_val = move_vals[0]
                    eligible = []
                    for cost, pkg_count, expected_cost in candidates:
                        if (
                            pkg_count <= num_moves
                            and quantize_money(pkg_val * pkg_count) == expected_cost
                        ):
                            eligible.append(cost)
                        else:
                            unlinked_stock_count += 1
                            unlinked_stock_raw += cost
                            operating_raw += cost

                    if not eligible:
                        continue

                    needed_pkgs = sum(
                        pkg_count
                        for _, pkg_count, expected_cost in candidates
                        if pkg_count <= num_moves
                        and quantize_money(pkg_val * pkg_count) == expected_cost
                    )
                    if needed_pkgs <= num_moves:
                        for cost in eligible:
                            verified_purchase_count += 1
                            verified_purchase_raw += cost
                            excluded_purchase_count += 1
                            excluded_purchase_raw += cost
                    else:
                        for cost in eligible:
                            ambiguous_stock_count += 1
                            ambiguous_stock_raw += cost
                            unlinked_stock_count += 1
                            unlinked_stock_raw += cost
                            operating_raw += cost
                else:
                    # Heterogeneous movement values inside the same (batch, local_date).
                    if num_moves > _MAX_DISJOINT_MOVES:
                        for cost, _, _ in candidates:
                            ambiguous_stock_count += 1
                            ambiguous_stock_raw += cost
                            unlinked_stock_count += 1
                            unlinked_stock_raw += cost
                            operating_raw += cost
                        continue

                    eligible_items: list[tuple[Decimal, list[int]]] = []
                    for cost, pkg_count, expected_cost in candidates:
                        if pkg_count > num_moves:
                            unlinked_stock_count += 1
                            unlinked_stock_raw += cost
                            operating_raw += cost
                            continue
                        matching_masks: list[int] = []
                        for idxs in combinations(range(num_moves), pkg_count):
                            subset_sum = sum(
                                (move_vals[i] for i in idxs), Decimal("0")
                            )
                            if quantize_money(subset_sum) == expected_cost:
                                mask = 0
                                for i in idxs:
                                    mask |= 1 << i
                                matching_masks.append(mask)
                        if not matching_masks:
                            unlinked_stock_count += 1
                            unlinked_stock_raw += cost
                            operating_raw += cost
                        else:
                            eligible_items.append((cost, matching_masks))

                    if not eligible_items:
                        continue

                    if _can_assign_disjoint_purchase_subsets(
                        [masks for _, masks in eligible_items]
                    ):
                        for cost, _ in eligible_items:
                            verified_purchase_count += 1
                            verified_purchase_raw += cost
                            excluded_purchase_count += 1
                            excluded_purchase_raw += cost
                    else:
                        for cost, _ in eligible_items:
                            ambiguous_stock_count += 1
                            ambiguous_stock_raw += cost
                            unlinked_stock_count += 1
                            unlinked_stock_raw += cost
                            operating_raw += cost

            # Resolve Tier 2 note-less candidates: provisional ONLY, never verified.
            for (mat_id, exp_date), costs in tier2_candidates.items():
                if (
                    len(costs) == 1
                    and (mat_id, exp_date) not in any_purchase_moves_by_mat_date
                    and mat_id in materials_with_batches
                ):
                    cost = costs[0]
                    provisional_purchase_count += 1
                    provisional_purchase_raw += cost
                    excluded_purchase_count += 1
                    excluded_purchase_raw += cost
                else:
                    for cost in costs:
                        unlinked_stock_count += 1
                        unlinked_stock_raw += cost
                        operating_raw += cost

        return {
            "total_expenses": quantize_money(operating_raw + excluded_purchase_raw),
            "operating_expenses": quantize_money(operating_raw),
            "excluded_inventory_purchase_expenses": quantize_money(
                excluded_purchase_raw
            ),
            "excluded_purchase_count": excluded_purchase_count,
            "verified_purchase_count": verified_purchase_count,
            "verified_purchase_total": quantize_money(verified_purchase_raw),
            "batch_linked_count": verified_purchase_count,
            "material_linked_count": provisional_purchase_count,
            "provisional_unverified_purchase_count": provisional_purchase_count,
            "provisional_unverified_purchase_total": quantize_money(
                provisional_purchase_raw
            ),
            "unlinked_stock_expense_count": unlinked_stock_count,
            "unlinked_stock_expense_total": quantize_money(unlinked_stock_raw),
            "ambiguous_or_reused_stock_expense_count": ambiguous_stock_count,
            "ambiguous_or_reused_stock_expense_total": quantize_money(
                ambiguous_stock_raw
            ),
            "legacy_lab_expense_count": legacy_lab_expense_count,
            "legacy_lab_expense_total": quantize_money(legacy_lab_expense_raw),
        }

    async def _material_cogs_and_completeness(
        self,
        period: ResolvedFinancePeriod,
    ) -> Dict[str, Any]:
        """Compute verified material COGS from cost snapshots only, never guessing."""
        rows = (
            await self.db.execute(
                select(
                    models.StockMovement.id,
                    models.StockMovement.change_amount,
                    models.StockMovement.unit_cost_snapshot,
                    models.StockMovement.is_legacy_unknown_ratio,
                    models.StockMovement.reason,
                )
                .join(
                    models.StockItem,
                    models.StockItem.id == models.StockMovement.stock_item_id,
                )
                .join(models.Batch, models.Batch.id == models.StockItem.batch_id)
                .join(models.Material, models.Material.id == models.Batch.material_id)
                .where(
                    models.StockMovement.tenant_id == self.tenant_id,
                    models.StockItem.tenant_id == self.tenant_id,
                    models.Batch.tenant_id == self.tenant_id,
                    models.Material.tenant_id == self.tenant_id,
                    models.StockMovement.created_at >= period.utc_start,
                    models.StockMovement.created_at < period.utc_end_exclusive,
                    models.StockMovement.reason.in_(ACCRUAL_COGS_REASONS + ("PURCHASE",)),
                )
            )
        ).all()

        verified_cogs_raw = Decimal("0")
        verified_movement_count = 0
        unknown_cost_count = 0
        legacy_unknown_ratio_count = 0
        missing_snapshot_count = 0
        unknown_quantity_total = Decimal("0")
        legacy_unknown_purchase_count = 0

        for row in rows:
            if row.reason == "PURCHASE":
                if (
                    bool(row.is_legacy_unknown_ratio)
                    or row.unit_cost_snapshot is None
                    or as_decimal(row.unit_cost_snapshot) < Decimal("0")
                ):
                    legacy_unknown_purchase_count += 1
                continue

            is_unknown_ratio = bool(row.is_legacy_unknown_ratio)
            is_missing_snapshot = (
                row.unit_cost_snapshot is None
                or as_decimal(row.unit_cost_snapshot) < Decimal("0")
            )
            if is_unknown_ratio or is_missing_snapshot:
                unknown_cost_count += 1
                if is_unknown_ratio:
                    legacy_unknown_ratio_count += 1
                if is_missing_snapshot:
                    missing_snapshot_count += 1
                unknown_quantity_total += abs(as_decimal(row.change_amount or 0))
                continue

            signed_qty = -as_decimal(row.change_amount or 0)
            unit_cost = as_decimal(row.unit_cost_snapshot)
            verified_cogs_raw += signed_qty * unit_cost
            verified_movement_count += 1

        return {
            "material_cogs": quantize_money(verified_cogs_raw),
            "verified_movement_count": verified_movement_count,
            "unknown_cost_count": unknown_cost_count,
            "legacy_unknown_ratio_count": legacy_unknown_ratio_count,
            "missing_unit_cost_snapshot_count": missing_snapshot_count,
            "unknown_quantity_total": unknown_quantity_total,
            "legacy_unknown_purchase_count": legacy_unknown_purchase_count,
            "material_cost_completeness": (
                "verified" if unknown_cost_count == 0 else "incomplete"
            ),
        }

    async def _valid_appointment_count(
        self,
        period: ResolvedFinancePeriod,
        patient_id: Optional[int],
    ) -> int:
        local_start = datetime.combine(period.local_start, time.min)
        local_end_exclusive = datetime.combine(
            period.local_end + timedelta(days=1),
            time.min,
        )
        stmt = (
            select(func.count(models.Appointment.id))
            .join(models.Patient, models.Appointment.patient_id == models.Patient.id)
            .where(
                models.Patient.tenant_id == self.tenant_id,
                models.Patient.is_deleted == False,  # noqa: E712
                models.Appointment.is_deleted == False,  # noqa: E712
                models.Appointment.status != "Cancelled",
                models.Appointment.date_time >= local_start,
                models.Appointment.date_time < local_end_exclusive,
            )
        )
        if patient_id is not None:
            stmt = stmt.where(models.Appointment.patient_id == patient_id)
        return int((await self.db.execute(stmt)).scalar() or 0)

    async def get_summary(
        self,
        *,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        patient_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Build the contract-defined shared Finance summary."""
        period = await self.resolve_period(start_date, end_date)
        start_marker = period.accounting_start_marker
        end_marker = period.accounting_end_marker

        gross_production, discounts, treatment_count, unique_patients = (
            await self._production_totals(period, patient_id)
        )
        net_invoiced = quantize_money(gross_production - discounts)
        collected = await self._collected_total(period, patient_id)
        valid_appointments = await self._valid_appointment_count(period, patient_id)

        doctor_details, doctor_due_raw = await self.accounting.calculate_doctor_dues(
            start_marker,
            end_marker,
            patient_id=patient_id,
        )
        staff_details, staff_due_raw = await self.accounting.calculate_staff_dues(
            start_marker,
            end_marker,
            valid_appointments,
        )
        doctor_due = quantize_money(as_decimal(doctor_due_raw))
        staff_due = quantize_money(as_decimal(staff_due_raw))
        salaries_paid = await self._salaries_paid_total(period)

        if patient_id is None:
            expense_breakdown = await self._classify_period_expenses(period)
            expenses = expense_breakdown["total_expenses"]
            operating_expenses = expense_breakdown["operating_expenses"]
            excluded_inventory_purchase_expenses = expense_breakdown[
                "excluded_inventory_purchase_expenses"
            ]
            cogs_info = await self._material_cogs_and_completeness(period)
            material_cogs = cogs_info["material_cogs"]
        else:
            # Clinic-wide manual expenses and inventory movements are not attributed to one patient.
            expense_breakdown = {
                "total_expenses": Decimal("0.00"),
                "operating_expenses": Decimal("0.00"),
                "excluded_inventory_purchase_expenses": Decimal("0.00"),
                "excluded_purchase_count": 0,
                "verified_purchase_count": 0,
                "verified_purchase_total": Decimal("0.00"),
                "batch_linked_count": 0,
                "material_linked_count": 0,
                "provisional_unverified_purchase_count": 0,
                "provisional_unverified_purchase_total": Decimal("0.00"),
                "unlinked_stock_expense_count": 0,
                "unlinked_stock_expense_total": Decimal("0.00"),
                "ambiguous_or_reused_stock_expense_count": 0,
                "ambiguous_or_reused_stock_expense_total": Decimal("0.00"),
                "legacy_lab_expense_count": 0,
                "legacy_lab_expense_total": Decimal("0.00"),
            }
            cogs_info = {
                "material_cogs": Decimal("0.00"),
                "verified_movement_count": 0,
                "unknown_cost_count": 0,
                "legacy_unknown_ratio_count": 0,
                "missing_unit_cost_snapshot_count": 0,
                "unknown_quantity_total": Decimal("0"),
                "legacy_unknown_purchase_count": 0,
                "material_cost_completeness": "verified",
            }
            expenses = Decimal("0.00")
            operating_expenses = Decimal("0.00")
            excluded_inventory_purchase_expenses = Decimal("0.00")
            material_cogs = Decimal("0.00")

        incurred_lab_costs = await self._incurred_lab_costs(period, patient_id)

        lab_costs = quantize_money(
            as_decimal(
                await self.accounting.get_total_lab_payments(
                    start_marker,
                    end_marker,
                    patient_id=patient_id,
                )
            )
        )
        from backend.services.lab_service import LabService

        position_totals = await self.get_patient_position_totals(patient_id=patient_id)
        current_debt = position_totals["gross_receivables"]
        total_credit_balance = position_totals["patient_credit_liabilities"]
        net_patient_position = position_totals["net_position"]
        lab_summary = await LabService(self.db, self.tenant_id).get_lab_payable_and_credit(
            patient_id=patient_id
        )
        lab_debt = lab_summary["net_payable"]
        period_balance = quantize_money(net_invoiced - collected)
        total_deductions = quantize_money(
            doctor_due + staff_due + expenses + lab_costs
        )
        net_operational_result = quantize_money(collected - total_deductions)
        cash_net_movement = quantize_money(collected - salaries_paid - expenses - lab_costs)
        total_accrual_costs = quantize_money(
            doctor_due
            + staff_due
            + operating_expenses
            + incurred_lab_costs
            + material_cogs
        )
        accrual_net_result = quantize_money(net_invoiced - total_accrual_costs)

        def money(value: Decimal | int | float) -> float:
            return float(quantize_money(as_decimal(value)))

        reconciliation_gaps: list[Dict[str, Any]] = []
        if cogs_info["unknown_cost_count"] > 0:
            reconciliation_gaps.append(
                {
                    "code": "unknown_historical_material_costs",
                    "severity": "incomplete",
                    "count": cogs_info["unknown_cost_count"],
                    "legacy_unknown_ratio_count": cogs_info["legacy_unknown_ratio_count"],
                    "missing_unit_cost_snapshot_count": cogs_info[
                        "missing_unit_cost_snapshot_count"
                    ],
                    "quantity_affected": str(cogs_info["unknown_quantity_total"]),
                    "message": (
                        "Some historical stock consumption movements lack verified unit cost "
                        "snapshots or have unknown legacy packaging ratios and were not estimated."
                    ),
                }
            )
        if expense_breakdown["provisional_unverified_purchase_count"] > 0:
            reconciliation_gaps.append(
                {
                    "code": "provisional_purchase_missing_movement_evidence",
                    "severity": "incomplete",
                    "count": expense_breakdown["provisional_unverified_purchase_count"],
                    "amount": money(
                        expense_breakdown["provisional_unverified_purchase_total"]
                    ),
                    "message": (
                        "Stock purchase expense rows without batch/quantity notes matched "
                        "a unique material but lack authoritative PURCHASE stock movement "
                        "evidence; excluded provisionally and flagged incomplete."
                    ),
                }
            )
        unmatched_only_count = (
            expense_breakdown["unlinked_stock_expense_count"]
            - expense_breakdown["ambiguous_or_reused_stock_expense_count"]
        )
        if unmatched_only_count > 0:
            unmatched_only_total = quantize_money(
                expense_breakdown["unlinked_stock_expense_total"]
                - expense_breakdown["ambiguous_or_reused_stock_expense_total"]
            )
            reconciliation_gaps.append(
                {
                    "code": "unlinked_inventory_purchase_expense",
                    "severity": "incomplete",
                    "count": unmatched_only_count,
                    "amount": money(unmatched_only_total),
                    "message": (
                        "Inventory-category expense rows could not be reliably matched to "
                        "authoritative PURCHASE stock movements and were conservatively "
                        "retained in operating expenses."
                    ),
                }
            )
        if expense_breakdown["ambiguous_or_reused_stock_expense_count"] > 0:
            reconciliation_gaps.append(
                {
                    "code": "ambiguous_or_duplicate_stock_purchase_expense",
                    "severity": "incomplete",
                    "count": expense_breakdown[
                        "ambiguous_or_reused_stock_expense_count"
                    ],
                    "amount": money(
                        expense_breakdown["ambiguous_or_reused_stock_expense_total"]
                    ),
                    "message": (
                        "Multiple inventory-category expense rows competed for the same "
                        "PURCHASE stock movement evidence and could not be uniquely paired; "
                        "conservatively retained in operating expenses."
                    ),
                }
            )
        if expense_breakdown["legacy_lab_expense_count"] > 0:
            reconciliation_gaps.append(
                {
                    "code": "legacy_laboratory_category_expense",
                    "severity": "incomplete",
                    "count": expense_breakdown["legacy_lab_expense_count"],
                    "amount": money(expense_breakdown["legacy_lab_expense_total"]),
                    "message": (
                        "Legacy laboratory-category manual expenses may overlap with incurred "
                        "lab orders and require manual reconciliation."
                    ),
                }
            )
        if cogs_info["legacy_unknown_purchase_count"] > 0:
            reconciliation_gaps.append(
                {
                    "code": "legacy_unknown_purchase_movements",
                    "severity": "incomplete",
                    "count": cogs_info["legacy_unknown_purchase_count"],
                    "message": (
                        "Legacy inventory purchase movements have unknown packaging ratios or "
                        "missing cost snapshots and limit historical cost reconciliation."
                    ),
                }
            )

        has_reconciliation_gaps = bool(reconciliation_gaps)
        result_status = "verified" if not has_reconciliation_gaps else "incomplete"

        return {
            "definition_version": FINANCE_DEFINITION_VERSION,
            "currency": FINANCE_CURRENCY,
            "currency_source": "product_default",
            "period": period.metadata(),
            "metric_definitions": METRIC_DEFINITIONS,
            "legacy_aliases": {
                "net_profit": "net_operational_result",
                "income.total_revenue": "net_invoiced",
                "income.outstanding": "current_patient_debt",
            },
            "cash_view": {
                "external_collections_net": money(collected),
                "salaries_paid": money(salaries_paid),
                "lab_payments": money(lab_costs),
                "expenses": money(expenses),
                "net_cash_movement": money(cash_net_movement),
            },
            "accrual_view": {
                "gross_production": money(gross_production),
                "discounts": money(discounts),
                "net_production": money(net_invoiced),
                "doctor_dues_accrued": money(doctor_due),
                "staff_dues_accrued": money(staff_due),
                "expenses": money(operating_expenses),
                "operating_expenses": money(operating_expenses),
                "incurred_lab_costs": money(incurred_lab_costs),
                "material_cogs": money(material_cogs),
                "excluded_inventory_purchase_expenses": money(
                    excluded_inventory_purchase_expenses
                ),
                "total_accrual_costs": money(total_accrual_costs),
                "net_accrual_result": money(accrual_net_result),
                "result_status": result_status,
                "is_verified": not has_reconciliation_gaps,
                "is_estimated_or_incomplete": has_reconciliation_gaps,
                "material_cost_completeness": cogs_info["material_cost_completeness"],
                "unknown_cost_count": cogs_info["unknown_cost_count"],
                "unknown_historical_costs": {
                    "count": cogs_info["unknown_cost_count"],
                    "legacy_unknown_ratio_count": cogs_info["legacy_unknown_ratio_count"],
                    "missing_unit_cost_snapshot_count": cogs_info[
                        "missing_unit_cost_snapshot_count"
                    ],
                    "legacy_unknown_purchase_count": cogs_info[
                        "legacy_unknown_purchase_count"
                    ],
                    "quantity_affected": str(cogs_info["unknown_quantity_total"]),
                },
                "purchase_linkage": {
                    "excluded_purchase_count": expense_breakdown["excluded_purchase_count"],
                    "excluded_purchase_total": money(excluded_inventory_purchase_expenses),
                    "verified_purchase_count": expense_breakdown["verified_purchase_count"],
                    "verified_purchase_total": money(
                        expense_breakdown["verified_purchase_total"]
                    ),
                    "batch_linked_count": expense_breakdown["batch_linked_count"],
                    "material_linked_count": expense_breakdown["material_linked_count"],
                    "provisional_unverified_purchase_count": expense_breakdown[
                        "provisional_unverified_purchase_count"
                    ],
                    "provisional_unverified_purchase_total": money(
                        expense_breakdown["provisional_unverified_purchase_total"]
                    ),
                    "unlinked_stock_expense_count": expense_breakdown[
                        "unlinked_stock_expense_count"
                    ],
                    "unlinked_stock_expense_total": money(
                        expense_breakdown["unlinked_stock_expense_total"]
                    ),
                    "ambiguous_or_reused_stock_expense_count": expense_breakdown[
                        "ambiguous_or_reused_stock_expense_count"
                    ],
                    "ambiguous_or_reused_stock_expense_total": money(
                        expense_breakdown["ambiguous_or_reused_stock_expense_total"]
                    ),
                    "legacy_lab_expense_count": expense_breakdown[
                        "legacy_lab_expense_count"
                    ],
                    "legacy_lab_expense_total": money(
                        expense_breakdown["legacy_lab_expense_total"]
                    ),
                },
                "reconciliation_gaps": reconciliation_gaps,
                "has_reconciliation_gaps": has_reconciliation_gaps,
            },
            "income": {
                "total_revenue": money(net_invoiced),
                "gross_revenue": money(gross_production),
                "total_discounts": money(discounts),
                "net_revenue": money(net_invoiced),
                "total_collected": money(collected),
                "outstanding": money(current_debt),
                "all_time_outstanding": money(current_debt),
                "gross_receivables": money(current_debt),
                "total_credit_balance": money(total_credit_balance),
                "patient_credit_liabilities": money(total_credit_balance),
                "net_patient_position": money(net_patient_position),
                "period_balance": money(period_balance),
                "total_appointments": valid_appointments,
                "treatment_count": treatment_count,
                "unique_patients": unique_patients,
            },
            "deductions": {
                "doctor_dues": {
                    "total": money(doctor_due),
                    "details": doctor_details,
                },
                "staff_dues": {
                    "total": money(staff_due),
                    "details": staff_details,
                },
                # Cash actually disbursed in the period vs. theoretical accrual.
                "salaries_paid": money(salaries_paid),
                "total_salaries": money(salaries_paid),
                "accrued_salaries": money(staff_due),
                "lab_costs": money(lab_costs),
                "expenses": money(expenses),
                "total_deductions": money(total_deductions),
            },
            "obligations": {
                "lab_debt": money(lab_debt),
                "lab_gross_payable": money(lab_summary["gross_payable"]),
                "lab_supplier_credit": money(lab_summary["supplier_credit"]),
                "lab_net_payable": money(lab_debt),
            },
            "net_operational_result": money(net_operational_result),
            # Compatibility alias retained while older Finance consumers migrate.
            "net_profit": money(net_operational_result),
        }


class CompensationSettingsService:
    """Atomic compensation configuration writes."""

    ALLOWED_FIELDS = {
        "commission_percent",
        "fixed_salary",
        "per_appointment_fee",
        "hire_date",
    }

    def __init__(self, db: AsyncSession, tenant_id: int) -> None:
        self.db = db
        self.tenant_id = tenant_id

    async def patch_settings(
        self,
        user_id: int,
        current_user: models.User,
        updates: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        unknown = set(updates) - self.ALLOWED_FIELDS
        if unknown:
            raise ValueError(f"Unsupported compensation fields: {sorted(unknown)}")
        if not updates:
            raise ValueError("At least one compensation field is required")

        user = (
            await self.db.execute(
                select(models.User)
                .where(
                    models.User.id == user_id,
                    models.User.tenant_id == self.tenant_id,
                )
                .with_for_update()
            )
        ).scalar_one_or_none()
        if user is None:
            return None

        old_values: Dict[str, Any] = {}
        new_values: Dict[str, Any] = {}
        for field_name, value in updates.items():
            old_values[field_name] = getattr(user, field_name)
            setattr(user, field_name, value)
            new_values[field_name] = value

        log_admin_action(
            self.db,
            current_user,
            "update",
            "compensation_settings",
            target_user_id=user_id,
            old_value=old_values,
            new_value=new_values,
        )

        result = {
            "user_id": user.id,
            "commission_percent": float(as_decimal(user.commission_percent)),
            "fixed_salary": float(as_decimal(user.fixed_salary)),
            "per_appointment_fee": float(as_decimal(user.per_appointment_fee)),
            "hire_date": user.hire_date.isoformat() if user.hire_date else None,
            "updated_fields": sorted(updates.keys()),
        }

        try:
            await self.db.commit()
        except Exception:
            await self.db.rollback()
            raise

        return result
