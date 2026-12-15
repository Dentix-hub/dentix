"""Live PostgreSQL 14 end-to-end tests for T024: Reviewed Appointment Booking & Slot Conflict (Slice A05).

Covers:
1. Both `smart_book_appointment` and `create_appointment` routed through one canonical typed
   draft + confirmation + atomic `crud.create_appointment(..., commit=False)` writer path.
2. Read-only `find_available_slots` suggestions never book automatically; `AppointmentHandler`
   legacy write methods refuse direct commits; text confirmation phrases never execute writes.
3. Canonical `Tenant.timezone` wall-clock normalization, aware vs naive timestamps, local
   day boundaries, DST spring gap (`nonexistent_local_time`) and autumn fold
   (`ambiguous_dst_time`), vague time rejection (`ambiguous_time`), and invalid duration /
   fabricated financial parameter refusal.
4. Canonical overlap, non-overlap adjacent slots, cancelled / no_show slots, doctor scoping,
   concurrent manual-vs-assistant & two-draft races under PG advisory lock, idempotent replay,
   commit-ack uncertainty recovery, fault-injection rollback, post-commit-only cache hooks,
   and 0 extra quota on review/PATCH/confirm/replay.
5. Authoritative `patient_id` from `source_refs` and accepted `create_patient` receipt,
   identical-name ambiguity blocking, and live visibility / role / doctor / tenant revocation
   between issuance and confirmation.
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timezone
from typing import AsyncIterator
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import psycopg2
import pytest
from cryptography.fernet import Fernet
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, event, func, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session, sessionmaker

from backend import models
from backend.ai.agent.core import AIAgent
from backend.ai.agent.state_manager import state_manager
from backend.ai.handlers.appointment import AppointmentHandler
from backend.core.tenancy import get_current_tenant_id
from backend.database import get_async_db
from backend.main import app
from backend.models.ai_accounting import AIQuotaWindow
from backend.models.domain_event import DomainEvent
from backend.routers.auth.dependencies import get_current_user
from backend.scripts import preflight_migrations
from backend.services.assistant_action_executor import (
    PRODUCTION_ACTION_WRITER_REGISTRY,
    SUPPLIER_COMPOSABILITY_INVENTORY,
    ActionExecutor,
)
from backend.services.assistant_conversations_service import _bind_postgres_rls_context
from backend.schemas.assistant_actions import ActionDraftConfirmRequest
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
    db_name = f"dentix_t024_{uuid.uuid4().hex[:10]}"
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
    role_name = "dentix_t024_restricted"
    role_pw = "dentix_t024_pw"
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


@pytest.fixture(autouse=True)
def _freeze_appointment_past_guard_clock(monkeypatch):
    """Anchor past-appointment checks to 2026-01-01 so fixed 2026 DST/booking dates stay in the future."""
    monkeypatch.setattr(
        "backend.crud.appointment.clinic_local_now_naive",
        lambda _tz=None: datetime(2026, 1, 1, 8, 0, 0),
    )


@pytest.fixture(scope="module")
def pg_t024_env():
    base_url = _resolve_pg_base_url()
    if base_url is None:
        pytest.skip("PostgreSQL URL not configured for live T024 tests.")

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
                        name="T024 Clinic One",
                        timezone="Africa/Cairo",
                        is_active=True,
                        plan_id=1,
                        plan="professional",
                        subscription_status="active",
                    ),
                    models.Tenant(
                        id=2,
                        name="T024 Clinic Two",
                        timezone="Europe/London",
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
                        username="doc1_t024",
                        email="doc1@t024.test",
                        hashed_password="x",
                        full_name="Dr. First",
                        role="doctor",
                        patient_visibility_mode="all_assigned",
                        is_active=True,
                        is_deleted=False,
                    ),
                    models.User(
                        id=102,
                        tenant_id=1,
                        username="doc2_t024",
                        email="doc2@t024.test",
                        hashed_password="x",
                        full_name="Dr. Second",
                        role="doctor",
                        patient_visibility_mode="all_assigned",
                        is_active=True,
                        is_deleted=False,
                    ),
                    models.User(
                        id=103,
                        tenant_id=1,
                        username="rec3_t024",
                        email="rec3@t024.test",
                        hashed_password="x",
                        full_name="Receptionist One",
                        role="receptionist",
                        is_active=True,
                        is_deleted=False,
                    ),
                    models.User(
                        id=104,
                        tenant_id=1,
                        username="asst4_t024",
                        email="asst4@t024.test",
                        hashed_password="x",
                        full_name="Assistant Four",
                        role="assistant",
                        is_active=True,
                        is_deleted=False,
                    ),
                    models.User(
                        id=105,
                        tenant_id=1,
                        username="doc_inactive_t024",
                        email="inactive@t024.test",
                        hashed_password="x",
                        full_name="Dr. Inactive",
                        role="doctor",
                        is_active=False,
                        is_deleted=False,
                    ),
                ]
            )
            session.flush()
            session.add_all(
                [
                    models.PriceList(
                        id=501,
                        tenant_id=1,
                        name="Clinic One Cash",
                        type="cash",
                        is_default=True,
                        is_active=True,
                    ),
                    models.PriceList(
                        id=502,
                        tenant_id=1,
                        name="Clinic One Inactive",
                        type="cash",
                        is_default=False,
                        is_active=False,
                    ),
                ]
            )
            session.flush()

            conn.execute(text("SET LOCAL rls.tenant_id = '2'"))
            session.add_all(
                [
                    models.User(
                        id=201,
                        tenant_id=2,
                        username="doc2_c2_t024",
                        email="doc201@t024.test",
                        hashed_password="x",
                        full_name="Dr. London",
                        role="doctor",
                        patient_visibility_mode="all_assigned",
                        is_active=True,
                        is_deleted=False,
                    ),
                    models.User(
                        id=202,
                        tenant_id=2,
                        username="rec2_c2_t024",
                        email="rec202@t024.test",
                        hashed_password="x",
                        full_name="Receptionist London",
                        role="receptionist",
                        is_active=True,
                        is_deleted=False,
                    ),
                    models.PriceList(
                        id=503,
                        tenant_id=2,
                        name="Clinic Two Cash",
                        type="cash",
                        is_default=True,
                        is_active=True,
                    ),
                ]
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
            conn.execute(text("SELECT setval('price_lists_id_seq', 600, true)"))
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
def _env_and_state(pg_t024_env, monkeypatch, tmp_path):
    monkeypatch.setenv("ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.delenv("ENCRYPTION_PREVIOUS_KEYS", raising=False)
    monkeypatch.setenv("CLINICAL_V2_ROLLOUT_MODE", "all")
    monkeypatch.setenv("SUBSCRIPTION_ENFORCEMENT_MODE", "enforce")
    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")
    monkeypatch.setenv("AI_READ_ONLY", "false")
    monkeypatch.setenv("AI_GLOBAL_DISABLE", "false")
    configure_synthetic_provider_env(monkeypatch, tmp_path)

    state_manager._sessions.clear()

    admin_url = pg_t024_env["admin_url"]
    sys_pg_engine = create_engine(admin_url, future=True)
    sys_pg_async_engine = create_async_engine(pg_t024_env["admin_async_url"], future=True)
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
            "domain_events",
            "appointments",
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
                "UPDATE users SET is_active = true, role = 'receptionist' WHERE id = 103 AND tenant_id = 1"
            )
        )
        conn.execute(
            text("UPDATE tenants SET timezone = 'Africa/Cairo' WHERE id = 1")
        )
        conn.execute(
            text("UPDATE tenants SET timezone = 'Europe/London' WHERE id = 2")
        )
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
                models.Patient(
                    id=1003,
                    tenant_id=1,
                    name="Sameer Identical",
                    name_search_normalized=normalize_patient_name_for_search("Sameer Identical"),
                    phone="01033333331",
                    phone_search_hash=patient_phone_search_hash("01033333331"),
                    age=28,
                    assigned_doctor_id=101,
                    is_deleted=False,
                ),
                models.Patient(
                    id=1004,
                    tenant_id=1,
                    name="Sameer Identical",
                    name_search_normalized=normalize_patient_name_for_search("Sameer Identical"),
                    phone="01033333332",
                    phone_search_hash=patient_phone_search_hash("01033333332"),
                    age=36,
                    assigned_doctor_id=101,
                    is_deleted=False,
                ),
            ]
        )
        session.flush()
        conn.execute(text("SET LOCAL rls.tenant_id = '2'"))
        session.add(
            models.Patient(
                id=2001,
                tenant_id=2,
                name="London Patient",
                name_search_normalized=normalize_patient_name_for_search("London Patient"),
                phone="07700900001",
                phone_search_hash=patient_phone_search_hash("07700900001"),
                age=30,
                assigned_doctor_id=201,
                is_deleted=False,
            )
        )
        session.flush()
        conn.execute(text("SELECT setval('patients_id_seq', 3000, true)"))
        conn.execute(text("SELECT setval('appointments_id_seq', 5000, true)"))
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
            base_url="http://testserver",
            headers={"Authorization": "Bearer synthetic-t024-token"},
        ) as client:
            yield client
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_t024_registry_handler_seal_and_smart_suggestions_select_only(
    pg_t024_env, monkeypatch
):
    """Verify T024 registry/inventory, sealed legacy handler, and read-only slot suggestions."""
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
    for tname in ("create_appointment", "smart_book_appointment"):
        entry = SUPPLIER_COMPOSABILITY_INVENTORY[tname]
        assert entry.supports_commit_false is True
        assert entry.has_internal_commit is False
        assert entry.has_external_io is False

    engine = create_async_engine(pg_t024_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        doc1 = await _load_user(factory, 101, 1)

        # Direct AppointmentHandler calls must refuse writes
        async with factory() as session:
            await _bind_postgres_rls_context(session, tenant_id=1, user_id=101)
            handler = AppointmentHandler(session, doc1)
            res_smart = await handler.smart_book_appointment(
                {"patient_name": "Ahmed Visible", "date": "2026-12-01", "time": "10:00"}
            )
            res_create = await handler.create_appointment(
                {"patient_name": "Ahmed Visible", "date": "2026-12-01", "time": "10:00"}
            )
            assert res_smart["confirmation_required"] is True
            assert res_create["confirmation_required"] is True

        # find_available_slots returns read-only suggestions without creating appointments
        agent = AIAgent()
        agent.client = make_async_test_double(
            AsyncMock(
                side_effect=[
                    _completion(
                        json.dumps(
                            {
                                "tool": "find_available_slots",
                                "parameters": {"date": "2026-12-02"},
                                "message": "إليك المواعيد المتاحة للمراجعة.",
                            }
                        )
                    ),
                    _completion(
                        json.dumps(
                            {
                                "tool": "smart_book_appointment",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "date": "2026-12-02",
                                    "time": "10:00",
                                    "reason": "متابعة حشو",
                                },
                                "message": "مسودة الحجز جاهزة للمراجعة.",
                            }
                        )
                    ),
                ]
            )
        )
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        async with _http_client_for_user(factory, doc1) as client:
            conv = await client.post(
                "/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001}
            )
            cid = conv.json()["data"]["id"]

            sugg_res = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={"text": "شوف المواعيد الفاضية يوم 2026-12-02", "client_request_id": "t024-sugg-1"},
            )
            assert sugg_res.status_code == 200
            s_data = sugg_res.json()["data"]
            assert s_data["outcome_type"] == "answer", f"error={s_data.get('error')} msg={s_data.get('message')}"
            assert not s_data.get("action_drafts")

            # Verify 0 appointments exist before explicit confirmation
            async with factory() as check_s:
                await _bind_postgres_rls_context(check_s, tenant_id=1, user_id=101)
                cnt = (await check_s.execute(select(func.count(models.Appointment.id)))).scalar_one()
                assert cnt == 0

            # Now concrete choice produces a non-saved draft; text confirmation phrase still does not save
            draft_res = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={"text": "احجزلي الساعة 10:00 يوم 2026-12-02 لمتابعة حشو", "client_request_id": "t024-smart-1"},
            )
            assert draft_res.status_code == 200
            d0 = draft_res.json()["data"]["action_drafts"][0]
            assert d0["tool_name"] == "smart_book_appointment"
            assert d0["state"] == "ready"
            assert d0["saved"] is False

            txt_confirm = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={"text": "نعم", "client_request_id": "t024-txt-conf"},
            )
            assert txt_confirm.status_code == 200
            assert txt_confirm.json()["data"]["action_drafts"][0]["saved"] is False
            async with factory() as check_s:
                await _bind_postgres_rls_context(check_s, tenant_id=1, user_id=101)
                cnt = (await check_s.execute(select(func.count(models.Appointment.id)))).scalar_one()
                assert cnt == 0
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t024_unified_smart_and_create_booking_persistence_event_cache_and_manual_parity(
    pg_t024_env, monkeypatch
):
    """Verify both booking tools persist Appointment + DomainEvent + receipt + post-commit hooks."""
    cache_calls: list[int] = []
    precompute_calls: list[int] = []
    monkeypatch.setattr(
        "backend.services.cache_service.invalidate_dashboard_cache",
        lambda tid: cache_calls.append(tid),
    )
    monkeypatch.setattr(
        "backend.crud.billing.schedule_dashboard_precompute",
        lambda tid: precompute_calls.append(tid),
    )

    engine = create_async_engine(pg_t024_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        doc1 = await _load_user(factory, 101, 1)
        rec3 = await _load_user(factory, 103, 1)
        agent = AIAgent()
        agent.client = make_async_test_double(
            AsyncMock(
                side_effect=[
                    _completion(
                        json.dumps(
                            {
                                "tool": "smart_book_appointment",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "date": "2026-12-05",
                                    "time": "10:00",
                                    "duration": 45,
                                    "reason": "تنظيف جير",
                                },
                            }
                        )
                    ),
                    _completion(
                        json.dumps(
                            {
                                "tool": "create_appointment",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "date": "2026-12-06",
                                    "time": "14:00",
                                    "duration": 60,
                                    "doctor_id": 102,
                                    "notes": "زيارة استشاري",
                                },
                            }
                        )
                    ),
                ]
            )
        )
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        # 1. smart_book_appointment by doctor 101 via /conversations/{id}/send -> preview & confirm
        async with _http_client_for_user(factory, doc1) as client_doc:
            conv = await client_doc.post(
                "/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001}
            )
            cid = conv.json()["data"]["id"]
            send_res = await client_doc.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={"text": "احجز لـ Ahmed Visible يوم 2026-12-05 الساعة 10:00", "client_request_id": "t024-u1"},
            )
            assert send_res.status_code == 200
            d1 = send_res.json()["data"]["action_drafts"][0]
            assert d1["clinic_timezone"] == "Africa/Cairo"
            assert d1["scheduled_at_local"] == "2026-12-05T10:00"
            assert d1["duration_minutes"] == 45
            assert d1["doctor_id"] == 101
            assert d1["doctor_name"] == "Dr. First"
            assert cache_calls == [] and precompute_calls == []

            conf1 = await client_doc.post(
                f"/api/v1/ai/actions/{d1['action_id']}/confirm",
                json={"version": 1, "challenge": d1["confirmation_challenge"], "idempotency_key": "t024-k1"},
            )
            assert conf1.status_code == 200, conf1.text
            c1_data = conf1.json()["data"]
            assert c1_data["saved"] is True
            assert c1_data["target_entity_type"] == "appointment"
            assert c1_data["outcome_code"] == "appointment_created"
            appt1_id = int(c1_data["target_entity_id"])
            assert cache_calls == [1]
            assert precompute_calls == [1]

        # 2. create_appointment via /api/v1/ai/query by receptionist assigning doc 102
        async with _http_client_for_user(factory, rec3) as client_rec:
            q_res = await client_rec.post(
                "/api/v1/ai/query",
                json={
                    "text": "Book appointment for patient #1001 on 2026-12-06 at 14:00 with doctor 102",
                    "idempotency_key": "t024-q2",
                },
            )
            assert q_res.status_code == 200, q_res.text
            qd = q_res.json()["data"]["action_drafts"][0]
            assert qd["tool_name"] == "create_appointment"
            assert qd["doctor_id"] == 102
            assert qd["doctor_name"] == "Dr. Second"
            assert qd["duration_minutes"] == 60
            assert qd["clinic_timezone"] == "Africa/Cairo"

            conf2 = await client_rec.post(
                f"/api/v1/ai/actions/{qd['action_id']}/confirm",
                json={"version": 1, "challenge": qd["confirmation_challenge"], "idempotency_key": "t024-k2"},
            )
            assert conf2.status_code == 200, conf2.text
            appt2_id = int(conf2.json()["data"]["target_entity_id"])
            assert cache_calls == [1, 1]
            assert precompute_calls == [1, 1]

            # Manual route still works and detects conflict with assistant booking (no second appointment created)!
            manual_conflict = await client_rec.post(
                "/api/v1/appointments",
                json={
                    "patient_id": 1001,
                    "doctor_id": 102,
                    "date_time": "2026-12-06T14:30:00",
                    "duration_minutes": 30,
                    "notes": "Manual conflict check",
                },
            )
            assert manual_conflict.status_code != 201
            assert manual_conflict.status_code in (400, 409, 500)

            manual_ok = await client_rec.post(
                "/api/v1/appointments",
                json={
                    "patient_id": 1001,
                    "doctor_id": 102,
                    "date_time": "2026-12-06T15:00:00",
                    "duration_minutes": 30,
                    "notes": "Manual adjacent ok",
                },
            )
            assert manual_ok.status_code == 201, manual_ok.text

        # Verify persisted DB rows and DomainEvents
        async with factory() as verify_s:
            await _bind_postgres_rls_context(verify_s, tenant_id=1, user_id=103)
            a1 = (await verify_s.execute(select(models.Appointment).where(models.Appointment.id == appt1_id))).scalars().one()
            assert a1.date_time == datetime(2026, 12, 5, 10, 0)
            assert a1.duration_minutes == 45
            assert a1.doctor_id == 101
            assert a1.notes == "تنظيف جير"

            a2 = (await verify_s.execute(select(models.Appointment).where(models.Appointment.id == appt2_id))).scalars().one()
            assert a2.date_time == datetime(2026, 12, 6, 14, 0)
            assert a2.duration_minutes == 60
            assert a2.doctor_id == 102
            assert a2.notes == "زيارة استشاري"

            events = (
                await verify_s.execute(
                    select(DomainEvent).where(
                        DomainEvent.tenant_id == 1,
                        DomainEvent.event_type == "appointment.created",
                    )
                )
            ).scalars().all()
            agg_ids = {ev.aggregate_id for ev in events}
            assert str(appt1_id) in agg_ids and str(appt2_id) in agg_ids
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t024_overlap_non_overlap_and_cancelled_no_show_slots(
    pg_t024_env, monkeypatch
):
    """Verify overlapping rejection (409 slot_conflict), adjacent ok, and cancelled/no_show ignored."""
    engine = create_async_engine(pg_t024_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        doc1 = await _load_user(factory, 101, 1)

        # Seed: [10:00..10:45) Scheduled, [11:00..11:30) cancelled, [12:00..12:30) no_show
        async with factory() as seed_s:
            await _bind_postgres_rls_context(seed_s, tenant_id=1, user_id=101)
            seed_s.add_all(
                [
                    models.Appointment(
                        tenant_id=1,
                        patient_id=1001,
                        doctor_id=101,
                        date_time=datetime(2026, 12, 10, 10, 0),
                        duration_minutes=45,
                        status="Scheduled",
                    ),
                    models.Appointment(
                        tenant_id=1,
                        patient_id=1001,
                        doctor_id=101,
                        date_time=datetime(2026, 12, 10, 11, 0),
                        duration_minutes=30,
                        status="Cancelled",
                    ),
                    models.Appointment(
                        tenant_id=1,
                        patient_id=1001,
                        doctor_id=101,
                        date_time=datetime(2026, 12, 10, 12, 0),
                        duration_minutes=30,
                        status="no_show",
                    ),
                ]
            )
            await seed_s.commit()

        agent = AIAgent()
        agent.client = make_async_test_double(
            AsyncMock(
                side_effect=[
                    _completion(
                        json.dumps(
                            {
                                "tool": "create_appointment",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "date": "2026-12-10",
                                    "time": "10:30",
                                    "duration": 30,
                                },
                            }
                        )
                    ),
                    _completion(
                        json.dumps(
                            {
                                "tool": "create_appointment",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "date": "2026-12-10",
                                    "time": "11:00",
                                    "duration": 30,
                                },
                            }
                        )
                    ),
                    _completion(
                        json.dumps(
                            {
                                "tool": "create_appointment",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "date": "2026-12-10",
                                    "time": "12:00",
                                    "duration": 30,
                                },
                            }
                        )
                    ),
                ]
            )
        )
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        async with _http_client_for_user(factory, doc1) as client:
            conv = await client.post(
                "/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001}
            )
            cid = conv.json()["data"]["id"]

            # 1. Conflicted slot [10:30..11:00) previews as slot_conflict (confirmation_eligible=False)
            c_res = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={"text": "احجز يوم 2026-12-10 الساعة 10:30", "client_request_id": "t024-ov-1"},
            )
            assert c_res.status_code == 200
            d_conf = c_res.json()["data"]["action_drafts"][0]
            assert "slot_conflict" in d_conf["warnings"]
            assert d_conf["state"] == "collecting"
            assert d_conf["confirmation_eligible"] is False

            # PATCH to adjacent [10:45..11:15) -> ready and succeeds (ignores cancelled 11:00!)
            p_res = await client.patch(
                f"/api/v1/ai/actions/{d_conf['action_id']}",
                json={"version": 1, "parameters": {"time": "10:45", "duration": 15}},
            )
            assert p_res.status_code == 200
            dp = p_res.json()["data"]
            assert dp["state"] == "ready"
            assert dp["confirmation_eligible"] is True
            assert "slot_conflict" not in dp["warnings"]

            ok_adj = await client.post(
                f"/api/v1/ai/actions/{dp['action_id']}/confirm",
                json={"version": 2, "challenge": dp["confirmation_challenge"], "idempotency_key": "t024-adj-ok"},
            )
            assert ok_adj.status_code == 200
            assert ok_adj.json()["data"]["saved"] is True

            # 2. Cancelled 11:00 succeeds
            r_canc = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={"text": "احجز يوم 2026-12-10 الساعة 11:00", "client_request_id": "t024-canc-1"},
            )
            dc = r_canc.json()["data"]["action_drafts"][0]
            assert dc["state"] == "ready"
            c_canc = await client.post(
                f"/api/v1/ai/actions/{dc['action_id']}/confirm",
                json={"version": 1, "challenge": dc["confirmation_challenge"], "idempotency_key": "t024-canc-ok"},
            )
            assert c_canc.status_code == 200
            assert c_canc.json()["data"]["saved"] is True

            # 3. no_show 12:00 succeeds
            r_ns = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={"text": "احجز يوم 2026-12-10 الساعة 12:00", "client_request_id": "t024-ns-1"},
            )
            dn = r_ns.json()["data"]["action_drafts"][0]
            assert dn["state"] == "ready"
            c_ns = await client.post(
                f"/api/v1/ai/actions/{dn['action_id']}/confirm",
                json={"version": 1, "challenge": dn["confirmation_challenge"], "idempotency_key": "t024-ns-ok"},
            )
            assert c_ns.status_code == 200
            assert c_ns.json()["data"]["saved"] is True
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t024_races_replay_lost_ack_rollback_and_zero_extra_quota(
    pg_t024_env, monkeypatch
):
    """Verify concurrent manual-vs-assistant race, two-draft race, replay, lost ack, rollback, and quota=0."""
    cache_calls: list[int] = []
    monkeypatch.setattr(
        "backend.services.cache_service.invalidate_dashboard_cache",
        lambda tid: cache_calls.append(tid),
    )
    monkeypatch.setattr(
        "backend.crud.billing.schedule_dashboard_precompute",
        lambda tid: None,
    )

    engine = create_async_engine(pg_t024_env["restricted_async_url"], future=True)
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
                                    "patient_name": "Ahmed Visible",
                                    "date": "2026-12-15",
                                    "time": "10:00",
                                },
                            }
                        )
                    ),
                    _completion(
                        json.dumps(
                            {
                                "tool": "smart_book_appointment",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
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
                                    "patient_name": "Ahmed Visible",
                                    "date": "2026-12-16",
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
                                    "patient_name": "Ahmed Visible",
                                    "date": "2026-12-17",
                                    "time": "15:00",
                                },
                            }
                        )
                    ),
                    _completion(
                        json.dumps(
                            {
                                "tool": "create_appointment",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "date": "2026-12-18",
                                    "time": "16:00",
                                },
                            }
                        )
                    ),
                ]
            )
        )
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        # Issue two independent ready drafts while 2026-12-15 10:00 is free
        async with _http_client_for_user(factory, doc1) as client:
            c1 = (await client.post("/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001})).json()["data"]["id"]
            c2 = (await client.post("/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001})).json()["data"]["id"]
            d_a = (
                await client.post(
                    f"/api/v1/ai/conversations/{c1}/send",
                    json={"text": "احجز 2026-12-15 10:00", "client_request_id": "t024-race-a"},
                )
            ).json()["data"]["action_drafts"][0]
            d_b = (
                await client.post(
                    f"/api/v1/ai/conversations/{c2}/send",
                    json={"text": "احجز 2026-12-15 10:00", "client_request_id": "t024-race-b"},
                )
            ).json()["data"]["action_drafts"][0]

            # Record quota used right after issuing drafts (2 send calls; +1 for c3 later)
            async with factory() as q_s:
                await _bind_postgres_rls_context(q_s, tenant_id=1, user_id=101)
                used_before = (
                    await q_s.execute(select(func.coalesce(func.sum(AIQuotaWindow.consumed_count), 0)))
                ).scalar_one()

            # GET review consumes 0 quota
            assert (await client.get(f"/api/v1/ai/actions/{d_a['action_id']}")).status_code == 200

        # Concurrent two-draft race on independent sessions under ActionExecutor
        async def _run_confirm(draft_obj: dict, idem: str):
            async with factory() as s:
                await _bind_postgres_rls_context(s, tenant_id=1, user_id=101)
                ex = ActionExecutor(s, doc1)
                return await ex.execute_confirmed_action(
                    draft_obj["action_id"],
                    ActionDraftConfirmRequest(
                        version=1,
                        challenge=draft_obj["confirmation_challenge"],
                        idempotency_key=idem,
                    ),
                )

        res_a, res_b = await asyncio.gather(
            _run_confirm(d_a, "t024-race-k1"),
            _run_confirm(d_b, "t024-race-k2"),
        )
        states = sorted([res_a.state, res_b.state])
        assert states == ["failed", "succeeded"]
        winner = res_a if res_a.state == "succeeded" else res_b
        loser = res_b if res_a.state == "succeeded" else res_a
        assert winner.saved is True
        assert winner.target_entity_type == "appointment"
        assert loser.saved is False
        assert loser.outcome_code == "slot_conflict"
        assert loser.safe_error_code == "slot_conflict"
        assert loser.target_entity_id is None

        # Exact replay returns winner idempotently with 0 duplicates and 0 extra quota
        async with _http_client_for_user(factory, doc1) as client:
            replay = await client.post(
                f"/api/v1/ai/actions/{winner.action_id}/confirm",
                json={
                    "version": 1,
                    "challenge": d_a["confirmation_challenge"] if winner.action_id == d_a["action_id"] else d_b["confirmation_challenge"],
                    "idempotency_key": winner.idempotency_key,
                },
            )
            assert replay.status_code == 200
            r_data = replay.json()["data"]
            assert r_data["replayed"] is True
            assert r_data["target_entity_id"] == winner.target_entity_id

            # Manual booking fills 2026-12-16 11:00 AFTER ready draft d_man is issued -> confirm must return 409 slot_conflict
            c3 = (await client.post("/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001})).json()["data"]["id"]
            d_man = (
                await client.post(
                    f"/api/v1/ai/conversations/{c3}/send",
                    json={"text": "احجز 2026-12-16 11:00", "client_request_id": "t024-man-race"},
                )
            ).json()["data"]["action_drafts"][0]
            manual_take = await client.post(
                "/api/v1/appointments",
                json={
                    "patient_id": 1001,
                    "doctor_id": 101,
                    "date_time": "2026-12-16T11:00:00",
                    "duration_minutes": 30,
                },
            )
            assert manual_take.status_code == 201, manual_take.text
            cache_count_before_conflict = len(cache_calls)
            man_conf = await client.post(
                f"/api/v1/ai/actions/{d_man['action_id']}/confirm",
                json={"version": 1, "challenge": d_man["confirmation_challenge"], "idempotency_key": "t024-man-k"},
            )
            assert man_conf.status_code == 409
            m_data = man_conf.json()["data"]
            assert m_data["saved"] is False
            assert m_data["outcome_code"] == "slot_conflict"
            assert m_data["safe_error_code"] == "slot_conflict"
            assert len(cache_calls) == cache_count_before_conflict

            # Verify 0 extra quota consumed across GET/confirm/replay/conflict above
            async with factory() as q_s2:
                await _bind_postgres_rls_context(q_s2, tenant_id=1, user_id=101)
                used_after = (
                    await q_s2.execute(select(func.coalesce(func.sum(AIQuotaWindow.consumed_count), 0)))
                ).scalar_one()
                assert used_after == used_before + 1

            # True concurrent manual-vs-assistant race on separate PG14 connections for 2026-12-15 14:00
            c_mva = (await client.post("/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001})).json()["data"]["id"]

        agent_mva = AIAgent()
        agent_mva.client = make_async_test_double(
            AsyncMock(
                return_value=_completion(
                    json.dumps(
                        {
                            "tool": "create_appointment",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "date": "2026-12-15",
                                "time": "14:00",
                            },
                        }
                    )
                )
            )
        )
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent_mva)
        async with _http_client_for_user(factory, doc1) as client:
            d_mva = (
                await client.post(
                    f"/api/v1/ai/conversations/{c_mva}/send",
                    json={"text": "احجز 2026-12-15 14:00", "client_request_id": "t024-mva-draft"},
                )
            ).json()["data"]["action_drafts"][0]

        async def _manual_race_book():
            from backend import schemas as _schemas
            from backend.crud import appointment as _appt_crud

            async with factory() as ms:
                @event.listens_for(ms.sync_session, "after_begin")
                def _rebind_ms(_sess, _tx, connection):
                    connection.execute(
                        text(
                            "SELECT set_config('rls.tenant_id', '1', true), "
                            "set_config('rls.user_id', '101', true)"
                        )
                    )

                await _bind_postgres_rls_context(ms, tenant_id=1, user_id=101)
                try:
                    await _appt_crud.create_appointment(
                        ms,
                        _schemas.AppointmentCreate(
                            patient_id=1001,
                            doctor_id=101,
                            date_time=datetime(2026, 12, 15, 14, 0),
                            duration_minutes=30,
                            status="Scheduled",
                        ),
                        tenant_id=1,
                    )
                    return "manual_succeeded"
                except ValueError:
                    return "manual_conflict"

        async def _assistant_race_book():
            async with factory() as as_sess:
                await _bind_postgres_rls_context(as_sess, tenant_id=1, user_id=101)
                ex_mva = ActionExecutor(as_sess, doc1)
                r = await ex_mva.execute_confirmed_action(
                    d_mva["action_id"],
                    ActionDraftConfirmRequest(
                        version=1,
                        challenge=d_mva["confirmation_challenge"],
                        idempotency_key="t024-mva-k",
                    ),
                )
                return r.state

        mva_manual, mva_assist = await asyncio.gather(_manual_race_book(), _assistant_race_book())
        assert sorted([mva_manual, mva_assist]) in (
            ["manual_conflict", "succeeded"],
            ["failed", "manual_succeeded"],
        )
        async with factory() as check_mva:
            await _bind_postgres_rls_context(check_mva, tenant_id=1, user_id=101)
            mva_count = (
                await check_mva.execute(
                    select(func.count(models.Appointment.id)).where(
                        models.Appointment.date_time == datetime(2026, 12, 15, 14, 0)
                    )
                )
            ).scalar_one()
            assert mva_count == 1

        # Re-restore agent for remaining calls
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)
        async with _http_client_for_user(factory, doc1) as client:

            # Fault injection: commit raises OperationalError after PG commits -> fresh lookup recovers succeeded cleanly
            c4 = (await client.post("/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001})).json()["data"]["id"]
            d_ack = (
                await client.post(
                    f"/api/v1/ai/conversations/{c4}/send",
                    json={"text": "احجز 2026-12-17 15:00", "client_request_id": "t024-ack-1"},
                )
            ).json()["data"]["action_drafts"][0]

        async with factory() as ack_s:
            await _bind_postgres_rls_context(ack_s, tenant_id=1, user_id=101)
            real_commit = ack_s.commit

            async def _commit_then_drop():
                await real_commit()
                raise OperationalError("SELECT 1", {}, Exception("lost ack"))

            ack_s.commit = _commit_then_drop  # type: ignore[method-assign]
            ex_ack = ActionExecutor(ack_s, doc1)
            ack_res = await ex_ack.execute_confirmed_action(
                d_ack["action_id"],
                ActionDraftConfirmRequest(
                    version=1,
                    challenge=d_ack["confirmation_challenge"],
                    idempotency_key="t024-ack-k",
                ),
            )
            assert ack_res.state == "succeeded"
            assert ack_res.saved is True

        # Fault injection: failure BEFORE commit rolls back Appointment + DomainEvent + Receipt completely
        async with _http_client_for_user(factory, doc1) as client:
            c5 = (await client.post("/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001})).json()["data"]["id"]
            d_rb = (
                await client.post(
                    f"/api/v1/ai/conversations/{c5}/send",
                    json={"text": "احجز 2026-12-18 16:00", "client_request_id": "t024-rb-1"},
                )
            ).json()["data"]["action_drafts"][0]

        async with factory() as rb_s:
            await _bind_postgres_rls_context(rb_s, tenant_id=1, user_id=101)

            def _boom(*_args, **_kwargs):
                raise RuntimeError("simulated crash after flush before commit")

            monkeypatch.setattr("backend.services.event_service.event_service.emit_event", _boom)
            with pytest.raises(RuntimeError):
                await ActionExecutor(rb_s, doc1).execute_confirmed_action(
                    d_rb["action_id"],
                    ActionDraftConfirmRequest(
                        version=1,
                        challenge=d_rb["confirmation_challenge"],
                        idempotency_key="t024-rb-k",
                    ),
                )

        async with factory() as verify_rb:
            await _bind_postgres_rls_context(verify_rb, tenant_id=1, user_id=101)
            rb_appts = (
                await verify_rb.execute(
                    select(models.Appointment).where(
                        models.Appointment.date_time == datetime(2026, 12, 18, 16, 0)
                    )
                )
            ).scalars().all()
            assert rb_appts == []
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t024_timezone_dst_fold_gap_boundaries_and_clarification(
    pg_t024_env, monkeypatch
):
    """Verify clinic timezone awareness, DST gap/fold handling, vague times, and explicit timestamps."""
    engine = create_async_engine(pg_t024_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        doc2_lon = await _load_user(factory, 201, 2)  # Tenant 2 is Europe/London
        doc1_cai = await _load_user(factory, 101, 1)  # Tenant 1 is Africa/Cairo

        # Aware timestamp for Tenant 1 (Cairo)
        aware_utc = "2026-06-15T12:00:00Z"
        expected_cairo_local = (
            datetime.fromisoformat("2026-06-15T12:00:00+00:00")
            .astimezone(ZoneInfo("Africa/Cairo"))
            .replace(tzinfo=None)
        )

        agent = AIAgent()
        agent.client = make_async_test_double(
            AsyncMock(
                side_effect=[
                    # London DST spring gap: 2026-03-29 01:30
                    _completion(
                        json.dumps(
                            {
                                "tool": "create_appointment",
                                "parameters": {
                                    "patient_name": "London Patient",
                                    "date": "2026-03-29",
                                    "time": "01:30",
                                },
                            }
                        )
                    ),
                    # London DST autumn fold: 2026-10-25 01:30 naive
                    _completion(
                        json.dumps(
                            {
                                "tool": "smart_book_appointment",
                                "parameters": {
                                    "patient_name": "London Patient",
                                    "date": "2026-10-25",
                                    "time": "01:30",
                                },
                            }
                        )
                    ),
                    # Vague time: morning
                    _completion(
                        json.dumps(
                            {
                                "tool": "smart_book_appointment",
                                "parameters": {
                                    "patient_name": "London Patient",
                                    "date": "2026-11-01",
                                    "time": "morning",
                                },
                            }
                        )
                    ),
                    # Cairo aware UTC timestamp
                    _completion(
                        json.dumps(
                            {
                                "tool": "create_appointment",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "date": aware_utc,
                                    "time": expected_cairo_local.strftime("%H:%M"),
                                },
                            }
                        )
                    ),
                ]
            )
        )
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        async with _http_client_for_user(factory, doc2_lon) as client_lon:
            conv_l = (
                await client_lon.post("/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 2001})
            ).json()["data"]["id"]

            # 1. DST spring gap -> nonexistent_local_time
            r_gap = await client_lon.post(
                f"/api/v1/ai/conversations/{conv_l}/send",
                json={"text": "Book 2026-03-29 01:30", "client_request_id": "t024-gap"},
            )
            d_gap = r_gap.json()["data"]["action_drafts"][0]
            assert d_gap["clinic_timezone"] == "Europe/London"
            assert d_gap["state"] == "collecting"
            assert "nonexistent_local_time" in d_gap["warnings"]
            assert d_gap["confirmation_eligible"] is False

            # PATCH to 02:30 -> ready and confirmable
            p_gap = await client_lon.patch(
                f"/api/v1/ai/actions/{d_gap['action_id']}",
                json={"version": 1, "parameters": {"time": "02:30"}},
            )
            assert p_gap.status_code == 200
            dp_gap = p_gap.json()["data"]
            assert dp_gap["state"] == "ready"
            assert dp_gap["scheduled_at_local"] == "2026-03-29T02:30"

            # 2. DST autumn fold -> ambiguous_dst_time until explicit offset given
            r_fold = await client_lon.post(
                f"/api/v1/ai/conversations/{conv_l}/send",
                json={"text": "Book 2026-10-25 01:30", "client_request_id": "t024-fold"},
            )
            d_fold = r_fold.json()["data"]["action_drafts"][0]
            assert d_fold["state"] == "collecting"
            assert "ambiguous_dst_time" in d_fold["warnings"]
            p_fold = await client_lon.patch(
                f"/api/v1/ai/actions/{d_fold['action_id']}",
                json={"version": 1, "parameters": {"time": "01:30+01:00"}},
            )
            assert p_fold.status_code == 200
            dp_fold = p_fold.json()["data"]
            assert dp_fold["state"] == "ready"
            assert dp_fold["scheduled_at_local"] == "2026-10-25T01:30+01:00"
            c_fold = await client_lon.post(
                f"/api/v1/ai/actions/{dp_fold['action_id']}/confirm",
                json={"version": 2, "challenge": dp_fold["confirmation_challenge"], "idempotency_key": "t024-fold-ok"},
            )
            assert c_fold.status_code == 200
            assert c_fold.json()["data"]["saved"] is True

            # 3. Vague "morning" -> ambiguous_time
            r_vague = await client_lon.post(
                f"/api/v1/ai/conversations/{conv_l}/send",
                json={"text": "Book 2026-11-01 morning", "client_request_id": "t024-vague"},
            )
            d_vague = r_vague.json()["data"]["action_drafts"][0]
            assert d_vague["state"] == "collecting"
            assert "ambiguous_time" in d_vague["warnings"]
            assert d_vague["confirmation_eligible"] is False

        # 4. Cairo aware UTC -> clinic wall-clock time
        async with _http_client_for_user(factory, doc1_cai) as client_cai:
            conv_c = (
                await client_cai.post("/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001})
            ).json()["data"]["id"]
            r_aw = await client_cai.post(
                f"/api/v1/ai/conversations/{conv_c}/send",
                json={"text": f"احجز {aware_utc}", "client_request_id": "t024-aware"},
            )
            d_aw = r_aw.json()["data"]["action_drafts"][0]
            assert d_aw["clinic_timezone"] == "Africa/Cairo"
            assert d_aw["scheduled_at_local"] == expected_cairo_local.strftime("%Y-%m-%dT%H:%M")
            c_aw = await client_cai.post(
                f"/api/v1/ai/actions/{d_aw['action_id']}/confirm",
                json={"version": 1, "challenge": d_aw["confirmation_challenge"], "idempotency_key": "t024-aw-ok"},
            )
            assert c_aw.status_code == 200
            appt_id = int(c_aw.json()["data"]["target_entity_id"])

            async with factory() as vs:
                await _bind_postgres_rls_context(vs, tenant_id=1, user_id=101)
                appt = (await vs.execute(select(models.Appointment).where(models.Appointment.id == appt_id))).scalars().one()
                assert appt.date_time == expected_cairo_local

        # 5. Clinic local day-boundary at 22:30 UTC (London BST UTC+1 = June 15 23:30 vs Cairo UTC+3 = June 16 01:30)
        from backend.utils.tenant_time import parse_clinic_appointment_datetime

        boundary_utc = datetime(2026, 6, 15, 22, 30, tzinfo=timezone.utc)
        cairo_tom = parse_clinic_appointment_datetime("tomorrow", "09:00", "Africa/Cairo", now_utc=boundary_utc)
        lon_tom = parse_clinic_appointment_datetime("tomorrow", "09:00", "Europe/London", now_utc=boundary_utc)
        assert cairo_tom.canonical_date == "2026-06-17"
        assert lon_tom.canonical_date == "2026-06-16"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t024_patient_receipt_binding_ambiguity_revocation_doctor_role_and_fabricated_fields(
    pg_t024_env, monkeypatch
):
    """Verify post-create_patient receipt binding, ambiguity block, fabricated fields, and revocation gates."""
    engine = create_async_engine(pg_t024_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        doc1 = await _load_user(factory, 101, 1)
        rec3 = await _load_user(factory, 103, 1)

        agent = AIAgent()
        agent.client = make_async_test_double(
            AsyncMock(
                side_effect=[
                    # Post-create_patient booking via pronoun "احجزله"
                    _completion(
                        json.dumps(
                            {
                                "tool": "smart_book_appointment",
                                "parameters": {
                                    "patient_name": "",
                                    "date": "2026-12-20",
                                    "time": "11:00",
                                    "duration": 30,
                                },
                            }
                        )
                    ),
                    # Ambiguous identical name without source_refs
                    _completion(
                        json.dumps(
                            {
                                "tool": "create_appointment",
                                "parameters": {
                                    "patient_name": "Sameer Identical",
                                    "date": "2026-12-21",
                                    "time": "12:00",
                                },
                            }
                        )
                    ),
                    # Disambiguated identical name via source_refs
                    _completion(
                        json.dumps(
                            {
                                "tool": "create_appointment",
                                "parameters": {
                                    "patient_name": "Sameer Identical",
                                    "date": "2026-12-21",
                                    "time": "12:00",
                                },
                            }
                        )
                    ),
                    # Fabricated price rejected cleanly
                    _completion(
                        json.dumps(
                            {
                                "tool": "create_appointment",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "date": "2026-12-22",
                                    "time": "09:00",
                                    "price": 750,
                                },
                            }
                        )
                    ),
                    # Invalid duration rejected cleanly
                    _completion(
                        json.dumps(
                            {
                                "tool": "create_appointment",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "date": "2026-12-22",
                                    "time": "09:00",
                                    "duration": 0,
                                },
                            }
                        )
                    ),
                    # Doctor trying to book for doctor 102 -> 403
                    _completion(
                        json.dumps(
                            {
                                "tool": "create_appointment",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "date": "2026-12-22",
                                    "time": "09:30",
                                    "doctor_id": 102,
                                },
                            }
                        )
                    ),
                    # Draft before visibility revocation
                    _completion(
                        json.dumps(
                            {
                                "tool": "create_appointment",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "date": "2026-12-23",
                                    "time": "10:00",
                                },
                            }
                        )
                    ),
                    # Draft before role demotion (receptionist)
                    _completion(
                        json.dumps(
                            {
                                "tool": "create_appointment",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "date": "2026-12-24",
                                    "time": "10:00",
                                    "doctor_id": 102,
                                },
                            }
                        )
                    ),
                ]
            )
        )
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        # 1. create_patient -> accept receipt -> "احجزله" binds authoritatively to created patient ID
        async with _http_client_for_user(factory, doc1) as client_doc:
            gen_conv = (
                await client_doc.post("/api/v1/ai/conversations", json={"kind": "general"})
            ).json()["data"]["id"]
            reg_turn = await client_doc.post(
                f"/api/v1/ai/conversations/{gen_conv}/send",
                json={
                    "text": "سجل مريض جديد اسمه Sameer Identical تليفونه 01055566677 وعمره 27 سنة",
                    "client_request_id": "t024-reg-1",
                },
            )
            reg_draft = reg_turn.json()["data"]["action_drafts"][0]
            reg_conf = await client_doc.post(
                f"/api/v1/ai/actions/{reg_draft['action_id']}/confirm",
                json={"version": 1, "challenge": reg_draft["confirmation_challenge"], "idempotency_key": "t024-reg-ok"},
            )
            assert reg_conf.status_code == 200
            new_pid = int(reg_conf.json()["data"]["target_entity_id"])

            book_receipt = await client_doc.post(
                f"/api/v1/ai/conversations/{gen_conv}/send",
                json={"text": "احجزله موعد يوم 2026-12-20 الساعة 11:00", "client_request_id": "t024-after-reg"},
            )
            assert book_receipt.status_code == 200
            bd = book_receipt.json()["data"]["action_drafts"][0]
            assert bd["patient_id"] == new_pid
            assert bd["state"] == "ready"
            c_rec = await client_doc.post(
                f"/api/v1/ai/actions/{bd['action_id']}/confirm",
                json={"version": 1, "challenge": bd["confirmation_challenge"], "idempotency_key": "t024-rec-book-ok"},
            )
            assert c_rec.status_code == 200
            assert c_rec.json()["data"]["saved"] is True
            assert c_rec.json()["data"]["patient_id"] == new_pid

            # 2. Identical names in fresh general conversation WITHOUT source_refs -> clarification (0 quota/0 booking)
            gen2 = (await client_doc.post("/api/v1/ai/conversations", json={"kind": "general"})).json()["data"]["id"]
            ambig = await client_doc.post(
                f"/api/v1/ai/conversations/{gen2}/send",
                json={"text": "احجز موعد لـ Sameer Identical يوم 2026-12-21 الساعة 12:00", "client_request_id": "t024-ambig"},
            )
            assert ambig.status_code == 200, ambig.text
            assert ambig.json()["data"]["outcome_type"] == "clarification"
            assert not ambig.json()["data"].get("action_drafts")

            # Identical name WITH explicit source_refs disambiguates cleanly to #1004
            disambig = await client_doc.post(
                f"/api/v1/ai/conversations/{gen2}/send",
                json={
                    "text": "احجز موعد لـ Sameer Identical يوم 2026-12-21 الساعة 12:00",
                    "source_refs": [{"kind": "patient", "id": 1004}],
                    "client_request_id": "t024-disambig",
                },
            )
            assert disambig.status_code == 200
            dd = disambig.json()["data"]["action_drafts"][0]
            assert dd["patient_id"] == 1004

            # 3. Fabricated price, invalid duration, wrong doctor blocked
            p_conv = (await client_doc.post("/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001})).json()["data"]["id"]
            fab_res = await client_doc.post(
                f"/api/v1/ai/conversations/{p_conv}/send",
                json={"text": "احجز بالسعر 750", "client_request_id": "t024-fab-price"},
            )
            assert fab_res.status_code == 200
            assert fab_res.json()["data"]["outcome_type"] == "error"
            assert fab_res.json()["data"]["error"] in ("validation_error", "invalid_tool_arguments")

            dur_res = await client_doc.post(
                f"/api/v1/ai/conversations/{p_conv}/send",
                json={"text": "احجز بمدة 0", "client_request_id": "t024-bad-dur"},
            )
            assert dur_res.status_code == 200
            assert dur_res.json()["data"]["outcome_type"] == "error"

            other_doc_res = await client_doc.post(
                f"/api/v1/ai/conversations/{p_conv}/send",
                json={"text": "احجز مع دكتور 102", "client_request_id": "t024-other-doc"},
            )
            assert other_doc_res.status_code == 403

            # 4. Issue valid draft, then revoke doctor's visibility of patient 1001 BEFORE confirm -> 403
            ok_d = (
                await client_doc.post(
                    f"/api/v1/ai/conversations/{p_conv}/send",
                    json={"text": "احجز 2026-12-23 10:00", "client_request_id": "t024-rev-vis"},
                )
            ).json()["data"]["action_drafts"][0]

            admin_eng = create_engine(pg_t024_env["admin_url"], future=True)
            with admin_eng.begin() as conn:
                conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
                conn.execute(
                    text("UPDATE patients SET assigned_doctor_id = 102 WHERE id = 1001 AND tenant_id = 1")
                )
            rev_conf = await client_doc.post(
                f"/api/v1/ai/actions/{ok_d['action_id']}/confirm",
                json={"version": 1, "challenge": ok_d["confirmation_challenge"], "idempotency_key": "t024-rev-vis-k"},
            )
            assert rev_conf.status_code == 403
            with admin_eng.begin() as conn:
                conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
                conn.execute(
                    text("UPDATE patients SET assigned_doctor_id = 101 WHERE id = 1001 AND tenant_id = 1")
                )
            admin_eng.dispose()

        # 5. Receptionist issues draft for doc 102, then receptionist role changed to assistant -> 403 at confirm
        async with _http_client_for_user(factory, rec3) as client_rec:
            r_conv = (await client_rec.post("/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001})).json()["data"]["id"]
            rec_d = (
                await client_rec.post(
                    f"/api/v1/ai/conversations/{r_conv}/send",
                    json={"text": "احجز مع دكتور 102 يوم 2026-12-24", "client_request_id": "t024-role-rev"},
                )
            ).json()["data"]["action_drafts"][0]

        admin_eng2 = create_engine(pg_t024_env["admin_url"], future=True)
        with admin_eng2.begin() as conn:
            conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
            conn.execute(text("UPDATE users SET role = 'assistant' WHERE id = 103 AND tenant_id = 1"))
        admin_eng2.dispose()

        demoted_rec3 = await _load_user(factory, 103, 1)
        async with _http_client_for_user(factory, demoted_rec3) as client_demoted:
            dem_conf = await client_demoted.post(
                f"/api/v1/ai/actions/{rec_d['action_id']}/confirm",
                json={"version": 1, "challenge": rec_d["confirmation_challenge"], "idempotency_key": "t024-dem-k"},
            )
            assert dem_conf.status_code == 403

        # 6. Inactive doctor (105), inactive price list (502), assistant RBAC (104), cross-tenant block
        asst4 = await _load_user(factory, 104, 1)
        agent_extra = AIAgent()
        agent_extra.client = make_async_test_double(
            AsyncMock(
                side_effect=[
                    _completion(
                        json.dumps(
                            {
                                "tool": "create_appointment",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "date": "2026-12-25",
                                    "time": "10:00",
                                    "doctor_id": 105,
                                },
                            }
                        )
                    ),
                    _completion(
                        json.dumps(
                            {
                                "tool": "create_appointment",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "date": "2026-12-25",
                                    "time": "11:00",
                                    "price_list_id": 502,
                                },
                            }
                        )
                    ),
                ]
            )
        )
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent_extra)
        # Restore rec3 role so receptionist can test doctor 105 & price_list 502 validation
        admin_eng3 = create_engine(pg_t024_env["admin_url"], future=True)
        with admin_eng3.begin() as conn:
            conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
            conn.execute(text("UPDATE users SET role = 'receptionist' WHERE id = 103 AND tenant_id = 1"))
        admin_eng3.dispose()
        rec3_restored = await _load_user(factory, 103, 1)
        async with _http_client_for_user(factory, rec3_restored) as client_rec2:
            rc = (await client_rec2.post("/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001})).json()["data"]["id"]
            assert (
                await client_rec2.post(
                    f"/api/v1/ai/conversations/{rc}/send",
                    json={"text": "احجز مع دكتور 105", "client_request_id": "t024-inact-doc"},
                )
            ).status_code == 422
            assert (
                await client_rec2.post(
                    f"/api/v1/ai/conversations/{rc}/send",
                    json={"text": "احجز بقائمة 502", "client_request_id": "t024-inact-pl"},
                )
            ).status_code == 422
        async with _http_client_for_user(factory, asst4) as client_asst:
            # Cross-tenant patient conversation blocked 403/404 and assistant role blocked on booking
            assert (
                await client_asst.post("/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 2001})
            ).status_code in (403, 404)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t024_provenance_binding_unassigned_guard_provider_price_list_and_dst_fold_conflict(
    pg_t024_env, monkeypatch
):
    """Regressions for provenance binding, unassigned doctor guard, provider price_list block, and DST fold conflict."""
    from backend.utils.tenant_time import parse_clinic_appointment_datetime

    # 1. Conflicting aware instants across opposite DST folds (00:30Z vs 01:30Z in Europe/London)
    fold_parsed = parse_clinic_appointment_datetime(
        "2026-10-25T00:30:00Z", "2026-10-25T01:30:00Z", "Europe/London"
    )
    assert "conflicting_date_and_time" in fold_parsed.warnings
    assert fold_parsed.local_naive_dt is None

    engine = create_async_engine(pg_t024_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    admin_eng = create_engine(pg_t024_env["admin_url"], future=True)
    try:
        doc1 = await _load_user(factory, 101, 1)
        rec3 = await _load_user(factory, 103, 1)
        agent = AIAgent()
        agent.client = make_async_test_double(
            AsyncMock(
                side_effect=[
                    # A: Doctor 101 draft (binds doctor_id=101, clinic_timezone=Africa/Cairo)
                    _completion(
                        json.dumps(
                            {
                                "tool": "smart_book_appointment",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "date": "2026-12-28",
                                    "time": "15:00",
                                    "duration": 30,
                                },
                            }
                        )
                    ),
                    # B: Doctor 101 draft for timezone change probe
                    _completion(
                        json.dumps(
                            {
                                "tool": "smart_book_appointment",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "date": "2026-12-28",
                                    "time": "16:00",
                                    "duration": 30,
                                },
                            }
                        )
                    ),
                    # C: Receptionist draft with no doctor_id -> collecting (not confirmable)
                    _completion(
                        json.dumps(
                            {
                                "tool": "create_appointment",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "date": "2026-12-28",
                                    "time": "17:00",
                                    "duration": 30,
                                },
                            }
                        )
                    ),
                    # D: Provider tries to inject active non-default/default price_list_id -> 422
                    _completion(
                        json.dumps(
                            {
                                "tool": "create_appointment",
                                "parameters": {
                                    "patient_name": "Ahmed Visible",
                                    "date": "2026-12-28",
                                    "time": "18:00",
                                    "doctor_id": 101,
                                    "price_list_id": 501,
                                },
                            }
                        )
                    ),
                ]
            )
        )
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        # 2. Client cannot spoof clinic_timezone via PATCH, and role change doctor->receptionist blocks confirm
        async with _http_client_for_user(factory, doc1) as client_doc:
            c1 = (
                await client_doc.post("/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001})
            ).json()["data"]["id"]
            t1 = await client_doc.post(
                f"/api/v1/ai/conversations/{c1}/send",
                json={"text": "احجز 2026-12-28 15:00", "client_request_id": "t024-reg-role-1"},
            )
            assert t1.status_code == 200
            d1 = t1.json()["data"]["action_drafts"][0]
            assert d1["doctor_id"] == 101
            assert d1["clinic_timezone"] == "Africa/Cairo"
            assert d1["scheduled_at_local"] == "2026-12-28T15:00"

            spoof_patch = await client_doc.patch(
                f"/api/v1/ai/actions/{d1['action_id']}",
                json={"version": 1, "parameters": {"clinic_timezone": "Europe/London"}},
            )
            assert spoof_patch.status_code == 422

            t2 = await client_doc.post(
                f"/api/v1/ai/conversations/{c1}/send",
                json={"text": "احجز 2026-12-28 16:00", "client_request_id": "t024-reg-tz-1"},
            )
            assert t2.status_code == 200
            d2 = t2.json()["data"]["action_drafts"][0]

        with admin_eng.begin() as conn:
            conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
            conn.execute(text("UPDATE users SET role = 'receptionist' WHERE tenant_id = 1 AND id = 101"))
        try:
            demoted_101 = await _load_user(factory, 101, 1)
            async with _http_client_for_user(factory, demoted_101) as client_demoted:
                conf_role = await client_demoted.post(
                    f"/api/v1/ai/actions/{d1['action_id']}/confirm",
                    json={
                        "version": d1["version"],
                        "challenge": d1["confirmation_challenge"],
                        "idempotency_key": "t024-reg-role-conf",
                    },
                )
                assert conf_role.status_code == 422
        finally:
            with admin_eng.begin() as conn:
                conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
                conn.execute(text("UPDATE users SET role = 'doctor' WHERE tenant_id = 1 AND id = 101"))

        # 3. Clinic timezone change marks GET non-confirmable and blocks confirm with 409
        with admin_eng.begin() as conn:
            conn.execute(text("UPDATE tenants SET timezone = 'Europe/London' WHERE id = 1"))
        try:
            async with _http_client_for_user(factory, doc1) as client_doc:
                g2 = await client_doc.get(f"/api/v1/ai/actions/{d2['action_id']}")
                assert g2.status_code == 200
                assert g2.json()["data"]["confirmation_eligible"] is False
                assert "obsolete_clinic_timezone" in g2.json()["data"]["warnings"]
                conf_tz = await client_doc.post(
                    f"/api/v1/ai/actions/{d2['action_id']}/confirm",
                    json={
                        "version": d2["version"],
                        "challenge": d2["confirmation_challenge"],
                        "idempotency_key": "t024-reg-tz-conf",
                    },
                )
                assert conf_tz.status_code == 409
        finally:
            with admin_eng.begin() as conn:
                conn.execute(text("UPDATE tenants SET timezone = 'Africa/Cairo' WHERE id = 1"))

        # 4. Receptionist missing doctor_id stays collecting; manual unassigned route remains intact;
        #    provider price_list_id is rejected 422, while authenticated PATCH selection is allowed.
        async with _http_client_for_user(factory, rec3) as client_rec:
            c_rec = (
                await client_rec.post("/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001})
            ).json()["data"]["id"]
            t_unassigned = await client_rec.post(
                f"/api/v1/ai/conversations/{c_rec}/send",
                json={"text": "احجز 2026-12-28 17:00", "client_request_id": "t024-unassigned-1"},
            )
            assert t_unassigned.status_code == 200
            d_un = t_unassigned.json()["data"]["action_drafts"][0]
            assert d_un["state"] == "collecting"
            assert d_un["confirmation_eligible"] is False
            assert "doctor_id" in d_un["missing_fields"]

            # Authenticated PATCH adds doctor_id=101 + price_list_id=501 -> confirm succeeds
            p_rec = await client_rec.patch(
                f"/api/v1/ai/actions/{d_un['action_id']}",
                json={"version": 1, "parameters": {"doctor_id": 101, "price_list_id": 501}},
            )
            assert p_rec.status_code == 200
            d_patched = p_rec.json()["data"]
            assert d_patched["state"] == "ready"
            assert d_patched["confirmation_eligible"] is True
            assert d_patched["parameters"]["price_list_id"] == 501
            conf_patched = await client_rec.post(
                f"/api/v1/ai/actions/{d_patched['action_id']}/confirm",
                json={
                    "version": d_patched["version"],
                    "challenge": d_patched["confirmation_challenge"],
                    "idempotency_key": "t024-patched-pl-conf",
                },
            )
            assert conf_patched.status_code == 200
            assert conf_patched.json()["data"]["saved"] is True

            # Manual POST /api/v1/appointments with doctor_id=None preserves existing manual behavior
            manual_unassigned = await client_rec.post(
                "/api/v1/appointments",
                json={
                    "patient_id": 1001,
                    "date_time": "2026-12-28T18:00:00",
                    "doctor_id": None,
                    "duration_minutes": 30,
                },
            )
            assert manual_unassigned.status_code == 201

            # Provider-supplied price_list_id=501 is rejected with 422
            t_pl = await client_rec.post(
                f"/api/v1/ai/conversations/{c_rec}/send",
                json={"text": "احجز مع دكتور 101", "client_request_id": "t024-prov-pl-1"},
            )
            assert t_pl.status_code == 422
    finally:
        admin_eng.dispose()
        await engine.dispose()


@pytest.mark.asyncio
async def test_t024_legacy_and_conversation_registration_receipt_antecedent_and_replay_isolation(
    pg_t024_env, monkeypatch
):
    """Verify legacy/conversation registration receipt antecedent, replay non-overwrite, unrelated query isolation, and revocation/ambiguity."""
    engine = create_async_engine(pg_t024_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    admin_eng = create_engine(pg_t024_env["admin_url"], future=True)
    try:
        doc1 = await _load_user(factory, 101, 1)
        agent = AIAgent()
        agent.client = make_async_test_double(
            AsyncMock(
                side_effect=[
                    # 1. Legacy /ai/query follow-up pronoun after registration
                    _completion(
                        json.dumps(
                            {
                                "tool": "smart_book_appointment",
                                "parameters": {
                                    "patient_name": "",
                                    "date": "2026-12-29",
                                    "time": "10:00",
                                    "duration": 30,
                                },
                            }
                        )
                    ),
                    # 2. Unrelated general query in conversation with registration receipt
                    _completion(
                        json.dumps(
                            {
                                "tool": "get_appointments",
                                "parameters": {"date": "2026-12-29"},
                            }
                        )
                    ),
                ]
            )
        )
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        # Seed active_patient_id=1001 on legacy session, then register two patients sequentially
        state_manager.update_session(
            1, 101, {"active_patient_id": 1001, "active_patient_name": "Ahmed Visible"}
        )
        async with _http_client_for_user(factory, doc1) as client_doc:
            reg1_turn = await client_doc.post(
                "/api/v1/ai/query",
                json={
                    "text": "Register new patient Legacy One, phone 01581112233, age 31",
                    "idempotency_key": "t024-leg-reg-1",
                },
            )
            assert reg1_turn.status_code == 200
            d_reg1 = reg1_turn.json()["data"]["action_drafts"][0]
            c_reg1 = await client_doc.post(
                f"/api/v1/ai/actions/{d_reg1['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": d_reg1["confirmation_challenge"],
                    "idempotency_key": "t024-leg-reg-1-conf",
                },
            )
            assert c_reg1.status_code == 200
            pid1 = int(c_reg1.json()["data"]["target_entity_id"])
            assert pid1 != 1001

            reg2_turn = await client_doc.post(
                "/api/v1/ai/query",
                json={
                    "text": "Register new patient Legacy Two, phone 01581112244, age 32",
                    "idempotency_key": "t024-leg-reg-2",
                },
            )
            assert reg2_turn.status_code == 200
            d_reg2 = reg2_turn.json()["data"]["action_drafts"][0]
            c_reg2 = await client_doc.post(
                f"/api/v1/ai/actions/{d_reg2['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": d_reg2["confirmation_challenge"],
                    "idempotency_key": "t024-leg-reg-2-conf",
                },
            )
            assert c_reg2.status_code == 200
            pid2 = int(c_reg2.json()["data"]["target_entity_id"])
            assert pid2 != pid1

            # Replaying older confirm #1 must NOT overwrite active patient back to pid1
            replay_reg1 = await client_doc.post(
                f"/api/v1/ai/actions/{d_reg1['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": d_reg1["confirmation_challenge"],
                    "idempotency_key": "t024-leg-reg-1-conf",
                },
            )
            assert replay_reg1.status_code == 200
            assert replay_reg1.json()["data"]["replayed"] is True

            # Immediate pronoun booking on /ai/query binds to pid2 (latest fresh receipt)
            book_leg = await client_doc.post(
                "/api/v1/ai/query",
                json={
                    "text": "احجزله موعد يوم 2026-12-29 الساعة 10:00",
                    "idempotency_key": "t024-leg-book-1",
                },
            )
            assert book_leg.status_code == 200
            leg_draft = book_leg.json()["data"]["action_drafts"][0]
            assert leg_draft["patient_id"] == pid2
            assert leg_draft["confirmation_eligible"] is True

            # Conversation flow: unrelated general query NOT scoped to receipt; multi-reg pronoun asks clarification
            gen_c = (
                await client_doc.post("/api/v1/ai/conversations", json={"kind": "general"})
            ).json()["data"]["id"]
            cr1 = await client_doc.post(
                f"/api/v1/ai/conversations/{gen_c}/send",
                json={
                    "text": "Register new patient Conv One, phone 01581113344, age 28",
                    "client_request_id": "t024-conv-reg-1",
                },
            )
            cd1 = cr1.json()["data"]["action_drafts"][0]
            cc1 = await client_doc.post(
                f"/api/v1/ai/actions/{cd1['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": cd1["confirmation_challenge"],
                    "idempotency_key": "t024-conv-reg-1-conf",
                },
            )
            assert cc1.status_code == 200
            conv_pid1 = int(cc1.json()["data"]["target_entity_id"])

            unrelated = await client_doc.post(
                f"/api/v1/ai/conversations/{gen_c}/send",
                json={
                    "text": "ما هي مواعيد يوم 2026-12-29؟",
                    "client_request_id": "t024-conv-unrelated",
                },
            )
            assert unrelated.status_code == 200
            u_body = unrelated.json()["data"]
            assert u_body.get("patient_id") is None
            assert not any(
                r.get("kind") == "patient" and r.get("id") == conv_pid1
                for r in (u_body.get("source_refs") or [])
            )

            # Register a second patient in same general conversation -> "احجزله" must clarify (ambiguous)
            cr2 = await client_doc.post(
                f"/api/v1/ai/conversations/{gen_c}/send",
                json={
                    "text": "Register new patient Conv Two, phone 01581113355, age 29",
                    "client_request_id": "t024-conv-reg-2",
                },
            )
            cd2 = cr2.json()["data"]["action_drafts"][0]
            cc2 = await client_doc.post(
                f"/api/v1/ai/actions/{cd2['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": cd2["confirmation_challenge"],
                    "idempotency_key": "t024-conv-reg-2-conf",
                },
            )
            assert cc2.status_code == 200
            conv_pid2 = int(cc2.json()["data"]["target_entity_id"])

            ambig_pron = await client_doc.post(
                f"/api/v1/ai/conversations/{gen_c}/send",
                json={
                    "text": "احجزله موعد يوم 2026-12-29 الساعة 11:00",
                    "client_request_id": "t024-conv-ambig-pron",
                },
            )
            assert ambig_pron.status_code == 200
            assert ambig_pron.json()["data"]["outcome_type"] == "clarification"
            cand_ids = {c["id"] for c in ambig_pron.json()["data"]["clarification"]["candidates"]}
            assert {conv_pid1, conv_pid2}.issubset(cand_ids)

            # Revoke visibility of a single registered patient in a fresh conversation -> pronoun must clarify, 0 drafts
            gen_rev = (
                await client_doc.post("/api/v1/ai/conversations", json={"kind": "general"})
            ).json()["data"]["id"]
            cr_rev = await client_doc.post(
                f"/api/v1/ai/conversations/{gen_rev}/send",
                json={
                    "text": "Register new patient Synth Hidden Name, phone 01581114455, age 26",
                    "client_request_id": "t024-conv-reg-rev",
                },
            )
            cd_rev = cr_rev.json()["data"]["action_drafts"][0]
            cc_rev = await client_doc.post(
                f"/api/v1/ai/actions/{cd_rev['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": cd_rev["confirmation_challenge"],
                    "idempotency_key": "t024-conv-reg-rev-conf",
                },
            )
            assert cc_rev.status_code == 200
            rev_pid = int(cc_rev.json()["data"]["target_entity_id"])
            with admin_eng.begin() as conn:
                conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
                conn.execute(
                    text("UPDATE patients SET assigned_doctor_id = 102 WHERE tenant_id = 1 AND id = :pid"),
                    {"pid": rev_pid},
                )
            rev_pron = await client_doc.post(
                f"/api/v1/ai/conversations/{gen_rev}/send",
                json={
                    "text": "احجزله موعد يوم 2026-12-29 الساعة 12:00",
                    "client_request_id": "t024-conv-rev-pron",
                },
            )
            assert rev_pron.status_code == 200
            assert rev_pron.json()["data"]["outcome_type"] == "clarification"
            assert not rev_pron.json()["data"].get("action_drafts")
    finally:
        state_manager._sessions.clear()
        admin_eng.dispose()
        await engine.dispose()


@pytest.mark.asyncio
async def test_t024_patch_distinguishes_legitimate_edit_from_timezone_tamper_and_race_rollback(
    pg_t024_env, monkeypatch
):
    """Legitimate PATCH resolves missing doctor/time while tampering clinic_timezone returns 422,
    and a clinic timezone update committed while confirmation waits on the manual slot lock rolls back cleanly."""
    engine = create_async_engine(_to_asyncpg_url(pg_t024_env["restricted_async_url"]))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    admin_eng = create_engine(pg_t024_env["admin_url"], future=True)

    try:
        receptionist = await _load_user(factory, 103, 1)
        doctor = await _load_user(factory, 101, 1)

        # 1. Legitimate PATCH vs tampered clinic_timezone PATCH
        fake_collect = AsyncMock(
            return_value=_completion(
                json.dumps(
                    {
                        "tool": "create_appointment",
                        "parameters": {
                            "patient_name": "Ahmed Visible",
                            "date": "2026-12-30",
                            "time": "14:00",
                            "duration": 30,
                        },
                    }
                )
            )
        )
        agent = AIAgent()
        agent.client = make_async_test_double(fake_collect)
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        async with _http_client_for_user(factory, receptionist) as client_rec:
            conv = (
                await client_rec.post(
                    "/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001}
                )
            ).json()["data"]["id"]
            turn = await client_rec.post(
                f"/api/v1/ai/conversations/{conv}/send",
                json={
                    "text": "Book appointment on 2026-12-30 at 14:00",
                    "client_request_id": "t024-patch-collect-1",
                },
            )
            assert turn.status_code == 200, turn.text
            d1 = turn.json()["data"]["action_drafts"][0]
            assert d1["state"] == "collecting"
            assert "doctor_id" in d1["missing_fields"]
            assert d1["parameters"]["clinic_timezone"] == "Africa/Cairo"

            tamper = await client_rec.patch(
                f"/api/v1/ai/actions/{d1['action_id']}",
                json={
                    "version": d1["version"],
                    "parameters": {
                        "patient_name": "Ahmed Visible",
                        "date": "2026-12-30",
                        "time": "15:00",
                        "duration": 30,
                        "doctor_id": 101,
                        "clinic_timezone": "Europe/London",
                    },
                },
            )
            assert tamper.status_code == 422, tamper.text

            legit = await client_rec.patch(
                f"/api/v1/ai/actions/{d1['action_id']}",
                json={
                    "version": d1["version"],
                    "parameters": {
                        "patient_name": "Ahmed Visible",
                        "date": "2026-12-30",
                        "time": "15:00",
                        "duration": 30,
                        "doctor_id": 101,
                    },
                },
            )
            assert legit.status_code == 200, legit.text
            d2 = legit.json()["data"]
            assert d2["version"] == 2
            assert d2["state"] == "ready"
            assert d2["clinic_timezone"] == "Africa/Cairo"
            assert d2["scheduled_at_local"] == "2026-12-30T15:00"
            assert d2["confirmation_eligible"] is True

            conf_v2 = await client_rec.post(
                f"/api/v1/ai/actions/{d2['action_id']}/confirm",
                json={
                    "version": d2["version"],
                    "challenge": d2["confirmation_challenge"],
                    "idempotency_key": "t024-patch-collect-conf-v2",
                },
            )
            assert conf_v2.status_code == 200, conf_v2.text
            assert conf_v2.json()["data"]["saved"] is True

        # 2. Timezone change committing while confirm waits on appt_lock rolls back completely
        fake_ready = AsyncMock(
            return_value=_completion(
                json.dumps(
                    {
                        "tool": "create_appointment",
                        "parameters": {
                            "patient_name": "Ahmed Visible",
                            "date": "2026-12-31",
                            "time": "11:00",
                            "duration": 30,
                        },
                    }
                )
            )
        )
        agent.client = make_async_test_double(fake_ready)
        async with _http_client_for_user(factory, doctor) as client_doc:
            conv2 = (
                await client_doc.post(
                    "/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001}
                )
            ).json()["data"]["id"]
            turn2 = await client_doc.post(
                f"/api/v1/ai/conversations/{conv2}/send",
                json={
                    "text": "Book appointment on 2026-12-31 at 11:00",
                    "client_request_id": "t024-tz-race-draft-1",
                },
            )
            assert turn2.status_code == 200, turn2.text
            race_draft = turn2.json()["data"]["action_drafts"][0]
            assert race_draft["confirmation_eligible"] is True

            with admin_eng.begin() as conn:
                conn.execute(
                    text("SELECT pg_advisory_xact_lock(hashtextextended('appt_lock:1:101', 0))")
                )
                confirm_task = asyncio.create_task(
                    client_doc.post(
                        f"/api/v1/ai/actions/{race_draft['action_id']}/confirm",
                        json={
                            "version": race_draft["version"],
                            "challenge": race_draft["confirmation_challenge"],
                            "idempotency_key": "t024-tz-race-confirm-1",
                        },
                    )
                )
                with admin_eng.connect().execution_options(isolation_level="AUTOCOMMIT") as stats:
                    waiting = False
                    for _ in range(200):
                        waiting = bool(
                            stats.scalar(
                                text(
                                    "SELECT EXISTS (SELECT 1 FROM pg_stat_activity "
                                    "WHERE datname = current_database() AND wait_event = 'advisory' "
                                    "AND query LIKE '%pg_advisory_xact_lock(hashtextextended%')"
                                )
                            )
                        )
                        if waiting or confirm_task.done():
                            break
                        await asyncio.sleep(0.02)
                    assert waiting, "Expected confirm to wait on canonical manual appt_lock"
                conn.execute(text("UPDATE tenants SET timezone = 'Europe/London' WHERE id = 1"))

            race_resp = await asyncio.wait_for(confirm_task, timeout=10)
            assert race_resp.status_code == 409, race_resp.text

            # Verify full rollback: 0 appointments at 2026-12-31 11:00, 0 receipts for this action
            async with factory() as verify_db:
                await _bind_postgres_rls_context(verify_db, tenant_id=1, user_id=101)
                appt_cnt = await verify_db.scalar(
                    select(func.count(models.Appointment.id)).where(
                        models.Appointment.tenant_id == 1,
                        models.Appointment.doctor_id == 101,
                        models.Appointment.date_time == datetime(2026, 12, 31, 11, 0),
                    )
                )
                assert int(appt_cnt or 0) == 0
                exec_cnt = await verify_db.scalar(
                    select(func.count(models.AssistantExecution.id)).where(
                        models.AssistantExecution.action_id == race_draft["action_id"]
                    )
                )
                assert int(exec_cnt or 0) == 0
    finally:
        with admin_eng.begin() as conn:
            conn.execute(text("UPDATE tenants SET timezone = 'Africa/Cairo' WHERE id = 1"))
        state_manager._sessions.clear()
        admin_eng.dispose()
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "revocation",
    [
        "patient_reassignment",
        "doctor_deactivation",
        "actor_role_demotion",
        "doctor_visibility_mode_appointments_only",
    ],
)
async def test_t024_slot_lock_serializes_live_visibility_and_clinician_eligibility_rollback(
    pg_t024_env, monkeypatch, revocation
):
    """Authority, visibility, and clinician revocations winning during appt_lock wait roll back appointments, outbox events, and receipts."""
    engine = create_async_engine(_to_asyncpg_url(pg_t024_env["restricted_async_url"]))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    admin_eng = create_engine(pg_t024_env["admin_url"], future=True)

    try:
        actor_id = (
            101
            if revocation in ("patient_reassignment", "doctor_visibility_mode_appointments_only")
            else 103
        )
        actor = await _load_user(factory, actor_id, 1)
        target_date = "2027-01-04"
        target_time = "10:30"
        target_dt = datetime(2027, 1, 4, 10, 30)

        fake_provider = AsyncMock(
            return_value=_completion(
                json.dumps(
                    {
                        "tool": "create_appointment",
                        "parameters": {
                            "patient_name": "Ahmed Visible",
                            "date": target_date,
                            "time": target_time,
                            "duration": 30,
                            "doctor_id": 101,
                        },
                    }
                )
            )
        )
        agent = AIAgent()
        agent.client = make_async_test_double(fake_provider)
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        async with _http_client_for_user(factory, actor) as client:
            conv_id = (
                await client.post(
                    "/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001}
                )
            ).json()["data"]["id"]
            turn = await client.post(
                f"/api/v1/ai/conversations/{conv_id}/send",
                json={
                    "text": f"Book appointment on {target_date} at {target_time} with doctor 101",
                    "client_request_id": f"t024-lock-rev-draft-{revocation}",
                },
            )
            assert turn.status_code == 200, turn.text
            draft = turn.json()["data"]["action_drafts"][0]
            assert draft["confirmation_eligible"] is True
            assert draft["doctor_id"] == 101

            with admin_eng.begin() as conn:
                conn.execute(
                    text("SELECT pg_advisory_xact_lock(hashtextextended('appt_lock:1:101', 0))")
                )
                confirm_task = asyncio.create_task(
                    client.post(
                        f"/api/v1/ai/actions/{draft['action_id']}/confirm",
                        json={
                            "version": draft["version"],
                            "challenge": draft["confirmation_challenge"],
                            "idempotency_key": f"t024-lock-rev-confirm-{revocation}",
                        },
                    )
                )
                with admin_eng.connect().execution_options(isolation_level="AUTOCOMMIT") as stats:
                    waiting = False
                    for _ in range(200):
                        waiting = bool(
                            stats.scalar(
                                text(
                                    "SELECT EXISTS (SELECT 1 FROM pg_stat_activity "
                                    "WHERE datname = current_database() AND wait_event = 'advisory' "
                                    "AND query LIKE '%pg_advisory_xact_lock(hashtextextended%')"
                                )
                            )
                        )
                        if waiting or confirm_task.done():
                            break
                        await asyncio.sleep(0.02)
                    assert waiting, "Expected confirm to wait on canonical manual appt_lock"

                conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
                if revocation == "patient_reassignment":
                    conn.execute(
                        text(
                            "UPDATE patients SET assigned_doctor_id = 102 WHERE tenant_id = 1 AND id = 1001"
                        )
                    )
                    expected_status = 403
                elif revocation == "doctor_deactivation":
                    conn.execute(
                        text("UPDATE users SET is_active = false WHERE tenant_id = 1 AND id = 101")
                    )
                    expected_status = 422
                elif revocation == "actor_role_demotion":
                    conn.execute(
                        text("UPDATE users SET role = 'assistant' WHERE tenant_id = 1 AND id = 103")
                    )
                    expected_status = 403
                else:
                    conn.execute(
                        text(
                            "UPDATE users SET patient_visibility_mode = 'appointments_only' "
                            "WHERE tenant_id = 1 AND id = 101"
                        )
                    )
                    expected_status = 403

            resp = await asyncio.wait_for(confirm_task, timeout=10)
            assert resp.status_code == expected_status, resp.text

            async with factory() as verify_db:
                await _bind_postgres_rls_context(verify_db, tenant_id=1, user_id=actor_id)
                appt_cnt = await verify_db.scalar(
                    select(func.count(models.Appointment.id)).where(
                        models.Appointment.tenant_id == 1,
                        models.Appointment.doctor_id == 101,
                        models.Appointment.date_time == target_dt,
                    )
                )
                assert int(appt_cnt or 0) == 0

                outbox_cnt = await verify_db.scalar(
                    select(func.count(DomainEvent.id)).where(
                        DomainEvent.tenant_id == 1,
                        DomainEvent.event_type == "appointment.created",
                    )
                )
                assert int(outbox_cnt or 0) == 0

                exec_cnt = await verify_db.scalar(
                    select(func.count(models.AssistantExecution.id)).where(
                        models.AssistantExecution.action_id == draft["action_id"]
                    )
                )
                assert int(exec_cnt or 0) == 0

                draft_state = await verify_db.scalar(
                    select(models.AssistantActionDraft.state).where(
                        models.AssistantActionDraft.id == draft["draft_id"]
                    )
                )
                assert draft_state == "ready"
    finally:
        with admin_eng.begin() as conn:
            conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
            conn.execute(
                text(
                    "UPDATE users SET is_active = true, role = 'doctor', "
                    "patient_visibility_mode = 'all_assigned' WHERE tenant_id = 1 AND id = 101"
                )
            )
            conn.execute(
                text(
                    "UPDATE users SET is_active = true, role = 'receptionist' "
                    "WHERE tenant_id = 1 AND id = 103"
                )
            )
            conn.execute(
                text(
                    "UPDATE patients SET assigned_doctor_id = 101 WHERE tenant_id = 1 AND id = 1001"
                )
            )
        state_manager._sessions.clear()
        admin_eng.dispose()
        await engine.dispose()
