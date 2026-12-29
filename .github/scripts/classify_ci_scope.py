#!/usr/bin/env python3
"""
DENTIX CI Scope Classifier
Deterministic change classifier for selective PR CI execution.

Inputs:
  - Event type (github.event_name)
  - Target branch / ref
  - Source branch for pull requests
  - Git commit range / diff against base
  - Optional PR labels (CLI or JSON)

Outputs JSON with boolean classification flags.

Safety model:
  1. Protected-branch pushes are post-merge CD handoffs; expensive CI already ran
     at the protected PR boundary, so they do not repeat the suite.
  2. A validated production promotion reuses the tested staging tree instead of
     rerunning the same suite. Trusted sources are direct staging and the tightly
     governed release/promotion-* reconciliation branch family. A HIGH_RISK label
     can explicitly force a fresh full validation when needed.
  3. workflow_dispatch always forces full validation.
  4. HIGH_RISK labels force full validation.
  5. Closed-list structural surfaces (models/schema lineage, shared API/session,
     core security, migrations, governance) always force full validation.
  6. Token-aware keyword scanning catches high-risk source paths without unsafe
     substring matches (for example, ``AuthorCard`` is not authentication).
  7. Clinical UI remains STANDARD unless a clinical-semantics token is present.
  8. Unrecognized paths and an empty/unavailable diff force full validation.
"""

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Set, Union


# ---------------------------------------------------------------------------
# Token-aware high-risk scanning. Keywords are matched on normalized path-token
# boundaries, not arbitrary substrings.
# ---------------------------------------------------------------------------
HIGH_RISK_KEYWORDS_AUTH = [
    "auth", "login", "logout", "password", "credential", "jwt", "token",
    "session", "cookie", "oauth", "rbac", "permission", "role",
    "super_admin", "superadmin", "impersonate", "impersonation",
]
HIGH_RISK_KEYWORDS_TENANCY = [
    "tenant", "rls", "idor", "bola", "row_level", "row-level",
    "cross_tenant", "cross-tenant", "child_tenant", "child-tenant",
    "tenant_scope", "tenant-scope", "tenant_context", "tenant-context",
]
HIGH_RISK_KEYWORDS_FINANCE = [
    "finance", "financial", "financials", "expense", "expenses", "invoice",
    "invoices", "payment", "payments", "billing", "pricing", "commission",
    "commissions", "ledger", "transaction", "transactions", "cost_engine",
    "payroll", "salary", "salaries", "refund", "refunds", "accrual",
    "cash_reporting",
]
HIGH_RISK_KEYWORDS_MIGRATION = [
    "alembic", "migration", "migrations",
]
HIGH_RISK_KEYWORDS_SECURITY = [
    "security", "sanitizer", "vulnerability", "vulnerabilities", "bandit",
    "secret_service", "security_service", "security_event",
    "security_header", "security_panel",
]
HIGH_RISK_KEYWORDS_CLINICAL_SEMANTICS = [
    "notation", "fdi", "universal_notation",
    "treatment_plan", "condition_type", "tooth_identity",
    "tooth_types", "procedure_layers",
]
HIGH_RISK_KEYWORDS_CONTAINER = [
    "dockerfile", "docker-compose", "dockerignore",
    "gunicorn", "entrypoint",
]
HIGH_RISK_KEYWORDS_GOVERNANCE = [
    ".github/workflows/", ".github/scripts/",
    ".github/rulesets/",
    "ruff.toml", ".pre-commit-config",
]

# Explicit service/domain routing for PR-01 (T-003): maps the 8 core services + AI
# to their relevant PostgreSQL CI suites so changes never skip DB verification.
SERVICE_KEYWORDS_ACCOUNTING = [
    "accounting", "finance_parity", "finance_report", "finance_summary",
    "patient_account_adjustment", "ledger", "financial", "financials",
    "financial_intent", "reporting", "payroll", "salary", "salaries",
    "refund", "refunds", "patient_position", "patient_adjustments",
    "restore", "restore_epoch",
]
SERVICE_KEYWORDS_INVENTORY = [
    "inventory", "stock_item", "stock_movement", "material_session",
    "material_category", "material_categories", "warehouse", "batch",
]
SERVICE_KEYWORDS_LAB = [
    "lab", "labs", "lab_order", "lab_payment", "lab_fsm", "lab_late_push",
    "laboratory", "laboratories",
]
SERVICE_KEYWORDS_ONBOARDING = [
    "onboarding",
]
SERVICE_KEYWORDS_APPOINTMENT = [
    "appointment", "appointments", "next_visit",
]
SERVICE_KEYWORDS_PATIENT = [
    "patient", "patients", "patient_access", "patient_search",
]
SERVICE_KEYWORDS_TREATMENT = [
    "treatment", "treatments", "treatment_plan", "treatment_mining",
]
SERVICE_KEYWORDS_INSTALLMENT = [
    "installment", "installments",
]
SERVICE_KEYWORDS_AI = [
    "ai_accounting", "ai_provider", "ai_tool", "assistant",
]

