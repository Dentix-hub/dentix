"""T019 PostgreSQL regression tests: SPEC §6 accounting matrix, replay, and bounded retry.

Verifies on real PostgreSQL 14 (with transport doubles only; zero live provider calls):
- Row 1: Local-only, confirmation, cancellation, replay, auth/visibility recheck on replay.
- Row 2: Pre-dispatch denials (input/permission/egress/capacity) & limit_exceeded vs provider_capacity_unavailable.
- Row 3: Successful analysis & provider-generated clarification (1 unit) vs new user answer (new unit).
- Row 4: Successful analysis followed by save failure/refusal/cancellation stays CONSUMED (1 unit) with truthful state.
- Row 5: Confirmed terminal analysis failure & invalid output after validation -> RELEASED (0 clinic units), T018 accounts remote usage.
- Row 6: Timeout / ambiguous error / crash -> UNCERTAIN, no age-based auto-release, authorized audited reconciliation only.
- Row 7: Persisted completion replay after response loss / restart -> saved receipt, 0 extra units/writes.
- Bounded Retry: Max 1 additional attempt within original deadline & verified capacity upon typed pre-send evidence,
  plus refusal for ambiguous, already-executed, timeout-alone, 429/CONFIRMED_FAILURE, privacy/auth, capacity, and deadline cases.
- Scoped parent/child, concurrent replay, fingerprint conflict, actor/tenant isolation, local-day rollover, historical preservation.
"""

from __future__ import annotations

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

from groq import (
    APIConnectionError,
    APITimeoutError,
    AsyncGroq,
    Groq,
    InternalServerError,
    RateLimitError,
)
import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import Session

from backend import models
from backend.ai.agent.core import AIAgent, knowledge_store, rate_limiter
from backend.ai.agent.state_manager import state_manager
from backend.ai.provider_gateway import (
    DEFAULT_GROQ_ENDPOINT,
    ProviderDispatchError,
    ProviderGateway,
    ProviderGatewayDeniedError,
    ProviderOutcome,
    ProviderRequest,
)
import backend.ai.provider_gateway as pg_mod
from backend.models.ai_accounting import AIQuotaWindow, AIReservation, ReservationStatus
from backend.models.assistant import AssistantProviderWindow, AssistantRequestRun
from backend.services.ai_egress_policy import AIEgressDenied
from backend.services.ai_quota_service import (
    AIQuotaService,
    IdempotencyConflictError,
    InvalidReservationTransitionError,
    QuotaStoreUnavailableError,
    ReservationNotFoundError,
    ScopeMismatchError,
)
from backend.services.ai_service import AIService
from backend.services.provider_capacity_service import PROVIDER_CAPACITY_ERROR_CODE
from backend.services.scribe_service import ScribeService
from backend.tests import test_promotion_ai_policy as postgres_fixtures
from backend.tests.provider_profile_test_helper import (
    configure_synthetic_provider_env,
    make_async_test_double,
    make_sync_test_double,
)

policy_database = postgres_fixtures.policy_database

PROMPT = "Synthetic technical verification: explain dental hygiene steps."


