"""T018 tests: Shared PostgreSQL provider capacity reserve/reconcile, fairness, and isolation.

Uses synthetic profiles, transport doubles, and real PostgreSQL multi-connection tests
(zero live provider calls or T004 cert expansion).
"""

from __future__ import annotations

from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from types import SimpleNamespace
from typing import Any, Optional
from unittest.mock import AsyncMock, Mock
import uuid

from groq import AsyncGroq, Groq, RateLimitError
import httpx
import psycopg2
import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError, InternalError, ProgrammingError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import Session

from backend import models
from backend.ai.agent.core import AIAgent, knowledge_store, rate_limiter
from backend.ai.agent.state_manager import state_manager
from backend.ai.provider_gateway import (
    DEFAULT_GROQ_ENDPOINT,
    ProviderGateway,
    ProviderGatewayDeniedError,
    ProviderOutcome,
    ProviderRequest,
    ProviderResult,
)
from backend.models.ai_accounting import AIReservation, ReservationStatus
from backend.models.assistant import AssistantProviderWindow, AssistantRequestRun
from backend.scripts import preflight_migrations
from backend.services.ai_quota_service import AIQuotaService
from backend.services.ai_service import AIService
from backend.services.provider_capacity_service import (
    PROVIDER_CAPACITY_ERROR_CODE,
    LimitGroupSpec,
    ProviderCapacityLease,
    ProviderCapacityService,
    ProviderCapacityUnavailableError,
    estimate_request_tokens,
)
from backend.services.scribe_service import ScribeService
from backend.tests.provider_profile_test_helper import (
    configure_synthetic_provider_env,
    make_async_test_double,
    make_sync_test_double,
)


def _write_profile(
    monkeypatch,
    tmp_path: Path,
    extra_fields: dict,
    *,
    api_key: str = "gsk_synthetic_t018_key_0001",
    allowlist: tuple[str, ...] = ("openai/gpt-oss-20b", "openai/gpt-oss-120b"),
    now_utc: datetime | None = None,
) -> dict:
    now = now_utc or datetime.now(timezone.utc)
    key_sha256 = hashlib.sha256(api_key.encode("utf-8")).hexdigest().lower()
    payload = {
        "schema": "dentix-provider-profile/v1",
        "provider": "groq",
        "tier": "free",
        "account_ref": "org_synthetic_t018",
        "status": "VERIFIED_FOR_SYNTHETIC_TEST_ONLY",
        "scope": "synthetic_test_runtime",
        "allowed_scopes": ["chat", "direct_analysis", "scribe"],
        "allowlist": list(allowlist),
        "allowed_endpoint": DEFAULT_GROQ_ENDPOINT,
        "inference_apis_zdr": True,
        "key_sha256": key_sha256,
        "key_sha256_prefix12": key_sha256[:12],
        "verified_at_utc": (now - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "valid_until_utc": (now + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    payload.update(extra_fields)
    profile_path = tmp_path / f"profile-{uuid.uuid4().hex[:8]}.json"
    raw = json.dumps(payload, indent=2, sort_keys=True).encode("utf-8")
    profile_path.write_bytes(raw)
    sha = hashlib.sha256(raw).hexdigest().lower()
    monkeypatch.setenv("GROQ_API_KEY", api_key)
    monkeypatch.setenv("AI_PROVIDER_PROFILE_PATH", str(profile_path))
    monkeypatch.setenv("AI_PROVIDER_PROFILE_SHA256", sha)
    return {"path": profile_path, "sha256": sha, "payload": payload}


def _make_completion(
    content: str,
    *,
    prompt_tokens: int = 12,
    completion_tokens: int = 8,
    total_tokens: int = 20,
    finish_reason: str = "stop",
):
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                finish_reason=finish_reason,
                message=SimpleNamespace(content=content),
            )
        ],
        usage=SimpleNamespace(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
        ),
    )


def _sample_messages(text_val: str = "Synthetic general clinic question.") -> list[dict]:
    return [
        {"role": "system", "content": "You are a helpful dental clinic assistant."},
        {"role": "user", "content": text_val},
    ]


def _find_pg_bin_dir() -> Path | None:
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        return None
    initdb = shutil.which("initdb")
    pg_ctl = shutil.which("pg_ctl")
    if initdb and pg_ctl:
        return Path(initdb).parent
    for version in ("17", "16", "15", "14"):
        candidate = Path(f"/usr/lib/postgresql/{version}/bin")
        if (candidate / "initdb").exists() and (candidate / "pg_ctl").exists():
            return candidate
    return None


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="module")
def pg_server_t018():
    require_pg = os.getenv("DENTIX_REQUIRE_PG_TESTS") == "1"
    test_db_url = os.getenv("TEST_DATABASE_URL")
    if test_db_url:
        normalized = test_db_url.replace("postgresql+psycopg2://", "postgresql://").replace(
            "postgresql+asyncpg://", "postgresql://"
        )
        yield {"url": normalized, "managed": False}
        return

    pg_bin = _find_pg_bin_dir()
    if pg_bin is None:
        if require_pg:
            pytest.fail("PostgreSQL binaries unavailable while DENTIX_REQUIRE_PG_TESTS=1")
        pytest.skip("PostgreSQL binaries unavailable for T018 concurrency tests")

    data_dir = tempfile.mkdtemp(prefix="dentix_pg_t018_")
    port = _pick_free_port()
    subprocess.run(
        [
            str(pg_bin / "initdb"),
            "-D",
            data_dir,
            "-U",
            "postgres",
            "-A",
            "trust",
            "--encoding=UTF8",
            "--locale=C",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    subprocess.run(
        [
            str(pg_bin / "pg_ctl"),
            "-D",
            data_dir,
            "-o",
            f"-p {port} -k {data_dir} -h 127.0.0.1",
            "-l",
            os.path.join(data_dir, "postgres.log"),
            "-w",
            "start",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    base_url = f"postgresql://postgres@127.0.0.1:{port}/postgres"
    try:
        yield {"url": base_url, "managed": True}
    finally:
        subprocess.run(
            [str(pg_bin / "pg_ctl"), "-D", data_dir, "-m", "immediate", "-w", "stop"],
            check=False,
            capture_output=True,
            text=True,
        )
        shutil.rmtree(data_dir, ignore_errors=True)


@contextmanager
def _temp_dual_role_pg_db(pg_server: dict, monkeypatch: pytest.MonkeyPatch, prefix: str = "dentix_t018"):
    db_name = f"{prefix}_{uuid.uuid4().hex[:8]}"
    admin_url = pg_server["url"]
    app_role = f"dentix_t018_app_{db_name[-6:]}"
    sys_role = f"dentix_t018_sys_{db_name[-6:]}"

    conn = psycopg2.connect(admin_url)
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute(f'CREATE DATABASE "{db_name}"')
            cur.execute(
                f'CREATE ROLE "{app_role}" LOGIN PASSWORD \'app_pw\' NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE'
            )
            cur.execute(
                f'CREATE ROLE "{sys_role}" LOGIN PASSWORD \'sys_pw\' NOSUPERUSER BYPASSRLS NOCREATEDB NOCREATEROLE'
            )
    finally:
        conn.close()

    parsed = make_url(admin_url)
    db_admin_url = parsed.set(database=db_name).render_as_string(hide_password=False)
    app_url = (
        parsed.set(database=db_name, username=app_role, password="app_pw")
        .render_as_string(hide_password=False)
    )
    sys_url = (
        parsed.set(database=db_name, username=sys_role, password="sys_pw")
        .render_as_string(hide_password=False)
    )

    monkeypatch.setenv("DATABASE_URL", db_admin_url)
    monkeypatch.setenv("SYSTEM_DATABASE_URL", sys_url)
    assert preflight_migrations.run_alembic_upgrade() is True

    admin_engine = create_engine(db_admin_url)
    with admin_engine.begin() as c:
        c.execute(text(f'GRANT USAGE ON SCHEMA public TO "{app_role}"'))
        c.execute(
            text(
                f'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO "{app_role}"'
            )
        )
        c.execute(
            text(f'GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA public TO "{app_role}"')
        )
        c.execute(text(f'REVOKE ALL ON assistant_provider_windows FROM "{app_role}"'))
        c.execute(text(f'GRANT USAGE ON SCHEMA public TO "{sys_role}"'))
        c.execute(
            text(
                f'GRANT SELECT, INSERT, UPDATE, DELETE ON assistant_provider_windows TO "{sys_role}"'
            )
        )
        c.execute(
            text(f'GRANT SELECT ON assistant_request_runs TO "{sys_role}"')
        )
    with Session(admin_engine) as seed_sess:
        if seed_sess.get(models.SubscriptionPlan, 1) is None:
            seed_sess.add(
                models.SubscriptionPlan(
                    id=1,
                    name="professional",
                    display_name_ar="Pro",
                    price=400,
                    duration_days=30,
                    max_users=10,
                    is_active=True,
                    is_default=False,
                    is_ai_enabled=True,
                    ai_daily_limit=20,
                    features='{"clinical":true,"billing":true,"ai_insights":true,"ai_chat":true,"ai_scribe":true}',
                )
            )
            seed_sess.flush()
        for tid in (1, 2):
            if seed_sess.get(models.Tenant, tid) is None:
                seed_sess.add(
                    models.Tenant(
                        id=tid,
                        name=f"Clinic {tid}",
                        plan="professional",
                        plan_id=1,
                        subscription_status="active",
                        is_active=True,
                        timezone="Africa/Cairo",
                        policy_revision=1,
                    )
                )
        seed_sess.flush()
        for uid, tid in ((101, 1), (102, 1), (201, 2)):
            if seed_sess.get(models.User, uid) is None:
                seed_sess.add(
                    models.User(
                        id=uid,
                        username=f"user_{uid}",
                        hashed_password="pw",
                        role="admin",
                        tenant_id=tid,
                        is_active=True,
                        is_deleted=False,
                    )
                )
        seed_sess.execute(text("SELECT setval(pg_get_serial_sequence('tenants', 'id'), 10, true)"))
        seed_sess.execute(text("SELECT setval(pg_get_serial_sequence('users', 'id'), 300, true)"))
        seed_sess.commit()

    app_engine = create_engine(app_url, pool_size=8, max_overflow=4)
    sys_engine = create_engine(sys_url, pool_size=8, max_overflow=4)
    try:
        yield SimpleNamespace(
            db_name=db_name,
            admin_engine=admin_engine,
            app_engine=app_engine,
            sys_engine=sys_engine,
            app_url=app_url,
            sys_url=sys_url,
            app_role=app_role,
            sys_role=sys_role,
        )
    finally:
        app_engine.dispose()
        sys_engine.dispose()
        admin_engine.dispose()
        drop_conn = psycopg2.connect(admin_url)
        drop_conn.autocommit = True
        try:
            with drop_conn.cursor() as cur:
                cur.execute(
                    f'SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = \'{db_name}\''
                )
                cur.execute(f'DROP DATABASE IF EXISTS "{db_name}"')
                cur.execute(f'DROP ROLE IF EXISTS "{app_role}"')
                cur.execute(f'DROP ROLE IF EXISTS "{sys_role}"')
        finally:
            drop_conn.close()


@pytest.mark.asyncio
async def test_unverified_limit_groups_share_single_pool_without_summing_limits(
    db_session, monkeypatch, tmp_path
):
    """When cross_model_limit_groups is UNKNOWN/unverified, both models consume one conservative shared pool."""
    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")
    fixed_now = datetime(2026, 11, 16, 12, 0, 10, tzinfo=timezone.utc)
    _write_profile(
        monkeypatch,
        tmp_path,
        {
            "account_ref": "org_shared_pool_probe",
            "cross_model_limit_groups": "UNKNOWN; treat both models as one shared pool",
            "limits_per_displayed_model": {
                "requests_per_minute": 3,
                "requests_per_day": 100,
                "tokens_per_minute": 5000,
                "tokens_per_day": 100000,
                "max_concurrency": 4,
                "max_output_tokens": 256,
            },
        },
        now_utc=fixed_now,
    )

    transport, create_fn = (
        make_async_test_double(
            AsyncMock(return_value=_make_completion('{"ok": true}', prompt_tokens=15, completion_tokens=5, total_tokens=20))
        ),
        None,
    )
    gw = ProviderGateway(clock=lambda: fixed_now)

    # 2 calls on 20b + 1 call on 120b = 3 total on one shared_pool minute window
    for idx, model_name in enumerate(
        ("openai/gpt-oss-20b", "openai/gpt-oss-20b", "openai/gpt-oss-120b")
    ):
        res = await gw.execute_async(
            ProviderRequest(
                messages=_sample_messages(f"Shared pool check {idx}"),
                model=model_name,
                scope="chat",
                capacity_wait_seconds=0.0,
            ),
            transport_client=transport,
        )
        assert res.outcome == ProviderOutcome.SUCCEEDED

    # 4th call (either model!) MUST fail closed with provider_capacity_unavailable (no 3+3=6 addition!)
    blocked = await gw.execute_async(
        ProviderRequest(
            messages=_sample_messages("4th request must hit shared RPM=3"),
            model="openai/gpt-oss-120b",
            scope="chat",
            capacity_wait_seconds=0.0,
        ),
        transport_client=transport,
    )
    assert blocked.outcome == ProviderOutcome.NOT_DISPATCHED
    assert blocked.dispatched is False
    assert blocked.error_code == PROVIDER_CAPACITY_ERROR_CODE
    assert int(blocked.headers["retry-after"]) >= 1

    # Verify DB has a single shared_pool minute row with actual_requests == 3 and zero negative counters
    win_rows = db_session.scalars(
        select(AssistantProviderWindow).where(
            AssistantProviderWindow.provider_profile_id == "org_shared_pool_probe",
            AssistantProviderWindow.window_kind == "minute",
        )
    ).all()
    assert len(win_rows) == 1
    assert win_rows[0].limit_group == "shared_pool"
    assert win_rows[0].actual_requests == 3
    assert win_rows[0].estimated_requests == 0
    assert win_rows[0].reserved_concurrency == 0
    del create_fn


@pytest.mark.asyncio
async def test_verified_limit_groups_allow_independent_buckets_while_clamping_tokens_and_headers(
    db_session, monkeypatch, tmp_path
):
    """Explicitly verified limit groups stay separate; headers/usage/429/timeout reconcile non-negatively."""
    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")
    clock_state = {"now": datetime(2026, 11, 16, 12, 10, 10, tzinfo=timezone.utc)}
    _write_profile(
        monkeypatch,
        tmp_path,
        {
            "account_ref": "org_verified_groups",
            "limit_groups_verified": True,
            "limit_groups": {
                "openai/gpt-oss-20b": {
                    "limit_group": "pool_20b",
                    "requests_per_minute": 2,
                    "requests_per_day": 50,
                    "tokens_per_minute": 2000,
                    "tokens_per_day": 50000,
                    "max_concurrency": 2,
                    "max_output_tokens": 200,
                },
                "openai/gpt-oss-120b": {
                    "limit_group": "pool_120b",
                    "requests_per_minute": 2,
                    "requests_per_day": 50,
                    "tokens_per_minute": 2000,
                    "tokens_per_day": 50000,
                    "max_concurrency": 2,
                    "max_output_tokens": 300,
                },
            },
        },
        now_utc=clock_state["now"],
    )

    gw = ProviderGateway(clock=lambda: clock_state["now"])

    # Exhaust 20b pool (2 requests); 120b pool remains independently available
    ok_20b = make_async_test_double(
        AsyncMock(
            return_value=SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        finish_reason="stop",
                        message=SimpleNamespace(content='{"ok": "20b"}'),
                    )
                ],
                usage=SimpleNamespace(prompt_tokens=20, completion_tokens=10, total_tokens=30),
                response=httpx.Response(
                    200,
                    request=httpx.Request("POST", DEFAULT_GROQ_ENDPOINT),
                    headers={
                        "x-ratelimit-limit-requests": "50",
                        "x-ratelimit-remaining-requests": "49",
                        "x-ratelimit-reset-requests": "1m26.4s",
                        "x-ratelimit-limit-tokens": "2000",
                        "x-ratelimit-remaining-tokens": "1950",
                    },
                ),
            )
        )
    )
    assert (
        await gw.execute_async(
            ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-20b", scope="chat"),
            transport_client=ok_20b,
        )
    ).outcome == ProviderOutcome.SUCCEEDED

    # Simulate 429 + retry-after: 8 on 20b
    rl_20b = make_async_test_double(
        AsyncMock(
            side_effect=RateLimitError(
                "429",
                response=httpx.Response(
                    429,
                    request=httpx.Request("POST", DEFAULT_GROQ_ENDPOINT),
                    json={"error": "rate_limit"},
                    headers={"retry-after": "8"},
                ),
                body=None,
            )
        )
    )
    res_429 = await gw.execute_async(
        ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-20b", scope="chat"),
        transport_client=rl_20b,
    )
    assert res_429.outcome == ProviderOutcome.CONFIRMED_FAILURE
    assert res_429.status_code == 429

    # Follow-up on 20b within 8s cooldown -> NOT_DISPATCHED provider_capacity_unavailable
    blocked_20b = await gw.execute_async(
        ProviderRequest(
            messages=_sample_messages(),
            model="openai/gpt-oss-20b",
            scope="chat",
            capacity_wait_seconds=0.0,
        ),
        transport_client=ok_20b,
    )
    assert blocked_20b.outcome == ProviderOutcome.NOT_DISPATCHED
    assert blocked_20b.error_code == PROVIDER_CAPACITY_ERROR_CODE
    assert int(blocked_20b.headers["retry-after"]) == 8

    # Meanwhile 120b (pool_120b) is NOT blocked by 20b cooldown!
    res_120b = await gw.execute_async(
        ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-120b", scope="chat"),
        transport_client=ok_20b,
    )
    assert res_120b.outcome == ProviderOutcome.SUCCEEDED

    # Advance clock +9s (still in same minute, past Retry-After 8s) -> 20b timeout preserves conservative estimate
    clock_state["now"] = clock_state["now"] + timedelta(seconds=9)
    est = estimate_request_tokens(_sample_messages("Timeout keeps est"), profile_max_output_tokens=200)
    to_err = httpx.ReadTimeout("timeout", request=httpx.Request("POST", DEFAULT_GROQ_ENDPOINT))
    timeout_20b = make_async_test_double(AsyncMock(side_effect=to_err))
    res_timeout = await gw.execute_async(
        ProviderRequest(
            messages=_sample_messages("Timeout keeps est"),
            model="openai/gpt-oss-20b",
            scope="chat",
        ),
        transport_client=timeout_20b,
    )
    assert res_timeout.outcome == ProviderOutcome.MAYBE_DISPATCHED

    row_20b = db_session.scalar(
        select(AssistantProviderWindow).where(
            AssistantProviderWindow.provider_profile_id == "org_verified_groups",
            AssistantProviderWindow.limit_group == "pool_20b",
            AssistantProviderWindow.window_kind == "minute",
        )
    )
    assert row_20b is not None
    assert row_20b.estimated_requests == 0
    assert row_20b.reserved_concurrency == 0
    # actual_input/output tokens preserved >= conservative estimate (not freed on timeout!)
    assert row_20b.actual_input_tokens >= est.estimated_input_tokens
    assert row_20b.actual_output_tokens >= est.estimated_output_tokens


def test_postgres_dual_role_rls_concurrency_fairness_rollback_and_reset(
    pg_server_t018, monkeypatch, tmp_path
):
    """Real multi-connection PostgreSQL 14 test proving:
    1) Dual-role isolation: app role (NOBYPASSRLS + even rls.bypass_rls='true') cannot touch assistant_provider_windows;
       ProviderCapacityService accesses it strictly via system BYPASSRLS role.
    2) Multi-connection concurrent workers strictly respect RPM / concurrency limits without races/negative counters.
    3) Clinic fairness: Clinic 1 capped at max_concurrency_per_clinic while Clinic 2 still gets capacity,
       and denied responses never leak other clinics' usage.
    4) Transaction rollback leaves zero phantom usage, and minute/day window reset restores clean capacity.
    5) Double reservation and double reconciliation prevention.
    """
    with _temp_dual_role_pg_db(pg_server_t018, monkeypatch) as pg:
        # 1. Verify app role CANNOT read/write assistant_provider_windows even with rls.bypass_rls='true'
        with pg.app_engine.begin() as conn:
            conn.execute(text("SELECT set_config('rls.tenant_id', '1', true)"))
            conn.execute(text("SELECT set_config('rls.user_id', '101', true)"))
            conn.execute(text("SELECT set_config('rls.bypass_rls', 'true', true)"))
            with pytest.raises(ProgrammingError):
                conn.execute(text("SELECT COUNT(*) FROM assistant_provider_windows")).scalar_one()

        base_now = datetime(2026, 11, 16, 11, 0, 5, tzinfo=timezone.utc)

        # 2. Multi-connection concurrent RPM race (6 worker connections, RPM=3)
        limit_rpm3 = LimitGroupSpec(
            limit_group="pg_race_pool",
            rpm=3,
            rpd=100,
            tpm=20000,
            tpd=200000,
            max_concurrency=6,
            max_concurrency_per_clinic=6,
            max_concurrency_per_user=6,
            max_output_tokens=200,
            limit_group_verified=True,
        )
        barrier = threading.Barrier(6)
        admitted_leases: list = []
        denied_reasons: list[str] = []
        res_lock = threading.Lock()

        def _race_worker(idx: int) -> None:
            barrier.wait(timeout=5.0)
            try:
                lease = ProviderCapacityService.reserve_capacity(
                    account_ref="org_pg_race",
                    limit_spec=limit_rpm3,
                    model_name="openai/gpt-oss-20b",
                    messages=_sample_messages(f"Concurrent PG worker {idx}"),
                    now_utc=base_now,
                    system_bind=pg.sys_engine,
                )
                with res_lock:
                    admitted_leases.append(lease)
            except ProviderCapacityUnavailableError as exc:
                with res_lock:
                    denied_reasons.append(exc.reason)
                    # Safe denial message must never expose exact counts/tenants
                    assert "org_pg_race" not in exc.safe_message
                    assert "3" not in exc.safe_message

        workers = [threading.Thread(target=_race_worker, args=(i,)) for i in range(6)]
        for w in workers:
            w.start()
        for w in workers:
            w.join(timeout=10.0)
            assert not w.is_alive()

        assert len(admitted_leases) == 3, f"Expected exactly 3 admitted under RPM=3, got {len(admitted_leases)}"
        assert len(denied_reasons) == 3

        # Reconcile each admitted lease AND test double-reconcile idempotency
        for lease in admitted_leases:
            assert (
                ProviderCapacityService.reconcile_capacity(
                    lease,
                    dispatched=True,
                    succeeded=True,
                    uncertain=False,
                    status_code=200,
                    usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15),
                    now_utc=base_now,
                    system_bind=pg.sys_engine,
                )
                is True
            )
            # Second reconcile must be a no-op (False) -> no negative counters!
            assert (
                ProviderCapacityService.reconcile_capacity(
                    lease,
                    dispatched=True,
                    succeeded=True,
                    uncertain=False,
                    status_code=200,
                    usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15),
                    now_utc=base_now,
                    system_bind=pg.sys_engine,
                )
                is False
            )

        with Session(pg.sys_engine) as s:
            win = s.scalar(
                select(AssistantProviderWindow).where(
                    AssistantProviderWindow.provider_profile_id == "org_pg_race",
                    AssistantProviderWindow.limit_group == "pg_race_pool",
                    AssistantProviderWindow.window_kind == "minute",
                )
            )
            assert win is not None
            assert win.actual_requests == 3
            assert win.estimated_requests == 0
            assert win.reserved_concurrency == 0
            assert win.actual_input_tokens == 30
            assert win.actual_output_tokens == 15

        # 3. Transaction rollback test on PG: uncommitted reserve rolled back leaves 0 residual load
        with Session(pg.sys_engine) as sys_s1:
            rolled_lease = ProviderCapacityService.reserve_capacity(
                account_ref="org_pg_rollback",
                limit_spec=LimitGroupSpec(
                    limit_group="rb_pool",
                    rpm=1,
                    rpd=10,
                    tpm=5000,
                    tpd=50000,
                    max_concurrency=1,
                    max_concurrency_per_clinic=1,
                    max_concurrency_per_user=1,
                    max_output_tokens=100,
                ),
                model_name="openai/gpt-oss-20b",
                messages=_sample_messages("Uncommitted rollback probe"),
                now_utc=base_now,
                system_session=sys_s1,
            )
            assert rolled_lease.reserved_requests == 1
            sys_s1.rollback()

        with Session(pg.sys_engine) as sys_s2:
            # Connection 2 immediately succeeds because sys_s1 rolled back
            ok_after_rb = ProviderCapacityService.reserve_capacity(
                account_ref="org_pg_rollback",
                limit_spec=LimitGroupSpec(
                    limit_group="rb_pool",
                    rpm=1,
                    rpd=10,
                    tpm=5000,
                    tpd=50000,
                    max_concurrency=1,
                    max_concurrency_per_clinic=1,
                    max_concurrency_per_user=1,
                    max_output_tokens=100,
                ),
                model_name="openai/gpt-oss-20b",
                messages=_sample_messages("Clean reserve after rollback"),
                now_utc=base_now,
                system_session=sys_s2,
            )
            sys_s2.commit()
            assert ok_after_rb.reserved_concurrency == 1
            ProviderCapacityService.reconcile_capacity(
                ok_after_rb,
                dispatched=False,
                succeeded=False,
                uncertain=False,
                now_utc=base_now,
                system_bind=pg.sys_engine,
            )

        # Window reset after minute boundary (+65s): full RPM available again
        next_minute_now = base_now + timedelta(minutes=1)
        lease_after_reset = ProviderCapacityService.reserve_capacity(
            account_ref="org_pg_race",
            limit_spec=limit_rpm3,
            model_name="openai/gpt-oss-20b",
            messages=_sample_messages("Fresh minute window"),
            now_utc=next_minute_now,
            system_bind=pg.sys_engine,
        )
        assert lease_after_reset.minute_start_utc != admitted_leases[0].minute_start_utc
        ProviderCapacityService.reconcile_capacity(
            lease_after_reset,
            dispatched=False,
            succeeded=False,
            uncertain=False,
            now_utc=next_minute_now,
            system_bind=pg.sys_engine,
        )

        # 4. Clinic concurrency fairness + duplicate client_request_id guard using dual-role PG (app + sys)
        fair_spec = LimitGroupSpec(
            limit_group="fair_pool",
            rpm=20,
            rpd=200,
            tpm=50000,
            tpd=500000,
            max_concurrency=4,
            max_concurrency_per_clinic=2,
            max_concurrency_per_user=2,
            max_output_tokens=200,
            limit_group_verified=True,
        )
        fair_now = datetime(2026, 11, 16, 11, 5, 0, tzinfo=timezone.utc)
        c1_l1 = ProviderCapacityService.reserve_capacity(
            account_ref="org_pg_fair",
            limit_spec=fair_spec,
            model_name="openai/gpt-oss-20b",
            messages=_sample_messages("Clinic 1 slot 1"),
            now_utc=fair_now,
            tenant_id=1,
            user_id=101,
            client_request_id="c1-req-1",
            system_bind=pg.sys_engine,
            app_bind=pg.app_engine,
        )
        # Duplicate client_request_id must fail before creating a double reservation!
        with pytest.raises(ProviderCapacityUnavailableError) as dup_exc:
            ProviderCapacityService.reserve_capacity(
                account_ref="org_pg_fair",
                limit_spec=fair_spec,
                model_name="openai/gpt-oss-20b",
                messages=_sample_messages("Clinic 1 dup"),
                now_utc=fair_now,
                tenant_id=1,
                user_id=101,
                client_request_id="c1-req-1",
                system_bind=pg.sys_engine,
                app_bind=pg.app_engine,
            )
        assert dup_exc.value.reason == "duplicate_request_run"

        c1_l2 = ProviderCapacityService.reserve_capacity(
            account_ref="org_pg_fair",
            limit_spec=fair_spec,
            model_name="openai/gpt-oss-20b",
            messages=_sample_messages("Clinic 1 slot 2"),
            now_utc=fair_now,
            tenant_id=1,
            user_id=102,
            client_request_id="c1-req-2",
            system_bind=pg.sys_engine,
            app_bind=pg.app_engine,
        )
        # Clinic 1's 3rd concurrent attempt must be denied by clinic fair share (capped at 2 of 4)
        with pytest.raises(ProviderCapacityUnavailableError) as c1_fair_exc:
            ProviderCapacityService.reserve_capacity(
                account_ref="org_pg_fair",
                limit_spec=fair_spec,
                model_name="openai/gpt-oss-20b",
                messages=_sample_messages("Clinic 1 slot 3 blocked"),
                now_utc=fair_now,
                tenant_id=1,
                user_id=102,
                client_request_id="c1-req-3",
                system_bind=pg.sys_engine,
                app_bind=pg.app_engine,
            )
        assert c1_fair_exc.value.reason == "clinic_concurrency_fair_share"

        # Clinic 2 MUST still obtain its 2 concurrent slots without being starved by Clinic 1
        c2_l1 = ProviderCapacityService.reserve_capacity(
            account_ref="org_pg_fair",
            limit_spec=fair_spec,
            model_name="openai/gpt-oss-20b",
            messages=_sample_messages("Clinic 2 slot 1"),
            now_utc=fair_now,
            tenant_id=2,
            user_id=201,
            client_request_id="c2-req-1",
            system_bind=pg.sys_engine,
            app_bind=pg.app_engine,
        )
        assert c2_l1.reserved_concurrency == 1

        # Clean up active leases
        for lease, _tid, _uid in ((c1_l1, 1, 101), (c1_l2, 1, 102), (c2_l1, 2, 201)):
            ProviderCapacityService.reconcile_capacity(
                lease,
                dispatched=True,
                succeeded=True,
                uncertain=False,
                status_code=200,
                usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15),
                now_utc=fair_now,
                system_bind=pg.sys_engine,
                app_bind=pg.app_engine,
            )

        # 5. End-to-end PG dual-role ScribeService test:
        #    When global provider capacity (RPM=1) denies 2nd request on sys_engine,
        #    clinic quota reservation on app_engine MUST be RELEASED (not consumed)
        #    and ProviderGatewayDeniedError exposes provider_capacity_unavailable (not limit_exceeded).
        monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")
        e2e_now = datetime(2026, 11, 16, 11, 10, 5, tzinfo=timezone.utc)
        _write_profile(
            monkeypatch,
            tmp_path,
            {
                "account_ref": "org_pg_e2e_scribe",
                "limits": {
                    "requests_per_minute": 1,
                    "requests_per_day": 50,
                    "tokens_per_minute": 10000,
                    "tokens_per_day": 100000,
                    "max_concurrency": 2,
                    "max_output_tokens": 256,
                },
            },
            now_utc=e2e_now,
        )
        scribe = ScribeService()
        scribe.gateway = ProviderGateway(clock=lambda: e2e_now)
        scribe.system_bind = pg.sys_engine
        scribe.client = make_sync_test_double(
            Mock(
                return_value=_make_completion(
                    '{"procedures": [{"tooth_fdi": 16, "diagnosis": "Caries", "treatment": "Filling", "status": "completed"}]}'
                )
            )
        )
        with Session(pg.app_engine, expire_on_commit=False) as app_s1:
            app_s1.execute(text("SELECT set_config('rls.tenant_id', '1', false), set_config('rls.user_id', '101', false)"))
            procs = scribe.analyze_dictation(
                "Routine dental caries tooth 16.",
                tenant_id=1,
                user_id=101,
                idempotency_key="pg-e2e-scribe-1",
                session=app_s1,
            )
            assert len(procs) == 1
            assert AIQuotaService.get_window_usage(app_s1, 1)["consumed_count"] == 1

        scribe.client = make_sync_test_double(
            Mock(side_effect=AssertionError("Capacity denial must block before transport"))
        )
        with Session(pg.app_engine, expire_on_commit=False) as app_s2:
            app_s2.execute(text("SELECT set_config('rls.tenant_id', '2', false), set_config('rls.user_id', '201', false)"))
            with pytest.raises(ProviderGatewayDeniedError) as cap_exc:
                scribe.analyze_dictation(
                    "Second clinic blocked by global RPM=1.",
                    tenant_id=2,
                    user_id=201,
                    idempotency_key="pg-e2e-scribe-2",
                    session=app_s2,
                )
            assert cap_exc.value.result.error_code == PROVIDER_CAPACITY_ERROR_CODE
            c2_usage = AIQuotaService.get_window_usage(app_s2, 2)
            assert c2_usage["consumed_count"] == 0
            assert c2_usage["reserved_count"] == 0
            c2_res = app_s2.scalars(
                select(AIReservation).where(AIReservation.tenant_id == 2)
            ).all()
            assert len(c2_res) == 1
            assert c2_res[0].status == ReservationStatus.RELEASED.value

        # 6. Dual-role PostgreSQL AsyncEngine check (async_reserve_capacity + async_reconcile_capacity)
        import asyncio
        from sqlalchemy.ext.asyncio import create_async_engine

        async def _verify_pg_async_engines() -> None:
            app_async = create_async_engine(
                pg.app_url.replace("postgresql://", "postgresql+asyncpg://", 1)
            )
            sys_async = create_async_engine(
                pg.sys_url.replace("postgresql://", "postgresql+asyncpg://", 1)
            )
            try:
                async_spec = LimitGroupSpec(
                    limit_group="pg_async_pool",
                    rpm=1,
                    rpd=10,
                    tpm=5000,
                    tpd=50000,
                    max_concurrency=2,
                    max_concurrency_per_clinic=2,
                    max_concurrency_per_user=2,
                    max_output_tokens=100,
                    limit_group_verified=True,
                )
                async_now = datetime(2026, 11, 16, 11, 15, 5, tzinfo=timezone.utc)
                lease_async = await ProviderCapacityService.async_reserve_capacity(
                    account_ref="org_pg_async",
                    limit_spec=async_spec,
                    model_name="openai/gpt-oss-20b",
                    messages=_sample_messages("Async PG reserve"),
                    now_utc=async_now,
                    tenant_id=1,
                    user_id=101,
                    client_request_id="pg-async-1",
                    system_bind=sys_async,
                    app_bind=app_async,
                )
                with pytest.raises(ProviderCapacityUnavailableError) as async_denied:
                    await ProviderCapacityService.async_reserve_capacity(
                        account_ref="org_pg_async",
                        limit_spec=async_spec,
                        model_name="openai/gpt-oss-20b",
                        messages=_sample_messages("Async PG denied"),
                        now_utc=async_now,
                        tenant_id=2,
                        user_id=201,
                        client_request_id="pg-async-2",
                        system_bind=sys_async,
                        app_bind=app_async,
                    )
                assert async_denied.value.reason == "rpm_exhausted"
                assert (
                    await ProviderCapacityService.async_reconcile_capacity(
                        lease_async,
                        dispatched=True,
                        succeeded=True,
                        uncertain=False,
                        status_code=200,
                        usage=SimpleNamespace(prompt_tokens=8, completion_tokens=4, total_tokens=12),
                        now_utc=async_now,
                        system_bind=sys_async,
                        app_bind=app_async,
                    )
                    is True
                )
            finally:
                await app_async.dispose()
                await sys_async.dispose()

        asyncio.run(_verify_pg_async_engines())


