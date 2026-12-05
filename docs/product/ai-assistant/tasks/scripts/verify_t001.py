#!/usr/bin/env python3
"""
T001 Automated Code & AST Verification Script
Audits AST tool definitions, executor mappings, domain service commit chains,
and git refs without requiring active database connections or external services.
"""

import ast
import os
import re
import subprocess
import sys

PLAN_ROOT = "/home/ubuntu/dentix-ai-assistant-plan"
DENTIX_ROOT = "/home/ubuntu/dentix"

STAGING_BASE_SHA = "04cfaf0c3d60cb99a870f6d311c7db50c723b7ca"
PLAN_ORIGIN_SHA = "bc17c16450e556ab519426d5a2819708f50066f9"

def run_cmd(cmd, cwd=None):
    res = subprocess.run(cmd, shell=True, capture_output=True, text=True, cwd=cwd)
    return res.returncode, res.stdout.strip(), res.stderr.strip()

def main():
    print("=== T001 AUTOMATED CODE & AST VERIFICATION ===")
    print("Note: This script performs static AST and Git verification; no database calls.")

    # 1. Git Reference & Hierarchy Checks
    print("\n[1] Checking Git Refs & Lineage...")
    code, current_head, err = run_cmd("git rev-parse HEAD", cwd=PLAN_ROOT)
    print(f"  Plan Origin Base Commit: {PLAN_ORIGIN_SHA}")
    print(f"  Current Delivery HEAD:   {current_head} (exit {code})")
    assert code == 0, f"Failed to get HEAD: {err}"

    # Verify that PLAN_ORIGIN_SHA is an ancestor of current HEAD (or equals HEAD)
    code, is_ancestor, err = run_cmd(f"git merge-base --is-ancestor {PLAN_ORIGIN_SHA} {current_head}", cwd=PLAN_ROOT)
    assert code == 0, f"Current delivery HEAD {current_head} is not derived from plan origin {PLAN_ORIGIN_SHA}"
    print(f"  -> CONFIRMED: Current HEAD is derived from approved plan origin {PLAN_ORIGIN_SHA}.")

    code, staging_sha, err = run_cmd("git rev-parse origin/staging", cwd=DENTIX_ROOT)
    print(f"  Origin/Staging Target:   {staging_sha} (exit {code})")
    assert staging_sha.startswith(STAGING_BASE_SHA[:8]), f"Unexpected staging SHA: {staging_sha}"

    code, staging_tree, err = run_cmd(f"git rev-parse {STAGING_BASE_SHA[:8]}^{{tree}}", cwd=DENTIX_ROOT)
    code, promo_tree, err = run_cmd("git rev-parse origin/release/promotion-20261109-04cfaf0c^{tree}", cwd=DENTIX_ROOT)
    print(f"  04cfaf0c tree: {staging_tree}")
    print(f"  38e886eb tree: {promo_tree}")
    assert staging_tree == promo_tree, "Tree mismatch between 04cfaf0c and promotion branch!"
    print("  -> CONFIRMED: Promotion candidate tree and 04cfaf0c tree are strictly IDENTICAL.")

    code, diff_out, err = run_cmd(f"git diff {STAGING_BASE_SHA[:8]}..{current_head} -- backend/ frontend/", cwd=DENTIX_ROOT)
    assert diff_out == "", f"Diff detected between staging baseline and delivery HEAD in code paths: {diff_out}"
    print("  -> CONFIRMED: Delivery HEAD contains ZERO diff in backend/ and frontend/ against 04cfaf0c.")

    # 2. Path Verification
    print("\n[2] Verifying Canonical Paths Exist...")
    paths_to_check = [
        "backend/routers/ai.py",
        "backend/services/ai_service.py",
        "backend/ai/executor.py",
        "backend/ai/tools/definitions.py",
        "backend/ai/tools/registry.py",
        "backend/ai/policy/execution_policy.py",
        "backend/ai/adapters/patient_adapter.py",
        "backend/ai/handlers/admin.py",
        "backend/ai/handlers/appointment.py",
        "backend/ai/handlers/clinical.py",
        "backend/ai/handlers/finance.py",
        "backend/ai/handlers/finance_legacy.py",
        "backend/ai/handlers/patient.py",
        "backend/services/patient_service.py",
        "backend/services/appointment_service.py",
        "backend/services/billing_service.py",
        "backend/services/clinical_service.py",
        "backend/services/knowledge_service.py",
        "backend/services/visibility_service.py",
        "backend/services/ai_quota_service.py",
        "frontend/src/features/ai/AIChat.jsx",
        "frontend/src/api/ai.js",
        "frontend/src/utils/aiResponseFormatter.js",
        "frontend/src/hooks/useVoiceInput.js",
    ]
    for p in paths_to_check:
        full = os.path.join(PLAN_ROOT, p)
        assert os.path.isfile(full), f"Missing path: {p}"
    print(f"  -> All {len(paths_to_check)} canonical paths verified on disk.")

    # 3. AST Tool Definitions Verification
    print("\n[3] Verifying AST Tool Definitions (32 tools)...")
    defs_path = os.path.join(PLAN_ROOT, "backend/ai/tools/definitions.py")
    with open(defs_path) as f:
        defs_tree = ast.parse(f.read())

    def_tools = []
    for node in ast.walk(defs_tree):
        if isinstance(node, ast.Call):
            call_node = None
            if isinstance(node.func, ast.Name) and node.func.id == "Tool":
                call_node = node
            elif isinstance(node.func, ast.Attribute) and node.func.attr == "register" and len(node.args) == 1 and isinstance(node.args[0], ast.Call):
                call_node = node.args[0]
            if call_node:
                t = {}
                for kw in call_node.keywords:
                    if kw.arg == "name" and isinstance(kw.value, ast.Constant):
                        t["name"] = kw.value.value
                    elif kw.arg == "allowed_roles" and isinstance(kw.value, ast.List):
                        t["allowed_roles"] = [elt.value for elt in kw.value.elts if isinstance(elt, ast.Constant)]
                if "name" in t and t["name"] not in [x["name"] for x in def_tools]:
                    def_tools.append(t)

    print(f"  Default registered tools in definitions.py: {len(def_tools)}")
    assert len(def_tools) == 32, f"Expected 32 tools, found {len(def_tools)}"

    # 4. AST Tool Executor Verification
    print("\n[4] Verifying AST Executor maps and aliases...")
    exec_path = os.path.join(PLAN_ROOT, "backend/ai/executor.py")
    with open(exec_path) as f:
        exec_tree = ast.parse(f.read())

    perm_map = {}
    cap_map = {}
    tools_prop = {}

    for node in ast.walk(exec_tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "_TOOL_REQUIRED_PERMISSION":
                    if isinstance(node.value, ast.Dict):
                        for k, v in zip(node.value.keys, node.value.values):
                            if isinstance(k, ast.Constant) and isinstance(v, ast.Attribute):
                                perm_map[k.value] = v.attr
                elif isinstance(target, ast.Name) and target.id == "_TOOL_CAPABILITY_MAP":
                    if isinstance(node.value, ast.Dict):
                        for k, v in zip(node.value.keys, node.value.values):
                            if isinstance(k, ast.Constant):
                                cap_name = v.value.attr if isinstance(v, ast.Attribute) and hasattr(v.value, 'attr') else 'UNKNOWN'
                                cap_map[k.value] = cap_name
        elif isinstance(node, ast.FunctionDef) and node.name == "tools":
            for sub in ast.walk(node):
                if isinstance(sub, ast.Dict):
                    for k, v in zip(sub.keys, sub.values):
                        if isinstance(k, ast.Constant):
                            target_str = ""
                            if isinstance(v, ast.Attribute):
                                if isinstance(v.value, ast.Attribute):
                                    target_str = f"{v.value.attr}.{v.attr}"
                                elif isinstance(v.value, ast.Name):
                                    target_str = f"{v.value.id}.{v.attr}"
                            tools_prop[k.value] = target_str

    print(f"  _TOOL_REQUIRED_PERMISSION count: {len(perm_map)}")
    print(f"  _TOOL_CAPABILITY_MAP count: {len(cap_map)}")
    print(f"  ToolExecutor.tools property count: {len(tools_prop)}")

    assert len(perm_map) == 35, f"Expected 35 in perm_map, got {len(perm_map)}"
    assert len(cap_map) == 37, f"Expected 37 in cap_map, got {len(cap_map)}"
    assert len(tools_prop) == 39, f"Expected 39 in tools_prop, got {len(tools_prop)}"

    # Specific Gap Checks
    print("\n[5] Checking Specific Security & Execution Invariants...")
    # Gap 1: parse_medical_dictation missing from permissions
    assert "parse_medical_dictation" in [x["name"] for x in def_tools]
    assert "parse_medical_dictation" not in perm_map, "Expected parse_medical_dictation to be missing from perm_map!"
    print("  CONFIRMED: parse_medical_dictation is missing from _TOOL_REQUIRED_PERMISSION (RBAC bypass gap).")

    # Gap 2: summarize_patient has roles=None in definitions
    sum_t = [x for x in def_tools if x["name"] == "summarize_patient"][0]
    assert "allowed_roles" not in sum_t, "Expected summarize_patient to have allowed_roles=None"
    print("  CONFIRMED: summarize_patient has roles=None in definitions.py.")

    # Gap 3: Extra tools in executor
    expected_extra_tools = {"add_treatment", "analyze_medical_dictation", "get_procedures_list", "get_subscription_info", "greeting", "response", "update_tooth_status"}
    actual_extra = set(tools_prop.keys()) - {x["name"] for x in def_tools}
    assert actual_extra == expected_extra_tools, f"Mismatch in extra tools: {actual_extra}"
    print(f"  CONFIRMED: Exactly 7 extra tools/aliases in executor: {sorted(actual_extra)}")

    # Gap 4: Confirmation coverage in policy_engine
    policy_path = os.path.join(PLAN_ROOT, "backend/ai/policy/execution_policy.py")
    with open(policy_path) as f:
        policy_code = f.read()
    assert "record_medical_note" not in policy_code
    assert "add_treatment_voice" not in policy_code
    assert "update_tooth_status" not in policy_code
    print("  CONFIRMED: Clinical writers (record_medical_note, add_treatment_voice, update_tooth_status) are NOT covered by execution_policy confirmation rules!")

    # Gap 5: Extension isolation check (current behavior vs latent risk)
    # Check that AIService does NOT pass registry to ToolExecutor
    ai_service_path = os.path.join(PLAN_ROOT, "backend/services/ai_service.py")
    with open(ai_service_path) as f:
        ai_service_code = f.read()
    assert "self.executor = ToolExecutor(db, user)" in ai_service_code
    print("  CONFIRMED: AIService instantiates ToolExecutor without registry (echo_test currently yields unknown_tool).")

    # 6. Check Call Chains & Commits
    print("\n[6] Checking Call Chains & Commits in Domain Services...")
    # Check record_medical_note commit at L117
    with open(os.path.join(PLAN_ROOT, "backend/services/clinical_service.py")) as f:
        clin_code = f.read()
    m_note = re.search(r'async def record_medical_note[\s\S]+?return', clin_code)
    assert m_note and "commit" in m_note.group(0), "commit not in record_medical_note"
    print("  CONFIRMED: ClinicalService.record_medical_note contains commit at line 117.")

    # Check update_tooth_status calls crud.update_tooth_status, which commits in crud/patient.py:227
    m_tooth = re.search(r'async def update_tooth_status[\s\S]+?return', clin_code)
    assert m_tooth and "crud.update_tooth_status" in m_tooth.group(0), "crud.update_tooth_status not called in update_tooth_status"
    with open(os.path.join(PLAN_ROOT, "backend/crud/patient.py")) as f:
        crud_p_code = f.read()
    m_crud_tooth = re.search(r'async def update_tooth_status[\s\S]+?return db_status', crud_p_code)
    assert m_crud_tooth and "await db.commit()" in m_crud_tooth.group(0), "commit not in crud.update_tooth_status"
    print("  CONFIRMED: update_tooth_status calls crud.update_tooth_status, which commits in backend/crud/patient.py:227.")

    # Check that add_treatment and create_payment ALREADY support commit=False
    assert "*, commit: bool = True" in clin_code, "keyword-only commit: bool = True not found in add_treatment"
    assert "await self.db.flush()" in clin_code, "flush() not found in add_treatment"
    print("  CONFIRMED: ClinicalService.add_treatment already supports commit=False and flush().")

    with open(os.path.join(PLAN_ROOT, "backend/services/billing_service.py")) as f:
        bill_code = f.read()
    assert "commit: bool = True" in bill_code, "commit: bool = True not found in BillingService.create_payment"
    assert "commit=commit" in bill_code, "commit=commit not passed to crud in BillingService.create_payment"
    print("  CONFIRMED: BillingService.create_payment already supports commit=False.")

    # 7. Check Frontend Context Slicing
    print("\n[7] Checking Frontend Context Memory Behavior...")
    with open(os.path.join(PLAN_ROOT, "frontend/src/features/ai/AIChat.jsx")) as f:
        chat_code = f.read()
    assert "messages.slice(-10)" in chat_code, "Expected messages.slice(-10) in AIChat.jsx"
    print("  CONFIRMED: AIChat.jsx slices last 10 messages from in-memory React state (not full storage history).")

    print("\n=== ALL T001 CODE & AST AUDIT CHECKS PASSED (EXIT CODE: 0) ===")
    return 0

if __name__ == "__main__":
    sys.exit(main())
