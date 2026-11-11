# ADR 0005 — Durable assistant workflow state in PostgreSQL

Status: PROPOSED
Date: 2026-11-11

## Evidence

- Owner-approved design decisions D06, D09, D13, D18, D24–D26 in `docs/product/ai-assistant/DECISIONS.md`.
- Current in-process state: `backend/ai/agent/state_manager.py`.
- Existing PostgreSQL/RLS contract: `docs/adr/0003-postgresql-production-database.md`, `docs/adr/0004-layered-tenant-isolation.md`, `backend/database.py`.
- Existing durable quota ledger: `backend/models/ai_accounting.py`, `backend/services/ai_quota_service.py`.
- Existing internal commits that must be reconciled, not assumed composable: `backend/services/patient_service.py`, `backend/services/appointment_service.py`, `backend/services/clinical_service.py`, `backend/services/care_session_service.py`.
- Proposed implementation contracts: `docs/product/ai-assistant/SPEC.md`; no new tables or execution code have been implemented.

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
