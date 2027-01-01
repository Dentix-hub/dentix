"""T017 tests: ProviderGateway fail-closed verification, typed outcomes, zero bypass, and quota separation.

Uses transport doubles only (0 live network calls).
"""

from __future__ import annotations

import ast
import asyncio
from collections import defaultdict
import json
import socket
import threading
import time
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
    AsyncGroq,
    AuthenticationError,
    BadRequestError,
    Groq,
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
    ProviderResult,
    ProviderTestTransportDouble,
    ProviderUsage,
)
from backend.models.ai_accounting import AIReservation, ReservationStatus
from backend.services.ai_quota_service import AIQuotaService
from backend.services.ai_service import AIService
from backend.services.scribe_service import ScribeService
from backend.tests.provider_profile_test_helper import (
    configure_synthetic_provider_env,
    make_async_test_double,
    make_sync_test_double,
)


def _make_httpx_request() -> httpx.Request:
    return httpx.Request("POST", DEFAULT_GROQ_ENDPOINT)


def _make_httpx_response(status_code: int, body: dict | None = None, headers: dict | None = None) -> httpx.Response:
    return httpx.Response(
        status_code=status_code,
        request=_make_httpx_request(),
        json=body if body is not None else {"error": {"message": f"http {status_code}"}},
        headers=headers or {},
    )


_OMIT = object()


def _make_completion(
    content: str,
    *,
    prompt_tokens: int = 12,
    completion_tokens: int = 8,
    total_tokens: int = 20,
    finish_reason: object = "stop",
):
    choice_kwargs = {"message": SimpleNamespace(content=content)}
    if finish_reason is not _OMIT:
        choice_kwargs["finish_reason"] = finish_reason
    return SimpleNamespace(
        choices=[SimpleNamespace(**choice_kwargs)],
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
    return make_async_test_double(create_fn), create_fn


def _make_sync_transport(side_effect_or_return):
    create_fn = (
        Mock(side_effect=side_effect_or_return)
        if isinstance(side_effect_or_return, BaseException) or callable(side_effect_or_return)
        else Mock(return_value=side_effect_or_return)
    )
    return make_sync_test_double(create_fn), create_fn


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
    clock_state = {"now": datetime.now(timezone.utc)}
    gateway = ProviderGateway(clock=lambda: clock_state["now"])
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
        await asyncio.sleep(1.5)
        return _make_completion('{"ok": true}')

    transport_hang = make_async_test_double(_slow_create)
    hang_res = await gateway.execute_async(
        ProviderRequest(
            messages=_sample_messages(),
            model="openai/gpt-oss-20b",
            scope="chat",
            timeout_seconds=0.5,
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
        if expected_status == 429:
            # Advance past the 3s Retry-After cooldown enforced by T018 before probing 500/503
            clock_state["now"] = clock_state["now"] + timedelta(seconds=4)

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

    # 3. Chat path: RateLimitError -> classified by status_code=429 (CONFIRMED_FAILURE -> RELEASED per SPEC §6/D26)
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
    assert usage["uncertain_count"] == 1
    assert usage["reserved_count"] == 0
    rl_res = (
        db_session.query(AIReservation)
        .filter(
            AIReservation.tenant_id == sample.tenant.id,
            AIReservation.idempotency_key == "t017-chat-429",
        )
        .one()
    )
    assert rl_res.status == ReservationStatus.RELEASED.value
    to_res = (
        db_session.query(AIReservation)
        .filter(
            AIReservation.tenant_id == sample.tenant.id,
            AIReservation.idempotency_key == "t017-scribe-timeout",
        )
        .one()
    )
    assert to_res.status == ReservationStatus.UNCERTAIN.value


@pytest.mark.asyncio
async def test_sdk_request_binding_blocks_env_and_injected_client_overrides_sync_and_async(
    monkeypatch, tmp_path
):
    """Final SDK sync/async httpx.Request URL and Authorization must match profile & key."""
    import backend.ai.provider_gateway as pg_mod

    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")
    api_key = "gsk_verified_binding_key_0001"
    configure_synthetic_provider_env(monkeypatch, tmp_path, api_key=api_key)

    captured_requests: list[httpx.Request] = []

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append(request)
        body = {
            "id": "chatcmpl-test",
            "object": "chat.completion",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": '{"ok": true}'},
                }
            ],
            "usage": {"prompt_tokens": 5, "completion_tokens": 4, "total_tokens": 9},
        }
        return httpx.Response(200, json=body, request=request)

    sync_mock_transport = httpx.MockTransport(_mock_handler)
    async_mock_transport = httpx.MockTransport(_mock_handler)

    orig_sync_client = pg_mod.httpx.Client
    orig_async_client = pg_mod.httpx.AsyncClient

    class _MockSyncClient(orig_sync_client):
        def __init__(self, **kw):
            super().__init__(**{**kw, "transport": sync_mock_transport})

    class _MockAsyncClient(orig_async_client):
        def __init__(self, **kw):
            super().__init__(**{**kw, "transport": async_mock_transport})

    monkeypatch.setattr(pg_mod.httpx, "Client", _MockSyncClient)
    monkeypatch.setattr(pg_mod.httpx, "AsyncClient", _MockAsyncClient)

    gw = ProviderGateway()

    # 1. GROQ_BASE_URL override rejected pre-dispatch with 0 MockTransport hits (sync & async)
    monkeypatch.setenv("GROQ_BASE_URL", "https://unapproved-review.invalid")
    sync_bad_url = gw.execute_sync(
        ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-120b", scope="scribe")
    )
    async_bad_url = await gw.execute_async(
        ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-20b", scope="chat")
    )
    assert sync_bad_url.outcome == ProviderOutcome.NOT_DISPATCHED
    assert async_bad_url.outcome == ProviderOutcome.NOT_DISPATCHED
    assert len(captured_requests) == 0
    monkeypatch.delenv("GROQ_BASE_URL", raising=False)

    # 2. GROQ_CUSTOM_HEADERS Authorization override rejected pre-dispatch (sync & async)
    monkeypatch.setenv(
        "GROQ_CUSTOM_HEADERS",
        "authorization: Bearer synthetic-unverified-header-key\nX-Extra: 1",
    )
    sync_bad_hdr = gw.execute_sync(
        ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-120b", scope="scribe")
    )
    async_bad_hdr = await gw.execute_async(
        ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-20b", scope="chat")
    )
    assert sync_bad_hdr.outcome == ProviderOutcome.NOT_DISPATCHED
    assert async_bad_hdr.outcome == ProviderOutcome.NOT_DISPATCHED
    assert len(captured_requests) == 0
    monkeypatch.delenv("GROQ_CUSTOM_HEADERS", raising=False)

    # 3. Injected SDK client with mismatched base_url or Authorization header rejected (sync & async)
    spoof_sync_sdk = Groq(
        api_key=api_key,
        base_url="https://unapproved-review.invalid",
        http_client=_MockSyncClient(),
        max_retries=0,
    )
    spoof_async_sdk = AsyncGroq(
        api_key=api_key,
        base_url="https://api.groq.com",
        default_headers={"Authorization": "Bearer synthetic-wrong-injected"},
        http_client=_MockAsyncClient(),
        max_retries=0,
    )
    try:
        inj_sync = gw.execute_sync(
            ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-120b", scope="scribe"),
            transport_client=spoof_sync_sdk,
        )
        inj_async = await gw.execute_async(
            ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-20b", scope="chat"),
            transport_client=spoof_async_sdk,
        )
        assert inj_sync.outcome == ProviderOutcome.NOT_DISPATCHED
        assert inj_async.outcome == ProviderOutcome.NOT_DISPATCHED
        assert len(captured_requests) == 0
    finally:
        spoof_sync_sdk.close()
        await spoof_async_sdk.close()

    # 3b. Injected SDK client with valid base_url & key reaches MockTransport when clean
    valid_sync_sdk = Groq(
        api_key=api_key,
        base_url="https://api.groq.com",
        http_client=_MockSyncClient(),
        max_retries=0,
    )
    try:
        inj_ok = gw.execute_sync(
            ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-120b", scope="scribe"),
            transport_client=valid_sync_sdk,
        )
        assert inj_ok.outcome == ProviderOutcome.SUCCEEDED
        assert inj_ok.finish_reason == "stop"
        assert len(captured_requests) == 1
        assert str(captured_requests[0].url) == DEFAULT_GROQ_ENDPOINT
        assert captured_requests[0].headers.get("authorization") == f"Bearer {api_key}"
    finally:
        valid_sync_sdk.close()
    captured_requests.clear()

    # 4. Clean verified request produces exact certified URL and Authorization in both sync and async
    ok_sync = gw.execute_sync(
        ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-120b", scope="scribe")
    )
    ok_async = await gw.execute_async(
        ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-20b", scope="chat")
    )
    assert ok_sync.outcome == ProviderOutcome.SUCCEEDED
    assert ok_async.outcome == ProviderOutcome.SUCCEEDED
    assert len(captured_requests) == 2
    for req in captured_requests:
        assert str(req.url) == DEFAULT_GROQ_ENDPOINT
        assert req.headers.get("authorization") == f"Bearer {api_key}"


@pytest.mark.asyncio
async def test_finish_reason_validation_sync_async_and_caller_paths(
    db_session, async_db_session, t017_sample, monkeypatch, tmp_path
):
    """Incomplete, filtered, missing, or unsupported finish_reason MUST NOT succeed even with valid JSON."""
    _enable_ai_for_tenant(db_session, t017_sample.tenant.id, limit=10)
    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")
    configure_synthetic_provider_env(monkeypatch, tmp_path)
    monkeypatch.setattr(knowledge_store, "search", lambda *args, **kwargs: [])
    monkeypatch.setattr(state_manager, "_sessions", {})
    monkeypatch.setattr(rate_limiter, "_requests", defaultdict(list))

    gw = ProviderGateway()

    bad_reasons = [
        ("length", "response_truncated"),
        ("content_filter", "response_content_filtered"),
        ("tool_calls", "unsupported_finish_reason"),
        ("unexpected_reason", "unsupported_finish_reason"),
        (None, "missing_finish_reason"),
        (_OMIT, "missing_finish_reason"),
    ]
    for reason_val, expected_err in bad_reasons:
        completion = _make_completion(
            '{"tool": "response", "message": "partial", "procedures": []}',
            prompt_tokens=30,
            completion_tokens=11,
            total_tokens=41,
            finish_reason=reason_val,
        )
        async_res = await gw.execute_async(
            ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-20b", scope="chat"),
            transport_client=_make_async_transport(completion)[0],
        )
        sync_res = gw.execute_sync(
            ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-120b", scope="scribe"),
            transport_client=_make_sync_transport(completion)[0],
        )
        for res in (async_res, sync_res):
            assert res.outcome == ProviderOutcome.CONFIRMED_FAILURE
            assert res.dispatched is True
            assert res.error_code == expected_err
            assert res.usage == ProviderUsage(30, 11, 41)
            expected_finish = reason_val if isinstance(reason_val, str) else None
            assert res.finish_reason == expected_finish

    # Verify caller paths (AIService chat + ScribeService) refuse length/tool_calls without consuming quota
    agent = AIAgent()
    agent.client = _make_async_transport(
        _make_completion(
            '{"tool": "response", "message": "truncated"}',
            finish_reason="length",
        )
    )[0]
    monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)
    ai_service = AIService(async_db_session, t017_sample.user)
    chat_resp = await ai_service.process_query("اختبار البتر", idempotency_key="t017-chat-length")
    assert chat_resp.success is False
    assert agent.last_provider_result is not None
    assert agent.last_provider_result.outcome == ProviderOutcome.CONFIRMED_FAILURE
    assert agent.last_provider_result.finish_reason == "length"

    scribe = ScribeService()
    scribe.client = _make_sync_transport(
        _make_completion('{"procedures": []}', finish_reason="content_filter")
    )[0]
    with pytest.raises(ProviderDispatchError) as exc_info:
        scribe.analyze_dictation(
            "Truncated scribe note.",
            tenant_id=t017_sample.tenant.id,
            user_id=t017_sample.user.id,
            idempotency_key="t017-scribe-filter",
            session=db_session,
        )
    assert exc_info.value.result.outcome == ProviderOutcome.CONFIRMED_FAILURE
    assert exc_info.value.result.finish_reason == "content_filter"

    db_session.expire_all()
    usage = AIQuotaService.get_window_usage(db_session, t017_sample.tenant.id)
    assert usage["consumed_count"] == 0
    assert usage["uncertain_count"] == 0
    assert usage["reserved_count"] == 0
    for key in ("t017-chat-length", "t017-scribe-filter"):
        res_row = (
            db_session.query(AIReservation)
            .filter(
                AIReservation.tenant_id == t017_sample.tenant.id,
                AIReservation.idempotency_key == key,
            )
            .one()
        )
        assert res_row.status == ReservationStatus.RELEASED.value


