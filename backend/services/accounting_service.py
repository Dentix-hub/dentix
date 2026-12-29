"""Unified Finance V2 accounting service.

Consolidates legacy, period/timezone, pre-hire proration, legacy-row
compatibility, and Decimal-safety layers into a single authoritative class:
- PostgreSQL NUMERIC compensation fields are normalized through
  ``_NumericSafeUserProxy`` and Decimal-safe helpers.
- Cancelled lab orders are always excluded via ``_active_lab_order_filter()``.
- Historical rows with NULL event-level ``tenant_id`` remain tenant-scoped
  through their tenant-owned ``Patient`` relationship.
- Compensation never accrues before ``hire_date`` (or clinic creation date).
"""

from __future__ import annotations

from calendar import monthrange
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend import models
from backend.core.money import as_decimal, quantize_money
from backend.core.permissions import DOCTOR_ROLES
from backend.services.cache_service import invalidate_dashboard_cache
from backend.services.patient_account_adjustment_service import (
    PatientAccountAdjustmentService,
    active_adjustment_filter,
    apply_doctor_cash_adjustments,
    cash_delta_amount_expr,
    general_discount_amount_expr,
    patient_has_period_adjustment_expr,
    query_adjustment_summary_totals,
    query_doctor_general_discounts,
)
from backend.services.patient_identity_service import (
    build_patient_account_filter_clauses,
    parse_clinic_file_number_filter,
)
from backend.services.tenant_time_service import get_tenant_timezone
from backend.utils.audit_logger import log_admin_action
from backend.utils.tenant_time import (
    resolve_timezone,
    tenant_day_utc_bounds_naive,
    tenant_local_date,
)

PAYROLL_ELIGIBLE_ROLES: tuple[str, ...] = (
    "receptionist",
    "nurse",
    "assistant",
    "accountant",
    "manager",
)


def _iter_year_months(local_start: date, local_end: date) -> list[str]:
    """Return inclusive ``YYYY-MM`` month labels covering ``[local_start, local_end]``."""
    months: list[str] = []
    year, month = local_start.year, local_start.month
    end_ym = (local_end.year, local_end.month)
    while (year, month) <= end_ym:
        months.append(f"{year:04d}-{month:02d}")
        if month == 12:
            year += 1
            month = 1
        else:
            month += 1
    return months


async def get_closed_period_payment_windows(
    db: AsyncSession,
    tenant_id: int,
    *,
    timezone_name: str,
    local_start: date,
    local_end: date,
) -> list[tuple[datetime, datetime, datetime]]:
    """Return ``(month_utc_start, month_utc_end_exclusive, closed_at)`` for closed locks in range."""
    months = _iter_year_months(local_start, local_end)
    if not months:
        return []
    locks = (
        await db.execute(
            select(
                models.CommissionPeriodLock.period_month,
                models.CommissionPeriodLock.closed_at,
            ).where(
                models.CommissionPeriodLock.tenant_id == tenant_id,
                models.CommissionPeriodLock.is_closed.is_(True),
                models.CommissionPeriodLock.period_month.in_(months),
            )
        )
    ).all()
    windows: list[tuple[datetime, datetime, datetime]] = []
    for period_month, closed_at in locks:
        if not period_month or closed_at is None:
            continue
        try:
            year_str, month_str = str(period_month).split("-", 1)
            year, month = int(year_str), int(month_str)
            first_day = date(year, month, 1)
            last_day = date(year, month, monthrange(year, month)[1])
        except (TypeError, ValueError):
            continue
        month_utc_start, _ = tenant_day_utc_bounds_naive(
            timezone_name,
            local_date=first_day,
        )
        _, month_utc_end_exclusive = tenant_day_utc_bounds_naive(
            timezone_name,
            local_date=last_day,
        )
        windows.append((month_utc_start, month_utc_end_exclusive, closed_at))
    return windows


async def build_period_active_payment_predicate(
    db: AsyncSession,
    tenant_id: int,
    *,
    timezone_name: str,
    local_start: date,
    local_end: date,
):
    """Preserve closed-period as-of payments while excluding open-period voids.

    Payments voided *after* a period's ``CommissionPeriodLock.closed_at`` remain
    counted inside that closed month's historical as-of view. Payments voided
    *before or at* period close, open-period voids, and legacy voided rows with
    ``voided_at IS NULL`` are excluded.
    """
    windows = await get_closed_period_payment_windows(
        db,
        tenant_id,
        timezone_name=timezone_name,
        local_start=local_start,
        local_end=local_end,
    )
    if not windows:
        return models.Payment.is_voided.is_(False)
    return or_(
        models.Payment.is_voided.is_(False),
        *[
            and_(
                models.Payment.is_voided.is_(True),
                models.Payment.date >= month_utc_start,
                models.Payment.date < month_utc_end_exclusive,
                models.Payment.voided_at.isnot(None),
                models.Payment.voided_at > closed_at,
            )
            for month_utc_start, month_utc_end_exclusive, closed_at in windows
        ],
    )


class _NumericSafeUserProxy:
    """Forward a User while exposing legacy compensation fields as floats."""

    def __init__(self, user: models.User):
        self._user = user

    def __getattr__(self, name):
        return getattr(self._user, name)

    @property
    def commission_percent(self) -> float:
        return float(as_decimal(self._user.commission_percent))

    @property
    def fixed_salary(self) -> float:
        return float(as_decimal(self._user.fixed_salary))

    @property
    def per_appointment_fee(self) -> float:
        return float(as_decimal(self._user.per_appointment_fee))


