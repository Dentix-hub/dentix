"""R012 PostgreSQL 15 HTTP regression tests (real FastAPI, real auth, restricted NOBYPASSRLS role)."""

from __future__ import annotations

import asyncio
import csv
from datetime import datetime, timezone
from decimal import Decimal
import io
import os
import sys
from pathlib import Path
from typing import Any
import uuid

import httpx
import psycopg2
import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

os.environ["ENFORCE_V2_FINANCIAL_CONTRACT"] = "1"
os.environ.setdefault("ENVIRONMENT", "test")
os.environ.setdefault("RATE_LIMIT_MODE", "off")
os.environ.setdefault("ENABLE_IN_PROCESS_WORKERS", "false")
os.environ.setdefault("DB_SSL_MODE", "disable")
os.environ.setdefault("SECRET_KEY", "dentix-r012-pg-regressions-secret-key-at-least-32")

SYNTH_PASSWORD = "Dentix-R012!Synth_User#2026"
_CACHED_PASSWORD_HASH: str | None = None


def _get_password_hash() -> str:
    global _CACHED_PASSWORD_HASH
    if _CACHED_PASSWORD_HASH is None:
        from backend.auth import get_password_hash

        _CACHED_PASSWORD_HASH = get_password_hash(SYNTH_PASSWORD)
    return _CACHED_PASSWORD_HASH


def _sync_pg_url(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://", 1)


@pytest.fixture(scope="module")
def pg15_env():
    app_url = _sync_pg_url(os.environ["DATABASE_URL"].strip())
    sys_url = _sync_pg_url(os.environ["SYSTEM_DATABASE_URL"].strip())
    with psycopg2.connect(app_url) as conn:
        with conn.cursor() as cur:
            cur.execute("SHOW server_version_num")
            ver_num = int(cur.fetchone()[0])
            cur.execute("SELECT current_user, rolbypassrls, rolsuper FROM pg_roles WHERE rolname = current_user")
            app_role, app_bypass, app_super = cur.fetchone()
    if not (150000 <= ver_num < 160000):
        raise RuntimeError(f"R012 requires PostgreSQL 15; got server_version_num={ver_num}")
    if app_bypass or app_super:
        raise RuntimeError(f"DATABASE_URL must be restricted NOBYPASSRLS role; got {app_role}")
    return {"app_url": app_url, "system_url": sys_url}


def _sys_exec(system_url: str, sql: str, params: tuple = (), *, fetch: bool = False) -> list[tuple]:
    with psycopg2.connect(system_url) as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall() if fetch else []
        conn.commit()
    return rows


def _seed_tenant(system_url: str, tag: str) -> int:
    suffix = f"{tag}_{uuid.uuid4().hex[:10]}"
    rows = _sys_exec(
        system_url,
        """
        INSERT INTO tenants (
            name, subscription_status, plan, is_active,
            created_at, total_revenue, backup_frequency, timezone,
            payment_failed_count, is_deleted, google_connection_status,
            google_connection_generation, restore_epoch
        ) VALUES (%s, 'active', 'business', TRUE, NOW() - INTERVAL '90 days', 0, 'off', 'UTC', 0, FALSE, 'disconnected', 0, 0)
        RETURNING id
        """,
        (f"R012 Clinic {suffix}",),
        fetch=True,
    )
    return int(rows[0][0])


def _seed_user(
    system_url: str,
    *,
    tenant_id: int,
    role: str,
    tag: str,
    can_view_other_doctors_history: bool = False,
) -> dict[str, Any]:
    username = f"r012_{role}_{tag}_{uuid.uuid4().hex[:8]}"
    pw_hash = _get_password_hash()
    rows = _sys_exec(
        system_url,
        """
        INSERT INTO users (
            tenant_id, username, email, hashed_password, full_name, role,
            failed_login_attempts, is_2fa_enabled,
            patient_visibility_mode, can_view_other_doctors_history,
            is_active, is_deleted, commission_percent, fixed_salary, per_appointment_fee
        ) VALUES (%s, %s, %s, %s, %s, %s, 0, FALSE, 'all_assigned', %s, TRUE, FALSE, 0, 0, 0)
        RETURNING id
        """,
        (
            tenant_id,
            username,
            f"{username}@test.invalid",
            pw_hash,
            f"R012 {role}",
            role,
            can_view_other_doctors_history,
        ),
        fetch=True,
    )
    return {"id": int(rows[0][0]), "username": username, "role": role}


def _seed_patient(
    system_url: str,
    *,
    tenant_id: int,
    name: str,
    file_num: int,
    assigned_doctor_id: int | None = None,
    is_deleted: bool = False,
) -> int:
    rows = _sys_exec(
        system_url,
        """
        INSERT INTO patients (tenant_id, name, phone, clinic_file_number, assigned_doctor_id, medical_history, is_deleted, version, created_at)
        VALUES (%s, %s, %s, %s, %s, '', %s, 1, NOW())
        RETURNING id
        """,
        (tenant_id, name, f"010000{file_num:05d}", file_num, assigned_doctor_id, is_deleted),
        fetch=True,
    )
    return int(rows[0][0])


def _seed_treatment(
    system_url: str,
    *,
    tenant_id: int,
    patient_id: int,
    doctor_id: int | None,
    cost: Decimal,
    discount: Decimal = Decimal("0.00"),
    is_deleted: bool = False,
) -> None:
    when = datetime.now(timezone.utc).replace(tzinfo=None)
    _sys_exec(
        system_url,
        """
        INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted)
        VALUES (%s, %s, %s, 'Proc', %s, %s, %s, %s)
        """,
        (tenant_id, patient_id, doctor_id, cost, discount, when, is_deleted),
    )


def _seed_payment(
    system_url: str,
    *,
    tenant_id: int,
    patient_id: int,
    doctor_id: int | None,
    amount: Decimal,
    receipt_number: int,
    is_voided: bool = False,
) -> None:
    when = datetime.now(timezone.utc).replace(tzinfo=None)
    _sys_exec(
        system_url,
        """
        INSERT INTO payments (tenant_id, patient_id, doctor_id, amount, date, receipt_number, is_voided)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        """,
        (tenant_id, patient_id, doctor_id, amount, when, receipt_number, is_voided),
    )


def _seed_adjustment(
    system_url: str,
    *,
    tenant_id: int,
    patient_id: int,
    adjustment_type: str,
    amount: Decimal,
    created_by_user_id: int,
    doctor_id: int | None = None,
    counterparty_patient_id: int | None = None,
    transfer_group_id: str | None = None,
    is_voided: bool = False,
) -> None:
    _sys_exec(
        system_url,
        """
        INSERT INTO patient_account_adjustments (
            tenant_id, patient_id, adjustment_type, amount, doctor_id,
            counterparty_patient_id, transfer_group_id, date, created_by_user_id, is_voided, created_at
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, NOW(), %s, %s, NOW())
        """,
        (
            tenant_id,
            patient_id,
            adjustment_type,
            amount,
            doctor_id,
            counterparty_patient_id,
            transfer_group_id,
            created_by_user_id,
            is_voided,
        ),
    )


async def _login_client(username: str) -> httpx.AsyncClient:
    from backend.main import app

    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    )
    res = await client.post(
        "/api/v1/auth/token",
        data={"username": username, "password": SYNTH_PASSWORD},
    )
    assert res.status_code == 200, f"Login failed for {username}: {res.status_code} {res.text}"
    csrf = client.cookies.get("csrf_token") or ""
    if csrf:
        client.headers["X-CSRF-Token"] = csrf
    return client


