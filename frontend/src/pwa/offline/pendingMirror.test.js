import { describe, expect, it } from 'vitest';
import { createOfflineStore, MemoryOfflineBackend, MIRROR_PATIENTS_STORE, MIRROR_APPOINTMENTS_STORE, MIRROR_PAYMENTS_STORE, MIRROR_STOCK_STORE, MIRROR_TREATMENTS_STORE, MIRROR_TOOTH_STATUS_STORE, MIRROR_CARE_SESSIONS_STORE, MIRROR_CLINICAL_WORK_ITEMS_STORE, MIRROR_CLINICAL_PLANS_STORE, MIRROR_LAB_ORDERS_STORE } from './offlineDb';
import { buildOutboxItem } from './queueable';
import {
    mirrorGetResponse,
    getMirrorList,
    getMirrorRecord,
    getMirrorPatientValue,
    queryMirrorPayments,
    applyQueuedWriteToMirror,
    confirmPendingMirrorWrite,
    revertPendingMirrorWrite,
    removePendingMirrorForQueue,
    resolveWriteTarget,
} from './mirror';

async function makeStore() {
    return createOfflineStore({ backend: new MemoryOfflineBackend() });
}

async function seed(store, url, data) {
    expect(await mirrorGetResponse(store, { method: 'get', url }, data)).toBe(true);
}

/**
 * Mimic the apiClient adapter: build the outbox item, enqueue it
 * durably, apply it to the mirror, persist the mirrorBefore snapshot.
 */
async function queueOffline(store, config, id) {
    const item = buildOutboxItem(config, { id, createdAt: 1000 });
    expect(item).not.toBeNull();
    return queueOfflineItem(store, item);
}

async function queueOfflineItem(store, item) {
    const saved = await store.enqueueOutbox(item);
    const applied = await applyQueuedWriteToMirror(store, saved);
    if (applied && applied.mirrorBefore !== undefined) {
        return store.updateOutbox(saved.id, { mirrorBefore: applied.mirrorBefore });
    }
    return saved;
}

/**
 * Enqueue a literal item, bypassing classifyWrite. Used only for the
 * stock test below: POST /inventory/receive and /consume are no longer
 * queueable (PR #391 H4 follow-up — no backend @idempotent), but
 * applyQueuedWriteToMirror still handles them if one ever reaches the
 * mirror, so the stock arithmetic stays covered here. Queueability
 * itself is asserted in queueable.test.js.
 */
async function queueOfflineRaw(store, item) {
    return queueOfflineItem(store, item);
}

describe('applyQueuedWriteToMirror — creates appear immediately, marked pending', () => {
    it('a queued patient create appears in the mirrored list with _pending and the temp id', async () => {
        const store = await makeStore();
        await seed(store, '/api/v1/patients', [{ id: 1, name: 'Sara', phone: '011' }]);
        const item = await queueOffline(store, { method: 'post', url: '/api/v1/patients', data: { name: 'Ahmed', phone: '010' } }, 'q-patient-1');
        expect(item.tempId).toBe('offline:q-patient-1');

        const list = await getMirrorList(store, MIRROR_PATIENTS_STORE);
        expect(list.data.map((p) => p.name)).toContain('Ahmed');
        const pending = list.data.find((p) => p.id === 'offline:q-patient-1');
        expect(pending).toMatchObject({ name: 'Ahmed', phone: '010', _pending: true, _queueId: 'q-patient-1', _pendingKind: 'create' });
        // A create writes no mirrorBefore (nothing existed to restore).
        expect(item.mirrorBefore).toBeNull();
    });

    it('a queued payment create is visible to the filtered payments read', async () => {
        const store = await makeStore();
        await seed(store, '/api/v1/payments', [{ id: 1, patient_id: 4, amount: 50 }]);
        await queueOffline(store, { method: 'post', url: '/api/v1/payments', data: { patient_id: 4, amount: 200 } }, 'q-pay-1');
        const result = await queryMirrorPayments(store, { patient_id: 4 });
        expect(result.data.map((p) => p.amount)).toEqual(expect.arrayContaining([50, 200]));
        expect(result.data.find((p) => p.amount === 200)._pending).toBe(true);
    });

    it('a bulk findings create makes one temp record per element', async () => {
        const store = await makeStore();
        await seed(store, '/api/v1/patients/4/clinical-work-items', []);
        await queueOffline(store, {
            method: 'post',
            url: '/api/v1/patients/4/clinical-findings/bulk',
            data: { items: [{ tooth_number: 16, finding: 'caries' }, { tooth_number: 17, finding: 'pain' }] },
        }, 'q-bulk-1');
        const records = await store.listMirror(MIRROR_CLINICAL_WORK_ITEMS_STORE);
        expect(records.map((r) => r.key).sort()).toEqual(['4:offline:q-bulk-1:0', '4:offline:q-bulk-1:1']);
        expect(records.every((r) => r.data._pending === true)).toBe(true);
    });

    it('a lab order create carries the patient id into the mirror', async () => {
        const store = await makeStore();
        await seed(store, '/api/v1/lab-orders', []);
        await queueOffline(store, { method: 'post', url: '/api/v1/lab-orders', data: { patient_id: 4, laboratory_id: 2, work_type: 'Crown' } }, 'q-lab-1');
        const records = await store.listMirror(MIRROR_LAB_ORDERS_STORE);
        expect(records).toHaveLength(1);
        expect(records[0].data).toMatchObject({ patient_id: 4, work_type: 'Crown', _pending: true });
    });
});

