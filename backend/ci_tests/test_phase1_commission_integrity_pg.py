"""Phase 1 opening slice (R-010/R-011) PG15 regression tests: commission integrity.

Runs against real disposable PostgreSQL 15 with restricted NOBYPASSRLS / BYPASSRLS
roles, real FastAPI app / auth / CSRF / v2 financial contract, and ZERO mocks of
success paths. All monetary expectations are hand-worked exact Decimals.
"""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import uuid

import httpx
import pytest

from backend.ci_tests.test_phase0_red_regressions_pg import (
    _login_client,
    _restricted_read,
    _run_async,
    _seed_clinic,
    _seed_patient,
    _seed_payment,
    _seed_treatment,
    _system_exec,
    _v2_headers,
    _verify_pg15_and_roles,
)


async def _post_dated_treatment(client, *, json):
    """TreatmentCreate dates come from the server. March scenarios start March 1."""
    from backend.testing.simulation.t072_real_annual_harness import _ScopedTestClock

    payload = dict(json)
    instant = datetime.fromisoformat(payload.pop("date", "2026-03-01T10:00:00")).replace(tzinfo=timezone.utc)
    with _ScopedTestClock(instant).activate():
        response = await client.post("/api/v1/treatments", json=payload)
    if response.is_success:
        assert response.json()["data"]["date"].startswith(instant.date().isoformat())
    return response


@pytest.fixture(scope="module")
def pg15_env():
    return _verify_pg15_and_roles()


def _seed_extra_doctor(system_url: str, tenant_id: int, tag: str) -> int:
    from backend.ci_tests.test_phase0_red_regressions_pg import _get_password_hash

    uname = f"doc2_{tag}_{uuid.uuid4().hex[:8]}"
    rows = _system_exec(
        system_url,
        """
        INSERT INTO users (
            tenant_id, username, email, hashed_password, full_name, role,
            failed_login_attempts, is_2fa_enabled,
            patient_visibility_mode, can_view_other_doctors_history,
            is_active, is_deleted, commission_percent, fixed_salary, per_appointment_fee
        ) VALUES (%s, %s, %s, %s, %s, 'doctor', 0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 30, 0, 0)
        RETURNING id
        """,
        (tenant_id, uname, f"{uname}@test.invalid", _get_password_hash(), f"Dr {tag}"),
        fetch=True,
    )
    return int(rows[0][0])


def _seed_treatment_with_status(
    system_url: str,
    *,
    tenant_id: int,
    patient_id: int,
    doctor_id: int | None,
    procedure: str = "Crown",
    cost: Decimal = Decimal("9000.00"),
    discount: Decimal = Decimal("0.00"),
    status: str = "Done",
    is_deleted: bool = False,
    dt: datetime | None = None,
) -> int:
    when = dt or datetime.now(timezone.utc).replace(tzinfo=None)
    rows = _system_exec(
        system_url,
        """
        INSERT INTO treatments (
            tenant_id, patient_id, doctor_id, procedure, cost, discount, date, status, is_deleted
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING id
        """,
        (tenant_id, patient_id, doctor_id, procedure, cost, discount, when, status, is_deleted),
        fetch=True,
    )
    return int(rows[0][0])


def _seed_lab_order(
    system_url: str,
    *,
    tenant_id: int,
    patient_id: int,
    treatment_id: int,
    cost: Decimal,
) -> int:
    lab_id = int(
        _system_exec(
            system_url,
            "INSERT INTO laboratories (tenant_id, name, is_active, created_at) VALUES (%s, 'P1 Lab', TRUE, NOW()) RETURNING id",
            (tenant_id,),
            fetch=True,
        )[0][0]
    )
    rows = _system_exec(
        system_url,
        """
        INSERT INTO lab_orders (tenant_id, patient_id, laboratory_id, treatment_id, work_type, cost, price_to_patient, status)
        VALUES (%s, %s, %s, %s, 'Crown', %s, 0, 'completed')
        RETURNING id
        """,
        (tenant_id, patient_id, lab_id, treatment_id, cost),
        fetch=True,
    )
    return int(rows[0][0])


def _seed_material_usage(
    system_url: str,
    *,
    tenant_id: int,
    treatment_id: int,
    cost: Decimal,
) -> None:
    mat_id = int(
        _system_exec(
            system_url,
            """
            INSERT INTO materials (tenant_id, name, type, base_unit, alert_threshold, standard_price, max_uses, packaging_ratio, is_deleted)
            VALUES (%s, %s, 'NON_DIVISIBLE', 'unit', 1, %s, 1, 1.0, FALSE)
            RETURNING id
            """,
            (tenant_id, f"Mat_{uuid.uuid4().hex[:6]}", cost),
            fetch=True,
        )[0][0]
    )
    _system_exec(
        system_url,
        """
        INSERT INTO treatment_material_usages (tenant_id, treatment_id, material_id, quantity_used, cost_calculated)
        VALUES (%s, %s, %s, 1.0, %s)
        """,
        (tenant_id, treatment_id, mat_id, cost),
    )


def _sum_active_allocs(app_url: str, tenant_id: int, treatment_id: int) -> Decimal:
    val = _restricted_read(
        app_url,
        tenant_id,
        """
        SELECT COALESCE(SUM(amount), 0)
        FROM payment_allocations
        WHERE tenant_id = %s AND treatment_id = %s AND is_reversed = FALSE
        """,
        (tenant_id, treatment_id),
    )[0][0]
    return Decimal(str(val))


def _sum_postings(app_url: str, tenant_id: int, treatment_id: int, *, status: str = "posted") -> Decimal:
    val = _restricted_read(
        app_url,
        tenant_id,
        """
        SELECT COALESCE(SUM(delta_amount), 0)
        FROM doctor_commission_postings
        WHERE tenant_id = %s AND treatment_id = %s AND status = %s
        """,
        (tenant_id, treatment_id, status),
    )[0][0]
    return Decimal(str(val))


# ---------------------------------------------------------------------------
# 1. HTTP end-to-end auto-allocation (11000 over 9000 net -> 9000/2000/2700),
#    idempotent replay, and unauthorized RBAC denial
# ---------------------------------------------------------------------------
def test_p1_http_auto_overpayment_replay_and_rbac(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="p1_http", with_reception=True)
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    pat_id = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="HTTP Auto Overpay", clinic_file_number=2001)

    async def _run():
        from backend.database import AsyncSessionLocal, RlsContext
        from backend.services.finance_summary_service import FinanceSummaryService

        client, csrf = await _login_client(clinic["admin_username"])
        try:
            pol = await client.post(
                "/api/v1/accounting/doctor-policies",
                json={
                    "doctor_id": doc_id,
                    "model": "earned_allocations",
                    "rate": "0.30",
                    "effective_from": "2026-01-01",
                    "policy_ref": "p1-http-v1",
                },
            )
            assert pol.status_code == 200, pol.text

            # Net = 10000 - 1000 = 9000. At 30%, max commission = 9000 * 0.30 = 2700.00.
            tx = await _post_dated_treatment(client, json={
                    "patient_id": pat_id,
                    "doctor_id": doc_id,
                    "procedure": "Implant",
                    "cost": 10000,
                    "discount": 1000,
                    "date": "2026-06-01T10:00:00",
                },
            )
            assert tx.status_code in (200, 201), tx.text
            tx_id = int(tx.json()["data"]["id"])

            idem_key = f"p1-replay-{uuid.uuid4().hex[:12]}"
            headers = _v2_headers(idem_key, csrf_token=csrf)
            body = {
                "patient_id": pat_id,
                "expected_clinic_file_number": 2001,
                "amount": 11000,
                "date": "2026-06-02T10:00:00",
            }
            p1 = await client.post("/api/v1/payments", headers=headers, json=body)
            assert p1.status_code in (200, 201), p1.text
            pay_id = int(p1.json()["data"]["id"])

            # Replay with exact same idempotency key -> zero duplicate allocations/postings.
            p2 = await client.post("/api/v1/payments", headers=headers, json=body)
            assert p2.status_code in (200, 201), p2.text
            assert int(p2.json()["data"]["id"]) == pay_id

            async with AsyncSessionLocal(context=RlsContext(tenant_id=tid)) as db:
                pos = await FinanceSummaryService(db, tid).get_patient_position_totals(patient_id=pat_id)
                assert pos["patient_credit_liabilities"] == Decimal("2000.00")
        finally:
            await client.aclose()

        # Unauthorized role (receptionist) cannot mutate doctor policies.
        rec_client, _ = await _login_client(clinic["reception_username"])
        try:
            denied = await rec_client.post(
                "/api/v1/accounting/doctor-policies",
                json={
                    "doctor_id": doc_id,
                    "model": "earned_allocations",
                    "rate": "0.90",
                    "effective_from": "2026-01-01",
                    "policy_ref": "bad-policy",
                },
            )
            assert denied.status_code == 403, denied.text
        finally:
            await rec_client.aclose()

        return tx_id, pay_id

    tx_id, pay_id = _run_async(_run())
    allocs = _restricted_read(
        pg15_env["app_url"],
        tid,
        "SELECT payment_id, treatment_id, amount FROM payment_allocations WHERE tenant_id = %s",
        (tid,),
    )
    postings = _restricted_read(
        pg15_env["app_url"],
        tid,
        "SELECT doctor_id, treatment_id, delta_amount FROM doctor_commission_postings WHERE tenant_id = %s",
        (tid,),
    )
    # Hand-worked: 11000 auto against 9000 net -> 9000 allocated, 2000 credit, 2700 commission.
    assert allocs == [(pay_id, tx_id, Decimal("9000.00"))]
    assert postings == [(doc_id, tx_id, Decimal("2700.00"))]


# ---------------------------------------------------------------------------
# 2. Two simultaneous HTTP 6000 payments against 9000 net -> 9000/2700/3000 credit
# ---------------------------------------------------------------------------
def test_p1_concurrent_http_two_6000_payments_cap_at_9000(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="p1_http_conc")
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    pat_id = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="HTTP Conc Patient", clinic_file_number=2002)

    async def _run():
        from backend.database import AsyncSessionLocal, RlsContext
        from backend.services.finance_summary_service import FinanceSummaryService

        setup_client, _ = await _login_client(clinic["admin_username"])
        try:
            pol = await setup_client.post(
                "/api/v1/accounting/doctor-policies",
                json={
                    "doctor_id": doc_id,
                    "model": "earned_allocations",
                    "rate": "0.30",
                    "effective_from": "2026-01-01",
                    "policy_ref": "p1-hconc",
                },
            )
            assert pol.status_code == 200, pol.text
            tx = await _post_dated_treatment(setup_client, json={
                    "patient_id": pat_id,
                    "doctor_id": doc_id,
                    "procedure": "Crown",
                    "lab_choice": "in_clinic",
                    "cost": 10000,
                    "discount": 1000,
                    "date": "2026-06-01T10:00:00",
                },
            )
            assert tx.status_code in (200, 201), tx.text
            tx_id = int(tx.json()["data"]["id"])
        finally:
            await setup_client.aclose()

        c1, csrf1 = await _login_client(clinic["admin_username"])
        c2, csrf2 = await _login_client(clinic["admin_username"])
        barrier = asyncio.Barrier(2)

        async def _submit(client: httpx.AsyncClient, csrf: str, tag: str) -> int:
            try:
                await barrier.wait()
                res = await client.post(
                    "/api/v1/payments",
                    headers=_v2_headers(f"hconc-{tag}-{uuid.uuid4().hex[:8]}", csrf_token=csrf),
                    json={
                        "patient_id": pat_id,
                        "expected_clinic_file_number": 2002,
                        "amount": 6000,
                        "date": "2026-06-02T10:00:00",
                    },
                )
                assert res.status_code in (200, 201), res.text
                return int(res.json()["data"]["id"])
            finally:
                await client.aclose()

        ids = await asyncio.gather(_submit(c1, csrf1, "a"), _submit(c2, csrf2, "b"))
        async with AsyncSessionLocal(context=RlsContext(tenant_id=tid)) as db:
            pos = await FinanceSummaryService(db, tid).get_patient_position_totals(patient_id=pat_id)
            assert pos["patient_credit_liabilities"] == Decimal("3000.00")
        return tx_id, ids

    tx_id, ids = _run_async(_run())
    assert len(set(ids)) == 2
    assert _sum_active_allocs(pg15_env["app_url"], tid, tx_id) == Decimal("9000.00")
    assert _sum_postings(pg15_env["app_url"], tid, tx_id) == Decimal("2700.00")


# ---------------------------------------------------------------------------
# 3. Concurrent explicit splits + reversed-order deadlock freedom
# ---------------------------------------------------------------------------
def test_p1_concurrent_explicit_splits_and_deadlock_freedom(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="p1_exp_conc")
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    pat_id = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Exp Conc", clinic_file_number=2003)
    t1 = _seed_treatment(pg15_env["system_url"], tenant_id=tid, patient_id=pat_id, doctor_id=doc_id, cost=Decimal("9000.00"))
    p1 = _seed_payment(pg15_env["system_url"], tenant_id=tid, patient_id=pat_id, doctor_id=doc_id, amount=Decimal("6000.00"), receipt_number=1)
    p2 = _seed_payment(pg15_env["system_url"], tenant_id=tid, patient_id=pat_id, doctor_id=doc_id, amount=Decimal("6000.00"), receipt_number=2)

    async def _run():
        from backend.database import AsyncSessionLocal, RlsContext
        from backend.services.commission_service import CommissionService, CommissionServiceError

        async with AsyncSessionLocal(context=RlsContext(tenant_id=tid)) as db:
            await CommissionService(db, tid).create_policy(
                doctor_id=doc_id, model="earned_allocations", rate=Decimal("0.30"), effective_from=date(2026, 1, 1), policy_ref="p1-econc"
            )

        barrier = asyncio.Barrier(2)

        async def _race(pay_id: int) -> str:
            async with AsyncSessionLocal(context=RlsContext(tenant_id=tid)) as s:
                await barrier.wait()
                try:
                    await CommissionService(s, tid).allocate_payment(
                        pay_id, explicit_splits=[(t1, Decimal("6000.00"))]
                    )
                    return "ok"
                except CommissionServiceError as exc:
                    await s.rollback()
                    return f"err:{exc.status_code}"

        results = await asyncio.gather(_race(p1), _race(p2))
        assert sorted(results) == ["err:422", "ok"], results

        # Reversed-order explicit splits on two separate treatments must never deadlock.
        pat2 = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Deadlock Check", clinic_file_number=2004)
        ta = _seed_treatment(pg15_env["system_url"], tenant_id=tid, patient_id=pat2, doctor_id=doc_id, cost=Decimal("5000.00"))
        tb = _seed_treatment(pg15_env["system_url"], tenant_id=tid, patient_id=pat2, doctor_id=doc_id, cost=Decimal("5000.00"))
        pa = _seed_payment(pg15_env["system_url"], tenant_id=tid, patient_id=pat2, doctor_id=doc_id, amount=Decimal("2000.00"), receipt_number=3)
        pb = _seed_payment(pg15_env["system_url"], tenant_id=tid, patient_id=pat2, doctor_id=doc_id, amount=Decimal("2000.00"), receipt_number=4)
        barrier2 = asyncio.Barrier(2)

        async def _dl(pay_id: int, splits):
            async with AsyncSessionLocal(context=RlsContext(tenant_id=tid)) as s:
                await barrier2.wait()
                await CommissionService(s, tid).allocate_payment(pay_id, explicit_splits=splits)

        await asyncio.gather(
            _dl(pa, [(tb, Decimal("1000.00")), (ta, Decimal("1000.00"))]),
            _dl(pb, [(ta, Decimal("1000.00")), (tb, Decimal("1000.00"))]),
        )
        return ta, tb

    ta, tb = _run_async(_run())
    assert _sum_active_allocs(pg15_env["app_url"], tid, t1) == Decimal("6000.00")
    assert _sum_postings(pg15_env["app_url"], tid, t1) == Decimal("1800.00")
    assert _sum_active_allocs(pg15_env["app_url"], tid, ta) == Decimal("2000.00")
    assert _sum_active_allocs(pg15_env["app_url"], tid, tb) == Decimal("2000.00")


