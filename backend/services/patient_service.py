from datetime import date, datetime, timezone
from decimal import Decimal
import hashlib
from typing import List, Optional

from fastapi import HTTPException
from sqlalchemy import desc, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from backend import models, schemas
from backend.ai.clinical_note_semantics import (
    ProtectedNoteMergeConflictError,
    merge_protected_note_entries,
)
from backend.ai.policy.execution_policy import policy_engine
from backend.core.money import as_decimal
from backend.utils.audit_logger import log_admin_action
from backend.utils.patient_search_normalization import (
    escaped_like_pattern,
    normalize_patient_name_for_search,
    patient_phone_search_hash,
)

DOCTOR_ELIGIBLE_ROLES = {"doctor", "admin", "super_admin"}
CLINICAL_PATIENT_FIELDS = frozenset({"medical_history", "notes"})
CLINICAL_PATIENT_EDITOR_ROLES = frozenset({"doctor", "admin", "super_admin"})


class PatientVersionRequiredError(Exception):
    """Raised when a protected patient update omits version or sends null."""

    code = "patient_version_required"


class PatientVersionInvalidError(Exception):
    """Raised when a protected patient update supplies an invalid version."""

    code = "patient_version_invalid"


class PatientVersionConflictError(Exception):
    """Raised when an update supplies a stale patient version."""

    code = "patient_version_conflict"

    def __init__(self, message: str, *, current_version: int) -> None:
        self.current_version = current_version
        super().__init__(message)


def _calculate_age(date_of_birth: date) -> int:
    today = date.today()
    return today.year - date_of_birth.year - (
        (today.month, today.day) < (date_of_birth.month, date_of_birth.day)
    )


def _patient_identity_advisory_keys(
    tenant_id: int, normalized_name: str, phone_hash: str
) -> tuple[int, int]:
    digest = hashlib.sha256(
        f"patient_dup:{int(tenant_id)}:{normalized_name}:{phone_hash}".encode("utf-8")
    ).digest()
    k1 = int.from_bytes(digest[:4], "big", signed=True)
    k2 = int.from_bytes(digest[4:8], "big", signed=True)
    return k1, k2


def _is_real_async_session(db: object) -> bool:
    return type(db) is AsyncSession or (
        isinstance(db, AsyncSession) and "mock" not in type(db).__module__.lower()
    )


def _is_postgresql_session(db: object) -> bool:
    if not _is_real_async_session(db):
        return False
    bind = getattr(db, "bind", None)
    if bind is None:
        sync_sess = getattr(db, "sync_session", None)
        bind = getattr(sync_sess, "bind", None) if sync_sess is not None else None
    dialect = getattr(bind, "dialect", None) if bind is not None else None
    return getattr(dialect, "name", None) == "postgresql"


async def _next_clinic_file_number(db: AsyncSession, tenant_id: int) -> int:
    """Allocate the next per-tenant clinic file number via TenantNumberCounter (PR-05)."""
    from backend.services.number_counter_service import KIND_PATIENT_FILE, reserve_next_number

    return await reserve_next_number(db, tenant_id, KIND_PATIENT_FILE)


