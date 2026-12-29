"""Focused unit tests for R-013 cash reporting fixes (voids, refunds, archived transfers, Decimal, TZ)."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import uuid

import pytest

from backend import models
from backend.crud import billing as crud_billing
from backend.crud import reporting as crud_reporting
from backend.routers import metrics as metrics_router
from backend.services.accounting_service import AccountingService


def _utc_now_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.mark.asyncio
async def test_r013_unit_void_refund_archived_transfer_and_rounding(async_db_session):
    """Hand-worked Decimal arithmetic:
    - Active payments: 100.10 + 200.25 = 300.35
    - Voided payment: 500.00 (excluded)
    - Active refund: 50.15 (deducted)
    - Voided refund: 10.00 (excluded)
    - Archived patient transfer_out 120.00 <-> active patient transfer_in 120.00 (excluded from clinic cash)
    Expected clinic cash = 300.35 - 50.15 = 250.20
    Expected active patient cash = 250.20 + 120.00 = 370.20
    """
    now = _utc_now_naive()
    today = now.date()
    today_iso = today.isoformat()
    suffix = uuid.uuid4().hex[:6]

    tenant = models.Tenant(name=f"R013 Unit {suffix}", timezone="UTC", is_active=True)
    async_db_session.add(tenant)
    await async_db_session.flush()

    admin = models.User(
        username=f"r013_adm_{suffix}",
        email=f"r013_adm_{suffix}@test.invalid",
        hashed_password="hash",
        role="admin",
        tenant_id=tenant.id,
        is_active=True,
    )
    doc = models.User(
        username=f"r013_doc_{suffix}",
        email=f"r013_doc_{suffix}@test.invalid",
        hashed_password="hash",
        role="doctor",
        tenant_id=tenant.id,
        is_active=True,
    )
    async_db_session.add_all([admin, doc])
    await async_db_session.flush()

    p_active = models.Patient(
        tenant_id=tenant.id, name="Active", age=30, phone="01000000011",
        medical_history="", notes="", assigned_doctor_id=doc.id, is_deleted=False,
    )
    p_arch = models.Patient(
        tenant_id=tenant.id, name="Archived", age=30, phone="01000000012",
        medical_history="", notes="", assigned_doctor_id=doc.id, is_deleted=True,
    )
    async_db_session.add_all([p_active, p_arch])
    await async_db_session.flush()

    grp = str(uuid.uuid4())
    async_db_session.add_all(
        [
            models.Payment(
                tenant_id=tenant.id, patient_id=p_active.id, doctor_id=doc.id,
                amount=Decimal("100.10"), date=now, is_voided=False,
            ),
            models.Payment(
                tenant_id=tenant.id, patient_id=p_active.id, doctor_id=doc.id,
                amount=Decimal("200.25"), date=now, is_voided=False,
            ),
            models.Payment(
                tenant_id=tenant.id, patient_id=p_active.id, doctor_id=doc.id,
                amount=Decimal("500.00"), date=now, is_voided=True, void_reason="dup",
            ),
            models.PatientAccountAdjustment(
                tenant_id=tenant.id, patient_id=p_active.id, doctor_id=doc.id,
                adjustment_type="refund", amount=Decimal("50.15"), date=now,
                created_by_user_id=admin.id, is_voided=False,
            ),
            models.PatientAccountAdjustment(
                tenant_id=tenant.id, patient_id=p_active.id, doctor_id=doc.id,
                adjustment_type="refund", amount=Decimal("10.00"), date=now,
                created_by_user_id=admin.id, is_voided=True, void_reason="undo",
            ),
            models.PatientAccountAdjustment(
                tenant_id=tenant.id, patient_id=p_arch.id, counterparty_patient_id=p_active.id,
                transfer_group_id=grp, adjustment_type="transfer_out", amount=Decimal("120.00"),
                date=now, created_by_user_id=admin.id, is_voided=False,
            ),
            models.PatientAccountAdjustment(
                tenant_id=tenant.id, patient_id=p_active.id, counterparty_patient_id=p_arch.id,
                transfer_group_id=grp, adjustment_type="transfer_in", amount=Decimal("120.00"),
                date=now, created_by_user_id=admin.id, is_voided=False,
            ),
        ]
    )
    await async_db_session.commit()

    rep_dash = await crud_reporting.get_dashboard_stats(
        async_db_session, tenant.id, timezone_name="UTC", business_date=today
    )
    bill_dash = await crud_billing.get_dashboard_stats(async_db_session, tenant.id)
    prof = await metrics_router.get_profitability(
        period="30d", db=async_db_session, current_user=admin
    )
    trend = await metrics_router.get_profitability_trend(
        period="7d", start_date=today_iso, end_date=today_iso,
        db=async_db_session, current_user=admin,
    )
    acct = AccountingService(async_db_session, tenant.id)
    start_m, end_m = acct.parse_date_range(today_iso, today_iso)
    clinic_collected = await acct.get_total_collected(start_m, end_m)
    patient_collected = await acct.get_total_collected(start_m, end_m, patient_id=p_active.id)

    assert Decimal(str(rep_dash["total_received"])) == Decimal("250.20")
    assert Decimal(str(rep_dash["today_received"])) == Decimal("250.20")
    assert Decimal(str(next(d for d in rep_dash["revenue_chart"] if d["name"] == today_iso)["revenue"])) == Decimal("250.20")
    assert Decimal(str(bill_dash["total_received"])) == Decimal("250.20")
    assert Decimal(str(bill_dash["today_received"])) == Decimal("250.20")
    assert Decimal(str(next(d for d in bill_dash["revenue_chart"] if d["name"] == today_iso)["revenue"])) == Decimal("250.20")
    assert Decimal(str(prof["data"]["revenue"])) == Decimal("250.20")
    assert Decimal(str(trend["data"]["timeline"][0]["revenue"])) == Decimal("250.20")
    assert Decimal(str(clinic_collected)) == Decimal("250.20")
    assert Decimal(str(patient_collected)) == Decimal("370.20")


@pytest.mark.asyncio
async def test_r013_unit_profitability_trend_respects_cairo_timezone_and_rounding(async_db_session):
    suffix = uuid.uuid4().hex[:6]
    tenant = models.Tenant(name=f"R013 TZ {suffix}", timezone="Africa/Cairo", is_active=True)
    async_db_session.add(tenant)
    await async_db_session.flush()

    admin = models.User(
        username=f"r013_tz_adm_{suffix}",
        email=f"r013_tz_adm_{suffix}@test.invalid",
        hashed_password="hash",
        role="admin",
        tenant_id=tenant.id,
        is_active=True,
    )
    patient = models.Patient(
        tenant_id=tenant.id, name="TZ Patient", age=32, phone="01000000021",
        medical_history="", notes="", is_deleted=False,
    )
    async_db_session.add_all([admin, patient])
    await async_db_session.flush()

    # 2026-08-17 21:30 UTC == 2026-08-18 00:30 Cairo
    async_db_session.add_all(
        [
            models.Payment(
                tenant_id=tenant.id, patient_id=patient.id, amount=Decimal("300.00"),
                date=datetime(2026, 8, 17, 21, 30, 0), is_voided=False,
            ),
            models.Payment(
                tenant_id=tenant.id, patient_id=patient.id, amount=Decimal("500.00"),
                date=datetime(2026, 8, 17, 21, 45, 0), is_voided=True, void_reason="voided",
            ),
            models.PatientAccountAdjustment(
                tenant_id=tenant.id, patient_id=patient.id, adjustment_type="refund",
                amount=Decimal("40.00"), date=datetime(2026, 8, 17, 22, 0, 0),
                created_by_user_id=admin.id, is_voided=False,
            ),
            models.Expense(
                tenant_id=tenant.id, item_name="Gloves", cost=Decimal("60.00"),
                category="Supplies", date=date(2026, 8, 18),
            ),
            # 2026-08-18 21:30 UTC == 2026-08-19 00:30 Cairo (excluded from 2026-08-18)
            models.Payment(
                tenant_id=tenant.id, patient_id=patient.id, amount=Decimal("900.00"),
                date=datetime(2026, 8, 18, 21, 30, 0), is_voided=False,
            ),
        ]
    )
    await async_db_session.commit()

    trend = await metrics_router.get_profitability_trend(
        period="30d", start_date="2026-08-18", end_date="2026-08-18",
        db=async_db_session, current_user=admin,
    )
    assert trend["data"]["timeline"] == [
        {"date": "2026-08-18", "revenue": 260.0, "expenses": 60.0, "net_profit": 200.0}
    ]


@pytest.mark.asyncio
async def test_r013_unit_profitability_caps_future_and_preserves_in_window_controls(async_db_session):
    """Rolling 30d profitability excludes both >30d past and future-dated records."""
    now = _utc_now_naive()
    past_dt = now - timedelta(days=35)
    future_dt = now + timedelta(days=3)
    suffix = uuid.uuid4().hex[:6]

    tenant = models.Tenant(name=f"R013 Bounds {suffix}", timezone="UTC", is_active=True)
    async_db_session.add(tenant)
    await async_db_session.flush()

    admin = models.User(
        username=f"r013_bnd_adm_{suffix}",
        email=f"r013_bnd_adm_{suffix}@test.invalid",
        hashed_password="hash",
        role="admin",
        tenant_id=tenant.id,
        is_active=True,
    )
    patient = models.Patient(
        tenant_id=tenant.id, name="Bounds Patient", age=30, phone="01000000031",
        medical_history="", notes="", is_deleted=False,
    )
    lab = models.Laboratory(tenant_id=tenant.id, name=f"Bounds Lab {suffix}", is_active=True)
    async_db_session.add_all([admin, patient, lab])
    await async_db_session.flush()

    async_db_session.add_all(
        [
            # In-window controls
            models.Payment(tenant_id=tenant.id, patient_id=patient.id, amount=Decimal("400.00"), date=now, is_voided=False),
            models.PatientAccountAdjustment(
                tenant_id=tenant.id, patient_id=patient.id, adjustment_type="refund",
                amount=Decimal("50.00"), date=now, created_by_user_id=admin.id, is_voided=False,
            ),
            models.Expense(tenant_id=tenant.id, item_name="Now Exp", cost=Decimal("80.00"), category="Supplies", date=now.date()),
            models.LabPayment(tenant_id=tenant.id, laboratory_id=lab.id, amount=Decimal("60.00"), date=now),
            # Past out-of-window (>30d ago)
            models.Payment(tenant_id=tenant.id, patient_id=patient.id, amount=Decimal("700.00"), date=past_dt, is_voided=False),
            models.PatientAccountAdjustment(
                tenant_id=tenant.id, patient_id=patient.id, adjustment_type="refund",
                amount=Decimal("40.00"), date=past_dt, created_by_user_id=admin.id, is_voided=False,
            ),
            models.Expense(tenant_id=tenant.id, item_name="Past Exp", cost=Decimal("90.00"), category="Supplies", date=past_dt.date()),
            models.LabPayment(tenant_id=tenant.id, laboratory_id=lab.id, amount=Decimal("70.00"), date=past_dt),
            # Future out-of-window (+3d)
            models.Payment(tenant_id=tenant.id, patient_id=patient.id, amount=Decimal("125.00"), date=future_dt, is_voided=False),
            models.PatientAccountAdjustment(
                tenant_id=tenant.id, patient_id=patient.id, adjustment_type="refund",
                amount=Decimal("35.00"), date=future_dt, created_by_user_id=admin.id, is_voided=False,
            ),
            models.Expense(tenant_id=tenant.id, item_name="Fut Exp", cost=Decimal("210.00"), category="Supplies", date=future_dt.date()),
            models.LabPayment(tenant_id=tenant.id, laboratory_id=lab.id, amount=Decimal("175.00"), date=future_dt),
        ]
    )
    await async_db_session.commit()

    prof = await metrics_router.get_profitability(
        period="30d", db=async_db_session, current_user=admin
    )
    data = prof["data"]
    assert Decimal(str(data["revenue"])) == Decimal("350.00")
    assert Decimal(str(data["breakdown"]["expenses"])) == Decimal("80.00")
    assert Decimal(str(data["breakdown"]["lab_costs"])) == Decimal("60.00")
    assert Decimal(str(data["total_costs"])) == Decimal("140.00")
    assert Decimal(str(data["net_profit"])) == Decimal("210.00")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case_id,tz_name,fixed_utc,period,expense_rows,expected_expenses",
    [
        (
            "cairo_aug_30d",
            "Africa/Cairo",
            datetime(2026, 8, 18, 22, 30, tzinfo=timezone.utc),
            "30d",
            [
                (date(2026, 7, 19), Decimal("40.00")),
                (date(2026, 7, 20), Decimal("15.00")),
                (date(2026, 8, 19), Decimal("25.00")),
                (date(2026, 8, 20), Decimal("100.00")),
            ],
            Decimal("40.00"),
        ),
        (
            "utc_aug_30d",
            "UTC",
            datetime(2026, 8, 18, 22, 30, tzinfo=timezone.utc),
            "30d",
            [
                (date(2026, 7, 18), Decimal("40.00")),
                (date(2026, 7, 19), Decimal("15.00")),
                (date(2026, 8, 18), Decimal("30.00")),
                (date(2026, 8, 19), Decimal("25.00")),
            ],
            Decimal("45.00"),
        ),
        (
            "new_york_west_30d",
            "America/New_York",
            datetime(2026, 8, 19, 2, 30, tzinfo=timezone.utc),
            "30d",
            [
                (date(2026, 7, 18), Decimal("40.00")),
                (date(2026, 7, 19), Decimal("15.00")),
                (date(2026, 8, 18), Decimal("30.00")),
                (date(2026, 8, 19), Decimal("25.00")),
            ],
            Decimal("45.00"),
        ),
        (
            "new_york_dst_7d",
            "America/New_York",
            datetime(2026, 11, 2, 4, 30, tzinfo=timezone.utc),
            "7d",
            [
                (date(2026, 10, 25), Decimal("40.00")),
                (date(2026, 10, 26), Decimal("15.00")),
                (date(2026, 11, 1), Decimal("25.00")),
                (date(2026, 11, 2), Decimal("100.00")),
            ],
            Decimal("40.00"),
        ),
    ],
)
async def test_r013_unit_profitability_expense_bounds_tenant_timezone(
    async_db_session,
    monkeypatch,
    case_id,
    tz_name,
    fixed_utc,
    period,
    expense_rows,
    expected_expenses,
):
    class _FrozenDT(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed_utc.astimezone(tz) if tz is not None else fixed_utc.replace(tzinfo=None)

    monkeypatch.setattr(metrics_router, "datetime", _FrozenDT)

    suffix = uuid.uuid4().hex[:6]
    tenant = models.Tenant(name=f"R013 EBTZ {case_id} {suffix}", timezone=tz_name, is_active=True)
    async_db_session.add(tenant)
    await async_db_session.flush()

    admin = models.User(
        username=f"r013_ebtz_{suffix}",
        email=f"r013_ebtz_{suffix}@test.invalid",
        hashed_password="hash",
        role="admin",
        tenant_id=tenant.id,
        is_active=True,
    )
    patient = models.Patient(
        tenant_id=tenant.id, name="EBTZ Pat", age=30, phone="01000000041",
        medical_history="", notes="", is_deleted=False,
    )
    lab = models.Laboratory(tenant_id=tenant.id, name=f"EBTZ Lab {suffix}", is_active=True)
    async_db_session.add_all([admin, patient, lab])
    await async_db_session.flush()

    days = 7 if period == "7d" else 30
    start_naive = (fixed_utc - timedelta(days=days)).replace(tzinfo=None)
    end_naive = fixed_utc.replace(tzinfo=None)

    async_db_session.add_all(
        [
            models.Expense(
                tenant_id=tenant.id, item_name=f"E {d}", cost=c, category="Supplies", date=d
            )
            for d, c in expense_rows
        ]
        + [
            models.Payment(tenant_id=tenant.id, patient_id=patient.id, amount=Decimal("200.00"), date=start_naive, is_voided=False),
            models.Payment(tenant_id=tenant.id, patient_id=patient.id, amount=Decimal("88.00"), date=start_naive - timedelta(minutes=1), is_voided=False),
            models.Payment(tenant_id=tenant.id, patient_id=patient.id, amount=Decimal("99.00"), date=end_naive + timedelta(minutes=1), is_voided=False),
            models.LabPayment(tenant_id=tenant.id, laboratory_id=lab.id, amount=Decimal("10.00"), date=end_naive),
            models.LabPayment(tenant_id=tenant.id, laboratory_id=lab.id, amount=Decimal("77.00"), date=end_naive + timedelta(minutes=1)),
        ]
    )
    await async_db_session.commit()

    prof = await metrics_router.get_profitability(
        period=period, db=async_db_session, current_user=admin
    )
    data = prof["data"]
    assert Decimal(str(data["revenue"])) == Decimal("200.00")
    assert Decimal(str(data["breakdown"]["lab_costs"])) == Decimal("10.00")
    assert Decimal(str(data["breakdown"]["expenses"])) == expected_expenses
    assert Decimal(str(data["total_costs"])) == expected_expenses + Decimal("10.00")
    assert Decimal(str(data["net_profit"])) == Decimal("200.00") - (expected_expenses + Decimal("10.00"))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "archived_role",
    ["source_transfer_out", "destination_transfer_in"],
)
async def test_r013_unit_t049_archived_transfer_participant_external_cash(
    async_db_session,
    archived_role,
):
    """T-049 hand-worked Decimal arithmetic across all live cash reporting sources:
    - Source patient (assigned doc_a):
        active payment:    2500.00
        active refund:     1000.00
        transfer_out:       500.00 (internal -> zero external cash)
    - Destination patient (assigned doc_a):
        transfer_in:        500.00 (internal -> zero external cash)
    - Archived patient general_discount: 200.00 (must NOT distort active treatment revenue)
    - Other doctor's active patient (doc_b): no payments (doc_b scoped cash = 0.00)
    - Other tenant's archived patient: payment 9999.00, refund 500.00 (must never leak)
    Expected clinic-wide external net cash = 2500.00 - 1000.00 = 1500.00
    """
    from backend.services.analytics_service import AnalyticsService
    from backend.services.finance_report_service import FinanceReportService
    from backend.services.finance_summary_service import FinanceSummaryService

    now = _utc_now_naive()
    today = now.date()
    today_iso = today.isoformat()
    suffix = uuid.uuid4().hex[:6]

    tenant = models.Tenant(name=f"T049 Unit {suffix}", timezone="UTC", is_active=True)
    other_tenant = models.Tenant(name=f"T049 Other {suffix}", timezone="UTC", is_active=True)
    async_db_session.add_all([tenant, other_tenant])
    await async_db_session.flush()

    admin = models.User(
        username=f"t049_adm_{suffix}",
        email=f"t049_adm_{suffix}@test.invalid",
        hashed_password="hash",
        role="admin",
        tenant_id=tenant.id,
        is_active=True,
    )
    doc_a = models.User(
        username=f"t049_doca_{suffix}",
        email=f"t049_doca_{suffix}@test.invalid",
        hashed_password="hash",
        role="doctor",
        tenant_id=tenant.id,
        is_active=True,
    )
    doc_b = models.User(
        username=f"t049_docb_{suffix}",
        email=f"t049_docb_{suffix}@test.invalid",
        hashed_password="hash",
        role="doctor",
        tenant_id=tenant.id,
        is_active=True,
    )
    async_db_session.add_all([admin, doc_a, doc_b])
    await async_db_session.flush()

    source = models.Patient(
        tenant_id=tenant.id,
        name=f"T049 Source {suffix}",
        age=30,
        phone="01000000051",
        medical_history="",
        notes="",
        assigned_doctor_id=doc_a.id,
        is_deleted=(archived_role == "source_transfer_out"),
    )
    destination = models.Patient(
        tenant_id=tenant.id,
        name=f"T049 Dest {suffix}",
        age=30,
        phone="01000000052",
        medical_history="",
        notes="",
        assigned_doctor_id=doc_a.id,
        is_deleted=(archived_role == "destination_transfer_in"),
    )
    other_tenant_pat = models.Patient(
        tenant_id=other_tenant.id,
        name=f"T049 Leak {suffix}",
        age=30,
        phone="01000000099",
        medical_history="",
        notes="",
        is_deleted=True,
    )
    async_db_session.add_all([source, destination, other_tenant_pat])
    await async_db_session.flush()

    archived = source if archived_role == "source_transfer_out" else destination
    active = destination if archived_role == "source_transfer_out" else source
    grp = f"g-t049-u-{uuid.uuid4().hex[:8]}"

    async_db_session.add_all(
        [
            models.Treatment(
                tenant_id=tenant.id,
                patient_id=active.id,
                doctor_id=doc_a.id,
                procedure="Active Crown",
                cost=Decimal("1200.00"),
                discount=Decimal("0.00"),
                date=now,
                is_deleted=False,
            ),
            models.Payment(
                tenant_id=tenant.id,
                patient_id=source.id,
                doctor_id=doc_a.id,
                amount=Decimal("2500.00"),
                date=now,
                is_voided=False,
            ),
            models.PatientAccountAdjustment(
                tenant_id=tenant.id,
                patient_id=source.id,
                doctor_id=doc_a.id,
                adjustment_type="refund",
                amount=Decimal("1000.00"),
                date=now,
                created_by_user_id=admin.id,
                is_voided=False,
            ),
            models.PatientAccountAdjustment(
                tenant_id=tenant.id,
                patient_id=source.id,
                doctor_id=doc_a.id,
                counterparty_patient_id=destination.id,
                transfer_group_id=grp,
                adjustment_type="transfer_out",
                amount=Decimal("500.00"),
                date=now,
                created_by_user_id=admin.id,
                is_voided=False,
            ),
            models.PatientAccountAdjustment(
                tenant_id=tenant.id,
                patient_id=destination.id,
                doctor_id=doc_a.id,
                counterparty_patient_id=source.id,
                transfer_group_id=grp,
                adjustment_type="transfer_in",
                amount=Decimal("500.00"),
                date=now,
                created_by_user_id=admin.id,
                is_voided=False,
            ),
            models.PatientAccountAdjustment(
                tenant_id=tenant.id,
                patient_id=archived.id,
                doctor_id=doc_a.id,
                adjustment_type="general_discount",
                amount=Decimal("200.00"),
                date=now,
                created_by_user_id=admin.id,
                is_voided=False,
            ),
            # Other tenant isolation control
            models.Payment(
                tenant_id=other_tenant.id,
                patient_id=other_tenant_pat.id,
                amount=Decimal("9999.00"),
                date=now,
                is_voided=False,
            ),
            models.PatientAccountAdjustment(
                tenant_id=other_tenant.id,
                patient_id=other_tenant_pat.id,
                adjustment_type="refund",
                amount=Decimal("500.00"),
                date=now,
                is_voided=False,
            ),
        ]
    )
    await async_db_session.commit()

    expected_cash = Decimal("1500.00")

    rep_dash = await crud_reporting.get_dashboard_stats(
        async_db_session, tenant.id, timezone_name="UTC", business_date=today
    )
    rep_fin = await crud_reporting.get_financial_stats(
        async_db_session, tenant.id, timezone_name="UTC", business_date=today
    )
    rep_doc_a = await crud_reporting.get_financial_stats(
        async_db_session,
        tenant.id,
        timezone_name="UTC",
        business_date=today,
        doctor_patient_scope_id=doc_a.id,
        is_doctor=True,
    )
    rep_doc_b = await crud_reporting.get_financial_stats(
        async_db_session,
        tenant.id,
        timezone_name="UTC",
        business_date=today,
        doctor_patient_scope_id=doc_b.id,
        is_doctor=True,
    )
    assert Decimal(str(rep_dash["total_received"])) == expected_cash
    assert Decimal(str(rep_dash["today_received"])) == expected_cash
    assert Decimal(str(next(d for d in rep_dash["revenue_chart"] if d["name"] == today_iso)["revenue"])) == expected_cash
    assert rep_dash["total_patients"] == 1
    assert Decimal(str(rep_fin["total_received"])) == expected_cash
    assert Decimal(str(rep_fin["today_received"])) == expected_cash
    assert Decimal(str(rep_fin["total_revenue"])) == Decimal("1200.00")
    assert Decimal(str(rep_fin["today_revenue"])) == Decimal("1200.00")
    assert Decimal(str(rep_doc_a["total_received"])) == expected_cash
    assert Decimal(str(rep_doc_b["total_received"])) == Decimal("0.00")

    bill_dash = await crud_billing.get_dashboard_stats(async_db_session, tenant.id)
    bill_fin = await crud_billing.get_financial_stats(async_db_session, tenant.id)
    assert Decimal(str(bill_dash["total_received"])) == expected_cash
    assert Decimal(str(bill_dash["today_received"])) == expected_cash
    assert Decimal(str(next(d for d in bill_dash["revenue_chart"] if d["name"] == today_iso)["revenue"])) == expected_cash
    assert Decimal(str(bill_fin["total_received"])) == expected_cash
    assert Decimal(str(bill_fin["today_received"])) == expected_cash
    assert Decimal(str(bill_fin["total_revenue"])) == Decimal("1200.00")

    prof = await metrics_router.get_profitability(
        period="30d", db=async_db_session, current_user=admin
    )
    trend = await metrics_router.get_profitability_trend(
        period="7d",
        start_date=today_iso,
        end_date=today_iso,
        db=async_db_session,
        current_user=admin,
    )
    assert Decimal(str(prof["data"]["revenue"])) == expected_cash
    assert Decimal(str(trend["data"]["timeline"][0]["revenue"])) == expected_cash

    fin_svc = FinanceSummaryService(async_db_session, tenant.id)
    summary = await fin_svc.get_summary(start_date=today_iso, end_date=today_iso)
    assert Decimal(str(summary["cash_view"]["external_collections_net"])) == expected_cash
    assert Decimal(str(summary["income"]["total_collected"])) == expected_cash
    arch_summary = await fin_svc.get_summary(
        start_date=today_iso, end_date=today_iso, patient_id=archived.id
    )
    assert Decimal(str(arch_summary["income"]["total_collected"])) == Decimal("0.00")
    pos = await fin_svc.get_patient_position_totals()
    if archived_role == "source_transfer_out":
        # Active destination: treatment 1200.00 - transfer_in 500.00 = 700.00 receivable
        assert pos["gross_receivables"] == Decimal("700.00")
        assert pos["patient_credit_liabilities"] == Decimal("0.00")
    else:
        # Active source: treatment 1200.00 - (payment 2500.00 - refund 1000.00 - transfer_out 500.00) = 200.00 receivable
        assert pos["gross_receivables"] == Decimal("200.00")
        assert pos["patient_credit_liabilities"] == Decimal("0.00")

    acct = AccountingService(async_db_session, tenant.id)
    start_m, end_m = acct.parse_date_range(today_iso, today_iso)
    assert Decimal(str(await acct.get_total_collected(start_m, end_m))) == expected_cash
    assert Decimal(str(await acct.get_total_collected(start_m, end_m, patient_id=archived.id))) == Decimal("0.00")

    cmp_report = await FinanceReportService(async_db_session, tenant.id).get_period_comparison(
        start_date=today_iso, end_date=today_iso
    )
    collected_metric = next(m for m in cmp_report["metrics"] if m["metric"] == "collected")
    assert Decimal(str(collected_metric["current"])) == expected_cash

    analytics = AnalyticsService(async_db_session, tenant.id)
    ai_dash = await analytics.get_dashboard_summary("today")
    assert Decimal(str(ai_dash["period_revenue"])) == expected_cash
    assert ai_dash["total_patients"] == 1
    ai_trend = await analytics.get_revenue_trend("month")
    assert Decimal(str(next(r for r in ai_trend["trend"] if r["date"] == today_iso)["revenue"])) == expected_cash
    ai_cmp = await analytics.compare_periods("this_month", "last_month", "revenue")
    assert Decimal(str(ai_cmp["period1"]["value"])) == expected_cash
