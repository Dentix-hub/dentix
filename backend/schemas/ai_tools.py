from decimal import Decimal
from typing import Optional, Literal, Annotated, Any, Dict, List
from pydantic import BaseModel, ConfigDict, Field, BeforeValidator, PlainSerializer
import re

from backend.core.money import format_canonical_money, parse_exact_egp_money


ExactPaymentMoney = Annotated[
    Annotated[Decimal, Field(gt=0, max_digits=14, decimal_places=2)],
    BeforeValidator(parse_exact_egp_money),
    PlainSerializer(lambda v: format_canonical_money(v), return_type=str, when_used="json"),
]


def parse_float_safely(v: Any) -> Optional[float]:
    if v is None:
        return None
    if isinstance(v, (float, int)):
        return float(v)
    # Handle string inputs
    s = str(v).strip()
    # Remove currency symbols and Arabic text
    clean = re.sub(r"[^\d\.,-]", "", s)

    # Handle thousands and decimal separators
    if len(clean) > 0:
        # Check if there's a separator followed by 1-2 digits at end (likely decimal)
        decimal_sep = None
        if clean.endswith(("0", "1", "2", "3", "4", "5", "6", "7", "8", "9")):
            # Look for possible decimal separators
            if "." in clean:
                parts = clean.split(".")
                if len(parts[-1]) <= 2:
                    decimal_sep = "."
            if "," in clean and decimal_sep is None:
                parts = clean.split(",")
                if len(parts[-1]) <= 2:
                    decimal_sep = ","

        if decimal_sep == ".":
            # Remove all commas (thousands separators)
            clean = clean.replace(",", "")
        elif decimal_sep == ",":
            # Remove all dots (thousands separators), replace decimal comma with point
            clean = clean.replace(".", "").replace(",", ".")
        else:
            # No decimal separator, remove all separators
            clean = clean.replace(",", "").replace(".", "")

    if not clean:
        return None
    try:
        return float(clean)
    except ValueError:
        return None


FlexibleFloat = Annotated[Optional[float], BeforeValidator(parse_float_safely)]
RequiredFlexibleFloat = Annotated[float, BeforeValidator(parse_float_safely)]


# ============================================================
# 1. PATIENT MANAGEMENT
# ============================================================
class GetPatientFileInput(BaseModel):
    patient_name: str = Field(..., description="اسم المريض الثلاثي أو الثنائي")


class GetFinancialRecordInput(BaseModel):
    patient_name: str = Field(..., description="اسم المريض")


class SearchPatientsInput(BaseModel):
    query: str = Field(
        ..., description="مثل: المرضى اللي عليهم فلوس، مرضى العصب، جدد اليوم"
    )


class GetPatientsWithBalanceInput(BaseModel):
    pass


class CreatePatientInput(BaseModel):
    patient_name: str = Field(..., description="اسم المريض الكامل")
    phone: str = Field(..., description="رقم التليفون")
    age: int = Field(..., description="السن بالسنوات")
    date_of_birth: Optional[str] = Field(None, description="تاريخ الميلاد (YYYY-MM-DD)")
    gender: Optional[Literal["male", "female"]] = Field(None, description="الجنس")
    email: Optional[str] = Field(None, description="البريد الإلكتروني")
    address: Optional[str] = Field(None, description="العنوان")
    chief_complaint: Optional[str] = Field(None, description="الشكوى الرئيسية")
    medical_history: Optional[str] = Field(None, description="التاريخ المرضي")
    notes: Optional[str] = Field(None, description="ملاحظات إضافية")
    assigned_doctor_id: Optional[int] = Field(None, ge=1, description="معرف الطبيب المعالج")
    default_price_list_id: Optional[int] = Field(None, ge=1, description="معرف قائمة الأسعار")


# ============================================================
# 2. APPOINTMENTS & SCHEDULING
# ============================================================
class GetAppointmentsInput(BaseModel):
    date: str = Field(..., description="التاريخ (today, tomorrow, YYYY-MM-DD)")


class FindAvailableSlotsInput(BaseModel):
    date: str = Field(..., description="التاريخ المطلوب")


class SmartBookAppointmentInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    patient_name: str = Field(..., description="اسم المريض")
    date: str = Field(..., description="التاريخ المفضل")
    time: str = Field(..., description="الوقت المفضل")
    reason: Optional[str] = Field(None, description="سبب الزيارة")
    duration: int = Field(30, ge=1, le=480, description="المدة بالدقائق")
    notes: Optional[str] = Field(None, description="ملاحظات اختيارية")
    doctor_id: Optional[int] = Field(None, ge=1, description="معرّف الطبيب اختياري")
    price_list_id: Optional[int] = Field(None, ge=1, description="معرّف الإجراء من قائمة الأسعار اختياري")


class CreateAppointmentInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    patient_name: str = Field(..., description="اسم المريض")
    date: str = Field(..., description="YYYY-MM-DD")
    time: str = Field(..., description="HH:MM")
    duration: int = Field(30, ge=1, le=480, description="المدة بالدقائق")
    notes: Optional[str] = Field(None, description="ملاحظات")
    doctor_id: Optional[int] = Field(None, ge=1, description="معرّف الطبيب اختياري")
    price_list_id: Optional[int] = Field(None, ge=1, description="معرّف الإجراء من قائمة الأسعار اختياري")


