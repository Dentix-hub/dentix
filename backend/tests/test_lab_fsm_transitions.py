"""Phase 1A PR-B tests: LabOrder FSM core, unified write path, parity, atomicity, and PG concurrency."""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from urllib.parse import urlsplit, urlunsplit

import psycopg2
import pytest
from fastapi import HTTPException
from psycopg2 import sql
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend import models, schemas
from backend.clinical.lab_fsm import (
    CANONICAL_LAB_STATES,
    LAB_FSM_TRANSITIONS,
    LabFsmViolationError,
    allowed_next_states,
    apply_status_change,
    normalize_status,
    resolve_lab_fsm_mode,
    safe_allowed_next_states,
    safe_normalize_status,
    validate_transition,
)
from backend.routers.laboratories import (
    create_clinical_lab_handoff,
    create_lab_order,
    get_lab_order,
    get_lab_orders,
    update_lab_order,
)
from backend.scripts import preflight_migrations as preflight
from backend.services.clinical_workspace_service import FEATURE_FLAG_CLINICAL_NATIVE_WRITES
from backend.services.feature_service import FeatureFlagService
from backend.services.import_service import import_tenant_data
from backend.services.lab_fsm_flags import (
    FEATURE_FLAG_LAB_FSM_AUDIT,
    FEATURE_FLAG_LAB_FSM_ENFORCE,
    ensure_lab_fsm_flags_registered,
)
from backend.services.lab_service import LabService, LabServiceError, format_lab_order_dict
from backend.tests.test_preflight_postgres_contract import (
    _create_database,
    _drop_database,
    _postgres_base_url,
    _url_for_database,
)


async def _set_mode(
    db: AsyncSession,
    tenant_id: int,
    *,
    audit: bool,
    enforce: bool,
) -> None:
    await ensure_lab_fsm_flags_registered(db)
    await FeatureFlagService.set_tenant_override(
        db, tenant_id, FEATURE_FLAG_LAB_FSM_AUDIT, audit
    )
    await FeatureFlagService.set_tenant_override(
        db, tenant_id, FEATURE_FLAG_LAB_FSM_ENFORCE, enforce
    )


async def _make_lab_and_order(
    db: AsyncSession,
    user: models.User,
    patient: models.Patient,
    *,
    status: str = "pending",
    received_date: datetime | None = None,
    revision_count: int = 0,
    price_to_patient: Decimal = Decimal("0.00"),
) -> tuple[models.Laboratory, models.LabOrder]:
    lab = models.Laboratory(name="FSM Lab", tenant_id=user.tenant_id)
    db.add(lab)
    await db.flush()
    order = models.LabOrder(
        patient_id=patient.id,
        laboratory_id=lab.id,
        work_type="Crown",
        cost=Decimal("500.00"),
        price_to_patient=price_to_patient,
        status=status,
        received_date=received_date,
        revision_count=revision_count,
        tenant_id=user.tenant_id,
        doctor_id=user.id,
    )
    db.add(order)
    await db.flush()
    return lab, order


@pytest.mark.parametrize(
    "raw,expected",
    [
        (None, "pending"),
        ("", "pending"),
        ("   ", "pending"),
        ("pending", "pending"),
        ("PENDING", "pending"),
        ("In Progress", "in_progress"),
        ("in-progress", "in_progress"),
        ("sent", "in_progress"),
        ("sent_to_lab", "in_progress"),
        ("SENT-TO-LAB", "in_progress"),
        ("try_in", "try_in"),
        ("Try In", "try_in"),
        ("ready", "completed"),
        ("received", "completed"),
        ("RECEIVED", "completed"),
        ("completed", "completed"),
        ("delivered", "delivered"),
        ("cancelled", "cancelled"),
    ],
)
def test_normalize_status_aliases_and_formatting(raw, expected):
    assert normalize_status(raw) == expected


def test_normalize_status_rejects_unknown():
    with pytest.raises(ValueError):
        normalize_status("bogus_state")


ALL_STATE_PAIRS = [
    (src, dst) for src in CANONICAL_LAB_STATES for dst in CANONICAL_LAB_STATES
]


