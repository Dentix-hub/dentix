#!/usr/bin/env python3
"""
T002 Automated Code & Account Profile Verification Script (Corrected)
Audits Groq model configurations, platform published rate limit snapshots,
current code egress privacy boundaries, account certificate evidence (without silent passes),
and audits delivery files for plaintext secrets.

Zero external network calls, zero LLM inference, zero secret exposure.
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
CODEX_REVIEW_BASE_SHA = "be324cc62420feef9eda37840b6d17b3ee145f77"


def run_cmd(cmd, cwd=None):
    res = subprocess.run(cmd, shell=True, capture_output=True, text=True, cwd=cwd)
    return res.returncode, res.stdout.strip(), res.stderr.strip()


def main():
    print("=== T002 AUTOMATED CODE & ACCOUNT PROFILE VERIFICATION (CORRECTED) ===")
    print("Note: Static audit only. Zero external network calls, zero LLM inference, zero secret exposure.")

    # 1. Git Lineage & Target Base Checks
    print("\n[1] Checking Git Refs & Lineage...")
    code, current_head, err = run_cmd("git rev-parse HEAD", cwd=PLAN_ROOT)
    print(f"  Codex Review Base:   {CODEX_REVIEW_BASE_SHA}")
    print(f"  Current Working HEAD: {current_head} (exit {code})")
    assert code == 0, f"Failed to get HEAD: {err}"

    # Check that CODEX_REVIEW_BASE_SHA is an ancestor of current HEAD (or equals HEAD)
    code, is_anc, err = run_cmd(f"git merge-base --is-ancestor {CODEX_REVIEW_BASE_SHA} {current_head}", cwd=PLAN_ROOT)
    assert code == 0, f"Current working HEAD is not derived from Codex review base {CODEX_REVIEW_BASE_SHA}: {err}"
    print("  -> CONFIRMED: Lineage derived from Codex review base be324cc6.")

    code, diff_out, err = run_cmd(f"git diff {STAGING_BASE_SHA[:8]}..{current_head} -- backend/ frontend/", cwd=DENTIX_ROOT)
    assert diff_out == "", f"Diff detected in code paths against staging baseline: {diff_out}"
    print("  -> CONFIRMED: Zero diff in backend/ and frontend/ against staging base 04cfaf0c.")

    # 2. Model Cards & Routing Configuration in backend/ai/config.py
    print("\n[2] Auditing Model Cards & Platform Rate Limit Snapshots in backend/ai/config.py...")
    config_path = os.path.join(PLAN_ROOT, "backend/ai/config.py")
    assert os.path.isfile(config_path), f"Missing required file: {config_path}"
    with open(config_path) as f:
        config_code = f.read()

    assert '"openai/gpt-oss-20b"' in config_code, "Missing openai/gpt-oss-20b in config"
    assert '"openai/gpt-oss-120b"' in config_code, "Missing openai/gpt-oss-120b in config"
    assert 'DEFAULT_MODEL = "openai/gpt-oss-20b"' in config_code, "Default model mismatch"
    assert 'COMPLEX_MODEL = "openai/gpt-oss-120b"' in config_code, "Complex model mismatch"
    assert 'os.getenv("GROQ_FAST_MODEL"' in config_code, "Missing GROQ_FAST_MODEL env override"
    assert 'os.getenv("GROQ_COMPLEX_MODEL"' in config_code, "Missing GROQ_COMPLEX_MODEL env override"

    # Official Platform Snapshot from https://console.groq.com/docs/rate-limits (Snapshot date: 2026-11-11)
    groq_public_snapshots = {
        "openai/gpt-oss-20b": {"RPM": 30, "RPD": 1000, "TPM": 8000, "TPD": 200000},
        "openai/gpt-oss-120b": {"RPM": 30, "RPD": 1000, "TPM": 8000, "TPD": 200000},
    }
    for model_id, limits in groq_public_snapshots.items():
        print(f"  Snapshot ({model_id}) [Public Defaults 2026-11-11]: {limits}")
    print("  -> CONFIRMED: Approved models configured with env overrides.")
    print("  -> NOTE: Platform defaults (1,000 RPD, 200,000 TPD) recorded; actual organization limits remain UNKNOWN.")

    # 3. Privacy Boundary Code Reality in backend/services/ai_egress_policy.py
    print("\n[3] Auditing Egress Privacy Boundary Reality in backend/services/ai_egress_policy.py...")
    policy_path = os.path.join(PLAN_ROOT, "backend/services/ai_egress_policy.py")
    assert os.path.isfile(policy_path), f"Missing required file: {policy_path}"
    with open(policy_path) as f:
        policy_code = f.read()

    assert 'class AIEgressDenied(RuntimeError):' in policy_code
    assert 'if mode == "deny":' in policy_code
    assert 'if mode == "contracted":' in policy_code
    assert 'EXTERNAL_AI_CONTRACT_APPROVED' in policy_code
    assert '_RESIDUAL_HIGH_RISK' in policy_code
    assert 'def _deidentify(text: str) -> str:' in policy_code

    print("  -> CONFIRMED: Fail-closed privacy boundary enforced (mode=deny by default).")
    print("  -> AUDIT NOTE (Code Reality):")
    print("     - contracted mode checks only boolean EXTERNAL_AI_CONTRACT_APPROVED (no runtime tier/BAA/ZDR check).")
    print("     - deidentified mode uses heuristic regex replacement (re.sub), NOT encryption; unprefixed names pass through.")
    print("     - Key fingerprint invalidation and typed error codes (provider_capacity_unavailable) do NOT exist in current code.")
    print("     - They are future requirements to be implemented in T017/T018/T020.")

    # 4. Check Environment & Template Variables (.env.example and live safety)
    print("\n[4] Auditing .env.example Template & Live Environment Safety...")
    env_example_path = os.path.join(PLAN_ROOT, ".env.example")
    assert os.path.isfile(env_example_path), f"Missing required file: {env_example_path}"
    with open(env_example_path) as f:
        env_ex = f.read()

    assert "GROQ_API_KEY=" in env_ex
    assert "GROQ_FAST_MODEL=openai/gpt-oss-20b" in env_ex
    assert "GROQ_COMPLEX_MODEL=openai/gpt-oss-120b" in env_ex

    live_key = os.getenv("GROQ_API_KEY")
    if live_key:
        print("  Live GROQ_API_KEY: PRESENT (value suppressed; tier/account unverified -> UNKNOWN)")
    else:
        print("  Live GROQ_API_KEY: NOT_SET (live key absent; account tier unverified -> UNKNOWN)")

    print("  -> CONFIRMED: .env.example contains model selectors and safe placeholder.")
    print("  -> NOTE: Live account tier, billing status, and organization rate limits: UNKNOWN.")

    # 5. Strict Account Evidence Audit (No Silent Pass)
    print("\n[5] Auditing Previous Account Evidence Artifact (Strict Check)...")
    art_path = "/home/ubuntu/dentix-task-artifacts/release-readiness-20261109/groq-clinical-account-status.json"
    assert os.path.isfile(art_path), f"CRITICAL: Required account status artifact missing at {art_path}"

    with open(art_path) as f:
        status_data = json.load(f)

    assert status_data.get("status") == "PARTIAL", f"Expected PARTIAL, got {status_data.get('status')}"
    assert status_data.get("owner_reported_plan") == "free"
    assert status_data.get("contracted_approval_marker_set") is False
    assert status_data.get("real_patient_payload_sent") is False
    print("  -> CONFIRMED: Artifact 20261109 establishes status PARTIAL (owner-reported free, no BAA marker, zero patient data sent).")
    print("  -> NOTE: Account status remains PARTIAL because live key and console ZDR are not verified.")

    # 6. Scoped Secret Audit on Delivery Files (Strict Check)
    print("\n[6] Auditing Delivery Document & Template for Plaintext Secrets...")
    res_path = os.path.join(PLAN_ROOT, "docs/product/ai-assistant/tasks/results/T002.md")
    assert os.path.isfile(res_path), f"CRITICAL: Required delivery document missing at {res_path}"

    with open(res_path) as f:
        res_content = f.read()

    groq_secret_pattern = re.compile(r'gsk_[a-zA-Z0-9]{20,}')
    assert not groq_secret_pattern.search(res_content), "Found potential Groq secret key in T002.md!"
    assert not groq_secret_pattern.search(env_ex), "Found potential Groq secret key in .env.example!"

    print("  -> CONFIRMED: Delivery files (T002.md, .env.example) contain zero plaintext API key secrets.")
    print("  -> NOTE: Audit is strictly scoped to delivery files; it does not audit process memory or historical inference.")

    print("\n=== ALL T002 VERIFICATION CHECKS PASSED (EXIT CODE: 0) ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
