"""PR-4 hardening batch regression tests."""

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException
from PIL import Image
from starlette.requests import Request

from backend import models
from backend.auth import create_access_token, get_password_hash
from backend.core.permissions import Role
from backend.routers.admin_tenants import impersonate_tenant
from backend.services import file_service
from backend.services.geoip_service import GeoIPService


def _png_bytes() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (2, 2), color=(255, 0, 0)).save(buf, format="PNG")
    return buf.getvalue()


def test_upload_endpoint_enforces_csrf_for_cookie_auth(
    client, tmp_path, monkeypatch, admin_user, test_patient
):
    monkeypatch.setattr(file_service, "_get_upload_root", lambda: tmp_path)
    token = create_access_token(
        data={"sub": admin_user.username, "role": admin_user.role, "tenant_id": admin_user.tenant_id}
    )

    client.cookies.set("access_token", token)
    try:
        missing_csrf = client.post(
            f"/api/v1/upload?patient_id={test_patient.id}",
            files={"file": ("scan.png", _png_bytes(), "image/png")},
        )
        assert missing_csrf.status_code == 403, missing_csrf.text
        assert "CSRF" in missing_csrf.json()["detail"]

        client.cookies.set("csrf_token", "csrf-secret")
        ok = client.post(
            f"/api/v1/upload?patient_id={test_patient.id}",
            files={"file": ("scan.png", _png_bytes(), "image/png")},
            headers={"X-CSRF-Token": "csrf-secret"},
        )
        assert ok.status_code == 200, ok.text
        assert ok.json()["file_type"] == "image/png"
    finally:
        client.cookies.delete("access_token")
        client.cookies.delete("csrf_token")