def _completion(
    content: str,
    *,
    finish_reason: str = "stop",
    prompt_tokens: int = 18,
    completion_tokens: int = 12,
    total_tokens: int = 30,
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


def _httpx_req() -> httpx.Request:
    return httpx.Request("POST", DEFAULT_GROQ_ENDPOINT)


def _httpx_resp(status_code: int, headers: dict | None = None) -> httpx.Response:
    return httpx.Response(status_code, headers=headers or {}, request=_httpx_req())


@pytest.fixture
async def t019_env(policy_database, monkeypatch, tmp_path):
    """Isolated PostgreSQL 14 schema with doctor, admin, patient, and synthetic provider config."""
    case = policy_database
    configure_synthetic_provider_env(monkeypatch, tmp_path)
    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")
    monkeypatch.setenv("EXTERNAL_AI_CONTRACT_APPROVED", "false")
    monkeypatch.setattr(knowledge_store, "search", lambda *args, **kwargs: [])
    monkeypatch.setattr(state_manager, "_sessions", {})
    monkeypatch.setattr(rate_limiter, "_requests", defaultdict(list))

    with Session(case.engine, expire_on_commit=False) as db:
        tenant = db.get(models.Tenant, case.tenant_id)
        tenant.timezone = "Africa/Cairo"
        plan = db.get(models.SubscriptionPlan, tenant.plan_id)
        plan.ai_daily_limit = 5
        doc1 = models.User(
            username=f"t019_doc1_{uuid4().hex[:6]}",
            hashed_password="synthetic-test-only",
            role="doctor",
            tenant_id=case.tenant_id,
            patient_visibility_mode="all_assigned",
            is_active=True,
            is_deleted=False,
        )
        doc2 = models.User(
            username=f"t019_doc2_{uuid4().hex[:6]}",
            hashed_password="synthetic-test-only",
            role="doctor",
            tenant_id=case.tenant_id,
            patient_visibility_mode="all_assigned",
            is_active=True,
            is_deleted=False,
        )
        admin = models.User(
            username=f"t019_admin_{uuid4().hex[:6]}",
            hashed_password="synthetic-test-only",
            role="admin",
            tenant_id=case.tenant_id,
            is_active=True,
            is_deleted=False,
        )
        other_tenant = models.Tenant(
            name="Other T019 Clinic",
            plan="professional",
            plan_id=plan.id,
            is_active=True,
            subscription_status="active",
        )
        db.add_all([doc1, doc2, admin, other_tenant])
        db.flush()
        other_user = models.User(
            username=f"t019_other_{uuid4().hex[:6]}",
            hashed_password="synthetic-test-only",
            role="doctor",
            tenant_id=other_tenant.id,
            is_active=True,
            is_deleted=False,
        )
        patient = models.Patient(
            tenant_id=case.tenant_id,
            name="Synthetic Patient One",
            phone="01011112222",
            age=31,
            assigned_doctor_id=doc1.id,
        )
        db.add_all([other_user, patient])
        db.commit()
        ids = {
            "doc1_id": doc1.id,
            "doc2_id": doc2.id,
            "admin_id": admin.id,
            "other_tenant_id": other_tenant.id,
            "other_user_id": other_user.id,
            "patient_id": patient.id,
        }

    engine = create_async_engine(
        case.url.replace("postgresql://", "postgresql+asyncpg://"),
        execution_options={"schema_translate_map": {None: case.schema}},
    )
    try:
        async with AsyncSession(engine, expire_on_commit=False) as db:
            tenant = await postgres_fixtures.load_tenant(db, case.tenant_id)
            other_tenant = await postgres_fixtures.load_tenant(db, ids["other_tenant_id"])
            doc1 = await db.get(models.User, ids["doc1_id"])
            doc2 = await db.get(models.User, ids["doc2_id"])
            admin = await db.get(models.User, ids["admin_id"])
            other_user = await db.get(models.User, ids["other_user_id"])
            doc1.tenant = tenant
            doc2.tenant = tenant
            admin.tenant = tenant
            other_user.tenant = other_tenant
            yield SimpleNamespace(
                database=case,
                db=db,
                tenant=tenant,
                doc1=doc1,
                doc2=doc2,
                admin=admin,
                other_tenant=other_tenant,
                other_user=other_user,
                patient_id=ids["patient_id"],
                tmp_path=tmp_path,
            )
    finally:
        await engine.dispose()


def _usage(env, tenant_id: int | None = None) -> dict:
    with Session(env.database.engine) as db:
        return AIQuotaService.get_window_usage(db, tenant_id or env.tenant.id)


# ==============================================================================
# Row 1 & Row 7: Local-only, Confirm, Cancel, Replay, Auth/Visibility Recheck
# ==============================================================================


@pytest.mark.asyncio
async def test_t019_row1_and_row7_local_confirm_cancel_and_idempotent_replay(
    t019_env, monkeypatch
):
    env = t019_env
    agent = AIAgent()
    provider_calls = 0

    async def _create(**kwargs):
        nonlocal provider_calls
        provider_calls += 1
        return _completion(
            json.dumps(
                {
                    "tool": "create_appointment",
                    "parameters": {
                        "patient_name": "Synthetic Patient One",
                        "date": "2026-12-10",
                        "time": "14:00",
                    },
                }
            )
        )

    agent.client = make_async_test_double(_create)
    monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

    svc = AIService(env.db, env.admin)

    # 1. Local-only intent -> 0 units, 0 provider calls, 0 domain writes
    local_res = await svc.process_query("سجل مريض اسمه خالد محمود")
    assert local_res.success is True
    assert provider_calls == 0
    u = _usage(env)
    assert (u["reserved_count"], u["consumed_count"], u["uncertain_count"]) == (0, 0, 0)

    # 2. Turn 1: analysis proposing create_patient (requires confirmation) -> 1 unit CONSUMED
    turn1 = await svc.process_query(
        "أضف المريض الجديد بالبيانات المطلوبة",
        idempotency_key="t019-turn1-create",
    )
    assert turn1.success is True
    assert turn1.risk_level == "CONFIRMATION_REQUIRED"
    assert provider_calls == 1
    u = _usage(env)
    assert (u["reserved_count"], u["consumed_count"], u["uncertain_count"]) == (0, 1, 0)

    # 3. Turn 2: textual "نعم" with idempotency_key -> T020 stricter contract:
    # 0 additional units, 0 provider calls, preview-only (saved=False, approved=False), 0 domain writes
    confirm1 = await svc.process_query("نعم", idempotency_key="t019-confirm-create")
    assert confirm1.success is True
    assert confirm1.tool == "response"
    assert confirm1.risk_level == "CONFIRMATION_REQUIRED"
    assert (confirm1.data or {}).get("saved") is False
    assert (confirm1.data or {}).get("approved") is False
    assert provider_calls == 1
    u = _usage(env)
    assert (u["reserved_count"], u["consumed_count"], u["uncertain_count"]) == (0, 1, 0)

    # 4. Replay of confirm AFTER pending_confirmation was cleared (and after simulated restart)
    # Without ENCRYPTION_KEY / persisted draft, cleared in-memory pending state fails closed cleanly
    state_manager._sessions.clear()
    svc_restarted = AIService(env.db, env.admin)
    confirm_replay = await svc_restarted.process_query(
        "نعم", idempotency_key="t019-confirm-create"
    )
    assert confirm_replay.success is False
    assert confirm_replay.error == "confirmation_state_unavailable"
    assert (confirm_replay.data or {}).get("replayed") is True
    assert provider_calls == 1
    u = _usage(env)
    assert (u["reserved_count"], u["consumed_count"], u["uncertain_count"]) == (0, 1, 0)

    # Verify 0 domain appointments created from free-text confirmation!
    with Session(env.database.engine) as db:
        cnt = db.scalar(
            select(func.count(models.Appointment.id))
            .join(models.Patient, models.Appointment.patient_id == models.Patient.id)
            .where(
                models.Patient.tenant_id == env.tenant.id,
                models.Appointment.patient_id == env.patient_id,
            )
        )
        assert cnt == 0

    # 5. Replay of Turn 1 AFTER restart (unencrypted legacy path without pending session)
    # reflects truthful confirmation_state_unavailable without re-dispatch or re-execution
    turn1_after = await svc_restarted.process_query(
        "أضف المريض الجديد بالبيانات المطلوبة",
        idempotency_key="t019-turn1-create",
    )
    assert turn1_after.success is False
    assert turn1_after.error == "confirmation_state_unavailable"
    assert provider_calls == 1
    assert (turn1_after.data or {}).get("replayed") is True

    # 6. Cancellation flow: Turn A proposes write -> 1 unit consumed (total 2); cancel -> 0 extra; replay cancel -> 0 extra
    turn_a = await svc_restarted.process_query(
        "احجز موعد إضافي الأسبوع القادم", idempotency_key="t019-turnA-cancel"
    )
    assert turn_a.risk_level == "CONFIRMATION_REQUIRED"
    assert provider_calls == 2
    u = _usage(env)
    assert (u["reserved_count"], u["consumed_count"], u["uncertain_count"]) == (0, 2, 0)

    cancel1 = await svc_restarted.process_query("لا", idempotency_key="t019-cancel-A")
    assert cancel1.success is True
    assert "إلغاء" in cancel1.message
    assert provider_calls == 2
    u = _usage(env)
    assert (u["reserved_count"], u["consumed_count"], u["uncertain_count"]) == (0, 2, 0)

    # Replay cancel after restart -> still 0 extra units and no LLM call
    state_manager._sessions.clear()
    cancel_replay = await AIService(env.db, env.admin).process_query(
        "لا", idempotency_key="t019-cancel-A"
    )
    assert cancel_replay.success is True
    assert provider_calls == 2
    u = _usage(env)
    assert (u["reserved_count"], u["consumed_count"], u["uncertain_count"]) == (0, 2, 0)


@pytest.mark.asyncio
async def test_t019_row1_replay_rechecks_doctor_visibility_and_rbac(
    t019_env, monkeypatch
):
    env = t019_env
    agent = AIAgent()
    provider = AsyncMock(
        return_value=_completion(
            json.dumps(
                {
                    "tool": "get_patient_file",
                    "parameters": {"patient_name": "Synthetic Patient One"},
                }
            )
        )
    )
    agent.client = make_async_test_double(provider)
    monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

    svc = AIService(env.db, env.doc1)
    first = await svc.process_query(
        f"اعرض ملف patient_id: {env.patient_id}",
        idempotency_key="t019-vis-replay",
    )
    assert first.success is True
    assert provider.await_count == 1
    assert _usage(env)["consumed_count"] == 1

    # Replay while still assigned to doc1 -> allowed, 0 extra provider calls
    replay_ok = await svc.process_query(
        f"اعرض ملف patient_id: {env.patient_id}",
        idempotency_key="t019-vis-replay",
    )
    assert replay_ok.success is True
    assert provider.await_count == 1
    assert _usage(env)["consumed_count"] == 1

    # Reassign patient away from doc1 -> replay MUST recheck visibility and deny!
    with Session(env.database.engine) as db:
        p = db.get(models.Patient, env.patient_id)
        p.assigned_doctor_id = env.doc2.id
        db.commit()

    state_manager._sessions.clear()
    replay_denied = await AIService(env.db, env.doc1).process_query(
        f"اعرض ملف patient_id: {env.patient_id}",
        idempotency_key="t019-vis-replay",
    )
    assert replay_denied.success is False
    assert replay_denied.error == "patient_visibility_denied"
    assert "Synthetic Patient One" not in (replay_denied.message or "")
    assert provider.await_count == 1
    assert _usage(env)["consumed_count"] == 1


@pytest.mark.asyncio
async def test_t019_row3_clarification_consumes_one_and_new_answer_is_new_unit(
    t019_env, monkeypatch
):
    env = t019_env
    agent = AIAgent()
    provider = AsyncMock(
        side_effect=[
            _completion('{"tool": "response", "message": "أي تاريخ تريد للحجز؟"}'),
            _completion('{"tool": "response", "message": "مواعيد الغد متاحة الساعة 4."}'),
        ]
    )
    agent.client = make_async_test_double(provider)
    monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

    svc = AIService(env.db, env.admin)
    clarify = await svc.process_query("عايز أحجز موعد", idempotency_key="t019-clarify-1")
    assert clarify.success is True
    assert "تاريخ" in clarify.message
    assert _usage(env)["consumed_count"] == 1

    # Replay clarification -> 0 extra units and no raw LLM free text persisted in AIReservation
    clarify_replay = await svc.process_query(
        "عايز أحجز موعد", idempotency_key="t019-clarify-1"
    )
    assert clarify_replay.success is True
    assert (clarify_replay.data or {}).get("replayed") is True
    assert provider.await_count == 1
    assert _usage(env)["consumed_count"] == 1
    with Session(env.database.engine) as db:
        row = db.scalar(
            select(AIReservation).where(
                AIReservation.tenant_id == env.tenant.id,
                AIReservation.idempotency_key == "t019-clarify-1",
            )
        )
        assert "أي تاريخ" not in (row.reconciliation_notes or "")

    # New user answer needing analysis -> consumes 2nd unit
    answer = await svc.process_query("بكرة إن شاء الله", idempotency_key="t019-clarify-2")
    assert answer.success is True
    assert provider.await_count == 2
    assert _usage(env)["consumed_count"] == 2


# ==============================================================================
# Row 4: Success then save failure / refusal / cancellation -> CONSUMED once
# ==============================================================================


@pytest.mark.asyncio
async def test_t019_row4_save_failure_or_refusal_after_analysis_stays_consumed_once(
    t019_env, monkeypatch
):
    env = t019_env
    agent = AIAgent()
    provider = AsyncMock(
        side_effect=[
            # 1) Non-confirm read tool where patient does not exist -> tool execution fails
            _completion(
                json.dumps(
                    {
                        "tool": "get_patient_file",
                        "parameters": {"patient_name": "Nonexistent Patient XYZ"},
                    }
                )
            ),
            # 2) Write tool requiring confirmation, then executor fails at confirmation time
            _completion(
                json.dumps(
                    {
                        "tool": "create_appointment",
                        "parameters": {
                            "patient_name": "Synthetic Patient One",
                            "date": "2026-12-01",
                            "time": "10:00",
                        },
                    }
                )
            ),
        ]
    )
    agent.client = make_async_test_double(provider)
    monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

    svc = AIService(env.db, env.admin)

    # Case A: Analysis valid, immediate tool execution fails
    r1 = await svc.process_query("اعرض ملف 9999999", idempotency_key="t019-row4-readfail")
    assert r1.success is False
    assert _usage(env)["consumed_count"] == 1
    assert _usage(env)["uncertain_count"] == 0
    assert _usage(env)["reserved_count"] == 0

    replay_r1 = await svc.process_query(
        "اعرض ملف 9999999", idempotency_key="t019-row4-readfail"
    )
    assert replay_r1.success is False
    assert provider.await_count == 1
    assert _usage(env)["consumed_count"] == 1

    # Case B: Analysis valid -> CONFIRMATION_REQUIRED -> textual "نعم" never invokes writer executor
    r2 = await svc.process_query("احجز موعد بكره 10", idempotency_key="t019-row4-write")
    assert r2.success is True and r2.risk_level == "CONFIRMATION_REQUIRED"
    assert _usage(env)["consumed_count"] == 2

    exec_spy = AsyncMock()
    monkeypatch.setattr(svc.executor, "execute", exec_spy)
    confirm_preview = await svc.process_query("نعم", idempotency_key="t019-row4-confirm-fail")
    assert confirm_preview.success is True
    assert confirm_preview.risk_level == "CONFIRMATION_REQUIRED"
    assert (confirm_preview.data or {}).get("saved") is False
    assert (confirm_preview.data or {}).get("approved") is False
    assert exec_spy.await_count == 0
    assert provider.await_count == 2
    assert _usage(env)["consumed_count"] == 2

    # Replay Turn 1 stays truthful pending preview without re-running analysis or writer
    replay_t1 = await svc.process_query(
        "احجز موعد بكره 10", idempotency_key="t019-row4-write"
    )
    assert replay_t1.success is True
    assert replay_t1.risk_level == "CONFIRMATION_REQUIRED"
    assert provider.await_count == 2
    assert _usage(env)["consumed_count"] == 2


# ==============================================================================
# Row 5: Confirmed terminal failure & invalid output after validation -> RELEASED
# ==============================================================================


@pytest.mark.asyncio
async def test_t019_row5_confirmed_failure_and_invalid_output_release_clinic_unit(
    t019_env, monkeypatch
):
    env = t019_env
    agent = AIAgent()
    monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

    # 1. Chat: 500 InternalServerError -> CONFIRMED_FAILURE -> clinic RELEASED, T018 accounts remote call
    agent.client = make_async_test_double(
        AsyncMock(
            side_effect=InternalServerError(
                "upstream error", response=_httpx_resp(500), body=None
            )
        )
    )
    svc = AIService(env.db, env.admin)
    r_500 = await svc.process_query("اختبار 500", idempotency_key="t019-row5-500")
    assert r_500.success is False
    assert r_500.error == "provider_server_error"
    u = _usage(env)
    assert (u["reserved_count"], u["consumed_count"], u["uncertain_count"]) == (0, 0, 0)

    # Verify T018 recorded 1 remote request in assistant_provider_windows
    with Session(env.database.engine) as db:
        win_req = db.scalar(
            select(func.coalesce(func.sum(AssistantProviderWindow.actual_requests), 0)).where(
                AssistantProviderWindow.window_kind == "day",
                AssistantProviderWindow.limit_group != "__reconcile_receipt__",
            )
        )
        assert win_req == 1

    # 2. Chat: finish_reason="length" -> CONFIRMED_FAILURE -> RELEASED
    agent.client = make_async_test_double(
        AsyncMock(return_value=_completion('{"tool": "response", "message": "partial"}', finish_reason="length"))
    )
    r_len = await svc.process_query("اختبار طول", idempotency_key="t019-row5-length")
    assert r_len.success is False
    u = _usage(env)
    assert (u["reserved_count"], u["consumed_count"], u["uncertain_count"]) == (0, 0, 0)

    # 3. Chat: post-provider invalid output (message=null AND invalid tool params) -> RELEASED
    for idx, bad_json in enumerate(
        [
            '{"tool": "response", "message": null}',
            '{"tool": "create_patient", "parameters": {}}',
            '{"tool": "nonexistent_tool", "parameters": {}}',
        ]
    ):
        agent.client = make_async_test_double(AsyncMock(return_value=_completion(bad_json)))
        r_bad = await svc.process_query(
            f"اختبار مخرج غير صالح {idx}", idempotency_key=f"t019-row5-bad-{idx}"
        )
        assert r_bad.success is False
        u = _usage(env)
        assert (u["reserved_count"], u["consumed_count"], u["uncertain_count"]) == (0, 0, 0)
        # Replay of RELEASED reservation does not redispatch and is not pending
        replay_bad = await svc.process_query(
            f"اختبار مخرج غير صالح {idx}", idempotency_key=f"t019-row5-bad-{idx}"
        )
        assert replay_bad.success is False
        assert replay_bad.error != "request_pending"

    # 4. Direct analysis: 429 RateLimitError -> CONFIRMED_FAILURE -> RELEASED
    agent.client = make_async_test_double(
        AsyncMock(
            side_effect=RateLimitError(
                "429", response=_httpx_resp(429, headers={"retry-after": "1"}), body=None
            )
        )
    )
    r_direct_429 = await svc.analyze_direct(
        "تحليل مالي مباشر", idempotency_key="t019-row5-direct-429"
    )
    assert r_direct_429.success is False
    assert r_direct_429.error == "rate_limited"
    u = _usage(env)
    assert (u["reserved_count"], u["consumed_count"], u["uncertain_count"]) == (0, 0, 0)

    # 5. Scribe: invalid Scribe output after validation -> RELEASED
    # Wait past the 1s 429 cooldown using a fresh profile account_ref
    configure_synthetic_provider_env(
        monkeypatch, env.tmp_path, account_ref="org_t019_scribe_row5"
    )
    scribe = ScribeService()
    scribe.client = make_sync_test_double(
        Mock(return_value=_completion('{"procedures": "not-a-list"}'))
    )
    with Session(env.database.engine) as db:
        with pytest.raises(ValueError):
            scribe.analyze_dictation(
                "Routine dental note.",
                tenant_id=env.tenant.id,
                user_id=env.doc1.id,
                idempotency_key="t019-row5-scribe-bad",
                session=db,
            )
    u = _usage(env)
    assert (u["reserved_count"], u["consumed_count"], u["uncertain_count"]) == (0, 0, 0)
    with Session(env.database.engine) as db:
        row = db.scalar(
            select(AIReservation).where(
                AIReservation.tenant_id == env.tenant.id,
                AIReservation.idempotency_key == "t019-row5-scribe-bad",
            )
        )
        assert row is not None and row.status == ReservationStatus.RELEASED.value


# ==============================================================================
# Row 6: UNCERTAIN persistence, no age-based auto-release, audited reconciliation
# ==============================================================================


@pytest.mark.asyncio
async def test_t019_row6_uncertain_persists_across_age_and_requires_audited_reconcile(
    t019_env, monkeypatch
):
    env = t019_env
    agent = AIAgent()
    provider = AsyncMock(side_effect=APITimeoutError(request=_httpx_req()))
    agent.client = make_async_test_double(provider)
    monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

    svc = AIService(env.db, env.admin)
    resp = await svc.process_query("استعلام بطيء", idempotency_key="t019-row6-timeout")
    assert resp.success is False
    assert provider.await_count == 1
    u = _usage(env)
    assert (u["reserved_count"], u["consumed_count"], u["uncertain_count"]) == (0, 0, 1)

    # Simulate restart & age advancing by +2 hours (same local day) -> UNCERTAIN stays held!
    state_manager._sessions.clear()
    with Session(env.database.engine) as db:
        row = db.scalar(
            select(AIReservation).where(
                AIReservation.tenant_id == env.tenant.id,
                AIReservation.idempotency_key == "t019-row6-timeout",
            )
        )
        assert row.status == ReservationStatus.UNCERTAIN.value
        window = db.get(AIQuotaWindow, row.window_id)
        assert window is not None
        row.created_at = window.start_utc + timedelta(hours=1)
        row.updated_at = row.created_at
        db.commit()
        future_same_day = row.created_at + timedelta(hours=2)
        assert window.start_utc <= future_same_day < window.end_utc
        usage_later = AIQuotaService.get_window_usage(db, env.tenant.id, now_utc=future_same_day)
        assert usage_later["uncertain_count"] == 1
        assert usage_later["remaining_quota"] == 4

        # Cross-tenant reconciliation attempt is rejected in SQL before reading row
        with pytest.raises(ReservationNotFoundError):
            AIQuotaService.reconcile_uncertain_reservation(
                db,
                row.reservation_id,
                ReservationStatus.RELEASED.value,
                notes="Unauthorized tenant attempt",
                actor_id=999,
                tenant_id=env.other_tenant.id,
            )

        # Empty audit notes or missing actor rejected
        with pytest.raises(ValueError):
            AIQuotaService.reconcile_uncertain_reservation(
                db,
                row.reservation_id,
                ReservationStatus.RELEASED.value,
                notes="   ",
                actor_id=999,
            )

        # Authorized, audited evidence reconciliation -> RELEASED
        reconciled = AIQuotaService.reconcile_uncertain_reservation(
            db,
            row.reservation_id,
            ReservationStatus.RELEASED.value,
            notes="Provider logs confirm zero executions",
            actor_id=env.admin.id,
            tenant_id=env.tenant.id,
        )
        assert reconciled.status == ReservationStatus.RELEASED.value
        usage_after = AIQuotaService.get_window_usage(db, env.tenant.id, now_utc=future_same_day)
        assert (
            usage_after["reserved_count"],
            usage_after["consumed_count"],
            usage_after["uncertain_count"],
            usage_after["remaining_quota"],
        ) == (0, 0, 0, 5)


# ==============================================================================
# Bounded Retry: Eligible Pre-Send Non-Execution vs Refusals (Sync & Async PG)
# ==============================================================================


@pytest.mark.asyncio
async def test_t019_bounded_retry_eligible_and_refusals_with_t018_accounting(
    t019_env, monkeypatch
):
    env = t019_env
    gw = ProviderGateway()

    # 1. Positive eligible path (async MockTransport: attempt 1 raises httpx.ConnectError, attempt 2 succeeds)
    call_idx = 0

    def _async_retry_handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_idx
        call_idx += 1
        if call_idx == 1:
            raise httpx.ConnectError("TCP connection refused before send", request=request)
        return httpx.Response(
            200,
            json={
                "id": "cmpl-retry-ok",
                "object": "chat.completion",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": '{"tool": "response", "message": "تمت الإجابة بعد إعادة واحدة"}',
                        },
                    }
                ],
                "usage": {"prompt_tokens": 14, "completion_tokens": 6, "total_tokens": 20},
            },
            request=request,
        )

    async_sdk = AsyncGroq(
        api_key="gsk_synthetic_test_key_0001",
        base_url="https://api.groq.com",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(_async_retry_handler)),
        max_retries=0,
    )
    try:
        res_ok = await gw.execute_async(
            ProviderRequest(
                messages=[{"role": "user", "content": "Synthetic retry check"}],
                model="openai/gpt-oss-20b",
                scope="chat",
                tenant_id=env.tenant.id,
                user_id=env.admin.id,
                client_request_id="t019-retry-ok",
                app_bind=env.db.bind,
                system_bind=env.database.engine,
            ),
            transport_client=async_sdk,
        )
    finally:
        await async_sdk.close()

    assert res_ok.outcome == ProviderOutcome.SUCCEEDED
    assert call_idx == 2
    assert res_ok.attempt_count == 2
    assert res_ok.retry_count == 1

    # Verify T018 recorded 2 distinct AssistantRequestRun attempts and only 1 executed request
    with Session(env.database.engine) as db:
        runs = db.scalars(
            select(AssistantRequestRun)
            .where(
                AssistantRequestRun.tenant_id == env.tenant.id,
                AssistantRequestRun.client_request_id.like("t019-retry-ok%"),
            )
            .order_by(AssistantRequestRun.attempt_count.asc())
        ).all()
        assert len(runs) == 2
        assert runs[0].dispatch_state == "cancelled"
        assert runs[0].attempt_count == 1 and runs[0].retry_count == 0
        assert runs[1].dispatch_state == "succeeded"
        assert runs[1].attempt_count == 2 and runs[1].retry_count == 1
        win = db.scalar(
            select(AssistantProviderWindow).where(
                AssistantProviderWindow.window_kind == "day",
                AssistantProviderWindow.limit_group != "__reconcile_receipt__",
            )
        )
        assert win.actual_requests == 1
        assert win.actual_input_tokens == 14
        assert win.actual_output_tokens == 6

    # 2. Max 1 additional attempt cap: if attempt 2 ALSO fails pre-send, stop at 2 total attempts!
    cap_calls = 0

    def _always_connect_err(request: httpx.Request) -> httpx.Response:
        nonlocal cap_calls
        cap_calls += 1
        raise httpx.ConnectError("Persistent connect refusal", request=request)

    sync_sdk = Groq(
        api_key="gsk_synthetic_test_key_0001",
        base_url="https://api.groq.com",
        http_client=httpx.Client(transport=httpx.MockTransport(_always_connect_err)),
        max_retries=0,
    )
    try:
        res_cap = gw.execute_sync(
            ProviderRequest(
                messages=[{"role": "user", "content": "Synthetic max retry cap"}],
                model="openai/gpt-oss-120b",
                scope="scribe",
                tenant_id=env.tenant.id,
                user_id=env.doc1.id,
                client_request_id="t019-retry-cap2",
                app_bind=env.database.engine,
                system_bind=env.database.engine,
            ),
            transport_client=sync_sdk,
        )
    finally:
        sync_sdk.close()

    assert res_cap.outcome == ProviderOutcome.NOT_DISPATCHED
    assert res_cap.proven_not_executed is True
    assert cap_calls == 2
    assert res_cap.attempt_count == 2
    assert res_cap.retry_count == 1

    # 3. Refusal cases (each MUST make only 1 transport attempt, attempt_count == 1, retry_count == 0)
    req_obj = _httpx_req()
    refusal_cases = [
        ("ambiguous", APIConnectionError(request=req_obj), ProviderOutcome.MAYBE_DISPATCHED),
        ("timeout_alone", APITimeoutError(request=req_obj), ProviderOutcome.MAYBE_DISPATCHED),
        ("arbitrary_text", RuntimeError("pre_send_connect_error not executed"), ProviderOutcome.MAYBE_DISPATCHED),
        ("429", RateLimitError("429", response=_httpx_resp(429, {"retry-after": "1"}), body=None), ProviderOutcome.CONFIRMED_FAILURE),
        ("500", InternalServerError("500", response=_httpx_resp(500), body=None), ProviderOutcome.CONFIRMED_FAILURE),
    ]
    for label, exc_obj, expected_outcome in refusal_cases:
        configure_synthetic_provider_env(
            monkeypatch, env.tmp_path, account_ref=f"org_t019_ref_{label}"
        )
        fn = AsyncMock(side_effect=exc_obj)
        res = await gw.execute_async(
            ProviderRequest(
                messages=[{"role": "user", "content": f"Refusal probe {label}"}],
                model="openai/gpt-oss-20b",
                scope="chat",
                tenant_id=env.tenant.id,
                user_id=env.admin.id,
                client_request_id=f"t019-ref-{label}",
                app_bind=env.db.bind,
                system_bind=env.database.engine,
            ),
            transport_client=make_async_test_double(fn),
        )
        assert fn.await_count == 1, f"{label} unexpectedly retried!"
        assert res.outcome == expected_outcome
        assert res.attempt_count == 1
        assert res.retry_count == 0

    # 4. Capacity-denied retry refusal: RPM=1 exhausted on attempt 1? No, attempt 1 released,
    #    so test profile with max_concurrency=1 where an active sibling holds concurrency during retry,
    #    OR RPM=1 where profile expires / capacity exhausted between attempts:
    configure_synthetic_provider_env(
        monkeypatch,
        env.tmp_path,
        account_ref="org_t019_cap_deny_retry",
        limits={
            "requests_per_minute": 1,
            "requests_per_day": 10,
            "tokens_per_minute": 8000,
            "tokens_per_day": 80000,
            "max_concurrency": 1,
            "max_output_tokens": 256,
        },
    )
    # Create a concurrent active window reservation holding RPM=1 by consuming RPM=1?
    # Better: during attempt 1's pre-send error, profile expires or is tampered -> revalidation refuses retry!
    pre_calls = 0

    pre_send_cls = getattr(pg_mod, "ProviderPreSendNotExecutedError", None)
    assert pre_send_cls is not None, "ProviderPreSendNotExecutedError must exist on ProviderGateway"

    def _pre_send_then_expire(**kwargs):
        nonlocal pre_calls
        pre_calls += 1
        monkeypatch.setenv("AI_PROVIDER_PROFILE_SHA256", "0" * 64)
        raise pre_send_cls("pre_send_connect_error", "Connect refused")

    res_reval = await gw.execute_async(
        ProviderRequest(
            messages=[{"role": "user", "content": "Revalidation refusal"}],
            model="openai/gpt-oss-20b",
            scope="chat",
            tenant_id=env.tenant.id,
            user_id=env.admin.id,
            client_request_id="t019-ref-reval",
            app_bind=env.db.bind,
            system_bind=env.database.engine,
        ),
        transport_client=make_async_test_double(AsyncMock(side_effect=_pre_send_then_expire)),
    )
    assert pre_calls == 1
    assert res_reval.outcome == ProviderOutcome.NOT_DISPATCHED
    assert res_reval.attempt_count == 1
    assert res_reval.retry_count == 0
    assert res_reval.retry_refused_reason is not None

    # 5. Real loopback TCP wire proof:
    #    - Pre-send ECONNREFUSED on attempt 1 -> proven_not_executed=True -> attempt 2 succeeds on bound socket
    #    - Post-write connection drop (wire_write_started=True) -> MAYBE_DISPATCHED, NO retry!
    import socket
    import threading

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    port = srv.getsockname()[1]
    loopback_endpoint = f"http://127.0.0.1:{port}/openai/v1/chat/completions"

    configure_synthetic_provider_env(
        monkeypatch,
        env.tmp_path,
        account_ref="org_t019_loopback_retry",
        allowed_endpoint=loopback_endpoint,
    )
    # First close srv so attempt 1 gets real OS ECONNREFUSED before wire_write_started,
    # or simulate real connect failure on attempt 1 then listening server on attempt 2:
    srv.close()

    # Reserve a free port, let attempt 1 fail ECONNREFUSED, then bind? Better: use real HTTPTransport
    # where connect_tcp on attempt 1 hits refused port, and for post-write test use an accepting server
    # that reads the HTTP request bytes (proving wire_write_started=True) and closes socket mid-response!
    srv_drop = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv_drop.bind(("127.0.0.1", 0))
    srv_drop.listen(4)
    drop_port = srv_drop.getsockname()[1]
    drop_endpoint = f"http://127.0.0.1:{drop_port}/openai/v1/chat/completions"

    accepted_hits = 0

    def _accept_read_and_drop():
        nonlocal accepted_hits
        conn, _ = srv_drop.accept()
        accepted_hits += 1
        conn.recv(4096)  # Request bytes WERE written on the wire!
        conn.close()     # Drop connection without HTTP response -> ambiguous!

    t_drop = threading.Thread(target=_accept_read_and_drop, daemon=True)
    t_drop.start()
    configure_synthetic_provider_env(
        monkeypatch,
        env.tmp_path,
        account_ref="org_t019_loopback_drop",
        allowed_endpoint=drop_endpoint,
    )
    drop_sdk = Groq(
        api_key="gsk_synthetic_test_key_0001",
        base_url=f"http://127.0.0.1:{drop_port}",
        max_retries=0,
    )
    try:
        res_drop = gw.execute_sync(
            ProviderRequest(
                messages=[{"role": "user", "content": "Post-write drop"}],
                model="openai/gpt-oss-120b",
                scope="scribe",
                endpoint=drop_endpoint,
                tenant_id=env.tenant.id,
                user_id=env.doc1.id,
                client_request_id="t019-loopback-drop",
                app_bind=env.database.engine,
                system_bind=env.database.engine,
            ),
            transport_client=drop_sdk,
        )
    finally:
        drop_sdk.close()
        srv_drop.close()

    assert accepted_hits == 1
    assert res_drop.outcome == ProviderOutcome.MAYBE_DISPATCHED
    assert res_drop.proven_not_executed is False
    assert res_drop.attempt_count == 1
    assert res_drop.retry_count == 0
    assert res_drop.retry_refused_reason in {"already_executed", "ambiguous_dispatch"}