class PatientService:
    def __init__(self, db: AsyncSession = None, tenant_id: int = None):
        self.db = db
        self.tenant_id = tenant_id

    async def get_patient(self, db: AsyncSession = None, patient_id: int = None) -> Optional[models.Patient]:
        _db = db or self.db
        if not _db:
            raise ValueError("DB Session required")
        stmt = select(models.Patient).where(models.Patient.id == patient_id)
        result = await _db.execute(stmt)
        return result.scalars().first()

    async def get_patient_by_name(self, db: AsyncSession = None, tenant_id: int = None, name: str = None) -> Optional[models.Patient]:
        _db = db or self.db
        _tid = tenant_id or self.tenant_id
        if not _db:
            raise ValueError("DB Session required")
        normalized_name = normalize_patient_name_for_search(name)
        stmt = select(models.Patient).where(
            models.Patient.tenant_id == _tid,
            models.Patient.is_deleted == False,  # noqa: E712
            or_(
                models.Patient.name_search_normalized == normalized_name,
                (models.Patient.name_search_normalized.is_(None) & (models.Patient.name == name)),
            ),
        )
        result = await _db.execute(stmt)
        return result.scalars().first()

    async def get_patient_file_details(self, name: str, db: AsyncSession = None, tenant_id: int = None) -> dict:
        _db = db or self.db
        _tid = tenant_id or self.tenant_id
        if not _db:
            raise ValueError("DB Session required")
        normalized_name = normalize_patient_name_for_search(name.strip())
        pattern = escaped_like_pattern(normalized_name)
        stmt = select(models.Patient).where(
            models.Patient.tenant_id == _tid,
            models.Patient.is_deleted == False,  # noqa: E712
            or_(
                models.Patient.name_search_normalized.ilike(pattern, escape="\\"),
                (models.Patient.name_search_normalized.is_(None) & models.Patient.name.ilike(f"%{name.strip()}%")),
            ),
        )
        result = await _db.execute(stmt)
        patients = result.scalars().all()
        if not patients:
            return {"found": False, "message": f"لم يتم العثور على مريض باسم '{name}'"}
        if len(patients) > 1:
            return {
                "found": True, "multiple": True, "count": len(patients),
                "patients": [{"id": p.id, "name": p.name} for p in patients],
            }
        patient = patients[0]
        stmt_t = (
            select(models.Treatment)
            .where(models.Treatment.patient_id == patient.id)
            .order_by(desc(models.Treatment.date))
            .limit(5)
        )
        result_t = await _db.execute(stmt_t)
        return {
            "found": True, "multiple": False, "patient": patient,
            "treatments": result_t.scalars().all(),
        }

    async def search_patients_by_name(self, query: str, db: AsyncSession = None, tenant_id: int = None) -> List[models.Patient]:
        _db = db or self.db
        _tid = tenant_id or self.tenant_id
        if not _db:
            raise ValueError("DB Session required")
        normalized_query = normalize_patient_name_for_search(query)
        pattern = escaped_like_pattern(normalized_query)
        stmt = (
            select(models.Patient)
            .where(
                models.Patient.tenant_id == _tid,
                models.Patient.is_deleted == False,  # noqa: E712
                or_(
                    models.Patient.name_search_normalized.ilike(pattern, escape="\\"),
                    (models.Patient.name_search_normalized.is_(None) & models.Patient.name.ilike(f"%{query}%")),
                ),
            )
            .limit(20)
        )
        result = await _db.execute(stmt)
        return result.scalars().all()

    async def get_patients_with_balance(self, db: AsyncSession = None, tenant_id: int = None) -> List[dict]:
        _db = db or self.db
        _tid = tenant_id or self.tenant_id
        if not _db:
            raise ValueError("DB Session required")
        stmt = (
            select(models.Patient)
            .where(models.Patient.tenant_id == _tid, models.Patient.is_deleted == False)  # noqa: E712
            .options(joinedload(models.Patient.treatments), joinedload(models.Patient.payments))
        )
        result = await _db.execute(stmt)
        patients = result.scalars().unique().all()
        debtors = []
        for p in patients:
            total_cost = sum(
                (as_decimal(t.cost) - as_decimal(t.discount) for t in p.treatments),
                Decimal("0"),
            )
            total_paid = sum(
                (as_decimal(pm.amount) for pm in p.payments if not getattr(pm, "is_voided", False)),
                Decimal("0"),
            )
            balance = total_cost - total_paid
            if balance > 0:
                debtors.append({"id": p.id, "name": p.name, "phone": p.phone or "", "balance": balance})
        debtors.sort(key=lambda x: x["balance"], reverse=True)
        return debtors[:50]

    async def get_patient_summary_data(
        self,
        name: str,
        db: AsyncSession = None,
        tenant_id: int = None,
        include_financials: bool = True,
    ) -> dict:
        _db = db or self.db
        details = await self.get_patient_file_details(name, db, tenant_id)
        if not details["found"] or details.get("multiple"):
            return details
        patient = details["patient"]
        treatments = details["treatments"]
        summary_data = {
            "age": patient.age,
            "history": patient.medical_history or "",
            "recent_procedures": [t.procedure for t in treatments],
        }
        def _normalize_date(val):
            if isinstance(val, datetime):
                return val.date()
            return val

        last_visit = _normalize_date(patient.created_at)
        if include_financials:
            result_p = await _db.execute(
                select(models.Payment).where(
                    models.Payment.patient_id == patient.id,
                    models.Payment.is_voided.is_(False),
                )
            )
            payments = result_p.scalars().all()
            result_t = await _db.execute(select(models.Treatment).where(models.Treatment.patient_id == patient.id))
            all_treatments = result_t.scalars().all()
            true_total_cost = sum(
                (as_decimal(t.cost) - as_decimal(t.discount) for t in all_treatments),
                Decimal("0"),
            )
            total_paid = sum((as_decimal(p.amount) for p in payments), Decimal("0"))
            balance = true_total_cost - total_paid
            if all_treatments:
                dates = [_normalize_date(t.date) for t in all_treatments if t.date]
                if dates:
                    last_visit = max(dates)
            summary_data["total_due"] = balance
        else:
            if treatments:
                dates = [_normalize_date(t.date) for t in treatments if t.date]
                if dates:
                    last_visit = max(dates)
        summary_data["last_visit"] = str(last_visit)
        return {"found": True, "patient": patient, "summary_data": summary_data}

    async def create_patient(
        self,
        patient_data: schemas.PatientCreate,
        db: AsyncSession = None,
        tenant_id: int = None,
        creator_role: str = "doctor",
        *,
        commit: bool = True,
    ) -> models.Patient:
        _db = db or self.db
        _tid = tenant_id or self.tenant_id
        if not _db or not _tid:
            raise ValueError("DB and Tenant ID required")
        if not policy_engine.check_permission("patient_registration", creator_role):
            raise PermissionError(f"Role '{creator_role}' is not allowed to register patients.")

        clean_name = (patient_data.name or "").strip()
        if not clean_name:
            raise ValueError("Patient name is required.")

        if _is_real_async_session(_db):
            if patient_data.assigned_doctor_id is not None:
                doc_res = await _db.execute(
                    select(models.User).where(
                        models.User.id == int(patient_data.assigned_doctor_id),
                        models.User.tenant_id == int(_tid),
                        models.User.is_active == True,  # noqa: E712
                        models.User.is_deleted == False,  # noqa: E712
                    )
                )
                doc_row = doc_res.scalars().first()
                if doc_row is None or str(doc_row.role or "").strip().lower() not in DOCTOR_ELIGIBLE_ROLES:
                    raise ValueError("Invalid or unauthorized assigned_doctor_id for tenant.")

            if patient_data.default_price_list_id is not None:
                pl_res = await _db.execute(
                    select(models.PriceList).where(
                        models.PriceList.id == int(patient_data.default_price_list_id),
                        models.PriceList.tenant_id == int(_tid),
                        models.PriceList.is_active == True,  # noqa: E712
                    )
                )
                if pl_res.scalars().first() is None:
                    raise ValueError("Invalid or inactive default_price_list_id for tenant.")

        normalized_name = normalize_patient_name_for_search(clean_name)
        phone_hash = patient_phone_search_hash(patient_data.phone)
        if phone_hash:
            if _is_postgresql_session(_db):
                k1, k2 = _patient_identity_advisory_keys(int(_tid), normalized_name, phone_hash)
                await _db.execute(
                    text("SELECT pg_advisory_xact_lock(:k1, :k2)"),
                    {"k1": k1, "k2": k2},
                )
            stmt = select(models.Patient).where(
                models.Patient.tenant_id == _tid,
                models.Patient.is_deleted == False,  # noqa: E712
                models.Patient.name_search_normalized == normalized_name,
                models.Patient.phone_search_hash == phone_hash,
            )
            result = await _db.execute(stmt)
            if result.scalars().first():
                raise ValueError("A patient with the same name and phone already exists.")

            if _is_real_async_session(_db):
                legacy_stmt = select(models.Patient).where(
                    models.Patient.tenant_id == _tid,
                    models.Patient.is_deleted == False,  # noqa: E712
                    or_(
                        models.Patient.name_search_normalized.is_(None),
                        models.Patient.phone_search_hash.is_(None),
                    ),
                )
                legacy_res = await _db.execute(legacy_stmt)
                for row in legacy_res.scalars().all():
                    row_norm = row.name_search_normalized or normalize_patient_name_for_search(row.name or "")
                    row_ph = row.phone_search_hash or patient_phone_search_hash(row.phone or "")
                    if row_norm == normalized_name and row_ph == phone_hash:
                        raise ValueError("A patient with the same name and phone already exists.")

        now = datetime.now(timezone.utc).replace(tzinfo=None)
        exact_dob = patient_data.date_of_birth
        age = patient_data.age if patient_data.age is not None else 0
        dob_precision = None
        if exact_dob:
            age = _calculate_age(exact_dob)
            dob_precision = "exact"

        new_patient = models.Patient(
            tenant_id=_tid,
            clinic_file_number=(
                await _next_clinic_file_number(_db, int(_tid))
                if _is_real_async_session(_db)
                else None
            ),
            name=clean_name,
            name_search_normalized=normalized_name,
            phone=patient_data.phone or "",
            phone_search_hash=phone_hash,
            email=patient_data.email,
            age=age,
            age_recorded_at=now if age > 0 else None,
            date_of_birth=exact_dob,
            date_of_birth_precision=dob_precision,
            address=patient_data.address,
            medical_history=patient_data.medical_history or "",
            assigned_doctor_id=patient_data.assigned_doctor_id,
            default_price_list_id=patient_data.default_price_list_id,
            notes=(
                f"{patient_data.notes or ''} [Gender: {patient_data.gender}]"
                if patient_data.gender else (patient_data.notes or "")
            ),
        )
        _db.add(new_patient)
        if commit:
            await _db.commit()
            if _is_postgresql_session(_db):
                await _db.execute(
                    text("SELECT set_config('rls.tenant_id', :tid, true)"),
                    {"tid": str(int(_tid))},
                )
            await _db.refresh(new_patient)
        else:
            await _db.flush()
        return new_patient

    async def update_patient(
        self,
        patient_id: int,
        updates: schemas.PatientUpdate,
        db: AsyncSession = None,
        tenant_id: int = None,
        updater_role: str = "doctor",
        *,
        actor_user: Optional[models.User] = None,
    ) -> models.Patient:
        _db = db or self.db
        _tid = tenant_id if tenant_id is not None else self.tenant_id
        if not _db:
            raise ValueError("DB Session required")
        if _tid is None:
            raise ValueError("Tenant ID required")

        policy = policy_engine.get_policy("update_patient")
        if not policy_engine.check_permission("update_patient", updater_role):
            raise PermissionError(f"Role '{updater_role}' cannot update patients.")

        allowed_fields = policy.allowed_fields if policy and policy.allowed_fields else []
        update_data = updates.model_dump(exclude_unset=True)
        expected_version = update_data.pop("version", None)
        normalized_role = str(updater_role or "").strip().lower()
        if normalized_role not in CLINICAL_PATIENT_EDITOR_ROLES:
            restricted = sorted(CLINICAL_PATIENT_FIELDS.intersection(update_data))
            if restricted:
                raise PermissionError(
                    f"Clinical patient field(s) {restricted} can only be edited by clinical staff."
                )
        for field in update_data:
            if allowed_fields and field not in allowed_fields:
                raise PermissionError(f"Field '{field}' is protected/read-only for this action.")

        if expected_version is None:
            raise PatientVersionRequiredError(
                "Patient version is required to update this record. Reload and review before saving."
            )
        if isinstance(expected_version, bool) or not isinstance(expected_version, int) or expected_version < 1:
            raise PatientVersionInvalidError("Patient version must be a positive integer.")

        bind = getattr(_db, "bind", None)
        if bind is None and hasattr(_db, "get_bind"):
            try:
                bind = _db.get_bind()
            except Exception:
                bind = None
        is_pg = (
            isinstance(_db, AsyncSession)
            and getattr(getattr(bind, "dialect", None), "name", None) == "postgresql"
        )
        if is_pg and "notes" in update_data and _tid is not None:
            lock_key = f"{int(_tid)}:patient_notes:{int(patient_id)}"
            await _db.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"),
                {"lock_key": lock_key},
            )
        query = select(models.Patient).where(
            models.Patient.id == patient_id,
            models.Patient.tenant_id == _tid,
            models.Patient.is_deleted == False,  # noqa: E712
        )
        if isinstance(_db, AsyncSession):
            query = query.with_for_update().execution_options(populate_existing=True)
        result = await _db.execute(query)
        patient = result.scalars().first()
        if not patient:
            raise ValueError("Patient not found.")

        current_ver = patient.version if isinstance(getattr(patient, "version", None), int) else 1
        if int(expected_version) != current_ver:
            raise PatientVersionConflictError(
                "Patient record was modified by another user. Reload and review before saving.",
                current_version=current_ver,
            )

        derived_fields: dict = {}
        if "name" in update_data:
            derived_fields["name_search_normalized"] = normalize_patient_name_for_search(update_data["name"])
        if "phone" in update_data:
            derived_fields["phone_search_hash"] = patient_phone_search_hash(update_data["phone"])

        now = datetime.now(timezone.utc).replace(tzinfo=None)
        if "date_of_birth" in update_data:
            exact_dob = update_data["date_of_birth"]
            if exact_dob:
                update_data["age"] = _calculate_age(exact_dob)
                derived_fields["date_of_birth_precision"] = "exact"
                derived_fields["age_recorded_at"] = now
            else:
                derived_fields["date_of_birth_precision"] = None
                if "age" in update_data and update_data["age"] is not None:
                    derived_fields["age_recorded_at"] = now
        elif "age" in update_data and update_data["age"] is not None:
            if patient.date_of_birth and patient.date_of_birth_precision == "exact":
                update_data["age"] = _calculate_age(patient.date_of_birth)
            else:
                derived_fields["age_recorded_at"] = now

        if (
            "notes" in update_data
            and _is_real_async_session(_db)
            and _tid is not None
            and patient.notes
        ):
            recorded_notes = (
                await _db.execute(
                    select(models.ClinicalEvent.notes)
                    .where(
                        models.ClinicalEvent.tenant_id == int(_tid),
                        models.ClinicalEvent.patient_id == int(patient_id),
                        models.ClinicalEvent.event_type == "patient_file_note_recorded",
                        models.ClinicalEvent.notes.is_not(None),
                    )
                    .order_by(
                        models.ClinicalEvent.occurred_at.asc(),
                        models.ClinicalEvent.id.asc(),
                    )
                )
            ).scalars().all()
            try:
                changed, merged_notes = merge_protected_note_entries(
                    patient.notes,
                    update_data["notes"],
                    recorded_notes,
                )
            except ProtectedNoteMergeConflictError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            if changed:
                update_data["notes"] = merged_notes

        for field, value in derived_fields.items():
            setattr(patient, field, value)
        for field, value in update_data.items():
            setattr(patient, field, value)
        if update_data:
            patient.version = current_ver + 1
            if actor_user is not None and _is_real_async_session(_db):
                changed_field_names = ", ".join(sorted(update_data.keys()))
                log_admin_action(
                    db=_db,
                    admin_user=actor_user,
                    action="update",
                    entity_type="patient",
                    entity_id=patient_id,
                    tenant_id=_tid,
                    details=f"Updated patient fields: {changed_field_names} (v{current_ver}->{current_ver + 1})",
                )
        await _db.commit()
        if is_pg and _tid is not None:
            await _db.execute(
                text("SELECT set_config('rls.tenant_id', :tid, true)"),
                {"tid": str(int(_tid))},
            )
        await _db.refresh(patient)
        return patient


patient_service = PatientService()
