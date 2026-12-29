"""Task T-072 real annual acceptance HTTP harness (test infrastructure only).

Runs 365 days (2026-01-01..2026-12-31) across 3 clinics in Africa/Cairo,
Asia/Riyadh, and Europe/London using:
- Genuine FastAPI routing, middleware, CSRF, RLS, and v2 financial write
  contracts (``X-Client-Contract-Version: 2``, ``Idempotency-Key``,
  ``X-Tenant-Restore-Epoch``, explicit ``expected_clinic_file_number``).
- Synthetic bootstrap setup ONLY for tenants, users, patients, and laboratories
  via ``SYSTEM_DATABASE_URL`` with DB-generated IDs (zero hardcoded IDs).
- Exact ``Decimal`` reconciliation against the untouched
  ``IndependentEventOracle`` and ``find_first_divergence``.
- Real HTTP full-year CSV export downloads (summary, patient-accounts, expenses).
- Restricted ``NOBYPASSRLS`` tenant isolation and audit-trail verification.

Also exposes a JSON-lines CLI mode so Playwright executes lockstep month-by-month
with the real built React frontend and live ``uvicorn`` server.
"""

from __future__ import annotations

import asyncio
from calendar import monthrange
from contextlib import contextmanager
import csv
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
import hashlib
from io import StringIO
import json
import os
from pathlib import Path
import re
import sys
from typing import Any
from urllib.parse import parse_qs, urlparse
import uuid
from zoneinfo import ZoneInfo

import httpx
import psycopg2

from backend.testing.clock import TestClock
from backend.testing.oracle.decimal_math import round_money, to_decimal
from backend.testing.oracle.event_oracle import (
    IndependentEventOracle,
    find_first_divergence,
)

T072_YEAR = 2026
T072_SYNTH_PASSWORD = os.getenv("T072_SYNTH_PASSWORD", "Dentix-T072!Annual_2026")

# Matches existing PR-23 distribution: 9 + 8 + 8 = 25 distinct UI checkpoints.
T072_CLINIC_SPECS: tuple[tuple[str, str, tuple[int, ...]], ...] = (
    ("Cairo Clinic", "Africa/Cairo", (1, 2, 3, 4, 6, 8, 10, 11, 12)),
    ("Riyadh Clinic", "Asia/Riyadh", (1, 2, 4, 6, 8, 9, 11, 12)),
    ("London Clinic", "Europe/London", (1, 3, 5, 7, 9, 10, 11, 12)),
)

_CACHED_PASSWORD_HASH: str | None = None


def _get_password_hash() -> str:
    global _CACHED_PASSWORD_HASH
    if _CACHED_PASSWORD_HASH is None:
        from backend.auth import get_password_hash

        _CACHED_PASSWORD_HASH = get_password_hash(T072_SYNTH_PASSWORD)
    return _CACHED_PASSWORD_HASH


def _sync_pg_url(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://", 1)


def _clinic_noon_utc_naive(local_d: date, tz_name: str) -> datetime:
    """Return UTC-naive timestamp for 12:00 local clinic time (DST-safe)."""
    tz = ZoneInfo(tz_name)
    local_dt = datetime.combine(local_d, time(12, 0), tzinfo=tz)
    return local_dt.astimezone(timezone.utc).replace(tzinfo=None)


def _json_money(value: Any) -> Decimal:
    """Convert a JSON numeric or string payload value to quantized Decimal."""
    if value is None:
        raise ValueError("Expected monetary value, got None.")
    if isinstance(value, bool):
        raise TypeError("Boolean is not a valid monetary value.")
    return round_money(str(value))


def _v2_headers(
    *,
    csrf_token: str,
    key: str | None = None,
    restore_epoch: int = 0,
) -> dict[str, str]:
    headers = {
        "X-Client-Contract-Version": "2",
        "Idempotency-Key": key or f"t072-idem-{uuid.uuid4().hex[:16]}",
        "X-Tenant-Restore-Epoch": str(restore_epoch),
    }
    if csrf_token:
        headers["X-CSRF-Token"] = csrf_token
    return headers


def _verify_pg15_and_roles() -> dict[str, str]:
    """Fail closed unless running on disposable PostgreSQL 15 with restricted roles."""
    from backend.core.disposable_target_guard import (
        DISPOSABLE_SOCKET_PREFIX,
        SENTINEL_SCHEMA,
        SHARED_SENTINEL_TABLE,
        verify_disposable_postgres_target,
    )
    from backend.core.target_guard import FORBIDDEN_HOST_PATTERNS, UnsafeTargetError

    app_url = os.getenv("DATABASE_URL", "").strip()
    sys_url = os.getenv("SYSTEM_DATABASE_URL", "").strip()
    if not app_url.startswith(("postgresql://", "postgres://", "postgresql+asyncpg://")):
        raise RuntimeError("DATABASE_URL must be a PostgreSQL 15 URL.")
    if not sys_url.startswith(("postgresql://", "postgres://", "postgresql+asyncpg://")):
        raise RuntimeError("SYSTEM_DATABASE_URL must be a PostgreSQL 15 URL.")

    sync_app = _sync_pg_url(app_url)
    sync_sys = _sync_pg_url(sys_url)

    for raw in (sync_app, sync_sys):
        parsed = urlparse(raw)
        host = (parsed.hostname or "").lower()
        socket_host = (parse_qs(parsed.query).get("host") or [""])[0]
        for pattern in FORBIDDEN_HOST_PATTERNS:
            if host and re.search(pattern, host):
                raise RuntimeError(f"Refusing forbidden database host '{host}'.")
            if socket_host and re.search(pattern, socket_host.lower()):
                raise RuntimeError("Refusing forbidden database socket host.")
        if host and host not in {"127.0.0.1", "localhost", "::1"}:
            raise RuntimeError(f"Refusing non-loopback database host '{host}'.")
        if not host and (
            not socket_host.startswith(DISPOSABLE_SOCKET_PREFIX) or ".." in socket_host
        ):
            raise RuntimeError(f"Refusing non-disposable socket host '{socket_host}'.")

    with psycopg2.connect(sync_sys) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT current_database(),
                       (SELECT oid FROM pg_database WHERE datname = current_database()),
                       current_setting('cluster_name', true),
                       inet_server_port(),
                       pg_postmaster_start_time()
                """
            )
            sys_identity = tuple(cur.fetchone())
            db_name = str(sys_identity[0] or "")
            cur.execute(
                """
                SELECT (to_regclass(%s) IS NOT NULL)
                    OR (to_regclass(%s) IS NOT NULL)
                """,
                (
                    f"{SENTINEL_SCHEMA}.{SHARED_SENTINEL_TABLE}",
                    f"public.{SHARED_SENTINEL_TABLE}",
                ),
            )
            if bool(cur.fetchone()[0]):
                raise RuntimeError("Shared-target sentinel detected; refusing T-072 run.")
            cur.execute(
                "SELECT current_user, rolbypassrls FROM pg_roles WHERE rolname = current_user"
            )
            sys_role, sys_bypass = cur.fetchone()
    if not sys_bypass:
        raise RuntimeError(f"SYSTEM_DATABASE_URL role {sys_role} must have BYPASSRLS.")

    with psycopg2.connect(sync_app) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT current_database(),
                       (SELECT oid FROM pg_database WHERE datname = current_database()),
                       current_setting('cluster_name', true),
                       inet_server_port(),
                       pg_postmaster_start_time()
                """
            )
            app_identity = tuple(cur.fetchone())
            cur.execute("SHOW server_version")
            ver_str = str(cur.fetchone()[0])
            cur.execute("SHOW server_version_num")
            ver_num = int(cur.fetchone()[0])
            cur.execute(
                "SELECT current_user, rolbypassrls, rolsuper FROM pg_roles WHERE rolname = current_user"
            )
            app_role, app_bypass, app_super = cur.fetchone()

    if app_identity != sys_identity:
        raise RuntimeError("DATABASE_URL and SYSTEM_DATABASE_URL target different DB instances.")
    if not (150000 <= ver_num < 160000):
        raise RuntimeError(f"T-072 requires PostgreSQL 15; connected to {ver_str}.")
    if app_bypass or app_super:
        raise RuntimeError(
            f"DATABASE_URL must use a restricted NOBYPASSRLS non-superuser role; got {app_role}."
        )

    try:
        verify_disposable_postgres_target(sync_sys)
    except UnsafeTargetError as exc:
        parsed_sys = urlparse(sync_sys)
        is_ephemeral_ci = (
            os.getenv("CI", "").lower() == "true"
            and os.getenv("ENVIRONMENT", "").lower() == "test"
            and (parsed_sys.hostname or "").lower() in {"127.0.0.1", "localhost"}
            and db_name in {"dentix_test", "dentix_e2e", "dentix_rls_concurrency"}
        )
        if not is_ephemeral_ci:
            raise RuntimeError(
                f"Refusing unverified non-disposable database '{db_name}': {exc}"
            ) from exc

    return {
        "app_url": sync_app,
        "system_url": sync_sys,
        "server_version": ver_str,
        "server_version_num": str(ver_num),
        "app_role": str(app_role),
        "system_role": str(sys_role),
    }


