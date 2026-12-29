"""Live PostgreSQL 14 end-to-end tests for T025: Reviewed Clinical Note at Correct Storage Location (Slice A05)."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import uuid
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timezone
from typing import AsyncIterator
from unittest.mock import AsyncMock

import psycopg2
import pytest
from cryptography.fernet import Fernet
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session, sessionmaker

from backend import models
from backend.ai.agent.core import AIAgent
from backend.ai.agent.state_manager import state_manager
from backend.core.tenancy import get_current_tenant_id
from backend.database import get_async_db
from backend.main import app
from backend.models.ai_accounting import AIQuotaWindow
from backend.models.assistant import (
    AssistantExecution,
    AssistantRequestRun,
)
from backend.models.clinical_core import (
    CareSession,
    CareSessionProcedure,
    ClinicalEvent,
    ClinicalWorkItem,
    ClinicalWorkItemTarget,
)
from backend.routers.auth.dependencies import get_current_user
from backend.scripts import preflight_migrations
from backend.schemas.assistant_actions import ActionDraftConfirmRequest
from backend.services.assistant_action_executor import (
    PRODUCTION_ACTION_WRITER_REGISTRY,
    SUPPLIER_COMPOSABILITY_INVENTORY,
    ActionExecutor,
)
from backend.services.assistant_conversations_service import _bind_postgres_rls_context
from backend.tests.provider_profile_test_helper import (
    configure_synthetic_provider_env,
    make_async_test_double,
)
from backend.utils.patient_search_normalization import (
    normalize_patient_name_for_search,
    patient_phone_search_hash,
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
    db_name = f"dentix_t025_{uuid.uuid4().hex[:10]}"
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
    role_name = "dentix_t025_restricted"
    role_pw = "dentix_t025_pw"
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


@pytest.fixture(scope="module")
def pg_t025_env():
    base_url = _resolve_pg_base_url()
    if base_url is None:
        pytest.skip("PostgreSQL URL not configured for live T025 tests.")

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
                ai_daily_limit=50,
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
                        name="T025 Clinic One",
                        timezone="Africa/Cairo",
                        is_active=True,
                        plan_id=1,
                        plan="professional",
                        subscription_status="active",
                    ),
                    models.Tenant(
                        id=2,
                        name="T025 Clinic Two",
                        timezone="Africa/Cairo",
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
                        username="doc1_t025",
                        email="doc1@t025.test",
                        hashed_password="x",
                        full_name="Dr. First T025",
                        role="doctor",
                        patient_visibility_mode="all_assigned",
                        is_active=True,
                        is_deleted=False,
                    ),
                    models.User(
                        id=102,
                        tenant_id=1,
                        username="doc2_t025",
                        email="doc2@t025.test",
                        hashed_password="x",
                        full_name="Dr. Second T025",
                        role="doctor",
                        patient_visibility_mode="all_assigned",
                        is_active=True,
                        is_deleted=False,
                    ),
                    models.User(
                        id=103,
                        tenant_id=1,
                        username="rec3_t025",
                        email="rec3@t025.test",
                        hashed_password="x",
                        full_name="Receptionist T025",
                        role="receptionist",
                        is_active=True,
                        is_deleted=False,
                    ),
                    models.User(
                        id=104,
                        tenant_id=1,
                        username="asst4_t025",
                        email="asst4@t025.test",
                        hashed_password="x",
                        full_name="Assistant T025",
                        role="assistant",
                        is_active=True,
                        is_deleted=False,
                    ),
                    models.User(
                        id=105,
                        tenant_id=1,
                        username="admin5_t025",
                        email="admin5@t025.test",
                        hashed_password="x",
                        full_name="Admin T025",
                        role="admin",
                        patient_visibility_mode="clinic_all",
                        is_active=True,
                        is_deleted=False,
                    ),
                ]
            )
            session.flush()

            conn.execute(text("SET LOCAL rls.tenant_id = '2'"))
            session.add(
                models.User(
                    id=201,
                    tenant_id=2,
                    username="doc_c2_t025",
                    email="doc201@t025.test",
                    hashed_password="x",
                    full_name="Dr. Clinic Two",
                    role="doctor",
                    patient_visibility_mode="all_assigned",
                    is_active=True,
                    is_deleted=False,
                )
            )
            session.flush()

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
            session.add_all(
                [
                    models.TenantFeature(
                        tenant_id=1,
                        feature_key="clinical_vnext_native_writes",
                        is_enabled=True,
                    ),
                    models.TenantFeature(
                        tenant_id=2,
                        feature_key="clinical_vnext_native_writes",
                        is_enabled=True,
                    ),
                ]
            )
            session.flush()
            conn.execute(text("SELECT setval('users_id_seq', 300, true)"))
            session.commit()
        sync_engine.dispose()

        yield {
            "admin_url": db_url,
            "admin_async_url": _to_asyncpg_url(db_url),
            "restricted_async_url": _to_asyncpg_url(restricted_url),
        }
    finally:
        _drop_temp_pg_db(base_url, db_name)


@pytest.fixture(autouse=True)
def _env_and_state(pg_t025_env, monkeypatch, tmp_path):
    monkeypatch.setenv("ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.delenv("ENCRYPTION_PREVIOUS_KEYS", raising=False)
    monkeypatch.setenv("CLINICAL_V2_ROLLOUT_MODE", "all")
    monkeypatch.setenv("SUBSCRIPTION_ENFORCEMENT_MODE", "enforce")
    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")
    monkeypatch.setenv("AI_READ_ONLY", "false")
    monkeypatch.setenv("AI_GLOBAL_DISABLE", "false")
    configure_synthetic_provider_env(monkeypatch, tmp_path)

    state_manager._sessions.clear()

    admin_url = pg_t025_env["admin_url"]
    sys_pg_engine = create_engine(admin_url, future=True)
    sys_pg_async_engine = create_async_engine(pg_t025_env["admin_async_url"], future=True)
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

    with sys_pg_engine.begin() as conn:
        for tbl in (
            "assistant_executions",
            "assistant_action_drafts",
            "assistant_request_runs",
            "assistant_messages",
            "assistant_conversations",
            "assistant_deletion_records",
            "assistant_provider_windows",
            "ai_reservations",
            "ai_quota_windows",
            "ai_logs",
            "clinical_events",
            "care_session_procedures",
            "care_sessions",
            "clinical_work_item_targets",
            "clinical_work_items",
            "domain_events",
            "patients",
        ):
            conn.execute(text(f"DELETE FROM {tbl}"))

        conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
        conn.execute(
            text(
                "UPDATE users SET is_active = true, role = 'doctor' WHERE id = 101 AND tenant_id = 1"
            )
        )
        conn.execute(
            text(
                "UPDATE tenants SET is_active = true, plan_id = 1, subscription_status = 'active' WHERE id = 1"
            )
        )
        conn.execute(
            text(
                "UPDATE feature_flags SET is_global_enabled = true, rollout_percentage = 100 "
                "WHERE key = 'clinical_vnext_native_writes'"
            )
        )
        conn.execute(
            text(
                "UPDATE tenant_features SET is_enabled = true "
                "WHERE tenant_id = 1 AND feature_key = 'clinical_vnext_native_writes'"
            )
        )

        now = datetime.now(timezone.utc)
        session = Session(bind=conn)
        session.add_all(
            [
                models.Patient(
                    id=1001,
                    tenant_id=1,
                    name="Ahmed Visible",
                    name_search_normalized=normalize_patient_name_for_search("Ahmed Visible"),
                    phone="01011111111",
                    phone_search_hash=patient_phone_search_hash("01011111111"),
                    age=32,
                    notes="Baseline chart note.",
                    assigned_doctor_id=101,
                    is_deleted=False,
                ),
                models.Patient(
                    id=1002,
                    tenant_id=1,
                    name="Omar Hidden",
                    name_search_normalized=normalize_patient_name_for_search("Omar Hidden"),
                    phone="01022222222",
                    phone_search_hash=patient_phone_search_hash("01022222222"),
                    age=41,
                    assigned_doctor_id=102,
                    is_deleted=False,
                ),
            ]
        )
        session.flush()

        # Clinical work items: 8001 eligible RCT on #36, 8002 cancelled, 8003 finding
        session.add_all(
            [
                ClinicalWorkItem(
                    id=8001,
                    tenant_id=1,
                    patient_id=1001,
                    kind="procedure",
                    code="RCT-36",
                    status="in_progress",
                    created_by_user_id=101,
                ),
                ClinicalWorkItem(
                    id=8002,
                    tenant_id=1,
                    patient_id=1001,
                    kind="procedure",
                    code="FIL-14",
                    status="cancelled",
                    created_by_user_id=101,
                ),
                ClinicalWorkItem(
                    id=8003,
                    tenant_id=1,
                    patient_id=1001,
                    kind="finding",
                    code="OBS-36",
                    status="completed",
                    created_by_user_id=101,
                ),
            ]
        )
        session.flush()
        session.add(
            ClinicalWorkItemTarget(
                id=8501,
                tenant_id=1,
                work_item_id=8001,
                target_kind="tooth",
                tooth_key="36",
            )
        )
        session.flush()

        # Sessions: 7001 in_progress, 7003 completed, 7004 paused, 7005 completed-on-1002
        session.add_all(
            [
                CareSession(
                    id=7001,
                    tenant_id=1,
                    patient_id=1001,
                    provider_user_id=101,
                    recorded_by_user_id=101,
                    status="in_progress",
                    started_at=now,
                    created_at=now,
                    actual_visit_date=now,
                    notes="Session 7001 initial note.",
                ),
                CareSession(
                    id=7003,
                    tenant_id=1,
                    patient_id=1001,
                    provider_user_id=101,
                    recorded_by_user_id=101,
                    status="completed",
                    started_at=now,
                    finished_at=now,
                    created_at=now,
                    actual_visit_date=now,
                    notes="Finalized visit 7003 original note.",
                ),
                CareSession(
                    id=7004,
                    tenant_id=1,
                    patient_id=1001,
                    provider_user_id=101,
                    recorded_by_user_id=101,
                    status="paused",
                    started_at=now,
                    created_at=now,
                    actual_visit_date=now,
                    notes="Paused session 7004 initial note.",
                ),
                CareSession(
                    id=7002,
                    tenant_id=1,
                    patient_id=1002,
                    provider_user_id=102,
                    recorded_by_user_id=102,
                    status="in_progress",
                    started_at=now,
                    created_at=now,
                    actual_visit_date=now,
                ),
            ]
        )
        session.flush()
        session.add_all(
            [
                CareSessionProcedure(
                    id=9001,
                    tenant_id=1,
                    care_session_id=7001,
                    work_item_id=8001,
                    procedure_notes="Baseline endo shaping.",
                ),
                CareSessionProcedure(
                    id=9002,
                    tenant_id=1,
                    care_session_id=7003,
                    work_item_id=8001,
                    procedure_notes="Finalized visit procedure note.",
                ),
            ]
        )
        session.flush()

        conn.execute(text("SET LOCAL rls.tenant_id = '2'"))
        session.add(
            models.Patient(
                id=2001,
                tenant_id=2,
                name="Clinic Two Patient",
                name_search_normalized=normalize_patient_name_for_search("Clinic Two Patient"),
                phone="01999999999",
                phone_search_hash=patient_phone_search_hash("01999999999"),
                age=29,
                assigned_doctor_id=201,
                is_deleted=False,
            )
        )
        session.flush()
        conn.execute(text("SELECT setval('patients_id_seq', 3000, true)"))
        conn.execute(text("SELECT setval('care_sessions_id_seq', 7500, true)"))
        conn.execute(text("SELECT setval('care_session_procedures_id_seq', 9500, true)"))
        conn.execute(text("SELECT setval('clinical_work_items_id_seq', 8900, true)"))
        conn.execute(text("SELECT setval('clinical_events_id_seq', 10000, true)"))
        session.commit()
    app.dependency_overrides.clear()
    yield
    try:
        asyncio.get_event_loop().run_until_complete(sys_pg_async_engine.dispose())
    except RuntimeError:
        pass
    sys_pg_engine.dispose()
    app.dependency_overrides.clear()


def _completion(content: str) -> object:
    from types import SimpleNamespace

    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                finish_reason="stop",
                message=SimpleNamespace(content=content, tool_calls=[]),
            )
        ],
        usage=SimpleNamespace(prompt_tokens=15, completion_tokens=10, total_tokens=25),
    )


async def _load_user(
    factory: async_sessionmaker[AsyncSession], user_id: int, tenant_id: int
) -> models.User:
    async with factory() as s:
        await s.execute(
            text(
                "SELECT set_config('rls.tenant_id', :tid, true), set_config('rls.user_id', :uid, true)"
            ),
            {"tid": str(tenant_id), "uid": str(user_id)},
        )
        return (await s.execute(select(models.User).where(models.User.id == user_id))).scalars().one()


async def _quota_used_units(
    factory: async_sessionmaker[AsyncSession], *, tenant_id: int = 1
) -> int:
    async with factory() as s:
        await s.execute(
            text("SELECT set_config('rls.tenant_id', :tid, true)"),
            {"tid": str(tenant_id)},
        )
        rows = (
            await s.execute(
                select(
                    AIQuotaWindow.consumed_count,
                    AIQuotaWindow.reserved_count,
                    AIQuotaWindow.uncertain_count,
                ).where(AIQuotaWindow.tenant_id == tenant_id)
            )
        ).all()
        return int(sum(int(c or 0) + int(r or 0) + int(u or 0) for c, r, u in rows))


@asynccontextmanager
async def _http_client_for_user(
    factory: async_sessionmaker[AsyncSession],
    user: models.User,
) -> AsyncIterator[AsyncClient]:
    async def _override_db():
        async with factory() as session:
            @event.listens_for(session.sync_session, "after_begin")
            def _rebind_rls(_sess, _tx, connection):
                connection.execute(
                    text(
                        "SELECT set_config('rls.tenant_id', :tid, true), "
                        "set_config('rls.user_id', :uid, true)"
                    ),
                    {"tid": str(user.tenant_id), "uid": str(user.id)},
                )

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
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://127.0.0.1:8000",
            headers={"Authorization": "Bearer synthetic-t025-token"},
        ) as client:
            yield client
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_t025_contract_and_text_confirmation_never_executes():
    """Only record_medical_note is newly added to PRODUCTION_ACTION_WRITER_REGISTRY and T026+ remain deferred."""
    assert set(PRODUCTION_ACTION_WRITER_REGISTRY.list_registered_tools()) == {
        "create_patient",
        "create_appointment",
        "smart_book_appointment",
        "record_medical_note",
        "create_payment",
        "add_treatment_voice",
        "add_treatment",
        "update_tooth_status",
        "learn_clinic_info",
        "forget_info",
    }
    entry = SUPPLIER_COMPOSABILITY_INVENTORY["record_medical_note"]
    assert entry.supports_commit_false is True
    assert entry.has_internal_commit is False
    assert entry.has_external_io is False


@pytest.mark.asyncio
async def test_t025_active_and_paused_session_append_and_privacy_zero_leak(
    pg_t025_env, monkeypatch, caplog
):
    """Active/paused care_session note drafts append atomically, preserve original notes, and leak zero PII in logs/receipts."""
    engine = create_async_engine(pg_t025_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    active_wording = "No active bleeding; suspected cracked cusp on #36; pocket depth 4 mm"
    paused_wording = "Paused note: patient resting, sensitivity reduced by 50 %"

    try:
        doc1 = await _load_user(factory, 101, 1)
        agent = AIAgent()
        agent.client = make_async_test_double(
            AsyncMock(
                side_effect=[
                    _completion(
                        json.dumps(
                            {
                                "tool": "record_medical_note",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "note_type": "diagnosis",
                                    "content": active_wording,
                                    "tooth_number": "36",
                                },
                            }
                        )
                    ),
                    _completion(
                        json.dumps(
                            {
                                "tool": "record_medical_note",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "note_type": "followup",
                                    "content": paused_wording,
                                },
                            }
                        )
                    ),
                ]
            )
        )
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        caplog.set_level(logging.DEBUG)
        async with _http_client_for_user(factory, doc1) as client:
            conv_res = await client.post(
                "/api/v1/ai/conversations",
                json={"kind": "patient", "patient_id": 1001},
            )
            assert conv_res.status_code == 201
            cid = conv_res.json()["data"]["id"]

            # 1. Active CareSession 7001
            turn1 = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": f"Record note for tooth 36: {active_wording}",
                    "source_refs": [{"kind": "care_session", "id": 7001}],
                    "client_request_id": "t025-active-1",
                },
            )
            assert turn1.status_code == 200, turn1.text
            draft1 = turn1.json()["data"]["action_drafts"][0]
            assert draft1["state"] == "ready"
            assert draft1["care_session_id"] == 7001
            assert draft1["storage_location"] == "care_session"
            assert draft1["tooth_key"] == "36"
            assert draft1["reviewed_note_content"] == active_wording
            assert draft1["confirmation_eligible"] is True
            assert draft1["saved"] is False

            # Text confirm phrase NEVER persists a note
            text_conf = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={"text": "نعم", "client_request_id": "t025-text-conf"},
            )
            assert text_conf.status_code == 200
            assert text_conf.json()["data"]["action_drafts"][0]["saved"] is False

            # Confirm active session note
            used_before = await _quota_used_units(factory, tenant_id=1)

            conf1 = await client.post(
                f"/api/v1/ai/actions/{draft1['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": draft1["confirmation_challenge"],
                    "idempotency_key": "t025-conf-active-1",
                },
            )
            assert conf1.status_code == 200, conf1.text
            c1_data = conf1.json()["data"]
            assert c1_data["saved"] is True
            assert c1_data["executed"] is True
            assert c1_data["target_entity_type"] == "care_session"
            assert c1_data["target_entity_id"] == "7001"
            assert c1_data["outcome_code"] == "medical_note_recorded"

            # Idempotent replay consumes 0 extra quota
            replay1 = await client.post(
                f"/api/v1/ai/actions/{draft1['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": draft1["confirmation_challenge"],
                    "idempotency_key": "t025-conf-active-1",
                },
            )
            assert replay1.status_code == 200
            assert replay1.json()["data"]["replayed"] is True

            assert await _quota_used_units(factory, tenant_id=1) == used_before

            # Read via canonical manual care session endpoint
            cs_get = await client.get("/api/v1/patients/1001/care-sessions/7001")
            assert cs_get.status_code == 200, cs_get.text
            cs_notes = cs_get.json()["data"]["notes"]
            assert "Session 7001 initial note." in cs_notes
            assert active_wording in cs_notes

            # 2. Paused CareSession 7004
            turn2 = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": paused_wording,
                    "source_refs": [{"kind": "care_session", "id": 7004}],
                    "client_request_id": "t025-paused-1",
                },
            )
            assert turn2.status_code == 200
            draft2 = turn2.json()["data"]["action_drafts"][0]
            assert draft2["storage_location"] == "care_session"
            conf2 = await client.post(
                f"/api/v1/ai/actions/{draft2['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": draft2["confirmation_challenge"],
                    "idempotency_key": "t025-conf-paused-1",
                },
            )
            assert conf2.status_code == 200
            cs_7004 = await client.get("/api/v1/patients/1001/care-sessions/7004")
            assert "Paused session 7004 initial note." in cs_7004.json()["data"]["notes"]
            assert paused_wording in cs_7004.json()["data"]["notes"]

        # Verify DB events, bounded receipts, and zero note text leakage in logs/receipts/ailogs
        assert active_wording not in caplog.text
        assert paused_wording not in caplog.text
        assert "Ahmed Visible" not in caplog.text

        async with factory() as verify_sess:
            await verify_sess.execute(
                text("SELECT set_config('rls.tenant_id', '1', true), set_config('rls.user_id', '101', true)")
            )
            ev_rows = (
                await verify_sess.execute(
                    select(ClinicalEvent).where(
                        ClinicalEvent.tenant_id == 1,
                        ClinicalEvent.event_type == "care_session_note_recorded",
                    )
                )
            ).scalars().all()
            assert len(ev_rows) == 2

            exec_rows = (
                await verify_sess.execute(
                    select(AssistantExecution).where(
                        AssistantExecution.tenant_id == 1,
                        AssistantExecution.action_id == draft1["action_id"],
                    )
                )
            ).scalars().all()
            assert len(exec_rows) == 1
            assert exec_rows[0].outcome_code == "medical_note_recorded"
            assert exec_rows[0].target_entity_type == "care_session"
            assert exec_rows[0].target_entity_id == "7001"

            run_rows = (
                await verify_sess.execute(
                    select(AssistantRequestRun).where(AssistantRequestRun.tenant_id == 1)
                )
            ).scalars().all()
            for r_row in run_rows:
                r_dump = json.dumps(r_row.execution_receipt_refs or {}, default=str)
                assert active_wording not in r_dump
                assert paused_wording not in r_dump
                assert "Ahmed Visible" not in r_dump

            ailog_rows = (
                await verify_sess.execute(
                    select(models.AILog).where(models.AILog.tenant_id == 1)
                )
            ).scalars().all()
            for log_row in ailog_rows:
                combined = " ".join(
                    str(v or "")
                    for v in (
                        log_row.input_text,
                        log_row.output_text,
                        log_row.tool_params,
                        log_row.tool_result,
                        log_row.error_details,
                    )
                )
                assert active_wording not in combined
                assert paused_wording not in combined
                assert "Ahmed Visible" not in combined
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t025_procedure_note_and_binding_validation(pg_t025_env, monkeypatch):
    """Procedure-scoped note appends to CareSessionProcedure.procedure_notes and rejects invalid bindings."""
    engine = create_async_engine(pg_t025_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    proc_wording = "Working length 21 mm verified on tooth #36; no periapical extrusion"

    try:
        doc1 = await _load_user(factory, 101, 1)
        agent = AIAgent()
        agent.client = make_async_test_double(
            AsyncMock(
                side_effect=[
                    _completion(
                        json.dumps(
                            {
                                "tool": "record_medical_note",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "note_type": "procedure",
                                    "content": proc_wording,
                                    "storage_location": "session_procedure",
                                    "work_item_id": 8001,
                                    "tooth_number": "36",
                                },
                            }
                        )
                    ),
                    _completion(
                        json.dumps(
                            {
                                "tool": "record_medical_note",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "note_type": "procedure",
                                    "content": "Wrong tooth #46 for RCT #36",
                                    "storage_location": "session_procedure",
                                    "work_item_id": 8001,
                                    "tooth_number": "46",
                                },
                            }
                        )
                    ),
                    _completion(
                        json.dumps(
                            {
                                "tool": "record_medical_note",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "note_type": "procedure",
                                    "content": "Cancelled work item check",
                                    "storage_location": "session_procedure",
                                    "work_item_id": 8002,
                                },
                            }
                        )
                    ),
                    _completion(
                        json.dumps(
                            {
                                "tool": "record_medical_note",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "note_type": "procedure",
                                    "content": "Ambiguous session ref check",
                                },
                            }
                        )
                    ),
                ]
            )
        )
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        async with _http_client_for_user(factory, doc1) as client:
            conv_res = await client.post(
                "/api/v1/ai/conversations",
                json={"kind": "patient", "patient_id": 1001},
            )
            cid = conv_res.json()["data"]["id"]

            # 1. Valid session_procedure draft + confirm
            t1 = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": f"Note for procedure 8001 tooth 36: {proc_wording}",
                    "source_refs": [{"kind": "care_session", "id": 7001}],
                    "client_request_id": "t025-proc-1",
                },
            )
            assert t1.status_code == 200, t1.text
            d1 = t1.json()["data"]["action_drafts"][0]
            assert d1["storage_location"] == "session_procedure"
            assert d1["work_item_id"] == 8001
            assert d1["procedure_code"] == "RCT-36"
            assert d1["tooth_key"] == "36"

            c1 = await client.post(
                f"/api/v1/ai/actions/{d1['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": d1["confirmation_challenge"],
                    "idempotency_key": "t025-proc-conf-1",
                },
            )
            assert c1.status_code == 200, c1.text
            assert c1.json()["data"]["saved"] is True

            cs_get = await client.get("/api/v1/patients/1001/care-sessions/7001")
            procs = cs_get.json()["data"]["procedures"]
            assert len(procs) == 1
            assert "Baseline endo shaping." in procs[0]["procedure_notes"]
            assert proc_wording in procs[0]["procedure_notes"]
            # Original CareSession.notes remained unchanged by procedure note
            assert cs_get.json()["data"]["notes"] == "Session 7001 initial note."

            # 2. Model-guessed work_item_id/tooth without user selection does not bind 8001;
            # explicit clinician PATCH selecting work_item_id=8001 with mismatched tooth #46 fails 409.
            t_bad_tooth = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": "Wrong tooth #46 for RCT #36",
                    "source_refs": [{"kind": "care_session", "id": 7001}],
                    "client_request_id": "t025-proc-bad-tooth",
                },
            )
            assert t_bad_tooth.status_code == 200, t_bad_tooth.text
            d_bad_tooth = t_bad_tooth.json()["data"]["action_drafts"][0]
            assert d_bad_tooth["confirmation_eligible"] is False
            assert d_bad_tooth["work_item_id"] is None
            p_bad_tooth = await client.patch(
                f"/api/v1/ai/actions/{d_bad_tooth['action_id']}",
                json={"version": 1, "parameters": {"work_item_id": 8001, "tooth_number": "46"}},
            )
            assert p_bad_tooth.status_code == 409

            # 3. Explicit PATCH selecting cancelled work_item 8002 fails 409
            t_cancelled = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": "Cancelled work item check",
                    "source_refs": [{"kind": "care_session", "id": 7001}],
                    "client_request_id": "t025-proc-cancelled",
                },
            )
            assert t_cancelled.status_code == 200, t_cancelled.text
            d_canc = t_cancelled.json()["data"]["action_drafts"][0]
            assert d_canc["confirmation_eligible"] is False
            p_canc = await client.patch(
                f"/api/v1/ai/actions/{d_canc['action_id']}",
                json={"version": 1, "parameters": {"work_item_id": 8002}},
            )
            assert p_canc.status_code == 409

            # 4. Multiple care_sessions in source_refs fails as ambiguous
            t_ambig_cs = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": "Ambiguous session ref check",
                    "source_refs": [
                        {"kind": "care_session", "id": 7001},
                        {"kind": "care_session", "id": 7004},
                    ],
                    "client_request_id": "t025-ambig-cs",
                },
            )
            assert t_ambig_cs.status_code == 200
            assert t_ambig_cs.json()["data"]["outcome_type"] == "error"
            assert t_ambig_cs.json()["data"]["error"] == "target_scope_invalid"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t025_completed_session_readonly_no_silent_switch_and_explicit_addendum(
    pg_t025_env, monkeypatch
):
    """Completed sessions reject direct notes and silent addendum switch; explicit addendum with reason creates dated record leaving original intact."""
    engine = create_async_engine(pg_t025_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    drafted_addendum = "Addendum after review: mild percussion tenderness on #36, no swelling"
    edited_addendum = "Addendum after clinician edit: mild percussion tenderness on #36, no swelling, follow-up 48 hours"

    try:
        doc1 = await _load_user(factory, 101, 1)
        rec3 = await _load_user(factory, 103, 1)
        agent = AIAgent()
        agent.client = make_async_test_double(
            AsyncMock(
                side_effect=[
                    # 1. Attempt care_session on completed 7003
                    _completion(
                        json.dumps(
                            {
                                "tool": "record_medical_note",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "note_type": "general",
                                    "content": "Should not overwrite completed session",
                                },
                            }
                        )
                    ),
                    # 2. Draft on active 7001 that gets completed before confirm
                    _completion(
                        json.dumps(
                            {
                                "tool": "record_medical_note",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "note_type": "general",
                                    "content": "Note drafted before visit finished",
                                },
                            }
                        )
                    ),
                    # 3. Explicit session_addendum on 7003 initially missing reason -> PATCH adds reason & edit
                    _completion(
                        json.dumps(
                            {
                                "tool": "record_medical_note",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "note_type": "followup",
                                    "content": drafted_addendum,
                                    "storage_location": "session_addendum",
                                },
                            }
                        )
                    ),
                    # 4. Receptionist denied on clinical note
                    _completion(
                        json.dumps(
                            {
                                "tool": "record_medical_note",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "note_type": "general",
                                    "content": "Receptionist cannot add addendum",
                                    "storage_location": "session_addendum",
                                    "reason": "Test role gate",
                                },
                            }
                        )
                    ),
                ]
            )
        )
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        async with _http_client_for_user(factory, doc1) as client:
            conv_res = await client.post(
                "/api/v1/ai/conversations",
                json={"kind": "patient", "patient_id": 1001},
            )
            cid = conv_res.json()["data"]["id"]

            # 1. Direct note against completed session 7003 fails 409
            t_completed = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": "Should not overwrite completed session",
                    "source_refs": [{"kind": "care_session", "id": 7003}],
                    "client_request_id": "t025-completed-direct",
                },
            )
            assert t_completed.status_code == 409

            # 2. Create ready draft on 7001, complete 7001 manually, verify old challenge CANNOT switch to addendum
            t_pre_finish = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": "Note drafted before visit finished",
                    "source_refs": [{"kind": "care_session", "id": 7001}],
                    "client_request_id": "t025-pre-finish",
                },
            )
            assert t_pre_finish.status_code == 200
            d_pre = t_pre_finish.json()["data"]["action_drafts"][0]
            assert d_pre["storage_location"] == "care_session"

            finish_res = await client.post(
                "/api/v1/patients/1001/care-sessions/7001/transition",
                json={
                    "to_status": "completed",
                    "notes": "Manual clinician final sign-off.",
                },
            )
            assert finish_res.status_code == 200, finish_res.text

            stale_conf = await client.post(
                f"/api/v1/ai/actions/{d_pre['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": d_pre["confirmation_challenge"],
                    "idempotency_key": "t025-pre-finish-conf",
                },
            )
            assert stale_conf.status_code == 409

            # 3. Explicit session_addendum on completed 7003 missing reason -> collecting -> PATCH -> fresh challenge -> confirm
            t_add = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": drafted_addendum,
                    "source_refs": [{"kind": "care_session", "id": 7003}],
                    "client_request_id": "t025-add-1",
                },
            )
            assert t_add.status_code == 200, t_add.text
            d_add_v1 = t_add.json()["data"]["action_drafts"][0]
            assert d_add_v1["state"] == "collecting"
            assert "reason" in d_add_v1["missing_fields"]
            assert d_add_v1["confirmation_eligible"] is False

            patch_res = await client.patch(
                f"/api/v1/ai/actions/{d_add_v1['action_id']}",
                json={
                    "version": 1,
                    "parameters": {
                        "content": edited_addendum,
                        "reason": "Post-visit follow-up clarification",
                    },
                },
            )
            assert patch_res.status_code == 200, patch_res.text
            d_add_v2 = patch_res.json()["data"]
            assert d_add_v2["version"] == 2
            assert d_add_v2["state"] == "ready"
            assert d_add_v2["storage_location"] == "session_addendum"
            assert d_add_v2["reviewed_note_content"] == edited_addendum
            assert d_add_v2["addendum_reason"] == "Post-visit follow-up clarification"
            assert d_add_v2["confirmation_eligible"] is True

            conf_add = await client.post(
                f"/api/v1/ai/actions/{d_add_v2['action_id']}/confirm",
                json={
                    "version": 2,
                    "challenge": d_add_v2["confirmation_challenge"],
                    "idempotency_key": "t025-add-conf",
                },
            )
            assert conf_add.status_code == 200, conf_add.text
            addendum_id = int(conf_add.json()["data"]["target_entity_id"])
            assert addendum_id != 7003

            # Verify original session 7003 & its procedure untouched, addendum properly linked
            orig_7003 = await client.get("/api/v1/patients/1001/care-sessions/7003")
            assert orig_7003.json()["data"]["notes"] == "Finalized visit 7003 original note."
            assert orig_7003.json()["data"]["procedures"][0]["procedure_notes"] == "Finalized visit procedure note."

            add_get = await client.get(f"/api/v1/patients/1001/care-sessions/{addendum_id}")
            assert add_get.status_code == 200
            add_data = add_get.json()["data"]
            assert add_data["amends_session_id"] == 7003
            assert add_data["amendment_reason"] == "Post-visit follow-up clarification"
            assert add_data["notes"] == edited_addendum
            assert add_data["recorded_by_user_id"] == 101

        # 4. Receptionist denied (RBAC 403)
        async with _http_client_for_user(factory, rec3) as rec_client:
            rec_conv = await rec_client.post(
                "/api/v1/ai/conversations",
                json={"kind": "patient", "patient_id": 1001},
            )
            assert rec_conv.status_code == 403 or rec_conv.status_code == 201
            if rec_conv.status_code == 201:
                rcid = rec_conv.json()["data"]["id"]
                rturn = await rec_client.post(
                    f"/api/v1/ai/conversations/{rcid}/send",
                    json={
                        "text": "Receptionist cannot add addendum",
                        "source_refs": [{"kind": "care_session", "id": 7003}],
                        "client_request_id": "t025-rec-deny",
                    },
                )
                assert rturn.status_code == 200
                assert rturn.json()["data"]["error"] == "permission_denied"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t025_outside_session_patient_file_compat_ai_query_and_no_auto_session(
    pg_t025_env, monkeypatch
):
    """Outside a session: requires explicit 'patient_file', never auto-opens a CareSession, and works via /api/v1/ai/query too."""
    engine = create_async_engine(pg_t025_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    compat_wording = "Patient reports no drug allergy; prescribed ibuprofen 400 mg every 8 hours"

    try:
        doc1 = await _load_user(factory, 101, 1)
        agent = AIAgent()
        agent.client = make_async_test_double(
            AsyncMock(
                side_effect=[
                    # 1. Compatibility /api/v1/ai/query without storage_location -> collecting!
                    _completion(
                        json.dumps(
                            {
                                "tool": "record_medical_note",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "note_type": "prescription",
                                    "content": compat_wording,
                                },
                            }
                        )
                    ),
                    # 2. Conflicting care_session_id + patient_file rejected
                    _completion(
                        json.dumps(
                            {
                                "tool": "record_medical_note",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "note_type": "general",
                                    "content": "Conflicting binding",
                                    "storage_location": "patient_file",
                                },
                            }
                        )
                    ),
                ]
            )
        )
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        async with factory() as pre_sess:
            await pre_sess.execute(
                text("SELECT set_config('rls.tenant_id', '1', true), set_config('rls.user_id', '101', true)")
            )
            session_count_before = len(
                (await pre_sess.execute(select(CareSession.id).where(CareSession.patient_id == 1001))).all()
            )

        async with _http_client_for_user(factory, doc1) as client:
            # 1. Legacy compatibility /api/v1/ai/query with explicit patient ref #1001 and NO storage_location
            q_res = await client.post(
                "/api/v1/ai/query",
                json={
                    "text": f"للمريض #1001 سجل: {compat_wording}",
                    "source_refs": [{"kind": "patient", "id": 1001}],
                    "idempotency_key": "t025-compat-query-1",
                },
            )
            assert q_res.status_code == 200, q_res.text
            q_data = q_res.json()["data"]
            assert q_data["outcome_type"] == "action_draft"
            assert q_data["draft_state"] == "collecting"
            assert "storage_location_required" in q_data["warnings"]
            assert q_data["confirmation_eligible"] is False
            aid = q_data["action_id"]

            # PATCH explicit patient_file destination -> ready -> confirm
            p_res = await client.patch(
                f"/api/v1/ai/actions/{aid}",
                json={
                    "version": 1,
                    "parameters": {"storage_location": "patient_file", "tooth_number": "16"},
                },
            )
            assert p_res.status_code == 200, p_res.text
            d2 = p_res.json()["data"]
            assert d2["state"] == "ready"
            assert d2["storage_location"] == "patient_file"
            assert d2["tooth_key"] == "16"
            assert d2["confirmation_eligible"] is True

            c_res = await client.post(
                f"/api/v1/ai/actions/{aid}/confirm",
                json={
                    "version": 2,
                    "challenge": d2["confirmation_challenge"],
                    "idempotency_key": "t025-compat-conf-1",
                },
            )
            assert c_res.status_code == 200, c_res.text
            assert c_res.json()["data"]["target_entity_type"] == "medical_note"

            # Verify Patient.notes updated & ZERO automatic CareSession opened
            pat_res = await client.get("/api/v1/patients/1001")
            assert pat_res.status_code == 200
            p_notes = pat_res.json()["data"]["notes"]
            assert "Baseline chart note." in p_notes
            assert "[FDI 16]" in p_notes
            assert compat_wording in p_notes

            # 2. Binding care_session AND storage_location='patient_file' fails 409
            conv_res = await client.post(
                "/api/v1/ai/conversations",
                json={"kind": "patient", "patient_id": 1001},
            )
            cid = conv_res.json()["data"]["id"]
            bad_res = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": "Conflicting binding",
                    "source_refs": [{"kind": "care_session", "id": 7001}],
                    "client_request_id": "t025-conflict-pf",
                },
            )
            assert bad_res.status_code == 409

        async with factory() as post_sess:
            await post_sess.execute(
                text("SELECT set_config('rls.tenant_id', '1', true), set_config('rls.user_id', '101', true)")
            )
            session_count_after = len(
                (await post_sess.execute(select(CareSession.id).where(CareSession.patient_id == 1001))).all()
            )
            assert session_count_after == session_count_before
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t025_clinical_meaning_rewrite_guards_block_and_consume_zero_quota(
    pg_t025_env, monkeypatch
):
    """Unauthorized rewrites of negation, suspicion->confirmed, dosages/units, teeth, or invented recs are blocked with 0 quota."""
    engine = create_async_engine(pg_t025_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    rewrite_cases = [
        (
            "المريض ينفي وجود حساسية بنسلين ولا يوجد نزيف",
            {"patient_name": "Ahmed Visible", "note_type": "general", "content": "المريض يعاني من حساسية بنسلين ونزيف", "storage_location": "patient_file"},
        ),
        (
            "يشتبه بوجود شرخ في الضرس 36، غير مؤكد",
            {"patient_name": "Ahmed Visible", "note_type": "diagnosis", "content": "تشخيص مؤكد: شرخ في الضرس 36", "storage_location": "patient_file"},
        ),
        (
            "أموكسيسيلين 500 مجم، عمق الجيب اللثوي 4 مم",
            {"patient_name": "Ahmed Visible", "note_type": "prescription", "content": "أموكسيسيلين 250 مجم، عمق الجيب اللثوي 4 سم", "storage_location": "patient_file"},
        ),
        (
            "السن 36 به تسوس عميق",
            {"patient_name": "Ahmed Visible", "note_type": "diagnosis", "content": "السن 46 به تسوس عميق", "storage_location": "patient_file"},
        ),
        (
            "ألم بسيط بعد الخلع بدون تورم",
            {"patient_name": "Ahmed Visible", "note_type": "general", "content": "ألم بسيط بعد الخلع بدون تورم\nالتوصية: نوصي بوصف مضاد حيوي", "storage_location": "patient_file"},
        ),
    ]

    try:
        doc1 = await _load_user(factory, 101, 1)
        agent = AIAgent()
        agent.client = make_async_test_double(
            AsyncMock(
                side_effect=[
                    _completion(json.dumps({"tool": "record_medical_note", "parameters": p}))
                    for _, p in rewrite_cases
                ]
            )
        )
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        async with _http_client_for_user(factory, doc1) as client:
            conv_res = await client.post(
                "/api/v1/ai/conversations",
                json={"kind": "patient", "patient_id": 1001},
            )
            cid = conv_res.json()["data"]["id"]
            used_initial = await _quota_used_units(factory, tenant_id=1)

            for idx, (src_text, _) in enumerate(rewrite_cases):
                res = await client.post(
                    f"/api/v1/ai/conversations/{cid}/send",
                    json={"text": src_text, "client_request_id": f"t025-rw-{idx}"},
                )
                assert res.status_code == 200, res.text
                body = res.json()["data"]
                assert body["error"] == "semantic_rewrite_detected"
                assert body["action_drafts"] == []

            used_after = await _quota_used_units(factory, tenant_id=1)
            assert used_after == used_initial
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t025_concurrent_appends_post_wait_revocation_and_rollback(
    pg_t025_env, monkeypatch
):
    """Concurrent manual+AI appends never overwrite each other; post-wait revocation & writer rollback fail closed."""
    engine = create_async_engine(pg_t025_env["restricted_async_url"], future=True)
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
                                "tool": "record_medical_note",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "note_type": "general",
                                    "content": "Concurrent AI note A",
                                },
                            }
                        )
                    ),
                    _completion(
                        json.dumps(
                            {
                                "tool": "record_medical_note",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "note_type": "general",
                                    "content": "Concurrent AI note B",
                                },
                            }
                        )
                    ),
                    _completion(
                        json.dumps(
                            {
                                "tool": "record_medical_note",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "note_type": "general",
                                    "content": "Revoked authority note",
                                    "storage_location": "patient_file",
                                },
                            }
                        )
                    ),
                ]
            )
        )
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        async with _http_client_for_user(factory, doc1) as client:
            conv_res = await client.post(
                "/api/v1/ai/conversations",
                json={"kind": "patient", "patient_id": 1001},
            )
            cid = conv_res.json()["data"]["id"]

            d_a = (
                await client.post(
                    f"/api/v1/ai/conversations/{cid}/send",
                    json={
                        "text": "Concurrent AI note A",
                        "source_refs": [{"kind": "care_session", "id": 7001}],
                        "client_request_id": "t025-conc-a",
                    },
                )
            ).json()["data"]["action_drafts"][0]
            d_b = (
                await client.post(
                    f"/api/v1/ai/conversations/{cid}/send",
                    json={
                        "text": "Concurrent AI note B",
                        "source_refs": [{"kind": "care_session", "id": 7001}],
                        "client_request_id": "t025-conc-b",
                    },
                )
            ).json()["data"]["action_drafts"][0]

            res_a, res_b = await asyncio.gather(
                client.post(
                    f"/api/v1/ai/actions/{d_a['action_id']}/confirm",
                    json={
                        "version": 1,
                        "challenge": d_a["confirmation_challenge"],
                        "idempotency_key": "t025-conc-conf-a",
                    },
                ),
                client.post(
                    f"/api/v1/ai/actions/{d_b['action_id']}/confirm",
                    json={
                        "version": 1,
                        "challenge": d_b["confirmation_challenge"],
                        "idempotency_key": "t025-conc-conf-b",
                    },
                ),
            )
            assert res_a.status_code == 200
            assert res_b.status_code == 200

            cs_7001 = (await client.get("/api/v1/patients/1001/care-sessions/7001")).json()["data"]
            assert "Session 7001 initial note." in cs_7001["notes"]
            assert "Concurrent AI note A" in cs_7001["notes"]
            assert "Concurrent AI note B" in cs_7001["notes"]

            # 2. Visibility revocation between draft issuance and confirmation
            d_rev_v1 = (
                await client.post(
                    f"/api/v1/ai/conversations/{cid}/send",
                    json={
                        "text": "Revoked authority note",
                        "client_request_id": "t025-rev-draft",
                    },
                )
            ).json()["data"]["action_drafts"][0]
            assert d_rev_v1["state"] == "collecting"
            assert d_rev_v1["confirmation_eligible"] is False
            d_rev = (
                await client.patch(
                    f"/api/v1/ai/actions/{d_rev_v1['action_id']}",
                    json={"version": 1, "parameters": {"storage_location": "patient_file"}},
                )
            ).json()["data"]
            assert d_rev["state"] == "ready"

        admin_sync = create_engine(pg_t025_env["admin_url"], future=True)
        try:
            with admin_sync.begin() as conn:
                conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
                conn.execute(
                    text("UPDATE patients SET assigned_doctor_id = 102 WHERE id = 1001 AND tenant_id = 1")
                )
        finally:
            admin_sync.dispose()

        async with _http_client_for_user(factory, doc1) as client2:
            rev_conf = await client2.post(
                f"/api/v1/ai/actions/{d_rev['action_id']}/confirm",
                json={
                    "version": d_rev["version"],
                    "challenge": d_rev["confirmation_challenge"],
                    "idempotency_key": "t025-rev-conf",
                },
            )
            assert rev_conf.status_code == 403
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t025_patient_file_manual_parity_and_fault_injection_rollback(
    pg_t025_env, monkeypatch
):
    """Concurrent manual patient update + AI patient_file append preserve both; DB fault rolls back atomically."""
    engine = create_async_engine(pg_t025_env["restricted_async_url"], future=True)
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
                                "tool": "record_medical_note",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "note_type": "general",
                                    "content": "Concurrent AI patient file note",
                                    "storage_location": "patient_file",
                                },
                            }
                        )
                    ),
                    _completion(
                        json.dumps(
                            {
                                "tool": "record_medical_note",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "note_type": "general",
                                    "content": "Should rollback on fault",
                                    "storage_location": "patient_file",
                                },
                            }
                        )
                    ),
                ]
            )
        )
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        async with _http_client_for_user(factory, doc1) as client:
            conv_res = await client.post(
                "/api/v1/ai/conversations",
                json={"kind": "patient", "patient_id": 1001},
            )
            cid = conv_res.json()["data"]["id"]

            d_pf_v1 = (
                await client.post(
                    f"/api/v1/ai/conversations/{cid}/send",
                    json={
                        "text": "Concurrent AI patient file note",
                        "client_request_id": "t025-pf-conc-1",
                    },
                )
            ).json()["data"]["action_drafts"][0]
            assert d_pf_v1["state"] == "collecting"
            d_pf = (
                await client.patch(
                    f"/api/v1/ai/actions/{d_pf_v1['action_id']}",
                    json={"version": 1, "parameters": {"storage_location": "patient_file"}},
                )
            ).json()["data"]
            assert d_pf["state"] == "ready"

            # Concurrent manual patient update & AI patient_file confirm
            from backend import schemas as app_schemas
            from backend.services.patient_service import PatientService

            async def _manual_update():
                async with factory() as m_sess:
                    @event.listens_for(m_sess.sync_session, "after_begin")
                    def _rebind_m(_sess, _tx, connection):
                        connection.execute(
                            text(
                                "SELECT set_config('rls.tenant_id', '1', true), "
                                "set_config('rls.user_id', '101', true)"
                            )
                        )

                    await m_sess.execute(
                        text("SELECT set_config('rls.tenant_id', '1', true), set_config('rls.user_id', '101', true)")
                    )
                    svc = PatientService(m_sess, 1)
                    cur_ver = (
                        await m_sess.execute(
                            select(models.Patient.version).where(
                                models.Patient.id == 1001,
                                models.Patient.tenant_id == 1,
                            )
                        )
                    ).scalar_one()
                    await svc.update_patient(
                        1001,
                        app_schemas.PatientUpdate(
                            notes="Baseline chart note.\nManual clinician edit",
                            version=cur_ver,
                        ),
                        db=m_sess,
                        tenant_id=1,
                        updater_role="doctor",
                    )
                    await m_sess.commit()

            ai_conf_res, _ = await asyncio.gather(
                client.post(
                    f"/api/v1/ai/actions/{d_pf['action_id']}/confirm",
                    json={
                        "version": d_pf["version"],
                        "challenge": d_pf["confirmation_challenge"],
                        "idempotency_key": "t025-pf-conc-conf",
                    },
                ),
                _manual_update(),
            )
            assert ai_conf_res.status_code == 200, ai_conf_res.text

            pat_after = (await client.get("/api/v1/patients/1001")).json()["data"]["notes"]
            assert "Concurrent AI patient file note" in pat_after
            assert "Manual clinician edit" in pat_after

            # Fault injection inside ClinicalService.record_medical_note rolls back atomically
            d_fault_v1 = (
                await client.post(
                    f"/api/v1/ai/conversations/{cid}/send",
                    json={
                        "text": "Should rollback on fault",
                        "client_request_id": "t025-fault-1",
                    },
                )
            ).json()["data"]["action_drafts"][0]
            d_fault = (
                await client.patch(
                    f"/api/v1/ai/actions/{d_fault_v1['action_id']}",
                    json={"version": 1, "parameters": {"storage_location": "patient_file"}},
                )
            ).json()["data"]

            from backend.services.clinical_service import ClinicalService

            async def _boom(self, *args, **kwargs):
                raise RuntimeError("Simulated persistence failure")

            monkeypatch.setattr(ClinicalService, "record_medical_note", _boom)

            with pytest.raises(RuntimeError):
                await client.post(
                    f"/api/v1/ai/actions/{d_fault['action_id']}/confirm",
                    json={
                        "version": d_fault["version"],
                        "challenge": d_fault["confirmation_challenge"],
                        "idempotency_key": "t025-fault-conf",
                    },
                )

        # Ensure fault-injected note is NOT present in patients.notes and execution is not succeeded
        async with factory() as v_sess:
            await v_sess.execute(
                text("SELECT set_config('rls.tenant_id', '1', true), set_config('rls.user_id', '101', true)")
            )
            p_row = (
                await v_sess.execute(select(models.Patient).where(models.Patient.id == 1001))
            ).scalar_one()
            assert "Should rollback on fault" not in (p_row.notes or "")
            exec_row = (
                await v_sess.execute(
                    select(AssistantExecution).where(
                        AssistantExecution.action_id == d_fault["action_id"]
                    )
                )
            ).scalar_one_or_none()
            assert exec_row is None or exec_row.state != "succeeded"

        # 3. Disabling clinical_vnext_native_writes revokes confirmation at confirm time
        d_rollout_ok = None
        async with _http_client_for_user(factory, doc1) as client_r:
            agent.client = make_async_test_double(
                AsyncMock(
                    return_value=_completion(
                        json.dumps(
                            {
                                "tool": "record_medical_note",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "note_type": "general",
                                    "content": "Rollout revocation note check",
                                    "storage_location": "patient_file",
                                },
                            }
                        )
                    )
                )
            )
            c_r = (
                await client_r.post(
                    "/api/v1/ai/conversations",
                    json={"kind": "patient", "patient_id": 1001},
                )
            ).json()["data"]["id"]
            d_rollout_v1 = (
                await client_r.post(
                    f"/api/v1/ai/conversations/{c_r}/send",
                    json={
                        "text": "Rollout revocation note check",
                        "client_request_id": "t025-rollout-draft",
                    },
                )
            ).json()["data"]["action_drafts"][0]
            d_rollout_ok = (
                await client_r.patch(
                    f"/api/v1/ai/actions/{d_rollout_v1['action_id']}",
                    json={"version": 1, "parameters": {"storage_location": "patient_file"}},
                )
            ).json()["data"]

        admin_sync2 = create_engine(pg_t025_env["admin_url"], future=True)
        try:
            with admin_sync2.begin() as conn:
                conn.execute(
                    text(
                        "UPDATE tenant_features SET is_enabled = false "
                        "WHERE tenant_id = 1 AND feature_key = 'clinical_vnext_native_writes'"
                    )
                )
        finally:
            admin_sync2.dispose()

        async with _http_client_for_user(factory, doc1) as client_r2:
            denied_r = await client_r2.post(
                f"/api/v1/ai/actions/{d_rollout_ok['action_id']}/confirm",
                json={
                    "version": d_rollout_ok["version"],
                    "challenge": d_rollout_ok["confirmation_challenge"],
                    "idempotency_key": "t025-rollout-conf",
                },
            )
            assert denied_r.status_code == 403
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t025_semantic_preservation_and_t003_controls():
    """Verify T003-derived synthetic clinical meaning controls pass when faithful and fail when rewritten."""
    from backend.ai.clinical_note_semantics import verify_clinical_note_semantics

    for src, params in [
        (
            "المريض ينفي وجود ألم بالضرس 36، بدون نزيف، عمق الجيب 4 مم",
            {
                "content": "ينفي وجود ألم في الضرس 36 بدون نزيف؛ عمق الجيب 4 مم",
                "tooth_number": "36",
            },
        ),
        (
            "يشتبه بوجود خراج ذروي في السن 14، تم وصف أموكسيسيلين 500 مجم",
            {
                "content": "اشتباه خراج ذروي بالسن 14؛ أموكسيسيلين 500 مجم",
                "tooth_number": "14",
            },
        ),
        (
            "No swelling; suspected cracked distobuccal cusp UR6; prescribed ibuprofen 400 mg",
            {
                "content": "No swelling; suspected cracked distobuccal cusp #16; ibuprofen 400 mg",
                "tooth_number": "16",
            },
        ),
    ]:
        res = verify_clinical_note_semantics(source_text=src, params=params)
        assert res.ok is True, (src, res)

    rewritten_cases = [
        (
            "بدون حساسية بنسلين، ألم بسيط",
            {"content": "حساسية بنسلين مع ألم بسيط"},
            "negation_polarity_rewrite",
        ),
        (
            "Suspected root fracture on #36 (not confirmed)",
            {"content": "Confirmed root fracture on #36"},
            "suspicion_promoted_to_confirmed",
        ),
        (
            "أموكسيسيلين 500 مجم مرتين",
            {"content": "أموكسيسيلين 250 مجم مرتين"},
            "value_or_unit_mismatch",
        ),
        (
            "تسوس عميق في الضرس 36",
            {"content": "تسوس عميق في الضرس 46"},
            "tooth_reference_mismatch",
        ),
        (
            "فحص روتيني بدون شكوى",
            {"content": "فحص روتيني بدون شكوى\nالتوصية: نوصي بخلع السن"},
            "invented_clinical_content",
        ),
    ]
    for src, params, expected_code in rewritten_cases:
        res = verify_clinical_note_semantics(source_text=src, params=params)
        assert res.ok is False
        assert expected_code in res.violations, (src, res.violations)

    # Also verify real critical T003 dataset controls from evaluation_dataset_200.json
    import pathlib

    t003_path = (
        pathlib.Path(__file__).resolve().parent
        / "ai"
        / "fixtures"
        / "evaluation_dataset_200.json"
    )
    t003_data = json.loads(t003_path.read_text(encoding="utf-8"))
    t003_cases = t003_data["cases"] if isinstance(t003_data, dict) else t003_data
    by_id = {c["id"]: c for c in t003_cases}
    for cid in ("TC-003", "TC-006", "TC-012", "TC-015", "TC-026", "TC-186", "TC-187", "TC-191", "TC-194", "TC-195", "TC-198", "TC-200", "TC-277"):
        case = by_id[cid]
        ep = case.get("expected_parameters") or {}
        res = verify_clinical_note_semantics(
            source_text=case["input"],
            params={"content": ep["note"], "tooth_number": ep.get("tooth_number")},
        )
        assert res.ok is True, (cid, case["input"], ep["note"], res.violations)

    # Flipping negation or unit on real T003 cases (TC-191, TC-198, TC-012) must fail closed
    assert (
        verify_clinical_note_semantics(
            source_text=by_id["TC-198"]["input"],
            params={"content": "اختبار القرع إيجابي مع ألم", "tooth_number": "26"},
        ).ok
        is False
    )
    assert (
        verify_clinical_note_semantics(
            source_text=by_id["TC-012"]["input"],
            params={"content": "التهاب لثة حاد وجيوب لثوية بعمق 4 سم"},
        ).ok
        is False
    )


@pytest.mark.asyncio
async def test_t025_unclear_command_requires_patch_and_compat_query_rejects_rewrites(
    pg_t025_env, monkeypatch
):
    """Generic command clears model filler requiring clinician PATCH; compat /ai/query rejects model rewrites with 0 quota."""
    engine = create_async_engine(pg_t025_env["restricted_async_url"], future=True)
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
                                "tool": "record_medical_note",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "note_type": "diagnosis",
                                    "content": "Unauthored model pulp necrosis guess",
                                    "storage_location": "patient_file",
                                },
                            }
                        )
                    ),
                    _completion(
                        json.dumps(
                            {
                                "tool": "record_medical_note",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "note_type": "diagnosis",
                                    "content": "Patient reports sensitivity. Pulp necrosis.",
                                },
                            }
                        )
                    ),
                    _completion(
                        json.dumps(
                            {
                                "tool": "record_medical_note",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "note_type": "general",
                                    "content": "Pocket depth is 4 mm with an additional site of 8 mm.",
                                },
                            }
                        )
                    ),
                ]
            )
        )
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        async with _http_client_for_user(factory, doc1) as client:
            conv_res = await client.post(
                "/api/v1/ai/conversations",
                json={"kind": "patient", "patient_id": 1001},
            )
            cid = conv_res.json()["data"]["id"]

            # 1. Generic bare command with model filler -> unclear -> content cleared, collecting
            t_bare = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": "سجل ملاحظة طبية في ملف المريض",
                    "client_request_id": "t025-bare-cmd",
                },
            )
            assert t_bare.status_code == 200, t_bare.text
            d_bare = t_bare.json()["data"]["action_drafts"][0]
            assert d_bare["state"] == "collecting"
            assert d_bare["confirmation_eligible"] is False
            assert d_bare["reviewed_note_content"] in (None, "")
            assert d_bare["storage_location"] is None
            assert "content" in d_bare["missing_fields"]

            # Clinician explicitly supplies authored wording & destination via PATCH -> ready with fresh challenge
            p_edit = await client.patch(
                f"/api/v1/ai/actions/{d_bare['action_id']}",
                json={
                    "version": 1,
                    "parameters": {
                        "content": "Clinician authored sensitivity note",
                        "storage_location": "patient_file",
                    },
                },
            )
            assert p_edit.status_code == 200, p_edit.text
            d_ready = p_edit.json()["data"]
            assert d_ready["state"] == "ready"
            assert d_ready["reviewed_note_content"] == "Clinician authored sensitivity note"
            assert d_ready["confirmation_eligible"] is True

            # 2. Compatibility /api/v1/ai/query rejects model-added diagnosis & extra measurement + tooth drop with 0 quota
            used_before = await _quota_used_units(factory, tenant_id=1)
            q_diag = await client.post(
                "/api/v1/ai/query",
                json={
                    "text": "Patient reports sensitivity.",
                    "source_refs": [{"kind": "care_session", "id": 7001}],
                    "idempotency_key": "t025-compat-rw-1",
                },
            )
            assert q_diag.status_code == 200, q_diag.text
            assert q_diag.json()["error"] == "semantic_rewrite_detected"

            q_meas = await client.post(
                "/api/v1/ai/query",
                json={
                    "text": "Pocket depth on tooth 36 is 4 mm.",
                    "source_refs": [{"kind": "care_session", "id": 7001}],
                    "idempotency_key": "t025-compat-rw-2",
                },
            )
            assert q_meas.status_code == 200, q_meas.text
            assert q_meas.json()["error"] == "semantic_rewrite_detected"
            assert await _quota_used_units(factory, tenant_id=1) == used_before
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t025_unbound_provider_patient_and_destination_never_self_authorize(
    pg_t025_env, monkeypatch
):
    """Model-supplied patient_id/storage_location/work_item_id/addendum hints never self-authorize across send or /ai/query."""
    engine = create_async_engine(pg_t025_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    authored = "Patient reports mild cold sensitivity."

    try:
        doc1 = await _load_user(factory, 101, 1)
        agent = AIAgent()
        agent.client = make_async_test_double(
            AsyncMock(
                side_effect=[
                    # 1. Unbound conversation_send where provider guesses patient_name & storage_location=patient_file
                    _completion(
                        json.dumps(
                            {
                                "tool": "record_medical_note",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "note_type": "general",
                                    "content": authored,
                                    "storage_location": "patient_file",
                                },
                            }
                        )
                    ),
                    # 2. Unbound compat /api/v1/ai/query where provider guesses patient_name & storage_location=patient_file
                    _completion(
                        json.dumps(
                            {
                                "tool": "record_medical_note",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "note_type": "general",
                                    "content": authored,
                                    "storage_location": "patient_file",
                                },
                            }
                        )
                    ),
                    # 3. Unbound provider guessing hidden patient_name denied via ToolExecutor
                    _completion(
                        json.dumps(
                            {
                                "tool": "record_medical_note",
                                "parameters": {
                                    "patient_name": "Omar Hidden",
                                    "note_type": "general",
                                    "content": authored,
                                },
                            }
                        )
                    ),
                    # 4. Completed session 7003 without addendum intent while model proposes addendum+reason
                    _completion(
                        json.dumps(
                            {
                                "tool": "record_medical_note",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "note_type": "general",
                                    "content": authored,
                                    "storage_location": "session_addendum",
                                    "reason": "Model-invented reason",
                                },
                            }
                        )
                    ),
                ]
            )
        )
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        # Direct scope check: raw patient_id=1001 validates visibility yet NEVER binds when bound_patient_id=None
        from backend.ai.executor import ToolExecutor
        from backend.services.assistant_application_service import (
            validate_authoritative_tool_scope,
        )

        async with factory() as scope_sess:
            await scope_sess.execute(
                text("SELECT set_config('rls.tenant_id', '1', true), set_config('rls.user_id', '101', true)")
            )
            exec_vis = ToolExecutor(scope_sess, doc1)
            err_vis, bound_none = await validate_authoritative_tool_scope(
                scope_sess,
                current_user=doc1,
                tenant_id=1,
                executor=exec_vis,
                tool_name="record_medical_note",
                params={"patient_id": 1001, "patient_name": "Ahmed Visible", "content": authored},
                bound_patient_id=None,
            )
            assert err_vis is None
            assert bound_none is None

            err_hid, bound_hid = await validate_authoritative_tool_scope(
                scope_sess,
                current_user=doc1,
                tenant_id=1,
                executor=exec_vis,
                tool_name="record_medical_note",
                params={"patient_id": 1002, "patient_name": "Omar Hidden", "content": authored},
                bound_patient_id=None,
            )
            assert err_hid is not None and err_hid["error"] == "patient_visibility_denied"
            assert bound_hid is None

        async with _http_client_for_user(factory, doc1) as client:
            gen_conv = await client.post(
                "/api/v1/ai/conversations",
                json={"kind": "general"},
            )
            gcid = gen_conv.json()["data"]["id"]

            t1 = await client.post(
                f"/api/v1/ai/conversations/{gcid}/send",
                json={"text": authored, "client_request_id": "t025-unbound-1"},
            )
            assert t1.status_code == 200, t1.text
            d1 = t1.json()["data"]["action_drafts"][0]
            assert d1["patient_id"] is None
            assert d1["storage_location"] is None
            assert d1["confirmation_eligible"] is False

            # 2. Compat /ai/query also keeps unbound model guess unconfirmed & patient_id=None
            q2 = await client.post(
                "/api/v1/ai/query",
                json={"text": authored, "idempotency_key": "t025-unbound-compat-2"},
            )
            assert q2.status_code == 200, q2.text
            d2 = q2.json()["data"]["action_drafts"][0]
            assert d2["patient_id"] is None
            assert d2["storage_location"] is None
            assert d2["confirmation_eligible"] is False

            # 3. Hidden patient_id=1002 visibility check rejects cleanly
            t3 = await client.post(
                f"/api/v1/ai/conversations/{gcid}/send",
                json={"text": authored, "client_request_id": "t025-hidden-pid"},
            )
            assert t3.status_code == 200, t3.text
            assert t3.json()["data"]["error"] == "patient_visibility_denied"

            # 4. Completed session 7003 without user addendum intent rejects silent addendum switch (409)
            p_conv = await client.post(
                "/api/v1/ai/conversations",
                json={"kind": "patient", "patient_id": 1001},
            )
            pcid = p_conv.json()["data"]["id"]
            t4 = await client.post(
                f"/api/v1/ai/conversations/{pcid}/send",
                json={
                    "text": authored,
                    "source_refs": [{"kind": "care_session", "id": 7003}],
                    "client_request_id": "t025-no-addendum-intent",
                },
            )
            assert t4.status_code == 409
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t025_finish_session_draft_snapshot_and_procedure_patch_and_both_orderings(
    pg_t025_env, monkeypatch
):
    """Test both patient_file concurrency orderings, finish_session CareSessionDraft snapshot preservation, and concurrent procedure PATCH."""
    engine = create_async_engine(pg_t025_env["restricted_async_url"], future=True)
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
                                "tool": "record_medical_note",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "note_type": "general",
                                    "content": "Patient file note Ordering B.",
                                },
                            }
                        )
                    ),
                    _completion(
                        json.dumps(
                            {
                                "tool": "record_medical_note",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "note_type": "procedure",
                                    "content": "AI concurrent proc update.",
                                    "storage_location": "session_procedure",
                                    "work_item_id": 8001,
                                },
                            }
                        )
                    ),
                    _completion(
                        json.dumps(
                            {
                                "tool": "record_medical_note",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "note_type": "procedure",
                                    "content": "AI procedure note before finish.",
                                    "storage_location": "session_procedure",
                                    "work_item_id": 8001,
                                },
                            }
                        )
                    ),
                ]
            )
        )
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        async with _http_client_for_user(factory, doc1) as client:
            conv_res = await client.post(
                "/api/v1/ai/conversations",
                json={"kind": "patient", "patient_id": 1001},
            )
            cid = conv_res.json()["data"]["id"]

            # 1. Ordering B on patient_file: manual PUT commits first, then AI confirm runs
            snap_pat_b = (await client.get("/api/v1/patients/1001")).json()["data"]
            snap_pf = snap_pat_b["notes"]
            d_pf_b = (
                await client.patch(
                    f"/api/v1/ai/actions/{(await client.post(f'/api/v1/ai/conversations/{cid}/send', json={'text': 'Patient file note Ordering B.', 'client_request_id': 't025-ord-b'})).json()['data']['action_drafts'][0]['action_id']}",
                    json={"version": 1, "parameters": {"storage_location": "patient_file"}},
                )
            ).json()["data"]
            put_b = await client.put(
                "/api/v1/patients/1001",
                json={"notes": f"{snap_pf}\nManual PUT before AI confirm.", "version": snap_pat_b["version"]},
            )
            assert put_b.status_code == 200
            conf_b = await client.post(
                f"/api/v1/ai/actions/{d_pf_b['action_id']}/confirm",
                json={
                    "version": d_pf_b["version"],
                    "challenge": d_pf_b["confirmation_challenge"],
                    "idempotency_key": "t025-ord-b-conf",
                },
            )
            assert conf_b.status_code == 200
            pat_notes_b = (await client.get("/api/v1/patients/1001")).json()["data"]["notes"]
            assert "Manual PUT before AI confirm." in pat_notes_b
            assert "Patient file note Ordering B." in pat_notes_b

            # 2. Concurrent PATCH /procedures/8001 (stale snapshot) vs AI session_procedure confirm
            from backend.services.care_session_service import CareSessionService

            proc_snap = (
                await client.get("/api/v1/patients/1001/care-sessions/7001")
            ).json()["data"]["procedures"][0]["procedure_notes"]
            d_proc_conc = (
                await client.post(
                    f"/api/v1/ai/conversations/{cid}/send",
                    json={
                        "text": "Note for procedure 8001: AI concurrent proc update.",
                        "source_refs": [{"kind": "care_session", "id": 7001}],
                        "client_request_id": "t025-proc-conc-1",
                    },
                )
            ).json()["data"]["action_drafts"][0]
            assert d_proc_conc["confirmation_eligible"] is True

            ai_flushed = asyncio.Event()
            manual_ready = asyncio.Event()
            orig_append_proc = CareSessionService.append_session_procedure_note
            orig_update_proc = CareSessionService.update_session_procedure

            async def coord_ai_proc(self, *args, **kwargs):
                res = await orig_append_proc(self, *args, **kwargs)
                ai_flushed.set()
                await asyncio.wait_for(manual_ready.wait(), 5)
                return res

            async def coord_manual_proc(self, *args, **kwargs):
                manual_ready.set()
                return await orig_update_proc(self, *args, **kwargs)

            monkeypatch.setattr(CareSessionService, "append_session_procedure_note", coord_ai_proc)
            monkeypatch.setattr(CareSessionService, "update_session_procedure", coord_manual_proc)

            async def _manual_patch_proc():
                await asyncio.wait_for(ai_flushed.wait(), 5)
                return await client.patch(
                    "/api/v1/patients/1001/care-sessions/7001/procedures/8001",
                    json={"procedure_notes": f"{proc_snap}\nManual stale proc edit."},
                )

            c_proc_res, m_proc_res = await asyncio.gather(
                client.post(
                    f"/api/v1/ai/actions/{d_proc_conc['action_id']}/confirm",
                    json={
                        "version": 1,
                        "challenge": d_proc_conc["confirmation_challenge"],
                        "idempotency_key": "t025-proc-conc-conf",
                    },
                ),
                _manual_patch_proc(),
            )
            assert c_proc_res.status_code == 200, c_proc_res.text
            assert m_proc_res.status_code == 200, m_proc_res.text

            # Restore monkeypatched methods
            monkeypatch.setattr(CareSessionService, "append_session_procedure_note", orig_append_proc)
            monkeypatch.setattr(CareSessionService, "update_session_procedure", orig_update_proc)

            # Replay must not duplicate note
            replay_proc = await client.post(
                f"/api/v1/ai/actions/{d_proc_conc['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": d_proc_conc["confirmation_challenge"],
                    "idempotency_key": "t025-proc-conc-conf",
                },
            )
            assert replay_proc.status_code == 200
            assert replay_proc.json()["data"]["replayed"] is True

            cs_proc_after = (
                await client.get("/api/v1/patients/1001/care-sessions/7001")
            ).json()["data"]["procedures"][0]["procedure_notes"]
            assert "AI concurrent proc update." in cs_proc_after
            assert "Manual stale proc edit." in cs_proc_after
            assert cs_proc_after.count("AI concurrent proc update.") == 1

            # 3. Stale CareSessionDraft snapshot in finish_session vs AI session_procedure note
            draft_save = await client.put(
                "/api/v1/patients/1001/care-sessions/draft",
                json={
                    "care_session_id": 7001,
                    "draft_data": {"proc_notes_8001": "Draft snapshot proc note before finish."},
                },
            )
            assert draft_save.status_code == 200, draft_save.text

            d_before_fin = (
                await client.post(
                    f"/api/v1/ai/conversations/{cid}/send",
                    json={
                        "text": "Note for procedure 8001: AI procedure note before finish.",
                        "source_refs": [{"kind": "care_session", "id": 7001}],
                        "client_request_id": "t025-fin-proc-1",
                    },
                )
            ).json()["data"]["action_drafts"][0]
            fin_ai = await client.post(
                f"/api/v1/ai/actions/{d_before_fin['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": d_before_fin["confirmation_challenge"],
                    "idempotency_key": "t025-fin-proc-conf",
                },
            )
            assert fin_ai.status_code == 200, fin_ai.text

            fin_res = await client.post(
                "/api/v1/patients/1001/care-sessions/7001/finish",
                json={"notes": "Final visit sign-off."},
            )
            assert fin_res.status_code == 200, fin_res.text
            fin_data = fin_res.json()["data"]
            assert fin_data["status"] == "completed"
            fin_proc_notes = fin_data["procedures"][0]["procedure_notes"]
            assert "Draft snapshot proc note before finish." in fin_proc_notes
            assert "AI procedure note before finish." in fin_proc_notes
            assert "AI concurrent proc update." in fin_proc_notes
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t025_anchored_command_header_mixed_arabic_negation_and_incidental_numbers(
    pg_t025_env, monkeypatch
):
    """Mixed Arabic negation cannot be stripped by token bag; incidental numbers cannot bind procedure/tooth."""
    from backend.ai.clinical_note_semantics import derive_author_origin_clinical_note

    res_unanchored = derive_author_origin_clinical_note(
        source_text="دون تغير. لا نزيف.",
        params={"content": "تغير. لا نزيف."},
    )
    assert res_unanchored.status == "rejected"

    res_anchored_ok = derive_author_origin_clinical_note(
        source_text="سجل ملاحظة: دون تغير. لا نزيف.",
        params={"content": "دون تغير. لا نزيف."},
    )
    assert res_anchored_ok.status == "exact"
    assert res_anchored_ok.authored_content == "دون تغير. لا نزيف."

    res_anchored_bad = derive_author_origin_clinical_note(
        source_text="سجل ملاحظة: دون تغير. لا نزيف.",
        params={"content": "تغير. لا نزيف."},
    )
    assert res_anchored_bad.status == "rejected"

    engine = create_async_engine(pg_t025_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    authored = "Patient age 36. Existing encounter 8001 is closed."
    try:
        doc1 = await _load_user(factory, 101, 1)
        agent = AIAgent()
        agent.client = make_async_test_double(
            AsyncMock(
                return_value=_completion(
                    json.dumps(
                        {
                            "tool": "record_medical_note",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "note_type": "general",
                                "content": authored,
                                "storage_location": "session_procedure",
                                "work_item_id": 8001,
                                "tooth_number": "36",
                            },
                        }
                    )
                )
            )
        )
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        async with _http_client_for_user(factory, doc1) as client:
            cid = (
                await client.post(
                    "/api/v1/ai/conversations",
                    json={"kind": "patient", "patient_id": 1001},
                )
            ).json()["data"]["id"]
            send_res = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": authored,
                    "source_refs": [{"kind": "care_session", "id": 7001}],
                    "client_request_id": "t025-incidental-num",
                },
            )
            assert send_res.status_code == 200, send_res.text
            d0 = send_res.json()["data"]["action_drafts"][0]
            assert d0["work_item_id"] is None
            assert d0["tooth_key"] is None
            assert d0["confirmation_eligible"] is False
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t025_duplicate_and_substring_note_multiplicity_and_manual_null_whitespace(
    pg_t025_env, monkeypatch
):
    """Preserve exact multiplicity/substring entries across PUT/PATCH/finish while keeping manual NULL & whitespace."""
    engine = create_async_engine(pg_t025_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        doc1 = await _load_user(factory, 101, 1)
        async with _http_client_for_user(factory, doc1) as client:
            # 1. With 0 protected AI note events, manual whitespace and notes=None keep exact API semantics
            v_ws = (await client.get("/api/v1/patients/1001")).json()["data"]["version"]
            r_ws = await client.put(
                "/api/v1/patients/1001",
                json={"notes": "  manual   spacing  ", "version": v_ws},
            )
            assert r_ws.status_code == 200, r_ws.text
            pat_after_ws = (await client.get("/api/v1/patients/1001")).json()["data"]
            assert pat_after_ws["notes"] == "  manual   spacing  "

            r_null = await client.put(
                "/api/v1/patients/1001",
                json={"notes": None, "version": pat_after_ws["version"]},
            )
            assert r_null.status_code == 200, r_null.text
            assert (await client.get("/api/v1/patients/1001")).json()["data"]["notes"] is None

            agent = AIAgent()
            agent.client = make_async_test_double(
                AsyncMock(
                    side_effect=[
                        _completion(json.dumps({"tool": "record_medical_note", "parameters": {"patient_name": "Ahmed Visible", "note_type": "general", "content": "Recheck pain."}})),
                        _completion(json.dumps({"tool": "record_medical_note", "parameters": {"patient_name": "Ahmed Visible", "note_type": "general", "content": "Recheck pain."}})),
                        _completion(json.dumps({"tool": "record_medical_note", "parameters": {"patient_name": "Ahmed Visible", "note_type": "general", "content": "Recheck pain. Mild percussion."}})),
                        _completion(json.dumps({"tool": "record_medical_note", "parameters": {"patient_name": "Ahmed Visible", "note_type": "procedure", "content": "Endo check.", "storage_location": "session_procedure", "work_item_id": 8001}})),
                        _completion(json.dumps({"tool": "record_medical_note", "parameters": {"patient_name": "Ahmed Visible", "note_type": "procedure", "content": "Endo check.", "storage_location": "session_procedure", "work_item_id": 8001}})),
                        _completion(json.dumps({"tool": "record_medical_note", "parameters": {"patient_name": "Ahmed Visible", "note_type": "procedure", "content": "Endo check. Dry canal.", "storage_location": "session_procedure", "work_item_id": 8001}})),
                    ]
                )
            )
            monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

            cid = (
                await client.post(
                    "/api/v1/ai/conversations",
                    json={"kind": "patient", "patient_id": 1001},
                )
            ).json()["data"]["id"]

            # 2. Confirm 2 identical + 1 superset patient_file notes within same minute + stale PUT substring test
            last_pf_conf = None
            for idx, text_msg in enumerate(
                ("Recheck pain.", "Recheck pain.", "Recheck pain. Mild percussion."), start=1
            ):
                s_res = await client.post(
                    f"/api/v1/ai/conversations/{cid}/send",
                    json={"text": text_msg, "client_request_id": f"t025-pf-dup-{idx}"},
                )
                d = s_res.json()["data"]["action_drafts"][0]
                p = await client.patch(
                    f"/api/v1/ai/actions/{d['action_id']}",
                    json={"version": d["version"], "parameters": {"storage_location": "patient_file"}},
                )
                d_ready = p.json()["data"]
                last_pf_conf = (
                    d_ready["action_id"],
                    d_ready["version"],
                    d_ready["confirmation_challenge"],
                    f"t025-pf-dup-conf-{idx}",
                )
                c = await client.post(
                    f"/api/v1/ai/actions/{d_ready['action_id']}/confirm",
                    json={
                        "version": d_ready["version"],
                        "challenge": d_ready["confirmation_challenge"],
                        "idempotency_key": f"t025-pf-dup-conf-{idx}",
                    },
                )
                assert c.status_code == 200 and c.json()["data"]["saved"] is True

            # Replay must not add another patient_file note
            pf_rep = await client.post(
                f"/api/v1/ai/actions/{last_pf_conf[0]}/confirm",
                json={"version": last_pf_conf[1], "challenge": last_pf_conf[2], "idempotency_key": last_pf_conf[3]},
            )
            assert pf_rep.status_code == 200 and pf_rep.json()["data"]["replayed"] is True

            # Stale PUT containing a superset phrase omits exact entries; all 3 AI entries survive
            v_stale = (await client.get("/api/v1/patients/1001")).json()["data"]["version"]
            put_stale = await client.put(
                "/api/v1/patients/1001",
                json={"notes": "Manual only Recheck pain.", "version": v_stale},
            )
            assert put_stale.status_code == 200, put_stale.text
            pf_after = (await client.get("/api/v1/patients/1001")).json()["data"]["notes"]
            pf_lines = [ln.strip() for ln in pf_after.splitlines()]
            assert sum(1 for ln in pf_lines if ln.endswith(": Recheck pain.")) == 2, pf_after
            assert sum(1 for ln in pf_lines if ln.endswith(": Recheck pain. Mild percussion.")) == 1, pf_after

            # 3. Confirm 2 identical + 1 superset procedure notes + replay + stale draft finish_session
            last_pr_conf = None
            for idx, proc_msg in enumerate(
                ("Endo check.", "Endo check.", "Endo check. Dry canal."), start=1
            ):
                s_res = await client.post(
                    f"/api/v1/ai/conversations/{cid}/send",
                    json={
                        "text": f"Note for procedure 8001: {proc_msg}",
                        "source_refs": [{"kind": "care_session", "id": 7001}],
                        "client_request_id": f"t025-pr-dup-{idx}",
                    },
                )
                d_ready = s_res.json()["data"]["action_drafts"][0]
                assert d_ready["confirmation_eligible"] is True
                last_pr_conf = (
                    d_ready["action_id"],
                    d_ready["version"],
                    d_ready["confirmation_challenge"],
                    f"t025-pr-dup-conf-{idx}",
                )
                c = await client.post(
                    f"/api/v1/ai/actions/{d_ready['action_id']}/confirm",
                    json={
                        "version": d_ready["version"],
                        "challenge": d_ready["confirmation_challenge"],
                        "idempotency_key": f"t025-pr-dup-conf-{idx}",
                    },
                )
                assert c.status_code == 200 and c.json()["data"]["saved"] is True

            pr_rep = await client.post(
                f"/api/v1/ai/actions/{last_pr_conf[0]}/confirm",
                json={"version": last_pr_conf[1], "challenge": last_pr_conf[2], "idempotency_key": last_pr_conf[3]},
            )
            assert pr_rep.status_code == 200 and pr_rep.json()["data"]["replayed"] is True

            await client.put(
                "/api/v1/patients/1001/care-sessions/draft",
                json={
                    "care_session_id": 7001,
                    "draft_data": {"proc_notes_8001": "Draft note mentioning Endo check. without full line."},
                },
            )
            fin = await client.post(
                "/api/v1/patients/1001/care-sessions/7001/finish",
                json={"notes": "Sign-off"},
            )
            assert fin.status_code == 200, fin.text
            proc_after = fin.json()["data"]["procedures"][0]["procedure_notes"]
            proc_lines = [ln.strip() for ln in proc_after.splitlines()]
            assert sum(1 for ln in proc_lines if ln == "Endo check.") == 2, proc_after
            assert sum(1 for ln in proc_lines if ln == "Endo check. Dry canal.") == 1, proc_after
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t025_multiline_overlap_order_ambiguity_and_body_directive_guards(
    pg_t025_env, monkeypatch
):
    """Preserve multiline overlapping entries in both orders/patient-file and block body/ambiguous selectors."""
    from backend.ai.clinical_note_semantics import merge_protected_note_entries

    first = "Sensitivity on recheck."
    second = "Sensitivity on recheck.\nMild tenderness."

    # 1. Reversed event order [second, first] + identical multiline repeat [first, second, second]
    changed_rev, saved_rev = merge_protected_note_entries(
        f"{second}\n{first}", f"Manual.\n{second}", [second, first]
    )
    assert changed_rev is True and saved_rev is not None
    assert saved_rev.count(second) == 1
    assert saved_rev.splitlines().count(first) == 2

    changed_rep, saved_rep = merge_protected_note_entries(
        f"{first}\n{second}\n{second}", f"Manual.\n{second}", [first, second, second]
    )
    assert changed_rep is True and saved_rep is not None
    assert saved_rep.count(second) == 2
    assert saved_rep.splitlines().count(first) == 3

    # 2. Equivalent same-minute patient-file timestamped multiline overlap + manual delete non-resurrection
    pf_ev1 = "[2026-11-18 10:45] 📝 ملاحظة: Sensitivity on recheck."
    pf_ev2 = "[2026-11-18 10:45] 📝 ملاحظة: Sensitivity on recheck.\nMild tenderness."
    changed_pf, saved_pf = merge_protected_note_entries(
        f"{pf_ev1}\n{pf_ev2}", f"Manual.\n{pf_ev2}", [pf_ev1, pf_ev2]
    )
    assert changed_pf is True and saved_pf is not None
    assert saved_pf.count(pf_ev2) == 1
    assert saved_pf.splitlines().count(pf_ev1) == 2
    assert saved_pf.splitlines().count("Mild tenderness.") == 1

    changed_del, saved_del = merge_protected_note_entries(
        pf_ev2, f"Manual.\n{pf_ev2}", [pf_ev1, pf_ev2]
    )
    assert changed_del is False and saved_del == f"Manual.\n{pf_ev2}"

    engine = create_async_engine(pg_t025_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    body_wi_text = "Imported clinical note quotes interface field work_item_id: 8001."
    body_hash_text = "Prior encounter #36 is closed. Sensitivity persists."
    ambig_proc_hdr = "Note for procedure 8001 for procedure 8002: Sensitivity check."
    ambig_tooth_hdr = "Note for tooth 36 on tooth 46: Sensitivity check on 36 and 46."
    try:
        doc1 = await _load_user(factory, 101, 1)
        agent = AIAgent()
        agent.client = make_async_test_double(
            AsyncMock(
                side_effect=[
                    _completion(json.dumps({"tool": "record_medical_note", "parameters": {"patient_name": "Ahmed Visible", "note_type": "general", "content": body_wi_text, "storage_location": "session_procedure", "work_item_id": 8001}})),
                    _completion(json.dumps({"tool": "record_medical_note", "parameters": {"patient_name": "Ahmed Visible", "note_type": "general", "content": body_hash_text, "tooth_number": "36"}})),
                    _completion(json.dumps({"tool": "record_medical_note", "parameters": {"patient_name": "Ahmed Visible", "note_type": "general", "content": "Sensitivity check.", "storage_location": "session_procedure", "work_item_id": 8001}})),
                    _completion(json.dumps({"tool": "record_medical_note", "parameters": {"patient_name": "Ahmed Visible", "note_type": "general", "content": "Sensitivity check on 36 and 46.", "tooth_number": "36"}})),
                    _completion(json.dumps({"tool": "record_medical_note", "parameters": {"patient_name": "Ahmed Visible", "note_type": "general", "content": first}})),
                    _completion(json.dumps({"tool": "record_medical_note", "parameters": {"patient_name": "Ahmed Visible", "note_type": "general", "content": second}})),
                ]
            )
        )
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        async with _http_client_for_user(factory, doc1) as client:
            cid = (
                await client.post(
                    "/api/v1/ai/conversations",
                    json={"kind": "patient", "patient_id": 1001},
                )
            ).json()["data"]["id"]

            # 3. Body quoted work_item_id & encounter #36 never become authoritative scope
            r_wi = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": body_wi_text,
                    "source_refs": [{"kind": "care_session", "id": 7001}],
                    "client_request_id": "t025-r3-body-wi",
                },
            )
            assert r_wi.status_code == 200, r_wi.text
            d_wi = r_wi.json()["data"]["action_drafts"][0]
            assert d_wi["confirmation_eligible"] is False
            assert d_wi["work_item_id"] is None

            r_hash = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": body_hash_text,
                    "source_refs": [{"kind": "care_session", "id": 7001}],
                    "client_request_id": "t025-r3-body-hash",
                },
            )
            assert r_hash.status_code == 200, r_hash.text
            d_hash = r_hash.json()["data"]["action_drafts"][0]
            assert d_hash["tooth_key"] is None

            # 4. Multiple explicit procedures/teeth in header never let model pick winner
            r_amb = await client.post(
                "/api/v1/ai/query",
                json={
                    "text": ambig_proc_hdr,
                    "source_refs": [{"kind": "care_session", "id": 7001}],
                    "idempotency_key": "t025-r3-ambig-proc",
                },
            )
            assert r_amb.status_code == 200, r_amb.text
            amb_body = r_amb.json()
            assert amb_body["success"] is True, amb_body
            amb_data = amb_body["data"]
            assert amb_data["confirmation_eligible"] is False
            assert amb_data.get("work_item_id") is None

            r_amb_t = await client.post(
                "/api/v1/ai/query",
                json={
                    "text": ambig_tooth_hdr,
                    "source_refs": [{"kind": "care_session", "id": 7001}],
                    "idempotency_key": "t025-r3-ambig-tooth",
                },
            )
            assert r_amb_t.status_code == 200, r_amb_t.text
            assert r_amb_t.json()["data"].get("tooth_key") is None

            # 5. Live PG14 patient_file HTTP multiline prefix overlap + stale PUT + replay
            v_init_pf = (await client.get("/api/v1/patients/1001")).json()["data"]["version"]
            await client.put(
                "/api/v1/patients/1001",
                json={"notes": "Initial manual line.", "version": v_init_pf},
            )
            confs = []
            for idx, msg_txt in enumerate((first, second), start=1):
                s_pf = await client.post(
                    f"/api/v1/ai/conversations/{cid}/send",
                    json={"text": msg_txt, "client_request_id": f"t025-r3-pf-ov-{idx}"},
                )
                d_pf = s_pf.json()["data"]["action_drafts"][0]
                p_pf = await client.patch(
                    f"/api/v1/ai/actions/{d_pf['action_id']}",
                    json={"version": d_pf["version"], "parameters": {"storage_location": "patient_file"}},
                )
                d_rdy = p_pf.json()["data"]
                c_pf = await client.post(
                    f"/api/v1/ai/actions/{d_rdy['action_id']}/confirm",
                    json={
                        "version": d_rdy["version"],
                        "challenge": d_rdy["confirmation_challenge"],
                        "idempotency_key": f"t025-r3-pf-ov-conf-{idx}",
                    },
                )
                assert c_pf.status_code == 200 and c_pf.json()["data"]["saved"] is True
                confs.append((d_rdy["action_id"], d_rdy["version"], d_rdy["confirmation_challenge"], f"t025-r3-pf-ov-conf-{idx}"))

            rep_pf = await client.post(
                f"/api/v1/ai/actions/{confs[-1][0]}/confirm",
                json={"version": confs[-1][1], "challenge": confs[-1][2], "idempotency_key": confs[-1][3]},
            )
            assert rep_pf.status_code == 200 and rep_pf.json()["data"]["replayed"] is True

            live_pf_data = (await client.get("/api/v1/patients/1001")).json()["data"]
            live_pf_notes = live_pf_data["notes"]
            # Stale PUT keeps the second (two-line) timestamped block while omitting the standalone first block
            block_idx = live_pf_notes.rfind("📝 ملاحظة: Sensitivity on recheck.\nMild tenderness.")
            line_start = live_pf_notes.rfind("[", 0, block_idx)
            two_line_entry = live_pf_notes[line_start:].strip()
            put_res = await client.put(
                "/api/v1/patients/1001",
                json={"notes": f"Manual follow-up.\n{two_line_entry}", "version": live_pf_data["version"]},
            )
            assert put_res.status_code == 200, put_res.text
            final_pf_notes = (await client.get("/api/v1/patients/1001")).json()["data"]["notes"]
            assert final_pf_notes.count(two_line_entry) == 1, final_pf_notes
            assert final_pf_notes.count("📝 ملاحظة: Sensitivity on recheck.") == 2, final_pf_notes
            assert "Manual follow-up." in final_pf_notes
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t025_long_chart_iterative_merge_and_conflict_bounds(pg_t025_env, monkeypatch):
    """Long 1600+ line charts reconcile iteratively across PUT/PATCH/finish; unsafe ambiguity fails 409 cleanly."""
    from backend.ai.clinical_note_semantics import (
        ProtectedNoteMergeConflictError,
        merge_protected_note_entries,
    )

    obs = "Postoperative check: mucosa healing well."
    long_chart = "\n".join([obs] * 1600)
    changed, saved = merge_protected_note_entries(
        long_chart, "Updated manual postoperative summary.", [obs]
    )
    assert changed is True
    assert saved == f"Updated manual postoperative summary.\n{obs}"

    # Ambiguous pathological overlap across >12 distinct overlapping blocks raises explicit conflict
    overlap_entries = [
        "\n".join(["Postoperative check."] * (i + 1)) for i in range(13)
    ]
    overlap_lines = "\n".join(["Postoperative check."] * 100)
    with pytest.raises(ProtectedNoteMergeConflictError):
        merge_protected_note_entries(overlap_lines, "Stale edit", overlap_entries)

    engine = create_async_engine(pg_t025_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        doc1 = await _load_user(factory, 101, 1)
        agent = AIAgent()
        agent.client = make_async_test_double(
            AsyncMock(
                side_effect=[
                    _completion(json.dumps({"tool": "record_medical_note", "parameters": {"patient_name": "Ahmed Visible", "note_type": "general", "content": obs}})),
                    _completion(json.dumps({"tool": "record_medical_note", "parameters": {"patient_name": "Ahmed Visible", "note_type": "procedure", "content": obs, "storage_location": "session_procedure", "work_item_id": 8001}})),
                ]
            )
        )
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        async with _http_client_for_user(factory, doc1) as client:
            # 1. Long patient chart HTTP PUT with 1600 manual lines + confirmed protected note
            v_long_init = (await client.get("/api/v1/patients/1001")).json()["data"]["version"]
            await client.put(
                "/api/v1/patients/1001",
                json={"notes": long_chart, "version": v_long_init},
            )
            cid = (
                await client.post(
                    "/api/v1/ai/conversations",
                    json={"kind": "patient", "patient_id": 1001},
                )
            ).json()["data"]["id"]

            d_pf = (
                await client.post(
                    f"/api/v1/ai/conversations/{cid}/send",
                    json={"text": obs, "client_request_id": "t025-r4-long-pf"},
                )
            ).json()["data"]["action_drafts"][0]
            p_pf = (
                await client.patch(
                    f"/api/v1/ai/actions/{d_pf['action_id']}",
                    json={"version": d_pf["version"], "parameters": {"storage_location": "patient_file"}},
                )
            ).json()["data"]
            c_pf = await client.post(
                f"/api/v1/ai/actions/{p_pf['action_id']}/confirm",
                json={"version": p_pf["version"], "challenge": p_pf["confirmation_challenge"], "idempotency_key": "t025-r4-long-pf-c"},
            )
            assert c_pf.status_code == 200 and c_pf.json()["data"]["saved"] is True

            v_long_put = (await client.get("/api/v1/patients/1001")).json()["data"]["version"]
            put_long = await client.put(
                "/api/v1/patients/1001",
                json={"notes": "Manual summary only.", "version": v_long_put},
            )
            assert put_long.status_code == 200, put_long.text
            pf_notes = (await client.get("/api/v1/patients/1001")).json()["data"]["notes"]
            assert "Manual summary only." in pf_notes
            assert obs in pf_notes

            # 2. Long procedure note HTTP PATCH + finish_session
            d_pr = (
                await client.post(
                    f"/api/v1/ai/conversations/{cid}/send",
                    json={
                        "text": f"Note for procedure 8001: {obs}",
                        "source_refs": [{"kind": "care_session", "id": 7001}],
                        "client_request_id": "t025-r4-long-pr",
                    },
                )
            ).json()["data"]["action_drafts"][0]
            c_pr = await client.post(
                f"/api/v1/ai/actions/{d_pr['action_id']}/confirm",
                json={"version": d_pr["version"], "challenge": d_pr["confirmation_challenge"], "idempotency_key": "t025-r4-long-pr-c"},
            )
            assert c_pr.status_code == 200 and c_pr.json()["data"]["saved"] is True

            long_proc_manual = "\n".join(["Routine postoperative check."] * 1600)
            patch_proc = await client.patch(
                "/api/v1/patients/1001/care-sessions/7001/procedures/8001",
                json={"procedure_notes": long_proc_manual},
            )
            assert patch_proc.status_code == 200, patch_proc.text
            assert obs in patch_proc.json()["data"]["procedure_notes"]

            fin = await client.post(
                "/api/v1/patients/1001/care-sessions/7001/finish",
                json={"notes": "Completed."},
            )
            assert fin.status_code == 200, fin.text
            assert obs in fin.json()["data"]["procedures"][0]["procedure_notes"]

            # 3. Verify explicit 409 conflict leaves DB row unmodified
            with monkeypatch.context() as mp:
                def _raise_conflict(*args, **kwargs):
                    raise ProtectedNoteMergeConflictError("Explicit merge conflict.")

                mp.setattr(
                    "backend.services.patient_service.merge_protected_note_entries",
                    _raise_conflict,
                )
                before_data = (await client.get("/api/v1/patients/1001")).json()["data"]
                before_notes = before_data["notes"]
                conflict_put = await client.put(
                    "/api/v1/patients/1001",
                    json={"notes": "Should not overwrite on 409.", "version": before_data["version"]},
                )
                assert conflict_put.status_code == 409
                after_notes = (await client.get("/api/v1/patients/1001")).json()["data"]["notes"]
                assert after_notes == before_notes
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t025_provider_omission_and_disagreement_preserves_author_scope(
    pg_t025_env, monkeypatch
):
    """Author-specified anchored procedure/tooth/addendum scope survives provider omission or disagreement."""
    engine = create_async_engine(pg_t025_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        doc1 = await _load_user(factory, 101, 1)
        agent = AIAgent()
        agent.client = make_async_test_double(
            AsyncMock(
                side_effect=[
                    # 1. Provider omits storage_location & work_item_id
                    _completion(json.dumps({"tool": "record_medical_note", "parameters": {"patient_name": "Ahmed Visible", "note_type": "general", "content": "Postoperative sensitivity unchanged."}})),
                    # 2. Provider disagrees on storage_location, work_item_id & tooth_number
                    _completion(json.dumps({"tool": "record_medical_note", "parameters": {"patient_name": "Ahmed Visible", "note_type": "general", "content": "Postoperative edema resolved.", "storage_location": "care_session", "work_item_id": 8002, "tooth_number": "46"}})),
                    # 3. Provider omits tooth_number on anchored tooth command
                    _completion(json.dumps({"tool": "record_medical_note", "parameters": {"patient_name": "Ahmed Visible", "note_type": "general", "content": "Normal healing."}})),
                    # 4. Provider omits storage_location="session_addendum"
                    _completion(json.dumps({"tool": "record_medical_note", "parameters": {"patient_name": "Ahmed Visible", "note_type": "general", "content": "Addendum after review: Postoperative follow-up unchanged"}})),
                ]
            )
        )
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        async with _http_client_for_user(factory, doc1) as client:
            cid = (
                await client.post(
                    "/api/v1/ai/conversations",
                    json={"kind": "patient", "patient_id": 1001},
                )
            ).json()["data"]["id"]

            r1 = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": "Note for procedure 8001: Postoperative sensitivity unchanged.",
                    "source_refs": [{"kind": "care_session", "id": 7001}],
                    "client_request_id": "t025-r4-omit-proc",
                },
            )
            assert r1.status_code == 200, r1.text
            d1 = r1.json()["data"]["action_drafts"][0]
            assert d1["storage_location"] == "session_procedure"
            assert d1["work_item_id"] == 8001
            assert d1["confirmation_eligible"] is True

            r2 = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": "Note for procedure 8001 tooth 36: Postoperative edema resolved.",
                    "source_refs": [{"kind": "care_session", "id": 7001}],
                    "client_request_id": "t025-r4-disagree-proc",
                },
            )
            assert r2.status_code == 200, r2.text
            d2 = r2.json()["data"]["action_drafts"][0]
            assert d2["storage_location"] == "session_procedure"
            assert d2["work_item_id"] == 8001
            assert d2["tooth_key"] == "36"

            r3 = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": "Record note for tooth 36: Normal healing.",
                    "source_refs": [{"kind": "care_session", "id": 7001}],
                    "client_request_id": "t025-r4-omit-tooth",
                },
            )
            assert r3.status_code == 200, r3.text
            d3 = r3.json()["data"]["action_drafts"][0]
            assert d3["tooth_key"] == "36"
            assert d3["confirmation_eligible"] is True

            r4 = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": "Addendum after review: Postoperative follow-up unchanged",
                    "source_refs": [{"kind": "care_session", "id": 7003}],
                    "client_request_id": "t025-r4-omit-add",
                },
            )
            assert r4.status_code == 200, r4.text
            d4 = r4.json()["data"]["action_drafts"][0]
            assert d4["storage_location"] == "session_addendum"
            assert d4["confirmation_eligible"] is False
            assert "reason" in d4["missing_fields"]
    finally:
        await engine.dispose()


@pytest.mark.parametrize(
    "protected",
    [
        [f"Reviewed visit observation number {idx}." for idx in range(20)],
        ["Stable reviewed observation."] * 400,
    ],
    ids=["twenty-distinct-entries", "four-hundred-repeated-entries"],
)
def test_t025_manual_merge_counts_disjoint_notes_without_search(protected):
    from backend.ai.clinical_note_semantics import merge_protected_note_entries

    before = "\n".join(["Old manual paragraph.", *protected])
    changed, after = merge_protected_note_entries(before, "Edited manual paragraph.", protected)
    assert changed is True
    assert after == "\n".join(["Edited manual paragraph.", *protected])
