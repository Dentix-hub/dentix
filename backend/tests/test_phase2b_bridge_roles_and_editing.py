"""Phase 2B (PR-5) tests: bridge target roles, tooth_prescription, post-save bridge editing, and archive adapters."""

from __future__ import annotations

import os
import tempfile
from decimal import Decimal

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from backend import models, schemas
from backend.clinical.lab_links import format_bridge_prescription, parse_lab_order_teeth
from backend.services.clinical_workspace_service import ClinicalWorkspaceService
from backend.services.tenant_archive_adapters import adapt_archive_version
from backend.services.tenant_archive_registry import ARCHIVE_COLUMNS
from backend.services.treatment_service import TreatmentService


def test_alembic_20261222b002_upgrade_downgrade_sqlite(monkeypatch):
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
            conn.execute(sa.text("CREATE TABLE clinical_work_item_targets (id INTEGER PRIMARY KEY)"))
            conn.execute(sa.text("CREATE TABLE clinical_event_targets (id INTEGER PRIMARY KEY)"))
            conn.execute(sa.text("CREATE TABLE treatments (id INTEGER PRIMARY KEY, tooth_numbers VARCHAR(128))"))
            conn.execute(sa.text("CREATE TABLE lab_orders (id INTEGER PRIMARY KEY, tooth_number VARCHAR(255))"))
            conn.commit()

        command.stamp(config, "20261222a001")
        command.upgrade(config, "20261222b002")

        insp = sa.inspect(engine)
        assert "target_role" in {c["name"] for c in insp.get_columns("clinical_work_item_targets")}
        assert "target_role" in {c["name"] for c in insp.get_columns("clinical_event_targets")}
        assert "target_roles" in {c["name"] for c in insp.get_columns("treatments")}
        assert "tooth_prescription" in {c["name"] for c in insp.get_columns("lab_orders")}

        assert "ck_cwit_target_role" in {
            ck["name"] for ck in insp.get_check_constraints("clinical_work_item_targets")
        }
        assert "ck_cet_target_role" in {
            ck["name"] for ck in insp.get_check_constraints("clinical_event_targets")
        }

        # Invalid role rejected by CHECK constraint; valid roles and NULL accepted
        with engine.connect() as conn:
            conn.execute(
                sa.text("INSERT INTO clinical_work_item_targets (id, target_role) VALUES (1, 'abutment')")
            )
            conn.execute(
                sa.text("INSERT INTO clinical_work_item_targets (id, target_role) VALUES (2, 'pontic')")
            )
            conn.execute(
                sa.text("INSERT INTO clinical_work_item_targets (id, target_role) VALUES (3, 'retainer')")
            )
            conn.execute(
                sa.text("INSERT INTO clinical_work_item_targets (id, target_role) VALUES (4, NULL)")
            )
            conn.commit()
            with pytest.raises(IntegrityError):
                conn.execute(
                    sa.text("INSERT INTO clinical_work_item_targets (id, target_role) VALUES (5, 'bogus')")
                )
                conn.commit()

        # Downgrade cleanly removes all 4 columns
        command.downgrade(config, "20261222a001")
        insp_after = sa.inspect(engine)
        assert "target_role" not in {c["name"] for c in insp_after.get_columns("clinical_work_item_targets")}
        assert "target_role" not in {c["name"] for c in insp_after.get_columns("clinical_event_targets")}
        assert "target_roles" not in {c["name"] for c in insp_after.get_columns("treatments")}
        assert "tooth_prescription" not in {c["name"] for c in insp_after.get_columns("lab_orders")}

        # Re-upgrade idempotently succeeds
        command.upgrade(config, "20261222b002")
        assert "target_role" in {
            c["name"] for c in sa.inspect(engine).get_columns("clinical_work_item_targets")
        }
    finally:
        if os.path.exists(db_path):
            os.unlink(db_path)


def test_archive_registry_and_adapter_handle_pre_target_role_archives():
    assert "target_role" in ARCHIVE_COLUMNS["clinical_work_item_targets"]
    assert "target_role" in ARCHIVE_COLUMNS["clinical_event_targets"]
    assert "target_roles" in ARCHIVE_COLUMNS["treatments"]
    assert "tooth_prescription" in ARCHIVE_COLUMNS["lab_orders"]

    legacy = {
        "data": {
            "clinical_work_item_targets": [{"id": 1, "tooth_key": "14"}],
            "clinical_event_targets": [{"id": 1, "tooth_key": "14"}],
            "treatments": [{"id": 1, "tooth_number": 14, "work_item_id": 10}],
            "lab_orders": [{"id": 1, "tooth_number": "14, 15, 16"}],
        }
    }
    adapted = adapt_archive_version(legacy, "20261222a001")
    assert adapted["data"]["clinical_work_item_targets"][0]["target_role"] is None
    assert adapted["data"]["clinical_event_targets"][0]["target_role"] is None
    assert adapted["data"]["treatments"][0]["target_roles"] is None
    assert adapted["data"]["lab_orders"][0]["tooth_prescription"] is None


def test_lab_link_parser_and_prescription_formatter():
    assert parse_lab_order_teeth("14 (Abutment), 15 (Pontic), 16 (Abutment)") == {"14", "15", "16"}
    assert (
        format_bridge_prescription(
            ["14", "15", "16"],
            {"14": "abutment", "15": "pontic", "16": "abutment"},
        )
        == "14 (Abutment), 15 (Pontic), 16 (Abutment)"
    )
    assert format_bridge_prescription(["14", "15"], {}) is None