async def _dispose_engines() -> None:
    from backend.database import async_engine, system_async_engine

    await async_engine.dispose()
    if system_async_engine is not None:
        await system_async_engine.dispose()


def _run_async(coro):
    async def _wrapper():
        try:
            return await coro
        finally:
            await _dispose_engines()

    return asyncio.run(_wrapper())


def _parse_export_csv(csv_text: str) -> tuple[dict[str, str], list[str], list[dict[str, str]]]:
    """Parse build_csv_document() output into (metadata, headers, row_dicts)."""
    raw_rows = list(csv.reader(io.StringIO(csv_text.lstrip("\ufeff"), newline="")))
    metadata: dict[str, str] = {}
    header_idx = 0
    for idx, row in enumerate(raw_rows):
        if not row or all(not cell.strip() for cell in row):
            header_idx = idx + 1
            break
        if len(row) >= 2:
            metadata[row[0].strip()] = row[1].strip()
    else:
        return metadata, [], []

    if header_idx >= len(raw_rows):
        return metadata, [], []

    headers = [cell.strip() for cell in raw_rows[header_idx]]
    parsed: list[dict[str, str]] = []
    for row in raw_rows[header_idx + 1 :]:
        if not row or all(not cell.strip() for cell in row):
            continue
        parsed.append({headers[i]: (row[i].strip() if i < len(row) else "") for i in range(len(headers))})
    return metadata, headers, parsed