@pytest.mark.asyncio
async def test_provider_capacity_denial_releases_clinic_quota_across_all_three_paths_distinct_from_limit_exceeded(
    db_session, async_db_session, monkeypatch, tmp_path
):
    """When global provider capacity rejects pre-dispatch:
    - Chat, analyze_direct, and ScribeService return provider_capacity_unavailable (NEVER limit_exceeded)
    - Clinic quota reservations are RELEASED (consumed=0 / unchanged) and transport hits == 0
    - Exceeding Wait > 30s or reset beyond budget fails fast without sleeping > 30s
    - Separate clinic limit_exceeded triggers independently when global capacity is available
    """
    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")
    gw_clock = {"now": datetime(2026, 11, 16, 12, 20, 1, tzinfo=timezone.utc)}
    _write_profile(
        monkeypatch,
        tmp_path,
        {
            "account_ref": "org_caller_separation",
            "limits": {
                "requests_per_minute": 1,
                "requests_per_day": 100,
                "tokens_per_minute": 5000,
                "tokens_per_day": 50000,
                "max_concurrency": 2,
                "max_output_tokens": 256,
            },
        },
        now_utc=gw_clock["now"],
    )

    plan = models.SubscriptionPlan(
        name="t018_pro",
        display_name_ar="Pro T018",
        price=400,
        max_users=5,
        is_active=True,
        is_ai_enabled=True,
        ai_daily_limit=3,
        features='{"clinical":true,"billing":true,"ai_insights":true,"ai_chat":true,"ai_scribe":true}',
    )
    db_session.add(plan)
    db_session.flush()
    tenant = models.Tenant(
        name="T018 Clinic",
        plan="t018_pro",
        plan_id=plan.id,
        subscription_status="active",
        is_active=True,
        subscription_end_date=datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(days=20),
        timezone="Africa/Cairo",
        policy_revision=1,
    )
    db_session.add(tenant)
    db_session.flush()
    user = models.User(
        username="t018_owner",
        email="t018@example.invalid",
        hashed_password="not-a-real-password-hash",
        role="admin",
        tenant_id=tenant.id,
        is_active=True,
        is_deleted=False,
    )
    db_session.add(user)
    db_session.commit()
    tenant.subscription_plan = plan
    user.tenant = tenant

    monkeypatch.setattr(knowledge_store, "search", lambda *args, **kwargs: [])
    monkeypatch.setattr(state_manager, "_sessions", {})
    monkeypatch.setattr(rate_limiter, "_requests", defaultdict(list))

    # Consume the single RPM=1 slot via a direct gateway call so all 3 caller paths hit capacity denial immediately
    agent_ok = make_async_test_double(
        AsyncMock(return_value=_make_completion('{"tool": "response", "message": "warm"}'))
    )
    seed_gw = ProviderGateway(clock=lambda: gw_clock["now"])
    seed_res = await seed_gw.execute_async(
        ProviderRequest(messages=_sample_messages("Use global RPM=1"), model="openai/gpt-oss-20b", scope="chat"),
        transport_client=agent_ok,
    )
    assert seed_res.outcome == ProviderOutcome.SUCCEEDED

    agent = AIAgent()
    async_double = make_async_test_double(
        AsyncMock(side_effect=AssertionError("Capacity denial must not reach provider transport!"))
    )
    agent.client = async_double
    agent.gateway = seed_gw
    monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

    ai_svc = AIService(async_db_session, user)

    # 1. Chat path denied on provider capacity -> provider_capacity_unavailable & RELEASED clinic quota
    t0 = time.monotonic()
    chat_denied = await ai_svc.process_query("مرحباً", idempotency_key="t018-chat-cap-denied")
    assert (time.monotonic() - t0) < 2.0  # fails fast without waiting >30s for minute reset (~59s away)
    assert chat_denied.success is False
    assert chat_denied.error == PROVIDER_CAPACITY_ERROR_CODE
    assert chat_denied.error != "limit_exceeded"

    # 2. Direct analysis path denied on provider capacity -> provider_capacity_unavailable & RELEASED
    direct_denied = await ai_svc.analyze_direct("تحليل الأداء", idempotency_key="t018-direct-cap-denied")
    assert direct_denied.success is False
    assert direct_denied.error == PROVIDER_CAPACITY_ERROR_CODE

    # 3. Scribe path denied on provider capacity -> ProviderGatewayDeniedError & RELEASED
    scribe = ScribeService()
    scribe.gateway = ProviderGateway(clock=lambda: gw_clock["now"])
    scribe.client = make_sync_test_double(
        Mock(side_effect=AssertionError("Scribe capacity denial must not reach provider transport!"))
    )
    with pytest.raises(ProviderGatewayDeniedError) as scribe_exc:
        scribe.analyze_dictation(
            "Dental note during provider capacity exhaustion.",
            tenant_id=tenant.id,
            user_id=user.id,
            idempotency_key="t018-scribe-cap-denied",
            session=db_session,
        )
    assert scribe_exc.value.result.error_code == PROVIDER_CAPACITY_ERROR_CODE
    assert scribe_exc.value.result.dispatched is False

    # Clinic quota MUST be 0 consumed, 0 reserved, and all 3 reservations RELEASED!
    db_session.expire_all()
    clinic_usage = AIQuotaService.get_window_usage(db_session, tenant.id)
    assert clinic_usage["consumed_count"] == 0
    assert clinic_usage["reserved_count"] == 0
    assert clinic_usage["admitted_count"] == 0
    statuses = [
        r.status
        for r in db_session.scalars(
            select(AIReservation).where(AIReservation.tenant_id == tenant.id)
        ).all()
    ]
    assert statuses == [ReservationStatus.RELEASED.value] * 3

    # 4. Now prove global capacity > clinic daily limit hits clinic `limit_exceeded` cleanly
    _write_profile(
        monkeypatch,
        tmp_path,
        {
            "account_ref": "org_fresh_clinic_limit",
            "limits": {
                "requests_per_minute": 50,
                "requests_per_day": 500,
                "tokens_per_minute": 50000,
                "tokens_per_day": 500000,
                "max_concurrency": 4,
                "max_output_tokens": 256,
            },
        },
        now_utc=gw_clock["now"],
    )
    agent.client = make_async_test_double(
        AsyncMock(return_value=_make_completion('{"tool": "response", "message": "تم"}'))
    )
    for i in range(3):
        ok_resp = await ai_svc.process_query(f"طلب رقم {i}", idempotency_key=f"t018-use-clinic-{i}")
        assert ok_resp.success is True
    # 4th clinic request hits clinic daily limit (3/3) -> limit_exceeded (NOT provider_capacity_unavailable)
    clinic_full = await ai_svc.process_query("طلب رابع", idempotency_key="t018-clinic-limit-4")
    assert clinic_full.success is False
    assert clinic_full.error == "limit_exceeded"


@pytest.mark.asyncio
async def test_bounded_wait_under_30s_queues_short_slot_and_fast_fails_long_reset(
    monkeypatch, tmp_path
):
    """Requests never wait past 30s: invalid >30s wait denied, short concurrency wait succeeds, long reset fast-fails."""
    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")
    _write_profile(
        monkeypatch,
        tmp_path,
        {
            "account_ref": "org_wait_bounds",
            "limits": {
                "requests_per_minute": 10,
                "requests_per_day": 100,
                "tokens_per_minute": 20000,
                "tokens_per_day": 200000,
                "max_concurrency": 1,
                "max_output_tokens": 256,
            },
        },
    )
    import asyncio

    gw = ProviderGateway()

    # 1. capacity_wait_seconds > 30s must be denied pre-dispatch
    too_long_wait = await gw.execute_async(
        ProviderRequest(
            messages=_sample_messages(),
            model="openai/gpt-oss-20b",
            scope="chat",
            capacity_wait_seconds=31.0,
        ),
        transport_client=make_async_test_double(
            AsyncMock(side_effect=AssertionError("Should reject wait > 30s"))
        ),
    )
    assert too_long_wait.outcome == ProviderOutcome.NOT_DISPATCHED
    assert too_long_wait.error_code == "capacity_wait_out_of_bounds"

    # 2. Short concurrency wait: Worker 1 holds slot for 0.12s, Worker 2 (wait=1.0s) succeeds once slot frees
    slot_entered = asyncio.Event()

    async def _slow_slot(**kwargs):
        slot_entered.set()
        await asyncio.sleep(0.12)
        return _make_completion('{"ok": 1}')

    fast_double = make_async_test_double(
        AsyncMock(return_value=_make_completion('{"ok": 2}'))
    )
    task1 = asyncio.create_task(
        gw.execute_async(
            ProviderRequest(
                messages=_sample_messages("Worker 1 holds slot"),
                model="openai/gpt-oss-20b",
                scope="chat",
            ),
            transport_client=make_async_test_double(_slow_slot),
        )
    )
    await asyncio.wait_for(slot_entered.wait(), timeout=1.0)
    res2 = await gw.execute_async(
        ProviderRequest(
            messages=_sample_messages("Worker 2 waits briefly"),
            model="openai/gpt-oss-20b",
            scope="chat",
            timeout_seconds=5.0,
            capacity_wait_seconds=1.5,
        ),
        transport_client=fast_double,
    )
    res1 = await task1
    assert res1.outcome == ProviderOutcome.SUCCEEDED
    assert res2.outcome == ProviderOutcome.SUCCEEDED

    # 3. Long 429 retry-after (25s) exceeds capacity_wait_seconds (1.0s) -> fast-fails in <0.25s without waiting 25s
    rl = make_async_test_double(
        AsyncMock(
            side_effect=RateLimitError(
                "429",
                response=httpx.Response(
                    429,
                    request=httpx.Request("POST", DEFAULT_GROQ_ENDPOINT),
                    json={"error": "rate_limit"},
                    headers={"retry-after": "25"},
                ),
                body=None,
            )
        )
    )
    assert (
        await gw.execute_async(
            ProviderRequest(messages=_sample_messages("Hit 429"), model="openai/gpt-oss-20b", scope="chat"),
            transport_client=rl,
        )
    ).status_code == 429

    t_start = time.monotonic()
    fast_denied = await gw.execute_async(
        ProviderRequest(
            messages=_sample_messages("Fast fail > wait budget"),
            model="openai/gpt-oss-20b",
            scope="chat",
            timeout_seconds=10.0,
            capacity_wait_seconds=1.0,
        ),
        transport_client=fast_double,
    )
    assert (time.monotonic() - t_start) < 0.35
    assert fast_denied.outcome == ProviderOutcome.NOT_DISPATCHED
    assert fast_denied.error_code == PROVIDER_CAPACITY_ERROR_CODE
    assert int(fast_denied.headers["retry-after"]) >= 20


def test_pg_concurrency_persists_across_minute_and_day_boundaries(
    pg_server_t018, monkeypatch
):
    """In-flight concurrency limit spans minute and day rollovers until active leases reconcile."""
    import asyncio

    with _temp_dual_role_pg_db(pg_server_t018, monkeypatch) as pg:
        spec_c1 = LimitGroupSpec(
            limit_group="cross_boundary_c1",
            rpm=10,
            rpd=100,
            tpm=50000,
            tpd=500000,
            max_concurrency=1,
            max_concurrency_per_clinic=1,
            max_concurrency_per_user=1,
            max_output_tokens=200,
            limit_group_verified=True,
        )
        t_min_before = datetime(2026, 11, 16, 12, 34, 59, tzinfo=timezone.utc)
        t_min_after = datetime(2026, 11, 16, 12, 35, 1, tzinfo=timezone.utc)
        t_day_before = datetime(2026, 11, 16, 23, 59, 59, tzinfo=timezone.utc)
        t_day_after = datetime(2026, 11, 17, 0, 0, 1, tzinfo=timezone.utc)

        # 1. Active lease from 12:34:59 blocks 12:35:01 even though new minute has fresh RPM
        lease_a = ProviderCapacityService.reserve_capacity(
            account_ref="org_pg_cross",
            limit_spec=spec_c1,
            model_name="openai/gpt-oss-20b",
            messages=_sample_messages("Active across minute boundary"),
            now_utc=t_min_before,
            system_bind=pg.sys_engine,
        )
        with pytest.raises(ProviderCapacityUnavailableError) as min_exc:
            ProviderCapacityService.reserve_capacity(
                account_ref="org_pg_cross",
                limit_spec=spec_c1,
                model_name="openai/gpt-oss-20b",
                messages=_sample_messages("Next minute must still see A active"),
                now_utc=t_min_after,
                system_bind=pg.sys_engine,
            )
        assert min_exc.value.reason == "concurrency_exhausted"

        with Session(pg.sys_engine) as s:
            total_conc = s.scalar(
                select(func.sum(AssistantProviderWindow.reserved_concurrency)).where(
                    AssistantProviderWindow.provider_profile_id == "org_pg_cross",
                    AssistantProviderWindow.limit_group == "cross_boundary_c1",
                    AssistantProviderWindow.window_kind == "minute",
                )
            )
            assert int(total_conc or 0) == 1

        # Reconcile A -> slot frees immediately on 12:35:01
        assert (
            ProviderCapacityService.reconcile_capacity(
                lease_a,
                dispatched=True,
                succeeded=True,
                uncertain=False,
                status_code=200,
                usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15),
                now_utc=t_min_after,
                system_bind=pg.sys_engine,
            )
            is True
        )
        lease_b = ProviderCapacityService.reserve_capacity(
            account_ref="org_pg_cross",
            limit_spec=spec_c1,
            model_name="openai/gpt-oss-20b",
            messages=_sample_messages("Admitted after A reconciles"),
            now_utc=t_min_after,
            system_bind=pg.sys_engine,
        )
        ProviderCapacityService.reconcile_capacity(
            lease_b,
            dispatched=False,
            succeeded=False,
            uncertain=False,
            now_utc=t_min_after,
            system_bind=pg.sys_engine,
        )

        # 2. Async day-boundary check with max_concurrency=2 across 23:59:59 -> 00:00:01
        spec_c2 = LimitGroupSpec(
            limit_group="cross_boundary_c2",
            rpm=10,
            rpd=100,
            tpm=50000,
            tpd=500000,
            max_concurrency=2,
            max_concurrency_per_clinic=2,
            max_concurrency_per_user=2,
            max_output_tokens=200,
            limit_group_verified=True,
        )

        async def _verify_async_cross_day() -> None:
            sys_async = create_async_engine(
                pg.sys_url.replace("postgresql://", "postgresql+asyncpg://", 1)
            )
            try:
                l1 = await ProviderCapacityService.async_reserve_capacity(
                    account_ref="org_pg_cross_day",
                    limit_spec=spec_c2,
                    model_name="openai/gpt-oss-20b",
                    messages=_sample_messages("Day 1 active"),
                    now_utc=t_day_before,
                    system_bind=sys_async,
                )
                l2 = await ProviderCapacityService.async_reserve_capacity(
                    account_ref="org_pg_cross_day",
                    limit_spec=spec_c2,
                    model_name="openai/gpt-oss-20b",
                    messages=_sample_messages("Day 2 active"),
                    now_utc=t_day_after,
                    system_bind=sys_async,
                )
                with pytest.raises(ProviderCapacityUnavailableError) as day_exc:
                    await ProviderCapacityService.async_reserve_capacity(
                        account_ref="org_pg_cross_day",
                        limit_spec=spec_c2,
                        model_name="openai/gpt-oss-20b",
                        messages=_sample_messages("3rd exceeds max_concurrency=2"),
                        now_utc=t_day_after + timedelta(seconds=1),
                        system_bind=sys_async,
                    )
                assert day_exc.value.reason == "concurrency_exhausted"

                # Release l1 from day 1 -> one slot frees while l2 stays active
                assert (
                    await ProviderCapacityService.async_reconcile_capacity(
                        l1,
                        dispatched=True,
                        succeeded=True,
                        uncertain=False,
                        status_code=200,
                        now_utc=t_day_after + timedelta(seconds=1),
                        system_bind=sys_async,
                    )
                    is True
                )
                l3 = await ProviderCapacityService.async_reserve_capacity(
                    account_ref="org_pg_cross_day",
                    limit_spec=spec_c2,
                    model_name="openai/gpt-oss-20b",
                    messages=_sample_messages("Takes freed slot alongside l2"),
                    now_utc=t_day_after + timedelta(seconds=2),
                    system_bind=sys_async,
                )
                for rem in (l2, l3):
                    await ProviderCapacityService.async_reconcile_capacity(
                        rem,
                        dispatched=False,
                        succeeded=False,
                        uncertain=False,
                        now_utc=t_day_after + timedelta(seconds=3),
                        system_bind=sys_async,
                    )
            finally:
                await sys_async.dispose()

        asyncio.run(_verify_async_cross_day())


def test_groq_rpd_and_tpm_headers_reconcile_without_mixing_windows_or_resets(
    pg_server_t018, monkeypatch
):
    """Groq request headers (RPD) update day_row only; token headers (TPM) update min_row only."""
    with _temp_dual_role_pg_db(pg_server_t018, monkeypatch) as pg:
        spec = LimitGroupSpec(
            limit_group="groq_hdr_pool",
            rpm=2,
            rpd=1000,
            tpm=8000,
            tpd=200000,
            max_concurrency=4,
            max_concurrency_per_clinic=4,
            max_concurrency_per_user=4,
            max_output_tokens=200,
            limit_group_verified=True,
        )
        now = datetime(2026, 11, 16, 14, 10, 5, tzinfo=timezone.utc)
        l1 = ProviderCapacityService.reserve_capacity(
            account_ref="org_groq_hdr",
            limit_spec=spec,
            model_name="openai/gpt-oss-20b",
            messages=_sample_messages("First minute request"),
            now_utc=now,
            system_bind=pg.sys_engine,
        )
        # Reconcile with realistic Groq headers showing 50 prior RPD usage & 1m26.4s request reset
        ProviderCapacityService.reconcile_capacity(
            l1,
            dispatched=True,
            succeeded=True,
            uncertain=False,
            status_code=200,
            usage=SimpleNamespace(prompt_tokens=15, completion_tokens=5, total_tokens=20),
            headers={
                "x-ratelimit-limit-requests": "1000",
                "x-ratelimit-remaining-requests": "950",
                "x-ratelimit-reset-requests": "1m26.4s",
                "x-ratelimit-limit-tokens": "8000",
                "x-ratelimit-remaining-tokens": "7900",
                "x-ratelimit-reset-tokens": "5s",
            },
            now_utc=now,
            system_bind=pg.sys_engine,
        )

        with Session(pg.sys_engine) as s:
            day_row = s.scalar(
                select(AssistantProviderWindow).where(
                    AssistantProviderWindow.id == l1.day_window_id
                )
            )
            min_row = s.scalar(
                select(AssistantProviderWindow).where(
                    AssistantProviderWindow.id == l1.minute_window_id
                )
            )
            assert day_row.actual_requests == 50
            assert min_row.actual_requests == 1
            assert (min_row.actual_input_tokens + min_row.actual_output_tokens) >= 100
            assert day_row.reset_at_utc is None
            assert min_row.reset_at_utc is None

        # 2nd request in the SAME minute (RPM=2) MUST be admitted cleanly
        l2 = ProviderCapacityService.reserve_capacity(
            account_ref="org_groq_hdr",
            limit_spec=spec,
            model_name="openai/gpt-oss-20b",
            messages=_sample_messages("Second request in same minute"),
            now_utc=now + timedelta(seconds=1),
            system_bind=pg.sys_engine,
        )
        # Reconcile 429 where remaining-tokens=0 (reset-tokens=6s) while remaining-requests=949 (reset-requests=1m26s)
        t_429 = now + timedelta(seconds=1)
        ProviderCapacityService.reconcile_capacity(
            l2,
            dispatched=True,
            succeeded=False,
            uncertain=False,
            status_code=429,
            headers={
                "x-ratelimit-limit-requests": "1000",
                "x-ratelimit-remaining-requests": "949",
                "x-ratelimit-reset-requests": "1m26s",
                "x-ratelimit-limit-tokens": "8000",
                "x-ratelimit-remaining-tokens": "0",
                "x-ratelimit-reset-tokens": "6s",
            },
            now_utc=t_429,
            system_bind=pg.sys_engine,
        )
        with Session(pg.sys_engine) as s:
            day_row = s.scalar(
                select(AssistantProviderWindow).where(
                    AssistantProviderWindow.id == l2.day_window_id
                )
            )
            min_row = s.scalar(
                select(AssistantProviderWindow).where(
                    AssistantProviderWindow.id == l2.minute_window_id
                )
            )
            # Token reset belongs strictly on minute row (6s, not polluted by 1m26s daily reset)
            assert min_row.reset_at_utc == t_429 + timedelta(seconds=6)
            assert day_row.reset_at_utc is None

        # Remaining-requests == 0 updates day_row reset without overriding an independent minute row
        l_day_exhaust = ProviderCapacityService.reserve_capacity(
            account_ref="org_groq_day_exhaust",
            limit_spec=spec,
            model_name="openai/gpt-oss-20b",
            messages=_sample_messages("Daily exhaustion header probe"),
            now_utc=now,
            system_bind=pg.sys_engine,
        )
        ProviderCapacityService.reconcile_capacity(
            l_day_exhaust,
            dispatched=True,
            succeeded=True,
            uncertain=False,
            status_code=200,
            headers={
                "x-ratelimit-limit-requests": "1000",
                "x-ratelimit-remaining-requests": "0",
                "x-ratelimit-reset-requests": "2m",
            },
            now_utc=now,
            system_bind=pg.sys_engine,
        )
        with Session(pg.sys_engine) as s:
            d_ex = s.scalar(
                select(AssistantProviderWindow).where(
                    AssistantProviderWindow.id == l_day_exhaust.day_window_id
                )
            )
            m_ex = s.scalar(
                select(AssistantProviderWindow).where(
                    AssistantProviderWindow.id == l_day_exhaust.minute_window_id
                )
            )
            assert d_ex.reset_at_utc == now + timedelta(minutes=2)
            assert m_ex.reset_at_utc is None


