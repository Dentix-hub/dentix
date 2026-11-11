"""
Single Unified Tool Catalog & Definitions (T007 / D16, D17).

This module is the single source of truth for:
- The 32 canonical default tools (included in LLM prompt schemas)
- The 3 explicit aliases (`add_treatment`, `analyze_medical_dictation`, `get_procedures_list`)
- The 2 extra executable tools (`update_tooth_status`, `get_subscription_info`)
- The 2 conversational output pseudo-tools (`greeting`, `response`)
- The 3 unavailable phantom policy names (`add_expense`, `update_patient_record`, `get_working_hours`)

No secondary independent tool tables or default-allow fallbacks are permitted.
"""

from typing import TYPE_CHECKING, Dict, List, Tuple

from backend.ai.tools.base import (
    Tool,
    ToolDefinition,
    UnavailableToolRecord,
    roles_for_permission,
)
from backend.ai.tools.security import RiskLevel
from backend.core.commercial_registry import CapabilityKey, OperationClass
from backend.core.permissions import Permission
from backend.schemas.ai_tools import (
    AddTreatmentVoiceInput,
    AdminReadOutput,
    AdminWriteOutput,
    AppointmentReadOutput,
    AppointmentWriteOutput,
    ClinicalReadOutput,
    ClinicalWriteOutput,
    ComparePeriodsInput,
    ConversationalOutputInput,
    ConversationalToolOutput,
    CreateAppointmentInput,
    CreatePatientInput,
    CreatePaymentInput,
    ExternalIntegrationUnavailableOutput,
    FinanceReadOutput,
    FinanceWriteOutput,
    FindAvailableSlotsInput,
    ForgetInfoInput,
    GetAiStatsInput,
    GetAppointmentsInput,
    GetClinicInfoInput,
    GetDashboardStatsInput,
    GetDoctorRankingInput,
    GetExpensesInput,
    GetFinancialRecordInput,
    GetLabOrdersInput,
    GetPatientFileInput,
    GetPatientsWithBalanceInput,
    GetProcedurePriceInput,
    GetProceduresListInput,
    GetRecentTreatmentsInput,
    GetRevenueTrendInput,
    GetSubscriptionInfoInput,
    GetTodayPaymentsInput,
    GetTopProceduresInput,
    GetUsersListInput,
    LearnClinicInfoInput,
    ListMyKnowledgeInput,
    ParseMedicalDictationInput,
    PatientReadOutput,
    PatientWriteOutput,
    RecordMedicalNoteInput,
    SearchPatientsInput,
    SendAppointmentRemindersInput,
    SendWhatsappMessageInput,
    SmartBookAppointmentInput,
    SummarizePatientInput,
    UpdateToothStatusInput,
)

if TYPE_CHECKING:
    from .registry import ToolRegistry


