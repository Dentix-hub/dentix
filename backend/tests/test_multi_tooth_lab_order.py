"""Multi-tooth combined prosthetic lab order atomicity, idempotency, and linkage tests."""

from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import func, select

from backend import models, schemas
from backend.clinical.lab_links import (
    lab_order_matches_tooth,
    parse_lab_order_teeth,
    validate_treatment_lab_link,
    validate_work_item_lab_link,
)
from backend.services.feature_service import FeatureFlagService
from backend.services.treatment_service import TreatmentService


@pytest.mark.asyncio
async def test_multi_tooth_combined_lab_order_atomic_and_idempotent(
    async_db_session, test_user, test_patient, monkeypatch
):
    monkeypatch.setattr(FeatureFlagService, "is_feature_enabled", AsyncMock(return_value=True))
    lab = models.Laboratory(name="Bridge Master Lab", tenant_id=test_user.tenant_id)
    async_db_session.add(lab)
    await async_db_session.commit()
    lab_id = lab.id

    payload = schemas.MultiToothTreatmentCreate(
        patient_id=test_patient.id,
        teeth=[{"tooth_number": 16}, {"tooth_number": 14}, {"tooth_number": 15}],
        procedure="Fixed Bridge",
        cost=Decimal("6000"),
        discount=Decimal("500"),
        skip_stock_check=True,
        idempotency_key="bridge-atomic-1",
        lab_choice="external_lab",
        lab_order={
            "laboratory_id": lab_id,
            "work_type": "Fixed Bridge",
            "tooth_number": "14, 15, 16",
            "cost": Decimal("1800"),
            "paid_now": Decimal("600"),
            "price_to_patient": Decimal("999"),
        },
    )
    service = TreatmentService(async_db_session, test_user.tenant_id, test_user)
    resp = await service.create_multi_tooth_treatment(payload)

    assert resp.teeth == [14, 15, 16]
    assert len(resp.treatments) == 1
    combined_t = resp.treatments[0]
    assert combined_t.tooth_number == 14
    assert combined_t.tooth_numbers == "14, 15, 16"
    assert combined_t.cost == Decimal("6000.00")
    assert combined_t.discount == Decimal("500.00")
    assert combined_t.lab_choice == "external_lab"
    assert combined_t.work_item_id is not None

    assert resp.lab_order is not None
    assert resp.lab_order.treatment_id == combined_t.id
    assert resp.lab_order.work_item_id == combined_t.work_item_id
    assert resp.lab_order.tooth_number == "14, 15, 16"
    assert resp.lab_order.cost == Decimal("1800.00")
    assert resp.lab_order.price_to_patient == Decimal("0.00")
    assert resp.lab_order.paid_amount == Decimal("600.00")
    assert resp.lab_order.remaining_amount == Decimal("1200.00")
    assert resp.lab_order.payment_status == "partial"

    wi_targets = (
        await async_db_session.execute(
            select(models.ClinicalWorkItemTarget.tooth_key).where(
                models.ClinicalWorkItemTarget.work_item_id == combined_t.work_item_id
            )
        )
    ).scalars().all()
    assert sorted(wi_targets) == ["14", "15", "16"]

    assert (
        await async_db_session.execute(
            select(func.count(models.Treatment.id)).where(
                models.Treatment.patient_id == test_patient.id
            )
        )
    ).scalar_one() == 1
    assert (
        await async_db_session.execute(
            select(func.count(models.ClinicalWorkItem.id)).where(
                models.ClinicalWorkItem.patient_id == test_patient.id
            )
        )
    ).scalar_one() == 1
    assert (
        await async_db_session.execute(
            select(func.count(models.LabOrder.id)).where(
                models.LabOrder.patient_id == test_patient.id
            )
        )
    ).scalar_one() == 1
    assert (
        await async_db_session.execute(
            select(func.count(models.LabPayment.id)).where(
                models.LabPayment.lab_order_id == resp.lab_order.id
            )
        )
    ).scalar_one() == 1

    # Idempotent retry returns the exact same 1 treatment, 1 work item, 1 lab order, and 1 payment
    retry = await service.create_multi_tooth_treatment(payload)
    assert [t.id for t in retry.treatments] == [combined_t.id]
    assert retry.lab_order is not None and retry.lab_order.id == resp.lab_order.id
    assert (
        await async_db_session.execute(
            select(func.count(models.Treatment.id)).where(
                models.Treatment.patient_id == test_patient.id
            )
        )
    ).scalar_one() == 1
    assert (
        await async_db_session.execute(
            select(func.count(models.LabOrder.id)).where(
                models.LabOrder.patient_id == test_patient.id
            )
        )
    ).scalar_one() == 1
    assert (
        await async_db_session.execute(
            select(func.count(models.LabPayment.id)).where(
                models.LabPayment.lab_order_id == resp.lab_order.id
            )
        )
    ).scalar_one() == 1

    # Mutated payload with same idempotency_key raises 409
    mutated = payload.model_copy(update={"cost": Decimal("6500")})
    with pytest.raises(HTTPException) as exc:
        await service.create_multi_tooth_treatment(mutated)
    assert exc.value.status_code == 409


