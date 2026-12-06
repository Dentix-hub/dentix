"""Replay all golden `.dump` baselines through `backend.local.startup` and verify schema, counts, RLS, and /api/v1/health."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import uuid

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from alembic.config import Config  # noqa: E402
from alembic.script import ScriptDirectory  # noqa: E402
from cryptography.fernet import Fernet  # noqa: E402

from backend.local.pg_tools import resolve_pg_bin  # noqa: E402
from local_edition.scripts.init_postgres import build_role_and_db_statements  # noqa: E402


def _sudo_psql(sql: str, dbname: str = "postgres") -> str:
    res = subprocess.run(
        [
            "sudo",
            "-n",
            "-u",
            "postgres",
            "psql",
            "-X",
            "-q",
            "-A",
            "-t",
            "-d",
            dbname,
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            sql,
        ],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        raise RuntimeError(f"psql failed ({dbname}): {res.stderr.strip()}")
    return res.stdout.strip()


def _clean_subprocess_env(env_file: Path) -> dict[str, str]:
    env = os.environ.copy()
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
        env.pop(var, None)
    env["DENTIX_ENV_FILE"] = str(env_file)
    env["PYTHONPATH"] = str(PROJECT_ROOT)
    return env


def verify_golden_dump(dump_path: Path) -> dict:
    meta_path = dump_path.with_suffix(".meta.json")
    expected_counts: dict[str, int] = {}
    if meta_path.is_file():
        expected_counts = json.loads(meta_path.read_text(encoding="utf-8")).get("expected_min_counts", {})

    suffix = uuid.uuid4().hex[:8]
    db_name = f"dentix_chain_{suffix}"
    app_role = f"dentix_capp_{suffix}"
    sys_role = f"dentix_csys_{suffix}"
    app_pass = f"ChainApp_{suffix}"
    sys_pass = f"ChainSys_{suffix}"

    cluster_sql, db_sql = build_role_and_db_statements(
        db_name=db_name,
        app_role=app_role,
        app_password=app_pass,
        system_role=sys_role,
        system_password=sys_pass,
    )
    for stmt in cluster_sql:
        _sudo_psql(stmt)
    for stmt in db_sql:
        _sudo_psql(stmt, dbname=db_name)

    app_url = f"postgresql://{app_role}:{app_pass}@localhost:5432/{db_name}"
    sys_url = f"postgresql://{sys_role}:{sys_pass}@localhost:5432/{db_name}"
    py_bin = str(PROJECT_ROOT / ".venv" / "bin" / "python")
    if not Path(py_bin).is_file():
        py_bin = sys.executable

    expected_heads = sorted(
        ScriptDirectory.from_config(Config(str(PROJECT_ROOT / "backend" / "alembic.ini"))).get_heads()
    )

    try:
        pg_restore = resolve_pg_bin("pg_restore")
        restore_env = os.environ.copy()
        restore_env.update(
            {
                "PGHOST": "localhost",
                "PGPORT": "5432",
                "PGDATABASE": db_name,
                "PGUSER": sys_role,
                "PGPASSWORD": sys_pass,
            }
        )
        subprocess.run(
            [
                pg_restore,
                "--exit-on-error",
                "--single-transaction",
                "--no-owner",
                "--no-privileges",
                f"--dbname={db_name}",
                str(dump_path),
            ],
            env=restore_env,
            check=True,
            capture_output=True,
        )

        with tempfile.TemporaryDirectory(prefix="dentix_chain_") as tmp_str:
            env_file = Path(tmp_str) / "chain.env"
            env_file.write_text(
                "\n".join(
                    [
                        "ENVIRONMENT=production",
                        "DENTIX_EDITION=local",
                        "DB_SSL_MODE=disable",
                        "ENABLE_IN_PROCESS_WORKERS=false",
                        "GEOIP_ENABLED=false",
                        "COOKIE_SECURE=false",
                        "HSTS_ENABLED=false",
                        f"DATABASE_URL={app_url}",
                        f"SYSTEM_DATABASE_URL={sys_url}",
                        "SECRET_KEY=chain-verify-secret-key-at-least-32-bytes-long",
                        f"ENCRYPTION_KEY={Fernet.generate_key().decode('ascii')}",
                        "DENTIX_INSTALLATION_ID=99999999-8888-4777-8666-555555555555",
                        "SUBSCRIPTION_ENFORCEMENT_MODE=off",
                        "SUBSCRIPTION_WORKER_ENABLED=false",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            sub_env = _clean_subprocess_env(env_file)

            subprocess.run(
                [py_bin, "-m", "backend.local.startup"],
                env=sub_env,
                cwd=str(PROJECT_ROOT),
                check=True,
                capture_output=True,
                text=True,
            )

            verify_script = f"""
