<!-- CLASSIFICATION: ACTIVE -->
# T018 — Codex acceptance of 4e3aa7ef

- Task / slice: T018 / A04.
- Accepted runtime head: `4e3aa7ef664847e73a56c09ae053bdf9069b36b8`.
- Remediation base: `c447aceebc0c02efc0622b40b067d800a5a40d25`; cumulative T018 base: accepted T017 `960e50f5aa1f91e11831030204ee201127e359bd`.
- Planning base: `7305cbcf5877b66f11d47c196f75a1173818de10`.
- Outcome: **ACCEPTED**. Task status: **DONE locally** (2026-11-17 UTC).
- Open blocking findings: **0**. Next eligible card: **T019**, not started by this handoff.
- Implementer: Antigravity `gemini-4-hydrogen-high`, conversation `1dba06da-1ad4-4689-a2b6-d231afee8b99`; reviewer/verifier/committer: Codex.

## Acceptance coverage

The actual runtime diff was inspected across reserve/reconcile/recovery, gateway integration, Session ownership, system/app role boundaries, and normal/deferred/error concurrency paths. The accepted T018 implementation retains all previously closed findings from the bf0c3d10, 9838c14c and 5b1e0cdc review chain. T017's accepted wire guards and transport cancellation remain unchanged; core now forwards the configured gateway timeout consistently.

- **Shared capacity and limits:** PostgreSQL global windows remain system-only under the physical BYPASSRLS role, with no app grants or GUC bypass. Verified profile limits are mandatory; unknown cross-model groups collapse conservatively. Tenant/user fairness and fixed advisory/row-lock order are retained.
- **Durable, exactly-once settlement:** admission stores a non-PII obligation atomically with global reserved deltas. System `rcpt:` claims prevent duplicate updates after split app/system commit failures and protect sibling leases. A fresh worker reconstructs deferred outcomes/usage without an old Python lease object.
- **Tenant boundary:** global recovery reads system window metadata only; app receipt discovery/healing is explicitly tenant/owner scoped on RLS-bound app sessions. No unrestricted tenant request-run read was accepted.
- **Failure-safe handoff:** post-system-commit app finalization failures produce typed NOT_DISPATCHED and immediate compensation or durable cancellation ownership, preserving clinic RELEASED behavior. Committed reservations are recoverable if an app marker fails.
- **Absolute deadline and ownership:** Engine and supported Session checkout are bounded. Atomic connection publication/cancellation closes acquired late connections, including the published-before-notification race. Admission, transport, compensation and marker work share the original absolute deadline; no fresh40ms grace remains. Conservative uncertain token estimates are retained on unknown outcomes.
- **Headers and rollover:** system-only normalized evidence preserves original observation time, absolute Retry-After/reset deadlines, and separate RPD/TPM floors. Due recovery commits before a newly denied admission, so rollback cannot undo its receipt or restart a cooldown loop. Outstanding minute AND day cooldowns are enforced across boundaries without summing previous-day RPD into a new day.
- **Verification integrity:** all committed T018 tests are preserved as an exact prefix, with nine new PostgreSQL regression functions added (23 T018 tests total); no skips, assertion weakening, timeout inflation in existing tests, or mocked capacity authority.

No model/schema/migration, frontend, clinical/financial history, quota policy, certificate scope, governance/CI or remote Git changes were required.

## Review and rework evidence

Codex rejected intermediate implementations rather than accepting reported green suites:

