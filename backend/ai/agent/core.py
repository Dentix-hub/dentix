"""
AI Agent Core
Orchestration layer for LLM interaction.
"""

from typing import Dict, List, Optional, Any
import inspect
import json
import logging
from .limiter import rate_limiter
from .prompt import build_system_prompt
from .router import SmartModelRouter
from ...rag.store import knowledge_store
from ..config import get_fast_model
from ..provider_gateway import (
    ProviderDispatchError,
    ProviderGatewayDeniedError,
    ProviderGatewayError,
    ProviderOutcome,
    ProviderRequest,
    ProviderResult,
    _extract_usage,
    get_provider_gateway,
)
from .circuit_breaker import ai_circuit_breaker
from backend.ai.privacy.scrubber import scrubber
from backend.services.ai_egress_policy import AIEgressDenied

# Logger Setup
logger = logging.getLogger(__name__)


# Exact, read-only shortcuts from ai_chat.quick_queries. Free-form requests
# still go through the provider. The service authorizes and executes both.
_QUICK_READS = {
    "مين عليه فلوس": "get_patients_with_balance",
    "who owes money": "get_patients_with_balance",
    "مين حاجز النهاردة": "get_appointments",
    "who is booked today": "get_appointments",
    "الموظفين": "get_users_list",
    "list employees": "get_users_list",
    "معلومات العيادة": "get_clinic_info",
    "clinic info": "get_clinic_info",
}


