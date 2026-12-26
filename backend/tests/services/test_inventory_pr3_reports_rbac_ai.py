"""PR3 tests: COGS netting, profitability double-count fix, cost redaction across all roles/endpoints, AI analytics fixes, and availability."""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from backend import models
from backend.auth import create_access_token, get_password_hash
from backend.ai.handlers.finance_legacy import FinanceHandler
from backend.models.inventory import (
    Batch,
    Material,
    MaterialCategory,
    MaterialSession,
    StockItem,
    StockMovement,
    Warehouse,
)
from backend.routers.analytics_ai_v2 import get_detailed_analytics
from backend.services.inventory_service import InventoryService


def _uid() -> str:
    return uuid.uuid4().hex[:8]


def _headers(user: models.User) -> dict[str, str]:
    token = create_access_token(
        data={"sub": user.username, "role": user.role, "tenant_id": user.tenant_id}
    )
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_cogs_summary_nets_reversal_includes_disposal_and_divides_packaging_ratio(async_db_session):
    db = async_db_session
    uid = _uid()
    tenant = models.Tenant(name=f"PR3 COGS {uid}", is_active=True)
    db.add(tenant)
    await db.flush()

    wh = Warehouse(tenant_id=tenant.id, name="Main", type="MAIN")
    mat_priced = Material(
        tenant_id=tenant.id, name="Carpule", type="NON_DIVISIBLE", base_unit="pcs",
        packaging_ratio=1.0, standard_price=Decimal("100.00"),
    )
    mat_fallback = Material(
        tenant_id=tenant.id, name="Boxed Amp", type="NON_DIVISIBLE", base_unit="amp",
        packaging_ratio=50.0, standard_price=Decimal("500.00"),
    )
    mat_bad_ratio = Material(
        tenant_id=tenant.id, name="Bad Ratio", type="NON_DIVISIBLE", base_unit="unit",
        packaging_ratio=0.0, standard_price=Decimal("500.00"),
    )
    db.add_all([wh, mat_priced, mat_fallback, mat_bad_ratio])
    await db.flush()

    b_priced = Batch(
        tenant_id=tenant.id, material_id=mat_priced.id, batch_number=f"P-{uid}",
        expiry_date=date(2030, 1, 1), cost_per_unit=Decimal("10.00"),
    )
    b_fallback = Batch(
        tenant_id=tenant.id, material_id=mat_fallback.id, batch_number=f"F-{uid}",
        expiry_date=date(2030, 1, 1), cost_per_unit=Decimal("0.00"),
    )
    b_bad = Batch(
        tenant_id=tenant.id, material_id=mat_bad_ratio.id, batch_number=f"BR-{uid}",
        expiry_date=date(2030, 1, 1), cost_per_unit=Decimal("0.00"),
    )
    db.add_all([b_priced, b_fallback, b_bad])
    await db.flush()

    si_p = StockItem(tenant_id=tenant.id, warehouse_id=wh.id, batch_id=b_priced.id, quantity=10.0)
    si_f = StockItem(tenant_id=tenant.id, warehouse_id=wh.id, batch_id=b_fallback.id, quantity=50.0)
    si_b = StockItem(tenant_id=tenant.id, warehouse_id=wh.id, batch_id=b_bad.id, quantity=5.0)
    db.add_all([si_p, si_f, si_b])
    await db.flush()

    now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
    db.add_all([
        # USAGE -3 * 10 = +30
        StockMovement(tenant_id=tenant.id, stock_item_id=si_p.id, change_amount=-3.0, reason="USAGE", created_at=now_naive),
        # REVERSAL +1 * 10 = -10
        StockMovement(tenant_id=tenant.id, stock_item_id=si_p.id, change_amount=1.0, reason="REVERSAL", created_at=now_naive),
        # DISPOSAL -1 * 10 = +10
        StockMovement(tenant_id=tenant.id, stock_item_id=si_p.id, change_amount=-1.0, reason="DISPOSAL", created_at=now_naive),
        # SESSION_OPEN -2 * (500/50=10) = +20
        StockMovement(tenant_id=tenant.id, stock_item_id=si_f.id, change_amount=-2.0, reason="SESSION_OPEN", created_at=now_naive),
        # Zero ratio skipped (0)
        StockMovement(tenant_id=tenant.id, stock_item_id=si_b.id, change_amount=-1.0, reason="USAGE", created_at=now_naive),
    ])
    await db.commit()

    # Pass timezone-aware UTC bounds to prove naive normalization works
    now_aware = datetime.now(timezone.utc)
    cogs = await InventoryService().get_cogs_summary(
        start_date=now_aware - timedelta(days=1),
        end_date=now_aware + timedelta(days=1),
        tenant_id=tenant.id,
        db=db,
    )
    # 30 - 10 + 10 + 20 = 50.00
    assert cogs == Decimal("50.00")