# ---------------------------------------------------------------------------
# 4. Explicit split validation: duplicates, mixed invalid, wrong patient/tenant,
#    ineligible statuses, deleted, future-dated — all 422 zero rows; auto skips
# ---------------------------------------------------------------------------
def test_p1_explicit_split_validation_and_ineligible_future_exclusion(pg15_env):
    c_a = _seed_clinic(pg15_env["system_url"], tag="p1_val_a")
    c_b = _seed_clinic(pg15_env["system_url"], tag="p1_val_b")
    tid_a, doc_a = c_a["tenant_id"], c_a["doctor_id"]
    tid_b, doc_b = c_b["tenant_id"], c_b["doctor_id"]

    pat_a1 = _seed_patient(pg15_env["system_url"], tenant_id=tid_a, name="Val A1", clinic_file_number=2101)
    pat_a2 = _seed_patient(pg15_env["system_url"], tenant_id=tid_a, name="Val A2", clinic_file_number=2102)
    pat_b1 = _seed_patient(pg15_env["system_url"], tenant_id=tid_b, name="Val B1", clinic_file_number=2201)

    future_dt = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(days=30)
    t_valid = _seed_treatment_with_status(pg15_env["system_url"], tenant_id=tid_a, patient_id=pat_a1, doctor_id=doc_a, cost=Decimal("9000.00"))
    t_wrong_pat = _seed_treatment_with_status(pg15_env["system_url"], tenant_id=tid_a, patient_id=pat_a2, doctor_id=doc_a, cost=Decimal("3000.00"))
    t_other_tenant = _seed_treatment_with_status(pg15_env["system_url"], tenant_id=tid_b, patient_id=pat_b1, doctor_id=doc_b, cost=Decimal("3000.00"))
    t_pending = _seed_treatment_with_status(pg15_env["system_url"], tenant_id=tid_a, patient_id=pat_a1, doctor_id=doc_a, cost=Decimal("3000.00"), status="Pending")
    t_planned = _seed_treatment_with_status(pg15_env["system_url"], tenant_id=tid_a, patient_id=pat_a1, doctor_id=doc_a, cost=Decimal("3000.00"), status="Planned")
    t_cancelled = _seed_treatment_with_status(pg15_env["system_url"], tenant_id=tid_a, patient_id=pat_a1, doctor_id=doc_a, cost=Decimal("3000.00"), status="Cancelled")
    t_deleted = _seed_treatment_with_status(pg15_env["system_url"], tenant_id=tid_a, patient_id=pat_a1, doctor_id=doc_a, cost=Decimal("3000.00"), is_deleted=True)
    t_future = _seed_treatment_with_status(pg15_env["system_url"], tenant_id=tid_a, patient_id=pat_a1, doctor_id=doc_a, cost=Decimal("3000.00"), dt=future_dt)

    pay_a = _seed_payment(pg15_env["system_url"], tenant_id=tid_a, patient_id=pat_a1, doctor_id=doc_a, amount=Decimal("12000.00"), receipt_number=1)

    async def _run():
        from backend.database import AsyncSessionLocal, RlsContext
        from backend.services.commission_service import CommissionService, CommissionServiceError

        async with AsyncSessionLocal(context=RlsContext(tenant_id=tid_a)) as db:
            await CommissionService(db, tid_a).create_policy(
                doctor_id=doc_a, model="earned_allocations", rate=Decimal("0.30"), effective_from=date(2026, 1, 1), policy_ref="p1-val"
            )

        invalid_cases = [
            ("empty", []),
            ("overflow", [(t_valid, Decimal("9001.00"))]),
            ("dup_overflow", [(t_valid, Decimal("5000.00")), (t_valid, Decimal("5000.00"))]),
            ("mixed_valid_invalid", [(t_valid, Decimal("1000.00")), (t_cancelled, Decimal("1000.00"))]),
            ("wrong_patient", [(t_wrong_pat, Decimal("1000.00"))]),
            ("other_tenant", [(t_other_tenant, Decimal("1000.00"))]),
            ("pending", [(t_pending, Decimal("1000.00"))]),
            ("planned", [(t_planned, Decimal("1000.00"))]),
            ("cancelled", [(t_cancelled, Decimal("1000.00"))]),
            ("deleted", [(t_deleted, Decimal("1000.00"))]),
            ("future", [(t_future, Decimal("1000.00"))]),
        ]
        for label, splits in invalid_cases:
            async with AsyncSessionLocal(context=RlsContext(tenant_id=tid_a)) as db:
                with pytest.raises(CommissionServiceError) as exc:
                    await CommissionService(db, tid_a).allocate_payment(pay_a, explicit_splits=splits)
                assert exc.value.status_code == 422, f"{label}: got {exc.value.status_code} {exc.value.detail}"

        cnt = _restricted_read(pg15_env["app_url"], tid_a, "SELECT COUNT(*) FROM payment_allocations WHERE tenant_id = %s", (tid_a,))[0][0]
        assert cnt == 0, f"Invalid explicit splits persisted {cnt} rows!"

        # Valid duplicate IDs aggregate into ONE allocation row (2000 + 3000 = 5000.00).
        async with AsyncSessionLocal(context=RlsContext(tenant_id=tid_a)) as db:
            rows = await CommissionService(db, tid_a).allocate_payment(
                pay_a, explicit_splits=[(t_valid, Decimal("2000.00")), (t_valid, Decimal("3000.00"))]
            )
            assert len(rows) == 1
            assert Decimal(str(rows[0].amount)) == Decimal("5000.00")

        # Auto-allocation on a second payment skips Pending/Planned/Cancelled/Deleted/Future,
        # allocating only remaining 4000.00 on t_valid -> 9000.00 total.
        pay_a2 = _seed_payment(pg15_env["system_url"], tenant_id=tid_a, patient_id=pat_a1, doctor_id=doc_a, amount=Decimal("6000.00"), receipt_number=2)
        async with AsyncSessionLocal(context=RlsContext(tenant_id=tid_a)) as db:
            rows2 = await CommissionService(db, tid_a).allocate_payment(pay_a2)
            assert [(r.treatment_id, Decimal(str(r.amount))) for r in rows2] == [(t_valid, Decimal("4000.00"))]

    _run_async(_run())
    assert _sum_active_allocs(pg15_env["app_url"], tid_a, t_valid) == Decimal("9000.00")
    assert _sum_postings(pg15_env["app_url"], tid_a, t_valid) == Decimal("2700.00")
    for bad_tx in (t_pending, t_planned, t_cancelled, t_deleted, t_future):
        assert _sum_active_allocs(pg15_env["app_url"], tid_a, bad_tx) == Decimal("0.00")


# ---------------------------------------------------------------------------
# 5. Multi-tenant RLS isolation on payment_allocations & doctor_commission_postings
# ---------------------------------------------------------------------------
def test_p1_rls_isolation_allocations_and_postings(pg15_env):
    c_a = _seed_clinic(pg15_env["system_url"], tag="p1_rls_a")
    c_b = _seed_clinic(pg15_env["system_url"], tag="p1_rls_b")
    tid_a, doc_a = c_a["tenant_id"], c_a["doctor_id"]
    tid_b = c_b["tenant_id"]
    pat_a = _seed_patient(pg15_env["system_url"], tenant_id=tid_a, name="RLS A", clinic_file_number=2301)

    async def _run():
        client, csrf = await _login_client(c_a["admin_username"])
        try:
            assert (await client.post("/api/v1/accounting/doctor-policies", json={"doctor_id": doc_a, "model": "earned_allocations", "rate": "0.30", "effective_from": "2026-01-01", "policy_ref": "rls-a"})).status_code == 200
            assert (await _post_dated_treatment(client, json={"patient_id": pat_a, "doctor_id": doc_a, "procedure": "Crown", "lab_choice": "in_clinic", "cost": 5000, "discount": 0, "date": "2026-06-01T10:00:00"})).status_code in (200, 201)
            assert (await client.post("/api/v1/payments", headers=_v2_headers(csrf_token=csrf), json={"patient_id": pat_a, "expected_clinic_file_number": 2301, "amount": 5000, "date": "2026-06-02T10:00:00"})).status_code in (200, 201)
        finally:
            await client.aclose()

    _run_async(_run())
    # Tenant A sees its rows; Tenant B restricted NOBYPASSRLS sees zero rows even without WHERE tenant_id.
    assert len(_restricted_read(pg15_env["app_url"], tid_a, "SELECT id FROM payment_allocations")) == 1
    assert len(_restricted_read(pg15_env["app_url"], tid_a, "SELECT id FROM doctor_commission_postings")) == 1
    assert _restricted_read(pg15_env["app_url"], tid_b, "SELECT id FROM payment_allocations") == []
    assert _restricted_read(pg15_env["app_url"], tid_b, "SELECT id FROM doctor_commission_postings") == []


# ---------------------------------------------------------------------------
# 6. Atomicity & rollback: commit=False rollback + complete_intent failure rollback
# ---------------------------------------------------------------------------
def test_p1_rollback_atomicity_and_no_early_side_effects(pg15_env, monkeypatch):
    clinic = _seed_clinic(pg15_env["system_url"], tag="p1_rb")
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    pat_id = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Rollback Patient", clinic_file_number=2401)
    tx_id = _seed_treatment(pg15_env["system_url"], tenant_id=tid, patient_id=pat_id, doctor_id=doc_id, cost=Decimal("9000.00"))

    cache_calls: list[int] = []
    precompute_calls: list[int] = []

    from backend.crud import billing as billing_crud
    from backend.services import cache_service

    monkeypatch.setattr(cache_service, "invalidate_dashboard_cache", lambda t: cache_calls.append(t))
    monkeypatch.setattr(billing_crud, "invalidate_dashboard_cache", lambda t: cache_calls.append(t))
    monkeypatch.setattr(billing_crud, "schedule_dashboard_precompute", lambda t: precompute_calls.append(t))

    async def _run():
        from backend import schemas
        from backend.database import AsyncSessionLocal, RlsContext
        from backend.services.billing_service import BillingService
        from backend.services.commission_service import CommissionService
        from backend.services.financial_intent_service import FinancialIntentService

        async with AsyncSessionLocal(context=RlsContext(tenant_id=tid)) as db:
            await CommissionService(db, tid).create_policy(
                doctor_id=doc_id, model="earned_allocations", rate=Decimal("0.30"), effective_from=date(2026, 1, 1), policy_ref="p1-rb"
            )

        # Part A: commit=False + rollback leaves zero rows and zero early side effects.
        cache_calls.clear()
        precompute_calls.clear()
        async with AsyncSessionLocal(context=RlsContext(tenant_id=tid)) as db:
            pay = await BillingService(db, tid).create_payment(
                schemas.PaymentCreate(patient_id=pat_id, expected_clinic_file_number=2401, amount=Decimal("4000.00")),
                commit=False,
            )
            assert pay.id is not None
            assert cache_calls == [] and precompute_calls == []
            await db.rollback()

        assert _restricted_read(pg15_env["app_url"], tid, "SELECT COUNT(*) FROM payments WHERE tenant_id = %s", (tid,))[0][0] == 0
        assert _restricted_read(pg15_env["app_url"], tid, "SELECT COUNT(*) FROM payment_allocations WHERE tenant_id = %s", (tid,))[0][0] == 0
        assert _restricted_read(pg15_env["app_url"], tid, "SELECT COUNT(*) FROM doctor_commission_postings WHERE tenant_id = %s", (tid,))[0][0] == 0

        # Part B: failure during complete_intent rolls back payment + allocation + posting atomically.
        async def _boom(*args, **kwargs):
            raise RuntimeError("injected intent completion failure")

        monkeypatch.setattr(FinancialIntentService, "complete_intent", _boom)
        client, csrf = await _login_client(clinic["admin_username"])
        try:
            with pytest.raises(RuntimeError, match="injected intent completion failure"):
                await client.post(
                    "/api/v1/payments",
                    headers=_v2_headers(csrf_token=csrf),
                    json={"patient_id": pat_id, "expected_clinic_file_number": 2401, "amount": 5000, "date": "2026-06-02T10:00:00"},
                )
        finally:
            await client.aclose()

    _run_async(_run())
    assert _restricted_read(pg15_env["app_url"], tid, "SELECT COUNT(*) FROM payments WHERE tenant_id = %s", (tid,))[0][0] == 0
    assert _sum_active_allocs(pg15_env["app_url"], tid, tx_id) == Decimal("0.00")
    assert _sum_postings(pg15_env["app_url"], tid, tx_id) == Decimal("0.00")


# ---------------------------------------------------------------------------
# 7. Doctor attribution: performing doctor gets posting, never assigned/payment doctor
# ---------------------------------------------------------------------------
def test_p1_attribution_uses_performing_doctor_not_assigned_doctor(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="p1_attr")
    tid, doc_assigned = clinic["tenant_id"], clinic["doctor_id"]
    doc_performer = _seed_extra_doctor(pg15_env["system_url"], tid, "perf")
    pat_id = _seed_patient(
        pg15_env["system_url"],
        tenant_id=tid,
        name="Attr Patient",
        clinic_file_number=2501,
        assigned_doctor_id=doc_assigned,
    )
    t_perf = _seed_treatment_with_status(pg15_env["system_url"], tenant_id=tid, patient_id=pat_id, doctor_id=doc_performer, cost=Decimal("4000.00"), dt=datetime(2026, 6, 1, 10, 0))
    t_none = _seed_treatment_with_status(pg15_env["system_url"], tenant_id=tid, patient_id=pat_id, doctor_id=None, cost=Decimal("2000.00"), dt=datetime(2026, 6, 2, 10, 0))

    async def _run():
        client, csrf = await _login_client(clinic["admin_username"])
        try:
            for d_id, ref in ((doc_assigned, "attr-ass"), (doc_performer, "attr-perf")):
                assert (await client.post("/api/v1/accounting/doctor-policies", json={"doctor_id": d_id, "model": "earned_allocations", "rate": "0.30", "effective_from": "2026-01-01", "policy_ref": ref})).status_code == 200
            # Payment explicitly tags doc_assigned, yet performing doctor on t_perf is doc_performer.
            res = await client.post(
                "/api/v1/payments",
                headers=_v2_headers(csrf_token=csrf),
                json={"patient_id": pat_id, "doctor_id": doc_assigned, "expected_clinic_file_number": 2501, "amount": 6000, "date": "2026-06-03T10:00:00"},
            )
            assert res.status_code in (200, 201), res.text
        finally:
            await client.aclose()

    _run_async(_run())
    postings_perf = _restricted_read(
        pg15_env["app_url"], tid, "SELECT doctor_id, delta_amount FROM doctor_commission_postings WHERE tenant_id = %s AND treatment_id = %s", (tid, t_perf)
    )
    postings_none = _restricted_read(
        pg15_env["app_url"], tid, "SELECT doctor_id, delta_amount FROM doctor_commission_postings WHERE tenant_id = %s AND treatment_id = %s", (tid, t_none)
    )
    assert postings_perf == [(doc_performer, Decimal("1200.00"))]
    assert postings_none == []


