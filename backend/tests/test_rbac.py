"""
Tests for RBAC Permission Enforcement.

Validates that:
1. require_permission returns user when role has needed permission
2. require_permission raises 403 when role lacks permission
3. Permission matrix matches expectations
"""


from backend.core.permissions import (
    Permission,
    Role,
    has_permission,
    get_role_permissions,
    default_module_access_for_role,
    ROLE_PERMISSIONS,
)


# ============================================
# Test: Permission Matrix Integrity
# ============================================

class TestPermissionMatrix:
    """Verify the RBAC matrix is correct and complete."""

    def test_admin_has_all_permissions(self):
        """Admin must have every permission."""
        admin_perms = ROLE_PERMISSIONS[Role.ADMIN]
        all_perms = set(Permission)
        assert admin_perms == all_perms, f"Admin missing: {all_perms - admin_perms}"

    def test_doctor_cannot_delete_patients(self):
        """Doctors should NOT have PATIENT_DELETE."""
        assert not has_permission("doctor", Permission.PATIENT_DELETE)

    def test_doctor_can_write_treatments(self):
        """Doctors should have TREATMENT_PLAN_WRITE."""
        assert has_permission("doctor", Permission.TREATMENT_PLAN_WRITE)

    def test_receptionist_can_manage_appointments(self):
        """Receptionists should manage appointments."""
        assert has_permission("receptionist", Permission.APPOINTMENT_CREATE)
        assert has_permission("receptionist", Permission.APPOINTMENT_READ)
        assert has_permission("receptionist", Permission.APPOINTMENT_UPDATE)
        assert has_permission("receptionist", Permission.APPOINTMENT_CANCEL)
        assert has_permission("receptionist", Permission.CLINICAL_READ)

    def test_receptionist_can_collect_payments_and_read_receivables(self):
        """Receptionists can collect cash and inspect patient receivables only."""
        assert has_permission("receptionist", Permission.PAYMENT_CREATE)
        assert has_permission("receptionist", Permission.RECEIVABLE_READ)
        assert not has_permission("receptionist", Permission.FINANCIAL_READ)
        assert not has_permission("receptionist", Permission.FINANCIAL_WRITE)

    def test_receptionist_cannot_access_sensitive_finance_domains(self):
        """Clinic-wide financial data must not be reachable by reception."""
        denied = (
            Permission.FINANCE_OVERVIEW_READ,
            Permission.PAYMENT_READ,
            Permission.PAYMENT_VOID,
            Permission.EXPENSE_READ,
            Permission.EXPENSE_MANAGE,
            Permission.PAYROLL_READ,
            Permission.PAYROLL_MANAGE,
            Permission.COMPENSATION_READ,
            Permission.REPORT_READ,
            Permission.REPORT_EXPORT,
        )
        for permission in denied:
            assert not has_permission("receptionist", permission), permission.value

    def test_nurse_cannot_write_financials(self):
        """Nurses should NOT have legacy or granular financial write access."""
        assert not has_permission("nurse", Permission.FINANCIAL_WRITE)
        assert not has_permission("nurse", Permission.PAYMENT_CREATE)
        assert not has_permission("nurse", Permission.EXPENSE_MANAGE)

    def test_doctor_and_nurse_inventory_session_use_without_manage(self):
        """Doctors and nurses can open/close package sessions, not manage inventory."""
        for role in ("doctor", "nurse"):
            assert has_permission(role, Permission.INVENTORY_READ)
            assert has_permission(role, Permission.INVENTORY_SESSION_USE)
            assert not has_permission(role, Permission.INVENTORY_MANAGE)
            assert default_module_access_for_role(role)["inventory"] == "read"
        assert has_permission("manager", Permission.INVENTORY_SESSION_USE)
        assert has_permission("manager", Permission.INVENTORY_MANAGE)
        assert not has_permission("receptionist", Permission.INVENTORY_SESSION_USE)
        assert not has_permission("assistant", Permission.INVENTORY_SESSION_USE)

    def test_nurse_can_read_clinical(self):
        """Nurses can read and write clinical data."""
        assert has_permission("nurse", Permission.CLINICAL_READ)
        assert has_permission("nurse", Permission.CLINICAL_WRITE)

    def test_accountant_cannot_write_clinical(self):
        """Accountants should NOT have CLINICAL_WRITE."""
        assert not has_permission("accountant", Permission.CLINICAL_WRITE)

    def test_accountant_finance_scope(self):
        """Accountants can operate finance but cannot mutate payroll by default."""
        assert has_permission("accountant", Permission.FINANCIAL_READ)
        assert has_permission("accountant", Permission.FINANCIAL_WRITE)
        assert has_permission("accountant", Permission.FINANCE_OVERVIEW_READ)
        assert has_permission("accountant", Permission.RECEIVABLE_READ)
        assert has_permission("accountant", Permission.PAYMENT_READ)
        assert has_permission("accountant", Permission.PAYMENT_CREATE)
        assert has_permission("accountant", Permission.PAYMENT_VOID)
        assert has_permission("accountant", Permission.EXPENSE_READ)
        assert has_permission("accountant", Permission.EXPENSE_MANAGE)
        assert has_permission("accountant", Permission.PAYROLL_READ)
        assert not has_permission("accountant", Permission.PAYROLL_MANAGE)
        assert has_permission("accountant", Permission.COMPENSATION_READ)
        assert has_permission("accountant", Permission.REPORT_READ)
        assert has_permission("accountant", Permission.REPORT_EXPORT)
        assert has_permission("accountant", Permission.CLINICAL_READ)

    def test_manager_can_read_clinical(self):
        """Managers should have CLINICAL_READ and SYSTEM_CONFIG."""
        assert has_permission("manager", Permission.CLINICAL_READ)
        assert has_permission("manager", Permission.SYSTEM_CONFIG)

    def test_guest_has_no_permissions(self):
        """Guest role should have zero permissions."""
        guest_perms = ROLE_PERMISSIONS.get(Role.GUEST, set())
        assert len(guest_perms) == 0

    def test_invalid_role_returns_false(self):
        """Unknown role strings should be denied."""
        assert not has_permission("hacker", Permission.PATIENT_READ)
        assert not has_permission("", Permission.PATIENT_READ)
        # Note: "ADMIN" IS valid because has_permission does .lower()