describe('applyQueuedWriteToMirror — updates and deletes', () => {
    it('a queued patient update merges over the stored record and keeps a revert snapshot', async () => {
        const store = await makeStore();
        await seed(store, '/api/v1/patients', [{ id: 4, name: 'Ahmed', phone: '010' }]);
        const item = await queueOffline(store, { method: 'put', url: '/api/v1/patients/4', data: { phone: '012' } }, 'q-upd-1');
        const record = await store.getMirror(MIRROR_PATIENTS_STORE, '4');
        expect(record.data).toMatchObject({ name: 'Ahmed', phone: '012', _pending: true, _pendingKind: 'update' });
        expect(item.mirrorBefore).toMatchObject({ key: '4', data: { id: 4, name: 'Ahmed', phone: '010' } });
    });

    it('an appointment status change updates only the status field', async () => {
        const store = await makeStore();
        await seed(store, '/api/v1/appointments', [{ id: 5, patient_id: 4, status: 'scheduled', date_time: '2026-12-03T10:00' }]);
        await queueOffline(store, { method: 'put', url: '/api/v1/appointments/5/status?status=completed', data: null }, 'q-status-1');
        const record = await store.getMirror(MIRROR_APPOINTMENTS_STORE, '5');
        expect(record.data).toMatchObject({ status: 'completed', date_time: '2026-12-03T10:00', _pending: true });
    });

    it('an update of a record the device never fetched invents no shell record', async () => {
        const store = await makeStore();
        const item = buildOutboxItem({ method: 'put', url: '/api/v1/patients/99', data: { phone: '012' } }, { id: 'q-ghost-1' });
        const applied = await applyQueuedWriteToMirror(store, item);
        expect(applied.applied).toBe(false);
        expect(applied.mirrorBefore).toBeUndefined();
        expect(await store.getMirror(MIRROR_PATIENTS_STORE, '99')).toBeNull();
    });

    it('a queued delete removes the record and a later server refresh does not resurrect it', async () => {
        const store = await makeStore();
        await seed(store, '/api/v1/patients', [{ id: 4, name: 'Ahmed' }, { id: 5, name: 'Sara' }]);
        const item = await queueOffline(store, { method: 'delete', url: '/api/v1/patients/4', data: null }, 'q-del-1');
        expect(await store.getMirror(MIRROR_PATIENTS_STORE, '4')).toBeNull();
        expect(item.mirrorBefore).toMatchObject({ key: '4', data: { id: 4, name: 'Ahmed' } });

        // The server still has patient 4 (the delete has not synced):
        // a refresh must not bring it back.
        await mirrorGetResponse(store, { method: 'get', url: '/api/v1/patients' }, [{ id: 4, name: 'Ahmed' }, { id: 5, name: 'Sara' }]);
        expect(await store.getMirror(MIRROR_PATIENTS_STORE, '4')).toBeNull();
        expect(await store.getMirror(MIRROR_PATIENTS_STORE, '5')).not.toBeNull();
    });

    it('a server refresh never overwrites a pending update', async () => {
        const store = await makeStore();
        await seed(store, '/api/v1/patients', [{ id: 4, name: 'Ahmed', phone: '010' }]);
        await queueOffline(store, { method: 'put', url: '/api/v1/patients/4', data: { phone: '012' } }, 'q-upd-2');
        // A refetch returns the OLD server values (the update has not synced).
        await mirrorGetResponse(store, { method: 'get', url: '/api/v1/patients' }, [{ id: 4, name: 'Ahmed', phone: '010' }]);
        const record = await store.getMirror(MIRROR_PATIENTS_STORE, '4');
        expect(record.data.phone).toBe('012');
        expect(record.data._pending).toBe(true);
    });
});