def _build_core_definitions() -> List[ToolDefinition]:
    """Build the 32 canonical default tool definitions."""
    return [
        # ============================================================
        # 1. PATIENT MANAGEMENT
        # ============================================================
        ToolDefinition(
            name="get_patient_file",
            canonical_name="get_patient_file",
            description="استرجاع الملف الطبي للمريض (التفاصيل، آخر العلاجات، التاريخ الطبي).",
            parameters={"patient_name": "الاسم الثلاثي أو الثنائي"},
            input_schema=GetPatientFileInput,
            output_schema=PatientReadOutput,
            complexity="simple",
            is_write=False,
            operation_class=OperationClass.READ_HISTORY.value,
            risk_level=RiskLevel.SAFE,
            requires_confirmation=False,
            policy_intent="read",
            required_permission=Permission.PATIENT_READ,
            capability=CapabilityKey.CLINICAL.value,
            allowed_roles=["doctor", "receptionist", "admin", "manager", "super_admin"],
            handler_key="patient.get_patient_file",
        ),
        ToolDefinition(
            name="get_financial_record",
            canonical_name="get_financial_record",
            description="⚠️ حسابات مريض محدد فقط (ليس العيادة). يعرض الديون والمدفوعات لمريض معين.",
            parameters={"patient_name": "الاسم"},
            input_schema=GetFinancialRecordInput,
            output_schema=FinanceReadOutput,
            complexity="simple",
            is_write=False,
            operation_class=OperationClass.READ_HISTORY.value,
            risk_level=RiskLevel.SAFE,
            requires_confirmation=False,
            policy_intent="read",
            required_permission=Permission.RECEIVABLE_READ,
            capability=CapabilityKey.BILLING.value,
            allowed_roles=["receptionist", "accountant", "admin", "manager", "super_admin"],
            handler_key="finance.get_financial_record",
        ),
        ToolDefinition(
            name="search_patients",
            canonical_name="search_patients",
            description="البحث عن مرضى معينين بمواصفات محددة.",
            parameters={"query": "مثل: المرضى اللي عليهم فلوس، مرضى العصب، جدد اليوم"},
            input_schema=SearchPatientsInput,
            output_schema=PatientReadOutput,
            complexity="simple",
            is_write=False,
            operation_class=OperationClass.READ_HISTORY.value,
            risk_level=RiskLevel.SAFE,
            requires_confirmation=False,
            policy_intent="read",
            required_permission=Permission.PATIENT_SEARCH,
            capability=CapabilityKey.CLINICAL.value,
            allowed_roles=["doctor", "receptionist", "admin", "manager", "super_admin"],
            handler_key="patient.search_patients",
        ),
        ToolDefinition(
            name="get_patients_with_balance",
            canonical_name="get_patients_with_balance",
            description="قائمة المرضى الذين عليهم مبالغ مستحقة.",
            parameters={},
            input_schema=GetPatientsWithBalanceInput,
            output_schema=FinanceReadOutput,
            complexity="simple",
            is_write=False,
            operation_class=OperationClass.READ_HISTORY.value,
            risk_level=RiskLevel.SAFE,
            requires_confirmation=False,
            policy_intent="read",
            required_permission=Permission.RECEIVABLE_READ,
            capability=CapabilityKey.BILLING.value,
            allowed_roles=["receptionist", "accountant", "admin", "manager", "super_admin"],
            handler_key="patient.get_patients_with_balance",
        ),
        ToolDefinition(
            name="create_patient",
            canonical_name="create_patient",
            description="""⭐ تسجيل مريض جديد / فتح ملف جديد.
        استخدم هذه الأداة عندما يقول المستخدم: "سجل مريض"، "ضيف مريض"، "مريض جديد"، "افتح ملف"، "أضف مريض".
        ⚠️ لا تستدعي الأداة إذا كانت البيانات ناقصة (الاسم، السن، التليفون) - اسأل المستخدم أولاً باستخدام response.""",
            parameters={
                "patient_name": "الاسم الكامل (مطلوب)",
                "phone": "رقم التليفون (مطلوب)",
                "age": "السن بالسنوات (مطلوب)",
                "gender": "الجنس (اختياري - male/female)",
                "chief_complaint": "الشكوى الرئيسية (اختياري)",
                "medical_history": "التاريخ المرضي (اختياري)",
                "notes": "ملاحظات إضافية (اختياري)",
            },
            input_schema=CreatePatientInput,
            output_schema=PatientWriteOutput,
            complexity="complex",
            is_write=True,
            operation_class=OperationClass.WRITE_BUSINESS.value,
            risk_level=RiskLevel.WRITE,
            requires_confirmation=True,
            policy_intent="create",
            required_permission=Permission.PATIENT_CREATE,
            capability=CapabilityKey.CLINICAL.value,
            allowed_roles=["doctor", "receptionist", "admin", "manager", "super_admin"],
            handler_key="patient.create_patient",
        ),
        # ============================================================
        # 2. APPOINTMENTS & SCHEDULING
        # ============================================================
        ToolDefinition(
            name="get_appointments",
            canonical_name="get_appointments",
            description="عرض قائمة المواعيد والحجوزات المسجلة ليوم محدد. استخدم للإجابة على: مين حاجز، مين جاي، جدول اليوم، المواعيد النهاردة.",
            parameters={"date": "التاريخ (today, tomorrow, YYYY-MM-DD)"},
            input_schema=GetAppointmentsInput,
            output_schema=AppointmentReadOutput,
            complexity="simple",
            is_write=False,
            operation_class=OperationClass.READ_HISTORY.value,
            risk_level=RiskLevel.SAFE,
            requires_confirmation=False,
            policy_intent="read",
            required_permission=Permission.APPOINTMENT_READ,
            capability=CapabilityKey.CLINICAL.value,
            allowed_roles=[
                "doctor",
                "receptionist",
                "assistant",
                "admin",
                "manager",
                "super_admin",
            ],
            handler_key="appointment.get_appointments",
        ),
        ToolDefinition(
            name="find_available_slots",
            canonical_name="find_available_slots",
            description="البحث عن مواعيد فارغة فقط (بدون حجز).",
            parameters={"date": "التاريخ المطلوب"},
            input_schema=FindAvailableSlotsInput,
            output_schema=AppointmentReadOutput,
            complexity="simple",
            is_write=False,
            operation_class=OperationClass.READ_HISTORY.value,
            risk_level=RiskLevel.SAFE,
            requires_confirmation=False,
            policy_intent="read",
            required_permission=Permission.APPOINTMENT_READ,
            capability=CapabilityKey.CLINICAL.value,
            allowed_roles=[
                "doctor",
                "receptionist",
                "assistant",
                "admin",
                "manager",
                "super_admin",
            ],
            handler_key="appointment.find_available_slots",
        ),
        ToolDefinition(
            name="smart_book_appointment",
            canonical_name="smart_book_appointment",
            description="تسجيل حجز جديد لمريض. لا تستخدم هذه الأداة للاستعلام عن المواعيد.",
            parameters={
                "patient_name": "الاسم",
                "date": "التاريخ المفضل",
                "time": "الوقت المفضل (صباح/مساء أو ساعة محددة)",
                "reason": "سبب الزيارة (اختياري)",
                "duration": "المدة بالدقائق (افتراضي 30)",
            },
            input_schema=SmartBookAppointmentInput,
            output_schema=AppointmentWriteOutput,
            complexity="complex",
            is_write=True,
            operation_class=OperationClass.WRITE_BUSINESS.value,
            risk_level=RiskLevel.WRITE,
            requires_confirmation=True,
            policy_intent="create",
            required_permission=Permission.APPOINTMENT_CREATE,
            capability=CapabilityKey.CLINICAL.value,
            allowed_roles=["doctor", "receptionist", "admin", "manager", "super_admin"],
            handler_key="appointment.smart_book_appointment",
        ),
        ToolDefinition(
            name="create_appointment",
            canonical_name="create_appointment",
            description="حجز موعد جديد مباشرة (يتطلب تاريخ ووقت دقيق).",
            parameters={
                "patient_name": "الاسم",
                "date": "YYYY-MM-DD",
                "time": "HH:MM",
                "duration": "المدة بالدقائق",
                "notes": "ملاحظات",
            },
            input_schema=CreateAppointmentInput,
            output_schema=AppointmentWriteOutput,
            complexity="simple",
            is_write=True,
            operation_class=OperationClass.WRITE_BUSINESS.value,
            risk_level=RiskLevel.WRITE,
            requires_confirmation=True,
            policy_intent="create",
            required_permission=Permission.APPOINTMENT_CREATE,
            capability=CapabilityKey.CLINICAL.value,
            allowed_roles=["doctor", "receptionist", "admin", "manager", "super_admin"],
            handler_key="appointment.create_appointment",
        ),
        # ============================================================
        # 3. MEDICAL SCRIBE & VOICE NOTES (Advanced)
        # ============================================================
        ToolDefinition(
            name="record_medical_note",
            canonical_name="record_medical_note",
            description="تسجيل ملاحظة طبية نصية أو صوتية في ملف المريض.",
            parameters={
                "patient_name": "الاسم",
                "note_type": "نوع الملاحظة (diagnosis/procedure/prescription/general)",
                "content": "نص الملاحظة",
            },
            input_schema=RecordMedicalNoteInput,
            output_schema=ClinicalWriteOutput,
            complexity="complex",
            is_write=True,
            operation_class=OperationClass.WRITE_BUSINESS.value,
            risk_level=RiskLevel.WRITE,
            requires_confirmation=True,
            policy_intent="create",
            required_permission=Permission.CLINICAL_WRITE,
            capability=CapabilityKey.CLINICAL.value,
            allowed_roles=["doctor", "admin", "super_admin"],
            handler_key="clinical.record_medical_note",
        ),
        ToolDefinition(
            name="add_treatment_voice",
            canonical_name="add_treatment_voice",
            aliases=("add_treatment",),
            description="""إضافة علاج للمريض بالصوت. استخدم عندما يذكر الدكتور إجراء محدد مع تفاصيل.
        أمثلة: "عملنا حشو كومبوزيت للضرس 6"، "خلعنا ضرس العقل"، "عملنا تنظيف جير"
        """,
            parameters={
                "patient_name": "الاسم",
                "procedure": "اسم الإجراء",
                "tooth_number": "رقم السن (اختياري)",
                "diagnosis": "التشخيص (اختياري)",
                "notes": "ملاحظات إضافية (اختياري)",
                "cost": "التكلفة (رقم فقط)",
                "paid_amount": "المبلغ المدفوع (رقم فقط)",
            },
            input_schema=AddTreatmentVoiceInput,
            output_schema=ClinicalWriteOutput,
            complexity="complex",
            is_write=True,
            operation_class=OperationClass.WRITE_BUSINESS.value,
            risk_level=RiskLevel.WRITE,
            requires_confirmation=True,
            policy_intent="create",
            required_permission=Permission.CLINICAL_WRITE,
            capability=CapabilityKey.CLINICAL.value,
            allowed_roles=["doctor", "admin", "super_admin"],
            handler_key="clinical.add_treatment_voice",
        ),
        ToolDefinition(
            name="parse_medical_dictation",
            canonical_name="parse_medical_dictation",
            aliases=("analyze_medical_dictation",),
            description="""تحليل إملاء طبي كامل واستخراج المعلومات. استخدم للجمل الطويلة التي تحتوي على تفاصيل متعددة.
        مثال: "المريض أحمد عنده تسوس Class 2 في الضرس 6 Upper Right، عملنا تنظيف وحشو Composite A2، المطلوب متابعة بعد أسبوع"
        """,
            parameters={
                "patient_name": "الاسم (إذا ذُكر)",
                "dictation": "النص الكامل للإملاء الطبي",
            },
            input_schema=ParseMedicalDictationInput,
            output_schema=ClinicalWriteOutput,
            complexity="complex",
            is_write=False,
            operation_class=OperationClass.READ_HISTORY.value,
            risk_level=RiskLevel.SAFE,
            requires_confirmation=False,
            policy_intent="read",
            required_permission=Permission.CLINICAL_WRITE,
            capability=CapabilityKey.CLINICAL.value,
            allowed_roles=["doctor", "admin", "super_admin"],
            handler_key="clinical.parse_medical_dictation",
        ),
        # ============================================================
        # 4. CLINIC MANAGEMENT & STATS
        # ============================================================
        ToolDefinition(
            name="get_procedure_price",
            canonical_name="get_procedure_price",
            aliases=("get_procedures_list",),
            description="الاستعلام عن سعر إجراء طبي معين (حشو، خلع، زراعة...).",
            parameters={
                "procedure_name": "اسم الإجراء (مثل: حشو عصب، خلع ضرس)",
                "patient_name": "الاسم (اختياري - لتحديد السعر الدقيق)",
            },
            input_schema=GetProcedurePriceInput,
            output_schema=FinanceReadOutput,
            complexity="simple",
            is_write=False,
            operation_class=OperationClass.READ_HISTORY.value,
            risk_level=RiskLevel.SAFE,
            requires_confirmation=False,
            policy_intent="read",
            required_permission=Permission.REPORT_READ,
            capability=CapabilityKey.BILLING.value,
            allowed_roles=["admin", "manager", "accountant", "super_admin"],
            handler_key="finance.get_procedure_price",
        ),
        ToolDefinition(
            name="get_dashboard_stats",
            canonical_name="get_dashboard_stats",
            description="عرض إحصائيات عامة للعيادة (الإيرادات، المواعيد، المرضى الجدد). استخدم للأسئلة: حسابات الشهر، إيرادات الأسبوع، تقرير اليوم.",
            parameters={"period": "الفترة: today/week/month/year (افتراضي: today)"},
            input_schema=GetDashboardStatsInput,
            output_schema=AdminReadOutput,
            complexity="simple",
            is_write=False,
            operation_class=OperationClass.READ_HISTORY.value,
            risk_level=RiskLevel.SAFE,
            requires_confirmation=False,
            policy_intent="read",
            required_permission=Permission.APPOINTMENT_READ,
            capability=CapabilityKey.EXPORT_REPORTS.value,
            allowed_roles=["admin", "manager", "doctor", "receptionist", "super_admin"],
            handler_key="admin.get_dashboard_stats",
        ),
        ToolDefinition(
            name="get_today_payments",
            canonical_name="get_today_payments",
            description="عرض مدفوعات اليوم.",
            parameters={},
            input_schema=GetTodayPaymentsInput,
            output_schema=FinanceReadOutput,
            complexity="simple",
            is_write=False,
            operation_class=OperationClass.READ_HISTORY.value,
            risk_level=RiskLevel.SAFE,
            requires_confirmation=False,
            policy_intent="read",
            required_permission=Permission.PAYMENT_READ,
            capability=CapabilityKey.BILLING.value,
            allowed_roles=["admin", "manager", "accountant", "super_admin"],
            handler_key="finance.get_today_payments",
        ),
        ToolDefinition(
            name="get_clinic_info",
            canonical_name="get_clinic_info",
            description="عرض معلومات العيادة الأساسية.",
            parameters={},
            input_schema=GetClinicInfoInput,
            output_schema=AdminReadOutput,
            complexity="simple",
            is_write=False,
            operation_class=OperationClass.READ_HISTORY.value,
            risk_level=RiskLevel.SAFE,
            requires_confirmation=False,
            policy_intent="read",
            required_permission=Permission.SYSTEM_CONFIG,
            capability=CapabilityKey.AI_INSIGHTS.value,
            allowed_roles=["admin", "manager", "super_admin"],
            handler_key="admin.get_clinic_info",
        ),
        ToolDefinition(
            name="create_payment",
            canonical_name="create_payment",
            description="تسجيل دفعة مالية جديدة للمريض.",
            parameters={"patient_name": "الاسم", "amount": "المبلغ المدفوع"},
            input_schema=CreatePaymentInput,
            output_schema=FinanceWriteOutput,
            complexity="simple",
            is_write=True,
            operation_class=OperationClass.WRITE_BUSINESS.value,
            risk_level=RiskLevel.CRITICAL,
            requires_confirmation=True,
            policy_intent="create",
            required_permission=Permission.PAYMENT_CREATE,
            capability=CapabilityKey.BILLING.value,
            allowed_roles=["receptionist", "accountant", "admin", "manager", "super_admin"],
            handler_key="finance.create_payment",
        ),
        # ============================================================
        # 5. RAG KNOWLEDGE BASE
        # ============================================================
        ToolDefinition(
            name="learn_clinic_info",
            canonical_name="learn_clinic_info",
            description="حفظ معلومة جديدة عن العيادة في الذاكرة. استخدم للأسئلة: احفظ المواعيد، سجل سعر الكشف، خد بالك من كذا",
            parameters={
                "info_text": "المعلومة المراد حفظها",
                "category": "تصنيف (pricing/hours/policy/general) - اختياري",
            },
            input_schema=LearnClinicInfoInput,
            output_schema=AdminWriteOutput,
            complexity="simple",
            is_write=True,
            operation_class=OperationClass.WRITE_BUSINESS.value,
            risk_level=RiskLevel.WRITE,
            requires_confirmation=True,
            policy_intent="create",
            required_permission=Permission.SYSTEM_CONFIG,
            capability=CapabilityKey.AI_INSIGHTS.value,
            allowed_roles=["admin", "manager", "super_admin"],
            handler_key="admin.learn_clinic_info",
        ),
        ToolDefinition(
            name="list_my_knowledge",
            canonical_name="list_my_knowledge",
            description="عرض كل المعلومات التي حفظتها.",
            parameters={},
            input_schema=ListMyKnowledgeInput,
            output_schema=AdminReadOutput,
            complexity="simple",
            is_write=False,
            operation_class=OperationClass.READ_HISTORY.value,
            risk_level=RiskLevel.SAFE,
            requires_confirmation=False,
            policy_intent="read",
            required_permission=Permission.SYSTEM_CONFIG,
            capability=CapabilityKey.AI_INSIGHTS.value,
            allowed_roles=["admin", "manager", "super_admin"],
            handler_key="admin.list_my_knowledge",
        ),
        ToolDefinition(
            name="forget_info",
            canonical_name="forget_info",
            description="حذف معلومة من الذاكرة.",
            parameters={"item_id": "رقم المعلومة (ID)"},
            input_schema=ForgetInfoInput,
            output_schema=AdminWriteOutput,
            complexity="simple",
            is_write=True,
            operation_class=OperationClass.WRITE_BUSINESS.value,
            risk_level=RiskLevel.CRITICAL,
            requires_confirmation=True,
            policy_intent="delete",
            required_permission=Permission.SYSTEM_CONFIG,
            capability=CapabilityKey.AI_INSIGHTS.value,
            allowed_roles=["admin", "manager", "super_admin"],
            handler_key="admin.forget_info",
        ),
        # ============================================================
        # 6. ANALYTICS
        # ============================================================
        ToolDefinition(
            name="get_doctor_ranking",
            canonical_name="get_doctor_ranking",
            description="ترتيب الأطباء حسب الدخل.",
            parameters={"period": "الفترة (month/year)"},
            input_schema=GetDoctorRankingInput,
            output_schema=FinanceReadOutput,
            complexity="simple",
            is_write=False,
            operation_class=OperationClass.READ_HISTORY.value,
            risk_level=RiskLevel.SAFE,
            requires_confirmation=False,
            policy_intent="read",
            required_permission=Permission.REPORT_READ,
            capability=CapabilityKey.EXPORT_REPORTS.value,
            allowed_roles=["admin", "manager", "accountant", "super_admin"],
            handler_key="admin.get_doctor_ranking",
        ),
        ToolDefinition(
            name="compare_periods",
            canonical_name="compare_periods",
            description="مقارنة فترتين من حيث الإيرادات أو المرضى أو المواعيد. استخدم للأسئلة: قارن الشهر ده بالشهر اللي فات، مقارنة",
            parameters={
                "metric": "المعيار (revenue/patients/appointments)",
                "period1": "الفترة الأولى (this_week/this_month/this_year)",
                "period2": "الفترة الثانية (last_week/last_month/last_year)",
            },
            input_schema=ComparePeriodsInput,
            output_schema=FinanceReadOutput,
            complexity="complex",
            is_write=False,
            operation_class=OperationClass.READ_HISTORY.value,
            risk_level=RiskLevel.SAFE,
            requires_confirmation=False,
            policy_intent="read",
            required_permission=Permission.REPORT_READ,
            capability=CapabilityKey.EXPORT_REPORTS.value,
            allowed_roles=["admin", "manager", "accountant", "super_admin"],
            handler_key="admin.compare_periods",
        ),
        ToolDefinition(
            name="get_top_procedures",
            canonical_name="get_top_procedures",
            description="أكثر الإجراءات طلباً وإيراداً. استخدم للأسئلة: أكتر إجراء، أكتر علاج، أكثر الخدمات",
            parameters={
                "period": "الفترة (week/month/year)",
                "limit": "العدد (5/10/20)",
            },
            input_schema=GetTopProceduresInput,
            output_schema=FinanceReadOutput,
            complexity="complex",
            is_write=False,
            operation_class=OperationClass.READ_HISTORY.value,
            risk_level=RiskLevel.SAFE,
            requires_confirmation=False,
            policy_intent="read",
            required_permission=Permission.REPORT_READ,
            capability=CapabilityKey.EXPORT_REPORTS.value,
            allowed_roles=["admin", "manager", "accountant", "super_admin"],
            handler_key="admin.get_top_procedures",
        ),
        ToolDefinition(
            name="get_revenue_trend",
            canonical_name="get_revenue_trend",
            description="اتجاه الإيرادات على مدار فترة. استخدم للأسئلة: منحنى الإيرادات، تطور الدخل، الإيرادات شهر بشهر",
            parameters={"period": "الفترة (week/month/quarter/year)"},
            input_schema=GetRevenueTrendInput,
            output_schema=FinanceReadOutput,
            complexity="complex",
            is_write=False,
            operation_class=OperationClass.READ_HISTORY.value,
            risk_level=RiskLevel.SAFE,
            requires_confirmation=False,
            policy_intent="read",
            required_permission=Permission.REPORT_READ,
            capability=CapabilityKey.EXPORT_REPORTS.value,
            allowed_roles=["admin", "manager", "accountant", "super_admin"],
            handler_key="admin.get_revenue_trend",
        ),
        # ============================================================
        # 7. NOTIFICATIONS & COMMUNICATION (WhatsApp - External Integration Unavailable)
        # ============================================================
        ToolDefinition(
            name="send_appointment_reminders",
            canonical_name="send_appointment_reminders",
            description="إرسال تذكيرات المواعيد عبر واتساب. استخدم للأسئلة: ابعت تذكير، رسائل التذكير، فكر المرضى",
            parameters={"date": "تاريخ المواعيد (today/tomorrow/YYYY-MM-DD)"},
            input_schema=SendAppointmentRemindersInput,
            output_schema=ExternalIntegrationUnavailableOutput,
            complexity="simple",
            is_write=True,
            operation_class=OperationClass.WRITE_BUSINESS.value,
            risk_level=RiskLevel.WRITE,
            requires_confirmation=True,
            policy_intent="send",
            required_permission=Permission.APPOINTMENT_UPDATE,
            capability=CapabilityKey.CLINICAL.value,
            allowed_roles=["receptionist", "admin", "manager", "super_admin"],
            handler_key="admin.send_appointment_reminders",
            availability_status="unavailable_external_integration",
        ),
        ToolDefinition(
            name="send_whatsapp_message",
            canonical_name="send_whatsapp_message",
            description="إرسال رسالة واتساب لمريض معين. استخدم للأسئلة: ابعت رسالة، كلم المريض",
            parameters={"patient_name": "الاسم", "message": "نص الرسالة"},
            input_schema=SendWhatsappMessageInput,
            output_schema=ExternalIntegrationUnavailableOutput,
            complexity="simple",
            is_write=True,
            operation_class=OperationClass.WRITE_BUSINESS.value,
            risk_level=RiskLevel.WRITE,
            requires_confirmation=True,
            policy_intent="send",
            required_permission=Permission.APPOINTMENT_UPDATE,
            capability=CapabilityKey.CLINICAL.value,
            allowed_roles=["receptionist", "admin", "manager", "super_admin"],
            handler_key="admin.send_whatsapp_message",
            availability_status="unavailable_external_integration",
        ),
        # ============================================================
        # 8. ADDITIONAL TOOLS
        # ============================================================
        ToolDefinition(
            name="get_users_list",
            canonical_name="get_users_list",
            description="قائمة المستخدمين والدكاترة والموظفين",
            parameters={},
            input_schema=GetUsersListInput,
            output_schema=AdminReadOutput,
            complexity="simple",
            is_write=False,
            operation_class=OperationClass.READ_HISTORY.value,
            risk_level=RiskLevel.SAFE,
            requires_confirmation=False,
            policy_intent="read",
            required_permission=Permission.SYSTEM_CONFIG,
            capability=CapabilityKey.AI_INSIGHTS.value,
            allowed_roles=["admin", "manager", "super_admin"],
            handler_key="admin.get_users_list",
        ),
        ToolDefinition(
            name="get_expenses",
            canonical_name="get_expenses",
            description="المصروفات، صرفنا كام",
            parameters={"period": "الفترة: today/week/month (اختياري)"},
            input_schema=GetExpensesInput,
            output_schema=FinanceReadOutput,
            complexity="simple",
            is_write=False,
            operation_class=OperationClass.READ_HISTORY.value,
            risk_level=RiskLevel.SAFE,
            requires_confirmation=False,
            policy_intent="read",
            required_permission=Permission.EXPENSE_READ,
            capability=CapabilityKey.BILLING.value,
            allowed_roles=["admin", "manager", "accountant", "super_admin"],
            handler_key="finance.get_expenses",
        ),
        ToolDefinition(
            name="get_lab_orders",
            canonical_name="get_lab_orders",
            description="طلبات المعمل، شغل المعمل",
            parameters={"status": "الحالة: pending/completed/all (اختياري)"},
            input_schema=GetLabOrdersInput,
            output_schema=ClinicalReadOutput,
            complexity="simple",
            is_write=False,
            operation_class=OperationClass.READ_HISTORY.value,
            risk_level=RiskLevel.SAFE,
            requires_confirmation=False,
            policy_intent="read",
            required_permission=Permission.CLINICAL_READ,
            capability=CapabilityKey.LABORATORIES.value,
            allowed_roles=["doctor", "receptionist", "admin", "manager", "super_admin"],
            handler_key="clinical.get_lab_orders",
        ),
        ToolDefinition(
            name="get_recent_treatments",
            canonical_name="get_recent_treatments",
            description="آخر العلاجات، علاجات اليوم",
            parameters={},
            input_schema=GetRecentTreatmentsInput,
            output_schema=ClinicalReadOutput,
            complexity="simple",
            is_write=False,
            operation_class=OperationClass.READ_HISTORY.value,
            risk_level=RiskLevel.SAFE,
            requires_confirmation=False,
            policy_intent="read",
            required_permission=Permission.CLINICAL_READ,
            capability=CapabilityKey.CLINICAL.value,
            allowed_roles=["doctor", "admin", "manager", "super_admin"],
            handler_key="clinical.get_recent_treatments",
        ),
        ToolDefinition(
            name="get_ai_stats",
            canonical_name="get_ai_stats",
            description="إحصائيات استخدام المساعد الذكي",
            parameters={"period": "الفترة (today/week/month)"},
            input_schema=GetAiStatsInput,
            output_schema=AdminReadOutput,
            complexity="simple",
            is_write=False,
            operation_class=OperationClass.READ_HISTORY.value,
            risk_level=RiskLevel.SAFE,
            requires_confirmation=False,
            policy_intent="read",
            required_permission=Permission.SYSTEM_CONFIG,
            capability=CapabilityKey.AI_INSIGHTS.value,
            allowed_roles=["admin", "manager", "super_admin"],
            handler_key="admin.get_ai_stats",
        ),
        ToolDefinition(
            name="summarize_patient",
            canonical_name="summarize_patient",
            description="تلخيص حالة المريض وتاريخه الطبي. استخدم للأسئلة: لخص حالة، ملخص المريض",
            parameters={"patient_name": "الاسم"},
            input_schema=SummarizePatientInput,
            output_schema=PatientReadOutput,
            complexity="complex",
            is_write=False,
            operation_class=OperationClass.READ_HISTORY.value,
            risk_level=RiskLevel.SAFE,
            requires_confirmation=False,
            policy_intent="read",
            required_permission=Permission.PATIENT_READ,
            capability=CapabilityKey.CLINICAL.value,
            allowed_roles=["doctor", "receptionist", "admin", "manager", "super_admin"],
            handler_key="patient.summarize_patient",
        ),
    ]


