from io import BytesIO
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from backend.routers import upload as upload_router


def _upload_file():
    return SimpleNamespace(file=BytesIO(b"attachment-bytes"))


def test_non_production_without_durable_flag_uses_local_storage(monkeypatch):
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.delenv("REQUIRE_DURABLE_UPLOADS", raising=False)
    monkeypatch.setattr(
        upload_router,
        "save_file_locally",
        lambda **kwargs: "tenant_7/local.png",
    )

    stored = upload_router._store_attachment_content(
        file=_upload_file(), safe_filename="safe.png", tenant_id=7
    )

    assert stored == "tenant_7/local.png"


def test_production_refuses_non_durable_local_fallback_without_google_drive(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.delenv("REQUIRE_DURABLE_UPLOADS", raising=False)

    def unexpected_local_save(**kwargs):
        raise AssertionError("Production must never fall back to non-durable local storage")

    monkeypatch.setattr(upload_router, "save_file_locally", unexpected_local_save)

    with pytest.raises(HTTPException) as exc_info:
        upload_router._store_attachment_content(
            file=_upload_file(), safe_filename="safe.png", tenant_id=8
        )

    assert exc_info.value.status_code == 503
    assert exc_info.value.detail["code"] == "google_drive_storage_required"


def test_require_durable_uploads_flag_refuses_local_fallback(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.setenv("REQUIRE_DURABLE_UPLOADS", "1")

    def unexpected_local_save(**kwargs):
        raise AssertionError("Durable-upload enforcement must refuse local fallback")

    monkeypatch.setattr(upload_router, "save_file_locally", unexpected_local_save)

    with pytest.raises(HTTPException) as exc_info:
        upload_router._store_attachment_content(
            file=_upload_file(), safe_filename="safe.png", tenant_id=9
        )

    assert exc_info.value.status_code == 503
    assert exc_info.value.detail["code"] == "google_drive_storage_required"


def test_legacy_cloudinary_env_is_ignored_for_uploads(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.delenv("REQUIRE_DURABLE_UPLOADS", raising=False)
    monkeypatch.setenv("CLOUDINARY_CLOUD_NAME", "legacy-demo")
    monkeypatch.setenv("CLOUDINARY_API_KEY", "legacy-key")
    monkeypatch.setenv("CLOUDINARY_API_SECRET", "legacy-secret")

    assert not hasattr(upload_router, "cloudinary")

    monkeypatch.setattr(
        upload_router,
        "save_file_locally",
        lambda **kwargs: "tenant_10/local.png",
    )

    stored = upload_router._store_attachment_content(
        file=_upload_file(), safe_filename="safe.png", tenant_id=10
    )

    assert stored == "tenant_10/local.png"
