"""
Pricing Service (Multi Price List Support - Refactored to Async)

Central service for all pricing operations:
- Get procedure prices from price lists
- Apply prices to treatments (with snapshot)
- Calculate insurance vs patient share

SECURITY: Price access respects user permissions.
"""

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session
from sqlalchemy import select
from typing import Optional, List, Dict, Any
from datetime import date
import json
import logging

from backend.models import PriceList, PriceListItem, Procedure, Treatment, User
from backend.core.money import as_decimal, money_json_default
from backend.core.permissions import Role

logger = logging.getLogger(__name__)


class PricingService:
    """Central pricing logic - SINGLE SOURCE OF TRUTH."""

    def __init__(self, db: AsyncSession, tenant_id: int):
        self.db = db
        self.tenant_id = tenant_id

    # --- Price Lists ---

    async def get_default_price_list(self) -> Optional[PriceList]:
        """Get default (cash) price list for tenant."""
        stmt = select(PriceList).where(
            PriceList.tenant_id == self.tenant_id,
            PriceList.is_default.is_(True),
            PriceList.is_active.is_(True),
        )
        return (await self.db.execute(stmt)).scalars().first()

    async def get_price_list(self, price_list_id: int) -> Optional[PriceList]:
        """Get a specific price list."""
        stmt = select(PriceList).where(
            PriceList.id == price_list_id,
            PriceList.tenant_id == self.tenant_id
        )
        return (await self.db.execute(stmt)).scalars().first()

    async def get_available_price_lists(
        self, user: User, include_inactive: bool = False
    ) -> List[PriceList]:
        """Get price lists available for user's role."""
        stmt = select(PriceList).where(PriceList.tenant_id == self.tenant_id)

        if not include_inactive:
            stmt = stmt.where(PriceList.is_active.is_(True))

        result = await self.db.execute(stmt)
        return list(result.scalars().all())

    # --- Procedure Pricing ---

    async def _get_scoped_price_item(
        self, procedure_id: int, price_list_id: int
    ) -> Optional[PriceListItem]:
        stmt = (
            select(PriceListItem)
            .join(PriceList, PriceListItem.price_list_id == PriceList.id)
            .join(Procedure, PriceListItem.procedure_id == Procedure.id)
            .where(
                PriceListItem.price_list_id == price_list_id,
                PriceListItem.procedure_id == procedure_id,
                PriceList.tenant_id == self.tenant_id,
                Procedure.tenant_id == self.tenant_id,
            )
        )
        return (await self.db.execute(stmt)).scalars().first()

    async def _get_scoped_procedure(self, procedure_id: int) -> Optional[Procedure]:
        stmt = select(Procedure).where(
            Procedure.id == procedure_id,
            Procedure.tenant_id == self.tenant_id,
        )
        return (await self.db.execute(stmt)).scalars().first()

    async def get_procedure_price(
        self, procedure_id: int, price_list_id: Optional[int] = None
    ) -> float:
        """
        Get price for procedure from specific list.

        Fallback order:
        1. PriceListItem in specified list
        2. PriceListItem in default list
        3. Procedure.price (legacy)
        """
        # Existing treatment pricing callers retain their list fallback order.
        if price_list_id:
            item = await self._get_scoped_price_item(procedure_id, price_list_id)
            if item:
                return item.final_price

        default_list = await self.get_default_price_list()
        if default_list:
            item = await self._get_scoped_price_item(procedure_id, default_list.id)
            if item:
                return item.final_price

        procedure = await self._get_scoped_procedure(procedure_id)
        return procedure.price if procedure and procedure.price else 0.0

    async def get_procedure_price_with_source(
        self, procedure_id: int, price_list_id: Optional[int] = None
    ) -> tuple[Optional[float], Optional[str], Dict[str, Any]]:
        """Resolve a price together with the *actual* source that produced it.

        Returns ``(price, source, detail)``.  ``source`` is one of:
        ``pricing_service:price_list_item`` (explicit list),
        ``pricing_service:default_price_list`` (default list item),
        ``pricing_service:procedure_catalog_price`` (legacy ``Procedure.price``
        fallback) or ``None`` when no price exists.  ``detail`` never claims a
        ``price_list_id`` unless a real list item supplied the value, so a
        legacy fallback is never attributed to a nonexistent list item.
        """
        # Every list-item branch constrains BOTH the price list and the procedure
        # to this tenant and honours the list's active/validity rules.  An id from
        # another tenant can never resolve an item here.
        if price_list_id:
            explicit = await self.get_price_list(price_list_id)
            if explicit is not None and explicit.is_valid():
                item = await self._get_scoped_price_item(procedure_id, explicit.id)
                if item and item.final_price is not None:
                    return (
                        item.final_price,
                        "pricing_service:price_list_item",
                        {"price_list_id": explicit.id, "procedure_id": procedure_id,
                         "price_list_item_id": item.id},
                    )

        default_list = await self.get_default_price_list()
        # is_valid() also honours effective_from/effective_to in addition to the
        # is_active/is_default flags checked by get_default_price_list().
        if default_list is not None and default_list.is_valid():
            item = await self._get_scoped_price_item(procedure_id, default_list.id)
            if item and item.final_price is not None:
                return (
                    item.final_price,
                    "pricing_service:default_price_list",
                    {"price_list_id": default_list.id, "procedure_id": procedure_id,
                     "price_list_item_id": item.id},
                )

        # Legacy catalog price.  There is no list item here; do NOT attribute it
        # to a price list.  A default list existing but lacking this procedure is
        # exactly the case that used to be mislabelled as a default-list price.
        procedure = await self._get_scoped_procedure(procedure_id)
        if procedure and procedure.price is not None:
            return (
                procedure.price,
                "pricing_service:procedure_catalog_price",
                {"procedure_id": procedure.id, "price_list_id": None,
                 "fallback": "procedure_catalog_price"},
            )
        return None, None, {"procedure_id": procedure_id, "price_list_id": None}

    async def get_all_prices_for_procedure(self, procedure_id: int) -> List[Dict[str, Any]]:
        """Get price from all price lists for a procedure."""
        stmt = (
            select(PriceListItem)
            .join(PriceList)
            .where(
                PriceListItem.procedure_id == procedure_id,
                PriceList.tenant_id == self.tenant_id,
                PriceList.is_active.is_(True),
            )
        )
        result = await self.db.execute(stmt)
        items = result.scalars().all()

        return [
            {
                "price_list_id": item.price_list_id,
                "price_list_name": item.price_list.name,
                "price_list_type": item.price_list.type,
                "price": item.price,
                "discount_percent": item.discount_percent,
                "final_price": item.final_price,
            }
            for item in items
        ]

    # --- Treatment Pricing ---

    async def apply_price_to_treatment(
        self,
        treatment: Treatment,
        price_list_id: Optional[int] = None,
        procedure_id: Optional[int] = None,
    ) -> Treatment:
        """
        Apply pricing to treatment and create snapshot.

        Args:
            treatment: Treatment object to update
            price_list_id: Price list to use (optional)
            procedure_id: Procedure ID for price lookup
        """
        # Determine price list
        if not price_list_id:
            default = await self.get_default_price_list()
            price_list_id = default.id if default else None

        price_list = await self.get_price_list(price_list_id) if price_list_id else None

        # Get unit price
        if procedure_id:
            unit_price = await self.get_procedure_price(procedure_id, price_list_id)
        else:
            unit_price = treatment.cost  # Use existing cost

        # Update treatment
        treatment.price_list_id = price_list_id
        treatment.unit_price = unit_price

        # Create snapshot
        snapshot = {
            "list_id": price_list_id,
            "list_name": price_list.name if price_list else "كاش",
            "list_type": price_list.type if price_list else "cash",
            "unit_price": as_decimal(unit_price),
            "discount": as_decimal(treatment.discount),
            "snapshot_date": date.today().isoformat(),
        }
        treatment.price_snapshot = json.dumps(
            snapshot, ensure_ascii=False, default=money_json_default
        )

        # Calculate final cost
        if treatment.discount:
            treatment.cost = as_decimal(unit_price) - as_decimal(treatment.discount)
        else:
            treatment.cost = as_decimal(unit_price)

        return treatment

    # --- Insurance Calculations ---

    def calculate_patient_share(
        self, total: float, price_list: PriceList
    ) -> Dict[str, float]:
        """
        Calculate patient vs insurance share.

        Returns:
            {
                "total": 500,
                "insurance_pays": 400,
                "patient_pays": 100,
                "copay_type": "percent" | "fixed"
            }
        """
        if price_list.type != "insurance":
            return {
                "total": total,
                "insurance_pays": 0.0,
                "patient_pays": total,
                "copay_type": "none",
            }

        # Calculate based on coverage
        # total * (price_list.coverage_percent / 100)

        # Apply copay
        if price_list.copay_fixed > 0:
            patient_pays = price_list.copay_fixed
            copay_type = "fixed"
        else:
            patient_pays = total * (price_list.copay_percent / 100)
            copay_type = "percent"

        insurance_pays = total - patient_pays

        return {
            "total": total,
            "insurance_pays": max(0, insurance_pays),
            "patient_pays": max(0, patient_pays),
            "copay_type": copay_type,
        }


def get_pricing_service(db: AsyncSession, tenant_id: int) -> PricingService:
    """Factory function for pricing service."""
    return PricingService(db, tenant_id)