@pytest.mark.asyncio
async def test_multi_tooth_rollback_on_invalid_lab_and_overpay(
    async_db_session, test_user, test_patient, monkeypatch
):
    monkeypatch.setattr(FeatureFlagService, "is_feature_enabled", AsyncMock(return_value=True))
    lab = models.Laboratory(name="Rollback Lab", tenant_id=test_user.tenant_id)
    async_db_session.add(lab)
    await async_db_session.commit()
    lab_id = lab.id

    service = TreatmentService(async_db_session, test_user.tenant_id, test_user)

    # Duplicate teeth rejected at schema level
    with pytest.raises(ValidationError):
        schemas.MultiToothTreatmentCreate(
            patient_id=test_patient.id,
            teeth=[{"tooth_number": 14}, {"tooth_number": 14}],
            procedure="Bridge",
            cost=Decimal("1000"),
        )

    # Invalid lab ID rolls back all treatments, orders, and payments
    bad_lab_payload = schemas.MultiToothTreatmentCreate(
        patient_id=test_patient.id,
        teeth=[{"tooth_number": 14}, {"tooth_number": 15}, {"tooth_number": 16}],
        procedure="Bridge",
        cost=Decimal("1500"),
        skip_stock_check=True,
        lab_choice="external_lab",
        lab_order={
            "laboratory_id": 99999999,
            "work_type": "Bridge",
            "tooth_number": "14, 15, 16",
            "cost": Decimal("900"),
        },
    )
    with pytest.raises(HTTPException) as exc_bad:
        await service.create_multi_tooth_treatment(bad_lab_payload)
    assert exc_bad.value.status_code == 422
    await async_db_session.rollback()

    assert (
        await async_db_session.execute(select(func.count(models.Treatment.id)))
    ).scalar_one() == 0
    assert (
        await async_db_session.execute(select(func.count(models.LabOrder.id)))
    ).scalar_one() == 0
    assert (
        await async_db_session.execute(select(func.count(models.LabPayment.id)))
    ).scalar_one() == 0

    # paid_now > cost raises 422 with zero rows persisted
    overpay_payload = schemas.MultiToothTreatmentCreate(
        patient_id=test_patient.id,
        teeth=[{"tooth_number": 24}, {"tooth_number": 25}],
        procedure="Bridge",
        cost=Decimal("1500"),
        skip_stock_check=True,
        lab_choice="external_lab",
        lab_order={
            "laboratory_id": lab_id,
            "work_type": "Bridge",
            "tooth_number": "24, 25",
            "cost": Decimal("500"),
            "paid_now": Decimal("700"),
        },
    )
    with pytest.raises(HTTPException) as exc_over:
        await service.create_multi_tooth_treatment(overpay_payload)
    assert exc_over.value.status_code == 422
    await async_db_session.rollback()

    assert (
        await async_db_session.execute(select(func.count(models.Treatment.id)))
    ).scalar_one() == 0
    assert (
        await async_db_session.execute(select(func.count(models.LabOrder.id)))
    ).scalar_one() == 0
    assert (
        await async_db_session.execute(select(func.count(models.LabPayment.id)))
    ).scalar_one() == 0


