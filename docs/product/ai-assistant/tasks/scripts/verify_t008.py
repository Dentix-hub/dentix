#!/usr/bin/env python3
"""
Automated Verification Script for T008 (Codex Review Corrections):
Unify RBAC, Commercial Capabilities, Visibility, Rollout, and Confirmation Policies with ToolCatalog.

Usage:
  DATABASE_URL="sqlite:///:memory:" PYTHONPATH=. /home/ubuntu/dentix/.venv/bin/python \
    docs/product/ai-assistant/tasks/scripts/verify_t008.py
"""

from __future__ import annotations

import ast
import asyncio
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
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
    ai_service_file = ROOT / "backend" / "services" / "ai_service.py"

    policy_tree = ast.parse(policy_file.read_text(encoding="utf-8"))
    executor_tree = ast.parse(executor_file.read_text(encoding="utf-8"))
    executor_code = executor_file.read_text(encoding="utf-8")
    ai_service_code = ai_service_file.read_text(encoding="utf-8")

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
    assert "_extract_user_role" in executor_funcs, (
        "executor must define _extract_user_role for strict role normalization"
    )

    # Finding 1 AST check: No mock promotion to admin in executor
    assert "_mock_return_value" not in executor_code, "executor must not reference _mock_return_value"
    assert "MagicMock" not in executor_code, "executor must not reference MagicMock for role promotion"

    # Finding 2 AST check: Canonical feature flags used
    assert "FeatureFlagService" in executor_code, "executor must use FeatureFlagService"
    assert "rollout_check_failed" in executor_code, "executor must fail-closed on rollout DB error"

    # Finding 3 AST check: Patient visibility handles patient_name and fails closed
    assert "patient_name" in executor_code, "executor must support patient_name in visibility check"
    assert "visibility_check_failed" in executor_code, "executor must fail-closed on visibility DB error"

    # Finding 4 AST check: Confirmation enforcement in executor & closure in ai_service
    assert "requires_confirmation" in executor_code, "executor must gate requires_confirmation"
    assert "confirmation_required" in executor_code, "executor must return confirmation_required"
    assert "_confirmed" not in executor_code, "executor must not reference _confirmed for confirmation decisions"
    assert "confirmed is not True" in executor_code or "confirmed is True" in executor_code, (
        "executor must strictly check boolean True on confirmed"
    )
    assert "action == 'create_patient'" not in ai_service_code, (
        "ai_service must not contain client context create_patient fallback"
    )

    log("  -> CONFIRMED: AST checks passed across execution_policy.py, executor.py, and ai_service.py.")


# ==============================================================================
# Suite 2: Role-Permission Matrix, Aliases & Mock Rejection Audit
# ==============================================================================

