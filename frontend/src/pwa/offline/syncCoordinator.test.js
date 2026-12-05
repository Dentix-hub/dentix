import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

// Phase C — the full sync cycle: flush-then-pull, one state machine,
// one in-flight cycle. Capacitor native mode is forced on (jsdom is a
// plain web context).
const mocks = vi.hoisted(() => ({
    native: true,
    sessionHint: true,
    getPatients: vi.fn().mockResolvedValue({ data: [] }),
    getPatientDirectory: vi.fn().mockResolvedValue({ data: [] }),
    getPatientTreatments: vi.fn().mockResolvedValue({ data: [] }),
    getPatientTeeth: vi.fn().mockResolvedValue({ data: [] }),
    getPatientClinicalWorkspace: vi.fn().mockResolvedValue({ data: {} }),
    getPatientClinicalWorkItems: vi.fn().mockResolvedValue({ data: [] }),
    getPatientCareSessions: vi.fn().mockResolvedValue({ data: [] }),
    getPatientClinicalPlans: vi.fn().mockResolvedValue({ data: [] }),
    getPrescriptions: vi.fn().mockResolvedValue({ data: [] }),
    getPatientPayments: vi.fn().mockResolvedValue({ data: [] }),
    getAppointments: vi.fn().mockResolvedValue({ data: [] }),
    getReceptionNextVisitRequests: vi.fn().mockResolvedValue({ data: [] }),
    getDashboardStats: vi.fn().mockResolvedValue({ data: {} }),
    getPayments: vi.fn().mockResolvedValue({ data: [] }),
    getExpenses: vi.fn().mockResolvedValue({ data: [] }),
    getMaterials: vi.fn().mockResolvedValue({ data: [] }),
    getStockSummary: vi.fn().mockResolvedValue({ data: [] }),
    getCategories: vi.fn().mockResolvedValue({ data: [] }),
    getWarehouses: vi.fn().mockResolvedValue({ data: [] }),
    getLabOrders: vi.fn().mockResolvedValue({ data: [] }),
    getLaboratories: vi.fn().mockResolvedValue({ data: [] }),
    getPatientLabOrders: vi.fn().mockResolvedValue({ data: [] }),
}));

vi.mock('../../api/capacitorAuth', () => ({
    isCapacitorNative: () => mocks.native,
}));

vi.mock('../../api/authSession', () => ({
    hasSessionCookieHint: () => mocks.sessionHint,
}));

vi.mock('../../api/patients', () => ({
    getPatients: mocks.getPatients,
    getPatientDirectory: mocks.getPatientDirectory,
    getPatientTeeth: mocks.getPatientTeeth,
    getPatientClinicalWorkspace: mocks.getPatientClinicalWorkspace,
    getPatientClinicalWorkItems: mocks.getPatientClinicalWorkItems,
    getPatientCareSessions: mocks.getPatientCareSessions,
    getPatientClinicalPlans: mocks.getPatientClinicalPlans,
    getPrescriptions: mocks.getPrescriptions,
    getPatientPayments: mocks.getPatientPayments,
}));

vi.mock('../../api/treatments', () => ({
    getPatientTreatments: mocks.getPatientTreatments,
}));

vi.mock('../../api/appointments', () => ({
    getAppointments: mocks.getAppointments,
    getReceptionNextVisitRequests: mocks.getReceptionNextVisitRequests,
}));

vi.mock('../../api/billing', () => ({
    getDashboardStats: mocks.getDashboardStats,
    getPayments: mocks.getPayments,
    getExpenses: mocks.getExpenses,
}));

vi.mock('../../api/inventory', () => ({
    getMaterials: mocks.getMaterials,
    getStockSummary: mocks.getStockSummary,
    getCategories: mocks.getCategories,
    getWarehouses: mocks.getWarehouses,
}));

vi.mock('../../api/labs', () => ({
    getLabOrders: mocks.getLabOrders,
    getLaboratories: mocks.getLaboratories,
    getPatientLabOrders: mocks.getPatientLabOrders,
}));

