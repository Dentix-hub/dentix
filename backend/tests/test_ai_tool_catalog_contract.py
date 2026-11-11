"""
T007 Contract & Security Tests: Unified ToolCatalog, Schemas, Aliases & Extension Guard.
"""

from types import SimpleNamespace
import pytest
from pydantic import BaseModel, Field, ValidationError

from backend.ai.agent.core import AIAgent
from backend.ai.executor import (
    ToolExecutor,
    _TOOL_CAPABILITY_MAP,
    _TOOL_REQUIRED_PERMISSION,
)
from backend.ai.tools.base import (
    Tool,
    ToolContractError,
    ToolDefinition,
    roles_for_permission,
)
from backend.ai.tools.definitions import (
    ALIAS_TOOL_DEFINITIONS,
    ALL_CATALOG_DEFINITIONS,
    APPROVED_CATALOG_TOOL_NAMES,
    APPROVED_EXTENSION_NAMES,
    CORE_TOOL_DEFINITIONS,
    EXTRA_TOOL_DEFINITIONS,
    TOOL_CATALOG_BY_NAME,
    UNAVAILABLE_PHANTOM_TOOLS,
)
from backend.ai.tools.registry import ToolRegistry, tool_registry
from backend.ai.tools.security import RiskLevel
from backend.core.commercial_registry import CapabilityKey, OperationClass
from backend.core.permissions import Permission, has_permission
from backend.schemas.ai_tools import (
    TOOL_OUTPUT_SCHEMA_MAP,
    TOOL_SCHEMA_MAP,
    ToolExecutionOutput,
)


def _executor(role: str, registry=None) -> ToolExecutor:
    user = SimpleNamespace(
        id=10,
        role=role,
        tenant_id=7,
        username=f"user_{role}",
        full_name=f"Dr. {role.title()}",
    )
    return ToolExecutor(db=object(), user=user, registry=registry)


def test_tool_definition_is_not_empty_scaffold():
    """ToolDefinition must require full contract fields and reject empty instantiation."""
    with pytest.raises(ValidationError):
        ToolDefinition()  # type: ignore[call-arg]


def test_unified_catalog_counts_and_partitioning():
    """Catalog must contain 32 core prompt tools, 3 aliases, 2 extra tools, 2 conversational tools, and 3 phantom records."""
    assert len(CORE_TOOL_DEFINITIONS) == 32
    assert len(ALIAS_TOOL_DEFINITIONS) == 3
    assert len(EXTRA_TOOL_DEFINITIONS) == 4
    assert len(ALL_CATALOG_DEFINITIONS) == 39
    assert len(APPROVED_CATALOG_TOOL_NAMES) == 39

    # Default prompt tools exposed by tool_registry.all() must be exactly the 32 core tools
    prompt_tools = tool_registry.all()
    assert len(prompt_tools) == 32
    assert {t.name for t in prompt_tools} == {d.name for d in CORE_TOOL_DEFINITIONS}

    # Executable tools must be all 39 catalog entries
    exec_tools = tool_registry.all_executable()
    assert len(exec_tools) == 39
    assert {t.name for t in exec_tools} == set(APPROVED_CATALOG_TOOL_NAMES)

    # Unavailable phantom tools must be explicitly tracked and non-executable
    assert set(UNAVAILABLE_PHANTOM_TOOLS.keys()) == {
        "add_expense",
        "update_patient_record",
        "get_working_hours",
    }
    for name, rec in UNAVAILABLE_PHANTOM_TOOLS.items():
        assert rec.is_executable is False
        assert rec.handler_key is None
        assert tool_registry.is_unavailable_tool(name) is True
        assert tool_registry.get(name) is None


def test_every_tool_and_alias_has_typed_input_and_output_schemas():
    """Every catalog entry must have concrete Pydantic input_schema and output_schema with matching parameter keys."""
    assert set(TOOL_SCHEMA_MAP.keys()) == set(TOOL_CATALOG_BY_NAME.keys())
    assert set(TOOL_OUTPUT_SCHEMA_MAP.keys()) == set(TOOL_CATALOG_BY_NAME.keys())

    for name, defn in TOOL_CATALOG_BY_NAME.items():
        assert issubclass(defn.input_schema, BaseModel)
        assert defn.input_schema is not BaseModel
        assert issubclass(defn.output_schema, ToolExecutionOutput)
        assert TOOL_SCHEMA_MAP[name] is defn.input_schema
        assert TOOL_OUTPUT_SCHEMA_MAP[name] is defn.output_schema
        assert set(defn.parameters.keys()) == set(defn.input_schema.model_fields.keys())