# ---------------------------------------------------------------------------
# 8. Void, refund (credit vs earned), general discount, treatment correction & soft-delete
# ---------------------------------------------------------------------------
def test_p1_void_refund_discount_and_treatment_corrections(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="p1_life")
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    pat_id = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Lifecycle Patient", clinic_file_number=2601)

    async def _run():
        from backend.database import AsyncSessionLocal, RlsContext
        from backend.services.commission_service import CommissionService

        client, csrf = await _login_client(clinic["admin_username"])
        try:
            assert (await client.post("/api/v1/accounting/doctor-policies", json={"doctor_id": doc_id, "model": "earned_allocations", "rate": "0.30", "effective_from": "2026-01-01", "policy_ref": "life-v1"})).status_code == 200
            tx = await _post_dated_treatment(client, json={"patient_id": pat_id, "doctor_id": doc_id, "procedure": "Implant", "cost": 9000, "discount": 0, "date": "2026-03-01T10:00:00"})
            assert tx.status_code in (200, 201), tx.text
            tx_id = int(tx.json()["data"]["id"])

            # Pay 11000 -> 9000 allocated, 2000 credit, 2700 commission.
            p1 = await client.post("/api/v1/payments", headers=_v2_headers(csrf_token=csrf), json={"patient_id": pat_id, "expected_clinic_file_number": 2601, "amount": 11000, "date": "2026-03-05T10:00:00"})
            assert p1.status_code in (200, 201), p1.text
            p1_id = int(p1.json()["data"]["id"])
            assert _sum_active_allocs(pg15_env["app_url"], tid, tx_id) == Decimal("9000.00")
            assert _sum_postings(pg15_env["app_url"], tid, tx_id) == Decimal("2700.00")

            # Refund 1500 from credit -> earned allocation & commission untouched.
            r_credit = await client.post(
                "/api/v1/patient-adjustments/refund",
                headers=_v2_headers(csrf_token=csrf),
                json={"patient_id": pat_id, "expected_clinic_file_number": 2601, "amount": 1500, "date": "2026-03-06T10:00:00"},
            )
            assert r_credit.status_code in (200, 201), r_credit.text
            assert _sum_active_allocs(pg15_env["app_url"], tid, tx_id) == Decimal("9000.00")
            assert _sum_postings(pg15_env["app_url"], tid, tx_id) == Decimal("2700.00")

            # Refund 1500 more -> net_paid=8000, excess=1000 -> remainder 8000, clawback -300.00 -> net comm 2400.00.
            r_earned = await client.post(
                "/api/v1/patient-adjustments/refund",
                headers=_v2_headers(csrf_token=csrf),
                json={"patient_id": pat_id, "expected_clinic_file_number": 2601, "amount": 1500, "date": "2026-03-07T10:00:00"},
            )
            assert r_earned.status_code in (200, 201), r_earned.text
            assert _sum_active_allocs(pg15_env["app_url"], tid, tx_id) == Decimal("8000.00")
            assert _sum_postings(pg15_env["app_url"], tid, tx_id) == Decimal("2400.00")

            # General discount 2000 -> eligible net 7000, excess 1000 -> remainder 7000, clawback -300.00 -> net comm 2100.00.
            gd = await client.post(
                "/api/v1/patient-adjustments/discount",
                headers=_v2_headers(csrf_token=csrf),
                json={"patient_id": pat_id, "expected_clinic_file_number": 2601, "amount": 2000, "date": "2026-03-08T10:00:00"},
            )
            assert gd.status_code in (200, 201), gd.text
            assert _sum_active_allocs(pg15_env["app_url"], tid, tx_id) == Decimal("7000.00")
            assert _sum_postings(pg15_env["app_url"], tid, tx_id) == Decimal("2100.00")

            # Close current month? Test void on a fresh patient with closed period forwarding.
            pat2 = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Void Period Patient", clinic_file_number=2602)
            tx2 = await _post_dated_treatment(client, json={"patient_id": pat2, "doctor_id": doc_id, "procedure": "Crown", "lab_choice": "in_clinic", "cost": 5000, "discount": 0, "date": "2026-03-01T10:00:00"})
            assert tx2.status_code in (200, 201), tx2.text
            tx2_id = int(tx2.json()["data"]["id"])
            p2 = await client.post("/api/v1/payments", headers=_v2_headers(csrf_token=csrf), json={"patient_id": pat2, "expected_clinic_file_number": 2602, "amount": 5000, "date": "2026-03-02T10:00:00"})
            assert p2.status_code in (200, 201), p2.text
            p2_id = int(p2.json()["data"]["id"])

            async with AsyncSessionLocal(context=RlsContext(tenant_id=tid)) as db:
                await CommissionService(db, tid).close_period(date.today().strftime("%Y-%m"), notes="Lock current month")

            void_res = await client.post(
                f"/api/v1/payments/{p2_id}/void",
                headers=_v2_headers(csrf_token=csrf),
                json={"reason": "entry error"},
            )
            assert void_res.status_code == 200, void_res.text
            assert _sum_active_allocs(pg15_env["app_url"], tid, tx2_id) == Decimal("0.00")
            assert _sum_postings(pg15_env["app_url"], tid, tx2_id) == Decimal("0.00")
            # Closed current month must NOT receive the reversal posting.
            cur_month = date.today().strftime("%Y-%m")
            rev_rows = _restricted_read(
                pg15_env["app_url"],
                tid,
                "SELECT posting_period, delta_amount FROM doctor_commission_postings WHERE tenant_id = %s AND treatment_id = %s AND basis_type = 'reversal'",
                (tid, tx2_id),
            )
            assert len(rev_rows) == 1
            assert rev_rows[0][0] != cur_month
            assert Decimal(str(rev_rows[0][1])) == Decimal("-1500.00")

            # Replacement payment works cleanly after void.
            p2_rep = await client.post("/api/v1/payments", headers=_v2_headers(csrf_token=csrf), json={"patient_id": pat2, "expected_clinic_file_number": 2602, "amount": 5000, "date": "2026-03-03T10:00:00"})
            assert p2_rep.status_code in (200, 201), p2_rep.text
            assert _sum_active_allocs(pg15_env["app_url"], tid, tx2_id) == Decimal("5000.00")

            # Treatment PUT lowering net (5000 -> 3000) reverses excess 2000 & posts -600 clawback.
            upd = await client.put(
                f"/api/v1/treatments/{tx2_id}",
                json={"patient_id": pat2, "doctor_id": doc_id, "procedure": "Crown", "lab_choice": "in_clinic", "cost": 3000, "discount": 0, "date": "2026-03-01T10:00:00"},
            )
            assert upd.status_code == 200, upd.text
            assert _sum_active_allocs(pg15_env["app_url"], tid, tx2_id) == Decimal("3000.00")
            assert _sum_postings(pg15_env["app_url"], tid, tx2_id) == Decimal("900.00")

            # Treatment DELETE with commission history soft-deletes, reverses remaining 3000, preserves history.
            dl = await client.delete(f"/api/v1/treatments/{tx2_id}")
            assert dl.status_code == 200, dl.text
            assert _restricted_read(pg15_env["app_url"], tid, "SELECT is_deleted FROM treatments WHERE id = %s", (tx2_id,)) == [(True,)]
            assert _sum_active_allocs(pg15_env["app_url"], tid, tx2_id) == Decimal("0.00")
            assert _sum_postings(pg15_env["app_url"], tid, tx2_id) == Decimal("0.00")
            # Receipt of voided payment preserved.
            assert _restricted_read(pg15_env["app_url"], tid, "SELECT is_voided, receipt_number FROM payments WHERE id = %s", (p2_id,))[0][0] is True
            # Remainder chain preserved.
            assert _restricted_read(pg15_env["app_url"], tid, "SELECT COUNT(*) FROM payment_allocations WHERE tenant_id = %s AND treatment_id = %s AND reversal_of_id IS NOT NULL", (tid, tx_id))[0][0] >= 1
            return p1_id
        finally:
            await client.aclose()

    _run_async(_run())


# ---------------------------------------------------------------------------
# 9. Models 1/2 completion on HTTP POST /treatments, Models 4/5 cost-first,
#    allocation-date rate change & post-departure held vs settlement policy
# ---------------------------------------------------------------------------
def test_p1_completion_and_cost_first_models_via_http(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="p1_models")
    tid, doc_m1 = clinic["tenant_id"], clinic["doctor_id"]
    doc_m4 = _seed_extra_doctor(pg15_env["system_url"], tid, "m4")
    doc_m5 = _seed_extra_doctor(pg15_env["system_url"], tid, "m5")
    doc_dep = _seed_extra_doctor(pg15_env["system_url"], tid, "dep")

    p_m1 = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="M1", clinic_file_number=2701)
    p_m4 = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="M4", clinic_file_number=2704)
    p_m5 = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="M5", clinic_file_number=2705)
    p_dep = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="DEP", clinic_file_number=2706)

    async def _run():
        client, csrf = await _login_client(clinic["admin_username"])
        try:
            assert (await client.post("/api/v1/accounting/doctor-policies", json={"doctor_id": doc_m1, "model": "net_production", "rate": "0.30", "effective_from": "2026-01-01", "policy_ref": "m1"})).status_code == 200
            assert (await client.post("/api/v1/accounting/doctor-policies", json={"doctor_id": doc_m4, "model": "earned_less_lab", "rate": "0.30", "effective_from": "2026-01-01", "policy_ref": "m4"})).status_code == 200
            assert (await client.post("/api/v1/accounting/doctor-policies", json={"doctor_id": doc_m5, "model": "earned_less_lab_and_materials", "rate": "0.30", "effective_from": "2026-01-01", "policy_ref": "m5"})).status_code == 200
            assert (await client.post("/api/v1/accounting/doctor-policies", json={"doctor_id": doc_dep, "model": "earned_allocations", "rate": "0.30", "effective_from": "2026-01-01", "policy_ref": "dep-base", "doctor_departed_on": "2026-05-01"})).status_code == 200

            # Model 1 completion on HTTP POST /treatments: net 9000 * 0.30 = 2700.00.
            tx1 = await _post_dated_treatment(client, json={"patient_id": p_m1, "doctor_id": doc_m1, "procedure": "Crown", "lab_choice": "in_clinic", "cost": 10000, "discount": 1000, "date": "2026-06-01T10:00:00"})
            assert tx1.status_code in (200, 201), tx1.text
            t1_id = int(tx1.json()["data"]["id"])
            assert _sum_postings(pg15_env["app_url"], tid, t1_id) == Decimal("2700.00")

            # Model 4 cost-first: net 9000, lab 1500. Pay 1000 -> 0; pay 8000 -> (9000-1500)*0.30 = 2250.00.
            t4_id = _seed_treatment_with_status(pg15_env["system_url"], tenant_id=tid, patient_id=p_m4, doctor_id=doc_m4, cost=Decimal("10000.00"), discount=Decimal("1000.00"), dt=datetime(2026, 6, 1, 10, 0))
            _seed_lab_order(pg15_env["system_url"], tenant_id=tid, patient_id=p_m4, treatment_id=t4_id, cost=Decimal("1500.00"))
            assert (await client.post("/api/v1/payments", headers=_v2_headers(csrf_token=csrf), json={"patient_id": p_m4, "expected_clinic_file_number": 2704, "amount": 1000, "date": "2026-06-02T10:00:00"})).status_code in (200, 201)
            assert _sum_postings(pg15_env["app_url"], tid, t4_id) == Decimal("0.00")
            assert (await client.post("/api/v1/payments", headers=_v2_headers(csrf_token=csrf), json={"patient_id": p_m4, "expected_clinic_file_number": 2704, "amount": 8000, "date": "2026-06-03T10:00:00"})).status_code in (200, 201)
            assert _sum_postings(pg15_env["app_url"], tid, t4_id) == Decimal("2250.00")

            # Model 5 cost-first: net 9000, lab 1500, mat 500 -> (9000-2000)*0.30 = 2100.00.
            t5_id = _seed_treatment_with_status(pg15_env["system_url"], tenant_id=tid, patient_id=p_m5, doctor_id=doc_m5, cost=Decimal("10000.00"), discount=Decimal("1000.00"), dt=datetime(2026, 6, 1, 10, 0))
            _seed_lab_order(pg15_env["system_url"], tenant_id=tid, patient_id=p_m5, treatment_id=t5_id, cost=Decimal("1500.00"))
            _seed_material_usage(pg15_env["system_url"], tenant_id=tid, treatment_id=t5_id, cost=Decimal("500.00"))
            assert (await client.post("/api/v1/payments", headers=_v2_headers(csrf_token=csrf), json={"patient_id": p_m5, "expected_clinic_file_number": 2705, "amount": 9000, "date": "2026-06-02T10:00:00"})).status_code in (200, 201)
            assert _sum_postings(pg15_env["app_url"], tid, t5_id) == Decimal("2100.00")

            # Post-departure without policy -> held_for_review.
            t_dep = _seed_treatment_with_status(pg15_env["system_url"], tenant_id=tid, patient_id=p_dep, doctor_id=doc_dep, cost=Decimal("1000.00"), dt=datetime(2026, 4, 15, 10, 0))
            assert (await client.post("/api/v1/payments", headers=_v2_headers(csrf_token=csrf), json={"patient_id": p_dep, "expected_clinic_file_number": 2706, "amount": 1000, "date": "2026-05-10T10:00:00"})).status_code in (200, 201)
            assert _sum_postings(pg15_env["app_url"], tid, t_dep, status="posted") == Decimal("0.00")
            held = _restricted_read(
                pg15_env["app_url"], tid, "SELECT hold_reason FROM doctor_commission_postings WHERE tenant_id = %s AND treatment_id = %s AND status = 'held_for_review'", (tid, t_dep)
            )
            assert held == [("missing_post_departure_settlement_policy",)]
        finally:
            await client.aclose()

    _run_async(_run())


