"""Live PostgreSQL 14 HTTP, service, concurrency & RLS tests for T021 (Slice A05).

Covers:
1. Ready draft 10-minute confirmation TTL, encrypted storage, opaque server challenge, no sliding expiry.
2. Scoped GET / PATCH / POST confirm / POST cancel under RBAC, CSRF, tenant+owner RLS, and Cipher fail-closed.
3. PATCH versioning (v1 superseded -> v2 ready) preserving identity/version uniqueness and invalidating old challenge.
4. Cancel without in-place version increment; executing/finished/expired/superseded distinguished from cancelled.
5. Revalidation at transition: role/permission, commercial, rollout, patient visibility, CareSession status/scope.
6. Same-clinic other user, cross-clinic user, deleted conversation, tampered/expired/other-actor challenges.
7. Two independently scoped concurrent PG14 sessions (PATCH vs confirm, cancel vs confirm, delete vs PATCH).
8. Mixed negative phrases ("لا، تمام كده"), untrusted history confirmation, exhausted quota local actions, read parity.
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, AsyncIterator
from unittest.mock import AsyncMock

import psycopg2
import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session, sessionmaker

from backend import models
from backend.testing.ai_confirmation import confirmation_headers
from backend.ai.agent.core import AIAgent
from backend.ai.agent.state_manager import state_manager
from backend.core.tenancy import get_current_tenant_id
from backend.database import get_async_db
from backend.main import app
from backend.models.ai_accounting import AIQuotaWindow, AIReservation
from backend.models.ai_audit import AILog
from backend.models.assistant import (
    CONFIRMATION_TTL_MINUTES,
    AssistantActionDraft,
    AssistantConversation,
    AssistantExecution,
    AssistantMessage,
    AssistantRequestRun,
)
from backend.routers.auth.dependencies import get_current_user
from backend.scripts import preflight_migrations
from backend.services.assistant_action_executor import (
    ActionWriterRegistry,
    get_action_writer_registry,
)
from backend.tests.provider_profile_test_helper import (
    configure_synthetic_provider_env,
    make_async_test_double,
)


def _resolve_pg_base_url() -> str | None:
    for key in ("TEST_DATABASE_URL", "DATABASE_URL"):
        candidate = os.environ.get(key, "")
        if candidate.startswith(("postgresql://", "postgres://")):
            return candidate
    if os.environ.get("DENTIX_REQUIRE_PG_TESTS") == "1":
        return "postgresql://postgres:postgres@localhost:5432/postgres"
    return None


def _to_asyncpg_url(pg_url: str) -> str:
    if pg_url.startswith("postgresql+asyncpg://"):
        return pg_url
    if pg_url.startswith("postgres://"):
        return "postgresql+asyncpg://" + pg_url[len("postgres://") :]
    if pg_url.startswith("postgresql://"):
        return "postgresql+asyncpg://" + pg_url[len("postgresql://") :]
    return pg_url


def _create_temp_pg_db(base_url: str) -> tuple[str, str]:
    db_name = f"dentix_t021_{uuid.uuid4().hex[:10]}"
    admin_url = base_url.rsplit("/", 1)[0] + "/postgres"
    conn = psycopg2.connect(admin_url)
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute(f'CREATE DATABASE "{db_name}"')
    finally:
        conn.close()
    return db_name, base_url.rsplit("/", 1)[0] + f"/{db_name}"


def _drop_temp_pg_db(base_url: str, db_name: str) -> None:
    admin_url = base_url.rsplit("/", 1)[0] + "/postgres"
    conn = psycopg2.connect(admin_url)
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = %s AND pid <> pg_backend_pid()",
                (db_name,),
            )
            cur.execute(f'DROP DATABASE IF EXISTS "{db_name}"')
    finally:
        conn.close()


def _run_alembic_upgrade(db_url: str) -> None:
    prev_db_url = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = db_url
    try:
        preflight_migrations.run_alembic_upgrade()
    finally:
        if prev_db_url is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = prev_db_url


def _ensure_restricted_role(db_url: str) -> str:
    role_name = "dentix_t021_restricted"
    role_pw = "dentix_t021_pw"
    engine = create_engine(db_url, future=True)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    f"""
                    DO $$
                    BEGIN
                        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role_name}') THEN
                            CREATE ROLE {role_name} LOGIN PASSWORD '{role_pw}'
                            NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
                        END IF;
                    END $$;
                    """
                )
            )
            conn.execute(text(f"GRANT USAGE ON SCHEMA public TO {role_name}"))
            conn.execute(
                text(
                    f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {role_name}"
                )
            )
            conn.execute(
                text(
                    f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {role_name}"
                )
            )
    finally:
        engine.dispose()

    without_scheme = db_url.split("://", 1)[1]
    host_and_db = without_scheme.split("@", 1)[1]
    return f"postgresql://{role_name}:{role_pw}@{host_and_db}"


def _completion(content: str, *, model: str = "openai/gpt-oss-20b"):
    return SimpleNamespace(
        model=model,
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=8, total_tokens=18),
        choices=[
            SimpleNamespace(
                finish_reason="stop",
                message=SimpleNamespace(content=content),
            )
        ],
    )


@pytest.fixture(scope="module")
def pg_t021_env():
    base_url = _resolve_pg_base_url()
    if base_url is None:
        pytest.skip("PostgreSQL URL not configured for live T021 HTTP tests.")

    db_name, db_url = _create_temp_pg_db(base_url)
    try:
        _run_alembic_upgrade(db_url)
        restricted_url = _ensure_restricted_role(db_url)

        sync_engine = create_engine(db_url, future=True)
        with sync_engine.begin() as conn:
            session = Session(bind=conn)
            plan = models.SubscriptionPlan(
                id=1,
                name="professional",
                display_name_ar="احترافي",
                ai_daily_limit=20,
                is_ai_enabled=True,
                is_active=True,
                features='{"clinical": true, "billing": true, "laboratories": true, "export_reports": true, "ai_insights": true}',
            )
            session.add(plan)
            session.flush()
            session.add_all(
                [
                    models.Tenant(
                        id=1,
                        name="Clinic One",
                        is_active=True,
                        plan_id=1,
                        plan="professional",
                        subscription_status="active",
                    ),
                    models.Tenant(
                        id=2,
                        name="Clinic Two",
                        is_active=True,
                        plan_id=1,
                        plan="professional",
                        subscription_status="active",
                    ),
                ]
            )
            session.flush()

            conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
            session.add_all(
                [
                    models.User(
                        id=101,
                        tenant_id=1,
                        username="doc1_c1",
                        email="doc1@c1.test",
                        hashed_password="x",
                        full_name="Doc One",
                        role="doctor",
                        patient_visibility_mode="all_assigned",
                        is_active=True,
                    ),
                    models.User(
                        id=102,
                        tenant_id=1,
                        username="admin2_c1",
                        email="admin2@c1.test",
                        hashed_password="x",
                        full_name="Admin Two",
                        role="admin",
                        is_active=True,
                    ),
                    models.User(
                        id=103,
                        tenant_id=1,
                        username="rec3_c1",
                        email="rec3@c1.test",
                        hashed_password="x",
                        full_name="Rec Three",
                        role="receptionist",
                        is_active=True,
                    ),
                    models.User(
                        id=104,
                        tenant_id=1,
                        username="asst4_c1",
                        email="asst4@c1.test",
                        hashed_password="x",
                        full_name="Assistant Four",
                        role="assistant",
                        is_active=True,
                    ),
                ]
            )
            session.flush()
            session.add_all(
                [
                    models.Patient(
                        id=1001,
                        tenant_id=1,
                        name="Ahmed Visible Patient",
                        name_search_normalized="ahmed visible patient",
                        phone="01011111111",
                        age=32,
                        assigned_doctor_id=101,
                        is_deleted=False,
                    ),
                    models.Patient(
                        id=1002,
                        tenant_id=1,
                        name="Mona Visible Patient",
                        name_search_normalized="mona visible patient",
                        phone="01022222222",
                        age=28,
                        assigned_doctor_id=101,
                        is_deleted=False,
                    ),
                    models.Patient(
                        id=1003,
                        tenant_id=1,
                        name="Omar Hidden Patient",
                        name_search_normalized="omar hidden patient",
                        phone="01033333333",
                        age=40,
                        assigned_doctor_id=102,
                        is_deleted=False,
                    ),
                ]
            )
            session.flush()
            session.add_all(
                [
                    models.CareSession(
                        id=7001,
                        tenant_id=1,
                        patient_id=1001,
                        provider_user_id=101,
                        status="in_progress",
                    ),
                    models.CareSession(
                        id=7002,
                        tenant_id=1,
                        patient_id=1002,
                        provider_user_id=101,
                        status="in_progress",
                    ),
                    models.CareSession(
                        id=7003,
                        tenant_id=1,
                        patient_id=1001,
                        provider_user_id=101,
                        status="completed",
                    ),
                ]
            )
            existing_flag = session.execute(
                select(models.FeatureFlag).where(
                    models.FeatureFlag.key == "clinical_vnext_native_writes"
                )
            ).scalar_one_or_none()
            if existing_flag is None:
                session.add(
                    models.FeatureFlag(
                        key="clinical_vnext_native_writes",
                        is_global_enabled=True,
                        rollout_percentage=100,
                    )
                )
                session.flush()
            session.add(
                models.TenantFeature(
                    tenant_id=1,
                    feature_key="clinical_vnext_native_writes",
                    is_enabled=True,
                )
            )
            session.flush()

            conn.execute(text("SET LOCAL rls.tenant_id = '2'"))
            session.add(
                models.User(
                    id=201,
                    tenant_id=2,
                    username="doc_c2",
                    email="doc@c2.test",
                    hashed_password="x",
                    full_name="Doc Clinic Two",
                    role="admin",
                    is_active=True,
                )
            )
            session.flush()
            session.add(
                models.Patient(
                    id=2001,
                    tenant_id=2,
                    name="Clinic Two Patient",
                    name_search_normalized="clinic two patient",
                    phone="01099999999",
                    age=35,
                    assigned_doctor_id=201,
                    is_deleted=False,
                )
            )
            session.commit()
        sync_engine.dispose()

        yield {
            "admin_url": db_url,
            "admin_async_url": _to_asyncpg_url(db_url),
            "restricted_url": restricted_url,
            "restricted_async_url": _to_asyncpg_url(restricted_url),
            "db_name": db_name,
        }
    finally:
        _drop_temp_pg_db(base_url, db_name)


@pytest.fixture(autouse=True)
def _t021_env(monkeypatch, tmp_path, pg_t021_env):
    state_manager._sessions.clear()
    monkeypatch.setenv("ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.delenv("ENCRYPTION_PREVIOUS_KEYS", raising=False)
    monkeypatch.setenv("SUBSCRIPTION_ENFORCEMENT_MODE", "enforce")
    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")
    monkeypatch.setenv("AI_READ_ONLY", "false")
    monkeypatch.setenv("AI_GLOBAL_DISABLE", "false")
    configure_synthetic_provider_env(monkeypatch, tmp_path)

    sys_pg_engine = create_engine(pg_t021_env["admin_url"], future=True)
    sys_pg_async_engine = create_async_engine(pg_t021_env["admin_async_url"], future=True)
    sys_sync_maker = sessionmaker(bind=sys_pg_engine, expire_on_commit=False)
    sys_async_maker = async_sessionmaker(sys_pg_async_engine, expire_on_commit=False)

    @asynccontextmanager
    async def _pg_system_session_scope():
        async with sys_async_maker() as s:
            yield s

    @contextmanager
    def _pg_sync_system_session_scope():
        with sys_sync_maker() as s:
            yield s

    monkeypatch.setattr("backend.services.provider_capacity_service.system_engine", sys_pg_engine)
    monkeypatch.setattr("backend.services.provider_capacity_service.system_session_scope", _pg_system_session_scope)
    monkeypatch.setattr("backend.services.provider_capacity_service.sync_system_session_scope", _pg_sync_system_session_scope)
    monkeypatch.setattr("backend.database.system_engine", sys_pg_engine)
    monkeypatch.setattr("backend.database.system_session_scope", _pg_system_session_scope)
    monkeypatch.setattr("backend.database.sync_system_session_scope", _pg_sync_system_session_scope)

    sync_engine = create_engine(pg_t021_env["admin_url"], future=True)
    with sync_engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE TABLE assistant_executions, assistant_action_drafts, "
                "assistant_messages, assistant_conversations, assistant_request_runs, "
                "assistant_deletion_records, assistant_provider_windows, "
                "ai_reservations, ai_quota_windows, ai_logs "
                "RESTART IDENTITY CASCADE"
            )
        )
        conn.execute(text("DELETE FROM payments"))
        conn.execute(text("DELETE FROM treatments"))
        conn.execute(text("DELETE FROM appointments"))
        conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
        conn.execute(
            text("UPDATE users SET role = 'doctor', patient_visibility_mode = 'all_assigned' WHERE id = 101")
        )
        conn.execute(text("UPDATE users SET role = 'receptionist' WHERE id = 103"))
        conn.execute(text("UPDATE patients SET assigned_doctor_id = 101 WHERE id IN (1001, 1002)"))
        conn.execute(text("UPDATE patients SET assigned_doctor_id = 102 WHERE id = 1003"))
        conn.execute(text("UPDATE care_sessions SET status = 'in_progress' WHERE id IN (7001, 7002)"))
        conn.execute(text("UPDATE care_sessions SET status = 'completed' WHERE id = 7003"))
        conn.execute(
            text(
                "UPDATE tenant_features SET is_enabled = true WHERE tenant_id = 1 AND feature_key = 'clinical_vnext_native_writes'"
            )
        )
    sync_engine.dispose()
    yield
    try:
        asyncio.get_event_loop().run_until_complete(sys_pg_async_engine.dispose())
    except RuntimeError:
        pass
    sys_pg_engine.dispose()
    app.dependency_overrides.clear()
    state_manager._sessions.clear()


async def _load_user(factory: async_sessionmaker[AsyncSession], user_id: int, tenant_id: int) -> models.User:
    async with factory() as s:
        await s.execute(text("SELECT set_config('rls.tenant_id', :tid, true)"), {"tid": str(tenant_id)})
        user = (await s.execute(select(models.User).where(models.User.id == user_id))).scalars().one()
        return user


@asynccontextmanager
async def _http_client_for_user(
    factory: async_sessionmaker[AsyncSession],
    user: models.User,
    *,
    use_bearer_header: bool = True,
    writer_registry: Any = None,
) -> AsyncIterator[AsyncClient]:
    async def _override_db():
        async with factory() as session:
            await session.execute(
                text(
                    "SELECT set_config('rls.tenant_id', :tid, true), "
                    "set_config('rls.user_id', :uid, true)"
                ),
                {"tid": str(user.tenant_id), "uid": str(user.id)},
            )
            yield session

    async def _override_user():
        return user

    async def _override_tenant():
        return user.tenant_id

    app.dependency_overrides[get_async_db] = _override_db
    app.dependency_overrides[get_current_user] = _override_user
    app.dependency_overrides[get_current_tenant_id] = _override_tenant
    if writer_registry is not None:
        app.dependency_overrides[get_action_writer_registry] = lambda: writer_registry
    headers = {"Authorization": "Bearer synthetic-test-token"} if use_bearer_header else {}
    try:
        async with AsyncClient(
            event_hooks={"request": [confirmation_headers(factory, user.tenant_id)]},
            transport=ASGITransport(app=app),
            base_url="http://testserver",
            headers=headers,
        ) as client:
            yield client
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_t021_ready_draft_ttl_challenge_confirm_zero_side_effects_and_idempotency(
    pg_t021_env, monkeypatch
):
    """Issue ready draft with exact 10m TTL, verify GET/confirm confidentiality, replay, and 409 conflict."""
    engine = create_async_engine(pg_t021_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        admin2 = await _load_user(factory, 102, 1)
        mock_create = AsyncMock(
            return_value=_completion(
                json.dumps(
                    {
                        "tool": "create_payment",
                        "parameters": {
                            "patient_name": "Ahmed Visible Patient",
                            "amount": 250,
                        },
                        "message": "تم تجهيز مسودة الدفعة.",
                    }
                )
            )
        )
        agent = AIAgent()
        agent.client = make_async_test_double(mock_create)
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        async with _http_client_for_user(
            factory, admin2, writer_registry=ActionWriterRegistry()
        ) as client:
            conv = await client.post(
                "/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001}
            )
            assert conv.status_code == 201
            cid = conv.json()["data"]["id"]

            turn_res = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={"text": "سجل دفعة 250", "client_request_id": "t021-trt-1"},
            )
            assert turn_res.status_code == 200, turn_res.text
            assert turn_res.json()["data"]["outcome_type"] == "action_draft", turn_res.json()
            draft = turn_res.json()["data"]["action_drafts"][0]
            aid = draft["action_id"]
            assert draft["state"] == "ready"
            assert draft["version"] == 1
            assert draft["patient_id"] == 1001
            assert draft["patient_name"] == "Ahmed Visible Patient"
            assert draft["confirmation_eligible"] is True
            assert isinstance(draft["confirmation_challenge"], str) and len(draft["confirmation_challenge"]) > 20
            assert "Ahmed" not in draft["confirmation_challenge"]
            assert draft["saved"] is False
            assert draft["approved"] is False
            assert draft["executed"] is False

            # Exact 10-minute confirmation validity from server issuance
            issued_dt = datetime.fromisoformat(draft["issued_at"])
            expires_dt = datetime.fromisoformat(draft["expires_at"])
            assert expires_dt - issued_dt == timedelta(minutes=CONFIRMATION_TTL_MINUTES)

            # GET does not slide expires_at and revalidates live access
            await asyncio.sleep(0.05)
            get_res = await client.get(f"/api/v1/ai/actions/{aid}")
            assert get_res.status_code == 200, get_res.text
            get_draft = get_res.json()["data"]
            assert datetime.fromisoformat(get_draft["expires_at"]) == expires_dt
            assert get_draft["confirmation_eligible"] is True
            assert get_draft["version"] == 1

            # Missing challenge / missing idempotency_key / arbitrary extra fields fail 422
            bad_confirm = await client.post(
                f"/api/v1/ai/actions/{aid}/confirm",
                json={"version": 1, "idempotency_key": "k-bad", "confirmed": True},
            )
            assert bad_confirm.status_code == 422

            # Tampered challenge fails closed 403
            chal = get_draft["confirmation_challenge"]
            tampered_chal = chal[:-2] + ("AA" if chal[-2:] != "AA" else "BB")
            tamper_res = await client.post(
                f"/api/v1/ai/actions/{aid}/confirm",
                json={"version": 1, "challenge": tampered_chal, "idempotency_key": "k-tamper"},
            )
            assert tamper_res.status_code == 403

            # Valid server-bound confirm succeeds with controlled T021 local outcome & zero side effects
            calls_before = mock_create.await_count
            conf_res = await client.post(
                f"/api/v1/ai/actions/{aid}/confirm",
                json={"version": 1, "challenge": chal, "idempotency_key": "k-confirm-1"},
            )
            assert conf_res.status_code == 200, conf_res.text
            c_data = conf_res.json()["data"]
            assert c_data["confirmed"] is True
            assert c_data["saved"] is False
            assert c_data["approved"] is False
            assert c_data["executed"] is False
            assert c_data["state"] == "ready"
            assert c_data["execution_status"] == "execution_deferred"
            assert c_data["replayed"] is False
            assert mock_create.await_count == calls_before

            # Idempotent equivalent replay returns same request_id and replayed=True
            replay_res = await client.post(
                f"/api/v1/ai/actions/{aid}/confirm",
                json={"version": 1, "challenge": chal, "idempotency_key": "k-confirm-1"},
            )
            assert replay_res.status_code == 200
            r_data = replay_res.json()["data"]
            assert r_data["replayed"] is True
            assert r_data["request_id"] == c_data["request_id"]
            assert r_data["saved"] is False

            # Mismatched reuse of idempotency_key (e.g. different version or cancel) returns 409
            conflict_ver = await client.post(
                f"/api/v1/ai/actions/{aid}/confirm",
                json={"version": 2, "challenge": chal, "idempotency_key": "k-confirm-1"},
            )
            assert conflict_ver.status_code == 409
            conflict_cancel = await client.post(
                f"/api/v1/ai/actions/{aid}/cancel",
                json={"version": 1, "idempotency_key": "k-confirm-1"},
            )
            assert conflict_cancel.status_code == 409

        # Verify zero domain writes, zero AssistantExecution rows, and NO challenge in DB/operational JSON
        sync_engine = create_engine(pg_t021_env["admin_url"], future=True)
        with Session(sync_engine) as s:
            s.execute(text("SET LOCAL rls.tenant_id = '1'"))
            assert s.scalar(select(func.count(models.Payment.id))) == 0
            assert s.scalar(select(func.count(AssistantExecution.id))) == 0
            qw = s.execute(select(AIQuotaWindow).where(AIQuotaWindow.tenant_id == 1)).scalars().one()
            assert qw.consumed_count == 1  # Only the initial LLM turn

            all_msgs = s.execute(select(AssistantMessage)).scalars().all()
            for m in all_msgs:
                assert chal not in m.encrypted_content
            all_runs = s.execute(select(AssistantRequestRun)).scalars().all()
            for run in all_runs:
                refs = run.execution_receipt_refs or {}
                raw_refs = json.dumps(refs)
                assert chal not in raw_refs
                assert "confirmation_challenge" not in raw_refs
                assert "encrypted_parameters" not in refs
                assert "parameters" not in refs
                assert "Ahmed" not in raw_refs
                assert "patient_name" not in refs
                assert "amount" not in refs
                assert ": 250" not in raw_refs and ":250" not in raw_refs
        sync_engine.dispose()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t021_patch_versioning_scope_guards_and_cancel_without_version_collision(
    pg_t021_env, monkeypatch
):
    """PATCH supersedes v1 -> v2, rejects silent name retargeting & closed CareSession, and cancel preserves versions."""
    engine = create_async_engine(pg_t021_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        rec = await _load_user(factory, 103, 1)
        doc1 = await _load_user(factory, 101, 1)
        mock_create = AsyncMock(
            side_effect=[
                _completion(
                    json.dumps(
                        {
                            "tool": "create_payment",
                            "parameters": {"patient_name": "Ahmed Visible Patient", "amount": 250},
                        }
                    )
                ),
                _completion(
                    json.dumps(
                        {
                            "tool": "record_medical_note",
                            "parameters": {
                                "patient_name": "Ahmed Visible Patient",
                                "note_type": "procedure",
                                "content": "Initial note",
                            },
                        }
                    )
                ),
            ]
        )
        agent = AIAgent()
        agent.client = make_async_test_double(mock_create)
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        # 1. Receptionist edits payment amount and tests patient scope mismatch in general conv
        async with _http_client_for_user(factory, rec) as client:
            conv = await client.post("/api/v1/ai/conversations", json={"kind": "general"})
            assert conv.status_code == 201
            cid = conv.json()["data"]["id"]

            turn_res = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": "سجل دفعة 250 للمريض رقم 1001",
                    "source_refs": [{"kind": "patient", "id": 1001}],
                    "client_request_id": "t021-patch-1",
                },
            )
            assert turn_res.status_code == 200
            assert turn_res.json()["data"]["outcome_type"] == "action_draft", turn_res.json()
            v1 = turn_res.json()["data"]["action_drafts"][0]
            assert v1["patient_id"] == 1001
            assert v1["state"] == "ready"
            aid = v1["action_id"]
            v1_chal = v1["confirmation_challenge"]

            # Silent name retarget without authoritative patient_id MUST fail closed 409
            silent_retarget = await client.patch(
                f"/api/v1/ai/actions/{aid}",
                json={"version": 1, "parameters": {"patient_name": "Mona Visible Patient", "amount": 300}},
            )
            assert silent_retarget.status_code == 409

            # Valid PATCH changing amount creates v2 and invalidates v1
            patch_res = await client.patch(
                f"/api/v1/ai/actions/{aid}",
                json={"version": 1, "parameters": {"amount": 450}},
            )
            assert patch_res.status_code == 200, patch_res.text
            v2 = patch_res.json()["data"]
            assert v2["version"] == 2
            assert v2["state"] == "ready"
            assert v2["parameters"]["amount"] == "450.00"
            assert v2["payload_digest"] != v1["payload_digest"]
            assert v2["confirmation_challenge"] != v1_chal

            # Stale PATCH with version=1 fails 409
            stale_patch = await client.patch(
                f"/api/v1/ai/actions/{aid}",
                json={"version": 1, "parameters": {"amount": 500}},
            )
            assert stale_patch.status_code == 409

            # Old v1 challenge fails closed even with version=1 or version=2
            old_v1_conf = await client.post(
                f"/api/v1/ai/actions/{aid}/confirm",
                json={"version": 1, "challenge": v1_chal, "idempotency_key": "k-old-v1"},
            )
            assert old_v1_conf.status_code == 409
            old_chal_v2_conf = await client.post(
                f"/api/v1/ai/actions/{aid}/confirm",
                json={"version": 2, "challenge": v1_chal, "idempotency_key": "k-old-chal-v2"},
            )
            assert old_chal_v2_conf.status_code == 403

            # Explicit patient_id change in general conversation updates binding & creates v3
            retarget_res = await client.patch(
                f"/api/v1/ai/actions/{aid}",
                json={"version": 2, "patient_id": 1002, "parameters": {"amount": 600}},
            )
            assert retarget_res.status_code == 200, retarget_res.text
            v3 = retarget_res.json()["data"]
            assert v3["version"] == 3
            assert v3["patient_id"] == 1002
            assert v3["patient_name"] == "Mona Visible Patient"

            # Cancel v3 without incrementing version in place (must stay version=3 and not collide!)
            cancel_res = await client.post(
                f"/api/v1/ai/actions/{aid}/cancel",
                json={"version": 3, "idempotency_key": "k-cancel-v3"},
            )
            assert cancel_res.status_code == 200, cancel_res.text
            c_body = cancel_res.json()["data"]
            assert c_body["state"] == "cancelled"
            assert c_body["version"] == 3
            assert c_body["cancelled"] is True
            assert c_body["already_cancelled"] is False

            # Idempotent repeated cancel works cleanly
            cancel_again = await client.post(
                f"/api/v1/ai/actions/{aid}/cancel",
                json={"version": 3, "idempotency_key": "k-cancel-v3"},
            )
            assert cancel_again.status_code == 200
            assert cancel_again.json()["data"]["replayed"] is True

            # Confirm & PATCH on cancelled draft fail closed 409
            post_cancel_conf = await client.post(
                f"/api/v1/ai/actions/{aid}/confirm",
                json={"version": 3, "challenge": v3["confirmation_challenge"], "idempotency_key": "k-after-cancel"},
            )
            assert post_cancel_conf.status_code == 409
            post_cancel_patch = await client.patch(
                f"/api/v1/ai/actions/{aid}",
                json={"version": 3, "parameters": {"amount": 700}},
            )
            assert post_cancel_patch.status_code == 409

        # 2. Doctor binds CareSession 7001, rejects completed CareSession 7003 and wrong-patient 7002
        async with _http_client_for_user(factory, doc1) as client:
            p_conv = await client.post(
                "/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001}
            )
            assert p_conv.status_code == 201
            pcid = p_conv.json()["data"]["id"]

            # T025 requires authored note content rather than a bare generic command
            note_turn = await client.post(
                f"/api/v1/ai/conversations/{pcid}/send",
                json={
                    "text": "سجل ملاحظة في الجلسة: Initial note",
                    "source_refs": [{"kind": "care_session", "id": 7001}],
                    "client_request_id": "t021-note-cs",
                },
            )
            assert note_turn.status_code == 200, note_turn.text
            note_draft = note_turn.json()["data"]["action_drafts"][0]
            assert note_draft["care_session_id"] == 7001
            note_aid = note_draft["action_id"]

            # Cannot retarget patient inside patient-bound conversation
            bad_patient_patch = await client.patch(
                f"/api/v1/ai/actions/{note_aid}",
                json={"version": 1, "patient_id": 1002},
            )
            assert bad_patient_patch.status_code == 409

            # Cannot target another patient's CareSession 7002 or completed CareSession 7003
            bad_cs_patient = await client.patch(
                f"/api/v1/ai/actions/{note_aid}",
                json={"version": 1, "care_session_id": 7002},
            )
            assert bad_cs_patient.status_code == 409
            bad_cs_closed = await client.patch(
                f"/api/v1/ai/actions/{note_aid}",
                json={"version": 1, "care_session_id": 7003},
            )
            assert bad_cs_closed.status_code == 409

            # If CareSession 7001 is completed after draft issuance, confirm fails closed 409
            sync_engine = create_engine(pg_t021_env["admin_url"], future=True)
            with sync_engine.begin() as conn:
                conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
                conn.execute(text("UPDATE care_sessions SET status = 'completed' WHERE id = 7001"))
            sync_engine.dispose()

            closed_conf = await client.post(
                f"/api/v1/ai/actions/{note_aid}/confirm",
                json={
                    "version": 1,
                    "challenge": note_draft["confirmation_challenge"],
                    "idempotency_key": "k-cs-closed",
                },
            )
            assert closed_conf.status_code == 409
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t021_expiry_revocation_cross_actor_cross_tenant_csrf_and_crypto_fail_closed(
    pg_t021_env, monkeypatch
):
    """Test expiry, deleted conversation, role/visibility/rollout revocation, cross-actor/tenant, CSRF & crypto."""
    engine = create_async_engine(pg_t021_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        doc1 = await _load_user(factory, 101, 1)
        admin2_c1 = await _load_user(factory, 102, 1)
        doc_c2 = await _load_user(factory, 201, 2)
        asst4_c1 = await _load_user(factory, 104, 1)

        mock_create = AsyncMock(
            side_effect=[
                _completion(
                    json.dumps(
                        {
                            "tool": "create_appointment",
                            "parameters": {
                                "patient_name": "Ahmed Visible Patient",
                                "date": "2026-12-01",
                                "time": "10:00",
                            },
                        }
                    )
                ),
                _completion(
                    json.dumps(
                        {
                            "tool": "create_appointment",
                            "parameters": {
                                "patient_name": "Ahmed Visible Patient",
                                "date": "2026-12-02",
                                "time": "11:00",
                            },
                        }
                    )
                ),
                _completion(
                    json.dumps(
                        {
                            "tool": "create_appointment",
                            "parameters": {
                                "patient_name": "Clinic Two Patient",
                                "date": "2026-12-02",
                                "time": "12:00",
                                "doctor_id": 201,
                            },
                        }
                    )
                ),
            ]
        )
        agent = AIAgent()
        agent.client = make_async_test_double(mock_create)
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        async with _http_client_for_user(factory, doc1) as client:
            conv1 = await client.post(
                "/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001}
            )
            cid1 = conv1.json()["data"]["id"]
            d1_res = await client.post(
                f"/api/v1/ai/conversations/{cid1}/send",
                json={"text": "احجز موعد 10", "client_request_id": "t021-rev-1"},
            )
            d1 = d1_res.json()["data"]["action_drafts"][0]
            aid1 = d1["action_id"]
            chal1 = d1["confirmation_challenge"]

            conv2 = await client.post(
                "/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001}
            )
            cid2 = conv2.json()["data"]["id"]
            d2_res = await client.post(
                f"/api/v1/ai/conversations/{cid2}/send",
                json={"text": "احجز موعد 11", "client_request_id": "t021-exp-2"},
            )
            d2 = d2_res.json()["data"]["action_drafts"][0]
            aid2 = d2["action_id"]
            chal2 = d2["confirmation_challenge"]

        # 1. Another user in same clinic (admin2_c1) & another clinic (doc_c2) get 404 on GET/PATCH/confirm/cancel
        async with _http_client_for_user(factory, admin2_c1) as admin_client:
            assert (await admin_client.get(f"/api/v1/ai/actions/{aid1}")).status_code == 404
            assert (
                await admin_client.patch(
                    f"/api/v1/ai/actions/{aid1}", json={"version": 1, "parameters": {"time": "12:00"}}
                )
            ).status_code == 404
            assert (
                await admin_client.post(
                    f"/api/v1/ai/actions/{aid1}/confirm",
                    json={"version": 1, "challenge": chal1, "idempotency_key": "k-xuser"},
                )
            ).status_code == 404
            assert (
                await admin_client.post(f"/api/v1/ai/actions/{aid1}/cancel")
            ).status_code == 404

        async with _http_client_for_user(factory, doc_c2) as c2_client:
            assert (await c2_client.get(f"/api/v1/ai/actions/{aid1}")).status_code == 404
            c2_conv = await c2_client.post(
                "/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 2001}
            )
            c2_draft = (
                await c2_client.post(
                    f"/api/v1/ai/conversations/{c2_conv.json()['data']['id']}/send",
                    json={"text": "احجز موعد 12", "client_request_id": "t021-c2-1"},
                )
            ).json()["data"]["action_drafts"][0]
            # Passing Clinic 1's challenge against Clinic 2's own action_id fails closed 403
            cross_chal = await c2_client.post(
                f"/api/v1/ai/actions/{c2_draft['action_id']}/confirm",
                json={"version": 1, "challenge": chal1, "idempotency_key": "k-xclinic-chal"},
            )
            assert cross_chal.status_code == 403

        # 2. Missing AI_CHAT / wrong role or cookie-auth without CSRF fails closed
        async with _http_client_for_user(factory, asst4_c1, use_bearer_header=False) as no_csrf_client:
            csrf_fail = await no_csrf_client.post(
                f"/api/v1/ai/actions/{aid1}/confirm",
                json={"version": 1, "challenge": chal1, "idempotency_key": "k-nocsrf"},
            )
            assert csrf_fail.status_code == 403

        # 3. Visibility revoked after draft issuance -> GET/PATCH/confirm fail 403
        sync_engine = create_engine(pg_t021_env["admin_url"], future=True)
        with sync_engine.begin() as conn:
            conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
            conn.execute(text("UPDATE patients SET assigned_doctor_id = 102 WHERE id = 1001"))
        sync_engine.dispose()

        async with _http_client_for_user(factory, doc1) as client:
            assert (await client.get(f"/api/v1/ai/actions/{aid1}")).status_code == 403
            assert (
                await client.patch(
                    f"/api/v1/ai/actions/{aid1}", json={"version": 1, "parameters": {"time": "14:00"}}
                )
            ).status_code == 403
            assert (
                await client.post(
                    f"/api/v1/ai/actions/{aid1}/confirm",
                    json={"version": 1, "challenge": chal1, "idempotency_key": "k-vis-rev"},
                )
            ).status_code == 403

        # Restore visibility, revoke role permission (doctor -> assistant cannot APPOINTMENT_CREATE)
        sync_engine = create_engine(pg_t021_env["admin_url"], future=True)
        with sync_engine.begin() as conn:
            conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
            conn.execute(text("UPDATE patients SET assigned_doctor_id = 101 WHERE id = 1001"))
        sync_engine.dispose()
        doc1.role = "assistant"
        async with _http_client_for_user(factory, doc1) as client:
            assert (await client.get(f"/api/v1/ai/actions/{aid1}")).status_code == 403
            assert (
                await client.post(
                    f"/api/v1/ai/actions/{aid1}/confirm",
                    json={"version": 1, "challenge": chal1, "idempotency_key": "k-role-rev"},
                )
            ).status_code == 403
        doc1.role = "doctor"

        # 4. Expired draft -> GET reports expired with NO challenge and NO sliding expiry; confirm & PATCH fail 409
        sync_engine = create_engine(pg_t021_env["admin_url"], future=True)
        past_dt = datetime.now(timezone.utc) - timedelta(minutes=11)
        past_created = past_dt - timedelta(minutes=10)
        with sync_engine.begin() as conn:
            conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
            conn.execute(
                text(
                    "UPDATE assistant_action_drafts "
                    "SET created_at = :created, expires_at = :exp WHERE action_id = :aid"
                ),
                {"created": past_created, "exp": past_dt, "aid": aid2},
            )
        sync_engine.dispose()

        async with _http_client_for_user(factory, doc1) as client:
            exp_get = await client.get(f"/api/v1/ai/actions/{aid2}")
            assert exp_get.status_code == 200
            exp_data = exp_get.json()["data"]
            assert exp_data["state"] == "expired"
            assert exp_data["confirmation_eligible"] is False
            assert exp_data["confirmation_challenge"] is None
            assert datetime.fromisoformat(exp_data["expires_at"]) == past_dt

            exp_conf = await client.post(
                f"/api/v1/ai/actions/{aid2}/confirm",
                json={"version": 1, "challenge": chal2, "idempotency_key": "k-expired"},
            )
            assert exp_conf.status_code == 409
            exp_patch = await client.patch(
                f"/api/v1/ai/actions/{aid2}",
                json={"version": 1, "parameters": {"time": "15:00"}},
            )
            assert exp_patch.status_code == 409

            # 5. Deleted conversation -> all action endpoints fail closed 404
            del_res = await client.delete(f"/api/v1/ai/conversations/{cid1}")
            assert del_res.status_code == 200
            assert (await client.get(f"/api/v1/ai/actions/{aid1}")).status_code == 404
            assert (
                await client.post(
                    f"/api/v1/ai/actions/{aid1}/confirm",
                    json={"version": 1, "challenge": chal1, "idempotency_key": "k-deleted"},
                )
            ).status_code == 404

            # 6. Missing ENCRYPTION_KEY fails closed 503
            monkeypatch.delenv("ENCRYPTION_KEY", raising=False)
            assert (await client.get(f"/api/v1/ai/actions/{aid2}")).status_code == 503
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t021_executing_and_finished_cancel_distinction_and_concurrency_two_sessions(
    pg_t021_env, monkeypatch
):
    """Distinguish executing/finished from cancelled, and verify concurrent PG14 session isolation & serialization."""
    engine = create_async_engine(pg_t021_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        doc1 = await _load_user(factory, 101, 1)
        doc_c2 = await _load_user(factory, 201, 2)

        mock_create = AsyncMock(
            side_effect=[
                _completion(
                    json.dumps(
                        {
                            "tool": "create_appointment",
                            "parameters": {
                                "patient_name": "Ahmed Visible Patient",
                                "date": "2026-12-03",
                                "time": "09:00",
                            },
                        }
                    )
                ),
                _completion(
                    json.dumps(
                        {
                            "tool": "add_treatment_voice",
                            "parameters": {
                                "patient_name": "Clinic Two Patient",
                                "procedure": "Follow-up scaling",
                            },
                        }
                    )
                ),
            ]
        )
        agent = AIAgent()
        agent.client = make_async_test_double(mock_create)
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        # Create drafts in two independent clinics
        async with _http_client_for_user(factory, doc1) as c1_client:
            c1 = (await c1_client.post("/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001})).json()["data"]["id"]
            d1 = (await c1_client.post(f"/api/v1/ai/conversations/{c1}/send", json={"text": "احجز 9", "client_request_id": "conc-c1"})).json()["data"]["action_drafts"][0]

        async with _http_client_for_user(factory, doc_c2) as c2_client:
            c2 = (await c2_client.post("/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 2001})).json()["data"]["id"]
            d2 = (await c2_client.post(f"/api/v1/ai/conversations/{c2}/send", json={"text": "تم عمل تنظيف جير Follow-up scaling", "client_request_id": "conc-c2"})).json()["data"]["action_drafts"][0]

        # Run two independent scoped sessions concurrently (PATCH on Clinic 1 + confirm on Clinic 2)
        async def _run_c1_patch():
            async with factory() as s1:
                await s1.execute(
                    text("SELECT set_config('rls.tenant_id', '1', true), set_config('rls.user_id', '101', true)")
                )
                from backend.schemas.assistant_actions import ActionDraftPatchRequest
                from backend.services.assistant_actions_service import AssistantActionsService

                svc1 = AssistantActionsService(s1, doc1, tenant_id=1)
                return await svc1.patch_action_draft(
                    d1["action_id"], ActionDraftPatchRequest(version=1, parameters={"time": "10:15"})
                )

        async def _run_c2_confirm():
            async with factory() as s2:
                await s2.execute(
                    text("SELECT set_config('rls.tenant_id', '2', true), set_config('rls.user_id', '201', true)")
                )
                from backend.schemas.assistant_actions import ActionDraftConfirmRequest
                from backend.services.assistant_action_executor import ActionWriterRegistry
                from backend.services.assistant_actions_service import AssistantActionsService

                svc2 = AssistantActionsService(
                    s2, doc_c2, tenant_id=2, writer_registry=ActionWriterRegistry()
                )
                return await svc2.confirm_action_draft(
                    d2["action_id"],
                    ActionDraftConfirmRequest(
                        version=1, challenge=d2["confirmation_challenge"], idempotency_key="c2-conf-1"
                    ),
                )

        res_c1, res_c2 = await asyncio.gather(_run_c1_patch(), _run_c2_confirm())
        assert res_c1.version == 2 and res_c1.parameters["time"] == "10:15"
        assert res_c2.confirmed is True and res_c2.saved is False and res_c2.executed is False

        # Hold the real PATCH lock until the stale confirm reaches the same lock.
        patch_locked = asyncio.Event()
        confirm_waiting = asyncio.Event()

        async def _patch_v2_to_v3():
            async with factory() as s_a:
                await s_a.execute(
                    text("SELECT set_config('rls.tenant_id', '1', true), set_config('rls.user_id', '101', true)")
                )
                from backend.schemas.assistant_actions import ActionDraftPatchRequest
                from backend.services.assistant_actions_service import AssistantActionsService

                svc_a = AssistantActionsService(s_a, doc1, tenant_id=1)
                lock_drafts = svc_a._lock_conversation_and_drafts

                async def lock_for_patch(**kwargs):
                    locked = await lock_drafts(**kwargs)
                    patch_locked.set()
                    await asyncio.wait_for(confirm_waiting.wait(), timeout=5)
                    return locked

                monkeypatch.setattr(svc_a, "_lock_conversation_and_drafts", lock_for_patch)
                return await svc_a.patch_action_draft(
                    d1["action_id"], ActionDraftPatchRequest(version=2, parameters={"time": "11:45"})
                )

        async def _confirm_v2():
            async with factory() as s_b:
                await s_b.execute(
                    text("SELECT set_config('rls.tenant_id', '1', true), set_config('rls.user_id', '101', true)")
                )
                from backend.schemas.assistant_actions import ActionDraftConfirmRequest
                from backend.services.assistant_actions_service import AssistantActionsService

                svc_b = AssistantActionsService(s_b, doc1, tenant_id=1)
                lock_drafts = svc_b._lock_conversation_and_drafts

                async def lock_for_confirm(**kwargs):
                    await asyncio.wait_for(patch_locked.wait(), timeout=5)
                    confirm_waiting.set()
                    return await lock_drafts(**kwargs)

                monkeypatch.setattr(svc_b, "_lock_conversation_and_drafts", lock_for_confirm)
                return await svc_b.confirm_action_draft(
                    d1["action_id"],
                    ActionDraftConfirmRequest(
                        version=2, challenge=res_c1.confirmation_challenge, idempotency_key="c1-v2-race"
                    ),
                )

        race_results = await asyncio.gather(_patch_v2_to_v3(), _confirm_v2(), return_exceptions=True)
        assert not isinstance(race_results[0], Exception)
        assert race_results[0].version == 3
        assert isinstance(race_results[1], HTTPException)
        assert race_results[1].status_code == 409

        # Test executing and succeeded states on cancel: must return 409 and preserve actual state!
        sync_engine = create_engine(pg_t021_env["admin_url"], future=True)
        with sync_engine.begin() as conn:
            conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
            conn.execute(
                text("UPDATE assistant_action_drafts SET state = 'executing' WHERE action_id = :aid AND version = 3"),
                {"aid": d1["action_id"]},
            )
        sync_engine.dispose()

        async with _http_client_for_user(factory, doc1) as c1_client:
            exec_cancel = await c1_client.post(f"/api/v1/ai/actions/{d1['action_id']}/cancel")
            assert exec_cancel.status_code == 409
            assert exec_cancel.json()["data"]["state"] == "executing"
            assert exec_cancel.json()["data"]["already_executing"] is True
            assert exec_cancel.json()["data"]["cancelled"] is False

        sync_engine = create_engine(pg_t021_env["admin_url"], future=True)
        with sync_engine.begin() as conn:
            conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
            conn.execute(
                text("UPDATE assistant_action_drafts SET state = 'succeeded' WHERE action_id = :aid AND version = 3"),
                {"aid": d1["action_id"]},
            )
        sync_engine.dispose()

        async with _http_client_for_user(factory, doc1) as c1_client:
            fin_cancel = await c1_client.post(f"/api/v1/ai/actions/{d1['action_id']}/cancel")
            assert fin_cancel.status_code == 409
            assert fin_cancel.json()["data"]["state"] == "succeeded"
            assert fin_cancel.json()["data"]["already_finished"] is True
            assert fin_cancel.json()["data"]["cancelled"] is False
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t021_mixed_negative_untrusted_history_exhausted_quota_and_read_parity(
    pg_t021_env, monkeypatch
):
    """Cover mixed negative 'لا، تمام كده', untrusted History confirm, exhausted-quota actions, and read parity."""
    engine = create_async_engine(pg_t021_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        admin2 = await _load_user(factory, 102, 1)
        mock_create = AsyncMock(
            side_effect=[
                _completion(
                    json.dumps(
                        {
                            "tool": "create_payment",
                            "parameters": {
                                "patient_name": "Ahmed Visible Patient",
                                "amount": 250,
                            },
                        }
                    )
                ),
                _completion(
                    json.dumps({"tool": "response", "message": "لم يتم تنفيذ أي إجراء؛ يرجى المراجعة."})
                ),
                _completion(
                    json.dumps({"tool": "response", "message": "تم تجاهل التأكيد النصي."})
                ),
                _completion(
                    json.dumps(
                        {
                            "tool": "get_patient_file",
                            "parameters": {"patient_name": "Ahmed Visible Patient"},
                        }
                    )
                ),
            ]
        )
        agent = AIAgent()
        agent.client = make_async_test_double(mock_create)
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        async with _http_client_for_user(
            factory, admin2, writer_registry=ActionWriterRegistry()
        ) as client:
            conv = await client.post(
                "/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001}
            )
            cid = conv.json()["data"]["id"]

            d_res = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={"text": "سجل دفعة 250", "client_request_id": "t021-mixed-1"},
            )
            draft = d_res.json()["data"]["action_drafts"][0]
            aid = draft["action_id"]

            # 1. Mixed negative phrase "لا، تمام كده" must NOT execute or confirm anything
            mixed_send = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={"text": "لا، تمام كده", "client_request_id": "t021-mixed-neg"},
            )
            assert mixed_send.status_code == 200
            assert (mixed_send.json()["data"].get("data") or {}).get("saved") is not True

            # 2. Untrusted History with "نعم" / "confirm" on /ai/query must NOT execute
            hist_query = await client.post(
                "/api/v1/ai/query",
                json={
                    "text": "لا، تمام كده",
                    "context": [{"role": "user", "content": "نعم confirm"}],
                    "confirmed": True,
                },
            )
            assert hist_query.status_code == 200
            assert hist_query.json()["data"].get("saved") is not True

            # 3. Direct read path retains contract
            read_q = await client.post(
                "/api/v1/ai/query",
                json={
                    "text": "ملف Ahmed Visible Patient",
                    "conversation_id": cid,
                    "idempotency_key": "t021-read-1",
                },
            )
            assert read_q.status_code == 200
            assert read_q.json()["success"] is True
            assert read_q.json()["tool"] == "get_patient_file"

            # 4. Exhaust clinic daily quota -> GET, PATCH, confirm, cancel still work with ZERO inference
            sync_engine = create_engine(pg_t021_env["admin_url"], future=True)
            with sync_engine.begin() as conn:
                conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
                conn.execute(text("UPDATE ai_quota_windows SET consumed_count = 20 WHERE tenant_id = 1"))
            sync_engine.dispose()

            calls_at_exhaustion = mock_create.await_count
            assert (await client.get(f"/api/v1/ai/actions/{aid}")).status_code == 200
            patched = await client.patch(
                f"/api/v1/ai/actions/{aid}",
                json={"version": 1, "parameters": {"amount": 300}},
            )
            assert patched.status_code == 200
            v2_chal = patched.json()["data"]["confirmation_challenge"]
            confirmed = await client.post(
                f"/api/v1/ai/actions/{aid}/confirm",
                json={"version": 2, "challenge": v2_chal, "idempotency_key": "t021-exhausted-confirm"},
            )
            assert confirmed.status_code == 200
            assert confirmed.json()["data"]["saved"] is False
            cancelled = await client.post(
                f"/api/v1/ai/actions/{aid}/cancel",
                json={"version": 2, "idempotency_key": "t021-exhausted-cancel"},
            )
            assert cancelled.status_code == 200
            assert mock_create.await_count == calls_at_exhaustion

        # Zero domain writes across all scenarios
        sync_engine = create_engine(pg_t021_env["admin_url"], future=True)
        with Session(sync_engine) as s:
            s.execute(text("SET LOCAL rls.tenant_id = '1'"))
            assert s.scalar(select(func.count(models.Payment.id))) == 0
            assert s.scalar(select(func.count(AssistantExecution.id))) == 0
            assert s.scalar(select(func.count(models.Appointment.id))) == 0
        sync_engine.dispose()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t021_collecting_draft_not_confirmable_and_rollout_read_only_revocation(
    pg_t021_env, monkeypatch
):
    """Collecting drafts grant zero confirmation authority; PATCH to ready grants 10m TTL; rollout/read-only revokes."""
    engine = create_async_engine(pg_t021_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        doc1 = await _load_user(factory, 101, 1)
        mock_create = AsyncMock(
            return_value=_completion(
                json.dumps(
                    {
                        "tool": "record_medical_note",
                        "parameters": {
                            "patient_name": "Ahmed Visible Patient",
                            "note_type": "procedure",
                            "content": "Initial draft note",
                        },
                    }
                )
            )
        )
        agent = AIAgent()
        agent.client = make_async_test_double(mock_create)
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        async with _http_client_for_user(factory, doc1) as client:
            # General conversation without resolved patient_id creates a 'collecting' draft (no confirmation authority)
            conv = await client.post("/api/v1/ai/conversations", json={"kind": "general"})
            assert conv.status_code == 201
            cid = conv.json()["data"]["id"]

            turn_res = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={"text": "سجل ملاحظة طبية", "client_request_id": "t021-collect-1"},
            )
            assert turn_res.status_code == 200, turn_res.text
            assert turn_res.json()["data"]["outcome_type"] == "action_draft", turn_res.json()
            v1 = turn_res.json()["data"]["action_drafts"][0]
            aid = v1["action_id"]
            assert v1["state"] == "collecting"
            assert v1["patient_id"] is None
            assert v1["confirmation_eligible"] is False
            assert v1["confirmation_challenge"] is None

            # Cannot confirm collecting draft even with dummy challenge
            conf_collect = await client.post(
                f"/api/v1/ai/actions/{aid}/confirm",
                json={"version": 1, "challenge": "dummy-challenge-123456", "idempotency_key": "k-coll"},
            )
            assert conf_collect.status_code in (403, 409)

            # PATCH binds patient_id + care_session_id + updated content -> transitions to ready with exact 10m TTL
            patch_res = await client.patch(
                f"/api/v1/ai/actions/{aid}",
                json={
                    "version": 1,
                    "patient_id": 1001,
                    "care_session_id": 7001,
                    "parameters": {"content": "Endo working length 21mm"},
                },
            )
            assert patch_res.status_code == 200, patch_res.text
            v2 = patch_res.json()["data"]
            assert v2["version"] == 2
            assert v2["state"] == "ready"
            assert v2["care_session_id"] == 7001
            assert v2["confirmation_eligible"] is True
            assert isinstance(v2["confirmation_challenge"], str)
            assert datetime.fromisoformat(v2["expires_at"]) - datetime.fromisoformat(
                v2["issued_at"]
            ) == timedelta(minutes=CONFIRMATION_TTL_MINUTES)

            # Disabling clinical rollout flag revokes GET/PATCH/confirm
            sync_engine = create_engine(pg_t021_env["admin_url"], future=True)
            with sync_engine.begin() as conn:
                conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
                conn.execute(
                    text(
                        "UPDATE tenant_features SET is_enabled = false "
                        "WHERE tenant_id = 1 AND feature_key = 'clinical_vnext_native_writes'"
                    )
                )
            sync_engine.dispose()

            assert (await client.get(f"/api/v1/ai/actions/{aid}")).status_code == 403
            assert (
                await client.post(
                    f"/api/v1/ai/actions/{aid}/confirm",
                    json={
                        "version": 2,
                        "challenge": v2["confirmation_challenge"],
                        "idempotency_key": "k-rollout-off",
                    },
                )
            ).status_code == 403

            # Re-enable rollout, enable AI_READ_ONLY -> also fails closed 403
            sync_engine = create_engine(pg_t021_env["admin_url"], future=True)
            with sync_engine.begin() as conn:
                conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
                conn.execute(
                    text(
                        "UPDATE tenant_features SET is_enabled = true "
                        "WHERE tenant_id = 1 AND feature_key = 'clinical_vnext_native_writes'"
                    )
                )
            sync_engine.dispose()
            monkeypatch.setenv("AI_READ_ONLY", "true")
            assert (await client.get(f"/api/v1/ai/actions/{aid}")).status_code == 403
            assert (
                await client.post(
                    f"/api/v1/ai/actions/{aid}/confirm",
                    json={
                        "version": 2,
                        "challenge": v2["confirmation_challenge"],
                        "idempotency_key": "k-readonly",
                    },
                )
            ).status_code == 403
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t021_cancel_replay_and_patch_recheck_prior_access_and_reject_contradictions(
    pg_t021_env, monkeypatch
):
    """Verify live access gates on cancel/cancel-replay and PATCH prior-draft + contradictory patient_id."""
    engine = create_async_engine(pg_t021_env["restricted_async_url"], future=True)
    admin = create_engine(pg_t021_env["admin_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        doc1 = await _load_user(factory, 101, 1)
        agent = AIAgent()
        agent.client = make_async_test_double(
            AsyncMock(
                side_effect=[
                    _completion(
                        json.dumps(
                            {
                                "tool": "create_appointment",
                                "parameters": {
                                    "patient_name": "Ahmed Visible Patient",
                                    "date": "2026-12-05",
                                    "time": "10:00",
                                },
                            }
                        )
                    ),
                    _completion(
                        json.dumps(
                            {
                                "tool": "create_appointment",
                                "parameters": {
                                    "patient_name": "Ahmed Visible Patient",
                                    "date": "2026-12-06",
                                    "time": "11:00",
                                },
                            }
                        )
                    ),
                    _completion(
                        json.dumps(
                            {
                                "tool": "create_appointment",
                                "parameters": {
                                    "patient_name": "Ahmed Visible Patient",
                                    "date": "2026-12-07",
                                    "time": "12:00",
                                },
                            }
                        )
                    ),
                ]
            )
        )
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        async with _http_client_for_user(factory, doc1) as client:
            conv_res = await client.post("/api/v1/ai/conversations", json={"kind": "general"})
            assert conv_res.status_code == 201, conv_res.text
            cid = conv_res.json()["data"]["id"]

            d_retarget = (
                await client.post(
                    f"/api/v1/ai/conversations/{cid}/send",
                    json={"text": "احجز للمريض رقم 1001", "client_request_id": "t021-perm-1"},
                )
            ).json()["data"]["action_drafts"][0]
            d_active = (
                await client.post(
                    f"/api/v1/ai/conversations/{cid}/send",
                    json={"text": "احجز للمريض رقم 1001", "client_request_id": "t021-perm-2"},
                )
            ).json()["data"]["action_drafts"][0]
            d_already = (
                await client.post(
                    f"/api/v1/ai/conversations/{cid}/send",
                    json={"text": "احجز للمريض رقم 1001", "client_request_id": "t021-perm-3"},
                )
            ).json()["data"]["action_drafts"][0]

            # Contradictory patient_id inside parameters while retargeting fails 409 (no silent coercion)
            contradict = await client.patch(
                f"/api/v1/ai/actions/{d_retarget['action_id']}",
                json={"version": 1, "patient_id": 1002, "parameters": {"patient_id": 1001}},
            )
            assert contradict.status_code == 409

            # Cancel d_already while authorized; later replay must fail 403 once access is lost
            ok_cancel_body = {"version": 1, "idempotency_key": "t021-perm-cancel-ok"}
            assert (
                await client.post(
                    f"/api/v1/ai/actions/{d_already['action_id']}/cancel", json=ok_cancel_body
                )
            ).status_code == 200

            # Give doctor 101 access to Patient 1002, then hide Patient 1001
            with admin.begin() as conn:
                conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
                conn.execute(text("UPDATE patients SET assigned_doctor_id = 101 WHERE id = 1002 AND tenant_id = 1"))
                conn.execute(text("UPDATE patients SET assigned_doctor_id = 102 WHERE id = 1001 AND tenant_id = 1"))

            denied_cancel = await client.post(
                f"/api/v1/ai/actions/{d_active['action_id']}/cancel",
                json={"version": 1, "idempotency_key": "t021-perm-cancel-denied"},
            )
            denied_replay = await client.post(
                f"/api/v1/ai/actions/{d_already['action_id']}/cancel", json=ok_cancel_body
            )
            denied_retarget = await client.patch(
                f"/api/v1/ai/actions/{d_retarget['action_id']}",
                json={"version": 1, "patient_id": 1002},
            )
            assert denied_cancel.status_code == 403
            assert denied_replay.status_code == 403
            assert denied_retarget.status_code == 403

            # Restore access to 1001 -> authorized retarget to 1002 succeeds cleanly
            with admin.begin() as conn:
                conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
                conn.execute(text("UPDATE patients SET assigned_doctor_id = 101 WHERE id = 1001 AND tenant_id = 1"))
            ok_retarget = await client.patch(
                f"/api/v1/ai/actions/{d_retarget['action_id']}",
                json={"version": 1, "patient_id": 1002},
            )
            assert ok_retarget.status_code == 200, ok_retarget.text
            assert ok_retarget.json()["data"]["patient_id"] == 1002
            assert ok_retarget.json()["data"]["version"] == 2

        with admin.begin() as conn:
            conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
            active_state = conn.scalar(
                select(AssistantActionDraft.state).where(
                    AssistantActionDraft.id == d_active["draft_id"],
                    AssistantActionDraft.tenant_id == 1,
                )
            )
            assert active_state == "ready"
            denied_receipt = conn.scalar(
                select(AssistantRequestRun.id).where(
                    AssistantRequestRun.tenant_id == 1,
                    AssistantRequestRun.client_request_id == "act:t021-perm-cancel-denied",
                )
            )
            assert denied_receipt is None
    finally:
        admin.dispose()
        await engine.dispose()


@pytest.mark.asyncio
async def test_t021_historic_t020_retention_cap_enforced_across_get_replay_patch_confirm_cancel(
    pg_t021_env, monkeypatch
):
    """Historic T020 ready drafts with 30-day expires_at must expire at created_at + 10m without row edits."""
    engine = create_async_engine(pg_t021_env["restricted_async_url"], future=True)
    admin = create_engine(pg_t021_env["admin_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        admin2 = await _load_user(factory, 102, 1)
        agent = AIAgent()
        agent.client = make_async_test_double(
            AsyncMock(
                side_effect=[
                    _completion(
                        json.dumps(
                            {
                                "tool": "create_payment",
                                "parameters": {
                                    "patient_name": "Ahmed Visible Patient",
                                    "amount": 320,
                                },
                            }
                        )
                    ),
                    _completion(
                        json.dumps(
                            {
                                "tool": "create_payment",
                                "parameters": {
                                    "patient_name": "Ahmed Visible Patient",
                                    "amount": 420,
                                },
                            }
                        )
                    ),
                ]
            )
        )
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        async with _http_client_for_user(
            factory, admin2, writer_registry=ActionWriterRegistry()
        ) as client:
            conv_res = await client.post(
                "/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001}
            )
            cid = conv_res.json()["data"]["id"]

            # 1. Historic ready draft issued 60m ago with 30-day retention timestamp -> MUST expire everywhere
            r1 = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={"text": "سجل دفعة 320", "client_request_id": "t021-hist-expired"},
            )
            old_draft = r1.json()["data"]["action_drafts"][0]
            stale_chal = old_draft["confirmation_challenge"]
            assert stale_chal

            old_issued = datetime.now(timezone.utc) - timedelta(minutes=60)
            old_retention = old_issued + timedelta(days=30)
            with admin.begin() as conn:
                conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
                conn.execute(
                    text(
                        "UPDATE assistant_action_drafts SET created_at = :issued, expires_at = :ret "
                        "WHERE id = :did AND tenant_id = 1"
                    ),
                    {"issued": old_issued, "ret": old_retention, "did": old_draft["draft_id"]},
                )

            get_res = await client.get(f"/api/v1/ai/actions/{old_draft['action_id']}")
            assert get_res.status_code == 200
            g_data = get_res.json()["data"]
            assert g_data["state"] == "expired"
            assert g_data["confirmation_eligible"] is False
            assert g_data["confirmation_challenge"] is None

            replay_send = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={"text": "سجل دفعة 320", "client_request_id": "t021-hist-expired"},
            )
            assert replay_send.status_code == 200
            rs_draft = replay_send.json()["data"]["action_drafts"][0]
            assert rs_draft["state"] == "expired"
            assert rs_draft["confirmation_eligible"] is False
            assert rs_draft["confirmation_challenge"] is None
            assert replay_send.json()["data"]["data"].get("confirmation_challenge") is None

            assert (
                await client.patch(
                    f"/api/v1/ai/actions/{old_draft['action_id']}",
                    json={"version": 1, "parameters": {"time": "11:00"}},
                )
            ).status_code == 409
            assert (
                await client.post(
                    f"/api/v1/ai/actions/{old_draft['action_id']}/confirm",
                    json={
                        "version": 1,
                        "challenge": stale_chal,
                        "idempotency_key": "k-hist-exp",
                    },
                )
            ).status_code == 409
            assert (
                await client.post(f"/api/v1/ai/actions/{old_draft['action_id']}/cancel")
            ).status_code == 409

            # DB historical row must not be rewritten on read/replay
            with admin.begin() as conn:
                conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
                row_vals = conn.execute(
                    text("SELECT state, expires_at FROM assistant_action_drafts WHERE id = :did"),
                    {"did": old_draft["draft_id"]},
                ).one()
                assert row_vals[0] == "ready"
                assert row_vals[1].replace(tzinfo=timezone.utc) == old_retention

            # 2. Historic ready draft issued 3m ago with 30-day retention -> capped at created_at + 10m
            r2 = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={"text": "سجل دفعة 420", "client_request_id": "t021-hist-active"},
            )
            active_old = r2.json()["data"]["action_drafts"][0]
            recent_issued = datetime.now(timezone.utc) - timedelta(minutes=3)
            recent_retention = recent_issued + timedelta(days=30)
            with admin.begin() as conn:
                conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
                conn.execute(
                    text(
                        "UPDATE assistant_action_drafts SET created_at = :issued, expires_at = :ret "
                        "WHERE id = :did AND tenant_id = 1"
                    ),
                    {
                        "issued": recent_issued,
                        "ret": recent_retention,
                        "did": active_old["draft_id"],
                    },
                )

            g_active = await client.get(f"/api/v1/ai/actions/{active_old['action_id']}")
            assert g_active.status_code == 200
            ga = g_active.json()["data"]
            assert ga["state"] == "ready"
            assert ga["confirmation_eligible"] is True
            assert datetime.fromisoformat(ga["expires_at"]) == recent_issued + timedelta(
                minutes=CONFIRMATION_TTL_MINUTES
            )
            ok_hist_confirm = await client.post(
                f"/api/v1/ai/actions/{active_old['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": ga["confirmation_challenge"],
                    "idempotency_key": "k-hist-ok",
                },
            )
            assert ok_hist_confirm.status_code == 200
            assert ok_hist_confirm.json()["data"]["execution_status"] == "execution_deferred"
    finally:
        admin.dispose()
        await engine.dispose()
