"""Comprehensive tests for Batch 2 Patient Account Adjustments.

Covers:
- Hand-worked arithmetic & cross-module parity across InvoiceService,
  FinanceSummaryService, AccountingService, BillingService, crud.reporting,
  and crud.billing.
- Doctor commission impacts on refunds and atomic credit transfers.
- Clinic-wide cash invariance on patient-to-patient credit transfers.
- Atomic paired voiding & destination insufficient-funds guard.
- Strict cap validation and HTTP RBAC (admin/super_admin/manager ONLY).
- Multi-tenant HTTP isolation and Alembic RLS / CheckConstraint contracts.
"""

from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
import uuid

import pytest
from sqlalchemy import select

from backend import models, schemas
from backend.auth import create_access_token, get_password_hash
from backend.crud import billing as billing_crud
from backend.crud import reporting as reporting_crud
from backend.services.accounting_service import AccountingService
from backend.services.billing_service import BillingService
from backend.services.finance_summary_service import FinanceSummaryService
from backend.services.invoice_service import InvoiceService
from backend.services.patient_account_adjustment_service import (
    PatientAccountAdjustmentService,
)


def _utc_now_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _headers_for(user: models.User) -> dict[str, str]:
    token = create_access_token(
        data={
            "sub": user.username,
            "role": user.role,
            "tenant_id": user.tenant_id,
        }
    )
    return {"Authorization": f"Bearer {token}"}