def _build_alias_definitions(
    core_by_name: Dict[str, ToolDefinition],
) -> List[ToolDefinition]:
    """Build typed alias definitions linked to their canonical tools."""
    alias_specs: List[Tuple[str, str, type]] = [
        ("add_treatment", "add_treatment_voice", AddTreatmentVoiceInput),
        (
            "analyze_medical_dictation",
            "parse_medical_dictation",
            ParseMedicalDictationInput,
        ),
        ("get_procedures_list", "get_procedure_price", GetProceduresListInput),
    ]
    aliases: List[ToolDefinition] = []
    for alias_id, canonical_id, alias_input_schema in alias_specs:
        target = core_by_name[canonical_id]
        aliases.append(
            ToolDefinition(
                **{
                    "name": alias_id,
                    "canonical_name": target.canonical_name,
                    "is_alias": True,
                    "aliases": (),
                    "description": f"[Alias -> {target.canonical_name}] {target.description}",
                    "parameters": dict(target.parameters),
                    "input_schema": alias_input_schema,
                    "output_schema": target.output_schema,
                    "complexity": target.complexity,
                    "is_write": target.is_write,
                    "operation_class": target.operation_class,
                    "risk_level": target.risk_level,
                    "requires_confirmation": target.requires_confirmation,
                    "policy_intent": target.policy_intent,
                    "required_permission": target.required_permission,
                    "capability": target.capability,
                    "allowed_roles": list(target.allowed_roles),
                    "handler_key": target.handler_key,
                    "availability_status": target.availability_status,
                    "include_in_default_prompt": False,
                    "source": "catalog_alias",
                }
            )
        )
    return aliases