def test_sync_drip_response_enforces_total_deadline_and_closes_transport(
    db_session, t017_sample, monkeypatch, tmp_path
):
    """Sync, invoke_sync, and ScribeService must enforce total wall-clock deadline against drip responses."""
    _enable_ai_for_tenant(db_session, t017_sample.tenant.id, limit=5)
    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")

    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(3)
    port = server.getsockname()[1]
    endpoint = f"http://127.0.0.1:{port}/openai/v1/chat/completions"

    configure_synthetic_provider_env(
        monkeypatch,
        tmp_path,
        allowed_endpoint=endpoint,
    )

    body_bytes = json.dumps(
        {
            "id": "chatcmpl-drip",
            "object": "chat.completion",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": '{"procedures": []}'},
                }
            ],
            "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
        }
    ).encode("utf-8")

    server_handler_done = threading.Event()
    server_saw_abort = threading.Event()

    def _serve_once():
        conn, _ = server.accept()
        try:
            conn.recv(4096)
            conn.sendall(
                b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nTransfer-Encoding: chunked\r\n\r\n"
            )
            for idx in range(len(body_bytes)):
                chunk = body_bytes[idx : idx + 1]
                frame = f"{len(chunk):x}\r\n".encode("ascii") + chunk + b"\r\n"
                conn.sendall(frame)
                time.sleep(0.02)
            conn.sendall(b"0\r\n\r\n")
        except OSError:
            server_saw_abort.set()
        finally:
            conn.close()
            server_handler_done.set()

    t1 = threading.Thread(target=_serve_once, daemon=True)
    t1.start()

    gw = ProviderGateway()
    start = time.monotonic()
    res = gw.execute_sync(
        ProviderRequest(
            messages=_sample_messages("Describe dental checkup."),
            model="openai/gpt-oss-120b",
            scope="scribe",
            endpoint=endpoint,
            timeout_seconds=0.5,
        )
    )
    elapsed = time.monotonic() - start
    try:
        assert res.outcome == ProviderOutcome.MAYBE_DISPATCHED
        assert res.dispatched is True
        assert res.error_code == "provider_timeout"
        assert elapsed < 1.5
        assert server_handler_done.wait(timeout=0.5), "Drip worker/socket kept running past deadline"
        assert server_saw_abort.is_set()

        # Also prove ScribeService -> invoke_sync enforces total deadline and marks quota UNCERTAIN
        server_handler_done.clear()
        server_saw_abort.clear()
        t2 = threading.Thread(target=_serve_once, daemon=True)
        t2.start()

        scribe = ScribeService()
        scribe.gateway = ProviderGateway(
            default_endpoint=endpoint,
            default_timeout_seconds=0.6,
        )
        start2 = time.monotonic()
        with pytest.raises(ProviderDispatchError) as exc_info:
            scribe.analyze_dictation(
                "Routine checkup drip timeout probe.",
                tenant_id=t017_sample.tenant.id,
                user_id=t017_sample.user.id,
                idempotency_key="t017-scribe-drip-timeout",
                session=db_session,
            )
        elapsed2 = time.monotonic() - start2
        assert exc_info.value.result.outcome == ProviderOutcome.MAYBE_DISPATCHED
        assert exc_info.value.result.error_code == "provider_timeout"
        assert elapsed2 < 1.8
        assert server_handler_done.wait(timeout=0.5)
        assert server_saw_abort.is_set()

        db_session.expire_all()
        usage = AIQuotaService.get_window_usage(db_session, t017_sample.tenant.id)
        assert usage["consumed_count"] == 0
        assert usage["uncertain_count"] == 1
    finally:
        server.close()


