"""
Central Execution Policy Engine for AI Actions (T008).

Derives execution policies, permissions, allowed fields, and confirmation requirements
directly from the unified ToolCatalog (T007). Preserves legacy intent groupings for
backward compatibility with existing service endpoints.
"""

from typing import Dict, List, Optional
from pydantic import BaseModel, Field

from backend.ai.tools.base import ToolDefinition, roles_for_permission
from backend.ai.tools.definitions import (
    APPROVED_CATALOG_TOOL_NAMES,
    TOOL_CATALOG_BY_NAME,
)
from backend.ai.tools.registry import tool_registry
from backend.core.commercial_registry import CapabilityKey
from backend.core.permissions import Permission, has_permission


class PolicyRule(BaseModel):
    """Execution policy specification for an intent or tool."""

    allowed_tools: List[str]
    requires_confirmation: bool = True
    required_permission: Optional[Permission] = None
    allowed_fields: Optional[List[str]] = None
    allowed_roles: Optional[List[str]] = None
    capability: Optional[str] = None


class AIExecutionPolicy:
    """
    Central Policy Engine for AI Actions.
    Unified with ToolCatalog as the single source of truth (T008).
    """

    # Static compatibility mappings for legacy non-tool intent keys
    _LEGACY_INTENTS: Dict[str, PolicyRule] = {
        "student_registration": PolicyRule(
            allowed_tools=["create_patient"],
            requires_confirmation=True,
            required_permission=Permission.PATIENT_CREATE,
            allowed_roles=["doctor", "receptionist", "admin", "manager", "super_admin"],
            capability=CapabilityKey.CLINICAL.value,
        ),
        "patient_registration": PolicyRule(
            allowed_tools=["create_patient"],
            requires_confirmation=True,
            required_permission=Permission.PATIENT_CREATE,
            allowed_roles=["doctor", "receptionist", "admin", "manager", "super_admin"],
            capability=CapabilityKey.CLINICAL.value,
        ),
        "update_patient": PolicyRule(
            allowed_tools=["update_patient_record"],
            requires_confirmation=True,
            required_permission=Permission.PATIENT_UPDATE,
            allowed_fields=[
                "phone", "age", "date_of_birth", "address", "notes", "name",
                "default_price_list_id", "assigned_doctor_id", "gender", "medical_history",
            ],
            allowed_roles=roles_for_permission(Permission.PATIENT_UPDATE),
            capability=CapabilityKey.CLINICAL.value,
        ),
        "book_appointment": PolicyRule(
            allowed_tools=["create_appointment", "smart_book_appointment"],
            requires_confirmation=True,
            required_permission=Permission.APPOINTMENT_CREATE,
            allowed_roles=["doctor", "receptionist", "admin", "manager", "super_admin"],
            capability=CapabilityKey.CLINICAL.value,
        ),
        "financial_record": PolicyRule(
            allowed_tools=["create_payment", "add_expense"],
            requires_confirmation=True,
            required_permission=Permission.FINANCIAL_WRITE,
            allowed_roles=roles_for_permission(Permission.FINANCIAL_WRITE),
            capability=CapabilityKey.BILLING.value,
        ),
        "general_query": PolicyRule(
            allowed_tools=["response", "get_procedure_price", "get_working_hours"],
            requires_confirmation=False,
            required_permission=None,
            allowed_roles=None,
        ),
    }

    @classmethod
    def _rule_from_tool_definition(cls, defn: ToolDefinition) -> PolicyRule:
        fields = list(defn.input_schema.model_fields.keys()) if defn.input_schema else None
        return PolicyRule(
            allowed_tools=[defn.name],
            requires_confirmation=defn.requires_confirmation,
            required_permission=defn.required_permission,
            allowed_fields=fields,
            allowed_roles=list(defn.allowed_roles) if defn.allowed_roles else None,
            capability=defn.capability,
        )

    @classmethod
    def get_policy(cls, intent_or_tool: str) -> Optional[PolicyRule]:
        """Resolve policy rule by intent alias or tool name."""
        if not intent_or_tool:
            return None
        # 1. Check legacy intent aliases
        if intent_or_tool in cls._LEGACY_INTENTS:
            return cls._LEGACY_INTENTS[intent_or_tool]
        # 2. Check unified ToolCatalog
        defn = tool_registry.get_definition(intent_or_tool)
        if defn is not None and intent_or_tool in APPROVED_CATALOG_TOOL_NAMES:
            return cls._rule_from_tool_definition(defn)
        return None

    @classmethod
    def get_policy_by_tool(cls, tool_name: str) -> Optional[PolicyRule]:
        """Resolve policy rule governing a specific tool name."""
        if not tool_name:
            return None
        defn = tool_registry.get_definition(tool_name)
        if defn is not None and tool_name in APPROVED_CATALOG_TOOL_NAMES:
            return cls._rule_from_tool_definition(defn)
        for policy in cls._LEGACY_INTENTS.values():
            if tool_name in policy.allowed_tools:
                return policy
        return None

    @classmethod
    def check_requires_confirmation(cls, tool_name: str) -> bool:
        """
        Check if an executable action requires explicit preview & confirmation (D07/D09).
        Unapproved or unknown tools without an approved contract fail-safe to True.
        """
        if not tool_name:
            return True
        defn = tool_registry.get_definition(tool_name)
        if defn is None or tool_name not in APPROVED_CATALOG_TOOL_NAMES:
            return True
        return defn.requires_confirmation

    @classmethod
    def check_permission(cls, intent_or_tool: str, role: str) -> bool:
        """Check if role holds sufficient domain permission and meets role constraints."""
        if not role:
            return False
        policy = cls.get_policy(intent_or_tool)
        if not policy:
            return False
        role_str = str(role).lower()
        if not policy.required_permission:
            if policy.allowed_roles is not None:
                return role_str in [r.lower() for r in policy.allowed_roles]
            return True
        if not has_permission(role_str, policy.required_permission):
            return False
        if policy.allowed_roles is not None:
            return role_str in [r.lower() for r in policy.allowed_roles]
        return True


policy_engine = AIExecutionPolicy()