_SERVICE_KEYWORD_FAMILIES = [
    ("accounting", SERVICE_KEYWORDS_ACCOUNTING),
    ("inventory", SERVICE_KEYWORDS_INVENTORY),
    ("lab", SERVICE_KEYWORDS_LAB),
    ("onboarding", SERVICE_KEYWORDS_ONBOARDING),
    ("appointment", SERVICE_KEYWORDS_APPOINTMENT),
    ("patient", SERVICE_KEYWORDS_PATIENT),
    ("treatment", SERVICE_KEYWORDS_TREATMENT),
    ("installment", SERVICE_KEYWORDS_INSTALLMENT),
    ("ai", SERVICE_KEYWORDS_AI),
]

# Canonical registries of PR-numbered PostgreSQL suites (Phase 0 remediation).
# Every backend/ci_tests/test_pr[0-9]*.py file MUST belong to exactly one of
# PR_RELEASE_GATE_PG_SUITES or DIAGNOSTIC_BASELINE_PG_SUITES.
PR_RELEASE_GATE_PG_SUITES: List[str] = [
    "backend/ci_tests/test_pr00_synthetic_and_audits_pg.py",
    "backend/ci_tests/test_pr03_containment_pg.py",
    "backend/ci_tests/test_pr04_archive_and_storage_pg.py",
    "backend/ci_tests/test_pr05_t016_writer_fence_pg.py",
    "backend/ci_tests/test_pr439_attachment_restore_pg.py",
    "backend/ci_tests/test_pr439_restore_number_start_pg.py",
    "backend/ci_tests/test_pr05_counters_pg.py",
    "backend/ci_tests/test_pr06_identity_pg.py",
    "backend/ci_tests/test_pr08_intents_and_void_pg.py",
    "backend/ci_tests/test_pr09_patient_and_onboarding_pg.py",
    "backend/ci_tests/test_pr10_v2_contract_and_426_pg.py",
    "backend/ci_tests/test_pr11_pagination_pg.py",
    "backend/ci_tests/test_pr12_booking_conflicts_and_dst_pg.py",
    "backend/ci_tests/test_pr14_inventory_locks_pg.py",
    "backend/ci_tests/test_pr15_costing_waste_and_sessions_pg.py",
    "backend/ci_tests/test_pr16_accounting_and_labs_pg.py",
    "backend/ci_tests/test_pr17_commissions_and_allocations_pg.py",
    "backend/ci_tests/test_pr18_payroll_and_fees_pg.py",
    "backend/ci_tests/test_pr19_full_restore_and_recovery_pg.py",
    "backend/ci_tests/test_pr20_subscriptions_and_ai_pg.py",
    "backend/ci_tests/test_pr21_workers_perf_and_k6_pg.py",
    "backend/ci_tests/test_pr23_tier_b_year_simulation_pg.py",
    "backend/ci_tests/test_pr23b_dr_migration_and_tier_c_pg.py",
    "backend/ci_tests/test_pr439_expenses_stats_pg.py",
    "backend/ci_tests/test_pr439_http_gaps_pg.py",
    "backend/ci_tests/test_pr439_recovery_pg.py",
    "backend/ci_tests/test_pr439_m5_payroll_containment_pg.py",
    "backend/ci_tests/test_pr439_r006_ai_payment_confirm_pg.py",
    "backend/ci_tests/test_pr439_r013_cash_reporting_pg.py",
    "backend/ci_tests/test_pr439_r014_accrual_reporting_pg.py",
]

PHASE0_REGRESSION_PG_SUITES: List[str] = [
    "backend/ci_tests/test_phase0_red_regressions_pg.py",
]

PHASE1_REGRESSION_PG_SUITES: List[str] = [
    "backend/ci_tests/test_phase1_commission_integrity_pg.py",
    "backend/ci_tests/test_phase1_r001_r002_identity_pg.py",
    "backend/ci_tests/test_phase1_r003_r006_epoch_discovery_pg.py",
    "backend/ci_tests/test_phase1_r004_adjustment_identity_pg.py",
    "backend/ci_tests/test_phase1_r006_fenced_intent_migration_pg.py",
    "backend/ci_tests/test_phase1_r006_server_restore_race_pg.py",
    "backend/ci_tests/test_phase1_r007_atomic_commits_pg.py",
    "backend/ci_tests/test_phase1_r008_exact_replay_pg.py",
    "backend/ci_tests/test_phase1_r009_patient_safety_pg.py",
]

REMEDIATION_PG_SUITES: List[str] = [
    "backend/ci_tests/test_r005_payment_void_pg.py",
    "backend/ci_tests/test_r012_patient_position_pg.py",
]

AUTH_PERFORMANCE_PG_SUITES = [
    "backend/ci_tests/test_auth_login_responsiveness_pg.py",
    "backend/ci_tests/test_t070_latency_optimizations_pg.py",
]