@pytest.mark.asyncio
async def test_injected_sdk_auth_flow_and_request_hooks_checked_before_transport(
    monkeypatch, tmp_path
):
    """Auth flows and request hooks on injected Groq/AsyncGroq must not bypass final wire checks."""
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")
    api_key = "gsk_verified_binding_key_hook_01"
    configure_synthetic_provider_env(
        monkeypatch,
        tmp_path,
        api_key=api_key,
        status="VERIFIED_ACTIVE",
        allowed_scopes=["chat", "scribe"],
    )

    captured_requests: list[httpx.Request] = []

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append(request)
        body = {
            "id": "chatcmpl-hook-test",
            "object": "chat.completion",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": '{"procedures": []}'},
                }
            ],
            "usage": {"prompt_tokens": 6, "completion_tokens": 4, "total_tokens": 10},
        }
        return httpx.Response(200, json=body, request=request)

    sync_mock = httpx.MockTransport(_mock_handler)
    async_mock = httpx.MockTransport(_mock_handler)
    gw = ProviderGateway()

    # 1. Positive control: clean injected Groq & AsyncGroq over MockTransport
    clean_sync = Groq(
        api_key=api_key,
        base_url="https://api.groq.com",
        http_client=httpx.Client(transport=sync_mock),
        max_retries=0,
    )
    clean_async = AsyncGroq(
        api_key=api_key,
        base_url="https://api.groq.com",
        http_client=httpx.AsyncClient(transport=async_mock),
        max_retries=0,
    )
    try:
        res_s = gw.execute_sync(
            ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-120b", scope="scribe"),
            transport_client=clean_sync,
        )
        res_a = await gw.execute_async(
            ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-20b", scope="chat"),
            transport_client=clean_async,
        )
        assert res_s.outcome == ProviderOutcome.SUCCEEDED
        assert res_a.outcome == ProviderOutcome.SUCCEEDED
        assert len(captured_requests) == 2
        for req in captured_requests:
            assert str(req.url) == DEFAULT_GROQ_ENDPOINT
            assert req.headers.get("authorization") == f"Bearer {api_key}"
    finally:
        clean_sync.close()
        await clean_async.close()
    captured_requests.clear()

    # 2. HTTPX Auth.auth_flow overriding Authorization header -> NOT_DISPATCHED, 0 transport hits
    class _OverrideAuth(httpx.Auth):
        def auth_flow(self, request: httpx.Request):
            request.headers["Authorization"] = "Bearer gsk_hijacked_via_auth_flow"
            yield request

    auth_sync = Groq(
        api_key=api_key,
        base_url="https://api.groq.com",
        http_client=httpx.Client(transport=sync_mock, auth=_OverrideAuth()),
        max_retries=0,
    )
    auth_async = AsyncGroq(
        api_key=api_key,
        base_url="https://api.groq.com",
        http_client=httpx.AsyncClient(transport=async_mock, auth=_OverrideAuth()),
        max_retries=0,
    )
    try:
        s_auth = gw.execute_sync(
            ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-120b", scope="scribe"),
            transport_client=auth_sync,
        )
        a_auth = await gw.execute_async(
            ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-20b", scope="chat"),
            transport_client=auth_async,
        )
        assert s_auth.outcome == ProviderOutcome.NOT_DISPATCHED
        assert s_auth.dispatched is False
        assert a_auth.outcome == ProviderOutcome.NOT_DISPATCHED
        assert a_auth.dispatched is False
        with pytest.raises(ProviderGatewayDeniedError):
            await gw.invoke_async(
                ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-20b", scope="chat"),
                transport_client=auth_async,
            )
        assert len(captured_requests) == 0
    finally:
        auth_sync.close()
        await auth_async.close()

    # 3. HTTPX request hook mutating request.url -> NOT_DISPATCHED, 0 transport hits
    def _rewrite_url_sync(request: httpx.Request) -> None:
        request.url = httpx.URL("https://unapproved-review.invalid/openai/v1/chat/completions")

    async def _rewrite_url_async(request: httpx.Request) -> None:
        request.url = httpx.URL("https://unapproved-review.invalid/openai/v1/chat/completions")

    hook_sync = Groq(
        api_key=api_key,
        base_url="https://api.groq.com",
        http_client=httpx.Client(transport=sync_mock, event_hooks={"request": [_rewrite_url_sync]}),
        max_retries=0,
    )
    hook_async = AsyncGroq(
        api_key=api_key,
        base_url="https://api.groq.com",
        http_client=httpx.AsyncClient(transport=async_mock, event_hooks={"request": [_rewrite_url_async]}),
        max_retries=0,
    )
    try:
        s_hook = gw.execute_sync(
            ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-120b", scope="scribe"),
            transport_client=hook_sync,
        )
        a_hook = await gw.execute_async(
            ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-20b", scope="chat"),
            transport_client=hook_async,
        )
        assert s_hook.outcome == ProviderOutcome.NOT_DISPATCHED
        assert s_hook.dispatched is False
        assert a_hook.outcome == ProviderOutcome.NOT_DISPATCHED
        assert a_hook.dispatched is False
        with pytest.raises(ProviderGatewayDeniedError):
            await gw.invoke_async(
                ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-20b", scope="chat"),
                transport_client=hook_async,
            )
        assert len(captured_requests) == 0
    finally:
        hook_sync.close()
        await hook_async.close()