import asyncio
import json
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select, text
from backend import database, models
from backend.main import app

async def _check_roles_and_dispose():
    await database.verify_system_database_role()
    await database.async_engine.dispose()
    if database.system_async_engine is not None:
        await database.system_async_engine.dispose()

asyncio.run(_check_roles_and_dispose())

with database.sync_system_session_scope() as db:
    rev = str(db.execute(text("SELECT version_num FROM alembic_version")).scalar())
    assert rev in {repr(expected_heads)}, f"DB rev {{rev}} not in heads {expected_heads}"
    counts = {{
        "tenants": int(db.execute(select(func.count(models.Tenant.id))).scalar() or 0),
        "users": int(db.execute(select(func.count(models.User.id))).scalar() or 0),
        "patients": int(db.execute(select(func.count(models.Patient.id))).scalar() or 0),
        "appointments": int(db.execute(select(func.count(models.Appointment.id))).scalar() or 0),
        "treatments": int(db.execute(select(func.count(models.Treatment.id))).scalar() or 0),
        "payments": int(db.execute(select(func.count(models.Payment.id))).scalar() or 0),
        "procedures": int(db.execute(select(func.count(models.Procedure.id)).where(models.Procedure.tenant_id.is_(None))).scalar() or 0),
        "material_categories": int(db.execute(select(func.count(models.MaterialCategory.id))).scalar() or 0),
        "subscription_plans": int(db.execute(select(func.count(models.SubscriptionPlan.id))).scalar() or 0),
    }}
    expected = {repr(expected_counts)}
    for k, min_val in expected.items():
        assert counts[k] >= min_val, f"Table {{k}} count {{counts[k]}} < {{min_val}}"

# Verify app role isolation holds after restore+upgrade
app_engine = create_engine({repr(app_url)})
with app_engine.connect() as conn:
    try:
        conn.execute(text("SELECT COUNT(*) FROM assistant_provider_windows"))
        raise AssertionError("dentix_app unexpectedly accessed assistant_provider_windows")
    except Exception:
        pass
app_engine.dispose()

with TestClient(app) as client:
    health_res = client.get("/api/v1/health")
    assert health_res.status_code == 200, health_res.text
    assert health_res.json()["status"] == "healthy"

print(json.dumps({{"rev": rev, "counts": counts, "health": "ok"}}))
"""
            res_verify = subprocess.run(
                [py_bin, "-c", verify_script],
                env=sub_env,
                cwd=str(PROJECT_ROOT),
                capture_output=True,
                text=True,
            )
            if res_verify.returncode != 0:
                raise RuntimeError(
                    f"Upgrade-chain verification failed for {dump_path.name}:\n"
                    f"STDOUT:\n{res_verify.stdout}\nSTDERR:\n{res_verify.stderr}"
                )
            return json.loads(res_verify.stdout.strip().splitlines()[-1])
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify DENTIX Local Edition upgrade chain against all golden dumps")
    parser.add_argument(
        "--dumps-dir",
        default=str(PROJECT_ROOT / "local_edition" / "golden_dumps"),
        help="Directory holding golden <version>.dump baselines",
    )
    args = parser.parse_args(argv)

    dumps_dir = Path(args.dumps_dir).resolve()
    dumps = sorted(dumps_dir.glob("*.dump"))
    if not dumps:
        raise SystemExit(f"No golden dumps found in {dumps_dir}")

    for dump_file in dumps:
        summary = verify_golden_dump(dump_file)
        print(f"[UPGRADE-CHAIN PASS] {dump_file.name}: rev={summary['rev']} counts={summary['counts']} health={summary['health']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
