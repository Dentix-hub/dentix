import { beforeEach, describe, expect, it, vi } from 'vitest';

// Capacitor-mode offline queueing (companion to apiClient.offline.test.js,
// which covers web mode). Separate file because the Capacitor mock below
// is file-scoped: isNativePlatform() must be true for the whole module
// graph (apiClient reads it at request time via capacitorAuth).
//
// NOTE on patch Hunk H test 2: the patch draft asserted logout rejects
// with OFFLINE_WRITE_BLOCKED, but that contradicts the code — logout is in
// OFFLINE_EXEMPT_PATHS and isAuthExempt() covers all /api/v1/auth/*, so
// auth endpoints bypass the guard entirely (they attempt transport live
// and are never queued). The test below asserts the CORRECT behaviour:
// auth endpoints are never queued and never produce OFFLINE_WRITE_BLOCKED.

const mocks = vi.hoisted(() => ({
    prefStore: new Map(),
}));

vi.mock('@capacitor/core', () => ({
    Capacitor: { isNativePlatform: () => true },
}));

vi.mock('@capacitor/preferences', () => ({
    Preferences: {
        get: vi.fn(async ({ key }) => ({
            value: mocks.prefStore.has(key) ? mocks.prefStore.get(key) : null,
        })),
        set: vi.fn(async ({ key, value }) => {
            mocks.prefStore.set(key, value);
        }),
        remove: vi.fn(async ({ key }) => {
            mocks.prefStore.delete(key);
        }),
    },
}));

import { CONNECTION_STATES, useConnectivityStore } from '../pwa/connectivity/connectivityStore';
import { resetOfflineStoreForTests, getOfflineStore } from '../pwa/offline/offlineDb';
import { api } from './apiClient';

describe('offline queueing in Capacitor mode', () => {
    beforeEach(() => {
        useConnectivityStore.getState().resetForTests();
        resetOfflineStoreForTests();
        mocks.prefStore.clear();
        window.localStorage.clear();
    });

    it('queues a POST while OFFLINE and resolves with _offlineQueued: true', async () => {
        useConnectivityStore.getState().setState(CONNECTION_STATES.OFFLINE);

        const response = await api.post('/api/v1/payments', { amount: 100 });

        expect(response.status).toBe(202);
        expect(response.data._offlineQueued).toBe(true);
        expect(response.data.queueId).toBeTruthy();

        const store = await getOfflineStore();
        const items = await store.listOutbox();
        expect(items).toHaveLength(1);
        expect(items[0].method).toBe('POST');
        expect(items[0].url).toBe('/api/v1/payments');
        expect(items[0].body).toEqual({ amount: 100 });
        expect(items[0].status).toBe('pending');
    });

    it('never queues auth endpoints while offline (they bypass the guard live)', async () => {
        useConnectivityStore.getState().setState(CONNECTION_STATES.OFFLINE);

        let logoutError = null;
        try {
            await api.post('/api/v1/auth/logout', null);
        } catch (error) {
            logoutError = error;
        }
        // Exempt: not queued, and not an OFFLINE_WRITE_BLOCKED rejection —
        // it attempts transport (fails at transport in jsdom).
        expect(logoutError?.isOfflineWriteBlock ?? false).toBe(false);

        const store = await getOfflineStore();
        expect(await store.listOutbox()).toHaveLength(0);
    });

    it('still rejects file uploads while offline', async () => {
        useConnectivityStore.getState().setState(CONNECTION_STATES.OFFLINE);

        const form = new FormData();
        form.append('file', new File(['x'], 'x.png', { type: 'image/png' }));

        await expect(api.post('/api/v1/upload', form)).rejects.toMatchObject({
            isOfflineWriteBlock: true,
            code: 'OFFLINE_WRITE_BLOCKED',
        });

        const store = await getOfflineStore();
        expect(await store.listOutbox()).toHaveLength(0);
    });

    it('queues while DEGRADED in Capacitor mode', async () => {
        useConnectivityStore.getState().setState(CONNECTION_STATES.DEGRADED);

        const response = await api.post('/api/v1/appointments', { patient_id: 1 });
        expect(response.data._offlineQueued).toBe(true);

        const store = await getOfflineStore();
        expect(await store.listOutbox()).toHaveLength(1);
    });

    it('a replayed request (_offlineReplay: true) is never re-queued', async () => {
        useConnectivityStore.getState().setState(CONNECTION_STATES.OFFLINE);

        let error = null;
        try {
            await api.post('/api/v1/payments', { amount: 5 }, { _offlineReplay: true });
        } catch (err) {
            error = err;
        }
        // Proceeds to transport (fails there in jsdom) — not a queue, not a block.
        expect(error).toBeInstanceOf(Error);
        expect(error?.isOfflineWriteBlock ?? false).toBe(false);
        expect(error?.response?.data?._offlineQueued ?? false).toBe(false);

        const store = await getOfflineStore();
        expect(await store.listOutbox()).toHaveLength(0);
    });

    it('queues multiple writes in order', async () => {
        useConnectivityStore.getState().setState(CONNECTION_STATES.OFFLINE);

        await api.post('/api/v1/patients', { name: 'A' });
        await api.put('/api/v1/appointments/1', { status: 'completed' });

        const store = await getOfflineStore();
        const items = await store.listOutbox();
        expect(items).toHaveLength(2);
        expect(items[0].method).toBe('POST');
        expect(items[1].method).toBe('PUT');
        expect(items[0].createdAt).toBeLessThanOrEqual(items[1].createdAt);
    });
});

