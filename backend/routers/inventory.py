import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, selectinload
from sqlalchemy import or_, select, delete
from typing import List

from .. import schemas, models
from ..database import get_async_db
from ..core.permissions import require_permission, resolve_user_permissions, Permission
from ..core.tenant_context import require_tenant_id
from ..services.inventory_service import MaterialLockedError, inventory_service
from backend.utils.tenant_time import utc_now_naive
from backend.core.response import StandardResponse, success_response
from ..models import inventory as inv_models
from ..models import clinical as clinical_models

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/inventory", tags=["Inventory"])


def _can_view_inventory_costs(user) -> bool:
    perms = resolve_user_permissions(user)
    return Permission.REPORT_READ in perms


def _redact_material_read(material, can_view_costs: bool):
    if can_view_costs:
        return material
    return schemas.inventory.MaterialRead.model_validate(material).model_copy(
        update={"standard_price": None}
    )


def _redact_stock_summary(summary: schemas.inventory.MaterialStockSummary, can_view_costs: bool):
    if can_view_costs:
        return summary
    return summary.model_copy(update={"standard_price": None})


def _redact_stock_item_read(item, can_view_costs: bool):
    if can_view_costs:
        return item
    parsed = schemas.inventory.StockItemRead.model_validate(item)
    if parsed.batch is None:
        return parsed
    redacted_mat = (
        parsed.batch.material.model_copy(update={"standard_price": None})
        if parsed.batch.material is not None
        else None
    )
    redacted_batch = parsed.batch.model_copy(
        update={"cost_per_unit": None, "material": redacted_mat}
    )
    return parsed.model_copy(update={"batch": redacted_batch})


def _redact_session_read(session, can_view_costs: bool):
    if can_view_costs:
        return session
    parsed = schemas.inventory.MaterialSessionRead.model_validate(session)
    if parsed.stock_item is None:
        return parsed
    return parsed.model_copy(
        update={"stock_item": _redact_stock_item_read(parsed.stock_item, False)}
    )


async def _require_material(db: AsyncSession, material_id: int, tenant_id: int):
    material = (await db.execute(
        select(inv_models.Material).where(
            inv_models.Material.id == material_id,
            inv_models.Material.tenant_id == tenant_id,
            inv_models.Material.is_deleted == False,  # noqa: E712
        )
    )).scalars().first()
    if not material:
        raise HTTPException(status_code=404, detail="Material not found")
    return material


async def _require_warehouse(db: AsyncSession, warehouse_id: int, tenant_id: int):
    warehouse = (await db.execute(
        select(inv_models.Warehouse).where(
            inv_models.Warehouse.id == warehouse_id,
            inv_models.Warehouse.tenant_id == tenant_id,
        )
    )).scalars().first()
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse not found")
    return warehouse


async def _require_stock_item(db: AsyncSession, stock_item_id: int, tenant_id: int):
    stock_item = (await db.execute(
        select(inv_models.StockItem).where(
            inv_models.StockItem.id == stock_item_id,
            inv_models.StockItem.tenant_id == tenant_id,
        )
    )).scalars().first()
    if not stock_item:
        raise HTTPException(status_code=404, detail="Stock item not found")
    return stock_item


# --- WAREHOUSES ---
@router.post("/warehouses", response_model=StandardResponse[schemas.inventory.WarehouseRead])
async def create_warehouse(
    warehouse: schemas.inventory.WarehouseCreate,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.INVENTORY_MANAGE)),
):
    """Create a new Warehouse"""
    tenant_id = require_tenant_id(current_user)
    res = await inventory_service.create_warehouse(warehouse, tenant_id, db)
    return success_response(data=res, message="Warehouse created")


@router.get("/warehouses", response_model=StandardResponse[List[schemas.inventory.WarehouseRead]])
async def get_warehouses(
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.INVENTORY_READ)),
):
    tenant_id = require_tenant_id(current_user)
    res = await inventory_service.get_warehouses(tenant_id, db)
    return success_response(data=res)