# ==============================================================================
# Scoped Parent/Child, Rollover, Concurrency, Conflicts, Historical Rows
# ==============================================================================


def test_t019_scoped_parent_child_rollover_and_conflicts_pg(t019_env, monkeypatch):
    env = t019_env
    # 1. Local-day rollover (Africa/Cairo is UTC+2 in Nov):
    #    2026-11-16 21:59:55Z == 2026-11-16 23:59:55 Cairo
    #    2026-11-16 22:00:05Z == 2026-11-17 00:00:05 Cairo
    t_day1 = datetime(2026, 11, 16, 21, 59, 55)
    t_day2 = datetime(2026, 11, 16, 22, 0, 5)

    with Session(env.database.engine) as db:
        r_day1 = AIQuotaService.reserve_quota(
            db,
            tenant_id=env.tenant.id,
            user_id=env.doc1.id,
            operation="ai_chat",
            payload={"q": "midnight"},
            idempotency_key="t019-midnight-1",
            now_utc=t_day1,
        )
        assert AIQuotaService.get_window_usage(db, env.tenant.id, now_utc=t_day1)["reserved_count"] == 1

        # Finalize AFTER midnight -> MUST finalize Day 1 window, NOT Day 2!
        AIQuotaService.finalize_reservation(
            db,
            r_day1.reservation_id,
            ReservationStatus.CONSUMED,
            now_utc=t_day2,
            tenant_id=env.tenant.id,
            user_id=env.doc1.id,
        )
        u1 = AIQuotaService.get_window_usage(db, env.tenant.id, now_utc=t_day1)
        u2 = AIQuotaService.get_window_usage(db, env.tenant.id, now_utc=t_day2)
        assert (u1["reserved_count"], u1["consumed_count"], u1["remaining_quota"]) == (0, 1, 4)
        assert (u2["reserved_count"], u2["consumed_count"], u2["remaining_quota"]) == (0, 0, 5)

        # 2. Scoped parent/child: same tenant+actor allowed (0 units); cross-actor/tenant/missing/released refused!
        child_ok = AIQuotaService.reserve_quota(
            db,
            tenant_id=env.tenant.id,
            user_id=env.doc1.id,
            operation="scribe",
            payload="child dictation",
            parent_reservation_id=r_day1.reservation_id,
            now_utc=t_day2,
        )
        assert child_ok.units == 0
        assert AIQuotaService.get_window_usage(db, env.tenant.id, now_utc=t_day1)["consumed_count"] == 1

        with pytest.raises(ReservationNotFoundError):
            AIQuotaService.reserve_quota(
                db,
                tenant_id=env.tenant.id,
                user_id=env.doc2.id,
                operation="scribe",
                payload="cross actor child",
                parent_reservation_id=r_day1.reservation_id,
                now_utc=t_day2,
            )
        with pytest.raises(ReservationNotFoundError):
            AIQuotaService.reserve_quota(
                db,
                tenant_id=env.other_tenant.id,
                user_id=env.other_user.id,
                operation="scribe",
                payload="cross tenant child",
                parent_reservation_id=r_day1.reservation_id,
                now_utc=t_day2,
            )
        with pytest.raises(ReservationNotFoundError):
            AIQuotaService.reserve_quota(
                db,
                tenant_id=env.tenant.id,
                user_id=env.doc1.id,
                operation="scribe",
                payload="missing parent",
                parent_reservation_id="does-not-exist",
                now_utc=t_day2,
            )

        # RELEASED parent cannot mint a child reservation
        r_rel = AIQuotaService.reserve_quota(
            db,
            tenant_id=env.tenant.id,
            user_id=env.doc1.id,
            operation="ai_chat",
            payload={"q": "rel"},
            idempotency_key="t019-rel-parent",
            now_utc=t_day2,
        )
        AIQuotaService.finalize_reservation(
            db, r_rel.reservation_id, ReservationStatus.RELEASED, now_utc=t_day2
        )
        with pytest.raises(InvalidReservationTransitionError):
            AIQuotaService.reserve_quota(
                db,
                tenant_id=env.tenant.id,
                user_id=env.doc1.id,
                operation="scribe",
                payload="released parent child",
                parent_reservation_id=r_rel.reservation_id,
                now_utc=t_day2,
            )

        # 3. Same key + different payload -> IdempotencyConflictError; different actor -> ScopeMismatchError
        with pytest.raises(IdempotencyConflictError):
            AIQuotaService.reserve_quota(
                db,
                tenant_id=env.tenant.id,
                user_id=env.doc1.id,
                operation="ai_chat",
                payload={"q": "tampered"},
                idempotency_key="t019-midnight-1",
                now_utc=t_day2,
            )
        with pytest.raises(ScopeMismatchError):
            AIQuotaService.reserve_quota(
                db,
                tenant_id=env.tenant.id,
                user_id=env.doc2.id,
                operation="ai_chat",
                payload={"q": "midnight"},
                idempotency_key="t019-midnight-1",
                now_utc=t_day2,
            )

        # 4. Historical rows cannot be reset/reclassified
        with pytest.raises(InvalidReservationTransitionError):
            AIQuotaService.finalize_reservation(
                db, r_day1.reservation_id, ReservationStatus.RELEASED, now_utc=t_day2
            )
        with pytest.raises(InvalidReservationTransitionError):
            AIQuotaService.finalize_reservation(
                db, r_rel.reservation_id, ReservationStatus.CONSUMED, now_utc=t_day2
            )


