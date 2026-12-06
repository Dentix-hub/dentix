"""L2a tests: edition flag, DENTIX_ENV_FILE, / SPA root, real-PG startup & seeds, owner password reset."""

from __future__ import annotations

import os
import subprocess
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

import backend.main as main_module
from backend.core.config import get_edition, is_local_edition
from backend.core.env_loader import load_dentix_env


def test_edition_flag_defaults_and_validation(monkeypatch):
    monkeypatch.delenv("DENTIX_EDITION", raising=False)
    assert get_edition() == "saas"
    assert is_local_edition() is False

    monkeypatch.setenv("DENTIX_EDITION", "local")
    assert get_edition() == "local"
    assert is_local_edition() is True

    monkeypatch.setenv("DENTIX_EDITION", "desktop")
    with pytest.raises(ValueError, match="DENTIX_EDITION"):
        get_edition()


def test_dentix_env_file_loading(monkeypatch, tmp_path):
    custom_env = tmp_path / "local.env"
    custom_env.write_text("DENTIX_CUSTOM_L2A_TEST=from_custom_file\n", encoding="utf-8")

    monkeypatch.delenv("DENTIX_CUSTOM_L2A_TEST", raising=False)
    monkeypatch.setenv("DENTIX_ENV_FILE", str(custom_env))
    loaded = load_dentix_env([tmp_path / "missing.env"])
    assert loaded == str(custom_env)
    assert os.environ.get("DENTIX_CUSTOM_L2A_TEST") == "from_custom_file"

    # Unset -> falls back to candidate order
    monkeypatch.delenv("DENTIX_ENV_FILE", raising=False)
    monkeypatch.delenv("DENTIX_CUSTOM_L2A_TEST", raising=False)
    fallback_env = tmp_path / "fallback.env"
    fallback_env.write_text("DENTIX_FALLBACK_L2A_TEST=from_fallback\n", encoding="utf-8")
    loaded_fb = load_dentix_env([tmp_path / "nonexistent.env", fallback_env])
    assert loaded_fb == str(fallback_env)
    assert os.environ.get("DENTIX_FALLBACK_L2A_TEST") == "from_fallback"


def test_root_serves_spa_in_local_edition_and_redirects_in_saas(monkeypatch, tmp_path):
    static_dir = tmp_path / "dist"
    (static_dir / "ar").mkdir(parents=True)
    (static_dir / "ar" / "index.html").write_text("<html>marketing-ar</html>", encoding="utf-8")
    (static_dir / "index.html").write_text("<div id='root'>SPA</div>", encoding="utf-8")

    monkeypatch.setattr(main_module, "static_dir", static_dir)
    monkeypatch.setattr(main_module, "base_dir", tmp_path)

    with TestClient(main_module.app) as client:
        monkeypatch.setenv("DENTIX_EDITION", "saas")
        res_saas = client.get("/", follow_redirects=False)
        assert res_saas.status_code == 307
        assert res_saas.headers["location"] == "/ar"

        monkeypatch.setenv("DENTIX_EDITION", "local")
        monkeypatch.setenv("FRONTEND_DIST_DIR", str(static_dir))
        res_local = client.get("/", follow_redirects=False)
        assert res_local.status_code == 200
        assert "<div id='root'>SPA</div>" in res_local.text


def _sudo_psql(sql: str, dbname: str = "postgres") -> str:
    res = subprocess.run(
        ["sudo", "-n", "-u", "postgres", "psql", "-X", "-q", "-A", "-t", "-d", dbname, "-c", sql],
        capture_output=True,
        text=True,
        check=True,
    )
    return res.stdout.strip()