@router.delete("/warehouses/{warehouse_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_warehouse(
    warehouse_id: int,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.INVENTORY_MANAGE)),
):
    """Delete a warehouse (must be empty)"""
    tenant_id = require_tenant_id(current_user)
    try:
        await inventory_service.delete_warehouse(warehouse_id, tenant_id, db)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


# --- MATERIAL CATEGORIES ---
@router.post("/categories", response_model=StandardResponse[schemas.inventory.MaterialCategoryOut])
async def create_material_category(
    category: schemas.inventory.MaterialCategoryCreate,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.INVENTORY_MANAGE)),
):
    """Create a new material category for the current clinic"""
    tenant_id = require_tenant_id(current_user)
    result = await inventory_service.create_material_category(category, tenant_id, db)
    return success_response(data=result, message="Category ready")


@router.get("/categories", response_model=StandardResponse[List[schemas.inventory.MaterialCategoryOut]])
async def get_material_categories(
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.INVENTORY_READ)),
):
    """Get the current clinic's material categories plus shared global categories"""
    tenant_id = require_tenant_id(current_user)
    stmt = select(inv_models.MaterialCategory).where(
        or_(
            inv_models.MaterialCategory.tenant_id == tenant_id,
            inv_models.MaterialCategory.tenant_id.is_(None),
        )
    ).order_by(inv_models.MaterialCategory.id)
    categories = (await db.execute(stmt)).scalars().all()
    return success_response(data=categories)


@router.get("/categories/{category_id}/materials", response_model=StandardResponse[List[schemas.inventory.MaterialRead]])
async def get_category_materials(
    category_id: int,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.INVENTORY_READ)),
):
    """Get clinic materials in a specific category"""
    tenant_id = require_tenant_id(current_user)
    stmt = (
        select(inv_models.Material)
        .options(joinedload(inv_models.Material.category))
        .where(
            inv_models.Material.category_id == category_id,
            inv_models.Material.tenant_id == tenant_id,
            inv_models.Material.is_deleted == False,  # noqa: E712
        )
    )
    materials = (await db.execute(stmt)).scalars().all()
    can_view = _can_view_inventory_costs(current_user)
    return success_response(data=[_redact_material_read(m, can_view) for m in materials])


# --- MATERIALS ---
@router.post("/materials", response_model=StandardResponse[schemas.inventory.MaterialRead])
async def create_material(
    material: schemas.inventory.MaterialCreate,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.INVENTORY_MANAGE)),
):
    tenant_id = require_tenant_id(current_user)
    try:
        res = await inventory_service.create_material(material, tenant_id, db)
        return success_response(data=res, message="Material created")
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.get("/materials", response_model=StandardResponse[List[schemas.inventory.MaterialRead]])
async def get_materials(
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.INVENTORY_READ)),
):
    tenant_id = require_tenant_id(current_user)
    res = await inventory_service.get_materials(tenant_id, db)
    can_view = _can_view_inventory_costs(current_user)
    return success_response(data=[_redact_material_read(m, can_view) for m in res])


@router.put("/materials/{material_id}", response_model=StandardResponse[schemas.inventory.MaterialRead])
async def update_material(
    material_id: int,
    data: schemas.inventory.MaterialUpdate,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.INVENTORY_MANAGE)),
):
    """Update material details"""
    tenant_id = require_tenant_id(current_user)
    try:
        res = await inventory_service.update_material(material_id, data, tenant_id, db)
        return success_response(data=res, message="Material updated")
    except MaterialLockedError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.delete("/materials/{material_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_material(
    material_id: int,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.INVENTORY_MANAGE)),
):
    """Delete material if no stock/history exists"""
    tenant_id = require_tenant_id(current_user)
    try:
        await inventory_service.delete_material(material_id, tenant_id, db)
    except ValueError as e:
        detail = str(e)
        code = status.HTTP_404_NOT_FOUND if detail == "Material not found" else status.HTTP_409_CONFLICT
        raise HTTPException(status_code=code, detail=detail)
    except Exception as e:
        await db.rollback()
        logger.error(f"delete_material failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Delete failed: {str(e)}")


