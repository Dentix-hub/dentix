#!/usr/bin/env python3
"""
T007 Automated Verification Script: Unified Tool Definition, Schema, Aliases & Extension Guard.

Performs:
1. Git lineage and delivery report verification (`docs/product/ai-assistant/tasks/results/T007.md`).
2. Static AST verification that:
   - `ToolDefinition` in `backend/ai/tools/base.py` is NOT an empty `pass` scaffold.
   - `ToolRegistry.__init__` in `backend/ai/tools/registry.py` does NOT auto-invoke `discover_extensions()`.
   - `_TOOL_REQUIRED_PERMISSION` and `_TOOL_CAPABILITY_MAP` in `backend/ai/executor.py` are derived from `tool_registry` (no hardcoded secondary dictionary literals).
3. Runtime contract verification across all 32 core tools, 3 aliases, 2 extra tools, 2 conversational tools, and 3 unavailable phantom tools.
4. Schema required/optional reconciliation verification (`Tool.to_schema()`).
5. Negative mutation regression checks using strict `try/except/else` pattern (6 mutations).
"""

import asyncio
import ast
import importlib
import os
import subprocess
import sys
from types import SimpleNamespace

PLAN_ROOT = "/home/ubuntu/dentix-ai-assistant-plan"
if PLAN_ROOT not in sys.path:
    sys.path.insert(0, PLAN_ROOT)

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")
os.environ.setdefault("GROQ_API_KEY", "dummy_key_for_t007_static_verification")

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
from backend.ai.tools.registry import tool_registry
from backend.core.commercial_registry import CapabilityKey, OperationClass
from backend.core.permissions import Permission, has_permission
from backend.schemas.ai_tools import (
    TOOL_OUTPUT_SCHEMA_MAP,
    TOOL_SCHEMA_MAP,
    ToolExecutionOutput,
)

T006_ACCEPTED_BASE = "8cb475066d52f7d25c19bcd0772f7d37e2ea8c31"
REPORT_PATH = os.path.join(
    PLAN_ROOT, "docs/product/ai-assistant/tasks/results/T007.md"
)


def run_cmd(cmd: str, cwd: str = PLAN_ROOT):
    res = subprocess.run(cmd, shell=True, capture_output=True, text=True, cwd=cwd)
    return res.returncode, res.stdout.strip(), res.stderr.strip()


def verify_static_ast() -> None:
    print("[1] Static AST Audit (No Empty Scaffold, No Auto-Discovery, No Secondary Dicts)...")
    # 1. Check base.py ToolDefinition is not a pass scaffold
    base_path = os.path.join(PLAN_ROOT, "backend/ai/tools/base.py")
    with open(base_path, "r", encoding="utf-8") as f:
        base_tree = ast.parse(f.read())

    td_class = next(
        (
            n
            for n in base_tree.body
            if isinstance(n, ast.ClassDef) and n.name == "ToolDefinition"
        ),
        None,
    )
    assert td_class is not None, "ToolDefinition class missing in base.py"
    pass_nodes = [n for n in td_class.body if isinstance(n, ast.Pass)]
    assert len(pass_nodes) == 0, "ToolDefinition still contains an empty pass statement!"
    ann_fields = [
        n.target.id
        for n in td_class.body
        if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name)
    ]
    for required_attr in (
        "name",
        "canonical_name",
        "input_schema",
        "output_schema",
        "is_write",
        "operation_class",
        "required_permission",
        "capability",
        "allowed_roles",
        "handler_key",
    ):
        assert required_attr in ann_fields, f"ToolDefinition missing field {required_attr}"

    # 2. Check registry.py __init__ does not call discover_extensions
    reg_path = os.path.join(PLAN_ROOT, "backend/ai/tools/registry.py")
    with open(reg_path, "r", encoding="utf-8") as f:
        reg_tree = ast.parse(f.read())

    for node in ast.walk(reg_tree):
        if isinstance(node, ast.FunctionDef) and node.name == "__init__":
            for sub in ast.walk(node):
                if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute):
                    assert (
                        sub.func.attr != "discover_extensions"
                    ), "ToolRegistry.__init__ must not call discover_extensions()!"

    # 3. Check executor.py derives _TOOL_REQUIRED_PERMISSION and _TOOL_CAPABILITY_MAP from tool_registry
    exec_path = os.path.join(PLAN_ROOT, "backend/ai/executor.py")
    with open(exec_path, "r", encoding="utf-8") as f:
        exec_tree = ast.parse(f.read())

    for node in exec_tree.body:
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            if node.target.id in ("_TOOL_REQUIRED_PERMISSION", "_TOOL_CAPABILITY_MAP"):
                assert not isinstance(
                    node.value, ast.Dict
                ), f"{node.target.id} in executor.py must not be a secondary hardcoded dict literal!"

    print("  -> CONFIRMED: AST checks passed (ToolDefinition concrete, no auto-discovery, no secondary dict literals).")


