# ADR 0005 — Durable assistant workflow state in PostgreSQL

Status: PROPOSED
Date: 2026-11-11

## Evidence

- Owner-approved design decisions D06, D09, D13, D18, D24–D26 in `docs/product/ai-assistant/DECISIONS.md`.
- Baseline in-process state (retained only as session helper / legacy reference): `backend/ai/agent/state_manager.py`.
- Existing PostgreSQL/RLS contract: `docs/adr/0003-postgresql-production-database.md`, `docs/adr/0004-layered-tenant-isolation.md`, `backend/database.py`.
- Existing durable quota ledger: `backend/models/ai_accounting.py`, `backend/services/ai_quota_service.py`.
- Reconciled domain services (`commit=False` composability in A05): `backend/services/patient_service.py`, `backend/services/appointment_service.py`, `backend/services/clinical_service.py`, `backend/services/care_session_service.py`, `backend/services/billing_service.py`, `backend/services/treatment_service.py`.
- Implemented A03–A08 Alembic migrations (PostgreSQL 14 preflight & drift verified on frozen runtime `0fa9c712`): `backend/alembic/versions/4c5d6e7f8a9b_add_assistant_conversations_and_messages.py`, `5d6e7f8a9b0c_add_assistant_action_drafts_and_executions.py`, `6e7f8a9b0c1d_add_assistant_request_runs_and_provider_windows.py`, `7f8a9b0c1d2e_add_assistant_deletion_records.py`.
- Implemented durable ORM models & services: `backend/models/assistant.py`, `backend/services/assistant_conversations_service.py`, `backend/services/assistant_actions_service.py`, `backend/services/assistant_action_executor.py`, `backend/services/assistant_application_service.py`, `backend/services/assistant_retention_service.py`, `backend/services/assistant_restore_barrier.py`, `backend/services/assistant_rollout_service.py`.
- Local verification evidence on frozen runtime `0fa9c712` recorded in `docs/product/ai-assistant/tasks/results/T040.md` and `docs/product/ai-assistant/tasks/results/T041.md` (`536` AI PG14 tests passed with `DENTIX_REQUIRE_PG_TESTS=1`; `2564` backend CI tests passed at `84.37%` coverage; `87` restricted-role PG14 RLS/concurrency tests passed); this ADR intentionally remains `PROPOSED` until staging/CI/stronger-model promotion acceptance.

## Context

Conversations must survive reloads and process restarts. A confirmation authorizes one exact draft version, and a lost HTTP response must not cause a second patient, appointment, note or payment. Conversations expire independently of authoritative clinical/financial records. Current process-local dictionaries cannot provide those guarantees across workers.

## Decision

Design tenant- and owner-scoped conversation/draft state and durable execution receipts in the existing PostgreSQL system. Keep the current AIQuotaService as the clinic-quota authority. Reuse domain services for business effects; compose each database-local effect with its execution receipt atomically, or establish domain idempotency before enabling that writer. Additive migrations and explicit PostgreSQL isolation/concurrency tests are required.

The owner has accepted the design direction. This ADR remains PROPOSED until executable sources and verification support it; it does not claim the migration exists.

## Considered alternatives

- Process memory: low initial cost, but loses pending actions and cannot serialize across workers; rejected as authority.
- Redis as the sole authority: adds a persistence/operational dependency and leaves a cross-store atomicity problem with database writes. It may later cache transient non-authoritative state, but is not required for the current zero-incremental-spend scope.
- Replacing clinic services or ledger: expands risk and duplicates business rules; rejected in favor of incremental, backward-compatible composition.

## Consequences

Execution records and domain transaction ownership must be explicit; wrapping services that commit internally is insufficient. Content deletion must preserve minimal execution/audit facts, while deletion records prevent restoring private chat content. Provider capacity is a separate system-level resource limit and must not grant cross-tenant reads. New schema increases migration and test work but uses the current database and avoids a paid service requirement.

## Non-goals

No permission expansion, schema change in this planning session, ledger rewrite, automatic retry of uncertain writes, new paid infrastructure, hosted configuration change or production promotion.
