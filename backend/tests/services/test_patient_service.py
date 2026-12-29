import pytest
from unittest.mock import MagicMock, AsyncMock, patch
from backend.services.patient_service import (
    PatientService,
    PatientVersionConflictError,
    PatientVersionInvalidError,
    PatientVersionRequiredError,
)
from backend.schemas.patient import PatientCreate, PatientUpdate
from backend.models.patient import Patient


@pytest.fixture
def mock_db_session():
    """Mocks the SQLAlchemy database session."""
    session = MagicMock()
    session.execute = AsyncMock()
    session.add = MagicMock()
    session.commit = AsyncMock()
    session.refresh = AsyncMock()

    # Default mock result behavior
    mock_result = MagicMock()
    mock_result.scalars.return_value.first.return_value = None
    mock_result.scalars.return_value.all.return_value = []
    session.execute.return_value = mock_result

    return session


@pytest.fixture
def mock_policy_engine():
    """Mocks the policy engine to bypass permission checks."""
    with patch("backend.services.patient_service.policy_engine") as mock:
        mock.check_permission.return_value = True
        mock.get_policy.return_value = MagicMock(allowed_fields=None)
        yield mock


@pytest.fixture
def patient_service(mock_db_session):
    """Returns an instance of PatientService with mocked DB."""
    return PatientService(db=mock_db_session, tenant_id=1)


async def test_create_patient_success(patient_service, mock_db_session, mock_policy_engine):
    """Test successful patient creation."""
    # Setup
    patient_data = PatientCreate(
        name="John Doe",
        phone="1234567890",
        age=30,
        address="123 Main St",
        medical_history="None",
    )

    # Mocking existing check to return None (no duplicate)
    mock_result = MagicMock()
    mock_result.scalars.return_value.first.return_value = None
    mock_db_session.execute.return_value = mock_result

    # Act
    result = await patient_service.create_patient(patient_data, creator_role="doctor")

    # Assert
    assert result.name == "John Doe"
    mock_db_session.add.assert_called_once()
    mock_db_session.commit.assert_called_once()


async def test_create_patient_duplicate(patient_service, mock_db_session, mock_policy_engine):
    """Test error when creating a duplicate patient."""
    # Setup
    patient_data = PatientCreate(name="Jane Doe", phone="9876543210")

    # Mocking existing check to return a patient (duplicate found)
    mock_patient = Patient(id=1, name="Jane Doe")
    mock_result = MagicMock()
    mock_result.scalars.return_value.first.return_value = mock_patient
    mock_db_session.execute.return_value = mock_result

    # Act & Assert
    with pytest.raises(ValueError, match="already exists"):
        await patient_service.create_patient(patient_data, creator_role="doctor")


async def test_get_patient_found(patient_service, mock_db_session):
    """Test retrieving an existing patient."""
    # Setup
    mock_patient = Patient(id=1, name="Alice", tenant_id=1)
    mock_result = MagicMock()
    mock_result.scalars.return_value.first.return_value = mock_patient
    mock_db_session.execute.return_value = mock_result

    # Act
    result = await patient_service.get_patient(patient_id=1)

    # Assert
    assert result == mock_patient
    assert result.name == "Alice"


async def test_get_patient_not_found(patient_service, mock_db_session):
    """Test retrieving a non-existent patient."""
    # Setup
    mock_result = MagicMock()
    mock_result.scalars.return_value.first.return_value = None
    mock_db_session.execute.return_value = mock_result

    # Act
    result = await patient_service.get_patient(patient_id=999)

    # Assert
    assert result is None


async def test_update_patient_success(patient_service, mock_db_session, mock_policy_engine):
    """Test successful patient update with valid version and atomic increment."""
    # Setup
    update_data = PatientUpdate(name="Bob Updated", version=1)
    existing_patient = Patient(id=1, name="Bob", tenant_id=1, version=1)

    mock_result = MagicMock()
    mock_result.scalars.return_value.first.return_value = existing_patient
    mock_db_session.execute.return_value = mock_result

    mock_policy_engine.get_policy.return_value = MagicMock(allowed_fields=["name"])

    # Act
    await patient_service.update_patient(
        patient_id=1, updates=update_data, updater_role="doctor"
    )

    # Assert
    assert existing_patient.name == "Bob Updated"
    assert existing_patient.version == 2
    mock_db_session.commit.assert_called_once()


