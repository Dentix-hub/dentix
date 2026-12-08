"""T013 / Slice A03: Request Runs & System Provider Capacity Windows PG Proof."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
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
from backend.main import app  # noqa: E402
from backend.models.assistant import (  # noqa: E402
    DIAGNOSTIC_RETENTION_DAYS,
    PROVIDER_WINDOW_KINDS,
    REQUEST_RUN_DISPATCH_STATES,
    AssistantProviderWindow,
    AssistantRequestRun,
    default_diagnostic_expires_at,
)
from backend.scripts import preflight_migrations  # noqa: E402
from backend.services.ai_quota_service import AIQuotaService  # noqa: E402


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
        normalized = test_db_url.replace("postgresql+psycopg2://", "postgresql://").replace(
            "postgresql+asyncpg://", "postgresql://"
        )
        yield {"url": normalized, "managed": False}
        return

    pg_bin = _find_pg_bin_dir()
    if pg_bin is None:
        if require_pg:
            pytest.fail("PostgreSQL binaries unavailable while DENTIX_REQUIRE_PG_TESTS=1")
        pytest.skip("PostgreSQL binaries unavailable for T013 integration tests")

    data_dir = tempfile.mkdtemp(prefix="dentix_pg_t013_")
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
    admin_url = pg_server["url"]
    conn = psycopg2.connect(admin_url)
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute(f'CREATE DATABASE "{db_name}"')
    finally:
        conn.close()
    base_part, _ = admin_url.rsplit("/", 1)
    return f"{base_part}/{db_name}"


def _seed_clinics_and_quota(conn, *, include_second_clinic: bool = True) -> None:
    session = Session(bind=conn)
    if session.get(models.SubscriptionPlan, 1) is None:
        session.add(
            models.SubscriptionPlan(
                id=1,
                name="professional",
                display_name_ar="Professional",
                is_ai_enabled=True,
                ai_daily_limit=10,
            )
        )
        session.flush()

    session.add(models.Tenant(id=1, name="Clinic One", plan_id=1))
    if include_second_clinic:
        session.add(models.Tenant(id=2, name="Clinic Two", plan_id=1))
    session.flush()

    now = datetime.now(timezone.utc).replace(tzinfo=None)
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
    session.add(
        models.AIQuotaWindow(
            id=301,
            tenant_id=1,
            local_date=date(2026, 11, 13),
            start_utc=now - timedelta(hours=1),
            end_utc=now + timedelta(hours=23),
            timezone="UTC",
            reserved_count=1,
            consumed_count=2,
            uncertain_count=0,
        )
    )
    session.flush()
    session.add(
        models.AIReservation(
            id=401,
            reservation_id="res-c1-u1",
            tenant_id=1,
            window_id=301,
            user_id=101,
            operation="assistant_chat",
            request_fingerprint="f" * 64,
            idempotency_key="idem-c1-u1",
            status="RESERVED",
            units=1,
        )
    )
    session.add(
        models.AIReservation(
            id=402,
            reservation_id="res-c1-u2",
            tenant_id=1,
            window_id=301,
            user_id=102,
            operation="assistant_chat",
            request_fingerprint="e" * 64,
            idempotency_key="idem-c1-u2",
            status="RESERVED",
            units=1,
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
        session.add(
            models.AIQuotaWindow(
                id=302,
                tenant_id=2,
                local_date=date(2026, 11, 13),
                start_utc=now - timedelta(hours=1),
                end_utc=now + timedelta(hours=23),
                timezone="UTC",
                reserved_count=0,
                consumed_count=5,
                uncertain_count=0,
            )
        )
        session.flush()
        session.add(
            models.AIReservation(
                id=403,
                reservation_id="res-c2-u1",
                tenant_id=2,
                window_id=302,
                user_id=201,
                operation="assistant_chat",
                request_fingerprint="c" * 64,
                idempotency_key="idem-c2-u1",
                status="CONSUMED",
                units=1,
            )
        )
        session.flush()


def _provision_restricted_role(conn) -> None:
    conn.execute(
        text(
            "DO $$ BEGIN "
            "IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dentix_t013_restricted') THEN "
            "CREATE ROLE dentix_t013_restricted NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE; "
            "END IF; END $$;"
        )
    )
    conn.execute(text("GRANT USAGE ON SCHEMA public TO dentix_t013_restricted"))
    conn.execute(
        text(
            "GRANT SELECT, INSERT, UPDATE, DELETE ON "
            "assistant_request_runs, assistant_conversations TO dentix_t013_restricted"
        )
    )
    conn.execute(
        text("GRANT SELECT ON tenants, users, ai_reservations TO dentix_t013_restricted")
    )
    # Intentionally DO NOT grant assistant_provider_windows to dentix_t013_restricted


def _bind_restricted_context(conn, *, tenant_id: int, user_id: int) -> None:
    conn.execute(text("SET LOCAL ROLE dentix_t013_restricted"))
    conn.execute(text("SELECT set_config('rls.tenant_id', :t, true)"), {"t": str(tenant_id)})
    conn.execute(text("SELECT set_config('rls.user_id', :u, true)"), {"u": str(user_id)})


def test_schema_separation_system_table_and_no_quota_authority_replacement() -> None:
    """Verify request_runs vs system provider_windows separation and AIQuotaService preservation."""
    assert "assistant_request_runs" in models.Base.metadata.tables
    assert "assistant_provider_windows" in models.Base.metadata.tables
    assert "assistant_request_runs" in preflight_migrations.RLS_TABLES
    assert "assistant_provider_windows" not in preflight_migrations.RLS_TABLES

    assert DIAGNOSTIC_RETENTION_DAYS == 90
    assert PROVIDER_WINDOW_KINDS == ("minute", "day")
    assert REQUEST_RUN_DISPATCH_STATES == (
        "pending",
        "capacity_blocked",
        "dispatched",
        "succeeded",
        "failed",
        "uncertain",
        "cancelled",
    )

    now = datetime.now(timezone.utc)
    diag_exp = default_diagnostic_expires_at()
    assert timedelta(days=89) < (diag_exp - now) < timedelta(days=91)

    # assistant_provider_windows must contain ZERO tenant/user/PII/text columns
    pw_cols = set(models.Base.metadata.tables["assistant_provider_windows"].columns.keys())
    assert pw_cols.isdisjoint(
        {
            "tenant_id",
            "owner_user_id",
            "user_id",
            "patient_id",
            "conversation_id",
            "client_request_id",
            "clinic_name",
            "raw_prompt",
            "prompt",
            "message",
            "api_key",
            "encrypted_content",
            "encrypted_parameters",
        }
    )

    # assistant_request_runs must never hold raw chat/prompts/secrets
    rr_cols = set(models.Base.metadata.tables["assistant_request_runs"].columns.keys())
    assert rr_cols.isdisjoint(
        {
            "raw_prompt",
            "prompt",
            "encrypted_content",
            "encrypted_parameters",
            "api_key",
            "patient_name",
            "messages",
        }
    )

    # AIQuotaWindow & AIReservation remain unchanged
    assert {"reserved_count", "consumed_count", "uncertain_count"}.issubset(
        set(models.Base.metadata.tables["ai_quota_windows"].columns.keys())
    )
    assert not any(
        "/ai-assistant" in getattr(r, "path", "") and "provider-window" in getattr(r, "path", "")
        for r in app.routes
    )


def test_postgres_empty_and_existing_migration_and_drift_parity(
    pg_server: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Prove empty bootstrap, 5d6e7f8a9b0c <-> 6e7f8a9b0c1d upgrade/downgrade, and zero drift."""
    empty_db_url = _create_temp_db(pg_server, "dentix_t013_empty")
    monkeypatch.setenv("DATABASE_URL", empty_db_url)
    assert preflight_migrations.run_alembic_upgrade() is True
    assert preflight_migrations.run_migration_health_check() is True

    engine_empty = create_engine(empty_db_url)
    try:
        tables = set(inspect(engine_empty).get_table_names())
        assert {"assistant_request_runs", "assistant_provider_windows"}.issubset(tables)
        _assert_zero_migration_drift(empty_db_url)
        with engine_empty.connect() as conn:
            assert (
                conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
                == "8a9b0c1d2e3f"
            )
    finally:
        engine_empty.dispose()

    existing_db_url = _create_temp_db(pg_server, "dentix_t013_existing")
    monkeypatch.setenv("DATABASE_URL", existing_db_url)
    assert preflight_migrations.run_alembic_upgrade() is True
    cfg = _alembic_cfg(existing_db_url)
    command.downgrade(cfg, "5d6e7f8a9b0c")

    engine_existing = create_engine(existing_db_url)
    try:
        with engine_existing.begin() as conn:
            assert set(inspect(conn).get_table_names()).isdisjoint(
                {"assistant_request_runs", "assistant_provider_windows"}
            )
            _seed_clinics_and_quota(conn, include_second_clinic=False)

        assert preflight_migrations.run_alembic_upgrade() is True
        assert preflight_migrations.run_migration_health_check() is True
        _assert_zero_migration_drift(existing_db_url)

        with engine_existing.connect() as conn:
            assert (
                conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
                == "8a9b0c1d2e3f"
            )
            row = conn.execute(
                text(
                    "SELECT reserved_count, consumed_count, uncertain_count "
                    "FROM ai_quota_windows WHERE id = 301"
                )
            ).one()
            assert tuple(row) == (1, 2, 0)
            assert conn.execute(text("SELECT COUNT(*) FROM assistant_request_runs")).scalar_one() == 0

        command.downgrade(cfg, "5d6e7f8a9b0c")
        with engine_existing.connect() as conn:
            assert (
                conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
                == "5d6e7f8a9b0c"
            )
            tables_down = set(inspect(conn).get_table_names())
            assert "assistant_request_runs" not in tables_down
            assert "assistant_provider_windows" not in tables_down

        command.upgrade(cfg, "8a9b0c1d2e3f")
        assert preflight_migrations.run_migration_health_check() is True
        _assert_zero_migration_drift(existing_db_url)
    finally:
        engine_existing.dispose()


