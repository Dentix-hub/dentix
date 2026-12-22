import pytest
from unittest.mock import MagicMock, AsyncMock
from backend.models import Treatment
from backend.services.pricing_service import PricingService


class TestPricingService:
    """Tests for PricingService business logic."""

    @pytest.mark.asyncio
    async def test_get_procedure_price_priority(self):
        """Should prioritize PriceListItem over Procedure.price."""
        # Setup
        mock_db = AsyncMock()
        mock_tenant_id = 1
        service = PricingService(mock_db, mock_tenant_id)

        # Mock item in list
        mock_item = MagicMock()
        mock_item.final_price = 450.0  # Insurance price

        mock_res = MagicMock()
        mock_res.scalars.return_value.first.return_value = mock_item
        mock_db.execute.return_value = mock_res

        # Test
        price = await service.get_procedure_price(procedure_id=1, price_list_id=10)
        assert price == 450.0

    @pytest.mark.asyncio
    async def test_fallback_to_default_list(self):
        """Should fallback to Default List if not in specific list."""
        # Setup
        mock_db = AsyncMock()
        mock_tenant_id = 1
        service = PricingService(mock_db, mock_tenant_id)

        # Specific list returns None
        mock_res1 = MagicMock()
        mock_res1.scalars.return_value.first.return_value = None

        mock_res2 = MagicMock()
        mock_res2.scalars.return_value.first.return_value = MagicMock(final_price=500.0)

        mock_db.execute.side_effect = [mock_res1, mock_res2]

        # Mock default list
        mock_default = MagicMock()
        mock_default.id = 99
        service.get_default_price_list = AsyncMock(return_value=mock_default)

        # Test
        price = await service.get_procedure_price(procedure_id=1, price_list_id=10)
        assert price == 500.0

    @pytest.mark.asyncio
    async def test_apply_price_to_treatment_snapshot(self):
        """Should create JSON snapshot in treatment."""
        # Setup
        mock_db = AsyncMock()
        mock_tenant_id = 1
        service = PricingService(mock_db, mock_tenant_id)

        treatment = Treatment()
        treatment.discount = 0.0

        # Mock price lookup
        service.get_procedure_price = AsyncMock(return_value=1000.0)

        # Mock price list
        mock_list = MagicMock()
        mock_list.name = "Test List"
        mock_list.type = "cash"
        service.get_price_list = AsyncMock(return_value=mock_list)

        # Test
        updated_treatment = await service.apply_price_to_treatment(
            treatment, price_list_id=5, procedure_id=1
        )

        assert updated_treatment.unit_price == 1000.0
        assert updated_treatment.cost == 1000.0
        assert '"unit_price": 1000.0' in updated_treatment.price_snapshot
        assert '"list_name": "Test List"' in updated_treatment.price_snapshot

    def test_insurance_share_calculation(self):
        """Should calculate insurance vs patient share correctly."""
        service = PricingService(MagicMock(), 1)

        price_list = MagicMock()
        price_list.type = "insurance"
        price_list.coverage_percent = 80.0
        price_list.copay_percent = 20.0
        price_list.copay_fixed = 0.0

        share = service.calculate_patient_share(total=1000.0, price_list=price_list)

        assert share["total"] == 1000.0
        assert share["insurance_pays"] == 800.0
        assert share["patient_pays"] == 200.0
