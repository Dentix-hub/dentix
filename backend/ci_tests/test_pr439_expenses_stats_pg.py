"""PR439 PG15 regression suite for GET /api/v1/expenses/stats.

Covers:
1. Two isolated tenants with nonzero controls, manual expenses (today/yesterday),
   lab payments, voided payments, refunds, and patient credit liabilities;
   hand-worked Decimal arithmetic and exact parity with GET /api/v1/stats/finance;
   NOBYPASSRLS restricted-role isolation check.
2. Authoritative tenant timezone and business_date boundaries using
   Pacific/Kiritimati (UTC+14) and Pacific/Honolulu (UTC-10) so their local
   business dates always differ by a full calendar day.
3. Doctor patient visibility scopes (assigned-only vs cross-doctor history),
   expense-only actors (fail closed 403 while /expenses remains 200),
   reports-only actors (fail closed 403 preserving EXPENSE_READ),
   unauthorized default roles (403), and unauthenticated requests (401).
"""

from __future__ import annotations

import json
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

os.environ["ENFORCE_V2_FINANCIAL_CONTRACT"] = "1"
os.environ.setdefault("ENVIRONMENT", "test")
os.environ.setdefault("RATE_LIMIT_MODE", "off")
os.environ.setdefault("ENABLE_IN_PROCESS_WORKERS", "false")
os.environ.setdefault("DB_SSL_MODE", "disable")
os.environ.setdefault("SECRET_KEY", "dentix-pr439-expstats-secret-key-at-least-32")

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
    _verify_pg15_and_roles,
)
from backend.utils.tenant_time import tenant_day_utc_bounds_naive, tenant_local_date


@pytest.fixture(scope="module")
def pg15_env():
    """Fail-closed PostgreSQL 15 + restricted-role environment handle."""
    return _verify_pg15_and_roles()


def _perms_v2(finance: str, reports: str) -> str:
    return json.dumps({"version": 2, "modules": {"finance": finance, "reports": reports}})


def _seed_extra_user(
    system_url: str,
    *,
    tenant_id: int,
    role: str,
    tag: str,
    permissions: str | None = None,
    can_view_other_doctors_history: bool = False,
) -> dict:
    uname = f"{role[:3]}_{tag}_{uuid.uuid4().hex[:8]}"
    pw_hash = _get_password_hash()
    rows = _system_exec(
        system_url,
        """
        INSERT INTO users (
            tenant_id, username, email, hashed_password, full_name, role, permissions,
            failed_login_attempts, is_2fa_enabled,
            patient_visibility_mode, can_view_other_doctors_history,
            is_active, is_deleted, commission_percent, fixed_salary, per_appointment_fee
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, 0, FALSE, 'all_assigned', %s, TRUE, FALSE, 0, 0, 0)
        RETURNING id
        """,
        (
            tenant_id,
            uname,
            f"{uname}@test.invalid",
            pw_hash,
            f"PR439 {role}",
            role,
            permissions,
            can_view_other_doctors_history,
        ),
        fetch=True,
    )
    return {"id": int(rows[0][0]), "username": uname}


def _seed_expense(
    system_url: str,
    *,
    tenant_id: int,
    item_name: str,
    cost: Decimal,
    expense_date,
    category: str = "Supplies",
    notes: str = "synthetic control",
) -> int:
    rows = _system_exec(
        system_url,
        """
        INSERT INTO expenses (tenant_id, item_name, cost, category, date, notes)
        VALUES (%s, %s, %s, %s, %s, %s)
        RETURNING id
        """,
        (tenant_id, item_name, cost, category, expense_date, notes),
        fetch=True,
    )
    return int(rows[0][0])


def _seed_lab(system_url: str, *, tenant_id: int, name: str) -> int:
    rows = _system_exec(
        system_url,
        """
        INSERT INTO laboratories (tenant_id, name, is_active, created_at)
        VALUES (%s, %s, TRUE, NOW())
        RETURNING id
        """,
        (tenant_id, name),
        fetch=True,
    )
    return int(rows[0][0])


