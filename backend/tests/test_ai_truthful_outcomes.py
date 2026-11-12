"""
Regression tests for T009: Truthful outcomes for WhatsApp and Clinical Documentation.

Ensures no false 'sent', 'queued', or note-saved claims occur across:
1. Handlers (AdminHandler, ClinicalHandler)
2. Agent Core (_enforce_scribe_mode)
3. ToolExecutor (execution and confirmation)
4. AIService (direct analysis and confirmation resolution)
"""

import unittest
from unittest.mock import MagicMock, AsyncMock, patch
import pytest

from backend.ai.handlers.admin import AdminHandler
from backend.ai.handlers.clinical import ClinicalHandler
from backend.ai.agent.core import AIAgent
from backend.ai.agent.state_manager import state_manager
from backend.ai.executor import ToolExecutor
from backend.services.ai_service import AIService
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
