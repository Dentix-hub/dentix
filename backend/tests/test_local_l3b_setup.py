"""L3b tests: First-run setup wizard gating, owner session, licensing, recovery sheet, backup dir."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

import backend.main as main_module


def test_setup_routes_absent_in_saas_edition(monkeypatch):
    monkeypatch.delenv("DENTIX_EDITION", raising=False)
    with TestClient(main_module.app) as client:
        res = client.get("/api/v1/local/setup/status")
        assert res.status_code == 404


def test_local_setup_wizard_happy_path_and_security_gates(tmp_path):
    project_root = Path(__file__).resolve().parents[2]
    py_bin = str(project_root / ".venv" / "bin" / "python")
    db_file = tmp_path / "l3b_setup.db"
    data_dir = tmp_path / "data"

    env = os.environ.copy()
    for var in (
        "DATABASE_URL",
        "SYSTEM_DATABASE_URL",
        "MIGRATION_DATABASE_URL",
        "OWNER_DATABASE_URL",
        "BACKUP_SOURCE_DATABASE_URL",
        "TEST_DATABASE_URL",
        "SUPPORT_WHATSAPP",
    ):
        env.pop(var, None)

    env.update(
        {
            "DENTIX_EDITION": "local",
            "ENVIRONMENT": "production",
            "ENABLE_IN_PROCESS_WORKERS": "false",
            "GEOIP_ENABLED": "false",
            "COOKIE_SECURE": "false",
            "HSTS_ENABLED": "false",
            "DATABASE_URL": f"sqlite:///{db_file}",
            "SECRET_KEY": "l3b-test-secret-key-at-least-32-bytes-long",
            "ENCRYPTION_KEY": "bXlfc2VjcmV0X2Zlcm5ldF9rZXlfMzJfYnl0ZXNfMDA=",
            "DENTIX_BACKUP_ENCRYPTION_KEY": "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=",
            "DENTIX_DATA_DIR": str(data_dir),
            "DENTIX_INSTALLATION_ID": "11111111-2222-4333-8444-555555555555",
            "PYTHONPATH": str(project_root),
        }
    )

    script = f"""
import json
from pathlib import Path
from cryptography.hazmat.primitives import serialization
from fastapi.testclient import TestClient
from sqlalchemy import func, select

import backend.models  # noqa: F401
from backend import database, models
from backend.database import Base
from backend.local import state as local_state
import backend.local.licensing.keys as keys_mod
import backend.local.licensing.policy as policy_mod
from backend.local.licensing.hardware import FakeHardwareFingerprintProvider
from local_edition.tools.sign_license import cmd_gen_keypair, sign_license_document
from backend.main import app

Base.metadata.create_all(database.engine)

# Wire deterministic test hardware + test Ed25519 keypair
kp_dir = Path({repr(str(tmp_path / 'keys'))})
kp_dir.mkdir(parents=True, exist_ok=True)
priv_path = kp_dir / "test_priv"
pub_path = kp_dir / "test_pub.b64"
cmd_gen_keypair(priv_path, pub_path)
priv_key = serialization.load_pem_private_key(priv_path.read_bytes(), password=None)
pub_b64 = pub_path.read_text(encoding="utf-8").strip()
keys_mod.EMBEDDED_PUBLIC_KEY_B64 = pub_b64

hw = FakeHardwareFingerprintProvider("MG-SETUP-1", "SB-SETUP-1", "DK-SETUP-1")
policy_mod.get_default_fingerprint_provider = lambda: hw

