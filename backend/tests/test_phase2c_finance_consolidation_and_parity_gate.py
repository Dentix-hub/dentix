"""Phase 2C (PR-6) tests: finance chain consolidation, adjustment-aware parity, and 409 gate."""

from __future__ import annotations

import os
import re
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi import HTTPException

import backend.routers as routers_pkg
from backend import models, schemas
from backend.routers import accounting as accounting_router
from backend.routers import admin_features, admin_finance_parity
from backend.routers import laboratories as laboratories_router
from backend.routers import metrics as metrics_router
from backend.services.accounting_service import (
    AccountingService,
    DecimalSafeAccountingService,
)
from backend.services.feature_service import FeatureFlagService
from backend.services.finance_parity_service import FinanceParityService

DELETED_MODULES = (
    "billing_service_legacy",
    "analytics_service_legacy",
    "reporting_legacy",
    "accounting_service_legacy",
    "accounting_service_period",
    "accounting_service_pre_hire_proration",
    "accounting_decimal_service",
    "inventory_decimal_service",
    "metrics_legacy",
    "metrics_decimal",
    "laboratories_decimal",
    "accounting_legacy",
    "accounting_pre_cancelled_filter",
    "accounting_decimal",
    "_DECIMAL_FACADES",
)


def test_no_references_to_deleted_finance_chain_files():
    backend_root = Path(__file__).resolve().parents[1]
    this_file = Path(__file__).resolve()
    pattern = re.compile(r"\b(" + "|".join(re.escape(m) for m in DELETED_MODULES) + r")\b")
    matches: list[str] = []

    for dirpath, dirnames, filenames in os.walk(backend_root):
        dirnames[:] = [d for d in dirnames if d != "__pycache__"]
        for fname in filenames:
            if not fname.endswith(".py"):
                continue
            fpath = Path(dirpath) / fname
            if fpath.resolve() == this_file:
                continue
            text = fpath.read_text(encoding="utf-8", errors="ignore")
            for lineno, line in enumerate(text.splitlines(), start=1):
                if pattern.search(line):
                    matches.append(f"{fpath.relative_to(backend_root)}:{lineno}: {line.strip()}")

    assert matches == [], "Stale references to deleted finance modules:\n" + "\n".join(matches)


def test_routers_package_has_no_decimal_facade_getattr():
    assert not hasattr(routers_pkg, "__getattr__")
    assert not hasattr(routers_pkg, "_DECIMAL_FACADES")
    assert accounting_router.router.prefix == "/accounting"
    assert metrics_router.router.prefix == "/metrics"
    assert hasattr(laboratories_router, "build_lab_stats_payload")
    assert DecimalSafeAccountingService is AccountingService


@pytest.mark.asyncio
async def test_accounting_service_doctor_details_decimal_safe_and_excludes_cancelled_lab(async_db_session):
    tenant = models.Tenant(name="Dec Clinic", is_active=True, timezone="UTC")
    async_db_session.add(tenant)
    await async_db_session.flush()

    doctor = models.User(
        username="dec_doc",
        email="dec_doc@test.com",
        hashed_password="hash",
        role="doctor",
        tenant_id=tenant.id,
        commission_percent=Decimal("40.00"),
        fixed_salary=Decimal("1000.00"),
        per_appointment_fee=Decimal("25.00"),
        is_active=True,
    )
    patient = models.Patient(tenant_id=tenant.id, name="Dec Patient", age=32, phone="0501234567")
    lab = models.Laboratory(tenant_id=tenant.id, name="Dec Lab", is_active=True)
    async_db_session.add_all([doctor, patient, lab])
    await async_db_session.flush()

    now = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc).replace(tzinfo=None)
    tx = models.Treatment(
        tenant_id=tenant.id,
        patient_id=patient.id,
        doctor_id=doctor.id,
        procedure="Crown",
        diagnosis="Caries",
        cost=Decimal("1500.50"),
        discount=Decimal("100.25"),
        date=now,
        status="Done",
    )
    active_order = models.LabOrder(
        tenant_id=tenant.id,
        patient_id=patient.id,
        doctor_id=doctor.id,
        laboratory_id=lab.id,
        work_type="Crown",
        cost=Decimal("400.00"),
        status="in_progress",
        order_date=now,
    )
    cancelled_order = models.LabOrder(
        tenant_id=tenant.id,
        patient_id=patient.id,
        doctor_id=doctor.id,
        laboratory_id=lab.id,
        work_type="Bridge",
        cost=Decimal("900.00"),
        status="cancelled",
        order_date=now,
    )
    async_db_session.add_all([tx, active_order, cancelled_order])
    await async_db_session.flush()

    svc = AccountingService(async_db_session, tenant.id)
    start, end = svc.parse_date_range("2026-12-01", "2026-12-31")
    details = await svc.get_doctor_details_data(doctor.id, start, end)

    assert details is not None
    assert len(details["lab_orders"]) == 1
    assert details["lab_orders"][0]["id"] == active_order.id
    assert details["lab_cost"] == 400.0
    assert details["treatments"][0]["net"] == Decimal("1400.25")


