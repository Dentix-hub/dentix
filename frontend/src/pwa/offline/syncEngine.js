// Sync engine — replays the durable outbox to the server, strictly FIFO.
//
// CONFLICT RULE (implemented here, documented in offlineDb.js):
//   * Reads: server-wins (a fresh server response overwrites the cache).
//   * Queued mutations: last-write-wins in FIFO order. Each item is
//     replayed exactly as recorded. A 409/422 rejection marks the item
//     FAILED and the engine continues with the next item — the client
//     NEVER auto-overwrites server data and NEVER silently drops the
//     rejected change; the user resolves it from the pending-sync UI.
//
// DROP RULE: an item is removed from the outbox ONLY after the replay
// resolves with 2xx (axios resolves only on 2xx by default). Every other
// outcome keeps the item queued.
//
// FAILURE RULES (per item, in order):
//   * 401 (auth)            → STOP the whole flush immediately. The item
//     is NOT marked failed (its credentials, not its content, are the
//     problem); the user must re-login. Nothing is dropped.
//   * 409 / 422 (conflict / validation against current server state)
//                           → mark FAILED (lastError + retryCount + 1)
//     AND NEEDS-REVIEW: the current server version of the record is
//     captured best-effort (fetchServerVersion) so the user can compare
//     both versions and decide (see conflictReview.js). CONTINUE with
//     the next item. Never auto-merged, never silently dropped.
//   * other 4xx             → mark FAILED, CONTINUE.
//   * 5xx / network error   → mark FAILED (retryCount + 1), STOP the
//     flush. The backend may be down or cold-starting; hammering it with
//     the rest of the queue helps nobody. The next verified recovery (or
//     a manual retry) resumes, with backoff — see computeBackoffMs.
//   * success (2xx)         → remove from outbox, replace the pending
//     mirror entry with the server-confirmed version (or drop the temp
//     record when the response carries no usable id), rewrite any
//     still-queued dependents of this create to the real server id
//     (see resolveDependentsAfterConfirm), CONTINUE.
//
// DEPENDENCIES (Phase B): an item with `dependsOn` (it references a
// still-queued create's temp id) is never sent as-is:
//   * prerequisite still queued (pending) → DEFER this item for this
//     flush (leave it pending, do not count it as attempted or failed).
//     In FIFO order this should not happen — the prerequisite is older
//     and was attempted first — so this branch is a safety net.
//   * prerequisite FAILED (409/422/…) → mark the dependent FAILED with
//     a loud error pointing at the prerequisite, CONTINUE. Retrying it
//     is pointless until the user resolves the original item.
//   * prerequisite GONE without a resolved server id (it was
//     discarded, or its confirm carried no usable id) → mark the
//     dependent FAILED ('the original item no longer exists on the
//     server'), CONTINUE. Never send a request referencing a temp id.
//
// REPLAY PATH: items are replayed through the NORMAL axios instance
// (injected by the caller — this module never imports apiClient, to avoid
// an import cycle), so Bearer attach, envelope unwrap and the 401-refresh
// flow all apply exactly as for a live request. The replay sets
// `_offlineReplay: true` and `_allowOffline: true` so the offline guard
// in the request interceptor does not re-queue or re-reject the replay
// if connectivity flips mid-flush. The Authorization header is NOT
// stored in the queue; the interceptor re-attaches the CURRENT token.
//
// IDENTITY (PR #391 C1): before replaying an item, its tenantId/userId
// stamp is checked against the active session (see sessionScope.js).
// A mismatch is NEVER replayed — it is marked FAILED with a clear
// message (replaying another clinic's write with this user's token
// would be a cross-tenant write injection). The check is FAIL-CLOSED:
// an unstamped item, or no recorded session identity, is a mismatch
// too — there is no "legacy" adoption that stamps-and-replays an
// item under the current user.
//
// IDEMPOTENCY (PR #391 H4 — verified against the backend, 2026-12-03):
// every replay sends `Idempotency-Key: <item id>`. The backend allows
// the header (CORS allow_headers includes it) but ONLY
// `POST /api/v1/payments` actually honours it
// (backend/routers/payments.py `@idempotent(expire=120)` — the key
// lives in the server cache for 120 seconds only). NO other
// financial/inventory route has `@idempotent` at all (expenses,
// accounting salaries, laboratory payments, inventory receive/consume,
// clinical-charge invoicing), so a lost 2xx on one of those could
// still double-apply — which is why those routes are NOT queueable
// offline at all (see NON_QUEUEABLE_PATTERNS 'non-idempotent-financial'
// in queueable.js). The backend answers a detected duplicate with
// 409 "Duplicate request detected" — that is a CONFIRMATION here, not
// a conflict: the server already applied the operation, so the item is
// dropped as confirmed. (The key is namespaced per tenant server-side
// and expires — see idempotency.py — so a genuinely new item, with a
// new id, is never blocked by an old key.)
// FOLLOW-UP (later slice, needs a backend change): extend
// `@idempotent` to the other financial/inventory POST routes (and a
// longer expiry than 120s) so they can be queued offline safely.