def _create_user(
    db_session,
    *,
    role: str,
    tenant_id: int,
    commission_percent: float = 0.0,
) -> models.User:
    uid = uuid.uuid4().hex[:8]
    user = models.User(
        username=f"{role}_{uid}",
        email=f"{role}_{uid}@clinic.test",
        hashed_password=get_password_hash("StrongPass123!"),
        role=role,
        tenant_id=tenant_id,
        is_active=True,
        commission_percent=commission_percent,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    return user


def _create_patient(
    db_session,
    *,
    tenant_id: int,
    name: str,
    assigned_doctor_id: int | None = None,
) -> models.Patient:
    uid = uuid.uuid4().hex[:6]
    patient = models.Patient(
        name=name,
        age=32,
        phone=f"010{uid}",
        medical_history="",
        notes="",
        tenant_id=tenant_id,
        assigned_doctor_id=assigned_doctor_id,
        is_deleted=False,
    )
    db_session.add(patient)
    db_session.commit()
    db_session.refresh(patient)
    return patient


@pytest.mark.asyncio
async def test_general_discount_hand_worked_math_and_cross_module_parity(
    async_db_session,
):
    now = _utc_now_naive()
    today_date = now.date()
    tenant = models.Tenant(
        id=9101,
        name="Discount Parity Clinic",
        timezone="UTC",
        is_active=True,
    )
    doc_a = models.User(
        id=9102,
        username="doc_parity_a",
        email="doca@parity.test",
        hashed_password=get_password_hash("pass1234"),
        role="doctor",
        tenant_id=tenant.id,
        commission_percent=25.0,
        is_active=True,
    )
    admin = models.User(
        id=9103,
        username="admin_parity",
        email="admin@parity.test",
        hashed_password=get_password_hash("pass1234"),
        role="admin",
        tenant_id=tenant.id,
        is_active=True,
    )
    patient = models.Patient(
        id=9104,
        name="Patient Parity",
        age=35,
        phone="01091049104",
        medical_history="",
        notes="",
        tenant_id=tenant.id,
        assigned_doctor_id=doc_a.id,
        is_deleted=False,
    )
    async_db_session.add_all(
        [
            tenant,
            doc_a,
            admin,
            patient,
            models.Treatment(
                id=9105,
                tenant_id=tenant.id,
                patient_id=patient.id,
                doctor_id=doc_a.id,
                procedure="Crown",
                diagnosis="Fracture",
                cost=Decimal("1000.00"),
                discount=Decimal("100.00"),
                date=now,
                is_deleted=False,
            ),
            models.Payment(
                id=9106,
                tenant_id=tenant.id,
                patient_id=patient.id,
                doctor_id=doc_a.id,
                amount=Decimal("300.00"),
                date=now,
            ),
        ]
    )
    await async_db_session.commit()

    adj_service = PatientAccountAdjustmentService(async_db_session, tenant.id)
    created = await adj_service.create_general_discount(
        schemas.PatientDiscountCreate(
            patient_id=patient.id,
            amount=Decimal("200.00"),
            doctor_id=doc_a.id,
            date=now,
            notes="Family courtesy discount",
        ),
        admin,
    )
    assert created["adjustment_type"] == "general_discount"
    assert created["amount"] == Decimal("200.00")

    summary = await adj_service.get_patient_account_summary(patient.id)
    assert summary["gross_treatments"] == Decimal("1000.00")
    assert summary["treatment_discounts"] == Decimal("100.00")
    assert summary["general_discounts"] == Decimal("200.00")
    assert summary["total_discounts"] == Decimal("300.00")
    assert summary["net_invoiced"] == Decimal("700.00")
    assert summary["net_paid"] == Decimal("300.00")
    assert summary["outstanding_balance"] == Decimal("400.00")
    assert summary["credit_balance"] == Decimal("0.00")

    invoice = await InvoiceService(async_db_session, tenant.id).get_patient_invoice(
        patient.id
    )
    assert invoice["totals"]["gross_total"] == Decimal("1000.00")
    assert invoice["totals"]["discount_total"] == Decimal("300.00")
    assert invoice["totals"]["general_discount_total"] == Decimal("200.00")
    assert invoice["totals"]["net_total"] == Decimal("700.00")
    assert invoice["totals"]["paid_total"] == Decimal("300.00")
    assert invoice["totals"]["remaining_total"] == Decimal("400.00")
    assert len(invoice["adjustments"]) == 1

    fin_summary = await FinanceSummaryService(async_db_session, tenant.id).get_summary(
        start_date=today_date.isoformat(),
        end_date=today_date.isoformat(),
    )
    assert fin_summary["income"]["gross_revenue"] == pytest.approx(1000.0)
    assert fin_summary["income"]["total_discounts"] == pytest.approx(300.0)
    assert fin_summary["income"]["net_revenue"] == pytest.approx(700.0)
    assert fin_summary["income"]["total_collected"] == pytest.approx(300.0)
    assert fin_summary["income"]["outstanding"] == pytest.approx(400.0)

    accounting = AccountingService(async_db_session, tenant.id)
    assert await accounting.get_total_income(now, now) == pytest.approx(700.0)
    doc_stats = await accounting.get_treatment_stats_by_doctor(now, now, [doc_a.id])
    assert doc_stats[doc_a.id]["treatment_count"] == 1
    assert doc_stats[doc_a.id]["total_discount"] == pytest.approx(300.0)
    assert doc_stats[doc_a.id]["revenue"] == pytest.approx(700.0)

    pat_report = await accounting.get_patients_report(start=now, end=now)
    assert pat_report["summary"]["total_invoiced"] == pytest.approx(700.0)
    assert pat_report["summary"]["total_paid"] == pytest.approx(300.0)
    assert pat_report["summary"]["total_outstanding"] == pytest.approx(400.0)

    pat_details = await accounting.get_patient_financial_details(patient.id)
    assert pat_details["total_invoiced"] == pytest.approx(700.0)
    assert pat_details["total_paid"] == pytest.approx(300.0)
    assert pat_details["outstanding_balance"] == pytest.approx(400.0)
    assert pat_details["general_discounts"] == pytest.approx(200.0)
    assert len(pat_details["adjustments"]) == 1

    bill_svc = BillingService(async_db_session, tenant.id)
    assert await bill_svc.get_outstanding_balance(patient.id) == pytest.approx(400.0)
    assert await bill_svc._calculate_revenue() == pytest.approx(700.0)
    assert await bill_svc._calculate_total_discount() == pytest.approx(300.0)

    rep_stats = await reporting_crud.get_financial_stats(
        async_db_session,
        tenant.id,
        timezone_name="UTC",
        business_date=today_date,
    )
    assert rep_stats["total_revenue"] == pytest.approx(700.0)
    assert rep_stats["today_revenue"] == pytest.approx(700.0)
    assert rep_stats["total_received"] == pytest.approx(300.0)
    assert rep_stats["today_received"] == pytest.approx(300.0)
    assert rep_stats["outstanding"] == pytest.approx(400.0)

    crud_stats = await billing_crud.get_financial_stats(
        async_db_session, tenant.id, doctor_id=doc_a.id
    )
    assert crud_stats["total_revenue"] == pytest.approx(700.0)
    assert crud_stats["total_received"] == pytest.approx(300.0)
    assert crud_stats["outstanding"] == pytest.approx(400.0)


@pytest.mark.asyncio
async def test_refund_reduces_clinic_cash_and_doctor_commission(async_db_session):
    now = _utc_now_naive()
    today_date = now.date()
    tenant = models.Tenant(
        id=9201,
        name="Refund Clinic",
        timezone="UTC",
        is_active=True,
    )
    doc_a = models.User(
        id=9202,
        username="doc_refund_a",
        email="doca@refund.test",
        hashed_password=get_password_hash("pass1234"),
        role="doctor",
        tenant_id=tenant.id,
        commission_percent=30.0,
        is_active=True,
    )
    manager = models.User(
        id=9203,
        username="manager_refund",
        email="mgr@refund.test",
        hashed_password=get_password_hash("pass1234"),
        role="manager",
        tenant_id=tenant.id,
        is_active=True,
    )
    patient = models.Patient(
        id=9204,
        name="Refund Patient",
        age=29,
        phone="01092049204",
        medical_history="",
        notes="",
        tenant_id=tenant.id,
        assigned_doctor_id=doc_a.id,
        is_deleted=False,
    )
    async_db_session.add_all(
        [
            tenant,
            doc_a,
            manager,
            patient,
            models.Treatment(
                id=9205,
                tenant_id=tenant.id,
                patient_id=patient.id,
                doctor_id=doc_a.id,
                procedure="Implant Stage",
                diagnosis="Edentulous",
                cost=Decimal("1000.00"),
                discount=Decimal("0.00"),
                date=now,
                is_deleted=False,
            ),
            models.Payment(
                id=9206,
                tenant_id=tenant.id,
                patient_id=patient.id,
                doctor_id=doc_a.id,
                amount=Decimal("1000.00"),
                date=now,
            ),
        ]
    )
    await async_db_session.commit()

    adj_service = PatientAccountAdjustmentService(async_db_session, tenant.id)
    pre_summary = await adj_service.get_patient_account_summary(patient.id)
    assert pre_summary["suggested_doctor_id"] == doc_a.id

    refund = await adj_service.create_refund(
        schemas.PatientRefundCreate(
            patient_id=patient.id,
            amount=Decimal("400.00"),
            doctor_id=None,  # Auto-resolves to doc_a via suggested_doctor_id
            date=now,
            notes="Work cancelled",
        ),
        manager,
    )
    assert refund["doctor_id"] == doc_a.id

    post_summary = await adj_service.get_patient_account_summary(patient.id)
    assert post_summary["net_paid"] == Decimal("600.00")
    assert post_summary["outstanding_balance"] == Decimal("400.00")
    assert post_summary["refunds"] == Decimal("400.00")

    fin_summary = await FinanceSummaryService(async_db_session, tenant.id).get_summary(
        start_date=today_date.isoformat(),
        end_date=today_date.isoformat(),
    )
    assert fin_summary["income"]["total_collected"] == pytest.approx(600.0)
    assert fin_summary["income"]["outstanding"] == pytest.approx(400.0)

    analytics = await AccountingService(
        async_db_session, tenant.id
    ).get_doctor_revenue_analytics(now, now)
    doc_row = next(r for r in analytics if r["doctor_id"] == doc_a.id)
    assert doc_row["collected"] == pytest.approx(600.0)
    assert doc_row["commission_base"] == pytest.approx(600.0)
    assert doc_row["commission_amount"] == pytest.approx(180.0)

    invoice = await InvoiceService(async_db_session, tenant.id).get_patient_invoice(
        patient.id
    )
    assert invoice["totals"]["paid_total"] == Decimal("600.00")
    assert invoice["totals"]["refund_total"] == Decimal("400.00")
    assert invoice["totals"]["remaining_total"] == Decimal("400.00")


@pytest.mark.asyncio
async def test_credit_transfer_clinic_cash_invariance_and_atomic_void(async_db_session):
    now = _utc_now_naive()
    today_date = now.date()
    tenant = models.Tenant(
        id=9301,
        name="Family Transfer Clinic",
        timezone="UTC",
        is_active=True,
    )
    doc_a = models.User(
        id=9302,
        username="doc_tr_a",
        email="doca@tr.test",
        hashed_password=get_password_hash("pass1234"),
        role="doctor",
        tenant_id=tenant.id,
        commission_percent=30.0,
        is_active=True,
    )
    doc_b = models.User(
        id=9303,
        username="doc_tr_b",
        email="docb@tr.test",
        hashed_password=get_password_hash("pass1234"),
        role="doctor",
        tenant_id=tenant.id,
        commission_percent=20.0,
        is_active=True,
    )
    admin = models.User(
        id=9304,
        username="admin_tr",
        email="admin@tr.test",
        hashed_password=get_password_hash("pass1234"),
        role="admin",
        tenant_id=tenant.id,
        is_active=True,
    )
    father = models.Patient(
        id=9305,
        name="Father Account",
        age=45,
        phone="01093059305",
        medical_history="",
        notes="",
        tenant_id=tenant.id,
        assigned_doctor_id=doc_a.id,
        is_deleted=False,
    )
    son = models.Patient(
        id=9306,
        name="Son Account",
        age=14,
        phone="01093069306",
        medical_history="",
        notes="",
        tenant_id=tenant.id,
        assigned_doctor_id=doc_b.id,
        is_deleted=False,
    )
    async_db_session.add_all(
        [
            tenant,
            doc_a,
            doc_b,
            admin,
            father,
            son,
            models.Treatment(
                id=9307,
                tenant_id=tenant.id,
                patient_id=father.id,
                doctor_id=doc_a.id,
                procedure="Prosthodontics",
                diagnosis="Missing molar",
                cost=Decimal("1000.00"),
                discount=Decimal("0.00"),
                date=now,
                is_deleted=False,
            ),
            models.Payment(
                id=9308,
                tenant_id=tenant.id,
                patient_id=father.id,
                doctor_id=doc_a.id,
                amount=Decimal("1000.00"),
                date=now,
            ),
            models.Treatment(
                id=9309,
                tenant_id=tenant.id,
                patient_id=son.id,
                doctor_id=doc_b.id,
                procedure="Composite Filling",
                diagnosis="Caries",
                cost=Decimal("500.00"),
                discount=Decimal("0.00"),
                date=now,
                is_deleted=False,
            ),
        ]
    )
    await async_db_session.commit()

    adj_service = PatientAccountAdjustmentService(async_db_session, tenant.id)
    out_item, in_item = await adj_service.create_credit_transfer(
        schemas.PatientCreditTransferCreate(
            source_patient_id=father.id,
            destination_patient_id=son.id,
            amount=Decimal("400.00"),
            source_doctor_id=doc_a.id,
            destination_doctor_id=doc_b.id,
            date=now,
            notes="Father paying for son",
        ),
        admin,
    )
    assert out_item["transfer_group_id"] == in_item["transfer_group_id"]
    assert out_item["counterparty_patient_id"] == son.id
    assert in_item["counterparty_patient_id"] == father.id

    father_sum = await adj_service.get_patient_account_summary(father.id)
    son_sum = await adj_service.get_patient_account_summary(son.id)
    assert father_sum["net_paid"] == Decimal("600.00")
    assert father_sum["outstanding_balance"] == Decimal("400.00")
    assert son_sum["net_paid"] == Decimal("400.00")
    assert son_sum["outstanding_balance"] == Decimal("100.00")

    # Clinic-wide cash remains invariant at 1000.00
    fin_summary = await FinanceSummaryService(async_db_session, tenant.id).get_summary(
        start_date=today_date.isoformat(),
        end_date=today_date.isoformat(),
    )
    assert fin_summary["income"]["total_collected"] == pytest.approx(1000.0)
    assert fin_summary["income"]["outstanding"] == pytest.approx(500.0)

    analytics = await AccountingService(
        async_db_session, tenant.id
    ).get_doctor_revenue_analytics(now, now)
    by_doc = {r["doctor_id"]: r for r in analytics}
    assert by_doc[doc_a.id]["collected"] == pytest.approx(600.0)
    assert by_doc[doc_a.id]["commission_amount"] == pytest.approx(180.0)
    assert by_doc[doc_b.id]["collected"] == pytest.approx(400.0)
    assert by_doc[doc_b.id]["commission_amount"] == pytest.approx(80.0)

    # Test overpayment credit_balance surfacing via another transfer
    await adj_service.create_credit_transfer(
        schemas.PatientCreditTransferCreate(
            source_patient_id=father.id,
            destination_patient_id=son.id,
            amount=Decimal("200.00"),
            source_doctor_id=doc_a.id,
            destination_doctor_id=doc_b.id,
            date=now,
        ),
        admin,
    )
    son_overpaid = await AccountingService(
        async_db_session, tenant.id
    ).get_patient_financial_details(son.id)
    assert son_overpaid["total_paid"] == pytest.approx(600.0)
    assert son_overpaid["credit_balance"] == pytest.approx(100.0)
    assert son_overpaid["outstanding_balance"] == pytest.approx(0.0)

    # Guard: Refunding Son's paid balance blocks voiding the second transfer leg
    son_refund = await adj_service.create_refund(
        schemas.PatientRefundCreate(
            patient_id=son.id,
            amount=Decimal("500.00"),
            doctor_id=doc_b.id,
            date=now,
        ),
        admin,
    )
    with pytest.raises(ValueError, match="إلغاء التحويل"):
        await adj_service.void_adjustment(in_item["id"], admin)

    # Once Son's refund is voided, voiding Father's first transfer_out voids BOTH legs cleanly
    await adj_service.void_adjustment(son_refund["id"], admin, reason="Reversed test")
    voided_pair = await adj_service.void_adjustment(
        out_item["id"], admin, reason="Undo first transfer"
    )
    assert len(voided_pair) == 2
    assert all(row["is_voided"] is True for row in voided_pair)

    rows_check = (
        await async_db_session.execute(
            select(models.PatientAccountAdjustment).where(
                models.PatientAccountAdjustment.transfer_group_id
                == out_item["transfer_group_id"]
            )
        )
    ).scalars().all()
    assert len(rows_check) == 2
    assert all(r.is_voided for r in rows_check)

    # Recompute after void: first 400 transfer undone, 200 second transfer still active -> Father=800, Son=200
    assert (await adj_service.get_patient_account_summary(father.id))["net_paid"] == Decimal("800.00")
    assert (await adj_service.get_patient_account_summary(son.id))["net_paid"] == Decimal("200.00")


def test_http_endpoints_caps_validation_and_rbac_matrix(
    client, db_session, test_tenant
):
    admin = _create_user(db_session, role="admin", tenant_id=test_tenant.id, commission_percent=20.0)
    super_admin = _create_user(db_session, role="super_admin", tenant_id=test_tenant.id)
    manager = _create_user(db_session, role="manager", tenant_id=test_tenant.id)
    receptionist = _create_user(db_session, role="receptionist", tenant_id=test_tenant.id)
    doctor = _create_user(db_session, role="doctor", tenant_id=test_tenant.id)
    accountant = _create_user(db_session, role="accountant", tenant_id=test_tenant.id)
    nurse = _create_user(db_session, role="nurse", tenant_id=test_tenant.id)

    p1 = _create_patient(
        db_session, tenant_id=test_tenant.id, name="RBAC Source", assigned_doctor_id=admin.id
    )
    p2 = _create_patient(db_session, tenant_id=test_tenant.id, name="RBAC Dest")
    db_session.add_all(
        [
            models.Treatment(
                tenant_id=test_tenant.id,
                patient_id=p1.id,
                doctor_id=admin.id,
                procedure="Root Canal",
                diagnosis="Pulpitis",
                cost=Decimal("500.00"),
                discount=Decimal("0.00"),
                is_deleted=False,
            ),
            models.Payment(
                tenant_id=test_tenant.id,
                patient_id=p1.id,
                doctor_id=admin.id,
                amount=Decimal("300.00"),
            ),
        ]
    )
    db_session.commit()

    # Non-privileged roles MUST get 403 on every mutation endpoint
    for user in (receptionist, doctor, accountant, nurse):
        hdrs = _headers_for(user)
        assert (
            client.post(
                "/api/v1/patient-adjustments/discount",
                json={"patient_id": p1.id, "amount": 50},
                headers=hdrs,
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/v1/patient-adjustments/refund",
                json={"patient_id": p1.id, "amount": 50},
                headers=hdrs,
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/v1/patient-adjustments/transfer",
                json={
                    "source_patient_id": p1.id,
                    "destination_patient_id": p2.id,
                    "amount": 50,
                },
                headers=hdrs,
            ).status_code
            == 403
        )
        assert (
            client.delete("/api/v1/patient-adjustments/999999", headers=hdrs).status_code
            == 403
        )

    # Admin succeeds on general discount; cap violation returns 400
    admin_hdrs = _headers_for(admin)
    assert (
        client.post(
            "/api/v1/patient-adjustments/discount",
            json={"patient_id": p1.id, "expected_clinic_file_number": "unassigned", "amount": 600},
            headers={**admin_hdrs, "X-Client-Contract-Version": "2", "Idempotency-Key": "adj-disc-cap-01"},
        ).status_code
        == 400
    )
    disc_res = client.post(
        "/api/v1/patient-adjustments/discount",
        json={"patient_id": p1.id, "expected_clinic_file_number": "unassigned", "amount": 100, "notes": "Admin disc"},
        headers={**admin_hdrs, "X-Client-Contract-Version": "2", "Idempotency-Key": "adj-disc-ok-01"},
    )
    assert disc_res.status_code == 200

    # Manager succeeds on refund; refund > net_paid returns 400
    mgr_hdrs = _headers_for(manager)
    assert (
        client.post(
            "/api/v1/patient-adjustments/refund",
            json={"patient_id": p1.id, "expected_clinic_file_number": "unassigned", "amount": 350},
            headers={**mgr_hdrs, "X-Client-Contract-Version": "2", "Idempotency-Key": "adj-ref-cap-01"},
        ).status_code
        == 400
    )
    ref_res = client.post(
        "/api/v1/patient-adjustments/refund",
        json={"patient_id": p1.id, "expected_clinic_file_number": "unassigned", "amount": 50, "notes": "Partial refund"},
        headers={**mgr_hdrs, "X-Client-Contract-Version": "2", "Idempotency-Key": "adj-ref-ok-01"},
    )
    assert ref_res.status_code == 200
    refund_id = ref_res.json()["data"]["id"]

    # Super Admin succeeds on transfer & self-transfer / cap enforcement returns 400 / 422
    sa_hdrs = _headers_for(super_admin)
    assert (
        client.post(
            "/api/v1/patient-adjustments/transfer",
            json={
                "source_patient_id": p1.id,
                "source_expected_clinic_file_number": "unassigned",
                "destination_patient_id": p1.id,
                "destination_expected_clinic_file_number": "unassigned",
                "amount": 50,
            },
            headers={**sa_hdrs, "X-Client-Contract-Version": "2", "Idempotency-Key": "adj-tr-self-01"},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/v1/patient-adjustments/transfer",
            json={
                "source_patient_id": p1.id,
                "source_expected_clinic_file_number": "unassigned",
                "destination_patient_id": p2.id,
                "destination_expected_clinic_file_number": "unassigned",
                "amount": 0,
            },
            headers={**sa_hdrs, "X-Client-Contract-Version": "2", "Idempotency-Key": "adj-tr-zero-01"},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/v1/patient-adjustments/transfer",
            json={
                "source_patient_id": p1.id,
                "source_expected_clinic_file_number": "unassigned",
                "destination_patient_id": p2.id,
                "destination_expected_clinic_file_number": "unassigned",
                "amount": 260,
            },
            headers={**sa_hdrs, "X-Client-Contract-Version": "2", "Idempotency-Key": "adj-tr-cap-01"},
        ).status_code
        == 400
    )
    tr_res = client.post(
        "/api/v1/patient-adjustments/transfer",
        json={
            "source_patient_id": p1.id,
            "source_expected_clinic_file_number": "unassigned",
            "destination_patient_id": p2.id,
            "destination_expected_clinic_file_number": "unassigned",
            "amount": 100,
        },
        headers={**sa_hdrs, "X-Client-Contract-Version": "2", "Idempotency-Key": "adj-tr-ok-01"},
    )
    assert tr_res.status_code == 200

    # Void endpoint via manager
    del_res = client.delete(
        f"/api/v1/patient-adjustments/{refund_id}?reason=Error",
        headers={**mgr_hdrs, "X-Client-Contract-Version": "2", "Idempotency-Key": "adj-void-ok-01"},
    )
    assert del_res.status_code == 200

    ledger_res = client.get(
        f"/api/v1/patient-adjustments/patient/{p1.id}",
        headers=_headers_for(receptionist),  # RECEIVABLE_READ allowed for GET
    )
    assert ledger_res.status_code == 200
    summary = ledger_res.json()["data"]["summary"]
    assert float(summary["net_invoiced"]) == pytest.approx(400.0)
    assert float(summary["net_paid"]) == pytest.approx(200.0)


def test_http_cross_tenant_isolation(client, db_session):
    t1 = models.Tenant(name="Iso Clinic 1", is_active=True)
    t2 = models.Tenant(name="Iso Clinic 2", is_active=True)
    db_session.add_all([t1, t2])
    db_session.commit()
    db_session.refresh(t1)
    db_session.refresh(t2)

    a1 = _create_user(db_session, role="admin", tenant_id=t1.id)
    a2 = _create_user(db_session, role="admin", tenant_id=t2.id)
    p1 = _create_patient(db_session, tenant_id=t1.id, name="Tenant 1 Patient")
    p2 = _create_patient(db_session, tenant_id=t2.id, name="Tenant 2 Patient")
    db_session.add_all(
        [
            models.Treatment(
                tenant_id=t1.id,
                patient_id=p1.id,
                procedure="Extraction",
                diagnosis="Perio",
                cost=Decimal("500.00"),
                discount=Decimal("0.00"),
                is_deleted=False,
            ),
            models.Payment(
                tenant_id=t1.id,
                patient_id=p1.id,
                amount=Decimal("300.00"),
            ),
            models.Payment(
                tenant_id=t2.id,
                patient_id=p2.id,
                amount=Decimal("200.00"),
            ),
        ]
    )
    db_session.commit()

    hdrs_t1 = _headers_for(a1)
    hdrs_t2 = _headers_for(a2)
    created = client.post(
        "/api/v1/patient-adjustments/discount",
        json={"patient_id": p1.id, "expected_clinic_file_number": "unassigned", "amount": 100},
        headers={**hdrs_t1, "X-Client-Contract-Version": "2", "Idempotency-Key": "adj-iso-disc-t1"},
    )
    assert created.status_code == 200
    adj_id = created.json()["data"]["id"]

    # Tenant 2 Admin is strictly isolated with 404 across every operation on Tenant 1 data
    assert (
        client.get(
            f"/api/v1/patient-adjustments/patient/{p1.id}", headers=hdrs_t2
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/api/v1/patient-adjustments/discount",
            json={"patient_id": p1.id, "expected_clinic_file_number": "unassigned", "amount": 50},
            headers={**hdrs_t2, "X-Client-Contract-Version": "2", "Idempotency-Key": "adj-iso-disc-t2"},
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/api/v1/patient-adjustments/refund",
            json={"patient_id": p1.id, "expected_clinic_file_number": "unassigned", "amount": 50},
            headers={**hdrs_t2, "X-Client-Contract-Version": "2", "Idempotency-Key": "adj-iso-ref-t2"},
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/api/v1/patient-adjustments/transfer",
            json={
                "source_patient_id": p2.id,
                "source_expected_clinic_file_number": "unassigned",
                "destination_patient_id": p1.id,
                "destination_expected_clinic_file_number": "unassigned",
                "amount": 50,
            },
            headers={**hdrs_t2, "X-Client-Contract-Version": "2", "Idempotency-Key": "adj-iso-tr-t2"},
        ).status_code
        == 404
    )
    assert (
        client.delete(
            f"/api/v1/patient-adjustments/{adj_id}",
            headers={**hdrs_t2, "X-Client-Contract-Version": "2", "Idempotency-Key": "adj-iso-del-t2"},
        ).status_code
        == 404
    )


def test_schema_and_migration_contracts():
    constraint_names = {
        c.name for c in models.PatientAccountAdjustment.__table__.constraints if c.name
    }
    assert "ck_patient_account_adjustments_amount_positive" in constraint_names
    assert "ck_patient_account_adjustments_type_valid" in constraint_names
    assert "ck_patient_account_adjustments_no_self_transfer" in constraint_names
    assert "ck_patient_account_adjustments_transfer_fields" in constraint_names

    mig_path = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "8a9b0c1d2e3f_add_patient_account_adjustments.py"
    )
    text = mig_path.read_text(encoding="utf-8")
    assert 'TABLE_NAME = "patient_account_adjustments"' in text
    assert "ENABLE ROW LEVEL SECURITY" in text
    assert "FORCE ROW LEVEL SECURITY" in text
    assert "{TABLE_NAME}_tenant_policy" in text
    assert "trg_paa_{col_name}_parent_tenant" in text

    from backend.scripts.preflight_migrations import _child_tenant_trigger_name

    for fk_col in (
        "patient_id",
        "counterparty_patient_id",
        "doctor_id",
        "created_by_user_id",
        "voided_by_user_id",
    ):
        assert fk_col in text
        trg_name = _child_tenant_trigger_name("patient_account_adjustments", fk_col)
        assert trg_name == f"trg_paa_{fk_col}_parent_tenant"
        assert len(trg_name.encode("utf-8")) <= 63
