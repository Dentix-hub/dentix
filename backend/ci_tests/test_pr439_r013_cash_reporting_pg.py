"""R-013 PG15 regression suite: cash reporting parity across live surfaces.

Covers:
- Voided payments excluded across Dashboard, 7-day chart, Metrics profitability,
  Metrics profitability trend, Finance Summary, Invoice, crud/reporting,
  crud/billing, and AccountingService.
- Active refunds deducted across all live cash surfaces; voided refunds excluded.
- Internal patient-to-patient credit transfers excluded from clinic-wide external
  collections even when one participant is archived/deleted, while per-patient
  invoice paid_total retains transfer deltas.
- Exact Decimal arithmetic & ROUND_HALF_UP serialization consistency.
- Closed historical period as-of isolation vs open period vs current balances
  with nonzero controls.
- Tenant business timezone consistency (Africa/Cairo UTC+3 DST boundary).
- Multi-tenant isolation and doctor visibility / RBAC enforcement.
- Original receipt and audit_logs preservation verified via restricted NOBYPASSRLS reads.
"""

from __future__ import annotations

import asyncio
import os
import sys
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

os.environ["ENFORCE_V2_FINANCIAL_CONTRACT"] = "1"
os.environ.setdefault("ENVIRONMENT", "test")
os.environ.setdefault("RATE_LIMIT_MODE", "off")
os.environ.setdefault("ENABLE_IN_PROCESS_WORKERS", "false")
os.environ.setdefault("DB_SSL_MODE", "disable")
os.environ.setdefault("SECRET_KEY", "dentix-r013-cash-regressions-secret-key-at-least-32")

from backend.ci_tests.test_phase0_red_regressions_pg import (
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


def _seed_extra_user(system_url: str, *, tenant_id: int, role: str, tag: str) -> dict:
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
        (tenant_id, uname, f"{uname}@test.invalid", pw_hash, f"R013 {role}", role),
        fetch=True,
    )
    return {"id": int(rows[0][0]), "username": uname}


def test_r013_cross_surface_void_refund_archived_transfer_and_rounding_parity(pg15_env):
    """Hand-worked Decimal arithmetic (all dated today UTC):
    - Patient A (active):
        treatment: 1000.00
        active payment 1: 100.35
        active payment 2: 200.40  (subtotal active payments = 300.75)
        voided payment:   600.00  (voided via real POST /void -> excluded from cash)
        active refund:     50.15  (via real POST /refund)
        voided refund:     25.00  (created + voided via DELETE -> excluded)
    - Patient C (active):
        active payment:   150.00
        transfer_out to A: 40.00  (internal transfer -> excluded from clinic cash)
    - Patient B (archived, is_deleted=True):
        transfer_out to A: 200.00 (transfer_in on A = 200.00 -> excluded from clinic cash)
    - Clinic external net cash = 300.75 + 150.00 - 50.15 = 400.60
    - Patient A individual invoice paid_total = 300.75 - 50.15 + 200.00 + 40.00 = 490.60
    """
    clinic = _seed_clinic(pg15_env["system_url"], tag="r013_parity")
    tid, admin_id, doc_id = clinic["tenant_id"], clinic["admin_id"], clinic["doctor_id"]

    p_a = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="R13 Active A", phone="1", clinic_file_number=1)
    p_b_arch = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="R13 Archived B", phone="2", clinic_file_number=2, is_deleted=True)
    p_c = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="R13 Active C", phone="3", clinic_file_number=3)
    _seed_treatment(pg15_env["system_url"], tenant_id=tid, patient_id=p_a, doctor_id=doc_id, cost=Decimal("1000.00"))
    _seed_payment(pg15_env["system_url"], tenant_id=tid, patient_id=p_a, doctor_id=doc_id, amount=Decimal("100.35"), receipt_number=1)
    _seed_payment(pg15_env["system_url"], tenant_id=tid, patient_id=p_a, doctor_id=doc_id, amount=Decimal("200.40"), receipt_number=2)
    pay_to_void = _seed_payment(pg15_env["system_url"], tenant_id=tid, patient_id=p_a, doctor_id=doc_id, amount=Decimal("600.00"), receipt_number=3)
    _seed_payment(pg15_env["system_url"], tenant_id=tid, patient_id=p_c, doctor_id=doc_id, amount=Decimal("150.00"), receipt_number=4)

    # Archived-participant paired internal transfer (200.00)
    grp_arch = f"g-r013-arch-{uuid.uuid4().hex[:8]}"
    _system_exec(
        pg15_env["system_url"],
        """
        INSERT INTO patient_account_adjustments (
            tenant_id, patient_id, counterparty_patient_id, transfer_group_id,
            adjustment_type, amount, date, created_by_user_id, is_voided, created_at
        )
        VALUES (%s, %s, %s, %s, 'transfer_out', 200.00, NOW(), %s, FALSE, NOW()),
               (%s, %s, %s, %s, 'transfer_in',  200.00, NOW(), %s, FALSE, NOW())
        """,
        (tid, p_b_arch, p_a, grp_arch, admin_id, tid, p_a, p_b_arch, grp_arch, admin_id),
    )

    today_utc = datetime.now(timezone.utc).date()
    today_iso = today_utc.isoformat()
    expected_clinic_cash = Decimal("400.60")
    expected_patient_a_paid = Decimal("490.60")

    async def _run():
        from backend.crud import billing as crud_billing
        from backend.crud import reporting as crud_reporting
        from backend.database import AsyncSessionLocal, RlsContext
        from backend.services.accounting_service import AccountingService

        client, csrf = await _login_client(clinic["admin_username"])
        try:
            # Void payment 600.00 via real API
            v_res = await client.post(
                f"/api/v1/payments/{pay_to_void}/void",
                headers=_v2_headers(csrf_token=csrf),
                json={"reason": "R013 duplicate"},
            )
            assert v_res.status_code == 200, v_res.text

            # Active refund 50.15 on Patient A
            ref_res = await client.post(
                "/api/v1/patient-adjustments/refund",
                headers=_v2_headers(csrf_token=csrf),
                json={"patient_id": p_a, "expected_clinic_file_number": 1, "amount": "50.15"},
            )
            assert ref_res.status_code == 200, ref_res.text

            # Voided refund 25.00 on Patient A
            ref_void_create = await client.post(
                "/api/v1/patient-adjustments/refund",
                headers=_v2_headers(csrf_token=csrf),
                json={"patient_id": p_a, "expected_clinic_file_number": 1, "amount": "25.00"},
            )
            assert ref_void_create.status_code == 200, ref_void_create.text
            ref_void_id = ref_void_create.json()["data"]["id"]
            ref_void_del = await client.delete(
                f"/api/v1/patient-adjustments/{ref_void_id}?reason=mistake",
                headers=_v2_headers(csrf_token=csrf),
            )
            assert ref_void_del.status_code == 200, ref_void_del.text

            # Active-to-active transfer 40.00 (Patient C -> Patient A)
            tr_res = await client.post(
                "/api/v1/patient-adjustments/transfer",
                headers=_v2_headers(csrf_token=csrf),
                json={
                    "source_patient_id": p_c,
                    "source_expected_clinic_file_number": 3,
                    "destination_patient_id": p_a,
                    "destination_expected_clinic_file_number": 1,
                    "amount": "40.00",
                },
            )
            assert tr_res.status_code == 200, tr_res.text

            dash = (await client.get("/api/v1/stats/dashboard")).json()["data"]
            fin_stats = (await client.get("/api/v1/stats/finance")).json()["data"]
            prof = (await client.get("/api/v1/metrics/profitability", params={"period": "30d"})).json()["data"]
            trend = (await client.get("/api/v1/metrics/profitability/trend", params={"period": "7d"})).json()["data"]
            comp = (
                await client.get(
                    "/api/v1/accounting/comprehensive-stats",
                    params={"start_date": today_iso, "end_date": today_iso},
                )
            ).json()["data"]
            inv_a = (await client.get(f"/api/v1/patients/{p_a}/invoice")).json()["data"]

            assert Decimal(str(dash["total_received"])) == expected_clinic_cash
            assert Decimal(str(dash["today_received"])) == expected_clinic_cash
            today_chart = next(d for d in dash["revenue_chart"] if d["name"] == today_iso)["revenue"]
            assert Decimal(str(today_chart)) == expected_clinic_cash
            assert Decimal(str(fin_stats["total_received"])) == expected_clinic_cash
            assert Decimal(str(fin_stats["today_received"])) == expected_clinic_cash
            assert Decimal(str(prof["revenue"])) == expected_clinic_cash
            today_trend = next(d for d in trend["timeline"] if d["date"] == today_iso)["revenue"]
            assert Decimal(str(today_trend)) == expected_clinic_cash
            assert Decimal(str(comp["cash_view"]["external_collections_net"])) == expected_clinic_cash
            assert Decimal(str(comp["income"]["total_collected"])) == expected_clinic_cash
            assert Decimal(str(inv_a["totals"]["paid_total"])) == expected_patient_a_paid

            # Direct crud/reporting, crud/billing, and AccountingService execution on live PG15
            async with AsyncSessionLocal(context=RlsContext(tenant_id=tid)) as db:
                rep_fin = await crud_reporting.get_financial_stats(
                    db, tid, timezone_name="UTC", business_date=today_utc
                )
                rep_dash = await crud_reporting.get_dashboard_stats(
                    db, tid, timezone_name="UTC", business_date=today_utc
                )
                bill_fin = await crud_billing.get_financial_stats(db, tid)
                bill_dash = await crud_billing.get_dashboard_stats(db, tid)
                acct = AccountingService(db, tid)
                start_m, end_m = acct.parse_date_range(today_iso, today_iso)
                acct_clinic_cash = await acct.get_total_collected(start_m, end_m)
                acct_pat_a = await acct.get_total_collected(start_m, end_m, patient_id=p_a)

            assert Decimal(str(rep_fin["total_received"])) == expected_clinic_cash
            assert Decimal(str(rep_fin["today_received"])) == expected_clinic_cash
            assert Decimal(str(next(d for d in rep_dash["revenue_chart"] if d["name"] == today_iso)["revenue"])) == expected_clinic_cash
            assert Decimal(str(bill_fin["total_received"])) == expected_clinic_cash
            assert Decimal(str(bill_fin["today_received"])) == expected_clinic_cash
            assert Decimal(str(next(d for d in bill_dash["revenue_chart"] if d["name"] == today_iso)["revenue"])) == expected_clinic_cash
            assert Decimal(str(acct_clinic_cash)) == expected_clinic_cash
            assert Decimal(str(acct_pat_a)) == expected_patient_a_paid
        finally:
            await client.aclose()

    _run_async(_run())

    # Restricted NOBYPASSRLS read proves original receipt & audit log are preserved intact.
    pay_row = _restricted_read(
        pg15_env["app_url"],
        tid,
        "SELECT receipt_number, is_voided, void_reason FROM payments WHERE tenant_id = %s AND id = %s",
        (tid, pay_to_void),
    )
    assert pay_row == [(3, True, "R013 duplicate")]
    audit_rows = _restricted_read(
        pg15_env["app_url"],
        tid,
        "SELECT action, entity_type, entity_id FROM audit_logs WHERE tenant_id = %s AND entity_type = 'payment' AND entity_id = %s AND action = 'void'",
        (tid, pay_to_void),
    )
    assert len(audit_rows) == 1