def test_validate_file_rejects_spoofed_documents_and_accepts_valid_pdf():
    spoofed_pdf = SimpleNamespace(
        filename="fake.pdf",
        content_type="application/pdf",
        file=BytesIO(b"<html>not a pdf</html>"),
    )
    with pytest.raises(HTTPException) as pdf_exc:
        file_service.validate_file(spoofed_pdf)
    assert pdf_exc.value.status_code == 400

    spoofed_docx = SimpleNamespace(
        filename="fake.docx",
        content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        file=BytesIO(b"plain text disguised as docx"),
    )
    with pytest.raises(HTTPException) as docx_exc:
        file_service.validate_file(spoofed_docx)
    assert docx_exc.value.status_code == 400

    valid_pdf = SimpleNamespace(
        filename="report.pdf",
        content_type="application/pdf",
        file=BytesIO(b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF"),
    )
    safe_name, mime = file_service.validate_file(valid_pdf)
    assert safe_name.endswith(".pdf")
    assert mime == "application/pdf"


def test_audit_log_persisted_for_patient_and_prescription_mutations(
    client, db_session, test_tenant, test_patient, admin_headers
):
    rx_create = client.post(
        "/api/v1/prescriptions",
        json={"patient_id": test_patient.id, "medications": "Amoxicillin 500mg"},
        headers=admin_headers,
    )
    assert rx_create.status_code == 200, rx_create.text
    rx_id = rx_create.json()["data"]["id"]

    rx_delete = client.delete(f"/api/v1/prescriptions/{rx_id}", headers=admin_headers)
    assert rx_delete.status_code == 200, rx_delete.text

    patient_archive = client.delete(f"/api/v1/patients/{test_patient.id}", headers=admin_headers)
    assert patient_archive.status_code == 200, patient_archive.text

    hard_patient = models.Patient(
        name="Hard Delete Target",
        phone="01099998888",
        age=40,
        medical_history="",
        notes="",
        tenant_id=test_tenant.id,
    )
    db_session.add(hard_patient)
    db_session.commit()
    db_session.refresh(hard_patient)
    hard_id = hard_patient.id

    patient_hard = client.delete(f"/api/v1/patients/{hard_id}/permanent", headers=admin_headers)
    assert patient_hard.status_code == 200, patient_hard.text

    db_session.expire_all()
    logs = db_session.query(models.AuditLog).all()
    actions = {(entry.action, entry.entity_type, entry.entity_id) for entry in logs}
    assert ("create", "prescription", rx_id) in actions
    assert ("delete", "prescription", rx_id) in actions
    assert ("archive", "patient", test_patient.id) in actions
    assert ("hard_delete", "patient", hard_id) in actions


@pytest.mark.asyncio
async def test_impersonation_fails_closed_when_audit_log_commit_fails(monkeypatch):
    scope = {"type": "http", "method": "POST", "path": "/api/v1/admin/tenants/10/impersonate", "headers": []}
    request = Request(scope)
    current_user = models.User(id=1, username="superadmin", role="super_admin")
    tenant = models.Tenant(id=10, name="Clinic Ten")
    target_user = models.User(id=5, username="doc_ten", role="doctor", tenant_id=10, tenant=tenant)

    system_db = AsyncMock()
    system_db.add = MagicMock()
    res = MagicMock()
    res.scalar_one_or_none.return_value = target_user
    system_db.execute.return_value = res
    system_db.commit.side_effect = RuntimeError("audit write down")

    @asynccontextmanager
    async def fake_scope():
        yield system_db

    monkeypatch.setattr("backend.routers.admin_tenants.system_session_scope", fake_scope)

    with pytest.raises(HTTPException) as exc:
        await impersonate_tenant(
            tenant_id=10,
            request=request,
            user_id=5,
            reason="Troubleshooting failed billing job",
            scope="read_only",
            current_user=current_user,
            db=AsyncMock(),
        )
    assert exc.value.status_code == 500
    assert system_db.rollback.await_count == 1


def test_delete_treatment_blocks_nurse_and_allows_doctor(
    client, db_session, test_tenant, test_user, test_patient, auth_headers
):
    nurse = models.User(
        username="pr4_nurse",
        email="pr4-nurse@example.com",
        hashed_password=get_password_hash("testpass123"),
        role=Role.NURSE.value,
        tenant_id=test_tenant.id,
        is_active=True,
    )
    db_session.add(nurse)
    db_session.flush()
    nurse_token = create_access_token(
        data={"sub": nurse.username, "role": nurse.role, "tenant_id": nurse.tenant_id}
    )
    nurse_headers = {"Authorization": f"Bearer {nurse_token}"}

    treatment = models.Treatment(
        patient_id=test_patient.id,
        doctor_id=test_user.id,
        tenant_id=test_tenant.id,
        diagnosis="Caries",
        procedure="Composite Filling",
        cost=350.0,
        discount=0.0,
    )
    db_session.add(treatment)
    db_session.commit()
    db_session.refresh(treatment)

    denied = client.delete(f"/api/v1/treatments/{treatment.id}", headers=nurse_headers)
    assert denied.status_code == 403, denied.text

    allowed = client.delete(f"/api/v1/treatments/{treatment.id}", headers=auth_headers)
    assert allowed.status_code == 200, allowed.text


def test_auth_sessions_omits_token_hash(client, db_session, test_user, auth_headers):
    session = models.UserSession(
        user_id=test_user.id,
        token_hash="super-secret-sha256-session-hash",
        ip_address="198.51.100.7",
        user_agent="TestBrowser/1.0",
        expires_at=datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(days=5),
        is_active=True,
    )
    db_session.add(session)
    db_session.commit()

    resp = client.get("/api/v1/auth/sessions", headers=auth_headers)
    assert resp.status_code == 200, resp.text
    items = resp.json()
    assert len(items) >= 1
    assert "super-secret-sha256-session-hash" not in resp.text
    for item in items:
        assert "token_hash" not in item
        assert "id" in item


@pytest.mark.asyncio
async def test_geoip_service_respects_geoip_mode_off_and_coarse(monkeypatch):
    monkeypatch.delenv("GEOIP_MODE", raising=False)

    def fail_if_called(*args, **kwargs):
        raise AssertionError("External GeoIP network request must not run when GEOIP_MODE=off")

    monkeypatch.setattr("backend.services.geoip_service.requests.get", fail_if_called)

    sync_res = GeoIPService.get_location("8.8.8.8")
    async_res = await GeoIPService.get_location_async("8.8.8.8")
    assert sync_res["country_code"] == "??"
    assert async_res["country_code"] == "??"

    monkeypatch.setenv("GEOIP_MODE", "coarse")
    mock_resp = MagicMock()
    mock_resp.json.return_value = {
        "status": "success",
        "country": "Egypt",
        "countryCode": "EG",
        "city": "Cairo",
        "isp": "TE Data",
    }
    monkeypatch.setattr("backend.services.geoip_service.requests.get", lambda *a, **k: mock_resp)
    coarse_res = await GeoIPService.get_location_async("197.1.1.1")
    assert coarse_res == {
        "city": "Unknown",
        "country": "Egypt",
        "country_code": "EG",
        "isp": "Unknown",
    }
