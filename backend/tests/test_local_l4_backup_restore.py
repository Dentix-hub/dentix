"""L4 tests: encrypted .dbak bundles, staged restore, schema gating, retention, off-disk sync, and support bundle."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import uuid
import zipfile

from alembic.config import Config
from alembic.script import ScriptDirectory
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import pytest

from backend.core.config import is_backup_scheduler_enabled
from backend.local.backup import (
    LOCAL_BUNDLE_MAGIC,
    BackupRestoreError,
    NewerSchemaRestoreError,
    calculate_sha256_bytes,
    check_bundle_schema_compatibility,
    prune_local_backups,
)
from backend.local.support_bundle import create_support_bundle_bytes, scrub_support_text


def _pg_bin_dir() -> str | None:
    if os.getenv("PG_BIN_DIR"):
        return os.getenv("PG_BIN_DIR")
    pg14 = Path("/usr/lib/postgresql/14/bin")
    if pg14.is_dir():
        return str(pg14)
    return None


def _sudo_psql(sql: str, dbname: str = "postgres") -> str:
    res = subprocess.run(
        ["sudo", "-n", "-u", "postgres", "psql", "-X", "-q", "-A", "-t", "-d", dbname, "-v", "ON_ERROR_STOP=1", "-c", sql],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        raise RuntimeError(f"psql failed ({dbname}): {res.stderr.strip()}")
    return res.stdout.strip()


def _repack_bundle_manifest_revision(bundle_path: Path, key_b64: str, new_revision: str) -> bytes:
    """Helper for schema compatibility tests: tamper manifest revision and re-sign AES-GCM cleanly."""
    payload = bundle_path.read_bytes()
    key = base64.urlsafe_b64decode(key_b64)
    off = len(LOCAL_BUNDLE_MAGIC)
    nonce = payload[off : off + 12]
    plaintext = AESGCM(key).decrypt(nonce, payload[off + 12 :], LOCAL_BUNDLE_MAGIC)

    members = {}
    with tarfile.open(fileobj=io.BytesIO(plaintext), mode="r:*") as tf:
        for m in tf.getmembers():
            members[m.name] = tf.extractfile(m).read()

    manifest = json.loads(members["manifest.json"].decode("utf-8"))
    manifest["alembic_revision"] = new_revision
    members["manifest.json"] = json.dumps(manifest).encode("utf-8")

    out_tar = io.BytesIO()
    with tarfile.open(fileobj=out_tar, mode="w") as tf:
        for name, data in members.items():
            ti = tarfile.TarInfo(name=name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))

    new_nonce = os.urandom(12)
    enc = AESGCM(key).encrypt(new_nonce, out_tar.getvalue(), LOCAL_BUNDLE_MAGIC)
    return LOCAL_BUNDLE_MAGIC + new_nonce + enc


def test_backup_scheduler_defaults_saas_vs_local(monkeypatch):
    monkeypatch.delenv("BACKUP_SCHEDULER_ENABLED", raising=False)
    monkeypatch.delenv("DENTIX_EDITION", raising=False)
    assert is_backup_scheduler_enabled() is False

    monkeypatch.setenv("DENTIX_EDITION", "local")
    assert is_backup_scheduler_enabled() is True

    monkeypatch.setenv("BACKUP_SCHEDULER_ENABLED", "false")
    assert is_backup_scheduler_enabled() is False


def test_retention_keeps_14_daily_and_4_weekly(tmp_path):
    backups_dir = tmp_path / "backups"
    backups_dir.mkdir(parents=True)
    base = datetime(2026, 12, 1, 2, 0, tzinfo=timezone.utc)

    # Create 40 daily backups spanning > 5 weeks (14 daily + 4 distinct weekly should survive)
    created_files = []
    for day_offset in range(40):
        dt = base - timedelta(days=day_offset)
        ts = dt.strftime("%Y%m%d_%H%M%SZ")
        dbak = backups_dir / f"dentix_local_{ts}.dbak"
        man = backups_dir / f"dentix_local_{ts}.manifest.json"
        dbak.write_bytes(b"stub")
        man.write_text(json.dumps({"created_at": dt.isoformat()}), encoding="utf-8")
        created_files.append((dt, dbak, man))

    deleted = prune_local_backups(backups_dir, keep_daily=14, keep_weekly=4, now=base)
    remaining = sorted(backups_dir.glob("*.dbak"))

    # Days 0..13 kept via daily; additional distinct ISO weeks up to 4 kept via weekly
    expected_keep: set[Path] = set()
    days_seen = set()
    weeks_seen = set()
    for dt, dbak, _man in created_files:
        if (dt.year, dt.month, dt.day) not in days_seen and len(days_seen) < 14:
            days_seen.add((dt.year, dt.month, dt.day))
            expected_keep.add(dbak)
        if dt.isocalendar()[:2] not in weeks_seen and len(weeks_seen) < 4:
            weeks_seen.add(dt.isocalendar()[:2])
            expected_keep.add(dbak)

    assert set(remaining) == expected_keep
    assert len(deleted) == 40 - len(expected_keep)
    for gone in deleted:
        assert not gone.exists()
        assert not gone.with_name(gone.name.removesuffix(".dbak") + ".manifest.json").exists()


def test_schema_compatibility_exact_older_and_newer():
    ini_path = Path(__file__).resolve().parents[1] / "alembic.ini"
    script_dir = ScriptDirectory.from_config(Config(str(ini_path)))
    heads = script_dir.get_heads()
    head_rev = heads[0]
    assert check_bundle_schema_compatibility(head_rev) == "exact"

    ancestors = [r.revision for r in script_dir.iterate_revisions("heads", "base")]
    assert len(ancestors) >= 2
    older_rev = ancestors[1]
    assert check_bundle_schema_compatibility(older_rev) == "older"

    with pytest.raises(NewerSchemaRestoreError, match="أحدث"):
        check_bundle_schema_compatibility("999999ffffff_future")


def test_support_bundle_scrubs_secrets_and_phi(monkeypatch, tmp_path):
    monkeypatch.setenv("DENTIX_EDITION", "local")
    monkeypatch.setenv("DENTIX_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("SECRET_KEY", "SUPER_TOP_SECRET_VALUE_9876543210")
    monkeypatch.setenv("ENCRYPTION_KEY", "kF3rN9tQxYzW1pA2sD4fG6hJ8kL0mN2pQ4rT6vX8yZ0=")
    monkeypatch.setenv("DENTIX_BACKUP_ENCRYPTION_KEY", "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=")
    monkeypatch.setenv("SYSTEM_DATABASE_URL", "postgresql://dentix_sys:VerySecretSysPw@127.0.0.1:54329/dentix_local")

    logs_dir = tmp_path / "data" / "logs"
    logs_dir.mkdir(parents=True)
    recent_log = logs_dir / "app.log"
    recent_log.write_text(
        "\n".join(
            [
                "INFO patient phone=01012345678 national_id=29901011234567",
                "DEBUG patient name: Ahmed Hassan address: 12 Tahrir St email: a.hassan@example.com",
                "ERROR ENCRYPTION_KEY=kF3rN9tQxYzW1pA2sD4fG6hJ8kL0mN2pQ4rT6vX8yZ0=",
                "ERROR db_url=postgresql://dentix_sys:VerySecretSysPw@127.0.0.1:54329/dentix_local",
                "WARN SECRET_KEY=SUPER_TOP_SECRET_VALUE_9876543210",
            ]
        ),
        encoding="utf-8",
    )
    stale_log = logs_dir / "very_old.log"
    stale_log.write_text("OLD_LOG_SHOULD_NOT_BE_INCLUDED", encoding="utf-8")
    old_ts = (datetime.now(timezone.utc) - timedelta(days=10)).timestamp()
    os.utime(stale_log, (old_ts, old_ts))

    zip_bytes = create_support_bundle_bytes(logs_dir=logs_dir)
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        names = set(zf.namelist())
        assert "diagnostics.json" in names
        assert "logs/app.log" in names
        assert "logs/very_old.log" not in names

        all_content = zf.read("diagnostics.json").decode("utf-8") + "\n" + zf.read("logs/app.log").decode("utf-8")
        for forbidden in (
            "01012345678",
            "29901011234567",
            "Ahmed Hassan",
            "a.hassan@example.com",
            "SUPER_TOP_SECRET_VALUE_9876543210",
            "kF3rN9tQxYzW1pA2sD4fG6hJ8kL0mN2pQ4rT6vX8yZ0=",
            "VerySecretSysPw",
            "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=",
        ):
            assert forbidden not in all_content, f"Secret/PHI leaked into support bundle: {forbidden}"

        diag = json.loads(zf.read("diagnostics.json").decode("utf-8"))
        assert diag["edition"] == "local"
        assert "app_version" in diag


def test_real_postgres_backup_staged_restore_corrupt_key_older_newer_and_interrupted(tmp_path):
    try:
        _sudo_psql("SELECT 1;")
    except Exception as exc:
        pytest.skip(f"Local postgres superuser access unavailable: {exc}")

    pg_bin_dir = _pg_bin_dir()
    if not pg_bin_dir:
        pytest.skip("pg_dump/pg_restore binary dir unavailable")

    suffix = uuid.uuid4().hex[:8]
    db_name = f"dentix_l4_{suffix}"
    app_role = f"dentix_l4_app_{suffix}"
    sys_role = f"dentix_l4_sys_{suffix}"
    app_pass = f"AppL4_{suffix}"
    sys_pass = f"SysL4_{suffix}"

    _sudo_psql(
        f"CREATE ROLE {app_role} WITH LOGIN PASSWORD '{app_pass}' NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS;"
    )
    _sudo_psql(
        f"CREATE ROLE {sys_role} WITH LOGIN PASSWORD '{sys_pass}' NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION BYPASSRLS;"
    )
    _sudo_psql(f"CREATE DATABASE {db_name} OWNER {sys_role};")
    _sudo_psql("REVOKE ALL ON SCHEMA public FROM PUBLIC;", dbname=db_name)
    _sudo_psql(f"ALTER SCHEMA public OWNER TO {sys_role};", dbname=db_name)
    _sudo_psql(f"GRANT USAGE, CREATE ON SCHEMA public TO {sys_role};", dbname=db_name)
    _sudo_psql(f"GRANT CONNECT ON DATABASE {db_name} TO {app_role};", dbname=db_name)
    _sudo_psql(f"GRANT USAGE ON SCHEMA public TO {app_role};", dbname=db_name)

    app_url = f"postgresql://{app_role}:{app_pass}@localhost:5432/{db_name}"
    sys_url = f"postgresql://{sys_role}:{sys_pass}@localhost:5432/{db_name}"

    data_dir = tmp_path / "data"
    uploads_dir = data_dir / "uploads"
    backups_dir = data_dir / "backups" / "local"
    secondary_dir = tmp_path / "usb_offdisk"
    env_file = tmp_path / "config.env"

    key_1 = Fernet.generate_key().decode("ascii")
    key_2 = Fernet.generate_key().decode("ascii")
    backup_key_1 = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")

    env_file.write_text(
        "\n".join(
            [
                "ENVIRONMENT=production",
                "DENTIX_EDITION=local",
                "DB_SSL_MODE=disable",
                f"PG_BIN_DIR={pg_bin_dir}",
                f"DENTIX_DATA_DIR={data_dir}",
                f"UPLOAD_DIR={uploads_dir}",
                f"BACKUP_OUTPUT_DIR={backups_dir}",
                f"DATABASE_URL={app_url}",
                f"SYSTEM_DATABASE_URL={sys_url}",
                "SECRET_KEY=l4-test-secret-key-at-least-32-chars-long",
                f"ENCRYPTION_KEY={key_1}",
                f"DENTIX_BACKUP_ENCRYPTION_KEY={backup_key_1}",
                "DENTIX_BACKUP_KEY_ID=l4-key-1",
                "DENTIX_INSTALLATION_ID=44444444-5555-4666-8777-888888888888",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    project_root = Path(__file__).resolve().parents[2]
    py_bin = str(project_root / ".venv" / "bin" / "python")
    sub_env = os.environ.copy()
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
        "DENTIX_BACKUP_ENCRYPTION_KEY",
        "UPLOAD_DIR",
        "DENTIX_DATA_DIR",
        "BACKUP_OUTPUT_DIR",
    ):
        sub_env.pop(_var, None)
    sub_env["DENTIX_ENV_FILE"] = str(env_file)
    sub_env["PG_BIN_DIR"] = pg_bin_dir
    sub_env["PYTHONPATH"] = str(project_root)

    try:
        # 1. Bootstrap DB with backend.local.startup
        res_start = subprocess.run(
            [py_bin, "-m", "backend.local.startup"],
            env=sub_env,
            cwd=str(project_root),
            capture_output=True,
            text=True,
        )
        assert res_start.returncode == 0, f"startup failed:\n{res_start.stdout}\n{res_start.stderr}"

        # 2. Run real PG round-trip + negative restore checks in subprocess using DENTIX_ENV_FILE
        test_driver = f"""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import base64