@pytest.mark.parametrize(
    "archived_role",
    ["source_transfer_out", "destination_transfer_in"],
)
def test_r013_t049_archived_transfer_participant_with_exact_1000_refund_chart_and_profitability(
    pg15_env, archived_role
):
    """T-049: archive either transfer participant; transfer adds zero external cash.

    Hand-worked Decimal arithmetic (all dated today UTC):
    - Source participant: payment 2500.00, refund 1000.00, internal transfer 500.00
    - Destination participant: other side of the paired internal transfer (500.00)
    - Transfer adds zero external cash in either direction, even with one side archived.
    - Exact refund 1000.00 is counted once in the dashboard chart and profitability:
      external net cash = 2500.00 - 1000.00 = 1500.00
    """
    clinic = _seed_clinic(
        pg15_env["system_url"], tag=f"r013_t049_{archived_role[:6]}", tz="UTC"
    )
    tid, doc_id = (
        clinic["tenant_id"],
        clinic["doctor_id"],
    )
    source = _seed_patient(
        pg15_env["system_url"],
        tenant_id=tid,
        name=f"R13 T049 Source {archived_role}",
        phone="31",
        clinic_file_number=31,
    )
    destination = _seed_patient(
        pg15_env["system_url"],
        tenant_id=tid,
        name=f"R13 T049 Dest {archived_role}",
        phone="32",
        clinic_file_number=32,
    )
    archived_patient = source if archived_role == "source_transfer_out" else destination
    _seed_payment(
        pg15_env["system_url"], tenant_id=tid, patient_id=source, doctor_id=doc_id,
        amount=Decimal("2500.00"), receipt_number=1,
    )
    today_utc = datetime.now(timezone.utc).date()
    today_iso = today_utc.isoformat()
    expected_external_cash = Decimal("1500.00")

    async def _run():
        from backend.crud import billing as crud_billing
        from backend.crud import reporting as crud_reporting
        from backend.database import AsyncSessionLocal, RlsContext

        client, csrf = await _login_client(clinic["admin_username"])
        try:
            transfer = await client.post(
                "/api/v1/patient-adjustments/transfer", headers=_v2_headers(csrf_token=csrf),
                json={"source_patient_id": source, "source_expected_clinic_file_number": 31,
                      "destination_patient_id": destination, "destination_expected_clinic_file_number": 32,
                      "amount": "500.00"},
            )
            assert transfer.status_code == 200, transfer.text
            ref_res = await client.post(
                "/api/v1/patient-adjustments/refund",
                headers=_v2_headers(csrf_token=csrf),
                json={
                    "patient_id": source,
                    "expected_clinic_file_number": 31,
                    "amount": "1000.00",
                },
            )
            assert ref_res.status_code == 200, ref_res.text

            archive_res = await client.delete(
                f"/api/v1/patients/{archived_patient}",
                headers=_v2_headers(csrf_token=csrf),
            )
            assert archive_res.status_code == 200, archive_res.text

            dash = (await client.get("/api/v1/stats/dashboard")).json()["data"]
            prof = (
                await client.get(
                    "/api/v1/metrics/profitability", params={"period": "30d"}
                )
            ).json()["data"]
            trend = (
                await client.get(
                    "/api/v1/metrics/profitability/trend", params={"period": "7d"}
                )
            ).json()["data"]
            comp = (
                await client.get(
                    "/api/v1/accounting/comprehensive-stats",
                    params={"start_date": today_iso, "end_date": today_iso},
                )
            ).json()["data"]

            assert Decimal(str(dash["total_received"])) == expected_external_cash
            assert Decimal(str(dash["today_received"])) == expected_external_cash
            today_chart = next(
                d for d in dash["revenue_chart"] if d["name"] == today_iso
            )["revenue"]
            assert Decimal(str(today_chart)) == expected_external_cash
            assert Decimal(str(prof["revenue"])) == expected_external_cash
            today_trend = next(
                d for d in trend["timeline"] if d["date"] == today_iso
            )["revenue"]
            assert Decimal(str(today_trend)) == expected_external_cash
            assert (
                Decimal(str(comp["cash_view"]["external_collections_net"]))
                == expected_external_cash
            )
            assert (
                Decimal(str(comp["income"]["total_collected"]))
                == expected_external_cash
            )

            async with AsyncSessionLocal(context=RlsContext(tenant_id=tid)) as db:
                rep_dash = await crud_reporting.get_dashboard_stats(
                    db, tid, timezone_name="UTC", business_date=today_utc
                )
                bill_dash = await crud_billing.get_dashboard_stats(db, tid)

            assert Decimal(str(rep_dash["total_received"])) == expected_external_cash
            assert (
                Decimal(
                    str(
                        next(
                            d
                            for d in rep_dash["revenue_chart"]
                            if d["name"] == today_iso
                        )["revenue"]
                    )
                )
                == expected_external_cash
            )
            assert Decimal(str(bill_dash["total_received"])) == expected_external_cash
            assert (
                Decimal(
                    str(
                        next(
                            d
                            for d in bill_dash["revenue_chart"]
                            if d["name"] == today_iso
                        )["revenue"]
                    )
                )
                == expected_external_cash
            )
        finally:
            await client.aclose()

    _run_async(_run())