def _system_exec(
    system_url: str,
    sql: str,
    params: tuple[Any, ...] = (),
    *,
    fetch: bool = False,
) -> list[tuple[Any, ...]]:
    with psycopg2.connect(system_url) as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall() if fetch else []
        conn.commit()
    return rows


def _restricted_read(
    app_url: str,
    tenant_id: int,
    sql: str,
    params: tuple[Any, ...] = (),
) -> list[tuple[Any, ...]]:
    with psycopg2.connect(app_url) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT set_config('rls.bypass_rls', 'false', true)")
            cur.execute("SELECT set_config('rls.tenant_id', %s, true)", (str(tenant_id),))
            cur.execute(sql, params)
            rows = cur.fetchall()
        conn.rollback()
    return rows


def _make_clock_datetime_cls(clock: TestClock) -> type[datetime]:
    """Create a datetime subclass returning ``clock.now_utc()`` from ``.now()``."""

    class _ClockDateTime(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            current = clock.now_utc()
            if tz is None:
                return current.replace(tzinfo=None)
            return current.astimezone(tz)

    return _ClockDateTime


class _ScopedTestClock:
    """Patches ONLY the 5 domain timestamp sites; leaves JWT auth wall-clock untouched."""

    def __init__(self, initial_utc: datetime) -> None:
        self.clock = TestClock(initial_utc)
        self._saved: list[tuple[Any, str, Any]] = []
        self._active = False

    def set_utc_naive(self, dt_naive: datetime) -> None:
        self.clock.set_utc(dt_naive.replace(tzinfo=timezone.utc))

    @contextmanager
    def activate(self):
        from backend.models import clinical as clinical_models
        from backend.services import (
            billing_service,
            commission_service,
            patient_account_adjustment_service,
        )
        from backend.utils import tenant_time

        self.clock.activate()
        clock_dt = _make_clock_datetime_cls(self.clock)

        def _fake_utc_now_naive() -> datetime:
            return self.clock.now_utc().replace(tzinfo=None)

        targets: list[tuple[Any, str, Any]] = [
            (clinical_models, "datetime", clock_dt),
            (tenant_time, "datetime", clock_dt),
            (billing_service, "datetime", clock_dt),
            (billing_service, "utc_now_naive", _fake_utc_now_naive),
            # Patch helper (not module datetime) so isinstance(tx_date, datetime) stays True.
            (commission_service, "_utc_now_naive", _fake_utc_now_naive),
            (patient_account_adjustment_service, "utc_now_naive", _fake_utc_now_naive),
        ]
        self._saved = [(mod, attr, getattr(mod, attr)) for mod, attr, _ in targets]
        for mod, attr, replacement in targets:
            setattr(mod, attr, replacement)
        self._active = True
        try:
            yield self
        finally:
            for mod, attr, original in reversed(self._saved):
                setattr(mod, attr, original)
            self._saved = []
            self._active = False


def parse_export_csv(raw_bytes: bytes) -> tuple[dict[str, str], list[dict[str, str]]]:
    """Parse a Dentix UTF-8-BOM CSV export with metadata header + blank separator."""
    text = raw_bytes.decode("utf-8-sig")
    reader = csv.reader(StringIO(text, newline=""))
    all_rows = list(reader)

    metadata: dict[str, str] = {}
    header_idx = 0
    for idx, row in enumerate(all_rows):
        if not row or all(cell == "" for cell in row):
            header_idx = idx + 1
            break
        if len(row) >= 2:
            metadata[row[0]] = row[1]
    else:
        return {}, []

    if header_idx >= len(all_rows):
        return metadata, []

    headers = all_rows[header_idx]
    records: list[dict[str, str]] = []
    for row in all_rows[header_idx + 1 :]:
        if not row:
            continue
        records.append(
            {headers[col_i]: (row[col_i] if col_i < len(row) else "") for col_i in range(len(headers))}
        )
    return metadata, records


@dataclass
class _ClinicState:
    clinic_idx: int
    clinic_name: str
    timezone_name: str
    checkpoint_months: tuple[int, ...]
    tenant_id: int
    admin_id: int
    admin_username: str
    doctor_id: int
    patient_ids: list[int]
    patient_file_numbers: dict[int, int]
    lab_id: int
    client: httpx.AsyncClient
    csrf_token: str
    oracle: IndependentEventOracle = field(default_factory=IndependentEventOracle)
    daily_ledger: dict[str, dict[str, Decimal]] = field(default_factory=dict)
    ytd_net_production: Decimal = Decimal("0.00")
    ytd_external_cash: Decimal = Decimal("0.00")
    ytd_expenses: Decimal = Decimal("0.00")
    ytd_lab_incurred: Decimal = Decimal("0.00")
    ytd_lab_paid: Decimal = Decimal("0.00")
    completed_months: set[int] = field(default_factory=set)
    csv_summary: dict[str, Any] | None = None
    last_treatment_date_sample: str | None = None
    last_lab_order_date_sample: str | None = None


class RealAnnualAcceptanceSession:
    """Stateful real-FastAPI v2 HTTP annual acceptance session for T-072."""

    def __init__(self, pg_env: dict[str, str], *, year: int = T072_YEAR) -> None:
        self.pg_env = pg_env
        self.year = year
        self.clinics: list[_ClinicState] = []
        self.execution_counts: dict[str, int] = {
            "clinics": 0,
            "clinic_days": 0,
            "treatments": 0,
            "payments": 0,
            "voids": 0,
            "refunds": 0,
            "transfers": 0,
            "expenses": 0,
            "lab_orders": 0,
            "lab_payments": 0,
            "period_locks": 0,
            "monthly_snapshots": 0,
            "daily_flow_checks": 0,
            "csv_reconciliations": 0,
            "rls_checks": 0,
            "browser_checkpoints": 0,
        }
        self.oracle_timeline: list[dict[str, Any]] = []
        self.observed_timeline: list[dict[str, Any]] = []
        self.monthly_divergences: list[dict[str, Any]] = []
        self.daily_divergences: list[dict[str, Any]] = []
        self.csv_divergences: list[dict[str, Any]] = []
        self.rls_divergences: list[dict[str, Any]] = []
        self.http_failures: list[dict[str, Any]] = []
        self.clock_observations: list[dict[str, Any]] = []
        self.diagnostic_observations: list[dict[str, Any]] = []
        self.browser_checkpoints: list[dict[str, Any]] = []
        self._tag = uuid.uuid4().hex[:8]

    async def _login_client(self, username: str) -> tuple[httpx.AsyncClient, str]:
        from backend.main import app

        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
            timeout=60.0,
        )
        res = await client.post(
            "/api/v1/auth/token",
            data={"username": username, "password": T072_SYNTH_PASSWORD},
        )
        if res.status_code != 200:
            await client.aclose()
            raise RuntimeError(
                f"Real login failed for {username}: status={res.status_code} body={res.text[:400]}"
            )
        csrf = client.cookies.get("csrf_token") or ""
        if csrf:
            client.headers["X-CSRF-Token"] = csrf
        return client, csrf

    def _record_http_failure(
        self,
        clinic: _ClinicState,
        op: str,
        day_str: str,
        res: httpx.Response,
    ) -> None:
        self.http_failures.append(
            {
                "clinic": clinic.clinic_name,
                "operation": op,
                "date": day_str,
                "status_code": res.status_code,
                "detail": res.text[:500],
            }
        )

    async def bootstrap_clinics(self) -> list[dict[str, Any]]:
        """Seed ONLY synthetic tenant/user/patient/lab bootstrap rows, then log in via HTTP."""
        pw_hash = _get_password_hash()
        system_url = self.pg_env["system_url"]
        bootstrapped: list[dict[str, Any]] = []

        for clinic_idx, (clinic_name, tz_name, cp_months) in enumerate(T072_CLINIC_SPECS):
            suffix = f"t072_{self._tag}_c{clinic_idx}"
            with psycopg2.connect(system_url) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO tenants (
                            name, subscription_status, plan, is_active,
                            created_at, total_revenue, backup_frequency, timezone,
                            payment_failed_count, is_deleted, google_connection_status,
                            google_connection_generation, restore_epoch
                        ) VALUES (
                            %s, 'active', 'business', TRUE,
                            NOW() - INTERVAL '120 days', 0, 'off', 'UTC',
                            0, FALSE, 'disconnected', 0, 0
                        )
                        RETURNING id
                        """,
                        (f"{clinic_name} {suffix}",),
                    )
                    tenant_id = int(cur.fetchone()[0])

                    admin_user = f"adm_{suffix}"
                    cur.execute(
                        """
                        INSERT INTO users (
                            tenant_id, username, email, hashed_password, full_name, role,
                            failed_login_attempts, is_2fa_enabled,
                            patient_visibility_mode, can_view_other_doctors_history,
                            is_active, is_deleted, commission_percent, fixed_salary, per_appointment_fee
                        ) VALUES (
                            %s, %s, %s, %s, %s, 'admin',
                            0, FALSE, 'all_assigned', TRUE,
                            TRUE, FALSE, 0, 0, 0
                        )
                        RETURNING id
                        """,
                        (tenant_id, admin_user, f"{admin_user}@example.invalid", pw_hash, f"{clinic_name} Admin"),
                    )
                    admin_id = int(cur.fetchone()[0])

                    doc_user = f"doc_{suffix}"
                    cur.execute(
                        """
                        INSERT INTO users (
                            tenant_id, username, email, hashed_password, full_name, role,
                            failed_login_attempts, is_2fa_enabled,
                            patient_visibility_mode, can_view_other_doctors_history,
                            is_active, is_deleted, commission_percent, fixed_salary, per_appointment_fee
                        ) VALUES (
                            %s, %s, %s, %s, %s, 'doctor',
                            0, FALSE, 'all_assigned', TRUE,
                            TRUE, FALSE, 25, 0, 0
                        )
                        RETURNING id
                        """,
                        (tenant_id, doc_user, f"{doc_user}@example.invalid", pw_hash, f"Dr {clinic_name}"),
                    )
                    doctor_id = int(cur.fetchone()[0])

                    patient_ids: list[int] = []
                    patient_file_numbers: dict[int, int] = {}
                    for file_num in (1, 2, 3, 4):
                        cur.execute(
                            """
                            INSERT INTO patients (
                                tenant_id, name, phone, clinic_file_number, assigned_doctor_id,
                                is_deleted, version, created_at
                            ) VALUES (%s, %s, %s, %s, %s, FALSE, 1, NOW())
                            RETURNING id
                            """,
                            (
                                tenant_id,
                                f"{clinic_name} P{file_num}",
                                f"010{tenant_id % 10000:04d}{file_num:04d}",
                                file_num,
                                doctor_id,
                            ),
                        )
                        pid = int(cur.fetchone()[0])
                        patient_ids.append(pid)
                        patient_file_numbers[pid] = file_num

                    cur.execute(
                        """
                        INSERT INTO laboratories (tenant_id, name, is_active, created_at)
                        VALUES (%s, %s, TRUE, NOW())
                        RETURNING id
                        """,
                        (tenant_id, f"{clinic_name} Lab"),
                    )
                    lab_id = int(cur.fetchone()[0])
                conn.commit()

            client, csrf = await self._login_client(admin_user)

            # Configure clinic timezone via genuine HTTP endpoint.
            tz_res = await client.put(
                "/api/v1/stats/timezone",
                headers={"X-CSRF-Token": csrf} if csrf else {},
                json={"timezone": tz_name},
            )
            if tz_res.status_code != 200:
                raise RuntimeError(
                    f"PUT /api/v1/stats/timezone failed for {clinic_name}: "
                    f"{tz_res.status_code} {tz_res.text[:400]}"
                )

            # Create doctor compensation policy via genuine HTTP endpoint.
            pol_res = await client.post(
                "/api/v1/accounting/doctor-policies",
                headers={"X-CSRF-Token": csrf} if csrf else {},
                json={
                    "doctor_id": doctor_id,
                    "model": "earned_allocations",
                    "rate": "0.2500",
                    "effective_from": f"{self.year:04d}-01-01",
                    "policy_ref": f"t072-{tenant_id}-v1",
                },
            )
            if pol_res.status_code != 200:
                raise RuntimeError(
                    f"POST /api/v1/accounting/doctor-policies failed for {clinic_name}: "
                    f"{pol_res.status_code} {pol_res.text[:400]}"
                )

            state = _ClinicState(
                clinic_idx=clinic_idx,
                clinic_name=clinic_name,
                timezone_name=tz_name,
                checkpoint_months=cp_months,
                tenant_id=tenant_id,
                admin_id=admin_id,
                admin_username=admin_user,
                doctor_id=doctor_id,
                patient_ids=patient_ids,
                patient_file_numbers=patient_file_numbers,
                lab_id=lab_id,
                client=client,
                csrf_token=csrf,
            )
            self.clinics.append(state)
            self.execution_counts["clinics"] += 1
            bootstrapped.append(
                {
                    "clinic_idx": clinic_idx,
                    "clinic_name": clinic_name,
                    "timezone": tz_name,
                    "tenant_id": tenant_id,
                    "admin_username": admin_user,
                    "checkpoint_months": list(cp_months),
                }
            )

        return bootstrapped

    async def run_clinic_month(self, clinic_idx: int, month: int) -> dict[str, Any]:
        """Execute every calendar day of ``month`` via genuine v2 HTTP endpoints and close period."""
        clinic = self.clinics[clinic_idx]
        if month in clinic.completed_months:
            raise ValueError(f"Clinic {clinic_idx} month {month} already executed.")

        # Each simulated quarter starts with a real login. A long run can outlive
        # the bootstrap session. Never replay a failed business operation.
        if month in (1, 4, 7, 10):
            await clinic.client.aclose()
            clinic.client, clinic.csrf_token = await self._login_client(clinic.admin_username)

        start_of_year = date(self.year, 1, 1)
        last_dom = monthrange(self.year, month)[1]
        month_start = date(self.year, month, 1)
        month_end = date(self.year, month, last_dom)
        period_month = f"{self.year:04d}-{month:02d}"

        month_net_prod = Decimal("0.00")
        month_ext_cash = Decimal("0.00")
        month_expenses = Decimal("0.00")
        month_lab_incurred = Decimal("0.00")
        month_lab_paid = Decimal("0.00")
        expected_days: dict[str, dict[str, Decimal]] = {}

        init_ts = _clinic_noon_utc_naive(month_start, clinic.timezone_name)
        scoped_clock = _ScopedTestClock(init_ts)

        with scoped_clock.activate():
            for dom in range(1, last_dom + 1):
                local_d = date(self.year, month, dom)
                day_iso = local_d.isoformat()
                day_idx = (local_d - start_of_year).days
                ts = _clinic_noon_utc_naive(local_d, clinic.timezone_name)
                scoped_clock.set_utc_naive(ts)

                self.execution_counts["clinic_days"] += 1
                day_net_prod = Decimal("0.00")
                day_ext_cash = Decimal("0.00")
                day_exp = Decimal("0.00")

                # Non-zero credit liability schedule on P4 (file #4):
                # Day 1 (Jan 2): advance payment 350.00 -> credit = 350.00 (Jan-Jun).
                # Day 181 (Jul 1): treatment charge 100.00 -> credit = 250.00 (Jul-Dec).
                p4 = clinic.patient_ids[3]
                if day_idx == 1:
                    adv_amt = Decimal("350.00")
                    adv_res = await clinic.client.post(
                        "/api/v1/payments",
                        headers=_v2_headers(
                            csrf_token=clinic.csrf_token,
                            key=f"t072-adv-{clinic_idx}-{day_idx}",
                        ),
                        json={
                            "patient_id": p4,
                            "doctor_id": clinic.doctor_id,
                            "amount": str(adv_amt),
                            "date": ts.isoformat(),
                            "payment_method": "cash",
                            "expected_clinic_file_number": clinic.patient_file_numbers[p4],
                            "notes": "T-072 advance credit deposit",
                        },
                    )
                    if adv_res.status_code != 200:
                        self._record_http_failure(clinic, "payment.advance", day_iso, adv_res)
                    else:
                        clinic.oracle.record_payment(
                            payment_id=f"ADV-{clinic.tenant_id}-{day_idx}",
                            patient_id=p4,
                            amount=adv_amt,
                        )
                        day_ext_cash = round_money(day_ext_cash + adv_amt)
                        self.execution_counts["payments"] += 1

                if day_idx == 181:
                    draw_gross = Decimal("100.00")
                    draw_res = await clinic.client.post(
                        "/api/v1/treatments",
                        headers={"X-CSRF-Token": clinic.csrf_token} if clinic.csrf_token else {},
                        json={
                            "patient_id": p4,
                            "doctor_id": clinic.doctor_id,
                            "procedure": "Consultation",
                            "tooth_number": 12,
                            "cost": str(draw_gross),
                            "discount": "0.00",
                            "status": "Done",
                            "skip_stock_check": True,
                            "idempotency_key": f"t072-draw-{clinic_idx}-{day_idx}",
                        },
                    )
                    if draw_res.status_code != 200:
                        self._record_http_failure(clinic, "treatment.drawdown", day_iso, draw_res)
                    else:
                        clinic.oracle.record_charge(p4, draw_gross, Decimal("0.00"))
                        day_net_prod = round_money(day_net_prod + draw_gross)
                        self.execution_counts["treatments"] += 1

                # Core PR-23 daily schedule on P1..P3 (file #1..#3)
                pid = clinic.patient_ids[(day_idx + clinic_idx) % 3]
                file_num = clinic.patient_file_numbers[pid]
                gross = Decimal(200 + ((day_idx + clinic_idx * 3) % 5) * 50)
                discount = Decimal("20.00") if (day_idx + clinic_idx) % 4 == 0 else Decimal("0.00")
                pay_amt = Decimal(150 + ((day_idx + clinic_idx) % 4) * 60)

                # 1. Treatment via genuine HTTP POST /api/v1/treatments
                tr_res = await clinic.client.post(
                    "/api/v1/treatments",
                    headers={"X-CSRF-Token": clinic.csrf_token} if clinic.csrf_token else {},
                    json={
                        "patient_id": pid,
                        "doctor_id": clinic.doctor_id,
                        "procedure": "Restorative",
                        "tooth_number": 11,
                        "cost": str(gross),
                        "discount": str(discount),
                        "status": "Done",
                        "skip_stock_check": True,
                        "idempotency_key": f"t072-t-{clinic_idx}-{day_idx}",
                    },
                )
                if tr_res.status_code != 200:
                    self._record_http_failure(clinic, "treatment.create", day_iso, tr_res)
                else:
                    tr_data = tr_res.json().get("data") or {}
                    tr_date_raw = str(tr_data.get("date") or "")
                    clinic.last_treatment_date_sample = tr_date_raw
                    if not tr_date_raw.startswith(day_iso) and not tr_date_raw.startswith(
                        ts.date().isoformat()
                    ):
                        self.clock_observations.append(
                            {
                                "clinic": clinic.clinic_name,
                                "entity": "treatment",
                                "local_date": day_iso,
                                "expected_utc": ts.isoformat(),
                                "observed_date": tr_date_raw,
                            }
                        )
                    clinic.oracle.record_charge(pid, gross, discount)
                    day_net_prod = round_money(day_net_prod + gross - discount)
                    self.execution_counts["treatments"] += 1

                # 2. Payment via genuine v2 HTTP POST /api/v1/payments
                pay_res = await clinic.client.post(
                    "/api/v1/payments",
                    headers=_v2_headers(
                        csrf_token=clinic.csrf_token,
                        key=f"t072-p-{clinic_idx}-{day_idx}",
                    ),
                    json={
                        "patient_id": pid,
                        "doctor_id": clinic.doctor_id,
                        "amount": str(pay_amt),
                        "date": ts.isoformat(),
                        "payment_method": "cash",
                        "expected_clinic_file_number": file_num,
                    },
                )
                created_payment_id: int | None = None
                ora_pay_id = f"PAY-{clinic.tenant_id}-{day_idx}"
                if pay_res.status_code != 200:
                    self._record_http_failure(clinic, "payment.create", day_iso, pay_res)
                else:
                    pay_data = pay_res.json().get("data") or {}
                    created_payment_id = int(pay_data["id"])
                    clinic.oracle.record_payment(
                        payment_id=ora_pay_id,
                        patient_id=pid,
                        amount=pay_amt,
                    )
                    day_ext_cash = round_money(day_ext_cash + pay_amt)
                    self.execution_counts["payments"] += 1

                # 3. Every 30th day: void + refund + internal transfer + manual expense
                if day_idx > 0 and day_idx % 30 == 0:
                    if created_payment_id is not None:
                        void_res = await clinic.client.post(
                            f"/api/v1/payments/{created_payment_id}/void",
                            headers=_v2_headers(
                                csrf_token=clinic.csrf_token,
                                key=f"t072-v-{clinic_idx}-{day_idx}",
                            ),
                            json={"reason": f"t072_void_day_{day_idx}"},
                        )
                        if void_res.status_code != 200:
                            self._record_http_failure(clinic, "payment.void", day_iso, void_res)
                        else:
                            clinic.oracle.void_payment(payment_id=ora_pay_id)
                            day_ext_cash = round_money(day_ext_cash - pay_amt)
                            self.execution_counts["voids"] += 1

                    p0, p1 = clinic.patient_ids[0], clinic.patient_ids[1]
                    refund_amt = Decimal("25.00")
                    ref_res = await clinic.client.post(
                        "/api/v1/patient-adjustments/refund",
                        headers=_v2_headers(
                            csrf_token=clinic.csrf_token,
                            key=f"t072-r-{clinic_idx}-{day_idx}",
                        ),
                        json={
                            "patient_id": p0,
                            "expected_clinic_file_number": clinic.patient_file_numbers[p0],
                            "amount": str(refund_amt),
                            "doctor_id": clinic.doctor_id,
                            "date": ts.isoformat(),
                            "notes": f"T072 refund {day_idx}",
                        },
                    )
                    if ref_res.status_code != 200:
                        self._record_http_failure(clinic, "adjustment.refund", day_iso, ref_res)
                    else:
                        clinic.oracle.record_adjustment(
                            adjustment_type="refund",
                            patient_id=p0,
                            amount=refund_amt,
                        )
                        day_ext_cash = round_money(day_ext_cash - refund_amt)
                        self.execution_counts["refunds"] += 1

                    xfer_amt = Decimal("15.00")
                    xfer_res = await clinic.client.post(
                        "/api/v1/patient-adjustments/transfer",
                        headers=_v2_headers(
                            csrf_token=clinic.csrf_token,
                            key=f"t072-x-{clinic_idx}-{day_idx}",
                        ),
                        json={
                            "source_patient_id": p0,
                            "destination_patient_id": p1,
                            "source_expected_clinic_file_number": clinic.patient_file_numbers[p0],
                            "destination_expected_clinic_file_number": clinic.patient_file_numbers[p1],
                            "amount": str(xfer_amt),
                            "source_doctor_id": clinic.doctor_id,
                            "destination_doctor_id": clinic.doctor_id,
                            "date": ts.isoformat(),
                            "notes": f"T072 xfer {day_idx}",
                        },
                    )
                    if xfer_res.status_code != 200:
                        self._record_http_failure(clinic, "adjustment.transfer", day_iso, xfer_res)
                    else:
                        clinic.oracle.record_adjustment(
                            adjustment_type="transfer",
                            patient_id=p0,
                            counterparty_patient_id=p1,
                            amount=xfer_amt,
                        )
                        self.execution_counts["transfers"] += 1

                    exp_amt = Decimal("80.00")
                    exp_res = await clinic.client.post(
                        "/api/v1/expenses",
                        headers=_v2_headers(
                            csrf_token=clinic.csrf_token,
                            key=f"t072-e-{clinic_idx}-{day_idx}",
                        ),
                        json={
                            "item_name": f"Supplies Day {day_idx}",
                            "cost": str(exp_amt),
                            "category": "Supplies",
                            "date": day_iso,
                        },
                    )
                    if exp_res.status_code != 200:
                        self._record_http_failure(clinic, "expense.create", day_iso, exp_res)
                    else:
                        clinic.oracle.record_expense(exp_amt)
                        day_exp = round_money(day_exp + exp_amt)
                        self.execution_counts["expenses"] += 1

                # 4. Every 45th day: lab order + lab payment
                if day_idx > 0 and day_idx % 45 == 0:
                    lab_cost = Decimal("120.00")
                    lo_res = await clinic.client.post(
                        "/api/v1/lab-orders",
                        headers={"X-CSRF-Token": clinic.csrf_token} if clinic.csrf_token else {},
                        json={
                            "patient_id": pid,
                            "laboratory_id": clinic.lab_id,
                            "work_type": "Crown",
                            "cost": str(lab_cost),
                            "price_to_patient": "0.00",
                            "status": "completed",
                        },
                    )
                    if lo_res.status_code != 200:
                        self._record_http_failure(clinic, "lab_order.create", day_iso, lo_res)
                    else:
                        lo_data = lo_res.json().get("data") or {}
                        order_id = int(lo_data["id"])
                        lo_date_raw = str(lo_data.get("order_date") or "")
                        clinic.last_lab_order_date_sample = lo_date_raw
                        if not lo_date_raw.startswith(day_iso) and not lo_date_raw.startswith(
                            ts.date().isoformat()
                        ):
                            self.clock_observations.append(
                                {
                                    "clinic": clinic.clinic_name,
                                    "entity": "lab_order",
                                    "local_date": day_iso,
                                    "expected_utc": ts.isoformat(),
                                    "observed_date": lo_date_raw,
                                }
                            )
                        clinic.oracle.record_lab_cost(lab_cost)
                        month_lab_incurred = round_money(month_lab_incurred + lab_cost)
                        self.execution_counts["lab_orders"] += 1

                        lp_res = await clinic.client.post(
                            f"/api/v1/laboratories/{clinic.lab_id}/payments",
                            headers=_v2_headers(
                                csrf_token=clinic.csrf_token,
                                key=f"t072-lp-{clinic_idx}-{day_idx}",
                            ),
                            json={
                                "laboratory_id": clinic.lab_id,
                                "lab_order_id": order_id,
                                "amount": str(lab_cost),
                                "method": "Cash",
                                "date": ts.isoformat(),
                            },
                        )
                        if lp_res.status_code != 200:
                            self._record_http_failure(clinic, "lab_payment.create", day_iso, lp_res)
                        else:
                            clinic.oracle.record_lab_payment(lab_cost)
                            month_lab_paid = round_money(month_lab_paid + lab_cost)
                            self.execution_counts["lab_payments"] += 1

                expected_days[day_iso] = {
                    "net_production": day_net_prod,
                    "external_cash": day_ext_cash,
                    "expenses": day_exp,
                }
                clinic.daily_ledger[day_iso] = expected_days[day_iso]
                month_net_prod = round_money(month_net_prod + day_net_prod)
                month_ext_cash = round_money(month_ext_cash + day_ext_cash)
                month_expenses = round_money(month_expenses + day_exp)

            # Advance +1h past month-end noon so closed_at > voided_at even on day 30/60/.../360.
            close_ts = _clinic_noon_utc_naive(month_end, clinic.timezone_name) + timedelta(hours=1)
            scoped_clock.set_utc_naive(close_ts)

            close_res = await clinic.client.post(
                f"/api/v1/accounting/period-locks/{period_month}/close",
                headers={"X-CSRF-Token": clinic.csrf_token} if clinic.csrf_token else {},
                json={"notes": f"T-072 monthly close {period_month}"},
            )
            if close_res.status_code != 200:
                self._record_http_failure(clinic, "period_lock.close", month_end.isoformat(), close_res)
            else:
                self.execution_counts["period_locks"] += 1

        clinic.ytd_net_production = round_money(clinic.ytd_net_production + month_net_prod)
        clinic.ytd_external_cash = round_money(clinic.ytd_external_cash + month_ext_cash)
        clinic.ytd_expenses = round_money(clinic.ytd_expenses + month_expenses)
        clinic.ytd_lab_incurred = round_money(clinic.ytd_lab_incurred + month_lab_incurred)
        clinic.ytd_lab_paid = round_money(clinic.ytd_lab_paid + month_lab_paid)
        clinic.completed_months.add(month)

        # Query genuine production HTTP reporting endpoints.
        ytd_res = await clinic.client.get(
            "/api/v1/accounting/comprehensive-stats",
            params={"start_date": f"{self.year:04d}-01-01", "end_date": month_end.isoformat()},
        )
        mon_res = await clinic.client.get(
            "/api/v1/accounting/comprehensive-stats",
            params={"start_date": month_start.isoformat(), "end_date": month_end.isoformat()},
        )
        trend_res = await clinic.client.get(
            "/api/v1/metrics/profitability/trend",
            params={"start_date": month_start.isoformat(), "end_date": month_end.isoformat()},
        )
        postings_res = await clinic.client.get(
            "/api/v1/accounting/commission-postings",
            params={"posting_period": period_month},
        )

        event_id = f"{clinic.tenant_id}:{period_month}"
        ora_pos = clinic.oracle.receivables_and_liabilities()
        ora_cash = clinic.oracle.external_cash_collections_net()
        ora_cash_mov = clinic.oracle.cash_movement()
        ora_lab_debt = round_money(
            clinic.oracle.incurred_lab_costs - clinic.oracle.paid_lab_payments
        )

        ora_entry = {
            "event_id": event_id,
            "gross_receivables": f"{ora_pos['gross_receivables']:.2f}",
            "patient_credit_liabilities": f"{ora_pos['patient_credit_liabilities']:.2f}",
            "net_position": f"{ora_pos['net_position']:.2f}",
            "external_cash_net": f"{ora_cash:.2f}",
            "net_production": f"{clinic.ytd_net_production:.2f}",
            "paid_expenses": f"{clinic.oracle.paid_expenses:.2f}",
            "operating_expenses": f"{clinic.oracle.non_stock_operating_expenses:.2f}",
            "incurred_lab_costs": f"{clinic.oracle.incurred_lab_costs:.2f}",
            "paid_lab_payments": f"{clinic.oracle.paid_lab_payments:.2f}",
            "cash_movement": f"{ora_cash_mov:.2f}",
            "lab_debt": f"{ora_lab_debt:.2f}",
        }

        if ytd_res.status_code != 200:
            self._record_http_failure(clinic, "stats.ytd", month_end.isoformat(), ytd_res)
            obs_entry = {"event_id": event_id, "outcome": f"http_{ytd_res.status_code}"}
        else:
            yd = ytd_res.json()["data"]
            obs_entry = {
                "event_id": event_id,
                "gross_receivables": f"{_json_money(yd['income']['gross_receivables']):.2f}",
                "patient_credit_liabilities": f"{_json_money(yd['income']['patient_credit_liabilities']):.2f}",
                "net_position": f"{_json_money(yd['income']['net_patient_position']):.2f}",
                "external_cash_net": f"{_json_money(yd['cash_view']['external_collections_net']):.2f}",
                "net_production": f"{_json_money(yd['accrual_view']['net_production']):.2f}",
                "paid_expenses": f"{_json_money(yd['cash_view']['expenses']):.2f}",
                "operating_expenses": f"{_json_money(yd['accrual_view']['operating_expenses']):.2f}",
                "incurred_lab_costs": f"{_json_money(yd['accrual_view']['incurred_lab_costs']):.2f}",
                "paid_lab_payments": f"{_json_money(yd['cash_view']['lab_payments']):.2f}",
                "cash_movement": f"{_json_money(yd['cash_view']['net_cash_movement']):.2f}",
                "lab_debt": f"{_json_money(yd['obligations']['lab_debt']):.2f}",
            }

        self.oracle_timeline.append(ora_entry)
        self.observed_timeline.append(obs_entry)
        self.execution_counts["monthly_snapshots"] += 1

        month_cash_mov = round_money(month_ext_cash - month_expenses - month_lab_paid)
        expected_monthly = {
            "net_production": f"{month_net_prod:.2f}",
            "external_cash_net": f"{month_ext_cash:.2f}",
            "paid_expenses": f"{month_expenses:.2f}",
            "operating_expenses": f"{month_expenses:.2f}",
            "incurred_lab_costs": f"{month_lab_incurred:.2f}",
            "paid_lab_payments": f"{month_lab_paid:.2f}",
            "cash_movement": f"{month_cash_mov:.2f}",
            "result_status": "verified",
        }
        if mon_res.status_code != 200:
            self._record_http_failure(clinic, "stats.month", month_end.isoformat(), mon_res)
            self.monthly_divergences.append(
                {
                    "event_id": event_id,
                    "scope": "monthly",
                    "reason": f"http_{mon_res.status_code}",
                }
            )
        else:
            md = mon_res.json()["data"]
            actual_monthly = {
                "net_production": f"{_json_money(md['accrual_view']['net_production']):.2f}",
                "external_cash_net": f"{_json_money(md['cash_view']['external_collections_net']):.2f}",
                "paid_expenses": f"{_json_money(md['cash_view']['expenses']):.2f}",
                "operating_expenses": f"{_json_money(md['accrual_view']['operating_expenses']):.2f}",
                "incurred_lab_costs": f"{_json_money(md['accrual_view']['incurred_lab_costs']):.2f}",
                "paid_lab_payments": f"{_json_money(md['cash_view']['lab_payments']):.2f}",
                "cash_movement": f"{_json_money(md['cash_view']['net_cash_movement']):.2f}",
                "result_status": str(md["accrual_view"]["result_status"]),
            }
            if actual_monthly != expected_monthly:
                self.monthly_divergences.append(
                    {
                        "event_id": event_id,
                        "scope": "monthly",
                        "expected": expected_monthly,
                        "actual": actual_monthly,
                    }
                )

            # For this single-provider allocation policy every signed posting
            # must reconcile with the report. Fixed salary is zero.
            if postings_res.status_code != 200:
                self._record_http_failure(clinic, "commission.postings", month_end.isoformat(), postings_res)
            if postings_res.status_code == 200:
                postings = postings_res.json().get("data", {}).get("postings", [])
                posting_sum = round_money(
                    sum((to_decimal(str(p.get("delta_amount", "0"))) for p in postings), Decimal("0.00"))
                )
                legacy_dues = _json_money(md["deductions"]["doctor_dues"]["total"])
                if posting_sum != legacy_dues:
                    self.diagnostic_observations.append(
                        {
                            "event_id": event_id,
                            "kind": "commission_postings_vs_legacy_doctor_dues",
                            "posting_count": len(postings),
                            "posting_sum": f"{posting_sum:.2f}",
                            "legacy_doctor_dues": f"{legacy_dues:.2f}",
                        }
                    )

        # Daily flow verification across every day of the month.
        if trend_res.status_code != 200:
            self._record_http_failure(clinic, "metrics.trend", month_end.isoformat(), trend_res)
            self.daily_divergences.append(
                {
                    "event_id": event_id,
                    "reason": f"http_{trend_res.status_code}",
                }
            )
        else:
            timeline = trend_res.json()["data"]["timeline"]
            if len(timeline) != last_dom:
                self.daily_divergences.append(
                    {
                        "event_id": event_id,
                        "reason": "length_mismatch",
                        "expected_len": last_dom,
                        "actual_len": len(timeline),
                    }
                )
            else:
                sum_rev = Decimal("0.00")
                sum_exp = Decimal("0.00")
                for idx, row in enumerate(timeline):
                    exp_date = (month_start + timedelta(days=idx)).isoformat()
                    exp_day = expected_days[exp_date]
                    act_date = str(row.get("date"))
                    act_rev = _json_money(row.get("revenue"))
                    act_exp = _json_money(row.get("expenses"))
                    sum_rev = round_money(sum_rev + act_rev)
                    sum_exp = round_money(sum_exp + act_exp)
                    self.execution_counts["daily_flow_checks"] += 1
                    if (
                        act_date != exp_date
                        or act_rev != exp_day["external_cash"]
                        or act_exp != exp_day["expenses"]
                    ):
                        self.daily_divergences.append(
                            {
                                "event_id": event_id,
                                "date": exp_date,
                                "expected": {
                                    "date": exp_date,
                                    "revenue": f"{exp_day['external_cash']:.2f}",
                                    "expenses": f"{exp_day['expenses']:.2f}",
                                },
                                "actual": {
                                    "date": act_date,
                                    "revenue": f"{act_rev:.2f}",
                                    "expenses": f"{act_exp:.2f}",
                                },
                            }
                        )
                if sum_rev != month_ext_cash or sum_exp != month_expenses:
                    self.daily_divergences.append(
                        {
                            "event_id": event_id,
                            "reason": "monthly_sum_mismatch",
                            "expected_cash_sum": f"{month_ext_cash:.2f}",
                            "actual_cash_sum": f"{sum_rev:.2f}",
                            "expected_expense_sum": f"{month_expenses:.2f}",
                            "actual_expense_sum": f"{sum_exp:.2f}",
                        }
                    )

        checkpoint: dict[str, Any] | None = None
        if month in clinic.checkpoint_months:
            checkpoint = {
                "checkpoint_id": f"{clinic.clinic_name.split()[0].lower()}-{period_month}",
                "clinic_idx": clinic.clinic_idx,
                "clinic_name": clinic.clinic_name,
                "timezone": clinic.timezone_name,
                "tenant_id": clinic.tenant_id,
                "period_month": period_month,
                "month_start": month_start.isoformat(),
                "month_end": month_end.isoformat(),
                "expected_monthly": expected_monthly,
                "expected_cumulative": ora_entry,
            }
            self.browser_checkpoints.append(checkpoint)
            self.execution_counts["browser_checkpoints"] += 1

        return {
            "clinic_idx": clinic.clinic_idx,
            "clinic_name": clinic.clinic_name,
            "timezone": clinic.timezone_name,
            "period_month": period_month,
            "month_start": month_start.isoformat(),
            "month_end": month_end.isoformat(),
            "is_checkpoint": checkpoint is not None,
            "checkpoint": checkpoint,
            "expected_monthly": expected_monthly,
            "expected_cumulative": ora_entry,
            "observed_cumulative": obs_entry,
        }

    async def reconcile_clinic_csvs(self, clinic_idx: int) -> dict[str, Any]:
        """Download and reconcile all 3 full-year server CSV exports via genuine HTTP."""
        clinic = self.clinics[clinic_idx]
        start_s = f"{self.year:04d}-01-01"
        end_s = f"{self.year:04d}-12-31"
        ora_pos = clinic.oracle.receivables_and_liabilities()
        ora_cash = clinic.oracle.external_cash_collections_net()
        ora_prod = clinic.ytd_net_production
        ora_exp = clinic.oracle.paid_expenses
        ora_lab_paid = clinic.oracle.paid_lab_payments

        result: dict[str, Any] = {
            "clinic_idx": clinic_idx,
            "clinic_name": clinic.clinic_name,
            "tenant_id": clinic.tenant_id,
            "expected_annual": {
                "net_production": f"{ora_prod:.2f}",
                "external_cash_net": f"{ora_cash:.2f}",
                "paid_expenses": f"{ora_exp:.2f}",
                "paid_lab_payments": f"{ora_lab_paid:.2f}",
                "gross_receivables": f"{ora_pos['gross_receivables']:.2f}",
                "patient_credit_liabilities": f"{ora_pos['patient_credit_liabilities']:.2f}",
                "net_position": f"{ora_pos['net_position']:.2f}",
            },
            "exports": {},
        }

        # 1. Summary CSV
        sum_res = await clinic.client.get(
            "/api/v1/financials/reports/summary/export.csv",
            params={"start_date": start_s, "end_date": end_s, "locale": "en"},
        )
        if sum_res.status_code != 200:
            self._record_http_failure(clinic, "csv.summary", end_s, sum_res)
            self.csv_divergences.append(
                {"clinic": clinic.clinic_name, "export": "summary", "reason": f"http_{sum_res.status_code}"}
            )
        else:
            raw = sum_res.content
            sha16 = hashlib.sha256(raw).hexdigest()[:16]
            nosniff = sum_res.headers.get("x-content-type-options", "").lower() == "nosniff"
            _, rows = parse_export_csv(raw)
            metric_map = {r["Metric"]: _json_money(r["Value"]) for r in rows}
            checks = {
                "nosniff": nosniff,
                "net_invoiced": metric_map.get("Net invoiced") == ora_prod,
                "collected": metric_map.get("Collected") == ora_cash,
                "manual_expenses": metric_map.get("Manual expenses") == ora_exp,
                "lab_costs": metric_map.get("Lab costs") == ora_lab_paid,
            }
            result["exports"]["summary"] = {
                "sha16": sha16,
                "checks": checks,
                "metrics": {k: f"{v:.2f}" for k, v in metric_map.items()},
            }
            if not all(checks.values()):
                self.csv_divergences.append(
                    {
                        "clinic": clinic.clinic_name,
                        "export": "summary",
                        "checks": checks,
                        "expected": result["expected_annual"],
                        "actual": {k: f"{v:.2f}" for k, v in metric_map.items()},
                    }
                )

        # 2. Patient Accounts CSV
        pa_res = await clinic.client.get(
            "/api/v1/financials/reports/patient-accounts/export.csv",
            params={"start_date": start_s, "end_date": end_s, "locale": "en"},
        )
        if pa_res.status_code != 200:
            self._record_http_failure(clinic, "csv.patient_accounts", end_s, pa_res)
            self.csv_divergences.append(
                {
                    "clinic": clinic.clinic_name,
                    "export": "patient_accounts",
                    "reason": f"http_{pa_res.status_code}",
                }
            )
        else:
            raw = pa_res.content
            sha16 = hashlib.sha256(raw).hexdigest()[:16]
            _, rows = parse_export_csv(raw)
            by_file = {str(r["File number"]): r for r in rows}
            sum_invoiced = round_money(
                sum((_json_money(r["Invoiced in period"]) for r in rows), Decimal("0.00"))
            )
            sum_paid = round_money(
                sum((_json_money(r["Paid in period"]) for r in rows), Decimal("0.00"))
            )
            sum_period_bal = round_money(
                sum((_json_money(r["Period balance"]) for r in rows), Decimal("0.00"))
            )
            sum_outstanding = round_money(
                sum((_json_money(r["Current outstanding"]) for r in rows), Decimal("0.00"))
            )
            per_patient_ok = True
            per_patient_mismatches: list[dict[str, Any]] = []
            for pid in clinic.patient_ids:
                fnum = str(clinic.patient_file_numbers[pid])
                row = by_file.get(fnum)
                expected_pos = clinic.oracle.patient_closing_position(pid)
                expected_out = expected_pos if expected_pos > 0 else Decimal("0.00")
                if row is None:
                    per_patient_ok = False
                    per_patient_mismatches.append({"file_number": fnum, "reason": "missing_row"})
                    continue
                actual_out = _json_money(row["Current outstanding"])
                if actual_out != expected_out:
                    per_patient_ok = False
                    per_patient_mismatches.append(
                        {
                            "file_number": fnum,
                            "expected_outstanding": f"{expected_out:.2f}",
                            "actual_outstanding": f"{actual_out:.2f}",
                        }
                    )
            checks = {
                "row_count_4": len(rows) == 4,
                "per_patient_outstanding": per_patient_ok,
                "sum_invoiced": sum_invoiced == ora_prod,
                "sum_paid": sum_paid == ora_cash,
                "sum_period_balance": sum_period_bal == ora_pos["net_position"],
                "sum_outstanding": sum_outstanding == ora_pos["gross_receivables"],
            }
            result["exports"]["patient_accounts"] = {
                "sha16": sha16,
                "row_count": len(rows),
                "checks": checks,
                "sums": {
                    "invoiced": f"{sum_invoiced:.2f}",
                    "paid": f"{sum_paid:.2f}",
                    "period_balance": f"{sum_period_bal:.2f}",
                    "current_outstanding": f"{sum_outstanding:.2f}",
                },
                "per_patient_mismatches": per_patient_mismatches,
            }
            if not all(checks.values()):
                self.csv_divergences.append(
                    {
                        "clinic": clinic.clinic_name,
                        "export": "patient_accounts",
                        "checks": checks,
                        "expected": result["expected_annual"],
                        "actual": result["exports"]["patient_accounts"]["sums"],
                        "per_patient_mismatches": per_patient_mismatches,
                    }
                )

        # 3. Expenses CSV
        exp_res = await clinic.client.get(
            "/api/v1/financials/reports/expenses/export.csv",
            params={"start_date": start_s, "end_date": end_s, "locale": "en"},
        )
        if exp_res.status_code != 200:
            self._record_http_failure(clinic, "csv.expenses", end_s, exp_res)
            self.csv_divergences.append(
                {"clinic": clinic.clinic_name, "export": "expenses", "reason": f"http_{exp_res.status_code}"}
            )
        else:
            raw = exp_res.content
            sha16 = hashlib.sha256(raw).hexdigest()[:16]
            _, rows = parse_export_csv(raw)
            sum_exp = round_money(sum((_json_money(r["Amount"]) for r in rows), Decimal("0.00")))
            checks = {
                "row_count_12": len(rows) == 12,
                "sum_amount": sum_exp == ora_exp,
            }
            result["exports"]["expenses"] = {
                "sha16": sha16,
                "row_count": len(rows),
                "checks": checks,
                "sum_amount": f"{sum_exp:.2f}",
            }
            if not all(checks.values()):
                self.csv_divergences.append(
                    {
                        "clinic": clinic.clinic_name,
                        "export": "expenses",
                        "checks": checks,
                        "expected": f"{ora_exp:.2f}",
                        "actual": f"{sum_exp:.2f}",
                    }
                )

        clinic.csv_summary = result
        self.execution_counts["csv_reconciliations"] += 1
        return result

    def verify_rls_and_audit(self) -> list[dict[str, Any]]:
        """Verify tenant isolation, preserved voided rows, and audit trails under NOBYPASSRLS."""
        app_url = self.pg_env["app_url"]
        all_tids = [c.tenant_id for c in self.clinics]
        checks_out: list[dict[str, Any]] = []

        for clinic in self.clinics:
            tid = clinic.tenant_id
            other_tids = [t for t in all_tids if t != tid]

            counts = _restricted_read(
                app_url,
                tid,
                """
                SELECT
                    (SELECT COUNT(*) FROM payments),
                    (SELECT COUNT(*) FROM payments WHERE is_voided = TRUE AND voided_at IS NOT NULL),
                    (SELECT COUNT(*) FROM treatments),
                    (SELECT COUNT(*) FROM expenses),
                    (SELECT COUNT(*) FROM lab_orders),
                    (SELECT COUNT(*) FROM lab_payments),
                    (SELECT COUNT(*) FROM commission_period_locks),
                    (SELECT COUNT(*) FROM audit_logs),
                    (SELECT COUNT(*) FROM financial_intents),
                    (SELECT COUNT(*) FROM payments WHERE tenant_id = ANY(%s)),
                    (SELECT COUNT(*) FROM treatments WHERE tenant_id = ANY(%s)),
                    (SELECT COUNT(*) FROM expenses WHERE tenant_id = ANY(%s))
                """,
                (other_tids, other_tids, other_tids),
            )[0]

            expected_map = {
                "payments_total": (int(counts[0]), 366),
                "payments_voided_preserved": (int(counts[1]), 12),
                "treatments_total": (int(counts[2]), 366),
                "expenses_total": (int(counts[3]), 12),
                "lab_orders_total": (int(counts[4]), 8),
                "lab_payments_total": (int(counts[5]), 8),
                "period_locks_total": (int(counts[6]), 12),
                "other_tenant_payments": (int(counts[9]), 0),
                "other_tenant_treatments": (int(counts[10]), 0),
                "other_tenant_expenses": (int(counts[11]), 0),
            }
            audit_logs = int(counts[7])
            intents = int(counts[8])
            passed = (
                all(actual == exp for actual, exp in expected_map.values())
                and audit_logs > 0
                and intents > 0
            )
            entry = {
                "clinic_name": clinic.clinic_name,
                "tenant_id": tid,
                "passed": passed,
                "counts": {k: v[0] for k, v in expected_map.items()},
                "expected": {k: v[1] for k, v in expected_map.items()},
                "audit_logs_count": audit_logs,
                "financial_intents_count": intents,
            }
            checks_out.append(entry)
            self.execution_counts["rls_checks"] += 1
            if not passed:
                self.rls_divergences.append(entry)

        return checks_out

    def build_report(self) -> dict[str, Any]:
        """Build final sanitized report without credentials or tokens."""
        first_div = find_first_divergence(self.oracle_timeline, self.observed_timeline)
        return {
            "year": self.year,
            "pg_server": {
                "server_version": self.pg_env["server_version"],
                "app_role": self.pg_env["app_role"],
                "system_role": self.pg_env["system_role"],
            },
            "execution_counts": dict(self.execution_counts),
            "first_divergence": first_div,
            "http_failures": self.http_failures,
            "monthly_divergences": self.monthly_divergences,
            "daily_divergences": self.daily_divergences,
            "csv_divergences": self.csv_divergences,
            "rls_divergences": self.rls_divergences,
            "clock_observations": self.clock_observations,
            "diagnostic_observations": self.diagnostic_observations,
            "clinics": [
                {
                    "clinic_idx": c.clinic_idx,
                    "clinic_name": c.clinic_name,
                    "timezone": c.timezone_name,
                    "tenant_id": c.tenant_id,
                    "checkpoint_months": list(c.checkpoint_months),
                    "completed_months": sorted(c.completed_months),
                    "yearly_net_production": f"{c.ytd_net_production:.2f}",
                    "yearly_external_cash_net": f"{c.ytd_external_cash:.2f}",
                    "yearly_expenses": f"{c.ytd_expenses:.2f}",
                    "yearly_lab_incurred": f"{c.ytd_lab_incurred:.2f}",
                    "yearly_lab_paid": f"{c.ytd_lab_paid:.2f}",
                    "last_treatment_date_sample": c.last_treatment_date_sample,
                    "last_lab_order_date_sample": c.last_lab_order_date_sample,
                }
                for c in self.clinics
            ],
            "missing_coverage": [
                "real_approvals_workflow_out_of_scope",
                "closed_period_write_rejection_policy_out_of_scope",
            ],
        }

    async def close(self) -> None:
        from backend.database import async_engine, system_async_engine

        for clinic in self.clinics:
            await clinic.client.aclose()
        await async_engine.dispose()
        if system_async_engine is not None:
            await system_async_engine.dispose()


async def _run_jsonl_cli() -> int:
    """Interactive JSON-lines driver for Playwright lockstep execution."""
    proto_out = sys.stdout
    # Route any incidental FastAPI/SQLAlchemy prints to stderr so stdout stays pure JSONL.
    sys.stdout = sys.stderr

    def _emit(obj: dict[str, Any]) -> None:
        proto_out.write(json.dumps(obj, default=str) + "\n")
        proto_out.flush()

    pg_env = _verify_pg15_and_roles()
    session = RealAnnualAcceptanceSession(pg_env, year=T072_YEAR)
    try:
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
                cmd = req.get("cmd")
                if cmd == "bootstrap_clinics":
                    data = await session.bootstrap_clinics()
                    _emit({"ok": True, "cmd": cmd, "data": data})
                elif cmd == "run_month":
                    data = await session.run_clinic_month(
                        int(req["clinic_idx"]), int(req["month"])
                    )
                    _emit({"ok": True, "cmd": cmd, "data": data})
                elif cmd == "reconcile_csv":
                    data = await session.reconcile_clinic_csvs(int(req["clinic_idx"]))
                    _emit({"ok": True, "cmd": cmd, "data": data})
                elif cmd == "verify_rls_and_audit":
                    data = session.verify_rls_and_audit()
                    _emit({"ok": True, "cmd": cmd, "data": data})
                elif cmd == "finalize":
                    report = session.build_report()
                    _emit({"ok": True, "cmd": cmd, "data": report})
                    break
                else:
                    _emit({"ok": False, "cmd": cmd, "error": f"Unknown command: {cmd}"})
            except Exception as exc:
                _emit({"ok": False, "cmd": req.get("cmd") if isinstance(req, dict) else None, "error": str(exc)})
                return 1
        return 0
    finally:
        await session.close()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_run_jsonl_cli()))