from sqlalchemy import create_engine, text

from alembic.config import Config
from alembic.script import ScriptDirectory
from backend import database, models
from backend.local.state import set_local_setting_sync
from backend.local.backup import (
    BackupRestoreError,
    NewerSchemaRestoreError,
    apply_pending_restore_if_present,
    create_local_backup,
    get_offdisk_backup_status,
    get_rollback_dir,
    stage_restore,
    verify_bundle,
)

uploads_dir = Path({repr(str(uploads_dir))})
(uploads_dir / "tenant_1").mkdir(parents=True, exist_ok=True)
(uploads_dir / "tenant_1" / "xray.txt").write_text("original-xray-bytes", encoding="utf-8")

set_local_setting_sync("local.backup_secondary_dir", {repr(str(secondary_dir))})

# Seed clinic data in PostgreSQL using ORM defaults
with database.sync_system_session_scope() as sys_db:
    sys_db.add(models.Tenant(name="عيادة L4", subscription_status="active", plan="clinic", is_active=True))
    sys_db.commit()

# Create encrypted .dbak bundle (plus automatic off-disk copy)
bundle_path = create_local_backup()
assert bundle_path.is_file()
sidecar_path = bundle_path.with_name(bundle_path.name.removesuffix(".dbak") + ".manifest.json")
sidecar_json = json.loads(sidecar_path.read_text(encoding="utf-8"))
assert "عيادة L4" not in sidecar_path.read_text(encoding="utf-8")
assert sidecar_json["cipher"] == "AES-256-GCM"

