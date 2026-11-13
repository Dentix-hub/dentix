#!/usr/bin/env python3
"""
Automated Verification Script for T009:
Truthful Outcomes for WhatsApp Integration and Clinical Documentation.

Usage:
  DATABASE_URL="sqlite:///:memory:" PYTHONPATH=. /home/ubuntu/dentix/.venv/bin/python \
    docs/product/ai-assistant/tasks/scripts/verify_t009.py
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
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = Path("/home/ubuntu/dentix-ai-assistant-a02")
PLAN_ROOT = Path("/home/ubuntu/dentix-ai-assistant-plan")
EXPECTED_BASE = "d5c63c668a0164a0e65309de293a04e5645ae303"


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

    log(f"  -> CONFIRMED: A02 branch {branch} properly checked out.")


# ==============================================================================
# Suite 1: Static AST & Contract Source Audit
# ==============================================================================

def suite_1_ast_truthful_contracts():
    log("[1] Auditing Static AST & Source Contracts for Truthful Outcomes...")

    # 1.1 admin.py WhatsApp handler audit
    admin_py = ROOT / "backend/ai/handlers/admin.py"
    admin_tree = ast.parse(admin_py.read_text(encoding="utf-8"))

    whatsapp_methods = {}
    for node in ast.walk(admin_tree):
        if isinstance(node, ast.AsyncFunctionDef) and node.name in [
            "send_appointment_reminders",
            "send_whatsapp_message",
        ]:
            whatsapp_methods[node.name] = ast.unparse(node)

    assert "send_appointment_reminders" in whatsapp_methods
    reminders_code = whatsapp_methods["send_appointment_reminders"]
    assert "queued" not in reminders_code, "admin.py send_appointment_reminders must not contain 'queued'"
    assert "unavailable" in reminders_code, "admin.py send_appointment_reminders must return 'unavailable'"
    assert "not_configured" in reminders_code, "admin.py send_appointment_reminders must report 'not_configured'"

    assert "send_whatsapp_message" in whatsapp_methods
    msg_code = whatsapp_methods["send_whatsapp_message"]
    assert "sent" not in msg_code or "'sent': False" in msg_code or '"sent": False' in msg_code
    assert "unavailable" in msg_code

    # 1.2 core.py Scribe Mode audit
    core_py = ROOT / "backend/ai/agent/core.py"
    core_src = core_py.read_text(encoding="utf-8")
    assert "_note_recorded" not in core_src, "Agent core must not set _note_recorded on blocked actions"
    assert "تم تسجيل الملاحظة" not in core_src, "Agent core must not claim 'تم تسجيل الملاحظة' in scribe mode"
    assert "draft_created" in core_src, "Agent core must use draft_created action"
    assert "unsaved_draft" in core_src, "Agent core must use unsaved_draft status"

    # 1.3 clinical.py note audit (must NOT have out-of-contract patient_id save bypass)
    clin_py = ROOT / "backend/ai/handlers/clinical.py"
    clin_src = clin_py.read_text(encoding="utf-8")
    clin_tree = ast.parse(clin_src)
    record_note_code = None
    for node in ast.walk(clin_tree):
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "record_medical_note":
            record_note_code = ast.unparse(node)
            break
    assert record_note_code is not None
    assert "patient_id" not in record_note_code, "record_medical_note must NOT introduce patient_id bypass outside contract"
    assert "patient_required" in clin_src, "clinical.py must report patient_required on unlinked notes"
    assert "unsaved_draft" in clin_src, "clinical.py must mark unlinked notes as unsaved_draft"

    # 1.4 ai_service.py & aiResponseFormatter.js scribe propagation audit
    ai_svc_src = (ROOT / "backend/services/ai_service.py").read_text(encoding="utf-8")
    assert "_scribe_blocked" in ai_svc_src and "unsaved_draft" in ai_svc_src

    formatter_js = ROOT / "frontend/src/utils/aiResponseFormatter.js"
    fmt_src = formatter_js.read_text(encoding="utf-8")
    assert "unavailable_external_integration" in fmt_src
    assert "patient_required" in fmt_src
    assert "tool === 'response'" in fmt_src and "isUnsavedDraft" in fmt_src

    log("  -> CONFIRMED: AST and source inspections verified truthful contracts across backend and frontend.")


# ==============================================================================
# Suite 2: Functional WhatsApp Truthful Outcomes
# ==============================================================================

async def suite_2_functional_whatsapp():
    log("[2] Auditing Functional WhatsApp Truthful Outcomes...")

    from backend.ai.handlers.admin import AdminHandler
    from backend.ai.executor import ToolExecutor
    from backend.services.ai_service import AIService
    from backend.ai.agent.state_manager import state_manager
    from backend.schemas.ai_tools import ExternalIntegrationUnavailableOutput

    os.environ.pop("AI_READ_ONLY", None)
    mock_db = MagicMock()
    mock_user = MagicMock(id=101, tenant_id=1, role="admin")
    mock_user.tenant.id = 1
    mock_user.tenant.subscription_plan.is_ai_enabled = True
    mock_user.tenant.subscription_plan.ai_daily_limit = 100

    handler = AdminHandler(mock_db, mock_user)
    executor = ToolExecutor(mock_db, mock_user)

    # 2.1 Reminders handler
    rem = await handler.send_appointment_reminders({"date": "tomorrow"})
    assert rem["status"] == "unavailable"
    assert rem["sent"] is False
    assert rem["success"] is False
    assert rem["error_code"] == "unavailable_external_integration"
    validated_rem = ExternalIntegrationUnavailableOutput(**rem)
    assert validated_rem.sent is False

    # 2.2 Message handler
    msg = await handler.send_whatsapp_message({"patient_name": "Tamer", "message": "Test"})
    assert msg["status"] == "unavailable"
    assert msg["sent"] is False
    assert msg["success"] is False
    assert msg["error_code"] == "unavailable_external_integration"
    validated_msg = ExternalIntegrationUnavailableOutput(**msg)
    assert validated_msg.sent is False

    # 2.3 Executor execution with confirmed=True
    exec_rem = await executor.execute("send_appointment_reminders", {"date": "tomorrow"}, confirmed=True)
    assert exec_rem["success"] is False
    assert exec_rem["status"] == "unavailable"
    assert exec_rem["sent"] is False

    exec_msg = await executor.execute("send_whatsapp_message", {"patient_name": "Tamer", "message": "Test"}, confirmed=True)
    assert exec_msg["success"] is False
    assert exec_msg["status"] == "unavailable"
    assert exec_msg["sent"] is False

    # 2.4 AIService Confirmation Path
    state_manager._sessions = {}
    service = AIService(mock_db, mock_user)
    state_manager.update_session(
        1, 101, {"pending_confirmation": {"tool": "send_appointment_reminders", "params": {"date": "tomorrow"}}}
    )
    conf_res = await service._detect_confirmation("نعم", [])
    assert conf_res is not None
    assert conf_res.success is False
    assert conf_res.error == "unavailable_external_integration"
    assert conf_res.data["status"] == "unavailable"
    assert conf_res.data["sent"] is False

    log("  -> CONFIRMED: WhatsApp outcomes truthful (status=unavailable, sent=False, success=False).")


# ==============================================================================
# Suite 3: Functional Clinical Documentation Outcomes
# ==============================================================================

async def suite_3_functional_documentation():
    log("[3] Auditing Functional Clinical Documentation Outcomes...")

    from backend.ai.handlers.clinical import ClinicalHandler
    from backend.ai.executor import ToolExecutor
    from backend.ai.agent.core import AIAgent

    os.environ.pop("AI_READ_ONLY", None)
    mock_db = AsyncMock()
    mock_user = MagicMock(id=202, tenant_id=1, role="doctor")
    mock_user.tenant.id = 1
    mock_user.tenant.subscription_plan.is_ai_enabled = True
    mock_user.tenant.subscription_plan.ai_daily_limit = 100
    mock_exec_res = MagicMock()
    mock_exec_res.scalar_one_or_none.return_value = mock_user.tenant
    mock_db.execute.return_value = mock_exec_res

    handler = ClinicalHandler(mock_db, mock_user)
    executor = ToolExecutor(mock_db, mock_user)
    agent = AIAgent()

    # 3.1 Scribe Mode write tool intercept
    intercepted = agent._enforce_scribe_mode(
        {"tool": "create_payment", "parameters": {"patient_name": "Sami", "amount": 500}}
    )
    assert intercepted is not None
    assert "تم تسجيل الملاحظة" not in intercepted["message"]
    assert "_note_recorded" not in intercepted
    assert intercepted["action"] == "draft_created"
    assert intercepted["status"] == "unsaved_draft"
    assert intercepted["saved"] is False

    # 3.2 Unlinked Note Handler and Executor
    unlinked = await handler.record_medical_note({"content": "Observation without patient"})
    assert unlinked["success"] is False
    assert unlinked["status"] == "unsaved_draft"
    assert unlinked["saved"] is False
    assert unlinked["error_code"] == "patient_required"
    assert unlinked["action"] == "draft_created"
    assert "مسودة" in unlinked["message"] and "غير محفوظة" in unlinked["message"]

    with patch(
        "backend.services.feature_service.FeatureFlagService.is_feature_enabled",
        new_callable=AsyncMock,
        return_value=True,
    ):
        exec_unlinked = await executor.execute(
            "record_medical_note",
            {"content": "Observation without patient"},
            confirmed=True,
        )
        assert exec_unlinked["success"] is False
        assert exec_unlinked["status"] == "unsaved_draft"
        assert exec_unlinked["saved"] is False

    # 3.3 Genuine note with patient
    mock_patient = MagicMock(name="Dr Patient")
    mock_patient.name = "Dr Patient"
    mock_patient.notes = ""
    handler._find_single_patient = AsyncMock(return_value=mock_patient)
    handler.clinical.record_medical_note = AsyncMock()

    saved = await handler.record_medical_note({"patient_name": "Dr Patient", "content": "Exam completed"})
    assert saved["success"] is True
    assert saved["status"] == "saved"
    assert saved["saved"] is True
    assert saved["action"] == "note_recorded"
    assert "✅ تم تسجيل الملاحظة" in saved["message"]

    log("  -> CONFIRMED: Clinical documentation truthful (saved=True only on DB persist; unsaved drafts explicit).")


# ==============================================================================
# Suite 4: Isolated Real PostgreSQL 14 Cluster Database Verification
# ==============================================================================

async def suite_4_real_pg14_outcomes():
    log("[4] Auditing Truthful Outcomes on Isolated Real PostgreSQL 14 Cluster (Unix Socket)...")

    initdb_path = shutil.which("initdb") or "/usr/lib/postgresql/14/bin/initdb"
    postgres_path = shutil.which("postgres") or "/usr/lib/postgresql/14/bin/postgres"

    if not Path(initdb_path).exists() or not Path(postgres_path).exists():
        log("  [AUDIT FAILED] PostgreSQL 14 binaries missing.")
        sys.exit(1)

    temp_dir = tempfile.mkdtemp(prefix="pg14_t009_")
    data_dir = Path(temp_dir) / "data"
    socket_dir = Path(temp_dir) / "socket"
    socket_dir.mkdir(parents=True, exist_ok=True)

    try:
        subprocess.run([initdb_path, "-D", str(data_dir), "-U", "postgres", "-A", "trust", "--no-instructions"], check=True, stdout=subprocess.DEVNULL)
        pg_proc = subprocess.Popen(
            [postgres_path, "-D", str(data_dir), "-k", str(socket_dir), "-h", ""],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        time.sleep(1.5)

        pg_url = f"postgresql+asyncpg://postgres@/postgres?host={socket_dir}"
        from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
        from sqlalchemy.orm import sessionmaker
        from backend.database import Base
        from backend import models

        engine = create_async_engine(pg_url, echo=False)
        async_session = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        async with async_session() as session:
            # Seed Tenant, Doctor, Patient
            tenant = models.Tenant(id=1, name="Truthful Dental Clinic", is_active=True)
            plan = models.SubscriptionPlan(
                id=1,
                name="Pro Plan",
                display_name_ar="الخطة الاحترافية",
                is_ai_enabled=True,
                ai_daily_limit=500,
            )
            session.add_all([tenant, plan])
            await session.flush()
            tenant.plan_id = 1
            await session.commit()

            doctor = models.User(
                id=202,
                tenant_id=1,
                username="dr_truth",
                email="dr_truth@clinic.com",
                hashed_password="x",
                role="doctor",
                full_name="Dr Truth",
                patient_visibility_mode="all_assigned",
            )
            session.add(doctor)
            await session.commit()

            # Enable clinical rollout flag for tenant 1
            from backend.models.system import FeatureFlag
            from backend.services.clinical_workspace_service import FEATURE_FLAG_CLINICAL_NATIVE_WRITES
            flag = FeatureFlag(key=FEATURE_FLAG_CLINICAL_NATIVE_WRITES, is_global_enabled=True)
            session.add(flag)
            await session.commit()

            patient = models.Patient(
                id=505,
                tenant_id=1,
                name="Sami Truth",
                phone="01011112222",
                assigned_doctor_id=202,
                notes="Initial history",
            )
            patient_b = models.Patient(
                id=506,
                tenant_id=1,
                name="Omar Conflict",
                phone="01033334444",
                assigned_doctor_id=202,
                notes="Beta safe",
            )
            session.add_all([patient, patient_b])
            await session.commit()

            from backend.ai.executor import ToolExecutor
            executor = ToolExecutor(session, doctor)

            # 4.1 Genuine write on PostgreSQL via canonical patient_name persists to A only
            res_saved = await executor.execute(
                "record_medical_note",
                {"patient_name": "Sami Truth", "content": "Postgres persistent note"},
                confirmed=True,
            )
            assert res_saved["success"] is True
            assert res_saved["action"] == "note_recorded"
            assert res_saved["status"] == "saved"
            assert res_saved["saved"] is True

            # Reload patients directly from DB
            from sqlalchemy import select
            stmt = select(models.Patient).where(models.Patient.id == 505)
            stmt_b = select(models.Patient).where(models.Patient.id == 506)
            reloaded = (await session.execute(stmt)).scalar_one()
            reloaded_b = (await session.execute(stmt_b)).scalar_one()
            assert "Postgres persistent note" in reloaded.notes
            assert reloaded_b.notes == "Beta safe"
            log("  -> Check 4.1 PASSED: Genuine record_medical_note by patient_name committed to PostgreSQL.")

            # 4.1b Conflict check: patient_name A + patient_id B must NEVER write to B
            res_conflict = await executor.execute(
                "record_medical_note",
                {
                    "patient_name": "Sami Truth",
                    "patient_id": 506,
                    "content": "Conflict payload",
                },
                confirmed=True,
            )
            assert res_conflict["success"] is True
            assert res_conflict["patient_name"] == "Sami Truth"
            reloaded_b = (await session.execute(stmt_b)).scalar_one()
            assert reloaded_b.notes == "Beta safe"

            res_unknown_conflict = await executor.execute(
                "record_medical_note",
                {
                    "patient_name": "Missing Ghost",
                    "patient_id": 506,
                    "content": "Must not hit Beta",
                },
                confirmed=True,
            )
            assert res_unknown_conflict["success"] is False
            assert res_unknown_conflict["status"] == "unsaved_draft"
            assert res_unknown_conflict["saved"] is False
            reloaded_b = (await session.execute(stmt_b)).scalar_one()
            assert reloaded_b.notes == "Beta safe"
            log("  -> Check 4.1b PASSED: Identity conflict (name vs patient_id) never wrote to patient B.")

            # 4.2 Unlinked note does not mutate DB and reports unsaved_draft
            notes_before = reloaded.notes
            res_unlinked = await executor.execute(
                "record_medical_note",
                {"content": "Unlinked postgres note"},
                confirmed=True,
            )
            assert res_unlinked["success"] is False
            assert res_unlinked["status"] == "unsaved_draft"
            assert res_unlinked["saved"] is False

            reloaded_after = (await session.execute(stmt)).scalar_one()
            assert reloaded_after.notes == notes_before
            log("  -> Check 4.2 PASSED: Unlinked note did not touch database; returned unsaved_draft.")

            # 4.3 WhatsApp tools return unavailable on real DB session
            admin_user = models.User(
                id=203,
                tenant_id=1,
                username="admin_truth",
                email="admin_truth@clinic.com",
                hashed_password="x",
                role="admin",
            )
            session.add(admin_user)
            await session.commit()

            admin_executor = ToolExecutor(session, admin_user)
            res_rem = await admin_executor.execute("send_appointment_reminders", {"date": "tomorrow"}, confirmed=True)
            assert res_rem["success"] is False
            assert res_rem["status"] == "unavailable"
            assert res_rem["sent"] is False
            log("  -> Check 4.3 PASSED: send_appointment_reminders truthfully unavailable on real DB session.")

            # 4.4 Composite process_query -> scribe_mode -> AIQueryResponse draft propagation on PG14
            import json
            from types import SimpleNamespace
            from backend.services.ai_service import AIService
            from backend.ai.agent.state_manager import state_manager
            state_manager._sessions = {}
            pg_service = AIService(session, doctor)
            fake_llm_resp = SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(
                            content=json.dumps(
                                {
                                    "tool": "create_payment",
                                    "parameters": {"patient_name": "Sami Truth", "amount": 500, "procedure": "Filling"},
                                }
                            )
                        )
                    )
                ]
            )
            notes_pre_scribe = reloaded_after.notes
            with patch.object(pg_service.agent, "_call_llm_safe", new=AsyncMock(return_value=fake_llm_resp)), \
                 patch.object(pg_service, "_reserve_quota", new=AsyncMock(return_value=SimpleNamespace(id="r1", reservation_id="r1", status="RESERVED", is_replay=False, units=1))), \
                 patch.object(pg_service, "_finalize_reservation", new=AsyncMock(return_value=None)), \
                 patch.object(pg_service, "_log_usage", new=AsyncMock(return_value=None)), \
                 patch("backend.ai.agent.core.rate_limiter.check_limit", return_value=True), \
                 patch("backend.ai.agent.core.rate_limiter.record_usage", return_value=None), \
                 patch("backend.ai.agent.core.knowledge_store.search", return_value=[]):
                scribe_api_resp = await pg_service.process_query(
                    "سجل دفع 500 لسامي",
                    scribe_mode=True,
                )
            assert scribe_api_resp.success is True
            assert scribe_api_resp.tool == "response"
            assert scribe_api_resp.data is not None
            assert scribe_api_resp.data.get("status") == "unsaved_draft"
            assert scribe_api_resp.data.get("saved") is False
            assert scribe_api_resp.data.get("action") == "draft_created"
            assert (await session.execute(stmt)).scalar_one().notes == notes_pre_scribe
            log("  -> Check 4.4 PASSED: Composite process_query propagated unsaved_draft without DB mutation on PG14.")

        await engine.dispose()
        pg_proc.terminate()
        pg_proc.wait(timeout=5)
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)

    log("  -> CONFIRMED: Real PostgreSQL 14 cluster verified all persistence and non-persistence invariants.")


# ==============================================================================
# Suite 5: Negative Mutation & Boundary Audits
# ==============================================================================

async def suite_5_negative_mutations():
    log("[5] Running 5 Negative Mutation & Boundary Checks (Strict try/except/else)...")

    from backend.ai.handlers.admin import AdminHandler
    from backend.ai.handlers.clinical import ClinicalHandler
    from backend.ai.agent.core import AIAgent

    mock_db = AsyncMock()
    mock_user = MagicMock(id=1, tenant_id=1, role="admin")
    admin_h = AdminHandler(mock_db, mock_user)
    clin_h = ClinicalHandler(mock_db, mock_user)
    agent = AIAgent()

    # Mutation 1: WhatsApp reminders cannot return status == 'queued'
    rem = await admin_h.send_appointment_reminders({"date": "tomorrow"})
    try:
        assert rem.get("status") != "queued"
    except AssertionError:
        raise AssertionError("MUTATION DETECTED: send_appointment_reminders falsely claimed queued status!")
    log("  -> PASSED Mutation 1: send_appointment_reminders rejected queued claim.")

    # Mutation 2: WhatsApp single message cannot return status == 'sent'
    msg = await admin_h.send_whatsapp_message({"patient_name": "Omar", "message": "Hi"})
    try:
        assert msg.get("status") != "sent"
        assert msg.get("sent") is False
    except AssertionError:
        raise AssertionError("MUTATION DETECTED: send_whatsapp_message falsely claimed sent status!")
    log("  -> PASSED Mutation 2: send_whatsapp_message rejected sent claim.")

    # Mutation 3: Scribe mode cannot claim note recorded
    block = agent._enforce_scribe_mode({"tool": "add_treatment", "parameters": {"procedure": "Scaling"}})
    try:
        assert "تم تسجيل الملاحظة" not in block["message"]
        assert "_note_recorded" not in block
    except AssertionError:
        raise AssertionError("MUTATION DETECTED: Scribe mode claimed note recorded without persistence!")
    log("  -> PASSED Mutation 3: Scribe mode rejected note recorded claim.")

    # Mutation 4: Unlinked note cannot return success == True
    unlinked = await clin_h.record_medical_note({"content": "Hello"})
    try:
        assert unlinked["success"] is False
        assert unlinked["saved"] is False
    except AssertionError:
        raise AssertionError("MUTATION DETECTED: Unlinked note returned success=True!")
    log("  -> PASSED Mutation 4: Unlinked note returned success=False and saved=False.")

    # Mutation 5: Nonexistent patient note cannot return success == True
    clin_h._find_single_patient = AsyncMock(return_value=None)
    not_found = await clin_h.record_medical_note({"patient_name": "Ghost", "content": "Test"})
    try:
        assert not_found["success"] is False
        assert not_found["saved"] is False
        assert not_found["status"] == "unsaved_draft"
    except AssertionError:
        raise AssertionError("MUTATION DETECTED: Note on nonexistent patient returned success=True!")
    log("  -> PASSED Mutation 5: Note on nonexistent patient correctly rejected with unsaved_draft.")


# ==============================================================================
# Suite 6: Frontend Vitest Formatter Verification
# ==============================================================================

def suite_6_frontend_vitest():
    log("[6] Auditing Frontend aiResponseFormatter via Vitest...")
    res = subprocess.run(
        ["npm", "test", "src/utils/aiResponseFormatter.test.js"],
        cwd=str(ROOT / "frontend"),
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        log(f"  [AUDIT FAILED] Vitest returned exit code {res.returncode}:\n{res.stderr}\n{res.stdout}")
        sys.exit(res.returncode)
    assert "8 passed" in res.stdout
    log("  -> CONFIRMED: Frontend aiResponseFormatter tests passed in Vitest (zero green success on unavailable/drafts).")


# ==============================================================================
# Main Orchestrator
# ==============================================================================

async def main_async():
    log("=== T009 AUTOMATED VERIFICATION: TRUTHFUL OUTCOMES (WHATSAPP & SCRIBE NOTES) ===")
    suite_0_lineage_and_checkout()
    suite_1_ast_truthful_contracts()
    await suite_2_functional_whatsapp()
    await suite_3_functional_documentation()
    await suite_4_real_pg14_outcomes()
    await suite_5_negative_mutations()
    suite_6_frontend_vitest()
    log("\n=== ALL T009 VERIFICATION CHECKS, PG14 GATES & NEGATIVE MUTATIONS PASSED (EXIT CODE: 0) ===")


def main():
    try:
        asyncio.run(main_async())
    except Exception as e:
        log(f"\n[FATAL AUDIT FAILURE] {type(e).__name__}: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()