import { CONNECTION_STATES, useConnectivityStore } from '../connectivity/connectivityStore';
import {
    getOfflineStore,
    resetOfflineStoreForTests,
    newOutboxId,
    MIRROR_META_STORE,
    MIRROR_PATIENTS_STORE,
} from './offlineDb';
import { buildOutboxItem } from './queueable';
import { mirrorGetResponse, applyQueuedWriteToMirror } from './mirror';
import { getSyncStatus, restoreSyncStatus, resetSyncStatusForTests } from './offlineStatus';
import {
    runFullSync,
    resumeSyncAfterRefresh,
    isSyncBlockedByAuth,
    resetSyncCoordinatorForTests,
} from './syncCoordinator';
import { SYNC_META_KEY } from './offlineStatus';
import { AUTH_REFRESHED_EVENT } from './queueable';
import { initOfflineSync, retrySyncNow } from './useOfflineSync';
import { resetWarmReadCacheForTests } from './warmReadCache';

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
        // C1 fail-closed identity gate: fixtures are stamped with the
        // session identity recorded in the beforeEach below, as
        // buildOutboxItem does in production.
        tenantId: 7,
        userId: 2,
        ...overrides,
    };
}

function httpError(status, detail) {
    const error = new Error(`Request failed with status code ${status}`);
    error.response = { status, data: { detail } };
    return error;
}