@pytest.mark.asyncio
async def test_batches_count_excludes_empty_batches(async_db_session):
    db = async_db_session
    uid = _uid()
    tenant = models.Tenant(name=f"PR3 Batches {uid}", is_active=True)
    db.add(tenant)
    await db.flush()
    wh = Warehouse(tenant_id=tenant.id, name="Main", type="MAIN")
    mat = Material(tenant_id=tenant.id, name="Bond", type="DIVISIBLE", base_unit="ml", packaging_ratio=5.0)
    db.add_all([wh, mat])
    await db.flush()
    b_empty = Batch(tenant_id=tenant.id, material_id=mat.id, batch_number=f"E-{uid}", expiry_date=date(2030, 1, 1))
    b_full = Batch(tenant_id=tenant.id, material_id=mat.id, batch_number=f"F-{uid}", expiry_date=date(2030, 1, 1))
    db.add_all([b_empty, b_full])
    await db.flush()
    db.add_all([
        StockItem(tenant_id=tenant.id, warehouse_id=wh.id, batch_id=b_empty.id, quantity=0.0),
        StockItem(tenant_id=tenant.id, warehouse_id=wh.id, batch_id=b_full.id, quantity=5.0),
    ])
    await db.commit()

    summary = await InventoryService().get_material_stock_summary(tenant.id, db=db)
    row = next(r for r in summary if r.material_id == mat.id)
    assert row.batches_count == 1


@pytest.mark.asyncio
async def test_detailed_analytics_fixes_all_five_issues(async_db_session):
    db = async_db_session
    uid = _uid()
    tenant = models.Tenant(name=f"PR3 AI {uid}", is_active=True)
    db.add(tenant)
    await db.flush()

    doc = models.User(
        username=f"ai_doc_{uid}", email=f"aidoc_{uid}@pr3.test", hashed_password="x",
        role="doctor", tenant_id=tenant.id, is_active=True,
    )
    patient = models.Patient(tenant_id=tenant.id, name="AI Pat", age=30, phone=f"015{uid}")
    proc = models.Procedure(tenant_id=None, name=f"GlobalProc_{uid}", price=Decimal("1000.00"))
    lab = models.Laboratory(tenant_id=tenant.id, name="TestLab")
    wh = Warehouse(tenant_id=tenant.id, name="Main", type="MAIN")
    # 20 syringes of 4g = 80g total, threshold = 10 -> MUST NOT be flagged as low stock!
    mat_ok = Material(
        tenant_id=tenant.id, name="Syringe Plenty", type="DIVISIBLE", base_unit="g",
        packaging_ratio=4.0, alert_threshold=10,
    )
    mat_low = Material(
        tenant_id=tenant.id, name="Gloves Low", type="NON_DIVISIBLE", base_unit="box",
        packaging_ratio=1.0, alert_threshold=5,
    )
    db.add_all([doc, patient, proc, lab, wh, mat_ok, mat_low])
    await db.flush()

    now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
    db.add(models.Treatment(
        tenant_id=tenant.id, patient_id=patient.id, doctor_id=doc.id,
        procedure=proc.name, cost=Decimal("1000.00"), discount=Decimal("200.00"), date=now_naive,
    ))
    db.add_all([
        models.LabOrder(
            tenant_id=tenant.id, laboratory_id=lab.id, patient_id=patient.id, doctor_id=doc.id,
            work_type="Crown", cost=Decimal("300.00"), status="cancelled", order_date=now_naive,
        ),
        models.LabOrder(
            tenant_id=tenant.id, laboratory_id=lab.id, patient_id=patient.id, doctor_id=doc.id,
            work_type="Crown", cost=Decimal("150.00"), status=None, order_date=now_naive,
        ),
    ])

    b_ok = Batch(tenant_id=tenant.id, material_id=mat_ok.id, batch_number=f"OK-{uid}", expiry_date=date(2030, 1, 1))
    b_low = Batch(tenant_id=tenant.id, material_id=mat_low.id, batch_number=f"LW-{uid}", expiry_date=date(2030, 1, 1))
    db.add_all([b_ok, b_low])
    await db.flush()
    for _ in range(20):
        db.add(StockItem(tenant_id=tenant.id, warehouse_id=wh.id, batch_id=b_ok.id, quantity=4.0))
    db.add(StockItem(tenant_id=tenant.id, warehouse_id=wh.id, batch_id=b_low.id, quantity=2.0))
    await db.commit()

    with patch(
        "backend.routers.analytics_ai_v2.CostEngine.calculate_procedure_cost",
        new=AsyncMock(return_value={"margin_percentage": None}),
    ):
        text = await get_detailed_analytics(db, tenant.id, days=30)

    assert "$" not in text
    assert "EGP" in text
    assert "800 EGP Rev" in text  # 1000 - 200 discount
    assert "Avg Margin: N/A" in text
    assert "150 EGP" in text  # NULL-status order included; 300 cancelled excluded
    assert "300 EGP" not in text
    assert "Gloves Low" in text
    assert "Syringe Plenty" not in text


