// Phase D — honest save feedback for queued writes.
import { describe, expect, it, vi, beforeEach } from 'vitest';

const mocks = vi.hoisted(() => ({
    native: true,
    connectionState: 'ONLINE',
}));

vi.mock('../../api/capacitorAuth', () => ({
    isCapacitorNative: () => mocks.native,
}));

vi.mock('../connectivity/connectivityStore', () => ({
    CONNECTION_STATES: Object.freeze({
        ONLINE: 'ONLINE',
        DEGRADED: 'DEGRADED',
        OFFLINE: 'OFFLINE',
        RECOVERING: 'RECOVERING',
    }),
    getConnectionState: () => mocks.connectionState,
}));

import {
    isQueuedWriteResponse,
    queuedTempId,
    describeSaveResult,
    isOrphanedWriteError,
    isOfflineWriteBlockedError,
    isOfflineUnavailable,
    orphanedWriteMessage,
    toastSaveResult,
    dismissLoadingToast,
    toastSaveError,
} from './saveFeedback';
import { createOrphanedWriteError } from './queueable';

const t = (key, options) => options?.defaultValue ?? `translated:${key}`;

function queuedResponse(overrides = {}) {
    return {
        data: {
            _offlineQueued: true,
            queueId: 'q1',
            label: 'إنشاء مريض',
            tempId: 'offline:q1',
            collapsed: false,
            ...overrides,
        },
        status: 202,
    };
}

function liveResponse(data = { id: 42, name: 'Ahmed' }) {
    return { data, status: 200 };
}

describe('saveFeedback — queued-write detection', () => {
    it('detects the axios queued pseudo-response', () => {
        expect(isQueuedWriteResponse(queuedResponse())).toBe(true);
        expect(isQueuedWriteResponse(liveResponse())).toBe(false);
        expect(isQueuedWriteResponse(null)).toBe(false);
        expect(isQueuedWriteResponse({})).toBe(false);
    });

    it('detects an already-unwrapped queued body', () => {
        expect(isQueuedWriteResponse({ _offlineQueued: true, tempId: 'offline:q9' })).toBe(true);
        expect(isQueuedWriteResponse({ id: 7 })).toBe(false);
    });

    it('returns the temp id for a queued create and null otherwise', () => {
        expect(queuedTempId(queuedResponse())).toBe('offline:q1');
        expect(queuedTempId(queuedResponse({ tempId: null }))).toBeNull();
        expect(queuedTempId(liveResponse())).toBeNull();
        expect(queuedTempId(null)).toBeNull();
    });

    it('describeSaveResult reports queued + tempId + collapsed', () => {
        expect(describeSaveResult(queuedResponse())).toEqual({
            queued: true,
            tempId: 'offline:q1',
            collapsed: false,
        });
        expect(describeSaveResult(queuedResponse({ collapsed: true }))).toMatchObject({
            queued: true,
            collapsed: true,
        });
        expect(describeSaveResult(liveResponse())).toEqual({
            queued: false,
            tempId: null,
            collapsed: false,
        });
    });
});

describe('saveFeedback — orphaned / blocked errors', () => {
    it('recognises OFFLINE_ORPHANED_WRITE by code and by flag', () => {
        expect(isOrphanedWriteError(createOrphanedWriteError('q1'))).toBe(true);
        expect(isOrphanedWriteError({ code: 'OFFLINE_ORPHANED_WRITE' })).toBe(true);
        expect(isOrphanedWriteError({ isOfflineOrphanedWrite: true })).toBe(true);
        expect(isOrphanedWriteError(new Error('boom'))).toBe(false);
        expect(isOrphanedWriteError(null)).toBe(false);
    });

    it('recognises OFFLINE_WRITE_BLOCKED', () => {
        expect(isOfflineWriteBlockedError({ code: 'OFFLINE_WRITE_BLOCKED' })).toBe(true);
        expect(isOfflineWriteBlockedError({ code: 'OFFLINE_ORPHANED_WRITE' })).toBe(false);
    });

    it('orphanedWriteMessage is plain language, not the raw code', () => {
        const message = orphanedWriteMessage(t);
        expect(message).not.toContain('OFFLINE_ORPHANED_WRITE');
        expect(message.length).toBeGreaterThan(10);
    });
});

describe('saveFeedback — isOfflineUnavailable', () => {
    beforeEach(() => {
        mocks.native = true;
        mocks.connectionState = 'ONLINE';
    });

    it.each([
        ['OFFLINE', true],
        ['DEGRADED', true],
        ['ONLINE', false],
        ['RECOVERING', false],
    ])('native + %s → %s', (state, expected) => {
        mocks.connectionState = state;
        expect(isOfflineUnavailable()).toBe(expected);
    });

    it('is false on the plain web even while offline', () => {
        mocks.native = false;
        mocks.connectionState = 'OFFLINE';
        expect(isOfflineUnavailable()).toBe(false);
    });
});

describe('saveFeedback — toasts', () => {
    let toast;

    beforeEach(() => {
        toast = { success: vi.fn(), error: vi.fn(), dismiss: vi.fn() };
    });

    it('toastSaveResult skips the success toast for a queued write (the banner already announced it)', () => {
        const result = toastSaveResult(toast, t, queuedResponse(), 'Saved!');
        expect(result).toEqual({ queued: true, tempId: 'offline:q1', collapsed: false });
        expect(toast.success).not.toHaveBeenCalled();
    });

    it('toastSaveResult shows the success toast for a live write', () => {
        const result = toastSaveResult(toast, t, liveResponse(), 'Saved!');
        expect(result.queued).toBe(false);
        expect(toast.success).toHaveBeenCalledWith('Saved!');
    });

    it('dismissLoadingToast dismisses by id and tolerates a toast without dismiss', () => {
        dismissLoadingToast(toast, 'toast-1');
        expect(toast.dismiss).toHaveBeenCalledWith('toast-1');
        expect(() => dismissLoadingToast({ success: vi.fn() }, 'toast-1')).not.toThrow();
        expect(() => dismissLoadingToast(toast, null)).not.toThrow();
    });

    it('toastSaveError surfaces an orphaned write in plain language', () => {
        const branch = toastSaveError(toast, t, createOrphanedWriteError('q1'), 'fallback');
        expect(branch).toBe('orphaned');
        expect(toast.error).toHaveBeenCalledTimes(1);
        expect(toast.error.mock.calls[0][0]).not.toContain('OFFLINE_ORPHANED_WRITE');
    });

    it('toastSaveError surfaces an offline-blocked write with the write-blocked message', () => {
        const branch = toastSaveError(toast, t, { code: 'OFFLINE_WRITE_BLOCKED' }, 'fallback');
        expect(branch).toBe('blocked');
        expect(toast.error).toHaveBeenCalledWith('translated:connectivity.write_blocked');
    });

    it('toastSaveError falls back to the caller message for ordinary errors', () => {
        const branch = toastSaveError(toast, t, new Error('boom'), 'Something failed', { id: 'toast-1' });
        expect(branch).toBe('fallback');
        expect(toast.error).toHaveBeenCalledWith('Something failed', { id: 'toast-1' });
    });
});
