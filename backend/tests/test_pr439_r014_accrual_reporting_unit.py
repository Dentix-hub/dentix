"""Unit tests for R-014 accrual reporting in FinanceSummaryService.

Hand-worked R-014 baseline arithmetic:
- Production (gross = net): 10,000.00
- Stock purchase expense ('شراء: Composite', category='مخزن'): 5,000.00 (linked -> excluded from accrual)
- Real material consumption COGS (USAGE -12.0000 @ snapshot 5.00): 60.00
- Incurred active lab order cost: 2,000.00
- Lab cash payment: 800.00 (cash_view only, NOT subtracted from accrual)
- Expected net_accrual_result = 10000.00 - 2000.00 - 60.00 = 7940.00
- Expected cash_view: expenses=5000.00, lab_payments=800.00, net_cash_movement=-5800.00
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

import pytest

from backend import models
from backend.services.finance_summary_service import (
    METRIC_DEFINITIONS,
    FinanceSummaryService,
)


def _make_tenant(tid: int, name: str = "R014 Unit Clinic") -> models.Tenant:
    return models.Tenant(
        id=tid,
        name=name,
        timezone="UTC",
        created_at=datetime(2026, 1, 1, 0, 0),
    )


@pytest.mark.asyncio
async def test_r014_exact_decimal_7940_and_cash_view_preserved(async_db_session):
    tid = 14001
    tenant = _make_tenant(tid)
    patient = models.Patient(id=14011, tenant_id=tid, name="P14", phone="01014000001", is_deleted=False)
    lab = models.Laboratory(id=14021, tenant_id=tid, name="Lab A", is_active=True)
    wh = models.Warehouse(id=14031, tenant_id=tid, name="Main", type="MAIN")
    mat = models.Material(
        id=14041,
        tenant_id=tid,
        name="Composite",
        type="DIVISIBLE",
        base_unit="g",
        alert_threshold=10,
        standard_price=Decimal("500.00"),
        max_uses=1,
        packaging_ratio=100.0,
        is_deleted=False,
    )
    batch = models.Batch(
        id=14051,
        tenant_id=tid,
        material_id=mat.id,
        batch_number="B1",
        expiry_date=date(2028, 1, 1),
        cost_per_unit=Decimal("5.000000"),
    )
    si = models.StockItem(
        id=14061,
        tenant_id=tid,
        warehouse_id=wh.id,
        batch_id=batch.id,
        quantity=Decimal("988.0000"),
    )
    async_db_session.add_all(
        [
            tenant,
            patient,
            lab,
            wh,
            mat,
            batch,
            si,
            models.Treatment(
                id=14071,
                tenant_id=tid,
                patient_id=patient.id,
                procedure="Bridge",
                cost=Decimal("10000.00"),
                discount=Decimal("0.00"),
                date=datetime(2026, 7, 10, 12, 0),
                is_deleted=False,
            ),
            *[
                models.StockMovement(
                    id=14120 + i,
                    tenant_id=tid,
                    stock_item_id=si.id,
                    change_amount=Decimal("100.0000"),
                    unit_cost_snapshot=Decimal("5.000000"),
                    is_legacy_unknown_ratio=False,
                    reason="PURCHASE",
                    created_at=datetime(2026, 7, 10, 9, 0),
                )
                for i in range(10)
            ],
            models.StockMovement(
                id=14081,
                tenant_id=tid,
                stock_item_id=si.id,
                change_amount=Decimal("-12.0000"),
                unit_cost_snapshot=Decimal("5.000000"),
                is_legacy_unknown_ratio=False,
                reason="USAGE",
                created_at=datetime(2026, 7, 10, 12, 0),
            ),
            models.Expense(
                id=14091,
                tenant_id=tid,
                item_name="شراء: Composite",
                cost=Decimal("5000.00"),
                category="مخزن",
                date=date(2026, 7, 10),
                notes="استلام 10 عبوة - باتش: B1",
            ),
            models.LabOrder(
                id=14101,
                tenant_id=tid,
                patient_id=patient.id,
                laboratory_id=lab.id,
                work_type="Crown",
                cost=Decimal("2000.00"),
                price_to_patient=Decimal("3000.00"),
                status="pending",
                order_date=datetime(2026, 7, 10, 12, 0),
            ),
            models.LabPayment(
                id=14111,
                tenant_id=tid,
                laboratory_id=lab.id,
                lab_order_id=14101,
                amount=Decimal("800.00"),
                date=datetime(2026, 7, 10, 13, 0),
            ),
        ]
    )
    await async_db_session.commit()

    summary = await FinanceSummaryService(async_db_session, tid).get_summary(
        start_date="2026-07-01",
        end_date="2026-07-31",
    )

    acc = summary["accrual_view"]
    cash = summary["cash_view"]

    assert Decimal(str(acc["gross_production"])) == Decimal("10000.00")
    assert Decimal(str(acc["net_production"])) == Decimal("10000.00")
    assert Decimal(str(acc["incurred_lab_costs"])) == Decimal("2000.00")
    assert Decimal(str(acc["material_cogs"])) == Decimal("60.00")
    assert Decimal(str(acc["operating_expenses"])) == Decimal("0.00")
    assert Decimal(str(acc["expenses"])) == Decimal("0.00")
    assert Decimal(str(acc["excluded_inventory_purchase_expenses"])) == Decimal("5000.00")
    assert Decimal(str(acc["total_accrual_costs"])) == Decimal("2060.00")
    # 10000.00 - 2000.00 - 60.00 = 7940.00
    assert Decimal(str(acc["net_accrual_result"])) == Decimal("7940.00")
    assert acc["result_status"] == "verified"
    assert acc["is_verified"] is True
    assert acc["is_estimated_or_incomplete"] is False
    assert acc["material_cost_completeness"] == "verified"
    assert acc["unknown_cost_count"] == 0
    assert acc["has_reconciliation_gaps"] is False
    assert acc["purchase_linkage"]["batch_linked_count"] == 1
    assert acc["purchase_linkage"]["excluded_purchase_count"] == 1

    # Cash view & operational contract remain independent and untouched.
    assert Decimal(str(cash["expenses"])) == Decimal("5000.00")
    assert Decimal(str(cash["lab_payments"])) == Decimal("800.00")
    assert Decimal(str(cash["net_cash_movement"])) == Decimal("-5800.00")
    assert Decimal(str(summary["deductions"]["expenses"])) == Decimal("5000.00")
    assert Decimal(str(summary["deductions"]["lab_costs"])) == Decimal("800.00")
    assert Decimal(str(summary["net_operational_result"])) == Decimal("-5800.00")

    # Additive METRIC_DEFINITIONS preserved existing keys.
    assert METRIC_DEFINITIONS["lab_costs"]["formula"] == "SUM(lab_payment.amount)"
    assert "incurred_lab_costs" in METRIC_DEFINITIONS
    assert "material_cogs" in METRIC_DEFINITIONS
    assert "net_accrual_result" in METRIC_DEFINITIONS


@pytest.mark.asyncio
async def test_r014_operating_expenses_dues_discounts_movements_and_rounding(async_db_session):
    """Hand-worked accrual arithmetic with dues, discounts, opex, reversals, cancelled lab, and ROUND_HALF_UP.

    - Gross production: 5000.00, treatment discount: 250.00, general discount: 100.00 => net_production = 4650.00
    - Doctor fixed salary (full July 2026): 1000.00; staff fixed salary (full July 2026): 500.00
    - Operating expenses: Rent 1200.00 + Utilities 300.00 + Supplies 150.00 = 1650.00
    - Active lab order: 400.00 (cancelled lab order 900.00 MUST be excluded)
    - Movements:
        USAGE       -1.0000 @ 10.005000 =>  +10.005000
        WASTE       -2.0000 @  3.000000 =>   +6.000000
        SESSION_OPEN -5.0000 @ 1.000000 =>   +5.000000
        DISPOSAL    -1.0000 @  4.000000 =>   +4.000000
        REVERSAL    +1.0000 @  2.000000 =>   -2.000000
        Sum raw = 23.005000 => ROUND_HALF_UP => 23.01
    - total_accrual_costs = 1000.00 + 500.00 + 1650.00 + 400.00 + 23.01 = 3573.01
    - net_accrual_result = 4650.00 - 3573.01 = 1076.99
    """
    tid = 14002
    tenant = _make_tenant(tid)
    admin = models.User(
        id=14201,
        tenant_id=tid,
        username="adm142",
        email="adm142@test.invalid",
        hashed_password="h",
        role="admin",
        fixed_salary=Decimal("0.00"),
        commission_percent=Decimal("0.00"),
        per_appointment_fee=Decimal("0.00"),
    )
    doctor = models.User(
        id=14202,
        tenant_id=tid,
        username="doc142",
        email="doc142@test.invalid",
        hashed_password="h",
        role="doctor",
        fixed_salary=Decimal("1000.00"),
        commission_percent=Decimal("0.00"),
        per_appointment_fee=Decimal("0.00"),
        hire_date=date(2026, 1, 1),
    )
    staff = models.User(
        id=14203,
        tenant_id=tid,
        username="rec142",
        email="rec142@test.invalid",
        hashed_password="h",
        role="receptionist",
        fixed_salary=Decimal("500.00"),
        commission_percent=Decimal("0.00"),
        per_appointment_fee=Decimal("0.00"),
        hire_date=date(2026, 1, 1),
    )
    patient = models.Patient(id=14211, tenant_id=tid, name="P142", phone="01014000002", is_deleted=False)
    lab = models.Laboratory(id=14221, tenant_id=tid, name="Lab 142", is_active=True)
    wh = models.Warehouse(id=14231, tenant_id=tid, name="Main", type="MAIN")
    mat = models.Material(
        id=14241,
        tenant_id=tid,
        name="Bond",
        type="DIVISIBLE",
        base_unit="ml",
        alert_threshold=1,
        standard_price=Decimal("0.00"),
        max_uses=1,
        packaging_ratio=1.0,
        is_deleted=False,
    )
    batch = models.Batch(
        id=14251,
        tenant_id=tid,
        material_id=mat.id,
        batch_number="BD1",
        expiry_date=date(2028, 1, 1),
        cost_per_unit=Decimal("1.000000"),
    )
    si = models.StockItem(
        id=14261,
        tenant_id=tid,
        warehouse_id=wh.id,
        batch_id=batch.id,
        quantity=Decimal("100.0000"),
    )
    async_db_session.add_all(
        [
            tenant,
            admin,
            doctor,
            staff,
            patient,
            lab,
            wh,
            mat,
            batch,
            si,
            models.Treatment(
                id=14271,
                tenant_id=tid,
                patient_id=patient.id,
                doctor_id=doctor.id,
                procedure="Implant",
                cost=Decimal("5000.00"),
                discount=Decimal("250.00"),
                date=datetime(2026, 7, 10, 10, 0),
                is_deleted=False,
            ),
            models.PatientAccountAdjustment(
                id=14272,
                tenant_id=tid,
                patient_id=patient.id,
                adjustment_type="general_discount",
                amount=Decimal("100.00"),
                date=datetime(2026, 7, 12, 10, 0),
                created_by_user_id=admin.id,
                is_voided=False,
            ),
            models.Expense(id=14281, tenant_id=tid, item_name="Clinic Rent", cost=Decimal("1200.00"), category="Rent", date=date(2026, 7, 1)),
            models.Expense(id=14282, tenant_id=tid, item_name="Electric", cost=Decimal("300.00"), category="Utilities", date=date(2026, 7, 2)),
            models.Expense(id=14283, tenant_id=tid, item_name="Gloves", cost=Decimal("150.00"), category="Supplies", date=date(2026, 7, 3)),
            models.LabOrder(
                id=14291, tenant_id=tid, patient_id=patient.id, laboratory_id=lab.id,
                work_type="Abutment", cost=Decimal("400.00"), price_to_patient=Decimal("0.00"),
                status="pending", order_date=datetime(2026, 7, 5, 10, 0),
            ),
            models.LabOrder(
                id=14292, tenant_id=tid, patient_id=patient.id, laboratory_id=lab.id,
                work_type="Cancelled Crown", cost=Decimal("900.00"), price_to_patient=Decimal("0.00"),
                status="cancelled", order_date=datetime(2026, 7, 6, 10, 0),
            ),
            models.StockMovement(id=14301, tenant_id=tid, stock_item_id=si.id, change_amount=Decimal("-1.0000"), unit_cost_snapshot=Decimal("10.005000"), is_legacy_unknown_ratio=False, reason="USAGE", created_at=datetime(2026, 7, 7, 10, 0)),
            models.StockMovement(id=14302, tenant_id=tid, stock_item_id=si.id, change_amount=Decimal("-2.0000"), unit_cost_snapshot=Decimal("3.000000"), is_legacy_unknown_ratio=False, reason="WASTE", created_at=datetime(2026, 7, 7, 10, 0)),
            models.StockMovement(id=14303, tenant_id=tid, stock_item_id=si.id, change_amount=Decimal("-5.0000"), unit_cost_snapshot=Decimal("1.000000"), is_legacy_unknown_ratio=False, reason="SESSION_OPEN", created_at=datetime(2026, 7, 7, 10, 0)),
            models.StockMovement(id=14304, tenant_id=tid, stock_item_id=si.id, change_amount=Decimal("-1.0000"), unit_cost_snapshot=Decimal("4.000000"), is_legacy_unknown_ratio=False, reason="DISPOSAL", created_at=datetime(2026, 7, 7, 10, 0)),
            models.StockMovement(id=14305, tenant_id=tid, stock_item_id=si.id, change_amount=Decimal("1.0000"), unit_cost_snapshot=Decimal("2.000000"), is_legacy_unknown_ratio=False, reason="REVERSAL", created_at=datetime(2026, 7, 7, 10, 0)),
        ]
    )
    await async_db_session.commit()

    summary = await FinanceSummaryService(async_db_session, tid).get_summary(
        start_date="2026-07-01",
        end_date="2026-07-31",
    )
    acc = summary["accrual_view"]
    assert Decimal(str(acc["net_production"])) == Decimal("4650.00")
    assert Decimal(str(acc["doctor_dues_accrued"])) == Decimal("1000.00")
    assert Decimal(str(acc["staff_dues_accrued"])) == Decimal("500.00")
    assert Decimal(str(acc["operating_expenses"])) == Decimal("1650.00")
    assert Decimal(str(acc["incurred_lab_costs"])) == Decimal("400.00")
    assert Decimal(str(acc["material_cogs"])) == Decimal("23.01")
    assert Decimal(str(acc["total_accrual_costs"])) == Decimal("3573.01")
    assert Decimal(str(acc["net_accrual_result"])) == Decimal("1076.99")
    assert acc["result_status"] == "verified"


@pytest.mark.asyncio
async def test_r014_purchase_linkage_material_vs_unlinked_and_legacy_lab_gap(async_db_session):
    tid = 14003
    tenant = _make_tenant(tid)
    wh = models.Warehouse(id=14331, tenant_id=tid, name="Main", type="MAIN")
    mat = models.Material(
        id=14341, tenant_id=tid, name="Composite", type="DIVISIBLE", base_unit="g",
        alert_threshold=1, standard_price=Decimal("0"), max_uses=1, packaging_ratio=1.0, is_deleted=False,
    )
    batch = models.Batch(
        id=14351, tenant_id=tid, material_id=mat.id, batch_number="GOOD-B1",
        expiry_date=date(2028, 1, 1), cost_per_unit=Decimal("5.00"),
    )
    async_db_session.add_all(
        [
            tenant,
            wh,
            mat,
            batch,
            # Material-linked (no batch note) -> excluded from accrual operating expenses
            models.Expense(id=14361, tenant_id=tid, item_name="شراء: Composite", cost=Decimal("1000.00"), category="مخزن", date=date(2026, 7, 10), notes=None),
            # Mismatched batch -> conservatively retained + reconciliation gap
            models.Expense(id=14362, tenant_id=tid, item_name="شراء: Composite", cost=Decimal("250.00"), category="مخزن", date=date(2026, 7, 11), notes="استلام 1 عبوة - باتش: NO-SUCH-BATCH"),
            # Unknown material -> conservatively retained + reconciliation gap
            models.Expense(id=14363, tenant_id=tid, item_name="شراء: GhostMat", cost=Decimal("150.00"), category="مخزن", date=date(2026, 7, 12), notes=None),
            # Legacy stock category without شراء: prefix -> retained + reconciliation gap
            models.Expense(id=14364, tenant_id=tid, item_name="Misc Stock", cost=Decimal("100.00"), category="مخزن", date=date(2026, 7, 13), notes=None),
            # Legacy laboratory-category manual expense -> retained + overlap gap
            models.Expense(id=14365, tenant_id=tid, item_name="Old lab bill", cost=Decimal("300.00"), category="معامل", date=date(2026, 7, 14), notes=None),
        ]
    )
    await async_db_session.commit()

    acc = (
        await FinanceSummaryService(async_db_session, tid).get_summary(
            start_date="2026-07-01",
            end_date="2026-07-31",
        )
    )["accrual_view"]

    assert Decimal(str(acc["excluded_inventory_purchase_expenses"])) == Decimal("1000.00")
    assert Decimal(str(acc["operating_expenses"])) == Decimal("800.00")  # 250 + 150 + 100 + 300
    assert acc["purchase_linkage"]["verified_purchase_count"] == 0
    assert acc["purchase_linkage"]["provisional_unverified_purchase_count"] == 1
    assert acc["purchase_linkage"]["material_linked_count"] == 1
    assert acc["purchase_linkage"]["batch_linked_count"] == 0
    assert acc["purchase_linkage"]["unlinked_stock_expense_count"] == 3
    assert Decimal(str(acc["purchase_linkage"]["unlinked_stock_expense_total"])) == Decimal("500.00")
    assert acc["purchase_linkage"]["legacy_lab_expense_count"] == 1
    assert Decimal(str(acc["purchase_linkage"]["legacy_lab_expense_total"])) == Decimal("300.00")
    assert acc["result_status"] == "incomplete"
    assert acc["is_verified"] is False
    assert acc["is_estimated_or_incomplete"] is True
    gap_codes = {g["code"] for g in acc["reconciliation_gaps"]}
    assert "provisional_purchase_missing_movement_evidence" in gap_codes
    assert "unlinked_inventory_purchase_expense" in gap_codes
    assert "legacy_laboratory_category_expense" in gap_codes


@pytest.mark.asyncio
async def test_r014_unknown_historical_costs_never_guessed(async_db_session):
    """Even with non-zero batch.cost_per_unit and material.standard_price, missing/legacy snapshots are NEVER guessed."""
    tid = 14004
    tenant = _make_tenant(tid)
    wh = models.Warehouse(id=14431, tenant_id=tid, name="Main", type="MAIN")
    mat = models.Material(
        id=14441, tenant_id=tid, name="Resin", type="DIVISIBLE", base_unit="g",
        alert_threshold=1, standard_price=Decimal("500.00"), max_uses=1, packaging_ratio=10.0, is_deleted=False,
    )
    batch = models.Batch(
        id=14451, tenant_id=tid, material_id=mat.id, batch_number="BL1",
        expiry_date=date(2028, 1, 1), cost_per_unit=Decimal("50.000000"),
    )
    si = models.StockItem(
        id=14461, tenant_id=tid, warehouse_id=wh.id, batch_id=batch.id, quantity=Decimal("40.0000"),
    )
    async_db_session.add_all(
        [
            tenant,
            wh,
            mat,
            batch,
            si,
            # Known verified movement: 2 * 10 = 20.00
            models.StockMovement(id=14471, tenant_id=tid, stock_item_id=si.id, change_amount=Decimal("-2.0000"), unit_cost_snapshot=Decimal("10.000000"), is_legacy_unknown_ratio=False, reason="USAGE", created_at=datetime(2026, 7, 10, 10, 0)),
            # Legacy unknown ratio WITH snapshot -> still untrusted, never counted
            models.StockMovement(id=14472, tenant_id=tid, stock_item_id=si.id, change_amount=Decimal("-3.0000"), unit_cost_snapshot=Decimal("10.000000"), is_legacy_unknown_ratio=True, reason="USAGE", created_at=datetime(2026, 7, 11, 10, 0)),
            # NULL snapshot with non-zero batch/standard price -> never guessed
            models.StockMovement(id=14473, tenant_id=tid, stock_item_id=si.id, change_amount=Decimal("-5.0000"), unit_cost_snapshot=None, is_legacy_unknown_ratio=False, reason="USAGE", created_at=datetime(2026, 7, 12, 10, 0)),
            # Legacy unknown PURCHASE movement -> triggers purchase gap, never COGS
            models.StockMovement(id=14474, tenant_id=tid, stock_item_id=si.id, change_amount=Decimal("1.0000"), unit_cost_snapshot=None, is_legacy_unknown_ratio=True, reason="PURCHASE", created_at=datetime(2026, 7, 13, 10, 0)),
        ]
    )
    await async_db_session.commit()

    acc = (
        await FinanceSummaryService(async_db_session, tid).get_summary(
            start_date="2026-07-01",
            end_date="2026-07-31",
        )
    )["accrual_view"]

    assert Decimal(str(acc["material_cogs"])) == Decimal("20.00")
    assert acc["material_cost_completeness"] == "incomplete"
    assert acc["unknown_cost_count"] == 2
    assert acc["unknown_historical_costs"]["legacy_unknown_ratio_count"] == 1
    assert acc["unknown_historical_costs"]["missing_unit_cost_snapshot_count"] == 1
    assert acc["unknown_historical_costs"]["legacy_unknown_purchase_count"] == 1
    assert Decimal(acc["unknown_historical_costs"]["quantity_affected"]) == Decimal("8.0000")
    assert acc["result_status"] == "incomplete"
    assert acc["is_verified"] is False
    gap_codes = {g["code"] for g in acc["reconciliation_gaps"]}
    assert "unknown_historical_material_costs" in gap_codes
    assert "legacy_unknown_purchase_movements" in gap_codes


@pytest.mark.asyncio
async def test_r014_period_and_tenant_isolation(async_db_session):
    """Same material name in Tenant B and adjacent dates outside period must never leak into Tenant A."""
    tid_a, tid_b = 14005, 14006
    t_a, t_b = _make_tenant(tid_a, "Clinic A"), _make_tenant(tid_b, "Clinic B")
    wh_a = models.Warehouse(id=14531, tenant_id=tid_a, name="Main A", type="MAIN")
    wh_b = models.Warehouse(id=14532, tenant_id=tid_b, name="Main B", type="MAIN")
    mat_b = models.Material(
        id=14542, tenant_id=tid_b, name="SharedName", type="DIVISIBLE", base_unit="g",
        alert_threshold=1, standard_price=Decimal("0"), max_uses=1, packaging_ratio=1.0, is_deleted=False,
    )
    batch_b = models.Batch(
        id=14552, tenant_id=tid_b, material_id=mat_b.id, batch_number="TB1",
        expiry_date=date(2028, 1, 1), cost_per_unit=Decimal("100.00"),
    )
    si_b = models.StockItem(
        id=14562, tenant_id=tid_b, warehouse_id=wh_b.id, batch_id=batch_b.id, quantity=Decimal("10.0000"),
    )
    mat_a = models.Material(
        id=14541, tenant_id=tid_a, name="LocalMat", type="DIVISIBLE", base_unit="g",
        alert_threshold=1, standard_price=Decimal("0"), max_uses=1, packaging_ratio=1.0, is_deleted=False,
    )
    batch_a = models.Batch(
        id=14551, tenant_id=tid_a, material_id=mat_a.id, batch_number="TA1",
        expiry_date=date(2028, 1, 1), cost_per_unit=Decimal("7.00"),
    )
    si_a = models.StockItem(
        id=14561, tenant_id=tid_a, warehouse_id=wh_a.id, batch_id=batch_a.id, quantity=Decimal("10.0000"),
    )
    async_db_session.add_all(
        [
            t_a, t_b, wh_a, wh_b, mat_a, mat_b, batch_a, batch_b, si_a, si_b,
            # Tenant A stock expense using Tenant B's material name -> MUST remain unlinked
            models.Expense(id=14571, tenant_id=tid_a, item_name="شراء: SharedName", cost=Decimal("400.00"), category="مخزن", date=date(2026, 7, 10)),
            # Tenant B movement inside July -> MUST NOT leak into Tenant A
            models.StockMovement(id=14572, tenant_id=tid_b, stock_item_id=si_b.id, change_amount=Decimal("-2.0000"), unit_cost_snapshot=Decimal("100.00"), is_legacy_unknown_ratio=False, reason="USAGE", created_at=datetime(2026, 7, 10, 10, 0)),
            # Tenant A movements outside July -> MUST NOT be counted in July
            models.StockMovement(id=14573, tenant_id=tid_a, stock_item_id=si_a.id, change_amount=Decimal("-3.0000"), unit_cost_snapshot=Decimal("7.00"), is_legacy_unknown_ratio=False, reason="USAGE", created_at=datetime(2026, 6, 30, 23, 59, 59)),
            models.StockMovement(id=14574, tenant_id=tid_a, stock_item_id=si_a.id, change_amount=Decimal("-4.0000"), unit_cost_snapshot=Decimal("7.00"), is_legacy_unknown_ratio=False, reason="USAGE", created_at=datetime(2026, 8, 1, 0, 0, 0)),
        ]
    )
    await async_db_session.commit()

    acc = (
        await FinanceSummaryService(async_db_session, tid_a).get_summary(
            start_date="2026-07-01",
            end_date="2026-07-31",
        )
    )["accrual_view"]

    assert Decimal(str(acc["material_cogs"])) == Decimal("0.00")
    assert Decimal(str(acc["excluded_inventory_purchase_expenses"])) == Decimal("0.00")
    assert Decimal(str(acc["operating_expenses"])) == Decimal("400.00")
    assert acc["purchase_linkage"]["unlinked_stock_expense_count"] == 1
    assert acc["result_status"] == "incomplete"


@pytest.mark.asyncio
async def test_r014b_unit_duplicate_mismatched_777_not_verified(async_db_session):
    """500 genuine PURCHASE + 777 duplicated expense + 500 rent -> cash=1777, excluded=500, opex=1277, incomplete."""
    tid = 14007
    tenant = _make_tenant(tid)
    patient = models.Patient(id=14711, tenant_id=tid, name="P147", phone="01014000007", is_deleted=False)
    lab = models.Laboratory(id=14721, tenant_id=tid, name="Lab 147", is_active=True)
    wh = models.Warehouse(id=14731, tenant_id=tid, name="Main", type="MAIN")
    mat = models.Material(id=14741, tenant_id=tid, name="Gloves Box", type="NON_DIVISIBLE", base_unit="pair", alert_threshold=1, standard_price=Decimal("0"), max_uses=1, packaging_ratio=100.0, is_deleted=False)
    batch = models.Batch(id=14751, tenant_id=tid, material_id=mat.id, batch_number="DUP777", expiry_date=date(2028, 1, 1), cost_per_unit=Decimal("5.000000"))
    si = models.StockItem(id=14761, tenant_id=tid, warehouse_id=wh.id, batch_id=batch.id, quantity=Decimal("88.0000"))
    async_db_session.add_all(
        [
            tenant, patient, lab, wh, mat, batch, si,
            models.Treatment(id=14771, tenant_id=tid, patient_id=patient.id, procedure="Bridge", cost=Decimal("10000.00"), discount=Decimal("0.00"), date=datetime(2026, 7, 10, 10, 0), is_deleted=False),
            models.LabOrder(id=14772, tenant_id=tid, patient_id=patient.id, laboratory_id=lab.id, work_type="Crown", cost=Decimal("2000.00"), price_to_patient=Decimal("3000.00"), status="pending", order_date=datetime(2026, 7, 10, 10, 0)),
            models.LabPayment(id=14773, tenant_id=tid, laboratory_id=lab.id, lab_order_id=14772, amount=Decimal("800.00"), date=datetime(2026, 7, 10, 11, 0)),
            models.StockMovement(id=14781, tenant_id=tid, stock_item_id=si.id, change_amount=Decimal("100.0000"), unit_cost_snapshot=Decimal("5.000000"), is_legacy_unknown_ratio=False, reason="PURCHASE", created_at=datetime(2026, 7, 10, 9, 0)),
            models.StockMovement(id=14782, tenant_id=tid, stock_item_id=si.id, change_amount=Decimal("-12.0000"), unit_cost_snapshot=Decimal("5.000000"), is_legacy_unknown_ratio=False, reason="USAGE", created_at=datetime(2026, 7, 10, 10, 0)),
            models.Expense(id=14791, tenant_id=tid, item_name="Clinic Rent", cost=Decimal("500.00"), category="Rent", date=date(2026, 7, 10)),
            models.Expense(id=14792, tenant_id=tid, item_name="شراء: Gloves Box", cost=Decimal("500.00"), category="مخزن", date=date(2026, 7, 10), notes="استلام 1 عبوة - باتش: DUP777"),
            models.Expense(id=14793, tenant_id=tid, item_name="شراء: Gloves Box", cost=Decimal("777.00"), category="مخزن", date=date(2026, 7, 10), notes="استلام 1 عبوة - باتش: DUP777"),
        ]
    )
    await async_db_session.commit()

    summary = await FinanceSummaryService(async_db_session, tid).get_summary(start_date="2026-07-01", end_date="2026-07-31")
    acc, cash = summary["accrual_view"], summary["cash_view"]
    assert Decimal(str(cash["expenses"])) == Decimal("1777.00")
    assert Decimal(str(acc["excluded_inventory_purchase_expenses"])) == Decimal("500.00")
    assert Decimal(str(acc["operating_expenses"])) == Decimal("1277.00")
    assert Decimal(str(acc["net_accrual_result"])) == Decimal("6663.00")
    assert acc["result_status"] == "incomplete"
    assert acc["is_verified"] is False
    gap = next(g for g in acc["reconciliation_gaps"] if g["code"] == "unlinked_inventory_purchase_expense")
    assert Decimal(str(gap["amount"])) == Decimal("777.00")


@pytest.mark.asyncio
async def test_r014b_unit_exact_duplicate_no_evidence_reuse(async_db_session):
    tid = 14008
    tenant = _make_tenant(tid)
    wh = models.Warehouse(id=14831, tenant_id=tid, name="Main", type="MAIN")
    mat = models.Material(id=14841, tenant_id=tid, name="Bond", type="NON_DIVISIBLE", base_unit="kit", alert_threshold=1, standard_price=Decimal("0"), max_uses=1, packaging_ratio=100.0, is_deleted=False)
    batch = models.Batch(id=14851, tenant_id=tid, material_id=mat.id, batch_number="DUP500", expiry_date=date(2028, 1, 1), cost_per_unit=Decimal("5.000000"))
    si = models.StockItem(id=14861, tenant_id=tid, warehouse_id=wh.id, batch_id=batch.id, quantity=Decimal("100.0000"))
    async_db_session.add_all(
        [
            tenant, wh, mat, batch, si,
            models.StockMovement(id=14881, tenant_id=tid, stock_item_id=si.id, change_amount=Decimal("100.0000"), unit_cost_snapshot=Decimal("5.000000"), is_legacy_unknown_ratio=False, reason="PURCHASE", created_at=datetime(2026, 7, 10, 9, 0)),
            models.Expense(id=14891, tenant_id=tid, item_name="شراء: Bond", cost=Decimal("500.00"), category="مخزن", date=date(2026, 7, 10), notes="استلام 1 عبوة - باتش: DUP500"),
            models.Expense(id=14892, tenant_id=tid, item_name="شراء: Bond", cost=Decimal("500.00"), category="مخزن", date=date(2026, 7, 10), notes="استلام 1 عبوة - باتش: DUP500"),
        ]
    )
    await async_db_session.commit()

    acc = (await FinanceSummaryService(async_db_session, tid).get_summary(start_date="2026-07-01", end_date="2026-07-31"))["accrual_view"]
    assert Decimal(str(acc["excluded_inventory_purchase_expenses"])) == Decimal("0.00")
    assert Decimal(str(acc["operating_expenses"])) == Decimal("1000.00")
    assert acc["purchase_linkage"]["ambiguous_or_reused_stock_expense_count"] == 2
    assert Decimal(str(acc["purchase_linkage"]["ambiguous_or_reused_stock_expense_total"])) == Decimal("1000.00")
    assert acc["result_status"] == "incomplete"
    assert acc["is_verified"] is False
    gap = next(g for g in acc["reconciliation_gaps"] if g["code"] == "ambiguous_or_duplicate_stock_purchase_expense")
    assert Decimal(str(gap["amount"])) == Decimal("1000.00")


@pytest.mark.asyncio
async def test_r014b_unit_multi_package_multi_expense_verified(async_db_session):
    tid = 14009
    tenant = _make_tenant(tid)
    wh = models.Warehouse(id=14931, tenant_id=tid, name="Main", type="MAIN")
    mat = models.Material(id=14941, tenant_id=tid, name="Multi", type="NON_DIVISIBLE", base_unit="pair", alert_threshold=1, standard_price=Decimal("0"), max_uses=1, packaging_ratio=100.0, is_deleted=False)
    batch = models.Batch(id=14951, tenant_id=tid, material_id=mat.id, batch_number="MB1", expiry_date=date(2028, 1, 1), cost_per_unit=Decimal("5.000000"))
    si = models.StockItem(id=14961, tenant_id=tid, warehouse_id=wh.id, batch_id=batch.id, quantity=Decimal("500.0000"))
    async_db_session.add_all(
        [
            tenant, wh, mat, batch, si,
            *[
                models.StockMovement(id=14980 + i, tenant_id=tid, stock_item_id=si.id, change_amount=Decimal("100.0000"), unit_cost_snapshot=Decimal("5.000000"), is_legacy_unknown_ratio=False, reason="PURCHASE", created_at=datetime(2026, 7, 10, 9, i))
                for i in range(5)
            ],
            models.Expense(id=14991, tenant_id=tid, item_name="شراء: Multi", cost=Decimal("1000.00"), category="مخزن", date=date(2026, 7, 10), notes="استلام 2 عبوة - باتش: MB1"),
            models.Expense(id=14992, tenant_id=tid, item_name="شراء: Multi", cost=Decimal("1500.00"), category="مخزن", date=date(2026, 7, 10), notes="استلام 3 عبوة - باتش: MB1"),
        ]
    )
    await async_db_session.commit()

    acc = (await FinanceSummaryService(async_db_session, tid).get_summary(start_date="2026-07-01", end_date="2026-07-31"))["accrual_view"]
    assert Decimal(str(acc["excluded_inventory_purchase_expenses"])) == Decimal("2500.00")
    assert Decimal(str(acc["operating_expenses"])) == Decimal("0.00")
    assert acc["purchase_linkage"]["verified_purchase_count"] == 2
    assert acc["result_status"] == "verified"
    assert acc["is_verified"] is True


@pytest.mark.asyncio
async def test_r014b_unit_dup_material_malformed_cairo_date_and_legacy_purchase(async_db_session):
    tid = 14010
    tenant = models.Tenant(id=tid, name="Cairo R014b", timezone="Africa/Cairo", created_at=datetime(2026, 1, 1, 0, 0))
    wh = models.Warehouse(id=15031, tenant_id=tid, name="Main", type="MAIN")
    # Duplicate material name in same tenant -> ambiguous even with note
    m1 = models.Material(id=15041, tenant_id=tid, name="DupName", type="DIVISIBLE", base_unit="g", alert_threshold=1, standard_price=Decimal("0"), max_uses=1, packaging_ratio=100.0, is_deleted=False)
    m2 = models.Material(id=15042, tenant_id=tid, name="DupName", type="DIVISIBLE", base_unit="g", alert_threshold=1, standard_price=Decimal("0"), max_uses=1, packaging_ratio=100.0, is_deleted=True)
    b1 = models.Batch(id=15051, tenant_id=tid, material_id=m1.id, batch_number="SAME", expiry_date=date(2028, 1, 1), cost_per_unit=Decimal("5.000000"))
    b2 = models.Batch(id=15052, tenant_id=tid, material_id=m2.id, batch_number="SAME", expiry_date=date(2028, 1, 1), cost_per_unit=Decimal("5.000000"))
    si1 = models.StockItem(id=15061, tenant_id=tid, warehouse_id=wh.id, batch_id=b1.id, quantity=Decimal("100.0000"))
    si2 = models.StockItem(id=15062, tenant_id=tid, warehouse_id=wh.id, batch_id=b2.id, quantity=Decimal("100.0000"))
    # Separate unique material for Cairo date & malformed note & legacy unknown ratio
    mc = models.Material(id=15043, tenant_id=tid, name="CairoMat", type="DIVISIBLE", base_unit="g", alert_threshold=1, standard_price=Decimal("0"), max_uses=1, packaging_ratio=100.0, is_deleted=False)
    bc = models.Batch(id=15053, tenant_id=tid, material_id=mc.id, batch_number="CB1", expiry_date=date(2028, 1, 1), cost_per_unit=Decimal("5.000000"))
    sic = models.StockItem(id=15063, tenant_id=tid, warehouse_id=wh.id, batch_id=bc.id, quantity=Decimal("200.0000"))
    async_db_session.add_all(
        [
            tenant, wh, m1, m2, b1, b2, si1, si2, mc, bc, sic,
            # DupName movement + expense -> ambiguous (retained)
            models.StockMovement(id=15081, tenant_id=tid, stock_item_id=si1.id, change_amount=Decimal("100.0000"), unit_cost_snapshot=Decimal("5.000000"), is_legacy_unknown_ratio=False, reason="PURCHASE", created_at=datetime(2026, 7, 10, 10, 0)),
            models.Expense(id=15091, tenant_id=tid, item_name="شراء: DupName", cost=Decimal("500.00"), category="مخزن", date=date(2026, 7, 10), notes="استلام 1 عبوة - باتش: SAME"),
            # Cairo midnight verified match (22:30 UTC == 2026-07-11 Cairo)
            models.StockMovement(id=15082, tenant_id=tid, stock_item_id=sic.id, change_amount=Decimal("100.0000"), unit_cost_snapshot=Decimal("5.000000"), is_legacy_unknown_ratio=False, reason="PURCHASE", created_at=datetime(2026, 7, 10, 22, 30)),
            models.Expense(id=15092, tenant_id=tid, item_name="شراء: CairoMat", cost=Decimal("500.00"), category="مخزن", date=date(2026, 7, 11), notes="استلام 1 عبوة - باتش: CB1"),
            # Legacy unknown ratio PURCHASE -> never verified, retained + gap
            models.StockMovement(id=15083, tenant_id=tid, stock_item_id=si2.id, change_amount=Decimal("100.0000"), unit_cost_snapshot=Decimal("5.000000"), is_legacy_unknown_ratio=True, reason="PURCHASE", created_at=datetime(2026, 7, 12, 10, 0)),
            # Malformed note on CairoMat -> retained
            models.Expense(id=15093, tenant_id=tid, item_name="شراء: CairoMat", cost=Decimal("300.00"), category="مخزن", date=date(2026, 7, 11), notes="باتش: CB1"),
        ]
    )
    await async_db_session.commit()

    acc = (await FinanceSummaryService(async_db_session, tid).get_summary(start_date="2026-07-01", end_date="2026-07-31"))["accrual_view"]
    assert Decimal(str(acc["excluded_inventory_purchase_expenses"])) == Decimal("500.00")
    assert Decimal(str(acc["operating_expenses"])) == Decimal("800.00")  # 500 DupName + 300 malformed
    assert acc["purchase_linkage"]["verified_purchase_count"] == 1
    assert acc["purchase_linkage"]["unlinked_stock_expense_count"] == 2
    assert acc["result_status"] == "incomplete"
    gap_codes = {g["code"] for g in acc["reconciliation_gaps"]}
    assert gap_codes >= {"unlinked_inventory_purchase_expense", "legacy_unknown_purchase_movements"}