@pytest.mark.asyncio
async def test_finance_parity_includes_adjustments_and_blocks_flag_enable_with_409(async_db_session):
    tenant = models.Tenant(name="Parity Clinic", is_active=True, timezone="UTC")
    async_db_session.add(tenant)
    await async_db_session.flush()

    super_admin = models.User(
        username="sa_gate",
        email="sa_gate@test.com",
        hashed_password="hash",
        role="super_admin",
        tenant_id=tenant.id,
        is_active=True,
    )
    patient = models.Patient(tenant_id=tenant.id, name="Adj Patient", age=29, phone="0509998888")
    flag = models.FeatureFlag(
        key="clinical_vnext_finance_read",
        description="VNext finance read",
        is_global_enabled=False,
        rollout_percentage=0,
    )
    async_db_session.add_all([super_admin, patient, flag])
    await async_db_session.flush()

    # Global enablement must always be blocked with 409
    with pytest.raises(HTTPException) as global_exc:
        await admin_features.update_flag(
            key="clinical_vnext_finance_read",
            update_data=schemas.FeatureFlagUpdate(is_global_enabled=True),
            db=async_db_session,
            current_user=super_admin,
        )
    assert global_exc.value.status_code == 409

    # Unlinked legacy treatment creates parity discrepancy -> readiness False & override 409
    tx = models.Treatment(
        tenant_id=tenant.id,
        patient_id=patient.id,
        doctor_id=super_admin.id,
        procedure="Filling",
        diagnosis="Caries",
        cost=Decimal("500.00"),
        discount=Decimal("0.00"),
        date=datetime(2026, 12, 5, 10, 0),
        status="Done",
    )
    payment = models.Payment(
        tenant_id=tenant.id,
        patient_id=patient.id,
        doctor_id=super_admin.id,
        amount=Decimal("200.00"),
        date=datetime(2026, 12, 5, 11, 0),
    )
    discount_adj = models.PatientAccountAdjustment(
        tenant_id=tenant.id,
        patient_id=patient.id,
        adjustment_type="general_discount",
        amount=Decimal("50.00"),
        notes="Loyalty discount",
        date=datetime(2026, 12, 5, 12, 0),
        created_by_user_id=super_admin.id,
        is_voided=False,
    )
    refund_adj = models.PatientAccountAdjustment(
        tenant_id=tenant.id,
        patient_id=patient.id,
        adjustment_type="refund",
        amount=Decimal("25.00"),
        notes="Partial refund",
        date=datetime(2026, 12, 5, 13, 0),
        created_by_user_id=super_admin.id,
        is_voided=False,
    )
    async_db_session.add_all([tx, payment, discount_adj, refund_adj])
    await async_db_session.flush()

    parity_svc = FinanceParityService(async_db_session)
    patient_parity = await parity_svc.compute_patient_parity(tenant.id, patient.id)
    # Balance = (500 - 50) - (200 - 25) = 450 - 175 = 275.00
    assert patient_parity.legacy_balance == Decimal("275.00")
    assert patient_parity.is_parity_match is False

    readiness_dirty = await admin_finance_parity.get_tenant_finance_read_readiness(
        tenant_id=tenant.id,
        db=async_db_session,
        current_user=super_admin,
    )
    assert readiness_dirty.is_ready is False
    assert readiness_dirty.patients_with_discrepancy == 1

    with pytest.raises(HTTPException) as override_exc:
        await admin_features.set_tenant_override(
            override=schemas.TenantFeatureOverride(
                tenant_id=tenant.id,
                feature_key="clinical_vnext_finance_read",
                is_enabled=True,
            ),
            db=async_db_session,
            current_user=super_admin,
        )
    assert override_exc.value.status_code == 409
    assert override_exc.value.detail["code"] == "FINANCE_PARITY_GATE_BLOCKED"

    # Disabling override must always be allowed even when parity is dirty
    disabled_row = await admin_features.set_tenant_override(
        override=schemas.TenantFeatureOverride(
            tenant_id=tenant.id,
            feature_key="clinical_vnext_finance_read",
            is_enabled=False,
        ),
        db=async_db_session,
        current_user=super_admin,
    )
    assert disabled_row.is_enabled is False

    # Link the treatment to a native work item so parity matches cleanly -> 200 OK
    wi = models.ClinicalWorkItem(
        tenant_id=tenant.id,
        patient_id=patient.id,
        kind="procedure",
        code="REST_COMPOSITE",
        status="completed",
    )
    async_db_session.add(wi)
    await async_db_session.flush()
    tx.work_item_id = wi.id
    await async_db_session.flush()

    readiness_clean = await admin_finance_parity.get_tenant_finance_read_readiness(
        tenant_id=tenant.id,
        db=async_db_session,
        current_user=super_admin,
    )
    assert readiness_clean.is_ready is True
    assert readiness_clean.patients_with_discrepancy == 0
    assert readiness_clean.total_anomalies_count == 0

    enabled_row = await admin_features.set_tenant_override(
        override=schemas.TenantFeatureOverride(
            tenant_id=tenant.id,
            feature_key="clinical_vnext_finance_read",
            is_enabled=True,
        ),
        db=async_db_session,
        current_user=super_admin,
    )
    assert enabled_row.is_enabled is True
    assert await FeatureFlagService.is_feature_enabled(
        async_db_session, "clinical_vnext_finance_read", tenant.id
    ) is True