# ============================================================
# 3. MEDICAL SCRIBE
# ============================================================
class RecordMedicalNoteInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    patient_name: str = Field(..., description="اسم المريض")
    note_type: Literal["diagnosis", "procedure", "prescription", "followup", "general"] = Field(
        "general", description="نوع الملاحظة"
    )
    content: str = Field(..., min_length=1, max_length=20000, description="نص الملاحظة")
    storage_location: Optional[
        Literal["care_session", "session_procedure", "session_addendum", "patient_file"]
    ] = Field(None, description="موقع الحفظ المحدد")
    work_item_id: Optional[int] = Field(None, ge=1, description="معرّف الإجراء في الجلسة اختياري")
    tooth_number: Optional[str] = Field(None, max_length=32, description="رقم السن (FDI) اختياري")
    reason: Optional[str] = Field(
        None, max_length=500, description="سبب الملحق عند التوثيق على جلسة مكتملة"
    )


class AddTreatmentVoiceInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    patient_name: str = Field(..., description="اسم المريض")
    procedure: str = Field(..., description="اسم الإجراء")
    tooth_number: Optional[str] = Field(None, description="رقم السن")
    diagnosis: Optional[str] = Field(None, description="التشخيص")
    notes: Optional[str] = Field(None, description="ملاحظات إضافية")
    cost: FlexibleFloat = Field(None, ge=0, description="التكلفة")
    paid_amount: FlexibleFloat = Field(None, ge=0, description="المبلغ المدفوع")
    status: Optional[str] = Field(None, description="حالة العلاج (Pending, In Progress, Done)")


class ParseMedicalDictationInput(BaseModel):
    patient_name: Optional[str] = Field(None, description="اسم المريض")
    dictation: str = Field(..., description="النص الكامل للإملاء الطبي")


# ============================================================
# 4. CLINIC MANAGEMENT & STATS
# ============================================================
class GetProcedurePriceInput(BaseModel):
    procedure_name: str = Field(..., description="اسم الإجراء")
    patient_name: Optional[str] = Field(None, description="اسم المريض")


class GetDashboardStatsInput(BaseModel):
    period: str = Field("today", description="today/week/month/year")


class GetTodayPaymentsInput(BaseModel):
    pass


class GetClinicInfoInput(BaseModel):
    pass


class CreatePaymentInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    patient_name: str = Field(..., description="اسم المريض")
    amount: ExactPaymentMoney = Field(..., description="المبلغ المدفوع")
    notes: Optional[str] = Field(None, max_length=1000, description="ملاحظات أو مرجع الدفعة (اختياري)")


# ============================================================
# 5. RAG KNOWLEDGE BASE
# ============================================================
class LearnClinicInfoInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    info_text: str = Field(..., max_length=2000, description="المعلومة المراد حفظها")
    category: Optional[str] = Field(None, description="Category")


class ListMyKnowledgeInput(BaseModel):
    pass


class ForgetInfoInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_id: str = Field(..., max_length=128, description="رقم المعلومة")


# ============================================================
# 6. ANALYTICS
# ============================================================
class GetDoctorRankingInput(BaseModel):
    period: str = Field(..., description="month/year")


class ComparePeriodsInput(BaseModel):
    metric: str = Field(..., description="revenue/patients/appointments")
    period1: str = Field(..., description="this_week/this_month/this_year")
    period2: str = Field(..., description="last_week/last_month/last_year")


class GetTopProceduresInput(BaseModel):
    period: str = Field(..., description="week/month/year")
    limit: int = Field(5, description="العدد")


class GetRevenueTrendInput(BaseModel):
    period: str = Field(..., description="week/month/quarter/year")


# ============================================================
# 7. NOTIFICATIONS
# ============================================================
class SendAppointmentRemindersInput(BaseModel):
    date: str = Field(..., description="today/tomorrow/YYYY-MM-DD")


class SendWhatsappMessageInput(BaseModel):
    patient_name: str = Field(..., description="اسم المريض")
    message: str = Field(..., description="نص الرسالة")


# ============================================================
# 8. ADDITIONAL TOOLS
# ============================================================
class GetUsersListInput(BaseModel):
    pass


class GetExpensesInput(BaseModel):
    period: Optional[str] = Field(None, description="today/week/month")


class GetLabOrdersInput(BaseModel):
    status: Optional[str] = Field(None, description="pending/completed/all")


class GetRecentTreatmentsInput(BaseModel):
    pass


class GetAiStatsInput(BaseModel):
    period: str = Field(..., description="today/week/month")


class SummarizePatientInput(BaseModel):
    patient_name: str = Field(..., description="اسم المريض")


