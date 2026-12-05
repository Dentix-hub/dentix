// API-module mirror fallbacks: when the server read fails in Capacitor
// mode, the api functions serve the request from the local data mirror
// (seeded here via the real mirror write-through); when the mirror has
// nothing usable they rethrow the original error, and on the plain web
// they always rethrow (no offline behaviour on web).
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
    native: true,
    apiGet: vi.fn(),
}));

vi.mock('@capacitor/core', () => ({
    Capacitor: { isNativePlatform: () => mocks.native },
}));

vi.mock('./apiClient', () => ({
    api: { get: mocks.apiGet },
}));

import { resetOfflineStoreForTests, getOfflineStore } from '../pwa/offline/offlineDb';
import { mirrorGetResponse } from '../pwa/offline/mirror';
import {
    getPatient,
    searchPatients,
    getPatientDirectory,
    getPatientTeeth,
    getPatientClinicalWorkspace,
    getPatientPayments,
    getPrescriptions,
    getPatientClinicalWorkItems,
    getPatientCareSessions,
    getCareSession,
} from './patients';
import { getAppointments, getReceptionNextVisitRequests } from './appointments';
import { getPayments, getExpenses } from './billing';
import { getMaterials, getStockSummary, getCategories, getWarehouses } from './inventory';
import { getLabOrders, getPatientLabOrders, getLaboratories } from './labs';
import { getPatientTreatments } from './treatments';

const networkError = new Error('network down');

async function seed() {
    const store = await getOfflineStore();
    await mirrorGetResponse(store, { method: 'get', url: '/api/v1/patients' }, [
        { id: 1, name: 'أحمد محمد', phone: '01012345678' },
        { id: 2, name: 'Mona Ali', phone: '01198765432' },
    ]);
    await mirrorGetResponse(store, { method: 'get', url: '/api/v1/patients/1' }, {
        id: 1, name: 'أحمد محمد', phone: '01012345678', age: 34,
    });
    await mirrorGetResponse(store, { method: 'get', url: '/api/v1/patients/1/tooth_status' }, [
        { tooth_number: '11', status: 'healthy' },
    ]);
    await mirrorGetResponse(store, { method: 'get', url: '/api/v1/patients/1/clinical-workspace' }, { patient_id: 1, teeth: [] });
    await mirrorGetResponse(store, { method: 'get', url: '/api/v1/patients/1/treatments' }, [
        { id: 5, title: 'Filling' },
    ]);
    await mirrorGetResponse(store, { method: 'get', url: '/api/v1/patients/1/prescriptions' }, [
        { id: 7, patient_id: 1, medications: 'Amoxicillin' },
    ]);
    await mirrorGetResponse(store, { method: 'get', url: '/api/v1/patients/1/clinical-work-items' }, [
        { id: 9, kind: 'procedure', title: 'Crown' },
    ]);
    await mirrorGetResponse(store, { method: 'get', url: '/api/v1/patients/1/care-sessions' }, [
        { id: 3, status: 'completed' },
    ]);
    await mirrorGetResponse(store, { method: 'get', url: '/api/v1/appointments' }, [
        { id: 1, patient_id: 1, date_time: '2026-12-03T10:00:00', status: 'Scheduled' },
    ]);
    await mirrorGetResponse(store, { method: 'get', url: '/api/v1/next-visit-requests' }, [
        { id: 1, patient_id: 1, status: 'pending' },
    ]);
    await mirrorGetResponse(store, { method: 'get', url: '/api/v1/payments' }, [
        { id: 1, patient_id: 1, patient_name: 'أحمد محمد', patient_file_number: 1, doctor_id: 2, amount: 250, date: '2026-12-01T10:00:00', notes: '' },
    ]);
    await mirrorGetResponse(store, { method: 'get', url: '/api/v1/expenses' }, [
        { id: 1, item_name: 'Composite', category: 'Supplies', date: '2026-12-01', cost: 500 },
    ]);
    await mirrorGetResponse(store, { method: 'get', url: '/api/v1/inventory/materials' }, [
        { id: 1, name: 'Composite' },
    ]);
    await mirrorGetResponse(store, { method: 'get', url: '/api/v1/inventory/stock' }, [
        { material_id: 1, material_name: 'Composite', total_quantity: 5 },
    ]);
    await mirrorGetResponse(store, { method: 'get', url: '/api/v1/inventory/categories' }, [
        { id: 1, name_ar: 'مواد' },
    ]);
    await mirrorGetResponse(store, { method: 'get', url: '/api/v1/inventory/warehouses' }, [
        { id: 1, name: 'Main' },
    ]);
    await mirrorGetResponse(store, { method: 'get', url: '/api/v1/lab-orders' }, [
        { id: 1, patient_id: 1, laboratory_id: 5, status: 'pending', order_date: '2026-12-01T08:00:00' },
    ]);
    await mirrorGetResponse(store, { method: 'get', url: '/api/v1/laboratories' }, [
        { id: 5, name: 'Lab One' },
    ]);
    return store;
}

