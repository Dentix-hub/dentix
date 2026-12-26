from pydantic import BaseModel, Field, ConfigDict, field_serializer, field_validator
from typing import Optional, List
from datetime import date, datetime
from enum import Enum
from decimal import Decimal

from backend.core.money import NonNegativeMoney, NonNegativeUnitMoney
from backend.utils.tenant_time import serialize_utc_datetime


class WarehouseType(str, Enum):
    MAIN = "MAIN"
    CLINIC = "CLINIC"


class MaterialType(str, Enum):
    DIVISIBLE = "DIVISIBLE"
    NON_DIVISIBLE = "NON_DIVISIBLE"
    REUSABLE = "REUSABLE"


def normalize_material_type(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    cleaned = str(value).strip()
    upper = cleaned.upper()
    if upper in ("INDIVISIBLE", "NON_DIVISIBLE"):
        return "NON_DIVISIBLE"
    if upper in ("DIVISIBLE", "REUSABLE"):
        return upper
    return cleaned


# --- MATERIAL CATEGORY ---
class MaterialCategoryCreate(BaseModel):
    name_en: str
    name_ar: str
    default_type: str = "DIVISIBLE"
    default_unit: str = "g"

    @field_validator("default_type", mode="before")
    @classmethod
    def _normalize_default_type(cls, value: Optional[str]) -> str:
        return normalize_material_type(value) or "DIVISIBLE"


class MaterialCategoryOut(BaseModel):
    id: int
    name_en: str
    name_ar: str
    default_type: str = "DIVISIBLE"
    default_unit: str = "g"

    class Config:
        from_attributes = True


# --- WAREHOUSE ---
class WarehouseBase(BaseModel):
    name: str = Field(..., title="Warehouse Name")
    type: WarehouseType = Field(default=WarehouseType.MAIN)


class WarehouseCreate(WarehouseBase):
    pass


class WarehouseRead(WarehouseBase):
    id: int
    tenant_id: int

    class Config:
        from_attributes = True


# --- MATERIAL ---
class MaterialBase(BaseModel):
    name: str
    type: str  # Was MaterialType, but DB has categories like 'Restorative'
    base_unit: str
    alert_threshold: int = 10
    packaging_ratio: float = 1.0
    standard_price: Optional[NonNegativeMoney] = Decimal("0.00")
    max_uses: Optional[int] = 1
    category_id: Optional[int] = None
    brand: Optional[str] = None

    @field_validator("type", mode="before")
    @classmethod
    def _normalize_type(cls, value: Optional[str]) -> Optional[str]:
        return normalize_material_type(value)


class MaterialCreate(MaterialBase):
    alert_threshold: int = Field(10, ge=0)
    packaging_ratio: float = Field(1.0, gt=0)
    max_uses: Optional[int] = Field(1, ge=1)


class MaterialUpdate(BaseModel):
    name: Optional[str] = None
    type: Optional[str] = None  # Relaxed to match MaterialBase
    base_unit: Optional[str] = None
    alert_threshold: Optional[int] = Field(None, ge=0)
    packaging_ratio: Optional[float] = Field(None, gt=0)
    standard_price: Optional[NonNegativeMoney] = None
    max_uses: Optional[int] = Field(None, ge=1)
    category_id: Optional[int] = None
    brand: Optional[str] = None

    @field_validator("type", mode="before")
    @classmethod
    def _normalize_type(cls, value: Optional[str]) -> Optional[str]:
        return normalize_material_type(value)


class MaterialRead(MaterialBase):
    id: int
    tenant_id: int
    has_history: bool = False
    category: Optional[MaterialCategoryOut] = None

    class Config:
        from_attributes = True


# --- BATCH ---
class BatchBase(BaseModel):
    batch_number: str
    expiry_date: date
    supplier: Optional[str] = None
    cost_per_unit: NonNegativeUnitMoney = Decimal("0.000000")


class BatchCreate(BatchBase):
    material_id: int


class BatchRead(BatchBase):
    id: int
    material_id: int
    tenant_id: int
    created_at: datetime
    cost_per_unit: Optional[NonNegativeUnitMoney] = None

    material: Optional[MaterialRead] = None

    class Config:
        from_attributes = True


# --- STOCK ITEM ---
class StockItemBase(BaseModel):
    warehouse_id: int
    batch_id: int
    quantity: float


class StockItemRead(StockItemBase):
    id: int
    tenant_id: int
    batch: Optional[BatchRead] = None
    warehouse: Optional[WarehouseRead] = None

    class Config:
        from_attributes = True


# --- MATERIAL SESSION ---
class MaterialSessionBase(BaseModel):
    stock_item_id: int
    status: str = "ACTIVE"
    remaining_est: float = 1.0


class MaterialSessionCreate(MaterialSessionBase):
    pass


class MaterialSessionRead(MaterialSessionBase):
    id: int
    opened_at: datetime
    closed_at: Optional[datetime] = None
    current_uses: int = 0
    doctor_id: Optional[int] = None
    stock_item: Optional[StockItemRead] = None

    class Config:
        from_attributes = True

    @field_serializer("opened_at", "closed_at")
    def _serialize_utc_timestamps(self, value: Optional[datetime]) -> Optional[str]:
        return serialize_utc_datetime(value)


# --- COMPOSITE READ MODELS (For Dashboard) ---
class MaterialStockSummary(BaseModel):
    material_id: int
    material_name: str
    material_type: str
    brand: Optional[str] = None
    total_quantity: float
    unit: str
    alert_status: str  # OK, LOW, CRITICAL
    batches_count: int
    packaging_ratio: Optional[float] = 1.0
    standard_price: Optional[float] = 0.0
    alert_threshold: Optional[int] = 10
    category_id: Optional[int] = None
    category_name_ar: Optional[str] = None
    category_name_en: Optional[str] = None
    max_uses: Optional[int] = 1
    has_history: bool = False


class ConsumptionItem(BaseModel):
    material_id: int
    quantity: float = Field(..., gt=0)
    batch_id: Optional[int] = None
    patient_id: Optional[int] = None


class StockReceiveRequest(BaseModel):
    material_id: int
    warehouse_id: int
    quantity: float = Field(..., gt=0)
    batch: BatchBase


class StockTransferRequest(BaseModel):
    stock_item_id: int
    target_warehouse_id: int
    quantity: float = Field(..., gt=0)


class StockMovementRead(BaseModel):
    id: int
    stock_item_id: int
    change_amount: float
    reason: str
    performed_by: int
    created_at: datetime

    class Config:
        from_attributes = True


class SessionCloseRequest(BaseModel):
    total_consumed: Optional[float] = (
        None  # Optional - will be auto-calculated from treatments if not provided
    )
    disposal_reason: Optional[str] = None


class ProcedureWeightBase(BaseModel):
    procedure_id: int
    material_id: Optional[int] = None
    category_id: Optional[int] = None
    weight: float = 1.0


class ProcedureWeightUpdate(BaseModel):
    procedure_name: str  # Use name for easier UI mapping
    material_id: Optional[int] = None
    category_id: Optional[int] = None
    weight: float = Field(..., gt=0)


class ProcedureName(BaseModel):
    name: str

    class Config:
        from_attributes = True


class ProcedureWeightRead(ProcedureWeightBase):
    id: int
    tenant_id: Optional[int] = None
    current_average_usage: float = 0.0
    sample_size: int = 0
    procedure: Optional[ProcedureName] = None
    category: Optional[MaterialCategoryOut] = None

    class Config:
        from_attributes = True


# --- TREATMENT MATERIAL USAGE ---
class TreatmentMaterialUsageCreate(BaseModel):
    material_id: int
    treatment_id: Optional[int] = None
    care_session_id: Optional[int] = None
    work_item_id: Optional[int] = None
    session_id: Optional[int] = None
    weight_score: float = 1.0
    quantity_used: Optional[float] = None
    is_manual_override: bool = False


class TreatmentMaterialUsageOut(BaseModel):
    id: int
    treatment_id: Optional[int] = None
    care_session_id: Optional[int] = None
    work_item_id: Optional[int] = None
    material_id: int
    session_id: Optional[int] = None
    weight_score: float
    quantity_used: Optional[float] = None
    cost_calculated: Optional[float] = None
    is_manual_override: bool
    tenant_id: int
    created_at: Optional[datetime] = None

    class Config:
        from_attributes = True


# --- SUGGESTED MATERIAL (Resolution Engine Response) ---
class SuggestedMaterial(BaseModel):
    category_id: int
    category_name_en: str
    category_name_ar: str
    material_id: Optional[int] = None
    material_name: Optional[str] = None
    material_type: str  # DIVISIBLE / NON_DIVISIBLE
    base_unit: str
    weight: float = 1.0
    suggested_quantity: Optional[float] = None
    confidence: float = 0.8
    reason: str = "Standard Protocol"
    has_active_session: bool = False
    session_id: Optional[int] = None
    brand: Optional[str] = None
    alternatives: List["SuggestedMaterialAlternative"] = []


class SuggestedMaterialAlternative(BaseModel):
    id: int
    name: str
    brand: Optional[str] = None
    in_stock: bool = True


class CheckAvailabilityItem(BaseModel):
    material_id: int
    quantity: float = Field(default=0, ge=0)


class CheckAvailabilityRequest(BaseModel):
    materials: List[CheckAvailabilityItem] = Field(default_factory=list)
    patient_id: Optional[int] = None
