# DENTIX AI Assistant — Operator Runbook

PII-free operational guide for rollout controls, kill-switches, capacity/quota triage, in-flight receipt recovery, deletion/retention/restore gates, Free account verification, and deferred local voice disclosure.

---

## 1. Control Hierarchy & Precedence

Every assistant request, draft read/edit, and write confirmation evaluates controls in strict order:

1. **RBAC**: User must hold `Permission.AI_CHAT` (`ai:chat`) and the specific tool's domain permissions (`allowed_roles` + endpoint RBAC). RBAC `403` never leaks platform flags before authorization.
2. **Commercial Capability / Emergency Restrictions / Global Disable**:
   - Commercial entitlement (`ai_insights`, `ai_assistant`, subscription lifecycle via `CommercialDecisionEngine` / `async_evaluate_commercial_ai_access`).
   - Environment kill-switch `AI_GLOBAL_DISABLE=true` (`ai_emergency_disabled`).
   - Database `SystemSetting` keys `emergency_restriction_ai_insights=true` or `emergency_restriction_ai_chat=true` (`ai_emergency_disabled` / `emergency_restriction_active`).
3. **Rollout & Writer Flags**:
   - `assistant_durable_rollout` (`FeatureFlag` / `TenantFeature`): gates new durable conversations (`POST /api/v1/ai/conversations`), new turns/appends (`POST /api/v1/ai/conversations/{id}/send`, `POST /api/v1/ai/conversations/{id}/messages`), and fresh action executions.
   - `AI_READ_ONLY=true` (`read_only_mode`): pauses all assistant write actions while keeping read-only queries, conversation history, receipt inspection, and draft cancellation available.
   - `assistant_writers_enabled` (`assistant_writers_disabled`): feature-flag kill-switch pausing assistant writers without blocking manual clinic UI routes or unexecuted draft cancellation.
   - `clinical_vnext_native_writes` (`rollout_restricted`): gates clinical native write tools (`record_medical_note`, `add_treatment_voice`, `add_treatment`, `update_tooth_status`).
   - `assistant_local_voice_enabled`: **permanently locked OFF (`False`)** while local ASR (`T034`/`T035`) is deferred (no remote or paid browser `SpeechRecognition` fallback).

Notes:
- Percentage rollout `0` (`rollout_percentage <= 0`) fails **closed** (`False`), even when `is_global_enabled=True`.
- Set `ASSISTANT_ROLLOUT_REQUIRE_FLAG=true` in production environments so missing `FeatureFlag` rows fail closed instead of using unseeded test defaults.
- Responses emit HTTP `403` with machine-readable header `X-Dentix-Error-Code`.

---

## 2. Rollout & Safe Rollback Procedures

| Action | Flag / Env | Effect on Users | Safety Guarantees |
|---|---|---|---|
| **Canary / Staged Rollout** | `FeatureFlag(key="assistant_durable_rollout", is_global_enabled=True, rollout_percentage=N)` or per-clinic `TenantFeature` | Enables durable assistant turns for `tenant_id % 100 < N` or explicitly overridden clinics | Unselected clinics stay blocked cleanly on new durable routes without touching manual workflows |
| **Pause Assistant Writers Only** | `AI_READ_ONLY=true` **or** `FeatureFlag(key="assistant_writers_enabled", is_global_enabled=False)` | Blocks fresh `confirm` and `edit` on action drafts (`read_only_mode` / `assistant_writers_disabled`) | Unexecuted draft `POST /api/v1/ai/actions/{id}/cancel` still succeeds; `GET /api/v1/ai/actions/{id}` and `confirm` **replay** for already `executing`/`succeeded` receipts still return `replayed=True` with zero duplicate writes |
| **Roll Back to Legacy `/api/v1/ai/query`** | Set `assistant_durable_rollout` disabled (`is_global_enabled=False` or `rollout_percentage=0`) and keep `ASSISTANT_LEGACY_CUTOVER_VERSION=legacy` (or `"durable-v1"` when expiring legacy in-memory pending confirmations) | New durable conversation creation/messages stop; history/receipt reads and owner `DELETE` remain available; `/api/v1/ai/query` answers queries | Textual confirmations on `/api/v1/ai/query` only produce safe previews and **never** execute domain writers automatically; recovery/re-enabling **never** auto-executes pending `ready` drafts |
| **Global Emergency Stop** | `AI_GLOBAL_DISABLE=true` **or** `SystemSetting` `emergency_restriction_ai_insights=true` | Immediately blocks all AI turns, draft creation/confirmation/replay, and legacy `/api/v1/ai/query` | Manual clinic routes (`/api/v1/patients`, `/api/v1/appointments`, `/api/v1/clinical/...`, billing), owner `DELETE /api/v1/ai/conversations/{id}`, and retention purge remain functional |