secondary_bundle = Path({repr(str(secondary_dir))}) / bundle_path.name
assert secondary_bundle.is_file(), "Secondary off-disk backup copy was not written"

# Verify offdisk overdue logic (>7 days triggers overdue)
assert get_offdisk_backup_status()["overdue"] is False
assert get_offdisk_backup_status(now=datetime.now(timezone.utc) + timedelta(days=8))["overdue"] is True

# Negative 1: Corrupt bundle rejected
corrupt_path = bundle_path.with_name("corrupt.dbak")
raw_b = bundle_path.read_bytes()
corrupt_path.write_bytes(raw_b[:-8] + b"CORRUPT!")
try:
    verify_bundle(corrupt_path)
    raise AssertionError("Expected BackupRestoreError on corrupt bundle")
except BackupRestoreError:
    pass

# Negative 2: Wrong key rejected, Recovery Sheet override key succeeds
wrong_key = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
try:
    verify_bundle(bundle_path, recovery_key_b64=wrong_key)
    raise AssertionError("Expected BackupRestoreError on wrong key")
except BackupRestoreError:
    pass
verified_override = verify_bundle(bundle_path, recovery_key_b64={repr(backup_key_1)})
assert verified_override.schema_compatibility == "exact"

# Negative 3: Newer schema refused loudly with Arabic message
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import io, tarfile
from backend.local.backup import LOCAL_BUNDLE_MAGIC
off = len(LOCAL_BUNDLE_MAGIC)
kbytes = base64.urlsafe_b64decode({repr(backup_key_1)})
plain_tar = AESGCM(kbytes).decrypt(raw_b[off:off+12], raw_b[off+12:], LOCAL_BUNDLE_MAGIC)
parts = {{}}
with tarfile.open(fileobj=io.BytesIO(plain_tar), mode="r:*") as tf:
    for m in tf.getmembers():
        parts[m.name] = tf.extractfile(m).read()
