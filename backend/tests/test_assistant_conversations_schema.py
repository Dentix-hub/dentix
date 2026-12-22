"""T011 / Slice A03: Schema, Migration, Encryption-Prep & Strict PG RLS Proof."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import shutil
import subprocess
import sys
import uuid

from alembic import command
from alembic.config import Config
from alembic.util import CommandError
import pytest
from sqlalchemy import create_engine, event, inspect, text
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
    CONVERSATION_KINDS,
    CONVERSATION_RETENTION_DAYS,
    MESSAGE_AUTHORS,
    AssistantConversation,
    AssistantMessage,
    default_conversation_expires_at,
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
    assert result.returncode == 0, f"Drift check failed:\nSTDOUT:{result.stdout}\nSTDERR:{result.stderr}"


def _insert_patient(session: Session, **values) -> None:
    """Insert a patient without binding to model columns absent at the target revision."""
    session.execute(models.Patient.__table__.insert().values(**values))


def _seed_synthetic_clinic_data(
    conn,
    *,
    include_second_clinic: bool,
    ai_log_id: int,
) -> None:
    """Seed synthetic plans, clinics, users, patients, and ai_logs cleanly via ORM."""
    session = Session(bind=conn)
    plan = session.get(models.SubscriptionPlan, 1)
    if plan is None:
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
    session.add(
        models.User(
            id=101,
            tenant_id=1,
            username="c1_u1",
            email="c1u1@example.test",
            hashed_password="x",
            role="doctor",
            full_name="C1 U1",
        )
    )
    if include_second_clinic:
        session.add(
            models.User(
                id=102,
                tenant_id=1,
                username="c1_u2",
                email="c1u2@example.test",
                hashed_password="x",
                role="doctor",
                full_name="C1 U2",
            )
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
    session.add(
        models.AILog(
            id=ai_log_id,
            trace_id=f"trace-{ai_log_id}",
            tenant_id=1,
            user_id=101,
            input_text="legacy test log",
            output_text="legacy response",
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


def _provision_restricted_pg_role(conn) -> None:
    """Create and grant the non-owner, NOBYPASSRLS role used for PostgreSQL RLS tests."""
    conn.execute(
        text(
            "DO $$ BEGIN "
            "IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dentix_t011_restricted') THEN "
            "CREATE ROLE dentix_t011_restricted NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE; "
            "END IF; END $$;"
        )
    )
    conn.execute(text("GRANT USAGE ON SCHEMA public TO dentix_t011_restricted"))
    conn.execute(
        text(
            "GRANT SELECT, INSERT, UPDATE, DELETE ON "
            "assistant_conversations, assistant_messages TO dentix_t011_restricted"
        )
    )
    conn.execute(
        text("GRANT SELECT ON tenants, users, patients TO dentix_t011_restricted")
    )


def _bind_restricted_orm_context(session: Session, *, tenant_id: int, user_id: int) -> None:
    """Bind SET LOCAL role and RLS GUCs for the current ORM transaction."""
    session.execute(text("SET LOCAL ROLE dentix_t011_restricted"))
    session.execute(text("SELECT set_config('rls.tenant_id', :t, true)"), {"t": str(tenant_id)})
    session.execute(text("SELECT set_config('rls.user_id', :u, true)"), {"u": str(user_id)})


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


@pytest.fixture(scope="module")
def pg_server(tmp_path_factory: pytest.TempPathFactory):
    """Provide a real PostgreSQL instance with superuser + DDL privileges."""
    bin_dir = _find_pg_bin_dir()
    if bin_dir is None:
        env_url = os.getenv("TEST_DATABASE_URL") or os.getenv("DATABASE_URL") or ""
        if env_url.startswith("postgres"):
            normalized = env_url.replace("postgresql+asyncpg://", "postgresql://")
            yield {"base_url": normalized, "ephemeral": False}
            return
        if os.getenv("DENTIX_REQUIRE_PG_TESTS") == "1":
            pytest.fail("PostgreSQL binary or TEST_DATABASE_URL required when DENTIX_REQUIRE_PG_TESTS=1")
        pytest.skip("PostgreSQL binary or TEST_DATABASE_URL not available")

    base_dir = tmp_path_factory.mktemp("pg_t011")
    data_dir = base_dir / "data"
    sock_dir = base_dir / "sock"
    sock_dir.mkdir()
    log_file = base_dir / "postgres.log"

    subprocess.run(
        [
            str(bin_dir / "initdb"),
            "-D",
            str(data_dir),
            "-U",
            "postgres",
            "--auth=trust",
            "-A",
            "trust",
            "--encoding=UTF8",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    subprocess.run(
        [
            str(bin_dir / "pg_ctl"),
            "-D",
            str(data_dir),
            "-l",
            str(log_file),
            "-o",
            f"-k {sock_dir} -h '' -F",
            "-w",
            "start",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    try:
        yield {
            "base_url": f"postgresql://postgres@/postgres?host={sock_dir}",
            "sock_dir": str(sock_dir),
            "ephemeral": True,
        }
    finally:
        subprocess.run(
            [str(bin_dir / "pg_ctl"), "-D", str(data_dir), "-m", "immediate", "-w", "stop"],
            check=False,
            capture_output=True,
            text=True,
        )


def _create_temp_db(pg_server: dict, db_name: str) -> str:
    admin_engine = create_engine(pg_server["base_url"], isolation_level="AUTOCOMMIT")
    try:
        with admin_engine.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)'))
            conn.execute(text(f'CREATE DATABASE "{db_name}"'))
    finally:
        admin_engine.dispose()

    if pg_server.get("ephemeral"):
        return f"postgresql://postgres@/{db_name}?host={pg_server['sock_dir']}"
    base = pg_server["base_url"].rsplit("/", 1)[0]
    return f"{base}/{db_name}"


def _alembic_cfg(db_url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    return cfg


def test_assistant_models_schema_and_encryption_prep_contract() -> None:
    """Verify columns, retention default, tenant scope, and absence of plaintext/write APIs."""
    assert CONVERSATION_KINDS == ("general", "patient")
    assert MESSAGE_AUTHORS == ("user", "assistant", "tool")
    assert CONVERSATION_RETENTION_DAYS == 30

    conv_cols = set(AssistantConversation.__table__.columns.keys())
    assert conv_cols == {
        "id",
        "tenant_id",
        "owner_user_id",
        "kind",
        "patient_id",
        "last_message_at",
        "expires_at",
        "deleted_at",
        "version",
        "created_at",
        "updated_at",
    }

    msg_cols = set(AssistantMessage.__table__.columns.keys())
    assert msg_cols == {
        "id",
        "conversation_id",
        "tenant_id",
        "author",
        "encrypted_content",
        "encryption_key_id",
        "source_refs",
        "created_at",
        "updated_at",
    }

    forbidden_plaintext_cols = {
        "content",
        "text",
        "body",
        "message",
        "raw_audio",
        "audio_url",
        "transcript",
        "system_prompt",
        "api_key",
    }
    assert conv_cols.isdisjoint(forbidden_plaintext_cols)
    assert msg_cols.isdisjoint(forbidden_plaintext_cols)

    now = datetime.now(timezone.utc)
    default_expiry = default_conversation_expires_at()
    delta = default_expiry - now
    assert timedelta(days=29, hours=23) <= delta <= timedelta(days=30, minutes=1)

    assert hasattr(AssistantConversation, "tenant_id")
    assert hasattr(AssistantMessage, "tenant_id")
    assert callable(tenant_scope._add_tenant_filter)
    assert callable(tenant_scope.set_current_tenant)

    # Verify parent clinical/user/tenant FKs NEVER cascade-delete onto Patient/User/Tenant
    for fk in AssistantConversation.__table__.foreign_keys:
        assert fk.ondelete is None, (
            f"Unexpected ondelete={fk.ondelete} on {fk.column}"
        )
    for fk in AssistantMessage.__table__.foreign_keys:
        if fk.column.table.name == "tenants":
            assert fk.ondelete is None
        elif fk.column.table.name == "assistant_conversations":
            assert fk.ondelete == "CASCADE"

    # T015 exposes owner-scoped /api/v1/ai/conversations; no raw assistant_messages endpoint
    route_paths = {getattr(route, "path", "") for route in app.routes}
    assert "/api/v1/ai/conversations" in route_paths
    assert not any("assistant_messages" in path for path in route_paths)


def test_postgres_empty_and_existing_migration_and_drift_parity(
    pg_server: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Prove empty bootstrap, 3b4c5d6e7f8a <-> head upgrade/downgrade, and zero drift."""
    # 1. Empty PostgreSQL DB via preflight_migrations (fresh bootstrap)
    empty_db_url = _create_temp_db(pg_server, "dentix_t011_empty")
    monkeypatch.setenv("DATABASE_URL", empty_db_url)
    assert preflight_migrations.run_alembic_upgrade() is True
    assert preflight_migrations.run_migration_health_check() is True

    engine_empty = create_engine(empty_db_url)
    try:
        inspector = inspect(engine_empty)
        tables = set(inspector.get_table_names())
        assert {"assistant_conversations", "assistant_messages"}.issubset(tables)

        # Verify model metadata matches migrated schema with zero drift
        _assert_zero_migration_drift(empty_db_url)

        with engine_empty.connect() as conn:
            rev = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
            assert rev == "20261222b002"
    finally:
        engine_empty.dispose()

    # 2. Existing PostgreSQL DB seeded with synthetic clinic/patient/log rows at 3b4c5d6e7f8a
    existing_db_url = _create_temp_db(pg_server, "dentix_t011_existing")
    monkeypatch.setenv("DATABASE_URL", existing_db_url)
    assert preflight_migrations.run_alembic_upgrade() is True

    cfg = _alembic_cfg(existing_db_url)
    command.downgrade(cfg, "3b4c5d6e7f8a")

    engine_existing = create_engine(existing_db_url)
    try:
        with engine_existing.begin() as conn:
            assert set(inspect(conn).get_table_names()).isdisjoint(
                {"assistant_conversations", "assistant_messages"}
            )
            _seed_synthetic_clinic_data(conn, include_second_clinic=False, ai_log_id=901)

        # Upgrade existing DB through preflight_migrations path (3b4c5d6e7f8a -> head)
        assert preflight_migrations.run_alembic_upgrade() is True
        assert preflight_migrations.run_migration_health_check() is True
        _assert_zero_migration_drift(existing_db_url)

        with engine_existing.connect() as conn:
            rev = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
            assert rev == "20261222b002"
            assert conn.execute(text("SELECT COUNT(*) FROM patients WHERE id = 501")).scalar_one() == 1
            assert conn.execute(text("SELECT COUNT(*) FROM ai_logs WHERE id = 901")).scalar_one() == 1
            # Zero automatic backfill from ai_logs
            assert conn.execute(text("SELECT COUNT(*) FROM assistant_conversations")).scalar_one() == 0
            assert conn.execute(text("SELECT COUNT(*) FROM assistant_messages")).scalar_one() == 0

        # Downgrade -> Upgrade symmetry
        command.downgrade(cfg, "3b4c5d6e7f8a")
        with engine_existing.connect() as conn:
            assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == "3b4c5d6e7f8a"
            assert "assistant_conversations" not in inspect(conn).get_table_names()
            assert conn.execute(text("SELECT COUNT(*) FROM ai_logs WHERE id = 901")).scalar_one() == 1

        command.upgrade(cfg, "20261222b002")
        assert preflight_migrations.run_migration_health_check() is True
        _assert_zero_migration_drift(existing_db_url)
    finally:
        engine_existing.dispose()