def test_r013_open_vs_closed_period_as_of_vs_current_balances_with_nonzero_controls(pg15_env):
    """Hand-worked Decimal arithmetic:
    - Closed May 2026:
        P0 = 200.00 (voided BEFORE close -> excluded)
        P1 = 1000.00 (voided AFTER close -> preserved in May as-of)
        P2 = 150.00 (active nonzero control)
        => May as-of = 1000.00 + 150.00 = 1150.00
    - Open June 2026:
        P3 = 500.00 (voided -> excluded)
        P4 = 350.00 (active nonzero control)
        refund = 50.00 (active in June)
        => June open = 350.00 - 50.00 = 300.00
    - Current balances / Dashboard (all-time as-of-now):
        total_received = 150.00 + 350.00 - 50.00 = 450.00
        P1 invoice paid_total = 150.00
    """
    clinic = _seed_clinic(pg15_env["system_url"], tag="r013_open_closed")
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    p1 = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="R13 May P1", clinic_file_number=11)
    p_jun = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="R13 Jun P2", clinic_file_number=12)
    _seed_treatment(pg15_env["system_url"], tenant_id=tid, patient_id=p1, doctor_id=doc_id, cost=Decimal("1000.00"), dt=datetime(2026, 5, 10, 10, 0))
    _seed_treatment(pg15_env["system_url"], tenant_id=tid, patient_id=p_jun, doctor_id=doc_id, cost=Decimal("500.00"), dt=datetime(2026, 6, 10, 10, 0))

    p0_id = _seed_payment(pg15_env["system_url"], tenant_id=tid, patient_id=p1, doctor_id=doc_id, amount=Decimal("200.00"), receipt_number=1, dt=datetime(2026, 5, 11, 10, 0))
    p2_id = _seed_payment(pg15_env["system_url"], tenant_id=tid, patient_id=p1, doctor_id=doc_id, amount=Decimal("150.00"), receipt_number=2, dt=datetime(2026, 5, 12, 10, 0))
    assert p2_id > 0

    async def _run():
        client, csrf = await _login_client(clinic["admin_username"])
        try:
            pol = await client.post(
                "/api/v1/accounting/doctor-policies",
                headers={"X-CSRF-Token": csrf},
                json={
                    "doctor_id": doc_id,
                    "model": "earned_allocations",
                    "rate": "0.30",
                    "effective_from": "2026-01-01",
                    "policy_ref": "r013-oc-pol",
                },
            )
            assert pol.status_code == 200, pol.text

            # Void P0 before closing May
            assert (
                await client.post(
                    f"/api/v1/payments/{p0_id}/void",
                    headers=_v2_headers(csrf_token=csrf),
                    json={"reason": "before close"},
                )
            ).status_code == 200

            p1_res = await client.post(
                "/api/v1/payments",
                headers=_v2_headers(csrf_token=csrf),
                json={"patient_id": p1, "expected_clinic_file_number": 11, "amount": 1000, "date": "2026-05-15T10:00:00"},
            )
            assert p1_res.status_code in (200, 201), p1_res.text
            p1_pay = int(p1_res.json()["data"]["id"])

            p3_res = await client.post(
                "/api/v1/payments",
                headers=_v2_headers(csrf_token=csrf),
                json={"patient_id": p_jun, "expected_clinic_file_number": 12, "amount": 500, "date": "2026-06-15T10:00:00"},
            )
            assert p3_res.status_code in (200, 201), p3_res.text
            p3_pay = int(p3_res.json()["data"]["id"])

            p4_res = await client.post(
                "/api/v1/payments",
                headers=_v2_headers(csrf_token=csrf),
                json={"patient_id": p_jun, "expected_clinic_file_number": 12, "amount": 350, "date": "2026-06-16T10:00:00"},
            )
            assert p4_res.status_code in (200, 201), p4_res.text

            jun_ref = await client.post(
                "/api/v1/patient-adjustments/refund",
                headers=_v2_headers(csrf_token=csrf),
                json={"patient_id": p_jun, "expected_clinic_file_number": 12, "amount": "50.00", "date": "2026-06-17T10:00:00"},
            )
            assert jun_ref.status_code == 200, jun_ref.text

            lock_res = await client.post(
                "/api/v1/accounting/period-locks/2026-05/close",
                headers={"X-CSRF-Token": csrf},
                json={"notes": "Close May 2026"},
            )
            assert lock_res.status_code == 200, lock_res.text
            await asyncio.sleep(0.05)

            # Void P1 (closed May) and P3 (open June) after May close
            assert (
                await client.post(
                    f"/api/v1/payments/{p1_pay}/void",
                    headers=_v2_headers(csrf_token=csrf),
                    json={"reason": "after close"},
                )
            ).status_code == 200
            assert (
                await client.post(
                    f"/api/v1/payments/{p3_pay}/void",
                    headers=_v2_headers(csrf_token=csrf),
                    json={"reason": "open june void"},
                )
            ).status_code == 200

            may_comp = (
                await client.get(
                    "/api/v1/accounting/comprehensive-stats",
                    params={"start_date": "2026-05-01", "end_date": "2026-05-31"},
                )
            ).json()["data"]["cash_view"]
            may_trend = (
                await client.get(
                    "/api/v1/metrics/profitability/trend",
                    params={"start_date": "2026-05-01", "end_date": "2026-05-31"},
                )
            ).json()["data"]["timeline"]
            assert Decimal(str(may_comp["external_collections_net"])) == Decimal("1150.00")
            assert sum((Decimal(str(d["revenue"])) for d in may_trend), Decimal("0.00")) == Decimal("1150.00")

            jun_comp = (
                await client.get(
                    "/api/v1/accounting/comprehensive-stats",
                    params={"start_date": "2026-06-01", "end_date": "2026-06-30"},
                )
            ).json()["data"]["cash_view"]
            jun_trend = (
                await client.get(
                    "/api/v1/metrics/profitability/trend",
                    params={"start_date": "2026-06-01", "end_date": "2026-06-30"},
                )
            ).json()["data"]["timeline"]
            assert Decimal(str(jun_comp["external_collections_net"])) == Decimal("300.00")
            assert sum((Decimal(str(d["revenue"])) for d in jun_trend), Decimal("0.00")) == Decimal("300.00")

            dash = (await client.get("/api/v1/stats/dashboard")).json()["data"]
            inv_p1 = (await client.get(f"/api/v1/patients/{p1}/invoice")).json()["data"]["totals"]
            assert Decimal(str(dash["total_received"])) == Decimal("450.00")
            assert Decimal(str(inv_p1["paid_total"])) == Decimal("150.00")

            # Verify May commission postings remain immutable and reversal lands in open period.
            postings = (await client.get("/api/v1/accounting/commission-postings")).json()["data"]["postings"]
            may_total = sum(
                (Decimal(str(p["delta_amount"])) for p in postings if p["posting_period"] == "2026-05"),
                Decimal("0.00"),
            )
            assert may_total == Decimal("300.00")
            assert any(
                p["basis_type"] == "reversal" and p["posting_period"] != "2026-05"
                and Decimal(str(p["delta_amount"])) == Decimal("-300.00")
                for p in postings
            )
        finally:
            await client.aclose()

    _run_async(_run())