ANNUAL_PG_SUITES = ["backend/ci_tests/test_t072_real_annual_acceptance_pg.py"]

ALL_MANDATORY_RELEASE_GATE_PG_SUITES: List[str] = [
    *PR_RELEASE_GATE_PG_SUITES,
    *PHASE0_REGRESSION_PG_SUITES,
    *PHASE1_REGRESSION_PG_SUITES,
    *REMEDIATION_PG_SUITES,
    *AUTH_PERFORMANCE_PG_SUITES,
    *ANNUAL_PG_SUITES,
]

# Diagnostic-only baseline gap capture (documents known gaps; NOT a release assertion).
DIAGNOSTIC_BASELINE_PG_SUITES: List[str] = [
    "backend/ci_tests/test_pr02_tier_a_baseline_pg.py",
]

# Canonical real-app E2E spec registries.
REAL_APP_E2E_PHASE0_SPECS: List[str] = [
    "frontend/e2e/real-app-smoke.spec.ts",
    "frontend/e2e/phase0-red-regressions.spec.ts",
]

REAL_APP_E2E_PHASE1_SPECS: List[str] = [
    "frontend/e2e/phase1-commission-regressions.spec.ts",
    "frontend/e2e/phase1-r001-r002-identity.spec.ts",
    "frontend/e2e/phase1-r003-r006-callers-and-epoch.spec.ts",
    "frontend/e2e/phase1-r004-adjustment-identity.spec.ts",
    "frontend/e2e/phase1-r006-server-restore-race.spec.ts",
    "frontend/e2e/phase1-r007-atomic-commits.spec.ts",
    "frontend/e2e/phase1-r008-exact-replay.spec.ts",
    "frontend/e2e/phase1-r009-clinical-safety.spec.ts",
]

REAL_APP_E2E_R005_SPECS: List[str] = [
    "frontend/e2e/r005-payment-void.spec.ts",
]

REAL_APP_E2E_R006_CORS_SPECS: List[str] = [
    "frontend/e2e/r006-split-origin-cors-epoch-refresh.spec.ts",
]

REAL_APP_E2E_REMEDIATION_SPECS: List[str] = [
    *REAL_APP_E2E_R005_SPECS,
    *REAL_APP_E2E_R006_CORS_SPECS,
]

REAL_APP_E2E_ANNUAL_SPECS = ["frontend/e2e/t072-real-annual-acceptance.spec.ts"]
REAL_APP_E2E_T041_SPECS = ["frontend/e2e/pr439-t041-controls.spec.ts"]

REAL_APP_E2E_PR439_SPECS: List[str] = [
    "frontend/e2e/pr439-expenses-stats.spec.ts",
    "frontend/e2e/pr439-m5-payroll-containment.spec.ts",
    "frontend/e2e/pr439-r006-ai-payment-confirm.spec.ts",
    "frontend/e2e/pr439-r012-finance-overview-credit.spec.ts",
    "frontend/e2e/pr439-r012-patient-position.spec.ts",
    "frontend/e2e/pr439-r013-cash-reporting.spec.ts",
    "frontend/e2e/pr439-r014-accrual-reporting.spec.ts",
    "frontend/e2e/pr439-r015-overnight-drag.spec.ts",
    "frontend/e2e/pr439-t015-restore-number-start.spec.ts",
    "frontend/e2e/pr439-t068-t071-real.spec.ts",
]