def test_r012_complex_ledger_decimal_parity_across_dashboard_finance_and_comprehensive(pg15_env):
    """Exact Decimal parity across dashboard, finance, and comprehensive-stats.

    P1: (1000.50 - 100.25 - 50.00) - (200.00 - 25.00 - 50.00) = 850.25 - 125.00 = +725.25
    P2: 0.00 - (400.00 + 50.00 - 30.10) = -419.90
    P3: 600.15 - 0.00 = +600.15
    Ignored: voided payment (900), voided discount (300), voided refund (100),
             soft-deleted treatment (5000), soft-deleted patient (2500 / 500).
    Expected: gross_receivables=1325.40, patient_credit_liabilities=419.90, net_position=905.50.
    """
    sys_url = pg15_env["system_url"]
    tid = _seed_tenant(sys_url, "complex")
    admin = _seed_user(sys_url, tenant_id=tid, role="admin", tag="cmp", can_view_other_doctors_history=True)
    doc = _seed_user(sys_url, tenant_id=tid, role="doctor", tag="cmp", can_view_other_doctors_history=False)

    p1 = _seed_patient(sys_url, tenant_id=tid, name="P1", file_num=1, assigned_doctor_id=doc["id"])
    p2 = _seed_patient(sys_url, tenant_id=tid, name="P2", file_num=2, assigned_doctor_id=doc["id"])
    p3 = _seed_patient(sys_url, tenant_id=tid, name="P3", file_num=3)
    p_del = _seed_patient(sys_url, tenant_id=tid, name="PDel", file_num=4, is_deleted=True)

    _seed_treatment(sys_url, tenant_id=tid, patient_id=p1, doctor_id=doc["id"], cost=Decimal("1000.50"), discount=Decimal("100.25"))
    _seed_treatment(sys_url, tenant_id=tid, patient_id=p1, doctor_id=doc["id"], cost=Decimal("5000.00"), is_deleted=True)
    _seed_treatment(sys_url, tenant_id=tid, patient_id=p3, doctor_id=doc["id"], cost=Decimal("600.15"))
    _seed_treatment(sys_url, tenant_id=tid, patient_id=p_del, doctor_id=doc["id"], cost=Decimal("2500.00"))

    _seed_payment(sys_url, tenant_id=tid, patient_id=p1, doctor_id=doc["id"], amount=Decimal("200.00"), receipt_number=1)
    _seed_payment(sys_url, tenant_id=tid, patient_id=p1, doctor_id=doc["id"], amount=Decimal("900.00"), receipt_number=2, is_voided=True)
    _seed_payment(sys_url, tenant_id=tid, patient_id=p2, doctor_id=doc["id"], amount=Decimal("400.00"), receipt_number=3)
    _seed_payment(sys_url, tenant_id=tid, patient_id=p_del, doctor_id=doc["id"], amount=Decimal("500.00"), receipt_number=4)

    tgid = str(uuid.uuid4())
    _seed_adjustment(sys_url, tenant_id=tid, patient_id=p1, adjustment_type="general_discount", amount=Decimal("50.00"), created_by_user_id=admin["id"], doctor_id=doc["id"])
    _seed_adjustment(sys_url, tenant_id=tid, patient_id=p1, adjustment_type="general_discount", amount=Decimal("300.00"), created_by_user_id=admin["id"], doctor_id=doc["id"], is_voided=True)
    _seed_adjustment(sys_url, tenant_id=tid, patient_id=p1, adjustment_type="refund", amount=Decimal("25.00"), created_by_user_id=admin["id"], doctor_id=doc["id"])
    _seed_adjustment(sys_url, tenant_id=tid, patient_id=p1, adjustment_type="transfer_out", amount=Decimal("50.00"), created_by_user_id=admin["id"], doctor_id=doc["id"], counterparty_patient_id=p2, transfer_group_id=tgid)
    _seed_adjustment(sys_url, tenant_id=tid, patient_id=p2, adjustment_type="transfer_in", amount=Decimal("50.00"), created_by_user_id=admin["id"], doctor_id=doc["id"], counterparty_patient_id=p1, transfer_group_id=tgid)
    _seed_adjustment(sys_url, tenant_id=tid, patient_id=p2, adjustment_type="refund", amount=Decimal("30.10"), created_by_user_id=admin["id"], doctor_id=doc["id"])
    _seed_adjustment(sys_url, tenant_id=tid, patient_id=p2, adjustment_type="refund", amount=Decimal("100.00"), created_by_user_id=admin["id"], doctor_id=doc["id"], is_voided=True)

    async def _run():
        client = await _login_client(admin["username"])
        try:
            dash_res = await client.get("/api/v1/stats/dashboard")
            fin_res = await client.get("/api/v1/stats/finance")
            comp_res = await client.get("/api/v1/accounting/comprehensive-stats")
            assert dash_res.status_code == 200, dash_res.text
            assert fin_res.status_code == 200, fin_res.text
            assert comp_res.status_code == 200, comp_res.text

            dash = dash_res.json()["data"]
            fin = fin_res.json()["data"]
            comp = comp_res.json()["data"]["income"]

            for label, payload in (("dashboard", dash), ("finance", fin)):
                assert Decimal(str(payload["outstanding"])) == Decimal("1325.40"), label
                assert Decimal(str(payload["gross_receivables"])) == Decimal("1325.40"), label
                assert Decimal(str(payload["patient_credit_liabilities"])) == Decimal("419.90"), label
                assert Decimal(str(payload["net_position"])) == Decimal("905.50"), label

            assert Decimal(str(comp["gross_receivables"])) == Decimal("1325.40")
            assert Decimal(str(comp["patient_credit_liabilities"])) == Decimal("419.90")
            assert Decimal(str(comp["net_patient_position"])) == Decimal("905.50")

            export = await client.get(
                "/api/v1/financials/reports/patient-accounts/export.csv",
                params={"locale": "en"},
            )
            assert export.status_code == 200, export.text
            meta, headers, rows = _parse_export_csv(export.text)
            for col in ("Current outstanding", "Current credit balance", "Current net position"):
                assert col in headers, f"Missing column {col!r} in {headers!r}"
            assert meta["Current total receivables"] == "1325.40"
            assert meta["Current patient credit liabilities"] == "419.90"
            assert meta["Current net patient position"] == "905.50"
            assert "PDel" not in export.text
            assert len(rows) == 3
            by_name = {r["Patient"]: r for r in rows}
            assert set(by_name) == {"P1", "P2", "P3"}
            assert by_name["P1"]["Current outstanding"] == "725.25"
            assert by_name["P1"]["Current credit balance"] == "0.00"
            assert by_name["P1"]["Current net position"] == "725.25"
            assert by_name["P2"]["Current outstanding"] == "0.00"
            assert by_name["P2"]["Current credit balance"] == "419.90"
            assert by_name["P2"]["Current net position"] == "-419.90"
            assert by_name["P3"]["Current outstanding"] == "600.15"
            assert by_name["P3"]["Current credit balance"] == "0.00"
            assert by_name["P3"]["Current net position"] == "600.15"
        finally:
            await client.aclose()

    _run_async(_run())


