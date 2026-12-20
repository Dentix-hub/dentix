"""Doctor and public API routes for Phase 4B shareable treatment-plan links."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from backend import models
from backend.core.client_ip import get_real_client_ip
from backend.core.limiter import limiter
from backend.core.permissions import Permission, require_permission
from backend.core.response import success_response
from backend.database import get_async_db
from backend.schemas.plan_share import (
    PlanShareApproveRequest,
    PlanShareLinkCreateRequest,
)
from backend.services.plan_share_service import (
    approve_public_plan_share,
    create_plan_share_link,
    list_plan_share_links,
    open_public_plan_share,
    revoke_plan_share_link,
)

SECURITY_HEADERS = {
    "Cache-Control": "no-store, no-cache, must-revalidate, private",
    "Pragma": "no-cache",
    "X-Robots-Tag": "noindex, nofollow",
    "Referrer-Policy": "no-referrer",
}

router = APIRouter(prefix="/plan-share", tags=["plan-share"])
public_router = APIRouter(prefix="/public/plan-share", tags=["public-plan-share"])


def _public_error_response(exc: HTTPException) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail},
        headers=SECURITY_HEADERS,
    )


@router.post("/plans/{plan_id}")
async def create_share_link(
    plan_id: int,
    payload: PlanShareLinkCreateRequest,
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.CLINICAL_WRITE)),
):
    data = await create_plan_share_link(
        db,
        current_user,
        plan_id,
        expires_in_days=payload.expires_in_days,
        require_phone_last4=payload.require_phone_last4,
    )
    return success_response(data)


@router.get("/plans/{plan_id}")
async def list_share_links(
    plan_id: int,
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.CLINICAL_READ)),
):
    data = await list_plan_share_links(db, current_user, plan_id)
    return success_response(data)


@router.post("/{link_id}/revoke")
async def revoke_share_link(
    link_id: int,
    request: Request,
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.CLINICAL_WRITE)),
):
    data = await revoke_plan_share_link(
        db,
        current_user,
        link_id,
        client_ip=get_real_client_ip(request),
    )
    return success_response(data)


@public_router.get("/{token}")
@limiter.limit("20/minute")
async def public_get_shared_plan(
    token: str,
    request: Request,
    x_share_phone_last4: str | None = Header(default=None, alias="X-Share-Phone-Last4"),
    db: AsyncSession = Depends(get_async_db),
):
    try:
        data = await open_public_plan_share(
            db,
            token,
            client_ip=get_real_client_ip(request),
            phone_last4=x_share_phone_last4,
        )
        return JSONResponse(
            status_code=200,
            content={"success": True, "data": data},
            headers=SECURITY_HEADERS,
        )
    except HTTPException as exc:
        return _public_error_response(exc)


@public_router.post("/{token}/approve")
@limiter.limit("10/minute")
async def public_approve_shared_plan(
    token: str,
    request: Request,
    payload: PlanShareApproveRequest | None = None,
    x_share_phone_last4: str | None = Header(default=None, alias="X-Share-Phone-Last4"),
    db: AsyncSession = Depends(get_async_db),
):
    phone_last4 = (payload.phone_last4 if payload else None) or x_share_phone_last4
    try:
        data = await approve_public_plan_share(
            db,
            token,
            client_ip=get_real_client_ip(request),
            phone_last4=phone_last4,
        )
        return JSONResponse(
            status_code=200,
            content={"success": True, "data": data},
            headers=SECURITY_HEADERS,
        )
    except HTTPException as exc:
        return _public_error_response(exc)