class AIAgent:
    def __init__(self):
        # Transport is exclusively managed fail-closed by ProviderGateway.
        self.mock_mode = False
        self.client = None
        self.gateway = get_provider_gateway()
        self.last_provider_result: Optional[ProviderResult] = None
        self.model = get_fast_model()

    async def _call_llm_safe(
        self,
        model: str,
        messages: List[Dict],
        *,
        tenant_id: int | None = None,
        user_id: int | None = None,
        ai_reservation_id: Optional[str] = None,
        client_request_id: Optional[str] = None,
        conversation_id: Optional[str] = None,
        app_bind: Any = None,
        system_bind: Any = None,
        known_pii: Optional[List[str]] = None,
        scope: str = "chat",
    ) -> Any:
        # Wrapper for circuit breaker; mock_mode only applies if explicitly enabled.
        if self.mock_mode:
            logger.info("MOCK MODE: Returning simulated AI response.")
            return self._generate_mock_response(messages)

        self.last_provider_result = None
        expect_json = scope in {"chat", "scribe"}
        raw_timeout = getattr(self.gateway, "default_timeout_seconds", None)
        timeout_kw = (
            {"timeout_seconds": float(raw_timeout)}
            if isinstance(raw_timeout, (int, float)) and not isinstance(raw_timeout, bool)
            else {}
        )
        request = ProviderRequest(
            messages=messages,
            model=model,
            scope=scope,
            tenant_id=tenant_id,
            user_id=user_id,
            ai_reservation_id=ai_reservation_id,
            client_request_id=client_request_id,
            conversation_id=conversation_id,
            app_bind=app_bind,
            system_bind=system_bind,
            known_pii=known_pii,
            temperature=0.0,
            response_format={"type": "json_object"} if expect_json else None,
            expect_json=expect_json,
            **timeout_kw,
        )
        try:
            result = await self.gateway.invoke_async(
                request, transport_client=self.client
            )
        except ProviderGatewayError as exc:
            self.last_provider_result = exc.result
            raise
        self.last_provider_result = result
        return result.raw_response

    def _generate_mock_response(self, messages: List[Dict]) -> Any:
        """Generate a convincing mock response for UI testing"""
        # Simple mock structure to satisfy the parser
        mock_content = json.dumps(
            {
                "tool": "response",
                "message": "⚠️ **وضع المحاكاة (Demo Mode)**\n\nلم يتم العثور على مفتاح API، لذلك أنا أرد عليك برسالة تجريبية.\n\nلتفعيل الذكاء الاصطناعي الحقيقي، يرجى إضافة variable اسمه `GROQ_API_KEY` في ملف `.env`.\n\nبياناتك المالية تبدو جيدة، ولكن لا يمكنني تحليلها بدقة بدون الاتصال بالمخ.",
            }
        )

        # Mock object mimicking OpenAI/Groq response object
        class MockMessage:
            content = mock_content

        class MockChoice:
            message = MockMessage()

        class MockResponse:
            choices = [MockChoice()]

        return MockResponse()

    async def process(
        self,
        user_input: str,
        history: Optional[List[Dict[str, str]]] = None,
        last_entity: Optional[str] = None,
        tenant_id: int = 1,
        user_id: int = 1,
        scribe_mode: bool = False,
        authoritative_patient: Optional[Any] = None,
        ai_reservation_id: Optional[str] = None,
        client_request_id: Optional[str] = None,
        conversation_id: Optional[str] = None,
        app_bind: Any = None,
        system_bind: Any = None,
    ) -> Dict[str, Any]:
        """
        Process natural language input and return structured command.
        """
        # Reset per-call provider telemetry so singleton never leaks prior request state
        self.last_provider_result = None
        # Session State: only fall back to session.active_patient_name when the caller
        # did not already supply an authoritative ContextResolver binding.
        from .state_manager import state_manager

        if authoritative_patient is not None:
            last_entity = getattr(authoritative_patient, "patient_name", None)
        else:
            session = state_manager.get_session(tenant_id, user_id)
            if session.active_patient_name:
                last_entity = session.active_patient_name
        # 0. Pre-processing Intent Detection (Bypass LLM for clear intents)
        try:
            from .intent_detector import get_intent_detector

            detector = get_intent_detector()
            detected = detector.detect(user_input)
            logger.info("Intent detection completed: skip_llm=%s", bool(detected and detected.skip_llm))

            if detected and detected.skip_llm:
                return {**self._handle_detected_intent(detected, user_input), "_provider_dispatched": False}
        except Exception as e:
            logger.error("Intent detection failed (%s)", type(e).__name__)

        # 0.5 Rate Limiting check
        if not rate_limiter.check_limit(tenant_id):
            return {
                "tool": "response",
                "message": "عذراً، لقد تجاوزت حد الاستخدام اليومي المسموح به للعيادة.",
                "error": "quota_exceeded",
                "_provider_dispatched": False,
            }

        # Record attempt
        rate_limiter.record_usage(tenant_id)

        # 1. Pre-sanitize user_input & history before RAG/LLM so client roles/injections fail closed
        from backend.ai.errors import AIValidationError
        from backend.ai.privacy.context_resolver import ContextResolver
        from backend.ai.privacy.scrubber import RequestScrubber

        pre_scrubber = RequestScrubber(tenant_id=tenant_id, user_id=user_id)
        safe_query_for_rag = pre_scrubber.scrub(user_input)

        # 1. RAG Search (Using Safe Input)
        rag_results = None
        if tenant_id:
            try:
                rag_results = knowledge_store.search(
                    safe_query_for_rag, tenant_id=tenant_id, n_results=2
                )
            except Exception as e:
                logger.error("RAG Search failed (%s)", type(e).__name__)
        else:
            logger.warning("RAG Search skipped: No tenant_id provided.")

        try:
            sanitized_ctx = ContextResolver.sanitize_all_sources(
                user_input=user_input,
                history=history,
                rag_results=rag_results,
                last_entity=last_entity,
                tenant_id=tenant_id,
                user_id=user_id,
                patient_resolution=authoritative_patient,
            )
        except AIValidationError as exc:
            logger.warning("Context sanitization blocked request: %s", exc.code)
            return {
                "tool": "response",
                "message": exc.message,
                "error": exc.code,
                "_provider_dispatched": False,
            }

        safe_input = sanitized_ctx.user_input
        rag_context = sanitized_ctx.rag_context

        if not scribe_mode and safe_input == user_input and not last_entity:
            tool = _QUICK_READS.get(safe_input.strip().casefold())
            if tool:
                result = {
                    "tool": tool,
                    "parameters": {"date": "today"} if tool == "get_appointments" else {},
                    "_provider_dispatched": False,
                    "provider_outcome": ProviderOutcome.NOT_DISPATCHED.value,
                }
                self._validate_tool_call(result)
                return result

        # 2. Select Model (Using Safe Input)
        model_name = SmartModelRouter.select_model(safe_input)

        # 3. Build System Prompt (with masked entity alias, never raw patient name)
        system_prompt = build_system_prompt(
            sanitized_ctx.system_entity_alias, rag_context, scribe_mode=scribe_mode
        )

        # 4. Construct Messages (history already validated & scrubbed; only user/assistant roles)
        messages = [{"role": "system", "content": system_prompt}]
        messages.extend(sanitized_ctx.history)
        messages.append({"role": "user", "content": safe_input})

        # 5. Call LLM with Retry & Circuit Breaker
        try:
            call_kwargs: Dict[str, Any] = {
                "tenant_id": tenant_id,
                "known_pii": sanitized_ctx.known_pii,
            }
            try:
                sig = inspect.signature(self._call_llm_safe)
                for opt_k, opt_v in (
                    ("user_id", user_id),
                    ("ai_reservation_id", ai_reservation_id),
                    ("client_request_id", client_request_id),
                    ("conversation_id", conversation_id),
                    ("app_bind", app_bind),
                    ("system_bind", system_bind),
                ):
                    if opt_k in sig.parameters and opt_v is not None:
                        call_kwargs[opt_k] = opt_v
            except (TypeError, ValueError):
                pass
            response = await self._call_llm_safe(
                model_name,
                messages,
                **call_kwargs,
            )
            ai_circuit_breaker.record_success()

            provider_res = self.last_provider_result
            if provider_res is not None:
                usage_obj = provider_res.usage
                resolved_model = provider_res.model or model_name
                attempt_count = provider_res.attempt_count
                retry_count = provider_res.retry_count
                dispatched_val = bool(provider_res.dispatched)
            else:
                usage_obj = _extract_usage(response)
                resolved_model = model_name if not self.mock_mode else None
                attempt_count = 1 if not self.mock_mode else 0
                retry_count = 0
                dispatched_val = not self.mock_mode

            usage_meta: Dict[str, Any] = {
                "prompt_tokens": usage_obj.prompt_tokens if usage_obj is not None else None,
                "completion_tokens": usage_obj.completion_tokens if usage_obj is not None else None,
                "total_tokens": usage_obj.total_tokens if usage_obj is not None else None,
                "attempt_count": attempt_count,
                "retry_count": retry_count,
            }

            content = response.choices[0].message.content

            # --- PII RESTORATION (request-, user-, and tenant-scoped only) ---
            content_restored = sanitized_ctx.request_scrubber.restore(
                content, tenant_id=tenant_id, user_id=user_id
            )

            result = self._parse_response(content_restored)
            # Strip server-reserved scribe/draft/trust keys so freeform LLM JSON cannot spoof write, draft, or source state
            for reserved_key in (
                "_scribe_blocked",
                "_original_tool",
                "_draft_note",
                "_provider_dispatched",
                "_provider_failed",
                "_provider_confirmed_failure",
                "_output_invalid",
                "provider_outcome",
                "source_refs",
                "approved",
                "saved",
                "status",
                "action",
                "draft_id",
                "action_id",
                "confirmed",
                "required_confirmation",
                "pending_tool",
                "_model_used",
                "_usage",
                "_provider_attempts",
                "_provider_retries",
            ):
                result.pop(reserved_key, None)
            result["_provider_dispatched"] = dispatched_val
            result["provider_outcome"] = (
                ProviderOutcome.SUCCEEDED.value
                if dispatched_val
                else ProviderOutcome.NOT_DISPATCHED.value
            )
            result["_model_used"] = resolved_model if dispatched_val else None
            result["usage"] = usage_meta
            result["_provider_attempts"] = attempt_count
            result["_provider_retries"] = retry_count

            # Validate conversational/generic output shape before accepting result
            parsed_tool = result.get("tool")
            if parsed_tool is None or parsed_tool in {"response", "greeting"}:
                msg_val = result.get("message")
                if not isinstance(msg_val, str) or not msg_val.strip():
                    return {
                        "tool": "response",
                        "message": "تعذر التحقق من صحة رد المساعد الذكي.",
                        "error": "invalid_provider_output",
                        "_provider_dispatched": dispatched_val,
                        "_output_invalid": True,
                        "provider_outcome": result["provider_outcome"],
                        "_model_used": result["_model_used"],
                        "usage": usage_meta,
                    }

            # 6. SECURITY: Scribe Mode Enforcement (Block Catalog Write Operations Only)
            if scribe_mode and "tool" in result and result["tool"] != "response":
                blocked_result = self._enforce_scribe_mode(result)
                if blocked_result:
                    blocked_result.setdefault("_provider_dispatched", dispatched_val)
                    blocked_result.setdefault("provider_outcome", result["provider_outcome"])
                    blocked_result.setdefault("_model_used", result["_model_used"])
                    blocked_result.setdefault("usage", usage_meta)
                    return blocked_result

            # 7. SECURITY: Validate Parameters against authoritative ToolCatalog
            if "tool" in result and result["tool"] != "response":
                try:
                    self._validate_tool_call(result)
                except Exception as ve:
                    # Do not log untrusted raw model tool strings
                    logger.warning("Validation Error (%s)", type(ve).__name__)
                    return {
                        "tool": "response",
                        "message": f"عذراً، البيانات غير مكتملة أو غير صحيحة لتنفيذ الأمر.\nالدليل: {str(ve)}",
                        "error": "validation_error",
                        "_provider_dispatched": dispatched_val,
                        "_output_invalid": True,
                        "provider_outcome": result["provider_outcome"],
                        "_model_used": result["_model_used"],
                        "usage": usage_meta,
                    }

            result["_model_used"] = resolved_model if dispatched_val else None

            # --- SESSION STATE UPDATE ---
            # Only cache active_patient_name when caller did not supply an unresolved ContextResolver binding.
            can_cache_active_patient = (
                authoritative_patient is None
                or getattr(authoritative_patient, "status", None) == "resolved"
            )
            if (
                can_cache_active_patient
                and "parameters" in result
                and "patient_name" in result["parameters"]
            ):
                p_name = result["parameters"]["patient_name"]
                if p_name:
                    from backend.ai.tools.registry import tool_registry

                    raw_intent = result.get("tool")
                    safe_intent = (
                        raw_intent
                        if raw_intent in {"response", "greeting"}
                        else (
                            tool_registry.resolve_canonical_name(raw_intent)
                            if isinstance(raw_intent, str) and tool_registry.get_definition(raw_intent) is not None
                            else "unrecognized_tool"
                        )
                    )
                    state_manager.update_session(
                        tenant_id,
                        user_id,
                        {
                            "active_patient_name": p_name,
                            "last_intent": safe_intent,
                        },
                    )

            return result

        except AIEgressDenied as exc:
            logger.info("External AI request rejected before dispatch", extra={"tenant_id": tenant_id})
            return {
                "tool": "response",
                "message": str(exc),
                "error": "ai_egress_denied",
                "_provider_dispatched": False,
            }
        except ProviderGatewayDeniedError as exc:
            logger.info(
                "External AI request denied pre-dispatch by ProviderGateway",
                extra={"tenant_id": tenant_id, "error_code": exc.result.error_code},
            )
            return {
                "tool": "response",
                "message": exc.result.error_message or "تعذر إرسال الطلب إلى مزود الذكاء الاصطناعي.",
                "error": exc.result.error_code or "provider_denied",
                "provider_outcome": exc.result.outcome.value,
                "_proven_not_executed": bool(exc.result.proven_not_executed),
                "_provider_dispatched": False,
                "_model_used": None,
                "usage": {
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "total_tokens": 0,
                    "attempt_count": exc.result.attempt_count,
                    "retry_count": exc.result.retry_count,
                },
            }
        except ProviderDispatchError as exc:
            logger.error(
                "Provider dispatch error (%s / status=%s): %s",
                exc.result.outcome.value,
                exc.result.status_code,
                exc.result.error_code,
            )
            if exc.result.status_code == 429 or exc.result.error_code == "rate_limited":
                msg = "الخادم مشغول حالياً، يرجى المحاولة لاحقاً."
            else:
                from backend.ai.utils.error_explainer import error_explainer

                msg = error_explainer.explain(exc.result.error_code or "provider_dispatch_error")
            is_confirmed_failure = exc.result.outcome == ProviderOutcome.CONFIRMED_FAILURE
            p_usage = exc.result.usage
            dispatched_flag = bool(exc.result.dispatched)
            return {
                "tool": "response",
                "message": msg,
                "error": exc.result.error_code or "provider_dispatch_error",
                "provider_outcome": exc.result.outcome.value,
                "status_code": exc.result.status_code,
                "is_soft_error": True,
                "_provider_failed": True,
                "_provider_confirmed_failure": is_confirmed_failure,
                "_provider_dispatched": dispatched_flag,
                "_model_used": (exc.result.model or model_name) if dispatched_flag else None,
                "usage": {
                    "prompt_tokens": (
                        p_usage.prompt_tokens
                        if p_usage is not None
                        else (0 if not dispatched_flag else None)
                    ),
                    "completion_tokens": (
                        p_usage.completion_tokens
                        if p_usage is not None
                        else (0 if not dispatched_flag else None)
                    ),
                    "total_tokens": (
                        p_usage.total_tokens
                        if p_usage is not None
                        else (0 if not dispatched_flag else None)
                    ),
                    "attempt_count": exc.result.attempt_count,
                    "retry_count": exc.result.retry_count,
                },
            }
        except Exception as e:
            logger.error("AI Failed (%s)", type(e).__name__)

            if getattr(e, "status_code", None) == 429:
                msg = "الخادم مشغول حالياً، يرجى المحاولة لاحقاً."
            else:
                from backend.ai.utils.error_explainer import error_explainer

                msg = error_explainer.explain("provider_transport_unknown")

            # Graceful Error Object (never exposes uncontrolled exception strings)
            return {
                "tool": "response",
                "message": msg,
                "error": "provider_transport_unknown",
                "provider_outcome": ProviderOutcome.MAYBE_DISPATCHED.value,
                "is_soft_error": True,
                "_provider_failed": True,
                "_provider_confirmed_failure": False,
                "_provider_dispatched": True,
                "_model_used": model_name,
                "usage": {
                    "prompt_tokens": None,
                    "completion_tokens": None,
                    "total_tokens": None,
                    "attempt_count": 1,
                    "retry_count": 0,
                },
            }

    def _enforce_scribe_mode(self, result: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """
        Enforce scribe mode restrictions.
        In scribe mode, only catalog-validated read operations and note recording are allowed.
        Catalog write operations (treatments, payments, appointments) are BLOCKED;
        unrecognized model tool names fall through to ToolCatalog validation.
        """
        from backend.ai.tools.registry import tool_registry

        SCRIBE_ALLOWED_TOOLS = {
            "record_medical_note",
            "response",
            "greeting",
            "get_patient_file",
            "get_financial_record",
            "get_appointments",
            "get_dashboard_stats",
            "get_procedure_price",
            "search_patients",
        }

        tool_name = result.get("tool")
        if not isinstance(tool_name, str) or tool_name in SCRIBE_ALLOWED_TOOLS:
            return None

        defn = tool_registry.get_definition(tool_name)
        canonical_tool = defn.canonical_name if defn is not None else "unrecognized_tool"
        if canonical_tool in SCRIBE_ALLOWED_TOOLS:
            return None

        logger.warning(
            "Scribe Mode: Blocked tool '%s' - returning note recording suggestion",
            canonical_tool,
        )

        # Extract useful info for a note
        params = result.get("parameters", {})
        if not isinstance(params, dict):
            params = {}
        procedure = params.get("procedure", params.get("procedure_name", ""))
        cost = params.get("cost", "")
        paid = params.get("paid_amount", params.get("amount", ""))

        # Build a note summary
        note_parts = []
        if procedure:
            note_parts.append(f"الإجراء: {procedure}")
        if cost:
            note_parts.append(f"التكلفة: {cost}")
        if paid:
            note_parts.append(f"المدفوع: {paid}")

        note_text = " | ".join(note_parts) if note_parts else "ملاحظة طبية"

        return {
            "tool": "response",
            "message": (
                f"📝 **وضع التوثيق (مسودة غير محفوظة):**\n{note_text}\n\n"
                "⚠️ هذه مسودة مقترحة فقط ولم يتم حفظها في ملف المريض. "
                "لتنفيذ الإجراء أو حفظه في السجل، اخرج من وضع التوثيق أولاً."
            ),
            "action": "draft_created",
            "status": "unsaved_draft",
            "saved": False,
            "_scribe_blocked": True,
            "_original_tool": canonical_tool,
            "_draft_note": note_text,
        }

    def _validate_tool_call(self, result: Dict[str, Any]):
        """Validate tool parameters directly against the unified ToolCatalog Pydantic contract."""
        from backend.ai.tools.registry import tool_registry
        from pydantic import ValidationError

        tool_name = result.get("tool")
        params = result.get("parameters", {})

        defn = tool_registry.get_definition(tool_name) if isinstance(tool_name, str) and tool_name else None
        if not tool_name or defn is None:
            raise ValueError("Unknown or untyped tool is not registered in ToolCatalog.")

        schema_model = defn.input_schema
        try:
            # Validate and potentially coerce types without leaving Decimal in JSON params
            validated = schema_model(**params)
            # Update params with JSON-safe validated values
            result["parameters"] = validated.model_dump(mode="json")
        except ValidationError as e:
            # Format friendly error message
            errors = []
            for err in e.errors():
                field = err["loc"][0]
                msg = err["msg"]
                errors.append(f"{field}: {msg}")
            raise ValueError(" / ".join(errors))

    def _parse_response(self, response_text: str) -> Dict[str, Any]:
        """Parse and sanitize JSON response."""
        try:
            # Clean potential markdown wrapping
            cleaned_text = (
                response_text.replace("```json", "").replace("```", "").strip()
            )
            data = json.loads(cleaned_text)

            # Normalize structure
            if "tool" not in data and "response" in data:
                # Legacy format handling
                return {"tool": "response", "message": str(data)}

            return data

        except json.JSONDecodeError:
            # Fallback for plain text responses
            return {"tool": "response", "message": response_text}

    def _handle_detected_intent(self, detected, original_input: str) -> Dict[str, Any]:
        """
        Handle intents detected by the pre-processor (bypassing LLM).
        """

        if detected.intent == "patient_registration":
            data = dict(detected.extracted_data or {})
            name = data.get("patient_name")
            phone = data.get("phone")
            age = data.get("age")
            warnings = list(getattr(detected, "warnings", None) or [])

            # Check what's missing
            missing = []
            if not name:
                missing.append("الاسم")
            if not phone:
                missing.append("رقم التليفون")
            if age is None and not data.get("date_of_birth"):
                missing.append("السن")

            if missing or warnings:
                first_missing = missing[0] if missing else "البيانات"
                if "inconsistent_age_and_dob" in warnings:
                    msg = "يوجد تعارض بين السن وتاريخ الميلاد المذكورين. يرجى تحديد السن الصحيح أو تاريخ الميلاد الكامل (YYYY-MM-DD)."
                elif "ambiguous_age_or_dob" in warnings:
                    msg = "يرجى تحديد السن بالسنوات أو تاريخ الميلاد الكامل (YYYY-MM-DD) بدقة لإكمال تسجيل المريض."
                elif first_missing == "الاسم":
                    msg = "تمام 👍 إيه اسم المريض الثلاثي؟"
                elif first_missing == "رقم التليفون":
                    msg = f"تمام، {name}. رقم التليفون إيه؟"
                elif first_missing == "السن":
                    msg = f"تمام، {name}. عمره/عمرها كام سنة (أو تاريخ الميلاد YYYY-MM-DD)؟"
                else:
                    msg = f"محتاج {first_missing} علشان أكمل التسجيل."

                return {
                    "tool": "response",
                    "message": msg,
                    "_intent": "patient_registration",
                    "_collected": data,
                    "_missing_fields": list(getattr(detected, "missing_fields", None) or []),
                    "_warnings": warnings,
                }

            params: Dict[str, Any] = {
                "patient_name": name,
                "phone": phone,
                "age": age,
            }
            for opt_key in (
                "date_of_birth",
                "gender",
                "email",
                "address",
                "chief_complaint",
                "medical_history",
                "notes",
                "assigned_doctor_id",
                "default_price_list_id",
            ):
                if data.get(opt_key) is not None:
                    params[opt_key] = data[opt_key]

            if detected.confidence >= 0.85:
                return {
                    "tool": "create_patient",
                    "parameters": params,
                    "_intent": "patient_registration_auto",
                    "_collected": data,
                }

            summary = "✅ البيانات:\n"
            summary += f"• الاسم: {name}\n"
            summary += f"• السن: {age}\n"
            summary += f"• التليفون: {phone}\n\n"
            summary += "أحفظ الملف بالبيانات دي؟"

            return {
                "tool": "response",
                "message": summary,
                "_intent": "patient_registration_confirm",
                "_collected": data,
            }

        # Unknown intent (shouldn't happen)
        return {"tool": "response", "message": "من فضلك وضّح طلبك."}

    def build_system_prompt(
        self, last_entity: Optional[str] = None, rag_context: Optional[str] = None
    ) -> str:
        """Wrapper to build system prompt using the standalone function."""
        return build_system_prompt(last_entity, rag_context)


# Singleton accessor
_agent_instance = None


def get_agent():
    global _agent_instance
    if _agent_instance is None:
        _agent_instance = AIAgent()
    return _agent_instance