describe('mirror fallbacks in Capacitor mode', () => {
    beforeEach(async () => {
        vi.clearAllMocks();
        mocks.native = true;
        mocks.apiGet.mockRejectedValue(networkError);
        resetOfflineStoreForTests();
        await seed();
    });

    it('serves a patient detail from the mirror with the offline flags', async () => {
        const res = await getPatient(1);
        expect(res.data).toMatchObject({ id: 1, name: 'أحمد محمد', age: 34 });
        expect(res.data._offlineCached).toBe(true);
        expect(res._offlineCached).toBe(true);
    });

    it('serves offline patient search by name and by phone', async () => {
        expect((await searchPatients('mona')).data.map((p) => p.id)).toEqual([2]);
        expect((await searchPatients('1234')).data.map((p) => p.id)).toEqual([1]);
    });

    it('serves the patient directory from the mirror, including offline search', async () => {
        const res = await getPatientDirectory({ q: '', cursor: null, limit: 30, scope: 'all' });
        expect(res.data.map((p) => p.id)).toEqual([2, 1]);
        expect(res.data._pagination).toEqual({ next_cursor: null, has_more: false, limit: 30 });
        expect(res.data._offlineCached).toBe(true);
        const searched = await getPatientDirectory({ q: 'أحمد', cursor: null, limit: 30, scope: 'all' });
        expect(searched.data.map((p) => p.id)).toEqual([1]);
    });

    it('serves per-patient clinical reads from the mirror', async () => {
        expect((await getPatientTeeth(1)).data).toEqual([{ tooth_number: '11', status: 'healthy' }]);
        expect((await getPatientClinicalWorkspace(1)).data).toMatchObject({ patient_id: 1 });
        expect((await getPatientTreatments(1)).data.map((t) => t.id)).toEqual([5]);
        expect((await getPrescriptions(1)).data.map((p) => p.id)).toEqual([7]);
        expect((await getPatientClinicalWorkItems(1)).data.map((w) => w.id)).toEqual([9]);
        expect((await getPatientCareSessions(1)).data.map((s) => s.id)).toEqual([3]);
        expect((await getCareSession(1, 3)).data).toMatchObject({ id: 3, status: 'completed' });
        expect((await getPatientPayments(1)).data.map((p) => p.id)).toEqual([1]);
        expect((await getPatientLabOrders(1)).data.map((o) => o.id)).toEqual([1]);
    });

    it('serves appointments and next-visit requests from the mirror', async () => {
        expect((await getAppointments()).data.map((a) => a.id)).toEqual([1]);
        expect((await getReceptionNextVisitRequests({ status: 'pending' })).data.map((r) => r.id)).toEqual([1]);
        expect((await getReceptionNextVisitRequests({ status: 'scheduled' })).data).toEqual([]);
    });

    it('serves payments and expenses from the mirror with server-equivalent filters', async () => {
        expect((await getPayments({ patient_id: 1 })).data.map((p) => p.id)).toEqual([1]);
        expect((await getPayments({ patient_id: 99 })).data).toEqual([]);
        expect((await getExpenses({ category: 'Supplies' })).data.map((e) => e.id)).toEqual([1]);
        expect((await getExpenses({ category: 'Rent' })).data).toEqual([]);
    });

    it('serves inventory and lab lists from the mirror', async () => {
        expect((await getMaterials()).data.map((m) => m.id)).toEqual([1]);
        expect((await getStockSummary()).data.map((s) => s.material_id)).toEqual([1]);
        expect((await getCategories()).data.map((c) => c.id)).toEqual([1]);
        expect((await getWarehouses()).data.map((w) => w.id)).toEqual([1]);
        expect((await getLabOrders({ status: 'pending' })).data.map((o) => o.id)).toEqual([1]);
        expect((await getLaboratories()).data.map((l) => l.id)).toEqual([5]);
    });

    it('rethrows the original error when the mirror has nothing for the request', async () => {
        await expect(getPatient(999)).rejects.toBe(networkError);
        await expect(getPatientTeeth(999)).rejects.toBe(networkError);
        await expect(getPatientTreatments(999)).rejects.toBe(networkError);
    });
});

