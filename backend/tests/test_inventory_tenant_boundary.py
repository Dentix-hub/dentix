from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from backend.core.tenant_context import require_tenant_id
from backend.routers import inventory as inventory_router
from backend.routers import inventory_smart as inventory_smart_router


def _result(first=None):
    result = MagicMock()
    result.scalars.return_value.first.return_value = first
    return result


def test_require_tenant_id_rejects_platform_context_without_clinic():
    with pytest.raises(HTTPException) as exc:
        require_tenant_id(SimpleNamespace(tenant_id=None))

    assert exc.value.status_code == 400
    assert "Tenant context" in exc.value.detail


def test_require_tenant_id_preserves_real_tenant():
    assert require_tenant_id(SimpleNamespace(tenant_id=42)) == 42


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("guard", "entity_id", "tenant_column"),
    [
        (inventory_router._require_material, 9, "materials.tenant_id"),
        (inventory_router._require_warehouse, 10, "warehouses.tenant_id"),
        (inventory_router._require_stock_item, 11, "stock_items.tenant_id"),
    ],
)
async def test_inventory_id_guards_scope_queries_to_tenant(guard, entity_id, tenant_column):
    db = AsyncMock()
    db.execute.return_value = _result(None)

    with pytest.raises(HTTPException) as exc:
        await guard(db, entity_id, 77)

    assert exc.value.status_code == 404
    statement = db.execute.await_args.args[0]
    rendered = str(statement)
    assert tenant_column in rendered
    assert "tenant_id" in rendered


@pytest.mark.asyncio
async def test_close_session_cannot_resolve_session_outside_current_tenant():
    db = AsyncMock()
    db.execute.return_value = _result(None)
    user = SimpleNamespace(id=3, tenant_id=77)

    with pytest.raises(HTTPException) as exc:
        await inventory_router.close_material_session(
            session_id=123,
            data=SimpleNamespace(total_consumed=None),
            db=db,
            current_user=user,
        )

    assert exc.value.status_code == 404
    statement = db.execute.await_args.args[0]
    rendered = str(statement)
    assert "stock_items.tenant_id" in rendered


@pytest.mark.asyncio
async def test_delete_weight_cannot_target_another_tenant_weight():
    db = AsyncMock()
    db.execute.return_value = _result(None)
    user = SimpleNamespace(id=3, tenant_id=77)

    with pytest.raises(HTTPException) as exc:
        await inventory_router.delete_procedure_weight(
            weight_id=321,
            db=db,
            current_user=user,
        )

    assert exc.value.status_code == 404
    statement = db.execute.await_args.args[0]
    rendered = str(statement)
    assert "procedure_material_weights.tenant_id" in rendered


@pytest.mark.asyncio
async def test_smart_availability_does_not_resolve_material_from_another_tenant():
    db = AsyncMock()
    db.execute.return_value = _result(None)
    user = SimpleNamespace(id=3, role="admin", tenant_id=77)

    response = await inventory_smart_router.check_availability(
        request_data={"materials": [{"material_id": 999, "quantity": 1}]},
        db=db,
        current_user=user,
    )

    assert response["data"][0]["status"] == "CRITICAL"
    assert response["data"][0]["message"] == "Material not found"
    assert db.execute.await_count == 1
    rendered = str(db.execute.await_args.args[0])
    assert "materials.tenant_id" in rendered


@pytest.mark.asyncio
async def test_smart_suggestions_reject_missing_tenant_context_before_service_call():
    db = AsyncMock()
    user = SimpleNamespace(id=1, role="super_admin", tenant_id=None)

    with pytest.raises(HTTPException) as exc:
        await inventory_smart_router.get_material_suggestions(
            procedure_id=10,
            db=db,
            current_user=user,
        )

    assert exc.value.status_code == 400
    db.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_learning_close_session_scopes_queries_to_session_tenant():
    from datetime import datetime, timedelta
    from decimal import Decimal
    from backend.services.inventory_learning_service import InventoryLearningService

    session_obj = SimpleNamespace(
        id=55,
        status="ACTIVE",
        opened_at=datetime(2026, 12, 1, 8, 0),
        closed_at=None,
        doctor_id=10,
        remaining_est=1.0,
        total_amount_consumed=None,
        stock_item=SimpleNamespace(
            tenant_id=77,
            quantity=36.0,
            batch=SimpleNamespace(material_id=5, cost_per_unit=Decimal("10.00")),
        ),
    )
    treatment = SimpleNamespace(id=101, procedure="Filling")
    proc = SimpleNamespace(id=201, name="Filling")
    weight = SimpleNamespace(
        procedure_id=201,
        weight=1.0,
        current_average_usage=0.0,
        sample_size=0,
    )
    usage = SimpleNamespace(
        treatment_id=101,
        weight_score=1.0,
        quantity_used=None,
        cost_calculated=None,
    )

    def _all_res(items):
        r = MagicMock()
        r.scalars.return_value.all.return_value = items
        return r

    db = AsyncMock()
    db.add = MagicMock()
    db.execute.side_effect = [
        _result(session_obj),
        _all_res([treatment]),
        _all_res([proc]),
        _all_res([weight]),
        _all_res([usage]),
        _all_res([weight]),
    ]

    service = InventoryLearningService(db)
    await service.close_session(session_id=55, total_consumed=4.0, user_id=10)

    # Verify tenant_id filter appears on weight (idx 3), usage (idx 4), and category weight (idx 5) queries
    w_sql = str(db.execute.await_args_list[3].args[0])
    u_sql = str(db.execute.await_args_list[4].args[0])
    cw_sql = str(db.execute.await_args_list[5].args[0])
    assert "procedure_material_weights.tenant_id" in w_sql
    assert "treatment_material_usages.tenant_id" in u_sql
    assert "procedure_material_weights.tenant_id" in cw_sql
    assert "materials.tenant_id" in cw_sql
    # Ensure un-opened stock is never wiped to 0
    assert session_obj.stock_item.quantity == 36.0


@pytest.mark.asyncio
async def test_validate_stock_scopes_active_session_query_to_tenant(monkeypatch):
    from backend.services import inventory_service as inv_svc_mod

    monkeypatch.setattr(inv_svc_mod, "get_tenant_timezone", AsyncMock(return_value="Africa/Cairo"))

    db = AsyncMock()
    db.execute.return_value = _result(SimpleNamespace(id=5, name="Composite", type="DIVISIBLE"))
    db.scalar = AsyncMock(side_effect=[0.0, 0])

    service = inv_svc_mod.InventoryService()
    await service.validate_stock(material_id=5, quantity=1.0, tenant_id=77, db=db)

    sess_sql = str(db.scalar.await_args_list[0].args[0])
    sum_sql = str(db.scalar.await_args_list[1].args[0])
    assert "material_sessions.tenant_id" in sess_sql
    assert "stock_items.tenant_id" in sess_sql
    assert "batches.tenant_id" in sess_sql
    assert "batches.expiry_date" in sess_sql
    assert "batches.expiry_date" in sum_sql