def test_r012_net_negative_position_not_clamped(pg15_env):
    sys_url = pg15_env["system_url"]
    tid = _seed_tenant(sys_url, "neg")
    admin = _seed_user(sys_url, tenant_id=tid, role="admin", tag="neg", can_view_other_doctors_history=True)
    doc = _seed_user(sys_url, tenant_id=tid, role="doctor", tag="neg")
    p1 = _seed_patient(sys_url, tenant_id=tid, name="Debt 200", file_num=1)
    p2 = _seed_patient(sys_url, tenant_id=tid, name="Credit 700", file_num=2)
    _seed_treatment(sys_url, tenant_id=tid, patient_id=p1, doctor_id=doc["id"], cost=Decimal("200.00"))
    _seed_payment(sys_url, tenant_id=tid, patient_id=p2, doctor_id=doc["id"], amount=Decimal("700.00"), receipt_number=1)

    async def _run():
        client = await _login_client(admin["username"])
        try:
            dash = (await client.get("/api/v1/stats/dashboard")).json()["data"]
            assert Decimal(str(dash["outstanding"])) == Decimal("200.00")
            assert Decimal(str(dash["gross_receivables"])) == Decimal("200.00")
            assert Decimal(str(dash["patient_credit_liabilities"])) == Decimal("700.00")
            assert Decimal(str(dash["net_position"])) == Decimal("-500.00")

            export = await client.get(
                "/api/v1/financials/reports/patient-accounts/export.csv",
                params={"locale": "en"},
            )
            assert export.status_code == 200, export.text
            meta, headers, rows = _parse_export_csv(export.text)
            for col in ("Current outstanding", "Current credit balance", "Current net position"):
                assert col in headers, f"Missing column {col!r} in {headers!r}"
            assert meta["Current total receivables"] == "200.00"
            assert meta["Current patient credit liabilities"] == "700.00"
            assert meta["Current net patient position"] == "-500.00"
            by_name = {r["Patient"]: r for r in rows}
            assert set(by_name) == {"Debt 200", "Credit 700"}
            assert by_name["Debt 200"]["Current outstanding"] == "200.00"
            assert by_name["Debt 200"]["Current credit balance"] == "0.00"
            assert by_name["Debt 200"]["Current net position"] == "200.00"
            assert by_name["Credit 700"]["Current outstanding"] == "0.00"
            assert by_name["Credit 700"]["Current credit balance"] == "700.00"
            assert by_name["Credit 700"]["Current net position"] == "-700.00"
        finally:
            await client.aclose()

    _run_async(_run())