SERVICE_PG_SUITE_MAP: Dict[str, List[str]] = {
    "accounting": [
        "backend/ci_tests/test_pr439_http_gaps_pg.py",
        "backend/ci_tests/test_pr05_t016_writer_fence_pg.py",
        "backend/ci_tests/test_pr439_attachment_restore_pg.py",
        "backend/ci_tests/test_pr439_restore_number_start_pg.py",
        "backend/ci_tests/test_pr439_recovery_pg.py",
        "backend/ci_tests/test_finance_postgres_smoke.py",
        "backend/ci_tests/test_tenant_archive_restore_pg.py",
        "backend/ci_tests/test_pr03_containment_pg.py",
        "backend/ci_tests/test_pr04_archive_and_storage_pg.py",
        "backend/ci_tests/test_pr05_counters_pg.py",
        "backend/ci_tests/test_pr08_intents_and_void_pg.py",
        "backend/ci_tests/test_pr10_v2_contract_and_426_pg.py",
        "backend/ci_tests/test_pr16_accounting_and_labs_pg.py",
        "backend/ci_tests/test_pr17_commissions_and_allocations_pg.py",
        "backend/ci_tests/test_pr18_payroll_and_fees_pg.py",
        "backend/ci_tests/test_pr19_full_restore_and_recovery_pg.py",
        "backend/ci_tests/test_pr439_expenses_stats_pg.py",
        "backend/ci_tests/test_pr439_m5_payroll_containment_pg.py",
        "backend/ci_tests/test_pr439_r006_ai_payment_confirm_pg.py",
        "backend/ci_tests/test_pr439_r013_cash_reporting_pg.py",
        "backend/ci_tests/test_pr439_r014_accrual_reporting_pg.py",
        "backend/ci_tests/test_phase0_red_regressions_pg.py",
        "backend/ci_tests/test_phase1_commission_integrity_pg.py",
        "backend/ci_tests/test_phase1_r001_r002_identity_pg.py",
        "backend/ci_tests/test_phase1_r003_r006_epoch_discovery_pg.py",
        "backend/ci_tests/test_phase1_r004_adjustment_identity_pg.py",
        "backend/ci_tests/test_phase1_r006_fenced_intent_migration_pg.py",
        "backend/ci_tests/test_phase1_r006_server_restore_race_pg.py",
        "backend/ci_tests/test_phase1_r007_atomic_commits_pg.py",
        "backend/ci_tests/test_phase1_r008_exact_replay_pg.py",
        "backend/ci_tests/test_r005_payment_void_pg.py",
        "backend/ci_tests/test_r012_patient_position_pg.py",
    ],
    "inventory": [
        "backend/tests/test_material_categories_isolation.py",
        "backend/ci_tests/test_pr00_synthetic_and_audits_pg.py",
        "backend/ci_tests/test_pr14_inventory_locks_pg.py",
        "backend/ci_tests/test_pr15_costing_waste_and_sessions_pg.py",
        "backend/ci_tests/test_pr439_r014_accrual_reporting_pg.py",
        "backend/ci_tests/test_phase0_red_regressions_pg.py",
    ],
    "lab": [
        "backend/ci_tests/test_lab_payment_concurrency_postgres.py",
        "backend/ci_tests/test_lab_shade_material_postgres.py",
        "backend/ci_tests/test_treatment_lab_atomic_pg.py",
        "backend/ci_tests/test_pr10_v2_contract_and_426_pg.py",
        "backend/ci_tests/test_pr16_accounting_and_labs_pg.py",
        "backend/ci_tests/test_pr439_expenses_stats_pg.py",
        "backend/ci_tests/test_phase0_red_regressions_pg.py",
        "backend/ci_tests/test_phase1_r003_r006_epoch_discovery_pg.py",
        "backend/ci_tests/test_phase1_r006_fenced_intent_migration_pg.py",
        "backend/ci_tests/test_phase1_r007_atomic_commits_pg.py",
        "backend/ci_tests/test_phase1_r008_exact_replay_pg.py",
    ],
    "onboarding": [
        *AUTH_PERFORMANCE_PG_SUITES,
        "backend/ci_tests/test_auth_bootstrap_rls_probe.py",
        "backend/ci_tests/test_child_tenant_rls_postgres.py",
        "backend/ci_tests/test_pr09_patient_and_onboarding_pg.py",
    ],
    "appointment": [
        "backend/ci_tests/test_appointment_concurrency_postgres.py",
        "backend/ci_tests/test_clinical_commands_concurrency_postgres.py",
        "backend/ci_tests/test_pr11_pagination_pg.py",
        "backend/ci_tests/test_pr12_booking_conflicts_and_dst_pg.py",
        "backend/ci_tests/test_phase0_red_regressions_pg.py",
    ],
    "patient": [
        "backend/ci_tests/test_pr05_t016_writer_fence_pg.py",
        "backend/ci_tests/test_pr439_attachment_restore_pg.py",
        "backend/ci_tests/test_pr439_restore_number_start_pg.py",
        "backend/ci_tests/test_pr439_http_gaps_pg.py",
        "backend/ci_tests/test_patient_delete_postgres.py",
        "backend/ci_tests/test_cross_tenant_http_postgres.py",
        "backend/ci_tests/test_pr00_synthetic_and_audits_pg.py",
        "backend/ci_tests/test_pr05_counters_pg.py",
        "backend/ci_tests/test_pr06_identity_pg.py",
        "backend/ci_tests/test_pr09_patient_and_onboarding_pg.py",
        "backend/ci_tests/test_pr439_expenses_stats_pg.py",
        "backend/ci_tests/test_pr439_r013_cash_reporting_pg.py",
        "backend/ci_tests/test_phase0_red_regressions_pg.py",
        "backend/ci_tests/test_phase1_r001_r002_identity_pg.py",
        "backend/ci_tests/test_phase1_r003_r006_epoch_discovery_pg.py",
        "backend/ci_tests/test_phase1_r004_adjustment_identity_pg.py",
        "backend/ci_tests/test_phase1_r006_server_restore_race_pg.py",
        "backend/ci_tests/test_phase1_r009_patient_safety_pg.py",
        "backend/ci_tests/test_r005_payment_void_pg.py",
        "backend/ci_tests/test_r012_patient_position_pg.py",
    ],
    "treatment": [
        "backend/ci_tests/test_treatment_lab_atomic_pg.py",
        "backend/ci_tests/test_clinical_commands_concurrency_postgres.py",
        "backend/tests/test_treatment_mining.py",
        "backend/ci_tests/test_pr15_costing_waste_and_sessions_pg.py",
        "backend/ci_tests/test_pr17_commissions_and_allocations_pg.py",
        "backend/ci_tests/test_pr439_r014_accrual_reporting_pg.py",
        "backend/ci_tests/test_phase0_red_regressions_pg.py",
        "backend/ci_tests/test_phase1_commission_integrity_pg.py",
        "backend/ci_tests/test_phase1_r009_patient_safety_pg.py",
    ],
    "installment": [
        "backend/tests/test_installments.py",
        "backend/ci_tests/test_finance_postgres_smoke.py",
        "backend/ci_tests/test_pr08_intents_and_void_pg.py",
        "backend/ci_tests/test_pr10_v2_contract_and_426_pg.py",
        "backend/ci_tests/test_pr439_r013_cash_reporting_pg.py",
        "backend/ci_tests/test_phase0_red_regressions_pg.py",
        "backend/ci_tests/test_phase1_commission_integrity_pg.py",
        "backend/ci_tests/test_phase1_r003_r006_epoch_discovery_pg.py",
        "backend/ci_tests/test_phase1_r006_fenced_intent_migration_pg.py",
        "backend/ci_tests/test_phase1_r007_atomic_commits_pg.py",
        "backend/ci_tests/test_phase1_r008_exact_replay_pg.py",
        "backend/ci_tests/test_r005_payment_void_pg.py",
        "backend/ci_tests/test_r012_patient_position_pg.py",
    ],
    "ai": [
        "backend/ai/tests/",
        "backend/tests/test_assistant_conversations_api_postgres.py",
        "backend/ci_tests/test_pr20_subscriptions_and_ai_pg.py",
        "backend/ci_tests/test_pr439_r006_ai_payment_confirm_pg.py",
        "backend/ci_tests/test_phase0_red_regressions_pg.py",
        "backend/ci_tests/test_phase1_r008_exact_replay_pg.py",
    ],
}

