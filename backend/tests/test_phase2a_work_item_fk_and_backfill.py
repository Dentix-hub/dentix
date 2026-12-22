"""Phase 2A (PR-4) tests: explicit treatments.work_item_id FK, archive adapters, and backfill parity gate."""

from __future__ import annotations

import os
import tempfile

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy import select

from backend import models, schemas
from backend.crud import billing as crud_billing
from backend.services.clinical_charge_service import ClinicalChargeService
from backend.services.finance_parity_service import FinanceParityService
from backend.services.tenant_archive_adapters import adapt_archive_version
from backend.services.tenant_archive_import import _order
from backend.services.tenant_archive_registry import ARCHIVE_COLUMNS
from backend.services.treatment_service import TreatmentService
from backend.scripts.backfill_clinical_vnext import (
    backfill_tenant,
    mark_tenant_coverage_complete,
    verify_tenant_clinical_parity,
)


def test_alembic_20261222a001_upgrade_downgrade_sqlite(monkeypatch):
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp_db:
        db_path = tmp_db.name

    try:
        sqlite_url = f"sqlite:///{db_path}"
        monkeypatch.setenv("DATABASE_URL", sqlite_url)
        engine = sa.create_engine(sqlite_url)
        alembic_cfg_path = os.path.abspath(
            os.path.join(os.path.dirname(__file__), "..", "alembic.ini")
        )
        config = Config(alembic_cfg_path)
        config.set_main_option("sqlalchemy.url", sqlite_url)

        with engine.connect() as conn:
            conn.execute(sa.text("CREATE TABLE clinical_work_items (id INTEGER PRIMARY KEY)"))
            conn.execute(
                sa.text(
                    "CREATE TABLE treatments (id INTEGER PRIMARY KEY, tenant_id INTEGER, tooth_numbers VARCHAR(128))"
                )
            )
            conn.commit()

        command.stamp(config, "a9b0c1d2e3f4")
        command.upgrade(config, "20261222a001")

        insp = sa.inspect(engine)
        cols = {c["name"] for c in insp.get_columns("treatments")}
        assert "work_item_id" in cols
        indexes = {idx["name"] for idx in insp.get_indexes("treatments")}
        assert "ix_treatments_tenant_work_item" in indexes
        fks = {fk["name"] for fk in insp.get_foreign_keys("treatments")}
        assert "fk_treatments_work_item_id" in fks

        # Verify idempotent re-check on downgrade
        command.downgrade(config, "a9b0c1d2e3f4")
        insp_after = sa.inspect(engine)
        cols_after = {c["name"] for c in insp_after.get_columns("treatments")}
        assert "work_item_id" not in cols_after
        assert "ix_treatments_tenant_work_item" not in {
            idx["name"] for idx in insp_after.get_indexes("treatments")
        }
    finally:
        if os.path.exists(db_path):
            os.unlink(db_path)


def test_archive_registry_and_adapter_handle_pre_fk_archives():
    assert "work_item_id" in ARCHIVE_COLUMNS["treatments"]
    order = _order()
    assert order.index("clinical_work_items") < order.index("treatments")

    legacy_payload = {
        "data": {
            "treatments": [
                {"id": 1, "patient_id": 10, "tooth_number": 16, "procedure": "Crown"}
            ]
        }
    }
    adapted = adapt_archive_version(legacy_payload, "a9b0c1d2e3f4")
    assert adapted["data"]["treatments"][0]["work_item_id"] is None
    assert adapted["data"]["treatments"][0]["tooth_numbers"] is None

    # Existing tooth_numbers on a9b0c1d2e3f4 must be preserved
    bridge_payload = {
        "data": {
            "treatments": [
                {
                    "id": 2,
                    "patient_id": 10,
                    "tooth_number": 14,
                    "tooth_numbers": "14, 15, 16",
                    "procedure": "Bridge",
                }
            ]
        }
    }
    adapted_bridge = adapt_archive_version(bridge_payload, "a9b0c1d2e3f4")
    assert adapted_bridge["data"]["treatments"][0]["tooth_numbers"] == "14, 15, 16"
    assert adapted_bridge["data"]["treatments"][0]["work_item_id"] is None


@pytest.mark.asyncio
async def test_explicit_fk_written_on_create_and_preferred_on_lookup(async_db_session):
    tenant = models.Tenant(name="FK Clinic", is_active=True)
    async_db_session.add(tenant)
    await async_db_session.flush()

    doctor = models.User(
        username="fk_doc",
        email="fk_doc@test.com",
        hashed_password="hash",
        role="admin",
        tenant_id=tenant.id,
        is_active=True,
    )
    patient = models.Patient(tenant_id=tenant.id, name="FK Patient", age=30, phone="0501112222")
    flag = models.FeatureFlag(
        key="clinical_vnext_shadow",
        description="Shadow",
        is_global_enabled=True,
        rollout_percentage=100,
    )
    async_db_session.add_all([doctor, patient, flag])
    await async_db_session.flush()

    svc = TreatmentService(async_db_session, tenant.id, doctor)
    tx = await svc.create_treatment(
        schemas.TreatmentCreate(
            patient_id=patient.id,
            tooth_number=16,
            surface="O",
            procedure="Composite Filling",
            cost=350.0,
            status="Done",
        )
    )
    assert tx.work_item_id is not None

    # Direct ORM check
    row = (
        await async_db_session.execute(
            select(models.Treatment).where(models.Treatment.id == tx.id)
        )
    ).scalar_one()
    assert row.work_item_id == tx.work_item_id

    # Lookup resolves via FK even if ClinicalEvent payload is absent
    found_wi = await svc.find_linked_clinical_work_item(tx.id, patient.id)
    assert found_wi is not None
    assert found_wi.id == tx.work_item_id

    listed = await crud_billing.get_treatments(async_db_session, patient.id, tenant.id)
    assert listed[0].work_item_id == tx.work_item_id

    charge_svc = ClinicalChargeService(async_db_session, tenant.id, doctor)
    assert await charge_svc.is_legacy_synced_work_item(tx.work_item_id) is True

    parity = await FinanceParityService(async_db_session).compute_patient_parity(
        tenant.id, patient.id
    )
    assert parity.is_parity_match is True