def test_pg_durable_reconcile_resumes_after_system_db_failure_and_blocks_double_reconcile(
    pg_server_t018, monkeypatch
):
    """System DB failures never orphan counters or mark lease reconciled; resumes from rebuilt lease and blocks true double reconcile."""
    import asyncio
    from sqlalchemy import event

    with _temp_dual_role_pg_db(pg_server_t018, monkeypatch) as pg:
        spec = LimitGroupSpec(
            limit_group="durable_rec",
            rpm=5,
            rpd=50,
            tpm=20000,
            tpd=200000,
            max_concurrency=2,
            max_concurrency_per_clinic=2,
            max_concurrency_per_user=2,
            max_output_tokens=200,
            limit_group_verified=True,
        )
        now = datetime(2026, 11, 16, 14, 30, 5, tzinfo=timezone.utc)

        # 1. Inject single SQL failure on system connection during reconcile -> rolls back atomically, lease remains resumable
        lease1 = ProviderCapacityService.reserve_capacity(
            account_ref="org_pg_durable",
            limit_spec=spec,
            model_name="openai/gpt-oss-20b",
            messages=_sample_messages("Durable fault probe 1"),
            now_utc=now,
            tenant_id=1,
            user_id=101,
            client_request_id="durable-req-1",
            system_bind=pg.sys_engine,
            app_bind=pg.app_engine,
        )

        fault_state = {"fail_next_window_update": True}

        def _inject_sys_failure(conn, cursor, statement, parameters, context, executemany):
            if (
                fault_state["fail_next_window_update"]
                and "UPDATE assistant_provider_windows" in statement
            ):
                fault_state["fail_next_window_update"] = False
                raise RuntimeError("Injected transient system DB failure")

        event.listen(pg.sys_engine, "before_cursor_execute", _inject_sys_failure)
        try:
            with pytest.raises(RuntimeError, match="Injected transient system DB failure"):
                ProviderCapacityService.reconcile_capacity(
                    lease1,
                    dispatched=True,
                    succeeded=True,
                    uncertain=False,
                    status_code=200,
                    usage=SimpleNamespace(prompt_tokens=11, completion_tokens=7, total_tokens=18),
                    now_utc=now,
                    system_bind=pg.sys_engine,
                    app_bind=pg.app_engine,
                )
        finally:
            event.remove(pg.sys_engine, "before_cursor_execute", _inject_sys_failure)

        assert lease1.reconciled is False
        # Retry with the SAME lease completes cleanly
        assert (
            ProviderCapacityService.reconcile_capacity(
                lease1,
                dispatched=True,
                succeeded=True,
                uncertain=False,
                status_code=200,
                usage=SimpleNamespace(prompt_tokens=11, completion_tokens=7, total_tokens=18),
                now_utc=now,
                system_bind=pg.sys_engine,
                app_bind=pg.app_engine,
            )
            is True
        )
        assert lease1.reconciled is True

        # 2. Split crash simulation: run ALREADY committed as terminal 'succeeded' (without window_reconciled=True)
        lease2 = ProviderCapacityService.reserve_capacity(
            account_ref="org_pg_durable_split",
            limit_spec=spec,
            model_name="openai/gpt-oss-20b",
            messages=_sample_messages("Split crash resume"),
            now_utc=now,
            tenant_id=1,
            user_id=101,
            client_request_id="durable-req-2",
            system_bind=pg.sys_engine,
            app_bind=pg.app_engine,
        )
        with Session(pg.app_engine) as app_s:
            app_s.execute(
                text(
                    "SELECT set_config('rls.tenant_id', '1', false), "
                    "set_config('rls.user_id', '101', false)"
                )
            )
            run_row = app_s.scalar(
                select(AssistantRequestRun).where(
                    AssistantRequestRun.id == lease2.request_run_id
                )
            )
            run_row.dispatch_state = "succeeded"
            run_row.completed_at = now
            run_row.execution_receipt_refs = {"window_reconciled": False}
            app_s.commit()

        # Rebuilt lease on a new worker resumes and reconciles windows, while concurrent worker returns False
        def _rebuild_lease() -> ProviderCapacityLease:
            return ProviderCapacityLease(
                lease_id=lease2.lease_id,
                provider_profile_id=lease2.provider_profile_id,
                limit_group=lease2.limit_group,
                model_name=lease2.model_name,
                minute_window_id=lease2.minute_window_id,
                day_window_id=lease2.day_window_id,
                minute_start_utc=lease2.minute_start_utc,
                day_start_utc=lease2.day_start_utc,
                minute_end_utc=lease2.minute_end_utc,
                day_end_utc=lease2.day_end_utc,
                limit_spec=lease2.limit_spec,
                reserved_requests=lease2.reserved_requests,
                reserved_input_tokens=lease2.reserved_input_tokens,
                reserved_output_tokens=lease2.reserved_output_tokens,
                reserved_concurrency=lease2.reserved_concurrency,
                tenant_id=lease2.tenant_id,
                user_id=lease2.user_id,
                client_request_id=lease2.client_request_id,
                request_run_id=lease2.request_run_id,
                reconciled=False,
            )

        race_barrier = threading.Barrier(2)
        race_results: list[bool] = []
        race_lock = threading.Lock()

        def _reconcile_worker() -> None:
            copy_lease = _rebuild_lease()
            race_barrier.wait(timeout=5.0)
            did = ProviderCapacityService.reconcile_capacity(
                copy_lease,
                dispatched=True,
                succeeded=True,
                uncertain=False,
                status_code=200,
                usage=SimpleNamespace(prompt_tokens=9, completion_tokens=4, total_tokens=13),
                now_utc=now,
                system_bind=pg.sys_engine,
                app_bind=pg.app_engine,
            )
            with race_lock:
                race_results.append(did)

        t1 = threading.Thread(target=_reconcile_worker)
        t2 = threading.Thread(target=_reconcile_worker)
        t1.start()
        t2.start()
        t1.join(timeout=10.0)
        t2.join(timeout=10.0)
        assert sorted(race_results) == [False, True]

        with Session(pg.sys_engine) as s:
            w2 = s.scalar(
                select(AssistantProviderWindow).where(
                    AssistantProviderWindow.id == lease2.minute_window_id
                )
            )
            assert w2.reserved_concurrency == 0
            assert w2.estimated_requests == 0
            assert w2.actual_requests == 1
            assert w2.actual_input_tokens == 9
            assert w2.actual_output_tokens == 4

        # 3. Async concurrent double-reconcile prevention across rebuilt leases
        async def _verify_async_durable() -> None:
            app_async = create_async_engine(
                pg.app_url.replace("postgresql://", "postgresql+asyncpg://", 1)
            )
            sys_async = create_async_engine(
                pg.sys_url.replace("postgresql://", "postgresql+asyncpg://", 1)
            )
            try:
                l_async = await ProviderCapacityService.async_reserve_capacity(
                    account_ref="org_pg_async_durable",
                    limit_spec=spec,
                    model_name="openai/gpt-oss-20b",
                    messages=_sample_messages("Async durable"),
                    now_utc=now,
                    tenant_id=2,
                    user_id=201,
                    client_request_id="async-durable-1",
                    system_bind=sys_async,
                    app_bind=app_async,
                )
                r_copy1 = ProviderCapacityLease(**{
                    k: getattr(l_async, k)
                    for k in ProviderCapacityLease.__dataclass_fields__
                    if not k.startswith("_")
                })
                r_copy2 = ProviderCapacityLease(**{
                    k: getattr(l_async, k)
                    for k in ProviderCapacityLease.__dataclass_fields__
                    if not k.startswith("_")
                })
                res = await asyncio.gather(
                    ProviderCapacityService.async_reconcile_capacity(
                        r_copy1,
                        dispatched=True,
                        succeeded=True,
                        uncertain=False,
                        status_code=200,
                        usage=SimpleNamespace(prompt_tokens=6, completion_tokens=3, total_tokens=9),
                        now_utc=now,
                        system_bind=sys_async,
                        app_bind=app_async,
                    ),
                    ProviderCapacityService.async_reconcile_capacity(
                        r_copy2,
                        dispatched=True,
                        succeeded=True,
                        uncertain=False,
                        status_code=200,
                        usage=SimpleNamespace(prompt_tokens=6, completion_tokens=3, total_tokens=9),
                        now_utc=now,
                        system_bind=sys_async,
                        app_bind=app_async,
                    ),
                )
                assert sorted(res) == [False, True]
            finally:
                await app_async.dispose()
                await sys_async.dispose()

        asyncio.run(_verify_async_durable())


def test_verified_profile_without_explicit_limits_is_rejected_pre_dispatch(
    monkeypatch, tmp_path
):
    """VERIFIED_ACTIVE profiles lacking explicit limits or required limit fields fail closed pre-dispatch."""
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")

    called = {"count": 0}

    def _fail_handler(request: httpx.Request) -> httpx.Response:
        called["count"] += 1
        return httpx.Response(500, json={"error": "should never dispatch"})

    # 1. No limits block at all even with valid status/key/hash/expiry/ZDR
    configure_synthetic_provider_env(
        monkeypatch,
        tmp_path,
        status="VERIFIED_ACTIVE",
        scope="production_runtime",
        allowed_scopes=("chat",),
        limits=None,
    )
    gw = ProviderGateway()
    sdk_client = Groq(
        api_key="gsk_synthetic_test_key_0001",
        http_client=httpx.Client(transport=httpx.MockTransport(_fail_handler)),
    )
    res_missing = gw.execute_sync(
        ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-20b", scope="chat"),
        transport_client=sdk_client,
    )
    assert res_missing.outcome == ProviderOutcome.NOT_DISPATCHED
    assert res_missing.error_code == "profile_invalid_limits"
    assert called["count"] == 0

    # 2. Incomplete limits (missing tokens_per_minute) also fails closed pre-dispatch
    partial_dir = tmp_path / "partial"
    partial_dir.mkdir(exist_ok=True)
    configure_synthetic_provider_env(
        monkeypatch,
        partial_dir,
        status="VERIFIED_ACTIVE",
        scope="production_runtime",
        allowed_scopes=("chat",),
        limits={
            "requests_per_minute": 30,
            "requests_per_day": 1000,
            "tokens_per_day": 200000,
            "max_concurrency": 4,
            "max_output_tokens": 512,
        },
    )
    res_partial = gw.execute_sync(
        ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-20b", scope="chat"),
        transport_client=sdk_client,
    )
    assert res_partial.outcome == ProviderOutcome.NOT_DISPATCHED
    assert res_partial.error_code == "profile_invalid_limits"
    assert called["count"] == 0