# --- STOCK ---
@router.get("/stock", response_model=StandardResponse[List[schemas.inventory.MaterialStockSummary]])
async def get_stock_summary(
    warehouse_id: int = None,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.INVENTORY_READ)),
):
    """Get stock summary grouped by material"""
    tenant_id = require_tenant_id(current_user)
    if warehouse_id is not None:
        await _require_warehouse(db, warehouse_id, tenant_id)
    res = await inventory_service.get_material_stock_summary(tenant_id, warehouse_id, db)
    can_view = _can_view_inventory_costs(current_user)
    return success_response(data=[_redact_stock_summary(r, can_view) for r in res])


@router.post("/receive", response_model=StandardResponse[schemas.inventory.StockItemRead])
async def receive_stock(
    data: schemas.inventory.StockReceiveRequest,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.INVENTORY_MANAGE)),
):
    """Receive new stock (Purchase)"""
    tenant_id = require_tenant_id(current_user)
    await _require_material(db, data.material_id, tenant_id)
    await _require_warehouse(db, data.warehouse_id, tenant_id)
    try:
        res = await inventory_service.add_stock(
            material_id=data.material_id,
            warehouse_id=data.warehouse_id,
            batch_data=data.batch,
            quantity=data.quantity,
            tenant_id=tenant_id,
            user_id=current_user.id,
            db=db,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return success_response(data=res, message="Stock received")


@router.post("/consume", response_model=StandardResponse[dict])
async def consume_stock(
    items: List[schemas.inventory.ConsumptionItem],
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.INVENTORY_MANAGE)),
):
    """Consumes multiple items."""
    total_movements = 0
    tenant_id = require_tenant_id(current_user)

    for item in items:
        await _require_material(db, item.material_id, tenant_id)
        try:
            movements = await inventory_service.consume_stock(
                material_id=item.material_id,
                quantity=item.quantity,
                tenant_id=tenant_id,
                user_id=current_user.id,
                batch_id=item.batch_id,
                patient_id=item.patient_id,
                db=db,
            )
            total_movements += len(movements)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

    return success_response(data={"movements_count": total_movements}, message="Stock consumed")


@router.get("/alerts/expiry", response_model=StandardResponse[List[dict]])
async def get_expiry_alerts(
    days: int = 30,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.INVENTORY_READ)),
):
    """Get batches expiring within 'days' (default 30)."""
    tenant_id = require_tenant_id(current_user)
    res = await inventory_service.get_expiry_alerts(tenant_id, days=days, db=db)
    return success_response(data=res)


@router.post("/transfer", response_model=StandardResponse[schemas.inventory.StockMovementRead])
async def transfer_stock(
    data: schemas.inventory.StockTransferRequest,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.INVENTORY_MANAGE)),
):
    """Transfer stock between warehouses"""
    tenant_id = require_tenant_id(current_user)
    await _require_stock_item(db, data.stock_item_id, tenant_id)
    await _require_warehouse(db, data.target_warehouse_id, tenant_id)
    try:
        move = await inventory_service.transfer_stock(
            stock_item_id=data.stock_item_id,
            target_warehouse_id=data.target_warehouse_id,
            quantity=data.quantity,
            tenant_id=tenant_id,
            user_id=current_user.id,
            db=db,
        )
        return success_response(data=move, message="Stock transferred")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


from ..services.inventory_learning_service import InventoryLearningService


