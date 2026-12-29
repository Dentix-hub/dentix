import {
    CONNECTION_STATES,
    useConnectivityStore,
} from '../pwa/connectivity/connectivityStore';

// Offline write safety (plan §10.4): while the backend is confirmed
// unreachable, state-changing requests fail immediately with a clear error
// instead of hanging or appearing to succeed. Form state is preserved because
// mutations simply reject; nothing is ever queued for silent replay.
export const OFFLINE_WRITE_BLOCKED_EVENT = 'dentix:offline-write-blocked';

export function createOfflineWriteError() {
    const error = new Error('OFFLINE_WRITE_BLOCKED');
    error.code = 'OFFLINE_WRITE_BLOCKED';
    error.isOfflineWriteBlock = true;
    return error;
}

export function assertWriteOnline() {
    const browserOffline = typeof navigator !== 'undefined' && navigator.onLine === false;
    if (browserOffline || useConnectivityStore.getState().state === CONNECTION_STATES.OFFLINE) {
        window.dispatchEvent(new CustomEvent(OFFLINE_WRITE_BLOCKED_EVENT));
        throw createOfflineWriteError();
    }
}