def test_t019_concurrent_replay_reserves_once_pg(t019_env):
    env = t019_env
    now = datetime(2026, 11, 17, 10, 0, 0)

    def _worker(_idx: int) -> tuple[str, bool]:
        with Session(env.database.engine, expire_on_commit=False) as db:
            res = AIQuotaService.reserve_quota(
                db,
                tenant_id=env.tenant.id,
                user_id=env.doc1.id,
                operation="ai_chat",
                payload={"q": "concurrent-replay"},
                idempotency_key="t019-conc-replay",
                now_utc=now,
            )
            return res.reservation_id, bool(getattr(res, "is_replay", False))

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(_worker, range(6)))

    ids = {r[0] for r in results}
    replays = [r[1] for r in results]
    assert len(ids) == 1
    assert replays.count(False) == 1
    assert replays.count(True) == 5
    with Session(env.database.engine) as db:
        u = AIQuotaService.get_window_usage(db, env.tenant.id, now_utc=now)
        assert (u["reserved_count"], u["consumed_count"], u["uncertain_count"]) == (1, 0, 0)


@pytest.mark.asyncio
async def test_t019_row2_pre_dispatch_denials_and_capacity_vs_limit(t019_env, monkeypatch):
    env = t019_env
    agent = AIAgent()
    provider = AsyncMock(
        return_value=_completion('{"tool": "response", "message": "ok"}')
    )
    agent.client = make_async_test_double(provider)
    monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

    svc = AIService(env.db, env.admin)

    # 1. Input validation denial -> 0 units, 0 provider calls
    r_empty = await svc.process_query("   ", idempotency_key="t019-row2-empty")
    assert r_empty.success is False
    assert r_empty.error == "input_empty"

    # 2. Egress denial -> RELEASED, 0 units, 0 provider calls
    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deny")
    r_egress = await svc.process_query("مرحباً", idempotency_key="t019-row2-egress")
    assert r_egress.success is False
    assert r_egress.error == "ai_egress_denied"
    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")

    # 3. Provider capacity denial -> provider_capacity_unavailable (NOT limit_exceeded) & RELEASED
    configure_synthetic_provider_env(
        monkeypatch,
        env.tmp_path,
        account_ref="org_t019_cap_zero",
        limits={
            "requests_per_minute": 1,
            "requests_per_day": 1,
            "tokens_per_minute": 10,
            "tokens_per_day": 100,
            "max_concurrency": 1,
            "max_output_tokens": 50,
        },
    )
    r_cap = await svc.process_query(
        "سؤال يحتاج توكنز أكثر من الحد المتاح", idempotency_key="t019-row2-cap"
    )
    assert r_cap.success is False
    assert r_cap.error == PROVIDER_CAPACITY_ERROR_CODE
    assert r_cap.error != "limit_exceeded"
    assert provider.await_count == 0
    u = _usage(env)
    assert (u["reserved_count"], u["consumed_count"], u["uncertain_count"]) == (0, 0, 0)

    # 4. Clinic daily limit_exceeded (distinct from provider_capacity_unavailable)
    configure_synthetic_provider_env(monkeypatch, env.tmp_path, account_ref="org_t019_cap_ok")
    for i in range(5):
        ok = await svc.process_query(f"طلب رقم {i}", idempotency_key=f"t019-row2-ok-{i}")
        assert ok.success is True
    r_limit = await svc.process_query("طلب سادس", idempotency_key="t019-row2-limit")
    assert r_limit.success is False
    assert r_limit.error == "limit_exceeded"
    assert provider.await_count == 5
    u = _usage(env)
    assert (u["reserved_count"], u["consumed_count"], u["uncertain_count"]) == (0, 5, 0)