def test_postgres_rls_and_system_table_privilege_isolation(
    pg_server: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Prove request_runs tenant+owner RLS and restricted-role denial on system provider_windows."""
    db_url = _create_temp_db(pg_server, "dentix_t013_rls")
    monkeypatch.setenv("DATABASE_URL", db_url)
    assert preflight_migrations.run_alembic_upgrade() is True

    engine = create_engine(db_url)
    pw_id = str(uuid.uuid4())
    run_t1_u1 = str(uuid.uuid4())
    run_t1_u2 = str(uuid.uuid4())
    run_t2_u1 = str(uuid.uuid4())

    try:
        with engine.begin() as conn:
            _seed_clinics_and_quota(conn, include_second_clinic=True)
            _provision_restricted_role(conn)

            win_start = datetime(2026, 11, 13, 12, 0, tzinfo=timezone.utc)
            session = Session(bind=conn)
            session.add(
                AssistantProviderWindow(
                    id=pw_id,
                    provider_profile_id="groq_free_primary",
                    limit_group="openai/gpt-oss-20b",
                    window_kind="minute",
                    window_start_utc=win_start,
                    window_end_utc=win_start + timedelta(minutes=1),
                    estimated_requests=3,
                    actual_requests=3,
                )
            )
            session.flush()
            session.close()

            for t_id, u_id, run_id, res_id, req_id in (
                (1, 101, run_t1_u1, "res-c1-u1", "creq-101"),
                (1, 102, run_t1_u2, "res-c1-u2", "creq-102"),
                (2, 201, run_t2_u1, "res-c2-u1", "creq-201"),
            ):
                _bind_restricted_context(conn, tenant_id=t_id, user_id=u_id)
                s_run = Session(bind=conn)
                s_run.add(
                    AssistantRequestRun(
                        id=run_id,
                        tenant_id=t_id,
                        owner_user_id=u_id,
                        client_request_id=req_id,
                        ai_reservation_id=res_id,
                        provider_window_id=pw_id,
                        provider_profile_id="groq_free_primary",
                        limit_group="openai/gpt-oss-20b",
                        model_name="openai/gpt-oss-20b",
                        dispatch_state="succeeded",
                        attempt_count=1,
                        estimated_input_tokens=120,
                        estimated_output_tokens=80,
                        actual_input_tokens=110,
                        actual_output_tokens=60,
                        actual_total_tokens=170,
                        latency_ms=420,
                    )
                )
                s_run.flush()
                s_run.close()

        # Restricted role must NOT be able to read system-level assistant_provider_windows directly
        with pytest.raises((ProgrammingError, psycopg2.Error)):
            with engine.begin() as conn:
                _bind_restricted_context(conn, tenant_id=1, user_id=101)
                conn.execute(text("SELECT COUNT(*) FROM assistant_provider_windows")).scalar_one()

        # Fail-closed GUCs & rls.bypass_rls='true' on assistant_request_runs
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL ROLE dentix_t013_restricted"))
            conn.execute(text("SELECT set_config('rls.tenant_id', '', true)"))
            conn.execute(text("SELECT set_config('rls.user_id', '', true)"))
            conn.execute(text("SELECT set_config('rls.bypass_rls', 'true', true)"))
            assert conn.execute(text("SELECT COUNT(*) FROM assistant_request_runs")).scalar_one() == 0

            conn.execute(text("SELECT set_config('rls.tenant_id', '1', true)"))
            assert conn.execute(text("SELECT COUNT(*) FROM assistant_request_runs")).scalar_one() == 0

        # Tenant 1 User 101 sees ONLY own run; cannot update/delete User 102 or Clinic 2 runs
        with engine.begin() as conn:
            _bind_restricted_context(conn, tenant_id=1, user_id=101)
            assert list(conn.execute(text("SELECT id FROM assistant_request_runs")).scalars()) == [
                run_t1_u1
            ]
            assert (
                conn.execute(
                    text(
                        "UPDATE assistant_request_runs SET dispatch_state = 'cancelled' "
                        "WHERE id IN (:r2, :r3)"
                    ),
                    {"r2": run_t1_u2, "r3": run_t2_u1},
                ).rowcount
                == 0
            )
            assert (
                conn.execute(
                    text("DELETE FROM assistant_request_runs WHERE id IN (:r2, :r3)"),
                    {"r2": run_t1_u2, "r3": run_t2_u1},
                ).rowcount
                == 0
            )

        # Tenant 1 User 102 forged INSERT as User 101 blocked
        with engine.begin() as conn:
            _bind_restricted_context(conn, tenant_id=1, user_id=102)
            assert list(conn.execute(text("SELECT id FROM assistant_request_runs")).scalars()) == [
                run_t1_u2
            ]
            with pytest.raises((ProgrammingError, InternalError, IntegrityError)):
                conn.execute(
                    text(
                        "INSERT INTO assistant_request_runs "
                        "(id, tenant_id, owner_user_id, client_request_id, provider_profile_id, "
                        "limit_group, model_name, diagnostic_expires_at) "
                        "VALUES (:id, 1, 101, 'forged', 'p', 'g', 'm', now() + interval '90 days')"
                    ),
                    {"id": str(uuid.uuid4())},
                )
    finally:
        engine.dispose()


def test_postgres_constraints_unique_identity_and_cross_tenant_reservation_rejections(
    pg_server: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify unique window/limit-group, unique client_request_id, and cross-tenant/owner blocks."""
    db_url = _create_temp_db(pg_server, "dentix_t013_constraints")
    monkeypatch.setenv("DATABASE_URL", db_url)
    assert preflight_migrations.run_alembic_upgrade() is True

    engine = create_engine(db_url)
    try:
        with engine.begin() as conn:
            _seed_clinics_and_quota(conn, include_second_clinic=True)
            conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
            conn.execute(text("SET LOCAL rls.user_id = '102'"))
            conn.execute(
                text(
                    "INSERT INTO assistant_conversations "
                    "(id, tenant_id, owner_user_id, kind, expires_at) "
                    "VALUES ('conv-102', 1, 102, 'general', now() + interval '30 days')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO assistant_provider_windows "
                    "(id, provider_profile_id, limit_group, window_kind, window_start_utc, window_end_utc) "
                    "VALUES ('pw-1', 'groq_free', 'gpt-oss-20b', 'minute', "
                    "'2026-11-13T12:00:00Z', '2026-11-13T12:01:00Z')"
                )
            )

        bad_cases: list[tuple[str, int, int]] = [
            # Duplicate provider window identity
            (
                "INSERT INTO assistant_provider_windows "
                "(id, provider_profile_id, limit_group, window_kind, window_start_utc, window_end_utc) "
                "VALUES ('pw-dup', 'groq_free', 'gpt-oss-20b', 'minute', "
                "'2026-11-13T12:00:00Z', '2026-11-13T12:01:00Z')",
                1,
                101,
            ),
            # Invalid window bounds
            (
                "INSERT INTO assistant_provider_windows "
                "(id, provider_profile_id, limit_group, window_kind, window_start_utc, window_end_utc) "
                "VALUES ('pw-bad-bounds', 'groq_free', 'gpt-oss-120b', 'day', "
                "'2026-11-13T12:00:00Z', '2026-11-13T12:00:00Z')",
                1,
                101,
            ),
            # Negative counter on provider window
            (
                "INSERT INTO assistant_provider_windows "
                "(id, provider_profile_id, limit_group, window_kind, window_start_utc, "
                "window_end_utc, actual_requests) "
                "VALUES ('pw-neg', 'groq_free', 'gpt-oss-120b', 'minute', "
                "'2026-11-13T13:00:00Z', '2026-11-13T13:01:00Z', -1)",
                1,
                101,
            ),
            # Cross-tenant ai_reservation_id on assistant_request_runs
            (
                "INSERT INTO assistant_request_runs "
                "(id, tenant_id, owner_user_id, client_request_id, ai_reservation_id, "
                "provider_profile_id, limit_group, model_name, diagnostic_expires_at) "
                "VALUES ('rr-bad-res-t', 1, 101, 'req-bad-1', 'res-c2-u1', 'p', 'g', 'm', "
                "now() + interval '90 days')",
                1,
                101,
            ),
            # Same-tenant wrong-owner ai_reservation_id on assistant_request_runs
            (
                "INSERT INTO assistant_request_runs "
                "(id, tenant_id, owner_user_id, client_request_id, ai_reservation_id, "
                "provider_profile_id, limit_group, model_name, diagnostic_expires_at) "
                "VALUES ('rr-bad-res-u', 1, 101, 'req-bad-2', 'res-c1-u2', 'p', 'g', 'm', "
                "now() + interval '90 days')",
                1,
                101,
            ),
            # Same-tenant wrong-owner conversation_id on assistant_request_runs
            (
                "INSERT INTO assistant_request_runs "
                "(id, tenant_id, owner_user_id, client_request_id, conversation_id, "
                "provider_profile_id, limit_group, model_name, diagnostic_expires_at) "
                "VALUES ('rr-bad-conv', 1, 101, 'req-bad-3', 'conv-102', 'p', 'g', 'm', "
                "now() + interval '90 days')",
                1,
                101,
            ),
            # Cross-tenant owner_user_id on assistant_request_runs
            (
                "INSERT INTO assistant_request_runs "
                "(id, tenant_id, owner_user_id, client_request_id, "
                "provider_profile_id, limit_group, model_name, diagnostic_expires_at) "
                "VALUES ('rr-bad-owner', 1, 201, 'req-bad-4', 'p', 'g', 'm', "
                "now() + interval '90 days')",
                1,
                201,
            ),
            # diagnostic_expires_at <= created_at
            (
                "INSERT INTO assistant_request_runs "
                "(id, tenant_id, owner_user_id, client_request_id, "
                "provider_profile_id, limit_group, model_name, created_at, diagnostic_expires_at) "
                "VALUES ('rr-bad-exp', 1, 101, 'req-bad-5', 'p', 'g', 'm', "
                "now(), now() - interval '1 minute')",
                1,
                101,
            ),
        ]

        for sql_stmt, tid, uid in bad_cases:
            with pytest.raises((IntegrityError, InternalError, psycopg2.Error)):
                with engine.begin() as conn:
                    conn.execute(text("SELECT set_config('rls.tenant_id', :t, true)"), {"t": str(tid)})
                    conn.execute(text("SELECT set_config('rls.user_id', :u, true)"), {"u": str(uid)})
                    conn.execute(text(sql_stmt))

        # Historical AIQuotaWindow & AIReservation values remain untouched
        with engine.connect() as conn:
            q_row = conn.execute(
                text(
                    "SELECT reserved_count, consumed_count, uncertain_count "
                    "FROM ai_quota_windows WHERE id = 301"
                )
            ).one()
            assert tuple(q_row) == (1, 2, 0)
            assert (
                conn.execute(
                    text("SELECT status FROM ai_reservations WHERE reservation_id = 'res-c1-u1'")
                ).scalar_one()
                == "RESERVED"
            )
    finally:
        engine.dispose()


def test_user_facing_entitlements_never_leak_other_clinic_or_provider_windows(
    pg_server: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify user-facing entitlement diagnostics isolate clinics and never leak provider windows."""
    db_url = _create_temp_db(pg_server, "dentix_t013_no_leak")
    monkeypatch.setenv("DATABASE_URL", db_url)
    assert preflight_migrations.run_alembic_upgrade() is True

    engine = create_engine(db_url)
    try:
        with engine.begin() as conn:
            _seed_clinics_and_quota(conn, include_second_clinic=True)
            win_start = datetime(2026, 11, 13, 14, 0, tzinfo=timezone.utc)
            conn.execute(
                text(
                    "INSERT INTO assistant_provider_windows "
                    "(id, provider_profile_id, limit_group, window_kind, window_start_utc, "
                    "window_end_utc, estimated_requests, actual_requests, actual_input_tokens) "
                    "VALUES ('pw-shared', 'groq_free', 'gpt-oss-20b', 'day', :ws, :we, 99, 88, 12345)"
                ),
                {"ws": win_start, "we": win_start + timedelta(days=1)},
            )
            conn.execute(text("SET LOCAL rls.tenant_id = '2'"))
            conn.execute(text("SET LOCAL rls.user_id = '201'"))
            conn.execute(
                text(
                    "INSERT INTO assistant_request_runs "
                    "(id, tenant_id, owner_user_id, client_request_id, ai_reservation_id, "
                    "provider_window_id, provider_profile_id, limit_group, model_name, "
                    "dispatch_state, actual_total_tokens, diagnostic_expires_at) "
                    "VALUES ('rr-c2-secret', 2, 201, 'c2-req-99', 'res-c2-u1', 'pw-shared', "
                    "'groq_free', 'gpt-oss-20b', 'gpt-oss-20b', 'succeeded', 7777, "
                    "now() + interval '90 days')"
                )
            )

        with engine.begin() as conn:
            conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
            s1 = Session(bind=conn)
            usage_1 = AIQuotaService.get_window_usage(s1, tenant_id=1)
            serialized = str(usage_1)
            serialized_non_ts = str(
                {k: v for k, v in usage_1.items() if k not in ("start_utc", "end_utc")}
            )
            assert usage_1["admitted_count"] == 3
            assert usage_1["remaining_quota"] == 7
            assert "assistant_provider_windows" not in serialized
            assert "c2-req-99" not in serialized
            assert "pw-shared" not in serialized
            assert "12345" not in serialized_non_ts
            assert "7777" not in serialized_non_ts
            assert "88" not in serialized_non_ts
            assert not ({88, 99, 7777, 12345} & set(usage_1.values()))
            s1.close()
    finally:
        engine.dispose()


def _role_login_url(base_db_url: str, role: str, password: str) -> str:
    from urllib.parse import urlsplit, urlunsplit

    parts = urlsplit(base_db_url)
    host = parts.hostname or "127.0.0.1"
    port = f":{parts.port}" if parts.port else ""
    return urlunsplit(
        (parts.scheme, f"{role}:{password}@{host}{port}", parts.path, parts.query, parts.fragment)
    )


def test_postgres_provider_windows_isolated_after_runtime_privilege_sync(
    pg_server: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify DATABASE_URL cannot access assistant_provider_windows after preflight privilege sync."""
    db_url = _create_temp_db(pg_server, "dentix_t013_runtime_privs")
    uid = uuid.uuid4().hex[:8]
    app_role = f"t013_app_{uid}"
    sys_role = f"t013_sys_{uid}"
    password = "synthetic-t013-password"

    admin_engine = create_engine(db_url)
    try:
        with admin_engine.begin() as conn:
            conn.execute(
                text(
                    f"CREATE ROLE {app_role} LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD :pw"
                ),
                {"pw": password},
            )
            conn.execute(
                text(
                    f"CREATE ROLE {sys_role} LOGIN NOSUPERUSER BYPASSRLS PASSWORD :pw"
                ),
                {"pw": password},
            )
            conn.execute(text(f"GRANT USAGE ON SCHEMA public TO {app_role}"))
            conn.execute(text(f"GRANT USAGE ON SCHEMA public TO {sys_role}"))

        app_url = _role_login_url(db_url, app_role, password)
        sys_url = _role_login_url(db_url, sys_role, password)
        monkeypatch.setenv("MIGRATION_DATABASE_URL", db_url)
        monkeypatch.setenv("DATABASE_URL", app_url)
        monkeypatch.setenv("SYSTEM_DATABASE_URL", sys_url)

        # Case 1: Non-owner app_role + separate BYPASSRLS system_role + migration owner
        assert preflight_migrations.run_alembic_upgrade() is True
        # Repeated runtime privilege sync must preserve isolation
        assert preflight_migrations.run_alembic_upgrade() is True
        assert preflight_migrations.run_migration_health_check() is True

        # SYSTEM_DATABASE_URL can write & read assistant_provider_windows
        sys_engine = create_engine(sys_url)
        try:
            with sys_engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO assistant_provider_windows "
                        "(id, provider_profile_id, limit_group, window_kind, window_start_utc, "
                        "window_end_utc, actual_requests) "
                        "VALUES ('pw-sys-1', 'groq_free', 'gpt-oss-20b', 'minute', "
                        "'2026-11-14T00:00:00Z', '2026-11-14T00:01:00Z', 123)"
                    )
                )
                assert (
                    conn.execute(
                        text(
                            "SELECT actual_requests FROM assistant_provider_windows "
                            "WHERE id = 'pw-sys-1'"
                        )
                    ).scalar_one()
                    == 123
                )
        finally:
            sys_engine.dispose()

        # DATABASE_URL (non-owner app_role) must be denied SELECT/INSERT/UPDATE/DELETE
        app_engine = create_engine(app_url)
        try:
            for stmt in (
                "SELECT actual_requests FROM assistant_provider_windows",
                "INSERT INTO assistant_provider_windows "
                "(id, provider_profile_id, limit_group, window_kind, window_start_utc, window_end_utc) "
                "VALUES ('pw-app-bad', 'p', 'g', 'minute', '2026-11-14T01:00:00Z', '2026-11-14T01:01:00Z')",
                "UPDATE assistant_provider_windows SET actual_requests = 999",
                "DELETE FROM assistant_provider_windows",
            ):
                with pytest.raises((ProgrammingError, psycopg2.Error)):
                    with app_engine.begin() as conn:
                        conn.execute(text("SELECT set_config('rls.tenant_id', '1', true)"))
                        conn.execute(text("SELECT set_config('rls.user_id', '101', true)"))
                        conn.execute(text("SELECT set_config('rls.bypass_rls', 'true', true)"))
                        conn.execute(text(stmt))
        finally:
            app_engine.dispose()

        # Health check must fail if a stray GRANT is added, and upgrade must repair it
        with admin_engine.begin() as conn:
            conn.execute(text(f'GRANT SELECT ON "assistant_provider_windows" TO {app_role}'))
        assert preflight_migrations.run_migration_health_check() is False
        assert preflight_migrations.run_alembic_upgrade() is True
        assert preflight_migrations.run_migration_health_check() is True

        # Case 2: Table-owning app_role (supported by bootstrap / OWNER_DATABASE_URL)
        with admin_engine.begin() as conn:
            conn.execute(text(f'ALTER TABLE "assistant_provider_windows" OWNER TO {app_role}'))
        assert preflight_migrations.run_migration_health_check() is True
        app_owner_engine = create_engine(app_url)
        try:
            with app_owner_engine.begin() as conn:
                assert (
                    conn.execute(
                        text("SELECT COUNT(*) FROM assistant_provider_windows")
                    ).scalar_one()
                    == 0
                )
                with pytest.raises((ProgrammingError, psycopg2.Error)):
                    conn.execute(
                        text(
                            "INSERT INTO assistant_provider_windows "
                            "(id, provider_profile_id, limit_group, window_kind, "
                            "window_start_utc, window_end_utc) "
                            "VALUES ('pw-owner-bad', 'p', 'g', 'minute', "
                            "'2026-11-14T02:00:00Z', '2026-11-14T02:01:00Z')"
                        )
                    )
        finally:
            app_owner_engine.dispose()
    finally:
        with admin_engine.begin() as conn:
            conn.execute(text('ALTER TABLE "assistant_provider_windows" OWNER TO CURRENT_USER'))
            conn.execute(text(f"REVOKE ALL ON SCHEMA public FROM {app_role}, {sys_role}"))
            conn.execute(text(f"REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM {app_role}, {sys_role}"))
            conn.execute(text(f"REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public FROM {app_role}, {sys_role}"))
            conn.execute(text(f"DROP ROLE IF EXISTS {app_role}"))
            conn.execute(text(f"DROP ROLE IF EXISTS {sys_role}"))
        admin_engine.dispose()