@pytest.mark.asyncio
async def test_editing_sibling_teeth_shares_combined_order_and_blocks_in_clinic(
    async_db_session, test_user, test_patient, monkeypatch
):
    monkeypatch.setattr(FeatureFlagService, "is_feature_enabled", AsyncMock(return_value=True))
    lab = models.Laboratory(name="Shared Bridge Lab", tenant_id=test_user.tenant_id)
    async_db_session.add(lab)
    await async_db_session.commit()
    lab_id = lab.id

    service = TreatmentService(async_db_session, test_user.tenant_id, test_user)
    resp = await service.create_multi_tooth_treatment(
        schemas.MultiToothTreatmentCreate(
            patient_id=test_patient.id,
            teeth=[{"tooth_number": 14}, {"tooth_number": 15}, {"tooth_number": 16}],
            combine_treatment=False,
            procedure="Bridge",
            cost=Decimal("1800"),
            skip_stock_check=True,
            lab_choice="external_lab",
            lab_order={
                "laboratory_id": lab_id,
                "work_type": "Bridge",
                "tooth_number": "14, 15, 16",
                "cost": Decimal("1200"),
            },
        )
    )

    for tr in resp.treatments:
        updated = await service.update_treatment(
            tr.id,
            schemas.TreatmentCreate(
                patient_id=test_patient.id,
                tooth_number=tr.tooth_number,
                procedure="Bridge",
                cost=Decimal("1900"),
                skip_stock_check=True,
                lab_choice="external_lab",
            ),
        )
        assert updated.cost == Decimal("1900.00")

    tooth_15 = next(t for t in resp.treatments if t.tooth_number == 15)
    with pytest.raises(HTTPException) as exc:
        await service.update_treatment(
            tooth_15.id,
            schemas.TreatmentCreate(
                patient_id=test_patient.id,
                tooth_number=15,
                procedure="Bridge",
                cost=Decimal("1900"),
                skip_stock_check=True,
                lab_choice="in_clinic",
            ),
        )
    assert exc.value.status_code == 422


@pytest.mark.asyncio
async def test_lab_links_multi_tooth_helpers_and_validators(
    async_db_session, test_user, test_patient
):
    assert parse_lab_order_teeth("14, 15, 16") == {"14", "15", "16"}
    assert lab_order_matches_tooth("14, 15, 16", 15) is True
    assert lab_order_matches_tooth("14, 15, 16", 26) is False

    tr_15 = models.Treatment(
        patient_id=test_patient.id,
        tooth_number=15,
        procedure="Bridge",
        cost=Decimal("1000"),
        discount=0,
        tenant_id=test_user.tenant_id,
    )
    tr_26 = models.Treatment(
        patient_id=test_patient.id,
        tooth_number=26,
        procedure="Bridge",
        cost=Decimal("1000"),
        discount=0,
        tenant_id=test_user.tenant_id,
    )
    shared_order = schemas.LabOrderCreate(
        patient_id=test_patient.id,
        laboratory_id=1,
        work_type="Bridge",
        tooth_number="14, 15, 16",
    )
    validate_treatment_lab_link(tr_15, shared_order)
    with pytest.raises(ValueError):
        validate_treatment_lab_link(tr_26, shared_order)

    work_item = models.ClinicalWorkItem(
        tenant_id=test_user.tenant_id,
        patient_id=test_patient.id,
        kind="procedure",
        code="PROS_BRIDGE",
        status="active",
        created_by_user_id=test_user.id,
    )
    async_db_session.add(work_item)
    await async_db_session.flush()
    for tk in ("14", "15", "16"):
        async_db_session.add(
            models.ClinicalWorkItemTarget(
                tenant_id=test_user.tenant_id,
                work_item_id=work_item.id,
                target_kind="tooth",
                tooth_key=tk,
            )
        )
    await async_db_session.commit()

    await validate_work_item_lab_link(
        async_db_session,
        tenant_id=test_user.tenant_id,
        work_item=work_item,
        order=shared_order,
    )
    await validate_work_item_lab_link(
        async_db_session,
        tenant_id=test_user.tenant_id,
        work_item=work_item,
        order=shared_order.model_copy(update={"tooth_number": "15"}),
    )
    with pytest.raises(ValueError):
        await validate_work_item_lab_link(
            async_db_session,
            tenant_id=test_user.tenant_id,
            work_item=work_item,
            order=shared_order.model_copy(update={"tooth_number": "26"}),
        )


