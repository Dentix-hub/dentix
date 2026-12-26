"""Canonical patient identity resolution and verification service (PR-06 / T-017..T-019)."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend import models
from backend.utils.patient_search_normalization import normalize_digits

UNASSIGNED_FILE_NUMBER = "unassigned"


class PatientIdentityMismatchError(ValueError):
    """Raised when an internal patient ID does not match the caller's expected file number."""

    code = "patient_identity_mismatch"

    def __init__(
        self,
        message: str = "Patient identity mismatch between patient_id and expected_clinic_file_number.",
    ) -> None:
        super().__init__(message)
        self.message = message


def mask_phone_minimum(phone: str | None) -> str | None:
    """Return masked minimal phone contact detail (last 4 digits only)."""
    if phone is None:
        return None
    raw = str(phone).strip()
    if not raw:
        return None
    digits = "".join(ch for ch in normalize_digits(raw) if ch.isdigit())
    if len(digits) <= 4:
        return "••••"
    return f"••••{digits[-4:]}"


def parse_expected_file_number(raw: int | str | None) -> int | str | None:
    """Normalize an expected clinic file value (int, Arabic/Persian digits, or 'unassigned')."""
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise PatientIdentityMismatchError("Boolean is not a valid clinic file number.")
    if isinstance(raw, int):
        if raw <= 0:
            raise PatientIdentityMismatchError("Clinic file number must be positive.")
        return raw
    text = normalize_digits(str(raw)).strip()
    if not text:
        raise PatientIdentityMismatchError("Empty expected_clinic_file_number is invalid.")
    if text.lower() == UNASSIGNED_FILE_NUMBER:
        return UNASSIGNED_FILE_NUMBER
    if text.startswith("#"):
        text = text[1:].strip()
    if not text.isdigit() or int(text) <= 0:
        raise PatientIdentityMismatchError(
            f"Invalid expected_clinic_file_number value: {raw!r}"
        )
    return int(text)


async def resolve_patient_by_file_number(
    db: AsyncSession,
    tenant_id: int,
    raw_file_number: int | str,
) -> models.Patient | None:
    """Resolve strictly by ``(tenant_id, clinic_file_number)`` with zero PK fallback."""
    parsed = parse_expected_file_number(raw_file_number)
    if not isinstance(parsed, int):
        return None
    stmt = select(models.Patient).where(
        models.Patient.tenant_id == int(tenant_id),
        models.Patient.clinic_file_number == parsed,
        models.Patient.is_deleted.is_(False),
    )
    return (await db.execute(stmt)).scalars().first()


async def verify_patient_identity(
    db: AsyncSession,
    tenant_id: int,
    patient_id: int,
    *,
    expected_clinic_file_number: int | str | None,
    require_explicit: bool = False,
) -> models.Patient:
    """Verify internal ``patient_id`` matches ``expected_clinic_file_number`` within ``tenant_id``.

    Never falls back to ``Patient.id``. Passing ``'unassigned'`` succeeds only
    when ``patient.clinic_file_number IS NULL``.
    """
    stmt = select(models.Patient).where(
        models.Patient.id == int(patient_id),
        models.Patient.tenant_id == int(tenant_id),
    )
    patient = (await db.execute(stmt)).scalars().first()
    if patient is None:
        raise ValueError("Patient not found")

    if expected_clinic_file_number is None:
        if require_explicit:
            raise PatientIdentityMismatchError(
                "Explicit expected_clinic_file_number (or 'unassigned') is required."
            )
        return patient

    expected = parse_expected_file_number(expected_clinic_file_number)
    if expected == UNASSIGNED_FILE_NUMBER:
        if patient.clinic_file_number is not None:
            raise PatientIdentityMismatchError(
                "Expected unassigned patient, but patient has an assigned clinic_file_number."
            )
        return patient

    if patient.clinic_file_number != expected:
        raise PatientIdentityMismatchError(
            "Patient clinic_file_number does not match expected_clinic_file_number."
        )
    return patient
