// Sync coordinator — Phase C. The single owner of a full sync cycle:
// FLUSH the outbox first, THEN PULL fresh server data for all mirrored
// collections. One state machine, one in-flight cycle, one place that
// decides what "synced" means.
//
// CYCLE (Capacitor only; no-op on the plain web):
//   1. FLUSH — flushOutbox() replays queued mutations FIFO through the
//      normal axios instance. Its semantics are unchanged (drop-only-
//      on-2xx; 401 stops without losing the queue; 409/422 FAILED and
//      continue; 5xx/network FAILED and stop; backoff 5s×2ⁿ capped at
//      5 min). The flush owns NO state transitions here — the
//      coordinator passes reportState: false and drives the machine.
//   2. PULL — only when the flush did not stop: warmReadCache({ force })
//      re-fetches every mirrored collection. The response interceptor
//      mirrors each success with list-upserts only (Phase A rule: a
//      partial page never deletes mirror records the server simply did
//      not return) and respects tombstones, so a locally-deleted record
//      is never resurrected by a refresh, and pending records are never
//      clobbered. Per-collection status is reported into offlineStatus.
//   3. INVALIDATE — when the flush confirmed anything or the pull
//      fetched anything, active React Query queries are invalidated
//      (server-wins for reads: the screen re-renders from server data).
//   4. DONE — state up-to-date, last-sync timestamp persisted.
//
// STATE MACHINE (see offlineStatus.js): idle → syncing → done
// (up-to-date) | failed. A second trigger while a cycle is in flight
// JOINS the in-flight promise — it never runs a duplicate flush (a
// duplicate flush could double-send a mutation whose 2xx response was
// still in flight).
//
// TRIGGERS (wired in useOfflineSync.js): verified recovery, boot when
// ONLINE, manual retry, and a successful token refresh after a sync was
// blocked by 401. NO background sync while the app is killed — the
// Capacitor WebView path used here has no Background Sync API; a sync
// runs only while the app is open.
//
// KILL-MID-SYNC SAFETY: every step is resumable, none is half-applied.
//   * An outbox item is removed ONLY after its replay resolves 2xx.
//     Kill the app at any point and the un-confirmed items are still
//     queued; the next boot re-runs the cycle and replays them. A
//     confirmed item is never replayed (its id is gone from the outbox).
//   * The pull is idempotent list upserts; killing mid-pull just means
//     the next pull re-fetches the same collections. Tombstones and
//     pending records survive (mirrorGetResponse rules).
//   * The persisted sync meta records 'syncing' at cycle start, so a
//     kill leaves a detectable interrupted state; restoreSyncStatus()
//     maps it back to idle on the next boot and the boot trigger
//     resumes the cycle.
//   * RESIDUAL DUPLICATE RISK (honest): if a replay's 2xx response is
//     lost — the server committed the write but the app was killed or
//     the network dropped before the response arrived — the item stays
//     queued and the next flush replays it, creating a DUPLICATE server
//     record. The outbox cannot distinguish "never sent" from "sent,
//     response lost" without server-side idempotency keys, and the
//     backend does not accept them today. The window is one replay per
//     kill-during-confirm; the 409 path will usually catch the second
//     attempt for creates with a server uniqueness rule, but that is
//     not guaranteed. Documented here and in the offline README.

import { isCapacitorNative } from '../../api/capacitorAuth';
import { hasSessionCookieHint } from '../../api/authSession';
import { getConnectionState, CONNECTION_STATES } from '../connectivity/connectivityStore';
import { queryClient } from '../../lib/queryClient';
import { flushOutbox, computeBackoffMs } from './syncEngine';
import { warmReadCache } from './warmReadCache';
import {
    getSyncStatus,
    setSyncState,
    setSyncProgress,
    setPullStatus,
    resetPullStatus,
    setAuthBlocked,
    SYNC_STATES,
} from './offlineStatus';

let syncInFlight = null;
let retryTimer = null;
let lastApi = null;
let lastStore = null;

function clearRetryTimer() {
    if (retryTimer) {
        clearTimeout(retryTimer);
        retryTimer = null;
    }
}

/** Cancel a pending backoff retry (manual retry / recovery supersede it). */
export function cancelScheduledSyncRetry() {
    clearRetryTimer();
}

/**
 * Schedule ONE backoff retry after a flush that stopped on 5xx/network
 * (computeBackoffMs: 5s×2ⁿ, capped at 5 min). Only one timer is ever
 * pending; recovery and manual retry clear it.
 */
function scheduleBackoffRetry(api, store, retryCount) {
    clearRetryTimer();
    retryTimer = setTimeout(() => {
        retryTimer = null;
        runFullSync({ api, store }).catch(() => {});
    }, computeBackoffMs(retryCount));
    // Never keep a test runner / process alive on a pending retry.
    if (typeof retryTimer === 'object' && retryTimer !== null && typeof retryTimer.unref === 'function') {
        retryTimer.unref();
    }
}

/** Test-only: drop the in-flight promise and any pending retry timer. */
export function resetSyncCoordinatorForTests() {
    syncInFlight = null;
    clearRetryTimer();
    lastApi = null;
    lastStore = null;
}

/** True when a sync cycle is currently running. */
export function isSyncRunning() {
    return syncInFlight !== null;
}

