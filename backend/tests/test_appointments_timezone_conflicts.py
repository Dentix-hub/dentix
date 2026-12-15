"""PR-2A: clinic timezone normalization, overlap guards and UTC serialization."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException

from backend import models, schemas, crud
from backend.crud.appointment import AppointmentConflictError, PastAppointmentError
from backend.routers import appointments as appointments_router
from backend.routers import users as users_router
from backend.schemas.inventory import MaterialSessionRead
from backend.utils.tenant_time import to_clinic_local_naive

CAIRO = ZoneInfo("Africa/Cairo")


def _future_clinic_local(days: int = 2, hour: int = 10) -> datetime:
    """A naive clinic-local slot far enough in the future to pass guards."""
    aware = (datetime.now(timezone.utc) + timedelta(days=days)).astimezone(CAIRO)
    return aware.replace(hour=hour, minute=0, second=0, microsecond=0, tzinfo=None)


def _past_clinic_local() -> datetime:
    return (datetime.now(timezone.utc) - timedelta(hours=2)).astimezone(CAIRO).replace(tzinfo=None)


async def _seed_tenant_and_patients(session, domain: str, count: int = 1):
    tenant = models.Tenant(name=f"Clinic {domain}", domain=domain)
    session.add(tenant)
    await session.flush()
    patients = [
        models.Patient(
            tenant_id=tenant.id,
            name=f"Patient {i}",
            age=30,
            phone=f"+96650000{ i:04d}",
            medical_history="None",
            notes="None",
            is_deleted=False,
        )
        for i in range(count)
    ]
    session.add_all(patients)
    await session.flush()
    return tenant, patients


async def _seed_doctor(session, tenant_id: int, username: str):
    doctor = models.User(
        username=username,
        email=f"{username}@clinic.test",
        hashed_password="fake",
        role="doctor",
        tenant_id=tenant_id,
        is_active=True,
    )
    session.add(doctor)
    await session.flush()
    return doctor


# ---------------------------------------------------------------------------
# Timezone normalization
# ---------------------------------------------------------------------------

def test_aware_utc_converts_to_cairo_wall_clock():
    aware_utc = datetime(2026, 12, 20, 15, 0, tzinfo=timezone.utc)
    # Cairo is UTC+2 in December: 15:00Z is 17:00 local, never 15:00.
    assert to_clinic_local_naive(aware_utc, "Africa/Cairo") == datetime(2026, 12, 20, 17, 0)


def test_naive_datetime_is_preserved_as_clinic_wall_clock():
    naive = datetime(2026, 12, 20, 17, 0)
    assert to_clinic_local_naive(naive, "Africa/Cairo") == naive


@pytest.mark.asyncio
async def test_create_normalizes_aware_utc_to_clinic_local(async_db_session):
    tenant, (patient,) = await _seed_tenant_and_patients(async_db_session, "tz-convert.test")
    aware_utc = datetime.now(timezone.utc) + timedelta(days=3)
    expected_local = aware_utc.astimezone(CAIRO).replace(tzinfo=None)

    created = await crud.create_appointment(
        async_db_session,
        schemas.AppointmentCreate(patient_id=patient.id, date_time=aware_utc),
        tenant_id=tenant.id,
    )

    assert created.date_time == expected_local
    assert created.date_time.utcoffset() is None


# ---------------------------------------------------------------------------
# Overlap / conflict detection
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_doctor_conflict_raises_appointment_conflict(async_db_session):
    tenant, (p1, p2) = await _seed_tenant_and_patients(async_db_session, "doc-conflict.test", count=2)
    doctor = await _seed_doctor(async_db_session, tenant.id, "doc_conflict")
    slot = _future_clinic_local()

    await crud.create_appointment(
        async_db_session,
        schemas.AppointmentCreate(patient_id=p1.id, doctor_id=doctor.id, date_time=slot),
        tenant_id=tenant.id,
    )

    with pytest.raises(AppointmentConflictError):
        await crud.create_appointment(
            async_db_session,
            schemas.AppointmentCreate(patient_id=p2.id, doctor_id=doctor.id, date_time=slot + timedelta(minutes=10)),
            tenant_id=tenant.id,
        )


@pytest.mark.asyncio
async def test_unassigned_doctor_conflict_is_checked_by_default(async_db_session):
    tenant, (p1, p2) = await _seed_tenant_and_patients(async_db_session, "unassigned-conflict.test", count=2)
    slot = _future_clinic_local()

    await crud.create_appointment(
        async_db_session,
        schemas.AppointmentCreate(patient_id=p1.id, doctor_id=None, date_time=slot),
        tenant_id=tenant.id,
    )

    with pytest.raises(AppointmentConflictError):
        await crud.create_appointment(
            async_db_session,
            schemas.AppointmentCreate(patient_id=p2.id, doctor_id=None, date_time=slot + timedelta(minutes=5)),
            tenant_id=tenant.id,
        )


@pytest.mark.asyncio
async def test_same_patient_overlap_across_doctors_conflicts(async_db_session):
    tenant, (patient,) = await _seed_tenant_and_patients(async_db_session, "patient-conflict.test")
    doc_a = await _seed_doctor(async_db_session, tenant.id, "doc_a")
    doc_b = await _seed_doctor(async_db_session, tenant.id, "doc_b")
    slot = _future_clinic_local()

    await crud.create_appointment(
        async_db_session,
        schemas.AppointmentCreate(patient_id=patient.id, doctor_id=doc_a.id, date_time=slot),
        tenant_id=tenant.id,
    )

    with pytest.raises(AppointmentConflictError):
        await crud.create_appointment(
            async_db_session,
            schemas.AppointmentCreate(patient_id=patient.id, doctor_id=doc_b.id, date_time=slot + timedelta(minutes=15)),
            tenant_id=tenant.id,
        )


# ---------------------------------------------------------------------------
# Past-booking guard
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_past_booking_rejected_unless_allow_past(async_db_session):
    tenant, (patient,) = await _seed_tenant_and_patients(async_db_session, "past-create.test")
    past = _past_clinic_local()

    with pytest.raises(PastAppointmentError):
        await crud.create_appointment(
            async_db_session,
            schemas.AppointmentCreate(patient_id=patient.id, date_time=past),
            tenant_id=tenant.id,
        )

    created = await crud.create_appointment(
        async_db_session,
        schemas.AppointmentCreate(patient_id=patient.id, date_time=past, allow_past=True),
        tenant_id=tenant.id,
    )
    assert created.id is not None


@pytest.mark.asyncio
async def test_moving_future_appointment_into_past_rejected_unless_allow_past(async_db_session):
    tenant, (patient,) = await _seed_tenant_and_patients(async_db_session, "past-update.test")
    appointment = await crud.create_appointment(
        async_db_session,
        schemas.AppointmentCreate(patient_id=patient.id, date_time=_future_clinic_local()),
        tenant_id=tenant.id,
    )
    past = _past_clinic_local()

    with pytest.raises(PastAppointmentError):
        await crud.update_appointment(
            async_db_session,
            appointment.id,
            schemas.AppointmentUpdate(date_time=past),
            tenant.id,
        )

    updated = await crud.update_appointment(
        async_db_session,
        appointment.id,
        schemas.AppointmentUpdate(date_time=past, allow_past=True),
        tenant.id,
    )
    assert updated.date_time == past


# ---------------------------------------------------------------------------
# HTTP mapping: 409 for conflicts, 400 for past bookings
# ---------------------------------------------------------------------------

def _router_db() -> MagicMock:
    db = MagicMock()
    db.rollback = AsyncMock()
    db.commit = AsyncMock()
    db.add = MagicMock()
    return db


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "expected_status"),
    [
        (AppointmentConflictError("Doctor is already booked at this time."), 409),
        (PastAppointmentError("Cannot schedule an appointment in the past."), 400),
    ],
)
async def test_create_router_maps_domain_errors(monkeypatch, error, expected_status):
    db = _router_db()
    monkeypatch.setattr(appointments_router.crud, "get_patient", AsyncMock(return_value=object()))
    monkeypatch.setattr(
        appointments_router.crud, "create_appointment", AsyncMock(side_effect=error)
    )
    request = SimpleNamespace(url=SimpleNamespace(path="/appointments"))
    current_user = SimpleNamespace(id=1, tenant_id=1, role="admin")

    with pytest.raises(HTTPException) as exc_info:
        await appointments_router.create_appointment(
            request=request,
            appointment=schemas.AppointmentCreate(patient_id=1, date_time=_future_clinic_local()),
            db=db,
            current_user=current_user,
        )

    assert exc_info.value.status_code == expected_status


# ---------------------------------------------------------------------------
# Doctor dropdown / doctor_name
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_doctors_endpoint_includes_admins(async_db_session):
    tenant, _ = await _seed_tenant_and_patients(async_db_session, "doctors-dropdown.test")
    doctor = await _seed_doctor(async_db_session, tenant.id, "dropdown_doc")
    admin = models.User(
        username="solo_owner",
        email="owner@clinic.test",
        hashed_password="fake",
        role="admin",
        tenant_id=tenant.id,
        is_active=True,
    )
    async_db_session.add(admin)
    await async_db_session.commit()

    current_user = SimpleNamespace(id=admin.id, tenant_id=tenant.id, role="admin")
    response = await users_router.list_doctors(db=async_db_session, current_user=current_user)

    ids = {row["id"] for row in response["data"]}
    assert doctor.id in ids
    assert admin.id in ids


@pytest.mark.asyncio
async def test_appointment_response_includes_doctor_name(async_db_session):
    tenant, (patient,) = await _seed_tenant_and_patients(async_db_session, "doctor-name.test")
    doctor = await _seed_doctor(async_db_session, tenant.id, "dr_named")
    doctor.full_name = "Dr. Named"
    await async_db_session.commit()

    await crud.create_appointment(
        async_db_session,
        schemas.AppointmentCreate(patient_id=patient.id, doctor_id=doctor.id, date_time=_future_clinic_local()),
        tenant_id=tenant.id,
    )

    appointments = await crud.get_appointments(async_db_session, tenant.id)
    payload = schemas.Appointment.model_validate(appointments[0])
    assert payload.doctor_name == "Dr. Named"


# ---------------------------------------------------------------------------
# Inventory material session UTC serializer
# ---------------------------------------------------------------------------

def test_material_session_serializes_timestamps_with_z():
    session = MaterialSessionRead(
        id=1,
        stock_item_id=2,
        opened_at=datetime(2026, 1, 1, 12, 0),
        closed_at=datetime(2026, 1, 1, 13, 30),
    )
    dumped = session.model_dump(mode="json")
    assert dumped["opened_at"] == "2026-01-01T12:00:00Z"
    assert dumped["closed_at"] == "2026-01-01T13:30:00Z"