@pytest.mark.parametrize("from_state,to_state", ALL_STATE_PAIRS)
@pytest.mark.asyncio
async def test_transition_matrix_all_36_pairs(
    async_db_session, test_user, test_patient, from_state, to_state
):
    is_noop = from_state == to_state
    is_allowed = is_noop or to_state in LAB_FSM_TRANSITIONS[from_state]
    needs_reason = from_state == "completed" and to_state == "in_progress"

    assert allowed_next_states(from_state) == list(LAB_FSM_TRANSITIONS[from_state])

    violations = validate_transition(from_state, to_state, reason=None, is_revision=False)
    if is_allowed and not needs_reason:
        assert violations == []
    else:
        assert violations

    if needs_reason:
        assert validate_transition(from_state, to_state, reason="margin open") == []

    _, order = await _make_lab_and_order(
        async_db_session,
        test_user,
        test_patient,
        status=from_state,
        received_date=datetime(2026, 12, 10, 12, 0) if from_state in {"completed", "delivered"} else None,
    )
    reason = "margin open" if needs_reason else None

    if is_allowed:
        audit_row = await apply_status_change(
            async_db_session,
            order,
            to_state,
            user=test_user,
            reason=reason,
            is_revision=False,
            source="service",
            mode="enforce",
        )
        assert order.status == to_state
        if is_noop:
            assert audit_row is None
        else:
            assert audit_row is not None
            assert audit_row.from_state == from_state
            assert audit_row.to_state == to_state
            assert audit_row.transition_metadata["fsm_violation"] is False
    else:
        with pytest.raises(LabFsmViolationError) as exc_info:
            await apply_status_change(
                async_db_session,
                order,
                to_state,
                user=test_user,
                reason=reason,
                is_revision=False,
                source="service",
                mode="enforce",
            )
        assert exc_info.value.message_ar
        assert exc_info.value.message_en
        assert order.status == from_state


@pytest.mark.asyncio
async def test_try_in_and_completed_revision_rules(
    async_db_session, test_user, test_patient
):
    await _set_mode(async_db_session, test_user.tenant_id, audit=True, enforce=True)
    _, order = await _make_lab_and_order(async_db_session, test_user, test_patient, status="try_in")

    # try_in -> in_progress without is_revision: allowed without reason, revision_count stays 0
    await apply_status_change(
        async_db_session, order, "in_progress", user=test_user, is_revision=False, source="service", mode="enforce"
    )
    assert order.status == "in_progress"
    assert order.revision_count == 0

    # Back to try_in, then is_revision=True requires reason and increments revision_count
    await apply_status_change(
        async_db_session, order, "try_in", user=test_user, source="service", mode="enforce"
    )
    with pytest.raises(LabFsmViolationError) as exc_info:
        await apply_status_change(
            async_db_session, order, "in_progress", user=test_user, reason="   ", is_revision=True, source="service", mode="enforce"
        )
    assert exc_info.value.violations == ["reason_required:try_in->in_progress"]
    assert order.status == "try_in"
    assert order.revision_count == 0

    rev_audit = await apply_status_change(
        async_db_session, order, "in_progress", user=test_user, reason="shade too dark", is_revision=True, source="service", mode="enforce"
    )
    assert order.status == "in_progress"
    assert order.revision_count == 1
    assert rev_audit is not None
    assert rev_audit.transition_metadata["is_revision"] is True

    # in_progress -> completed sets received_date
    await apply_status_change(
        async_db_session, order, "completed", user=test_user, source="service", mode="enforce"
    )
    assert order.received_date is not None
    saved_received = order.received_date

    # completed -> in_progress without reason fails
    with pytest.raises(LabFsmViolationError) as exc_info:
        await apply_status_change(
            async_db_session, order, "in_progress", user=test_user, reason="", source="service", mode="enforce"
        )
    assert exc_info.value.violations == ["reason_required:completed->in_progress"]
    assert order.received_date == saved_received

    # completed -> in_progress with reason increments revision_count, clears received_date, saves old date
    return_audit = await apply_status_change(
        async_db_session, order, "in_progress", user=test_user, reason="open contact", source="service", mode="enforce"
    )
    assert order.status == "in_progress"
    assert order.revision_count == 2
    assert order.received_date is None
    assert return_audit is not None
    assert return_audit.transition_metadata["is_revision"] is True
    assert return_audit.transition_metadata["previous_received_date"] == saved_received.isoformat()
    assert return_audit.reason == "open contact"