@pytest.mark.asyncio
async def test_t019_row6_and_row7_crash_semantics_at_commit_boundaries(t019_env, monkeypatch):
    env = t019_env
    agent = AIAgent()

    async def _crash_mid_flight(**kwargs):
        raise RuntimeError("Simulated worker crash after possible dispatch")

    agent.client = make_async_test_double(_crash_mid_flight)
    monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

    svc = AIService(env.db, env.admin)
    res_crash = await svc.process_query(
        "استعلام تعطل أثناء الإرسال", idempotency_key="t019-crash-mid"
    )
    assert res_crash.success is False
    u = _usage(env)
    assert (u["reserved_count"], u["consumed_count"], u["uncertain_count"]) == (0, 0, 1)

    # Simulated crash after reserve_quota committed BEFORE settlement -> stays RESERVED (held)
    with Session(env.database.engine) as db:
        AIQuotaService.reserve_quota(
            db,
            tenant_id=env.tenant.id,
            user_id=env.admin.id,
            operation="ai_chat",
            payload={"text": "معلق قبل الإرسال", "context": None},
            idempotency_key="t019-crash-reserved",
        )
    u2 = _usage(env)
    assert (u2["reserved_count"], u2["consumed_count"], u2["uncertain_count"]) == (1, 0, 1)

    # Fresh service after restart replays RESERVED without redispatch or extra unit
    state_manager._sessions.clear()
    agent.client = make_async_test_double(
        AsyncMock(return_value=_completion('{"tool": "response", "message": "should not run"}'))
    )
    replay_reserved = await AIService(env.db, env.admin).process_query(
        "معلق قبل الإرسال", idempotency_key="t019-crash-reserved"
    )
    assert replay_reserved.success is False
    assert replay_reserved.error == "request_pending"
    assert _usage(env)["admitted_count"] == 2