@pytest.mark.asyncio
async def test_backfill_handles_existing_event_link_custom_style_bridge_and_mark_complete(
    async_db_session,
):
    tenant = models.Tenant(name="Backfill VNext Clinic", is_active=True)
    async_db_session.add(tenant)
    await async_db_session.flush()

    doctor = models.User(
        username="bf_doc",
        email="bf_doc@test.com",
        hashed_password="hash",
        role="admin",
        tenant_id=tenant.id,
        is_active=True,
    )
    patient = models.Patient(tenant_id=tenant.id, name="BF Patient", age=40, phone="0503334444")
    style = models.ProcedureChartStyle(
        tenant_id=tenant.id,
        procedure_name="Custom Nano Veneer",
        template="PROS_CROWN",
        color_key="teal",
    )
    async_db_session.add_all([doctor, patient, style])
    await async_db_session.flush()

    # 1. Existing event-linked treatment with NULL FK
    tx_event_only = models.Treatment(
        tenant_id=tenant.id,
        patient_id=patient.id,
        doctor_id=doctor.id,
        tooth_number=11,
        procedure="Crown",
        cost=1000.0,
        status="Done",
        work_item_id=None,
    )
    # 2. Combined multi-tooth bridge with tooth_number=None and tooth_numbers CSV
    tx_bridge = models.Treatment(
        tenant_id=tenant.id,
        patient_id=patient.id,
        doctor_id=doctor.id,
        tooth_number=None,
        tooth_numbers="14, 15, 16",
        procedure="Fixed Bridge",
        cost=3000.0,
        status="Done",
    )
    # 3. Custom clinic procedure mapped only via ProcedureChartStyle
    tx_custom = models.Treatment(
        tenant_id=tenant.id,
        patient_id=patient.id,
        doctor_id=doctor.id,
        tooth_number=21,
        procedure="Custom Nano Veneer",
        cost=1500.0,
        status="Done",
    )
    wi_existing = models.ClinicalWorkItem(
        tenant_id=tenant.id,
        patient_id=patient.id,
        kind="procedure",
        code="PROS_CROWN",
        status="completed",
        created_by_user_id=doctor.id,
    )
    async_db_session.add_all([tx_event_only, tx_bridge, tx_custom, wi_existing])
    await async_db_session.flush()

    async_db_session.add(
        models.ClinicalWorkItemTarget(
            tenant_id=tenant.id,
            work_item_id=wi_existing.id,
            target_kind="tooth",
            tooth_key="11",
        )
    )
    async_db_session.add(
        models.ClinicalEvent(
            tenant_id=tenant.id,
            patient_id=patient.id,
            work_item_id=wi_existing.id,
            event_type="procedure_recorded",
            payload={"kind": "procedure", "canonical_code": "PROS_CROWN", "treatment_id": tx_event_only.id},
        )
    )
    await async_db_session.commit()

    # Dry-run writes nothing
    dry_report = await backfill_tenant(async_db_session, tenant.id, apply=False)
    assert dry_report.fk_backfilled == 1
    assert dry_report.created == 2
    assert dry_report.custom_mapped == 1
    await async_db_session.refresh(tx_event_only)
    assert tx_event_only.work_item_id is None

    # Parity gate rejects before apply
    pre_gate = await verify_tenant_clinical_parity(async_db_session, tenant.id)
    assert pre_gate["is_ready"] is False
    assert pre_gate["unlinked_treatments_count"] == 3

    # Apply backfill
    apply_report = await backfill_tenant(async_db_session, tenant.id, apply=True)
    assert apply_report.fk_backfilled == 1
    assert apply_report.created == 2
    assert apply_report.custom_mapped == 1

    await async_db_session.refresh(tx_event_only)
    await async_db_session.refresh(tx_bridge)
    await async_db_session.refresh(tx_custom)
    assert tx_event_only.work_item_id == wi_existing.id
    assert tx_bridge.work_item_id is not None
    assert tx_custom.work_item_id is not None

    # Idempotent re-run
    rerun_report = await backfill_tenant(async_db_session, tenant.id, apply=True)
    assert rerun_report.created == 0
    assert rerun_report.fk_backfilled == 0
    assert rerun_report.already_synced == 3

    # Verify bridge targets cover 14, 15, 16
    bridge_targets = (
        await async_db_session.execute(
            select(models.ClinicalWorkItemTarget.tooth_key).where(
                models.ClinicalWorkItemTarget.work_item_id == tx_bridge.work_item_id
            )
        )
    ).scalars().all()
    assert set(bridge_targets) == {"14", "15", "16"}

    # Parity gate succeeds and marks coverages COMPLETE
    gate = await mark_tenant_coverage_complete(async_db_session, tenant.id)
    assert gate["is_ready"] is True
    assert gate["marked_complete"] is True
    assert gate["patients_updated"] == 1

    coverages = (
        await async_db_session.execute(
            select(models.ClinicalProjectionCoverage).where(
                models.ClinicalProjectionCoverage.tenant_id == tenant.id,
                models.ClinicalProjectionCoverage.patient_id == patient.id,
            )
        )
    ).scalars().all()
    assert {c.domain: c.status for c in coverages} == {
        "teeth": "COMPLETE",
        "treatments": "COMPLETE",
        "sessions": "COMPLETE",
    }