with TestClient(app) as owner_client, TestClient(app) as second_device:
    # 0. Initial status before setup
    st0 = owner_client.get("/api/v1/local/setup/status")
    assert st0.status_code == 200, st0.text
    d0 = st0.json()["data"]
    assert d0["setup_completed"] is False
    assert d0["has_tenant"] is False
    assert d0["current_step"] == 1

    # Second device cannot access Steps 2-4 before session exists (403 without CSRF, 401 with dummy CSRF)
    assert second_device.get("/api/v1/local/setup/activation-info").status_code == 401
    assert second_device.post("/api/v1/local/setup/confirm-recovery", json={{"confirmed": True}}).status_code == 403
    second_device.cookies.set("csrf_token", "dummy-csrf")
    dummy_csrf_headers = {{"X-CSRF-Token": "dummy-csrf"}}
    assert second_device.post("/api/v1/local/setup/confirm-recovery", json={{"confirmed": True}}, headers=dummy_csrf_headers).status_code == 401
    assert second_device.post("/api/v1/local/setup/backup-destination", json={{"secondary_dir": ""}}, headers=dummy_csrf_headers).status_code == 401
    assert second_device.post("/api/v1/local/setup/complete", headers=dummy_csrf_headers).status_code == 401

    # 1. Step 1: Create clinic + owner admin (auto-sets auth + csrf cookies)
    res1 = owner_client.post(
        "/api/v1/local/setup/clinic",
        json={{
            "clinic_name": "عيادة الأمل المحلية",
            "contact_phone": "01012345678",
            "owner_full_name": "د. سالم علي",
            "owner_username": "salem_owner",
            "owner_email": "salem@clinic.local",
            "owner_password": "ClinicOwner99!",
        }},
    )
    assert res1.status_code == 201, res1.text
    body1 = res1.json()["data"]
    assert body1["tenant_id"] == 1
    assert body1["user"]["role"] == "admin"
    assert owner_client.cookies.get("access_token")
    csrf = owner_client.cookies.get("csrf_token")
    assert csrf

    # Confirm zero super_admin and procedures seeded for tenant 1
    with database.sync_system_session_scope() as sys_db:
        sa_cnt = sys_db.execute(
            select(func.count(models.User.id)).where(models.User.role == "super_admin")
        ).scalar()
        assert sa_cnt == 0
        proc_cnt = sys_db.execute(
            select(func.count(models.Procedure.id)).where(models.Procedure.tenant_id == body1["tenant_id"])
        ).scalar()
        assert proc_cnt > 0

    # Second attempt at Step 1 must fail (409) and NOT create a second clinic/owner
    dup = second_device.post(
        "/api/v1/local/setup/clinic",
        json={{
            "clinic_name": "Second Clinic",
            "contact_phone": "01099999999",
            "owner_username": "hijacker",
            "owner_password": "StrongPass99!",
        }},
    )
    assert dup.status_code == 409, dup.text

    # Second LAN device STILL gets 401 on Steps 2-4 even after Step 1!
    assert second_device.get("/api/v1/local/setup/activation-info").status_code == 401
    assert second_device.get("/api/v1/local/setup/recovery-sheet").status_code == 401

    headers = {{"X-CSRF-Token": csrf}}

    # Step 2: activation-info + CSRF enforcement + invalid .dlic + valid .dlic
    info = owner_client.get("/api/v1/local/setup/activation-info")
    assert info.status_code == 200, info.text
    info_data = info.json()["data"]
    assert info_data["request_code"].startswith("DNTX1-")
    assert info_data["qr_svg"].startswith("data:image/svg+xml;base64,")
    assert info_data["whatsapp_url"].startswith("https://wa.me/201010285288?text=")

    # Cannot complete before license & recovery confirmation
    assert owner_client.post("/api/v1/local/setup/complete", headers=headers).status_code == 400

    # Tampered/invalid .dlic rejected with 400
    bad_lic = owner_client.post(
        "/api/v1/local/setup/activate",
        files={{"file": ("bad.dlic", b"{{not-valid", "application/json")}},
        headers=headers,
    )
    assert bad_lic.status_code == 400

    # Sign real .dlic and activate
    doc = sign_license_document(
        private_key=priv_key,
        request_code=info_data["request_code"],
        customer="عيادة الأمل المحلية",
        tier="clinic",
        license_type="perpetual",
    )
    # Missing CSRF header with cookie session must fail 403
    no_csrf = owner_client.post(
        "/api/v1/local/setup/activate",
        files={{"file": ("license.dlic", json.dumps(doc).encode("utf-8"), "application/json")}},
    )
    assert no_csrf.status_code == 403

    good_lic = owner_client.post(
        "/api/v1/local/setup/activate",
        files={{"file": ("license.dlic", json.dumps(doc).encode("utf-8"), "application/json")}},
        headers=headers,
    )
    assert good_lic.status_code == 200, good_lic.text
    assert good_lic.json()["data"]["state"] == "active"

    # 2-step flow: status reports step 2 once tenant exists and completes directly after activate
    st2 = owner_client.get("/api/v1/local/setup/status").json()["data"]
    assert st2["setup_completed"] is False
    assert st2["current_step"] == 2

    comp = owner_client.post("/api/v1/local/setup/complete", headers=headers)
    assert comp.status_code == 200, comp.text
    assert local_state.get_local_setting_sync("local.setup_completed") == "true"

    # After complete: all setup endpoints (except GET /status) must return 403!
    assert owner_client.post("/api/v1/local/setup/clinic", json={{
        "clinic_name": "X", "contact_phone": "010111", "owner_username": "x2", "owner_password": "StrongPass99!"
    }}).status_code == 403
    assert owner_client.get("/api/v1/local/setup/activation-info").status_code == 403
    assert owner_client.post("/api/v1/local/setup/activate", files={{"file": ("a.dlic", b"x", "application/json")}}, headers=headers).status_code == 403
    assert owner_client.get("/api/v1/local/setup/recovery-sheet").status_code == 403
    assert owner_client.post("/api/v1/local/setup/confirm-recovery", json={{"confirmed": True}}, headers=headers).status_code == 403
    assert owner_client.post("/api/v1/local/setup/backup-destination", json={{"secondary_dir": ""}}, headers=headers).status_code == 403
    assert owner_client.post("/api/v1/local/setup/complete", headers=headers).status_code == 403

    # Clinic admin can still access Recovery Sheet anytime from local backups after setup is locked
    rec = owner_client.get("/api/v1/local/backups/recovery-sheet")
    assert rec.status_code == 200, rec.text
    rec_data = rec.json()["data"]
    assert rec_data["clinic_name"] == "عيادة الأمل المحلية"
    assert rec_data["backup_encryption_key"] == "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY="
    assert rec_data["qr_svg"].startswith("data:image/svg+xml;base64,")

    # Owner session works seamlessly on regular authenticated endpoints
    sess = owner_client.get("/api/v1/auth/session")
    assert sess.status_code == 200, sess.text
    assert sess.json()["data"]["role"] == "admin"

    st_final = owner_client.get("/api/v1/local/setup/status").json()["data"]
    assert st_final["setup_completed"] is True
    assert st_final["current_step"] == 0

