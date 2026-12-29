"""PR439 PG15 integration tests for storage outage refusal and cold restore attachments (T-013, T-064).

Covers original acceptance criteria and prior gaps:
1. T-013 live HTTP upload outage refusal (real FastAPI routing, cookie/CSRF auth,
   local loopback HTTP server for Cloudinary endpoint errors / missing secure_url /
   connection refused, unconfigured REQUIRE_DURABLE_UPLOADS=1, and Google Drive
   staged upload failure/partial failure leaving status='failed', never 'ready').
   Zero external network calls, zero monkeypatching of cloudinary.uploader.upload,
   zero mocks returning success.
2. T-013 post-real-restore missing-object diagnostics via live HTTP upload,
   archive export, preview, confirm, real run_confirmed_restore on PG15, file
   unlink on disk, HTTP 404 vs 200 verification, live HTTP /preview diagnostics,
   direct attachment_availability, and verify_restored_attachments fail-closed
   then repaired verification.
3. T-064 cold restore into a brand-new disposable PG15 standby cluster using a
   real encrypted .dentix archive and real local filesystem object stores
   (Google Drive radiographs + legacy PDF), verifying missing/truncated/tampered
   negative controls fail closed before reopening and pass after repair.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import http.server
import io
import json
import threading
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import cloudinary
import httpx
import psycopg2
import pytest
from PIL import Image
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend import models
from backend.ci_tests.test_phase0_red_regressions_pg import (
    SYNTH_PASSWORD,
    _get_password_hash,
    _login_client,
    _restricted_read,
    _run_async,
    _seed_clinic,
    _seed_patient,
    _seed_payment,
    _seed_treatment,
    _system_exec,
    _verify_pg15_and_roles,
)
from backend.core.security import get_encryption_manager
from backend.database import AsyncSessionLocal, RlsContext
from backend.services import file_service as file_service_mod
from backend.services import tenant_archive_availability as availability_mod
from backend.services.clinic_drive_provider import DriveFailure
from backend.services.cold_restore_verifier import verify_restored_attachments
from backend.services.drive_image_operations import run_image_upload
from backend.services.number_counter_service import (
    KIND_PATIENT_FILE,
    KIND_PAYMENT_RECEIPT,
    advance_counter_floor,
    reserve_next_number,
)
from backend.services.tenant_archive import ArchiveError, decode_archive
from backend.services.tenant_archive_availability import attachment_availability
from backend.services.tenant_archive_identity import (
    DISABLED_HISTORICAL_PASSWORD,
    HISTORICAL_STAFF_ROLE,
    resolve_staff_mapping,
)
from backend.services.tenant_backup_config import supported_archive_revisions
from backend.services.tenant_restore_coordinator import run_confirmed_restore
from backend.services.tenant_restore_preview import (
    confirm_restore_preview,
    create_restore_preview,
)
from scripts.ops.synthetic_pg_harness import DisposablePostgresCluster

_BACKUP_KEY = b"d" * 32
_BACKUP_KEYS = {"current": _BACKUP_KEY}
_BACKUP_KEY_B64 = base64.urlsafe_b64encode(_BACKUP_KEY).decode("ascii")
_CLOUDINARY_KEYS = (
    "CLOUDINARY_CLOUD_NAME",
    "CLOUDINARY_API_KEY",
    "CLOUDINARY_API_SECRET",
)


@pytest.fixture(scope="module")
def pg15_env():
    """Fail-closed PostgreSQL 15 + restricted-role environment handle."""
    return _verify_pg15_and_roles()


class _OwnerAsyncSession(AsyncSession):
    @asynccontextmanager
    async def bypass_rls(self):
        yield self


def _async_url(sync_url: str) -> str:
    return sync_url.replace("postgresql://", "postgresql+asyncpg://", 1)


def _make_png_bytes(width: int, height: int, rgb: tuple[int, int, int], seed: int) -> bytes:
    """Create a valid RGB PNG with deterministic unique pixel variance per seed."""
    img = Image.new("RGB", (width, height), rgb)
    pixels = img.load()
    for y in range(height):
        for x in range(width):
            r = (rgb[0] + seed * 17 + x * 3 + y * 5) % 256
            g = (rgb[1] + seed * 29 + x * 7 + y * 2) % 256
            b = (rgb[2] + seed * 43 + x * 11 + y * 13) % 256
            pixels[x, y] = (r, g, b)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_pdf_bytes(marker: str) -> bytes:
    """Create minimal valid PDF bytes containing a deterministic synthetic marker."""
    body = (
        "%PDF-1.4\n"
        f"% synthetic-dentix-pr439-{marker}\n"
        "1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
        "2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n"
        "3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] >> endobj\n"
        "xref\n0 4\n"
        "0000000000 65535 f \n"
        "0000000010 00000 n \n"
        "0000000060 00000 n \n"
        "0000000117 00000 n \n"
        "trailer << /Size 4 /Root 1 0 R >>\n"
        "startxref\n190\n%%EOF\n"
    )
    return body.encode("ascii")


def _patch_isolated_upload_root(monkeypatch: pytest.MonkeyPatch, upload_root: Path) -> None:
    """Redirect both file_service and availability checks to an isolated tmp directory."""
    upload_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(file_service_mod, "_get_upload_root", lambda: upload_root)
    monkeypatch.setattr(availability_mod, "_get_upload_root", lambda: upload_root)


def _configure_backup_env(monkeypatch: pytest.MonkeyPatch, *, installation_id: str) -> None:
    monkeypatch.setenv("TENANT_BACKUP_KEY_ID", "current")
    monkeypatch.setenv("TENANT_BACKUP_ENCRYPTION_KEY", _BACKUP_KEY_B64)
    monkeypatch.setenv("TENANT_BACKUP_PREVIOUS_KEYS_JSON", "{}")
    monkeypatch.setenv("DENTIX_INSTALLATION_ID", installation_id)


def _snapshot_cloudinary_config() -> dict[str, Any]:
    cfg = cloudinary.config()
    return {
        "cloud_name": cfg.cloud_name,
        "api_key": cfg.api_key,
        "api_secret": cfg.api_secret,
        "upload_prefix": cfg.upload_prefix,
        "secure": cfg.secure,
    }


def _restore_cloudinary_config(snapshot: dict[str, Any]) -> None:
    cloudinary.config(
        cloud_name=snapshot["cloud_name"],
        api_key=snapshot["api_key"],
        api_secret=snapshot["api_secret"],
        upload_prefix=snapshot["upload_prefix"],
        secure=snapshot["secure"],
    )


def _clear_cloudinary_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in _CLOUDINARY_KEYS:
        monkeypatch.delenv(key, raising=False)
    cloudinary.config(
        cloud_name=None,
        api_key=None,
        api_secret=None,
        upload_prefix=None,
        secure=True,
    )


class _LocalLoopbackCloudinaryServer:
    """Real loopback HTTP server simulating Cloudinary outages with zero external traffic."""

    def __init__(self, mode: str = "http_503") -> None:
        self.mode = mode
        self.requests: list[tuple[str, str, int]] = []
        self._lock = threading.Lock()
        owner = self

        class _Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length") or "0")
                if length > 0:
                    self.rfile.read(length)
                with owner._lock:
                    owner.requests.append((self.command, self.path, length))
                if owner.mode == "http_503":
                    payload = json.dumps(
                        {"error": {"message": "synthetic cloud storage outage"}}
                    ).encode("utf-8")
                    self.send_response(503)
                elif owner.mode == "missing_secure_url":
                    payload = b"{}"
                    self.send_response(200)
                else:
                    payload = json.dumps(
                        {"error": {"message": f"unexpected mode {owner.mode}"}}
                    ).encode("utf-8")
                    self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._stopped = False

    @property
    def base_url(self) -> str:
        host, port = self._server.server_address
        return f"http://{host}:{port}"

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        if not self._stopped:
            self._stopped = True
            self._server.shutdown()
            self._server.server_close()
            self._thread.join(timeout=5)

    def request_count(self) -> int:
        with self._lock:
            return len(self.requests)


class _LocalFilesystemDriveProvider:
    """Local filesystem-backed Google Drive provider writing real original & thumbnail bytes."""

    def __init__(self, root: Path, *, fail_mode: str | None = None) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.fail_mode = fail_mode
        self._meta_path = self.root / "_drive_meta.json"

    def _load_meta(self) -> dict[str, dict[str, Any]]:
        if not self._meta_path.is_file():
            return {}
        return json.loads(self._meta_path.read_text(encoding="utf-8"))

    def _save_meta(self, meta: dict[str, dict[str, Any]]) -> None:
        self._meta_path.write_text(json.dumps(meta, sort_keys=True), encoding="utf-8")

    def _object_path(self, storage_uuid: str, variant: str) -> Path:
        if variant == "original":
            return self.root / f"{storage_uuid}.bin"
        return self.root / f"{storage_uuid}.thumb.jpg"

    def reserve_ids(self, count: int) -> list[str]:
        if self.fail_mode in {"quota", "reconnect"}:
            raise DriveFailure(self.fail_mode)
        return [f"fs-drive-{uuid.uuid4().hex}" for _ in range(count)]

    def upload_image(
        self,
        *,
        file_id: str,
        folder_id: str,
        tenant_id: int,
        installation_id: str,
        storage_uuid: str,
        patient_id: int,
        variant: str,
        content: bytes,
        mime: str,
        digest: str,
    ) -> dict[str, Any]:
        if self.fail_mode in {"quota", "reconnect"}:
            raise DriveFailure(self.fail_mode)
        if self.fail_mode == "fail_on_thumbnail" and variant == "thumbnail":
            raise DriveFailure("quota")
        actual_sha = hashlib.sha256(content).hexdigest()
        if actual_sha != digest:
            raise DriveFailure("permission")
        target = self._object_path(storage_uuid, variant)
        target.write_bytes(content)
        meta = self._load_meta()
        entry = {
            "id": file_id,
            "mimeType": mime,
            "parents": [folder_id],
            "trashed": False,
            "size": str(len(content)),
            "sha256Checksum": actual_sha,
            "appProperties": {
                "dentix_tenant": str(tenant_id),
                "dentix_installation": installation_id,
                "dentix_kind": "patient_image",
                "dentix_storage": storage_uuid,
                "dentix_created_patient": str(patient_id),
                "dentix_variant": variant,
                "dentix_sha256": actual_sha,
            },
        }
        meta[file_id] = entry
        self._save_meta(meta)
        return entry

    def download_image(
        self,
        *,
        file_id: str,
        folder_id: str,
        tenant_id: int,
        installation_id: str,
        storage_uuid: str,
        variant: str,
        digest: str,
        max_bytes: int,
    ) -> bytes:
        path = self._object_path(storage_uuid, variant)
        if not path.is_file():
            raise DriveFailure("not_found")
        raw = path.read_bytes()
        if len(raw) > max_bytes or hashlib.sha256(raw).hexdigest() != digest:
            raise DriveFailure("permission")
        return raw

    def delete_image(
        self,
        *,
        file_id: str,
        folder_id: str,
        tenant_id: int,
        installation_id: str,
        storage_uuid: str,
        variant: str,
        digest: str,
    ) -> None:
        path = self._object_path(storage_uuid, variant)
        if path.is_file():
            path.unlink()
        meta = self._load_meta()
        meta.pop(file_id, None)
        self._save_meta(meta)

    def list_images(
        self,
        *,
        folder_id: str,
        tenant_id: int,
        installation_id: str,
        page_token: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        meta = self._load_meta()
        items = [
            entry
            for entry in meta.values()
            if folder_id in entry.get("parents", [])
            and entry.get("appProperties", {}).get("dentix_tenant") == str(tenant_id)
            and entry.get("appProperties", {}).get("dentix_installation") == installation_id
        ]
        return items, None


class _FilesystemObjectStore:
    """Real disk-backed AttachmentObjectStore covering both drive and legacy local files."""

    def __init__(self, *, drive_root: Path, upload_root: Path) -> None:
        self._drive_root = drive_root.resolve()
        self._upload_root = upload_root.resolve()

    def get_bytes(self, attachment: models.Attachment) -> bytes | None:
        if attachment.storage_provider == "google_drive":
            if not attachment.storage_uuid:
                return None
            path = self._drive_root / f"{attachment.storage_uuid}.bin"
            return path.read_bytes() if path.is_file() else None
        if attachment.storage_provider == "legacy":
            resolved = (self._upload_root / attachment.file_path).resolve()
            tenant_root = self._upload_root / f"tenant_{attachment.tenant_id}"
            if not resolved.is_relative_to(tenant_root) or not resolved.is_file():
                return None
            return resolved.read_bytes()
        return None


def _connect_clinic_drive(
    system_url: str,
    *,
    tenant_id: int,
    status: str = "connected",
    generation: int = 1,
    folder_id: str = "folder-synth",
    account_sub: str = "sub-synth",
) -> None:
    encrypted_token = get_encryption_manager().encrypt("synth-refresh-token")
    _system_exec(
        system_url,
        """
        UPDATE tenants
        SET google_connection_status = %s,
            google_connection_generation = %s,
            google_refresh_token = %s,
            google_image_folder_id = %s,
            google_account_sub = %s
        WHERE id = %s
        """,
        (status, generation, encrypted_token, folder_id, account_sub, tenant_id),
    )


def _extract_drive_uuid(file_path: str) -> str:
    prefix = "/api/v1/upload/drive/"
    suffix = "/content"
    assert file_path.startswith(prefix) and file_path.endswith(suffix), file_path
    storage_uuid = file_path[len(prefix) : -len(suffix)]
    assert str(uuid.UUID(storage_uuid)) == storage_uuid
    return storage_uuid


def _count_files_under(root: Path) -> int:
    if not root.exists():
        return 0
    return sum(1 for p in root.rglob("*") if p.is_file())


def test_pr439_t013_live_http_upload_outage_refusal_no_false_durable_success(
    pg15_env: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T-013: Live HTTP upload refuses cloud/drive outages with no false durable success."""
    upload_root = tmp_path / "uploads"
    drive_root = tmp_path / "drive_objects"
    _patch_isolated_upload_root(monkeypatch, upload_root)
    monkeypatch.setenv("DENTIX_INSTALLATION_ID", "synth-pr439-t013")

    clinic_a = _seed_clinic(pg15_env["system_url"], tag="t013a")
    clinic_b = _seed_clinic(pg15_env["system_url"], tag="t013b")
    tid_a, tid_b = clinic_a["tenant_id"], clinic_b["tenant_id"]
    pat_a = _seed_patient(
        pg15_env["system_url"],
        tenant_id=tid_a,
        name="T013 Patient A",
        clinic_file_number=1,
        assigned_doctor_id=clinic_a["doctor_id"],
    )
    _seed_patient(
        pg15_env["system_url"],
        tenant_id=tid_b,
        name="T013 Patient B",
        clinic_file_number=1,
        assigned_doctor_id=clinic_b["doctor_id"],
    )

    png_bytes = _make_png_bytes(48, 36, (40, 120, 180), seed=1)
    saved_cfg = _snapshot_cloudinary_config()
    server = _LocalLoopbackCloudinaryServer(mode="http_503")
    server.start()

    try:
        # Configure Cloudinary SDK to hit ONLY our local loopback server.
        monkeypatch.setenv("CLOUDINARY_CLOUD_NAME", "demo-local")
        monkeypatch.setenv("CLOUDINARY_API_KEY", "local-key")
        monkeypatch.setenv("CLOUDINARY_API_SECRET", "local-secret")
        monkeypatch.delenv("REQUIRE_DURABLE_UPLOADS", raising=False)
        cloudinary.config(
            cloud_name="demo-local",
            api_key="local-key",
            api_secret="local-secret",
            upload_prefix=server.base_url,
            secure=False,
        )

        async def _run_cloudinary_and_rbac() -> None:
            client_a, _ = await _login_client(clinic_a["admin_username"])
            client_b, _ = await _login_client(clinic_b["admin_username"])
            try:
                from backend.main import app

                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://testserver",
                ) as anon:
                    r_no_csrf = await anon.post(
                        "/api/v1/upload",
                        params={"patient_id": pat_a},
                        files={"file": ("xray.png", png_bytes, "image/png")},
                    )
                    assert r_no_csrf.status_code == 403, r_no_csrf.text

                    # With matching double-submit CSRF token and no auth credentials, auth fails closed with 401.
                    anon_csrf = "synth-anon-csrf-token"
                    r_unauth = await anon.post(
                        "/api/v1/upload",
                        params={"patient_id": pat_a},
                        cookies={"csrf_token": anon_csrf},
                        headers={"X-CSRF-Token": anon_csrf},
                        files={"file": ("xray.png", png_bytes, "image/png")},
                    )
                    assert r_unauth.status_code == 401, r_unauth.text

                r_cross = await client_b.post(
                    "/api/v1/upload",
                    params={"patient_id": pat_a},
                    files={"file": ("xray.png", png_bytes, "image/png")},
                )
                assert r_cross.status_code == 404, r_cross.text

                # Case 1: Local loopback Cloudinary returns HTTP 503.
                before_503 = server.request_count()
                r_503 = await client_a.post(
                    "/api/v1/upload",
                    params={"patient_id": pat_a},
                    files={"file": ("xray.png", png_bytes, "image/png")},
                )
                assert r_503.status_code == 503, r_503.text
                assert r_503.json()["detail"]["code"] == "durable_storage_unavailable"
                assert server.request_count() > before_503

                # Case 2: Local loopback Cloudinary returns HTTP 200 {} (missing secure_url).
                server.mode = "missing_secure_url"
                before_empty = server.request_count()
                r_empty = await client_a.post(
                    "/api/v1/upload",
                    params={"patient_id": pat_a},
                    files={"file": ("xray.png", png_bytes, "image/png")},
                )
                assert r_empty.status_code == 503, r_empty.text
                assert r_empty.json()["detail"]["code"] == "durable_storage_unavailable"
                assert server.request_count() > before_empty

                # Case 3: Local loopback server stopped -> TCP connection refused.
                server.stop()
                r_refused = await client_a.post(
                    "/api/v1/upload",
                    params={"patient_id": pat_a},
                    files={"file": ("xray.png", png_bytes, "image/png")},
                )
                assert r_refused.status_code == 503, r_refused.text
                assert r_refused.json()["detail"]["code"] == "durable_storage_unavailable"

                # Case 4: Unconfigured cloud with REQUIRE_DURABLE_UPLOADS=1.
                _clear_cloudinary_env(monkeypatch)
                monkeypatch.setenv("REQUIRE_DURABLE_UPLOADS", "1")
                r_unconf = await client_a.post(
                    "/api/v1/upload",
                    params={"patient_id": pat_a},
                    files={"file": ("xray.png", png_bytes, "image/png")},
                )
                assert r_unconf.status_code == 503, r_unconf.text
                assert r_unconf.json()["detail"]["code"] == "durable_storage_unconfigured"
            finally:
                await client_a.aclose()
                await client_b.aclose()

        _run_async(_run_cloudinary_and_rbac())
        assert _count_files_under(upload_root) == 0
        assert (
            _restricted_read(
                pg15_env["app_url"],
                tid_a,
                "SELECT COUNT(*) FROM attachments WHERE tenant_id = %s",
                (tid_a,),
            )[0][0]
            == 0
        )

        # Case 5: Google Drive outage paths — no false durable success.
        monkeypatch.delenv("REQUIRE_DURABLE_UPLOADS", raising=False)
        _connect_clinic_drive(pg15_env["system_url"], tenant_id=tid_a, status="needs_reconnect")

        async def _run_drive_outages() -> None:
            client_a, _ = await _login_client(clinic_a["admin_username"])
            try:
                r_reconn = await client_a.post(
                    "/api/v1/upload",
                    params={"patient_id": pat_a},
                    files={"file": ("needs-reconnect.png", png_bytes, "image/png")},
                )
                assert r_reconn.status_code == 400, r_reconn.text
                assert (
                    _restricted_read(
                        pg15_env["app_url"],
                        tid_a,
                        "SELECT COUNT(*) FROM attachments WHERE tenant_id = %s",
                        (tid_a,),
                    )[0][0]
                    == 0
                )

                # Connected clinic: quota failure on reserve/upload -> attachment marked failed.
                _connect_clinic_drive(pg15_env["system_url"], tenant_id=tid_a, status="connected")
                r_stage1 = await client_a.post(
                    "/api/v1/upload",
                    params={"patient_id": pat_a},
                    headers={"Idempotency-Key": f"t013-quota-{uuid.uuid4().hex[:8]}"},
                    files={"file": ("quota-fail.png", png_bytes, "image/png")},
                )
                assert r_stage1.status_code == 200, r_stage1.text
                att1 = r_stage1.json()
                assert att1["storage_status"] == "pending"
                uuid1 = _extract_drive_uuid(att1["file_path"])

                with pytest.raises(RuntimeError):
                    await run_image_upload(
                        tenant_id=tid_a,
                        operation_id=uuid1,
                        provider_factory=lambda _refresh: _LocalFilesystemDriveProvider(
                            drive_root, fail_mode="quota"
                        ),
                    )

                r_status1 = await client_a.get(f"/api/v1/upload/drive/{uuid1}/status")
                assert r_status1.status_code == 200, r_status1.text
                data1 = r_status1.json()["data"]
                assert data1["status"] == "failed"
                assert data1["message"]

                r_content1 = await client_a.get(f"/api/v1/upload/drive/{uuid1}/content")
                assert r_content1.status_code == 404, r_content1.text

                # Partial upload failure: original writes, thumbnail fails with quota ->
                # attachment must end failed (never ready) and queue cleanup.
                png_bytes_2 = _make_png_bytes(52, 40, (90, 140, 200), seed=2)
                r_stage2 = await client_a.post(
                    "/api/v1/upload",
                    params={"patient_id": pat_a},
                    headers={"Idempotency-Key": f"t013-thumb-{uuid.uuid4().hex[:8]}"},
                    files={"file": ("thumb-fail.png", png_bytes_2, "image/png")},
                )
                assert r_stage2.status_code == 200, r_stage2.text
                att2 = r_stage2.json()
                assert att2["storage_status"] == "pending"
                uuid2 = _extract_drive_uuid(att2["file_path"])

                with pytest.raises(RuntimeError):
                    await run_image_upload(
                        tenant_id=tid_a,
                        operation_id=uuid2,
                        provider_factory=lambda _refresh: _LocalFilesystemDriveProvider(
                            drive_root, fail_mode="fail_on_thumbnail"
                        ),
                    )

                r_status2 = await client_a.get(f"/api/v1/upload/drive/{uuid2}/status")
                assert r_status2.status_code == 200, r_status2.text
                data2 = r_status2.json()["data"]
                assert data2["status"] == "failed"
                assert data2["message"]

                r_content2 = await client_a.get(f"/api/v1/upload/drive/{uuid2}/content")
                assert r_content2.status_code == 404, r_content2.text

                return uuid1, uuid2
            finally:
                await client_a.aclose()

        uuid1, uuid2 = _run_async(_run_drive_outages())
        att_rows = _restricted_read(
            pg15_env["app_url"],
            tid_a,
            "SELECT storage_uuid, storage_status FROM attachments WHERE tenant_id = %s ORDER BY id",
            (tid_a,),
        )
        assert dict(att_rows) == {uuid1: "failed", uuid2: "failed"}

        op_rows = _restricted_read(
            pg15_env["app_url"],
            tid_a,
            """
            SELECT id, kind, status, error_code
            FROM tenant_data_operations
            WHERE tenant_id = %s AND id IN (%s, %s)
            """,
            (tid_a, uuid1, uuid2),
        )
        assert len(op_rows) == 2
        for _id, kind, status, error_code in op_rows:
            assert kind == "drive_image_upload"
            assert status == "failed"
            assert error_code == "quota"

        cleanup_rows = _restricted_read(
            pg15_env["app_url"],
            tid_a,
            """
            SELECT request_key, status
            FROM tenant_data_operations
            WHERE tenant_id = %s AND kind = 'drive_image_cleanup' AND request_key = %s
            """,
            (tid_a, uuid2),
        )
        assert cleanup_rows == [(uuid2, "queued")]
    finally:
        server.stop()
        _restore_cloudinary_config(saved_cfg)


