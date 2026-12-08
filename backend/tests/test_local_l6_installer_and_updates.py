"""L6 tests: Windows env provisioning, PG role isolation, staging, atomic update/rollback, safety scanners."""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace
import uuid

from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import serialization
import pytest

from local_edition.scripts.init_postgres import build_role_and_db_statements, configure_postgresql_conf
from local_edition.scripts.provision_env import provision_local_env
from local_edition.scripts.stage_app import stage_local_app
from local_edition.scripts.update_manager import (
    UpdatePreconditionError,
    check_disk_space_for_update,
    check_update_eligibility,
    perform_update,
    recover_interrupted_swap,
    rollback_last_update,
)
from local_edition.tools.check_migration_safety import scan_migration_file
from local_edition.tools.sign_license import cmd_gen_keypair, sign_license_document
from backend.local.licensing.hardware import FakeHardwareFingerprintProvider
from backend.local.licensing.policy import generate_request_code


REPO_ROOT = Path(__file__).resolve().parents[2]


def _pg_bin_dir() -> str | None:
    if os.getenv("PG_BIN_DIR"):
        return os.getenv("PG_BIN_DIR")
    pg14 = Path("/usr/lib/postgresql/14/bin")
    return str(pg14) if pg14.is_dir() else None


def _sudo_psql(sql: str, dbname: str = "postgres") -> str:
    res = subprocess.run(
        ["sudo", "-n", "-u", "postgres", "psql", "-X", "-q", "-A", "-t", "-d", dbname, "-v", "ON_ERROR_STOP=1", "-c", sql],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        raise RuntimeError(f"psql failed ({dbname}): {res.stderr.strip()}")
    return res.stdout.strip()


def test_provision_env_fresh_and_upgrade_immutability(tmp_path):
    env_file = tmp_path / "ProgramData" / "DENTIX" / "config" / ".env"
    data_dir = tmp_path / "ProgramData" / "DENTIX"
    app_dir = tmp_path / "ProgramFiles" / "DENTIX" / "app"
    pg_bin = tmp_path / "ProgramFiles" / "DENTIX" / "postgres" / "bin"

    first = provision_local_env(
        env_file,
        data_dir=data_dir,
        app_dir=app_dir,
        pg_bin_dir=pg_bin,
    )
    assert first["created"] is True
    assert first["preserved"] is False
    assert first["app_password"] != first["system_password"]

    content = env_file.read_text(encoding="utf-8")
    parsed = {}
    for line in content.splitlines():
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            parsed[k] = v

    assert parsed["ENVIRONMENT"] == "production"
    assert parsed["DENTIX_EDITION"] == "local"
    assert parsed["COOKIE_SECURE"] == "false"
    assert parsed["HSTS_ENABLED"] == "false"
    assert parsed["DB_SSL_MODE"] == "disable"
    assert parsed["GEOIP_ENABLED"] == "false"
    assert parsed["SUBSCRIPTION_WORKER_ENABLED"] == "false"
    assert parsed["SUBSCRIPTION_ENFORCEMENT_MODE"] == "off"
    assert parsed["BACKUP_SCHEDULER_ENABLED"] == "true"
    assert len(base64.urlsafe_b64decode(parsed["DENTIX_BACKUP_ENCRYPTION_KEY"])) == 32
    assert len(base64.urlsafe_b64decode(parsed["TENANT_BACKUP_ENCRYPTION_KEY"])) == 32
    Fernet(parsed["ENCRYPTION_KEY"].encode("ascii"))
    assert f"dentix_app:{first['app_password']}@127.0.0.1:54329/dentix_local" in parsed["DATABASE_URL"]
    assert f"dentix_system:{first['system_password']}@127.0.0.1:54329/dentix_local" in parsed["SYSTEM_DATABASE_URL"]

    sha_before = hashlib.sha256(env_file.read_bytes()).hexdigest()

    # Re-running during an upgrade MUST NOT overwrite or alter any key/password
    second = provision_local_env(
        env_file,
        data_dir=data_dir,
        app_dir=app_dir,
        pg_bin_dir=pg_bin,
    )
    assert second["created"] is False
    assert second["preserved"] is True
    assert hashlib.sha256(env_file.read_bytes()).hexdigest() == sha_before


def test_wrappers_winsw_and_inno_setup_invariants():
    wrappers = sorted((REPO_ROOT / "local_edition" / "scripts" / "wrappers").glob("*.cmd"))
    expected = {
        "run_dentix_app.cmd",
        "open_dentix.cmd",
        "restart_dentix.cmd",
        "reset_owner_password.cmd",
        "export_support_logs.cmd",
        "restore_backup.cmd",
        "rollback_last_update.cmd",
    }
    assert {p.name for p in wrappers} == expected
    for cmd_file in wrappers:
        body = cmd_file.read_text(encoding="utf-8")
        assert r"DENTIX_ENV_FILE=C:\ProgramData\DENTIX\config\.env" in body, f"Missing DENTIX_ENV_FILE in {cmd_file.name}"
        assert r"PG_BIN_DIR=C:\Program Files\DENTIX\postgres\bin" in body, f"Missing PG_BIN_DIR in {cmd_file.name}"

    app_xml = (REPO_ROOT / "local_edition" / "services" / "DentixApp.xml").read_text(encoding="utf-8")
    assert r'name="DENTIX_ENV_FILE" value="C:\ProgramData\DENTIX\config\.env"' in app_xml
    assert "<depend>DentixPostgres</depend>" in app_xml
    assert r"python\python.exe</executable>" in app_xml
    assert "-m backend.local.service_main</arguments>" in app_xml
    assert "cmd.exe" not in app_xml.lower()

    pg_xml = (REPO_ROOT / "local_edition" / "services" / "DentixPostgres.xml").read_text(encoding="utf-8")
    assert r"postgres\bin\postgres.exe</executable>" in pg_xml
    assert r"<stopexecutable>C:\Program Files\DENTIX\postgres\bin\pg_ctl.exe</stopexecutable>" in pg_xml
    assert "runservice" not in pg_xml

    iss = (REPO_ROOT / "local_edition" / "installer" / "dentix_local.iss").read_text(encoding="utf-8")
    non_comment_iss = "\n".join(
        line for line in iss.splitlines() if not line.lstrip().startswith(";")
    )
    assert "[UninstallDelete]" not in non_comment_iss
    assert "GetSHA256OfFile" in iss
    assert "runascurrentuser" not in non_comment_iss
    assert "RawText: AnsiString;" in iss
    assert r"C:\ProgramData\DENTIX\config\.env" in iss
    assert r"SetupIconFile={#StageDir}\dentix.ico" in iss
    assert r'IconFilename: "{app}\dentix.ico"' in iss
    assert "DisableWelcomePage=yes" in iss
    assert "DisableReadyPage=yes" in iss
    assert "NeedsPostgresFiles" in iss
    assert "PrepareToInstall" in iss

    open_cmd = (REPO_ROOT / "local_edition" / "scripts" / "wrappers" / "open_dentix.cmd").read_text(encoding="utf-8")
    assert "/api/v1/health" in open_cmd

    build_ps1 = (REPO_ROOT / "local_edition" / "scripts" / "build_package.ps1").read_text(encoding="utf-8")
    assert r"..\app" in build_ps1
    assert r"Inno Setup 6\ISCC.exe" in build_ps1

    fresh_ps1 = (REPO_ROOT / "local_edition" / "scripts" / "fresh_install.ps1").read_text(encoding="utf-8")
    assert "--pwfile" in fresh_ps1
    assert r"NT AUTHORITY\NetworkService" in fresh_ps1
    assert "-Profile Any" in fresh_ps1
    assert "-RemoteAddress LocalSubnet" in fresh_ps1
    assert "*S-1-5-18" in fresh_ps1
    assert "*S-1-5-20" in fresh_ps1
    assert "*S-1-5-32-544" in fresh_ps1


def test_requirements_local_includes_windows_tzdata():
    reqs = (REPO_ROOT / "local_edition" / "requirements-local.txt").read_text(encoding="utf-8")
    assert "tzdata==" in reqs


def test_stage_app_packages_clean_tree_and_pyc(tmp_path):
    dist = tmp_path / "dist-local"
    dist.mkdir()
    (dist / "index.html").write_text("<html><body>DENTIX Local</body></html>", encoding="utf-8")

    staged = stage_local_app(
        repo_root=REPO_ROOT,
        frontend_dist_dir=dist,
        output_app_dir=tmp_path / "staged_app",
        app_version="1.0.0",
    )
    assert (staged / "backend" / "main.py").is_file()
    assert (staged / "frontend_dist" / "index.html").is_file()
    assert (staged / "dentix.ico").is_file()
    assert (staged / "dentix.ico").stat().st_size > 0
    assert (staged / "LOCAL_BUILD_MANIFEST.json").is_file()
    assert not (staged / "backend" / "tests").exists()
    assert not (staged / "backend" / "ci_tests").exists()
    assert any((staged / "backend").rglob("*.pyc"))


def test_postgresql_conf_append_and_idempotent(tmp_path):
    pgdata = tmp_path / "pgdata"
    pgdata.mkdir()
    (pgdata / "postgresql.conf").write_text("# base config\n", encoding="utf-8")
    (pgdata / "pg_hba.conf").write_text("# base hba\n", encoding="utf-8")

    conf = configure_postgresql_conf(pgdata, port=54329)
    text_1 = conf.read_text(encoding="utf-8")
    assert "listen_addresses = '127.0.0.1'" in text_1
    assert "port = 54329" in text_1
    assert "fsync = on" in text_1
    assert "synchronous_commit = on" in text_1
    assert "full_page_writes = on" in text_1

    configure_postgresql_conf(pgdata, port=54329)
    assert conf.read_text(encoding="utf-8") == text_1


def test_update_manager_gates_atomic_swap_power_cut_and_rollback(tmp_path):
    install_root = tmp_path / "ProgramFiles"
    app_dir = install_root / "app"
    app_dir.mkdir(parents=True)
    (app_dir / "VERSION.txt").write_text("1.0.0", encoding="utf-8")

    data_dir = tmp_path / "ProgramData"
    (data_dir / "config").mkdir(parents=True)
    (data_dir / "pgdata").mkdir()
    (data_dir / "uploads").mkdir()
    (data_dir / "rollback").mkdir()
    (data_dir / "pgdata" / "data.bin").write_bytes(b"p" * 1000)
    (data_dir / "uploads" / "img.bin").write_bytes(b"u" * 500)

    env_file = data_dir / "config" / ".env"
    env_file.write_text("ENCRYPTION_KEY=unchanged-key-value\n", encoding="utf-8")

    # Signed license with updates_until = 2026-12-31
    priv_path = tmp_path / "k_priv"
    pub_path = tmp_path / "k_pub.b64"
    cmd_gen_keypair(priv_path, pub_path)
    priv = serialization.load_pem_private_key(priv_path.read_bytes(), password=None)
    pub_b64 = pub_path.read_text(encoding="utf-8").strip()

    inst_id = str(uuid.uuid4())
    hw = FakeHardwareFingerprintProvider("M1", "S1", "D1")
    code, _, _ = generate_request_code(installation_id=inst_id, provider=hw)
    doc = sign_license_document(
        private_key=priv,
        request_code=code,
        customer="Clinic Test",
        tier="clinic",
        license_type="perpetual",
        updates_until="2026-12-31",
    )
    lic_file = data_dir / "config" / "license.dlic"
    lic_file.write_text(json.dumps(doc), encoding="utf-8")

    # 1. Expired updates_until rejected
    with pytest.raises(UpdatePreconditionError, match="تنته|انتهت"):
        check_update_eligibility(
            lic_file,
            release_date=datetime(2027, 3, 1, tzinfo=timezone.utc),
            public_key_b64=pub_b64,
        )

    # 2. Insufficient free disk (< 3x) rejected
    with pytest.raises(UpdatePreconditionError, match="المساحة الحرة"):
        check_disk_space_for_update(data_dir, disk_usage_fn=lambda _p: SimpleNamespace(free=4000))

    # 3. Failed pre-update dump aborts cleanly without touching app/ or .env
    new_stage = tmp_path / "new_v1_1"
    new_stage.mkdir()
    (new_stage / "VERSION.txt").write_text("1.1.0", encoding="utf-8")

    with pytest.raises(UpdatePreconditionError, match="abort_dump"):
        perform_update(
            install_root=install_root,
            data_dir=data_dir,
            staged_new_app=new_stage,
            system_database_url="postgresql://sys:pw@localhost:5432/db",
            stop_service_fn=lambda: None,
            start_service_fn=lambda: None,
            run_migrations_fn=lambda: None,
            health_check_fn=lambda: True,
            release_date=datetime(2026, 6, 1, tzinfo=timezone.utc),
            public_key_b64=pub_b64,
            disk_usage_fn=lambda _p: SimpleNamespace(free=10_000_000),
            pg_dump_fn=lambda _p, _u: (_ for _ in ()).throw(UpdatePreconditionError("abort_dump")),
        )
    assert (app_dir / "VERSION.txt").read_text(encoding="utf-8") == "1.0.0"

    # 4. Failed migration gives clear rollback_last_update.cmd guidance; manual rollback restores 1.0.0
    events: list[str] = []

    def fake_dump(dump_path: Path, _url: str):
        dump_path.parent.mkdir(parents=True, exist_ok=True)
        dump_path.write_bytes(b"PGDMP-pre-update")

    with pytest.raises(UpdatePreconditionError, match="rollback_last_update.cmd"):
        perform_update(
            install_root=install_root,
            data_dir=data_dir,
            staged_new_app=new_stage,
            system_database_url="postgresql://sys:pw@localhost:5432/db",
            stop_service_fn=lambda: events.append("stop"),
            start_service_fn=lambda: events.append("start"),
            run_migrations_fn=lambda: (_ for _ in ()).throw(RuntimeError("migration error")),
            health_check_fn=lambda: True,
            release_date=datetime(2026, 6, 1, tzinfo=timezone.utc),
            public_key_b64=pub_b64,
            disk_usage_fn=lambda _p: SimpleNamespace(free=10_000_000),
            pg_dump_fn=fake_dump,
        )
    assert (app_dir / "VERSION.txt").read_text(encoding="utf-8") == "1.1.0"
    assert env_file.read_text(encoding="utf-8") == "ENCRYPTION_KEY=unchanged-key-value\n"

    restored_dbs: list[Path] = []
    rb_res = rollback_last_update(
        install_root=install_root,
        data_dir=data_dir,
        system_database_url="postgresql://sys:pw@localhost:5432/db",
        stop_service_fn=lambda: events.append("rb_stop"),
        start_service_fn=lambda: events.append("rb_start"),
        restore_db_fn=lambda dump_p, _url: restored_dbs.append(dump_p),
        health_check_fn=lambda: True,
    )
    assert rb_res["rolled_back"] is True
    assert len(restored_dbs) == 1
    assert (app_dir / "VERSION.txt").read_text(encoding="utf-8") == "1.0.0"
    assert env_file.read_text(encoding="utf-8") == "ENCRYPTION_KEY=unchanged-key-value\n"

    # 5. Power cut mid-swap recovery (`app` moved aside to `app.old`, `app.new` partial)
    crash_root = tmp_path / "CrashFiles"
    crash_root.mkdir()
    (crash_root / "app.old").mkdir()
    (crash_root / "app.old" / "VERSION.txt").write_text("1.0.0", encoding="utf-8")
    (crash_root / "app.new").mkdir()
    outcome = recover_interrupted_swap(crash_root)
    assert outcome == "restored_old_app"
    assert (crash_root / "app" / "VERSION.txt").read_text(encoding="utf-8") == "1.0.0"
    assert not (crash_root / "app.new").exists()


def test_perform_update_supports_in_place_app_new_staging(tmp_path):
    install_root = tmp_path / "ProgramFiles"
    app_dir = install_root / "app"
    app_new = install_root / "app.new"
    app_dir.mkdir(parents=True)
    app_new.mkdir(parents=True)
    (app_dir / "version.txt").write_text("1.0.0", encoding="utf-8")
    (app_new / "version.txt").write_text("1.1.0", encoding="utf-8")

    data_dir = tmp_path / "ProgramData"
    (data_dir / "config").mkdir(parents=True)
    (data_dir / "pgdata").mkdir()
    (data_dir / "uploads").mkdir()
    (data_dir / "rollback").mkdir()
    (data_dir / "pgdata" / "data.bin").write_bytes(b"p" * 512)
    (data_dir / "config" / ".env").write_text("ENCRYPTION_KEY=stable-key\n", encoding="utf-8")

    priv_path = tmp_path / "k_priv"
    pub_path = tmp_path / "k_pub.b64"
    cmd_gen_keypair(priv_path, pub_path)
    priv = serialization.load_pem_private_key(priv_path.read_bytes(), password=None)
    pub_b64 = pub_path.read_text(encoding="utf-8").strip()

    code, _, _ = generate_request_code(
        installation_id=str(uuid.uuid4()),
        provider=FakeHardwareFingerprintProvider("M1", "S1", "D1"),
    )
    doc = sign_license_document(
        private_key=priv,
        request_code=code,
        customer="Clinic Test",
        tier="clinic",
        license_type="perpetual",
        updates_until="2026-12-31",
    )
    (data_dir / "config" / "license.dlic").write_text(json.dumps(doc), encoding="utf-8")

    def fake_dump(dump_path: Path, _url: str):
        dump_path.parent.mkdir(parents=True, exist_ok=True)
        dump_path.write_bytes(b"PGDMP-pre-update")

    res = perform_update(
        install_root=install_root,
        data_dir=data_dir,
        staged_new_app=app_new,
        system_database_url="postgresql://sys:pw@localhost:5432/db",
        stop_service_fn=lambda: None,
        start_service_fn=lambda: None,
        run_migrations_fn=lambda: None,
        health_check_fn=lambda: True,
        release_date=datetime(2026, 6, 1, tzinfo=timezone.utc),
        public_key_b64=pub_b64,
        disk_usage_fn=lambda _p: SimpleNamespace(free=10_000_000),
        pg_dump_fn=fake_dump,
    )
    assert res["updated"] is True
    assert (install_root / "app" / "version.txt").read_text(encoding="utf-8") == "1.1.0"
    assert not (install_root / "app.new").exists()
    assert (data_dir / "rollback" / "prev_app" / "version.txt").read_text(encoding="utf-8") == "1.0.0"


def test_check_migration_safety_scanner(tmp_path):
    unsafe_mig = tmp_path / "001_unsafe.py"
    unsafe_mig.write_text(
        """
from alembic import op
import sqlalchemy as sa

def upgrade():
    op.drop_column("patients", "legacy_note")
    op.alter_column("patients", "nick", new_column_name="nickname")
    op.alter_column("patients", "tag", nullable=False)
""",
        encoding="utf-8",
    )
    findings = scan_migration_file(unsafe_mig, revision="001")
    assert len(findings) == 3

    safe_mig = tmp_path / "002_safe.py"
    safe_mig.write_text(
        "# LOCAL-SAFE: backfill completed in prior release\n" + unsafe_mig.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    assert scan_migration_file(safe_mig, revision="002") == []


def test_real_postgres_fresh_install_roles_and_assistant_isolation(tmp_path):
    try:
        _sudo_psql("SELECT 1;")
    except Exception as exc:
        pytest.skip(f"Local postgres superuser access unavailable: {exc}")

    pg_bin_dir = _pg_bin_dir() or ""
    suffix = uuid.uuid4().hex[:8]
    db_name = f"dentix_l6_{suffix}"
    app_role = f"dentix_l6_app_{suffix}"
    sys_role = f"dentix_l6_sys_{suffix}"

    env_file = tmp_path / "ProgramData" / "DENTIX" / "config" / ".env"
    data_dir = tmp_path / "ProgramData" / "DENTIX"
    app_dir = tmp_path / "ProgramFiles" / "DENTIX" / "app"
    env_info = provision_local_env(
        env_file,
        data_dir=data_dir,
        app_dir=app_dir,
        pg_bin_dir=Path(pg_bin_dir or "/usr/lib/postgresql/14/bin"),
        pg_port=5432,
        db_name=db_name,
        app_role=app_role,
        system_role=sys_role,
    )

    cluster_sql, db_sql = build_role_and_db_statements(
        db_name=db_name,
        app_role=app_role,
        app_password=env_info["app_password"],
        system_role=sys_role,
        system_password=env_info["system_password"],
    )
    for stmt in cluster_sql:
        _sudo_psql(stmt)
    for stmt in db_sql:
        _sudo_psql(stmt, dbname=db_name)

    sub_env = os.environ.copy()
    for var in (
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
        sub_env.pop(var, None)
    sub_env["DENTIX_ENV_FILE"] = str(env_file)
    sub_env["PYTHONPATH"] = str(REPO_ROOT)

    py_bin = str(REPO_ROOT / ".venv" / "bin" / "python")
    try:
        res_start = subprocess.run(
            [py_bin, "-m", "backend.local.startup"],
            env=sub_env,
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        assert res_start.returncode == 0, f"startup failed:\n{res_start.stdout}\n{res_start.stderr}"

        check_script = """
import asyncio
import os
from sqlalchemy import create_engine, text
from backend.database import verify_system_database_role

asyncio.run(verify_system_database_role())
eng_app = create_engine(os.environ['DATABASE_URL'])
with eng_app.connect() as conn:
    assert conn.execute(text("SELECT COUNT(*) FROM material_categories")).scalar() > 0
    try:
        conn.execute(text("SELECT COUNT(*) FROM assistant_provider_windows"))
        raise AssertionError("dentix_app unexpectedly accessed assistant_provider_windows")
    except Exception:
        pass
eng_app.dispose()
print("L6_FRESH_ROLES_OK")
"""
        res_chk = subprocess.run(
            [py_bin, "-c", check_script],
            env=sub_env,
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        assert res_chk.returncode == 0, f"role check failed:\n{res_chk.stdout}\n{res_chk.stderr}"
        assert "L6_FRESH_ROLES_OK" in res_chk.stdout
    finally:
        try:
            _sudo_psql(
                f"SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '{db_name}' AND pid <> pg_backend_pid();"
            )
            _sudo_psql(f"DROP DATABASE IF EXISTS {db_name};")
            _sudo_psql(f"DROP ROLE IF EXISTS {app_role};")
            _sudo_psql(f"DROP ROLE IF EXISTS {sys_role};")
        except Exception:
            pass


def test_service_main_aborts_on_startup_failure_and_runs_uvicorn_on_success(monkeypatch):
    import sys
    from backend.local import service_main

    uvicorn_calls: list[tuple[tuple, dict]] = []

    def spy_uvicorn(*args, **kwargs):
        uvicorn_calls.append((args, kwargs))

    subproc_cmds: list[list[str]] = []

    def fail_startup(cmd, check=False):
        subproc_cmds.append(cmd)
        return SimpleNamespace(returncode=1)

    monkeypatch.setattr(service_main.subprocess, "run", fail_startup)
    monkeypatch.setattr(service_main.uvicorn, "run", spy_uvicorn)

    assert service_main.main() == 1
    assert subproc_cmds == [[sys.executable, "-m", "backend.local.startup"]]
    assert uvicorn_calls == []

    def ok_startup(cmd, check=False):
        return SimpleNamespace(returncode=0)

    monkeypatch.setenv("LOCAL_PORT", "8091")
    monkeypatch.setattr(service_main.subprocess, "run", ok_startup)

    assert service_main.main() == 0
    assert uvicorn_calls == [
        (("backend.main:app",), {"host": "0.0.0.0", "port": 8091, "workers": 1})
    ]