@pytest.mark.asyncio
async def test_authority_revalidated_after_capacity_wait_sync_and_async(
    db_session, async_db_session, monkeypatch, tmp_path
):
    """Profile expiry, key rotation, or profile hash change during capacity wait aborts pre-dispatch and frees slot & quota."""
    import asyncio

    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")
    plan = models.SubscriptionPlan(
        name="t018_reval_pro",
        display_name_ar="Pro",
        price=400,
        max_users=5,
        is_active=True,
        is_ai_enabled=True,
        ai_daily_limit=10,
        features='{"clinical":true,"billing":true,"ai_insights":true,"ai_chat":true,"ai_scribe":true}',
    )
    db_session.add(plan)
    db_session.flush()
    tenant = models.Tenant(
        name="Reval Clinic",
        plan="t018_reval_pro",
        plan_id=plan.id,
        subscription_status="active",
        is_active=True,
        subscription_end_date=datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(days=10),
        timezone="Africa/Cairo",
        policy_revision=1,
    )
    db_session.add(tenant)
    db_session.flush()
    user = models.User(
        username="t018_reval_user",
        email="reval@example.invalid",
        hashed_password="pw",
        role="admin",
        tenant_id=tenant.id,
        is_active=True,
        is_deleted=False,
    )
    db_session.add(user)
    db_session.commit()
    tenant.subscription_plan = plan
    user.tenant = tenant

    # 1. Async: key rotates while Worker 2 waits on Worker 1 holding max_concurrency=1
    base_now = datetime(2026, 11, 16, 15, 0, 10, tzinfo=timezone.utc)
    _write_profile(
        monkeypatch,
        tmp_path,
        {
            "account_ref": "org_reval_async",
            "limits": {
                "requests_per_minute": 10,
                "requests_per_day": 100,
                "tokens_per_minute": 20000,
                "tokens_per_day": 200000,
                "max_concurrency": 1,
                "max_output_tokens": 256,
            },
        },
        now_utc=base_now,
    )
    gw_clock = {"now": base_now}
    gw_async = ProviderGateway(clock=lambda: gw_clock["now"])

    slot_held = asyncio.Event()
    never_reached = make_async_test_double(
        AsyncMock(side_effect=AssertionError("Revalidation failure must not dispatch!"))
    )

    async def _hold_async_slot(**kwargs):
        slot_held.set()
        await asyncio.sleep(0.06)
        # Rotate key while Worker 2 is queued waiting for capacity
        monkeypatch.setenv("GROQ_API_KEY", "gsk_rotated_different_key")
        return _make_completion('{"tool":"response","message":"holder done"}')

    t_holder = asyncio.create_task(
        gw_async.execute_async(
            ProviderRequest(messages=_sample_messages("Holder"), model="openai/gpt-oss-20b", scope="chat"),
            transport_client=make_async_test_double(_hold_async_slot),
        )
    )
    await asyncio.wait_for(slot_held.wait(), timeout=1.0)

    monkeypatch.setattr(knowledge_store, "search", lambda *a, **k: [])
    monkeypatch.setattr(state_manager, "_sessions", {})
    monkeypatch.setattr(rate_limiter, "_requests", defaultdict(list))
    agent = AIAgent()
    agent.gateway = gw_async
    agent.client = never_reached
    monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

    ai_svc = AIService(async_db_session, user)
    res_waiter = await ai_svc.process_query(
        "مرحباً",
        idempotency_key="reval-async-key-rot",
    )
    assert (await t_holder).outcome == ProviderOutcome.SUCCEEDED
    assert res_waiter.success is False
    assert res_waiter.error == "key_fingerprint_mismatch"

    db_session.expire_all()
    assert AIQuotaService.get_window_usage(db_session, tenant.id)["consumed_count"] == 0

    # 2. Sync: profile expires during short wait on max_concurrency=1 -> NOT_DISPATCHED & clinic quota RELEASED
    sync_t0 = datetime(2026, 11, 16, 15, 5, 10, tzinfo=timezone.utc)
    sync_clock = {"now": sync_t0}
    sync_dir = tmp_path / "sync_reval"
    sync_dir.mkdir(exist_ok=True)
    _write_profile(
        monkeypatch,
        sync_dir,
        {
            "account_ref": "org_reval_sync",
            "valid_until_utc": (sync_t0 + timedelta(seconds=2)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "limits": {
                "requests_per_minute": 10,
                "requests_per_day": 100,
                "tokens_per_minute": 20000,
                "tokens_per_day": 200000,
                "max_concurrency": 1,
                "max_output_tokens": 256,
            },
        },
        now_utc=sync_t0,
    )
    gw_sync = ProviderGateway(clock=lambda: sync_clock["now"])
    sync_slot_held = threading.Event()

    def _hold_sync_slot(**kwargs):
        sync_slot_held.set()
        time.sleep(0.06)
        # Advance clock past valid_until_utc (+2s -> +5s) before waiter finishes waiting
        sync_clock["now"] = sync_t0 + timedelta(seconds=5)
        return _make_completion('{"ok": "sync holder"}')

    holder_result: list[ProviderResult] = []

    def _run_holder() -> None:
        holder_result.append(
            gw_sync.execute_sync(
                ProviderRequest(messages=_sample_messages("Sync holder"), model="openai/gpt-oss-20b", scope="scribe"),
                transport_client=make_sync_test_double(_hold_sync_slot),
            )
        )

    th = threading.Thread(target=_run_holder)
    th.start()
    assert sync_slot_held.wait(timeout=1.0)

    scribe = ScribeService()
    scribe.gateway = gw_sync
    scribe.client = make_sync_test_double(
        Mock(side_effect=AssertionError("Expired post-wait Scribe must not dispatch!"))
    )
    with pytest.raises(ProviderGatewayDeniedError) as scribe_exp:
        scribe.analyze_dictation(
            "Expired while queued for capacity.",
            tenant_id=tenant.id,
            user_id=user.id,
            idempotency_key="reval-sync-expired",
            session=db_session,
        )
    th.join(timeout=2.0)
    assert holder_result[0].outcome == ProviderOutcome.SUCCEEDED
    assert scribe_exp.value.result.dispatched is False
    assert scribe_exp.value.result.error_code == "profile_expired"
    assert AIQuotaService.get_window_usage(db_session, tenant.id)["consumed_count"] == 0
    sync_win = db_session.scalar(
        select(AssistantProviderWindow).where(
            AssistantProviderWindow.provider_profile_id == "org_reval_sync",
            AssistantProviderWindow.window_kind == "minute",
        )
    )
    assert sync_win is not None
    assert sync_win.reserved_concurrency == 0


def test_pg_lock_wait_bounded_within_request_deadline_and_releases_clinic_quota(
    pg_server_t018, monkeypatch, tmp_path
):
    """PostgreSQL lock waits on provider_windows and pg_advisory_xact_lock abort within request timeout without dispatching."""
    import asyncio

    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")
    with _temp_dual_role_pg_db(pg_server_t018, monkeypatch) as pg:
        fixed_now = datetime(2026, 11, 16, 16, 0, 5, tzinfo=timezone.utc)
        _write_profile(
            monkeypatch,
            tmp_path,
            {
                "account_ref": "org_pg_lock_budget",
                "limits": {
                    "requests_per_minute": 10,
                    "requests_per_day": 100,
                    "tokens_per_minute": 20000,
                    "tokens_per_day": 200000,
                    "max_concurrency": 4,
                    "max_output_tokens": 256,
                },
            },
            now_utc=fixed_now,
        )

        # Warm the day/minute rows so row exists cleanly for FOR UPDATE locking
        warm_gw = ProviderGateway(clock=lambda: fixed_now)
        warm_res = warm_gw.execute_sync(
            ProviderRequest(
                messages=_sample_messages("Warm window row"),
                model="openai/gpt-oss-20b",
                scope="scribe",
                system_bind=pg.sys_engine,
            ),
            transport_client=make_sync_test_double(Mock(return_value=_make_completion('{"ok": true}'))),
        )
        assert warm_res.outcome == ProviderOutcome.SUCCEEDED

        # Part A: Hold exclusive row lock on day_row for 0.35s while Scribe runs with timeout=0.1s
        lock_acquired = threading.Event()
        lock_released = threading.Event()

        def _hold_day_lock() -> None:
            with pg.sys_engine.begin() as conn:
                conn.execute(
                    text(
                        "SELECT id FROM assistant_provider_windows "
                        "WHERE provider_profile_id = 'org_pg_lock_budget' AND window_kind = 'day' "
                        "FOR UPDATE"
                    )
                ).scalar_one()
                lock_acquired.set()
                time.sleep(0.35)
            lock_released.set()

        t_lock = threading.Thread(target=_hold_day_lock)
        t_lock.start()
        assert lock_acquired.wait(timeout=2.0)

        scribe = ScribeService()
        scribe.gateway = ProviderGateway(
            clock=lambda: fixed_now,
            default_timeout_seconds=0.1,
        )
        scribe.system_bind = pg.sys_engine
        scribe.client = make_sync_test_double(
            Mock(side_effect=AssertionError("DB lock timeout must prevent transport!"))
        )

        t0 = time.monotonic()
        with Session(pg.app_engine, expire_on_commit=False) as app_s1:
            app_s1.execute(
                text(
                    "SELECT set_config('rls.tenant_id', '1', false), "
                    "set_config('rls.user_id', '101', false)"
                )
            )
            with pytest.raises(ProviderGatewayDeniedError) as lock_exc:
                scribe.analyze_dictation(
                    "Blocked on PG day row lock",
                    tenant_id=1,
                    user_id=101,
                    idempotency_key="pg-lock-timeout-scribe",
                    session=app_s1,
                )
            elapsed = time.monotonic() - t0
            assert elapsed < 0.25, f"Request waited too long on PG lock: {elapsed:.3f}s"
            assert lock_exc.value.result.outcome == ProviderOutcome.NOT_DISPATCHED
            assert lock_exc.value.result.dispatched is False
            c1_usage = AIQuotaService.get_window_usage(app_s1, 1)
            assert c1_usage["consumed_count"] == 0
            assert c1_usage["reserved_count"] == 0
            res_row = app_s1.scalar(select(AIReservation).where(AIReservation.tenant_id == 1))
            assert res_row is not None
            assert res_row.status == ReservationStatus.RELEASED.value

        t_lock.join(timeout=2.0)
        assert lock_released.is_set()

        # Part B: Hold pg_advisory_xact_lock on tenant 2 for 0.35s while async gateway runs with timeout=0.1s
        adv_acquired = threading.Event()
        adv_released = threading.Event()

        def _hold_advisory_lock() -> None:
            with pg.app_engine.begin() as conn:
                conn.execute(text("SELECT pg_advisory_xact_lock(720018, 2)"))
                adv_acquired.set()
                time.sleep(0.35)
            adv_released.set()

        t_adv = threading.Thread(target=_hold_advisory_lock)

        async def _verify_async_adv_timeout() -> None:
            app_async = create_async_engine(
                pg.app_url.replace("postgresql://", "postgresql+asyncpg://", 1)
            )
            sys_async = create_async_engine(
                pg.sys_url.replace("postgresql://", "postgresql+asyncpg://", 1)
            )
            try:
                async with app_async.connect() as warm_app:
                    await warm_app.execute(text("SELECT 1"))
                async with sys_async.connect() as warm_sys:
                    await warm_sys.execute(text("SELECT 1"))
                t_adv.start()
                assert await asyncio.to_thread(adv_acquired.wait, 2.0)

                gw_locked = ProviderGateway(clock=lambda: fixed_now)
                t_start = time.monotonic()
                res_locked = await gw_locked.execute_async(
                    ProviderRequest(
                        messages=_sample_messages("Blocked on PG advisory lock"),
                        model="openai/gpt-oss-20b",
                        scope="chat",
                        timeout_seconds=0.1,
                        tenant_id=2,
                        user_id=201,
                        client_request_id="pg-adv-timeout-1",
                        app_bind=app_async,
                        system_bind=sys_async,
                    ),
                    transport_client=make_async_test_double(
                        AsyncMock(side_effect=AssertionError("Advisory timeout must block transport!"))
                    ),
                )
                elapsed_adv = time.monotonic() - t_start
                assert elapsed_adv < 0.25, f"Async request exceeded 0.1s deadline on advisory lock: {elapsed_adv:.3f}s"
                assert res_locked.outcome == ProviderOutcome.NOT_DISPATCHED
                assert res_locked.dispatched is False
            finally:
                await app_async.dispose()
                await sys_async.dispose()

        asyncio.run(_verify_async_adv_timeout())
        t_adv.join(timeout=2.0)
        assert adv_released.is_set()


def test_pg_midnight_split_concurrent_first_requests_serialize_concurrency_sync_and_async(
    pg_server_t018, monkeypatch
):
    """Concurrent first admissions on 23:59:59Z and 00:00:01Z serialize strictly on PG advisory lock."""
    import asyncio
    from sqlalchemy.ext.asyncio import create_async_engine

    with _temp_dual_role_pg_db(pg_server_t018, monkeypatch) as pg:
        t_before = datetime(2026, 11, 16, 23, 59, 59, tzinfo=timezone.utc)
        t_after = datetime(2026, 11, 17, 0, 0, 1, tzinfo=timezone.utc)
        spec = LimitGroupSpec(
            limit_group="shared_pool",
            rpm=10,
            rpd=100,
            tpm=50000,
            tpd=500000,
            max_concurrency=1,
            max_concurrency_per_clinic=1,
            max_concurrency_per_user=1,
            max_output_tokens=256,
        )

        # Pre-seed BOTH day/minute window pairs with 0 active concurrency so old WHERE reserved_concurrency > 0
        # predicate alone would miss the concurrent peer across midnight.
        def _seed_zero_windows(profile_id: str) -> None:
            with Session(pg.sys_engine) as s:
                for ts in (t_before, t_after):
                    day_s = ts.replace(hour=0, minute=0, second=0, microsecond=0)
                    min_s = ts.replace(second=0, microsecond=0)
                    s.add(
                        AssistantProviderWindow(
                            id=str(uuid.uuid4()),
                            provider_profile_id=profile_id,
                            limit_group="shared_pool",
                            window_kind="day",
                            window_start_utc=day_s,
                            window_end_utc=day_s + timedelta(days=1),
                            reserved_concurrency=0,
                        )
                    )
                    s.add(
                        AssistantProviderWindow(
                            id=str(uuid.uuid4()),
                            provider_profile_id=profile_id,
                            limit_group="shared_pool",
                            window_kind="minute",
                            window_start_utc=min_s,
                            window_end_utc=min_s + timedelta(minutes=1),
                            reserved_concurrency=0,
                        )
                    )
                s.commit()

        sync_profile = "org_pg_midnight_sync"
        _seed_zero_windows(sync_profile)

        sync_barrier = threading.Barrier(2)
        sync_admitted: list[ProviderCapacityLease] = []
        sync_denied: list[ProviderCapacityUnavailableError] = []
        sync_lock = threading.Lock()

        def _sync_worker(idx: int, when: datetime) -> None:
            uid = 101 if idx == 1 else 201
            sync_barrier.wait(timeout=5.0)
            try:
                lease = ProviderCapacityService.reserve_capacity(
                    account_ref=sync_profile,
                    limit_spec=spec,
                    model_name="openai/gpt-oss-20b",
                    messages=_sample_messages(f"midnight sync {idx}"),
                    now_utc=when,
                    tenant_id=idx,
                    user_id=uid,
                    client_request_id=f"mid-sync-{idx}",
                    system_bind=pg.sys_engine,
                    app_bind=pg.app_engine,
                )
                with sync_lock:
                    sync_admitted.append(lease)
            except ProviderCapacityUnavailableError as exc:
                with sync_lock:
                    sync_denied.append(exc)

        w1 = threading.Thread(target=_sync_worker, args=(1, t_before))
        w2 = threading.Thread(target=_sync_worker, args=(2, t_after))
        w1.start()
        w2.start()
        w1.join(timeout=10.0)
        w2.join(timeout=10.0)

        assert len(sync_admitted) == 1
        assert len(sync_denied) == 1
        assert sync_denied[0].reason == "concurrency_exhausted"

        other_time = t_after if sync_admitted[0].minute_start_utc.day == 16 else t_before
        assert (
            ProviderCapacityService.reconcile_capacity(
                sync_admitted[0],
                dispatched=True,
                succeeded=True,
                uncertain=False,
                status_code=200,
                usage=SimpleNamespace(prompt_tokens=8, completion_tokens=4, total_tokens=12),
                now_utc=sync_admitted[0].minute_start_utc,
                system_bind=pg.sys_engine,
                app_bind=pg.app_engine,
            )
            is True
        )
        follow_lease = ProviderCapacityService.reserve_capacity(
            account_ref=sync_profile,
            limit_spec=spec,
            model_name="openai/gpt-oss-20b",
            messages=_sample_messages("midnight sync follow"),
            now_utc=other_time,
            tenant_id=2,
            user_id=201,
            client_request_id="mid-sync-follow",
            system_bind=pg.sys_engine,
            app_bind=pg.app_engine,
        )
        ProviderCapacityService.reconcile_capacity(
            follow_lease,
            dispatched=False,
            succeeded=False,
            uncertain=False,
            now_utc=other_time,
            system_bind=pg.sys_engine,
            app_bind=pg.app_engine,
        )

        # Async midnight split race across concurrent workers
        async_profile = "org_pg_midnight_async"
        _seed_zero_windows(async_profile)

        async def _verify_async_midnight() -> None:
            app_async = create_async_engine(
                pg.app_url.replace("postgresql://", "postgresql+asyncpg://", 1)
            )
            sys_async = create_async_engine(
                pg.sys_url.replace("postgresql://", "postgresql+asyncpg://", 1)
            )
            try:
                ready_evt = asyncio.Event()
                arrived = 0

                async def _async_worker(idx: int, when: datetime) -> Any:
                    nonlocal arrived
                    uid = 101 if idx == 1 else 201
                    arrived += 1
                    if arrived >= 2:
                        ready_evt.set()
                    else:
                        await ready_evt.wait()
                    return await ProviderCapacityService.async_reserve_capacity(
                        account_ref=async_profile,
                        limit_spec=spec,
                        model_name="openai/gpt-oss-20b",
                        messages=_sample_messages(f"midnight async {idx}"),
                        now_utc=when,
                        tenant_id=idx,
                        user_id=uid,
                        client_request_id=f"mid-async-{idx}",
                        system_bind=sys_async,
                        app_bind=app_async,
                    )

                outcomes = await asyncio.gather(
                    _async_worker(1, t_before),
                    _async_worker(2, t_after),
                    return_exceptions=True,
                )
                leases = [o for o in outcomes if isinstance(o, ProviderCapacityLease)]
                errors = [o for o in outcomes if isinstance(o, ProviderCapacityUnavailableError)]
                assert len(leases) == 1
                assert len(errors) == 1
                assert errors[0].reason == "concurrency_exhausted"

                other_async_time = t_after if leases[0].minute_start_utc.day == 16 else t_before
                assert (
                    await ProviderCapacityService.async_reconcile_capacity(
                        leases[0],
                        dispatched=True,
                        succeeded=True,
                        uncertain=False,
                        status_code=200,
                        usage=SimpleNamespace(prompt_tokens=6, completion_tokens=3, total_tokens=9),
                        now_utc=leases[0].minute_start_utc,
                        system_bind=sys_async,
                        app_bind=app_async,
                    )
                    is True
                )
                follow_async = await ProviderCapacityService.async_reserve_capacity(
                    account_ref=async_profile,
                    limit_spec=spec,
                    model_name="openai/gpt-oss-20b",
                    messages=_sample_messages("midnight async follow"),
                    now_utc=other_async_time,
                    tenant_id=2,
                    user_id=201,
                    client_request_id="mid-async-follow",
                    system_bind=sys_async,
                    app_bind=app_async,
                )
                await ProviderCapacityService.async_reconcile_capacity(
                    follow_async,
                    dispatched=False,
                    succeeded=False,
                    uncertain=False,
                    now_utc=other_async_time,
                    system_bind=sys_async,
                    app_bind=app_async,
                )
            finally:
                await app_async.dispose()
                await sys_async.dispose()

        asyncio.run(_verify_async_midnight())


def test_pg_durable_receipt_prevents_double_reconcile_and_protects_sibling_lease(
    pg_server_t018, monkeypatch
):
    """If app_sess fails after sys_sess commits, rebuilding/retrying lease heals receipt without double-reconciling or zeroing sibling lease."""
    import asyncio
    from sqlalchemy import event
    from sqlalchemy.exc import OperationalError as SAOperationalError
    from sqlalchemy.ext.asyncio import create_async_engine

    with _temp_dual_role_pg_db(pg_server_t018, monkeypatch) as pg:
        now = datetime(2026, 11, 16, 17, 0, 10, tzinfo=timezone.utc)
        spec = LimitGroupSpec(
            limit_group="shared_pool",
            rpm=10,
            rpd=100,
            tpm=50000,
            tpd=500000,
            max_concurrency=2,
            max_concurrency_per_clinic=2,
            max_concurrency_per_user=2,
            max_output_tokens=256,
        )

        # Part 1: Sync split failure after sys_sess commit while sibling lease G stays active
        f_lease = ProviderCapacityService.reserve_capacity(
            account_ref="org_pg_rcpt_sync",
            limit_spec=spec,
            model_name="openai/gpt-oss-20b",
            messages=_sample_messages("Lease F sync"),
            now_utc=now,
            tenant_id=1,
            user_id=101,
            client_request_id="rcpt-sync-f",
            system_bind=pg.sys_engine,
            app_bind=pg.app_engine,
        )
        g_lease = ProviderCapacityService.reserve_capacity(
            account_ref="org_pg_rcpt_sync",
            limit_spec=spec,
            model_name="openai/gpt-oss-20b",
            messages=_sample_messages("Lease G sync"),
            now_utc=now,
            tenant_id=2,
            user_id=201,
            client_request_id="rcpt-sync-g",
            system_bind=pg.sys_engine,
            app_bind=pg.app_engine,
        )

        inject_sync = {"fail_mark_complete": True}

        def _fail_sync_app_marker(conn, cursor, statement, parameters, context, executemany):
            if (
                inject_sync["fail_mark_complete"]
                and "UPDATE assistant_request_runs" in statement
                and "execution_receipt_refs" in statement
                and any(
                    "window_reconciled" in str(v) and "true" in str(v).lower()
                    for v in (
                        parameters.values()
                        if isinstance(parameters, dict)
                        else (parameters if isinstance(parameters, (list, tuple)) else [])
                    )
                )
            ):
                inject_sync["fail_mark_complete"] = False
                raise SAOperationalError(
                    statement,
                    {},
                    Exception("Simulated app connection loss after sys_sess commit"),
                )

        event.listen(pg.app_engine, "before_cursor_execute", _fail_sync_app_marker)
        try:
            with pytest.raises(SAOperationalError):
                ProviderCapacityService.reconcile_capacity(
                    f_lease,
                    dispatched=True,
                    succeeded=True,
                    uncertain=False,
                    status_code=200,
                    usage=SimpleNamespace(prompt_tokens=13, completion_tokens=5, total_tokens=18),
                    now_utc=now,
                    system_bind=pg.sys_engine,
                    app_bind=pg.app_engine,
                )
        finally:
            event.remove(pg.app_engine, "before_cursor_execute", _fail_sync_app_marker)

        assert inject_sync["fail_mark_complete"] is False
        assert f_lease.reconciled is False

        with Session(pg.app_engine) as app_s:
            app_s.execute(
                text(
                    "SELECT set_config('rls.tenant_id', '1', false), "
                    "set_config('rls.user_id', '101', false)"
                )
            )
            f_run = app_s.scalar(
                select(AssistantRequestRun).where(
                    AssistantRequestRun.id == f_lease.request_run_id
                )
            )
            assert f_run is not None
            assert (f_run.execution_receipt_refs or {}).get("window_reconciled") is not True

        with Session(pg.sys_engine) as sys_s:
            w_mid = sys_s.scalar(
                select(AssistantProviderWindow).where(
                    AssistantProviderWindow.id == f_lease.minute_window_id
                )
            )
            assert w_mid is not None
            assert w_mid.actual_requests == 1
            assert w_mid.reserved_concurrency == 1
            assert w_mid.estimated_requests == 1

        # Rebuild lease F from scratch on another worker and retry reconcile_capacity
        rebuilt_f = ProviderCapacityLease(
            **{
                k: getattr(f_lease, k)
                for k in ProviderCapacityLease.__dataclass_fields__
                if not k.startswith("_")
            }
        )
        assert (
            ProviderCapacityService.reconcile_capacity(
                rebuilt_f,
                dispatched=True,
                succeeded=True,
                uncertain=False,
                status_code=200,
                usage=SimpleNamespace(prompt_tokens=13, completion_tokens=5, total_tokens=18),
                now_utc=now,
                system_bind=pg.sys_engine,
                app_bind=pg.app_engine,
            )
            is False
        )
        assert rebuilt_f.reconciled is True

        with Session(pg.app_engine) as app_s:
            app_s.execute(
                text(
                    "SELECT set_config('rls.tenant_id', '1', false), "
                    "set_config('rls.user_id', '101', false)"
                )
            )
            f_run_healed = app_s.scalar(
                select(AssistantRequestRun).where(
                    AssistantRequestRun.id == f_lease.request_run_id
                )
            )
            assert (f_run_healed.execution_receipt_refs or {}).get("window_reconciled") is True

        # Critical invariant: actual_requests stayed 1 (NOT 2), and sibling G reservation stayed (1, 1)!
        with Session(pg.sys_engine) as sys_s:
            w_after = sys_s.scalar(
                select(AssistantProviderWindow).where(
                    AssistantProviderWindow.id == f_lease.minute_window_id
                )
            )
            assert w_after is not None
            assert w_after.actual_requests == 1
            assert w_after.actual_input_tokens == 13
            assert w_after.actual_output_tokens == 5
            assert w_after.reserved_concurrency == 1
            assert w_after.estimated_requests == 1

        assert (
            ProviderCapacityService.reconcile_capacity(
                g_lease,
                dispatched=True,
                succeeded=True,
                uncertain=False,
                status_code=200,
                usage=SimpleNamespace(prompt_tokens=7, completion_tokens=3, total_tokens=10),
                now_utc=now,
                system_bind=pg.sys_engine,
                app_bind=pg.app_engine,
            )
            is True
        )
        with Session(pg.sys_engine) as sys_s:
            w_final = sys_s.scalar(
                select(AssistantProviderWindow).where(
                    AssistantProviderWindow.id == f_lease.minute_window_id
                )
            )
            assert w_final is not None
            assert w_final.actual_requests == 2
            assert w_final.reserved_concurrency == 0
            assert w_final.estimated_requests == 0

        # Part 2: Exact same split fault injection on async_reconcile_capacity
        async def _verify_async_split_receipt() -> None:
            app_async = create_async_engine(
                pg.app_url.replace("postgresql://", "postgresql+asyncpg://", 1)
            )
            sys_async = create_async_engine(
                pg.sys_url.replace("postgresql://", "postgresql+asyncpg://", 1)
            )
            try:
                af_lease = await ProviderCapacityService.async_reserve_capacity(
                    account_ref="org_pg_rcpt_async",
                    limit_spec=spec,
                    model_name="openai/gpt-oss-20b",
                    messages=_sample_messages("Lease AF async"),
                    now_utc=now,
                    tenant_id=1,
                    user_id=101,
                    client_request_id="rcpt-async-f",
                    system_bind=sys_async,
                    app_bind=app_async,
                )
                ag_lease = await ProviderCapacityService.async_reserve_capacity(
                    account_ref="org_pg_rcpt_async",
                    limit_spec=spec,
                    model_name="openai/gpt-oss-20b",
                    messages=_sample_messages("Lease AG async"),
                    now_utc=now,
                    tenant_id=2,
                    user_id=201,
                    client_request_id="rcpt-async-g",
                    system_bind=sys_async,
                    app_bind=app_async,
                )

                inject_async = {"fail_mark_complete": True}

                def _fail_async_app_marker(conn, cursor, statement, parameters, context, executemany):
                    if (
                        inject_async["fail_mark_complete"]
                        and "UPDATE assistant_request_runs" in statement
                        and "execution_receipt_refs" in statement
                        and any(
                            "window_reconciled" in str(v) and "true" in str(v).lower()
                            for v in (
                                parameters.values()
                                if isinstance(parameters, dict)
                                else (parameters if isinstance(parameters, (list, tuple)) else [])
                            )
                        )
                    ):
                        inject_async["fail_mark_complete"] = False
                        raise SAOperationalError(
                            statement,
                            {},
                            Exception("Simulated async app connection loss after sys_sess commit"),
                        )

                event.listen(app_async.sync_engine, "before_cursor_execute", _fail_async_app_marker)
                try:
                    with pytest.raises(SAOperationalError):
                        await ProviderCapacityService.async_reconcile_capacity(
                            af_lease,
                            dispatched=True,
                            succeeded=True,
                            uncertain=False,
                            status_code=200,
                            usage=SimpleNamespace(prompt_tokens=11, completion_tokens=4, total_tokens=15),
                            now_utc=now,
                            system_bind=sys_async,
                            app_bind=app_async,
                        )
                finally:
                    event.remove(app_async.sync_engine, "before_cursor_execute", _fail_async_app_marker)

                assert inject_async["fail_mark_complete"] is False
                assert af_lease.reconciled is False

                rebuilt_af = ProviderCapacityLease(
                    **{
                        k: getattr(af_lease, k)
                        for k in ProviderCapacityLease.__dataclass_fields__
                        if not k.startswith("_")
                    }
                )
                assert (
                    await ProviderCapacityService.async_reconcile_capacity(
                        rebuilt_af,
                        dispatched=True,
                        succeeded=True,
                        uncertain=False,
                        status_code=200,
                        usage=SimpleNamespace(prompt_tokens=11, completion_tokens=4, total_tokens=15),
                        now_utc=now,
                        system_bind=sys_async,
                        app_bind=app_async,
                    )
                    is False
                )
                assert rebuilt_af.reconciled is True

                with Session(pg.sys_engine) as sys_s:
                    aw = sys_s.scalar(
                        select(AssistantProviderWindow).where(
                            AssistantProviderWindow.id == af_lease.minute_window_id
                        )
                    )
                    assert aw is not None
                    assert aw.actual_requests == 1
                    assert aw.reserved_concurrency == 1
                    assert aw.estimated_requests == 1

                assert (
                    await ProviderCapacityService.async_reconcile_capacity(
                        ag_lease,
                        dispatched=True,
                        succeeded=True,
                        uncertain=False,
                        status_code=200,
                        usage=SimpleNamespace(prompt_tokens=5, completion_tokens=2, total_tokens=7),
                        now_utc=now,
                        system_bind=sys_async,
                        app_bind=app_async,
                    )
                    is True
                )
            finally:
                await app_async.dispose()
                await sys_async.dispose()

        asyncio.run(_verify_async_split_receipt())


def test_pg_saturated_pool_and_post_transport_reconcile_respect_single_request_deadline(
    pg_server_t018, monkeypatch, tmp_path
):
    """Pool checkout timeouts and post-transport reconcile lock waits honor one total deadline cleanly."""
    import asyncio
    from sqlalchemy.ext.asyncio import create_async_engine

    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")
    with _temp_dual_role_pg_db(pg_server_t018, monkeypatch) as pg:
        fixed_now = datetime(2026, 11, 16, 18, 0, 5, tzinfo=timezone.utc)
        _write_profile(
            monkeypatch,
            tmp_path,
            {
                "account_ref": "org_pg_pool_reconcile_budget",
                "limits": {
                    "requests_per_minute": 20,
                    "requests_per_day": 200,
                    "tokens_per_minute": 50000,
                    "tokens_per_day": 500000,
                    "max_concurrency": 4,
                    "max_output_tokens": 256,
                },
            },
            now_utc=fixed_now,
        )

        # 1. Sync PG QueuePool(pool_size=1, max_overflow=0, pool_timeout=10.0) saturation
        sat_sys_engine = create_engine(
            pg.sys_url,
            pool_size=1,
            max_overflow=0,
            pool_timeout=10.0,
        )
        try:
            pool_held = threading.Event()
            pool_released = threading.Event()

            def _hold_sync_pool_conn() -> None:
                with sat_sys_engine.connect() as conn:
                    conn.execute(text("SELECT 1"))
                    pool_held.set()
                    time.sleep(0.35)
                pool_released.set()

            th_pool = threading.Thread(target=_hold_sync_pool_conn)
            th_pool.start()
            assert pool_held.wait(timeout=2.0)

            scribe = ScribeService()
            scribe.gateway = ProviderGateway(
                clock=lambda: fixed_now,
                default_timeout_seconds=0.1,
            )
            scribe.system_bind = sat_sys_engine
            scribe.client = make_sync_test_double(
                Mock(side_effect=AssertionError("Pool checkout timeout must not dispatch!"))
            )
            t0 = time.monotonic()
            with Session(pg.app_engine, expire_on_commit=False) as app_s1:
                app_s1.execute(
                    text(
                        "SELECT set_config('rls.tenant_id', '1', false), "
                        "set_config('rls.user_id', '101', false)"
                    )
                )
                with pytest.raises(ProviderGatewayDeniedError) as pool_exc:
                    scribe.analyze_dictation(
                        "Blocked on saturated sync system pool",
                        tenant_id=1,
                        user_id=101,
                        idempotency_key="pg-sat-sync-scribe",
                        session=app_s1,
                    )
                elapsed_sync_pool = time.monotonic() - t0
                assert elapsed_sync_pool < 0.25, f"Sync pool checkout waited too long: {elapsed_sync_pool:.3f}s"
                assert pool_exc.value.result.outcome == ProviderOutcome.NOT_DISPATCHED
                assert pool_exc.value.result.dispatched is False
                assert pool_exc.value.result.error_code == PROVIDER_CAPACITY_ERROR_CODE
                assert AIQuotaService.get_window_usage(app_s1, 1)["consumed_count"] == 0
                assert AIQuotaService.get_window_usage(app_s1, 1)["reserved_count"] == 0

            th_pool.join(timeout=2.0)
            assert pool_released.is_set()
            # Late connect worker returned connection without leaking pool slot
            deadline_check = time.monotonic() + 2.0
            while sat_sys_engine.pool.checkedout() > 0 and time.monotonic() < deadline_check:
                time.sleep(0.02)
            assert sat_sys_engine.pool.checkedout() == 0

            healthy_res = ProviderGateway(clock=lambda: fixed_now).execute_sync(
                ProviderRequest(
                    messages=_sample_messages("Recovered sync pool"),
                    model="openai/gpt-oss-20b",
                    scope="scribe",
                    timeout_seconds=1.0,
                    system_bind=sat_sys_engine,
                ),
                transport_client=make_sync_test_double(Mock(return_value=_make_completion('{"ok": "recovered"}'))),
            )
            assert healthy_res.outcome == ProviderOutcome.SUCCEEDED
        finally:
            sat_sys_engine.dispose()

        # 2. Async PG saturated pool timeout (<0.25s for 0.1s budget, zero leaked connections)
        async def _verify_async_sat_pool() -> None:
            app_async = create_async_engine(
                pg.app_url.replace("postgresql://", "postgresql+asyncpg://", 1)
            )
            sat_sys_async = create_async_engine(
                pg.sys_url.replace("postgresql://", "postgresql+asyncpg://", 1),
                pool_size=1,
                max_overflow=0,
                pool_timeout=10.0,
            )
            try:
                async with app_async.connect() as warm_app:
                    await warm_app.execute(text("SELECT 1"))

                async_pool_held = asyncio.Event()

                async def _hold_async_conn() -> None:
                    async with sat_sys_async.connect() as conn:
                        await conn.execute(text("SELECT 1"))
                        async_pool_held.set()
                        await asyncio.sleep(0.35)

                holder_task = asyncio.create_task(_hold_async_conn())
                await async_pool_held.wait()

                gw_async = ProviderGateway(clock=lambda: fixed_now)
                t0_a = time.monotonic()
                res_sat = await gw_async.execute_async(
                    ProviderRequest(
                        messages=_sample_messages("Blocked on async saturated pool"),
                        model="openai/gpt-oss-20b",
                        scope="chat",
                        timeout_seconds=0.1,
                        tenant_id=2,
                        user_id=201,
                        client_request_id="pg-sat-async-pool",
                        app_bind=app_async,
                        system_bind=sat_sys_async,
                    ),
                    transport_client=make_async_test_double(
                        AsyncMock(side_effect=AssertionError("Async pool timeout must not dispatch!"))
                    ),
                )
                elapsed_async_pool = time.monotonic() - t0_a
                assert elapsed_async_pool < 0.25, f"Async pool checkout waited too long: {elapsed_async_pool:.3f}s"
                assert res_sat.outcome == ProviderOutcome.NOT_DISPATCHED
                assert res_sat.dispatched is False
                assert res_sat.error_code == PROVIDER_CAPACITY_ERROR_CODE

                await holder_task
                res_ok = await gw_async.execute_async(
                    ProviderRequest(
                        messages=_sample_messages("Recovered async pool"),
                        model="openai/gpt-oss-20b",
                        scope="chat",
                        timeout_seconds=1.0,
                        tenant_id=2,
                        user_id=201,
                        client_request_id="pg-sat-async-recover",
                        app_bind=app_async,
                        system_bind=sat_sys_async,
                    ),
                    transport_client=make_async_test_double(
                        AsyncMock(return_value=_make_completion('{"ok": "recovered async"}'))
                    ),
                )
                assert res_ok.outcome == ProviderOutcome.SUCCEEDED
            finally:
                await app_async.dispose()
                await sat_sys_async.dispose()

        asyncio.run(_verify_async_sat_pool())

        # 3. Post-transport reconcile lock wait respects single total deadline & stays resumable (sync + async)
        gw_reconcile = ProviderGateway(clock=lambda: fixed_now)
        warm = gw_reconcile.execute_sync(
            ProviderRequest(
                messages=_sample_messages("Warm for reconcile timeout"),
                model="openai/gpt-oss-20b",
                scope="chat",
                timeout_seconds=1.0,
                system_bind=pg.sys_engine,
            ),
            transport_client=make_sync_test_double(
                Mock(return_value=_make_completion('{"ok": "warm"}', prompt_tokens=4, completion_tokens=2, total_tokens=6))
            ),
        )
        assert warm.outcome == ProviderOutcome.SUCCEEDED

        # Sync post-transport reconcile blocked on day_row lock for 0.35s with total timeout=0.12s
        sync_holder_started = threading.Event()
        sync_holder_locked = threading.Event()
        sync_holder_done = threading.Event()

        def _lock_after_sync_transport() -> None:
            sync_holder_started.wait(timeout=2.0)
            with pg.sys_engine.begin() as conn:
                conn.execute(
                    text(
                        "SELECT id FROM assistant_provider_windows "
                        "WHERE provider_profile_id = 'org_pg_pool_reconcile_budget' "
                        "AND window_kind = 'day' FOR UPDATE"
                    )
                ).scalar_one()
                sync_holder_locked.set()
                time.sleep(0.35)
            sync_holder_done.set()

        th_post_sync = threading.Thread(target=_lock_after_sync_transport)
        th_post_sync.start()

        def _sync_transport_then_lock(**kwargs):
            sync_holder_started.set()
            assert sync_holder_locked.wait(timeout=2.0)
            return _make_completion('{"ok": "post reconcile sync"}', prompt_tokens=10, completion_tokens=5, total_tokens=15)

        t_sync_rec = time.monotonic()
        res_sync_pending = gw_reconcile.execute_sync(
            ProviderRequest(
                messages=_sample_messages("Sync post reconcile timeout"),
                model="openai/gpt-oss-20b",
                scope="chat",
                timeout_seconds=0.12,
                system_bind=pg.sys_engine,
            ),
            transport_client=make_sync_test_double(_sync_transport_then_lock),
        )
        elapsed_post_sync = time.monotonic() - t_sync_rec
        assert elapsed_post_sync < 0.28, f"Post-transport sync reconcile exceeded deadline: {elapsed_post_sync:.3f}s"
        assert res_sync_pending.outcome == ProviderOutcome.SUCCEEDED
        assert res_sync_pending.dispatched is True
        assert res_sync_pending.content == '{"ok": "post reconcile sync"}'
        assert res_sync_pending.usage is not None
        assert res_sync_pending.usage.prompt_tokens == 10
        assert res_sync_pending.capacity_reconciled is False
        assert res_sync_pending.capacity_reconcile_pending is True
        assert res_sync_pending.capacity_lease is not None
        assert res_sync_pending.capacity_lease.reconciled is False

        th_post_sync.join(timeout=2.0)
        assert sync_holder_done.is_set()

        # Pending lease resumes cleanly after lock release
        assert (
            ProviderCapacityService.reconcile_capacity(
                res_sync_pending.capacity_lease,
                dispatched=True,
                succeeded=True,
                uncertain=False,
                status_code=res_sync_pending.status_code,
                usage=res_sync_pending.usage,
                headers=res_sync_pending.headers,
                now_utc=fixed_now,
                system_bind=pg.sys_engine,
            )
            is True
        )
        assert res_sync_pending.capacity_lease.reconciled is True

        # Async post-transport reconcile blocked on day_row lock for 0.35s with total timeout=0.12s
        async def _verify_post_async_reconcile_timeout() -> None:
            app_async = create_async_engine(
                pg.app_url.replace("postgresql://", "postgresql+asyncpg://", 1)
            )
            sys_async = create_async_engine(
                pg.sys_url.replace("postgresql://", "postgresql+asyncpg://", 1)
            )
            try:
                async with sys_async.connect() as warm_sys:
                    await warm_sys.execute(text("SELECT 1"))

                async_lock_ready = asyncio.Event()

                async def _hold_async_day_lock() -> None:
                    async with sys_async.begin() as conn:
                        await conn.execute(
                            text(
                                "SELECT id FROM assistant_provider_windows "
                                "WHERE provider_profile_id = 'org_pg_pool_reconcile_budget' "
                                "AND window_kind = 'day' FOR UPDATE"
                            )
                        )
                        async_lock_ready.set()
                        await asyncio.sleep(0.35)

                lock_task: Optional[asyncio.Task[None]] = None

                async def _async_transport_then_lock(**kwargs):
                    nonlocal lock_task
                    lock_task = asyncio.create_task(_hold_async_day_lock())
                    await async_lock_ready.wait()
                    return _make_completion('{"ok": "post reconcile async"}', prompt_tokens=12, completion_tokens=6, total_tokens=18)

                t_async_rec = time.monotonic()
                res_async_pending = await gw_reconcile.execute_async(
                    ProviderRequest(
                        messages=_sample_messages("Async post reconcile timeout"),
                        model="openai/gpt-oss-20b",
                        scope="chat",
                        timeout_seconds=0.12,
                        system_bind=sys_async,
                    ),
                    transport_client=make_async_test_double(_async_transport_then_lock),
                )
                elapsed_post_async = time.monotonic() - t_async_rec
                assert elapsed_post_async < 0.28, f"Post-transport async reconcile exceeded deadline: {elapsed_post_async:.3f}s"
                assert res_async_pending.outcome == ProviderOutcome.SUCCEEDED
                assert res_async_pending.dispatched is True
                assert res_async_pending.content == '{"ok": "post reconcile async"}'
                assert res_async_pending.capacity_reconciled is False
                assert res_async_pending.capacity_reconcile_pending is True
                assert res_async_pending.capacity_lease is not None
                assert res_async_pending.capacity_lease.reconciled is False

                assert lock_task is not None
                await lock_task
                assert (
                    await ProviderCapacityService.async_reconcile_capacity(
                        res_async_pending.capacity_lease,
                        dispatched=True,
                        succeeded=True,
                        uncertain=False,
                        status_code=res_async_pending.status_code,
                        usage=res_async_pending.usage,
                        headers=res_async_pending.headers,
                        now_utc=fixed_now,
                        system_bind=sys_async,
                    )
                    is True
                )
                assert res_async_pending.capacity_lease.reconciled is True
            finally:
                await app_async.dispose()
                await sys_async.dispose()

        asyncio.run(_verify_post_async_reconcile_timeout())

        with Session(pg.sys_engine) as sys_s:
            min_w = sys_s.scalar(
                select(AssistantProviderWindow).where(
                    AssistantProviderWindow.provider_profile_id == "org_pg_pool_reconcile_budget",
                    AssistantProviderWindow.window_kind == "minute",
                )
            )
            assert min_w is not None
            assert min_w.reserved_concurrency == 0
            assert min_w.estimated_requests == 0
            assert min_w.actual_requests == 5


def test_pg_durable_pending_settlement_recovers_across_services_sync_and_async(
    pg_server_t018, monkeypatch, tmp_path
):
    """Finding 1 regression: deferred post-dispatch settlement recovers durably across fresh services with zero old objects."""
    import asyncio
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from backend.database import CustomAsyncRlsSession, RlsContext

    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")
    for k in ("GROQ_BASE_URL", "GROQ_CUSTOM_HEADERS"):
        monkeypatch.delenv(k, raising=False)

    with _temp_dual_role_pg_db(pg_server_t018, monkeypatch) as pg:
        fixed_now = datetime(2026, 11, 16, 19, 0, 5, tzinfo=timezone.utc)
        limits = {
            "requests_per_minute": 20,
            "requests_per_day": 200,
            "tokens_per_minute": 50000,
            "tokens_per_day": 500000,
            "max_concurrency": 1,
            "max_output_tokens": 256,
        }

        # Warm sync PG pools (2 concurrent conns each), Groq SDK schema compilation,
        # and SQLAlchemy capacity statements on a separate non-interfering account/run
        # so cold-start overhead does not consume Part 1's 0.12s deadline budget.
        with (
            pg.app_engine.connect() as app_c1,
            pg.app_engine.connect() as app_c2,
            pg.sys_engine.connect() as sys_c1,
            pg.sys_engine.connect() as sys_c2,
        ):
            app_c1.execute(text("SELECT 1"))
            app_c2.execute(text("SELECT 1"))
            sys_c1.execute(text("SELECT 1"))
            sys_c2.execute(text("SELECT 1"))
        _write_profile(
            monkeypatch,
            tmp_path,
            {"account_ref": "org_pg_f1_warm_sync", "limits": limits},
            now_utc=fixed_now,
        )
        warm_sync_sdk = Groq(
            api_key=os.environ["GROQ_API_KEY"],
            base_url="https://api.groq.com",
            http_client=httpx.Client(
                transport=httpx.MockTransport(
                    lambda req: httpx.Response(
                        200,
                        json={
                            "id": "chatcmpl-f1-warm-sync",
                            "object": "chat.completion",
                            "created": 0,
                            "model": "openai/gpt-oss-120b",
                            "choices": [
                                {
                                    "index": 0,
                                    "finish_reason": "stop",
                                    "message": {"role": "assistant", "content": '{"ok": true}'},
                                }
                            ],
                            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                        },
                        request=req,
                    )
                ),
                trust_env=False,
            ),
            max_retries=0,
        )
        try:
            warm_sync_res = ProviderGateway(clock=lambda: fixed_now).execute_sync(
                ProviderRequest(
                    messages=_sample_messages("Warm sync SDK and PG statements"),
                    model="openai/gpt-oss-120b",
                    scope="scribe",
                    timeout_seconds=5.0,
                    tenant_id=2,
                    user_id=201,
                    client_request_id="f1-warm-sync",
                    app_bind=pg.app_engine,
                    system_bind=pg.sys_engine,
                ),
                transport_client=warm_sync_sdk,
            )
            assert warm_sync_res.outcome == ProviderOutcome.SUCCEEDED
        finally:
            warm_sync_sdk.close()

        # Part 1: Sync Scribe path (real Groq SDK + MockTransport) with day_row lock held 0.35s, timeout=0.12s
        acct_sync = "org_pg_f1_sync"
        _write_profile(
            monkeypatch,
            tmp_path,
            {"account_ref": acct_sync, "limits": limits},
            now_utc=fixed_now,
        )
        sent = threading.Event()
        locked = threading.Event()

        def _hold_day_lock() -> None:
            assert sent.wait(timeout=3.0)
            with pg.sys_engine.begin() as conn:
                conn.execute(
                    select(AssistantProviderWindow)
                    .where(
                        AssistantProviderWindow.provider_profile_id == acct_sync,
                        AssistantProviderWindow.window_kind == "day",
                    )
                    .with_for_update()
                ).all()
                locked.set()
                time.sleep(0.35)

        th_lock = threading.Thread(target=_hold_day_lock)
        th_lock.start()
        sync_hits: list[int] = []

        def _sync_handler(req: httpx.Request) -> httpx.Response:
            sync_hits.append(1)
            sent.set()
            assert locked.wait(timeout=3.0)
            return httpx.Response(
                200,
                json={
                    "id": "chatcmpl-f1-sync",
                    "object": "chat.completion",
                    "created": 0,
                    "model": "openai/gpt-oss-120b",
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "stop",
                            "message": {"role": "assistant", "content": '{"procedures":[]}'},
                        }
                    ],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 3, "total_tokens": 13},
                },
                request=req,
            )

        sdk_sync = Groq(
            api_key=os.environ["GROQ_API_KEY"],
            base_url="https://api.groq.com",
            http_client=httpx.Client(transport=httpx.MockTransport(_sync_handler), trust_env=False),
            max_retries=0,
        )
        try:
            with pg.sys_engine.connect() as c:
                c.execute(text("SELECT 1"))
            scribe1 = ScribeService()
            scribe1.gateway = ProviderGateway(clock=lambda: fixed_now, default_timeout_seconds=0.12)
            scribe1.system_bind = pg.sys_engine
            scribe1.client = sdk_sync
            with Session(pg.app_engine, expire_on_commit=False) as app_s:
                app_s.execute(
                    text(
                        "SELECT set_config('rls.tenant_id', '1', false), "
                        "set_config('rls.user_id', '101', false)"
                    )
                )
                t0 = time.monotonic()
                out = scribe1.analyze_dictation(
                    "Synthetic generic dictation",
                    tenant_id=1,
                    user_id=101,
                    idempotency_key="f1-scribe-1",
                    session=app_s,
                )
                elapsed = time.monotonic() - t0
                assert out == []
                assert elapsed < 0.28, f"Scribe exceeded bounded deadline: {elapsed:.3f}s"
                assert scribe1.last_provider_result is not None
                assert scribe1.last_provider_result.capacity_reconcile_pending is True
                assert AIQuotaService.get_window_usage(app_s, 1)["consumed_count"] == 1

            th_lock.join(timeout=3.0)
            assert not th_lock.is_alive()

            # Dispose old service and lease completely (no in-memory object retained)
            del scribe1

            # Next request through a brand new ScribeService (new minute, max_concurrency=1)
            # must recover the durable obligation automatically, settle exact counters/receipt,
            # and admit the next request!
            scribe2 = ScribeService()
            scribe2.gateway = ProviderGateway(
                clock=lambda: fixed_now + timedelta(minutes=1),
                default_timeout_seconds=1.0,
            )
            scribe2.system_bind = pg.sys_engine
            scribe2.client = sdk_sync
            with Session(pg.app_engine, expire_on_commit=False) as app_s2:
                app_s2.execute(
                    text(
                        "SELECT set_config('rls.tenant_id', '1', false), "
                        "set_config('rls.user_id', '101', false)"
                    )
                )
                out2 = scribe2.analyze_dictation(
                    "Second synthetic dictation",
                    tenant_id=1,
                    user_id=101,
                    idempotency_key="f1-scribe-2",
                    session=app_s2,
                )
                assert out2 == []
                assert len(sync_hits) == 2

            with Session(pg.sys_engine) as sys_s:
                min1 = sys_s.scalar(
                    select(AssistantProviderWindow).where(
                        AssistantProviderWindow.provider_profile_id == acct_sync,
                        AssistantProviderWindow.window_kind == "minute",
                        AssistantProviderWindow.window_start_utc
                        == fixed_now.replace(second=0, microsecond=0),
                    )
                )
                assert min1 is not None
                assert min1.estimated_requests == 0
                assert min1.actual_requests == 1
                assert min1.actual_input_tokens == 10
                assert min1.actual_output_tokens == 3
                assert min1.reserved_concurrency == 0

                run1 = sys_s.scalar(
                    select(AssistantRequestRun).where(
                        AssistantRequestRun.tenant_id == 1,
                        AssistantRequestRun.owner_user_id == 101,
                        AssistantRequestRun.client_request_id == "f1-scribe-1",
                    )
                )
                assert run1 is not None
                assert run1.dispatch_state == "succeeded"
                assert (run1.execution_receipt_refs or {}).get("window_reconciled") is True
                assert run1.actual_input_tokens == 10
                assert run1.actual_output_tokens == 3
        finally:
            sdk_sync.close()
            th_lock.join(timeout=3.0)

        # Part 2: Async AIService path (AsyncGroq + MockTransport) with day_row lock held 0.35s, timeout=0.12s
        acct_async = "org_pg_f1_async"
        _write_profile(
            monkeypatch,
            tmp_path,
            {"account_ref": acct_async, "limits": limits},
            now_utc=fixed_now,
        )
        monkeypatch.setattr(knowledge_store, "search", lambda *args, **kwargs: [])
        monkeypatch.setattr(state_manager, "_sessions", {})
        monkeypatch.setattr(rate_limiter, "_requests", defaultdict(list))

        async def _verify_async_service_recovery() -> None:
            app_async = create_async_engine(
                pg.app_url.replace("postgresql://", "postgresql+asyncpg://", 1)
            )
            sys_async = create_async_engine(
                pg.sys_url.replace("postgresql://", "postgresql+asyncpg://", 1)
            )
            maker = async_sessionmaker(
                bind=app_async,
                class_=CustomAsyncRlsSession,
                expire_on_commit=False,
                autoflush=False,
            )
            async_hits: list[int] = []
            lock_ready = asyncio.Event()
            lock_task: Optional[asyncio.Task[None]] = None

            async def _hold_async_day_lock() -> None:
                async with sys_async.begin() as conn:
                    await conn.execute(
                        select(AssistantProviderWindow)
                        .where(
                            AssistantProviderWindow.provider_profile_id == acct_async,
                            AssistantProviderWindow.window_kind == "day",
                        )
                        .with_for_update()
                    )
                    lock_ready.set()
                    await asyncio.sleep(0.35)

            async def _async_handler(req: httpx.Request) -> httpx.Response:
                nonlocal lock_task
                async_hits.append(1)
                if len(async_hits) == 1:
                    lock_task = asyncio.create_task(_hold_async_day_lock())
                    await lock_ready.wait()
                return httpx.Response(
                    200,
                    json={
                        "id": f"chatcmpl-f1-async-{len(async_hits)}",
                        "object": "chat.completion",
                        "created": 0,
                        "model": "openai/gpt-oss-20b",
                        "choices": [
                            {
                                "index": 0,
                                "finish_reason": "stop",
                                "message": {
                                    "role": "assistant",
                                    "content": '{"tool":"response","message":"Synthetic async reply."}',
                                },
                            }
                        ],
                        "usage": {"prompt_tokens": 14, "completion_tokens": 6, "total_tokens": 20},
                    },
                    request=req,
                )

            sdk_async = AsyncGroq(
                api_key=os.environ["GROQ_API_KEY"],
                base_url="https://api.groq.com",
                http_client=httpx.AsyncClient(
                    transport=httpx.MockTransport(_async_handler), trust_env=False
                ),
                max_retries=0,
            )
            try:
                # Warm 2 concurrent asyncpg connections per pool (lock holder + reconcile),
                # AsyncGroq SDK, and SQLAlchemy async capacity statements on a separate
                # non-interfering account/run before Part 2's 0.12s deadline budget.
                async with (
                    app_async.connect() as app_a1,
                    app_async.connect() as app_a2,
                    sys_async.connect() as sys_a1,
                    sys_async.connect() as sys_a2,
                ):
                    await app_a1.execute(text("SELECT 1"))
                    await app_a2.execute(text("SELECT 1"))
                    await sys_a1.execute(text("SELECT 1"))
                    await sys_a2.execute(text("SELECT 1"))

                _write_profile(
                    monkeypatch,
                    tmp_path,
                    {"account_ref": "org_pg_f1_warm_async", "limits": limits},
                    now_utc=fixed_now,
                )

                async def _warm_async_handler(req: httpx.Request) -> httpx.Response:
                    return httpx.Response(
                        200,
                        json={
                            "id": "chatcmpl-f1-warm-async",
                            "object": "chat.completion",
                            "created": 0,
                            "model": "openai/gpt-oss-20b",
                            "choices": [
                                {
                                    "index": 0,
                                    "finish_reason": "stop",
                                    "message": {"role": "assistant", "content": '{"ok": true}'},
                                }
                            ],
                            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                        },
                        request=req,
                    )

                warm_async_sdk = AsyncGroq(
                    api_key=os.environ["GROQ_API_KEY"],
                    base_url="https://api.groq.com",
                    http_client=httpx.AsyncClient(
                        transport=httpx.MockTransport(_warm_async_handler), trust_env=False
                    ),
                    max_retries=0,
                )
                try:
                    warm_async_res = await ProviderGateway(clock=lambda: fixed_now).execute_async(
                        ProviderRequest(
                            messages=_sample_messages("Warm async SDK and PG statements"),
                            model="openai/gpt-oss-20b",
                            scope="direct_analysis",
                            timeout_seconds=5.0,
                            tenant_id=2,
                            user_id=201,
                            client_request_id="f1-warm-async",
                            app_bind=app_async,
                            system_bind=sys_async,
                        ),
                        transport_client=warm_async_sdk,
                    )
                    assert warm_async_res.outcome == ProviderOutcome.SUCCEEDED
                finally:
                    await warm_async_sdk.close()

                _write_profile(
                    monkeypatch,
                    tmp_path,
                    {"account_ref": acct_async, "limits": limits},
                    now_utc=fixed_now,
                )
                async with maker(context=RlsContext(tenant_id=1)) as db1:
                    user1 = await db1.get(models.User, 101)
                    assert user1 is not None
                    agent1 = AIAgent()
                    agent1.client = sdk_async
                    agent1.gateway = ProviderGateway(
                        clock=lambda: fixed_now,
                        default_timeout_seconds=0.12,
                    )
                    monkeypatch.setattr("backend.services.ai_service.get_agent", lambda a=agent1: a)
                    ai1 = AIService(db1, user1, system_bind=sys_async)
                    t0 = time.monotonic()
                    res1 = await ai1.analyze_direct(
                        "تحليل مالي قصير", idempotency_key="f1-async-direct-1"
                    )
                    elapsed = time.monotonic() - t0
                    assert res1.success is True
                    assert elapsed < 0.28, f"Async AIService exceeded deadline: {elapsed:.3f}s"
                    assert agent1.last_provider_result is not None
                    assert agent1.last_provider_result.capacity_reconcile_pending is True

                assert lock_task is not None
                await lock_task
                del ai1, agent1

                async with maker(context=RlsContext(tenant_id=1)) as db2:
                    user1_b = await db2.get(models.User, 101)
                    assert user1_b is not None
                    agent2 = AIAgent()
                    agent2.client = sdk_async
                    agent2.gateway = ProviderGateway(
                        clock=lambda: fixed_now + timedelta(minutes=1),
                        default_timeout_seconds=1.0,
                    )
                    monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent2)
                    ai2 = AIService(db2, user1_b, system_bind=sys_async)
                    res2 = await ai2.analyze_direct(
                        "تحليل مالي ثاني", idempotency_key="f1-async-direct-2"
                    )
                    assert res2.success is True
                    assert len(async_hits) == 2

                with Session(pg.sys_engine) as sys_s:
                    min1 = sys_s.scalar(
                        select(AssistantProviderWindow).where(
                            AssistantProviderWindow.provider_profile_id == acct_async,
                            AssistantProviderWindow.window_kind == "minute",
                            AssistantProviderWindow.window_start_utc
                            == fixed_now.replace(second=0, microsecond=0),
                        )
                    )
                    assert min1 is not None
                    assert min1.estimated_requests == 0
                    assert min1.actual_requests == 1
                    assert min1.actual_input_tokens == 14
                    assert min1.actual_output_tokens == 6
                    assert min1.reserved_concurrency == 0

                    run_a1 = sys_s.scalar(
                        select(AssistantRequestRun).where(
                            AssistantRequestRun.tenant_id == 1,
                            AssistantRequestRun.owner_user_id == 101,
                            AssistantRequestRun.client_request_id == "f1-async-direct-1",
                        )
                    )
                    assert run_a1 is not None
                    assert run_a1.dispatch_state == "succeeded"
                    assert (run_a1.execution_receipt_refs or {}).get("window_reconciled") is True

                # Part 2b: Async AIService.process_query (chat path) + explicit fresh-worker recovery
                chat_now = fixed_now + timedelta(minutes=2)
                chat_lock_ready = asyncio.Event()
                chat_lock_task: Optional[asyncio.Task[None]] = None
                chat_hits: list[int] = []

                async def _hold_chat_day_lock() -> None:
                    async with sys_async.begin() as conn:
                        await conn.execute(
                            select(AssistantProviderWindow)
                            .where(
                                AssistantProviderWindow.provider_profile_id == acct_async,
                                AssistantProviderWindow.window_kind == "day",
                            )
                            .with_for_update()
                        )
                        chat_lock_ready.set()
                        await asyncio.sleep(0.35)

                async def _chat_handler(req: httpx.Request) -> httpx.Response:
                    nonlocal chat_lock_task
                    chat_hits.append(1)
                    if len(chat_hits) == 1:
                        chat_lock_task = asyncio.create_task(_hold_chat_day_lock())
                        await chat_lock_ready.wait()
                    return httpx.Response(
                        200,
                        json={
                            "id": f"chatcmpl-f1-chat-{len(chat_hits)}",
                            "object": "chat.completion",
                            "created": 0,
                            "model": "openai/gpt-oss-20b",
                            "choices": [
                                {
                                    "index": 0,
                                    "finish_reason": "stop",
                                    "message": {
                                        "role": "assistant",
                                        "content": '{"tool":"response","message":"مرحبا بك"}',
                                    },
                                }
                            ],
                            "usage": {"prompt_tokens": 11, "completion_tokens": 4, "total_tokens": 15},
                        },
                        request=req,
                    )

                sdk_chat = AsyncGroq(
                    api_key=os.environ["GROQ_API_KEY"],
                    base_url="https://api.groq.com",
                    http_client=httpx.AsyncClient(
                        transport=httpx.MockTransport(_chat_handler), trust_env=False
                    ),
                    max_retries=0,
                )
                try:
                    async with maker(context=RlsContext(tenant_id=1)) as db3:
                        user3 = await db3.get(models.User, 101)
                        assert user3 is not None
                        agent3 = AIAgent()
                        agent3.client = sdk_chat
                        agent3.gateway = ProviderGateway(
                            clock=lambda: chat_now,
                            default_timeout_seconds=0.12,
                        )
                        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda a=agent3: a)
                        ai3 = AIService(db3, user3, system_bind=sys_async)
                        res_chat1 = await ai3.process_query(
                            "مرحبا", idempotency_key="f1-async-chat-1"
                        )
                        assert res_chat1.success is True
                        assert agent3.last_provider_result is not None
                        assert agent3.last_provider_result.capacity_reconcile_pending is True

                    assert chat_lock_task is not None
                    await chat_lock_task
                    del ai3, agent3

                    # Fresh worker recovers from durable DB state with zero old objects
                    recovered_items = await ProviderGateway(
                        clock=lambda: chat_now + timedelta(seconds=1)
                    ).recover_pending_capacity_async(
                        account_ref=acct_async,
                        tenant_id=1,
                        user_id=101,
                        system_bind=sys_async,
                        app_bind=app_async,
                    )
                    assert recovered_items >= 1

                    with Session(pg.sys_engine) as sys_s:
                        min_chat = sys_s.scalar(
                            select(AssistantProviderWindow).where(
                                AssistantProviderWindow.provider_profile_id == acct_async,
                                AssistantProviderWindow.window_kind == "minute",
                                AssistantProviderWindow.window_start_utc
                                == chat_now.replace(second=0, microsecond=0),
                            )
                        )
                        assert min_chat is not None
                        assert min_chat.estimated_requests == 0
                        assert min_chat.actual_requests == 1
                        assert min_chat.actual_input_tokens == 11
                        assert min_chat.actual_output_tokens == 4
                        assert min_chat.reserved_concurrency == 0

                        run_chat = sys_s.scalar(
                            select(AssistantRequestRun).where(
                                AssistantRequestRun.tenant_id == 1,
                                AssistantRequestRun.owner_user_id == 101,
                                AssistantRequestRun.client_request_id == "f1-async-chat-1",
                            )
                        )
                        assert run_chat is not None
                        assert run_chat.dispatch_state == "succeeded"
                        assert (run_chat.execution_receipt_refs or {}).get("window_reconciled") is True

                    # Next chat request in same minute is now admitted cleanly
                    async with maker(context=RlsContext(tenant_id=1)) as db4:
                        user4 = await db4.get(models.User, 101)
                        assert user4 is not None
                        agent4 = AIAgent()
                        agent4.client = sdk_chat
                        agent4.gateway = ProviderGateway(
                            clock=lambda: chat_now + timedelta(seconds=2),
                            default_timeout_seconds=1.0,
                        )
                        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent4)
                        ai4 = AIService(db4, user4, system_bind=sys_async)
                        res_chat2 = await ai4.process_query(
                            "كيف حالك", idempotency_key="f1-async-chat-2"
                        )
                        assert res_chat2.success is True
                        assert len(chat_hits) == 2
                finally:
                    await sdk_chat.close()
            finally:
                await sdk_async.close()
                await app_async.dispose()
                await sys_async.dispose()

        asyncio.run(_verify_async_service_recovery())

        # Part 3: Conservative uncertain settlement when outcome could NOT be saved to app DB
        # (real PG row lock on AssistantRequestRun during reconcile -> pending -> deadline expires -> fresh worker settles conservatively)
        acct_unc = "org_pg_f1_uncertain"
        _write_profile(
            monkeypatch,
            tmp_path,
            {"account_ref": acct_unc, "limits": limits},
            now_utc=fixed_now,
        )
        unc_sent = threading.Event()
        unc_locked = threading.Event()

        def _hold_unc_run_lock() -> None:
            assert unc_sent.wait(timeout=3.0)
            with pg.sys_engine.begin() as conn:
                conn.execute(
                    select(AssistantRequestRun)
                    .where(
                        AssistantRequestRun.tenant_id == 2,
                        AssistantRequestRun.owner_user_id == 201,
                        AssistantRequestRun.client_request_id == "f1-uncertain-1",
                    )
                    .with_for_update()
                ).all()
                unc_locked.set()
                time.sleep(0.35)

        th_unc = threading.Thread(target=_hold_unc_run_lock)
        th_unc.start()

        def _unc_transport(**kwargs):
            unc_sent.set()
            assert unc_locked.wait(timeout=3.0)
            return _make_completion('{"ok": true}', prompt_tokens=5, completion_tokens=2, total_tokens=7)

        gw_unc = ProviderGateway(clock=lambda: fixed_now)
        res_unc = gw_unc.execute_sync(
            ProviderRequest(
                messages=_sample_messages("Uncertain outcome fallback"),
                model="openai/gpt-oss-20b",
                scope="chat",
                timeout_seconds=0.12,
                capacity_wait_seconds=0.0,
                tenant_id=2,
                user_id=201,
                client_request_id="f1-uncertain-1",
                app_bind=pg.app_engine,
                system_bind=pg.sys_engine,
            ),
            transport_client=make_sync_test_double(_unc_transport),
        )
        th_unc.join(timeout=3.0)
        assert res_unc.outcome == ProviderOutcome.SUCCEEDED
        assert res_unc.capacity_reconcile_pending is True
        del gw_unc, res_unc

        gw_fresh = ProviderGateway(clock=lambda: fixed_now + timedelta(minutes=1))
        follow_unc = gw_fresh.execute_sync(
            ProviderRequest(
                messages=_sample_messages("Next request recovers uncertain conservatively"),
                model="openai/gpt-oss-20b",
                scope="chat",
                timeout_seconds=1.0,
                capacity_wait_seconds=0.0,
                tenant_id=2,
                user_id=201,
                client_request_id="f1-uncertain-2",
                app_bind=pg.app_engine,
                system_bind=pg.sys_engine,
            ),
            transport_client=make_sync_test_double(
                Mock(return_value=_make_completion('{"ok": true}', prompt_tokens=9, completion_tokens=4, total_tokens=13))
            ),
        )
        assert follow_unc.outcome == ProviderOutcome.SUCCEEDED
        with Session(pg.sys_engine) as sys_s:
            min_unc = sys_s.scalar(
                select(AssistantProviderWindow).where(
                    AssistantProviderWindow.provider_profile_id == acct_unc,
                    AssistantProviderWindow.window_kind == "minute",
                    AssistantProviderWindow.window_start_utc
                    == fixed_now.replace(second=0, microsecond=0),
                )
            )
            assert min_unc is not None
            # Must settle conservatively (actual_requests=1, reserved output tokens charged, NOT released to 0!)
            assert min_unc.actual_requests == 1
            assert min_unc.actual_output_tokens == 256
            assert min_unc.estimated_requests == 0
            assert min_unc.reserved_concurrency == 0
            run_unc = sys_s.scalar(
                select(AssistantRequestRun).where(
                    AssistantRequestRun.tenant_id == 2,
                    AssistantRequestRun.client_request_id == "f1-uncertain-1",
                )
            )
            assert run_unc is not None
            assert run_unc.dispatch_state == "uncertain"
            assert (run_unc.execution_receipt_refs or {}).get("window_reconciled") is True


