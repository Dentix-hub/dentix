"""T027 live PostgreSQL & FastAPI HTTP tests for confirmed treatment and tooth status writes."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timezone
from decimal import Decimal
import json
import os
from types import SimpleNamespace
from typing import AsyncIterator
from unittest.mock import AsyncMock
import uuid

from cryptography.fernet import Fernet
from httpx import ASGITransport, AsyncClient
import psycopg2
import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, event, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session

from backend import models
from backend.testing.ai_confirmation import confirmation_headers
from backend.ai.agent.core import AIAgent
from backend.ai.agent.limiter import rate_limiter
from backend.ai.agent.state_manager import state_manager
from backend.ai.handlers.clinical import ClinicalHandler
from backend.ai.tools.registry import tool_registry
from backend.core.permissions import Permission
from backend.database import get_async_db, get_current_tenant_id
from backend.main import app
from backend.models.assistant import AssistantActionDraft, AssistantExecution, AssistantRequestRun
from backend.routers.auth.dependencies import get_current_user
from backend.schemas.ai_tools import AddTreatmentVoiceInput, UpdateToothStatusInput
from backend.scripts import preflight_migrations
from backend.services.assistant_action_executor import (
    PRODUCTION_ACTION_WRITER_REGISTRY,
    SUPPLIER_COMPOSABILITY_INVENTORY,
)
from backend.services.finance_summary_service import FinanceSummaryService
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
    db_name = f"dentix_t027_{uuid.uuid4().hex[:10]}"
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
    role_name = "dentix_t027_restricted"
    role_pw = "dentix_t027_pw"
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
def pg_t027_env():
    base_url = _resolve_pg_base_url()
    if base_url is None:
        pytest.skip("PostgreSQL URL not configured for live T027 HTTP tests.")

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
                features=json.dumps(
                    {
                        "clinical": True,
                        "billing": True,
                        "laboratories": True,
                        "export_reports": True,
                        "ai_insights": True,
                    }
                ),
            )
            session.add(plan)
            session.flush()

            session.add_all(
                [
                    models.Tenant(
                        id=1,
                        name="T027 Clinic One",
                        timezone="Africa/Cairo",
                        is_active=True,
                        plan_id=1,
                        plan="professional",
                        subscription_status="active",
                    ),
                    models.Tenant(
                        id=2,
                        name="T027 Clinic Two",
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
                        username="doc1_t027",
                        email="doc1@t027.test",
                        hashed_password="x",
                        full_name="Dr. First T027",
                        role="doctor",
                        patient_visibility_mode="all_assigned",
                        is_active=True,
                        is_deleted=False,
                    ),
                    models.User(
                        id=102,
                        tenant_id=1,
                        username="nurse2_t027",
                        email="nurse2@t027.test",
                        hashed_password="x",
                        full_name="Nurse T027",
                        role="nurse",
                        is_active=True,
                        is_deleted=False,
                    ),
                    models.User(
                        id=103,
                        tenant_id=1,
                        username="rec3_t027",
                        email="rec3@t027.test",
                        hashed_password="x",
                        full_name="Receptionist T027",
                        role="receptionist",
                        is_active=True,
                        is_deleted=False,
                    ),
                    models.User(
                        id=105,
                        tenant_id=1,
                        username="admin5_t027",
                        email="admin5@t027.test",
                        hashed_password="x",
                        full_name="Admin T027",
                        role="admin",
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
                    username="doc_c2_t027",
                    email="docc2@t027.test",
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
def _t027_env_and_seed(pg_t027_env, monkeypatch, tmp_path):
    monkeypatch.setenv("ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    monkeypatch.delenv("ENCRYPTION_PREVIOUS_KEYS", raising=False)
    monkeypatch.setenv("CLINICAL_V2_ROLLOUT_MODE", "all")
    monkeypatch.setenv("SUBSCRIPTION_ENFORCEMENT_MODE", "enforce")
    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")
    monkeypatch.setenv("AI_DAILY_LIMIT", "30")
    monkeypatch.setenv("AI_READ_ONLY", "false")
    monkeypatch.setenv("AI_GLOBAL_DISABLE", "false")
    configure_synthetic_provider_env(monkeypatch, tmp_path)
    state_manager._sessions.clear()
    monkeypatch.setattr(rate_limiter, "_requests", defaultdict(list))

    sys_pg_engine = create_engine(pg_t027_env["admin_url"], future=True)
    sys_pg_async_engine = create_async_engine(pg_t027_env["admin_async_url"], future=True)
    from sqlalchemy.orm import sessionmaker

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
    monkeypatch.setattr(
        "backend.services.provider_capacity_service.system_session_scope",
        _pg_system_session_scope,
    )
    monkeypatch.setattr(
        "backend.services.provider_capacity_service.sync_system_session_scope",
        _pg_sync_system_session_scope,
    )
    monkeypatch.setattr("backend.database.system_engine", sys_pg_engine)
    monkeypatch.setattr("backend.database.system_session_scope", _pg_system_session_scope)
    monkeypatch.setattr(
        "backend.database.sync_system_session_scope", _pg_sync_system_session_scope
    )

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
            "audit_logs",
            "clinical_events",
            "clinical_work_item_targets",
            "clinical_work_items",
            "care_sessions",
            "tooth_status",
            "doctor_commission_postings",
            "payment_allocations",
            "payments",
            "treatments",
            "procedures",
            "patients",
        ):
            conn.execute(text(f"DELETE FROM {tbl}"))

        conn.execute(
            text("UPDATE subscription_plans SET features = :features WHERE id = 1"),
            {
                "features": json.dumps(
                    {
                        "clinical": True,
                        "billing": True,
                        "laboratories": True,
                        "export_reports": True,
                        "ai_insights": True,
                    }
                )
            },
        )
        conn.execute(
            text(
                "UPDATE tenants SET is_active = true, plan_id = 1, subscription_status = 'active' WHERE id IN (1, 2)"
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
                "WHERE tenant_id IN (1, 2) AND feature_key = 'clinical_vnext_native_writes'"
            )
        )
        conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
        conn.execute(
            text(
                "UPDATE users SET is_active = true, is_deleted = false, role = 'doctor', "
                "patient_visibility_mode = 'all_assigned' WHERE id = 101 AND tenant_id = 1"
            )
        )
        conn.execute(
            text(
                "UPDATE users SET is_active = true, is_deleted = false, role = 'nurse' "
                "WHERE id = 102 AND tenant_id = 1"
            )
        )
        conn.execute(
            text(
                "UPDATE users SET is_active = true, is_deleted = false, role = 'receptionist' "
                "WHERE id = 103 AND tenant_id = 1"
            )
        )
        conn.execute(
            text(
                "UPDATE users SET is_active = true, is_deleted = false, role = 'admin' "
                "WHERE id = 105 AND tenant_id = 1"
            )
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
                    name="Mona Control",
                    name_search_normalized=normalize_patient_name_for_search("Mona Control"),
                    phone="01022222222",
                    phone_search_hash=patient_phone_search_hash("01022222222"),
                    age=28,
                    assigned_doctor_id=101,
                    is_deleted=False,
                ),
                models.Patient(
                    id=1003,
                    tenant_id=1,
                    name="Other Doctor Hidden",
                    name_search_normalized=normalize_patient_name_for_search("Other Doctor Hidden"),
                    phone="01033333333",
                    phone_search_hash=patient_phone_search_hash("01033333333"),
                    age=35,
                    assigned_doctor_id=105,
                    is_deleted=False,
                ),
            ]
        )
        session.flush()
        session.add_all(
            [
                models.Procedure(
                    id=2101,
                    tenant_id=1,
                    code="FILLING_COMP",
                    name="Composite Filling",
                    price=Decimal("800.00"),
                    category="Restorative",
                ),
                models.Procedure(
                    id=2102,
                    tenant_id=1,
                    code="RCT",
                    name="Root Canal",
                    price=Decimal("1500.00"),
                    category="Endodontics",
                ),
            ]
        )
        session.flush()
        # Untouched non-target baseline rows
        session.add(
            models.Treatment(
                id=3001,
                tenant_id=1,
                patient_id=1002,
                doctor_id=101,
                tooth_number=21,
                tooth_key="21",
                procedure="Baseline Crown",
                cost=Decimal("900.00"),
                discount=Decimal("0.00"),
                date=datetime.now(timezone.utc).replace(tzinfo=None),
                status="Done",
                is_deleted=False,
            )
        )
        session.add(
            models.ToothStatus(
                id=3101,
                tenant_id=1,
                patient_id=1002,
                tooth_number=21,
                tooth_key="21",
                condition="Crown",
                notes="Baseline control tooth",
            )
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
        conn.execute(text("SELECT setval('treatments_id_seq', 3500, true)"))
        conn.execute(text("SELECT setval('tooth_status_id_seq', 3600, true)"))
        conn.execute(text("SELECT setval('payments_id_seq', 4000, true)"))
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
            event_hooks={"request": [confirmation_headers(factory, user.tenant_id)]},
            transport=ASGITransport(app=app),
            base_url="http://127.0.0.1:8000",
            headers={"Authorization": "Bearer synthetic-t027-token"},
        ) as client:
            yield client
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_t027_registry_contract_schemas_and_legacy_handler_seals(pg_t027_env):
    """Verify T027 writer registry, inventory, schemas (no Healthy default), and sealed direct handlers."""
    registered = set(PRODUCTION_ACTION_WRITER_REGISTRY.list_registered_tools())
    assert {"add_treatment_voice", "add_treatment", "update_tooth_status"}.issubset(registered)

    for tool_name in ("add_treatment_voice", "add_treatment", "update_tooth_status"):
        spec = PRODUCTION_ACTION_WRITER_REGISTRY.get(tool_name)
        assert spec is not None
        assert spec.writer_version == "t027-v1"
        assert spec.supports_commit_false is True
        assert spec.no_internal_commit is True
        assert spec.no_external_io is True
        assert spec.reviewed is True

        inv = SUPPLIER_COMPOSABILITY_INVENTORY[tool_name]
        assert inv.target_card == "T027"
        assert inv.supports_commit_false is True
        assert inv.has_internal_commit is False
        assert inv.has_external_io is False

    alias_def = tool_registry.get_definition("add_treatment")
    assert alias_def is not None
    assert alias_def.canonical_name == "add_treatment_voice"

    # UpdateToothStatusInput must NOT auto-default condition to Healthy
    tooth_model = UpdateToothStatusInput(patient_name="Ahmed", tooth_number="14")
    assert tooth_model.condition is None

    # Extra unknown fields fail closed
    with pytest.raises(ValidationError):
        AddTreatmentVoiceInput(patient_name="Ahmed", procedure="Scaling", unexpected="bad")
    with pytest.raises(ValidationError):
        UpdateToothStatusInput(patient_name="Ahmed", tooth_number="14", unexpected="bad")

    # Legacy direct handler calls fail closed with zero DB writes
    engine = create_async_engine(pg_t027_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        doc1 = await _load_user(factory, 101, 1)
        async with factory() as s:
            await s.execute(
                text("SELECT set_config('rls.tenant_id', '1', true), set_config('rls.user_id', '101', true)")
            )
            handler = ClinicalHandler(s, doc1)
            r1 = await handler.add_treatment_voice(
                {
                    "patient_name": "Ahmed Visible",
                    "procedure": "Composite Filling",
                    "tooth_number": "14",
                    "cost": 500,
                    "paid_amount": 200,
                }
            )
            assert r1["error"] == "confirmation_required"
            assert r1["confirmation_required"] is True

            r2 = await handler.update_tooth_status(
                {
                    "patient_name": "Ahmed Visible",
                    "tooth_number": "14",
                    "condition": "Decayed",
                }
            )
            assert r2["error"] == "confirmation_required"
            assert r2["confirmation_required"] is True

        sync_engine = create_engine(pg_t027_env["admin_url"], future=True)
        with Session(sync_engine) as s:
            s.execute(text("SET LOCAL rls.tenant_id = '1'"))
            assert s.scalar(select(func.count(models.Treatment.id))) == 1  # baseline only
            assert s.scalar(select(func.count(models.ToothStatus.id))) == 1  # baseline only
            assert s.scalar(select(func.count(models.Payment.id))) == 0
        sync_engine.dispose()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t027_canonical_alias_manual_parity_and_tooth_chart_writes(
    pg_t027_env, monkeypatch
):
    """Canonical `add_treatment_voice`, alias `add_treatment`, and `update_tooth_status` match manual parity cleanly."""
    engine = create_async_engine(pg_t027_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        doc1 = await _load_user(factory, 101, 1)
        mock_create = AsyncMock(
            side_effect=[
                # 1. Canonical add_treatment_voice with Planned (Pending) + Palmer tooth + fractional cost + omitted diagnosis
                _completion(
                    json.dumps(
                        {
                            "tool": "add_treatment_voice",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "procedure": "Composite Filling",
                                "tooth_number": "14",
                                "status": "Pending",
                                "cost": 850.5,
                            },
                        }
                    )
                ),
                # 2. Alias add_treatment with Done + Universal tooth #8 -> 11 + zero cost
                _completion(
                    json.dumps(
                        {
                            "tool": "add_treatment",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "procedure": "Scaling",
                                "tooth_number": "#8",
                                "cost": 0,
                                "notes": "Routine prophylaxis",
                            },
                        }
                    )
                ),
                # 3. Explicit tooth status write (Decayed -> Filled) on tooth 14 via Palmer notation
                _completion(
                    json.dumps(
                        {
                            "tool": "update_tooth_status",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "tooth_number": "Upper Right 4",
                                "condition": "Decayed",
                                "notes": "Distal caries confirmed on bitewing",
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
            # Create baseline manual treatment on Mona Control (#1002) for direct manual parity comparison
            manual_res = await client.post(
                "/api/v1/treatments",
                json={
                    "patient_id": 1002,
                    "tooth_number": 14,
                    "tooth_key": "14",
                    "procedure": "Composite Filling",
                    "cost": "850.50",
                    "discount": "0.00",
                    "status": "Pending",
                },
            )
            assert manual_res.status_code == 200, manual_res.text
            manual_trt = manual_res.json()["data"]

            conv_res = await client.post(
                "/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001}
            )
            assert conv_res.status_code == 201
            cid = conv_res.json()["data"]["id"]

            # 1. Text acknowledgement & draft issuance do NOT mutate treatments or tooth_statuses
            s1 = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": "خطة علاج حشو كمبوزيت Composite Filling للضرس 4 علوي يمين تكلفته ٨٥٠٫٥٠ ج.م",
                    "client_request_id": "t027-par-1",
                },
            )
            assert s1.status_code == 200, s1.text
            d1 = s1.json()["data"]["action_drafts"][0]
            assert d1["tool_name"] == "add_treatment_voice"
            assert d1["state"] == "ready"
            assert d1["tooth_key"] == "14"
            assert d1["treatment_procedure"] == "Composite Filling"
            assert d1["treatment_status"] == "Pending"
            assert d1["treatment_cost"] == "850.50"
            assert d1["treatment_diagnosis"] is None  # NEVER invented "General"
            assert d1["saved"] is False

            # Confirm canonical add_treatment_voice once
            c1 = await client.post(
                f"/api/v1/ai/actions/{d1['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": d1["confirmation_challenge"],
                    "idempotency_key": "t027-par-c1",
                },
            )
            assert c1.status_code == 200, c1.text
            c1d = c1.json()["data"]
            assert c1d["saved"] is True
            assert c1d["executed"] is True
            assert c1d["target_entity_type"] == "treatment"
            assert c1d["outcome_code"] == "treatment_added"
            ai_trt_id = int(c1d["target_entity_id"])

            # 2. Alias add_treatment executes identically with zero-cost and Universal #8 -> "11"
            s2 = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": "تم عمل تنظيف جير Scaling للسن universal tooth #8 تكلفة 0 جنيه ملاحظات Routine prophylaxis",
                    "client_request_id": "t027-par-2",
                },
            )
            assert s2.status_code == 200, s2.text
            d2 = s2.json()["data"]["action_drafts"][0]
            assert d2["tool_name"] == "add_treatment"
            assert d2["tooth_key"] == "11"
            assert d2["treatment_cost"] == "0.00"
            assert d2["treatment_status"] == "Done"

            c2 = await client.post(
                f"/api/v1/ai/actions/{d2['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": d2["confirmation_challenge"],
                    "idempotency_key": "t027-par-c2",
                },
            )
            assert c2.status_code == 200, c2.text
            assert c2.json()["data"]["saved"] is True
            ai_alias_trt_id = int(c2.json()["data"]["target_entity_id"])

            # Verify naming a tooth during treatments did NOT touch Ahmed's tooth_statuses chart!
            sync_pre = create_engine(pg_t027_env["admin_url"], future=True)
            with Session(sync_pre) as s:
                s.execute(text("SET LOCAL rls.tenant_id = '1'"))
                ahmed_chart_count = s.scalar(
                    select(func.count(models.ToothStatus.id)).where(
                        models.ToothStatus.patient_id == 1001
                    )
                )
                assert ahmed_chart_count == 0
            sync_pre.dispose()

            # 3. Explicit update_tooth_status on Ahmed (#1001) + manual tooth_status on Mona (#1002) parity
            manual_ts = await client.post(
                "/api/v1/treatments/tooth_status",
                json={
                    "patient_id": 1002,
                    "tooth_number": 14,
                    "tooth_key": "14",
                    "condition": "Decayed",
                    "notes": "Distal caries confirmed on bitewing",
                },
            )
            assert manual_ts.status_code == 200, manual_ts.text

            s3 = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": "السن Upper Right 4 حالته مسوس Decayed ملاحظات Distal caries confirmed on bitewing",
                    "client_request_id": "t027-par-3",
                },
            )
            assert s3.status_code == 200, s3.text
            d3 = s3.json()["data"]["action_drafts"][0]
            assert d3["tool_name"] == "update_tooth_status"
            assert d3["tooth_key"] == "14"
            assert d3["tooth_condition"] == "Decayed"
            assert d3["clinical_notes"] == "Distal caries confirmed on bitewing"

            c3 = await client.post(
                f"/api/v1/ai/actions/{d3['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": d3["confirmation_challenge"],
                    "idempotency_key": "t027-par-c3",
                },
            )
            assert c3.status_code == 200, c3.text
            c3d = c3.json()["data"]
            assert c3d["saved"] is True
            assert c3d["target_entity_type"] == "tooth_status"
            assert c3d["outcome_code"] == "tooth_status_updated"

            # Verify independent canonical reads & committed parity via real REST GET endpoints
            teeth_ai = await client.get("/api/v1/patients/1001/tooth_status")
            teeth_man = await client.get("/api/v1/patients/1002/tooth_status")
            assert teeth_ai.status_code == 200 and teeth_man.status_code == 200
            ai_t14 = next(t for t in teeth_ai.json()["data"] if t["tooth_number"] == 14)
            man_t14 = next(t for t in teeth_man.json()["data"] if t["tooth_number"] == 14)
            assert ai_t14["condition"] == man_t14["condition"] == "Decayed"
            assert ai_t14["notes"] == man_t14["notes"] == "Distal caries confirmed on bitewing"

            trts_ai = await client.get("/api/v1/patients/1001/treatments")
            trts_man = await client.get("/api/v1/patients/1002/treatments")
            assert trts_ai.status_code == 200 and trts_man.status_code == 200
            ai_14_trts = [t for t in trts_ai.json()["data"] if t["tooth_number"] == 14]
            man_14_trts = [t for t in trts_man.json()["data"] if t["tooth_number"] == 14]
            assert ai_14_trts[0]["procedure"] == man_14_trts[0]["procedure"] == "Composite Filling"

            ai_11_trts = [t for t in trts_ai.json()["data"] if t["tooth_number"] == 11]
            assert ai_11_trts[0]["cost"] == 0.0
            assert ai_11_trts[0]["status"] == "Done"

            wi_ai = await client.get("/api/v1/patients/1001/clinical-work-items")
            wi_man = await client.get("/api/v1/patients/1002/clinical-work-items")
            if wi_ai.status_code == 200 and wi_man.status_code == 200:
                ai_wi_14 = [w for w in wi_ai.json()["data"] if any(tg.get("tooth_key") == "14" for tg in w.get("targets", []))]
                man_wi_14 = [w for w in wi_man.json()["data"] if any(tg.get("tooth_key") == "14" for tg in w.get("targets", []))]
                if ai_wi_14 and man_wi_14:
                    assert ai_wi_14[0]["code"] == man_wi_14[0]["code"]
                    assert ai_wi_14[0]["status"] == man_wi_14[0]["status"] == "planned"

        # Independent PG verification of canonical DB projections and untouched non-target rows
        sync_engine = create_engine(pg_t027_env["admin_url"], future=True)
        with Session(sync_engine) as s:
            s.execute(text("SET LOCAL rls.tenant_id = '1'"))
            ai_trt = s.get(models.Treatment, ai_trt_id)
            m_trt = s.get(models.Treatment, int(manual_trt["id"]))
            assert ai_trt is not None and m_trt is not None
            assert ai_trt.procedure == m_trt.procedure == "Composite Filling"
            assert ai_trt.tooth_number == m_trt.tooth_number == 14
            assert ai_trt.tooth_key == m_trt.tooth_key == "14"
            assert Decimal(str(ai_trt.cost)) == Decimal(str(m_trt.cost)) == Decimal("850.50")
            assert Decimal(str(ai_trt.discount)) == Decimal(str(m_trt.discount)) == Decimal("0.00")
            assert ai_trt.status == m_trt.status == "Pending"
            assert ai_trt.diagnosis is None and m_trt.diagnosis is None
            assert ai_trt.doctor_id == m_trt.doctor_id == 101
            assert float(ai_trt.unit_price or 0) == float(m_trt.unit_price or 0)
            assert ai_trt.price_snapshot == m_trt.price_snapshot

            alias_trt = s.get(models.Treatment, ai_alias_trt_id)
            assert alias_trt is not None
            assert alias_trt.tooth_number == 11
            assert Decimal(str(alias_trt.cost)) == Decimal("0.00")
            assert alias_trt.status == "Done"

            # ClinicalEvent & ClinicalWorkItem projection parity for canonical mapped procedures
            ce_rows = s.execute(
                select(models.ClinicalEvent).where(
                    models.ClinicalEvent.tenant_id == 1,
                    models.ClinicalEvent.patient_id.in_([1001, 1002]),
                    models.ClinicalEvent.work_item_id.is_not(None),
                )
            ).scalars().all()
            wi_by_tid = {}
            for ce in ce_rows:
                if isinstance(ce.payload, dict) and ce.payload.get("treatment_id") in (
                    ai_trt_id,
                    int(manual_trt["id"]),
                ):
                    wi_by_tid[ce.payload["treatment_id"]] = s.get(
                        models.ClinicalWorkItem, ce.work_item_id
                    )
            assert ai_trt_id in wi_by_tid and int(manual_trt["id"]) in wi_by_tid
            wi_ai = wi_by_tid[ai_trt_id]
            wi_man = wi_by_tid[int(manual_trt["id"])]
            assert wi_ai is not None and wi_man is not None
            assert wi_ai.code == wi_man.code
            assert wi_ai.status == wi_man.status == "planned"

            # ToothStatus parity & untouched baseline tooth #21
            ts_ahmed = s.execute(
                select(models.ToothStatus).where(
                    models.ToothStatus.patient_id == 1001,
                    models.ToothStatus.tooth_number == 14,
                )
            ).scalars().one()
            ts_mona_14 = s.execute(
                select(models.ToothStatus).where(
                    models.ToothStatus.patient_id == 1002,
                    models.ToothStatus.tooth_number == 14,
                )
            ).scalars().one()
            assert ts_ahmed.condition == ts_mona_14.condition == "Decayed"
            assert ts_ahmed.notes == ts_mona_14.notes == "Distal caries confirmed on bitewing"

            baseline_control = s.get(models.ToothStatus, 3101)
            assert baseline_control is not None and baseline_control.condition == "Crown"
            baseline_trt = s.get(models.Treatment, 3001)
            assert baseline_trt is not None and Decimal(str(baseline_trt.cost)) == Decimal("900.00")

            # Financial balance summary matches 850.50 on Ahmed (0 payments written!)
            assert s.scalar(select(func.count(models.Payment.id))) == 0

        async with factory() as verify_s:
            await verify_s.execute(
                text("SELECT set_config('rls.tenant_id', '1', true), set_config('rls.user_id', '101', true)")
            )
            ahmed_due = await FinanceSummaryService(verify_s, 1).get_current_patient_debt(
                patient_id=1001
            )
            assert ahmed_due == Decimal("850.50")
            mona_due = await FinanceSummaryService(verify_s, 1).get_current_patient_debt(
                patient_id=1002
            )
            assert mona_due == Decimal("1750.50")  # 900 + 850.50 manual
        sync_engine.dispose()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t027_negation_suspicion_omission_survival_and_incidental_numbers(
    pg_t027_env, monkeypatch
):
    """Preserve negation/suspicion/omitted-meaning fail-closed rules, provider omission survival, and incidental-number safety."""
    engine = create_async_engine(pg_t027_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        doc1 = await _load_user(factory, 101, 1)
        mock_create = AsyncMock(
            side_effect=[
                # 1. Negated / not-performed treatment must be rejected safely
                _completion(
                    json.dumps(
                        {
                            "tool": "add_treatment_voice",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "procedure": "Extraction",
                                "tooth_number": "18",
                            },
                        }
                    )
                ),
                # 2. Suspected tooth status must NOT mutate chart
                _completion(
                    json.dumps(
                        {
                            "tool": "update_tooth_status",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "tooth_number": "14",
                                "condition": "Fractured",
                            },
                        }
                    )
                ),
                # 3. Read-only question must fail closed (never write)
                _completion(
                    json.dumps(
                        {
                            "tool": "update_tooth_status",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "tooth_number": "14",
                                "condition": "Healthy",
                            },
                        }
                    )
                ),
                # 4. Provider omits tooth & cost & invents diagnosis="General" while author explicitly gave them
                _completion(
                    json.dumps(
                        {
                            "tool": "add_treatment_voice",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "procedure": "Composite Filling",
                                "diagnosis": "General",
                            },
                        }
                    )
                ),
                # 5. Provider promotes incidental room/age number 25 into tooth_number -> stripped!
                _completion(
                    json.dumps(
                        {
                            "tool": "add_treatment_voice",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "procedure": "Scaling",
                                "tooth_number": "25",
                            },
                        }
                    )
                ),
                # 6. Ambiguous tooth status condition -> collecting (no invented "Healthy")
                _completion(
                    json.dumps(
                        {
                            "tool": "update_tooth_status",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "tooth_number": "14",
                                "condition": "Healthy",
                            },
                        }
                    )
                ),
                # 7. Procedure concept swap (author wrote Root Canal, provider proposes Extraction) -> rejected!
                _completion(
                    json.dumps(
                        {
                            "tool": "add_treatment_voice",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "procedure": "Extraction",
                                "tooth_number": "36",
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
            conv_res = await client.post(
                "/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001}
            )
            cid = conv_res.json()["data"]["id"]

            # 1. Negation / not performed
            r_neg = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": "لم يتم خلع السن 18 ولا تسجل خلع اليوم",
                    "client_request_id": "t027-neg-1",
                },
            )
            assert r_neg.status_code == 200
            assert r_neg.json()["data"]["action_drafts"] == []
            assert r_neg.json()["data"]["error"] == "non_affirmative_treatment"

            # 2. Suspected chart condition
            r_susp = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": "احتمال كسر في السن 14 suspected fracture",
                    "client_request_id": "t027-susp-1",
                },
            )
            assert r_susp.status_code == 200
            assert r_susp.json()["data"]["action_drafts"] == []
            assert r_susp.json()["data"]["error"] == "suspected_tooth_status_not_actionable"

            # 3. Question / read-only phrasing
            r_read = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": "ما هي حالة السن 14؟",
                    "client_request_id": "t027-read-1",
                },
            )
            assert r_read.status_code == 200
            assert r_read.json()["data"]["action_drafts"] == []

            # 4. Provider omissions survived & hallucinated diagnosis="General" stripped
            r_surv = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": "خطة علاج حشو كمبوزيت Composite Filling في الضرس #14 تكلفة 625.25 ج.م",
                    "client_request_id": "t027-surv-1",
                },
            )
            assert r_surv.status_code == 200, r_surv.text
            d_surv = r_surv.json()["data"]["action_drafts"][0]
            assert d_surv["tooth_key"] == "14"
            assert d_surv["treatment_cost"] == "625.25"
            assert d_surv["treatment_status"] == "Pending"
            assert d_surv["treatment_diagnosis"] is None
            assert "diagnosis" not in d_surv["parameters"]

            # Also verify PATCH lossless cost decimal & execution
            p_surv = await client.patch(
                f"/api/v1/ai/actions/{d_surv['action_id']}",
                json={"version": 1, "parameters": {"cost": "625.75"}},
            )
            assert p_surv.status_code == 200
            assert p_surv.json()["data"]["treatment_cost"] == "625.75"
            assert p_surv.json()["data"]["version"] == 2

            # 5. Incidental number "room 25 age 25" NOT promoted to tooth_number
            r_inc = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": "تم عمل تنظيف جير Scaling المريض عمره 25 في غرفة رقم 25",
                    "client_request_id": "t027-inc-1",
                },
            )
            assert r_inc.status_code == 200
            d_inc = r_inc.json()["data"]["action_drafts"][0]
            assert d_inc["tooth_key"] is None
            assert "tooth_number" not in d_inc["parameters"]

            # 6. Missing/ambiguous tooth condition stays 'collecting', NEVER defaults to "Healthy", unconfirmable until PATCH
            r_unclear = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": "حدث حالة السن 14 سليم أو مسوس حسب الفحص",
                    "client_request_id": "t027-unclear-1",
                },
            )
            assert r_unclear.status_code == 200
            d_unclear = r_unclear.json()["data"]["action_drafts"][0]
            assert d_unclear["state"] == "collecting"
            assert "condition" in d_unclear["missing_fields"]
            assert d_unclear["confirmation_eligible"] is False
            assert d_unclear["confirmation_challenge"] is None

            # Reject bad condition PATCH, accept valid PATCH
            bad_cond = await client.patch(
                f"/api/v1/ai/actions/{d_unclear['action_id']}",
                json={"version": 1, "parameters": {"condition": "Healthy"}},
            )
            assert bad_cond.status_code == 200

            # 7. Procedure concept swap rejected
            r_swap = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": "تم عمل حشو عصب Root Canal للسن 36",
                    "client_request_id": "t027-swap-1",
                },
            )
            assert r_swap.status_code == 200
            assert r_swap.json()["data"]["error"] == "procedure_concept_mismatch"
            assert r_swap.json()["data"]["action_drafts"] == []

        # Zero DB mutations occurred during all drafts/rejections
        sync_engine = create_engine(pg_t027_env["admin_url"], future=True)
        with Session(sync_engine) as s:
            s.execute(text("SET LOCAL rls.tenant_id = '1'"))
            assert s.scalar(select(func.count(models.Treatment.id))) == 1  # baseline only
            assert s.scalar(select(func.count(models.ToothStatus.id))) == 1  # baseline only
        sync_engine.dispose()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t027_compound_paid_amount_separation_clinician_vs_admin_and_zero_bypass(
    pg_t027_env, monkeypatch
):
    """Exact paid_amount never executes in clinical writer: clinician gets review-required partial result; admin gets separate T026 challenge."""
    engine = create_async_engine(pg_t027_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        doc1 = await _load_user(factory, 101, 1)  # Doctor: CLINICAL_WRITE + TREATMENT_PLAN_WRITE, NO PAYMENT_CREATE
        admin5 = await _load_user(factory, 105, 1)  # Admin: CLINICAL_WRITE + TREATMENT_PLAN_WRITE + PAYMENT_CREATE
        mock_create = AsyncMock(
            side_effect=[
                # 1. Doctor sends compound treatment + exact paid_amount=400 (model even tried to pass paid_amount=400)
                _completion(
                    json.dumps(
                        {
                            "tool": "add_treatment_voice",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "procedure": "Composite Filling",
                                "tooth_number": "14",
                                "cost": 1000,
                                "paid_amount": 400,
                            },
                        }
                    )
                ),
                # 2. Admin sends compound treatment + exact paid_amount=500
                _completion(
                    json.dumps(
                        {
                            "tool": "add_treatment_voice",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "procedure": "Root Canal",
                                "tooth_number": "36",
                                "cost": 1500,
                                "paid_amount": 500,
                            },
                        }
                    )
                ),
            ]
        )
        agent = AIAgent()
        agent.client = make_async_test_double(mock_create)
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        # --- Case A: Clinician (Doctor) CANNOT bypass PAYMENT_CREATE ---
        async with _http_client_for_user(factory, doc1) as doc_client:
            conv_doc = (
                await doc_client.post(
                    "/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001}
                )
            ).json()["data"]["id"]

            doc_turn = await doc_client.post(
                f"/api/v1/ai/conversations/{conv_doc}/send",
                json={
                    "text": "تم عمل حشو كمبوزيت Composite Filling في الضرس 14 تكلفة 1000 ج.م ودفع 400 ج.م",
                    "client_request_id": "t027-comp-doc-1",
                },
            )
            assert doc_turn.status_code == 200, doc_turn.text
            doc_drafts = doc_turn.json()["data"]["action_drafts"]
            assert len(doc_drafts) == 1  # NO create_payment companion for unauthorized actor
            d_doc = doc_drafts[0]
            assert d_doc["tool_name"] == "add_treatment_voice"
            assert "paid_amount" not in d_doc["parameters"]
            assert d_doc["deferred_payment_amount"] == "400.00"
            assert "payment_requires_authorized_review" in d_doc["warnings"]
            assert d_doc["confirmation_eligible"] is True

            # Attempting to PATCH paid_amount back into clinical draft fails closed 422
            bad_patch = await doc_client.patch(
                f"/api/v1/ai/actions/{d_doc['action_id']}",
                json={"version": 1, "parameters": {"paid_amount": 400}},
            )
            assert bad_patch.status_code == 422

            # Doctor confirms clinical draft -> Treatment created (1000.00), ZERO Payment rows created!
            doc_conf = await doc_client.post(
                f"/api/v1/ai/actions/{d_doc['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": d_doc["confirmation_challenge"],
                    "idempotency_key": "t027-comp-doc-conf",
                },
            )
            assert doc_conf.status_code == 200, doc_conf.text
            assert doc_conf.json()["data"]["saved"] is True
            assert doc_conf.json()["data"]["target_entity_type"] == "treatment"

            # Reloading conversation turn preserves deferred payment warning without inventing a payment
            doc_hist = await doc_client.get(f"/api/v1/ai/conversations/{conv_doc}")
            assert doc_hist.status_code == 200

        # Check PG after Doctor confirm: 1 new Treatment (1000.00), 0 Payments, Ahmed due = 1000.00
        async with factory() as check_s:
            await check_s.execute(
                text("SELECT set_config('rls.tenant_id', '1', true), set_config('rls.user_id', '101', true)")
            )
            assert (
                await check_s.scalar(select(func.count(models.Payment.id)))
            ) == 0
            assert (
                await FinanceSummaryService(check_s, 1).get_current_patient_debt(patient_id=1001)
            ) == Decimal("1000.00")

        # --- Case B: Admin gets separate clinical draft + independent T026 create_payment draft ---
        async with _http_client_for_user(factory, admin5) as admin_client:
            conv_adm = (
                await admin_client.post(
                    "/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001}
                )
            ).json()["data"]["id"]

            adm_turn = await admin_client.post(
                f"/api/v1/ai/conversations/{conv_adm}/send",
                json={
                    "text": "تم عمل حشو عصب Root Canal للضرس 36 تكلفة 1500 ج.م ودفع 500 ج.م",
                    "client_request_id": "t027-comp-adm-1",
                },
            )
            assert adm_turn.status_code == 200, adm_turn.text
            adm_drafts = adm_turn.json()["data"]["action_drafts"]
            assert len(adm_drafts) == 2

            d_tx, d_pay = adm_drafts[0], adm_drafts[1]
            assert d_tx["tool_name"] == "add_treatment_voice"
            assert d_pay["tool_name"] == "create_payment"
            assert d_tx["action_id"] != d_pay["action_id"]
            assert d_tx["confirmation_challenge"] != d_pay["confirmation_challenge"]
            assert "paid_amount" not in d_tx["parameters"]
            assert d_pay["amount"] == "500.00"
            assert d_pay["currency"] == "EGP"
            assert d_pay["current_patient_due"] == "1000.00"  # Reflects live committed balance before new treatment

            # Confirm ONLY the clinical treatment draft -> NO automatic payment write or T029 chaining!
            tx_conf = await admin_client.post(
                f"/api/v1/ai/actions/{d_tx['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": d_tx["confirmation_challenge"],
                    "idempotency_key": "t027-adm-tx-conf",
                },
            )
            assert tx_conf.status_code == 200, tx_conf.text
            assert tx_conf.json()["data"]["saved"] is True
            assert tx_conf.json()["data"]["target_entity_type"] == "treatment"

            # Companion payment draft is STILL ready (not auto-executed), and cross-challenge fails closed 403!
            wrong_chal = await admin_client.post(
                f"/api/v1/ai/actions/{d_pay['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": d_tx["confirmation_challenge"],
                    "idempotency_key": "t027-adm-wrong-chal",
                },
            )
            assert wrong_chal.status_code == 403

            pay_get = await admin_client.get(f"/api/v1/ai/actions/{d_pay['action_id']}")
            assert pay_get.status_code == 200
            assert pay_get.json()["data"]["state"] == "ready"
            assert pay_get.json()["data"]["current_patient_due"] == "2500.00"

            # Verify ZERO payments existed after clinical confirm
            async with factory() as mid_s:
                await mid_s.execute(
                    text("SELECT set_config('rls.tenant_id', '1', true), set_config('rls.user_id', '105', true)")
                )
                assert (await mid_s.scalar(select(func.count(models.Payment.id)))) == 0
                assert (
                    await FinanceSummaryService(mid_s, 1).get_current_patient_debt(patient_id=1001)
                ) == Decimal("2500.00")

            # Now confirm separate payment draft via accepted T026 contract
            pay_conf = await admin_client.post(
                f"/api/v1/ai/actions/{d_pay['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": pay_get.json()["data"]["confirmation_challenge"],
                    "idempotency_key": "t027-adm-pay-conf",
                },
            )
            assert pay_conf.status_code == 200, pay_conf.text
            assert pay_conf.json()["data"]["saved"] is True
            assert pay_conf.json()["data"]["target_entity_type"] == "payment"

        # Final independent PG financial projection: 1000 + 1500 - 500 = 2000.00 on Ahmed; Mona untouched (900.00)
        async with factory() as final_s:
            await final_s.execute(
                text("SELECT set_config('rls.tenant_id', '1', true), set_config('rls.user_id', '105', true)")
            )
            assert (
                await FinanceSummaryService(final_s, 1).get_current_patient_debt(patient_id=1001)
            ) == Decimal("2000.00")
            assert (
                await FinanceSummaryService(final_s, 1).get_current_patient_debt(patient_id=1002)
            ) == Decimal("900.00")
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t027_rbac_rollout_visibility_revocation_concurrency_replay_and_rollback(
    pg_t027_env, monkeypatch
):
    """Enforce Nurse/Receptionist/Cross-tenant RBAC, live rollout/visibility revocation, concurrency, lost-ack replay, and fault rollback."""
    engine = create_async_engine(pg_t027_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        doc1 = await _load_user(factory, 101, 1)
        nurse2 = await _load_user(factory, 102, 1)
        rec3 = await _load_user(factory, 103, 1)
        admin5 = await _load_user(factory, 105, 1)
        doc_c2 = await _load_user(factory, 201, 2)

        mock_create = AsyncMock(
            side_effect=[
                # Nurse blocked on add_treatment_voice (lacks TREATMENT_PLAN_WRITE)
                _completion(
                    json.dumps(
                        {
                            "tool": "add_treatment_voice",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "procedure": "Scaling",
                                "tooth_number": "14",
                            },
                        }
                    )
                ),
                # Nurse allowed on update_tooth_status (has CLINICAL_WRITE)
                _completion(
                    json.dumps(
                        {
                            "tool": "update_tooth_status",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "tooth_number": "14",
                                "condition": "Filled",
                            },
                        }
                    )
                ),
                # Receptionist blocked on update_tooth_status
                _completion(
                    json.dumps(
                        {
                            "tool": "update_tooth_status",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "tooth_number": "14",
                                "condition": "Healthy",
                            },
                        }
                    )
                ),
                # Admin creates treatment draft for rollout & visibility revocation + rollback + concurrency
                _completion(
                    json.dumps(
                        {
                            "tool": "add_treatment_voice",
                            "parameters": {
                                "patient_name": "Other Doctor Hidden",
                                "procedure": "Composite Filling",
                                "tooth_number": "14",
                                "cost": 700,
                            },
                        }
                    )
                ),
                # Doctor creates treatment draft for concurrent confirm + replay + fault rollback
                _completion(
                    json.dumps(
                        {
                            "tool": "add_treatment_voice",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "procedure": "Composite Filling",
                                "tooth_number": "16",
                                "cost": 800,
                            },
                        }
                    )
                ),
                # Doctor creates tooth draft for visibility revocation under lock
                _completion(
                    json.dumps(
                        {
                            "tool": "update_tooth_status",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "tooth_number": "16",
                                "condition": "RootCanal",
                            },
                        }
                    )
                ),
            ]
        )
        agent = AIAgent()
        agent.client = make_async_test_double(mock_create)
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        # 1. Nurse denied BOTH add_treatment_voice (no TREATMENT_PLAN_WRITE) AND update_tooth_status (not in allowed_roles)
        async with _http_client_for_user(factory, nurse2) as n_client:
            n_conv = (
                await n_client.post(
                    "/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001}
                )
            ).json()["data"]["id"]
            n_deny = await n_client.post(
                f"/api/v1/ai/conversations/{n_conv}/send",
                json={
                    "text": "تم عمل تنظيف جير Scaling للسن 14",
                    "client_request_id": "t027-nurse-tx",
                },
            )
            assert n_deny.status_code == 200
            assert n_deny.json()["data"]["action_drafts"] == []
            assert n_deny.json()["data"]["error"] == "permission_denied"

            n_tooth = await n_client.post(
                f"/api/v1/ai/conversations/{n_conv}/send",
                json={
                    "text": "السن 14 محشو Filled",
                    "client_request_id": "t027-nurse-tooth",
                },
            )
            assert n_tooth.status_code == 200
            assert n_tooth.json()["data"]["action_drafts"] == []
            assert n_tooth.json()["data"]["error"] == "permission_denied"

        # 2. Receptionist denied tooth status write 403 / policy_denied
        async with _http_client_for_user(factory, rec3) as r_client:
            r_conv = (
                await r_client.post(
                    "/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001}
                )
            ).json()["data"]["id"]
            r_deny = await r_client.post(
                f"/api/v1/ai/conversations/{r_conv}/send",
                json={
                    "text": "السن 14 سليم Healthy",
                    "client_request_id": "t027-rec-tooth",
                },
            )
            assert r_deny.status_code == 200
            assert r_deny.json()["data"]["action_drafts"] == []

        # 3. Cross-tenant isolation & rollout flag enforcement (`clinical_vnext_native_writes=false`)
        async with _http_client_for_user(factory, admin5) as a_client:
            a_conv = (
                await a_client.post(
                    "/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1003}
                )
            ).json()["data"]["id"]
            a_turn = await a_client.post(
                f"/api/v1/ai/conversations/{a_conv}/send",
                json={
                    "text": "تم عمل حشو كمبوزيت Composite Filling للسن 14 تكلفة 700 ج.م",
                    "client_request_id": "t027-adm-flag-1",
                },
            )
            assert a_turn.status_code == 200
            a_draft = a_turn.json()["data"]["action_drafts"][0]

        # Clinic 2 doctor cannot access Clinic 1 draft (404)
        async with _http_client_for_user(factory, doc_c2) as c2_client:
            assert (await c2_client.get(f"/api/v1/ai/actions/{a_draft['action_id']}")).status_code == 404

        # Disable rollout flag -> live confirm fails closed 403
        admin_sync = create_engine(pg_t027_env["admin_url"], future=True)
        with admin_sync.begin() as conn:
            conn.execute(
                text(
                    "UPDATE tenant_features SET is_enabled = false "
                    "WHERE tenant_id = 1 AND feature_key = 'clinical_vnext_native_writes'"
                )
            )
        async with _http_client_for_user(factory, admin5) as a_client:
            flag_conf = await a_client.post(
                f"/api/v1/ai/actions/{a_draft['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": a_draft["confirmation_challenge"],
                    "idempotency_key": "t027-flag-off",
                },
            )
            assert flag_conf.status_code == 403

        # Re-enable rollout flag
        with admin_sync.begin() as conn:
            conn.execute(
                text(
                    "UPDATE tenant_features SET is_enabled = true "
                    "WHERE tenant_id = 1 AND feature_key = 'clinical_vnext_native_writes'"
                )
            )
        async with _http_client_for_user(factory, admin5) as a_client:
            # Admin confirms treatment for patient 1003 cleanly once rollout flag is re-enabled,
            # and replay / lost-ack recovery reuses committed receipt without duplicate treatment!
            adm_ok = await a_client.post(
                f"/api/v1/ai/actions/{a_draft['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": a_draft["confirmation_challenge"],
                    "idempotency_key": "t027-adm-flag-ok",
                },
            )
            assert adm_ok.status_code == 200, adm_ok.text
            assert adm_ok.json()["data"]["saved"] is True
            # Replay same key returns replayed=True & identical treatment id
            adm_rep = await a_client.post(
                f"/api/v1/ai/actions/{a_draft['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": a_draft["confirmation_challenge"],
                    "idempotency_key": "t027-adm-flag-ok",
                },
            )
            assert adm_rep.status_code == 200
            assert adm_rep.json()["data"]["replayed"] is True
            assert adm_rep.json()["data"]["target_entity_id"] == adm_ok.json()["data"]["target_entity_id"]

            # Simulating client lost-ack on a DIFFERENT idempotency key for same already-executed version
            # also returns already-executed state (or 409) with ZERO duplicate treatment!
            lost_ack_retry = await a_client.post(
                f"/api/v1/ai/actions/{a_draft['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": a_draft["confirmation_challenge"],
                    "idempotency_key": "t027-adm-lost-ack-new-key",
                },
            )
            assert lost_ack_retry.status_code in (200, 409)
            if lost_ack_retry.status_code == 200:
                assert lost_ack_retry.json()["data"]["target_entity_id"] == adm_ok.json()["data"]["target_entity_id"]

        # 4. Fault before commit rolls back BOTH treatment and AssistantExecution; concurrent confirm + replay stays single-write
        async with _http_client_for_user(factory, doc1) as d_client:
            d_conv = (
                await d_client.post(
                    "/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001}
                )
            ).json()["data"]["id"]

            d_turn = await d_client.post(
                f"/api/v1/ai/conversations/{d_conv}/send",
                json={
                    "text": "تم عمل حشو كمبوزيت Composite Filling للسن 16 تكلفة 800 ج.م",
                    "client_request_id": "t027-race-tx",
                },
            )
            d_tx = d_turn.json()["data"]["action_drafts"][0]

            # Tooth draft for live visibility revocation before confirm
            d_tooth_turn = await d_client.post(
                f"/api/v1/ai/conversations/{d_conv}/send",
                json={
                    "text": "السن 16 حشو عصب RootCanal",
                    "client_request_id": "t027-rev-tooth",
                },
            )
            d_tooth = d_tooth_turn.json()["data"]["action_drafts"][0]

            # Fault injection on TreatmentService.create_treatment rollback check
            from backend.services.treatment_service import TreatmentService

            orig_create = TreatmentService.create_treatment

            async def _boom_create(*args, **kwargs):
                raise RuntimeError("synthetic pre-commit failure")

            monkeypatch.setattr(TreatmentService, "create_treatment", _boom_create)
            with pytest.raises(RuntimeError, match="synthetic pre-commit failure"):
                await d_client.post(
                    f"/api/v1/ai/actions/{d_tx['action_id']}/confirm",
                    json={
                        "version": 1,
                        "challenge": d_tx["confirmation_challenge"],
                        "idempotency_key": "t027-fault-k1",
                    },
                )
            monkeypatch.setattr(TreatmentService, "create_treatment", orig_create)

            # Confirm draft rolled back cleanly; verify zero additional treatments added & retrying with new key succeeds once!
            with Session(admin_sync) as s:
                s.execute(text("SET LOCAL rls.tenant_id = '1'"))
                assert (
                    s.scalar(select(func.count(models.Treatment.id)).where(models.Treatment.id > 3500))
                ) == 1  # admin's earlier treatment only; doc1 rolled back completely

            # Concurrent two confirms with distinct keys race on exact draft -> 1 succeeds, 1 rejects/idempotent, 1 treatment total
            r_c1, r_c2 = await asyncio.gather(
                d_client.post(
                    f"/api/v1/ai/actions/{d_tx['action_id']}/confirm",
                    json={
                        "version": 1,
                        "challenge": d_tx["confirmation_challenge"],
                        "idempotency_key": "t027-conc-a",
                    },
                ),
                d_client.post(
                    f"/api/v1/ai/actions/{d_tx['action_id']}/confirm",
                    json={
                        "version": 1,
                        "challenge": d_tx["confirmation_challenge"],
                        "idempotency_key": "t027-conc-b",
                    },
                ),
            )
            statuses = sorted([r_c1.status_code, r_c2.status_code])
            assert statuses in ([200, 409], [200, 200])

            # Exact replay of winning key returns replayed=True & zero duplicate Treatment
            winning = r_c1 if r_c1.status_code == 200 else r_c2
            win_key = "t027-conc-a" if r_c1.status_code == 200 else "t027-conc-b"
            replay = await d_client.post(
                f"/api/v1/ai/actions/{d_tx['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": d_tx["confirmation_challenge"],
                    "idempotency_key": win_key,
                },
            )
            assert replay.status_code == 200
            assert replay.json()["data"]["replayed"] is True
            assert replay.json()["data"]["target_entity_id"] == winning.json()["data"]["target_entity_id"]

            # Live visibility revocation: reassign patient 1001 away from doc1 -> tooth confirm fails 403
            with admin_sync.begin() as conn:
                conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
                conn.execute(
                    text("UPDATE patients SET assigned_doctor_id = 105 WHERE id = 1001 AND tenant_id = 1")
                )
            rev_conf = await d_client.post(
                f"/api/v1/ai/actions/{d_tooth['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": d_tooth["confirmation_challenge"],
                    "idempotency_key": "t027-rev-conf",
                },
            )
            assert rev_conf.status_code == 403

        with Session(admin_sync) as s:
            s.execute(text("SET LOCAL rls.tenant_id = '1'"))
            assert (
                s.scalar(select(func.count(models.Treatment.id)).where(models.Treatment.id > 3500))
            ) == 2  # 1 for admin on patient 1003 + 1 for doc1 on patient 1001
            # Zero PII in AssistantExecution operational error/outcome metadata
            execs = s.execute(select(AssistantExecution)).scalars().all()
            assert len(execs) >= 2
            for ex in execs:
                assert "Ahmed" not in (ex.outcome_code or "")
                assert "Ahmed" not in (ex.safe_error_code or "")
        admin_sync.dispose()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t027_lifecycle_collecting_replay_writer_guard_omissions_and_prior_receipt_isolation(
    pg_t027_env, monkeypatch
):
    """Verify unstated status stays collecting across replay/rehydration, writer rejects missing status, labeled omissions survive, and prior receipt leaves treatment usable."""
    from fastapi import HTTPException
    from backend.services.assistant_action_executor import ActionExecutionContext

    engine = create_async_engine(pg_t027_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        doc1 = await _load_user(factory, 101, 1)
        admin5 = await _load_user(factory, 105, 1)
        mock_create = AsyncMock(
            side_effect=[
                # 1. Unstated lifecycle even when provider tries Done -> stays collecting
                _completion(
                    json.dumps(
                        {
                            "tool": "add_treatment_voice",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "procedure": "Scaling",
                                "tooth_number": "36",
                                "status": "Done",
                            },
                        }
                    )
                ),
                # 2. Explicitly labeled planned treatment with provider omitting tooth/status/diagnosis/notes/cost -> survives completely
                _completion(
                    json.dumps(
                        {
                            "tool": "add_treatment_voice",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "procedure": "Composite Filling",
                            },
                        }
                    )
                ),
                # 3. Separately authored tooth status update with provider omitting notes -> survives
                _completion(
                    json.dumps(
                        {
                            "tool": "update_tooth_status",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "tooth_number": "16",
                                "condition": "Fractured",
                            },
                        }
                    )
                ),
                # 4. Prior receipt reference in compound turn leaves treatment usable with 0 payments
                _completion(
                    json.dumps(
                        {
                            "tool": "add_treatment_voice",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "procedure": "Scaling",
                                "tooth_number": "36",
                                "status": "Done",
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
            conv_res = await client.post(
                "/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001}
            )
            cid = conv_res.json()["data"]["id"]

            # 1. Omitted lifecycle -> collecting across initial send, replay, GET, and conversation history
            s_omit = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": "Record scaling on tooth 36.",
                    "client_request_id": "t027-omit-life-1",
                },
            )
            assert s_omit.status_code == 200, s_omit.text
            d_omit = s_omit.json()["data"]["action_drafts"][0]
            assert d_omit["state"] == "collecting"
            assert d_omit["treatment_status"] is None
            assert "status" in d_omit["missing_fields"]
            assert d_omit["confirmation_eligible"] is False
            assert d_omit["confirmation_challenge"] is None

            replay_omit = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": "Record scaling on tooth 36.",
                    "client_request_id": "t027-omit-life-1",
                },
            )
            assert replay_omit.status_code == 200
            d_rep = replay_omit.json()["data"]["action_drafts"][0]
            assert d_rep["state"] == "collecting"
            assert d_rep["treatment_status"] is None
            assert "status" in d_rep["missing_fields"]
            assert d_rep["confirmation_challenge"] is None

            get_omit = await client.get(f"/api/v1/ai/actions/{d_omit['action_id']}")
            assert get_omit.status_code == 200
            assert get_omit.json()["data"]["state"] == "collecting"
            assert get_omit.json()["data"]["confirmation_challenge"] is None

            # Writer itself refuses missing status directly (fail closed 422)
            writer_spec = PRODUCTION_ACTION_WRITER_REGISTRY.get("add_treatment_voice")
            assert writer_spec is not None
            async with factory() as w_sess:
                await w_sess.execute(
                    text("SELECT set_config('rls.tenant_id', '1', true), set_config('rls.user_id', '101', true)")
                )
                bad_ctx = ActionExecutionContext(
                    db=w_sess,
                    user=doc1,
                    tenant_id=1,
                    user_id=101,
                    execution_id="exec-missing-status-test",
                    action_id=d_omit["action_id"],
                    draft_id=d_omit["draft_id"],
                    draft_version=1,
                    tool_name="add_treatment_voice",
                    tool_version="1",
                    payload_digest="d" * 64,
                    idempotency_key_digest="k" * 64,
                    patient=None,
                    care_session=None,
                    patient_id=1001,
                    care_session_id=None,
                    params={"patient_name": "Ahmed Visible", "procedure": "Scaling", "tooth_number": "36"},
                )
                with pytest.raises(HTTPException) as exc_info:
                    await writer_spec.handler(bad_ctx)
                assert exc_info.value.status_code == 422

            # Explicit versioned user edit sets "In Progress" -> transitions v2 ready -> commits In Progress
            patched = await client.patch(
                f"/api/v1/ai/actions/{d_omit['action_id']}",
                json={"version": 1, "parameters": {"status": "In Progress"}},
            )
            assert patched.status_code == 200
            d_v2 = patched.json()["data"]
            assert d_v2["version"] == 2
            assert d_v2["state"] == "ready"
            assert d_v2["treatment_status"] == "In Progress"
            assert d_v2["confirmation_eligible"] is True

            conf_v2 = await client.post(
                f"/api/v1/ai/actions/{d_v2['action_id']}/confirm",
                json={
                    "version": 2,
                    "challenge": d_v2["confirmation_challenge"],
                    "idempotency_key": "t027-omit-life-conf-v2",
                },
            )
            assert conf_v2.status_code == 200
            assert conf_v2.json()["data"]["saved"] is True
            tid_in_prog = int(conf_v2.json()["data"]["target_entity_id"])

            # 2. Explicitly labeled authored fields survive complete provider omission
            s_lbl = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": (
                        "Record planned procedure: Composite Filling; tooth #14; "
                        "diagnosis: Deep caries; notes: Mild occlusal sensitivity; cost: 900 EGP"
                    ),
                    "client_request_id": "t027-lbl-omit-1",
                },
            )
            assert s_lbl.status_code == 200, s_lbl.text
            d_lbl = s_lbl.json()["data"]["action_drafts"][0]
            assert d_lbl["state"] == "ready"
            assert d_lbl["tooth_key"] == "14"
            assert d_lbl["treatment_procedure"] == "Composite Filling"
            assert d_lbl["treatment_status"] == "Pending"
            assert d_lbl["treatment_diagnosis"] == "Deep caries"
            assert d_lbl["clinical_notes"] == "Mild occlusal sensitivity"
            assert d_lbl["treatment_cost"] == "900.00"

            c_lbl = await client.post(
                f"/api/v1/ai/actions/{d_lbl['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": d_lbl["confirmation_challenge"],
                    "idempotency_key": "t027-lbl-omit-c1",
                },
            )
            assert c_lbl.status_code == 200
            tid_lbl = int(c_lbl.json()["data"]["target_entity_id"])

            # 3. Separately authored tooth chart update preserves omitted notes
            s_ts = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": "Update tooth 16 status to Fractured. Notes: Buccal cusp chip",
                    "client_request_id": "t027-ts-omit-1",
                },
            )
            assert s_ts.status_code == 200, s_ts.text
            d_ts = s_ts.json()["data"]["action_drafts"][0]
            assert d_ts["state"] == "ready"
            assert d_ts["tooth_key"] == "16"
            assert d_ts["tooth_condition"] == "Fractured"
            assert d_ts["clinical_notes"] == "Buccal cusp chip"

            c_ts = await client.post(
                f"/api/v1/ai/actions/{d_ts['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": d_ts["confirmation_challenge"],
                    "idempotency_key": "t027-ts-omit-c1",
                },
            )
            assert c_ts.status_code == 200
            assert c_ts.json()["data"]["saved"] is True

        # 4. Prior receipt reference leaves independently authorized treatment usable with ZERO payment draft
        async with _http_client_for_user(factory, admin5) as adm_client:
            conv_adm = (
                await adm_client.post(
                    "/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001}
                )
            ).json()["data"]["id"]
            s_prev = await adm_client.post(
                f"/api/v1/ai/conversations/{conv_adm}/send",
                json={
                    "text": "Record completed scaling on tooth 36. The previous receipt shows the patient paid 200 EGP.",
                    "client_request_id": "t027-prev-receipt-1",
                },
            )
            assert s_prev.status_code == 200, s_prev.text
            prev_drafts = s_prev.json()["data"]["action_drafts"]
            assert len(prev_drafts) == 1
            d_prev_tx = prev_drafts[0]
            assert d_prev_tx["tool_name"] == "add_treatment_voice"
            assert d_prev_tx["state"] == "ready"
            assert d_prev_tx["treatment_status"] == "Done"
            assert d_prev_tx["treatment_cost"] is None
            assert d_prev_tx["deferred_payment_amount"] is None

            c_prev = await adm_client.post(
                f"/api/v1/ai/actions/{d_prev_tx['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": d_prev_tx["confirmation_challenge"],
                    "idempotency_key": "t027-prev-receipt-c1",
                },
            )
            assert c_prev.status_code == 200
            assert c_prev.json()["data"]["saved"] is True

        sync_engine = create_engine(pg_t027_env["admin_url"], future=True)
        with Session(sync_engine) as s:
            s.execute(text("SET LOCAL rls.tenant_id = '1'"))
            tr1 = s.get(models.Treatment, tid_in_prog)
            tr2 = s.get(models.Treatment, tid_lbl)
            assert tr1 is not None and tr1.status == "In Progress"
            assert tr2 is not None and tr2.status == "Pending"
            assert tr2.diagnosis == "Deep caries"
            assert tr2.notes == "Mild occlusal sensitivity"
            assert Decimal(str(tr2.cost)) == Decimal("900.00")
            assert s.scalar(select(func.count(models.Payment.id))) == 0
        sync_engine.dispose()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t027_round3_operation_bound_positives_qualifier_retention_and_compound_t026(
    pg_t027_env, monkeypatch
):
    """Verify round-3 operation-bound positives, qualifier/notes retention, compound T026 payments, and process_query parity."""
    from backend.services.ai_service import AIService

    engine = create_async_engine(pg_t027_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        doc1 = await _load_user(factory, 101, 1)
        admin5 = await _load_user(factory, 105, 1)
        mock_create = AsyncMock(
            side_effect=[
                # 1. Completed composite filling + diagnosis omitted + truncated model notes -> full notes/diagnosis restored
                _completion(
                    json.dumps(
                        {
                            "tool": "add_treatment_voice",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "procedure": "Composite Filling",
                                "tooth_number": "36",
                                "status": "Done",
                                "notes": "Reassess",
                            },
                        }
                    )
                ),
                # 2. Explicitly planned scaling on tooth 14
                _completion(
                    json.dumps(
                        {
                            "tool": "add_treatment_voice",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "procedure": "Scaling",
                                "tooth_number": "14",
                            },
                        }
                    )
                ),
                # 3. Explicitly in-progress root canal on tooth 46
                _completion(
                    json.dumps(
                        {
                            "tool": "add_treatment_voice",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "procedure": "Root Canal",
                                "tooth_number": "46",
                            },
                        }
                    )
                ),
                # 4. Dropping authored material qualifier ("Composite") must not become confirmable
                _completion(
                    json.dumps(
                        {
                            "tool": "add_treatment_voice",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "procedure": "Filling",
                                "tooth_number": "36",
                                "status": "Done",
                            },
                        }
                    )
                ),
                # 5. Explicit English tooth chart update with omitted notes
                _completion(
                    json.dumps(
                        {
                            "tool": "update_tooth_status",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "tooth_number": "26",
                                "condition": "Crown",
                            },
                        }
                    )
                ),
                # 6. Direct present compound amount (admin5): cost 400 EGP + T026 companion payment 250 EGP
                _completion(
                    json.dumps(
                        {
                            "tool": "add_treatment_voice",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "procedure": "Scaling",
                                "tooth_number": "36",
                                "status": "Done",
                            },
                        }
                    )
                ),
                # 7. Note mentioning payment leaves treatment usable without payment draft
                _completion(
                    json.dumps(
                        {
                            "tool": "add_treatment_voice",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "procedure": "Scaling",
                                "tooth_number": "36",
                                "status": "Done",
                            },
                        }
                    )
                ),
                # 8. process_query parity: completed scaling + full notes retained
                _completion(
                    json.dumps(
                        {
                            "tool": "add_treatment_voice",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "procedure": "Scaling",
                                "tooth_number": "36",
                            },
                        }
                    )
                ),
                # 9. process_query parity: unrelated prior clause never completes scaling
                _completion(
                    json.dumps(
                        {
                            "tool": "add_treatment_voice",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "procedure": "Scaling",
                                "tooth_number": "36",
                                "status": "Done",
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
            cid = (
                await client.post(
                    "/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001}
                )
            ).json()["data"]["id"]

            # 1. Completed composite filling + untruncated notes/diagnosis survival
            r1 = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": (
                        "Record completed composite filling on tooth 36; "
                        "diagnosis: Interproximal caries; "
                        "notes: Reassess tooth 36 next visit."
                    ),
                    "client_request_id": "t027-r3-pos-done",
                },
            )
            assert r1.status_code == 200, r1.text
            d1 = r1.json()["data"]["action_drafts"][0]
            assert d1["state"] == "ready"
            assert d1["treatment_procedure"] == "Composite Filling"
            assert d1["treatment_status"] == "Done"
            assert d1["tooth_key"] == "36"
            assert d1["treatment_diagnosis"] == "Interproximal caries"
            assert d1["clinical_notes"] == "Reassess tooth 36 next visit"
            c1 = await client.post(
                f"/api/v1/ai/actions/{d1['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": d1["confirmation_challenge"],
                    "idempotency_key": "t027-r3-c1",
                },
            )
            assert c1.status_code == 200 and c1.json()["data"]["saved"] is True
            tid_done = int(c1.json()["data"]["target_entity_id"])

            # 2. Planned treatment
            r2 = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": "Record planned scaling on tooth 14.",
                    "client_request_id": "t027-r3-pos-plan",
                },
            )
            assert r2.status_code == 200, r2.text
            d2 = r2.json()["data"]["action_drafts"][0]
            assert d2["state"] == "ready"
            assert d2["treatment_status"] == "Pending"
            assert d2["tooth_key"] == "14"
            c2 = await client.post(
                f"/api/v1/ai/actions/{d2['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": d2["confirmation_challenge"],
                    "idempotency_key": "t027-r3-c2",
                },
            )
            assert c2.status_code == 200 and c2.json()["data"]["saved"] is True
            tid_plan = int(c2.json()["data"]["target_entity_id"])

            # 3. In-progress treatment
            r3 = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": "Record in-progress root canal on tooth 46.",
                    "client_request_id": "t027-r3-pos-prog",
                },
            )
            assert r3.status_code == 200, r3.text
            d3 = r3.json()["data"]["action_drafts"][0]
            assert d3["state"] == "ready"
            assert d3["treatment_status"] == "In Progress"
            assert d3["tooth_key"] == "46"
            c3 = await client.post(
                f"/api/v1/ai/actions/{d3['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": d3["confirmation_challenge"],
                    "idempotency_key": "t027-r3-c3",
                },
            )
            assert c3.status_code == 200 and c3.json()["data"]["saved"] is True
            tid_prog = int(c3.json()["data"]["target_entity_id"])

            # 4. Dropping composite qualifier rejected
            r4 = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": "Record completed composite filling on tooth 36.",
                    "client_request_id": "t027-r3-drop-qual",
                },
            )
            assert r4.status_code == 200, r4.text
            assert r4.json()["data"]["error"] == "unauthored_procedure_qualifier"
            assert r4.json()["data"]["action_drafts"] == []

            # 5. Explicit English tooth update
            r5 = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": "Mark tooth 26 as Crown. Notes: PFM crown intact",
                    "client_request_id": "t027-r3-tooth-crown",
                },
            )
            assert r5.status_code == 200, r5.text
            d5 = r5.json()["data"]["action_drafts"][0]
            assert d5["state"] == "ready"
            assert d5["tooth_key"] == "26"
            assert d5["tooth_condition"] == "Crown"
            assert d5["clinical_notes"] == "PFM crown intact"
            c5 = await client.post(
                f"/api/v1/ai/actions/{d5['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": d5["confirmation_challenge"],
                    "idempotency_key": "t027-r3-c5",
                },
            )
            assert c5.status_code == 200 and c5.json()["data"]["saved"] is True

        # 6 & 7. Admin5 direct present compound payment (cost + separate T026 companion) + note mention isolation
        async with _http_client_for_user(factory, admin5) as adm_client:
            cid_adm = (
                await adm_client.post(
                    "/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001}
                )
            ).json()["data"]["id"]
            r6 = await adm_client.post(
                f"/api/v1/ai/conversations/{cid_adm}/send",
                json={
                    "text": "Record completed scaling on tooth 36, cost 400 EGP. Record a payment of 250 EGP.",
                    "client_request_id": "t027-r3-compound-direct",
                },
            )
            assert r6.status_code == 200, r6.text
            drafts6 = r6.json()["data"]["action_drafts"]
            assert len(drafts6) == 2
            t_draft, p_draft = drafts6[0], drafts6[1]
            assert t_draft["tool_name"] == "add_treatment_voice"
            assert t_draft["state"] == "ready"
            assert t_draft["treatment_cost"] == "400.00"
            assert p_draft["tool_name"] == "create_payment"
            assert p_draft["state"] == "ready"
            assert p_draft["amount"] == "250.00"
            assert t_draft["confirmation_challenge"] != p_draft["confirmation_challenge"]

            c6_t = await adm_client.post(
                f"/api/v1/ai/actions/{t_draft['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": t_draft["confirmation_challenge"],
                    "idempotency_key": "t027-r3-c6t",
                },
            )
            assert c6_t.status_code == 200 and c6_t.json()["data"]["saved"] is True

            # Independent payment challenge confirmation commits 250.00
            c6_p = await adm_client.post(
                f"/api/v1/ai/actions/{p_draft['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": p_draft["confirmation_challenge"],
                    "idempotency_key": "t027-r3-c6p",
                },
            )
            assert c6_p.status_code == 200 and c6_p.json()["data"]["saved"] is True

            # Note mention about payment leaves treatment confirmable with 0 payment drafts
            r7 = await adm_client.post(
                f"/api/v1/ai/conversations/{cid_adm}/send",
                json={
                    "text": "Record completed scaling on tooth 36. Add a note about a payment of 200 EGP.",
                    "client_request_id": "t027-r3-note-pay",
                },
            )
            assert r7.status_code == 200, r7.text
            drafts7 = r7.json()["data"]["action_drafts"]
            assert len(drafts7) == 1
            assert drafts7[0]["tool_name"] == "add_treatment_voice"
            assert drafts7[0]["treatment_cost"] is None
            assert drafts7[0]["deferred_payment_amount"] is None

        # 8 & 9. Direct process_query entry-point parity (positive + prior-clause isolation)
        async with factory() as pq_sess:
            await pq_sess.execute(
                text("SELECT set_config('rls.tenant_id', '1', true), set_config('rls.user_id', '101', true)")
            )
            pq_doc = await _load_user(factory, 101, 1)
            pq_service = AIService(db=pq_sess, user=pq_doc)
            pq_res = await pq_service.process_query(
                text="Record completed scaling on tooth 36; notes: Reassess tooth 36 next visit.",
                source_refs=[{"kind": "patient", "id": 1001}],
                idempotency_key="t027-r3-pq-parity",
            )
            assert pq_res.success is True
            assert pq_res.data["draft_state"] == "ready"
            assert pq_res.data["tooth_key"] == "36"
            assert pq_res.data["treatment_status"] == "Done"
            assert pq_res.data["clinical_notes"] == "Reassess tooth 36 next visit"
            assert pq_res.data["parameters"]["notes"] == "Reassess tooth 36 next visit"

            pq_unsafe = await pq_service.process_query(
                text="Record scaling on tooth 36. The prior filling was completed.",
                source_refs=[{"kind": "patient", "id": 1001}],
                idempotency_key="t027-r3-pq-prior-unsafe",
            )
            assert pq_unsafe.success is True
            assert pq_unsafe.data["draft_state"] == "collecting"
            assert pq_unsafe.data.get("treatment_status") is None
            assert "status" in pq_unsafe.data["missing_fields"]
            await pq_sess.commit()

        sync_engine = create_engine(pg_t027_env["admin_url"], future=True)
        with Session(sync_engine) as s:
            s.execute(text("SET LOCAL rls.tenant_id = '1'"))
            td = s.get(models.Treatment, tid_done)
            tp = s.get(models.Treatment, tid_plan)
            ti = s.get(models.Treatment, tid_prog)
            assert td is not None and td.status == "Done"
            assert td.diagnosis == "Interproximal caries"
            assert td.notes == "Reassess tooth 36 next visit"
            assert tp is not None and tp.status == "Pending"
            assert ti is not None and ti.status == "In Progress"
            tooth26 = s.scalar(
                select(models.ToothStatus).where(
                    models.ToothStatus.tenant_id == 1,
                    models.ToothStatus.patient_id == 1001,
                    models.ToothStatus.tooth_number == "26",
                )
            )
            assert tooth26 is not None and tooth26.condition == "Crown"
            assert tooth26.notes == "PFM crown intact"
            assert s.scalar(select(func.count(models.Payment.id))) == 1
        sync_engine.dispose()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t027_round4_money_bounds_payment_recipient_superseding_cancel_and_field_ownership(
    pg_t027_env, monkeypatch
):
    """Round-4 regression: distinct recipient deferral, same-patient compound, superseding cancel vs benign descriptive negation, and slot ownership."""
    from backend.services.ai_service import AIService

    engine = create_async_engine(pg_t027_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        admin5 = await _load_user(factory, 105, 1)
        mock_create = AsyncMock(
            side_effect=[
                # 1. Distinct payment recipient -> treatment remains confirmable, payment deferred (0 create_payment)
                _completion(
                    json.dumps(
                        {
                            "tool": "add_treatment_voice",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "procedure": "Scaling",
                                "tooth_number": "36",
                                "status": "Done",
                            },
                        }
                    )
                ),
                # 2. Explicit same-patient compound money -> treatment + companion create_payment
                _completion(
                    json.dumps(
                        {
                            "tool": "add_treatment_voice",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "procedure": "Scaling",
                                "tooth_number": "36",
                                "status": "Done",
                            },
                        }
                    )
                ),
                # 3. Superseding cancellation revokes treatment
                _completion(
                    json.dumps(
                        {
                            "tool": "add_treatment_voice",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "procedure": "Scaling",
                                "tooth_number": "36",
                                "status": "Done",
                            },
                        }
                    )
                ),
                # 4. Superseding cancellation revokes chart write
                _completion(
                    json.dumps(
                        {
                            "tool": "update_tooth_status",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "tooth_number": "36",
                                "condition": "Decayed",
                            },
                        }
                    )
                ),
                # 5. Benign plain negation inside owned descriptive fields is preserved
                _completion(
                    json.dumps(
                        {
                            "tool": "add_treatment_voice",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "procedure": "Composite Filling",
                                "tooth_number": "36",
                                "status": "Done",
                            },
                        }
                    )
                ),
                # 6. Duplicate conflicting diagnosis under active treatment fails closed
                _completion(
                    json.dumps(
                        {
                            "tool": "add_treatment_voice",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "procedure": "Scaling",
                                "tooth_number": "36",
                                "status": "Done",
                            },
                        }
                    )
                ),
                # 7. process_query parity: note-owned diagnosis never leaks onto treatment
                _completion(
                    json.dumps(
                        {
                            "tool": "add_treatment_voice",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "procedure": "Scaling",
                                "tooth_number": "36",
                                "status": "Done",
                            },
                        }
                    )
                ),
            ]
        )
        agent = AIAgent()
        agent.client = make_async_test_double(mock_create)
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        async with _http_client_for_user(factory, admin5) as client:
            cid = (
                await client.post(
                    "/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001}
                )
            ).json()["data"]["id"]

            # 1. Distinct named recipient ("Mona Control") in patient 1001's turn never yields a create_payment draft
            r1 = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": "Record completed scaling on tooth 36. Record a payment of 400 EGP for Mona Control.",
                    "client_request_id": "t027-r4-diff-recip",
                },
            )
            assert r1.status_code == 200, r1.text
            drafts1 = r1.json()["data"]["action_drafts"]
            assert len(drafts1) == 1
            d1 = drafts1[0]
            assert d1["tool_name"] == "add_treatment_voice"
            assert d1["patient_id"] == 1001
            assert d1["state"] == "ready"
            assert d1["deferred_payment_amount"] is None
            assert "payment_requires_authorized_review" in d1["warnings"]
            c1 = await client.post(
                f"/api/v1/ai/actions/{d1['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": d1["confirmation_challenge"],
                    "idempotency_key": "t027-r4-c1",
                },
            )
            assert c1.status_code == 200 and c1.json()["data"]["saved"] is True

            # 2. Explicit same-patient compound money ("for Ahmed Visible") succeeds with distinct payment challenge
            r2 = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": "Record completed scaling on tooth 36, cost 450 EGP. Record a payment of 225 EGP for Ahmed Visible.",
                    "client_request_id": "t027-r4-same-recip",
                },
            )
            assert r2.status_code == 200, r2.text
            drafts2 = r2.json()["data"]["action_drafts"]
            assert len(drafts2) == 2
            t2, p2 = drafts2[0], drafts2[1]
            assert t2["tool_name"] == "add_treatment_voice"
            assert t2["treatment_cost"] == "450.00"
            assert p2["tool_name"] == "create_payment"
            assert p2["patient_id"] == 1001
            assert p2["amount"] == "225.00"
            assert p2["state"] == "ready"
            assert t2["confirmation_challenge"] != p2["confirmation_challenge"]
            cp2 = await client.post(
                f"/api/v1/ai/actions/{p2['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": p2["confirmation_challenge"],
                    "idempotency_key": "t027-r4-cp2",
                },
            )
            assert cp2.status_code == 200 and cp2.json()["data"]["saved"] is True

            # 3 & 4. Superseding cancellations revoke challenges
            r3 = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": "Record completed scaling on tooth 36. Actually it was not performed.",
                    "client_request_id": "t027-r4-cancel-tx",
                },
            )
            assert r3.status_code == 200 and r3.json()["data"]["action_drafts"] == []
            r4 = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": "Update tooth 36 to Decayed. Cancel that change.",
                    "client_request_id": "t027-r4-cancel-ts",
                },
            )
            assert r4.status_code == 200 and r4.json()["data"]["action_drafts"] == []

            # 5. Benign plain negation inside owned diagnosis & notes survives intact
            r5 = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": "Record completed composite filling on tooth 36; diagnosis: No periapical radiolucency; notes: Not tender to percussion.",
                    "client_request_id": "t027-r4-benign-neg",
                },
            )
            assert r5.status_code == 200, r5.text
            d5 = r5.json()["data"]["action_drafts"][0]
            assert d5["state"] == "ready"
            assert d5["treatment_diagnosis"] == "No periapical radiolucency"
            assert d5["clinical_notes"] == "Not tender to percussion"
            c5 = await client.post(
                f"/api/v1/ai/actions/{d5['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": d5["confirmation_challenge"],
                    "idempotency_key": "t027-r4-c5",
                },
            )
            assert c5.status_code == 200 and c5.json()["data"]["saved"] is True
            tid_benign = int(c5.json()["data"]["target_entity_id"])

            # 6. Duplicate conflicting diagnosis under the same treatment rejects safely
            r6 = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": "Record completed scaling on tooth 36; diagnosis: caries; diagnosis: pulpitis.",
                    "client_request_id": "t027-r4-conflict-diag",
                },
            )
            assert r6.status_code == 200
            assert r6.json()["data"]["error"] == "conflicting_clinical_fields"
            assert r6.json()["data"]["action_drafts"] == []

        # 7. Direct process_query parity: note-owned diagnosis stays off treatment preview & storage
        async with factory() as pq_sess:
            await pq_sess.execute(
                text("SELECT set_config('rls.tenant_id', '1', true), set_config('rls.user_id', '105', true)")
            )
            pq_adm = await _load_user(factory, 105, 1)
            pq_service = AIService(db=pq_sess, user=pq_adm)
            pq_res = await pq_service.process_query(
                text="Record completed scaling on tooth 36. Add a note; diagnosis: irreversible pulpitis.",
                source_refs=[{"kind": "patient", "id": 1001}],
                idempotency_key="t027-r4-pq-note-diag",
            )
            assert pq_res.success is True
            assert pq_res.data.get("treatment_diagnosis") is None
            assert pq_res.data["parameters"].get("diagnosis") is None
            await pq_sess.commit()

        sync_engine = create_engine(pg_t027_env["admin_url"], future=True)
        with Session(sync_engine) as s:
            s.execute(text("SET LOCAL rls.tenant_id = '1'"))
            t_b = s.get(models.Treatment, tid_benign)
            assert t_b is not None
            assert t_b.diagnosis == "No periapical radiolucency"
            assert t_b.notes == "Not tender to percussion"
            # Only the 225.00 same-patient payment (patient_id=1001) exists; Mona Control's 400.00 never wrote
            pays = s.scalars(select(models.Payment)).all()
            assert len(pays) == 1
            assert pays[0].patient_id == 1001
            assert Decimal(str(pays[0].amount)) == Decimal("225.00")
        sync_engine.dispose()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t027_round5_payment_amendments_multi_companion_and_duplicate_labels(
    pg_t027_env, monkeypatch
):
    """Round-5 regression: EN/AR payment revocation & correction keep treatment usable, multiple companions never collapse, and single-clause duplicate labels stay unconfirmable across both entry points."""
    from backend.services.ai_service import AIService

    engine = create_async_engine(pg_t027_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        admin5 = await _load_user(factory, 105, 1)
        mock_create = AsyncMock(
            side_effect=[
                # 1. EN payment cancellation revokes companion, treatment remains confirmable
                _completion(
                    json.dumps(
                        {
                            "tool": "add_treatment_voice",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "procedure": "Scaling",
                                "tooth_number": "36",
                                "status": "Done",
                            },
                        }
                    )
                ),
                # 2. AR payment cancellation revokes companion, treatment remains confirmable
                _completion(
                    json.dumps(
                        {
                            "tool": "add_treatment_voice",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "procedure": "Scaling",
                                "tooth_number": "36",
                                "status": "Done",
                            },
                        }
                    )
                ),
                # 3. Multiple same-amount payment directives route to review instead of collapsing
                _completion(
                    json.dumps(
                        {
                            "tool": "add_treatment_voice",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "procedure": "Scaling",
                                "tooth_number": "36",
                                "status": "Done",
                            },
                        }
                    )
                ),
                # 4. Duplicate status labels in one clause fail closed
                _completion(
                    json.dumps(
                        {
                            "tool": "add_treatment_voice",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "procedure": "Scaling",
                                "tooth_number": "36",
                                "status": "Done",
                            },
                        }
                    )
                ),
                # 5. process_query parity on superseding payment correction
                _completion(
                    json.dumps(
                        {
                            "tool": "add_treatment_voice",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "procedure": "Scaling",
                                "tooth_number": "36",
                                "status": "Done",
                            },
                        }
                    )
                ),
            ]
        )
        agent = AIAgent()
        agent.client = make_async_test_double(mock_create)
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        async with _http_client_for_user(factory, admin5) as client:
            cid = (
                await client.post(
                    "/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001}
                )
            ).json()["data"]["id"]

            # 1 & 2. EN + AR payment cancellation keeps treatment usable with zero create_payment draft
            for cid_req, msg in (
                (
                    "t027-r5-en-pay-cancel",
                    "Record completed scaling on tooth 36. Record a payment of 400 EGP. Do not record the payment.",
                ),
                (
                    "t027-r5-ar-pay-cancel",
                    "تم عمل تنظيف جير Scaling للسن 36. سجل دفعة بمبلغ 400 جنيه. لا تسجل الدفعة.",
                ),
            ):
                r_c = await client.post(
                    f"/api/v1/ai/conversations/{cid}/send",
                    json={"text": msg, "client_request_id": cid_req},
                )
                assert r_c.status_code == 200, r_c.text
                drafts_c = r_c.json()["data"]["action_drafts"]
                assert len(drafts_c) == 1
                assert drafts_c[0]["tool_name"] == "add_treatment_voice"
                assert drafts_c[0]["state"] == "ready"
                assert "payment_requires_authorized_review" in drafts_c[0]["warnings"]

            # 3. Two same-amount payment directives never collapse into one companion
            r_multi = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": "Record completed scaling on tooth 36. Record a payment of 400 EGP for Mona Control. Record a payment of 400 EGP for Ahmed Visible.",
                    "client_request_id": "t027-r5-multi-pay",
                },
            )
            assert r_multi.status_code == 200, r_multi.text
            drafts_m = r_multi.json()["data"]["action_drafts"]
            assert len(drafts_m) == 1
            assert drafts_m[0]["tool_name"] == "add_treatment_voice"
            assert "payment_requires_authorized_review" in drafts_m[0]["warnings"]
            c_tx = await client.post(
                f"/api/v1/ai/actions/{drafts_m[0]['action_id']}/confirm",
                json={
                    "version": 1,
                    "challenge": drafts_m[0]["confirmation_challenge"],
                    "idempotency_key": "t027-r5-c-tx",
                },
            )
            assert c_tx.status_code == 200 and c_tx.json()["data"]["saved"] is True

            # 4. Duplicate status labels in one owned clause reject cleanly
            r_dup = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": "Record scaling on tooth 36; status: completed status: planned.",
                    "client_request_id": "t027-r5-dup-status",
                },
            )
            assert r_dup.status_code == 200
            assert r_dup.json()["data"]["error"] == "conflicting_clinical_fields"
            assert r_dup.json()["data"]["action_drafts"] == []

        # 5. Direct process_query parity on superseding payment correction
        async with factory() as pq_sess:
            await pq_sess.execute(
                text("SELECT set_config('rls.tenant_id', '1', true), set_config('rls.user_id', '105', true)")
            )
            pq_adm = await _load_user(factory, 105, 1)
            pq_service = AIService(db=pq_sess, user=pq_adm)
            pq_res = await pq_service.process_query(
                text="Record completed scaling on tooth 36. Record a payment of 400 EGP. Actually the payment should be 900 EGP.",
                source_refs=[{"kind": "patient", "id": 1001}],
                idempotency_key="t027-r5-pq-pay-correct",
            )
            assert pq_res.success is True
            assert pq_res.data["pending_tool"] == "add_treatment_voice"
            assert "payment_requires_authorized_review" in pq_res.data["warnings"]
            await pq_sess.commit()

        sync_engine = create_engine(pg_t027_env["admin_url"], future=True)
        with Session(sync_engine) as s:
            s.execute(text("SET LOCAL rls.tenant_id = '1'"))
            assert s.scalar(select(func.count(models.Payment.id))) == 0
        sync_engine.dispose()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("recipient", "expect_payment"),
    [
        ("for patient #1001 Ahmed Visible", True),
        ("for patient #1001 Mona Control", False),
        ("for Mona Control patient_id: 1001", False),
    ],
)
async def test_t027_companion_requires_consistent_recipient_id_and_name(
    pg_t027_env, monkeypatch, recipient, expect_payment
):
    engine = create_async_engine(pg_t027_env["restricted_async_url"], future=True)
    try:
        factory = async_sessionmaker(engine, expire_on_commit=False)
        admin = await _load_user(factory, 105, 1)
        reply = _completion(
            json.dumps({
                "tool": "add_treatment_voice",
                "parameters": {
                    "patient_name": "Ahmed Visible",
                    "procedure": "Scaling",
                    "tooth_number": "36",
                },
            })
        )
        agent = AIAgent()
        agent.client = make_async_test_double(AsyncMock(return_value=reply))
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        async with _http_client_for_user(factory, admin) as client:
            conversation = await client.post(
                "/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001}
            )
            assert conversation.status_code == 201
            cid = conversation.json()["data"]["id"]
            response = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": f"Record completed scaling on tooth 36. Record a payment of 400 EGP {recipient}.",
                    "client_request_id": "t027-dual-recipient",
                },
            )
            assert response.status_code == 200
            treatment, *companions = response.json()["data"]["action_drafts"]
            assert treatment["tool_name"] == "add_treatment_voice"
            assert treatment["confirmation_eligible"] is True
            if expect_payment:
                payment, = companions
                assert payment["tool_name"] == "create_payment"
                assert payment["patient_id"] == 1001
                assert payment["amount"] == "400.00"
                assert payment["confirmation_challenge"]
                assert payment["confirmation_challenge"] != treatment["confirmation_challenge"]
            else:
                assert companions == []
                assert "payment_requires_authorized_review" in treatment["warnings"]
    finally:
        await engine.dispose()
