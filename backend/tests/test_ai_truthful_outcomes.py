"""
Regression tests for T009: Truthful outcomes for WhatsApp and Clinical Documentation.

Ensures no false 'sent', 'queued', or note-saved claims occur across:
1. Handlers (AdminHandler, ClinicalHandler)
2. Agent Core (_enforce_scribe_mode)
3. ToolExecutor (execution and confirmation)
4. AIService (direct analysis and confirmation resolution)
"""

import json
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, AsyncMock, patch
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from backend import models
from backend.ai.handlers.admin import AdminHandler
from backend.ai.handlers.clinical import ClinicalHandler
from backend.ai.agent.core import AIAgent
from backend.ai.agent.state_manager import state_manager
from backend.ai.executor import ToolExecutor
from backend.models.system import FeatureFlag
from backend.services.ai_service import AIService
from backend.services.clinical_service import ClinicalService
from backend.services.clinical_workspace_service import FEATURE_FLAG_CLINICAL_NATIVE_WRITES
from backend.schemas.ai_tools import ExternalIntegrationUnavailableOutput


class TestWhatsAppTruthfulOutcomes(unittest.IsolatedAsyncioTestCase):
    """WhatsApp tools must never claim 'sent' or 'queued' when no external integration exists."""

    async def asyncSetUp(self):
        import os
        os.environ.pop("AI_READ_ONLY", None)
        self.mock_db = MagicMock()
        self.mock_user = MagicMock()
        self.mock_user.id = 101
        self.mock_user.tenant_id = 1
        self.mock_user.role = "admin"
        self.mock_user.tenant.id = 1
        self.mock_user.tenant.subscription_plan.is_ai_enabled = True
        self.mock_user.tenant.subscription_plan.ai_daily_limit = 100

        self.handler = AdminHandler(self.mock_db, self.mock_user)
        self.executor = ToolExecutor(self.mock_db, self.mock_user)

    async def test_handler_send_appointment_reminders_not_queued(self):
        """send_appointment_reminders must return unavailable status, not queued."""
        result = await self.handler.send_appointment_reminders({"date": "tomorrow"})

        # Must NOT claim queued or successful dispatch
        self.assertNotEqual(result.get("status"), "queued")
        self.assertNotIn("✅ تم جدولة", result.get("message", ""))

        # Must report unavailable status and no messages sent
        self.assertEqual(result.get("status"), "unavailable")
        self.assertEqual(result.get("sent"), False)
        self.assertEqual(result.get("success"), False)
        self.assertEqual(result.get("error_code"), "unavailable_external_integration")
        self.assertEqual(result.get("integration_status"), "not_configured")

        # Must strictly validate against ExternalIntegrationUnavailableOutput schema
        validated = ExternalIntegrationUnavailableOutput(**result)
        self.assertEqual(validated.sent, False)
        self.assertEqual(validated.integration_status, "not_configured")

    async def test_handler_send_whatsapp_message_not_sent(self):
        """send_whatsapp_message must return unavailable status, not sent."""
        result = await self.handler.send_whatsapp_message(
            {"patient_name": "Tamer Hosny", "message": "Test Message"}
        )

        # Must NOT claim sent
        self.assertNotEqual(result.get("status"), "sent")
        self.assertNotIn("✅ تم إرسال", result.get("message", ""))

        # Must report unavailable status and no dispatch
        self.assertEqual(result.get("status"), "unavailable")
        self.assertEqual(result.get("sent"), False)
        self.assertEqual(result.get("success"), False)
        self.assertEqual(result.get("error_code"), "unavailable_external_integration")
        self.assertEqual(result.get("integration_status"), "not_configured")

        # Must validate against schema
        validated = ExternalIntegrationUnavailableOutput(**result)
        self.assertEqual(validated.sent, False)
        self.assertEqual(validated.integration_status, "not_configured")

    async def test_executor_whatsapp_reminders_truthful_failure(self):
        """ToolExecutor must report failure and unavailable status for reminders even when confirmed."""
        result = await self.executor.execute(
            "send_appointment_reminders",
            {"date": "tomorrow"},
            confirmed=True,
        )

        self.assertFalse(result.get("success"))
        self.assertNotEqual(result.get("status"), "queued")
        self.assertEqual(result.get("status"), "unavailable")
        self.assertEqual(result.get("sent"), False)
        self.assertEqual(result.get("error_code"), "unavailable_external_integration")

    async def test_executor_whatsapp_message_truthful_failure(self):
        """ToolExecutor must report failure and unavailable status for send_whatsapp_message even when confirmed."""
        result = await self.executor.execute(
            "send_whatsapp_message",
            {"patient_name": "Tamer Hosny", "message": "Test Message"},
            confirmed=True,
        )

        self.assertFalse(result.get("success"))
        self.assertNotEqual(result.get("status"), "sent")
        self.assertEqual(result.get("status"), "unavailable")
        self.assertEqual(result.get("sent"), False)
        self.assertEqual(result.get("error_code"), "unavailable_external_integration")

    async def test_aiservice_confirmation_path_whatsapp_unavailability(self):
        """Confirming WhatsApp actions in AIService must yield truthful unavailable failure."""
        state_manager._sessions = {}
        service = AIService(self.mock_db, self.mock_user)

        state_manager.update_session(
            1,
            101,
            {
                "pending_confirmation": {
                    "tool": "send_appointment_reminders",
                    "params": {"date": "tomorrow"},
                }
            },
        )

        response = await service._detect_confirmation("نعم", [])
        self.assertIsNotNone(response)
        self.assertFalse(response.success)
        self.assertEqual(response.error, "unavailable_external_integration")
        self.assertEqual(response.data.get("status"), "unavailable")
        self.assertEqual(response.data.get("sent"), False)