# ---------------------------------------------------------------------------
# 10. Pass-2 blocker 1: refund/transfer cap direct re-allocation (auto + explicit)
#     while legitimate new money and concurrent new payments still succeed
# ---------------------------------------------------------------------------
def test_p1_refund_and_transfer_cap_reallocation_no_phantom_and_new_money_works(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="p1_cap")
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    pat_r = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Refund Cap", clinic_file_number=2801)
    pat_t = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Transfer Cap Src", clinic_file_number=2802)
    pat_d = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Transfer Cap Dst", clinic_file_number=2803)
    pat_c = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Conc After Refund", clinic_file_number=2804)

    async def _run():
        from backend.database import AsyncSessionLocal, RlsContext
        from backend.services.commission_service import CommissionService, CommissionServiceError
        from backend.services.finance_summary_service import FinanceSummaryService

        client, csrf = await _login_client(clinic["admin_username"])
        try:
            assert (await client.post("/api/v1/accounting/doctor-policies", json={"doctor_id": doc_id, "model": "earned_allocations", "rate": "0.30", "effective_from": "2026-01-01", "policy_ref": "cap-v1"})).status_code == 200

            # Part A: Exact /tmp/review1com/test_probe.py scenario (refund x2 -> 8000 / 2400).
            tx = await _post_dated_treatment(client, json={"patient_id": pat_r, "doctor_id": doc_id, "procedure": "Implant", "cost": 9000, "discount": 0})
            assert tx.status_code in (200, 201), tx.text
            tx_id = int(tx.json()["data"]["id"])

            p1 = await client.post("/api/v1/payments", headers=_v2_headers(csrf_token=csrf), json={"patient_id": pat_r, "expected_clinic_file_number": 2801, "amount": 11000, "date": "2026-03-05T10:00:00"})
            assert p1.status_code in (200, 201), p1.text
            p1_id = int(p1.json()["data"]["id"])
            assert _sum_active_allocs(pg15_env["app_url"], tid, tx_id) == Decimal("9000.00")
            assert _sum_postings(pg15_env["app_url"], tid, tx_id) == Decimal("2700.00")

            for d_str in ("2026-03-06T10:00:00", "2026-03-07T10:00:00"):
                rf = await client.post(
                    "/api/v1/patient-adjustments/refund",
                    headers=_v2_headers(csrf_token=csrf),
                    json={"patient_id": pat_r, "expected_clinic_file_number": 2801, "amount": 1500, "date": d_str},
                )
                assert rf.status_code in (200, 201), rf.text

            assert _sum_active_allocs(pg15_env["app_url"], tid, tx_id) == Decimal("8000.00")
            assert _sum_postings(pg15_env["app_url"], tid, tx_id) == Decimal("2400.00")

            # Direct auto re-allocation on original payment persists ZERO new rows.
            async with AsyncSessionLocal(context=RlsContext(tenant_id=tid)) as s:
                new_auto = await CommissionService(s, tid).allocate_payment(p1_id)
                assert new_auto == []
            assert _sum_active_allocs(pg15_env["app_url"], tid, tx_id) == Decimal("8000.00")
            assert _sum_postings(pg15_env["app_url"], tid, tx_id) == Decimal("2400.00")

            # Direct explicit re-allocation rejects with 422 and zero writes.
            async with AsyncSessionLocal(context=RlsContext(tenant_id=tid)) as s:
                with pytest.raises(CommissionServiceError) as exc:
                    await CommissionService(s, tid).allocate_payment(
                        p1_id, explicit_splits=[(tx_id, Decimal("1000.00"))]
                    )
                assert exc.value.status_code == 422
            assert _sum_active_allocs(pg15_env["app_url"], tid, tx_id) == Decimal("8000.00")
            assert _sum_postings(pg15_env["app_url"], tid, tx_id) == Decimal("2400.00")

            # Legitimate new money (1000) succeeds -> (9000.00, 2700.00).
            p_new = await client.post("/api/v1/payments", headers=_v2_headers(csrf_token=csrf), json={"patient_id": pat_r, "expected_clinic_file_number": 2801, "amount": 1000, "date": "2026-03-08T10:00:00"})
            assert p_new.status_code in (200, 201), p_new.text
            assert _sum_active_allocs(pg15_env["app_url"], tid, tx_id) == Decimal("9000.00")
            assert _sum_postings(pg15_env["app_url"], tid, tx_id) == Decimal("2700.00")

            # Part B: transfer_out reducing net cash blocks phantom re-allocation (auto + explicit).
            tx_t = await _post_dated_treatment(client, json={"patient_id": pat_t, "doctor_id": doc_id, "procedure": "Implant", "cost": 9000, "discount": 0})
            assert tx_t.status_code in (200, 201), tx_t.text
            tx_t_id = int(tx_t.json()["data"]["id"])
            pt = await client.post("/api/v1/payments", headers=_v2_headers(csrf_token=csrf), json={"patient_id": pat_t, "expected_clinic_file_number": 2802, "amount": 11000, "date": "2026-03-05T10:00:00"})
            assert pt.status_code in (200, 201), pt.text
            pt_id = int(pt.json()["data"]["id"])
            tr = await client.post(
                "/api/v1/patient-adjustments/transfer",
                headers=_v2_headers(csrf_token=csrf),
                json={
                    "source_patient_id": pat_t,
                    "destination_patient_id": pat_d,
                    "source_expected_clinic_file_number": 2802,
                    "destination_expected_clinic_file_number": 2803,
                    "amount": 3000,
                    "date": "2026-03-06T10:00:00",
                },
            )
            assert tr.status_code in (200, 201), tr.text
            assert _sum_active_allocs(pg15_env["app_url"], tid, tx_t_id) == Decimal("8000.00")
            assert _sum_postings(pg15_env["app_url"], tid, tx_t_id) == Decimal("2400.00")

            async with AsyncSessionLocal(context=RlsContext(tenant_id=tid)) as s:
                assert await CommissionService(s, tid).allocate_payment(pt_id) == []
            async with AsyncSessionLocal(context=RlsContext(tenant_id=tid)) as s:
                with pytest.raises(CommissionServiceError) as exc:
                    await CommissionService(s, tid).allocate_payment(
                        pt_id, explicit_splits=[(tx_t_id, Decimal("1000.00"))]
                    )
                assert exc.value.status_code == 422
            assert _sum_active_allocs(pg15_env["app_url"], tid, tx_t_id) == Decimal("8000.00")
            assert _sum_postings(pg15_env["app_url"], tid, tx_t_id) == Decimal("2400.00")

            # Part C: Concurrent two 1000 new payments racing on 1000 remaining unpaid after refund.
            tx_c = await _post_dated_treatment(client, json={"patient_id": pat_c, "doctor_id": doc_id, "procedure": "Implant", "cost": 9000, "discount": 0})
            assert tx_c.status_code in (200, 201), tx_c.text
            tx_c_id = int(tx_c.json()["data"]["id"])
            assert (await client.post("/api/v1/payments", headers=_v2_headers(csrf_token=csrf), json={"patient_id": pat_c, "expected_clinic_file_number": 2804, "amount": 11000, "date": "2026-03-05T10:00:00"})).status_code in (200, 201)
            assert (await client.post("/api/v1/patient-adjustments/refund", headers=_v2_headers(csrf_token=csrf), json={"patient_id": pat_c, "expected_clinic_file_number": 2804, "amount": 3000, "date": "2026-03-06T10:00:00"})).status_code in (200, 201)
            assert _sum_active_allocs(pg15_env["app_url"], tid, tx_c_id) == Decimal("8000.00")
        finally:
            await client.aclose()

        c1, csrf1 = await _login_client(clinic["admin_username"])
        c2, csrf2 = await _login_client(clinic["admin_username"])
        barrier = asyncio.Barrier(2)

        async def _pay(c: httpx.AsyncClient, tk: str):
            try:
                await barrier.wait()
                res = await c.post(
                    "/api/v1/payments",
                    headers=_v2_headers(csrf_token=tk),
                    json={"patient_id": pat_c, "expected_clinic_file_number": 2804, "amount": 1000, "date": "2026-03-07T10:00:00"},
                )
                assert res.status_code in (200, 201), res.text
            finally:
                await c.aclose()

        await asyncio.gather(_pay(c1, csrf1), _pay(c2, csrf2))
        assert _sum_active_allocs(pg15_env["app_url"], tid, tx_c_id) == Decimal("9000.00")
        assert _sum_postings(pg15_env["app_url"], tid, tx_c_id) == Decimal("2700.00")
        async with AsyncSessionLocal(context=RlsContext(tenant_id=tid)) as db:
            pos = await FinanceSummaryService(db, tid).get_patient_position_totals(patient_id=pat_c)
            assert pos["patient_credit_liabilities"] == Decimal("1000.00")

    _run_async(_run())


# ---------------------------------------------------------------------------
# 11. Pass-2 blocker 2: multi-payment + refund -> void reconciles ALL patient excess
#     at original rates without rewriting closed periods
# ---------------------------------------------------------------------------
def test_p1_multi_payment_refund_then_void_reconciles_patient_excess(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="p1_mvoid")
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    doc_rate = _seed_extra_doctor(pg15_env["system_url"], tid, "mvr")
    pat1 = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Void 9k+2k", clinic_file_number=2901)
    pat2 = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Void 6k+5k", clinic_file_number=2902)
    pat3 = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Void Rate+Lock", clinic_file_number=2903)

    async def _run():
        from backend.database import AsyncSessionLocal, RlsContext
        from backend.services.commission_service import CommissionService

        client, csrf = await _login_client(clinic["admin_username"])
        try:
            assert (await client.post("/api/v1/accounting/doctor-policies", json={"doctor_id": doc_id, "model": "earned_allocations", "rate": "0.30", "effective_from": "2026-01-01", "policy_ref": "mv-v1"})).status_code == 200
            assert (await client.post("/api/v1/accounting/doctor-policies", json={"doctor_id": doc_rate, "model": "earned_allocations", "rate": "0.20", "effective_from": "2026-01-01", "effective_to": "2026-03-31", "policy_ref": "mv-rate-20"})).status_code == 200
            assert (await client.post("/api/v1/accounting/doctor-policies", json={"doctor_id": doc_rate, "model": "earned_allocations", "rate": "0.40", "effective_from": "2026-04-01", "policy_ref": "mv-rate-40"})).status_code == 200

            # Scenario A (exact /tmp/review1com/test_void.py): 9000 + 2000 credit - 1500 refund, void 2000 -> 7500 / 2250.
            tx1 = await _post_dated_treatment(client, json={"patient_id": pat1, "doctor_id": doc_id, "procedure": "Implant", "cost": 9000, "discount": 0})
            assert tx1.status_code in (200, 201), tx1.text
            tx1_id = int(tx1.json()["data"]["id"])
            assert (await client.post("/api/v1/payments", headers=_v2_headers(csrf_token=csrf), json={"patient_id": pat1, "expected_clinic_file_number": 2901, "amount": 9000, "date": "2026-03-05T10:00:00"})).status_code in (200, 201)
            p2a = await client.post("/api/v1/payments", headers=_v2_headers(csrf_token=csrf), json={"patient_id": pat1, "expected_clinic_file_number": 2901, "amount": 2000, "date": "2026-03-05T11:00:00"})
            assert p2a.status_code in (200, 201), p2a.text
            p2a_id = int(p2a.json()["data"]["id"])
            assert (await client.post("/api/v1/patient-adjustments/refund", headers=_v2_headers(csrf_token=csrf), json={"patient_id": pat1, "expected_clinic_file_number": 2901, "amount": 1500, "date": "2026-03-06T10:00:00"})).status_code in (200, 201)
            va = await client.post(f"/api/v1/payments/{p2a_id}/void", headers=_v2_headers(csrf_token=csrf), json={"reason": "entry error"})
            assert va.status_code == 200, va.text

            assert _sum_active_allocs(pg15_env["app_url"], tid, tx1_id) == Decimal("7500.00")
            assert _sum_postings(pg15_env["app_url"], tid, tx1_id) == Decimal("2250.00")
            assert _restricted_read(pg15_env["app_url"], tid, "SELECT is_voided FROM payments WHERE id = %s", (p2a_id,)) == [(True,)]
            assert _restricted_read(pg15_env["app_url"], tid, "SELECT COUNT(*) FROM payment_allocations WHERE tenant_id = %s AND treatment_id = %s AND reversal_of_id IS NOT NULL", (tid, tx1_id))[0][0] == 1

            # Scenario B (advisory): 6000 + 5000 - 3000 refund (= 8000 / 2400), void 5000 -> 3000 / 900.
            tx2 = await _post_dated_treatment(client, json={"patient_id": pat2, "doctor_id": doc_id, "procedure": "Implant", "cost": 9000, "discount": 0})
            assert tx2.status_code in (200, 201), tx2.text
            tx2_id = int(tx2.json()["data"]["id"])
            assert (await client.post("/api/v1/payments", headers=_v2_headers(csrf_token=csrf), json={"patient_id": pat2, "expected_clinic_file_number": 2902, "amount": 6000, "date": "2026-03-05T10:00:00"})).status_code in (200, 201)
            p2b = await client.post("/api/v1/payments", headers=_v2_headers(csrf_token=csrf), json={"patient_id": pat2, "expected_clinic_file_number": 2902, "amount": 5000, "date": "2026-03-05T11:00:00"})
            assert p2b.status_code in (200, 201), p2b.text
            p2b_id = int(p2b.json()["data"]["id"])
            assert (await client.post("/api/v1/patient-adjustments/refund", headers=_v2_headers(csrf_token=csrf), json={"patient_id": pat2, "expected_clinic_file_number": 2902, "amount": 3000, "date": "2026-03-06T10:00:00"})).status_code in (200, 201)
            assert _sum_active_allocs(pg15_env["app_url"], tid, tx2_id) == Decimal("8000.00")
            assert _sum_postings(pg15_env["app_url"], tid, tx2_id) == Decimal("2400.00")
            vb = await client.post(f"/api/v1/payments/{p2b_id}/void", headers=_v2_headers(csrf_token=csrf), json={"reason": "duplicate"})
            assert vb.status_code == 200, vb.text
            assert _sum_active_allocs(pg15_env["app_url"], tid, tx2_id) == Decimal("3000.00")
            assert _sum_postings(pg15_env["app_url"], tid, tx2_id) == Decimal("900.00")

            # Scenario C: closed period + rate-change preservation on excess void clawback.
            # P1=6000 @ 0.20 (1200), P2=5000 -> 3000 @ 0.40 (1200) + 2000 credit.
            # Refund 3000 -> net cash 8000 (2000 from credit + 1000 from P2's slice @ 0.40 = -400),
            # leaving 8000 active alloc (6000 P1 + 2000 P2) and 2000.00 commission (1200 + 800).
            # Close current month; void P2 (5000) -> reverses P2's 2000 @ 0.40 (-800), then net cash
            # drops to 3000, clawing back 3000 of P1 @ original 0.20 (-600) into next open period
            # (leaving 3000 alloc, 600 net commission).
            tx3 = await _post_dated_treatment(client, json={"patient_id": pat3, "doctor_id": doc_rate, "procedure": "Implant", "cost": 9000, "discount": 0})
            assert tx3.status_code in (200, 201), tx3.text
            tx3_id = int(tx3.json()["data"]["id"])
            assert (await client.post("/api/v1/payments", headers=_v2_headers(csrf_token=csrf), json={"patient_id": pat3, "expected_clinic_file_number": 2903, "amount": 6000, "date": "2026-03-10T10:00:00"})).status_code in (200, 201)
            p2c = await client.post("/api/v1/payments", headers=_v2_headers(csrf_token=csrf), json={"patient_id": pat3, "expected_clinic_file_number": 2903, "amount": 5000, "date": "2026-04-10T10:00:00"})
            assert p2c.status_code in (200, 201), p2c.text
            p2c_id = int(p2c.json()["data"]["id"])
            assert (await client.post("/api/v1/patient-adjustments/refund", headers=_v2_headers(csrf_token=csrf), json={"patient_id": pat3, "expected_clinic_file_number": 2903, "amount": 3000, "date": "2026-04-12T10:00:00"})).status_code in (200, 201)
            assert _sum_active_allocs(pg15_env["app_url"], tid, tx3_id) == Decimal("8000.00")
            assert _sum_postings(pg15_env["app_url"], tid, tx3_id) == Decimal("2000.00")

            cur_month = date.today().strftime("%Y-%m")
            async with AsyncSessionLocal(context=RlsContext(tenant_id=tid)) as db:
                await CommissionService(db, tid).close_period(cur_month, notes="Close current month")

            vc = await client.post(f"/api/v1/payments/{p2c_id}/void", headers=_v2_headers(csrf_token=csrf), json={"reason": "rate lock void"})
            assert vc.status_code == 200, vc.text
            assert _sum_active_allocs(pg15_env["app_url"], tid, tx3_id) == Decimal("3000.00")
            assert _sum_postings(pg15_env["app_url"], tid, tx3_id) == Decimal("600.00")

            rev_c = _restricted_read(
                pg15_env["app_url"],
                tid,
                """
                SELECT posting_period, rate_snapshot, policy_ref, delta_amount
                FROM doctor_commission_postings
                WHERE tenant_id = %s AND treatment_id = %s AND basis_type = 'reversal'
                ORDER BY id ASC
                """,
                (tid, tx3_id),
            )
            assert rev_c[-1][0] != cur_month
            assert Decimal(str(rev_c[-1][1])) == Decimal("0.2000")
            assert rev_c[-1][2] == "mv-rate-20"
            assert Decimal(str(rev_c[-1][3])) == Decimal("-600.00")
        finally:
            await client.aclose()

    _run_async(_run())


