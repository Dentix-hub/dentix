"""T017 tests: ProviderGateway fail-closed verification, typed outcomes, zero bypass, and quota separation.

Uses transport doubles only (0 live network calls).
"""

from __future__ import annotations

import ast
import asyncio
from collections import defaultdict
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from groq import (
    APIConnectionError,
    APIResponseValidationError,
    APIStatusError,
    APITimeoutError,
    AuthenticationError,
    BadRequestError,
    InternalServerError,
    RateLimitError,
)
from sqlalchemy import func
from sqlalchemy.orm import Session

from backend import models
from backend.ai.agent.core import AIAgent, knowledge_store, rate_limiter
from backend.ai.agent.state_manager import state_manager
from backend.ai.provider_gateway import (
    DEFAULT_GROQ_ENDPOINT,
    MAX_TIMEOUT_SECONDS,
    ProviderDispatchError,
    ProviderGateway,
    ProviderGatewayDeniedError,
    ProviderOutcome,
    ProviderRequest,
    ProviderUsage,
)
from backend.models.ai_accounting import AIReservation, ReservationStatus
from backend.services.ai_quota_service import AIQuotaService
from backend.services.ai_service import AIService
from backend.services.scribe_service import ScribeService
from backend.tests.provider_profile_test_helper import configure_synthetic_provider_env


def _make_httpx_request() -> httpx.Request:
    return httpx.Request("POST", DEFAULT_GROQ_ENDPOINT)


def _make_httpx_response(status_code: int, body: dict | None = None, headers: dict | None = None) -> httpx.Response:
    return httpx.Response(
        status_code=status_code,
        request=_make_httpx_request(),
        json=body if body is not None else {"error": {"message": f"http {status_code}"}},
        headers=headers or {},
    )


def _make_completion(content: str, *, prompt_tokens: int = 12, completion_tokens: int = 8, total_tokens: int = 20):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
        usage=SimpleNamespace(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
        ),
    )


def _make_async_transport(side_effect_or_return):
    create_fn = (
        AsyncMock(side_effect=side_effect_or_return)
        if isinstance(side_effect_or_return, BaseException) or callable(side_effect_or_return)
        else AsyncMock(return_value=side_effect_or_return)
    )
    return SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create_fn))
    ), create_fn


def _make_sync_transport(side_effect_or_return):
    create_fn = (
        Mock(side_effect=side_effect_or_return)
        if isinstance(side_effect_or_return, BaseException) or callable(side_effect_or_return)
        else Mock(return_value=side_effect_or_return)
    )
    return SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create_fn))
    ), create_fn


def _sample_messages(text: str = "Synthetic general clinic question.") -> list[dict]:
    return [
        {"role": "system", "content": "You are a helpful dental clinic assistant."},
        {"role": "user", "content": text},
    ]