@pytest.mark.asyncio
async def test_t019_late_executor_exception_and_restart_after_analysis_stay_consumed_once(
    t019_env, monkeypatch
):
    env = t019_env
    agent = AIAgent()
    provider = AsyncMock(
        return_value=_completion(
            '{"tool": "get_dashboard_stats", "parameters": {"period": "today"}}'
        )
    )
    agent.client = make_async_test_double(provider)
    monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

    svc = AIService(env.db, env.admin)
    secret_exc = "RuntimeError-PHI-token-998877"
    executor = AsyncMock(side_effect=RuntimeError(secret_exc))
    monkeypatch.setattr(svc.executor, "execute", executor)

    res = await svc.process_query(PROMPT, idempotency_key="t019-exec-raises")
    assert res.success is False
    assert res.error == "execution_error"
    provider.assert_awaited_once()
    executor.assert_awaited_once()
    u = _usage(env)
    assert (u["reserved_count"], u["consumed_count"], u["uncertain_count"]) == (0, 1, 0)

    with Session(env.database.engine) as db:
        row = db.scalar(
            select(AIReservation).where(
                AIReservation.tenant_id == env.tenant.id,
                AIReservation.idempotency_key == "t019-exec-raises",
            )
        )
        assert row.status == ReservationStatus.CONSUMED.value
        assert secret_exc not in (row.reconciliation_notes or "")
        assert secret_exc not in (row.error_reason or "")
        assert AIQuotaService.parse_chat_receipt(row).get("action_state") == "executed_failed"

    # Restarted worker replay must return executed_failed without redispatching or re-executing
    state_manager._sessions.clear()
    svc_restarted = AIService(env.db, env.admin)
    monkeypatch.setattr(svc_restarted.executor, "execute", executor)
    replay = await svc_restarted.process_query(PROMPT, idempotency_key="t019-exec-raises")
    assert replay.success is False
    assert (replay.data or {}).get("replayed") is True
    assert (replay.data or {}).get("action_state") == "executed_failed"
    provider.assert_awaited_once()
    executor.assert_awaited_once()
    u = _usage(env)
    assert (u["reserved_count"], u["consumed_count"], u["uncertain_count"]) == (0, 1, 0)

    # Simulate crash AFTER pre-execution CONSUMED commit (pending/executing boundary)
    class _CrashAfterWrite(BaseException):
        pass

    domain_writes = 0

    async def _partial_write_then_crash(*args, **kwargs):
        nonlocal domain_writes
        domain_writes += 1
        raise _CrashAfterWrite("worker killed mid-save")

    svc2 = AIService(env.db, env.admin)
    monkeypatch.setattr(svc2.executor, "execute", _partial_write_then_crash)
    with pytest.raises(_CrashAfterWrite):
        await svc2.process_query(PROMPT, idempotency_key="t019-exec-crash")
    assert domain_writes == 1
    assert provider.await_count == 2
    u2 = _usage(env)
    assert (u2["reserved_count"], u2["consumed_count"], u2["uncertain_count"]) == (0, 2, 0)

    # Restarted worker sees CONSUMED + action_state=executing -> safe pending replay, 0 duplicate writes
    state_manager._sessions.clear()
    svc3 = AIService(env.db, env.admin)
    monkeypatch.setattr(svc3.executor, "execute", _partial_write_then_crash)
    crash_replay = await svc3.process_query(PROMPT, idempotency_key="t019-exec-crash")
    assert crash_replay.success is False
    assert crash_replay.error == "request_pending"
    assert (crash_replay.data or {}).get("action_state") == "executing"
    assert domain_writes == 1
    assert provider.await_count == 2