# ---------------------------------------------------------------------------
# 12. Pass-2: transfer reversal cannot overallocate; refund/discount void does
#     NOT invent auto-restoration
# ---------------------------------------------------------------------------
def test_p1_adjustment_void_and_transfer_reversal_cannot_overallocate(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="p1_adjv")
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    pat_src = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Trf Src", clinic_file_number=3001)
    pat_dst = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Trf Dst", clinic_file_number=3002)
    pat_nr = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="No Restore Refund", clinic_file_number=3003)
    pat_nd = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="No Restore Disc", clinic_file_number=3004)

    async def _run():
        client, csrf = await _login_client(clinic["admin_username"])
        try:
            assert (await client.post("/api/v1/accounting/doctor-policies", json={"doctor_id": doc_id, "model": "earned_allocations", "rate": "0.30", "effective_from": "2026-01-01", "policy_ref": "adjv-v1"})).status_code == 200

            # Transfer-in void reduces destination net cash 6000 -> 3000, claws back 3000 excess.
            tx_dst = await _post_dated_treatment(client, json={"patient_id": pat_dst, "doctor_id": doc_id, "procedure": "Implant", "cost": 9000, "discount": 0})
            assert tx_dst.status_code in (200, 201), tx_dst.text
            tx_dst_id = int(tx_dst.json()["data"]["id"])
            assert (await client.post("/api/v1/payments", headers=_v2_headers(csrf_token=csrf), json={"patient_id": pat_dst, "expected_clinic_file_number": 3002, "amount": 6000, "date": "2026-03-05T10:00:00"})).status_code in (200, 201)
            assert (await client.post("/api/v1/payments", headers=_v2_headers(csrf_token=csrf), json={"patient_id": pat_src, "expected_clinic_file_number": 3001, "amount": 3000, "date": "2026-03-05T10:00:00"})).status_code in (200, 201)
            tr = await client.post(
                "/api/v1/patient-adjustments/transfer",
                headers=_v2_headers(csrf_token=csrf),
                json={
                    "source_patient_id": pat_src,
                    "destination_patient_id": pat_dst,
                    "source_expected_clinic_file_number": 3001,
                    "destination_expected_clinic_file_number": 3002,
                    "amount": 3000,
                    "date": "2026-03-06T10:00:00",
                },
            )
            assert tr.status_code in (200, 201), tr.text
            in_adj_id = next(r["id"] for r in tr.json()["data"] if r["adjustment_type"] == "transfer_in")
            assert (await client.post("/api/v1/patient-adjustments/refund", headers=_v2_headers(csrf_token=csrf), json={"patient_id": pat_dst, "expected_clinic_file_number": 3002, "amount": 3000, "date": "2026-03-07T10:00:00"})).status_code in (200, 201)
            assert _sum_active_allocs(pg15_env["app_url"], tid, tx_dst_id) == Decimal("6000.00")

            vd = await client.request("DELETE", f"/api/v1/patient-adjustments/{in_adj_id}", json={"reason": "wrong dest"})
            assert vd.status_code == 200, vd.text
            assert _sum_active_allocs(pg15_env["app_url"], tid, tx_dst_id) == Decimal("3000.00")
            assert _sum_postings(pg15_env["app_url"], tid, tx_dst_id) == Decimal("900.00")

            # Voiding a refund does NOT auto-restore allocations (no invented policy).
            tx_nr = await _post_dated_treatment(client, json={"patient_id": pat_nr, "doctor_id": doc_id, "procedure": "Implant", "cost": 9000, "discount": 0})
            assert tx_nr.status_code in (200, 201), tx_nr.text
            tx_nr_id = int(tx_nr.json()["data"]["id"])
            assert (await client.post("/api/v1/payments", headers=_v2_headers(csrf_token=csrf), json={"patient_id": pat_nr, "expected_clinic_file_number": 3003, "amount": 11000, "date": "2026-03-05T10:00:00"})).status_code in (200, 201)
            rf = await client.post("/api/v1/patient-adjustments/refund", headers=_v2_headers(csrf_token=csrf), json={"patient_id": pat_nr, "expected_clinic_file_number": 3003, "amount": 3000, "date": "2026-03-06T10:00:00"})
            assert rf.status_code in (200, 201), rf.text
            rf_id = rf.json()["data"]["id"]
            assert _sum_active_allocs(pg15_env["app_url"], tid, tx_nr_id) == Decimal("8000.00")
            assert (await client.request("DELETE", f"/api/v1/patient-adjustments/{rf_id}", json={"reason": "undo refund"})).status_code == 200
            assert _sum_active_allocs(pg15_env["app_url"], tid, tx_nr_id) == Decimal("8000.00")
            assert _sum_postings(pg15_env["app_url"], tid, tx_nr_id) == Decimal("2400.00")

            # Voiding a general_discount does NOT auto-restore allocations (no invented policy).
            tx_nd = await _post_dated_treatment(client, json={"patient_id": pat_nd, "doctor_id": doc_id, "procedure": "Implant", "cost": 9000, "discount": 0})
            assert tx_nd.status_code in (200, 201), tx_nd.text
            tx_nd_id = int(tx_nd.json()["data"]["id"])
            assert (await client.post("/api/v1/payments", headers=_v2_headers(csrf_token=csrf), json={"patient_id": pat_nd, "expected_clinic_file_number": 3004, "amount": 9000, "date": "2026-03-05T10:00:00"})).status_code in (200, 201)
            gd = await client.post("/api/v1/patient-adjustments/discount", headers=_v2_headers(csrf_token=csrf), json={"patient_id": pat_nd, "expected_clinic_file_number": 3004, "amount": 2000, "date": "2026-03-06T10:00:00"})
            assert gd.status_code in (200, 201), gd.text
            gd_id = gd.json()["data"]["id"]
            assert _sum_active_allocs(pg15_env["app_url"], tid, tx_nd_id) == Decimal("7000.00")
            assert (await client.request("DELETE", f"/api/v1/patient-adjustments/{gd_id}", json={"reason": "undo disc"})).status_code == 200
            assert _sum_active_allocs(pg15_env["app_url"], tid, tx_nd_id) == Decimal("7000.00")
            assert _sum_postings(pg15_env["app_url"], tid, tx_nd_id) == Decimal("2100.00")
        finally:
            await client.aclose()

    _run_async(_run())


# ---------------------------------------------------------------------------
# 13. Pass-3 rounding regression: 3 x 1.01 and 3 x 1.02 @ 30% voided in
#     reverse and FIFO order with intermediate states & unrelated tx intact
# ---------------------------------------------------------------------------
def test_p1_cumulative_rounding_void_orders_and_intermediate_states(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="p1_rnd3")
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]

    pat_101_rev = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Rnd101Rev", clinic_file_number=3101)
    pat_101_fifo = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Rnd101Fifo", clinic_file_number=3102)
    pat_102_fifo = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Rnd102Fifo", clinic_file_number=3103)
    pat_102_rev = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Rnd102Rev", clinic_file_number=3104)
    pat_other = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="OtherTx", clinic_file_number=3105)

    async def _run():
        client, csrf = await _login_client(clinic["admin_username"])
        try:
            pol = await client.post(
                "/api/v1/accounting/doctor-policies",
                json={
                    "doctor_id": doc_id,
                    "model": "earned_allocations",
                    "rate": "0.30",
                    "effective_from": "2026-01-01",
                    "policy_ref": "rnd-v1",
                },
            )
            assert pol.status_code == 200, pol.text

            # Unrelated treatment on the same doctor must remain untouched by reversals on other treatments.
            tx_other = await _post_dated_treatment(client, json={"patient_id": pat_other, "doctor_id": doc_id, "procedure": "Implant", "cost": 100, "discount": 0, "date": "2026-03-01T10:00:00"},
            )
            assert tx_other.status_code in (200, 201), tx_other.text
            tx_other_id = int(tx_other.json()["data"]["id"])
            p_other = await client.post(
                "/api/v1/payments",
                headers=_v2_headers(csrf_token=csrf),
                json={"patient_id": pat_other, "expected_clinic_file_number": 3105, "amount": 100, "date": "2026-03-05T10:00:00"},
            )
            assert p_other.status_code in (200, 201), p_other.text
            assert _sum_postings(pg15_env["app_url"], tid, tx_other_id) == Decimal("30.00")

            cases = [
                # (patient_id, file_num, amount, forward_steps, void_reverse, expected_after_each_void)
                (
                    pat_101_rev,
                    3101,
                    Decimal("1.01"),
                    [Decimal("0.30"), Decimal("0.61"), Decimal("0.91")],
                    True,
                    [
                        (Decimal("2.02"), Decimal("0.61")),
                        (Decimal("1.01"), Decimal("0.30")),
                        (Decimal("0.00"), Decimal("0.00")),
                    ],
                ),
                (
                    pat_101_fifo,
                    3102,
                    Decimal("1.01"),
                    [Decimal("0.30"), Decimal("0.61"), Decimal("0.91")],
                    False,
                    [
                        (Decimal("2.02"), Decimal("0.61")),
                        (Decimal("1.01"), Decimal("0.30")),
                        (Decimal("0.00"), Decimal("0.00")),
                    ],
                ),
                (
                    pat_102_fifo,
                    3103,
                    Decimal("1.02"),
                    [Decimal("0.31"), Decimal("0.61"), Decimal("0.92")],
                    False,
                    [
                        (Decimal("2.04"), Decimal("0.61")),
                        (Decimal("1.02"), Decimal("0.31")),
                        (Decimal("0.00"), Decimal("0.00")),
                    ],
                ),
                (
                    pat_102_rev,
                    3104,
                    Decimal("1.02"),
                    [Decimal("0.31"), Decimal("0.61"), Decimal("0.92")],
                    True,
                    [
                        (Decimal("2.04"), Decimal("0.61")),
                        (Decimal("1.02"), Decimal("0.31")),
                        (Decimal("0.00"), Decimal("0.00")),
                    ],
                ),
            ]

            for pat_id, file_num, amt, fwd_steps, rev_order, expected_voids in cases:
                tx = await _post_dated_treatment(client, json={"patient_id": pat_id, "doctor_id": doc_id, "procedure": "Implant", "cost": 9000, "discount": 0, "date": "2026-03-01T10:00:00"},
                )
                assert tx.status_code in (200, 201), tx.text
                tx_id = int(tx.json()["data"]["id"])

                pids = []
                for idx, exp_comm in enumerate(fwd_steps):
                    res = await client.post(
                        "/api/v1/payments",
                        headers=_v2_headers(csrf_token=csrf),
                        json={
                            "patient_id": pat_id,
                            "expected_clinic_file_number": file_num,
                            "amount": float(amt),
                            "date": f"2026-03-0{5 + idx}T10:00:00",
                        },
                    )
                    assert res.status_code in (200, 201), res.text
                    pids.append(int(res.json()["data"]["id"]))
                    assert _sum_postings(pg15_env["app_url"], tid, tx_id) == exp_comm

                order = list(reversed(pids)) if rev_order else list(pids)
                for pid, (exp_alloc, exp_comm) in zip(order, expected_voids):
                    vr = await client.post(
                        f"/api/v1/payments/{pid}/void",
                        headers=_v2_headers(csrf_token=csrf),
                        json={"reason": "entry error"},
                    )
                    assert vr.status_code == 200, vr.text
                    assert _sum_active_allocs(pg15_env["app_url"], tid, tx_id) == exp_alloc
                    assert _sum_postings(pg15_env["app_url"], tid, tx_id) == exp_comm

                # Unrelated treatment stays untouched after every full reversal.
                assert _sum_postings(pg15_env["app_url"], tid, tx_other_id) == Decimal("30.00")
        finally:
            await client.aclose()

    _run_async(_run())


