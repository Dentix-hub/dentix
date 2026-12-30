# DENTIX confirmed defects • local acceptance record, 2026-12-30

Base `269cf3fc43985211fd506533130e8b3cfdf375b8` on staging. All three slices are HIGH_RISK. Synthetic users and isolated PostgreSQL 15.20 databases only. Upgrade coverage ran production migrations through b1347841 and 344a6304, then the candidate. Browser tests used Chromium with the built frontend and real FastAPI. No schema, ledger rules, commission rules, production data or CI changes. Results from overlapping suites must not be added together.

## Findings before the fix

- BUG-01 failed 7 of 25 component checks. The owner saw 750 due. The financial receptionist requested treatment data despite lacking clinical read access. The summary API already returned the right totals.
- BUG-05 failed 7 of 8 component checks. With the response held, the browser showed two receipt rows instead of one.
- BUG-02 failed all 10 initial document checks under mandatory durable storage. A PDF returned 503 with a connected provider fixture. The pending file could also be opened in the UI.

## Evidence after integration

| Scenario and scope | Observed result | Evidence |
| --- | --- | --- |
| Owner and reception without clinical read | Both showed 1,000 invoiced, 250 paid and 750 due. Reception issued no treatment request. | bug01-reception-balance.spec.ts |
| Net invoice, missing summary, permissions | 1,000 minus 100 and 950 paid gives 50 credit. Unavailable summaries disable balance-dependent actions. Wrong clinic and missing permissions denied. | PatientBilling.test.jsx, PatientDetails.billingAccess.test.jsx, test_r012_patient_position_pg.py |
| Offline and held response | No offline POST or automatic replay. Manual 55 kept paid at 75 with one row before release, then 130 after confirmation on both tabs and reload. | bug05-confirmed-payment.spec.ts |
| Installment synchronization | Two distinct 50 payments plus a 75 installment gave 175 paid, 825 due and 75 collected on the plan in both tabs. | BUG-07 case in the same spec |
| Recovery, closed period, independent payments | On all three entry points component tests cover explicit manual retry, offline behavior, closed-period rejection and refresh without recollection. Separate PostgreSQL tests exercise replay, receipt, restore and commission integrity. | bug05PaymentConfirmation.test.jsx, test_phase1_r008_exact_replay_pg.py, test_phase1_commission_integrity_pg.py |
| Documents with an external provider test double | Original bytes matched for PDF, DICOM Part 10, DOC, DOCX, XLS and XLSX individually, including a separate run with real generated fixtures. PNG retained its thumbnail. Verified re-login, interruption, isolated deletion, legacy reads, backup and restore, rejected bad types, size limits, revoked permissions and cross-clinic cache isolation. | drive_document_cases.py via test_drive_images_pg.py, test_pr439_attachment_restore_pg.py, separate 6/6 sample check |
| Live Google Drive | BLOCKED pending a dedicated authorized linked clinic. The provider double verifies the application path only. | No live provider or account changes |
| Saved permissions, appointment note and 2FA | Three additional local HTTP probes passed. Explicit receptionist permissions matched the session, the doctor stayed assigned after note update, and a synthetic user completed TOTP setup and fresh login. | Temporary PostgreSQL API probes outside the change |
| Unknown date field | Schema validation ignored payment_date. The accepted field is date. The existing API contract is unchanged. | Local schema probe only |

## Read-only reconciliation and release decision

- Prior payment.create remains unresolved. There is no verified association with the 55 example.
- Prior installment.collect remains unresolved. Target 6 identifies the plan, and a browser entry is insufficient proof of a posting.
- The reported 125 on file 22 remains unresolved. The field-name discrepancy provides no evidence of two receipts.
- Historical review requires the relevant authorized staging tenant and a reliable operation reference for each record. Reconcile intent, actor, target, epoch, receipt, treasury movement, allocation and reversal status read-only. No historical resubmission, acknowledgment, deletion or reversal took place.
- NO GO for promotion. Live Drive, the prior transactions, exact-revision CI, staging deployment and smoke, Eslam's staging approval and the cumulative pre-promotion review remain open.

## Staging checks for Eslam

1. Open a synthetic 1,000/250 account as owner and as financial receptionist without clinical read. Confirm 750 due and no treatment request for reception. Make the summary unavailable and retry.
2. On disposable accounts try offline submission, hold the 55 response, and repeat once after dropping a committed response. Verify one receipt and matching treasury, allocation and commission records. Check a closed date and a separate valid open date. Check two tabs after collecting an installment.
3. On a dedicated authorized linked clinic upload a PNG and each document format, then sign in again and compare downloaded originals. Test a disconnected clinic separately. Verify the second clinic cannot access cached files and test an isolated disposable deletion.

## Additional browser observations outside the three fixes

Temporary probes used the built Arabic UI with independent synthetic clinics. No extra product changes were made for these reports.

