"""Canonical patient identity resolution and verification service (PR-06 / T-017..T-019)."""

from __future__ import annotations

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend import models
from backend.utils.patient_search_normalization import (
    classify_patient_search_query,
    escaped_like_pattern,
    extract_file_number,
    normalize_digits,
    normalize_patient_name_for_search,
    patient_phone_search_hash,
)

UNASSIGNED_FILE_NUMBER = "unassigned"
PG_INT32_MAX = 2_147_483_647


def parse_clinic_file_number_filter(raw: int | str | None) -> int | None:
    """Validate and normalize an explicit clinic_file_number query filter.

    Accepts positive int (<= PG_INT32_MAX) or ASCII/Arabic/Persian digits
    (with optional single leading '#'). Raises ValueError for invalid explicit
    values so callers never silently broaden a filtered query.
    """
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise ValueError("Invalid clinic file number.")
    if isinstance(raw, int):
        if raw <= 0 or raw > PG_INT32_MAX:
            raise ValueError("Invalid clinic file number.")
        return raw
    text = normalize_digits(str(raw)).strip()
    if text.startswith("#"):
        text = text[1:].strip()
    if not text or not text.isascii() or not text.isdigit():
        raise ValueError(f"Invalid clinic file number: {raw!r}")
    parsed = int(text)
    if parsed <= 0 or parsed > PG_INT32_MAX:
        raise ValueError(f"Invalid clinic file number: {raw!r}")
    return parsed


def build_patient_account_filter_clauses(
    *,
    patient_id: int | None = None,
    file_number: int | str | None = None,
    search: str | None = None,
) -> list:
    """Shared WHERE clauses for patient receivables reporting, summary, and CSV export.

    Strictly matches ``clinic_file_number`` for file-number filters (never PK
    fallback), preserves legitimate ``patient_id`` filters, normalizes phone
    and name search without excluding ``clinic_file_number IS NULL`` rows, and
    raises ``ValueError`` on invalid explicit ``file_number`` filters.
    """
    clauses: list = []
    if patient_id is not None:
        clauses.append(models.Patient.id == int(patient_id))
    if file_number is not None:
        parsed_file = parse_clinic_file_number_filter(file_number)
        clauses.append(models.Patient.clinic_file_number == parsed_file)
    if search is not None and str(search).strip():
        raw_search = str(search).strip()
        q_type = classify_patient_search_query(raw_search)
        if q_type == "file_number":
            file_num = extract_file_number(raw_search)
            if file_num is not None:
                clauses.append(models.Patient.clinic_file_number == file_num)
            else:
                clauses.append(models.Patient.id == -1)
        elif q_type == "phone":
            phone_clauses = []
            phone_hash = patient_phone_search_hash(raw_search)
            if phone_hash:
                phone_clauses.append(models.Patient.phone_search_hash == phone_hash)
            phone_clauses.append(
                models.Patient.phone.ilike(escaped_like_pattern(raw_search), escape="\\")
            )
            normalized_digits_search = normalize_digits(raw_search)
            if normalized_digits_search != raw_search:
                phone_clauses.append(
                    models.Patient.phone.ilike(
                        escaped_like_pattern(normalized_digits_search), escape="\\"
                    )
                )
            clauses.append(or_(*phone_clauses))
        else:
            norm_name = normalize_patient_name_for_search(raw_search)
            norm_pat = escaped_like_pattern(norm_name)
            raw_pat = escaped_like_pattern(raw_search)
            clauses.append(
                or_(
                    models.Patient.name_search_normalized.ilike(norm_pat, escape="\\"),
                    (
                        models.Patient.name_search_normalized.is_(None)
                        & models.Patient.name.ilike(raw_pat, escape="\\")
                    ),
                )
            )
    return clauses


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
    if not text.isascii() or not text.isdigit() or int(text) <= 0:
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
    stmt = (
        select(models.Patient)
        .where(
            models.Patient.id == int(patient_id),
            models.Patient.tenant_id == int(tenant_id),
        )
        .execution_options(populate_existing=True)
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