@pytest.mark.asyncio
async def test_combined_bridge_roles_create_update_and_workspace_snapshot(async_db_session):
    tenant = models.Tenant(name="Bridge Clinic", is_active=True)
    async_db_session.add(tenant)
    await async_db_session.flush()

    doctor = models.User(
        username="bridge_doc",
        email="bridge_doc@test.com",
        hashed_password="hash",
        role="admin",
        tenant_id=tenant.id,
        is_active=True,
    )
    patient = models.Patient(tenant_id=tenant.id, name="Bridge Patient", age=38, phone="0503334444")
    lab = models.Laboratory(tenant_id=tenant.id, name="Crown & Bridge Lab", is_active=True)
    flag_shadow = models.FeatureFlag(
        key="clinical_vnext_shadow",
        description="Shadow",
        is_global_enabled=True,
        rollout_percentage=100,
    )
    flag_native = models.FeatureFlag(
        key="clinical_vnext_native_writes",
        description="Native writes",
        is_global_enabled=True,
        rollout_percentage=100,
    )
    async_db_session.add_all([doctor, patient, lab, flag_shadow, flag_native])
    await async_db_session.flush()

    service = TreatmentService(async_db_session, tenant.id, doctor)
    created = await service.create_multi_tooth_treatment(
        schemas.MultiToothTreatmentCreate(
            patient_id=patient.id,
            teeth=[
                {"tooth_number": 14, "target_role": "abutment"},
                {"tooth_number": 15, "target_role": "pontic"},
                {"tooth_number": 16, "target_role": "abutment"},
            ],
            combine_treatment=True,
            procedure="Fixed Bridge",
            cost=Decimal("4500"),
            skip_stock_check=True,
            lab_choice="external_lab",
            lab_order={
                "laboratory_id": lab.id,
                "work_type": "Fixed Bridge",
                "tooth_number": "14, 15, 16",
                "cost": Decimal("1800"),
            },
        )
    )
    assert len(created.treatments) == 1
    tr = created.treatments[0]
    assert tr.tooth_numbers == "14, 15, 16"
    assert tr.target_roles == {"14": "abutment", "15": "pontic", "16": "abutment"}
    assert tr.work_item_id is not None

    # Verify LabOrder tooth_number kept clean and tooth_prescription formatted
    order = (
        await async_db_session.execute(
            select(models.LabOrder).where(models.LabOrder.id == created.lab_order.id)
        )
    ).scalar_one()
    assert order.tooth_number == "14, 15, 16"
    assert order.tooth_prescription == "14 (Abutment), 15 (Pontic), 16 (Abutment)"

    # Verify work item targets & event targets persisted target_role
    wi_targets = (
        await async_db_session.execute(
            select(models.ClinicalWorkItemTarget)
            .where(models.ClinicalWorkItemTarget.work_item_id == tr.work_item_id)
            .order_by(models.ClinicalWorkItemTarget.tooth_key.asc())
        )
    ).scalars().all()
    assert {t.tooth_key: t.target_role for t in wi_targets} == {
        "14": "abutment",
        "15": "pontic",
        "16": "abutment",
    }

    ev_targets = (
        await async_db_session.execute(
            select(models.ClinicalEventTarget)
            .join(models.ClinicalEvent, models.ClinicalEvent.id == models.ClinicalEventTarget.event_id)
            .where(models.ClinicalEvent.work_item_id == tr.work_item_id)
        )
    ).scalars().all()
    assert {t.tooth_key: t.target_role for t in ev_targets} == {
        "14": "abutment",
        "15": "pontic",
        "16": "abutment",
    }

    # Workspace snapshot exposes target_role on targets in VNEXT_PRIMARY mode
    flag_shadow.is_global_enabled = False
    await async_db_session.flush()
    ws = await ClinicalWorkspaceService(async_db_session, tenant.id).get_workspace_snapshot(
        patient.id
    )
    bridge_wi = next(w for w in ws.work_items if w.id == tr.work_item_id)
    assert {t.tooth_key: t.target_role for t in bridge_wi.targets} == {
        "14": "abutment",
        "15": "pontic",
        "16": "abutment",
    }

    # Post-save bridge edit: remove 16, add 17, mark 15 pontic & 17 retainer -> atomic sync
    updated = await service.update_treatment(
        tr.id,
        schemas.TreatmentCreate(
            patient_id=patient.id,
            tooth_number=14,
            tooth_numbers="14, 15, 17",
            target_roles={"14": "abutment", "15": "pontic", "16": "abutment", "17": "retainer"},
            procedure="Fixed Bridge",
            cost=Decimal("4800"),
            skip_stock_check=True,
            lab_choice="external_lab",
        ),
    )
    assert updated.tooth_numbers == "14, 15, 17"
    assert updated.target_roles == {"14": "abutment", "15": "pontic", "17": "retainer"}

    order_after = (
        await async_db_session.execute(
            select(models.LabOrder).where(models.LabOrder.id == created.lab_order.id)
        )
    ).scalar_one()
    assert order_after.tooth_number == "14, 15, 17"
    assert order_after.tooth_prescription == "14 (Abutment), 15 (Pontic), 17 (Retainer)"

    wi_targets_after = (
        await async_db_session.execute(
            select(models.ClinicalWorkItemTarget)
            .where(models.ClinicalWorkItemTarget.work_item_id == tr.work_item_id)
        )
    ).scalars().all()
    assert {t.tooth_key: t.target_role for t in wi_targets_after} == {
        "14": "abutment",
        "15": "pontic",
        "17": "retainer",
    }