- BUG-03/04/10. The missing-expiry inventory case showed an Arabic field error and toast, no POST and no stock change. The custom control emitted no browser validation message. Appointment collision issued one 409, showed a toast, kept the dialog open and created no booking. Disconnected PDF upload returned 503 with an Arabic Drive toast, no inline field error and no attachment. Offline payment retained input with a visible message. Other browser-native validation strings remain unverified.
- BUG-06. Directory search returned matching rows, an empty state and both original rows after clearing.
- BUG-08/09. A separate browser appointment edit showed the assigned doctor, preserved the doctor and saved the note. The API permission probe tested explicitly saved settings, without changing role defaults.
- BUG-11. The Arabic offline banner and retry button appeared. The banner stayed visible 15 seconds after reconnect on split origins. The frontend probe sends X-Dentix-Connectivity-Probe. OPTIONS for that header returned 400 on both the base and candidate, while the base Content-Type control returned 200. Track recovery separately before relying on split-origin connectivity status. This is a pre-existing issue. No CORS change was made.
- BUG-12. The bridge card opened with teeth 14, 15 and 16 and accepted a single combined bridge with abutment, pontic and abutment roles. No treatment or lab order was submitted.
- BUG-13. The Arabic prompt passed the browser's 15-second response observation window. The local backend logged 39.73 seconds for the send request. The final HTTP status and a successful external provider response were not established. Verify on the authorized staging configuration.
- BUG-14/15. The model accepts date and ignores payment_date. The closed-period PostgreSQL tests and dedicated local 2FA enrollment and login check passed. The historic date posting still needs reconciliation.

## Local verification detail

All results below are local. Exit codes refer to the named runs. Tests that overlap several groups are counted separately.

| Run | Result |
| --- | --- |
| Vitest full run | 1,982 passed, 17 failed, 0 skipped, exit 1. This run spanned edits to the candidate. |
| Vitest follow-up | All 38 in the seven failed files passed after the legacy doctor fallback, translation and attachment fixes. A separate payment test then matched the digits of a random UUID as a file number. With fixed test clock and UUIDs and the original assertions intact, all 147 in the final 21 files passed. Exit 0. |
| Real browser | Fresh PG15 13/13, upgraded PG15 6/6. Both exit 0. Each of the three payment screens replayed a deliberately lost confirmation using the original key and payload. The same receipt returned, with exactly one payment after signing in again. |
| Additional browser probes | 3/4 in the first group, exit 1 for the offline recovery issue. 3/3 in the second, exit 0 for the observations, subject to the assistant limitation above. |
| Restricted PostgreSQL | 48/48 financial and restore checks, 32/32 upgraded financial checks, 85/85 extra atomicity, identity, clinical, epoch, void and archive checks. Each exit 0. |
| Security and validation | 54/54 targeted checks. ESLint, production build with marketing checks, Ruff and Bandit high-severity gate passed. No new design violations in the diff. |

The browser specs are local real-app targets. The existing CI selection and workflows were left unchanged. Document cases are collected by the existing Drive suite. Upload retry identity is memory-only and scoped to the current session. Reselection is recognized up to the default 10 MiB size in the bounded cache. Larger custom limits require the same File instance to retain the key. After a reload, the server remains the authority for payment payload conflicts.

### Reproduction commands

Run from the repository root with dependencies installed and disposable test databases only. The upgraded harness applied the earlier migration sets before the normal PG15 runner. The additional observations and six generated document samples used temporary probes.

```sh
npm --prefix frontend test -- --maxWorkers=1
npm --prefix frontend run lint
npm --prefix frontend run build
npm --prefix frontend run design:guardrails -- --diff-base=269cf3fc
python scripts/ops/run_real_app_e2e.py frontend/e2e/{bug01-reception-balance,bug05-confirmed-payment,phase1-r008-exact-replay}.spec.ts
python scripts/ops/run_pg15_pytest.py -- backend/ci_tests/{test_drive_images_pg,test_upload_postgres_smoke,test_pr439_attachment_restore_pg}.py
python scripts/ops/run_pg15_pytest.py -- backend/ci_tests/{test_r012_patient_position_pg,test_phase1_r008_exact_replay_pg,test_phase1_commission_integrity_pg,test_phase1_r006_server_restore_race_pg}.py
python scripts/ops/run_pg15_pytest.py -- backend/ci_tests/{test_phase1_r009_patient_safety_pg,test_phase1_r007_atomic_commits_pg,test_phase1_r004_adjustment_identity_pg,test_phase1_r003_r006_epoch_discovery_pg,test_pr08_intents_and_void_pg,test_pr10_v2_contract_and_426_pg,test_tenant_archive_restore_pg}.py
python -m pytest backend/tests/ -o addopts= --cov=backend --cov-report=term --cov-fail-under=52 -q --tb=short --maxfail=0 -rs
```

### Backend run interruption and retries

The initial process stopped after 3,073 of 3,208 collected cases. The progress log recorded 2,972 passes, six failures, 93 errors and two skips. The process did not produce an exit code or a coverage verdict. The 52% coverage gate remains unverified.

- A fresh test database with the required test-name marker and CI-compatible encryption settings resolved the fixture errors. Two targeted groups passed 73/73 and 30/30.
- The unregistered document test module triggered the existing test inventory check. All document assertions now run under test_drive_images_pg.py. Both fresh and upgraded runs passed 20/20.
- A continuation run included all remaining files, the inventory check, auth flow and provider capacity tests. It returned 182 passed, one failed and one skipped, exit 1. The provider capacity case exceeded its 0.12-second deadline and passed unchanged by itself, exit 0.
- The material category RLS test initially lacked a system database URL and passed with the restricted-role PG15 runner. The existing refresh-token test is marked skipped because TestClient lacks the request client host needed for UserSession tracking. No skip was added.

These reruns cover the observed failures and remaining files. A clean uninterrupted full result and coverage report are still pending.