print("L3B_ALL_OK")
"""
    proc = subprocess.run(
        [py_bin, "-c", script],
        env=env,
        cwd=str(project_root),
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f"Subprocess failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "L3B_ALL_OK" in proc.stdout


def test_local_setup_and_license_activate_via_text_code(tmp_path):
    project_root = Path(__file__).resolve().parents[2]
    py_bin = str(project_root / ".venv" / "bin" / "python")
    db_file = tmp_path / "l3b_code_setup.db"
    data_dir = tmp_path / "data"

    env = os.environ.copy()
    for var in (
        "DATABASE_URL",
        "SYSTEM_DATABASE_URL",
        "MIGRATION_DATABASE_URL",
        "OWNER_DATABASE_URL",
        "BACKUP_SOURCE_DATABASE_URL",
        "TEST_DATABASE_URL",
        "SUPPORT_WHATSAPP",
    ):
        env.pop(var, None)

    env.update(
        {
            "DENTIX_EDITION": "local",
            "ENVIRONMENT": "production",
            "ENABLE_IN_PROCESS_WORKERS": "false",
            "GEOIP_ENABLED": "false",
            "COOKIE_SECURE": "false",
            "HSTS_ENABLED": "false",
            "DATABASE_URL": f"sqlite:///{db_file}",
            "SECRET_KEY": "l3b-code-test-secret-key-at-least-32-bytes",
            "ENCRYPTION_KEY": "bXlfc2VjcmV0X2Zlcm5ldF9rZXlfMzJfYnl0ZXNfMDA=",
            "DENTIX_BACKUP_ENCRYPTION_KEY": "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=",
            "DENTIX_DATA_DIR": str(data_dir),
            "DENTIX_INSTALLATION_ID": "22222222-3333-4444-8555-666666666666",
            "PYTHONPATH": str(project_root),
        }
    )

    script = f"""
