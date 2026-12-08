"""Tests for SuperAdmin Cloud -> Local `.dmig` clinic migration export and bundle security."""

from __future__ import annotations

import base64
from decimal import Decimal
import hashlib
import json

import pytest

from backend import models
from backend.auth import get_password_hash
from backend.services.local_migration_bundle import (
    MigrationBundleError,
    unpack_migration_bundle,
)
from backend.services.local_migration_export import export_tenant_for_local


def test_export_for_local_auth_and_password_guards(
    client, db_session, test_tenant, admin_headers, super_admin_headers
):
    # Unauthenticated -> 403 without CSRF, 401 with CSRF
    assert (
        client.post(
            f"/api/v1/admin/tenants/{test_tenant.id}/export-for-local",
            json={"password": "x"},
        ).status_code
        == 403
    )
    client.cookies.set("csrf_token", "test-csrf")
    assert (
        client.post(
            f"/api/v1/admin/tenants/{test_tenant.id}/export-for-local",
            json={"password": "x"},
            headers={"X-CSRF-Token": "test-csrf"},
        ).status_code
        == 401
    )
    client.cookies.clear()

    # Clinic admin (non-super_admin) -> 403
    assert (
        client.post(
            f"/api/v1/admin/tenants/{test_tenant.id}/export-for-local",
            json={"password": "adminpass123"},
            headers=admin_headers,
        ).status_code
        == 403
    )

    # Wrong SuperAdmin password -> 403
    assert (
        client.post(
            f"/api/v1/admin/tenants/{test_tenant.id}/export-for-local",
            json={"password": "wrong-password"},
            headers=super_admin_headers,
        ).status_code
        == 403
    )

    # Nonexistent tenant -> 404
    assert (
        client.post(
            "/api/v1/admin/tenants/999999/export-for-local",
            json={"password": "superpass123"},
            headers=super_admin_headers,
        ).status_code
        == 404
    )


def test_export_for_local_isolates_tenant_writes_audit_and_rejects_tamper(
    client, db_session, test_tenant, test_user, test_patient, super_admin_user, super_admin_headers
):
    # Create a second clinic (Tenant B) that MUST NEVER appear in Tenant A's export
    other_tenant = models.Tenant(name="Other SaaS Clinic", is_active=True)
    db_session.add(other_tenant)
    db_session.commit()
    db_session.refresh(other_tenant)

    other_patient = models.Patient(
        name="Other Secret Patient",
        phone="01999999999",
        medical_history="Secret Other Clinic History",
        tenant_id=other_tenant.id,
    )
    db_session.add(other_patient)

    # Populate sensitive cloud fields on Tenant A (must be cleared in export)
    test_tenant.google_refresh_token = "ya29.secret-refresh-token"
    test_tenant.google_account_sub = "sub-123"
    test_tenant.google_connection_status = "connected"
    test_tenant.subscription_status = "trial"

    # Add financial ledger + adjustment + material category on Tenant A
    cat = models.MaterialCategory(name_en="Composites", name_ar="حشوات", default_type="consumable")
    db_session.add(cat)
    db_session.flush()

    mat = models.Material(
        tenant_id=test_tenant.id,
        category_id=cat.id,
        name="3M Filtek",
        type="consumable",
        base_unit="capsule",
    )
    other_cat = models.MaterialCategory(name_en="UnusedCat", name_ar="غير مستخدم", default_type="consumable")
    db_session.add_all([mat, other_cat])

    pay = models.Payment(
        tenant_id=test_tenant.id,
        patient_id=test_patient.id,
        doctor_id=test_user.id,
        amount=Decimal("500.00"),
        notes="دفعة مبدئية",
    )
    adj = models.PatientAccountAdjustment(
        tenant_id=test_tenant.id,
        patient_id=test_patient.id,
        adjustment_type="general_discount",
        amount=Decimal("50.00"),
        created_by_user_id=test_user.id,
        notes="خصم خاص",
    )
    db_session.add_all([pay, adj])
    db_session.commit()

    resp = client.post(
        f"/api/v1/admin/tenants/{test_tenant.id}/export-for-local",
        json={"password": "superpass123", "include_attachments": True},
        headers=super_admin_headers,
    )
    assert resp.status_code == 200, resp.text
    transfer_key = resp.headers["x-dentix-transfer-key"]
    summary = json.loads(base64.b64decode(resp.headers["x-dentix-migration-summary"]).decode("utf-8"))
    assert summary["clinic_name"] == test_tenant.name
    assert summary["counts"]["patients"] == 1
    assert summary["counts"]["patient_account_adjustments"] == 1

    # Unpack with transfer key and verify strict isolation & plaintext Decryption
    header, db_payload, _ = unpack_migration_bundle(resp.content, transfer_key)
    assert header["source_tenant_id"] == test_tenant.id
    tables = db_payload["tables"]

    assert len(tables["tenants"]) == 1
    assert tables["tenants"][0]["google_refresh_token"] is None
    assert tables["tenants"][0]["google_connection_status"] == "disconnected"
    assert tables["tenants"][0]["subscription_status"] == "active"

    # Zero other clinic patients & zero super_admin users
    assert [p["name"] for p in tables["patients"]] == ["Test Patient"]
    assert tables["patients"][0]["phone"] == "01234567890"
    assert all(u["role"] != "super_admin" for u in tables["users"])
    assert [c["name_en"] for c in tables["material_categories"]] == ["Composites"]
    assert [a["amount"] for a in tables["patient_account_adjustments"]] == ["50.00"]

    # Wrong key and tampered bundle bytes rejected
    with pytest.raises(MigrationBundleError):
        unpack_migration_bundle(resp.content, base64.urlsafe_b64encode(b"0" * 32).decode("ascii"))
    tampered = bytearray(resp.content)
    tampered[-10] ^= 0xFF
    with pytest.raises(MigrationBundleError):
        unpack_migration_bundle(bytes(tampered), transfer_key)

    # Audit log recorded without leaking transfer key or patient PII
    db_session.expire_all()
    audit = (
        db_session.query(models.AuditLog)
        .filter(models.AuditLog.action == "EXPORT_TENANT_FOR_LOCAL")
        .first()
    )
    assert audit is not None
    assert audit.tenant_id == test_tenant.id
    assert transfer_key not in (audit.details or "")
    assert "01234567890" not in (audit.details or "")


