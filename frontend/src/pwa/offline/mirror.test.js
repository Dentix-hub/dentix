import { describe, expect, it } from 'vitest';
import { createOfflineStore, MemoryOfflineBackend } from './offlineDb';
import {
    routeMirrorWrite,
    mirrorGetResponse,
    getMirrorList,
    getMirrorRecord,
    getMirrorPatientRecords,
    getMirrorPatientRecord,
    getMirrorPatientValue,
    getMirrorDirectoryPage,
    searchMirrorPatients,
    normaliseSearchText,
    queryMirrorPayments,
    queryMirrorExpenses,
    queryMirrorLabOrders,
    queryMirrorNextVisitRequests,
    isMirrorStale,
    MIRROR_TTL_MS,
} from './mirror';
import {
    MIRROR_PATIENTS_STORE,
    MIRROR_APPOINTMENTS_STORE,
    MIRROR_NEXT_VISIT_REQUESTS_STORE,
    MIRROR_TREATMENTS_STORE,
    MIRROR_TOOTH_STATUS_STORE,
    MIRROR_PAYMENTS_STORE,
    MIRROR_STOCK_STORE,
} from './offlineDb';

async function freshStore() {
    return createOfflineStore({ backend: new MemoryOfflineBackend() });
}

describe('routeMirrorWrite — every mirrored collection routes, nothing else does', () => {
    it('routes the global lists', () => {
        expect(routeMirrorWrite('/api/v1/patients')?.store).toBe(MIRROR_PATIENTS_STORE);
        expect(routeMirrorWrite('/api/v1/patients/directory')?.store).toBe(MIRROR_PATIENTS_STORE);
        expect(routeMirrorWrite('/api/v1/patients/search')?.store).toBe(MIRROR_PATIENTS_STORE);
        expect(routeMirrorWrite('/api/v1/appointments')?.store).toBe(MIRROR_APPOINTMENTS_STORE);
        expect(routeMirrorWrite('/api/v1/payments')?.store).toBe(MIRROR_PAYMENTS_STORE);
        expect(routeMirrorWrite('/api/v1/expenses')?.store).toBe('mirrorExpenses');
        expect(routeMirrorWrite('/api/v1/inventory/materials')?.store).toBe('mirrorMaterials');
        expect(routeMirrorWrite('/api/v1/inventory/stock')?.store).toBe(MIRROR_STOCK_STORE);
        expect(routeMirrorWrite('/api/v1/inventory/categories')?.store).toBe('mirrorCategories');
        expect(routeMirrorWrite('/api/v1/inventory/warehouses')?.store).toBe('mirrorWarehouses');
        expect(routeMirrorWrite('/api/v1/lab-orders')?.store).toBe('mirrorLabOrders');
        expect(routeMirrorWrite('/api/v1/laboratories')?.store).toBe('mirrorLaboratories');
        expect(routeMirrorWrite('/api/v1/next-visit-requests')?.store).toBe('mirrorNextVisitRequests');
    });

    it('routes patient detail and per-patient clinical lists with the patient id', () => {
        const detail = routeMirrorWrite('/api/v1/patients/42');
        expect(detail?.store).toBe(MIRROR_PATIENTS_STORE);
        expect(detail?.kind).toBe('record');
        expect(routeMirrorWrite('/api/v1/patients/42/treatments')).toMatchObject({
            store: MIRROR_TREATMENTS_STORE, kind: 'perPatientList', patientId: 42,
        });
        expect(routeMirrorWrite('/api/v1/patients/42/tooth_status')).toMatchObject({
            store: MIRROR_TOOTH_STATUS_STORE, kind: 'perPatientValue', patientId: 42,
        });
        expect(routeMirrorWrite('/api/v1/patients/42/clinical-workspace')?.kind).toBe('perPatientValue');
        expect(routeMirrorWrite('/api/v1/patients/42/clinical-work-items')?.store).toBe('mirrorClinicalWorkItems');
        expect(routeMirrorWrite('/api/v1/patients/42/care-sessions')?.store).toBe('mirrorCareSessions');
        expect(routeMirrorWrite('/api/v1/patients/42/care-sessions/7')?.store).toBe('mirrorCareSessions');
        expect(routeMirrorWrite('/api/v1/patients/42/clinical-plans')?.store).toBe('mirrorClinicalPlans');
        expect(routeMirrorWrite('/api/v1/patients/42/prescriptions')?.store).toBe('mirrorPrescriptions');
        expect(routeMirrorWrite('/api/v1/patients/42/payments')?.store).toBe(MIRROR_PAYMENTS_STORE);
        expect(routeMirrorWrite('/api/v1/patients/42/lab_orders')?.store).toBe('mirrorLabOrders');
    });

    it('does NOT route aggregates, auth, files, print or transient state', () => {
        expect(routeMirrorWrite('/api/v1/stats/dashboard')).toBeNull();
        expect(routeMirrorWrite('/api/v1/expenses/stats')).toBeNull();
        expect(routeMirrorWrite('/api/v1/next-visit-requests/dashboard')).toBeNull();
        expect(routeMirrorWrite('/api/v1/lab-orders/stats/summary')).toBeNull();
        expect(routeMirrorWrite('/api/v1/auth/session')).toBeNull();
        expect(routeMirrorWrite('/api/v1/prescriptions/3/print')).toBeNull();
        expect(routeMirrorWrite('/api/v1/patients/42/attachments')).toBeNull();
        expect(routeMirrorWrite('/api/v1/patients/42/care-sessions/active')).toBeNull();
        expect(routeMirrorWrite('/api/v1/patients/42/care-sessions/resumable')).toBeNull();
        expect(routeMirrorWrite('/api/v1/patients/42/care-sessions/draft')).toBeNull();
        expect(routeMirrorWrite('/api/v1/patients/directory/recent')).toBeNull();
        expect(routeMirrorWrite('/api/v1/inventory/alerts/expiry')).toBeNull();
        expect(routeMirrorWrite('/api/v1/inventory/sessions/active')).toBeNull();
    });

    it('ignores query strings when routing', () => {
        expect(routeMirrorWrite('/api/v1/patients?skip=0&limit=100')?.store).toBe(MIRROR_PATIENTS_STORE);
    });
});

