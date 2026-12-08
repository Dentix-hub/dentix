"""End-to-end Cloud -> Local `.dmig` migration tests (real PG14 + cross-key re-encryption + HTTP API)."""

from __future__ import annotations

import base64
from decimal import Decimal
import json
import os
from pathlib import Path
import subprocess
import uuid

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
import pytest

from backend import auth, models
from backend.core.permissions import Permission
from backend.database import Base
from backend.services.local_migration_bundle import (
    MIGRATION_TABLES,
    MigrationBundleError,
    pack_migration_bundle,
)


def _pg_bin_dir() -> str | None:
    if os.getenv("PG_BIN_DIR"):
        return os.getenv("PG_BIN_DIR")
    pg14 = Path("/usr/lib/postgresql/14/bin")
    if pg14.is_dir():
        return str(pg14)
    return None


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


def _create_isolated_pg_db(prefix: str, suffix: str) -> tuple[str, str, str, str, str]:
    db_name = f"dentix_{prefix}_{suffix}"
    app_role = f"dentix_{prefix}_app_{suffix}"
    sys_role = f"dentix_{prefix}_sys_{suffix}"
    app_pass = f"App_{prefix}_{suffix}"
    sys_pass = f"Sys_{prefix}_{suffix}"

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
    return db_name, app_role, sys_role, app_url, sys_url


def _drop_isolated_pg_db(db_name: str, app_role: str, sys_role: str) -> None:
    try:
        _sudo_psql(
            f"SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '{db_name}' AND pid <> pg_backend_pid();"
        )
        _sudo_psql(f"DROP DATABASE IF EXISTS {db_name};")
        _sudo_psql(f"DROP ROLE IF EXISTS {app_role};")
        _sudo_psql(f"DROP ROLE IF EXISTS {sys_role};")
    except Exception:
        pass


