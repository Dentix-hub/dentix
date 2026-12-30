"""BUG-02: Drive document storage, retrieval, backup/restore, isolation and deletion on PG15."""
from __future__ import annotations

import hashlib
import io
import json
import uuid
import zipfile

import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image
from sqlalchemy import select

from backend import models
from backend.auth import create_access_token
from backend.core.security import get_encryption_manager
from backend.core.tenancy import clear_tenant_context, set_current_tenant_id
from backend.database import AsyncSessionLocal, RlsContext
from backend.main import app
from backend.services import file_service, tenant_archive_availability
from backend.services.clinic_drive_provider import DriveFailure
from backend.services.drive_image_cache import image_cache
from backend.services.drive_image_operations import run_image_deletion, run_image_upload


def _make_png(color: str = "blue") -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (32, 24), color).save(buf, format="PNG")
    return buf.getvalue()


def _make_pdf(label: str) -> bytes:
    return (
        f"%PDF-1.4\n1 0 obj\n<< /Type /Catalog /Title ({label}) >>\nendobj\n"
        f"trailer\n<< /Root 1 0 R >>\n%%EOF\n"
    ).encode("ascii")


def _make_dicom(label: str) -> bytes:
    # DICOM Part 10: 128-byte preamble + "DICM" magic + synthetic metadata bytes.
    return (b"\x00" * 128) + b"DICM" + f"SYNTHETIC-DICOM-{label}".encode("ascii")


def _make_ole2(label: str) -> bytes:
    # OLE2 Compound Binary File header (DOC/XLS).
    return b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + (b"\x00" * 24) + f"SYNTHETIC-OLE2-{label}".encode("ascii")