describe('mirrorGetResponse — write-through', () => {
    it('stores a patients list and serves it back as an array with offline flags', async () => {
        const store = await freshStore();
        const stored = await mirrorGetResponse(store, { method: 'get', url: '/api/v1/patients' }, [
            { id: 2, name: 'Ahmed', phone: '01012345678' },
            { id: 1, name: 'Mona', phone: '01111111111' },
        ]);
        expect(stored).toBe(true);
        const res = await getMirrorList(store, MIRROR_PATIENTS_STORE);
        expect(Array.isArray(res.data)).toBe(true);
        expect(res.data.map((p) => p.id)).toEqual([2, 1]);
        expect(res.data._offlineCached).toBe(true);
        expect(res._offlineCached).toBe(true);
        expect(res._cachedAt).toBeGreaterThan(0);
        expect(JSON.stringify(res.data)).toBe('[{"id":2,"name":"Ahmed","phone":"01012345678"},{"id":1,"name":"Mona","phone":"01111111111"}]');
    });

    it('returns false for non-GETs and unmirrored URLs and never throws', async () => {
        const store = await freshStore();
        expect(await mirrorGetResponse(store, { method: 'post', url: '/api/v1/patients' }, [{ id: 1 }])).toBe(false);
        expect(await mirrorGetResponse(store, { method: 'get', url: '/api/v1/stats/dashboard' }, {})).toBe(false);
        expect(await mirrorGetResponse(store, { method: 'get', url: '/api/v1/patients' }, null)).toBe(true);
        // null data still writes the sync marker (fetched and empty)
        expect(await getMirrorList(store, MIRROR_PATIENTS_STORE)).not.toBeNull();
        expect(await mirrorGetResponse(null, { method: 'get', url: '/api/v1/patients' }, [])).toBe(false);
    });

    it('merges directory items over fuller records instead of clobbering fields', async () => {
        const store = await freshStore();
        await mirrorGetResponse(store, { method: 'get', url: '/api/v1/patients' }, [
            { id: 5, name: 'Sara', phone: '01000000000', email: 'sara@example.com', age: 30 },
        ]);
        // Directory item: same patient, subset of fields, no email/age.
        await mirrorGetResponse(store, { method: 'get', url: '/api/v1/patients/directory' }, [
            { id: 5, file_number: 5, name: 'Sara', phone: '01000000000' },
        ]);
        const res = await getMirrorRecord(store, MIRROR_PATIENTS_STORE, 5);
        expect(res.data.email).toBe('sara@example.com');
        expect(res.data.age).toBe(30);
        expect(res.data.file_number).toBe(5);
    });

    it('stores a single patient detail as one record', async () => {
        const store = await freshStore();
        await mirrorGetResponse(store, { method: 'get', url: '/api/v1/patients/9' }, { id: 9, name: 'Omar' });
        const res = await getMirrorRecord(store, MIRROR_PATIENTS_STORE, 9);
        expect(res.data).toMatchObject({ id: 9, name: 'Omar' });
        expect(await getMirrorRecord(store, MIRROR_PATIENTS_STORE, 10)).toBeNull();
    });

    it('stores per-patient clinical lists scoped by patient', async () => {
        const store = await freshStore();
        await mirrorGetResponse(store, { method: 'get', url: '/api/v1/patients/42/treatments' }, [
            { id: 1, title: 'Filling' },
            { id: 2, title: 'Cleaning' },
        ]);
        await mirrorGetResponse(store, { method: 'get', url: '/api/v1/patients/43/treatments' }, [
            { id: 3, title: 'Extraction' },
        ]);
        const mine = await getMirrorPatientRecords(store, MIRROR_TREATMENTS_STORE, 42);
        expect(mine.data.map((t) => t.id)).toEqual([2, 1]);
        const other = await getMirrorPatientRecords(store, MIRROR_TREATMENTS_STORE, 43);
        expect(other.data.map((t) => t.id)).toEqual([3]);
        expect(await getMirrorPatientRecords(store, MIRROR_TREATMENTS_STORE, 44)).toBeNull();
    });

    it('stores per-patient values (tooth status array) under the patient key', async () => {
        const store = await freshStore();
        const teeth = [{ tooth_number: '11', status: 'healthy' }, { tooth_number: '12', status: 'caries' }];
        await mirrorGetResponse(store, { method: 'get', url: '/api/v1/patients/42/tooth_status' }, teeth);
        const res = await getMirrorPatientValue(store, MIRROR_TOOTH_STATUS_STORE, 42);
        expect(res.data).toEqual(teeth);
        expect(await getMirrorPatientValue(store, MIRROR_TOOTH_STATUS_STORE, 43)).toBeNull();
    });

    it('stores a single care session from a detail GET', async () => {
        const store = await freshStore();
        await mirrorGetResponse(store, { method: 'get', url: '/api/v1/patients/42/care-sessions/7' }, { id: 7, status: 'open' });
        const res = await getMirrorPatientRecord(store, 'mirrorCareSessions', 42, 7);
        expect(res.data).toMatchObject({ id: 7, status: 'open' });
    });

    it('stores stock keyed by material_id and payments from both list endpoints', async () => {
        const store = await freshStore();
        await mirrorGetResponse(store, { method: 'get', url: '/api/v1/inventory/stock' }, [
            { material_id: 10, material_name: 'Composite', total_quantity: 5 },
        ]);
        const stock = await getMirrorList(store, MIRROR_STOCK_STORE);
        expect(stock.data).toHaveLength(1);
        expect(stock.data[0].material_id).toBe(10);
        await mirrorGetResponse(store, { method: 'get', url: '/api/v1/patients/42/payments' }, [
            { id: 99, patient_id: 42, amount: 250, date: '2026-12-01T10:00:00' },
        ]);
        const payments = await queryMirrorPayments(store, {});
        expect(payments.data.map((p) => p.id)).toEqual([99]);
    });

    it('writes a sync marker for an empty list so "fetched and empty" differs from "never fetched"', async () => {
        const store = await freshStore();
        expect(await getMirrorList(store, MIRROR_APPOINTMENTS_STORE)).toBeNull();
        await mirrorGetResponse(store, { method: 'get', url: '/api/v1/appointments' }, []);
        const res = await getMirrorList(store, MIRROR_APPOINTMENTS_STORE);
        expect(res).not.toBeNull();
        expect(res.data).toEqual([]);
    });
});

