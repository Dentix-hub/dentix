"""Unit and async DB tests for R012 patient position balances (exact Decimal)."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
import uuid

import pytest
from pydantic import ValidationError

from backend import models, schemas
from backend.crud import billing as billing_crud
from backend.crud import reporting as reporting_crud
from backend.services.finance_summary_service import FinanceSummaryService
from backend.services.patient_position_service import (
    get_patient_position_totals,
    partition_patient_balances,
)


def _utc_now_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class TestPartitionPatientBalances:
    def test_canonical_1600_400_1200_example(self):
        # P1=+1000.00, P2=-400.00, P3=+600.00
        # Partition BEFORE summing: gross=1600.00, credit=400.00, net=1200.00
        result = partition_patient_balances(
            [Decimal("1000.00"), Decimal("-400.00"), Decimal("600.00")]
        )
        assert result == {
            "gross_receivables": Decimal("1600.00"),
            "patient_credit_liabilities": Decimal("400.00"),
            "net_position": Decimal("1200.00"),
        }
        assert all(isinstance(v, Decimal) for v in result.values())

    def test_exact_decimal_no_float_drift(self):
        # Binary float 0.1 + 0.2 == 0.30000000000000004; Decimal must stay exact.
        result = partition_patient_balances(
            [Decimal("0.10"), Decimal("0.20"), Decimal("-0.10"), Decimal("-0.20"), Decimal("-0.05")]
        )
        assert result["gross_receivables"] == Decimal("0.30")
        assert result["patient_credit_liabilities"] == Decimal("0.35")
        assert result["net_position"] == Decimal("-0.05")

    def test_negative_net_position_not_clamped(self):
        result = partition_patient_balances([Decimal("200.00"), Decimal("-700.00")])
        assert result["gross_receivables"] == Decimal("200.00")
        assert result["patient_credit_liabilities"] == Decimal("700.00")
        assert result["net_position"] == Decimal("-500.00")

    def test_empty_and_zero_balances(self):
        assert partition_patient_balances([]) == {
            "gross_receivables": Decimal("0.00"),
            "patient_credit_liabilities": Decimal("0.00"),
            "net_position": Decimal("0.00"),
        }
        assert partition_patient_balances([Decimal("0.00"), Decimal("0")]) == {
            "gross_receivables": Decimal("0.00"),
            "patient_credit_liabilities": Decimal("0.00"),
            "net_position": Decimal("0.00"),
        }


class TestPatientPositionSchemas:
    def test_dashboard_and_financial_stats_accept_decimal_and_cache_strings(self):
        base = {
            "total_revenue": 1600.0,
            "total_received": 400.0,
            "outstanding": "1600.25",
            "gross_receivables": "1600.25",
            "patient_credit_liabilities": "400.10",
            "net_position": "1200.15",
            "monthly_revenue": 0.0,
        }
        fin = schemas.FinancialStats(**base)
        assert fin.outstanding == Decimal("1600.25")
        assert fin.gross_receivables == Decimal("1600.25")
        assert fin.patient_credit_liabilities == Decimal("400.10")
        assert fin.net_position == Decimal("1200.15")

        dash = schemas.DashboardStats(
            total_patients=3,
            new_patients_today=0,
            total_appointments_today=0,
            **{
                **base,
                "outstanding": Decimal("200.00"),
                "gross_receivables": Decimal("200.00"),
                "patient_credit_liabilities": Decimal("700.00"),
                "net_position": Decimal("-500.00"),
            },
        )
        assert dash.net_position == Decimal("-500.00")
        dumped = dash.model_dump(mode="json")
        assert dumped["gross_receivables"] == 200.0
        assert dumped["patient_credit_liabilities"] == 700.0
        assert dumped["net_position"] == -500.0

    def test_gross_receivables_and_credit_liabilities_cannot_be_negative(self):
        with pytest.raises(ValidationError):
            schemas.FinancialStats(
                total_revenue=0.0,
                total_received=0.0,
                outstanding=Decimal("-1.00"),
                monthly_revenue=0.0,
            )


@pytest.mark.asyncio
async def test_position_totals_adjustments_voids_deletions_tenant_and_doctor_scope(
    async_db_session,
):
    """Hand-worked ledger arithmetic across reporting, billing, and FinanceSummaryService.

    Tenant A:
      P1 (doc_a):
        + treatment 1000.50 - 100.25 discount = 900.25
        + deleted treatment 5000.00 (ignored)
        - general_discount 50.00 (active)
        - voided general_discount 300.00 (ignored)
        => net_invoiced = 850.25
        + payment 200.00 (active)
        + voided payment 900.00 (ignored)
        - refund 25.00 (active)
        - transfer_out 50.00 to P2 (active)
        => net_paid = 125.00
        => P1 signed balance = +725.25

      P2 (doc_a):
        + payment 400.00 (active)
        + transfer_in 50.00 from P1 (active)
        - refund 30.10 (active)
        - voided refund 100.00 (ignored)
        => net_invoiced = 0.00, net_paid = 419.90
        => P2 signed balance = -419.90

      P3 (doc_b):
        + treatment 600.15
        => P3 signed balance = +600.15

      P_deleted (is_deleted=True, doc_a):
        + treatment 2500.00 (ignored)
        + payment 500.00 (ignored)

      Clinic A totals:
        gross_receivables = 725.25 + 600.15 = 1325.40
        patient_credit_liabilities = 419.90
        net_position = 1325.40 - 419.90 = 905.50

      doc_a assigned-patient scope (P1 + P2):
        gross_receivables = 725.25
        patient_credit_liabilities = 419.90
        net_position = 305.35

      doc_b assigned-patient scope (P3):
        gross_receivables = 600.15
        patient_credit_liabilities = 0.00
        net_position = 600.15

    Tenant B (isolation distractor):
      P_b: treatment 9999.00, payment 10000.00 (must never leak into Tenant A)
    """
    now = _utc_now_naive()
    today = now.date()
    suffix = uuid.uuid4().hex[:8]
    tenant_a = models.Tenant(name=f"R012 A {suffix}", timezone="UTC", is_active=True)
    tenant_b = models.Tenant(name=f"R012 B {suffix}", timezone="UTC", is_active=True)
    async_db_session.add_all([tenant_a, tenant_b])
    await async_db_session.flush()

    doc_a = models.User(
        username=f"r012_doc_a_{suffix}",
        email=f"r012_doc_a_{suffix}@test.invalid",
        hashed_password="not-used",
        role="doctor",
        tenant_id=tenant_a.id,
        is_active=True,
    )
    doc_b = models.User(
        username=f"r012_doc_b_{suffix}",
        email=f"r012_doc_b_{suffix}@test.invalid",
        hashed_password="not-used",
        role="doctor",
        tenant_id=tenant_a.id,
        is_active=True,
    )
    async_db_session.add_all([doc_a, doc_b])
    await async_db_session.flush()

    p1 = models.Patient(
        tenant_id=tenant_a.id, name="P1", phone="0101", assigned_doctor_id=doc_a.id, is_deleted=False
    )
    p2 = models.Patient(
        tenant_id=tenant_a.id, name="P2", phone="0102", assigned_doctor_id=doc_a.id, is_deleted=False
    )
    p3 = models.Patient(
        tenant_id=tenant_a.id, name="P3", phone="0103", assigned_doctor_id=doc_b.id, is_deleted=False
    )
    p_del = models.Patient(
        tenant_id=tenant_a.id, name="PDel", phone="0104", assigned_doctor_id=doc_a.id, is_deleted=True
    )
    p_b = models.Patient(
        tenant_id=tenant_b.id, name="PB", phone="0199", is_deleted=False
    )
    async_db_session.add_all([p1, p2, p3, p_del, p_b])
    await async_db_session.flush()

    transfer_gid = str(uuid.uuid4())
    async_db_session.add_all(
        [
            # Treatments
            models.Treatment(
                tenant_id=tenant_a.id, patient_id=p1.id, doctor_id=doc_a.id,
                procedure="T1", cost=Decimal("1000.50"), discount=Decimal("100.25"), date=now, is_deleted=False,
            ),
            models.Treatment(
                tenant_id=tenant_a.id, patient_id=p1.id, doctor_id=doc_a.id,
                procedure="T1-del", cost=Decimal("5000.00"), discount=Decimal("0.00"), date=now, is_deleted=True,
            ),
            models.Treatment(
                tenant_id=tenant_a.id, patient_id=p3.id, doctor_id=doc_b.id,
                procedure="T3", cost=Decimal("600.15"), discount=Decimal("0.00"), date=now, is_deleted=False,
            ),
            models.Treatment(
                tenant_id=tenant_a.id, patient_id=p_del.id, doctor_id=doc_a.id,
                procedure="Tdel", cost=Decimal("2500.00"), discount=Decimal("0.00"), date=now, is_deleted=False,
            ),
            models.Treatment(
                tenant_id=tenant_b.id, patient_id=p_b.id,
                procedure="TB", cost=Decimal("9999.00"), discount=Decimal("0.00"), date=now, is_deleted=False,
            ),
            # Payments
            models.Payment(
                tenant_id=tenant_a.id, patient_id=p1.id, doctor_id=doc_a.id,
                amount=Decimal("200.00"), date=now, receipt_number=1, is_voided=False,
            ),
            models.Payment(
                tenant_id=tenant_a.id, patient_id=p1.id, doctor_id=doc_a.id,
                amount=Decimal("900.00"), date=now, receipt_number=2, is_voided=True,
            ),
            models.Payment(
                tenant_id=tenant_a.id, patient_id=p2.id, doctor_id=doc_a.id,
                amount=Decimal("400.00"), date=now, receipt_number=3, is_voided=False,
            ),
            models.Payment(
                tenant_id=tenant_a.id, patient_id=p_del.id, doctor_id=doc_a.id,
                amount=Decimal("500.00"), date=now, receipt_number=4, is_voided=False,
            ),
            models.Payment(
                tenant_id=tenant_b.id, patient_id=p_b.id,
                amount=Decimal("10000.00"), date=now, receipt_number=1, is_voided=False,
            ),
            # Adjustments
            models.PatientAccountAdjustment(
                tenant_id=tenant_a.id, patient_id=p1.id, doctor_id=doc_a.id,
                adjustment_type="general_discount", amount=Decimal("50.00"), date=now, is_voided=False,
            ),
            models.PatientAccountAdjustment(
                tenant_id=tenant_a.id, patient_id=p1.id, doctor_id=doc_a.id,
                adjustment_type="general_discount", amount=Decimal("300.00"), date=now, is_voided=True,
            ),
            models.PatientAccountAdjustment(
                tenant_id=tenant_a.id, patient_id=p1.id, doctor_id=doc_a.id,
                adjustment_type="refund", amount=Decimal("25.00"), date=now, is_voided=False,
            ),
            models.PatientAccountAdjustment(
                tenant_id=tenant_a.id, patient_id=p1.id, doctor_id=doc_a.id,
                counterparty_patient_id=p2.id, transfer_group_id=transfer_gid,
                adjustment_type="transfer_out", amount=Decimal("50.00"), date=now, is_voided=False,
            ),
            models.PatientAccountAdjustment(
                tenant_id=tenant_a.id, patient_id=p2.id, doctor_id=doc_a.id,
                counterparty_patient_id=p1.id, transfer_group_id=transfer_gid,
                adjustment_type="transfer_in", amount=Decimal("50.00"), date=now, is_voided=False,
            ),
            models.PatientAccountAdjustment(
                tenant_id=tenant_a.id, patient_id=p2.id, doctor_id=doc_a.id,
                adjustment_type="refund", amount=Decimal("30.10"), date=now, is_voided=False,
            ),
            models.PatientAccountAdjustment(
                tenant_id=tenant_a.id, patient_id=p2.id, doctor_id=doc_a.id,
                adjustment_type="refund", amount=Decimal("100.00"), date=now, is_voided=True,
            ),
        ]
    )
    await async_db_session.flush()

    ref_pos = await FinanceSummaryService(async_db_session, tenant_a.id).get_patient_position_totals()
    helper_pos = await get_patient_position_totals(async_db_session, tenant_a.id)
    assert ref_pos == helper_pos == {
        "gross_receivables": Decimal("1325.40"),
        "patient_credit_liabilities": Decimal("419.90"),
        "net_position": Decimal("905.50"),
    }

    rep_all = await reporting_crud.get_financial_stats(
        async_db_session, tenant_a.id, timezone_name="UTC", business_date=today
    )
    assert isinstance(rep_all["outstanding"], Decimal)
    assert rep_all["outstanding"] == Decimal("1325.40")
    assert rep_all["gross_receivables"] == Decimal("1325.40")
    assert rep_all["patient_credit_liabilities"] == Decimal("419.90")
    assert rep_all["net_position"] == Decimal("905.50")

    rep_doc_a = await reporting_crud.get_financial_stats(
        async_db_session,
        tenant_a.id,
        timezone_name="UTC",
        business_date=today,
        doctor_patient_scope_id=doc_a.id,
        is_doctor=True,
    )
    assert rep_doc_a["gross_receivables"] == Decimal("725.25")
    assert rep_doc_a["patient_credit_liabilities"] == Decimal("419.90")
    assert rep_doc_a["net_position"] == Decimal("305.35")

    rep_doc_b = await reporting_crud.get_financial_stats(
        async_db_session,
        tenant_a.id,
        timezone_name="UTC",
        business_date=today,
        doctor_patient_scope_id=doc_b.id,
        is_doctor=True,
    )
    assert rep_doc_b["gross_receivables"] == Decimal("600.15")
    assert rep_doc_b["patient_credit_liabilities"] == Decimal("0.00")
    assert rep_doc_b["net_position"] == Decimal("600.15")

    bill_all = await billing_crud.get_financial_stats(async_db_session, tenant_a.id)
    assert isinstance(bill_all["outstanding"], Decimal)
    assert bill_all["gross_receivables"] == Decimal("1325.40")
    assert bill_all["patient_credit_liabilities"] == Decimal("419.90")
    assert bill_all["net_position"] == Decimal("905.50")

    bill_doc_a = await billing_crud.get_financial_stats(
        async_db_session, tenant_a.id, doctor_id=doc_a.id
    )
    assert bill_doc_a["gross_receivables"] == Decimal("725.25")
    assert bill_doc_a["patient_credit_liabilities"] == Decimal("419.90")
    assert bill_doc_a["net_position"] == Decimal("305.35")

    # Tenant B remains completely isolated
    pos_b = await get_patient_position_totals(async_db_session, tenant_b.id)
    assert pos_b == {
        "gross_receivables": Decimal("0.00"),
        "patient_credit_liabilities": Decimal("1.00"),
        "net_position": Decimal("-1.00"),
    }
    assert isinstance(date.today(), date)
