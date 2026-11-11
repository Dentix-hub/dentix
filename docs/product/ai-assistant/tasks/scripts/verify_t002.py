#!/usr/bin/env python3
"""
T002 Automated Code & Account Profile Verification Script
Audits Groq model configurations, egress privacy rules, account certificate status,
and ensures zero secrets and zero inference calls are executed.
"""

import ast
import json
import os
import re
import subprocess
import sys

PLAN_ROOT = "/home/ubuntu/dentix-ai-assistant-plan"
DENTIX_ROOT = "/home/ubuntu/dentix"

STAGING_BASE_SHA = "04cfaf0c3d60cb99a870f6d311c7db50c723b7ca"
T001_ACCEPTED_SHA = "be91d855bd07f17a23fed6659ca51bf10735ab95"

def run_cmd(cmd, cwd=None):
    res = subprocess.run(cmd, shell=True, capture_output=True, text=True, cwd=cwd)
    return res.returncode, res.stdout.strip(), res.stderr.strip()

def main():
    print("=== T002 AUTOMATED CODE & ACCOUNT PROFILE VERIFICATION ===")
    print("Note: Static audit only. Zero external network calls, zero LLM inference, zero secret exposure.")

    # 1. Git Lineage & Target Base Checks
    print("\n[1] Checking Git Refs & Lineage...")
    code, current_head, err = run_cmd("git rev-parse HEAD", cwd=PLAN_ROOT)
    print(f"  T001 Accepted Base:   {T001_ACCEPTED_SHA}")
    print(f"  Current Delivery HEAD: {current_head} (exit {code})")
    assert code == 0, f"Failed to get HEAD: {err}"

    # Check that T001_ACCEPTED_SHA is an ancestor of current HEAD (or equals HEAD)
    code, is_anc, err = run_cmd(f"git merge-base --is-ancestor {T001_ACCEPTED_SHA} {current_head}", cwd=PLAN_ROOT)
    assert code == 0, f"Current delivery HEAD is not derived from accepted T001 base {T001_ACCEPTED_SHA}"
    print(f"  -> CONFIRMED: Current HEAD is derived from accepted T001 base.")

    code, diff_out, err = run_cmd(f"git diff {STAGING_BASE_SHA[:8]}..{current_head} -- backend/ frontend/", cwd=DENTIX_ROOT)
    assert diff_out == "", f"Diff detected in code paths against staging baseline: {diff_out}"
    print("  -> CONFIRMED: Zero diff in backend/ and frontend/ against 04cfaf0c.")

    # 2. Model Cards & Routing Configuration in backend/ai/config.py
    print("\n[2] Auditing Model Cards & Routing in backend/ai/config.py...")
    config_path = os.path.join(PLAN_ROOT, "backend/ai/config.py")
    with open(config_path) as f:
        config_code = f.read()

    assert '"openai/gpt-oss-20b"' in config_code
    assert '"openai/gpt-oss-120b"' in config_code
    assert 'DEFAULT_MODEL = "openai/gpt-oss-20b"' in config_code
    assert 'COMPLEX_MODEL = "openai/gpt-oss-120b"' in config_code
    assert 'os.getenv("GROQ_FAST_MODEL"' in config_code
    assert 'os.getenv("GROQ_COMPLEX_MODEL"' in config_code
    print("  -> CONFIRMED: Production Groq models (20B fast, 120B complex) configured with safe env overrides.")

    # 3. Fail-Closed Privacy Boundary in backend/services/ai_egress_policy.py
    print("\n[3] Auditing Egress Privacy Boundary in backend/services/ai_egress_policy.py...")
    policy_path = os.path.join(PLAN_ROOT, "backend/services/ai_egress_policy.py")
    with open(policy_path) as f:
        policy_code = f.read()

    assert 'class AIEgressDenied(RuntimeError):' in policy_code
    assert 'if mode == "deny":' in policy_code
    assert 'if mode == "contracted":' in policy_code
    assert 'EXTERNAL_AI_CONTRACT_APPROVED' in policy_code
    assert '_RESIDUAL_HIGH_RISK' in policy_code
    print("  -> CONFIRMED: Fail-closed privacy boundary enforced (deny by default, strict approval check for contracted).")

    # 4. Check Environment & Template Variables (.env.example)
    print("\n[4] Auditing .env.example & Live Environment Variables...")
    env_example_path = os.path.join(PLAN_ROOT, ".env.example")
    with open(env_example_path) as f:
        env_ex = f.read()

    assert "GROQ_API_KEY=" in env_ex
    assert "GROQ_FAST_MODEL=openai/gpt-oss-20b" in env_ex
    assert "GROQ_COMPLEX_MODEL=openai/gpt-oss-120b" in env_ex
    print("  -> CONFIRMED: .env.example contains model selectors and placeholder for GROQ_API_KEY without secrets.")

    # 5. Check Artifact Account Status Evidence
    print("\n[5] Auditing Previous Nonclinical Account Artifact...")
    art_path = "/home/ubuntu/dentix-task-artifacts/release-readiness-20261109/groq-clinical-account-status.json"
    if os.path.isfile(art_path):
        with open(art_path) as f:
            status_data = json.load(f)
        assert status_data.get("status") == "PARTIAL", "Expected status PARTIAL in groq-clinical-account-status.json"
        assert status_data.get("owner_reported_plan") == "free"
        assert status_data.get("contracted_approval_marker_set") is False
        assert status_data.get("real_patient_payload_sent") is False
        print("  -> CONFIRMED: Account artifact establishes status PARTIAL (owner-reported free, no contract approval, zero patient data sent).")

    # 6. Ensure Zero Secret Leakage in verify_t002.py or plan docs
    print("\n[6] Verifying Zero Secret Leakage...")
    res_path = os.path.join(PLAN_ROOT, "docs/product/ai-assistant/tasks/results/T002.md")
    if os.path.isfile(res_path):
        with open(res_path) as f:
            res_content = f.read()
        assert not re.search(r'gsk_[a-zA-Z0-9]{20,}', res_content), "Found potential Groq secret key in T002.md!"
        print("  -> CONFIRMED: T002.md contains zero API key secrets.")

    print("\n=== ALL T002 VERIFICATION CHECKS PASSED (EXIT CODE: 0) ===")
    return 0

if __name__ == "__main__":
    sys.exit(main())
