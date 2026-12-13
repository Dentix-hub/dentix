from .auth import (
    get_tenant_by_name,
    create_tenant,
    get_user,
    get_user_by_email,
    create_user,
    get_users,
    delete_user,
    update_user,
    get_user_by_id,
    normalize_username,
    sql_normalize_username,
    validate_and_trim_username,
)
from .patient import (
    get_patient,
    get_patients,
    search_patients,
    create_patient,
    update_patient,
    delete_patient,
    delete_patient_permanently,
    get_tooth_status,
    update_tooth_status,
    create_attachment,
    get_attachment,
    get_patient_attachments,
    delete_attachment,
    create_prescription,
    get_prescriptions,
    delete_prescription,
)
from .appointment import (
    get_appointments,
    create_appointment,
    update_appointment,
    update_appointment_status,
    delete_appointment,
)
from .billing import (
    create_treatment,
    get_doctor_revenue,
    get_treatments,
    delete_treatment,
    update_treatment,
    create_payment,
    get_payments,
    get_all_payments,
    delete_payment,
    create_expense,
    get_expenses,
    count_expenses,
    delete_expense,
    precompute_dashboard_cache,
)
# Tenant-business-day reporting is the authoritative source for dashboard stats.
from .reporting import get_financial_stats, get_dashboard_stats
from .procedure import (
    get_procedures,
    create_procedure,
    update_procedure,
    delete_procedure,
    seed_tenant_default_procedures,
)
from .procedure_chart_style import (
    get_procedure_chart_styles,
    get_procedure_chart_style_by_id,
    procedure_exists_for_tenant,
    upsert_procedure_chart_style,
    delete_procedure_chart_style,
)
from .clinical_workspace import (
    get_projection_coverages,
    set_projection_coverage,
    get_clinical_work_items_for_patient,
    get_clinical_events_for_patient,
    get_care_sessions_for_patient,
    get_legacy_clinical_records_for_patient,
    LegacyClinicalRecords,
)