@pytest.mark.asyncio
async def test_gateway_pre_dispatch_denials_never_reach_transport(monkeypatch, tmp_path):
    """Every missing/tampered/invalid/expired/unscoped/unallowlisted condition fails closed with 0 calls."""
    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")
    transport, create_fn = _make_async_transport(_make_completion('{"ok": true}'))
    gateway = ProviderGateway()

    # 1. Missing API key
    configure_synthetic_provider_env(monkeypatch, tmp_path)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    res = await gateway.execute_async(
        ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-20b", scope="chat"),
        transport_client=transport,
    )
    assert res.outcome == ProviderOutcome.NOT_DISPATCHED
    assert res.dispatched is False
    assert res.error_code == "missing_api_key"
    assert create_fn.await_count == 0

    # 2. Multiple keys / key cycling forbidden
    configure_synthetic_provider_env(monkeypatch, tmp_path, env_override_key="gsk_one,gsk_two")
    res = await gateway.execute_async(
        ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-20b", scope="chat"),
        transport_client=transport,
    )
    assert res.outcome == ProviderOutcome.NOT_DISPATCHED
    assert res.error_code == "multi_key_forbidden"

    # 3. Missing profile path & missing hash
    configure_synthetic_provider_env(monkeypatch, tmp_path)
    monkeypatch.delenv("AI_PROVIDER_PROFILE_PATH", raising=False)
    res = await gateway.execute_async(
        ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-20b", scope="chat"),
        transport_client=transport,
    )
    assert res.outcome == ProviderOutcome.NOT_DISPATCHED
    assert res.error_code == "missing_provider_profile"

    configure_synthetic_provider_env(monkeypatch, tmp_path)
    monkeypatch.delenv("AI_PROVIDER_PROFILE_SHA256", raising=False)
    res = await gateway.execute_async(
        ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-20b", scope="chat"),
        transport_client=transport,
    )
    assert res.outcome == ProviderOutcome.NOT_DISPATCHED
    assert res.error_code == "missing_or_invalid_profile_sha256"

    # 4. Tampered profile SHA-256
    configure_synthetic_provider_env(
        monkeypatch, tmp_path, tamper_expected_sha256="0" * 64
    )
    res = await gateway.execute_async(
        ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-20b", scope="chat"),
        transport_client=transport,
    )
    assert res.outcome == ProviderOutcome.NOT_DISPATCHED
    assert res.error_code == "profile_sha256_mismatch"

    # 5. Non-free tier forbidden
    configure_synthetic_provider_env(monkeypatch, tmp_path, tier="developer_paid")
    res = await gateway.execute_async(
        ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-20b", scope="chat"),
        transport_client=transport,
    )
    assert res.outcome == ProviderOutcome.NOT_DISPATCHED
    assert res.error_code == "profile_non_free_tier_forbidden"

    # 6. Privacy/ZDR unverified
    configure_synthetic_provider_env(monkeypatch, tmp_path, inference_apis_zdr=False)
    res = await gateway.execute_async(
        ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-20b", scope="chat"),
        transport_client=transport,
    )
    assert res.outcome == ProviderOutcome.NOT_DISPATCHED
    assert res.error_code == "profile_zdr_not_verified"

    # 7. Unapproved model not in allowlist
    configure_synthetic_provider_env(monkeypatch, tmp_path, allowlist=("openai/gpt-oss-20b",))
    res = await gateway.execute_async(
        ProviderRequest(messages=_sample_messages(), model="llama-3.3-70b-versatile", scope="chat"),
        transport_client=transport,
    )
    assert res.outcome == ProviderOutcome.NOT_DISPATCHED
    assert res.error_code == "model_not_allowlisted"

    # 8. Endpoint mismatch
    configure_synthetic_provider_env(
        monkeypatch, tmp_path, allowed_endpoint="https://api.groq.com/openai/v1/other"
    )
    res = await gateway.execute_async(
        ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-20b", scope="chat"),
        transport_client=transport,
    )
    assert res.outcome == ProviderOutcome.NOT_DISPATCHED
    assert res.error_code == "profile_endpoint_mismatch"

    # 9. Expired profile
    past = datetime.now(timezone.utc) - timedelta(hours=2)
    configure_synthetic_provider_env(
        monkeypatch,
        tmp_path,
        verified_at_utc=past - timedelta(hours=1),
        valid_until_utc=past,
    )
    res = await gateway.execute_async(
        ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-20b", scope="chat"),
        transport_client=transport,
    )
    assert res.outcome == ProviderOutcome.NOT_DISPATCHED
    assert res.error_code == "profile_expired"

    # 10. Key mismatch / key rotation
    configure_synthetic_provider_env(
        monkeypatch,
        tmp_path,
        api_key="gsk_original_verified_secret",
        env_override_key="gsk_rotated_different_secret",
    )
    res = await gateway.execute_async(
        ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-20b", scope="chat"),
        transport_client=transport,
    )
    assert res.outcome == ProviderOutcome.NOT_DISPATCHED
    assert res.error_code == "key_fingerprint_mismatch"
    assert "gsk_rotated_different_secret" not in (res.error_message or "")

    # 11. Synthetic profile rejected in production
    configure_synthetic_provider_env(monkeypatch, tmp_path)
    monkeypatch.setenv("ENVIRONMENT", "production")
    res = await gateway.execute_async(
        ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-20b", scope="chat"),
        transport_client=transport,
    )
    assert res.outcome == ProviderOutcome.NOT_DISPATCHED
    assert res.error_code == "synthetic_profile_in_production"
    monkeypatch.setenv("ENVIRONMENT", "development")

    # 12. Paid fallback, retries > 0, timeout > 30s all rejected pre-dispatch
    configure_synthetic_provider_env(monkeypatch, tmp_path)
    for bad_req in (
        ProviderRequest(
            messages=_sample_messages(),
            model="openai/gpt-oss-20b",
            scope="chat",
            allow_paid_fallback=True,
        ),
        ProviderRequest(
            messages=_sample_messages(),
            model="openai/gpt-oss-20b",
            scope="chat",
            fallback_models=["gpt-4o"],
        ),
        ProviderRequest(
            messages=_sample_messages(),
            model="openai/gpt-oss-20b",
            scope="chat",
            max_retries=1,
        ),
        ProviderRequest(
            messages=_sample_messages(),
            model="openai/gpt-oss-20b",
            scope="chat",
            timeout_seconds=MAX_TIMEOUT_SECONDS + 1.0,
        ),
    ):
        res = await gateway.execute_async(bad_req, transport_client=transport)
        assert res.outcome == ProviderOutcome.NOT_DISPATCHED
        assert res.dispatched is False

    assert create_fn.await_count == 0


