#!/usr/bin/env python3
"""
T007 Automated Verification Script (Revision 2):
Unified Tool Definition, Schema Ownership, JSON Schema Equivalence & A02 Branch Separation.

Performs:
1. Git lineage, A02 execution checkout (`/home/ubuntu/dentix-ai-assistant-a02` on `feat/ai-assistant-a02-contracts`),
   planning branch reconciliation (`/home/ubuntu/dentix-ai-assistant-plan` on `docs/ai-assistant-redesign-plan`),
   and preservation of prior commit `c7efb4a2`, review `9ebde74b`, and prior bundle.
2. Static AST verification across `base.py`, `registry.py`, `executor.py`, `ai_tools.py`, and `core.py`:
   - `ToolDefinition` in `backend/ai/tools/base.py` is NOT an empty `pass` scaffold.
   - `ToolRegistry.__init__` in `backend/ai/tools/registry.py` does NOT auto-invoke `discover_extensions()`.
   - `_TOOL_REQUIRED_PERMISSION` and `_TOOL_CAPABILITY_MAP` in `backend/ai/executor.py` are derived from `tool_registry`.
   - `TOOL_SCHEMA_MAP` and `TOOL_OUTPUT_SCHEMA_MAP` in `backend/schemas/ai_tools.py` are NOT hardcoded dict literals.
   - `AIAgent._validate_tool_call` in `backend/ai/agent/core.py` resolves `defn.input_schema` directly from `tool_registry` without importing `TOOL_SCHEMA_MAP`.
3. Runtime contract & JSON Schema <-> Pydantic equivalence verification (`jsonschema.validate` vs `model_validate`)
   across `create_patient` (`gender='invalid'` vs `gender=None`), `add_treatment_voice` (`cost=-5` vs `cost=None`),
   and `create_payment` (`amount<=0` / `amount=None`).
4. 8 Negative mutation regression checks using strict `try/except/else`.
"""

import asyncio
import ast
import importlib
import os
import subprocess
import sys
from types import SimpleNamespace

PLAN_ROOT = "/home/ubuntu/dentix-ai-assistant-plan"
EXEC_ROOT = "/home/ubuntu/dentix-ai-assistant-a02"
ACTIVE_CODE_ROOT = EXEC_ROOT if os.path.isdir(EXEC_ROOT) else PLAN_ROOT

if ACTIVE_CODE_ROOT not in sys.path:
    sys.path.insert(0, ACTIVE_CODE_ROOT)

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")
os.environ.setdefault("GROQ_API_KEY", "dummy_key_for_t007_static_verification")

import jsonschema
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

STAGING_BASE_SHA = "04cfaf0c3d60cb99a870f6d311c7db50c723b7ca"
T006_ACCEPTED_BASE = "8cb475066d52f7d25c19bcd0772f7d37e2ea8c31"
T007_INITIAL_HEAD = "c7efb4a2887610302e99fa111c009131a57ddb7d"
T007_REVIEW_BASE = "9ebde74b5d98d1f2e044de8f06c69fb286118a94"
PRIOR_BUNDLE_PATH = "/home/ubuntu/dentix-t007-tool-catalog-unification.bundle"


def run_cmd(cmd: str, cwd: str = ACTIVE_CODE_ROOT):
    res = subprocess.run(cmd, shell=True, capture_output=True, text=True, cwd=cwd)
    return res.returncode, res.stdout.strip(), res.stderr.strip()


