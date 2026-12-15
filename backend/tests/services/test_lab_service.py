"""
LabService Unit Tests

Tests all LabService logic:
- Laboratory CRUD operations
- Lab order lifecycle (create → send → receive → complete)
- Lab order ↔ treatment synchronization
- Lab payments and balance tracking
"""

import pytest
from unittest.mock import MagicMock, AsyncMock, patch
from datetime import datetime

from backend.services.lab_service import LabService, get_lab_service
from backend import models, schemas
from backend.models.financial import LabPayment


# ============================================
# FIXTURES
# ============================================


@pytest.fixture
def mock_db():
    """Mock SQLAlchemy async session."""
    session = MagicMock()
    session.add = MagicMock()
    session.commit = AsyncMock()
    session.flush = AsyncMock()
    session.refresh = AsyncMock()
    session.rollback = AsyncMock()
    session.execute = AsyncMock()
    session.delete = AsyncMock()
    return session


@pytest.fixture
def lab_service(mock_db):
    """Create LabService with mocked dependencies."""
    return LabService(db=mock_db, tenant_id=1)


@pytest.fixture
def sample_laboratory():
    """Sample laboratory data."""
    lab = MagicMock(spec=models.Laboratory)
    lab.id = 1
    lab.name = "Central Dental Lab"
    lab.phone = "0123456789"
    lab.email = "info@centrallab.com"
    lab.address = "Cairo, Egypt"
    lab.tenant_id = 1
    lab.is_active = True
    return lab


@pytest.fixture
def sample_lab_order():
    """Sample lab order data."""
    order = MagicMock(spec=models.LabOrder)
    order.id = 100
    order.patient_id = 1
    order.lab_id = 1
    order.work_type = "Crown"
    order.material = "Zirconia"
    order.status = "PENDING"
    order.total_cost = 1500.0
    order.paid_amount = 0.0
    order.tenant_id = 1
    return order


# ============================================
# LABORATORY CRUD TESTS
# ============================================


class TestLaboratoryCRUD:
    """Tests for LabService laboratory operations."""

    async def test_get_laboratories_returns_list(
        self, lab_service, mock_db, sample_laboratory
    ):
        """Should return list of active laboratories."""
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [sample_laboratory]
        mock_db.execute.return_value = mock_result

        result = await lab_service.get_laboratories()

        assert len(result) == 1
        assert result[0].name == "Central Dental Lab"

    async def test_get_laboratory_by_id(self, lab_service, mock_db, sample_laboratory):
        """Should return laboratory by ID."""
        mock_result = MagicMock()
        mock_result.scalars.return_value.first.return_value = sample_laboratory
        mock_db.execute.return_value = mock_result

        result = await lab_service.get_laboratory(1)

        assert result is not None
        assert result.id == 1

    async def test_get_laboratory_not_found(self, lab_service, mock_db):
        """Should return None when laboratory not found."""
        mock_result = MagicMock()
        mock_result.scalars.return_value.first.return_value = None
        mock_db.execute.return_value = mock_result

        result = await lab_service.get_laboratory(999)

        assert result is None

    async def test_create_laboratory(self, lab_service, mock_db):
        """Should create new laboratory."""
        data = schemas.LaboratoryCreate(
            name="New Lab",
            phone="01000000000",
            email="new@lab.com",
            address="Test Address",
        )
        mock_lab = MagicMock(spec=models.Laboratory)
        mock_lab.id = 1

        with patch(
            "backend.services.lab_service.models.Laboratory", return_value=mock_lab
        ):
            result = await lab_service.create_laboratory(data)
            assert result is not None

        mock_db.add.assert_called()
        mock_db.commit.assert_called()

    async def test_update_laboratory(self, lab_service, mock_db, sample_laboratory):
        """Should update existing laboratory."""
        data = schemas.LaboratoryUpdate(name="Updated Lab Name", phone="01111111111")
        mock_result = MagicMock()
        mock_result.scalars.return_value.first.return_value = sample_laboratory
        mock_db.execute.return_value = mock_result

        result = await lab_service.update_laboratory(1, data)

        assert result.name == "Updated Lab Name"
        mock_db.commit.assert_called()

    async def test_delete_laboratory(self, lab_service, mock_db, sample_laboratory):
        """Should delete laboratory from database."""
        mock_result = MagicMock()
        mock_result.scalars.return_value.first.return_value = sample_laboratory
        mock_db.execute.return_value = mock_result

        result = await lab_service.delete_laboratory(1)

        assert result is True
        mock_db.delete.assert_called_once_with(sample_laboratory)
        mock_db.commit.assert_called()


# ============================================
# LAB ORDER LIFECYCLE TESTS
# ============================================