def _seed_lab_payment(
    system_url: str,
    *,
    tenant_id: int,
    laboratory_id: int,
    amount: Decimal,
    dt: datetime,
) -> int:
    rows = _system_exec(
        system_url,
        """
        INSERT INTO lab_payments (tenant_id, laboratory_id, amount, date, method)
        VALUES (%s, %s, %s, %s, 'Cash')
        RETURNING id
        """,
        (tenant_id, laboratory_id, amount, dt),
        fetch=True,
    )
    return int(rows[0][0])


def _seed_lab_order(
    system_url: str,
    *,
    tenant_id: int,
    patient_id: int,
    laboratory_id: int,
    doctor_id: int,
    cost: Decimal,
    dt: datetime,
) -> int:
    rows = _system_exec(
        system_url,
        """
        INSERT INTO lab_orders (
            tenant_id, patient_id, laboratory_id, doctor_id, work_type,
            cost, price_to_patient, supplier_credit_amount, status,
            revision_count, order_date
        ) VALUES (%s, %s, %s, %s, 'Crown', %s, %s, 0.00, 'pending', 0, %s)
        RETURNING id
        """,
        (tenant_id, patient_id, laboratory_id, doctor_id, cost, cost, dt),
        fetch=True,
    )
    return int(rows[0][0])


def _assert_stats_decimal_eq(actual: dict, expected: dict[str, Decimal]) -> None:
    for field, exp in expected.items():
        assert field in actual, f"Missing field {field} in {actual}"
        assert Decimal(str(actual[field])) == exp, (
            f"Field {field}: expected {exp}, got {actual[field]}"
        )


