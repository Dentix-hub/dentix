// Wiring: when to run a full sync cycle, and the React hook for sync status.
//
// TRIGGERS (all, Capacitor only) — each runs ONE full cycle
// (flush-then-pull) through runFullSync in syncCoordinator.js, which
// joins concurrent triggers into a single in-flight cycle:
//   1. Verified recovery — onConnectionRecovered() from
//      src/pwa/connectivity/useConnectivity.js. That hook fires only after
//      the probe confirms the backend actually answered, so a sync never
//      starts on a merely "Wi-Fi is back" signal. (Note the recovery
//      listener also invalidates active React Query queries — server-wins
//      for reads — before our sync runs; listeners run in registration
//      order, so register this one early, in App.jsx via initOfflineSync.)
//   2. App start when online — if the connectivity store already says
//      ONLINE at boot and the outbox is non-empty, run once. This
//      covers items queued in a previous app session, and resumes a
//      cycle interrupted by the app being killed mid-sync (the flush is
//      drop-only-on-2xx and the pull is idempotent upserts, so resuming
//      is safe — see syncCoordinator.js).
//   3. Manual retry — retrySyncNow() from the pending-sync UI.
//   4. Token refresh — after a sync was blocked by 401, the next
//      successful token refresh resumes it (AUTH_REFRESHED_EVENT,
//      dispatched by apiClient.js after a Capacitor refresh succeeds).
//
// BACKOFF: a cycle that stops on 5xx/network schedules ONE retry after
// computeBackoffMs(worst retryCount among failed items), capped at 5 min
// (owned by the coordinator). Recovery and manual retry cancel it.

import { useEffect, useState } from 'react';
import { isCapacitorNative } from '../../api/capacitorAuth';
import { getConnectionState, CONNECTION_STATES } from '../connectivity/connectivityStore';
import { onConnectionRecovered } from '../connectivity/useConnectivity';
import { AUTH_REFRESHED_EVENT } from './queueable';
import { getSyncStatus, subscribeSyncStatus, restoreSyncStatus } from './offlineStatus';
import {
    runFullSync,
    resumeSyncAfterRefresh,
    cancelScheduledSyncRetry,
    resetSyncCoordinatorForTests,
} from './syncCoordinator';
import { getOfflineStore } from './offlineDb';

let started = false;

/**
 * Start the offline sync wiring once (safe to call repeatedly; only the
 * first call registers). Must be called with the axios instance — the
 * sync engine replays through it. No-op on the plain web.
 * Call site (see the patch): App.jsx, inside AppRoutes or App, once.
 */
export function initOfflineSync({ api } = {}) {
    if (started) return () => {};
    if (!isCapacitorNative()) return () => {};
    started = true;

    // Restore the persisted last-sync state first: a stored 'syncing'
    // means the app was killed mid-sync, so the boot trigger below
    // resumes the cycle instead of showing a stale state.
    restoreSyncStatus().catch(() => {});

    let storePromise = null;
    const getStore = () => {
        if (!storePromise) storePromise = getOfflineStore();
        return storePromise;
    };
    const runSync = async () => {
        const store = await getStore();
        return runFullSync({ api, store });
    };

    const unsubscribeRecovery = onConnectionRecovered(() => {
        cancelScheduledSyncRetry();
        runSync().catch(() => {});
    });

    // A sync blocked by 401 resumes only once fresh credentials exist.
    const onAuthRefreshed = () => {
        resumeSyncAfterRefresh()?.catch?.(() => {});
    };
    window.addEventListener(AUTH_REFRESHED_EVENT, onAuthRefreshed);

    // Boot-time sync: only when the store already believes we are ONLINE
    // (a cold backend will fail the probe and leave us DEGRADED/OFFLINE,
    // in which case recovery — not boot — is the trigger).
    if (getConnectionState() === CONNECTION_STATES.ONLINE) {
        runSync().catch(() => {});
    }

    return () => {
        unsubscribeRecovery?.();
        window.removeEventListener(AUTH_REFRESHED_EVENT, onAuthRefreshed);
        cancelScheduledSyncRetry();
        resetSyncCoordinatorForTests();
        started = false;
    };
}

/** Manual retry from the pending-sync UI. Returns the cycle result. */
export async function retrySyncNow({ api } = {}) {
    if (!isCapacitorNative()) return { skipped: 'not-native', attempted: 0, confirmed: 0, failed: 0 };
    cancelScheduledSyncRetry();
    const store = await getOfflineStore();
    return runFullSync({ api, store });
}

/**
 * React hook: current sync status + live outbox counts for the UI.
 * Counts are re-read from the store on every queue-changed event and on
 * mount. Returns { syncState, lastSyncAt, lastSyncError, progress, pull,
 * authBlocked, pending, failed }.
 */
export function useOfflineSyncStatus() {
    const [status, setStatus] = useState(() => getSyncStatus());
    const [counts, setCounts] = useState({ pending: 0, failed: 0 });

    useEffect(() => {
        let cancelled = false;
        const refreshCounts = async () => {
            if (!isCapacitorNative()) return;
            try {
                const store = await getOfflineStore();
                const items = await store.listOutbox();
                if (!cancelled) {
                    setCounts({
                        pending: items.filter((i) => i.status === 'pending').length,
                        failed: items.filter((i) => i.status === 'failed').length,
                    });
                }
            } catch {
                // counts stay at last known values
            }
        };
        refreshCounts();
        const unsubscribeStatus = subscribeSyncStatus(setStatus);
        const onQueueChanged = () => refreshCounts();
        window.addEventListener('dentix:offline-queue-changed', onQueueChanged);
        return () => {
            cancelled = true;
            unsubscribeStatus();
            window.removeEventListener('dentix:offline-queue-changed', onQueueChanged);
        };
    }, []);

    return { ...status, ...counts };
}