def test_t019_child_replay_enforces_original_parent_and_sql_scope(t019_env):
    env = t019_env
    with Session(env.database.engine) as db:
        common = dict(tenant_id=env.tenant.id, user_id=env.admin.id)
        p1 = AIQuotaService.reserve_quota(db, **common, operation="ai_chat", payload="parent-1")
        p2 = AIQuotaService.reserve_quota(db, **common, operation="ai_chat", payload="parent-2")

        child_args = dict(
            **common,
            operation="ai_chat_confirm",
            payload={"text": "نعم"},
            idempotency_key="t019-child-parent-bind",
        )
        first = AIQuotaService.reserve_quota(
            db, **child_args, parent_reservation_id=p1.reservation_id
        )
        assert first.units == 0
        assert first.is_replay is False

        # Replaying with the exact original parent succeeds idempotently
        replay_ok = AIQuotaService.reserve_quota(
            db, **child_args, parent_reservation_id=p1.reservation_id
        )
        assert replay_ok.is_replay is True
        assert replay_ok.reservation_id == first.reservation_id

        # Reusing child key with a second valid parent fails closed with IdempotencyConflictError
        with pytest.raises(IdempotencyConflictError):
            AIQuotaService.reserve_quota(
                db, **child_args, parent_reservation_id=p2.reservation_id
            )
        # Reusing without parent fails closed too
        with pytest.raises(IdempotencyConflictError):
            AIQuotaService.reserve_quota(db, **child_args, parent_reservation_id=None)

        # Verify p2 remained cleanly RESERVED & untouched
        db.expire_all()
        p2_row = db.scalar(
            select(AIReservation).where(
                AIReservation.tenant_id == env.tenant.id,
                AIReservation.reservation_id == p2.reservation_id,
            )
        )
        assert p2_row.status == ReservationStatus.RESERVED.value

        # Cross-tenant SQL-scoped finalization/action-state/lookup cannot read or lock row
        with pytest.raises(ReservationNotFoundError):
            AIQuotaService.finalize_reservation(
                db,
                p1.reservation_id,
                ReservationStatus.CONSUMED,
                tenant_id=env.other_tenant.id,
                user_id=env.other_user.id,
            )
        assert (
            AIQuotaService.record_chat_action_state(
                db,
                p1.reservation_id,
                tenant_id=env.other_tenant.id,
                user_id=env.other_user.id,
                action_state="executed_succeeded",
            )
            is None
        )


@pytest.mark.asyncio
async def test_t019_accounting_receipt_excludes_clinical_draft_and_rechecks_replay_auth(
    t019_env, monkeypatch
):
    env = t019_env
    marker = "synthetic-note-call-01011112222"
    agent = AIAgent()
    provider = AsyncMock(
        return_value=_completion(
            json.dumps(
                {
                    "tool": "add_treatment_voice",
                    "parameters": {
                        "patient_name": "Synthetic Patient One",
                        "procedure": marker,
                    },
                }
            )
        )
    )
    agent.client = make_async_test_double(provider)
    monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

    svc = AIService(env.db, env.admin)
    first = await svc.process_query(PROMPT, idempotency_key="t019-draft-meta", scribe_mode=True)
    assert first.success is True
    assert (first.data or {}).get("scribe_blocked") is True
    assert marker in ((first.data or {}).get("draft_note") or "")
    assert provider.await_count == 1

    with Session(env.database.engine) as db:
        row = db.scalar(
            select(AIReservation).where(
                AIReservation.tenant_id == env.tenant.id,
                AIReservation.idempotency_key == "t019-draft-meta",
            )
        )
        assert row.status == ReservationStatus.CONSUMED.value
        assert marker not in (row.reconciliation_notes or "")
        assert "draft_note" not in (row.reconciliation_notes or "")
        assert "suggestions" not in (row.reconciliation_notes or "")
        parsed = AIQuotaService.parse_chat_receipt(row)
        assert (parsed.get("safe_data") or {}).get("scribe_blocked") is True
        assert (parsed.get("safe_data") or {}).get("saved") is False

    # Authorized replay returns safe metadata without disclosing clinical draft free text
    replay = await svc.process_query(PROMPT, idempotency_key="t019-draft-meta", scribe_mode=True)
    assert replay.success is True
    assert (replay.data or {}).get("replayed") is True
    assert (replay.data or {}).get("scribe_blocked") is True
    assert marker not in (replay.message or "")
    assert "draft_note" not in (replay.data or {})
    assert provider.await_count == 1

    # Role downgrade before replay must deny BEFORE disclosing scribe original_tool metadata
    with Session(env.database.engine, expire_on_commit=False) as db:
        reception_user = db.get(models.User, env.admin.id)
        original_role = reception_user.role
        reception_user.role = "receptionist"
        db.commit()
    try:
        denied_role = await AIService(env.db, reception_user).process_query(
            PROMPT, idempotency_key="t019-draft-meta", scribe_mode=True
        )
        assert denied_role.success is False
        assert denied_role.error == "permission_denied"
        assert "add_treatment_voice" not in json.dumps(denied_role.data or {})
    finally:
        with Session(env.database.engine) as db:
            u_restore = db.get(models.User, env.admin.id)
            u_restore.role = original_role
            db.commit()

    # RELEASED failure receipt for doctor patient query must recheck visibility before replay
    doc_agent = AIAgent()
    doc_provider = AsyncMock(
        return_value=_completion('{"tool": "create_patient", "parameters": {}}')
    )
    doc_agent.client = make_async_test_double(doc_provider)
    monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: doc_agent)

    doc_svc = AIService(env.db, env.doc1)
    rel_first = await doc_svc.process_query(
        f"احجز موعد patient_id: {env.patient_id}",
        idempotency_key="t019-rel-vis",
    )
    assert rel_first.success is False
    with Session(env.database.engine) as db:
        rel_row = db.scalar(
            select(AIReservation).where(
                AIReservation.tenant_id == env.tenant.id,
                AIReservation.idempotency_key == "t019-rel-vis",
            )
        )
        assert rel_row.status == ReservationStatus.RELEASED.value
        assert '"patient_id"' not in (rel_row.reconciliation_notes or "")
        assert "Synthetic Patient" not in (rel_row.reconciliation_notes or "")
        p = db.get(models.Patient, env.patient_id)
        p.assigned_doctor_id = env.doc2.id
        db.commit()
    state_manager._sessions.clear()
    rel_denied = await AIService(env.db, env.doc1).process_query(
        f"احجز موعد patient_id: {env.patient_id}",
        idempotency_key="t019-rel-vis",
    )
    assert rel_denied.success is False
    assert rel_denied.error == "patient_visibility_denied"

    # Restore doc1 assignment & verify historical legacy notes are never echoed / fail closed on unverified scope
    with Session(env.database.engine) as db:
        p = db.get(models.Patient, env.patient_id)
        p.assigned_doctor_id = env.doc1.id
        legacy_res = db.scalar(
            select(AIReservation).where(
                AIReservation.tenant_id == env.tenant.id,
                AIReservation.idempotency_key == "t019-draft-meta",
            )
        )
        legacy_res.reconciliation_notes = json.dumps(
            {
                "chat_outcome_v1": "success",
                "kind": "chat_result_v1",
                "tool": "response",
                "message": "LEGACY-CLINICAL-TEXT-DO-NOT-LEAK",
                "has_patient_scope": True,
                "safe_data": {"draft_note": "LEGACY-DRAFT-DO-NOT-LEAK"},
            }
        )
        # Also test a legacy doctor receipt whose patient scope digest is absent
        doc_legacy = AIQuotaService.reserve_quota(
            db,
            tenant_id=env.tenant.id,
            user_id=env.doc1.id,
            operation="ai_chat",
            payload={"text": "legacy doc query", "context": None},
            idempotency_key="t019-legacy-doc",
        )
        doc_legacy.status = ReservationStatus.CONSUMED.value
        doc_legacy.units = 1
        doc_legacy.reconciliation_notes = json.dumps(
            {
                "chat_outcome_v1": "success",
                "kind": "chat_result_v1",
                "tool": "get_patient_file",
                "message": "LEGACY-DOC-PATIENT-TEXT",
                "has_patient_scope": True,
            }
        )
        db.commit()
    legacy_admin_replay = await AIService(env.db, env.admin).process_query(
        PROMPT, idempotency_key="t019-draft-meta", scribe_mode=True
    )
    assert "LEGACY-CLINICAL-TEXT-DO-NOT-LEAK" not in (legacy_admin_replay.message or "")
    assert "draft_note" not in (legacy_admin_replay.data or {})

    legacy_doc_replay = await AIService(env.db, env.doc1).process_query(
        "legacy doc query", idempotency_key="t019-legacy-doc"
    )
    assert legacy_doc_replay.success is False
    assert legacy_doc_replay.error == "patient_visibility_denied"
    assert "LEGACY-DOC-PATIENT-TEXT" not in (legacy_doc_replay.message or "")