describe('searchMirrorPatients — offline search by name / phone / file number', () => {
    async function seededStore() {
        const store = await freshStore();
        await mirrorGetResponse(store, { method: 'get', url: '/api/v1/patients' }, [
            { id: 1, name: 'أحمد محمد', phone: '01012345678' },
            { id: 2, name: 'Mona Ali', phone: '01198765432' },
            { id: 3, name: 'Sara Ahmed', phone: null },
        ]);
        return store;
    }

    it('finds by Arabic name substring', async () => {
        const store = await seededStore();
        const res = await searchMirrorPatients(store, 'أحمد');
        expect(res.data.map((p) => p.id)).toEqual([1]);
    });

    it('finds by Latin name substring, case-insensitive', async () => {
        const store = await seededStore();
        const res = await searchMirrorPatients(store, 'mona');
        expect(res.data.map((p) => p.id)).toEqual([2]);
        const res2 = await searchMirrorPatients(store, 'AHMED');
        expect(res2.data.map((p) => p.id)).toEqual([3]);
    });

    it('finds by phone digits substring', async () => {
        const store = await seededStore();
        const res = await searchMirrorPatients(store, '9876');
        expect(res.data.map((p) => p.id)).toEqual([2]);
    });

    it('finds by file number (the patient id)', async () => {
        const store = await seededStore();
        // '3' matches id 3, and both stored phones contain a 3 as well.
        const res = await searchMirrorPatients(store, '3');
        expect(res.data.map((p) => p.id)).toEqual([3, 2, 1]);
        // A digit string no phone contains isolates the file-number match.
        await mirrorGetResponse(store, { method: 'get', url: '/api/v1/patients' }, [
            { id: 99, name: 'No Phone', phone: null },
        ]);
        const res2 = await searchMirrorPatients(store, '99');
        expect(res2.data.map((p) => p.id)).toEqual([99]);
    });

    it('returns null when the mirror was never seeded, and an empty list when nothing matches', async () => {
        const empty = await freshStore();
        expect(await searchMirrorPatients(empty, 'ahmed')).toBeNull();
        const store = await seededStore();
        const res = await searchMirrorPatients(store, 'zzzz');
        expect(res).not.toBeNull();
        expect(res.data).toEqual([]);
        expect(res._offlineCached).toBe(true);
    });

    it('normalises Arabic diacritics and Arabic-Indic digits', () => {
        expect(normaliseSearchText('أَحْمَد')).toBe('أحمد');
        expect(normaliseSearchText('٠١٢٣')).toBe('0123');
        expect(normaliseSearchText('  Mona  ')).toBe('mona');
    });
});

