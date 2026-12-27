"""Deterministic AI tool registry contract tests (PR-01)."""

from backend.ai.tools.registry import ToolRegistry
from backend.ai.tools.security import RiskLevel, get_tool_risk

VALID_RISK_LEVELS = {level.value for level in RiskLevel}


def test_ai_tool_registry_loads_default_catalog():
    registry = ToolRegistry()
    tools = registry.list_tools() if hasattr(registry, "list_tools") else list(getattr(registry, "_tools", {}).values())
    assert len(tools) > 0


def test_ai_tool_risk_levels_are_valid_and_fail_safe():
    for tool_name in ("get_patient_file", "create_payment", "unknown_custom_tool"):
        risk = get_tool_risk(tool_name)
        assert risk in VALID_RISK_LEVELS
    assert get_tool_risk("unregistered_write_tool_xyz") == RiskLevel.WRITE.value