1. Round1 independently passed271 tests, but real dual-role PG probes caught an unscoped full request-run read and a connection handoff leak. Both were sent back and corrected.
2. Round2 independently passed273 tests, but additional SDK/PG cases proved lost deferred429 headers, recovery rollback loops, and a fresh post-deadline marker budget. These were corrected without widening existing assertions.
3. Round3 independently returned **exit1: 275 passed /1 failed /31warnings in146.69s** on the unchanged T017 Scribe DNS-stall assertion at line1854. A separate real PG proof caught a prior-DAY cooldown bypass across midnight. Both were sent back; the failed evidence is retained, not overwritten by a later pass.
4. The final runtime includes prior-day cooldown selection and moves repeated ORM aliases to module scope. Antigravity reported baseline/current profiling tying the DNS regression to cyclic ORM allocations and GC pauses. Codex independently inspected that change and reran the full relevant gate successfully; Codex does not claim a separate GC profile.

Review snapshots, SHA256 hashes, exact failed/passed logs, briefs and diagnostic scripts are preserved under `/home/ubuntu/dentix-task-artifacts/t018-agy-hydrogen-remediation/codex-review-round1/` through `codex-review-round4/`. Automatic runner completion only triggered review; none of its self-reported passes were treated as acceptance.

## Commands actually executed by Codex on the final runtime

- `/home/ubuntu/dentix/.venv/bin/python /home/ubuntu/dentix-task-artifacts/t018-agy-hydrogen-remediation/run_codex_round4_gate.py` — **exit0: 277 passed, 31 warnings in148.07s; 0 failed/skipped**. The same24 relevant files from the earlier T018 review include all23 T018 and16 T017 tests. Fresh local PG14 preflight bootstrap, TEST_DATABASE_URL/DENTIX_REQUIRE_PG_TESTS=1, DB_SSL_MODE=disable, HF/Transformers offline, and a pytest non-loopback network guard. This is a mixed unit/SQLite/PG/MockTransport gate, not the whole backend/frontend product suite or a historical migration-chain roundtrip.
- `run_codex_round4_gate.py codex_cross_day_positive_probe.py` (absolute paths in the artifact directory) — **exit0**. Actual SDK over MockTransport:429 at23:59:56 persists reset00:00:06; fresh Gateway at00:00:01 returns NOT_DISPATCHED/retry-after5 with no extra send; at00:00:06 a single next send succeeds. Separate real dual-role PG database; no live inference.
- Ruff on `database.py`, `provider_capacity_service.py`, `provider_gateway.py`, `core.py`, `ai_service.py`, `scribe_service.py`, `provider_profile_test_helper.py`, `test_ai_provider_gateway_t017.py`, and `test_provider_capacity_t018.py` — **exit0, All checks passed**.
- `git diff --check c447acee` and cumulative `git diff --check 960e50f5` — **exit0**. Exact committed runtime/test bytes match the SHA256 manifest of the independently tested tree in `codex-review-round4/verification.json`; no Python changes followed the successful gate.
- Runner/harness finalizers stopped and removed reviewer temporary PG clusters, databases and roles. No hosted database or real patient data was used.

Final gate log: `codex-round4-24-file-gate.log`; positive proof: `codex-round4-probes.log` under the same artifact directory.

## Design choices and remaining boundaries

Durability is implemented without a schema change using non-PII `oblg:` obligation, `obhdr:` header-evidence, and `rcpt:` receipt rows in the system table. Their encodings are documented in the runtime helpers; future cleanup/diagnostic work must preserve unsettled obligations and idempotency receipts and distinguish them from ordinary day/minute usage rows. App diagnostic receipt healing occurs only for its scoped caller; global capacity recovery can proceed without reading other clinics' app records.

This accepts T018 on the exact runtime head above only. It neither implements T019's quota/replay matrix nor authorizes live/clinical provider traffic. The T004 certificate remains expired and synthetic-evaluation-only; product quality, ASR, retention/purge, owner, CI and deployment gates remain independent. Existing dependency/private transport and Session-internal compatibility assumptions require relevant verification when those dependencies change.

Local delivery bundle: `/home/ubuntu/dentix-t018-a04-provider-capacity-accepted.bundle`, containing A04 and planning refs after review-document commits; no push/PR/merge/deploy. T019 is eligible only as a separate bounded task.