describe('filtered mirror reads — payments / expenses / lab orders / next-visit requests', () => {
    async function seededFinance() {
        const store = await freshStore();
        await mirrorGetResponse(store, { method: 'get', url: '/api/v1/payments' }, [
            { id: 1, patient_id: 10, patient_name: 'Ahmed', patient_file_number: 10, doctor_id: 2, amount: 100, date: '2026-11-20T09:00:00', notes: 'filling' },
            { id: 2, patient_id: 11, patient_name: 'Mona', patient_file_number: 11, doctor_id: 2, amount: 250, date: '2026-12-01T10:00:00', notes: '' },
            { id: 3, patient_id: 10, patient_name: 'Ahmed', patient_file_number: 10, doctor_id: 3, amount: 50, date: '2026-12-02T11:00:00', notes: 'cleaning' },
        ]);
        await mirrorGetResponse(store, { method: 'get', url: '/api/v1/expenses' }, [
            { id: 1, item_name: 'Composite', category: 'Supplies', date: '2026-11-15', cost: 500 },
            { id: 2, item_name: 'Electricity', category: 'Utilities', date: '2026-12-01', cost: 300 },
        ]);
        await mirrorGetResponse(store, { method: 'get', url: '/api/v1/lab-orders' }, [
            { id: 1, patient_id: 10, laboratory_id: 5, status: 'pending', order_date: '2026-12-01T08:00:00' },
            { id: 2, patient_id: 11, laboratory_id: 6, status: 'delivered', order_date: '2026-11-28T08:00:00' },
        ]);
        await mirrorGetResponse(store, { method: 'get', url: '/api/v1/next-visit-requests' }, [
            { id: 1, patient_id: 10, status: 'pending' },
            { id: 2, patient_id: 11, status: 'scheduled' },
        ]);
        return store;
    }

    it('filters payments by patient, file number, doctor, dates and search, with skip/limit', async () => {
        const store = await seededFinance();
        expect((await queryMirrorPayments(store, { patient_id: 10 })).data.map((p) => p.id)).toEqual([3, 1]);
        expect((await queryMirrorPayments(store, { file_number: 11 })).data.map((p) => p.id)).toEqual([2]);
        expect((await queryMirrorPayments(store, { doctor_id: 3 })).data.map((p) => p.id)).toEqual([3]);
        expect((await queryMirrorPayments(store, { start_date: '2026-12-01' })).data.map((p) => p.id)).toEqual([3, 2]);
        expect((await queryMirrorPayments(store, { end_date: '2026-11-30' })).data.map((p) => p.id)).toEqual([1]);
        expect((await queryMirrorPayments(store, { search: 'cleaning' })).data.map((p) => p.id)).toEqual([3]);
        expect((await queryMirrorPayments(store, { search: 'mona' })).data.map((p) => p.id)).toEqual([2]);
        expect((await queryMirrorPayments(store, { skip: 1, limit: 1 })).data.map((p) => p.id)).toEqual([2]);
        expect((await queryMirrorPayments(store, { payment_id: 2 })).data.map((p) => p.id)).toEqual([2]);
    });

    it('filters expenses by search, category and dates', async () => {
        const store = await seededFinance();
        expect((await queryMirrorExpenses(store, { category: 'Supplies' })).data.map((e) => e.id)).toEqual([1]);
        expect((await queryMirrorExpenses(store, { search: 'electr' })).data.map((e) => e.id)).toEqual([2]);
        expect((await queryMirrorExpenses(store, { start_date: '2026-12-01' })).data.map((e) => e.id)).toEqual([2]);
        expect((await queryMirrorExpenses(store, { skip: 1, limit: 1 })).data.map((e) => e.id)).toEqual([1]);
    });

    it('filters lab orders by patient, laboratory and status', async () => {
        const store = await seededFinance();
        expect((await queryMirrorLabOrders(store, { patient_id: 10 })).data.map((o) => o.id)).toEqual([1]);
        expect((await queryMirrorLabOrders(store, { status: 'delivered' })).data.map((o) => o.id)).toEqual([2]);
        expect((await queryMirrorLabOrders(store, { laboratory_id: 5 })).data.map((o) => o.id)).toEqual([1]);
    });

    it('filters next-visit requests by status', async () => {
        const store = await seededFinance();
        expect((await queryMirrorNextVisitRequests(store, { status: 'pending' })).data.map((r) => r.id)).toEqual([1]);
        expect((await queryMirrorNextVisitRequests(store, { status: 'all' })).data.map((r) => r.id)).toEqual([2, 1]);
    });

    it('returns null for every filtered read when the mirror was never seeded', async () => {
        const store = await freshStore();
        expect(await queryMirrorPayments(store, {})).toBeNull();
        expect(await queryMirrorExpenses(store, {})).toBeNull();
        expect(await queryMirrorLabOrders(store, {})).toBeNull();
        expect(await queryMirrorNextVisitRequests(store, {})).toBeNull();
    });
});

