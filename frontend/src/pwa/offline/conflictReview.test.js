import { beforeEach, describe, expect, it, vi } from 'vitest';

// The conflict helpers are Capacitor-only in production; force native
// mode on for these tests (jsdom is a plain web context).
vi.mock('../../api/capacitorAuth', () => ({
    isCapacitorNative: () => true,
}));

import { createOfflineStore, MemoryOfflineBackend, newOutboxId, MIRROR_PATIENTS_STORE } from './offlineDb';
import { buildOutboxItem } from './queueable';
import {
    classifyConflict,
    fetchServerVersion,
    retryConflictedItem,
    keepServerVersion,
    summariseRecord,
} from './conflictReview';
import { mirrorGetResponse, applyQueuedWriteToMirror } from './mirror';

function makeItem(overrides = {}) {
    return {
        id: newOutboxId(),
        createdAt: Date.now(),
        method: 'PUT',
        url: '/api/v1/patients/9',
        headers: {},
        body: { phone: '010' },
        bodyKind: 'json',
        label: 'تعديل بيانات مريض',
        entityKind: 'patient',
        entityId: '9',
        status: 'failed',
        retryCount: 1,
        lastError: 'conflict',
        failedAt: Date.now(),
        needsReview: true,
        conflictKind: 'other',
        conflictAt: Date.now(),
        serverVersion: { id: 9, name: 'Ahmed', phone: '011' },
        ...overrides,
    };
}

describe('classifyConflict', () => {
    it('classifies clinical kinds', () => {
        expect(classifyConflict({ entityKind: 'tooth-status' })).toBe('clinical');
        expect(classifyConflict({ entityKind: 'clinical-finding' })).toBe('clinical');
        expect(classifyConflict({ entityKind: 'care-session' })).toBe('clinical');
        expect(classifyConflict({ entityKind: 'treatment' })).toBe('clinical');
        expect(classifyConflict({ entityKind: 'prescription' })).toBe('clinical');
        expect(classifyConflict({ entityKind: 'clinical-plan' })).toBe('clinical');
    });

    it('classifies financial kinds', () => {
        expect(classifyConflict({ entityKind: 'payment' })).toBe('financial');
        expect(classifyConflict({ entityKind: 'expense' })).toBe('financial');
        expect(classifyConflict({ entityKind: 'salary-payment' })).toBe('financial');
        expect(classifyConflict({ entityKind: 'staff-compensation' })).toBe('financial');
    });

    it('classifies everything else as other', () => {
        expect(classifyConflict({ entityKind: 'patient' })).toBe('other');
        expect(classifyConflict({ entityKind: 'appointment' })).toBe('other');
        expect(classifyConflict({ entityKind: 'unknown' })).toBe('other');
        expect(classifyConflict({})).toBe('other');
        expect(classifyConflict(null)).toBe('other');
    });
});

describe('fetchServerVersion', () => {
    it('fetches the current server record for a PUT/PATCH/DELETE', async () => {
        const api = { request: vi.fn().mockResolvedValue({ status: 200, data: { id: 9, phone: '011' } }) };
        const version = await fetchServerVersion(api, makeItem({ status: 'pending' }));
        expect(version).toEqual({ id: 9, phone: '011' });
        expect(api.request).toHaveBeenCalledWith(expect.objectContaining({ method: 'get', url: '/api/v1/patients/9' }));
    });

    it('never fetches for a POST create (a collection GET is not a record)', async () => {
        const api = { request: vi.fn() };
        const version = await fetchServerVersion(api, makeItem({ method: 'POST', url: '/api/v1/payments' }));
        expect(version).toBeNull();
        expect(api.request).not.toHaveBeenCalled();
    });

    it('returns null when the record is gone (404) or the fetch fails', async () => {
        const error = new Error('Not found');
        error.response = { status: 404, data: {} };
        const api = { request: vi.fn().mockRejectedValue(error) };
        expect(await fetchServerVersion(api, makeItem({}))).toBeNull();
        const networkApi = { request: vi.fn().mockRejectedValue(new Error('Network Error')) };
        expect(await fetchServerVersion(networkApi, makeItem({}))).toBeNull();
    });

    it('returns null for a temp-id URL (the record never reached the server)', async () => {
        const api = { request: vi.fn() };
        const version = await fetchServerVersion(api, makeItem({ url: '/api/v1/patients/offline:q-1' }));
        expect(version).toBeNull();
        expect(api.request).not.toHaveBeenCalled();
    });

    it('returns null for an oversized payload instead of bloating the outbox', async () => {
        const big = { id: 9, blob: 'x'.repeat(60000) };
        const api = { request: vi.fn().mockResolvedValue({ status: 200, data: big }) };
        expect(await fetchServerVersion(api, makeItem({}))).toBeNull();
    });
});

