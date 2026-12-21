"""Phase 1A PR-D tests: 24-hour per-patient late lab-work alerts and route order."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import uuid
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from backend import models
from backend.clinical.lab_alerts import (
    get_upcoming_late_lab_alerts,
    upcoming_window_local_naive,
)
from backend.services.lab_fsm_flags import FEATURE_FLAG_LAB_LATE_BADGE
from backend.utils.patient_search_normalization import (
    normalize_patient_name_for_search,
    patient_phone_search_hash,
)


def _make_patient(
    *,
    tenant_id: int,
    name: str,
    phone: str,
    assigned_doctor_id: int | None = None,
    is_deleted: bool = False,
) -> models.Patient:
    return models.Patient(
        tenant_id=tenant_id,
        name=name,
        name_search_normalized=normalize_patient_name_for_search(name),
        phone=phone,
        phone_search_hash=patient_phone_search_hash(phone),
        age=30,
        medical_history="",
        notes="",
        assigned_doctor_id=assigned_doctor_id,
        is_deleted=is_deleted,
    )


def _enable_badge_flag(db_session, tenant_id: int, enabled: bool = True) -> None:
    flag = db_session.execute(
        select(models.FeatureFlag).where(models.FeatureFlag.key == FEATURE_FLAG_LAB_LATE_BADGE)
    ).scalar_one_or_none()
    if not flag:
        flag = models.FeatureFlag(
            key=FEATURE_FLAG_LAB_LATE_BADGE,
            description="Late lab badge test flag",
            is_global_enabled=False,
            rollout_percentage=0,
        )
        db_session.add(flag)
        db_session.flush()
    override = db_session.execute(
        select(models.TenantFeature).where(
            models.TenantFeature.tenant_id == tenant_id,
            models.TenantFeature.feature_key == FEATURE_FLAG_LAB_LATE_BADGE,
        )
    ).scalar_one_or_none()
    if not override:
        db_session.add(
            models.TenantFeature(
                tenant_id=tenant_id,
                feature_key=FEATURE_FLAG_LAB_LATE_BADGE,
                is_enabled=enabled,
            )
        )
    else:
        override.is_enabled = enabled
    db_session.commit()


def _set_tenant_timezone(db_session, tenant_id: int, tz_name: str) -> None:
    tenant = db_session.execute(
        select(models.Tenant).where(models.Tenant.id == tenant_id)
    ).scalar_one()
    tenant.timezone = tz_name
    db_session.commit()


def _create_lab(db_session, tenant_id: int, name: str = "Smile Lab", phone: str = "01012345678"):
    lab = models.Laboratory(
        tenant_id=tenant_id,
        name=name,
        phone=phone,
        is_active=True,
    )
    db_session.add(lab)
    db_session.flush()
    return lab


def test_upcoming_alerts_route_resolves_above_order_id(client, admin_headers):
    """Amendment A3: /lab-orders/alerts/upcoming must return 200, never 422."""
    response = client.get("/api/v1/lab-orders/alerts/upcoming", headers=admin_headers)
    assert response.status_code == 200
    assert response.json()["data"] == []


def test_upcoming_alerts_flag_off_returns_empty(
    client, db_session, test_tenant, admin_user, admin_headers
):
    now_local = datetime.now(ZoneInfo("Africa/Cairo")).replace(tzinfo=None)
    soon = now_local.replace(second=0, microsecond=0)
    patient = _make_patient(
        tenant_id=test_tenant.id,
        name="Flag Off Patient",
        phone="01011112222",
        assigned_doctor_id=admin_user.id,
    )
    lab = _create_lab(db_session, test_tenant.id)
    db_session.add(patient)
    db_session.flush()
    db_session.add(
        models.Appointment(
            tenant_id=test_tenant.id,
            patient_id=patient.id,
            doctor_id=admin_user.id,
            date_time=soon,
            status="Scheduled",
        )
    )
    db_session.add(
        models.LabOrder(
            tenant_id=test_tenant.id,
            patient_id=patient.id,
            laboratory_id=lab.id,
            doctor_id=admin_user.id,
            work_type="Crown",
            status="in_progress",
        )
    )
    db_session.commit()

    response = client.get("/api/v1/lab-orders/alerts/upcoming", headers=admin_headers)
    assert response.status_code == 200
    assert response.json()["data"] == []


@pytest.mark.parametrize(
    ("raw_status", "expected_included", "expected_normalized"),
    [
        ("pending", True, "pending"),
        ("in_progress", True, "in_progress"),
        ("sent", True, "in_progress"),
        ("sent_to_lab", True, "in_progress"),
        (None, True, "pending"),
        ("try_in", False, None),
        ("completed", False, None),
        ("ready", False, None),
        ("received", False, None),
        ("delivered", False, None),
        ("cancelled", False, None),
    ],
)
def test_upcoming_alerts_status_matrix_and_payload(
    client,
    db_session,
    test_tenant,
    admin_user,
    admin_headers,
    monkeypatch,
    raw_status,
    expected_included,
    expected_normalized,
):
    from backend.clinical import lab_alerts

    _enable_badge_flag(db_session, test_tenant.id, True)
    _set_tenant_timezone(db_session, test_tenant.id, "Africa/Cairo")
    fixed_now_utc = datetime(2026, 1, 15, 10, 0, tzinfo=timezone.utc)
    # Cairo in January is UTC+2 => 12:00 local; appointment at 15:00 local (+3h).
    appt_local = datetime(2026, 1, 15, 15, 0)
    expected_delivery = datetime(2026, 1, 14, 0, 0)

    patient = _make_patient(
        tenant_id=test_tenant.id,
        name="Matrix Patient",
        phone="01022223333",
        assigned_doctor_id=admin_user.id,
    )
    lab = _create_lab(db_session, test_tenant.id, name="Elite Lab", phone="01099887766")
    db_session.add(patient)
    db_session.flush()
    appt = models.Appointment(
        tenant_id=test_tenant.id,
        patient_id=patient.id,
        doctor_id=admin_user.id,
        date_time=appt_local,
        status="Scheduled",
    )
    order = models.LabOrder(
        tenant_id=test_tenant.id,
        patient_id=patient.id,
        laboratory_id=lab.id,
        doctor_id=admin_user.id,
        work_type="Zirconia Crown",
        status=raw_status,
        delivery_date=expected_delivery,
    )
    db_session.add_all([appt, order])
    db_session.commit()

    orig_fn = lab_alerts.upcoming_window_local_naive
    monkeypatch.setattr(
        lab_alerts,
        "upcoming_window_local_naive",
        lambda tz, *, now_utc=None, hours=24: orig_fn(
            tz, now_utc=fixed_now_utc, hours=hours
        ),
    )

    response = client.get("/api/v1/lab-orders/alerts/upcoming", headers=admin_headers)
    assert response.status_code == 200
    items = response.json()["data"]
    if not expected_included:
        assert items == []
    else:
        assert len(items) == 1
        item = items[0]
        assert item == {
            "appointment_id": appt.id,
            "appointment_date_time": appt_local.isoformat(),
            "appointment_status": "Scheduled",
            "patient_id": patient.id,
            "patient_name": "Matrix Patient",
            "order_id": order.id,
            "work_type": "Zirconia Crown",
            "status": expected_normalized,
            "delivery_date": expected_delivery.isoformat(),
            "laboratory_id": lab.id,
            "laboratory_name": "Elite Lab",
            "laboratory_phone": "01099887766",
        }


def test_upcoming_alerts_timezone_midnight_and_dst_boundaries(
    client, db_session, test_tenant, admin_user, admin_headers, monkeypatch
):
    from backend.clinical import lab_alerts

    # Verify DST spring-forward math (Cairo 2026: last Friday of April is 2026-04-24,
    # clocks jump from 00:00 -> 01:00). Starting 2026-04-23 21:00 UTC (23:00 local UTC+2),
    # +24 real elapsed hours is 2026-04-24 21:00 UTC == 2026-04-25 00:00 local (UTC+3).
    dst_start, dst_end = upcoming_window_local_naive(
        "Africa/Cairo", now_utc=datetime(2026, 4, 23, 21, 0, tzinfo=timezone.utc)
    )
    assert dst_start == datetime(2026, 4, 23, 23, 0)
    assert dst_end == datetime(2026, 4, 25, 0, 0)

    _enable_badge_flag(db_session, test_tenant.id, True)
    _set_tenant_timezone(db_session, test_tenant.id, "Africa/Cairo")
    # 2026-01-15 21:30 UTC == 2026-01-15 23:30 local (UTC+2).
    fixed_now_utc = datetime(2026, 1, 15, 21, 30, tzinfo=timezone.utc)

    lab = _create_lab(db_session, test_tenant.id)
    patient = _make_patient(
        tenant_id=test_tenant.id,
        name="TZ Patient",
        phone="01033334444",
        assigned_doctor_id=admin_user.id,
    )
    db_session.add(patient)
    db_session.flush()
    db_session.add(
        models.LabOrder(
            tenant_id=test_tenant.id,
            patient_id=patient.id,
            laboratory_id=lab.id,
            doctor_id=admin_user.id,
            work_type="Bridge",
            status="pending",
        )
    )

    appt_past_local = models.Appointment(
        tenant_id=test_tenant.id,
        patient_id=patient.id,
        doctor_id=admin_user.id,
        date_time=datetime(2026, 1, 15, 22, 30),  # -1h local (excluded)
        status="Scheduled",
    )
    appt_midnight_next = models.Appointment(
        tenant_id=test_tenant.id,
        patient_id=patient.id,
        doctor_id=admin_user.id,
        date_time=datetime(2026, 1, 16, 0, 30),  # +1h local (included)
        status="Scheduled",
    )
    appt_late_next = models.Appointment(
        tenant_id=test_tenant.id,
        patient_id=patient.id,
        doctor_id=admin_user.id,
        date_time=datetime(2026, 1, 16, 22, 30),  # +23h local (included)
        status="Scheduled",
    )
    appt_too_far = models.Appointment(
        tenant_id=test_tenant.id,
        patient_id=patient.id,
        doctor_id=admin_user.id,
        date_time=datetime(2026, 1, 17, 0, 30),  # +25h local (excluded)
        status="Scheduled",
    )
    db_session.add_all([appt_past_local, appt_midnight_next, appt_late_next, appt_too_far])
    db_session.commit()

    orig_fn = lab_alerts.upcoming_window_local_naive
    monkeypatch.setattr(
        lab_alerts,
        "upcoming_window_local_naive",
        lambda tz, *, now_utc=None, hours=24: orig_fn(
            tz, now_utc=fixed_now_utc, hours=hours
        ),
    )

    response = client.get("/api/v1/lab-orders/alerts/upcoming", headers=admin_headers)
    assert response.status_code == 200
    appt_ids = [item["appointment_id"] for item in response.json()["data"]]
    assert appt_ids == [appt_midnight_next.id, appt_late_next.id]


def test_upcoming_alerts_ignores_non_conflicting_and_deleted(
    client, db_session, test_tenant, admin_user, admin_headers, monkeypatch
):
    from backend.clinical import lab_alerts

    _enable_badge_flag(db_session, test_tenant.id, True)
    _set_tenant_timezone(db_session, test_tenant.id, "Africa/Cairo")
    fixed_now_utc = datetime(2026, 1, 15, 10, 0, tzinfo=timezone.utc)
    appt_local = datetime(2026, 1, 15, 14, 0)

    lab = _create_lab(db_session, test_tenant.id)
    active_patient = _make_patient(
        tenant_id=test_tenant.id,
        name="Active Patient",
        phone="01044445555",
        assigned_doctor_id=admin_user.id,
    )
    deleted_patient = _make_patient(
        tenant_id=test_tenant.id,
        name="Deleted Patient",
        phone="01044445556",
        assigned_doctor_id=admin_user.id,
        is_deleted=True,
    )
    db_session.add_all([active_patient, deleted_patient])
    db_session.flush()
    db_session.add_all(
        [
            models.LabOrder(
                tenant_id=test_tenant.id,
                patient_id=active_patient.id,
                laboratory_id=lab.id,
                doctor_id=admin_user.id,
                work_type="Crown",
                status="in_progress",
            ),
            models.LabOrder(
                tenant_id=test_tenant.id,
                patient_id=deleted_patient.id,
                laboratory_id=lab.id,
                doctor_id=admin_user.id,
                work_type="Crown",
                status="in_progress",
            ),
            models.Appointment(
                tenant_id=test_tenant.id,
                patient_id=active_patient.id,
                doctor_id=admin_user.id,
                date_time=appt_local,
                status="Cancelled",
            ),
            models.Appointment(
                tenant_id=test_tenant.id,
                patient_id=active_patient.id,
                doctor_id=admin_user.id,
                date_time=appt_local,
                status="canceled",
            ),
            models.Appointment(
                tenant_id=test_tenant.id,
                patient_id=active_patient.id,
                doctor_id=admin_user.id,
                date_time=appt_local,
                status="No Show",
            ),
            models.Appointment(
                tenant_id=test_tenant.id,
                patient_id=active_patient.id,
                doctor_id=admin_user.id,
                date_time=appt_local,
                status="no_show",
            ),
            models.Appointment(
                tenant_id=test_tenant.id,
                patient_id=active_patient.id,
                doctor_id=admin_user.id,
                date_time=appt_local,
                status="Scheduled",
                is_deleted=True,
            ),
            models.Appointment(
                tenant_id=test_tenant.id,
                patient_id=deleted_patient.id,
                doctor_id=admin_user.id,
                date_time=appt_local,
                status="Scheduled",
            ),
        ]
    )
    db_session.commit()

    orig_fn = lab_alerts.upcoming_window_local_naive
    monkeypatch.setattr(
        lab_alerts,
        "upcoming_window_local_naive",
        lambda tz, *, now_utc=None, hours=24: orig_fn(
            tz, now_utc=fixed_now_utc, hours=hours
        ),
    )

    response = client.get("/api/v1/lab-orders/alerts/upcoming", headers=admin_headers)
    assert response.status_code == 200
    assert response.json()["data"] == []


def test_upcoming_alerts_respects_tenant_isolation_and_doctor_visibility(
    client, db_session, test_tenant, test_user, admin_user, auth_headers, admin_headers, monkeypatch
):
    from backend.clinical import lab_alerts

    other_tenant = models.Tenant(
        name="Other Clinic",
        subscription_status="active",
        plan="professional",
    )
    db_session.add(other_tenant)
    db_session.flush()

    _enable_badge_flag(db_session, test_tenant.id, True)
    _enable_badge_flag(db_session, other_tenant.id, True)
    _set_tenant_timezone(db_session, test_tenant.id, "Africa/Cairo")
    _set_tenant_timezone(db_session, other_tenant.id, "Africa/Cairo")

    fixed_now_utc = datetime(2026, 1, 15, 10, 0, tzinfo=timezone.utc)
    appt_local = datetime(2026, 1, 15, 16, 0)

    test_user.patient_visibility_mode = "all_assigned"
    visible_patient = _make_patient(
        tenant_id=test_tenant.id,
        name="Visible Patient",
        phone="01055551111",
        assigned_doctor_id=test_user.id,
    )
    hidden_patient = _make_patient(
        tenant_id=test_tenant.id,
        name="Hidden Patient",
        phone="01055552222",
        assigned_doctor_id=admin_user.id,
    )
    other_patient = _make_patient(
        tenant_id=other_tenant.id,
        name="Other Tenant Patient",
        phone="01055553333",
    )
    lab_a = _create_lab(db_session, test_tenant.id, name="Lab A")
    lab_b = _create_lab(db_session, other_tenant.id, name="Lab B")
    db_session.add_all([visible_patient, hidden_patient, other_patient])
    db_session.flush()

    db_session.add_all(
        [
            models.Appointment(
                tenant_id=test_tenant.id,
                patient_id=visible_patient.id,
                doctor_id=test_user.id,
                date_time=appt_local,
                status="Scheduled",
            ),
            models.Appointment(
                tenant_id=test_tenant.id,
                patient_id=hidden_patient.id,
                doctor_id=admin_user.id,
                date_time=appt_local,
                status="Scheduled",
            ),
            models.Appointment(
                tenant_id=other_tenant.id,
                patient_id=other_patient.id,
                date_time=appt_local,
                status="Scheduled",
            ),
            models.LabOrder(
                tenant_id=test_tenant.id,
                patient_id=visible_patient.id,
                laboratory_id=lab_a.id,
                doctor_id=test_user.id,
                work_type="Crown Visible",
                status="pending",
            ),
            models.LabOrder(
                tenant_id=test_tenant.id,
                patient_id=hidden_patient.id,
                laboratory_id=lab_a.id,
                doctor_id=admin_user.id,
                work_type="Crown Hidden",
                status="pending",
            ),
            models.LabOrder(
                tenant_id=other_tenant.id,
                patient_id=other_patient.id,
                laboratory_id=lab_b.id,
                work_type="Crown Tenant B",
                status="pending",
            ),
        ]
    )
    db_session.commit()

    orig_fn = lab_alerts.upcoming_window_local_naive
    monkeypatch.setattr(
        lab_alerts,
        "upcoming_window_local_naive",
        lambda tz, *, now_utc=None, hours=24: orig_fn(
            tz, now_utc=fixed_now_utc, hours=hours
        ),
    )

    doc_resp = client.get("/api/v1/lab-orders/alerts/upcoming", headers=auth_headers)
    assert doc_resp.status_code == 200
    doc_names = [item["patient_name"] for item in doc_resp.json()["data"]]
    assert doc_names == ["Visible Patient"]

    admin_resp = client.get("/api/v1/lab-orders/alerts/upcoming", headers=admin_headers)
    assert admin_resp.status_code == 200
    admin_names = {item["patient_name"] for item in admin_resp.json()["data"]}
    assert admin_names == {"Visible Patient", "Hidden Patient"}
    assert "Other Tenant Patient" not in admin_names


def test_upcoming_alerts_direct_async_helper_no_tenant_returns_empty():
    class _FakeUser:
        tenant_id = None

    assert asyncio.run(get_upcoming_late_lab_alerts(None, _FakeUser())) == []


def test_upcoming_alerts_skips_unknown_legacy_status_without_500(
    client, db_session, test_tenant, admin_user, admin_headers, monkeypatch
):
    from backend.clinical import lab_alerts

    _enable_badge_flag(db_session, test_tenant.id, True)
    _set_tenant_timezone(db_session, test_tenant.id, "Africa/Cairo")
    fixed_now_utc = datetime(2026, 1, 15, 10, 0, tzinfo=timezone.utc)
    appt_local = datetime(2026, 1, 15, 15, 0)

    lab = _create_lab(db_session, test_tenant.id, name="Legacy Safe Lab")
    patient = _make_patient(
        tenant_id=test_tenant.id,
        name="Mixed Status Patient",
        phone="01055556666",
        assigned_doctor_id=admin_user.id,
    )
    db_session.add(patient)
    db_session.flush()
    db_session.add_all(
        [
            models.Appointment(
                tenant_id=test_tenant.id,
                patient_id=patient.id,
                doctor_id=admin_user.id,
                date_time=appt_local,
                status="Scheduled",
            ),
            models.LabOrder(
                tenant_id=test_tenant.id,
                patient_id=patient.id,
                laboratory_id=lab.id,
                doctor_id=admin_user.id,
                work_type="Legacy Done Crown",
                status="Done",
            ),
            models.LabOrder(
                tenant_id=test_tenant.id,
                patient_id=patient.id,
                laboratory_id=lab.id,
                doctor_id=admin_user.id,
                work_type="Pending Valid Bridge",
                status="pending",
            ),
        ]
    )
    db_session.commit()

    orig_fn = lab_alerts.upcoming_window_local_naive
    monkeypatch.setattr(
        lab_alerts,
        "upcoming_window_local_naive",
        lambda tz, *, now_utc=None, hours=24: orig_fn(
            tz, now_utc=fixed_now_utc, hours=hours
        ),
    )

    resp = client.get("/api/v1/lab-orders/alerts/upcoming", headers=admin_headers)
    assert resp.status_code == 200
    items = resp.json()["data"]
    assert len(items) == 1
    assert items[0]["work_type"] == "Pending Valid Bridge"
    assert items[0]["status"] == "pending"


@pytest.mark.asyncio
async def test_lab_late_push_skips_unknown_legacy_status(
    async_db_session,
):
    from backend.services.lab_late_push_service import schedule_due_lab_late_pushes

    tenant = models.Tenant(
        name="Legacy Push Clinic",
        subscription_status="active",
        plan="professional",
        timezone="Africa/Cairo",
        is_active=True,
    )
    async_db_session.add(tenant)
    await async_db_session.flush()
    doctor = models.User(
        username=f"leg_doc_{uuid.uuid4().hex[:6]}",
        hashed_password="x",
        role="doctor",
        tenant_id=tenant.id,
        is_active=True,
    )
    patient = models.Patient(
        tenant_id=tenant.id,
        name="Legacy Push Patient",
        phone="01077778888",
    )
    lab = models.Laboratory(tenant_id=tenant.id, name="Legacy Push Lab")
    async_db_session.add_all([doctor, patient, lab])
    await async_db_session.flush()
    async_db_session.add_all(
        [
            models.Appointment(
                tenant_id=tenant.id,
                patient_id=patient.id,
                doctor_id=doctor.id,
                date_time=datetime(2026, 12, 20, 18, 0),
                status="Scheduled",
            ),
            models.LabOrder(
                tenant_id=tenant.id,
                patient_id=patient.id,
                laboratory_id=lab.id,
                work_type="Legacy Done",
                status="Done",
            ),
            models.LabOrder(
                tenant_id=tenant.id,
                patient_id=patient.id,
                laboratory_id=lab.id,
                work_type="Valid Late",
                status="pending",
            ),
            models.FeatureFlag(
                key="lab_late_badge",
                description="lab late badge",
                is_global_enabled=False,
                rollout_percentage=0,
            ),
        ]
    )
    await async_db_session.flush()
    async_db_session.add(
        models.TenantFeature(
            tenant_id=tenant.id,
            feature_key="lab_late_badge",
            is_enabled=True,
        )
    )
    await async_db_session.commit()

    emitted = await schedule_due_lab_late_pushes(
        async_db_session,
        now_utc=datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc),
    )
    assert emitted == 1
