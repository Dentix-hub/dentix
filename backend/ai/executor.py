"""Tool Executor.

Executes AI tool commands against the database and enforces the same RBAC
boundaries, commercial capabilities, rollout gates, and visibility via the single
unified ToolCatalog (T007, T008).
"""

from sqlalchemy import or_, select
from sqlalchemy.orm import selectinload
from sqlalchemy.ext.asyncio import AsyncSession
from typing import Dict, Any, Optional, Callable
import logging
import traceback

from backend import models
from backend.ai.errors import AIException
from backend.ai.tools.base import ToolDefinition
from backend.ai.tools.definitions import (
    APPROVED_CATALOG_TOOL_NAMES,
    TOOL_CATALOG_BY_NAME,
)
from backend.ai.tools.registry import tool_registry
from backend.core.permissions import Role, Permission, has_permission
from backend.core.commercial_registry import CapabilityKey, OperationClass
from backend.services.commercial_decision import CommercialDecisionEngine, CommercialReasonCode

from ..ai.handlers.patient import PatientHandler
from ..ai.handlers.appointment import AppointmentHandler
from ..ai.handlers.finance import FinanceHandler
from ..ai.handlers.clinical import ClinicalHandler
from ..ai.handlers.admin import AdminHandler

logger = logging.getLogger(__name__)


# Derived directly from the unified ToolCatalog (zero secondary independent tables)
_TOOL_REQUIRED_PERMISSION: Dict[str, Permission] = tool_registry.permission_map()
_TOOL_CAPABILITY_MAP: Dict[str, str] = tool_registry.capability_map()

# Standalone native clinical write tools gated by FEATURE_FLAG_CLINICAL_NATIVE_WRITES
CLINICAL_NATIVE_WRITE_TOOLS = frozenset(
    {"record_medical_note", "add_treatment_voice", "add_treatment", "update_tooth_status"}
)


def _extract_user_role(user: Any) -> str:
    """
    Extract and normalize the user's role strictly.
    Returns the canonical lowercase role string if valid, otherwise 'guest'.
    Never promotes unconfigured, mock, or invalid objects to privileged roles (T008).
    """
    if user is None:
        return "guest"
    raw_role = getattr(user, "role", None)
    if raw_role is None:
        return "guest"
    if isinstance(raw_role, Role):
        return raw_role.value
    if isinstance(raw_role, str):
        cleaned = raw_role.strip().lower()
        try:
            return Role(cleaned).value
        except ValueError:
            return "guest"
    return "guest"


