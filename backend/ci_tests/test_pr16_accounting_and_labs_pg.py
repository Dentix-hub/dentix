"""PR-16 PG 15 integration tests: patient positions, cash/accrual separation, lab credits, and treatment contribution (T-048..T-051)."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from decimal import Decimal
import uuid

import psycopg2
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend import models, schemas
from backend.models import inventory as inv_models
from backend.services.finance_summary_service import FinanceSummaryService
from backend.services.lab_service import (
    LabCancellationSettlementRequiredError,
    LabService,
)
from backend.services.treatment_service import (
    LinkedLabDecisionRequiredError,
    TreatmentService,
)
from scripts.ops.synthetic_pg_harness import DisposablePostgresCluster


class _OwnerAsyncSession(AsyncSession):
    @asynccontextmanager
    async def bypass_rls(self):
        yield self


def _async_url(sync_url: str) -> str:
    return sync_url.replace("postgresql://", "postgresql+asyncpg://", 1)


def _seed_base(url: str, tenant_id: int = 96001) -> None:
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with psycopg2.connect(url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO tenants (
                    id, name, subscription_status, plan, is_active,
                    created_at, total_revenue, backup_frequency, timezone,
                    payment_failed_count, is_deleted, google_connection_status,
                    google_connection_generation, restore_epoch
                )
                VALUES (%s, 'PR-16 Clinic', 'active', 'trial', TRUE, NOW(), 0, 'off', 'Africa/Cairo', 0, FALSE, 'disconnected', 0, 0)
                """,
                (tenant_id,),
            )
            cur.execute(
                """
                INSERT INTO users (
                    id, tenant_id, username, email, hashed_password, full_name, role,
                    failed_login_attempts, is_2fa_enabled,
                    patient_visibility_mode, can_view_other_doctors_history,
                    is_active, is_deleted, commission_percent, fixed_salary, per_appointment_fee
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s,
                    0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 0, 0, 0
                )
                """,
                (
                    96010, tenant_id, "dr_pr16", f"dr-{tenant_id}@example.test",
                    "hashed", "Dr PR16", "admin",
                ),
            )
            for pid, name, cfn in [
                (96101, "Patient Pos1000", 101),
                (96102, "Patient Credit400", 102),
                (96103, "Patient Pos600", 103),
            ]:
                cur.execute(
                    """
                    INSERT INTO patients (
                        id, tenant_id, name, phone, clinic_file_number, assigned_doctor_id,
                        is_deleted, version, created_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, FALSE, 1, %s)
                    """,
                    (pid, tenant_id, name, f"+201000{pid}", cfn, 96010, now),
                )
            cur.execute(
                """
                INSERT INTO laboratories (id, tenant_id, name, is_active, created_at)
                VALUES (96201, %s, 'PR16 Lab', TRUE, %s), (96202, %s, 'T050 Lab', TRUE, %s)
                """,
                (tenant_id, now, tenant_id, now),
            )
            # Ensure sequences don't collide on ORM inserts.
            cur.execute("SELECT setval(pg_get_serial_sequence('treatments', 'id'), 97000, true)")
            cur.execute("SELECT setval(pg_get_serial_sequence('lab_orders', 'id'), 97000, true)")
            cur.execute("SELECT setval(pg_get_serial_sequence('lab_payments', 'id'), 97000, true)")
            cur.execute("SELECT setval(pg_get_serial_sequence('payments', 'id'), 97000, true)")
            cur.execute("SELECT setval(pg_get_serial_sequence('patient_account_adjustments', 'id'), 97000, true)")
            cur.execute("SELECT setval(pg_get_serial_sequence('materials', 'id'), 97000, true)")
            cur.execute("SELECT setval(pg_get_serial_sequence('treatment_material_usages', 'id'), 97000, true)")
        conn.commit()