describe('getMirrorDirectoryPage — directory fallback shape', () => {
    it('returns the mirrored list as a page with _pagination (no more pages) and offline flags', async () => {
        const store = await freshStore();
        await mirrorGetResponse(store, { method: 'get', url: '/api/v1/patients' }, [
            { id: 1, name: 'Ahmed', phone: '010' },
            { id: 2, name: 'Mona', phone: '011' },
        ]);
        const res = await getMirrorDirectoryPage(store, { q: '', limit: 30 });
        expect(Array.isArray(res.data)).toBe(true);
        expect(res.data).toHaveLength(2);
        expect(res.data._pagination).toEqual({ next_cursor: null, has_more: false, limit: 30 });
        expect(res.data._offlineCached).toBe(true);
    });

    it('searches offline when q is set', async () => {
        const store = await freshStore();
        await mirrorGetResponse(store, { method: 'get', url: '/api/v1/patients' }, [
            { id: 1, name: 'Ahmed', phone: '010' },
            { id: 2, name: 'Mona', phone: '011' },
        ]);
        const res = await getMirrorDirectoryPage(store, { q: 'mona', limit: 30 });
        expect(res.data.map((p) => p.id)).toEqual([2]);
        expect(res.data._pagination.has_more).toBe(false);
    });

    it('returns null when never seeded', async () => {
        const store = await freshStore();
        expect(await getMirrorDirectoryPage(store, { q: '' })).toBeNull();
    });
});