def suite_2_role_matrix_and_aliases():
    log("[2] Auditing Complete Role-Permission Matrix & Mock Rejection via ToolCatalog...")

    from backend.ai.executor import ToolExecutor
    from backend.ai.tools.definitions import APPROVED_CATALOG_TOOL_NAMES

    def _make_exec(role: Any):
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

    # 6. Manager (Administrative manager lacks CLINICAL_WRITE, possesses finance/reception)
    mgr = _make_exec("manager")
    assert mgr._permission_error("create_patient") is None
    assert mgr._permission_error("create_payment") is None
    assert mgr._permission_error("get_expenses") is None
    assert mgr._permission_error("get_procedure_price") is None
    assert mgr._permission_error("record_medical_note")["error_code"] == "permission_denied"
    assert mgr._permission_error("add_treatment_voice")["error_code"] == "permission_denied"
    assert mgr._permission_error("update_tooth_status")["error_code"] == "permission_denied"

    # Admin (Full Access across approved catalog)
    adm = _make_exec("admin")
    for t in APPROVED_CATALOG_TOOL_NAMES:
        assert adm._permission_error(t) is None, f"Admin denied on {t}"

    # 7. Finding 1: Mock and Malformed Roles Must NEVER Be Promoted to Admin
    mock_role_user = _make_exec(MagicMock(spec=str))
    assert mock_role_user._permission_error("create_payment")["error_code"] == "permission_denied"
    assert mock_role_user._permission_error("greeting")["error_code"] == "permission_denied"

    invalid_role_user = _make_exec("hacker_role")
    assert invalid_role_user._permission_error("create_payment")["error_code"] == "permission_denied"

    guest = _make_exec("guest")
    assert guest._permission_error("greeting")["error_code"] == "permission_denied"
    assert guest._permission_error("create_patient")["error_code"] == "permission_denied"

    log("  -> CONFIRMED: Full role matrix and mock rejection verified (manager denied clinical, mocks never promoted).")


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
    log("[4] Auditing Combined Server-Side Gates (Permission, Commercial, Visibility, Rollout, Confirmation)...")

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

    # 3. Gate 4: Patient Visibility for Doctor by patient_id
    mock_db = AsyncMock()
    doc_user = SimpleNamespace(id=5, role="doctor", tenant_id=1, username="doc", full_name="Dr Doc", patient_visibility_mode="all_assigned")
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

    # 4. Gate 5: Confirmation Check Enforcement (Finding 1 Correction)
    with patch.object(executor, "_commercial_capability_error", new_callable=AsyncMock, return_value=None), \
         patch.object(executor, "_rollout_error", new_callable=AsyncMock, return_value=None):
        # 4a. confirmed=False -> confirmation_required
        conf_res = await executor.execute("create_payment", {"patient_name": "Test", "amount": 100}, confirmed=False)
        assert conf_res["success"] is False
        assert conf_res["error_code"] == "confirmation_required"
        assert conf_res["requires_confirmation"] is True

        # 4b. Parameter payload bypass attempts (_confirmed=True, 1, 'false', 'true') must NOT bypass Gate 5
        for bp_val in (True, 1, "false", "true", "True"):
            bp_res = await executor.execute(
                "create_payment",
                {"patient_name": "Test", "amount": 100, "_confirmed": bp_val},
                confirmed=False,
            )
            assert bp_res["success"] is False
            assert bp_res["error_code"] == "confirmation_required"

            bp_alias = await executor.execute(
                "add_treatment",
                {"patient_name": "Test", "procedure": "Filling", "cost": 100, "_confirmed": bp_val},
                confirmed=False,
            )
            assert bp_alias["success"] is False
            assert bp_alias["error_code"] == "confirmation_required"

        # 4c. Non-boolean truthiness values on confirmed argument must NOT bypass Gate 5
        for non_bool in (1, "true", "True", [True], object()):
            nb_res = await executor.execute(
                "create_payment",
                {"patient_name": "Test", "amount": 100},
                confirmed=non_bool,
            )
            assert nb_res["success"] is False
            assert nb_res["error_code"] == "confirmation_required"

    log("  -> CONFIRMED: Combined server-side gates properly block unauthorized states.")


# ==============================================================================
# Suite 5: Negative Mutation Checks (Strict try/except/else)
# ==============================================================================