def test_r013_business_timezone_consistency_dashboard_chart_trend_and_billing(pg15_env):
    """Africa/Cairo (UTC+3 in August):
    - Payment 400.00 at 2026-08-17 21:30 UTC -> 2026-08-18 00:30 Cairo
    - Refund  100.00 at 2026-08-17 22:00 UTC -> 2026-08-18 01:00 Cairo
    - Payment 900.00 at 2026-08-18 21:30 UTC -> 2026-08-19 00:30 Cairo
    Expected: 2026-08-18 = 300.00, 2026-08-19 = 900.00.
    """
    clinic = _seed_clinic(pg15_env["system_url"], tag="r013_tz", tz="Africa/Cairo")
    tid, admin_id, doc_id = clinic["tenant_id"], clinic["admin_id"], clinic["doctor_id"]
    pat = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="R13 Cairo Pat", clinic_file_number=21)
    _seed_payment(
        pg15_env["system_url"], tenant_id=tid, patient_id=pat, doctor_id=doc_id,
        amount=Decimal("400.00"), receipt_number=1, dt=datetime(2026, 8, 17, 21, 30, 0),
    )
    _seed_payment(
        pg15_env["system_url"], tenant_id=tid, patient_id=pat, doctor_id=doc_id,
        amount=Decimal("900.00"), receipt_number=2, dt=datetime(2026, 8, 18, 21, 30, 0),
    )
    _system_exec(
        pg15_env["system_url"],
        """
        INSERT INTO patient_account_adjustments (
            tenant_id, patient_id, adjustment_type, amount, date, created_by_user_id, is_voided, created_at
        ) VALUES (%s, %s, 'refund', 100.00, %s, %s, FALSE, NOW())
        """,
        (tid, pat, datetime(2026, 8, 17, 22, 0, 0), admin_id),
    )

    async def _run():
        from backend.crud import reporting as crud_reporting
        from backend.database import AsyncSessionLocal, RlsContext

        client, _ = await _login_client(clinic["admin_username"])
        try:
            trend = (
                await client.get(
                    "/api/v1/metrics/profitability/trend",
                    params={"start_date": "2026-08-18", "end_date": "2026-08-19"},
                )
            ).json()["data"]["timeline"]
            by_day = {row["date"]: Decimal(str(row["revenue"])) for row in trend}
            assert by_day == {"2026-08-18": Decimal("300.00"), "2026-08-19": Decimal("900.00")}

            comp18 = (
                await client.get(
                    "/api/v1/accounting/comprehensive-stats",
                    params={"start_date": "2026-08-18", "end_date": "2026-08-18"},
                )
            ).json()["data"]["cash_view"]
            assert Decimal(str(comp18["external_collections_net"])) == Decimal("300.00")

            async with AsyncSessionLocal(context=RlsContext(tenant_id=tid)) as db:
                dash18 = await crud_reporting.get_dashboard_stats(
                    db, tid, timezone_name="Africa/Cairo", business_date=date(2026, 8, 18)
                )
            assert Decimal(str(dash18["today_received"])) == Decimal("300.00")
            assert Decimal(str(next(d for d in dash18["revenue_chart"] if d["name"] == "2026-08-18")["revenue"])) == Decimal("300.00")
        finally:
            await client.aclose()

    _run_async(_run())