@pytest.mark.asyncio
async def test_t002_t004_cert_is_strictly_scoped_and_never_expands_to_runtime(monkeypatch, tmp_path):
    """A T002 synthetic_t004_eval profile MUST be denied for chat, direct_analysis, and scribe."""
    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")
    fixed_now = datetime(2026, 11, 15, 12, 0, 0, tzinfo=timezone.utc)
    configure_synthetic_provider_env(
        monkeypatch,
        tmp_path,
        status="VERIFIED_FOR_SYNTHETIC_T004_ONLY",
        scope="synthetic_t004_eval",
        allowed_scopes=(),
        verified_at_utc=fixed_now - timedelta(hours=1),
        valid_until_utc=fixed_now + timedelta(hours=2),
    )
    gateway = ProviderGateway(clock=lambda: fixed_now)
    transport, create_fn = _make_async_transport(_make_completion('{"status": "ok"}'))

    for runtime_scope in ("chat", "direct_analysis", "scribe", "clinical"):
        denied = await gateway.execute_async(
            ProviderRequest(
                messages=_sample_messages(),
                model="openai/gpt-oss-20b",
                scope=runtime_scope,
            ),
            transport_client=transport,
        )
        assert denied.outcome == ProviderOutcome.NOT_DISPATCHED
        assert denied.dispatched is False
        assert denied.error_code == "profile_scope_denied"
    assert create_fn.await_count == 0

    # Only synthetic_t004_eval matches the T002 scope
    allowed = await gateway.execute_async(
        ProviderRequest(
            messages=_sample_messages(),
            model="openai/gpt-oss-20b",
            scope="synthetic_t004_eval",
        ),
        transport_client=transport,
    )
    assert allowed.outcome == ProviderOutcome.SUCCEEDED
    assert allowed.dispatched is True
    assert create_fn.await_count == 1