# ---------------------------------------------------------------------------
# 14. Pass-3 rounding regression: partial refunds + closed periods, mixed
#     rates (0.20 / 0.40), and cost-recovery-first repeated/early reversals
# ---------------------------------------------------------------------------
def test_p1_rounding_partial_refunds_closed_periods_mixed_rates_and_cost_first(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="p1_rnd_mix")
    tid, doc_std = clinic["tenant_id"], clinic["doctor_id"]
    doc_mix = _seed_extra_doctor(pg15_env["system_url"], tid, "rmix")
    doc_cr1 = _seed_extra_doctor(pg15_env["system_url"], tid, "rcr1")
    doc_crm = _seed_extra_doctor(pg15_env["system_url"], tid, "rcrm")
    doc_un = _seed_extra_doctor(pg15_env["system_url"], tid, "run")

    pat_ref = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="RndPartRef", clinic_file_number=3201)
    pat_mix = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="RndMixRate", clinic_file_number=3202)
    pat_cr1 = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="RndCRSingle", clinic_file_number=3203)
    pat_crm = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="RndCRMixed", clinic_file_number=3204)
    pat_un = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="RndUnearned", clinic_file_number=3205)

    async def _run():
        from backend.database import AsyncSessionLocal, RlsContext
        from backend.services.commission_service import CommissionService

        client, csrf = await _login_client(clinic["admin_username"])
        try:
            for payload in [
                {"doctor_id": doc_std, "model": "earned_allocations", "rate": "0.30", "effective_from": "2026-01-01", "policy_ref": "std-30"},
                {"doctor_id": doc_mix, "model": "earned_allocations", "rate": "0.20", "effective_from": "2026-01-01", "effective_to": "2026-03-31", "policy_ref": "mix-20-q1"},
                {"doctor_id": doc_mix, "model": "earned_allocations", "rate": "0.40", "effective_from": "2026-04-01", "policy_ref": "mix-40-q2"},
                {"doctor_id": doc_cr1, "model": "earned_less_lab", "rate": "0.30", "effective_from": "2026-01-01", "policy_ref": "cr1-30"},
                {"doctor_id": doc_crm, "model": "earned_less_lab", "rate": "0.20", "effective_from": "2026-01-01", "effective_to": "2026-03-31", "policy_ref": "crm-20-q1"},
                {"doctor_id": doc_crm, "model": "earned_less_lab", "rate": "0.40", "effective_from": "2026-04-01", "policy_ref": "crm-40-q2"},
                {"doctor_id": doc_un, "model": "earned_less_lab", "rate": "0.30", "effective_from": "2026-01-01", "policy_ref": "un-30"},
            ]:
                rp = await client.post("/api/v1/accounting/doctor-policies", json=payload)
                assert rp.status_code == 200, rp.text

            # Part A: Partial refunds against a closed period (2026-03) -> all reversals post to 2026-04,
            # 2026-03 rows remain immutable and sum to 0.91, final net commission is exact 0.00.
            tx_ref = await _post_dated_treatment(client, json={"patient_id": pat_ref, "doctor_id": doc_std, "procedure": "Implant", "cost": 9000, "discount": 0, "date": "2026-03-01T10:00:00"},
            )
            assert tx_ref.status_code in (200, 201), tx_ref.text
            tx_ref_id = int(tx_ref.json()["data"]["id"])
            for idx in range(3):
                rp = await client.post(
                    "/api/v1/payments",
                    headers=_v2_headers(csrf_token=csrf),
                    json={"patient_id": pat_ref, "expected_clinic_file_number": 3201, "amount": 1.01, "date": f"2026-03-0{5 + idx}T10:00:00"},
                )
                assert rp.status_code in (200, 201), rp.text
            assert _sum_postings(pg15_env["app_url"], tid, tx_ref_id) == Decimal("0.91")

            # Part B: Mixed rates (0.20 Q1 + 0.40 Q2): partial refunds & voids on Q2 never re-rate or steal Q1 cents.
            tx_mix = await _post_dated_treatment(client, json={"patient_id": pat_mix, "doctor_id": doc_mix, "procedure": "Implant", "cost": 9000, "discount": 0, "date": "2026-03-01T10:00:00"},
            )
            assert tx_mix.status_code in (200, 201), tx_mix.text
            tx_mix_id = int(tx_mix.json()["data"]["id"])
            q1_pids, q2_pids = [], []
            for idx in range(3):
                r1 = await client.post(
                    "/api/v1/payments",
                    headers=_v2_headers(csrf_token=csrf),
                    json={"patient_id": pat_mix, "expected_clinic_file_number": 3202, "amount": 1.01, "date": f"2026-03-0{5 + idx}T10:00:00"},
                )
                assert r1.status_code in (200, 201), r1.text
                q1_pids.append(int(r1.json()["data"]["id"]))
            assert _sum_postings(pg15_env["app_url"], tid, tx_mix_id) == Decimal("0.61")

            for idx in range(3):
                r2 = await client.post(
                    "/api/v1/payments",
                    headers=_v2_headers(csrf_token=csrf),
                    json={"patient_id": pat_mix, "expected_clinic_file_number": 3202, "amount": 1.01, "date": f"2026-04-0{5 + idx}T10:00:00"},
                )
                assert r2.status_code in (200, 201), r2.text
                q2_pids.append(int(r2.json()["data"]["id"]))
            assert _sum_postings(pg15_env["app_url"], tid, tx_mix_id) == Decimal("1.82")

            for exp_total in [Decimal("1.69"), Decimal("1.55"), Decimal("1.41")]:
                rf2 = await client.post(
                    "/api/v1/patient-adjustments/refund",
                    headers=_v2_headers(csrf_token=csrf),
                    json={"patient_id": pat_mix, "expected_clinic_file_number": 3202, "amount": 0.34, "date": "2026-04-10T10:00:00"},
                )
                assert rf2.status_code in (200, 201), rf2.text
                assert _sum_postings(pg15_env["app_url"], tid, tx_mix_id) == exp_total

            # During partial refunds on Q2, Q1 bucket must remain exact 0.61 (no re-rating or stolen cent).
            q1_after_q2_refs = _restricted_read(
                pg15_env["app_url"],
                tid,
                "SELECT COALESCE(SUM(delta_amount), 0) FROM doctor_commission_postings WHERE tenant_id = %s AND treatment_id = %s AND policy_ref = 'mix-20-q1'",
                (tid, tx_mix_id),
            )[0][0]
            assert Decimal(str(q1_after_q2_refs)) == Decimal("0.61")

            # Voiding all 3 Q2 payments drops patient net cash: 6.06 - 1.02 (refunded) - 3.03 (Q2 voided) = 2.01.
            # Q2 bucket closes to exact 0.00; Pass-2 excess reconciliation reduces Q1 from 3.03 to 2.01 (0.40 at 0.20).
            for pid in reversed(q2_pids):
                vq2 = await client.post(
                    f"/api/v1/payments/{pid}/void",
                    headers=_v2_headers(csrf_token=csrf),
                    json={"reason": "undo q2"},
                )
                assert vq2.status_code == 200, vq2.text
            assert _sum_active_allocs(pg15_env["app_url"], tid, tx_mix_id) == Decimal("2.01")
            assert _sum_postings(pg15_env["app_url"], tid, tx_mix_id) == Decimal("0.40")

            q2_bucket_sum = _restricted_read(
                pg15_env["app_url"],
                tid,
                "SELECT COALESCE(SUM(delta_amount), 0) FROM doctor_commission_postings WHERE tenant_id = %s AND treatment_id = %s AND policy_ref = 'mix-40-q2'",
                (tid, tx_mix_id),
            )[0][0]
            q1_bucket_sum = _restricted_read(
                pg15_env["app_url"],
                tid,
                "SELECT COALESCE(SUM(delta_amount), 0) FROM doctor_commission_postings WHERE tenant_id = %s AND treatment_id = %s AND policy_ref = 'mix-20-q1'",
                (tid, tx_mix_id),
            )[0][0]
            assert Decimal(str(q2_bucket_sum)) == Decimal("0.00")
            assert Decimal(str(q1_bucket_sum)) == Decimal("0.40")

            # Void Q1[0] (1.01) -> 1.00 active remaining, 0.20 commission at 0.20.
            vq1_0 = await client.post(
                f"/api/v1/payments/{q1_pids[0]}/void",
                headers=_v2_headers(csrf_token=csrf),
                json={"reason": "undo q1[0]"},
            )
            assert vq1_0.status_code == 200, vq1_0.text
            assert _sum_active_allocs(pg15_env["app_url"], tid, tx_mix_id) == Decimal("1.00")
            assert _sum_postings(pg15_env["app_url"], tid, tx_mix_id) == Decimal("0.20")

            # Voiding Q1[1] (1.01) when only 1.00 unspent cash remains is rejected with 409;
            # refunding the final 1.00 closes both active allocs and commission to exact 0.00.
            vq1_1 = await client.post(
                f"/api/v1/payments/{q1_pids[1]}/void",
                headers=_v2_headers(csrf_token=csrf),
                json={"reason": "undo q1[1]"},
            )
            assert vq1_1.status_code == 409, vq1_1.text
            assert vq1_1.json()["detail"]["code"] == "payment_void_exceeds_unspent_paid_balance"

            rf_final = await client.post(
                "/api/v1/patient-adjustments/refund",
                headers=_v2_headers(csrf_token=csrf),
                json={"patient_id": pat_mix, "expected_clinic_file_number": 3202, "amount": 1.00, "date": "2026-04-11T10:00:00"},
            )
            assert rf_final.status_code in (200, 201), rf_final.text
            assert _sum_active_allocs(pg15_env["app_url"], tid, tx_mix_id) == Decimal("0.00")
            assert _sum_postings(pg15_env["app_url"], tid, tx_mix_id) == Decimal("0.00")

            # Part C1: Cost-recovery-first single rate (lab=1500, P1=1000 -> 0, P2=1000 -> 150, P3=1000 -> 450).
            tx_cr1_id = _seed_treatment_with_status(pg15_env["system_url"], tenant_id=tid, patient_id=pat_cr1, doctor_id=doc_cr1, cost=Decimal("5000.00"), dt=datetime(2026, 3, 1, 10, 0))
            _seed_lab_order(pg15_env["system_url"], tenant_id=tid, patient_id=pat_cr1, treatment_id=tx_cr1_id, cost=Decimal("1500.00"))
            cr1_pids = []
            for idx, exp_comm in enumerate([Decimal("0.00"), Decimal("150.00"), Decimal("450.00")]):
                rc = await client.post(
                    "/api/v1/payments",
                    headers=_v2_headers(csrf_token=csrf),
                    json={"patient_id": pat_cr1, "expected_clinic_file_number": 3203, "amount": 1000, "date": f"2026-03-0{5 + idx}T10:00:00"},
                )
                assert rc.status_code in (200, 201), rc.text
                cr1_pids.append(int(rc.json()["data"]["id"]))
                assert _sum_postings(pg15_env["app_url"], tid, tx_cr1_id) == exp_comm

            for pid, exp_alloc, exp_comm in zip(cr1_pids, [Decimal("2000.00"), Decimal("1000.00"), Decimal("0.00")], [Decimal("150.00"), Decimal("0.00"), Decimal("0.00")]):
                vc = await client.post(f"/api/v1/payments/{pid}/void", headers=_v2_headers(csrf_token=csrf), json={"reason": "cr1 void"})
                assert vc.status_code == 200, vc.text
                assert _sum_active_allocs(pg15_env["app_url"], tid, tx_cr1_id) == exp_alloc
                assert _sum_postings(pg15_env["app_url"], tid, tx_cr1_id) == exp_comm

            # Part C2: Cost-recovery-first mixed rate (lab=1500; P1=1000 @0.20, P2=1000 @0.20, P3=1000 @0.40).
            # Void P2 claws back 500 @ 0.20 (-100) + 500 @ 0.40 (-200) -> 200 remaining; void P3 -> 0; void P1 -> 0.
            tx_crm_id = _seed_treatment_with_status(pg15_env["system_url"], tenant_id=tid, patient_id=pat_crm, doctor_id=doc_crm, cost=Decimal("5000.00"), dt=datetime(2026, 3, 1, 10, 0))
            _seed_lab_order(pg15_env["system_url"], tenant_id=tid, patient_id=pat_crm, treatment_id=tx_crm_id, cost=Decimal("1500.00"))
            crm_pids = []
            for p_date, exp_comm in [
                ("2026-03-05T10:00:00", Decimal("0.00")),
                ("2026-03-06T10:00:00", Decimal("100.00")),
                ("2026-04-05T10:00:00", Decimal("500.00")),
            ]:
                rm = await client.post(
                    "/api/v1/payments",
                    headers=_v2_headers(csrf_token=csrf),
                    json={"patient_id": pat_crm, "expected_clinic_file_number": 3204, "amount": 1000, "date": p_date},
                )
                assert rm.status_code in (200, 201), rm.text
                crm_pids.append(int(rm.json()["data"]["id"]))
                assert _sum_postings(pg15_env["app_url"], tid, tx_crm_id) == exp_comm

            for pid, exp_alloc, exp_comm in [
                (crm_pids[1], Decimal("2000.00"), Decimal("200.00")),
                (crm_pids[2], Decimal("1000.00"), Decimal("0.00")),
                (crm_pids[0], Decimal("0.00"), Decimal("0.00")),
            ]:
                vm = await client.post(f"/api/v1/payments/{pid}/void", headers=_v2_headers(csrf_token=csrf), json={"reason": "crm void"})
                assert vm.status_code == 200, vm.text
                assert _sum_active_allocs(pg15_env["app_url"], tid, tx_crm_id) == exp_alloc
                assert _sum_postings(pg15_env["app_url"], tid, tx_crm_id) == exp_comm

            # Verify zero residual on both buckets individually.
            for pref in ("crm-20-q1", "crm-40-q2"):
                bs = _restricted_read(
                    pg15_env["app_url"],
                    tid,
                    "SELECT COALESCE(SUM(delta_amount), 0) FROM doctor_commission_postings WHERE tenant_id = %s AND treatment_id = %s AND policy_ref = %s",
                    (tid, tx_crm_id, pref),
                )[0][0]
                assert Decimal(str(bs)) == Decimal("0.00")

            # Part C3: Unearned-only refund yields 0.00 clawback (never negative).
            tx_un_id = _seed_treatment_with_status(pg15_env["system_url"], tenant_id=tid, patient_id=pat_un, doctor_id=doc_un, cost=Decimal("5000.00"), dt=datetime(2026, 3, 1, 10, 0))
            _seed_lab_order(pg15_env["system_url"], tenant_id=tid, patient_id=pat_un, treatment_id=tx_un_id, cost=Decimal("1500.00"))
            assert (await client.post("/api/v1/payments", headers=_v2_headers(csrf_token=csrf), json={"patient_id": pat_un, "expected_clinic_file_number": 3205, "amount": 1000, "date": "2026-03-05T10:00:00"})).status_code in (200, 201)
            assert _sum_postings(pg15_env["app_url"], tid, tx_un_id) == Decimal("0.00")
            assert (await client.post("/api/v1/patient-adjustments/refund", headers=_v2_headers(csrf_token=csrf), json={"patient_id": pat_un, "expected_clinic_file_number": 3205, "amount": 500, "date": "2026-03-06T10:00:00"})).status_code in (200, 201)
            assert _sum_active_allocs(pg15_env["app_url"], tid, tx_un_id) == Decimal("500.00")
            assert _sum_postings(pg15_env["app_url"], tid, tx_un_id) == Decimal("0.00")

            # T-055 refunded principal no longer recovers cost. The next 1000
            # reaches break-even exactly, then 100 earns 30 at the policy rate.
            for day, amount, allocated, earned in (
                (7, 1000, "1500.00", "0.00"),
                (8, 100, "1600.00", "30.00"),
            ):
                payment = await client.post(
                    "/api/v1/payments", headers=_v2_headers(csrf_token=csrf),
                    json={"patient_id": pat_un, "expected_clinic_file_number": 3205,
                          "amount": amount, "date": f"2026-03-{day:02d}T10:00:00"},
                )
                assert payment.status_code in (200, 201), payment.text
                assert _sum_active_allocs(pg15_env["app_url"], tid, tx_un_id) == Decimal(allocated)
                assert _sum_postings(pg15_env["app_url"], tid, tx_un_id) == Decimal(earned)

            # Close only after all March receipts in parts B/C are recorded.
            # Part A still exercises all four corrections after closure.
            async with AsyncSessionLocal(context=RlsContext(tenant_id=tid)) as db:
                await CommissionService(db, tid).close_period("2026-03", notes="Pass-3 close")

            for ref_amt, exp_alloc, exp_comm in [
                (0.50, Decimal("2.53"), Decimal("0.76")),
                (0.51, Decimal("2.02"), Decimal("0.61")),
                (1.01, Decimal("1.01"), Decimal("0.30")),
                (1.01, Decimal("0.00"), Decimal("0.00")),
            ]:
                rf = await client.post(
                    "/api/v1/patient-adjustments/refund",
                    headers=_v2_headers(csrf_token=csrf),
                    json={"patient_id": pat_ref, "expected_clinic_file_number": 3201, "amount": ref_amt, "date": "2026-03-20T10:00:00"},
                )
                assert rf.status_code in (200, 201), rf.text
                assert _sum_active_allocs(pg15_env["app_url"], tid, tx_ref_id) == exp_alloc
                assert _sum_postings(pg15_env["app_url"], tid, tx_ref_id) == exp_comm

            march_sum = _restricted_read(
                pg15_env["app_url"],
                tid,
                "SELECT COALESCE(SUM(delta_amount), 0) FROM doctor_commission_postings WHERE tenant_id = %s AND treatment_id = %s AND posting_period = '2026-03'",
                (tid, tx_ref_id),
            )[0][0]
            april_sum = _restricted_read(
                pg15_env["app_url"],
                tid,
                "SELECT COALESCE(SUM(delta_amount), 0) FROM doctor_commission_postings WHERE tenant_id = %s AND treatment_id = %s AND posting_period = '2026-04'",
                (tid, tx_ref_id),
            )[0][0]
            assert Decimal(str(march_sum)) == Decimal("0.91")
            assert Decimal(str(april_sum)) == Decimal("-0.91")
        finally:
            await client.aclose()

    _run_async(_run())