def verify_branch_separation_and_lineage() -> None:
    print("[0] Verifying Execution Checkout Separation, Lineage & Preserved History...")
    assert os.path.isdir(EXEC_ROOT), f"Missing dedicated A02 execution worktree at {EXEC_ROOT}"
    assert os.path.isfile(PRIOR_BUNDLE_PATH), f"Prior bundle must be preserved at {PRIOR_BUNDLE_PATH}"

    code, exec_branch, err = run_cmd("git rev-parse --abbrev-ref HEAD", cwd=EXEC_ROOT)
    assert code == 0 and exec_branch == "feat/ai-assistant-a02-contracts", (
        f"Expected {EXEC_ROOT} on branch 'feat/ai-assistant-a02-contracts', got '{exec_branch}' ({err})"
    )

    code, exec_head, err = run_cmd("git rev-parse HEAD", cwd=EXEC_ROOT)
    assert code == 0, f"Failed to resolve EXEC_ROOT HEAD: {err}"

    for ancestor in (STAGING_BASE_SHA, T006_ACCEPTED_BASE, T007_INITIAL_HEAD, T007_REVIEW_BASE):
        code, _, _ = run_cmd(f"git merge-base --is-ancestor {ancestor} {exec_head}", cwd=EXEC_ROOT)
        assert code == 0, f"EXEC_ROOT HEAD {exec_head} must preserve ancestor {ancestor[:8]}"

    code, runtime_diff_files, _ = run_cmd(
        f"git diff --name-only {STAGING_BASE_SHA}..{exec_head} -- backend/ai backend/schemas backend/tests/test_ai_tool_catalog_contract.py",
        cwd=EXEC_ROOT,
    )
    expected_runtime_files = {
        "backend/ai/agent/core.py",
        "backend/ai/executor.py",
        "backend/ai/tools/base.py",
        "backend/ai/tools/definitions.py",
        "backend/ai/tools/registry.py",
        "backend/schemas/ai_tools.py",
        "backend/tests/test_ai_tool_catalog_contract.py",
    }
    actual_runtime_files = set(filter(None, runtime_diff_files.splitlines()))
    assert actual_runtime_files == expected_runtime_files, (
        f"Unexpected runtime diff on A02 execution branch: {sorted(actual_runtime_files)}"
    )

    # Check planning branch in PLAN_ROOT has zero runtime diff against 04cfaf0c while preserving history
    code, plan_branch, _ = run_cmd("git rev-parse --abbrev-ref HEAD", cwd=PLAN_ROOT)
    assert plan_branch == "docs/ai-assistant-redesign-plan", (
        f"Expected {PLAN_ROOT} on 'docs/ai-assistant-redesign-plan', got '{plan_branch}'"
    )
    code, plan_head, _ = run_cmd("git rev-parse HEAD", cwd=PLAN_ROOT)
    for ancestor in (T007_INITIAL_HEAD, T007_REVIEW_BASE):
        code, _, _ = run_cmd(f"git merge-base --is-ancestor {ancestor} {plan_head}", cwd=PLAN_ROOT)
        assert code == 0, f"Planning branch must preserve commit {ancestor[:8]} without reset"

    code, plan_runtime_diff, _ = run_cmd(
        f"git diff --name-only {STAGING_BASE_SHA}..{plan_head} -- backend/ai backend/schemas backend/tests/test_ai_tool_catalog_contract.py",
        cwd=PLAN_ROOT,
    )
    assert plan_runtime_diff == "", (
        f"Planning branch {PLAN_ROOT} still has runtime code diff against 04cfaf0c: {plan_runtime_diff}"
    )
    print(f"  -> CONFIRMED: A02 execution checkout ({EXEC_ROOT} @ {exec_head[:8]}) and planning checkout ({PLAN_ROOT} @ {plan_head[:8]}) cleanly reconciled.")