import { isCapacitorNative } from '../../api/capacitorAuth';
import { emitQueueChanged, setSyncState, SYNC_STATES } from './offlineStatus';
import { resolveDependentsAfterConfirm } from './queueable';
import { confirmPendingMirrorWrite } from './mirror';
import { classifyConflict, fetchServerVersion } from './conflictReview';
import { checkOutboxItemIdentity } from './sessionScope';

const BASE_BACKOFF_MS = 5000;
const MAX_BACKOFF_MS = 5 * 60 * 1000;

/** Exponential backoff between flush attempts: 5s, 10s, 20s, … capped 5min. */
export function computeBackoffMs(retryCount) {
    const attempt = Math.max(0, Number(retryCount) || 0);
    return Math.min(MAX_BACKOFF_MS, BASE_BACKOFF_MS * 2 ** attempt);
}

/** Rebuild the axios `data` for a queued item from its stored form. */
export function replayBody(item) {
    switch (item.bodyKind) {
        case 'empty':
            return undefined;
        case 'json':
        case 'text':
            return item.body;
        case 'urlencoded':
            return item.body;
        case 'form': {
            const form = new FormData();
            for (const [key, value] of item.body || []) form.append(key, value);
            return form;
        }
        default:
            return item.body;
    }
}

function errorMessage(error) {
    if (error?.response) {
        const detail = error.response.data?.detail;
        const text = typeof detail === 'string' ? detail : error.response.data?.message;
        return text || `HTTP ${error.response.status}`;
    }
    return error?.message || 'Network error';
}

/**
 * The backend's idempotency guard answered "this Idempotency-Key was
 * already applied" — the operation IS on the server, so the item is
 * confirmed, not failed. See the header comment (H4).
 */
function isDuplicateReplayError(error) {
    if (error?.response?.status !== 409) return false;
    const detail = error.response.data?.detail;
    return typeof detail === 'string' && detail.includes('Duplicate request detected');
}

let flushInFlight = null;

/**
 * Flush the outbox FIFO, one item at a time.
 * @param {Object} args
 * @param {Object} args.api   the axios instance (api from apiClient.js)
 * @param {Object} args.store the offline store (createOfflineStore result)
 * @param {boolean} [args.reportState=true] when false the caller
 *   (syncCoordinator.js) owns the sync-state transitions and the flush
 *   only reports progress — it must not flip the state machine to DONE
 *   mid-cycle, before the pull phase has run.
 * @param {Function} [args.onProgress] optional per-item progress
 *   callback ({ phase: 'flush', attempted, confirmed, failed, deferred, total })
 * @returns {Promise<{skipped?:string, attempted:number, confirmed:number, failed:number, deferred:number, stopped?:string}>}
 * `skipped: 'not-native'` on the plain web (the web never queues, so
 * there is nothing to flush). Concurrent calls share one in-flight flush.
 */
export function flushOutbox({ api, store, reportState = true, onProgress = null }) {
    if (flushInFlight) return flushInFlight;
    flushInFlight = (async () => {
        try {
            return await runFlush({ api, store, reportState, onProgress });
        } finally {
            flushInFlight = null;
        }
    })();
    return flushInFlight;
}

