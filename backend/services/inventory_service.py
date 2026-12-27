from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload
from typing import Iterable, List, Optional, Tuple
from datetime import datetime, timezone, timedelta
from decimal import Decimal, ROUND_HALF_UP
from sqlalchemy import func, select, or_, case, text
from sqlalchemy.exc import IntegrityError
import inspect
import logging

from backend.core.money import as_decimal, quantize_money

_QTY_QUANT = Decimal("0.0001")


def _as_qty(value: object) -> Decimal:
    """Convert any numeric value to exact 4-decimal base-unit quantity."""
    if value is None:
        return Decimal("0.0000")
    if isinstance(value, Decimal):
        return value.quantize(_QTY_QUANT, rounding=ROUND_HALF_UP)
    return Decimal(str(value)).quantize(_QTY_QUANT, rounding=ROUND_HALF_UP)

from backend import schemas, models
from backend.services.tenant_time_service import get_tenant_timezone
from backend.utils.tenant_time import (
    clinic_local_now_naive,
    tenant_local_date,
    utc_now_naive,
)

logger = logging.getLogger(__name__)
from backend.models.inventory import (
    Warehouse,
    Material,
    Batch,
    StockItem,
    MaterialCategory,
    MaterialSession,
    StockMovement,
)
from backend.models.financial import Expense


class MaterialLockedError(ValueError):
    """Raised when attempting to modify immutable material attributes after history exists."""


