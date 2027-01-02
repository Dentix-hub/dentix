"""Live PostgreSQL HTTP & service tests for T015 owner-scoped assistant conversations."""

from __future__ import annotations

import asyncio
import hashlib
import os
import uuid
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timezone
from typing import AsyncIterator, Iterator

import psycopg2
import pytest
from cryptography.fernet import Fernet
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session

from backend import models
from backend.core.tenancy import get_current_tenant_id
from backend.database import get_async_db
from backend.main import app
from backend.models.assistant import (
    AssistantActionDraft,
    AssistantConversation,
    AssistantDeletionRecord,
    AssistantExecution,
    AssistantMessage,
)
from backend.routers.auth.dependencies import get_current_user
from backend.scripts import preflight_migrations
from backend.services.assistant_storage import store_assistant_action_draft
from scripts.ops.synthetic_pg_harness import DisposablePostgresCluster, locate_pg_bin_dir


def _to_asyncpg_url(pg_url: str) -> str:
    if pg_url.startswith("postgresql+asyncpg://"):
        return pg_url
    if pg_url.startswith("postgres://"):
        return "postgresql+asyncpg://" + pg_url[len("postgres://") :]
    if pg_url.startswith("postgresql://"):
        return "postgresql+asyncpg://" + pg_url[len("postgresql://") :]
    return pg_url


def _resolve_pg_base_url() -> str | None:
    for key in ("TEST_DATABASE_URL", "DATABASE_URL"):
        candidate = os.environ.get(key, "")
        if candidate.startswith(("postgresql://", "postgres://")):
            return candidate
    if os.environ.get("DENTIX_REQUIRE_PG_TESTS") == "1":
        return "postgresql://postgres:postgres@localhost:5432/postgres"
    return None


def _has_local_pg15_binaries() -> bool:
    try:
        locate_pg_bin_dir(preferred_major=15, require_major=15)
        return True
    except RuntimeError:
        return False


def _create_temp_pg_db(base_url: str) -> tuple[str, str]:
    db_name = f"dentix_t015_{uuid.uuid4().hex[:10]}"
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
    role_name = "dentix_t015_restricted"
    role_pw = "dentix_t015_pw"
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
                text(f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {role_name}")
            )
            conn.execute(
                text(f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {role_name}")
            )
    finally:
        engine.dispose()

    without_scheme = db_url.split("://", 1)[1]
    host_and_db = without_scheme.split("@", 1)[1]
    return f"postgresql://{role_name}:{role_pw}@{host_and_db}"


@contextmanager
def _isolated_pg_t015_database(base_url: str) -> Iterator[tuple[str, str]]:
    if _has_local_pg15_binaries():
        # CI PG release-gate supplies a restricted app login with local PG15 binaries.
        # Use a disposable cluster for fixed fixture IDs and keep HTTP on its restricted role.
        with DisposablePostgresCluster(preferred_major=15, require_major=15) as cluster:
            cluster.run_migrations()
            cluster.provision_restricted_roles()
            yield cluster.owner_url, cluster.app_url
        return

    # Backend Tests + Security runs Postgres 15 as a service container without local server binaries.
    db_name, db_url = _create_temp_pg_db(base_url)
    try:
        _run_alembic_upgrade(db_url)
        restricted_url = _ensure_restricted_role(db_url)
        yield db_url, restricted_url
    finally:
        _drop_temp_pg_db(base_url, db_name)


@pytest.fixture(scope="module")
def pg_t015_env():
    base_url = _resolve_pg_base_url()
    if base_url is None:
        pytest.skip("PostgreSQL URL not configured for live T015 HTTP tests.")

    with _isolated_pg_t015_database(base_url) as (db_url, restricted_url):

        sync_engine = create_engine(db_url, future=True)
        with sync_engine.begin() as conn:
            session = Session(bind=conn)
            session.add_all(
                [
                    models.Tenant(id=1, name="Clinic One"),
                    models.Tenant(id=2, name="Clinic Two"),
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
                        username="patient_role_c1",
                        email="patient@c1.test",
                        hashed_password="x",
                        full_name="Patient Role",
                        role="patient",
                        is_active=True,
                    ),
                    models.Patient(
                        id=1001,
                        tenant_id=1,
                        name="Secret Patient Alpha",
                        phone="01011112222",
                        assigned_doctor_id=101,
                        is_deleted=False,
                    ),
                    models.Patient(
                        id=1002,
                        tenant_id=1,
                        name="Hidden Patient Beta",
                        phone="01033334444",
                        assigned_doctor_id=102,
                        is_deleted=False,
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
                        username="doc1_c2",
                        email="doc1@c2.test",
                        hashed_password="x",
                        full_name="Doc Two",
                        role="doctor",
                        patient_visibility_mode="all_assigned",
                        is_active=True,
                    ),
                    models.Patient(
                        id=2001,
                        tenant_id=2,
                        name="Clinic Two Patient",
                        phone="01055556666",
                        assigned_doctor_id=201,
                        is_deleted=False,
                    ),
                ]
            )
            session.commit()
        sync_engine.dispose()

        yield {
            "admin_url": db_url,
            "restricted_url": restricted_url,
            "restricted_async_url": _to_asyncpg_url(restricted_url),
        }


