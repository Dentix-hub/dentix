"""Owner-scoped AI assistant conversation service (T015 / Slice A03).

Enforces:
- Tenant + owner isolation in both ORM queries and PostgreSQL RLS (`rls.tenant_id`, `rls.user_id`).
- Patient visibility revalidation on create, list, get, and append.
- Owner-only soft delete even after patient access is revoked, without leaking patient text,
  immediately hiding content, cancelling non-executing drafts (`collecting`/`ready`),
  preserving `executing` and terminal drafts/execution receipts, and recording a tombstone.
- Fail-closed envelope encryption/decryption via `assistant_storage`.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, List, Optional

from fastapi import HTTPException
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from backend import models
from backend.ai.read_provenance import safe_stored_message_for_actor
from backend.core.security import DecryptionError, EncryptionError
from backend.models.assistant import (
    CONVERSATION_RETENTION_DAYS,
    AssistantActionDraft,
    AssistantConversation,
    AssistantDeletionRecord,
    AssistantMessage,
    AssistantRequestRun,
)
from backend.schemas.assistant_conversations import (
    AssistantConversationDeleteResult,
    AssistantConversationDetail,
    AssistantConversationSummary,
    AssistantMessageAppendResult,
    AssistantMessageRead,
    AssistantSourceRef,
    ConversationAppendMessageRequest,
    ConversationCreateRequest,
    ConversationKind,
)
from backend.services.assistant_rollout_service import (
    evaluate_assistant_emergency_block,
    evaluate_assistant_surface_access,
    raise_assistant_rollout_http_error,
)
from backend.services.assistant_storage import (
    persisted_message_anchor,
    read_assistant_message_content,
    record_conversation_deletion,
    store_assistant_message,
)
from backend.services.visibility_service import get_visibility_service

logger = logging.getLogger(__name__)

_MUTABLE_UNEXECUTED_DRAFT_STATES: tuple[str, ...] = ("collecting", "ready")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _require_tenant_and_user(
    current_user: models.User,
    tenant_id: Optional[int],
) -> tuple[int, int]:
    user_id = getattr(current_user, "id", None)
    user_tenant_id = getattr(current_user, "tenant_id", None)
    effective_tenant_id = tenant_id if tenant_id is not None else user_tenant_id
    if (
        user_id is None
        or effective_tenant_id is None
        or user_tenant_id is None
        or int(user_tenant_id) != int(effective_tenant_id)
    ):
        raise HTTPException(status_code=403, detail="Tenant context mismatch.")
    return int(effective_tenant_id), int(user_id)


async def _bind_postgres_rls_context(
    db: AsyncSession,
    *,
    tenant_id: int,
    user_id: int,
) -> None:
    bind = db.get_bind()
    dialect_name = getattr(getattr(bind, "dialect", None), "name", None)
    if dialect_name == "postgresql":
        await db.execute(
            text(
                "SELECT set_config('rls.tenant_id', :tid, true), "
                "set_config('rls.user_id', :uid, true)"
            ),
            {"tid": str(tenant_id), "uid": str(user_id)},
        )


def _to_summary(conv: AssistantConversation) -> AssistantConversationSummary:
    return AssistantConversationSummary(
        id=conv.id,
        kind=conv.kind,  # type: ignore[arg-type]
        patient_id=conv.patient_id,
        last_message_at=conv.last_message_at,
        expires_at=conv.expires_at,
        version=conv.version,
        created_at=conv.created_at,
        updated_at=conv.updated_at,
    )


def _decrypt_message(msg: AssistantMessage) -> AssistantMessageRead:
    try:
        plaintext = read_assistant_message_content(msg)
    except (EncryptionError, DecryptionError) as exc:
        logger.error(
            "Failed to decrypt assistant message id=%s conversation_id=%s: %s",
            msg.id,
            msg.conversation_id,
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=503,
            detail="Conversation content cannot be decrypted.",
        ) from exc
    return AssistantMessageRead(
        id=msg.id,
        conversation_id=msg.conversation_id,
        author=msg.author,
        content=plaintext,
        source_refs=_extract_public_source_refs(msg.source_refs),
        created_at=msg.created_at,
    )


def _extract_client_request_id(source_refs: Any) -> Optional[str]:
    if isinstance(source_refs, dict):
        val = source_refs.get("client_request_id")
        if isinstance(val, str) and val:
            return val
    return None


def _extract_public_source_refs(source_refs: Any) -> Optional[List[AssistantSourceRef]]:
    if source_refs is None:
        return None
    raw_items: Any = None
    if isinstance(source_refs, list):
        raw_items = source_refs
    elif isinstance(source_refs, dict):
        raw_items = source_refs.get("refs")
    if not isinstance(raw_items, list) or not raw_items:
        return None
    return [
        AssistantSourceRef(kind=item["kind"], id=int(item["id"]))
        for item in raw_items
        if isinstance(item, dict) and "kind" in item and "id" in item
    ] or None


def _merge_source_refs(
    canonical_refs: Optional[List[dict[str, Any]]],
    client_request_id: Optional[str],
) -> Optional[dict[str, Any] | list[dict[str, Any]]]:
    if not client_request_id:
        return canonical_refs
    return {
        "refs": canonical_refs or [],
        "client_request_id": client_request_id,
    }


def _merge_message_source_refs(
    canonical_refs: Optional[List[dict[str, Any]]],
    *,
    provider_excluded: bool = False,
) -> Optional[dict[str, Any] | list[dict[str, Any]]]:
    """Attach durable internal provider-exclusion metadata without altering public source_refs."""
    if not provider_excluded:
        return canonical_refs
    payload: dict[str, Any] = {
        "provider_excluded": True,
        "local_scope": "patient_registration",
    }
    if canonical_refs:
        payload["refs"] = canonical_refs
    return payload


def is_message_provider_excluded(source_refs: Any) -> bool:
    """Return True if a stored AssistantMessage is durably marked local-only (excluded from provider/RAG)."""
    return isinstance(source_refs, dict) and source_refs.get("provider_excluded") is True


async def _validate_and_canonicalize_source_refs(
    db: AsyncSession,
    *,
    current_user: models.User,
    tenant_id: int,
    source_refs: Optional[List[AssistantSourceRef]],
) -> Optional[List[dict[str, Any]]]:
    if not source_refs:
        return None

    visibility = get_visibility_service(db, current_user, tenant_id)
    seen: set[tuple[str, int]] = set()
    canonical: List[dict[str, Any]] = []

    for ref in source_refs:
        key = (ref.kind, int(ref.id))
        if key in seen:
            continue
        seen.add(key)

        if ref.kind == "patient":
            if not await visibility.can_view_patient(ref.id):
                raise HTTPException(status_code=404, detail="Referenced entity not found")
        elif ref.kind == "appointment":
            patient_id = (
                await db.execute(
                    select(models.Appointment.patient_id).where(
                        models.Appointment.id == ref.id,
                        models.Appointment.tenant_id == tenant_id,
                    )
                )
            ).scalar_one_or_none()
            row_exists = (
                await db.execute(
                    select(models.Appointment.id).where(
                        models.Appointment.id == ref.id,
                        models.Appointment.tenant_id == tenant_id,
                    )
                )
            ).scalar_one_or_none()
            if row_exists is None or (
                patient_id is not None and not await visibility.can_view_patient(patient_id)
            ):
                raise HTTPException(status_code=404, detail="Referenced entity not found")
        elif ref.kind == "care_session":
            patient_id = (
                await db.execute(
                    select(models.CareSession.patient_id).where(
                        models.CareSession.id == ref.id,
                        models.CareSession.tenant_id == tenant_id,
                    )
                )
            ).scalar_one_or_none()
            if patient_id is None or not await visibility.can_view_patient(patient_id):
                raise HTTPException(status_code=404, detail="Referenced entity not found")
        elif ref.kind == "treatment":
            row = (
                await db.execute(
                    select(models.Treatment.id, models.Treatment.patient_id).where(
                        models.Treatment.id == ref.id,
                        models.Treatment.tenant_id == tenant_id,
                        models.Treatment.is_deleted == False,  # noqa: E712
                    )
                )
            ).first()
            if row is None or (
                row.patient_id is not None and not await visibility.can_view_patient(row.patient_id)
            ):
                raise HTTPException(status_code=404, detail="Referenced entity not found")
        elif ref.kind == "treatment_plan":
            row = (
                await db.execute(
                    select(
                        models.ClinicalTreatmentPlan.id,
                        models.ClinicalTreatmentPlan.patient_id,
                    ).where(
                        models.ClinicalTreatmentPlan.id == ref.id,
                        models.ClinicalTreatmentPlan.tenant_id == tenant_id,
                    )
                )
            ).first()
            if row is None or (
                row.patient_id is not None and not await visibility.can_view_patient(row.patient_id)
            ):
                raise HTTPException(status_code=404, detail="Referenced entity not found")
        elif ref.kind == "payment":
            row = (
                await db.execute(
                    select(models.Payment.id, models.Payment.patient_id).where(
                        models.Payment.id == ref.id,
                        models.Payment.tenant_id == tenant_id,
                    )
                )
            ).first()
            if row is None or (
                row.patient_id is not None and not await visibility.can_view_patient(row.patient_id)
            ):
                raise HTTPException(status_code=404, detail="Referenced entity not found")

        canonical.append({"kind": ref.kind, "id": int(ref.id)})

    return canonical


async def create_conversation(
    db: AsyncSession,
    *,
    current_user: models.User,
    tenant_id: Optional[int],
    payload: ConversationCreateRequest,
) -> AssistantConversationSummary:
    effective_tenant_id, user_id = _require_tenant_and_user(current_user, tenant_id)
    await _bind_postgres_rls_context(db, tenant_id=effective_tenant_id, user_id=user_id)
    surface_block = await evaluate_assistant_surface_access(
        db,
        tenant_id=effective_tenant_id,
        require_durable_rollout=True,
        check_emergency=True,
    )
    if surface_block:
        raise_assistant_rollout_http_error(*surface_block)

    if payload.kind == "patient":
        assert payload.patient_id is not None
        visibility = get_visibility_service(db, current_user, effective_tenant_id)
        if not await visibility.can_view_patient(payload.patient_id):
            raise HTTPException(status_code=404, detail="Patient not found")

    # T036: an empty conversation anchors its 30-day lifetime at created_at.
    # Use one UTC instant for both fields so the persisted expires_at equals
    # created_at + 30 days exactly (no microsecond clock-read skew).
    created_now = datetime.now(timezone.utc)
    conv = AssistantConversation(
        id=str(uuid.uuid4()),
        tenant_id=effective_tenant_id,
        owner_user_id=user_id,
        kind=payload.kind,
        patient_id=payload.patient_id,
        created_at=created_now,
        updated_at=created_now,
        expires_at=created_now + timedelta(days=CONVERSATION_RETENTION_DAYS),
    )
    db.add(conv)
    await db.commit()
    await _bind_postgres_rls_context(db, tenant_id=effective_tenant_id, user_id=user_id)
    await db.refresh(conv)
    return _to_summary(conv)


async def list_conversations(
    db: AsyncSession,
    *,
    current_user: models.User,
    tenant_id: Optional[int],
    kind: Optional[ConversationKind] = None,
    patient_id: Optional[int] = None,
    limit: int = 50,
    offset: int = 0,
) -> List[AssistantConversationSummary]:
    effective_tenant_id, user_id = _require_tenant_and_user(current_user, tenant_id)
    await _bind_postgres_rls_context(db, tenant_id=effective_tenant_id, user_id=user_id)
    emergency_block = await evaluate_assistant_emergency_block(db, effective_tenant_id)
    if emergency_block:
        raise_assistant_rollout_http_error(*emergency_block)

    now = _utcnow()
    stmt = (
        select(AssistantConversation)
        .where(
            AssistantConversation.tenant_id == effective_tenant_id,
            AssistantConversation.owner_user_id == user_id,
            AssistantConversation.deleted_at.is_(None),
            AssistantConversation.expires_at > now,
        )
        .order_by(
            func.coalesce(
                AssistantConversation.last_message_at,
                AssistantConversation.created_at,
            ).desc(),
            AssistantConversation.id.desc(),
        )
    )
    if kind is not None:
        stmt = stmt.where(AssistantConversation.kind == kind)
    if patient_id is not None:
        stmt = stmt.where(AssistantConversation.patient_id == patient_id)

    res = await db.execute(stmt)
    conversations = list(res.scalars().all())

    has_patient_convs = any(c.kind == "patient" and c.patient_id is not None for c in conversations)
    visible_patient_ids: set[int] = set()
    if has_patient_convs:
        visibility = get_visibility_service(db, current_user, effective_tenant_id)
        visible_patient_ids = await visibility.get_visible_patient_ids()

    accessible: List[AssistantConversationSummary] = []
    for conv in conversations:
        if conv.kind == "patient" and conv.patient_id not in visible_patient_ids:
            continue
        accessible.append(_to_summary(conv))

    return accessible[offset : offset + limit]


async def get_conversation(
    db: AsyncSession,
    *,
    current_user: models.User,
    tenant_id: Optional[int],
    conversation_id: str,
) -> AssistantConversationDetail:
    effective_tenant_id, user_id = _require_tenant_and_user(current_user, tenant_id)
    await _bind_postgres_rls_context(db, tenant_id=effective_tenant_id, user_id=user_id)
    emergency_block = await evaluate_assistant_emergency_block(db, effective_tenant_id)
    if emergency_block:
        raise_assistant_rollout_http_error(*emergency_block)

    now = _utcnow()
    stmt = select(AssistantConversation).where(
        AssistantConversation.id == conversation_id,
        AssistantConversation.tenant_id == effective_tenant_id,
        AssistantConversation.owner_user_id == user_id,
        AssistantConversation.deleted_at.is_(None),
        AssistantConversation.expires_at > now,
    )
    conv = (await db.execute(stmt)).scalars().first()
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found")

    tombstone_stmt = select(AssistantDeletionRecord.id).where(
        AssistantDeletionRecord.tenant_id == effective_tenant_id,
        AssistantDeletionRecord.owner_user_id == user_id,
        AssistantDeletionRecord.conversation_id == conv.id,
    )
    if (await db.execute(tombstone_stmt)).first() is not None:
        raise HTTPException(status_code=404, detail="Conversation not found")

    visibility = get_visibility_service(db, current_user, effective_tenant_id)
    if conv.kind == "patient":
        if conv.patient_id is None or not await visibility.can_view_patient(conv.patient_id):
            raise HTTPException(
                status_code=403,
                detail="Patient access is no longer available for this conversation.",
            )

    msg_stmt = (
        select(AssistantMessage)
        .where(
            AssistantMessage.conversation_id == conv.id,
            AssistantMessage.tenant_id == effective_tenant_id,
        )
        .order_by(AssistantMessage.created_at.asc(), AssistantMessage.id.asc())
    )
    messages = list((await db.execute(msg_stmt)).scalars().all())

    # Server-owned tool provenance: an assistant message's originating read tool
    # is recorded on AssistantRequestRun, never in the client payload or message
    # text.  Past finance-wide text is re-checked against the CURRENT actor below.
    # Rows without a recorded tool (pre-T032) have no tool provenance and are
    # deliberately left unchanged.
    run_refs_stmt = select(AssistantRequestRun.execution_receipt_refs).where(
        AssistantRequestRun.conversation_id == conv.id,
        AssistantRequestRun.tenant_id == effective_tenant_id,
        AssistantRequestRun.owner_user_id == user_id,
    )
    tool_by_message: dict[str, str] = {}
    for run_refs in (await db.execute(run_refs_stmt)).scalars().all():
        if not isinstance(run_refs, dict):
            continue
        tool = run_refs.get("tool")
        assistant_msg_id = run_refs.get("assistant_message_id")
        if isinstance(tool, str) and isinstance(assistant_msg_id, str):
            tool_by_message[assistant_msg_id] = tool

    # Fail closed if any stored reference or payload patient scope was deleted or revoked
    collected_refs: List[AssistantSourceRef] = []
    seen_ref_keys: set[tuple[str, int]] = set()
    decrypted_messages: List[AssistantMessageRead] = []
    for m in messages:
        for ref in _extract_public_source_refs(m.source_refs) or []:
            key = (ref.kind, ref.id)
            if key not in seen_ref_keys:
                seen_ref_keys.add(key)
                collected_refs.append(ref)

        decrypted_item = _decrypt_message(m)
        if m.author == "assistant":
            safe_content = safe_stored_message_for_actor(
                tool_by_message.get(m.id), decrypted_item.content, user=current_user
            )
            if safe_content != decrypted_item.content:
                decrypted_item = decrypted_item.model_copy(update={"content": safe_content})
        if m.author == "tool":
            raw_content = decrypted_item.content.lstrip()
            if raw_content.startswith("{"):
                try:
                    parsed_payload = json.loads(raw_content)
                except (ValueError, TypeError):
                    parsed_payload = None
                if isinstance(parsed_payload, dict) and parsed_payload.get("__dentix_turn_payload_v1") is True:
                    for pid in parsed_payload.get("referenced_patient_ids") or []:
                        if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0:
                            if not await visibility.can_view_patient(pid):
                                raise HTTPException(
                                    status_code=403,
                                    detail="Patient access is no longer available for this conversation.",
                                )
                    continue
        decrypted_messages.append(decrypted_item)

    if collected_refs:
        await _validate_and_canonicalize_source_refs(
            db,
            current_user=current_user,
            tenant_id=effective_tenant_id,
            source_refs=collected_refs,
        )

    summary = _to_summary(conv)
    return AssistantConversationDetail(
        **summary.model_dump(),
        messages=decrypted_messages,
    )


async def append_message(
    db: AsyncSession,
    *,
    current_user: models.User,
    tenant_id: Optional[int],
    conversation_id: str,
    payload: ConversationAppendMessageRequest,
) -> AssistantMessageAppendResult:
    effective_tenant_id, user_id = _require_tenant_and_user(current_user, tenant_id)
    await _bind_postgres_rls_context(db, tenant_id=effective_tenant_id, user_id=user_id)
    surface_block = await evaluate_assistant_surface_access(
        db,
        tenant_id=effective_tenant_id,
        require_durable_rollout=True,
        check_emergency=True,
    )
    if surface_block:
        raise_assistant_rollout_http_error(*surface_block)

    now = _utcnow()
    stmt = (
        select(AssistantConversation)
        .where(
            AssistantConversation.id == conversation_id,
            AssistantConversation.tenant_id == effective_tenant_id,
            AssistantConversation.owner_user_id == user_id,
            AssistantConversation.deleted_at.is_(None),
            AssistantConversation.expires_at > now,
        )
        .with_for_update()
    )
    conv = (await db.execute(stmt)).scalars().first()
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found")

    if conv.kind == "patient":
        visibility = get_visibility_service(db, current_user, effective_tenant_id)
        if conv.patient_id is None or not await visibility.can_view_patient(conv.patient_id):
            raise HTTPException(
                status_code=403,
                detail="Patient access is no longer available for this conversation.",
            )

    canonical_refs = await _validate_and_canonicalize_source_refs(
        db,
        current_user=current_user,
        tenant_id=effective_tenant_id,
        source_refs=payload.source_refs,
    )

    if payload.client_request_id:
        existing_stmt = (
            select(AssistantMessage)
            .where(
                AssistantMessage.conversation_id == conv.id,
                AssistantMessage.tenant_id == effective_tenant_id,
            )
            .order_by(AssistantMessage.created_at.desc(), AssistantMessage.id.desc())
        )
        existing_msgs = list((await db.execute(existing_stmt)).scalars().all())
        for existing in existing_msgs:
            if _extract_client_request_id(existing.source_refs) == payload.client_request_id:
                decrypted = _decrypt_message(existing)
                existing_refs = [
                    {"kind": ref.kind, "id": ref.id} for ref in (decrypted.source_refs or [])
                ]
                if (
                    existing.author != payload.author
                    or decrypted.content != payload.content
                    or existing_refs != (canonical_refs or [])
                ):
                    raise HTTPException(
                        status_code=409,
                        detail="Conflicting replay for client_request_id.",
                    )
                return AssistantMessageAppendResult(
                    conversation_id=conv.id,
                    conversation_version=conv.version,
                    replayed=True,
                    message=decrypted,
                )

    stored_refs = _merge_source_refs(canonical_refs, payload.client_request_id)
    try:
        msg = store_assistant_message(
            db,  # type: ignore[arg-type]
            conversation_id=conv.id,
            tenant_id=effective_tenant_id,
            author=payload.author,
            content=payload.content,
            source_refs=stored_refs,
        )
    except EncryptionError as exc:
        logger.error("Failed to encrypt assistant message: %s", type(exc).__name__)
        raise HTTPException(
            status_code=503,
            detail="Assistant content encryption is unavailable.",
        ) from exc

    # T036/R3: anchor at the exact persisted message timestamp (the last stored
    # user/assistant/tool payload row), not the clock read at request start.
    anchor = await persisted_message_anchor(
        db, conversation_id=conv.id, tenant_id=effective_tenant_id
    ) or _as_utc(conv.created_at) or now
    conv.last_message_at = anchor
    conv.expires_at = anchor + timedelta(days=CONVERSATION_RETENTION_DAYS)
    conv.version = conv.version + 1

    await db.commit()
    await _bind_postgres_rls_context(db, tenant_id=effective_tenant_id, user_id=user_id)
    await db.refresh(msg)
    await db.refresh(conv)

    return AssistantMessageAppendResult(
        conversation_id=conv.id,
        conversation_version=conv.version,
        replayed=False,
        message=_decrypt_message(msg),
    )


async def delete_conversation(
    db: AsyncSession,
    *,
    current_user: models.User,
    tenant_id: Optional[int],
    conversation_id: str,
) -> AssistantConversationDeleteResult:
    """Soft-delete an owner's conversation, invalidate unexecuted drafts, and record tombstone.

    - Permitted even when patient visibility was revoked, without exposing any patient text.
    - Leaves `executing` and terminal drafts as well as `assistant_executions` receipts untouched.
    - Idempotent on repeated DELETE requests.
    """
    effective_tenant_id, user_id = _require_tenant_and_user(current_user, tenant_id)
    await _bind_postgres_rls_context(db, tenant_id=effective_tenant_id, user_id=user_id)

    now = _utcnow()
    conv_stmt = (
        select(AssistantConversation)
        .where(
            AssistantConversation.id == conversation_id,
            AssistantConversation.tenant_id == effective_tenant_id,
            AssistantConversation.owner_user_id == user_id,
        )
        .with_for_update()
    )
    conv = (await db.execute(conv_stmt)).scalars().first()
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found")

    drafts_stmt = (
        select(AssistantActionDraft)
        .where(
            AssistantActionDraft.conversation_id == conv.id,
            AssistantActionDraft.tenant_id == effective_tenant_id,
            AssistantActionDraft.owner_user_id == user_id,
        )
        .order_by(AssistantActionDraft.id.asc())
        .with_for_update()
    )
    drafts = list((await db.execute(drafts_stmt)).scalars().all())
    executing_count = sum(1 for d in drafts if d.state == "executing")

    if conv.deleted_at is not None:
        tombstone_stmt = select(AssistantDeletionRecord.id).where(
            AssistantDeletionRecord.tenant_id == effective_tenant_id,
            AssistantDeletionRecord.owner_user_id == user_id,
            AssistantDeletionRecord.conversation_id == conv.id,
        )
        has_tombstone = (await db.execute(tombstone_stmt)).first() is not None
        if not has_tombstone:
            record_conversation_deletion(
                db,  # type: ignore[arg-type]
                tenant_id=effective_tenant_id,
                owner_user_id=user_id,
                conversation_id=conv.id,
                safe_reason="user_deleted",
                deleted_at=_as_utc(conv.deleted_at) or now,
            )
            await db.commit()
        return AssistantConversationDeleteResult(
            conversation_id=conv.id,
            deleted=True,
            already_deleted=True,
            invalidated_drafts_count=0,
            has_executing_drafts=executing_count > 0,
            executing_drafts_count=executing_count,
            tombstone_recorded=True,
        )

    conv.deleted_at = now
    conv.version = conv.version + 1

    invalidated_count = 0
    for draft in drafts:
        if draft.state in _MUTABLE_UNEXECUTED_DRAFT_STATES:
            draft.state = "cancelled"
            draft.invalidated_at = now
            invalidated_count += 1

    record_conversation_deletion(
        db,  # type: ignore[arg-type]
        tenant_id=effective_tenant_id,
        owner_user_id=user_id,
        conversation_id=conv.id,
        safe_reason="user_deleted",
        deleted_at=now,
    )
    await db.commit()

    return AssistantConversationDeleteResult(
        conversation_id=conv.id,
        deleted=True,
        already_deleted=False,
        invalidated_drafts_count=invalidated_count,
        has_executing_drafts=executing_count > 0,
        executing_drafts_count=executing_count,
        tombstone_recorded=True,
    )