async def suite_5_negative_mutation_checks():
    log("[5] Running 8 Negative Mutation Checks (Strict try/except/else)...")

    from backend.ai.executor import ToolExecutor

    def _exec(role: Any):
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

    # Mutation 3: Finding 1 - Mock role executing privileged write tool must be rejected as guest
    try:
        mock_u = _exec(MagicMock(spec=str))
        err = mock_u._permission_error("create_payment")
        if err is None or err.get("error_code") != "permission_denied":
            raise AssertionError("Mutation 3 failed: mock role was promoted or not rejected")
    except AssertionError:
        raise
    except Exception as exc:
        raise AssertionError(f"Mutation 3 raised unexpected exception: {exc}")
    else:
        log("  -> PASSED Mutation 3: Mock role strictly rejected as guest (no admin promotion).")

    # Mutation 4: Finding 2 - Rollout check fails closed on DB query exception
    try:
        failing_db = AsyncMock()
        failing_db.execute.side_effect = RuntimeError("DB error")
        fail_exec = ToolExecutor(db=failing_db, user=SimpleNamespace(id=1, role="admin", tenant_id=1))
        res = await fail_exec._rollout_error("record_medical_note")
        if res is None or res.get("error_code") != "rollout_check_failed":
            raise AssertionError("Mutation 4 failed: rollout gate did not fail-closed on DB error")
    except AssertionError:
        raise
    except Exception as exc:
        raise AssertionError(f"Mutation 4 raised unexpected exception: {exc}")
    else:
        log("  -> PASSED Mutation 4: Rollout check fails closed with rollout_check_failed on DB error.")

    # Mutation 5: Finding 3 - Patient visibility check fails closed on DB query exception
    try:
        failing_db = AsyncMock()
        failing_db.execute.side_effect = RuntimeError("DB error")
        fail_exec = ToolExecutor(
            db=failing_db,
            user=SimpleNamespace(id=5, role="doctor", tenant_id=1, patient_visibility_mode="all_assigned"),
        )
        res = await fail_exec._patient_visibility_error("record_medical_note", {"patient_name": "Tarek"})
        if res is None or res.get("error_code") != "visibility_check_failed":
            raise AssertionError("Mutation 5 failed: patient visibility did not fail-closed on DB error")
    except AssertionError:
        raise
    except Exception as exc:
        raise AssertionError(f"Mutation 5 raised unexpected exception: {exc}")
    else:
        log("  -> PASSED Mutation 5: Patient visibility fails closed with visibility_check_failed on DB error.")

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

    # Mutation 8: Finding 4 - Unconfirmed write tool execution blocked before handler even with _confirmed payload
    try:
        adm = _exec("admin")
        with patch.object(adm, "_commercial_capability_error", new_callable=AsyncMock, return_value=None), \
             patch.object(adm, "_rollout_error", new_callable=AsyncMock, return_value=None):
            # Normal unconfirmed
            res1 = await adm.execute("create_patient", {"name": "Unconfirmed Patient"}, confirmed=False)
            if res1.get("success") is not False or res1.get("error_code") != "confirmation_required":
                raise AssertionError("Mutation 8 failed: write tool without confirmation was not blocked")

            # Payload bypass attempt _confirmed=True
            res2 = await adm.execute("create_patient", {"name": "Unconfirmed Patient", "_confirmed": True}, confirmed=False)
            if res2.get("success") is not False or res2.get("error_code") != "confirmation_required":
                raise AssertionError("Mutation 8 failed: _confirmed=True bypassed confirmation")

            # Payload bypass attempt _confirmed=1
            res3 = await adm.execute("create_patient", {"name": "Unconfirmed Patient", "_confirmed": 1}, confirmed=False)
            if res3.get("success") is not False or res3.get("error_code") != "confirmation_required":
                raise AssertionError("Mutation 8 failed: _confirmed=1 bypassed confirmation")

            # Payload bypass attempt _confirmed='false'
            res4 = await adm.execute("create_patient", {"name": "Unconfirmed Patient", "_confirmed": "false"}, confirmed=False)
            if res4.get("success") is not False or res4.get("error_code") != "confirmation_required":
                raise AssertionError("Mutation 8 failed: _confirmed='false' bypassed confirmation")
    except AssertionError:
        raise
    except Exception as exc:
        raise AssertionError(f"Mutation 8 raised unexpected exception: {exc}")
    else:
        log("  -> PASSED Mutation 8: Unconfirmed write tools and _confirmed bypass attempts strictly blocked with confirmation_required.")


# ==============================================================================
# Suite 6: Isolated Real PostgreSQL 14 Cluster Verification
# ==============================================================================

