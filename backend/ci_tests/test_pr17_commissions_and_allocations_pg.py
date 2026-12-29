"""PR-17 PG 15 integration tests: payment allocations, 6 commission models, Eslam's 3 rules, period locks, and oracle cross-check (T-052..T-057)."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import date, datetime
from decimal import Decimal

import psycopg2
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend import models
from backend.models import inventory as inv_models
from backend.services.commission_service import CommissionService
from backend.testing.oracle.event_oracle import IndependentEventOracle
from scripts.ops.synthetic_pg_harness import DisposablePostgresCluster


class _OwnerAsyncSession(AsyncSession):
    @asynccontextmanager
    async def bypass_rls(self):
        yield self


def _async_url(sync_url: str) -> str:
    return sync_url.replace("postgresql://", "postgresql+asyncpg://", 1)


def _seed(url: str, tenant_id: int = 97001) -> None:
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
                VALUES (%s, 'PR-17 Clinic', 'active', 'trial', TRUE, NOW(), 0, 'off', 'Africa/Cairo', 0, FALSE, 'disconnected', 0, 0)
                """,
                (tenant_id,),
            )
            for uid, uname in [
                (97011, "doc_m1"),
                (97012, "doc_m2"),
                (97013, "doc_m3"),
                (97014, "doc_m4"),
                (97015, "doc_m5"),
                (97016, "doc_m6"),
                (97017, "doc_penny"),
                (97018, "doc_rate"),
                (97019, "doc_depart_no_pol"),
                (97020, "doc_depart_pol"),
                (97021, "doc_unearned"),
            ]:
                cur.execute(
                    """
                    INSERT INTO users (
                        id, tenant_id, username, email, hashed_password, full_name, role,
                        failed_login_attempts, is_2fa_enabled,
                        patient_visibility_mode, can_view_other_doctors_history,
                        is_active, is_deleted, commission_percent, fixed_salary, per_appointment_fee
                    ) VALUES (
                        %s, %s, %s, %s, 'hash', %s, 'doctor',
                        0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 0, 0, 0
                    )
                    """,
                    (uid, tenant_id, uname, f"{uname}@example.invalid", f"Dr {uname}"),
                )
            cur.execute(
                """
                INSERT INTO patients (
                    id, tenant_id, name, phone, clinic_file_number, assigned_doctor_id,
                    is_deleted, version, created_at
                ) VALUES (97101, %s, 'PR17 Patient', '+20100097101', 1, 97011, FALSE, 1, NOW())
                """,
                (tenant_id,),
            )
            cur.execute(
                "INSERT INTO laboratories (id, tenant_id, name, is_active, created_at) VALUES (97201, %s, 'PR17 Lab', TRUE, NOW())",
                (tenant_id,),
            )
            cur.execute(
                """
                INSERT INTO materials (id, tenant_id, name, type, base_unit, alert_threshold, standard_price, max_uses, packaging_ratio, is_deleted)
                VALUES (97301, %s, 'PR17 Cement', 'NON_DIVISIBLE', 'unit', 1, 500.00, 1, 1.0, FALSE)
                """,
                (tenant_id,),
            )
            for tbl in (
                "treatments", "payments", "lab_orders", "treatment_material_usages",
                "payment_allocations", "doctor_compensation_policies",
                "commission_period_locks", "doctor_commission_postings",
            ):
                cur.execute(f"SELECT setval(pg_get_serial_sequence('{tbl}', 'id'), 98000, true)")
        conn.commit()


async def _make_costed_treatment(
    db: AsyncSession,
    *,
    tenant_id: int,
    doctor_id: int,
    patient_id: int = 97101,
    gross: str = "10000.00",
    discount: str = "1000.00",
    lab_cost: str = "1500.00",
    material_cost: str = "500.00",
    tx_date: datetime = datetime(2026, 3, 5, 10, 0),
) -> models.Treatment:
    t = models.Treatment(
        tenant_id=tenant_id,
        patient_id=patient_id,
        doctor_id=doctor_id,
        procedure="Crown",
        cost=Decimal(gross),
        discount=Decimal(discount),
        date=tx_date,
        is_deleted=False,
    )
    db.add(t)
    await db.flush()
    if Decimal(lab_cost) > 0:
        db.add(
            models.LabOrder(
                tenant_id=tenant_id,
                patient_id=patient_id,
                laboratory_id=97201,
                treatment_id=t.id,
                work_type="Crown",
                cost=Decimal(lab_cost),
                price_to_patient=Decimal("0.00"),
                status="completed",
            )
        )
    if Decimal(material_cost) > 0:
        db.add(
            inv_models.TreatmentMaterialUsage(
                tenant_id=tenant_id,
                treatment_id=t.id,
                material_id=97301,
                quantity_used=1.0,
                cost_calculated=Decimal(material_cost),
            )
        )
    await db.flush()
    return t