describe('isMirrorStale — TTL', () => {
    it('treats entries older than 24h as stale', () => {
        expect(isMirrorStale(Date.now())).toBe(false);
        expect(isMirrorStale(Date.now() - MIRROR_TTL_MS - 1000)).toBe(true);
        expect(isMirrorStale(null)).toBe(true);
        expect(isMirrorStale(0)).toBe(true);
    });
});

describe('PR #391 M1 — reconcile full collections on pull (server deletes)', () => {
    it('removes records absent from the server response (full list)', async () => {
        const store = await freshStore();
        // Next-visit-requests are a genuinely full list — unlike /patients,
        // /payments, /expenses and /appointments, whose backend GETs default
        // to limit=100 and must never delete-reconcile (see below).
        await mirrorGetResponse(store, { method: 'get', url: '/api/v1/next-visit-requests' }, [
            { id: 1, patient_id: 1 },
            { id: 2, patient_id: 2 },
            { id: 3, patient_id: 3 },
        ]);
        expect((await getMirrorList(store, MIRROR_NEXT_VISIT_REQUESTS_STORE)).data).toHaveLength(3);
        // Request 2 was deleted on the server; the pull no longer lists it.
        await mirrorGetResponse(store, { method: 'get', url: '/api/v1/next-visit-requests' }, [
            { id: 1, patient_id: 1 },
            { id: 3, patient_id: 3 },
        ]);
        const list = await getMirrorList(store, MIRROR_NEXT_VISIT_REQUESTS_STORE);
        expect(list.data.map((p) => p.id).sort()).toEqual([1, 3]);
        expect(await store.getMirror(MIRROR_NEXT_VISIT_REQUESTS_STORE, '2')).toBeNull();
    });

    it('never delete-reconciles GET /api/v1/appointments (default limit=100)', async () => {
        const store = await freshStore();
        // Backend read_appointments defaults to limit=100 (skip=0, no
        // cursor), so an unfiltered pull only carries the first 100.
        await mirrorGetResponse(store, { method: 'get', url: '/api/v1/appointments' }, [
            { id: 1, patient_id: 1 },
            { id: 2, patient_id: 2 },
            { id: 101, patient_id: 101 },
        ]);
        expect(await store.getMirror(MIRROR_APPOINTMENTS_STORE, '101')).not.toBeNull();
        await mirrorGetResponse(store, { method: 'get', url: '/api/v1/appointments' }, [
            { id: 1, patient_id: 1 },
            { id: 2, patient_id: 2 },
        ]);
        // Appointment 101 was NOT deleted on the server — it was just
        // past the first page. The mirror must keep it.
        expect(await store.getMirror(MIRROR_APPOINTMENTS_STORE, '101')).not.toBeNull();
    });

    it('never delete-reconciles GET /api/v1/patients (default limit=100)', async () => {
        const store = await freshStore();
        // The directory walk fetched patient 101 into the same store;
        // an unfiltered /patients pull only carries the first page.
        await mirrorGetResponse(store, { method: 'get', url: '/api/v1/patients/directory' }, [
            { id: 1, name: 'A' },
            { id: 2, name: 'B' },
            { id: 101, name: 'Older' },
        ]);
        expect(await store.getMirror(MIRROR_PATIENTS_STORE, '101')).not.toBeNull();
        await mirrorGetResponse(store, { method: 'get', url: '/api/v1/patients' }, [
            { id: 1, name: 'A' },
            { id: 2, name: 'B' },
        ]);
        // Patient 101 was NOT deleted on the server — they were just
        // past the first page. The mirror must keep them.
        expect(await store.getMirror(MIRROR_PATIENTS_STORE, '101')).not.toBeNull();
    });

    it('never delete-reconciles GET /api/v1/payments or /api/v1/expenses (default limit=100)', async () => {
        const store = await freshStore();
        await mirrorGetResponse(store, { method: 'get', url: '/api/v1/payments' }, [
            { id: 1, patient_id: 1, amount: 10 },
            { id: 99, patient_id: 9, amount: 90 },
        ]);
        await mirrorGetResponse(store, { method: 'get', url: '/api/v1/payments' }, [
            { id: 1, patient_id: 1, amount: 10 },
        ]);
        expect(await store.getMirror(MIRROR_PAYMENTS_STORE, '99')).not.toBeNull();
    });

    it('never reconciles away a pending local write', async () => {
        const store = await freshStore();
        const { buildOutboxItem } = await import('./queueable');
        const { applyQueuedWriteToMirror } = await import('./mirror');
        const item = buildOutboxItem({ method: 'post', url: '/api/v1/patients', data: { name: 'Offline' } }, { id: 'q-m1-1' });
        await store.enqueueOutbox(item);
        await applyQueuedWriteToMirror(store, item);
        // The server has never seen this patient — a pull must not delete the pending record.
        await mirrorGetResponse(store, { method: 'get', url: '/api/v1/patients' }, [{ id: 1, name: 'A' }]);
        const record = await store.getMirror(MIRROR_PATIENTS_STORE, 'offline:q-m1-1');
        expect(record).not.toBeNull();
        expect(record.data._pending).toBe(true);
    });

    it('does not reconcile filtered or paginated responses', async () => {
        const store = await freshStore();
        await mirrorGetResponse(store, { method: 'get', url: '/api/v1/payments' }, [
            { id: 1, patient_id: 1, amount: 10 },
            { id: 2, patient_id: 2, amount: 20 },
        ]);
        // A filtered pull (patient 1 only) must not delete patient 2's payment.
        await mirrorGetResponse(store, { method: 'get', url: '/api/v1/payments', params: { patient_id: 1 } }, [
            { id: 1, patient_id: 1, amount: 10 },
        ]);
        expect(await store.getMirror(MIRROR_PAYMENTS_STORE, '2')).not.toBeNull();
    });
});