def _build_extra_and_conversational_definitions() -> List[ToolDefinition]:
    """Build typed definitions for extra executor tools and conversational pseudo-tools."""
    return [
        ToolDefinition(
            **{
                "name": "update_tooth_status",
                "canonical_name": "update_tooth_status",
                "is_alias": False,
                "aliases": (),
                "description": "تحديث حالة سن معين في مخطط الأسنان للمريض.",
                "parameters": {
                    "patient_name": "اسم المريض",
                    "tooth_number": "رقم السن (FDI أو نصي)",
                    "condition": "حالة السن الجديدة (اختياري)",
                    "notes": "ملاحظات إضافية (اختياري)",
                },
                "input_schema": UpdateToothStatusInput,
                "output_schema": ClinicalWriteOutput,
                "complexity": "simple",
                "is_write": True,
                "operation_class": OperationClass.WRITE_BUSINESS.value,
                "risk_level": RiskLevel.WRITE,
                "requires_confirmation": True,
                "policy_intent": "update",
                "required_permission": Permission.CLINICAL_WRITE,
                "capability": CapabilityKey.CLINICAL.value,
                "allowed_roles": ["doctor", "admin", "super_admin"],
                "handler_key": "clinical.update_tooth_status",
                "availability_status": "available",
                "include_in_default_prompt": False,
                "source": "catalog_extra",
            }
        ),
        ToolDefinition(
            **{
                "name": "get_subscription_info",
                "canonical_name": "get_subscription_info",
                "is_alias": False,
                "aliases": (),
                "description": "عرض تفاصيل اشتراك العيادة وحالة الباقة الحالية.",
                "parameters": {},
                "input_schema": GetSubscriptionInfoInput,
                "output_schema": AdminReadOutput,
                "complexity": "simple",
                "is_write": False,
                "operation_class": OperationClass.READ_HISTORY.value,
                "risk_level": RiskLevel.SAFE,
                "requires_confirmation": False,
                "policy_intent": "read",
                "required_permission": Permission.SYSTEM_CONFIG,
                "capability": CapabilityKey.AI_INSIGHTS.value,
                "allowed_roles": ["admin", "manager", "super_admin"],
                "handler_key": "admin.get_subscription_info",
                "availability_status": "available",
                "include_in_default_prompt": False,
                "source": "catalog_extra",
            }
        ),
        ToolDefinition(
            **{
                "name": "greeting",
                "canonical_name": "greeting",
                "is_alias": False,
                "aliases": (),
                "description": "رد ترحيبي حواري للمستخدم دون تنفيذ عمليات على قاعدة البيانات.",
                "parameters": {
                    "text": "النص الحواري الموجه للمستخدم (اختياري)",
                    "message": "رسالة الرد المباشر (اختياري)",
                },
                "input_schema": ConversationalOutputInput,
                "output_schema": ConversationalToolOutput,
                "complexity": "simple",
                "is_write": False,
                "operation_class": OperationClass.READ_HISTORY.value,
                "risk_level": RiskLevel.SAFE,
                "requires_confirmation": False,
                "policy_intent": "conversational",
                "required_permission": None,
                "capability": None,
                "allowed_roles": roles_for_permission(Permission.AI_CHAT),
                "handler_key": "self._greeting",
                "availability_status": "available",
                "include_in_default_prompt": False,
                "source": "catalog_conversational",
            }
        ),
        ToolDefinition(
            **{
                "name": "response",
                "canonical_name": "response",
                "is_alias": False,
                "aliases": (),
                "description": "رد نصي مباشر أو استفسار استكمالي للمستخدم دون تنفيذ أداة.",
                "parameters": {
                    "text": "النص الحواري الموجه للمستخدم (اختياري)",
                    "message": "رسالة الرد المباشر (اختياري)",
                },
                "input_schema": ConversationalOutputInput,
                "output_schema": ConversationalToolOutput,
                "complexity": "simple",
                "is_write": False,
                "operation_class": OperationClass.READ_HISTORY.value,
                "risk_level": RiskLevel.SAFE,
                "requires_confirmation": False,
                "policy_intent": "conversational",
                "required_permission": None,
                "capability": None,
                "allowed_roles": roles_for_permission(Permission.AI_CHAT),
                "handler_key": "self._greeting",
                "availability_status": "available",
                "include_in_default_prompt": False,
                "source": "catalog_conversational",
            }
        ),
    ]