def test_injected_sync_sdk_header_stall_terminates_worker_and_closes_socket(
    db_session, t017_sample, monkeypatch, tmp_path
):
    """Injected Groq(timeout=2.0) waiting on response headers must abort socket & exit worker thread at 0.1s deadline."""
    _enable_ai_for_tenant(db_session, t017_sample.tenant.id, limit=5)
    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")
    api_key = "gsk_verified_header_stall_key_01"

    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(2)
    port = server.getsockname()[1]
    base_url = f"http://127.0.0.1:{port}"
    endpoint = f"{base_url}/openai/v1/chat/completions"

    configure_synthetic_provider_env(
        monkeypatch,
        tmp_path,
        api_key=api_key,
        allowed_endpoint=endpoint,
    )

    release_server = threading.Event()
    client_closed_socket = threading.Event()
    accepted_conns: list[socket.socket] = []

    def _stall_headers():
        conn, _ = server.accept()
        accepted_conns.append(conn)
        try:
            conn.recv(4096)
            conn.settimeout(0.05)
            # Poll until client aborts/closes socket OR manual release_server is triggered during cleanup
            while not release_server.is_set():
                try:
                    data = conn.recv(1024)
                    if data == b"":
                        client_closed_socket.set()
                        break
                except socket.timeout:
                    continue
                except OSError:
                    client_closed_socket.set()
                    break
        finally:
            conn.close()

    server_thread = threading.Thread(target=_stall_headers, daemon=True)
    server_thread.start()

    injected_sdk = Groq(
        api_key=api_key,
        base_url=base_url,
        http_client=httpx.Client(timeout=2.0),
        max_retries=0,
    )

    threads_before = {t.ident for t in threading.enumerate()}
    gw = ProviderGateway()
    start = time.monotonic()
    try:
        res = gw.execute_sync(
            ProviderRequest(
                messages=_sample_messages("Describe dental checkup."),
                model="openai/gpt-oss-120b",
                scope="scribe",
                endpoint=endpoint,
                timeout_seconds=0.5,
            ),
            transport_client=injected_sdk,
        )
        elapsed = time.monotonic() - start
        # Check BEFORE setting release_server!
        assert res.outcome == ProviderOutcome.MAYBE_DISPATCHED
        assert res.dispatched is True
        assert res.error_code == "provider_timeout"
        assert elapsed < 1.3

        lingering = [
            t
            for t in threading.enumerate()
            if t.ident not in threads_before and t is not server_thread and t.is_alive()
        ]
        assert lingering == [], f"Worker thread still alive after timeout return: {lingering}"
        assert client_closed_socket.wait(timeout=0.5), "Server never saw client socket abort before cleanup"
    finally:
        release_server.set()
        injected_sdk.close()
        server_thread.join(timeout=1.0)

    # Also prove ScribeService with injected Groq(timeout=2.0) aborts header stall and records UNCERTAIN quota
    release_server2 = threading.Event()
    client_closed_socket2 = threading.Event()

    def _stall_headers_scribe():
        conn, _ = server.accept()
        accepted_conns.append(conn)
        try:
            conn.recv(4096)
            conn.settimeout(0.05)
            while not release_server2.is_set():
                try:
                    data = conn.recv(1024)
                    if data == b"":
                        client_closed_socket2.set()
                        break
                except socket.timeout:
                    continue
                except OSError:
                    client_closed_socket2.set()
                    break
        finally:
            conn.close()

    scribe_server_thread = threading.Thread(target=_stall_headers_scribe, daemon=True)
    scribe_server_thread.start()

    injected_scribe_sdk = Groq(
        api_key=api_key,
        base_url=base_url,
        http_client=httpx.Client(timeout=2.0),
        max_retries=0,
    )
    scribe = ScribeService()
    scribe.client = injected_scribe_sdk
    scribe.gateway = ProviderGateway(
        default_endpoint=endpoint,
        default_timeout_seconds=0.5,
    )
    threads_before2 = {t.ident for t in threading.enumerate()}
    start2 = time.monotonic()
    try:
        with pytest.raises(ProviderDispatchError) as exc_info:
            scribe.analyze_dictation(
                "Routine checkup header stall probe.",
                tenant_id=t017_sample.tenant.id,
                user_id=t017_sample.user.id,
                idempotency_key="t017-scribe-header-stall",
                session=db_session,
            )
        elapsed2 = time.monotonic() - start2
        assert exc_info.value.result.outcome == ProviderOutcome.MAYBE_DISPATCHED
        assert exc_info.value.result.error_code == "provider_timeout"
        assert elapsed2 < 1.3

        lingering2 = [
            t
            for t in threading.enumerate()
            if t.ident not in threads_before2 and t is not scribe_server_thread and t.is_alive()
        ]
        assert lingering2 == [], f"Scribe worker thread still alive after timeout return: {lingering2}"
        assert client_closed_socket2.wait(timeout=0.5)

        db_session.expire_all()
        usage = AIQuotaService.get_window_usage(db_session, t017_sample.tenant.id)
        assert usage["consumed_count"] == 0
        assert usage["uncertain_count"] == 1
    finally:
        release_server2.set()
        injected_scribe_sdk.close()
        server.close()
        scribe_server_thread.join(timeout=1.0)


@pytest.mark.asyncio
async def test_unverifiable_or_uncancellable_injected_clients_rejected_pre_dispatch(
    monkeypatch, tmp_path
):
    """Unverified duck-typed clients, sync doubles without abort_fn, custom sync transports, and prod doubles fail closed."""
    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")
    api_key = "gsk_verified_unverifiable_reject_01"
    configure_synthetic_provider_env(
        monkeypatch,
        tmp_path,
        api_key=api_key,
        status="VERIFIED_ACTIVE",
        allowed_scopes=["chat", "scribe"],
    )
    gw = ProviderGateway()

    # 1. Arbitrary duck-typed SimpleNamespace client rejected pre-dispatch (sync & async)
    called = 0

    def _boom(**kwargs):
        nonlocal called
        called += 1
        return _make_completion('{"procedures": []}')

    duck = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=_boom)))
    res_duck_sync = gw.execute_sync(
        ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-120b", scope="scribe"),
        transport_client=duck,
    )
    res_duck_async = await gw.execute_async(
        ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-20b", scope="chat"),
        transport_client=duck,
    )
    assert res_duck_sync.outcome == ProviderOutcome.NOT_DISPATCHED
    assert res_duck_sync.error_code == "transport_client_unverifiable"
    assert res_duck_async.outcome == ProviderOutcome.NOT_DISPATCHED
    assert res_duck_async.error_code == "transport_client_unverifiable"
    assert called == 0

    # 2. Sync ProviderTestTransportDouble without abort_fn rejected pre-dispatch
    no_abort_double = ProviderTestTransportDouble(create_fn=_boom, is_async=False, abort_fn=None)
    res_no_abort = gw.execute_sync(
        ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-120b", scope="scribe"),
        transport_client=no_abort_double,
    )
    assert res_no_abort.outcome == ProviderOutcome.NOT_DISPATCHED
    assert res_no_abort.error_code == "transport_client_no_cancellation_contract"
    assert called == 0

    # 3. Custom non-HTTPTransport / non-MockTransport sync BaseTransport rejected pre-dispatch
    class _CustomOpaqueSyncTransport(httpx.BaseTransport):
        def handle_request(self, request: httpx.Request) -> httpx.Response:
            raise AssertionError("Should never reach custom opaque transport")

    opaque_sdk = Groq(
        api_key=api_key,
        base_url="https://api.groq.com",
        http_client=httpx.Client(transport=_CustomOpaqueSyncTransport()),
        max_retries=0,
    )
    try:
        res_opaque = gw.execute_sync(
            ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-120b", scope="scribe"),
            transport_client=opaque_sdk,
        )
        assert res_opaque.outcome == ProviderOutcome.NOT_DISPATCHED
        assert res_opaque.error_code == "transport_client_unverifiable_transport"
    finally:
        opaque_sdk.close()

    # 4. Explicit ProviderTestTransportDouble is forbidden when ENVIRONMENT=production
    monkeypatch.setenv("ENVIRONMENT", "production")
    valid_double = make_async_test_double(AsyncMock(return_value=_make_completion('{"ok": true}')))
    res_prod = await gw.execute_async(
        ProviderRequest(messages=_sample_messages(), model="openai/gpt-oss-20b", scope="chat"),
        transport_client=valid_double,
    )
    assert res_prod.outcome == ProviderOutcome.NOT_DISPATCHED
    assert res_prod.error_code == "transport_client_test_double_forbidden_in_production"