async def test_update_patient_missing_version_rejected(patient_service, mock_db_session, mock_policy_engine):
    """Omitted or null version must raise PatientVersionRequiredError without mutating."""
    mock_policy_engine.get_policy.return_value = MagicMock(allowed_fields=["name", "medical_history"])

    for payload in (PatientUpdate(name="Bob"), PatientUpdate(name="Bob", version=None)):
        with pytest.raises(PatientVersionRequiredError):
            await patient_service.update_patient(
                patient_id=1, updates=payload, updater_role="doctor"
            )
    mock_db_session.commit.assert_not_called()


def test_patient_update_rejects_invalid_version_values():
    """Bool, float, string, zero, and negative versions must fail validation."""
    for bad_ver in (True, False, 0, -1, 1.5, "1", "abc", ""):
        with pytest.raises(ValueError):
            PatientUpdate.model_validate({"phone": "01012345678", "version": bad_ver})


async def test_update_patient_stale_version_conflict(patient_service, mock_db_session, mock_policy_engine):
    """Stale version raises PatientVersionConflictError with current_version and zero mutation."""
    existing_patient = Patient(id=1, name="Bob", medical_history="Penicillin allergy", tenant_id=1, version=3)
    mock_result = MagicMock()
    mock_result.scalars.return_value.first.return_value = existing_patient
    mock_db_session.execute.return_value = mock_result
    mock_policy_engine.get_policy.return_value = MagicMock(allowed_fields=["medical_history"])

    with pytest.raises(PatientVersionConflictError) as exc:
        await patient_service.update_patient(
            patient_id=1,
            updates=PatientUpdate(medical_history="", version=2),
            updater_role="doctor",
        )
    assert exc.value.current_version == 3
    assert existing_patient.medical_history == "Penicillin allergy"
    assert existing_patient.version == 3
    mock_db_session.commit.assert_not_called()


async def test_update_patient_receptionist_mixed_payload_forbidden_even_without_version(
    patient_service, mock_db_session, mock_policy_engine
):
    """Receptionist mixed payload with clinical fields fails with PermissionError before version checks."""
    mock_policy_engine.get_policy.return_value = MagicMock(
        allowed_fields=["phone", "medical_history", "notes"]
    )
    with pytest.raises(PermissionError):
        await patient_service.update_patient(
            patient_id=1,
            updates=PatientUpdate(phone="01099999999", medical_history=""),
            updater_role="receptionist",
        )
    mock_db_session.commit.assert_not_called()


async def test_update_patient_service_rejects_invalid_version_directly(
    patient_service, mock_db_session, mock_policy_engine
):
    """Direct callers bypassing Pydantic validation still hit PatientVersionInvalidError."""
    mock_policy_engine.get_policy.return_value = MagicMock(allowed_fields=["phone"])
    bad_update = PatientUpdate.model_construct(
        _fields_set={"phone", "version"}, phone="01099999999", version=True
    )
    with pytest.raises(PatientVersionInvalidError):
        await patient_service.update_patient(
            patient_id=1,
            updates=bad_update,
            updater_role="doctor",
        )
    mock_db_session.commit.assert_not_called()


def test_patient_update_empty_strings_coerced_to_none():
    """Verify that empty strings for optional numeric and date fields are coerced to None."""
    payload = {
        "name": "Jane Doe",
        "age": "",
        "default_price_list_id": "",
        "assigned_doctor_id": "",
        "date_of_birth": "",
    }
    update = PatientUpdate.model_validate(payload)
    dumped = update.model_dump(exclude_unset=True)
    assert dumped["name"] == "Jane Doe"
    assert dumped["age"] is None
    assert dumped["default_price_list_id"] is None
    assert dumped["assigned_doctor_id"] is None
    assert dumped["date_of_birth"] is None


def test_patient_create_empty_strings_coerced_to_none():
    """Verify that empty strings for PatientCreate optional numeric fields are coerced to None."""
    payload = {
        "name": "Jane Create",
        "age": "",
        "default_price_list_id": "",
        "assigned_doctor_id": "",
        "date_of_birth": "",
    }
    created = PatientCreate.model_validate(payload)
    assert created.age is None
    assert created.default_price_list_id is None
    assert created.assigned_doctor_id is None
    assert created.date_of_birth is None

