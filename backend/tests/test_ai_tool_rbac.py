"""
AI Tool RBAC, Entitlement & Execution Policy Contract Tests (T008).

Verifies the complete role-permission matrix across all 7 operational roles:
doctor, receptionist, accountant, nurse, assistant, manager, admin (plus super_admin and guest),
covering representative acceptance and rejection for every functional category and alias,
and testing the combined server-side gates:
domain permission AND commercial capability AND visibility AND rollout.
"""

import pytest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from backend.ai.executor import ToolExecutor
from backend.ai.policy.execution_policy import policy_engine
from backend.ai.tools.definitions import (
    APPROVED_CATALOG_TOOL_NAMES,
    TOOL_CATALOG_BY_NAME,
)
from backend.ai.tools.registry import tool_registry
from backend.core.commercial_registry import CapabilityKey, OperationClass
from backend.core.permissions import Permission, Role, has_permission


def _executor(role: str, tenant_id: int = 7, user_id: int = 10, db: object = None):
    """Helper to instantiate ToolExecutor for a given role."""
    user = SimpleNamespace(id=user_id, role=role, tenant_id=tenant_id, username=f"user_{role}", full_name=f"User {role}")
    return ToolExecutor(db=db or object(), user=user)


# ==============================================================================
# 1. PRESERVED ORIGINAL CONTRACT TESTS
# ==============================================================================

def test_doctor_ai_cannot_create_payment_without_financial_write():
    denied = _executor("doctor")._permission_error("create_payment")
    assert denied is not None
    assert denied["error_code"] == "permission_denied"


def test_nurse_ai_cannot_read_expenses_without_financial_read():
    denied = _executor("nurse")._permission_error("get_expenses")
    assert denied is not None
    assert denied["error_code"] == "permission_denied"


def test_receptionist_ai_can_create_payment_per_rbac_matrix():
    assert _executor("receptionist")._permission_error("create_payment") is None


def test_doctor_ai_can_write_clinical_data_per_rbac_matrix():
    assert _executor("doctor")._permission_error("record_medical_note") is None


# ==============================================================================
# 2. DOCTOR ROLE MATRIX (Clinical authoring, patient/appointment reads/writes,
#    strictly denied financial writes, expenses, price reports, admin config)
# ==============================================================================

def test_doctor_role_matrix():
    exec_doc = _executor("doctor")

    # ACCEPTED: Clinical authoring & reads
    assert exec_doc._permission_error("record_medical_note") is None
    assert exec_doc._permission_error("add_treatment_voice") is None
    assert exec_doc._permission_error("add_treatment") is None  # alias
    assert exec_doc._permission_error("parse_medical_dictation") is None
    assert exec_doc._permission_error("analyze_medical_dictation") is None  # alias
    assert exec_doc._permission_error("update_tooth_status") is None
    assert exec_doc._permission_error("get_recent_treatments") is None
    assert exec_doc._permission_error("get_lab_orders") is None

    # ACCEPTED: Patient and appointment workflows
    assert exec_doc._permission_error("create_patient") is None
    assert exec_doc._permission_error("get_patient_file") is None
    assert exec_doc._permission_error("search_patients") is None
    assert exec_doc._permission_error("create_appointment") is None
    assert exec_doc._permission_error("smart_book_appointment") is None
    assert exec_doc._permission_error("get_appointments") is None
    assert exec_doc._permission_error("find_available_slots") is None

    # ACCEPTED: Conversational
    assert exec_doc._permission_error("greeting") is None
    assert exec_doc._permission_error("response") is None

    # DENIED: Finance writes and reports (D01 / T003 / T008)
    assert exec_doc._permission_error("create_payment")["error_code"] == "permission_denied"
    assert exec_doc._permission_error("get_expenses")["error_code"] == "permission_denied"
    assert exec_doc._permission_error("get_procedure_price")["error_code"] == "permission_denied"
    assert exec_doc._permission_error("get_procedures_list")["error_code"] == "permission_denied"  # alias
    assert exec_doc._permission_error("get_today_payments")["error_code"] == "permission_denied"
    assert exec_doc._permission_error("get_doctor_ranking")["error_code"] == "permission_denied"

    # DENIED: Admin & system configuration
    assert exec_doc._permission_error("get_clinic_info")["error_code"] == "permission_denied"
    assert exec_doc._permission_error("learn_clinic_info")["error_code"] == "permission_denied"
    assert exec_doc._permission_error("forget_info")["error_code"] == "permission_denied"
    assert exec_doc._permission_error("get_users_list")["error_code"] == "permission_denied"