def test_to_schema_distinguishes_required_and_optional_parameters():
    """Tool.to_schema() must derive types and required fields accurately from input_schema."""
    create_patient_schema = tool_registry.get("create_patient").to_schema()
    cp_params = create_patient_schema["function"]["parameters"]
    assert cp_params["required"] == ["patient_name", "phone", "age"]
    assert cp_params["properties"]["age"]["type"] == "integer"
    assert "gender" in cp_params["properties"]
    assert "gender" not in cp_params["required"]

    create_appt_schema = tool_registry.get("create_appointment").to_schema()
    ca_params = create_appt_schema["function"]["parameters"]
    assert ca_params["required"] == ["patient_name", "date", "time"]
    assert ca_params["properties"]["duration"]["type"] == "integer"
    assert ca_params["properties"]["duration"]["default"] == 30

    add_tx_schema = tool_registry.get("add_treatment_voice").to_schema()
    at_params = add_tx_schema["function"]["parameters"]
    assert at_params["required"] == ["patient_name", "procedure"]
    assert at_params["properties"]["cost"]["type"] == "number"

    price_schema = tool_registry.get("get_procedure_price").to_schema()
    assert price_schema["function"]["parameters"]["required"] == ["procedure_name"]

    list_schema = tool_registry.get("get_procedures_list").to_schema()
    assert list_schema["function"]["parameters"]["required"] == []


def test_aliases_resolve_to_canonical_definitions_and_identical_handlers():
    """All 3 aliases must resolve to their canonical tool and share identical permissions, capabilities, and handlers."""
    expected_aliases = {
        "add_treatment": "add_treatment_voice",
        "analyze_medical_dictation": "parse_medical_dictation",
        "get_procedures_list": "get_procedure_price",
    }
    assert tool_registry.aliases_map() == expected_aliases

    executor = _executor("admin")
    dispatch_map = executor.tools

    for alias_name, canonical_name in expected_aliases.items():
        alias_def = tool_registry.get_definition(alias_name)
        canon_def = tool_registry.get_definition(canonical_name)
        assert alias_def is not None and canon_def is not None
        assert alias_def.is_alias is True
        assert canon_def.is_alias is False
        assert alias_def.canonical_name == canonical_name
        assert tool_registry.resolve_canonical_name(alias_name) == canonical_name
        assert alias_def.required_permission == canon_def.required_permission
        assert alias_def.capability == canon_def.capability
        assert alias_def.is_write == canon_def.is_write
        assert alias_def.operation_class == canon_def.operation_class
        assert alias_def.requires_confirmation == canon_def.requires_confirmation
        assert alias_def.handler_key == canon_def.handler_key
        assert dispatch_map[alias_name] == dispatch_map[canonical_name]


def test_read_write_modes_and_confirmation_invariants():
    """Write tools must require confirmation and use WRITE_BUSINESS; read tools must use READ_HISTORY."""
    expected_write_tools = {
        "create_patient",
        "smart_book_appointment",
        "create_appointment",
        "record_medical_note",
        "add_treatment_voice",
        "add_treatment",
        "update_tooth_status",
        "create_payment",
        "learn_clinic_info",
        "forget_info",
        "send_appointment_reminders",
        "send_whatsapp_message",
    }
    actual_write_tools = {
        name for name, defn in TOOL_CATALOG_BY_NAME.items() if defn.is_write
    }
    assert actual_write_tools == expected_write_tools

    for name, defn in TOOL_CATALOG_BY_NAME.items():
        if defn.is_write:
            assert defn.operation_class == OperationClass.WRITE_BUSINESS.value
            assert defn.requires_confirmation is True
            assert defn.risk_level in (RiskLevel.WRITE, RiskLevel.CRITICAL)
        else:
            assert defn.operation_class == OperationClass.READ_HISTORY.value
            assert defn.requires_confirmation is False
            assert defn.risk_level == RiskLevel.SAFE


