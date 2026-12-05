import { describe, expect, it } from 'vitest';

// Smoke test: the barrel must import cleanly (no cycles) and the wiring
// entry points must exist. On the plain web (jsdom) initOfflineSync is a
// no-op — the web never queues, so nothing is registered.
import * as offline from './index';

describe('offline barrel', () => {
    it('exports the queue, engine, cache and UI entry points', () => {
        for (const name of [
            'createOfflineStore',
            'getOfflineStore',
            'classifyWrite',
            'buildOutboxItem',
            'createQueuedResponse',
            'flushOutbox',
            'computeBackoffMs',
            'cacheKeyForGet',
            'storeGetResponse',
            'getCachedRead',
            'initOfflineSync',
            'retrySyncNow',
            'useOfflineSyncStatus',
            'PendingSyncBadge',
            'PendingChip',
            'OfflineStatusBar',
            'OfflineBlockedNotice',
            'OPEN_SYNC_PANEL_EVENT',
            'isQueuedWriteResponse',
            'describeSaveResult',
            'isOrphanedWriteError',
            'isOfflineUnavailable',
            'toastSaveResult',
            'toastSaveError',
        ]) {
            expect(offline[name], name).toBeDefined();
        }
    });

    it('initOfflineSync is a no-op on the plain web', () => {
        expect(() => offline.initOfflineSync({ api: { request: () => { throw new Error('must not be called'); } } })).not.toThrow();
    });
});
