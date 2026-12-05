import { useEffect } from 'react';
import { queryClient } from '@/lib/queryClient';
import { isCapacitorNative } from '@/api/capacitorAuth';
import {
    CONNECTION_STATES,
    useConnectivityStore,
} from './connectivityStore';
import { probeBackend } from './probeBackend';

const recoveryListeners = new Set();

/**
 * Register a callback invoked once per verified recovery
 * (OFFLINE/DEGRADED -> probe success -> ONLINE).
 */
export function onConnectionRecovered(listener) {
    recoveryListeners.add(listener);
    return () => recoveryListeners.delete(listener);
}

// While DEGRADED, re-probe on a timer so a waking backend is noticed
// without the user tapping retry or backgrounding the app. Previously a
// single failed probe flipped the app to DEGRADED and it stayed there
// indefinitely — the orange banner could sit on screen long after the
// server had woken up, and nothing re-fetched the failed lists. One
// probe can itself take up to 90s against a cold Space, so the gap
// between attempts is short (20s); the attempts are what take time.
// Only one timer is ever pending; it is cleared on recovery (ONLINE)
// and when the device itself goes offline (the 'online' event is the
// trigger there instead).
const RETRY_DELAY_MS = 20000;
let retryTimer = null;

function clearRetryTimer() {
    if (retryTimer !== null) {
        clearTimeout(retryTimer);
        retryTimer = null;
    }
}

function scheduleRetry() {
    // H1 (PR #391): the 20s retry loop is Capacitor-only. On the plain
    // web the boot probe / retry loop ran too, and the fixed banner it
    // drove covered the nav menu button (4 Playwright failures).
    if (!isCapacitorNative()) return;
    if (retryTimer !== null) return;
    retryTimer = setTimeout(() => {
        retryTimer = null;
        evaluate().catch(() => {});
    }, RETRY_DELAY_MS);
    // Never keep a test runner / process alive on a pending retry.
    if (typeof retryTimer === 'object' && retryTimer !== null && typeof retryTimer.unref === 'function') {
        retryTimer.unref();
    }
}

function transition(state) {
    const store = useConnectivityStore.getState();
    const previous = store.state;
    if (previous === state) return;
    if (state === CONNECTION_STATES.ONLINE || state === CONNECTION_STATES.OFFLINE) {
        clearRetryTimer();
    }
    store.setState(state);
    if (state === CONNECTION_STATES.ONLINE && previous !== CONNECTION_STATES.ONLINE) {
        // Verified recovery (OFFLINE/DEGRADED -> ... -> ONLINE): revalidate
        // currently mounted read queries once. Mutations are never replayed
        // (React Query does not replay them and the query client keeps
        // retry: false for mutations).
        queryClient.invalidateQueries({ type: 'active' }).catch(() => {});
        recoveryListeners.forEach((listener) => {
            try {
                listener();
            } catch {
                // A broken listener must never break connectivity tracking.
            }
        });
    }
}

async function evaluate() {
    if (typeof navigator !== 'undefined' && navigator.onLine === false) {
        transition(CONNECTION_STATES.OFFLINE);
        return;
    }
    const current = useConnectivityStore.getState().state;
    if (current === CONNECTION_STATES.OFFLINE || current === CONNECTION_STATES.DEGRADED) {
        // Surface the recovery attempt only when recovering from a bad state;
        // background probes from a healthy state stay silent.
        transition(CONNECTION_STATES.RECOVERING);
    }
    const ok = await probeBackend();
    useConnectivityStore.getState().markProbe(ok);
    transition(ok ? CONNECTION_STATES.ONLINE : CONNECTION_STATES.DEGRADED);
    if (ok) {
        clearRetryTimer();
    } else {
        // Keep trying while the backend wakes: a single slow probe must
        // not leave the app stuck on DEGRADED until the user intervenes.
        scheduleRetry();
    }
}

let controllerStarted = false;

function startController() {
    if (controllerStarted || typeof window === 'undefined') return;
    controllerStarted = true;

    // H1 (PR #391): the boot probe is Capacitor-only. On the plain web
    // the app must not probe on mount — probe on the online event /
    // visibility change / manual retry instead, as before.
    // Probe once at boot so the banner state is truthful from the start
    // instead of assuming ONLINE until the first visibility change or
    // manual retry. Fire-and-forget: a slow cold-start probe must never
    // block boot, and evaluate() schedules its own retries on failure.
    if (isCapacitorNative()) evaluate().catch(() => {});

    window.addEventListener('offline', () => transition(CONNECTION_STATES.OFFLINE));
    window.addEventListener('online', () => {
        evaluate();
    });
    document.addEventListener('visibilitychange', () => {
        if (document.visibilityState === 'visible') evaluate();
    });
}

/**
 * React binding for the connectivity controller (plan §10.2).
 * Mount once anywhere; the underlying controller is a singleton.
 */
export function useConnectivity() {
    useEffect(() => {
        startController();
    }, []);
}

export { evaluate as evaluateConnectivity };
