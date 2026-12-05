// Honest save feedback for queued (offline) writes — Phase D.
//
// A queued write resolves with a 202 pseudo-response whose data carries
// `_offlineQueued: true` and (for creates) a `tempId` (`offline:<queueId>`)
// instead of a server id. Two rules follow from that contract:
//
//   1. Screens must NOT show a "saved on the server" toast for a queued
//      write — the global NetworkStatusBanner already announces "saved on
//      your device" via the `dentix:offline-queued` event. Showing the
//      screen's own success toast as well would tell the user the change
//      is on the server when it is only on the device.
//   2. Screens must NOT chain a second write off `res.data.id` for a
//      queued create — there is no server id yet. Use `queuedTempId(res)`
//      instead; the outbox dependency machinery rewrites the temp id to
//      the real id when the create confirms.
//
// A write whose prerequisite queued create is gone fails loudly with
// OFFLINE_ORPHANED_WRITE (see queueable.js). That error must reach the
// user in plain language, never as a silent failure or a raw code.
//
// Pure helpers (no React) so they can be used from hooks, pages and
// modals alike. All behaviour is Capacitor-only in effect: on the plain
// web no write is ever queued, so `isQueuedWriteResponse` is always
// false there and the helpers are no-ops for the happy path.

import { isCapacitorNative } from '../../api/capacitorAuth';
import {
    CONNECTION_STATES,
    getConnectionState,
} from '../connectivity/connectivityStore';
import { isQueuedResponse } from './queueable';

export { isQueuedResponse };

/** True when the response is a queued (offline) pseudo-response. Accepts
 *  either the axios response (`response.data._offlineQueued`) or an
 *  already-unwrapped body (`response._offlineQueued`). */
export function isQueuedWriteResponse(response) {
    if (!response || typeof response !== 'object') return false;
    return (
        isQueuedResponse(response)
        || response._offlineQueued === true
        || response.data?._offlineQueued === true
    );
}

/** The local stand-in id for a queued create (`offline:<queueId>`), or
 *  null when the response is not a queued create. */
export function queuedTempId(response) {
    if (!response || typeof response !== 'object') return null;
    const tempId = response.data?.tempId ?? response.tempId ?? null;
    return typeof tempId === 'string' && tempId.length > 0 ? tempId : null;
}

/**
 * Describe a mutation result for save feedback. Returns
 * `{ queued, tempId, collapsed }`: `queued` when the write was stored
 * on the device only, `tempId` the local id to chain off (creates),
 * `collapsed` when the write was absorbed by an earlier queued item
 * (e.g. a delete of a still-queued create — nothing will ever be sent).
 */
export function describeSaveResult(response) {
    const queued = isQueuedWriteResponse(response);
    return {
        queued,
        tempId: queued ? queuedTempId(response) : null,
        collapsed: queued
            ? (response.data?.collapsed ?? response.collapsed ?? false) === true
            : false,
    };
}

/** True when the error is an orphaned offline write (its prerequisite
 *  queued create no longer exists). */
export function isOrphanedWriteError(error) {
    return Boolean(
        error
        && (error.code === 'OFFLINE_ORPHANED_WRITE'
            || error.isOfflineOrphanedWrite === true),
    );
}

/** True when the error is the offline write-blocked rejection (a write
 *  that could not be queued: auth, file upload, unserialisable body). */
export function isOfflineWriteBlockedError(error) {
    return Boolean(error && error.code === 'OFFLINE_WRITE_BLOCKED');
}

/**
 * True when the app is running natively AND the backend is currently
 * unreachable (OFFLINE or DEGRADED). Use it to guard things that
 * genuinely cannot work offline — auth, file uploads, AI calls,
 * invoice/receipt printing — with an honest "needs internet" message
 * instead of a dead error or a spinner that never ends.
 */
export function isOfflineUnavailable() {
    if (!isCapacitorNative()) return false;
    const state = getConnectionState();
    return state === CONNECTION_STATES.OFFLINE
        || state === CONNECTION_STATES.DEGRADED;
}

/** Plain-language message for an orphaned write. */
export function orphanedWriteMessage(t) {
    return t('offline.orphaned_write', {
        defaultValue: 'تعذّر حفظ هذا التغيير: يعتمد على سجلّ أُلغي قبل مزامنته. أعد إنشاء السجلّ الأصلي ثم حاول مجددًا.',
    });
}

/**
 * Show the right toast for a mutation result. When the write was queued,
 * show NOTHING here — the banner already announced "saved on your
 * device" — and return `{ queued: true, tempId }` so the caller can
 * chain off the temp id instead of `res.data.id`. Otherwise show the
 * success toast and return `{ queued: false, tempId: null }`.
 * `toast` is the shared toast object (`@/shared/ui`).
 */
export function toastSaveResult(toast, t, response, savedMessage) {
    const result = describeSaveResult(response);
    if (!result.queued) {
        toast.success(savedMessage);
    }
    return result;
}

/**
 * Dismiss a loading toast (react-hot-toast `toast.dismiss(id)`). The
 * banner's queued toast already tells the user the write is saved on
 * the device, so a loading toast left behind by a queued write must go
 * away instead of being replaced by a misleading "saved" toast.
 */
export function dismissLoadingToast(toast, toastId) {
    if (toastId == null) return;
    if (typeof toast?.dismiss === 'function') {
        toast.dismiss(toastId);
    }
}

/**
 * Show the right error toast for a failed mutation. Orphaned writes and
 * offline-blocked writes get their specific plain-language messages;
 * anything else gets `fallbackMessage` (the caller resolves the server
 * detail into it first). Returns which branch was taken. `toastOptions`
 * (e.g. `{ id }` to replace a loading toast) is only passed through
 * when given, so a plain error call stays a single-argument call.
 */
export function toastSaveError(toast, t, error, fallbackMessage, toastOptions = undefined) {
    const showError = (message) => {
        if (toastOptions === undefined) toast.error(message);
        else toast.error(message, toastOptions);
    };
    if (isOrphanedWriteError(error)) {
        showError(orphanedWriteMessage(t));
        return 'orphaned';
    }
    if (isOfflineWriteBlockedError(error)) {
        showError(t('connectivity.write_blocked'));
        return 'blocked';
    }
    showError(fallbackMessage);
    return 'fallback';
}
