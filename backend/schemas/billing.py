"""Billing and financial schemas."""

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, field_validator
from typing import Optional, List
from datetime import datetime, date
from decimal import Decimal
from backend.core.money import Money, NonNegativeMoney, PositiveMoney

FORBIDDEN_EXPENSE_CATEGORY = "laboratory"
FORBIDDEN_EXPENSE_CATEGORY_MESSAGE = "مدفوعات المعامل تتسجل من صفحة المعامل، مش من المصروفات"
ALLOWED_PAYMENT_METHODS = (
    "cash",
    "card",
    "bank_transfer",
    "instapay",
    "vodafone_cash",
    "insurance",
    "cheque",
    "other",
)


def validate_not_laboratory_category(category: Optional[str]) -> Optional[str]:
    if category is not None and category.strip().lower() == FORBIDDEN_EXPENSE_CATEGORY:
        raise ValueError(FORBIDDEN_EXPENSE_CATEGORY_MESSAGE)
    return category


ExpectedClinicFileNumber = Optional[StrictInt | StrictStr]


class PaymentBase(BaseModel):
    patient_id: int
    doctor_id: Optional[int] = None
    amount: PositiveMoney
    date: Optional[datetime] = None
    notes: Optional[str] = None
    payment_method: str = "cash"

    @field_validator("payment_method")
    @classmethod
    def validate_payment_method(cls, value: str) -> str:
        normalized = (value or "").strip().lower()
        if normalized not in ALLOWED_PAYMENT_METHODS:
            raise ValueError(
                "Unsupported payment method. Allowed: "
                + ", ".join(ALLOWED_PAYMENT_METHODS)
            )
        return normalized


class PaymentCreate(PaymentBase):
    expected_clinic_file_number: ExpectedClinicFileNumber = None

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "patient_id": 1,
                    "amount": 250.0,
                    "notes": "Payment for composite filling",
                }
            ]
        }
    )


class PaymentVoidRequest(BaseModel):
    reason: Optional[str] = Field(default=None, max_length=500)


class Payment(PaymentBase):
    id: int
    date: datetime
    patient_name: Optional[str] = None
    patient_file_number: Optional[int] = None
    patient_clinic_file_number: Optional[int] = None
    receipt_number: Optional[int] = None
    is_voided: bool = False
    voided_at: Optional[datetime] = None
    void_reason: Optional[str] = None

    model_config = ConfigDict(from_attributes=True)


class ExpenseBase(BaseModel):
    item_name: str
    cost: PositiveMoney
    category: str
    date: date
    notes: Optional[str] = None


class ExpenseCreate(ExpenseBase):
    @field_validator("category")
    @classmethod
    def validate_category(cls, value: str) -> str:
        return validate_not_laboratory_category(value)

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "item_name": "Dental composite material",
                    "cost": 1200.0,
                    "category": "Materials",
                    "date": "2026-04-14",
                    "notes": "Monthly restock",
                }
            ]
        }
    )


class Expense(ExpenseBase):
    id: int

    model_config = ConfigDict(from_attributes=True)


class FinancialStats(BaseModel):
    total_revenue: float
    total_received: float
    outstanding: NonNegativeMoney
    gross_receivables: NonNegativeMoney = Decimal("0.00")
    patient_credit_liabilities: NonNegativeMoney = Decimal("0.00")
    net_position: Money = Decimal("0.00")
    monthly_revenue: float
    total_expenses: float = 0.0
    net_profit: float = 0.0
    today_revenue: float = 0.0
    today_received: float = 0.0
    today_outstanding: float = 0.0
    today_expenses: float = 0.0


class DashboardStats(BaseModel):
    total_patients: int
    new_patients_today: int
    total_appointments_today: int
    revenue_chart: List[dict] = []
    total_revenue: float
    total_received: float
    outstanding: NonNegativeMoney
    gross_receivables: NonNegativeMoney = Decimal("0.00")
    patient_credit_liabilities: NonNegativeMoney = Decimal("0.00")
    net_position: Money = Decimal("0.00")
    monthly_revenue: float
    total_expenses: float = 0.0
    net_profit: float = 0.0
    today_revenue: float = 0.0
    today_received: float = 0.0
    today_outstanding: float = 0.0
    today_expenses: float = 0.0
    business_date: Optional[str] = None
    tenant_timezone: Optional[str] = None


# --- Printable Invoice (server-authoritative DTO; clients print, never recompute) ---

