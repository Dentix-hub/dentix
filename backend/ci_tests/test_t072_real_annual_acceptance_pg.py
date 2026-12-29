"""Task T-072 PG15 real annual acceptance suite (real FastAPI v2 HTTP + disposable PG15).

Verifies:
- 365 days x 3 clinics (Africa/Cairo, Asia/Riyadh, Europe/London) in 2026 via
  genuine FastAPI HTTP v2 write endpoints (NO direct business table inserts).
- 36 monthly closing snapshots reconciled with exact Decimal arithmetic against
  the untouched ``IndependentEventOracle``.
- 1,095 clinic-day flow sums via ``GET /api/v1/metrics/profitability/trend``.
- 3 full-year real HTTP CSV export reconciliations (summary, patient-accounts, expenses).
- Restricted ``NOBYPASSRLS`` tenant isolation, preserved voided rows, and audit trails.
- v2 contract fail-closed (HTTP 426) and fractional-cent Decimal precision.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from decimal import Decimal
import json
import os
from pathlib import Path
import sys
import uuid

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
os.environ.setdefault("SECRET_KEY", "dentix-t072-annual-secret-key-at-least-32-chars")

from backend.testing.simulation.t072_real_annual_harness import (
    RealAnnualAcceptanceSession,
    T072_SYNTH_PASSWORD,
    T072_YEAR,
    _ScopedTestClock,
    _get_password_hash,
    _json_money,
    _system_exec,
    _v2_headers,
    _verify_pg15_and_roles,
    parse_export_csv,
)


@pytest.fixture(scope="module")
def pg15_env():
    """Fail-closed disposable PostgreSQL 15 + restricted-role environment."""
    return _verify_pg15_and_roles()


def test_t072_real_annual_365_days_3_clinics_http_v2_and_csv_pg15(pg15_env: dict[str, str]) -> None:
    report_path_raw = os.getenv("T072_REPORT_PATH", "").strip()

    async def _run() -> dict:
        session = RealAnnualAcceptanceSession(pg15_env, year=T072_YEAR)
        try:
            clinics = await session.bootstrap_clinics()
            for clinic_meta in clinics:
                cidx = int(clinic_meta["clinic_idx"])
                for month in range(1, 13):
                    await session.run_clinic_month(cidx, month)
                await session.reconcile_clinic_csvs(cidx)
            session.verify_rls_and_audit()
            return session.build_report()
        finally:
            await session.close()

    report = asyncio.run(_run())
    if report_path_raw:
        out_path = Path(report_path_raw)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, indent=2, default=str) + "\n", encoding="utf-8")

    if report["http_failures"]:
        print("T072 first failed requests", [
            {key: event[key] for key in ("clinic", "operation", "date", "status_code")}
            for event in report["http_failures"][:5]
        ])
    counts = report["execution_counts"]
    assert counts["clinics"] == 3
    assert counts["clinic_days"] == 1095
    assert counts["daily_flow_checks"] == 1095
    assert counts["monthly_snapshots"] == 36
    assert counts["period_locks"] == 36
    assert counts["csv_reconciliations"] == 3
    assert counts["browser_checkpoints"] == 25
    assert counts["rls_checks"] == 3

    assert report["http_failures"] == [], f"Unexpected HTTP failures: {report['http_failures'][:3]}"
    assert report["first_divergence"] is None, f"First divergence: {report['first_divergence']}"
    assert report["monthly_divergences"] == [], f"Monthly divergences: {report['monthly_divergences'][:3]}"
    assert report["daily_divergences"] == [], f"Daily divergences: {report['daily_divergences'][:3]}"
    assert report["csv_divergences"] == [], f"CSV divergences: {report['csv_divergences'][:3]}"
    assert report["rls_divergences"] == [], f"RLS divergences: {report['rls_divergences']}"
    assert report["diagnostic_observations"] == []
    assert report["clock_observations"] == [], f"Clock drift observed: {report['clock_observations'][:3]}"


def test_t072_real_annual_v2_contract_fail_closed_and_decimal_precision_pg15(
    pg15_env: dict[str, str],
) -> None:
    """Verify v2 contract rejects missing headers/identity with 426 and preserves fractional cents.

    Hand-worked Decimal expectation:
    - Treatment: 500.00 - 0.00 = 500.00
    - Payment 1: 100.35
    - Payment 2: 200.40
    - Payment 3:   0.01  (subtotal payments = 300.76)
    - Refund:     50.15  (external net cash = 300.76 - 50.15 = 250.61)
    - Expense:    19.99  (cash movement = 250.61 - 19.99 = 230.62)
    - Gross receivables = 500.00 - 250.61 = 249.39
    """
    tag = uuid.uuid4().hex[:8]
    pw_hash = _get_password_hash()
    sys_url = pg15_env["system_url"]
    tid = int(
        _system_exec(
            sys_url,
            """
            INSERT INTO tenants (
                name, subscription_status, plan, is_active, created_at, total_revenue,
                backup_frequency, timezone, payment_failed_count, is_deleted,
                google_connection_status, google_connection_generation, restore_epoch
            ) VALUES (%s, 'active', 'business', TRUE, NOW(), 0, 'off', 'UTC', 0, FALSE, 'disconnected', 0, 0)
            RETURNING id
            """,
            (f"T072 Prec {tag}",),
            fetch=True,
        )[0][0]
    )
    adm_user = f"adm_prec_{tag}"
    _system_exec(
        sys_url,
        """
        INSERT INTO users (
            tenant_id, username, email, hashed_password, full_name, role,
            failed_login_attempts, is_2fa_enabled, patient_visibility_mode,
            can_view_other_doctors_history, is_active, is_deleted,
            commission_percent, fixed_salary, per_appointment_fee
        ) VALUES (%s, %s, %s, %s, 'T072 Prec Admin', 'admin', 0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 0, 0, 0)
        """,
        (tid, adm_user, f"{adm_user}@example.invalid", pw_hash),
    )
    doc_id = int(
        _system_exec(
            sys_url,
            """
            INSERT INTO users (
                tenant_id, username, email, hashed_password, full_name, role,
                failed_login_attempts, is_2fa_enabled, patient_visibility_mode,
                can_view_other_doctors_history, is_active, is_deleted,
                commission_percent, fixed_salary, per_appointment_fee
            ) VALUES (%s, %s, %s, %s, 'T072 Prec Doc', 'doctor', 0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 0, 0, 0)
            RETURNING id
            """,
            (tid, f"doc_prec_{tag}", f"doc_prec_{tag}@example.invalid", pw_hash),
            fetch=True,
        )[0][0]
    )
    p1 = int(
        _system_exec(
            sys_url,
            """
            INSERT INTO patients (tenant_id, name, phone, clinic_file_number, assigned_doctor_id, is_deleted, version, created_at)
            VALUES (%s, 'Prec P1', '01000072001', 1, %s, FALSE, 1, NOW()) RETURNING id
            """,
            (tid, doc_id),
            fetch=True,
        )[0][0]
    )
    p2 = int(
        _system_exec(
            sys_url,
            """
            INSERT INTO patients (tenant_id, name, phone, clinic_file_number, assigned_doctor_id, is_deleted, version, created_at)
            VALUES (%s, 'Prec P2', '01000072002', 2, %s, FALSE, 1, NOW()) RETURNING id
            """,
            (tid, doc_id),
            fetch=True,
        )[0][0]
    )

    async def _run() -> None:
        from backend.database import async_engine, system_async_engine
        from backend.main import app

        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
            timeout=30.0,
        )
        try:
            login_res = await client.post(
                "/api/v1/auth/token",
                data={"username": adm_user, "password": T072_SYNTH_PASSWORD},
            )
            assert login_res.status_code == 200, login_res.text
            csrf = client.cookies.get("csrf_token") or ""
            client.headers["X-CSRF-Token"] = csrf

            # Missing v2 headers / expected identity must fail closed with HTTP 426.
            assert (
                await client.post(
                    "/api/v1/payments",
                    json={"patient_id": p1, "amount": "10.00", "payment_method": "cash"},
                )
            ).status_code == 426
            assert (
                await client.post(
                    "/api/v1/payments",
                    headers=_v2_headers(csrf_token=csrf),
                    json={"patient_id": p1, "amount": "10.00", "payment_method": "cash"},
                )
            ).status_code == 426
            assert (
                await client.post(
                    "/api/v1/patient-adjustments/refund",
                    headers=_v2_headers(csrf_token=csrf),
                    json={"patient_id": p1, "amount": "1.00"},
                )
            ).status_code == 426
            assert (
                await client.post(
                    "/api/v1/patient-adjustments/transfer",
                    headers=_v2_headers(csrf_token=csrf),
                    json={"source_patient_id": p1, "destination_patient_id": p2, "amount": "1.00"},
                )
            ).status_code == 426
            assert (
                await client.post(
                    "/api/v1/expenses",
                    json={"item_name": "NoHdr", "cost": "5.00", "category": "Supplies", "date": "2026-06-15"},
                )
            ).status_code == 426

            # Fractional-cent precision round-trip (dated 2026-06-15 via scoped TestClock).
            with _ScopedTestClock(datetime(2026, 6, 15, 12, 0, 0)).activate():
                assert (
                    await client.post(
                        "/api/v1/treatments",
                        json={
                            "patient_id": p1,
                            "doctor_id": doc_id,
                            "procedure": "PrecisionFill",
                            "tooth_number": 14,
                            "cost": "500.00",
                            "discount": "0.00",
                            "status": "Done",
                            "skip_stock_check": True,
                            "idempotency_key": f"prec-t-{tag}",
                        },
                    )
                ).status_code == 200

            for idx, amt in enumerate(("100.35", "200.40", "0.01")):
                r = await client.post(
                    "/api/v1/payments",
                    headers=_v2_headers(csrf_token=csrf, key=f"prec-p-{idx}-{tag}"),
                    json={
                        "patient_id": p1,
                        "doctor_id": doc_id,
                        "amount": amt,
                        "date": "2026-06-15T12:00:00",
                        "payment_method": "cash",
                        "expected_clinic_file_number": 1,
                    },
                )
                assert r.status_code == 200, r.text

            r_ref = await client.post(
                "/api/v1/patient-adjustments/refund",
                headers=_v2_headers(csrf_token=csrf, key=f"prec-r-{tag}"),
                json={
                    "patient_id": p1,
                    "expected_clinic_file_number": 1,
                    "amount": "50.15",
                    "doctor_id": doc_id,
                    "date": "2026-06-15T12:30:00",
                },
            )
            assert r_ref.status_code == 200, r_ref.text

            r_exp = await client.post(
                "/api/v1/expenses",
                headers=_v2_headers(csrf_token=csrf, key=f"prec-e-{tag}"),
                json={
                    "item_name": "Precision Tape",
                    "cost": "19.99",
                    "category": "Supplies",
                    "date": "2026-06-15",
                },
            )
            assert r_exp.status_code == 200, r_exp.text

            stats = await client.get(
                "/api/v1/accounting/comprehensive-stats",
                params={"start_date": "2026-06-01", "end_date": "2026-06-30"},
            )
            assert stats.status_code == 200, stats.text
            d = stats.json()["data"]
            assert _json_money(d["cash_view"]["external_collections_net"]) == Decimal("250.61")
            assert _json_money(d["cash_view"]["expenses"]) == Decimal("19.99")
            assert _json_money(d["cash_view"]["net_cash_movement"]) == Decimal("230.62")
            assert _json_money(d["income"]["gross_receivables"]) == Decimal("249.39")

            csv_res = await client.get(
                "/api/v1/financials/reports/summary/export.csv",
                params={"start_date": "2026-06-01", "end_date": "2026-06-30", "locale": "en"},
            )
            assert csv_res.status_code == 200
            _, rows = parse_export_csv(csv_res.content)
            metric_map = {row["Metric"]: _json_money(row["Value"]) for row in rows}
            assert metric_map["Net invoiced"] == Decimal("500.00")
            assert metric_map["Collected"] == Decimal("250.61")
            assert metric_map["Manual expenses"] == Decimal("19.99")
        finally:
            await client.aclose()
            await async_engine.dispose()
            if system_async_engine is not None:
                await system_async_engine.dispose()

    asyncio.run(_run())