describe('retryConflictedItem', () => {
    let store;

    beforeEach(async () => {
        store = await createOfflineStore({ backend: new MemoryOfflineBackend() });
    });

    it('puts a failed item back to pending with review flags cleared', async () => {
        await store.enqueueOutbox(makeItem({}));
        const [item] = await store.listOutbox();
        expect(await retryConflictedItem(store, item.id)).toBe(true);
        const [retried] = await store.listOutbox();
        expect(retried.status).toBe('pending');
        expect(retried.lastError).toBeNull();
        expect(retried.needsReview).toBe(false);
        expect(retried.serverVersion).toBeNull();
        expect(retried.conflictKind).toBeNull();
        expect(retried.retryCount).toBe(1);
    });

    it('refuses a pending item (nothing to retry)', async () => {
        await store.enqueueOutbox(makeItem({ status: 'pending' }));
        const [item] = await store.listOutbox();
        expect(await retryConflictedItem(store, item.id)).toBe(false);
    });

    it('returns false for an unknown id', async () => {
        expect(await retryConflictedItem(store, 'nope')).toBe(false);
    });
});

describe('keepServerVersion', () => {
    let store;

    beforeEach(async () => {
        store = await createOfflineStore({ backend: new MemoryOfflineBackend() });
    });

    it('discards the local change and writes the server version into the mirror', async () => {
        await mirrorGetResponse(store, { method: 'get', url: '/api/v1/patients' }, [{ id: 9, name: 'Ahmed', phone: '010' }]);
        const item = buildOutboxItem(
            { method: 'put', url: '/api/v1/patients/9', data: { phone: '012' } },
            { id: 'q-keep-1' },
        );
        await store.enqueueOutbox(item);
        await applyQueuedWriteToMirror(store, item);
        // The mirror now shows the pending local edit...
        expect((await store.getMirror(MIRROR_PATIENTS_STORE, '9')).data.phone).toBe('012');
        // ...and the flush flagged it as a conflict with the server version.
        await store.updateOutbox(item.id, {
            status: 'failed',
            needsReview: true,
            conflictKind: 'other',
            serverVersion: { id: 9, name: 'Ahmed', phone: '011' },
        });

        expect(await keepServerVersion(store, item.id)).toBe(true);
        expect(await store.countOutbox()).toBe(0);
        const kept = await store.getMirror(MIRROR_PATIENTS_STORE, '9');
        expect(kept.data).toEqual({ id: 9, name: 'Ahmed', phone: '011' });
        expect(kept.data._pending).toBeUndefined();
    });

    it('returns false when no server version was captured (e.g. a rejected create)', async () => {
        await store.enqueueOutbox(makeItem({ method: 'POST', url: '/api/v1/payments', serverVersion: null }));
        const [item] = await store.listOutbox();
        expect(await keepServerVersion(store, item.id)).toBe(false);
        expect(await store.countOutbox()).toBe(1);
    });
});

describe('summariseRecord', () => {
    it('renders top-level scalar fields and skips bookkeeping fields', () => {
        expect(summariseRecord({ id: 9, name: 'Ahmed', phone: '011', _pending: true, _queueId: 'q-1' })).toEqual([
            { key: 'id', value: '9' },
            { key: 'name', value: 'Ahmed' },
            { key: 'phone', value: '011' },
        ]);
    });

    it('summarises arrays as counts and caps the field count', () => {
        const pairs = summariseRecord({ items: [1, 2, 3], a: 1, b: 2, c: 3, d: 4, e: 5, f: 6, g: 7 }, 3);
        expect(pairs).toEqual([
            { key: 'items', value: '(3 عناصر)' },
            { key: 'a', value: '1' },
            { key: 'b', value: '2' },
        ]);
    });

    it('returns [] for non-objects', () => {
        expect(summariseRecord(null)).toEqual([]);
        expect(summariseRecord('x')).toEqual([]);
        expect(summariseRecord(undefined)).toEqual([]);
    });
});