def test_pr439_expenses_stats_two_tenants_nonzero_controls_and_finance_parity(pg15_env):
    """Hand-worked Decimal arithmetic (all dated on UTC business_date):
    Tenant A:
      - Patient A1:
          treatment: 1000.00, discount: 50.00 => net revenue = 950.00
          active payment: 400.25
          voided payment: 600.00 (excluded)
          active refund:   50.10 => net received = 350.15, debt = 599.85
      - Patient A2:
          treatment: 200.00, active payment: 300.00 => credit liability = 100.00
      - Manual expenses: today 120.50, yesterday 80.25 => total = 200.75, today = 120.50
      - Lab payment today: 75.00
      => total_revenue = 1150.00, today_revenue = 1150.00
      => total_received = 650.15, today_received = 650.15
      => outstanding = 599.85, gross_receivables = 599.85
      => patient_credit_liabilities = 100.00, net_position = 499.85
      => today_outstanding = 599.85
      => total_expenses = 200.75 + 75.00 = 275.75
      => today_expenses = 120.50 + 75.00 = 195.50
      => net_profit = 650.15 - 200.75 - 75.00 = 374.40

    Tenant B (distinct nonzero isolation control):
      - treatment = 9000.00, payment = 7000.00 => outstanding = 2000.00
      - manual expense today = 3333.00, lab payment today = 1111.00
      => total_expenses = 4444.00, today_expenses = 4444.00
      => net_profit = 7000.00 - 3333.00 - 1111.00 = 2556.00
    """
    clinic_a = _seed_clinic(pg15_env["system_url"], tag="expstats_a", tz="UTC")
    clinic_b = _seed_clinic(pg15_env["system_url"], tag="expstats_b", tz="UTC")
    tid_a, admin_a, doc_a = clinic_a["tenant_id"], clinic_a["admin_id"], clinic_a["doctor_id"]
    tid_b, doc_b = clinic_b["tenant_id"], clinic_b["doctor_id"]

    biz_date = tenant_local_date("UTC")
    utc_start, _ = tenant_day_utc_bounds_naive("UTC", local_date=biz_date)
    today_dt = utc_start + timedelta(hours=12)

    pa1 = _seed_patient(pg15_env["system_url"], tenant_id=tid_a, name="A1", clinic_file_number=1)
    pa2 = _seed_patient(pg15_env["system_url"], tenant_id=tid_a, name="A2", clinic_file_number=2)
    _seed_treatment(
        pg15_env["system_url"],
        tenant_id=tid_a,
        patient_id=pa1,
        doctor_id=doc_a,
        cost=Decimal("1000.00"),
        discount=Decimal("50.00"),
        dt=today_dt,
    )
    _seed_payment(
        pg15_env["system_url"],
        tenant_id=tid_a,
        patient_id=pa1,
        doctor_id=doc_a,
        amount=Decimal("400.25"),
        receipt_number=1,
        dt=today_dt,
    )
    _seed_payment(
        pg15_env["system_url"],
        tenant_id=tid_a,
        patient_id=pa1,
        doctor_id=doc_a,
        amount=Decimal("600.00"),
        receipt_number=2,
        is_voided=True,
        void_reason="voided control",
        dt=today_dt,
    )
    _system_exec(
        pg15_env["system_url"],
        """
        INSERT INTO patient_account_adjustments (
            tenant_id, patient_id, adjustment_type, amount, date, created_by_user_id, is_voided, created_at
        ) VALUES (%s, %s, 'refund', 50.10, %s, %s, FALSE, %s)
        """,
        (tid_a, pa1, today_dt, admin_a, today_dt),
    )
    _seed_treatment(
        pg15_env["system_url"],
        tenant_id=tid_a,
        patient_id=pa2,
        doctor_id=doc_a,
        cost=Decimal("200.00"),
        dt=today_dt,
    )
    _seed_payment(
        pg15_env["system_url"],
        tenant_id=tid_a,
        patient_id=pa2,
        doctor_id=doc_a,
        amount=Decimal("300.00"),
        receipt_number=3,
        dt=today_dt,
    )
    exp_a_today = _seed_expense(
        pg15_env["system_url"],
        tenant_id=tid_a,
        item_name="A Gloves Today",
        cost=Decimal("120.50"),
        expense_date=biz_date,
    )
    exp_a_prev = _seed_expense(
        pg15_env["system_url"],
        tenant_id=tid_a,
        item_name="A Rent Yesterday",
        cost=Decimal("80.25"),
        expense_date=biz_date - timedelta(days=1),
    )
    lab_a = _seed_lab(pg15_env["system_url"], tenant_id=tid_a, name="Lab A")
    _seed_lab_payment(
        pg15_env["system_url"],
        tenant_id=tid_a,
        laboratory_id=lab_a,
        amount=Decimal("75.00"),
        dt=today_dt,
    )

    pb = _seed_patient(pg15_env["system_url"], tenant_id=tid_b, name="B1", clinic_file_number=1)
    _seed_treatment(
        pg15_env["system_url"],
        tenant_id=tid_b,
        patient_id=pb,
        doctor_id=doc_b,
        cost=Decimal("9000.00"),
        dt=today_dt,
    )
    _seed_payment(
        pg15_env["system_url"],
        tenant_id=tid_b,
        patient_id=pb,
        doctor_id=doc_b,
        amount=Decimal("7000.00"),
        receipt_number=1,
        dt=today_dt,
    )
    exp_b_today = _seed_expense(
        pg15_env["system_url"],
        tenant_id=tid_b,
        item_name="B Equipment",
        cost=Decimal("3333.00"),
        expense_date=biz_date,
    )
    lab_b = _seed_lab(pg15_env["system_url"], tenant_id=tid_b, name="Lab B")
    _seed_lab_payment(
        pg15_env["system_url"],
        tenant_id=tid_b,
        laboratory_id=lab_b,
        amount=Decimal("1111.00"),
        dt=today_dt,
    )

    acct_a = _seed_extra_user(pg15_env["system_url"], tenant_id=tid_a, role="accountant", tag="expa")
    mgr_a = _seed_extra_user(pg15_env["system_url"], tenant_id=tid_a, role="manager", tag="expa")

    expected_a = {
        "total_revenue": Decimal("1150.00"),
        "today_revenue": Decimal("1150.00"),
        "total_received": Decimal("650.15"),
        "today_received": Decimal("650.15"),
        "outstanding": Decimal("599.85"),
        "gross_receivables": Decimal("599.85"),
        "patient_credit_liabilities": Decimal("100.00"),
        "net_position": Decimal("499.85"),
        "today_outstanding": Decimal("599.85"),
        "total_expenses": Decimal("275.75"),
        "today_expenses": Decimal("195.50"),
        "net_profit": Decimal("374.40"),
        "monthly_revenue": Decimal("0.00"),
    }
    expected_b = {
        "total_revenue": Decimal("9000.00"),
        "today_revenue": Decimal("9000.00"),
        "total_received": Decimal("7000.00"),
        "today_received": Decimal("7000.00"),
        "outstanding": Decimal("2000.00"),
        "gross_receivables": Decimal("2000.00"),
        "patient_credit_liabilities": Decimal("0.00"),
        "net_position": Decimal("2000.00"),
        "today_outstanding": Decimal("2000.00"),
        "total_expenses": Decimal("4444.00"),
        "today_expenses": Decimal("4444.00"),
        "net_profit": Decimal("2556.00"),
        "monthly_revenue": Decimal("0.00"),
    }

    async def _run():
        adm_a_cli, _ = await _login_client(clinic_a["admin_username"])
        acct_a_cli, _ = await _login_client(acct_a["username"])
        mgr_a_cli, _ = await _login_client(mgr_a["username"])
        adm_b_cli, _ = await _login_client(clinic_b["admin_username"])
        try:
            fin_a_res = await adm_a_cli.get("/api/v1/stats/finance")
            assert fin_a_res.status_code == 200, fin_a_res.text
            fin_a_data = fin_a_res.json()["data"]

            for label, cli in (
                ("admin_a", adm_a_cli),
                ("accountant_a", acct_a_cli),
                ("manager_a", mgr_a_cli),
            ):
                res = await cli.get("/api/v1/expenses/stats")
                assert res.status_code == 200, f"{label}: {res.status_code} {res.text}"
                body = res.json()
                assert body["success"] is True
                _assert_stats_decimal_eq(body["data"], expected_a)
                assert body["data"] == fin_a_data, f"{label} mismatch vs /stats/finance"

            res_b = await adm_b_cli.get("/api/v1/expenses/stats")
            assert res_b.status_code == 200, res_b.text
            assert res_b.json()["success"] is True
            _assert_stats_decimal_eq(res_b.json()["data"], expected_b)
        finally:
            await adm_a_cli.aclose()
            await acct_a_cli.aclose()
            await mgr_a_cli.aclose()
            await adm_b_cli.aclose()

    _run_async(_run())

    # Restricted NOBYPASSRLS reads prove Tenant A rows are intact and Tenant B rows are invisible.
    rows_a = _restricted_read(
        pg15_env["app_url"],
        tid_a,
        "SELECT id FROM expenses WHERE id = ANY(%s) ORDER BY id",
        ([exp_a_today, exp_a_prev, exp_b_today],),
    )
    assert [r[0] for r in rows_a] == sorted([exp_a_today, exp_a_prev])


