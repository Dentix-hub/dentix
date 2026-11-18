"""Live PostgreSQL 14 end-to-end tests for T023: Patient Registration Draft & Execution (Slice A05).

Covers:
1. Local extraction of user-stated patient identity fields (including Egyptian phones in ASCII and
   Arabic-Indic digits with separators/country codes) before any provider-bound sanitization,
   with zero provider dispatch and zero quota consumption even on incomplete/ambiguous inputs.
2. Missing and ambiguous/inconsistent age vs date_of_birth across Arabic and English, producing
   encrypted collecting drafts that require correction via PATCH or follow-up turn before confirmation.
3. Authorization-filtered duplicate/similar candidate hints on preview/turn responses, no silent
   merge for same-name/different-phone or different-name/same-phone, and exact duplicate rejection.
4. Reviewed T022 `create_patient` writer in `PRODUCTION_ACTION_WRITER_REGISTRY` using
   `PatientService.create_patient(..., commit=False)` in one root transaction with bounded receipt,
   concurrent double-click & concurrent two-draft deduplication, fresh-connection replay with live
   patient visibility, rollback atomicity, and zero PII leakage in logs/receipts.
5. RBAC enforcement, `assigned_doctor_id` and `default_price_list_id` tenant/role/active validation,
   T021 text confirmation no-write preservation, and manual `POST /api/v1/patients` parity.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import uuid
from contextlib import asynccontextmanager, contextmanager
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import AsyncIterator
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

from backend import models
from backend.ai.agent.core import AIAgent
from backend.ai.agent.intent_detector import get_intent_detector
from backend.ai.agent.state_manager import state_manager
from backend.core.tenancy import get_current_tenant_id
from backend.database import get_async_db
from backend.main import app
from backend.models.ai_accounting import AIQuotaWindow, AIReservation
from backend.models.ai_audit import AILog
from backend.models.assistant import (
    AssistantActionDraft,
    AssistantExecution,
    AssistantMessage,
    AssistantRequestRun,
)
from backend.routers.auth.dependencies import get_current_user
from backend.scripts import preflight_migrations
from backend.services.assistant_action_executor import (
    PRODUCTION_ACTION_WRITER_REGISTRY,
    SUPPLIER_COMPOSABILITY_INVENTORY,
    ActionExecutor,
)
from backend.services.assistant_conversations_service import _bind_postgres_rls_context
from backend.services.assistant_storage import store_assistant_message
from backend.services.patient_service import _calculate_age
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
    db_name = f"dentix_t023_{uuid.uuid4().hex[:10]}"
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
    role_name = "dentix_t023_restricted"
    role_pw = "dentix_t023_pw"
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
def pg_t023_env():
    base_url = _resolve_pg_base_url()
    if base_url is None:
        pytest.skip("PostgreSQL URL not configured for live T023 tests.")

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
                ai_daily_limit=30,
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
                        name="T023 Clinic One",
                        is_active=True,
                        plan_id=1,
                        plan="professional",
                        subscription_status="active",
                    ),
                    models.Tenant(
                        id=2,
                        name="T023 Clinic Two",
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
                        username="doc1_t023",
                        email="doc1@t023.test",
                        hashed_password="x",
                        full_name="Doc One",
                        role="doctor",
                        patient_visibility_mode="all_assigned",
                        is_active=True,
                    ),
                    models.User(
                        id=102,
                        tenant_id=1,
                        username="admin2_t023",
                        email="admin2@t023.test",
                        hashed_password="x",
                        full_name="Admin Two",
                        role="admin",
                        is_active=True,
                    ),
                    models.User(
                        id=103,
                        tenant_id=1,
                        username="rec3_t023",
                        email="rec3@t023.test",
                        hashed_password="x",
                        full_name="Rec Three",
                        role="receptionist",
                        is_active=True,
                    ),
                    models.User(
                        id=104,
                        tenant_id=1,
                        username="acc4_t023",
                        email="acc4@t023.test",
                        hashed_password="x",
                        full_name="Acc Four",
                        role="accountant",
                        is_active=True,
                    ),
                    models.User(
                        id=105,
                        tenant_id=1,
                        username="asst5_t023",
                        email="asst5@t023.test",
                        hashed_password="x",
                        full_name="Asst Five",
                        role="assistant",
                        is_active=True,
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
                        username="doc_c2_t023",
                        email="doc_c2@t023.test",
                        hashed_password="x",
                        full_name="Doc Clinic Two",
                        role="doctor",
                        patient_visibility_mode="all_assigned",
                        is_active=True,
                    ),
                    models.PriceList(
                        id=601,
                        tenant_id=2,
                        name="Clinic Two Cash",
                        type="cash",
                        is_default=True,
                        is_active=True,
                    ),
                ]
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
def _t023_env(monkeypatch, tmp_path, pg_t023_env):
    state_manager._sessions.clear()
    enc_key = Fernet.generate_key().decode()
    monkeypatch.setenv("ENCRYPTION_KEY", enc_key)
    monkeypatch.setenv("PATIENT_SEARCH_HMAC_KEY", "t023-synthetic-hmac-key-for-blind-index")
    monkeypatch.delenv("ENCRYPTION_PREVIOUS_KEYS", raising=False)
    monkeypatch.setenv("SUBSCRIPTION_ENFORCEMENT_MODE", "enforce")
    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")
    monkeypatch.setenv("AI_READ_ONLY", "false")
    monkeypatch.setenv("AI_GLOBAL_DISABLE", "false")
    configure_synthetic_provider_env(monkeypatch, tmp_path)

    sys_pg_engine = create_engine(pg_t023_env["admin_url"], future=True)
    sys_pg_async_engine = create_async_engine(pg_t023_env["admin_async_url"], future=True)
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
                "ai_reservations, ai_quota_windows, ai_logs, appointments, treatments, payments, patients "
                "RESTART IDENTITY CASCADE"
            )
        )
        session = Session(bind=conn)
        conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
        session.add_all(
            [
                models.Patient(
                    id=1001,
                    tenant_id=1,
                    name="أحمد محمود علي",
                    name_search_normalized=normalize_patient_name_for_search("أحمد محمود علي"),
                    phone="01011111111",
                    phone_search_hash=patient_phone_search_hash("01011111111"),
                    age=32,
                    assigned_doctor_id=101,
                    is_deleted=False,
                ),
                models.Patient(
                    id=1002,
                    tenant_id=1,
                    name="عمر سري خاص",
                    name_search_normalized=normalize_patient_name_for_search("عمر سري خاص"),
                    phone="01033333333",
                    phone_search_hash=patient_phone_search_hash("01033333333"),
                    age=40,
                    assigned_doctor_id=102,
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
                name="أحمد محمود علي",
                name_search_normalized=normalize_patient_name_for_search("أحمد محمود علي"),
                phone="01011111111",
                phone_search_hash=patient_phone_search_hash("01011111111"),
                age=35,
                assigned_doctor_id=201,
                is_deleted=False,
            )
        )
        session.flush()
        conn.execute(text("SELECT setval('patients_id_seq', 3000, true)"))
        session.commit()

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
        return (await s.execute(select(models.User).where(models.User.id == user_id))).scalars().one()


@asynccontextmanager
async def _http_client_for_user(
    factory: async_sessionmaker[AsyncSession],
    user: models.User,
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
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
            headers={"Authorization": "Bearer synthetic-t023-token"},
        ) as client:
            yield client
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_t023_phone_extraction_before_sanitization_and_zero_provider_dispatch(
    pg_t023_env, monkeypatch
):
    """Verify phone formats (ASCII, Arabic-Indic, separators, +20/0020) are extracted locally with 0 LLM calls."""
    assert PRODUCTION_ACTION_WRITER_REGISTRY.list_registered_tools() == ("create_patient",)
    assert SUPPLIER_COMPOSABILITY_INVENTORY["create_patient"].supports_commit_false is True
    assert SUPPLIER_COMPOSABILITY_INVENTORY["create_patient"].has_internal_commit is False

    detector = get_intent_detector()
    phone_cases = [
        ("سجل مريض جديد اسمه رامي نبيل تليفونه 010-1234-5678 وعمره 31 سنة", "01012345678"),
        ("سجل مريض جديد اسمه رامي نبيل تليفونه 012 345 67890 وعمره 31 سنة", "01234567890"),
        ("سجل مريض جديد اسمه رامي نبيل تليفونه +20 11 2233 4455 وعمره 31 سنة", "+201122334455"),
        ("سجل مريض جديد اسمه رامي نبيل تليفونه +٢٠-١٠-٩٨٧٦-٥٤٣٢ وعمره ٣١ سنة", "+201098765432"),
        ("سجل مريض جديد اسمه رامي نبيل تليفونه ٠٠٢٠ ١٥ ٥٥٦٦ ٧٧٨٨ وعمره ٣١ سنة", "00201555667788"),
        ("Register new patient Kareem Adel, phone (010) 4455-6677, age 29", "01044556677"),
    ]
    for raw_text, expected_phone in phone_cases:
        det = detector.detect(raw_text)
        assert det is not None and det.intent == "patient_registration", raw_text
        assert det.skip_llm is True
        assert det.extracted_data.get("phone") == expected_phone, (raw_text, det.extracted_data)

    engine = create_async_engine(pg_t023_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        rec = await _load_user(factory, 103, 1)
        provider_spy = AsyncMock(side_effect=AssertionError("Provider must never be called for patient intake"))
        agent = AIAgent()
        agent.client = make_async_test_double(provider_spy)
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        async with _http_client_for_user(factory, rec) as client:
            # 1. Incomplete intake with NO name, phone, or age -> 0 provider calls, no invented name ("جديد")
            conv_res = await client.post("/api/v1/ai/conversations", json={"kind": "general"})
            assert conv_res.status_code == 201
            cid = conv_res.json()["data"]["id"]

            bare_turn = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={"text": "سجل مريض جديد", "client_request_id": "t023-bare-1"},
            )
            assert bare_turn.status_code == 200, bare_turn.text
            b_data = bare_turn.json()["data"]
            assert b_data["outcome_type"] == "action_draft"
            assert len(b_data["action_drafts"]) == 1
            b_draft = b_data["action_drafts"][0]
            assert b_draft["state"] == "collecting"
            assert b_draft["confirmation_eligible"] is False
            assert b_draft["confirmation_challenge"] is None
            assert b_draft["parameters"].get("patient_name") is None
            assert b_draft["parameters"].get("phone") is None
            assert b_draft["parameters"].get("age") is None
            assert b_draft["parameters"].get("gender") is None
            assert set(b_draft["missing_fields"]) == {"patient_name", "phone", "age"}
            assert provider_spy.await_count == 0

            # 2. Direct /api/v1/ai/query with Arabic-Indic separated phone & female phrasing (no invented gender)
            q_res = await client.post(
                "/api/v1/ai/query",
                json={
                    "text": "سجل مريضة جديدة اسمها سارة نبيل رقم الهاتف +٢٠ ١١ ٣٤٥٦ ٧٨٩٠ العمر ٢٨ سنة",
                    "idempotency_key": "t023-q-phone-1",
                },
            )
            assert q_res.status_code == 200, q_res.text
            q_body = q_res.json()
            assert q_body["success"] is True
            q_draft = q_body["data"]["action_drafts"][0]
            assert q_draft["state"] == "ready"
            assert q_draft["parameters"]["patient_name"] == "سارة نبيل"
            assert q_draft["parameters"]["phone"] == "+201134567890"
            assert q_draft["parameters"]["age"] == 28
            assert q_draft["parameters"].get("gender") is None
            assert q_draft["confirmation_eligible"] is True
            assert provider_spy.await_count == 0

        sync_engine = create_engine(pg_t023_env["admin_url"], future=True)
        with Session(sync_engine) as s:
            assert s.scalar(select(func.count(AIReservation.id))) == 0
            assert s.scalar(select(func.count(AIQuotaWindow.id))) == 0
        sync_engine.dispose()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t023_missing_ambiguous_inconsistent_age_dob_and_followup_patch_recovery(
    pg_t023_env, monkeypatch
):
    """Verify year-only DOB, conflicting age/DOB, and range ages stay collecting until corrected via turn or PATCH."""
    engine = create_async_engine(pg_t023_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        doc1 = await _load_user(factory, 101, 1)
        provider_spy = AsyncMock(side_effect=AssertionError("No provider call allowed"))
        agent = AIAgent()
        agent.client = make_async_test_double(provider_spy)
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        async with _http_client_for_user(factory, doc1) as client:
            conv_res = await client.post("/api/v1/ai/conversations", json={"kind": "general"})
            cid = conv_res.json()["data"]["id"]

            # 1. Year-only DOB ("مواليد 1990") -> must stay collecting with ambiguous_age_or_dob warning
            t1 = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": "سجل مريض جديد اسمه طارق فؤاد حسن تليفونه 01055556666 مواليد 1990",
                    "client_request_id": "t023-ambig-dob-1",
                },
            )
            assert t1.status_code == 200, t1.text
            d1 = t1.json()["data"]["action_drafts"][0]
            assert d1["state"] == "collecting"
            assert d1["confirmation_eligible"] is False
            assert d1["confirmation_challenge"] is None
            assert d1["parameters"]["patient_name"] == "طارق فؤاد حسن"
            assert d1["parameters"]["phone"] == "01055556666"
            assert d1["parameters"].get("age") is None
            assert d1["parameters"].get("date_of_birth") is None
            assert "age" in d1["missing_fields"]
            assert "ambiguous_age_or_dob" in d1["warnings"]

            # Follow-up in same conversation with exact YYYY-MM-DD DOB -> supersedes v1 and becomes ready v2
            t2 = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": "تاريخ ميلاده 1990-05-15",
                    "client_request_id": "t023-ambig-dob-2",
                },
            )
            assert t2.status_code == 200, t2.text
            d2 = t2.json()["data"]["action_drafts"][0]
            assert d2["action_id"] == d1["action_id"]
            assert d2["version"] == 2
            assert d2["state"] == "ready"
            assert d2["confirmation_eligible"] is True
            assert d2["confirmation_challenge"]
            expected_age = _calculate_age(date(1990, 5, 15))
            assert d2["parameters"]["date_of_birth"] == "1990-05-15"
            assert d2["parameters"]["age"] == expected_age
            assert d2["missing_fields"] == []

            # Confirm v2 -> creates patient with exact date_of_birth and date_of_birth_precision="exact"
            c_res = await client.post(
                f"/api/v1/ai/actions/{d2['action_id']}/confirm",
                json={
                    "version": 2,
                    "challenge": d2["confirmation_challenge"],
                    "idempotency_key": "t023-confirm-dob-exact",
                },
            )
            assert c_res.status_code == 200, c_res.text
            c_data = c_res.json()["data"]
            assert c_data["saved"] is True
            assert c_data["executed"] is True
            assert c_data["target_entity_type"] == "patient"
            assert c_data["outcome_code"] == "patient_created"
            created_pid = int(c_data["target_entity_id"])

            p_get = await client.get(f"/api/v1/patients/{created_pid}")
            assert p_get.status_code == 200, p_get.text
            p_json = p_get.json()["data"]
            assert p_json["name"] == "طارق فؤاد حسن"
            assert p_json["phone"] == "01055556666"
            assert p_json["date_of_birth"] == "1990-05-15"
            assert p_json["date_of_birth_precision"] == "exact"
            assert p_json["age"] == expected_age

            # 2. Conflicting age and DOB in English -> stays collecting, then fixed via PATCH
            conv2 = await client.post("/api/v1/ai/conversations", json={"kind": "general"})
            cid2 = conv2.json()["data"]["id"]
            t3 = await client.post(
                f"/api/v1/ai/conversations/{cid2}/send",
                json={
                    "text": "Register new patient Nadia Hassan, phone 01144445555, age 25, dob 1980-01-01",
                    "client_request_id": "t023-conflict-age-dob",
                },
            )
            assert t3.status_code == 200, t3.text
            d3 = t3.json()["data"]["action_drafts"][0]
            assert d3["state"] == "collecting"
            assert d3["confirmation_eligible"] is False
            assert "inconsistent_age_and_dob" in d3["warnings"]
            assert "age" in d3["missing_fields"]

            # Attempting to PATCH conflicting age & date_of_birth fails closed with 422
            bad_patch = await client.patch(
                f"/api/v1/ai/actions/{d3['action_id']}",
                json={
                    "version": 1,
                    "parameters": {"age": 25, "date_of_birth": "1980-01-01"},
                },
            )
            assert bad_patch.status_code == 422

            # PATCH with valid reported age (no DOB) transitions draft to ready
            good_patch = await client.patch(
                f"/api/v1/ai/actions/{d3['action_id']}",
                json={"version": 1, "parameters": {"age": 36}},
            )
            assert good_patch.status_code == 200, good_patch.text
            d3_ready = good_patch.json()["data"]
            assert d3_ready["state"] == "ready"
            assert d3_ready["version"] == 2
            assert d3_ready["parameters"]["age"] == 36
            assert d3_ready["confirmation_eligible"] is True

            # 3. Ambiguous age range ("عمره 25 أو 30 سنة") -> stays collecting
            conv3 = await client.post("/api/v1/ai/conversations", json={"kind": "general"})
            cid3 = conv3.json()["data"]["id"]
            t4 = await client.post(
                f"/api/v1/ai/conversations/{cid3}/send",
                json={
                    "text": "سجل مريض جديد اسمه وليد سمير رقم 01277778888 عمره 25 أو 30 سنة",
                    "client_request_id": "t023-range-age",
                },
            )
            assert t4.status_code == 200
            d4 = t4.json()["data"]["action_drafts"][0]
            assert d4["state"] == "collecting"
            assert "ambiguous_age_or_dob" in d4["warnings"]
            assert provider_spy.await_count == 0
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t023_duplicate_candidates_visibility_filtering_and_no_silent_merge(
    pg_t023_env, monkeypatch
):
    """Verify duplicate candidate visibility filtering, exact duplicate 409 block, and no silent merge on partial match."""
    engine = create_async_engine(pg_t023_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        doc1 = await _load_user(factory, 101, 1)
        provider_spy = AsyncMock(side_effect=AssertionError("No provider call allowed"))
        agent = AIAgent()
        agent.client = make_async_test_double(provider_spy)
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        async with _http_client_for_user(factory, doc1) as client:
            # 1. Patient 1002 ("عمر سري خاص", "01033333333") belongs to doc 102 (invisible to doc1).
            # Preview MUST NOT leak Patient 1002 in duplicate_candidates or warnings!
            conv_hidden = await client.post("/api/v1/ai/conversations", json={"kind": "general"})
            cid_h = conv_hidden.json()["data"]["id"]
            turn_h = await client.post(
                f"/api/v1/ai/conversations/{cid_h}/send",
                json={
                    "text": "سجل مريض جديد اسمه عمر سري خاص رقم 01033333333 عمره 40 سنة",
                    "client_request_id": "t023-hidden-dup-preview",
                },
            )
            assert turn_h.status_code == 200
            draft_h = turn_h.json()["data"]["action_drafts"][0]
            assert draft_h["duplicate_candidates"] == []
            assert "1002" not in json.dumps(turn_h.json(), ensure_ascii=False)
            # Confirming still fails closed with 409 (tenant-wide exact duplicate) without leaking 1002's ID
            conf_h = await client.post(
                f"/api/v1/ai/actions/{draft_h['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": draft_h["confirmation_challenge"],
                    "idempotency_key": "t023-hidden-dup-confirm",
                },
            )
            assert conf_h.status_code == 409
            assert "1002" not in conf_h.text

            # 2. Visible exact duplicate of Patient 1001 ("أحمد محمود علي", "01011111111") with normalized Arabic/phone
            conv_dup = await client.post("/api/v1/ai/conversations", json={"kind": "general"})
            cid_dup = conv_dup.json()["data"]["id"]
            turn_dup = await client.post(
                f"/api/v1/ai/conversations/{cid_dup}/send",
                json={
                    "text": "سجل مريض جديد اسمه احمد محمود على رقم +20 10 1111 1111 عمره 32 سنة",
                    "client_request_id": "t023-visible-dup-preview",
                },
            )
            assert turn_dup.status_code == 200
            draft_dup = turn_dup.json()["data"]["action_drafts"][0]
            assert "duplicate_patient_exists" in draft_dup["warnings"]
            assert any(
                c["id"] == 1001 and c["match_type"] == "exact_name_and_phone"
                for c in draft_dup["duplicate_candidates"]
            )
            conf_dup = await client.post(
                f"/api/v1/ai/actions/{draft_dup['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": draft_dup["confirmation_challenge"],
                    "idempotency_key": "t023-visible-dup-confirm",
                },
            )
            assert conf_dup.status_code == 409

            # 3. Same name ("أحمد محمود علي") with DIFFERENT phone ("01099990000") -> allowed, no silent merge
            conv_sim = await client.post("/api/v1/ai/conversations", json={"kind": "general"})
            cid_sim = conv_sim.json()["data"]["id"]
            turn_sim = await client.post(
                f"/api/v1/ai/conversations/{cid_sim}/send",
                json={
                    "text": "سجل مريض جديد اسمه أحمد محمود علي رقم 01099990000 عمره 27 سنة",
                    "client_request_id": "t023-sim-name-preview",
                },
            )
            assert turn_sim.status_code == 200
            draft_sim = turn_sim.json()["data"]["action_drafts"][0]
            assert any(
                c["id"] == 1001 and c["match_type"] == "similar_name"
                for c in draft_sim["duplicate_candidates"]
            )
            conf_sim = await client.post(
                f"/api/v1/ai/actions/{draft_sim['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": draft_sim["confirmation_challenge"],
                    "idempotency_key": "t023-sim-name-confirm",
                },
            )
            assert conf_sim.status_code == 200, conf_sim.text
            new_pid_sim = int(conf_sim.json()["data"]["target_entity_id"])
            assert new_pid_sim != 1001

            # 4. Different name ("يوسف محمود علي") with SAME phone ("01011111111") -> allowed, no silent merge
            conv_ph = await client.post("/api/v1/ai/conversations", json={"kind": "general"})
            cid_ph = conv_ph.json()["data"]["id"]
            turn_ph = await client.post(
                f"/api/v1/ai/conversations/{cid_ph}/send",
                json={
                    "text": "سجل مريض جديد اسمه يوسف محمود علي رقم 01011111111 عمره 19 سنة",
                    "client_request_id": "t023-shared-phone-preview",
                },
            )
            assert turn_ph.status_code == 200
            draft_ph = turn_ph.json()["data"]["action_drafts"][0]
            assert any(
                c["id"] == 1001 and c["match_type"] == "shared_phone"
                for c in draft_ph["duplicate_candidates"]
            )
            conf_ph = await client.post(
                f"/api/v1/ai/actions/{draft_ph['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": draft_ph["confirmation_challenge"],
                    "idempotency_key": "t023-shared-phone-confirm",
                },
            )
            assert conf_ph.status_code == 200, conf_ph.text
            new_pid_ph = int(conf_ph.json()["data"]["target_entity_id"])
            assert new_pid_ph not in (1001, new_pid_sim)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t023_atomic_execution_concurrent_confirm_replay_visibility_and_zero_pii_leak(
    pg_t023_env, monkeypatch, caplog
):
    """Verify T021 text no-write, concurrent double-click & two-draft locking, replay visibility, and 0 PII in logs/receipts."""
    engine = create_async_engine(pg_t023_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    caplog.set_level(logging.INFO)
    try:
        doc1 = await _load_user(factory, 101, 1)
        provider_spy = AsyncMock(side_effect=AssertionError("No provider call allowed"))
        agent = AIAgent()
        agent.client = make_async_test_double(provider_spy)
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        secret_name = "فريدة عبد الرحمن الشاذلي"
        secret_phone = "+201066778899"

        async with _http_client_for_user(factory, doc1) as client:
            # Issue Draft A in Conversation A
            conv_a = await client.post("/api/v1/ai/conversations", json={"kind": "general"})
            cid_a = conv_a.json()["data"]["id"]
            turn_a = await client.post(
                f"/api/v1/ai/conversations/{cid_a}/send",
                json={
                    "text": f"سجل مريضة جديدة اسمها {secret_name} تليفونها +٢٠ ١٠ ٦٦٧٧ ٨٨٩٩ وعمرها ٢٩ سنة أنثى",
                    "client_request_id": "t023-conc-draft-a",
                },
            )
            assert turn_a.status_code == 200
            draft_a = turn_a.json()["data"]["action_drafts"][0]
            assert draft_a["state"] == "ready"
            assert draft_a["parameters"]["phone"] == secret_phone
            assert draft_a["parameters"]["gender"] == "female"

            # T021 text confirmation ("نعم") MUST NOT execute the writer or create a patient!
            text_conf = await client.post(
                f"/api/v1/ai/conversations/{cid_a}/send",
                json={"text": "نعم", "client_request_id": "t023-text-yes-no-write"},
            )
            assert text_conf.status_code == 200
            assert text_conf.json()["data"]["data"]["saved"] is False

            # Issue Draft B in Conversation B for the EXACT same patient identity
            conv_b = await client.post("/api/v1/ai/conversations", json={"kind": "general"})
            cid_b = conv_b.json()["data"]["id"]
            turn_b = await client.post(
                f"/api/v1/ai/conversations/{cid_b}/send",
                json={
                    "text": f"سجل مريض جديد اسمه {secret_name} رقم 01066778899 عمره 29 سنة",
                    "client_request_id": "t023-conc-draft-b",
                },
            )
            assert turn_b.status_code == 200
            draft_b = turn_b.json()["data"]["action_drafts"][0]
            assert draft_b["state"] == "ready"

            # 1. Fire two concurrent confirms on Draft A (same idempotency key) AND one concurrent confirm on Draft B
            res_a1, res_a2, res_b = await asyncio.gather(
                client.post(
                    f"/api/v1/ai/actions/{draft_a['action_id']}/confirm",
                    json={
                        "version": 1,
                        "challenge": draft_a["confirmation_challenge"],
                        "idempotency_key": "t023-idem-a-click",
                    },
                ),
                client.post(
                    f"/api/v1/ai/actions/{draft_a['action_id']}/confirm",
                    json={
                        "version": 1,
                        "challenge": draft_a["confirmation_challenge"],
                        "idempotency_key": "t023-idem-a-click",
                    },
                ),
                client.post(
                    f"/api/v1/ai/actions/{draft_b['action_id']}/confirm",
                    json={
                        "version": 1,
                        "challenge": draft_b["confirmation_challenge"],
                        "idempotency_key": "t023-idem-b-click",
                    },
                ),
            )

            # Exactly one of Draft A or Draft B wins and creates the patient; the other draft gets 409 duplicate!
            assert {res_a1.status_code, res_b.status_code} == {200, 409} or (
                res_a1.status_code == 200 and res_a2.status_code == 200 and res_b.status_code == 409
            )
            winner_res = res_a1 if res_a1.status_code == 200 else (res_a2 if res_a2.status_code == 200 else res_b)
            winner_draft = draft_a if winner_res in (res_a1, res_a2) else draft_b
            winner_key = "t023-idem-a-click" if winner_draft is draft_a else "t023-idem-b-click"
            winner_data = winner_res.json()["data"]
            assert winner_data["saved"] is True
            assert winner_data["executed"] is True
            assert winner_data["outcome_code"] == "patient_created"
            created_pid = int(winner_data["target_entity_id"])

            # 2. Fresh-session replay with same idempotency_key returns the exact same bounded receipt
            replay_res = await client.post(
                f"/api/v1/ai/actions/{winner_draft['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": winner_draft["confirmation_challenge"],
                    "idempotency_key": winner_key,
                },
            )
            assert replay_res.status_code == 200
            r_data = replay_res.json()["data"]
            assert r_data["replayed"] is True
            assert r_data["execution_id"] == winner_data["execution_id"]
            assert r_data["target_entity_id"] == str(created_pid)

            # 3. Receipt lookup returns bounded metadata without raw PII
            async with factory() as s:
                exec_svc = ActionExecutor(s, doc1, tenant_id=1)
                receipt = await exec_svc.get_execution_receipt(idempotency_key=winner_key)
                rec_json_str = json.dumps(receipt.model_dump(mode="json"), ensure_ascii=False)
                assert secret_name not in rec_json_str
                assert secret_phone not in rec_json_str
                assert "01066778899" not in rec_json_str
                assert receipt.target_entity_type == "patient"
                assert receipt.target_entity_id == str(created_pid)
                assert receipt.outcome_code == "patient_created"

            # 4. Authorized GET /api/v1/patients/{created_pid} preserves the supplied phone
            pat_get = await client.get(f"/api/v1/patients/{created_pid}")
            assert pat_get.status_code == 200
            assert pat_get.json()["data"]["name"] == secret_name
            assert pat_get.json()["data"]["phone"] == secret_phone or pat_get.json()["data"]["phone"] == "01066778899"
            assert pat_get.json()["data"]["assigned_doctor_id"] == 101

        # 5. Reassign patient to doc 102 -> doc1 loses visibility; replay & receipt lookup must fail closed (403)
        sync_engine = create_engine(pg_t023_env["admin_url"], future=True)
        with Session(sync_engine) as s:
            s.execute(text("SET LOCAL rls.tenant_id = '1'"))
            norm_n = normalize_patient_name_for_search(secret_name)
            matched_patients = (
                s.execute(
                    select(models.Patient).where(
                        models.Patient.tenant_id == 1,
                        models.Patient.name_search_normalized == norm_n,
                    )
                )
                .scalars()
                .all()
            )
            assert len(matched_patients) == 1
            exec_rows = s.execute(select(AssistantExecution)).scalars().all()
            assert len(exec_rows) == 1
            assert exec_rows[0].state == "succeeded"

            # Check zero PII leak in AssistantExecution, AssistantRequestRun, AILog, and Python logs
            for erow in exec_rows:
                raw_e = json.dumps(
                    {
                        "target_entity_type": erow.target_entity_type,
                        "target_entity_id": erow.target_entity_id,
                        "outcome_code": erow.outcome_code,
                        "safe_error_code": erow.safe_error_code,
                    },
                    ensure_ascii=False,
                )
                assert secret_name not in raw_e
                assert "01066778899" not in raw_e

            for rrow in s.execute(select(AssistantRequestRun)).scalars().all():
                raw_r = json.dumps(rrow.execution_receipt_refs or {}, ensure_ascii=False)
                assert secret_name not in raw_r
                assert "01066778899" not in raw_r
                assert winner_draft["confirmation_challenge"] not in raw_r

            for lrow in s.execute(select(AILog)).scalars().all():
                assert lrow.input_text is None
                assert lrow.output_text is None
                assert lrow.tool_params is None
                assert lrow.tool_result is None
                assert lrow.error_details is None

            for log_rec in caplog.records:
                msg = log_rec.getMessage()
                assert secret_name not in msg
                assert "01066778899" not in msg
                assert winner_draft["confirmation_challenge"] not in msg

            # Reassign created patient to doc 102
            matched_patients[0].assigned_doctor_id = 102
            s.commit()
        sync_engine.dispose()

        async with _http_client_for_user(factory, doc1) as client:
            denied_replay = await client.post(
                f"/api/v1/ai/actions/{winner_draft['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": winner_draft["confirmation_challenge"],
                    "idempotency_key": winner_key,
                },
            )
            assert denied_replay.status_code == 403

            async with factory() as s:
                exec_svc = ActionExecutor(s, doc1, tenant_id=1)
                with pytest.raises(HTTPException) as exc_info:
                    await exec_svc.get_execution_receipt(idempotency_key=winner_key)
                assert exc_info.value.status_code == 403

            denied_draft_get = await client.get(f"/api/v1/ai/actions/{winner_draft['action_id']}")
            assert denied_draft_get.status_code == 403
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t023_rbac_fk_validation_crypto_fail_closed_and_manual_route_parity(
    pg_t023_env, monkeypatch
):
    """Verify RBAC denials, assigned_doctor_id & default_price_list_id validation, crypto 503, and manual POST parity."""
    engine = create_async_engine(pg_t023_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        doc1 = await _load_user(factory, 101, 1)
        admin2 = await _load_user(factory, 102, 1)
        rec3 = await _load_user(factory, 103, 1)
        acc4 = await _load_user(factory, 104, 1)
        asst5 = await _load_user(factory, 105, 1)

        # 1. Accountant (104) and Assistant (105) cannot issue or confirm create_patient drafts
        for unauthorized_user in (acc4, asst5):
            async with _http_client_for_user(factory, unauthorized_user) as unauth_client:
                conv_u = await unauth_client.post("/api/v1/ai/conversations", json={"kind": "general"})
                if conv_u.status_code == 201:
                    cid_u = conv_u.json()["data"]["id"]
                    send_u = await unauth_client.post(
                        f"/api/v1/ai/conversations/{cid_u}/send",
                        json={"text": "سجل مريض جديد اسمه سامي كمال رقم 01077889900 عمره 40 سنة"},
                    )
                    assert send_u.status_code == 403
                q_u = await unauth_client.post(
                    "/api/v1/ai/query",
                    json={"text": "سجل مريض جديد اسمه سامي كمال رقم 01077889900 عمره 40 سنة"},
                )
                assert q_u.status_code in (200, 403)
                if q_u.status_code == 200:
                    assert q_u.json()["success"] is False
                    assert q_u.json()["error"] == "permission_denied"

        # 2. Doctor (101) cannot assign a newly registered patient to another doctor (102)
        async with _http_client_for_user(factory, doc1) as doc_client:
            conv_d = await doc_client.post("/api/v1/ai/conversations", json={"kind": "general"})
            cid_d = conv_d.json()["data"]["id"]
            turn_d = await doc_client.post(
                f"/api/v1/ai/conversations/{cid_d}/send",
                json={
                    "text": "سجل مريض جديد اسمه هاني رمزي رقم 01012121212 عمره 38 سنة",
                    "client_request_id": "t023-doc-fk-1",
                },
            )
            draft_d = turn_d.json()["data"]["action_drafts"][0]
            cross_doc_patch = await doc_client.patch(
                f"/api/v1/ai/actions/{draft_d['action_id']}",
                json={"version": 1, "parameters": {"assigned_doctor_id": 102}},
            )
            assert cross_doc_patch.status_code == 403

        # 3. Receptionist (103) validates assigned_doctor_id and default_price_list_id (same-tenant, active, doctor role)
        async with _http_client_for_user(factory, rec3) as rec_client:
            conv_r = await rec_client.post("/api/v1/ai/conversations", json={"kind": "general"})
            cid_r = conv_r.json()["data"]["id"]
            turn_r = await rec_client.post(
                f"/api/v1/ai/conversations/{cid_r}/send",
                json={
                    "text": "سجل مريض جديد اسمه ماجد المهندس رقم 01522334455 عمره 42 سنة",
                    "client_request_id": "t023-rec-fk-1",
                },
            )
            draft_r = turn_r.json()["data"]["action_drafts"][0]
            aid_r = draft_r["action_id"]

            # Cross-tenant doctor (201) -> 422
            p_cross_doc = await rec_client.patch(
                f"/api/v1/ai/actions/{aid_r}",
                json={"version": 1, "parameters": {"assigned_doctor_id": 201}},
            )
            assert p_cross_doc.status_code == 422

            # Non-doctor role (receptionist 103) -> 422
            p_non_doc = await rec_client.patch(
                f"/api/v1/ai/actions/{aid_r}",
                json={"version": 1, "parameters": {"assigned_doctor_id": 103}},
            )
            assert p_non_doc.status_code == 422

            # Inactive price list (502) -> 422
            p_inact_pl = await rec_client.patch(
                f"/api/v1/ai/actions/{aid_r}",
                json={"version": 1, "parameters": {"default_price_list_id": 502}},
            )
            assert p_inact_pl.status_code == 422

            # Cross-tenant price list (601) -> 422
            p_cross_pl = await rec_client.patch(
                f"/api/v1/ai/actions/{aid_r}",
                json={"version": 1, "parameters": {"default_price_list_id": 601}},
            )
            assert p_cross_pl.status_code == 422

            # Valid same-tenant doctor (101) and active price list (501) -> 200 ready v2
            p_valid = await rec_client.patch(
                f"/api/v1/ai/actions/{aid_r}",
                json={
                    "version": 1,
                    "parameters": {"assigned_doctor_id": 101, "default_price_list_id": 501},
                },
            )
            assert p_valid.status_code == 200, p_valid.text
            d_valid = p_valid.json()["data"]
            assert d_valid["version"] == 2
            assert d_valid["state"] == "ready"

            conf_valid = await rec_client.post(
                f"/api/v1/ai/actions/{aid_r}/confirm",
                json={
                    "version": 2,
                    "challenge": d_valid["confirmation_challenge"],
                    "idempotency_key": "t023-rec-fk-confirm",
                },
            )
            assert conf_valid.status_code == 200, conf_valid.text
            fk_pid = int(conf_valid.json()["data"]["target_entity_id"])
            pat_fk = (await rec_client.get(f"/api/v1/patients/{fk_pid}")).json()["data"]
            assert pat_fk["assigned_doctor_id"] == 101
            assert pat_fk["default_price_list_id"] == 501

            # 4. Invalid ENCRYPTION_KEY fails closed with 503
            monkeypatch.setenv("ENCRYPTION_KEY", "invalid-not-fernet")
            bad_crypto_res = await rec_client.get(f"/api/v1/ai/actions/{aid_r}")
            assert bad_crypto_res.status_code == 503
            monkeypatch.setenv("ENCRYPTION_KEY", Fernet.generate_key().decode())

        # 5. Manual POST /api/v1/patients parity check
        async with _http_client_for_user(factory, admin2) as admin_client:
            manual_res = await admin_client.post(
                "/api/v1/patients",
                json={
                    "name": "مصطفى كامل فهمي",
                    "phone": "01088776655",
                    "date_of_birth": "1988-11-20",
                    "assigned_doctor_id": 101,
                    "default_price_list_id": 501,
                },
            )
            assert manual_res.status_code == 200, manual_res.text
            m_data = manual_res.json()["data"]
            assert m_data["name"] == "مصطفى كامل فهمي"
            assert m_data["phone"] == "01088776655"
            assert m_data["date_of_birth"] == "1988-11-20"
            assert m_data["date_of_birth_precision"] == "exact"
            assert m_data["age"] == _calculate_age(date(1988, 11, 20))
            assert m_data["assigned_doctor_id"] == 101
            assert m_data["default_price_list_id"] == 501

            # Duplicate on manual route returns 400
            manual_dup = await admin_client.post(
                "/api/v1/patients",
                json={
                    "name": "مصطفى كامل فهمي",
                    "phone": "+20 10 8877 6655",
                    "age": 37,
                },
            )
            assert manual_dup.status_code == 400
    finally:
        await engine.dispose()


def _mock_completion(content: str):
    return SimpleNamespace(
        model="openai/gpt-oss-20b",
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15),
        choices=[
            SimpleNamespace(
                finish_reason="stop",
                message=SimpleNamespace(content=content),
            )
        ],
    )


@pytest.mark.parametrize(
    ("text_input", "expected_warning"),
    [
        (
            "Register new patient Hani Amin, phone 01577337702, appointment date 2023-02-11",
            None,
        ),
        (
            "Register new patient Hani Amin, phone 01577337702, age -4",
            "invalid_age",
        ),
        (
            "Register new patient Hani Amin, phone 01577337702, DOB 1991-02-03 or 1992-02-03",
            "ambiguous_age_or_dob",
        ),
        (
            "Register new patient Hani Amin, phone 01577337702, DOB 1991-02-03, dob 1992-02-03",
            "ambiguous_age_or_dob",
        ),
        (
            "Register new patient Hani Amin, phone 01577337702, age 25, age 30",
            "ambiguous_age_or_dob",
        ),
        (
            "سجل مريض جديد اسمه هاني أمين تليفونه 01577337702 تاريخ ميلاده 1991-02-03 أو 1992-02-03",
            "ambiguous_age_or_dob",
        ),
    ],
)
def test_t023_r2_non_birth_ambiguous_or_invalid_age_dob_rejected(text_input, expected_warning):
    """Round 2 regression: non-birth dates, contradictory dates, and signed negative ages never become valid DOB/age."""
    det = get_intent_detector().detect(text_input)
    assert det is not None and det.skip_llm is True
    assert det.extracted_data.get("date_of_birth") is None
    assert det.extracted_data.get("age") is None
    assert "age" in det.missing_fields
    if expected_warning:
        assert expected_warning in det.warnings


@pytest.mark.asyncio
async def test_t023_r2_explicit_second_registration_and_ambiguous_stale_continuation(
    pg_t023_env, monkeypatch
):
    """Round 2 regression: explicit new registrations never inherit prior draft fields; ambiguous/stale follow-ups fail closed."""
    engine = create_async_engine(pg_t023_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        doc1 = await _load_user(factory, 101, 1)
        provider_spy = AsyncMock(side_effect=AssertionError("No provider call allowed"))
        agent = AIAgent()
        agent.client = make_async_test_double(provider_spy)
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        async with _http_client_for_user(factory, doc1) as client:
            # 1. Conversation route: Draft 1 (collecting phone+name) -> explicit Draft 2 (name+age, no phone)
            conv_res = await client.post("/api/v1/ai/conversations", json={"kind": "general"})
            assert conv_res.status_code == 201
            cid = conv_res.json()["data"]["id"]
            send_path = f"/api/v1/ai/conversations/{cid}/send"

            t1 = await client.post(
                send_path,
                json={
                    "text": "Register new patient Nadim Salem, phone 01577337701",
                    "client_request_id": "t023-r2-conv-first",
                },
            )
            assert t1.status_code == 200, t1.text
            d1 = t1.json()["data"]["action_drafts"][0]
            assert d1["state"] == "collecting"
            assert d1["parameters"]["phone"] == "01577337701"

            t2 = await client.post(
                send_path,
                json={
                    "text": "Register new patient Hani Amin, age 29",
                    "client_request_id": "t023-r2-conv-second",
                },
            )
            assert t2.status_code == 200, t2.text
            d2 = t2.json()["data"]["action_drafts"][0]
            assert d2["action_id"] != d1["action_id"]
            assert d2["state"] == "collecting"
            assert d2["parameters"]["patient_name"] == "Hani Amin"
            assert d2["parameters"].get("phone") is None
            assert d2["parameters"]["age"] == 29
            assert d2["confirmation_challenge"] is None

            # Bare follow-up with 2 active collecting drafts is ambiguous -> fails closed without mutating either
            t_ambig = await client.post(
                send_path,
                json={"text": "01099887766", "client_request_id": "t023-r2-conv-ambig"},
            )
            assert t_ambig.status_code == 200
            assert t_ambig.json()["data"]["outcome_type"] == "answer"
            assert t_ambig.json()["data"]["action_drafts"] == []
            assert (await client.get(f"/api/v1/ai/actions/{d2['action_id']}")).json()["data"]["parameters"].get("phone") is None

            # Cancel d1 so only d2 remains active collecting -> bare follow-up now unambiguously updates d2
            cancel_d1 = await client.post(f"/api/v1/ai/actions/{d1['action_id']}/cancel", json={"version": 1})
            assert cancel_d1.status_code == 200

            t_follow = await client.post(
                send_path,
                json={"text": "01099887766", "client_request_id": "t023-r2-conv-follow-d2"},
            )
            assert t_follow.status_code == 200, t_follow.text
            d2_v2 = t_follow.json()["data"]["action_drafts"][0]
            assert d2_v2["action_id"] == d2["action_id"]
            assert d2_v2["version"] == 2
            assert d2_v2["state"] == "ready"
            assert d2_v2["parameters"]["patient_name"] == "Hani Amin"
            assert d2_v2["parameters"]["phone"] == "01099887766"
            assert d2_v2["parameters"]["age"] == 29

            # Stale follow-up after d2 is already ready -> fails closed locally (0 LLM)
            t_stale = await client.post(
                send_path,
                json={"text": "تليفونه 01012345678", "client_request_id": "t023-r2-conv-stale"},
            )
            assert t_stale.status_code == 200
            assert t_stale.json()["data"]["outcome_type"] == "answer"
            assert t_stale.json()["data"]["action_drafts"] == []

            # 2. Bound DOB correction context: bare date accepted when age/DOB missing, non-birth date rejected
            conv_dob = await client.post("/api/v1/ai/conversations", json={"kind": "general"})
            cid_dob = conv_dob.json()["data"]["id"]
            dob_t1 = await client.post(
                f"/api/v1/ai/conversations/{cid_dob}/send",
                json={
                    "text": "Register new patient Hani Amin, phone 01577337702, appointment date 2023-02-11",
                    "client_request_id": "t023-r2-dob-ctx-1",
                },
            )
            assert dob_t1.status_code == 200
            dob_d1 = dob_t1.json()["data"]["action_drafts"][0]
            assert dob_d1["state"] == "collecting"
            assert dob_d1["parameters"].get("date_of_birth") is None
            assert dob_d1["parameters"].get("age") is None

            dob_t2 = await client.post(
                f"/api/v1/ai/conversations/{cid_dob}/send",
                json={
                    "text": "1990-05-15",
                    "client_request_id": "t023-r2-dob-ctx-2",
                },
            )
            assert dob_t2.status_code == 200, dob_t2.text
            dob_d2 = dob_t2.json()["data"]["action_drafts"][0]
            assert dob_d2["action_id"] == dob_d1["action_id"]
            assert dob_d2["version"] == 2
            assert dob_d2["state"] == "ready"
            assert dob_d2["parameters"]["date_of_birth"] == "1990-05-15"
            assert dob_d2["parameters"]["age"] == _calculate_age(date(1990, 5, 15))

            # 3. /api/v1/ai/query route: explicit second registration gets new action_id & no inherited phone; follow-up + replay still work
            q1 = await client.post(
                "/api/v1/ai/query",
                json={
                    "text": "Register new patient Nadim Salem, phone 01577337701",
                    "idempotency_key": "t023-r2-q-first",
                },
            )
            assert q1.status_code == 200
            qd1 = q1.json()["data"]["action_drafts"][0]
            assert qd1["parameters"]["phone"] == "01577337701"

            q2 = await client.post(
                "/api/v1/ai/query",
                json={
                    "text": "Register new patient Hani Amin, age 29",
                    "idempotency_key": "t023-r2-q-second",
                },
            )
            assert q2.status_code == 200
            qd2 = q2.json()["data"]["action_drafts"][0]
            assert qd2["action_id"] != qd1["action_id"]
            assert qd2["state"] == "collecting"
            assert qd2["parameters"]["patient_name"] == "Hani Amin"
            assert qd2["parameters"].get("phone") is None

            q3 = await client.post(
                "/api/v1/ai/query",
                json={
                    "text": "01055667788",
                    "idempotency_key": "t023-r2-q-follow",
                },
            )
            assert q3.status_code == 200
            qd2_v2 = q3.json()["data"]["action_drafts"][0]
            assert qd2_v2["action_id"] == qd2["action_id"]
            assert qd2_v2["version"] == 2
            assert qd2_v2["state"] == "ready"
            assert qd2_v2["parameters"]["phone"] == "01055667788"

            # Idempotent replay of q3 after v2 is ready must still replay from AssistantRequestRun (0 LLM)
            q3_replay = await client.post(
                "/api/v1/ai/query",
                json={
                    "text": "01055667788",
                    "idempotency_key": "t023-r2-q-follow",
                },
            )
            assert q3_replay.status_code == 200
            assert q3_replay.json()["data"]["replayed"] is True
            assert q3_replay.json()["data"]["action_id"] == qd2["action_id"]
            assert q3_replay.json()["data"]["draft_version"] == 2
            assert provider_spy.await_count == 0
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t023_r2_local_registration_history_excluded_from_later_provider_calls(
    pg_t023_env, monkeypatch
):
    """Round 2 regression: registration intake, unlabeled follow-ups, and scribe denials stay in local UI history but are omitted from later provider calls."""
    engine = create_async_engine(pg_t023_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        doc1 = await _load_user(factory, 101, 1)
        transport = AsyncMock(side_effect=[
            _mock_completion('{"tool":"response","message":"Sensitivity comes from exposed dentin."}'),
            _mock_completion('{"tool":"response","message":"Oral hygiene keeps teeth and gums healthy."}'),
        ])
        agent = AIAgent()
        agent.client = make_async_test_double(transport)
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        async with _http_client_for_user(factory, doc1) as client:
            conv_res = await client.post("/api/v1/ai/conversations", json={"kind": "general"})
            assert conv_res.status_code == 201
            cid = conv_res.json()["data"]["id"]
            send_path = f"/api/v1/ai/conversations/{cid}/send"

            # 1. Normal non-registration turn
            prior = await client.post(
                send_path,
                json={"text": "What causes tooth sensitivity?", "client_request_id": "t023-r2-prior-normal"},
            )
            assert prior.status_code == 200, prior.text
            assert transport.await_count == 1

            # 2. Local registration intake (missing age) + unlabeled DOB follow-up + scribe denial
            reg_name = "Hani Amin Synthetic"
            reg_addr = "38 Synthetic Orchard Avenue"
            reg_phone = "01577337703"
            reg_dob = "1992-12-23"
            scribe_name = "Mona Scribe Synthetic"
            scribe_phone = "01099887755"

            reg1 = await client.post(
                send_path,
                json={
                    "text": f"Register new patient {reg_name}, phone {reg_phone}, address {reg_addr}",
                    "client_request_id": "t023-r2-reg-1",
                },
            )
            assert reg1.status_code == 200, reg1.text
            assert transport.await_count == 1

            reg2 = await client.post(
                send_path,
                json={
                    "text": reg_dob,
                    "client_request_id": "t023-r2-reg-followup",
                },
            )
            assert reg2.status_code == 200, reg2.text
            assert reg2.json()["data"]["action_drafts"][0]["state"] == "ready"
            assert transport.await_count == 1

            scribe_turn = await client.post(
                send_path,
                json={
                    "text": f"Register new patient {scribe_name}, phone {scribe_phone}, age 31",
                    "scribe_mode": True,
                    "client_request_id": "t023-r2-reg-scribe",
                },
            )
            assert scribe_turn.status_code == 200, scribe_turn.text
            assert transport.await_count == 1

            # 3. Unrelated later query -> provider receives prior normal turn + new query, ZERO registration data
            later = await client.post(
                send_path,
                json={
                    "text": "Explain what oral hygiene means.",
                    "client_request_id": "t023-r2-later-unrelated",
                },
            )
            assert later.status_code == 200, later.text
            assert transport.await_count == 2
            outbound = json.dumps(transport.await_args.kwargs["messages"], ensure_ascii=False)
            assert "What causes tooth sensitivity?" in outbound
            assert "Explain what oral hygiene means." in outbound
            for secret in (reg_name, reg_addr, reg_phone, reg_dob, scribe_name, scribe_phone):
                assert secret not in outbound

            # 4. Encrypted UI history still preserves local conversation turns for the authorized owner
            hist = await client.get(f"/api/v1/ai/conversations/{cid}")
            assert hist.status_code == 200
            hist_text = json.dumps(hist.json(), ensure_ascii=False)
            assert reg_name in hist_text
            assert reg_dob in hist_text
            assert "Explain what oral hygiene means." in hist_text
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t023_r2_duplicate_hint_does_not_leak_in_history_or_replay_after_revocation(
    pg_t023_env, monkeypatch
):
    """Round 2 regression: duplicate candidate identity stays out of message text and disappears after visibility revocation."""
    engine = create_async_engine(pg_t023_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    sync_engine = create_engine(pg_t023_env["admin_url"], future=True)
    try:
        doc1 = await _load_user(factory, 101, 1)
        async with _http_client_for_user(factory, doc1) as client:
            created = await client.post("/api/v1/ai/conversations", json={"kind": "general"})
            assert created.status_code == 201
            conv_path = f"/api/v1/ai/conversations/{created.json()['data']['id']}"
            turn_req = {
                "text": "Register new patient Rami Awad, phone 01011111111, age 29",
                "client_request_id": "t023-r2-dup-revoke",
            }
            turn = await client.post(f"{conv_path}/send", json=turn_req)
            assert turn.status_code == 200, turn.text
            draft = turn.json()["data"]["action_drafts"][0]
            assert any(c["id"] == 1001 for c in draft["duplicate_candidates"])
            # Candidate name/#id must NEVER be baked into plain assistant message text
            assert "أحمد محمود علي" not in turn.json()["data"]["message"]
            assert "(#1001)" not in turn.json()["data"]["message"]

            with Session(sync_engine) as s:
                s.execute(text("SET LOCAL rls.tenant_id = '1'"))
                patient = s.scalar(
                    select(models.Patient).where(
                        models.Patient.id == 1001, models.Patient.tenant_id == 1
                    )
                )
                assert patient is not None
                revoked_name = patient.name
                patient.assigned_doctor_id = 102
                s.commit()

            assert (await client.get("/api/v1/patients/1001")).status_code in (403, 404)
            for resp in (
                await client.get(conv_path),
                await client.post(f"{conv_path}/send", json=turn_req),
                await client.get(f"/api/v1/ai/actions/{draft['action_id']}"),
            ):
                if resp.status_code == 200:
                    body = json.dumps(resp.json(), ensure_ascii=False)
                    assert revoked_name not in body
                    assert "(#1001)" not in body
                    if "duplicate_candidates" in body:
                        # Any structured duplicate_candidates must omit patient 1001
                        assert '"id": 1001' not in body
                else:
                    assert resp.status_code in (403, 404)
    finally:
        await engine.dispose()
        sync_engine.dispose()


@pytest.mark.asyncio
async def test_t023_r3_legacy_query_context_excludes_registration_and_preserves_normal_turns(
    pg_t023_env, monkeypatch
):
    """Round 3 regression: legacy /api/v1/ai/query client context excludes registration intake/followup/scribe/summaries while keeping normal turns."""
    engine = create_async_engine(pg_t023_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        doc1 = await _load_user(factory, 101, 1)
        transport = AsyncMock(
            side_effect=[
                _mock_completion('{"tool":"response","message":"Oral hygiene prevents plaque."}'),
            ]
        )
        agent = AIAgent()
        agent.client = make_async_test_double(transport)
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        async with _http_client_for_user(factory, doc1) as client:
            reg_name = "Adel Hana Synthetic"
            reg_phone = "01574447706"
            reg_dob = "1993-12-17"
            reg_addr = "42 Synthetic East Lane"
            intake = f"Register new patient {reg_name}, phone {reg_phone}, DOB {reg_dob}, address {reg_addr}"
            first = await client.post(
                "/api/v1/ai/query",
                json={"text": intake, "idempotency_key": "t023-r3-legacy-reg"},
            )
            assert first.status_code == 200 and first.json()["success"], first.text
            assert first.json()["data"]["provider_excluded"] is True
            assert transport.await_count == 0

            scribe_intake = "Register new patient Scribe Blocked Synthetic, phone 01098765432, age 30"
            scribe_res = await client.post(
                "/api/v1/ai/query",
                json={"text": scribe_intake, "scribe_mode": True, "idempotency_key": "t023-r3-legacy-scribe"},
            )
            assert scribe_res.status_code == 200 and scribe_res.json()["success"], scribe_res.text
            assert scribe_res.json()["data"]["provider_excluded"] is True
            assert transport.await_count == 0

            later = await client.post(
                "/api/v1/ai/query",
                json={
                    "text": "Explain what oral hygiene means.",
                    "idempotency_key": "t023-r3-legacy-later",
                    "context": [
                        {"role": "user", "content": "What causes cavities?"},
                        {"role": "assistant", "content": "Bacteria produce acid from sugar."},
                        {"role": "user", "content": intake},
                        {"role": "assistant", "content": first.json()["message"]},
                        {"role": "user", "content": scribe_intake},
                        {"role": "assistant", "content": scribe_res.json()["message"]},
                    ],
                },
            )
            assert later.status_code == 200 and later.json()["success"], later.text
            assert transport.await_count == 1
            outbound = json.dumps(transport.await_args.kwargs["messages"], ensure_ascii=False)
            assert "What causes cavities?" in outbound
            assert "Bacteria produce acid from sugar." in outbound
            for secret in (reg_name, reg_phone, reg_dob, reg_addr, "Scribe Blocked Synthetic", "01098765432"):
                assert secret not in outbound
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t023_r3_provider_query_replay_and_changed_context_conflict(
    pg_t023_env, monkeypatch
):
    """Round 3 regression: ordinary provider queries enforce full text+context fingerprint on same-key replay."""
    engine = create_async_engine(pg_t023_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        doc1 = await _load_user(factory, 101, 1)
        transport = AsyncMock(return_value=_mock_completion('{"tool":"response","message":"OK"}'))
        agent = AIAgent()
        agent.client = make_async_test_double(transport)
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        async with _http_client_for_user(factory, doc1) as client:
            req = {
                "text": "Explain what oral hygiene means.",
                "idempotency_key": "t023-r3-provider-ctx-fp",
                "context": [{"role": "user", "content": "Use a short explanation."}],
            }
            first = await client.post("/api/v1/ai/query", json=req)
            assert first.status_code == 200 and first.json()["success"], first.text
            assert transport.await_count == 1

            replay = await client.post("/api/v1/ai/query", json=req)
            assert replay.status_code == 200 and replay.json()["success"], replay.text
            assert replay.json()["data"]["replayed"] is True
            assert transport.await_count == 1

            changed = await client.post(
                "/api/v1/ai/query",
                json={**req, "context": [{"role": "user", "content": "Use a long explanation."}]},
            )
            assert changed.status_code == 409 or (
                changed.json().get("success") is False
                and changed.json().get("error") == "idempotency_conflict"
            ), changed.text
            assert transport.await_count == 1
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t023_r3_exact_infant_dob_preserves_zero_age_and_rejects_bare_zero_age(
    pg_t023_env, monkeypatch
):
    """Round 3 regression: valid exact infant DOB computes and persists age=0, while bare age=0 without DOB stays rejected."""
    engine = create_async_engine(pg_t023_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        doc1 = await _load_user(factory, 101, 1)
        provider_spy = AsyncMock(side_effect=AssertionError("No provider call allowed"))
        agent = AIAgent()
        agent.client = make_async_test_double(provider_spy)
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        infant_dob = (date.today() - timedelta(days=100)).isoformat()
        async with _http_client_for_user(factory, doc1) as client:
            created = await client.post("/api/v1/ai/conversations", json={"kind": "general"})
            assert created.status_code == 201
            cid = created.json()["data"]["id"]

            # 1. Exact infant DOB -> ready with age=0, confirms and persists age=0
            turn = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": f"Register new patient Child Assistant Synthetic, phone 01574447708, DOB {infant_dob}",
                    "client_request_id": "t023-r3-infant-dob",
                },
            )
            assert turn.status_code == 200, turn.text
            draft = turn.json()["data"]["action_drafts"][0]
            assert draft["state"] == "ready"
            assert draft["parameters"]["date_of_birth"] == infant_dob
            assert draft["parameters"]["age"] == 0
            assert draft["missing_fields"] == []

            confirm = await client.post(
                f"/api/v1/ai/actions/{draft['action_id']}/confirm",
                json={
                    "version": draft["version"],
                    "challenge": draft["confirmation_challenge"],
                    "idempotency_key": "t023-r3-infant-confirm",
                },
            )
            assert confirm.status_code == 200, confirm.text
            pid = confirm.json()["data"]["target_entity_id"]
            pat = await client.get(f"/api/v1/patients/{pid}")
            assert pat.status_code == 200
            assert pat.json()["data"]["date_of_birth"] == infant_dob
            assert pat.json()["data"]["age"] == 0

            # 2. Bare age 0 without DOB must stay collecting with invalid_age (never invented default)
            turn_zero = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": "Register new patient Zero Age No DOB, phone 01574447709, age 0",
                    "client_request_id": "t023-r3-bare-zero",
                },
            )
            assert turn_zero.status_code == 200, turn_zero.text
            d_zero = turn_zero.json()["data"]["action_drafts"][0]
            assert d_zero["state"] == "collecting"
            assert d_zero["parameters"].get("age") is None
            assert "invalid_age" in d_zero["warnings"]
            assert "age" in d_zero["missing_fields"]
            assert provider_spy.await_count == 0
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t023_r4_legacy_followup_exclusion_survives_unrelated_volume_and_preserves_normal_context(
    pg_t023_env, monkeypatch
):
    """Round 4 regression: >100 unrelated messages in other conversations must not evict provider_excluded local followups."""
    engine = create_async_engine(pg_t023_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        doc1 = await _load_user(factory, 101, 1)
        transport = AsyncMock(return_value=_mock_completion('{"tool":"response","message":"OK"}'))
        agent = AIAgent()
        agent.client = make_async_test_double(transport)
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        async with _http_client_for_user(factory, doc1) as client:
            created = await client.post("/api/v1/ai/conversations", json={"kind": "general"})
            assert created.status_code == 201
            cid = created.json()["data"]["id"]
            send_url = f"/api/v1/ai/conversations/{cid}/send"

            first = await client.post(
                send_url,
                json={
                    "text": "Register new patient, phone 01573337721, age 31",
                    "client_request_id": "t023-r4-collect",
                },
            )
            assert first.status_code == 200 and first.json()["data"]["action_drafts"][0]["state"] == "collecting"

            name = "Synthetic Nader Kareem"
            raw_followup = f"named {name}"
            followup = await client.post(
                send_url,
                json={
                    "text": raw_followup,
                    "client_request_id": "t023-r4-followup",
                },
            )
            assert followup.status_code == 200
            assert followup.json()["data"]["action_drafts"][0]["parameters"]["patient_name"] == name
            assert transport.await_count == 0

            # Flood another conversation with 110 ordinary encrypted messages by the same actor.
            other = await client.post("/api/v1/ai/conversations", json={"kind": "general"})
            assert other.status_code == 201
            other_cid = other.json()["data"]["id"]
            async with factory() as db:
                await _bind_postgres_rls_context(db, tenant_id=1, user_id=101)
                for idx in range(110):
                    row = store_assistant_message(
                        db,
                        conversation_id=other_cid,
                        tenant_id=1,
                        author="user",
                        content=f"Normal thread activity {idx}",
                    )
                    row.created_at = datetime.now(timezone.utc)
                await db.commit()

            later = await client.post(
                "/api/v1/ai/query",
                json={
                    "text": "Explain what plaque control means.",
                    "idempotency_key": "t023-r4-later-mixed-context",
                    "context": [
                        {"role": "user", "content": raw_followup},
                        {"role": "assistant", "content": followup.json()["data"]["message"]},
                        {"role": "user", "content": "Keep explanations brief."},
                        {"role": "assistant", "content": "Understood, I will keep it concise."},
                    ],
                },
            )
            assert later.status_code == 200 and later.json()["success"], later.text
            assert transport.await_count == 1
            wire = json.dumps(transport.await_args.kwargs["messages"], ensure_ascii=False)
            assert name not in wire
            assert "Keep explanations brief." in wire
            assert "Understood, I will keep it concise." in wire

            # Bounded scan truncation must fail closed rather than treating incomplete scan as safe.
            from backend.services.ai_service import AIService

            monkeypatch.setattr(AIService, "_MAX_LOCAL_EXCLUSION_SCAN", 1)
            truncated = await client.post(
                "/api/v1/ai/query",
                json={
                    "text": "Explain what plaque control means.",
                    "idempotency_key": "t023-r4-later-truncated-scan",
                    "context": [
                        {"role": "user", "content": raw_followup},
                        {"role": "user", "content": "Keep explanations brief."},
                    ],
                },
            )
            assert truncated.status_code == 200 and truncated.json()["success"], truncated.text
            assert transport.await_count == 2
            wire_truncated = json.dumps(transport.await_args.kwargs["messages"], ensure_ascii=False)
            assert name not in wire_truncated
            assert "Keep explanations brief." not in wire_truncated
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t023_r4_provider_fingerprint_binds_pre_filter_distinct_local_contexts(
    pg_t023_env, monkeypatch
):
    """Round 4 regression: distinct local registration contexts under same key must conflict before privacy filtering."""
    engine = create_async_engine(pg_t023_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        doc1 = await _load_user(factory, 101, 1)
        transport = AsyncMock(return_value=_mock_completion('{"tool":"response","message":"OK"}'))
        agent = AIAgent()
        agent.client = make_async_test_double(transport)
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        async with _http_client_for_user(factory, doc1) as client:
            names = ("Synthetic Alpha R4", "Synthetic Beta R4")
            intakes = []
            for idx, name in enumerate(names):
                intake = f"Register new patient {name}, phone 0157333773{idx}, age 28"
                res = await client.post(
                    "/api/v1/ai/query",
                    json={"text": intake, "idempotency_key": f"t023-r4-reg-{idx}"},
                )
                assert res.status_code == 200 and res.json()["success"], res.text
                assert res.json()["data"]["provider_excluded"] is True
                intakes.append(intake)
            assert transport.await_count == 0

            req = {
                "text": "Explain what plaque control means.",
                "idempotency_key": "t023-r4-pre-filter-key",
                "context": [{"role": "user", "content": intakes[0]}],
            }
            first = await client.post("/api/v1/ai/query", json=req)
            assert first.status_code == 200 and first.json()["success"], first.text
            assert transport.await_count == 1
            wire = json.dumps(transport.await_args.kwargs["messages"], ensure_ascii=False)
            assert all(name not in wire for name in names)

            replay = await client.post("/api/v1/ai/query", json=req)
            assert replay.status_code == 200 and replay.json()["success"], replay.text
            assert transport.await_count == 1

            changed = await client.post(
                "/api/v1/ai/query",
                json={**req, "context": [{"role": "user", "content": intakes[1]}]},
            )
            assert changed.status_code == 409 or (
                changed.json().get("success") is False
                and changed.json().get("error") == "idempotency_conflict"
            ), changed.text
            assert transport.await_count == 1
    finally:
        await engine.dispose()