@pytest.mark.asyncio
async def test_typed_error_classification_without_string_inference(monkeypatch, tmp_path):
    """Gateway classifies errors strictly from exception classes & status codes, never error text."""
    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")
    configure_synthetic_provider_env(monkeypatch, tmp_path)
    gateway = ProviderGateway()
    req_obj = _make_httpx_request()

    # 1. Runtime exception claiming "200 OK" and "disabled by privacy policy" is STILL MAYBE_DISPATCHED
    transport_spoof, _ = _make_async_transport(
        RuntimeError("200 OK | disabled by privacy policy | gsk_secret_token_leaked")
    )
    spoof_res = await gateway.execute_async(
        ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-20b", scope="chat"),
        transport_client=transport_spoof,
    )
    assert spoof_res.outcome == ProviderOutcome.MAYBE_DISPATCHED
    assert spoof_res.dispatched is True
    assert spoof_res.error_code == "provider_transport_unknown"
    assert "gsk_secret_token_leaked" not in (spoof_res.error_message or "")

    # 2. APITimeoutError & real asyncio timeout -> MAYBE_DISPATCHED
    transport_timeout, _ = _make_async_transport(APITimeoutError(request=req_obj))
    to_res = await gateway.execute_async(
        ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-20b", scope="chat"),
        transport_client=transport_timeout,
    )
    assert to_res.outcome == ProviderOutcome.MAYBE_DISPATCHED
    assert to_res.error_code == "provider_timeout"
    assert to_res.retryable is True

    async def _slow_create(**kwargs):
        await asyncio.sleep(0.5)
        return _make_completion('{"ok": true}')

    transport_hang = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=_slow_create))
    )
    hang_res = await gateway.execute_async(
        ProviderRequest(
            messages=_sample_messages(),
            model="openai/gpt-oss-20b",
            scope="chat",
            timeout_seconds=0.1,
        ),
        transport_client=transport_hang,
    )
    assert hang_res.outcome == ProviderOutcome.MAYBE_DISPATCHED
    assert hang_res.error_code == "provider_timeout"

    # 3. APIConnectionError -> MAYBE_DISPATCHED
    transport_conn, _ = _make_async_transport(APIConnectionError(request=req_obj))
    conn_res = await gateway.execute_async(
        ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-20b", scope="chat"),
        transport_client=transport_conn,
    )
    assert conn_res.outcome == ProviderOutcome.MAYBE_DISPATCHED
    assert conn_res.error_code == "provider_connection_error"

    # 4. Structured HTTP errors -> CONFIRMED_FAILURE with exact status & error_code
    status_cases = [
        (BadRequestError("bad req", response=_make_httpx_response(400), body=None), 400, "provider_http_error", False),
        (AuthenticationError("bad auth", response=_make_httpx_response(401), body=None), 401, "provider_auth_error", False),
        (
            RateLimitError(
                "rate limit",
                response=_make_httpx_response(429, headers={"retry-after": "3", "x-request-id": "req-429"}),
                body=None,
            ),
            429,
            "rate_limited",
            True,
        ),
        (InternalServerError("server err", response=_make_httpx_response(500), body=None), 500, "provider_server_error", True),
        (
            APIStatusError("unavailable", response=_make_httpx_response(503), body=None),
            503,
            "provider_server_error",
            True,
        ),
    ]
    for exc_obj, expected_status, expected_code, expected_retryable in status_cases:
        t_err, _ = _make_async_transport(exc_obj)
        err_res = await gateway.execute_async(
            ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-20b", scope="chat"),
            transport_client=t_err,
        )
        assert err_res.outcome == ProviderOutcome.CONFIRMED_FAILURE
        assert err_res.dispatched is True
        assert err_res.status_code == expected_status
        assert err_res.error_code == expected_code
        assert err_res.retryable is expected_retryable

    # 5. APIResponseValidationError -> CONFIRMED_FAILURE
    t_val_err, _ = _make_async_transport(
        APIResponseValidationError(response=_make_httpx_response(200), body=None)
    )
    val_res = await gateway.execute_async(
        ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-20b", scope="chat"),
        transport_client=t_val_err,
    )
    assert val_res.outcome == ProviderOutcome.CONFIRMED_FAILURE
    assert val_res.error_code == "provider_response_validation_error"

    # 6. Empty / non-JSON / non-object output -> CONFIRMED_FAILURE
    for bad_content, exp_code in [
        ("", "empty_content"),
        ("not-json-at-all", "invalid_json_output"),
        ("[1, 2, 3]", "non_object_json_output"),
    ]:
        t_bad, _ = _make_async_transport(_make_completion(bad_content))
        bad_res = await gateway.execute_async(
            ProviderRequest(
                messages=_sample_messages(),
                model="openai/gpt-oss-20b",
                scope="chat",
                expect_json=True,
            ),
            transport_client=t_bad,
        )
        assert bad_res.outcome == ProviderOutcome.CONFIRMED_FAILURE
        assert bad_res.error_code == exp_code

    # 7. Valid response -> SUCCEEDED with parsed_json and usage
    t_ok, _ = _make_async_transport(
        _make_completion('{"tool": "response", "message": "ok"}', prompt_tokens=40, completion_tokens=15, total_tokens=55)
    )
    ok_res = await gateway.execute_async(
        ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-20b", scope="chat"),
        transport_client=t_ok,
    )
    assert ok_res.outcome == ProviderOutcome.SUCCEEDED
    assert ok_res.dispatched is True
    assert ok_res.parsed_json == {"tool": "response", "message": "ok"}
    assert ok_res.usage == ProviderUsage(prompt_tokens=40, completion_tokens=15, total_tokens=55)
    assert ok_res.account_ref == "org_synthetic_test"