def test_r013_tenant_isolation_and_doctor_visibility_rbac(pg15_env):
    """Cross-tenant isolation + doctor patient visibility + RBAC 403 on metrics."""
    clinic_a = _seed_clinic(pg15_env["system_url"], tag="r013_iso_a", with_reception=True)
    clinic_b = _seed_clinic(pg15_env["system_url"], tag="r013_iso_b")
    tid_a, admin_a, doc_a1 = clinic_a["tenant_id"], clinic_a["admin_id"], clinic_a["doctor_id"]
    tid_b, doc_b = clinic_b["tenant_id"], clinic_b["doctor_id"]
    doc_a2 = _seed_extra_user(pg15_env["system_url"], tenant_id=tid_a, role="doctor", tag="r013a2")
    # Restrict doc_a1 to own assigned patients only.
    _system_exec(
        pg15_env["system_url"],
        "UPDATE users SET can_view_other_doctors_history = FALSE WHERE id = %s",
        (doc_a1,),
    )

    pa1 = _seed_patient(pg15_env["system_url"], tenant_id=tid_a, name="A1 Pat", assigned_doctor_id=doc_a1, clinic_file_number=1)
    pa2 = _seed_patient(pg15_env["system_url"], tenant_id=tid_a, name="A2 Pat", assigned_doctor_id=doc_a2["id"], clinic_file_number=2)
    pa_arch = _seed_patient(pg15_env["system_url"], tenant_id=tid_a, name="A Arch", assigned_doctor_id=doc_a1, clinic_file_number=3, is_deleted=True)
    pb = _seed_patient(pg15_env["system_url"], tenant_id=tid_b, name="B Pat", assigned_doctor_id=doc_b, clinic_file_number=1)

    _seed_payment(pg15_env["system_url"], tenant_id=tid_a, patient_id=pa1, doctor_id=doc_a1, amount=Decimal("300.00"), receipt_number=1)
    _seed_payment(pg15_env["system_url"], tenant_id=tid_a, patient_id=pa1, doctor_id=doc_a1, amount=Decimal("100.00"), receipt_number=2, is_voided=True, void_reason="v")
    _seed_payment(pg15_env["system_url"], tenant_id=tid_a, patient_id=pa2, doctor_id=doc_a2["id"], amount=Decimal("500.00"), receipt_number=3)
    _seed_payment(pg15_env["system_url"], tenant_id=tid_b, patient_id=pb, doctor_id=doc_b, amount=Decimal("9999.00"), receipt_number=1)

    _system_exec(
        pg15_env["system_url"],
        """
        INSERT INTO patient_account_adjustments (
            tenant_id, patient_id, adjustment_type, amount, date, created_by_user_id, is_voided, created_at
        ) VALUES (%s, %s, 'refund', 50.00, NOW(), %s, FALSE, NOW())
        """,
        (tid_a, pa1, admin_a),
    )
    grp = f"g-r013-iso-{uuid.uuid4().hex[:8]}"
    _system_exec(
        pg15_env["system_url"],
        """
        INSERT INTO patient_account_adjustments (
            tenant_id, patient_id, counterparty_patient_id, transfer_group_id,
            adjustment_type, amount, date, created_by_user_id, is_voided, created_at
        )
        VALUES (%s, %s, %s, %s, 'transfer_out', 200.00, NOW(), %s, FALSE, NOW()),
               (%s, %s, %s, %s, 'transfer_in',  200.00, NOW(), %s, FALSE, NOW())
        """,
        (tid_a, pa_arch, pa1, grp, admin_a, tid_a, pa1, pa_arch, grp, admin_a),
    )

    today_iso = datetime.now(timezone.utc).date().isoformat()

    async def _run():
        adm_cli, _ = await _login_client(clinic_a["admin_username"])
        doc_cli, _ = await _login_client(clinic_a["doctor_username"])
        rec_cli, _ = await _login_client(clinic_a["reception_username"])
        try:
            # Admin A sees 300 - 50 + 500 = 750.00 (never Tenant B's 9999.00, never archived transfer 200.00).
            adm_dash = (await adm_cli.get("/api/v1/stats/dashboard")).json()["data"]
            adm_prof = (await adm_cli.get("/api/v1/metrics/profitability", params={"period": "30d"})).json()["data"]
            adm_comp = (
                await adm_cli.get(
                    "/api/v1/accounting/comprehensive-stats",
                    params={"start_date": today_iso, "end_date": today_iso},
                )
            ).json()["data"]["cash_view"]
            assert Decimal(str(adm_dash["total_received"])) == Decimal("750.00")
            assert Decimal(str(adm_prof["revenue"])) == Decimal("750.00")
            assert Decimal(str(adm_comp["external_collections_net"])) == Decimal("750.00")

            # Doctor A1 (scoped) sees only pa1: 300 - 50 = 250.00.
            doc_dash = (await doc_cli.get("/api/v1/stats/dashboard")).json()["data"]
            assert Decimal(str(doc_dash["total_received"])) == Decimal("250.00")
            assert Decimal(str(doc_dash["today_received"])) == Decimal("250.00")
            doc_today_chart = next(d for d in doc_dash["revenue_chart"] if d["name"] == today_iso)["revenue"]
            assert Decimal(str(doc_today_chart)) == Decimal("250.00")

            # RBAC: Doctor and Receptionist blocked from profitability metrics.
            assert (await doc_cli.get("/api/v1/metrics/profitability")).status_code == 403
            assert (await doc_cli.get("/api/v1/metrics/profitability/trend")).status_code == 403
            assert (await rec_cli.get("/api/v1/metrics/profitability")).status_code == 403
            assert (await rec_cli.get("/api/v1/metrics/profitability/trend")).status_code == 403
        finally:
            await adm_cli.aclose()
            await doc_cli.aclose()
            await rec_cli.aclose()

    _run_async(_run())


