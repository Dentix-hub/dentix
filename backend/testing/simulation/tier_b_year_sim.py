"""Tier B 365-day 3-clinic simulation reconciled against IndependentEventOracle (PR-23 / T-072)."""

from __future__ import annotations

import csv
from datetime import date, datetime, time, timedelta
from decimal import Decimal
import hashlib
from io import StringIO
from typing import Any
import uuid
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend import models
from backend.core.money import as_decimal, quantize_money
from backend.services.commission_service import CommissionService
from backend.services.finance_report_service import stream_csv_document
from backend.services.finance_summary_service import FinanceSummaryService
from backend.testing.oracle.event_oracle import (
    IndependentEventOracle,
    find_first_divergence,
)

CLINIC_SPECS: tuple[tuple[int, str, str, tuple[int, ...]], ...] = (
    (23001, "Cairo Clinic", "Africa/Cairo", (1, 2, 3, 4, 6, 8, 10, 11, 12)),
    (23002, "Riyadh Clinic", "Asia/Riyadh", (1, 2, 4, 6, 8, 9, 11, 12)),
    (23003, "London Clinic", "Europe/London", (1, 3, 5, 7, 9, 10, 11, 12)),
)


def _clinic_noon_utc_naive(local_d: date, tz_name: str) -> datetime:
    """Return UTC-naive timestamp corresponding to 12:00 local clinic time (DST-safe)."""
    tz = ZoneInfo(tz_name)
    local_dt = datetime.combine(local_d, time(12, 0), tzinfo=tz)
    return local_dt.astimezone(ZoneInfo("UTC")).replace(tzinfo=None)


async def _sql_external_cash(db: AsyncSession, tenant_id: int) -> Decimal:
    pay_sum = quantize_money(
        as_decimal(
            (
                await db.execute(
                    select(func.coalesce(func.sum(models.Payment.amount), 0)).where(
                        models.Payment.tenant_id == tenant_id,
                        models.Payment.is_voided.is_(False),
                    )
                )
            ).scalar_one()
        )
    )
    refund_sum = quantize_money(
        as_decimal(
            (
                await db.execute(
                    select(
                        func.coalesce(func.sum(models.PatientAccountAdjustment.amount), 0)
                    ).where(
                        models.PatientAccountAdjustment.tenant_id == tenant_id,
                        models.PatientAccountAdjustment.adjustment_type == "refund",
                        models.PatientAccountAdjustment.is_voided.is_(False),
                    )
                )
            ).scalar_one()
        )
    )
    return quantize_money(pay_sum - refund_sum)


async def _sql_net_production(db: AsyncSession, tenant_id: int) -> Decimal:
    gross, disc = (
        await db.execute(
            select(
                func.coalesce(func.sum(models.Treatment.cost), 0),
                func.coalesce(func.sum(models.Treatment.discount), 0),
            ).where(
                models.Treatment.tenant_id == tenant_id,
                models.Treatment.is_deleted.is_(False),
            )
        )
    ).one()
    return quantize_money(as_decimal(gross) - as_decimal(disc))