@pytest.mark.asyncio
async def test_multi_tooth_disabled_flag_rejects_choice_but_allows_legacy_order(
    async_db_session, test_user, test_patient, monkeypatch
):
    monkeypatch.setattr(FeatureFlagService, "is_feature_enabled", AsyncMock(return_value=False))
    lab = models.Laboratory(name="Legacy Bridge Lab", tenant_id=test_user.tenant_id)
    async_db_session.add(lab)
    await async_db_session.commit()
    lab_id = lab.id

    service = TreatmentService(async_db_session, test_user.tenant_id, test_user)
    with pytest.raises(HTTPException) as exc:
        await service.create_multi_tooth_treatment(
            schemas.MultiToothTreatmentCreate(
                patient_id=test_patient.id,
                teeth=[{"tooth_number": 14}, {"tooth_number": 15}],
                procedure="Bridge",
                cost=Decimal("1000"),
                skip_stock_check=True,
                lab_choice="in_clinic",
            )
        )
    assert exc.value.status_code == 404

    legacy = await service.create_multi_tooth_treatment(
        schemas.MultiToothTreatmentCreate(
            patient_id=test_patient.id,
            teeth=[{"tooth_number": 14}, {"tooth_number": 15}, {"tooth_number": 16}],
            procedure="Bridge",
            cost=Decimal("1000"),
            skip_stock_check=True,
            lab_order={
                "laboratory_id": lab_id,
                "work_type": "Bridge",
                "tooth_number": "14, 15, 16",
                "cost": Decimal("900"),
            },
        )
    )
    assert len(legacy.treatments) == 1
    assert legacy.treatments[0].tooth_numbers == "14, 15, 16"
    assert legacy.treatments[0].lab_choice is None
    assert legacy.lab_order is not None
    assert legacy.lab_order.tooth_number == "14, 15, 16"
    assert legacy.lab_order.work_item_id is None


