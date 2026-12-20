"""API routes for Phase 2 Treatment Mining V1 (parked-revenue engine)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from backend import models
from backend.clinical.treatment_mining import (
    DEFAULT_ATTRIBUTION_WINDOW_DAYS,
    DEFAULT_DAYS_THRESHOLD,
    evaluate_treatment_mining,
    record_outreach,
    update_outreach,
)
from backend.core.permissions import Permission, require_permission
from backend.core.response import success_response
from backend.database import get_async_db
from backend.schemas.treatment_mining import (
    OutreachCreateRequest,
    OutreachUpdateRequest,
)

router = APIRouter(prefix="/treatment-mining", tags=["treatment-mining"])


@router.get("/summary")
async def get_treatment_mining_summary(
    days_threshold: int = Query(DEFAULT_DAYS_THRESHOLD, ge=1, le=365),
    attribution_window_days: int = Query(DEFAULT_ATTRIBUTION_WINDOW_DAYS, ge=1, le=180),
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.PATIENT_READ)),
):
    result = await evaluate_treatment_mining(
        db,
        current_user,
        days_threshold=days_threshold,
        attribution_window_days=attribution_window_days,
    )
    return success_response(result["summary"])


@router.get("/candidates")
async def get_treatment_mining_candidates(
    days_threshold: int = Query(DEFAULT_DAYS_THRESHOLD, ge=1, le=365),
    attribution_window_days: int = Query(DEFAULT_ATTRIBUTION_WINDOW_DAYS, ge=1, le=180),
    rule_key: str | None = Query(None),
    status: str | None = Query(None),
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.PATIENT_READ)),
):
    result = await evaluate_treatment_mining(
        db,
        current_user,
        days_threshold=days_threshold,
        attribution_window_days=attribution_window_days,
        rule_key=rule_key,
        status_filter=status,
    )
    return success_response(result)


@router.post("/outreach")
async def create_treatment_mining_outreach(
    payload: OutreachCreateRequest,
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.PATIENT_UPDATE)),
):
    record = await record_outreach(db, current_user, payload)
    return success_response(record)


@router.patch("/outreach/{outreach_id}")
async def patch_treatment_mining_outreach(
    outreach_id: int,
    payload: OutreachUpdateRequest,
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.PATIENT_UPDATE)),
):
    record = await update_outreach(db, current_user, outreach_id, payload)
    return success_response(record)