describe('PR #391 H6 — temp ids survive mirror reads', () => {
    it('queryMirrorPayments finds payments of an offline-created patient (string ids, no NaN)', async () => {
        const store = await freshStore();
        await mirrorGetResponse(store, { method: 'get', url: '/api/v1/payments' }, [
            { id: 'offline:q-pay-1', patient_id: 'offline:q-p1', amount: 100 },
            { id: 5, patient_id: 42, amount: 200 },
        ]);
        const temp = await queryMirrorPayments(store, { patient_id: 'offline:q-p1' });
        expect(temp.data).toHaveLength(1);
        expect(temp.data[0].id).toBe('offline:q-pay-1');
        const real = await queryMirrorPayments(store, { patient_id: 42 });
        expect(real.data).toHaveLength(1);
        expect(real.data[0].id).toBe(5);
    });

    it('queryMirrorLabOrders finds lab orders of an offline-created patient', async () => {
        const store = await freshStore();
        await mirrorGetResponse(store, { method: 'get', url: '/api/v1/lab-orders' }, [
            { id: 'offline:q-lab-1', patient_id: 'offline:q-p1', status: 'pending' },
        ]);
        const found = await queryMirrorLabOrders(store, { patient_id: 'offline:q-p1' });
        expect(found.data).toHaveLength(1);
    });

    it('a queued create writes its mirrorMeta so per-patient reads find it', async () => {
        const store = await freshStore();
        const { buildOutboxItem } = await import('./queueable');
        const { applyQueuedWriteToMirror } = await import('./mirror');
        // A treatment created offline for an offline-created patient.
        const item = buildOutboxItem(
            { method: 'post', url: '/api/v1/treatments', data: { patient_id: 'offline:q-p9', procedure: 'filling' } },
            { id: 'q-h6-1' },
        );
        await store.enqueueOutbox(item);
        const applied = await applyQueuedWriteToMirror(store, item);
        expect(applied.applied).toBe(true);
        const treatments = await getMirrorPatientRecords(store, MIRROR_TREATMENTS_STORE, 'offline:q-p9');
        expect(treatments).not.toBeNull();
        expect(treatments.data).toHaveLength(1);
        expect(treatments.data[0]._pending).toBe(true);
    });
});

describe('PR #391 C3 — isTransientReadError', () => {
    it('falls back only on network/5xx errors, never on 4xx', async () => {
        const { isTransientReadError } = await import('./mirror');
        expect(isTransientReadError(new Error('Network Error'))).toBe(true);
        expect(isTransientReadError({ response: { status: 500 } })).toBe(true);
        expect(isTransientReadError({ response: { status: 502 } })).toBe(true);
        expect(isTransientReadError({ response: { status: 401 } })).toBe(false);
        expect(isTransientReadError({ response: { status: 403 } })).toBe(false);
        expect(isTransientReadError({ response: { status: 404 } })).toBe(false);
        expect(isTransientReadError({ response: { status: 422 } })).toBe(false);
    });
});