describe('applyQueuedWriteToMirror — tooth status, stock, sessions, plans', () => {
    it('a tooth-status write updates the pending entry in the per-patient value', async () => {
        const store = await makeStore();
        await seed(store, '/api/v1/patients/4/tooth_status', [{ tooth_number: 16, condition: 'Healthy' }, { tooth_number: 17, condition: 'Healthy' }]);
        await queueOffline(store, { method: 'post', url: '/api/v1/treatments/tooth_status', data: { patient_id: 4, tooth_number: 16, condition: 'Decayed' } }, 'q-tooth-1');
        const value = await getMirrorPatientValue(store, MIRROR_TOOTH_STATUS_STORE, 4);
        expect(value.data.find((t) => t.tooth_number === 16)).toMatchObject({ condition: 'Decayed', _pending: true });
        expect(value.data.find((t) => t.tooth_number === 17).condition).toBe('Healthy');

        // A server refresh keeps the pending tooth entry.
        await mirrorGetResponse(store, { method: 'get', url: '/api/v1/patients/4/tooth_status' }, [{ tooth_number: 16, condition: 'Healthy' }, { tooth_number: 17, condition: 'Healthy' }]);
        const refreshed = await getMirrorPatientValue(store, MIRROR_TOOTH_STATUS_STORE, 4);
        expect(refreshed.data.find((t) => t.tooth_number === 16).condition).toBe('Decayed');
    });

    it('stock receive/consume adjust total_quantity (floored at zero)', async () => {
        const store = await makeStore();
        await seed(store, '/api/v1/inventory/stock', [{ material_id: 3, material_name: 'Composite', total_quantity: 10, batches_count: 2 }]);
        // Raw items (see queueOfflineRaw): receive/consume are no
        // longer queueable, but the mirror arithmetic is still live
        // code and stays covered.
        await queueOfflineRaw(store, {
            id: 'q-recv-1', createdAt: 1000, method: 'POST', url: '/api/v1/inventory/receive',
            headers: {}, body: { material_id: 3, warehouse_id: 1, quantity: 5, batch: { batch_number: 'B1' } }, bodyKind: 'json',
            label: 'receive', entityKind: 'stock', entityId: null,
            status: 'pending', retryCount: 0, lastError: null, failedAt: null,
            tempId: null, dependsOn: [], tenantId: 7, userId: 2,
        });
        let record = await store.getMirror(MIRROR_STOCK_STORE, '3');
        expect(record.data).toMatchObject({ total_quantity: 15, batches_count: 3, _pending: true });

        await queueOfflineRaw(store, {
            id: 'q-cons-1', createdAt: 1000, method: 'POST', url: '/api/v1/inventory/consume',
            headers: {}, body: [{ material_id: 3, quantity: 20 }], bodyKind: 'json',
            label: 'consume', entityKind: 'stock', entityId: null,
            status: 'pending', retryCount: 0, lastError: null, failedAt: null,
            tempId: null, dependsOn: [], tenantId: 7, userId: 2,
        });
        record = await store.getMirror(MIRROR_STOCK_STORE, '3');
        expect(record.data.total_quantity).toBe(0);
    });

    it('a care-session start, step append and finish all reflect in the session record', async () => {
        const store = await makeStore();
        await seed(store, '/api/v1/patients/4/care-sessions', [{ id: 8, status: 'active', steps: [] }]);
        await queueOffline(store, { method: 'post', url: '/api/v1/patients/4/care-sessions/8/steps', data: { title: 'Anaesthesia' } }, 'q-step-1');
        let record = await store.getMirror(MIRROR_CARE_SESSIONS_STORE, '4:8');
        expect(record.data.steps).toHaveLength(1);
        expect(record.data.steps[0]).toMatchObject({ title: 'Anaesthesia', _pending: true });
        expect(record.data._pending).toBe(true);

        await queueOffline(store, { method: 'post', url: '/api/v1/patients/4/care-sessions/8/finish', data: { notes: 'done' } }, 'q-finish-1');
        record = await store.getMirror(MIRROR_CARE_SESSIONS_STORE, '4:8');
        expect(record.data).toMatchObject({ notes: 'done', status: 'active' });
        expect(record.data.steps).toHaveLength(1);
    });

    it('a clinical-plan phase add and reorder reflect in the plan record', async () => {
        const store = await makeStore();
        await seed(store, '/api/v1/patients/4/clinical-plans', [{ id: 2, phases: [{ id: 3, name: 'A' }, { id: 2, name: 'B' }] }]);
        await queueOffline(store, { method: 'post', url: '/api/v1/patients/4/clinical-plans/2/phases', data: { name: 'C' } }, 'q-phase-1');
        let record = await store.getMirror(MIRROR_CLINICAL_PLANS_STORE, '4:2');
        expect(record.data.phases).toHaveLength(3);
        expect(record.data.phases[2]).toMatchObject({ name: 'C', _pending: true });

        await queueOffline(store, { method: 'post', url: '/api/v1/patients/4/clinical-plans/2/phases/reorder', data: { phase_ids: [2, 3] } }, 'q-reorder-1');
        record = await store.getMirror(MIRROR_CLINICAL_PLANS_STORE, '4:2');
        expect(record.data.phases.map((p) => p.id)).toEqual([2, 3, 'offline:q-phase-1']);
    });

    it('a treatment update by bare id finds the patient-scoped record', async () => {
        const store = await makeStore();
        await seed(store, '/api/v1/patients/4/treatments', [{ id: 9, patient_id: 4, notes: 'old' }]);
        await queueOffline(store, { method: 'put', url: '/api/v1/treatments/9', data: { notes: 'new' } }, 'q-trt-1');
        const record = await store.getMirror(MIRROR_TREATMENTS_STORE, '4:9');
        expect(record.data).toMatchObject({ notes: 'new', _pending: true });
    });

    it('writes with no mirror store queue fine but change nothing locally', async () => {
        const store = await makeStore();
        const item = buildOutboxItem({ method: 'put', url: '/api/v1/settings/tenant', data: { name: 'Clinic' } }, { id: 'q-settings-1' });
        expect(resolveWriteTarget(item)).toBeNull();
        expect((await applyQueuedWriteToMirror(store, item)).applied).toBe(false);
    });
});

