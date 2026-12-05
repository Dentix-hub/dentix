"""T039 (A08) — PostgreSQL 14 & boundary tests for assistant rollout flags, safe kill-switches, and non-interference."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
import hashlib
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
import uuid

from chromadb.api.types import Documents, EmbeddingFunction, Embeddings
from cryptography.fernet import Fernet
import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session

from backend import models
from backend.ai.agent.core import AIAgent
from backend.ai.agent.limiter import rate_limiter
from backend.ai.agent.state_manager import state_manager
from backend.core.config import (
    is_ai_disabled,
    is_ai_read_only,
    is_assistant_rollout_require_flag,
)
from backend.models.assistant import (
    AssistantConversation,
    AssistantDeletionRecord,
    AssistantExecution,
)
from backend.rag import store as rag_store_mod
from backend.rag.store import RealKnowledgeStore
from backend.services.assistant_action_executor import compute_idempotency_key_digest
from backend.services.assistant_retention_service import run_assistant_retention_batch
from backend.services.assistant_rollout_service import (
    FEATURE_FLAG_ASSISTANT_DURABLE,
    FEATURE_FLAG_ASSISTANT_VOICE,
    FEATURE_FLAG_ASSISTANT_WRITERS,
    FEATURE_FLAG_CLINICAL_NATIVE_WRITES,
    is_assistant_rollout_flag_enabled,
)
from backend.services.entitlement_diagnostics_service import build_tenant_entitlement_diagnostics
from backend.tests.provider_profile_test_helper import (
    configure_synthetic_provider_env,
    make_async_test_double,
)
from backend.tests.test_ai_t020_wired_conversation_and_diagnostics import (
    _clean_t020_state,  # noqa: F401 - shared isolated PG14 state hook
    _http_client_for_user,
    _load_user,
    _to_asyncpg_url,
    pg_t020_env,  # noqa: F401 - shared isolated PG14 fixture
)


class _DeterministicLocalEmbeddingFn(EmbeddingFunction[Documents]):
    """Offline embedding helper for external_two_phase Chroma durability verification."""

    def __call__(self, input: Documents) -> Embeddings:
        vectors: Embeddings = []
        for item in input:
            digest = hashlib.sha256(str(item).encode("utf-8")).digest()
            vec = [float(b) / 255.0 for b in digest[:16]]
            if sum(v * v for v in vec) == 0.0:
                vec[0] = 1.0
            vectors.append(vec)
        return vectors


def _completion(content: str) -> Any:
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                finish_reason="stop",
                message=SimpleNamespace(content=content, tool_calls=[]),
            )
        ],
        usage=SimpleNamespace(prompt_tokens=20, completion_tokens=15, total_tokens=35),
    )


def _sync_exec(admin_url: str, fn) -> Any:
    engine = create_engine(admin_url, future=True)
    try:
        with engine.begin() as conn:
            session = Session(bind=conn)
            res = fn(conn, session)
            session.flush()
            return res
    finally:
        engine.dispose()


def _upsert_feature_flag(
    admin_url: str,
    *,
    key: str,
    is_global_enabled: bool,
    rollout_percentage: int = 100,
) -> None:
    def _op(_conn, session: Session) -> None:
        flag = session.execute(
            select(models.FeatureFlag).where(models.FeatureFlag.key == key)
        ).scalars().first()
        if flag is None:
            session.add(
                models.FeatureFlag(
                    key=key,
                    description=f"T039 test flag {key}",
                    is_global_enabled=is_global_enabled,
                    rollout_percentage=rollout_percentage,
                )
            )
        else:
            flag.is_global_enabled = is_global_enabled
            flag.rollout_percentage = rollout_percentage

    _sync_exec(admin_url, _op)


def _upsert_tenant_feature(
    admin_url: str,
    *,
    tenant_id: int,
    key: str,
    is_enabled: bool,
) -> None:
    def _op(_conn, session: Session) -> None:
        row = session.execute(
            select(models.TenantFeature).where(
                models.TenantFeature.tenant_id == tenant_id,
                models.TenantFeature.feature_key == key,
            )
        ).scalars().first()
        if row is None:
            session.add(
                models.TenantFeature(
                    tenant_id=tenant_id,
                    feature_key=key,
                    is_enabled=is_enabled,
                )
            )
        else:
            row.is_enabled = is_enabled

    _sync_exec(admin_url, _op)


def _set_system_setting(admin_url: str, *, key: str, value: str) -> None:
    def _op(_conn, session: Session) -> None:
        row = session.execute(
            select(models.SystemSetting).where(models.SystemSetting.key == key)
        ).scalars().first()
        if row is None:
            session.add(models.SystemSetting(key=key, value=value))
        else:
            row.value = value

    _sync_exec(admin_url, _op)


@pytest.fixture
def pg_t039_state(_clean_t020_state, pg_t020_env, monkeypatch, tmp_path):  # noqa: F811
    """Clean assistant/rollout state per test and seed a Free plan & clinic (id=3)."""
    configure_synthetic_provider_env(monkeypatch, tmp_path)
    monkeypatch.setenv("ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")
    monkeypatch.setenv("SUBSCRIPTION_ENFORCEMENT_MODE", "enforce")
    monkeypatch.delenv("AI_GLOBAL_DISABLE", raising=False)
    monkeypatch.delenv("AI_READ_ONLY", raising=False)
    monkeypatch.delenv("ASSISTANT_ROLLOUT_REQUIRE_FLAG", raising=False)
    monkeypatch.setattr(rate_limiter, "_requests", defaultdict(list))
    state_manager._sessions.clear()

    def _reset(conn, session: Session) -> None:
        conn.execute(
            text(
                "TRUNCATE TABLE assistant_executions, assistant_action_drafts, "
                "assistant_messages, assistant_deletion_records, assistant_request_runs, "
                "assistant_conversations, ai_reservations, ai_quota_windows, "
                "assistant_provider_windows, ai_logs, tenant_features, feature_flags, system_settings "
                "RESTART IDENTITY CASCADE"
            )
        )
        conn.execute(text("DELETE FROM patients WHERE id > 2005"))

        free_plan = session.get(models.SubscriptionPlan, 2)
        if free_plan is None:
            session.add(
                models.SubscriptionPlan(
                    id=2,
                    name="free",
                    display_name_ar="مجاني",
                    ai_daily_limit=0,
                    is_ai_enabled=False,
                    is_active=True,
                    features='{"clinical": true, "billing": true, "ai_insights": false}',
                )
            )
            session.flush()

        free_tenant = session.get(models.Tenant, 3)
        if free_tenant is None:
            session.add(
                models.Tenant(
                    id=3,
                    name="Free Clinic Three",
                    is_active=True,
                    plan_id=2,
                    plan="free",
                    subscription_status="active",
                )
            )
            session.flush()

        conn.execute(text("SET LOCAL rls.tenant_id = '3'"))
        free_user = session.get(models.User, 301)
        if free_user is None:
            session.add(
                models.User(
                    id=301,
                    tenant_id=3,
                    username="doc_free_c3",
                    email="doc@free.test",
                    hashed_password="x",
                    full_name="Free Clinic Doctor",
                    role="doctor",
                    patient_visibility_mode="all",
                    is_active=True,
                )
            )

    _sync_exec(pg_t020_env["admin_url"], _reset)
    yield {
        **pg_t020_env,
        "admin_async_url": _to_asyncpg_url(pg_t020_env["admin_url"]),
    }
    rag_store_mod._knowledge_store_instance = None
    state_manager._sessions.clear()


# ---------------------------------------------------------------------------
# Pure boundary & fail-closed voice / env tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_t039_voice_flag_always_fail_closed_and_require_flag_env(monkeypatch):
    monkeypatch.setenv("AI_READ_ONLY", "YES")
    monkeypatch.setenv("AI_GLOBAL_DISABLE", "1")
    monkeypatch.setenv("ASSISTANT_ROLLOUT_REQUIRE_FLAG", "true")
    assert is_ai_read_only() is True
    assert is_ai_disabled() is True
    assert is_assistant_rollout_require_flag() is True

    # Even with an empty/mock DB or missing flag, voice stays OFF and missing rollout fails closed when required.
    voice_ok, voice_reason = await is_assistant_rollout_flag_enabled(
        None, FEATURE_FLAG_ASSISTANT_VOICE, tenant_id=1
    )
    assert voice_ok is False
    assert voice_reason == "voice_deferred_unverified"

    durable_ok, durable_reason = await is_assistant_rollout_flag_enabled(
        None, FEATURE_FLAG_ASSISTANT_DURABLE, tenant_id=1
    )
    assert durable_ok is False
    assert durable_reason == "flag_missing"

    monkeypatch.setenv("ASSISTANT_ROLLOUT_REQUIRE_FLAG", "false")
    default_ok, default_reason = await is_assistant_rollout_flag_enabled(
        None, FEATURE_FLAG_ASSISTANT_DURABLE, tenant_id=1
    )
    assert default_ok is True
    assert default_reason == "mock_or_no_db"


# ---------------------------------------------------------------------------
# PG14 Precedence, Rollout Flags, Safe Kill-Switches, Replay & Non-Interference
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_t039_precedence_rbac_commercial_emergency_and_rollout(pg_t039_state, monkeypatch):
    admin_url = pg_t039_state["admin_url"]
    engine = create_async_engine(pg_t039_state["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        admin1 = await _load_user(factory, 102, 1)
        patient_role_user = await _load_user(factory, 104, 1)
        free_doc = await _load_user(factory, 301, 3)

        # Enable global rollout 100% and seed clinical + voice (attempt) flags
        _upsert_feature_flag(
            admin_url, key=FEATURE_FLAG_ASSISTANT_DURABLE, is_global_enabled=True, rollout_percentage=100
        )
        _upsert_feature_flag(
            admin_url, key=FEATURE_FLAG_ASSISTANT_WRITERS, is_global_enabled=True, rollout_percentage=100
        )
        _upsert_feature_flag(
            admin_url, key=FEATURE_FLAG_ASSISTANT_VOICE, is_global_enabled=True, rollout_percentage=100
        )

        # Voice flag remains fail-closed even when seeded enabled in PostgreSQL
        async with factory() as session:
            v_ok, v_reason = await is_assistant_rollout_flag_enabled(
                session, FEATURE_FLAG_ASSISTANT_VOICE, tenant_id=1
            )
            assert v_ok is False
            assert v_reason == "voice_deferred_unverified"

        # 1. RBAC precedes AI_GLOBAL_DISABLE & rollout flags
        monkeypatch.setenv("AI_GLOBAL_DISABLE", "true")
        _upsert_feature_flag(
            admin_url, key=FEATURE_FLAG_ASSISTANT_DURABLE, is_global_enabled=False, rollout_percentage=0
        )
        async with _http_client_for_user(factory, patient_role_user) as p_client:
            rbac_res = await p_client.post("/api/v1/ai/conversations", json={"kind": "general"})
            assert rbac_res.status_code == 403
            assert rbac_res.headers.get("X-Dentix-Error-Code") is None

        # 2. Commercial Free plan precedes rollout flags even if durable rollout is enabled 100%
        monkeypatch.delenv("AI_GLOBAL_DISABLE", raising=False)
        _upsert_feature_flag(
            admin_url, key=FEATURE_FLAG_ASSISTANT_DURABLE, is_global_enabled=True, rollout_percentage=100
        )
        async with _http_client_for_user(factory, free_doc) as free_client:
            conv_free = await free_client.post("/api/v1/ai/conversations", json={"kind": "general"})
            assert conv_free.status_code == 201
            cid_free = conv_free.json()["data"]["id"]
            send_free = await free_client.post(
                f"/api/v1/ai/conversations/{cid_free}/send",
                json={"text": "عرض المواعيد", "client_request_id": "t039-free-1"},
            )
            assert send_free.status_code == 200
            body_free = send_free.json()["data"]
            assert body_free["success"] is False
            assert body_free["error"] == "plan_restricted"

            # Manual patient read stays open for Free clinic
            manual_free = await free_client.get("/api/v1/patients")
            assert manual_free.status_code == 200

        # 3. Emergency restriction / AI_GLOBAL_DISABLE precedes rollout flags for paid tenant
        _set_system_setting(
            admin_url, key="emergency_restriction_ai_insights", value="true"
        )
        async with _http_client_for_user(factory, admin1) as admin_client:
            emerg_conv = await admin_client.post(
                "/api/v1/ai/conversations", json={"kind": "general"}
            )
            assert emerg_conv.status_code == 403
            assert emerg_conv.headers.get("X-Dentix-Error-Code") == "ai_emergency_disabled"

            diag_res = await admin_client.get("/api/v1/settings/entitlements")
            assert diag_res.status_code == 200
            diag_data = diag_res.json()["data"]
            assert diag_data["capacities"]["ai"]["globally_disabled"] is True
            assert diag_data["capacities"]["ai"]["voice_enabled"] is False
            assert diag_data["capabilities"]["ai_insights"]["source"] == "emergency_restriction"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t039_rollout_zero_percent_fails_closed_and_tenant_overrides_work(
    pg_t039_state, monkeypatch
):
    admin_url = pg_t039_state["admin_url"]
    engine = create_async_engine(pg_t039_state["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        admin1 = await _load_user(factory, 102, 1)
        doc2 = await _load_user(factory, 201, 2)

        # Missing flag + ASSISTANT_ROLLOUT_REQUIRE_FLAG=true fails closed
        monkeypatch.setenv("ASSISTANT_ROLLOUT_REQUIRE_FLAG", "true")
        async with _http_client_for_user(factory, admin1) as c1:
            miss_res = await c1.post("/api/v1/ai/conversations", json={"kind": "general"})
            assert miss_res.status_code == 403
            assert miss_res.headers.get("X-Dentix-Error-Code") == "assistant_rollout_disabled"

        monkeypatch.delenv("ASSISTANT_ROLLOUT_REQUIRE_FLAG", raising=False)
        # Global enabled=True with rollout_percentage=0 MUST fail closed (fixed legacy 0% bug)
        _upsert_feature_flag(
            admin_url, key=FEATURE_FLAG_ASSISTANT_DURABLE, is_global_enabled=True, rollout_percentage=0
        )
        async with _http_client_for_user(factory, admin1) as c1:
            zero_res = await c1.post("/api/v1/ai/conversations", json={"kind": "general"})
            assert zero_res.status_code == 403
            assert zero_res.headers.get("X-Dentix-Error-Code") == "assistant_rollout_disabled"

        # Enable only Tenant 1 via TenantFeature; Tenant 2 remains disabled
        _upsert_tenant_feature(
            admin_url, tenant_id=1, key=FEATURE_FLAG_ASSISTANT_DURABLE, is_enabled=True
        )
        async with _http_client_for_user(factory, admin1) as c1:
            ok_res = await c1.post("/api/v1/ai/conversations", json={"kind": "general"})
            assert ok_res.status_code == 201
            cid1 = ok_res.json()["data"]["id"]

            append_ok = await c1.post(
                f"/api/v1/ai/conversations/{cid1}/messages",
                json={"author": "user", "content": "مرحبا", "client_request_id": "t039-app-1"},
            )
            assert append_ok.status_code == 200

        async with _http_client_for_user(factory, doc2) as c2:
            t2_res = await c2.post("/api/v1/ai/conversations", json={"kind": "general"})
            assert t2_res.status_code == 403
            assert t2_res.headers.get("X-Dentix-Error-Code") == "assistant_rollout_disabled"

        # Explicit deny override on Tenant 1 wins even when global flag is 100%
        _upsert_feature_flag(
            admin_url, key=FEATURE_FLAG_ASSISTANT_DURABLE, is_global_enabled=True, rollout_percentage=100
        )
        _upsert_tenant_feature(
            admin_url, tenant_id=1, key=FEATURE_FLAG_ASSISTANT_DURABLE, is_enabled=False
        )
        async with _http_client_for_user(factory, admin1) as c1:
            deny_ov = await c1.post("/api/v1/ai/conversations", json={"kind": "general"})
            assert deny_ov.status_code == 403
            assert deny_ov.headers.get("X-Dentix-Error-Code") == "assistant_rollout_disabled"
            # History read remains open during rollout pause
            hist_res = await c1.get(f"/api/v1/ai/conversations/{cid1}")
            assert hist_res.status_code == 200
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t039_writer_pause_readonly_cancel_replay_and_no_auto_exec(
    pg_t039_state, monkeypatch
):
    admin_url = pg_t039_state["admin_url"]
    engine = create_async_engine(pg_t039_state["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        admin1 = await _load_user(factory, 102, 1)
        _upsert_feature_flag(
            admin_url, key=FEATURE_FLAG_ASSISTANT_DURABLE, is_global_enabled=True, rollout_percentage=100
        )
        _upsert_feature_flag(
            admin_url, key=FEATURE_FLAG_ASSISTANT_WRITERS, is_global_enabled=True, rollout_percentage=100
        )
        _upsert_feature_flag(
            admin_url, key=FEATURE_FLAG_CLINICAL_NATIVE_WRITES, is_global_enabled=True, rollout_percentage=100
        )

        mock_create = AsyncMock(
            side_effect=[
                _completion(
                    json.dumps(
                        {
                            "tool": "create_patient",
                            "parameters": {
                                "patient_name": "Kareem T039 One",
                                "phone": "01055511122",
                                "age": 31,
                            },
                            "message": "تم تجهيز مسودة تسجيل المريض.",
                        }
                    )
                ),
                _completion(
                    json.dumps(
                        {
                            "tool": "create_patient",
                            "parameters": {
                                "patient_name": "Nour T039 Two",
                                "phone": "01055533344",
                                "age": 28,
                            },
                            "message": "تم تجهيز مسودة تسجيل المريض الثاني.",
                        }
                    )
                ),
            ]
        )
        agent = AIAgent()
        agent.client = make_async_test_double(mock_create)
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        async with _http_client_for_user(factory, admin1) as client:
            conv = await client.post("/api/v1/ai/conversations", json={"kind": "general"})
            assert conv.status_code == 201
            cid = conv.json()["data"]["id"]

            # Draft 1 -> test AI_READ_ONLY confirm/patch block + cancel allowed + zero auto-exec
            s1 = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={"text": "سجل المريض الأول", "client_request_id": "t039-pat-1"},
            )
            assert s1.status_code == 200
            d1 = s1.json()["data"]["action_drafts"][0]
            aid1 = d1["action_id"]
            chal1 = d1["confirmation_challenge"]

            monkeypatch.setenv("AI_READ_ONLY", "true")
            conf_ro = await client.post(
                f"/api/v1/ai/actions/{aid1}/confirm",
                json={"version": 1, "challenge": chal1, "idempotency_key": "k-ro-1"},
            )
            assert conf_ro.status_code == 403
            assert conf_ro.headers.get("X-Dentix-Error-Code") == "read_only_mode"

            patch_ro = await client.patch(
                f"/api/v1/ai/actions/{aid1}",
                json={"version": 1, "parameters": {"patient_name": "Kareem Edited", "phone": "01055511122", "age": 31}},
            )
            assert patch_ro.status_code == 403
            assert patch_ro.headers.get("X-Dentix-Error-Code") == "read_only_mode"

            cancel_ro = await client.post(f"/api/v1/ai/actions/{aid1}/cancel")
            assert cancel_ro.status_code == 200
            assert cancel_ro.json()["data"]["state"] == "cancelled"

            monkeypatch.delenv("AI_READ_ONLY", raising=False)
            # Re-enabling writes never auto-executes cancelled or paused drafts
            get_after_ro = await client.get(f"/api/v1/ai/actions/{aid1}")
            assert get_after_ro.status_code == 200
            assert get_after_ro.json()["data"]["state"] == "cancelled"

            # Draft 2 -> test assistant_writers_enabled pause, recovery without auto-exec,
            # explicit execution, then replay under writer+rollout+readonly pause.
            s2 = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={"text": "سجل المريض الثاني", "client_request_id": "t039-pat-2"},
            )
            assert s2.status_code == 200
            d2 = s2.json()["data"]["action_drafts"][0]
            aid2 = d2["action_id"]
            chal2 = d2["confirmation_challenge"]

            _upsert_feature_flag(
                admin_url, key=FEATURE_FLAG_ASSISTANT_WRITERS, is_global_enabled=False, rollout_percentage=100
            )
            conf_paused = await client.post(
                f"/api/v1/ai/actions/{aid2}/confirm",
                json={"version": 1, "challenge": chal2, "idempotency_key": "k-t039-pat-exec"},
            )
            assert conf_paused.status_code == 403
            assert conf_paused.headers.get("X-Dentix-Error-Code") == "assistant_writers_disabled"

            _upsert_feature_flag(
                admin_url, key=FEATURE_FLAG_ASSISTANT_WRITERS, is_global_enabled=True, rollout_percentage=100
            )
            # Stays `ready` after re-enable until actor confirms explicitly
            get_ready = await client.get(f"/api/v1/ai/actions/{aid2}")
            assert get_ready.status_code == 200
            assert get_ready.json()["data"]["state"] == "ready"
            assert get_ready.json()["data"]["executed"] is False

            conf_ok = await client.post(
                f"/api/v1/ai/actions/{aid2}/confirm",
                json={"version": 1, "challenge": chal2, "idempotency_key": "k-t039-pat-exec"},
            )
            assert conf_ok.status_code == 200, conf_ok.text
            created_pid = conf_ok.json()["data"]["target_entity_id"]
            assert conf_ok.json()["data"]["replayed"] is False

            # Now turn off writers, durable rollout, AND enable AI_READ_ONLY
            monkeypatch.setenv("AI_READ_ONLY", "true")
            _upsert_feature_flag(
                admin_url, key=FEATURE_FLAG_ASSISTANT_WRITERS, is_global_enabled=False, rollout_percentage=0
            )
            _upsert_feature_flag(
                admin_url, key=FEATURE_FLAG_ASSISTANT_DURABLE, is_global_enabled=False, rollout_percentage=0
            )

            get_done = await client.get(f"/api/v1/ai/actions/{aid2}")
            assert get_done.status_code == 200
            assert get_done.json()["data"]["state"] == "succeeded"

            replay_done = await client.post(
                f"/api/v1/ai/actions/{aid2}/confirm",
                json={"version": 1, "challenge": chal2, "idempotency_key": "k-t039-pat-exec"},
            )
            assert replay_done.status_code == 200, replay_done.text
            assert replay_done.json()["data"]["replayed"] is True
            assert replay_done.json()["data"]["target_entity_id"] == created_pid

        # Prove zero duplicate Patient rows exist
        def _count_patients(_conn, session: Session) -> int:
            return int(
                session.execute(
                    select(func.count(models.Patient.id)).where(
                        models.Patient.tenant_id == 1,
                        models.Patient.name == "Nour T039 Two",
                    )
                ).scalar_one()
            )

        assert _sync_exec(admin_url, _count_patients) == 1
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t039_external_two_phase_and_executing_receipt_replay_under_pause(
    pg_t039_state, monkeypatch, tmp_path
):
    admin_url = pg_t039_state["admin_url"]
    engine = create_async_engine(pg_t039_state["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    chroma_dir = tmp_path / "t039_chroma"
    real_store = RealKnowledgeStore(
        persist_directory=str(chroma_dir),
        embedding_fn=_DeterministicLocalEmbeddingFn(),
    )
    monkeypatch.setattr(rag_store_mod, "_knowledge_store_instance", real_store)

    try:
        admin1 = await _load_user(factory, 102, 1)
        _upsert_feature_flag(
            admin_url, key=FEATURE_FLAG_ASSISTANT_DURABLE, is_global_enabled=True, rollout_percentage=100
        )
        _upsert_feature_flag(
            admin_url, key=FEATURE_FLAG_ASSISTANT_WRITERS, is_global_enabled=True, rollout_percentage=100
        )

        mock_create = AsyncMock(
            side_effect=[
                _completion(
                    json.dumps(
                        {
                            "tool": "learn_clinic_info",
                            "parameters": {
                                "info_text": "ساعات العمل من 10 صباحاً إلى 8 مساءً",
                                "category": "hours",
                            },
                            "message": "تم تجهيز مسودة حفظ معلومة العيادة.",
                        }
                    )
                ),
                _completion(
                    json.dumps(
                        {
                            "tool": "create_patient",
                            "parameters": {
                                "patient_name": "Inflight Patient",
                                "phone": "01099988877",
                                "age": 40,
                            },
                            "message": "تم تجهيز مسودة المريض قيد التنفيذ.",
                        }
                    )
                ),
            ]
        )
        agent = AIAgent()
        agent.client = make_async_test_double(mock_create)
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        async with _http_client_for_user(factory, admin1) as client:
            conv = await client.post("/api/v1/ai/conversations", json={"kind": "general"})
            assert conv.status_code == 201
            cid = conv.json()["data"]["id"]

            send_res = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": "احفظ المعلومة دي: ساعات العمل من 10 صباحاً إلى 8 مساءً",
                    "client_request_id": "t039-know-1",
                },
            )
            assert send_res.status_code == 200
            draft = send_res.json()["data"]["action_drafts"][0]
            aid = draft["action_id"]
            chal = draft["confirmation_challenge"]

            conf_res = await client.post(
                f"/api/v1/ai/actions/{aid}/confirm",
                json={"version": 1, "challenge": chal, "idempotency_key": "k-t039-know"},
            )
            assert conf_res.status_code == 200, conf_res.text
            doc_id = conf_res.json()["data"]["target_entity_id"]

            # Create a second draft via HTTP and simulate an in-flight `executing` claim
            # before the operator enables read-only/writer pause/rollout disable.
            send_exec = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={"text": "سجل المريض المعلق", "client_request_id": "t039-inflight-1"},
            )
            assert send_exec.status_code == 200
            exec_draft = send_exec.json()["data"]["action_drafts"][0]
            exec_aid = exec_draft["action_id"]
            exec_did = exec_draft["draft_id"]
            exec_chal = exec_draft["confirmation_challenge"]
            exec_digest = exec_draft["payload_digest"]
            exec_key = "k-t039-inflight"

            def _mark_executing(conn, session: Session) -> None:
                conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
                conn.execute(text("SET LOCAL rls.user_id = '102'"))
                conn.execute(
                    text(
                        "UPDATE assistant_action_drafts SET state = 'executing' "
                        "WHERE id = :did AND tenant_id = 1"
                    ),
                    {"did": exec_did},
                )
                session.add(
                    AssistantExecution(
                        id=str(uuid.uuid4()),
                        tenant_id=1,
                        owner_user_id=102,
                        conversation_id=cid,
                        action_id=exec_aid,
                        draft_id=exec_did,
                        draft_version=1,
                        tool_name="create_patient",
                        tool_version="1",
                        idempotency_key_digest=compute_idempotency_key_digest(exec_key),
                        payload_digest=exec_digest,
                        state="executing",
                    )
                )

            _sync_exec(admin_url, _mark_executing)

            # Pause writers, rollout, AND enable AI_READ_ONLY
            monkeypatch.setenv("AI_READ_ONLY", "true")
            _upsert_feature_flag(
                admin_url, key=FEATURE_FLAG_ASSISTANT_WRITERS, is_global_enabled=False, rollout_percentage=0
            )
            _upsert_feature_flag(
                admin_url, key=FEATURE_FLAG_ASSISTANT_DURABLE, is_global_enabled=False, rollout_percentage=0
            )

            # External two-phase receipt replay returns 200 replayed=True with zero duplicate Chroma entries
            replay_ext = await client.post(
                f"/api/v1/ai/actions/{aid}/confirm",
                json={"version": 1, "challenge": chal, "idempotency_key": "k-t039-know"},
            )
            assert replay_ext.status_code == 200, replay_ext.text
            assert replay_ext.json()["data"]["replayed"] is True
            assert replay_ext.json()["data"]["target_entity_id"] == doc_id
            assert len(real_store.list_all(1)) == 1

            # In-flight `executing` draft GET returns 200 and confirm replay returns truthful executing receipt (not 403!)
            get_exec = await client.get(f"/api/v1/ai/actions/{exec_aid}")
            assert get_exec.status_code == 200
            assert get_exec.json()["data"]["state"] == "executing"

            replay_exec = await client.post(
                f"/api/v1/ai/actions/{exec_aid}/confirm",
                json={"version": 1, "challenge": exec_chal, "idempotency_key": exec_key},
            )
            assert replay_exec.status_code == 409
            assert replay_exec.json()["data"]["execution_status"] == "executing"
            assert replay_exec.json()["data"]["replayed"] is True
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t039_legacy_rollback_and_non_interference_for_deletion_retention_and_manual_routes(
    pg_t039_state, monkeypatch
):
    admin_url = pg_t039_state["admin_url"]
    engine = create_async_engine(pg_t039_state["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    admin_async_engine = create_async_engine(pg_t039_state["admin_async_url"], future=True)
    admin_factory = async_sessionmaker(admin_async_engine, expire_on_commit=False)

    try:
        admin1 = await _load_user(factory, 102, 1)
        _upsert_feature_flag(
            admin_url, key=FEATURE_FLAG_ASSISTANT_DURABLE, is_global_enabled=True, rollout_percentage=100
        )

        # Create one conversation for owner delete test and one expired conversation for retention purge
        async with _http_client_for_user(factory, admin1) as client:
            c_del_res = await client.post("/api/v1/ai/conversations", json={"kind": "general"})
            assert c_del_res.status_code == 201
            cid_del = c_del_res.json()["data"]["id"]

            c_exp_res = await client.post("/api/v1/ai/conversations", json={"kind": "general"})
            assert c_exp_res.status_code == 201
            cid_exp = c_exp_res.json()["data"]["id"]

        def _expire_conv(_conn, session: Session) -> None:
            row = session.get(AssistantConversation, cid_exp)
            assert row is not None
            now_utc = datetime.now(timezone.utc)
            row.created_at = now_utc - timedelta(days=32)
            row.expires_at = now_utc - timedelta(days=2)

        _sync_exec(admin_url, _expire_conv)

        # Roll back durable assistant via flag, mock legacy /api/v1/ai/query
        _upsert_feature_flag(
            admin_url, key=FEATURE_FLAG_ASSISTANT_DURABLE, is_global_enabled=False, rollout_percentage=0
        )
        legacy_mock = AsyncMock(
            side_effect=[
                _completion(
                    json.dumps(
                        {
                            "tool": "get_appointments",
                            "parameters": {"date": "today"},
                            "message": "مواعيد اليوم",
                        }
                    )
                ),
                _completion(
                    json.dumps(
                        {
                            "tool": "create_patient",
                            "parameters": {
                                "patient_name": "Legacy Should Not AutoWrite",
                                "phone": "01044455566",
                                "age": 35,
                            },
                            "message": "تأكيد مطلوب",
                        }
                    )
                ),
                _completion(
                    json.dumps(
                        {
                            "tool": "response",
                            "message": "لا يوجد إجراء معلق.",
                        }
                    )
                ),
            ]
        )
        agent = AIAgent()
        agent.client = make_async_test_double(legacy_mock)
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        async with _http_client_for_user(factory, admin1) as client:
            # New durable conversation blocked
            dur_blocked = await client.post("/api/v1/ai/conversations", json={"kind": "general"})
            assert dur_blocked.status_code == 403
            assert dur_blocked.headers.get("X-Dentix-Error-Code") == "assistant_rollout_disabled"

            # Legacy /api/v1/ai/query read queries remain available on rollback while writes stay blocked
            legacy_read = await client.post(
                "/api/v1/ai/query",
                json={"text": "اعرض المواعيد"},
            )
            assert legacy_read.status_code == 200, legacy_read.text
            assert legacy_read.json()["success"] is True

            legacy_res = await client.post(
                "/api/v1/ai/query",
                json={"text": "سجل المريض Legacy Should Not AutoWrite"},
            )
            assert legacy_res.status_code == 200, legacy_res.text
            assert legacy_res.json()["success"] is False
            assert legacy_res.json()["error"] in {
                "assistant_rollout_disabled",
                "tool_validation_failed",
            }
            assert "الإطلاق" in legacy_res.json()["message"]

            legacy_ack = await client.post("/api/v1/ai/query", json={"text": "نعم"})
            assert legacy_ack.status_code == 200, legacy_ack.text

        def _count_legacy_patients(_conn, session: Session) -> int:
            return int(
                session.execute(
                    select(func.count(models.Patient.id)).where(
                        models.Patient.tenant_id == 1,
                        models.Patient.name == "Legacy Should Not AutoWrite",
                    )
                ).scalar_one()
            )

        assert _sync_exec(admin_url, _count_legacy_patients) == 0

        # Enable BOTH AI_GLOBAL_DISABLE and AI_READ_ONLY + emergency setting
        monkeypatch.setenv("AI_GLOBAL_DISABLE", "true")
        monkeypatch.setenv("AI_READ_ONLY", "true")
        _set_system_setting(
            admin_url, key="emergency_restriction_ai_insights", value="true"
        )

        async with _http_client_for_user(factory, admin1, bind_rls=True) as client:
            # Legacy query fails closed on emergency block
            legacy_disabled = await client.post(
                "/api/v1/ai/query",
                json={"text": "اعرض المواعيد"},
            )
            assert legacy_disabled.status_code == 200, legacy_disabled.text
            assert legacy_disabled.json()["success"] is False
            assert legacy_disabled.json()["error"] == "ai_emergency_disabled"

            # Owner privacy DELETE MUST stay functional under AI_GLOBAL_DISABLE + AI_READ_ONLY
            del_res = await client.delete(f"/api/v1/ai/conversations/{cid_del}")
            assert del_res.status_code == 200, del_res.text

            # Manual clinic routes MUST stay functional under AI kill-switches
            manual_list = await client.get("/api/v1/patients")
            assert manual_list.status_code == 200
            manual_create = await client.post(
                "/api/v1/patients",
                json={
                    "name": "Manual T039 Patient",
                    "phone": "01077788899",
                    "age": 29,
                },
            )
            assert manual_create.status_code in (200, 201), manual_create.text

        # Retention purge MUST stay functional under AI_GLOBAL_DISABLE + AI_READ_ONLY
        async with admin_factory() as sys_session:
            batch_res = await run_assistant_retention_batch(
                sys_session, now=datetime.now(timezone.utc)
            )
            await sys_session.commit()
            assert batch_res.conversations_purged >= 1

            # Tombstone and diagnostics sanity check
            tombstones = (
                await sys_session.execute(select(func.count(AssistantDeletionRecord.id)))
            ).scalar_one()
            assert tombstones >= 1

            diag = await build_tenant_entitlement_diagnostics(sys_session, 1)
            assert diag["capacities"]["ai"]["globally_disabled"] is True
            assert diag["capacities"]["ai"]["read_only"] is True
            assert diag["capacities"]["ai"]["writers_enabled"] is False
            assert diag["capacities"]["ai"]["durable_rollout_enabled"] is False
            assert diag["capacities"]["ai"]["voice_enabled"] is False
    finally:
        await engine.dispose()
        await admin_async_engine.dispose()