async def run_tier_b_year_simulation(
    db: AsyncSession,
    *,
    year: int = 2026,
) -> dict[str, Any]:
    """Execute 365 days across 3 clinics on PG 15 and reconcile daily/monthly/yearly/CSV against Oracle."""
    start_day = date(year, 1, 1)
    days_in_year = (date(year, 12, 31) - start_day).days + 1
    assert days_in_year == 365

    execution_counts: dict[str, int] = {
        "clinics": len(CLINIC_SPECS),
        "clinic_days": 0,
        "treatments": 0,
        "payments": 0,
        "voids": 0,
        "refunds": 0,
        "transfers": 0,
        "lab_orders": 0,
        "expenses": 0,
        "period_locks": 0,
        "monthly_snapshots": 0,
        "csv_reconciliations": 0,
        "browser_checkpoints": 0,
    }
    oracle_timeline: list[dict[str, Any]] = []
    observed_timeline: list[dict[str, Any]] = []
    browser_checkpoints: list[dict[str, Any]] = []
    clinic_summaries: list[dict[str, Any]] = []

    for clinic_idx, (tenant_id, clinic_name, tz_name, cp_months) in enumerate(CLINIC_SPECS):
        oracle = IndependentEventOracle()
        comm_svc = CommissionService(db, tenant_id)
        doctor_id = tenant_id * 10 + 1
        patient_ids = [tenant_id * 100 + 1, tenant_id * 100 + 2, tenant_id * 100 + 3]
        lab_id = tenant_id * 10 + 5

        await comm_svc.create_policy(
            doctor_id=doctor_id,
            model="earned_allocations",
            rate=Decimal("0.2500"),
            effective_from=date(year, 1, 1),
            policy_ref=f"tierb-{tenant_id}-v1",
            commit=False,
        )

        daily_rows: list[dict[str, Any]] = []
        yearly_daily_prod_sum = Decimal("0.00")
        yearly_daily_cash_sum = Decimal("0.00")
        current_month = 1

        for day_idx in range(days_in_year):
            local_d = start_day + timedelta(days=day_idx)
            ts = _clinic_noon_utc_naive(local_d, tz_name)
            execution_counts["clinic_days"] += 1

            pid = patient_ids[(day_idx + clinic_idx) % 3]
            gross = Decimal(200 + ((day_idx + clinic_idx * 3) % 5) * 50)
            discount = Decimal("20.00") if (day_idx + clinic_idx) % 4 == 0 else Decimal("0.00")
            pay_amt = Decimal(150 + ((day_idx + clinic_idx) % 4) * 60)

            day_net_prod = quantize_money(gross - discount)
            day_ext_cash = pay_amt

            # 1. Treatment
            db.add(
                models.Treatment(
                    tenant_id=tenant_id,
                    patient_id=pid,
                    doctor_id=doctor_id,
                    procedure="Restorative",
                    cost=gross,
                    discount=discount,
                    date=ts,
                    is_deleted=False,
                )
            )
            oracle.record_charge(pid, gross, discount)
            execution_counts["treatments"] += 1

            # 2. Payment
            pay = models.Payment(
                tenant_id=tenant_id,
                patient_id=pid,
                doctor_id=doctor_id,
                amount=pay_amt,
                date=ts,
                payment_method="cash",
            )
            db.add(pay)
            await db.flush()
            ora_pay_id = f"PAY-{tenant_id}-{day_idx}"
            oracle.record_payment(payment_id=ora_pay_id, patient_id=pid, amount=pay_amt)
            execution_counts["payments"] += 1

            # 3. Every 30th day: void today's payment? No, void cleanly + refund + internal transfer + expense.
            if day_idx > 0 and day_idx % 30 == 0:
                pay.is_voided = True
                pay.void_reason = "tier_b_synthetic_void"
                oracle.void_payment(payment_id=ora_pay_id)
                day_ext_cash = quantize_money(day_ext_cash - pay_amt)
                execution_counts["voids"] += 1

                # Refund on p0 (guaranteed paid history by day 30)
                refund_amt = Decimal("25.00")
                db.add(
                    models.PatientAccountAdjustment(
                        tenant_id=tenant_id,
                        patient_id=patient_ids[0],
                        adjustment_type="refund",
                        amount=refund_amt,
                        date=ts,
                        created_by_user_id=doctor_id,
                    )
                )
                oracle.record_adjustment(
                    adjustment_type="refund",
                    patient_id=patient_ids[0],
                    amount=refund_amt,
                )
                day_ext_cash = quantize_money(day_ext_cash - refund_amt)
                execution_counts["refunds"] += 1

                # Internal transfer p0 -> p1 (external cash invariant == 0!)
                xfer_amt = Decimal("15.00")
                gid = str(uuid.uuid4())
                db.add_all(
                    [
                        models.PatientAccountAdjustment(
                            tenant_id=tenant_id,
                            patient_id=patient_ids[0],
                            adjustment_type="transfer_out",
                            amount=xfer_amt,
                            counterparty_patient_id=patient_ids[1],
                            transfer_group_id=gid,
                            date=ts,
                            created_by_user_id=doctor_id,
                        ),
                        models.PatientAccountAdjustment(
                            tenant_id=tenant_id,
                            patient_id=patient_ids[1],
                            adjustment_type="transfer_in",
                            amount=xfer_amt,
                            counterparty_patient_id=patient_ids[0],
                            transfer_group_id=gid,
                            date=ts,
                            created_by_user_id=doctor_id,
                        ),
                    ]
                )
                oracle.record_adjustment(
                    adjustment_type="transfer",
                    patient_id=patient_ids[0],
                    counterparty_patient_id=patient_ids[1],
                    amount=xfer_amt,
                )
                execution_counts["transfers"] += 1

                exp_amt = Decimal("80.00")
                db.add(
                    models.Expense(
                        tenant_id=tenant_id,
                        item_name=f"Supplies Day {day_idx}",
                        cost=exp_amt,
                        category="Supplies",
                        date=ts,
                    )
                )
                oracle.record_expense(exp_amt)
                execution_counts["expenses"] += 1

            # 4. Every 45th day: lab order + payment
            if day_idx > 0 and day_idx % 45 == 0:
                lab_cost = Decimal("120.00")
                lo = models.LabOrder(
                    tenant_id=tenant_id,
                    patient_id=pid,
                    laboratory_id=lab_id,
                    work_type="Crown",
                    cost=lab_cost,
                    price_to_patient=Decimal("0.00"),
                    status="completed",
                    order_date=ts,
                    doctor_id=doctor_id,
                )
                db.add(lo)
                await db.flush()
                db.add(
                    models.LabPayment(
                        tenant_id=tenant_id,
                        laboratory_id=lab_id,
                        lab_order_id=lo.id,
                        amount=lab_cost,
                        method="Cash",
                        date=ts,
                    )
                )
                oracle.record_lab_cost(lab_cost)
                oracle.record_lab_payment(lab_cost)
                execution_counts["lab_orders"] += 1

            yearly_daily_prod_sum = quantize_money(yearly_daily_prod_sum + day_net_prod)
            yearly_daily_cash_sum = quantize_money(yearly_daily_cash_sum + day_ext_cash)
            daily_rows.append(
                {
                    "date": local_d.isoformat(),
                    "net_production": day_net_prod,
                    "external_cash": day_ext_cash,
                }
            )

            next_day = local_d + timedelta(days=1)
            is_month_end = next_day.month != current_month or day_idx == days_in_year - 1
            if is_month_end:
                await db.flush()
                period_month = f"{year:04d}-{current_month:02d}"
                await comm_svc.close_period(period_month, closed_by_user_id=doctor_id, commit=False)
                execution_counts["period_locks"] += 1

                fin = FinanceSummaryService(db, tenant_id)
                sql_pos = await fin.get_patient_position_totals()
                sql_cash = await _sql_external_cash(db, tenant_id)
                sql_prod = await _sql_net_production(db, tenant_id)

                ora_pos = oracle.receivables_and_liabilities()
                ora_cash = oracle.external_cash_collections_net()
                ora_prod = yearly_daily_prod_sum

                event_id = f"{tenant_id}:{period_month}"
                ora_entry = {
                    "event_id": event_id,
                    "gross_receivables": f"{ora_pos['gross_receivables']:.2f}",
                    "patient_credit_liabilities": f"{ora_pos['patient_credit_liabilities']:.2f}",
                    "net_position": f"{ora_pos['net_position']:.2f}",
                    "external_cash_net": f"{ora_cash:.2f}",
                    "net_production": f"{ora_prod:.2f}",
                }
                obs_entry = {
                    "event_id": event_id,
                    "gross_receivables": f"{sql_pos['gross_receivables']:.2f}",
                    "patient_credit_liabilities": f"{sql_pos['patient_credit_liabilities']:.2f}",
                    "net_position": f"{sql_pos['net_position']:.2f}",
                    "external_cash_net": f"{sql_cash:.2f}",
                    "net_production": f"{sql_prod:.2f}",
                }
                oracle_timeline.append(ora_entry)
                observed_timeline.append(obs_entry)
                execution_counts["monthly_snapshots"] += 1

                if current_month in cp_months:
                    csv_bytes = b"".join(
                        stream_csv_document(
                            columns=[
                                ("date", "date"),
                                ("net_production", "net_production"),
                                ("external_cash", "external_cash"),
                            ],
                            rows=daily_rows,
                            metadata={"clinic": clinic_name, "period": period_month},
                            chunk_size=100,
                        )
                    )
                    sha = hashlib.sha256(csv_bytes).hexdigest()[:16]
                    browser_checkpoints.append(
                        {
                            "checkpoint_id": f"{tenant_id}-{period_month}",
                            "clinic_name": clinic_name,
                            "timezone": tz_name,
                            "period_month": period_month,
                            "gross_receivables": obs_entry["gross_receivables"],
                            "patient_credit_liabilities": obs_entry["patient_credit_liabilities"],
                            "net_position": obs_entry["net_position"],
                            "external_cash_net": obs_entry["external_cash_net"],
                            "net_production": obs_entry["net_production"],
                            "csv_sha16": sha,
                        }
                    )
                    execution_counts["browser_checkpoints"] += 1

                current_month = next_day.month

        await db.commit()

        # Reconcile yearly CSV export back against daily sums & SQL totals.
        yearly_csv = b"".join(
            stream_csv_document(
                columns=[
                    ("date", "date"),
                    ("net_production", "net_production"),
                    ("external_cash", "external_cash"),
                ],
                rows=daily_rows,
                chunk_size=120,
            )
        ).decode("utf-8-sig")
        reader = csv.DictReader(StringIO(yearly_csv))
        csv_prod_sum = Decimal("0.00")
        csv_cash_sum = Decimal("0.00")
        csv_rows = 0
        for row in reader:
            csv_prod_sum = quantize_money(csv_prod_sum + Decimal(row["net_production"]))
            csv_cash_sum = quantize_money(csv_cash_sum + Decimal(row["external_cash"]))
            csv_rows += 1
        assert csv_rows == 365
        assert csv_prod_sum == yearly_daily_prod_sum == await _sql_net_production(db, tenant_id)
        assert csv_cash_sum == yearly_daily_cash_sum == await _sql_external_cash(db, tenant_id)
        execution_counts["csv_reconciliations"] += 1

        clinic_summaries.append(
            {
                "tenant_id": tenant_id,
                "clinic_name": clinic_name,
                "timezone": tz_name,
                "days": 365,
                "yearly_net_production": f"{yearly_daily_prod_sum:.2f}",
                "yearly_external_cash_net": f"{yearly_daily_cash_sum:.2f}",
            }
        )

    divergence = find_first_divergence(oracle_timeline, observed_timeline)
    assert divergence is None, f"First divergence detected: {divergence}"
    assert len(browser_checkpoints) == 25

    return {
        "year": year,
        "execution_counts": execution_counts,
        "first_divergence": divergence,
        "clinics": clinic_summaries,
        "browser_checkpoints": browser_checkpoints,
    }