@pytest.mark.asyncio
async def test_combined_in_clinic_bridge_update_delete_queries_and_invoice(
    async_db_session, test_user, test_patient, monkeypatch
):
    from backend.clinical.legacy_mapping import VerifiedPatientContext, map_legacy_treatment
    from backend.services.invoice_service import InvoiceService

    monkeypatch.setattr(FeatureFlagService, "is_feature_enabled", AsyncMock(return_value=True))
    service = TreatmentService(async_db_session, test_user.tenant_id, test_user)
    resp = await service.create_multi_tooth_treatment(
        schemas.MultiToothTreatmentCreate(
            patient_id=test_patient.id,
            teeth=[{"tooth_number": 16}, {"tooth_number": 14}, {"tooth_number": 15}],
            procedure="Fixed Bridge",
            cost=Decimal("4500"),
            discount=Decimal("300"),
            skip_stock_check=True,
            lab_choice="in_clinic",
        )
    )
    assert len(resp.treatments) == 1
    assert resp.lab_order is None
    combined = resp.treatments[0]
    assert combined.tooth_number == 14
    assert combined.tooth_numbers == "14, 15, 16"
    wi_id = combined.work_item_id
    assert wi_id is not None

    # Combined treatment spans tooth 15 via tooth_keys on ORM row and ClinicalWorkItemTarget
    combined_orm = (
        await async_db_session.execute(
            select(models.Treatment).where(models.Treatment.id == combined.id)
        )
    ).scalar_one()
    assert "15" in combined_orm.tooth_keys
    wi_targets_15 = (
        await async_db_session.execute(
            select(models.ClinicalWorkItemTarget.tooth_key).where(
                models.ClinicalWorkItemTarget.work_item_id == wi_id,
                models.ClinicalWorkItemTarget.tooth_key == "15",
            )
        )
    ).scalars().all()
    assert wi_targets_15 == ["15"]

    # Invoice returns 1 single line item with tooth_numbers
    invoice = await InvoiceService(async_db_session, test_user.tenant_id).get_patient_invoice(
        test_patient.id
    )
    assert len(invoice["line_items"]) == 1
    assert invoice["line_items"][0]["tooth_numbers"] == "14, 15, 16"
    assert invoice["totals"]["net_total"] == Decimal("4200.00")

    # Partial update omitting tooth_numbers preserves tooth_numbers and all 3 work item targets
    updated = await service.update_treatment(
        combined.id,
        schemas.TreatmentCreate(
            patient_id=test_patient.id,
            tooth_number=14,
            procedure="Fixed Bridge",
            cost=Decimal("4800"),
            discount=Decimal("200"),
            skip_stock_check=True,
            lab_choice="in_clinic",
        ),
    )
    assert updated.tooth_numbers == "14, 15, 16"
    targets_after_update = (
        await async_db_session.execute(
            select(models.ClinicalWorkItemTarget.tooth_key).where(
                models.ClinicalWorkItemTarget.work_item_id == wi_id
            )
        )
    ).scalars().all()
    assert sorted(targets_after_update) == ["14", "15", "16"]

    # Legacy mapping emits 3 targets for a combined treatment
    wi_draft, ev_draft, issues = map_legacy_treatment(
        updated,
        VerifiedPatientContext(patient_id=test_patient.id, tenant_id=test_user.tenant_id),
    )
    assert issues == ()
    assert wi_draft is not None and sorted(t.tooth_key for t in wi_draft.targets) == ["14", "15", "16"]
    assert ev_draft is not None and sorted(t.tooth_key for t in ev_draft.targets) == ["14", "15", "16"]

    # Deleting combined treatment cancels the shared ClinicalWorkItem
    await service.delete_treatment(combined.id)
    wi_after_delete = (
        await async_db_session.execute(
            select(models.ClinicalWorkItem).where(models.ClinicalWorkItem.id == wi_id)
        )
    ).scalar_one()
    assert wi_after_delete.status == "cancelled"