def test_r013_profitability_rolling_window_caps_future_dated_entries(pg15_env):
    """Hand-worked Decimal arithmetic for rolling /metrics/profitability?period=30d:
    - In-window positive controls (dated today UTC):
        Patient A: active payments 100.35 + 200.40 = 300.75; voided 600.00;
                   active refund 50.15; voided refund 25.00; archived transfer_in 200.00
        Patient C: active payment 150.00; transfer_out 40.00 to A
        => external net revenue = 300.75 + 150.00 - 50.15 = 400.60
        Manual expense (today): 80.00
        Lab payment (today):    60.00
        => total_costs = 140.00, net_profit = 260.60
    - Out-of-window PAST controls (now - 35 days, strictly < 30d lower bound):
        payment 700.00, refund 40.00, expense 90.00, lab payment 70.00 (all excluded)
    - Out-of-window FUTURE entries (now + 3 days, strictly > now upper bound):
        POST /api/v1/payments 125.00 on Patient A (must persist — acceptance rules unchanged!)
        POST /api/v1/patient-adjustments/refund 35.00 on Patient A
        POST /api/v1/expenses 210.00
        POST /api/v1/laboratories/{lab_id}/payments 175.00
        => /metrics/profitability?period=30d must remain 400.60 / 80.00 / 60.00 / 140.00 / 260.60
           (and 7d / 24h must also exclude all future-dated entries).
    """
    clinic = _seed_clinic(pg15_env["system_url"], tag="r013_future_cap", tz="UTC")
    tid, admin_id, doc_id = clinic["tenant_id"], clinic["admin_id"], clinic["doctor_id"]

    p_a = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="R13 Cap Active A", phone="1", clinic_file_number=1)
    p_b_arch = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="R13 Cap Archived B", phone="2", clinic_file_number=2, is_deleted=True)
    p_c = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="R13 Cap Active C", phone="3", clinic_file_number=3)
    _seed_treatment(pg15_env["system_url"], tenant_id=tid, patient_id=p_a, doctor_id=doc_id, cost=Decimal("1000.00"))
    _seed_payment(pg15_env["system_url"], tenant_id=tid, patient_id=p_a, doctor_id=doc_id, amount=Decimal("100.35"), receipt_number=1)
    _seed_payment(pg15_env["system_url"], tenant_id=tid, patient_id=p_a, doctor_id=doc_id, amount=Decimal("200.40"), receipt_number=2)
    pay_to_void = _seed_payment(pg15_env["system_url"], tenant_id=tid, patient_id=p_a, doctor_id=doc_id, amount=Decimal("600.00"), receipt_number=3)
    _seed_payment(pg15_env["system_url"], tenant_id=tid, patient_id=p_c, doctor_id=doc_id, amount=Decimal("150.00"), receipt_number=4)

    lab_id = int(
        _system_exec(
            pg15_env["system_url"],
            "INSERT INTO laboratories (tenant_id, name, is_active, created_at) VALUES (%s, 'Lab R013', TRUE, NOW()) RETURNING id",
            (tid,),
            fetch=True,
        )[0][0]
    )

    grp_arch = f"g-r013-cap-{uuid.uuid4().hex[:8]}"
    _system_exec(
        pg15_env["system_url"],
        """
        INSERT INTO patient_account_adjustments (
            tenant_id, patient_id, counterparty_patient_id, transfer_group_id,
            adjustment_type, amount, date, created_by_user_id, is_voided, created_at
        )
        VALUES (%s, %s, %s, %s, 'transfer_out', 200.00, NOW(), %s, FALSE, NOW()),
               (%s, %s, %s, %s, 'transfer_in',  200.00, NOW(), %s, FALSE, NOW())
        """,
        (tid, p_b_arch, p_a, grp_arch, admin_id, tid, p_a, p_b_arch, grp_arch, admin_id),
    )

    now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
    past_dt = now_utc - timedelta(days=35)
    future_dt = now_utc + timedelta(days=3)

    # Past out-of-window controls (>30d ago)
    _seed_payment(pg15_env["system_url"], tenant_id=tid, patient_id=p_a, doctor_id=doc_id, amount=Decimal("700.00"), receipt_number=5, dt=past_dt)
    _system_exec(
        pg15_env["system_url"],
        """
        INSERT INTO patient_account_adjustments (
            tenant_id, patient_id, adjustment_type, amount, date, created_by_user_id, is_voided, created_at
        ) VALUES (%s, %s, 'refund', 40.00, %s, %s, FALSE, %s)
        """,
        (tid, p_a, past_dt, admin_id, past_dt),
    )
    _system_exec(
        pg15_env["system_url"],
        "INSERT INTO expenses (tenant_id, item_name, cost, category, date) VALUES (%s, 'Past Exp', 90.00, 'Supplies', %s)",
        (tid, past_dt.date()),
    )
    _system_exec(
        pg15_env["system_url"],
        "INSERT INTO lab_payments (tenant_id, laboratory_id, amount, date) VALUES (%s, %s, 70.00, %s)",
        (tid, lab_id, past_dt),
    )

    future_pay_holder: dict[str, int] = {}

    async def _run():
        client, csrf = await _login_client(clinic["admin_username"])
        try:
            # Complete r013_cross_surface setup via real authenticated API calls
            assert (
                await client.post(
                    f"/api/v1/payments/{pay_to_void}/void",
                    headers=_v2_headers(csrf_token=csrf),
                    json={"reason": "R013 cap dup"},
                )
            ).status_code == 200
            assert (
                await client.post(
                    "/api/v1/patient-adjustments/refund",
                    headers=_v2_headers(csrf_token=csrf),
                    json={"patient_id": p_a, "expected_clinic_file_number": 1, "amount": "50.15"},
                )
            ).status_code == 200
            ref_void_create = await client.post(
                "/api/v1/patient-adjustments/refund",
                headers=_v2_headers(csrf_token=csrf),
                json={"patient_id": p_a, "expected_clinic_file_number": 1, "amount": "25.00"},
            )
            assert ref_void_create.status_code == 200
            assert (
                await client.delete(
                    f"/api/v1/patient-adjustments/{ref_void_create.json()['data']['id']}?reason=mistake",
                    headers=_v2_headers(csrf_token=csrf),
                )
            ).status_code == 200
            assert (
                await client.post(
                    "/api/v1/patient-adjustments/transfer",
                    headers=_v2_headers(csrf_token=csrf),
                    json={
                        "source_patient_id": p_c,
                        "source_expected_clinic_file_number": 3,
                        "destination_patient_id": p_a,
                        "destination_expected_clinic_file_number": 1,
                        "amount": "40.00",
                    },
                )
            ).status_code == 200

            # In-window positive controls for expenses and lab payments
            assert (
                await client.post(
                    "/api/v1/expenses",
                    headers=_v2_headers(csrf_token=csrf),
                    json={"item_name": "Today Exp", "cost": 80, "category": "Supplies", "date": now_utc.date().isoformat()},
                )
            ).status_code == 200
            assert (
                await client.post(
                    f"/api/v1/laboratories/{lab_id}/payments",
                    headers=_v2_headers(csrf_token=csrf),
                    json={"amount": 60, "date": now_utc.isoformat()},
                )
            ).status_code == 200

            # Baseline check before posting future-dated entries
            base_prof = (await client.get("/api/v1/metrics/profitability", params={"period": "30d"})).json()["data"]
            assert Decimal(str(base_prof["revenue"])) == Decimal("400.60")
            assert Decimal(str(base_prof["breakdown"]["expenses"])) == Decimal("80.00")
            assert Decimal(str(base_prof["breakdown"]["lab_costs"])) == Decimal("60.00")
            assert Decimal(str(base_prof["total_costs"])) == Decimal("140.00")
            assert Decimal(str(base_prof["net_profit"])) == Decimal("260.60")

            # Post future-dated entries (+3 days UTC) via real authenticated endpoints
            fut_pay = await client.post(
                "/api/v1/payments",
                headers=_v2_headers(csrf_token=csrf),
                json={
                    "patient_id": p_a,
                    "expected_clinic_file_number": 1,
                    "amount": 125,
                    "date": future_dt.isoformat(),
                },
            )
            assert fut_pay.status_code in (200, 201), fut_pay.text
            future_pay_holder["id"] = int(fut_pay.json()["data"]["id"])

            fut_ref = await client.post(
                "/api/v1/patient-adjustments/refund",
                headers=_v2_headers(csrf_token=csrf),
                json={
                    "patient_id": p_a,
                    "expected_clinic_file_number": 1,
                    "amount": "35.00",
                    "date": future_dt.isoformat(),
                },
            )
            assert fut_ref.status_code == 200, fut_ref.text

            fut_exp = await client.post(
                "/api/v1/expenses",
                headers=_v2_headers(csrf_token=csrf),
                json={
                    "item_name": "Future Exp",
                    "cost": 210,
                    "category": "Supplies",
                    "date": future_dt.date().isoformat(),
                },
            )
            assert fut_exp.status_code == 200, fut_exp.text

            fut_lab = await client.post(
                f"/api/v1/laboratories/{lab_id}/payments",
                headers=_v2_headers(csrf_token=csrf),
                json={"amount": 175, "date": future_dt.isoformat()},
            )
            assert fut_lab.status_code == 200, fut_lab.text

            # Rolling profitability windows must exclude ALL future-dated entries while keeping in-window controls
            for period_val in ("30d", "7d", "24h"):
                prof = (await client.get("/api/v1/metrics/profitability", params={"period": period_val})).json()["data"]
                failures = []
                if Decimal(str(prof["revenue"])) != Decimal("400.60"):
                    failures.append(f"revenue={prof['revenue']} (expected 400.60)")
                if Decimal(str(prof["breakdown"]["expenses"])) != Decimal("80.00"):
                    failures.append(f"expenses={prof['breakdown']['expenses']} (expected 80.00)")
                if Decimal(str(prof["breakdown"]["lab_costs"])) != Decimal("60.00"):
                    failures.append(f"lab_costs={prof['breakdown']['lab_costs']} (expected 60.00)")
                if Decimal(str(prof["total_costs"])) != Decimal("140.00"):
                    failures.append(f"total_costs={prof['total_costs']} (expected 140.00)")
                if Decimal(str(prof["net_profit"])) != Decimal("260.60"):
                    failures.append(f"net_profit={prof['net_profit']} (expected 260.60)")
                assert not failures, f"R-013 future-dated leak on period={period_val}: {failures}"
        finally:
            await client.aclose()

    _run_async(_run())

    # Confirm future-dated payment was genuinely persisted (payment acceptance rules untouched).
    persisted = _restricted_read(
        pg15_env["app_url"],
        tid,
        "SELECT amount FROM payments WHERE tenant_id = %s AND id = %s",
        (tid, future_pay_holder["id"]),
    )
    assert persisted == [(Decimal("125.00"),)]