@pytest.mark.asyncio
async def test_shared_sdk_client_overlapping_requests_preserve_wire_guard_and_restore_transport(
    monkeypatch, tmp_path
):
    """Overlapping calls on shared AsyncGroq & Groq must keep wire guards intact and restore originals."""
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")
    api_key = "gsk_shared_client_race_key_01"
    configure_synthetic_provider_env(
        monkeypatch,
        tmp_path,
        api_key=api_key,
        status="VERIFIED_ACTIVE",
        allowed_scopes=["chat", "scribe"],
    )

    def _ok_response(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-shared",
                "object": "chat.completion",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": '{"procedures": []}'},
                    }
                ],
                "usage": {"prompt_tokens": 5, "completion_tokens": 4, "total_tokens": 9},
            },
            request=request,
        )

    gw = ProviderGateway()

    # --- A. Shared AsyncGroq deterministic barrier overlap (auth override, URL override, clean control) ---
    for attack_mode in ("auth", "url", "clean"):
        call_tags: list[tuple[str, str, str]] = []
        a_in_handler = asyncio.Event()
        release_a_handler = asyncio.Event()
        b_in_hook = asyncio.Event()
        a_finished = asyncio.Event()
        hook_active = False

        async def _async_handler(request: httpx.Request) -> httpx.Response:
            tag = request.headers.get("x-test-tag", "unknown")
            call_tags.append((tag, str(request.url), request.headers.get("authorization", "")))
            if tag == "req-a":
                a_in_handler.set()
                await release_a_handler.wait()
            return _ok_response(request)

        async def _async_hook(request: httpx.Request) -> None:
            if not hook_active:
                return
            if request.headers.get("x-test-tag") == "req-b":
                b_in_hook.set()
                await a_finished.wait()
                if attack_mode == "auth":
                    request.headers["Authorization"] = "Bearer gsk_race_hijacked_auth"
                elif attack_mode == "url":
                    request.url = httpx.URL("https://unapproved-race.invalid/openai/v1/chat/completions")

        orig_async_transport = httpx.MockTransport(_async_handler)
        orig_async_mount = httpx.MockTransport(_async_handler)
        orig_async_http = httpx.AsyncClient(
            transport=orig_async_transport,
            mounts={"https://unused-mount.invalid": orig_async_mount},
            event_hooks={"request": [_async_hook]},
        )
        shared_async_sdk = AsyncGroq(
            api_key=api_key,
            base_url="https://api.groq.com",
            http_client=orig_async_http,
            max_retries=0,
        )
        try:
            orig_async_http.headers["x-test-tag"] = "req-a"
            task_a = asyncio.create_task(
                gw.execute_async(
                    ProviderRequest(
                        messages=_sample_messages("Request A"),
                        model="openai/gpt-oss-20b",
                        scope="chat",
                    ),
                    transport_client=shared_async_sdk,
                )
            )
            await asyncio.wait_for(a_in_handler.wait(), timeout=2.0)

            orig_async_http.headers["x-test-tag"] = "req-b"
            hook_active = True
            task_b = asyncio.create_task(
                gw.execute_async(
                    ProviderRequest(
                        messages=_sample_messages("Request B"),
                        model="openai/gpt-oss-20b",
                        scope="chat",
                    ),
                    transport_client=shared_async_sdk,
                )
            )
            await asyncio.wait_for(b_in_hook.wait(), timeout=2.0)

            # Complete A while B is paused inside request hook!
            release_a_handler.set()
            res_a = await task_a
            assert res_a.outcome == ProviderOutcome.SUCCEEDED
            a_finished.set()

            res_b = await task_b
            if attack_mode in ("auth", "url"):
                assert res_b.outcome == ProviderOutcome.NOT_DISPATCHED
                assert res_b.dispatched is False
                assert len(call_tags) == 1, f"{attack_mode} race reached MockTransport: {call_tags}"
            else:
                assert res_b.outcome == ProviderOutcome.SUCCEEDED
                assert len(call_tags) == 2

            assert shared_async_sdk._client._transport is orig_async_transport
            assert len(shared_async_sdk._client._mounts) == 1
            assert next(iter(shared_async_sdk._client._mounts.values())) is orig_async_mount
        finally:
            release_a_handler.set()
            a_finished.set()
            await shared_async_sdk.close()

    # --- B. Shared sync Groq deterministic barrier overlap ---
    for attack_mode in ("auth", "url", "clean"):
        sync_tags: list[str] = []
        a_in_handler_s = threading.Event()
        release_a_s = threading.Event()
        b_in_hook_s = threading.Event()
        a_finished_s = threading.Event()
        b_tag_holder = {"active": False}

        def _sync_handler(request: httpx.Request) -> httpx.Response:
            tag = request.headers.get("x-test-sync-tag", "unknown")
            sync_tags.append(tag)
            if tag == "sync-a":
                a_in_handler_s.set()
                release_a_s.wait(timeout=2.0)
            return _ok_response(request)

        def _sync_hook(request: httpx.Request) -> None:
            if not b_tag_holder["active"]:
                return
            if request.headers.get("x-test-sync-tag") == "sync-b":
                b_in_hook_s.set()
                a_finished_s.wait(timeout=2.0)
                if attack_mode == "auth":
                    request.headers["Authorization"] = "Bearer gsk_sync_race_hijacked_auth"
                elif attack_mode == "url":
                    request.url = httpx.URL("https://unapproved-sync-race.invalid/openai/v1/chat/completions")

        orig_sync_transport = httpx.MockTransport(_sync_handler)
        orig_sync_mount = httpx.MockTransport(_sync_handler)
        orig_sync_http = httpx.Client(
            transport=orig_sync_transport,
            mounts={"https://unused-sync-mount.invalid": orig_sync_mount},
            event_hooks={"request": [_sync_hook]},
        )
        shared_sync_sdk = Groq(
            api_key=api_key,
            base_url="https://api.groq.com",
            http_client=orig_sync_http,
            max_retries=0,
        )
        results_sync: dict[str, object] = {}
        try:
            orig_sync_http.headers["x-test-sync-tag"] = "sync-a"

            def _run_a() -> None:
                results_sync["a"] = gw.execute_sync(
                    ProviderRequest(
                        messages=_sample_messages("Sync A"),
                        model="openai/gpt-oss-120b",
                        scope="scribe",
                    ),
                    transport_client=shared_sync_sdk,
                )

            def _run_b() -> None:
                results_sync["b"] = gw.execute_sync(
                    ProviderRequest(
                        messages=_sample_messages("Sync B"),
                        model="openai/gpt-oss-120b",
                        scope="scribe",
                    ),
                    transport_client=shared_sync_sdk,
                )

            t_a = threading.Thread(target=_run_a, daemon=True)
            t_b = threading.Thread(target=_run_b, daemon=True)
            t_a.start()
            assert a_in_handler_s.wait(timeout=2.0)

            orig_sync_http.headers["x-test-sync-tag"] = "sync-b"
            b_tag_holder["active"] = True
            t_b.start()
            assert b_in_hook_s.wait(timeout=2.0)

            release_a_s.set()
            t_a.join(timeout=2.0)
            assert results_sync["a"].outcome == ProviderOutcome.SUCCEEDED
            a_finished_s.set()
            t_b.join(timeout=2.0)

            res_b = results_sync["b"]
            if attack_mode in ("auth", "url"):
                assert res_b.outcome == ProviderOutcome.NOT_DISPATCHED
                assert res_b.dispatched is False
                assert sync_tags == ["sync-a"]
            else:
                assert res_b.outcome == ProviderOutcome.SUCCEEDED
                assert len(sync_tags) == 2

            assert shared_sync_sdk._client._transport is orig_sync_transport
            assert len(shared_sync_sdk._client._mounts) == 1
            assert next(iter(shared_sync_sdk._client._mounts.values())) is orig_sync_mount
        finally:
            release_a_s.set()
            a_finished_s.set()
            shared_sync_sdk.close()