def test_real_postgres_cloud_to_local_migration_e2e_reencrypts_and_resets_sequences(tmp_path):
    try:
        _sudo_psql("SELECT 1;")
    except Exception as exc:
        pytest.skip(f"Local postgres superuser access unavailable: {exc}")

    pg_bin_dir = _pg_bin_dir()
    if not pg_bin_dir:
        pytest.skip("pg_dump/pg_restore binary dir unavailable")

    suffix = uuid.uuid4().hex[:8]
    src_db, src_app, src_sys, src_app_url, src_sys_url = _create_isolated_pg_db("msrc", suffix)
    dst_db, dst_app, dst_sys, dst_app_url, dst_sys_url = _create_isolated_pg_db("mdst", suffix)

    cloud_enc_key = Fernet.generate_key().decode("ascii")
    local_enc_key = Fernet.generate_key().decode("ascii")
    local_bak_key = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")

    project_root = Path(__file__).resolve().parents[2]
    py_bin = str(project_root / ".venv" / "bin" / "python")

    cloud_env_file = tmp_path / "cloud.env"
    cloud_uploads = tmp_path / "cloud_uploads"
    cloud_env_file.write_text(
        "\n".join(
            [
                "ENVIRONMENT=production",
                "DB_SSL_MODE=disable",
                f"PG_BIN_DIR={pg_bin_dir}",
                f"UPLOAD_DIR={cloud_uploads}",
                f"DATABASE_URL={src_app_url}",
                f"SYSTEM_DATABASE_URL={src_sys_url}",
                f"MIGRATION_DATABASE_URL={src_sys_url}",
                "SECRET_KEY=cloud-mig-test-secret-key-at-least-32-chars",
                f"ENCRYPTION_KEY={cloud_enc_key}",
                "DENTIX_INSTALLATION_ID=cloud-inst-e2e",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    local_data = tmp_path / "local_data"
    local_uploads = local_data / "uploads"
    local_backups = local_data / "backups" / "local"
    local_env_file = tmp_path / "local.env"
    local_env_file.write_text(
        "\n".join(
            [
                "ENVIRONMENT=production",
                "DENTIX_EDITION=local",
                "DB_SSL_MODE=disable",
                f"PG_BIN_DIR={pg_bin_dir}",
                f"DENTIX_DATA_DIR={local_data}",
                f"UPLOAD_DIR={local_uploads}",
                f"BACKUP_OUTPUT_DIR={local_backups}",
                f"DATABASE_URL={dst_app_url}",
                f"SYSTEM_DATABASE_URL={dst_sys_url}",
                "SECRET_KEY=local-mig-test-secret-key-at-least-32-chars",
                f"ENCRYPTION_KEY={local_enc_key}",
                f"DENTIX_BACKUP_ENCRYPTION_KEY={local_bak_key}",
                "DENTIX_BACKUP_KEY_ID=local-mig-key",
                "DENTIX_INSTALLATION_ID=77777777-8888-4999-8aaa-bbbbbbbbbbbb",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    base_sub_env = os.environ.copy()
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
        "DENTIX_BACKUP_ENCRYPTION_KEY",
        "UPLOAD_DIR",
        "DENTIX_DATA_DIR",
        "BACKUP_OUTPUT_DIR",
    ):
        base_sub_env.pop(var, None)
    base_sub_env["PG_BIN_DIR"] = pg_bin_dir
    base_sub_env["PYTHONPATH"] = str(project_root)

    bundle_file = tmp_path / "exported.dmig"
    key_file = tmp_path / "transfer.key"

    try:
        # 1. Initialize Cloud PostgreSQL schema and seed Tenant 10 + Tenant 20 + super_admin
        cloud_env = {**base_sub_env, "DENTIX_ENV_FILE": str(cloud_env_file)}
        res_cloud_mig = subprocess.run(
            [py_bin, "-m", "backend.local.startup"],
            env={**cloud_env, "DENTIX_EDITION": "local", "DENTIX_DATA_DIR": str(tmp_path / "cloud_boot")},
            cwd=str(project_root),
            capture_output=True,
            text=True,
        )
        # startup in local mode creates app tables & grants app_role! Or run preflight_migrations directly.
        assert res_cloud_mig.returncode == 0, f"cloud schema init failed:\n{res_cloud_mig.stdout}\n{res_cloud_mig.stderr}"

        cloud_seed_script = f"""
import asyncio
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
from pathlib import Path
from backend import auth, models
from backend.database import AsyncSessionLocal, RlsContext, system_session_scope
from backend.services.local_migration_export import export_tenant_for_local

async def run():
    async with system_session_scope() as sys_db:
        sa_user = models.User(
            username="saas_super",
            email="super@dentix.local",
            hashed_password=auth.get_password_hash("SuperPass99!"),
            role="super_admin",
            tenant_id=None,
            is_active=True,
        )
        t_other = models.Tenant(name="عيادة تانية معزولة", is_active=True)
        t_target = models.Tenant(
            name="عيادة النور المهاجرة",
            contact_phone="01012345678",
            google_refresh_token="secret-google-refresh",
            google_image_folder_id="fld-10",
            is_active=True,
        )
        # Ensure target tenant has id > 1 cleanly so tenant_id=1 remapping is proven end-to-end!
        sys_db.add_all([sa_user, t_other, t_target])
        await sys_db.commit()
        await sys_db.refresh(t_other)
        await sys_db.refresh(t_target)
        assert t_target.id > 1
        target_id = t_target.id
        other_id = t_other.id

    # Populate Tenant B (must never leak!)
    async with AsyncSessionLocal(context=RlsContext(tenant_id=other_id)) as db_b:
        db_b.add(models.Patient(name="مريض معزول", phone="01999999999", tenant_id=other_id))
        await db_b.commit()

    # Populate Target Tenant (clinical + finance + adjustment + inventory + labs + attachments)
    async with AsyncSessionLocal(context=RlsContext(tenant_id=target_id)) as db_a:
        owner = models.User(
            username="noor_owner",
            full_name="د. منير سالم",
            email="noor@clinic.local",
            hashed_password=auth.get_password_hash("CloudClinicPass!1"),
            role="admin",
            tenant_id=target_id,
            is_active=True,
        )
        patient = models.Patient(
            name="أحمد محمود علي",
            phone="01055556666",
            medical_history="حساسية بنسلين",
            notes="مريض VIP",
            tenant_id=target_id,
        )
        proc = models.Procedure(
            name="حشو عصب",
            code="ENDO-01",
            category="endodontic",
            price=Decimal("2500.00"),
            tenant_id=target_id,
        )
        lab = models.Laboratory(name="معمل دلتا", tenant_id=target_id)
        db_a.add_all([owner, patient, proc, lab])
        await db_a.flush()

        tr = models.Treatment(
            patient_id=patient.id,
            doctor_id=owner.id,
            tooth_number=16,
            diagnosis="Pulpitis",
            procedure="حشو عصب",
            cost=Decimal("2500.00"),
            discount=Decimal("0.00"),
            tenant_id=target_id,
        )
        pay = models.Payment(
            patient_id=patient.id,
            doctor_id=owner.id,
            amount=Decimal("1000.00"),
            notes="دفعة أولى",
            tenant_id=target_id,
        )
        adj = models.PatientAccountAdjustment(
            patient_id=patient.id,
            adjustment_type="general_discount",
            amount=Decimal("200.00"),
            created_by_user_id=owner.id,
            notes="خصم انتقال",
            tenant_id=target_id,
        )
        local_img = b"\\xff\\xd8\\xff\\xe0PG_LOCAL_XRAY"
        up_dir = Path({repr(str(cloud_uploads))}) / f"tenant_{{target_id}}"
        up_dir.mkdir(parents=True, exist_ok=True)
        (up_dir / "pano.jpg").write_bytes(local_img)

        att = models.Attachment(
            tenant_id=target_id,
            patient_id=patient.id,
            filename="pano.jpg",
            file_path=f"tenant_{{target_id}}/pano.jpg",
            file_type="image/jpeg",
            storage_provider="legacy",
        )
        db_a.add_all([tr, pay, adj, att])
        await db_a.commit()

    async with AsyncSessionLocal(context=RlsContext(tenant_id=target_id)) as export_db:
        bundle_bytes, transfer_key, summary = await export_tenant_for_local(export_db, target_id)

    assert summary["counts"]["patients"] == 1
    assert summary["counts"]["patient_account_adjustments"] == 1
    assert summary["attachments_summary"]["downloaded"] == 1
    Path({repr(str(bundle_file))}).write_bytes(bundle_bytes)
    Path({repr(str(key_file))}).write_text(transfer_key, encoding="utf-8")
    print("CLOUD_EXPORT_OK", target_id)

asyncio.run(run())
"""
        res_export = subprocess.run(
            [py_bin, "-c", cloud_seed_script],
            env=cloud_env,
            cwd=str(project_root),
            capture_output=True,
            text=True,
        )
        assert res_export.returncode == 0, f"cloud export failed:\n{res_export.stdout}\n{res_export.stderr}"
        assert "CLOUD_EXPORT_OK" in res_export.stdout

        # 2. Initialize Local DB via startup (different DB + different ENCRYPTION_KEY!) and import
        local_env = {**base_sub_env, "DENTIX_ENV_FILE": str(local_env_file)}
        res_local_boot = subprocess.run(
            [py_bin, "-m", "backend.local.startup"],
            env=local_env,
            cwd=str(project_root),
            capture_output=True,
            text=True,
        )
        assert res_local_boot.returncode == 0, f"local boot failed:\n{res_local_boot.stdout}\n{res_local_boot.stderr}"

        local_import_script = f"""
import asyncio
from decimal import Decimal
import os
from pathlib import Path
from cryptography.fernet import Fernet, InvalidToken
import pytest
from sqlalchemy import create_engine, select, text
from backend import auth, models
from backend.database import AsyncSessionLocal, RlsContext
from backend.local.migration_import import (
    import_local_migration_bundle,
    preview_local_migration_bundle,
)
from backend.services.local_migration_bundle import MigrationBundleError

bundle_bytes = Path({repr(str(bundle_file))}).read_bytes()
transfer_key = Path({repr(str(key_file))}).read_text(encoding="utf-8").strip()

# Wrong transfer key rejected before any DB changes
with pytest.raises(MigrationBundleError):
    preview_local_migration_bundle(bundle_bytes, "invalid-key")

preview = preview_local_migration_bundle(bundle_bytes, transfer_key)
assert preview["clinic_name"] == "عيادة النور المهاجرة"
assert preview["schema_compatibility"] == "exact"
assert preview["counts"]["patients"] == 1
assert preview["attachments_summary"]["downloaded"] == 1

result = import_local_migration_bundle(bundle_bytes, transfer_key)
assert result["clinic_name"] == "عيادة النور المهاجرة"
assert result["counts"]["patients"] == 1
assert result["attachments_restored"] == 1

# Verify raw encrypted DB columns use LOCAL ENCRYPTION_KEY (and fail under CLOUD key!)
eng = create_engine(os.environ["SYSTEM_DATABASE_URL"])
with eng.connect() as conn:
    raw_phone = conn.execute(text("SELECT phone, tenant_id, id FROM patients")).one()
    assert raw_phone.tenant_id == 1
    assert raw_phone.phone.startswith("gAAAA")
    assert Fernet(os.environ["ENCRYPTION_KEY"].encode("ascii")).decrypt(raw_phone.phone.encode("ascii")).decode("utf-8") == "01055556666"
    with pytest.raises(InvalidToken):
        Fernet({repr(cloud_enc_key)}.encode("ascii")).decrypt(raw_phone.phone.encode("ascii"))

    assert conn.execute(text("SELECT COUNT(*) FROM users WHERE role = 'super_admin'")).scalar() == 0
    assert conn.execute(text("SELECT value FROM system_settings WHERE key = 'local.setup_completed'")).scalar() == "true"
    imported_patient_id = int(raw_phone.id)
eng.dispose()

# Verify Local NOBYPASSRLS role + decrypted ORM + imported password + sequence reset!
async def verify_app_role():
    async with AsyncSessionLocal(context=RlsContext(tenant_id=1)) as app_db:
        patients = (await app_db.execute(select(models.Patient))).scalars().all()
        assert len(patients) == 1
        assert patients[0].name == "أحمد محمود علي"
        assert patients[0].phone == "01055556666"
        assert patients[0].medical_history == "حساسية بنسلين"

        owner = (await app_db.execute(select(models.User).where(models.User.username == "noor_owner"))).scalar_one()
        assert auth.verify_password("CloudClinicPass!1", owner.hashed_password)

        adjs = (await app_db.execute(select(models.PatientAccountAdjustment))).scalars().all()
        assert len(adjs) == 1
        assert adjs[0].amount == Decimal("200.00")

        att = (await app_db.execute(select(models.Attachment))).scalar_one()
        assert att.storage_provider == "legacy"
        assert att.file_path.startswith("tenant_1/")
        disk_file = Path({repr(str(local_uploads))}) / att.file_path
        assert disk_file.is_file()
        assert b"PG_LOCAL_XRAY" in disk_file.read_bytes()

        # Proof PostgreSQL serial sequences were reset: inserting a new Patient gets next ID cleanly
        new_p = models.Patient(name="مريض جديد بعد النقل", phone="01000001111", tenant_id=1)
        app_db.add(new_p)
        await app_db.commit()
        await app_db.refresh(new_p)
        assert new_p.id > imported_patient_id

asyncio.run(verify_app_role())
print("LOCAL_IMPORT_PG14_OK")
"""
        res_import = subprocess.run(
            [py_bin, "-c", local_import_script],
            env=local_env,
            cwd=str(project_root),
            capture_output=True,
            text=True,
        )
        assert res_import.returncode == 0, f"local import failed:\n{res_import.stdout}\n{res_import.stderr}"
        assert "LOCAL_IMPORT_PG14_OK" in res_import.stdout
    finally:
        _drop_isolated_pg_db(src_db, src_sys, src_app)
        _drop_isolated_pg_db(dst_db, dst_app, dst_sys)


def test_local_migration_http_endpoints_and_guards(
    client, db_session, test_tenant, admin_user, admin_headers, auth_headers, tmp_path, monkeypatch
):
    from sqlalchemy import create_engine
    import backend.local.migration_import as mig_mod
    import backend.main as main_module
    from backend.local.routers import migration as local_migration_router

    target_db = tmp_path / "http_mig_target.db"
    sync_url = f"sqlite:///{target_db}"
    eng = create_engine(sync_url)
    Base.metadata.create_all(eng)
    eng.dispose()

    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("DATABASE_URL", sync_url)
    monkeypatch.setenv("SYSTEM_DATABASE_URL", sync_url)
    monkeypatch.setattr(mig_mod, "create_local_backup", lambda *a, **kw: tmp_path / "bak.dbak")

    # Mount router temporarily on test app if pytest imported app without DENTIX_EDITION=local
    orig_routes = list(main_module.app.router.routes)
    mounted = any(getattr(r, "path", "").endswith("/local/migrations/preview") for r in orig_routes)
    if not mounted:
        main_module.app.include_router(local_migration_router.router, prefix="/api/v1")

    try:
        # Build a synthetic minimal valid .dmig bundle
        tables = {name: [] for name in MIGRATION_TABLES}
        tables["tenants"] = [{"id": 12, "name": "عيادة الـ HTTP", "is_active": True}]
        tables["users"] = [
            {
                "id": 3,
                "username": "http_owner",
                "hashed_password": auth.get_password_hash("NewPass123!"),
                "role": "admin",
                "tenant_id": 12,
                "is_active": True,
                "is_deleted": False,
            }
        ]
        tables["patients"] = [{"id": 5, "name": "مريض الاختبار", "phone": "01022223333", "tenant_id": 12}]

        transfer_key = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
        bundle_bytes = pack_migration_bundle(
            database_payload={"tables": tables, "attachment_manifest": {}, "branding_manifest": {}},
            files={},
            header_meta={
                "alembic_revision": "unknown",
                "created_at": "2026-12-08T13:00:00Z",
                "source_tenant_id": 12,
                "clinic_name": "عيادة الـ HTTP",
                "counts": {"patients": 1, "users": 1},
                "attachments_summary": {"total": 0, "downloaded": 0, "missing": 0, "skipped": 0},
                "warnings": [],
            },
            transfer_key_b64=transfer_key,
        )

        assert (
            client.post(
                "/api/v1/local/migrations/preview",
                files={"file": ("mig.dmig", bundle_bytes, "application/octet-stream")},
                data={"transfer_key": transfer_key},
                headers=auth_headers,
            ).status_code
            == 403
        )

        assert (
            client.post(
                "/api/v1/local/migrations/preview",
                files={"file": ("mig.dmig", bundle_bytes, "application/octet-stream")},
                data={"transfer_key": "wrong"},
                headers=admin_headers,
            ).status_code
            == 400
        )

        prev = client.post(
            "/api/v1/local/migrations/preview",
            files={"file": ("mig.dmig", bundle_bytes, "application/octet-stream")},
            data={"transfer_key": transfer_key},
            headers=admin_headers,
        )
        assert prev.status_code == 200, prev.text
        assert prev.json()["data"]["clinic_name"] == "عيادة الـ HTTP"

        assert (
            client.post(
                "/api/v1/local/migrations/import",
                files={"file": ("mig.dmig", bundle_bytes, "application/octet-stream")},
                data={"transfer_key": transfer_key, "password": "wrong", "confirm_text": "استيراد"},
                headers=admin_headers,
            ).status_code
            == 403
        )

        assert (
            client.post(
                "/api/v1/local/migrations/import",
                files={"file": ("mig.dmig", bundle_bytes, "application/octet-stream")},
                data={"transfer_key": transfer_key, "password": "adminpass123", "confirm_text": "NOPE"},
                headers=admin_headers,
            ).status_code
            == 400
        )

        imp = client.post(
            "/api/v1/local/migrations/import",
            files={"file": ("mig.dmig", bundle_bytes, "application/octet-stream")},
            data={
                "transfer_key": transfer_key,
                "password": "adminpass123",
                "confirm_text": "استيراد",
                "preserve_local_admin": "false",
            },
            headers=admin_headers,
        )
        assert imp.status_code == 200, imp.text
        assert imp.json()["data"]["relogin_required"] is True
        assert imp.json()["data"]["preserved_local_admin"] is False
        assert Permission.SYSTEM_CONFIG is not None
    finally:
        if not mounted:
            main_module.app.router.routes[:] = orig_routes


@pytest.mark.asyncio
async def test_local_edition_entitlement_diagnostics_without_plan_id(monkeypatch, async_db_session):
    from backend.local.licensing.policy import LocalLicensePolicy, LocalLicenseStatus
    from backend.schemas.tenant import TenantEntitlementDiagnosticsResponse
    from backend.services.entitlement_diagnostics_service import build_tenant_entitlement_diagnostics

    tenant = models.Tenant(name="Local Migrated Clinic", is_active=True, plan="free", plan_id=None)
    async_db_session.add(tenant)
    await async_db_session.flush()

    monkeypatch.setenv("DENTIX_EDITION", "local")

    active_clinic = LocalLicenseStatus(
        state="active",
        can_write=True,
        can_read_clinical=True,
        seats=4,
        tier="clinic",
        license_type="perpetual",
        customer="Local Migrated Clinic",
        license_id="lic-local-1",
        issued_at="2026-12-08T00:00:00Z",
        updates_until="2027-12-08T00:00:00Z",
        expires_at=None,
        single_component_changed=False,
        hw_matches=3,
        grace_days_remaining=None,
        clock_rollback_detected=False,
        message_ar="الترخيص مفعّل ويعمل بشكل طبيعي",
        message_en="License is active.",
    )
    monkeypatch.setattr(LocalLicensePolicy, "evaluate_status", classmethod(lambda cls, **kw: active_clinic))

    diag = await build_tenant_entitlement_diagnostics(async_db_session, tenant.id)
    validated = TenantEntitlementDiagnosticsResponse.model_validate(diag)
    assert validated.plan_name == "clinic"
    assert validated.effective_subscription_status == "ACTIVE"
    assert validated.configuration_warnings == []
    for cap_key in ("clinical", "billing", "laboratories", "inventory", "export_reports", "tenant_backups"):
        assert diag["capabilities"][cap_key]["effective_allowed"] is True
    assert diag["capabilities"]["ai_insights"]["effective_allowed"] is False

    center_trial = LocalLicenseStatus(**{**active_clinic.to_dict(), "state": "trial", "tier": "center", "license_type": "trial", "seats": 15, "expires_at": "2027-01-01T00:00:00Z"})
    monkeypatch.setattr(LocalLicensePolicy, "evaluate_status", classmethod(lambda cls, **kw: center_trial))
    diag_center = await build_tenant_entitlement_diagnostics(async_db_session, tenant.id)
    assert TenantEntitlementDiagnosticsResponse.model_validate(diag_center).effective_subscription_status == "TRIAL"
    assert diag_center["plan_name"] == "center"
    assert diag_center["capabilities"]["laboratories"]["effective_allowed"] is True

    expired = LocalLicenseStatus(**{**active_clinic.to_dict(), "state": "trial_expired_readonly", "can_write": False})
    monkeypatch.setattr(LocalLicensePolicy, "evaluate_status", classmethod(lambda cls, **kw: expired))
    diag_expired = await build_tenant_entitlement_diagnostics(async_db_session, tenant.id)
    assert TenantEntitlementDiagnosticsResponse.model_validate(diag_expired).effective_subscription_status == "EXPIRED"
    assert diag_expired["capabilities"]["laboratories"]["effective_allowed"] is False
    assert diag_expired["can_read_clinical"] is True


def test_local_migration_http_preserve_local_admin_keeps_session_and_enables_labs(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from sqlalchemy import create_engine, select
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.orm import sessionmaker

    import backend.local.migration_import as mig_mod
    from backend.core.tenancy import reset_current_tenant_id, set_current_tenant_id
    from backend.database import get_async_db
    from backend.local.licensing.policy import LocalLicensePolicy, LocalLicenseStatus
    from backend.local.routers import migration as local_migration_router
    from backend.routers import settings as settings_router
    from backend.routers import users as users_router

    db_file = tmp_path / "unified_local.db"
    sync_url = f"sqlite:///{db_file}"
    async_url = f"sqlite+aiosqlite:///{db_file}"

    sync_engine = create_engine(sync_url, connect_args={"check_same_thread": False})
    Base.metadata.create_all(sync_engine)
    SessionSync = sessionmaker(bind=sync_engine)
    with SessionSync() as s:
        local_tenant = models.Tenant(name="عيادتي المحلية", is_active=True, plan="local", plan_id=None)
        s.add(local_tenant)
        s.flush()
        local_admin = models.User(
            id=1,
            username="eslam_local",
            email="eslam.local@clinic.test",
            full_name="إسلام المحلي",
            hashed_password=auth.get_password_hash("LocalPass123!"),
            role="admin",
            tenant_id=local_tenant.id,
            is_active=True,
        )
        s.add(local_admin)
        s.commit()

    async_engine = create_async_engine(async_url, connect_args={"check_same_thread": False})
    AsyncSessionLocal = async_sessionmaker(async_engine, expire_on_commit=False)

    async def _override_async_db():
        async with AsyncSessionLocal() as session:
            yield session

    monkeypatch.setenv("DENTIX_EDITION", "local")
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("DATABASE_URL", sync_url)
    monkeypatch.setenv("SYSTEM_DATABASE_URL", sync_url)
    monkeypatch.setattr(mig_mod, "create_local_backup", lambda *a, **kw: tmp_path / "bak.dbak")

    active_status = LocalLicenseStatus(
        state="active",
        can_write=True,
        can_read_clinical=True,
        seats=10,
        tier="clinic",
        license_type="perpetual",
        customer="عيادتي المحلية",
        license_id="lic-http-1",
        issued_at="2026-12-08T00:00:00Z",
        updates_until="2027-12-08T00:00:00Z",
        expires_at=None,
        single_component_changed=False,
        hw_matches=3,
        grace_days_remaining=None,
        clock_rollback_detected=False,
        message_ar="الترخيص مفعّل ويعمل بشكل طبيعي",
        message_en="License is active.",
    )
    monkeypatch.setattr(LocalLicensePolicy, "evaluate_status", classmethod(lambda cls, **kw: active_status))

    # Bundle exported from cloud clinic with plan="free", a different admin (owning patient/treatment FKs),
    # and a secondary doctor who also happens to hold local_admin's email (collision must be cleared).
    tables = {name: [] for name in MIGRATION_TABLES}
    tables["tenants"] = [{"id": 88, "name": "عيادة الأونلاين", "is_active": True, "plan": "free", "plan_id": 9}]
    tables["users"] = [
        {
            "id": 5,
            "username": "cloud_owner",
            "email": "cloud@online.test",
            "full_name": "مدير الأونلاين",
            "hashed_password": auth.get_password_hash("CloudPass123!"),
            "role": "admin",
            "tenant_id": 88,
            "is_active": True,
            "is_deleted": False,
        },
        {
            "id": 6,
            "username": "cloud_doc",
            "email": "eslam.local@clinic.test",
            "full_name": "دكتور الأونلاين",
            "hashed_password": auth.get_password_hash("DocPass123!"),
            "role": "doctor",
            "tenant_id": 88,
            "is_active": True,
            "is_deleted": False,
        },
    ]
    tables["patients"] = [
        {"id": 10, "name": "مريض منقول", "phone": "01055556666", "tenant_id": 88, "created_by_user_id": 5}
    ]
    tables["treatments"] = [
        {
            "id": 20,
            "patient_id": 10,
            "doctor_id": 5,
            "tooth_number": 16,
            "diagnosis": "Caries",
            "treatment_type": "Filling",
            "status": "completed",
            "cost": "600.00",
            "tenant_id": 88,
        }
    ]

    transfer_key = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
    bundle_bytes = pack_migration_bundle(
        database_payload={"tables": tables, "attachment_manifest": {}, "branding_manifest": {}},
        files={},
        header_meta={
            "alembic_revision": "unknown",
            "created_at": "2026-12-08T19:00:00Z",
            "source_tenant_id": 88,
            "clinic_name": "عيادة الأونلاين",
            "counts": {"patients": 1, "treatments": 1, "users": 2},
            "attachments_summary": {"total": 0, "downloaded": 0, "missing": 0, "skipped": 0},
            "warnings": [],
        },
        transfer_key_b64=transfer_key,
    )

    isolated_app = FastAPI()

    @isolated_app.middleware("http")
    async def _bind_local_tenant(request, call_next):
        set_current_tenant_id(1)
        try:
            return await call_next(request)
        finally:
            reset_current_tenant_id()

    isolated_app.include_router(local_migration_router.router, prefix="/api/v1")
    isolated_app.include_router(settings_router.router, prefix="/api/v1")
    isolated_app.include_router(users_router.router, prefix="/api/v1")
    isolated_app.dependency_overrides[get_async_db] = _override_async_db

    initial_token = auth.create_access_token({"sub": "eslam_local", "role": "admin", "tenant_id": 1})
    try:
        with TestClient(isolated_app) as test_client:
            imp = test_client.post(
                "/api/v1/local/migrations/import",
                files={"file": ("clinic.dmig", bundle_bytes, "application/octet-stream")},
                data={"transfer_key": transfer_key, "password": "LocalPass123!", "confirm_text": "استيراد"},
                headers={"Authorization": f"Bearer {initial_token}"},
            )
            assert imp.status_code == 200, imp.text
            data = imp.json()["data"]
            assert data["preserved_local_admin"] is True
            assert data["relogin_required"] is False
            assert data["preserved_admin_username"] == "eslam_local"
            assert "preserved_admin_email_collision_cleared" in data["warnings"]
            assert "access_token" in imp.cookies

            # Subsequent requests with the returned cookie work immediately (no Authorization header needed)
            me_resp = test_client.get("/api/v1/users/me")
            assert me_resp.status_code == 200, me_resp.text
            me_user = me_resp.json()["data"]
            assert me_user["username"] == "eslam_local"
            assert me_user["role"] == "admin"
            assert me_user["tenant"]["plan"] == "clinic"

            ent_resp = test_client.get("/api/v1/settings/entitlements")
            assert ent_resp.status_code == 200, ent_resp.text
            ent = ent_resp.json()["data"]
            assert ent["plan_name"] == "clinic"
            assert ent["capabilities"]["laboratories"]["effective_allowed"] is True
            assert ent["capabilities"]["inventory"]["effective_allowed"] is True
            assert ent["capabilities"]["ai_insights"]["effective_allowed"] is False

        with SessionSync() as s:
            users_by_name = {u.username: u for u in s.execute(select(models.User)).scalars().all()}
            assert set(users_by_name.keys()) == {"eslam_local", "cloud_owner", "cloud_doc"}
            assert users_by_name["eslam_local"].role == "admin"
            assert users_by_name["eslam_local"].is_active is True
            assert auth.verify_password("LocalPass123!", users_by_name["eslam_local"].hashed_password)
            assert users_by_name["cloud_owner"].role == "doctor"
            assert users_by_name["cloud_owner"].is_active is False
            assert users_by_name["cloud_doc"].email is None
            # Patient/treatment FKs to cloud_owner remain intact
            tr = s.execute(select(models.Treatment)).scalars().first()
            assert tr.doctor_id == users_by_name["cloud_owner"].id
    finally:
        sync_engine.dispose()
        import asyncio
        asyncio.run(async_engine.dispose())