def test_postgres_container_dual_role_preflight_preserves_provider_windows_and_role_isolation(
    pg_server: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify dual-role startup without owner URL preserves provider_windows isolation and prevents role escalation."""
    db_url = _create_temp_db(pg_server, "dentix_t013_container_dual")
    uid = uuid.uuid4().hex[:8]
    app_role = f"t013_dual_app_{uid}"
    sys_role = f"t013_dual_sys_{uid}"
    password = "synthetic-t013-password"

    admin_engine = create_engine(db_url)
    try:
        for key in (
            "MIGRATION_DATABASE_URL",
            "OWNER_DATABASE_URL",
            "SYSTEM_DATABASE_URL",
            "BACKUP_SOURCE_DATABASE_URL",
            "DENTIX_MIGRATION_SET_ROLE",
        ):
            monkeypatch.delenv(key, raising=False)
        monkeypatch.setenv("DATABASE_URL", db_url)
        assert preflight_migrations.run_alembic_upgrade() is True

        with admin_engine.begin() as conn:
            conn.execute(
                text(
                    f"CREATE ROLE {app_role} LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD :pw"
                ),
                {"pw": password},
            )
            conn.execute(
                text(
                    f"CREATE ROLE {sys_role} LOGIN NOSUPERUSER BYPASSRLS PASSWORD :pw"
                ),
                {"pw": password},
            )
            conn.execute(
                text(
                    f"GRANT USAGE ON SCHEMA public TO {app_role}, {sys_role}"
                )
            )
            conn.execute(
                text(
                    "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public "
                    f"TO {app_role}, {sys_role}"
                )
            )
            conn.execute(
                text(f'REVOKE ALL ON TABLE assistant_provider_windows FROM {app_role}')
            )
            conn.execute(
                text(
                    "GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA public "
                    f"TO {app_role}, {sys_role}"
                )
            )

        app_url = _role_login_url(db_url, app_role, password)
        sys_url = _role_login_url(db_url, sys_role, password)
        monkeypatch.setenv("DATABASE_URL", app_url)
        monkeypatch.setenv("SYSTEM_DATABASE_URL", sys_url)

        assert preflight_migrations.run_alembic_upgrade() is True
        assert preflight_migrations.run_migration_health_check() is True

        with admin_engine.connect() as conn:
            is_member = conn.execute(
                text("SELECT pg_has_role(:app_role, :sys_role, 'MEMBER')"),
                {"app_role": app_role, "sys_role": sys_role},
            ).scalar_one()
            assert bool(is_member) is False

        app_engine = create_engine(app_url)
        try:
            with pytest.raises((ProgrammingError, psycopg2.Error)):
                with app_engine.begin() as conn:
                    conn.execute(text("SELECT COUNT(*) FROM assistant_provider_windows"))
        finally:
            app_engine.dispose()

        sys_engine = create_engine(sys_url)
        try:
            with sys_engine.begin() as conn:
                count = conn.execute(
                    text("SELECT COUNT(*) FROM assistant_provider_windows")
                ).scalar_one()
                assert count == 0
        finally:
            sys_engine.dispose()
    finally:
        with admin_engine.begin() as conn:
            conn.execute(text(f"REVOKE ALL ON SCHEMA public FROM {app_role}, {sys_role}"))
            conn.execute(
                text(
                    "REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public "
                    f"FROM {app_role}, {sys_role}"
                )
            )
            conn.execute(
                text(
                    "REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public "
                    f"FROM {app_role}, {sys_role}"
                )
            )
            conn.execute(text(f"DROP ROLE IF EXISTS {app_role}"))
            conn.execute(text(f"DROP ROLE IF EXISTS {sys_role}"))
        admin_engine.dispose()


def test_postgres_request_run_rejects_null_reservation_actor_and_upgrades_stale_trigger(
    pg_server: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify ai_reservation_id with user_id=NULL is rejected on INSERT/UPDATE and stale triggers are repaired."""
    db_url = _create_temp_db(pg_server, "dentix_t013_null_res_actor")
    monkeypatch.setenv("DATABASE_URL", db_url)
    assert preflight_migrations.run_alembic_upgrade() is True

    engine = create_engine(db_url)
    try:
        with engine.begin() as conn:
            _seed_clinics_and_quota(conn, include_second_clinic=True)
            conn.execute(
                text(
                    "INSERT INTO ai_reservations "
                    "(id, reservation_id, tenant_id, window_id, user_id, operation, "
                    "request_fingerprint, idempotency_key, status, units, created_at, updated_at) "
                    "VALUES (404, 'res-null-actor', 1, 301, NULL, 'assistant_chat', "
                    "'dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd', "
                    "'idem-null-actor', 'RESERVED', 1, now(), now())"
                )
            )

        # INSERT with NULL-actor reservation must fail for any owner
        for owner_id in (101, 102):
            with pytest.raises((IntegrityError, InternalError, psycopg2.Error)):
                with engine.begin() as conn:
                    conn.execute(text("SELECT set_config('rls.tenant_id', '1', true)"))
                    conn.execute(
                        text("SELECT set_config('rls.user_id', :u, true)"),
                        {"u": str(owner_id)},
                    )
                    conn.execute(
                        text(
                            "INSERT INTO assistant_request_runs "
                            "(id, tenant_id, owner_user_id, client_request_id, ai_reservation_id, "
                            "provider_profile_id, limit_group, model_name, diagnostic_expires_at) "
                            "VALUES (:id, 1, :u, :cid, 'res-null-actor', 'p', 'g', 'm', "
                            "now() + interval '90 days')"
                        ),
                        {
                            "id": f"rr-null-{owner_id}",
                            "u": owner_id,
                            "cid": f"creq-null-{owner_id}",
                        },
                    )

        # Unlinked request_run (ai_reservation_id=NULL) is allowed, then UPDATE to NULL-actor/wrong-owner/cross-tenant fails
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
            conn.execute(text("SET LOCAL rls.user_id = '101'"))
            conn.execute(
                text(
                    "INSERT INTO assistant_request_runs "
                    "(id, tenant_id, owner_user_id, client_request_id, ai_reservation_id, "
                    "provider_profile_id, limit_group, model_name, diagnostic_expires_at) "
                    "VALUES ('rr-unlinked', 1, 101, 'creq-unlinked', NULL, 'p', 'g', 'm', "
                    "now() + interval '90 days')"
                )
            )

        for bad_res_id in ("res-null-actor", "res-c1-u2", "res-c2-u1"):
            with pytest.raises((IntegrityError, InternalError, psycopg2.Error)):
                with engine.begin() as conn:
                    conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
                    conn.execute(text("SET LOCAL rls.user_id = '101'"))
                    conn.execute(
                        text(
                            "UPDATE assistant_request_runs SET ai_reservation_id = :rid "
                            "WHERE id = 'rr-unlinked'"
                        ),
                        {"rid": bad_res_id},
                    )

        # UPDATE to known matching actor reservation succeeds
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
            conn.execute(text("SET LOCAL rls.user_id = '101'"))
            conn.execute(
                text(
                    "UPDATE assistant_request_runs SET ai_reservation_id = 'res-c1-u1' "
                    "WHERE id = 'rr-unlinked'"
                )
            )

        # Historical NULL-actor reservation remains NULL and quota counters untouched
        with engine.connect() as conn:
            assert (
                conn.execute(
                    text("SELECT user_id FROM ai_reservations WHERE reservation_id = 'res-null-actor'")
                ).scalar_one()
                is None
            )
            q_row = conn.execute(
                text(
                    "SELECT reserved_count, consumed_count, uncertain_count "
                    "FROM ai_quota_windows WHERE id = 301"
                )
            ).one()
            assert tuple(q_row) == (1, 2, 0)

        # Simulate stale locally pre-upgraded trigger function with r.user_id IS NULL
        with engine.begin() as conn:
            conn.execute(
                text(
                    """
                    CREATE OR REPLACE FUNCTION dentix_assert_assistant_request_run_refs()
                    RETURNS trigger LANGUAGE plpgsql AS $$
                    BEGIN
                        IF NEW.ai_reservation_id IS NOT NULL THEN
                            IF NOT EXISTS (
                                SELECT 1 FROM ai_reservations r
                                WHERE r.reservation_id = NEW.ai_reservation_id
                                  AND r.tenant_id = NEW.tenant_id
                                  AND (r.user_id IS NULL OR r.user_id = NEW.owner_user_id)
                            ) THEN
                                RAISE EXCEPTION 'Request run AIReservation tenant/owner mismatch on %', TG_TABLE_NAME;
                            END IF;
                        END IF;
                        RETURN NEW;
                    END;
                    $$;
                    """
                )
            )
        assert preflight_migrations.run_migration_health_check() is False
        assert preflight_migrations.run_alembic_upgrade() is True
        assert preflight_migrations.run_migration_health_check() is True
        with pytest.raises((IntegrityError, InternalError, psycopg2.Error)):
            with engine.begin() as conn:
                conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
                conn.execute(text("SET LOCAL rls.user_id = '101'"))
                conn.execute(
                    text(
                        "INSERT INTO assistant_request_runs "
                        "(id, tenant_id, owner_user_id, client_request_id, ai_reservation_id, "
                        "provider_profile_id, limit_group, model_name, diagnostic_expires_at) "
                        "VALUES ('rr-after-repair', 1, 101, 'creq-after-repair', 'res-null-actor', "
                        "'p', 'g', 'm', now() + interval '90 days')"
                    )
                )
    finally:
        engine.dispose()