# ==============================================================================
# 3. RECEPTIONIST ROLE MATRIX (Front-desk workflows, patient registration,
#    appointment booking, payment collection; strictly denied clinical writes & reports)
# ==============================================================================

def test_receptionist_role_matrix():
    exec_rec = _executor("receptionist")

    # ACCEPTED: Patient, appointments, payment collection, messaging
    assert exec_rec._permission_error("create_patient") is None
    assert exec_rec._permission_error("get_patient_file") is None
    assert exec_rec._permission_error("search_patients") is None
    assert exec_rec._permission_error("create_appointment") is None
    assert exec_rec._permission_error("smart_book_appointment") is None
    assert exec_rec._permission_error("get_appointments") is None
    assert exec_rec._permission_error("find_available_slots") is None
    assert exec_rec._permission_error("create_payment") is None  # has PAYMENT_CREATE
    assert exec_rec._permission_error("get_financial_record") is None  # has RECEIVABLE_READ
    assert exec_rec._permission_error("send_appointment_reminders") is None  # has APPOINTMENT_UPDATE
    assert exec_rec._permission_error("send_whatsapp_message") is None
    assert exec_rec._permission_error("greeting") is None
    assert exec_rec._permission_error("response") is None

    # DENIED: Clinical writes (no CLINICAL_WRITE)
    assert exec_rec._permission_error("record_medical_note")["error_code"] == "permission_denied"
    assert exec_rec._permission_error("add_treatment_voice")["error_code"] == "permission_denied"
    assert exec_rec._permission_error("add_treatment")["error_code"] == "permission_denied"  # alias
    assert exec_rec._permission_error("parse_medical_dictation")["error_code"] == "permission_denied"
    assert exec_rec._permission_error("analyze_medical_dictation")["error_code"] == "permission_denied"
    assert exec_rec._permission_error("update_tooth_status")["error_code"] == "permission_denied"

    # DENIED: Clinic-wide financial reports & expenses (no REPORT_READ, no EXPENSE_READ)
    assert exec_rec._permission_error("get_expenses")["error_code"] == "permission_denied"
    assert exec_rec._permission_error("get_procedure_price")["error_code"] == "permission_denied"
    assert exec_rec._permission_error("get_procedures_list")["error_code"] == "permission_denied"  # alias
    assert exec_rec._permission_error("get_doctor_ranking")["error_code"] == "permission_denied"
    assert exec_rec._permission_error("get_clinic_info")["error_code"] == "permission_denied"


# ==============================================================================
# 4. ACCOUNTANT ROLE MATRIX (Financial ledger, payments, expenses, price list,
#    reports; strictly denied patient creation, appointments, clinical writes)
# ==============================================================================