Never re-enable writers under the assumption pending drafts were cancelled automatically — operators must confirm UI shows `ready` vs `expired` and let the doctor explicitly confirm or cancel after reviewing parameters.

---

## 3. Quota Exhausted vs Provider Capacity / Circuit Triage

Inspect `GET /api/v1/settings/entitlements` (or Super Admin `GET /api/v1/admin/tenants/{tenant_id}/entitlements`) under `capacities.ai` and logs by `request_id` / `tenant_id` only (never log prompts or patient names):

1. **Clinic Daily Quota Exhausted (`limit_exceeded` / `is_exhausted: true`)**:
   - Check `capacities.ai.daily_limit`, `consumed_count`, `reserved_count`, `remaining_quota`, and `window_reset` (resets at clinic local midnight).
   - Action: expected commercial limit enforcement. Do **not** manually reset quota ledgers without billing authorization; explain midnight reset or plan upgrade options. Draft review/confirm/cancel for already-issued drafts does **not** consume new quota.
2. **Provider Capacity / Circuit Unavailable (`provider_capacity_unavailable` / `request_status: capacity_blocked`)**:
   - Check upstream provider latency/rate-limit alerts and `AIReservation` release logs.
   - Invariant: denied or capacity-blocked requests release their reservation cleanly (`0` net consumed clinic quota). Do not tell the clinic their quota was exhausted; wait for upstream circuit cooldown or verify provider credentials/pool health.

---

## 4. Recovering `executing` or `uncertain` Action Executions

When a network timeout or commit-acknowledgement uncertainty leaves an action in `executing` or `uncertain`:

1. **Never fabricate a new `idempotency_key`**. Keep the original client `idempotency_key` + `version` + `challenge`.
2. Call `GET /api/v1/ai/actions/{action_id}` to inspect the server `AssistantExecution` state and `outcome_code`.
3. Replay `POST /api/v1/ai/actions/{action_id}/confirm` using the **same** `idempotency_key`, `version`, and `challenge`. The server reconciles against the database receipt and returns `replayed=True` without creating duplicate domain rows.
4. For `uncertain` receipts on `external_two_phase` writers (`learn_clinic_info`), inspect whether the target record changed using non-destructive read endpoints before creating a fresh draft.

---

## 5. Privacy Incident Stop, Owner Deletion, Retention & Restore Gate

1. **Immediate Privacy / Prompt-Safety Containment**:
   - Set `AI_GLOBAL_DISABLE=true` or enable `emergency_restriction_ai_insights=true` to halt all AI inference and assistant routes immediately.
2. **Owner Deletion & Retention Purge (Never Blocked by Kill-Switches)**:
   - Owners can delete any owned conversation anytime via `DELETE /api/v1/ai/conversations/{conversation_id}`, even while `AI_GLOBAL_DISABLE=true`, `AI_READ_ONLY=true`, or patient visibility is revoked (tombstones content immediately and preserves terminal execution receipts without PII).
   - Scheduled expiration and purge (`backend/workers/assistant_retention_worker.py`) are unaffected by rollout/emergency switches. Preview counts safely before purging:
     ```bash
     python -m backend.workers.assistant_retention_worker --dry-run
     ```
3. **Database Restore Barrier (`T037`)**:
   - After an incomplete database restore (missing unbacked assistant ciphertext/keys), `require_assistant_restore_gate` fails closed on assistant traffic unless recovery verification is completed cleanly (`ASSISTANT_ALLOW_INCOMPLETE_RESTORE` only if explicitly cleared per backup DR procedure). Keep owner deletion and retention cleanup unblocked to clear orphaned pointers.

---

## 6. Free Account & Deferred Local Voice Verification

- **Free / Non-AI Plan Verification**: Confirm via diagnostics `capabilities.ai_insights.commercial_grant == false` and `reason_code == "plan_not_included"`, and verify Free accounts receive `403` (`plan_restricted`) on assistant turns while retaining access to manual clinic pages. Also verify `capacities.ai` fields expose `globally_disabled`, `read_only`, `durable_rollout_enabled`, `writers_enabled`, `clinical_native_writes_enabled`, and `voice_enabled`.
- **Deferred Local Voice (`T034`/`T035`)**: `assistant_local_voice_enabled` in `assistant_rollout_service.py` and `VOICE_INPUT_ENABLED` / `useVoiceInput()` in `frontend/src/hooks/useVoiceInput.js` remain **permanently OFF** (`speechSupported: false`). Microphone buttons must remain absent and `window.SpeechRecognition` must never be instantiated until verified local ASR is delivered.