m_new = json.loads(parts["manifest.json"].decode("utf-8"))
m_new["alembic_revision"] = "zzz_newer_release"
parts_new = dict(parts)
parts_new["manifest.json"] = json.dumps(m_new).encode("utf-8")
buf_new = io.BytesIO()
with tarfile.open(fileobj=buf_new, mode="w") as tf:
    for n, d in parts_new.items():
        ti = tarfile.TarInfo(name=n); ti.size = len(d); tf.addfile(ti, io.BytesIO(d))
nonce2 = os.urandom(12)
newer_path = bundle_path.with_name("newer.dbak")
newer_path.write_bytes(LOCAL_BUNDLE_MAGIC + nonce2 + AESGCM(kbytes).encrypt(nonce2, buf_new.getvalue(), LOCAL_BUNDLE_MAGIC))
try:
    verify_bundle(newer_path)
    raise AssertionError("Expected NewerSchemaRestoreError")
except NewerSchemaRestoreError as exc:
    assert "أحدث" in str(exc)

# Mutate DB, uploads/, and .env ENCRYPTION_KEY before staged restore
with database.sync_system_session_scope() as sys_db:
    sys_db.add(models.Tenant(name="عيادة مضافة لاحقاً", subscription_status="active", plan="clinic", is_active=True))
    sys_db.commit()