def test_accountant_role_matrix():
    exec_acc = _executor("accountant")

    # ACCEPTED: Finance reads, writes, and reports
    assert exec_acc._permission_error("create_payment") is None
    assert exec_acc._permission_error("get_financial_record") is None
    assert exec_acc._permission_error("get_expenses") is None
    assert exec_acc._permission_error("get_today_payments") is None
    assert exec_acc._permission_error("get_procedure_price") is None
    assert exec_acc._permission_error("get_procedures_list") is None  # alias
    assert exec_acc._permission_error("get_doctor_ranking") is None
    assert exec_acc._permission_error("compare_periods") is None
    assert exec_acc._permission_error("get_revenue_trend") is None
    assert exec_acc._permission_error("greeting") is None
    assert exec_acc._permission_error("response") is None

    # DENIED: Patient & appointment mutations (no PATIENT_CREATE, no APPOINTMENT_CREATE)
    assert exec_acc._permission_error("create_patient")["error_code"] == "permission_denied"
    assert exec_acc._permission_error("create_appointment")["error_code"] == "permission_denied"
    assert exec_acc._permission_error("smart_book_appointment")["error_code"] == "permission_denied"

    # DENIED: Clinical writes
    assert exec_acc._permission_error("record_medical_note")["error_code"] == "permission_denied"
    assert exec_acc._permission_error("add_treatment_voice")["error_code"] == "permission_denied"
    assert exec_acc._permission_error("add_treatment")["error_code"] == "permission_denied"
    assert exec_acc._permission_error("parse_medical_dictation")["error_code"] == "permission_denied"
    assert exec_acc._permission_error("update_tooth_status")["error_code"] == "permission_denied"

    # DENIED: System config
    assert exec_acc._permission_error("get_clinic_info")["error_code"] == "permission_denied"
    assert exec_acc._permission_error("learn_clinic_info")["error_code"] == "permission_denied"


# ==============================================================================
# 5. NURSE ROLE MATRIX (Basic notes/vitals permitted per RBAC; treatment authoring,
#    dictation, payments, patient/appointment creation strictly denied)
# ==============================================================================

def test_nurse_role_matrix():
    exec_nurse = _executor("nurse")

    # ACCEPTED: Conversational pseudo-tools
    assert exec_nurse._permission_error("greeting") is None
    assert exec_nurse._permission_error("response") is None

    # DENIED: AI domain tools (nurse is not in allowed_roles for domain AI tools in ToolCatalog)
    assert exec_nurse._permission_error("get_patient_file")["error_code"] == "permission_denied"
    assert exec_nurse._permission_error("search_patients")["error_code"] == "permission_denied"
    assert exec_nurse._permission_error("get_appointments")["error_code"] == "permission_denied"
    assert exec_nurse._permission_error("find_available_slots")["error_code"] == "permission_denied"
    assert exec_nurse._permission_error("record_medical_note")["error_code"] == "permission_denied"
    assert exec_nurse._permission_error("parse_medical_dictation")["error_code"] == "permission_denied"
    assert exec_nurse._permission_error("analyze_medical_dictation")["error_code"] == "permission_denied"
    assert exec_nurse._permission_error("add_treatment_voice")["error_code"] == "permission_denied"
    assert exec_nurse._permission_error("add_treatment")["error_code"] == "permission_denied"
    assert exec_nurse._permission_error("update_tooth_status")["error_code"] == "permission_denied"
    assert exec_nurse._permission_error("create_patient")["error_code"] == "permission_denied"
    assert exec_nurse._permission_error("create_appointment")["error_code"] == "permission_denied"
    assert exec_nurse._permission_error("create_payment")["error_code"] == "permission_denied"
    assert exec_nurse._permission_error("get_expenses")["error_code"] == "permission_denied"
    assert exec_nurse._permission_error("get_procedure_price")["error_code"] == "permission_denied"
    assert exec_nurse._permission_error("get_clinic_info")["error_code"] == "permission_denied"


# ==============================================================================
# 6. ASSISTANT ROLE MATRIX (Read-only clinical/patient/appointment access;
#    all mutations and financial reads/writes denied)
# ==============================================================================