@router.post("/sessions", response_model=StandardResponse[schemas.inventory.MaterialSessionRead])
async def open_session(
    data: schemas.inventory.MaterialSessionCreate,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(
        require_permission(Permission.INVENTORY_MANAGE, Permission.INVENTORY_SESSION_USE)
    ),
):
    """Open a new material session (Explicit Approval)"""
    tenant_id = require_tenant_id(current_user)
    await _require_stock_item(db, data.stock_item_id, tenant_id)
    try:
        session = await inventory_service.open_session(data.stock_item_id, current_user.id, db=db)
        # Re-load with the relations MaterialSessionRead serializes; lazy-loading them
        # after commit raises under async SQLAlchemy (false 'Internal server error').
        loaded = (await db.execute(
            select(inv_models.MaterialSession)
            .options(
                joinedload(inv_models.MaterialSession.stock_item)
                .joinedload(inv_models.StockItem.batch)
                .joinedload(inv_models.Batch.material)
                .joinedload(inv_models.Material.category),
                joinedload(inv_models.MaterialSession.stock_item)
                .joinedload(inv_models.StockItem.warehouse),
            )
            .where(inv_models.MaterialSession.id == session.id)
            .execution_options(populate_existing=True)
        )).unique().scalars().first()
        can_view = _can_view_inventory_costs(current_user)
        return success_response(
            data=_redact_session_read(loaded or session, can_view),
            message="Session opened",
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/sessions/{session_id}/close", response_model=StandardResponse[dict])
async def close_material_session(
    session_id: int,
    data: schemas.inventory.SessionCloseRequest,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(
        require_permission(Permission.INVENTORY_MANAGE, Permission.INVENTORY_SESSION_USE)
    ),
):
    """Close a material session."""
    tenant_id = require_tenant_id(current_user)
    try:
        stmt_sess = (
            select(inv_models.MaterialSession)
            .options(
                joinedload(inv_models.MaterialSession.stock_item)
                .joinedload(inv_models.StockItem.batch)
                .joinedload(inv_models.Batch.material)
            )
            .join(inv_models.StockItem)
            .where(
                inv_models.MaterialSession.id == session_id,
                inv_models.StockItem.tenant_id == tenant_id,
            )
        )
        result = await db.execute(stmt_sess)
        session = result.scalars().first()

        if not session:
            raise HTTPException(status_code=404, detail="Session not found")

        if session.status == "CLOSED":
            return success_response(data={
                "success": True,
                "message": "Session already closed",
                "already_closed": True,
            })

        material = (
            session.stock_item.batch.material
            if session.stock_item and session.stock_item.batch
            else None
        )
        material_type = material.type if material else "NON_DIVISIBLE"

        if material_type == "DIVISIBLE":
            total_consumed = data.total_consumed
            if total_consumed is None:
                total_consumed = material.packaging_ratio if material else 1.0

            learning_service = InventoryLearningService(db)
            await learning_service.close_session(session_id, float(total_consumed), current_user.id)

            remaining = session.stock_item.quantity if session.stock_item else 0
            return success_response(data={
                "success": True,
                "message": "جلسة المادة القابلة للتجزئة تم إغلاقها - العبوة استهلكت بالكامل",
                "material_type": "DIVISIBLE",
                "total_consumed": total_consumed,
                "remaining": remaining,
            })
        else:
            session.status = "CLOSED"
            session.closed_at = utc_now_naive()

            disposal_reason = (data.disposal_reason or "").strip() or None
            if disposal_reason:
                session.is_disposed = True
                session.disposal_reason = disposal_reason
                if (
                    material_type == "REUSABLE"
                    and session.stock_item
                    and session.stock_item.quantity >= 1
                ):
                    session.stock_item.quantity -= 1
                    db.add(
                        inv_models.StockMovement(
                            tenant_id=tenant_id,
                            stock_item_id=session.stock_item.id,
                            change_amount=-1,
                            reason="DISPOSAL",
                            performed_by=current_user.id,
                        )
                    )

            remaining = session.stock_item.quantity if session.stock_item else 0
            await db.commit()

            return success_response(data={
                "success": True,
                "message": f"تم إغلاق الجلسة - المتبقي: {remaining} وحدة",
                "material_type": material_type,
                "remaining": remaining,
                "is_disposed": bool(session.is_disposed),
                "disposal_reason": session.disposal_reason,
            })

    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.exception("An exception occurred", exc_info=True)
        raise HTTPException(status_code=500, detail=f"System Error: {str(e)}")


@router.get(
    "/sessions/active", response_model=StandardResponse[List[schemas.inventory.MaterialSessionRead]]
)
async def get_active_sessions(
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.INVENTORY_READ)),
):
    """Get all active sessions for current tenant"""
    tenant_id = require_tenant_id(current_user)

    stmt = (
        select(inv_models.MaterialSession)
        .options(
            joinedload(inv_models.MaterialSession.stock_item)
            .joinedload(inv_models.StockItem.batch)
            .joinedload(inv_models.Batch.material)
            .joinedload(inv_models.Material.category),
            joinedload(inv_models.MaterialSession.stock_item)
            .joinedload(inv_models.StockItem.warehouse)
        )
        .join(inv_models.StockItem)
        .where(
            inv_models.MaterialSession.status == "ACTIVE",
            inv_models.StockItem.tenant_id == tenant_id,
        )
    )
    result = await db.execute(stmt)
    sessions = result.scalars().all()
    can_view = _can_view_inventory_costs(current_user)
    return success_response(data=[_redact_session_read(s, can_view) for s in sessions])