def test_pr439_t013_post_real_restore_missing_object_diagnostics_http_pg15(
    pg15_env: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T-013: Live HTTP upload -> archive -> real PG15 restore -> missing object diagnosed."""
    upload_root = tmp_path / "uploads"
    empty_drive_root = tmp_path / "empty_drive"
    empty_drive_root.mkdir(parents=True, exist_ok=True)
    _patch_isolated_upload_root(monkeypatch, upload_root)
    _clear_cloudinary_env(monkeypatch)
    monkeypatch.delenv("REQUIRE_DURABLE_UPLOADS", raising=False)
    installation_id = "synth-pr439-t013-restore"
    _configure_backup_env(monkeypatch, installation_id=installation_id)

    clinic_a = _seed_clinic(pg15_env["system_url"], tag="t013ra")
    clinic_b = _seed_clinic(pg15_env["system_url"], tag="t013rb")
    tid_a, tid_b = clinic_a["tenant_id"], clinic_b["tenant_id"]
    pat_a = _seed_patient(
        pg15_env["system_url"],
        tenant_id=tid_a,
        name="Restore Patient A",
        clinic_file_number=10,
        assigned_doctor_id=clinic_a["doctor_id"],
    )
    pat_b = _seed_patient(
        pg15_env["system_url"],
        tenant_id=tid_b,
        name="Isolation Patient B",
        clinic_file_number=10,
        assigned_doctor_id=clinic_b["doctor_id"],
    )
    _seed_treatment(
        pg15_env["system_url"],
        tenant_id=tid_a,
        patient_id=pat_a,
        doctor_id=clinic_a["doctor_id"],
        procedure="Root Canal",
        cost=Decimal("850.50"),
    )
    _seed_payment(
        pg15_env["system_url"],
        tenant_id=tid_a,
        patient_id=pat_a,
        doctor_id=clinic_a["doctor_id"],
        amount=Decimal("400.25"),
        receipt_number=1,
    )

    png_bytes = _make_png_bytes(44, 44, (120, 60, 200), seed=11)
    pdf_bytes = _make_pdf_bytes("t013-restore-doc")

    async def _run() -> None:
        client_a, _ = await _login_client(clinic_a["admin_username"])
        doc_a, _ = await _login_client(clinic_a["doctor_username"])
        client_b, _ = await _login_client(clinic_b["admin_username"])
        try:
            # Upload real PNG and real PDF through live HTTP endpoints.
            r_png = await client_a.post(
                "/api/v1/upload",
                params={"patient_id": pat_a},
                files={"file": ("preop.png", png_bytes, "image/png")},
            )
            assert r_png.status_code == 200, r_png.text
            png_path = r_png.json()["file_path"]

            r_pdf = await client_a.post(
                "/api/v1/upload",
                params={"patient_id": pat_a},
                files={"file": ("consent.pdf", pdf_bytes, "application/pdf")},
            )
            assert r_pdf.status_code == 200, r_pdf.text
            pdf_path = r_pdf.json()["file_path"]

            # Verify real files exist on isolated local disk and serve exact bytes.
            png_disk = upload_root / png_path
            pdf_disk = upload_root / pdf_path
            assert png_disk.is_file()
            assert pdf_disk.is_file()
            assert png_disk.read_bytes() == png_bytes
            assert pdf_disk.read_bytes() == pdf_bytes

            r_get_png = await client_a.get(f"/api/v1/upload/file/{png_path}")
            assert r_get_png.status_code == 200, r_get_png.text
            assert r_get_png.content == png_bytes
            assert hashlib.sha256(r_get_png.content).hexdigest() == hashlib.sha256(png_bytes).hexdigest()

            r_get_pdf = await client_a.get(f"/api/v1/upload/file/{pdf_path}")
            assert r_get_pdf.status_code == 200, r_get_pdf.text
            assert r_get_pdf.content == pdf_bytes

            # Cross-tenant read refusal.
            r_b_read = await client_b.get(f"/api/v1/upload/file/{png_path}")
            assert r_b_read.status_code == 404, r_b_read.text

            # RBAC: doctor cannot export clinic archive.
            r_doc_arch = await doc_a.get("/api/v1/settings/backup/archive")
            assert r_doc_arch.status_code == 403, r_doc_arch.text

            # Live HTTP export of encrypted .dentix archive.
            r_arch = await client_a.get("/api/v1/settings/backup/archive")
            assert r_arch.status_code == 200, r_arch.text
            archive_bytes = r_arch.content
            assert archive_bytes.startswith(b"DENTIX-CLINIC\x00")

            # Mutate clinic after backup: add post-backup patient that restore must remove.
            _seed_patient(
                pg15_env["system_url"],
                tenant_id=tid_a,
                name="Post-Backup Ephemeral",
                clinic_file_number=99,
                assigned_doctor_id=clinic_a["doctor_id"],
            )

            # Live HTTP restore preview sees both objects available before unlink.
            r_prev = await client_a.post(
                "/api/v1/settings/backup/preview",
                content=archive_bytes,
                headers={"Content-Type": "application/octet-stream"},
            )
            assert r_prev.status_code == 200, r_prev.text
            prev = r_prev.json()["data"]
            assert prev["counts"]["attachments"] == 2
            assert prev["attachment_availability"] == {
                "total": 2,
                "available": 2,
                "missing": 0,
                "unverified": 0,
                "diagnostics": [],
            }

            # Live HTTP confirm with real password verification.
            r_conf = await client_a.post(
                "/api/v1/settings/backup/confirm",
                json={
                    "operation_id": prev["operation_id"],
                    "confirmation": prev["confirmation"],
                    "archive_digest": prev["archive_digest"],
                    "password": SYNTH_PASSWORD,
                },
            )
            assert r_conf.status_code == 200, r_conf.text
            assert r_conf.json()["data"]["status"] == "confirmed"

            # Execute real confirmed restore on PostgreSQL 15.
            async with AsyncSessionLocal(context=RlsContext(tenant_id=tid_a)) as db:
                restored_counts, _ = await run_confirmed_restore(
                    db,
                    tenant_id=tid_a,
                    operation_id=prev["operation_id"],
                    installation_id=installation_id,
                    keys=_BACKUP_KEYS,
                    supported_revisions=supported_archive_revisions(prev["schema_revision"]),
                    max_bytes=10 * 1024 * 1024,
                )
            assert restored_counts["attachments"] == 2

            # Live HTTP operation status confirms completed.
            r_op = await client_a.get(f"/api/v1/settings/backup/operations/{prev['operation_id']}")
            assert r_op.status_code == 200, r_op.text
            assert r_op.json()["data"]["status"] == "completed"

            # Independent restricted-role DB verification.
            assert (
                _restricted_read(
                    pg15_env["app_url"],
                    tid_a,
                    "SELECT restore_epoch FROM tenants WHERE id = %s",
                    (tid_a,),
                )[0][0]
                == 1
            )
            assert _restricted_read(
                pg15_env["app_url"],
                tid_a,
                "SELECT name FROM patients WHERE tenant_id = %s",
                (tid_a,),
            ) == [("Restore Patient A",)]
            assert _restricted_read(
                pg15_env["app_url"],
                tid_a,
                "SELECT cost FROM treatments WHERE tenant_id = %s",
                (tid_a,),
            ) == [(Decimal("850.50"),)]
            assert _restricted_read(
                pg15_env["app_url"],
                tid_a,
                "SELECT amount FROM payments WHERE tenant_id = %s",
                (tid_a,),
            ) == [(Decimal("400.25"),)]
            assert _restricted_read(
                pg15_env["app_url"],
                tid_b,
                "SELECT id, name FROM patients WHERE tenant_id = %s",
                (tid_b,),
            ) == [(pat_b, "Isolation Patient B")]

            # Post-real-restore missing-object scenario: unlink PNG from disk, keep PDF.
            png_disk.unlink()
            r_missing = await client_a.get(f"/api/v1/upload/file/{png_path}")
            assert r_missing.status_code == 404, r_missing.text
            r_intact = await client_a.get(f"/api/v1/upload/file/{pdf_path}")
            assert r_intact.status_code == 200, r_intact.text
            assert r_intact.content == pdf_bytes

            # Live HTTP /preview diagnoses missing local object on real PG15.
            r_prev2 = await client_a.post(
                "/api/v1/settings/backup/preview",
                content=archive_bytes,
                headers={"Content-Type": "application/octet-stream"},
            )
            assert r_prev2.status_code == 200, r_prev2.text
            avail_http = r_prev2.json()["data"]["attachment_availability"]
            assert avail_http == {
                "total": 2,
                "available": 1,
                "missing": 1,
                "unverified": 0,
                "diagnostics": [
                    {
                        "storage_provider": "legacy_local",
                        "reason": "missing_local_object",
                        "count": 1,
                    }
                ],
            }

            # Direct attachment_availability & verify_restored_attachments against restored PG15 rows.
            fs_store = _FilesystemObjectStore(drive_root=empty_drive_root, upload_root=upload_root)
            async with AsyncSessionLocal(context=RlsContext(tenant_id=tid_a)) as db:
                rows = (
                    await db.execute(
                        select(models.Attachment)
                        .where(models.Attachment.tenant_id == tid_a)
                        .order_by(models.Attachment.id.asc())
                    )
                ).scalars().all()
                assert len(rows) == 2
                row_dicts = [
                    {"storage_provider": r.storage_provider, "file_path": r.file_path}
                    for r in rows
                ]
                avail_direct = await attachment_availability(db, tenant_id=tid_a, rows=row_dicts)
                assert avail_direct == avail_http

                report_bad = await verify_restored_attachments(
                    db, tenant_id=tid_a, object_store=fs_store
                )
                assert report_bad["ready_to_reopen"] is False
                assert report_bad["expected_count"] == 2
                assert report_bad["verified_count"] == 1
                assert report_bad["missing_count"] == 1
                assert report_bad["corrupted_count"] == 0
                assert report_bad["verified_bytes"] == len(pdf_bytes)
                assert len(report_bad["missing_diagnostics"]) == 1
                assert report_bad["missing_diagnostics"][0]["reason"] == "missing_object"
                assert set(report_bad["missing_diagnostics"][0].keys()) == {
                    "attachment_id",
                    "storage_uuid",
                    "storage_provider",
                    "reason",
                }

                # Repair missing PNG bytes on disk -> re-verify passes.
                png_disk.write_bytes(png_bytes)
                report_ok = await verify_restored_attachments(
                    db, tenant_id=tid_a, object_store=fs_store
                )
                assert report_ok["ready_to_reopen"] is True
                assert report_ok["expected_count"] == 2
                assert report_ok["verified_count"] == 2
                assert report_ok["missing_count"] == 0
                assert report_ok["corrupted_count"] == 0
                assert report_ok["verified_bytes"] == len(png_bytes) + len(pdf_bytes)
                assert report_ok["missing_diagnostics"] == []
        finally:
            await client_a.aclose()
            await doc_a.aclose()
            await client_b.aclose()

    _run_async(_run())


def test_pr439_t064_cold_restore_fresh_cluster_filesystem_object_store_negative_controls(
    pg15_env: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T-064: Cold restore into fresh PG15 cluster with real FS object store + negative controls."""
    upload_root = tmp_path / "uploads"
    drive_root = tmp_path / "drive_objects"
    archive_path = tmp_path / "clinic_cold_backup.dentix"
    installation_id = "synth-pr439-t064-cold"

    _patch_isolated_upload_root(monkeypatch, upload_root)
    _clear_cloudinary_env(monkeypatch)
    monkeypatch.delenv("REQUIRE_DURABLE_UPLOADS", raising=False)
    _configure_backup_env(monkeypatch, installation_id=installation_id)

    # Phase A: Primary Cluster A (real FastAPI HTTP + real archive + real local FS stores).
    clinic_a = _seed_clinic(pg15_env["system_url"], tag="t064a", tz="Asia/Riyadh")
    clinic_b = _seed_clinic(pg15_env["system_url"], tag="t064b", tz="UTC")
    tid_a, tid_b = clinic_a["tenant_id"], clinic_b["tenant_id"]
    _connect_clinic_drive(pg15_env["system_url"], tenant_id=tid_a, status="connected")

    former_username = f"dr_former_{uuid.uuid4().hex[:8]}"
    former_id = int(
        _system_exec(
            pg15_env["system_url"],
            """
            INSERT INTO users (
                tenant_id, username, email, hashed_password, full_name, role,
                failed_login_attempts, is_2fa_enabled,
                patient_visibility_mode, can_view_other_doctors_history,
                is_active, is_deleted, commission_percent, fixed_salary, per_appointment_fee
            ) VALUES (
                %s, %s, %s, 'hash-former-locked', 'Dr Former Cold', 'doctor',
                0, FALSE, 'all_assigned', TRUE, FALSE, TRUE, 30, 0, 0
            )
            RETURNING id
            """,
            (tid_a, former_username, f"{former_username}@example.invalid"),
            fetch=True,
        )[0][0]
    )
    max_primary_user_id = int(
        _system_exec(
            pg15_env["system_url"],
            "SELECT MAX(id) FROM users",
            fetch=True,
        )[0][0]
    )

    pat_a = _seed_patient(
        pg15_env["system_url"],
        tenant_id=tid_a,
        name="Cold Restore Patient",
        clinic_file_number=42,
        assigned_doctor_id=former_id,
    )
    _seed_patient(
        pg15_env["system_url"],
        tenant_id=tid_b,
        name="Cold Isolation Patient B",
        clinic_file_number=1,
        assigned_doctor_id=clinic_b["doctor_id"],
    )
    _seed_treatment(
        pg15_env["system_url"],
        tenant_id=tid_a,
        patient_id=pat_a,
        doctor_id=former_id,
        procedure="Implant",
        cost=Decimal("3200.75"),
    )
    _seed_payment(
        pg15_env["system_url"],
        tenant_id=tid_a,
        patient_id=pat_a,
        doctor_id=former_id,
        amount=Decimal("1500.50"),
        receipt_number=77,
    )

    png_specs = [
        ("ok", _make_png_bytes(60, 48, (30, 90, 150), seed=21)),
        ("missing", _make_png_bytes(64, 52, (60, 120, 180), seed=22)),
        ("truncated", _make_png_bytes(72, 56, (90, 150, 210), seed=23)),
        ("tampered", _make_png_bytes(80, 60, (120, 180, 240), seed=24)),
    ]
    pdf_bytes = _make_pdf_bytes("t064-cold-legacy-pdf")

    async def _phase_a_export() -> tuple[dict[str, tuple[str, bytes]], str]:
        async with AsyncSessionLocal(context=RlsContext(tenant_id=tid_a)) as db:
            await advance_counter_floor(db, tid_a, KIND_PATIENT_FILE, explicit_floor=500)
            await advance_counter_floor(db, tid_a, KIND_PAYMENT_RECEIPT, explicit_floor=800)
            await db.commit()

        client_a, _ = await _login_client(clinic_a["admin_username"])
        client_b, _ = await _login_client(clinic_b["admin_username"])
        try:
            drive_records: dict[str, tuple[str, bytes]] = {}
            for label, blob in png_specs:
                resp = await client_a.post(
                    "/api/v1/upload",
                    params={"patient_id": pat_a},
                    headers={"Idempotency-Key": f"t064-{label}-{uuid.uuid4().hex[:8]}"},
                    files={"file": (f"xray-{label}.png", blob, "image/png")},
                )
                assert resp.status_code == 200, resp.text
                suuid = _extract_drive_uuid(resp.json()["file_path"])
                await run_image_upload(
                    tenant_id=tid_a,
                    operation_id=suuid,
                    provider_factory=lambda _refresh: _LocalFilesystemDriveProvider(drive_root),
                )
                r_stat = await client_a.get(f"/api/v1/upload/drive/{suuid}/status")
                assert r_stat.status_code == 200, r_stat.text
                assert r_stat.json()["data"]["status"] == "ready"
                assert (drive_root / f"{suuid}.bin").read_bytes() == blob
                drive_records[label] = (suuid, blob)

            # Cross-tenant isolation check on ready drive attachment status.
            sample_uuid = drive_records["ok"][0]
            r_b_stat = await client_b.get(f"/api/v1/upload/drive/{sample_uuid}/status")
            assert r_b_stat.status_code == 404, r_b_stat.text

            # Upload 1 legacy local PDF even while Drive is connected (non-image routes locally).
            r_pdf = await client_a.post(
                "/api/v1/upload",
                params={"patient_id": pat_a},
                files={"file": ("referral.pdf", pdf_bytes, "application/pdf")},
            )
            assert r_pdf.status_code == 200, r_pdf.text
            pdf_rel_path = r_pdf.json()["file_path"]
            r_pdf_get = await client_a.get(f"/api/v1/upload/file/{pdf_rel_path}")
            assert r_pdf_get.status_code == 200, r_pdf_get.text
            assert r_pdf_get.content == pdf_bytes
            assert (upload_root / pdf_rel_path).read_bytes() == pdf_bytes

            # Export real authenticated encrypted archive via HTTP and persist to disk.
            r_arch = await client_a.get("/api/v1/settings/backup/archive")
            assert r_arch.status_code == 200, r_arch.text
            archive_path.write_bytes(r_arch.content)
            return drive_records, pdf_rel_path
        finally:
            await client_a.aclose()
            await client_b.aclose()

    drive_records, pdf_rel_path = _run_async(_phase_a_export())
    assert archive_path.is_file()

    # Phase B: Brand-new disposable Standby PG15 Cluster B.
    with DisposablePostgresCluster(preferred_major=15, require_major=15) as standby:
        standby.run_migrations()
        standby.provision_restricted_roles()

        # Seed ONLY target tenant row (disconnected, UTC, epoch 0), Tenant B control,
        # and active admin/doctor with shifted user IDs (dr_former NOT pre-created).
        pw_hash = _get_password_hash()
        with psycopg2.connect(standby.owner_url) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO tenants (
                        id, name, subscription_status, plan, is_active,
                        created_at, total_revenue, backup_frequency, timezone,
                        payment_failed_count, is_deleted, google_connection_status,
                        google_connection_generation, restore_epoch
                    ) VALUES
                        (%s, 'Standby Fresh Target', 'active', 'business', TRUE,
                         NOW(), 0, 'off', 'UTC', 0, FALSE, 'disconnected', 0, 0),
                        (%s, 'Standby Isolation Clinic B', 'active', 'business', TRUE,
                         NOW(), 0, 'off', 'UTC', 0, FALSE, 'disconnected', 0, 0)
                    """,
                    (tid_a, tid_b),
                )
                cur.execute(
                    "SELECT setval(pg_get_serial_sequence('users', 'id'), %s, true)",
                    (max_primary_user_id + 100,),
                )
                cur.execute(
                    """
                    INSERT INTO users (
                        tenant_id, username, email, hashed_password, full_name, role,
                        failed_login_attempts, is_2fa_enabled,
                        patient_visibility_mode, can_view_other_doctors_history,
                        is_active, is_deleted, commission_percent, fixed_salary, per_appointment_fee
                    ) VALUES
                        (%s, %s, %s, %s, 'Standby Admin', 'admin',
                         0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 0, 0, 0),
                        (%s, %s, %s, %s, 'Standby Doctor', 'doctor',
                         0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 30, 0, 0)
                    RETURNING id, username
                    """,
                    (
                        tid_a,
                        clinic_a["admin_username"],
                        f"{clinic_a['admin_username']}@test.invalid",
                        pw_hash,
                        tid_a,
                        clinic_a["doctor_username"],
                        f"{clinic_a['doctor_username']}@test.invalid",
                        pw_hash,
                    ),
                )
                standby_users = {uname: int(uid) for uid, uname in cur.fetchall()}
                standby_admin_id = standby_users[clinic_a["admin_username"]]
                cur.execute(
                    """
                    INSERT INTO patients (
                        tenant_id, name, phone, clinic_file_number,
                        is_deleted, version, created_at
                    ) VALUES (%s, 'Standby Patient B', '01000000999', 1, FALSE, 1, NOW())
                    RETURNING id
                    """,
                    (tid_b,),
                )
                standby_pat_b = int(cur.fetchone()[0])
                cur.execute("SELECT version_num FROM alembic_version")
                standby_rev = str(cur.fetchone()[0])
            conn.commit()

        async def _phase_b_restore_and_verify() -> None:
            engine = create_async_engine(_async_url(standby.owner_url), connect_args={"ssl": False})
            maker = async_sessionmaker(engine, class_=_OwnerAsyncSession, expire_on_commit=False)
            try:
                raw_archive = archive_path.read_bytes()
                header, payload = decode_archive(
                    raw_archive,
                    tenant_id=tid_a,
                    installation_id=installation_id,
                    keys=_BACKUP_KEYS,
                )
                assert header["tenant_id"] == tid_a
                assert header["schema_revision"] in supported_archive_revisions(standby_rev)

                async with maker() as db:
                    # Negative control: preview BEFORE creating historical placeholder fails closed.
                    with pytest.raises(ArchiveError):
                        await create_restore_preview(
                            db,
                            tenant_id=tid_a,
                            actor_id=standby_admin_id,
                            archive=raw_archive,
                            installation_id=installation_id,
                            keys=_BACKUP_KEYS,
                            supported_revisions=supported_archive_revisions(standby_rev),
                            max_bytes=10 * 1024 * 1024,
                        )
                    await db.rollback()

                    # Resolve missing former staff to non-login historical placeholder.
                    staff_map = await resolve_staff_mapping(
                        db,
                        tid_a,
                        payload["data"]["staff_references"],
                        create_historical_placeholders=True,
                    )
                    await db.commit()
                    placeholder = await db.get(models.User, staff_map[former_id])
                    assert placeholder is not None
                    assert placeholder.role == HISTORICAL_STAFF_ROLE
                    assert placeholder.is_active is False
                    assert placeholder.is_deleted is True
                    assert placeholder.hashed_password == DISABLED_HISTORICAL_PASSWORD

                    # Full restore pipeline on fresh Standby PG15 cluster.
                    op, conf, _hdr, counts, _map = await create_restore_preview(
                        db,
                        tenant_id=tid_a,
                        actor_id=standby_admin_id,
                        archive=raw_archive,
                        installation_id=installation_id,
                        keys=_BACKUP_KEYS,
                        supported_revisions=supported_archive_revisions(standby_rev),
                        max_bytes=10 * 1024 * 1024,
                    )
                    assert counts["attachments"] == 5
                    await confirm_restore_preview(
                        db,
                        tenant_id=tid_a,
                        actor_id=standby_admin_id,
                        operation_id=op.id,
                        confirmation=conf,
                        archive_digest=hashlib.sha256(raw_archive).hexdigest(),
                    )
                    await run_confirmed_restore(
                        db,
                        tenant_id=tid_a,
                        operation_id=op.id,
                        installation_id=installation_id,
                        keys=_BACKUP_KEYS,
                        supported_revisions=supported_archive_revisions(standby_rev),
                        max_bytes=10 * 1024 * 1024,
                    )

                    # Verify counter floors survived cold restore.
                    assert await reserve_next_number(db, tid_a, KIND_PATIENT_FILE) == 501
                    assert await reserve_next_number(db, tid_a, KIND_PAYMENT_RECEIPT) == 801

                    # Mutate REAL files on disk before reopening:
                    # 1. ok: intact
                    # 2. missing: unlinked from drive_root
                    # 3. truncated: shortened by 17 bytes (size mismatch)
                    # 4. tampered: 1 byte flipped, exact same length (SHA-256 mismatch)
                    # 5. legacy PDF: unlinked from upload_root
                    uuid_ok, blob_ok = drive_records["ok"]
                    uuid_missing, blob_missing = drive_records["missing"]
                    uuid_truncated, blob_truncated = drive_records["truncated"]
                    uuid_tampered, blob_tampered = drive_records["tampered"]

                    (drive_root / f"{uuid_missing}.bin").unlink()
                    truncated_blob = blob_truncated[:-17]
                    assert len(truncated_blob) < len(blob_truncated)
                    (drive_root / f"{uuid_truncated}.bin").write_bytes(truncated_blob)
                    tampered_buf = bytearray(blob_tampered)
                    tampered_buf[len(tampered_buf) // 2] ^= 0xFF
                    tampered_blob = bytes(tampered_buf)
                    assert len(tampered_blob) == len(blob_tampered)
                    assert tampered_blob != blob_tampered
                    (drive_root / f"{uuid_tampered}.bin").write_bytes(tampered_blob)
                    pdf_disk = upload_root / pdf_rel_path
                    pdf_disk.unlink()

                    fs_store = _FilesystemObjectStore(
                        drive_root=drive_root, upload_root=upload_root
                    )
                    report_bad = await verify_restored_attachments(
                        db, tenant_id=tid_a, object_store=fs_store
                    )
                    assert report_bad["ready_to_reopen"] is False
                    assert report_bad["expected_count"] == 5
                    assert report_bad["verified_count"] == 1
                    assert report_bad["missing_count"] == 2
                    assert report_bad["corrupted_count"] == 2
                    assert report_bad["verified_bytes"] == len(blob_ok)
                    assert len(report_bad["missing_diagnostics"]) == 4

                    expected_keys = {
                        "attachment_id",
                        "storage_uuid",
                        "storage_provider",
                        "reason",
                    }
                    reasons_by_key: dict[tuple[str, str | None], str] = {}
                    for diag in report_bad["missing_diagnostics"]:
                        assert set(diag.keys()) == expected_keys
                        reasons_by_key[(diag["storage_provider"], diag["storage_uuid"])] = diag[
                            "reason"
                        ]
                    assert reasons_by_key == {
                        ("google_drive", uuid_missing): "missing_object",
                        ("google_drive", uuid_truncated): "size_mismatch",
                        ("google_drive", uuid_tampered): "sha256_mismatch",
                        ("legacy", None): "missing_object",
                    }

                    # Also verify attachment_availability on Standby Cluster B DB.
                    restored_atts = (
                        await db.execute(
                            select(models.Attachment)
                            .where(models.Attachment.tenant_id == tid_a)
                            .order_by(models.Attachment.id.asc())
                        )
                    ).scalars().all()
                    avail_rows = [
                        {
                            "storage_provider": r.storage_provider,
                            "storage_status": r.storage_status,
                            "google_account_sub": r.google_account_sub,
                            "file_path": r.file_path,
                            "storage_uuid": r.storage_uuid,
                            "drive_original_id": r.drive_original_id,
                            "drive_thumbnail_id": r.drive_thumbnail_id,
                            "original_sha256": r.original_sha256,
                            "thumbnail_sha256": r.thumbnail_sha256,
                        }
                        for r in restored_atts
                    ]
                    avail_bad = await attachment_availability(
                        db, tenant_id=tid_a, rows=avail_rows
                    )
                    assert avail_bad["total"] == 5
                    assert avail_bad["available"] == 0
                    assert avail_bad["missing"] == 5
                    assert {
                        (d["storage_provider"], d["reason"], d["count"])
                        for d in avail_bad["diagnostics"]
                    } == {
                        ("google_drive", "account_disconnected_or_mismatch", 4),
                        ("legacy_local", "missing_local_object", 1),
                    }

                    # Repair all 4 damaged/missing objects on disk -> re-verify ready_to_reopen=True.
                    (drive_root / f"{uuid_missing}.bin").write_bytes(blob_missing)
                    (drive_root / f"{uuid_truncated}.bin").write_bytes(blob_truncated)
                    (drive_root / f"{uuid_tampered}.bin").write_bytes(blob_tampered)
                    pdf_disk.write_bytes(pdf_bytes)

                    report_ok = await verify_restored_attachments(
                        db, tenant_id=tid_a, object_store=fs_store
                    )
                    expected_total_bytes = sum(len(b) for _, b in png_specs) + len(pdf_bytes)
                    assert report_ok["ready_to_reopen"] is True
                    assert report_ok["expected_count"] == 5
                    assert report_ok["verified_count"] == 5
                    assert report_ok["missing_count"] == 0
                    assert report_ok["corrupted_count"] == 0
                    assert report_ok["verified_bytes"] == expected_total_bytes
                    assert report_ok["missing_diagnostics"] == []

                    legacy_rows = [r for r in avail_rows if r["storage_provider"] == "legacy"]
                    avail_legacy_ok = await attachment_availability(
                        db, tenant_id=tid_a, rows=legacy_rows
                    )
                    assert avail_legacy_ok == {
                        "total": 1,
                        "available": 1,
                        "missing": 0,
                        "unverified": 0,
                        "diagnostics": [],
                    }
            finally:
                await engine.dispose()

        asyncio.run(_phase_b_restore_and_verify())

        # Independent restricted NOBYPASSRLS verification on Standby Cluster B.
        assert (
            _restricted_read(
                standby.app_url,
                tid_a,
                "SELECT restore_epoch, timezone FROM tenants WHERE id = %s",
                (tid_a,),
            )
            == [(1, "Asia/Riyadh")]
        )
        assert (
            _restricted_read(
                standby.app_url,
                tid_a,
                "SELECT COUNT(*) FROM patients WHERE tenant_id = %s",
                (tid_a,),
            )[0][0]
            == 1
        )
        assert (
            _restricted_read(
                standby.app_url,
                tid_a,
                "SELECT COUNT(*) FROM attachments WHERE tenant_id = %s",
                (tid_a,),
            )[0][0]
            == 5
        )
        assert (
            _restricted_read(
                standby.app_url,
                tid_a,
                "SELECT cost FROM treatments WHERE tenant_id = %s",
                (tid_a,),
            )
            == [(Decimal("3200.75"),)]
        )
        assert (
            _restricted_read(
                standby.app_url,
                tid_a,
                "SELECT amount FROM payments WHERE tenant_id = %s",
                (tid_a,),
            )
            == [(Decimal("1500.50"),)]
        )
        assert (
            _restricted_read(
                standby.app_url,
                tid_b,
                "SELECT id, name FROM patients WHERE tenant_id = %s",
                (tid_b,),
            )
            == [(standby_pat_b, "Standby Patient B")]
        )
