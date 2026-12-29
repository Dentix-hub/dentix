"""Unified tenant-local financial and AI/admin analytics service."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Any, Dict

from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend import models
from backend.core.money import as_decimal, quantize_money
from backend.services.accounting_service import build_period_active_payment_predicate
from backend.services.patient_account_adjustment_service import (
    active_adjustment_filter,
    query_adjustment_summary_totals,
)
from backend.services.tenant_time_service import get_tenant_time_context
from backend.utils.tenant_time import resolve_timezone, tenant_day_utc_bounds_naive


class AnalyticsService:
    """Business logic for analytics & reporting aligned to tenant-local dates."""

    def __init__(self, db: AsyncSession, tenant_id: int):
        self.db = db
        self.tenant_id = tenant_id

    async def _period_dates(self, period: str) -> tuple[date | None, date | None]:
        context = await get_tenant_time_context(self.db, self.tenant_id)
        today = context.business_date
        normalized = (period or "").lower()
        if normalized == "today":
            return today, today
        if normalized in {"week", "this_week"}:
            # Finance V2/MENA week starts on Saturday.
            days_since_saturday = (today.weekday() - 5) % 7
            return today - timedelta(days=days_since_saturday), today
        if normalized in {"month", "this_month"}:
            return today.replace(day=1), today
        if normalized in {"year", "this_year"}:
            return today.replace(month=1, day=1), today
        return None, None

    async def _date_bounds(self, start_day: date, end_day: date):
        context = await get_tenant_time_context(self.db, self.tenant_id)
        utc_start, _ = tenant_day_utc_bounds_naive(
            context.timezone_name,
            local_date=start_day,
        )
        _, utc_end = tenant_day_utc_bounds_naive(
            context.timezone_name,
            local_date=end_day,
        )
        local_start = datetime.combine(start_day, time.min)
        local_end = datetime.combine(end_day + timedelta(days=1), time.min)
        return context, utc_start, utc_end, local_start, local_end

    async def get_doctor_ranking(self, period: str, metric: str) -> Dict[str, Any]:
        """Rank providers by active net production or unique active patients."""
        start_day, end_day = await self._period_dates(period)
        stmt = (
            select(models.User.username)
            .join(models.Treatment, models.User.id == models.Treatment.doctor_id)
            .join(models.Patient, models.Treatment.patient_id == models.Patient.id)
            .where(
                models.User.tenant_id == self.tenant_id,
                models.Patient.tenant_id == self.tenant_id,
                models.Patient.is_deleted == False,  # noqa: E712
                models.Treatment.is_deleted == False,  # noqa: E712
            )
        )
        if start_day and end_day:
            _, utc_start, utc_end, _, _ = await self._date_bounds(start_day, end_day)
            stmt = stmt.where(
                models.Treatment.date >= utc_start,
                models.Treatment.date < utc_end,
            )

        if metric == "revenue":
            stmt = stmt.add_columns(
                func.sum(models.Treatment.cost - models.Treatment.discount).label("score")
            )
        elif metric == "patients":
            stmt = stmt.add_columns(
                func.count(func.distinct(models.Treatment.patient_id)).label("score")
            )
        else:
            return {"period": period, "metric": metric, "ranking": []}

        rows = (
            await self.db.execute(
                stmt.group_by(models.User.id, models.User.username)
                .order_by(desc("score"))
            )
        ).all()
        return {
            "period": period,
            "metric": metric,
            "ranking": [
                {"name": row[0], "value": float(row[1] or 0)}
                for row in rows
            ],
        }

    async def get_top_procedures(self, period: str, limit: int = 5) -> Dict[str, Any]:
        """Get active procedures with authoritative net production."""
        start_day, end_day = await self._period_dates(period)
        stmt = (
            select(
                models.Treatment.procedure,
                func.count(models.Treatment.id).label("count"),
                func.sum(models.Treatment.cost - models.Treatment.discount).label("revenue"),
            )
            .join(models.Patient, models.Treatment.patient_id == models.Patient.id)
            .where(
                models.Patient.tenant_id == self.tenant_id,
                models.Patient.is_deleted == False,  # noqa: E712
                models.Treatment.is_deleted == False,  # noqa: E712
            )
        )
        if start_day and end_day:
            _, utc_start, utc_end, _, _ = await self._date_bounds(start_day, end_day)
            stmt = stmt.where(
                models.Treatment.date >= utc_start,
                models.Treatment.date < utc_end,
            )
        rows = (
            await self.db.execute(
                stmt.group_by(models.Treatment.procedure)
                .order_by(desc("count"))
                .limit(limit)
            )
        ).all()
        return {
            "period": period,
            "top_procedures": [
                {
                    "name": row[0],
                    "count": int(row[1] or 0),
                    "revenue": float(row[2] or 0),
                }
                for row in rows
                if row[0]
            ],
        }

    async def get_revenue_trend(self, period: str) -> Dict[str, Any]:
        """Bucket collected cash by tenant-local day/month."""
        context = await get_tenant_time_context(self.db, self.tenant_id)
        today = context.business_date
        normalized = (period or "").lower()
        if normalized == "year":
            start_day = today.replace(month=1, day=1)
            group_monthly = True
        elif normalized in {"week", "this_week"}:
            start_day, _ = await self._period_dates("week")
            group_monthly = False
        else:
            start_day = today.replace(day=1)
            group_monthly = False

        _, utc_start, utc_end, _, _ = await self._date_bounds(start_day, today)
        active_payment_predicate = await build_period_active_payment_predicate(
            self.db,
            self.tenant_id,
            timezone_name=context.timezone_name,
            local_start=start_day,
            local_end=today,
        )
        payment_rows = (
            await self.db.execute(
                select(models.Payment.date, models.Payment.amount)
                .join(models.Patient, models.Payment.patient_id == models.Patient.id)
                .where(
                    models.Patient.tenant_id == self.tenant_id,
                    active_payment_predicate,
                    models.Payment.date >= utc_start,
                    models.Payment.date < utc_end,
                )
            )
        ).all()
        refund_rows = (
            await self.db.execute(
                select(
                    models.PatientAccountAdjustment.date,
                    models.PatientAccountAdjustment.amount,
                )
                .join(
                    models.Patient,
                    models.PatientAccountAdjustment.patient_id == models.Patient.id,
                )
                .where(
                    models.Patient.tenant_id == self.tenant_id,
                    models.PatientAccountAdjustment.tenant_id == self.tenant_id,
                    active_adjustment_filter(),
                    models.PatientAccountAdjustment.adjustment_type == "refund",
                    models.PatientAccountAdjustment.date >= utc_start,
                    models.PatientAccountAdjustment.date < utc_end,
                )
            )
        ).all()

        tenant_tz = resolve_timezone(context.timezone_name)
        buckets: dict[str, Decimal] = {}
        for timestamp, amount in payment_rows:
            if timestamp is None:
                continue
            aware_utc = (
                timestamp.replace(tzinfo=timezone.utc)
                if timestamp.tzinfo is None
                else timestamp.astimezone(timezone.utc)
            )
            local_day = aware_utc.astimezone(tenant_tz).date()
            key = local_day.strftime("%Y-%m") if group_monthly else local_day.isoformat()
            buckets[key] = buckets.get(key, Decimal("0.00")) + as_decimal(amount)

        for timestamp, amount in refund_rows:
            if timestamp is None:
                continue
            aware_utc = (
                timestamp.replace(tzinfo=timezone.utc)
                if timestamp.tzinfo is None
                else timestamp.astimezone(timezone.utc)
            )
            local_day = aware_utc.astimezone(tenant_tz).date()
            key = local_day.strftime("%Y-%m") if group_monthly else local_day.isoformat()
            buckets[key] = buckets.get(key, Decimal("0.00")) - as_decimal(amount)

        return {
            "period": period,
            "trend": [
                {"date": key, "revenue": float(quantize_money(buckets[key]))}
                for key in sorted(buckets)
            ],
        }

    async def get_dashboard_summary(self, period: str, include_revenue: bool = True) -> Dict[str, Any]:
        """Return tenant-local high-level AI dashboard stats."""
        start_day, end_day = await self._period_dates(period)
        is_bounded = start_day is not None and end_day is not None
        if not is_bounded:
            context = await get_tenant_time_context(self.db, self.tenant_id)
            end_day = context.business_date
            start_day = date(1970, 1, 1)
        context, utc_start, utc_end, local_start, local_end = await self._date_bounds(
            start_day,
            end_day,
        )

        total_patients = await self.db.scalar(
            select(func.count(models.Patient.id)).where(
                models.Patient.tenant_id == self.tenant_id,
                models.Patient.is_deleted == False,  # noqa: E712
            )
        ) or 0
        new_patients = await self.db.scalar(
            select(func.count(models.Patient.id)).where(
                models.Patient.tenant_id == self.tenant_id,
                models.Patient.is_deleted == False,  # noqa: E712
                models.Patient.created_at >= utc_start,
                models.Patient.created_at < utc_end,
            )
        ) or 0
        period_appointments = await self.db.scalar(
            select(func.count(models.Appointment.id))
            .join(models.Patient, models.Appointment.patient_id == models.Patient.id)
            .where(
                models.Patient.tenant_id == self.tenant_id,
                models.Patient.is_deleted == False,  # noqa: E712
                models.Appointment.is_deleted == False,  # noqa: E712
                models.Appointment.date_time >= local_start,
                models.Appointment.date_time < local_end,
            )
        ) or 0

        summary: Dict[str, Any] = {
            "period": period,
            "total_patients": int(total_patients),
            "new_patients": int(new_patients),
            "period_appointments": int(period_appointments),
        }

        if include_revenue:
            active_payment_predicate = (
                await build_period_active_payment_predicate(
                    self.db,
                    self.tenant_id,
                    timezone_name=context.timezone_name,
                    local_start=start_day,
                    local_end=end_day,
                )
                if is_bounded
                else models.Payment.is_voided.is_(False)
            )
            period_payments = await self.db.scalar(
                select(func.sum(models.Payment.amount))
                .join(models.Patient, models.Payment.patient_id == models.Patient.id)
                .where(
                    models.Patient.tenant_id == self.tenant_id,
                    active_payment_predicate,
                    models.Payment.date >= utc_start,
                    models.Payment.date < utc_end,
                )
            ) or 0
            adj = await query_adjustment_summary_totals(
                self.db,
                self.tenant_id,
                start=utc_start,
                end=utc_end,
                end_exclusive=True,
                include_archived_patients=True,
            )
            summary["period_revenue"] = float(
                quantize_money(as_decimal(period_payments) + adj["external_cash_delta"])
            )

        return summary

    async def get_clinic_summary(self) -> Dict[str, Any]:
        """Get clinic info and counts."""
        stmt_tenant = select(models.Tenant).where(models.Tenant.id == self.tenant_id)
        tenant = (await self.db.execute(stmt_tenant)).scalar_one_or_none()
        if not tenant:
            return None

        stmt_users = select(func.count(models.User.id)).where(models.User.tenant_id == self.tenant_id)
        users_count = await self.db.scalar(stmt_users) or 0

        stmt_patients = select(func.count(models.Patient.id)).where(models.Patient.tenant_id == self.tenant_id)
        patients_count = await self.db.scalar(stmt_patients) or 0

        return {
            "name": tenant.name,
            "logo": tenant.logo,
            "users_count": users_count,
            "patients_count": patients_count,
            "subscription_status": tenant.subscription_status,
            "created_at": str(tenant.created_at),
        }

    async def get_ai_stats(self, period: str) -> Dict[str, Any]:
        """Get AI usage statistics."""
        stmt = select(models.AIUsageLog).where(
            models.AIUsageLog.tenant_id == self.tenant_id
        )

        # Date Filter
        if period == "week":
            start_date = datetime.now() - timedelta(days=7)
            stmt = stmt.where(models.AIUsageLog.created_at >= start_date)
        elif period == "month":
            start_date = datetime.now() - timedelta(days=30)
            stmt = stmt.where(models.AIUsageLog.created_at >= start_date)
        elif period == "today":
            today_start = datetime.now().replace(
                hour=0, minute=0, second=0, microsecond=0
            )
            stmt = stmt.where(models.AIUsageLog.created_at >= today_start)

        res = await self.db.execute(stmt)
        logs = res.scalars().all()

        total_requests = len(logs)
        success_count = sum(1 for log in logs if log.success)
        latencies = [
            float(log.execution_time_ms)
            for log in logs
            if log.execution_time_ms is not None
        ]
        avg_latency = (
            sum(latencies) / len(latencies)
            if latencies
            else None
        )

        # Top tools
        tool_counts = {}
        for log in logs:
            if log.response_tool:
                tool_counts[log.response_tool] = (
                    tool_counts.get(log.response_tool, 0) + 1
                )

        top_tools = sorted(tool_counts.items(), key=lambda x: x[1], reverse=True)[:3]

        return {
            "period": period,
            "total": total_requests,
            "success": success_count,
            "avg_latency": avg_latency,
            "top_tools": [{"name": k, "count": v} for k, v in top_tools],
        }

    async def _named_comparison_period(self, name: str, today: date) -> tuple[date, date]:
        if name == "this_week":
            days_since_saturday = (today.weekday() - 5) % 7
            return today - timedelta(days=days_since_saturday), today
        if name == "last_week":
            days_since_saturday = (today.weekday() - 5) % 7
            this_start = today - timedelta(days=days_since_saturday)
            return this_start - timedelta(days=7), this_start - timedelta(days=1)
        if name == "this_month":
            return today.replace(day=1), today
        if name == "last_month":
            first_this = today.replace(day=1)
            last_prev = first_this - timedelta(days=1)
            return last_prev.replace(day=1), last_prev
        return today - timedelta(days=29), today

    async def compare_periods(
        self,
        period1: str,
        period2: str,
        metric: str,
    ) -> Dict[str, Any]:
        context = await get_tenant_time_context(self.db, self.tenant_id)
        start1, end1 = await self._named_comparison_period(period1, context.business_date)
        start2, end2 = await self._named_comparison_period(period2, context.business_date)

        async def calculate_metric(start_day: date, end_day: date):
            _, utc_start, utc_end, local_start, local_end = await self._date_bounds(
                start_day,
                end_day,
            )
            if metric == "revenue":
                active_payment_predicate = await build_period_active_payment_predicate(
                    self.db,
                    self.tenant_id,
                    timezone_name=context.timezone_name,
                    local_start=start_day,
                    local_end=end_day,
                )
                stmt = (
                    select(func.sum(models.Payment.amount))
                    .join(models.Patient, models.Payment.patient_id == models.Patient.id)
                    .where(
                        models.Patient.tenant_id == self.tenant_id,
                        active_payment_predicate,
                        models.Payment.date >= utc_start,
                        models.Payment.date < utc_end,
                    )
                )
                raw_payments = await self.db.scalar(stmt) or 0
                adj = await query_adjustment_summary_totals(
                    self.db,
                    self.tenant_id,
                    start=utc_start,
                    end=utc_end,
                    end_exclusive=True,
                    include_archived_patients=True,
                )
                return quantize_money(as_decimal(raw_payments) + adj["external_cash_delta"])
            elif metric == "patients":
                stmt = select(func.count(models.Patient.id)).where(
                    models.Patient.tenant_id == self.tenant_id,
                    models.Patient.is_deleted == False,  # noqa: E712
                    models.Patient.created_at >= utc_start,
                    models.Patient.created_at < utc_end,
                )
            else:
                stmt = (
                    select(func.count(models.Appointment.id))
                    .join(models.Patient, models.Appointment.patient_id == models.Patient.id)
                    .where(
                        models.Patient.tenant_id == self.tenant_id,
                        models.Patient.is_deleted == False,  # noqa: E712
                        models.Appointment.is_deleted == False,  # noqa: E712
                        models.Appointment.date_time >= local_start,
                        models.Appointment.date_time < local_end,
                    )
                )
            return await self.db.scalar(stmt) or 0

        value1 = float(await calculate_metric(start1, end1))
        value2 = float(await calculate_metric(start2, end2))
        if value2 > 0:
            change_pct = ((value1 - value2) / value2) * 100
        elif value1 > 0:
            change_pct = 100.0
        else:
            change_pct = 0.0

        return {
            "metric": metric,
            "period1": {"name": period1, "value": value1},
            "period2": {"name": period2, "value": value2},
            "change_percent": change_pct,
        }