def test_r012_tenant_isolation_and_assigned_doctor_visibility(pg15_env):
    sys_url = pg15_env["system_url"]
    tid_a = _seed_tenant(sys_url, "iso_a")
    tid_b = _seed_tenant(sys_url, "iso_b")

    admin_a = _seed_user(sys_url, tenant_id=tid_a, role="admin", tag="ia", can_view_other_doctors_history=True)
    doc_a = _seed_user(sys_url, tenant_id=tid_a, role="doctor", tag="da", can_view_other_doctors_history=False)
    doc_b = _seed_user(sys_url, tenant_id=tid_a, role="doctor", tag="db", can_view_other_doctors_history=False)
    doc_c = _seed_user(sys_url, tenant_id=tid_a, role="doctor", tag="dc", can_view_other_doctors_history=True)

    p1 = _seed_patient(sys_url, tenant_id=tid_a, name="A-P1", file_num=1, assigned_doctor_id=doc_a["id"])
    p2 = _seed_patient(sys_url, tenant_id=tid_a, name="A-P2", file_num=2, assigned_doctor_id=doc_a["id"])
    p3 = _seed_patient(sys_url, tenant_id=tid_a, name="A-P3", file_num=3, assigned_doctor_id=doc_b["id"])
    _seed_treatment(sys_url, tenant_id=tid_a, patient_id=p1, doctor_id=doc_a["id"], cost=Decimal("1000.00"))
    _seed_payment(sys_url, tenant_id=tid_a, patient_id=p2, doctor_id=doc_a["id"], amount=Decimal("400.00"), receipt_number=1)
    _seed_treatment(sys_url, tenant_id=tid_a, patient_id=p3, doctor_id=doc_b["id"], cost=Decimal("600.00"))

    # Tenant B distractor that must never leak into Tenant A.
    p_other = _seed_patient(sys_url, tenant_id=tid_b, name="B-P1", file_num=1)
    _seed_treatment(sys_url, tenant_id=tid_b, patient_id=p_other, doctor_id=None, cost=Decimal("8888.00"))
    _seed_payment(sys_url, tenant_id=tid_b, patient_id=p_other, doctor_id=None, amount=Decimal("9999.00"), receipt_number=1)

    async def _run():
        cases = [
            (admin_a["username"], Decimal("1600.00"), Decimal("400.00"), Decimal("1200.00")),
            (doc_a["username"], Decimal("1000.00"), Decimal("400.00"), Decimal("600.00")),
            (doc_b["username"], Decimal("600.00"), Decimal("0.00"), Decimal("600.00")),
            (doc_c["username"], Decimal("1600.00"), Decimal("400.00"), Decimal("1200.00")),
        ]
        for username, exp_gross, exp_credit, exp_net in cases:
            client = await _login_client(username)
            try:
                res = await client.get("/api/v1/stats/dashboard")
                assert res.status_code == 200, f"{username}: {res.text}"
                data = res.json()["data"]
                assert Decimal(str(data["outstanding"])) == exp_gross, username
                assert Decimal(str(data["gross_receivables"])) == exp_gross, username
                assert Decimal(str(data["patient_credit_liabilities"])) == exp_credit, username
                assert Decimal(str(data["net_position"])) == exp_net, username
                if username == admin_a["username"]:
                    export = await client.get(
                        "/api/v1/financials/reports/patient-accounts/export.csv",
                        params={"locale": "en"},
                    )
                    assert export.status_code == 200, export.text
                    meta, headers, rows = _parse_export_csv(export.text)
                    for col in ("Current outstanding", "Current credit balance", "Current net position"):
                        assert col in headers, f"Missing column {col!r} in {headers!r}"
                    assert meta["Current total receivables"] == "1600.00"
                    assert Decimal(meta["Current total receivables"]) == exp_gross
                    assert meta["Current patient credit liabilities"] == "400.00"
                    assert Decimal(meta["Current patient credit liabilities"]) == exp_credit
                    assert meta["Current net patient position"] == "1200.00"
                    assert Decimal(meta["Current net patient position"]) == exp_net
                    assert len(rows) == 3
                    assert {row["Patient"] for row in rows} == {"A-P1", "A-P2", "A-P3"}
                    assert "B-P1" not in export.text
                    gross_by_patient = {row["Patient"]: row["Current outstanding"] for row in rows}
                    credit_by_patient = {row["Patient"]: row["Current credit balance"] for row in rows}
                    net_by_patient = {row["Patient"]: row["Current net position"] for row in rows}
                    assert gross_by_patient == {"A-P1": "1000.00", "A-P2": "0.00", "A-P3": "600.00"}
                    assert {k: Decimal(v) for k, v in gross_by_patient.items()} == {
                        "A-P1": Decimal("1000.00"),
                        "A-P2": Decimal("0.00"),
                        "A-P3": Decimal("600.00"),
                    }
                    assert credit_by_patient == {"A-P1": "0.00", "A-P2": "400.00", "A-P3": "0.00"}
                    assert {k: Decimal(v) for k, v in credit_by_patient.items()} == {
                        "A-P1": Decimal("0.00"),
                        "A-P2": Decimal("400.00"),
                        "A-P3": Decimal("0.00"),
                    }
                    assert net_by_patient == {"A-P1": "1000.00", "A-P2": "-400.00", "A-P3": "600.00"}
                    assert {k: Decimal(v) for k, v in net_by_patient.items()} == {
                        "A-P1": Decimal("1000.00"),
                        "A-P2": Decimal("-400.00"),
                        "A-P3": Decimal("600.00"),
                    }
                    assert sum((Decimal(v) for v in gross_by_patient.values()), Decimal("0.00")) == exp_gross
                    assert sum((Decimal(v) for v in credit_by_patient.values()), Decimal("0.00")) == exp_credit
                    assert sum((Decimal(v) for v in net_by_patient.values()), Decimal("0.00")) == exp_net

                    export_ar = await client.get(
                        "/api/v1/financials/reports/patient-accounts/export.csv",
                        params={"locale": "ar"},
                    )
                    assert export_ar.status_code == 200, export_ar.text
                    meta_ar, headers_ar, rows_ar = _parse_export_csv(export_ar.text)
                    for col in ("المديونية الحالية", "الرصيد الدائن الحالي", "صافي الموقف الحالي"):
                        assert col in headers_ar, f"Missing Arabic column {col!r} in {headers_ar!r}"
                    assert meta_ar["إجمالي المديونية الحالية"] == "1600.00"
                    assert meta_ar["التزامات الأرصدة الدائنة للمرضى"] == "400.00"
                    assert meta_ar["صافي موقف المرضى الحالي"] == "1200.00"
                    assert len(rows_ar) == 3
                    assert {row["المريض"] for row in rows_ar} == {"A-P1", "A-P2", "A-P3"}
                    assert "B-P1" not in export_ar.text
                    assert {row["المريض"]: Decimal(row["المديونية الحالية"]) for row in rows_ar} == {
                        "A-P1": Decimal("1000.00"),
                        "A-P2": Decimal("0.00"),
                        "A-P3": Decimal("600.00"),
                    }
                    assert {row["المريض"]: Decimal(row["الرصيد الدائن الحالي"]) for row in rows_ar} == {
                        "A-P1": Decimal("0.00"),
                        "A-P2": Decimal("400.00"),
                        "A-P3": Decimal("0.00"),
                    }
                    assert {row["المريض"]: Decimal(row["صافي الموقف الحالي"]) for row in rows_ar} == {
                        "A-P1": Decimal("1000.00"),
                        "A-P2": Decimal("-400.00"),
                        "A-P3": Decimal("600.00"),
                    }
            finally:
                await client.aclose()

    _run_async(_run())