class InventoryService:
    def __init__(self, db: AsyncSession = None, tenant_id: int = None):
        self.db = db
        self.tenant_id = tenant_id

    def _get_db(self, db: AsyncSession):
        result = db or self.db
        if result is None:
            raise RuntimeError("No database session provided to InventoryService. Please pass db parameter to method calls.")
        return result

    @staticmethod
    def _is_postgres(db: AsyncSession) -> bool:
        bind = getattr(db, "bind", None)
        if bind is None:
            sync_sess = getattr(db, "sync_session", None)
            bind = getattr(sync_sess, "bind", None) if sync_sess is not None else None
        dialect = getattr(bind, "dialect", None) if bind is not None else None
        return getattr(dialect, "name", None) == "postgresql"

    async def _lock_material_set(
        self, db: AsyncSession, tenant_id: int, material_ids: Iterable[int]
    ) -> None:
        """Acquire deterministic sorted PG advisory locks for an entire material set."""
        if not self._is_postgres(db):
            return
        for mid in sorted({int(m) for m in material_ids if m is not None}):
            await db.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"),
                {"lock_key": f"inv_mat:{tenant_id}:{mid}"},
            )

    async def _lock_transfer_destination(
        self, db: AsyncSession, tenant_id: int, warehouse_id: int, batch_id: int
    ) -> None:
        """Serialize destination StockItem creation/updates per (tenant, warehouse, batch)."""
        if not self._is_postgres(db):
            return
        await db.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"),
            {"lock_key": f"inv_dest:{tenant_id}:{int(warehouse_id)}:{int(batch_id)}"},
        )

    async def _lock_stock_item(
        self, db: AsyncSession, tenant_id: int, stock_item_id: int
    ) -> Optional[StockItem]:
        stmt = (
            select(StockItem)
            .options(joinedload(StockItem.batch).joinedload(Batch.material))
            .where(StockItem.id == stock_item_id, StockItem.tenant_id == tenant_id)
            .execution_options(populate_existing=True)
        )
        if self._is_postgres(db):
            stmt = stmt.with_for_update(of=StockItem)
        return (await db.execute(stmt)).scalars().first()

    async def ensure_commercial_writes_enabled(self, tenant_id: int, db: AsyncSession = None) -> None:
        """Enforce commercial entitlement for inventory mutations."""
        from fastapi import HTTPException
        from sqlalchemy.orm import selectinload
        from backend import models
        from backend.core.config import get_subscription_enforcement_mode
        from backend.core.commercial_registry import CapabilityKey
        from backend.services.entitlement_service import EntitlementService

        mode = get_subscription_enforcement_mode()
        if mode in {"off", "observe"}:
            return
        tid = tenant_id or self.tenant_id
        session = self._get_db(db)
        if not tid or not hasattr(session, "execute"):
            return
        stmt = (
            select(models.Tenant)
            .options(selectinload(models.Tenant.subscription_plan))
            .where(models.Tenant.id == tid)
        )
        res = await session.execute(stmt)
        tenant = res.scalar_one_or_none()
        if tenant:
            emergency_restrictions, commercial_overrides = (
                await EntitlementService.async_resolve_restrictions_and_overrides(
                    session, tid
                )
            )
            eval_res = EntitlementService.evaluate_tenant_entitlements(
                tenant,
                override_mode=mode,
                emergency_restrictions=emergency_restrictions,
                commercial_overrides=commercial_overrides,
            )
            inv_dec = eval_res.commercial_decisions.get(CapabilityKey.INVENTORY.value, {})
            if not inv_dec.get("allowed", True):
                detail_msg = (
                    inv_dec.get("explanation_ar")
                    or inv_dec.get("explanation_en")
                    or eval_res.reason
                    or "خاصية المخزون والمواد الطبية غير مفعلة في باقة اشتراك العيادة."
                )
                raise HTTPException(status_code=403, detail=detail_msg)

    # --- WAREHOUSE ---
    async def create_warehouse(
        self, data: schemas.WarehouseCreate, tenant_id: int, db: AsyncSession = None
    ) -> Warehouse:
        await self.ensure_commercial_writes_enabled(tenant_id, db)
        db = self._get_db(db)
        wh = Warehouse(**data.model_dump(), tenant_id=tenant_id)
        db.add(wh)
        await db.commit()
        await db.refresh(wh)
        return wh

    async def get_warehouses(self, tenant_id: int, db: AsyncSession = None) -> List[Warehouse]:
        db = self._get_db(db)
        stmt = select(Warehouse).where(Warehouse.tenant_id == tenant_id)
        result = await db.execute(stmt)
        return list(result.scalars().all())

    async def delete_warehouse(self, warehouse_id: int, tenant_id: int, db: AsyncSession = None):
        """
        Delete warehouse if empty (no stock, no sessions active or closed, no stock movements).
        """
        await self.ensure_commercial_writes_enabled(tenant_id, db)
        db = self._get_db(db)
        stmt = select(Warehouse).where(Warehouse.id == warehouse_id, Warehouse.tenant_id == tenant_id)
        wh = (await db.execute(stmt)).scalars().first()
        if not wh:
            raise ValueError("Warehouse not found")

        # Check for active stock (with tenant isolation)
        stmt_stock = select(func.count(StockItem.id)).where(
            StockItem.warehouse_id == warehouse_id,
            StockItem.quantity > 0,
            StockItem.tenant_id == tenant_id
        )
        has_stock = (await db.scalar(stmt_stock) or 0) > 0

        if has_stock:
            raise ValueError(
                "Cannot delete warehouse with active stock. Please move or consume stock first."
            )

        # Check for any MaterialSession (ACTIVE or CLOSED) referencing stock items in this warehouse
        stmt_sessions = (
            select(func.count(MaterialSession.id))
            .join(StockItem, StockItem.id == MaterialSession.stock_item_id)
            .where(
                StockItem.warehouse_id == warehouse_id,
                StockItem.tenant_id == tenant_id,
                MaterialSession.tenant_id == tenant_id,
            )
        )
        if (await db.scalar(stmt_sessions) or 0) > 0:
            raise ValueError(
                "Cannot delete warehouse with existing material session history."
            )

        # Check for any StockMovement referencing stock items in this warehouse
        stmt_movements = (
            select(func.count(StockMovement.id))
            .join(StockItem, StockItem.id == StockMovement.stock_item_id)
            .where(
                StockItem.warehouse_id == warehouse_id,
                StockItem.tenant_id == tenant_id,
                StockMovement.tenant_id == tenant_id,
            )
        )
        if (await db.scalar(stmt_movements) or 0) > 0:
            raise ValueError(
                "Cannot delete warehouse with existing stock movement history."
            )

        # Delete empty stock items (cleanup, tenant-scoped)
        from sqlalchemy import delete
        stmt_del = delete(StockItem).where(
            StockItem.warehouse_id == warehouse_id,
            StockItem.tenant_id == tenant_id,
        )
        await db.execute(stmt_del)

        await db.delete(wh)
        await db.commit()
        return True

    async def _get_material_ids_with_history(
        self, tenant_id: int, material_ids: List[int], db: AsyncSession
    ) -> set[int]:
        if not material_ids:
            return set()
        stmt_moves = (
            select(Batch.material_id.distinct())
            .join(StockItem, StockItem.batch_id == Batch.id)
            .join(StockMovement, StockMovement.stock_item_id == StockItem.id)
            .where(
                StockMovement.tenant_id == tenant_id,
                StockItem.tenant_id == tenant_id,
                Batch.tenant_id == tenant_id,
                Batch.material_id.in_(material_ids),
            )
        )
        stmt_sessions = (
            select(Batch.material_id.distinct())
            .join(StockItem, StockItem.batch_id == Batch.id)
            .join(MaterialSession, MaterialSession.stock_item_id == StockItem.id)
            .where(
                MaterialSession.tenant_id == tenant_id,
                StockItem.tenant_id == tenant_id,
                Batch.tenant_id == tenant_id,
                Batch.material_id.in_(material_ids),
            )
        )
        move_ids = set((await db.execute(stmt_moves)).scalars().all())
        sess_ids = set((await db.execute(stmt_sessions)).scalars().all())
        return move_ids | sess_ids

    # --- MATERIAL ---
    async def _validate_material_category(
        self, category_id: Optional[int], tenant_id: int, db: AsyncSession
    ) -> None:
        if category_id is None:
            return
        allowed = (
            await db.execute(
                select(MaterialCategory.id).where(
                    MaterialCategory.id == category_id,
                    or_(
                        MaterialCategory.tenant_id == tenant_id,
                        MaterialCategory.tenant_id.is_(None),
                    ),
                )
            )
        ).scalar_one_or_none()
        if allowed is None:
            raise ValueError("Material category not found")

    async def create_material_category(
        self,
        data: schemas.inventory.MaterialCategoryCreate,
        tenant_id: int,
        db: AsyncSession = None,
    ) -> MaterialCategory:
        await self.ensure_commercial_writes_enabled(tenant_id, db)
        db = self._get_db(db)
        existing = (
            await db.execute(
                select(MaterialCategory).where(
                    func.lower(MaterialCategory.name_en) == data.name_en.strip().lower(),
                    or_(
                        MaterialCategory.tenant_id == tenant_id,
                        MaterialCategory.tenant_id.is_(None),
                    ),
                )
            )
        ).scalars().first()
        if existing:
            return existing

        category = MaterialCategory(**data.model_dump(), tenant_id=tenant_id)
        db.add(category)
        await db.commit()
        await db.refresh(category)
        return category

    async def create_material(
        self, data: schemas.MaterialCreate, tenant_id: int, db: AsyncSession = None
    ) -> Material:
        await self.ensure_commercial_writes_enabled(tenant_id, db)
        db = self._get_db(db)
        await self._validate_material_category(data.category_id, tenant_id, db)
        mat = Material(**data.model_dump(), tenant_id=tenant_id)
        db.add(mat)
        await db.commit()
        stmt = (
            select(Material)
            .options(joinedload(Material.category))
            .where(Material.id == mat.id, Material.tenant_id == tenant_id)
        )
        return (await db.execute(stmt)).scalars().first()

    async def get_materials(self, tenant_id: int, db: AsyncSession = None) -> List[Material]:
        db = self._get_db(db)
        stmt = (
            select(Material)
            .options(joinedload(Material.category))
            .where(Material.tenant_id == tenant_id, Material.is_deleted == False)  # noqa: E712
        )
        result = await db.execute(stmt)
        materials = list(result.scalars().all())
        history_ids = await self._get_material_ids_with_history(
            tenant_id, [m.id for m in materials], db
        )
        for mat in materials:
            mat.has_history = mat.id in history_ids
        return materials

    async def update_material(
        self,
        material_id: int,
        data: schemas.MaterialUpdate,
        tenant_id: int,
        db: AsyncSession = None,
    ) -> Material:
        await self.ensure_commercial_writes_enabled(tenant_id, db)
        db = self._get_db(db)
        stmt = select(Material).where(
            Material.id == material_id,
            Material.tenant_id == tenant_id,
            Material.is_deleted == False,  # noqa: E712
        )
        mat = (await db.execute(stmt)).scalars().first()
        if not mat:
            raise ValueError("Material not found")

        updates = data.model_dump(exclude_unset=True)
        locked_fields = ("type", "base_unit", "packaging_ratio")
        changing_locked = False
        for field in locked_fields:
            if field in updates:
                new_val = updates[field]
                old_val = getattr(mat, field)
                if field == "packaging_ratio":
                    if new_val is None or old_val is None or abs(float(new_val) - float(old_val)) > 1e-9:
                        changing_locked = True
                        break
                elif new_val != old_val:
                    changing_locked = True
                    break
        if changing_locked:
            history_ids = await self._get_material_ids_with_history(
                tenant_id, [material_id], db
            )
            if material_id in history_ids:
                raise MaterialLockedError(
                    "Cannot modify type, base_unit, or packaging_ratio for a material with stock movements or session history."
                )

        if "category_id" in updates:
            await self._validate_material_category(updates["category_id"], tenant_id, db)
        for key, value in updates.items():
            setattr(mat, key, value)

        await db.commit()
        stmt_loaded = (
            select(Material)
            .options(joinedload(Material.category))
            .where(Material.id == mat.id, Material.tenant_id == tenant_id)
        )
        loaded = (await db.execute(stmt_loaded)).scalars().first()
        if loaded is not None:
            history_ids = await self._get_material_ids_with_history(
                tenant_id, [material_id], db
            )
            loaded.has_history = material_id in history_ids
        return loaded

    # --- STOCK LOGIC ---
    async def get_material_stock_summary(
        self, tenant_id: int, warehouse_id: Optional[int] = None, db: AsyncSession = None
    ) -> List[schemas.MaterialStockSummary]:
        """
        Group by Material + Base Unit.
        Sum Quantity from StockItems.
        Count unique Batches.
        """
        db = self._get_db(db)

        # Results: (id, name, type, unit, threshold, total_qty, batch_count)
        # Note: Left Outer Join to include materials with 0 stock

        stmt = (
            select(
                Material.id,
                Material.name,
                Material.type,
                Material.brand,
                Material.base_unit,
                Material.alert_threshold,
                Material.packaging_ratio,
                Material.standard_price,
                Material.category_id,
                MaterialCategory.name_ar.label("category_ar"),
                MaterialCategory.name_en.label("category_en"),
                func.coalesce(func.sum(StockItem.quantity), 0).label("total_qty"),
                func.count(case((StockItem.quantity > 0, Batch.id), else_=None).distinct()).label("batch_count"),
            )
            .outerjoin(MaterialCategory, MaterialCategory.id == Material.category_id)
            .outerjoin(Batch, Batch.material_id == Material.id)
            .outerjoin(StockItem, StockItem.batch_id == Batch.id)
            .where(Material.tenant_id == tenant_id, Material.is_deleted == False)  # noqa: E712
        )

        if warehouse_id:
            stmt = stmt.where(StockItem.warehouse_id == warehouse_id)

        stmt = stmt.group_by(
            Material.id,
            Material.brand,
            Material.standard_price,
            MaterialCategory.name_ar,
            MaterialCategory.name_en
        )

        result = await db.execute(stmt)
        results = result.all()
        history_ids = await self._get_material_ids_with_history(
            tenant_id, [r.id for r in results], db
        )

        summary = []
        for r in results:
            qty = r.total_qty or 0
            status = "OK"
            if qty <= (r.alert_threshold or 0):
                status = "LOW"
            if qty == 0:
                status = "CRITICAL"

            summary.append(
                schemas.MaterialStockSummary(
                    material_id=r.id,
                    material_name=r.name,
                    material_type=r.type,
                    brand=r.brand,
                    unit=r.base_unit,
                    total_quantity=qty,
                    alert_status=status,
                    batches_count=r.batch_count,
                    packaging_ratio=r.packaging_ratio or 1.0,
                    standard_price=r.standard_price or 0.0,
                    alert_threshold=r.alert_threshold,
                    category_id=r.category_id,
                    category_name_ar=r.category_ar,
                    category_name_en=r.category_en,
                    has_history=(r.id in history_ids),
                )
            )

        return summary

    async def add_stock(
        self,
        material_id: int,
        warehouse_id: int,
        batch_data: schemas.BatchBase,
        quantity: float,
        tenant_id: int,
        user_id: int,
        db: AsyncSession = None,
    ) -> StockItem:
        """
        Purchase/Receive Stock.
        Creates SEPARATE StockItems for each unit so each can have its own session.
        """
        await self.ensure_commercial_writes_enabled(tenant_id, db)
        if quantity is None or quantity <= 0:
            raise ValueError("Quantity must be greater than zero")
        if not float(quantity).is_integer():
            raise ValueError(
                "Package quantity must be a whole number. Fractional packages are not allowed."
            )
        db = self._get_db(db)
        stmt_batch = select(Batch).where(
            Batch.batch_number == batch_data.batch_number,
            Batch.material_id == material_id,
            Batch.tenant_id == tenant_id,
        )
        batch = (await db.execute(stmt_batch)).scalars().first()

        if batch:
            if as_decimal(batch.cost_per_unit) != as_decimal(batch_data.cost_per_unit):
                raise ValueError(
                    "Batch already exists with a different cost_per_unit."
                )
            if batch.expiry_date != batch_data.expiry_date:
                raise ValueError(
                    "Batch already exists with a different expiry_date."
                )
        else:
            batch = Batch(
                material_id=material_id, tenant_id=tenant_id, **batch_data.model_dump()
            )
            db.add(batch)
            await db.flush()  # get ID

        # 2. Get Material for ratio and price update
        stmt_mat = select(Material).where(
            Material.id == material_id,
            Material.tenant_id == tenant_id,
            Material.is_deleted == False,  # noqa: E712
        )
        mat = (await db.execute(stmt_mat)).scalars().first()
        if not mat:
            raise ValueError("Material not found")
        ratio = mat.packaging_ratio if mat and mat.packaging_ratio > 0 else 1.0
        ratio_decimal = as_decimal(ratio)

        # Populate Reference Standard Price only if not explicitly configured (> 0)
        if batch_data.cost_per_unit > 0 and (
            mat.standard_price is None or mat.standard_price <= 0
        ):
            new_package_price = as_decimal(batch_data.cost_per_unit) * ratio_decimal
            mat.standard_price = new_package_price
            db.add(mat)

        # 3. Create SEPARATE StockItems for each package
        # Each unit gets quantity = ratio (e.g., 5g for a 5g package)
        num_packages = int(quantity)  # Number of packages to create
        created_items = []

        for i in range(num_packages):
            stock_item = StockItem(
                warehouse_id=warehouse_id,
                batch_id=batch.id,
                tenant_id=tenant_id,
                quantity=_as_qty(ratio_decimal),  # Each package starts with full base units
            )
            db.add(stock_item)
            await db.flush()

            # PR-15 (M-08 / T-045): Record movement in BASE units with unit cost snapshot.
            move = StockMovement(
                tenant_id=tenant_id,
                stock_item_id=stock_item.id,
                change_amount=_as_qty(ratio_decimal),
                unit_cost_snapshot=as_decimal(batch.cost_per_unit),
                is_legacy_unknown_ratio=False,
                reason="PURCHASE",
                performed_by=user_id,
            )
            db.add(move)
            created_items.append(stock_item)

        # 4. Add to Expenses automatically
        if batch_data.cost_per_unit > 0:
            total_cost = (
                as_decimal(batch_data.cost_per_unit)
                * ratio_decimal
                * as_decimal(quantity)
            )
            timezone_name = await get_tenant_timezone(db, tenant_id)
            expense = Expense(
                item_name=f"شراء: {mat.name}",
                cost=total_cost,
                category="مخزن",
                date=clinic_local_now_naive(timezone_name).date(),
                tenant_id=tenant_id,
                notes=f"استلام {quantity} عبوة - باتش: {batch_data.batch_number}"
            )
            db.add(expense)

        await db.commit()

        # Return the first created item with eager-loaded relationships for StockItemRead
        if created_items:
            stmt_item = (
                select(StockItem)
                .options(
                    joinedload(StockItem.warehouse),
                    joinedload(StockItem.batch)
                    .joinedload(Batch.material)
                    .joinedload(Material.category),
                )
                .where(
                    StockItem.id == created_items[0].id,
                    StockItem.tenant_id == tenant_id,
                )
            )
            return (await db.execute(stmt_item)).scalars().first()

        # Fallback: if quantity was 0 or less, return empty item
        return StockItem(
            warehouse_id=warehouse_id,
            batch_id=batch.id,
            tenant_id=tenant_id,
            quantity=0,
        )

    async def validate_stock(
        self,
        material_id: int,
        quantity: float,
        tenant_id: int,
        warehouse_id: Optional[int] = None,
        db: AsyncSession = None,
    ) -> Tuple[bool, Optional[float], str]:
        """
        Check if stock is sufficient without consuming.
        Returns: (is_sufficient, available_qty, material_name)
        """
        db = self._get_db(db)

        # Get Material Name
        stmt_mat = select(Material).where(
            Material.id == material_id,
            Material.tenant_id == tenant_id,
            Material.is_deleted == False,  # noqa: E712
        )
        mat = (await db.execute(stmt_mat)).scalars().first()
        mat_name = mat.name if mat else f"Unknown Material {material_id}"

        # Sum Quantity (Global if warehouse_id is None), excluding expired batches
        today_local = tenant_local_date(await get_tenant_timezone(db, tenant_id))
        stmt_sum = (
            select(func.coalesce(func.sum(StockItem.quantity), 0))
            .join(Batch)
            .where(
                Batch.material_id == material_id,
                Batch.tenant_id == tenant_id,
                Batch.expiry_date >= today_local,
                StockItem.quantity > 0,
                StockItem.tenant_id == tenant_id,
            )
        )

        if warehouse_id:
            stmt_sum = stmt_sum.where(StockItem.warehouse_id == warehouse_id)

        # 1. Custom Validation for Divisible Materials with Active Session
        stmt_sess = (
            select(func.count(MaterialSession.id))
            .join(StockItem)
            .join(Batch)
            .where(
                Batch.material_id == material_id,
                Batch.tenant_id == tenant_id,
                Batch.expiry_date >= today_local,
                StockItem.tenant_id == tenant_id,
                MaterialSession.tenant_id == tenant_id,
                MaterialSession.status == "ACTIVE",
            )
        )
        has_active_session = (await db.scalar(stmt_sess) or 0) > 0

        if has_active_session:
            if mat and mat.type in ("DIVISIBLE", "REUSABLE"):
                return True, None, mat_name  # Virtual availability for DIVISIBLE/REUSABLE

        total_available = await db.scalar(stmt_sum) or 0.0

        return (total_available >= quantity), total_available, mat_name

    # --- SESSION MANAGEMENT ---
    async def get_active_session(
        self, stock_item_id: int, db: AsyncSession = None
    ) -> Optional[MaterialSession]:
        db = self._get_db(db)
        stmt = select(MaterialSession).where(
            MaterialSession.stock_item_id == stock_item_id,
            MaterialSession.status == "ACTIVE",
        )
        result = await db.execute(stmt)
        return result.scalars().first()

    async def open_session(
        self, stock_item_id: int, user_id: int, patient_id: Optional[int] = None, db: AsyncSession = None, commit: bool = True
    ) -> MaterialSession:
        """
        Explicitly open a material package (Session).
        - DIVISIBLE: Requires full packaging_ratio, deducts it on open
        - NON_DIVISIBLE: Requires qty >= 1, no deduction (consumption per unit)
        """
        db = self._get_db(db)

        # Load stock_item and its batch/material relations, acquiring material -> row locks deterministically.
        pre_stmt = (
            select(Batch.material_id, StockItem.tenant_id)
            .join(Batch, StockItem.batch_id == Batch.id)
            .where(StockItem.id == stock_item_id)
        )
        pre_row = (await db.execute(pre_stmt)).first()
        if not pre_row:
            raise ValueError("Stock Item not found")
        pre_material_id, pre_tenant_id = pre_row
        await self._lock_material_set(db, pre_tenant_id, [pre_material_id])

        stmt_item = (
            select(StockItem)
            .options(joinedload(StockItem.batch).joinedload(Batch.material))
            .where(StockItem.id == stock_item_id)
            .execution_options(populate_existing=True)
        )
        if self._is_postgres(db):
            stmt_item = stmt_item.with_for_update(of=StockItem)
        stock_item = (await db.execute(stmt_item)).scalars().first()
        if not stock_item:
            raise ValueError("Stock Item not found")

        # Check existing
        existing = await self.get_active_session(stock_item_id, db)
        if existing:
            return existing

        # Reject opening expired batches
        today_local = tenant_local_date(
            await get_tenant_timezone(db, stock_item.tenant_id)
        )
        if (
            stock_item.batch
            and stock_item.batch.expiry_date
            and stock_item.batch.expiry_date < today_local
        ):
            raise ValueError("Cannot open session for an expired batch")

        # Get material info
        mat = stock_item.batch.material
        mat_type = str(mat.type if mat else "NON_DIVISIBLE").strip().upper()
        ratio = _as_qty(mat.packaging_ratio if mat and mat.packaging_ratio > 0 else 1)
        qty_now = _as_qty(stock_item.quantity)
        unit_cost = as_decimal(stock_item.batch.cost_per_unit) if stock_item.batch else None
        opened_qty_val: Optional[Decimal] = None
        remaining_val = Decimal("1.0000")

        if mat_type == "DIVISIBLE":
            # DIVISIBLE: Deduct full package ONCE on open (T-047).
            if qty_now < ratio:
                raise ValueError(
                    f"Insufficient stock to open session. Need {ratio} {mat.base_unit}, Have {qty_now}"
                )

            stock_item.quantity = qty_now - ratio
            opened_qty_val = ratio
            remaining_val = ratio

            move = StockMovement(
                tenant_id=stock_item.tenant_id,
                stock_item_id=stock_item.id,
                change_amount=-ratio,
                unit_cost_snapshot=unit_cost,
                reason="SESSION_OPEN",
                performed_by=user_id,
            )
            db.add(move)
        elif mat_type == "REUSABLE":
            # REUSABLE: Do NOT deduct identically to DIVISIBLE on open (T-047).
            if qty_now < Decimal("1.0000"):
                raise ValueError(
                    f"Insufficient stock to open reusable session. Need at least 1 unit, Have {qty_now}"
                )
            opened_qty_val = None
            remaining_val = Decimal("1.0000")
        else:
            # NON_DIVISIBLE: Just need at least 1 unit, no deduction on open.
            if qty_now < Decimal("1.0000"):
                raise ValueError(
                    f"Insufficient stock to open session. Need at least 1 unit, Have {qty_now}"
                )

        # Create Session
        session = MaterialSession(
            tenant_id=stock_item.tenant_id,
            stock_item_id=stock_item_id,
            opened_at=utc_now_naive(),
            status="ACTIVE",
            remaining_est=remaining_val,
            opened_quantity=opened_qty_val,
            waste_quantity=Decimal("0.0000"),
            doctor_id=user_id,  # Initial opener
            patient_id=patient_id,
        )
        db.add(session)
        try:
            await db.flush()
        except IntegrityError:
            await db.rollback()
            existing = await self.get_active_session(stock_item_id, db)
            if existing:
                return existing
            raise
        if commit:
            await db.commit()
            await db.refresh(session)

        return session

    async def close_material_session_manually(
        self, session_id: int, user_id: int, db: AsyncSession = None
    ):
        """
        Manual close for Divisible items (Doctor decides).
        """
        db = self._get_db(db)
        from .inventory_learning_service import InventoryLearningService

        learning_service = InventoryLearningService(db)

        stmt_sess = select(MaterialSession).where(MaterialSession.id == session_id)
        session = (await db.execute(stmt_sess)).scalars().first()
        if not session:
            raise ValueError("Session not found")

        # Let's get total usage from movements for this session window
        stmt_usage = (
            select(func.abs(func.sum(StockMovement.change_amount)))
            .where(
                StockMovement.stock_item_id == session.stock_item_id,
                StockMovement.change_amount < 0,
                StockMovement.created_at >= session.opened_at,
                StockMovement.created_at <= (session.closed_at or datetime.now(timezone.utc)),
            )
        )
        total_usage = await db.scalar(stmt_usage) or 0.0

        await learning_service.close_session(session_id, float(total_usage), user_id)
        return True

    async def consume_stock(
        self,
        material_id: int,
        quantity: float,
        tenant_id: int,
        user_id: int,
        batch_id: Optional[int] = None,
        warehouse_id: Optional[int] = None,
        auto_open: bool = False,
        reference_id: Optional[str] = None,
        patient_id: Optional[int] = None,
        db: AsyncSession = None,
        commit: bool = True,
    ) -> List[StockMovement]:
        """
        Consume material (FIFO).
        Enforces strict opening rules:
        - If item is not 'Open' (no active session), requires auto_open=True or fails.
        """
        await self.ensure_commercial_writes_enabled(tenant_id, db)
        if quantity is None or quantity <= 0:
            raise ValueError("Quantity must be greater than zero")
        db = self._get_db(db)
        await self._lock_material_set(db, tenant_id, [material_id])
        explicit_warehouse_id = warehouse_id
        preferred_clinic_wh_id = None
        if not explicit_warehouse_id:
            clinic_wh_stmt = select(Warehouse).where(
                Warehouse.tenant_id == tenant_id, Warehouse.type == "CLINIC"
            )
            clinic_wh = (await db.execute(clinic_wh_stmt)).scalars().first()
            if clinic_wh:
                preferred_clinic_wh_id = clinic_wh.id

        # 1. Validation: Non-Divisible Integer Check (SKIP if active session exists)
        stmt_mat = select(Material).where(
            Material.id == material_id,
            Material.tenant_id == tenant_id,
            Material.is_deleted == False,  # noqa: E712
        )
        mat = (await db.execute(stmt_mat)).scalars().first()
        if not mat:
            raise ValueError(f"Material {material_id} not found")

        today_local = tenant_local_date(await get_tenant_timezone(db, tenant_id))

        # Check if this material has an active session within the tenant boundary
        stmt_active_sess = (
            select(func.count(MaterialSession.id))
            .join(StockItem)
            .join(Batch)
            .where(
                Batch.material_id == material_id,
                Batch.tenant_id == tenant_id,
                Batch.expiry_date >= today_local,
                StockItem.tenant_id == tenant_id,
                MaterialSession.tenant_id == tenant_id,
                MaterialSession.status == "ACTIVE",
            )
        )

        # If patient_id is provided, prioritize sessions for that patient
        if patient_id:
            stmt_active_sess = stmt_active_sess.where(
                MaterialSession.patient_id == patient_id
            )

        has_active_session_for_material = (await db.scalar(stmt_active_sess) or 0) > 0

        # Only enforce integer check if NO active session
        if (
            str(mat.type or "").strip().upper() not in ("DIVISIBLE", "REUSABLE")
            and not float(quantity).is_integer()
            and not has_active_session_for_material
        ):
            raise ValueError(
                f"Invalid Quantity: {mat.name} ({mat.type}) cannot be consumed in fractional amounts ({quantity})."
            )

        movements = []
        remaining_to_consume = _as_qty(quantity)

        # Find eligible StockItems
        active_session_subquery = select(MaterialSession.stock_item_id).where(
            MaterialSession.tenant_id == tenant_id,
            MaterialSession.status == "ACTIVE",
        )

        stmt_items = (
            select(StockItem)
            .join(Batch)
            .where(
                Batch.material_id == material_id,
                Batch.tenant_id == tenant_id,
                Batch.expiry_date >= today_local,
                StockItem.tenant_id == tenant_id,
                or_(
                    StockItem.quantity > 0,
                    StockItem.id.in_(active_session_subquery)
                )
            )
        )

        if explicit_warehouse_id:
            stmt_items = stmt_items.where(StockItem.warehouse_id == explicit_warehouse_id)

        if batch_id:
            stmt_items = stmt_items.where(Batch.id == batch_id)

        # FIFO Sort
        stmt_items = stmt_items.order_by(Batch.expiry_date.asc())

        # Load relations eagerly and lock candidate StockItem rows after material lock.
        stmt_items = stmt_items.options(
            joinedload(StockItem.batch).joinedload(Batch.material)
        ).execution_options(populate_existing=True)
        if self._is_postgres(db):
            stmt_items = stmt_items.with_for_update(of=StockItem)

        result_items = await db.execute(stmt_items)
        stock_items_raw = result_items.scalars().all()

        # Reorder: Active session items first, preferring CLINIC warehouse when warehouse_id wasn't specified, then FIFO by expiry.
        # Exclude sessions explicitly bound to a different patient (including when patient_id is None).
        items_with_session = []
        items_without_session = []
        for si in stock_items_raw:
            sess = await self.get_active_session(si.id, db)
            if sess:
                if sess.patient_id is not None and sess.patient_id != patient_id:
                    continue
                items_with_session.append(si)
            else:
                items_without_session.append(si)

        if preferred_clinic_wh_id is not None:
            items_with_session.sort(
                key=lambda si: 0 if si.warehouse_id == preferred_clinic_wh_id else 1
            )
            items_without_session.sort(
                key=lambda si: 0 if si.warehouse_id == preferred_clinic_wh_id else 1
            )

        stock_items = items_with_session + items_without_session

        # S.1: Virtual availability applies ONLY to DIVISIBLE/REUSABLE sessions.
        # NON_DIVISIBLE materials must ALWAYS prove exact physical sufficiency (T-043).
        is_virtual_session_type = str(mat.type or "").strip().upper() in ("DIVISIBLE", "REUSABLE")
        has_active_session = len(items_with_session) > 0 and is_virtual_session_type

        total_available = sum((_as_qty(si.quantity) for si in stock_items), Decimal("0.0000"))

        if total_available < remaining_to_consume and not has_active_session:
            raise ValueError(
                f"Insufficient stock. Available: {total_available}, Requested: {remaining_to_consume}"
            )

        for si in stock_items:
            if remaining_to_consume <= 0:
                break

            session = await self.get_active_session(si.id, db)
            if session and session.patient_id is not None and session.patient_id != patient_id:
                continue
            mat_type = si.batch.material.type
            mat_name = si.batch.material.name
            logger.info(f"[CONSUME_DEBUG] Processing stock_item={si.id}, material={mat_name}, type={mat_type}, qty={si.quantity}, session={session is not None}")

            if not session:
                if mat_type == "DIVISIBLE" or mat_type == "REUSABLE":
                    if auto_open:
                        try:
                            session = await self.open_session(si.id, user_id, db=db, commit=False)
                            await db.refresh(si)
                        except ValueError as e:
                            raise e
                    else:
                        raise ValueError(
                            f"CONFIRM_OPEN_REQUIRED:{si.id}:{si.batch.material.name} - Batch {si.batch.batch_number}"
                        )

            if session and mat_type in ("DIVISIBLE", "REUSABLE"):
                mat_obj = si.batch.material
                if mat_obj and (mat_obj.type == "REUSABLE" or mat_obj.max_uses > 1):
                    session.current_uses += 1

                remaining_to_consume = 0
                logger.info(f"[CONSUME_DEBUG] Virtual consumption for {mat_name} (type={mat_type}) via session")
                continue

            # Standard Consumption (exact Decimal base units + unit cost snapshot)
            si_qty = _as_qty(si.quantity)
            consume_amount = min(si_qty, remaining_to_consume)
            logger.info(f"[CONSUME_DEBUG] Standard consumption: consume_amount={consume_amount}, stock_qty={si_qty}, remaining={remaining_to_consume}")

            si.quantity = si_qty - consume_amount
            remaining_to_consume -= consume_amount

            # Log Movement
            move = StockMovement(
                tenant_id=si.tenant_id,
                stock_item_id=si.id,
                change_amount=-consume_amount,
                unit_cost_snapshot=as_decimal(si.batch.cost_per_unit) if si.batch else None,
                reason="USAGE",
                performed_by=user_id,
                reference_id=reference_id,
            )
            db.add(move)
            movements.append(move)
            logger.info(f"[CONSUME_DEBUG] Stock deducted: material={mat_name}, amount={consume_amount}, new_qty={si.quantity}")

            # 4. Close Check (Non-Divisible Auto Close — in-transaction, no commit or learning weights)
            if str(mat_type or "").strip().upper() not in ("DIVISIBLE", "REUSABLE") and si.quantity <= Decimal("0.0000"):
                if session:
                    session.status = "CLOSED"
                    session.closed_at = utc_now_naive()

        if remaining_to_consume > Decimal("0.0000"):
            raise ValueError(
                f"Insufficient stock for {mat.name}. Short by: {remaining_to_consume}"
            )

        # Low-stock bell alert: deduplicated per material while an unread alert exists.
        await db.flush()
        remaining_stock = await db.scalar(
            select(func.coalesce(func.sum(StockItem.quantity), 0))
            .join(Batch)
            .where(
                Batch.material_id == material_id,
                StockItem.tenant_id == tenant_id,
            )
        ) or 0
        threshold = mat.alert_threshold or 0
        if float(remaining_stock) <= float(threshold):
            marker = f"[material:{material_id}]"
            existing_alert = await db.scalar(
                select(models.Notification.id)
                .where(
                    models.Notification.tenant_id == tenant_id,
                    models.Notification.type == "low_stock",
                    models.Notification.content.like(f"%{marker}%"),
                    ~models.Notification.read_by.any(),
                )
                .limit(1)
            )
            if existing_alert is None:
                db.add(
                    models.Notification(
                        tenant_id=tenant_id,
                        is_global=False,
                        type="low_stock",
                        title=f"انخفاض المخزون: {mat.name}",
                        content=(
                            f"المادة {mat.name} وصل رصيدها إلى {remaining_stock} "
                            f"(حد التنبيه: {threshold}). يرجى إعادة التخزين. {marker}"
                        ),
                        created_by_id=user_id,
                    )
                )

        if commit:
            await db.commit()
        return movements

    async def consume_materials_batch(
        self,
        items: List[dict | Tuple[int, float]],
        tenant_id: int,
        user_id: int,
        *,
        reference_id: Optional[str] = None,
        patient_id: Optional[int] = None,
        warehouse_id: Optional[int] = None,
        auto_open: bool = False,
        db: AsyncSession = None,
        commit: bool = True,
    ) -> List[StockMovement]:
        """Atomically consume a set of materials, locking the ENTIRE sorted set up front (T-043)."""
        await self.ensure_commercial_writes_enabled(tenant_id, db)
        db = self._get_db(db)
        normalized_items: list[dict] = []
        for entry in items:
            if isinstance(entry, dict):
                normalized_items.append(dict(entry))
            else:
                mat_id, qty = entry
                normalized_items.append({"material_id": int(mat_id), "quantity": qty})

        all_material_ids = [int(it["material_id"]) for it in normalized_items]
        await self._lock_material_set(db, tenant_id, all_material_ids)

        all_movements: list[StockMovement] = []
        try:
            for it in normalized_items:
                moves = await self.consume_stock(
                    material_id=int(it["material_id"]),
                    quantity=it["quantity"],
                    tenant_id=tenant_id,
                    user_id=user_id,
                    batch_id=it.get("batch_id"),
                    warehouse_id=it.get("warehouse_id", warehouse_id),
                    auto_open=it.get("auto_open", auto_open),
                    reference_id=it.get("reference_id", reference_id),
                    patient_id=it.get("patient_id", patient_id),
                    db=db,
                    commit=False,
                )
                all_movements.extend(moves)
        except Exception:
            if commit:
                await db.rollback()
            raise

        if commit:
            await db.commit()
        return all_movements

    async def reverse_stock_by_reference(
        self,
        reference_id: str,
        user_id: int,
        db: AsyncSession = None,
    ) -> List[StockMovement]:
        """
        Reverse the currently outstanding stock effect for ``reference_id``.

        The same business reference can legitimately receive new usage movements
        after an earlier reversal (for example when a treatment is edited more
        than once). Reversal therefore cannot be represented by a permanent
        one-time marker. Instead, source and prior reversal movements are netted
        per stock item and only the remaining outstanding effect is reversed.

        This keeps the operation idempotent when nothing new was added while
        allowing later movements under the same reference to be reversed safely.
        """
        db = self._get_db(db)

        stmt_move = select(StockMovement).where(StockMovement.reference_id == reference_id)
        movements = (await db.execute(stmt_move)).scalars().all()

        if not movements:
            return []

        reverse_ref = f"REVERSE:{reference_id}"
        stmt_reversal = select(StockMovement).where(StockMovement.reference_id == reverse_ref)
        prior_reversals = (await db.execute(stmt_reversal)).scalars().all()

        outstanding_by_stock_item: dict[int, Decimal] = {}
        cost_by_stock_item: dict[int, Optional[Decimal]] = {}
        for move in [*movements, *prior_reversals]:
            stock_item_id = move.stock_item_id
            outstanding_by_stock_item[stock_item_id] = (
                outstanding_by_stock_item.get(stock_item_id, Decimal("0.0000"))
                + _as_qty(move.change_amount)
            )
            if getattr(move, "unit_cost_snapshot", None) is not None and stock_item_id not in cost_by_stock_item:
                cost_by_stock_item[stock_item_id] = as_decimal(move.unit_cost_snapshot)

        # Lock affected stock items in deterministic ascending order (T-046).
        reversals = []
        for stock_item_id in sorted(outstanding_by_stock_item):
            outstanding_change = outstanding_by_stock_item[stock_item_id]
            if outstanding_change == Decimal("0.0000"):
                continue

            stmt_si = (
                select(StockItem)
                .options(joinedload(StockItem.batch))
                .where(StockItem.id == stock_item_id)
                .execution_options(populate_existing=True)
            )
            if self._is_postgres(db):
                stmt_si = stmt_si.with_for_update(of=StockItem)
            stock_item = (await db.execute(stmt_si)).scalars().first()
            if not stock_item:
                raise ValueError("Stock item for reversal no longer exists")

            snap_cost = cost_by_stock_item.get(stock_item_id)
            batch = getattr(stock_item, "batch", None)
            if snap_cost is None and batch is not None:
                snap_cost = as_decimal(stock_item.batch.cost_per_unit)

            reverse_move = StockMovement(
                tenant_id=stock_item.tenant_id,
                stock_item_id=stock_item_id,
                change_amount=-outstanding_change,
                unit_cost_snapshot=snap_cost,
                reason="REVERSAL",
                performed_by=user_id,
                reference_id=reverse_ref,
            )
            db.add(reverse_move)

            # Restore exact source-batch quantity with exact Decimal math.
            stock_item.quantity = _as_qty(stock_item.quantity) - outstanding_change

            reversals.append(reverse_move)

        if reversals:
            flush_result = db.flush()
            if inspect.isawaitable(flush_result):
                await flush_result

        return reversals

    async def get_expiry_alerts(self, tenant_id: int, days: int = 30, db: AsyncSession = None):
        """
        Find batches expiring within 'days' (default 30).
        """
        db = self._get_db(db)
        target_date = tenant_local_date(await get_tenant_timezone(db, tenant_id))
        limit_date = target_date + timedelta(days=days)

        # Find batches with qty > 0 and expiry < limit
        stmt = (
            select(Batch, Material, StockItem)
            .join(Material, Material.id == Batch.material_id)
            .join(StockItem, StockItem.batch_id == Batch.id)
            .where(
                Batch.tenant_id == tenant_id,
                StockItem.quantity > 0,
                Batch.expiry_date <= limit_date,
            )
            .order_by(Batch.expiry_date.asc())
        )
        result = await db.execute(stmt)
        results = result.all()

        alerts = []
        for batch, mat, item in results:
            days_left = (batch.expiry_date - target_date).days
            alerts.append(
                {
                    "material_name": mat.name,
                    "batch_number": batch.batch_number,
                    "expiry_date": batch.expiry_date,
                    "days_left": days_left,
                    "quantity": item.quantity,
                    "warehouse_id": item.warehouse_id,
                }
            )

        return alerts

    async def delete_material(self, material_id: int, tenant_id: int, db: AsyncSession = None):
        """
        Soft-delete an empty material while preserving its inventory audit trail.
        """
        await self.ensure_commercial_writes_enabled(tenant_id, db)
        db = self._get_db(db)

        stmt_mat = select(Material).where(
            Material.id == material_id,
            Material.tenant_id == tenant_id,
            Material.is_deleted == False,  # noqa: E712
        )
        mat = (await db.execute(stmt_mat)).scalars().first()
        if not mat:
            logger.warning(f"[DELETE_DEBUG] Material {material_id} not found for tenant {tenant_id}")
            raise ValueError("Material not found")

        logger.info(f"[DELETE_DEBUG] Attempting to delete material {material_id} ({mat.name}), type={mat.type}")

        # Check Active Stock
        stmt_stock = select(StockItem).join(Batch).where(
            Batch.material_id == material_id,
            Batch.tenant_id == tenant_id,
            StockItem.tenant_id == tenant_id,
            StockItem.quantity > 0,
        )
        stock_items = (await db.execute(stmt_stock)).scalars().all()
        has_stock = len(stock_items) > 0
        logger.info(f"[DELETE_DEBUG] Active stock check: {len(stock_items)} items with qty > 0")

        if has_stock:
            raise ValueError(f"Cannot delete material '{mat.name}' with active stock ({len(stock_items)} items). Please consume or adjust stock to zero first.")

        active_sessions = await db.scalar(
            select(func.count(MaterialSession.id))
            .join(StockItem, StockItem.id == MaterialSession.stock_item_id)
            .join(Batch, Batch.id == StockItem.batch_id)
            .where(
                Batch.material_id == material_id,
                Batch.tenant_id == tenant_id,
                StockItem.tenant_id == tenant_id,
                MaterialSession.status == "ACTIVE",
            )
        ) or 0
        if active_sessions > 0:
            raise ValueError(
                f"Cannot delete material '{mat.name}' while {active_sessions} package session(s) are open. Please close them first."
            )

        try:
            mat.is_deleted = True
            mat.deleted_at = datetime.now(timezone.utc).replace(tzinfo=None)
            await db.commit()
            return True
        except Exception:
            await db.rollback()
            raise

    async def get_cogs_summary(
        self,
        start_date: datetime,
        end_date: datetime,
        tenant_id: int,
        db: AsyncSession = None,
    ):
        """
        Calculate Cost of Goods Sold (COGS) for a period with Decimal precision.
        Includes USAGE, EXPIRED, SESSION_OPEN, DISPOSAL, and signed REVERSAL movements.
        """
        db = self._get_db(db)

        if isinstance(start_date, datetime) and start_date.tzinfo is not None:
            start_date = start_date.astimezone(timezone.utc).replace(tzinfo=None)
        if isinstance(end_date, datetime) and end_date.tzinfo is not None:
            end_date = end_date.astimezone(timezone.utc).replace(tzinfo=None)

        stmt = (
            select(StockMovement, Batch, Material)
            .join(StockItem, StockItem.id == StockMovement.stock_item_id)
            .join(Batch, Batch.id == StockItem.batch_id)
            .join(Material, Material.id == Batch.material_id)
            .where(
                StockMovement.reason.in_(
                    ["USAGE", "EXPIRED", "SESSION_OPEN", "DISPOSAL", "WASTE", "REVERSAL"]
                ),
                StockMovement.created_at >= start_date,
                StockMovement.created_at <= end_date,
                StockMovement.tenant_id == tenant_id,
                Batch.tenant_id == tenant_id,
            )
        )
        result = await db.execute(stmt)
        movements = result.all()

        total_cogs = as_decimal(0)

        for move, batch, mat in movements:
            signed_qty = -as_decimal(move.change_amount or 0)
            snap = getattr(move, "unit_cost_snapshot", None)
            cost = as_decimal(snap) if snap is not None else as_decimal(batch.cost_per_unit)
            if cost <= 0:
                ratio = as_decimal(getattr(mat, "packaging_ratio", 1.0) or 0)
                std_price = as_decimal(getattr(mat, "standard_price", 0) or 0)
                if ratio > 0 and std_price > 0:
                    cost = std_price / ratio
                else:
                    continue

            total_cogs += signed_qty * cost

        return quantize_money(total_cogs)

    async def get_stock_valuation(
        self,
        tenant_id: int,
        material_id: Optional[int] = None,
        db: AsyncSession = None,
    ) -> dict:
        """Return exact Decimal base-unit quantity and batch-cost valuation (T-045, T-046)."""
        db = self._get_db(db)
        stmt = (
            select(StockItem.quantity, Batch.cost_per_unit)
            .join(Batch, Batch.id == StockItem.batch_id)
            .where(StockItem.tenant_id == tenant_id, Batch.tenant_id == tenant_id)
        )
        if material_id is not None:
            stmt = stmt.where(Batch.material_id == material_id)
        rows = (await db.execute(stmt)).all()
        total_qty = Decimal("0.0000")
        total_value = Decimal("0")
        for qty, unit_cost in rows:
            q = _as_qty(qty)
            c = as_decimal(unit_cost or 0)
            total_qty += q
            total_value += q * c
        return {
            "total_base_quantity": total_qty,
            "total_value": quantize_money(total_value),
        }

    async def record_waste(
        self,
        stock_item_id: int,
        quantity: object,
        reason_notes: str,
        tenant_id: int,
        user_id: int,
        db: AsyncSession = None,
    ) -> StockMovement:
        """Deduct wasted base units atomically with unit cost snapshot."""
        await self.ensure_commercial_writes_enabled(tenant_id, db)
        db = self._get_db(db)
        qty = _as_qty(quantity)
        if qty <= Decimal("0.0000"):
            raise ValueError("Waste quantity must be greater than zero.")

        pre_row = (
            await db.execute(
                select(Batch.material_id)
                .join(StockItem, StockItem.batch_id == Batch.id)
                .where(StockItem.id == stock_item_id, StockItem.tenant_id == tenant_id)
            )
        ).first()
        if not pre_row:
            raise ValueError("Stock item not found.")
        await self._lock_material_set(db, tenant_id, [pre_row[0]])
        item = await self._lock_stock_item(db, tenant_id, stock_item_id)
        if not item:
            raise ValueError("Stock item not found.")
        cur_qty = _as_qty(item.quantity)
        if qty > cur_qty:
            raise ValueError(f"Insufficient stock for waste. Available: {cur_qty}, Requested: {qty}")

        item.quantity = cur_qty - qty
        move = StockMovement(
            tenant_id=tenant_id,
            stock_item_id=item.id,
            change_amount=-qty,
            unit_cost_snapshot=as_decimal(item.batch.cost_per_unit) if item.batch else None,
            reason="WASTE",
            notes=reason_notes,
            performed_by=user_id,
        )
        db.add(move)
        await db.commit()
        await db.refresh(move)
        return move

    async def record_count_correction(
        self,
        stock_item_id: int,
        delta_quantity: object,
        reason_notes: str,
        tenant_id: int,
        user_id: int,
        db: AsyncSession = None,
    ) -> StockMovement:
        """Apply an auditable physical count correction delta in base units."""
        await self.ensure_commercial_writes_enabled(tenant_id, db)
        db = self._get_db(db)
        delta = _as_qty(delta_quantity)
        if delta == Decimal("0.0000"):
            raise ValueError("Count correction delta must be non-zero.")

        pre_row = (
            await db.execute(
                select(Batch.material_id)
                .join(StockItem, StockItem.batch_id == Batch.id)
                .where(StockItem.id == stock_item_id, StockItem.tenant_id == tenant_id)
            )
        ).first()
        if not pre_row:
            raise ValueError("Stock item not found.")
        await self._lock_material_set(db, tenant_id, [pre_row[0]])
        item = await self._lock_stock_item(db, tenant_id, stock_item_id)
        if not item:
            raise ValueError("Stock item not found.")
        new_qty = _as_qty(item.quantity) + delta
        if new_qty < Decimal("0.0000"):
            raise ValueError("Count correction cannot result in negative stock.")

        item.quantity = new_qty
        move = StockMovement(
            tenant_id=tenant_id,
            stock_item_id=item.id,
            change_amount=delta,
            unit_cost_snapshot=as_decimal(item.batch.cost_per_unit) if item.batch else None,
            reason="COUNT_CORRECTION",
            notes=reason_notes,
            performed_by=user_id,
        )
        db.add(move)
        await db.commit()
        await db.refresh(move)
        return move

    async def close_divisible_session(
        self,
        session_id: int,
        actual_used: object,
        waste_quantity: object,
        tenant_id: int,
        user_id: int,
        db: AsyncSession = None,
    ) -> dict:
        """Close a DIVISIBLE session and explain remainder without a second stock debit (T-047)."""
        db = self._get_db(db)
        stmt = (
            select(MaterialSession)
            .options(joinedload(MaterialSession.stock_item).joinedload(StockItem.batch).joinedload(Batch.material))
            .where(MaterialSession.id == session_id, MaterialSession.tenant_id == tenant_id)
        )
        if self._is_postgres(db):
            stmt = stmt.with_for_update(of=MaterialSession)
        session = (await db.execute(stmt)).scalars().first()
        if not session:
            raise ValueError("Session not found.")
        used = _as_qty(actual_used)
        waste = _as_qty(waste_quantity)
        opened = _as_qty(session.opened_quantity or 0)
        if used < Decimal("0.0000") or waste < Decimal("0.0000"):
            raise ValueError("Usage and waste quantities must be non-negative.")
        if used + waste > opened:
            raise ValueError("Used + waste cannot exceed opened quantity.")
        remainder = opened - used - waste

        session.status = "CLOSED"
        session.closed_at = utc_now_naive()
        session.total_amount_consumed = used
        session.waste_quantity = waste
        session.remaining_est = remainder
        await db.commit()
        return {
            "session_id": session.id,
            "opened_quantity": opened,
            "total_used": used,
            "waste_quantity": waste,
            "unexplained_remainder": remainder,
        }

    async def dispose_reusable_session(
        self,
        session_id: int,
        reason: str,
        tenant_id: int,
        user_id: int,
        db: AsyncSession = None,
    ) -> dict:
        """Retire a REUSABLE tool session and deduct 1 tool unit idempotently (T-047)."""
        db = self._get_db(db)
        stmt = (
            select(MaterialSession)
            .options(joinedload(MaterialSession.stock_item).joinedload(StockItem.batch))
            .where(MaterialSession.id == session_id, MaterialSession.tenant_id == tenant_id)
        )
        if self._is_postgres(db):
            stmt = stmt.with_for_update(of=MaterialSession)
        session = (await db.execute(stmt)).scalars().first()
        if not session:
            raise ValueError("Session not found.")
        if session.is_disposed:
            return {"session_id": session.id, "already_disposed": True}

        item = await self._lock_stock_item(db, tenant_id, session.stock_item_id)
        if not item:
            raise ValueError("Stock item not found.")
        cur_qty = _as_qty(item.quantity)
        if cur_qty < Decimal("1.0000"):
            raise ValueError("Insufficient stock to dispose reusable unit.")
        item.quantity = cur_qty - Decimal("1.0000")

        session.is_disposed = True
        session.disposal_reason = reason
        session.status = "CLOSED"
        session.closed_at = utc_now_naive()
        db.add(
            StockMovement(
                tenant_id=tenant_id,
                stock_item_id=item.id,
                change_amount=Decimal("-1.0000"),
                unit_cost_snapshot=as_decimal(item.batch.cost_per_unit) if item.batch else None,
                reason="DISPOSAL",
                notes=reason,
                performed_by=user_id,
            )
        )
        await db.commit()
        return {"session_id": session.id, "already_disposed": False}

    async def transfer_stock(
        self,
        stock_item_id: int,
        target_warehouse_id: int,
        quantity: float,
        tenant_id: int,
        user_id: int,
        db: AsyncSession = None,
    ) -> StockMovement:
        """
        Transfer stock between warehouses (e.g., MAIN -> CLINIC).
        - Rejects transferring a package with an active session.
        - DIVISIBLE/REUSABLE must be transferred in full packages and never merged
          into an existing StockItem in the target warehouse.
        - NON_DIVISIBLE rejects fractional quantities.
        """
        await self.ensure_commercial_writes_enabled(tenant_id, db)
        if quantity is None or quantity <= 0:
            raise ValueError("Quantity must be greater than zero")
        db = self._get_db(db)

        # 1. Pre-read material & batch ids so we lock in canonical order: material -> destination -> stock_item.
        pre_row = (
            await db.execute(
                select(Batch.material_id, StockItem.batch_id)
                .join(Batch, StockItem.batch_id == Batch.id)
                .where(StockItem.id == stock_item_id, StockItem.tenant_id == tenant_id)
            )
        ).first()
        if not pre_row:
            raise ValueError("Source stock item not found")
        pre_material_id, pre_batch_id = pre_row
        await self._lock_material_set(db, tenant_id, [pre_material_id])
        await self._lock_transfer_destination(db, tenant_id, target_warehouse_id, pre_batch_id)

        stmt_src = (
            select(StockItem)
            .options(joinedload(StockItem.batch))
            .where(StockItem.id == stock_item_id, StockItem.tenant_id == tenant_id)
            .execution_options(populate_existing=True)
        )
        if self._is_postgres(db):
            stmt_src = stmt_src.with_for_update(of=StockItem)
        source_item = (await db.execute(stmt_src)).scalars().first()
        if not source_item:
            raise ValueError("Source stock item not found")

        if source_item.warehouse_id == target_warehouse_id:
            raise ValueError("Target warehouse must differ from source warehouse")

        active_session = await self.get_active_session(source_item.id, db)
        if active_session is not None:
            raise ValueError("Cannot transfer a package with an active session")

        if source_item.quantity < quantity:
            raise ValueError(
                f"Insufficient quantity. Available: {source_item.quantity}"
            )

        # 2. Load Material (tenant-scoped) before creating any target StockItem
        stmt_mat = select(Material).where(
            Material.id == source_item.batch.material_id,
            Material.tenant_id == tenant_id,
        )
        mat = (await db.execute(stmt_mat)).scalars().first()
        if not mat:
            raise ValueError("Material not found")

        if mat.type in ("DIVISIBLE", "REUSABLE"):
            ratio = mat.packaging_ratio if mat.packaging_ratio and mat.packaging_ratio > 0 else 1.0
            pkg_count_float = float(quantity) / float(ratio)
            if abs(pkg_count_float - round(pkg_count_float)) > 1e-9 or round(pkg_count_float) < 1:
                raise ValueError(
                    f"Invalid Transfer Quantity: {mat.name} must be transferred in full packages ({ratio} {mat.base_unit} each)."
                )
            num_packages = int(round(pkg_count_float))

            qty_dec = _as_qty(quantity)
            source_item.quantity = _as_qty(source_item.quantity) - qty_dec
            move_out = StockMovement(
                tenant_id=tenant_id,
                stock_item_id=source_item.id,
                change_amount=-qty_dec,
                reason="TRANSFER_OUT",
                performed_by=user_id,
            )
            db.add(move_out)

            last_move_in = None
            for _ in range(num_packages):
                target_item = StockItem(
                    warehouse_id=target_warehouse_id,
                    batch_id=source_item.batch_id,
                    tenant_id=tenant_id,
                    quantity=ratio,
                )
                db.add(target_item)
                await db.flush()
                move_in = StockMovement(
                    tenant_id=tenant_id,
                    stock_item_id=target_item.id,
                    change_amount=ratio,
                    reason="TRANSFER_IN",
                    performed_by=user_id,
                )
                db.add(move_in)
                last_move_in = move_in

            await db.commit()
            return last_move_in

        # NON_DIVISIBLE: reject fractional quantities
        if not float(quantity).is_integer():
            raise ValueError(
                f"Invalid Transfer Quantity: {mat.name} cannot be transferred in fractional amounts."
            )

        # Target Item (Find or Create) for NON_DIVISIBLE only
        stmt_target = (
            select(StockItem)
            .where(
                StockItem.warehouse_id == target_warehouse_id,
                StockItem.batch_id == source_item.batch_id,
                StockItem.tenant_id == tenant_id,
            )
        )
        target_item = (await db.execute(stmt_target)).scalars().first()

        if not target_item:
            target_item = StockItem(
                warehouse_id=target_warehouse_id,
                batch_id=source_item.batch_id,
                tenant_id=tenant_id,
                quantity=0,
            )
            db.add(target_item)
            await db.flush()

        # Execution
        source_item.quantity -= quantity
        target_item.quantity += quantity

        # Movements
        move_out = StockMovement(
            tenant_id=tenant_id,
            stock_item_id=source_item.id,
            change_amount=-quantity,
            reason="TRANSFER_OUT",
            performed_by=user_id,
        )
        move_in = StockMovement(
            tenant_id=tenant_id,
            stock_item_id=target_item.id,
            change_amount=quantity,
            reason="TRANSFER_IN",
            performed_by=user_id,
        )

        db.add(move_out)
        db.add(move_in)

        await db.commit()
        return move_in


DecimalInventoryService = InventoryService
inventory_service = InventoryService()