@pytest.mark.asyncio
async def test_mode_matrix_a2_received_date_and_client_payload_ignored(
    async_db_session, test_user, test_patient
):
    _, order_off = await _make_lab_and_order(async_db_session, test_user, test_patient, status="pending")
    await _set_mode(async_db_session, test_user.tenant_id, audit=False, enforce=False)
    assert await resolve_lab_fsm_mode(async_db_session, test_user.tenant_id) == "off"

    # off mode: allowed_next_states is None, pending -> delivered still sets received_date, 0 audit rows, client received_date ignored
    read_off = await get_lab_order(order_id=order_off.id, db=async_db_session, current_user=test_user)
    assert read_off["data"]["allowed_next_states"] is None

    fake_dt = datetime(2020, 1, 1, 0, 0)
    res_off = await update_lab_order(
        order_id=order_off.id,
        order_update=schemas.LabOrderUpdate(status="delivered", received_date=fake_dt),
        db=async_db_session,
        current_user=test_user,
    )
    assert res_off["data"]["status"] == "delivered"
    assert res_off["data"]["received_date"] is not None
    assert order_off.received_date != fake_dt
    assert res_off["data"]["allowed_next_states"] is None

    # warn_only mode (A2): pending -> delivered allowed, sets received_date, logs fsm_violation=True
    await _set_mode(async_db_session, test_user.tenant_id, audit=True, enforce=False)
    assert await resolve_lab_fsm_mode(async_db_session, test_user.tenant_id) == "warn_only"
    _, order_warn = await _make_lab_and_order(async_db_session, test_user, test_patient, status="pending")

    res_warn = await update_lab_order(
        order_id=order_warn.id,
        order_update=schemas.LabOrderUpdate(status="delivered"),
        db=async_db_session,
        current_user=test_user,
    )
    assert res_warn["data"]["status"] == "delivered"
    assert res_warn["data"]["received_date"] is not None
    assert res_warn["data"]["allowed_next_states"] == []

    warn_audits = (
        await async_db_session.execute(
            select(models.StateTransitionAudit).where(
                models.StateTransitionAudit.entity_id == order_warn.id
            )
        )
    ).scalars().all()
    assert len(warn_audits) == 1
    assert warn_audits[0].transition_metadata["fsm_violation"] is True

    # enforce mode implies audit even when lab_fsm_audit is False
    await _set_mode(async_db_session, test_user.tenant_id, audit=False, enforce=True)
    assert await resolve_lab_fsm_mode(async_db_session, test_user.tenant_id) == "enforce"
    _, order_enf = await _make_lab_and_order(async_db_session, test_user, test_patient, status="pending")

    with pytest.raises(HTTPException) as exc_info:
        await update_lab_order(
            order_id=order_enf.id,
            order_update=schemas.LabOrderUpdate(status="delivered"),
            db=async_db_session,
            current_user=test_user,
        )
    assert exc_info.value.status_code == 422
    assert "غير مسموح" in exc_info.value.detail
    assert "Illegal lab order status transition" in exc_info.value.detail
    await async_db_session.refresh(order_enf)
    assert order_enf.status == "pending"
    enf_audits = (
        await async_db_session.execute(
            select(models.StateTransitionAudit).where(
                models.StateTransitionAudit.entity_id == order_enf.id
            )
        )
    ).scalars().all()
    assert enf_audits == []


@pytest.mark.asyncio
async def test_noop_update_writes_zero_audit_rows(
    async_db_session, test_user, test_patient
):
    await _set_mode(async_db_session, test_user.tenant_id, audit=True, enforce=True)
    _, order = await _make_lab_and_order(async_db_session, test_user, test_patient, status="in_progress")

    # Even sending legacy alias mapping to same canonical state is a no-op with 0 audit rows.
    res = await update_lab_order(
        order_id=order.id,
        order_update=schemas.LabOrderUpdate(status="sent_to_lab", shade="A2", notes="updated"),
        db=async_db_session,
        current_user=test_user,
    )
    assert res["data"]["shade"] == "A2"
    assert res["data"]["allowed_next_states"] == ["try_in", "completed", "cancelled"]
    audits = (
        await async_db_session.execute(
            select(models.StateTransitionAudit).where(
                models.StateTransitionAudit.entity_id == order.id
            )
        )
    ).scalars().all()
    assert audits == []


