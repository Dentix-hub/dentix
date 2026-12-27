from .base import Base

# Phase 0: Unified AI Logs — AILog is the canonical model
from .ai_audit import AILog

# A2.4: AIUsageLog is now a type alias for AILog.
# All legacy code using models.AIUsageLog continues to work unchanged.
# AIAuditLog is also aliased for backward compat.
# New code should use models.AILog directly.
AIUsageLog = AILog
AIAuditLog = AILog

from .security_event import SecurityEvent  # Phase 3: Security Hardening
from .tenant import (
    Tenant,
    SubscriptionPlan,
    SubscriptionPayment,
    SubscriptionCheckout,
    SubscriptionRenewalRequest,
    CommercialTenantOverride,
)
from .user import User, PasswordResetToken, LoginHistory, UserSession
from .push_subscription import PushSubscription
from .medication import SavedMedication
from .patient import Patient, Attachment
from .clinical import (
    Appointment,
    ToothStatus,
    Treatment,
    Prescription,
    Laboratory,
    LabOrder,
    Procedure,
    ProcedureChartStyle,
    TreatmentSession,
)
from .financial import Payment, Expense, SalaryPayment, LabPayment, PatientAccountAdjustment
from .financial_intent import FinancialIntent
from .commission import (
    PaymentAllocation,
    DoctorCompensationPolicy,
    CommissionPeriodLock,
    DoctorCommissionPosting,
)
from .price_list import PriceList, PriceListItem, InsuranceProvider, PriceListType
from .system import (
    AuditLog,
    SystemError,
    ErrorLevel,
    ErrorSource,
    SupportMessage,
    Notification,
    NotificationRead,
    SystemSetting,
    BlockedIP,
    FeatureFlag,
    TenantFeature,
    DailySystemStats,
    BackgroundJob,
    UserOnboardingState,
)
from .inventory import (
    Warehouse,
    MaterialCategory,
    Material,
    Batch,
    StockItem,
    MaterialSession,
    StockMovement,
    MaterialLearningLog,
    ProcedureMaterialWeight,
    TreatmentMaterialUsage,
)
from .domain_event import DomainEvent
from .number_counter import TenantNumberCounter
from .processed_event import ProcessedEvent
from .state_transition_audit import StateTransitionAudit
from .treatment_recovery_outreach import TreatmentRecoveryOutreach
from .medical_alert_confirmation import MedicalAlertConfirmation
from .installment import InstallmentPlan, InstallmentItem, InstallmentPaymentAllocation
from .plan_share_link import TreatmentPlanShareLink, ShareAccessAudit
from .clinical_core import (
    ClinicalWorkItem,
    ClinicalWorkItemTarget,
    ClinicalTreatmentPlan,
    ClinicalTreatmentPlanPhase,
    ClinicalTreatmentPlanItem,
    ClinicalEvent,
    ClinicalEventTarget,
    CareSession,
    CareSessionProcedure,
    CareSessionDraft,
    CareSessionStep,
    CareObservation,
    WorkflowTemplate,
    NextVisitRequest,
    ClinicalAttachmentLink,
    ClinicalProjectionCoverage,
    ClinicalCharge,
    COVERAGE_DOMAINS,
    COVERAGE_STATES,
    DEFAULT_COVERAGE_STATE,
    FDI_TOOTH_KEYS,
    SURFACE_CODES,
    ROOT_IDS,
    TARGET_KINDS,
)
from .tenant_data_operation import TenantDataOperation
from .google_oauth_attempt import GoogleOAuthAttempt
from .ai_accounting import AIQuotaWindow, AIReservation, ReservationStatus
from .assistant import (
    AssistantActionDraft,
    AssistantConversation,
    AssistantDeletionRecord,
    AssistantExecution,
    AssistantMessage,
    AssistantProviderWindow,
    AssistantRequestRun,
)