def verify_static_ast() -> None:
    print("\n[1] Static AST Audit (No Empty Scaffold, No Auto-Discovery, Single Schema Source)...")
    # 1. Check base.py ToolDefinition is not a pass scaffold
    base_path = os.path.join(ACTIVE_CODE_ROOT, "backend/ai/tools/base.py")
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

    # 2. Check registry.py __init__ does not call discover_extensions
    reg_path = os.path.join(ACTIVE_CODE_ROOT, "backend/ai/tools/registry.py")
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
    exec_path = os.path.join(ACTIVE_CODE_ROOT, "backend/ai/executor.py")
    with open(exec_path, "r", encoding="utf-8") as f:
        exec_tree = ast.parse(f.read())

    for node in exec_tree.body:
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            if node.target.id in ("_TOOL_REQUIRED_PERMISSION", "_TOOL_CAPABILITY_MAP"):
                assert not isinstance(
                    node.value, ast.Dict
                ), f"{node.target.id} in executor.py must not be a secondary hardcoded dict literal!"

    # 4. Finding 1 check: ai_tools.py must NOT contain top-level dict literals for TOOL_SCHEMA_MAP / TOOL_OUTPUT_SCHEMA_MAP
    ai_tools_path = os.path.join(ACTIVE_CODE_ROOT, "backend/schemas/ai_tools.py")
    with open(ai_tools_path, "r", encoding="utf-8") as f:
        ai_tools_tree = ast.parse(f.read())

    for node in ai_tools_tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in (
                    "TOOL_SCHEMA_MAP",
                    "TOOL_OUTPUT_SCHEMA_MAP",
                ):
                    raise AssertionError(
                        f"{target.id} in backend/schemas/ai_tools.py must not be a manual assignment!"
                    )
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            if node.target.id in ("TOOL_SCHEMA_MAP", "TOOL_OUTPUT_SCHEMA_MAP"):
                raise AssertionError(
                    f"{node.target.id} in backend/schemas/ai_tools.py must not be a manual annotated assignment!"
                )

    # 5. Finding 1 check: core.py _validate_tool_call must NOT import TOOL_SCHEMA_MAP
    core_path = os.path.join(ACTIVE_CODE_ROOT, "backend/ai/agent/core.py")
    with open(core_path, "r", encoding="utf-8") as f:
        core_tree = ast.parse(f.read())

    validate_fn = next(
        n
        for n in ast.walk(core_tree)
        if isinstance(n, ast.FunctionDef) and n.name == "_validate_tool_call"
    )
    for node in ast.walk(validate_fn):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                assert (
                    alias.name != "TOOL_SCHEMA_MAP"
                ), "_validate_tool_call in core.py must use tool_registry directly, not TOOL_SCHEMA_MAP!"

    print("  -> CONFIRMED: AST checks passed across base.py, registry.py, executor.py, ai_tools.py, and core.py.")


def verify_catalog_and_jsonschema_equivalence() -> None:
    print("\n[2] Auditing Unified ToolCatalog Contracts & JSON Schema <-> Pydantic Equivalence...")
    assert len(CORE_TOOL_DEFINITIONS) == 32
    assert len(ALIAS_TOOL_DEFINITIONS) == 3
    assert len(EXTRA_TOOL_DEFINITIONS) == 4
    assert len(ALL_CATALOG_DEFINITIONS) == 39
    assert len(tool_registry.all()) == 32
    assert len(tool_registry.all_executable()) == 39
    assert TOOL_SCHEMA_MAP == tool_registry.input_schema_map()
    assert TOOL_OUTPUT_SCHEMA_MAP == tool_registry.output_schema_map()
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

    # Finding 2: Verify jsonschema.validate <-> input_schema.model_validate equivalence
    equivalence_cases = [
        ("create_patient", {"patient_name": "أحمد محمد", "phone": "01012345678", "age": 30, "gender": "invalid"}, False),
        ("create_patient", {"patient_name": "أحمد محمد", "phone": "01012345678", "age": 30, "gender": "male"}, True),
        ("create_patient", {"patient_name": "أحمد محمد", "phone": "01012345678", "age": 30, "gender": None}, True),
        ("add_treatment_voice", {"patient_name": "أحمد محمد", "procedure": "حشو عصب", "cost": -5}, False),
        ("add_treatment_voice", {"patient_name": "أحمد محمد", "procedure": "حشو عصب", "cost": 0}, True),
        ("add_treatment_voice", {"patient_name": "أحمد محمد", "procedure": "حشو عصب", "cost": None}, True),
        ("add_treatment", {"patient_name": "أحمد محمد", "procedure": "حشو عصب", "cost": -5}, False),
        ("add_treatment", {"patient_name": "أحمد محمد", "procedure": "حشو عصب", "cost": None}, True),
        ("create_payment", {"patient_name": "أحمد محمد", "amount": 0}, False),
        ("create_payment", {"patient_name": "أحمد محمد", "amount": -10}, False),
        ("create_payment", {"patient_name": "أحمد محمد", "amount": None}, False),
        ("create_payment", {"patient_name": "أحمد محمد", "amount": 250}, True),
    ]
    for tool_name, payload, expected_valid in equivalence_cases:
        tool_obj = tool_registry.get(tool_name)
        js_params = tool_obj.to_schema()["function"]["parameters"]
        try:
            tool_obj.input_schema.model_validate(payload)
            pyd_ok = True
        except ValidationError:
            pyd_ok = False
        try:
            jsonschema.validate(payload, js_params)
            js_ok = True
        except jsonschema.ValidationError:
            js_ok = False
        assert pyd_ok is expected_valid and js_ok is expected_valid, (
            f"Equivalence failure on {tool_name} {payload}: pydantic={pyd_ok}, jsonschema={js_ok}, expected={expected_valid}"
        )

    assert set(UNAVAILABLE_PHANTOM_TOOLS.keys()) == {
        "add_expense",
        "update_patient_record",
        "get_working_hours",
    }
    for phantom_name in UNAVAILABLE_PHANTOM_TOOLS:
        assert tool_registry.get(phantom_name) is None
        assert tool_registry.is_unavailable_tool(phantom_name) is True

    print("  -> CONFIRMED: All 39 executable contracts, JSON Schema equivalence cases, and 3 phantom records verified.")