class AccountingService:
    """Unified, tenant-safe, Decimal-safe, hire-date-aware accounting service."""

    @staticmethod
    def _active_lab_order_filter():
        """Exclude cancelled lab orders while preserving legacy rows with NULL status."""
        return (models.LabOrder.status.is_(None)) | (models.LabOrder.status != "cancelled")

    @staticmethod
    def _coerce_date(value):
        if value and isinstance(value, str):
            return datetime.strptime(value, "%Y-%m-%d").date()
        return value

    def __init__(self, db: AsyncSession, tenant_id: int):
        self.db = db
        self.tenant_id = tenant_id

    def parse_date_range(
        self, start_date: str, end_date: str
    ) -> tuple[datetime, datetime]:
        """Parse and validate date range strings."""
        start = datetime.strptime(start_date, "%Y-%m-%d")
        end = datetime.strptime(end_date, "%Y-%m-%d").replace(
            hour=23, minute=59, second=59
        )
        return start, end

    @staticmethod
    def _looks_like_local_marker(start: datetime, end: datetime) -> bool:
        return (
            start.hour == 0 and start.minute == 0 and start.second == 0 and start.microsecond == 0
            and end.hour == 23 and end.minute == 59 and end.second == 59 and end.microsecond == 0
        )

    async def _normalize_utc_range(
        self, start: datetime, end: datetime
    ) -> tuple[datetime, datetime]:
        """Convert parser-produced tenant-local dates into inclusive UTC-naive bounds."""
        if not self._looks_like_local_marker(start, end):
            return start, end
        timezone_name = await get_tenant_timezone(self.db, self.tenant_id)
        utc_start, _ = tenant_day_utc_bounds_naive(timezone_name, local_date=start.date())
        _, utc_end_exclusive = tenant_day_utc_bounds_naive(timezone_name, local_date=end.date())
        return utc_start, utc_end_exclusive - timedelta(microseconds=1)

    async def _local_dates_for_range(
        self, start: datetime, end: datetime
    ) -> tuple[date, date]:
        if self._looks_like_local_marker(start, end):
            return start.date(), end.date()
        timezone_name = await get_tenant_timezone(self.db, self.tenant_id)
        tz = resolve_timezone(timezone_name)
        s = start.replace(tzinfo=timezone.utc).astimezone(tz).date()
        e = end.replace(tzinfo=timezone.utc).astimezone(tz).date()
        return s, e

    async def _tenant_created_date(self):
        """Clinic creation date, the earliest possible compensation boundary."""
        if not hasattr(self, "_tenant_created_date_cache"):
            created_at = (
                await self.db.execute(
                    select(models.Tenant.created_at).where(
                        models.Tenant.id == self.tenant_id
                    )
                )
            ).scalar_one_or_none()
            if isinstance(created_at, datetime):
                created_at = created_at.date()
            self._tenant_created_date_cache = self._coerce_date(created_at)
        return self._tenant_created_date_cache

    async def _period_fixed_amount_for_user(
        self,
        monthly_amount: float,
        start: datetime,
        end: datetime,
        hire_date,
    ) -> float:
        monthly = float(monthly_amount or 0.0)
        if monthly <= 0:
            return 0.0

        start_date, end_date = await self._local_dates_for_range(start, end)
        if end_date < start_date:
            return 0.0

        hire_date = self._coerce_date(hire_date)
        tenant_created_date = await self._tenant_created_date()
        effective_start = max(
            start_date,
            hire_date or tenant_created_date or start_date,
        )
        if effective_start > end_date:
            return 0.0
        start_date = effective_start

        total = 0.0
        cursor = start_date
        while cursor <= end_date:
            days_in_month = monthrange(cursor.year, cursor.month)[1]
            segment_end = min(
                date(cursor.year, cursor.month, days_in_month),
                end_date,
            )
            days_in_segment = (segment_end - cursor).days + 1
            total += monthly * (days_in_segment / days_in_month)
            cursor = segment_end + timedelta(days=1)
        return round(total, 2)

    async def _hire_dates(self, user_ids: List[int]) -> Dict[int, Any]:
        if not user_ids:
            return {}
        rows = (
            await self.db.execute(
                select(models.User.id, models.User.hire_date).where(
                    models.User.tenant_id == self.tenant_id,
                    models.User.id.in_(user_ids),
                )
            )
        ).all()
        return {user_id: hire_date for user_id, hire_date in rows}

    async def get_relevant_users(self, roles: List[str] = None) -> List[Any]:
        """Get all users with specified roles wrapped for safe float/Decimal math."""
        if roles is None:
            roles = DOCTOR_ROLES
        stmt = select(models.User).where(
            models.User.tenant_id == self.tenant_id,
            models.User.role.in_(roles),
        )
        result = await self.db.execute(stmt)
        return [_NumericSafeUserProxy(user) for user in result.scalars().all()]

    async def get_treatment_stats_by_doctor(
        self,
        start: datetime,
        end: datetime,
        doctor_ids: List[int],
        patient_id: Optional[int] = None,
    ) -> Dict[int, Dict[str, Any]]:
        start, end = await self._normalize_utc_range(start, end)
        stmt = (
            select(
                models.Treatment.doctor_id,
                func.count(models.Treatment.id).label("treatment_count"),
                func.sum(models.Treatment.cost).label("gross_cost"),
                func.sum(models.Treatment.discount).label("total_discount"),
                func.sum(models.Treatment.cost - models.Treatment.discount).label("revenue"),
            )
            .join(models.Patient, models.Treatment.patient_id == models.Patient.id)
            .where(
                models.Patient.tenant_id == self.tenant_id,
                models.Patient.is_deleted == False,  # noqa: E712
                models.Treatment.is_deleted == False,  # noqa: E712
                models.Treatment.date >= start,
                models.Treatment.date <= end,
            )
        )
        if doctor_ids:
            stmt = stmt.where(models.Treatment.doctor_id.in_(doctor_ids))
        if patient_id:
            stmt = stmt.where(models.Treatment.patient_id == patient_id)
        rows = (await self.db.execute(stmt.group_by(models.Treatment.doctor_id))).all()
        stats = {
            row.doctor_id: {
                "treatment_count": int(row.treatment_count or 0),
                "gross_cost": float(row.gross_cost or 0.0),
                "total_discount": float(row.total_discount or 0.0),
                "revenue": float(row.revenue or 0.0),
            }
            for row in rows
        }
        doc_discounts = await query_doctor_general_discounts(
            self.db,
            self.tenant_id,
            start,
            end,
            doctor_ids,
            patient_id=patient_id,
        )
        for doc_id, disc in doc_discounts.items():
            disc_f = float(disc)
            entry = stats.setdefault(
                doc_id,
                {
                    "treatment_count": 0,
                    "gross_cost": 0.0,
                    "total_discount": 0.0,
                    "revenue": 0.0,
                },
            )
            entry["total_discount"] += disc_f
            entry["revenue"] -= disc_f
        return stats

    async def get_lab_costs_by_doctor(
        self,
        start: datetime,
        end: datetime,
        doctor_ids: List[int],
        patient_id: Optional[int] = None,
    ) -> Dict[int, float]:
        """Return patient-owned lab costs, including legacy NULL event tenant IDs."""
        start, end = await self._normalize_utc_range(start, end)
        stmt = (
            select(
                models.LabOrder.doctor_id,
                func.sum(models.LabOrder.cost).label("lab_cost"),
            )
            .join(models.Patient, models.LabOrder.patient_id == models.Patient.id)
            .where(
                models.Patient.tenant_id == self.tenant_id,
                models.Patient.is_deleted == False,  # noqa: E712
                models.LabOrder.order_date >= start,
                models.LabOrder.order_date <= end,
                self._active_lab_order_filter(),
            )
        )
        if doctor_ids:
            stmt = stmt.where(models.LabOrder.doctor_id.in_(doctor_ids))
        if patient_id:
            stmt = stmt.where(models.LabOrder.patient_id == patient_id)
        rows = (
            await self.db.execute(stmt.group_by(models.LabOrder.doctor_id))
        ).all()
        return {row[0]: float(row[1] or 0.0) for row in rows}

    async def get_total_income(
        self,
        start: datetime,
        end: datetime,
        patient_id: Optional[int] = None,
    ) -> float:
        start, end = await self._normalize_utc_range(start, end)
        stmt = (
            select(func.sum(models.Treatment.cost - models.Treatment.discount))
            .join(models.Patient, models.Treatment.patient_id == models.Patient.id)
            .where(
                models.Patient.tenant_id == self.tenant_id,
                models.Patient.is_deleted == False,  # noqa: E712
                models.Treatment.is_deleted == False,  # noqa: E712
                models.Treatment.date >= start,
                models.Treatment.date <= end,
            )
        )
        if patient_id:
            stmt = stmt.where(models.Treatment.patient_id == patient_id)
        adj = await query_adjustment_summary_totals(
            self.db,
            self.tenant_id,
            patient_id=patient_id,
            start=start,
            end=end,
        )
        return float((await self.db.execute(stmt)).scalar() or 0.0) - float(
            adj["general_discounts"]
        )

    async def get_total_collected(
        self,
        start: datetime,
        end: datetime,
        patient_id: Optional[int] = None,
    ) -> float:
        local_start, local_end = await self._local_dates_for_range(start, end)
        timezone_name = await get_tenant_timezone(self.db, self.tenant_id)
        active_payment_predicate = await build_period_active_payment_predicate(
            self.db,
            self.tenant_id,
            timezone_name=timezone_name,
            local_start=local_start,
            local_end=local_end,
        )
        start, end = await self._normalize_utc_range(start, end)
        stmt = (
            select(func.sum(models.Payment.amount))
            .join(models.Patient, models.Payment.patient_id == models.Patient.id)
            .where(
                models.Patient.tenant_id == self.tenant_id,
                active_payment_predicate,
                models.Payment.date >= start,
                models.Payment.date <= end,
            )
        )
        if patient_id:
            stmt = stmt.where(
                models.Patient.is_deleted == False,  # noqa: E712
                models.Payment.patient_id == patient_id,
            )
        adj = await query_adjustment_summary_totals(
            self.db,
            self.tenant_id,
            patient_id=patient_id,
            start=start,
            end=end,
            include_archived_patients=(patient_id is None),
        )
        delta = adj["external_cash_delta"] if patient_id is None else adj["cash_delta"]
        return float(quantize_money(as_decimal((await self.db.execute(stmt)).scalar()) + delta))

    async def get_total_expenses(self, start: datetime, end: datetime) -> float:
        start_date, end_date = await self._local_dates_for_range(start, end)
        stmt = select(func.sum(models.Expense.cost)).where(
            models.Expense.tenant_id == self.tenant_id,
            models.Expense.date >= start_date,
            models.Expense.date <= end_date,
        )
        return float((await self.db.execute(stmt)).scalar() or 0.0)

    async def get_total_lab_costs(
        self,
        start: datetime,
        end: datetime,
        patient_id: Optional[int] = None,
    ) -> float:
        """Return lab costs by patient ownership rather than event tenant marker."""
        start, end = await self._normalize_utc_range(start, end)
        stmt = (
            select(func.sum(models.LabOrder.cost))
            .join(models.Patient, models.LabOrder.patient_id == models.Patient.id)
            .where(
                models.Patient.tenant_id == self.tenant_id,
                models.Patient.is_deleted == False,  # noqa: E712
                models.LabOrder.order_date >= start,
                models.LabOrder.order_date <= end,
                self._active_lab_order_filter(),
            )
        )
        if patient_id:
            stmt = stmt.where(models.LabOrder.patient_id == patient_id)
        return float((await self.db.execute(stmt)).scalar() or 0.0)

    async def get_total_lab_payments(
        self,
        start: datetime,
        end: datetime,
        patient_id: Optional[int] = None,
    ) -> float:
        """Calculate total lab payments in date range (cash-basis expenses)."""
        start, end = await self._normalize_utc_range(start, end)
        if patient_id:
            stmt = (
                select(func.sum(models.LabPayment.amount))
                .join(models.LabOrder, models.LabPayment.lab_order_id == models.LabOrder.id)
                .join(models.Patient, models.LabOrder.patient_id == models.Patient.id)
                .where(
                    models.LabPayment.tenant_id == self.tenant_id,
                    models.LabOrder.tenant_id == self.tenant_id,
                    models.Patient.tenant_id == self.tenant_id,
                    models.Patient.is_deleted == False,  # noqa: E712
                    models.LabOrder.patient_id == patient_id,
                    models.LabPayment.date >= start,
                    models.LabPayment.date <= end,
                )
            )
        else:
            stmt = select(func.sum(models.LabPayment.amount)).where(
                models.LabPayment.tenant_id == self.tenant_id,
                models.LabPayment.date >= start,
                models.LabPayment.date <= end,
            )
        return float((await self.db.execute(stmt)).scalar() or 0.0)

    async def _posted_commissions(self, start, end, patient_id):
        """Read signed entitlements without recalculating historical policy rates."""
        first, last = await self._local_dates_for_range(start, end)
        policy = models.DoctorCompensationPolicy
        posting = models.DoctorCommissionPosting
        rows = await self.db.execute(
            select(policy.doctor_id, policy.effective_from, policy.effective_to).where(
                policy.tenant_id == self.tenant_id,
                policy.effective_from <= last,
                or_(policy.effective_to.is_(None), policy.effective_to >= first),
            ).order_by(policy.doctor_id, policy.effective_from)
        )
        coverage = defaultdict(list)
        for doctor, lower, upper in rows:
            coverage[doctor].append((max(first, lower), min(last, upper or last)))

        query = select(
            posting.doctor_id, posting.posting_period, posting.basis_date, posting.delta_amount,
        ).where(
            posting.tenant_id == self.tenant_id,
            posting.status == "posted",
            posting.model != "fixed_salary",
            posting.posting_period.between(first.strftime("%Y-%m"), last.strftime("%Y-%m")),
        )
        if patient_id is not None:
            query = query.join(models.Treatment, and_(
                models.Treatment.id == posting.treatment_id,
                models.Treatment.tenant_id == self.tenant_id,
            )).where(models.Treatment.patient_id == patient_id)

        totals = dict.fromkeys(coverage, Decimal("0"))
        for doctor, month, basis, delta in await self.db.execute(query):
            # A correction forwarded out of a locked month belongs to the
            # open posting period. Never move it back to the original month.
            if basis.strftime("%Y-%m") == month:
                if not first <= basis <= last:
                    continue
            elif not first <= date.fromisoformat(month + "-01") <= last:
                continue
            totals[doctor] = totals.get(doctor, Decimal("0")) + as_decimal(delta)

        # Preserve the old computation only for dates outside explicit policies.
        # Group identical gaps across providers to avoid repeating the same query.
        gaps = defaultdict(set)
        for doctor, intervals in coverage.items():
            cursor = first
            for lower, upper in intervals:
                if lower > cursor:
                    gaps[(cursor, lower - timedelta(days=1))].add(doctor)
                cursor = max(cursor, upper + timedelta(days=1))
            if cursor <= last:
                gaps[(cursor, last)].add(doctor)
        for (lower, upper), doctors in gaps.items():
            bounds = self.parse_date_range(lower.isoformat(), upper.isoformat())
            for row in await self._legacy_doctor_analytics(*bounds, patient_id):
                if row["doctor_id"] in doctors:
                    totals[row["doctor_id"]] += as_decimal(row["commission_amount"])
        return totals

    async def get_doctor_revenue_analytics(
        self, start: datetime, end: datetime, patient_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        totals = await self._posted_commissions(start, end, patient_id)
        rows = await self._legacy_doctor_analytics(start, end, patient_id)
        for row in rows:
            doctor = row["doctor_id"]
            if doctor in totals:
                amount = quantize_money(totals[doctor])
                row["commission_source"] = "postings"
                row["commission_amount"] = float(amount)
                row["total_due"] = float(quantize_money(amount + as_decimal(row["fixed_salary_period"])))
        return rows

    async def _legacy_doctor_analytics(
        self,
        start: datetime,
        end: datetime,
        patient_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """Attribute every period payment once to actual providers with hire-date clamping."""
        original_start, original_end = start, end
        start, end = await self._normalize_utc_range(start, end)
        users = await self.get_relevant_users(DOCTOR_ROLES + ["admin", "super_admin"])
        user_ids = [user.id for user in users]

        stats_map = await self.get_treatment_stats_by_doctor(
            start, end, user_ids, patient_id
        )
        lab_map = await self.get_lab_costs_by_doctor(
            start, end, user_ids, patient_id
        )
        hire_dates = await self._hire_dates(user_ids)

        allocation_stmt = (
            select(
                models.Treatment.doctor_id,
                models.Treatment.patient_id,
                func.sum(models.Treatment.cost - models.Treatment.discount).label("net"),
            )
            .join(models.Patient, models.Treatment.patient_id == models.Patient.id)
            .where(
                models.Patient.tenant_id == self.tenant_id,
                models.Patient.is_deleted == False,  # noqa: E712
                models.Treatment.is_deleted == False,  # noqa: E712
                models.Treatment.doctor_id.in_(user_ids),
            )
        )
        if patient_id:
            allocation_stmt = allocation_stmt.where(
                models.Treatment.patient_id == patient_id
            )
        allocation_rows = (
            await self.db.execute(
                allocation_stmt.group_by(
                    models.Treatment.doctor_id,
                    models.Treatment.patient_id,
                )
            )
        ).all()

        doctor_patient_net: Dict[int, Dict[int, float]] = defaultdict(dict)
        patient_total_net: Dict[int, float] = defaultdict(float)
        for doctor_id, pat_id, net in allocation_rows:
            value = max(0.0, float(net or 0.0))
            doctor_patient_net[doctor_id][pat_id] = value
            patient_total_net[pat_id] += value

        local_start, local_end = await self._local_dates_for_range(
            original_start, original_end
        )
        timezone_name = await get_tenant_timezone(self.db, self.tenant_id)
        active_payment_predicate = await build_period_active_payment_predicate(
            self.db,
            self.tenant_id,
            timezone_name=timezone_name,
            local_start=local_start,
            local_end=local_end,
        )
        payment_stmt = (
            select(
                models.Payment.doctor_id,
                models.Payment.patient_id,
                models.Payment.amount,
            )
            .join(models.Patient, models.Payment.patient_id == models.Patient.id)
            .where(
                models.Patient.tenant_id == self.tenant_id,
                models.Patient.is_deleted == False,  # noqa: E712
                active_payment_predicate,
                models.Payment.date >= start,
                models.Payment.date <= end,
            )
        )
        if patient_id:
            payment_stmt = payment_stmt.where(models.Payment.patient_id == patient_id)
        payments = (await self.db.execute(payment_stmt)).all()

        direct: Dict[int, float] = defaultdict(float)
        unassigned: Dict[int, float] = defaultdict(float)
        for doctor_id, pat_id, amount in payments:
            value = float(amount or 0.0)
            reliable_direct_attribution = (
                doctor_id in user_ids
                and doctor_patient_net.get(doctor_id, {}).get(pat_id, 0.0) > 0
            )
            if reliable_direct_attribution:
                direct[doctor_id] += value
            else:
                unassigned[pat_id] += value

        await apply_doctor_cash_adjustments(
            self.db,
            self.tenant_id,
            start,
            end,
            user_ids,
            direct,
            unassigned,
            patient_id=patient_id,
        )

        allocated: Dict[int, float] = defaultdict(float)
        for pat_id, amount in unassigned.items():
            denominator = patient_total_net.get(pat_id, 0.0)
            if denominator <= 0:
                continue
            for doctor_id in user_ids:
                basis = doctor_patient_net.get(doctor_id, {}).get(pat_id, 0.0)
                if basis > 0:
                    allocated[doctor_id] += amount * (basis / denominator)

        result: List[Dict[str, Any]] = []
        for user in users:
            doctor_id = user.id
            stats = stats_map.get(
                doctor_id,
                {
                    "treatment_count": 0,
                    "gross_cost": 0.0,
                    "total_discount": 0.0,
                    "revenue": 0.0,
                },
            )
            lab_cost = float(lab_map.get(doctor_id, 0.0))
            collected = round(
                direct.get(doctor_id, 0.0) + allocated.get(doctor_id, 0.0),
                2,
            )
            production_cap = round(
                sum(
                    max(0.0, value)
                    for value in doctor_patient_net.get(doctor_id, {}).values()
                ),
                2,
            )
            # Patient overpayment is credit, never commissionable production.
            commissionable_collection = min(collected, production_cap)
            commission_percent = float(as_decimal(user.commission_percent))
            monthly_fixed = float(as_decimal(user.fixed_salary))
            fixed_period = await self._period_fixed_amount_for_user(
                monthly_fixed,
                original_start,
                original_end,
                hire_dates.get(doctor_id),
            )
            commission_base = max(0.0, commissionable_collection - lab_cost)
            commission_amount = round(
                commission_base * (commission_percent / 100.0),
                2,
            )
            result.append(
                {
                    "doctor_id": doctor_id,
                    "doctor_name": user.username,
                    "treatments": stats["treatment_count"],
                    "gross_cost": stats["gross_cost"],
                    "patient_discount": stats["total_discount"],
                    "revenue": stats["revenue"],
                    "collected": collected,
                    "lab_cost": lab_cost,
                    "net_revenue": stats["revenue"] - lab_cost,
                    "commission_base": commission_base,
                    "commission_percent": commission_percent,
                    "commission_amount": commission_amount,
                    "production_cap": production_cap,
                    "overpayment_credit": round(
                        max(0.0, collected - commissionable_collection),
                        2,
                    ),
                    "fixed_salary": monthly_fixed,
                    "fixed_salary_period": fixed_period,
                    "total_due": round(commission_amount + fixed_period, 2),
                }
            )
        return result

    async def calculate_doctor_dues(
        self,
        start: datetime,
        end: datetime,
        patient_id: Optional[int] = None,
    ) -> tuple[List[Dict[str, Any]], float]:
        rows = await self.get_doctor_revenue_analytics(start, end, patient_id)
        details = [
            {
                "id": r["doctor_id"],
                "name": r["doctor_name"],
                "revenue": r["revenue"],
                "collected": r["collected"],
                "lab_cost": r["lab_cost"],
                "net_revenue": r["net_revenue"],
                "commission_base": r["commission_base"],
                "commission_percent": r["commission_percent"],
                "commission_amount": r["commission_amount"],
                "commission_source": r.get("commission_source", "legacy"),
                "fixed_salary": r["fixed_salary"],
                "fixed_salary_period": r["fixed_salary_period"],
                "total_due": r["total_due"],
            }
            for r in rows
        ]
        return details, float(quantize_money(sum((as_decimal(r["total_due"]) for r in rows), Decimal("0"))))

    async def get_doctor_details_data(
        self,
        doctor_id: int,
        start: datetime,
        end: datetime,
    ) -> Optional[Dict[str, Any]]:
        """Single-pass, Decimal-safe doctor breakdown excluding cancelled lab orders."""
        doctor = (
            await self.db.execute(
                select(models.User).where(
                    models.User.id == doctor_id,
                    models.User.tenant_id == self.tenant_id,
                )
            )
        ).scalar_one_or_none()
        if not doctor:
            return None

        start_utc, end_utc = await self._normalize_utc_range(start, end)

        treatments = (
            await self.db.execute(
                select(models.Treatment, models.Patient.name)
                .join(models.Patient, models.Treatment.patient_id == models.Patient.id)
                .where(
                    models.Treatment.doctor_id == doctor_id,
                    models.Treatment.date >= start_utc,
                    models.Treatment.date <= end_utc,
                    models.Patient.tenant_id == self.tenant_id,
                    models.Patient.is_deleted == False,  # noqa: E712
                    models.Treatment.is_deleted == False,  # noqa: E712
                )
                .order_by(models.Treatment.date.desc())
            )
        ).all()

        lab_orders = (
            await self.db.execute(
                select(models.LabOrder, models.Patient.name)
                .join(models.Patient, models.LabOrder.patient_id == models.Patient.id)
                .where(
                    models.LabOrder.doctor_id == doctor_id,
                    models.LabOrder.order_date >= start_utc,
                    models.LabOrder.order_date <= end_utc,
                    models.Patient.tenant_id == self.tenant_id,
                    models.Patient.is_deleted == False,  # noqa: E712
                    self._active_lab_order_filter(),
                )
                .order_by(models.LabOrder.order_date.desc())
            )
        ).all()

        analytics = await self.get_doctor_revenue_analytics(start, end)
        stat = next(
            (row for row in analytics if row.get("doctor_id") == doctor_id),
            None,
        )

        total_revenue = float(stat.get("revenue") or 0.0) if stat else 0.0
        total_collected = float(stat.get("collected") or 0.0) if stat else 0.0
        total_lab_cost = float(stat.get("lab_cost") or 0.0) if stat else 0.0
        commission_percent = float(as_decimal(doctor.commission_percent))
        fixed_salary = float(as_decimal(doctor.fixed_salary))
        fixed_salary_period = (
            float(stat.get("fixed_salary_period") or 0.0) if stat else 0.0
        )
        commission_base = (
            float(stat.get("commission_base") or 0.0)
            if stat
            else max(0.0, total_collected - total_lab_cost)
        )
        commission_amount = (
            float(stat.get("commission_amount") or 0.0)
            if stat
            else float(
                quantize_money(
                    as_decimal(commission_base)
                    * as_decimal(commission_percent)
                    / as_decimal(100)
                )
            )
        )
        total_due = (
            float(stat.get("total_due") or 0.0)
            if stat
            else float(
                quantize_money(as_decimal(commission_amount) + as_decimal(fixed_salary_period))
            )
        )

        return {
            "doctor_id": doctor.id,
            "doctor_name": doctor.username,
            "commission_percent": commission_percent,
            "fixed_salary": fixed_salary,
            "fixed_salary_period": fixed_salary_period,
            "revenue": total_revenue,
            "total_revenue": total_revenue,
            "collected": total_collected,
            "total_collected": total_collected,
            "lab_cost": total_lab_cost,
            "total_lab_cost": total_lab_cost,
            "net_revenue": (
                float(stat.get("net_revenue") or 0.0)
                if stat
                else total_revenue - total_lab_cost
            ),
            "commission_base": commission_base,
            "commission_amount": commission_amount,
            "commission_source": stat.get("commission_source", "legacy") if stat else "legacy",
            "total_due": total_due,
            "treatments": [
                {
                    "id": treatment.id,
                    "date": treatment.date,
                    "procedure": treatment.procedure,
                    "cost": treatment.cost,
                    "discount": treatment.discount,
                    "net": as_decimal(treatment.cost) - as_decimal(treatment.discount),
                    "patient_id": treatment.patient_id,
                    "patient_name": patient_name,
                }
                for treatment, patient_name in treatments
            ],
            "lab_orders": [
                {
                    "id": lab.id,
                    "date": lab.order_date,
                    "work_type": lab.work_type,
                    "cost": lab.cost,
                    "patient_id": lab.patient_id,
                    "patient_name": patient_name,
                }
                for lab, patient_name in lab_orders
            ],
        }

    async def update_staff_compensation_settings(
        self,
        user_id: int,
        current_user: models.User,
        commission: float,
        salary: float,
        fee: float,
    ) -> bool:
        """Update compensation settings for a staff member."""
        stmt = select(models.User).where(
            models.User.id == user_id,
            models.User.tenant_id == self.tenant_id,
        )
        user = (await self.db.execute(stmt)).scalar_one_or_none()

        if not user:
            return False

        old_values = {
            "commission_percent": user.commission_percent,
            "fixed_salary": user.fixed_salary,
            "per_appointment_fee": user.per_appointment_fee,
        }

        user.commission_percent = commission
        user.fixed_salary = salary
        user.per_appointment_fee = fee

        log_admin_action(
            self.db,
            current_user,
            "update",
            "compensation",
            target_user_id=user_id,
            old_value=old_values,
            new_value={
                "commission_percent": commission,
                "fixed_salary": salary,
                "per_appointment_fee": fee,
            },
        )
        await self.db.commit()
        return True

    async def get_staff_list_revenue(self) -> List[Dict[str, Any]]:
        """Get revenue settings for non-doctor staff."""
        stmt = select(models.User).where(
            models.User.tenant_id == self.tenant_id,
            models.User.is_deleted == False,  # noqa: E712
            models.User.role.notin_(DOCTOR_ROLES + ["super_admin", "admin"]),
        )
        staff = (await self.db.execute(stmt)).scalars().all()
        return [
            {
                "id": s.id,
                "username": s.username,
                "role": s.role,
                "commission_percent": s.commission_percent or 0,
                "fixed_salary": s.fixed_salary or 0,
                "per_appointment_fee": s.per_appointment_fee or 0,
            }
            for s in staff
        ]

    async def _appointments_after_hire_in_period(
        self,
        hire_date: date,
        end_date: date,
    ) -> int:
        start_local = datetime.combine(hire_date, datetime.min.time())
        end_exclusive = datetime.combine(
            end_date + timedelta(days=1),
            datetime.min.time(),
        )
        stmt = (
            select(func.count(models.Appointment.id))
            .join(models.Patient, models.Appointment.patient_id == models.Patient.id)
            .where(
                models.Patient.tenant_id == self.tenant_id,
                models.Patient.is_deleted == False,  # noqa: E712
                models.Appointment.is_deleted == False,  # noqa: E712
                models.Appointment.status != "Cancelled",
                models.Appointment.date_time >= start_local,
                models.Appointment.date_time < end_exclusive,
            )
        )
        return int((await self.db.execute(stmt)).scalar() or 0)

    async def calculate_staff_dues(
        self,
        start: datetime,
        end: datetime,
        total_appointments: int,
    ) -> tuple[List[Dict[str, Any]], float]:
        """Calculate dues for eligible staff with hire-date clamping."""
        stmt = select(models.User).where(
            models.User.tenant_id == self.tenant_id,
            models.User.is_deleted == False,  # noqa: E712
            models.User.role.in_(PAYROLL_ELIGIBLE_ROLES),
        )
        staff = (await self.db.execute(stmt)).scalars().all()
        period_start, period_end = await self._local_dates_for_range(start, end)
        rows = []

        for user in staff:
            hire_date = self._coerce_date(user.hire_date)
            monthly = float(as_decimal(user.fixed_salary))
            fixed_period = await self._period_fixed_amount_for_user(
                monthly,
                start,
                end,
                hire_date,
            )

            appointment_count = int(total_appointments or 0)
            if hire_date:
                if hire_date > period_end:
                    appointment_count = 0
                elif hire_date > period_start:
                    appointment_count = await self._appointments_after_hire_in_period(
                        hire_date,
                        period_end,
                    )

            fee = float(as_decimal(user.per_appointment_fee))
            appointment_earnings = round(fee * appointment_count, 2)
            rows.append(
                {
                    "id": user.id,
                    "name": user.username,
                    "role": user.role,
                    "fixed_salary": monthly,
                    "fixed_salary_period": fixed_period,
                    "per_appointment_fee": fee,
                    "appointments_in_period": appointment_count,
                    "appointment_earnings": appointment_earnings,
                    "total_due": round(fixed_period + appointment_earnings, 2),
                }
            )

        return rows, round(sum(float(row["total_due"]) for row in rows), 2)

    async def get_salary_status_for_month(
        self,
        month: str,
        *,
        now_utc: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """Get salary status for eligible employees; months prior to hire have zero due."""
        try:
            year, mon = map(int, month.split("-"))
            days_in_month = monthrange(year, mon)[1]
        except Exception:
            raise ValueError("Invalid month format. Expected YYYY-MM")

        timezone_name = await get_tenant_timezone(self.db, self.tenant_id)
        today = tenant_local_date(timezone_name, now_utc=now_utc)

        stmt_p = (
            select(models.SalaryPayment)
            .where(
                models.SalaryPayment.tenant_id == self.tenant_id,
                models.SalaryPayment.month == month,
            )
            .order_by(models.SalaryPayment.payment_date.asc(), models.SalaryPayment.id.asc())
        )
        payments = (await self.db.execute(stmt_p)).scalars().all()

        payments_by_user = defaultdict(list)
        for p in payments:
            payments_by_user[p.user_id].append(p)

        emp_filters = [
            models.User.tenant_id == self.tenant_id,
            models.User.role.in_(PAYROLL_ELIGIBLE_ROLES),
        ]
        if payments_by_user:
            emp_filters.append(
                or_(
                    models.User.is_deleted == False,  # noqa: E712
                    models.User.id.in_(list(payments_by_user.keys())),
                )
            )
        else:
            emp_filters.append(models.User.is_deleted == False)  # noqa: E712

        employees = (await self.db.execute(select(models.User).where(*emp_filters))).scalars().all()

        result = []
        month_start = date(year, mon, 1)
        month_end = date(year, mon, days_in_month)
        for emp in employees:
            base_salary = float(as_decimal(emp.fixed_salary))
            per_appt_fee = float(as_decimal(emp.per_appointment_fee))
            hire_date = self._coerce_date(emp.hire_date)

            is_new_this_month = bool(
                hire_date and hire_date.year == year and hire_date.month == mon
            )
            starts_in_future = bool(hire_date and hire_date > today)

            entitlement_start = max(month_start, hire_date) if hire_date else month_start
            days_worked = (
                (month_end - entitlement_start).days + 1
                if entitlement_start <= month_end
                else 0
            )
            fixed_month_end_entitlement = (
                base_salary * (days_worked / days_in_month)
                if days_worked > 0
                else 0.0
            )

            accrued_end = min(today, month_end)
            accrued_start = max(month_start, hire_date) if hire_date else month_start
            accrued_days = (
                (accrued_end - accrued_start).days + 1
                if accrued_start <= accrued_end
                else 0
            )
            fixed_accrued_to_date = (
                base_salary * (accrued_days / days_in_month)
                if accrued_days > 0
                else 0.0
            )
            if month_end < today:
                fixed_accrued_to_date = fixed_month_end_entitlement

            appointment_count = 0
            appointment_earnings = 0.0
            if per_appt_fee > 0 and entitlement_start <= month_end and not starts_in_future:
                appointment_count = await self._appointments_after_hire_in_period(
                    entitlement_start, month_end
                )
                appointment_earnings = round(per_appt_fee * appointment_count, 2)

            month_end_entitlement = fixed_month_end_entitlement + appointment_earnings
            accrued_to_date = fixed_accrued_to_date + appointment_earnings
            prorated_salary = round(month_end_entitlement, 2)

            emp_payments = payments_by_user.get(emp.id, [])
            total_paid_net_for_emp = sum(
                float(p.net_amount if p.net_amount is not None else (p.amount or 0.0))
                for p in emp_payments
                if not p.is_reversed
            )
            total_paid_base_for_emp = sum(
                float(p.amount or 0.0)
                for p in emp_payments
                if not p.is_reversed
            )
            payable_amount = 0.0 if starts_in_future else round(prorated_salary, 2)
            paid_amount = round(total_paid_net_for_emp, 2)
            paid_base_amount = round(total_paid_base_for_emp, 2)
            remaining_amount = max(0.0, round(payable_amount - paid_base_amount, 2))

            if remaining_amount <= 0.001 and (paid_base_amount > 0 or paid_amount > 0):
                status = "paid"
            elif paid_base_amount > 0 or paid_amount > 0:
                status = "partial"
            else:
                status = "unpaid"

            payments_history = [
                {
                    "id": p.id,
                    "amount": float(p.amount or 0.0),
                    "allowances": float(p.allowances or 0.0),
                    "bonuses": float(p.bonuses or 0.0),
                    "deductions": float(p.deductions or 0.0),
                    "overtime": float(p.overtime or 0.0),
                    "net_amount": float(
                        p.net_amount if p.net_amount is not None else (p.amount or 0.0)
                    ),
                    "is_reversed": bool(p.is_reversed),
                    "reversed_at": (
                        p.reversed_at.isoformat()
                        if hasattr(p.reversed_at, "isoformat")
                        else p.reversed_at
                    ),
                    "reversal_reason": p.reversal_reason,
                    "payment_date": p.payment_date.isoformat() if hasattr(p.payment_date, "isoformat") else str(p.payment_date),
                    "is_partial": p.is_partial,
                    "days_worked": p.days_worked,
                    "notes": p.notes,
                }
                for p in emp_payments
            ]

            active_payments = [p for p in payments_history if not p["is_reversed"]]
            latest_payment = active_payments[-1] if active_payments else None
            row = {
                "id": emp.id,
                "username": emp.username,
                "role": emp.role,
                "base_salary": base_salary,
                "per_appointment_fee": per_appt_fee,
                "appointments_in_month": appointment_count,
                "appointment_earnings": appointment_earnings,
                "days_in_month": days_in_month,
                "is_new_this_month": is_new_this_month,
                "days_worked": days_worked,
                "prorated_salary": payable_amount,
                "payable_amount": payable_amount,
                "paid_amount": paid_amount,
                "paid_base_amount": paid_base_amount,
                "remaining_amount": remaining_amount,
                "status": status,
                "month_end_entitlement": round(month_end_entitlement, 2),
                "accrued_to_date": 0.0 if starts_in_future else round(accrued_to_date, 2),
                "starts_in_future": starts_in_future,
                "hire_date": hire_date.isoformat() if hire_date else None,
                "payments": payments_history,
                "payment": latest_payment,
                "is_paid": status == "paid",
            }
            if hire_date and hire_date > month_end:
                row["is_new_this_month"] = False
                row["days_worked"] = 0
                row["appointments_in_month"] = 0
                row["appointment_earnings"] = 0.0
                row["prorated_salary"] = 0.0
                row["payable_amount"] = 0.0
                row["remaining_amount"] = 0.0
                row["month_end_entitlement"] = 0.0
                row["accrued_to_date"] = 0.0
                row["status"] = "paid" if paid_amount > 0 else "unpaid"
                row["is_paid"] = paid_amount > 0
            result.append(row)

        return {"month": month, "timezone": timezone_name, "employees": result}

    async def process_salary_payment(
        self,
        user_id: int,
        current_user: models.User,
        month: str,
        amount: float,
        is_partial: bool,
        days_worked: Optional[int],
        notes: Optional[str],
        allowances: float = 0.0,
        bonuses: float = 0.0,
        deductions: float = 0.0,
        overtime: float = 0.0,
        *,
        now_utc: Optional[datetime] = None,
        commit: bool = True,
        defer_post_commit_effects: bool = False,
    ) -> Dict[str, Any]:
        """Record a salary payment with clinic-local hire checks, variable fees, and separated adjustment caps."""
        try:
            year, mon = map(int, month.split("-"))
            month_start = date(year, mon, 1)
            month_end = date(year, mon, monthrange(year, mon)[1])
            days_in_month = month_end.day
        except Exception:
            return {"error": "صيغة الشهر غير صحيحة. يجب أن تكون YYYY-MM"}

        timezone_name = await get_tenant_timezone(self.db, self.tenant_id)
        today = tenant_local_date(timezone_name, now_utc=now_utc)

        hire_date_check = (
            await self.db.execute(
                select(models.User.hire_date).where(
                    models.User.id == user_id,
                    models.User.tenant_id == self.tenant_id,
                )
            )
        ).scalar_one_or_none()
        hire_date_check = self._coerce_date(hire_date_check)
        if hire_date_check and hire_date_check > month_end:
            return {"error": "لا يوجد راتب مستحق لهذا الشهر لأن تاريخ التعيين لاحق له"}
        if hire_date_check and hire_date_check > today:
            return {"error": "لا يمكن صرف الراتب قبل تاريخ التعيين"}

        allowances = float(allowances or 0.0)
        bonuses = float(bonuses or 0.0)
        deductions = float(deductions or 0.0)
        overtime = float(overtime or 0.0)
        if any(value < 0 for value in (allowances, bonuses, deductions, overtime)):
            return {
                "error": "قيم البدلات والمكافآت والخصومات والإضافي يجب أن تكون صفراً أو أكثر",
                "status_code": 422,
            }

        has_positive_adjustment = (allowances + bonuses + overtime) > 0.0
        if amount is None or amount < 0 or (amount == 0 and not has_positive_adjustment):
            return {"error": "يرجى إدخال مبلغ صحيح أكبر من صفر"}

        net_amount = round(amount + allowances + bonuses + overtime - deductions, 2)
        if net_amount < 0:
            return {
                "error": "صافي الراتب لا يمكن أن يكون سالباً",
                "status_code": 422,
            }

        if days_worked is not None and (days_worked < 1 or days_worked > 31):
            return {"error": "عدد الأيام المحتسبة غير صحيح (يجب أن يكون بين 1 و 31)"}

        # Lock User row FIRST (matches reverse_salary_payment to prevent deadlocks).
        stmt_emp = (
            select(models.User)
            .where(
                models.User.id == user_id,
                models.User.tenant_id == self.tenant_id,
                models.User.is_deleted == False,  # noqa: E712
                models.User.role.in_(PAYROLL_ELIGIBLE_ROLES),
            )
            .with_for_update()
        )
        emp = (await self.db.execute(stmt_emp)).scalar_one_or_none()
        if not emp:
            return {"error": "الموظف غير موجود أو غير مؤهل لمسير الرواتب"}

        base_salary = float(as_decimal(emp.fixed_salary))
        per_appt_fee = float(as_decimal(emp.per_appointment_fee))
        prorated_salary = base_salary
        hire_date = self._coerce_date(emp.hire_date)
        entitlement_start = max(month_start, hire_date) if hire_date else month_start
        if hire_date and hire_date.year == year and hire_date.month == mon:
            effective_days = days_in_month - hire_date.day + 1
            prorated_salary = base_salary * (effective_days / days_in_month)

        appointment_earnings = 0.0
        if per_appt_fee > 0 and entitlement_start <= month_end:
            appointment_count = await self._appointments_after_hire_in_period(
                entitlement_start, month_end
            )
            appointment_earnings = round(per_appt_fee * appointment_count, 2)

        payable_amount = round(prorated_salary + appointment_earnings, 2)

        stmt_existing = select(models.SalaryPayment).where(
            models.SalaryPayment.user_id == user_id,
            models.SalaryPayment.month == month,
            models.SalaryPayment.tenant_id == self.tenant_id,
            models.SalaryPayment.is_reversed.is_(False),
        )
        existing_payments = (await self.db.execute(stmt_existing)).scalars().all()
        # Cap strictly on base + fees (`amount`), separate from discretionary adjustments.
        already_paid_base = sum(
            float(p.amount or 0.0)
            for p in existing_payments
        )

        if amount > 0 and (already_paid_base + amount) > (payable_amount + 0.05):
            remaining = max(0.0, round(payable_amount - already_paid_base, 2))
            return {
                "error": f"المبلغ المطلوب ({amount}) يتجاوز المتبقي للراتب ({remaining}). الراتب المستحق: {payable_amount}، المسدد: {already_paid_base}"
            }

        is_partial_actual = is_partial or ((already_paid_base + amount) < (payable_amount - 0.05))

        payment = models.SalaryPayment(
            user_id=user_id,
            month=month,
            amount=amount,
            allowances=allowances,
            bonuses=bonuses,
            deductions=deductions,
            overtime=overtime,
            net_amount=net_amount,
            is_reversed=False,
            is_partial=is_partial_actual,
            days_worked=days_worked or days_in_month,
            notes=notes,
            tenant_id=self.tenant_id,
        )
        self.db.add(payment)

        try:
            await self.db.flush()
            log_admin_action(
                self.db,
                current_user,
                "create",
                "salary_payment",
                tenant_id=self.tenant_id,
                mandatory=True,
                entity_id=payment.id,
                target_user_id=user_id,
                new_value={
                    "month": month,
                    "amount": amount,
                    "allowances": allowances,
                    "bonuses": bonuses,
                    "deductions": deductions,
                    "overtime": overtime,
                    "net_amount": net_amount,
                    "is_partial": is_partial_actual,
                    "notes": notes,
                },
            )
            await self.db.flush()
        except Exception:
            if commit:
                await self.db.rollback()
            raise
        if commit:
            await self.db.commit()
            await self.db.refresh(payment)
            if not defer_post_commit_effects:
                invalidate_dashboard_cache(self.tenant_id)
        else:
            await self.db.refresh(payment)
        return {"success": True, "payment_id": payment.id}

    async def remove_salary_payment(self, payment_id: int, current_user: models.User) -> bool:
        """Physical deletion of salary payments is disabled; use reverse_salary_payment."""
        from backend.core.financial_containment import SalaryPaymentDeletionBlockedError

        raise SalaryPaymentDeletionBlockedError()

    @staticmethod
    def serialize_reversed_salary_payment(payment: models.SalaryPayment) -> Dict[str, Any]:
        return {
            "success": True,
            "payment": {
                "id": payment.id,
                "user_id": payment.user_id,
                "month": payment.month,
                "amount": float(payment.amount or 0.0),
                "allowances": float(payment.allowances or 0.0),
                "bonuses": float(payment.bonuses or 0.0),
                "deductions": float(payment.deductions or 0.0),
                "overtime": float(payment.overtime or 0.0),
                "net_amount": float(payment.net_amount or 0.0),
                "is_reversed": bool(payment.is_reversed),
                "reversed_at": (
                    payment.reversed_at.isoformat()
                    if hasattr(payment.reversed_at, "isoformat")
                    else payment.reversed_at
                ),
                "reversal_reason": payment.reversal_reason,
            },
        }

    async def reverse_salary_payment(
        self,
        payment_id: int,
        reason: Optional[str],
        current_user: models.User,
        *,
        commit: bool = True,
        defer_post_commit_effects: bool = False,
    ) -> Dict[str, Any]:
        """Mark a salary payment reversed without deleting its history.

        Locks the owning User row BEFORE SalaryPayment to match process_salary_payment
        and eliminate lock-order deadlocks under concurrent pay/reverse requests.
        """
        owner_user_id = (
            await self.db.execute(
                select(models.SalaryPayment.user_id).where(
                    models.SalaryPayment.id == payment_id,
                    models.SalaryPayment.tenant_id == self.tenant_id,
                )
            )
        ).scalar_one_or_none()
        if owner_user_id is None:
            return {"error": "لم يتم العثور على سجل الدفع", "status_code": 404}

        await self.db.execute(
            select(models.User.id)
            .where(
                models.User.id == owner_user_id,
                models.User.tenant_id == self.tenant_id,
            )
            .with_for_update()
        )

        stmt = (
            select(models.SalaryPayment)
            .where(
                models.SalaryPayment.id == payment_id,
                models.SalaryPayment.tenant_id == self.tenant_id,
            )
            .with_for_update()
        )
        payment = (await self.db.execute(stmt)).scalar_one_or_none()
        if not payment:
            return {"error": "لم يتم العثور على سجل الدفع", "status_code": 404}
        if payment.is_reversed:
            return {"error": "تم عكس هذا الدفع مسبقاً", "status_code": 409}

        old_value = {
            "month": payment.month,
            "amount": float(payment.amount or 0.0),
            "net_amount": float(payment.net_amount or 0.0),
            "is_reversed": False,
        }
        payment.is_reversed = True
        payment.reversed_at = datetime.now(timezone.utc).replace(tzinfo=None)
        payment.reversal_reason = reason

        try:
            log_admin_action(
                self.db,
                current_user,
                "reverse",
                "salary_payment",
                tenant_id=self.tenant_id,
                mandatory=True,
                entity_id=payment.id,
                target_user_id=payment.user_id,
                old_value=old_value,
                new_value={
                    "is_reversed": True,
                    "reversed_at": payment.reversed_at.isoformat(),
                    "reversal_reason": reason,
                },
            )
            await self.db.flush()
        except Exception:
            if commit:
                await self.db.rollback()
            raise
        if commit:
            await self.db.commit()
            await self.db.refresh(payment)
            if not defer_post_commit_effects:
                invalidate_dashboard_cache(self.tenant_id)
        else:
            await self.db.refresh(payment)
        return self.serialize_reversed_salary_payment(payment)

    async def update_employee_hire_date(
        self, user_id: int, hire_date_str: str, current_user: models.User
    ) -> bool:
        """Update employee hire date."""
        stmt = select(models.User).where(
            models.User.id == user_id,
            models.User.tenant_id == self.tenant_id,
        )
        user = (await self.db.execute(stmt)).scalar_one_or_none()
        if not user:
            return False

        old_hire_date = str(user.hire_date) if user.hire_date else None
        try:
            user.hire_date = datetime.strptime(hire_date_str, "%Y-%m-%d").date()
            log_admin_action(
                self.db,
                current_user,
                "update",
                "hire_date",
                target_user_id=user_id,
                old_value={"hire_date": old_hire_date},
                new_value={"hire_date": hire_date_str},
            )
            await self.db.commit()
            return True
        except ValueError:
            return False

    async def get_patients_report(
        self,
        patient_id: Optional[int] = None,
        file_number: Optional[int | str] = None,
        search: Optional[str] = None,
        outstanding_only: bool = False,
        start: Optional[datetime] = None,
        end: Optional[datetime] = None,
        skip: int = 0,
        limit: int = 50,
    ) -> Dict[str, Any]:
        """Get patients financial report with Patient-owned tenant scope."""
        parsed_file_number = parse_clinic_file_number_filter(file_number)

        period_active_payment_predicate = None
        if start and end:
            local_start, local_end = await self._local_dates_for_range(start, end)
            timezone_name = await get_tenant_timezone(self.db, self.tenant_id)
            period_active_payment_predicate = await build_period_active_payment_predicate(
                self.db,
                self.tenant_id,
                timezone_name=timezone_name,
                local_start=local_start,
                local_end=local_end,
            )
            normalized_start, normalized_end = await self._normalize_utc_range(start, end)
            if not patient_id and parsed_file_number is None and not outstanding_only:
                activity = (
                    select(models.Patient.id)
                    .where(
                        models.Patient.tenant_id == self.tenant_id,
                        models.Patient.is_deleted == False,  # noqa: E712
                        or_(
                            models.Patient.id.in_(
                                select(models.Treatment.patient_id).where(
                                    models.Treatment.is_deleted == False,  # noqa: E712
                                    models.Treatment.date >= normalized_start,
                                    models.Treatment.date <= normalized_end,
                                )
                            ),
                            models.Patient.id.in_(
                                select(models.Payment.patient_id).where(
                                    period_active_payment_predicate,
                                    models.Payment.date >= normalized_start,
                                    models.Payment.date <= normalized_end,
                                )
                            ),
                            patient_has_period_adjustment_expr(
                                self.tenant_id,
                                normalized_start,
                                normalized_end,
                            ),
                        ),
                    )
                    .limit(1)
                )
                if (await self.db.execute(activity)).scalar_one_or_none() is None:
                    return {
                        "total": 0,
                        "summary": {
                            "total_invoiced": 0.0,
                            "total_paid": 0.0,
                            "period_balance": 0.0,
                            "total_outstanding": 0.0,
                        },
                        "patients": [],
                    }
            start, end = normalized_start, normalized_end

        patient_scope_filters = [
            models.Patient.tenant_id == self.tenant_id,
            models.Patient.is_deleted == False,  # noqa: E712
        ]
        if patient_id:
            patient_scope_filters.append(models.Patient.id == patient_id)
        if parsed_file_number is not None:
            patient_scope_filters.append(models.Patient.clinic_file_number == parsed_file_number)

        all_treatments_sub = (
            select(
                models.Treatment.patient_id,
                func.coalesce(func.sum(models.Treatment.cost - models.Treatment.discount), 0.0).label("all_invoiced"),
            )
            .join(models.Patient, models.Treatment.patient_id == models.Patient.id)
            .where(models.Treatment.is_deleted == False, *patient_scope_filters)  # noqa: E712
            .group_by(models.Treatment.patient_id)
        ).subquery()

        all_payments_sub = (
            select(
                models.Payment.patient_id,
                func.coalesce(func.sum(models.Payment.amount), 0.0).label("all_paid"),
            )
            .join(models.Patient, models.Payment.patient_id == models.Patient.id)
            .where(models.Payment.is_voided.is_(False), *patient_scope_filters)
            .group_by(models.Payment.patient_id)
        ).subquery()

        all_adj_sub = (
            select(
                models.PatientAccountAdjustment.patient_id,
                func.coalesce(func.sum(general_discount_amount_expr()), 0.0).label("all_general_discounts"),
                func.coalesce(func.sum(cash_delta_amount_expr()), 0.0).label("all_cash_delta"),
            )
            .join(models.Patient, models.PatientAccountAdjustment.patient_id == models.Patient.id)
            .where(
                models.PatientAccountAdjustment.tenant_id == self.tenant_id,
                active_adjustment_filter(),
                *patient_scope_filters,
            )
            .group_by(models.PatientAccountAdjustment.patient_id)
        ).subquery()

        if start and end:
            period_treatments_sub = (
                select(
                    models.Treatment.patient_id,
                    func.coalesce(func.sum(models.Treatment.cost - models.Treatment.discount), 0.0).label("period_invoiced"),
                )
                .join(models.Patient, models.Treatment.patient_id == models.Patient.id)
                .where(
                    models.Treatment.is_deleted == False,  # noqa: E712
                    models.Treatment.date >= start,
                    models.Treatment.date <= end,
                    *patient_scope_filters,
                )
                .group_by(models.Treatment.patient_id)
            ).subquery()

            period_payments_sub = (
                select(
                    models.Payment.patient_id,
                    func.coalesce(func.sum(models.Payment.amount), 0.0).label("period_paid"),
                )
                .join(models.Patient, models.Payment.patient_id == models.Patient.id)
                .where(
                    period_active_payment_predicate,
                    models.Payment.date >= start,
                    models.Payment.date <= end,
                    *patient_scope_filters,
                )
                .group_by(models.Payment.patient_id)
            ).subquery()

            period_adj_sub = (
                select(
                    models.PatientAccountAdjustment.patient_id,
                    func.coalesce(func.sum(general_discount_amount_expr()), 0.0).label("period_general_discounts"),
                    func.coalesce(func.sum(cash_delta_amount_expr()), 0.0).label("period_cash_delta"),
                )
                .join(models.Patient, models.PatientAccountAdjustment.patient_id == models.Patient.id)
                .where(
                    models.PatientAccountAdjustment.tenant_id == self.tenant_id,
                    active_adjustment_filter(),
                    models.PatientAccountAdjustment.date >= start,
                    models.PatientAccountAdjustment.date <= end,
                    *patient_scope_filters,
                )
                .group_by(models.PatientAccountAdjustment.patient_id)
            ).subquery()
        else:
            period_treatments_sub = None
            period_payments_sub = None
            period_adj_sub = None

        all_invoiced_expr = func.coalesce(all_treatments_sub.c.all_invoiced, 0.0) - func.coalesce(
            all_adj_sub.c.all_general_discounts, 0.0
        )
        all_paid_expr = func.coalesce(all_payments_sub.c.all_paid, 0.0) + func.coalesce(
            all_adj_sub.c.all_cash_delta, 0.0
        )

        select_args = [
            models.Patient,
            all_invoiced_expr.label("all_invoiced"),
            all_paid_expr.label("all_paid"),
        ]
        if start and end:
            period_invoiced_expr = func.coalesce(period_treatments_sub.c.period_invoiced, 0.0) - func.coalesce(
                period_adj_sub.c.period_general_discounts, 0.0
            )
            period_paid_expr = func.coalesce(period_payments_sub.c.period_paid, 0.0) + func.coalesce(
                period_adj_sub.c.period_cash_delta, 0.0
            )
            select_args.extend([
                period_invoiced_expr.label("period_invoiced"),
                period_paid_expr.label("period_paid"),
            ])

        stmt = (
            select(*select_args)
            .outerjoin(all_treatments_sub, models.Patient.id == all_treatments_sub.c.patient_id)
            .outerjoin(all_payments_sub, models.Patient.id == all_payments_sub.c.patient_id)
            .outerjoin(all_adj_sub, models.Patient.id == all_adj_sub.c.patient_id)
        )
        if start and end:
            stmt = stmt.outerjoin(period_treatments_sub, models.Patient.id == period_treatments_sub.c.patient_id)
            stmt = stmt.outerjoin(period_payments_sub, models.Patient.id == period_payments_sub.c.patient_id)
            stmt = stmt.outerjoin(period_adj_sub, models.Patient.id == period_adj_sub.c.patient_id)

        stmt = stmt.where(
            models.Patient.tenant_id == self.tenant_id,
            models.Patient.is_deleted == False,  # noqa: E712
        )

        for clause in build_patient_account_filter_clauses(
            patient_id=patient_id,
            file_number=parsed_file_number,
            search=search,
        ):
            stmt = stmt.where(clause)

        if outstanding_only and patient_id is None:
            stmt = stmt.where(all_invoiced_expr - all_paid_expr > 0)
        elif patient_id is None and parsed_file_number is None:
            if start and end:
                period_filter = or_(
                    period_treatments_sub.c.patient_id.is_not(None),
                    period_payments_sub.c.patient_id.is_not(None),
                    period_adj_sub.c.patient_id.is_not(None),
                )
                check_period_stmt = (
                    select(models.Patient.id)
                    .outerjoin(period_treatments_sub, models.Patient.id == period_treatments_sub.c.patient_id)
                    .outerjoin(period_payments_sub, models.Patient.id == period_payments_sub.c.patient_id)
                    .outerjoin(period_adj_sub, models.Patient.id == period_adj_sub.c.patient_id)
                    .where(
                        models.Patient.tenant_id == self.tenant_id,
                        models.Patient.is_deleted == False,  # noqa: E712
                        period_filter,
                    )
                    .limit(1)
                )
                has_period_activity = (await self.db.execute(check_period_stmt)).scalar() is not None
                if has_period_activity:
                    stmt = stmt.where(period_filter)
                else:
                    stmt = stmt.where(
                        or_(
                            all_treatments_sub.c.patient_id.is_not(None),
                            all_payments_sub.c.patient_id.is_not(None),
                            all_adj_sub.c.patient_id.is_not(None),
                        )
                    )
            else:
                stmt = stmt.where(
                    or_(
                        all_treatments_sub.c.patient_id.is_not(None),
                        all_payments_sub.c.patient_id.is_not(None),
                        all_adj_sub.c.patient_id.is_not(None),
                    )
                )

        report_subquery = stmt.order_by(None).subquery()
        total_count = (await self.db.execute(select(func.count()).select_from(report_subquery))).scalar() or 0

        period_invoiced_col = (
            report_subquery.c.period_invoiced if start and end else report_subquery.c.all_invoiced
        )
        period_paid_col = (
            report_subquery.c.period_paid if start and end else report_subquery.c.all_paid
        )
        all_time_balance = report_subquery.c.all_invoiced - report_subquery.c.all_paid
        summary_row = (
            await self.db.execute(
                select(
                    func.coalesce(func.sum(period_invoiced_col), 0.0),
                    func.coalesce(func.sum(period_paid_col), 0.0),
                    func.coalesce(func.sum(period_invoiced_col - period_paid_col), 0.0),
                    func.coalesce(
                        func.sum(case((all_time_balance > 0, all_time_balance), else_=0.0)),
                        0.0,
                    ),
                    func.coalesce(
                        func.sum(case((all_time_balance < 0, -all_time_balance), else_=0.0)),
                        0.0,
                    ),
                ).select_from(report_subquery)
            )
        ).one()

        rows = (
            await self.db.execute(
                stmt.order_by(models.Patient.name.asc(), models.Patient.id.asc()).offset(skip).limit(limit)
            )
        ).all()

        patients_data = []
        for row in rows:
            patient = row[0]
            all_invoiced = float(row[1])
            all_paid = float(row[2])
            all_outstanding = max(0.0, all_invoiced - all_paid)
            credit_balance = max(0.0, all_paid - all_invoiced)

            if start and end:
                period_invoiced = float(row[3])
                period_paid = float(row[4])
                period_balance = period_invoiced - period_paid
            else:
                period_invoiced = all_invoiced
                period_paid = all_paid
                period_balance = all_outstanding

            patients_data.append(
                {
                    "patient_id": patient.id,
                    "clinic_file_number": patient.clinic_file_number,
                    "file_number": patient.file_number,
                    "patient_name": patient.name,
                    "patient_phone": patient.phone,
                    "total_invoiced": period_invoiced,
                    "total_paid": period_paid,
                    "outstanding_balance": period_balance if (start and end) else all_outstanding,
                    "all_time_outstanding": all_outstanding,
                    "credit_balance": credit_balance,
                }
            )

        return {
            "total": total_count,
            "summary": {
                "total_invoiced": float(summary_row[0]),
                "total_paid": float(summary_row[1]),
                "period_balance": float(summary_row[2]),
                "total_outstanding": float(summary_row[3]),
                "total_credit_balance": float(summary_row[4]),
            },
            "patients": patients_data,
        }

    async def get_patient_financial_details(
        self,
        patient_id: int,
        start: Optional[datetime] = None,
        end: Optional[datetime] = None,
    ) -> Optional[Dict[str, Any]]:
        """Return patient details using Patient ownership as the tenant boundary."""
        patient = (
            await self.db.execute(
                select(models.Patient).where(
                    models.Patient.id == patient_id,
                    models.Patient.tenant_id == self.tenant_id,
                    models.Patient.is_deleted == False,  # noqa: E712
                )
            )
        ).scalar_one_or_none()
        if not patient:
            return None

        timezone_name = await get_tenant_timezone(self.db, self.tenant_id)
        normalized_start = start
        normalized_end = end
        closed_windows: list[tuple[datetime, datetime, datetime]] = []
        if start and end:
            local_start, local_end = await self._local_dates_for_range(start, end)
            closed_windows = await get_closed_period_payment_windows(
                self.db,
                self.tenant_id,
                timezone_name=timezone_name,
                local_start=local_start,
                local_end=local_end,
            )
            normalized_start, normalized_end = await self._normalize_utc_range(start, end)

        payment_stmt = (
            select(models.Payment)
            .join(models.Patient, models.Payment.patient_id == models.Patient.id)
            .where(
                models.Payment.patient_id == patient_id,
                models.Patient.tenant_id == self.tenant_id,
                models.Patient.is_deleted == False,  # noqa: E712
            )
        )
        if normalized_start and normalized_end:
            payment_stmt = payment_stmt.where(
                models.Payment.date >= normalized_start,
                models.Payment.date <= normalized_end,
            )
        payments = (
            await self.db.execute(payment_stmt.order_by(models.Payment.date.desc()))
        ).scalars().all()

        payment_history = []
        total_paid = 0.0
        for payment in payments:
            amount = float(payment.amount or 0.0)
            is_voided = bool(getattr(payment, "is_voided", False))
            voided_at = getattr(payment, "voided_at", None)
            include_in_total = not is_voided or (
                bool(closed_windows)
                and voided_at is not None
                and payment.date is not None
                and any(
                    w_start <= payment.date < w_end and voided_at > w_closed
                    for w_start, w_end, w_closed in closed_windows
                )
            )
            if include_in_total:
                total_paid += amount
            payment_history.append(
                {
                    "id": payment.id,
                    "receipt_number": payment.receipt_number,
                    "date": str(payment.date),
                    "amount": amount,
                    "notes": payment.notes,
                    "is_voided": is_voided,
                    "voided_at": str(voided_at) if voided_at else None,
                    "void_reason": getattr(payment, "void_reason", None),
                }
            )

        treatment_stmt = select(models.Treatment).where(
            models.Treatment.patient_id == patient_id,
            models.Treatment.is_deleted == False,  # noqa: E712
        )
        if normalized_start and normalized_end:
            treatment_stmt = treatment_stmt.where(
                models.Treatment.date >= normalized_start,
                models.Treatment.date <= normalized_end,
            )
        treatments = (
            await self.db.execute(treatment_stmt.order_by(models.Treatment.date.desc()))
        ).scalars().all()

        total_invoiced = 0.0
        treatment_history = []
        for treatment in treatments:
            cost = float(treatment.cost or 0.0)
            discount = float(treatment.discount or 0.0)
            net = cost - discount
            total_invoiced += net
            treatment_history.append(
                {
                    "id": treatment.id,
                    "date": str(treatment.date),
                    "procedure": treatment.procedure,
                    "diagnosis": treatment.diagnosis,
                    "cost": cost,
                    "discount": discount,
                    "net": net,
                }
            )

        tenant_now = (
            datetime.now(timezone.utc)
            .astimezone(resolve_timezone(timezone_name))
            .replace(tzinfo=None)
        )
        next_appointment = (
            await self.db.execute(
                select(models.Appointment)
                .join(models.Patient, models.Appointment.patient_id == models.Patient.id)
                .where(
                    models.Appointment.patient_id == patient_id,
                    models.Patient.tenant_id == self.tenant_id,
                    models.Patient.is_deleted == False,  # noqa: E712
                    models.Appointment.date_time >= tenant_now,
                    models.Appointment.is_deleted == False,  # noqa: E712
                    models.Appointment.status != "Cancelled",
                )
                .order_by(models.Appointment.date_time.asc())
                .limit(1)
            )
        ).scalar_one_or_none()

        breakdown = await PatientAccountAdjustmentService(
            self.db, self.tenant_id
        ).get_patient_adjustment_breakdown(
            patient_id,
            start=normalized_start if (normalized_start and normalized_end) else None,
            end=normalized_end if (normalized_start and normalized_end) else None,
        )
        total_invoiced = total_invoiced - breakdown["general_discounts"]
        total_paid = total_paid + breakdown["cash_delta"]

        return {
            "patient_id": patient_id,
            "clinic_file_number": patient.clinic_file_number,
            "file_number": patient.file_number,
            "patient_name": patient.name,
            "patient_phone": patient.phone,
            "total_invoiced": total_invoiced,
            "total_paid": total_paid,
            "outstanding_balance": max(0.0, total_invoiced - total_paid),
            "period_balance": total_invoiced - total_paid,
            "credit_balance": max(0.0, total_paid - total_invoiced),
            "general_discounts": breakdown["general_discounts"],
            "refunds": breakdown["refunds"],
            "transfers_net": breakdown["transfers_net"],
            "adjustments": breakdown["adjustments"],
            "payment_history": payment_history,
            "treatment_history": treatment_history,
            "next_due_date": (
                str(next_appointment.date_time) if next_appointment else None
            ),
        }

    async def get_financial_activity(
        self,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        event_types: Optional[List[str]] = None,
        search: Optional[str] = None,
        skip: int = 0,
        limit: int = 50,
        current_user: Optional[models.User] = None,
    ) -> Dict[str, Any]:
        """Unified financial activity feed using explicit UTC vs local-date bounds."""
        start_utc: Optional[datetime] = None
        end_utc: Optional[datetime] = None
        local_start_date: Optional[date] = None
        local_end_date: Optional[date] = None
        if bool(start_date) != bool(end_date):
            raise ValueError("Both start_date and end_date are required when filtering by date")

        if start_date and end_date:
            marker_start, marker_end = self.parse_date_range(start_date, end_date)
            local_start_date = marker_start.date()
            local_end_date = marker_end.date()
            start_utc, end_utc = await self._normalize_utc_range(marker_start, marker_end)

        supported_types = {"payment", "expense", "lab", "salary"}
        if event_types:
            for t in event_types:
                if t not in supported_types:
                    raise ValueError(f"Unsupported event type: '{t}'. Must be one of {supported_types}")

        user_role = (current_user.role if current_user and current_user.role else "admin").lower()
        if user_role in {"receptionist", "doctor"}:
            allowed_types = {"payment"}
        else:
            allowed_types = supported_types

        types_set = (set(event_types) if event_types else supported_types).intersection(allowed_types)

        normalized_events = []
        fetch_limit = skip + limit
        total_count = 0
        total_inflow = 0.0
        total_outflow = 0.0

        async def get_source_totals(stmt, amount_column):
            amounts_subquery = (
                stmt.with_only_columns(amount_column.label("amount"))
                .order_by(None)
                .subquery()
            )
            totals_stmt = select(
                func.count(),
                func.coalesce(func.sum(amounts_subquery.c.amount), 0.0),
            ).select_from(amounts_subquery)
            count, amount = (await self.db.execute(totals_stmt)).one()
            return int(count or 0), float(amount or 0.0)

        if "payment" in types_set:
            p_stmt = (
                select(models.Payment, models.Patient)
                .outerjoin(models.Patient, models.Payment.patient_id == models.Patient.id)
                .where(models.Payment.tenant_id == self.tenant_id)
            )
            if user_role == "doctor" and current_user:
                p_stmt = p_stmt.where(models.Payment.doctor_id == current_user.id)
            if start_utc and end_utc:
                p_stmt = p_stmt.where(
                    models.Payment.date >= start_utc,
                    models.Payment.date <= end_utc,
                )
            if search and search.strip():
                s = f"%{search.strip()}%"
                p_stmt = p_stmt.where(
                    or_(
                        models.Patient.name.ilike(s),
                        models.Payment.notes.ilike(s),
                    )
                )
            active_payment_predicate = (
                await build_period_active_payment_predicate(
                    self.db,
                    self.tenant_id,
                    timezone_name=await get_tenant_timezone(self.db, self.tenant_id),
                    local_start=local_start_date,
                    local_end=local_end_date,
                )
                if local_start_date and local_end_date
                else models.Payment.is_voided.is_(False)
            )
            source_count, source_amount = await get_source_totals(
                p_stmt,
                case((active_payment_predicate, models.Payment.amount), else_=0),
            )
            total_count += source_count
            total_inflow += source_amount
            p_res = (
                await self.db.execute(
                    p_stmt.order_by(models.Payment.date.desc(), models.Payment.id.desc()).limit(fetch_limit)
                )
            ).all()
            for payment, patient in p_res:
                patient_name = patient.name if patient else "مريض عام"
                p_date = payment.date
                ts = p_date.isoformat() if hasattr(p_date, "isoformat") else str(p_date)
                voided_at = getattr(payment, "voided_at", None)
                normalized_events.append(
                    {
                        "id": f"payment-{payment.id}",
                        "source_type": "payment",
                        "source_id": payment.id,
                        "timestamp": ts,
                        "direction": "inflow",
                        "amount": float(payment.amount or 0.0),
                        "currency": "EGP",
                        "title": patient_name,
                        "subtitle": payment.notes or "دفعة نقدية مسددة",
                        "badge_text": "دفعة مريض",
                        "nav_url": f"/finance/payments?patient_id={payment.patient_id}",
                        "patient_id": payment.patient_id,
                        "user_id": payment.doctor_id,
                        "patient_clinic_file_number": (
                            patient.clinic_file_number if patient is not None else None
                        ),
                        "patient_file_number": (
                            patient.clinic_file_number
                            if patient and patient.clinic_file_number is not None
                            else payment.patient_id
                        ),
                        "payment_method": payment.payment_method or "cash",
                        "receipt_number": payment.receipt_number,
                        "is_voided": bool(getattr(payment, "is_voided", False)),
                        "voided_at": (
                            voided_at.isoformat()
                            if hasattr(voided_at, "isoformat")
                            else (str(voided_at) if voided_at else None)
                        ),
                        "void_reason": getattr(payment, "void_reason", None),
                    }
                )

        if "expense" in types_set:
            e_stmt = select(models.Expense).where(models.Expense.tenant_id == self.tenant_id)
            if local_start_date and local_end_date:
                e_stmt = e_stmt.where(
                    models.Expense.date >= local_start_date,
                    models.Expense.date <= local_end_date,
                )
            if search and search.strip():
                s = f"%{search.strip()}%"
                e_stmt = e_stmt.where(
                    or_(
                        models.Expense.category.ilike(s),
                        models.Expense.item_name.ilike(s),
                        models.Expense.notes.ilike(s),
                    )
                )
            source_count, source_amount = await get_source_totals(e_stmt, models.Expense.cost)
            total_count += source_count
            total_outflow += source_amount
            e_res = (
                await self.db.execute(
                    e_stmt.order_by(models.Expense.date.desc(), models.Expense.id.desc()).limit(fetch_limit)
                )
            ).scalars().all()
            for exp in e_res:
                e_date = exp.date
                ts = datetime.combine(e_date, datetime.min.time()).isoformat() if hasattr(e_date, "strftime") else str(e_date)
                normalized_events.append(
                    {
                        "id": f"expense-{exp.id}",
                        "source_type": "expense",
                        "source_id": exp.id,
                        "timestamp": ts,
                        "direction": "outflow",
                        "amount": float(exp.cost or 0.0),
                        "currency": "EGP",
                        "title": exp.item_name or exp.category or "مصروف تشغيلي",
                        "subtitle": exp.notes or exp.category or "مصروف مباشر",
                        "badge_text": "مصروف عيادة",
                        "nav_url": "/finance/expenses",
                        "patient_id": None,
                        "user_id": None,
                    }
                )

        if "lab" in types_set:
            l_stmt = (
                select(models.LabPayment, models.Laboratory, models.LabOrder, models.Patient)
                .outerjoin(models.Laboratory, models.LabPayment.laboratory_id == models.Laboratory.id)
                .outerjoin(models.LabOrder, models.LabPayment.lab_order_id == models.LabOrder.id)
                .outerjoin(models.Patient, models.LabOrder.patient_id == models.Patient.id)
                .where(models.LabPayment.tenant_id == self.tenant_id)
            )
            if start_utc and end_utc:
                l_stmt = l_stmt.where(
                    models.LabPayment.date >= start_utc,
                    models.LabPayment.date <= end_utc,
                )
            if search and search.strip():
                s = f"%{search.strip()}%"
                l_stmt = l_stmt.where(
                    or_(
                        models.Laboratory.name.ilike(s),
                        models.LabOrder.work_type.ilike(s),
                        models.Patient.name.ilike(s),
                        models.LabPayment.notes.ilike(s),
                    )
                )
            source_count, source_amount = await get_source_totals(l_stmt, models.LabPayment.amount)
            total_count += source_count
            total_outflow += source_amount
            l_res = (
                await self.db.execute(
                    l_stmt.order_by(models.LabPayment.date.desc(), models.LabPayment.id.desc()).limit(fetch_limit)
                )
            ).all()
            for pay, lab, order, patient in l_res:
                lab_name = lab.name if lab and lab.name else ""
                title = f"دفعة معمل: {lab_name}" if lab_name else "دفعة معمل"
                if order:
                    work_type = order.work_type or "تركيبة"
                    patient_name = patient.name if patient and patient.name else "مريض"
                    subtitle = f"{work_type} — لحالة: {patient_name}"
                else:
                    subtitle = pay.notes or "دفعة على الحساب"
                ts = pay.date.isoformat() if pay.date and hasattr(pay.date, "isoformat") else str(pay.date or "")
                normalized_events.append(
                    {
                        "id": f"labpay-{pay.id}",
                        "source_type": "lab",
                        "source_id": pay.id,
                        "timestamp": ts,
                        "direction": "outflow",
                        "amount": float(pay.amount or 0.0),
                        "currency": "EGP",
                        "title": title,
                        "subtitle": subtitle,
                        "badge_text": "معمل أسنان",
                        "nav_url": "/labs",
                        "patient_id": order.patient_id if order else None,
                        "user_id": None,
                    }
                )

        if "salary" in types_set:
            s_stmt = (
                select(models.SalaryPayment, models.User)
                .outerjoin(models.User, models.SalaryPayment.user_id == models.User.id)
                .where(
                    models.SalaryPayment.tenant_id == self.tenant_id,
                    models.SalaryPayment.is_reversed.is_(False),
                )
            )
            if start_utc and end_utc:
                s_stmt = s_stmt.where(
                    models.SalaryPayment.payment_date >= start_utc,
                    models.SalaryPayment.payment_date <= end_utc,
                )
            if search and search.strip():
                s = f"%{search.strip()}%"
                s_stmt = s_stmt.where(
                    or_(
                        models.User.username.ilike(s),
                        models.SalaryPayment.notes.ilike(s),
                    )
                )
            source_count, source_amount = await get_source_totals(s_stmt, models.SalaryPayment.amount)
            total_count += source_count
            total_outflow += source_amount
            s_res = (
                await self.db.execute(
                    s_stmt.order_by(models.SalaryPayment.payment_date.desc(), models.SalaryPayment.id.desc()).limit(fetch_limit)
                )
            ).all()
            for salary_payment, user in s_res:
                emp_name = user.username if user else "موظف"
                ts = salary_payment.payment_date.isoformat() if salary_payment.payment_date else ""
                normalized_events.append(
                    {
                        "id": f"salary-{salary_payment.id}",
                        "source_type": "salary",
                        "source_id": salary_payment.id,
                        "timestamp": ts,
                        "direction": "outflow",
                        "amount": float(salary_payment.amount or 0.0),
                        "currency": "EGP",
                        "title": f"راتب: {emp_name}",
                        "subtitle": salary_payment.notes or f"راتب شهر {salary_payment.month}",
                        "badge_text": "راتب موظف",
                        "nav_url": f"/finance/compensation/payroll?month={salary_payment.month}",
                        "patient_id": None,
                        "user_id": salary_payment.user_id,
                    }
                )

        normalized_events.sort(
            key=lambda x: (x["timestamp"] or "", x["source_id"] or 0),
            reverse=True,
        )

        net_flow = total_inflow - total_outflow
        paged_events = normalized_events[skip : skip + limit]
        return {
            "events": paged_events,
            "total_count": total_count,
            "total_inflow": round(total_inflow, 2),
            "total_outflow": round(total_outflow, 2),
            "net_flow": round(net_flow, 2),
            "skip": skip,
            "limit": limit,
        }


# Backwards-compatible alias after consolidating all 5 accounting service layers.
DecimalSafeAccountingService = AccountingService