class _FrozenDateTime(datetime):
    _now_utc: datetime = datetime(2026, 8, 18, 22, 30, tzinfo=timezone.utc)

    @classmethod
    def now(cls, tz=None):
        if tz is not None:
            return cls._now_utc.astimezone(tz)
        return cls._now_utc.replace(tzinfo=None)


@pytest.mark.parametrize(
    "case_id,tz_name,fixed_utc,period,expense_rows,expected_expenses",
    [
        # Exact Codex repro: Africa/Cairo at 2026-08-18 22:30 UTC (2026-08-19 01:30+03:00)
        (
            "cairo_codex_repro_only_aug19",
            "Africa/Cairo",
            datetime(2026, 8, 18, 22, 30, tzinfo=timezone.utc),
            "30d",
            [(date(2026, 8, 19), Decimal("25.00"))],
            Decimal("25.00"),
        ),
        # Exact UTC control for Codex repro: still 2026-08-18 UTC, so Aug 19 is future
        (
            "utc_codex_control_only_aug19",
            "UTC",
            datetime(2026, 8, 18, 22, 30, tzinfo=timezone.utc),
            "30d",
            [(date(2026, 8, 19), Decimal("25.00"))],
            Decimal("0.00"),
        ),
        # Cairo 30d lower + upper bounds: [2026-07-20, 2026-08-19]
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
        # UTC 30d lower + upper bounds: [2026-07-19, 2026-08-18]
        (
            "utc_aug_30d_control",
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
        # West of UTC: NY at 2026-08-19 02:30 UTC (2026-08-18 22:30-04:00), bounds [2026-07-19, 2026-08-18]
        (
            "new_york_west_of_utc_30d",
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
        # DST fall-back: NY at 2026-11-02 04:30 UTC (EST -05 -> 2026-11-01 23:30);
        # start 2026-10-26 04:30 UTC (EDT -04 -> 2026-10-26 00:30), bounds [2026-10-26, 2026-11-01]
        (
            "new_york_dst_fallback_7d",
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
def test_r013_profitability_expense_bounds_respect_tenant_timezone(
    pg15_env,
    monkeypatch,
    case_id,
    tz_name,
    fixed_utc,
    period,
    expense_rows,
    expected_expenses,
):
    from backend.routers import metrics as metrics_router

    class _CaseClock(_FrozenDateTime):
        _now_utc = fixed_utc

    monkeypatch.setattr(metrics_router, "datetime", _CaseClock)

    clinic = _seed_clinic(pg15_env["system_url"], tag=f"r013_{case_id[:10]}", tz=tz_name)
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    pat = _seed_patient(pg15_env["system_url"], tenant_id=tid, name=f"R13 TZ {case_id}", clinic_file_number=1)
    lab_id = int(
        _system_exec(
            pg15_env["system_url"],
            "INSERT INTO laboratories (tenant_id, name, is_active, created_at) VALUES (%s, 'Lab TZ', TRUE, NOW()) RETURNING id",
            (tid,),
            fetch=True,
        )[0][0]
    )

    for exp_date, exp_cost in expense_rows:
        _system_exec(
            pg15_env["system_url"],
            "INSERT INTO expenses (tenant_id, item_name, cost, category, date) VALUES (%s, %s, %s, 'Supplies', %s)",
            (tid, f"Exp {exp_date.isoformat()}", exp_cost, exp_date),
        )

    days = 7 if period == "7d" else 30
    start_utc_naive = (fixed_utc - timedelta(days=days)).replace(tzinfo=None)
    end_utc_naive = fixed_utc.replace(tzinfo=None)

    # Exact rolling UTC timestamp controls (must stay pinned to UTC instants regardless of tenant TZ)
    _seed_payment(
        pg15_env["system_url"], tenant_id=tid, patient_id=pat, doctor_id=doc_id,
        amount=Decimal("200.00"), receipt_number=1, dt=start_utc_naive,
    )
    _seed_payment(
        pg15_env["system_url"], tenant_id=tid, patient_id=pat, doctor_id=doc_id,
        amount=Decimal("88.00"), receipt_number=2, dt=start_utc_naive - timedelta(minutes=1),
    )
    _seed_payment(
        pg15_env["system_url"], tenant_id=tid, patient_id=pat, doctor_id=doc_id,
        amount=Decimal("99.00"), receipt_number=3, dt=end_utc_naive + timedelta(minutes=1),
    )
    _system_exec(
        pg15_env["system_url"],
        "INSERT INTO lab_payments (tenant_id, laboratory_id, amount, date) VALUES (%s, %s, 10.00, %s), (%s, %s, 77.00, %s)",
        (tid, lab_id, end_utc_naive, tid, lab_id, end_utc_naive + timedelta(minutes=1)),
    )

    async def _run():
        client, _ = await _login_client(clinic["admin_username"])
        try:
            res = await client.get("/api/v1/metrics/profitability", params={"period": period})
            assert res.status_code == 200, res.text
            data = res.json()["data"]
            assert Decimal(str(data["revenue"])) == Decimal("200.00"), f"{case_id}: {data}"
            assert Decimal(str(data["breakdown"]["lab_costs"])) == Decimal("10.00"), f"{case_id}: {data}"
            assert Decimal(str(data["breakdown"]["expenses"])) == expected_expenses, (
                f"{case_id}: expenses={data['breakdown']['expenses']} (expected {expected_expenses})"
            )
            assert Decimal(str(data["total_costs"])) == expected_expenses + Decimal("10.00")
            assert Decimal(str(data["net_profit"])) == Decimal("200.00") - (expected_expenses + Decimal("10.00"))
        finally:
            await client.aclose()

    _run_async(_run())


def test_closed_month_rejects_late_payment_preserves_replay_and_open_month(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="late_cash")
    tid = clinic["tenant_id"]
    patient = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Late Cash", clinic_file_number=92)

    async def verify():
        client, csrf = await _login_client(clinic["admin_username"])
        try:
            tz = await client.put("/api/v1/stats/timezone", json={"timezone": "Africa/Cairo"})
            assert tz.status_code == 200, tz.text
            path = "/api/v1/payments"
            body = {"patient_id": patient, "expected_clinic_file_number": 92,
                    "date": "2026-05-01T10:00:00Z", "amount": 1000}
            headers = _v2_headers(csrf_token=csrf)
            first = await client.post(path, headers=headers, json=body)
            assert first.status_code == 200, first.text
            closed = await client.post("/api/v1/accounting/period-locks/2026-05/close", json={})
            assert closed.status_code == 200, closed.text
            replay = await client.post(path, headers=headers, json=body)
            assert replay.status_code == 200, replay.text
            assert replay.json()["data"]["id"] == first.json()["data"]["id"]
            late_headers = _v2_headers(csrf_token=csrf)
            late_body = dict(body, amount=125, date="2026-04-30T21:00:00Z")
            late = await client.post(path, headers=late_headers, json=late_body)
            assert late.status_code == 409, late.text
            assert late.json()["detail"]["code"] == "payment_period_closed"
            assert late.json()["detail"]["period_month"] == "2026-05"
            rows = _restricted_read(pg15_env["app_url"], tid,
                "SELECT amount FROM payments WHERE tenant_id=%s AND patient_id=%s", (tid, patient))
            assert rows == [(Decimal("1000.00"),)]
            opened = await client.post(path, headers=_v2_headers(csrf_token=csrf),
                                       json=dict(late_body, date="2026-05-31T21:00:00Z"))
            assert opened.status_code == 200, opened.text
            assert opened.json()["data"]["receipt_number"] == first.json()["data"]["receipt_number"] + 1
            for month, end, amount in [("05", "31", "1000.00"), ("06", "30", "125.00")]:
                summary = await client.get("/api/v1/accounting/comprehensive-stats", params={
                    "start_date": "2026-" + month + "-01", "end_date": "2026-" + month + "-" + end})
                assert summary.status_code == 200, summary.text
                assert Decimal(str(summary.json()["data"]["cash_view"]["external_collections_net"])) == Decimal(amount)
        finally:
            await client.aclose()

    _run_async(verify())


def test_close_in_flight_blocks_payment_until_close_commits_or_rolls_back(pg15_env):
    """Observe the actual lock wait, then release the closer in both directions."""
    clinic = _seed_clinic(pg15_env["system_url"], tag="race_cash")
    tid = clinic["tenant_id"]
    patient = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Concurrent Cash", clinic_file_number=94)

    async def verify():
        from sqlalchemy import text
        from backend.database import AsyncSessionLocal, RlsContext
        from backend.services.commission_service import CommissionService

        client, csrf = await _login_client(clinic["admin_username"])
        try:
            for month, pending_commit in (("2026-03", True), ("2026-04", False)):
                headers = _v2_headers(csrf_token=csrf)
                async with AsyncSessionLocal(context=RlsContext(tenant_id=tid)) as closer:
                    await CommissionService(closer, tid).close_period(month, commit=False)
                    pending = asyncio.create_task(client.post(
                        "/api/v1/payments", headers=headers,
                        json={"patient_id": patient, "expected_clinic_file_number": 94,
                              "amount": 125, "date": month + "-12T10:00:00Z"},
                    ))
                    try:
                        async def wait_for_block():
                            while not pending.done():
                                if await closer.scalar(text("""
                                    SELECT EXISTS (
                                        SELECT 1 FROM pg_locks waiter
                                        WHERE waiter.locktype = 'advisory' AND NOT waiter.granted
                                        AND pg_backend_pid() = ANY(pg_blocking_pids(waiter.pid))
                                    )
                                """)):
                                    return
                                await asyncio.sleep(0.03)
                            raise AssertionError("Payment bypassed the pending close")
                        await asyncio.wait_for(wait_for_block(), timeout=12)
                        if pending_commit:
                            await closer.commit()
                        else:
                            await closer.rollback()
                    finally:
                        await closer.rollback()
                        response = await asyncio.wait_for(pending, timeout=15)
                if pending_commit:
                    assert response.status_code == 409, response.text
                    assert response.json()["detail"]["code"] == "payment_period_closed"
                    assert _restricted_read(pg15_env["app_url"], tid,
                        "SELECT id FROM financial_intents WHERE tenant_id=%s AND idempotency_key=%s",
                        (tid, headers["Idempotency-Key"])) == []
                else:
                    assert response.status_code == 200, response.text
            assert _restricted_read(pg15_env["app_url"], tid,
                "SELECT amount FROM payments WHERE tenant_id=%s AND patient_id=%s",
                (tid, patient)) == [(Decimal("125.00"),)]
        finally:
            await client.aclose()

    _run_async(verify())
