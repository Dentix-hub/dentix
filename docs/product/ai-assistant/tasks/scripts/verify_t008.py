#!/usr/bin/env python3
"""
Automated Verification Script for T008:
Unify RBAC, Commercial Capabilities, Visibility, Rollout, and Confirmation Policies with ToolCatalog.

Usage:
  DATABASE_URL="sqlite:///:memory:" PYTHONPATH=. /home/ubuntu/dentix/.venv/bin/python \
    docs/product/ai-assistant/tasks/scripts/verify_t008.py
"""

from __future__ import annotations

import ast
import asyncio
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = Path("/home/ubuntu/dentix-ai-assistant-a02")
PLAN_ROOT = Path("/home/ubuntu/dentix-ai-assistant-plan")
EXPECTED_BASE = "b3d82d61ae933770ba2fde83ddcc49d581f94ef0"


def log(msg: str) -> None:
    print(msg, flush=True)


# ==============================================================================
# Suite 0: Execution Checkout & Lineage Audit
# ==============================================================================

def suite_0_lineage_and_checkout():
    log("[0] Auditing Execution Checkout Lineage & Git Ref Separation...")
    assert ROOT.is_dir(), f"A02 execution directory missing: {ROOT}"
    assert PLAN_ROOT.is_dir(), f"Planning directory missing: {PLAN_ROOT}"

    branch_proc = subprocess.run(
        ["git", "-C", str(ROOT), "rev-parse", "--abbrev-ref", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    )
    branch = branch_proc.stdout.strip()
    assert branch == "feat/ai-assistant-a02-contracts", f"Unexpected A02 branch: {branch}"

    head_proc = subprocess.run(
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    )
    head_sha = head_proc.stdout.strip()

    merge_base_proc = subprocess.run(
        ["git", "-C", str(ROOT), "merge-base", EXPECTED_BASE, head_sha],
        capture_output=True,
        text=True,
        check=True,
    )
    assert merge_base_proc.stdout.strip() == EXPECTED_BASE, (
        f"HEAD {head_sha} does not contain base {EXPECTED_BASE}"
    )

    log(f"  -> CONFIRMED: A02 branch {branch} properly descends from base {EXPECTED_BASE[:8]}.")


# ==============================================================================
# Suite 1: Static AST Audit of Policy & Executor
# ==============================================================================

def suite_1_ast_audit():
    log("[1] Static AST Audit of execution_policy.py & executor.py...")

    policy_file = ROOT / "backend" / "ai" / "policy" / "execution_policy.py"
    executor_file = ROOT / "backend" / "ai" / "executor.py"

    policy_tree = ast.parse(policy_file.read_text(encoding="utf-8"))
    executor_tree = ast.parse(executor_file.read_text(encoding="utf-8"))

    # Ensure execution_policy imports from tool_registry
    policy_imports = [
        alias.name
        for node in ast.walk(policy_tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    ]
    assert "tool_registry" in policy_imports, "execution_policy must import tool_registry"
    assert "APPROVED_CATALOG_TOOL_NAMES" in policy_imports, (
        "execution_policy must import APPROVED_CATALOG_TOOL_NAMES"
    )

    # Ensure executor defines required error check methods in AST
    executor_funcs = [
        node.name
        for node in ast.walk(executor_tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    assert "_rollout_error" in executor_funcs, "executor must define _rollout_error"
    assert "_commercial_capability_error" in executor_funcs, (
        "executor must define _commercial_capability_error"
    )
    assert "_patient_visibility_error" in executor_funcs, (
        "executor must define _patient_visibility_error"
    )

    # Ensure executor imports CommercialDecisionEngine and has rollout / visibility logic
    executor_code = executor_file.read_text(encoding="utf-8")
    assert "CommercialDecisionEngine" in executor_code, "executor must use CommercialDecisionEngine"
    assert "is_ai_disabled" in executor_code, "executor must check is_ai_disabled"
    assert "is_ai_read_only" in executor_code, "executor must check is_ai_read_only"
    assert "patient_visibility_denied" in executor_code, "executor must enforce patient visibility"

    log("  -> CONFIRMED: AST checks passed across execution_policy.py and executor.py.")


# ==============================================================================
# Suite 2: Role-Permission Matrix & Aliases Audit
# ==============================================================================

def suite_2_role_matrix_and_aliases():
    log("[2] Auditing Complete Role-Permission Matrix & Aliases via ToolCatalog...")

    from backend.ai.executor import ToolExecutor
    from backend.ai.policy.execution_policy import policy_engine
    from backend.ai.tools.definitions import APPROVED_CATALOG_TOOL_NAMES

    def _make_exec(role: str):
        user = SimpleNamespace(id=1, role=role, tenant_id=1, username=f"u_{role}", full_name=f"User {role}")
        return ToolExecutor(db=object(), user=user)

    # 1. Doctor Matrix
    doc = _make_exec("doctor")
    assert doc._permission_error("record_medical_note") is None
    assert doc._permission_error("add_treatment_voice") is None
    assert doc._permission_error("add_treatment") is None  # alias
    assert doc._permission_error("parse_medical_dictation") is None
    assert doc._permission_error("analyze_medical_dictation") is None  # alias
    assert doc._permission_error("update_tooth_status") is None
    assert doc._permission_error("create_patient") is None
    assert doc._permission_error("create_appointment") is None
    assert doc._permission_error("greeting") is None
    # Doctor Denials
    assert doc._permission_error("create_payment")["error_code"] == "permission_denied"
    assert doc._permission_error("get_expenses")["error_code"] == "permission_denied"
    assert doc._permission_error("get_procedure_price")["error_code"] == "permission_denied"
    assert doc._permission_error("get_procedures_list")["error_code"] == "permission_denied"  # alias

    # 2. Receptionist Matrix
    rec = _make_exec("receptionist")
    assert rec._permission_error("create_patient") is None
    assert rec._permission_error("create_appointment") is None
    assert rec._permission_error("create_payment") is None
    assert rec._permission_error("get_financial_record") is None
    assert rec._permission_error("send_appointment_reminders") is None
    assert rec._permission_error("greeting") is None
    # Receptionist Denials
    assert rec._permission_error("record_medical_note")["error_code"] == "permission_denied"
    assert rec._permission_error("add_treatment_voice")["error_code"] == "permission_denied"
    assert rec._permission_error("add_treatment")["error_code"] == "permission_denied"
    assert rec._permission_error("parse_medical_dictation")["error_code"] == "permission_denied"
    assert rec._permission_error("update_tooth_status")["error_code"] == "permission_denied"
    assert rec._permission_error("get_expenses")["error_code"] == "permission_denied"
    assert rec._permission_error("get_procedure_price")["error_code"] == "permission_denied"

    # 3. Accountant Matrix
    acc = _make_exec("accountant")
    assert acc._permission_error("create_payment") is None
    assert acc._permission_error("get_expenses") is None
    assert acc._permission_error("get_procedure_price") is None
    assert acc._permission_error("get_procedures_list") is None  # alias
    assert acc._permission_error("get_doctor_ranking") is None
    assert acc._permission_error("greeting") is None
    # Accountant Denials
    assert acc._permission_error("create_patient")["error_code"] == "permission_denied"
    assert acc._permission_error("create_appointment")["error_code"] == "permission_denied"
    assert acc._permission_error("record_medical_note")["error_code"] == "permission_denied"
    assert acc._permission_error("add_treatment")["error_code"] == "permission_denied"

    # 4. Nurse Matrix
    nurse = _make_exec("nurse")
    assert nurse._permission_error("greeting") is None
    assert nurse._permission_error("record_medical_note")["error_code"] == "permission_denied"
    assert nurse._permission_error("create_patient")["error_code"] == "permission_denied"
    assert nurse._permission_error("create_payment")["error_code"] == "permission_denied"

    # 5. Assistant Matrix
    asst = _make_exec("assistant")
    assert asst._permission_error("get_appointments") is None
    assert asst._permission_error("find_available_slots") is None
    assert asst._permission_error("create_patient")["error_code"] == "permission_denied"
    assert asst._permission_error("record_medical_note")["error_code"] == "permission_denied"

    # 6. Manager & Admin
    mgr = _make_exec("manager")
    assert mgr._permission_error("create_patient") is None
    assert mgr._permission_error("create_payment") is None
    assert mgr._permission_error("get_expenses") is None
    assert mgr._permission_error("get_procedure_price") is None
    assert mgr._permission_error("record_medical_note")["error_code"] == "permission_denied"

    adm = _make_exec("admin")
    for t in APPROVED_CATALOG_TOOL_NAMES:
        assert adm._permission_error(t) is None, f"Admin denied on {t}"

    # 7. Guest (No AI_CHAT)
    guest = _make_exec("guest")
    assert guest._permission_error("greeting")["error_code"] == "permission_denied"
    assert guest._permission_error("create_patient")["error_code"] == "permission_denied"

    log("  -> CONFIRMED: Full role matrix and aliases audit verified across all roles.")


# ==============================================================================
# Suite 3: Unified Confirmation & Preview Policies Audit
# ==============================================================================

def suite_3_confirmation_policies():
    log("[3] Auditing Unified Confirmation & Preview Policies (T008)...")

    from backend.ai.policy.execution_policy import policy_engine

    expected_write_tools = {
        "create_patient", "create_appointment", "smart_book_appointment",
        "record_medical_note", "add_treatment_voice", "add_treatment",
        "create_payment", "learn_clinic_info", "forget_info",
        "send_appointment_reminders", "send_whatsapp_message", "update_tooth_status"
    }

    for tool in expected_write_tools:
        assert policy_engine.check_requires_confirmation(tool) is True, (
            f"Write tool {tool} must require confirmation"
        )

    expected_read_tools = {
        "get_patient_file", "search_patients", "get_appointments", "find_available_slots",
        "get_financial_record", "get_expenses", "get_today_payments", "get_procedure_price",
        "get_procedures_list", "get_clinic_info", "list_my_knowledge", "response", "greeting",
        "parse_medical_dictation", "analyze_medical_dictation"
    }

    for tool in expected_read_tools:
        assert policy_engine.check_requires_confirmation(tool) is False, (
            f"Read tool {tool} should not require confirmation"
        )

    # Unknown tools fail-safe
    assert policy_engine.check_requires_confirmation("echo_test") is True
    assert policy_engine.check_requires_confirmation("non_existent_tool") is True

    log("  -> CONFIRMED: All 12 write tools require confirmation; all read tools do not; unknown fail-safe to True.")


# ==============================================================================
# Suite 4: Combined Server-Side Gates (Async Execution)
# ==============================================================================

async def suite_4_server_side_gates_async():
    log("[4] Auditing Combined Server-Side Gates (Permission, Commercial, Visibility, Rollout)...")

    from backend.ai.executor import ToolExecutor

    user = SimpleNamespace(id=1, role="admin", tenant_id=1, username="admin", full_name="Admin")
    executor = ToolExecutor(db=object(), user=user)

    # 1. Gate 0: Global AI Disabled switch
    with patch("backend.core.config.is_ai_disabled", return_value=True):
        res = await executor.execute("get_patient_file", {"patient_name": "Test"})
        assert res["success"] is False
        assert res["error_code"] == "ai_disabled"

    # 2. Gate 3: Read-Only Switch
    with patch("backend.core.config.is_ai_disabled", return_value=False), \
         patch("backend.core.config.is_ai_read_only", return_value=True):
        res = await executor.execute("create_payment", {"patient_name": "Test", "amount": 100})
        assert res["success"] is False
        assert res["error_code"] == "read_only_mode"

    # 3. Gate 4: Patient Visibility for Doctor
    mock_db = AsyncMock()
    doc_user = SimpleNamespace(id=5, role="doctor", tenant_id=1, username="doc", full_name="Dr Doc")
    doc_executor = ToolExecutor(db=mock_db, user=doc_user)

    with patch.object(doc_executor, "_commercial_capability_error", new_callable=AsyncMock, return_value=None), \
         patch.object(doc_executor, "_rollout_error", new_callable=AsyncMock, return_value=None), \
         patch("backend.services.visibility_service.get_visibility_service") as mock_get_vis:
        mock_vis = MagicMock()
        mock_vis.can_view_patient = AsyncMock(return_value=False)
        mock_get_vis.return_value = mock_vis

        vis_res = await doc_executor.execute("record_medical_note", {"patient_id": 999, "content": "Note"})
        assert vis_res["success"] is False
        assert vis_res["error_code"] == "patient_visibility_denied"

    log("  -> CONFIRMED: Combined server-side gates properly block unauthorized states.")


# ==============================================================================
# Suite 5: Negative Mutation Checks (Strict try/except/else)
# ==============================================================================

async def suite_5_negative_mutation_checks():
    log("[5] Running 8 Negative Mutation Checks (Strict try/except/else)...")

    from backend.ai.executor import ToolExecutor

    def _exec(role: str):
        u = SimpleNamespace(id=1, role=role, tenant_id=1, username=f"u_{role}", full_name=f"U {role}")
        return ToolExecutor(db=object(), user=u)

    # Mutation 1: Doctor executing create_payment must be rejected
    try:
        err = _exec("doctor")._permission_error("create_payment")
        if err is None or err.get("error_code") != "permission_denied":
            raise AssertionError("Mutation 1 failed: doctor was not rejected on create_payment")
    except AssertionError:
        raise
    except Exception as exc:
        raise AssertionError(f"Mutation 1 raised unexpected exception: {exc}")
    else:
        log("  -> PASSED Mutation 1: Doctor denied on create_payment.")

    # Mutation 2: Receptionist executing record_medical_note must be rejected
    try:
        err = _exec("receptionist")._permission_error("record_medical_note")
        if err is None or err.get("error_code") != "permission_denied":
            raise AssertionError("Mutation 2 failed: receptionist was not rejected on record_medical_note")
    except AssertionError:
        raise
    except Exception as exc:
        raise AssertionError(f"Mutation 2 raised unexpected exception: {exc}")
    else:
        log("  -> PASSED Mutation 2: Receptionist denied on record_medical_note.")

    # Mutation 3: Receptionist executing get_procedure_price (no REPORT_READ) must be rejected
    try:
        err = _exec("receptionist")._permission_error("get_procedure_price")
        if err is None or err.get("error_code") != "permission_denied":
            raise AssertionError("Mutation 3 failed: receptionist was not rejected on get_procedure_price")
    except AssertionError:
        raise
    except Exception as exc:
        raise AssertionError(f"Mutation 3 raised unexpected exception: {exc}")
    else:
        log("  -> PASSED Mutation 3: Receptionist denied on get_procedure_price.")

    # Mutation 4: Nurse executing parse_medical_dictation must be rejected
    try:
        err = _exec("nurse")._permission_error("parse_medical_dictation")
        if err is None or err.get("error_code") != "permission_denied":
            raise AssertionError("Mutation 4 failed: nurse was not rejected on parse_medical_dictation")
    except AssertionError:
        raise
    except Exception as exc:
        raise AssertionError(f"Mutation 4 raised unexpected exception: {exc}")
    else:
        log("  -> PASSED Mutation 4: Nurse denied on parse_medical_dictation.")

    # Mutation 5: Untyped echo_test extension execution must be blocked with unknown_tool
    try:
        res = await _exec("admin").execute("echo_test", {"query": "hello"})
        if res.get("success") is not False or res.get("error_code") != "unknown_tool":
            raise AssertionError("Mutation 5 failed: untyped echo_test was not blocked as unknown_tool")
    except AssertionError:
        raise
    except Exception as exc:
        raise AssertionError(f"Mutation 5 raised unexpected exception: {exc}")
    else:
        log("  -> PASSED Mutation 5: Untyped tool echo_test blocked as unknown_tool.")

    # Mutation 6: Write tool under AI_READ_ONLY must be blocked
    try:
        with patch("backend.core.config.is_ai_disabled", return_value=False), \
             patch("backend.core.config.is_ai_read_only", return_value=True):
            res = await _exec("admin").execute("create_patient", {"name": "Test"})
            if res.get("success") is not False or res.get("error_code") != "read_only_mode":
                raise AssertionError("Mutation 6 failed: create_patient not blocked under read_only_mode")
    except AssertionError:
        raise
    except Exception as exc:
        raise AssertionError(f"Mutation 6 raised unexpected exception: {exc}")
    else:
        log("  -> PASSED Mutation 6: AI_READ_ONLY blocked write tool create_patient.")

    # Mutation 7: AI_GLOBAL_DISABLE must block execution
    try:
        with patch("backend.core.config.is_ai_disabled", return_value=True):
            res = await _exec("admin").execute("get_patient_file", {"patient_name": "Test"})
            if res.get("success") is not False or res.get("error_code") != "ai_disabled":
                raise AssertionError("Mutation 7 failed: tool execution not blocked under is_ai_disabled")
    except AssertionError:
        raise
    except Exception as exc:
        raise AssertionError(f"Mutation 7 raised unexpected exception: {exc}")
    else:
        log("  -> PASSED Mutation 7: AI_GLOBAL_DISABLE blocked execution with ai_disabled.")

    # Mutation 8: Doctor accessing unassigned patient must be blocked by visibility gate
    try:
        mock_db = AsyncMock()
        doc_u = SimpleNamespace(id=5, role="doctor", tenant_id=1, username="doc", full_name="Dr Doc")
        doc_ex = ToolExecutor(db=mock_db, user=doc_u)
        with patch.object(doc_ex, "_commercial_capability_error", new_callable=AsyncMock, return_value=None), \
             patch.object(doc_ex, "_rollout_error", new_callable=AsyncMock, return_value=None), \
             patch("backend.services.visibility_service.get_visibility_service") as mock_get_vis:
            mock_vis = MagicMock()
            mock_vis.can_view_patient = AsyncMock(return_value=False)
            mock_get_vis.return_value = mock_vis
            res = await doc_ex.execute("record_medical_note", {"patient_id": 888, "content": "Note"})
            if res.get("success") is not False or res.get("error_code") != "patient_visibility_denied":
                raise AssertionError("Mutation 8 failed: unassigned patient was not blocked by visibility gate")
    except AssertionError:
        raise
    except Exception as exc:
        raise AssertionError(f"Mutation 8 raised unexpected exception: {exc}")
    else:
        log("  -> PASSED Mutation 8: Doctor unassigned patient blocked with patient_visibility_denied.")


def main():
    log("=== T008 AUTOMATED VERIFICATION: RBAC, POLICY ENGINE, GATES & MUTATIONS ===")
    suite_0_lineage_and_checkout()
    suite_1_ast_audit()
    suite_2_role_matrix_and_aliases()
    suite_3_confirmation_policies()
    asyncio.run(suite_4_server_side_gates_async())
    asyncio.run(suite_5_negative_mutation_checks())
    log("\n=== ALL T008 VERIFICATION CHECKS & 8 NEGATIVE MUTATIONS PASSED (EXIT CODE: 0) ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
