"""Phase 2 tests: Treatment Mining V1 rules, attribution (E1=30d), API, and PG RLS."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import os
from pathlib import Path
import uuid

from alembic import command
from alembic.config import Config
import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url

from backend import models
from backend.services.clinical_workspace_service import FEATURE_FLAG_CLINICAL_NATIVE_WRITES
from backend.services.treatment_mining_flags import FEATURE_FLAG_TREATMENT_MINING
from backend.utils.patient_search_normalization import (
    normalize_patient_name_for_search,
    patient_phone_search_hash,
)


def _set_flag(db_session, tenant_id: int, key: str, enabled: bool) -> None:
    flag = db_session.execute(
        select(models.FeatureFlag).where(models.FeatureFlag.key == key)
    ).scalar_one_or_none()
    if not flag:
        flag = models.FeatureFlag(
            key=key,
            description=f"Test flag {key}",
            is_global_enabled=False,
            rollout_percentage=0,
        )
        db_session.add(flag)
        db_session.flush()
    override = db_session.execute(
        select(models.TenantFeature).where(
            models.TenantFeature.tenant_id == tenant_id,
            models.TenantFeature.feature_key == key,
        )
    ).scalar_one_or_none()
    if not override:
        db_session.add(
            models.TenantFeature(
                tenant_id=tenant_id,
                feature_key=key,
                is_enabled=enabled,
            )
        )
    else:
        override.is_enabled = enabled
    db_session.commit()


def _make_patient(
    db_session,
    *,
    tenant_id: int,
    name: str,
    phone: str = "01012345678",
    assigned_doctor_id: int | None = None,
) -> models.Patient:
    patient = models.Patient(
        tenant_id=tenant_id,
        name=name,
        name_search_normalized=normalize_patient_name_for_search(name),
        phone=phone,
        phone_search_hash=patient_phone_search_hash(phone),
        age=32,
        medical_history="",
        notes="",
        assigned_doctor_id=assigned_doctor_id,
    )
    db_session.add(patient)
    db_session.flush()
    return patient


def _make_procedure(db_session, *, tenant_id: int, code: str, name: str, price: Decimal) -> None:
    db_session.add(
        models.Procedure(
            tenant_id=tenant_id,
            code=code,
            name=name,
            price=price,
        )
    )
    db_session.flush()


def _make_work_item(
    db_session,
    *,
    tenant_id: int,
    patient_id: int,
    code: str,
    status: str,
    tooth_key: str | None = None,
    updated_at: datetime,
) -> models.ClinicalWorkItem:
    wi = models.ClinicalWorkItem(
        tenant_id=tenant_id,
        patient_id=patient_id,
        kind="procedure",
        code=code,
        status=status,
        created_at=updated_at,
        updated_at=updated_at,
    )
    db_session.add(wi)
    db_session.flush()
    if tooth_key:
        db_session.add(
            models.ClinicalWorkItemTarget(
                tenant_id=tenant_id,
                work_item_id=wi.id,
                target_kind="tooth",
                tooth_key=tooth_key,
            )
        )
        db_session.flush()
    # Explicitly persist historical updated_at (bypass onupdate hook).
    db_session.execute(
        text(
            "UPDATE clinical_work_items SET updated_at = :ts, created_at = :ts WHERE id = :id"
        ),
        {"ts": updated_at, "id": wi.id},
    )
    db_session.flush()
    return wi


def test_mining_flag_off_returns_disabled_and_blocks_outreach(
    client, db_session, test_tenant, admin_headers
):
    _set_flag(db_session, test_tenant.id, FEATURE_FLAG_TREATMENT_MINING, False)

    summary_resp = client.get("/api/v1/treatment-mining/summary", headers=admin_headers)
    assert summary_resp.status_code == 200
    assert summary_resp.json()["data"]["enabled"] is False
    assert summary_resp.json()["data"]["mode"] == "off"

    cand_resp = client.get("/api/v1/treatment-mining/candidates", headers=admin_headers)
    assert cand_resp.status_code == 200
    assert cand_resp.json()["data"]["candidates"] == []

    post_resp = client.post(
        "/api/v1/treatment-mining/outreach",
        json={
            "patient_id": 1,
            "rule_key": "stale_plan_item",
            "target_key": "wi:1",
            "estimated_value": "500.00",
        },
        headers=admin_headers,
    )
    assert post_resp.status_code == 404


def test_vnext_three_rules_and_exclusions(
    client, db_session, test_tenant, admin_user, admin_headers
):
    _set_flag(db_session, test_tenant.id, FEATURE_FLAG_TREATMENT_MINING, True)
    _set_flag(db_session, test_tenant.id, FEATURE_FLAG_CLINICAL_NATIVE_WRITES, True)

    _make_procedure(
        db_session, tenant_id=test_tenant.id, code="PROS_CROWN", name="Crown", price=Decimal("3000.00")
    )
    _make_procedure(
        db_session, tenant_id=test_tenant.id, code="REST_COMPOSITE", name="Composite", price=Decimal("800.00")
    )
    _make_procedure(
        db_session, tenant_id=test_tenant.id, code="ENDO_RCT", name="RCT", price=Decimal("1500.00")
    )

    now = datetime.now(timezone.utc)
    old_ts = now - timedelta(days=20)
    fresh_ts = now - timedelta(days=3)

    # Rule 1 eligible: completed RCT tooth 16, no crown, no future appt.
    p_rct = _make_patient(db_session, tenant_id=test_tenant.id, name="RCT Patient", phone="01011110001")
    wi_rct = _make_work_item(
        db_session, tenant_id=test_tenant.id, patient_id=p_rct.id,
        code="ENDO_RCT", status="completed", tooth_key="16", updated_at=old_ts,
    )
    # Rule 1 excluded: completed RCT tooth 26 already has a planned crown on tooth 26.
    p_rct_crowned = _make_patient(db_session, tenant_id=test_tenant.id, name="Crowned Patient", phone="01011110002")
    _make_work_item(
        db_session, tenant_id=test_tenant.id, patient_id=p_rct_crowned.id,
        code="ENDO_RCT", status="completed", tooth_key="26", updated_at=old_ts,
    )
    _make_work_item(
        db_session, tenant_id=test_tenant.id, patient_id=p_rct_crowned.id,
        code="PROS_CROWN", status="planned", tooth_key="26", updated_at=fresh_ts,
    )

    # Rule 2 eligible: stale planned composite (20 days old); excluded: fresh planned (3 days old).
    p_stale = _make_patient(db_session, tenant_id=test_tenant.id, name="Stale Plan Patient", phone="01011110003")
    wi_stale = _make_work_item(
        db_session, tenant_id=test_tenant.id, patient_id=p_stale.id,
        code="REST_COMPOSITE", status="planned", tooth_key="11", updated_at=old_ts,
    )
    _make_work_item(
        db_session, tenant_id=test_tenant.id, patient_id=p_stale.id,
        code="REST_COMPOSITE", status="proposed", tooth_key="12", updated_at=fresh_ts,
    )

    # Rule 3a eligible: active work item with no future appointment.
    p_active = _make_patient(db_session, tenant_id=test_tenant.id, name="Active No Visit", phone="01011110004")
    wi_active = _make_work_item(
        db_session, tenant_id=test_tenant.id, patient_id=p_active.id,
        code="ENDO_RCT", status="active", tooth_key="36", updated_at=old_ts,
    )
    # Rule 3b eligible: open NextVisitRequest with no linked active work item and no future appt.
    p_nvr = _make_patient(db_session, tenant_id=test_tenant.id, name="Open NVR Patient", phone="01011110005")
    nvr = models.NextVisitRequest(
        tenant_id=test_tenant.id,
        patient_id=p_nvr.id,
        requested_by_user_id=admin_user.id,
        reason="Crown impression",
        status="requested",
        created_at=old_ts,
    )
    db_session.add(nvr)
    db_session.flush()
    db_session.execute(
        text("UPDATE next_visit_requests SET created_at = :ts WHERE id = :id"),
        {"ts": old_ts, "id": nvr.id},
    )

    # Rule 3 excluded when patient has a future active appointment.
    p_booked = _make_patient(db_session, tenant_id=test_tenant.id, name="Booked Patient", phone="01011110006")
    _make_work_item(
        db_session, tenant_id=test_tenant.id, patient_id=p_booked.id,
        code="ENDO_RCT", status="active", tooth_key="46", updated_at=old_ts,
    )
    db_session.add(
        models.Appointment(
            tenant_id=test_tenant.id,
            patient_id=p_booked.id,
            doctor_id=admin_user.id,
            date_time=(now + timedelta(days=2)).replace(tzinfo=None),
            status="Scheduled",
        )
    )
    db_session.commit()

    resp = client.get("/api/v1/treatment-mining/candidates?days_threshold=14", headers=admin_headers)
    assert resp.status_code == 200
    payload = resp.json()["data"]
    summary = payload["summary"]
    assert summary["enabled"] is True
    assert summary["mode"] == "vnext"
    assert summary["is_approximate"] is False

    pairs = {(c["rule_key"], c["target_key"]) for c in payload["candidates"]}
    assert ("rct_no_crown", f"wi:{wi_rct.id}:tooth:16") in pairs
    assert ("stale_plan_item", f"wi:{wi_stale.id}") in pairs
    assert ("started_no_next_visit", f"wi:{wi_active.id}") in pairs
    assert ("started_no_next_visit", f"nvr:{nvr.id}") in pairs
    assert len(pairs) == 4
    # 3000 + 800 + 1500 + 0 = 5300.00 across 4 distinct patients.
    assert summary["parked_value_egp"] == "5300.00"
    assert summary["patients_count"] == 4


def test_legacy_fallback_mode_marks_approximate_and_skips_done(
    client, db_session, test_tenant, admin_headers
):
    _set_flag(db_session, test_tenant.id, FEATURE_FLAG_TREATMENT_MINING, True)
    _set_flag(db_session, test_tenant.id, FEATURE_FLAG_CLINICAL_NATIVE_WRITES, False)

    old_naive = (datetime.now(timezone.utc) - timedelta(days=21)).replace(tzinfo=None)
    p = _make_patient(db_session, tenant_id=test_tenant.id, name="Legacy Patient", phone="01022220001")
    db_session.add_all(
        [
            models.Treatment(
                tenant_id=test_tenant.id,
                patient_id=p.id,
                procedure="Crown",
                diagnosis="Fracture",
                cost=Decimal("2500.00"),
                discount=Decimal("500.00"),
                status="Pending",
                date=old_naive,
            ),
            models.Treatment(
                tenant_id=test_tenant.id,
                patient_id=p.id,
                procedure="Cleaning",
                diagnosis="Plaque",
                cost=Decimal("400.00"),
                discount=Decimal("0.00"),
                status="Done",
                date=old_naive,
            ),
        ]
    )
    db_session.commit()

    resp = client.get("/api/v1/treatment-mining/candidates", headers=admin_headers)
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["summary"]["mode"] == "legacy_fallback"
    assert data["summary"]["is_approximate"] is True
    assert data["summary"]["parked_value_egp"] == "2000.00"
    assert len(data["candidates"]) == 1
    assert data["candidates"][0]["rule_key"] == "legacy_pending_treatment"


def test_outreach_lifecycle_attribution_ignores_raw_payment_and_respects_window(
    client, db_session, test_tenant, admin_user, admin_headers
):
    _set_flag(db_session, test_tenant.id, FEATURE_FLAG_TREATMENT_MINING, True)
    _set_flag(db_session, test_tenant.id, FEATURE_FLAG_CLINICAL_NATIVE_WRITES, True)
    _make_procedure(
        db_session, tenant_id=test_tenant.id, code="REST_COMPOSITE", name="Composite", price=Decimal("900.00")
    )

    now = datetime.now(timezone.utc)
    old_ts = now - timedelta(days=25)
    p = _make_patient(db_session, tenant_id=test_tenant.id, name="ROI Patient", phone="01033330001")
    wi_inside = _make_work_item(
        db_session, tenant_id=test_tenant.id, patient_id=p.id,
        code="REST_COMPOSITE", status="planned", tooth_key="14", updated_at=old_ts,
    )
    wi_outside = _make_work_item(
        db_session, tenant_id=test_tenant.id, patient_id=p.id,
        code="REST_COMPOSITE", status="planned", tooth_key="15", updated_at=old_ts,
    )
    # Add an unrelated raw payment — must NOT trigger conversion.
    db_session.add(
        models.Payment(
            tenant_id=test_tenant.id,
            patient_id=p.id,
            amount=Decimal("5000.00"),
            date=now.replace(tzinfo=None),
            notes="Unrelated emergency payment",
        )
    )
    db_session.commit()

    # 1. Record outreach as contacted for both.
    r1 = client.post(
        "/api/v1/treatment-mining/outreach",
        json={
            "patient_id": p.id,
            "rule_key": "stale_plan_item",
            "target_key": f"wi:{wi_inside.id}",
            "work_item_id": wi_inside.id,
            "estimated_value": "900.00",
            "status": "contacted",
        },
        headers=admin_headers,
    )
    assert r1.status_code == 200
    o1_id = r1.json()["data"]["id"]

    r2 = client.post(
        "/api/v1/treatment-mining/outreach",
        json={
            "patient_id": p.id,
            "rule_key": "stale_plan_item",
            "target_key": f"wi:{wi_outside.id}",
            "work_item_id": wi_outside.id,
            "estimated_value": "900.00",
            "status": "contacted",
        },
        headers=admin_headers,
    )
    assert r2.status_code == 200
    o2_id = r2.json()["data"]["id"]

    # Raw payment must NOT convert outreach rows.
    s_raw = client.get("/api/v1/treatment-mining/summary", headers=admin_headers).json()["data"]
    assert s_raw["converted_count"] == 0
    assert s_raw["attributed_revenue_egp"] == "0.00"

    # 2. Future appointment flips contacted -> booked.
    db_session.add(
        models.Appointment(
            tenant_id=test_tenant.id,
            patient_id=p.id,
            doctor_id=admin_user.id,
            date_time=(now + timedelta(days=3)).replace(tzinfo=None),
            status="Scheduled",
        )
    )
    db_session.commit()
    s_booked = client.get("/api/v1/treatment-mining/summary", headers=admin_headers).json()["data"]
    assert s_booked["booked_count"] == 2

    # 3. Complete wi_inside with ClinicalCharge inside 30-day window -> converted!
    #    Backdate o2 contacted_at by 45 days so completing wi_outside is OUTSIDE 30-day window.
    completion_ts = now + timedelta(minutes=5)
    db_session.execute(
        text("UPDATE treatment_recovery_outreach SET contacted_at = :ts WHERE id = :id"),
        {"ts": now - timedelta(days=45), "id": o2_id},
    )
    db_session.execute(
        text("UPDATE clinical_work_items SET status = 'completed', updated_at = :ts WHERE id = :id"),
        {"ts": completion_ts, "id": wi_inside.id},
    )
    db_session.execute(
        text("UPDATE clinical_work_items SET status = 'completed', updated_at = :ts WHERE id = :id"),
        {"ts": completion_ts, "id": wi_outside.id},
    )
    db_session.add(
        models.ClinicalCharge(
            tenant_id=test_tenant.id,
            patient_id=p.id,
            work_item_id=wi_inside.id,
            amount=Decimal("1000.00"),
            discount=Decimal("150.00"),
            status="pending",
            created_at=completion_ts,
        )
    )
    db_session.commit()

    s_final = client.get("/api/v1/treatment-mining/summary?attribution_window_days=30", headers=admin_headers).json()["data"]
    assert s_final["converted_count"] == 1
    assert s_final["attributed_revenue_egp"] == "850.00"
    row1 = db_session.get(models.TreatmentRecoveryOutreach, o1_id)
    row2 = db_session.get(models.TreatmentRecoveryOutreach, o2_id)
    assert row1.status == "converted"
    assert row2.status == "booked"


def test_mining_respects_tenant_isolation_and_doctor_visibility(
    client, db_session, test_tenant, test_user, admin_user, auth_headers, admin_headers
):
    other_tenant = models.Tenant(name="Other Mining Clinic", subscription_status="active", plan="professional")
    db_session.add(other_tenant)
    db_session.flush()
    _set_flag(db_session, test_tenant.id, FEATURE_FLAG_TREATMENT_MINING, True)
    _set_flag(db_session, test_tenant.id, FEATURE_FLAG_CLINICAL_NATIVE_WRITES, True)
    _set_flag(db_session, other_tenant.id, FEATURE_FLAG_TREATMENT_MINING, True)
    _set_flag(db_session, other_tenant.id, FEATURE_FLAG_CLINICAL_NATIVE_WRITES, True)

    old_ts = datetime.now(timezone.utc) - timedelta(days=20)
    test_user.patient_visibility_mode = "all_assigned"
    p_vis = _make_patient(db_session, tenant_id=test_tenant.id, name="Visible Mining", assigned_doctor_id=test_user.id)
    p_hid = _make_patient(db_session, tenant_id=test_tenant.id, name="Hidden Mining", assigned_doctor_id=admin_user.id)
    p_oth = _make_patient(db_session, tenant_id=other_tenant.id, name="Other Mining")
    _make_work_item(db_session, tenant_id=test_tenant.id, patient_id=p_vis.id, code="REST_COMPOSITE", status="planned", updated_at=old_ts)
    _make_work_item(db_session, tenant_id=test_tenant.id, patient_id=p_hid.id, code="REST_COMPOSITE", status="planned", updated_at=old_ts)
    _make_work_item(db_session, tenant_id=other_tenant.id, patient_id=p_oth.id, code="REST_COMPOSITE", status="planned", updated_at=old_ts)
    db_session.commit()

    doc_names = [c["patient_name"] for c in client.get("/api/v1/treatment-mining/candidates", headers=auth_headers).json()["data"]["candidates"]]
    assert doc_names == ["Visible Mining"]
    admin_names = {c["patient_name"] for c in client.get("/api/v1/treatment-mining/candidates", headers=admin_headers).json()["data"]["candidates"]}
    assert admin_names == {"Visible Mining", "Hidden Mining"}


def test_postgres_migration_roundtrip_and_rls_isolation(monkeypatch):
    """Real PG test: preflight bootstrap + downgrade c4d5e6f7a8b9 <-> upgrade d5e6f7a8b9c0 + FORCE RLS."""
    pg_url = os.getenv("TEST_DATABASE_URL")
    if not pg_url:
        pytest.skip("TEST_DATABASE_URL not set")

    from backend.scripts import preflight_migrations as preflight

    db_name = f"dentix_phase2_rls_{uuid.uuid4().hex[:8]}"
    app_role = f"tro_app_{uuid.uuid4().hex[:8]}"
    admin_url = pg_url.replace("postgresql+asyncpg://", "postgresql://")
    base_url, _ = admin_url.rsplit("/", 1)
    target_url = f"{base_url}/{db_name}"

    root_engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    with root_engine.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{db_name}"'))
        conn.execute(text(f'CREATE ROLE "{app_role}" LOGIN PASSWORD \'testpass\' NOBYPASSRLS'))

    backend_dir = Path(__file__).resolve().parents[1]
    alembic_cfg = Config(str(backend_dir / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", target_url)

    monkeypatch.setenv("DATABASE_URL", target_url)
    try:
        assert preflight.run_alembic_upgrade() is True
        assert preflight.run_migration_health_check() is True

        command.downgrade(alembic_cfg, "c4d5e6f7a8b9")
        command.upgrade(alembic_cfg, "f8a9b0c1d2e3")
        assert preflight.run_migration_health_check() is True

        su_engine = create_engine(target_url, isolation_level="AUTOCOMMIT")
        with su_engine.connect() as conn:
            rls_row = conn.execute(
                text(
                    "SELECT relrowsecurity, relforcerowsecurity FROM pg_class "
                    "WHERE relname = 'treatment_recovery_outreach'"
                )
            ).one()
            assert rls_row == (True, True)

            flag_row = conn.execute(
                text(
                    "SELECT is_global_enabled, rollout_percentage "
                    "FROM feature_flags WHERE key = 'treatment_mining'"
                )
            ).one()
            assert flag_row == (False, 0)

            conn.execute(
                text(
                    "INSERT INTO tenants (id, name, subscription_status, payment_failed_count, plan, is_active, created_at, total_revenue, backup_frequency, is_deleted) "
                    "VALUES (1, 'Clinic A', 'active', 0, 'professional', true, NOW(), 0.00, 'off', false), "
                    "       (2, 'Clinic B', 'active', 0, 'professional', true, NOW(), 0.00, 'off', false)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO patients (id, name, phone, tenant_id, created_at, is_deleted) "
                    "VALUES (1, 'P1', '01000000001', 1, NOW(), false), "
                    "       (2, 'P2', '01000000002', 2, NOW(), false)"
                )
            )
            conn.execute(
                text(
                    "GRANT SELECT, INSERT, UPDATE, DELETE ON treatment_recovery_outreach TO "
                    f'"{app_role}"'
                )
            )
            conn.execute(
                text(
                    "GRANT USAGE, SELECT ON SEQUENCE treatment_recovery_outreach_id_seq TO "
                    f'"{app_role}"'
                )
            )
        su_engine.dispose()

        app_url = make_url(target_url).set(username=app_role, password="testpass").render_as_string(hide_password=False)
        app_engine = create_engine(app_url)
        with app_engine.begin() as conn:
            assert conn.execute(text("SELECT current_user")).scalar_one() == app_role
            conn.execute(text("SELECT set_config('rls.tenant_id', '1', true)"))
            conn.execute(
                text(
                    "INSERT INTO treatment_recovery_outreach (tenant_id, patient_id, rule_key, target_key, estimated_value, status) "
                    "VALUES (1, 1, 'stale_plan_item', 'wi:1', 500.00, 'pending')"
                )
            )

        with pytest.raises(Exception):
            with app_engine.begin() as conn:
                conn.execute(text("SELECT set_config('rls.tenant_id', '1', true)"))
                conn.execute(
                    text(
                        "INSERT INTO treatment_recovery_outreach (tenant_id, patient_id, rule_key, target_key, estimated_value, status) "
                        "VALUES (2, 2, 'stale_plan_item', 'wi:2', 500.00, 'pending')"
                    )
                )

        with app_engine.begin() as conn:
            conn.execute(text("SELECT set_config('rls.tenant_id', '2', true)"))
            count = conn.execute(text("SELECT count(*) FROM treatment_recovery_outreach")).scalar_one()
            assert count == 0
        app_engine.dispose()
    finally:
        with root_engine.connect() as conn:
            conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    f"WHERE datname = '{db_name}' AND pid <> pg_backend_pid()"
                )
            )
            conn.execute(text(f'DROP DATABASE IF EXISTS "{db_name}"'))
            conn.execute(text(f'DROP ROLE IF EXISTS "{app_role}"'))
        root_engine.dispose()


def test_mining_bounded_sql_queries_and_unpriced_global_seed_does_not_shadow(
    client, db_session, test_tenant, admin_headers
):
    from sqlalchemy import event

    _set_flag(db_session, test_tenant.id, FEATURE_FLAG_TREATMENT_MINING, True)
    _set_flag(db_session, test_tenant.id, FEATURE_FLAG_CLINICAL_NATIVE_WRITES, True)

    # Lower-ID unpriced global seed procedure for PROS_CROWN must NOT shadow a priced clinic procedure.
    unpriced_global = models.Procedure(
        tenant_id=None,
        code="PROS_CROWN",
        name="Crown Seed Unpriced",
        price=Decimal("0.00"),
    )
    priced_clinic = models.Procedure(
        tenant_id=test_tenant.id,
        code=None,
        name="تاج زيركون – Zirconia Crown",
        price=Decimal("3500.00"),
    )
    db_session.add_all([unpriced_global, priced_clinic])
    db_session.flush()

    old_ts = datetime.now(timezone.utc) - timedelta(days=30)
    for idx in range(18):
        p = _make_patient(
            db_session,
            tenant_id=test_tenant.id,
            name=f"Mining Perf Patient {idx}",
            phone=f"01055550{idx:03d}",
        )
        _make_work_item(
            db_session,
            tenant_id=test_tenant.id,
            patient_id=p.id,
            code="ENDO_RCT",
            status="completed",
            tooth_key=str(11 + (idx % 6)),
            updated_at=old_ts,
        )
    db_session.commit()

    from backend.database import async_engine

    executed_queries = []

    def _count_query(conn, cursor, statement, parameters, context, executemany):
        executed_queries.append(statement)

    event.listen(async_engine.sync_engine, "before_cursor_execute", _count_query)
    try:
        res = client.get("/api/v1/treatment-mining/summary", headers=admin_headers)
    finally:
        event.remove(async_engine.sync_engine, "before_cursor_execute", _count_query)

    assert res.status_code == 200, res.text
    summary = res.json()["data"]
    assert summary["candidates_count"] == 18
    assert summary["patients_count"] == 18
    assert summary["parked_value_egp"] == "63000.00"
    assert len(executed_queries) <= 12, f"Expected <=12 consolidated SQL queries, saw {len(executed_queries)}"


def test_resolve_procedure_labels_and_priority_scoring():
    from backend.clinical.treatment_mining import (
        compute_candidate_priority_score,
        resolve_procedure_labels,
    )

    assert resolve_procedure_labels("PROS_CROWN") == ("تركيبة / طربوش", "Crown Restoration")
    assert resolve_procedure_labels("ENDO_RCT") == ("علاج عصب", "Root Canal Treatment")
    assert resolve_procedure_labels("Custom Procedure") == ("Custom Procedure", "Custom Procedure")
    assert resolve_procedure_labels("") == ("إجراء علاجي", "Dental Procedure")

    recent_active_score, recent_tier = compute_candidate_priority_score(
        rule_key="started_no_next_visit",
        days_elapsed=25,
        estimated_value=Decimal("1000.00"),
        has_phone=True,
        outreach_status="pending",
    )
    stale_old_score, stale_tier = compute_candidate_priority_score(
        rule_key="stale_plan_item",
        days_elapsed=220,
        estimated_value=Decimal("1000.00"),
        has_phone=True,
        outreach_status="pending",
    )
    assert recent_active_score > stale_old_score
    assert recent_tier == "high"
    assert stale_tier in {"medium", "low"}

    low_score, low_tier = compute_candidate_priority_score(
        rule_key="legacy_pending_treatment",
        days_elapsed=250,
        estimated_value=Decimal("0.00"),
        has_phone=False,
        outreach_status="contacted",
    )
    assert low_score < 50
    assert low_tier == "low"

    no_phone_score, _ = compute_candidate_priority_score(
        rule_key="rct_no_crown",
        days_elapsed=40,
        estimated_value=Decimal("1000.00"),
        has_phone=False,
        outreach_status="pending",
    )
    with_phone_score, _ = compute_candidate_priority_score(
        rule_key="rct_no_crown",
        days_elapsed=40,
        estimated_value=Decimal("1000.00"),
        has_phone=True,
        outreach_status="pending",
    )
    assert with_phone_score - no_phone_score == 6


def test_mining_candidates_include_human_labels_and_priority_fields(
    client, db_session, test_tenant, admin_headers
):
    _set_flag(db_session, test_tenant.id, FEATURE_FLAG_TREATMENT_MINING, True)
    _set_flag(db_session, test_tenant.id, FEATURE_FLAG_CLINICAL_NATIVE_WRITES, True)

    crown_proc = models.Procedure(
        tenant_id=test_tenant.id,
        code="PROS_CROWN",
        name="Crown",
        price=Decimal("2500.00"),
    )
    db_session.add(crown_proc)
    p = _make_patient(
        db_session,
        tenant_id=test_tenant.id,
        name="Label Priority Patient",
        phone="01099887766",
    )
    _make_work_item(
        db_session,
        tenant_id=test_tenant.id,
        patient_id=p.id,
        code="ENDO_RCT",
        status="completed",
        tooth_key="16",
        updated_at=datetime.now(timezone.utc) - timedelta(days=28),
    )
    db_session.commit()

    res = client.get("/api/v1/treatment-mining/candidates?status=active", headers=admin_headers)
    assert res.status_code == 200, res.text
    cands = res.json()["data"]["candidates"]
    assert len(cands) == 1
    cand = cands[0]
    assert cand["procedure_code"] == "PROS_CROWN"
    assert cand["procedure_label_ar"] == "تركيبة / طربوش"
    assert cand["procedure_label_en"] == "Crown Restoration"
    assert isinstance(cand["priority_score"], int)
    assert 0 <= cand["priority_score"] <= 100
    assert cand["priority_tier"] in {"high", "medium", "low"}


