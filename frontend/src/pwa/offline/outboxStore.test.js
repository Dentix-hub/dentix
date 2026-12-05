import { describe, expect, it } from 'vitest';
import {
    createOfflineStore,
    MemoryOfflineBackend,
    newOutboxId,
} from './offlineDb';

function makeItem(overrides = {}) {
    return {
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
        ...overrides,
    };
}

describe('outbox store (memory backend)', () => {
    it('enqueues and lists items in FIFO order', async () => {
        const store = await createOfflineStore({ backend: new MemoryOfflineBackend() });
        await store.enqueueOutbox(makeItem({ createdAt: 3000, label: 'third' }));
        await store.enqueueOutbox(makeItem({ createdAt: 1000, label: 'first' }));
        await store.enqueueOutbox(makeItem({ createdAt: 2000, label: 'second' }));
        const items = await store.listOutbox();
        expect(items.map((i) => i.label)).toEqual(['first', 'second', 'third']);
        expect(await store.countOutbox()).toBe(3);
    });

    it('persists across a fresh store open over the same backend (simulated restart)', async () => {
        // jsdom ships no IndexedDB and no fake-indexeddb is installed, so
        // the restart is simulated at the store-API level: a second store
        // instance over the same durable backend sees the same items.
        // Real restart persistence (IndexedDB in the Android WebView app
        // data) is a platform guarantee, not something jsdom can exercise.
        const backend = new MemoryOfflineBackend();
        const storeA = await createOfflineStore({ backend });
        const item = makeItem({ label: 'survives-restart' });
        await storeA.enqueueOutbox(item);

        const storeB = await createOfflineStore({ backend });
        const items = await storeB.listOutbox();
        expect(items).toHaveLength(1);
        expect(items[0].id).toBe(item.id);
        expect(items[0].label).toBe('survives-restart');

        // Removing is the only way an item leaves the outbox.
        await storeB.removeOutbox(item.id);
        expect(await storeB.countOutbox()).toBe(0);
    });

    it('updates status fields without touching the recorded request', async () => {
        const store = await createOfflineStore({ backend: new MemoryOfflineBackend() });
        const item = makeItem();
        await store.enqueueOutbox(item);
        const updated = await store.updateOutbox(item.id, {
            status: 'failed',
            lastError: 'HTTP 409',
            retryCount: 1,
            failedAt: 5555,
        });
        expect(updated.status).toBe('failed');
        expect(updated.lastError).toBe('HTTP 409');
        expect(updated.body).toEqual({ patient_id: 1 });
        expect(updated.url).toBe('/api/v1/appointments');
        expect(await store.updateOutbox('no-such-id', { status: 'failed' })).toBeNull();
    });

    it('falls back to the memory backend when IndexedDB is unavailable (jsdom)', async () => {
        expect(typeof indexedDB).toBe('undefined');
        let fallbackError = null;
        const store = await createOfflineStore({ onFallback: (error) => { fallbackError = error; } });
        expect(store.backendName).toBe('memory');
        expect(fallbackError).toBeInstanceOf(Error);
        // The fallback store still works: queueing degrades, it does not crash.
        await store.enqueueOutbox(makeItem());
        expect(await store.countOutbox()).toBe(1);
    });

    it('stores and retrieves cached reads', async () => {
        const store = await createOfflineStore({ backend: new MemoryOfflineBackend() });
        expect(await store.getReadCache('patients-list')).toBeNull();
        await store.putReadCache({ key: 'patients-list', url: '/api/v1/patients', data: [{ id: 1 }], cachedAt: 1234 });
        const entry = await store.getReadCache('patients-list');
        expect(entry.data).toEqual([{ id: 1 }]);
        expect(entry.cachedAt).toBe(1234);
        await store.clearReadCache();
        expect(await store.getReadCache('patients-list')).toBeNull();
    });
});