class ToolExecutor:
    """Execute AI tools with governance, RBAC, and structured errors backed by ToolCatalog."""

    def __init__(self, db: AsyncSession, user: models.User, registry=None):
        self.db = db
        self.user = user
        self.tenant_id = getattr(user, "tenant_id", None)
        self._handlers = {}
        self.registry = registry

    @property
    def patient(self):
        if "patient" not in self._handlers:
            self._handlers["patient"] = PatientHandler(self.db, self.user)
        return self._handlers["patient"]

    @property
    def appointment(self):
        if "appointment" not in self._handlers:
            self._handlers["appointment"] = AppointmentHandler(self.db, self.user)
        return self._handlers["appointment"]

    @property
    def finance(self):
        if "finance" not in self._handlers:
            self._handlers["finance"] = FinanceHandler(self.db, self.user)
        return self._handlers["finance"]

    @property
    def clinical(self):
        if "clinical" not in self._handlers:
            self._handlers["clinical"] = ClinicalHandler(self.db, self.user)
        return self._handlers["clinical"]

    @property
    def admin(self):
        if "admin" not in self._handlers:
            self._handlers["admin"] = AdminHandler(self.db, self.user)
        return self._handlers["admin"]

    def _resolve_handler_from_definition(
        self, defn: ToolDefinition
    ) -> Optional[Callable]:
        """Resolve bound handler callable from `defn.handler_key`."""
        owner_name, method_name = defn.handler_key.split(".", 1)
        owner = self if owner_name == "self" else getattr(self, owner_name, None)
        if owner is None:
            return None
        return getattr(owner, method_name, None)

    @property
    def tools(self) -> Dict[str, Callable]:
        """Return dispatch dictionary derived directly from the unified ToolCatalog."""
        resolved: Dict[str, Callable] = {}
        for tool_name, defn in TOOL_CATALOG_BY_NAME.items():
            fn = self._resolve_handler_from_definition(defn)
            if fn is not None:
                resolved[tool_name] = fn
        return resolved

    def _permission_error(self, tool_name: str) -> Dict[str, Any] | None:
        """
        Server-side RBAC validation derived from ToolCatalog (T008).
        Enforces AI_CHAT gate, domain permission, and explicit allowed_roles.
        """
        defn = tool_registry.get_definition(tool_name)
        if defn is None or tool_name not in APPROVED_CATALOG_TOOL_NAMES:
            return {
                "success": False,
                "error_code": "permission_denied",
                "message": "ليس لديك صلاحية لتنفيذ أداة غير مسجلة في العقد الموحد.",
                "risk_level": "BLOCKED",
            }

        user_role = _extract_user_role(self.user)

        # Gate 1: AI_CHAT permission is mandatory for using AI assistant tools
        if not has_permission(user_role, Permission.AI_CHAT):
            return {
                "success": False,
                "error_code": "permission_denied",
                "message": "ليس لديك صلاحية استخدام المساعد الذكي (AI_CHAT).",
                "risk_level": "BLOCKED",
            }

        # Gate 2: Conversational pseudo-tools
        if defn.source == "catalog_conversational":
            if defn.allowed_roles and user_role not in [r.lower() for r in defn.allowed_roles]:
                return {
                    "success": False,
                    "error_code": "permission_denied",
                    "message": "الدور الحالي غير مصرح له بتنفيذ هذه المحادثة عبر المساعد الذكي.",
                    "risk_level": "BLOCKED",
                }
            return None

        # Gate 3: Domain permission check
        required = _TOOL_REQUIRED_PERMISSION.get(tool_name) or defn.required_permission
        if required is None:
            return {
                "success": False,
                "error_code": "permission_denied",
                "message": "ليس لديك صلاحية لتنفيذ هذا الإجراء عبر المساعد الذكي.",
                "risk_level": "BLOCKED",
            }

        if not has_permission(user_role, required):
            return {
                "success": False,
                "error_code": "permission_denied",
                "message": "ليس لديك صلاحية لتنفيذ هذا الإجراء عبر المساعد الذكي.",
                "risk_level": "BLOCKED",
            }

        # Gate 4: Tool-specific allowed_roles constraint
        if defn.allowed_roles and user_role not in [r.lower() for r in defn.allowed_roles]:
            return {
                "success": False,
                "error_code": "permission_denied",
                "message": "الدور الحالي غير مصرح له بتنفيذ هذه الأداة عبر المساعد الذكي.",
                "risk_level": "BLOCKED",
            }

        return None

    async def _commercial_capability_error(self, tool_name: str) -> Dict[str, Any] | None:
        """PR-08: Enforce commercial per-plan capability in executor as an additional AND condition."""
        defn = tool_registry.get_definition(tool_name)
        if defn is None:
            return {
                "success": False,
                "error_code": "unknown_tool",
                "message": f"الأداة '{tool_name}' غير معروفة",
                "risk_level": "BLOCKED",
            }
        req_cap = _TOOL_CAPABILITY_MAP.get(tool_name) or defn.capability
        if not self.tenant_id:
            return None

        # Avoid async lazy-loading relationship error on self.user.tenant
        tenant = getattr(self.user, "__dict__", {}).get("tenant") if self.user else None
        if (
            (tenant is None or getattr(tenant, "__dict__", {}).get("subscription_plan") is None or (getattr(tenant, "future_plan_id", None) and "future_plan" not in getattr(tenant, "__dict__", {})))
            and self.tenant_id
            and self.db is not None
            and hasattr(self.db, "execute")
        ):
            try:
                stmt = (
                    select(models.Tenant)
                    .options(selectinload(models.Tenant.subscription_plan), selectinload(models.Tenant.future_plan))
                    .where(models.Tenant.id == self.tenant_id)
                )
                res = await self.db.execute(stmt)
                fetched = res.scalar_one_or_none()
                if fetched is not None:
                    tenant = fetched
            except Exception:
                pass

        if not tenant:
            return None

        from backend.core.ai_tool_policy import normalize_ai_tool_policy
        from backend.services.subscription_period import resolve_subscription_period

        period = resolve_subscription_period(tenant)
        plan = getattr(tenant, "__dict__", {}).get("future_plan") if period.future_started else getattr(tenant, "__dict__", {}).get("subscription_plan")
        try:
            allowed_tools = normalize_ai_tool_policy(getattr(plan, "ai_features", None))
            tool_denied = (
                allowed_tools is not None
                and tool_name not in allowed_tools
                and defn.canonical_name not in allowed_tools
            )
        except (ValueError, TypeError):
            tool_denied = True
        from backend.core.config import get_subscription_enforcement_mode
        if tool_denied and get_subscription_enforcement_mode() == "enforce":
            return {"success": False, "error_code": "tool_not_in_plan",
                    "message": "الأداة غير متاحة وفق سياسة أدوات الباقة.", "risk_level": "BLOCKED"}

        if defn.source == "catalog_conversational":
            return None
        if not req_cap:
            return {
                "success": False,
                "error_code": "plan_restricted",
                "message": "الأداة لا تملك تعريف قدرة تجارية معتمد.",
                "risk_level": "BLOCKED",
            }

        from backend.services.entitlement_service import EntitlementService

        mode = get_subscription_enforcement_mode()
        op_class = defn.operation_class

        emergency_restrictions, active_overrides = (
            await EntitlementService.async_resolve_restrictions_and_overrides(
                self.db, self.tenant_id
            )
        )
        decision = CommercialDecisionEngine.evaluate_capability(
            tenant=tenant,
            capability=req_cap,
            operation=op_class,
            override_mode=mode,
            commercial_overrides=active_overrides,
            emergency_restrictions=emergency_restrictions,
        )
        if not decision.allowed:
            logger.warning(
                "AI tool denied by commercial capability: tool=%s capability=%s reason=%s",
                tool_name,
                req_cap,
                decision.reason_code.value,
            )
            rc = decision.reason_code
            if rc == CommercialReasonCode.SUBSCRIPTION_EXPIRED:
                error_code = "subscription_expired"
            elif rc == CommercialReasonCode.SUBSCRIPTION_CANCELLED:
                error_code = "subscription_cancelled"
            elif rc == CommercialReasonCode.TENANT_SUSPENDED:
                error_code = "tenant_suspended"
            elif rc == CommercialReasonCode.EMERGENCY_RESTRICTION_ACTIVE:
                error_code = "emergency_restriction_active"
            else:
                error_code = "plan_restricted"

            return {
                "success": False,
                "error_code": error_code,
                "message": decision.explanation_ar or f"عفواً، خاصية '{req_cap}' غير مفعلة في باقة اشتراك العيادة.",
                "risk_level": "BLOCKED",
            }
        return None

    async def _rollout_error(self, tool_name: str) -> Dict[str, Any] | None:
        """Enforce read-only mode and clinical feature-flag rollout controls (T008)."""
        from backend.core.config import is_ai_read_only

        defn = tool_registry.get_definition(tool_name)
        if defn is None:
            return None

        # AI Read-Only Guard for write tools
        if is_ai_read_only() and defn.is_write:
            return {
                "success": False,
                "error_code": "read_only_mode",
                "message": "⚠️ النظام في وضع 'القراءة فقط'. العمليات التي تغير البيانات غير مسموح بها حالياً.",
                "risk_level": "BLOCKED",
            }

        # Clinical Rollout check for standalone native clinical write tools
        if tool_name in CLINICAL_NATIVE_WRITE_TOOLS:
            if self.db is None or not hasattr(self.db, "execute"):
                return {
                    "success": False,
                    "error_code": "rollout_check_failed",
                    "message": "تعذر التحقق من حالة ميزة الإطلاق السريري لعدم توفر قاعدة البيانات.",
                    "risk_level": "BLOCKED",
                }

            from backend.services.feature_service import FeatureFlagService
            from backend.services.clinical_workspace_service import (
                FEATURE_FLAG_CLINICAL_NATIVE_WRITES,
            )

            try:
                is_enabled = await FeatureFlagService.is_feature_enabled(
                    self.db, FEATURE_FLAG_CLINICAL_NATIVE_WRITES, self.tenant_id
                )
            except Exception as e:
                logger.exception(
                    "Rollout feature flag check failed for tool=%s tenant=%s: %s",
                    tool_name,
                    self.tenant_id,
                    e,
                )
                return {
                    "success": False,
                    "error_code": "rollout_check_failed",
                    "message": "تعذر التحقق من حالة ميزة الإطلاق السريري للعيادة.",
                    "risk_level": "BLOCKED",
                }

            if not is_enabled:
                return {
                    "success": False,
                    "error_code": "rollout_restricted",
                    "message": "الميزة السريرية غير مفعلة في مرحلة الإطلاق الحالية للعيادة.",
                    "risk_level": "BLOCKED",
                }

        return None

    async def _patient_visibility_error(
        self, tool_name: str, parameters: Dict[str, Any]
    ) -> Dict[str, Any] | None:
        """
        Enforce patient visibility check for doctors across both patient_id
        and patient_name input contracts, failing closed on inspection error (T008).
        """
        user_role = _extract_user_role(self.user)
        if user_role != "doctor":
            return None

        if not isinstance(parameters, dict):
            return None

        param_patient_id = parameters.get("patient_id")
        param_patient_name = parameters.get("patient_name")

        # If neither identifier is supplied, handler/domain handles unlinked clinical notes
        if param_patient_id is None and not param_patient_name:
            return None

        if self.db is None or not hasattr(self.db, "execute") or not self.tenant_id:
            return {
                "success": False,
                "error_code": "visibility_check_failed",
                "message": "تعذر التحقق من صلاحية الوصول لبيانات المريض لعدم توفر جلسة قاعدة البيانات.",
                "risk_level": "BLOCKED",
            }

        from backend.services.visibility_service import get_visibility_service

        try:
            vis = get_visibility_service(self.db, self.user, self.tenant_id)
        except Exception as e:
            logger.exception("Failed to initialize visibility service: %s", e)
            return {
                "success": False,
                "error_code": "visibility_check_failed",
                "message": "تعذر التحقق من صلاحية الوصول لبيانات المريض.",
                "risk_level": "BLOCKED",
            }

        # Case 1: Check by patient_id
        if param_patient_id is not None:
            try:
                pid = int(param_patient_id)
                can_view = await vis.can_view_patient(pid)
                if not can_view:
                    return {
                        "success": False,
                        "error_code": "patient_visibility_denied",
                        "message": "ليس لديك صلاحية للوصول إلى بيانات هذا المريض.",
                        "risk_level": "BLOCKED",
                    }
            except ValueError:
                return {
                    "success": False,
                    "error_code": "patient_visibility_denied",
                    "message": "معرف المريض غير صالح.",
                    "risk_level": "BLOCKED",
                }
            except Exception as e:
                logger.exception("Error checking can_view_patient for pid=%s: %s", param_patient_id, e)
                return {
                    "success": False,
                    "error_code": "visibility_check_failed",
                    "message": "تعذر التحقق من صلاحية الوصول لبيانات المريض.",
                    "risk_level": "BLOCKED",
                }

        # Case 2: Check by patient_name
        if param_patient_name and isinstance(param_patient_name, str):
            name_str = param_patient_name.strip()
            if name_str:
                from backend.utils.patient_search_normalization import (
                    escaped_like_pattern,
                    normalize_patient_name_for_search,
                )

                try:
                    normalized = normalize_patient_name_for_search(name_str)
                    pattern = escaped_like_pattern(normalized)
                    stmt = select(models.Patient.id).where(
                        models.Patient.tenant_id == self.tenant_id,
                        models.Patient.is_deleted.is_(False),
                        or_(
                            models.Patient.name_search_normalized.ilike(pattern, escape="\\"),
                            (
                                models.Patient.name_search_normalized.is_(None)
                                & models.Patient.name.ilike(f"%{name_str}%")
                            ),
                        ),
                    )
                    matching_ids = (await self.db.execute(stmt)).scalars().all()
                    if matching_ids:
                        # Patients with this name exist in this clinic.
                        # Verify whether doctor is permitted to see ANY of them.
                        visible_ids = await vis.get_visible_patient_ids()
                        if not any(mid in visible_ids for mid in matching_ids):
                            return {
                                "success": False,
                                "error_code": "patient_visibility_denied",
                                "message": "ليس لديك صلاحية للوصول إلى بيانات هذا المريض.",
                                "risk_level": "BLOCKED",
                            }
                except Exception as e:
                    logger.exception("Error evaluating visibility for patient_name=%s: %s", name_str, e)
                    return {
                        "success": False,
                        "error_code": "visibility_check_failed",
                        "message": "تعذر التحقق من صلاحية الوصول لبيانات المريض.",
                        "risk_level": "BLOCKED",
                    }

        return None

    async def execute(
        self,
        tool_name: str,
        parameters: Dict[str, Any],
        parent_reservation_id: Optional[str] = None,
        confirmed: bool = False,
    ) -> Dict[str, Any]:
        """
        Execute an AI tool after strictly enforcing the 5 server-side gates:
        0. Kill switch
        1. Domain permission & RBAC
        2. Commercial capability
        3. Rollout switches
        4. Patient visibility
        5. Confirmation requirement for write operations (T008).
        """
        from backend.core.config import is_ai_disabled

        # Gate 0: Global AI Kill Switch (Maintenance Mode)
        if is_ai_disabled():
            return {
                "success": False,
                "error_code": "ai_disabled",
                "message": "AI temporarily disabled for safety (Maintenance Mode).",
                "risk_level": "BLOCKED",
            }

        if not tool_name or tool_registry.is_unavailable_tool(tool_name):
            return {
                "success": False,
                "error_code": "unknown_tool",
                "message": f"الأداة '{tool_name}' غير معروفة أو غير متاحة للتنفيذ",
                "risk_level": "UNKNOWN",
            }

        defn = tool_registry.get_definition(tool_name)
        if defn is None or tool_name not in APPROVED_CATALOG_TOOL_NAMES:
            # Strict guard: unapproved or untyped tools can NEVER become executable
            return {
                "success": False,
                "error_code": "unknown_tool",
                "message": f"الأداة '{tool_name}' غير معروفة",
                "risk_level": "UNKNOWN",
            }

        handler = self._resolve_handler_from_definition(defn)
        if not handler:
            return {
                "success": False,
                "error_code": "unknown_tool",
                "message": f"الأداة '{tool_name}' غير معروفة",
                "risk_level": "UNKNOWN",
            }

        # Gate 1: Domain Permission & Role RBAC
        permission_error = self._permission_error(tool_name)
        if permission_error:
            logger.warning(
                "AI tool denied by RBAC: tool=%s user_id=%s role=%s",
                tool_name,
                getattr(self.user, "id", None),
                getattr(self.user, "role", None),
            )
            return permission_error

        # Gate 2: Commercial Capability
        capability_error = await self._commercial_capability_error(tool_name)
        if capability_error:
            return capability_error

        # Gate 3: Rollout Switches & Feature Flags
        rollout_error = await self._rollout_error(tool_name)
        if rollout_error:
            return rollout_error

        # Gate 4: Patient Visibility check across patient_id and patient_name
        visibility_error = await self._patient_visibility_error(tool_name, parameters)
        if visibility_error:
            return visibility_error

        # Gate 5: Confirmation Check for Write Tools (T008)
        # Strictly enforce internal server-side confirmation signal (confirmed is True).
        # Tool parameters, client context, or model output can NEVER authorize execution.
        if defn.requires_confirmation and confirmed is not True:
            return {
                "success": False,
                "error_code": "confirmation_required",
                "message": f"الأداة '{tool_name}' تتطلب تأكيداً مسبقاً قبل التنفيذ.",
                "requires_confirmation": True,
                "risk_level": "CONFIRMATION_REQUIRED",
            }

        exec_params = dict(parameters) if isinstance(parameters, dict) else {}
        if parent_reservation_id:
            exec_params["_parent_reservation_id"] = parent_reservation_id

        try:
            result = await handler(exec_params)
            if isinstance(result, dict):
                if "error" in result or result.get("success") is False:
                    merged = dict(result)
                    merged["success"] = False
                    merged["error_code"] = (
                        result.get("error_code")
                        or result.get("error")
                        or "execution_failed"
                    )
                    merged["message"] = result.get("message", "حدث خطأ")
                    if "debug" in result and "debug_info" not in merged:
                        merged["debug_info"] = result.get("debug")
                    return merged
                if "success" not in result:
                    result["success"] = True
            return result
        except AIException as e:
            logger.warning("AI Logic Error (%s): %s", tool_name, e.message)
            return {
                "success": False,
                "error_code": e.code,
                "message": e.message,
                "debug_info": e.debug_info,
            }
        except Exception as e:
            error_trace = traceback.format_exc()
            logger.error("Tool Execution Critical Error (%s): %s", tool_name, e, exc_info=True)
            return {
                "success": False,
                "error_code": "execution_failed",
                "message": f"خطأ غير متوقع في تنفيذ {tool_name}.",
                "debug_info": {"trace": error_trace, "error": str(e)},
            }

    async def _greeting(self, params: Dict) -> Dict:
        name = getattr(self.user, "full_name", None) or getattr(self.user, "username", "المستخدم")
        return {
            "success": True,
            "message": f"أهلاً بك {name}، أنا مساعدك الذكي. إزاي أقدر أساعدك النهاردة؟",
            "suggestions": ["احجز موعد", "سعر الخلع", "ملف مريض"],
        }