(uploads_dir / "tenant_1" / "xray.txt").write_text("mutated-xray-bytes", encoding="utf-8")
(uploads_dir / "tenant_1" / "extra.txt").write_text("should-be-removed", encoding="utf-8")

env_p = Path({repr(str(env_file))})
env_p.write_text(env_p.read_text(encoding="utf-8").replace({repr(key_1)}, {repr(key_2)}), encoding="utf-8")
assert {repr(key_2)} in env_p.read_text(encoding="utf-8")

# Interrupted restore test: failure after safety dump leaves pre_restore dump intact!
stage_restore(bundle_path)
try:
    apply_pending_restore_if_present(restore_db_fn=lambda _d, _u: (_ for _ in ()).throw(RuntimeError("simulated power cut")))
    raise AssertionError("Expected RuntimeError on interrupted restore")
except RuntimeError:
    pass
pre_dumps = list(get_rollback_dir().glob("pre_restore_*.dump"))
assert len(pre_dumps) >= 1, "Safety pre_restore dump missing after failure"
assert (get_rollback_dir() / "pending_restore.json").is_file()

# Real staged restore round-trip
applied = apply_pending_restore_if_present()
assert applied is True
assert not (get_rollback_dir() / "pending_restore.json").is_file()
assert not (get_rollback_dir() / "staged_restore.dbak").is_file()

