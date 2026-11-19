"""Encrypted storage and minimal deletion-record helpers for the AI assistant (T014).

Enforces fail-closed envelope encryption via `AssistantContentEncryption`:
- `assistant_messages.encrypted_content` and `assistant_action_drafts.encrypted_parameters`
  never store plaintext when written through these operations.
- Missing/invalid `ENCRYPTION_KEY` fails closed (never uses an ephemeral dev key).
- Key failure on read fails closed (never falls back to plaintext).
- `assistant_deletion_records` stores only minimal opaque identifiers, timestamps,
  and bounded safe reason codes — never conversation text, audio, or PII.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy.orm import Session

from backend.core.security import (
    AssistantContentEncryption,
    DecryptionError,
    EncryptionError,
    get_assistant_content_encryption,
)
from backend.models.assistant import (
    DELETION_RECORD_REASONS,
    AssistantActionDraft,
    AssistantDeletionRecord,
    AssistantMessage,
    default_draft_expires_at,
)


def _canonical_json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def compute_payload_digest(parameters: dict[str, Any]) -> str:
    """Return the deterministic SHA-256 hex digest of a draft parameter dict."""
    if not isinstance(parameters, dict):
        raise ValueError("Draft parameters must be a JSON object.")
    return hashlib.sha256(_canonical_json(parameters).encode("utf-8")).hexdigest()


def assert_encrypted_payload(ciphertext: str, *, plaintext_sample: Optional[str] = None) -> None:
    """Reject empty or non-encrypted payloads before persistence."""
    if not AssistantContentEncryption.is_encrypted_token(ciphertext):
        raise EncryptionError("Refusing to store non-encrypted assistant payload.")
    if plaintext_sample is not None and ciphertext == plaintext_sample:
        raise EncryptionError("Refusing to store plaintext assistant payload.")


def store_assistant_message(
    session: Session,
    *,
    conversation_id: str,
    tenant_id: int,
    author: str,
    content: str,
    source_refs: Optional[dict[str, Any] | list[Any]] = None,
    message_id: Optional[str] = None,
    cipher: Optional[AssistantContentEncryption] = None,
) -> AssistantMessage:
    """Encrypt message content with the stable configured key and stage an AssistantMessage."""
    if not isinstance(content, str) or not content:
        raise ValueError("Assistant message content must be a non-empty string.")
    active_cipher = cipher or get_assistant_content_encryption()
    ciphertext, key_id = active_cipher.encrypt(content)
    assert_encrypted_payload(ciphertext, plaintext_sample=content)

    msg = AssistantMessage(
        id=message_id or str(uuid.uuid4()),
        conversation_id=conversation_id,
        tenant_id=tenant_id,
        author=author,
        encrypted_content=ciphertext,
        encryption_key_id=key_id,
        source_refs=source_refs,
    )
    session.add(msg)
    return msg


async def persisted_message_anchor(
    db: Any, *, conversation_id: str, tenant_id: int
) -> Optional[datetime]:
    """Return the exact persisted most-recent message timestamp for a conversation.

    T036/R3: the 30-day expiry anchor is the stored timestamp of the last
    persisted user/assistant/tool payload row (or ``created_at`` for an empty
    conversation), never a freshly sampled wall-clock reading taken while
    updating the conversation.  Using the stored value keeps ``expires_at``
    exactly equal to ``last_message_at + 30 days`` across every send path,
    including replay and hand-written earlier message timestamps.
    """
    from sqlalchemy import func, select

    stored = (
        await db.execute(
            select(func.max(AssistantMessage.created_at)).where(
                AssistantMessage.conversation_id == conversation_id,
                AssistantMessage.tenant_id == tenant_id,
            )
        )
    ).scalar_one_or_none()
    if stored is None:
        return None
    return stored.replace(tzinfo=timezone.utc) if stored.tzinfo is None else stored.astimezone(timezone.utc)


def read_assistant_message_content(
    message: AssistantMessage,
    *,
    cipher: Optional[AssistantContentEncryption] = None,
) -> str:
    """Decrypt AssistantMessage.encrypted_content strictly (never returns plaintext on failure)."""
    active_cipher = cipher or get_assistant_content_encryption()
    return active_cipher.decrypt(
        message.encrypted_content,
        key_id=message.encryption_key_id,
    )


def store_assistant_action_draft(
    session: Session,
    *,
    tenant_id: int,
    owner_user_id: int,
    conversation_id: str,
    tool_name: str,
    parameters: dict[str, Any],
    action_id: Optional[str] = None,
    group_id: Optional[str] = None,
    step_index: int = 0,
    depends_on_draft_id: Optional[str] = None,
    depends_on_action_id: Optional[str] = None,
    tool_version: str = "1",
    patient_id: Optional[int] = None,
    care_session_id: Optional[int] = None,
    state: str = "ready",
    version: int = 1,
    missing_fields_count: int = 0,
    expires_at: Optional[datetime] = None,
    created_at: Optional[datetime] = None,
    draft_id: Optional[str] = None,
    cipher: Optional[AssistantContentEncryption] = None,
) -> AssistantActionDraft:
    """Encrypt draft parameters with the stable configured key and stage an AssistantActionDraft."""
    if not isinstance(parameters, dict):
        raise ValueError("Draft parameters must be a dict.")
    serialized = _canonical_json(parameters)
    digest = hashlib.sha256(serialized.encode("utf-8")).hexdigest()

    active_cipher = cipher or get_assistant_content_encryption()
    ciphertext, key_id = active_cipher.encrypt(serialized)
    assert_encrypted_payload(ciphertext, plaintext_sample=serialized)

    draft_kwargs: dict[str, Any] = {
        "id": draft_id or str(uuid.uuid4()),
        "tenant_id": tenant_id,
        "owner_user_id": owner_user_id,
        "conversation_id": conversation_id,
        "action_id": action_id or str(uuid.uuid4()),
        "group_id": group_id,
        "step_index": step_index,
        "depends_on_draft_id": depends_on_draft_id,
        "depends_on_action_id": depends_on_action_id,
        "tool_name": tool_name,
        "tool_version": tool_version,
        "patient_id": patient_id,
        "care_session_id": care_session_id,
        "state": state,
        "version": version,
        "encrypted_parameters": ciphertext,
        "encryption_key_id": key_id,
        "payload_digest": digest,
        "missing_fields_count": missing_fields_count,
        "expires_at": expires_at or default_draft_expires_at(),
    }
    if created_at is not None:
        draft_kwargs["created_at"] = created_at
        draft_kwargs["updated_at"] = created_at
    draft = AssistantActionDraft(**draft_kwargs)
    session.add(draft)
    return draft


def read_assistant_draft_parameters(
    draft: AssistantActionDraft,
    *,
    cipher: Optional[AssistantContentEncryption] = None,
) -> dict[str, Any]:
    """Decrypt AssistantActionDraft.encrypted_parameters and verify payload_digest."""
    active_cipher = cipher or get_assistant_content_encryption()
    plaintext = active_cipher.decrypt(
        draft.encrypted_parameters,
        key_id=draft.encryption_key_id,
    )
    try:
        parsed = json.loads(plaintext)
    except Exception as exc:
        raise DecryptionError("Decrypted draft parameters are not valid JSON.") from exc
    if not isinstance(parsed, dict):
        raise DecryptionError("Decrypted draft parameters must be a JSON object.")
    if compute_payload_digest(parsed) != draft.payload_digest:
        raise DecryptionError("Decrypted draft parameters failed digest verification.")
    return parsed


def record_conversation_deletion(
    session: Session,
    *,
    tenant_id: int,
    owner_user_id: int,
    conversation_id: str,
    safe_reason: str = "user_deleted",
    deleted_at: Optional[datetime] = None,
    purge_completed_at: Optional[datetime] = None,
    expires_at: Optional[datetime] = None,
    record_id: Optional[str] = None,
) -> AssistantDeletionRecord:
    """Create a minimal tenant/owner-isolated deletion record without text or audio."""
    if safe_reason not in DELETION_RECORD_REASONS:
        raise ValueError(f"Unsupported safe_reason: {safe_reason!r}")
    if not isinstance(conversation_id, str) or not conversation_id.strip():
        raise ValueError("conversation_id must be a non-empty string.")
    ts = deleted_at or datetime.now(timezone.utc)
    record = AssistantDeletionRecord(
        id=record_id or str(uuid.uuid4()),
        tenant_id=tenant_id,
        owner_user_id=owner_user_id,
        conversation_id=conversation_id,
        safe_reason=safe_reason,
        deleted_at=ts,
        purge_completed_at=purge_completed_at,
        expires_at=expires_at,
    )
    session.add(record)
    return record
