"""Deterministic AI tool risk classification tests (PR-01).

Replaces the previous zero-test script so pytest collects real assertions with
zero network calls, zero live API keys, and zero import-time side effects.
"""

from backend.ai.tools.security import RiskLevel, get_tool_risk


def test_get_tool_risk_defaults_unknown_tools_to_write():
    assert get_tool_risk("__unregistered_tool__") == RiskLevel.WRITE.value


def test_risk_level_enum_contains_expected_levels():
    assert {level.value for level in RiskLevel} == {"SAFE", "WRITE", "CRITICAL"}