@router.delete("/weights/{weight_id}", status_code=204)
async def delete_procedure_weight(
    weight_id: int,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.INVENTORY_MANAGE)),
):
    """Delete a procedure material weight rule"""
    tenant_id = require_tenant_id(current_user)
    stmt = select(inv_models.ProcedureMaterialWeight).where(
        inv_models.ProcedureMaterialWeight.id == weight_id,
        inv_models.ProcedureMaterialWeight.tenant_id == tenant_id,
    )
    result = await db.execute(stmt)
    weight = result.scalars().first()

    if not weight:
        raise HTTPException(status_code=404, detail="Weight not found")

    await db.delete(weight)
    await db.commit()
    return None


@router.post("/weights", response_model=StandardResponse[schemas.inventory.ProcedureWeightRead])
async def set_procedure_weight(
    data: schemas.inventory.ProcedureWeightUpdate,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.INVENTORY_MANAGE)),
):
    """Set weight for a procedure/material pair"""
    tenant_id = require_tenant_id(current_user)
    await _require_material(db, data.material_id, tenant_id)

    stmt_proc = select(clinical_models.Procedure).where(
        clinical_models.Procedure.name == data.procedure_name,
        or_(
            clinical_models.Procedure.tenant_id == tenant_id,
            clinical_models.Procedure.tenant_id.is_(None)
        )
    )
    proc = (await db.execute(stmt_proc)).scalars().first()

    if not proc:
        raise HTTPException(status_code=404, detail=f"Procedure '{data.procedure_name}' not found")

    stmt_weight = select(inv_models.ProcedureMaterialWeight).where(
        inv_models.ProcedureMaterialWeight.procedure_id == proc.id,
        inv_models.ProcedureMaterialWeight.material_id == data.material_id,
        inv_models.ProcedureMaterialWeight.tenant_id == tenant_id,
    ).options(
        selectinload(inv_models.ProcedureMaterialWeight.procedure),
        selectinload(inv_models.ProcedureMaterialWeight.category)
    )
    weight_obj = (await db.execute(stmt_weight)).scalars().first()

    if weight_obj:
        weight_obj.weight = data.weight
    else:
        weight_obj = inv_models.ProcedureMaterialWeight(
            tenant_id=tenant_id,
            procedure_id=proc.id,
            material_id=data.material_id,
            weight=data.weight,
        )
        db.add(weight_obj)

    await db.commit()
    stmt_refreshed = select(inv_models.ProcedureMaterialWeight).where(
        inv_models.ProcedureMaterialWeight.id == weight_obj.id
    ).options(
        selectinload(inv_models.ProcedureMaterialWeight.procedure),
        selectinload(inv_models.ProcedureMaterialWeight.category)
    )
    weight_obj = (await db.execute(stmt_refreshed)).scalars().first()
    return success_response(data=weight_obj, message="Procedure weight updated")