# ---------------------------------------------------------------------------
# 15. Pass-4 model-switch regression (zero applicable cost): M3 30% -> M4 40%
#     gives 300 -> 700 (not 1100), FIFO 700 -> 400 -> 0, reverse 700 -> 300 -> 0,
#     partial refunds, M5 reverse switch + fractional cents + closed period
# ---------------------------------------------------------------------------
def test_p1_model_switch_zero_cost_void_refund_fractional_and_closed_period(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="p1_msw")
    tid, doc_a = clinic["tenant_id"], clinic["doctor_id"]
    doc_b = _seed_extra_doctor(pg15_env["system_url"], tid, "mswb")
    doc_c = _seed_extra_doctor(pg15_env["system_url"], tid, "mswc")
    doc_d = _seed_extra_doctor(pg15_env["system_url"], tid, "mswd")

    pat_fifo = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="MSW Fifo", clinic_file_number=3301)
    pat_rev = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="MSW Rev", clinic_file_number=3302)
    pat_ref = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="MSW Ref", clinic_file_number=3303)
    pat_m5 = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="MSW M5Frac", clinic_file_number=3304)
    pat_oth = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="MSW Other", clinic_file_number=3305)

    def _sum_by_model(tx_id: int, model_name: str) -> Decimal:
        val = _restricted_read(
            pg15_env["app_url"],
            tid,
            """
            SELECT COALESCE(SUM(delta_amount), 0)
            FROM doctor_commission_postings
            WHERE tenant_id = %s AND treatment_id = %s AND status = 'posted' AND model = %s
            """,
            (tid, tx_id, model_name),
        )[0][0]
        return Decimal(str(val))

    async def _run():
        from backend.database import AsyncSessionLocal, RlsContext
        from backend.services.commission_service import CommissionService

        client, csrf = await _login_client(clinic["admin_username"])
        try:
            for payload in [
                {"doctor_id": doc_a, "model": "earned_allocations", "rate": "0.30", "effective_from": "2026-01-01", "effective_to": "2026-03-31", "policy_ref": "ms-a-m3"},
                {"doctor_id": doc_a, "model": "earned_less_lab", "rate": "0.40", "effective_from": "2026-04-01", "policy_ref": "ms-a-m4"},
                {"doctor_id": doc_b, "model": "earned_allocations", "rate": "0.30", "effective_from": "2026-01-01", "effective_to": "2026-03-31", "policy_ref": "ms-b-m3"},
                {"doctor_id": doc_b, "model": "earned_less_lab", "rate": "0.40", "effective_from": "2026-04-01", "policy_ref": "ms-b-m4"},
                {"doctor_id": doc_c, "model": "earned_allocations", "rate": "0.30", "effective_from": "2026-01-01", "effective_to": "2026-03-31", "policy_ref": "ms-c-m3"},
                {"doctor_id": doc_c, "model": "earned_less_lab", "rate": "0.40", "effective_from": "2026-04-01", "policy_ref": "ms-c-m4"},
                {"doctor_id": doc_d, "model": "earned_less_lab_and_materials", "rate": "0.30", "effective_from": "2026-01-01", "effective_to": "2026-03-31", "policy_ref": "ms-d-m5"},
                {"doctor_id": doc_d, "model": "earned_allocations", "rate": "0.40", "effective_from": "2026-04-01", "policy_ref": "ms-d-m3"},
            ]:
                rp = await client.post("/api/v1/accounting/doctor-policies", json=payload)
                assert rp.status_code == 200, rp.text

            # Part A: FIFO void (300 -> 700 -> 400 -> 0).
            tx_a = await _post_dated_treatment(client, json={"patient_id": pat_fifo, "doctor_id": doc_a, "lab_choice": "in_clinic", "procedure": "Crown", "cost": 9000, "discount": 0, "date": "2026-03-01T10:00:00"})
            assert tx_a.status_code in (200, 201), tx_a.text
            tx_a_id = int(tx_a.json()["data"]["id"])

            p_a1 = await client.post("/api/v1/payments", headers=_v2_headers(csrf_token=csrf), json={"patient_id": pat_fifo, "expected_clinic_file_number": 3301, "amount": 1000, "date": "2026-03-05T10:00:00"})
            assert p_a1.status_code in (200, 201), p_a1.text
            assert _sum_postings(pg15_env["app_url"], tid, tx_a_id) == Decimal("300.00")

            p_a2 = await client.post("/api/v1/payments", headers=_v2_headers(csrf_token=csrf), json={"patient_id": pat_fifo, "expected_clinic_file_number": 3301, "amount": 1000, "date": "2026-04-05T10:00:00"})
            assert p_a2.status_code in (200, 201), p_a2.text
            assert _sum_postings(pg15_env["app_url"], tid, tx_a_id) == Decimal("700.00")
            assert _sum_by_model(tx_a_id, "earned_allocations") == Decimal("300.00")
            assert _sum_by_model(tx_a_id, "earned_less_lab") == Decimal("400.00")

            assert (await client.post(f"/api/v1/payments/{p_a1.json()['data']['id']}/void", headers=_v2_headers(csrf_token=csrf), json={"reason": "fifo 1"})).status_code == 200
            assert _sum_active_allocs(pg15_env["app_url"], tid, tx_a_id) == Decimal("1000.00")
            assert _sum_postings(pg15_env["app_url"], tid, tx_a_id) == Decimal("400.00")
            assert _sum_by_model(tx_a_id, "earned_allocations") == Decimal("0.00")
            assert _sum_by_model(tx_a_id, "earned_less_lab") == Decimal("400.00")

            assert (await client.post(f"/api/v1/payments/{p_a2.json()['data']['id']}/void", headers=_v2_headers(csrf_token=csrf), json={"reason": "fifo 2"})).status_code == 200
            assert _sum_active_allocs(pg15_env["app_url"], tid, tx_a_id) == Decimal("0.00")
            assert _sum_postings(pg15_env["app_url"], tid, tx_a_id) == Decimal("0.00")
            assert _sum_by_model(tx_a_id, "earned_allocations") == Decimal("0.00")
            assert _sum_by_model(tx_a_id, "earned_less_lab") == Decimal("0.00")

            # Part B: Reverse void (300 -> 700 -> 300 -> 0).
            tx_b = await _post_dated_treatment(client, json={"patient_id": pat_rev, "doctor_id": doc_b, "lab_choice": "in_clinic", "procedure": "Crown", "cost": 9000, "discount": 0, "date": "2026-03-01T10:00:00"})
            assert tx_b.status_code in (200, 201), tx_b.text
            tx_b_id = int(tx_b.json()["data"]["id"])
            p_b1 = await client.post("/api/v1/payments", headers=_v2_headers(csrf_token=csrf), json={"patient_id": pat_rev, "expected_clinic_file_number": 3302, "amount": 1000, "date": "2026-03-05T10:00:00"})
            p_b2 = await client.post("/api/v1/payments", headers=_v2_headers(csrf_token=csrf), json={"patient_id": pat_rev, "expected_clinic_file_number": 3302, "amount": 1000, "date": "2026-04-05T10:00:00"})
            assert p_b1.status_code in (200, 201) and p_b2.status_code in (200, 201)
            assert _sum_postings(pg15_env["app_url"], tid, tx_b_id) == Decimal("700.00")

            assert (await client.post(f"/api/v1/payments/{p_b2.json()['data']['id']}/void", headers=_v2_headers(csrf_token=csrf), json={"reason": "rev 1"})).status_code == 200
            assert _sum_active_allocs(pg15_env["app_url"], tid, tx_b_id) == Decimal("1000.00")
            assert _sum_postings(pg15_env["app_url"], tid, tx_b_id) == Decimal("300.00")
            assert _sum_by_model(tx_b_id, "earned_less_lab") == Decimal("0.00")
            assert _sum_by_model(tx_b_id, "earned_allocations") == Decimal("300.00")

            assert (await client.post(f"/api/v1/payments/{p_b1.json()['data']['id']}/void", headers=_v2_headers(csrf_token=csrf), json={"reason": "rev 2"})).status_code == 200
            assert _sum_active_allocs(pg15_env["app_url"], tid, tx_b_id) == Decimal("0.00")
            assert _sum_postings(pg15_env["app_url"], tid, tx_b_id) == Decimal("0.00")

            # Part C: Partial refunds at original rate/model (700 -> 580 -> 300 -> 0).
            tx_c = await _post_dated_treatment(client, json={"patient_id": pat_ref, "doctor_id": doc_c, "lab_choice": "in_clinic", "procedure": "Crown", "cost": 9000, "discount": 0, "date": "2026-03-01T10:00:00"})
            assert tx_c.status_code in (200, 201), tx_c.text
            tx_c_id = int(tx_c.json()["data"]["id"])
            assert (await client.post("/api/v1/payments", headers=_v2_headers(csrf_token=csrf), json={"patient_id": pat_ref, "expected_clinic_file_number": 3303, "amount": 1000, "date": "2026-03-05T10:00:00"})).status_code in (200, 201)
            assert (await client.post("/api/v1/payments", headers=_v2_headers(csrf_token=csrf), json={"patient_id": pat_ref, "expected_clinic_file_number": 3303, "amount": 1000, "date": "2026-04-05T10:00:00"})).status_code in (200, 201)
            assert _sum_postings(pg15_env["app_url"], tid, tx_c_id) == Decimal("700.00")

            for ref_amt, exp_total, exp_m3, exp_m4 in [
                (300, Decimal("580.00"), Decimal("300.00"), Decimal("280.00")),
                (700, Decimal("300.00"), Decimal("300.00"), Decimal("0.00")),
                (1000, Decimal("0.00"), Decimal("0.00"), Decimal("0.00")),
            ]:
                rf = await client.post("/api/v1/patient-adjustments/refund", headers=_v2_headers(csrf_token=csrf), json={"patient_id": pat_ref, "expected_clinic_file_number": 3303, "amount": ref_amt, "date": "2026-04-10T10:00:00"})
                assert rf.status_code in (200, 201), rf.text
                assert _sum_postings(pg15_env["app_url"], tid, tx_c_id) == exp_total
                assert _sum_by_model(tx_c_id, "earned_allocations") == exp_m3
                assert _sum_by_model(tx_c_id, "earned_less_lab") == exp_m4

            # Part D: Model 5 -> Model 3 reverse switch, fractional cents (3 x 1.01), closed period 2026-03,
            # unrelated treatment untouched at 30.00.
            tx_oth = await _post_dated_treatment(client, json={"patient_id": pat_oth, "doctor_id": doc_d, "lab_choice": "in_clinic", "procedure": "Crown", "cost": 100, "discount": 0, "date": "2026-03-01T10:00:00"})
            assert tx_oth.status_code in (200, 201), tx_oth.text
            tx_oth_id = int(tx_oth.json()["data"]["id"])
            assert (await client.post("/api/v1/payments", headers=_v2_headers(csrf_token=csrf), json={"patient_id": pat_oth, "expected_clinic_file_number": 3305, "amount": 100, "date": "2026-03-05T10:00:00"})).status_code in (200, 201)
            assert _sum_postings(pg15_env["app_url"], tid, tx_oth_id) == Decimal("30.00")

            tx_d = await _post_dated_treatment(client, json={"patient_id": pat_m5, "doctor_id": doc_d, "lab_choice": "in_clinic", "procedure": "Crown", "cost": 9000, "discount": 0, "date": "2026-03-01T10:00:00"})
            assert tx_d.status_code in (200, 201), tx_d.text
            tx_d_id = int(tx_d.json()["data"]["id"])

            m5_pids, m3_pids = [], []
            for idx in range(3):
                r = await client.post("/api/v1/payments", headers=_v2_headers(csrf_token=csrf), json={"patient_id": pat_m5, "expected_clinic_file_number": 3304, "amount": 1.01, "date": f"2026-03-0{5 + idx}T10:00:00"})
                assert r.status_code in (200, 201), r.text
                m5_pids.append(int(r.json()["data"]["id"]))
            assert _sum_by_model(tx_d_id, "earned_less_lab_and_materials") == Decimal("0.91")

            async with AsyncSessionLocal(context=RlsContext(tenant_id=tid)) as db:
                await CommissionService(db, tid).close_period("2026-03", notes="Pass-4 close")

            for idx in range(3):
                r = await client.post("/api/v1/payments", headers=_v2_headers(csrf_token=csrf), json={"patient_id": pat_m5, "expected_clinic_file_number": 3304, "amount": 1.01, "date": f"2026-04-0{5 + idx}T10:00:00"})
                assert r.status_code in (200, 201), r.text
                m3_pids.append(int(r.json()["data"]["id"]))
            assert _sum_by_model(tx_d_id, "earned_allocations") == Decimal("1.21")
            assert _sum_postings(pg15_env["app_url"], tid, tx_d_id) == Decimal("2.12")

            for pid in m5_pids:
                assert (await client.post(f"/api/v1/payments/{pid}/void", headers=_v2_headers(csrf_token=csrf), json={"reason": "m5 fifo"})).status_code == 200
            assert _sum_by_model(tx_d_id, "earned_less_lab_and_materials") == Decimal("0.00")
            assert _sum_by_model(tx_d_id, "earned_allocations") == Decimal("1.21")
            assert _sum_postings(pg15_env["app_url"], tid, tx_d_id) == Decimal("1.21")

            # March period rows must remain immutable at 0.91; M5 reversals post to an open period
            # (void_payment uses clinic_today) keeping original model and rate_snapshot 0.3000.
            mar_sum = _restricted_read(
                pg15_env["app_url"], tid,
                "SELECT COALESCE(SUM(delta_amount), 0) FROM doctor_commission_postings WHERE tenant_id = %s AND treatment_id = %s AND posting_period = '2026-03'",
                (tid, tx_d_id),
            )[0][0]
            assert Decimal(str(mar_sum)) == Decimal("0.91")
            m5_revs = _restricted_read(
                pg15_env["app_url"], tid,
                "SELECT posting_period, model, rate_snapshot::text FROM doctor_commission_postings WHERE tenant_id = %s AND treatment_id = %s AND basis_type = 'reversal' AND model = 'earned_less_lab_and_materials'",
                (tid, tx_d_id),
            )
            assert len(m5_revs) == 3
            assert all(
                r[0] != "2026-03" and r[0] >= "2026-04" and r[1] == "earned_less_lab_and_materials" and r[2] == "0.3000"
                for r in m5_revs
            ), m5_revs

            for pid in m3_pids:
                assert (await client.post(f"/api/v1/payments/{pid}/void", headers=_v2_headers(csrf_token=csrf), json={"reason": "m3 fifo"})).status_code == 200
            assert _sum_active_allocs(pg15_env["app_url"], tid, tx_d_id) == Decimal("0.00")
            assert _sum_postings(pg15_env["app_url"], tid, tx_d_id) == Decimal("0.00")
            assert _sum_postings(pg15_env["app_url"], tid, tx_oth_id) == Decimal("30.00")
        finally:
            await client.aclose()

    _run_async(_run())