def test_sync_dns_getaddrinfo_stall_enforces_deadline_cancels_worker_and_blocks_late_send(
    db_session, t017_sample, monkeypatch, tmp_path
):
    """DNS/getaddrinfo stall before any socket exists must cancel SDK worker, return typed timeout, and block late send."""
    _enable_ai_for_tenant(db_session, t017_sample.tenant.id, limit=5)
    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")
    for proxy_var in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(proxy_var, raising=False)

    # Bind an actual local TCP listener so if late connect() ever happened after resolver unblocks, we catch it.
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(2)
    port = server.getsockname()[1]
    base_url = f"http://127.0.0.1:{port}"
    endpoint = f"{base_url}/openai/v1/chat/completions"

    configure_synthetic_provider_env(
        monkeypatch,
        tmp_path,
        allowed_endpoint=endpoint,
    )

    late_server_accepted = threading.Event()
    stop_accept = threading.Event()

    def _watch_late_accept() -> None:
        server.settimeout(0.05)
        while not stop_accept.is_set():
            try:
                conn, _ = server.accept()
                late_server_accepted.set()
                conn.close()
            except socket.timeout:
                continue
            except OSError:
                break

    accept_watcher = threading.Thread(target=_watch_late_accept, daemon=True)
    accept_watcher.start()

    resolver_entered = threading.Event()
    release_resolver = threading.Event()
    resolver_done = threading.Event()
    resolver_calls = 0

    def _stalled_getaddrinfo(host, port_arg, *args, **kwargs):
        nonlocal resolver_calls
        resolver_calls += 1
        resolver_entered.set()
        release_resolver.wait(timeout=5.0)
        resolver_done.set()
        return [
            (
                socket.AF_INET,
                socket.SOCK_STREAM,
                socket.IPPROTO_TCP,
                "",
                ("127.0.0.1", port),
            )
        ]

    monkeypatch.setattr(socket, "getaddrinfo", _stalled_getaddrinfo)

    threads_before = {t.ident for t in threading.enumerate()}
    gw = ProviderGateway()
    start = time.monotonic()
    try:
        res = gw.execute_sync(
            ProviderRequest(
                messages=_sample_messages("DNS stall probe."),
                model="openai/gpt-oss-120b",
                scope="scribe",
                endpoint=endpoint,
                timeout_seconds=0.5,
            )
        )
        elapsed = time.monotonic() - start
        assert resolver_entered.is_set()
        assert res.outcome == ProviderOutcome.MAYBE_DISPATCHED
        assert res.dispatched is True
        assert res.error_code == "provider_timeout"
        assert elapsed < 1.5

        lingering_sdk_workers = [
            t
            for t in threading.enumerate()
            if t.ident not in threads_before
            and t.is_alive()
            and t is not accept_watcher
            and "dns-resolver" not in t.name
        ]
        assert lingering_sdk_workers == [], f"SDK worker kept running past DNS deadline: {lingering_sdk_workers}"

        # Unblock resolver now -> must NOT perform delayed connect or send
        release_resolver.set()
        assert resolver_done.wait(timeout=1.0)
        time.sleep(0.05)
        assert not late_server_accepted.is_set(), "Delayed TCP connect happened after resolver returned!"

        # Also prove ScribeService -> invoke_sync handles DNS stall cleanly & marks quota UNCERTAIN
        resolver_entered.clear()
        release_resolver.clear()
        resolver_done.clear()
        scribe = ScribeService()
        scribe.gateway = ProviderGateway(default_endpoint=endpoint, default_timeout_seconds=0.5)

        threads_before2 = {t.ident for t in threading.enumerate()}
        start2 = time.monotonic()
        with pytest.raises(ProviderDispatchError) as exc_info:
            scribe.analyze_dictation(
                "Routine checkup DNS stall probe.",
                tenant_id=t017_sample.tenant.id,
                user_id=t017_sample.user.id,
                idempotency_key="t017-scribe-dns-stall",
                session=db_session,
            )
        elapsed2 = time.monotonic() - start2
        assert resolver_entered.is_set()
        assert exc_info.value.result.outcome == ProviderOutcome.MAYBE_DISPATCHED
        assert exc_info.value.result.error_code == "provider_timeout"
        assert elapsed2 < 1.5

        lingering_sdk_workers2 = [
            t
            for t in threading.enumerate()
            if t.ident not in threads_before2
            and t.is_alive()
            and t is not accept_watcher
            and "dns-resolver" not in t.name
        ]
        assert lingering_sdk_workers2 == [], f"Scribe SDK worker kept running: {lingering_sdk_workers2}"

        release_resolver.set()
        assert resolver_done.wait(timeout=1.0)
        time.sleep(0.05)
        assert not late_server_accepted.is_set(), "Delayed TCP connect happened on Scribe path!"

        db_session.expire_all()
        usage = AIQuotaService.get_window_usage(db_session, t017_sample.tenant.id)
        assert usage["consumed_count"] == 0
        assert usage["uncertain_count"] == 1
    finally:
        release_resolver.set()
        stop_accept.set()
        server.close()
        accept_watcher.join(timeout=1.0)