async function runFlush({ api, store, reportState, onProgress }) {
        if (!isCapacitorNative()) {
            return { skipped: 'not-native', attempted: 0, confirmed: 0, failed: 0, deferred: 0 };
        }
        if (!api || !store) {
            return { skipped: 'missing-api-or-store', attempted: 0, confirmed: 0, failed: 0, deferred: 0 };
        }

        if (reportState) setSyncState(SYNC_STATES.SYNCING);
        const result = { attempted: 0, confirmed: 0, failed: 0, deferred: 0, stopped: null };
        // Phase C progress: total is fixed at flush start (pending +
        // failed items); onProgress fires after every item outcome so
        // the UI can show "3 of 12 pending" while the flush runs.
        let total = 0;
        const reportProgress = () => {
            try {
                onProgress?.({
                    phase: 'flush',
                    attempted: result.attempted,
                    confirmed: result.confirmed,
                    failed: result.failed,
                    deferred: result.deferred,
                    total,
                });
            } catch {
                // a broken progress listener must never break the flush
            }
        };
        try {
            const items = await store.listOutbox();
            total = items.filter((i) => i.status === 'pending' || i.status === 'failed').length;
            reportProgress();
            for (const item of items) {
                // Only pending/failed items are replayed; anything else in
                // the store is left alone.
                if (item.status !== 'pending' && item.status !== 'failed') continue;
                // Re-read the item fresh: an earlier confirm in this same
                // flush may have rewritten its temp references (see
                // resolveDependentsAfterConfirm).
                const fresh = (await store.getOutbox(item.id)) ?? item;
                if (fresh.status !== 'pending' && fresh.status !== 'failed') continue;
                // C1 — identity gate: never replay another tenant/user's
                // write with the current session's token. A mismatch is
                // marked FAILED (visible in the sync panel, never
                // silently dropped). The check is fail-closed: an
                // unstamped item, or no recorded session identity, is
                // a mismatch too — never adopted and replayed.
                const identityCheck = checkOutboxItemIdentity(fresh);
                if (identityCheck === 'mismatch') {
                    const message = 'هذا التغيير يخص مستخدمًا أو عيادة أخرى — لن تتم مزامنته في هذه الجلسة';
                    await store.updateOutbox(fresh.id, {
                        status: 'failed',
                        lastError: message,
                        retryCount: (fresh.retryCount || 0) + 1,
                        failedAt: Date.now(),
                    });
                    result.failed += 1;
                    emitQueueChanged('failed', { ...fresh, lastError: message });
                    reportProgress();
                    continue;
                }
                // Phase B — dependencies: never send a write that still
                // references a temp id (see the header comment).
                // dependsOn is an ARRAY (PR #391 H6) — every prerequisite
                // must be resolved before this item is sent.
                const pendingPrerequisites = [];
                let failedPrerequisite = null;
                let missingPrerequisite = null;
                for (const prerequisiteId of fresh.dependsOn || []) {
                    const prerequisite = await store.getOutbox(prerequisiteId);
                    if (!prerequisite) {
                        missingPrerequisite = prerequisiteId;
                        break;
                    }
                    if (prerequisite.status === 'failed') {
                        failedPrerequisite = prerequisite;
                        break;
                    }
                    pendingPrerequisites.push(prerequisite);
                }
                if (failedPrerequisite) {
                    const message = `تعذّرت مزامنة العنصر المرتبط (${failedPrerequisite.label || 'تغيير سابق'}) — أصلحه أو تجاهله أولاً`;
                    await store.updateOutbox(fresh.id, {
                        status: 'failed',
                        lastError: message,
                        retryCount: (fresh.retryCount || 0) + 1,
                        failedAt: Date.now(),
                    });
                    result.failed += 1;
                    emitQueueChanged('failed', { ...fresh, lastError: message });
                    reportProgress();
                    continue;
                }
                if (missingPrerequisite) {
                    // Prerequisite gone without a resolved server id
                    // (discarded, or its confirm carried no usable id):
                    // fail loudly instead of sending a bogus id.
                    const message = 'تعذّرت مزامنة هذا التغيير: العنصر الأصلي الذي يعتمد عليه غير موجود على الخادم';
                    await store.updateOutbox(fresh.id, {
                        status: 'failed',
                        lastError: message,
                        retryCount: (fresh.retryCount || 0) + 1,
                        failedAt: Date.now(),
                    });
                    result.failed += 1;
                    emitQueueChanged('failed', { ...fresh, lastError: message });
                    reportProgress();
                    continue;
                }
                if (pendingPrerequisites.length > 0) {
                    // Prerequisite still pending: defer, do not attempt.
                    result.deferred += 1;
                    reportProgress();
                    continue;
                }
                result.attempted += 1;
                try {
                    const replayResponse = await api.request({
                        method: fresh.method,
                        url: fresh.url,
                        data: replayBody(fresh),
                        params: fresh.params ?? undefined,
                        headers: {
                            ...(fresh.headers || {}),
                            // H4 — replay under a stable idempotency key
                            // so a lost 2xx cannot double-apply a
                            // payment/salary/stock move. Never overwrite
                            // a key the item already carries.
                            ...(!((fresh.headers || {})['Idempotency-Key'] || (fresh.headers || {})['idempotency-key'])
                                ? { 'Idempotency-Key': fresh.id }
                                : {}),
                        },
                        _allowOffline: true,
                        _offlineReplay: true,
                    });
                    // 2xx only: axios rejects anything else, so reaching
                    // here IS the server confirmation. Drop the item now.
                    await store.removeOutbox(fresh.id);
                    result.confirmed += 1;
                    // Phase B: replace the pending mirror entry with the
                    // server-confirmed version, and rewrite any queued
                    // dependents of this create to the real server id.
                    // Both are best-effort — a mirror failure must never
                    // un-confirm a write the server already accepted.
                    try {
                        await confirmPendingMirrorWrite(store, fresh, replayResponse?.data);
                    } catch {
                        // the next GET refresh repairs the mirror view
                    }
                    try {
                        await resolveDependentsAfterConfirm(store, fresh, replayResponse?.data);
                    } catch {
                        // dependents fail loudly at their turn instead
                    }
                    emitQueueChanged('confirmed', fresh);
                    reportProgress();
                } catch (error) {
                    const status = error?.response?.status;
                    if (status === 401) {
                        // Auth failure: stop everything, do NOT mark the
                        // item failed, do NOT drop it. Re-login required.
                        result.stopped = 'auth';
                        reportProgress();
                        break;
                    }
                    if (isDuplicateReplayError(error)) {
                        // H4 — the server already applied this operation
                        // under this Idempotency-Key (a replay whose 2xx
                        // was lost): drop the item as confirmed, not
                        // FAILED. Dependents cannot be rewritten without
                        // a server id in the 409 body, so they fail
                        // loudly at their turn (documented behaviour
                        // for id-less confirms); the mirror is repaired
                        // by the next GET.
                        await store.removeOutbox(fresh.id);
                        result.confirmed += 1;
                        try {
                            await confirmPendingMirrorWrite(store, fresh, error?.response?.data);
                        } catch {
                            // the next GET refresh repairs the mirror view
                        }
                        emitQueueChanged('confirmed', fresh);
                        reportProgress();
                        continue;
                    }
                    const message = errorMessage(error);
                    // Phase C — conflict capture: a 409/422 is a conflict
                    // with current server state, not a transient failure.
                    // The item is flagged NEEDS-REVIEW and the current
                    // server version of the record is captured (best
                    // effort) so the user can compare both versions and
                    // decide — the client never auto-merges, never more
                    // so for clinical/financial records (see
                    // conflictReview.js). Other 4xx stay plain FAILED.
                    const isConflict = status === 409 || status === 422;
                    const conflictPatch = {};
                    if (isConflict) {
                        conflictPatch.needsReview = true;
                        conflictPatch.conflictKind = classifyConflict(fresh);
                        conflictPatch.conflictAt = Date.now();
                        conflictPatch.serverVersion = await fetchServerVersion(api, fresh);
                    }
                    await store.updateOutbox(fresh.id, {
                        status: 'failed',
                        lastError: message,
                        retryCount: (fresh.retryCount || 0) + 1,
                        failedAt: Date.now(),
                        ...conflictPatch,
                    });
                    result.failed += 1;
                    emitQueueChanged('failed', { ...fresh, lastError: message });
                    reportProgress();
                    if (!status || status >= 500) {
                        // 5xx / network error: backend may be down or
                        // cold-starting — stop, do not hammer it.
                        result.stopped = status ? `server-${status}` : 'network';
                        break;
                    }
                    // 4xx (incl. 409/422): item-specific, continue FIFO.
                }
            }
        } catch (error) {
            // The store itself failed (e.g. IndexedDB error mid-flush):
            // stop, keep everything queued, surface the failure.
            result.stopped = 'store-error';
            if (reportState) setSyncState(SYNC_STATES.FAILED, error?.message || 'Offline store error');
            return result;
        }

        if (reportState) {
            setSyncState(
                result.stopped === 'auth'
                    ? SYNC_STATES.FAILED
                    : result.failed > 0
                        ? SYNC_STATES.FAILED
                        : SYNC_STATES.DONE,
                result.stopped ? `Sync stopped: ${result.stopped}` : null,
            );
        }
        return result;
}