def test_pr16_positions_transfers_labs_and_contribution_pg(monkeypatch) -> None:
    monkeypatch.setenv("SUBSCRIPTION_ENFORCEMENT_MODE", "off")
    with DisposablePostgresCluster(preferred_major=15) as cluster:
        cluster.run_migrations()
        tenant_id = 96001
        _seed_base(cluster.owner_url, tenant_id=tenant_id)

        async def _run() -> None:
            engine = create_async_engine(_async_url(cluster.owner_url), connect_args={"ssl": False})
            maker = async_sessionmaker(engine, class_=_OwnerAsyncSession, expire_on_commit=False)
            try:
                async with maker() as db:
                    # 23:30 UTC is already the following business day in Cairo.
                    now = datetime(2026, 3, 5, 23, 30)
                    today_str = "2026-03-06"
                    user = await db.get(models.User, 96010)

                    # ---- T-048: patient positions 1000, -400, 600 ----
                    t1 = models.Treatment(
                        patient_id=96101, doctor_id=96010, procedure="Crown",
                        cost=Decimal("1000.00"), discount=Decimal("0.00"),
                        date=now, tenant_id=tenant_id, is_deleted=False,
                    )
                    t2 = models.Treatment(
                        patient_id=96102, doctor_id=96010, procedure="Consult",
                        cost=Decimal("200.00"), discount=Decimal("0.00"),
                        date=now, tenant_id=tenant_id, is_deleted=False,
                    )
                    p2 = models.Payment(
                        patient_id=96102, doctor_id=96010, amount=Decimal("600.00"),
                        date=now, tenant_id=tenant_id, payment_method="Cash",
                    )
                    t3 = models.Treatment(
                        patient_id=96103, doctor_id=96010, procedure="Filling",
                        cost=Decimal("600.00"), discount=Decimal("0.00"),
                        date=now, tenant_id=tenant_id, is_deleted=False,
                    )
                    db.add_all([t1, t2, p2, t3])
                    await db.commit()

                    fin = FinanceSummaryService(db, tenant_id, now_utc=now.replace(tzinfo=timezone.utc))
                    pos = await fin.get_patient_position_totals()
                    assert pos["gross_receivables"] == Decimal("1600.00")
                    assert pos["patient_credit_liabilities"] == Decimal("400.00")
                    assert pos["net_position"] == Decimal("1200.00")

                    summary = await fin.get_summary(start_date=today_str, end_date=today_str)
                    assert summary["cash_view"]["external_collections_net"] == 600.0
                    assert summary["accrual_view"]["net_production"] == 1800.0
                    assert summary["income"]["gross_receivables"] == 1600.0
                    assert summary["income"]["patient_credit_liabilities"] == 400.0
                    assert summary["income"]["net_patient_position"] == 1200.0

                    # ---- T-049: internal transfer + soft-deleted participant + refund counted once ----
                    gid = str(uuid.uuid4())
                    db.add_all([
                        models.PatientAccountAdjustment(
                            tenant_id=tenant_id, patient_id=96102,
                            adjustment_type="transfer_out", amount=Decimal("150.00"),
                            counterparty_patient_id=96103, transfer_group_id=gid,
                            date=now, created_by_user_id=96010,
                        ),
                        models.PatientAccountAdjustment(
                            tenant_id=tenant_id, patient_id=96103,
                            adjustment_type="transfer_in", amount=Decimal("150.00"),
                            counterparty_patient_id=96102, transfer_group_id=gid,
                            date=now, created_by_user_id=96010,
                        ),
                        models.PatientAccountAdjustment(
                            tenant_id=tenant_id, patient_id=96102,
                            adjustment_type="refund", amount=Decimal("50.00"),
                            date=now, created_by_user_id=96010,
                        ),
                    ])
                    await db.commit()

                    # External cash = 600 payment - 50 refund = 550 (internal transfer excluded).
                    summary_before = await fin.get_summary(start_date=today_str, end_date=today_str)
                    assert summary_before["cash_view"]["external_collections_net"] == 550.0
                    assert summary_before["income"]["total_collected"] == 550.0

                    # Soft-delete transfer recipient 96103; clinic-wide external cash MUST remain 550.
                    p103 = await db.get(models.Patient, 96103)
                    p103.is_deleted = True
                    await db.commit()

                    summary_after_archive = await fin.get_summary(start_date=today_str, end_date=today_str)
                    assert summary_after_archive["cash_view"]["external_collections_net"] == 550.0
                    assert summary_after_archive["income"]["total_collected"] == 550.0

                    # ---- T-050: lab cancellation settlement + supplier credit ----
                    lab_svc = LabService(db, tenant_id)
                    order_paid = await lab_svc.create_lab_order(
                        schemas.LabOrderCreate(
                            patient_id=96101, laboratory_id=96201, work_type="Zirconia",
                            cost=Decimal("500.00"), price_to_patient=Decimal("0.00"),
                            paid_now=Decimal("300.00"),
                        ),
                        doctor_id=96010,
                    )
                    # Second active order so we verify credit offset vs forfeited cost.
                    await lab_svc.create_lab_order(
                        schemas.LabOrderCreate(
                            patient_id=96101, laboratory_id=96201, work_type="Emax",
                            cost=Decimal("800.00"), price_to_patient=Decimal("0.00"),
                            paid_now=Decimal("0.00"),
                        ),
                        doctor_id=96010,
                    )

                    # Cancelling paid order WITHOUT settlement decision MUST fail 409.
                    with pytest.raises(LabCancellationSettlementRequiredError) as exc_settle:
                        await lab_svc.cancel_lab_order(order_paid.id)
                    assert exc_settle.value.status_code == 409

                    # Cancel with supplier_credit -> 300 credit reduces 800 payable to 500 net payable.
                    cancelled = await lab_svc.cancel_lab_order(
                        order_paid.id, settlement_decision="supplier_credit", reason="Lab remake"
                    )
                    assert cancelled.status == "cancelled"
                    assert cancelled.cancellation_settlement_policy == "supplier_credit"
                    assert cancelled.supplier_credit_amount == Decimal("300.00")

                    payable = await lab_svc.get_lab_payable_and_credit(laboratory_id=96201)
                    assert payable["gross_payable"] == Decimal("800.00")
                    assert payable["supplier_credit"] == Decimal("300.00")
                    assert payable["net_payable"] == Decimal("500.00")
                    assert await fin.get_all_time_lab_debt() == Decimal("500.00")

                    # ---- T-051: treatment contribution & linked lab delete decision ----
                    t_contrib = models.Treatment(
                        patient_id=96101, doctor_id=96010, procedure="Crown",
                        cost=Decimal("2000.00"), discount=Decimal("200.00"),
                        date=now, tenant_id=tenant_id, is_deleted=False,
                    )
                    db.add(t_contrib)
                    await db.flush()

                    linked_order = await lab_svc.create_lab_order(
                        schemas.LabOrderCreate(
                            patient_id=96101, laboratory_id=96201, treatment_id=t_contrib.id,
                            work_type="Crown", cost=Decimal("500.00"),
                            price_to_patient=Decimal("0.00"), paid_now=Decimal("0.00"),
                        ),
                        doctor_id=96010,
                        commit=False,
                    )
                    mat = inv_models.Material(
                        tenant_id=tenant_id, name="Resin Cement", type="NON_DIVISIBLE",
                        base_unit="syringe", is_deleted=False,
                    )
                    db.add(mat)
                    await db.flush()
                    db.add(
                        inv_models.TreatmentMaterialUsage(
                            tenant_id=tenant_id, treatment_id=t_contrib.id,
                            material_id=mat.id, quantity_used=1.0,
                            cost_calculated=Decimal("150.00"),
                        )
                    )
                    await db.commit()

                    t_svc = TreatmentService(db, tenant_id, user)
                    contrib = await t_svc.compute_treatment_contribution(t_contrib.id)
                    assert contrib["gross"] == Decimal("2000.00")
                    assert contrib["discount"] == Decimal("200.00")
                    assert contrib["net"] == Decimal("1800.00")
                    assert contrib["lab_cost"] == Decimal("500.00")
                    assert contrib["material_cost"] == Decimal("150.00")
                    assert contrib["contribution"] == Decimal("1150.00")

                    # Deleting treatment with active linked lab order WITHOUT decision MUST fail 409.
                    with pytest.raises(LinkedLabDecisionRequiredError) as exc_del:
                        await t_svc.delete_treatment(t_contrib.id)
                    assert exc_del.value.status_code == 409

                    # Deleting with unlink_lab_order succeeds and preserves the lab order unlinked.
                    await t_svc.delete_treatment(t_contrib.id, linked_lab_decision="unlink_lab_order")
                    await db.refresh(linked_order)
                    assert linked_order.treatment_id is None
                    assert linked_order.status != "cancelled"

                    # T-050 exact amounts, isolated from the offset scenario above.
                    paid = await lab_svc.create_lab_order(
                        schemas.LabOrderCreate(
                            patient_id=96101, laboratory_id=96202, work_type="Crown",
                            cost=Decimal("2000.00"), price_to_patient=Decimal("0.00"),
                            paid_now=Decimal("800.00"),
                        ),
                        doctor_id=96010,
                    )
                    before = await lab_svc.get_lab_payable_and_credit(laboratory_id=96202)
                    assert before["net_payable"] == Decimal("1200.00")
                    with pytest.raises(LabCancellationSettlementRequiredError):
                        await lab_svc.cancel_lab_order(paid.id)
                    assert await lab_svc.get_lab_payable_and_credit(laboratory_id=96202) == before
                    await lab_svc.cancel_lab_order(
                        paid.id, settlement_decision="supplier_credit", reason="Remake"
                    )
                    after = await lab_svc.get_lab_payable_and_credit(laboratory_id=96202)
                    assert after["supplier_credit"] == Decimal("800.00")
                    assert after["total_paid"] == Decimal("800.00")
                    assert after["net_payable"] == Decimal("-800.00")
            finally:
                await engine.dispose()

        asyncio.run(_run())