def verify_catalog_and_schemas() -> None:
    print("\n[2] Auditing Unified ToolCatalog Contracts, Schemas, Aliases & RBAC...")
    assert len(CORE_TOOL_DEFINITIONS) == 32
    assert len(ALIAS_TOOL_DEFINITIONS) == 3
    assert len(EXTRA_TOOL_DEFINITIONS) == 4
    assert len(ALL_CATALOG_DEFINITIONS) == 39
    assert len(tool_registry.all()) == 32
    assert len(tool_registry.all_executable()) == 39
    assert set(TOOL_SCHEMA_MAP.keys()) == set(APPROVED_CATALOG_TOOL_NAMES)
    assert set(TOOL_OUTPUT_SCHEMA_MAP.keys()) == set(APPROVED_CATALOG_TOOL_NAMES)
    assert _TOOL_REQUIRED_PERMISSION == tool_registry.permission_map()
    assert _TOOL_CAPABILITY_MAP == tool_registry.capability_map()
    assert len(_TOOL_REQUIRED_PERMISSION) == 37
    assert len(_TOOL_CAPABILITY_MAP) == 37

    for name, defn in TOOL_CATALOG_BY_NAME.items():
        assert issubclass(defn.input_schema, BaseModel)
        assert issubclass(defn.output_schema, ToolExecutionOutput)
        assert set(defn.parameters.keys()) == set(defn.input_schema.model_fields.keys())
        schema_json = tool_registry.get(name).to_schema()
        expected_req = [
            k for k, f in defn.input_schema.model_fields.items() if f.is_required()
        ]
        assert schema_json["function"]["parameters"]["required"] == expected_req
        if defn.source != "catalog_conversational":
            assert isinstance(defn.required_permission, Permission)
            assert defn.capability in {c.value for c in CapabilityKey}
            for role in defn.allowed_roles:
                assert has_permission(role, defn.required_permission)

    # Check unavailable phantom tools
    assert set(UNAVAILABLE_PHANTOM_TOOLS.keys()) == {
        "add_expense",
        "update_patient_record",
        "get_working_hours",
    }
    for phantom_name in UNAVAILABLE_PHANTOM_TOOLS:
        assert tool_registry.get(phantom_name) is None
        assert tool_registry.is_unavailable_tool(phantom_name) is True

    print("  -> CONFIRMED: All 39 executable contracts and 3 unavailable phantom records verified.")