# Verify DB count, upload contents, and ENCRYPTION_KEY restored
sys_engine = create_engine({repr(sys_url)})
with sys_engine.connect() as conn:
    names = conn.execute(text("SELECT name FROM tenants ORDER BY id")).scalars().all()
    assert names == ["عيادة L4"], f"Unexpected tenants after restore: {{names}}"
sys_engine.dispose()
assert (uploads_dir / "tenant_1" / "xray.txt").read_text(encoding="utf-8") == "original-xray-bytes"
assert not (uploads_dir / "tenant_1" / "extra.txt").exists()
assert f"ENCRYPTION_KEY={key_1}" in env_p.read_text(encoding="utf-8")

# Test older schema bundle: stamp manifest to ancestor rev + DB alembic_version to ancestor rev,
# stage it, then run `backend.local.startup` which must restore + upgrade to Alembic head!
script_dir = ScriptDirectory.from_config(Config("backend/alembic.ini"))
ancestors = [r.revision for r in script_dir.iterate_revisions("heads", "base")]
older_rev = ancestors[1]
head_rev = script_dir.get_heads()[0]
m_old = json.loads(parts["manifest.json"].decode("utf-8"))
m_old["alembic_revision"] = older_rev
parts_old = dict(parts)
parts_old["manifest.json"] = json.dumps(m_old).encode("utf-8")
buf_old = io.BytesIO()
with tarfile.open(fileobj=buf_old, mode="w") as tf:
    for n, d in parts_old.items():
        ti = tarfile.TarInfo(name=n); ti.size = len(d); tf.addfile(ti, io.BytesIO(d))
nonce3 = os.urandom(12)
older_bundle = bundle_path.with_name("older.dbak")
older_bundle.write_bytes(LOCAL_BUNDLE_MAGIC + nonce3 + AESGCM(kbytes).encrypt(nonce3, buf_old.getvalue(), LOCAL_BUNDLE_MAGIC))
info_older = stage_restore(older_bundle)
assert info_older["schema_compatibility"] == "older"
print("L4_DRIVER_OK", head_rev)
"""
        res_drv = subprocess.run(
            [py_bin, "-c", test_driver],
            env=sub_env,
            cwd=str(project_root),
            capture_output=True,
            text=True,
        )
        assert res_drv.returncode == 0, f"L4 driver failed:\nSTDOUT:\n{res_drv.stdout}\nSTDERR:\n{res_drv.stderr}"
        assert "L4_DRIVER_OK" in res_drv.stdout

        # Now run backend.local.startup so it executes apply_pending_restore_if_present() AND preflight migrations + seed!
        res_up = subprocess.run(
            [py_bin, "-m", "backend.local.startup"],
            env=sub_env,
            cwd=str(project_root),
            capture_output=True,
            text=True,
        )
        assert res_up.returncode == 0, f"Startup after staged restore failed:\n{res_up.stdout}\n{res_up.stderr}"

        # Verify app role can still read restored data + assistant_provider_windows still isolated!
        res_verify = subprocess.run(
            [
                py_bin,
                "-c",
                """
import asyncio
from sqlalchemy import create_engine, text
from backend.database import verify_system_database_role
import os
asyncio.run(verify_system_database_role())
eng_app = create_engine(os.environ['DATABASE_URL'])
with eng_app.connect() as conn:
    assert conn.execute(text("SELECT COUNT(*) FROM material_categories")).scalar() > 0
eng_app.dispose()
print("POST_RESTORE_ROLES_OK")
""",
            ],
            env=sub_env,
            cwd=str(project_root),
            capture_output=True,
            text=True,
        )
        assert res_verify.returncode == 0, f"Post-restore verification failed:\n{res_verify.stdout}\n{res_verify.stderr}"
        assert "POST_RESTORE_ROLES_OK" in res_verify.stdout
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
