// Offline sync status — a tiny event-based store shared by the sync
// engine, the sync coordinator, the outbox and the pending-sync UI.
//
// No React and no axios here: the engine/coordinator update it,
// PendingSyncBadge subscribes to it. Events are also dispatched on
// window so the banner (NetworkStatusBanner) can listen without
// importing React state.
//
// PHASE C — THE SYNC STATE MACHINE (single owner: syncCoordinator.js).
// States: idle / syncing / failed / up-to-date. `DONE` ('done') IS the
// up-to-date state (`UP_TO_DATE` is an alias for the same value, so the
// task's vocabulary reads in code without renaming the stored value
// existing tests and the badge already assert on). Transitions:
//   idle --(sync starts)--> syncing --(flush + pull clean)--> done
//   syncing --(flush stopped / pull failed)--> failed --(retry)--> syncing
//   failed --(outbox emptied by discard)--> idle (via setSyncState)
// The snapshot also carries flush progress, per-collection pull status,
// the auth-blocked flag and the last-sync timestamp, so the UI can show
// "3 of 12 pending", which collections refreshed, and when sync last ran.
//
// PERSISTENCE: last-sync metadata is written to the offline store's
// mirrorMeta (`sync:meta`) on every terminal transition (and on entering
// SYNCING, so a kill mid-sync is detectable). It is best-effort and
// fire-and-forget — a persistence failure must never break sync. On
// boot, restoreSyncStatus() reads it back: a stored 'syncing' state
// means the app was killed mid-sync, so it is restored as 'idle' and
// the boot trigger re-runs the full cycle (flush first, then pull).
// The outbox itself is the source of truth for what still needs
// sending; the meta record only remembers WHEN sync last ran and HOW
// it ended.

import { OFFLINE_QUEUE_CHANGED_EVENT, OFFLINE_SYNC_STATE_EVENT } from './queueable';
import { getOfflineStore, MIRROR_META_STORE } from './offlineDb';

export const SYNC_STATES = Object.freeze({
    IDLE: 'idle',
    SYNCING: 'syncing',
    DONE: 'done',
    // Phase C alias: DONE is the up-to-date state.
    UP_TO_DATE: 'done',
    FAILED: 'failed',
});

/** mirrorMeta key holding the persisted last-sync metadata. */
export const SYNC_META_KEY = 'sync:meta';

let syncState = SYNC_STATES.IDLE;
let lastSyncAt = null;
let lastSyncError = null;
// Flush progress: { phase: 'flush'|'pull', attempted, total } or null
// when no sync has run yet in this session.
let progress = null;
// Per-collection pull status: { [key]: { status, label, updatedAt, error? } }
let pull = {};
// True when the last flush stopped on 401: credentials, not content,
// blocked the sync. Cleared on the next successful sync or logout.
let authBlocked = false;

const listeners = new Set();

function snapshot() {
    return { syncState, lastSyncAt, lastSyncError, progress, pull, authBlocked };
}

function emit() {
    const current = snapshot();
    listeners.forEach((listener) => {
        try {
            listener(current);
        } catch {
            // a broken listener must never break sync
        }
    });
    if (typeof window !== 'undefined' && typeof window.dispatchEvent === 'function') {
        window.dispatchEvent(new CustomEvent(OFFLINE_SYNC_STATE_EVENT, { detail: current }));
    }
}

export function getSyncStatus() {
    return snapshot();
}

export function subscribeSyncStatus(listener) {
    listeners.add(listener);
    return () => listeners.delete(listener);
}

/** Persist the last-sync metadata durably (mirrorMeta). Best-effort. */
function persistSyncMeta() {
    try {
        const record = {
            key: SYNC_META_KEY,
            updatedAt: Date.now(),
            syncState,
            lastSyncAt,
            lastSyncError,
            patientId: null,
        };
        const stored = getOfflineStore().then((store) => store.putMirror(MIRROR_META_STORE, record));
        // Swallow persistence failures (e.g. a closed IndexedDB): the
        // in-memory snapshot stays authoritative for this session.
        if (stored && typeof stored.catch === 'function') stored.catch(() => {});
    } catch {
        // never break sync on a persistence failure
    }
}

/**
 * Read the persisted last-sync metadata back into this store. A stored
 * 'syncing' state means the app was killed mid-sync: it is restored as
 * 'idle' (the boot trigger re-runs the cycle) while lastSyncAt keeps
 * the time of the last COMPLETED sync. Returns the restored snapshot.
 */
export async function restoreSyncStatus() {
    try {
        const store = await getOfflineStore();
        const record = await store.getMirror(MIRROR_META_STORE, SYNC_META_KEY);
        if (!record) return snapshot();
        lastSyncAt = record.lastSyncAt ?? null;
        lastSyncError = record.lastSyncError ?? null;
        const storedState = record.syncState;
        if (storedState === SYNC_STATES.DONE || storedState === SYNC_STATES.FAILED) {
            syncState = storedState;
        } else {
            // 'syncing' (killed mid-sync), 'idle', or unknown: start idle.
            syncState = SYNC_STATES.IDLE;
            lastSyncError = storedState === SYNC_STATES.SYNCING
                ? 'interrupted'
                : lastSyncError;
        }
        emit();
        return snapshot();
    } catch {
        return snapshot();
    }
}

/** Test-only: reset the in-memory status (does not touch persistence). */
export function resetSyncStatusForTests() {
    syncState = SYNC_STATES.IDLE;
    lastSyncAt = null;
    lastSyncError = null;
    progress = null;
    pull = {};
    authBlocked = false;
    emit();
}

export function setSyncState(state, error = null) {
    syncState = state;
    if (state === SYNC_STATES.DONE || state === SYNC_STATES.FAILED) {
        lastSyncAt = Date.now();
    }
    lastSyncError = error;
    persistSyncMeta();
    emit();
}

/** Flush/pull progress for the UI ("3 of 12 pending"). */
export function setSyncProgress(nextProgress) {
    progress = nextProgress ? { ...nextProgress } : null;
    emit();
}

/** Per-collection pull status, keyed by collection key (see warmReadCache). */
export function setPullStatus(key, status, { label = null, error = null } = {}) {
    pull = {
        ...pull,
        [key]: { status, label, updatedAt: Date.now(), error },
    };
    emit();
}

export function resetPullStatus() {
    pull = {};
    emit();
}

/** Whether the last flush stopped on 401 (credentials blocked sync). */
export function setAuthBlocked(blocked) {
    authBlocked = blocked === true;
    emit();
}

export function emitQueueChanged(change, item = null) {
    if (typeof window !== 'undefined' && typeof window.dispatchEvent === 'function') {
        window.dispatchEvent(
            new CustomEvent(OFFLINE_QUEUE_CHANGED_EVENT, { detail: { change, item } }),
        );
    }
}
