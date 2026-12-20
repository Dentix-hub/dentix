"""API routes for Phase 1B Medical Alerts (gated by medical_alert_confirm flag)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend import models
from backend.clinical.medical_alert_rules import (
    DISCLAIMER_KEY,
    evaluate_medical_alert_rules,
)
from backend.core.permissions import Permission, require_permission
from backend.core.response import success_response
from backend.database import get_async_db
from backend.schemas.medical_alerts import (
    MedicalAlertConfirmRequest,
    MedicalAlertEvaluateRequest,
)
from backend.services.feature_service import FeatureFlagService
from backend.services.medical_alert_flags import FEATURE_FLAG_MEDICAL_ALERT_CONFIRM
from backend.services.patient_access_service import ensure_patient_visible

router = APIRouter(prefix="/medical-alerts", tags=["medical-alerts"])


@router.post("/evaluate")
async def evaluate_patient_medical_alerts(
    payload: MedicalAlertEvaluateRequest,
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.CLINICAL_READ)),
):
    if current_user.tenant_id is None:
        return success_response(
            {
                "enabled": False,
                "alerts": [],
                "requires_confirmation": False,
                "disclaimer_key": DISCLAIMER_KEY,
            }
        )

    await ensure_patient_visible(db, current_user, payload.patient_id)
    patient = (
        await db.execute(
            select(models.Patient).where(
                models.Patient.id == payload.patient_id,
                models.Patient.tenant_id == current_user.tenant_id,
                models.Patient.is_deleted == False,  # noqa: E712
            )
        )
    ).scalars().first()
    if patient is None:
        raise HTTPException(status_code=404, detail="Patient not found")
    enabled = await FeatureFlagService.is_feature_enabled(
        db, FEATURE_FLAG_MEDICAL_ALERT_CONFIRM, current_user.tenant_id
    )
    if not enabled:
        return success_response(
            {
                "enabled": False,
                "alerts": [],
                "requires_confirmation": False,
                "disclaimer_key": DISCLAIMER_KEY,
            }
        )

    proc_code = payload.procedure_code
    proc_name = payload.procedure_name
    proc_category = payload.procedure_category

    if payload.procedure_id is not None:
        proc = (
            await db.execute(
                select(models.Procedure).where(
                    models.Procedure.id == payload.procedure_id,
                    or_(
                        models.Procedure.tenant_id == current_user.tenant_id,
                        models.Procedure.tenant_id.is_(None),
                    ),
                )
            )
        ).scalars().first()
        if proc is not None:
            proc_code = proc_code or proc.code
            proc_name = proc_name or proc.name
            proc_category = proc_category or proc.category

    items = evaluate_medical_alert_rules(
        medical_history=patient.medical_history,
        context=payload.context,
        procedure_code=proc_code,
        procedure_id=payload.procedure_id,
        procedure_category=proc_category,
        procedure_name=proc_name,
        attachment_purpose=payload.attachment_purpose,
        drug_names=payload.drug_names,
    )
    serialized = [item.to_dict() for item in items]
    return success_response(
        {
            "enabled": True,
            "alerts": serialized,
            "requires_confirmation": any(a["severity"] == "CONFIRM" for a in serialized),
            "disclaimer_key": DISCLAIMER_KEY,
        }
    )


@router.post("/confirm")
async def confirm_medical_alert(
    payload: MedicalAlertConfirmRequest,
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.CLINICAL_WRITE)),
):
    if current_user.tenant_id is None:
        raise HTTPException(status_code=404, detail="Medical alert confirmation is disabled")

    enabled = await FeatureFlagService.is_feature_enabled(
        db, FEATURE_FLAG_MEDICAL_ALERT_CONFIRM, current_user.tenant_id
    )
    if not enabled:
        raise HTTPException(status_code=404, detail="Medical alert confirmation is disabled")

    await ensure_patient_visible(db, current_user, payload.patient_id)

    record = models.MedicalAlertConfirmation(
        tenant_id=current_user.tenant_id,
        patient_id=payload.patient_id,
        user_id=current_user.id,
        alert_key=payload.alert_key,
        procedure_ref=payload.procedure_ref,
    )
    db.add(record)
    await db.commit()
    await db.refresh(record)

    return success_response(
        {
            "id": record.id,
            "patient_id": record.patient_id,
            "user_id": record.user_id,
            "alert_key": record.alert_key,
            "procedure_ref": record.procedure_ref,
            "confirmed_at": record.confirmed_at.isoformat() if record.confirmed_at else None,
        }
    )


@router.get("/patients/{patient_id}/confirmations")
async def list_patient_medical_alert_confirmations(
    patient_id: int,
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.CLINICAL_READ)),
):
    if current_user.tenant_id is None:
        return success_response([])
    await ensure_patient_visible(db, current_user, patient_id)
    rows = (
        await db.execute(
            select(models.MedicalAlertConfirmation)
            .where(
                models.MedicalAlertConfirmation.tenant_id == current_user.tenant_id,
                models.MedicalAlertConfirmation.patient_id == patient_id,
            )
            .order_by(models.MedicalAlertConfirmation.confirmed_at.desc(), models.MedicalAlertConfirmation.id.desc())
        )
    ).scalars().all()
    return success_response(
        [
            {
                "id": row.id,
                "patient_id": row.patient_id,
                "user_id": row.user_id,
                "alert_key": row.alert_key,
                "procedure_ref": row.procedure_ref,
                "confirmed_at": row.confirmed_at.isoformat() if row.confirmed_at else None,
            }
            for row in rows
        ]
    )