@pytest.mark.asyncio
async def test_creation_sites_and_import_service_audit(
    async_db_session, test_user, test_patient
):
    await _set_mode(async_db_session, test_user.tenant_id, audit=True, enforce=True)
    lab = models.Laboratory(name="Create Lab", tenant_id=test_user.tenant_id)
    async_db_session.add(lab)
    await async_db_session.flush()

    # 1. POST /lab-orders (router) normalizes legacy alias and audits from_state=None
    res_router = await create_lab_order(
        order=schemas.LabOrderCreate(
            patient_id=test_patient.id,
            laboratory_id=lab.id,
            work_type="Crown",
            status="sent_to_lab",
        ),
        db=async_db_session,
        current_user=test_user,
    )
    router_order_id = res_router["data"]["id"]
    assert res_router["data"]["status"] == "in_progress"
    assert res_router["data"]["allowed_next_states"] == ["try_in", "completed", "cancelled"]

    # 2. LabService.create_lab_order (service)
    svc_order = await LabService(async_db_session, test_user.tenant_id).create_lab_order(
        schemas.LabOrderCreate(
            patient_id=test_patient.id,
            laboratory_id=lab.id,
            work_type="Bridge",
            status="ready",
        ),
        doctor_id=test_user.id,
    )
    assert svc_order.status == "completed"

    # 3. Work-item handoff (router)
    async_db_session.add(
        models.FeatureFlag(
            key=FEATURE_FLAG_CLINICAL_NATIVE_WRITES,
            description="test",
            is_global_enabled=True,
            rollout_percentage=100,
        )
    )
    await async_db_session.flush()
    work_item = models.ClinicalWorkItem(
        tenant_id=test_user.tenant_id,
        patient_id=test_patient.id,
        kind="procedure",
        code="crown_zirconia",
        lab_choice="lab_required",
        status="planned",
    )
    async_db_session.add(work_item)
    await async_db_session.flush()
    res_handoff = await create_clinical_lab_handoff(
        patient_id=test_patient.id,
        work_item_id=work_item.id,
        payload=schemas.LabHandoffCreate(laboratory_id=lab.id, work_type="Crown"),
        db=async_db_session,
        current_user=test_user,
    )
    handoff_order_id = res_handoff["data"]["id"]

    audits = (
        await async_db_session.execute(
            select(models.StateTransitionAudit).where(
                models.StateTransitionAudit.entity_id.in_(
                    [router_order_id, svc_order.id, handoff_order_id]
                )
            )
        )
    ).scalars().all()
    by_entity = {row.entity_id: row for row in audits}
    assert by_entity[router_order_id].from_state is None
    assert by_entity[router_order_id].to_state == "in_progress"
    assert by_entity[router_order_id].source == "router"
    assert by_entity[svc_order.id].from_state is None
    assert by_entity[svc_order.id].to_state == "completed"
    assert by_entity[svc_order.id].source == "service"
    assert by_entity[handoff_order_id].from_state is None
    assert by_entity[handoff_order_id].to_state == "pending"
    assert by_entity[handoff_order_id].source == "router"

    # 4. import_service normalizes legacy values even in mode=off and audits when mode != off
    await import_tenant_data(
        async_db_session,
        test_user.tenant_id,
        {
            "version": "1.0",
            "tenant_id": test_user.tenant_id,
            "data": {
                "users": [{"id": 1, "username": "imp_u", "hashed_password": "x", "role": "admin"}],
                "patients": [{"id": 1, "name": "Imp Patient", "phone": "01000000099"}],
                "laboratories": [{"id": 1, "name": "Imp Lab"}],
                "lab_orders": [
                    {
                        "id": 1,
                        "patient_id": 1,
                        "laboratory_id": 1,
                        "work_type": "Imported Crown",
                        "status": "sent_to_lab",
                    }
                ],
            },
        },
    )
    imported_order = (
        await async_db_session.execute(
            select(models.LabOrder).where(
                models.LabOrder.tenant_id == test_user.tenant_id,
                models.LabOrder.work_type == "Imported Crown",
            )
        )
    ).scalars().first()
    assert imported_order is not None
    assert imported_order.status == "in_progress"
    import_audits = (
        await async_db_session.execute(
            select(models.StateTransitionAudit).where(
                models.StateTransitionAudit.entity_id == imported_order.id,
                models.StateTransitionAudit.source == "import",
            )
        )
    ).scalars().all()
    assert len(import_audits) == 1
    assert import_audits[0].from_state is None
    assert import_audits[0].to_state == "in_progress"
    assert import_audits[0].triggered_by_user_id is None