def test_pr439_expenses_stats_tenant_timezone_and_business_date_boundary(pg15_env):
    """Pacific/Kiritimati (UTC+14) and Pacific/Honolulu (UTC-10) always differ by 1 full day.

    Tenant K (Pacific/Kiritimati):
      - Expense on biz_k:     111.25 (today)
      - Expense on biz_k - 1: 222.50 (yesterday)
      - Expense on biz_k + 1: 444.00 (tomorrow)
      - Patient K1 (today: utc_start_k + 1 min): treatment 500.00, payment 300.00 => today_outstanding 200.00
      - Patient K2 (yesterday: utc_start_k - 1 min): treatment 700.00, payment 600.00 => prior balance 100.00
      => today_expenses = 111.25, total_expenses = 777.75
      => today_revenue = 500.00, today_received = 300.00, today_outstanding = 200.00
      => total_revenue = 1200.00, total_received = 900.00, outstanding = 300.00

    Tenant H (Pacific/Honolulu):
      - Expense on biz_h:     333.00 (today)
      - Expense on biz_h + 1: 555.00 (tomorrow)
      => today_expenses = 333.00, total_expenses = 888.00
    """
    clinic_k = _seed_clinic(pg15_env["system_url"], tag="expstats_tz_k", tz="Pacific/Kiritimati")
    clinic_h = _seed_clinic(pg15_env["system_url"], tag="expstats_tz_h", tz="Pacific/Honolulu")
    tid_k, doc_k = clinic_k["tenant_id"], clinic_k["doctor_id"]
    tid_h = clinic_h["tenant_id"]

    biz_k = tenant_local_date("Pacific/Kiritimati")
    biz_h = tenant_local_date("Pacific/Honolulu")
    assert biz_k != biz_h
    utc_start_k, _ = tenant_day_utc_bounds_naive("Pacific/Kiritimati", local_date=biz_k)

    _seed_expense(pg15_env["system_url"], tenant_id=tid_k, item_name="K Today", cost=Decimal("111.25"), expense_date=biz_k)
    _seed_expense(pg15_env["system_url"], tenant_id=tid_k, item_name="K Prev", cost=Decimal("222.50"), expense_date=biz_k - timedelta(days=1))
    _seed_expense(pg15_env["system_url"], tenant_id=tid_k, item_name="K Next", cost=Decimal("444.00"), expense_date=biz_k + timedelta(days=1))

    pk1 = _seed_patient(pg15_env["system_url"], tenant_id=tid_k, name="K1 Today", clinic_file_number=1)
    pk2 = _seed_patient(pg15_env["system_url"], tenant_id=tid_k, name="K2 Prev", clinic_file_number=2)
    _seed_treatment(
        pg15_env["system_url"],
        tenant_id=tid_k,
        patient_id=pk1,
        doctor_id=doc_k,
        cost=Decimal("500.00"),
        dt=utc_start_k + timedelta(minutes=1),
    )
    _seed_payment(
        pg15_env["system_url"],
        tenant_id=tid_k,
        patient_id=pk1,
        doctor_id=doc_k,
        amount=Decimal("300.00"),
        receipt_number=1,
        dt=utc_start_k + timedelta(minutes=1),
    )
    _seed_treatment(
        pg15_env["system_url"],
        tenant_id=tid_k,
        patient_id=pk2,
        doctor_id=doc_k,
        cost=Decimal("700.00"),
        dt=utc_start_k - timedelta(minutes=1),
    )
    _seed_payment(
        pg15_env["system_url"],
        tenant_id=tid_k,
        patient_id=pk2,
        doctor_id=doc_k,
        amount=Decimal("600.00"),
        receipt_number=2,
        dt=utc_start_k - timedelta(minutes=1),
    )

    _seed_expense(pg15_env["system_url"], tenant_id=tid_h, item_name="H Today", cost=Decimal("333.00"), expense_date=biz_h)
    _seed_expense(pg15_env["system_url"], tenant_id=tid_h, item_name="H Next", cost=Decimal("555.00"), expense_date=biz_h + timedelta(days=1))

    async def _run():
        cli_k, _ = await _login_client(clinic_k["admin_username"])
        cli_h, _ = await _login_client(clinic_h["admin_username"])
        try:
            exp_k_res = await cli_k.get("/api/v1/expenses/stats")
            fin_k_res = await cli_k.get("/api/v1/stats/finance")
            assert exp_k_res.status_code == 200, exp_k_res.text
            assert fin_k_res.status_code == 200, fin_k_res.text
            _assert_stats_decimal_eq(
                exp_k_res.json()["data"],
                {
                    "today_expenses": Decimal("111.25"),
                    "total_expenses": Decimal("777.75"),
                    "today_revenue": Decimal("500.00"),
                    "today_received": Decimal("300.00"),
                    "today_outstanding": Decimal("200.00"),
                    "total_revenue": Decimal("1200.00"),
                    "total_received": Decimal("900.00"),
                    "outstanding": Decimal("300.00"),
                    "net_profit": Decimal("122.25"),
                },
            )
            assert exp_k_res.json()["data"] == fin_k_res.json()["data"]

            exp_h_res = await cli_h.get("/api/v1/expenses/stats")
            fin_h_res = await cli_h.get("/api/v1/stats/finance")
            assert exp_h_res.status_code == 200, exp_h_res.text
            assert fin_h_res.status_code == 200, fin_h_res.text
            _assert_stats_decimal_eq(
                exp_h_res.json()["data"],
                {
                    "today_expenses": Decimal("333.00"),
                    "total_expenses": Decimal("888.00"),
                    "net_profit": Decimal("-888.00"),
                },
            )
            assert exp_h_res.json()["data"] == fin_h_res.json()["data"]
        finally:
            await cli_k.aclose()
            await cli_h.aclose()

    _run_async(_run())