describe('confirmPendingMirrorWrite — sync confirmation replaces the pending entry', () => {
    it('a confirmed create replaces the temp record with the server record', async () => {
        const store = await makeStore();
        await seed(store, '/api/v1/patients', []);
        const item = await queueOffline(store, { method: 'post', url: '/api/v1/patients', data: { name: 'Ahmed', phone: '010' } }, 'q-c-1');
        expect(await confirmPendingMirrorWrite(store, item, { id: 42, name: 'Ahmed', phone: '010' })).toBe(true);
        expect(await store.getMirror(MIRROR_PATIENTS_STORE, 'offline:q-c-1')).toBeNull();
        const record = await store.getMirror(MIRROR_PATIENTS_STORE, '42');
        expect(record.data).toEqual({ id: 42, name: 'Ahmed', phone: '010' });
        expect(record.data._pending).toBeUndefined();
    });

    it('a confirmed create with no usable server id drops the temp record (next GET refetches)', async () => {
        const store = await makeStore();
        await seed(store, '/api/v1/payments', []);
        const item = await queueOffline(store, { method: 'post', url: '/api/v1/payments', data: { patient_id: 4, amount: 100 } }, 'q-c-2');
        expect(await confirmPendingMirrorWrite(store, item, { success: true })).toBe(true);
        expect(await store.getMirror(MIRROR_PAYMENTS_STORE, 'offline:q-c-2')).toBeNull();
    });

    it('a confirmed update strips the pending flags and merges the server record', async () => {
        const store = await makeStore();
        await seed(store, '/api/v1/patients', [{ id: 4, name: 'Ahmed', phone: '010' }]);
        const item = await queueOffline(store, { method: 'put', url: '/api/v1/patients/4', data: { phone: '012' } }, 'q-c-3');
        expect(await confirmPendingMirrorWrite(store, item, { id: 4, name: 'Ahmed', phone: '012', updated_at: '2026-12-02' })).toBe(true);
        const record = await store.getMirror(MIRROR_PATIENTS_STORE, '4');
        expect(record.data).toMatchObject({ phone: '012', updated_at: '2026-12-02' });
        expect(record.data._pending).toBeUndefined();
        expect(record.data._queueId).toBeUndefined();
    });

    it('a confirmed delete clears the tombstone so the next refresh stays correct', async () => {
        const store = await makeStore();
        await seed(store, '/api/v1/patients', [{ id: 4, name: 'Ahmed' }]);
        const item = await queueOffline(store, { method: 'delete', url: '/api/v1/patients/4', data: null }, 'q-c-4');
        expect(await confirmPendingMirrorWrite(store, item, { id: 4 })).toBe(true);
        // After the delete synced, a refresh that still lists 4 (stale
        // server read) is trusted again — the tombstone is gone.
        await mirrorGetResponse(store, { method: 'get', url: '/api/v1/patients' }, [{ id: 4, name: 'Ahmed' }]);
        expect(await store.getMirror(MIRROR_PATIENTS_STORE, '4')).not.toBeNull();
    });

    it('a confirmed nested append strips pending flags from the parent and the sub-item', async () => {
        const store = await makeStore();
        await seed(store, '/api/v1/patients/4/care-sessions', [{ id: 8, status: 'active', steps: [] }]);
        const item = await queueOffline(store, { method: 'post', url: '/api/v1/patients/4/care-sessions/8/steps', data: { title: 'X' } }, 'q-c-5');
        expect(await confirmPendingMirrorWrite(store, item, { id: 21, title: 'X' })).toBe(true);
        const record = await store.getMirror(MIRROR_CARE_SESSIONS_STORE, '4:8');
        expect(record.data._pending).toBeUndefined();
        expect(record.data.steps[0]._pending).toBeUndefined();
        expect(record.data.steps[0].title).toBe('X');
    });
});