def test_assistant_role_matrix():
    exec_asst = _executor("assistant")

    # ACCEPTED: Appointment reads and conversational
    assert exec_asst._permission_error("get_appointments") is None
    assert exec_asst._permission_error("find_available_slots") is None
    assert exec_asst._permission_error("greeting") is None
    assert exec_asst._permission_error("response") is None

    # DENIED: Patient files, all mutations, and financial reads
    assert exec_asst._permission_error("get_patient_file")["error_code"] == "permission_denied"
    assert exec_asst._permission_error("search_patients")["error_code"] == "permission_denied"
    assert exec_asst._permission_error("create_patient")["error_code"] == "permission_denied"
    assert exec_asst._permission_error("create_appointment")["error_code"] == "permission_denied"
    assert exec_asst._permission_error("record_medical_note")["error_code"] == "permission_denied"
    assert exec_asst._permission_error("add_treatment_voice")["error_code"] == "permission_denied"
    assert exec_asst._permission_error("create_payment")["error_code"] == "permission_denied"
    assert exec_asst._permission_error("get_expenses")["error_code"] == "permission_denied"
    assert exec_asst._permission_error("get_procedure_price")["error_code"] == "permission_denied"


# ==============================================================================
# 7. MANAGER & ADMIN ROLE MATRIX (Broad administration, finance, and system controls)
# ==============================================================================

def test_manager_and_admin_role_matrix():
    exec_mgr = _executor("manager")
    exec_adm = _executor("admin")
    exec_sup = _executor("super_admin")

    # Manager: Full admin/finance/patient/appointment access, but no CLINICAL_WRITE in current RBAC
    assert exec_mgr._permission_error("create_patient") is None
    assert exec_mgr._permission_error("create_appointment") is None
    assert exec_mgr._permission_error("create_payment") is None
    assert exec_mgr._permission_error("get_expenses") is None
    assert exec_mgr._permission_error("get_procedure_price") is None
    assert exec_mgr._permission_error("get_clinic_info") is None
    assert exec_mgr._permission_error("learn_clinic_info") is None
    # Manager denied clinical writes per canonical ROLE_PERMISSIONS
    assert exec_mgr._permission_error("record_medical_note")["error_code"] == "permission_denied"
    assert exec_mgr._permission_error("add_treatment_voice")["error_code"] == "permission_denied"
    assert exec_mgr._permission_error("parse_medical_dictation")["error_code"] == "permission_denied"

    # Admin and Super Admin: All approved catalog tools permitted
    for tool_name in APPROVED_CATALOG_TOOL_NAMES:
        assert exec_adm._permission_error(tool_name) is None, f"Admin denied on {tool_name}"
        assert exec_sup._permission_error(tool_name) is None, f"SuperAdmin denied on {tool_name}"


# ==============================================================================
# 8. UNAUTHENTICATED / UNAUTHORIZED (guest, visitor, unapproved tools)
# ==============================================================================

def test_unauthenticated_and_unapproved_tools_blocked():
    exec_guest = _executor("guest")
    exec_visitor = _executor("visitor")

    # Guest / Visitor lacks Permission.AI_CHAT: ALL tools denied
    for tool in ("greeting", "response", "get_patient_file", "create_payment", "record_medical_note"):
        assert exec_guest._permission_error(tool)["error_code"] == "permission_denied"
        assert exec_visitor._permission_error(tool)["error_code"] == "permission_denied"

    # Unapproved / untyped / phantom tools strictly denied even for admin
    exec_adm = _executor("admin")
    for unapproved in ("echo_test", "sample_echo", "add_expense", "update_patient_record", "get_working_hours", "hack_system"):
        denied = exec_adm._permission_error(unapproved)
        assert denied is not None
        assert denied["error_code"] == "permission_denied"


# ==============================================================================
# 9. EXECUTION POLICY ENGINE UNIFICATION WITH TOOL CATALOG (T008)
# ==============================================================================