def test_pg_post_system_commit_handoff_failure_recovers_and_preserves_sibling_sync_and_async(
    pg_server_t018, monkeypatch, tmp_path
):
    """Finding 2 regression: failure between sys_sess commit and lease return never leaks/escapes raw OperationalError and preserves sibling lease."""
    import asyncio
    from sqlalchemy import event
    from sqlalchemy.ext.asyncio import create_async_engine

    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")
    with _temp_dual_role_pg_db(pg_server_t018, monkeypatch) as pg:
        fixed_now = datetime(2026, 11, 16, 20, 0, 5, tzinfo=timezone.utc)
        spec_conc2 = LimitGroupSpec(
            limit_group="shared_pool",
            rpm=20,
            rpd=200,
            tpm=50000,
            tpd=500000,
            max_concurrency=2,
            max_concurrency_per_clinic=1,
            max_concurrency_per_user=1,
            max_output_tokens=256,
        )
        limits = {
            "requests_per_minute": 20,
            "requests_per_day": 200,
            "tokens_per_minute": 50000,
            "tokens_per_day": 500000,
            "max_concurrency": 2,
            "max_concurrency_per_clinic": 1,
            "max_concurrency_per_user": 1,
            "max_output_tokens": 256,
        }

        # Part 1: Sync handoff lock timeout after system commit while sibling lease G stays active
        acct_sync = "org_pg_f2_sync"
        _write_profile(
            monkeypatch,
            tmp_path,
            {"account_ref": acct_sync, "limits": limits},
            now_utc=fixed_now,
        )
        sibling_lease = ProviderCapacityService.reserve_capacity(
            account_ref=acct_sync,
            limit_spec=spec_conc2,
            model_name="openai/gpt-oss-20b",
            messages=_sample_messages("Active sibling lease sync"),
            now_utc=fixed_now,
            tenant_id=1,
            user_id=101,
            client_request_id="f2-sibling-sync",
            system_bind=pg.sys_engine,
            app_bind=pg.app_engine,
            timeout_budget_seconds=10.0,
        )

        begin_lock = threading.Event()
        have_lock = threading.Event()
        once = {"done": False}
        hits: list[int] = []

        def _hold_run_lock() -> None:
            assert begin_lock.wait(timeout=3.0)
            with pg.sys_engine.begin() as conn:
                conn.execute(
                    select(AssistantRequestRun)
                    .where(
                        AssistantRequestRun.tenant_id == 2,
                        AssistantRequestRun.owner_user_id == 201,
                        AssistantRequestRun.client_request_id == "f2-gap-sync",
                    )
                    .with_for_update()
                ).all()
                have_lock.set()
                time.sleep(0.35)

        th = threading.Thread(target=_hold_run_lock)
        th.start()

        def _after_sys_commit(conn) -> None:
            if not once["done"] and threading.current_thread() is threading.main_thread():
                once["done"] = True
                begin_lock.set()
                assert have_lock.wait(timeout=3.0)

        event.listen(pg.sys_engine, "commit", _after_sys_commit)
        try:
            scribe = ScribeService()
            scribe.gateway = ProviderGateway(clock=lambda: fixed_now, default_timeout_seconds=0.1)
            scribe.system_bind = pg.sys_engine
            scribe.client = make_sync_test_double(
                Mock(side_effect=lambda **kw: (hits.append(1), _make_completion('{"procedures":[]}'))[1])
            )
            with Session(pg.app_engine, expire_on_commit=False) as app_s2:
                app_s2.execute(
                    text(
                        "SELECT set_config('rls.tenant_id', '2', false), "
                        "set_config('rls.user_id', '201', false)"
                    )
                )
                t0 = time.monotonic()
                with pytest.raises(ProviderGatewayDeniedError) as denied_exc:
                    scribe.analyze_dictation(
                        "Blocked during post-sys-commit handoff",
                        tenant_id=2,
                        user_id=201,
                        idempotency_key="f2-gap-sync",
                        session=app_s2,
                    )
                elapsed = time.monotonic() - t0
                assert elapsed < 0.28, f"Sync handoff failure exceeded deadline: {elapsed:.3f}s"
                assert denied_exc.value.result.outcome == ProviderOutcome.NOT_DISPATCHED
                assert denied_exc.value.result.dispatched is False
                assert denied_exc.value.result.error_code == PROVIDER_CAPACITY_ERROR_CODE
                assert not hits
                assert AIQuotaService.get_window_usage(app_s2, 2)["consumed_count"] == 0
                assert AIQuotaService.get_window_usage(app_s2, 2)["reserved_count"] == 0
                res_row = app_s2.scalar(select(AIReservation).where(AIReservation.tenant_id == 2))
                assert res_row is not None
                assert res_row.status == ReservationStatus.RELEASED.value
        finally:
            if event.contains(pg.sys_engine, "commit", _after_sys_commit):
                event.remove(pg.sys_engine, "commit", _after_sys_commit)
            th.join(timeout=3.0)

        del scribe
        # Fresh worker for tenant 2 (note max_concurrency_per_clinic=1!) must recover f2-gap-sync
        # (dispatched=False) AND be admitted, while sibling_lease stays active & untouched!
        gw2 = ProviderGateway(clock=lambda: fixed_now)
        res_recover = gw2.execute_sync(
            ProviderRequest(
                messages=_sample_messages("Fresh worker after sync handoff failure"),
                model="openai/gpt-oss-20b",
                scope="chat",
                timeout_seconds=1.0,
                capacity_wait_seconds=0.0,
                tenant_id=2,
                user_id=201,
                client_request_id="f2-recover-sync",
                app_bind=pg.app_engine,
                system_bind=pg.sys_engine,
            ),
            transport_client=make_sync_test_double(
                Mock(return_value=_make_completion('{"ok": true}', prompt_tokens=7, completion_tokens=3, total_tokens=10))
            ),
        )
        assert res_recover.outcome == ProviderOutcome.SUCCEEDED

        with Session(pg.sys_engine) as sys_s:
            min_w = sys_s.scalar(
                select(AssistantProviderWindow).where(
                    AssistantProviderWindow.id == sibling_lease.minute_window_id
                )
            )
            assert min_w is not None
            # Only sibling_lease (est=1, conc=1) and res_recover (actual=1) remain; f2-gap-sync was compensated to 0!
            assert min_w.reserved_concurrency == 1
            assert min_w.estimated_requests == 1
            assert min_w.actual_requests == 1

            gap_run = sys_s.scalar(
                select(AssistantRequestRun).where(
                    AssistantRequestRun.tenant_id == 2,
                    AssistantRequestRun.client_request_id == "f2-gap-sync",
                )
            )
            assert gap_run is not None
            assert gap_run.dispatch_state == "capacity_blocked"
            assert (gap_run.execution_receipt_refs or {}).get("window_reconciled") is True

        assert (
            ProviderCapacityService.reconcile_capacity(
                sibling_lease,
                dispatched=True,
                succeeded=True,
                uncertain=False,
                status_code=200,
                usage=SimpleNamespace(prompt_tokens=6, completion_tokens=2, total_tokens=8),
                now_utc=fixed_now,
                system_bind=pg.sys_engine,
                app_bind=pg.app_engine,
            )
            is True
        )
        with Session(pg.sys_engine) as sys_s:
            min_w_final = sys_s.scalar(
                select(AssistantProviderWindow).where(
                    AssistantProviderWindow.id == sibling_lease.minute_window_id
                )
            )
            assert min_w_final is not None
            assert min_w_final.reserved_concurrency == 0
            assert min_w_final.estimated_requests == 0
            assert min_w_final.actual_requests == 2

        # Part 2: Async handoff lock timeout after system commit while sibling async lease stays active
        acct_async = "org_pg_f2_async"
        _write_profile(
            monkeypatch,
            tmp_path,
            {"account_ref": acct_async, "limits": limits},
            now_utc=fixed_now,
        )

        async def _verify_async_handoff_gap() -> None:
            app_async = create_async_engine(
                pg.app_url.replace("postgresql://", "postgresql+asyncpg://", 1)
            )
            sys_async = create_async_engine(
                pg.sys_url.replace("postgresql://", "postgresql+asyncpg://", 1)
            )
            try:
                async_sibling = await ProviderCapacityService.async_reserve_capacity(
                    account_ref=acct_async,
                    limit_spec=spec_conc2,
                    model_name="openai/gpt-oss-20b",
                    messages=_sample_messages("Active async sibling"),
                    now_utc=fixed_now,
                    tenant_id=1,
                    user_id=101,
                    client_request_id="f2-sibling-async",
                    system_bind=sys_async,
                    app_bind=app_async,
                    timeout_budget_seconds=10.0,
                )

                async_lock_ready = asyncio.Event()
                lock_holder_task: Optional[asyncio.Task[None]] = None
                async_once = {"done": False}

                async def _hold_async_run_lock() -> None:
                    async with sys_async.begin() as conn:
                        await conn.execute(
                            select(AssistantRequestRun)
                            .where(
                                AssistantRequestRun.tenant_id == 2,
                                AssistantRequestRun.owner_user_id == 201,
                                AssistantRequestRun.client_request_id == "f2-gap-async",
                            )
                            .with_for_update()
                        )
                        async_lock_ready.set()
                        await asyncio.sleep(0.35)

                def _on_async_finalize_update(conn, cursor, statement, parameters, context, executemany):
                    if (
                        not async_once["done"]
                        and "UPDATE assistant_request_runs" in statement
                        and "dispatched" in str(parameters)
                    ):
                        async_once["done"] = True
                        raise RuntimeError("Simulated async post-sys-commit handoff failure")

                # First verify fast immediate compensation when deadline permits,
                # then verify timeout-exhausted durable recovery on lock timeout.
                event.listen(app_async.sync_engine, "before_cursor_execute", _on_async_finalize_update)
                try:
                    gw_fast = ProviderGateway(clock=lambda: fixed_now)
                    res_fast = await gw_fast.execute_async(
                        ProviderRequest(
                            messages=_sample_messages("Fast async handoff error"),
                            model="openai/gpt-oss-20b",
                            scope="chat",
                            timeout_seconds=2.0,
                            capacity_wait_seconds=0.0,
                            tenant_id=2,
                            user_id=201,
                            client_request_id="f2-fast-async",
                            app_bind=app_async,
                            system_bind=sys_async,
                        ),
                        transport_client=make_async_test_double(
                            AsyncMock(side_effect=AssertionError("Must not dispatch"))
                        ),
                    )
                    assert res_fast.outcome == ProviderOutcome.NOT_DISPATCHED
                    assert res_fast.dispatched is False
                finally:
                    event.remove(app_async.sync_engine, "before_cursor_execute", _on_async_finalize_update)

                # Immediate compensation already cleared f2-fast-async, leaving only async_sibling
                with Session(pg.sys_engine) as sys_s:
                    min_mid = sys_s.scalar(
                        select(AssistantProviderWindow).where(
                            AssistantProviderWindow.id == async_sibling.minute_window_id
                        )
                    )
                    assert min_mid is not None
                    assert min_mid.reserved_concurrency == 1
                    assert min_mid.estimated_requests == 1

                # Now trigger real async PG lock timeout at _mark_dispatched (0.1s budget vs 0.35s lock)
                # Hold lock right after app slot commits and before _mark_dispatched runs:
                lock_holder_task = asyncio.create_task(_hold_async_run_lock())
                # Wait until f2-gap-async is inserted? Trigger from sys_async commit event instead:
                await lock_holder_task  # clean placeholder; real trigger below:
                lock_holder_task = None

                # Use a background thread on pg.sys_engine to lock f2-gap-async right on sys commit
                a_begin = threading.Event()
                a_have = threading.Event()
                a_once = {"done": False}

                def _hold_async_gap_thread() -> None:
                    assert a_begin.wait(timeout=3.0)
                    with pg.sys_engine.begin() as conn:
                        conn.execute(
                            select(AssistantRequestRun)
                            .where(
                                AssistantRequestRun.tenant_id == 2,
                                AssistantRequestRun.owner_user_id == 201,
                                AssistantRequestRun.client_request_id == "f2-gap-async",
                            )
                            .with_for_update()
                        ).all()
                        a_have.set()
                        time.sleep(0.35)

                th_a = threading.Thread(target=_hold_async_gap_thread)
                th_a.start()

                def _on_sys_async_commit(conn) -> None:
                    if not a_once["done"]:
                        a_once["done"] = True
                        a_begin.set()
                        assert a_have.wait(timeout=3.0)

                event.listen(sys_async.sync_engine, "commit", _on_sys_async_commit)
                try:
                    gw_a = ProviderGateway(clock=lambda: fixed_now)
                    t0 = time.monotonic()
                    res_gap_a = await gw_a.execute_async(
                        ProviderRequest(
                            messages=_sample_messages("Async handoff lock timeout"),
                            model="openai/gpt-oss-20b",
                            scope="chat",
                            timeout_seconds=0.1,
                            capacity_wait_seconds=0.0,
                            tenant_id=2,
                            user_id=201,
                            client_request_id="f2-gap-async",
                            app_bind=app_async,
                            system_bind=sys_async,
                        ),
                        transport_client=make_async_test_double(
                            AsyncMock(side_effect=AssertionError("Must not dispatch"))
                        ),
                    )
                    elapsed_a = time.monotonic() - t0
                    assert elapsed_a < 0.28, f"Async handoff failure exceeded deadline: {elapsed_a:.3f}s"
                    assert res_gap_a.outcome == ProviderOutcome.NOT_DISPATCHED
                    assert res_gap_a.dispatched is False
                finally:
                    if event.contains(sys_async.sync_engine, "commit", _on_sys_async_commit):
                        event.remove(sys_async.sync_engine, "commit", _on_sys_async_commit)
                    th_a.join(timeout=3.0)

                # Fresh async worker recovers f2-gap-async while preserving async_sibling
                gw_a2 = ProviderGateway(clock=lambda: fixed_now)
                res_a_ok = await gw_a2.execute_async(
                    ProviderRequest(
                        messages=_sample_messages("Fresh async worker recovers handoff"),
                        model="openai/gpt-oss-20b",
                        scope="chat",
                        timeout_seconds=1.0,
                        capacity_wait_seconds=0.0,
                        tenant_id=2,
                        user_id=201,
                        client_request_id="f2-recover-async",
                        app_bind=app_async,
                        system_bind=sys_async,
                    ),
                    transport_client=make_async_test_double(
                        AsyncMock(return_value=_make_completion('{"ok": "async recovered"}', prompt_tokens=5, completion_tokens=3, total_tokens=8))
                    ),
                )
                assert res_a_ok.outcome == ProviderOutcome.SUCCEEDED

                assert (
                    await ProviderCapacityService.async_reconcile_capacity(
                        async_sibling,
                        dispatched=True,
                        succeeded=True,
                        uncertain=False,
                        status_code=200,
                        usage=SimpleNamespace(prompt_tokens=4, completion_tokens=2, total_tokens=6),
                        now_utc=fixed_now,
                        system_bind=sys_async,
                        app_bind=app_async,
                    )
                    is True
                )
                with Session(pg.sys_engine) as sys_s:
                    min_a_final = sys_s.scalar(
                        select(AssistantProviderWindow).where(
                            AssistantProviderWindow.id == async_sibling.minute_window_id
                        )
                    )
                    assert min_a_final is not None
                    assert min_a_final.reserved_concurrency == 0
                    assert min_a_final.estimated_requests == 0
                    assert min_a_final.actual_requests == 2
            finally:
                await app_async.dispose()
                await sys_async.dispose()

        asyncio.run(_verify_async_handoff_gap())