# Combine all keyword families for fast iteration
_ALL_KEYWORD_FAMILIES = [
    ("auth",              HIGH_RISK_KEYWORDS_AUTH),
    ("tenancy",           HIGH_RISK_KEYWORDS_TENANCY),
    ("finance",           HIGH_RISK_KEYWORDS_FINANCE),
    ("migration",         HIGH_RISK_KEYWORDS_MIGRATION),
    ("security",          HIGH_RISK_KEYWORDS_SECURITY),
    ("clinical_semantics", HIGH_RISK_KEYWORDS_CLINICAL_SEMANTICS),
    ("container",         HIGH_RISK_KEYWORDS_CONTAINER),
    ("governance",        HIGH_RISK_KEYWORDS_GOVERNANCE),
]

# Files at the repository root that are high-risk
HIGH_RISK_ROOT_FILES = {
    "backend/main.py",
    "backend/database.py",
    "backend/auth.py",
}

# High-risk labels that force full CI
HIGH_RISK_LABELS = {
    "mode:high-risk",
    "risk:high-risk",
    "risk:auth-rbac",
    "risk:tenancy-rls",
    "risk:finance",
    "risk:database",
    "risk:security",
    "risk:clinical-semantics",
    "risk:deployment",
}

# Closed-list HIGH_RISK structural surfaces from the V2.1 contract. These are
# intentionally broader than filename keywords because a neutral filename can
# still change schema lineage, core security, or a shared contract.
HIGH_RISK_MIGRATION_PREFIXES = (
    "backend/alembic/",
    "backend/migrations_adhoc/",
    "backend/scripts/migrations/",
    "backend/models/",
)
HIGH_RISK_SECURITY_PREFIXES = (
    "backend/core/",
)
HIGH_RISK_SHARED_CONTRACT_PREFIXES = (
    "backend/schemas/",
    "frontend/src/api/",
)

CLINICAL_UI_PREFIXES = (
    "frontend/src/features/clinical-chart",
    "frontend/src/features/odontogram",
)

BACKEND_CLINICAL_SEMANTIC_TOKENS = {
    "clinical", "tooth", "odontogram",
}

# Admin pages/features in the frontend are always high-risk
FRONTEND_ADMIN_PATTERNS = [
    r"^frontend/src/pages/admin/",
    r"^frontend/src/features/admin/",
    r"^frontend/src/locales/superAdmin",
]


def get_changed_files_from_git(base_ref: str = "origin/staging") -> List[str]:
    """Retrieve changed files from git diff."""
    try:
        cmd = ["git", "diff", "--name-only", f"{base_ref}...HEAD"]
        res = subprocess.run(cmd, capture_output=True, text=True, check=True)
        files = [line.strip() for line in res.stdout.strip().splitlines() if line.strip()]
        if not files:
            cmd = ["git", "diff", "--name-only", base_ref, "HEAD"]
            res = subprocess.run(cmd, capture_output=True, text=True, check=True)
            files = [line.strip() for line in res.stdout.strip().splitlines() if line.strip()]
        return files
    except Exception as e:
        sys.stderr.write(f"Warning: git diff failed ({e}), falling back to fail-safe full validation.\n")
        return []