describe('mirror fallbacks on the plain web', () => {
    beforeEach(async () => {
        vi.clearAllMocks();
        mocks.native = false;
        mocks.apiGet.mockRejectedValue(networkError);
        resetOfflineStoreForTests();
        await seed();
    });

    it('never serves from the mirror — the original error is rethrown', async () => {
        await expect(getPatient(1)).rejects.toBe(networkError);
        await expect(getAppointments()).rejects.toBe(networkError);
        await expect(getPayments({})).rejects.toBe(networkError);
    });
});

describe('mirror fallbacks with an empty mirror', () => {
    beforeEach(async () => {
        vi.clearAllMocks();
        mocks.native = true;
        mocks.apiGet.mockRejectedValue(networkError);
        resetOfflineStoreForTests();
        // No seeding: a fresh install has no mirror data.
    });

    it('rethrows the original error (never invents data)', async () => {
        await expect(getPatient(1)).rejects.toBe(networkError);
        await expect(searchPatients('ahmed')).rejects.toBe(networkError);
        await expect(getPayments({})).rejects.toBe(networkError);
        await expect(getMaterials()).rejects.toBe(networkError);
    });
});

describe('PR #391 C3 — 4xx errors never serve cached/mirrored data', () => {
    beforeEach(async () => {
        vi.clearAllMocks();
        mocks.native = true;
        resetOfflineStoreForTests();
        await seed();
    });

    function httpError(status) {
        const error = new Error(`Request failed with status code ${status}`);
        error.response = { status, data: { detail: 'refused' } };
        return error;
    }

    it.each([401, 403, 404, 422])('rethrows a %s instead of serving the mirror (patients)', async (status) => {
        mocks.apiGet.mockRejectedValue(httpError(status));
        await expect(getPatient(1)).rejects.toMatchObject({ response: { status } });
    });

    it.each([401, 403, 404])('rethrows a %s instead of serving the mirror (appointments, payments, labs, inventory, treatments)', async (status) => {
        mocks.apiGet.mockRejectedValue(httpError(status));
        await expect(getAppointments()).rejects.toMatchObject({ response: { status } });
        await expect(getPayments()).rejects.toMatchObject({ response: { status } });
        await expect(getLabOrders()).rejects.toMatchObject({ response: { status } });
        await expect(getMaterials()).rejects.toMatchObject({ response: { status } });
        await expect(getPatientTreatments(1)).rejects.toMatchObject({ response: { status } });
    });

    it('still serves the mirror on a 500 and on a network error', async () => {
        mocks.apiGet.mockRejectedValue(httpError(500));
        expect((await getPatient(1)).data).toMatchObject({ id: 1, name: 'أحمد محمد' });
        mocks.apiGet.mockRejectedValue(networkError);
        expect((await getAppointments()).data).toHaveLength(1);
    });
});

describe('PR #391 H5 — the mirror wins over the read cache for lists', () => {
    beforeEach(async () => {
        vi.clearAllMocks();
        mocks.native = true;
        mocks.apiGet.mockRejectedValue(networkError);
        resetOfflineStoreForTests();
    });

    it('getPatients returns the mirror version (with the offline edit), not the stale read cache', async () => {
        const { getPatients } = await import('./patients');
        const { storeGetResponse } = await import('../pwa/offline/readCache');
        const store = await getOfflineStore();
        // Read cache: the list as fetched yesterday (pre-edit name).
        await storeGetResponse(store, { url: '/api/v1/patients' }, [
            { id: 1, name: 'Old Name', phone: '010' },
        ]);
        // Mirror: the same list AFTER an offline edit renamed the patient.
        await mirrorGetResponse(store, { method: 'get', url: '/api/v1/patients' }, [
            { id: 1, name: 'New Name', phone: '010' },
        ]);
        const res = await getPatients();
        expect(res.data.map((p) => p.name)).toEqual(['New Name']);
    });

    it('getAppointments returns the mirror version over the stale read cache', async () => {
        const { storeGetResponse } = await import('../pwa/offline/readCache');
        const store = await getOfflineStore();
        await storeGetResponse(store, { url: '/api/v1/appointments' }, [
            { id: 1, patient_id: 1, date_time: '2026-12-03T10:00:00', status: 'Scheduled' },
        ]);
        await mirrorGetResponse(store, { method: 'get', url: '/api/v1/appointments' }, [
            { id: 1, patient_id: 1, date_time: '2026-12-03T10:00:00', status: 'Completed' },
        ]);
        const res = await getAppointments();
        expect(res.data.map((a) => a.status)).toEqual(['Completed']);
    });
});