# ============================================================
# 9. EXTRA EXECUTOR TOOLS, ALIASES & CONVERSATIONAL INPUTS
# ============================================================
class GetProceduresListInput(BaseModel):
    procedure_name: Optional[str] = Field(
        None, description="اسم الإجراء المطلوب (اختياري عند عرض القائمة)"
    )
    patient_name: Optional[str] = Field(
        None, description="اسم المريض لحساب الخصم التأميني (اختياري)"
    )


class UpdateToothStatusInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    patient_name: str = Field(..., description="اسم المريض")
    tooth_number: str = Field(..., description="رقم السن (FDI أو نصي)")
    condition: Optional[str] = Field(None, description="حالة السن الجديدة")
    notes: Optional[str] = Field(None, description="ملاحظات إضافية")


class GetSubscriptionInfoInput(BaseModel):
    pass


class ConversationalOutputInput(BaseModel):
    text: Optional[str] = Field(None, description="النص الحواري الموجه للمستخدم")
    message: Optional[str] = Field(None, description="رسالة الرد المباشر")


# ============================================================
# 10. TYPED TOOL OUTPUT SCHEMAS
# ============================================================
class ToolExecutionOutput(BaseModel):
    model_config = ConfigDict(extra="allow")

    message: str = Field(..., description="الرسالة النصية الموجهة للمستخدم")
    success: Optional[bool] = Field(None, description="حالة نجاح التنفيذ")
    error: Optional[str] = Field(None, description="رسالة الخطأ إن وجدت")
    error_code: Optional[str] = Field(None, description="كود الخطأ المعياري")

    # T032: typed read provenance and safe value projection.  These fields are
    # server-owned; client or model output can never supply them.
    provenance: Optional[Dict[str, Any]] = Field(None, description="مصدر/فترة/سياسة/وقت الجلب")
    display: Optional[Dict[str, Any]] = Field(None, description="قيم آمنة بنصوص عشرية exact")
    missing_data: Optional[List[str]] = Field(None, description="حقول مفقودة صراحةً")
    redacted_fields: Optional[List[str]] = Field(None, description="حقول محجوبة بصلاحية الدور")
    unavailable: Optional[bool] = Field(None, description="المصدر غير متاح")


class PatientReadOutput(ToolExecutionOutput):
    patients: Optional[List[Dict[str, Any]]] = None
    patient: Optional[Dict[str, Any]] = None
    summary: Optional[str] = None


class PatientWriteOutput(ToolExecutionOutput):
    patient_id: Optional[int] = None
    name: Optional[str] = None
    requires_confirmation: Optional[bool] = None


class AppointmentReadOutput(ToolExecutionOutput):
    appointments: Optional[List[Dict[str, Any]]] = None
    available_slots: Optional[List[Any]] = None
    date: Optional[str] = None


class AppointmentWriteOutput(ToolExecutionOutput):
    appointment_id: Optional[int] = None
    requires_confirmation: Optional[bool] = None


class ClinicalReadOutput(ToolExecutionOutput):
    treatments: Optional[List[Dict[str, Any]]] = None
    orders: Optional[List[Dict[str, Any]]] = None


class ClinicalWriteOutput(ToolExecutionOutput):
    treatment_id: Optional[int] = None
    note_id: Optional[int] = None
    tooth_number: Optional[str] = None
    parsed_dictation: Optional[Dict[str, Any]] = None
    requires_confirmation: Optional[bool] = None


class FinanceReadOutput(ToolExecutionOutput):
    balance: Optional[float] = None
    total_cost: Optional[float] = None
    total_paid: Optional[float] = None
    payments: Optional[List[Dict[str, Any]]] = None
    expenses: Optional[List[Dict[str, Any]]] = None
    procedures: Optional[List[Dict[str, Any]]] = None
    price: Optional[float] = None


class FinanceWriteOutput(ToolExecutionOutput):
    payment_id: Optional[int] = None
    remaining_balance: Optional[float] = None
    requires_confirmation: Optional[bool] = None


class AdminReadOutput(ToolExecutionOutput):
    stats: Optional[Dict[str, Any]] = None
    knowledge: Optional[List[Dict[str, Any]]] = None
    users: Optional[List[Dict[str, Any]]] = None
    subscription: Optional[Dict[str, Any]] = None


class AdminWriteOutput(ToolExecutionOutput):
    knowledge_id: Optional[int] = None
    deleted_count: Optional[int] = None
    requires_confirmation: Optional[bool] = None


class ExternalIntegrationUnavailableOutput(ToolExecutionOutput):
    integration_status: str = Field(
        "not_configured", description="حالة التكامل الخارجي (غير مفعل)"
    )
    sent: bool = Field(False, description="لم يتم الإرسال الفعلي")


class ConversationalToolOutput(ToolExecutionOutput):
    text: Optional[str] = None


def __getattr__(name: str) -> Any:
    """
    Derive legacy schema maps directly from the single ToolCatalog (T007)
    without maintaining independent dictionary literals or causing circular imports.
    """
    if name == "TOOL_SCHEMA_MAP":
        from backend.ai.tools.registry import tool_registry

        return tool_registry.input_schema_map()
    if name == "TOOL_OUTPUT_SCHEMA_MAP":
        from backend.ai.tools.registry import tool_registry

        return tool_registry.output_schema_map()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