# ---------------------------------------------------------------------------
# 16. Pass-4 regression: earlier missing-policy and held_for_review allocations
#     are never silently re-priced or double-counted by later posted slices
# ---------------------------------------------------------------------------
def test_p1_missing_and_held_policy_allocations_never_repriced(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="p1_no_rep")
    tid, doc_miss = clinic["tenant_id"], clinic["doctor_id"]
    doc_held = _seed_extra_doctor(pg15_env["system_url"], tid, "heldp4")
    pat_miss = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Missing Pol", clinic_file_number=3401)
    pat_held = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Held Pol", clinic_file_number=3402)

    async def _run():
        client, csrf = await _login_client(clinic["admin_username"])
        try:
            # Part A: Missing policy in March -> later 30% policy in April must NOT re-price March.
            assert (await client.post("/api/v1/accounting/doctor-policies", json={"doctor_id": doc_miss, "model": "earned_allocations", "rate": "0.30", "effective_from": "2026-04-01", "policy_ref": "miss-apr"})).status_code == 200
            tx_m = await _post_dated_treatment(client, json={"patient_id": pat_miss, "doctor_id": doc_miss, "lab_choice": "in_clinic", "procedure": "Crown", "cost": 9000, "discount": 0, "date": "2026-03-01T10:00:00"})
            assert tx_m.status_code in (200, 201), tx_m.text
            tx_m_id = int(tx_m.json()["data"]["id"])

            pm1 = await client.post("/api/v1/payments", headers=_v2_headers(csrf_token=csrf), json={"patient_id": pat_miss, "expected_clinic_file_number": 3401, "amount": 1000, "date": "2026-03-05T10:00:00"})
            assert pm1.status_code in (200, 201), pm1.text
            assert _sum_postings(pg15_env["app_url"], tid, tx_m_id) == Decimal("0.00")

            pm2 = await client.post("/api/v1/payments", headers=_v2_headers(csrf_token=csrf), json={"patient_id": pat_miss, "expected_clinic_file_number": 3401, "amount": 1000, "date": "2026-04-05T10:00:00"})
            assert pm2.status_code in (200, 201), pm2.text
            assert _sum_postings(pg15_env["app_url"], tid, tx_m_id) == Decimal("300.00")

            # Voiding April while March (unposted) remains active must close posted commission to exact 0.00.
            assert (await client.post(f"/api/v1/payments/{pm2.json()['data']['id']}/void", headers=_v2_headers(csrf_token=csrf), json={"reason": "undo apr"})).status_code == 200
            assert _sum_active_allocs(pg15_env["app_url"], tid, tx_m_id) == Decimal("1000.00")
            assert _sum_postings(pg15_env["app_url"], tid, tx_m_id) == Decimal("0.00")

            # Part B: Held post-departure allocation between posted slices is never re-priced or double-counted.
            assert (await client.post("/api/v1/accounting/doctor-policies", json={"doctor_id": doc_held, "model": "earned_allocations", "rate": "0.30", "effective_from": "2026-01-01", "effective_to": "2026-05-31", "policy_ref": "held-base", "doctor_departed_on": "2026-05-01"})).status_code == 200
            assert (await client.post("/api/v1/accounting/doctor-policies", json={"doctor_id": doc_held, "model": "earned_allocations", "rate": "0.30", "effective_from": "2026-06-01", "policy_ref": "held-base-2", "doctor_departed_on": "2026-05-01", "post_departure_policy_ref": "settle-exit"})).status_code == 200

            tx_h = await _post_dated_treatment(client, json={"patient_id": pat_held, "doctor_id": doc_held, "lab_choice": "in_clinic", "procedure": "Crown", "cost": 9000, "discount": 0, "date": "2026-02-01T10:00:00"})
            assert tx_h.status_code in (200, 201), tx_h.text
            tx_h_id = int(tx_h.json()["data"]["id"])

            ph1 = await client.post("/api/v1/payments", headers=_v2_headers(csrf_token=csrf), json={"patient_id": pat_held, "expected_clinic_file_number": 3402, "amount": 1000, "date": "2026-02-10T10:00:00"})
            assert ph1.status_code in (200, 201), ph1.text
            assert _sum_postings(pg15_env["app_url"], tid, tx_h_id) == Decimal("300.00")

            ph2 = await client.post("/api/v1/payments", headers=_v2_headers(csrf_token=csrf), json={"patient_id": pat_held, "expected_clinic_file_number": 3402, "amount": 1000, "date": "2026-05-10T10:00:00"})
            assert ph2.status_code in (200, 201), ph2.text
            assert _sum_postings(pg15_env["app_url"], tid, tx_h_id) == Decimal("300.00")
            assert _sum_postings(pg15_env["app_url"], tid, tx_h_id, status="held_for_review") == Decimal("0.00")

            ph3 = await client.post("/api/v1/payments", headers=_v2_headers(csrf_token=csrf), json={"patient_id": pat_held, "expected_clinic_file_number": 3402, "amount": 1000, "date": "2026-06-10T10:00:00"})
            assert ph3.status_code in (200, 201), ph3.text
            assert _sum_postings(pg15_env["app_url"], tid, tx_h_id) == Decimal("600.00")

            assert (await client.post(f"/api/v1/payments/{ph3.json()['data']['id']}/void", headers=_v2_headers(csrf_token=csrf), json={"reason": "undo jun"})).status_code == 200
            assert _sum_postings(pg15_env["app_url"], tid, tx_h_id) == Decimal("300.00")
            assert (await client.post(f"/api/v1/payments/{ph2.json()['data']['id']}/void", headers=_v2_headers(csrf_token=csrf), json={"reason": "undo may held"})).status_code == 200
            assert _sum_postings(pg15_env["app_url"], tid, tx_h_id) == Decimal("300.00")
            assert (await client.post(f"/api/v1/payments/{ph1.json()['data']['id']}/void", headers=_v2_headers(csrf_token=csrf), json={"reason": "undo feb"})).status_code == 200
            assert _sum_active_allocs(pg15_env["app_url"], tid, tx_h_id) == Decimal("0.00")
            assert _sum_postings(pg15_env["app_url"], tid, tx_h_id) == Decimal("0.00")
        finally:
            await client.aclose()

    _run_async(_run())


def test_http_monthly_dues_follow_posted_rate_and_exclude_patient_credit(pg15_env):
    """The configured percentage on the user must not replace the posted policy rate."""
    clinic = _seed_clinic(pg15_env["system_url"], tag="monthly_dues")
    tid, doctor = clinic["tenant_id"], clinic["doctor_id"]
    patient = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Monthly Dues", clinic_file_number=2001)

    async def verify():
        client, csrf = await _login_client(clinic["admin_username"])
        try:
            policy = await client.post("/api/v1/accounting/doctor-policies", json={
                "doctor_id": doctor, "model": "earned_allocations", "rate": "0.17",
                "effective_from": "2026-01-01", "policy_ref": "monthly-test",
            })
            assert policy.status_code == 200, policy.text
            tx = await _post_dated_treatment(client, json={
                "patient_id": patient, "doctor_id": doctor, "procedure": "Implant",
                "cost": 1000, "discount": 100, "date": "2026-06-01T10:00:00",
            })
            assert tx.status_code in (200, 201), tx.text
            pay = await client.post("/api/v1/payments",
                headers=_v2_headers(f"monthly-{uuid.uuid4().hex}", csrf_token=csrf),
                json={"patient_id": patient, "expected_clinic_file_number": 2001,
                      "amount": 1100, "date": "2026-06-02T10:00:00"})
            assert pay.status_code in (200, 201), pay.text
            ledger = await client.get("/api/v1/accounting/commission-postings",
                                      params={"posting_period": "2026-06", "doctor_id": doctor})
            assert ledger.status_code == 200, ledger.text
            posted = ledger.json()["data"]["postings"]
            assert [Decimal(str(r["delta_amount"])) for r in posted] == [Decimal("153.00")]
            for lower, upper, amount in [
                ("2026-06-01", "2026-06-30", "153.00"),
                ("2026-06-02", "2026-06-02", "153.00"),
                ("2026-06-03", "2026-06-30", "0.00"),
            ]:
                params = {"start_date": lower, "end_date": upper}
                async def read(route):
                    res = await client.get("/api/v1/accounting/" + route, params=params)
                    assert res.status_code == 200, res.text
                    return res.json()["data"]
                summary = await read("comprehensive-stats")
                detail = await read(f"doctor-details/{doctor}")
                revenue = await read("doctor-revenue")
                report = next(r for r in revenue["doctors"] if r["doctor_id"] == doctor)
                values = [summary["deductions"]["doctor_dues"]["total"],
                          detail["commission_amount"], report["commission_amount"]]
                assert [Decimal(str(v)) for v in values] == [Decimal(amount)] * 3
        finally:
            await client.aclose()

    _run_async(verify())


@pytest.mark.parametrize("case", ["T053", "T053-late", "T054", "T057"])
def test_hand_worked_commission_reports(pg15_env, case):
    """Check actual HTTP results against independent, hand-worked examples."""
    url = pg15_env["system_url"]
    clinic = _seed_clinic(url, tag=case.lower(), with_reception=case == "T053-late")
    tenant_id, doctor = clinic["tenant_id"], clinic["doctor_id"]
    second = _seed_extra_doctor(url, tenant_id, case)
    patient = _seed_patient(url, tenant_id=tenant_id, name=case, clinic_file_number=301)

    async def verify():
        client, csrf = await _login_client(clinic["admin_username"])

        async def post(path, payload):
            response = await client.post("/api/v1/" + path, json=payload, headers=_v2_headers(csrf_token=csrf))
            assert response.status_code in (200, 201), response.text
            return response.json()["data"]

        from backend.testing.simulation.t072_real_annual_harness import _ScopedTestClock

        def clock(day):
            return _ScopedTestClock(datetime.fromisoformat(day + "T10:00:00+00:00")).activate()

        async def treatment(owner, cost, day, target=patient):
            # TreatmentCreate uses server time. Verify the persisted date explicitly.
            with clock(day):
                result = await post("treatments", {
                    "patient_id": target, "doctor_id": owner, "cost": cost,
                    "procedure": "Implant",
                })
            assert result["date"].startswith(day)
            return result["id"]

        async def cash(amount, day, *, refund=False):
            with clock("2026-05-10" if case == "T053-late" else day):
                return await post("patient-adjustments/refund" if refund else "payments", {
                    "patient_id": patient, "doctor_id": doctor, "expected_clinic_file_number": 301,
                    "amount": amount, "date": day + "T11:00:00",
                })

        async def check_month(month, last_day, expected):
            response = await client.get("/api/v1/accounting/doctor-revenue", params={
                "start_date": month + "-01", "end_date": month + "-" + last_day,
            })
            assert response.status_code == 200, response.text
            rows = {r["doctor_id"]: Decimal(str(r["commission_amount"]))
                    for r in response.json()["data"]["doctors"]}
            assert (rows[doctor], rows[second]) == tuple(Decimal(str(v)) for v in expected)

        try:
            for owner in (doctor, second):
                await post("accounting/doctor-policies", {
                    "doctor_id": owner, "rate": "0.30", "effective_from": "2025-01-01",
                    "model": "earned_less_lab" if case == "T054" else "earned_allocations",
                    "policy_ref": f"{case}-{owner}",
                })
            if case in ("T053", "T053-late"):
                other = _seed_patient(url, tenant_id=tenant_id, name="Unpaid", clinic_file_number=302)
                await treatment(doctor, 1000, "2026-03-01")
                await treatment(doctor, 9000, "2026-03-01", other)
                future = await treatment(doctor, 4000, "2026-04-02")
                receipt = await cash(1500, "2026-03-02")
                await check_month("2026-03", "31", (300, 0))
                await check_month("2026-04", "30", (0, 0))
                assert _sum_active_allocs(pg15_env["app_url"], tenant_id, future) == Decimal("0")
                if case == "T053-late":
                    # No April earnings until a staff member allocates the remaining credit in May.
                    await post("accounting/period-locks/2026-03/close", {})
                    path = f"/api/v1/payments/{receipt['id']}/allocations"
                    payload = {"patient_id": patient, "expected_clinic_file_number": 301,
                               "treatment_id": future, "amount": "500.00"}
                    headers = _v2_headers(csrf_token=csrf, restore_epoch=0)
                    preview = f"/api/v1/payments/{receipt['id']}/allocation-options"
                    params = {"patient_id": patient}
                    denied, token = await _login_client(clinic["reception_username"])
                    try:
                        assert (await denied.get(preview, params=params)).status_code == 403
                        assert (await denied.post(path, headers=_v2_headers(csrf_token=token, restore_epoch=0),
                                                  json=payload)).status_code == 403
                    finally:
                        await denied.aclose()
                    foreign = _seed_clinic(url, tag="credit_other")
                    outsider, token = await _login_client(foreign["admin_username"])
                    try:
                        assert (await outsider.get(preview, params=params)).status_code == 404
                        assert (await outsider.post(path, headers=_v2_headers(csrf_token=token, restore_epoch=0),
                                                    json=payload)).status_code == 409
                    finally:
                        await outsider.aclose()
                    with clock("2026-05-11"):
                        choices = await client.get(preview, params=params)
                        assert choices.json()["data"] == {str(future): "500.00"}, choices.text
                        for change, code in [({"amount": "500.01"}, 422),
                                             ({"expected_clinic_file_number": 302}, 409)]:
                            rejected = await client.post(path, headers=_v2_headers(csrf_token=csrf, restore_epoch=0),
                                                         json={**payload, **change})
                            assert rejected.status_code == code, rejected.text
                        first = await client.post(path, headers=headers, json=payload)
                        assert first.status_code == 200, first.text
                        again = await client.post(path, headers=headers, json=payload)
                        assert again.status_code == 200 and again.json()["data"] == first.json()["data"]
                        conflict = await client.post(path, headers=headers, json={**payload, "amount": "300"})
                        assert conflict.status_code == 409
                        assert (await client.get(preview, params=params)).json()["data"] == {}
                        # A damaged stored reference must never be treated as a fresh allocation.
                        _system_exec(
                            url,
                            "UPDATE financial_intents SET result_ref = '{}'::json "
                            "WHERE tenant_id = %s AND operation = 'payment.allocate' AND idempotency_key = %s",
                            (tenant_id, headers["Idempotency-Key"]),
                        )
                        broken = await client.post(path, headers=headers, json=payload)
                        assert broken.status_code == 409
                        assert broken.json()["detail"]["code"] == "financial_intent_reconciliation_required"
                    await check_month("2026-03", "31", (300, 0))
                    await check_month("2026-04", "30", (0, 0))
                    await check_month("2026-05", "31", (150, 0))
                    assert _sum_active_allocs(pg15_env["app_url"], tenant_id, future) == Decimal("500")
            elif case == "T054":
                tx = await treatment(doctor, 10000, "2025-12-01")
                _seed_lab_order(url, tenant_id=tenant_id, patient_id=patient,
                                treatment_id=tx, cost=Decimal("2000"))
                await cash(4000, "2025-12-02")
                await check_month("2025-12", "31", (600, 0))
                await post("accounting/period-locks/2025-12/close", {})
                await cash(6000, "2026-01-02")
                await cash(1000, "2026-02-02", refund=True)
                await check_month("2025-12", "31", (600, 0))
                await check_month("2026-01", "31", (1800, 0))
                await check_month("2026-02", "28", (-300, 0))
                assert _sum_postings(pg15_env["app_url"], tenant_id, tx) == Decimal("2100")
            else:
                await treatment(doctor, 1000, "2026-05-01")
                await cash(1000, "2026-05-02")
                tx = await treatment(second, 4000, "2026-05-03")
                await cash(4000, "2026-05-04")
                await check_month("2026-05", "31", (300, 1200))
                assert _sum_active_allocs(pg15_env["app_url"], tenant_id, tx) == Decimal("4000")
        finally:
            await client.aclose()

    _run_async(verify())