CORE_TOOL_DEFINITIONS: Tuple[ToolDefinition, ...] = tuple(_build_core_definitions())
_CORE_BY_NAME: Dict[str, ToolDefinition] = {d.name: d for d in CORE_TOOL_DEFINITIONS}
ALIAS_TOOL_DEFINITIONS: Tuple[ToolDefinition, ...] = tuple(
    _build_alias_definitions(_CORE_BY_NAME)
)
EXTRA_TOOL_DEFINITIONS: Tuple[ToolDefinition, ...] = tuple(
    _build_extra_and_conversational_definitions()
)

ALL_CATALOG_DEFINITIONS: Tuple[ToolDefinition, ...] = (
    CORE_TOOL_DEFINITIONS + ALIAS_TOOL_DEFINITIONS + EXTRA_TOOL_DEFINITIONS
)

TOOL_CATALOG_BY_NAME: Dict[str, ToolDefinition] = {
    d.name: d for d in ALL_CATALOG_DEFINITIONS
}

APPROVED_CATALOG_TOOL_NAMES = frozenset(TOOL_CATALOG_BY_NAME.keys())

# Strictly empty by default: extensions in backend/ai/extensions/*.py (e.g. echo_test)
# are NEVER auto-discovered or allowed to become executable without explicit catalog contract.
APPROVED_EXTENSION_NAMES: frozenset[str] = frozenset()