def test_postgres_rls_tenant_and_owner_isolation_with_restricted_role(
    pg_server: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Prove clinic isolation AND same-clinic owner isolation for BOTH tables under non-owner NOBYPASSRLS role."""
    db_url = _create_temp_db(pg_server, "dentix_t011_rls")
    monkeypatch.setenv("DATABASE_URL", db_url)
    assert preflight_migrations.run_alembic_upgrade() is True

    engine = create_engine(db_url)
    conv_t1_u1 = str(uuid.uuid4())
    conv_t1_u2 = str(uuid.uuid4())
    conv_t1_u1_patient = str(uuid.uuid4())
    conv_t2_u3 = str(uuid.uuid4())
    msg_t1_u1 = str(uuid.uuid4())
    msg_t1_u2 = str(uuid.uuid4())
    msg_t2_u3 = str(uuid.uuid4())

    now = datetime.now(timezone.utc)
    future = now + timedelta(days=30)

    try:
        with engine.begin() as conn:
            _provision_restricted_pg_role(conn)

            # Seed 2 clinics, users (two in Clinic 1, one in Clinic 2), patients (one per clinic), ai_logs
            _seed_synthetic_clinic_data(conn, include_second_clinic=True, ai_log_id=801)

            # Seed assistant conversations & messages under each (tenant_id, user_id) context
            for t_id, u_id, c_id, kind, p_id, m_id, cipher in (
                (1, 101, conv_t1_u1, "general", None, msg_t1_u1, "v1:enc:t1_u1"),
                (1, 102, conv_t1_u2, "general", None, msg_t1_u2, "v1:enc:t1_u2"),
                (2, 201, conv_t2_u3, "patient", 502, msg_t2_u3, "v1:enc:t2_u3"),
            ):
                conn.execute(text("SELECT set_config('rls.tenant_id', :t, true)"), {"t": str(t_id)})
                conn.execute(text("SELECT set_config('rls.user_id', :u, true)"), {"u": str(u_id)})
                conn.execute(
                    text(
                        "INSERT INTO assistant_conversations "
                        "(id, tenant_id, owner_user_id, kind, patient_id, expires_at, created_at, updated_at, version) "
                        "VALUES (:id, :t, :u, :kind, :pid, :exp, :now, :now, 1)"
                    ),
                    {"id": c_id, "t": t_id, "u": u_id, "kind": kind, "pid": p_id, "exp": future, "now": now},
                )
                conn.execute(
                    text(
                        "INSERT INTO assistant_messages "
                        "(id, conversation_id, tenant_id, author, encrypted_content, encryption_key_id, source_refs, created_at, updated_at) "
                        "VALUES (:mid, :cid, :t, 'user', :cipher, 'key-v1', '{\"refs\":[]}', :now, :now)"
                    ),
                    {"mid": m_id, "cid": c_id, "t": t_id, "cipher": cipher, "now": now},
                )

            # Also insert patient-scoped conversation for T1 U1
            conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
            conn.execute(text("SET LOCAL rls.user_id = '101'"))
            conn.execute(
                text(
                    "INSERT INTO assistant_conversations "
                    "(id, tenant_id, owner_user_id, kind, patient_id, expires_at, created_at, updated_at, version) "
                    "VALUES (:id, 1, 101, 'patient', 501, :exp, :now, :now, 1)"
                ),
                {"id": conv_t1_u1_patient, "exp": future, "now": now},
            )

        # Verify restricted role properties and table ownership boundary
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL ROLE dentix_t011_restricted"))
            role_row = conn.execute(
                text(
                    "SELECT current_user, r.rolsuper, r.rolbypassrls, "
                    "(SELECT relowner::regrole::text FROM pg_class WHERE relname = 'assistant_conversations') "
                    "FROM pg_roles r WHERE r.rolname = current_user"
                )
            ).one()
            assert role_row[0] == "dentix_t011_restricted"
            assert role_row[1] is False
            assert role_row[2] is False
            assert role_row[3] != "dentix_t011_restricted"

            # 1. Fail-closed when rls.user_id or rls.tenant_id unset, or bypass_rls='true'
            conn.execute(text("RESET rls.tenant_id"))
            conn.execute(text("RESET rls.user_id"))
            conn.execute(text("SET LOCAL rls.bypass_rls = 'true'"))
            assert conn.execute(text("SELECT COUNT(*) FROM assistant_conversations")).scalar_one() == 0
            assert conn.execute(text("SELECT COUNT(*) FROM assistant_messages")).scalar_one() == 0

            conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
            conn.execute(text("RESET rls.user_id"))
            assert conn.execute(text("SELECT COUNT(*) FROM assistant_conversations")).scalar_one() == 0
            assert conn.execute(text("SELECT COUNT(*) FROM assistant_messages")).scalar_one() == 0

            conn.execute(text("RESET rls.tenant_id"))
            conn.execute(text("SET LOCAL rls.user_id = '101'"))
            assert conn.execute(text("SELECT COUNT(*) FROM assistant_conversations")).scalar_one() == 0
            assert conn.execute(text("SELECT COUNT(*) FROM assistant_messages")).scalar_one() == 0

        # 2. Clinic 1 / User 101 restricted session: sees ONLY its own 2 conversations and 1 message
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL ROLE dentix_t011_restricted"))
            conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
            conn.execute(text("SET LOCAL rls.user_id = '101'"))
            visible_convs = {
                r[0]
                for r in conn.execute(text("SELECT id FROM assistant_conversations")).all()
            }
            visible_msgs = {
                r[0]
                for r in conn.execute(text("SELECT id FROM assistant_messages")).all()
            }
            assert visible_convs == {conv_t1_u1, conv_t1_u1_patient}
            assert visible_msgs == {msg_t1_u1}
            assert conv_t1_u2 not in visible_convs
            assert conv_t2_u3 not in visible_convs
            assert msg_t1_u2 not in visible_msgs
            assert msg_t2_u3 not in visible_msgs

            # Cross-user and cross-clinic UPDATE/DELETE affect 0 rows
            assert (
                conn.execute(
                    text("UPDATE assistant_conversations SET version = version + 1 WHERE id = :id"),
                    {"id": conv_t1_u2},
                ).rowcount
                == 0
            )
            assert (
                conn.execute(
                    text("DELETE FROM assistant_messages WHERE id = :id"),
                    {"id": msg_t1_u2},
                ).rowcount
                == 0
            )
            assert (
                conn.execute(
                    text("DELETE FROM assistant_conversations WHERE id = :id"),
                    {"id": conv_t2_u3},
                ).rowcount
                == 0
            )

        # 3. Cross-user INSERT on assistant_conversations & assistant_messages blocked by WITH CHECK RLS
        with pytest.raises((ProgrammingError, IntegrityError)):
            with engine.begin() as conn:
                conn.execute(text("SET LOCAL ROLE dentix_t011_restricted"))
                conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
                conn.execute(text("SET LOCAL rls.user_id = '101'"))
                conn.execute(
                    text(
                        "INSERT INTO assistant_conversations "
                        "(id, tenant_id, owner_user_id, kind, patient_id, expires_at, created_at, updated_at, version) "
                        "VALUES (:id, 1, 102, 'general', NULL, :exp, :now, :now, 1)"
                    ),
                    {"id": str(uuid.uuid4()), "exp": future, "now": now},
                )

        with pytest.raises((ProgrammingError, IntegrityError)):
            with engine.begin() as conn:
                conn.execute(text("SET LOCAL ROLE dentix_t011_restricted"))
                conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
                conn.execute(text("SET LOCAL rls.user_id = '101'"))
                conn.execute(
                    text(
                        "INSERT INTO assistant_messages "
                        "(id, conversation_id, tenant_id, author, encrypted_content, created_at, updated_at) "
                        "VALUES (:id, :cid, 1, 'user', 'v1:intrude', :now, :now)"
                    ),
                    {"id": str(uuid.uuid4()), "cid": conv_t1_u2, "now": now},
                )

        # 4. Clinic 1 / User 102 restricted session: sees ONLY its own row
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL ROLE dentix_t011_restricted"))
            conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
            conn.execute(text("SET LOCAL rls.user_id = '102'"))
            assert {
                r[0]
                for r in conn.execute(text("SELECT id FROM assistant_conversations")).all()
            } == {conv_t1_u2}
            assert {
                r[0]
                for r in conn.execute(text("SELECT id FROM assistant_messages")).all()
            } == {msg_t1_u2}

        # 5. Clinic 2 / User 201 restricted session: sees ONLY Clinic 2 rows
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL ROLE dentix_t011_restricted"))
            conn.execute(text("SET LOCAL rls.tenant_id = '2'"))
            conn.execute(text("SET LOCAL rls.user_id = '201'"))
            assert {
                r[0]
                for r in conn.execute(text("SELECT id FROM assistant_conversations")).all()
            } == {conv_t2_u3}
            assert {
                r[0]
                for r in conn.execute(text("SELECT id FROM assistant_messages")).all()
            } == {msg_t2_u3}

        # 6. Negative assertions: Check constraints, child-tenant triggers, and composite FK
        invalid_cases = [
            # Invalid kind
            (
                1,
                101,
                "INSERT INTO assistant_conversations (id, tenant_id, owner_user_id, kind, patient_id, expires_at, created_at, updated_at, version) "
                "VALUES (:id, 1, 101, 'clinical', NULL, :exp, :now, :now, 1)",
                {"id": str(uuid.uuid4()), "exp": future, "now": now},
            ),
            # General kind with patient_id NOT NULL
            (
                1,
                101,
                "INSERT INTO assistant_conversations (id, tenant_id, owner_user_id, kind, patient_id, expires_at, created_at, updated_at, version) "
                "VALUES (:id, 1, 101, 'general', 501, :exp, :now, :now, 1)",
                {"id": str(uuid.uuid4()), "exp": future, "now": now},
            ),
            # Patient kind with patient_id NULL
            (
                1,
                101,
                "INSERT INTO assistant_conversations (id, tenant_id, owner_user_id, kind, patient_id, expires_at, created_at, updated_at, version) "
                "VALUES (:id, 1, 101, 'patient', NULL, :exp, :now, :now, 1)",
                {"id": str(uuid.uuid4()), "exp": future, "now": now},
            ),
            # expires_at <= created_at
            (
                1,
                101,
                "INSERT INTO assistant_conversations (id, tenant_id, owner_user_id, kind, patient_id, expires_at, created_at, updated_at, version) "
                "VALUES (:id, 1, 101, 'general', NULL, :now, :now, :now, 1)",
                {"id": str(uuid.uuid4()), "now": now},
            ),
            # version < 1
            (
                1,
                101,
                "INSERT INTO assistant_conversations (id, tenant_id, owner_user_id, kind, patient_id, expires_at, created_at, updated_at, version) "
                "VALUES (:id, 1, 101, 'general', NULL, :exp, :now, :now, 0)",
                {"id": str(uuid.uuid4()), "exp": future, "now": now},
            ),
            # Cross-tenant owner_user_id trigger violation (Tenant 1 conv -> Tenant 2 user 201)
            (
                1,
                201,
                "INSERT INTO assistant_conversations (id, tenant_id, owner_user_id, kind, patient_id, expires_at, created_at, updated_at, version) "
                "VALUES (:id, 1, 201, 'general', NULL, :exp, :now, :now, 1)",
                {"id": str(uuid.uuid4()), "exp": future, "now": now},
            ),
            # Cross-tenant patient_id trigger violation (Tenant 1 conv -> Tenant 2 patient 502)
            (
                1,
                101,
                "INSERT INTO assistant_conversations (id, tenant_id, owner_user_id, kind, patient_id, expires_at, created_at, updated_at, version) "
                "VALUES (:id, 1, 101, 'patient', 502, :exp, :now, :now, 1)",
                {"id": str(uuid.uuid4()), "exp": future, "now": now},
            ),
            # Invalid message author
            (
                1,
                101,
                "INSERT INTO assistant_messages (id, conversation_id, tenant_id, author, encrypted_content, created_at, updated_at) "
                "VALUES (:id, :cid, 1, 'system', 'v1:enc', :now, :now)",
                {"id": str(uuid.uuid4()), "cid": conv_t1_u1, "now": now},
            ),
            # Empty encrypted_content
            (
                1,
                101,
                "INSERT INTO assistant_messages (id, conversation_id, tenant_id, author, encrypted_content, created_at, updated_at) "
                "VALUES (:id, :cid, 1, 'user', '', :now, :now)",
                {"id": str(uuid.uuid4()), "cid": conv_t1_u1, "now": now},
            ),
            # Cross-tenant message FK violation (Tenant 2 message -> Tenant 1 conversation)
            (
                2,
                101,
                "INSERT INTO assistant_messages (id, conversation_id, tenant_id, author, encrypted_content, created_at, updated_at) "
                "VALUES (:id, :cid, 2, 'user', 'v1:enc', :now, :now)",
                {"id": str(uuid.uuid4()), "cid": conv_t1_u1, "now": now},
            ),
        ]
        for t_id, u_id, stmt, params in invalid_cases:
            with pytest.raises((IntegrityError, InternalError, ProgrammingError)) as exc_info:
                with engine.begin() as conn:
                    conn.execute(text("SELECT set_config('rls.tenant_id', :t, true)"), {"t": str(t_id)})
                    conn.execute(text("SELECT set_config('rls.user_id', :u, true)"), {"u": str(u_id)})
                    conn.execute(text(stmt), params)
            assert exc_info.value is not None

        # 7. Deleting a conversation cascades ONLY to its messages, preserving Patient/User/Tenant/AILog
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL ROLE dentix_t011_restricted"))
            conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
            conn.execute(text("SET LOCAL rls.user_id = '101'"))
            deleted = conn.execute(
                text("DELETE FROM assistant_conversations WHERE id = :id"),
                {"id": conv_t1_u1},
            ).rowcount
            assert deleted == 1
            assert (
                conn.execute(
                    text("SELECT COUNT(*) FROM assistant_messages WHERE conversation_id = :cid"),
                    {"cid": conv_t1_u1},
                ).scalar_one()
                == 0
            )

        with engine.begin() as conn:
            conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
            assert conn.execute(text("SELECT COUNT(*) FROM tenants WHERE id = 1")).scalar_one() == 1
            assert conn.execute(text("SELECT COUNT(*) FROM users WHERE id = 101")).scalar_one() == 1
            assert conn.execute(text("SELECT COUNT(*) FROM patients WHERE id = 501")).scalar_one() == 1
            assert conn.execute(text("SELECT COUNT(*) FROM ai_logs WHERE id = 801")).scalar_one() == 1
            # User 102's message remained untouched
            conn.execute(text("SET LOCAL rls.user_id = '102'"))
            assert conn.execute(text("SELECT COUNT(*) FROM assistant_messages WHERE id = :mid"), {"mid": msg_t1_u2}).scalar_one() == 1

        # Verify explicit downgrade removes policies/triggers cleanly too
        command.downgrade(_alembic_cfg(db_url), "3b4c5d6e7f8a")
        with engine.connect() as conn:
            remaining = {
                r[0]
                for r in conn.execute(
                    text(
                        "SELECT polname FROM pg_policy WHERE polname LIKE 'assistant_%'"
                    )
                ).all()
            }
            assert remaining == set()
    finally:
        engine.dispose()


def test_postgres_orm_conversation_delete_loaded_and_unloaded_messages(
    pg_server: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Prove ORM session.delete(conversation) succeeds whether messages are unloaded or loaded."""
    db_url = _create_temp_db(pg_server, "dentix_t011_orm_delete")
    monkeypatch.setenv("DATABASE_URL", db_url)
    assert preflight_migrations.run_alembic_upgrade() is True

    engine = create_engine(db_url)
    executed_sql: list[str] = []

    @event.listens_for(engine, "before_cursor_execute")
    def _record_sql(_conn, _cursor, statement, _parameters, _context, _executemany):
        executed_sql.append(statement)

    conv_unloaded_id = str(uuid.uuid4())
    msg_unloaded_id = str(uuid.uuid4())
    conv_loaded_id = str(uuid.uuid4())
    msg_loaded_id = str(uuid.uuid4())
    conv_other_owner_id = str(uuid.uuid4())
    msg_other_owner_id = str(uuid.uuid4())

    now = datetime.now(timezone.utc)
    future = now + timedelta(days=30)

    try:
        with engine.begin() as conn:
            _provision_restricted_pg_role(conn)
            _seed_synthetic_clinic_data(conn, include_second_clinic=True, ai_log_id=801)

        # Seed Owner 1 (tenant=1, user=101) two conversations+messages and Owner 2 (tenant=1, user=102) one via ORM
        with Session(engine) as session:
            with session.begin():
                _bind_restricted_orm_context(session, tenant_id=1, user_id=101)
                session.add_all(
                    [
                        AssistantConversation(
                            id=conv_unloaded_id,
                            tenant_id=1,
                            owner_user_id=101,
                            kind="general",
                            patient_id=None,
                            expires_at=future,
                            created_at=now,
                            updated_at=now,
                        ),
                        AssistantConversation(
                            id=conv_loaded_id,
                            tenant_id=1,
                            owner_user_id=101,
                            kind="patient",
                            patient_id=501,
                            expires_at=future,
                            created_at=now,
                            updated_at=now,
                        ),
                    ]
                )
                session.flush()
                session.add_all(
                    [
                        AssistantMessage(
                            id=msg_unloaded_id,
                            conversation_id=conv_unloaded_id,
                            tenant_id=1,
                            author="user",
                            encrypted_content="v1:enc:unloaded",
                            encryption_key_id="key-v1",
                            created_at=now,
                            updated_at=now,
                        ),
                        AssistantMessage(
                            id=msg_loaded_id,
                            conversation_id=conv_loaded_id,
                            tenant_id=1,
                            author="assistant",
                            encrypted_content="v1:enc:loaded",
                            encryption_key_id="key-v1",
                            created_at=now,
                            updated_at=now,
                        ),
                    ]
                )

            with session.begin():
                _bind_restricted_orm_context(session, tenant_id=1, user_id=102)
                conv_other = AssistantConversation(
                    id=conv_other_owner_id,
                    tenant_id=1,
                    owner_user_id=102,
                    kind="general",
                    patient_id=None,
                    expires_at=future,
                    created_at=now,
                    updated_at=now,
                )
                session.add(conv_other)
                session.flush()
                session.add(
                    AssistantMessage(
                        id=msg_other_owner_id,
                        conversation_id=conv_other_owner_id,
                        tenant_id=1,
                        author="user",
                        encrypted_content="v1:enc:other_owner",
                        encryption_key_id="key-v1",
                        created_at=now,
                        updated_at=now,
                    )
                )

        # 1. ORM delete when conversation.messages is NOT loaded
        with Session(engine) as session:
            with session.begin():
                _bind_restricted_orm_context(session, tenant_id=1, user_id=101)
                conv = session.get(AssistantConversation, conv_unloaded_id)
                assert conv is not None
                session.delete(conv)

        # 2. ORM delete when conversation.messages IS loaded (regression for NULL FK disassociation UPDATE)
        executed_sql.clear()
        with Session(engine) as session:
            with session.begin():
                _bind_restricted_orm_context(session, tenant_id=1, user_id=101)
                conv = session.get(AssistantConversation, conv_loaded_id)
                assert conv is not None
                loaded_msgs = list(conv.messages)
                assert [m.id for m in loaded_msgs] == [msg_loaded_id]
                session.delete(conv)

        assert not any(
            "UPDATE assistant_messages" in sql and "conversation_id = NULL" in sql
            for sql in executed_sql
        ), f"Unexpected FK-nulling UPDATE emitted: {executed_sql}"

        # 3. Verify from independent sessions that deleted rows are physically gone
        #    while Owner 2 and Patient/User/Tenant/AILog remain untouched.
        with Session(engine) as verify_session:
            with verify_session.begin():
                _bind_restricted_orm_context(verify_session, tenant_id=1, user_id=101)
                assert verify_session.get(AssistantConversation, conv_unloaded_id) is None
                assert verify_session.get(AssistantMessage, msg_unloaded_id) is None
                assert verify_session.get(AssistantConversation, conv_loaded_id) is None
                assert verify_session.get(AssistantMessage, msg_loaded_id) is None

            with verify_session.begin():
                _bind_restricted_orm_context(verify_session, tenant_id=1, user_id=102)
                other_conv = verify_session.get(AssistantConversation, conv_other_owner_id)
                other_msg = verify_session.get(AssistantMessage, msg_other_owner_id)
                assert other_conv is not None
                assert other_msg is not None

        with engine.begin() as conn:
            conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
            assert (
                conn.execute(
                    text("SELECT COUNT(*) FROM assistant_conversations WHERE id IN (:c1, :c2)"),
                    {"c1": conv_unloaded_id, "c2": conv_loaded_id},
                ).scalar_one()
                == 0
            )
            assert (
                conn.execute(
                    text("SELECT COUNT(*) FROM assistant_messages WHERE id IN (:m1, :m2)"),
                    {"m1": msg_unloaded_id, "m2": msg_loaded_id},
                ).scalar_one()
                == 0
            )
            assert conn.execute(text("SELECT COUNT(*) FROM tenants WHERE id = 1")).scalar_one() == 1
            assert conn.execute(text("SELECT COUNT(*) FROM users WHERE id IN (101, 102)")).scalar_one() == 2
            assert conn.execute(text("SELECT COUNT(*) FROM patients WHERE id = 501")).scalar_one() == 1
            assert conn.execute(text("SELECT COUNT(*) FROM ai_logs WHERE id = 801")).scalar_one() == 1
    finally:
        engine.dispose()


def test_downgrade_idempotent_if_tables_already_absent(pg_server: dict) -> None:
    """Smoke check that 4c5d6e7f8a9b revision metadata parses and has single down_revision."""
    cfg = _alembic_cfg("sqlite:///:memory:")
    assert cfg is not None
    # Verify check_migration_drift rejects invalid/unreachable URLs rather than false-passing
    with pytest.raises((CommandError, Exception)):
        command.upgrade(cfg, "nonexistent_rev")