@pytest.mark.asyncio
async def test_router_and_service_parity(async_db_session, test_user, test_patient):
    await _set_mode(async_db_session, test_user.tenant_id, audit=True, enforce=True)
    _, order_r = await _make_lab_and_order(async_db_session, test_user, test_patient, status="pending")
    _, order_s = await _make_lab_and_order(async_db_session, test_user, test_patient, status="pending")

    steps = [
        schemas.LabOrderUpdate(status="in_progress"),
        schemas.LabOrderUpdate(status="try_in"),
        schemas.LabOrderUpdate(status="in_progress", is_revision=True, status_reason="shade tweak"),
        schemas.LabOrderUpdate(status="completed"),
        schemas.LabOrderUpdate(status="in_progress", status_reason="fit issue"),
    ]
    svc = LabService(async_db_session, test_user.tenant_id)
    for payload in steps:
        await update_lab_order(order_id=order_r.id, order_update=payload, db=async_db_session, current_user=test_user)
        await svc.update_lab_order(order_s.id, payload, actor_user_id=test_user.id)

    await async_db_session.refresh(order_r)
    await async_db_session.refresh(order_s)
    assert order_r.status == order_s.status == "in_progress"
    assert order_r.received_date is None and order_s.received_date is None
    assert order_r.revision_count == order_s.revision_count == 2

    audits_r = (
        await async_db_session.execute(
            select(models.StateTransitionAudit)
            .where(models.StateTransitionAudit.entity_id == order_r.id)
            .order_by(models.StateTransitionAudit.id)
        )
    ).scalars().all()
    audits_s = (
        await async_db_session.execute(
            select(models.StateTransitionAudit)
            .where(models.StateTransitionAudit.entity_id == order_s.id)
            .order_by(models.StateTransitionAudit.id)
        )
    ).scalars().all()
    assert len(audits_r) == len(audits_s) == 5
    for ar, as_ in zip(audits_r, audits_s, strict=True):
        assert ar.source == "router"
        assert as_.source == "service"
        assert (ar.from_state, ar.to_state, ar.reason) == (as_.from_state, as_.to_state, as_.reason)
        assert ar.transition_metadata["fsm_violation"] == as_.transition_metadata["fsm_violation"]
        assert ar.transition_metadata["is_revision"] == as_.transition_metadata["is_revision"]
        assert ("previous_received_date" in ar.transition_metadata) == ("previous_received_date" in as_.transition_metadata)


@pytest.mark.asyncio
async def test_atomicity_rollback_on_failure_after_status_change(
    async_db_session, test_user, test_patient, monkeypatch
):
    await _set_mode(async_db_session, test_user.tenant_id, audit=True, enforce=True)
    _, order = await _make_lab_and_order(async_db_session, test_user, test_patient, status="pending")
    await async_db_session.commit()

    # 1. Service failure after apply_status_change leaves order status and audit unchanged.
    svc = LabService(async_db_session, test_user.tenant_id)

    async def _boom(*args, **kwargs):
        raise RuntimeError("simulated post-status failure")

    monkeypatch.setattr(svc, "_sync_linked_treatment", _boom)
    with pytest.raises(RuntimeError, match="simulated post-status failure"):
        await svc.update_lab_order(order.id, schemas.LabOrderUpdate(status="completed"))
    await async_db_session.rollback()
    await async_db_session.refresh(order)
    assert order.status == "pending"
    assert order.received_date is None
    assert (
        await async_db_session.execute(
            select(models.StateTransitionAudit).where(
                models.StateTransitionAudit.entity_id == order.id
            )
        )
    ).scalars().all() == []

    # 2. Router failure after apply_status_change leaves order status and audit unchanged.
    import sys

    lab_router = sys.modules[update_lab_order.__module__]

    def _boom_router(*args, **kwargs):
        raise RuntimeError("simulated router post-status failure")

    monkeypatch.setattr(lab_router, "_linked_treatment_stmt", _boom_router)
    with pytest.raises(RuntimeError, match="simulated router post-status failure"):
        await update_lab_order(
            order_id=order.id,
            order_update=schemas.LabOrderUpdate(status="completed"),
            db=async_db_session,
            current_user=test_user,
        )
    await async_db_session.rollback()
    await async_db_session.refresh(order)
    assert order.status == "pending"
    assert order.received_date is None
    assert (
        await async_db_session.execute(
            select(models.StateTransitionAudit).where(
                models.StateTransitionAudit.entity_id == order.id
            )
        )
    ).scalars().all() == []