# ============================================
# Test: has_permission function edge cases
# ============================================

class TestHasPermission:
    def test_case_insensitive_role(self):
        """has_permission should handle case-insensitive role string via .lower()."""
        assert has_permission("Admin", Permission.PATIENT_READ)
        assert has_permission("DOCTOR", Permission.CLINICAL_READ)

    def test_all_roles_have_ai_chat(self):
        """All non-guest roles should have AI_CHAT."""
        for role in [Role.ADMIN, Role.DOCTOR, Role.RECEPTIONIST, Role.NURSE, Role.ACCOUNTANT]:
            assert Permission.AI_CHAT in ROLE_PERMISSIONS[role], f"{role} missing AI_CHAT"


# ============================================
# Test: get_role_permissions
# ============================================

class TestGetRolePermissions:
    def test_returns_correct_set_for_doctor(self):
        perms = get_role_permissions("doctor")
        assert Permission.CLINICAL_READ in perms
        assert Permission.PATIENT_DELETE not in perms

    def test_returns_empty_for_invalid(self):
        perms = get_role_permissions("nonexistent")
        assert perms == set()


class TestPatientAccountAdjustPermission:
    def test_only_admin_super_admin_manager_have_patient_account_adjust(self):
        for role in (Role.ADMIN, "super_admin", "manager"):
            assert has_permission(role, Permission.PATIENT_ACCOUNT_ADJUST), (
                f"{role} should have PATIENT_ACCOUNT_ADJUST"
            )

        for role in (Role.RECEPTIONIST, Role.DOCTOR, Role.ACCOUNTANT, Role.NURSE, Role.GUEST):
            assert not has_permission(role, Permission.PATIENT_ACCOUNT_ADJUST), (
                f"{role} must NOT have PATIENT_ACCOUNT_ADJUST"
            )