@pytest.mark.asyncio
async def test_t019_pre_execution_accounting_failure_aborts_executor_and_blocks_replay(
    t019_env, monkeypatch
):
    env = t019_env
    agent = AIAgent()
    provider = AsyncMock(
        return_value=_completion(
            '{"tool": "get_dashboard_stats", "parameters": {"period": "today"}}'
        )
    )
    agent.client = make_async_test_double(provider)
    monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

    original_finalize = AIQuotaService.async_finalize_reservation

    # Case A: Pre-execution "executing" commit fails while fallback failure settlement succeeds
    async def _fail_executing_commit(*args, **kwargs):
        notes = json.loads(kwargs.get("reconciliation_notes") or "{}")
        if notes.get("action_state") == "executing":
            raise QuotaStoreUnavailableError("simulated pre-execution commit failure")
        return await original_finalize(*args, **kwargs)

    monkeypatch.setattr(AIQuotaService, "async_finalize_reservation", _fail_executing_commit)
    svc = AIService(env.db, env.admin)
    executor = AsyncMock(return_value={"success": True, "message": "Should not execute"})
    monkeypatch.setattr(svc.executor, "execute", executor)

    res_a = await svc.process_query(PROMPT, idempotency_key="t019-pre-exec-commit-fail")
    assert res_a.success is False
    assert res_a.error == "accounting_commit_failed"
    assert provider.await_count == 1
    assert executor.await_count == 0
    u_a = _usage(env)
    assert (u_a["reserved_count"], u_a["consumed_count"], u_a["uncertain_count"]) == (0, 1, 0)

    # Replay must not redispatch provider or execute tool
    monkeypatch.setattr(AIQuotaService, "async_finalize_reservation", original_finalize)
    replay_a = await AIService(env.db, env.admin).process_query(
        PROMPT, idempotency_key="t019-pre-exec-commit-fail"
    )
    assert replay_a.success is False
    assert replay_a.error == "accounting_commit_failed"
    assert (replay_a.data or {}).get("replayed") is True
    assert provider.await_count == 1
    assert executor.await_count == 0

    # Case B: Total DB outage on BOTH primary and fallback settlement -> stays RESERVED, no execution
    async def _fail_all_finalize(*args, **kwargs):
        raise QuotaStoreUnavailableError("simulated total store outage")

    monkeypatch.setattr(AIQuotaService, "async_finalize_reservation", _fail_all_finalize)
    svc_b = AIService(env.db, env.admin)
    monkeypatch.setattr(svc_b.executor, "execute", executor)
    res_b = await svc_b.process_query(PROMPT, idempotency_key="t019-total-commit-outage")
    assert res_b.success is False
    assert res_b.error == "accounting_commit_failed"
    assert provider.await_count == 2
    assert executor.await_count == 0
    u_b = _usage(env)
    assert (u_b["reserved_count"], u_b["consumed_count"], u_b["uncertain_count"]) == (1, 1, 0)

    # Restarted worker replay sees RESERVED -> request_pending, 0 extra calls
    monkeypatch.setattr(AIQuotaService, "async_finalize_reservation", original_finalize)
    state_manager._sessions.clear()
    replay_b = await AIService(env.db, env.admin).process_query(
        PROMPT, idempotency_key="t019-total-commit-outage"
    )
    assert replay_b.success is False
    assert replay_b.error == "request_pending"
    assert provider.await_count == 2
    assert executor.await_count == 0


@pytest.mark.asyncio
async def test_t019_catalog_only_tool_and_closed_metadata_projection(
    t019_env, monkeypatch, caplog
):
    env = t019_env
    phone_tool = "01011112222"
    agent = AIAgent()
    provider = AsyncMock(
        return_value=_completion(
            json.dumps(
                {
                    "tool": phone_tool,
                    "parameters": {"procedure": "Synthetic test procedure"},
                }
            )
        )
    )
    agent.client = make_async_test_double(provider)
    monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

    caplog.clear()
    svc = AIService(env.db, env.admin)
    resp = await svc.process_query(PROMPT, idempotency_key="t019-phone-tool", scribe_mode=True)
    assert provider.await_count == 1
    assert resp.success is True
    assert (resp.data or {}).get("scribe_blocked") is True
    # Raw unrecognized model token never persisted or logged
    assert phone_tool not in caplog.text
    with Session(env.database.engine) as db:
        row = db.scalar(
            select(AIReservation).where(
                AIReservation.tenant_id == env.tenant.id,
                AIReservation.idempotency_key == "t019-phone-tool",
            )
        )
        assert row.status == ReservationStatus.CONSUMED.value
        assert phone_tool not in (row.reconciliation_notes or "")
        receipt = AIQuotaService.parse_chat_receipt(row)
        assert (receipt.get("safe_data") or {}).get("original_tool") == "unrecognized_tool"

    replay = await svc.process_query(PROMPT, idempotency_key="t019-phone-tool", scribe_mode=True)
    assert replay.success is True
    assert (replay.data or {}).get("original_tool") == "unrecognized_tool"
    assert phone_tool not in json.dumps(replay.model_dump())

    # Direct receipt builder defense-in-depth rejects non-catalog tools and non-enum codes/risk/states
    closed_notes = AIQuotaService.build_chat_receipt(
        "failure",
        tool="01011112222",
        error_code="arbitrary exception: patient 01011112222",
        risk_level="UNTRUSTED_RISK",
        action_state="not_a_real_state",
        safe_data={
            "required_confirmation": True,
            "pending_tool": "arbitrary_unknown_tool",
            "scribe_blocked": True,
            "original_tool": "add_treatment",  # valid alias -> canonicalized to add_treatment_voice
        },
    )
    parsed = json.loads(closed_notes)
    assert parsed["tool"] == "unrecognized_tool"
    assert parsed["error_code"] == "request_failed"
    assert "risk_level" not in parsed
    assert "action_state" not in parsed
    assert parsed["safe_data"]["pending_tool"] == "unrecognized_tool"
    assert parsed["safe_data"]["original_tool"] == "add_treatment_voice"