describe('offline queueing in Capacitor mode — Phase B full write queue', () => {
    beforeEach(() => {
        useConnectivityStore.getState().resetForTests();
        resetOfflineStoreForTests();
        mocks.prefStore.clear();
        window.localStorage.clear();
        useConnectivityStore.getState().setState(CONNECTION_STATES.OFFLINE);
    });

    it('queues newly covered mutations: inventory create, treatment create, lab order create', async () => {
        await api.post('/api/v1/inventory/materials', { name: 'Composite' });
        await api.post('/api/v1/treatments', { patient_id: 1, name: 'Filling' });
        await api.post('/api/v1/lab-orders', { patient_id: 1, laboratory_id: 2 });

        const store = await getOfflineStore();
        const items = await store.listOutbox();
        expect(items).toHaveLength(3);
        expect(items.map((i) => i.label)).not.toContain('عملية غير معروفة');
        expect(items.every((i) => i.entityKind)).toBe(true);
    });

    it('rejects a salary payment while offline (non-idempotent-financial, never queued)', async () => {
        // PR #391 H4 follow-up: POST /api/v1/accounting/salaries has
        // NO backend @idempotent protection (verified 2026-12-03 — only
        // POST /api/v1/payments does), so a lost 2xx on replay would
        // double-pay the salary. It must happen live, never queued.
        // Params preservation for queueable writes is covered by the
        // serialiseParams tests in queueable.test.js.
        await expect(api.post('/api/v1/accounting/salaries', null, {
            params: { user_id: 2, month: '2026-12', amount: 5000, is_partial: false },
        })).rejects.toMatchObject({
            isOfflineWriteBlock: true,
            code: 'OFFLINE_WRITE_BLOCKED',
        });

        const store = await getOfflineStore();
        expect(await store.listOutbox()).toHaveLength(0);
    });

    it.each([
        ['AI query', '/api/v1/ai/query', { message: 'hi' }],
        ['backup restore', '/api/v1/settings/backup/restore', { file: 'x' }],
        ['push registration', '/api/v1/users/me/fcm-token', { token: 'abc' }],
    ])('rejects %s while offline (deny-listed, never queued)', async (_name, url, body) => {
        await expect(api.post(url, body)).rejects.toMatchObject({
            isOfflineWriteBlock: true,
            code: 'OFFLINE_WRITE_BLOCKED',
        });

        const store = await getOfflineStore();
        expect(await store.listOutbox()).toHaveLength(0);
    });

    it('queued response carries tempId and the pending record appears in the mirror', async () => {
        const { MIRROR_PATIENTS_STORE } = await import('../pwa/offline/offlineDb');

        const response = await api.post('/api/v1/patients', { name: 'Ahmed' });
        expect(response.data.tempId).toBe(`offline:${response.data.queueId}`);

        const store = await getOfflineStore();
        const patients = await store.listMirror(MIRROR_PATIENTS_STORE);
        expect(patients).toHaveLength(1);
        expect(patients[0].key).toBe(response.data.tempId);
        expect(patients[0].data.name).toBe('Ahmed');
        expect(patients[0].data._pending).toBe(true);
    });

    it('merges an update into a still-queued create (single outbox item, merged body)', async () => {
        const created = await api.post('/api/v1/patients', { name: 'Ahmed' });
        const tempId = created.data.tempId;

        const updated = await api.put(`/api/v1/patients/${tempId}`, { phone: '0100' });
        expect(updated.data._offlineQueued).toBe(true);
        expect(updated.data.queueId).toBe(created.data.queueId);

        const store = await getOfflineStore();
        const items = await store.listOutbox();
        expect(items).toHaveLength(1);
        expect(items[0].body).toEqual({ name: 'Ahmed', phone: '0100' });
    });

    it('collapses a delete of a still-queued create (nothing is ever sent)', async () => {
        const { MIRROR_PATIENTS_STORE } = await import('../pwa/offline/offlineDb');

        const created = await api.post('/api/v1/patients', { name: 'Ahmed' });
        const tempId = created.data.tempId;

        const deleted = await api.delete(`/api/v1/patients/${tempId}`);
        expect(deleted.data.collapsed).toBe(true);

        const store = await getOfflineStore();
        expect(await store.listOutbox()).toHaveLength(0);
        expect(await store.listMirror(MIRROR_PATIENTS_STORE)).toHaveLength(0);
    });

    it('rejects a write depending on a temp id that was never queued (orphaned, never sent)', async () => {
        await expect(
            api.post('/api/v1/payments', { patient_id: 'offline:q-never-queued', amount: 100 }),
        ).rejects.toMatchObject({ code: 'OFFLINE_ORPHANED_WRITE', isOfflineOrphanedWrite: true });

        const store = await getOfflineStore();
        expect(await store.listOutbox()).toHaveLength(0);
    });
});