class InvoiceLineItem(BaseModel):
    id: int
    date: Optional[datetime] = None
    procedure: Optional[str] = None
    diagnosis: Optional[str] = None
    tooth_number: Optional[int] = None
    tooth_numbers: Optional[str] = None
    status: Optional[str] = None
    cost: NonNegativeMoney
    discount: NonNegativeMoney
    net_amount: NonNegativeMoney


class InvoicePayment(BaseModel):
    id: int
    date: Optional[datetime] = None
    amount: PositiveMoney
    notes: Optional[str] = None


class InvoiceTotals(BaseModel):
    gross_total: NonNegativeMoney
    discount_total: NonNegativeMoney
    net_total: Money
    paid_total: Money
    remaining_total: Money
    general_discount_total: NonNegativeMoney = Decimal("0.00")
    refund_total: NonNegativeMoney = Decimal("0.00")
    transfer_net: Money = Decimal("0.00")


class PatientDiscountCreate(BaseModel):
    patient_id: int
    expected_clinic_file_number: ExpectedClinicFileNumber = None
    amount: PositiveMoney
    doctor_id: Optional[int] = None
    date: Optional[datetime] = None
    notes: Optional[str] = Field(default=None, max_length=1000)


class PatientRefundCreate(BaseModel):
    patient_id: int
    expected_clinic_file_number: ExpectedClinicFileNumber = None
    amount: PositiveMoney
    doctor_id: Optional[int] = None
    date: Optional[datetime] = None
    notes: Optional[str] = Field(default=None, max_length=1000)


class PatientCreditTransferCreate(BaseModel):
    source_patient_id: int
    destination_patient_id: int
    source_expected_clinic_file_number: ExpectedClinicFileNumber = None
    destination_expected_clinic_file_number: ExpectedClinicFileNumber = None
    amount: PositiveMoney
    source_doctor_id: Optional[int] = None
    destination_doctor_id: Optional[int] = None
    date: Optional[datetime] = None
    notes: Optional[str] = Field(default=None, max_length=1000)


class PatientAccountAdjustmentVoid(BaseModel):
    reason: Optional[str] = Field(default=None, max_length=500)


class PatientAccountAdjustmentOut(BaseModel):
    id: int
    tenant_id: int
    patient_id: int
    adjustment_type: str
    amount: PositiveMoney
    doctor_id: Optional[int] = None
    doctor_name: Optional[str] = None
    counterparty_patient_id: Optional[int] = None
    counterparty_patient_name: Optional[str] = None
    transfer_group_id: Optional[str] = None
    date: datetime
    notes: Optional[str] = None
    created_by_user_id: Optional[int] = None
    is_voided: bool = False
    voided_at: Optional[datetime] = None
    void_reason: Optional[str] = None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class PatientAccountSummaryOut(BaseModel):
    patient_id: int
    gross_treatments: NonNegativeMoney
    treatment_discounts: NonNegativeMoney
    general_discounts: NonNegativeMoney
    total_discounts: NonNegativeMoney
    net_invoiced: Money
    gross_paid: NonNegativeMoney
    refunds: NonNegativeMoney
    transfers_out: NonNegativeMoney
    transfers_in: NonNegativeMoney
    net_paid: Money
    account_balance: Money
    outstanding_balance: NonNegativeMoney
    credit_balance: NonNegativeMoney
    suggested_doctor_id: Optional[int] = None


class PatientAccountAdjustmentsResponse(BaseModel):
    summary: PatientAccountSummaryOut
    adjustments: List[PatientAccountAdjustmentOut]


class PatientInvoice(BaseModel):
    invoice_number: str
    currency: str
    clinic_name: str
    clinic_tagline: Optional[str] = None
    clinic_address: Optional[str] = None
    clinic_phone: Optional[str] = None
    patient_id: int
    patient_name: str
    clinic_file_number: Optional[int] = None
    patient_phone: Optional[str] = None
    data_as_of: Optional[datetime] = None
    line_items: List[InvoiceLineItem]
    payments: List[InvoicePayment]
    adjustments: List[PatientAccountAdjustmentOut] = Field(default_factory=list)
    totals: InvoiceTotals


class CreditAllocationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    patient_id: StrictInt = Field(gt=0)
    expected_clinic_file_number: StrictInt | StrictStr
    treatment_id: StrictInt = Field(gt=0)
    amount: PositiveMoney

    @field_validator("amount", mode="before")
    @classmethod
    def reject_boolean_amount(cls, value):
        if isinstance(value, bool):
            raise ValueError("Amount must be monetary")
        return value
