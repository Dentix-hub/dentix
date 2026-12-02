import { describe, expect, it, vi } from 'vitest';

// NO capacitorAuth mock here: in jsdom isCapacitorNative() is false, i.e.
// this file exercises the plain-web path. The web never queues, so the
// engine must never flush there — even if a store somehow held items.
import { createOfflineStore, MemoryOfflineBackend, newOutboxId } from './offlineDb';
import { flushOutbox } from './syncEngine';

describe('flushOutbox on the plain web', () => {
    it('skips flushing entirely (web mode never queues, nothing to replay)', async () => {
        const store = await createOfflineStore({ backend: new MemoryOfflineBackend() });
        await store.enqueueOutbox({
            id: newOutboxId(),
            createdAt: Date.now(),
            method: 'POST',
            url: '/api/v1/appointments',
            headers: {},
            body: { patient_id: 1 },
            bodyKind: 'json',
            label: 'حجز موعد جديد',
            entityKind: 'appointment',
            entityId: null,
            status: 'pending',
            retryCount: 0,
            lastError: null,
            failedAt: null,
        });
        const api = { request: vi.fn() };
        const result = await flushOutbox({ api, store });
        expect(result.skipped).toBe('not-native');
        expect(api.request).not.toHaveBeenCalled();
        expect(await store.countOutbox()).toBe(1);
    });
});