def test_treatment_tooth_numbers_migration_upgrade_downgrade():
    import importlib.util
    from pathlib import Path
    import sqlalchemy as sa
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    path = Path(__file__).parents[1] / "alembic/versions/a9b0c1d2e3f4_treatment_tooth_numbers.py"
    spec = importlib.util.spec_from_file_location("treatment_tooth_numbers_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(sa.text("CREATE TABLE treatments (id INTEGER PRIMARY KEY)"))
        connection.execute(sa.text("INSERT INTO treatments (id) VALUES (1)"))
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
            assert connection.execute(sa.text("SELECT tooth_numbers FROM treatments")).scalar_one() is None
            connection.execute(sa.text("UPDATE treatments SET tooth_numbers='14, 15, 16' WHERE id=1"))
            assert connection.execute(sa.text("SELECT tooth_numbers FROM treatments")).scalar_one() == "14, 15, 16"
            migration.downgrade()
            assert "tooth_numbers" not in {c["name"] for c in sa.inspect(connection).get_columns("treatments")}
            migration.upgrade()
            assert connection.execute(sa.text("SELECT tooth_numbers FROM treatments")).scalar_one() is None
    engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "procedure_name",
    [
        "PROS_CROWN",
        "Crown",
        "Crown Zirconia",
        "REST_COMPOSITE",
        "ENDO_RCT",
        "SURG_EXTRACTION",
        "IMPLANT_FIXTURE",
        "IMPLANT_CROWN",
        "Custom Unmapped Procedure",
    ],
)
async def test_multi_tooth_combine_rejects_disallowed_procedures(
    async_db_session, test_user, test_patient, monkeypatch, procedure_name
):
    monkeypatch.setattr(FeatureFlagService, "is_feature_enabled", AsyncMock(return_value=True))
    service = TreatmentService(async_db_session, test_user.tenant_id, test_user)

    with pytest.raises(HTTPException) as exc:
        await service.create_multi_tooth_treatment(
            schemas.MultiToothTreatmentCreate(
                patient_id=test_patient.id,
                teeth=[{"tooth_number": 14}, {"tooth_number": 15}],
                procedure=procedure_name,
                combine_treatment=True,
                cost=Decimal("1000"),
                skip_stock_check=True,
                lab_choice="in_clinic",
            )
        )
    assert exc.value.status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "procedure_name",
    ["PROS_BRIDGE", "Bridge", "PROS_DENTURE", "Denture"],
)
async def test_multi_tooth_combine_allows_bridge_and_denture(
    async_db_session, test_user, test_patient, monkeypatch, procedure_name
):
    monkeypatch.setattr(FeatureFlagService, "is_feature_enabled", AsyncMock(return_value=True))
    service = TreatmentService(async_db_session, test_user.tenant_id, test_user)

    resp = await service.create_multi_tooth_treatment(
        schemas.MultiToothTreatmentCreate(
            patient_id=test_patient.id,
            teeth=[{"tooth_number": 14}, {"tooth_number": 15}],
            procedure=procedure_name,
            combine_treatment=True,
            cost=Decimal("5000"),
            skip_stock_check=True,
            lab_choice="in_clinic",
        )
    )
    assert len(resp.treatments) == 1
    assert resp.treatments[0].tooth_numbers == "14, 15"
    assert resp.treatments[0].cost == Decimal("5000.00")


@pytest.mark.asyncio
async def test_multi_tooth_crowns_separate_treatments_with_shared_lab_order(
    async_db_session, test_user, test_patient, monkeypatch
):
    monkeypatch.setattr(FeatureFlagService, "is_feature_enabled", AsyncMock(return_value=True))
    lab = models.Laboratory(name="Crown Lab", tenant_id=test_user.tenant_id)
    async_db_session.add(lab)
    await async_db_session.commit()

    service = TreatmentService(async_db_session, test_user.tenant_id, test_user)
    resp = await service.create_multi_tooth_treatment(
        schemas.MultiToothTreatmentCreate(
            patient_id=test_patient.id,
            teeth=[{"tooth_number": 14}, {"tooth_number": 15}, {"tooth_number": 16}],
            procedure="PROS_CROWN",
            combine_treatment=False,
            cost=Decimal("2000"),
            skip_stock_check=True,
            lab_choice="external_lab",
            lab_order={
                "laboratory_id": lab.id,
                "work_type": "PROS_CROWN",
                "tooth_number": "14, 15, 16",
                "cost": Decimal("1500"),
            },
        )
    )
    assert len(resp.treatments) == 3
    assert resp.lab_order is not None
    assert resp.lab_order.tooth_number == "14, 15, 16"
    assert (
        await async_db_session.execute(
            select(func.count(models.ClinicalWorkItem.id)).where(
                models.ClinicalWorkItem.patient_id == test_patient.id
            )
        )
    ).scalar_one() == 3


@pytest.mark.asyncio
async def test_create_treatment_rejects_multi_tooth_numbers_for_crown(
    async_db_session, test_user, test_patient, monkeypatch
):
    monkeypatch.setattr(FeatureFlagService, "is_feature_enabled", AsyncMock(return_value=True))
    service = TreatmentService(async_db_session, test_user.tenant_id, test_user)

    with pytest.raises(HTTPException) as exc:
        await service.create_treatment(
            schemas.TreatmentCreate(
                patient_id=test_patient.id,
                tooth_number=14,
                tooth_numbers="14, 15",
                procedure="PROS_CROWN",
                cost=Decimal("2000"),
                skip_stock_check=True,
                lab_choice="in_clinic",
            )
        )
    assert exc.value.status_code == 422