def test_pg_supported_session_bind_bounds_pool_checkout_and_cleans_up(
    pg_server_t018, monkeypatch, tmp_path
):
    """Finding 3 regression: supported Session binds bound pool checkout within request budget with zero late pool leak."""
    from sqlalchemy import event

    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")
    with _temp_dual_role_pg_db(pg_server_t018, monkeypatch) as pg:
        fixed_now = datetime(2026, 11, 16, 21, 0, 5, tzinfo=timezone.utc)
        _write_profile(
            monkeypatch,
            tmp_path,
            {
                "account_ref": "org_pg_f3_session_pool",
                "limits": {
                    "requests_per_minute": 30,
                    "requests_per_day": 300,
                    "tokens_per_minute": 50000,
                    "tokens_per_day": 500000,
                    "max_concurrency": 4,
                    "max_output_tokens": 256,
                },
            },
            now_utc=fixed_now,
        )
        sat_app_engine = create_engine(
            pg.app_url,
            pool_size=1,
            max_overflow=0,
            pool_timeout=2.0,
        )
        try:
            # 1. Fresh supported Session passed as app_bind while sole pool connection is held 0.35s
            held = sat_app_engine.connect()
            held.execute(text("SELECT 1"))
            hits: list[int] = []
            result_box: dict[str, Any] = {}
            started = threading.Event()

            def _call_gateway_with_session() -> None:
                with Session(sat_app_engine, expire_on_commit=False) as app_sess:
                    started.set()
                    t0 = time.monotonic()
                    result_box["out"] = ProviderGateway(clock=lambda: fixed_now).execute_sync(
                        ProviderRequest(
                            messages=_sample_messages("Blocked on app session pool"),
                            model="openai/gpt-oss-20b",
                            scope="scribe",
                            timeout_seconds=0.1,
                            capacity_wait_seconds=0.0,
                            tenant_id=2,
                            user_id=201,
                            client_request_id="f3-session-pool-1",
                            app_bind=app_sess,
                            system_bind=pg.sys_engine,
                        ),
                        transport_client=make_sync_test_double(
                            Mock(side_effect=lambda **kw: (hits.append(1), _make_completion('{"ok": true}'))[1])
                        ),
                    )
                    result_box["elapsed"] = time.monotonic() - t0

            th = threading.Thread(target=_call_gateway_with_session)
            th.start()
            assert started.wait(timeout=2.0)
            th.join(timeout=0.30)
            assert not th.is_alive(), "Gateway Session checkout blocked past request deadline on QueuePool!"
            held.close()
            assert result_box["elapsed"] < 0.25
            assert result_box["out"].outcome == ProviderOutcome.NOT_DISPATCHED
            assert result_box["out"].dispatched is False
            assert not hits

            # Late checkout worker must close cleanly without leaking pool slot
            deadline_check = time.monotonic() + 2.0
            while sat_app_engine.pool.checkedout() > 0 and time.monotonic() < deadline_check:
                time.sleep(0.02)
            assert sat_app_engine.pool.checkedout() == 0

            # Subsequent call reusing the same sat_app_engine + Session succeeds
            with Session(sat_app_engine, expire_on_commit=False) as app_ok:
                ok_res = ProviderGateway(clock=lambda: fixed_now).execute_sync(
                    ProviderRequest(
                        messages=_sample_messages("Recovered app session pool"),
                        model="openai/gpt-oss-20b",
                        scope="scribe",
                        timeout_seconds=1.0,
                        capacity_wait_seconds=0.0,
                        tenant_id=2,
                        user_id=201,
                        client_request_id="f3-session-pool-ok",
                        app_bind=app_ok,
                        system_bind=pg.sys_engine,
                    ),
                    transport_client=make_sync_test_double(
                        Mock(return_value=_make_completion('{"ok": "recovered"}'))
                    ),
                )
                assert ok_res.outcome == ProviderOutcome.SUCCEEDED
            assert sat_app_engine.pool.checkedout() == 0

            # 2. Real ScribeService path (app_bind=session) when pool saturates right after quota reserve commits
            scribe_holder_done = threading.Event()
            scribe_holder_conn: list[Any] = []
            scribe_once = {"done": False}

            def _grab_pool_on_quota_commit(conn) -> None:
                # Fires right after AIQuotaService.reserve_quota commits and returns connection to pool
                if not scribe_once["done"] and threading.current_thread() is threading.main_thread():
                    scribe_once["done"] = True

            # Use pool checkin listener to grab the sole connection right as reserve_quota checks it back in
            def _grab_on_checkin(dbapi_conn, conn_record) -> None:
                if not scribe_once["done"]:
                    scribe_once["done"] = True
                    def _hold_in_bg() -> None:
                        c = sat_app_engine.connect()
                        scribe_holder_conn.append(c)
                        time.sleep(0.35)
                        c.close()
                        scribe_holder_done.set()
                    threading.Thread(target=_hold_in_bg).start()
                    time.sleep(0.03)

            event.listen(sat_app_engine, "checkin", _grab_on_checkin)
            try:
                scribe = ScribeService()
                scribe.gateway = ProviderGateway(clock=lambda: fixed_now, default_timeout_seconds=0.1)
                scribe.system_bind = pg.sys_engine
                scribe.client = make_sync_test_double(
                    Mock(side_effect=AssertionError("Scribe saturated app pool must not dispatch!"))
                )
                with Session(sat_app_engine, expire_on_commit=False) as app_scribe:
                    app_scribe.execute(
                        text(
                            "SELECT set_config('rls.tenant_id', '1', false), "
                            "set_config('rls.user_id', '101', false)"
                        )
                    )
                    app_scribe.commit()
                    with pytest.raises(ProviderGatewayDeniedError) as scribe_pool_exc:
                        scribe.analyze_dictation(
                            "Scribe on saturated app pool",
                            tenant_id=1,
                            user_id=101,
                            idempotency_key="f3-scribe-sat-1",
                            session=app_scribe,
                        )
                    # Note: finalize_reservation runs after gateway returns; remove checkin listener and ensure gateway itself timed out < 0.25s
                    assert scribe_pool_exc.value.result.outcome == ProviderOutcome.NOT_DISPATCHED
                    assert scribe_pool_exc.value.result.dispatched is False
            finally:
                if event.contains(sat_app_engine, "checkin", _grab_on_checkin):
                    event.remove(sat_app_engine, "checkin", _grab_on_checkin)
                scribe_holder_done.wait(timeout=2.0)

            assert sat_app_engine.pool.checkedout() == 0
            # Subsequent real ScribeService call succeeds cleanly
            scribe_ok = ScribeService()
            scribe_ok.gateway = ProviderGateway(clock=lambda: fixed_now, default_timeout_seconds=1.0)
            scribe_ok.system_bind = pg.sys_engine
            scribe_ok.client = make_sync_test_double(
                Mock(return_value=_make_completion('{"procedures": []}'))
            )
            with Session(sat_app_engine, expire_on_commit=False) as app_scribe_ok:
                app_scribe_ok.execute(
                    text(
                        "SELECT set_config('rls.tenant_id', '1', false), "
                        "set_config('rls.user_id', '101', false)"
                    )
                )
                assert (
                    scribe_ok.analyze_dictation(
                        "Recovered Scribe dictation",
                        tenant_id=1,
                        user_id=101,
                        idempotency_key="f3-scribe-sat-ok",
                        session=app_scribe_ok,
                    )
                    == []
                )
            assert sat_app_engine.pool.checkedout() == 0

            # 3. Session with session.begin() (in_transaction=True, no checked-out connection yet)
            #    while sole connection is held: must be rejected BEFORE dispatch without blocking 2s!
            held2 = sat_app_engine.connect()
            try:
                with Session(sat_app_engine, expire_on_commit=False) as begun_sess:
                    begun_sess.begin()
                    t0_b = time.monotonic()
                    unbounded_res = ProviderGateway(clock=lambda: fixed_now).execute_sync(
                        ProviderRequest(
                            messages=_sample_messages("Unboundable active tx session"),
                            model="openai/gpt-oss-20b",
                            scope="scribe",
                            timeout_seconds=0.1,
                            capacity_wait_seconds=0.0,
                            tenant_id=2,
                            user_id=201,
                            client_request_id="f3-session-begun",
                            app_bind=begun_sess,
                            system_bind=pg.sys_engine,
                        ),
                        transport_client=make_sync_test_double(
                            Mock(side_effect=AssertionError("Must not dispatch"))
                        ),
                    )
                    elapsed_b = time.monotonic() - t0_b
                    assert elapsed_b < 0.20
                    assert unbounded_res.outcome == ProviderOutcome.NOT_DISPATCHED
                    assert unbounded_res.dispatched is False
            finally:
                held2.close()
        finally:
            sat_app_engine.dispose()


def test_pg_global_recovery_uses_system_only_metadata_without_unscoped_tenant_queries(
    pg_server_t018, monkeypatch
):
    """Global recovery must settle obligations across clinics from PII-free system rows only."""
    from sqlalchemy import event as sa_event

    with _temp_dual_role_pg_db(pg_server_t018, monkeypatch) as db:
        app_engine = db.app_engine
        sys_engine = db.sys_engine
        sql_log_sys: list[str] = []
        sql_log_app: list[str] = []

        def _record_sys(_conn, _cursor, statement, _parameters, _context, _executemany):
            sql_log_sys.append(statement)

        def _record_app(_conn, _cursor, statement, _parameters, _context, _executemany):
            sql_log_app.append(statement)

        sa_event.listen(sys_engine, "before_cursor_execute", _record_sys)
        sa_event.listen(app_engine, "before_cursor_execute", _record_app)
        try:
            account_ref = "acct_t018_sysmeta_only"
            limit_spec = LimitGroupSpec(
                rpm=10,
                rpd=10,
                tpm=10000,
                tpd=100000,
                max_concurrency=5,
                max_concurrency_per_clinic=3,
                max_concurrency_per_user=3,
                max_output_tokens=200,
                limit_group="shared_pool",
            )
            t0 = datetime(2026, 6, 15, 12, 0, 10, tzinfo=timezone.utc)
            messages = [{"role": "user", "content": "shared capacity prompt"}]

            lease1 = ProviderCapacityService.reserve_capacity(
                account_ref=account_ref,
                limit_spec=limit_spec,
                model_name="openai/gpt-oss-20b",
                messages=messages,
                now_utc=t0,
                tenant_id=1,
                user_id=101,
                client_request_id="req-t1-sysmeta-succ",
                app_bind=app_engine,
                system_bind=sys_engine,
            )
            lease2 = ProviderCapacityService.reserve_capacity(
                account_ref=account_ref,
                limit_spec=limit_spec,
                model_name="openai/gpt-oss-20b",
                messages=messages,
                now_utc=t0,
                tenant_id=2,
                user_id=201,
                client_request_id="req-t2-sysmeta-cancel",
                app_bind=app_engine,
                system_bind=sys_engine,
            )
            lease3 = ProviderCapacityService.reserve_capacity(
                account_ref=account_ref,
                limit_spec=limit_spec,
                model_name="openai/gpt-oss-20b",
                messages=messages,
                now_utc=t0,
                tenant_id=2,
                user_id=201,
                client_request_id="req-t2-sysmeta-uncertain",
                app_bind=app_engine,
                system_bind=sys_engine,
                timeout_budget_seconds=0.15,
            )
            lease1_day_id = lease1.day_window_id
            lease3_reserved_in = lease3.reserved_input_tokens
            lease3_reserved_out = lease3.reserved_output_tokens

            # Assert normal admission on sys_engine never queried assistant_request_runs unscoped.
            for stmt in sql_log_sys:
                low = stmt.lower()
                if "assistant_request_runs" in low and low.lstrip().startswith("select"):
                    assert "assistant_request_runs.tenant_id =" in low, (
                        f"unexpected unscoped sys run SQL: {stmt}"
                    )

            # Hold FOR UPDATE lock on day window so both reconciles hit timeout and defer settlement.
            lock_conn = sys_engine.connect()
            lock_tx = lock_conn.begin()
            try:
                lock_conn.execute(
                    text("SELECT id FROM assistant_provider_windows WHERE id = :id FOR UPDATE"),
                    {"id": lease1_day_id},
                ).fetchone()

                with pytest.raises(ProviderCapacityUnavailableError):
                    ProviderCapacityService.reconcile_capacity(
                        lease1,
                        dispatched=True,
                        succeeded=True,
                        uncertain=False,
                        status_code=200,
                        usage=SimpleNamespace(prompt_tokens=111, completion_tokens=222, total_tokens=333),
                        now_utc=t0,
                        app_bind=app_engine,
                        system_bind=sys_engine,
                        timeout_budget_seconds=0.06,
                    )

                with pytest.raises(ProviderCapacityUnavailableError):
                    ProviderCapacityService.reconcile_capacity(
                        lease2,
                        dispatched=False,
                        succeeded=False,
                        uncertain=False,
                        status_code=None,
                        usage=None,
                        now_utc=t0,
                        app_bind=app_engine,
                        system_bind=sys_engine,
                        timeout_budget_seconds=0.06,
                    )
            finally:
                lock_tx.rollback()
                lock_conn.close()

            # Drop Python lease references and allow lease3's bounded deadline to pass.
            del lease1, lease2, lease3
            time.sleep(0.20)

            sql_log_sys.clear()
            sql_log_app.clear()
            t_recover = t0 + timedelta(minutes=2)

            ProviderCapacityService.recover_pending_capacities(
                account_ref=account_ref,
                limit_group="shared_pool",
                tenant_id=1,
                user_id=101,
                now_utc=t_recover,
                app_bind=app_engine,
                system_bind=sys_engine,
                timeout_budget_seconds=2.0,
            )

            # Global recovery on BYPASSRLS sys_engine must NEVER read tenant assistant_request_runs.
            for stmt in sql_log_sys:
                assert "assistant_request_runs" not in stmt.lower(), (
                    f"sys_engine queried tenant table during recovery: {stmt}"
                )
            for stmt in sql_log_app:
                low = stmt.lower()
                if "assistant_request_runs" in low and low.lstrip().startswith("select"):
                    assert "assistant_request_runs.tenant_id =" in low, (
                        f"app_engine ran unscoped select on assistant_request_runs: {stmt}"
                    )

            with Session(sys_engine) as sys_sess:
                min_row = sys_sess.execute(
                    select(AssistantProviderWindow).where(
                        AssistantProviderWindow.provider_profile_id == account_ref,
                        AssistantProviderWindow.limit_group == "shared_pool",
                        AssistantProviderWindow.window_kind == "minute",
                    )
                ).scalar_one()
                day_row = sys_sess.execute(
                    select(AssistantProviderWindow).where(
                        AssistantProviderWindow.provider_profile_id == account_ref,
                        AssistantProviderWindow.limit_group == "shared_pool",
                        AssistantProviderWindow.window_kind == "day",
                    )
                ).scalar_one()
                remaining_oblg = sys_sess.execute(
                    select(func.count(AssistantProviderWindow.id)).where(
                        AssistantProviderWindow.provider_profile_id.like("oblg:%"),
                        AssistantProviderWindow.limit_group == min_row.id,
                    )
                ).scalar_one()

                assert remaining_oblg == 0
                assert min_row.estimated_requests == 0
                assert min_row.actual_requests == 2
                assert min_row.actual_input_tokens == 111 + lease3_reserved_in
                assert min_row.actual_output_tokens == 222 + lease3_reserved_out
                assert min_row.reserved_concurrency == 0
                assert day_row.estimated_requests == 0
                assert day_row.actual_requests == 2
                assert day_row.actual_input_tokens == 111 + lease3_reserved_in
                assert day_row.actual_output_tokens == 222 + lease3_reserved_out
                assert day_row.reserved_concurrency == 0

            # Caller (tenant 1) run receipt healed; tenant 2 runs remain untouched by tenant 1's call.
            with Session(app_engine) as app_sess:
                app_sess.execute(
                    text("SELECT set_config('rls.tenant_id', '1', true), set_config('rls.user_id', '101', true)")
                )
                t1_run = app_sess.execute(
                    select(AssistantRequestRun).where(
                        AssistantRequestRun.tenant_id == 1,
                        AssistantRequestRun.client_request_id == "req-t1-sysmeta-succ",
                    )
                ).scalar_one()
                assert (t1_run.execution_receipt_refs or {}).get("window_reconciled") is True

            with Session(app_engine) as app_sess:
                app_sess.execute(
                    text("SELECT set_config('rls.tenant_id', '2', true), set_config('rls.user_id', '201', true)")
                )
                t2_runs = app_sess.execute(
                    select(AssistantRequestRun)
                    .where(AssistantRequestRun.tenant_id == 2)
                    .order_by(AssistantRequestRun.client_request_id.asc())
                ).scalars().all()
                assert len(t2_runs) == 2
                assert all(
                    (r.execution_receipt_refs or {}).get("window_reconciled") is not True
                    for r in t2_runs
                )

            # Tenant 2 now heals its own app receipts idempotently without re-settling windows.
            sql_log_sys.clear()
            ProviderCapacityService.recover_pending_capacities(
                account_ref=account_ref,
                limit_group="shared_pool",
                tenant_id=2,
                user_id=201,
                now_utc=t_recover,
                app_bind=app_engine,
                system_bind=sys_engine,
                timeout_budget_seconds=2.0,
            )
            for stmt in sql_log_sys:
                assert "assistant_request_runs" not in stmt.lower()

            with Session(app_engine) as app_sess:
                app_sess.execute(
                    text("SELECT set_config('rls.tenant_id', '2', true), set_config('rls.user_id', '201', true)")
                )
                t2_runs = app_sess.execute(
                    select(AssistantRequestRun).where(AssistantRequestRun.tenant_id == 2)
                ).scalars().all()
                assert all(
                    (r.execution_receipt_refs or {}).get("window_reconciled") is True
                    for r in t2_runs
                )
            with Session(sys_engine) as sys_sess:
                day_after = sys_sess.execute(
                    select(AssistantProviderWindow).where(
                        AssistantProviderWindow.provider_profile_id == account_ref,
                        AssistantProviderWindow.limit_group == "shared_pool",
                        AssistantProviderWindow.window_kind == "day",
                    )
                ).scalar_one()
                assert day_after.actual_requests == 2
                assert day_after.actual_input_tokens == 111 + lease3_reserved_in
                assert day_after.actual_output_tokens == 222 + lease3_reserved_out
        finally:
            sa_event.remove(sys_engine, "before_cursor_execute", _record_sys)
            sa_event.remove(app_engine, "before_cursor_execute", _record_app)