@pytest.mark.asyncio
async def test_finance_legacy_handles_none_cost_and_margin():
    uid = _uid()
    fake_proc = SimpleNamespace(id=1, name=f"Proc_{uid}")
    fake_result = SimpleNamespace(scalars=lambda: SimpleNamespace(first=lambda: fake_proc))
    db = AsyncMock()
    db.execute.return_value = fake_result

    handler = FinanceHandler(db=db, user=SimpleNamespace(tenant_id=1, role="admin"))
    with patch(
        "backend.services.cost_engine.CostEngine.calculate_procedure_cost",
        new=AsyncMock(return_value={"total_estimated_cost": None, "current_price": 500, "margin_percentage": None}),
    ):
        res = await handler.analyze_procedure_cost({"procedure_name": fake_proc.name})

    assert "غير متاحة" in res["message"]


def test_pr3_inventory_cost_redaction_and_availability_none(client, db_session):
    uid = _uid()
    tenant = models.Tenant(name=f"PR3 RBAC {uid}", is_active=True)
    db_session.add(tenant)
    db_session.flush()

    users = {}
    for role in ("admin", "manager", "doctor", "nurse", "receptionist", "assistant"):
        u = models.User(
            username=f"{role}_{uid}", email=f"{role}_{uid}@pr3.test",
            hashed_password=get_password_hash("testpass123"), role=role,
            tenant_id=tenant.id, is_active=True,
        )
        db_session.add(u)
        db_session.flush()
        users[role] = u

    cat = MaterialCategory(tenant_id=tenant.id, name_en=f"Cat {uid}", name_ar=f"فئة {uid}")
    wh = Warehouse(tenant_id=tenant.id, name="Main", type="MAIN")
    db_session.add_all([cat, wh])
    db_session.flush()

    mat = Material(
        tenant_id=tenant.id, name="Composite", type="DIVISIBLE", base_unit="g",
        packaging_ratio=4.0, standard_price=Decimal("400.00"), category_id=cat.id,
    )
    db_session.add(mat)
    db_session.flush()
    batch = Batch(
        tenant_id=tenant.id, material_id=mat.id, batch_number=f"B-{uid}",
        expiry_date=date(2030, 1, 1), cost_per_unit=Decimal("100.00"),
    )
    db_session.add(batch)
    db_session.flush()
    si = StockItem(tenant_id=tenant.id, warehouse_id=wh.id, batch_id=batch.id, quantity=4.0)
    db_session.add(si)
    db_session.commit()

    # Open session as doctor -> cost_per_unit & standard_price must be redacted (None)
    open_res = client.post(
        "/api/v1/inventory/sessions",
        json={"stock_item_id": si.id},
        headers=_headers(users["doctor"]),
    )
    assert open_res.status_code == 200, open_res.text
    open_data = open_res.json()["data"]
    assert open_data["stock_item"]["batch"]["cost_per_unit"] is None
    assert open_data["stock_item"]["batch"]["material"]["standard_price"] is None

    # check-availability returns None (not 999/inf) for active DIVISIBLE session
    avail_res = client.post(
        "/api/v1/inventory/smart/check-availability",
        json={"materials": [{"material_id": mat.id, "quantity": 1}]},
        headers=_headers(users["doctor"]),
    )
    assert avail_res.status_code == 200, avail_res.text
    assert avail_res.json()["data"][0]["has_active_session"] is True
    assert avail_res.json()["data"][0]["available"] is None

    # All non-financial roles get redacted prices across all read endpoints (zero 500s)
    for role in ("doctor", "nurse", "receptionist", "assistant"):
        h = _headers(users[role])
        mats = client.get("/api/v1/inventory/materials", headers=h)
        assert mats.status_code == 200
        assert mats.json()["data"][0]["standard_price"] is None

        cat_mats = client.get(f"/api/v1/inventory/categories/{cat.id}/materials", headers=h)
        assert cat_mats.status_code == 200
        assert cat_mats.json()["data"][0]["standard_price"] is None

        stock = client.get("/api/v1/inventory/stock", headers=h)
        assert stock.status_code == 200
        assert stock.json()["data"][0]["standard_price"] is None

        active = client.get("/api/v1/inventory/sessions/active", headers=h)
        assert active.status_code == 200
        assert active.json()["data"][0]["stock_item"]["batch"]["cost_per_unit"] is None

        mstock = client.get(f"/api/v1/inventory/materials/{mat.id}/stock", headers=h)
        assert mstock.status_code == 200
        assert mstock.json()["data"][0]["batch"]["cost_per_unit"] is None

    # Admin & Manager see full prices
    for role in ("admin", "manager"):
        h = _headers(users[role])
        stock = client.get("/api/v1/inventory/stock", headers=h)
        assert stock.status_code == 200
        assert stock.json()["data"][0]["standard_price"] == pytest.approx(400.0)
        mstock = client.get(f"/api/v1/inventory/materials/{mat.id}/stock", headers=h)
        assert mstock.status_code == 200
        assert float(mstock.json()["data"][0]["batch"]["cost_per_unit"]) == pytest.approx(100.0)

    # Receptionist created via UsersManager with v2 module permissions (finance: write, reports: none)
    # must still have all inventory prices redacted (regression for EXPENSE_READ leak).
    import json as _json
    from backend.core.permissions import default_module_access_for_role

    recep_v2 = models.User(
        username=f"recep_v2_{uid}",
        email=f"recep_v2_{uid}@pr3.test",
        hashed_password=get_password_hash("testpass123"),
        role="receptionist",
        permissions=_json.dumps(
            {"version": 2, "modules": default_module_access_for_role("receptionist")}
        ),
        tenant_id=tenant.id,
        is_active=True,
    )
    db_session.add(recep_v2)
    db_session.commit()

    rh = _headers(recep_v2)
    assert client.get("/api/v1/inventory/materials", headers=rh).json()["data"][0]["standard_price"] is None
    assert client.get(f"/api/v1/inventory/categories/{cat.id}/materials", headers=rh).json()["data"][0]["standard_price"] is None
    assert client.get("/api/v1/inventory/stock", headers=rh).json()["data"][0]["standard_price"] is None
    assert client.get("/api/v1/inventory/sessions/active", headers=rh).json()["data"][0]["stock_item"]["batch"]["cost_per_unit"] is None
    assert client.get(f"/api/v1/inventory/materials/{mat.id}/stock", headers=rh).json()["data"][0]["batch"]["cost_per_unit"] is None

    # Malformed body on check-availability returns 422 (not 500)
    bad_avail = client.post(
        "/api/v1/inventory/smart/check-availability",
        json={"materials": [mat.id]},
        headers=_headers(users["doctor"]),
    )
    assert bad_avail.status_code == 422, bad_avail.text