@pytest.mark.asyncio
async def test_postgres_concurrent_transitions_serialize_with_row_lock(monkeypatch):
    base_url = _postgres_base_url()
    database, admin_url = _create_database(base_url)
    suffix = uuid.uuid4().hex[:8]
    app_role = f"lab_conc_app_{suffix}"
    app_pw = f"app_{suffix}"

    parts = urlsplit(admin_url)
    host = parts.hostname or "127.0.0.1"
    port = f":{parts.port}" if parts.port else ""
    async_app_url = urlunsplit(
        ("postgresql+asyncpg", f"{app_role}:{app_pw}@{host}{port}", parts.path, parts.query, parts.fragment)
    )

    try:
        monkeypatch.setenv("DATABASE_URL", admin_url)
        assert preflight.run_alembic_upgrade() is True

        with psycopg2.connect(admin_url) as conn:
            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute(
                    sql.SQL("CREATE ROLE {} LOGIN PASSWORD %s NOSUPERUSER NOBYPASSRLS NOINHERIT").format(
                        sql.Identifier(app_role)
                    ),
                    (app_pw,),
                )
                cur.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(sql.Identifier(app_role)))
                cur.execute(
                    sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {}").format(
                        sql.Identifier(app_role)
                    )
                )
                cur.execute(
                    sql.SQL("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {}").format(
                        sql.Identifier(app_role)
                    )
                )
                cur.execute(
                    """
                    INSERT INTO tenants
                        (id, name, subscription_status, payment_failed_count, plan, is_active, created_at, total_revenue, backup_frequency, is_deleted)
                    VALUES (1, 'Conc Clinic', 'active', 0, 'trial', true, NOW(), 0.00, 'off', false)
                    """
                )
                cur.execute(
                    """
                    INSERT INTO users
                        (id, username, hashed_password, failed_login_attempts, is_2fa_enabled, role, tenant_id, patient_visibility_mode, can_view_other_doctors_history, is_active, is_deleted)
                    VALUES (11, 'doc1', 'x', 0, false, 'admin', 1, 'all_assigned', false, true, false)
                    """
                )
                cur.execute(
                    """
                    INSERT INTO patients (id, name, phone, tenant_id, created_at, is_deleted)
                    VALUES (101, 'P1', '01000000001', 1, NOW(), false)
                    """
                )
                cur.execute("INSERT INTO laboratories (id, name, tenant_id) VALUES (201, 'Lab 1', 1)")
                cur.execute(
                    """
                    INSERT INTO lab_orders (id, patient_id, laboratory_id, work_type, cost, price_to_patient, status, revision_count, tenant_id, doctor_id)
                    VALUES (301, 101, 201, 'Crown', 500.00, 0.00, 'pending', 0, 1, 11)
                    """
                )
                cur.execute(
                    """
                    INSERT INTO tenant_features (tenant_id, feature_key, is_enabled)
                    VALUES (1, 'lab_fsm_audit', true), (1, 'lab_fsm_enforce', true)
                    """
                )

        engine = create_async_engine(async_app_url, pool_size=4)
        SessionLocal = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async def _run_transition(target: str) -> tuple[str, str | None]:
                async with SessionLocal() as session:
                    await session.execute(text("SELECT set_config('rls.tenant_id', '1', false)"))
                    svc = LabService(session, 1)
                    try:
                        order = await svc.update_lab_order(
                            301,
                            schemas.LabOrderUpdate(status=target),
                            actor_user_id=11,
                        )
                        return ("ok", order.status)
                    except LabFsmViolationError as exc:
                        await session.rollback()
                        return ("violation", exc.from_state)
                    except LabServiceError as exc:
                        if isinstance(exc.__cause__, LabFsmViolationError):
                            await session.rollback()
                            return ("violation", exc.__cause__.from_state)
                        raise
                    finally:
                        await session.execute(text("SELECT set_config('rls.tenant_id', '', false)"))

            # One transition moves pending -> completed; the competing one tries pending -> cancelled.
            # With SELECT ... FOR UPDATE, both succeed sequentially (completed -> cancelled is valid),
            # and audit records form a strictly contiguous chain (pending->completed->cancelled OR pending->cancelled then rejected).
            results = await asyncio.gather(
                _run_transition("completed"),
                _run_transition("cancelled"),
            )

            async with SessionLocal() as verify_session:
                await verify_session.execute(text("SELECT set_config('rls.tenant_id', '1', false)"))
                try:
                    audits = (
                        await verify_session.execute(
                            select(models.StateTransitionAudit)
                            .where(models.StateTransitionAudit.entity_id == 301)
                            .order_by(models.StateTransitionAudit.id)
                        )
                    ).scalars().all()
                    order = (
                        await verify_session.execute(
                            select(models.LabOrder).where(models.LabOrder.id == 301)
                        )
                    ).scalar_one()
                finally:
                    await verify_session.execute(text("SELECT set_config('rls.tenant_id', '', false)"))

            # Never two concurrent rows claiming from_state == 'pending'.
            assert sum(1 for row in audits if row.from_state == "pending") == 1
            if len(audits) == 2:
                # completed won first, cancelled saw completed -> cancelled
                assert [(r.from_state, r.to_state) for r in audits] == [
                    ("pending", "completed"),
                    ("completed", "cancelled"),
                ]
                assert order.status == "cancelled"
                assert sorted(r[0] for r in results) == ["ok", "ok"]
            else:
                # cancelled won first, completed saw terminal 'cancelled' and raised LabFsmViolationError
                assert [(r.from_state, r.to_state) for r in audits] == [
                    ("pending", "cancelled"),
                ]
                assert order.status == "cancelled"
                assert sorted(r[0] for r in results) == ["ok", "violation"]
        finally:
            await engine.dispose()
    finally:
        _drop_database(base_url, database)
        with psycopg2.connect(_url_for_database(base_url, "postgres")) as conn:
            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(app_role)))