class TestLabOrderLifecycle:
    """Tests for lab order state transitions."""

    async def test_create_lab_order_pending(self, lab_service, mock_db):
        """New lab order should have PENDING status."""
        data = schemas.LabOrderCreate(
            patient_id=1,
            laboratory_id=1,
            work_type="Crown",
            material="Zirconia",
            cost=1500.0,
        )

        mock_patient = MagicMock()
        mock_patient.id = 1

        mock_lab = MagicMock()
        mock_lab.id = 1

        mock_order = MagicMock()
        mock_order.id = 100
        mock_order.status = "PENDING"
        mock_order.price_to_patient = 1500.0

        mock_result_patient = MagicMock()
        mock_result_patient.scalars.return_value.first.return_value = mock_patient

        mock_result_lab = MagicMock()
        mock_result_lab.scalars.return_value.first.return_value = mock_lab

        mock_db.execute.side_effect = [
            mock_result_patient,
            mock_result_lab,
        ]

        with patch(
            "backend.services.lab_service.models.LabOrder", return_value=mock_order
        ), patch.object(lab_service, "_create_linked_treatment", new_callable=AsyncMock):
            result = await lab_service.create_lab_order(data, doctor_id=1)
            assert result is not None

        mock_db.add.assert_called()
        mock_db.commit.assert_called()

    async def test_send_lab_order_to_lab(self, lab_service, mock_db, sample_lab_order):
        """Should change status from PENDING to SENT_TO_LAB."""
        mock_result = MagicMock()
        mock_result.scalars.return_value.first.return_value = sample_lab_order
        mock_db.execute.return_value = mock_result
        sample_lab_order.status = "PENDING"
        update_data = schemas.LabOrderUpdate(status="SENT_TO_LAB")

        with patch.object(lab_service, "_sync_linked_treatment", new_callable=AsyncMock):
            result = await lab_service.update_lab_order(100, update_data)

        assert result.status == "sent_to_lab"
        mock_db.commit.assert_called()

    async def test_receive_lab_order(self, lab_service, mock_db, sample_lab_order):
        """Should change status from SENT to RECEIVED."""
        mock_result = MagicMock()
        mock_result.scalars.return_value.first.return_value = sample_lab_order
        mock_db.execute.return_value = mock_result
        sample_lab_order.status = "SENT_TO_LAB"
        update_data = schemas.LabOrderUpdate(status="RECEIVED")

        with patch.object(lab_service, "_sync_linked_treatment", new_callable=AsyncMock):
            result = await lab_service.update_lab_order(100, update_data)

        assert result.status == "received"
        mock_db.commit.assert_called()

    async def test_complete_lab_order(self, lab_service, mock_db, sample_lab_order):
        """Should change status from RECEIVED to COMPLETED."""
        mock_result = MagicMock()
        mock_result.scalars.return_value.first.return_value = sample_lab_order
        mock_db.execute.return_value = mock_result
        sample_lab_order.status = "RECEIVED"
        update_data = schemas.LabOrderUpdate(status="completed")

        with patch.object(lab_service, '_sync_linked_treatment', new_callable=AsyncMock):
            result = await lab_service.update_lab_order(100, update_data)

        assert result.status == "completed"
        mock_db.commit.assert_called()


# ============================================
# LAB PAYMENTS TESTS
# ============================================


class TestLabPayments:
    """Tests for lab payment operations."""

    async def test_create_lab_payment(self, lab_service, mock_db, sample_lab_order):
        """Should create payment and update order balance."""
        mock_result = MagicMock()
        mock_result.scalars.return_value.first.return_value = sample_lab_order
        mock_db.execute.return_value = mock_result
        sample_lab_order.paid_amount = 0.0

        payment_data = schemas.LabPaymentCreate(
            laboratory_id=1, amount=500.0, method="cash", notes="Initial payment"
        )

        mock_payment = MagicMock(spec=models.LabPayment)
        mock_payment.id = 1

        with patch(
            "backend.services.lab_service.models.LabPayment", return_value=mock_payment
        ):
            result = await lab_service.create_lab_payment(1, payment_data)
            assert result is not None

        mock_db.add.assert_called()
        mock_db.commit.assert_called()

    async def test_get_lab_payments(self, lab_service, mock_db):
        """Should return all payments for a lab."""
        mock_payment = MagicMock()
        mock_payment.id = 1
        mock_payment.amount = 500.0

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [mock_payment]
        mock_db.execute.return_value = mock_result

        result = await lab_service.get_lab_payments(1)

        assert len(result) == 1
        assert result[0].amount == 500.0


# ============================================
# STATS AND ANALYTICS TESTS
# ============================================


class TestLabStats:
    """Tests for lab statistics."""

    async def test_get_stats_summary(self, lab_service, mock_db):
        """Should return summary statistics."""
        mock_result = MagicMock()
        mock_result.scalar.return_value = 0
        mock_db.execute.return_value = mock_result

        result = await lab_service.get_stats_summary()

        assert isinstance(result, dict)
        assert "total_orders" in result
        assert "unpaid_orders_count" in result
        assert result["unpaid_orders_count"] == 0

    async def test_get_lab_stats(self, lab_service, mock_db, sample_laboratory):
        """Should return stats for specific lab."""
        mock_result_lab = MagicMock()
        mock_result_lab.scalars.return_value.first.return_value = sample_laboratory

        mock_result_stats = MagicMock()
        mock_result_stats.scalar.return_value = 0
        mock_result_stats.one.return_value = (0, 0)

        mock_db.execute.side_effect = [
            mock_result_lab,
            mock_result_stats,
            mock_result_stats,
            mock_result_stats,
            mock_result_stats,
            mock_result_stats,
            mock_result_stats,
            mock_result_stats,
            mock_result_stats,
            mock_result_stats,
        ]

        result = await lab_service.get_lab_stats(1)

        assert isinstance(result, dict)
        assert "lab_id" in result
        assert "unpaid_orders_count" in result
        assert result["unpaid_orders_count"] == 0
        assert "unallocated_payments_total" in result
        assert "unallocated_payments_count" in result
        assert result["unallocated_payments_total"] == 0.0
        assert result["unallocated_payments_count"] == 0


# ============================================
# FACTORY FUNCTION TEST
# ============================================


class TestLabServiceFactory:
    """Tests for the factory function."""

    async def test_get_lab_service_returns_instance(self, mock_db):
        """Factory should return LabService instance."""
        result = await get_lab_service(mock_db, 1)

        assert isinstance(result, LabService)
        assert result.tenant_id == 1