def test_r012_role_masking_including_warm_and_cold_cache(pg15_env):
    sys_url = pg15_env["system_url"]

    # Tenant 1: Admin warms cache FIRST, then unauthorized roles hit warm cache.
    tid_warm = _seed_tenant(sys_url, "mask_warm")
    admin_w = _seed_user(sys_url, tenant_id=tid_warm, role="admin", tag="mw", can_view_other_doctors_history=True)
    accountant_w = _seed_user(sys_url, tenant_id=tid_warm, role="accountant", tag="mw")
    reception_w = _seed_user(sys_url, tenant_id=tid_warm, role="receptionist", tag="mw")
    nurse_w = _seed_user(sys_url, tenant_id=tid_warm, role="nurse", tag="mw")
    assistant_w = _seed_user(sys_url, tenant_id=tid_warm, role="assistant", tag="mw")

    p1 = _seed_patient(sys_url, tenant_id=tid_warm, name="W1", file_num=1)
    p2 = _seed_patient(sys_url, tenant_id=tid_warm, name="W2", file_num=2)
    p3 = _seed_patient(sys_url, tenant_id=tid_warm, name="W3", file_num=3)
    _seed_treatment(sys_url, tenant_id=tid_warm, patient_id=p1, doctor_id=None, cost=Decimal("1000.00"))
    _seed_treatment(sys_url, tenant_id=tid_warm, patient_id=p3, doctor_id=None, cost=Decimal("600.00"))
    _seed_payment(sys_url, tenant_id=tid_warm, patient_id=p2, doctor_id=None, amount=Decimal("400.00"), receipt_number=1)

    # Tenant 2: Receptionist hits COLD cache FIRST, then Admin hits warm cache.
    tid_cold = _seed_tenant(sys_url, "mask_cold")
    admin_c = _seed_user(sys_url, tenant_id=tid_cold, role="admin", tag="mc", can_view_other_doctors_history=True)
    reception_c = _seed_user(sys_url, tenant_id=tid_cold, role="receptionist", tag="mc")
    cp1 = _seed_patient(sys_url, tenant_id=tid_cold, name="C1", file_num=1)
    cp2 = _seed_patient(sys_url, tenant_id=tid_cold, name="C2", file_num=2)
    cp3 = _seed_patient(sys_url, tenant_id=tid_cold, name="C3", file_num=3)
    _seed_treatment(sys_url, tenant_id=tid_cold, patient_id=cp1, doctor_id=None, cost=Decimal("1000.00"))
    _seed_treatment(sys_url, tenant_id=tid_cold, patient_id=cp3, doctor_id=None, cost=Decimal("600.00"))
    _seed_payment(sys_url, tenant_id=tid_cold, patient_id=cp2, doctor_id=None, amount=Decimal("400.00"), receipt_number=1)

    masked_fields = (
        "outstanding",
        "gross_receivables",
        "patient_credit_liabilities",
        "net_position",
        "total_revenue",
        "total_received",
        "today_revenue",
        "today_received",
        "today_outstanding",
    )

    async def _run():
        # 1. Warm cache via Admin.
        c_admin = await _login_client(admin_w["username"])
        try:
            d = (await c_admin.get("/api/v1/stats/dashboard")).json()["data"]
            assert Decimal(str(d["gross_receivables"])) == Decimal("1600.00")
            assert Decimal(str(d["patient_credit_liabilities"])) == Decimal("400.00")
            assert Decimal(str(d["net_position"])) == Decimal("1200.00")
        finally:
            await c_admin.aclose()

        # 2. Unauthorized roles hitting WARM cache must see masked zeros & 403 on /stats/finance.
        for user in (reception_w, nurse_w, assistant_w):
            client = await _login_client(user["username"])
            try:
                res = await client.get("/api/v1/stats/dashboard")
                assert res.status_code == 200, f"{user['role']}: {res.text}"
                data = res.json()["data"]
                for field in masked_fields:
                    assert Decimal(str(data[field])) == Decimal("0.00"), f"{user['role']}.{field}={data[field]}"
                assert data["revenue_chart"] == []

                fin_res = await client.get("/api/v1/stats/finance")
                assert fin_res.status_code == 403, f"{user['role']} /stats/finance expected 403, got {fin_res.status_code}"
                csv_res = await client.get("/api/v1/financials/reports/patient-accounts/export.csv")
                assert csv_res.status_code == 403, f"{user['role']} patient-accounts CSV expected 403, got {csv_res.status_code}"
            finally:
                await client.aclose()

        # 3. Cached entry MUST remain unmutated for Accountant & Admin.
        for user in (accountant_w, admin_w):
            client = await _login_client(user["username"])
            try:
                data = (await client.get("/api/v1/stats/dashboard")).json()["data"]
                assert Decimal(str(data["outstanding"])) == Decimal("1600.00"), user["role"]
                assert Decimal(str(data["gross_receivables"])) == Decimal("1600.00"), user["role"]
                assert Decimal(str(data["patient_credit_liabilities"])) == Decimal("400.00"), user["role"]
                assert Decimal(str(data["net_position"])) == Decimal("1200.00"), user["role"]
            finally:
                await client.aclose()

        # 4. Cold cache hit by Receptionist, then warm cache hit by Admin.
        c_rec_cold = await _login_client(reception_c["username"])
        try:
            data = (await c_rec_cold.get("/api/v1/stats/dashboard")).json()["data"]
            for field in masked_fields:
                assert Decimal(str(data[field])) == Decimal("0.00"), f"cold receptionist.{field}={data[field]}"
        finally:
            await c_rec_cold.aclose()

        c_admin_after = await _login_client(admin_c["username"])
        try:
            data = (await c_admin_after.get("/api/v1/stats/dashboard")).json()["data"]
            assert Decimal(str(data["gross_receivables"])) == Decimal("1600.00")
            assert Decimal(str(data["patient_credit_liabilities"])) == Decimal("400.00")
            assert Decimal(str(data["net_position"])) == Decimal("1200.00")
        finally:
            await c_admin_after.aclose()

    _run_async(_run())