@pytest.mark.asyncio
async def test_export_for_local_collects_drive_cloudinary_local_and_blocks_ssrf(
    async_db_session, tmp_path, monkeypatch
):
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("DENTIX_INSTALLATION_ID", "inst-cloud-1")

    tenant = models.Tenant(
        name="عيادة الأشعة",
        is_active=True,
        google_refresh_token="mock-refresh-token",
        google_image_folder_id="folder-img-1",
    )
    async_db_session.add(tenant)
    await async_db_session.flush()

    owner = models.User(
        username="owner_img",
        hashed_password=get_password_hash("Pass123!"),
        role="admin",
        tenant_id=tenant.id,
        is_active=True,
    )
    patient = models.Patient(name="مريض صور", phone="01011223344", tenant_id=tenant.id)
    async_db_session.add_all([owner, patient])
    await async_db_session.flush()

    local_bytes = b"\xff\xd8\xff\xe0LOCAL_XRAY"
    local_dir = tmp_path / "uploads" / f"tenant_{tenant.id}"
    local_dir.mkdir(parents=True, exist_ok=True)
    (local_dir / "xray1.jpg").write_bytes(local_bytes)

    drive_bytes = b"\x89PNG\r\n\x1a\nDRIVE_XRAY"
    drive_sha = hashlib.sha256(drive_bytes).hexdigest()
    cloud_bytes = b"%PDF-1.4\nCLOUDINARY_DOC"

    class FakeDriveProvider:
        def download_image(self, **kwargs):
            assert kwargs["file_id"] == "drive-orig-1"
            assert kwargs["folder_id"] == "folder-img-1"
            assert kwargs["digest"] == drive_sha
            return drive_bytes

    seen_cloudinary_urls: list[str] = []

    def fake_cloudinary(url: str, tid: int, cap: int) -> bytes:
        seen_cloudinary_urls.append(url)
        assert tid == tenant.id
        assert f"/tenant_{tid}/" in url
        return cloud_bytes

    atts = [
        models.Attachment(
            tenant_id=tenant.id,
            patient_id=patient.id,
            filename="drive.png",
            file_path="/api/v1/upload/drive/11111111-1111-4111-8111-111111111111/content",
            file_type="image/png",
            storage_provider="google_drive",
            storage_uuid="11111111-1111-4111-8111-111111111111",
            drive_original_id="drive-orig-1",
            original_sha256=drive_sha,
            original_size=len(drive_bytes),
            storage_status="ready",
        ),
        models.Attachment(
            tenant_id=tenant.id,
            patient_id=patient.id,
            filename="scan.pdf",
            file_path=f"https://res.cloudinary.com/demo/image/upload/v1/smart_clinic_uploads/tenant_{tenant.id}/scan.pdf",
            file_type="application/pdf",
            storage_provider="legacy",
        ),
        models.Attachment(
            tenant_id=tenant.id,
            patient_id=patient.id,
            filename="xray1.jpg",
            file_path=f"tenant_{tenant.id}/xray1.jpg",
            file_type="image/jpeg",
            storage_provider="legacy",
        ),
        # SSRF / disallowed non-Cloudinary host MUST NOT call downloader and MUST be marked missing
        models.Attachment(
            tenant_id=tenant.id,
            patient_id=patient.id,
            filename="evil.jpg",
            file_path="https://169.254.169.254/latest/meta-data",
            file_type="image/jpeg",
            storage_provider="legacy",
        ),
    ]
    async_db_session.add_all(atts)
    await async_db_session.commit()

    bundle_bytes, transfer_key, summary = await export_tenant_for_local(
        async_db_session,
        tenant.id,
        include_attachments=True,
        drive_provider_factory=lambda _tok: FakeDriveProvider(),
        cloudinary_downloader=fake_cloudinary,
    )

    assert summary["attachments_summary"] == {
        "total": 4,
        "downloaded": 3,
        "missing": 1,
        "skipped": 0,
    }
    assert seen_cloudinary_urls == [
        f"https://res.cloudinary.com/demo/image/upload/v1/smart_clinic_uploads/tenant_{tenant.id}/scan.pdf"
    ]

    extract_dir = tmp_path / "extracted"
    _, db_payload, file_paths = unpack_migration_bundle(
        bundle_bytes,
        transfer_key,
        extract_files_dir=extract_dir,
    )
    manifest = db_payload["attachment_manifest"]
    assert len(manifest) == 3
    extracted_contents = {p.read_bytes() for p in file_paths.values()}
    assert extracted_contents == {drive_bytes, cloud_bytes, local_bytes}
