// Response-interceptor write-through: a successful GET for a mirrored
// collection must land in the local data mirror (and the read cache)
// through the REAL apiClient instance — this is the wiring between the
// interceptor and mirror.js, not just the mirror helpers in isolation.
// The transport is a fake adapter returning a 200 envelope; the request
// interceptor runs first (Bearer attach, connectivity guard) and the
// response interceptor then unwraps + mirrors, exactly as on the phone.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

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
import { getMirrorList, getMirrorRecord, searchMirrorPatients } from '../pwa/offline/mirror';
import { MIRROR_PATIENTS_STORE, MIRROR_APPOINTMENTS_STORE, MIRROR_PAYMENTS_STORE } from '../pwa/offline/offlineDb';

function envelopeResponse(config, data) {
    return {
        data: { success: true, data },
        status: 200,
        statusText: 'OK',
        headers: {},
        config,
    };
}

describe('apiClient mirror write-through', () => {
    let originalAdapter;

    beforeEach(() => {
        useConnectivityStore.getState().resetForTests();
        useConnectivityStore.getState().setState(CONNECTION_STATES.ONLINE);
        resetOfflineStoreForTests();
        mocks.prefStore.clear();
        window.localStorage.clear();
        originalAdapter = api.defaults.adapter;
        api.defaults.adapter = async (config) => {
            if (config.url === '/api/v1/patients') {
                return envelopeResponse(config, [
                    { id: 1, name: 'Ahmed', phone: '01012345678' },
                ]);
            }
            if (config.url === '/api/v1/appointments') {
                return envelopeResponse(config, [
                    { id: 9, patient_id: 1, date_time: '2026-12-03T10:00:00', status: 'Scheduled' },
                ]);
            }
            if (config.url === '/api/v1/patients/1') {
                return envelopeResponse(config, { id: 1, name: 'Ahmed', phone: '01012345678', age: 34 });
            }
            if (config.url === '/api/v1/stats/dashboard') {
                return envelopeResponse(config, { total_patients: 1 });
            }
            throw new Error(`unexpected url ${config.url}`);
        };
    });

    afterEach(() => {
        api.defaults.adapter = originalAdapter;
    });

    it('mirrors a successful patients list GET into the patients store', async () => {
        const res = await api.get('/api/v1/patients');
        expect(res.data).toEqual([{ id: 1, name: 'Ahmed', phone: '01012345678' }]);
        const store = await getOfflineStore();
        const mirrored = await getMirrorList(store, MIRROR_PATIENTS_STORE);
        expect(mirrored.data).toEqual([{ id: 1, name: 'Ahmed', phone: '01012345678' }]);
        expect(mirrored._offlineCached).toBe(true);
        const found = await searchMirrorPatients(store, 'ahmed');
        expect(found.data.map((p) => p.id)).toEqual([1]);
    });

    it('mirrors appointments and patient detail, but not dashboard aggregates', async () => {
        await api.get('/api/v1/appointments');
        await api.get('/api/v1/patients/1');
        await api.get('/api/v1/stats/dashboard');
        const store = await getOfflineStore();
        expect((await getMirrorList(store, MIRROR_APPOINTMENTS_STORE)).data.map((a) => a.id)).toEqual([9]);
        expect((await getMirrorRecord(store, MIRROR_PATIENTS_STORE, 1)).data).toMatchObject({ id: 1, age: 34 });
        // Dashboard stats are readCache-only, never mirrored as records.
        expect(await getMirrorList(store, MIRROR_PAYMENTS_STORE)).toBeNull();
    });

    it('a failing GET mirrors nothing', async () => {
        api.defaults.adapter = async () => {
            throw new Error('cold server');
        };
        await expect(api.get('/api/v1/patients')).rejects.toThrow('cold server');
        const store = await getOfflineStore();
        expect(await getMirrorList(store, MIRROR_PATIENTS_STORE)).toBeNull();
    });
});
