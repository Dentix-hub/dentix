// Phase D — the pending-sync count must stay accurate across the whole
// queue lifecycle (enqueue / fail / confirm / discard / collapse) and
// survive a restart, because the persistent status bar and the badge
// both read it.
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { renderHook, waitFor } from '@testing-library/react';

vi.mock('@/api/capacitorAuth', () => ({
    isCapacitorNative: () => true,
}));

import { useOfflineSyncStatus } from './useOfflineSync';
import {
    getOfflineStore,
    resetOfflineStoreForTests,
    newOutboxId,
} from './offlineDb';
import { resetSyncStatusForTests } from './offlineStatus';
import {
    discardOutboxItem,
    dispatchOfflineQueued,
    dispatchOfflineQueueChanged,
} from './queueable';

function makeItem(overrides = {}) {
    return {
        id: newOutboxId(),
        createdAt: Date.now(),
        method: 'POST',
        url: '/api/v1/patients',
        headers: {},
        body: { name: 'Ahmed' },
        bodyKind: 'json',
        label: 'إنشاء مريض',
        entityKind: 'patient',
        entityId: null,
        status: 'pending',
        retryCount: 0,
        lastError: null,
        failedAt: null,
        needsReview: false,
        conflictKind: null,
        conflictAt: null,
        serverVersion: null,
        ...overrides,
    };
}

describe('useOfflineSyncStatus — count accuracy across the queue lifecycle', () => {
    let store;

    beforeEach(async () => {
        vi.clearAllMocks();
        resetOfflineStoreForTests();
        resetSyncStatusForTests();
        store = await getOfflineStore();
    });

    it('starts at zero, counts a queued item, and drops it when confirmed', async () => {
        const { result } = renderHook(() => useOfflineSyncStatus());
        await waitFor(() => expect(result.current.pending).toBe(0));

        const item = await store.enqueueOutbox(makeItem());
        dispatchOfflineQueued(item);
        await waitFor(() => expect(result.current.pending).toBe(1));
        expect(result.current.failed).toBe(0);

        // Confirm = the flush drops the item after a 2xx.
        await store.removeOutbox(item.id);
        dispatchOfflineQueueChanged(item, 'confirmed');
        await waitFor(() => expect(result.current.pending).toBe(0));
    });

    it('counts failed items separately from pending ones', async () => {
        const { result } = renderHook(() => useOfflineSyncStatus());
        await waitFor(() => expect(result.current.pending).toBe(0));

        const failed = await store.enqueueOutbox(makeItem({ status: 'failed', lastError: '409' }));
        dispatchOfflineQueueChanged(failed, 'failed');
        await waitFor(() => expect(result.current.failed).toBe(1));
        expect(result.current.pending).toBe(0);

        const pending = await store.enqueueOutbox(makeItem());
        dispatchOfflineQueued(pending);
        await waitFor(() => {
            expect(result.current.pending).toBe(1);
            expect(result.current.failed).toBe(1);
        });
    });

    it('a user discard drops the count (with the mirror revert)', async () => {
        const { result } = renderHook(() => useOfflineSyncStatus());
        const item = await store.enqueueOutbox(makeItem());
        dispatchOfflineQueued(item);
        await waitFor(() => expect(result.current.pending).toBe(1));

        await discardOutboxItem(store, item.id);
        await waitFor(() => expect(result.current.pending).toBe(0));
        expect(await store.countOutbox()).toBe(0);
    });

    it('counts survive a restart (remount re-reads the durable outbox)', async () => {
        const first = renderHook(() => useOfflineSyncStatus());
        await waitFor(() => expect(first.result.current.pending).toBe(0));

        const item = await store.enqueueOutbox(makeItem());
        dispatchOfflineQueued(item);
        await waitFor(() => expect(first.result.current.pending).toBe(1));
        first.unmount();

        // "Restart": a fresh hook instance reads the same stored outbox.
        const second = renderHook(() => useOfflineSyncStatus());
        await waitFor(() => expect(second.result.current.pending).toBe(1));
        expect(second.result.current.failed).toBe(0);
        expect(item.id).toBeTruthy();
    });
});
