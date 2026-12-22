"""T012 / Slice A03: Action Drafts & Durable Execution Receipts PG Proof."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import uuid

from alembic import command
from alembic.config import Config
import psycopg2
import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError, InternalError, ProgrammingError
from sqlalchemy.orm import Session

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from backend import models  # noqa: E402
from backend.core import tenant_scope  # noqa: E402
from backend.main import app  # noqa: E402
from backend.models.assistant import (  # noqa: E402
    CONFIRMATION_TTL_MINUTES,
    DRAFT_STATES,
    EXECUTION_STATES,
    AssistantActionDraft,
    AssistantConversation,
    AssistantExecution,
    AssistantMessage,
    default_draft_expires_at,
)
from backend.scripts import preflight_migrations  # noqa: E402


def _assert_zero_migration_drift(db_url: str) -> None:
    env = os.environ.copy()
    env["DATABASE_URL"] = db_url
    env["PYTHONPATH"] = str(REPO_ROOT)
    result = subprocess.run(
        [sys.executable, str(BACKEND_DIR / "scripts" / "check_migration_drift.py")],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
    )
    assert (
        result.returncode == 0
    ), f"Drift check failed:\nSTDOUT:{result.stdout}\nSTDERR:{result.stderr}"


def _insert_patient(session: Session, **values) -> None:
    """Insert a patient without binding to model columns absent at the target revision."""
    session.execute(models.Patient.__table__.insert().values(**values))


def _alembic_cfg(db_url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    return cfg


def _find_pg_bin_dir() -> Path | None:
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        return None
    initdb = shutil.which("initdb")
    pg_ctl = shutil.which("pg_ctl")
    if initdb and pg_ctl:
        return Path(initdb).parent
    for version in ("17", "16", "15", "14"):
        candidate = Path(f"/usr/lib/postgresql/{version}/bin")
        if (candidate / "initdb").exists() and (candidate / "pg_ctl").exists():
            return candidate
    return None


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="module")
def pg_server():
    require_pg = os.getenv("DENTIX_REQUIRE_PG_TESTS") == "1"
    test_db_url = os.getenv("TEST_DATABASE_URL")
    if test_db_url:
        yield {"url": test_db_url, "managed": False}
        return

    pg_bin = _find_pg_bin_dir()
    if pg_bin is None:
        if require_pg:
            pytest.fail("PostgreSQL binaries unavailable while DENTIX_REQUIRE_PG_TESTS=1")
        pytest.skip("PostgreSQL binaries unavailable for T012 integration tests")

    data_dir = tempfile.mkdtemp(prefix="dentix_pg_t012_")
    port = _pick_free_port()
    subprocess.run(
        [
            str(pg_bin / "initdb"),
            "-D",
            data_dir,
            "-U",
            "postgres",
            "-A",
            "trust",
            "--encoding=UTF8",
            "--locale=C",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    subprocess.run(
        [
            str(pg_bin / "pg_ctl"),
            "-D",
            data_dir,
            "-o",
            f"-p {port} -k {data_dir} -h 127.0.0.1",
            "-l",
            os.path.join(data_dir, "postgres.log"),
            "-w",
            "start",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    base_url = f"postgresql://postgres@127.0.0.1:{port}/postgres"
    try:
        yield {"url": base_url, "managed": True}
    finally:
        subprocess.run(
            [str(pg_bin / "pg_ctl"), "-D", data_dir, "-m", "immediate", "-w", "stop"],
            check=False,
            capture_output=True,
            text=True,
        )
        shutil.rmtree(data_dir, ignore_errors=True)


def _create_temp_db(pg_server: dict, prefix: str) -> str:
    db_name = f"{prefix}_{uuid.uuid4().hex[:8]}"
    admin_url = pg_server["url"].replace("postgresql+psycopg2://", "postgresql://").replace(
        "postgresql+asyncpg://", "postgresql://"
    )
    conn = psycopg2.connect(admin_url)
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute(f'CREATE DATABASE "{db_name}"')
    finally:
        conn.close()
    base_part, _ = admin_url.rsplit("/", 1)
    return f"{base_part}/{db_name}"


def _seed_synthetic_data(conn, *, include_second_clinic: bool = True) -> None:
    session = Session(bind=conn)
    if session.get(models.SubscriptionPlan, 1) is None:
        session.add(
            models.SubscriptionPlan(
                id=1,
                name="Pro",
                display_name_ar="Pro",
                is_ai_enabled=True,
                ai_daily_limit=100,
            )
        )
        session.flush()

    session.add(models.Tenant(id=1, name="Synthetic Clinic One", plan_id=1))
    if include_second_clinic:
        session.add(models.Tenant(id=2, name="Synthetic Clinic Two", plan_id=1))
    session.flush()

    conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
    session.add_all(
        [
            models.User(
                id=101,
                tenant_id=1,
                username="c1_u1",
                email="c1u1@example.test",
                hashed_password="x",
                role="doctor",
                full_name="C1 U1",
            ),
            models.User(
                id=102,
                tenant_id=1,
                username="c1_u2",
                email="c1u2@example.test",
                hashed_password="x",
                role="doctor",
                full_name="C1 U2",
            ),
        ]
    )
    session.flush()
    _insert_patient(
        session,
        id=501,
        tenant_id=1,
        name="Synthetic Patient 1",
        phone="01011111111",
        assigned_doctor_id=101,
    )
    session.flush()
    session.add(
        models.CareSession(
            id=701,
            tenant_id=1,
            patient_id=501,
            provider_user_id=101,
            status="active",
        )
    )
    session.add(
        models.AILog(
            id=801,
            trace_id="trace-t012-801",
            tenant_id=1,
            user_id=101,
            input_text="synthetic input",
            output_text="synthetic output",
            status="SUCCESS",
        )
    )
    session.flush()

    if include_second_clinic:
        conn.execute(text("SET LOCAL rls.tenant_id = '2'"))
        session.add(
            models.User(
                id=201,
                tenant_id=2,
                username="c2_u1",
                email="c2u1@example.test",
                hashed_password="x",
                role="doctor",
                full_name="C2 U1",
            )
        )
        session.flush()
        _insert_patient(
            session,
            id=502,
            tenant_id=2,
            name="Synthetic Patient 2",
            phone="01022222222",
            assigned_doctor_id=201,
        )
        session.flush()
        session.add(
            models.CareSession(
                id=702,
                tenant_id=2,
                patient_id=502,
                provider_user_id=201,
                status="active",
            )
        )
        session.flush()


def _provision_restricted_pg_role(conn) -> None:
    conn.execute(
        text(
            "DO $$ BEGIN "
            "IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dentix_t012_restricted') THEN "
            "CREATE ROLE dentix_t012_restricted NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE; "
            "END IF; END $$;"
        )
    )
    conn.execute(text("GRANT USAGE ON SCHEMA public TO dentix_t012_restricted"))
    conn.execute(
        text(
            "GRANT SELECT, INSERT, UPDATE, DELETE ON "
            "assistant_conversations, assistant_messages, "
            "assistant_action_drafts, assistant_executions "
            "TO dentix_t012_restricted"
        )
    )
    conn.execute(
        text("GRANT SELECT ON tenants, users, patients, care_sessions TO dentix_t012_restricted")
    )


def _bind_restricted_context(conn_or_session, *, tenant_id: int, user_id: int) -> None:
    conn_or_session.execute(text("SET LOCAL ROLE dentix_t012_restricted"))
    conn_or_session.execute(
        text("SELECT set_config('rls.tenant_id', :t, true)"), {"t": str(tenant_id)}
    )
    conn_or_session.execute(
        text("SELECT set_config('rls.user_id', :u, true)"), {"u": str(user_id)}
    )


def test_models_metadata_receipt_separation_and_surface_scope() -> None:
    """Verify model registration, separation of receipt vs draft, and no new write APIs."""
    assert "assistant_action_drafts" in models.Base.metadata.tables
    assert "assistant_executions" in models.Base.metadata.tables
    assert "assistant_action_drafts" in preflight_migrations.RLS_TABLES
    assert "assistant_executions" in preflight_migrations.RLS_TABLES
    assert CONFIRMATION_TTL_MINUTES == 10
    assert DRAFT_STATES == (
        "collecting",
        "ready",
        "executing",
        "succeeded",
        "failed",
        "uncertain",
        "cancelled",
        "expired",
        "superseded",
    )
    assert EXECUTION_STATES == ("executing", "succeeded", "failed", "uncertain")

    now = datetime.now(timezone.utc)
    default_exp = default_draft_expires_at()
    assert timedelta(minutes=9) < (default_exp - now) < timedelta(minutes=11)

    # Receipt schema strictly forbids storing plaintext chat or erasable parameter blobs
    exec_cols = set(models.Base.metadata.tables["assistant_executions"].columns.keys())
    assert exec_cols.isdisjoint(
        {
            "encrypted_content",
            "encrypted_parameters",
            "encryption_key_id",
            "content",
            "message_text",
            "raw_prompt",
            "conversation_title",
            "parameters",
            "arguments",
            "source_refs",
        }
    )

    # Neither conversation nor draft may hold any ORM relationship targeting AssistantExecution
    conv_targets = {rel.mapper.class_ for rel in inspect(AssistantConversation).relationships}
    draft_targets = {rel.mapper.class_ for rel in inspect(AssistantActionDraft).relationships}
    assert AssistantExecution not in conv_targets
    assert AssistantExecution not in draft_targets

    # Legacy clinical/finance tables remain unchanged
    assert "assistant_draft_id" not in {
        c.name for c in models.Base.metadata.tables["treatments"].columns
    }
    assert "assistant_execution_id" not in {
        c.name for c in models.Base.metadata.tables["patients"].columns
    }

    # No new assistant draft/execution write endpoints exposed in A03 / T012
    assistant_routes = [r for r in app.routes if "/ai-assistant" in getattr(r, "path", "")]
    assert not any("draft" in r.path or "execution" in r.path for r in assistant_routes)
    assert "AssistantActionDraft" in tenant_scope.get_tenant_model_names() if hasattr(
        tenant_scope, "get_tenant_model_names"
    ) else True


def test_postgres_empty_and_existing_migration_and_drift_parity(
    pg_server: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Prove empty bootstrap, 4c5d6e7f8a9b <-> 5d6e7f8a9b0c upgrade/downgrade, and zero drift."""
    empty_db_url = _create_temp_db(pg_server, "dentix_t012_empty")
    monkeypatch.setenv("DATABASE_URL", empty_db_url)
    assert preflight_migrations.run_alembic_upgrade() is True
    assert preflight_migrations.run_migration_health_check() is True

    engine_empty = create_engine(empty_db_url)
    try:
        tables = set(inspect(engine_empty).get_table_names())
        assert {"assistant_action_drafts", "assistant_executions"}.issubset(tables)
        _assert_zero_migration_drift(empty_db_url)
        with engine_empty.connect() as conn:
            assert (
                conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
                == "20261222b002"
            )
    finally:
        engine_empty.dispose()

    # Seeded existing DB at 4c5d6e7f8a9b
    existing_db_url = _create_temp_db(pg_server, "dentix_t012_existing")
    monkeypatch.setenv("DATABASE_URL", existing_db_url)
    assert preflight_migrations.run_alembic_upgrade() is True
    cfg = _alembic_cfg(existing_db_url)
    command.downgrade(cfg, "4c5d6e7f8a9b")

    engine_existing = create_engine(existing_db_url)
    try:
        with engine_existing.begin() as conn:
            assert set(inspect(conn).get_table_names()).isdisjoint(
                {"assistant_action_drafts", "assistant_executions"}
            )
            _seed_synthetic_data(conn, include_second_clinic=False)
            conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
            conn.execute(text("SET LOCAL rls.user_id = '101'"))
            conn.execute(
                text(
                    "INSERT INTO assistant_conversations "
                    "(id, tenant_id, owner_user_id, kind, expires_at) "
                    "VALUES (:id, 1, 101, 'general', now() + interval '30 days')"
                ),
                {"id": "conv-existing-1"},
            )

        assert preflight_migrations.run_alembic_upgrade() is True
        assert preflight_migrations.run_migration_health_check() is True
        _assert_zero_migration_drift(existing_db_url)

        with engine_existing.connect() as conn:
            assert (
                conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
                == "20261222b002"
            )
            assert conn.execute(text("SELECT COUNT(*) FROM patients WHERE id = 501")).scalar_one() == 1
            assert conn.execute(text("SELECT COUNT(*) FROM ai_logs WHERE id = 801")).scalar_one() == 1
            assert (
                conn.execute(text("SELECT COUNT(*) FROM assistant_action_drafts")).scalar_one() == 0
            )
            assert (
                conn.execute(text("SELECT COUNT(*) FROM assistant_executions")).scalar_one() == 0
            )

        # Downgrade -> Upgrade symmetry
        command.downgrade(cfg, "4c5d6e7f8a9b")
        with engine_existing.connect() as conn:
            assert (
                conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
                == "4c5d6e7f8a9b"
            )
            tables_down = set(inspect(conn).get_table_names())
            assert "assistant_action_drafts" not in tables_down
            assert "assistant_executions" not in tables_down
            assert conn.execute(text("SELECT COUNT(*) FROM patients WHERE id = 501")).scalar_one() == 1

        command.upgrade(cfg, "20261222b002")
        assert preflight_migrations.run_migration_health_check() is True
        _assert_zero_migration_drift(existing_db_url)
    finally:
        engine_existing.dispose()


