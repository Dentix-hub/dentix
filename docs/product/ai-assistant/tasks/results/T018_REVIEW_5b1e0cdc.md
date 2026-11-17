<!-- CLASSIFICATION: ACTIVE -->
# T018 — Codex re-review of 5b1e0cdc

- Task: T018 / A04 only.
- Reviewed base: `960e50f5aa1f91e11831030204ee201127e359bd` (accepted T017); remediation diff from `5d0e60def3cb2696df36807b28c60d35506c85e5`.
- Reviewed execution head: `5b1e0cdcb8f12a36a53374161fffb0563b7755be`.
- Planning delivery head: `3119318830c11f1cf7db1d2d7c181a9f8e847583`.
- Outcome: **CHANGES_REQUIRED**. Implementation status: **PARTIAL**. Review completed on 2026-11-17 UTC.
- Findings: **2 HIGH + 1 MEDIUM**. Next eligible work: correct T018 only; T019 remains gated.

## Acceptance coverage and closed findings

The same-system-transaction receipt claim now makes a repeated reconciliation idempotent even when the app completion marker fails after the system commit. The added sync/async fault tests preserve sibling G's reservation and repair F's app marker without adding F's usage twice. The stable per-profile/limit-group advisory lock also closes concurrent midnight admission across different day/minute rows. Both prior HIGH findings in [T018_REVIEW_9838c14c.md](T018_REVIEW_9838c14c.md) are CLOSED.

The prior RPD/TPM separation, mandatory verified profile limits, authority revalidation after waiting, fixture clock correction, conservative unknown groups, and T017 wire/timeout guards remain covered. No schema/migration, role grants, frontend, certificate scope, or clinic quota policy was changed in this remediation. Existing test assertions were preserved; three substantial tests were added. The system-table receipt contains a random lease reference, not clinic/patient content.

The deadline correction is PARTIAL: owning Engine pool checkout and post-transport lock waits are bounded, but a pending result alone does not provide durable end-to-end reconciliation, a committed admission can lose its lease before dispatch, and the supported Session path bypasses checkout bounding. These are T018 admission/reconciliation requirements, not a request to implement T019's quota/replay matrix early.

## HIGH — deferred settlement has no durable recovery through the application paths

**Location:** `backend/ai/provider_gateway.py:2626` and `:2871` (pending-result returns); consumers `backend/services/scribe_service.py:140` and `backend/ai/agent/core.py:83`.

When the response deadline expires during reconciliation, the gateway returns a successful/failed result carrying an in-memory `capacity_lease`. No runtime consumer examines `capacity_reconcile_pending` or resumes it: Scribe returns procedures and finalizes clinic quota, while the agent returns `raw_response`. `last_provider_result` only retains the object in the service instance. If the reconciliation transaction timed out, its app writes also rolled back, so the database does not even contain the lease ID/settlement payload needed by a fresh worker. The system idempotency receipt prevents duplicate completed settlements; it does not recover a settlement never committed.

**Independent dual-role PostgreSQL reproduction:** a real Scribe call used the actual Groq SDK over local MockTransport and a synthetic profile with max_concurrency=1. After dispatch, another connection locked the account's day row for 0.35s. With a 0.12s request budget Scribe returned valid procedures in 0.162s and clinic consumed_count=1; its result was pending. After the lock ended, a fresh DB session still observed minute `(estimated_requests, actual_requests, reserved_concurrency)=(1,0,1)`, a `dispatched` run, and no receipt metadata. Discarding the service and advancing one minute left the next request blocked with no second provider dispatch. Active old minute rows are included across windows, so ordinary window rollover does not heal this leak. Provider timeouts that use the full deadline can enter the same path.

**Correction:** retain a durable, reconstructible settlement obligation and arrange actual resumption through the normal gateway/service lifecycle without extending the response deadline. A new worker must recover the original lease identity, reserved deltas, dispatch outcome, and known usage without an old Python object. Keep conservative uncertain accounting, system-only access, and exactly-once receipts. Add service-level sync/async coverage that releases the lock, disposes the original service/lease, recovers settlement, and admits the next request; manually calling reconcile on a captured result inside a gateway-only test is insufficient.

## HIGH — failure after system admission commit loses the lease and escapes as a raw database error

**Location:** `backend/services/provider_capacity_service.py:1752`, `:1787-1800`, `:1849`; equivalent async handoff `:2296-2318`.

System windows are committed before `_finalize_request_run_sync(..., dispatched)`. That finalization is outside the reservation failure handler and before the lease is returned. A timeout/error there leaves the global reservation committed but gives the caller neither a lease nor a recoverable pending result. Sync finalization rethrows OperationalError, while the gateway admission loop catches ProviderCapacityUnavailableError only.