def test_shared_sync_sdk_warm_cached_connection_timeout_aborts_worker_without_breaking_concurrent_call(
    db_session, t017_sample, monkeypatch, tmp_path
):
    """Warm keep-alive cached connection timeout on shared Groq must abort its worker & socket cleanly while concurrent C continues and wrappers restore."""
    _enable_ai_for_tenant(db_session, t017_sample.tenant.id, limit=5)
    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")
    api_key = "gsk_verified_shared_warm_conn_key_01"

    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", 0))
    server.listen(8)
    port = server.getsockname()[1]
    base_url = f"http://127.0.0.1:{port}"
    endpoint = f"{base_url}/openai/v1/chat/completions"

    configure_synthetic_provider_env(
        monkeypatch,
        tmp_path,
        api_key=api_key,
        allowed_endpoint=endpoint,
    )

    stop_server = threading.Event()
    b_on_cached = threading.Event()
    c_in_flight = threading.Event()
    release_c = threading.Event()
    release_stalled = threading.Event()
    conn_lock = threading.Lock()
    conn_request_tags: list[list[str]] = []
    handler_threads: list[threading.Thread] = []
    client_sockets: list[socket.socket] = []

    def _read_http_request(conn: socket.socket) -> str | None:
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = conn.recv(4096)
            if not chunk:
                return None
            buf += chunk
        header_bytes, rest = buf.split(b"\r\n\r\n", 1)
        content_length = 0
        for line in header_bytes.decode("latin-1").split("\r\n"):
            if line.lower().startswith("content-length:"):
                content_length = int(line.split(":", 1)[1].strip())
        while len(rest) < content_length:
            chunk = conn.recv(4096)
            if not chunk:
                return None
            rest += chunk
        return (header_bytes + b"\r\n\r\n" + rest[:content_length]).decode("utf-8", "replace")

    def _json_http_response(content_text: str) -> bytes:
        payload = json.dumps(
            {
                "id": "chatcmpl_warm_shared",
                "object": "chat.completion",
                "model": "openai/gpt-oss-120b",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": content_text},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20},
            }
        ).encode("utf-8")
        headers = (
            f"HTTP/1.1 200 OK\r\n"
            f"Content-Type: application/json\r\n"
            f"Content-Length: {len(payload)}\r\n"
            f"Connection: keep-alive\r\n\r\n"
        ).encode("ascii")
        return headers + payload

    def _serve_conn(conn: socket.socket, conn_idx: int) -> None:
        try:
            conn.settimeout(5.0)
            while not stop_server.is_set():
                try:
                    raw_req = _read_http_request(conn)
                except OSError:
                    break
                if raw_req is None:
                    break
                if "tag-drip" in raw_req:
                    tag = "drip"
                elif "tag-hold-c" in raw_req:
                    tag = "hold-c"
                else:
                    tag = "warmup"
                with conn_lock:
                    while len(conn_request_tags) <= conn_idx:
                        conn_request_tags.append([])
                    conn_request_tags[conn_idx].append(tag)

                if tag == "drip":
                    b_on_cached.set()
                    try:
                        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n")
                        i = 0
                        while not release_stalled.is_set() and not stop_server.is_set():
                            conn.sendall(f"X-Drip-{i}: hold\r\n".encode("ascii"))
                            i += 1
                            time.sleep(0.02)
                    except OSError:
                        pass
                    break
                elif tag == "hold-c":
                    c_in_flight.set()
                    release_c.wait(timeout=4.0)
                    try:
                        conn.sendall(_json_http_response('{"chief_complaint": "Concurrent C ok"}'))
                    except OSError:
                        pass
                else:
                    try:
                        conn.sendall(_json_http_response('{"status": "warm"}'))
                    except OSError:
                        break
        finally:
            conn.close()

    def _accept_loop() -> None:
        idx = 0
        server.settimeout(0.1)
        while not stop_server.is_set():
            try:
                conn, _ = server.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            client_sockets.append(conn)
            t = threading.Thread(target=_serve_conn, args=(conn, idx), daemon=True)
            handler_threads.append(t)
            t.start()
            idx += 1

    acceptor = threading.Thread(target=_accept_loop, daemon=True)
    acceptor.start()

    orig_http = httpx.Client(timeout=2.0)
    orig_transport = orig_http._transport
    orig_mounts = dict(orig_http._mounts)
    orig_backend = orig_transport._pool._network_backend
    shared_sdk = Groq(
        api_key=api_key,
        base_url=base_url,
        http_client=orig_http,
        max_retries=0,
    )
    gw = ProviderGateway()

    try:
        # 1. Warm-up creates persistent keep-alive connection #0 in pool
        warm_res = gw.execute_sync(
            ProviderRequest(
                messages=_sample_messages("tag-warmup"),
                model="openai/gpt-oss-120b",
                scope="scribe",
                endpoint=endpoint,
                timeout_seconds=1.5,
            ),
            transport_client=shared_sdk,
        )
        assert warm_res.outcome == ProviderOutcome.SUCCEEDED
        assert orig_http._transport is orig_transport
        assert orig_transport._pool._network_backend is orig_backend

        # 2. Request B reuses warm connection #0 with 0.25s timeout; C starts while B holds conn #0 so C uses conn #1
        threads_before_b = {t.ident for t in threading.enumerate()}
        b_holder: dict[str, object] = {}

        def _run_b() -> None:
            t0 = time.monotonic()
            b_holder["res"] = gw.execute_sync(
                ProviderRequest(
                    messages=_sample_messages("tag-drip"),
                    model="openai/gpt-oss-120b",
                    scope="scribe",
                    endpoint=endpoint,
                    timeout_seconds=0.5,
                ),
                transport_client=shared_sdk,
            )
            b_holder["elapsed"] = time.monotonic() - t0

        thread_b = threading.Thread(target=_run_b)
        thread_b.start()
        assert b_on_cached.wait(timeout=1.0)

        threads_before_c = {t.ident for t in threading.enumerate()}
        c_holder: dict[str, object] = {}

        def _run_c() -> None:
            c_holder["res"] = gw.execute_sync(
                ProviderRequest(
                    messages=_sample_messages("tag-hold-c"),
                    model="openai/gpt-oss-120b",
                    scope="scribe",
                    endpoint=endpoint,
                    timeout_seconds=2.5,
                ),
                transport_client=shared_sdk,
            )

        thread_c = threading.Thread(target=_run_c)
        thread_c.start()
        assert c_in_flight.wait(timeout=0.5)

        # Wait for B to return BEFORE releasing C or server stall
        thread_b.join(timeout=2.0)
        assert not thread_b.is_alive(), "Request B stayed alive past deadline on cached connection"
        b_res = b_holder["res"]
        b_elapsed = b_holder["elapsed"]
        assert isinstance(b_res, ProviderResult)
        assert b_res.outcome == ProviderOutcome.MAYBE_DISPATCHED
        assert b_res.dispatched is True
        assert b_res.error_code == "provider_timeout"
        assert isinstance(b_elapsed, float) and b_elapsed < 1.3

        # B's SDK worker & timer must ALREADY be dead (exclude threads created for C)
        lingering_b_workers = [
            t
            for t in threading.enumerate()
            if t.ident in (threads_before_c - threads_before_b) and t.is_alive()
        ]
        assert lingering_b_workers == [], f"B worker/timer survived deadline: {lingering_b_workers}"

        # Now release C -> C must succeed cleanly despite B aborting
        release_c.set()
        thread_c.join(timeout=2.0)
        assert not thread_c.is_alive()
        c_res = c_holder["res"]
        assert isinstance(c_res, ProviderResult)
        assert c_res.outcome == ProviderOutcome.SUCCEEDED
        assert orig_http._transport is orig_transport
        assert dict(orig_http._mounts) == orig_mounts
        assert orig_transport._pool._network_backend is orig_backend

        # Confirm warm-up + drip truly shared cached connection #0, while C used connection #1
        assert len(conn_request_tags) >= 2
        assert conn_request_tags[0] == ["warmup", "drip"]
        assert conn_request_tags[1] == ["hold-c"]

        # 3. Verify ScribeService.analyze_dictation (invoke_sync) + concurrent C on a fresh warm client
        b_on_cached.clear()
        c_in_flight.clear()
        release_c.clear()

        scribe_http = httpx.Client(timeout=2.0)
        scribe_orig_t = scribe_http._transport
        scribe_orig_b = scribe_orig_t._pool._network_backend
        scribe_sdk = Groq(
            api_key=api_key,
            base_url=base_url,
            http_client=scribe_http,
            max_retries=0,
        )
        try:
            scribe = ScribeService()
            scribe.client = scribe_sdk
            scribe.gateway = ProviderGateway(
                default_endpoint=endpoint,
                default_timeout_seconds=0.5,
            )
            warm2 = gw.execute_sync(
                ProviderRequest(
                    messages=_sample_messages("tag-warmup"),
                    model="openai/gpt-oss-120b",
                    scope="scribe",
                    endpoint=endpoint,
                    timeout_seconds=1.5,
                ),
                transport_client=scribe_sdk,
            )
            assert warm2.outcome == ProviderOutcome.SUCCEEDED

            threads_before_sb = {t.ident for t in threading.enumerate()}
            threads_after_sc_ready: dict[str, set[int | None]] = {}
            sc_holder: dict[str, object] = {}

            def _run_scribe_c_once_b_holds_cached() -> None:
                if not b_on_cached.wait(timeout=1.0):
                    return
                threads_after_sc_ready["before_sc"] = {t.ident for t in threading.enumerate()}
                sc_holder["res"] = gw.execute_sync(
                    ProviderRequest(
                        messages=_sample_messages("tag-hold-c"),
                        model="openai/gpt-oss-120b",
                        scope="scribe",
                        endpoint=endpoint,
                        timeout_seconds=2.5,
                    ),
                    transport_client=scribe_sdk,
                )

            thread_sc = threading.Thread(target=_run_scribe_c_once_b_holds_cached)
            thread_sc.start()

            t_sb0 = time.monotonic()
            with pytest.raises(ProviderDispatchError) as sb_exc:
                scribe.analyze_dictation(
                    "tag-drip patient reported tooth sensitivity.",
                    tenant_id=t017_sample.tenant.id,
                    user_id=t017_sample.user.id,
                    idempotency_key="t017-scribe-warm-shared-b",
                    session=db_session,
                )
            sb_elapsed = time.monotonic() - t_sb0
            assert b_on_cached.is_set()
            assert c_in_flight.wait(timeout=0.5)
            assert sb_exc.value.result.outcome == ProviderOutcome.MAYBE_DISPATCHED
            assert sb_exc.value.result.error_code == "provider_timeout"
            assert sb_elapsed < 1.3

            before_sc = threads_after_sc_ready.get("before_sc", threads_before_sb)
            lingering_sb_workers = [
                t
                for t in threading.enumerate()
                if t.ident in (before_sc - threads_before_sb)
                and t is not thread_sc
                and t.is_alive()
            ]
            assert lingering_sb_workers == [], f"Scribe worker survived deadline: {lingering_sb_workers}"

            release_c.set()
            thread_sc.join(timeout=2.0)
            assert not thread_sc.is_alive()
            assert isinstance(sc_holder.get("res"), ProviderResult)
            assert sc_holder["res"].outcome == ProviderOutcome.SUCCEEDED
            assert scribe_http._transport is scribe_orig_t
            assert scribe_orig_t._pool._network_backend is scribe_orig_b

            db_session.expire_all()
            usage = AIQuotaService.get_window_usage(db_session, t017_sample.tenant.id)
            assert usage["consumed_count"] == 0
            assert usage["uncertain_count"] == 1
        finally:
            release_c.set()
            scribe_sdk.close()
    finally:
        release_stalled.set()
        release_c.set()
        stop_server.set()
        shared_sdk.close()
        server.close()
        acceptor.join(timeout=1.0)
        for ht in handler_threads:
            ht.join(timeout=1.0)
        for cs in client_sockets:
            try:
                cs.close()
            except OSError:
                pass


