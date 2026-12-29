"""Owner-scoped AI assistant action draft review, edit, confirm, and cancel router (T021 / Slice A05)."""

from __future__ import annotations

from decimal import Decimal
import json
from typing import Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from backend import database, models
from backend.core.client_contract import (
    CLIENT_CONTRACT_VERSION_HEADER,
    parse_restore_epoch_header,
)
from backend.core.permissions import Permission, require_permission
from backend.core.response import StandardResponse, success_response
from backend.core.tenancy import get_current_tenant_id
from backend.schemas.assistant_actions import (
    ActionCancelResult,
    ActionConfirmResult,
    ActionDraftCancelRequest,
    ActionDraftConfirmRequest,
    ActionDraftPatchRequest,
)
from backend.schemas.assistant_conversations import AssistantActionDraftPreview
from backend.services.assistant_action_executor import (
    ActionWriterRegistry,
    get_action_writer_registry,
)
from backend.services.assistant_actions_service import AssistantActionsService

from backend.services.assistant_restore_admission import require_assistant_restore_gate

# T037 (A07): additional fail-closed restore-gate admission check; existing
# RBAC dependencies are unchanged.  No restored draft/confirmation is served
# while the durable target marker is CLOSED.
router = APIRouter(
    prefix="/ai/actions",
    tags=["AI Assistant Actions"],
    dependencies=[Depends(require_assistant_restore_gate)],
)


@router.get(
    "/{action_id}",
    response_model=StandardResponse[AssistantActionDraftPreview],
)
async def get_assistant_action_draft(
    action_id: str,
    db: AsyncSession = Depends(database.get_async_db),
    current_user: models.User = Depends(require_permission(Permission.AI_CHAT)),
    tenant_id: Optional[int] = Depends(get_current_tenant_id),
):
    """Retrieve an owner-scoped action draft preview after live authority and visibility checks."""
    service = AssistantActionsService(db, current_user, tenant_id=tenant_id)
    preview = await service.get_action_draft(action_id)
    return success_response(data=preview, message="Action draft retrieved")


def _reject_nonfinite_json_constant(token: str) -> None:
    raise ValueError(f"Non-finite JSON constant {token!r} is not supported.")


def _parse_lossless_json_float(token: str) -> Decimal:
    try:
        return Decimal(token)
    except (ArithmeticError, ValueError) as exc:
        raise ValueError("Out-of-range JSON numeric value.") from exc


@router.patch(
    "/{action_id}",
    response_model=StandardResponse[AssistantActionDraftPreview],
)
async def patch_assistant_action_draft(
    action_id: str,
    request: Request,
    payload: ActionDraftPatchRequest,
    db: AsyncSession = Depends(database.get_async_db),
    current_user: models.User = Depends(require_permission(Permission.AI_CHAT)),
    tenant_id: Optional[int] = Depends(get_current_tenant_id),
):
    """Edit an active action draft, creating a new version and invalidating old authority."""
    if payload.parameters is not None and (
        "amount" in payload.parameters or "cost" in payload.parameters
    ):
        raw_body = await request.body()
        if raw_body:
            try:
                raw_decoded = json.loads(
                    raw_body,
                    parse_float=_parse_lossless_json_float,
                    parse_constant=_reject_nonfinite_json_constant,
                )
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError, ArithmeticError) as exc:
                raise HTTPException(
                    status_code=422, detail="Invalid JSON decimal parameter."
                ) from exc
            if (
                isinstance(raw_decoded, dict)
                and isinstance(raw_decoded.get("parameters"), dict)
            ):
                updated_params = dict(payload.parameters)
                for decimal_key in ("amount", "cost"):
                    if decimal_key in raw_decoded["parameters"]:
                        updated_params[decimal_key] = raw_decoded["parameters"][decimal_key]
                payload = payload.model_copy(update={"parameters": updated_params})

    service = AssistantActionsService(db, current_user, tenant_id=tenant_id)
    preview = await service.patch_action_draft(action_id, payload)
    return success_response(data=preview, message="Action draft updated")


@router.post(
    "/{action_id}/confirm",
    response_model=StandardResponse[ActionConfirmResult],
)
async def confirm_assistant_action_draft(
    action_id: str,
    payload: ActionDraftConfirmRequest,
    request: Request,
    db: AsyncSession = Depends(database.get_async_db),
    current_user: models.User = Depends(require_permission(Permission.AI_CHAT)),
    tenant_id: Optional[int] = Depends(get_current_tenant_id),
    writer_registry: ActionWriterRegistry = Depends(get_action_writer_registry),
):
    """Verify server-bound confirmation challenge, version, and authority (T021/T022)."""
    raw_x_idem = request.headers.get("X-Idempotency-Key")
    raw_idem = request.headers.get("Idempotency-Key")
    if (
        raw_x_idem is not None
        and raw_idem is not None
        and raw_x_idem.strip() != raw_idem.strip()
    ):
        raise HTTPException(
            status_code=409,
            detail="Conflicting idempotency key headers.",
        )
    header_idem = raw_idem if raw_idem is not None else raw_x_idem
    client_contract_version = request.headers.get(CLIENT_CONTRACT_VERSION_HEADER)
    expected_restore_epoch = parse_restore_epoch_header(request)
    trace_id = getattr(request.state, "trace_id", None)
    service = AssistantActionsService(
        db, current_user, tenant_id=tenant_id, writer_registry=writer_registry
    )
    result = await service.confirm_action_draft(
        action_id,
        payload,
        header_idempotency_key=header_idem,
        trace_id=trace_id,
        expected_restore_epoch=expected_restore_epoch,
        client_contract_version=client_contract_version,
        enforce_http_v2_contract=True,
    )
    if result.execution_status == "uncertain":
        return JSONResponse(
            status_code=503,
            content={
                "success": False,
                "detail": result.message,
                "message": result.message,
                "data": result.model_dump(mode="json"),
            },
        )
    if result.execution_status in ("failed", "executing"):
        return JSONResponse(
            status_code=409,
            content={
                "success": False,
                "detail": result.message,
                "message": result.message,
                "data": result.model_dump(mode="json"),
            },
        )
    return success_response(data=result, message=result.message)


@router.post(
    "/{action_id}/cancel",
    response_model=StandardResponse[ActionCancelResult],
)
async def cancel_assistant_action_draft(
    action_id: str,
    request: Request,
    payload: Optional[ActionDraftCancelRequest] = Body(default=None),
    db: AsyncSession = Depends(database.get_async_db),
    current_user: models.User = Depends(require_permission(Permission.AI_CHAT)),
    tenant_id: Optional[int] = Depends(get_current_tenant_id),
):
    """Cancel an unexecuted action draft, distinguishing executing/finished states truthfully."""
    header_idem = request.headers.get("X-Idempotency-Key") or request.headers.get("Idempotency-Key")
    service = AssistantActionsService(db, current_user, tenant_id=tenant_id)
    status_code, result = await service.cancel_action_draft(
        action_id,
        payload,
        header_idempotency_key=header_idem,
    )
    if status_code != 200:
        return JSONResponse(
            status_code=status_code,
            content={
                "success": False,
                "detail": result.message,
                "message": result.message,
                "data": result.model_dump(mode="json"),
            },
        )
    return success_response(data=result, message=result.message)