def parse_labels(labels_input: Union[str, List[str], None]) -> List[str]:
    """Safely parse labels from strings, lists, or JSON objects."""
    if not labels_input:
        return []
    if isinstance(labels_input, list):
        parsed = []
        for item in labels_input:
            if isinstance(item, dict) and "name" in item:
                parsed.append(item["name"])
            elif isinstance(item, str):
                try:
                    obj = json.loads(item)
                    if isinstance(obj, list):
                        parsed.extend([x.get("name", x) if isinstance(x, dict) else str(x) for x in obj])
                    elif isinstance(obj, dict) and "name" in obj:
                        parsed.append(obj["name"])
                    else:
                        parsed.append(item)
                except Exception:
                    parsed.append(item)
        return parsed
    if isinstance(labels_input, str):
        try:
            obj = json.loads(labels_input)
            if isinstance(obj, list):
                return [x.get("name", x) if isinstance(x, dict) else str(x) for x in obj]
            elif isinstance(obj, dict) and "name" in obj:
                return [obj["name"]]
        except Exception:
            return [label.strip() for label in labels_input.split(",") if label.strip()]
    return []


def _normalize_path_tokens(path: str) -> str:
    """Normalize separators and camelCase into underscore-delimited tokens."""
    camel_split = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", path)
    return re.sub(r"[^a-z0-9]+", "_", camel_split.lower()).strip("_")


def _contains_keyword(normalized_path: str, keyword: str) -> bool:
    normalized_keyword = _normalize_path_tokens(keyword)
    return bool(re.search(rf"(?:^|_){re.escape(normalized_keyword)}(?:_|$)", normalized_path))


def _keyword_scan(path: str) -> Dict[str, bool]:
    """Scan a source path for high-risk token sequences and return domain hits."""
    normalized_path = _normalize_path_tokens(path)
    hits: Dict[str, bool] = {}
    for family_name, keywords in _ALL_KEYWORD_FAMILIES:
        for kw in keywords:
            if _contains_keyword(normalized_path, kw):
                hits[family_name] = True
                break
    return hits


def _service_scan(path: str) -> Dict[str, bool]:
    """Scan a path for the 8 core service domains plus AI."""
    normalized_path = _normalize_path_tokens(path)
    hits: Dict[str, bool] = {}
    if path.lower().startswith("backend/ai/"):
        hits["ai"] = True
    for domain, keywords in _SERVICE_KEYWORD_FAMILIES:
        for kw in keywords:
            if _contains_keyword(normalized_path, kw):
                hits[domain] = True
                break
    return hits


def _normalize_branch(branch: str) -> str:
    value = str(branch or "").strip()
    prefix = "refs/heads/"
    return value[len(prefix):] if value.startswith(prefix) else value


def _is_trusted_promotion_source(source_branch: str) -> bool:
    return source_branch == "staging" or source_branch.startswith("release/promotion-")