def test_pr17_all_models_eslam_rules_and_oracle_pg15() -> None:
    with DisposablePostgresCluster(preferred_major=15) as cluster:
        cluster.run_migrations()
        tenant_id = 97001
        _seed(cluster.owner_url, tenant_id=tenant_id)

        async def _run() -> None:
            engine = create_async_engine(_async_url(cluster.owner_url), connect_args={"ssl": False})
            maker = async_sessionmaker(engine, class_=_OwnerAsyncSession, expire_on_commit=False)
            oracle = IndependentEventOracle()
            try:
                async with maker() as db:
                    svc = CommissionService(db, tenant_id)

                    # ---- T-052 / T-053: Eslam's worked example across models 1..5 (2700, 2250, 2700, 2250, 2100) ----
                    expected_totals = {
                        "net_production": (97011, Decimal("2700.00")),
                        "net_less_lab": (97012, Decimal("2250.00")),
                        "earned_allocations": (97013, Decimal("2700.00")),
                        "earned_less_lab": (97014, Decimal("2250.00")),
                        "earned_less_lab_and_materials": (97015, Decimal("2100.00")),
                    }
                    alloc_events = [
                        {"date": date(2026, 3, 10), "amount": "6000.00", "rate": "0.30", "policy_ref": "pol-v1"},
                        {"date": date(2026, 3, 20), "amount": "3000.00", "rate": "0.30", "policy_ref": "pol-v1"},
                    ]
                    for model_name, (doc_id, expected) in expected_totals.items():
                        ora_res = oracle.compute_model_entitlement(
                            model=model_name,
                            gross="10000.00",
                            discount="1000.00",
                            lab_cost="1500.00",
                            material_cost="500.00",
                            rate="0.30",
                            allocation_events=alloc_events,
                        )
                        assert ora_res["total"] == expected

                        await svc.create_policy(
                            doctor_id=doc_id,
                            model=model_name,
                            rate=Decimal("0.3000"),
                            effective_from=date(2026, 1, 1),
                            policy_ref="pol-v1",
                        )
                        t = await _make_costed_treatment(db, tenant_id=tenant_id, doctor_id=doc_id)
                        await db.commit()

                        if model_name in ("net_production", "net_less_lab"):
                            await svc.post_completion_commission(t.id, date(2026, 3, 5))
                        else:
                            p1 = models.Payment(
                                tenant_id=tenant_id, patient_id=97101, doctor_id=doc_id,
                                amount=Decimal("6000.00"), date=datetime(2026, 3, 10, 12, 0),
                                payment_method="cash",
                            )
                            p2 = models.Payment(
                                tenant_id=tenant_id, patient_id=97101, doctor_id=doc_id,
                                amount=Decimal("3000.00"), date=datetime(2026, 3, 20, 12, 0),
                                payment_method="cash",
                            )
                            db.add_all([p1, p2])
                            await db.commit()
                            # Explicit split ensures each doctor's test payment maps to its own treatment.
                            await svc.allocate_payment(
                                p1.id, allocation_date=date(2026, 3, 10),
                                explicit_splits=[(t.id, Decimal("6000.00"))],
                            )
                            await svc.allocate_payment(
                                p2.id, allocation_date=date(2026, 3, 20),
                                explicit_splits=[(t.id, Decimal("3000.00"))],
                            )

                        postings = await svc.list_postings(doctor_id=doc_id, status="posted")
                        observed_total = sum((p.delta_amount for p in postings), Decimal("0.00"))
                        assert observed_total == expected, f"{model_name}: {observed_total} != {expected}"

                    # ---- Model 6: fixed_salary prorated ----
                    ora_fixed = oracle.compute_model_entitlement(
                        model="fixed_salary", gross=0, discount=0, lab_cost=0, material_cost=0, rate=0,
                        allocation_events=[], active_days=15, calendar_days=30, monthly_base="9000.00",
                    )
                    await svc.create_policy(
                        doctor_id=97016, model="fixed_salary", monthly_base=Decimal("9000.00"),
                        effective_from=date(2026, 1, 1), policy_ref="fixed-v1",
                    )
                    fixed_post = await svc.post_fixed_salary_entitlement(
                        97016, "2026-03", active_days=15, calendar_days=30,
                    )
                    assert fixed_post.delta_amount == ora_fixed["total"] == Decimal("4500.00")

                    # ---- T-054: Cumulative rounding (3 x 0.01 @ 30% -> 0.01 total) ----
                    await svc.create_policy(
                        doctor_id=97017, model="earned_allocations", rate=Decimal("0.3000"),
                        effective_from=date(2026, 1, 1), policy_ref="penny-v1",
                    )
                    t_penny = await _make_costed_treatment(
                        db, tenant_id=tenant_id, doctor_id=97017,
                        tx_date=datetime(2026, 3, 1, 8, 0),  # Before the first explicit allocation.
                        gross="10.00", discount="0.00", lab_cost="0.00", material_cost="0.00",
                    )
                    await db.commit()
                    for idx in range(3):
                        pp = models.Payment(
                            tenant_id=tenant_id, patient_id=97101, doctor_id=97017,
                            amount=Decimal("0.01"), date=datetime(2026, 3, 1 + idx, 9, 0),
                            payment_method="cash",
                        )
                        db.add(pp)
                        await db.commit()
                        await svc.allocate_payment(
                            pp.id, allocation_date=date(2026, 3, 1 + idx),
                            explicit_splits=[(t_penny.id, Decimal("0.01"))],
                        )
                    penny_posts = await svc.list_postings(doctor_id=97017, status="posted")
                    assert sum((p.delta_amount for p in penny_posts), Decimal("0.00")) == Decimal("0.01")

                    # ---- T-055: Unearned refund yields 0.00 clawback ----
                    await svc.create_policy(
                        doctor_id=97021, model="earned_less_lab", rate=Decimal("0.3000"),
                        effective_from=date(2026, 1, 1), policy_ref="unearned-v1",
                    )
                    t_un = await _make_costed_treatment(
                        db, tenant_id=tenant_id, doctor_id=97021,
                        gross="5000.00", discount="0.00", lab_cost="1500.00", material_cost="0.00",
                    )
                    p_un = models.Payment(
                        tenant_id=tenant_id, patient_id=97101, doctor_id=97021,
                        amount=Decimal("1000.00"), date=datetime(2026, 3, 5, 11, 0),
                        payment_method="cash",
                    )
                    db.add(p_un)
                    await db.commit()
                    await svc.allocate_payment(
                        p_un.id, allocation_date=date(2026, 3, 5),
                        explicit_splits=[(t_un.id, Decimal("1000.00"))],
                    )
                    clawback = await svc.post_refund_or_reversal(
                        treatment_id=t_un.id,
                        reversal_amount=Decimal("500.00"),
                        event_date=date(2026, 3, 8),
                    )
                    assert clawback is not None and clawback.delta_amount == Decimal("0.00")

                    # ---- T-056: Rate change preserves original slice rate/policy_ref + closed period immutability ----
                    await svc.create_policy(
                        doctor_id=97018, model="earned_allocations", rate=Decimal("0.2000"),
                        effective_from=date(2026, 1, 1), effective_to=date(2026, 3, 31),
                        policy_ref="rate-20-q1",
                    )
                    await svc.create_policy(
                        doctor_id=97018, model="earned_allocations", rate=Decimal("0.4000"),
                        effective_from=date(2026, 4, 1), policy_ref="rate-40-q2",
                    )
                    t_rate = await _make_costed_treatment(
                        db, tenant_id=tenant_id, doctor_id=97018,
                        gross="2000.00", discount="0.00", lab_cost="0.00", material_cost="0.00",
                    )
                    pr1 = models.Payment(
                        tenant_id=tenant_id, patient_id=97101, doctor_id=97018,
                        amount=Decimal("1000.00"), date=datetime(2026, 3, 15, 10, 0),
                        payment_method="cash",
                    )
                    pr2 = models.Payment(
                        tenant_id=tenant_id, patient_id=97101, doctor_id=97018,
                        amount=Decimal("1000.00"), date=datetime(2026, 4, 15, 10, 0),
                        payment_method="cash",
                    )
                    db.add_all([pr1, pr2])
                    await db.commit()
                    alloc_q1 = (
                        await svc.allocate_payment(
                            pr1.id, allocation_date=date(2026, 3, 15),
                            explicit_splits=[(t_rate.id, Decimal("1000.00"))],
                        )
                    )[0]
                    await svc.allocate_payment(
                        pr2.id, allocation_date=date(2026, 4, 15),
                        explicit_splits=[(t_rate.id, Decimal("1000.00"))],
                    )
                    # Close March 2026; reverse Q1 slice in March -> must keep 0.20 / rate-20-q1 and post to 2026-04!
                    await svc.close_period("2026-03", notes="Q1 close")
                    rev_post = await svc.post_refund_or_reversal(
                        treatment_id=t_rate.id,
                        reversal_amount=Decimal("1000.00"),
                        event_date=date(2026, 3, 25),
                        original_allocation_id=alloc_q1.id,
                    )
                    assert rev_post is not None
                    assert rev_post.posting_period == "2026-04"
                    assert rev_post.rate_snapshot == Decimal("0.2000")
                    assert rev_post.policy_ref == "rate-20-q1"
                    assert rev_post.delta_amount == Decimal("-200.00")

                    # ---- T-057: Post-departure without policy -> held_for_review; with policy -> posted ----
                    await svc.create_policy(
                        doctor_id=97019, model="earned_allocations", rate=Decimal("0.3000"),
                        effective_from=date(2026, 1, 1), policy_ref="dep-base",
                        doctor_departed_on=date(2026, 3, 10),
                        post_departure_policy_ref=None,
                    )
                    t_d1 = await _make_costed_treatment(
                        db, tenant_id=tenant_id, doctor_id=97019,
                        gross="1000.00", discount="0.00", lab_cost="0.00", material_cost="0.00",
                    )
                    pd1 = models.Payment(
                        tenant_id=tenant_id, patient_id=97101, doctor_id=97019,
                        amount=Decimal("1000.00"), date=datetime(2026, 3, 15, 10, 0),
                        payment_method="cash",
                    )
                    db.add(pd1)
                    await db.commit()
                    await svc.allocate_payment(
                        pd1.id, allocation_date=date(2026, 3, 15),
                        explicit_splits=[(t_d1.id, Decimal("1000.00"))],
                    )
                    held_rows = await svc.list_postings(doctor_id=97019, status="held_for_review")
                    assert len(held_rows) == 1
                    assert held_rows[0].hold_reason == "missing_post_departure_settlement_policy"
                    assert held_rows[0].delta_amount == Decimal("0.00")

                    await svc.create_policy(
                        doctor_id=97020, model="earned_allocations", rate=Decimal("0.3000"),
                        effective_from=date(2026, 1, 1), policy_ref="dep-base-2",
                        doctor_departed_on=date(2026, 3, 10),
                        post_departure_policy_ref="settlement-2026-exit",
                    )
                    t_d2 = await _make_costed_treatment(
                        db, tenant_id=tenant_id, doctor_id=97020,
                        gross="1000.00", discount="0.00", lab_cost="0.00", material_cost="0.00",
                    )
                    pd2 = models.Payment(
                        tenant_id=tenant_id, patient_id=97101, doctor_id=97020,
                        amount=Decimal("1000.00"), date=datetime(2026, 3, 15, 10, 0),
                        payment_method="cash",
                    )
                    db.add(pd2)
                    await db.commit()
                    await svc.allocate_payment(
                        pd2.id, allocation_date=date(2026, 3, 15),
                        explicit_splits=[(t_d2.id, Decimal("1000.00"))],
                    )
                    posted_dep = await svc.list_postings(doctor_id=97020, status="posted")
                    assert len(posted_dep) == 1
                    assert posted_dep[0].policy_ref == "settlement-2026-exit"
                    assert posted_dep[0].delta_amount == Decimal("300.00")
            finally:
                await engine.dispose()

        asyncio.run(_run())
