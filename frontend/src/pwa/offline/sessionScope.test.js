// PR #391 C1 — offline data is scoped to (tenant_id, user_id).
import { beforeEach, describe, expect, it } from 'vitest';
import { createOfflineStore, MemoryOfflineBackend, MIRROR_PATIENTS_STORE } from './offlineDb';
import { mirrorGetResponse } from './mirror';
import {
    getOfflineIdentity,
    setOfflineIdentity,
    clearOfflineIdentity,
    resetOfflineIdentityForTests,
    checkOutboxItemIdentity,
    wipeOfflineData,
    rotateOfflineIdentityIfChanged,
} from './sessionScope';

function makeItem(overrides = {}) {
    return {
        id: 'q-1',
        createdAt: 1000,
        method: 'POST',
        url: '/api/v1/patients',
        headers: {},
        body: { name: 'Ahmed' },
        bodyKind: 'json',
        status: 'pending',
        ...overrides,
    };
}

describe('sessionScope — identity recording', () => {
    beforeEach(() => {
        resetOfflineIdentityForTests();
        window.localStorage.clear();
    });

    it('returns null before any identity is recorded', () => {
        expect(getOfflineIdentity()).toBeNull();
    });

    it('round-trips tenant + user through localStorage', () => {
        setOfflineIdentity(7, 2);
        resetOfflineIdentityForTests();
        expect(getOfflineIdentity()).toEqual({ tenantId: 7, userId: 2 });
    });

    it('forgets the identity on clear', () => {
        setOfflineIdentity(7, 2);
        clearOfflineIdentity();
        expect(getOfflineIdentity()).toBeNull();
        expect(window.localStorage.getItem('dentix_offline_identity')).toBeNull();
    });
});

describe('checkOutboxItemIdentity', () => {
    it('matches the same tenant/user (numbers and strings compare equal)', () => {
        expect(checkOutboxItemIdentity(makeItem({ tenantId: 7, userId: 2 }), { tenantId: '7', userId: '2' })).toBe('ok');
    });

    it('mismatches a different tenant', () => {
        expect(checkOutboxItemIdentity(makeItem({ tenantId: 7, userId: 2 }), { tenantId: 8, userId: 2 })).toBe('mismatch');
    });

    it('mismatches a different user in the same tenant', () => {
        expect(checkOutboxItemIdentity(makeItem({ tenantId: 7, userId: 2 }), { tenantId: 7, userId: 3 })).toBe('mismatch');
    });

    it('refuses an unstamped item (fail-closed) instead of adopting it', () => {
        expect(checkOutboxItemIdentity(makeItem({}), { tenantId: 7, userId: 2 })).toBe('mismatch');
    });

    it('refuses everything when no identity is recorded at all', () => {
        expect(checkOutboxItemIdentity(makeItem({ tenantId: 7, userId: 2 }), null)).toBe('mismatch');
        expect(checkOutboxItemIdentity(makeItem({}), null)).toBe('mismatch');
    });

    it('refuses a stamped item when the session has no tenant (super_admin)', () => {
        expect(checkOutboxItemIdentity(makeItem({ tenantId: 7, userId: 2 }), { tenantId: null, userId: 2 })).toBe('mismatch');
    });

    it('refuses a stamped item when the session user is missing', () => {
        expect(checkOutboxItemIdentity(makeItem({ tenantId: 7, userId: 2 }), { tenantId: 7, userId: null })).toBe('mismatch');
    });
});

describe('wipeOfflineData', () => {
    it('clears the outbox, the read cache and every mirror store', async () => {
        const store = await createOfflineStore({ backend: new MemoryOfflineBackend() });
        await store.enqueueOutbox(makeItem());
        await store.putReadCache({ key: 'patients-list', data: [], cachedAt: Date.now() });
        await mirrorGetResponse(store, { method: 'get', url: '/api/v1/patients' }, [{ id: 1, name: 'A' }]);
        expect(await store.countOutbox()).toBe(1);
        expect(await store.getMirror(MIRROR_PATIENTS_STORE, '1')).not.toBeNull();

        expect(await wipeOfflineData(store)).toBe(true);
        expect(await store.countOutbox()).toBe(0);
        expect(await store.getReadCache('patients-list')).toBeNull();
        expect(await store.getMirror(MIRROR_PATIENTS_STORE, '1')).toBeNull();
    });

    it('never throws on a broken store', async () => {
        await expect(wipeOfflineData(null)).resolves.toBe(false);
        const broken = {
            clearOutbox: async () => { throw new Error('boom'); },
            clearReadCache: async () => { throw new Error('boom'); },
            clearMirror: async () => { throw new Error('boom'); },
        };
        await expect(wipeOfflineData(broken)).resolves.toBe(true);
    });
});

describe('rotateOfflineIdentityIfChanged', () => {
    beforeEach(() => {
        resetOfflineIdentityForTests();
        window.localStorage.clear();
    });

    it('records the identity without wiping on first login', async () => {
        const store = await createOfflineStore({ backend: new MemoryOfflineBackend() });
        await store.enqueueOutbox(makeItem());
        expect(await rotateOfflineIdentityIfChanged(store, 7, 2)).toBe(false);
        expect(await store.countOutbox()).toBe(1);
        expect(getOfflineIdentity()).toEqual({ tenantId: 7, userId: 2 });
    });

    it('does not wipe when the same user signs in again', async () => {
        const store = await createOfflineStore({ backend: new MemoryOfflineBackend() });
        setOfflineIdentity(7, 2);
        await store.enqueueOutbox(makeItem());
        expect(await rotateOfflineIdentityIfChanged(store, 7, 2)).toBe(false);
        expect(await store.countOutbox()).toBe(1);
    });

    it('wipes ALL offline data when a different user/tenant signs in', async () => {
        const store = await createOfflineStore({ backend: new MemoryOfflineBackend() });
        setOfflineIdentity(7, 2);
        await store.enqueueOutbox(makeItem());
        await store.putReadCache({ key: 'patients-list', data: [], cachedAt: Date.now() });
        expect(await rotateOfflineIdentityIfChanged(store, 8, 2)).toBe(true);
        expect(await store.countOutbox()).toBe(0);
        expect(await store.getReadCache('patients-list')).toBeNull();
        expect(getOfflineIdentity()).toEqual({ tenantId: 8, userId: 2 });
    });
});
