"""T036 (A07) — focused synthetic PostgreSQL 14 tests for expiry, early deletion,
content purge, diagnostic redaction, two-worker coordination and preservation of
clinical / finance / quota / execution evidence.

All fixtures are synthetic.  No live provider, hosted DB, production data,
credentials, remote action, schema change or tombstone purge is exercised.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import AsyncIterator

import pytest
from cryptography.fernet import Fernet
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session

from backend import models
from backend.models.assistant import (
    AssistantActionDraft,
    AssistantConversation,
    AssistantDeletionRecord,
    AssistantExecution,
    AssistantMessage,
    AssistantRequestRun,
)
from backend.scripts import preflight_migrations
from backend.core.tenancy import get_current_tenant_id
from backend.database import get_async_db
from backend.main import app
from backend.routers.auth.dependencies import get_current_user
from backend.services.assistant_storage import (
    store_assistant_action_draft,
    store_assistant_message,
)
from backend.services.assistant_retention_service import (
    DIAGNOSTIC_DURABLE_FIELDS,
    ERASED_DRAFT_PARAMS_MARKER,
    RETENTION_JOB_NAME,
    SAFE_FAILURE_CODE,
    RetentionBatchResult,
    compute_conversation_expires_at,
    conversation_expiry_anchor,
    count_due_retention_backlog,
    execute_assistant_retention_event,
    is_conversation_expired,
    is_diagnostic_redaction_due,
    is_purge_due,
    redact_diagnostic_fields,
    run_assistant_retention_batch,
    run_retention_worker_once,
    schedule_due_assistant_retention,
)
from backend.tests.test_ai_t020_wired_conversation_and_diagnostics import (
    _clean_t020_state,  # noqa: F401 - shared PG14 fixture
    _http_client_for_user,
    _load_user,
    pg_t020_env,  # noqa: F401 - shared PG14 fixture
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# Pure boundary / contract tests (no DB); exact UTC boundaries are explicit.
# ---------------------------------------------------------------------------


def test_t036_pure_time_boundaries_and_redaction_allowlist():
    anchor = datetime(2026, 1, 1, tzinfo=timezone.utc)
    deadline = compute_conversation_expires_at(anchor)
    assert deadline == datetime(2026, 1, 31, tzinfo=timezone.utc)

    conv = AssistantConversation(
        id="c", tenant_id=1, owner_user_id=1, kind="general",
        created_at=anchor, last_message_at=None, expires_at=deadline,
    )
    assert conversation_expiry_anchor(conv) == anchor  # empty -> created_at
    assert is_conversation_expired(conv, deadline - timedelta(microseconds=1)) is False
    assert is_conversation_expired(conv, deadline) is True  # inclusive boundary
    assert is_conversation_expired(conv, deadline + timedelta(microseconds=1)) is True

    conv.last_message_at = datetime(2026, 1, 15, tzinfo=timezone.utc)
    assert conversation_expiry_anchor(conv) == conv.last_message_at
    assert compute_conversation_expires_at(conv.last_message_at) == datetime(
        2026, 2, 14, tzinfo=timezone.utc
    )

    deleted = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)
    # D24: 24h is a MAXIMUM, not a wait. An already soft-deleted conversation is
    # purge-eligible immediately, including at +23h59 (R1 regression), so a
    # +23h59 worker tick can never leave content past the deadline.
    assert is_purge_due(deleted, deleted) is True
    assert is_purge_due(deleted, deleted + timedelta(hours=23, minutes=59)) is True
    assert is_purge_due(deleted, deleted + timedelta(hours=24)) is True
    assert is_purge_due(None, _utcnow()) is False

    diag_expiry = datetime(2026, 4, 1, tzinfo=timezone.utc)
    assert is_diagnostic_redaction_due(diag_expiry, diag_expiry - timedelta(microseconds=1)) is False
    assert is_diagnostic_redaction_due(diag_expiry, diag_expiry) is True

    run = AssistantRequestRun(
        id="r", tenant_id=1, owner_user_id=1, client_request_id="req",
        provider_profile_id="p", limit_group="g", model_name="m",
        provider_request_ref="provider-side-reference",
        safe_error_code="provider_timeout", dispatch_state="uncertain",
        execution_receipt_refs={"tool": "t", "assistant_message_id": "m1"},
        diagnostic_expires_at=diag_expiry,
    )
    before = {name: getattr(run, name) for name in DIAGNOSTIC_DURABLE_FIELDS}
    assert redact_diagnostic_fields(run) is True
    assert run.provider_request_ref is None
    assert {name: getattr(run, name) for name in DIAGNOSTIC_DURABLE_FIELDS} == before
    assert redact_diagnostic_fields(run) is False  # idempotent

    metric = RetentionBatchResult(messages_deleted=3, diagnostics_redacted=1)
    assert set(metric.as_safe_dict().values()) <= set([3, 1, 0, "success"])


# ---------------------------------------------------------------------------
# PostgreSQL 14 fixtures
# ---------------------------------------------------------------------------


def _pg_base_url() -> str | None:
    for key in ("TEST_DATABASE_URL", "DATABASE_URL"):
        value = os.environ.get(key, "")
        if value.startswith(("postgresql://", "postgres://")):
            return value
    return None


def _admin_url(base_url: str) -> str:
    return make_url(base_url).set(database="postgres").render_as_string(hide_password=False)


def _create_db(base_url: str, db_name: str) -> str:
    conn = create_engine(_admin_url(base_url), isolation_level="AUTOCOMMIT", future=True)
    try:
        with conn.begin() as cx:
            cx.execute(text(f'CREATE DATABASE "{db_name}"'))
    finally:
        conn.dispose()
    return make_url(base_url).set(database=db_name).render_as_string(hide_password=False)


def _drop_db(base_url: str, db_name: str) -> None:
    conn = create_engine(_admin_url(base_url), isolation_level="AUTOCOMMIT", future=True)
    try:
        with conn.begin() as cx:
            cx.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = :n AND pid <> pg_backend_pid()"
                ),
                {"n": db_name},
            )
            cx.execute(text(f'DROP DATABASE IF EXISTS "{db_name}"'))
    finally:
        conn.dispose()


def _alembic_upgrade(db_url: str) -> None:
    prev = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = db_url
    try:
        preflight_migrations.run_alembic_upgrade()
    finally:
        if prev is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = prev


def _ensure_roles(db_url: str) -> tuple[str, str]:
    """Create an app (NOBYPASSRLS) role and a dedicated system (BYPASSRLS) role."""
    app, system = "dentix_t036_app", "dentix_t036_sys"
    role_pw = uuid.uuid4().hex
    engine = create_engine(db_url, future=True)
    try:
        with engine.begin() as cx:
            for role, bypass in ((app, False), (system, True)):
                suffix = "BYPASSRLS" if bypass else "NOBYPASSRLS"
                cx.execute(
                    text(
                        f"DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='{role}') "
                        f"THEN CREATE ROLE {role} LOGIN PASSWORD '{role_pw}' NOSUPERUSER NOCREATEDB NOCREATEROLE {suffix}; "
                        f"ELSE ALTER ROLE {role} WITH LOGIN PASSWORD '{role_pw}' NOSUPERUSER NOCREATEDB NOCREATEROLE {suffix}; "
                        f"END IF; END $$;"
                    )
                )
                cx.execute(text(f"GRANT USAGE ON SCHEMA public TO {role}"))
                cx.execute(
                    text(
                        f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {role}"
                    )
                )
                cx.execute(text(f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {role}"))
    finally:
        engine.dispose()
    parsed = make_url(db_url)
    return (
        parsed.set(username=app, password=role_pw).render_as_string(hide_password=False),
        parsed.set(username=system, password=role_pw).render_as_string(hide_password=False),
    )


@pytest.fixture(scope="module")
def t036_env():
    base = _pg_base_url()
    if base is None:
        pytest.skip("T036 PG14 tests require TEST_DATABASE_URL/DATABASE_URL")
    db_name = f"dentix_t036_{uuid.uuid4().hex[:10]}"
    db_url = _create_db(base, db_name)
    prev_key = os.environ.get("ENCRYPTION_KEY")
    os.environ["ENCRYPTION_KEY"] = Fernet.generate_key().decode("ascii")
    try:
        _alembic_upgrade(db_url)
        app_url, sys_url = _ensure_roles(db_url)
        engine = create_engine(db_url, future=True)
        with engine.begin() as cx:
            sess = Session(bind=cx)
            sess.add_all([models.Tenant(id=1, name="Clinic A"), models.Tenant(id=2, name="Clinic B")])
            sess.flush()
            cx.execute(text("SET LOCAL rls.tenant_id='1'"))
            sess.add_all(
                [
                    models.User(id=101, tenant_id=1, username="c1owner", email="o1@t.test",
                                hashed_password="x", full_name="Owner One", role="doctor",
                                patient_visibility_mode="all_assigned", is_active=True),
                    models.User(id=102, tenant_id=1, username="c1other", email="o2@t.test",
                                hashed_password="x", full_name="Other One", role="doctor",
                                patient_visibility_mode="all_assigned", is_active=True),
                    models.Patient(id=1001, tenant_id=1, name="Synthetic Patient A",
                                   assigned_doctor_id=101, is_deleted=False),
                ]
            )
            sess.flush()
            cx.execute(text("SET LOCAL rls.tenant_id='2'"))
            sess.add_all(
                [
                    models.User(id=201, tenant_id=2, username="c2owner", email="o3@t.test",
                                hashed_password="x", full_name="Owner Two", role="doctor",
                                patient_visibility_mode="all_assigned", is_active=True),
                    models.Patient(id=2001, tenant_id=2, name="Synthetic Patient B",
                                   assigned_doctor_id=201, is_deleted=False),
                ]
            )
            sess.commit()
        engine.dispose()
        yield {
            "admin_url": db_url,
            "app_url": app_url,
            "sys_url": sys_url,
            "app_async": _to_async(app_url),
            "sys_async": _to_async(sys_url),
        }
    finally:
        if prev_key is None:
            os.environ.pop("ENCRYPTION_KEY", None)
        else:
            os.environ["ENCRYPTION_KEY"] = prev_key
        _drop_db(base, db_name)


def _to_async(url: str) -> str:
    if url.startswith("postgresql+asyncpg://"):
        return url
    return "postgresql+asyncpg://" + url.removeprefix("postgresql://").removeprefix("postgres://")


@pytest.fixture
def clean_assistant(t036_env):
    engine = create_engine(t036_env["admin_url"], future=True)
    tables = [
        "assistant_request_runs", "assistant_executions", "assistant_action_drafts",
        "assistant_messages", "assistant_deletion_records", "assistant_conversations",
        "assistant_provider_windows", "background_jobs", "domain_events",
    ]
    try:
        with engine.begin() as cx:
            for table in tables:
                cx.execute(text(f'TRUNCATE TABLE "{table}" RESTART IDENTITY CASCADE'))
    finally:
        engine.dispose()
    return t036_env


def _seed_conversation(t036_env, *, tid, uid, cid, created, last_message, expires, deleted=None):
    engine = create_engine(t036_env["admin_url"], future=True)
    with engine.begin() as cx:
        cx.execute(
            text(
                """
                INSERT INTO assistant_conversations
                (id, tenant_id, owner_user_id, kind, patient_id, last_message_at, expires_at,
                 deleted_at, version, created_at, updated_at)
                VALUES (:id, :tid, :uid, 'general', NULL, :lm, :exp, :del, 1, :created, :created)
                """
            ),
            {"id": cid, "tid": tid, "uid": uid, "lm": last_message, "exp": expires,
             "del": deleted, "created": created},
        )
    engine.dispose()


def _seed_message(t036_env, *, tid, cid, content):
    engine = create_engine(t036_env["admin_url"], future=True)
    with engine.begin() as cx:
        sess = Session(bind=cx)
        store_assistant_message(sess, conversation_id=cid, tenant_id=tid, author="user", content=content)
        sess.flush()
    engine.dispose()


def _seed_draft(t036_env, *, tid, uid, cid, state="ready", tool="learn_clinic_info"):
    engine = create_engine(t036_env["admin_url"], future=True)
    with engine.begin() as cx:
        sess = Session(bind=cx)
        draft = store_assistant_action_draft(
            sess, tenant_id=tid, owner_user_id=uid, conversation_id=cid,
            tool_name=tool, parameters={"note": "synthetic"},
            state=state,
        )
        sess.flush()
        draft_id = draft.id
    engine.dispose()
    return draft_id


def _seed_run(t036_env, *, tid, uid, cid, rid, diag_expiry, ref="provider-ref", state="succeeded"):
    engine = create_engine(t036_env["admin_url"], future=True)
    with engine.begin() as cx:
        cx.execute(
            text(
                """
                INSERT INTO assistant_request_runs
                (id, tenant_id, owner_user_id, client_request_id, conversation_id,
                 provider_profile_id, limit_group, model_name, dispatch_state,
                 provider_request_ref, safe_error_code, execution_receipt_refs,
                 diagnostic_expires_at, created_at, updated_at)
                VALUES (:id, :tid, :uid, :req, :cid, 'p', 'g', 'm', :state, :ref,
                        NULL, :refs, :diag, :created, :created)
                """
            ),
            {"id": rid, "tid": tid, "uid": uid, "req": f"req-{rid}", "cid": cid,
             "state": state, "ref": ref,
             "refs": '{"tool": "t", "assistant_message_id": "m"}', "diag": diag_expiry,
             "created": diag_expiry - timedelta(days=91)},
        )
    engine.dispose()


def _seed_execution(t036_env, *, tid, uid, cid, state="succeeded"):
    engine = create_engine(t036_env["admin_url"], future=True)
    exec_id = str(uuid.uuid4())
    with engine.begin() as cx:
        cx.execute(
            text(
                """
                INSERT INTO assistant_executions
                (id, tenant_id, owner_user_id, conversation_id, action_id, draft_version,
                 tool_name, idempotency_key_digest, payload_digest, state, started_at, created_at, updated_at)
                VALUES (:id, :tid, :uid, :cid, :aid, 1, 't', :idem, :dig, :state, now(), now(), now())
                """
            ),
            {"id": exec_id, "tid": tid, "uid": uid, "cid": cid, "aid": str(uuid.uuid4()),
             "idem": f"idem-{exec_id}", "dig": "d" * 64, "state": state},
        )
    engine.dispose()
    return exec_id


def _seed_durable_records(t036_env):
    engine = create_engine(t036_env["admin_url"], future=True)
    with engine.begin() as cx:
        # Idempotent across tests: `clean_assistant` does not truncate the
        # domain tables, so clear the synthetic rows before reseeding them.
        for table in (
            "ai_reservations",
            "ai_quota_windows",
            "doctor_commission_postings",
            "payment_allocations",
            "payments",
            "treatments",
        ):
            cx.execute(text(f"DELETE FROM {table} WHERE tenant_id=1"))
        cx.execute(text("SET LOCAL rls.tenant_id='1'"))
        cx.execute(
            text(
                "INSERT INTO payments (patient_id, doctor_id, amount, tenant_id, notes) "
                "VALUES (1001, 101, 250.00, 1, 'synthetic approved payment')"
            )
        )
        cx.execute(
            text(
                "INSERT INTO treatments (patient_id, diagnosis, procedure, cost, discount, "
                "tenant_id, notes, is_deleted) VALUES "
                "(1001, 'synthetic diagnosis', 'synthetic procedure', 100, 0, 1, "
                "'synthetic clinical note', false)"
            )
        )
        cx.execute(
            text(
                "INSERT INTO ai_quota_windows (tenant_id, local_date, start_utc, end_utc, timezone, "
                "reserved_count, consumed_count, uncertain_count, created_at, updated_at) "
                "VALUES (1, :d, :s, :e, 'UTC', 0, 2, 0, now(), now())"
            ),
            {"d": date(2026, 1, 1), "s": datetime(2026, 1, 1), "e": datetime(2026, 1, 2)},
        )
        cx.execute(
            text(
                "INSERT INTO ai_reservations (reservation_id, tenant_id, window_id, operation, "
                "status, units, idempotency_key, request_fingerprint, created_at, updated_at) "
                "VALUES (:rid, 1, (SELECT id FROM ai_quota_windows WHERE tenant_id=1 LIMIT 1), "
                "'synthetic_operation', 'CONSUMED', 1, :idem, :fp, now(), now())"
            ),
            {"rid": f"res-{uuid.uuid4().hex}", "idem": f"idem-{uuid.uuid4().hex}", "fp": "f" * 64},
        )
    engine.dispose()


def _counts(t036_env, *, cid, tid):
    engine = create_engine(t036_env["admin_url"], future=True)
    out = {}
    with engine.begin() as cx:
        for name, table, where in (
            ("conversation", "assistant_conversations", "id = :cid"),
            ("messages", "assistant_messages", "conversation_id = :cid"),
            ("drafts", "assistant_action_drafts", "conversation_id = :cid"),
            ("tombstones", "assistant_deletion_records", "conversation_id = :cid"),
            ("runs", "assistant_request_runs", "conversation_id = :cid"),
            ("executions", "assistant_executions", "conversation_id = :cid"),
        ):
            out[name] = cx.execute(
                text(f"SELECT count(*) FROM {table} WHERE tenant_id=:tid AND {where}"),
                {"tid": tid, "cid": cid},
            ).scalar_one()
    engine.dispose()
    return out


def _sys_factory(t036_env):
    engine = create_async_engine(t036_env["sys_async"], future=True)
    return engine, async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


# ---------------------------------------------------------------------------
# Batch behaviour
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_t036_content_purge_preserves_tombstone_receipts_and_domain_records(clean_assistant):
    env = clean_assistant
    now = _utcnow()
    cid = str(uuid.uuid4())
    created = now - timedelta(days=40)
    deleted_at = now - timedelta(hours=25)
    _seed_conversation(env, tid=1, uid=101, cid=cid, created=created,
                       last_message=created, expires=created + timedelta(days=30), deleted=deleted_at)
    _seed_message(env, tid=1, cid=cid, content="synthetic patient text")
    _seed_draft(env, tid=1, uid=101, cid=cid, state="ready")
    _seed_run(env, tid=1, uid=101, cid=cid, rid=str(uuid.uuid4()),
              diag_expiry=now + timedelta(days=1), ref="fresh-provider-ref")
    # Redaction-due run lives on a different conversation with no open uncertain
    # execution; the uncertain execution below must defer its own diagnostics.
    redaction_cid = str(uuid.uuid4())
    _seed_conversation(env, tid=1, uid=101, cid=redaction_cid, created=now - timedelta(days=95),
                       last_message=now - timedelta(days=95), expires=now + timedelta(days=1))
    _seed_run(env, tid=1, uid=101, cid=redaction_cid, rid=str(uuid.uuid4()),
              diag_expiry=now - timedelta(microseconds=1), ref="expired-provider-ref")
    uncertain_cid = str(uuid.uuid4())
    _seed_conversation(env, tid=1, uid=101, cid=uncertain_cid, created=now - timedelta(days=95),
                       last_message=now - timedelta(days=95), expires=now + timedelta(days=1))
    _seed_run(env, tid=1, uid=101, cid=uncertain_cid, rid=str(uuid.uuid4()),
              diag_expiry=now - timedelta(microseconds=1), ref="uncertain-provider-ref",
              state="uncertain")
    _seed_execution(env, tid=1, uid=101, cid=uncertain_cid, state="uncertain")
    _seed_execution(env, tid=1, uid=101, cid=cid, state="succeeded")
    # Tombstone with purge_completed_at NULL (as the DELETE endpoint writes it).
    engine = create_engine(env["admin_url"], future=True)
    with engine.begin() as cx:
        cx.execute(
            text(
                "INSERT INTO assistant_deletion_records "
                "(id, tenant_id, owner_user_id, conversation_id, safe_reason, deleted_at, created_at, updated_at) "
                "VALUES (:id, 1, 101, :cid, 'user_deleted', :d, now(), now())"
            ),
            {"id": str(uuid.uuid4()), "cid": cid, "d": deleted_at},
        )
    engine.dispose()
    _seed_durable_records(env)

    before = _counts(env, cid=cid, tid=1)
    assert before == {"conversation": 1, "messages": 1, "drafts": 1,
                      "tombstones": 1, "runs": 1, "executions": 1}

    db_engine, factory = _sys_factory(env)
    try:
        async with factory() as db:
            result = await run_assistant_retention_batch(db, now=now)
        assert result.status == "success"
        assert result.conversations_purged == 1
        assert result.messages_deleted == 1 and result.drafts_deleted == 1
        assert result.deferred_uncertain_runs >= 1  # uncertain diagnostics deferred

        # Idempotent rerun (restart) must not change anything.
        async with factory() as db:
            second = await run_assistant_retention_batch(db, now=now)
        assert second.conversations_purged == 0 and second.messages_deleted == 0
    finally:
        await db_engine.dispose()

    after = _counts(env, cid=cid, tid=1)
    assert after["conversation"] == 0 and after["messages"] == 0 and after["drafts"] == 0
    assert after["tombstones"] == 1  # durable forever
    assert after["runs"] == 1 and after["executions"] == 1  # reconciliation evidence kept

    engine = create_engine(env["admin_url"], future=True)
    with engine.begin() as cx:
        refs = cx.execute(
            text("SELECT provider_request_ref, safe_error_code, execution_receipt_refs, "
                 "dispatch_state FROM assistant_request_runs WHERE tenant_id=1 "
                 "ORDER BY provider_request_ref NULLS LAST")
        ).all()
        assert any(r[0] == "fresh-provider-ref" for r in refs)  # not yet due
        assert any(r[0] is None for r in refs)  # 90d redacted
        assert any(r[0] == "uncertain-provider-ref" for r in refs)  # deferred
        assert all(r[2] == {"tool": "t", "assistant_message_id": "m"} for r in refs)
        assert cx.execute(text("SELECT count(*) FROM payments WHERE tenant_id=1")).scalar_one() == 1
        assert cx.execute(text("SELECT count(*) FROM treatments WHERE tenant_id=1 "
                               "AND notes='synthetic clinical note'")).scalar_one() == 1
        assert cx.execute(text("SELECT consumed_count FROM ai_quota_windows WHERE tenant_id=1")).scalar_one() == 2
        assert cx.execute(text("SELECT count(*) FROM ai_reservations WHERE tenant_id=1")).scalar_one() == 1
    engine.dispose()


@pytest.mark.asyncio
async def test_t036_two_workers_and_restart_no_lost_tombstone(clean_assistant):
    env = clean_assistant
    now = _utcnow()
    created = now - timedelta(days=35)
    deleted = now - timedelta(hours=26)
    cids = []
    engine = create_engine(env["admin_url"], future=True)
    with engine.begin() as cx:
        for i in range(4):
            cid = str(uuid.uuid4())
            cids.append(cid)
            cx.execute(
                text(
                    "INSERT INTO assistant_conversations (id, tenant_id, owner_user_id, kind, "
                    "last_message_at, expires_at, deleted_at, version, created_at, updated_at) "
                    "VALUES (:id, 1, 101, 'general', :c, :e, :d, 1, :c, :c)"
                ),
                {"id": cid, "c": created, "e": created + timedelta(days=30), "d": deleted},
            )
            cx.execute(
                text(
                    "INSERT INTO assistant_deletion_records (id, tenant_id, owner_user_id, "
                    "conversation_id, safe_reason, deleted_at, created_at, updated_at) "
                    "VALUES (:id, 1, 101, :cid, 'user_deleted', :d, now(), now())"
                ),
                {"id": str(uuid.uuid4()), "cid": cid, "d": deleted},
            )
            cx.execute(
                text(
                    "INSERT INTO assistant_messages (id, conversation_id, tenant_id, author, "
                    "encrypted_content, created_at, updated_at) "
                    "VALUES (:id, :cid, 1, 'user', 'enc-token', now(), now())"
                ),
                {"id": str(uuid.uuid4()), "cid": cid},
            )
    engine.dispose()

    db_engine, factory = _sys_factory(env)
    try:
        async def worker():
            async with factory() as db:
                return await run_assistant_retention_batch(db, now=now, batch_size=10)

        results = await asyncio.gather(worker(), worker())
        total = sum(r.conversations_purged for r in results)
        assert total == 4, results
        # One worker may observe 'overlap'; either way no tombstone is lost.
        assert all(r.status in ("success", "overlap") for r in results)
        async with factory() as db:
            restart = await run_assistant_retention_batch(db, now=now, batch_size=10)
        assert restart.conversations_purged == 0
    finally:
        await db_engine.dispose()

    engine = create_engine(env["admin_url"], future=True)
    with engine.begin() as cx:
        assert cx.execute(text("SELECT count(*) FROM assistant_deletion_records WHERE tenant_id=1")).scalar_one() == 4
        assert cx.execute(text("SELECT count(*) FROM assistant_conversations WHERE tenant_id=1")).scalar_one() == 0
        assert cx.execute(text("SELECT count(*) FROM assistant_messages WHERE tenant_id=1")).scalar_one() == 0
    engine.dispose()


@pytest.mark.asyncio
async def test_t036_partial_failure_rollback_and_safe_job_error(clean_assistant):
    env = clean_assistant
    now = _utcnow()
    created = now - timedelta(days=35)
    deleted = now - timedelta(hours=26)
    cid = str(uuid.uuid4())
    engine = create_engine(env["admin_url"], future=True)
    with engine.begin() as cx:
        cx.execute(
            text(
                "INSERT INTO assistant_conversations (id, tenant_id, owner_user_id, kind, "
                "last_message_at, expires_at, deleted_at, version, created_at, updated_at) "
                "VALUES (:id, 1, 101, 'general', :c, :e, :d, 1, :c, :c)"
            ),
            {"id": cid, "c": created, "e": created + timedelta(days=30), "d": deleted},
        )
        cx.execute(
            text(
                "INSERT INTO assistant_deletion_records (id, tenant_id, owner_user_id, "
                "conversation_id, safe_reason, deleted_at, created_at, updated_at) "
                "VALUES (:id, 1, 101, :cid, 'user_deleted', :d, now(), now())"
            ),
            {"id": str(uuid.uuid4()), "cid": cid, "d": deleted},
        )
        cx.execute(
            text(
                "INSERT INTO assistant_messages (id, conversation_id, tenant_id, author, "
                "encrypted_content, created_at, updated_at) "
                "VALUES (:id, :cid, 1, 'user', 'enc-token', now(), now())"
            ),
            {"id": str(uuid.uuid4()), "cid": cid},
        )
    engine.dispose()

    def boom(stage, result):
        if stage == "before_purge":
            raise RuntimeError("synthetic patient name leaked in exception message")

    db_engine, factory = _sys_factory(env)
    try:
        async with factory() as db:
            with pytest.raises(RuntimeError):
                await run_assistant_retention_batch(db, now=now, failure_hook=boom)
        # Atomic rollback: nothing was purged and no tombstone marked complete.
        counts = _counts(env, cid=cid, tid=1)
        assert counts["conversation"] == 1 and counts["messages"] == 1
        assert counts["tombstones"] == 1

        # The job wrapper records a closed, content-free failure outcome.
        async with factory() as db:
            with pytest.raises(RuntimeError):
                await execute_assistant_retention_event(db, object(), now=now, failure_hook=boom)  # type: ignore[arg-type]
        engine = create_engine(env["admin_url"], future=True)
        with engine.begin() as cx:
            row = cx.execute(
                text("SELECT status, error_message FROM background_jobs WHERE job_name=:j "
                     "ORDER BY id DESC LIMIT 1"),
                {"j": RETENTION_JOB_NAME},
            ).one()
        engine.dispose()
        assert row[0] == "failed"
        assert row[1].startswith(SAFE_FAILURE_CODE)
        assert "patient" not in row[1] and "leaked" not in row[1]

        # Retry after the transient fault succeeds and is idempotent.
        async with factory() as db:
            ok = await run_assistant_retention_batch(db, now=now)
        assert ok.conversations_purged == 1
        assert _counts(env, cid=cid, tid=1)["conversation"] == 0
    finally:
        await db_engine.dispose()


@pytest.mark.asyncio
async def test_t036_tenant_owner_segregation_and_restricted_role(clean_assistant):
    env = clean_assistant
    now = _utcnow()
    created = now - timedelta(days=35)
    deleted = now - timedelta(hours=26)
    engine = create_engine(env["admin_url"], future=True)
    cids = {}
    with engine.begin() as cx:
        for key, tid, uid in (("c1a", 1, 101), ("c1b", 1, 102), ("c2a", 2, 201)):
            cid = str(uuid.uuid4())
            cids[key] = cid
            cx.execute(
                text(
                    "INSERT INTO assistant_conversations (id, tenant_id, owner_user_id, kind, "
                    "last_message_at, expires_at, deleted_at, version, created_at, updated_at) "
                    "VALUES (:id, :tid, :uid, 'general', :c, :e, :d, 1, :c, :c)"
                ),
                {"id": cid, "tid": tid, "uid": uid, "c": created,
                 "e": created + timedelta(days=30), "d": deleted},
            )
            cx.execute(
                text(
                    "INSERT INTO assistant_deletion_records (id, tenant_id, owner_user_id, "
                    "conversation_id, safe_reason, deleted_at, created_at, updated_at) "
                    "VALUES (:id, :tid, :uid, :cid, 'user_deleted', :d, now(), now())"
                ),
                {"id": str(uuid.uuid4()), "tid": tid, "uid": uid, "cid": cid, "d": deleted},
            )
    engine.dispose()

    db_engine, factory = _sys_factory(env)
    try:
        # Bounded batch_size=1: sweep repeatedly; each row is scoped by tenant+owner.
        for _ in range(3):
            async with factory() as db:
                await run_assistant_retention_batch(db, now=now, batch_size=1)
    finally:
        await db_engine.dispose()
    after = _counts(env, cid=cids["c1a"], tid=1)
    assert after["conversation"] == 0
    assert _counts(env, cid=cids["c1b"], tid=1)["conversation"] == 0
    assert _counts(env, cid=cids["c2a"], tid=2)["conversation"] == 0
    assert _counts(env, cid=cids["c1a"], tid=1)["tombstones"] == 1
    assert _counts(env, cid=cids["c2a"], tid=2)["tombstones"] == 1

    # A restricted NOBYPASSRLS role bound to tenant 2 cannot see tenant 1 rows.
    # No bypass GUC is used anywhere in tenant/worker code; tenancy is enforced
    # by the database role + RLS, with explicit predicates in the system batch.
    app_engine = create_engine(env["app_url"], future=True)
    try:
        with app_engine.begin() as cx:
            is_bypass = cx.execute(
                text("SELECT rolbypassrls FROM pg_roles WHERE rolname = current_user")
            ).scalar_one()
            assert is_bypass is False
            cx.execute(text("SET LOCAL rls.tenant_id='2'"))
            cx.execute(text("SET LOCAL rls.user_id='201'"))
            visible = cx.execute(
                text("SELECT count(*) FROM assistant_deletion_records WHERE tenant_id=1")
            ).scalar_one()
            assert visible == 0
    finally:
        app_engine.dispose()


@asynccontextmanager
async def _http_client(app_engine, user) -> AsyncIterator[AsyncClient]:
    factory = async_sessionmaker(app_engine, class_=AsyncSession, expire_on_commit=False)

    async def _override_db():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_async_db] = _override_db
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_current_tenant_id] = lambda: user.tenant_id
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver",
            headers={"Authorization": "Bearer synthetic"},
        ) as client:
            yield client
    finally:
        app.dependency_overrides.clear()


def _set_expiry(env, cid, expires):
    engine = create_engine(env["admin_url"], future=True)
    with engine.begin() as cx:
        cx.execute(
            text("UPDATE assistant_conversations SET expires_at=:e WHERE id=:id"),
            {"e": expires, "id": cid},
        )
    engine.dispose()


@pytest.mark.asyncio
async def test_t036_public_expiry_delete_and_late_replay(clean_assistant):
    """Production HTTP entry points hide expired/deleted conversations immediately.

    Also proves that a late result/replay cannot reintroduce content, that
    unexecuted drafts are cancelled while an executing action is *not* claimed
    cancelled, and that the exact UTC boundary is inclusive-expired.
    """
    env = clean_assistant
    engine = create_async_engine(env["app_async"], future=True)
    user = models.User(
        id=101, tenant_id=1, username="c1owner", role="doctor",
        patient_visibility_mode="all_assigned", is_active=True,
    )
    try:
        async with _http_client(engine, user) as client:
            created = await client.post("/api/v1/ai/conversations", json={"kind": "general"})
            assert created.status_code == 201
            cid = created.json()["data"]["id"]

            # Active before the deadline (exact microsecond boundary is covered
            # by the pure clock-controlled test; HTTP adds request latency).
            _set_expiry(env, cid, _utcnow() + timedelta(minutes=1))
            assert (await client.get(f"/api/v1/ai/conversations/{cid}")).status_code == 200

            # At the exact deadline the conversation is already expired.
            _set_expiry(env, cid, _utcnow() - timedelta(microseconds=1))
            assert (await client.get(f"/api/v1/ai/conversations/{cid}")).status_code == 404
            listed = await client.get("/api/v1/ai/conversations")
            assert all(c["id"] != cid for c in listed.json()["data"])
            late = await client.post(
                f"/api/v1/ai/conversations/{cid}/messages",
                json={"author": "user", "content": "late provider result", "client_request_id": "late-1"},
            )
            assert late.status_code == 404

        # Fresh conversation: delete must cancel unexecuted drafts only.
        async with _http_client(engine, user) as client:
            created = await client.post("/api/v1/ai/conversations", json={"kind": "general"})
            cid2 = created.json()["data"]["id"]
            _seed_draft(env, tid=1, uid=101, cid=cid2, state="ready")
            _seed_draft(env, tid=1, uid=101, cid=cid2, state="executing")
            _seed_message(env, tid=1, cid=cid2, content="synthetic chat")

            deleted = await client.delete(f"/api/v1/ai/conversations/{cid2}")
            assert deleted.status_code == 200
            data = deleted.json()["data"]
            assert data["invalidated_drafts_count"] == 1
            assert data["has_executing_drafts"] is True and data["executing_drafts_count"] == 1
            assert data["tombstone_recorded"] is True

            # Immediately hidden; replay/late result cannot reintroduce content.
            assert (await client.get(f"/api/v1/ai/conversations/{cid2}")).status_code == 404
            replay = await client.post(
                f"/api/v1/ai/conversations/{cid2}/messages",
                json={"author": "user", "content": "replay after delete", "client_request_id": "late-2"},
            )
            assert replay.status_code == 404
            assert (await client.post(
                f"/api/v1/ai/conversations/{cid2}/send",
                json={"text": "late provider completion", "client_request_id": "late-3"},
            )).status_code == 404

        # Idempotent delete and durable tombstone.
        async with _http_client(engine, user) as client:
            again = await client.delete(f"/api/v1/ai/conversations/{cid2}")
            assert again.status_code == 200 and again.json()["data"]["already_deleted"] is True

        c = _counts(env, cid=cid2, tid=1)
        assert c["messages"] == 1  # no content reintroduced by replay/completion
        engine2 = create_engine(env["admin_url"], future=True)
        with engine2.begin() as cx:
            states = cx.execute(
                text("SELECT state FROM assistant_action_drafts WHERE tenant_id=1 AND conversation_id=:c ORDER BY state"),
                {"c": cid2},
            ).scalars().all()
        engine2.dispose()
        assert states.count("cancelled") == 1
        assert states.count("executing") == 1
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t036_scheduler_disabled_by_default_and_content_free_event(clean_assistant, monkeypatch):
    env = clean_assistant
    db_engine, factory = _sys_factory(env)
    try:
        monkeypatch.delenv("ASSISTANT_RETENTION_SCHEDULER_ENABLED", raising=False)
        async with factory() as db:
            disabled = await schedule_due_assistant_retention(db, now=_utcnow())
        assert disabled.status == "disabled"

        monkeypatch.setenv("ASSISTANT_RETENTION_SCHEDULER_ENABLED", "true")
        now = _utcnow()
        async with factory() as db:
            first = await schedule_due_assistant_retention(db, now=now)
            second = await schedule_due_assistant_retention(db, now=now)
        assert first.status == "scheduled" and second.status == "duplicate"
        engine = create_engine(env["admin_url"], future=True)
        with engine.begin() as cx:
            payload = cx.execute(
                text("SELECT payload FROM domain_events WHERE event_type='system.assistant_retention.requested' "
                     "ORDER BY id DESC LIMIT 1")
            ).scalar_one()
        engine.dispose()
        assert set(payload) == {"scheduled_for", "missed_run"}
        assert "patient" not in str(payload).lower()
    finally:
        await db_engine.dispose()


# ---------------------------------------------------------------------------
# R2 regressions — the four independent R1 failures plus the deeper invariants.
# ---------------------------------------------------------------------------


def _add_tombstone_at(env, cid, deleted_at):
    engine = create_engine(env["admin_url"], future=True)
    try:
        with engine.begin() as cx:
            cx.execute(
                text(
                    "INSERT INTO assistant_deletion_records "
                    "(id, tenant_id, owner_user_id, conversation_id, safe_reason, "
                    "deleted_at, created_at, updated_at) "
                    "VALUES (:id, 1, 101, :cid, 'user_deleted', :d, now(), now())"
                ),
                {"id": str(uuid.uuid4()), "cid": cid, "d": deleted_at},
            )
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_t036_r2_bounded_batches_drain_by_deadline(clean_assistant):
    """More than one small batch drains every due row in chronological order."""
    env = clean_assistant
    now = _utcnow()
    created = now - timedelta(days=2)
    # Deadlines deliberately seeded out of insertion order.
    cids = [str(uuid.uuid4()) for _ in range(3)]
    for cid, deleted in zip(
        cids,
        [now - timedelta(hours=2), now - timedelta(hours=23, minutes=59), now - timedelta(hours=26)],
    ):
        _seed_conversation(env, tid=1, uid=101, cid=cid, created=created,
                           last_message=created, expires=created + timedelta(days=30), deleted=deleted)
        _seed_message(env, tid=1, cid=cid, content="synthetic private text")
        _add_tombstone_at(env, cid, deleted)

    engine, factory = _sys_factory(env)
    try:
        purged_order = []
        for _ in range(3):
            async with factory() as db:
                result = await run_assistant_retention_batch(db, now=now, batch_size=1)
            assert result.conversations_purged == 1
            # The oldest deadline is selected first.
            remaining = [c for c in cids if _counts(env, cid=c, tid=1)["messages"] == 1]
            if remaining and len(remaining) < len(cids):
                purged_order.append(set(cids) - set(remaining))
        assert _counts(env, cid=cids[2], tid=1)["messages"] == 0  # 26h-old first
        assert cids[2] in purged_order[0]
        async with factory() as db:
            final = await run_assistant_retention_batch(db, now=now, batch_size=1)
        assert final.conversations_purged == 0
        assert final.backlog_remaining == 0
        # Every tombstone is indefinite.
        for cid in cids:
            assert _counts(env, cid=cid, tid=1)["tombstones"] == 1
        # Content-free metric: no text, only counters.
        assert all(isinstance(v, int) for k, v in final.as_safe_dict().items() if k != "status")
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t036_r2_identity_shell_cleared_after_settlement(clean_assistant):
    """A retained shell is removed only after the prior claim is terminal."""
    env = clean_assistant
    now = _utcnow()
    created = now - timedelta(days=2)
    deleted = now - timedelta(hours=25)
    cid = str(uuid.uuid4())
    _seed_conversation(env, tid=1, uid=101, cid=cid, created=created,
                       last_message=created, expires=created + timedelta(days=30), deleted=deleted)
    _seed_message(env, tid=1, cid=cid, content="synthetic private text")
    draft_id = _seed_draft(env, tid=1, uid=101, cid=cid, state="executing")
    exec_id = _seed_execution(env, tid=1, uid=101, cid=cid, state="executing")
    _add_tombstone_at(env, cid, deleted)

    engine, factory = _sys_factory(env)
    try:
        async with factory() as db:
            first = await run_assistant_retention_batch(db, now=now)
            assert first.identity_shells_retained == 1
            assert first.conversations_purged == 0
            # Identity + content-free digest survive; encrypted params erased.
            row = (await db.execute(text(
                "SELECT encrypted_parameters, payload_digest FROM assistant_action_drafts "
                "WHERE id=:d AND tenant_id=1"
            ), {"d": draft_id})).one()
            assert row[0] == ERASED_DRAFT_PARAMS_MARKER
            assert row[1] and len(row[1]) == 64
        # Settle the prior claim; no truthless cancellation/failure is claimed.
        sync = create_engine(env["admin_url"], future=True)
        with sync.begin() as cx:
            cx.execute(text(
                "UPDATE assistant_executions SET state='succeeded', outcome_code='execution_succeeded', "
                "completed_at=now() WHERE id=:e AND tenant_id=1"
            ), {"e": exec_id})
            cx.execute(text(
                "UPDATE assistant_action_drafts SET state='succeeded' WHERE id=:d AND tenant_id=1"
            ), {"d": draft_id})
        sync.dispose()
        async with factory() as db:
            second = await run_assistant_retention_batch(db, now=now)
            assert second.shells_cleared == 1
        c = _counts(env, cid=cid, tid=1)
        assert c["conversation"] == 0 and c["drafts"] == 0 and c["messages"] == 0
        assert c["tombstones"] == 1 and c["executions"] == 1  # receipt preserved
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t036_r2_public_create_and_append_anchor_expires_at(clean_assistant):
    """Real public endpoints persist expires_at at the same UTC anchor."""
    env = clean_assistant
    engine = create_async_engine(env["app_async"], future=True)
    user = models.User(
        id=101, tenant_id=1, username="c1owner", role="doctor",
        patient_visibility_mode="all_assigned", is_active=True,
    )
    try:
        async with _http_client(engine, user) as client:
            created = await client.post("/api/v1/ai/conversations", json={"kind": "general"})
            assert created.status_code == 201, created.text
            cid = created.json()["data"]["id"]
            # Empty conversation anchors at created_at (one exact UTC instant).
            sync = create_engine(env["admin_url"], future=True)
            with sync.begin() as cx:
                row = cx.execute(text(
                    "SELECT created_at, last_message_at, expires_at FROM assistant_conversations "
                    "WHERE id=:c AND tenant_id=1"
                ), {"c": cid}).one()
            sync.dispose()
            assert row[1] is None
            assert row[2] == row[0] + timedelta(days=30)

            appended = await client.post(
                f"/api/v1/ai/conversations/{cid}/messages",
                json={"author": "user", "content": "synthetic anchored message",
                      "client_request_id": "t036-anchor-1"},
            )
            assert appended.status_code == 200, appended.text
            sync = create_engine(env["admin_url"], future=True)
            with sync.begin() as cx:
                row2 = cx.execute(text(
                    "SELECT last_message_at, expires_at FROM assistant_conversations "
                    "WHERE id=:c AND tenant_id=1"
                ), {"c": cid}).one()
            sync.dispose()
            assert row2[1] == row2[0] + timedelta(days=30)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t036_r2_standalone_worker_verifies_system_role(clean_assistant, monkeypatch):
    """The standalone entry point verifies isolated synthetic roles first."""
    from backend import database

    env = clean_assistant
    engine, factory = _sys_factory(env)
    called = []

    async def _spy():
        called.append(True)

    @asynccontextmanager
    async def _scope():
        async with factory() as db:
            yield db

    monkeypatch.setattr(database, "verify_system_database_role", _spy)
    monkeypatch.setattr(database, "system_session_scope", _scope)
    try:
        result = await run_retention_worker_once(now=_utcnow())
        assert called == [True]
        assert result.status == "success"

        # The real verifier passes with isolated synthetic app/sys PG14 roles.
        app_engine = create_async_engine(env["app_async"], future=True)
        sys_engine = create_async_engine(env["sys_async"], future=True)
        monkeypatch.setattr(database, "async_engine", app_engine)
        monkeypatch.setattr(database, "system_async_engine", sys_engine)
        monkeypatch.setattr(database, "ASYNC_DATABASE_URL", env["app_async"])
        await database.verify_system_database_role()
        await app_engine.dispose()
        await sys_engine.dispose()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t036_r2_two_phase_race_delete_retention_then_settle(clean_assistant, monkeypatch):
    """T028 two-phase claim settles after DELETE + retention pause; no resurrection.

    A synthetic writer double pauses after the durable phase-1 claim.  While it
    is paused the conversation is deleted at the real service entrypoint and the
    retention batch purges content into a hidden identity shell.  On resume the
    real phase-2 finalization stores the receipt using a content-free digest
    proof; no fresh work or restored conversation appears and clinical/finance/
    quota evidence is preserved.
    """
    from types import SimpleNamespace

    from backend.services import knowledge_service as knowledge_service_module
    from backend.services.assistant_action_executor import (
        ActionExecutor,
        ActionWriteOutcome,
        compute_idempotency_key_digest,
    )
    from backend.services.assistant_actions_service import AssistantActionsService
    from backend.services.assistant_conversations_service import delete_conversation
    from backend.schemas.assistant_actions import ActionDraftConfirmRequest

    env = clean_assistant
    now = _utcnow()
    cid = str(uuid.uuid4())
    created = now - timedelta(hours=2)
    _seed_conversation(env, tid=1, uid=101, cid=cid, created=created,
                       last_message=created, expires=created + timedelta(days=30))
    _seed_message(env, tid=1, cid=cid, content="synthetic private text")
    draft_id = _seed_draft(env, tid=1, uid=101, cid=cid, state="ready",
                           tool="learn_clinic_info")
    _seed_durable_records(env)

    class _StoreDouble:
        collection = SimpleNamespace(id="synthetic-collection")

    monkeypatch.setattr(
        knowledge_service_module.KnowledgeService,
        "require_real_store",
        lambda self: _StoreDouble(),
    )

    entered = asyncio.Event()
    resume = asyncio.Event()

    engine, factory = _sys_factory(env)
    try:
        async with factory() as db:
            user = (await db.execute(select(models.User).where(
                models.User.id == 101, models.User.tenant_id == 1
            ))).scalar_one()
            conv = (await db.execute(select(AssistantConversation).where(
                AssistantConversation.id == cid, AssistantConversation.tenant_id == 1
            ))).scalar_one()
            draft = (await db.execute(select(AssistantActionDraft).where(
                AssistantActionDraft.id == draft_id, AssistantActionDraft.tenant_id == 1
            ))).scalar_one()
            actions_svc = AssistantActionsService(db, user, tenant_id=1)
            executor = ActionExecutor(db, user, tenant_id=1)

            spec = SimpleNamespace(tool_name="learn_clinic_info")

            async def _paused_writer(ctx):
                entered.set()
                await resume.wait()
                return ActionWriteOutcome(
                    state="succeeded",
                    target_entity_type="knowledge_entry",
                    target_entity_id=str(uuid.uuid4()),
                    outcome_code="knowledge_learned",
                )

            spec.handler = _paused_writer
            payload = ActionDraftConfirmRequest(
                version=1,
                challenge="t036-two-phase-challenge-1234",
                idempotency_key="t036-two-phase-key",
            )
            task = asyncio.create_task(executor._execute_external_two_phase_action(
                actions_svc=actions_svc,
                writer=spec,
                conv=conv,
                validated_draft=draft,
                validated=SimpleNamespace(params={"info_text": "synthetic knowledge"}),
                payload=payload,
                key_digest=compute_idempotency_key_digest("t036-two-phase-key"),
                run_client_req_id="t036-two-phase-req",
                confirm_fp="t036-two-phase-fp",
                live_actor=user,
            ))
            await asyncio.wait_for(entered.wait(), timeout=10.0)
            # Phase 1 is committed: an executing claim now exists.
            assert (await db.execute(text(
                "SELECT state FROM assistant_executions WHERE tenant_id=1 AND conversation_id=:c"
            ), {"c": cid})).scalar_one() == "executing"

            # DELETE + retention while the external write completion is paused.
            async with factory() as delete_db:
                deleted = await delete_conversation(
                    delete_db, current_user=user, tenant_id=1, conversation_id=cid
                )
                assert deleted.tombstone_recorded is True
            async with factory() as purge_db:
                # Use the real wall clock: the DELETE just wrote its tombstone
                # at actual now, so a stale pre-DELETE `now` would not select it.
                purged = await run_assistant_retention_batch(purge_db, now=_utcnow())
            assert purged.identity_shells_retained == 1
            assert _counts(env, cid=cid, tid=1)["messages"] == 0

            resume.set()
            outcome = await asyncio.wait_for(task, timeout=10.0)

        assert outcome is not None
        async with factory() as db:
            exec_state, outcome_code = (await db.execute(text(
                "SELECT state, outcome_code FROM assistant_executions "
                "WHERE tenant_id=1 AND conversation_id=:c"
            ), {"c": cid})).one()
            assert exec_state == "succeeded"
            assert outcome_code == "knowledge_learned"
            run_dispatch, refs = (await db.execute(text(
                "SELECT dispatch_state, execution_receipt_refs FROM assistant_request_runs "
                "WHERE tenant_id=1 AND conversation_id=:c"
            ), {"c": cid})).one()
            assert run_dispatch == "succeeded"
            assert refs["saved"] is True and refs["executed"] is True
            draft_state, params = (await db.execute(text(
                "SELECT state, encrypted_parameters FROM assistant_action_drafts "
                "WHERE tenant_id=1 AND conversation_id=:c"
            ), {"c": cid})).one()
            assert draft_state == "succeeded"
            assert params == ERASED_DRAFT_PARAMS_MARKER  # no content reintroduced
            # The expired/deleted conversation was NOT restored to active state.
            deleted_at = (await db.execute(text(
                "SELECT deleted_at FROM assistant_conversations WHERE id=:c AND tenant_id=1"
            ), {"c": cid})).scalar_one()
            assert deleted_at is not None

        c = _counts(env, cid=cid, tid=1)
        assert c["messages"] == 0 and c["tombstones"] == 1 and c["executions"] == 1
        # No fresh work: a follow-up batch clears the obsolete shell but keeps
        # the receipt and every clinical/finance/quota record.
        async with factory() as db:
            await run_assistant_retention_batch(db, now=_utcnow())
        assert _counts(env, cid=cid, tid=1)["conversation"] == 0
        engine2 = create_engine(env["admin_url"], future=True)
        with engine2.begin() as cx:
            assert cx.execute(text("SELECT count(*) FROM payments WHERE tenant_id=1")).scalar_one() == 1
            assert cx.execute(text("SELECT count(*) FROM treatments WHERE tenant_id=1 "
                                   "AND notes='synthetic clinical note'")).scalar_one() == 1
            assert cx.execute(text("SELECT consumed_count FROM ai_quota_windows WHERE tenant_id=1")).scalar_one() == 2
            assert cx.execute(text("SELECT count(*) FROM ai_reservations WHERE tenant_id=1")).scalar_one() == 1
            assert cx.execute(text("SELECT count(*) FROM assistant_executions WHERE tenant_id=1 "
                                   "AND conversation_id=:c AND state='succeeded'"), {"c": cid}).scalar_one() == 1
        engine2.dispose()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t036_r2_cli_failure_is_sanitized_and_nonzero(monkeypatch, caplog):
    """The standalone CLI never prints an exception body and exits nonzero."""
    from backend.workers import assistant_retention_worker as worker

    canary = "synthetic-cli-private-canary"

    async def _boom(*args, **kwargs):
        raise RuntimeError(canary)

    monkeypatch.setattr(worker, "run_once", _boom)
    exit_code = await worker.main(["--once"])
    assert exit_code == 1
    assert canary not in caplog.text


@pytest.mark.asyncio
async def test_t036_r2_legacy_soft_deleted_rows_reconciled(clean_assistant):
    """Soft-deleted rows with no tombstone are reconciled, not left resident."""
    env = clean_assistant
    now = _utcnow()
    created = now - timedelta(days=2)
    deleted = now - timedelta(hours=3)
    cid = str(uuid.uuid4())
    _seed_conversation(env, tid=1, uid=101, cid=cid, created=created,
                       last_message=created, expires=created + timedelta(days=30), deleted=deleted)
    _seed_message(env, tid=1, cid=cid, content="synthetic private text")
    # No deletion record: this is a legacy soft-deleted row.
    assert _counts(env, cid=cid, tid=1)["tombstones"] == 0
    engine, factory = _sys_factory(env)
    try:
        async with factory() as db:
            result = await run_assistant_retention_batch(db, now=now, batch_size=1)
            assert result.legacy_tombstones_reconciled == 1
            assert result.conversations_purged == 1
        c = _counts(env, cid=cid, tid=1)
        assert c["conversation"] == 0 and c["messages"] == 0
        assert c["tombstones"] == 1  # tombstone created, then indefinite
        sync = create_engine(env["admin_url"], future=True)
        with sync.begin() as cx:
            reason = cx.execute(text(
                "SELECT safe_reason FROM assistant_deletion_records "
                "WHERE tenant_id=1 AND conversation_id=:c"
            ), {"c": cid}).scalar_one()
        sync.dispose()
        assert reason == "user_deleted"
        async with factory() as db:
            assert await count_due_retention_backlog(db, now=now) == 0
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t036_r2_public_send_anchors_expires_at(
    pg_t020_env, _clean_t020_state, monkeypatch  # noqa: F811
):
    """The real /send entrypoint anchors expiry at persisted last_message_at."""
    import json
    from datetime import timedelta as _timedelta
    from unittest.mock import AsyncMock

    from backend.ai.agent.core import AIAgent
    from backend.tests.provider_profile_test_helper import make_async_test_double
    from backend.tests.test_ai_t020_wired_conversation_and_diagnostics import _completion

    assert pg_t020_env is not None
    engine = create_async_engine(pg_t020_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        doctor = await _load_user(factory, 101, 1)
        agent = AIAgent()
        agent.client = make_async_test_double(
            AsyncMock(
                return_value=_completion(
                    json.dumps({"message": "synthetic anchored answer"})
                )
            )
        )
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)
        async with _http_client_for_user(factory, doctor) as client:
            created = await client.post("/api/v1/ai/conversations", json={"kind": "general"})
            assert created.status_code == 201, created.text
            cid = created.json()["data"]["id"]
            sent = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={"text": "synthetic anchored send", "client_request_id": "t036-send-anchor"},
            )
            assert sent.status_code == 200, sent.text
            sync = create_engine(pg_t020_env["admin_url"], future=True)
            with sync.begin() as cx:
                anchor, expires = cx.execute(text(
                    "SELECT last_message_at, expires_at FROM assistant_conversations "
                    "WHERE id=:c AND tenant_id=1"
                ), {"c": cid}).one()
            sync.dispose()
            assert anchor is not None
            assert expires == anchor + _timedelta(days=30)
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# R3 regressions — persisted anchor under hand-written timestamps and the
# production outbox handler / scheduler draining more than one bounded batch.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_t036_r3_anchor_uses_persisted_timestamp_not_fresh_clock(clean_assistant):
    """Hand-written earlier message timestamps never skew the 30-day anchor.

    The anchor is the exact stored latest message timestamp, not a fresh clock
    read taken when the conversation row is updated.
    """
    env = clean_assistant
    engine = create_async_engine(env["app_async"], future=True)
    user = models.User(
        id=101, tenant_id=1, username="c1owner", role="doctor",
        patient_visibility_mode="all_assigned", is_active=True,
    )
    try:
        async with _http_client(engine, user) as client:
            created = await client.post("/api/v1/ai/conversations", json={"kind": "general"})
            assert created.status_code == 201
            cid = created.json()["data"]["id"]
            first = await client.post(
                f"/api/v1/ai/conversations/{cid}/messages",
                json={"author": "user", "content": "first synthetic message",
                      "client_request_id": "t036-r3-anchor-1"},
            )
            assert first.status_code == 200, first.text

            # Hand-write an EARLIER created_at onto the persisted message row.
            sync = create_engine(env["admin_url"], future=True)
            with sync.begin() as cx:
                msg_id = cx.execute(text(
                    "SELECT id FROM assistant_messages WHERE conversation_id=:c "
                    "AND tenant_id=1 ORDER BY created_at LIMIT 1"
                ), {"c": cid}).scalar_one()
                earlier = _utcnow() - timedelta(days=10)
                cx.execute(text(
                    "UPDATE assistant_messages SET created_at=:e, updated_at=:e "
                    "WHERE id=:m AND tenant_id=1"
                ), {"e": earlier, "m": msg_id})
            sync.dispose()

            # A second append recomputes the anchor from the exact stored max.
            second = await client.post(
                f"/api/v1/ai/conversations/{cid}/messages",
                json={"author": "assistant", "content": "second synthetic message",
                      "client_request_id": "t036-r3-anchor-2"},
            )
            assert second.status_code == 200, second.text
            sync = create_engine(env["admin_url"], future=True)
            with sync.begin() as cx:
                anchor, expires, max_created = cx.execute(text(
                    "SELECT c.last_message_at, c.expires_at, "
                    "(SELECT max(m.created_at) FROM assistant_messages m "
                    " WHERE m.conversation_id=c.id AND m.tenant_id=c.tenant_id) "
                    "FROM assistant_conversations c WHERE c.id=:c AND c.tenant_id=1"
                ), {"c": cid}).one()
            sync.dispose()
            assert anchor == max_created
            assert expires == anchor + timedelta(days=30)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t036_r3_production_handler_and_scheduler_drain_multiple_batches(
    clean_assistant, monkeypatch, caplog
):
    """Production outbox handler + scheduler drain more than one bounded batch.

    Under a fixed test clock, one scheduled event plus bounded continuation
    events purge every due conversation; the handler emits a content-free
    deadline/backlog outcome for each actual outbox run.
    """
    import logging

    from backend import database
    from backend.services import assistant_retention_service as retention
    from backend.workers import handlers  # noqa: F401 - register outbox handlers
    from backend.workers.event_processor import process_pending_events

    caplog.set_level(logging.INFO, logger="smart_clinic.events")
    env = clean_assistant
    test_now = _utcnow()
    created = test_now - timedelta(days=2)
    deleted = test_now - timedelta(hours=2)
    cids = [str(uuid.uuid4()) for _ in range(3)]
    for cid in cids:
        _seed_conversation(env, tid=1, uid=101, cid=cid, created=created,
                           last_message=created, expires=created + timedelta(days=30),
                           deleted=deleted)
        _seed_message(env, tid=1, cid=cid, content="synthetic private text")
        _add_tombstone_at(env, cid, deleted)

    monkeypatch.setenv("ASSISTANT_RETENTION_BATCH_SIZE", "1")
    monkeypatch.setenv("ASSISTANT_RETENTION_SCHEDULER_ENABLED", "true")
    monkeypatch.setattr(retention, "_utcnow", lambda: test_now)

    engine, factory = _sys_factory(env)

    @asynccontextmanager
    async def _scope():
        async with factory() as db:
            yield db

    monkeypatch.setattr(database, "system_session_scope", _scope)
    try:
        # Production scheduler: one content-free event, no content processing.
        async with factory() as db:
            scheduled = await schedule_due_assistant_retention(db, now=test_now)
        assert scheduled.status == "scheduled"

        # Production outbox: repeated real handler runs drain bounded continuations.
        for _ in range(4):
            async with factory() as db:
                await process_pending_events.fn(db)

        for cid in cids:
            assert _counts(env, cid=cid, tid=1)["messages"] == 0
            assert _counts(env, cid=cid, tid=1)["tombstones"] == 1
        async with factory() as db:
            assert await count_due_retention_backlog(db, now=test_now) == 0
        assert "assistant retention batch outcome" in caplog.text
        assert "backlog_remaining" in caplog.text
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_contended_head_does_not_take_only_batch_slot(clean_assistant):
    env = clean_assistant
    now = _utcnow()
    created = now - timedelta(days=3)
    stalled, ready = str(uuid.uuid4()), str(uuid.uuid4())
    for cid, age in [(stalled, 23), (ready, 22)]:
        deleted = now - timedelta(hours=age)
        _seed_conversation(env, tid=1, uid=101, cid=cid, created=created,
                           last_message=created, expires=created + timedelta(days=30),
                           deleted=deleted)
        _seed_message(env, tid=1, cid=cid, content="synthetic private message")
        _add_tombstone_at(env, cid, deleted)

    engine, factory = _sys_factory(env)
    try:
        async with factory() as lock:
            await lock.execute(text(
                "SELECT id FROM assistant_conversations WHERE id=:cid AND tenant_id=1 FOR UPDATE"
            ), {"cid": stalled})
            async with factory() as db:
                await asyncio.wait_for(
                    run_assistant_retention_batch(db, now=now, batch_size=1),
                    timeout=2,
                )
            assert _counts(env, cid=stalled, tid=1)["messages"] == 1
            assert _counts(env, cid=ready, tid=1)["messages"] == 0
        async with factory() as db:
            await run_assistant_retention_batch(db, now=now, batch_size=1)
        assert _counts(env, cid=stalled, tid=1)["messages"] == 0
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_expiry_tombstone_completes_in_same_transaction_without_autoflush(clean_assistant):
    env = clean_assistant
    now = _utcnow()
    cid = str(uuid.uuid4())
    created = now - timedelta(days=31)
    _seed_conversation(env, tid=1, uid=101, cid=cid, created=created,
                       last_message=created, expires=created + timedelta(days=30))
    _seed_message(env, tid=1, cid=cid, content="synthetic private message")
    engine, _ = _sys_factory(env)
    factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    try:
        async with factory() as db:
            first = await run_assistant_retention_batch(db, now=now, batch_size=1)
            assert first.tombstones_written == 1
        async with factory() as db:
            purged = (await db.execute(text(
                "SELECT purge_completed_at FROM assistant_deletion_records "
                "WHERE tenant_id=1 AND owner_user_id=101 AND conversation_id=:cid"
            ), {"cid": cid})).scalar_one()
        assert purged == now
        assert _counts(env, cid=cid, tid=1)["messages"] == 0
    finally:
        await engine.dispose()
