"""Cold restore attachment verification with aggregate integrity diagnostics (PR-19 / T-064)."""

from __future__ import annotations

import hashlib
import inspect
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend import models


class AttachmentObjectStore(Protocol):
    def get_bytes(self, attachment: models.Attachment) -> bytes | None: ...


async def _fetch_object_bytes(
    object_store: AttachmentObjectStore, attachment: models.Attachment
) -> bytes | None:
    result = object_store.get_bytes(attachment)
    if inspect.isawaitable(result):
        return await result
    return result


async def verify_restored_attachments(
    db: AsyncSession,
    *,
    tenant_id: int,
    object_store: AttachmentObjectStore,
) -> dict[str, Any]:
    """Verify object presence, byte length, and SHA-256 for all restored clinic attachments.

    Returns aggregate counts and non-PII missing/corruption diagnostics.
    Fail-closed: ``ready_to_reopen`` is True only when missing_count == 0 and
    corrupted_count == 0.
    """
    attachments = (
        await db.execute(
            select(models.Attachment)
            .where(models.Attachment.tenant_id == tenant_id)
            .order_by(models.Attachment.id.asc())
        )
    ).scalars().all()

    verified_count = 0
    missing_count = 0
    corrupted_count = 0
    verified_bytes = 0
    missing_diagnostics: list[dict[str, Any]] = []

    for att in attachments:
        payload = await _fetch_object_bytes(object_store, att)
        if payload is None:
            missing_count += 1
            missing_diagnostics.append(
                {
                    "attachment_id": att.id,
                    "storage_uuid": att.storage_uuid,
                    "storage_provider": att.storage_provider,
                    "reason": "missing_object",
                }
            )
            continue

        actual_size = len(payload)
        expected_size = getattr(att, "original_size", None)
        if expected_size is not None and actual_size != int(expected_size):
            corrupted_count += 1
            missing_diagnostics.append(
                {
                    "attachment_id": att.id,
                    "storage_uuid": att.storage_uuid,
                    "storage_provider": att.storage_provider,
                    "reason": "size_mismatch",
                }
            )
            continue

        expected_sha = getattr(att, "original_sha256", None)
        if expected_sha:
            actual_sha = hashlib.sha256(payload).hexdigest()
            if actual_sha != expected_sha.lower():
                corrupted_count += 1
                missing_diagnostics.append(
                    {
                        "attachment_id": att.id,
                        "storage_uuid": att.storage_uuid,
                        "storage_provider": att.storage_provider,
                        "reason": "sha256_mismatch",
                    }
                )
                continue

        verified_count += 1
        verified_bytes += actual_size

    return {
        "tenant_id": tenant_id,
        "expected_count": len(attachments),
        "verified_count": verified_count,
        "missing_count": missing_count,
        "corrupted_count": corrupted_count,
        "verified_bytes": verified_bytes,
        "missing_diagnostics": missing_diagnostics,
        "ready_to_reopen": missing_count == 0 and corrupted_count == 0,
    }
