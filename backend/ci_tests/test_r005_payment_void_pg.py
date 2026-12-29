"""R-005 PG15 regression suite: auditable payment void, receipt/audit preservation,
installment restoration, current reporting, closed-period historical as-of isolation,
atomic v2 contract, replay, restore fence, concurrency, RBAC, and tenant isolation.

Uses real FastAPI, real auth (``POST /api/v1/auth/token``), CSRF,
``ENFORCE_V2_FINANCIAL_CONTRACT=1``, disposable PostgreSQL 15, restricted
``NOBYPASSRLS`` reads, and exact ``Decimal`` assertions.
"""

from __future__ import annotations

import asyncio
import os
import sys
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

os.environ["ENFORCE_V2_FINANCIAL_CONTRACT"] = "1"
os.environ.setdefault("ENVIRONMENT", "test")
os.environ.setdefault("RATE_LIMIT_MODE", "off")
os.environ.setdefault("ENABLE_IN_PROCESS_WORKERS", "false")
os.environ.setdefault("DB_SSL_MODE", "disable")
os.environ.setdefault("SECRET_KEY", "dentix-r005-void-regressions-secret-key-at-least-32")

from backend.ci_tests.test_phase0_red_regressions_pg import (
    SYNTH_PASSWORD,
    _get_password_hash,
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


@pytest.fixture(scope="module")
def pg15_env():
    """Fail-closed PostgreSQL 15 + restricted-role environment handle."""
    return _verify_pg15_and_roles()


def _seed_user(system_url: str, *, tenant_id: int, role: str, tag: str) -> dict[str, Any]:
    uname = f"{role[:3]}_{tag}_{uuid.uuid4().hex[:8]}"
    pw_hash = _get_password_hash()
    rows = _system_exec(
        system_url,
        """
        INSERT INTO users (
            tenant_id, username, email, hashed_password, full_name, role,
            failed_login_attempts, is_2fa_enabled,
            patient_visibility_mode, can_view_other_doctors_history,
            is_active, is_deleted, commission_percent, fixed_salary, per_appointment_fee
        ) VALUES (%s, %s, %s, %s, %s, %s, 0, FALSE, 'all_assigned', FALSE, TRUE, FALSE, 0, 0, 0)
        RETURNING id
        """,
        (tenant_id, uname, f"{uname}@test.invalid", pw_hash, f"R005 {role}", role),
        fetch=True,
    )
    return {"id": int(rows[0][0]), "username": uname, "password": SYNTH_PASSWORD}


def test_r005_void_preserves_receipt_audit_restores_installments_and_updates_all_current_reports(
    pg15_env,
):
    """Hand-worked arithmetic:
    - Treatment: 12,000.00
    - Installment plan: 3,000.00 down + 9 x 1,000.00
    - Collect: 3,000.00 (down) + 1,000.00 (reg[0]) + 1,000.00 (reg[1]) = 5,000.00
    - Void reg[1] (1,000.00): paid = 4,000.00, remaining = 8,000.00
    - Separate completed plan (2,000.00): collect 2,000.00 -> status='completed', void -> status='active'
    """
    clinic = _seed_clinic(pg15_env["system_url"], tag="r005_full", installments_enabled=True)
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    pat_id = _seed_patient(
        pg15_env["system_url"],
        tenant_id=tid,
        name="R005 Full Patient",
        clinic_file_number=511,
    )
    _seed_treatment(
        pg15_env["system_url"],
        tenant_id=tid,
        patient_id=pat_id,
        doctor_id=doc_id,
        procedure="Ortho Plan",
        cost=Decimal("12000.00"),
    )

    pat2_id = _seed_patient(
        pg15_env["system_url"],
        tenant_id=tid,
        name="R005 Reopen Patient",
        clinic_file_number=512,
    )
    _seed_treatment(
        pg15_env["system_url"],
        tenant_id=tid,
        patient_id=pat2_id,
        doctor_id=doc_id,
        procedure="Night Guard",
        cost=Decimal("2000.00"),
    )

    async def _run():
        client, csrf = await _login_client(clinic["admin_username"])
        try:
            plan_res = await client.post(
                "/api/v1/installments/plans",
                headers=_v2_headers(csrf_token=csrf),
                json={
                    "patient_id": pat_id,
                    "title": "Plan 12k",
                    "total_amount": "12000.00",
                    "down_payment": "3000.00",
                    "num_installments": 9,
                    "first_due_date": (date.today() + timedelta(days=30)).isoformat(),
                },
            )
            assert plan_res.status_code == 200, plan_res.text
            plan = plan_res.json()["data"]
            down_item = next(i for i in plan["items"] if i["is_down_payment"])
            regular = [i for i in plan["items"] if not i["is_down_payment"]]

            assert (
                await client.post(
                    f"/api/v1/installments/plans/{plan['id']}/collect",
                    headers=_v2_headers(csrf_token=csrf),
                    json={
                        "amount": "3000.00",
                        "allocations": [{"installment_item_id": down_item["id"], "amount": "3000.00"}],
                    },
                )
            ).status_code == 200
            assert (
                await client.post(
                    f"/api/v1/installments/plans/{plan['id']}/collect",
                    headers=_v2_headers(csrf_token=csrf),
                    json={
                        "amount": "1000.00",
                        "allocations": [{"installment_item_id": regular[0]["id"], "amount": "1000.00"}],
                    },
                )
            ).status_code == 200
            c_i2 = await client.post(
                f"/api/v1/installments/plans/{plan['id']}/collect",
                headers=_v2_headers(csrf_token=csrf),
                json={
                    "amount": "1000.00",
                    "allocations": [{"installment_item_id": regular[1]["id"], "amount": "1000.00"}],
                },
            )
            assert c_i2.status_code == 200, c_i2.text
            pay_id = int(c_i2.json()["data"]["payment_id"])

            # Hard DELETE remains blocked (409).
            del_res = await client.delete(
                f"/api/v1/payments/{pay_id}",
                headers={"X-CSRF-Token": csrf},
            )
            assert del_res.status_code == 409, del_res.text

            before_rcpt = _restricted_read(
                pg15_env["app_url"],
                tid,
                "SELECT receipt_number FROM payments WHERE tenant_id = %s AND id = %s",
                (tid, pay_id),
            )[0][0]

            void_res = await client.post(
                f"/api/v1/payments/{pay_id}/void",
                headers=_v2_headers(csrf_token=csrf),
                json={"reason": "Entered twice"},
            )
            assert void_res.status_code == 200, void_res.text
            void_body = void_res.json()["data"]
            assert void_body["is_voided"] is True
            assert void_body["receipt_number"] == before_rcpt
            assert void_body["void_reason"] == "Entered twice"
            assert void_body["voided_at"] is not None

            # Restricted DB proof: receipt preserved, allocation voided, audit logged.
            pay_row = _restricted_read(
                pg15_env["app_url"],
                tid,
                "SELECT receipt_number, is_voided, void_reason, voided_by_user_id FROM payments WHERE tenant_id = %s AND id = %s",
                (tid, pay_id),
            )
            assert pay_row == [(before_rcpt, True, "Entered twice", clinic["admin_id"])]

            alloc_rows = _restricted_read(
                pg15_env["app_url"],
                tid,
                "SELECT is_voided, void_reason FROM installment_payment_allocations WHERE tenant_id = %s AND payment_id = %s",
                (tid, pay_id),
            )
            assert alloc_rows == [(True, "Entered twice")]

            audit_rows = _restricted_read(
                pg15_env["app_url"],
                tid,
                "SELECT action, entity_type, entity_id FROM audit_logs WHERE tenant_id = %s AND entity_type = 'payment' AND entity_id = %s AND action = 'void'",
                (tid, pay_id),
            )
            assert len(audit_rows) == 1

            # Payment lists MUST preserve the voided receipt for audit visibility.
            payments_list = (await client.get("/api/v1/payments", params={"patient_id": pat_id})).json()["data"]
            voided_in_list = [p for p in payments_list if p["id"] == pay_id]
            assert len(voided_in_list) == 1
            assert voided_in_list[0]["receipt_number"] == before_rcpt
            assert voided_in_list[0]["is_voided"] is True
            assert voided_in_list[0]["void_reason"] == "Entered twice"

            pat_payments = (await client.get(f"/api/v1/patients/{pat_id}/payments")).json()["data"]
            voided_in_pat = [p for p in pat_payments if p["id"] == pay_id]
            assert len(voided_in_pat) == 1
            assert voided_in_pat[0]["receipt_number"] == before_rcpt
            assert voided_in_pat[0]["is_voided"] is True

            # Installment totals restored to 4,000.00 paid / 8,000.00 remaining.
            inst_after = (await client.get(f"/api/v1/installments/patients/{pat_id}")).json()["data"]["plans"][0]
            assert Decimal(str(inst_after["paid_amount"])) == Decimal("4000.00")
            assert Decimal(str(inst_after["remaining_amount"])) == Decimal("8000.00")

            # Invoice excludes voided payment from totals and payment line items.
            inv_data = (await client.get(f"/api/v1/patients/{pat_id}/invoice")).json()["data"]
            assert Decimal(str(inv_data["totals"]["paid_total"])) == Decimal("4000.00")
            assert Decimal(str(inv_data["totals"]["remaining_total"])) == Decimal("8000.00")
            assert all(int(p["id"]) != pay_id for p in inv_data["payments"])
            assert Decimal(str(sum(Decimal(str(p["amount"])) for p in inv_data["payments"]))) == Decimal("4000.00")

            # Current reporting views all agree on 4,000.00 paid / 8,000.00 remaining.
            dash = (await client.get("/api/v1/stats/dashboard")).json()["data"]
            assert Decimal(str(dash["total_received"])) == Decimal("4000.00")

            comp = (await client.get("/api/v1/accounting/comprehensive-stats")).json()["data"]["income"]
            assert Decimal(str(comp["total_collected"])) == Decimal("4000.00")
            assert Decimal(str(comp["outstanding"])) == Decimal("10000.00")  # 8,000 (pat1) + 2,000 (pat2)

            rep = (await client.get("/api/v1/accounting/patients-report", params={"patient_id": pat_id})).json()["data"]
            pat_row = next(r for r in rep["patients"] if r["patient_id"] == pat_id)
            assert Decimal(str(pat_row["total_paid"])) == Decimal("4000.00")
            assert Decimal(str(pat_row["outstanding_balance"])) == Decimal("8000.00")

            details = (await client.get(f"/api/v1/accounting/patient-report-details/{pat_id}")).json()["data"]
            assert Decimal(str(details["total_paid"])) == Decimal("4000.00")
            assert Decimal(str(details["outstanding_balance"])) == Decimal("8000.00")
            hist_void = [p for p in details["payment_history"] if p["id"] == pay_id]
            assert len(hist_void) == 1
            assert hist_void[0]["is_voided"] is True
            assert hist_void[0]["receipt_number"] == before_rcpt
            assert hist_void[0]["void_reason"] == "Entered twice"

            activity = (await client.get("/api/v1/accounting/activity", params={"types": "payment"})).json()["data"]
            assert activity["total_count"] == 3
            assert Decimal(str(activity["total_inflow"])) == Decimal("4000.00")
            act_void = [e for e in activity["events"] if e["source_id"] == pay_id]
            assert len(act_void) == 1
            assert act_void[0]["is_voided"] is True
            assert act_void[0]["receipt_number"] == before_rcpt
            assert act_void[0]["void_reason"] == "Entered twice"

            # Completed plan re-opens to 'active' when its payment is voided.
            plan2_res = await client.post(
                "/api/v1/installments/plans",
                headers=_v2_headers(csrf_token=csrf),
                json={
                    "patient_id": pat2_id,
                    "title": "Plan 2k",
                    "total_amount": "2000.00",
                    "down_payment": "0.00",
                    "num_installments": 1,
                    "first_due_date": (date.today() + timedelta(days=30)).isoformat(),
                },
            )
            assert plan2_res.status_code == 200, plan2_res.text
            plan2 = plan2_res.json()["data"]
            c2 = await client.post(
                f"/api/v1/installments/plans/{plan2['id']}/collect",
                headers=_v2_headers(csrf_token=csrf),
                json={
                    "amount": "2000.00",
                    "allocations": [{"installment_item_id": plan2["items"][0]["id"], "amount": "2000.00"}],
                },
            )
            assert c2.status_code == 200, c2.text
            pay2_id = int(c2.json()["data"]["payment_id"])
            status_before = _restricted_read(
                pg15_env["app_url"],
                tid,
                "SELECT status FROM installment_plans WHERE tenant_id = %s AND id = %s",
                (tid, plan2["id"]),
            )[0][0]
            assert status_before == "completed"

            v2 = await client.post(
                f"/api/v1/payments/{pay2_id}/void",
                headers=_v2_headers(csrf_token=csrf),
                json={"reason": "Plan reopen check"},
            )
            assert v2.status_code == 200, v2.text
            status_after = _restricted_read(
                pg15_env["app_url"],
                tid,
                "SELECT status FROM installment_plans WHERE tenant_id = %s AND id = %s",
                (tid, plan2["id"]),
            )[0][0]
            assert status_after == "active"
        finally:
            await client.aclose()

    _run_async(_run())


def test_r005_closed_period_historical_as_of_preserved_separately_from_current_reporting(pg15_env):
    """Closed-period historical as-of figures stay immutable when a receipt is voided *after* close,
    while receipts voided *before* close stay excluded, open past months drop to 0, and current
    as-of-now reports always reflect the void.
    """
    clinic = _seed_clinic(pg15_env["system_url"], tag="r005_closed")
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    p1 = _seed_patient(
        pg15_env["system_url"],
        tenant_id=tid,
        name="Closed Period Patient",
        clinic_file_number=521,
    )
    p_open = _seed_patient(
        pg15_env["system_url"],
        tenant_id=tid,
        name="Open Past Month Patient",
        clinic_file_number=522,
    )
    _seed_treatment(
        pg15_env["system_url"],
        tenant_id=tid,
        patient_id=p1,
        doctor_id=doc_id,
        cost=Decimal("1000.00"),
        dt=datetime(2026, 5, 10, 10, 0),
    )
    # P0 is voided BEFORE 2026-05 is closed -> excluded from 2026-05 as-of history.
    p0_pay = _seed_payment(
        pg15_env["system_url"],
        tenant_id=tid,
        patient_id=p1,
        doctor_id=doc_id,
        amount=Decimal("200.00"),
        receipt_number=10,
        dt=datetime(2026, 5, 12, 10, 0),
    )
    # Open past month (2026-06) treatment & payment (period NOT locked).
    _seed_treatment(
        pg15_env["system_url"],
        tenant_id=tid,
        patient_id=p_open,
        doctor_id=doc_id,
        cost=Decimal("500.00"),
        dt=datetime(2026, 6, 10, 10, 0),
    )

    async def _run():
        client, csrf = await _login_client(clinic["admin_username"])
        try:
            pol_res = await client.post(
                "/api/v1/accounting/doctor-policies",
                headers={"X-CSRF-Token": csrf},
                json={
                    "doctor_id": doc_id,
                    "model": "earned_allocations",
                    "rate": "0.30",
                    "effective_from": "2026-01-01",
                    "policy_ref": "r005-closed-pol",
                },
            )
            assert pol_res.status_code == 200, pol_res.text

            # Void P0 BEFORE period close.
            v_p0 = await client.post(
                f"/api/v1/payments/{p0_pay}/void",
                headers=_v2_headers(csrf_token=csrf),
                json={"reason": "voided before close"},
            )
            assert v_p0.status_code == 200, v_p0.text

            # Create P1 (1,000.00) in May 2026 via HTTP so commission posting is recorded in 2026-05.
            p1_res = await client.post(
                "/api/v1/payments",
                headers=_v2_headers(csrf_token=csrf),
                json={
                    "patient_id": p1,
                    "expected_clinic_file_number": 521,
                    "amount": 1000,
                    "date": "2026-05-15T10:00:00",
                },
            )
            assert p1_res.status_code in (200, 201), p1_res.text
            p1_pay = int(p1_res.json()["data"]["id"])

            # Create payment in unlocked June 2026.
            p_open_res = await client.post(
                "/api/v1/payments",
                headers=_v2_headers(csrf_token=csrf),
                json={
                    "patient_id": p_open,
                    "expected_clinic_file_number": 522,
                    "amount": 500,
                    "date": "2026-06-15T10:00:00",
                },
            )
            assert p_open_res.status_code in (200, 201), p_open_res.text
            p_open_pay = int(p_open_res.json()["data"]["id"])

            # Close May 2026 (June 2026 stays open).
            lock_res = await client.post(
                "/api/v1/accounting/period-locks/2026-05/close",
                headers={"X-CSRF-Token": csrf},
                json={"notes": "May 2026 close"},
            )
            assert lock_res.status_code == 200, lock_res.text
            # Small pause guarantees strict wall-clock ordering: P0.voided_at < closed_at < P1.voided_at.
            await asyncio.sleep(0.05)

            # Void P1 (closed period) and P_open (open past period) AFTER May close.
            v_p1 = await client.post(
                f"/api/v1/payments/{p1_pay}/void",
                headers=_v2_headers(csrf_token=csrf),
                json={"reason": "voided after close"},
            )
            assert v_p1.status_code == 200, v_p1.text

            v_open = await client.post(
                f"/api/v1/payments/{p_open_pay}/void",
                headers=_v2_headers(csrf_token=csrf),
                json={"reason": "open month void"},
            )
            assert v_open.status_code == 200, v_open.text

            # 1) Closed 2026-05 historical as-of figures preserve P1 (1,000.00) and exclude P0 (200.00).
            may_comp = (
                await client.get(
                    "/api/v1/accounting/comprehensive-stats",
                    params={"start_date": "2026-05-01", "end_date": "2026-05-31"},
                )
            ).json()["data"]["income"]
            assert Decimal(str(may_comp["total_collected"])) == Decimal("1000.00")
            # Current all-time outstanding on comprehensive-stats MUST reflect both voids (1000 + 500).
            assert Decimal(str(may_comp["outstanding"])) == Decimal("1500.00")

            may_rep = (
                await client.get(
                    "/api/v1/accounting/patients-report",
                    params={"start_date": "2026-05-01", "end_date": "2026-05-31", "patient_id": p1},
                )
            ).json()["data"]
            may_pat = next(r for r in may_rep["patients"] if r["patient_id"] == p1)
            assert Decimal(str(may_pat["total_paid"])) == Decimal("1000.00")
            assert Decimal(str(may_pat["outstanding_balance"])) == Decimal("0.00")
            assert Decimal(str(may_pat["all_time_outstanding"])) == Decimal("1000.00")
            assert Decimal(str(may_rep["summary"]["total_outstanding"])) == Decimal("1000.00")

            may_details = (
                await client.get(
                    f"/api/v1/accounting/patient-report-details/{p1}",
                    params={"start_date": "2026-05-01", "end_date": "2026-05-31"},
                )
            ).json()["data"]
            assert Decimal(str(may_details["total_paid"])) == Decimal("1000.00")

            may_act = (
                await client.get(
                    "/api/v1/accounting/activity",
                    params={"start_date": "2026-05-01", "end_date": "2026-05-31", "types": "payment"},
                )
            ).json()["data"]
            assert Decimal(str(may_act["total_inflow"])) == Decimal("1000.00")
            assert may_act["total_count"] == 2  # both P0 and P1 retained for audit

            # Commission postings: 2026-05 keeps +300.00; reversal -300.00 posts in open period.
            postings = (await client.get("/api/v1/accounting/commission-postings")).json()["data"]["postings"]
            may_postings = [p for p in postings if p["posting_period"] == "2026-05"]
            rev_postings = [p for p in postings if p["basis_type"] == "reversal"]
            assert sum((Decimal(str(p["delta_amount"])) for p in may_postings), Decimal("0.00")) == Decimal("300.00")
            assert any(
                p["posting_period"] != "2026-05" and Decimal(str(p["delta_amount"])) == Decimal("-300.00")
                for p in rev_postings
            )

            # 2) Open past month (2026-06) drops to 0.00.
            jun_comp = (
                await client.get(
                    "/api/v1/accounting/comprehensive-stats",
                    params={"start_date": "2026-06-01", "end_date": "2026-06-30"},
                )
            ).json()["data"]["income"]
            assert Decimal(str(jun_comp["total_collected"])) == Decimal("0.00")

            # 3) Current as-of-now reports reflect the voids (0.00 paid / 1,000.00 remaining for p1).
            inv = (await client.get(f"/api/v1/patients/{p1}/invoice")).json()["data"]["totals"]
            assert Decimal(str(inv["paid_total"])) == Decimal("0.00")
            assert Decimal(str(inv["remaining_total"])) == Decimal("1000.00")

            dash = (await client.get("/api/v1/stats/dashboard")).json()["data"]
            assert Decimal(str(dash["total_received"])) == Decimal("0.00")

            curr_details = (await client.get(f"/api/v1/accounting/patient-report-details/{p1}")).json()["data"]
            assert Decimal(str(curr_details["total_paid"])) == Decimal("0.00")
            assert Decimal(str(curr_details["outstanding_balance"])) == Decimal("1000.00")
        finally:
            await client.aclose()

    _run_async(_run())


def test_r005_atomic_v2_replay_restore_fence_concurrency_rbac_and_tenant_isolation(pg15_env):
    clinic_a = _seed_clinic(pg15_env["system_url"], tag="r005_sec_a", with_reception=True)
    clinic_b = _seed_clinic(pg15_env["system_url"], tag="r005_sec_b")
    tid_a, doc_a = clinic_a["tenant_id"], clinic_a["doctor_id"]
    acct_a = _seed_user(pg15_env["system_url"], tenant_id=tid_a, role="accountant", tag="r005")

    p_replay = _seed_patient(pg15_env["system_url"], tenant_id=tid_a, name="Replay Pat", clinic_file_number=531)
    p_epoch = _seed_patient(pg15_env["system_url"], tenant_id=tid_a, name="Epoch Pat", clinic_file_number=532)
    p_race = _seed_patient(pg15_env["system_url"], tenant_id=tid_a, name="Race Pat", clinic_file_number=533)
    p_ref = _seed_patient(pg15_env["system_url"], tenant_id=tid_a, name="Refund Race Pat", clinic_file_number=534)
    p_acct = _seed_patient(pg15_env["system_url"], tenant_id=tid_a, name="Acct Pat", clinic_file_number=535)

    for pid in (p_replay, p_epoch, p_race, p_ref, p_acct):
        _seed_treatment(pg15_env["system_url"], tenant_id=tid_a, patient_id=pid, doctor_id=doc_a, cost=Decimal("1000.00"))

    pay_replay = _seed_payment(pg15_env["system_url"], tenant_id=tid_a, patient_id=p_replay, doctor_id=doc_a, amount=Decimal("300.00"), receipt_number=1)
    pay_epoch = _seed_payment(pg15_env["system_url"], tenant_id=tid_a, patient_id=p_epoch, doctor_id=doc_a, amount=Decimal("300.00"), receipt_number=2)
    pay_race = _seed_payment(pg15_env["system_url"], tenant_id=tid_a, patient_id=p_race, doctor_id=doc_a, amount=Decimal("300.00"), receipt_number=3)
    pay_ref = _seed_payment(pg15_env["system_url"], tenant_id=tid_a, patient_id=p_ref, doctor_id=doc_a, amount=Decimal("500.00"), receipt_number=4)
    pay_acct = _seed_payment(pg15_env["system_url"], tenant_id=tid_a, patient_id=p_acct, doctor_id=doc_a, amount=Decimal("200.00"), receipt_number=5)

    async def _run():
        admin_a, csrf_a = await _login_client(clinic_a["admin_username"])
        admin_b, csrf_b = await _login_client(clinic_b["admin_username"])
        rec_a, csrf_rec = await _login_client(clinic_a["reception_username"])
        doc_cli, csrf_doc = await _login_client(clinic_a["doctor_username"])
        acct_cli, csrf_acct = await _login_client(acct_a["username"])
        try:
            # 1) Missing v2 contract -> 426, zero mutation.
            no_v2 = await admin_a.post(
                f"/api/v1/payments/{pay_replay}/void",
                headers={"X-CSRF-Token": csrf_a},
                json={"reason": "no contract"},
            )
            assert no_v2.status_code == 426, no_v2.text

            # 2) RBAC: receptionist & doctor -> 403, zero mutation.
            for label, cli, csrf_tok in (("receptionist", rec_a, csrf_rec), ("doctor", doc_cli, csrf_doc)):
                r_rbac = await cli.post(
                    f"/api/v1/payments/{pay_replay}/void",
                    headers=_v2_headers(csrf_token=csrf_tok),
                    json={"reason": f"{label} attempt"},
                )
                assert r_rbac.status_code == 403, f"{label} got {r_rbac.status_code}: {r_rbac.text}"

            # 3) Cross-tenant void -> 404, Tenant A payment unvoided.
            r_cross = await admin_b.post(
                f"/api/v1/payments/{pay_replay}/void",
                headers=_v2_headers(csrf_token=csrf_b),
                json={"reason": "cross tenant"},
            )
            assert r_cross.status_code == 404, r_cross.text
            assert _restricted_read(
                pg15_env["app_url"],
                tid_a,
                "SELECT is_voided FROM payments WHERE tenant_id = %s AND id = %s",
                (tid_a, pay_replay),
            ) == [(False,)]

            # 4) Accountant has PAYMENT_VOID -> 200.
            r_acct = await acct_cli.post(
                f"/api/v1/payments/{pay_acct}/void",
                headers=_v2_headers(csrf_token=csrf_acct),
                json={"reason": "accountant void"},
            )
            assert r_acct.status_code == 200, r_acct.text
            assert r_acct.json()["data"]["is_voided"] is True

            # 5) Safe replay (same key + same reason) & conflict (same key + different reason / new key).
            idem_key = f"r005-replay-{uuid.uuid4().hex[:10]}"
            v1 = await admin_a.post(
                f"/api/v1/payments/{pay_replay}/void",
                headers=_v2_headers(idem_key, csrf_token=csrf_a),
                json={"reason": "dup check"},
            )
            assert v1.status_code == 200, v1.text

            v_replay = await admin_a.post(
                f"/api/v1/payments/{pay_replay}/void",
                headers=_v2_headers(idem_key, csrf_token=csrf_a),
                json={"reason": "dup check"},
            )
            assert v_replay.status_code == 200, v_replay.text
            assert v_replay.json()["data"]["id"] == pay_replay
            assert v_replay.json()["data"]["is_voided"] is True

            v_conflict = await admin_a.post(
                f"/api/v1/payments/{pay_replay}/void",
                headers=_v2_headers(idem_key, csrf_token=csrf_a),
                json={"reason": "different reason"},
            )
            assert v_conflict.status_code == 409, v_conflict.text
            assert v_conflict.json()["detail"]["code"] == "financial_intent_payload_conflict"

            v_already = await admin_a.post(
                f"/api/v1/payments/{pay_replay}/void",
                headers=_v2_headers(csrf_token=csrf_a),
                json={"reason": "dup check"},
            )
            assert v_already.status_code == 409, v_already.text
            assert v_already.json()["detail"]["code"] == "payment_already_voided"

            # Exactly 1 void audit row and 1 completed intent for pay_replay.
            assert len(
                _restricted_read(
                    pg15_env["app_url"],
                    tid_a,
                    "SELECT id FROM audit_logs WHERE tenant_id = %s AND entity_type = 'payment' AND entity_id = %s AND action = 'void'",
                    (tid_a, pay_replay),
                )
            ) == 1
            assert _restricted_read(
                pg15_env["app_url"],
                tid_a,
                "SELECT status FROM financial_intents WHERE tenant_id = %s AND idempotency_key = %s",
                (tid_a, idem_key),
            ) == [("completed",)]

            # 6) Concurrent double-void -> exactly one 200 and one 409.
            barrier_double = asyncio.Barrier(2)

            async def _double_void(idx: int):
                cli, csrf_tok = await _login_client(clinic_a["admin_username"])
                try:
                    await barrier_double.wait()
                    return await cli.post(
                        f"/api/v1/payments/{pay_race}/void",
                        headers=_v2_headers(csrf_token=csrf_tok),
                        json={"reason": f"race-{idx}"},
                    )
                finally:
                    await cli.aclose()

            r_d1, r_d2 = await asyncio.gather(_double_void(1), _double_void(2))
            assert sorted([r_d1.status_code, r_d2.status_code]) == [200, 409], (
                f"Expected [200, 409], got [{r_d1.status_code}, {r_d2.status_code}]"
            )
            assert len(
                _restricted_read(
                    pg15_env["app_url"],
                    tid_a,
                    "SELECT id FROM audit_logs WHERE tenant_id = %s AND entity_type = 'payment' AND entity_id = %s AND action = 'void'",
                    (tid_a, pay_race),
                )
            ) == 1

            # 7) Concurrent void vs refund -> valid serial outcome, never negative net_paid.
            barrier_ref = asyncio.Barrier(2)

            async def _void_side():
                cli, csrf_tok = await _login_client(clinic_a["admin_username"])
                try:
                    await barrier_ref.wait()
                    return await cli.post(
                        f"/api/v1/payments/{pay_ref}/void",
                        headers=_v2_headers(csrf_token=csrf_tok),
                        json={"reason": "void-vs-refund"},
                    )
                finally:
                    await cli.aclose()

            async def _refund_side():
                cli, csrf_tok = await _login_client(clinic_a["admin_username"])
                try:
                    await barrier_ref.wait()
                    return await cli.post(
                        "/api/v1/patient-adjustments/refund",
                        headers=_v2_headers(csrf_token=csrf_tok),
                        json={
                            "patient_id": p_ref,
                            "expected_clinic_file_number": 534,
                            "amount": 500,
                        },
                    )
                finally:
                    await cli.aclose()

            rv, rr = await asyncio.gather(_void_side(), _refund_side())
            assert sorted([rv.status_code, rr.status_code]) in ([200, 409], [200, 400]), (
                f"Unexpected void-vs-refund statuses: void={rv.status_code} ({rv.text}), refund={rr.status_code} ({rr.text})"
            )
            inv_ref = (await admin_a.get(f"/api/v1/patients/{p_ref}/invoice")).json()["data"]["totals"]
            assert Decimal(str(inv_ref["paid_total"])) == Decimal("0.00")

            # 8) Restore epoch fence: tenant bumped to epoch=1 -> stale epoch=0 void rejected 409, zero mutation.
            _system_exec(pg15_env["system_url"], "UPDATE tenants SET restore_epoch = 1 WHERE id = %s", (tid_a,))
            r_stale = await admin_a.post(
                f"/api/v1/payments/{pay_epoch}/void",
                headers=_v2_headers(csrf_token=csrf_a, restore_epoch=0),
                json={"reason": "stale epoch"},
            )
            assert r_stale.status_code == 409, r_stale.text
            assert r_stale.json()["detail"]["code"] == "restore_epoch_mismatch"
            assert _restricted_read(
                pg15_env["app_url"],
                tid_a,
                "SELECT is_voided FROM payments WHERE tenant_id = %s AND id = %s",
                (tid_a, pay_epoch),
            ) == [(False,)]
        finally:
            await admin_a.aclose()
            await admin_b.aclose()
            await rec_a.aclose()
            await doc_cli.aclose()
            await acct_cli.aclose()

    _run_async(_run())