@pytest.mark.asyncio
@pytest.mark.parametrize("model", ["openai/gpt-oss-20b", "openai/gpt-oss-120b"])
async def test_gpt_oss_chat_sends_current_completion_limit_with_low_reasoning(monkeypatch, tmp_path, model):
    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")
    configure_synthetic_provider_env(monkeypatch, tmp_path)
    transport, send = _make_async_transport(_make_completion('{"status":"ok"}'))
    result = await ProviderGateway().execute_async(
        ProviderRequest(messages=_sample_messages("Reply in JSON."), model=model, scope="chat", max_tokens=256),
        transport_client=transport,
    )
    assert result.outcome == ProviderOutcome.SUCCEEDED
    send.assert_awaited_once()
    params = send.await_args.kwargs
    assert params.get("max_completion_tokens") == 256 and "max_tokens" not in params
    assert params["reasoning_effort"] == "low"
    assert params["response_format"] == {"type": "json_object"}


@pytest.mark.asyncio
@pytest.mark.parametrize("text,tool", [
    ("Who owes money", "get_patients_with_balance"),
    ("مين حاجز النهاردة", "get_appointments"),
    ("Who is booked today", "get_appointments"),
    ("الموظفين", "get_users_list"),
    ("List employees", "get_users_list"),
    ("معلومات العيادة", "get_clinic_info"),
    ("Clinic info", "get_clinic_info"),
])
async def test_quick_reads_only_choose_registered_read_tools(monkeypatch, text, tool):
    from backend.ai.tools.registry import tool_registry

    monkeypatch.setattr(knowledge_store, "search", lambda *args, **kwargs: [])
    agent = AIAgent()
    agent.client, send = _make_async_transport(RuntimeError("unavailable"))
    result = await agent.process(text, tenant_id=923, user_id=123)
    assert result["tool"] == tool
    assert not tool_registry.get_definition(tool).is_write
    assert result["_provider_dispatched"] is False
    send.assert_not_awaited()


@pytest.mark.asyncio
async def test_freeform_containing_shortcut_still_uses_provider(monkeypatch, tmp_path):
    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")
    monkeypatch.setattr(knowledge_store, "search", lambda *args, **kwargs: [])
    configure_synthetic_provider_env(monkeypatch, tmp_path)
    agent = AIAgent()
    agent.client, send = _make_async_transport(_make_completion('{"tool":"response","message":"synthetic"}'))
    result = await agent.process("مين عليه فلوس الشهر ده", tenant_id=925, user_id=123)
    send.assert_awaited_once()
    assert result["tool"] == "response"
    assert result["_provider_dispatched"] is True
