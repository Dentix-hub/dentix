import logging
from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import load_only, joinedload
from sqlalchemy.ext.asyncio import AsyncSession
from backend import models, schemas
from backend.core.tenancy import get_current_tenant_id

logger = logging.getLogger(__name__)


# Patient-owned Clinical VNext rows whose patient foreign keys intentionally
# remain restrictive. Delete dependent aggregates in leaf-to-root order before
# removing the patient; every statement is tenant scoped as a second guard.
PATIENT_CLINICAL_DELETE_ORDER = (
    models.CareSessionDraft,
    models.ClinicalCharge,
    models.ClinicalAttachmentLink,
    models.NextVisitRequest,
    models.CareObservation,
    models.ClinicalEvent,
    models.ClinicalTreatmentPlan,
    models.CareSession,
    models.ClinicalWorkItem,
    models.ClinicalProjectionCoverage,
)

TENANT_CLINICAL_DELETE_ORDER = (
    models.CareSessionDraft,
    models.CareSessionProcedure,
    models.ClinicalCharge,
    models.ClinicalAttachmentLink,
    models.NextVisitRequest,
    models.CareObservation,
    models.ClinicalEventTarget,
    models.ClinicalEvent,
    models.CareSessionStep,
    models.CareSession,
    models.ClinicalTreatmentPlanItem,
    models.ClinicalTreatmentPlanPhase,
    models.ClinicalTreatmentPlan,
    models.ClinicalWorkItemTarget,
    models.ClinicalWorkItem,
    models.ClinicalProjectionCoverage,
)


async def delete_tenant_clinical_rows(db: AsyncSession, tenant_id: int) -> dict[str, int]:
    """Delete every Clinical VNext aggregate for one tenant in leaf-to-root order."""
    _validate_tenant(tenant_id)
    deleted_counts: dict[str, int] = {}
    usage_res = await db.execute(
        delete(models.TreatmentMaterialUsage).where(
            models.TreatmentMaterialUsage.tenant_id == tenant_id,
            models.TreatmentMaterialUsage.treatment_id.is_(None),
            (
                models.TreatmentMaterialUsage.care_session_id.is_not(None)
                | models.TreatmentMaterialUsage.work_item_id.is_not(None)
            ),
        )
    )
    deleted_counts[models.TreatmentMaterialUsage.__tablename__] = usage_res.rowcount
    for clinical_model in TENANT_CLINICAL_DELETE_ORDER:
        result = await db.execute(
            delete(clinical_model).where(clinical_model.tenant_id == tenant_id)
        )
        deleted_counts[clinical_model.__tablename__] = result.rowcount
    return deleted_counts


def _validate_tenant(tenant_id: int):
    ctx_id = get_current_tenant_id()
    if ctx_id is not None and ctx_id != tenant_id:
        logger.critical(
            "SECURITY ALERT: Tenant Isolation Violation! Context: %s, Requested: %s",
            ctx_id, tenant_id,
        )
        raise ValueError("Access Denied: Tenant Isolation Violation")


async def get_patient(db: AsyncSession, patient_id: int, tenant_id: int):
    _validate_tenant(tenant_id)
    result = await db.execute(
        select(models.Patient).where(
            models.Patient.id == patient_id,
            models.Patient.tenant_id == tenant_id,
            models.Patient.is_deleted == False,
        )
    )
    return result.scalars().first()


async def get_patients(db: AsyncSession, tenant_id: int, skip: int = 0, limit: int = 100):
    _validate_tenant(tenant_id)
    stmt = (
        select(models.Patient)
        .where(models.Patient.tenant_id == tenant_id, models.Patient.is_deleted == False)
        .options(load_only(
            models.Patient.id, models.Patient.name, models.Patient.phone, models.Patient.email,
            models.Patient.age, models.Patient.created_at, models.Patient.assigned_doctor_id,
        ))
        .options(joinedload(models.Patient.assigned_doctor))
        .order_by(models.Patient.created_at.desc())
        .offset(skip).limit(limit)
    )
    result = await db.execute(stmt)
    return result.scalars().all()


async def search_patients(db: AsyncSession, query: str, tenant_id: int):
    _validate_tenant(tenant_id)
    result = await db.execute(
        select(models.Patient).where(
            models.Patient.tenant_id == tenant_id,
            models.Patient.is_deleted == False,
            models.Patient.name.ilike(f"%{query}%"),
        ).limit(5)
    )
    return result.scalars().all()


