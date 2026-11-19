"""Owner-scoped AI assistant conversation router (T015 / Slice A03)."""

from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from backend import database, models
from backend.core.permissions import Permission, require_permission
from backend.core.response import StandardResponse, success_response
from backend.core.tenancy import get_current_tenant_id
from backend.schemas.assistant_conversations import (
    AssistantConversationDeleteResult,
    AssistantConversationDetail,
    AssistantConversationSummary,
    AssistantMessageAppendResult,
    AssistantTurnResult,
    ConversationAppendMessageRequest,
    ConversationCreateRequest,
    ConversationKind,
    ConversationSendRequest,
)
from backend.services import assistant_conversations_service
from backend.services.assistant_application_service import AssistantApplicationService

from backend.services.assistant_restore_admission import require_assistant_restore_gate

# T037 (A07): fail-closed admission guard.  This is an *additional* check on top
# of the existing RBAC dependencies; it does not grant any capability.  A CLOSED
# restore gate refuses conversation reads/writes before any restored content is
# served, bound to the startup state computed from the durable target marker.
router = APIRouter(
    prefix="/ai/conversations",
    tags=["AI Assistant Conversations"],
    dependencies=[Depends(require_assistant_restore_gate)],
)


@router.post(
    "",
    response_model=StandardResponse[AssistantConversationSummary],
    status_code=201,
)
async def create_assistant_conversation(
    payload: ConversationCreateRequest,
    db: AsyncSession = Depends(database.get_async_db),
    current_user: models.User = Depends(require_permission(Permission.AI_CHAT)),
    tenant_id: Optional[int] = Depends(get_current_tenant_id),
):
    """Create a new owner-scoped general or patient conversation."""
    result = await assistant_conversations_service.create_conversation(
        db,
        current_user=current_user,
        tenant_id=tenant_id,
        payload=payload,
    )
    return success_response(data=result, message="Conversation created")


@router.get(
    "",
    response_model=StandardResponse[List[AssistantConversationSummary]],
)
async def list_assistant_conversations(
    kind: Optional[ConversationKind] = Query(default=None),
    patient_id: Optional[int] = Query(default=None, gt=0),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(database.get_async_db),
    current_user: models.User = Depends(require_permission(Permission.AI_CHAT)),
    tenant_id: Optional[int] = Depends(get_current_tenant_id),
):
    """List active owner-scoped conversations after patient visibility revalidation."""
    result = await assistant_conversations_service.list_conversations(
        db,
        current_user=current_user,
        tenant_id=tenant_id,
        kind=kind,
        patient_id=patient_id,
        limit=limit,
        offset=offset,
    )
    return success_response(data=result, message="Conversations retrieved")


@router.get(
    "/{conversation_id}",
    response_model=StandardResponse[AssistantConversationDetail],
)
async def get_assistant_conversation(
    conversation_id: str,
    db: AsyncSession = Depends(database.get_async_db),
    current_user: models.User = Depends(require_permission(Permission.AI_CHAT)),
    tenant_id: Optional[int] = Depends(get_current_tenant_id),
):
    """Retrieve an owner's conversation and decrypted messages after patient revalidation."""
    result = await assistant_conversations_service.get_conversation(
        db,
        current_user=current_user,
        tenant_id=tenant_id,
        conversation_id=conversation_id,
    )
    return success_response(data=result, message="Conversation retrieved")


@router.post(
    "/{conversation_id}/messages",
    response_model=StandardResponse[AssistantMessageAppendResult],
)
async def append_assistant_message(
    conversation_id: str,
    payload: ConversationAppendMessageRequest,
    db: AsyncSession = Depends(database.get_async_db),
    current_user: models.User = Depends(require_permission(Permission.AI_CHAT)),
    tenant_id: Optional[int] = Depends(get_current_tenant_id),
):
    """Append a user/assistant message (or replay an idempotent client_request_id)."""
    result = await assistant_conversations_service.append_message(
        db,
        current_user=current_user,
        tenant_id=tenant_id,
        conversation_id=conversation_id,
        payload=payload,
    )
    return success_response(data=result, message="Message stored")


@router.post(
    "/{conversation_id}/send",
    response_model=StandardResponse[AssistantTurnResult],
)
async def send_assistant_conversation_message(
    conversation_id: str,
    payload: ConversationSendRequest,
    request: Request,
    db: AsyncSession = Depends(database.get_async_db),
    current_user: models.User = Depends(require_permission(Permission.AI_CHAT)),
    tenant_id: Optional[int] = Depends(get_current_tenant_id),
):
    """Send a user turn through T015-T020 server-stored history, sanitization, and gateway chain."""
    if not payload.client_request_id:
        header_key = request.headers.get("X-Idempotency-Key")
        if header_key:
            payload = payload.model_copy(update={"client_request_id": header_key})
    trace_id = getattr(request.state, "trace_id", None)
    app_service = AssistantApplicationService(db, current_user, tenant_id=tenant_id)
    result = await app_service.send_conversation_message(
        conversation_id,
        payload,
        trace_id=trace_id,
    )
    return success_response(data=result, message="Conversation turn processed")


@router.delete(
    "/{conversation_id}",
    response_model=StandardResponse[AssistantConversationDeleteResult],
)
async def delete_assistant_conversation(
    conversation_id: str,
    db: AsyncSession = Depends(database.get_async_db),
    current_user: models.User = Depends(require_permission(Permission.AI_CHAT)),
    tenant_id: Optional[int] = Depends(get_current_tenant_id),
):
    """Hide an owner's conversation, cancel unexecuted drafts, and record a tombstone."""
    result = await assistant_conversations_service.delete_conversation(
        db,
        current_user=current_user,
        tenant_id=tenant_id,
        conversation_id=conversation_id,
    )
    return success_response(data=result, message="Conversation deleted")