/** True when the last cycle stopped on 401 and awaits fresh credentials. */
export function isSyncBlockedByAuth() {
    return getSyncStatus().authBlocked === true;
}

/**
 * Run one full sync cycle: flush, then pull. Concurrent callers share
 * the single in-flight cycle (join, never duplicate). Returns the cycle
 * result: { ...flushResult, pulled, authBlocked }.
 */
export function runFullSync({ api, store } = {}) {
    if (syncInFlight) return syncInFlight;
    syncInFlight = (async () => {
        try {
            return await runCycle({ api, store });
        } finally {
            syncInFlight = null;
        }
    })();
    return syncInFlight;
}

async function runCycle({ api, store }) {
    if (!isCapacitorNative()) {
        return {
            skipped: 'not-native', attempted: 0, confirmed: 0, failed: 0, deferred: 0,
            pulled: null, authBlocked: false,
        };
    }
    if (!api || !store) {
        return {
            skipped: 'missing-api-or-store', attempted: 0, confirmed: 0, failed: 0, deferred: 0,
            pulled: null, authBlocked: false,
        };
    }
    lastApi = api;
    lastStore = store;
    // Any pending backoff retry is superseded by this explicit cycle.
    clearRetryTimer();

    setSyncState(SYNC_STATES.SYNCING);
    setAuthBlocked(false);
    resetPullStatus();
    setSyncProgress({ phase: 'flush', attempted: 0, confirmed: 0, failed: 0, deferred: 0, total: 0 });

    // --- Phase 1: FLUSH -----------------------------------------------
    const flushResult = await flushOutbox({
        api,
        store,
        reportState: false,
        onProgress: (progress) => setSyncProgress(progress),
    });

    // --- 401: stop everything, keep the queue, await fresh credentials.
    if (flushResult.stopped === 'auth') {
        setAuthBlocked(true);
        setSyncState(SYNC_STATES.FAILED, 'Sync blocked: session expired (401)');
        setSyncProgress(null);
        return { ...flushResult, pulled: null, authBlocked: true };
    }

    // --- 5xx / network / store error: stop, schedule one backoff retry.
    if (flushResult.stopped) {
        setSyncState(SYNC_STATES.FAILED, `Sync stopped: ${flushResult.stopped}`);
        setSyncProgress(null);
        const items = await store.listOutbox().catch(() => []);
        const worstRetry = items.reduce((max, item) => Math.max(max, item.retryCount || 0), 0);
        if (flushResult.stopped === 'network' || flushResult.stopped.startsWith('server-')) {
            scheduleBackoffRetry(api, store, worstRetry);
        }
        return { ...flushResult, pulled: null, authBlocked: false };
    }

    // --- Phase 2: PULL --------------------------------------------------
    // Only with a session to pull with (a logged-out boot must not spray
    // 401s across every collection), and only while ONLINE.
    let pulled = null;
    if (hasSessionCookieHint() && getConnectionState() === CONNECTION_STATES.ONLINE) {
        setSyncProgress({
            phase: 'pull',
            attempted: flushResult.attempted,
            confirmed: flushResult.confirmed,
            failed: flushResult.failed,
            deferred: flushResult.deferred,
            total: flushResult.attempted + flushResult.deferred,
        });
        const collectionStatus = {};
        const onCollection = (key, status) => {
            collectionStatus[key] = status;
            setPullStatus(key, status.status, { label: status.label, error: status.error ?? null });
        };
        const warmed = await warmReadCache({ force: true, onCollection }).catch(() => false);
        const entries = Object.values(collectionStatus);
        pulled = {
            ran: warmed === true,
            succeeded: entries.filter((entry) => entry.status === 'done').length,
            failed: entries.filter((entry) => entry.status === 'failed').length,
            collections: collectionStatus,
        };
        // Server-wins for reads: the pull refreshed the mirror, so the
        // screens re-render from the fresh data.
        if (flushResult.confirmed > 0 || pulled.succeeded > 0) {
            try {
                await queryClient.invalidateQueries({ type: 'active' });
            } catch {
                // never break sync on a query-client error
            }
        }
    } else {
        pulled = { ran: false, succeeded: 0, failed: 0, skipped: 'no-session-or-offline', collections: {} };
    }

    // --- Phase 3: DONE ---------------------------------------------------
    // A failed pull collection does not fail the whole cycle: the outbox
    // is clean (or holds only user-flagged conflicts) and the next
    // recovery/boot re-pulls. Only failed ITEMS keep the state FAILED so
    // the badge stays red until the user resolves them.
    if (flushResult.failed > 0) {
        setSyncState(SYNC_STATES.FAILED, `${flushResult.failed} change(s) need review`);
    } else {
        setSyncState(SYNC_STATES.DONE);
    }
    setSyncProgress(null);
    return { ...flushResult, pulled, authBlocked: false };
}

/**
 * Resume a sync that was blocked by 401, after a token refresh
 * succeeded (see apiClient.js: AUTH_REFRESHED_EVENT). Only runs when a
 * cycle is actually blocked on auth — a refresh that happens while
 * nothing is blocked is not a sync trigger.
 */
export function resumeSyncAfterRefresh() {
    if (!isSyncBlockedByAuth()) return null;
    if (!lastApi || !lastStore) return null;
    clearRetryTimer();
    return runFullSync({ api: lastApi, store: lastStore });
}
