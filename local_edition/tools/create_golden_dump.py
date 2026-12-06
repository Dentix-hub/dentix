"""Create a synthetic-data golden PostgreSQL custom dump for upgrade-chain regression testing."""

from __future__ import annotations

import argparse
from decimal import Decimal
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


def create_golden_dump(version: str = "v1.0.0", output_dir: Path | None = None) -> tuple[Path, Path]:
    out_dir = Path(output_dir or (PROJECT_ROOT / "local_edition" / "golden_dumps")).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    dump_path = out_dir / f"{version}.dump"
    meta_path = out_dir / f"{version}.meta.json"

    suffix = uuid.uuid4().hex[:8]
    db_name = f"dentix_golden_{suffix}"
    app_role = f"dentix_gapp_{suffix}"
    sys_role = f"dentix_gsys_{suffix}"
    app_pass = f"GoldenApp_{suffix}"
    sys_pass = f"GoldenSys_{suffix}"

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

    try:
        with tempfile.TemporaryDirectory(prefix="dentix_golden_") as tmp_str:
            env_file = Path(tmp_str) / "golden.env"
            env_file.write_text(
                "\n".join(
                    [
                        "ENVIRONMENT=production",
                        "DENTIX_EDITION=local",
                        "DB_SSL_MODE=disable",
                        f"DATABASE_URL={app_url}",
                        f"SYSTEM_DATABASE_URL={sys_url}",
                        "SECRET_KEY=golden-dump-synthetic-secret-key-at-least-32-chars",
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

            # Seed deterministic SYNTHETIC clinic records ONLY (never real patient data)
            seed_script = """
from datetime import datetime, timezone
from decimal import Decimal
import json
from sqlalchemy import func, select, text
from backend import auth, crud, database, models

with database.sync_system_session_scope() as db:
    tenant = models.Tenant(
        name="Synthetic Golden Clinic",
        subscription_status="active",
        plan="clinic",
        is_active=True,
        contact_phone="01000000000",
    )
    db.add(tenant)
    db.flush()

    owner = models.User(
        username="golden_owner",
        email="golden_owner@synthetic.local",
        full_name="Synthetic Clinic Owner",
        hashed_password=auth.get_password_hash("GoldenOwner99!"),
        role="admin",
        tenant_id=tenant.id,
        is_active=True,
    )
    doctor = models.User(
        username="golden_doctor",
        email="golden_doctor@synthetic.local",
        full_name="Synthetic Clinic Doctor",
        hashed_password=auth.get_password_hash("GoldenDoctor99!"),
        role="doctor",
        tenant_id=tenant.id,
        is_active=True,
    )
    db.add_all([owner, doctor])
    db.flush()

    p1 = models.Patient(
        name="Synthetic Patient One",
        phone="01000000001",
        age=28,
        tenant_id=tenant.id,
        assigned_doctor_id=doctor.id,
    )
    p2 = models.Patient(
        name="Synthetic Patient Two",
        phone="01000000002",
        age=35,
        tenant_id=tenant.id,
        assigned_doctor_id=doctor.id,
    )
    db.add_all([p1, p2])
    db.flush()

    now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
    appt = models.Appointment(
        patient_id=p1.id,
        doctor_id=doctor.id,
        date_time=now_naive,
        duration_minutes=30,
        status="Scheduled",
        tenant_id=tenant.id,
    )
    tr = models.Treatment(
        patient_id=p1.id,
        doctor_id=doctor.id,
        diagnosis="Synthetic Caries",
        procedure="Composite Filling",
        cost=Decimal("500.00"),
        discount=Decimal("0.00"),
        tenant_id=tenant.id,
        status="Done",
    )
    pay = models.Payment(
        patient_id=p1.id,
        doctor_id=doctor.id,
        amount=Decimal("250.00"),
        tenant_id=tenant.id,
        notes="Synthetic initial payment",
    )
    db.add_all([appt, tr, pay])
    db.add(models.SystemSetting(key="local.setup_completed", value="true", description="Synthetic setup marker"))
    db.add(models.SystemSetting(key="local.recovery_sheet_confirmed_at", value=now_naive.isoformat(), description="Synthetic recovery confirmation"))
    db.commit()

    rev = str(db.execute(text("SELECT version_num FROM alembic_version")).scalar())
    counts = {
        "tenants": int(db.execute(select(func.count(models.Tenant.id))).scalar() or 0),
        "users": int(db.execute(select(func.count(models.User.id))).scalar() or 0),
        "patients": int(db.execute(select(func.count(models.Patient.id))).scalar() or 0),
        "appointments": int(db.execute(select(func.count(models.Appointment.id))).scalar() or 0),
        "treatments": int(db.execute(select(func.count(models.Treatment.id))).scalar() or 0),
        "payments": int(db.execute(select(func.count(models.Payment.id))).scalar() or 0),
        "procedures": int(db.execute(select(func.count(models.Procedure.id)).where(models.Procedure.tenant_id.is_(None))).scalar() or 0),
        "material_categories": int(db.execute(select(func.count(models.MaterialCategory.id))).scalar() or 0),
        "subscription_plans": int(db.execute(select(func.count(models.SubscriptionPlan.id))).scalar() or 0),
    }
    print(json.dumps({"alembic_revision": rev, "counts": counts}))
"""
            res_seed = subprocess.run(
                [py_bin, "-c", seed_script],
                env=sub_env,
                cwd=str(PROJECT_ROOT),
                check=True,
                capture_output=True,
                text=True,
            )
            info_line = res_seed.stdout.strip().splitlines()[-1]
            seeded_meta = json.loads(info_line)

            pg_dump = resolve_pg_bin("pg_dump")
            pg_restore = resolve_pg_bin("pg_restore")
            dump_env = os.environ.copy()
            dump_env.update(
                {
                    "PGHOST": "localhost",
                    "PGPORT": "5432",
                    "PGDATABASE": db_name,
                    "PGUSER": sys_role,
                    "PGPASSWORD": sys_pass,
                }
            )
            subprocess.run(
                [pg_dump, "--format=custom", "--no-owner", "--no-privileges", f"--file={dump_path}"],
                env=dump_env,
                check=True,
                capture_output=True,
            )
            subprocess.run(
                [pg_restore, "--list", str(dump_path)],
                env=dump_env,
                check=True,
                capture_output=True,
            )

            meta = {
                "version": version,
                "synthetic_only": True,
                "alembic_revision": seeded_meta["alembic_revision"],
                "expected_min_counts": seeded_meta["counts"],
            }
            meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
            print(f"Created synthetic golden dump: {dump_path} (rev={meta['alembic_revision']})")
            return dump_path, meta_path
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
    parser = argparse.ArgumentParser(description="Create a synthetic golden PostgreSQL dump")
    parser.add_argument("--version", default="v1.0.0")
    args = parser.parse_args(argv)
    create_golden_dump(version=args.version)
    return 0


if __name__ == "__main__":
    sys.exit(main())
