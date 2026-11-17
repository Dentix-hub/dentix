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
        t_adv.start()
        assert adv_acquired.wait(timeout=2.0)

        async def _verify_async_adv_timeout() -> None:
            app_async = create_async_engine(
                pg.app_url.replace("postgresql://", "postgresql+asyncpg://", 1)
            )
            sys_async = create_async_engine(
                pg.sys_url.replace("postgresql://", "postgresql+asyncpg://", 1)
            )
            try:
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