def test_pr439_expenses_stats_doctor_scopes_expense_only_and_unauthorized_rbac(pg15_env):
    """Doctor scopes, expense-only fail-closed 403, reports-only 403, default 403, unauth 401."""
    clinic = _seed_clinic(pg15_env["system_url"], tag="expstats_rbac", tz="UTC", with_reception=True)
    tid = clinic["tenant_id"]

    doc_scoped = _seed_extra_user(
        pg15_env["system_url"],
        tenant_id=tid,
        role="doctor",
        tag="scpd",
        permissions=_perms_v2("read", "read"),
        can_view_other_doctors_history=False,
    )
    doc_all = _seed_extra_user(
        pg15_env["system_url"],
        tenant_id=tid,
        role="doctor",
        tag="all",
        permissions=_perms_v2("read", "read"),
        can_view_other_doctors_history=True,
    )
    doc_other = _seed_extra_user(
        pg15_env["system_url"],
        tenant_id=tid,
        role="doctor",
        tag="oth",
        permissions=None,
        can_view_other_doctors_history=False,
    )
    nurse_user = _seed_extra_user(
        pg15_env["system_url"],
        tenant_id=tid,
        role="nurse",
        tag="nrs",
        permissions=None,
    )
    expense_only_read = _seed_extra_user(
        pg15_env["system_url"],
        tenant_id=tid,
        role="receptionist",
        tag="eor",
        permissions=_perms_v2("read", "none"),
    )
    expense_only_write = _seed_extra_user(
        pg15_env["system_url"],
        tenant_id=tid,
        role="accountant",
        tag="eow",
        permissions=_perms_v2("write", "none"),
    )
    reports_only = _seed_extra_user(
        pg15_env["system_url"],
        tenant_id=tid,
        role="accountant",
        tag="rpt",
        permissions=_perms_v2("none", "read"),
    )

    biz_date = tenant_local_date("UTC")
    utc_start, _ = tenant_day_utc_bounds_naive("UTC", local_date=biz_date)
    today_dt = utc_start + timedelta(hours=12)

    p1 = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="P1 Scoped", assigned_doctor_id=doc_scoped["id"], clinic_file_number=1)
    p2 = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="P2 Other", assigned_doctor_id=doc_other["id"], clinic_file_number=2)
    _seed_treatment(pg15_env["system_url"], tenant_id=tid, patient_id=p1, doctor_id=doc_scoped["id"], cost=Decimal("600.00"), dt=today_dt)
    _seed_payment(pg15_env["system_url"], tenant_id=tid, patient_id=p1, doctor_id=doc_scoped["id"], amount=Decimal("250.00"), receipt_number=1, dt=today_dt)
    _seed_treatment(pg15_env["system_url"], tenant_id=tid, patient_id=p2, doctor_id=doc_other["id"], cost=Decimal("1000.00"), dt=today_dt)
    _seed_payment(pg15_env["system_url"], tenant_id=tid, patient_id=p2, doctor_id=doc_other["id"], amount=Decimal("400.00"), receipt_number=2, dt=today_dt)

    lab = _seed_lab(pg15_env["system_url"], tenant_id=tid, name="RBAC Lab")
    _seed_lab_order(pg15_env["system_url"], tenant_id=tid, patient_id=p1, laboratory_id=lab, doctor_id=doc_scoped["id"], cost=Decimal("80.00"), dt=today_dt)
    _seed_lab_order(pg15_env["system_url"], tenant_id=tid, patient_id=p2, laboratory_id=lab, doctor_id=doc_other["id"], cost=Decimal("150.00"), dt=today_dt)
    _seed_lab_payment(pg15_env["system_url"], tenant_id=tid, laboratory_id=lab, amount=Decimal("230.00"), dt=today_dt)
    _seed_expense(pg15_env["system_url"], tenant_id=tid, item_name="Clinic Rent", cost=Decimal("300.00"), expense_date=biz_date)

    async def _run():
        from backend.main import app

        unauth_cli = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        )
        adm_cli, _ = await _login_client(clinic["admin_username"])
        doc_sc_cli, _ = await _login_client(doc_scoped["username"])
        doc_all_cli, _ = await _login_client(doc_all["username"])
        doc_oth_cli, _ = await _login_client(doc_other["username"])
        rec_cli, _ = await _login_client(clinic["reception_username"])
        nrs_cli, _ = await _login_client(nurse_user["username"])
        eor_cli, _ = await _login_client(expense_only_read["username"])
        eow_cli, _ = await _login_client(expense_only_write["username"])
        rpt_cli, _ = await _login_client(reports_only["username"])
        try:
            assert (await unauth_cli.get("/api/v1/expenses/stats")).status_code == 401

            for label, cli in (
                ("default_doctor", doc_oth_cli),
                ("default_receptionist", rec_cli),
                ("default_nurse", nrs_cli),
            ):
                r = await cli.get("/api/v1/expenses/stats")
                assert r.status_code == 403, f"{label}: expected 403, got {r.status_code} {r.text}"

            # Expense-only actors genuinely hold EXPENSE_READ (/expenses == 200)
            # but must fail closed on /expenses/stats (403) without leaking dashboard totals.
            for label, cli in (("expense_only_read", eor_cli), ("expense_only_write", eow_cli)):
                assert (await cli.get("/api/v1/expenses")).status_code == 200, label
                r = await cli.get("/api/v1/expenses/stats")
                assert r.status_code == 403, f"{label}: expected 403, got {r.status_code} {r.text}"

            # Reports-only actor holds FINANCE_OVERVIEW_READ (/stats/finance == 200)
            # but lacks EXPENSE_READ so /expenses/stats remains 403.
            assert (await rpt_cli.get("/api/v1/stats/finance")).status_code == 200
            r_rpt = await rpt_cli.get("/api/v1/expenses/stats")
            assert r_rpt.status_code == 403, f"reports_only: expected 403, got {r_rpt.status_code} {r_rpt.text}"

            # Dual-granted scoped doctor: P1 only, LabOrder P1 = 80.00, excludes clinic manual expense 300.00.
            exp_sc = await doc_sc_cli.get("/api/v1/expenses/stats")
            fin_sc = await doc_sc_cli.get("/api/v1/stats/finance")
            assert exp_sc.status_code == 200, exp_sc.text
            assert fin_sc.status_code == 200, fin_sc.text
            _assert_stats_decimal_eq(
                exp_sc.json()["data"],
                {
                    "total_revenue": Decimal("600.00"),
                    "total_received": Decimal("250.00"),
                    "outstanding": Decimal("350.00"),
                    "total_expenses": Decimal("80.00"),
                    "today_expenses": Decimal("80.00"),
                    "net_profit": Decimal("170.00"),
                },
            )
            assert exp_sc.json()["data"] == fin_sc.json()["data"]

            # Dual-granted cross-doctor-history doctor: P1+P2 revenue/cash, clinic lab payments 230.00,
            # clinic manual expense 300.00 still excluded (is_doctor=True).
            exp_all = await doc_all_cli.get("/api/v1/expenses/stats")
            fin_all = await doc_all_cli.get("/api/v1/stats/finance")
            assert exp_all.status_code == 200, exp_all.text
            assert fin_all.status_code == 200, fin_all.text
            _assert_stats_decimal_eq(
                exp_all.json()["data"],
                {
                    "total_revenue": Decimal("1600.00"),
                    "total_received": Decimal("650.00"),
                    "outstanding": Decimal("950.00"),
                    "total_expenses": Decimal("230.00"),
                    "today_expenses": Decimal("230.00"),
                    "net_profit": Decimal("420.00"),
                },
            )
            assert exp_all.json()["data"] == fin_all.json()["data"]

            # Admin: full clinic totals including manual expense 300.00 + lab payment 230.00 = 530.00.
            exp_adm = await adm_cli.get("/api/v1/expenses/stats")
            assert exp_adm.status_code == 200, exp_adm.text
            _assert_stats_decimal_eq(
                exp_adm.json()["data"],
                {
                    "total_revenue": Decimal("1600.00"),
                    "total_received": Decimal("650.00"),
                    "outstanding": Decimal("950.00"),
                    "total_expenses": Decimal("530.00"),
                    "today_expenses": Decimal("530.00"),
                    "net_profit": Decimal("120.00"),
                },
            )
        finally:
            await unauth_cli.aclose()
            await adm_cli.aclose()
            await doc_sc_cli.aclose()
            await doc_all_cli.aclose()
            await doc_oth_cli.aclose()
            await rec_cli.aclose()
            await nrs_cli.aclose()
            await eor_cli.aclose()
            await eow_cli.aclose()
            await rpt_cli.aclose()

    _run_async(_run())
