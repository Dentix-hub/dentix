"""
AI Router - Smart Dent Clinic
Handles AI query endpoint via AIService.
"""

from typing import Optional

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession
import logging

from backend.core.response import StandardResponse, success_response
from backend import models
from backend.database import get_async_db
from backend.services.ai_service import AIService
from backend.services.assistant_application_service import AssistantApplicationService
from backend.schemas.ai import AIQueryRequest, AIQueryResponse
from backend.schemas.assistant_conversations import AssistantTurnResult
from backend.ai.tools.registry import tool_registry
from backend.core.limiter import limiter
from backend.core.permissions import Permission, require_permission
from backend.core.tenancy import get_current_tenant_id

logger = logging.getLogger(__name__)

from backend.services.assistant_restore_admission import require_assistant_restore_gate

# T037 (A07): additional fail-closed restore-gate admission check on the AI turn
# route, preserving all existing permission/tenant dependencies.
router = APIRouter(
    prefix="/ai",
    tags=["AI Assistant"],
    dependencies=[Depends(require_assistant_restore_gate)],
)


@router.post("/query", response_model=AIQueryResponse)
@limiter.limit("10/minute")
async def ai_query(
    query_data: AIQueryRequest,
    request: Request,
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.AI_CHAT)),
):
    """
    Process AI queries using the Smart Agent Service.
    """
    service = AIService(db, current_user)
    trace_id = getattr(request.state, "trace_id", None)
    idempotency_key = query_data.idempotency_key or request.headers.get("X-Idempotency-Key")

    return await service.process_query(
        text=query_data.text,
        context=[m.dict() for m in query_data.context] if query_data.context else None,
        last_patient_name=query_data.last_patient_name,
        trace_id=trace_id,
        scribe_mode=query_data.scribe_mode,
        idempotency_key=idempotency_key,
        conversation_id=query_data.conversation_id,
        source_refs=query_data.source_refs,
        confirmed=query_data.confirmed,
    )


@router.get("/requests/{request_id}", response_model=StandardResponse[AssistantTurnResult])
async def get_ai_request_result(
    request_id: str,
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.AI_CHAT)),
    tenant_id: Optional[int] = Depends(get_current_tenant_id),
):
    """Retrieve a saved AI request result or status (SPEC §8) without re-running inference."""
    app_service = AssistantApplicationService(db, current_user, tenant_id=tenant_id)
    result = await app_service.get_request_result(request_id)
    return success_response(data=result, message="Request result retrieved")


@router.get("/tools")
async def list_tools(
    current_user: models.User = Depends(require_permission(Permission.AI_CHAT)),
):
    """List all available AI tools."""
    tools = tool_registry.all()
    return success_response(data=[
        {"name": t.name, "description": t.description, "parameters": t.parameters}
        for t in tools
    ], message="Tools retrieved")