describe('runFullSync — flush-then-pull cycle', () => {
    let store;
    let api;
    let patientsData;
    let stopSync = null;

    beforeEach(async () => {
        vi.clearAllMocks();
        mocks.native = true;
        mocks.sessionHint = true;
        // C1 fail-closed identity gate: the flush refuses items whose
        // stamp does not match the recorded session identity, so
        // record tenant 7 / user 2 (the makeItem stamp) first.
        const { resetOfflineIdentityForTests, setOfflineIdentity } = await import('./sessionScope');
        resetOfflineIdentityForTests();
        window.localStorage.clear();
        setOfflineIdentity(7, 2);
        resetOfflineStoreForTests();
        resetSyncStatusForTests();
        resetSyncCoordinatorForTests();
        resetWarmReadCacheForTests();
        useConnectivityStore.getState().resetForTests();
        useConnectivityStore.getState().setState(CONNECTION_STATES.ONLINE);
        // The singleton store is the one retrySyncNow / initOfflineSync
        // use, so the tests share it with the wiring under test.
        store = await getOfflineStore();
        api = { request: vi.fn() };
        patientsData = [];
        // The mocked patients list simulates the apiClient response
        // interceptor's write-through into the mirror (the real
        // write-through lives in apiClient, which these mocks bypass).
        mocks.getPatients.mockImplementation(async () => {
            await mirrorGetResponse(store, { method: 'get', url: '/api/v1/patients' }, patientsData);
            return { data: patientsData };
        });
    });

    afterEach(() => {
        stopSync?.();
        stopSync = null;
        resetSyncCoordinatorForTests();
    });

    it('flushes the outbox BEFORE pulling fresh server data', async () => {
        const order = [];
        api.request.mockImplementation(async (config) => {
            order.push(`flush:${config.method}:${config.url}`);
            return { status: 200, data: { id: 5 } };
        });
        mocks.getPatients.mockImplementation(async () => {
            order.push('pull:patients');
            return { data: [] };
        });
        mocks.getAppointments.mockImplementation(async () => {
            order.push('pull:appointments');
            return { data: [] };
        });
        await store.enqueueOutbox(makeItem({ url: '/api/v1/appointments', label: 'appt' }));

        await runFullSync({ api, store });

        const flushIndex = order.findIndex((entry) => entry.startsWith('flush:'));
        const pullIndex = order.findIndex((entry) => entry.startsWith('pull:'));
        expect(flushIndex).toBeGreaterThanOrEqual(0);
        expect(pullIndex).toBeGreaterThan(flushIndex);
    });

    it('still pulls fresh data when the outbox is empty', async () => {
        const result = await runFullSync({ api, store });
        expect(result).toMatchObject({ attempted: 0, confirmed: 0, failed: 0 });
        expect(mocks.getPatients).toHaveBeenCalledTimes(1);
        expect(getSyncStatus().syncState).toBe('done');
    });

    it('merges the pull into the mirror (list upserts)', async () => {
        patientsData = [{ id: 1, name: 'Ahmed' }];
        await runFullSync({ api, store });
        const record = await store.getMirror(MIRROR_PATIENTS_STORE, '1');
        expect(record?.data).toEqual({ id: 1, name: 'Ahmed' });
    });

    it('pull never resurrects a record the user deleted offline (tombstone respected)', async () => {
        // Seed the mirror with patient 7, then queue + apply its delete.
        await mirrorGetResponse(store, { method: 'get', url: '/api/v1/patients' }, [{ id: 7, name: 'Salwa' }]);
        expect((await store.getMirror(MIRROR_PATIENTS_STORE, '7')).data.name).toBe('Salwa');
        const item = buildOutboxItem({ method: 'delete', url: '/api/v1/patients/7' }, { id: 'q-del-7' });
        await store.enqueueOutbox(item);
        await applyQueuedWriteToMirror(store, item);
        expect(await store.getMirror(MIRROR_PATIENTS_STORE, '7')).toBeNull();
        // The server rejects the delete (409) — the item stays FAILED
        // and the tombstone stays, so the pull must NOT bring patient 7
        // back even though the server list still contains her.
        patientsData = [{ id: 7, name: 'Salwa' }, { id: 8, name: 'Omar' }];
        api.request.mockImplementation(async (config) => {
            if (config.method === 'get') throw httpError(404, 'gone');
            if (config.url === '/api/v1/patients/7') throw httpError(409, 'patient has appointments');
            return { status: 200, data: {} };
        });

        const result = await runFullSync({ api, store });

        expect(result.failed).toBe(1);
        expect(result.pulled.succeeded).toBeGreaterThan(0);
        expect(await store.getMirror(MIRROR_PATIENTS_STORE, '7')).toBeNull();
        expect((await store.getMirror(MIRROR_PATIENTS_STORE, '8')).data.name).toBe('Omar');
    });

    it('reports per-collection pull status, and a failed collection does not fail the cycle', async () => {
        mocks.getExpenses.mockRejectedValueOnce(new Error('down'));
        const result = await runFullSync({ api, store });
        expect(result.pulled.failed).toBe(1);
        expect(result.pulled.succeeded).toBeGreaterThan(0);
        const pull = getSyncStatus().pull;
        expect(pull.patients).toMatchObject({ status: 'done', label: 'المرضى' });
        expect(pull.expenses.status).toBe('failed');
        expect(getSyncStatus().syncState).toBe('done');
    });

    it('pulls again on an immediate second cycle (force bypasses the 5-minute warm throttle)', async () => {
        await runFullSync({ api, store });
        const callsAfterFirst = mocks.getPatients.mock.calls.length;
        await runFullSync({ api, store });
        expect(mocks.getPatients.mock.calls.length).toBe(callsAfterFirst + 1);
    });

    it('skips the pull when there is no session to pull with', async () => {
        mocks.sessionHint = false;
        await store.enqueueOutbox(makeItem({ label: 'one' }));
        api.request.mockResolvedValue({ status: 200, data: {} });
        const result = await runFullSync({ api, store });
        expect(result.confirmed).toBe(1);
        expect(result.pulled.skipped).toBe('no-session-or-offline');
        expect(mocks.getPatients).not.toHaveBeenCalled();
    });

    it('moves idle → syncing → done across a cycle', async () => {
        await store.enqueueOutbox(makeItem({ label: 'one' }));
        let resolveReplay;
        api.request.mockImplementation(() => new Promise((resolve) => { resolveReplay = resolve; }));
        expect(getSyncStatus().syncState).toBe('idle');
        const promise = runFullSync({ api, store });
        // Wait until the flush actually issued the replay — only then
        // is the deferred promise the one the engine is awaiting.
        await vi.waitFor(() => expect(api.request).toHaveBeenCalled());
        expect(getSyncStatus().syncState).toBe('syncing');
        resolveReplay({ status: 200, data: {} });
        const result = await promise;
        expect(result.confirmed).toBe(1);
        expect(getSyncStatus().syncState).toBe('done');
    });

    it('ends FAILED (not up-to-date) while a conflicted item needs review', async () => {
        api.request.mockImplementation(async (config) => {
            if (config.method === 'get') return { status: 200, data: { id: 9 } };
            throw httpError(409, 'conflict');
        });
        await store.enqueueOutbox(makeItem({ method: 'PUT', url: '/api/v1/patients/9', label: 'conflict' }));
        const result = await runFullSync({ api, store });
        expect(result.failed).toBe(1);
        expect(getSyncStatus().syncState).toBe('failed');
    });

    it('joins concurrent triggers into one cycle (never a duplicate flush)', async () => {
        await store.enqueueOutbox(makeItem({ label: 'one' }));
        api.request.mockResolvedValue({ status: 200, data: { id: 5 } });
        const [a, b] = await Promise.all([
            runFullSync({ api, store }),
            runFullSync({ api, store }),
        ]);
        expect(a).toBe(b);
        expect(api.request).toHaveBeenCalledTimes(1);
        expect(mocks.getPatients).toHaveBeenCalledTimes(1);
    });

    it('resumes safely after a kill mid-sync: no duplicate server writes', async () => {
        await store.enqueueOutbox(makeItem({ createdAt: 1000, url: '/api/v1/appointments', label: 'first' }));
        await store.enqueueOutbox(makeItem({ createdAt: 2000, url: '/api/v1/patients', label: 'second' }));
        // Run 1: the first write confirms, the second is lost mid-flight
        // (network drops after the server may or may not have committed).
        api.request.mockImplementation(async (config) => {
            if (config.url === '/api/v1/patients') throw new Error('Network Error');
            return { status: 200, data: { id: 1 } };
        });
        const first = await runFullSync({ api, store });
        expect(first).toMatchObject({ confirmed: 1, failed: 1, stopped: 'network' });
        expect(await store.countOutbox()).toBe(1);
        const [remaining] = await store.listOutbox();
        expect(remaining.label).toBe('second');

        // Run 2 (next boot): only the un-confirmed item is replayed.
        api.request.mockResolvedValue({ status: 200, data: { id: 2 } });
        const second = await runFullSync({ api, store });
        expect(second).toMatchObject({ attempted: 1, confirmed: 1 });
        expect(await store.countOutbox()).toBe(0);
        expect(getSyncStatus().syncState).toBe('done');
        const appointmentCalls = api.request.mock.calls.filter(
            ([config]) => config.url === '/api/v1/appointments',
        );
        expect(appointmentCalls).toHaveLength(1);
    });

    it('persists the last-sync timestamp durably', async () => {
        const before = Date.now();
        await runFullSync({ api, store });
        const status = getSyncStatus();
        expect(status.lastSyncAt).toBeGreaterThanOrEqual(before);
        expect(status.syncState).toBe('done');
        const persisted = await store.getMirror(MIRROR_META_STORE, SYNC_META_KEY);
        expect(persisted).not.toBeNull();
        expect(persisted.lastSyncAt).toBe(status.lastSyncAt);
        expect(persisted.syncState).toBe('done');
    });

    it('restores an interrupted (killed mid-sync) state as idle on next boot', async () => {
        await runFullSync({ api, store });
        expect(getSyncStatus().syncState).toBe('done');
        // Simulate a kill mid-sync: the persisted meta says 'syncing'.
        await store.putMirror(MIRROR_META_STORE, {
            key: SYNC_META_KEY, updatedAt: Date.now(),
            syncState: 'syncing', lastSyncAt: 12345, lastSyncError: null, patientId: null,
        });
        resetSyncStatusForTests();
        const restored = await restoreSyncStatus();
        expect(restored.syncState).toBe('idle');
        expect(restored.lastSyncAt).toBe(12345);
    });

    it('stops on 401 without losing the queue and resumes after a refresh', async () => {
        await store.enqueueOutbox(makeItem({ label: 'needs-auth' }));
        api.request.mockRejectedValue(httpError(401, 'expired'));
        const blocked = await runFullSync({ api, store });
        expect(blocked.stopped).toBe('auth');
        expect(blocked.authBlocked).toBe(true);
        expect(isSyncBlockedByAuth()).toBe(true);
        expect(await store.countOutbox()).toBe(1);

        // The refresh succeeds: the same api instance now answers.
        api.request.mockResolvedValue({ status: 200, data: { id: 5 } });
        const resumed = await resumeSyncAfterRefresh();
        expect(resumed).not.toBeNull();
        expect(resumed.confirmed).toBe(1);
        expect(await store.countOutbox()).toBe(0);
        expect(getSyncStatus().syncState).toBe('done');
        expect(isSyncBlockedByAuth()).toBe(false);
    });

    it('resumeSyncAfterRefresh returns null when no sync is auth-blocked', async () => {
        expect(resumeSyncAfterRefresh()).toBeNull();
    });

    it('resumes a 401-blocked sync when the token-refresh event fires (wiring)', async () => {
        // DEGRADED at boot so initOfflineSync does not run a boot cycle.
        useConnectivityStore.getState().setState(CONNECTION_STATES.DEGRADED);
        stopSync = initOfflineSync({ api });
        await store.enqueueOutbox(makeItem({ label: 'blocked' }));
        api.request.mockRejectedValueOnce(httpError(401, 'expired'));
        const blocked = await retrySyncNow({ api });
        expect(blocked.stopped).toBe('auth');
        expect(isSyncBlockedByAuth()).toBe(true);

        // The refresh succeeds (tokens rotated): apiClient dispatches
        // the event; the wiring resumes the blocked sync.
        api.request.mockResolvedValue({ status: 200, data: { id: 5 } });
        window.dispatchEvent(new CustomEvent(AUTH_REFRESHED_EVENT));
        await vi.waitFor(async () => {
            expect(await store.countOutbox()).toBe(0);
        });
        expect(getSyncStatus().syncState).toBe('done');
    });
});