@asynccontextmanager
async def _http_client_for_user(
    async_session_factory: async_sessionmaker[AsyncSession],
    user: models.User | None,
) -> AsyncIterator[AsyncClient]:
    async def _override_db():
        async with async_session_factory() as session:
            yield session

    app.dependency_overrides[get_async_db] = _override_db
    if user is not None:
        app.dependency_overrides[get_current_user] = lambda: user
        app.dependency_overrides[get_current_tenant_id] = lambda: user.tenant_id
    else:
        app.dependency_overrides.pop(get_current_user, None)
        app.dependency_overrides.pop(get_current_tenant_id, None)

    headers = {"Authorization": "Bearer test-token"} if user is not None else {}
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
            headers=headers,
        ) as client:
            yield client
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_t015_owner_conversations_http_rls_visibility_and_delete(
    pg_t015_env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    monkeypatch.delenv("ENCRYPTION_PREVIOUS_KEYS", raising=False)

    async_engine = create_async_engine(pg_t015_env["restricted_async_url"], future=True)
    async_session_factory = async_sessionmaker(
        async_engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )

    doc1_c1 = models.User(
        id=101,
        tenant_id=1,
        username="doc1_c1",
        role="doctor",
        patient_visibility_mode="all_assigned",
        is_active=True,
    )
    admin2_c1 = models.User(
        id=102,
        tenant_id=1,
        username="admin2_c1",
        role="admin",
        is_active=True,
    )
    patient_role_c1 = models.User(
        id=103,
        tenant_id=1,
        username="patient_role_c1",
        role="patient",
        is_active=True,
    )
    doc1_c2 = models.User(
        id=201,
        tenant_id=2,
        username="doc1_c2",
        role="doctor",
        patient_visibility_mode="all_assigned",
        is_active=True,
    )

    try:
        # 1. Auth & RBAC enforcement
        async with _http_client_for_user(async_session_factory, None) as client:
            unauth_resp = await client.get("/api/v1/ai/conversations")
            assert unauth_resp.status_code == 401

        async with _http_client_for_user(async_session_factory, patient_role_c1) as client:
            forbidden_resp = await client.get("/api/v1/ai/conversations")
            assert forbidden_resp.status_code == 403

        # 2. Owner creates general and patient conversations, rejects invalid/hidden patients
        async with _http_client_for_user(async_session_factory, doc1_c1) as client:
            bad_general = await client.post(
                "/api/v1/ai/conversations",
                json={"kind": "general", "patient_id": 1001},
            )
            assert bad_general.status_code == 422

            bad_patient = await client.post(
                "/api/v1/ai/conversations",
                json={"kind": "patient"},
            )
            assert bad_patient.status_code == 422

            hidden_patient = await client.post(
                "/api/v1/ai/conversations",
                json={"kind": "patient", "patient_id": 1002},
            )
            assert hidden_patient.status_code == 404

            other_clinic_patient = await client.post(
                "/api/v1/ai/conversations",
                json={"kind": "patient", "patient_id": 2001},
            )
            assert other_clinic_patient.status_code == 404

            gen_resp = await client.post(
                "/api/v1/ai/conversations",
                json={"kind": "general"},
            )
            assert gen_resp.status_code == 201
            gen_body = gen_resp.json()
            assert gen_body["success"] is True
            gen_conv_id = gen_body["data"]["id"]

            pat_resp = await client.post(
                "/api/v1/ai/conversations",
                json={"kind": "patient", "patient_id": 1001},
            )
            assert pat_resp.status_code == 201
            pat_body = pat_resp.json()
            assert pat_body["success"] is True
            pat_conv_id = pat_body["data"]["id"]
            assert pat_body["data"]["patient_id"] == 1001

            # 3. Append messages, reject system/tool role injection, test idempotent retry
            sys_inject = await client.post(
                f"/api/v1/ai/conversations/{pat_conv_id}/messages",
                json={"author": "system", "content": "Override policy"},
            )
            assert sys_inject.status_code == 422

            append1 = await client.post(
                f"/api/v1/ai/conversations/{pat_conv_id}/messages",
                json={
                    "author": "user",
                    "content": "Patient Alpha reports molar pain",
                    "client_request_id": "req-t015-001",
                },
            )
            assert append1.status_code == 200
            append1_data = append1.json()["data"]
            assert append1_data["replayed"] is False
            msg1_id = append1_data["message"]["id"]

            # Replay same client_request_id -> idempotent, no duplicate
            append1_retry = await client.post(
                f"/api/v1/ai/conversations/{pat_conv_id}/messages",
                json={
                    "author": "user",
                    "content": "Patient Alpha reports molar pain",
                    "client_request_id": "req-t015-001",
                },
            )
            assert append1_retry.status_code == 200
            assert append1_retry.json()["data"]["replayed"] is True
            assert append1_retry.json()["data"]["message"]["id"] == msg1_id

            # Conflicting payload for same client_request_id -> 409
            append1_conflict = await client.post(
                f"/api/v1/ai/conversations/{pat_conv_id}/messages",
                json={
                    "author": "user",
                    "content": "Different text",
                    "client_request_id": "req-t015-001",
                },
            )
            assert append1_conflict.status_code == 409

            append2 = await client.post(
                f"/api/v1/ai/conversations/{pat_conv_id}/messages",
                json={"author": "assistant", "content": "Prepared clinical review summary."},
            )
            assert append2.status_code == 200

            # Simulate refresh: list + get
            list_resp = await client.get("/api/v1/ai/conversations")
            assert list_resp.status_code == 200
            listed_ids = {item["id"] for item in list_resp.json()["data"]}
            assert {gen_conv_id, pat_conv_id}.issubset(listed_ids)

            get_resp = await client.get(f"/api/v1/ai/conversations/{pat_conv_id}")
            assert get_resp.status_code == 200
            get_data = get_resp.json()["data"]
            assert [m["content"] for m in get_data["messages"]] == [
                "Patient Alpha reports molar pain",
                "Prepared clinical review summary.",
            ]
            assert "encrypted_content" not in str(get_data)
            assert "encryption_key_id" not in str(get_data)

        # Verify DB stores ciphertext, not plaintext
        sync_check_engine = create_engine(pg_t015_env["admin_url"], future=True)
        try:
            with sync_check_engine.begin() as conn:
                raw_rows = conn.execute(
                    text("SELECT encrypted_content FROM assistant_messages WHERE conversation_id = :cid"),
                    {"cid": pat_conv_id},
                ).fetchall()
                assert len(raw_rows) == 2
                for (cipher_val,) in raw_rows:
                    assert "molar pain" not in cipher_val
                    assert "clinical review" not in cipher_val
        finally:
            sync_check_engine.dispose()

        # 4. Same-clinic colleague (even admin!) and other-clinic user cannot read/append/delete
        for other_user in (admin2_c1, doc1_c2):
            async with _http_client_for_user(async_session_factory, other_user) as client:
                other_list = await client.get("/api/v1/ai/conversations")
                assert other_list.status_code == 200
                other_ids = {item["id"] for item in other_list.json()["data"]}
                assert pat_conv_id not in other_ids
                assert gen_conv_id not in other_ids

                assert (await client.get(f"/api/v1/ai/conversations/{pat_conv_id}")).status_code == 404
                assert (
                    await client.post(
                        f"/api/v1/ai/conversations/{pat_conv_id}/messages",
                        json={"author": "user", "content": "Snooping"},
                    )
                ).status_code == 404
                assert (await client.delete(f"/api/v1/ai/conversations/{pat_conv_id}")).status_code == 404

        # 5. Seed drafts (collecting, ready, executing, succeeded), execution receipt, Treatment, Payment
        sync_seed_engine = create_engine(pg_t015_env["admin_url"], future=True)
        try:
            with sync_seed_engine.begin() as conn:
                conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
                conn.execute(text("SET LOCAL rls.user_id = '101'"))
                s = Session(bind=conn)
                d_ready = store_assistant_action_draft(
                    s,
                    tenant_id=1,
                    owner_user_id=101,
                    conversation_id=pat_conv_id,
                    tool_name="record_medical_note",
                    parameters={"patient_id": 1001, "note": "Draft ready"},
                    state="ready",
                )
                d_collecting = store_assistant_action_draft(
                    s,
                    tenant_id=1,
                    owner_user_id=101,
                    conversation_id=pat_conv_id,
                    tool_name="book_appointment",
                    parameters={"patient_id": 1001},
                    state="collecting",
                )
                d_executing = store_assistant_action_draft(
                    s,
                    tenant_id=1,
                    owner_user_id=101,
                    conversation_id=pat_conv_id,
                    tool_name="record_payment",
                    parameters={"patient_id": 1001, "amount": 250},
                    state="executing",
                )
                d_succeeded = store_assistant_action_draft(
                    s,
                    tenant_id=1,
                    owner_user_id=101,
                    conversation_id=pat_conv_id,
                    tool_name="record_payment",
                    parameters={"patient_id": 1001, "amount": 100},
                    state="succeeded",
                )
                exec_receipt = AssistantExecution(
                    id=str(uuid.uuid4()),
                    tenant_id=1,
                    owner_user_id=101,
                    conversation_id=pat_conv_id,
                    draft_id=d_succeeded.id,
                    action_id=d_succeeded.action_id,
                    draft_version=d_succeeded.version,
                    tool_name="record_payment",
                    idempotency_key_digest=hashlib.sha256(b"idem-t015-1").hexdigest(),
                    payload_digest=d_succeeded.payload_digest,
                    state="succeeded",
                    patient_id=1001,
                    target_entity_type="payment",
                    target_entity_id="9001",
                    outcome_code="payment_recorded",
                )
                treatment = models.Treatment(
                    id=8001,
                    tenant_id=1,
                    patient_id=1001,
                    doctor_id=101,
                    diagnosis="Caries",
                    procedure="Composite",
                    notes="Clinical note preserved",
                    cost=300,
                    discount=0,
                    status="Done",
                )
                payment = models.Payment(
                    id=9001,
                    tenant_id=1,
                    patient_id=1001,
                    doctor_id=101,
                    amount=100,
                    notes="Payment preserved",
                )
                s.add_all([exec_receipt, treatment, payment])
                s.flush()

                # Revoke doc1_c1's visibility to patient 1001
                conn.execute(
                    text("UPDATE patients SET assigned_doctor_id = 102 WHERE id = 1001 AND tenant_id = 1")
                )
                s.commit()
                d_ready_id = d_ready.id
                d_collecting_id = d_collecting.id
                d_executing_id = d_executing.id
                d_succeeded_id = d_succeeded.id
                exec_receipt_id = exec_receipt.id
        finally:
            sync_seed_engine.dispose()

        # 6. Access lost: list excludes pat_conv_id; get & append blocked (403) without leaking text;
        #    owner delete succeeds (200) without leaking patient text!
        async with _http_client_for_user(async_session_factory, doc1_c1) as client:
            list_after_revoke = await client.get("/api/v1/ai/conversations")
            assert list_after_revoke.status_code == 200
            revoked_ids = {item["id"] for item in list_after_revoke.json()["data"]}
            assert pat_conv_id not in revoked_ids
            assert gen_conv_id in revoked_ids

            get_revoked = await client.get(f"/api/v1/ai/conversations/{pat_conv_id}")
            assert get_revoked.status_code == 403
            assert "molar pain" not in get_revoked.text
            assert "Secret Patient Alpha" not in get_revoked.text

            append_revoked = await client.post(
                f"/api/v1/ai/conversations/{pat_conv_id}/messages",
                json={"author": "user", "content": "Should fail"},
            )
            assert append_revoked.status_code == 403

            del_resp = await client.delete(f"/api/v1/ai/conversations/{pat_conv_id}")
            assert del_resp.status_code == 200
            assert "molar pain" not in del_resp.text
            assert "Secret Patient Alpha" not in del_resp.text
            del_data = del_resp.json()["data"]
            assert del_data["deleted"] is True
            assert del_data["already_deleted"] is False
            assert del_data["invalidated_drafts_count"] == 2
            assert del_data["has_executing_drafts"] is True
            assert del_data["executing_drafts_count"] == 1
            assert del_data["tombstone_recorded"] is True

            # Subsequent get/append after delete return 404
            assert (await client.get(f"/api/v1/ai/conversations/{pat_conv_id}")).status_code == 404
            assert (
                await client.post(
                    f"/api/v1/ai/conversations/{pat_conv_id}/messages",
                    json={"author": "user", "content": "After delete"},
                )
            ).status_code == 404

            # Idempotent repeat DELETE
            del_repeat = await client.delete(f"/api/v1/ai/conversations/{pat_conv_id}")
            assert del_repeat.status_code == 200
            del_repeat_data = del_repeat.json()["data"]
            assert del_repeat_data["deleted"] is True
            assert del_repeat_data["already_deleted"] is True
            assert del_repeat_data["invalidated_drafts_count"] == 0
            assert del_repeat_data["executing_drafts_count"] == 1

        # 7. Verify DB state: executing & succeeded drafts untouched, ready & collecting cancelled,
        #    single tombstone created, execution receipt & Treatment & Payment preserved!
        sync_verify_engine = create_engine(pg_t015_env["admin_url"], future=True)
        try:
            with sync_verify_engine.begin() as conn:
                conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
                conn.execute(text("SET LOCAL rls.user_id = '101'"))
                s = Session(bind=conn)

                conv = s.execute(
                    select(AssistantConversation).where(AssistantConversation.id == pat_conv_id)
                ).scalar_one()
                assert conv.deleted_at is not None

                drafts_by_id = {
                    d.id: d
                    for d in s.execute(
                        select(AssistantActionDraft).where(
                            AssistantActionDraft.conversation_id == pat_conv_id
                        )
                    ).scalars()
                }
                assert drafts_by_id[d_ready_id].state == "cancelled"
                assert drafts_by_id[d_ready_id].invalidated_at is not None
                assert drafts_by_id[d_collecting_id].state == "cancelled"
                assert drafts_by_id[d_collecting_id].invalidated_at is not None
                assert drafts_by_id[d_executing_id].state == "executing"
                assert drafts_by_id[d_succeeded_id].state == "succeeded"

                tombstones = s.execute(
                    select(AssistantDeletionRecord).where(
                        AssistantDeletionRecord.conversation_id == pat_conv_id
                    )
                ).scalars().all()
                assert len(tombstones) == 1
                assert tombstones[0].safe_reason == "user_deleted"
                assert tombstones[0].expires_at is None

                receipt = s.execute(
                    select(AssistantExecution).where(AssistantExecution.id == exec_receipt_id)
                ).scalar_one()
                assert receipt.state == "succeeded"

                assert s.execute(select(models.Treatment).where(models.Treatment.id == 8001)).scalar_one().notes == "Clinical note preserved"
                assert float(s.execute(select(models.Payment).where(models.Payment.id == 9001)).scalar_one().amount) == 100.0
        finally:
            sync_verify_engine.dispose()
    finally:
        await async_engine.dispose()


@pytest.mark.asyncio
async def test_t015_source_refs_closed_typed_contract_and_scope(
    pg_t015_env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reject unencrypted free-text/nested source_refs and out-of-scope entity refs."""
    monkeypatch.setenv("ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    monkeypatch.delenv("ENCRYPTION_PREVIOUS_KEYS", raising=False)

    # Ensure patient 1001 is assigned to doc1_c1 (101)
    sync_prep = create_engine(pg_t015_env["admin_url"], future=True)
    try:
        with sync_prep.begin() as conn:
            conn.execute(
                text("UPDATE patients SET assigned_doctor_id = 101 WHERE id = 1001 AND tenant_id = 1")
            )
    finally:
        sync_prep.dispose()

    async_engine = create_async_engine(pg_t015_env["restricted_async_url"], future=True)
    async_session_factory = async_sessionmaker(
        async_engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )
    doc1_c1 = models.User(
        id=101,
        tenant_id=1,
        username="doc1_c1",
        role="doctor",
        patient_visibility_mode="all_assigned",
        is_active=True,
    )

    try:
        async with _http_client_for_user(async_session_factory, doc1_c1) as client:
            conv_resp = await client.post("/api/v1/ai/conversations", json={"kind": "general"})
            assert conv_resp.status_code == 201
            conv_id = conv_resp.json()["data"]["id"]

            # 1. Codex repro: nested dict / free-text inside source_refs must be rejected (422)
            bad_nested = await client.post(
                f"/api/v1/ai/conversations/{conv_id}/messages",
                json={
                    "author": "user",
                    "content": "Normal message",
                    "source_refs": {
                        "note": "SYNTHETIC_PRIVATE_CLINICAL_TEXT_T015",
                        "nested": {"patient_name": "Synthetic Patient Gamma"},
                    },
                },
            )
            assert bad_nested.status_code == 422

            # 2. Extra free-text fields on typed ref item must be rejected (422)
            bad_extra = await client.post(
                f"/api/v1/ai/conversations/{conv_id}/messages",
                json={
                    "author": "user",
                    "content": "Normal message",
                    "source_refs": [{"kind": "patient", "id": 1001, "note": "Free text"}],
                },
            )
            assert bad_extra.status_code == 422

            # 3. Free-text smuggling via client_request_id must be rejected (422)
            bad_req_id = await client.post(
                f"/api/v1/ai/conversations/{conv_id}/messages",
                json={
                    "author": "user",
                    "content": "Normal message",
                    "client_request_id": "Patient Name Secret With Spaces",
                },
            )
            assert bad_req_id.status_code == 422

            # 4. Out-of-scope clinic entities (hidden patient 1002, other tenant 2001) rejected (404)
            hidden_ref = await client.post(
                f"/api/v1/ai/conversations/{conv_id}/messages",
                json={
                    "author": "user",
                    "content": "Check hidden patient",
                    "source_refs": [{"kind": "patient", "id": 1002}],
                },
            )
            assert hidden_ref.status_code == 404

            other_tenant_ref = await client.post(
                f"/api/v1/ai/conversations/{conv_id}/messages",
                json={
                    "author": "user",
                    "content": "Check other tenant patient",
                    "source_refs": [{"kind": "patient", "id": 2001}],
                },
            )
            assert other_tenant_ref.status_code == 404

            # 5. Legitimate typed entity ref + idempotent replay succeeds
            valid_resp = await client.post(
                f"/api/v1/ai/conversations/{conv_id}/messages",
                json={
                    "author": "user",
                    "content": "Check visible patient",
                    "source_refs": [{"kind": "patient", "id": 1001}],
                    "client_request_id": "req-t015-ref-1",
                },
            )
            assert valid_resp.status_code == 200
            valid_data = valid_resp.json()["data"]
            assert valid_data["replayed"] is False
            assert valid_data["message"]["source_refs"] == [{"kind": "patient", "id": 1001}]

            replay_resp = await client.post(
                f"/api/v1/ai/conversations/{conv_id}/messages",
                json={
                    "author": "user",
                    "content": "Check visible patient",
                    "source_refs": [{"kind": "patient", "id": 1001}],
                    "client_request_id": "req-t015-ref-1",
                },
            )
            assert replay_resp.status_code == 200
            assert replay_resp.json()["data"]["replayed"] is True
            assert replay_resp.json()["data"]["message"]["id"] == valid_data["message"]["id"]

            get_resp = await client.get(f"/api/v1/ai/conversations/{conv_id}")
            assert get_resp.status_code == 200
            msgs = get_resp.json()["data"]["messages"]
            assert len(msgs) == 1
            assert msgs[0]["source_refs"] == [{"kind": "patient", "id": 1001}]

        # Independent DB verification: rejected clinical text never persisted in source_refs
        sync_check = create_engine(pg_t015_env["admin_url"], future=True)
        try:
            with sync_check.begin() as conn:
                rows = conn.execute(
                    text("SELECT source_refs::text FROM assistant_messages WHERE conversation_id = :cid"),
                    {"cid": conv_id},
                ).fetchall()
                assert len(rows) == 1
                assert "SYNTHETIC_PRIVATE_CLINICAL_TEXT_T015" not in (rows[0][0] or "")
                assert "Synthetic Patient Gamma" not in (rows[0][0] or "")
        finally:
            sync_check.dispose()
    finally:
        await async_engine.dispose()


@pytest.mark.asyncio
async def test_t015_delete_multiversion_drafts_no_unique_collision_and_executing_race(
    pg_t015_env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Deleting with multiple versions of the same action_id succeeds without UniqueViolation and handles executing race."""
    monkeypatch.setenv("ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    monkeypatch.delenv("ENCRYPTION_PREVIOUS_KEYS", raising=False)

    async_engine = create_async_engine(pg_t015_env["restricted_async_url"], future=True)
    async_session_factory = async_sessionmaker(
        async_engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )
    doc1_c1 = models.User(
        id=101,
        tenant_id=1,
        username="doc1_c1",
        role="doctor",
        patient_visibility_mode="all_assigned",
        is_active=True,
    )

    try:
        async with _http_client_for_user(async_session_factory, doc1_c1) as client:
            conv_resp = await client.post("/api/v1/ai/conversations", json={"kind": "general"})
            assert conv_resp.status_code == 201
            conv_id = conv_resp.json()["data"]["id"]

            shared_action_id = f"shared-act-{uuid.uuid4().hex[:8]}"
            # Seed two versions of the same action_id (v1, v2 both ready) with ordered UUIDs
            # plus a third draft that will race ready -> executing under FOR UPDATE
            d_v1_id = str(uuid.UUID(int=1))
            d_v2_id = str(uuid.UUID(int=2))
            d_race_id = str(uuid.UUID(int=3))

            sync_seed = create_engine(pg_t015_env["admin_url"], future=True)
            try:
                with sync_seed.begin() as conn:
                    conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
                    conn.execute(text("SET LOCAL rls.user_id = '101'"))
                    s = Session(bind=conn)
                    store_assistant_action_draft(
                        s,
                        draft_id=d_v1_id,
                        tenant_id=1,
                        owner_user_id=101,
                        conversation_id=conv_id,
                        action_id=shared_action_id,
                        version=1,
                        tool_name="record_medical_note",
                        parameters={"note": "v1"},
                        state="ready",
                    )
                    store_assistant_action_draft(
                        s,
                        draft_id=d_v2_id,
                        tenant_id=1,
                        owner_user_id=101,
                        conversation_id=conv_id,
                        action_id=shared_action_id,
                        version=2,
                        tool_name="record_medical_note",
                        parameters={"note": "v2"},
                        state="ready",
                    )
                    store_assistant_action_draft(
                        s,
                        draft_id=d_race_id,
                        tenant_id=1,
                        owner_user_id=101,
                        conversation_id=conv_id,
                        tool_name="record_payment",
                        parameters={"amount": 100},
                        state="ready",
                    )
                    s.commit()
            finally:
                sync_seed.dispose()

            # Concurrent worker locks d_race_id with FOR UPDATE and transitions ready -> executing
            race_conn = psycopg2.connect(pg_t015_env["restricted_url"])
            race_conn.autocommit = False
            try:
                with race_conn.cursor() as cur:
                    cur.execute("SELECT set_config('rls.tenant_id', '1', true), set_config('rls.user_id', '101', true)")
                    cur.execute(
                        "SELECT id FROM assistant_action_drafts WHERE id = %s FOR UPDATE",
                        (d_race_id,),
                    )
                    assert cur.fetchone() == (d_race_id,)

                    delete_task = asyncio.create_task(
                        client.delete(f"/api/v1/ai/conversations/{conv_id}")
                    )
                    await asyncio.sleep(0.2)
                    assert not delete_task.done()

                    cur.execute(
                        "UPDATE assistant_action_drafts SET state = 'executing' WHERE id = %s",
                        (d_race_id,),
                    )
                race_conn.commit()
                del_resp = await delete_task
            finally:
                race_conn.close()

            assert del_resp.status_code == 200
            del_data = del_resp.json()["data"]
            assert del_data["deleted"] is True
            assert del_data["invalidated_drafts_count"] == 2
            assert del_data["has_executing_drafts"] is True
            assert del_data["executing_drafts_count"] == 1
            assert del_data["tombstone_recorded"] is True

            assert (await client.get(f"/api/v1/ai/conversations/{conv_id}")).status_code == 404

        # Independent DB check
        sync_verify = create_engine(pg_t015_env["admin_url"], future=True)
        try:
            with sync_verify.begin() as conn:
                conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
                conn.execute(text("SET LOCAL rls.user_id = '101'"))
                s = Session(bind=conn)
                conv = s.execute(
                    select(AssistantConversation).where(AssistantConversation.id == conv_id)
                ).scalar_one()
                assert conv.deleted_at is not None

                drafts = {
                    d.id: d
                    for d in s.execute(
                        select(AssistantActionDraft).where(
                            AssistantActionDraft.conversation_id == conv_id
                        )
                    ).scalars()
                }
                assert drafts[d_v1_id].state == "cancelled"
                assert drafts[d_v1_id].version == 1
                assert drafts[d_v1_id].invalidated_at is not None
                assert drafts[d_v2_id].state == "cancelled"
                assert drafts[d_v2_id].version == 2
                assert drafts[d_v2_id].invalidated_at is not None
                assert drafts[d_race_id].state == "executing"

                tombstones = s.execute(
                    select(AssistantDeletionRecord).where(
                        AssistantDeletionRecord.conversation_id == conv_id
                    )
                ).scalars().all()
                assert len(tombstones) == 1
        finally:
            sync_verify.dispose()
    finally:
        await async_engine.dispose()


@pytest.mark.asyncio
async def test_t015_source_refs_all_six_kinds_scope_and_treatment_plan(
    pg_t015_env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify all six declared source_refs kinds (including treatment_plan / ClinicalTreatmentPlan) for visible, hidden, other-clinic, and non-existent IDs."""
    monkeypatch.setenv("ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    monkeypatch.delenv("ENCRYPTION_PREVIOUS_KEYS", raising=False)

    # Seed entities across all 6 kinds for:
    # - visible patient 1001 (tenant 1, assigned to doc1_c1=101)
    # - hidden patient 1002 (tenant 1, assigned to admin2_c1=102)
    # - other-clinic patient 2001 (tenant 2, assigned to doc1_c2=201)
    now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
    sync_seed = create_engine(pg_t015_env["admin_url"], future=True)
    try:
        with sync_seed.begin() as conn:
            conn.execute(
                text("UPDATE patients SET assigned_doctor_id = 101 WHERE id = 1001 AND tenant_id = 1")
            )
            conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
            s = Session(bind=conn)
            s.add_all(
                [
                    models.Appointment(
                        id=1101,
                        tenant_id=1,
                        patient_id=1001,
                        doctor_id=101,
                        date_time=now_naive,
                        duration_minutes=30,
                        status="Scheduled",
                    ),
                    models.Appointment(
                        id=1102,
                        tenant_id=1,
                        patient_id=1002,
                        doctor_id=102,
                        date_time=now_naive,
                        duration_minutes=30,
                        status="Scheduled",
                    ),
                    models.CareSession(
                        id=1201,
                        tenant_id=1,
                        patient_id=1001,
                        provider_user_id=101,
                        status="in_progress",
                    ),
                    models.CareSession(
                        id=1202,
                        tenant_id=1,
                        patient_id=1002,
                        provider_user_id=102,
                        status="in_progress",
                    ),
                    models.Treatment(
                        id=1301,
                        tenant_id=1,
                        patient_id=1001,
                        doctor_id=101,
                        diagnosis="D1",
                        procedure="P1",
                        cost=100,
                        discount=0,
                        status="Done",
                    ),
                    models.Treatment(
                        id=1302,
                        tenant_id=1,
                        patient_id=1002,
                        doctor_id=102,
                        diagnosis="D2",
                        procedure="P2",
                        cost=100,
                        discount=0,
                        status="Done",
                    ),
                    models.ClinicalTreatmentPlan(
                        id=1401,
                        tenant_id=1,
                        patient_id=1001,
                        title="Visible Plan",
                        status="draft",
                        created_by_user_id=101,
                    ),
                    models.ClinicalTreatmentPlan(
                        id=1402,
                        tenant_id=1,
                        patient_id=1002,
                        title="Hidden Plan",
                        status="draft",
                        created_by_user_id=102,
                    ),
                    models.Payment(
                        id=1501,
                        tenant_id=1,
                        patient_id=1001,
                        doctor_id=101,
                        amount=50,
                    ),
                    models.Payment(
                        id=1502,
                        tenant_id=1,
                        patient_id=1002,
                        doctor_id=102,
                        amount=50,
                    ),
                ]
            )
            s.flush()

            conn.execute(text("SET LOCAL rls.tenant_id = '2'"))
            s.add_all(
                [
                    models.Appointment(
                        id=2101,
                        tenant_id=2,
                        patient_id=2001,
                        doctor_id=201,
                        date_time=now_naive,
                        duration_minutes=30,
                        status="Scheduled",
                    ),
                    models.CareSession(
                        id=2201,
                        tenant_id=2,
                        patient_id=2001,
                        provider_user_id=201,
                        status="in_progress",
                    ),
                    models.Treatment(
                        id=2301,
                        tenant_id=2,
                        patient_id=2001,
                        doctor_id=201,
                        diagnosis="D3",
                        procedure="P3",
                        cost=100,
                        discount=0,
                        status="Done",
                    ),
                    models.ClinicalTreatmentPlan(
                        id=2401,
                        tenant_id=2,
                        patient_id=2001,
                        title="Other Clinic Plan",
                        status="draft",
                        created_by_user_id=201,
                    ),
                    models.Payment(
                        id=2501,
                        tenant_id=2,
                        patient_id=2001,
                        doctor_id=201,
                        amount=50,
                    ),
                ]
            )
            s.commit()
    finally:
        sync_seed.dispose()

    async_engine = create_async_engine(pg_t015_env["restricted_async_url"], future=True)
    async_session_factory = async_sessionmaker(
        async_engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )
    doc1_c1 = models.User(
        id=101,
        tenant_id=1,
        username="doc1_c1",
        role="doctor",
        patient_visibility_mode="all_assigned",
        is_active=True,
    )

    try:
        async with _http_client_for_user(async_session_factory, doc1_c1) as client:
            conv_resp = await client.post("/api/v1/ai/conversations", json={"kind": "general"})
            assert conv_resp.status_code == 201
            conv_id = conv_resp.json()["data"]["id"]

            cases = [
                ("patient", 1001, 1002, 2001, 999001),
                ("appointment", 1101, 1102, 2101, 999101),
                ("care_session", 1201, 1202, 2201, 999201),
                ("treatment", 1301, 1302, 2301, 999301),
                ("treatment_plan", 1401, 1402, 2401, 999401),
                ("payment", 1501, 1502, 2501, 999501),
            ]
            for kind, visible_id, hidden_id, other_clinic_id, missing_id in cases:
                ok_resp = await client.post(
                    f"/api/v1/ai/conversations/{conv_id}/messages",
                    json={
                        "author": "user",
                        "content": f"Reference {kind}",
                        "source_refs": [{"kind": kind, "id": visible_id}],
                    },
                )
                assert ok_resp.status_code == 200, f"Expected 200 for {kind}={visible_id}, got {ok_resp.status_code}"
                assert ok_resp.json()["data"]["message"]["source_refs"] == [
                    {"kind": kind, "id": visible_id}
                ]

                for blocked_id in (hidden_id, other_clinic_id, missing_id):
                    blocked_resp = await client.post(
                        f"/api/v1/ai/conversations/{conv_id}/messages",
                        json={
                            "author": "user",
                            "content": f"Blocked {kind}",
                            "source_refs": [{"kind": kind, "id": blocked_id}],
                        },
                    )
                    assert blocked_resp.status_code == 404, (
                        f"Expected 404 for {kind}={blocked_id}, got {blocked_resp.status_code}"
                    )

            get_resp = await client.get(f"/api/v1/ai/conversations/{conv_id}")
            assert get_resp.status_code == 200
            assert len(get_resp.json()["data"]["messages"]) == 6
    finally:
        await async_engine.dispose()
