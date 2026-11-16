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
from unittest.mock import AsyncMock, Mock
import uuid

from groq import RateLimitError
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
)
from backend.models.ai_accounting import AIReservation, ReservationStatus
from backend.models.assistant import AssistantProviderWindow, AssistantRequestRun
from backend.scripts import preflight_migrations
from backend.services.ai_quota_service import AIQuotaService
from backend.services.ai_service import AIService
from backend.services.provider_capacity_service import (
    PROVIDER_CAPACITY_ERROR_CODE,
    LimitGroupSpec,
    ProviderCapacityService,
    ProviderCapacityUnavailableError,
    estimate_request_tokens,
)
from backend.services.scribe_service import ScribeService
from backend.tests.provider_profile_test_helper import (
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
) -> dict:
    now = datetime.now(timezone.utc)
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
    )

    transport, create_fn = (
        make_async_test_double(
            AsyncMock(return_value=_make_completion('{"ok": true}', prompt_tokens=15, completion_tokens=5, total_tokens=20))
        ),
        None,
    )
    gw = ProviderGateway()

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
    )

    clock_state = {"now": datetime.now(timezone.utc).replace(second=10, microsecond=0)}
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
                        "x-ratelimit-limit-requests": "2",
                        "x-ratelimit-remaining-requests": "1",
                        "x-ratelimit-reset-requests": "45s",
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
        )
        e2e_now = datetime(2026, 11, 16, 11, 10, 5, tzinfo=timezone.utc)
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
    gw_clock = {"now": datetime.now(timezone.utc).replace(second=0, microsecond=0) + timedelta(seconds=1)}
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
