"""Live PostgreSQL 14 integration, concurrency, fault-injection & RLS tests for T022 (Slice A05).

Verifies the composable `ActionExecutor` transaction boundary:
1. Supplier inventory & rejection of non-composable writers (registration + runtime commit/rollback traps).
2. Production HTTP confirm path remains execution_deferred; fixture-only HTTP & service paths perform
   real PostgreSQL transactional writes with bounded content-free receipts.
3. Exact single-claim concurrency across independent PG14 connections (same key & different keys),
   idempotency conflicts (changed action/version/payload), fresh-worker replay after restart/TTL,
   and truthful distinction of executing / failed / uncertain / succeeded.
4. Fault injection: failure after flush before receipt, failure before commit, commit-ack uncertainty
   with fresh-connection verification (both committed-before-drop and rolled-back-before-drop).
5. Cross-tenant / cross-owner RLS isolation, live role/visibility/rollout revocation, cancel/delete,
   bare "yes" / stale challenges, receipt survival after conversation deletion, and manual API preservation.
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, AsyncIterator
from unittest.mock import AsyncMock

import psycopg2
import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session, sessionmaker

from backend import models, schemas
from backend.testing.ai_confirmation import confirmation_headers
from backend.ai.agent.core import AIAgent
from backend.ai.agent.state_manager import state_manager
from backend.core.tenancy import get_current_tenant_id
from backend.database import get_async_db
from backend.main import app
from backend.models.assistant import (
    CONFIRMATION_TTL_MINUTES,
    AssistantActionDraft,
    AssistantExecution,
)
from backend.routers.auth.dependencies import get_current_user
from backend.schemas.assistant_actions import ActionDraftConfirmRequest
from backend.scripts import preflight_migrations
from backend.services.assistant_action_executor import (
    PRODUCTION_ACTION_WRITER_REGISTRY,
    SUPPLIER_COMPOSABILITY_INVENTORY,
    ActionExecutionContext,
    ActionExecutor,
    ActionWriteOutcome,
    ActionWriterRegistry,
    ActionWriterSpec,
    NonComposableWriterError,
    WriterContractError,
    get_action_writer_registry,
)
from backend.services.assistant_actions_service import AssistantActionsService
from backend.services.billing_service import BillingService
from backend.services.clinical_service import ClinicalService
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
    db_name = f"dentix_t022_{uuid.uuid4().hex[:10]}"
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
    role_name = "dentix_t022_restricted"
    role_pw = "dentix_t022_pw"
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
def pg_t022_env():
    base_url = _resolve_pg_base_url()
    if base_url is None:
        pytest.skip("PostgreSQL URL not configured for live T022 tests.")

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
                        name="T022 Clinic One",
                        is_active=True,
                        plan_id=1,
                        plan="professional",
                        subscription_status="active",
                    ),
                    models.Tenant(
                        id=2,
                        name="T022 Clinic Two",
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
                        username="doc1_t022",
                        email="doc1@t022.test",
                        hashed_password="x",
                        full_name="Doc One",
                        role="doctor",
                        patient_visibility_mode="all_assigned",
                        is_active=True,
                    ),
                    models.User(
                        id=102,
                        tenant_id=1,
                        username="admin2_t022",
                        email="admin2@t022.test",
                        hashed_password="x",
                        full_name="Admin Two",
                        role="admin",
                        is_active=True,
                    ),
                    models.User(
                        id=103,
                        tenant_id=1,
                        username="rec3_t022",
                        email="rec3@t022.test",
                        hashed_password="x",
                        full_name="Rec Three",
                        role="receptionist",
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
                ]
            )
            session.flush()
            session.add(
                models.CareSession(
                    id=7001,
                    tenant_id=1,
                    patient_id=1001,
                    provider_user_id=101,
                    status="in_progress",
                )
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
                    username="admin_c2_t022",
                    email="admin_c2@t022.test",
                    hashed_password="x",
                    full_name="Admin Clinic Two",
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
def _t022_env(monkeypatch, tmp_path, pg_t022_env):
    state_manager._sessions.clear()
    monkeypatch.setenv("ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.delenv("ENCRYPTION_PREVIOUS_KEYS", raising=False)
    monkeypatch.setenv("SUBSCRIPTION_ENFORCEMENT_MODE", "enforce")
    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")
    monkeypatch.setenv("AI_READ_ONLY", "false")
    monkeypatch.setenv("AI_GLOBAL_DISABLE", "false")
    configure_synthetic_provider_env(monkeypatch, tmp_path)

    sys_pg_engine = create_engine(pg_t022_env["admin_url"], future=True)
    sys_pg_async_engine = create_async_engine(pg_t022_env["admin_async_url"], future=True)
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
        conn.execute(
            text(
                "TRUNCATE TABLE assistant_executions, assistant_action_drafts, "
                "assistant_messages, assistant_conversations, assistant_request_runs, "
                "assistant_deletion_records, assistant_provider_windows, "
                "ai_reservations, ai_quota_windows, ai_logs "
                "RESTART IDENTITY CASCADE"
            )
        )
        conn.execute(text("DELETE FROM doctor_commission_postings"))
        conn.execute(text("DELETE FROM payment_allocations"))
        conn.execute(text("DELETE FROM payments"))
        conn.execute(text("DELETE FROM treatments"))
        conn.execute(text("DELETE FROM appointments"))
        conn.execute(text("DELETE FROM patients WHERE id >= 3000"))
        conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
        conn.execute(
            text(
                "UPDATE users SET role = 'doctor', patient_visibility_mode = 'all_assigned', is_active = true "
                "WHERE id = 101"
            )
        )
        conn.execute(
            text("UPDATE patients SET assigned_doctor_id = 101, is_deleted = false WHERE id IN (1001, 1002)")
        )
        conn.execute(
            text(
                "UPDATE care_sessions SET status = 'in_progress' WHERE id = 7001"
            )
        )
        conn.execute(
            text(
                "UPDATE tenant_features SET is_enabled = true "
                "WHERE tenant_id = 1 AND feature_key = 'clinical_vnext_native_writes'"
            )
        )

    yield

    try:
        asyncio.get_event_loop().run_until_complete(sys_pg_async_engine.dispose())
    except RuntimeError:
        pass
    sys_pg_engine.dispose()
    app.dependency_overrides.clear()


async def _load_user(factory: async_sessionmaker[AsyncSession], user_id: int, tenant_id: int) -> models.User:
    async with factory() as s:
        await s.execute(
            text("SELECT set_config('rls.tenant_id', :tid, true), set_config('rls.user_id', :uid, true)"),
            {"tid": str(tenant_id), "uid": str(user_id)},
        )
        user = (
            await s.execute(
                select(models.User).where(
                    models.User.id == user_id,
                    models.User.tenant_id == tenant_id,
                )
            )
        ).scalars().one()
        return user


@asynccontextmanager
async def _http_client_for_user(
    factory: async_sessionmaker[AsyncSession],
    user: models.User,
    *,
    writer_registry: ActionWriterRegistry | None = None,
) -> AsyncIterator[AsyncClient]:
    async def override_get_db():
        async with factory() as session:
            await session.execute(
                text(
                    "SELECT set_config('rls.tenant_id', :tid, true), "
                    "set_config('rls.user_id', :uid, true)"
                ),
                {"tid": str(user.tenant_id), "uid": str(user.id)},
            )
            yield session

    async def override_get_user():
        return user

    async def override_get_tenant():
        return user.tenant_id

    app.dependency_overrides[get_async_db] = override_get_db
    app.dependency_overrides[get_current_user] = override_get_user
    app.dependency_overrides[get_current_tenant_id] = override_get_tenant
    if writer_registry is not None:
        app.dependency_overrides[get_action_writer_registry] = lambda: writer_registry
    try:
        async with AsyncClient(
            event_hooks={"request": [confirmation_headers(factory, user.tenant_id)]},
            transport=ASGITransport(app=app),
            base_url="http://testserver",
            headers={"Authorization": "Bearer synthetic-test-token"},
        ) as client:
            yield client
    finally:
        app.dependency_overrides.clear()


async def _issue_appointment_draft(
    client: AsyncClient,
    *,
    patient_id: int = 1001,
    patient_name: str = "Ahmed Visible Patient",
    date_str: str = "2026-12-10",
    time_str: str = "11:00",
    client_request_id: str | None = None,
) -> dict[str, Any]:
    conv_res = await client.post(
        "/api/v1/ai/conversations",
        json={"kind": "patient", "patient_id": patient_id},
    )
    assert conv_res.status_code in (200, 201), conv_res.text
    cid = conv_res.json()["data"]["id"]
    send_res = await client.post(
        f"/api/v1/ai/conversations/{cid}/send",
        json={
            "text": f"احجز موعد {date_str} {time_str}",
            "client_request_id": client_request_id or f"req-{uuid.uuid4().hex[:10]}",
        },
    )
    assert send_res.status_code == 200, send_res.text
    drafts = send_res.json()["data"]["action_drafts"]
    assert len(drafts) == 1, send_res.json()
    return drafts[0]


def _make_appointment_fixture_registry(
    *,
    call_log: list[dict[str, Any]] | None = None,
    on_write_hook=None,
    outcome_override: ActionWriteOutcome | None = None,
    raise_on_write: Exception | None = None,
) -> ActionWriterRegistry:
    """Create a test-only registry with a composable PostgreSQL Appointment writer."""
    reg = ActionWriterRegistry()

    async def _fixture_create_appointment_writer(ctx: ActionExecutionContext) -> ActionWriteOutcome:
        if call_log is not None:
            call_log.append(
                {
                    "execution_id": ctx.execution_id,
                    "action_id": ctx.action_id,
                    "draft_version": ctx.draft_version,
                    "tenant_id": ctx.tenant_id,
                    "user_id": ctx.user_id,
                    "patient_id": ctx.patient_id,
                }
            )
        if on_write_hook is not None:
            await on_write_hook(ctx)
        if raise_on_write is not None:
            raise raise_on_write

        date_str = str(ctx.params["date"])
        time_str = str(ctx.params["time"])
        dt = datetime.strptime(f"{date_str} {time_str}", "%Y-%m-%d %H:%M")
        appt = models.Appointment(
            tenant_id=ctx.tenant_id,
            patient_id=int(ctx.patient_id),
            doctor_id=ctx.user_id,
            date_time=dt,
            status="Scheduled",
            notes=f"T022-fixture:{ctx.action_id}",
        )
        ctx.db.add(appt)
        await ctx.db.flush()

        if outcome_override is not None:
            return outcome_override
        return ActionWriteOutcome(
            state="succeeded",
            target_entity_type="appointment",
            target_entity_id=str(appt.id),
            outcome_code="appointment_created",
        )

    reg.register_writer(
        tool_name="create_appointment",
        writer_version="fixture-t022-v1",
        handler=_fixture_create_appointment_writer,
        tx_mode="caller_session",
        supports_commit_false=True,
        no_internal_commit=True,
        no_external_io=True,
        reviewed=True,
    )
    return reg


@pytest.mark.asyncio
async def test_t022_contract_inventory_production_deferred_and_non_composable_rejection(
    pg_t022_env, monkeypatch
):
    """Verify supplier inventory, frozen prod registry (create_patient only in T023), and rejection of non-composable writers."""
    # 1. Production registry is frozen with T023/T024 reviewed tools; unimplemented tools remain execution_deferred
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
    with pytest.raises(WriterContractError):
        PRODUCTION_ACTION_WRITER_REGISTRY.register_writer(
            tool_name="create_appointment",
            writer_version="bad",
            handler=AsyncMock(),
        )

    # Supplier inventory covers real T001 write paths
    for expected_tool in (
        "create_patient",
        "create_appointment",
        "smart_book_appointment",
        "record_medical_note",
        "create_payment",
        "add_treatment_voice",
        "update_tooth_status",
        "learn_clinic_info",
        "forget_info",
        "send_whatsapp_message",
    ):
        assert expected_tool in SUPPLIER_COMPOSABILITY_INVENTORY

    # 2. Non-composable writer specs are rejected at registration time
    reg = ActionWriterRegistry()

    async def _valid_coro(ctx: ActionExecutionContext) -> ActionWriteOutcome:
        return ActionWriteOutcome(state="succeeded", target_entity_type="appointment", target_entity_id="1")

    def _sync_fn(ctx):
        return None

    with pytest.raises(WriterContractError):
        reg.register(
            ActionWriterSpec(
                tool_name="create_appointment",
                writer_version="1",
                handler=_valid_coro,
                tx_mode="autocommit",
            )
        )
    with pytest.raises(WriterContractError):
        reg.register_writer(
            tool_name="create_appointment",
            writer_version="1",
            handler=_valid_coro,
            supports_commit_false=False,
        )
    with pytest.raises(WriterContractError):
        reg.register_writer(
            tool_name="create_appointment",
            writer_version="1",
            handler=_valid_coro,
            no_internal_commit=False,
        )
    with pytest.raises(WriterContractError):
        reg.register_writer(
            tool_name="create_appointment",
            writer_version="1",
            handler=_valid_coro,
            no_external_io=False,
        )
    with pytest.raises(WriterContractError):
        reg.register_writer(
            tool_name="create_appointment",
            writer_version="1",
            handler=_valid_coro,
            reviewed=False,
        )
    with pytest.raises(WriterContractError):
        reg.register_writer(
            tool_name="create_appointment",
            writer_version="1",
            handler=_sync_fn,  # type: ignore[arg-type]
        )
    with pytest.raises(WriterContractError):
        reg.register_writer(
            tool_name="get_patient_file",  # read tool
            writer_version="1",
            handler=_valid_coro,
        )
    with pytest.raises(WriterContractError):
        reg.register_writer(
            tool_name="send_whatsapp_message",  # unavailable external integration
            writer_version="1",
            handler=_valid_coro,
        )
    with pytest.raises(WriterContractError):
        reg.register_writer(
            tool_name="echo_test",  # unapproved
            writer_version="1",
            handler=_valid_coro,
        )

    # 3. Runtime guard catches a sneaky registered writer that attempts internal commit() or rollback()
    engine = create_async_engine(pg_t022_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        doc1 = await _load_user(factory, 101, 1)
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
                    json.dumps(
                        {
                            "tool": "create_appointment",
                            "parameters": {
                                "patient_name": "Ahmed Visible Patient",
                                "date": "2026-12-10",
                                "time": "11:00",
                            },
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
        ) as prod_client:
            conv = await prod_client.post(
                "/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001}
            )
            assert conv.status_code == 201
            turn_res = await prod_client.post(
                f"/api/v1/ai/conversations/{conv.json()['data']['id']}/send",
                json={"text": "سجل دفعة 250", "client_request_id": "t022-deferred-pay"},
            )
            assert turn_res.status_code == 200
            draft = turn_res.json()["data"]["action_drafts"][0]
            aid = draft["action_id"]
            chal = draft["confirmation_challenge"]

            # Production HTTP confirm path remains execution_deferred (zero writes)
            prod_confirm = await prod_client.post(
                f"/api/v1/ai/actions/{aid}/confirm",
                json={"version": 1, "challenge": chal, "idempotency_key": "t022-prod-deferred"},
            )
            assert prod_confirm.status_code == 200
            pdata = prod_confirm.json()["data"]
            assert pdata["execution_status"] == "execution_deferred"
            assert pdata["saved"] is False
            assert pdata["executed"] is False

        # Now create a fresh draft and invoke ActionExecutor with a writer that tries db.commit() internally
        async with _http_client_for_user(factory, doc1) as prod_client:
            draft2 = await _issue_appointment_draft(prod_client)

        async def _sneaky_commit_hook(ctx: ActionExecutionContext) -> None:
            ctx.db.add(
                models.Appointment(
                    tenant_id=ctx.tenant_id,
                    patient_id=int(ctx.patient_id),
                    doctor_id=ctx.user_id,
                    date_time=datetime(2026, 12, 10, 12, 0),
                    status="Scheduled",
                    notes="sneaky",
                )
            )
            await ctx.db.commit()

        sneaky_reg = _make_appointment_fixture_registry(on_write_hook=_sneaky_commit_hook)
        async with factory() as s:
            executor = ActionExecutor(s, doc1, tenant_id=1, writer_registry=sneaky_reg)
            with pytest.raises(NonComposableWriterError):
                await executor.execute_confirmed_action(
                    draft2["action_id"],
                    ActionDraftConfirmRequest(
                        version=1,
                        challenge=draft2["confirmation_challenge"],
                        idempotency_key="t022-sneaky-commit",
                    ),
                )

        # Verify zero Appointments and zero AssistantExecution rows committed
        sync_engine = create_engine(pg_t022_env["admin_url"], future=True)
        with Session(sync_engine) as verify_s:
            verify_s.execute(text("SET LOCAL rls.tenant_id = '1'"))
            assert verify_s.scalar(select(func.count(models.Appointment.id))) == 0
            assert verify_s.scalar(select(func.count(AssistantExecution.id))) == 0
            d_row = verify_s.execute(
                select(AssistantActionDraft).where(AssistantActionDraft.action_id == draft2["action_id"])
            ).scalars().one()
            assert d_row.state == "ready"
        sync_engine.dispose()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t022_atomic_claim_flush_commit_receipt_and_fixture_http_route(
    pg_t022_env, monkeypatch
):
    """Verify claim flush precedes writer, same-tx commit, bounded receipt, and fixture HTTP route."""
    engine = create_async_engine(pg_t022_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        doc1 = await _load_user(factory, 101, 1)
        mock_create = AsyncMock(
            return_value=_completion(
                json.dumps(
                    {
                        "tool": "create_appointment",
                        "parameters": {
                            "patient_name": "Ahmed Visible Patient",
                            "date": "2026-12-11",
                            "time": "14:30",
                        },
                    }
                )
            )
        )
        agent = AIAgent()
        agent.client = make_async_test_double(mock_create)
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        observed_in_writer: dict[str, Any] = {}

        async def _check_claim_flushed(ctx: ActionExecutionContext) -> None:
            # Same session sees flushed 'executing' claim before writer inserts domain row
            row = (
                await ctx.db.execute(
                    select(AssistantExecution).where(AssistantExecution.id == ctx.execution_id)
                )
            ).scalars().one()
            observed_in_writer["same_tx_state"] = row.state
            # Independent PG connection must NOT see uncommitted claim or domain row
            async with factory() as other_s:
                await other_s.execute(
                    text("SELECT set_config('rls.tenant_id', '1', true), set_config('rls.user_id', '101', true)")
                )
                other_count = await other_s.scalar(select(func.count(AssistantExecution.id)))
                observed_in_writer["other_conn_count"] = other_count

        calls: list[dict[str, Any]] = []
        reg = _make_appointment_fixture_registry(call_log=calls, on_write_hook=_check_claim_flushed)

        async with _http_client_for_user(factory, doc1, writer_registry=reg) as client:
            draft = await _issue_appointment_draft(client)
            aid = draft["action_id"]
            chal = draft["confirmation_challenge"]

            res = await client.post(
                f"/api/v1/ai/actions/{aid}/confirm",
                json={"version": 1, "challenge": chal, "idempotency_key": "t022-http-exec-1"},
            )
            assert res.status_code == 200, res.text
            data = res.json()["data"]
            assert data["confirmed"] is True
            assert data["saved"] is True
            assert data["approved"] is True
            assert data["executed"] is True
            assert data["execution_status"] == "succeeded"
            assert data["state"] == "succeeded"
            assert data["replayed"] is False
            assert data["target_entity_type"] == "appointment"
            assert data["target_entity_id"] is not None
            assert data["execution_id"] is not None
            assert len(calls) == 1
            assert observed_in_writer == {"same_tx_state": "executing", "other_conn_count": 0}

            # GET preview reflects succeeded state with saved=True, executed=True, no challenge
            get_res = await client.get(f"/api/v1/ai/actions/{aid}")
            assert get_res.status_code == 200
            gdata = get_res.json()["data"]
            assert gdata["state"] == "succeeded"
            assert gdata["saved"] is True
            assert gdata["executed"] is True
            assert gdata["execution_status"] == "succeeded"
            assert gdata["confirmation_eligible"] is False
            assert gdata["confirmation_challenge"] is None

        # Verify bounded content-free receipt & exact DB state
        sync_engine = create_engine(pg_t022_env["admin_url"], future=True)
        with Session(sync_engine) as verify_s:
            verify_s.execute(text("SET LOCAL rls.tenant_id = '1'"))
            appts = verify_s.execute(select(models.Appointment)).scalars().all()
            assert len(appts) == 1
            exec_rows = verify_s.execute(select(AssistantExecution)).scalars().all()
            assert len(exec_rows) == 1
            er = exec_rows[0]
            assert er.state == "succeeded"
            assert er.target_entity_type == "appointment"
            assert er.target_entity_id == str(appts[0].id)
            assert er.outcome_code == "appointment_created"
            assert er.safe_error_code is None
            assert er.completed_at is not None
            assert er.idempotency_key_digest != "t022-http-exec-1"  # stored as SHA-256 digest
            assert len(er.idempotency_key_digest) == 64
        sync_engine.dispose()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t022_concurrency_idempotency_conflicts_fresh_worker_replay_and_states(
    pg_t022_env, monkeypatch
):
    """Concurrent same/different keys, changed body conflicts, fresh-worker replay, and executing/failed/uncertain."""
    engine = create_async_engine(pg_t022_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        doc1 = await _load_user(factory, 101, 1)
        mock_create = AsyncMock(
            side_effect=[
                _completion(
                    json.dumps(
                        {
                            "tool": "create_appointment",
                            "parameters": {
                                "patient_name": "Ahmed Visible Patient",
                                "date": "2026-12-12",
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
                                "patient_name": "Mona Visible Patient",
                                "date": "2026-12-13",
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
                                "date": "2026-12-18",
                                "time": "12:00",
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
                                "date": "2026-12-19",
                                "time": "13:00",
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
                                "date": "2026-12-20",
                                "time": "14:00",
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
            d1 = await _issue_appointment_draft(client, patient_id=1001, patient_name="Ahmed Visible Patient")
            d2 = await _issue_appointment_draft(client, patient_id=1002, patient_name="Mona Visible Patient")

        calls: list[dict[str, Any]] = []
        reg = _make_appointment_fixture_registry(call_log=calls)

        # 1. Two concurrent confirms on SAME action/version with DIFFERENT keys -> exactly 1 effect
        async def _confirm_in_own_session(aid: str, ver: int, chal: str, key: str):
            async with factory() as s:
                ex = ActionExecutor(s, doc1, tenant_id=1, writer_registry=reg)
                return await ex.execute_confirmed_action(
                    aid,
                    ActionDraftConfirmRequest(version=ver, challenge=chal, idempotency_key=key),
                )

        race_diff = await asyncio.gather(
            _confirm_in_own_session(d1["action_id"], 1, d1["confirmation_challenge"], "race-diff-k1"),
            _confirm_in_own_session(d1["action_id"], 1, d1["confirmation_challenge"], "race-diff-k2"),
            return_exceptions=True,
        )
        successes = [r for r in race_diff if not isinstance(r, Exception)]
        conflicts = [r for r in race_diff if isinstance(r, Exception)]
        assert len(successes) == 1
        assert len(conflicts) == 1
        assert getattr(conflicts[0], "status_code", None) == 409
        assert len(calls) == 1
        winning_key = successes[0].idempotency_key

        # 2. Same idempotency_key with different action or different version fails closed 409
        async with factory() as s:
            ex = ActionExecutor(s, doc1, tenant_id=1, writer_registry=reg)
            with pytest.raises(Exception) as exc_diff_action:
                await ex.execute_confirmed_action(
                    d2["action_id"],
                    ActionDraftConfirmRequest(
                        version=1,
                        challenge=d2["confirmation_challenge"],
                        idempotency_key=winning_key,
                    ),
                )
            assert getattr(exc_diff_action.value, "status_code", None) == 409

            with pytest.raises(Exception) as exc_diff_ver:
                await ex.execute_confirmed_action(
                    d1["action_id"],
                    ActionDraftConfirmRequest(
                        version=2,
                        challenge=d1["confirmation_challenge"],
                        idempotency_key=winning_key,
                    ),
                )
            assert getattr(exc_diff_ver.value, "status_code", None) == 409

        # 3. Fresh-worker replay (brand-new engine + empty state_manager + past 10m TTL)
        state_manager._sessions.clear()
        fresh_engine = create_async_engine(pg_t022_env["restricted_async_url"], future=True)
        fresh_factory = async_sessionmaker(fresh_engine, expire_on_commit=False)
        try:
            fresh_user = await _load_user(fresh_factory, 101, 1)
            async with fresh_factory() as fs:
                ex_fresh = ActionExecutor(fs, fresh_user, tenant_id=1, writer_registry=reg)
                replay = await ex_fresh.execute_confirmed_action(
                    d1["action_id"],
                    ActionDraftConfirmRequest(
                        version=1,
                        challenge=d1["confirmation_challenge"],
                        idempotency_key=winning_key,
                    ),
                    now=datetime.now(timezone.utc) + timedelta(minutes=CONFIRMATION_TTL_MINUTES + 30),
                )
                assert replay.replayed is True
                assert replay.saved is True
                assert replay.executed is True
                assert replay.execution_status == "succeeded"
                assert replay.execution_id == successes[0].execution_id
                assert replay.target_entity_id == successes[0].target_entity_id
                assert len(calls) == 1  # No second domain invocation
        finally:
            await fresh_engine.dispose()

        # 4. Concurrent confirms on d2 with SAME key -> both return succeeded (1 new, 1 replay), 1 effect
        calls_before_d2 = len(calls)
        race_same = await asyncio.gather(
            _confirm_in_own_session(d2["action_id"], 1, d2["confirmation_challenge"], "race-same-k"),
            _confirm_in_own_session(d2["action_id"], 1, d2["confirmation_challenge"], "race-same-k"),
        )
        assert len(calls) == calls_before_d2 + 1
        assert sorted(r.replayed for r in race_same) == [False, True]
        assert race_same[0].execution_id == race_same[1].execution_id
        assert race_same[0].target_entity_id == race_same[1].target_entity_id

        # 5. Structured writer failure rolls back savepoint (0 domain effects) and records 'failed' receipt
        async with _http_client_for_user(factory, doc1) as client:
            d_fail = await _issue_appointment_draft(
                client, patient_id=1001, patient_name="Ahmed Visible Patient"
            )
        fail_reg = _make_appointment_fixture_registry(
            outcome_override=ActionWriteOutcome(
                state="failed",
                safe_error_code="slot_conflict",
                outcome_code="slot_conflict",
            )
        )
        async with _http_client_for_user(factory, doc1, writer_registry=fail_reg) as client:
            fail_res = await client.post(
                f"/api/v1/ai/actions/{d_fail['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": d_fail["confirmation_challenge"],
                    "idempotency_key": "t022-fail-outcome",
                },
            )
            assert fail_res.status_code == 409
            fdata = fail_res.json()["data"]
            assert fdata["saved"] is False
            assert fdata["executed"] is False
            assert fdata["execution_status"] == "failed"
            assert fdata["safe_error_code"] == "slot_conflict"

        # Hand-calculated exact DB totals: exactly 2 appointments (d1, d2), 3 executions (d1, d2 succeeded; d_fail failed)
        sync_engine = create_engine(pg_t022_env["admin_url"], future=True)
        with Session(sync_engine) as verify_s:
            verify_s.execute(text("SET LOCAL rls.tenant_id = '1'"))
            assert verify_s.scalar(select(func.count(models.Appointment.id))) == 2
            assert verify_s.scalar(select(func.count(AssistantExecution.id))) == 3
            failed_exec = verify_s.execute(
                select(AssistantExecution).where(AssistantExecution.action_id == d_fail["action_id"])
            ).scalars().one()
            assert failed_exec.state == "failed"
            assert failed_exec.safe_error_code == "slot_conflict"
        sync_engine.dispose()

        # 6. Pre-existing 'executing' and 'uncertain' receipts are truthfully distinguished on replay & block different keys
        async with _http_client_for_user(factory, doc1) as client:
            d_exec_state = await _issue_appointment_draft(client)
            d_unc_state = await _issue_appointment_draft(client)

        sync_engine = create_engine(pg_t022_env["admin_url"], future=True)
        with Session(sync_engine) as seed_s:
            seed_s.execute(text("SET LOCAL rls.tenant_id = '1'"))
            seed_s.execute(text("SET LOCAL rls.user_id = '101'"))
            import hashlib as _hl

            for d_obj, st_name, key_str, err_code in (
                (d_exec_state, "executing", "pre-executing-k", None),
                (d_unc_state, "uncertain", "pre-uncertain-k", "prior_uncertain"),
            ):
                draft_db = seed_s.execute(
                    select(AssistantActionDraft).where(
                        AssistantActionDraft.action_id == d_obj["action_id"]
                    )
                ).scalars().one()
                draft_db.state = st_name
                seed_s.add(
                    AssistantExecution(
                        id=str(uuid.uuid4()),
                        tenant_id=1,
                        owner_user_id=101,
                        conversation_id=draft_db.conversation_id,
                        draft_id=draft_db.id,
                        action_id=draft_db.action_id,
                        draft_version=1,
                        tool_name=draft_db.tool_name,
                        tool_version="1",
                        idempotency_key_digest=_hl.sha256(key_str.encode("utf-8")).hexdigest(),
                        payload_digest=draft_db.payload_digest,
                        state=st_name,
                        patient_id=draft_db.patient_id,
                        safe_error_code=err_code,
                    )
                )
            seed_s.commit()
        sync_engine.dispose()

        async with _http_client_for_user(factory, doc1, writer_registry=reg) as client:
            re_exec = await client.post(
                f"/api/v1/ai/actions/{d_exec_state['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": d_exec_state["confirmation_challenge"],
                    "idempotency_key": "pre-executing-k",
                },
            )
            assert re_exec.status_code == 409
            assert re_exec.json()["data"]["execution_status"] == "executing"
            assert re_exec.json()["data"]["saved"] is False
            assert re_exec.json()["data"]["executed"] is False

            re_unc = await client.post(
                f"/api/v1/ai/actions/{d_unc_state['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": d_unc_state["confirmation_challenge"],
                    "idempotency_key": "pre-uncertain-k",
                },
            )
            assert re_unc.status_code == 503
            assert re_unc.json()["data"]["execution_status"] == "uncertain"
            assert re_unc.json()["data"]["saved"] is False
            assert re_unc.json()["data"]["executed"] is False

            diff_exec = await client.post(
                f"/api/v1/ai/actions/{d_exec_state['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": d_exec_state["confirmation_challenge"],
                    "idempotency_key": "different-key-on-executing",
                },
            )
            assert diff_exec.status_code == 409
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t022_fault_injection_before_receipt_before_commit_and_commit_ack_uncertainty(
    pg_t022_env, monkeypatch
):
    """Fault injection: post-flush pre-receipt failure, pre-commit rollback, and commit-ack uncertainty."""
    engine = create_async_engine(pg_t022_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        doc1 = await _load_user(factory, 101, 1)
        mock_create = AsyncMock(
            side_effect=[
                _completion(
                    json.dumps(
                        {
                            "tool": "create_appointment",
                            "parameters": {
                                "patient_name": "Ahmed Visible Patient",
                                "date": "2026-12-14",
                                "time": "09:00",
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
                                "date": "2026-12-14",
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
                                "date": "2026-12-14",
                                "time": "11:00",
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
            d_bad_receipt = await _issue_appointment_draft(client)
            d_commit_drop = await _issue_appointment_draft(client)
            d_commit_lost_ack = await _issue_appointment_draft(client)

        # 1. Failure after claim flush and writer write, before receipt commit (unbounded receipt or writer error)
        calls_1: list[dict[str, Any]] = []
        reg_bad_receipt = _make_appointment_fixture_registry(
            call_log=calls_1,
            raise_on_write=RuntimeError("simulated failure after claim flush"),
        )
        async with factory() as s:
            ex = ActionExecutor(s, doc1, tenant_id=1, writer_registry=reg_bad_receipt)
            with pytest.raises(Exception):
                await ex.execute_confirmed_action(
                    d_bad_receipt["action_id"],
                    ActionDraftConfirmRequest(
                        version=1,
                        challenge=d_bad_receipt["confirmation_challenge"],
                        idempotency_key="fault-post-flush",
                    ),
                )

        # Also verify invalid/unbounded receipt outcome (e.g. clinical text in target_entity_id) fails validation & rolls back
        async def _unbounded_outcome_writer(ctx: ActionExecutionContext) -> ActionWriteOutcome:
            ctx.db.add(
                models.Appointment(
                    tenant_id=ctx.tenant_id,
                    patient_id=int(ctx.patient_id),
                    doctor_id=ctx.user_id,
                    date_time=datetime(2026, 12, 14, 9, 30),
                    status="Scheduled",
                    notes="should-rollback",
                )
            )
            await ctx.db.flush()
            return ActionWriteOutcome.model_construct(
                state="succeeded",
                target_entity_type="appointment",
                target_entity_id="clinical text with spaces should fail receipt",
                outcome_code="bad outcome code with spaces",
                safe_error_code=None,
            )

        reg_unbounded = ActionWriterRegistry()
        reg_unbounded.register_writer(
            tool_name="create_appointment",
            writer_version="bad-receipt-test",
            handler=_unbounded_outcome_writer,
        )
        async with factory() as s:
            ex = ActionExecutor(s, doc1, tenant_id=1, writer_registry=reg_unbounded)
            with pytest.raises(Exception):
                await ex.execute_confirmed_action(
                    d_bad_receipt["action_id"],
                    ActionDraftConfirmRequest(
                        version=1,
                        challenge=d_bad_receipt["confirmation_challenge"],
                        idempotency_key="fault-unbounded-receipt",
                    ),
                )

        # And verify receipt flush failure (after valid writer write, before commit) rolls back cleanly
        reg_receipt_flush_fail = _make_appointment_fixture_registry()
        async with factory() as s:
            ex = ActionExecutor(s, doc1, tenant_id=1, writer_registry=reg_receipt_flush_fail)
            orig_flush = s.flush
            flush_count = {"n": 0}

            async def _fail_receipt_flush(*args, **kwargs):
                flush_count["n"] += 1
                if flush_count["n"] >= 3:
                    raise OperationalError("FLUSH", {}, Exception("simulated receipt flush failure"))
                return await orig_flush(*args, **kwargs)

            s.flush = _fail_receipt_flush  # type: ignore[method-assign]
            with pytest.raises(OperationalError):
                await ex.execute_confirmed_action(
                    d_bad_receipt["action_id"],
                    ActionDraftConfirmRequest(
                        version=1,
                        challenge=d_bad_receipt["confirmation_challenge"],
                        idempotency_key="fault-receipt-flush",
                    ),
                )

        # Verify 0 appointments, 0 executions, draft still ready
        sync_engine = create_engine(pg_t022_env["admin_url"], future=True)
        with Session(sync_engine) as verify_s:
            verify_s.execute(text("SET LOCAL rls.tenant_id = '1'"))
            assert verify_s.scalar(select(func.count(models.Appointment.id))) == 0
            assert verify_s.scalar(select(func.count(AssistantExecution.id))) == 0
            assert (
                verify_s.execute(
                    select(AssistantActionDraft.state).where(
                        AssistantActionDraft.action_id == d_bad_receipt["action_id"]
                    )
                ).scalar_one()
                == "ready"
            )
        sync_engine.dispose()

        # 2. Commit acknowledgement uncertainty where DB actually did NOT commit -> explicit uncertain, NO auto-retry
        calls_2: list[dict[str, Any]] = []
        reg_normal = _make_appointment_fixture_registry(call_log=calls_2)
        async with factory() as s:
            async def _failing_commit():
                raise OperationalError("COMMIT", {}, Exception("connection lost during commit"))

            s.commit = _failing_commit  # type: ignore[method-assign]
            ex = ActionExecutor(
                s,
                doc1,
                tenant_id=1,
                writer_registry=reg_normal,
                fresh_session_factory=factory,
            )
            uncertain_res = await ex.execute_confirmed_action(
                d_commit_drop["action_id"],
                ActionDraftConfirmRequest(
                    version=1,
                    challenge=d_commit_drop["confirmation_challenge"],
                    idempotency_key="fault-commit-drop",
                ),
            )
            assert uncertain_res.saved is False
            assert uncertain_res.executed is False
            assert uncertain_res.execution_status == "uncertain"
            assert uncertain_res.safe_error_code == "commit_acknowledgement_uncertain"
            assert len(calls_2) == 1  # Never auto-retried!

        # 3. Commit acknowledgement uncertainty where PG ACTUALLY committed before connection drop -> fresh lookup verifies saved=True!
        calls_3: list[dict[str, Any]] = []
        reg_lost_ack = _make_appointment_fixture_registry(call_log=calls_3)
        async with factory() as s:
            real_commit = s.commit

            async def _commit_then_drop():
                await real_commit()
                raise OperationalError("COMMIT", {}, Exception("socket closed reading commit ok"))

            s.commit = _commit_then_drop  # type: ignore[method-assign]
            ex = ActionExecutor(
                s,
                doc1,
                tenant_id=1,
                writer_registry=reg_lost_ack,
                fresh_session_factory=factory,
            )
            verified_res = await ex.execute_confirmed_action(
                d_commit_lost_ack["action_id"],
                ActionDraftConfirmRequest(
                    version=1,
                    challenge=d_commit_lost_ack["confirmation_challenge"],
                    idempotency_key="fault-commit-lost-ack",
                ),
            )
            assert verified_res.saved is True
            assert verified_res.executed is True
            assert verified_res.execution_status == "succeeded"
            assert verified_res.target_entity_type == "appointment"
            assert len(calls_3) == 1  # Never re-executed!

        sync_engine = create_engine(pg_t022_env["admin_url"], future=True)
        with Session(sync_engine) as verify_s:
            verify_s.execute(text("SET LOCAL rls.tenant_id = '1'"))
            assert verify_s.scalar(select(func.count(models.Appointment.id))) == 1
            assert verify_s.scalar(select(func.count(AssistantExecution.id))) == 1
        sync_engine.dispose()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t022_rls_revocation_cancel_delete_bare_yes_and_manual_api_preservation(
    pg_t022_env, monkeypatch
):
    """Cross-actor/tenant RLS, revocation before/after, cancel/delete, bare yes, receipt survival, manual APIs."""
    engine = create_async_engine(pg_t022_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        doc1 = await _load_user(factory, 101, 1)
        admin2 = await _load_user(factory, 102, 1)
        admin_c2 = await _load_user(factory, 201, 2)

        mock_create = AsyncMock(
            side_effect=[
                _completion(
                    json.dumps(
                        {
                            "tool": "create_appointment",
                            "parameters": {
                                "patient_name": "Ahmed Visible Patient",
                                "date": "2026-12-15",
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
                                "date": "2026-12-16",
                                "time": "10:00",
                            },
                        }
                    )
                ),
            ]
        )
        agent = AIAgent()
        agent.client = make_async_test_double(mock_create)
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        calls: list[dict[str, Any]] = []
        reg = _make_appointment_fixture_registry(call_log=calls)

        async with _http_client_for_user(factory, doc1, writer_registry=reg) as c1_doc:
            d1 = await _issue_appointment_draft(c1_doc)
            d2 = await _issue_appointment_draft(c1_doc)
            cid1 = d1["conversation_id"]
            aid1 = d1["action_id"]
            chal1 = d1["confirmation_challenge"]

            # Bare "yes" cannot dispatch writer even when registry has a writer
            yes_res = await c1_doc.post(
                f"/api/v1/ai/conversations/{cid1}/send",
                json={"text": "نعم", "client_request_id": "bare-yes-t022"},
            )
            assert yes_res.status_code == 200
            assert len(calls) == 0

            # Cancel d2 -> confirm d2 fails 409 with 0 executions
            cancel_res = await c1_doc.post(f"/api/v1/ai/actions/{d2['action_id']}/cancel", json={"version": 1})
            assert cancel_res.status_code == 200
            conf_cancelled = await c1_doc.post(
                f"/api/v1/ai/actions/{d2['action_id']}/confirm",
                json={"version": 1, "challenge": d2["confirmation_challenge"], "idempotency_key": "k-cancelled"},
            )
            assert conf_cancelled.status_code == 409
            assert len(calls) == 0

            # PATCH d1 v1 -> v2 invalidates stale v1 challenge; then confirm v2 -> wait, keep d1 v2 for execution below
            patch_res = await c1_doc.patch(
                f"/api/v1/ai/actions/{aid1}",
                json={"version": 1, "parameters": {"time": "10:30"}},
            )
            assert patch_res.status_code == 200
            v2_data = patch_res.json()["data"]
            assert v2_data["version"] == 2
            stale_confirm = await c1_doc.post(
                f"/api/v1/ai/actions/{aid1}/confirm",
                json={"version": 1, "challenge": chal1, "idempotency_key": "k-stale-v1"},
            )
            assert stale_confirm.status_code == 409
            assert len(calls) == 0
            chal1_v2 = v2_data["confirmation_challenge"]

        # Cross-owner in same clinic & cross-tenant cannot confirm d1 (404)
        async with _http_client_for_user(factory, admin2, writer_registry=reg) as c1_other:
            r_other = await c1_other.post(
                f"/api/v1/ai/actions/{aid1}/confirm",
                json={"version": 2, "challenge": chal1_v2, "idempotency_key": "k-cross-owner"},
            )
            assert r_other.status_code == 404
        async with _http_client_for_user(factory, admin_c2, writer_registry=reg) as c2_client:
            r_c2 = await c2_client.post(
                f"/api/v1/ai/actions/{aid1}/confirm",
                json={"version": 2, "challenge": chal1_v2, "idempotency_key": "k-cross-tenant"},
            )
            assert r_c2.status_code == 404
        assert len(calls) == 0

        # Execute d1 v2 legitimately as doc1
        async with _http_client_for_user(factory, doc1, writer_registry=reg) as c1_doc:
            ok_res = await c1_doc.post(
                f"/api/v1/ai/actions/{aid1}/confirm",
                json={"version": 2, "challenge": chal1_v2, "idempotency_key": "k-doc1-ok"},
            )
            assert ok_res.status_code == 200
            assert ok_res.json()["data"]["saved"] is True
            assert len(calls) == 1

            # Delete conversation AFTER execution succeeded -> action endpoint returns 404, receipt survives!
            del_res = await c1_doc.delete(f"/api/v1/ai/conversations/{cid1}")
            assert del_res.status_code == 200
            assert (await c1_doc.get(f"/api/v1/ai/actions/{aid1}")).status_code == 404

        # Owner can read durable receipt via ActionExecutor.get_execution_receipt; cross-owner/tenant gets 404
        async with factory() as s:
            ex_doc1 = ActionExecutor(s, doc1, tenant_id=1, writer_registry=reg)
            receipt = await ex_doc1.get_execution_receipt(action_id=aid1, draft_version=2)
            assert receipt.state == "succeeded"
            assert receipt.target_entity_type == "appointment"

        async with factory() as s:
            ex_other = ActionExecutor(s, admin2, tenant_id=1, writer_registry=reg)
            with pytest.raises(Exception) as exc_other:
                await ex_other.get_execution_receipt(action_id=aid1, draft_version=2)
            assert getattr(exc_other.value, "status_code", None) == 404

        # Revoke patient visibility -> get_execution_receipt fails closed 403!
        sync_engine = create_engine(pg_t022_env["admin_url"], future=True)
        with Session(sync_engine) as admin_s:
            admin_s.execute(text("SET LOCAL rls.tenant_id = '1'"))
            admin_s.execute(text("UPDATE patients SET assigned_doctor_id = 102 WHERE id = 1001"))
            admin_s.commit()
        sync_engine.dispose()

        async with factory() as s:
            ex_revoked = ActionExecutor(s, doc1, tenant_id=1, writer_registry=reg)
            with pytest.raises(Exception) as exc_vis:
                await ex_revoked.get_execution_receipt(action_id=aid1, draft_version=2)
            assert getattr(exc_vis.value, "status_code", None) == 403

        # Issuing a new draft on visible patient 1002 and revoking role BEFORE confirm fails 403 with 0 executions
        mock_create_v3 = AsyncMock(
            return_value=_completion(
                json.dumps(
                    {
                        "tool": "create_appointment",
                        "parameters": {
                            "patient_name": "Mona Visible Patient",
                            "date": "2026-12-17",
                            "time": "12:00",
                        },
                    }
                )
            )
        )
        agent_v3 = AIAgent()
        agent_v3.client = make_async_test_double(mock_create_v3)
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent_v3)
        async with _http_client_for_user(factory, doc1, writer_registry=reg) as c1_doc:
            d3 = await _issue_appointment_draft(
                c1_doc, patient_id=1002, patient_name="Mona Visible Patient"
            )
            # Reusing deleted conversation's idempotency_key on d3 fails closed 409!
            reuse_deleted_key = await c1_doc.post(
                f"/api/v1/ai/actions/{d3['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": d3["confirmation_challenge"],
                    "idempotency_key": "k-doc1-ok",
                },
            )
            assert reuse_deleted_key.status_code == 409

        # Downgrade user role to 'accountant' (lacks APPOINTMENT_CREATE) -> confirm fails 403, 0 new calls
        doc1_downgraded = SimpleNamespace(
            id=doc1.id,
            tenant_id=doc1.tenant_id,
            role="accountant",
            patient_visibility_mode=doc1.patient_visibility_mode,
            is_active=True,
        )
        async with _http_client_for_user(factory, doc1_downgraded, writer_registry=reg) as c1_rev:  # type: ignore[arg-type]
            rev_res = await c1_rev.post(
                f"/api/v1/ai/actions/{d3['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": d3["confirmation_challenge"],
                    "idempotency_key": "k-role-revoked",
                },
            )
            assert rev_res.status_code == 403
        assert len(calls) == 1

        # Manual entry contracts remain unchanged (ClinicalService & BillingService commit=True)
        from sqlalchemy import event as _sa_event

        async with factory() as s:
            @_sa_event.listens_for(s.sync_session, "after_begin")
            def _bind_manual_rls(session, transaction, connection):
                connection.execute(text("SET LOCAL rls.tenant_id = '1'"))
                connection.execute(text("SET LOCAL rls.user_id = '102'"))

            p1001 = (
                await s.execute(select(models.Patient).where(models.Patient.id == 1001))
            ).scalars().one()
            csvc = ClinicalService(s, 1, 102)
            tr = await csvc.add_treatment(
                p1001,
                "Composite Filling",
                cost=300.0,
                commit=True,
            )
            assert tr.id is not None
            bsvc = BillingService(s, 1)
            pay = await bsvc.create_payment(
                schemas.PaymentCreate(patient_id=1001, amount=Decimal("250.00")),
                doctor_id=101,
            )
            assert pay.id is not None
            assert Decimal(str(pay.amount)) == Decimal("250.00")
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t022_root_ownership_connection_boundary_and_closed_allowlists(
    pg_t022_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify root transaction ownership, connection/SQL guards, cleanup, and closed receipt allowlists."""
    engine = create_async_engine(pg_t022_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    def _durable_snapshot(
        *, action_id: str | None = None
    ) -> tuple[int, int, str | None]:
        admin_eng = create_engine(pg_t022_env["admin_url"], future=True)
        try:
            with Session(admin_eng) as admin_s:
                appts = admin_s.execute(select(func.count(models.Appointment.id))).scalar_one()
                execs = admin_s.execute(select(func.count(AssistantExecution.id))).scalar_one()
                d_state = None
                if action_id is not None:
                    d_state = admin_s.execute(
                        select(AssistantActionDraft.state).where(
                            AssistantActionDraft.action_id == action_id
                        )
                    ).scalar_one()
                return int(appts), int(execs), d_state
        finally:
            admin_eng.dispose()

    try:
        doc1 = await _load_user(factory, 101, 1)

        agent = AIAgent()
        provider = AsyncMock(
            return_value=_completion(
                json.dumps(
                    {
                        "tool": "create_appointment",
                        "parameters": {
                            "patient_name": "Ahmed Visible Patient",
                            "date": "2026-12-22",
                            "time": "10:00",
                        },
                    }
                )
            )
        )
        agent.client = make_async_test_double(provider)
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        calls: list[str] = []
        reg_ok = _make_appointment_fixture_registry(call_log=calls)

        async with _http_client_for_user(factory, doc1, writer_registry=reg_ok) as c1:
            d_sp = await _issue_appointment_draft(c1)
            d_conn_guard = await _issue_appointment_draft(c1)
            d_allowlist = await _issue_appointment_draft(c1)

        # 1. Reject externally joined savepoint session AND pre-opened nested savepoint before claim/writer
        async with engine.connect() as conn:
            outer = await conn.begin()
            try:
                async with AsyncSession(
                    bind=conn,
                    expire_on_commit=False,
                    join_transaction_mode="create_savepoint",
                ) as ext_sess:
                    with pytest.raises(HTTPException) as exc_ext:
                        await ActionExecutor(
                            ext_sess, doc1, tenant_id=1, writer_registry=reg_ok
                        ).execute_confirmed_action(
                            d_sp["action_id"],
                            ActionDraftConfirmRequest(
                                version=1,
                                challenge=d_sp["confirmation_challenge"],
                                idempotency_key="k-ext-savepoint",
                            ),
                        )
                    assert exc_ext.value.status_code == 500
            finally:
                if outer.is_active:
                    await outer.rollback()

        async with factory() as nested_sess:
            async with nested_sess.begin_nested():
                with pytest.raises(HTTPException) as exc_nested:
                    await ActionExecutor(
                        nested_sess, doc1, tenant_id=1, writer_registry=reg_ok
                    ).execute_confirmed_action(
                        d_sp["action_id"],
                        ActionDraftConfirmRequest(
                            version=1,
                            challenge=d_sp["confirmation_challenge"],
                            idempotency_key="k-pre-nested",
                        ),
                    )
                assert exc_nested.value.status_code == 500

        assert len(calls) == 0
        assert _durable_snapshot(action_id=d_sp["action_id"]) == (0, 0, "ready")

        # 2. Connection-level commit/rollback & raw SQL COMMIT/ROLLBACK traps leave zero durable claims/effects
        async def _conn_commit_writer(ctx: ActionExecutionContext) -> ActionWriteOutcome:
            ctx.db.add(
                models.Appointment(
                    tenant_id=ctx.tenant_id,
                    patient_id=int(ctx.patient_id),
                    doctor_id=ctx.user_id,
                    date_time=datetime(2026, 12, 22, 10, 0),
                    status="Scheduled",
                )
            )
            await ctx.db.flush()
            conn = await ctx.db.connection()
            await conn.commit()
            return ActionWriteOutcome(
                state="succeeded",
                target_entity_type="appointment",
                target_entity_id="1",
                outcome_code="appointment_created",
            )

        async def _raw_sql_commit_writer(ctx: ActionExecutionContext) -> ActionWriteOutcome:
            ctx.db.add(
                models.Appointment(
                    tenant_id=ctx.tenant_id,
                    patient_id=int(ctx.patient_id),
                    doctor_id=ctx.user_id,
                    date_time=datetime(2026, 12, 22, 10, 30),
                    status="Scheduled",
                )
            )
            await ctx.db.flush()
            await ctx.db.execute(text("COMMIT"))
            return ActionWriteOutcome(
                state="succeeded",
                target_entity_type="appointment",
                target_entity_id="1",
                outcome_code="appointment_created",
            )

        async def _tx_handle_commit_writer(ctx: ActionExecutionContext) -> ActionWriteOutcome:
            appt = models.Appointment(
                tenant_id=ctx.tenant_id,
                patient_id=int(ctx.patient_id),
                doctor_id=ctx.user_id,
                date_time=datetime(2026, 12, 22, 10, 45),
                status="Scheduled",
            )
            ctx.db.add(appt)
            await ctx.db.flush()
            conn = await ctx.db.connection()
            tx = conn.get_transaction()
            assert tx is not None
            await tx.commit()
            return ActionWriteOutcome(
                state="succeeded",
                target_entity_type="appointment",
                target_entity_id=str(appt.id),
                outcome_code="appointment_created",
            )

        async def _tx_handle_commit_caught_writer(ctx: ActionExecutionContext) -> ActionWriteOutcome:
            appt = models.Appointment(
                tenant_id=ctx.tenant_id,
                patient_id=int(ctx.patient_id),
                doctor_id=ctx.user_id,
                date_time=datetime(2026, 12, 22, 10, 50),
                status="Scheduled",
            )
            ctx.db.add(appt)
            await ctx.db.flush()
            conn = await ctx.db.connection()
            tx = conn.get_transaction()
            assert tx is not None
            try:
                await tx.commit()
            except Exception:
                pass
            return ActionWriteOutcome(
                state="succeeded",
                target_entity_type="appointment",
                target_entity_id=str(appt.id),
                outcome_code="appointment_created",
            )

        async def _tx_handle_rollback_caught_writer(ctx: ActionExecutionContext) -> ActionWriteOutcome:
            appt = models.Appointment(
                tenant_id=ctx.tenant_id,
                patient_id=int(ctx.patient_id),
                doctor_id=ctx.user_id,
                date_time=datetime(2026, 12, 22, 10, 55),
                status="Scheduled",
            )
            ctx.db.add(appt)
            await ctx.db.flush()
            conn = await ctx.db.connection()
            tx = conn.get_transaction()
            assert tx is not None
            try:
                await tx.rollback()
            except Exception:
                pass
            return ActionWriteOutcome(
                state="succeeded",
                target_entity_type="appointment",
                target_entity_id=str(appt.id),
                outcome_code="appointment_created",
            )

        for key_suffix, handler in (
            ("conn-commit", _conn_commit_writer),
            ("raw-sql-commit", _raw_sql_commit_writer),
            ("tx-handle-commit", _tx_handle_commit_writer),
            ("tx-handle-commit-caught", _tx_handle_commit_caught_writer),
            ("tx-handle-rollback-caught", _tx_handle_rollback_caught_writer),
        ):
            trap_reg = ActionWriterRegistry()
            trap_reg.register_writer(
                tool_name="create_appointment",
                writer_version=f"trap-{key_suffix}",
                handler=handler,
            )
            async with factory() as sess:
                with pytest.raises(NonComposableWriterError):
                    await ActionExecutor(
                        sess, doc1, tenant_id=1, writer_registry=trap_reg
                    ).execute_confirmed_action(
                        d_conn_guard["action_id"],
                        ActionDraftConfirmRequest(
                            version=1,
                            challenge=d_conn_guard["confirmation_challenge"],
                            idempotency_key=f"k-{key_suffix}",
                        ),
                    )
            assert _durable_snapshot(action_id=d_conn_guard["action_id"]) == (0, 0, "ready")

        # 3. Verify transaction-local guard cleanup AND inner writer savepoint preservation
        async def _inner_savepoint_writer(ctx: ActionExecutionContext) -> ActionWriteOutcome:
            async with ctx.db.begin_nested():
                inner_appt = models.Appointment(
                    tenant_id=ctx.tenant_id,
                    patient_id=int(ctx.patient_id),
                    doctor_id=ctx.user_id,
                    date_time=datetime(2026, 12, 22, 11, 0),
                    status="Scheduled",
                )
                ctx.db.add(inner_appt)
                await ctx.db.flush()
            return ActionWriteOutcome(
                state="succeeded",
                target_entity_type="appointment",
                target_entity_id=str(inner_appt.id),
                outcome_code="appointment_created",
            )

        sp_ok_reg = ActionWriterRegistry()
        sp_ok_reg.register_writer(
            tool_name="create_appointment",
            writer_version="inner-sp-ok",
            handler=_inner_savepoint_writer,
        )
        async with factory() as sess:
            ok_res = await ActionExecutor(
                sess, doc1, tenant_id=1, writer_registry=sp_ok_reg
            ).execute_confirmed_action(
                d_conn_guard["action_id"],
                ActionDraftConfirmRequest(
                    version=1,
                    challenge=d_conn_guard["confirmation_challenge"],
                    idempotency_key="k-after-cleanup-ok",
                ),
            )
            assert ok_res.saved is True
            assert ok_res.executed is True
            assert ok_res.outcome_code == "appointment_created"
        assert _durable_snapshot(action_id=d_conn_guard["action_id"]) == (1, 1, "succeeded")

        # 4. Closed allowlist rejection for receipt metadata, mismatched entity type, and unverified entity ID
        forbidden_marker = "private_supplier_free_text"
        bad_outcomes = [
            ActionWriteOutcome.model_construct(
                state="failed",
                safe_error_code=forbidden_marker,
                outcome_code=forbidden_marker,
            ),
            ActionWriteOutcome.model_construct(
                state="succeeded",
                target_entity_type="patient",  # disallowed for create_appointment
                target_entity_id=str(d_allowlist["patient_id"]),
                outcome_code="appointment_created",
            ),
            ActionWriteOutcome.model_construct(
                state="succeeded",
                target_entity_type="appointment",
                target_entity_id="99999999",  # nonexistent appointment row
                outcome_code="appointment_created",
            ),
        ]
        for idx, bad_outcome in enumerate(bad_outcomes):
            bad_reg = _make_appointment_fixture_registry(outcome_override=bad_outcome)
            async with factory() as sess:
                with pytest.raises(HTTPException) as exc_bad:
                    await ActionExecutor(
                        sess, doc1, tenant_id=1, writer_registry=bad_reg
                    ).execute_confirmed_action(
                        d_allowlist["action_id"],
                        ActionDraftConfirmRequest(
                            version=1,
                            challenge=d_allowlist["confirmation_challenge"],
                            idempotency_key=f"k-bad-allowlist-{idx}",
                        ),
                    )
                assert exc_bad.value.status_code in (422, 500)
                assert forbidden_marker not in str(exc_bad.value.detail)
            assert _durable_snapshot(action_id=d_allowlist["action_id"]) == (1, 1, "ready")
    finally:
        await engine.dispose()