async def create_patient(db: AsyncSession, patient: schemas.PatientCreate, tenant_id: int):
    _validate_tenant(tenant_id)
    patient_data = patient.dict()
    patient_data.pop("gender", None)
    from backend.services.number_counter_service import KIND_PATIENT_FILE, reserve_next_number

    next_file_number = await reserve_next_number(db, tenant_id, KIND_PATIENT_FILE)
    db_patient = models.Patient(
        **patient_data,
        tenant_id=tenant_id,
        clinic_file_number=next_file_number,
    )
    db.add(db_patient)
    await db.commit()
    await db.refresh(db_patient)
    return db_patient


async def update_patient(
    db: AsyncSession,
    patient_id: int,
    patient: schemas.PatientUpdate | schemas.PatientCreate,
    tenant_id: int,
    *,
    expected_version: int | None = None,
    updater_role: str = "doctor",
):
    """Legacy CRUD wrapper delegating to PatientService.update_patient with mandatory version checks."""
    _validate_tenant(tenant_id)
    from backend.services.patient_service import patient_service

    raw_data = patient.model_dump(exclude_unset=True)
    raw_data.pop("gender", None)
    resolved_version = expected_version if expected_version is not None else raw_data.pop("version", None)
    if resolved_version is not None:
        raw_data["version"] = resolved_version
    update_payload = schemas.PatientUpdate.model_validate(raw_data)
    return await patient_service.update_patient(
        patient_id=patient_id,
        updates=update_payload,
        db=db,
        tenant_id=tenant_id,
        updater_role=updater_role,
    )


async def delete_patient(db: AsyncSession, patient_id: int, tenant_id: int):
    from datetime import datetime, timezone
    db_patient = await get_patient(db, patient_id, tenant_id)
    if db_patient:
        db_patient.is_deleted = True
        db_patient.deleted_at = datetime.now(timezone.utc)
        await db.commit()
        await db.refresh(db_patient)
    return db_patient


async def delete_patient_permanently(db: AsyncSession, patient_id: int, tenant_id: int):
    _validate_tenant(tenant_id)
    db_patient = await get_patient(db, patient_id, tenant_id)
    if not db_patient:
        result = await db.execute(
            select(models.Patient).where(
                models.Patient.id == patient_id, models.Patient.tenant_id == tenant_id,
            )
        )
        db_patient = result.scalars().first()
    if db_patient:
        from backend.core.financial_containment import (
            LinkedPatientDeletionBlockedError,
            patient_has_financial_history,
        )

        if await patient_has_financial_history(db, patient_id, tenant_id):
            raise LinkedPatientDeletionBlockedError(
                "Patient has linked financial history and cannot be permanently deleted."
            )
        patient_session_ids = (
            select(models.CareSession.id).where(
                models.CareSession.patient_id == patient_id,
                models.CareSession.tenant_id == tenant_id,
            )
        )
        patient_work_item_ids = (
            select(models.ClinicalWorkItem.id).where(
                models.ClinicalWorkItem.patient_id == patient_id,
                models.ClinicalWorkItem.tenant_id == tenant_id,
            )
        )
        await db.execute(
            delete(models.TreatmentMaterialUsage).where(
                models.TreatmentMaterialUsage.tenant_id == tenant_id,
                models.TreatmentMaterialUsage.treatment_id.is_(None),
                (
                    models.TreatmentMaterialUsage.care_session_id.in_(patient_session_ids)
                    | models.TreatmentMaterialUsage.work_item_id.in_(patient_work_item_ids)
                ),
            )
        )
        for clinical_model in PATIENT_CLINICAL_DELETE_ORDER:
            await db.execute(
                delete(clinical_model).where(
                    clinical_model.patient_id == patient_id,
                    clinical_model.tenant_id == tenant_id,
                )
            )
        await db.delete(db_patient)
        await db.commit()
    return db_patient


async def get_tooth_status(db: AsyncSession, patient_id: int, tenant_id: int):
    _validate_tenant(tenant_id)
    result = await db.execute(
        select(models.ToothStatus).join(models.Patient).where(
            models.ToothStatus.patient_id == patient_id,
            models.ToothStatus.tenant_id == tenant_id,
            models.Patient.tenant_id == tenant_id,
        )
    )
    return result.scalars().all()