@pytest.mark.asyncio
async def test_unknown_legacy_status_tolerant_reads_transitions_and_import(
    async_db_session, test_user, test_patient
):
    assert safe_normalize_status("Done") is None
    assert safe_allowed_next_states("Done") is None

    lab, order = await _make_lab_and_order(
        async_db_session, test_user, test_patient, status="Done"
    )
    await async_db_session.commit()

    # warn_only: reads do not raise and return allowed_next_states=None
    await _set_mode(async_db_session, test_user.tenant_id, audit=True, enforce=False)
    formatted = format_lab_order_dict(
        order,
        patient_name=test_patient.name,
        laboratory_name=lab.name,
        fsm_mode="warn_only",
    )
    assert formatted["status"] == "Done"
    assert formatted["allowed_next_states"] is None

    list_warn = await get_lab_orders(skip=0, limit=100, db=async_db_session, current_user=test_user)
    match_warn = next(row for row in list_warn["data"] if row["id"] == order.id)
    assert match_warn["allowed_next_states"] is None

    # enforce: reads still do not 500; updating legacy row returns clean 422
    await _set_mode(async_db_session, test_user.tenant_id, audit=True, enforce=True)
    list_enforce = await get_lab_orders(skip=0, limit=100, db=async_db_session, current_user=test_user)
    match_enforce = next(row for row in list_enforce["data"] if row["id"] == order.id)
    assert match_enforce["allowed_next_states"] is None

    with pytest.raises(HTTPException) as exc_info:
        await update_lab_order(
            order_id=order.id,
            order_update=schemas.LabOrderUpdate(status="completed"),
            db=async_db_session,
            current_user=test_user,
        )
    assert exc_info.value.status_code == 422

    # warn_only transition heals legacy row and audits fsm_violation=True
    await _set_mode(async_db_session, test_user.tenant_id, audit=True, enforce=False)
    res = await update_lab_order(
        order_id=order.id,
        order_update=schemas.LabOrderUpdate(status="completed"),
        db=async_db_session,
        current_user=test_user,
    )
    assert res["data"]["status"] == "completed"
    audit_row = (
        await async_db_session.execute(
            select(models.StateTransitionAudit).where(
                models.StateTransitionAudit.entity_id == order.id
            )
        )
    ).scalar_one()
    assert audit_row.from_state == "Done"
    assert audit_row.to_state == "completed"
    assert audit_row.transition_metadata["fsm_violation"] is True
    assert any(
        v.startswith("unknown_source_state:Done->completed")
        for v in audit_row.transition_metadata["violations"]
    )

    # Import with unknown legacy status "Done" in off, warn_only, and enforce modes.
    def _payload(work_type: str):
        return {
            "version": "1.0",
            "tenant_id": test_user.tenant_id,
            "data": {
                "users": [
                    {
                        "id": 1,
                        "username": f"imp_{work_type}",
                        "hashed_password": "x",
                        "role": "admin",
                    }
                ],
                "patients": [{"id": 1, "name": f"Imp {work_type}", "phone": "01000000111"}],
                "laboratories": [{"id": 1, "name": f"Imp Lab {work_type}"}],
                "lab_orders": [
                    {
                        "id": 1,
                        "patient_id": 1,
                        "laboratory_id": 1,
                        "work_type": work_type,
                        "status": "Done",
                    }
                ],
            },
        }

    # off mode preserves legacy status without raising
    await _set_mode(async_db_session, test_user.tenant_id, audit=False, enforce=False)
    await import_tenant_data(async_db_session, test_user.tenant_id, _payload("LegacyOff"))
    imp_off = (
        await async_db_session.execute(
            select(models.LabOrder).where(
                models.LabOrder.tenant_id == test_user.tenant_id,
                models.LabOrder.work_type == "LegacyOff",
            )
        )
    ).scalar_one()
    assert imp_off.status == "Done"

    # warn_only preserves legacy status and writes violation audit
    await _set_mode(async_db_session, test_user.tenant_id, audit=True, enforce=False)
    await import_tenant_data(async_db_session, test_user.tenant_id, _payload("LegacyWarn"))
    imp_warn = (
        await async_db_session.execute(
            select(models.LabOrder).where(
                models.LabOrder.tenant_id == test_user.tenant_id,
                models.LabOrder.work_type == "LegacyWarn",
            )
        )
    ).scalar_one()
    assert imp_warn.status == "Done"
    imp_warn_audit = (
        await async_db_session.execute(
            select(models.StateTransitionAudit).where(
                models.StateTransitionAudit.entity_id == imp_warn.id,
                models.StateTransitionAudit.source == "import",
            )
        )
    ).scalar_one()
    assert imp_warn_audit.from_state is None
    assert imp_warn_audit.to_state == "Done"
    assert imp_warn_audit.transition_metadata["fsm_violation"] is True

    # enforce mode still rejects unknown status with ValueError
    await _set_mode(async_db_session, test_user.tenant_id, audit=True, enforce=True)
    with pytest.raises(ValueError, match="Invalid lab order status"):
        await import_tenant_data(
            async_db_session, test_user.tenant_id, _payload("LegacyEnforce")
        )