@pytest.mark.asyncio
async def test_gateway_sdk_wiring_enforces_zero_retries_and_timeout_cap(monkeypatch, tmp_path):
    """SDK clients built by ProviderGateway must set max_retries=0, timeout<=30s, http2=False, and close cleanly."""
    import backend.ai.provider_gateway as pg_mod

    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")
    configure_synthetic_provider_env(monkeypatch, tmp_path)

    captured_async_init: list[dict] = []
    captured_sync_init: list[dict] = []

    class _FakeAsyncGroq:
        def __init__(self, **kwargs):
            captured_async_init.append(kwargs)
            self.chat = SimpleNamespace(
                completions=SimpleNamespace(
                    create=AsyncMock(return_value=_make_completion('{"ok": true}'))
                )
            )

    class _FakeSyncGroq:
        def __init__(self, **kwargs):
            captured_sync_init.append(kwargs)
            self.chat = SimpleNamespace(
                completions=SimpleNamespace(
                    create=Mock(return_value=_make_completion('{"procedures": []}'))
                )
            )

    monkeypatch.setattr(pg_mod, "AsyncGroq", _FakeAsyncGroq)
    monkeypatch.setattr(pg_mod, "Groq", _FakeSyncGroq)

    gw = ProviderGateway()
    async_res = await gw.execute_async(
        ProviderRequest(
            messages=_sample_messages(),
            model="openai/gpt-oss-20b",
            scope="chat",
            timeout_seconds=18.0,
        )
    )
    assert async_res.outcome == ProviderOutcome.SUCCEEDED
    assert len(captured_async_init) == 1
    assert captured_async_init[0]["max_retries"] == 0
    assert captured_async_init[0]["timeout"] == 18.0
    assert captured_async_init[0]["http_client"].is_closed is True

    sync_res = gw.execute_sync(
        ProviderRequest(
            messages=_sample_messages(),
            model="openai/gpt-oss-120b",
            scope="scribe",
            timeout_seconds=12.0,
        )
    )
    assert sync_res.outcome == ProviderOutcome.SUCCEEDED
    assert len(captured_sync_init) == 1
    assert captured_sync_init[0]["max_retries"] == 0
    assert captured_sync_init[0]["timeout"] == 12.0
    assert captured_sync_init[0]["http_client"].is_closed is True


