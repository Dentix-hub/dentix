<!-- CLASSIFICATION: ACTIVE -->
# T027 Codex acceptance of 5cbb3122

- **ACCEPTED / DONE locally**, 2026-11-18 UTC. Runtime `5cbb3122b4675ecf87f6876473ef6e99e230a4af` on execution base `b2d44e8424590b020c60774a5021f0c195811bfb`.
- Planning base `83cfb6d5e2f5a1e2ff20433185a719bb8fe00481`.
- Antigravity implemented five rounds with Gemini 4 Hydrogen High. Codex corrected the remaining ID/name inconsistency and added restricted-role HTTP regression cases before the final gates.

## Acceptance evidence

- Canonical treatment and tooth-status writers use exact tenant, actor, visible patient and reviewed action version. Legacy treatment alias follows the same rules and direct legacy handlers require confirmation. Chart writes obey the clinical rollout and do not follow from treatment text alone.
- The author-intent path retains scoped procedure and clinical qualifiers, valid tooth notation, explicit lifecycle and owned diagnostic/notes text. References, ambiguity, conflicting fields and superseding instructions cannot mint an executable proposal. Manual treatment and chart behavior is covered with committed projections and independent reads.
- Treatment, chart, history and bounded receipt preserve the canonical single-effect execution contract under replay, concurrency, revocation and rollback. Clinical confirmation never creates a payment. At most one unambiguous, separately authorized T026 companion is eligible. If the supplied ID and name conflict, the treatment remains independently confirmable and payment requires review.
- A prior candidate issued a 400.00 challenge for the chart patient using a matching ID while ignoring a different stated name. Its focused repro reported 1 failed and 1 passed. Codex ended that candidate's broad run after reproduction (SIGTERM, shell 241). Acceptance uses the corrected runtime gates below.

## Independent verification

- PostgreSQL 14 full 69-path gate, including all five independent probe files and the repository T027 tests. **1 failed, 572 passed, 96 warnings in 405.02s (0:06:45), exit 1.** The only failure was the unchanged T018 deferred-429 timing case, which returned before pending reconciliation was established. The identical failure was documented before T027 in `T020/review-round1.md`. On the exact final T027 tree the isolated run returned **1 passed, 15 warnings in 2.71s, exit 0.** The combined evidence covers 573 distinct cases. Command: `DENTIX_T027_GATE_LOG=... python3 run_pg14_gate.py <63 baseline paths> <five probe paths> backend/tests/test_ai_t027_clinical_writes.py --tb=short`.
- PostgreSQL 14 focused payment and clinical gate. **216 passed, 62 warnings in 66.10s (0:01:06), exit 0.** Same isolated harness with the fifth probe, T026, T027 and 13 manual clinical and billing test paths. Both temporary PostgreSQL clusters were loopback-only and used synthetic data and fake provider transport.
- Targeted Vitest ran 16 passing cases across AIChatActionDraft and AIChatQuota. ESLint exit 0. The final backend-only correction preserved the frontend files byte-for-byte. Ruff scoped checks and `git diff --check` passed, with four unchanged E712 diagnostics in `backend/crud/patient.py` explicitly accounted for.
- Evidence: `/home/ubuntu/dentix-task-artifacts/ai-assistant-plan-queue/T027/`. Local combined execution/planning bundle: `/home/ubuntu/dentix-t027-a05-confirmed-clinical-writes-accepted.bundle`.