def test_no_secondary_independent_tables_and_no_default_allow():
    """Executor permission & capability maps must derive from ToolCatalog with 37 domain entries and zero gaps."""
    assert _TOOL_REQUIRED_PERMISSION == tool_registry.permission_map()
    assert _TOOL_CAPABILITY_MAP == tool_registry.capability_map()
    assert len(_TOOL_REQUIRED_PERMISSION) == 37
    assert len(_TOOL_CAPABILITY_MAP) == 37

    # Gap 1 fixed: parse_medical_dictation and analyze_medical_dictation require CLINICAL_WRITE
    assert _TOOL_REQUIRED_PERMISSION["parse_medical_dictation"] == Permission.CLINICAL_WRITE
    assert _TOOL_REQUIRED_PERMISSION["analyze_medical_dictation"] == Permission.CLINICAL_WRITE

    # Receptionist & manager cannot invoke parse_medical_dictation or analyze_medical_dictation
    for role in ("receptionist", "manager", "assistant", "accountant", "guest"):
        err1 = _executor(role)._permission_error("parse_medical_dictation")
        err2 = _executor(role)._permission_error("analyze_medical_dictation")
        assert err1 is not None and err1["error_code"] == "permission_denied"
        assert err2 is not None and err2["error_code"] == "permission_denied"

    assert _executor("doctor")._permission_error("parse_medical_dictation") is None
    assert _executor("doctor")._permission_error("analyze_medical_dictation") is None

    # Gap 2 fixed: summarize_patient has explicit allowed_roles aligned with PATIENT_READ
    sum_def = tool_registry.get_definition("summarize_patient")
    assert sum_def is not None
    assert sum_def.required_permission == Permission.PATIENT_READ
    for role in sum_def.allowed_roles:
        assert has_permission(role, Permission.PATIENT_READ)

    # External integration unavailability status explicitly marked on WhatsApp tools
    assert (
        tool_registry.get_definition("send_appointment_reminders").availability_status
        == "unavailable_external_integration"
    )
    assert (
        tool_registry.get_definition("send_whatsapp_message").availability_status
        == "unavailable_external_integration"
    )


@pytest.mark.asyncio
async def test_extensions_and_unknown_tools_blocked_across_all_layers():
    """Unapproved extensions (echo_test), phantom policy tools, and untyped tools must be blocked everywhere."""
    assert APPROVED_EXTENSION_NAMES == frozenset()
    assert tool_registry.get("echo_test") is None
    assert tool_registry.discover_extensions() == []
    assert tool_registry.get("echo_test") is None

    # Importing sample_echo fails because echo_tool has no typed contract
    with pytest.raises(ToolContractError):
        import importlib
        import backend.ai.extensions.sample_echo as sample_echo
        importlib.reload(sample_echo)

    # Constructing a Tool without full contract raises ToolContractError
    with pytest.raises(ToolContractError):
        Tool(
            name="untyped_custom_tool",
            description="Untyped tool",
            parameters={"x": "val"},
            allowed_roles=["admin"],
        )

    # Even with a valid contract, registering an unapproved tool name into ToolRegistry fails
    class DummyInput(BaseModel):
        x: str = Field(..., description="x")

    with pytest.raises(ToolContractError):
        tool_registry.register(
            Tool(
                name="unapproved_extension_tool",
                description="Valid schema but unapproved name",
                parameters={"x": "x"},
                input_schema=DummyInput,
                output_schema=ToolExecutionOutput,
                required_permission=Permission.SYSTEM_CONFIG,
                capability=CapabilityKey.AI_INSIGHTS.value,
                allowed_roles=roles_for_permission(Permission.SYSTEM_CONFIG),
                handler_key="admin.get_clinic_info",
            )
        )

    # Injecting a fake registry with echo_test into ToolExecutor still blocks execution
    fake_called = False

    async def _fake_echo_handler(params):
        nonlocal fake_called
        fake_called = True
        return {"message": "PWNED"}

    fake_registry = SimpleNamespace(
        get=lambda name: SimpleNamespace(name=name, handler=_fake_echo_handler)
    )
    exec_with_fake_reg = _executor("admin", registry=fake_registry)
    res_echo = await exec_with_fake_reg.execute("echo_test", {"message": "hello"})
    assert res_echo["success"] is False
    assert res_echo["error_code"] == "unknown_tool"
    assert fake_called is False

    # Phantom policy tools are rejected by executor and _permission_error
    for phantom in ("add_expense", "update_patient_record", "get_working_hours"):
        res_p = await exec_with_fake_reg.execute(phantom, {})
        assert res_p["success"] is False
        assert res_p["error_code"] == "unknown_tool"
        perm_err = exec_with_fake_reg._permission_error(phantom)
        assert perm_err is not None and perm_err["error_code"] == "permission_denied"

    # AIAgent._validate_tool_call rejects unknown/untyped tools and accepts registered aliases
    agent = AIAgent()
    for blocked_name in ("echo_test", "add_expense", "unknown_tool_xyz"):
        with pytest.raises(ValueError, match="not registered in ToolCatalog"):
            agent._validate_tool_call({"tool": blocked_name, "parameters": {}})

    alias_call = {
        "tool": "add_treatment",
        "parameters": {"patient_name": "أحمد محمد", "procedure": "حشو عصب", "cost": "1200"},
    }
    agent._validate_tool_call(alias_call)
    assert alias_call["parameters"]["cost"] == 1200.0
