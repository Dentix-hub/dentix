"""T026 live PostgreSQL & FastAPI HTTP tests for confirmed `create_payment` execution."""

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
from backend.ai.agent.core import AIAgent
from backend.ai.agent.limiter import rate_limiter
from backend.ai.agent.state_manager import state_manager
from backend.ai.handlers.finance import FinanceHandler
from backend.core.money import extract_author_payment_amount, parse_exact_egp_money
from backend.database import get_async_db, get_current_tenant_id
from backend.main import app
from backend.models.assistant import AssistantActionDraft, AssistantExecution, AssistantRequestRun
from backend.routers.auth.dependencies import get_current_user
from backend.schemas.ai_tools import CreatePaymentInput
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
    db_name = f"dentix_t026_{uuid.uuid4().hex[:10]}"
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
    role_name = "dentix_t026_restricted"
    role_pw = "dentix_t026_pw"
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
def pg_t026_env():
    base_url = _resolve_pg_base_url()
    if base_url is None:
        pytest.skip("PostgreSQL URL not configured for live T026 HTTP tests.")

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
                        name="T026 Clinic One",
                        timezone="Africa/Cairo",
                        is_active=True,
                        plan_id=1,
                        plan="professional",
                        subscription_status="active",
                    ),
                    models.Tenant(
                        id=2,
                        name="T026 Clinic Two",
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
                        username="doc1_t026",
                        email="doc1@t026.test",
                        hashed_password="x",
                        full_name="Dr. First T026",
                        role="doctor",
                        patient_visibility_mode="all_assigned",
                        is_active=True,
                        is_deleted=False,
                    ),
                    models.User(
                        id=102,
                        tenant_id=1,
                        username="acct2_t026",
                        email="acct2@t026.test",
                        hashed_password="x",
                        full_name="Accountant T026",
                        role="accountant",
                        is_active=True,
                        is_deleted=False,
                    ),
                    models.User(
                        id=103,
                        tenant_id=1,
                        username="rec3_t026",
                        email="rec3@t026.test",
                        hashed_password="x",
                        full_name="Receptionist T026",
                        role="receptionist",
                        is_active=True,
                        is_deleted=False,
                    ),
                    models.User(
                        id=104,
                        tenant_id=1,
                        username="asst4_t026",
                        email="asst4@t026.test",
                        hashed_password="x",
                        full_name="Assistant T026",
                        role="assistant",
                        is_active=True,
                        is_deleted=False,
                    ),
                    models.User(
                        id=105,
                        tenant_id=1,
                        username="admin5_t026",
                        email="admin5@t026.test",
                        hashed_password="x",
                        full_name="Admin T026",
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
                    username="rec_c2_t026",
                    email="recc2@t026.test",
                    hashed_password="x",
                    full_name="Rec Clinic Two",
                    role="receptionist",
                    is_active=True,
                    is_deleted=False,
                )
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
def _t026_env_and_seed(pg_t026_env, monkeypatch, tmp_path):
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

    sys_pg_engine = create_engine(pg_t026_env["admin_url"], future=True)
    sys_pg_async_engine = create_async_engine(pg_t026_env["admin_async_url"], future=True)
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
            "doctor_commission_postings",
            "payment_allocations",
            "payments",
            "treatments",
            "patients",
        ):
            conn.execute(text(f"DELETE FROM {tbl}"))

        conn.execute(
            text(
                "UPDATE subscription_plans SET features = :features WHERE id = 1"
            ),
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
        conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
        conn.execute(text("UPDATE users SET is_active = true, role = 'doctor' WHERE id = 101 AND tenant_id = 1"))
        conn.execute(text("UPDATE users SET is_active = true, role = 'accountant' WHERE id = 102 AND tenant_id = 1"))
        conn.execute(text("UPDATE users SET is_active = true, role = 'receptionist' WHERE id = 103 AND tenant_id = 1"))
        conn.execute(text("UPDATE users SET is_active = true, role = 'assistant' WHERE id = 104 AND tenant_id = 1"))
        conn.execute(text("UPDATE users SET is_active = true, role = 'admin' WHERE id = 105 AND tenant_id = 1"))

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
                    name="Mona Separate",
                    name_search_normalized=normalize_patient_name_for_search("Mona Separate"),
                    phone="01022222222",
                    phone_search_hash=patient_phone_search_hash("01022222222"),
                    age=27,
                    assigned_doctor_id=101,
                    is_deleted=False,
                ),
            ]
        )
        session.flush()
        # Treatment 1000.00 EGP on Ahmed Visible (#1001) & separate 400.00 EGP on Mona Separate (#1002)
        session.add_all(
            [
                models.Treatment(
                    id=3001,
                    tenant_id=1,
                    patient_id=1001,
                    doctor_id=101,
                    procedure="Crown Restoration",
                    cost=Decimal("1000.00"),
                    discount=Decimal("0.00"),
                    date=datetime.now(timezone.utc).replace(tzinfo=None),
                    status="Done",
                    is_deleted=False,
                ),
                models.Treatment(
                    id=3002,
                    tenant_id=1,
                    patient_id=1002,
                    doctor_id=101,
                    procedure="Consultation",
                    cost=Decimal("400.00"),
                    discount=Decimal("0.00"),
                    date=datetime.now(timezone.utc).replace(tzinfo=None),
                    status="Done",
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
                name="Clinic Two Patient",
                name_search_normalized=normalize_patient_name_for_search("Clinic Two Patient"),
                phone="01999999999",
                phone_search_hash=patient_phone_search_hash("01999999999"),
                age=29,
                assigned_doctor_id=None,
                is_deleted=False,
            )
        )
        session.flush()
        conn.execute(text("SELECT setval('patients_id_seq', 3000, true)"))
        conn.execute(text("SELECT setval('treatments_id_seq', 3500, true)"))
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


async def _load_tenant_restore_epoch(
    factory: async_sessionmaker[AsyncSession], tenant_id: int
) -> int:
    async with factory() as s:
        await s.execute(
            text("SELECT set_config('rls.tenant_id', :tid, true)"),
            {"tid": str(tenant_id)},
        )
        epoch = await s.scalar(
            select(models.Tenant.restore_epoch).where(models.Tenant.id == tenant_id)
        )
        if epoch is None:
            raise RuntimeError(f"Missing authoritative restore_epoch for tenant {tenant_id}")
        return int(epoch)


def _v2_financial_confirm_headers(
    *, idempotency_key: str, restore_epoch: int
) -> dict[str, str]:
    return {
        "X-Client-Contract-Version": "2",
        "Idempotency-Key": idempotency_key,
        "X-Tenant-Restore-Epoch": str(restore_epoch),
    }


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
            headers={"Authorization": "Bearer synthetic-t026-token"},
        ) as client:
            yield client
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_t026_contract_registry_money_and_handler_seal(pg_t026_env):
    """Only create_payment is newly added, exact Decimal money parsing works, and direct handler writes fail closed."""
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
    spec = PRODUCTION_ACTION_WRITER_REGISTRY.get("create_payment")
    assert spec is not None
    assert spec.writer_version == "t026-v1"
    assert spec.supports_commit_false is True
    assert spec.no_internal_commit is True
    assert spec.no_external_io is True
    assert spec.reviewed is True
    assert SUPPLIER_COMPOSABILITY_INVENTORY["create_payment"].target_card == "T026"

    assert parse_exact_egp_money("250.50") == Decimal("250.50")
    assert parse_exact_egp_money("٢٥٠٫٥٠ ج.م") == Decimal("250.50")
    assert parse_exact_egp_money("1٬250٫75 جنيه") == Decimal("1250.75")
    assert extract_author_payment_amount("سجل دفعة ٢٠٠٫٥٠ جنيه للمريض رقم 1001") == (
        "exact",
        Decimal("200.50"),
    )
    assert extract_author_payment_amount("سجل دفعة 100 USD") == ("unsupported_currency", None)
    assert extract_author_payment_amount("سجل دفعة 200 أو 300 جنيه") == ("ambiguous", None)

    for bad_val in (True, False, 0, -5, "10.123", "$50", "100 SAR", "1e3", "NaN", float("inf")):
        with pytest.raises((ValueError, ValidationError)):
            CreatePaymentInput(patient_name="Ahmed Visible", amount=bad_val)

    with pytest.raises(ValidationError):
        CreatePaymentInput(
            patient_name="Ahmed Visible",
            amount="250.50",
            doctor_id=101,
        )

    validated = CreatePaymentInput(patient_name="Ahmed Visible", amount="250.5")
    assert validated.amount == Decimal("250.50")
    assert validated.model_dump(mode="json")["amount"] == "250.50"

    engine = create_async_engine(pg_t026_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        rec = await _load_user(factory, 103, 1)
        async with factory() as s:
            await s.execute(
                text("SELECT set_config('rls.tenant_id', '1', true), set_config('rls.user_id', '103', true)")
            )
            direct_res = await FinanceHandler(s, rec).create_payment(
                {"patient_name": "Ahmed Visible", "amount": "250.00"}
            )
            assert direct_res["error"] == "confirmation_required"
            assert direct_res["confirmation_required"] is True
            assert (await s.scalar(select(func.count(models.Payment.id)))) == 0
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t026_independent_canonical_balance_parity_and_decimal_precision(
    pg_t026_env, monkeypatch
):
    """Invoice 1000 - manual 300 - confirmed AI 200 == 500 with audit, outbox, and zero float drift."""
    engine = create_async_engine(pg_t026_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        acct = await _load_user(factory, 102, 1)
        rec = await _load_user(factory, 103, 1)

        # 1. Baseline canonical invoice is 1000.00 EGP due
        async with _http_client_for_user(factory, acct) as acct_client:
            inv0 = await acct_client.get("/api/v1/patients/1001/invoice")
            assert inv0.status_code == 200, inv0.text
            t0 = inv0.json()["data"]["totals"]
            assert Decimal(str(t0["net_total"])) == Decimal("1000.00")
            assert Decimal(str(t0["paid_total"])) == Decimal("0.00")
            assert Decimal(str(t0["remaining_total"])) == Decimal("1000.00")

            # 2. Manual payment 300.00 via canonical POST /api/v1/payments -> remaining 700.00
            manual_res = await acct_client.post(
                "/api/v1/payments",
                json={
                    "patient_id": 1001,
                    "amount": "300.00",
                    "notes": "Manual desk payment",
                    "expected_clinic_file_number": "unassigned",
                },
                headers={
                    "Idempotency-Key": "t026-manual-300",
                    "X-Client-Contract-Version": "2",
                },
            )
            assert manual_res.status_code == 200, manual_res.text

            inv1 = await acct_client.get("/api/v1/patients/1001/invoice")
            assert inv1.status_code == 200
            t1 = inv1.json()["data"]["totals"]
            assert Decimal(str(t1["paid_total"])) == Decimal("300.00")
            assert Decimal(str(t1["remaining_total"])) == Decimal("700.00")

        # 3. AI confirmed payment draft (Arabic-Indic 200 + receipt note) -> preview & due 700.00
        mock_create = AsyncMock(
            side_effect=[
                _completion(
                    json.dumps(
                        {
                            "tool": "create_payment",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "amount": "200.00",
                                "notes": "إيصال نقدي 77",
                            },
                        }
                    )
                ),
                _completion(
                    json.dumps({"tool": "response", "message": "التأكيد النصي لا يسجل دفعة."})
                ),
            ]
        )
        agent = AIAgent()
        agent.client = make_async_test_double(mock_create)
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        async with _http_client_for_user(factory, rec) as rec_client:
            conv = await rec_client.post(
                "/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001}
            )
            assert conv.status_code == 201
            cid = conv.json()["data"]["id"]

            send_res = await rec_client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": "سجل دفعة ٢٠٠ جنيه مع ملاحظة إيصال نقدي #77",
                    "client_request_id": "t026-pay-200",
                },
            )
            assert send_res.status_code == 200, send_res.text
            draft = send_res.json()["data"]["action_drafts"][0]
            aid = draft["action_id"]
            assert draft["tool_name"] == "create_payment"
            assert draft["state"] == "ready"
            assert draft["patient_id"] == 1001
            assert draft["patient_name"] == "Ahmed Visible"
            assert draft["amount"] == "200.00"
            assert draft["currency"] == "EGP"
            assert draft["payment_notes"] == "إيصال نقدي 77"
            assert draft["current_patient_due"] == "700.00"
            assert draft["saved"] is False
            assert draft["executed"] is False

            # Natural-language confirmation NEVER executes a payment write
            nl_res = await rec_client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={"text": "نعم أكد الدفعة الآن", "client_request_id": "t026-nl-ack"},
            )
            assert nl_res.status_code == 200
            assert (nl_res.json()["data"].get("data") or {}).get("saved") is not True

            # Confirm explicitly
            t1_epoch = await _load_tenant_restore_epoch(factory, rec.tenant_id)
            conf_res = await rec_client.post(
                f"/api/v1/ai/actions/{aid}/confirm",
                headers=_v2_financial_confirm_headers(
                    idempotency_key="t026-conf-200",
                    restore_epoch=t1_epoch,
                ),
                json={
                    "version": 1,
                    "challenge": draft["confirmation_challenge"],
                    "idempotency_key": "t026-conf-200",
                },
            )
            assert conf_res.status_code == 200, conf_res.text
            c_data = conf_res.json()["data"]
            assert c_data["saved"] is True
            assert c_data["executed"] is True
            assert c_data["state"] == "succeeded"
            assert c_data["execution_status"] == "succeeded"
            assert c_data["target_entity_type"] == "payment"
            created_payment_id = int(c_data["target_entity_id"])

            # Fresh GET after commit publishes canonical 500.00 remaining due
            after_get = await rec_client.get(f"/api/v1/ai/actions/{aid}")
            assert after_get.status_code == 200
            assert after_get.json()["data"]["state"] == "succeeded"
            assert after_get.json()["data"]["current_patient_due"] == "500.00"

            # Canonical invoice & Mona's independent invoice check (remaining == 500.00, Mona untouched at 400.00)
            inv2 = await rec_client.get("/api/v1/patients/1001/invoice")
            assert inv2.status_code == 200
            t2 = inv2.json()["data"]["totals"]
            assert Decimal(str(t2["net_total"])) == Decimal("1000.00")
            assert Decimal(str(t2["paid_total"])) == Decimal("500.00")
            assert Decimal(str(t2["remaining_total"])) == Decimal("500.00")

            mona_inv = await rec_client.get("/api/v1/patients/1002/invoice")
            assert mona_inv.status_code == 200
            assert Decimal(str(mona_inv.json()["data"]["totals"]["remaining_total"])) == Decimal("400.00")

            # Verify exact PG tables (Payment, AuditLog attributed to receptionist rec, DomainEvent)
            async with factory() as verify_db:
                await verify_db.execute(
                    text("SELECT set_config('rls.tenant_id', '1', true), set_config('rls.user_id', '103', true)")
                )
                pay_row = (
                    await verify_db.execute(
                        select(models.Payment).where(models.Payment.id == created_payment_id)
                    )
                ).scalars().one()
                assert pay_row.amount == Decimal("200.00")
                assert pay_row.patient_id == 1001
                assert pay_row.doctor_id == 101
                assert pay_row.notes == "إيصال نقدي 77"

                due_svc = await FinanceSummaryService(verify_db, 1).get_current_patient_debt(
                    patient_id=1001
                )
                assert due_svc == Decimal("500.00")

                audit_row = (
                    await verify_db.execute(
                        select(models.AuditLog).where(
                            models.AuditLog.entity_type == "payment",
                            models.AuditLog.entity_id == created_payment_id,
                        )
                    )
                ).scalars().one()
                assert audit_row.action == "create"
                assert audit_row.performed_by_id == 103
                assert audit_row.performed_by_username == rec.username

                ev_row = (
                    await verify_db.execute(
                        select(models.DomainEvent).where(
                            models.DomainEvent.event_type == "payment.created",
                            models.DomainEvent.aggregate_id == str(created_payment_id),
                        )
                    )
                ).scalars().one()
                assert ev_row.payload["patient_id"] == 1001
                assert ev_row.payload["amount"] == "200.00"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t026_provider_guesses_ambiguous_money_and_patch_reversion(
    pg_t026_env, monkeypatch
):
    """Provider-guessed patient/amount cannot target payments; ambiguous/invalid money fails; PATCH fractional Arabic decimals."""
    engine = create_async_engine(pg_t026_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        rec = await _load_user(factory, 103, 1)
        mock_create = AsyncMock(
            side_effect=[
                # 1. General chat without author patient: provider guesses Ahmed Visible -> stripped!
                _completion(
                    json.dumps(
                        {
                            "tool": "create_payment",
                            "parameters": {"patient_name": "Ahmed Visible", "amount": 150},
                        }
                    )
                ),
                # 2. Bound patient without author amount: provider guesses 999 -> stripped!
                _completion(
                    json.dumps(
                        {
                            "tool": "create_payment",
                            "parameters": {"patient_name": "Ahmed Visible", "amount": 999},
                        }
                    )
                ),
                # 3. Conflicting amount (author 200 vs provider 250) -> rejected
                _completion(
                    json.dumps(
                        {
                            "tool": "create_payment",
                            "parameters": {"patient_name": "Ahmed Visible", "amount": 250},
                        }
                    )
                ),
                # 4. Unsupported currency USD -> rejected
                _completion(
                    json.dumps(
                        {
                            "tool": "create_payment",
                            "parameters": {"patient_name": "Ahmed Visible", "amount": 100},
                        }
                    )
                ),
                # 5. Ambiguous amount -> rejected
                _completion(
                    json.dumps(
                        {
                            "tool": "create_payment",
                            "parameters": {"patient_name": "Ahmed Visible", "amount": 200},
                        }
                    )
                ),
                # 6. Model-injected doctor_id/commission -> rejected by schema or prep
                _completion(
                    json.dumps(
                        {
                            "tool": "create_payment",
                            "parameters": {
                                "patient_name": "Ahmed Visible",
                                "amount": 125,
                                "doctor_id": 101,
                            },
                        }
                    )
                ),
            ]
        )
        agent = AIAgent()
        agent.client = make_async_test_double(mock_create)
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        async with _http_client_for_user(factory, rec) as client:
            # General conv: provider guesses patient -> state=collecting, patient_id=None, patient_name=None
            g_conv = await client.post("/api/v1/ai/conversations", json={"kind": "general"})
            gcid = g_conv.json()["data"]["id"]
            g_res = await client.post(
                f"/api/v1/ai/conversations/{gcid}/send",
                json={"text": "سجل دفعة 150 جنيه", "client_request_id": "t026-guess-pat"},
            )
            assert g_res.status_code == 200, g_res.text
            g_draft = g_res.json()["data"]["action_drafts"][0]
            assert g_draft["state"] == "collecting"
            assert g_draft["patient_id"] is None
            assert g_draft["patient_name"] is None
            assert g_draft["confirmation_eligible"] is False
            assert "patient_required" in g_draft["warnings"]

            # PATCH patient_name alone without patient_id MUST fail 422
            bad_name_patch = await client.patch(
                f"/api/v1/ai/actions/{g_draft['action_id']}",
                json={"version": 1, "parameters": {"patient_name": "Ahmed Visible"}},
            )
            assert bad_name_patch.status_code == 422

            # PATCH binding authoritative patient_id=1001 + Arabic fractional decimal '٢٥٠٫٧٥' promotes v2 ready
            bind_patch = await client.patch(
                f"/api/v1/ai/actions/{g_draft['action_id']}",
                json={
                    "version": 1,
                    "patient_id": 1001,
                    "parameters": {"amount": "٢٥٠٫٧٥", "notes": "Arabic frac"},
                },
            )
            assert bind_patch.status_code == 200, bind_patch.text
            v2 = bind_patch.json()["data"]
            assert v2["version"] == 2
            assert v2["state"] == "ready"
            assert v2["patient_id"] == 1001
            assert v2["patient_name"] == "Ahmed Visible"
            assert v2["amount"] == "250.75"
            assert v2["parameters"]["amount"] == "250.75"
            assert v2["current_patient_due"] == "1000.00"

            # Rejected fractional >2dp on PATCH
            over_prec = await client.patch(
                f"/api/v1/ai/actions/{g_draft['action_id']}",
                json={"version": 2, "parameters": {"amount": "10.123"}},
            )
            assert over_prec.status_code == 422

            # Patient-bound conv: author omits amount -> provider guess 999 stripped!
            p_conv = await client.post(
                "/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001}
            )
            pcid = p_conv.json()["data"]["id"]
            no_amt = await client.post(
                f"/api/v1/ai/conversations/{pcid}/send",
                json={"text": "عايز أسجل دفعة للمريض", "client_request_id": "t026-guess-amt"},
            )
            assert no_amt.status_code == 200, no_amt.text
            p_draft = no_amt.json()["data"]["action_drafts"][0]
            assert p_draft["state"] == "collecting"
            assert p_draft["amount"] is None
            assert p_draft["confirmation_eligible"] is False
            assert "amount_required" in p_draft["warnings"]

            # Conflicting amount / USD / ambiguous / model-inferred doctor_id -> all fail cleanly without ready draft
            for cid_req, msg, exp_err in (
                ("t026-conflict", "سجل دفعة 200 جنيه", "conflicting_payment_amount"),
                ("t026-usd", "سجل دفعة 100 USD", "unsupported_currency"),
                ("t026-ambig", "سجل دفعة 200 أو 300 جنيه", "ambiguous_payment_amount"),
                ("t026-doc", "سجل دفعة 125 جنيه", "validation_error"),
            ):
                r = await client.post(
                    f"/api/v1/ai/conversations/{pcid}/send",
                    json={"text": msg, "client_request_id": cid_req},
                )
                assert r.status_code == 200, r.text
                env = r.json()["data"]
                assert env["success"] is False, (cid_req, env)
                assert env["error"] == exp_err, (cid_req, env)

            # Confirm v2 Arabic fractional 250.75 payment and check exact PG storage
            t1_epoch = await _load_tenant_restore_epoch(factory, rec.tenant_id)
            c_res = await client.post(
                f"/api/v1/ai/actions/{g_draft['action_id']}/confirm",
                headers=_v2_financial_confirm_headers(
                    idempotency_key="t026-arabic-25075",
                    restore_epoch=t1_epoch,
                ),
                json={
                    "version": 2,
                    "challenge": v2["confirmation_challenge"],
                    "idempotency_key": "t026-arabic-25075",
                },
            )
            assert c_res.status_code == 200, c_res.text
            assert c_res.json()["data"]["saved"] is True

            # Stale v1 challenge cannot confirm anymore
            stale = await client.post(
                f"/api/v1/ai/actions/{g_draft['action_id']}/confirm",
                headers=_v2_financial_confirm_headers(
                    idempotency_key="t026-stale-try",
                    restore_epoch=t1_epoch,
                ),
                json={
                    "version": 1,
                    "challenge": "stale-challenge-token-123456",
                    "idempotency_key": "t026-stale-try",
                },
            )
            assert stale.status_code == 409

        async with factory() as verify_db:
            await verify_db.execute(
                text("SELECT set_config('rls.tenant_id', '1', true), set_config('rls.user_id', '103', true)")
            )
            pays = (await verify_db.execute(select(models.Payment))).scalars().all()
            assert len(pays) == 1
            assert pays[0].amount == Decimal("250.75")
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t026_rbac_cross_tenant_and_live_revocation(
    pg_t026_env, monkeypatch
):
    """Doctor/assistant roles and cross-tenant selections fail; live capability/role/clinic revocation blocks confirm."""
    engine = create_async_engine(pg_t026_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        doc1 = await _load_user(factory, 101, 1)
        rec = await _load_user(factory, 103, 1)
        asst = await _load_user(factory, 104, 1)
        rec_c2 = await _load_user(factory, 201, 2)

        mock_create = AsyncMock(
            return_value=_completion(
                json.dumps(
                    {
                        "tool": "create_payment",
                        "parameters": {"patient_name": "Ahmed Visible", "amount": 200},
                    }
                )
            )
        )
        agent = AIAgent()
        agent.client = make_async_test_double(mock_create)
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        # Doctor cannot create payment drafts via AI
        async with _http_client_for_user(factory, doc1) as doc_client:
            d_conv = await doc_client.post(
                "/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001}
            )
            d_send = await doc_client.post(
                f"/api/v1/ai/conversations/{d_conv.json()['data']['id']}/send",
                json={"text": "سجل دفعة 200 جنيه", "client_request_id": "t026-doc-deny"},
            )
            assert d_send.status_code == 200
            assert d_send.json()["data"]["success"] is False

        # Assistant cannot create payment drafts via AI
        async with _http_client_for_user(factory, asst) as asst_client:
            a_conv = await asst_client.post(
                "/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001}
            )
            if a_conv.status_code == 201:
                a_send = await asst_client.post(
                    f"/api/v1/ai/conversations/{a_conv.json()['data']['id']}/send",
                    json={"text": "سجل دفعة 200 جنيه", "client_request_id": "t026-asst-deny"},
                )
                assert a_send.json()["data"]["success"] is False

        # Receptionist creates ready draft, tests cross-tenant isolation & live revocations
        async with _http_client_for_user(factory, rec) as rec_client:
            conv = await rec_client.post(
                "/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001}
            )
            cid = conv.json()["data"]["id"]
            s_res = await rec_client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={"text": "سجل دفعة 200 جنيه", "client_request_id": "t026-rev-1"},
            )
            draft = s_res.json()["data"]["action_drafts"][0]
            aid = draft["action_id"]
            chal = draft["confirmation_challenge"]

            # Cross-tenant PATCH onto Clinic 2 patient fails 403/404
            xt_patch = await rec_client.patch(
                f"/api/v1/ai/actions/{aid}",
                json={"version": 1, "patient_id": 2001, "parameters": {"amount": "200.00"}},
            )
            assert xt_patch.status_code in (403, 404, 409)

            t1_epoch = await _load_tenant_restore_epoch(factory, rec.tenant_id)
            t2_epoch = await _load_tenant_restore_epoch(factory, rec_c2.tenant_id)

            # Live revocation 1: billing commercial capability disabled on plan -> confirm returns 403
            admin_eng = create_engine(pg_t026_env["admin_url"], future=True)
            with admin_eng.begin() as conn:
                conn.execute(
                    text("UPDATE subscription_plans SET features = :f WHERE id = 1"),
                    {"f": json.dumps({"clinical": True, "billing": False})},
                )
            rev_cap = await rec_client.post(
                f"/api/v1/ai/actions/{aid}/confirm",
                headers=_v2_financial_confirm_headers(
                    idempotency_key="t026-rev-cap",
                    restore_epoch=t1_epoch,
                ),
                json={"version": 1, "challenge": chal, "idempotency_key": "t026-rev-cap"},
            )
            assert rev_cap.status_code == 403

            # Restore capability, revoke actor role to doctor -> confirm returns 403
            with admin_eng.begin() as conn:
                conn.execute(
                    text("UPDATE subscription_plans SET features = :f WHERE id = 1"),
                    {"f": json.dumps({"clinical": True, "billing": True})},
                )
                conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
                conn.execute(text("UPDATE users SET role = 'doctor' WHERE id = 103 AND tenant_id = 1"))
            rev_role = await rec_client.post(
                f"/api/v1/ai/actions/{aid}/confirm",
                headers=_v2_financial_confirm_headers(
                    idempotency_key="t026-rev-role",
                    restore_epoch=t1_epoch,
                ),
                json={"version": 1, "challenge": chal, "idempotency_key": "t026-rev-role"},
            )
            assert rev_role.status_code == 403
            admin_eng.dispose()

        # Cross-tenant user from Clinic 2 cannot confirm Clinic 1 draft
        async with _http_client_for_user(factory, rec_c2) as c2_client:
            xt_conf = await c2_client.post(
                f"/api/v1/ai/actions/{aid}/confirm",
                headers=_v2_financial_confirm_headers(
                    idempotency_key="t026-xt-confirm",
                    restore_epoch=t2_epoch,
                ),
                json={"version": 1, "challenge": chal, "idempotency_key": "t026-xt-confirm"},
            )
            assert xt_conf.status_code in (403, 404)

        async with factory() as verify_db:
            await verify_db.execute(
                text("SELECT set_config('rls.tenant_id', '1', true), set_config('rls.user_id', '103', true)")
            )
            assert (await verify_db.scalar(select(func.count(models.Payment.id)))) == 0
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t026_fault_before_commit_replay_and_concurrent_confirmations(
    pg_t026_env, monkeypatch
):
    """Fault before commit rolls back atomically; duplicate replay & concurrent confirms never double-charge."""
    engine = create_async_engine(pg_t026_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        rec = await _load_user(factory, 103, 1)
        mock_create = AsyncMock(
            return_value=_completion(
                json.dumps(
                    {
                        "tool": "create_payment",
                        "parameters": {"patient_name": "Ahmed Visible", "amount": 200},
                    }
                )
            )
        )
        agent = AIAgent()
        agent.client = make_async_test_double(mock_create)
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        async with _http_client_for_user(factory, rec) as client:
            conv = await client.post(
                "/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001}
            )
            cid = conv.json()["data"]["id"]
            s_res = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={"text": "سجل دفعة 200 جنيه", "client_request_id": "t026-fault-1"},
            )
            draft = s_res.json()["data"]["action_drafts"][0]
            aid = draft["action_id"]
            chal = draft["confirmation_challenge"]

            # 1. Fault injected before commit -> zero Payment, zero AuditLog, zero DomainEvent, fresh draft for retry
            from backend.services.event_service import EventService

            orig_emit = EventService.emit_event

            def _boom(*args, **kwargs):
                raise RuntimeError("synthetic_fault_before_commit")

            monkeypatch.setattr(EventService, "emit_event", staticmethod(_boom))
            fault_epoch = await _load_tenant_restore_epoch(factory, rec.tenant_id)
            fault_key = str(uuid.uuid4())
            with pytest.raises(RuntimeError, match="synthetic_fault_before_commit"):
                await client.post(
                    f"/api/v1/ai/actions/{aid}/confirm",
                    headers=_v2_financial_confirm_headers(
                        idempotency_key=fault_key,
                        restore_epoch=fault_epoch,
                    ),
                    json={"version": 1, "challenge": chal, "idempotency_key": fault_key},
                )
            monkeypatch.setattr(EventService, "emit_event", orig_emit)

            # Verify zero leaked payment / audit / event / execution and canonical due remains 1000.00
            after_fault_get = await client.get(f"/api/v1/ai/actions/{aid}")
            assert after_fault_get.status_code == 200
            assert after_fault_get.json()["data"]["state"] == "ready"
            assert after_fault_get.json()["data"]["saved"] is False
            assert after_fault_get.json()["data"]["current_patient_due"] == "1000.00"

            async with factory() as chk_db:
                await chk_db.execute(
                    text("SELECT set_config('rls.tenant_id', '1', true), set_config('rls.user_id', '103', true)")
                )
                assert (await chk_db.scalar(select(func.count(models.Payment.id)))) == 0
                assert (await chk_db.scalar(select(func.count(models.AuditLog.id)))) == 0
                assert (await chk_db.scalar(select(func.count(models.DomainEvent.id)))) == 0

            # 2. Issue a fresh ready draft, test concurrent confirms -> at most ONE Payment row
            s_res2 = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={"text": "سجل دفعة 200 جنيه", "client_request_id": "t026-conc-send"},
            )
            draft2 = s_res2.json()["data"]["action_drafts"][0]
            aid2 = draft2["action_id"]
            chal2 = draft2["confirmation_challenge"]
            calls_before = mock_create.await_count
            conc_epoch = await _load_tenant_restore_epoch(factory, rec.tenant_id)

            r1, r2 = await asyncio.gather(
                client.post(
                    f"/api/v1/ai/actions/{aid2}/confirm",
                    headers=_v2_financial_confirm_headers(
                        idempotency_key="t026-conc-k1",
                        restore_epoch=conc_epoch,
                    ),
                    json={"version": 1, "challenge": chal2, "idempotency_key": "t026-conc-k1"},
                ),
                client.post(
                    f"/api/v1/ai/actions/{aid2}/confirm",
                    headers=_v2_financial_confirm_headers(
                        idempotency_key="t026-conc-k2",
                        restore_epoch=conc_epoch,
                    ),
                    json={"version": 1, "challenge": chal2, "idempotency_key": "t026-conc-k2"},
                ),
            )
            statuses = sorted([r1.status_code, r2.status_code])
            assert statuses in ([200, 200], [200, 409]), (r1.text, r2.text)

            # Exact duplicate replay after simulated restart (cleared state_manager) -> same result, zero second payment
            state_manager._sessions.clear()
            winner_key = (
                "t026-conc-k1"
                if (r1.status_code == 200 and r1.json()["data"].get("saved"))
                else "t026-conc-k2"
            )
            winner_eid = (
                r1.json()["data"]["execution_id"]
                if winner_key == "t026-conc-k1"
                else r2.json()["data"]["execution_id"]
            )
            replay = await client.post(
                f"/api/v1/ai/actions/{aid2}/confirm",
                headers=_v2_financial_confirm_headers(
                    idempotency_key=winner_key,
                    restore_epoch=conc_epoch,
                ),
                json={"version": 1, "challenge": chal2, "idempotency_key": winner_key},
            )
            assert replay.status_code == 200, replay.text
            rep_data = replay.json()["data"]
            assert rep_data["replayed"] is True
            assert rep_data["saved"] is True
            assert rep_data["execution_id"] == winner_eid
            assert mock_create.await_count == calls_before

        async with factory() as final_db:
            await final_db.execute(
                text("SELECT set_config('rls.tenant_id', '1', true), set_config('rls.user_id', '103', true)")
            )
            assert (await final_db.scalar(select(func.count(models.Payment.id)))) == 1
            assert (await final_db.scalar(select(func.count(models.AuditLog.id)))) == 1
            assert (await final_db.scalar(select(func.count(models.DomainEvent.id)))) == 1
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t026_affirmative_intent_separator_bounds_and_raw_http_patch_precision(
    pg_t026_env, monkeypatch
):
    """Enforce affirmative payment intent, distinct grouping/decimal syntax, bounds, and lossless HTTP PATCH."""
    # 1. Exact PositiveMoney boundary & grouping/decimal separation parity
    assert parse_exact_egp_money("999999999999.99") == Decimal("999999999999.99")
    assert parse_exact_egp_money("1,000.50") == Decimal("1000.50")
    assert parse_exact_egp_money("1٬250٫75") == Decimal("1250.75")
    assert parse_exact_egp_money(Decimal("10." + "0" * 50)) == Decimal("10.00")
    for bad in (
        "9" * 40,
        "1000000000000.00",
        "١٢٬٣٤",
        "12,34",
        "0,500",
        "1,2345",
        "9.999999999999999999",
        "10.000000000000000000000000000001",
        Decimal("10.000000000000000000000000000001"),
        Decimal("1e999999"),
    ):
        with pytest.raises(ValueError):
            parse_exact_egp_money(bad)

    # 2. Affirmative payment write intent, mixed-case/unknown currencies, and unsupported instructions
    assert extract_author_payment_amount("Record a payment of 200 EGP.") == (
        "exact",
        Decimal("200.00"),
    )
    assert extract_author_payment_amount("Do not record a payment of 200 EGP.")[0] == "non_affirmative"
    assert extract_author_payment_amount("لا تسجل دفعة 200 جنيه")[0] == "non_affirmative"
    assert extract_author_payment_amount("If approved, record 200 EGP")[0] == "non_affirmative"
    assert extract_author_payment_amount("Should we record a payment of 200 EGP?")[0] == "non_affirmative"
    assert extract_author_payment_amount("Show the payment of 200 EGP.")[0] == "non_write_instruction"
    assert extract_author_payment_amount("The last payment was 200 EGP.")[0] == "non_write_instruction"
    assert extract_author_payment_amount("اعرض الدفعة السابقة 200 جنيه")[0] == "non_write_instruction"
    assert extract_author_payment_amount("The patient is 32 years old.") == ("none", None)
    assert extract_author_payment_amount("The patient is 32 years old. Record a payment.") == ("none", None)
    assert extract_author_payment_amount("Record a payment of 100 CAD.") == ("unsupported_currency", None)
    assert extract_author_payment_amount("Record a payment of 100 Bdt.") == ("unsupported_currency", None)
    assert extract_author_payment_amount("Record a payment of Bdt 100.") == ("unsupported_currency", None)
    assert extract_author_payment_amount("Record a payment of 100 cop.") == ("unsupported_currency", None)
    assert extract_author_payment_amount("Record a payment of 100 bucks.") == ("unsupported_currency", None)
    assert extract_author_payment_amount("Record a payment of 200 EGP dated 2026-01-15.") == (
        "unsupported_instruction",
        None,
    )
    assert extract_author_payment_amount("Allocate 200 EGP to invoice #5.") == (
        "unsupported_instruction",
        None,
    )
    assert extract_author_payment_amount("سجل دفعة 200 جنيه بتاريخ 2026-01-15") == (
        "unsupported_instruction",
        None,
    )
    assert extract_author_payment_amount("سجل دفعة 200 للفاتورة رقم 5") == (
        "unsupported_instruction",
        None,
    )
    assert extract_author_payment_amount('Patient said "record a payment of 200 EGP".')[0] == (
        "non_write_instruction"
    )
    assert extract_author_payment_amount("Doctor noted we should record a payment of 200 EGP.")[0] == (
        "non_write_instruction"
    )
    assert extract_author_payment_amount("Record a payment. The remaining balance is 200 EGP.") == (
        "none",
        None,
    )
    assert extract_author_payment_amount("Record a payment for the patient in room 32.") == (
        "none",
        None,
    )
    assert extract_author_payment_amount(
        "Record a payment of 200 EGP. Actually make it 150 EGP."
    ) == ("none", None)
    assert extract_author_payment_amount(
        "سجل دفعة ٢٠٠ جنيه. المبلغ الصحيح ١٥٠ جنيه."
    ) == ("none", None)
    assert extract_author_payment_amount("سجل دفعة للمريض في غرفة 32") == ("none", None)
    assert extract_author_payment_amount("سجل دفعة للمريض رقم 1001 بمبلغ 250 جنيه") == (
        "exact",
        Decimal("250.00"),
    )

    # 3. Live HTTP PG14 verification across both conversation send & legacy /ai/query + raw HTTP PATCH
    engine = create_async_engine(pg_t026_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        rec = await _load_user(factory, 103, 1)
        mock_create = AsyncMock(
            side_effect=[
                _completion(json.dumps({"tool": "create_payment", "parameters": {"patient_name": "Ahmed Visible", "amount": "200.00"}})),
                _completion(json.dumps({"tool": "create_payment", "parameters": {"patient_name": "Ahmed Visible", "amount": "200.00"}})),
                _completion(json.dumps({"tool": "create_payment", "parameters": {"patient_name": "Ahmed Visible", "amount": "100.00"}})),
                _completion(json.dumps({"tool": "create_payment", "parameters": {"patient_name": "Ahmed Visible", "amount": "200.00"}})),
                _completion(json.dumps({"tool": "create_payment", "parameters": {"patient_name": "Ahmed Visible", "amount": "32.00"}})),
                _completion(json.dumps({"tool": "create_payment", "parameters": {"patient_name": "Ahmed Visible", "amount": "200.00"}})),
                _completion(json.dumps({"tool": "create_payment", "parameters": {"patient_name": "Ahmed Visible", "amount": "200.00"}})),
                _completion(json.dumps({"tool": "create_payment", "parameters": {"patient_name": "Ahmed Visible", "amount": "200.00"}})),
                _completion(json.dumps({"tool": "create_payment", "parameters": {"patient_name": "Ahmed Visible", "amount": "200.00"}})),
                _completion(json.dumps({"tool": "create_payment", "parameters": {"patient_name": "Ahmed Visible", "amount": "32.00"}})),
                _completion(json.dumps({"tool": "create_payment", "parameters": {"patient_name": "Ahmed Visible", "amount": "32.00"}})),
                _completion(json.dumps({"tool": "create_payment", "parameters": {"patient_name": "Ahmed Visible", "amount": "200.00"}})),
                _completion(json.dumps({"tool": "create_payment", "parameters": {"patient_name": "Ahmed Visible", "amount": "100.00"}})),
            ]
        )
        agent = AIAgent()
        agent.client = make_async_test_double(mock_create)
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        async with _http_client_for_user(factory, rec) as client:
            conv = await client.post(
                "/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001}
            )
            cid = conv.json()["data"]["id"]

            for req_id, prompt_text in (
                ("t026-edge-show", "Show the payment of 200 EGP."),
                ("t026-edge-hist", "The last payment was 200 EGP."),
                ("t026-edge-bdt", "Record a payment of 100 Bdt."),
                ("t026-edge-neg", "Do not record a payment of 200 EGP."),
                ("t026-edge-age", "The patient is 32 years old."),
                ("t026-edge-date", "Record a payment of 200 EGP dated 2026-01-15."),
                ("t026-edge-inv", "Allocate 200 EGP to invoice #5."),
                ("t026-edge-quoted", 'Patient said "record a payment of 200 EGP".'),
                ("t026-edge-bal", "Record a payment. The remaining balance is 200 EGP."),
            ):
                res = await client.post(
                    f"/api/v1/ai/conversations/{cid}/send",
                    json={"text": prompt_text, "client_request_id": req_id},
                )
                assert res.status_code == 200, (req_id, res.text)
                assert not any(
                    d["confirmation_eligible"] for d in res.json()["data"]["action_drafts"]
                ), (req_id, res.text)

            # Amount-less command with room number leaves draft collecting (no inferred amount 32)
            # and lets operator supply the exact amount via versioned PATCH.
            room_res = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={"text": "Record a payment for the patient in room 32.", "client_request_id": "t026-edge-room"},
            )
            assert room_res.status_code == 200, room_res.text
            room_draft = room_res.json()["data"]["action_drafts"][0]
            assert room_draft["state"] == "collecting"
            assert room_draft["confirmation_eligible"] is False
            assert room_draft["amount"] is None

            room_patch = await client.patch(
                f"/api/v1/ai/actions/{room_draft['action_id']}",
                content=json.dumps({"version": 1, "parameters": {"amount": "175.25"}}),
                headers={"Content-Type": "application/json"},
            )
            assert room_patch.status_code == 200, room_patch.text
            assert room_patch.json()["data"]["state"] == "ready"
            assert room_patch.json()["data"]["confirmation_eligible"] is True
            assert room_patch.json()["data"]["amount"] == "175.25"

            room_ar_res = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={"text": "سجل دفعة للمريض في غرفة 32", "client_request_id": "t026-edge-room-ar"},
            )
            assert room_ar_res.status_code == 200, room_ar_res.text
            assert not any(
                d["confirmation_eligible"] for d in room_ar_res.json()["data"]["action_drafts"]
            ), room_ar_res.text

            ok_res = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={"text": "Record a payment of 200 EGP.", "client_request_id": "t026-edge-ok"},
            )
            assert ok_res.status_code == 200, ok_res.text
            draft = ok_res.json()["data"]["action_drafts"][0]
            aid = draft["action_id"]
            assert draft["confirmation_eligible"] is True
            assert draft["amount"] == "200.00"

            # Legacy /api/v1/ai/query enforces identical Bdt rejection without EGP fallback
            q_bdt = await client.post(
                "/api/v1/ai/query",
                json={
                    "text": "Record a payment of 100 Bdt.",
                    "conversation_id": cid,
                    "idempotency_key": "t026-query-bdt",
                },
            )
            assert q_bdt.status_code == 200
            assert q_bdt.json()["success"] is False

            # Raw JSON PATCH with overprecision number, extreme exponent, or malformed grouping must fail 422
            for bad_json in (
                '{"version": 1, "parameters": {"amount": 9.999999999999999999}}',
                '{"version": 1, "parameters": {"amount": 10.005}}',
                '{"version": 1, "parameters": {"amount": 1e1000000}}',
                '{"version": 1, "parameters": {"amount": ' + ("9" * 40) + "}}",
                '{"version": 1, "parameters": {"amount": "١٢٬٣٤"}}',
            ):
                p_res = await client.patch(
                    f"/api/v1/ai/actions/{aid}",
                    content=bad_json,
                    headers={"Content-Type": "application/json"},
                )
                assert p_res.status_code == 422, (bad_json, p_res.text)

            cur = await client.get(f"/api/v1/ai/actions/{aid}")
            assert cur.status_code == 200
            assert cur.json()["data"]["version"] == 1
            assert cur.json()["data"]["amount"] == "200.00"

            # Valid fractional JSON amount still works losslessly
            ok_patch = await client.patch(
                f"/api/v1/ai/actions/{aid}",
                content='{"version": 1, "parameters": {"amount": 250.5}}',
                headers={"Content-Type": "application/json"},
            )
            assert ok_patch.status_code == 200, ok_patch.text
            assert ok_patch.json()["data"]["version"] == 2
            assert ok_patch.json()["data"]["amount"] == "250.50"
    finally:
        await engine.dispose()