def _make_ooxml(kind: str, label: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        if kind == "docx":
            zf.writestr("word/document.xml", f"<w:document>{label}</w:document>")
        else:
            zf.writestr("xl/workbook.xml", f"<workbook>{label}</workbook>")
    return buf.getvalue()


def _make_fake_provider_class(expected_token: str = "synthetic-refresh"):
    class FakeDriveProvider:
        files: dict[str, dict] = {}
        reads: int = 0
        uploads: int = 0
        deletes: int = 0
        fail_next_upload: str | None = None

        def __init__(self, token: str):
            assert token == expected_token

        def reserve_ids(self, count: int) -> list[str]:
            return [uuid.uuid4().hex for _ in range(count)]

        def upload_image(self, **kwargs):
            self.__class__.uploads += 1
            if self.__class__.fail_next_upload is not None:
                category = self.__class__.fail_next_upload
                self.__class__.fail_next_upload = None
                raise DriveFailure(category)
            self.__class__.files[kwargs["file_id"]] = dict(kwargs)

        def download_image(self, **kwargs):
            self.__class__.reads += 1
            value = self.__class__.files[kwargs["file_id"]]
            assert value["tenant_id"] == kwargs["tenant_id"]
            assert value["installation_id"] == kwargs["installation_id"]
            assert value["storage_uuid"] == kwargs["storage_uuid"]
            assert value["variant"] == kwargs["variant"]
            assert value["digest"] == kwargs["digest"]
            assert len(value["content"]) <= kwargs["max_bytes"]
            return value["content"]

        def delete_image(self, **kwargs):
            self.__class__.deletes += 1
            value = self.__class__.files.get(kwargs["file_id"])
            if value:
                assert value["tenant_id"] == kwargs["tenant_id"]
                assert value["storage_uuid"] == kwargs["storage_uuid"]
                assert value["variant"] == kwargs["variant"]
                del self.__class__.files[kwargs["file_id"]]

        def list_images(self, *, folder_id, tenant_id, installation_id, page_token=None):
            items = []
            for fid, value in self.__class__.files.items():
                if (
                    value["folder_id"] == folder_id
                    and value["tenant_id"] == tenant_id
                    and value["installation_id"] == installation_id
                ):
                    items.append(
                        {
                            "id": fid,
                            "parents": [folder_id],
                            "trashed": False,
                            "sha256Checksum": value["digest"],
                            "appProperties": {
                                "dentix_tenant": str(tenant_id),
                                "dentix_installation": installation_id,
                                "dentix_kind": "patient_image",
                                "dentix_storage": value["storage_uuid"],
                                "dentix_variant": value["variant"],
                                "dentix_sha256": value["digest"],
                            },
                        }
                    )
            return items, None

    return FakeDriveProvider


async def _seed_connected_and_disconnected_clinics():
    suffix = uuid.uuid4().hex[:10]
    async with AsyncSessionLocal(context=RlsContext(tenant_id=None)) as session:
        async with session.bypass_rls() as db:
            connected = models.Tenant(
                name=f"BUG02 Connected {suffix}",
                google_refresh_token="synthetic-refresh",
                google_connection_status="connected",
                google_connection_generation=2,
                google_account_sub=f"sub-{suffix}",
                google_image_folder_id=f"folder-{suffix}",
            )
            disconnected = models.Tenant(
                name=f"BUG02 Disconnected {suffix}",
                google_connection_status="disconnected",
                google_connection_generation=0,
            )
            db.add_all([connected, disconnected])
            await db.flush()

            admin_a = models.User(
                tenant_id=connected.id,
                username=f"admin_a_{suffix}",
                email=f"admin_a_{suffix}@example.invalid",
                hashed_password="synthetic-hash",
                role="admin",
                is_active=True,
            )
            doctor_a = models.User(
                tenant_id=connected.id,
                username=f"doc_a_{suffix}",
                email=f"doc_a_{suffix}@example.invalid",
                hashed_password="synthetic-hash",
                role="doctor",
                patient_visibility_mode="all_assigned",
                is_active=True,
            )
            guest_a = models.User(
                tenant_id=connected.id,
                username=f"guest_a_{suffix}",
                email=f"guest_a_{suffix}@example.invalid",
                hashed_password="synthetic-hash",
                role="guest",
                is_active=True,
            )
            accountant_a = models.User(
                tenant_id=connected.id,
                username=f"acct_a_{suffix}",
                email=f"acct_a_{suffix}@example.invalid",
                hashed_password="synthetic-hash",
                role="accountant",
                is_active=True,
            )
            admin_b = models.User(
                tenant_id=disconnected.id,
                username=f"admin_b_{suffix}",
                email=f"admin_b_{suffix}@example.invalid",
                hashed_password="synthetic-hash",
                role="admin",
                is_active=True,
            )
            patient_a = models.Patient(
                tenant_id=connected.id,
                name="Synthetic Patient A",
                age=32,
                phone="01000000001",
                medical_history="",
                notes="",
            )
            patient_b = models.Patient(
                tenant_id=disconnected.id,
                name="Synthetic Patient B",
                age=28,
                phone="01000000002",
                medical_history="",
                notes="",
            )
            db.add_all([admin_a, doctor_a, guest_a, accountant_a, admin_b, patient_a, patient_b])
            await db.commit()
            return {
                "suffix": suffix,
                "tenant_a": connected.id,
                "tenant_b": disconnected.id,
                "admin_a": admin_a.username,
                "admin_a_id": admin_a.id,
                "doctor_a": doctor_a.username,
                "guest_a": guest_a.username,
                "accountant_a": accountant_a.username,
                "admin_b": admin_b.username,
                "patient_a": patient_a.id,
                "patient_b": patient_b.id,
                "account_sub": connected.google_account_sub,
            }


def _auth_header(username: str, tenant_id: int, role: str) -> dict[str, str]:
    token = create_access_token(data={"sub": username, "tenant_id": tenant_id, "role": role})
    return {"Authorization": f"Bearer {token}"}


class DriveDocumentCases:
    @pytest.fixture(autouse=True)
    def _configure_test_env(self, monkeypatch, tmp_path):
        monkeypatch.setenv("ENCRYPTION_KEY", get_encryption_manager()._key)
        monkeypatch.setenv("DENTIX_INSTALLATION_ID", "synthetic-bug02-installation")
        upload_root = tmp_path / "uploads"
        upload_root.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(file_service, "_get_upload_root", lambda: upload_root)
        monkeypatch.setattr(tenant_archive_availability, "_get_upload_root", lambda: upload_root)
        return upload_root

    @pytest.mark.asyncio
    async def test_connected_drive_durable_required_uploads_pdf_and_png_and_retrieves_after_relogin(
        self, monkeypatch, _configure_test_env
    ):
        upload_root = _configure_test_env
        monkeypatch.setenv("REQUIRE_DURABLE_UPLOADS", "1")
        fake_provider = _make_fake_provider_class()
        monkeypatch.setattr("backend.services.clinic_drive_provider.ClinicDriveProvider", fake_provider)

        from backend.services import drive_image_operations

        prepare_calls: list[str] = []
        real_prepare = drive_image_operations.prepare_image

        def _spy_prepare_image(original, declared_mime):
            prepare_calls.append(declared_mime)
            return real_prepare(original, declared_mime)

        monkeypatch.setattr(drive_image_operations, "prepare_image", _spy_prepare_image)

        seed = await _seed_connected_and_disconnected_clinics()
        png_bytes = _make_png("green")
        pdf_bytes = _make_pdf("bug02-consent-document")

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            headers_a = _auth_header(seed["admin_a"], seed["tenant_a"], "admin")

            # 1. Valid PDF succeeds through Drive even when durable uploads are mandatory (no 503).
            r_pdf = await client.post(
                "/api/v1/upload",
                params={"patient_id": seed["patient_a"]},
                files={"file": ("consent-form.pdf", pdf_bytes, "application/pdf")},
                headers={**headers_a, "Idempotency-Key": f"pdf-{seed['suffix']}"},
            )
            assert r_pdf.status_code == 200, r_pdf.text
            pdf_body = r_pdf.json()
            assert pdf_body["storage_status"] == "pending"
            assert pdf_body["file_type"] == "application/pdf"
            assert pdf_body["filename"] == "consent-form.pdf"
            assert pdf_body["file_path"].startswith("/api/v1/upload/drive/")
            assert "drive_original_id" not in pdf_body
            assert "drive_thumbnail_id" not in pdf_body
            pdf_uuid = pdf_body["file_path"].split("/drive/")[1].split("/content")[0]

            # Must NOT expose document as ready before Drive upload finishes.
            r_before = await client.get(pdf_body["file_path"], headers=headers_a)
            assert r_before.status_code == 404

            # 2. Valid PNG continues using Drive image + thumbnail pipeline.
            assert prepare_calls == []
            r_png = await client.post(
                "/api/v1/upload",
                params={"patient_id": seed["patient_a"]},
                files={"file": ("xray.png", png_bytes, "image/png")},
                headers={**headers_a, "Idempotency-Key": f"png-{seed['suffix']}"},
            )
            assert r_png.status_code == 200, r_png.text
            assert prepare_calls == ["image/png"]
            png_body = r_png.json()
            assert png_body["storage_status"] == "pending"
            png_uuid = png_body["file_path"].split("/drive/")[1].split("/content")[0]

            # No local fallback files were created.
            assert list(upload_root.rglob("*")) == []

            # 3. Run Drive upload worker for both attachments.
            await run_image_upload(
                tenant_id=seed["tenant_a"], operation_id=pdf_uuid, provider_factory=fake_provider
            )
            await run_image_upload(
                tenant_id=seed["tenant_a"], operation_id=png_uuid, provider_factory=fake_provider
            )

            # Verify PDF stored original only (no thumbnail), PNG stored original + thumbnail (3 objects total).
            assert len(fake_provider.files) == 3
            async with AsyncSessionLocal(context=RlsContext(tenant_id=seed["tenant_a"])) as db:
                pdf_row = (
                    await db.execute(
                        select(models.Attachment).where(models.Attachment.storage_uuid == pdf_uuid)
                    )
                ).scalar_one()
                png_row = (
                    await db.execute(
                        select(models.Attachment).where(models.Attachment.storage_uuid == png_uuid)
                    )
                ).scalar_one()
                assert pdf_row.storage_status == "ready"
                assert pdf_row.drive_original_id is not None
                assert pdf_row.drive_thumbnail_id is None
                assert pdf_row.thumbnail_sha256 is None
                assert pdf_row.original_sha256 == hashlib.sha256(pdf_bytes).hexdigest()
                assert pdf_row.original_size == len(pdf_bytes)
                assert png_row.storage_status == "ready"
                assert png_row.drive_original_id is not None
                assert png_row.drive_thumbnail_id is not None
                assert png_row.thumbnail_sha256 is not None

            # 4. Simulate page reload + re-login with fresh JWT, list & download both.
            fresh_headers = _auth_header(seed["admin_a"], seed["tenant_a"], "admin")
            r_list = await client.get(
                f"/api/v1/patients/{seed['patient_a']}/attachments", headers=fresh_headers
            )
            assert r_list.status_code == 200, r_list.text
            listed = r_list.json()["data"]
            assert len(listed) == 2
            assert all(item["storage_status"] == "ready" for item in listed)

            r_pdf_dl = await client.get(pdf_body["file_path"], headers=fresh_headers)
            assert r_pdf_dl.status_code == 200, r_pdf_dl.text
            assert r_pdf_dl.content == pdf_bytes
            assert r_pdf_dl.headers["content-type"] == "application/pdf"
            assert r_pdf_dl.headers["cache-control"] == "private, no-store"
            assert r_pdf_dl.headers["x-content-type-options"] == "nosniff"
            assert "consent-form.pdf" in r_pdf_dl.headers.get("content-disposition", "")

            # Document has no thumbnail variant -> clean 404.
            r_pdf_thumb = await client.get(
                pdf_body["file_path"], params={"variant": "thumbnail"}, headers=fresh_headers
            )
            assert r_pdf_thumb.status_code == 404

            r_png_dl = await client.get(png_body["file_path"], headers=fresh_headers)
            assert r_png_dl.status_code == 200
            assert r_png_dl.content == png_bytes
            r_png_thumb = await client.get(
                png_body["file_path"], params={"variant": "thumbnail"}, headers=fresh_headers
            )
            assert r_png_thumb.status_code == 200
            assert r_png_thumb.headers["content-type"] == "image/jpeg"

            # 5. Unauthorized clinic B, unassigned doctor, and insufficient-role accounts cannot read,
            #    download, check status, delete, or fetch thumbnails — even while bytes are hot in image_cache.
            headers_b = _auth_header(seed["admin_b"], seed["tenant_b"], "admin")
            headers_doc = _auth_header(seed["doctor_a"], seed["tenant_a"], "doctor")
            headers_guest = _auth_header(seed["guest_a"], seed["tenant_a"], "guest")
            headers_acct = _auth_header(seed["accountant_a"], seed["tenant_a"], "accountant")
            etag = r_pdf_dl.headers["etag"]

            for unauthorized in (headers_b, headers_doc):
                assert (await client.get(pdf_body["file_path"], headers={**unauthorized, "If-None-Match": etag})).status_code == 404
                assert (await client.get(pdf_body["file_path"], params={"variant": "thumbnail"}, headers=unauthorized)).status_code == 404
                assert (await client.get(png_body["file_path"], params={"variant": "thumbnail"}, headers=unauthorized)).status_code == 404
                assert (await client.get(f"/api/v1/upload/drive/{pdf_uuid}/status", headers=unauthorized)).status_code == 404
                assert (await client.delete(f"/api/v1/attachments/{pdf_body['id']}", headers=unauthorized)).status_code == 404

            assert (await client.get(pdf_body["file_path"], headers={**headers_guest, "If-None-Match": etag})).status_code == 403
            assert (await client.get(png_body["file_path"], params={"variant": "thumbnail"}, headers=headers_guest)).status_code == 403
            assert (await client.get(f"/api/v1/upload/drive/{pdf_uuid}/status", headers=headers_guest)).status_code == 403
            assert (await client.delete(f"/api/v1/attachments/{pdf_body['id']}", headers=headers_guest)).status_code == 403
            assert (await client.delete(f"/api/v1/attachments/{pdf_body['id']}", headers=headers_acct)).status_code == 403
            assert (
                await client.post(
                    "/api/v1/upload",
                    params={"patient_id": seed["patient_a"]},
                    files={"file": ("unauth.pdf", pdf_bytes, "application/pdf")},
                    headers=headers_acct,
                )
            ).status_code == 403

            # 6. Drive account identity mismatch blocks reads even from cache.
            async with AsyncSessionLocal(context=RlsContext(tenant_id=seed["tenant_a"])) as db:
                tenant = (
                    await db.execute(select(models.Tenant).where(models.Tenant.id == seed["tenant_a"]))
                ).scalar_one()
                tenant.google_account_sub = "different-google-sub"
                await db.commit()
            r_mismatch = await client.get(
                pdf_body["file_path"], headers={**fresh_headers, "If-None-Match": etag}
            )
            assert r_mismatch.status_code == 503


    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "filename,upload_mime,expected_mime,payload",
        [
            ("cbct-scan.dcm", "application/dicom", "application/dicom", _make_dicom("cbct")),
            ("cbct-browser-generic.dcm", "application/octet-stream", "application/dicom", _make_dicom("generic")),
            ("referral.doc", "application/msword", "application/msword", _make_ole2("word")),
            (
                "treatment-plan.docx",
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                _make_ooxml("docx", "plan"),
            ),
            ("lab-ledger.xls", "application/vnd.ms-excel", "application/vnd.ms-excel", _make_ole2("excel")),
            (
                "lab-sheet.xlsx",
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                _make_ooxml("xlsx", "sheet"),
            ),
        ],
        ids=["dcm", "dcm_octet_stream", "doc", "docx", "xls", "xlsx"],
    )
    async def test_additional_accepted_document_formats_roundtrip_via_drive(
        self, monkeypatch, filename, upload_mime, expected_mime, payload
    ):
        monkeypatch.setenv("REQUIRE_DURABLE_UPLOADS", "1")
        fake_provider = _make_fake_provider_class()
        monkeypatch.setattr("backend.services.clinic_drive_provider.ClinicDriveProvider", fake_provider)

        from backend.services import drive_image_operations

        prepare_calls: list[str] = []
        real_prepare = drive_image_operations.prepare_image

        def _spy_prepare_image(original, declared_mime):
            prepare_calls.append(declared_mime)
            return real_prepare(original, declared_mime)

        monkeypatch.setattr(drive_image_operations, "prepare_image", _spy_prepare_image)

        seed = await _seed_connected_and_disconnected_clinics()
        headers_a = _auth_header(seed["admin_a"], seed["tenant_a"], "admin")
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            res = await client.post(
                "/api/v1/upload",
                params={"patient_id": seed["patient_a"]},
                files={"file": (filename, payload, upload_mime)},
                headers={**headers_a, "Idempotency-Key": f"fmt-{uuid.uuid4().hex}"},
            )
            assert res.status_code == 200, res.text
            assert prepare_calls == []
            body = res.json()
            assert body["file_type"] == expected_mime
            assert body["storage_status"] == "pending"
            storage_uuid = body["file_path"].split("/drive/")[1].split("/content")[0]

            await run_image_upload(
                tenant_id=seed["tenant_a"], operation_id=storage_uuid, provider_factory=fake_provider
            )
            assert len(fake_provider.files) == 1

            dl = await client.get(body["file_path"], headers=headers_a)
            assert dl.status_code == 200, dl.text
            assert dl.content == payload
            assert dl.headers["content-type"] == expected_mime
            assert dl.headers.get("content-disposition", "").startswith("attachment;")
            assert filename in dl.headers.get("content-disposition", "")


    @pytest.mark.asyncio
    async def test_disconnected_needs_reconnect_spoofed_and_oversized_rejected_cleanly(
        self, monkeypatch, _configure_test_env
    ):
        upload_root = _configure_test_env
        monkeypatch.setenv("REQUIRE_DURABLE_UPLOADS", "1")
        fake_provider = _make_fake_provider_class()
        monkeypatch.setattr("backend.services.clinic_drive_provider.ClinicDriveProvider", fake_provider)

        seed = await _seed_connected_and_disconnected_clinics()
        pdf_bytes = _make_pdf("rejection-checks")
        png_bytes = _make_png("red")
        transport = ASGITransport(app=app)

        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Disconnected clinic with REQUIRE_DURABLE_UPLOADS=1 -> 503, no local file, no DB row.
            headers_b = _auth_header(seed["admin_b"], seed["tenant_b"], "admin")
            for fname, data, mime in (("a.pdf", pdf_bytes, "application/pdf"), ("a.png", png_bytes, "image/png")):
                r_disc = await client.post(
                    "/api/v1/upload",
                    params={"patient_id": seed["patient_b"]},
                    files={"file": (fname, data, mime)},
                    headers=headers_b,
                )
                assert r_disc.status_code == 503, r_disc.text
                assert r_disc.json()["detail"]["code"] == "google_drive_storage_required"

            async with AsyncSessionLocal(context=RlsContext(tenant_id=seed["tenant_b"])) as db:
                rows_b = (await db.execute(select(models.Attachment))).scalars().all()
                assert rows_b == []

            # 2. Spoofed & oversized files on connected clinic -> 400 before storage, no DB row.
            headers_a = _auth_header(seed["admin_a"], seed["tenant_a"], "admin")
            oversized_pdf = b"%PDF-1.4\n" + (b"A" * (file_service.MAX_FILE_SIZE_BYTES + 1))
            bad_uploads = [
                ("spoof.pdf", b"<html>not a pdf</html>", "application/pdf"),
                ("spoof.dcm", b"not-a-dicom-header", "application/dicom"),
                ("spoof.docx", b"plain text not zip", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
                ("spoof.xls", b"plain text not ole2", "application/vnd.ms-excel"),
                ("mismatch.pdf", _make_pdf("x"), "image/png"),
                ("script.svg", b"<svg/>", "image/svg+xml"),
                ("huge.pdf", oversized_pdf, "application/pdf"),
            ]
            for fname, data, mime in bad_uploads:
                r_bad = await client.post(
                    "/api/v1/upload",
                    params={"patient_id": seed["patient_a"]},
                    files={"file": (fname, data, mime)},
                    headers=headers_a,
                )
                assert r_bad.status_code == 400, f"{fname} should be 400, got {r_bad.status_code}: {r_bad.text}"

            # 3. needs_reconnect clinic -> clear 400 rejection (never 503, never 200, never local fallback).
            async with AsyncSessionLocal(context=RlsContext(tenant_id=seed["tenant_a"])) as db:
                tenant = (
                    await db.execute(select(models.Tenant).where(models.Tenant.id == seed["tenant_a"]))
                ).scalar_one()
                tenant.google_connection_status = "needs_reconnect"
                await db.commit()

            for fname, data, mime in (("doc.pdf", pdf_bytes, "application/pdf"), ("img.png", png_bytes, "image/png")):
                r_rec = await client.post(
                    "/api/v1/upload",
                    params={"patient_id": seed["patient_a"]},
                    files={"file": (fname, data, mime)},
                    headers=headers_a,
                )
                assert r_rec.status_code == 400, r_rec.text

            async with AsyncSessionLocal(context=RlsContext(tenant_id=seed["tenant_a"])) as db:
                rows_a = (await db.execute(select(models.Attachment))).scalars().all()
                assert rows_a == []
            assert fake_provider.uploads == 0
            assert list(upload_root.rglob("*")) == []


    @pytest.mark.asyncio
    async def test_document_idempotency_interruption_retry_and_permanent_failure(self, monkeypatch):
        monkeypatch.setenv("REQUIRE_DURABLE_UPLOADS", "1")
        fake_provider = _make_fake_provider_class()
        monkeypatch.setattr("backend.services.clinic_drive_provider.ClinicDriveProvider", fake_provider)

        seed = await _seed_connected_and_disconnected_clinics()
        headers_a = _auth_header(seed["admin_a"], seed["tenant_a"], "admin")
        pdf_bytes = _make_pdf("idempotent-retry")
        other_pdf = _make_pdf("different-payload")
        key = f"doc-idem-{seed['suffix']}"

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # Same Idempotency-Key + same file -> single attachment.
            r1 = await client.post(
                "/api/v1/upload",
                params={"patient_id": seed["patient_a"]},
                files={"file": ("report.pdf", pdf_bytes, "application/pdf")},
                headers={**headers_a, "Idempotency-Key": key},
            )
            r2 = await client.post(
                "/api/v1/upload",
                params={"patient_id": seed["patient_a"]},
                files={"file": ("report.pdf", pdf_bytes, "application/pdf")},
                headers={**headers_a, "Idempotency-Key": key},
            )
            assert r1.status_code == 200 and r2.status_code == 200
            assert r1.json()["id"] == r2.json()["id"]
            storage_uuid = r1.json()["file_path"].split("/drive/")[1].split("/content")[0]

            # Same Idempotency-Key + different content -> rejected 422.
            r_conflict = await client.post(
                "/api/v1/upload",
                params={"patient_id": seed["patient_a"]},
                files={"file": ("report.pdf", other_pdf, "application/pdf")},
                headers={**headers_a, "Idempotency-Key": key},
            )
            assert r_conflict.status_code == 422

            # Simulate transient interruption during upload -> stays pending, then retry succeeds with 1 file.
            fake_provider.fail_next_upload = "transient"
            with pytest.raises(RuntimeError):
                await run_image_upload(
                    tenant_id=seed["tenant_a"], operation_id=storage_uuid, provider_factory=fake_provider
                )
            r_status_pending = await client.get(f"/api/v1/upload/drive/{storage_uuid}/status", headers=headers_a)
            assert r_status_pending.status_code == 200
            assert r_status_pending.json()["data"]["status"] == "pending"
            assert r_status_pending.json()["data"]["message"]

            await run_image_upload(
                tenant_id=seed["tenant_a"], operation_id=storage_uuid, provider_factory=fake_provider
            )
            assert len(fake_provider.files) == 1
            r_dl = await client.get(r1.json()["file_path"], headers=headers_a)
            assert r_dl.status_code == 200 and r_dl.content == pdf_bytes

            # Permanent quota failure -> marked failed (never ready), clear error status, no readable content.
            r_fail = await client.post(
                "/api/v1/upload",
                params={"patient_id": seed["patient_a"]},
                files={"file": ("quota.pdf", other_pdf, "application/pdf")},
                headers={**headers_a, "Idempotency-Key": f"doc-quota-{seed['suffix']}"},
            )
            assert r_fail.status_code == 200
            fail_uuid = r_fail.json()["file_path"].split("/drive/")[1].split("/content")[0]
            fake_provider.fail_next_upload = "quota"
            with pytest.raises(RuntimeError):
                await run_image_upload(
                    tenant_id=seed["tenant_a"], operation_id=fail_uuid, provider_factory=fake_provider
                )
            r_fail_stat = await client.get(f"/api/v1/upload/drive/{fail_uuid}/status", headers=headers_a)
            assert r_fail_stat.status_code == 200
            assert r_fail_stat.json()["data"]["status"] == "failed"
            assert r_fail_stat.json()["data"]["message"]
            assert (await client.get(r_fail.json()["file_path"], headers=headers_a)).status_code == 404


    @pytest.mark.asyncio
    async def test_legacy_and_drive_documents_coexist_across_backup_restore_and_isolated_delete(
        self, monkeypatch, _configure_test_env
    ):
        upload_root = _configure_test_env
        fake_provider = _make_fake_provider_class()
        monkeypatch.setattr("backend.services.clinic_drive_provider.ClinicDriveProvider", fake_provider)
        monkeypatch.setattr(tenant_archive_availability, "ClinicDriveProvider", fake_provider)

        seed = await _seed_connected_and_disconnected_clinics()
        headers_a = _auth_header(seed["admin_a"], seed["tenant_a"], "admin")
        legacy_pdf = _make_pdf("legacy-local-doc")
        drive_pdf = _make_pdf("drive-doc-to-delete")
        drive_png = _make_png("yellow")

        # Seed one legacy local PDF on disk + DB row.
        legacy_rel = f"tenant_{seed['tenant_a']}/legacy-{seed['suffix']}.pdf"
        legacy_disk = upload_root / legacy_rel
        legacy_disk.parent.mkdir(parents=True, exist_ok=True)
        legacy_disk.write_bytes(legacy_pdf)
        async with AsyncSessionLocal(context=RlsContext(tenant_id=seed["tenant_a"])) as db:
            db.add(
                models.Attachment(
                    tenant_id=seed["tenant_a"],
                    patient_id=seed["patient_a"],
                    filename="legacy.pdf",
                    file_path=legacy_rel,
                    file_type="application/pdf",
                    storage_provider="legacy",
                    storage_status="ready",
                )
            )
            await db.commit()

        monkeypatch.setenv("REQUIRE_DURABLE_UPLOADS", "1")
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            r_pdf = await client.post(
                "/api/v1/upload",
                params={"patient_id": seed["patient_a"]},
                files={"file": ("drive.pdf", drive_pdf, "application/pdf")},
                headers={**headers_a, "Idempotency-Key": f"coexist-pdf-{seed['suffix']}"},
            )
            r_png = await client.post(
                "/api/v1/upload",
                params={"patient_id": seed["patient_a"]},
                files={"file": ("drive.png", drive_png, "image/png")},
                headers={**headers_a, "Idempotency-Key": f"coexist-png-{seed['suffix']}"},
            )
            assert r_pdf.status_code == 200 and r_png.status_code == 200
            pdf_uuid = r_pdf.json()["file_path"].split("/drive/")[1].split("/content")[0]
            png_uuid = r_png.json()["file_path"].split("/drive/")[1].split("/content")[0]

            await run_image_upload(
                tenant_id=seed["tenant_a"], operation_id=pdf_uuid, provider_factory=fake_provider
            )
            await run_image_upload(
                tenant_id=seed["tenant_a"], operation_id=png_uuid, provider_factory=fake_provider
            )

            # Backup export, archive validation, availability check, and restore all succeed for legacy + Drive PNG + Drive PDF.
            context = set_current_tenant_id(seed["tenant_a"])
            try:
                async with AsyncSessionLocal(context=RlsContext(tenant_id=seed["tenant_a"])) as db:
                    from backend.services.tenant_archive_availability import attachment_availability
                    from backend.services.tenant_archive_export import export_clinic_archive_data
                    from backend.services.tenant_archive_identity import resolve_staff_mapping
                    from backend.services.tenant_archive_import import replace_clinic_business_data
                    from backend.services.tenant_archive_registry import (
                        validate_archive_references,
                        validate_archive_sections,
                        validate_archive_values,
                    )

                    exported = await export_clinic_archive_data(db, seed["tenant_a"])
                    data = validate_archive_sections(exported, tenant_id=seed["tenant_a"])
                    validate_archive_values(data)
                    validate_archive_references(data, tenant_id=seed["tenant_a"])
                    availability = await attachment_availability(
                        db, tenant_id=seed["tenant_a"], rows=data["attachments"]
                    )
                    assert availability["total"] == 3
                    assert availability["available"] == 3
                    assert availability["missing"] == 0

                    staff = await resolve_staff_mapping(db, seed["tenant_a"], data["staff_references"])
                    _, mapping = await replace_clinic_business_data(
                        db, tenant_id=seed["tenant_a"], data=data, staff_mapping=staff
                    )
                    await db.commit()
                    restored_pdf = (
                        await db.execute(
                            select(models.Attachment).where(models.Attachment.storage_uuid == pdf_uuid)
                        )
                    ).scalar_one()
                    restored_pdf_id = restored_pdf.id
                    assert restored_pdf.patient_id == mapping["patients"][seed["patient_a"]]
            finally:
                clear_tenant_context(tenant_token=context)

            # Fresh login retrieves legacy PDF, Drive PDF, and Drive PNG after restore.
            fresh = _auth_header(seed["admin_a"], seed["tenant_a"], "admin")
            assert (await client.get(f"/api/v1/upload/file/{legacy_rel}", headers=fresh)).content == legacy_pdf
            assert (await client.get(r_pdf.json()["file_path"], headers=fresh)).content == drive_pdf
            assert (await client.get(r_png.json()["file_path"], headers=fresh)).content == drive_png

            # Delete ONLY the Drive PDF -> verify PNG (2 Drive files) and legacy PDF remain intact.
            r_del = await client.delete(f"/api/v1/attachments/{restored_pdf_id}", headers=fresh)
            assert r_del.status_code == 200, r_del.text
            assert r_del.json()["storage_status"] == "deleting"
            async with AsyncSessionLocal(context=RlsContext(tenant_id=seed["tenant_a"])) as db:
                del_op = (
                    await db.execute(
                        select(models.TenantDataOperation).where(
                            models.TenantDataOperation.tenant_id == seed["tenant_a"],
                            models.TenantDataOperation.kind == "drive_image_delete",
                            models.TenantDataOperation.request_key == pdf_uuid,
                        )
                    )
                ).scalar_one()
                del_op_id = del_op.id

            await run_image_deletion(
                tenant_id=seed["tenant_a"], operation_id=del_op_id, provider_factory=fake_provider
            )
            assert len(fake_provider.files) == 2
            assert (await client.get(r_pdf.json()["file_path"], headers=fresh)).status_code == 404
            assert (await client.get(r_png.json()["file_path"], headers=fresh)).content == drive_png
            assert (await client.get(f"/api/v1/upload/file/{legacy_rel}", headers=fresh)).content == legacy_pdf
            image_cache.invalidate(tenant_id=seed["tenant_a"])


    @pytest.mark.asyncio
    async def test_v2_permission_revocation_blocks_queued_upload_and_post_cache_download(
        self,
    monkeypatch,
    ):
        monkeypatch.setenv("REQUIRE_DURABLE_UPLOADS", "1")
        fake_provider = _make_fake_provider_class()
        monkeypatch.setattr("backend.services.clinic_drive_provider.ClinicDriveProvider", fake_provider)

        seed = await _seed_connected_and_disconnected_clinics()
        suffix = seed["suffix"]
        async with AsyncSessionLocal(context=RlsContext(tenant_id=None)) as session:
            async with session.bypass_rls() as db:
                receptionist = models.User(
                    tenant_id=seed["tenant_a"],
                    username=f"recep_a_{suffix}",
                    email=f"recep_a_{suffix}@example.invalid",
                    hashed_password="synthetic-hash",
                    role="receptionist",
                    is_active=True,
                )
                assigned_doc = models.User(
                    tenant_id=seed["tenant_a"],
                    username=f"doc_assigned_{suffix}",
                    email=f"doc_assigned_{suffix}@example.invalid",
                    hashed_password="synthetic-hash",
                    role="doctor",
                    patient_visibility_mode="all_assigned",
                    is_active=True,
                )
                db.add_all([receptionist, assigned_doc])
                await db.flush()
                patient = (
                    await db.execute(select(models.Patient).where(models.Patient.id == seed["patient_a"]))
                ).scalar_one()
                patient.assigned_doctor_id = assigned_doc.id
                await db.commit()
                recep_id, recep_username = receptionist.id, receptionist.username
                doc_id, doc_username = assigned_doc.id, assigned_doc.username

        headers_admin = _auth_header(seed["admin_a"], seed["tenant_a"], "admin")
        headers_recep = _auth_header(recep_username, seed["tenant_a"], "receptionist")
        headers_doc = _auth_header(doc_username, seed["tenant_a"], "doctor")
        headers_unassigned_doc = _auth_header(seed["doctor_a"], seed["tenant_a"], "doctor")
        headers_other_tenant = _auth_header(seed["admin_b"], seed["tenant_b"], "admin")

        queued_pdf = _make_pdf("queued-before-revocation")
        cached_pdf = _make_pdf("cached-before-revocation")

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Receptionist queues a document upload while authorized (role default grants PATIENT_UPDATE).
            r_stage = await client.post(
                "/api/v1/upload",
                params={"patient_id": seed["patient_a"]},
                files={"file": ("recep-queued.pdf", queued_pdf, "application/pdf")},
                headers={**headers_recep, "Idempotency-Key": f"rev-queue-{suffix}"},
            )
            assert r_stage.status_code == 200, r_stage.text
            queued_uuid = r_stage.json()["file_path"].split("/drive/")[1].split("/content")[0]

            # Revoke receptionist's patients write access via v2 module overrides BEFORE worker runs.
            async with AsyncSessionLocal(context=RlsContext(tenant_id=seed["tenant_a"])) as db:
                recep_row = (
                    await db.execute(select(models.User).where(models.User.id == recep_id))
                ).scalar_one()
                recep_row.permissions = json.dumps({"version": 2, "modules": {"patients": "read"}})
                await db.commit()

            # Worker pre-upload check MUST honor v2 overrides and fail with permission error (zero Drive uploads).
            with pytest.raises(RuntimeError):
                await run_image_upload(
                    tenant_id=seed["tenant_a"], operation_id=queued_uuid, provider_factory=fake_provider
                )
            assert fake_provider.uploads == 0
            assert len(fake_provider.files) == 0
            async with AsyncSessionLocal(context=RlsContext(tenant_id=seed["tenant_a"])) as db:
                op = (
                    await db.execute(
                        select(models.TenantDataOperation).where(
                            models.TenantDataOperation.tenant_id == seed["tenant_a"],
                            models.TenantDataOperation.id == queued_uuid,
                        )
                    )
                ).scalar_one()
                att = (
                    await db.execute(
                        select(models.Attachment).where(models.Attachment.storage_uuid == queued_uuid)
                    )
                ).scalar_one()
                assert op.status == "failed"
                assert op.error_code == "permission"
                assert op.encrypted_payload is None
                assert att.storage_status == "failed"

            # 2. Admin uploads a PDF to Drive and completes it; assigned doctor reads it to warm image_cache.
            r_ready = await client.post(
                "/api/v1/upload",
                params={"patient_id": seed["patient_a"]},
                files={"file": ("cached-doc.pdf", cached_pdf, "application/pdf")},
                headers={**headers_admin, "Idempotency-Key": f"rev-cache-{suffix}"},
            )
            assert r_ready.status_code == 200, r_ready.text
            ready_path = r_ready.json()["file_path"]
            ready_uuid = ready_path.split("/drive/")[1].split("/content")[0]
            await run_image_upload(
                tenant_id=seed["tenant_a"], operation_id=ready_uuid, provider_factory=fake_provider
            )

            r_warm = await client.get(ready_path, headers=headers_doc)
            assert r_warm.status_code == 200, r_warm.text
            assert r_warm.content == cached_pdf
            assert fake_provider.reads == 1
            etag = r_warm.headers["etag"]

            # Simulate v2 permission revocation landing AFTER cache read and BEFORE post-cache reauthorization.
            real_get_or_load = image_cache.get_or_load
            revoked_during_read = False

            async def _revoke_after_cache_read(key, loader):
                nonlocal revoked_during_read
                data = await real_get_or_load(key, loader)
                if not revoked_during_read:
                    revoked_during_read = True
                    async with AsyncSessionLocal(context=RlsContext(tenant_id=seed["tenant_a"])) as db:
                        doc_row = (
                            await db.execute(select(models.User).where(models.User.id == doc_id))
                        ).scalar_one()
                        doc_row.permissions = json.dumps({"version": 2, "modules": {"patients": "none"}})
                        await db.commit()
                return data

            monkeypatch.setattr(image_cache, "get_or_load", _revoke_after_cache_read)
            r_after_cache = await client.get(ready_path, headers=headers_doc)
            assert revoked_during_read is True
            assert r_after_cache.status_code == 404, r_after_cache.text
            assert cached_pdf not in r_after_cache.content

            # Subsequent requests with hot cache & ETag are also blocked (403 from require_permission).
            monkeypatch.setattr(image_cache, "get_or_load", real_get_or_load)
            r_next = await client.get(ready_path, headers={**headers_doc, "If-None-Match": etag})
            assert r_next.status_code == 403

            # 3. Re-granting v2 patients:read restores assigned doctor access while preserving visibility & tenancy.
            async with AsyncSessionLocal(context=RlsContext(tenant_id=seed["tenant_a"])) as db:
                doc_row = (
                    await db.execute(select(models.User).where(models.User.id == doc_id))
                ).scalar_one()
                doc_row.permissions = json.dumps({"version": 2, "modules": {"patients": "read"}})
                await db.commit()
            r_restored = await client.get(ready_path, headers=headers_doc)
            assert r_restored.status_code == 200 and r_restored.content == cached_pdf
            assert (await client.get(ready_path, headers=headers_unassigned_doc)).status_code == 404
            assert (await client.get(ready_path, headers=headers_other_tenant)).status_code == 404
            image_cache.invalidate(tenant_id=seed["tenant_a"])


    @pytest.mark.asyncio
    async def test_restore_validation_and_availability_restrict_thumbnail_exemption_to_supported_documents(
        self, monkeypatch, _configure_test_env
    ):
        from backend.services.tenant_archive import ArchiveError
        from backend.services.tenant_archive_attachments import validate_attachment_metadata
        from backend.services.tenant_archive_availability import attachment_availability

        upload_root = _configure_test_env
        fake_provider = _make_fake_provider_class()
        monkeypatch.setattr(tenant_archive_availability, "ClinicDriveProvider", fake_provider)

        seed = await _seed_connected_and_disconnected_clinics()
        tenant_id = seed["tenant_a"]
        folder_id = f"folder-{seed['suffix']}"
        installation = "synthetic-bug02-installation"
        sub = seed["account_sub"]

        def _register_drive_row(
            *,
            file_type,
            include_thumb: bool = False,
            thumb_id: str | None = None,
            thumb_sha: str | None = None,
            upload_remote_thumb: bool = False,
        ) -> dict:
            suuid = str(uuid.uuid4())
            orig_bytes = f"synthetic-payload-{suuid}".encode("ascii")
            orig_sha = hashlib.sha256(orig_bytes).hexdigest()
            orig_id = f"orig-{uuid.uuid4().hex[:12]}"
            fake_provider.files[orig_id] = {
                "file_id": orig_id,
                "folder_id": folder_id,
                "tenant_id": tenant_id,
                "installation_id": installation,
                "storage_uuid": suuid,
                "variant": "original",
                "digest": orig_sha,
                "content": orig_bytes,
            }
            if include_thumb:
                t_bytes = f"synthetic-thumb-{suuid}".encode("ascii")
                thumb_sha = hashlib.sha256(t_bytes).hexdigest()
                thumb_id = f"thumb-{uuid.uuid4().hex[:12]}"
                upload_remote_thumb = True
            if upload_remote_thumb and thumb_id and thumb_sha:
                fake_provider.files[thumb_id] = {
                    "file_id": thumb_id,
                    "folder_id": folder_id,
                    "tenant_id": tenant_id,
                    "installation_id": installation,
                    "storage_uuid": suuid,
                    "variant": "thumbnail",
                    "digest": thumb_sha,
                    "content": b"thumb-bytes",
                }
            return {
                "storage_provider": "google_drive",
                "storage_uuid": suuid,
                "storage_status": "ready",
                "file_path": f"/api/v1/upload/drive/{suuid}/content",
                "file_type": file_type,
                "google_account_sub": sub,
                "drive_original_id": orig_id,
                "original_sha256": orig_sha,
                "drive_thumbnail_id": thumb_id,
                "thumbnail_sha256": thumb_sha,
                "original_size": len(orig_bytes),
            }

        # 1. Arbitrary / unknown non-image MIME types without a thumbnail MUST fail both metadata & availability.
        unsupported_mimes = [
            "application/octet-stream",
            "text/html",
            "text/plain",
            "application/x-unknown",
            "image/svg+xml",
            "application/zip",
            "image/png",
            "image/jpeg",
            None,
            "",
        ]
        async with AsyncSessionLocal(context=RlsContext(tenant_id=tenant_id)) as db:
            for bad_mime in unsupported_mimes:
                row = _register_drive_row(file_type=bad_mime, include_thumb=False)
                with pytest.raises(ArchiveError):
                    validate_attachment_metadata({"attachments": [row]}, tenant_id)
                avail = await attachment_availability(db, tenant_id=tenant_id, rows=[row])
                assert avail["available"] == 0, f"{bad_mime!r} should not be available without thumbnail"
                assert avail["missing"] == 1, f"{bad_mime!r} should be missing without thumbnail"
                assert avail["diagnostics"] == [
                    {"storage_provider": "google_drive", "reason": "missing_or_checksum_mismatch", "count": 1}
                ]

            # 2. All recognized supported document MIMEs without thumbnail pass both validation & availability.
            supported_doc_mimes = [
                "application/pdf",
                "application/dicom",
                "application/msword",
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                "application/vnd.ms-excel",
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            ]
            for doc_mime in supported_doc_mimes:
                row = _register_drive_row(file_type=doc_mime, include_thumb=False)
                validate_attachment_metadata({"attachments": [row]}, tenant_id)
                avail = await attachment_availability(db, tenant_id=tenant_id, rows=[row])
                assert avail["available"] == 1 and avail["missing"] == 0, f"{doc_mime} should be available"

            # Partial thumbnail metadata on a supported document still fails strictly.
            partial_doc = _register_drive_row(
                file_type="application/pdf",
                include_thumb=False,
                thumb_id="partial-thumb-id",
                thumb_sha=None,
            )
            with pytest.raises(ArchiveError):
                validate_attachment_metadata({"attachments": [partial_doc]}, tenant_id)
            avail_partial = await attachment_availability(db, tenant_id=tenant_id, rows=[partial_doc])
            assert avail_partial["available"] == 0 and avail_partial["missing"] == 1

            # 3. Legacy Drive images & old references with valid thumbnails, plus legacy local/cloud refs, still work.
            valid_img = _register_drive_row(file_type="image/png", include_thumb=True)
            valid_old_null_type = _register_drive_row(file_type=None, include_thumb=True)
            legacy_rel = f"tenant_{tenant_id}/old-ref-{seed['suffix']}.png"
            legacy_disk = upload_root / legacy_rel
            legacy_disk.parent.mkdir(parents=True, exist_ok=True)
            legacy_disk.write_bytes(_make_png("blue"))
            legacy_local_row = {"storage_provider": "legacy", "file_path": legacy_rel}
            legacy_cloud_row = {
                "storage_provider": "legacy",
                "file_path": f"https://res.cloudinary.com/example/image/upload/tenant_{tenant_id}/old.png",
            }
            mixed = [valid_img, valid_old_null_type, legacy_local_row, legacy_cloud_row]
            validate_attachment_metadata({"attachments": mixed}, tenant_id)
            avail_mixed = await attachment_availability(db, tenant_id=tenant_id, rows=mixed)
            assert avail_mixed["total"] == 4
            assert avail_mixed["available"] == 3
            assert avail_mixed["unverified"] == 1
            assert avail_mixed["missing"] == 0


    @pytest.mark.asyncio
    async def test_idempotent_retry_after_attachment_deletion_fails_safely_without_duplicate(
        self,
    monkeypatch,
    ):
        monkeypatch.setenv("REQUIRE_DURABLE_UPLOADS", "1")
        fake_provider = _make_fake_provider_class()
        monkeypatch.setattr("backend.services.clinic_drive_provider.ClinicDriveProvider", fake_provider)

        seed = await _seed_connected_and_disconnected_clinics()
        headers_a = _auth_header(seed["admin_a"], seed["tenant_a"], "admin")
        pdf_bytes = _make_pdf("delete-then-retry")
        png_bytes = _make_png("purple")

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            for label, fname, payload, mime in (
                ("pdf", "deleted-doc.pdf", pdf_bytes, "application/pdf"),
                ("png", "deleted-img.png", png_bytes, "image/png"),
            ):
                idem_key = f"del-retry-{label}-{seed['suffix']}"
                r_up = await client.post(
                    "/api/v1/upload",
                    params={"patient_id": seed["patient_a"]},
                    files={"file": (fname, payload, mime)},
                    headers={**headers_a, "Idempotency-Key": idem_key},
                )
                assert r_up.status_code == 200, r_up.text
                att_id = r_up.json()["id"]
                suuid = r_up.json()["file_path"].split("/drive/")[1].split("/content")[0]

                await run_image_upload(
                    tenant_id=seed["tenant_a"], operation_id=suuid, provider_factory=fake_provider
                )
                r_del = await client.delete(f"/api/v1/attachments/{att_id}", headers=headers_a)
                assert r_del.status_code == 200, r_del.text
                async with AsyncSessionLocal(context=RlsContext(tenant_id=seed["tenant_a"])) as db:
                    del_op = (
                        await db.execute(
                            select(models.TenantDataOperation).where(
                                models.TenantDataOperation.tenant_id == seed["tenant_a"],
                                models.TenantDataOperation.kind == "drive_image_delete",
                                models.TenantDataOperation.request_key == suuid,
                            )
                        )
                    ).scalar_one()
                    del_op_id = del_op.id
                await run_image_deletion(
                    tenant_id=seed["tenant_a"], operation_id=del_op_id, provider_factory=fake_provider
                )

                # Retry with the exact same Idempotency-Key and payload after deletion:
                # MUST NOT 500 or create a duplicate attachment/operation.
                r_retry = await client.post(
                    "/api/v1/upload",
                    params={"patient_id": seed["patient_a"]},
                    files={"file": (fname, payload, mime)},
                    headers={**headers_a, "Idempotency-Key": idem_key},
                )
                assert r_retry.status_code == 422, f"{label}: expected 422, got {r_retry.status_code}: {r_retry.text}"
                detail = r_retry.json().get("detail", "")
                assert isinstance(detail, str) and detail
                assert "NoResultFound" not in detail and "Traceback" not in detail

                async with AsyncSessionLocal(context=RlsContext(tenant_id=seed["tenant_a"])) as db:
                    remaining_atts = (
                        await db.execute(
                            select(models.Attachment).where(
                                models.Attachment.tenant_id == seed["tenant_a"],
                                models.Attachment.patient_id == seed["patient_a"],
                            )
                        )
                    ).scalars().all()
                    upload_ops = (
                        await db.execute(
                            select(models.TenantDataOperation).where(
                                models.TenantDataOperation.tenant_id == seed["tenant_a"],
                                models.TenantDataOperation.kind == "drive_image_upload",
                                models.TenantDataOperation.request_key == idem_key,
                            )
                        )
                    ).scalars().all()
                    assert remaining_atts == []
                    assert len(upload_ops) == 1

            # Uploading with a fresh Idempotency-Key after deletion still works normally.
            r_fresh = await client.post(
                "/api/v1/upload",
                params={"patient_id": seed["patient_a"]},
                files={"file": ("fresh-doc.pdf", pdf_bytes, "application/pdf")},
                headers={**headers_a, "Idempotency-Key": f"fresh-after-del-{seed['suffix']}"},
            )
            assert r_fresh.status_code == 200, r_fresh.text


__all__ = ["DriveDocumentCases"]