def test_execution_policy_derives_from_tool_catalog():
    # Write tools require confirmation
    write_tools = [
        "create_patient", "create_appointment", "smart_book_appointment",
        "record_medical_note", "add_treatment_voice", "add_treatment",
        "create_payment", "learn_clinic_info", "forget_info",
        "send_appointment_reminders", "send_whatsapp_message", "update_tooth_status"
    ]
    for wt in write_tools:
        assert policy_engine.check_requires_confirmation(wt) is True, f"{wt} must require confirmation"
        rule = policy_engine.get_policy_by_tool(wt)
        assert rule is not None, f"PolicyRule missing for {wt}"
        assert rule.requires_confirmation is True

    # Read / Query tools do not require confirmation
    read_tools = [
        "get_patient_file", "search_patients", "get_appointments", "find_available_slots",
        "get_financial_record", "get_expenses", "get_today_payments", "get_procedure_price",
        "get_procedures_list", "get_clinic_info", "list_my_knowledge", "response", "greeting",
        "parse_medical_dictation", "analyze_medical_dictation"
    ]
    for rt in read_tools:
        assert policy_engine.check_requires_confirmation(rt) is False, f"{rt} should not require confirmation"

    # Unknown / unapproved tools fail-safe to requiring confirmation
    assert policy_engine.check_requires_confirmation("echo_test") is True
    assert policy_engine.check_requires_confirmation("unknown_tool") is True

    # Policy checks via policy_engine.check_permission
    assert policy_engine.check_permission("create_payment", "receptionist") is True
    assert policy_engine.check_permission("create_payment", "doctor") is False
    assert policy_engine.check_permission("record_medical_note", "doctor") is True
    assert policy_engine.check_permission("record_medical_note", "receptionist") is False
    assert policy_engine.check_permission("parse_medical_dictation", "doctor") is True
    assert policy_engine.check_permission("parse_medical_dictation", "nurse") is False
    assert policy_engine.check_permission("get_procedure_price", "accountant") is True
    assert policy_engine.check_permission("get_procedure_price", "doctor") is False


# ==============================================================================
# 10. COMBINED SERVER-SIDE GATES (Permission, Commercial, Visibility, Rollout)
# ==============================================================================

@pytest.mark.asyncio
async def test_combined_server_side_gates_rollout_switch():
    exec_adm = _executor("admin", tenant_id=1)

    # 1. Global AI Disable gate
    with patch("backend.core.config.is_ai_disabled", return_value=True):
        res = await exec_adm.execute("get_patient_file", {"patient_name": "Test"})
        assert res["success"] is False
        assert res["error_code"] == "ai_disabled"

    # 2. AI Read-Only gate blocks write tools but allows read tools
    with patch("backend.core.config.is_ai_disabled", return_value=False), \
         patch("backend.core.config.is_ai_read_only", return_value=True):
        # Write tool blocked
        write_res = await exec_adm.execute("create_payment", {"patient_name": "Test", "amount": 100})
        assert write_res["success"] is False
        assert write_res["error_code"] == "read_only_mode"

        # Read tool allowed to proceed past rollout check
        # (mocking handler to verify rollout gate passed)
        exec_adm._handlers["patient"] = MagicMock()
        exec_adm._handlers["patient"].get_patient_file = AsyncMock(return_value={"success": True, "file": {}})
        read_res = await exec_adm.execute("get_patient_file", {"patient_name": "Test"})
        assert read_res["success"] is True


@pytest.mark.asyncio
async def test_server_side_visibility_gate_blocks_doctor_unassigned_patient():
    mock_db = AsyncMock()
    exec_doc = _executor("doctor", tenant_id=1, user_id=5, db=mock_db)

    # Mock visibility service indicating patient 200 is not visible to doctor 5
    with patch.object(exec_doc, "_commercial_capability_error", new_callable=AsyncMock, return_value=None), \
         patch.object(exec_doc, "_rollout_error", new_callable=AsyncMock, return_value=None), \
         patch("backend.services.visibility_service.get_visibility_service") as mock_get_vis:
        mock_vis = MagicMock()
        mock_vis.can_view_patient = AsyncMock(return_value=False)
        mock_get_vis.return_value = mock_vis

        res = await exec_doc.execute("record_medical_note", {"patient_id": 200, "content": "Exam note"})
        assert res["success"] is False
        assert res["error_code"] == "patient_visibility_denied"
