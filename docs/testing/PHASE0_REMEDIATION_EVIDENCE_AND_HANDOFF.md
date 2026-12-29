<!-- CLASSIFICATION: ACTIVE -->
# Phase 0 / 0.1 Remediation Evidence & Handoff

## A. Scope, Revision & Truthful Status

- **Branch / base / HEAD:** `fix/pr438-remediation-phase0` (PR #439) · base `59b5a162472dfe161b92f43ab34d61cc9d6f0f4c` · committed HEAD `ebb7383e942f2aed704072cccf9d630ee13c0d3a` + local uncommitted Phase 0.1 closeout changes for Codex review.
- **Database engine verified:** PostgreSQL `15.20 (Ubuntu 15.20-1.pgdg22.04+1)` (`server_version_num = 150020`), strictly enforced via `DisposablePostgresCluster(preferred_major=15, require_major=15)` and `scripts/ops/run_pg15_pytest.py` with restricted `NOBYPASSRLS` (`dentix_synth_app`) and `BYPASSRLS` (`dentix_synth_system`) roles targeting the verified identical disposable database instance. No persistent database or `.env` credentials touched.
- **Out-of-scope untouched:** zero edits to production code (`backend/` runtime, `frontend/src/`), Alembic migrations/schema, Flutter (`dentix_mobile/`), financial oracle (`backend/testing/simulation/`), credentials, or `.codex-attachments/`. No commit, push, PR mutation, merge, deploy, or remote CI polling performed. Never manually rewrote `alembic_version`.
- **Gate framing & truthful status:**
  - **Phase 0.1 (CI, harness/test integrity, red-first evidence, handoff docs):** **`DONE` locally for independent review** — self-contained `scripts/ops/run_pg15_pytest.py` (no external `/tmp` wrappers), `R-003` backend malformed-payload test defect split into 7 valid v2 positive controls + 7 malformed `426` zero-mutation negative controls, `R-001` exact `A(id=200,file=198)`/`B(id=202,file=200)` browser filter guard + `R-001b` browser HTTP positive control with Arabic-Indic UI cell assertions & header-indexed parsed CSV, `R-002` 110-patient true off-page + `NULL` checks, `R-006` same-DB `app_url`/`system_url` guard + deterministic `pg_locks`/`pg_blocking_pids()` waiter proof + `try...finally` cleanup, expanded §F financial mutation inventory, full 21-row unmodified §B.0 baseline preserved, plus all Pass 1/Pass 2 CI/browser/PR00 fixes.
  - **Expected red evidence:** Failing assertions in `test_phase0_red_regressions_pg.py` (`37/60` red, `23` passing controls) and `phase0-red-regressions.spec.ts` (`18/23` red, `5` passing controls) are **expected and desirable Phase 0.1 product-defect evidence**, NOT harness or fixture defects.
  - **Phase 1 readiness:** **Phase 1 runtime fixes await independent review sign-off on Phase 0.1** (not already-fixed products). Production promotion remains **`NO-GO`** until Phases 1–4 remediate the red defects.

---

## B. Execution Results Summary (Unmodified 21-File Baseline + Pass 1 + Pass 2 + Closeout)

### B.0 Original Unmodified 21-File PostgreSQL 15 Baseline (`ebb7383e`, Preserved Verbatim)

Source: `/tmp/phase0-pg21-logs/summary.json` (executed individually against a fresh disposable PG15 cluster before Phase 0.1 edits; `--confcutdir=backend/ci_tests --no-cov -o addopts=`).

**Totals:** `21 files` · `24 collected` · `24 executed` · `23 passed` · `1 failed` · `0 skipped` · `0 errors` · **`272.70s`** summed per-file runtime.

| # | File | Coll | Exec | Pass | Fail | Skip | Err | Runtime (s) | RC | Result / Exact Failure Reason |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| 1 | `backend/ci_tests/test_pr00_synthetic_and_audits_pg.py` | 3 | 3 | 2 | **1** | 0 | 0 | 9.04 | 1 | **FAIL:** `psycopg2.errors.CheckViolation: new row for relation "stock_items" violates check constraint "ck_stock_items_quantity_nonnegative"` (`(9104, 9101, 9103, 91003, -2.5000)`) — stale fixture predating PR-14 constraint |
| 2 | `backend/ci_tests/test_pr02_tier_a_baseline_pg.py` | 1 | 1 | 1 | 0 | 0 | 0 | 7.51 | 0 | PASS *(diagnostic-only baseline gap capture, not a release assertion)* |
| 3 | `backend/ci_tests/test_pr03_containment_pg.py` | 1 | 1 | 1 | 0 | 0 | 0 | 9.81 | 0 | PASS |
| 4 | `backend/ci_tests/test_pr04_archive_and_storage_pg.py` | 2 | 2 | 2 | 0 | 0 | 0 | 10.86 | 0 | PASS |
| 5 | `backend/ci_tests/test_pr05_counters_pg.py` | 1 | 1 | 1 | 0 | 0 | 0 | 8.49 | 0 | PASS |
| 6 | `backend/ci_tests/test_pr06_identity_pg.py` | 1 | 1 | 1 | 0 | 0 | 0 | 9.63 | 0 | PASS |
| 7 | `backend/ci_tests/test_pr08_intents_and_void_pg.py` | 1 | 1 | 1 | 0 | 0 | 0 | 10.26 | 0 | PASS |
| 8 | `backend/ci_tests/test_pr09_patient_and_onboarding_pg.py` | 1 | 1 | 1 | 0 | 0 | 0 | 10.14 | 0 | PASS |
| 9 | `backend/ci_tests/test_pr10_v2_contract_and_426_pg.py` | 1 | 1 | 1 | 0 | 0 | 0 | 9.94 | 0 | PASS |
| 10 | `backend/ci_tests/test_pr11_pagination_pg.py` | 1 | 1 | 1 | 0 | 0 | 0 | 10.79 | 0 | PASS |
| 11 | `backend/ci_tests/test_pr12_booking_conflicts_and_dst_pg.py` | 1 | 1 | 1 | 0 | 0 | 0 | 11.79 | 0 | PASS |
| 12 | `backend/ci_tests/test_pr14_inventory_locks_pg.py` | 1 | 1 | 1 | 0 | 0 | 0 | 10.73 | 0 | PASS |
| 13 | `backend/ci_tests/test_pr15_costing_waste_and_sessions_pg.py` | 1 | 1 | 1 | 0 | 0 | 0 | 11.37 | 0 | PASS |
| 14 | `backend/ci_tests/test_pr16_accounting_and_labs_pg.py` | 1 | 1 | 1 | 0 | 0 | 0 | 10.36 | 0 | PASS |
| 15 | `backend/ci_tests/test_pr17_commissions_and_allocations_pg.py` | 1 | 1 | 1 | 0 | 0 | 0 | 8.79 | 0 | PASS |
| 16 | `backend/ci_tests/test_pr18_payroll_and_fees_pg.py` | 1 | 1 | 1 | 0 | 0 | 0 | 8.99 | 0 | PASS |
| 17 | `backend/ci_tests/test_pr19_full_restore_and_recovery_pg.py` | 1 | 1 | 1 | 0 | 0 | 0 | 8.97 | 0 | PASS |
| 18 | `backend/ci_tests/test_pr20_subscriptions_and_ai_pg.py` | 1 | 1 | 1 | 0 | 0 | 0 | 9.81 | 0 | PASS |
| 19 | `backend/ci_tests/test_pr21_workers_perf_and_k6_pg.py` | 1 | 1 | 1 | 0 | 0 | 0 | 11.70 | 0 | PASS |
| 20 | `backend/ci_tests/test_pr23_tier_b_year_simulation_pg.py` | 1 | 1 | 1 | 0 | 0 | 0 | 31.37 | 0 | PASS *(ORM-only 9-patient sim — Phase 5 replacement pending)* |
| 21 | `backend/ci_tests/test_pr23b_dr_migration_and_tier_c_pg.py` | 1 | 1 | 1 | 0 | 0 | 0 | 52.35 | 0 | PASS *(synthetic in-process script — Phase 6 DR/load pending)* |

*Pre-change `backend/ai/tests/` baseline (before removing `continue-on-error`):* `40 collected, 38 passed, 2 failed, 0 skipped, 0 errors` (`4.04s`).

### B.1 Phase 0.1 Closeout Verified Runs (Current Working Tree)

| Suite / Check | Collected | Executed | Passed | Failed | Skipped | Errors | Runtime | Exit | Artifact |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| CI selection, contracts, classifier & promotion reconciliation (`4 files`, via `run_pg15_pytest.py`) | 124 | 124 | **124** | 0 | 0 | 0 | `125.15s` | `0` | `task-605` |
| PG15 combined (`test_phase0_red_regressions_pg.py` + `test_pr00_synthetic_and_audits_pg.py`, via `run_pg15_pytest.py`) | 63 | 63 | **26** | **37** | 0 | 0 | `136.837s` | `1` | `/tmp/p01-close-pg.xml` |
| PG15 `test_pr00_synthetic_and_audits_pg.py` (subset of above) | 3 | 3 | **3** | 0 | 0 | 0 | — | `0` | HEAD constraint proofs + explicitly labeled simulated pre-PR14 fixture (`alembic_version is None`) |
| PG15 `test_phase0_red_regressions_pg.py` **reverse order** (via `run_pg15_pytest.py --reverse`) | 60 | 60 | **23** | **37** | 0 | 0 | `118.014s` | `1` | `/tmp/p01-close-pg-reverse.xml` — **identical counts** |
| Real-app Browser E2E (`phase0-red-regressions.spec.ts` + `real-app-smoke.spec.ts`, PG `15.20`, built `frontend/dist`, live FastAPI, `ENFORCE_V2_FINANCIAL_CONTRACT=1`) | 24 | 24 | **6** | **18** | 0 | 0 | `3.9m` | `1` | `/tmp/p01-close-browser.json` (`smoke 1/1` `6.484s`; `phase0-red 5/18` `203.871s`, **0 selector timeouts**) |
| `ruff check --config ruff.toml` (6 modified/added Python files) & `git diff --check` | — | — | PASS | 0 | — | 0 | — | `0` | Clean |

**Historical `R-003` Backend Test-Defect Reconciliation (Preserved Evidence):**
- **Pass 1** (`/tmp/phase01-pg-full.json`): `test_phase0_red_regressions_pg.py` had `51` collected (`9 passed / 42 failed`), including **7** `test_r003_ui_caller_shape_succeeds_and_persists[...]` parametrizations that wrongly demanded HTTP `2xx` for malformed payloads (missing `Idempotency-Key` or missing expected patient identity).
- **Pass 2** (`/tmp/p01-followup-pg.xml`, `/tmp/p01-followup-pg-reverse.xml`): `56` combined (`12 passed / 44 failed`) / `53` regression (`9 passed / 44 failed`), still containing the same **7** malformed-payload backend tests:
  `patient_details_payment`, `salary_create`, `salary_reverse`, `lab_payment`, `adj_discount`, `adj_refund`, `adj_transfer_dest_only`.
- **Closeout fix** (`/tmp/p01-close-pg.xml`, `/tmp/p01-close-pg-reverse.xml`): replaced those 7 malformed-payload `2xx` tests with **14** distinct controls (`7` valid v2 positive controls requiring `200`/`201` + persisted rows + `completed` `financial_intents` on eligible fixtures, AND `7` malformed negative controls using the exact original payloads requiring HTTP `426`, `detail["code"]=="client_upgrade_required"`, exact `detail["reason"]`, and zero business + `financial_intents` mutations). Result: `44 - 7 = 37` genuine backend product-defect reds; `9 + 14 = 23` backend passing controls (`+3` PR00 = `26/37` combined). **All 7 real browser `R-003` UI callers remain red on HTTP `426`.**
- **Pass 2 browser artifacts preserved:** `/tmp/p01-followup-browser.json` (`smoke 1/1`, `phase0-red 4/18`, prior to adding `R-001b`), `/tmp/p01-followup-pw-nc.json` (Playwright mixed passing+empty negative control `rc=1`, `zero_collected_targets=['_tmp_empty_nc.spec.ts']`).

### B.2 Pass 1 Full 21-File `pg-pr-suites` Reference (`/tmp/phase01-pg-full.json`, PG `15.20`)

Totals across 21 release-gate files (`run_kind=release_gate`, `release_assertion=true`, `returncode=1`):
**`21 files` · `74 collected` · `74 executed` · `32 passed` · `42 failed` · `0 skipped` · `0 setup/collection errors` · `308.008s`**

| # | File | Coll | Exec | Pass | Fail | Skip | Err | Runtime (s) | RC | Notes |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| 1 | `backend/ci_tests/test_pr00_synthetic_and_audits_pg.py` | 3 | 3 | 3 | 0 | 0 | 0 | 15.937 | 0 | Pass 2 replaced manual `alembic_version='20261226a003'` stamp with un-forged simulated fixture (`alembic_version is None`) |
| 2 | `backend/ci_tests/test_pr03_containment_pg.py` | 1 | 1 | 1 | 0 | 0 | 0 | 16.673 | 0 | PASS |
| 3 | `backend/ci_tests/test_pr04_archive_and_storage_pg.py` | 2 | 2 | 2 | 0 | 0 | 0 | 12.246 | 0 | PASS |
| 4 | `backend/ci_tests/test_pr05_counters_pg.py` | 1 | 1 | 1 | 0 | 0 | 0 | 8.955 | 0 | PASS |
| 5 | `backend/ci_tests/test_pr06_identity_pg.py` | 1 | 1 | 1 | 0 | 0 | 0 | 9.718 | 0 | PASS |
| 6 | `backend/ci_tests/test_pr08_intents_and_void_pg.py` | 1 | 1 | 1 | 0 | 0 | 0 | 10.513 | 0 | PASS |
| 7 | `backend/ci_tests/test_pr09_patient_and_onboarding_pg.py` | 1 | 1 | 1 | 0 | 0 | 0 | 13.173 | 0 | PASS |
| 8 | `backend/ci_tests/test_pr10_v2_contract_and_426_pg.py` | 1 | 1 | 1 | 0 | 0 | 0 | 11.035 | 0 | PASS |
| 9 | `backend/ci_tests/test_pr11_pagination_pg.py` | 1 | 1 | 1 | 0 | 0 | 0 | 10.319 | 0 | PASS |
| 10 | `backend/ci_tests/test_pr12_booking_conflicts_and_dst_pg.py` | 1 | 1 | 1 | 0 | 0 | 0 | 10.124 | 0 | PASS |
| 11 | `backend/ci_tests/test_pr14_inventory_locks_pg.py` | 1 | 1 | 1 | 0 | 0 | 0 | 9.419 | 0 | PASS |
| 12 | `backend/ci_tests/test_pr15_costing_waste_and_sessions_pg.py` | 1 | 1 | 1 | 0 | 0 | 0 | 10.289 | 0 | PASS |
| 13 | `backend/ci_tests/test_pr16_accounting_and_labs_pg.py` | 1 | 1 | 1 | 0 | 0 | 0 | 14.148 | 0 | PASS |
| 14 | `backend/ci_tests/test_pr17_commissions_and_allocations_pg.py` | 1 | 1 | 1 | 0 | 0 | 0 | 12.941 | 0 | PASS |
| 15 | `backend/ci_tests/test_pr18_payroll_and_fees_pg.py` | 1 | 1 | 1 | 0 | 0 | 0 | 9.149 | 0 | PASS |
| 16 | `backend/ci_tests/test_pr19_full_restore_and_recovery_pg.py` | 1 | 1 | 1 | 0 | 0 | 0 | 8.873 | 0 | PASS |
| 17 | `backend/ci_tests/test_pr20_subscriptions_and_ai_pg.py` | 1 | 1 | 1 | 0 | 0 | 0 | 9.709 | 0 | PASS |
| 18 | `backend/ci_tests/test_pr21_workers_perf_and_k6_pg.py` | 1 | 1 | 1 | 0 | 0 | 0 | 11.111 | 0 | PASS |
| 19 | `backend/ci_tests/test_pr23_tier_b_year_simulation_pg.py` | 1 | 1 | 1 | 0 | 0 | 0 | 16.673 | 0 | PASS *(ORM-only synthetic 365d sim + synthetic checkpoint HTML page; CI `pg-release-gate` installs Playwright Chromium for clean runners — distinct from real-app E2E)* |
| 20 | `backend/ci_tests/test_pr23b_dr_migration_and_tier_c_pg.py` | 1 | 1 | 1 | 0 | 0 | 0 | 34.566 | 0 | PASS *(synthetic in-process DR/load script — Phase 6 replacement pending)* |
| 21 | `backend/ci_tests/test_phase0_red_regressions_pg.py` | 51 | 51 | 9 | **42** | 0 | 0 | 52.437 | **1** | Closeout expanded to **60 tests (`23 passed / 37 failed`)** — see §B.1 |

*Diagnostic-only suite (separate lane, `/tmp/phase01-tier-a.json`):*
- `backend/ci_tests/test_pr02_tier_a_baseline_pg.py`: `1 collected, 1 executed, 1 passed, 0 failed, 0 skipped, 0 errors` (`13.342s`, `rc=0`, **`run_kind=diagnostic_synthetic`, `release_assertion=false`**).

*AI Mandatory Lane (`/tmp/phase01-ai-ledger.json`):*
- **`9 files` · `40 collected` · `40 executed` · `38 passed` · `2 failed` · `0 skipped` · `0 setup/collection errors` · `54.861s` · `rc=1`**
  1. `test_governance_regression.py::test_audit_log_persistence` — `HTTPException 503: Assistant content encryption is unavailable.` (missing encryption key in test env).
  2. `test_phase1.py::test_intent_scoring` — `AssertionError: assert True is False` (`skip_llm=True` vs expected `False`).

---

## C. CI Workflow Changes & Decoupled Execution Map

`.github/workflows/ci.yml` keeps red PG, AI, or backend runs from suppressing existing coverage, browser critical-path, or visual regression evidence:

| Job ID | Required Context / Name | Needs | Key Enforcement (Pass 1 + Pass 2) |
|---|---|---|---|
| `classify-scope` | `Classify CI Scope` | — | 8-domain + AI classifier; `schedule` / `workflow_dispatch` / empty diff / unknown path force `full`; protected `staging`/`main` push remains lightweight handoff |
| `backend` | `Backend Tests + Security` | `[classify-scope]` | **No longer blocks `e2e`.** Ruff, Alembic preflight & drift, PG15 check (`--require-pg-major 15`), 23 Finance/RLS smoke tests, `pytest backend/tests/ --cov-fail-under=52`, Bandit, Safety (`run_safety_check.py`), inventory ledger |
| `pg-release-gate` | `PostgreSQL Release-Gate Suites` | `[classify-scope]` | Ubuntu 24.04 + `npm ci` + `npx playwright install chromium` (PR-23 deps) + PG15 server binary check; mandatory `run_ci_test_ledger.py --require-pg-major 15 --fail-on-zero-collected --fail-on-unexpected-skip --artifacts-dir /tmp/ci-evidence-pg-pr`; separate `continue-on-error` diagnostic step for PR-02 (`--diagnostic-synthetic`) |
| `ai-tests` | `AI Tests (Mandatory)` | `[classify-scope]` | Mandatory `run_ci_test_ledger.py --run-lane ai --fail-on-zero-collected --fail-on-unexpected-skip --artifacts-dir /tmp/ci-evidence-ai` (no `continue-on-error`, no `--allow-known-failures`) |
| `e2e` | `E2E Critical Path (Playwright)` | `[classify-scope, frontend, dependency-reproducibility]` | Guards `!contains(needs.*.result, 'failure') && !contains(needs.*.result, 'cancelled')`; decoupled from `backend` so red backend/PG/Phase 0 tests never suppress `critical-path`, `patient-details-chart`, or `ui-regression.spec.ts` |
| `real-app-e2e` | `Real-App E2E & Phase 0 Regressions (Playwright)` | `[classify-scope]` | Runs `run_real_app_e2e.py --json-output /tmp/ci-ledger-real-app-e2e.json` on PG15 + built app + live FastAPI. Sanitized artifact upload (`ci-real-app-e2e-evidence`) uploads **only** `/tmp/ci-ledger-real-app-e2e.json` (raw `frontend/playwright-report/` & `frontend/test-results/` excluded) |
| `production-container` | `Validate Production Container` | `[classify-scope, backend, frontend, e2e, dependency-reproducibility]` | Guards `!contains(needs.*.result, 'failure') && !contains(needs.*.result, 'cancelled')` |
| `ci-release-gate` | `Phase 0 Mandatory Release Gate` | **All 12 jobs** (incl. `production-container`) | Checks out repo and executes `python3 .github/scripts/run_ci_test_ledger.py --evaluate-release-gate` validating every job (including every `skipped` job) against `classify-scope` outputs; fails closed if `classify-scope` failed, any required job is `skipped`/`missing`, or any job is `failure`/`cancelled` |

Existing required context names checked by `backend/tests/test_ci_workflow_contracts.py` remain verbatim.

---

## D. Positive & Negative Controls Matrix

| Control | Command / Harness | RC | Observed Gate / Output |
|---|---|---:|---|
| Pytest positive pass | `run_ci_test_ledger.py --run-lane pc-pass --fail-on-zero-collected --fail-on-unexpected-skip` | `0` | `coll=1 exec=1 pass=1 skip=0 err=0 gates=[] run_kind=release_gate` |
| Pytest empty file | `run_ci_test_ledger.py --run-lane nc-empty --fail-on-zero-collected` | `1` | `coll=0 gates=['zero_tests_collected', 'zero_tests_collected_per_target:...', 'pytest_exit_nonzero:5']` |
| Pytest **mixed passing + empty** | `run_ci_test_ledger.py --run-lane nc-mixed --fail-on-zero-collected -- pass.py empty.py` | `1` | `coll=1 pass=1 gates=['zero_tests_collected_per_target:.../test_empty.py', 'pytest_exit_nonzero:5']` |
| Pytest unexpected skip | `run_ci_test_ledger.py --run-lane nc-skip --fail-on-unexpected-skip` | `1` | `coll=1 skip=1 gates=['unexpected_skips_detected:1']` |
| Pytest collection / syntax error | `run_ci_test_ledger.py --run-lane nc-syntax` | `1` | `coll=0 exec=0 err=1 gates=['setup_or_collection_errors:1', 'pytest_exit_nonzero:2']` |
| Pytest missing target path | `run_ci_test_ledger.py --run-lane nc-missing` | `1` | `coll=0 gates=['missing_target:...', 'pytest_exit_nonzero:2']` |
| Non-PG URL (`sqlite:///:memory:`) | `run_ci_test_ledger.py --check-pg-url` | `2` | Rejected (`pg_check_failed`) |
| Empty `--resolve-pg-suites ""` | `run_ci_test_ledger.py --run-lane nc-empty-suites --resolve-pg-suites ""` | `2` | `gates=['invalid_pg_suites']` |
| Diagnostic synthetic labeling | `run_ci_test_ledger.py --run-lane diag --diagnostic-synthetic` | `0` | `run_kind=diagnostic_synthetic release_assertion=false` |
| PG15 positive / PG16 negative | `run_ci_test_ledger.py --check-pg-url --require-pg-major 15` vs `16` on PG 15.20 | `0` / `2` | PG15 verified `150020`; PG16 rejected |
| **`ci-release-gate` legitimate skip** (frontend-only PR) | `run_ci_test_ledger.py --evaluate-release-gate` (`test_pr01_ci_selection.py`) | `0` | `ok=true` (exempted backend/pg/container skipped; required jobs success) |
| **`ci-release-gate` required `pg-release-gate` skipped** | `run_ci_test_ledger.py --evaluate-release-gate` | `1` | `violations=['pg-release-gate:required_but_skipped']` |
| **`ci-release-gate` required `production-container` skipped** | `run_ci_test_ledger.py --evaluate-release-gate` | `1` | `violations=['production-container:required_but_skipped']` |
| **`ci-release-gate` `classify-scope` failure** | `run_ci_test_ledger.py --evaluate-release-gate` | `1` | Fails closed (`classify-scope:failure`) |
| Playwright **mixed passing + empty** | `run_real_app_e2e.py ... real-app-smoke.spec.ts _tmp_empty_nc.spec.ts` (`/tmp/p01-followup-pw-nc.json`) | `1` | `real-app-smoke.spec.ts: coll=1 pass=1`; `_tmp_empty_nc.spec.ts: coll=0`; `zero_collected_targets=['_tmp_empty_nc.spec.ts']` (temp spec deleted via `trap`) |
| **`R-003` valid v2 (7 callers)** | `test_r003_valid_v2_caller_requests_succeed_and_persist` (PG15) | `0` | All 7 return `200`/`201`, persist business rows, and commit `financial_intents.status='completed'` |
| **`R-003` malformed `426` (7 callers)** | `test_r003_malformed_ui_caller_shapes_rejected_426_zero_mutation` (PG15) | `0` | All 7 reject `426` with `code='client_upgrade_required'`, exact `reason`, and zero business + `financial_intents` mutations |
| **`R-001b` browser HTTP control** | `phase0-red-regressions.spec.ts` (`R-001b`) | `0` | Valid v2 `50` on `patB`; reload shows `[500, 0, 500]` / `[500, 50, 450]` (Arabic-Indic digits normalized), DB `[[patB, '50.00']]`, invoices `500`/`450`, header-indexed parsed CSV exact `450`/`50` (`0` rows for A) |

---

## E. Complete `R-001`–`R-015` Results & Classification (Closeout Verified)

Classifications: `PRODUCT_DEFECT` · `MISSING_FEATURE` · `PASSING_CONTROL`

| ID | Backend PG15 Result (`60` tests default & reverse identical: `23 pass / 37 fail`) | Browser E2E Result (Closeout, `/tmp/p01-close-browser.json`, **0 timeouts**) | Classification | Unverified Portion |
|---|---|---|---|---|
| **R-001** | `accounts_report`: **FAIL** returned `[pat_a, pat_b]` (ignores `file_number`); `payment_50_and_csv`: **PASS** (header-indexed parsed CSV `Current outstanding=450.00`, `Period balance=450.00`, `Paid in period=50.00`, zero A rows); `ai_duplicate_candidate`: **FAIL** emitted `row.id` instead of `clinic_file_number` | **`R-001` exact `A(id=200,file=198)` / `B(id=202,file=200)`:** **FAIL** `PatientAccounts` called `/api/v1/accounting/patients-report?skip=0&limit=20&outstanding_only=false&patient_id=200` and failed **before payment** (so wrong patient never paid); **`R-001b` browser HTTP control:** **PASS** (`7.8s`, Arabic-Indic UI rows `[500,0,500]` / `[500,50,450]`, DB, invoices, parsed CSV) | `PRODUCT_DEFECT` | Downstream UI modal payment step after exact `200`/`202` filter remains blocked by filter defect (covered independently via `R-001b` HTTP control) |
| **R-002** | `finance_search` (**110 patients**, earliest `file=5` & `file=NULL` strictly absent from `GET /api/v1/patients?limit=100` page 1; `5`, `200`, `٢٠٠`, `۲۰۰`, off-page, unassigned `NULL` verified via `_restricted_read`): **PASS**; `accounts_report` `٢٠٠` & `۲۰۰`: **FAIL** returned `[distractor, target]` | Arabic `٢٠٠` **FAIL** (`16.8s`); Persian `۲۰۰` **FAIL** (`15.8s`); `PatientSelect` (**110 patients**, both targets strictly absent from page 1, `غير مخصص|Unassigned` visible, DB `NULL` confirmed via restricted read): **PASS** (`6.4s`) | `PRODUCT_DEFECT` | — |
| **R-003** | Missing/v1/no-key/no-id guard (`426`, 0 rows): **PASS**; **7 valid v2 positive controls**: **PASS** (persisted + `completed` intent, eligible `treatment=200/payment=500`); **7 malformed negative controls**: **PASS** (`426`, exact `reason`, zero business + `financial_intents` mutations) | `RecordPaymentModal` control: **PASS** (`6.7s`); **ALL 7** real UI callers reached HTTP **`426`**: `PaymentModal` (`9.6s`), `discount` (`6.9s`), `refund` (`6.9s`), `transfer` (`8.5s`), `salary create` (`6.2s`), `salary reverse` (`6.2s`), `lab payment` (`6.1s`) | `PRODUCT_DEFECT` | `LabDetailsModal` settle-sheet, `LabOrdersTab.jsx:170`, and `QuickTreatmentSheet.jsx:888` lab-payment callers code-inspected only |
| **R-004** | `discount` (wrong file `99999`): **FAIL** HTTP `200` + persisted row; `refund` (wrong file `99999`): **FAIL** HTTP `200` + persisted row | N/A (UI omits field in R-003) | `PRODUCT_DEFECT` | — |
| **R-005** | **FAIL** `invoice.paid_total=5000.0` (exp `4000.00`), `remaining_total=7000.0` (exp `8000.00`); receipt preserved & `installment_payment_allocations.is_voided=True` & dashboard/comprehensive-stats matched `4000.00` | `PaymentsPage`: **FAIL** called `DELETE /api/v1/payments/5` (`409`) instead of `POST /void` (`7.8s`); `PatientBilling`: **FAIL** called `DELETE /api/v1/payments/...` (`409`) instead of `POST /void` (`6.7s`) | `PRODUCT_DEFECT` | Downstream receipt/report assertions preserved in both specs |
| **R-006** | `_verify_disposable_target()` verifies identical `(db, oid, cluster_name, port, postmaster_start_time)` on both `app_url` & `system_url`. `fresh_vs_stale_and_discovery`: **FAIL** neither `/auth/session` nor `/settings/tenant` exposes `restore_epoch=1`; `restore_gate_race` (SQL advisory locks): **PASS**; `real_restore_service_fences_pending_intent`: **FAIL** `CheckViolationError` (`status='fenced'` violates `ck_financial_intents_status_valid`); `real_restore_service_races_inflight_http_write`: **deterministic `pg_locks` + `pg_blocking_pids()` + `pg_stat_activity` proved `app_role` blocked by exclusive `GATE_NAMESPACE` restore owner**, `try...finally` cleanup guaranteed, commit `epoch=1`, receipt `2`, rollback verified, AND **FAIL** raced stale `epoch=0` HTTP write returned `404 Patient not found` instead of `409 restore_epoch_mismatch` | `RecordPaymentModal` after `restore_epoch=1`: **FAIL** HTTP `409` (`7.3s`) | `PRODUCT_DEFECT` | — |
| **R-007** | **ALL 9** workflows (`adjustment.{discount,refund,transfer}`, `salary.{create,reverse}`, `lab_payment.create`, `installment.{plan.create,collect,allocate}`): **FAIL** identically in default & reverse order (`injection_calls == 1`, `pending_intents == 1`, AND independent restricted-read persisted business mutations confirmed) | N/A | `PRODUCT_DEFECT` | — |
| **R-008** | **ALL 7** replay paths **FAIL** (`discount`/`refund` → unrelated adj #2 `200`; `transfer` → `200 []`; `payment.create`/`void` → `200 data=None`; `expense.create`/`lab_payment.create` → `200 result_ref`); all fixture `DELETE`s scoped with `AND tenant_id = %s` | N/A | `PRODUCT_DEFECT` | — |
| **R-009** | `stale_version_conflict`: **PASS**; `omitted_version`: **FAIL** HTTP `200`, `db_version=3`, decrypted allergy `''` (wiped!); `dirty_contact_update`: **PASS**; `receptionist_cannot_edit`: **PASS** (`403`) | **`R-009a` dirty-only**: **FAIL** phone-only `PUT` included untouched `medical_history` (`7.0s`); **`R-009b` 409 retention**: **PASS** (`6.5s`, modal kept open, `'01099997777'` retained, **both** API reread AND restricted typed DB read decrypted `'Penicillin allergy'`) | `PRODUCT_DEFECT` | — |
| **R-010** | **FAIL** HTTP `POST /treatments` (9000) + `POST /payments` (6000) created `0` `payment_allocations` and `0` `doctor_commission_postings` | N/A | `PRODUCT_DEFECT` | — |
| **R-011** | `explicit_split > net`: **FAIL**; `duplicate_treatment_ids`: **FAIL**; `automatic_overpayment (9000/2000/2700)`: **PASS**; `synchronized_concurrent` (`asyncio.Barrier(2)`): **FAIL** committed allocations=`12000.00` (expected `9000.00`) | N/A (no standalone HTTP explicit-split endpoint — not invented) | `PRODUCT_DEFECT` | Standalone HTTP endpoint intentionally absent |
| **R-012** | `comprehensive-stats`: exact `1600.00 / 400.00 / 1200.00` (**PASS**); `dashboard`: **FAIL** `outstanding=1200.0` (exp `1600.00`), missing `patient_credit_liabilities` and `net_position` | N/A | `PRODUCT_DEFECT` + `MISSING_FEATURE` | — |
| **R-013** | `voided_payment`: **FAIL** (`invoice.paid_total=900.0`, `profitability_trend=900.0`, `profitability.revenue=900.0` HTTP `200`, exp `300.00` — no `DataError`); `refund`: **FAIL** (`400.0` vs `300.00`); `archived_transfer`: **FAIL** (`dashboard.total_received=500.0` vs `300.00`); `closed_historical_period`: **PASS** | N/A | `PRODUCT_DEFECT` | — |
| **R-014** | `accrual_reporting_exact_decimal`: **FAIL** `net_accrual_result=4200.0` (exp `Decimal('7940.00')`); `unknown_historical_material_costs`: **FAIL** lacks explicit unknown-cost completeness disclosure | N/A | `PRODUCT_DEFECT` + `MISSING_FEATURE` | Oracle (`backend/testing/simulation/`) untouched |
| **R-015** | N/A (browser pagination & calendar) | **`R-015a1` Calendar**: **FAIL** missing all 15 today IDs (`8.0s`); **`R-015a2` Dashboard**: **FAIL** missing all 15 today IDs (`7.8s`); **`R-015b` Overnight Cairo (`23:30–00:30`, `America/New_York` viewer TZ)**: API overlap/dedup passed (`[apptId]`), **FAIL** `WeeklyCalendar.jsx` omits `nextDayThreshold="00:00:00"`, hiding tomorrow's `dayGridMonth` spillover (`17.4s`); **`R-015c` Page-2 retry (`PG_105`)**: **FAIL** UI never requested page 2 (`8.0s`); **`R-015d` Deep link (`DEEPLINK_MARKER`, distinct distractors)**: **PASS** (`6.1s`) | `PRODUCT_DEFECT` | — |

---

## F. Expanded Unbundled Financial Mutation Inventory (One Row per Operation & Caller)

All route prefixes cross-checked against `backend/main.py` and router declarations.

| Operation | Individual Caller | Method & Exact Route | v2 Guard | Expected Patient Identity | Idempotency | Restore Epoch | Tx Owner / Commits | Replay on Missing Row | Audit Log | Persisted-Effect Test | Status |
|---|---|---|---|---|---|---|---|---|---|---|---|
| Payment create | `RecordPaymentModal` (`billing.js:createPayment`) | `POST /api/v1/payments` | YES (`payments.py:72`) | Guesses from local PK | YES (`FinancialIntentService`) | Defaults `0` (409 after restore) | Router (`commit=False`) / **1** | `200 data=None` (**BUG**) | `log_admin_action` | `R-001b`, `R-003` E2E ctrl, `R-006`, `R-008` | **VERIFIED** |
| Payment create | `PaymentModal` (`PatientDetails` → `usePatientRecordActions.js:138`) | `POST /api/v1/payments` | YES | **Omits** (`426`) | YES | Defaults `0` | Router / **1** | `200 data=None` (**BUG**) | `log_admin_action` | `R-003` PG+E2E | **VERIFIED** |
| Payment create (AI) | `AIChat.jsx:1203` (`ai.js:20-21`) → `confirm_assistant_action_draft` | `POST /api/v1/ai/actions/{action_id}/confirm` | Restore gate (`require_assistant_restore_gate`) | Explicit (`verify_patient_identity`) | Action claim + advisory lock | Gate checks marker | Service (`commit=False`) / **1** | Receipt replay | `log_admin_action` + `EventService` | `test_pr20_subscriptions_and_ai_pg.py` | **PARTIAL** (not in R-008) |
| Payment create (AI gw) | `ai_gateway_workflow.py:confirm_draft` | **Internal service (no registered HTTP router)** | N/A | `require_explicit=True` | YES (`FinancialIntentService`) | None passed | Service / **1** | `result_ref.payment_id` | None in workflow | `test_pr20_subscriptions_and_ai_pg.py` | **UNVERIFIED** (missing row) |
| Payment void | `billing.js:voidPayment` (**0 prod UI callers**) | `POST /api/v1/payments/{id}/void` | YES (`payments.py:170`) | Not required | YES | Defaults `0` | Router (`commit=False`) / **1** | `200 data=None` (**BUG**) | `log_admin_action` | `R-005` PG, `R-008` PG | **VERIFIED** |
| Payment hard delete | `PaymentDetailDrawer` (`usePayments.js:156`) | `DELETE /api/v1/payments/{id}` | NO (blocked `409`) | N/A | NO | N/A | None / **0** | N/A | None | `R-005` E2E | **VERIFIED** |
| Payment hard delete | `PatientBilling` (`usePatientDetails.js:231`) | `DELETE /api/v1/payments/{id}` | NO (blocked `409`) | N/A | NO | N/A | None / **0** | N/A | None | `R-005` E2E | **VERIFIED** |
| Expense create | `ExpensesPage` (`billing.js:createExpense`) | `POST /api/v1/expenses` | YES (`expenses.py:120`) | N/A | YES | Defaults `0` | Router (`commit=False`) / **1** | `200 result_ref` (**BUG**) | `log_admin_action` | `R-008` PG | **VERIFIED** |
| Expense delete | `ExpensesPage` (`billing.js:deleteExpense`) | `DELETE /api/v1/expenses/{id}` | NO | N/A | NO | None | `crud.delete_expense` / **1** | N/A | `log_admin_action` | Code-inspected only | **UNVERIFIED** |
| General discount | `PatientAccountAdjustmentModal` (`billing.js:createPatientGeneralDiscount`) | `POST /api/v1/patient-adjustments/discount` | YES (`patient_adjustments.py:74`) | **UI omits (`426`); service never verifies (`R-004`)** | YES | Defaults `0` | Service commits before `complete_intent` / **2 (split)** | **`rows[0]` unrelated adj (`200`)** | `log_admin_action` | `R-003` PG+E2E, `R-004`, `R-007`, `R-008` | **VERIFIED** |
| Patient refund | `PatientAccountAdjustmentModal` (`billing.js:createPatientRefund`) | `POST /api/v1/patient-adjustments/refund` | YES (`patient_adjustments.py:141`) | **UI omits (`426`); service never verifies (`R-004`)** | YES | Defaults `0` | Service commits before `complete_intent` / **2 (split)** | **`rows[0]` unrelated adj (`200`)** | `log_admin_action` | `R-003` PG+E2E, `R-004`, `R-007`, `R-008` | **VERIFIED** |
| Credit transfer | `PatientAccountAdjustmentModal` (`billing.js:createPatientCreditTransfer`) | `POST /api/v1/patient-adjustments/transfer` | YES (`patient_adjustments.py:208`) | **UI omits source (`426`)**; service verifies both | YES | Defaults `0` | Service commits before `complete_intent` / **2 (split)** | `200 data=[]` (**BUG**) | `log_admin_action` | `R-003` PG+E2E, `R-007`, `R-008` | **VERIFIED** |
| Adjustment void | `PatientBilling` (`billing.js:voidPatientAccountAdjustment`) | `DELETE /api/v1/patient-adjustments/{id}` | NO | None | NO | None | Service / **1** | N/A | `log_admin_action` | Code-inspected only | **UNVERIFIED** |
| Installment plan create | `PatientInstallmentsSection` (`installments.js:createInstallmentPlan`) | `POST /api/v1/installments/plans` | YES (`installments.py:63`) | Not required | YES | Defaults `0` | Service commits before `complete_intent` / **2 (split)** | Raw `result_ref` | `log_admin_action` | `R-005`, `R-007` | **VERIFIED** |
| Installment collect | `PatientInstallmentsSection` (`installments.js:collectInstallmentPayment`) | `POST /api/v1/installments/plans/{id}/collect` | YES (`installments.py:118`) | Not required | YES | Defaults `0` | Service commits before `complete_intent` / **2 (split)** | Raw `result_ref` | `log_admin_action` | `R-005`, `R-007` | **VERIFIED** |
| Installment allocate existing | *(no frontend helper)* | `POST /api/v1/installments/plans/{id}/allocate` | YES (`installments.py:162`) | Not required | YES | Defaults `0` | Service commits before `complete_intent` / **2 (split)** | Raw `result_ref` | None | `R-007` | **VERIFIED** |
| Installment items edit | *(no frontend helper)* | `PATCH /api/v1/installments/plans/{id}/items` | NO | None | NO | None | Service / **1** | N/A | None | Code-inspected only | **UNVERIFIED** |
| Installment cancel | `PatientInstallmentsSection` (`installments.js:cancelInstallmentPlan`) | `POST /api/v1/installments/plans/{id}/cancel` | NO | None | NO | None | Service / **1** | N/A | `log_admin_action` | Code-inspected only | **UNVERIFIED** |
| Lab payment create | `LabDetailsModal.jsx:169` manual form (`labs.js:createLabPayment`) | `POST /api/v1/laboratories/{id}/payments` | YES (`laboratories.py:842`) | N/A | YES | **UI sends no key (`426`)** | Service commits before `complete_financial_intent` / **2 (split)** | `200 result_ref` (**BUG**) | None (`lab_service.py:1315`) | `R-003` PG+E2E, `R-007`, `R-008` PG | **VERIFIED** |
| Lab payment create | `LabDetailsModal.jsx:206` settle sheet (`labs.js:createLabPayment`) | `POST /api/v1/laboratories/{id}/payments` | YES | N/A | YES | **UI sends no key (`426`)** | Same / **2 (split)** | `200 result_ref` (**BUG**) | None | Code-inspected | **UNVERIFIED** (UI) |
| Lab payment create | `LabOrdersTab.jsx:170` (`labs.js:createLabPayment`) | `POST /api/v1/laboratories/{id}/payments` | YES | N/A | YES | **UI sends no key (`426`)** | Same / **2 (split)** | `200 result_ref` (**BUG**) | None | Code-inspected | **UNVERIFIED** (UI) |
| Lab payment create | `QuickTreatmentSheet.jsx:888` (`labs.js:createLabPayment`) | `POST /api/v1/laboratories/{id}/payments` | YES | N/A | YES | **UI sends no key (`426`)** | Same / **2 (split)** | `200 result_ref` (**BUG**) | None | Code-inspected | **UNVERIFIED** (UI) |
| Lab payment allocate | `LabDetailsModal.jsx:265` (`labs.js:allocateLabPayment`) | `POST /api/v1/laboratories/{id}/payments/{pid}/allocate` | NO | N/A | NO | None | Service (`lab_service.py:1372`) / **1** | N/A | `log_admin_action` (`L1422`) | Code-inspected only | **UNVERIFIED** |
| Lab payment deallocate (reversal) | `LabDetailsModal.jsx:286` (`labs.js:deallocateLabPayment`) | `DELETE /api/v1/laboratories/{id}/payments/{pid}/allocation` | NO | N/A | NO | None | Service (`lab_service.py:1438`) / **1** | N/A | `log_admin_action` (`L1464`) | Code-inspected only | **UNVERIFIED** |
| Lab order create | `useTreatmentOperations.js:137` (`labs.js:createLabOrder`) | `POST /api/v1/lab-orders` | NO (`laboratories.py:279`) | None | NO | None | `LabService.create_lab_order` / **1** | N/A | None | Code-inspected only | **UNVERIFIED** |
| Lab order create | `LabOrdersTab.jsx:301` (`labs.js:createLabOrder`) | `POST /api/v1/lab-orders` | NO | None | NO | None | Same / **1** | N/A | None | Code-inspected only | **UNVERIFIED** |
| Lab order create (legacy) | `LabHandoffSheet.jsx:162` (`labs.js:createLabOrder`) | `POST /api/v1/lab-orders` | NO | None | NO | None | Same / **1** | N/A | None | Code-inspected only | **UNVERIFIED** |
| Clinical lab handoff | `LabHandoffSheet.jsx:161` (`labs.js:dispatchLabHandoff`) | `POST /api/v1/patients/{patient_id}/clinical-work-items/{work_item_id}/lab-handoff` | NO (`laboratories.py:949`) | Visibility check only | Work-item dedup | None | `LabService.create_clinical_lab_handoff` / **1** | N/A | None | Code-inspected only | **UNVERIFIED** |
| Lab order update | `GlobalLabOrdersModal.jsx:49` (`labs.js:updateLabOrder`) | `PUT /api/v1/lab-orders/{order_id}` | NO (`laboratories.py:471`) | None | NO | None | `LabService.update_lab_order` / **1** | N/A | None | Code-inspected only | **UNVERIFIED** |
| Lab order update | `LabDetailsModal.jsx:184` (`labs.js:updateLabOrder`) | `PUT /api/v1/lab-orders/{order_id}` | NO | None | NO | None | Same / **1** | N/A | None | Code-inspected only | **UNVERIFIED** |
| Lab order update | `LabOrdersTab.jsx:290,329` (`labs.js:updateLabOrder`) | `PUT /api/v1/lab-orders/{order_id}` | NO | None | NO | None | Same / **1** | N/A | None | Code-inspected only | **UNVERIFIED** |
| Lab order update | `QuickTreatmentSheet.jsx:1050` (`labs.js:updateLabOrder`) | `PUT /api/v1/lab-orders/{order_id}` | NO | None | NO | None | Same / **1** | N/A | None | Code-inspected only | **UNVERIFIED** |
| Lab order cancel | *(no frontend helper found)* | `POST /api/v1/lab-orders/{order_id}/cancel` | NO (`laboratories.py:543`) | None | NO | None | `LabService.cancel_lab_order` / **1** | N/A | None | Code-inspected only | **UNVERIFIED** |
| Lab order delete | `LabOrdersTab.jsx:217` (`labs.js:deleteLabOrder`) | `DELETE /api/v1/lab-orders/{order_id}` | NO (`laboratories.py:601`) | None | NO | None | `LabService.delete_lab_order` / **1** | N/A | None | Code-inspected only | **UNVERIFIED** |
| Salary create | `PayrollPage` / `SalaryPaymentDrawer` (`financials.js:recordSalaryPayment`) | `POST /api/v1/accounting/salaries` | YES (`accounting.py:304`) | N/A | YES | **UI sends no key (`426`)** | Service commits before `complete_intent` / **2 (split)** | Raw `result_ref` | `log_admin_action` | `R-003` PG+E2E, `R-007` | **VERIFIED** |
| Salary reverse | `PayrollPage` (`financials.js:reverseSalaryPayment`) | `POST /api/v1/accounting/salaries/{id}/reverse` | YES (`accounting.py:403`) | N/A | YES | **UI sends no key (`426`)** | Service commits before `complete_intent` / **2 (split)** | Raw `result_ref` | `log_admin_action` | `R-003` PG+E2E, `R-007` | **VERIFIED** |
| **Salary physical delete (Amendment 5)** | `PayrollPage.jsx:604` (`financials.js:deleteSalaryPayment`) | `DELETE /api/v1/accounting/salaries/{id}` | **NO (STILL LIVE)** | N/A | NO | None | Service (`accounting.py:462`) / **1 (hard delete)** | N/A | `log_admin_action` | Code-inspected | **UNVERIFIED** (runtime) |
| Doctor policy create | `financials.js:createDoctorPolicy` | `POST /api/v1/accounting/doctor-policies` | NO (`accounting.py:724`) | N/A | NO | None | `CommissionService.create_policy` / **1** | N/A | **None** | `R-010` PG | **VERIFIED** (creation) |
| Period lock close | `financials.js:closeCommissionPeriod` | `POST /api/v1/accounting/period-locks/{period_month}/close` | NO (`accounting.py:775`) | N/A | NO | None | `CommissionService.close_period` / **1** | N/A | **None** | `R-013` PG (`close_period`) | **VERIFIED** (service) |
| Staff compensation patch | `StaffSettingsDrawer` (`financials.js:patchStaffCompensation`) & `financials.js:updateHireDate` (`L87-88`) | `PATCH /api/v1/accounting/staff-compensation/{user_id}` | NO (`accounting.py:151`) | N/A | NO | None | `CompensationSettingsService` (`finance_summary_service.py:604`) / **1** | N/A | `log_admin_action` (`L650`) | Code-inspected | **UNVERIFIED** |
| Staff compensation compat PUT | *(no frontend caller found)* | `PUT /api/v1/accounting/staff-compensation/{user_id}` | NO (`accounting.py:167`) | N/A | NO | None | Same (`CompensationSettingsService`) / **1** | N/A | `log_admin_action` (`L650`) | Code-inspected | **UNVERIFIED** |
| Staff hire-date PUT | *(unused by frontend `updateHireDate`, which calls `PATCH` above)* | `PUT /api/v1/accounting/staff/{user_id}/hire-date` | NO (`accounting.py:194`) | N/A | NO | None | `AccountingService.update_employee_hire_date` (`L1369`) / **1** | N/A | `log_admin_action` (`L1384`) | Code-inspected | **UNVERIFIED** |
| Clinic backup export | Settings backup UI | `GET /api/v1/settings/backup/archive` | Admin + `CLINIC_BACKUP_MANAGE` | N/A | Read-only | Locks `GATE_NAMESPACE` | Router (`tenant_backups.py:65`) / **1** | N/A | None | `R-006` PG | **VERIFIED** |
| Clinic restore preview | Settings backup UI | `POST /api/v1/settings/backup/preview` | Admin + `CLINIC_BACKUP_MANAGE` | N/A | Creates operation | N/A | Service (`tenant_backups.py:91`) / **1** | N/A | None | `R-006` PG | **VERIFIED** |
| Clinic restore confirm & run | Settings backup UI + `run_confirmed_restore` (`tenant_restore_coordinator.py`) | `POST /api/v1/settings/backup/confirm` | Password + preview digest | N/A | One-use confirm | Bumps `restore_epoch` | `bypass_rls` atomic tx / **1** | N/A | `log_admin_action` (`tenant_backups.py:158`) | `R-006` PG (`fenced` crash + deterministic `pg_locks` race) | **VERIFIED** (2 red bugs!) |
| Clinic restore status / image ops | Settings backup UI | `GET /api/v1/settings/backup/operations/{operation_id}`, `GET /api/v1/settings/backup/image-operations` | Admin + `CLINIC_BACKUP_MANAGE` | N/A | Read-only | N/A | Read-only / **0** | N/A | None | Code-inspected | **UNVERIFIED** |
| Subscription payment record | `admin.js:recordSubscriptionPayment` | `POST /api/v1/admin/subscriptions/payments` | Platform (`require_super_admin`) | N/A | `idempotency_key` / `provider_payment_id` | N/A | Service (`admin_subscriptions.py:198`) / **1** | Service dedup | Subscription audit | `test_pr20_subscriptions_and_ai_pg.py` | **PARTIAL** |
| Subscription webhook | Provider HMAC webhook | `POST /api/v1/admin/subscriptions/webhooks/provider` | HMAC + timestamp | N/A | `provider_payment_id` | N/A | Service (`admin_subscriptions.py:226`) / **1** | Service dedup | Subscription audit | `test_pr20_subscriptions_and_ai_pg.py` | **PARTIAL** |
| Subscription payment delete | `admin.js:deleteSubscriptionPayment` | `DELETE /api/v1/admin/subscriptions/payments/{payment_id}` | Platform (`require_super_admin`) | N/A | NO | N/A | Raises HTTP `409` ("Finalized receipts are immutable", `subscription_service.py:1188`) / **0** | N/A | None | Code-inspected | **UNVERIFIED** (runtime) |

---

## G. Newly Uncovered Defects (Pass 1 + Pass 2 + Closeout)

1. **`ck_financial_intents_status_valid` crashes real clinic restore on PG15 (`R-006`):** `backend/services/tenant_archive_import.py:296` updates pending intents to `status='fenced'`, which violates `backend/models/financial_intent.py:39` (`CHECK (status IN ('pending', 'completed', 'failed'))`). Any clinic restore with a pending `financial_intents` row aborts and rolls back on PostgreSQL 15.
2. **Raced stale `epoch=0` HTTP payment leaks `404` instead of `409 restore_epoch_mismatch` (`R-006`):** Deterministic `pg_locks`/`pg_blocking_pids()` proof confirmed the `app_role` HTTP writer blocks against the restore session owning the exclusive `GATE_NAMESPACE` advisory lock (`financial_intents` FK `FOR KEY SHARE` vs restore's `FOR UPDATE` locks on `tenants`/`users` before reaching `payments` trigger). When restore commits `restore_epoch=1`, regenerated `patients.id` causes the resumed writer to return `404 Patient not found` before epoch fencing runs.
3. **`WeeklyCalendar.jsx` suppresses overnight `23:30–00:30` `dayGridMonth` spillover (`R-015b`):** Backend `include_overlapping=true` returns the appointment for both Cairo days, but `WeeklyCalendar.jsx` omits `nextDayThreshold="00:00:00"` (FullCalendar default `09:00:00` hides `00:30` spillover into tomorrow's cell).
4. **Previously discovered in Pass 1 (all still red):** `R-001` (`patients-report` ignores `file_number`, `PatientAccounts` sends `patient_id=200`, AI duplicate helper emits `row.id`), `R-002` (Arabic/Persian digits), `R-003` (7 UI callers HTTP `426`), `R-004` (discount/refund ignore wrong `expected_clinic_file_number`), `R-005` (invoice includes voided payments + both UIs call `DELETE` `409`), `R-006` (bootstrap omits `restore_epoch`), `R-007` (all 9 split-commit workflows), `R-008` (all 7 silent `200` replay paths), `R-009` (omitted version wipes allergy + `EditPatientModal` sends non-dirty `medical_history`), `R-010`/`R-011` (0 HTTP postings + concurrent `12000` vs `9000`), `R-012`/`R-013`/`R-014` (`dashboard` omits credit/net; `metrics.profitability` returns `200 / 900.0` not `DataError`; `accrual_view` returns `4200.0` vs `7940.00` without unknown-cost disclosure), `R-015` (Calendar & Dashboard miss all 15 today IDs; no page-2 cursor fetch), **Amendment 5** (`DELETE /accounting/salaries/{id}` live), **missing audit logs** (`doctor-policies`, `period-locks`, `lab-orders*`, `lab-handoff`, `lab_payment.create`), and **2 AI tests** (`test_audit_log_persistence`, `test_intent_scoring`).

---

## H. Exact Changed Files (Phase 0.1 delta on `ebb7383e`)

- `scripts/ops/synthetic_pg_harness.py` — strict `require_major` check + `SHOW server_version` / `server_version_num` + `pg_major` property.
- `scripts/ops/run_pg15_pytest.py` *(new test-only helper)* — self-contained disposable PG15 pytest runner (restricted roles, scrubbed synthetic env, `--reverse` via `tempfile.TemporaryDirectory()` plugin).
- `.github/scripts/run_ci_test_ledger.py` — per-file execution & counts, setup/collection split, redaction, zero-collected/missing-path guards, `--require-pg-major`, `--artifacts-dir`, `--diagnostic-synthetic`, `--evaluate-release-gate`.
- `.github/workflows/ci.yml` — decoupled `pg-release-gate` (PR-23 Playwright + PG15), `ai-tests`, `real-app-e2e` (sanitized ledger-only artifact upload), `e2e` & `production-container` cancelled guards, `ci-release-gate` (includes `production-container`, runs `--evaluate-release-gate`).
- `scripts/ops/run_real_app_e2e.py` — strict PG15, missing-spec check, per-spec zero-collected/skip guard, `_norm_spec_key` fix, shared process-only `ENCRYPTION_KEY` in `pw_env` (never logged), expanded ciphertext/email/phone redaction.
- `backend/ci_tests/test_pr00_synthetic_and_audits_pg.py` — Part A HEAD constraint proof + Part B **explicitly labeled simulated pre-PR14 fixture** (`dentix_synth_sim_prepr14`, `alembic_version` left empty, never rewritten).
- `backend/tests/test_pr01_ci_selection.py` — EOF whitespace fixed, workflow decoupling/artifact/cancelled-guard checks, ledger controls, `ci-release-gate` required-skipped vs legitimate-skip controls.
- `backend/ci_tests/test_phase0_red_regressions_pg.py` — real FastAPI/auth/CSRF, zero `dependency_overrides`, **same-DB `app_url`/`system_url` disposable guard**, tenant-scoped `DELETE`s, **`R-001` header-indexed parsed CSV**, **`R-002` 110-patient true off-page + `NULL` check**, **`R-003` split into 7 valid v2 positive controls + 7 malformed `426` zero-mutation negative controls**, **`R-006` deterministic `pg_locks`/`pg_blocking_pids()` waiter proof + `try...finally` cleanup** + `fenced` defect test, `R-007` (9), `R-008` (7), `R-011` concurrency (`12000 vs 9000`).
- `frontend/e2e/phase0-red-regressions.spec.ts` — **23 real-app browser tests**, 0 timeouts, 0 fixed `waitForTimeout`, **`R-001` exact `A(id=200,file=198)`/`B(id=202,file=200)` filter guard before payment**, **`R-001b` browser HTTP v2 positive control** (Arabic-Indic digit normalization + parsed CSV), **`R-002` 110-patient true off-page + `NULL` check**, all 7 `R-003` UI callers, both `R-005` UI void flows, `R-009a`/`R-009b`, `R-015a1`/`a2`/`b`/`c`/`d`.
- `docs/testing/PHASE0_REMEDIATION_EVIDENCE_AND_HANDOFF.md` — this sanitized handoff document.
- `docs/product/CURRENT_STATE.md` — concise ≤10-line state card update.

---

## I. Self-Contained Repeatable Execution Commands & Verified Exit Codes

All commands run directly from the repository root with zero external `/tmp` wrapper dependencies:

```bash
source .venv/bin/activate
export PYTHONPATH=. ENVIRONMENT=test

# 1. CI selection, contracts, classifier & release-gate skip controls (exit 0: 124 passed)
python scripts/ops/run_pg15_pytest.py -- \
  backend/tests/test_pr01_ci_selection.py \
  backend/tests/test_ci_workflow_contracts.py \
  backend/tests/test_ci_classifier.py \
  backend/tests/test_ci_promotion_reconciliation.py

# 2. PG15 Phase 0 red regressions + PR00 (exit 1 expected: 63 collected, 26 passed, 37 failed, 0 errors, 0 skipped)
python scripts/ops/run_pg15_pytest.py -- \
  --confcutdir=backend/ci_tests \
  --junitxml=/tmp/p01-close-pg.xml \
  backend/ci_tests/test_phase0_red_regressions_pg.py \
  backend/ci_tests/test_pr00_synthetic_and_audits_pg.py

# 3. Reverse-order PG15 Phase 0 red regressions (exit 1 expected: 60 collected, 23 passed, 37 failed, 0 errors, 0 skipped)
python scripts/ops/run_pg15_pytest.py --reverse -- \
  --confcutdir=backend/ci_tests \
  --junitxml=/tmp/p01-close-pg-reverse.xml \
  backend/ci_tests/test_phase0_red_regressions_pg.py

# 4. Real-app browser E2E (exit 1 expected: smoke 1/1 PASS; phase0-red 5 pass / 18 product-defect fail, 0 timeouts)
python scripts/ops/run_real_app_e2e.py \
  --log-dir /tmp/p01-close-logs \
  --json-output /tmp/p01-close-browser.json \
  frontend/e2e/phase0-red-regressions.spec.ts \
  frontend/e2e/real-app-smoke.spec.ts

# 5. Hygiene (exit 0)
ruff check --config ruff.toml \
  backend/ci_tests/test_phase0_red_regressions_pg.py \
  backend/ci_tests/test_pr00_synthetic_and_audits_pg.py \
  backend/tests/test_pr01_ci_selection.py \
  scripts/ops/run_real_app_e2e.py \
  scripts/ops/run_pg15_pytest.py \
  .github/scripts/run_ci_test_ledger.py
git diff --check
```

---

## J. Remaining Limitations & Honest Boundaries

- Remote GitHub Actions execution on clean `ubuntu-24.04` runners was **not** triggered (no push/CI polling allowed).
- `R-001` post-filter browser steps (modal payment, reload, unfiltered `/finance/patient-accounts` row verification, DB/invoice/CSV assertions inside `R-001`) remain blocked by the pre-payment filter defect (`R-001b` exercises the downstream reload/DB/invoice/CSV path independently via HTTP).
- No actual production payout or doctor settlement execution evidence exists in Phase 0.1 (only synthetic fixtures and `CommissionService` allocation/concurrency tests).
- Dentix's earliest Alembic revision (`ceb1e9e1108c`) is a no-op assuming pre-existing tables, so migrating an empty DB to `20261226a003` is impossible without editing applied migrations; PR00 Part B therefore uses an explicitly labeled simulated pre-PR14 fixture (`dentix_synth_sim_prepr14`) with `alembic_version` left empty.
- No standalone HTTP endpoint exists for `R-011` explicit split allocations (not invented; tested directly through `CommissionService`).
- Destructive `DELETE /api/v1/accounting/salaries/{id}`, lab allocate/deallocate, lab-order CRUD (`POST`/`PUT`/`DELETE`/`cancel`/`lab-handoff`), expense delete, adjustment void, installment cancel/edit, staff compensation `PATCH`/`PUT` & `PUT /staff/{user_id}/hire-date`, backup status/image-ops, and subscription payment delete (`409` immutable, `0` commits) remain code-inspected only (`UNVERIFIED` runtime).
- `R-003` `LabDetailsModal` settle-sheet, `LabOrdersTab.jsx:170`, and `QuickTreatmentSheet.jsx:888` lab-payment UI callers remain code-inspected (`LabDetailsModal` manual form is browser-verified `426`).
- Flutter (`dentix_mobile/`) and financial oracle (`backend/testing/simulation/`) were not modified or run.

---

## K. Manual Acceptance Steps (for Codex / Owner)

1. Run `git diff --check` and `git status --short` — confirm only the 11 scoped files changed/added, `.codex-attachments/` untouched, no untracked temp files.
2. Confirm `git diff --stat docs/product/CURRENT_STATE.md` is `<= 10` lines.
3. Run the self-contained commands in §I and confirm exact counts (`124/124` CI PASS; `26 pass / 37 fail` PG15 combined with PR00 `3/3` PASS; reverse order `23 pass / 37 fail`; browser `smoke 1/1`, `phase0-red 5 pass / 18 fail` with 0 timeouts).
4. Review `/tmp/p01-close-browser.json`, `/tmp/p01-close-pg.xml`, `/tmp/p01-close-pg-reverse.xml`, `/tmp/p01-followup-pw-nc.json`, `/tmp/phase0-pg21-logs/summary.json`, and `/tmp/phase01-ai-ledger.json` for sanitized output (zero secrets, DB passwords, JWTs, CSRF tokens, or Fernet ciphertext).
5. Verify PR00 Part B never writes to `alembic_version` (`alembic_version is None` asserted) and HEAD constraints remain intact.
6. Sign off Phase 0.1 as a red-first evidence baseline before opening Phase 1 runtime remediation PRs.

---

## L. Owner Amendments 1–7 Reconciliation

- **Amendment 1 (Clinical P0 in Phase 1 — `R-009`):** Dirty-only updates across all update entry points, mandatory protected `version` (explicitly reject omitted), structured conflict, retain unsaved edits, never auto-merge `medical_history`, and server-side receptionist enforcement.
  - *Phase 0.1 evidence:* `R-009` PG15 (`stale_version_conflict`, `dirty_contact_update`, `receptionist_cannot_edit` `403` pass; `omitted_version` red — `200`, `db_version=3`, allergy wiped) and browser (`R-009a` dirty-only red — phone-only `PUT` includes untouched `medical_history`; `R-009b` `409` retention pass via API reread and restricted typed DB read). Additional patient update entry points beyond `EditPatientModal` / `PUT /api/v1/patients/{id}` remain unverified here.
- **Amendment 2 (Financial Replay P0 — `R-008`):** Resolve the exact original scoped by tenant, actor, authorization, operation, and target; return an explicit reconciliation error when missing; never substitute unrelated rows or fabricate `200`; audit all replay handlers.
  - *Phase 0.1 evidence:* All 7 tested replay handlers on PG15 failed (`discount`/`refund` → unrelated adj #2 `200`; `transfer` → `200 []`; `payment.create`/`void` → `200 data=None`; `expense.create`/`lab_payment.create` → `200 result_ref`); fixture `DELETE`s scoped with `AND tenant_id = %s`. AI action confirm and internal gateway missing-row replay remain unverified.
- **Amendment 3 (Authoritative Restore Epoch — `R-006`):** Use an authoritative server-exposed `restore_epoch`; never silently default to `0` or relabel unresolved operations; exercise real restore gate races without generalizing that all writes fail identically.
  - *Phase 0.1 evidence:* Only callers sending `X-Tenant-Restore-Epoch: 0` via `executeFinancialOperation` deterministically hit `409` post-restore (other callers hit `426` earlier or bypass contract/epoch entirely). `/auth/session` and `/settings/tenant` omit `restore_epoch=1`; real `run_confirmed_restore` crashes on pending intent (`status='fenced'` vs `ck_financial_intents_status_valid`); deterministic `pg_locks`/`pg_blocking_pids()` proof confirms the `app_role` HTTP writer blocks against the exclusive `GATE_NAMESPACE` restore owner, and the resumed stale `epoch=0` write leaks `404` instead of `409 restore_epoch_mismatch`.
- **Amendment 4 (Commission P0 — `R-010`, `R-011`):** Reject the whole explicit overflow (zero entries persisted), group repeated `treatment_id`s, enforce concurrency and deterministic locks, exclude future/ineligible treatments, and account for discounts, refunds, corrections, and voids. Automatic `11000` at 30% over `9000` net must yield `9000` earned + `2000` credit + `2700` commission; invalid explicit splits must commit zero entries. Preserve owner-approved financial rules: cost-recovery-first models 4/5, allocation-date rates 3–5, eligible post-departure entitlements, immutable settlements, and original-rate refund clawbacks.
  - *Phase 0.1 evidence:* `R-010` HTTP red (`0` `payment_allocations`, `0` `doctor_commission_postings`); `R-011` explicit overflow, duplicate `treatment_id`s, and synchronized concurrent (`12000.00` vs `9000.00`) red; automatic `9000/2000/2700` control passed. No standalone HTTP explicit-split endpoint exists (not invented), and no actual production payout or doctor settlement execution evidence exists in Phase 0.1.
- **Amendment 5 (Receipt/Audit Preservation & Reversal Semantics — `R-005`, `R-013`, Payroll):** Preserve receipts and audit trails; distinguish void, cash refund, allocation reversal, salary reversal, closed-period corrections, and current vs historical as-of views; avoid any global retroactive void filter; contain physical salary deletion.
  - *Phase 0.1 evidence:* `R-005` PG confirmed receipt preserved and `installment_payment_allocations.is_voided=True` while `invoice.paid_total` stayed `5000.0`; both browser UIs (`PaymentsPage`, `PatientBilling`) called `DELETE` (`409`) instead of `POST /void`. `R-013` isolated void, refund, archived transfer (red), and closed historical period (pass). Physical `DELETE /api/v1/accounting/salaries/{id}` remains live from `PayrollPage.jsx:604` (code-inspected; runtime unverified).
- **Amendment 6 (Real-App E2E Discipline):** Real-app E2E starts in Phase 0.1 and runs per subsequent correction; Phase 5 covers comprehensive E2E and annual simulation.
  - *Phase 0.1 evidence:* `24` real-app tests executed against built `frontend/dist` + live FastAPI (`ENFORCE_V2_FINANCIAL_CONTRACT=1`) + PG `15.20` (`smoke 1/1`, `phase0-red 5/18`, `0` selector timeouts, zero mocked success). Not all possible application workflows or UI callers are exercised yet; `R-001` post-filter browser steps remain blocked by the pre-payment filter defect.
- **Amendment 7 (Independent Oracle & Exact Decimal Accounting — `R-012`, `R-014`):** `IndependentEventOracle` remains independent and never mirrors product defects; unknown historical ratios/costs are explicitly surfaced as unknown with reconciliation limits; exact `Decimal` with owner-approved rounding (`7940.00`).
  - *Phase 0.1 evidence:* `backend/testing/simulation/` oracle was untouched. `R-012` confirmed `comprehensive-stats` `1600.00 / 400.00 / 1200.00` pass while `dashboard` omits `patient_credit_liabilities` and `net_position` (`outstanding=1200.0` vs `1600.00`). `R-014` red: `accrual_view.net_accrual_result=4200.0` (expected `Decimal('7940.00')`) and lacks explicit unknown historical material cost completeness disclosure.

### CI & Harness Engineering Notes (Separate from Owner Amendments 1–7)

- **Workflow separation & PR-23 deps:** `.github/workflows/ci.yml` decouples `pg-release-gate` (PR-23 Playwright Chromium + strict PG15), `ai-tests`, `real-app-e2e` (sanitized ledger-only artifact upload), `e2e` and `production-container` cancelled guards, and `ci-release-gate` (validating every skipped job against `classify-scope`, including `production-container`).
- **Runner integrity & sanitization:** Per-target zero-collected rejection (pytest & Playwright), missing-path rejection, setup/collection split, expanded redaction (URLs, Bearer, keys, JWT, Fernet ciphertext, email, phone), verified same-DB `app_url`/`system_url` disposable guard, tenant-scoped fixture `DELETE`s, explicitly labeled PR00 simulated pre-PR14 fixture (`alembic_version` left empty), shared process-only `ENCRYPTION_KEY` for `R-009b`, and self-contained `scripts/ops/run_pg15_pytest.py` (`--reverse`, no external `/tmp` wrappers).
- **Test-integrity fixes tracked in closeout:** `R-003` backend malformed-payload split (`7` valid v2 + `7` malformed `426` zero-mutation controls), `R-001` exact `200/198` & `202/200` filter guard + `R-001b` HTTP control + header-indexed parsed CSV, `R-002` 110-patient true off-page + `NULL` check, `R-006` deterministic `pg_locks`/`pg_blocking_pids()` waiter proof + `try...finally` cleanup, full 21-row unmodified §B.0 baseline, and expanded §F inventory.

---

## M. Future Phase 1 Remediation Breakdown (Product Fixes — Out of Scope Here)

1. **P0 — Commission Integrity (`Amendment 4`: `R-010`, `R-011`):**
   - Wire payment creation to `CommissionService.allocate_payment` under deterministic row locks (`SELECT ... FOR UPDATE` on treatment), reject whole explicit overflow and group repeated `treatment_id`s (zero entries on invalid splits), exclude future/ineligible treatments, account for discounts/refunds/corrections/voids, and preserve cost-recovery-first models 4/5, allocation-date rates 3–5, post-departure entitlements, immutable settlements, and original-rate refund clawbacks.
2. **P0 — Clinical Concurrency & Update Safety (`Amendment 1`: `R-009`, all update entry points):**
   - Require protected `version` on `PUT /api/v1/patients/{id}` and every patient update entry point (explicitly reject omitted version with structured conflict), send dirty-only fields from `EditPatientModal.jsx` and any other update callers, retain unsaved edits, never auto-merge `medical_history`, and enforce receptionist restrictions server-side.
3. **P0 — Identity & v2 Contract (`R-001`, `R-002`, `R-003`, `R-004`):**
   - Support normalized `file_number` (incl. Arabic/Persian digits) on `/accounting/patients-report` and update `usePatientAccounts.js`.
   - Fix AI duplicate helper (`assistant_actions_service.py:507`) to emit `clinic_file_number`, not `row.id`.
   - Wire `Idempotency-Key`, authoritative `restore_epoch`, and explicit `expected_clinic_file_number` in all 7 UI callers (plus additional lab-payment callers `LabOrdersTab.jsx:170`, `QuickTreatmentSheet.jsx:888`, `LabDetailsModal.jsx:206`); enforce `verify_patient_identity` inside discount/refund services.
4. **P0 — Atomic Financial Intents, Exact Replay & Authoritative Restore Epoch (`Amendments 2 & 3`: `R-006`, `R-007`, `R-008`):**
   - Pass `commit=False` across all 9 split-commit services so business write + `complete_intent` commit atomically.
   - Resolve exact original scoped by tenant, actor, authorization, operation, and target across all replay handlers (incl. AI handlers), returning an explicit `409` reconciliation error when missing (never substituting unrelated rows or fabricating `200`).
   - Fix `ck_financial_intents_status_valid` vs `tenant_archive_import.py:296` (`status='fenced'`).
   - Check `X-Tenant-Restore-Epoch` before `patient_id` lookup in `POST /api/v1/payments` so raced stale writes return `409 restore_epoch_mismatch` instead of `404`.
   - Expose authoritative `restore_epoch` from `/auth/session` / `/settings/tenant` and consume it in `executeFinancialOperation` (never silently defaulting to `0`).
5. **P1 — Receipt Preservation, Reversal Semantics, Audit Logs & Exact Decimal Reporting (`Amendments 5 & 7`: `R-005`, `R-012`, `R-013`, `R-014`, Payroll):**
   - Switch `PaymentsPage` & `PatientBilling` from `DELETE` to `POST /payments/{id}/void`; contain/replace physical `DELETE /api/v1/accounting/salaries/{id}` with reversal-only flow.
   - Add `log_admin_action` coverage to `doctor-policies`, `period-locks`, `lab-orders*`, `lab-handoff`, and `lab_payment.create`.
   - Distinguish void, cash refund, allocation reversal, salary reversal, closed-period corrections, and current vs historical as-of without a global retroactive void filter; exclude archived transfers from dashboard `total_received`.
   - Expose `gross_receivables`, `patient_credit_liabilities`, and `net_position` on `/stats/dashboard`.
   - Fix `accrual_view` using exact `Decimal` approved rounding to deduct COGS (`60`) + incurred lab cost (`2000`) → `Decimal('7940.00')` and surface unknown historical material ratios/costs explicitly with reconciliation limits, keeping `IndependentEventOracle` independent.
6. **P1 — Appointments Pagination & Overnight Calendar (`R-015`, `Amendment 6`):**
   - Fetch date-scoped appointments / complete cursor pagination on Calendar & Dashboard, surface retryable page-2 errors, and set `nextDayThreshold="00:00:00"` on `WeeklyCalendar.jsx`.
   - Re-run real-app E2E after each subsequent correction; schedule comprehensive E2E and annual simulation for Phase 5.
7. **P2 — AI Test Gate (`backend/ai/tests/`):**
   - Provide deterministic test encryption key setup for `test_audit_log_persistence`.
   - Investigate and fix the root cause behind `test_intent_scoring` (`skip_llm=True` vs expected `False`) — do NOT rewrite assertions to accept defective product behavior.
