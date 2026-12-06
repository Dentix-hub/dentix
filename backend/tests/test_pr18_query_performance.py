"""PR-18a regression & query-count tests for N+1 and SQL pushdown optimizations."""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import uuid

import pytest
from sqlalchemy import event, select

from backend import auth, models
from backend.models.clinical import Procedure
from backend.models.inventory import (
    Batch,
    Material,
    ProcedureMaterialWeight,
    StockItem,
    TreatmentMaterialUsage,
)
from backend.routers import insurance as insurance_router
from backend.routers import support as support_router
from backend.services.accounting_service import AccountingService
from backend.services.care_session_service import CareSessionService
from backend.services.cost_engine import CostEngine


class AsyncSessionQueryCounter:
    def __init__(self, async_session):
        self.engine = async_session.bind.sync_engine
        self.statements: list[str] = []

    def __enter__(self):
        self.statements = []
        event.listen(self.engine, "before_cursor_execute", self._on_execute)
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        event.remove(self.engine, "before_cursor_execute", self._on_execute)

    def _on_execute(self, conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            self.statements.append(statement)

    @property
    def count(self) -> int:
        return len(self.statements)


@pytest.mark.asyncio
async def test_support_messages_avoids_n_plus_one(async_db_session):
    suffix = uuid.uuid4().hex[:6]
    clinic_a = models.Tenant(name=f"Support Clinic A {suffix}", timezone="Africa/Cairo")
    clinic_b = models.Tenant(name=f"Support Clinic B {suffix}", timezone="Africa/Cairo")
    super_admin = models.User(
        username=f"sa_{suffix}",
        email=f"sa_{suffix}@test.com",
        hashed_password=auth.get_password_hash("Pass123!"),
        role="super_admin",
        tenant_id=None,
        is_active=True,
    )
    async_db_session.add_all([clinic_a, clinic_b, super_admin])
    await async_db_session.flush()

    senders = []
    for idx in range(5):
        u = models.User(
            username=f"sender_{idx}_{suffix}",
            email=f"sender_{idx}_{suffix}@test.com",
            hashed_password=auth.get_password_hash("Pass123!"),
            role="admin",
            tenant_id=clinic_a.id if idx % 2 == 0 else clinic_b.id,
            is_active=True,
        )
        senders.append(u)
    async_db_session.add_all(senders)
    await async_db_session.flush()

    for idx, sender in enumerate(senders):
        async_db_session.add(
            models.SupportMessage(
                user_id=sender.id,
                tenant_id=sender.tenant_id,
                subject=f"Help {idx} {suffix}",
                message="Test message",
                status="unread",
            )
        )
    await async_db_session.commit()

    with AsyncSessionQueryCounter(async_db_session) as counter:
        messages = await support_router.get_feedback_messages(
            db=async_db_session,
            current_user=super_admin,
        )

    assert counter.count == 1
    mine = [m for m in messages if m.subject.endswith(suffix)]
    assert len(mine) == 5
    assert all(m.username.startswith("sender_") and m.clinic_name.startswith("Support Clinic") for m in mine)


@pytest.mark.asyncio
async def test_insurance_providers_list_avoids_n_plus_one(async_db_session):
    suffix = uuid.uuid4().hex[:6]
    tenant = models.Tenant(name=f"Ins Clinic {suffix}", timezone="Africa/Cairo")
    async_db_session.add(tenant)
    await async_db_session.flush()

    admin = models.User(
        username=f"ins_admin_{suffix}",
        email=f"ins_admin_{suffix}@test.com",
        hashed_password=auth.get_password_hash("Pass123!"),
        role="admin",
        tenant_id=tenant.id,
        is_active=True,
    )
    async_db_session.add(admin)

    providers = []
    for idx in range(5):
        prov = models.InsuranceProvider(
            tenant_id=tenant.id,
            name=f"Insurer {idx} {suffix}",
            code=f"INS-{idx}-{suffix}",
            is_active=True,
        )
        providers.append(prov)
    async_db_session.add_all(providers)
    await async_db_session.flush()

    # Give first two providers 2 and 1 price lists; leave others at 0
    async_db_session.add_all(
        [
            models.PriceList(tenant_id=tenant.id, insurance_provider_id=providers[0].id, name="PL 0a", type="insurance"),
            models.PriceList(tenant_id=tenant.id, insurance_provider_id=providers[0].id, name="PL 0b", type="insurance"),
            models.PriceList(tenant_id=tenant.id, insurance_provider_id=providers[1].id, name="PL 1a", type="insurance"),
        ]
    )
    await async_db_session.commit()

    with AsyncSessionQueryCounter(async_db_session) as counter:
        resp = await insurance_router.get_insurance_providers(db=async_db_session, current_user=admin)

    assert counter.count == 1
    by_name = {item["name"]: item["price_lists_count"] for item in resp["data"]}
    assert by_name[f"Insurer 0 {suffix}"] == 2
    assert by_name[f"Insurer 1 {suffix}"] == 1
    assert by_name[f"Insurer 2 {suffix}"] == 0


@pytest.mark.asyncio
async def test_cost_engine_bulk_queries_bounded_and_accurate(async_db_session):
    suffix = uuid.uuid4().hex[:6]
    tenant = models.Tenant(name=f"Cost Clinic {suffix}", timezone="Africa/Cairo")
    async_db_session.add(tenant)
    await async_db_session.flush()

    wh = models.Warehouse(name=f"Main WH {suffix}", type="MAIN", tenant_id=tenant.id)
    patient = models.Patient(
        name=f"Cost Patient {suffix}",
        age=30,
        phone=f"010{uuid.uuid4().int % 10**8:08d}",
        tenant_id=tenant.id,
        is_deleted=False,
    )
    mat_active = Material(name=f"Mat Active {suffix}", base_unit="g", type="DIVISIBLE", tenant_id=tenant.id)
    mat_fallback = Material(name=f"Mat Fallback {suffix}", base_unit="ml", type="DIVISIBLE", tenant_id=tenant.id)
    async_db_session.add_all([wh, patient, mat_active, mat_fallback])
    await async_db_session.flush()

    batch_active = Batch(
        material_id=mat_active.id,
        cost_per_unit=20.0,
        tenant_id=tenant.id,
        batch_number=f"B-ACT-{suffix}",
        expiry_date=date(2027, 12, 31),
    )
    batch_fb = Batch(
        material_id=mat_fallback.id,
        cost_per_unit=15.0,
        tenant_id=tenant.id,
        batch_number=f"B-FB-{suffix}",
        expiry_date=date(2027, 12, 31),
    )
    async_db_session.add_all([batch_active, batch_fb])
    await async_db_session.flush()

    async_db_session.add(StockItem(batch_id=batch_active.id, warehouse_id=wh.id, quantity=50.0, tenant_id=tenant.id))

    for idx in range(5):
        proc = Procedure(name=f"BulkProc {idx} {suffix}", price=500.0, tenant_id=tenant.id)
        async_db_session.add(proc)
        await async_db_session.flush()
        async_db_session.add_all(
            [
                ProcedureMaterialWeight(
                    procedure_id=proc.id,
                    material_id=mat_active.id,
                    weight=1.0,
                    current_average_usage=2.0,
                    sample_size=4,
                    tenant_id=tenant.id,
                ),
                ProcedureMaterialWeight(
                    procedure_id=proc.id,
                    material_id=mat_fallback.id,
                    weight=1.0,
                    current_average_usage=0.0,
                    sample_size=0,
                    tenant_id=tenant.id,
                ),
            ]
        )
        tr = models.Treatment(
            patient_id=patient.id,
            procedure=proc.name,
            diagnosis="Caries",
            cost=500.0,
            discount=0.0,
            tenant_id=tenant.id,
            is_deleted=False,
        )
        async_db_session.add(tr)
        await async_db_session.flush()
        async_db_session.add(
            TreatmentMaterialUsage(
                treatment_id=tr.id,
                material_id=mat_fallback.id,
                quantity_used=4.0,
                tenant_id=tenant.id,
            )
        )
    await async_db_session.commit()

    engine = CostEngine(async_db_session, tenant.id)

    with AsyncSessionQueryCounter(async_db_session) as bulk_counter:
        bulk = await engine.calculate_all_procedures_costs()
    # Constant query count independent of 5 procedures x 2 materials (2 + 2 batch queries = 5 total SELECTs max)
    assert bulk_counter.count <= 6
    assert len(bulk) == 5
    # 2.0 * 20.0 + 4.0 * 15.0 = 40 + 60 = 100.0 cost -> 400.0 margin (80.0%)
    assert all(row["cost"] == 100.0 and row["margin"] == 400.0 for row in bulk)

    with AsyncSessionQueryCounter(async_db_session) as report_counter:
        report = await engine.calculate_material_margin_report(search=suffix, skip=0, limit=3)
    assert report_counter.count <= 7
    assert report["pagination"]["total"] == 5
    assert report["pagination"]["returned"] == 3


@pytest.mark.asyncio
async def test_follow_up_dashboard_pushes_counts_and_pagination_to_sql(async_db_session):
    suffix = uuid.uuid4().hex[:6]
    tenant = models.Tenant(name=f"FollowUp Clinic {suffix}", timezone="Africa/Cairo")
    async_db_session.add(tenant)
    await async_db_session.flush()

    doc = models.User(
        username=f"fu_doc_{suffix}",
        email=f"fu_doc_{suffix}@test.com",
        hashed_password=auth.get_password_hash("Pass123!"),
        role="doctor",
        tenant_id=tenant.id,
        is_active=True,
    )
    async_db_session.add(doc)
    await async_db_session.flush()
    patient = models.Patient(
        name=f"FollowUp Patient {suffix}",
        age=29,
        phone=f"011{uuid.uuid4().int % 10**8:08d}",
        tenant_id=tenant.id,
        assigned_doctor_id=doc.id,
        is_deleted=False,
    )
    async_db_session.add(patient)
    await async_db_session.flush()

    flag = (
        await async_db_session.execute(
            select(models.FeatureFlag).where(models.FeatureFlag.key == "clinical_vnext_native_writes")
        )
    ).scalar_one_or_none()
    if flag is None:
        async_db_session.add(
            models.FeatureFlag(
                key="clinical_vnext_native_writes",
                is_global_enabled=True,
                rollout_percentage=100,
            )
        )
    else:
        flag.is_global_enabled = True
    now = datetime.now(timezone.utc)
    dates = [
        now - timedelta(days=3),
        now - timedelta(days=1),
        now + timedelta(days=2),
        now + timedelta(days=5),
        None,
        None,
    ]
    for idx, dt in enumerate(dates):
        async_db_session.add(
            models.NextVisitRequest(
                tenant_id=tenant.id,
                patient_id=patient.id,
                assigned_doctor_id=doc.id,
                reason=f"Recall {idx}",
                status="requested",
                preferred_time_window_start=dt,
            )
        )
    await async_db_session.commit()

    service = CareSessionService(async_db_session, tenant.id, doc)
    with AsyncSessionQueryCounter(async_db_session) as counter:
        dash = await service.get_follow_up_dashboard(skip=0, limit=2)

    # Constant query count: auth/flags + counts + total_count + page + selectinload <= 9
    assert counter.count <= 9
    assert dash.counts.total == 6
    assert dash.counts.overdue == 2
    assert dash.counts.upcoming == 2
    assert dash.counts.unscheduled == 2
    assert dash.total_count == 6
    assert len(dash.items) == 2
    assert all(item.due_category == "overdue" for item in dash.items)


@pytest.mark.asyncio
async def test_patients_report_scopes_subqueries_to_tenant_and_keeps_legacy_null_events(async_db_session):
    suffix = uuid.uuid4().hex[:6]
    tenant_a = models.Tenant(name=f"Report Clinic A {suffix}", timezone="Africa/Cairo")
    tenant_b = models.Tenant(name=f"Report Clinic B {suffix}", timezone="Africa/Cairo")
    async_db_session.add_all([tenant_a, tenant_b])
    await async_db_session.flush()

    patient_a = models.Patient(
        name=f"Report Patient A {suffix}",
        age=42,
        phone=f"012{uuid.uuid4().int % 10**8:08d}",
        tenant_id=tenant_a.id,
        is_deleted=False,
    )
    patient_b = models.Patient(
        name=f"Report Patient B {suffix}",
        age=45,
        phone=f"015{uuid.uuid4().int % 10**8:08d}",
        tenant_id=tenant_b.id,
        is_deleted=False,
    )
    async_db_session.add_all([patient_a, patient_b])
    await async_db_session.flush()

    dt = datetime(2026, 10, 15, 10, 0, tzinfo=timezone.utc)
    async_db_session.add_all(
        [
            # Legacy patient-owned events with tenant_id=None on tenant A
            models.Treatment(
                patient_id=patient_a.id,
                procedure="Legacy Crown",
                diagnosis="Caries",
                cost=Decimal("1200.00"),
                discount=Decimal("200.00"),
                date=dt,
                tenant_id=None,
                is_deleted=False,
            ),
            models.Payment(
                patient_id=patient_a.id,
                amount=Decimal("400.00"),
                date=dt,
                tenant_id=None,
            ),
            # Other tenant high values must never leak into tenant A
            models.Treatment(
                patient_id=patient_b.id,
                procedure="Other Clinic Work",
                diagnosis="Caries",
                cost=Decimal("9999.00"),
                discount=Decimal("0.00"),
                date=dt,
                tenant_id=tenant_b.id,
                is_deleted=False,
            ),
            models.Payment(
                patient_id=patient_b.id,
                amount=Decimal("5555.00"),
                date=dt,
                tenant_id=tenant_b.id,
            ),
        ]
    )
    await async_db_session.commit()

    service = AccountingService(async_db_session, tenant_a.id)
    start, end = service.parse_date_range("2026-10-01", "2026-10-31")
    report = await service.get_patients_report(start=start, end=end)

    assert report["total"] == 1
    assert len(report["patients"]) == 1
    assert report["patients"][0]["patient_name"] == f"Report Patient A {suffix}"
    assert report["summary"]["total_invoiced"] == 1000.0
    assert report["summary"]["total_paid"] == 400.0


@pytest.mark.asyncio
async def test_follow_up_dashboard_search_escapes_like_wildcards(async_db_session):
    suffix = uuid.uuid4().hex[:6]
    tenant = models.Tenant(name=f"Search Escape Clinic {suffix}", timezone="Africa/Cairo")
    async_db_session.add(tenant)
    await async_db_session.flush()

    doc = models.User(
        username=f"esc_doc_{suffix}",
        email=f"esc_doc_{suffix}@test.com",
        hashed_password=auth.get_password_hash("Pass123!"),
        role="doctor",
        tenant_id=tenant.id,
        is_active=True,
    )
    async_db_session.add(doc)
    await async_db_session.flush()

    patient = models.Patient(
        name=f"Search Patient {suffix}",
        age=31,
        phone=f"013{uuid.uuid4().int % 10**8:08d}",
        tenant_id=tenant.id,
        assigned_doctor_id=doc.id,
        is_deleted=False,
    )
    async_db_session.add(patient)
    await async_db_session.flush()

    flag = (
        await async_db_session.execute(
            select(models.FeatureFlag).where(models.FeatureFlag.key == "clinical_vnext_native_writes")
        )
    ).scalar_one_or_none()
    if flag is None:
        async_db_session.add(
            models.FeatureFlag(
                key="clinical_vnext_native_writes",
                is_global_enabled=True,
                rollout_percentage=100,
            )
        )
    else:
        flag.is_global_enabled = True

    async_db_session.add_all(
        [
            models.NextVisitRequest(
                tenant_id=tenant.id,
                patient_id=patient.id,
                assigned_doctor_id=doc.id,
                reason="100% checkup follow-up",
                status="requested",
            ),
            models.NextVisitRequest(
                tenant_id=tenant.id,
                patient_id=patient.id,
                assigned_doctor_id=doc.id,
                reason="Routine polish_step",
                status="requested",
            ),
        ]
    )
    await async_db_session.commit()

    service = CareSessionService(async_db_session, tenant.id, doc)
    percent_dash = await service.get_follow_up_dashboard(search="%")
    assert percent_dash.total_count == 1
    assert [item.reason for item in percent_dash.items] == ["100% checkup follow-up"]

    underscore_dash = await service.get_follow_up_dashboard(search="_step")
    assert underscore_dash.total_count == 1
    assert [item.reason for item in underscore_dash.items] == ["Routine polish_step"]