def test_bug01_patient_position_summary_endpoint_rbac_and_tenant_isolation(pg15_env):
    sys_url = pg15_env["system_url"]
    tid_a = _seed_tenant(sys_url, "bug01_a")
    tid_b = _seed_tenant(sys_url, "bug01_b")

    admin_a = _seed_user(sys_url, tenant_id=tid_a, role="admin", tag="b01a", can_view_other_doctors_history=True)
    rec_finance = _seed_user(sys_url, tenant_id=tid_a, role="receptionist", tag="b01f")
    rec_no_finance = _seed_user(sys_url, tenant_id=tid_a, role="receptionist", tag="b01n")
    admin_b = _seed_user(sys_url, tenant_id=tid_b, role="admin", tag="b01b", can_view_other_doctors_history=True)

    _sys_exec(
        sys_url,
        "UPDATE users SET permissions = %s WHERE tenant_id = %s AND id = %s",
        (
            '{"version": 2, "modules": {"finance": "write", "clinical": "none", "patients": "read"}}',
            tid_a,
            rec_finance["id"],
        ),
    )
    _sys_exec(
        sys_url,
        "UPDATE users SET permissions = %s WHERE tenant_id = %s AND id = %s",
        (
            '{"version": 2, "modules": {"finance": "none", "clinical": "read", "patients": "read"}}',
            tid_a,
            rec_no_finance["id"],
        ),
    )

    p1 = _seed_patient(sys_url, tenant_id=tid_a, name="BUG01 A-P1", file_num=1)
    p_other = _seed_patient(sys_url, tenant_id=tid_b, name="BUG01 B-P1", file_num=1)
    _seed_treatment(sys_url, tenant_id=tid_a, patient_id=p1, doctor_id=None, cost=Decimal("1000.00"))
    _seed_payment(sys_url, tenant_id=tid_a, patient_id=p1, doctor_id=None, amount=Decimal("250.00"), receipt_number=1)
    _seed_treatment(sys_url, tenant_id=tid_b, patient_id=p_other, doctor_id=None, cost=Decimal("999.00"))
    _seed_payment(sys_url, tenant_id=tid_b, patient_id=p_other, doctor_id=None, amount=Decimal("1.00"), receipt_number=1)

    async def _run():
        for user in (admin_a, rec_finance):
            client = await _login_client(user["username"])
            try:
                res = await client.get(f"/api/v1/patient-adjustments/patient/{p1}")
                assert res.status_code == 200, f"{user['username']}: {res.status_code} {res.text}"
                summary = res.json()["data"]["summary"]
                assert Decimal(str(summary["net_invoiced"])) == Decimal("1000.00"), user["username"]
                assert Decimal(str(summary["net_paid"])) == Decimal("250.00"), user["username"]
                assert Decimal(str(summary["outstanding_balance"])) == Decimal("750.00"), user["username"]
                assert Decimal(str(summary["credit_balance"])) == Decimal("0.00"), user["username"]
                cross_patient = await client.get(f"/api/v1/patient-adjustments/patient/{p_other}")
                assert cross_patient.status_code == 404, f"{user['username']}: {cross_patient.status_code} {cross_patient.text}"
            finally:
                await client.aclose()

        no_finance = await _login_client(rec_no_finance["username"])
        try:
            denied = await no_finance.get(f"/api/v1/patient-adjustments/patient/{p1}")
            assert denied.status_code == 403, f"{denied.status_code} {denied.text}"
        finally:
            await no_finance.aclose()

        cross_tenant = await _login_client(admin_b["username"])
        try:
            res = await cross_tenant.get(f"/api/v1/patient-adjustments/patient/{p1}")
            assert res.status_code == 404, f"{res.status_code} {res.text}"
        finally:
            await cross_tenant.aclose()

    _run_async(_run())