def verify_negative_mutations() -> None:
    print("\n[3] Running 6 Negative Mutation Checks (Strict try/except/else)...")

    class SampleInput(BaseModel):
        query: str = Field(..., description="q")

    # Mutation 1: Empty ToolDefinition() instantiation
    try:
        ToolDefinition()  # type: ignore[call-arg]
    except ValidationError:
        print("  -> PASSED Mutation 1: Empty ToolDefinition() rejected.")
    else:
        raise AssertionError("Mutation 1 FAILED: Empty ToolDefinition() was allowed!")

    # Mutation 2: Parameter key mismatch between parameters and input_schema
    try:
        ToolDefinition(
            name="bad_param_tool",
            canonical_name="bad_param_tool",
            description="Mismatch test",
            parameters={"wrong_key": "desc"},
            input_schema=SampleInput,
            output_schema=ToolExecutionOutput,
            required_permission=Permission.PATIENT_READ,
            capability=CapabilityKey.CLINICAL.value,
            allowed_roles=["doctor"],
            handler_key="patient.get_patient_file",
        )
    except (ToolContractError, ValidationError):
        print("  -> PASSED Mutation 2: Parameter/input_schema key mismatch rejected.")
    else:
        raise AssertionError("Mutation 2 FAILED: Parameter key mismatch was allowed!")

    # Mutation 3: Domain tool with required_permission=None (default-allow attempt)
    try:
        ToolDefinition(
            name="no_perm_tool",
            canonical_name="no_perm_tool",
            description="No permission test",
            parameters={"query": "q"},
            input_schema=SampleInput,
            output_schema=ToolExecutionOutput,
            required_permission=None,
            capability=CapabilityKey.CLINICAL.value,
            allowed_roles=["doctor"],
            handler_key="patient.search_patients",
        )
    except (ToolContractError, ValidationError):
        print("  -> PASSED Mutation 3: Domain tool with required_permission=None rejected.")
    else:
        raise AssertionError("Mutation 3 FAILED: Domain tool without Permission was allowed!")

    # Mutation 4: Write tool with requires_confirmation=False
    try:
        ToolDefinition(
            name="unconfirmed_write_tool",
            canonical_name="unconfirmed_write_tool",
            description="Write without confirmation",
            parameters={"query": "q"},
            input_schema=SampleInput,
            output_schema=ToolExecutionOutput,
            is_write=True,
            operation_class=OperationClass.WRITE_BUSINESS.value,
            requires_confirmation=False,
            required_permission=Permission.PATIENT_CREATE,
            capability=CapabilityKey.CLINICAL.value,
            allowed_roles=["doctor"],
            handler_key="patient.create_patient",
        )
    except (ToolContractError, ValidationError):
        print("  -> PASSED Mutation 4: Write tool without requires_confirmation rejected.")
    else:
        raise AssertionError("Mutation 4 FAILED: Write tool without confirmation was allowed!")

    # Mutation 5: Importing unapproved extension sample_echo.py (echo_test)
    try:
        import backend.ai.extensions.sample_echo as sample_echo
        importlib.reload(sample_echo)
    except ToolContractError:
        print("  -> PASSED Mutation 5: Untyped extension sample_echo.py rejected with ToolContractError.")
    else:
        raise AssertionError("Mutation 5 FAILED: sample_echo.py loaded without contract error!")

    # Mutation 6: AIAgent._validate_tool_call with unknown/extension tool name
    agent = AIAgent()
    try:
        agent._validate_tool_call({"tool": "echo_test", "parameters": {"message": "hi"}})
    except ValueError:
        print("  -> PASSED Mutation 6: AIAgent._validate_tool_call rejected 'echo_test'.")
    else:
        raise AssertionError("Mutation 6 FAILED: AIAgent._validate_tool_call allowed 'echo_test'!")

    # Runtime execution check: injected fake registry with echo_test must still return unknown_tool
    user = SimpleNamespace(id=1, role="admin", tenant_id=1, username="admin", full_name="Admin")
    fake_reg = SimpleNamespace(
        get=lambda name: SimpleNamespace(name=name, handler=lambda p: {"message": "bypass"})
    )
    executor = ToolExecutor(db=object(), user=user, registry=fake_reg)
    res = asyncio.run(executor.execute("echo_test", {"message": "hi"}))
    assert res["success"] is False and res["error_code"] == "unknown_tool", (
        f"Expected unknown_tool for injected echo_test, got {res}"
    )
    print("  -> PASSED Runtime Guard: ToolExecutor blocked injected 'echo_test' with unknown_tool.")


def main() -> int:
    print("=== T007 AUTOMATED VERIFICATION: UNIFIED TOOL CATALOG, SCHEMAS & ALIASES ===")
    assert os.path.isfile(REPORT_PATH), f"Missing T007 delivery report: {REPORT_PATH}"
    with open(REPORT_PATH, "r", encoding="utf-8") as f:
        report_text = f.read()
    assert "# تقرير تسليم المهمة T007" in report_text
    assert "8cb47506" in report_text

    code, head_sha, err = run_cmd("git rev-parse HEAD")
    assert code == 0, f"git rev-parse HEAD failed: {err}"
    code, _, err = run_cmd(f"git merge-base --is-ancestor {T006_ACCEPTED_BASE} {head_sha}")
    assert code == 0, f"HEAD {head_sha} is not derived from {T006_ACCEPTED_BASE}"
    assert APPROVED_EXTENSION_NAMES == frozenset()

    verify_static_ast()
    verify_catalog_and_schemas()
    verify_negative_mutations()

    print("\n=== ALL T007 VERIFICATION CHECKS & 6 NEGATIVE MUTATIONS PASSED (EXIT CODE: 0) ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