@pytest.mark.integration
def test_startup_runner_real_postgres_with_non_superuser_roles(tmp_path):
    """Verify full L2a startup runner, idempotent seeds, seed-failure detection, and owner reset on real PG."""
    try:
        subprocess.run(
            ["sudo", "-n", "-u", "postgres", "psql", "-X", "-q", "-A", "-t", "-c", "SELECT 1"],
            check=True,
            capture_output=True,
            text=True,
        )
    except Exception as exc:
        pytest.skip(f"Local postgres superuser access unavailable: {exc}")

    suffix = uuid.uuid4().hex[:8]
    db_name = f"dentix_l2a_{suffix}"
    app_role = f"dentix_app_{suffix}"
    sys_role = f"dentix_sys_{suffix}"
    app_pass = f"AppPass_{suffix}_123"
    sys_pass = f"SysPass_{suffix}_123"

    _sudo_psql(
        f"CREATE ROLE {app_role} WITH LOGIN PASSWORD '{app_pass}' NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS;"
    )
    _sudo_psql(
        f"CREATE ROLE {sys_role} WITH LOGIN PASSWORD '{sys_pass}' NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION BYPASSRLS;"
    )
    _sudo_psql(f"CREATE DATABASE {db_name} OWNER {sys_role};")
    _sudo_psql(f"REVOKE ALL ON SCHEMA public FROM PUBLIC;", dbname=db_name)
    _sudo_psql(f"GRANT USAGE, CREATE ON SCHEMA public TO {sys_role};", dbname=db_name)
    _sudo_psql(f"GRANT CONNECT ON DATABASE {db_name} TO {app_role};", dbname=db_name)
    _sudo_psql(f"GRANT USAGE ON SCHEMA public TO {app_role};", dbname=db_name)

    app_url = f"postgresql://{app_role}:{app_pass}@localhost:5432/{db_name}"
    sys_url = f"postgresql://{sys_role}:{sys_pass}@localhost:5432/{db_name}"

    env_file = tmp_path / "local_config.env"
    env_file.write_text(
        "\n".join(
            [
                "ENVIRONMENT=production",
                "DENTIX_EDITION=local",
                "DB_SSL_MODE=disable",
                f"DATABASE_URL={app_url}",
                f"SYSTEM_DATABASE_URL={sys_url}",
                "SECRET_KEY=local-l2a-test-secret-key-at-least-32-chars",
                "ENCRYPTION_KEY=1pN3kQ8vH2zX5mR7wB9tL4cJ6yF0sA3dK8gP2eU5xM0=",
                "SUBSCRIPTION_ENFORCEMENT_MODE=off",
                "SUBSCRIPTION_WORKER_ENABLED=false",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    project_root = Path(__file__).resolve().parents[2]
    py_bin = str(project_root / ".venv" / "bin" / "python")
    run_env = os.environ.copy()
    for _var in (
        "DATABASE_URL",
        "SYSTEM_DATABASE_URL",
        "MIGRATION_DATABASE_URL",
        "OWNER_DATABASE_URL",
        "BACKUP_SOURCE_DATABASE_URL",
        "ENVIRONMENT",
        "SECRET_KEY",
        "ENCRYPTION_KEY",
        "DENTIX_EDITION",
        "DB_SSL_MODE",
        "TEST_DATABASE_URL",
    ):
        run_env.pop(_var, None)
    run_env["DENTIX_ENV_FILE"] = str(env_file)
    run_env["PYTHONPATH"] = str(project_root)

    try:
        # 1. Run backend.local.startup on EMPTY PostgreSQL database
        res1 = subprocess.run(
            [py_bin, "-m", "backend.local.startup"],
            env=run_env,
            cwd=str(project_root),
            capture_output=True,
            text=True,
        )
        assert res1.returncode == 0, f"First startup failed:\nSTDOUT:{res1.stdout}\nSTDERR:{res1.stderr}"

        # Verify role isolation + grants + super_admin == 0 via real PG
        engine_sys = create_engine(sys_url)
        with engine_sys.connect() as conn:
            proc_count = conn.execute(text("SELECT COUNT(*) FROM procedures WHERE tenant_id IS NULL")).scalar()
            cat_count = conn.execute(text("SELECT COUNT(*) FROM material_categories")).scalar()
            pm_count = conn.execute(text("SELECT COUNT(*) FROM procedure_material_weights WHERE tenant_id IS NULL")).scalar()
            plan_count = conn.execute(text("SELECT COUNT(*) FROM subscription_plans")).scalar()
            sa_count = conn.execute(text("SELECT COUNT(*) FROM users WHERE role = 'super_admin'")).scalar()
            assert proc_count > 0
            assert cat_count > 0
            assert pm_count > 0
            assert plan_count >= 3
            assert sa_count == 0

            # Clinic edit on a global procedure price must survive re-run
            conn.execute(text("UPDATE procedures SET price = 999.0 WHERE tenant_id IS NULL AND name = (SELECT name FROM procedures WHERE tenant_id IS NULL ORDER BY id LIMIT 1)"))
            conn.commit()
        engine_sys.dispose()

        # Verify dentix_app cannot read assistant_provider_windows, CAN read global catalogs,
        # and verify_system_database_role() passes cleanly.
        engine_app = create_engine(app_url)
        with engine_app.connect() as conn:
            assert conn.execute(text("SELECT COUNT(*) FROM material_categories")).scalar() == cat_count
            assert conn.execute(text("SELECT COUNT(*) FROM procedures")).scalar() >= 0
            with pytest.raises(Exception):
                conn.execute(text("SELECT COUNT(*) FROM assistant_provider_windows"))
        engine_app.dispose()

        role_check = subprocess.run(
            [
                py_bin,
                "-c",
                "import asyncio; from backend.database import verify_system_database_role; asyncio.run(verify_system_database_role())",
            ],
            env=run_env,
            cwd=str(project_root),
            capture_output=True,
            text=True,
        )
        assert role_check.returncode == 0, f"verify_system_database_role failed: {role_check.stderr}"

        # 2. Second run of backend.local.startup must be idempotent & keep clinic edit
        res2 = subprocess.run(
            [py_bin, "-m", "backend.local.startup"],
            env=run_env,
            cwd=str(project_root),
            capture_output=True,
            text=True,
        )
        assert res2.returncode == 0, f"Second startup failed:\nSTDOUT:{res2.stdout}\nSTDERR:{res2.stderr}"
        engine_sys = create_engine(sys_url)
        with engine_sys.connect() as conn:
            edited_price = conn.execute(
                text("SELECT price FROM procedures WHERE tenant_id IS NULL ORDER BY id LIMIT 1")
            ).scalar()
            assert float(edited_price) == 999.0
        engine_sys.dispose()

        # 3. Verify seed-failure detection catches swallowed rollbacks when table is empty
        fail_script = """
import asyncio
from sqlalchemy import text
from backend import database
from backend.local.startup import run_idempotent_catalog_seeds

async def _noop():
    return None

async def main():
    async with database.system_session_scope() as db:
        await db.execute(text("DELETE FROM procedure_material_weights WHERE tenant_id IS NULL"))
        await db.execute(text("DELETE FROM material_categories"))
        await db.commit()
    try:
        await run_idempotent_catalog_seeds(seed_material_categories_fn=_noop, seed_procedure_material_defaults_fn=_noop)
    except RuntimeError as exc:
        print("CAUGHT_EXPECTED:", exc)
        return
    raise AssertionError("Expected RuntimeError on missing material categories")

asyncio.run(main())
"""
        res_fail = subprocess.run(
            [py_bin, "-c", fail_script],
            env=run_env,
            cwd=str(project_root),
            capture_output=True,
            text=True,
        )
        assert res_fail.returncode == 0, res_fail.stderr
        assert "CAUGHT_EXPECTED:" in res_fail.stdout

        # Re-run startup to re-populate cleanly
        res3 = subprocess.run(
            [py_bin, "-m", "backend.local.startup"],
            env=run_env,
            cwd=str(project_root),
            capture_output=True,
            text=True,
        )
        assert res3.returncode == 0

        # 4. Test reset_owner_password CLI on a locked owner user with active session
        setup_owner_script = """
import asyncio
from datetime import datetime, timedelta, timezone
from backend import database, auth, models

async def main():
    async with database.system_session_scope() as db:
        t = models.Tenant(name="Test Clinic", subscription_status="active", is_active=True)
        db.add(t)
        await db.flush()
        u = models.User(
            username="owner1",
            email="owner1@clinic.local",
            hashed_password=auth.get_password_hash("OldPass!123"),
            role="admin",
            tenant_id=t.id,
            is_active=True,
            failed_login_attempts=5,
            account_locked_until=(datetime.now(timezone.utc) + timedelta(minutes=15)).replace(tzinfo=None),
        )
        db.add(u)
        await db.flush()
        s = models.UserSession(
            user_id=u.id,
            token_hash="hash1",
            device_info="sid-1",
            is_active=True,
            expires_at=(datetime.now(timezone.utc) + timedelta(days=7)).replace(tzinfo=None),
        )
        db.add(s)
        await db.commit()

asyncio.run(main())
"""
        subprocess.run(
            [py_bin, "-c", setup_owner_script],
            env=run_env,
            cwd=str(project_root),
            check=True,
        )
        reset_res = subprocess.run(
            [
                py_bin,
                "-m",
                "backend.local.reset_owner_password",
                "--allow-non-admin",
                "--username",
                "owner1",
                "--password",
                "NewClinicPass!2026",
            ],
            env=run_env,
            cwd=str(project_root),
            capture_output=True,
            text=True,
        )
        assert reset_res.returncode == 0, reset_res.stderr
        assert "owner1" in reset_res.stdout

        verify_owner_script = """
import asyncio
from sqlalchemy import select
from backend import auth, database, models

async def main():
    async with database.system_session_scope() as db:
        u = (await db.execute(select(models.User).where(models.User.username == "owner1"))).scalars().first()
        assert u is not None
        assert u.account_locked_until is None
        assert u.failed_login_attempts == 0
        assert auth.verify_password("NewClinicPass!2026", u.hashed_password)
        sess = (await db.execute(select(models.UserSession).where(models.UserSession.user_id == u.id))).scalars().first()
        assert sess.is_active is False

asyncio.run(main())
"""
        subprocess.run(
            [py_bin, "-c", verify_owner_script],
            env=run_env,
            cwd=str(project_root),
            check=True,
        )

    finally:
        _sudo_psql(
            f"SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '{db_name}' AND pid <> pg_backend_pid();"
        )
        _sudo_psql(f"DROP DATABASE IF EXISTS {db_name};")
        _sudo_psql(f"DROP ROLE IF EXISTS {app_role};")
        _sudo_psql(f"DROP ROLE IF EXISTS {sys_role};")


def test_checksum_failures_abort_loudly(monkeypatch):
    from backend.local import startup as local_startup

    class DummyConn:
        def execute(self, *_args, **_kwargs):
            class Scalar:
                def scalar(self):
                    return 2

            return Scalar()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class DummyEngine:
        def connect(self):
            return DummyConn()

        def dispose(self):
            pass

    monkeypatch.setattr(local_startup, "create_engine", lambda *_a, **_kw: DummyEngine())
    with pytest.raises(RuntimeError, match="checksum failure"):
        local_startup.check_postgres_checksum_failures("postgresql://u:p@localhost:5432/db")