def test_no_direct_groq_sdk_import_or_bypass_outside_provider_gateway():
    """Static codebase guard: only backend/ai/provider_gateway.py may import groq SDK."""
    backend_root = Path(__file__).resolve().parents[1]
    offenders: list[str] = []
    for py_file in backend_root.rglob("*.py"):
        rel = py_file.relative_to(backend_root).as_posix()
        if rel.startswith("tests/") or rel == "ai/provider_gateway.py":
            continue
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "groq" or alias.name.startswith("groq."):
                        offenders.append(f"{rel}:import {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module == "groq" or node.module.startswith("groq."):
                    offenders.append(f"{rel}:from {node.module} import ...")
    assert offenders == [], f"Direct Groq SDK bypass imports found: {offenders}"


@pytest.fixture
def t017_sample(db_session):
    plan = models.SubscriptionPlan(
        name="t017_professional",
        display_name_ar="Synthetic Professional T017",
        price=Decimal("400.00"),
        duration_days=30,
        max_users=5,
        features='{"clinical":true,"billing":true,"ai_insights":true,"ai_chat":true,"ai_scribe":true}',
        is_ai_enabled=True,
        ai_daily_limit=10,
        is_active=True,
    )
    db_session.add(plan)
    db_session.flush()
    tenant = models.Tenant(
        name="Synthetic T017 Clinic",
        plan="t017_professional",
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
        username="synthetic_t017_owner",
        email="t017-owner@example.invalid",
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
    return SimpleNamespace(plan=plan, tenant=tenant, user=user)


def _enable_ai_for_tenant(db: Session, tenant_id: int, limit: int = 5):
    tenant = db.get(models.Tenant, tenant_id)
    plan = db.get(models.SubscriptionPlan, tenant.plan_id)
    plan.is_ai_enabled = True
    plan.ai_daily_limit = limit
    plan.features = '{"clinical":true,"billing":true,"ai_insights":true,"ai_chat":true,"ai_scribe":true}'
    db.commit()


@pytest.mark.asyncio
async def test_all_three_paths_fail_closed_and_release_quota_without_profile(
    db_session, async_db_session, t017_sample, monkeypatch
):
    """Chat, analyze_direct, and Scribe fail closed with 0 transport calls & RELEASED quota when profile is missing."""
    sample = t017_sample
    _enable_ai_for_tenant(db_session, sample.tenant.id, limit=5)
    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")
    monkeypatch.delenv("AI_PROVIDER_PROFILE_PATH", raising=False)
    monkeypatch.delenv("AI_PROVIDER_PROFILE_SHA256", raising=False)
    monkeypatch.setenv("GROQ_API_KEY", "gsk_present_but_no_profile")
    monkeypatch.setattr(knowledge_store, "search", lambda *args, **kwargs: [])
    monkeypatch.setattr(state_manager, "_sessions", {})
    monkeypatch.setattr(rate_limiter, "_requests", defaultdict(list))

    # 1. Chat path
    agent = AIAgent()
    async_transport, async_calls = _make_async_transport(_make_completion('{"tool":"response","message":"ok"}'))
    agent.client = async_transport
    monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

    ai_service = AIService(async_db_session, sample.user)
    chat_resp = await ai_service.process_query("مرحباً", idempotency_key="t017-chat-no-profile")
    assert chat_resp.success is False
    assert chat_resp.error in {"missing_provider_profile", "missing_or_invalid_profile_sha256"}
    assert async_calls.await_count == 0

    # 2. Direct analysis path
    direct_resp = await ai_service.analyze_direct("تحليل مختصر", idempotency_key="t017-direct-no-profile")
    assert direct_resp.success is False
    assert direct_resp.error in {"missing_provider_profile", "missing_or_invalid_profile_sha256"}
    assert async_calls.await_count == 0

    # 3. Scribe path
    scribe = ScribeService()
    sync_transport, sync_calls = _make_sync_transport(_make_completion('{"procedures": []}'))
    scribe.client = sync_transport
    with pytest.raises(ProviderGatewayDeniedError):
        scribe.analyze_dictation(
            "Routine checkup note.",
            tenant_id=sample.tenant.id,
            user_id=sample.user.id,
            idempotency_key="t017-scribe-no-profile",
            session=db_session,
        )
    assert sync_calls.call_count == 0

    # Verify all reservations are RELEASED and consumed == 0
    db_session.expire_all()
    usage = AIQuotaService.get_window_usage(db_session, sample.tenant.id)
    assert usage["consumed_count"] == 0
    assert usage["reserved_count"] == 0
    assert usage["uncertain_count"] == 0
    released = (
        db_session.query(func.count(AIReservation.reservation_id))
        .filter(
            AIReservation.tenant_id == sample.tenant.id,
            AIReservation.status == ReservationStatus.RELEASED.value,
        )
        .scalar()
    )
    assert released == 3


@pytest.mark.asyncio
async def test_all_three_paths_dispatch_through_gateway_and_classify_outcomes(
    db_session, async_db_session, t017_sample, monkeypatch, tmp_path
):
    """Chat, analyze_direct, and Scribe dispatch via ProviderGateway, track usage, and mark timeouts UNCERTAIN."""
    sample = t017_sample
    _enable_ai_for_tenant(db_session, sample.tenant.id, limit=10)
    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")
    configure_synthetic_provider_env(monkeypatch, tmp_path)
    monkeypatch.setattr(knowledge_store, "search", lambda *args, **kwargs: [])
    monkeypatch.setattr(state_manager, "_sessions", {})
    monkeypatch.setattr(rate_limiter, "_requests", defaultdict(list))

    # 1. Chat path: SUCCEEDED with usage
    agent = AIAgent()
    async_transport, async_calls = _make_async_transport(
        _make_completion(
            '{"tool": "response", "message": "أهلاً بك"}',
            prompt_tokens=21,
            completion_tokens=9,
            total_tokens=30,
        )
    )
    agent.client = async_transport
    monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

    ai_service = AIService(async_db_session, sample.user)
    chat_resp = await ai_service.process_query("مرحباً", idempotency_key="t017-chat-ok")
    assert chat_resp.success is True
    assert agent.last_provider_result is not None
    assert agent.last_provider_result.outcome == ProviderOutcome.SUCCEEDED
    assert agent.last_provider_result.usage == ProviderUsage(21, 9, 30)

    # 2. Direct analysis path: SUCCEEDED (non-JSON markdown allowed in direct_analysis scope)
    agent.client = _make_async_transport(
        _make_completion("- نقطة أولى\n- نقطة ثانية", prompt_tokens=15, completion_tokens=10, total_tokens=25)
    )[0]
    direct_resp = await ai_service.analyze_direct("حلل الأداء", idempotency_key="t017-direct-ok")
    assert direct_resp.success is True
    assert agent.last_provider_result is not None
    assert agent.last_provider_result.scope == "direct_analysis"
    assert agent.last_provider_result.outcome == ProviderOutcome.SUCCEEDED

    # 3. Chat path: RateLimitError -> classified by status_code=429 (NOT by arbitrary string) & UNCERTAIN
    agent.client = _make_async_transport(
        RateLimitError("quota exceeded", response=_make_httpx_response(429), body=None)
    )[0]
    rl_resp = await ai_service.process_query("اختبار ضغط", idempotency_key="t017-chat-429")
    assert rl_resp.success is False
    assert rl_resp.error == "rate_limited"
    assert "مشغول" in rl_resp.message
    assert agent.last_provider_result is not None
    assert agent.last_provider_result.outcome == ProviderOutcome.CONFIRMED_FAILURE

    # 4. Scribe path: SUCCEEDED then APITimeoutError -> MAYBE_DISPATCHED & UNCERTAIN
    scribe = ScribeService()
    scribe.client = _make_sync_transport(
        _make_completion('{"procedures": [{"tooth_fdi": 16, "diagnosis": "Caries", "treatment": "Filling", "surfaces": "O", "status": "completed"}]}')
    )[0]
    procs = scribe.analyze_dictation(
        "Routine dental note.",
        tenant_id=sample.tenant.id,
        user_id=sample.user.id,
        idempotency_key="t017-scribe-ok",
        session=db_session,
    )
    assert len(procs) == 1
    assert scribe.last_provider_result is not None
    assert scribe.last_provider_result.outcome == ProviderOutcome.SUCCEEDED

    scribe.client = _make_sync_transport(APITimeoutError(request=_make_httpx_request()))[0]
    with pytest.raises(ProviderDispatchError) as exc_info:
        scribe.analyze_dictation(
            "Timeout probe note.",
            tenant_id=sample.tenant.id,
            user_id=sample.user.id,
            idempotency_key="t017-scribe-timeout",
            session=db_session,
        )
    assert exc_info.value.result.outcome == ProviderOutcome.MAYBE_DISPATCHED
    assert async_calls.await_count == 1

    db_session.expire_all()
    usage = AIQuotaService.get_window_usage(db_session, sample.tenant.id)
    assert usage["consumed_count"] == 3
    assert usage["uncertain_count"] == 2