async def suite_6_isolated_postgresql_14_cluster():
    log("[6] Auditing Gates on Isolated Real PostgreSQL 14 Cluster (Unix Socket)...")

    pg_bin = "/usr/lib/postgresql/14/bin"
    initdb_path = os.path.join(pg_bin, "initdb")
    postgres_path = os.path.join(pg_bin, "postgres")
    pg_ctl_path = os.path.join(pg_bin, "pg_ctl")

    # Mandatory Check: if PostgreSQL 14 binary is missing, fail execution with non-zero exit code
    if not os.path.exists(initdb_path):
        raise RuntimeError(
            f"MANDATORY AUDIT FAILED: PostgreSQL 14 binary 'initdb' not found at {initdb_path}. "
            "Isolated PostgreSQL 14 cluster verification is mandatory and cannot be skipped."
        )

    tmp_dir = tempfile.mkdtemp(prefix="dentix_pg_t008_")
    data_dir = os.path.join(tmp_dir, "data")
    sock_dir = os.path.join(tmp_dir, "sock")
    os.makedirs(sock_dir, exist_ok=True)
    pg_port = "54329"

    proc = None
    try:
        # 1. Initialize temporary PostgreSQL cluster
        subprocess.run(
            [initdb_path, "-D", data_dir, "--no-sync", "-A", "trust", "-U", "postgres"],
            check=True,
            capture_output=True,
        )

        # 2. Start PostgreSQL daemon bound ONLY to local unix domain socket
        cmd = [postgres_path, "-D", data_dir, "-k", sock_dir, "-p", pg_port, "-h", ""]
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(1.5)

        # 3. Connect via asyncpg
        from sqlalchemy import select
        from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
        from backend.models import Base, FeatureFlag, TenantFeature, Tenant, User, Patient, Treatment
        from backend.services.clinical_workspace_service import FEATURE_FLAG_CLINICAL_NATIVE_WRITES
        from backend.ai.executor import ToolExecutor

        url = f"postgresql+asyncpg://postgres@/postgres?host={sock_dir}&port={pg_port}"
        engine = create_async_engine(url)

        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
        async with Session() as session:
            # Seed Tenants, Users, Patients
            session.add_all([
                Tenant(id=98, name="Tenant 98"),
                Tenant(id=99, name="Tenant 99"),
            ])
            doc10 = User(
                id=10, tenant_id=99, username="doc10", email="doc10@clinic.com",
                hashed_password="x", role="doctor", patient_visibility_mode="all_assigned"
            )
            doc11 = User(
                id=11, tenant_id=99, username="doc11", email="doc11@clinic.com",
                hashed_password="x", role="doctor", patient_visibility_mode="all_assigned"
            )
            session.add_all([doc10, doc11])

            p_vis = Patient(id=101, tenant_id=99, name="Ahmed Visible", phone="01000000001", assigned_doctor_id=10)
            p_res = Patient(id=102, tenant_id=99, name="Tarek Restricted", phone="01000000002", assigned_doctor_id=11)
            p_oth = Patient(id=103, tenant_id=98, name="Other Clinic Patient", phone="01000000003", assigned_doctor_id=10)
            session.add_all([p_vis, p_res, p_oth])
            await session.commit()

            executor = ToolExecutor(session, doc10)

            # Check 6.1: Missing flag in PostgreSQL -> rollout_restricted
            r1 = await executor._rollout_error("record_medical_note")
            assert r1 is not None and r1["error_code"] == "rollout_restricted", (
                f"Expected rollout_restricted on missing flag, got {r1}"
            )
            log("  -> Check 6.1 PASSED: PostgreSQL missing flag rejected with rollout_restricted.")

            # Check 6.2: Globally disabled flag -> rollout_restricted
            flag = FeatureFlag(key=FEATURE_FLAG_CLINICAL_NATIVE_WRITES, is_global_enabled=False, rollout_percentage=100)
            session.add(flag)
            await session.commit()
            r2 = await executor._rollout_error("record_medical_note")
            assert r2 is not None and r2["error_code"] == "rollout_restricted", (
                f"Expected rollout_restricted on globally disabled flag, got {r2}"
            )
            log("  -> Check 6.2 PASSED: PostgreSQL globally disabled flag rejected with rollout_restricted.")

            # Check 6.3: Rollout 1% tenant 99 -> rollout_restricted
            flag.is_global_enabled = True
            flag.rollout_percentage = 1
            await session.commit()
            r3 = await executor._rollout_error("record_medical_note")
            assert r3 is not None and r3["error_code"] == "rollout_restricted", (
                f"Expected rollout_restricted on 1% rollout tenant 99, got {r3}"
            )
            log("  -> Check 6.3 PASSED: PostgreSQL 1% rollout (tenant 99 excluded) rejected with rollout_restricted.")

            # Check 6.4: Tenant override enabled -> None (allowed)
            override = TenantFeature(tenant_id=99, feature_key=FEATURE_FLAG_CLINICAL_NATIVE_WRITES, is_enabled=True)
            session.add(override)
            await session.commit()
            r4 = await executor._rollout_error("record_medical_note")
            assert r4 is None, f"Expected None on tenant override, got {r4}"
            log("  -> Check 6.4 PASSED: PostgreSQL tenant override allowed rollout.")

            # Check 6.5: Visible patient by name -> None (allowed)
            v1 = await executor._patient_visibility_error("record_medical_note", {"patient_name": "Ahmed Visible"})
            assert v1 is None, f"Expected None on visible patient, got {v1}"
            log("  -> Check 6.5 PASSED: PostgreSQL doctor visibility allowed visible patient by name.")

            # Check 6.6: Restricted patient by name (within same clinic 99) -> patient_visibility_denied
            v2 = await executor._patient_visibility_error("record_medical_note", {"patient_name": "Tarek Restricted"})
            assert v2 is not None and v2["error_code"] == "patient_visibility_denied", (
                f"Expected patient_visibility_denied, got {v2}"
            )
            log("  -> Check 6.6 PASSED: PostgreSQL doctor visibility denied restricted patient by name.")

            # Check 6.7: Other clinic patient by ID (cross-tenant 98 vs 99) -> patient_visibility_denied
            v3 = await executor._patient_visibility_error("record_medical_note", {"patient_id": 103})
            assert v3 is not None and v3["error_code"] == "patient_visibility_denied", (
                f"Expected patient_visibility_denied on other clinic patient ID, got {v3}"
            )
            v3_exec = await executor.execute("record_medical_note", {"patient_id": 103, "content": "Leak attempt"}, confirmed=True)
            assert v3_exec["success"] is False and v3_exec["error_code"] == "patient_visibility_denied"
            log("  -> Check 6.7 PASSED: PostgreSQL cross-tenant patient access by ID blocked with patient_visibility_denied.")

            # Check 6.8: Other clinic patient by name via canonical tool execution (record_medical_note)
            v4_exec = await executor.execute("record_medical_note", {"patient_name": "Other Clinic Patient", "content": "Cross-clinic note"}, confirmed=True)
            assert v4_exec.get("action") != "note_recorded", "record_medical_note leaked cross-tenant patient"
            assert v4_exec.get("error_code") == "not_found" or v4_exec.get("requires_patient") is True
            log("  -> Check 6.8 PASSED: PostgreSQL canonical tool execution on other clinic patient by name rejected without data mutation.")

            # Check 6.9: Other clinic patient by name via alias execution (add_treatment)
            v5_alias = await executor.execute("add_treatment", {"patient_name": "Other Clinic Patient", "procedure": "Extraction", "cost": 500}, confirmed=True)
            assert v5_alias.get("action") != "treatment_added", "add_treatment leaked cross-tenant patient"
            assert v5_alias.get("requires_patient") is True or v5_alias.get("error_code") == "not_found"
            log("  -> Check 6.9 PASSED: PostgreSQL alias tool execution on other clinic patient by name rejected without treatment addition.")

            # Check 6.10: Database verification confirming patient 103 data is pristine
            reloaded_p_oth = await session.get(Patient, 103)
            assert reloaded_p_oth.notes is None or "Cross-clinic note" not in reloaded_p_oth.notes
            t_stmt = select(Treatment).where(Treatment.patient_id == 103)
            t_rows = (await session.execute(t_stmt)).scalars().all()
            assert len(t_rows) == 0, f"Found {len(t_rows)} unauthorized treatments on other clinic patient"
            log("  -> Check 6.10 PASSED: Database confirmed zero cross-tenant data leakage or mutations on patient 103.")

            # Check 6.11: Positive permitted case on PostgreSQL: authorized patient (Ahmed Visible) succeeds with confirmed=True
            v6_ok = await executor.execute("record_medical_note", {"patient_name": "Ahmed Visible", "content": "Authorized Note"}, confirmed=True)
            assert v6_ok.get("action") == "note_recorded"
            v7_alias_ok = await executor.execute("add_treatment", {"patient_name": "Ahmed Visible", "procedure": "Authorized Scaling", "cost": 150}, confirmed=True)
            assert v7_alias_ok.get("action") == "treatment_added"
            log("  -> Check 6.11 PASSED: PostgreSQL permitted canonical and alias writes succeed for authorized visible patient.")

        await engine.dispose()
        log("  -> CONFIRMED: Real PostgreSQL 14 cluster verified all rollout, visibility, and cross-tenant isolation gates.")
    finally:
        if proc:
            subprocess.run([pg_ctl_path, "-D", data_dir, "stop", "-m", "immediate"], capture_output=True)
            proc.wait()
        shutil.rmtree(tmp_dir, ignore_errors=True)


def main():
    log("=== T008 AUTOMATED VERIFICATION: RBAC, POLICY ENGINE, GATES, PG14 & MUTATIONS ===")
    suite_0_lineage_and_checkout()
    suite_1_ast_audit()
    suite_2_role_matrix_and_aliases()
    suite_3_confirmation_policies()
    asyncio.run(suite_4_server_side_gates_async())
    asyncio.run(suite_5_negative_mutation_checks())
    asyncio.run(suite_6_isolated_postgresql_14_cluster())
    log("\n=== ALL T008 VERIFICATION CHECKS, PG14 GATES & 8 NEGATIVE MUTATIONS PASSED (EXIT CODE: 0) ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