def test_postgres_rls_tenant_and_owner_isolation_each_table(
    pg_server: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Prove two-clinic AND same-clinic two-owner RLS isolation per table via NOBYPASSRLS role."""
    db_url = _create_temp_db(pg_server, "dentix_t012_rls")
    monkeypatch.setenv("DATABASE_URL", db_url)
    assert preflight_migrations.run_alembic_upgrade() is True

    engine = create_engine(db_url)
    draft_t1_u1 = str(uuid.uuid4())
    draft_t1_u2 = str(uuid.uuid4())
    draft_t2_u1 = str(uuid.uuid4())
    exec_t1_u1 = str(uuid.uuid4())
    exec_t1_u2 = str(uuid.uuid4())
    exec_t2_u1 = str(uuid.uuid4())
    conv_t1_u1 = str(uuid.uuid4())
    conv_t1_u2 = str(uuid.uuid4())
    conv_t2_u1 = str(uuid.uuid4())

    try:
        with engine.begin() as conn:
            _seed_synthetic_data(conn, include_second_clinic=True)
            _provision_restricted_pg_role(conn)

            for t_id, u_id, conv_id, draft_id, exec_id, action_id, idem in (
                (1, 101, conv_t1_u1, draft_t1_u1, exec_t1_u1, "act-t1-u1", "a" * 64),
                (1, 102, conv_t1_u2, draft_t1_u2, exec_t1_u2, "act-t1-u2", "b" * 64),
                (2, 201, conv_t2_u1, draft_t2_u1, exec_t2_u1, "act-t2-u1", "c" * 64),
            ):
                _bind_restricted_context(conn, tenant_id=t_id, user_id=u_id)
                session = Session(bind=conn)
                session.add(
                    AssistantConversation(
                        id=conv_id,
                        tenant_id=t_id,
                        owner_user_id=u_id,
                        kind="general",
                    )
                )
                session.flush()
                session.add(
                    AssistantActionDraft(
                        id=draft_id,
                        tenant_id=t_id,
                        owner_user_id=u_id,
                        conversation_id=conv_id,
                        action_id=action_id,
                        tool_name="create_appointment",
                        encrypted_parameters=f"enc:{action_id}",
                        payload_digest="d" * 64,
                        state="ready",
                        version=1,
                    )
                )
                session.flush()
                session.add(
                    AssistantExecution(
                        id=exec_id,
                        tenant_id=t_id,
                        owner_user_id=u_id,
                        conversation_id=conv_id,
                        draft_id=draft_id,
                        action_id=action_id,
                        draft_version=1,
                        tool_name="create_appointment",
                        idempotency_key_digest=idem,
                        payload_digest="d" * 64,
                        state="succeeded",
                        outcome_code="APPOINTMENT_CREATED",
                    )
                )
                session.flush()
                session.close()

        # Fail-closed checks: unset GUCs OR rls.bypass_rls='true' must yield 0 rows
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL ROLE dentix_t012_restricted"))
            conn.execute(text("SELECT set_config('rls.tenant_id', '', true)"))
            conn.execute(text("SELECT set_config('rls.user_id', '', true)"))
            conn.execute(text("SELECT set_config('rls.bypass_rls', 'true', true)"))
            assert conn.execute(text("SELECT COUNT(*) FROM assistant_action_drafts")).scalar_one() == 0
            assert conn.execute(text("SELECT COUNT(*) FROM assistant_executions")).scalar_one() == 0

            # Tenant GUC only without user GUC -> fail-closed via AS RESTRICTIVE owner policy
            conn.execute(text("SELECT set_config('rls.tenant_id', '1', true)"))
            assert conn.execute(text("SELECT COUNT(*) FROM assistant_action_drafts")).scalar_one() == 0
            assert conn.execute(text("SELECT COUNT(*) FROM assistant_executions")).scalar_one() == 0

        # Clinic 1 User 101 isolation on BOTH tables
        with engine.begin() as conn:
            _bind_restricted_context(conn, tenant_id=1, user_id=101)
            draft_ids = list(
                conn.execute(text("SELECT id FROM assistant_action_drafts")).scalars().all()
            )
            exec_ids = list(
                conn.execute(text("SELECT id FROM assistant_executions")).scalars().all()
            )
            assert draft_ids == [draft_t1_u1]
            assert exec_ids == [exec_t1_u1]

            # Cross-owner & cross-clinic mutations blocked by RLS (0 rows affected)
            assert (
                conn.execute(
                    text(
                        "UPDATE assistant_action_drafts SET state = 'cancelled' "
                        "WHERE id IN (:d2, :d3)"
                    ),
                    {"d2": draft_t1_u2, "d3": draft_t2_u1},
                ).rowcount
                == 0
            )
            assert (
                conn.execute(
                    text("DELETE FROM assistant_executions WHERE id IN (:e2, :e3)"),
                    {"e2": exec_t1_u2, "e3": exec_t2_u1},
                ).rowcount
                == 0
            )

        # Clinic 1 User 102 isolation on BOTH tables
        with engine.begin() as conn:
            _bind_restricted_context(conn, tenant_id=1, user_id=102)
            assert list(conn.execute(text("SELECT id FROM assistant_action_drafts")).scalars()) == [
                draft_t1_u2
            ]
            assert list(conn.execute(text("SELECT id FROM assistant_executions")).scalars()) == [
                exec_t1_u2
            ]

            # Forged INSERT pretending to be User 101 blocked by WITH CHECK policy
            with pytest.raises((ProgrammingError, InternalError, IntegrityError)):
                conn.execute(
                    text(
                        "INSERT INTO assistant_executions "
                        "(id, tenant_id, owner_user_id, action_id, draft_version, "
                        "tool_name, idempotency_key_digest, payload_digest, state) "
                        "VALUES (:id, 1, 101, 'forged', 1, 'book', :idem, :dig, 'executing')"
                    ),
                    {"id": str(uuid.uuid4()), "idem": "f" * 64, "dig": "e" * 64},
                )

        # Clinic 2 User 201 isolation on BOTH tables
        with engine.begin() as conn:
            _bind_restricted_context(conn, tenant_id=2, user_id=201)
            assert list(conn.execute(text("SELECT id FROM assistant_action_drafts")).scalars()) == [
                draft_t2_u1
            ]
            assert list(conn.execute(text("SELECT id FROM assistant_executions")).scalars()) == [
                exec_t2_u1
            ]
    finally:
        engine.dispose()


def test_postgres_db_constraints_version_expiry_digest_and_cross_owner_rejections(
    pg_server: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify tenant+owner trigger/FK coupling, dependency/version/expiry checks, and digest rules."""
    db_url = _create_temp_db(pg_server, "dentix_t012_constraints")
    monkeypatch.setenv("DATABASE_URL", db_url)
    assert preflight_migrations.run_alembic_upgrade() is True

    engine = create_engine(db_url)
    try:
        with engine.begin() as conn:
            _seed_synthetic_data(conn, include_second_clinic=True)
            conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
            conn.execute(text("SET LOCAL rls.user_id = '101'"))
            conn.execute(
                text(
                    "INSERT INTO assistant_conversations "
                    "(id, tenant_id, owner_user_id, kind, patient_id, expires_at) "
                    "VALUES ('conv-101', 1, 101, 'patient', 501, now() + interval '30 days')"
                )
            )
            conn.execute(text("SET LOCAL rls.user_id = '102'"))
            conn.execute(
                text(
                    "INSERT INTO assistant_conversations "
                    "(id, tenant_id, owner_user_id, kind, expires_at) "
                    "VALUES ('conv-102', 1, 102, 'general', now() + interval '30 days')"
                )
            )
            conn.execute(text("SET LOCAL rls.tenant_id = '2'"))
            conn.execute(text("SET LOCAL rls.user_id = '201'"))
            conn.execute(
                text(
                    "INSERT INTO assistant_conversations "
                    "(id, tenant_id, owner_user_id, kind, patient_id, expires_at) "
                    "VALUES ('conv-201', 2, 201, 'patient', 502, now() + interval '30 days')"
                )
            )

        # Valid multi-version and dependent step drafts for (1, 101)
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
            conn.execute(text("SET LOCAL rls.user_id = '101'"))
            conn.execute(
                text(
                    "INSERT INTO assistant_action_drafts "
                    "(id, tenant_id, owner_user_id, conversation_id, action_id, group_id, step_index, "
                    "tool_name, patient_id, care_session_id, state, version, encrypted_parameters, "
                    "payload_digest, expires_at) "
                    "VALUES ('d-step0-v1', 1, 101, 'conv-101', 'act-step0', 'grp-1', 0, "
                    "'record_medical_note', 501, 701, 'superseded', 1, 'enc-v1', :dig1, "
                    "now() + interval '10 minutes')"
                ),
                {"dig1": "1" * 64},
            )
            conn.execute(
                text(
                    "INSERT INTO assistant_action_drafts "
                    "(id, tenant_id, owner_user_id, conversation_id, action_id, group_id, step_index, "
                    "depends_on_draft_id, depends_on_action_id, tool_name, patient_id, care_session_id, "
                    "state, version, encrypted_parameters, payload_digest, expires_at) "
                    "VALUES ('d-step1-v1', 1, 101, 'conv-101', 'act-step1', 'grp-1', 1, "
                    "'d-step0-v1', 'act-step0', 'schedule_followup', 501, 701, 'ready', 1, 'enc-step1', "
                    ":dig2, now() + interval '10 minutes')"
                ),
                {"dig2": "2" * 64},
            )

        # Negative cases MUST fail at DB level
        bad_statements: list[tuple[str, dict, int, int]] = [
            # Same-tenant wrong-owner conversation_id for draft
            (
                "INSERT INTO assistant_action_drafts "
                "(id, tenant_id, owner_user_id, conversation_id, action_id, tool_name, "
                "encrypted_parameters, payload_digest, expires_at) "
                "VALUES ('bad-1', 1, 101, 'conv-102', 'a1', 't', 'enc', 'd', now() + interval '5 minutes')",
                {},
                1,
                101,
            ),
            # Cross-tenant conversation_id for draft
            (
                "INSERT INTO assistant_action_drafts "
                "(id, tenant_id, owner_user_id, conversation_id, action_id, tool_name, "
                "encrypted_parameters, payload_digest, expires_at) "
                "VALUES ('bad-2', 1, 101, 'conv-201', 'a2', 't', 'enc', 'd', now() + interval '5 minutes')",
                {},
                1,
                101,
            ),
            # Cross-tenant patient_id on draft
            (
                "INSERT INTO assistant_action_drafts "
                "(id, tenant_id, owner_user_id, conversation_id, action_id, tool_name, patient_id, "
                "encrypted_parameters, payload_digest, expires_at) "
                "VALUES ('bad-3', 1, 101, 'conv-101', 'a3', 't', 502, 'enc', 'd', now() + interval '5 minutes')",
                {},
                1,
                101,
            ),
            # Cross-tenant care_session_id on draft
            (
                "INSERT INTO assistant_action_drafts "
                "(id, tenant_id, owner_user_id, conversation_id, action_id, tool_name, care_session_id, "
                "encrypted_parameters, payload_digest, expires_at) "
                "VALUES ('bad-4', 1, 101, 'conv-101', 'a4', 't', 702, 'enc', 'd', now() + interval '5 minutes')",
                {},
                1,
                101,
            ),
            # Cross-owner depends_on_draft_id on draft
            (
                "INSERT INTO assistant_action_drafts "
                "(id, tenant_id, owner_user_id, conversation_id, action_id, depends_on_draft_id, "
                "tool_name, encrypted_parameters, payload_digest, expires_at) "
                "VALUES ('bad-5', 1, 102, 'conv-102', 'a5', 'd-step0-v1', 't', 'enc', 'd', now() + interval '5 minutes')",
                {},
                1,
                102,
            ),
            # Self-dependency
            (
                "INSERT INTO assistant_action_drafts "
                "(id, tenant_id, owner_user_id, conversation_id, action_id, depends_on_draft_id, "
                "tool_name, encrypted_parameters, payload_digest, expires_at) "
                "VALUES ('bad-self', 1, 101, 'conv-101', 'a6', 'bad-self', 't', 'enc', 'd', now() + interval '5 minutes')",
                {},
                1,
                101,
            ),
            # expires_at <= created_at
            (
                "INSERT INTO assistant_action_drafts "
                "(id, tenant_id, owner_user_id, conversation_id, action_id, tool_name, "
                "encrypted_parameters, payload_digest, created_at, expires_at) "
                "VALUES ('bad-exp', 1, 101, 'conv-101', 'a7', 't', 'enc', 'd', now(), now() - interval '1 second')",
                {},
                1,
                101,
            ),
            # Empty payload_digest
            (
                "INSERT INTO assistant_action_drafts "
                "(id, tenant_id, owner_user_id, conversation_id, action_id, tool_name, "
                "encrypted_parameters, payload_digest, expires_at) "
                "VALUES ('bad-dig', 1, 101, 'conv-101', 'a8', 't', 'enc', '', now() + interval '5 minutes')",
                {},
                1,
                101,
            ),
            # Same-tenant wrong-owner conversation_id on execution
            (
                "INSERT INTO assistant_executions "
                "(id, tenant_id, owner_user_id, conversation_id, action_id, draft_version, "
                "tool_name, idempotency_key_digest, payload_digest, state) "
                "VALUES ('bad-ex1', 1, 101, 'conv-102', 'ax1', 1, 't', 'i1', 'p1', 'executing')",
                {},
                1,
                101,
            ),
            # Execution pointing to draft of wrong action/version
            (
                "INSERT INTO assistant_executions "
                "(id, tenant_id, owner_user_id, conversation_id, draft_id, action_id, draft_version, "
                "tool_name, idempotency_key_digest, payload_digest, state) "
                "VALUES ('bad-ex2', 1, 101, 'conv-101', 'd-step0-v1', 'wrong-action', 1, 't', 'i2', 'p2', 'executing')",
                {},
                1,
                101,
            ),
            # Cross-tenant care_session_id on execution
            (
                "INSERT INTO assistant_executions "
                "(id, tenant_id, owner_user_id, action_id, draft_version, care_session_id, "
                "tool_name, idempotency_key_digest, payload_digest, state) "
                "VALUES ('bad-ex3', 1, 101, 'ax3', 1, 702, 't', 'i3', 'p3', 'executing')",
                {},
                1,
                101,
            ),
            # Invalid execution state
            (
                "INSERT INTO assistant_executions "
                "(id, tenant_id, owner_user_id, action_id, draft_version, "
                "tool_name, idempotency_key_digest, payload_digest, state) "
                "VALUES ('bad-ex4', 1, 101, 'ax4', 1, 't', 'i4', 'p4', 'ready')",
                {},
                1,
                101,
            ),
        ]

        for sql_stmt, params, tid, uid in bad_statements:
            with pytest.raises((IntegrityError, InternalError, psycopg2.Error)):
                with engine.begin() as conn:
                    conn.execute(text("SELECT set_config('rls.tenant_id', :t, true)"), {"t": str(tid)})
                    conn.execute(text("SELECT set_config('rls.user_id', :u, true)"), {"u": str(uid)})
                    conn.execute(text(sql_stmt), params)
    finally:
        engine.dispose()


def test_postgres_concurrent_duplicate_execution_blocked_at_db_level(
    pg_server: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Prove PostgreSQL rejects concurrent duplicate execution identity & idempotency at DB level."""
    db_url = _create_temp_db(pg_server, "dentix_t012_conc")
    monkeypatch.setenv("DATABASE_URL", db_url)
    assert preflight_migrations.run_alembic_upgrade() is True

    engine = create_engine(db_url, pool_size=4, max_overflow=2)
    try:
        with engine.begin() as conn:
            _seed_synthetic_data(conn, include_second_clinic=False)

        def _race_insert(rows: list[tuple[str, int, int, str, int, str]]) -> tuple[int, list[str]]:
            barrier = threading.Barrier(len(rows))
            results: list[str] = []
            lock = threading.Lock()

            def _worker(row_data: tuple[str, int, int, str, int, str]) -> None:
                eid, tid, uid, act_id, ver, idem = row_data
                barrier.wait(timeout=5)
                try:
                    with engine.begin() as conn:
                        conn.execute(text("SELECT set_config('rls.tenant_id', :t, true)"), {"t": str(tid)})
                        conn.execute(text("SELECT set_config('rls.user_id', :u, true)"), {"u": str(uid)})
                        conn.execute(
                            text(
                                "INSERT INTO assistant_executions "
                                "(id, tenant_id, owner_user_id, action_id, draft_version, "
                                "tool_name, idempotency_key_digest, payload_digest, state) "
                                "VALUES (:id, :tid, :uid, :act, :ver, 'book', :idem, :dig, 'executing')"
                            ),
                            {
                                "id": eid,
                                "tid": tid,
                                "uid": uid,
                                "act": act_id,
                                "ver": ver,
                                "idem": idem,
                                "dig": "p" * 64,
                            },
                        )
                    with lock:
                        results.append("ok")
                except IntegrityError:
                    with lock:
                        results.append("integrity_error")

            threads = [threading.Thread(target=_worker, args=(r,)) for r in rows]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10)
            return len(results), results

        # Race 1: Duplicate (tenant_id, owner_user_id, action_id, draft_version) even with different idempotency keys
        total_1, res_1 = _race_insert(
            [
                (str(uuid.uuid4()), 1, 101, "act-race-id", 1, "i1" * 32),
                (str(uuid.uuid4()), 1, 101, "act-race-id", 1, "i2" * 32),
            ]
        )
        assert total_1 == 2
        assert sorted(res_1) == ["integrity_error", "ok"]

        # Race 2: Duplicate (tenant_id, owner_user_id, idempotency_key_digest) even with different action_id
        total_2, res_2 = _race_insert(
            [
                (str(uuid.uuid4()), 1, 101, "act-race-idem-a", 1, "k" * 64),
                (str(uuid.uuid4()), 1, 101, "act-race-idem-b", 1, "k" * 64),
            ]
        )
        assert total_2 == 2
        assert sorted(res_2) == ["integrity_error", "ok"]

        # Verify distinct version or distinct owner succeeds cleanly without collision
        with engine.begin() as conn:
            conn.execute(text("SELECT set_config('rls.tenant_id', '1', true)"))
            conn.execute(text("SELECT set_config('rls.user_id', '101', true)"))
            conn.execute(
                text(
                    "INSERT INTO assistant_executions "
                    "(id, tenant_id, owner_user_id, action_id, draft_version, "
                    "tool_name, idempotency_key_digest, payload_digest, state) "
                    "VALUES (:id, 1, 101, 'act-race-id', 2, 'book', :idem, :dig, 'succeeded')"
                ),
                {"id": str(uuid.uuid4()), "idem": "v2" * 32, "dig": "p" * 64},
            )
            conn.execute(text("SELECT set_config('rls.user_id', '102', true)"))
            conn.execute(
                text(
                    "INSERT INTO assistant_executions "
                    "(id, tenant_id, owner_user_id, action_id, draft_version, "
                    "tool_name, idempotency_key_digest, payload_digest, state) "
                    "VALUES (:id, 1, 102, 'act-race-id', 1, 'book', :idem, :dig, 'succeeded')"
                ),
                {"id": str(uuid.uuid4()), "idem": "u2" * 32, "dig": "p" * 64},
            )

        with engine.connect() as conn:
            assert conn.execute(text("SELECT COUNT(*) FROM assistant_executions")).scalar_one() == 4
    finally:
        engine.dispose()


def test_postgres_conversation_and_draft_deletion_preserves_executions_and_clinic_data(
    pg_server: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Prove conversation/draft deletion (loaded & unloaded) preserves executions and clinic rows."""
    db_url = _create_temp_db(pg_server, "dentix_t012_delete_preserve")
    monkeypatch.setenv("DATABASE_URL", db_url)
    assert preflight_migrations.run_alembic_upgrade() is True

    engine = create_engine(db_url)
    conv_unloaded_id = str(uuid.uuid4())
    conv_loaded_id = str(uuid.uuid4())
    draft_unloaded_id = str(uuid.uuid4())
    draft_parent_id = str(uuid.uuid4())
    draft_child_id = str(uuid.uuid4())
    exec_unloaded_id = str(uuid.uuid4())
    exec_loaded_id = str(uuid.uuid4())

    try:
        with engine.begin() as conn:
            _seed_synthetic_data(conn, include_second_clinic=False)
            _provision_restricted_pg_role(conn)
            _bind_restricted_context(conn, tenant_id=1, user_id=101)

            session = Session(bind=conn)
            session.add_all(
                [
                    AssistantConversation(
                        id=conv_unloaded_id,
                        tenant_id=1,
                        owner_user_id=101,
                        kind="patient",
                        patient_id=501,
                    ),
                    AssistantConversation(
                        id=conv_loaded_id,
                        tenant_id=1,
                        owner_user_id=101,
                        kind="general",
                    ),
                ]
            )
            session.flush()
            session.add_all(
                [
                    AssistantMessage(
                        id=str(uuid.uuid4()),
                        conversation_id=conv_loaded_id,
                        tenant_id=1,
                        author="user",
                        encrypted_content="enc-msg-loaded",
                    ),
                    AssistantActionDraft(
                        id=draft_unloaded_id,
                        tenant_id=1,
                        owner_user_id=101,
                        conversation_id=conv_unloaded_id,
                        action_id="act-del-1",
                        tool_name="schedule_appointment",
                        patient_id=501,
                        care_session_id=701,
                        state="succeeded",
                        version=1,
                        encrypted_parameters="enc-del-1",
                        payload_digest="a" * 64,
                    ),
                    AssistantActionDraft(
                        id=draft_parent_id,
                        tenant_id=1,
                        owner_user_id=101,
                        conversation_id=conv_loaded_id,
                        action_id="act-del-2a",
                        group_id="grp-del",
                        step_index=0,
                        tool_name="create_followup",
                        state="succeeded",
                        version=1,
                        encrypted_parameters="enc-del-2a",
                        payload_digest="b" * 64,
                    ),
                ]
            )
            session.flush()
            session.add(
                AssistantActionDraft(
                    id=draft_child_id,
                    tenant_id=1,
                    owner_user_id=101,
                    conversation_id=conv_loaded_id,
                    action_id="act-del-2b",
                    group_id="grp-del",
                    step_index=1,
                    depends_on_draft_id=draft_parent_id,
                    depends_on_action_id="act-del-2a",
                    tool_name="send_reminder",
                    state="executing",
                    version=1,
                    encrypted_parameters="enc-del-2b",
                    payload_digest="c" * 64,
                )
            )
            session.flush()
            session.add_all(
                [
                    AssistantExecution(
                        id=exec_unloaded_id,
                        tenant_id=1,
                        owner_user_id=101,
                        conversation_id=conv_unloaded_id,
                        draft_id=draft_unloaded_id,
                        action_id="act-del-1",
                        draft_version=1,
                        tool_name="schedule_appointment",
                        idempotency_key_digest="1" * 64,
                        payload_digest="a" * 64,
                        state="succeeded",
                        patient_id=501,
                        care_session_id=701,
                        target_entity_type="appointment",
                        target_entity_id="9001",
                        outcome_code="BOOKED",
                    ),
                    AssistantExecution(
                        id=exec_loaded_id,
                        tenant_id=1,
                        owner_user_id=101,
                        conversation_id=conv_loaded_id,
                        draft_id=draft_parent_id,
                        action_id="act-del-2a",
                        draft_version=1,
                        group_id="grp-del",
                        tool_name="create_followup",
                        idempotency_key_digest="2" * 64,
                        payload_digest="b" * 64,
                        state="executing",
                        target_entity_type="next_visit_request",
                        target_entity_id="9002",
                    ),
                ]
            )
            session.flush()
            session.close()

        # Session 2: ORM deletion with unloaded children and with loaded messages & chained drafts
        with engine.begin() as conn:
            _bind_restricted_context(conn, tenant_id=1, user_id=101)
            del_session = Session(bind=conn)
            conv_unloaded = del_session.get(AssistantConversation, conv_unloaded_id)
            assert conv_unloaded is not None
            del_session.delete(conv_unloaded)

            conv_loaded = del_session.get(AssistantConversation, conv_loaded_id)
            assert conv_loaded is not None
            assert len(conv_loaded.messages) == 1
            assert len(conv_loaded.action_drafts) == 2
            del_session.delete(conv_loaded)
            del_session.commit()
            del_session.close()

        # Independent Session 3: Verify drafts/conversations gone, executions & clinic data intact
        with engine.begin() as conn:
            _bind_restricted_context(conn, tenant_id=1, user_id=101)
            verify_session = Session(bind=conn)

            assert verify_session.get(AssistantConversation, conv_unloaded_id) is None
            assert verify_session.get(AssistantConversation, conv_loaded_id) is None
            assert verify_session.get(AssistantActionDraft, draft_unloaded_id) is None
            assert verify_session.get(AssistantActionDraft, draft_parent_id) is None
            assert verify_session.get(AssistantActionDraft, draft_child_id) is None

            kept_1 = verify_session.get(AssistantExecution, exec_unloaded_id)
            kept_2 = verify_session.get(AssistantExecution, exec_loaded_id)
            assert kept_1 is not None
            assert kept_1.state == "succeeded"
            assert kept_1.target_entity_type == "appointment"
            assert kept_1.target_entity_id == "9001"
            assert kept_1.outcome_code == "BOOKED"
            assert kept_1.patient_id == 501

            assert kept_2 is not None
            assert kept_2.state == "executing"
            # Updating non-reference receipt state after conversation/draft deletion succeeds cleanly
            kept_2.state = "succeeded"
            kept_2.outcome_code = "COMPLETED_AFTER_ERASE"
            kept_2.completed_at = datetime.now(timezone.utc)
            verify_session.commit()
            verify_session.close()

        with engine.connect() as conn:
            assert conn.execute(text("SELECT COUNT(*) FROM patients WHERE id = 501")).scalar_one() == 1
            assert conn.execute(text("SELECT COUNT(*) FROM care_sessions WHERE id = 701")).scalar_one() == 1
            assert conn.execute(text("SELECT COUNT(*) FROM ai_logs WHERE id = 801")).scalar_one() == 1
    finally:
        engine.dispose()
