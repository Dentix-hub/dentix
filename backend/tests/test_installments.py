"""Tests for Phase 4A Installments: schedule, locking, cascade void, R4 refund, parity, and PG RLS."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import os
from pathlib import Path
import uuid

from alembic import command
from alembic.config import Config
from fastapi import HTTPException
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from backend import models
from backend.scripts import preflight_migrations as preflight
from backend.services.finance_parity_service import FinanceParityService
from backend.services.installment_flags import FEATURE_FLAG_INSTALLMENTS
from backend.services.installment_service import (
    derive_item_status,
    generate_equal_split_schedule,
)


def _enable_installments(db_session, tenant_id: int) -> None:
    if not db_session.query(models.FeatureFlag).filter_by(key=FEATURE_FLAG_INSTALLMENTS).first():
        db_session.add(
            models.FeatureFlag(
                key=FEATURE_FLAG_INSTALLMENTS,
                description="test installments flag",
                is_global_enabled=False,
                rollout_percentage=0,
            )
        )
    if (
        not db_session.query(models.TenantFeature)
        .filter_by(tenant_id=tenant_id, feature_key=FEATURE_FLAG_INSTALLMENTS)
        .first()
    ):
        db_session.add(
            models.TenantFeature(
                tenant_id=tenant_id,
                feature_key=FEATURE_FLAG_INSTALLMENTS,
                is_enabled=True,
            )
        )
    db_session.commit()


def test_equal_split_rounding_remainder_on_last_installment():
    today = date(2026, 12, 20)
    rows = generate_equal_split_schedule(
        total_amount=Decimal("1000.00"),
        down_payment=Decimal("0.00"),
        num_installments=3,
        first_due_date=date(2027, 1, 31),
        clinic_today=today,
    )
    assert [r["amount"] for r in rows] == [
        Decimal("333.33"),
        Decimal("333.33"),
        Decimal("333.34"),
    ]
    assert sum(r["amount"] for r in rows) == Decimal("1000.00")
    # Calendar-month clamping: Jan 31 -> Feb 28 (2027 non-leap) -> Mar 31
    assert [r["due_date"] for r in rows] == [
        date(2027, 1, 31),
        date(2027, 2, 28),
        date(2027, 3, 31),
    ]

    with_down = generate_equal_split_schedule(
        total_amount=Decimal("1000.00"),
        down_payment=Decimal("250.00"),
        num_installments=3,
        first_due_date=date(2027, 1, 15),
        clinic_today=today,
    )
    assert with_down[0]["is_down_payment"] is True
    assert with_down[0]["amount"] == Decimal("250.00")
    assert with_down[0]["due_date"] == today
    assert sum(r["amount"] for r in with_down) == Decimal("1000.00")

    with pytest.raises(HTTPException):
        generate_equal_split_schedule(
            total_amount=Decimal("100.00"),
            down_payment=Decimal("150.00"),
            num_installments=2,
            first_due_date=today,
            clinic_today=today,
        )

    # Derived statuses
    assert derive_item_status(plan_status="active", amount=Decimal("100"), paid_amount=Decimal("100"), due_date=today - timedelta(days=5), clinic_today=today) == "paid"
    assert derive_item_status(plan_status="active", amount=Decimal("100"), paid_amount=Decimal("40"), due_date=today - timedelta(days=1), clinic_today=today) == "overdue"
    assert derive_item_status(plan_status="active", amount=Decimal("100"), paid_amount=Decimal("40"), due_date=today, clinic_today=today) == "partial"
    assert derive_item_status(plan_status="active", amount=Decimal("100"), paid_amount=Decimal("0"), due_date=today, clinic_today=today) == "pending"
    assert derive_item_status(plan_status="cancelled", amount=Decimal("100"), paid_amount=Decimal("0"), due_date=today - timedelta(days=1), clinic_today=today) == "cancelled"


def test_installments_flag_off_noop_and_full_lifecycle(
    client, db_session, test_tenant, admin_headers
):
    patient = models.Patient(
        tenant_id=test_tenant.id,
        name="Installment Patient",
        phone="01055556666",
    )
    db_session.add(patient)
    db_session.commit()

    # Flag OFF: list returns enabled=false, create returns 404.
    r_off = client.get(f"/api/v1/installments/patients/{patient.id}", headers=admin_headers)
    assert r_off.status_code == 200
    assert r_off.json()["data"]["enabled"] is False
    assert r_off.json()["data"]["plans"] == []

    r_create_off = client.post(
        "/api/v1/installments/plans",
        json={
            "patient_id": patient.id,
            "title": "Ortho Plan",
            "total_amount": "1000.00",
            "down_payment": "100.00",
            "num_installments": 3,
            "first_due_date": "2027-01-15",
        },
        headers={
            **admin_headers,
            "X-Client-Contract-Version": "2",
            "Idempotency-Key": "inst-flag-off-01",
        },
    )
    assert r_create_off.status_code == 404

    _enable_installments(db_session, test_tenant.id)

    # Create plan with an overdue first installment to test derived overdue status.
    past_due = (date.today() - timedelta(days=3)).isoformat()
    r_plan = client.post(
        "/api/v1/installments/plans",
        json={
            "patient_id": patient.id,
            "title": "Implant Plan",
            "total_amount": "1000.00",
            "down_payment": "0.00",
            "num_installments": 3,
            "first_due_date": past_due,
        },
        headers={**admin_headers, "X-Client-Contract-Version": "2", "Idempotency-Key": "inst-plan-01"},
    )
    assert r_plan.status_code == 200
    plan = r_plan.json()["data"]
    assert len(plan["items"]) == 3
    assert [it["amount"] for it in plan["items"]] == ["333.33", "333.33", "333.34"]
    assert plan["items"][0]["status"] == "overdue"
    assert plan["overdue_count"] == 1

    # Emergency cash payment must NOT auto-allocate to installments.
    r_cash = client.post(
        "/api/v1/payments",
        json={
            "patient_id": patient.id,
            "expected_clinic_file_number": patient.clinic_file_number or "unassigned",
            "amount": 50.0,
            "date": datetime.now(timezone.utc).isoformat(),
        },
        headers={**admin_headers, "X-Client-Contract-Version": "2", "Idempotency-Key": "inst-cash-01"},
    )
    assert r_cash.status_code == 200
    plan_after_cash = client.get(f"/api/v1/installments/patients/{patient.id}", headers=admin_headers).json()["data"]["plans"][0]
    assert plan_after_cash["paid_amount"] == "0.00"

    # Manual edit rejecting mismatched total.
    item0, item1, item2 = plan["items"]
    r_bad_edit = client.patch(
        f"/api/v1/installments/plans/{plan['id']}/items",
        json={"items": [{"id": item0["id"], "amount": "400.00"}]},
        headers=admin_headers,
    )
    assert r_bad_edit.status_code == 422

    # Partial collect on item 1 (future due date) -> partial.
    r_part = client.post(
        f"/api/v1/installments/plans/{plan['id']}/collect",
        json={
            "amount": "100.00",
            "payment_method": "cash",
            "allocations": [{"installment_item_id": item1["id"], "amount": "100.00"}],
        },
        headers={**admin_headers, "X-Client-Contract-Version": "2", "Idempotency-Key": "inst-part-01"},
    )
    assert r_part.status_code == 200
    pay_part_id = r_part.json()["data"]["payment_id"]
    p_state = r_part.json()["data"]["plan"]
    assert p_state["items"][1]["status"] == "partial"
    assert p_state["items"][1]["paid_amount"] == "100.00"

    # Over-allocation rejected with 422.
    r_over = client.post(
        f"/api/v1/installments/plans/{plan['id']}/collect",
        json={
            "amount": "50.00",
            "allocations": [{"installment_item_id": item1["id"], "amount": "80.00"}],
        },
        headers={**admin_headers, "X-Client-Contract-Version": "2", "Idempotency-Key": "inst-over-01"},
    )
    assert r_over.status_code == 422

    # Manual edit cannot reduce below already paid amount.
    r_below_paid = client.patch(
        f"/api/v1/installments/plans/{plan['id']}/items",
        json={
            "items": [
                {"id": item1["id"], "amount": "50.00"},
                {"id": item2["id"], "amount": "616.67"},
            ]
        },
        headers=admin_headers,
    )
    assert r_below_paid.status_code == 422

    # Due list includes overdue item0 and partial item1.
    r_due = client.get("/api/v1/installments/due?days_ahead=60", headers=admin_headers)
    assert r_due.status_code == 200
    due_ids = {d["item_id"] for d in r_due.json()["data"]["items"]}
    assert item0["id"] in due_ids and item1["id"] in due_ids

    # Direct delete is blocked (409); void payment reverts allocation and logs void in AuditLog.
    assert client.delete(f"/api/v1/payments/{pay_part_id}", headers=admin_headers).status_code == 409
    r_void = client.post(
        f"/api/v1/payments/{pay_part_id}/void",
        json={"reason": "test installment reversal"},
        headers={**admin_headers, "X-Client-Contract-Version": "2", "Idempotency-Key": "inst-void-01"},
    )
    assert r_void.status_code == 200
    p_after_void = client.get(f"/api/v1/installments/patients/{patient.id}", headers=admin_headers).json()["data"]["plans"][0]
    assert p_after_void["items"][1]["status"] == "pending"
    assert p_after_void["items"][1]["paid_amount"] == "0.00"

    audit_row = (
        db_session.query(models.AuditLog)
        .filter_by(tenant_id=test_tenant.id, entity_type="payment", entity_id=pay_part_id, action="void")
        .order_by(models.AuditLog.id.desc())
        .first()
    )
    assert audit_row is not None

    # Pay all 3 items -> plan becomes completed; refund adjustment does NOT change status (Decision R4).
    r_full = client.post(
        f"/api/v1/installments/plans/{plan['id']}/collect",
        json={
            "amount": "1000.00",
            "allocations": [
                {"installment_item_id": item0["id"], "amount": "333.33"},
                {"installment_item_id": item1["id"], "amount": "333.33"},
                {"installment_item_id": item2["id"], "amount": "333.34"},
            ],
        },
        headers={**admin_headers, "X-Client-Contract-Version": "2", "Idempotency-Key": "inst-full-01"},
    )
    assert r_full.status_code == 200
    full_plan = r_full.json()["data"]["plan"]
    assert full_plan["status"] == "completed"
    assert all(it["status"] == "paid" for it in full_plan["items"])

    # Refund adjustment leaves installment status untouched.
    adj = models.PatientAccountAdjustment(
        tenant_id=test_tenant.id,
        patient_id=patient.id,
        adjustment_type="refund",
        amount=Decimal("100.00"),
        notes="Test refund",
    )
    db_session.add(adj)
    db_session.commit()
    after_refund = client.get(f"/api/v1/installments/patients/{patient.id}", headers=admin_headers).json()["data"]["plans"][0]
    assert after_refund["status"] == "completed"
    assert all(it["status"] == "paid" for it in after_refund["items"])

    # Plan cancellation preserves historical payments.
    r_cancel = client.post(
        f"/api/v1/installments/plans/{plan['id']}/cancel",
        headers={**admin_headers, "X-Client-Contract-Version": "2", "Idempotency-Key": "inst-cancel-01"},
    )
    assert r_cancel.status_code == 200
    assert r_cancel.json()["data"]["status"] == "cancelled"
    assert db_session.query(models.Payment).filter_by(id=r_full.json()["data"]["payment_id"]).first() is not None


@pytest.mark.asyncio
async def test_installments_zero_drift_with_finance_parity_service(async_db_session):
    from backend.schemas.installments import AllocationSpec, InstallmentCollectRequest, InstallmentPlanCreate
    from backend.services.installment_service import (
        collect_installment_payment,
        create_installment_plan,
    )

    tenant = models.Tenant(name="Parity Installment Clinic", subscription_status="active", plan="professional", is_active=True)
    async_db_session.add(tenant)
    await async_db_session.flush()
    user = models.User(
        username=f"fin_{uuid.uuid4().hex[:6]}",
        hashed_password="x",
        role="admin",
        tenant_id=tenant.id,
        is_active=True,
    )
    patient = models.Patient(tenant_id=tenant.id, name="Parity Patient", phone="01099990000")
    async_db_session.add_all([user, patient])
    await async_db_session.flush()

    tr = models.Treatment(
        tenant_id=tenant.id,
        patient_id=patient.id,
        procedure="Crown",
        tooth_number=16,
        status="Done",
        cost=Decimal("600.00"),
        discount=Decimal("0.00"),
        date=datetime.now(timezone.utc).replace(tzinfo=None),
        is_deleted=False,
    )
    wi = models.ClinicalWorkItem(
        tenant_id=tenant.id,
        patient_id=patient.id,
        kind="procedure",
        code="PROS_CROWN",
        status="completed",
    )
    async_db_session.add_all([tr, wi])
    await async_db_session.flush()
    charge = models.ClinicalCharge(
        tenant_id=tenant.id,
        patient_id=patient.id,
        work_item_id=wi.id,
        amount=Decimal("600.00"),
        status="invoiced",
    )
    async_db_session.add(
        models.FeatureFlag(key=FEATURE_FLAG_INSTALLMENTS, description="test", is_global_enabled=False, rollout_percentage=0)
    )
    async_db_session.add(
        models.TenantFeature(tenant_id=tenant.id, feature_key=FEATURE_FLAG_INSTALLMENTS, is_enabled=True)
    )
    async_db_session.add(charge)
    await async_db_session.commit()

    parity = FinanceParityService(async_db_session)
    before = await parity.compute_patient_parity(tenant.id, patient.id)
    assert before.charge_delta == Decimal("0.00")
    assert before.balance_delta == Decimal("0.00")
    assert before.is_parity_match is True

    plan = await create_installment_plan(
        async_db_session,
        user,
        InstallmentPlanCreate(
            patient_id=patient.id,
            title="Crown Split",
            total_amount=Decimal("600.00"),
            down_payment=Decimal("0.00"),
            num_installments=2,
            first_due_date=date.today() + timedelta(days=10),
        ),
    )
    await collect_installment_payment(
        async_db_session,
        user,
        plan["id"],
        InstallmentCollectRequest(
            amount=Decimal("300.00"),
            allocations=[AllocationSpec(installment_item_id=plan["items"][0]["id"], amount=Decimal("300.00"))],
        ),
    )

    after = await parity.compute_patient_parity(tenant.id, patient.id)
    assert after.charge_delta == Decimal("0.00")
    assert after.balance_delta == Decimal("0.00")
    assert after.is_parity_match is True
    assert after.legacy_charges == Decimal("600.00")
    assert after.shadow_charges == Decimal("600.00")
    assert after.payments_total == Decimal("300.00")


def test_postgres_installments_rls_and_nobyassrls_cascade_delete(monkeypatch):
    admin_url = os.getenv("TEST_DATABASE_URL")
    if not admin_url or not admin_url.startswith("postgresql"):
        pytest.skip("TEST_DATABASE_URL PostgreSQL not configured")

    suffix = uuid.uuid4().hex[:8]
    db_name = f"dentix_inst_{suffix}"
    app_role = f"inst_app_{suffix}"
    base_url, _ = admin_url.rsplit("/", 1)
    target_url = f"{base_url}/{db_name}"

    root_engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    with root_engine.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{db_name}"'))
        conn.execute(text(f'CREATE ROLE "{app_role}" LOGIN PASSWORD \'testpass\' NOSUPERUSER NOBYPASSRLS NOINHERIT'))

    backend_dir = Path(__file__).resolve().parents[1]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    cfg.set_main_option("sqlalchemy.url", target_url)

    monkeypatch.setenv("DATABASE_URL", target_url)
    try:
        assert preflight.run_alembic_upgrade() is True
        assert preflight.run_migration_health_check() is True

        command.downgrade(cfg, "d8e9f0a1b2c3")
        command.upgrade(cfg, "20261222b002")
        assert preflight.run_migration_health_check() is True

        su_engine = create_engine(target_url, isolation_level="AUTOCOMMIT")
        with su_engine.connect() as conn:
            for tbl in ("installment_plans", "installment_items", "installment_payment_allocations"):
                assert conn.execute(
                    text(f"SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE relname = '{tbl}'")
                ).one() == (True, True)
                conn.execute(text(f'GRANT SELECT, INSERT, UPDATE, DELETE ON {tbl} TO "{app_role}"'))
                conn.execute(text(f'GRANT USAGE, SELECT ON SEQUENCE {tbl}_id_seq TO "{app_role}"'))
            conn.execute(text(f'GRANT SELECT, INSERT, UPDATE, DELETE ON payments TO "{app_role}"'))
            conn.execute(text(f'GRANT USAGE, SELECT ON SEQUENCE payments_id_seq TO "{app_role}"'))

            conn.execute(
                text(
                    "INSERT INTO tenants (id, name, subscription_status, payment_failed_count, plan, is_active, created_at, total_revenue, backup_frequency, is_deleted) "
                    "VALUES (1, 'Clinic A', 'active', 0, 'professional', true, NOW(), 0.00, 'off', false), "
                    "       (2, 'Clinic B', 'active', 0, 'professional', true, NOW(), 0.00, 'off', false)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO patients (id, name, phone, tenant_id, created_at, is_deleted) "
                    "VALUES (1, 'P1', '01000000001', 1, NOW(), false), "
                    "       (2, 'P2', '01000000002', 2, NOW(), false)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO payments (id, tenant_id, patient_id, amount, date, notes) "
                    "VALUES (501, 1, 1, 500.00, NOW(), 'inst')"
                )
            )
        su_engine.dispose()

        app_url = make_url(target_url).set(username=app_role, password="testpass").render_as_string(hide_password=False)
        app_engine = create_engine(app_url)
        with app_engine.begin() as conn:
            assert conn.execute(text("SELECT current_user")).scalar_one() == app_role
            conn.execute(text("SELECT set_config('rls.tenant_id', '1', true)"))
            plan_id = conn.execute(
                text(
                    "INSERT INTO installment_plans (tenant_id, patient_id, title, total_amount, down_payment, status) "
                    "VALUES (1, 1, 'Plan A', 500.00, 0.00, 'active') RETURNING id"
                )
            ).scalar_one()
            item_id = conn.execute(
                text(
                    "INSERT INTO installment_items (tenant_id, plan_id, sequence_no, due_date, amount, is_down_payment) "
                    "VALUES (1, :pid, 1, CURRENT_DATE, 500.00, false) RETURNING id"
                ),
                {"pid": plan_id},
            ).scalar_one()
            conn.execute(
                text(
                    "INSERT INTO installment_payment_allocations (tenant_id, payment_id, installment_item_id, amount) "
                    "VALUES (1, 501, :iid, 500.00)"
                ),
                {"iid": item_id},
            )

        # Tenant 2 sees 0 rows.
        with app_engine.begin() as conn:
            conn.execute(text("SELECT set_config('rls.tenant_id', '2', true)"))
            assert conn.execute(text("SELECT count(*) FROM installment_plans")).scalar_one() == 0
            assert conn.execute(text("SELECT count(*) FROM installment_payment_allocations")).scalar_one() == 0

        # Hard-deleting payment under NOBYPASSRLS cascades allocations cleanly.
        with app_engine.begin() as conn:
            conn.execute(text("SELECT set_config('rls.tenant_id', '1', true)"))
            conn.execute(text("DELETE FROM payments WHERE id = 501"))
            assert conn.execute(text("SELECT count(*) FROM installment_payment_allocations")).scalar_one() == 0
        app_engine.dispose()
    finally:
        with root_engine.connect() as conn:
            conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    f"WHERE datname = '{db_name}' AND pid <> pg_backend_pid()"
                )
            )
            conn.execute(text(f'DROP DATABASE IF EXISTS "{db_name}"'))
            conn.execute(text(f'DROP ROLE IF EXISTS "{app_role}"'))
        root_engine.dispose()