@router.get("/weights", response_model=StandardResponse[List[schemas.inventory.ProcedureWeightRead]])
async def get_procedure_weights(
    material_id: int = None,
    procedure_id: int = None,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.INVENTORY_READ)),
):
    """Get all procedure weights (filter by material OR procedure)"""
    tenant_id = require_tenant_id(current_user)
    stmt = select(inv_models.ProcedureMaterialWeight).where(
        or_(
            inv_models.ProcedureMaterialWeight.tenant_id == tenant_id,
            inv_models.ProcedureMaterialWeight.tenant_id.is_(None),
        )
    ).options(
        selectinload(inv_models.ProcedureMaterialWeight.procedure),
        selectinload(inv_models.ProcedureMaterialWeight.category)
    )

    if material_id:
        await _require_material(db, material_id, tenant_id)
        stmt = stmt.where(inv_models.ProcedureMaterialWeight.material_id == material_id)

    if procedure_id:
        stmt = stmt.where(inv_models.ProcedureMaterialWeight.procedure_id == procedure_id)

    result = await db.execute(stmt)
    weights = result.scalars().all()
    return success_response(data=weights)


@router.get(
    "/materials/{material_id}/stock",
    response_model=StandardResponse[List[schemas.inventory.StockItemRead]],
)
async def get_material_stock(
    material_id: int,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.INVENTORY_READ)),
):
    """Get all stock items for a material"""
    tenant_id = require_tenant_id(current_user)
    await _require_material(db, material_id, tenant_id)

    subquery = select(inv_models.MaterialSession.stock_item_id).where(
        inv_models.MaterialSession.status == "ACTIVE"
    )

    stmt = (
        select(inv_models.StockItem)
        .options(
            joinedload(inv_models.StockItem.batch)
            .joinedload(inv_models.Batch.material)
            .joinedload(inv_models.Material.category),
            joinedload(inv_models.StockItem.warehouse),
        )
        .join(inv_models.Batch)
        .where(
            inv_models.Batch.material_id == material_id,
            inv_models.StockItem.tenant_id == tenant_id,
            or_(
                inv_models.StockItem.quantity > 0,
                inv_models.StockItem.id.in_(subquery)
            )
        )
    )
    result = await db.execute(stmt)
    items = result.scalars().all()
    can_view = _can_view_inventory_costs(current_user)
    return success_response(data=[_redact_stock_item_read(i, can_view) for i in items])


@router.post("/waste", response_model=StandardResponse[schemas.inventory.StockMovementRead])
async def record_inventory_waste(
    stock_item_id: int,
    quantity: float,
    notes: str,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.INVENTORY_MANAGE)),
):
    """Record wasted base units with unit cost snapshot."""
    tenant_id = require_tenant_id(current_user)
    try:
        move = await inventory_service.record_waste(
            stock_item_id=stock_item_id,
            quantity=quantity,
            reason_notes=notes,
            tenant_id=tenant_id,
            user_id=current_user.id,
            db=db,
        )
        return success_response(data=move, message="Waste recorded")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/adjustments", response_model=StandardResponse[schemas.inventory.StockMovementRead])
async def record_inventory_count_correction(
    stock_item_id: int,
    delta_quantity: float,
    notes: str,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.INVENTORY_MANAGE)),
):
    """Record an auditable physical count correction in base units."""
    tenant_id = require_tenant_id(current_user)
    try:
        move = await inventory_service.record_count_correction(
            stock_item_id=stock_item_id,
            delta_quantity=delta_quantity,
            reason_notes=notes,
            tenant_id=tenant_id,
            user_id=current_user.id,
            db=db,
        )
        return success_response(data=move, message="Count correction recorded")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