def test_pg_bounded_checkout_publish_notification_race_cleans_up_and_reuses_pool(
    pg_server_t018, monkeypatch, tmp_path
):
    """Preempting checkout worker between conn publication and Event.set must not leak QueuePool."""
    import backend.services.provider_capacity_service as pcs
    from backend.tests.provider_profile_test_helper import (
        configure_synthetic_provider_env,
        make_sync_test_double,
    )

    with _temp_dual_role_pg_db(pg_server_t018, monkeypatch) as db:
        monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")
        configure_synthetic_provider_env(
            monkeypatch,
            tmp_path,
            account_ref="acct_t018_publish_race",
            limits={
                "requests_per_minute": 10,
                "requests_per_day": 50,
                "tokens_per_minute": 8000,
                "tokens_per_day": 40000,
                "max_concurrency": 2,
                "max_output_tokens": 256,
            },
        )
        race_app_engine = create_engine(
            db.app_url,
            pool_size=1,
            max_overflow=0,
            pool_timeout=2.0,
        )
        try:
            dispatch_calls = 0

            def _sync_completion(**_kwargs):
                nonlocal dispatch_calls
                dispatch_calls += 1
                return SimpleNamespace(
                    id=f"chatcmpl_race_{dispatch_calls}",
                    model="openai/gpt-oss-20b",
                    choices=[
                        SimpleNamespace(
                            message=SimpleNamespace(content='{"ok": true}'),
                            finish_reason="stop",
                        )
                    ],
                    usage=SimpleNamespace(
                        prompt_tokens=20,
                        completion_tokens=10,
                        total_tokens=30,
                    ),
                )

            transport = make_sync_test_double(_sync_completion)
            gateway = ProviderGateway()

            captured_conns: list[Any] = []
            orig_connect = race_app_engine.connect

            def _tracking_connect(*args, **kwargs):
                c = orig_connect(*args, **kwargs)
                captured_conns.append(c)
                return c

            monkeypatch.setattr(race_app_engine, "connect", _tracking_connect)

            worker_publishing = threading.Event()
            release_worker = threading.Event()
            delay_armed = [True]
            spawned_threads: list[threading.Thread] = []

            class _DelayedSignal(threading.Event):
                def set(self) -> None:
                    if delay_armed[0] and race_app_engine.pool.checkedout() == 1:
                        delay_armed[0] = False
                        worker_publishing.set()
                        release_worker.wait(timeout=3.0)
                    super().set()

            class _TrackedThread(threading.Thread):
                def __init__(self, *args, **kwargs):
                    super().__init__(*args, **kwargs)
                    spawned_threads.append(self)

            monkeypatch.setattr(
                pcs,
                "threading",
                SimpleNamespace(
                    Lock=threading.Lock,
                    Event=_DelayedSignal,
                    Thread=_TrackedThread,
                ),
            )

            with Session(race_app_engine) as app_sess:
                res = gateway.execute_sync(
                    ProviderRequest(
                        scope="scribe",
                        model="openai/gpt-oss-20b",
                        messages=[{"role": "user", "content": "race probe"}],
                        max_tokens=64,
                        tenant_id=1,
                        user_id=101,
                        client_request_id="req-t018-publish-race-1",
                        timeout_seconds=0.10,
                        app_bind=app_sess,
                        system_bind=db.sys_engine,
                    ),
                    transport_client=transport,
                )

            assert worker_publishing.is_set()
            assert res.outcome == ProviderOutcome.NOT_DISPATCHED
            assert res.dispatched is False
            assert dispatch_calls == 0

            release_worker.set()
            for th in spawned_threads:
                th.join(timeout=3.0)
                assert not th.is_alive()

            assert race_app_engine.pool.checkedout() == 0

            # Restore normal threading and confirm pool_size=1 handles the next request cleanly.
            monkeypatch.setattr(pcs, "threading", threading)
            with Session(race_app_engine) as follow_sess:
                follow_res = gateway.execute_sync(
                    ProviderRequest(
                        scope="scribe",
                        model="openai/gpt-oss-20b",
                        messages=[{"role": "user", "content": "post-race normal"}],
                        max_tokens=64,
                        tenant_id=1,
                        user_id=101,
                        client_request_id="req-t018-publish-race-2",
                        timeout_seconds=2.0,
                        app_bind=follow_sess,
                        system_bind=db.sys_engine,
                    ),
                    transport_client=transport,
                )
            assert follow_res.outcome == ProviderOutcome.SUCCEEDED, (
                f"follow_res failed: {follow_res.error_code} / {follow_res.error_message}"
            )
            assert follow_res.dispatched is True
            assert dispatch_calls == 1
            assert race_app_engine.pool.checkedout() == 0
        finally:
            release_worker.set()
            for c in locals().get("captured_conns", ()):
                try:
                    c.close()
                except Exception:
                    pass
            race_app_engine.dispose()


def test_pg_deferred_429_preserves_original_headers_and_cooldown_across_fresh_worker_sync_and_async(
    pg_server_t018, monkeypatch, tmp_path
):
    """Deferred 429 reconciliation must durably retain Retry-After/reset/remaining headers across fresh workers."""
    import asyncio
    from sqlalchemy.ext.asyncio import create_async_engine

    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")
    for k in ("GROQ_BASE_URL", "GROQ_CUSTOM_HEADERS"):
        monkeypatch.delenv(k, raising=False)

    with _temp_dual_role_pg_db(pg_server_t018, monkeypatch) as pg:
        limits = {
            "requests_per_minute": 30,
            "requests_per_day": 1000,
            "tokens_per_minute": 20000,
            "tokens_per_day": 200000,
            "max_concurrency": 1,
            "max_output_tokens": 100,
        }

        # Part A: Sync Groq SDK + MockTransport 429 with day_row lock deferral
        t0 = datetime(2026, 6, 15, 13, 0, 5, tzinfo=timezone.utc)
        acct_sync = "acct_t018_r3_hdr_sync"
        _write_profile(
            monkeypatch,
            tmp_path,
            {"account_ref": acct_sync, "limits": limits},
            now_utc=t0,
        )
        start_lock = threading.Event()
        locked = threading.Event()
        release_lock = threading.Event()
        sync_hits: list[int] = []

        def _hold_day_sync() -> None:
            assert start_lock.wait(timeout=3.0)
            with pg.sys_engine.begin() as conn:
                conn.execute(
                    select(AssistantProviderWindow)
                    .where(
                        AssistantProviderWindow.provider_profile_id == acct_sync,
                        AssistantProviderWindow.window_kind == "day",
                    )
                    .with_for_update()
                ).all()
                locked.set()
                release_lock.wait(timeout=10.0)

        def _sync_429_then_ok(req: httpx.Request) -> httpx.Response:
            sync_hits.append(1)
            if len(sync_hits) == 1:
                start_lock.set()
                assert locked.wait(timeout=3.0)
                return httpx.Response(
                    429,
                    json={
                        "error": {
                            "message": "Synthetic capacity limited",
                            "type": "rate_limit_error",
                            "code": "rate_limit_exceeded",
                        }
                    },
                    headers={
                        "retry-after": "10",
                        "x-ratelimit-limit-requests": "1000",
                        "x-ratelimit-remaining-requests": "950",
                        "x-ratelimit-reset-requests": "2m",
                        "x-ratelimit-limit-tokens": "20000",
                        "x-ratelimit-remaining-tokens": "0",
                        "x-ratelimit-reset-tokens": "10s",
                    },
                    request=req,
                )
            return httpx.Response(
                200,
                json={
                    "id": "chatcmpl-r3-sync-ok",
                    "object": "chat.completion",
                    "created": 0,
                    "model": "openai/gpt-oss-20b",
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "stop",
                            "message": {"role": "assistant", "content": '{"ok": true}'},
                        }
                    ],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 3, "total_tokens": 13},
                },
                request=req,
            )

        sdk_sync = Groq(
            api_key=os.environ["GROQ_API_KEY"],
            base_url="https://api.groq.com",
            http_client=httpx.Client(transport=httpx.MockTransport(_sync_429_then_ok), trust_env=False),
            max_retries=0,
        )
        th_sync = threading.Thread(target=_hold_day_sync)
        th_sync.start()
        try:
            with pg.sys_engine.connect() as c:
                c.execute(text("SELECT id FROM assistant_provider_windows LIMIT 1")).all()
            with pg.app_engine.connect() as c:
                c.execute(text("SELECT id FROM assistant_request_runs LIMIT 1")).all()
            res1 = ProviderGateway(clock=lambda: t0).execute_sync(
                ProviderRequest(
                    messages=_sample_messages("sync 429 defer"),
                    model="openai/gpt-oss-20b",
                    scope="chat",
                    timeout_seconds=2.0,
                    capacity_wait_seconds=0.0,
                    tenant_id=1,
                    user_id=101,
                    client_request_id="req-r3-hdr-sync-1",
                    app_bind=pg.app_engine,
                    system_bind=pg.sys_engine,
                ),
                transport_client=sdk_sync,
            )
            assert res1.dispatched is True
            assert res1.status_code == 429
            assert res1.capacity_reconcile_pending is True
            release_lock.set()
            th_sync.join(timeout=3.0)
            assert not th_sync.is_alive()
            del res1

            # Fresh recovery worker at t0+3s recovers exact original t0+10s reset & RPD/TPM floors
            rec_count = ProviderCapacityService.recover_pending_capacities(
                account_ref=acct_sync,
                limit_group="shared_pool",
                tenant_id=1,
                user_id=101,
                now_utc=t0 + timedelta(seconds=3),
                app_bind=pg.app_engine,
                system_bind=pg.sys_engine,
                timeout_budget_seconds=1.0,
            )
            assert rec_count >= 1

            with Session(pg.sys_engine) as s:
                min_w = s.scalar(
                    select(AssistantProviderWindow).where(
                        AssistantProviderWindow.provider_profile_id == acct_sync,
                        AssistantProviderWindow.window_kind == "minute",
                        AssistantProviderWindow.window_start_utc == t0.replace(second=0, microsecond=0),
                    )
                )
                day_w = s.scalar(
                    select(AssistantProviderWindow).where(
                        AssistantProviderWindow.provider_profile_id == acct_sync,
                        AssistantProviderWindow.window_kind == "day",
                    )
                )
                assert min_w is not None and day_w is not None
                assert min_w.reset_at_utc == t0 + timedelta(seconds=10)
                assert day_w.reset_at_utc is None
                assert day_w.actual_requests == 50
                assert min_w.actual_requests == 0
                assert min_w.actual_input_tokens == 20000
                assert min_w.actual_output_tokens == 0
                assert min_w.reserved_concurrency == 0

            # Request at t0+5s MUST be denied without dispatching to provider
            res_early = ProviderGateway(clock=lambda: t0 + timedelta(seconds=5)).execute_sync(
                ProviderRequest(
                    messages=_sample_messages("sync t+5 denied"),
                    model="openai/gpt-oss-20b",
                    scope="chat",
                    timeout_seconds=1.0,
                    capacity_wait_seconds=0.0,
                    tenant_id=1,
                    user_id=101,
                    client_request_id="req-r3-hdr-sync-early",
                    app_bind=pg.app_engine,
                    system_bind=pg.sys_engine,
                ),
                transport_client=sdk_sync,
            )
            assert res_early.outcome == ProviderOutcome.NOT_DISPATCHED
            assert res_early.dispatched is False
            assert len(sync_hits) == 1

            # Request in next minute (after TPM + Retry-After reset) succeeds with exact usage
            res_later = ProviderGateway(clock=lambda: t0 + timedelta(seconds=60)).execute_sync(
                ProviderRequest(
                    messages=_sample_messages("sync t+60 allowed"),
                    model="openai/gpt-oss-20b",
                    scope="chat",
                    timeout_seconds=1.0,
                    capacity_wait_seconds=0.0,
                    tenant_id=1,
                    user_id=101,
                    client_request_id="req-r3-hdr-sync-later",
                    app_bind=pg.app_engine,
                    system_bind=pg.sys_engine,
                ),
                transport_client=sdk_sync,
            )
            assert res_later.outcome == ProviderOutcome.SUCCEEDED
            assert res_later.dispatched is True
            assert len(sync_hits) == 2

            with Session(pg.sys_engine) as s:
                day_after = s.scalar(
                    select(AssistantProviderWindow).where(
                        AssistantProviderWindow.provider_profile_id == acct_sync,
                        AssistantProviderWindow.window_kind == "day",
                    )
                )
                min_later = s.scalar(
                    select(AssistantProviderWindow).where(
                        AssistantProviderWindow.provider_profile_id == acct_sync,
                        AssistantProviderWindow.window_kind == "minute",
                        AssistantProviderWindow.window_start_utc
                        == (t0 + timedelta(seconds=60)).replace(second=0, microsecond=0),
                    )
                )
                assert min_later is not None and day_after is not None
                assert min_later.actual_requests == 1
                assert min_later.actual_input_tokens == 10
                assert min_later.actual_output_tokens == 3
                assert day_after.actual_requests == 51
        finally:
            release_lock.set()
            sdk_sync.close()
            th_sync.join(timeout=3.0)

        # Part B: Async AsyncGroq + MockTransport 429 with day_row lock deferral
        acct_async = "acct_t018_r3_hdr_async"
        _write_profile(
            monkeypatch,
            tmp_path,
            {"account_ref": acct_async, "limits": limits},
            now_utc=t0,
        )

        async def _verify_async_deferred_429_headers() -> None:
            app_async = create_async_engine(pg.app_url.replace("postgresql://", "postgresql+asyncpg://", 1))
            sys_async = create_async_engine(pg.sys_url.replace("postgresql://", "postgresql+asyncpg://", 1))
            async_hits: list[int] = []
            lock_ready = asyncio.Event()
            release_lock = asyncio.Event()
            lock_task: Optional[asyncio.Task[None]] = None

            async def _hold_day_async() -> None:
                async with sys_async.begin() as conn:
                    await conn.execute(
                        select(AssistantProviderWindow)
                        .where(
                            AssistantProviderWindow.provider_profile_id == acct_async,
                            AssistantProviderWindow.window_kind == "day",
                        )
                        .with_for_update()
                    )
                    lock_ready.set()
                    try:
                        await asyncio.wait_for(release_lock.wait(), timeout=10.0)
                    except asyncio.TimeoutError:
                        pass

            async def _async_429_then_ok(req: httpx.Request) -> httpx.Response:
                nonlocal lock_task
                async_hits.append(1)
                if len(async_hits) == 1:
                    lock_task = asyncio.create_task(_hold_day_async())
                    await lock_ready.wait()
                    return httpx.Response(
                        429,
                        json={
                            "error": {
                                "message": "Synthetic capacity limited",
                                "type": "rate_limit_error",
                                "code": "rate_limit_exceeded",
                            }
                        },
                        headers={
                            "retry-after": "10",
                            "x-ratelimit-limit-requests": "1000",
                            "x-ratelimit-remaining-requests": "960",
                            "x-ratelimit-reset-requests": "2m",
                            "x-ratelimit-limit-tokens": "20000",
                            "x-ratelimit-remaining-tokens": "0",
                            "x-ratelimit-reset-tokens": "10s",
                        },
                        request=req,
                    )
                return httpx.Response(
                    200,
                    json={
                        "id": "chatcmpl-r3-async-ok",
                        "object": "chat.completion",
                        "created": 0,
                        "model": "openai/gpt-oss-20b",
                        "choices": [
                            {
                                "index": 0,
                                "finish_reason": "stop",
                                "message": {"role": "assistant", "content": '{"ok": true}'},
                            }
                        ],
                        "usage": {"prompt_tokens": 12, "completion_tokens": 5, "total_tokens": 17},
                    },
                    request=req,
                )

            sdk_async = AsyncGroq(
                api_key=os.environ["GROQ_API_KEY"],
                base_url="https://api.groq.com",
                http_client=httpx.AsyncClient(
                    transport=httpx.MockTransport(_async_429_then_ok), trust_env=False
                ),
                max_retries=0,
            )
            try:
                async with sys_async.connect() as c:
                    await c.execute(text("SELECT id FROM assistant_provider_windows LIMIT 1"))
                async with app_async.connect() as c:
                    await c.execute(text("SELECT id FROM assistant_request_runs LIMIT 1"))

                ares1 = await ProviderGateway(clock=lambda: t0).execute_async(
                    ProviderRequest(
                        messages=_sample_messages("async 429 defer"),
                        model="openai/gpt-oss-20b",
                        scope="chat",
                        timeout_seconds=2.0,
                        capacity_wait_seconds=0.0,
                        tenant_id=2,
                        user_id=201,
                        client_request_id="req-r3-hdr-async-1",
                        app_bind=app_async,
                        system_bind=sys_async,
                    ),
                    transport_client=sdk_async,
                )
                assert ares1.dispatched is True
                assert ares1.status_code == 429
                assert ares1.capacity_reconcile_pending is True
                assert lock_task is not None
                release_lock.set()
                await lock_task
                del ares1

                arec = await ProviderCapacityService.async_recover_pending_capacities(
                    account_ref=acct_async,
                    limit_group="shared_pool",
                    tenant_id=2,
                    user_id=201,
                    now_utc=t0 + timedelta(seconds=3),
                    app_bind=app_async,
                    system_bind=sys_async,
                    timeout_budget_seconds=1.0,
                )
                assert arec >= 1

                ares_early = await ProviderGateway(clock=lambda: t0 + timedelta(seconds=5)).execute_async(
                    ProviderRequest(
                        messages=_sample_messages("async t+5 denied"),
                        model="openai/gpt-oss-20b",
                        scope="chat",
                        timeout_seconds=1.0,
                        capacity_wait_seconds=0.0,
                        tenant_id=2,
                        user_id=201,
                        client_request_id="req-r3-hdr-async-early",
                        app_bind=app_async,
                        system_bind=sys_async,
                    ),
                    transport_client=sdk_async,
                )
                assert ares_early.outcome == ProviderOutcome.NOT_DISPATCHED
                assert ares_early.dispatched is False
                assert len(async_hits) == 1

                ares_later = await ProviderGateway(clock=lambda: t0 + timedelta(seconds=60)).execute_async(
                    ProviderRequest(
                        messages=_sample_messages("async t+60 allowed"),
                        model="openai/gpt-oss-20b",
                        scope="chat",
                        timeout_seconds=1.0,
                        capacity_wait_seconds=0.0,
                        tenant_id=2,
                        user_id=201,
                        client_request_id="req-r3-hdr-async-later",
                        app_bind=app_async,
                        system_bind=sys_async,
                    ),
                    transport_client=sdk_async,
                )
                assert ares_later.outcome == ProviderOutcome.SUCCEEDED
                assert ares_later.dispatched is True
                assert len(async_hits) == 2

                with Session(pg.sys_engine) as s:
                    a_min0 = s.scalar(
                        select(AssistantProviderWindow).where(
                            AssistantProviderWindow.provider_profile_id == acct_async,
                            AssistantProviderWindow.window_kind == "minute",
                            AssistantProviderWindow.window_start_utc == t0.replace(second=0, microsecond=0),
                        )
                    )
                    a_day = s.scalar(
                        select(AssistantProviderWindow).where(
                            AssistantProviderWindow.provider_profile_id == acct_async,
                            AssistantProviderWindow.window_kind == "day",
                        )
                    )
                    assert a_min0 is not None and a_day is not None
                    assert a_min0.reset_at_utc == t0 + timedelta(seconds=10)
                    assert a_min0.actual_input_tokens == 20000
                    assert a_min0.actual_requests == 0
                    assert a_day.actual_requests == 41
            finally:
                release_lock.set()
                if lock_task is not None and not lock_task.done():
                    await lock_task
                await sdk_async.close()
                await app_async.dispose()
                await sys_async.dispose()

        asyncio.run(_verify_async_deferred_429_headers())

        # Part C: Deferred 429 near minute boundary must enforce Retry-After even after clock rolls into next minute.
        t_edge = datetime(2026, 6, 15, 13, 2, 56, tzinfo=timezone.utc)
        edge_hits: list[int] = []
        edge_sdk = Groq(
            api_key=os.environ["GROQ_API_KEY"],
            base_url="https://api.groq.com",
            http_client=httpx.Client(
                transport=httpx.MockTransport(
                    lambda req: (
                        edge_hits.append(1),
                        httpx.Response(
                            429,
                            json={"error": {"message": "edge 429", "type": "rate_limit_error", "code": "rate_limit_exceeded"}},
                            headers={"retry-after": "10", "x-ratelimit-remaining-tokens": "0", "x-ratelimit-reset-tokens": "10s", "x-ratelimit-limit-tokens": "20000"},
                            request=req,
                        )
                        if len(edge_hits) == 1
                        else httpx.Response(
                            200,
                            json={
                                "id": "chatcmpl-edge-ok",
                                "object": "chat.completion",
                                "created": 0,
                                "model": "openai/gpt-oss-20b",
                                "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": '{"ok": true}'}}],
                                "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7},
                            },
                            request=req,
                        ),
                    )[1]
                ),
                trust_env=False,
            ),
            max_retries=0,
        )
        try:
            edge_res1 = ProviderGateway(clock=lambda: t_edge).execute_sync(
                ProviderRequest(
                    messages=_sample_messages("edge 429"),
                    model="openai/gpt-oss-20b",
                    scope="chat",
                    timeout_seconds=1.0,
                    capacity_wait_seconds=0.0,
                    tenant_id=1,
                    user_id=101,
                    client_request_id="req-r3-edge-1",
                    app_bind=pg.app_engine,
                    system_bind=pg.sys_engine,
                ),
                transport_client=edge_sdk,
            )
            assert edge_res1.status_code == 429
            # Next minute (+5s -> 13:03:01) still has 5s remaining before t_edge+10s (13:03:06).
            edge_blocked = ProviderGateway(clock=lambda: t_edge + timedelta(seconds=5)).execute_sync(
                ProviderRequest(
                    messages=_sample_messages("edge blocked"),
                    model="openai/gpt-oss-20b",
                    scope="chat",
                    timeout_seconds=1.0,
                    capacity_wait_seconds=0.0,
                    tenant_id=1,
                    user_id=101,
                    client_request_id="req-r3-edge-blocked",
                    app_bind=pg.app_engine,
                    system_bind=pg.sys_engine,
                ),
                transport_client=edge_sdk,
            )
            assert edge_blocked.outcome == ProviderOutcome.NOT_DISPATCHED
            assert edge_blocked.headers.get("retry-after") == "5"
            assert len(edge_hits) == 1
            # After cooldown (+11s -> 13:03:07), admitted cleanly.
            edge_ok = ProviderGateway(clock=lambda: t_edge + timedelta(seconds=11)).execute_sync(
                ProviderRequest(
                    messages=_sample_messages("edge ok"),
                    model="openai/gpt-oss-20b",
                    scope="chat",
                    timeout_seconds=1.0,
                    capacity_wait_seconds=0.0,
                    tenant_id=1,
                    user_id=101,
                    client_request_id="req-r3-edge-ok",
                    app_bind=pg.app_engine,
                    system_bind=pg.sys_engine,
                ),
                transport_client=edge_sdk,
            )
            assert edge_ok.outcome == ProviderOutcome.SUCCEEDED
            assert len(edge_hits) == 2
        finally:
            edge_sdk.close()