**Independent PostgreSQL reproduction:** after the app pending run committed, a separate connection acquired its row lock just before the system reservation commit. The final `SELECT ... FOR UPDATE` then exhausted a 0.1s request budget. Public `ProviderGateway.execute_sync` raised raw `OperationalError` (`57014`) in 0.103s with zero provider sends. Once the locker ended, the minute row still held `(1,0,1)`; a fresh request in the next minute was denied despite no provider invocation ever occurring. This uses ordinary Engine-owned transactions, real row locks, and no mocked capacity implementation.

**Correction:** make the post-system-commit handoff failure-safe. Persist enough identity before committing capacity and compensate `dispatched=False`, or durably hand off a recoverable obligation when immediate compensation cannot fit the remaining deadline. Return a typed pre-dispatch outcome and preserve clinic RELEASED semantics. Test this boundary independently for sync/async, including a fresh worker and a sibling active lease. Catching the exception alone or merely marking the run blocked does not release the committed windows.

## MEDIUM — supported Session binds still wait outside the absolute deadline

**Location:** `backend/services/provider_capacity_service.py:542-544`, used at `:1699` and by Scribe's `app_bind=session` at `backend/services/scribe_service.py:130`.

`_open_sync_session_bounded` yields an existing Session immediately. If it has no checked-out connection (normal after commit), the first set_config/SELECT triggers a regular QueuePool checkout on the request thread before PostgreSQL statement_timeout can be installed. Only the Engine branch uses the bounded checkout worker.

**Independent PostgreSQL reproduction:** app Engine QueuePool(size=1, max_overflow=0, pool_timeout=2), sole connection held elsewhere, and a fresh supported Session passed as app_bind. A gateway request with timeout=0.1s remained blocked until the holder released at 0.35s; it returned after **0.364s**, with zero provider sends. The new pool test uses an Engine for the blocked pool and misses this Session branch.

**Correction:** bound connection acquisition for supported Session binds as well, preserving session/transaction ownership and ensuring late acquisitions are cleaned up. If a particular session configuration cannot be bounded safely, reject it before dispatch rather than silently waiting beyond the budget. Cover Scribe's actual Session path, an exhausted app pool, and cleanup/reuse after timeout; preserve the existing Engine and async coverage.

## Executed verification

- `/home/ubuntu/dentix/.venv/bin/python /tmp/t018_5b_review_gate.py` — **exit 0: 268 passed, 31 warnings in 135.94s; 0 failed/skipped**. Same 24 relevant files listed in [the previous review](T018_REVIEW_9838c14c.md), on a fresh local PostgreSQL14 cluster bootstrapped through preflight_migrations.run_alembic_upgrade, TEST_DATABASE_URL/DENTIX_REQUIRE_PG_TESTS=1, DB_SSL_MODE=disable and HF/Transformers offline. A pytest network guard rejects non-loopback connections. This is a mixed unit/SQLite/MockTransport/PostgreSQL gate, not 268 PostgreSQL HTTP tests or a full historical migration-chain exercise.
- `/home/ubuntu/dentix/.venv/bin/python /tmp/t018_5b_review_gate.py /tmp/t018_5b_residual_probes.py` — final **exit 0 detecting all three defects**, not a product pass. Actual dual-role app=NOBYPASSRLS/system=BYPASSRLS database, synthetic clinics/users/profile/key, real PostgreSQL locks/pool, actual SDK over MockTransport; no live inference. The earlier probe invocation exited 1 on the raw OperationalError; the final script explicitly captures and asserts that defect, snapshots committed rows, and verifies next-minute denial. An earlier harness collision between scenarios was removed by isolating the prior scenario's pending run; no repository code/tests were changed.
- Logs: `/tmp/dentix-t017-revision-t018_5b1e0cdc-pytest.log`, `/tmp/dentix-t017-revision-t018_5b1e0cdc-probes.log`; captured raw-error attempt `/tmp/t018_5b_probe_attempt2.log`. Reviewer clusters stopped and temp databases/roles cleaned by harness finalizers.
- Ruff on the nine T018 production/test files — **exit 0, All checks passed**. A04 `git diff --check 960e50f5 HEAD` and `5d0e60de HEAD` — exit 0. Planning `git diff --check fcf53175 HEAD` and quiet runtime diff over backend/frontend — exit 0.
- Executor bundle `/home/ubuntu/dentix-t018-a04-provider-capacity.bundle` verified: exit 0; head 5b1e0cdc, prerequisite 960e50f5.
- Reviewer changed documentation only. No live provider calls, secrets, profile renewal, production access, T019 implementation, push/PR/merge/deploy.

## Required handoff

Correct these three findings on the existing A04 branch, add regressions before changing behavior, preserve all closed findings and accepted T017 behavior, then run the relevant gate once after the final Python edit. Update T018 result/LEDGER/CURRENT_STATE in both checkouts, commit and create a verified bundle. Stop for Codex review; T019 and live operational approval remain closed.