# Explicit registry of phantom/unimplemented names referenced in legacy policy/validators
UNAVAILABLE_PHANTOM_TOOLS: Dict[str, UnavailableToolRecord] = {
    "add_expense": UnavailableToolRecord(
        **{
            "tool_name": "add_expense",
            "availability_status": "unavailable_unimplemented",
            "reason": (
                "Referenced in ExecutionPolicyEngine.CREATE_TOOLS without a domain handler "
                "or tool contract; explicitly marked non-executable."
            ),
        }
    ),
    "update_patient_record": UnavailableToolRecord(
        **{
            "tool_name": "update_patient_record",
            "availability_status": "unavailable_unimplemented",
            "reason": (
                "Referenced in ExecutionPolicyEngine.UPDATE_TOOLS without a domain handler "
                "or tool contract; explicitly marked non-executable."
            ),
        }
    ),
    "get_working_hours": UnavailableToolRecord(
        **{
            "tool_name": "get_working_hours",
            "availability_status": "unavailable_unimplemented",
            "reason": (
                "Referenced in AIValidationLayer.validate_tool_params without a domain handler "
                "or tool contract; explicitly marked non-executable."
            ),
        }
    ),
}


def register_default_tools(registry: "ToolRegistry") -> None:
    """Register all unified catalog tools and aliases into `registry`."""
    for definition in ALL_CATALOG_DEFINITIONS:
        registry.register(Tool(definition=definition))