class TestDocumentationTruthfulOutcomes(unittest.IsolatedAsyncioTestCase):
    """Clinical documentation and scribe operations must never claim note recorded without DB persistence."""

    async def asyncSetUp(self):
        import os
        os.environ.pop("AI_READ_ONLY", None)
        self.mock_db = AsyncMock()
        self.mock_user = MagicMock()
        self.mock_user.id = 202
        self.mock_user.tenant_id = 1
        self.mock_user.role = "doctor"
        self.mock_user.tenant.id = 1
        self.mock_user.tenant.subscription_plan.is_ai_enabled = True
        self.mock_user.tenant.subscription_plan.ai_daily_limit = 100
        mock_exec_result = MagicMock()
        mock_exec_result.scalar_one_or_none.return_value = self.mock_user.tenant
        self.mock_db.execute.return_value = mock_exec_result

        self.handler = ClinicalHandler(self.mock_db, self.mock_user)
        self.executor = ToolExecutor(self.mock_db, self.mock_user)
        self.agent = AIAgent()

    def test_agent_scribe_mode_block_does_not_claim_note_recorded(self):
        """When scribe mode intercepts a write tool, it must not claim 'تم تسجيل الملاحظة'."""
        intercepted = self.agent._enforce_scribe_mode(
            {
                "tool": "create_payment",
                "parameters": {"patient_name": "Sami", "amount": 500, "procedure": "Filling"},
            }
        )

        self.assertIsNotNone(intercepted)
        # Must NOT claim that a note was recorded
        self.assertNotIn("تم تسجيل الملاحظة", intercepted.get("message", ""))
        self.assertNotIn("_note_recorded", intercepted)

        # Must explicitly communicate unsaved draft
        self.assertEqual(intercepted.get("action"), "draft_created")
        self.assertEqual(intercepted.get("status"), "unsaved_draft")
        self.assertEqual(intercepted.get("saved"), False)
        self.assertIn("مسودة غير محفوظة", intercepted.get("message", ""))

    async def test_handler_unlinked_note_does_not_claim_success_or_recorded(self):
        """record_medical_note without patient link must return unsaved draft failure."""
        result = await self.handler.record_medical_note(
            {"content": "General observation without patient"}
        )

        # Must NOT claim success or note_recorded
        self.assertFalse(result.get("success", False))
        self.assertNotEqual(result.get("action"), "note_recorded")
        self.assertNotEqual(result.get("status"), "saved")
        self.assertEqual(result.get("saved"), False)

        # Must clearly identify unsaved draft requiring patient
        self.assertEqual(result.get("status"), "unsaved_draft")
        self.assertEqual(result.get("error_code"), "patient_required")
        self.assertTrue(result.get("requires_patient"))
        self.assertIn("مسودة", result.get("message", ""))

    async def test_executor_unlinked_note_returns_truthful_unsaved_draft(self):
        """ToolExecutor must report failure and unsaved_draft status when no patient is linked."""
        with patch(
            "backend.services.feature_service.FeatureFlagService.is_feature_enabled",
            new_callable=AsyncMock,
            return_value=True,
        ):
            result = await self.executor.execute(
                "record_medical_note",
                {"content": "Observation without patient"},
                confirmed=True,
            )

        self.assertFalse(result.get("success"))
        self.assertNotEqual(result.get("action"), "note_recorded")
        self.assertEqual(result.get("status"), "unsaved_draft")
        self.assertEqual(result.get("saved"), False)
        self.assertEqual(result.get("error_code"), "patient_required")

    async def test_genuine_note_with_patient_persists_and_returns_saved(self):
        """When patient exists and is saved, record_medical_note must succeed and report saved."""
        mock_patient = MagicMock()
        mock_patient.name = "Farah Nabil"
        mock_patient.notes = ""

        # Mock finding patient
        self.handler._find_single_patient = AsyncMock(return_value=mock_patient)
        self.handler.clinical.record_medical_note = AsyncMock()

        result = await self.handler.record_medical_note(
            {"patient_name": "Farah Nabil", "content": "Teeth cleaning completed"}
        )

        # Genuine persistence must report saved and note_recorded
        self.assertTrue(result.get("success"))
        self.assertEqual(result.get("action"), "note_recorded")
        self.assertEqual(result.get("status"), "saved")
        self.assertEqual(result.get("saved"), True)
        self.assertIn("✅ تم تسجيل الملاحظة", result.get("message", ""))
        self.handler.clinical.record_medical_note.assert_called_once()

    async def test_real_db_save_by_name_and_id_name_conflict_never_writes_wrong_patient(self):
        """
        T009 Review Fix 1:
        - Genuine save via patient_name persists to target patient A.
        - Passing patient_name A + conflicting patient_id B must NOT write to patient B.
        - Passing missing/unknown patient_name + patient_id B must NOT write to patient B.
        """
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with engine.begin() as conn:
            await conn.run_sync(models.Base.metadata.create_all)

        SessionLocal = async_sessionmaker(engine, expire_on_commit=False)
        async with SessionLocal() as db:
            plan = models.SubscriptionPlan(
                id=1,
                name="Pro Plan",
                display_name_ar="Pro",
                is_ai_enabled=True,
                ai_daily_limit=100,
            )
            tenant = models.Tenant(id=1, name="Clinic A", plan_id=1)
            doctor = models.User(
                id=202,
                tenant_id=1,
                username="dr_t009",
                email="dr_t009@clinic.com",
                hashed_password="x",
                role="doctor",
                full_name="Dr T009",
                patient_visibility_mode="all_assigned",
            )
            flag = FeatureFlag(key=FEATURE_FLAG_CLINICAL_NATIVE_WRITES, is_global_enabled=True)
            patient_a = models.Patient(
                id=501,
                tenant_id=1,
                name="Patient Alpha",
                phone="01010000001",
                assigned_doctor_id=202,
                notes="Alpha initial",
            )
            patient_b = models.Patient(
                id=502,
                tenant_id=1,
                name="Patient Beta",
                phone="01010000002",
                assigned_doctor_id=202,
                notes="Beta initial",
            )
            db.add_all([plan, tenant, doctor, flag, patient_a, patient_b])
            await db.commit()

            executor = ToolExecutor(db, doctor)

            # 1. Genuine save using canonical patient_name contract
            res_save = await executor.execute(
                "record_medical_note",
                {"patient_name": "Patient Alpha", "content": "Note for Alpha only"},
                confirmed=True,
            )
            self.assertTrue(res_save.get("success"))
            self.assertEqual(res_save.get("action"), "note_recorded")
            self.assertEqual(res_save.get("status"), "saved")
            self.assertEqual(res_save.get("saved"), True)

            reloaded_a = (await db.execute(select(models.Patient).where(models.Patient.id == 501))).scalar_one()
            reloaded_b = (await db.execute(select(models.Patient).where(models.Patient.id == 502))).scalar_one()
            self.assertIn("Note for Alpha only", reloaded_a.notes)
            self.assertEqual(reloaded_b.notes, "Beta initial")

            # 2. Identity conflict: patient_name=Alpha + patient_id=Beta -> MUST NOT write to Beta
            res_conflict = await executor.execute(
                "record_medical_note",
                {
                    "patient_name": "Patient Alpha",
                    "patient_id": 502,
                    "content": "Conflict note must never touch Beta",
                },
                confirmed=True,
            )
            self.assertTrue(res_conflict.get("success"))
            self.assertEqual(res_conflict.get("patient_name"), "Patient Alpha")
            reloaded_b = (await db.execute(select(models.Patient).where(models.Patient.id == 502))).scalar_one()
            self.assertEqual(reloaded_b.notes, "Beta initial")

            # 3. Unknown patient_name + valid patient_id=Beta -> MUST NOT fall back to patient_id write
            res_unknown = await executor.execute(
                "record_medical_note",
                {
                    "patient_name": "Nonexistent Ghost",
                    "patient_id": 502,
                    "content": "Unknown name must not fall back to patient_id",
                },
                confirmed=True,
            )
            self.assertFalse(res_unknown.get("success"))
            self.assertEqual(res_unknown.get("status"), "unsaved_draft")
            self.assertEqual(res_unknown.get("saved"), False)
            reloaded_b = (await db.execute(select(models.Patient).where(models.Patient.id == 502))).scalar_one()
            self.assertEqual(reloaded_b.notes, "Beta initial")

        await engine.dispose()

    async def test_composite_process_query_scribe_draft_propagates_without_handler_save(self):
        """
        T009 Review Fix 2:
        Composite flow: AIService.process_query(..., scribe_mode=True) -> AIAgent.process
        -> _enforce_scribe_mode -> AIQueryResponse preserves status='unsaved_draft', saved=False,
        action='draft_created' without invoking ToolExecutor.execute or ClinicalService.record_medical_note,
        while preserving normal conversational responses and blocking forged LLM write claims.
        """
        state_manager._sessions = {}
        service = AIService(self.mock_db, self.mock_user)

        async def fake_ensure_tenant():
            return None

        async def fake_reserve_quota(**kwargs):
            return SimpleNamespace(
                id="res_1",
                reservation_id="res_1",
                status="RESERVED",
                is_replay=False,
                units=1,
            )

        async def fake_finalize(*args, **kwargs):
            return None

        async def fake_log_usage(*args, **kwargs):
            return None

        def make_llm_choice(payload: dict):
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(payload, ensure_ascii=False)))]
            )

        with patch.object(service, "_ensure_tenant_and_plan", side_effect=fake_ensure_tenant), \
             patch.object(service, "_check_subscription_quota", return_value=None), \
             patch.object(service, "_reserve_quota", side_effect=fake_reserve_quota), \
             patch.object(service, "_finalize_reservation", side_effect=fake_finalize), \
             patch.object(service, "_log_usage", side_effect=fake_log_usage), \
             patch("backend.ai.agent.core.rate_limiter.check_limit", return_value=True), \
             patch("backend.ai.agent.core.rate_limiter.record_usage", return_value=None), \
             patch("backend.ai.agent.core.knowledge_store.search", return_value=[]), \
             patch.object(
                 service.executor,
                 "execute",
                 new_callable=AsyncMock,
             ) as mock_exec, \
             patch.object(
                 ClinicalService,
                 "record_medical_note",
                 new_callable=AsyncMock,
             ) as mock_clinical_save:

            # Case 1: Scribe mode intercepts write tool -> propagates unsaved_draft without calling executor/save
            with patch.object(
                service.agent,
                "_call_llm_safe",
                new=AsyncMock(
                    return_value=make_llm_choice(
                        {
                            "tool": "create_payment",
                            "parameters": {"patient_name": "Sami", "amount": 500, "procedure": "Filling"},
                        }
                    )
                ),
            ):
                scribe_resp = await service.process_query(
                    "دفع 500 جنيه لحشو سامي",
                    scribe_mode=True,
                )

            mock_exec.assert_not_called()
            mock_clinical_save.assert_not_called()
            self.assertTrue(scribe_resp.success)
            self.assertEqual(scribe_resp.tool, "response")
            self.assertEqual(scribe_resp.risk_level, "SAFE")
            self.assertIsNotNone(scribe_resp.data)
            self.assertEqual(scribe_resp.data.get("status"), "unsaved_draft")
            self.assertEqual(scribe_resp.data.get("saved"), False)
            self.assertEqual(scribe_resp.data.get("action"), "draft_created")
            self.assertEqual(scribe_resp.data.get("scribe_blocked"), True)
            self.assertNotIn("تم تسجيل الملاحظة", scribe_resp.message)
            self.assertIn("مسودة غير محفوظة", scribe_resp.message)

            # Case 2: Normal conversational response stays clean (success=True, tool='response', data=None)
            with patch.object(
                service.agent,
                "_call_llm_safe",
                new=AsyncMock(
                    return_value=make_llm_choice(
                        {"tool": "response", "message": "أهلاً بك يا دكتور، تحت أمرك."}
                    )
                ),
            ):
                normal_resp = await service.process_query("ازيك يا مساعد", scribe_mode=False)

            mock_exec.assert_not_called()
            mock_clinical_save.assert_not_called()
            self.assertTrue(normal_resp.success)
            self.assertEqual(normal_resp.tool, "response")
            self.assertEqual(normal_resp.risk_level, "SAFE")
            self.assertIsNone(normal_resp.data)

            # Case 3: LLM attempts to spoof saved/scribe metadata inside response JSON -> stripped
            with patch.object(
                service.agent,
                "_call_llm_safe",
                new=AsyncMock(
                    return_value=make_llm_choice(
                        {
                            "tool": "response",
                            "message": "تم حفظ كل شيء",
                            "saved": True,
                            "status": "saved",
                            "_scribe_blocked": True,
                        }
                    )
                ),
            ):
                spoof_resp = await service.process_query("جرب تزور", scribe_mode=False)

            self.assertIsNone(spoof_resp.data)
