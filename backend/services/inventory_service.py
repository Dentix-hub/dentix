from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload
from typing import List, Optional, Tuple
from datetime import datetime, timezone, timedelta
from sqlalchemy import func, select, or_
import logging

from backend.core.money import as_decimal, quantize_money

from backend import schemas, models
from backend.services.tenant_time_service import get_tenant_timezone
from backend.utils.tenant_time import clinic_local_now_naive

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


class InventoryService:
    def __init__(self, db: AsyncSession = None, tenant_id: int = None):
        self.db = db
        self.tenant_id = tenant_id

    def _get_db(self, db: AsyncSession):
        result = db or self.db
        if result is None:
            raise RuntimeError("No database session provided to InventoryService. Please pass db parameter to method calls.")
        return result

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
        Delete warehouse if empty (no stock items with quantity > 0).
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

        # Delete empty stock items (cleanup)
        from sqlalchemy import delete
        stmt_del = delete(StockItem).where(StockItem.warehouse_id == warehouse_id)
        await db.execute(stmt_del)

        await db.delete(wh)
        await db.commit()
        return True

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
        return list(result.scalars().all())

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
        return (await db.execute(stmt_loaded)).scalars().first()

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
                func.count(Batch.id.distinct()).label("batch_count"),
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

        if not batch:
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
                quantity=ratio,  # Each package starts with full ratio
            )
            db.add(stock_item)
            await db.flush()

            # Record Movement for each item
            move = StockMovement(
                tenant_id=tenant_id,
                stock_item_id=stock_item.id,
                change_amount=1,  # 1 package received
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
    ) -> Tuple[bool, float, str]:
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

        # Sum Quantity (Global if warehouse_id is None)
        stmt_sum = (
            select(func.coalesce(func.sum(StockItem.quantity), 0))
            .join(Batch)
            .where(
                Batch.material_id == material_id,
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
                MaterialSession.status == "ACTIVE"
            )
        )
        has_active_session = (await db.scalar(stmt_sess) or 0) > 0

        if has_active_session:
            if mat and mat.type in ("DIVISIBLE", "REUSABLE"):
                return True, float('inf'), mat_name  # Virtual availability for DIVISIBLE/REUSABLE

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

        # Load stock_item and its batch/material relations
        from sqlalchemy.orm import joinedload
        stmt_item = (
            select(StockItem)
            .options(joinedload(StockItem.batch).joinedload(Batch.material))
            .where(StockItem.id == stock_item_id)
        )
        stock_item = (await db.execute(stmt_item)).scalars().first()
        if not stock_item:
            raise ValueError("Stock Item not found")

        # Check existing
        existing = await self.get_active_session(stock_item_id, db)
        if existing:
            return existing

        # Get material info
        mat = stock_item.batch.material
        mat_type = mat.type if mat else "NON_DIVISIBLE"
        ratio = mat.packaging_ratio if mat and mat.packaging_ratio > 0 else 1.0

        if mat_type == "DIVISIBLE":
            # DIVISIBLE: Check for full package and deduct
            if stock_item.quantity < ratio:
                raise ValueError(
                    f"Insufficient stock to open session. Need {ratio} {mat.base_unit}, Have {stock_item.quantity}"
                )

            # Deduct full package
            stock_item.quantity -= ratio

            # Record Movement
            move = StockMovement(
                tenant_id=stock_item.tenant_id,
                stock_item_id=stock_item.id,
                change_amount=-ratio,
                reason="SESSION_OPEN",
                performed_by=user_id,
            )
            db.add(move)
        else:
            # NON_DIVISIBLE: Just need at least 1 unit, no deduction on open
            if stock_item.quantity < 1:
                raise ValueError(
                    f"Insufficient stock to open session. Need at least 1 unit, Have {stock_item.quantity}"
                )

        # Create Session
        session = MaterialSession(
            tenant_id=stock_item.tenant_id,
            stock_item_id=stock_item_id,
            opened_at=datetime.now(timezone.utc),
            status="ACTIVE",
            remaining_est=1.0,  # 100%
            doctor_id=user_id,  # Initial opener
            patient_id=patient_id,
        )
        db.add(session)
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

        # Check if this material has an active session within the tenant boundary
        stmt_active_sess = (
            select(func.count(MaterialSession.id))
            .join(StockItem)
            .join(Batch)
            .where(
                Batch.material_id == material_id,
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
            mat.type == "NON_DIVISIBLE"
            and not float(quantity).is_integer()
            and not has_active_session_for_material
        ):
            raise ValueError(
                f"Invalid Quantity: {mat.name} ({mat.type}) cannot be consumed in fractional amounts ({quantity})."
            )

        movements = []
        remaining_to_consume = quantity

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

        # Load relations eagerly
        stmt_items = stmt_items.options(joinedload(StockItem.batch).joinedload(Batch.material))

        result_items = await db.execute(stmt_items)
        stock_items_raw = result_items.scalars().all()

        # Reorder: Active session items first, preferring CLINIC warehouse when warehouse_id wasn't specified, then FIFO by expiry
        items_with_session = []
        items_without_session = []
        for si in stock_items_raw:
            sess = await self.get_active_session(si.id, db)
            if sess:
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

        # S.1: Check for Active Session (Virtual Stock)
        has_active_session = False
        for si in stock_items:
            sess = await self.get_active_session(si.id, db)
            if sess:
                if patient_id and sess.patient_id and sess.patient_id != patient_id:
                    continue
                has_active_session = True
                break

        total_available = sum(si.quantity for si in stock_items)

        # Only enforce strict quantity check if we DON'T have any active open session
        if total_available < quantity and not has_active_session:
            raise ValueError(
                f"Insufficient stock. Available: {total_available}, Requested: {quantity}"
            )

        for si in stock_items:
            if remaining_to_consume <= 0:
                break

            session = await self.get_active_session(si.id, db)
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

            # Standard Consumption
            consume_amount = min(si.quantity, remaining_to_consume)
            logger.info(f"[CONSUME_DEBUG] Standard consumption: consume_amount={consume_amount}, stock_qty={si.quantity}, remaining={remaining_to_consume}")

            si.quantity -= consume_amount
            remaining_to_consume -= consume_amount

            # Log Movement
            move = StockMovement(
                tenant_id=si.tenant_id,
                stock_item_id=si.id,
                change_amount=-consume_amount,
                reason="USAGE",
                performed_by=user_id,
                reference_id=reference_id,
            )
            db.add(move)
            movements.append(move)
            logger.info(f"[CONSUME_DEBUG] Stock deducted: material={mat_name}, amount={consume_amount}, new_qty={si.quantity}")

            # 4. Close Check (Non-Divisible Auto Close)
            if mat_type == "NON_DIVISIBLE" and si.quantity <= 0:
                if session:
                    await db.flush()
                    stmt_sum_move = (
                        select(func.abs(func.sum(StockMovement.change_amount)))
                        .where(
                            StockMovement.stock_item_id == si.id,
                            StockMovement.change_amount < 0,
                        )
                    )
                    total_usage = await db.scalar(stmt_sum_move) or 0.0

                    from .inventory_learning_service import InventoryLearningService
                    ls = InventoryLearningService(db)
                    await ls.close_session(session.id, float(total_usage), user_id)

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

        outstanding_by_stock_item = {}
        for move in [*movements, *prior_reversals]:
            stock_item_id = move.stock_item_id
            outstanding_by_stock_item[stock_item_id] = (
                outstanding_by_stock_item.get(stock_item_id, 0.0)
                + float(move.change_amount or 0.0)
            )

        reversals = []
        epsilon = 1e-9
        for stock_item_id, outstanding_change in outstanding_by_stock_item.items():
            if abs(outstanding_change) <= epsilon:
                continue

            stmt_si = select(StockItem).where(StockItem.id == stock_item_id)
            stock_item = (await db.execute(stmt_si)).scalars().first()
            if not stock_item:
                raise ValueError("Stock item for reversal no longer exists")

            reverse_move = StockMovement(
                tenant_id=stock_item.tenant_id,
                stock_item_id=stock_item_id,
                change_amount=-outstanding_change,
                reason="REVERSAL",
                performed_by=user_id,
                reference_id=reverse_ref,
            )
            db.add(reverse_move)

            # Restore only the still-outstanding quantity. If source and prior
            # reversals already balance to zero this branch is intentionally not
            # reached, making repeated calls a no-op until new source movement is
            # recorded under the same reference.
            stock_item.quantity -= outstanding_change

            reversals.append(reverse_move)

        return reversals

    async def get_expiry_alerts(self, tenant_id: int, days: int = 30, db: AsyncSession = None):
        """
        Find batches expiring within 'days' (default 30).
        """
        db = self._get_db(db)
        target_date = datetime.now().date()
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
        """
        db = self._get_db(db)

        stmt = (
            select(StockMovement, Batch, Material)
            .join(StockItem, StockItem.id == StockMovement.stock_item_id)
            .join(Batch, Batch.id == StockItem.batch_id)
            .join(Material, Material.id == Batch.material_id)
            .where(
                StockMovement.reason.in_(["USAGE", "EXPIRED"]),
                StockMovement.created_at >= start_date,
                StockMovement.created_at <= end_date,
                Batch.tenant_id == tenant_id,
            )
        )
        result = await db.execute(stmt)
        movements = result.all()

        total_cogs = as_decimal(0)

        for move, batch, mat in movements:
            qty = as_decimal(abs(move.change_amount or 0))
            cost = as_decimal(batch.cost_per_unit)
            if cost <= 0:
                cost = as_decimal(mat.standard_price)

            total_cogs += qty * cost

        return quantize_money(total_cogs)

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
        """
        await self.ensure_commercial_writes_enabled(tenant_id, db)
        if quantity is None or quantity <= 0:
            raise ValueError("Quantity must be greater than zero")
        db = self._get_db(db)

        # 1. Source Item
        stmt_src = (
            select(StockItem)
            .options(joinedload(StockItem.batch))
            .where(StockItem.id == stock_item_id, StockItem.tenant_id == tenant_id)
        )
        source_item = (await db.execute(stmt_src)).scalars().first()
        if not source_item:
            raise ValueError("Source stock item not found")

        if source_item.quantity < quantity:
            raise ValueError(
                f"Insufficient quantity. Available: {source_item.quantity}"
            )

        # 2. Target Item (Find or Create)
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

        # 3. Validation: Non-Divisible Check
        stmt_mat = select(Material).where(
            Material.id == source_item.batch.material_id,
            Material.tenant_id == tenant_id,
        )
        mat = (await db.execute(stmt_mat)).scalars().first()
        if not mat:
            raise ValueError("Material not found")
        if mat.type == "NON_DIVISIBLE" and not float(quantity).is_integer():
            raise ValueError(
                f"Invalid Transfer Quantity: {mat.name} cannot be transferred in fractional amounts."
            )

        # 4. Execution
        source_item.quantity -= quantity
        target_item.quantity += quantity

        # 5. Movements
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