@pytest.mark.asyncio
async def test_get_lab_orders_filters_by_patient_id_and_tenant(
    async_db_session, test_user, test_patient
):
    other_patient = models.Patient(
        name="Other Patient",
        phone="01000009999",
        tenant_id=test_user.tenant_id,
    )
    other_tenant = models.Tenant(
        name="Isolated Lab Clinic",
        subscription_status="active",
        plan="professional",
        is_active=True,
    )
    async_db_session.add_all([other_patient, other_tenant])
    await async_db_session.flush()

    cross_patient = models.Patient(
        name="Cross Tenant Patient",
        phone="01000008888",
        tenant_id=other_tenant.id,
    )
    cross_lab = models.Laboratory(name="Cross Lab", tenant_id=other_tenant.id)
    async_db_session.add_all([cross_patient, cross_lab])
    await async_db_session.flush()

    _, order_p1 = await _make_lab_and_order(async_db_session, test_user, test_patient)
    _, order_p2 = await _make_lab_and_order(async_db_session, test_user, other_patient)
    cross_order = models.LabOrder(
        patient_id=cross_patient.id,
        laboratory_id=cross_lab.id,
        work_type="Crown",
        cost=Decimal("400.00"),
        price_to_patient=Decimal("0.00"),
        status="pending",
        tenant_id=other_tenant.id,
    )
    async_db_session.add(cross_order)
    await async_db_session.flush()

    filtered_p1 = await get_lab_orders(
        patient_id=test_patient.id,
        skip=0,
        limit=100,
        db=async_db_session,
        current_user=test_user,
    )
    p1_ids = [item["id"] for item in filtered_p1["data"]]
    assert p1_ids == [order_p1.id]
    assert order_p2.id not in p1_ids

    filtered_cross = await get_lab_orders(
        patient_id=cross_patient.id,
        skip=0,
        limit=100,
        db=async_db_session,
        current_user=test_user,
    )
    assert filtered_cross["data"] == []