def classify_files(
    changed_files: List[str],
    event_name: str = "pull_request",
    target_branch: str = "staging",
    source_branch: str = "",
    labels: Union[str, List[str], None] = None,
) -> Dict[str, Union[bool, List[str]]]:
    """Classify the changed files and event context into deterministic CI flags."""
    label_list = parse_labels(labels)

    normalized_files = [str(path).replace("\\", "/").strip() for path in changed_files]
    changed_files = [path for path in normalized_files if path]

    classification: Dict[str, Union[bool, List[str]]] = {
        "frontend": False,
        "backend": False,
        "mobile": False,
        "dependencies": False,
        "pwa": False,
        "container": False,
        "auth": False,
        "tenancy": False,
        "finance": False,
        "migration": False,
        "security": False,
        "clinical_semantics": False,
        "clinical_ui": False,
        "workflow_governance": False,
        "docs_only": False,
        "force_full": False,
        "accounting": False,
        "inventory": False,
        "lab": False,
        "onboarding": False,
        "appointment": False,
        "patient": False,
        "treatment": False,
        "installment": False,
        "ai": False,
        "pg_required": False,
        "pg_suites": [],
    }
    selected_pg_suites: Set[str] = set()

    def _finalize() -> Dict[str, Union[bool, List[str]]]:
        if classification["force_full"]:
            classification["pg_required"] = True
            classification["pg_suites"] = ["full"]
        elif selected_pg_suites:
            classification["pg_required"] = True
            classification["pg_suites"] = sorted(selected_pg_suites)
        else:
            classification["pg_required"] = False
            classification["pg_suites"] = []
        return classification

    normalized_target = _normalize_branch(target_branch)
    normalized_source = _normalize_branch(source_branch)

    # ── Rule 1: Protected pushes are post-merge CD handoffs ──
    # main/staging cannot be updated directly under the active no-bypass ruleset.
    # The protected PR boundary already performed the authoritative CI. Returning
    # an empty scope lets Dentix CI complete quickly so workflow_run can hand the
    # exact merged revision to CD without rerunning the full suite.
    if event_name == "push" and normalized_target in ("staging", "main"):
        return classification

    # ── Rule 2: Manual dispatch and nightly schedule always force full ──
    if event_name in ("workflow_dispatch", "schedule"):
        classification["force_full"] = True
        return _finalize()

    # ── Rule 3: High-risk labels force full ──
    for label in label_list:
        if str(label).lower().strip() in HIGH_RISK_LABELS:
            classification["force_full"] = True
            break

    # ── Rule 4: validated promotion -> main reuses prior staging validation ──
    # Governance independently proves release/promotion-* branches are a single
    # commit on current main whose tree exactly equals current validated staging.
    if (
        event_name == "pull_request"
        and normalized_target == "main"
        and _is_trusted_promotion_source(normalized_source)
        and not classification["force_full"]
    ):
        return _finalize()

    # ── Rule 5: No changed files → fail-safe full ──
    if not changed_files:
        classification["force_full"] = True
        return _finalize()

    unrecognized = []
    docs_files = []

    for path_str in changed_files:
        path_lower = path_str.lower()

        # ── Executable governance surfaces ──
        if path_lower.startswith((
            ".github/workflows/",
            ".github/scripts/",
            ".github/rulesets/",
        )):
            classification["workflow_governance"] = True
            classification["force_full"] = True
            continue

        # ── Documentation / metadata / agent policy ──
        # A document named for a high-risk domain is still documentation, not a
        # production-code change. Executable GitHub surfaces were handled above.
        if (
            path_str.startswith("docs/")
            or path_str.startswith(".agents/")
            or path_str.endswith(".md")
            or path_str in ("AGENTS.md", "PROJECT_STANDARDS.md", "LICENSE", ".gitignore")
            or path_str.startswith(".github/ISSUE_TEMPLATE/")
            or path_str.startswith(".github/PULL_REQUEST_TEMPLATE/")
            or path_str == ".github/pull_request_template.md"
        ):
            docs_files.append(path_str)
            continue

        # ── Dependency files ──
        if path_str in (
            "uv.lock", "pyproject.toml",
            "requirements.txt", "requirements-dev.txt",
            "frontend/package-lock.json", "frontend/package.json",
        ):
            classification["dependencies"] = True
            if path_str.startswith("frontend/"):
                classification["frontend"] = True
            else:
                classification["backend"] = True
            continue

        # ── Closed-list structural HIGH_RISK surfaces ──
        if path_lower.startswith(HIGH_RISK_MIGRATION_PREFIXES):
            classification["backend"] = True
            classification["migration"] = True
            classification["force_full"] = True

        if path_lower.startswith(HIGH_RISK_SECURITY_PREFIXES):
            classification["backend"] = True
            classification["security"] = True
            classification["force_full"] = True

        if path_lower.startswith(HIGH_RISK_SHARED_CONTRACT_PREFIXES):
            subsystem = "frontend" if path_lower.startswith("frontend/") else "backend"
            classification[subsystem] = True
            classification["force_full"] = True

        # ── Direct backend/ci_tests/ suite routing (fail-closed) ──
        if path_lower.startswith("backend/ci_tests/") and path_lower.endswith(".py"):
            classification["backend"] = True
            if path_str in ALL_MANDATORY_RELEASE_GATE_PG_SUITES:
                selected_pg_suites.add(path_str)
            elif (
                path_str == "backend/ci_tests/conftest.py"
                or path_str in DIAGNOSTIC_BASELINE_PG_SUITES
                or re.match(r"^backend/ci_tests/test_(?:pr\d+|phase\d+|r\d+)", path_lower)
            ):
                classification["force_full"] = True

        # ── Service/domain routing for the 8 core services + AI ──
        if not path_str.startswith("docs/") and not path_str.endswith(".md"):
            service_hits = _service_scan(path_str)
            for domain in service_hits:
                classification[domain] = True
                selected_pg_suites.update(SERVICE_PG_SUITE_MAP.get(domain, []))
                if path_str.startswith("backend/"):
                    classification["backend"] = True

        # ── Keyword-based high-risk scan (primary ambiguity fail-safe) ──
        kw_hits = _keyword_scan(path_str)

        # Backend clinical/tooth/odontogram source is semantic by default. The
        # corresponding frontend feature is clinical UI unless one of the
        # explicit semantic tokens above is present.
        normalized_tokens = set(_normalize_path_tokens(path_str).split("_"))
        # Reports and restore combine several domains. A scoped subset misses
        # dependent ledger, inventory, and patient regressions.
        if path_lower.startswith("backend/") and (
            normalized_tokens & {"reporting", "restore"}
            or path_lower in {"backend/routers/metrics.py", "backend/utils/audit_logger.py"}
        ):
            classification["accounting"] = True
            kw_hits["finance"] = True
        if path_lower.startswith("backend/") and normalized_tokens & BACKEND_CLINICAL_SEMANTIC_TOKENS:
            kw_hits["clinical_semantics"] = True

        if kw_hits:
            classification["force_full"] = True
            if "auth" in kw_hits:
                classification["auth"] = True
                classification["security"] = True
            if "tenancy" in kw_hits:
                classification["tenancy"] = True
            if "finance" in kw_hits:
                classification["finance"] = True
            if "migration" in kw_hits:
                classification["migration"] = True
            if "security" in kw_hits:
                classification["security"] = True
            if "clinical_semantics" in kw_hits:
                classification["clinical_semantics"] = True
                if path_lower.startswith(CLINICAL_UI_PREFIXES):
                    classification["clinical_ui"] = True
            if "container" in kw_hits:
                classification["container"] = True
            if "governance" in kw_hits:
                classification["workflow_governance"] = True
            # Still set subsystem flags
            if path_str.startswith("frontend/"):
                classification["frontend"] = True
            elif path_str.startswith("backend/"):
                classification["backend"] = True
            elif path_str.startswith("mobile/") or path_str.startswith("dentix_mobile/"):
                classification["mobile"] = True
            continue

        # ── Known high-risk root files ──
        if path_str in HIGH_RISK_ROOT_FILES:
            classification["force_full"] = True
            classification["backend"] = True
            continue

        # ── Frontend admin pages (always high-risk) ──
        for pat in FRONTEND_ADMIN_PATTERNS:
            if re.search(pat, path_str, re.IGNORECASE):
                classification["force_full"] = True
                classification["frontend"] = True
                classification["auth"] = True
                break
        else:
            # Not an admin pattern - continue to next checks
            pass

        # ── Safe frontend subsystem ──
        if path_str.startswith("frontend/"):
            classification["frontend"] = True
            if path_lower.startswith(CLINICAL_UI_PREFIXES):
                classification["clinical_ui"] = True
            if any(p in path_lower for p in ["pwa", "sw.js", "manifest.json", "preloadrecovery"]):
                classification["pwa"] = True
            continue

        # ── Safe backend subsystem ──
        if path_str.startswith("backend/"):
            classification["backend"] = True
            continue

        # ── Mobile subsystem ──
        if path_str.startswith("mobile/") or path_str.startswith("dentix_mobile/"):
            classification["mobile"] = True
            continue

        # ── Unrecognized path: fail-safe to force_full ──
        unrecognized.append(path_str)

    if unrecognized:
        classification["force_full"] = True

    # Pure docs-only check
    if len(docs_files) == len(changed_files) and not classification["force_full"]:
        classification["docs_only"] = True

    return _finalize()