def test_pg_deferred_429_recovers_once_without_rollback_loop_across_public_calls(
    pg_server_t018, monkeypatch, tmp_path
):
    """Normal public Gateway calls commit due recovery once even when denied, breaking rollback loops."""
    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")
    for k in ("GROQ_BASE_URL", "GROQ_CUSTOM_HEADERS"):
        monkeypatch.delenv(k, raising=False)

    with _temp_dual_role_pg_db(pg_server_t018, monkeypatch) as pg:
        t0 = datetime(2026, 6, 15, 14, 0, 5, tzinfo=timezone.utc)
        acct = "acct_t018_r3_no_rollback_loop"
        limits = {
            "requests_per_minute": 30,
            "requests_per_day": 1000,
            "tokens_per_minute": 20000,
            "tokens_per_day": 200000,
            "max_concurrency": 2,
            "max_output_tokens": 100,
        }
        _write_profile(monkeypatch, tmp_path, {"account_ref": acct, "limits": limits}, now_utc=t0)

        spec = LimitGroupSpec(
            limit_group="shared_pool",
            rpm=30,
            rpd=1000,
            tpm=20000,
            tpd=200000,
            max_concurrency=2,
            max_concurrency_per_clinic=2,
            max_concurrency_per_user=2,
            max_output_tokens=100,
        )
        # Active sibling lease from tenant 2 must stay untouched across tenant 1's 429 recovery and denial.
        sibling_lease = ProviderCapacityService.reserve_capacity(
            account_ref=acct,
            limit_spec=spec,
            model_name="openai/gpt-oss-20b",
            messages=_sample_messages("active sibling"),
            now_utc=t0,
            tenant_id=2,
            user_id=201,
            client_request_id="req-r3-sibling",
            app_bind=pg.app_engine,
            system_bind=pg.sys_engine,
            timeout_budget_seconds=5.0,
        )

        start_lock = threading.Event()
        locked = threading.Event()
        hits: list[int] = []

        def _hold_day() -> None:
            assert start_lock.wait(timeout=3.0)
            with pg.sys_engine.begin() as conn:
                conn.execute(
                    select(AssistantProviderWindow)
                    .where(
                        AssistantProviderWindow.provider_profile_id == acct,
                        AssistantProviderWindow.window_kind == "day",
                    )
                    .with_for_update()
                ).all()
                locked.set()
                time.sleep(0.35)

        def _handler(req: httpx.Request) -> httpx.Response:
            hits.append(1)
            if len(hits) == 1:
                start_lock.set()
                assert locked.wait(timeout=3.0)
                return httpx.Response(
                    429,
                    json={
                        "error": {
                            "message": "Synthetic capacity limited",
                            "type": "rate_limit_error",
                            "code": "rate_limit_exceeded",
                        }
                    },
                    headers={"retry-after": "10"},
                    request=req,
                )
            return httpx.Response(
                200,
                json={
                    "id": f"chatcmpl-r3-loop-{len(hits)}",
                    "object": "chat.completion",
                    "created": 0,
                    "model": "openai/gpt-oss-20b",
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "stop",
                            "message": {"role": "assistant", "content": '{"ok": true}'},
                        }
                    ],
                    "usage": {"prompt_tokens": 9, "completion_tokens": 4, "total_tokens": 13},
                },
                request=req,
            )

        sdk = Groq(
            api_key=os.environ["GROQ_API_KEY"],
            base_url="https://api.groq.com",
            http_client=httpx.Client(transport=httpx.MockTransport(_handler), trust_env=False),
            max_retries=0,
        )
        th = threading.Thread(target=_hold_day)
        th.start()
        try:
            with pg.sys_engine.connect() as c:
                c.execute(text("SELECT 1"))

            first = ProviderGateway(clock=lambda: t0).execute_sync(
                ProviderRequest(
                    messages=_sample_messages("first 429"),
                    model="openai/gpt-oss-20b",
                    scope="chat",
                    timeout_seconds=0.12,
                    capacity_wait_seconds=0.0,
                    tenant_id=1,
                    user_id=101,
                    client_request_id="req-r3-loop-1",
                    app_bind=pg.app_engine,
                    system_bind=pg.sys_engine,
                ),
                transport_client=sdk,
            )
            assert first.status_code == 429
            assert first.capacity_reconcile_pending is True
            th.join(timeout=3.0)
            assert not th.is_alive()
            del first

            # Drive ONLY normal public Gateway call at t+5 (before Retry-After=10):
            # It must be denied by cooldown, YET recovery must remain committed (no rollback loop).
            denied_mid = ProviderGateway(clock=lambda: t0 + timedelta(seconds=5)).execute_sync(
                ProviderRequest(
                    messages=_sample_messages("denied at t+5"),
                    model="openai/gpt-oss-20b",
                    scope="chat",
                    timeout_seconds=0.5,
                    capacity_wait_seconds=0.0,
                    tenant_id=1,
                    user_id=101,
                    client_request_id="req-r3-loop-t5",
                    app_bind=pg.app_engine,
                    system_bind=pg.sys_engine,
                ),
                transport_client=sdk,
            )
            assert denied_mid.outcome == ProviderOutcome.NOT_DISPATCHED
            assert denied_mid.dispatched is False
            assert len(hits) == 1

            with Session(pg.sys_engine) as s:
                rem_oblg = s.scalar(
                    select(func.count(AssistantProviderWindow.id)).where(
                        AssistantProviderWindow.provider_profile_id.like("oblg:%"),
                        AssistantProviderWindow.limit_group == sibling_lease.minute_window_id,
                    )
                )
                rem_obhdr = s.scalar(
                    select(func.count(AssistantProviderWindow.id)).where(
                        AssistantProviderWindow.provider_profile_id.like("obhdr:%"),
                        AssistantProviderWindow.limit_group == sibling_lease.minute_window_id,
                    )
                )
                min_w = s.scalar(
                    select(AssistantProviderWindow).where(
                        AssistantProviderWindow.id == sibling_lease.minute_window_id
                    )
                )
                # Sibling lease stays version=1; Request 1's obligation + header metadata settled & deleted.
                assert rem_oblg == 1
                assert rem_obhdr == 0
                assert min_w is not None
                assert min_w.reset_at_utc == t0 + timedelta(seconds=10)
                assert min_w.reserved_concurrency == 1

            # Normal public calls at t+11 and t+12 (after t0+10) must BOTH succeed!
            for idx, sec in enumerate((11, 12), start=1):
                ok_res = ProviderGateway(clock=lambda s=sec: t0 + timedelta(seconds=s)).execute_sync(
                    ProviderRequest(
                        messages=_sample_messages(f"allowed at t+{sec}"),
                        model="openai/gpt-oss-20b",
                        scope="chat",
                        timeout_seconds=1.0,
                        capacity_wait_seconds=0.0,
                        tenant_id=1,
                        user_id=101,
                        client_request_id=f"req-r3-loop-ok-{idx}",
                        app_bind=pg.app_engine,
                        system_bind=pg.sys_engine,
                    ),
                    transport_client=sdk,
                )
                assert ok_res.outcome == ProviderOutcome.SUCCEEDED
                assert ok_res.dispatched is True
            assert len(hits) == 3

            # Sibling reconciles cleanly with exact totals and no double-counts
            assert (
                ProviderCapacityService.reconcile_capacity(
                    sibling_lease,
                    dispatched=True,
                    succeeded=True,
                    uncertain=False,
                    status_code=200,
                    usage=SimpleNamespace(prompt_tokens=7, completion_tokens=4, total_tokens=11),
                    now_utc=t0 + timedelta(seconds=13),
                    app_bind=pg.app_engine,
                    system_bind=pg.sys_engine,
                )
                is True
            )
            with Session(pg.sys_engine) as s:
                min_final = s.scalar(
                    select(AssistantProviderWindow).where(
                        AssistantProviderWindow.id == sibling_lease.minute_window_id
                    )
                )
                assert min_final is not None
                assert min_final.actual_requests == 3
                assert min_final.actual_input_tokens == 25
                assert min_final.actual_output_tokens == 12
                assert min_final.reserved_concurrency == 0
        finally:
            sdk.close()
            th.join(timeout=3.0)


def test_pg_locked_obligation_respects_single_absolute_deadline_sync_and_async(
    pg_server_t018, monkeypatch, tmp_path
):
    """Locked obligation during reconcile must not spawn an extra post-deadline mark budget."""
    import asyncio
    from sqlalchemy.ext.asyncio import create_async_engine

    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")
    for k in ("GROQ_BASE_URL", "GROQ_CUSTOM_HEADERS"):
        monkeypatch.delenv(k, raising=False)

    with _temp_dual_role_pg_db(pg_server_t018, monkeypatch) as pg:
        limits = {
            "requests_per_minute": 30,
            "requests_per_day": 1000,
            "tokens_per_minute": 20000,
            "tokens_per_day": 200000,
            "max_concurrency": 1,
            "max_output_tokens": 100,
        }
        t0 = datetime(2026, 6, 15, 15, 0, 5, tzinfo=timezone.utc)

        # Part A: Sync locked obligation row with timeout_seconds=0.1
        acct_sync = "acct_t018_r3_dl_sync"
        _write_profile(monkeypatch, tmp_path, {"account_ref": acct_sync, "limits": limits}, now_utc=t0)
        s_start = threading.Event()
        s_locked = threading.Event()

        def _lock_sync_oblg() -> None:
            assert s_start.wait(timeout=3.0)
            with pg.sys_engine.begin() as conn:
                conn.execute(
                    select(AssistantProviderWindow)
                    .where(AssistantProviderWindow.provider_profile_id.like("oblg:%"))
                    .with_for_update()
                ).all()
                s_locked.set()
                time.sleep(0.35)

        def _sync_fast_ok(req: httpx.Request) -> httpx.Response:
            s_start.set()
            assert s_locked.wait(timeout=3.0)
            return httpx.Response(
                200,
                json={
                    "id": "chatcmpl-r3-dl-sync",
                    "object": "chat.completion",
                    "created": 0,
                    "model": "openai/gpt-oss-20b",
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "stop",
                            "message": {"role": "assistant", "content": '{"ok": true}'},
                        }
                    ],
                    "usage": {"prompt_tokens": 8, "completion_tokens": 2, "total_tokens": 10},
                },
                request=req,
            )

        sdk_sync = Groq(
            api_key=os.environ["GROQ_API_KEY"],
            base_url="https://api.groq.com",
            http_client=httpx.Client(transport=httpx.MockTransport(_sync_fast_ok), trust_env=False),
            max_retries=0,
        )
        th_sync = threading.Thread(target=_lock_sync_oblg)
        th_sync.start()
        try:
            with pg.sys_engine.connect() as c:
                c.execute(text("SELECT id FROM assistant_provider_windows LIMIT 1")).all()
            with pg.app_engine.connect() as c:
                c.execute(text("SELECT id FROM assistant_request_runs LIMIT 1")).all()

            begin = time.monotonic()
            out_sync = ProviderGateway(clock=lambda: t0).execute_sync(
                ProviderRequest(
                    messages=_sample_messages("sync dl lock"),
                    model="openai/gpt-oss-20b",
                    scope="chat",
                    timeout_seconds=0.10,
                    capacity_wait_seconds=0.0,
                    tenant_id=1,
                    user_id=101,
                    client_request_id="req-r3-dl-sync-1",
                    app_bind=pg.app_engine,
                    system_bind=pg.sys_engine,
                ),
                transport_client=sdk_sync,
            )
            elapsed_sync = time.monotonic() - begin
            assert out_sync.outcome == ProviderOutcome.SUCCEEDED
            assert out_sync.capacity_reconcile_pending is True
            assert elapsed_sync <= 0.125, (
                f"Sync Gateway exceeded single 0.10s deadline: {elapsed_sync:.3f}s"
            )
            th_sync.join(timeout=3.0)
            assert not th_sync.is_alive()
            del out_sync

            # Next minute request cleans up obligation & gets admitted cleanly
            follow_sync = ProviderGateway(clock=lambda: t0 + timedelta(minutes=1)).execute_sync(
                ProviderRequest(
                    messages=_sample_messages("sync dl cleanup"),
                    model="openai/gpt-oss-20b",
                    scope="chat",
                    timeout_seconds=1.0,
                    capacity_wait_seconds=0.0,
                    tenant_id=1,
                    user_id=101,
                    client_request_id="req-r3-dl-sync-2",
                    app_bind=pg.app_engine,
                    system_bind=pg.sys_engine,
                ),
                transport_client=sdk_sync,
            )
            assert follow_sync.outcome == ProviderOutcome.SUCCEEDED
        finally:
            sdk_sync.close()
            th_sync.join(timeout=3.0)

        # Part B: Async locked obligation row with timeout_seconds=0.1
        acct_async = "acct_t018_r3_dl_async"
        _write_profile(monkeypatch, tmp_path, {"account_ref": acct_async, "limits": limits}, now_utc=t0)

        async def _verify_async_single_deadline() -> None:
            app_async = create_async_engine(pg.app_url.replace("postgresql://", "postgresql+asyncpg://", 1))
            sys_async = create_async_engine(pg.sys_url.replace("postgresql://", "postgresql+asyncpg://", 1))
            a_locked = asyncio.Event()
            lock_task: Optional[asyncio.Task[None]] = None
            calls: list[int] = []

            async def _lock_async_oblg() -> None:
                async with sys_async.begin() as conn:
                    await conn.execute(
                        select(AssistantProviderWindow)
                        .where(AssistantProviderWindow.provider_profile_id.like("oblg:%"))
                        .with_for_update()
                    )
                    a_locked.set()
                    await asyncio.sleep(0.35)

            async def _async_fast_ok(req: httpx.Request) -> httpx.Response:
                nonlocal lock_task
                calls.append(1)
                if len(calls) == 1:
                    lock_task = asyncio.create_task(_lock_async_oblg())
                    await a_locked.wait()
                return httpx.Response(
                    200,
                    json={
                        "id": f"chatcmpl-r3-dl-async-{len(calls)}",
                        "object": "chat.completion",
                        "created": 0,
                        "model": "openai/gpt-oss-20b",
                        "choices": [
                            {
                                "index": 0,
                                "finish_reason": "stop",
                                "message": {"role": "assistant", "content": '{"ok": true}'},
                            }
                        ],
                        "usage": {"prompt_tokens": 8, "completion_tokens": 2, "total_tokens": 10},
                    },
                    request=req,
                )

            sdk_async = AsyncGroq(
                api_key=os.environ["GROQ_API_KEY"],
                base_url="https://api.groq.com",
                http_client=httpx.AsyncClient(
                    transport=httpx.MockTransport(_async_fast_ok), trust_env=False
                ),
                max_retries=0,
            )
            try:
                async with sys_async.connect() as c:
                    await c.execute(text("SELECT id FROM assistant_provider_windows LIMIT 1"))
                async with app_async.connect() as c:
                    await c.execute(text("SELECT id FROM assistant_request_runs LIMIT 1"))

                begin_a = time.monotonic()
                out_async = await ProviderGateway(clock=lambda: t0).execute_async(
                    ProviderRequest(
                        messages=_sample_messages("async dl lock"),
                        model="openai/gpt-oss-20b",
                        scope="chat",
                        timeout_seconds=0.10,
                        capacity_wait_seconds=0.0,
                        tenant_id=2,
                        user_id=201,
                        client_request_id="req-r3-dl-async-1",
                        app_bind=app_async,
                        system_bind=sys_async,
                    ),
                    transport_client=sdk_async,
                )
                elapsed_a = time.monotonic() - begin_a
                assert out_async.outcome == ProviderOutcome.SUCCEEDED
                assert out_async.capacity_reconcile_pending is True
                assert elapsed_a <= 0.125, (
                    f"Async Gateway exceeded single 0.10s deadline: {elapsed_a:.3f}s"
                )
                assert lock_task is not None
                await lock_task
                del out_async

                follow_a = await ProviderGateway(clock=lambda: t0 + timedelta(minutes=1)).execute_async(
                    ProviderRequest(
                        messages=_sample_messages("async dl cleanup"),
                        model="openai/gpt-oss-20b",
                        scope="chat",
                        timeout_seconds=1.0,
                        capacity_wait_seconds=0.0,
                        tenant_id=2,
                        user_id=201,
                        client_request_id="req-r3-dl-async-2",
                        app_bind=app_async,
                        system_bind=sys_async,
                    ),
                    transport_client=sdk_async,
                )
                assert follow_a.outcome == ProviderOutcome.SUCCEEDED
            finally:
                await sdk_async.close()
                await app_async.dispose()
                await sys_async.dispose()

        asyncio.run(_verify_async_single_deadline())


def test_pg_cross_day_429_cooldown_enforced_across_midnight_ordinary_and_deferred_sync_and_async(
    pg_server_t018, monkeypatch, tmp_path
):
    """Prior-day cooldowns must stay enforced across 00:00 UTC rollover while keeping per-day RPD independent."""
    import asyncio
    from sqlalchemy.ext.asyncio import create_async_engine

    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")
    for k in ("GROQ_BASE_URL", "GROQ_CUSTOM_HEADERS"):
        monkeypatch.delenv(k, raising=False)

    with _temp_dual_role_pg_db(pg_server_t018, monkeypatch) as pg:
        limits = {
            "requests_per_minute": 30,
            "requests_per_day": 1000,
            "tokens_per_minute": 20000,
            "tokens_per_day": 200000,
            "max_concurrency": 2,
            "max_output_tokens": 100,
        }
        t0 = datetime(2026, 11, 17, 23, 59, 56, tzinfo=timezone.utc)
        t_early = t0 + timedelta(seconds=5)  # 2026-11-18T00:00:01Z
        t_reset = t0 + timedelta(seconds=10)  # 2026-11-18T00:00:06Z
        old_day_start = t0.replace(hour=0, minute=0, second=0, microsecond=0)
        new_day_start = t_early.replace(hour=0, minute=0, second=0, microsecond=0)

        # Part A: Ordinary sync 429 with day reset crossing midnight + sibling reservation/uncertain protection
        acct_sync = "acct_t018_r4_xday_sync"
        _write_profile(monkeypatch, tmp_path, {"account_ref": acct_sync, "limits": limits}, now_utc=t0)
        spec_sync = LimitGroupSpec(
            limit_group="shared_pool",
            rpm=30,
            rpd=1000,
            tpm=20000,
            tpd=200000,
            max_concurrency=2,
            max_concurrency_per_clinic=2,
            max_concurrency_per_user=2,
            max_output_tokens=100,
        )
        sibling_lease = ProviderCapacityService.reserve_capacity(
            account_ref=acct_sync,
            limit_spec=spec_sync,
            model_name="openai/gpt-oss-20b",
            messages=_sample_messages("xday sibling"),
            now_utc=t0,
            tenant_id=2,
            user_id=201,
            client_request_id="req-r4-xday-sibling",
            app_bind=pg.app_engine,
            system_bind=pg.sys_engine,
            timeout_budget_seconds=5.0,
        )

        sync_hits: list[int] = []

        def _sync_xday_handler(req: httpx.Request) -> httpx.Response:
            sync_hits.append(1)
            if len(sync_hits) == 1:
                return httpx.Response(
                    429,
                    json={"error": {"message": "RPD cooldown", "type": "rate_limit_error", "code": "rate_limit_exceeded"}},
                    headers={
                        "retry-after": "10",
                        "x-ratelimit-limit-requests": "1000",
                        "x-ratelimit-remaining-requests": "0",
                        "x-ratelimit-reset-requests": "10s",
                    },
                    request=req,
                )
            return httpx.Response(
                200,
                json={
                    "id": "chatcmpl-r4-xday-sync-ok",
                    "object": "chat.completion",
                    "created": 0,
                    "model": "openai/gpt-oss-20b",
                    "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": '{"ok": true}'}}],
                    "usage": {"prompt_tokens": 9, "completion_tokens": 3, "total_tokens": 12},
                },
                request=req,
            )

        sdk_sync = Groq(
            api_key=os.environ["GROQ_API_KEY"],
            base_url="https://api.groq.com",
            http_client=httpx.Client(transport=httpx.MockTransport(_sync_xday_handler), trust_env=False),
            max_retries=0,
        )
        try:
            with pg.sys_engine.connect() as c:
                c.execute(text("SELECT id FROM assistant_provider_windows LIMIT 1")).all()

            first = ProviderGateway(clock=lambda: t0).execute_sync(
                ProviderRequest(
                    messages=_sample_messages("xday 429"),
                    model="openai/gpt-oss-20b",
                    scope="chat",
                    timeout_seconds=1.0,
                    capacity_wait_seconds=0.0,
                    tenant_id=1,
                    user_id=101,
                    client_request_id="req-r4-xday-sync-1",
                    app_bind=pg.app_engine,
                    system_bind=pg.sys_engine,
                ),
                transport_client=sdk_sync,
            )
            assert first.status_code == 429
            assert first.capacity_reconciled is True
            assert len(sync_hits) == 1

            with Session(pg.sys_engine) as sys_s:
                old_d = sys_s.scalar(
                    select(AssistantProviderWindow).where(
                        AssistantProviderWindow.provider_profile_id == acct_sync,
                        AssistantProviderWindow.window_kind == "day",
                        AssistantProviderWindow.window_start_utc == old_day_start,
                    )
                )
                assert old_d is not None
                assert old_d.reset_at_utc == t_reset
                assert old_d.estimated_requests == 1
                assert old_d.actual_requests == 999

            # Early call across midnight at 00:00:01Z must stay blocked with 5s remaining.
            early = ProviderGateway(clock=lambda: t_early).execute_sync(
                ProviderRequest(
                    messages=_sample_messages("xday early blocked"),
                    model="openai/gpt-oss-20b",
                    scope="chat",
                    timeout_seconds=1.0,
                    capacity_wait_seconds=0.0,
                    tenant_id=1,
                    user_id=101,
                    client_request_id="req-r4-xday-sync-early",
                    app_bind=pg.app_engine,
                    system_bind=pg.sys_engine,
                ),
                transport_client=sdk_sync,
            )
            assert early.outcome == ProviderOutcome.NOT_DISPATCHED
            assert early.dispatched is False
            assert early.headers.get("retry-after") == "5"
            assert len(sync_hits) == 1

            # Settle sibling as uncertain at 00:00:02Z: preserves old day unknown estimate & does not restart reset.
            ProviderCapacityService.reconcile_capacity(
                sibling_lease,
                dispatched=True,
                succeeded=False,
                uncertain=True,
                status_code=None,
                usage=None,
                headers={},
                now_utc=t0 + timedelta(seconds=6),
                app_bind=pg.app_engine,
                system_bind=pg.sys_engine,
                timeout_budget_seconds=5.0,
            )
            with Session(pg.sys_engine) as sys_s:
                old_d_after = sys_s.scalar(
                    select(AssistantProviderWindow).where(
                        AssistantProviderWindow.provider_profile_id == acct_sync,
                        AssistantProviderWindow.window_kind == "day",
                        AssistantProviderWindow.window_start_utc == old_day_start,
                    )
                )
                new_d_before = sys_s.scalar(
                    select(AssistantProviderWindow).where(
                        AssistantProviderWindow.provider_profile_id == acct_sync,
                        AssistantProviderWindow.window_kind == "day",
                        AssistantProviderWindow.window_start_utc == new_day_start,
                    )
                )
                assert old_d_after is not None
                assert old_d_after.reset_at_utc == t_reset
                assert old_d_after.estimated_requests == 0
                assert old_d_after.actual_requests >= 1000
                assert new_d_before is None or (
                    new_d_before.actual_requests == 0
                    and new_d_before.estimated_requests == 0
                )

            # At original reset 00:00:06Z, new request is admitted and new day RPD stays independent.
            after_reset = ProviderGateway(clock=lambda: t_reset).execute_sync(
                ProviderRequest(
                    messages=_sample_messages("xday after reset"),
                    model="openai/gpt-oss-20b",
                    scope="chat",
                    timeout_seconds=1.0,
                    capacity_wait_seconds=0.0,
                    tenant_id=1,
                    user_id=101,
                    client_request_id="req-r4-xday-sync-ok",
                    app_bind=pg.app_engine,
                    system_bind=pg.sys_engine,
                ),
                transport_client=sdk_sync,
            )
            assert after_reset.outcome == ProviderOutcome.SUCCEEDED
            assert len(sync_hits) == 2

            with Session(pg.sys_engine) as sys_s:
                new_d_after = sys_s.scalar(
                    select(AssistantProviderWindow).where(
                        AssistantProviderWindow.provider_profile_id == acct_sync,
                        AssistantProviderWindow.window_kind == "day",
                        AssistantProviderWindow.window_start_utc == new_day_start,
                    )
                )
                assert new_d_after is not None
                assert new_d_after.actual_requests == 1
                assert new_d_after.actual_input_tokens == 9
                assert new_d_after.actual_output_tokens == 3
        finally:
            sdk_sync.close()

        # Part B: Async deferred 429 across midnight recovered via fresh public Gateway call on next UTC day
        acct_async = "acct_t018_r4_xday_async"
        _write_profile(
            monkeypatch,
            tmp_path,
            {"account_ref": acct_async, "limits": {**limits, "max_concurrency": 1}},
            now_utc=t0,
        )

        async def _verify_async_xday_deferred() -> None:
            app_async = create_async_engine(pg.app_url.replace("postgresql://", "postgresql+asyncpg://", 1))
            sys_async = create_async_engine(pg.sys_url.replace("postgresql://", "postgresql+asyncpg://", 1))
            async_hits: list[int] = []
            lock_ready = asyncio.Event()
            release_lock = asyncio.Event()
            lock_task: Optional[asyncio.Task[None]] = None

            async def _hold_old_day() -> None:
                async with sys_async.begin() as conn:
                    await conn.execute(
                        select(AssistantProviderWindow)
                        .where(
                            AssistantProviderWindow.provider_profile_id == acct_async,
                            AssistantProviderWindow.window_kind == "day",
                            AssistantProviderWindow.window_start_utc == old_day_start,
                        )
                        .with_for_update()
                    )
                    lock_ready.set()
                    try:
                        await asyncio.wait_for(release_lock.wait(), timeout=10.0)
                    except asyncio.TimeoutError:
                        pass

            async def _async_xday_handler(req: httpx.Request) -> httpx.Response:
                nonlocal lock_task
                async_hits.append(1)
                if len(async_hits) == 1:
                    lock_task = asyncio.create_task(_hold_old_day())
                    await lock_ready.wait()
                    return httpx.Response(
                        429,
                        json={"error": {"message": "Async RPD cooldown", "type": "rate_limit_error", "code": "rate_limit_exceeded"}},
                        headers={
                            "retry-after": "10",
                            "x-ratelimit-limit-requests": "1000",
                            "x-ratelimit-remaining-requests": "0",
                            "x-ratelimit-reset-requests": "10s",
                        },
                        request=req,
                    )
                return httpx.Response(
                    200,
                    json={
                        "id": "chatcmpl-r4-xday-async-ok",
                        "object": "chat.completion",
                        "created": 0,
                        "model": "openai/gpt-oss-20b",
                        "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": '{"ok": true}'}}],
                        "usage": {"prompt_tokens": 11, "completion_tokens": 4, "total_tokens": 15},
                    },
                    request=req,
                )

            sdk_async = AsyncGroq(
                api_key=os.environ["GROQ_API_KEY"],
                base_url="https://api.groq.com",
                http_client=httpx.AsyncClient(transport=httpx.MockTransport(_async_xday_handler), trust_env=False),
                max_retries=0,
            )
            try:
                async with sys_async.connect() as c:
                    await c.execute(text("SELECT id FROM assistant_provider_windows LIMIT 1"))
                async with app_async.connect() as c:
                    await c.execute(text("SELECT id FROM assistant_request_runs LIMIT 1"))

                ares1 = await ProviderGateway(clock=lambda: t0).execute_async(
                    ProviderRequest(
                        messages=_sample_messages("async xday 429 defer"),
                        model="openai/gpt-oss-20b",
                        scope="chat",
                        timeout_seconds=2.0,
                        capacity_wait_seconds=0.0,
                        tenant_id=2,
                        user_id=201,
                        client_request_id="req-r4-xday-async-1",
                        app_bind=app_async,
                        system_bind=sys_async,
                    ),
                    transport_client=sdk_async,
                )
                assert ares1.dispatched is True
                assert ares1.status_code == 429
                assert ares1.capacity_reconcile_pending is True
                assert lock_task is not None
                release_lock.set()
                await lock_task
                del ares1

                # Fresh public Gateway call on next UTC day (00:00:01Z) commits recovery once and rejects early.
                a_early = await ProviderGateway(clock=lambda: t_early).execute_async(
                    ProviderRequest(
                        messages=_sample_messages("async xday early blocked"),
                        model="openai/gpt-oss-20b",
                        scope="chat",
                        timeout_seconds=1.0,
                        capacity_wait_seconds=0.0,
                        tenant_id=2,
                        user_id=201,
                        client_request_id="req-r4-xday-async-early",
                        app_bind=app_async,
                        system_bind=sys_async,
                    ),
                    transport_client=sdk_async,
                )
                assert a_early.outcome == ProviderOutcome.NOT_DISPATCHED
                assert a_early.dispatched is False
                assert a_early.headers.get("retry-after") == "5"
                assert len(async_hits) == 1

                async with AsyncSession(sys_async) as s:
                    old_row_a = await s.scalar(
                        select(AssistantProviderWindow).where(
                            AssistantProviderWindow.provider_profile_id == acct_async,
                            AssistantProviderWindow.window_kind == "day",
                            AssistantProviderWindow.window_start_utc == old_day_start,
                        )
                    )
                    assert old_row_a is not None
                    assert old_row_a.reset_at_utc == t_reset
                    assert old_row_a.actual_requests == 1000
                    new_row_a = await s.scalar(
                        select(AssistantProviderWindow).where(
                            AssistantProviderWindow.provider_profile_id == acct_async,
                            AssistantProviderWindow.window_kind == "day",
                            AssistantProviderWindow.window_start_utc == new_day_start,
                        )
                    )
                    assert new_row_a is None or new_row_a.actual_requests == 0

                a_ok = await ProviderGateway(clock=lambda: t_reset).execute_async(
                    ProviderRequest(
                        messages=_sample_messages("async xday after reset"),
                        model="openai/gpt-oss-20b",
                        scope="chat",
                        timeout_seconds=1.0,
                        capacity_wait_seconds=0.0,
                        tenant_id=2,
                        user_id=201,
                        client_request_id="req-r4-xday-async-ok",
                        app_bind=app_async,
                        system_bind=sys_async,
                    ),
                    transport_client=sdk_async,
                )
                assert a_ok.outcome == ProviderOutcome.SUCCEEDED
                assert len(async_hits) == 2

                async with AsyncSession(sys_async) as s:
                    new_row_a2 = await s.scalar(
                        select(AssistantProviderWindow).where(
                            AssistantProviderWindow.provider_profile_id == acct_async,
                            AssistantProviderWindow.window_kind == "day",
                            AssistantProviderWindow.window_start_utc == new_day_start,
                        )
                    )
                    assert new_row_a2 is not None
                    assert new_row_a2.actual_requests == 1
                    assert new_row_a2.actual_input_tokens == 11
                    assert new_row_a2.actual_output_tokens == 4
            finally:
                release_lock.set()
                if lock_task is not None and not lock_task.done():
                    await lock_task
                await sdk_async.close()
                await app_async.dispose()
                await sys_async.dispose()

        asyncio.run(_verify_async_xday_deferred())