def verify_negative_mutations() -> None:
    print("\n[3] Running 8 Negative Mutation Checks (Strict try/except/else)...")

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

    # Mutation 7: Published JSON Schema for create_patient must reject invalid gender enum
    cp_js = tool_registry.get("create_patient").to_schema()["function"]["parameters"]
    try:
        jsonschema.validate(
            {"patient_name": "أحمد محمد", "phone": "01012345678", "age": 30, "gender": "invalid"},
            cp_js,
        )
    except jsonschema.ValidationError:
        print("  -> PASSED Mutation 7: Published JSON Schema rejected create_patient gender='invalid'.")
    else:
        raise AssertionError("Mutation 7 FAILED: Published JSON Schema accepted gender='invalid'!")

    # Mutation 8: Published JSON Schema for add_treatment_voice must reject negative cost
    at_js = tool_registry.get("add_treatment_voice").to_schema()["function"]["parameters"]
    try:
        jsonschema.validate(
            {"patient_name": "أحمد محمد", "procedure": "حشو عصب", "cost": -5},
            at_js,
        )
    except jsonschema.ValidationError:
        print("  -> PASSED Mutation 8: Published JSON Schema rejected add_treatment_voice cost=-5.")
    else:
        raise AssertionError("Mutation 8 FAILED: Published JSON Schema accepted cost=-5!")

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
    print("=== T007 AUTOMATED VERIFICATION (REVISION 2): UNIFIED TOOL CATALOG, SCHEMAS & A02 BRANCH ===")
    report_path = os.path.join(
        ACTIVE_CODE_ROOT, "docs/product/ai-assistant/tasks/results/T007.md"
    )
    assert os.path.isfile(report_path), f"Missing T007 delivery report: {report_path}"
    with open(report_path, "r", encoding="utf-8") as f:
        report_text = f.read()
    assert "# تقرير تسليم المهمة T007" in report_text
    assert "9ebde74b" in report_text
    assert APPROVED_EXTENSION_NAMES == frozenset()

    verify_branch_separation_and_lineage()
    verify_static_ast()
    verify_catalog_and_jsonschema_equivalence()
    verify_negative_mutations()

    print("\n=== ALL T007 VERIFICATION CHECKS & 8 NEGATIVE MUTATIONS PASSED (EXIT CODE: 0) ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