from pathlib import Path
from cryptography.hazmat.primitives import serialization
from fastapi.testclient import TestClient

import backend.models  # noqa: F401
from backend import database
from backend.database import Base
from backend.local.licensing.activation_code import encode_activation_code
from backend.local.licensing.hardware import FakeHardwareFingerprintProvider
import backend.local.licensing.keys as keys_mod
import backend.local.licensing.policy as policy_mod
from local_edition.tools.sign_license import cmd_gen_keypair, sign_license_document
from backend.main import app

Base.metadata.create_all(database.engine)

kp_dir = Path({repr(str(tmp_path / 'keys'))})
kp_dir.mkdir(parents=True, exist_ok=True)
priv_path = kp_dir / "test_priv"
pub_path = kp_dir / "test_pub.b64"
cmd_gen_keypair(priv_path, pub_path)
priv_key = serialization.load_pem_private_key(priv_path.read_bytes(), password=None)
keys_mod.EMBEDDED_PUBLIC_KEY_B64 = pub_path.read_text(encoding="utf-8").strip()

hw = FakeHardwareFingerprintProvider("MG-CODE-1", "SB-CODE-1", "DK-CODE-1")
policy_mod.get_default_fingerprint_provider = lambda: hw

with TestClient(app) as owner_client, TestClient(app) as second_device:
    res1 = owner_client.post(
        "/api/v1/local/setup/clinic",
        json={{
            "clinic_name": "عيادة الكود السريع",
            "contact_phone": "01012345678",
            "owner_full_name": "د. كريم حسن",
            "owner_username": "karim_owner",
            "owner_password": "ClinicOwner99!",
        }},
    )
    assert res1.status_code == 201, res1.text
    csrf = owner_client.cookies.get("csrf_token")
    headers = {{"X-CSRF-Token": csrf}}

    second_device.cookies.set("csrf_token", "dummy-csrf")
    assert second_device.post(
        "/api/v1/local/setup/activate-code",
        json={{"activation_code": "DLIC1-INVALID"}},
        headers={{"X-CSRF-Token": "dummy-csrf"}},
    ).status_code == 401

    assert owner_client.post(
        "/api/v1/local/setup/activate-code",
        json={{"activation_code": "DLIC1-INVALID"}},
        headers=headers,
    ).status_code == 400

    info_data = owner_client.get("/api/v1/local/setup/activation-info").json()["data"]
    doc = sign_license_document(
        private_key=priv_key,
        request_code=info_data["request_code"],
        customer="عيادة الكود السريع",
        tier="clinic",
        license_type="perpetual",
    )
    text_code = encode_activation_code(doc)

    ok_setup = owner_client.post(
        "/api/v1/local/setup/activate-code",
        json={{"activation_code": text_code}},
        headers=headers,
    )
    assert ok_setup.status_code == 200, ok_setup.text
    assert ok_setup.json()["data"]["state"] == "active"

    comp = owner_client.post("/api/v1/local/setup/complete", headers=headers)
    assert comp.status_code == 200, comp.text

    # Regular admin license activation endpoint also accepts compact DLIC1 text codes and rejects invalid
    bad_lic = owner_client.post(
        "/api/v1/local/license/activate-code",
        json={{"activation_code": "NOT-A-CODE"}},
        headers=headers,
    )
    assert bad_lic.status_code == 400

    ok_lic = owner_client.post(
        "/api/v1/local/license/activate-code",
        json={{"activation_code": text_code}},
        headers=headers,
    )
    assert ok_lic.status_code == 200, ok_lic.text
    assert ok_lic.json()["data"]["state"] == "active"

print("L3B_CODE_OK")
"""
    proc = subprocess.run(
        [py_bin, "-c", script],
        env=env,
        cwd=str(project_root),
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f"Subprocess failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "L3B_CODE_OK" in proc.stdout