def main():
    parser = argparse.ArgumentParser(description="Classify DENTIX CI scope from changed files.")
    parser.add_argument("--event", default=os.getenv("GITHUB_EVENT_NAME", "pull_request"))
    parser.add_argument("--base-ref", default=os.getenv("GITHUB_BASE_REF", "origin/staging"))
    parser.add_argument("--target-branch", default=os.getenv("GITHUB_BASE_REF", "staging"))
    parser.add_argument("--source-branch", default=os.getenv("GITHUB_HEAD_REF", ""))
    parser.add_argument("--files", nargs="*", default=None)
    parser.add_argument("--labels", nargs="*", default=[])
    parser.add_argument("--labels-json", default=os.getenv("PR_LABELS", ""))
    parser.add_argument("--output-format", choices=["json", "github-env", "github-output"], default="json")

    args = parser.parse_args()

    files = args.files if (args.files is not None and len(args.files) > 0) else get_changed_files_from_git(args.base_ref)
    labels = args.labels_json if args.labels_json else args.labels

    result = classify_files(
        changed_files=files,
        event_name=args.event,
        target_branch=args.target_branch,
        source_branch=args.source_branch,
        labels=labels,
    )

    def _fmt(val: Union[bool, List[str]]) -> str:
        if isinstance(val, list):
            return ",".join(val)
        return str(val).lower()

    if args.output_format == "json":
        print(json.dumps(result, indent=2))
    elif args.output_format == "github-output":
        output_file = os.getenv("GITHUB_OUTPUT")
        if output_file:
            with open(output_file, "a", encoding="utf-8") as f:
                for k, v in result.items():
                    f.write(f"{k}={_fmt(v)}\n")
        else:
            for k, v in result.items():
                print(f"{k}={_fmt(v)}")
    elif args.output_format == "github-env":
        env_file = os.getenv("GITHUB_ENV")
        if env_file:
            with open(env_file, "a", encoding="utf-8") as f:
                for k, v in result.items():
                    f.write(f"CI_SCOPE_{k.upper()}={_fmt(v)}\n")
        else:
            for k, v in result.items():
                print(f"CI_SCOPE_{k.upper()}={_fmt(v)}")


if __name__ == "__main__":
    main()