async def update_tooth_status(
    db: AsyncSession,
    status: schemas.ToothStatusCreate,
    tenant_id: int,
    *,
    commit: bool = True,
):
    _validate_tenant(tenant_id)
    if isinstance(db, AsyncSession):
        bind = getattr(db, "bind", None)
        if bind is None and hasattr(db, "get_bind"):
            try:
                bind = db.get_bind()
            except Exception:
                bind = None
        if getattr(getattr(bind, "dialect", None), "name", None) == "postgresql":
            lock_key = f"{int(tenant_id)}:tooth_status:{int(status.patient_id)}:{int(status.tooth_number)}"
            await db.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"),
                {"lock_key": lock_key},
            )
    stmt = (
        select(models.ToothStatus)
        .join(models.Patient)
        .where(
            models.ToothStatus.patient_id == status.patient_id,
            models.ToothStatus.tooth_number == status.tooth_number,
            models.ToothStatus.tenant_id == tenant_id,
            models.Patient.tenant_id == tenant_id,
        )
    )
    if isinstance(db, AsyncSession):
        stmt = stmt.with_for_update(of=models.ToothStatus).execution_options(
            populate_existing=True
        )
    result = await db.execute(stmt)
    db_status = result.scalars().first()
    if db_status:
        db_status.condition = status.condition
        db_status.notes = status.notes
    else:
        db_status = models.ToothStatus(**status.dict(), tenant_id=tenant_id)
        db.add(db_status)
    if commit:
        await db.commit()
        await db.refresh(db_status)
    else:
        await db.flush()
        await db.refresh(db_status)
    return db_status


async def create_attachment(
    db: AsyncSession, attachment: schemas.AttachmentCreate, tenant_id: int
):
    _validate_tenant(tenant_id)
    db_attachment = models.Attachment(**attachment.dict(), tenant_id=tenant_id)
    db.add(db_attachment)
    await db.commit()
    await db.refresh(db_attachment)
    return db_attachment


async def get_attachment(db: AsyncSession, attachment_id: int, tenant_id: int):
    _validate_tenant(tenant_id)
    result = await db.execute(
        select(models.Attachment).join(models.Patient).where(
            models.Attachment.id == attachment_id,
            models.Attachment.tenant_id == tenant_id,
            models.Patient.tenant_id == tenant_id,
            models.Patient.is_deleted == False,
        )
    )
    return result.scalars().first()


async def get_patient_attachments(db: AsyncSession, patient_id: int, tenant_id: int):
    _validate_tenant(tenant_id)
    result = await db.execute(
        select(models.Attachment).join(models.Patient).where(
            models.Attachment.patient_id == patient_id,
            models.Attachment.tenant_id == tenant_id,
            models.Patient.tenant_id == tenant_id,
        )
    )
    return result.scalars().all()


async def delete_attachment(db: AsyncSession, attachment_id: int, tenant_id: int):
    attachment = await get_attachment(db, attachment_id, tenant_id)
    if attachment:
        await db.delete(attachment)
        await db.commit()
    return attachment


async def create_prescription(
    db: AsyncSession, prescription: schemas.PrescriptionCreate, tenant_id: int
):
    _validate_tenant(tenant_id)
    db_prescription = models.Prescription(**prescription.dict(), tenant_id=tenant_id)
    db.add(db_prescription)
    await db.commit()
    await db.refresh(db_prescription)
    return db_prescription


async def get_prescriptions(db: AsyncSession, patient_id: int, tenant_id: int):
    _validate_tenant(tenant_id)
    result = await db.execute(
        select(models.Prescription).join(models.Patient).where(
            models.Prescription.patient_id == patient_id,
            models.Prescription.tenant_id == tenant_id,
            models.Patient.tenant_id == tenant_id,
        ).order_by(models.Prescription.date.desc())
    )
    return result.scalars().all()


async def delete_prescription(db: AsyncSession, prescription_id: int, tenant_id: int):
    _validate_tenant(tenant_id)
    result = await db.execute(
        select(models.Prescription).join(models.Patient).where(
            models.Prescription.id == prescription_id,
            models.Prescription.tenant_id == tenant_id,
            models.Patient.tenant_id == tenant_id,
        )
    )
    db_prescription = result.scalars().first()
    if db_prescription:
        await db.delete(db_prescription)
        await db.commit()
    return db_prescription