describe('revertPendingMirrorWrite / removePendingMirrorForQueue — discard and collapse restore exactly', () => {
    it('reverting a discarded update restores the previous values', async () => {
        const store = await makeStore();
        await seed(store, '/api/v1/patients', [{ id: 4, name: 'Ahmed', phone: '010' }]);
        const item = await queueOffline(store, { method: 'put', url: '/api/v1/patients/4', data: { phone: '012' } }, 'q-r-1');
        expect(await revertPendingMirrorWrite(store, item)).toBe(true);
        const record = await store.getMirror(MIRROR_PATIENTS_STORE, '4');
        expect(record.data).toEqual({ id: 4, name: 'Ahmed', phone: '010' });
    });

    it('reverting a discarded create removes the temp record', async () => {
        const store = await makeStore();
        await seed(store, '/api/v1/patients', []);
        const item = await queueOffline(store, { method: 'post', url: '/api/v1/patients', data: { name: 'Ahmed' } }, 'q-r-2');
        expect(await revertPendingMirrorWrite(store, item)).toBe(true);
        expect(await store.getMirror(MIRROR_PATIENTS_STORE, 'offline:q-r-2')).toBeNull();
    });

    it('reverting a discarded delete restores the record and clears the tombstone', async () => {
        const store = await makeStore();
        await seed(store, '/api/v1/patients', [{ id: 4, name: 'Ahmed' }]);
        const item = await queueOffline(store, { method: 'delete', url: '/api/v1/patients/4', data: null }, 'q-r-3');
        expect(await revertPendingMirrorWrite(store, item)).toBe(true);
        expect(await store.getMirror(MIRROR_PATIENTS_STORE, '4')).not.toBeNull();
        await mirrorGetResponse(store, { method: 'get', url: '/api/v1/patients' }, [{ id: 4, name: 'Ahmed' }]);
        expect(await store.getMirror(MIRROR_PATIENTS_STORE, '4')).not.toBeNull();
    });

    it('removePendingMirrorForQueue drops a nested sub-item without deleting its parent', async () => {
        const store = await makeStore();
        await seed(store, '/api/v1/patients/4/care-sessions', [{ id: 8, status: 'active', steps: [{ id: 1, title: 'Old' }] }]);
        await queueOffline(store, { method: 'post', url: '/api/v1/patients/4/care-sessions/8/steps', data: { title: 'New' } }, 'q-r-4');
        expect(await removePendingMirrorForQueue(store, 'q-r-4')).toBeGreaterThan(0);
        const record = await store.getMirror(MIRROR_CARE_SESSIONS_STORE, '4:8');
        expect(record.data.steps).toEqual([{ id: 1, title: 'Old' }]);
        expect(record.data._pending).toBeUndefined();
    });

    it('getMirrorRecord serves a pending create by its temp id', async () => {
        const store = await makeStore();
        await seed(store, '/api/v1/patients', []);
        await queueOffline(store, { method: 'post', url: '/api/v1/patients', data: { name: 'Ahmed' } }, 'q-r-5');
        const record = await getMirrorRecord(store, MIRROR_PATIENTS_STORE, 'offline:q-r-5');
        expect(record.data).toMatchObject({ name: 'Ahmed', _pending: true });
    });
});
