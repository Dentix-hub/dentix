<!-- CLASSIFICATION: ACTIVE -->
# T019 — Codex acceptance of e5a502b8

- Task / slice: T019 / A04.
- Accepted runtime: `e5a502b830b9baf7077c99807b8a456a04cf16f2`, based on `5f6867caff2b01de829770a856631e6998ffa76a`.
- Planning base: `71990015e4c12fcc163d790ed5e952f60250535e`.
- Outcome: **ACCEPTED**, **DONE locally** (2026-11-17 UTC). Blocking findings: **0**.
- Implementer: Antigravity `gemini-4-hydrogen-high`, conversation `9b1120e3-b4ee-428f-8c78-b2bf818b8c20`. Reviewer and independent verifier: Codex.

## Acceptance evidence

| Criterion | Reviewed behavior and evidence |
| --- | --- |
| Local paths and replay | PostgreSQL T019 row 1/7 tests check local confirm/cancel, scoped replay, live permission and visibility rechecks, concurrent idempotency and caller conflict. Replay does not add a clinic unit or rerun the action. |
| Pre-dispatch and established analysis failure | Typed settlement releases the clinic unit when evidence establishes denial or no useful result. The T019 row 2/5 tests and preserved T017 assertions distinguish clinic limits, provider capacity, confirmed failure and ambiguous transport. |
| Useful analysis and downstream failure | Valid analysis and provider clarification consume once. Tests cover failure or refusal after analysis, a lost reply, and fresh-session replay. The pre-execution accounting commit is required before the executor runs. An independent failure injection verifies zero executor invocations and no automatic replay if the commit fails. |
| Unconfirmed outcomes | The T019 row 6/crash-boundary tests verify held capacity, no age-based release, and authorized audited settlement on PostgreSQL. Counter changes lock the original quota window rather than a new day's window. |
| Bounded retry | The gateway only permits one additional attempt with typed pre-send evidence and no wire write, after revalidating authority and reserving separate T018 capacity in the original deadline. The T019 retry matrix exercises the eligible path and refusal for ambiguous, completed, denied or expired paths. SDK retry remains zero. |
| Scope and durable receipts | SQL enforces tenant, actor and original parent on child replay. New accounting receipts project closed output codes/catalog tools and a digest for patient scope. Independent probes check that clinical draft text and arbitrary model tool values are absent. T019 preserves the existing historical rows. |

Accepted test expectation changes follow SPEC §6. A confirmed provider rejection, truncated output, or invalid tool output without useful analysis releases the reservation. A downstream save failure after useful analysis still consumes one unit; a separate control proves it.

T019 replays safe operational metadata. T020 owns encrypted product answer/preview replay and safe product diagnostics. T019 did not authorize live inference, migration changes, historical rewrites, or deployment.

## Verification

- Independently executed on a temporary PostgreSQL 14 cluster with the existing preflight bootstrap and loopback-only transport test fixtures: **299 passed, 31 warnings in 167.66s (0:02:47)**. The gate covered 25 repository files and 5 independent PostgreSQL reviewer checks across 2 artifact files. Final exit **0**. The cluster was stopped.
- The first final gate attempt was interrupted with exit **143** and produced no final test summary. The accepted evidence comes from the subsequent complete run.
- Ruff on all ten changed Python files and `git diff --check 5f6867ca` both exited **0**. The staged runtime was checked separately against those same files.
- Review-round logs and briefs, the two independent probe files, and the final PG14 entry point (`run_pg14_gate.py`) are retained under `/home/ubuntu/dentix-task-artifacts/ai-assistant-plan-queue/T019/`. The final log is `codex-t019-round3-gate-retry.log`.

The five reviewer probes previously caught downstream exception settlement, parent mismatch, draft text leakage, execution after failed accounting commit, and unrecognized tool text in receipts. The final gate includes all five unchanged probes and the retained permanent regressions.
