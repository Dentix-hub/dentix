import { describe, expect, it } from 'vitest';
import { createOfflineStore, MemoryOfflineBackend, MIRROR_PATIENTS_STORE, MIRROR_PAYMENTS_STORE } from './offlineDb';
import {
    buildOutboxItem,
    collapseEnqueue,
    resolveDependentsAfterConfirm,
    discardOutboxItem,
} from './queueable';
import { applyQueuedWriteToMirror } from './mirror';

async function makeStore() {
    return createOfflineStore({ backend: new MemoryOfflineBackend() });
}

/** Enqueue an item the way the apiClient adapter does (minus the mirror apply). */
async function enqueue(store, config, id) {
    const item = buildOutboxItem(config, { id, createdAt: 1000 });
    expect(item).not.toBeNull();
    return store.enqueueOutbox(item);
}

/**
 * Enqueue a literal item, bypassing classifyWrite. Used only for routes
 * that are no longer queueable (PR #391 H4 follow-up: POST
 * /accounting/salaries has no backend @idempotent) — the resolver must
 * still handle such an item if one is already in the store, and this
 * test is about the resolver, not about queueability.
 */
async function enqueueRaw(store, item) {
    return store.enqueueOutbox(item);
}

describe('collapseEnqueue — create → update merges into one network call', () => {
    it('merges a PUT of a still-queued create into the create body', async () => {
        const store = await makeStore();
        const create = await enqueue(store, { method: 'post', url: '/api/v1/patients', data: { name: 'Ahmed', phone: '010' } }, 'q-merge-1');
        await applyQueuedWriteToMirror(store, create);

        const update = buildOutboxItem({ method: 'put', url: '/api/v1/patients/offline:q-merge-1', data: { phone: '012' } }, { id: 'q-merge-2' });
        const outcome = await collapseEnqueue(store, update);
        expect(outcome.action).toBe('merged');
        expect(outcome.item.id).toBe('q-merge-1');
        expect(outcome.item.body).toEqual({ name: 'Ahmed', phone: '012' });

        const items = await store.listOutbox();
        expect(items).toHaveLength(1);
        expect(items[0].body).toEqual({ name: 'Ahmed', phone: '012' });

        // The mirror record is rebuilt from the merged body.
        await applyQueuedWriteToMirror(store, outcome.item);
        const record = await store.getMirror(MIRROR_PATIENTS_STORE, 'offline:q-merge-1');
        expect(record.data).toMatchObject({ name: 'Ahmed', phone: '012', _pending: true });
    });

    it('does not merge when the update body is not a JSON object (stays a dependent item)', async () => {
        const store = await makeStore();
        await enqueue(store, { method: 'post', url: '/api/v1/patients', data: { name: 'Ahmed' } }, 'q-merge-3');
        const update = buildOutboxItem({ method: 'put', url: '/api/v1/patients/offline:q-merge-3', data: 'raw-text' }, { id: 'q-merge-4' });
        const outcome = await collapseEnqueue(store, update);
        expect(outcome.action).toBe('enqueue');
        expect(update.dependsOn).toEqual(['q-merge-3']);
    });
});

describe('collapseEnqueue — create → delete collapses to nothing', () => {
    it('removes the create and its dependents, and reverts their mirror records', async () => {
        const store = await makeStore();
        const create = await enqueue(store, { method: 'post', url: '/api/v1/patients', data: { name: 'Ahmed' } }, 'q-col-1');
        await applyQueuedWriteToMirror(store, create);
        const payment = await enqueue(store, { method: 'post', url: '/api/v1/payments', data: { patient_id: 'offline:q-col-1', amount: 100 } }, 'q-col-2');
        await applyQueuedWriteToMirror(store, payment);
        expect(await store.getMirror(MIRROR_PATIENTS_STORE, 'offline:q-col-1')).not.toBeNull();
        expect(await store.getMirror(MIRROR_PAYMENTS_STORE, 'offline:q-col-2')).not.toBeNull();

        const del = buildOutboxItem({ method: 'delete', url: '/api/v1/patients/offline:q-col-1', data: null }, { id: 'q-col-3' });
        const outcome = await collapseEnqueue(store, del);
        expect(outcome.action).toBe('collapsed');
        expect(outcome.removed.map((i) => i.id).sort()).toEqual(['q-col-1', 'q-col-2']);
        expect(await store.countOutbox()).toBe(0);
        expect(await store.getMirror(MIRROR_PATIENTS_STORE, 'offline:q-col-1')).toBeNull();
        expect(await store.getMirror(MIRROR_PAYMENTS_STORE, 'offline:q-col-2')).toBeNull();
    });

    it('a delete of a temp id whose create is already gone is a no-op collapse', async () => {
        const store = await makeStore();
        const del = buildOutboxItem({ method: 'delete', url: '/api/v1/patients/offline:q-gone', data: null }, { id: 'q-col-4' });
        const outcome = await collapseEnqueue(store, del);
        expect(outcome.action).toBe('collapsed');
        expect(await store.countOutbox()).toBe(0);
    });

    it('an update of a temp id whose create is gone is orphaned (never queued)', async () => {
        const store = await makeStore();
        const update = buildOutboxItem({ method: 'put', url: '/api/v1/patients/offline:q-gone', data: { phone: '010' } }, { id: 'q-col-5' });
        const outcome = await collapseEnqueue(store, update);
        expect(outcome.action).toBe('orphaned');
        expect(outcome.missingQueueId).toBe('q-gone');
        expect(await store.countOutbox()).toBe(0);
    });

    it('a dependent create whose prerequisite is gone is orphaned', async () => {
        const store = await makeStore();
        const payment = buildOutboxItem({ method: 'post', url: '/api/v1/payments', data: { patient_id: 'offline:q-gone', amount: 100 } }, { id: 'q-col-6' });
        expect(payment.dependsOn).toEqual(['q-gone']);
        const outcome = await collapseEnqueue(store, payment);
        expect(outcome.action).toBe('orphaned');
        expect(await store.countOutbox()).toBe(0);
    });

    it('independent writes and server-id writes pass through untouched', async () => {
        const store = await makeStore();
        const item = buildOutboxItem({ method: 'put', url: '/api/v1/patients/42', data: { phone: '010' } }, { id: 'q-col-7' });
        expect((await collapseEnqueue(store, item)).action).toBe('enqueue');
    });
});

describe('resolveDependentsAfterConfirm — temp ids become real server ids', () => {
    it('rewrites URL, body and params references and clears dependsOn', async () => {
        const store = await makeStore();
        const create = await enqueue(store, { method: 'post', url: '/api/v1/patients', data: { name: 'Ahmed' } }, 'q-dep-1');
        await enqueue(store, { method: 'post', url: '/api/v1/payments', data: { patient_id: 'offline:q-dep-1', amount: 100 } }, 'q-dep-2');
        await enqueue(store, { method: 'post', url: '/api/v1/patients/offline:q-dep-1/care-sessions', data: { notes: 'x' } }, 'q-dep-3');
        // The unrelated salary item is enqueued raw: POST
        // /accounting/salaries is no longer queueable (H4 follow-up),
        // but the resolver must leave an unrelated stored item alone.
        await enqueueRaw(store, {
            id: 'q-dep-4', createdAt: 1000, method: 'POST', url: '/api/v1/accounting/salaries',
            headers: {}, body: null, bodyKind: 'empty',
            params: { user_id: 2, month: '2026-12', amount: 1 },
            label: 'salary', entityKind: 'salary', entityId: null,
            status: 'pending', retryCount: 0, lastError: null, failedAt: null,
            tempId: null, dependsOn: [], tenantId: 7, userId: 2,
        });

        const result = await resolveDependentsAfterConfirm(store, create, { id: 42, name: 'Ahmed' });
        expect(result).toEqual({ resolved: 2, serverId: '42' });
        const items = await store.listOutbox();
        const payment = items.find((i) => i.id === 'q-dep-2');
        expect(payment.body).toEqual({ patient_id: 42, amount: 100 });
        expect(payment.dependsOn).toEqual([]);
        const session = items.find((i) => i.id === 'q-dep-3');
        expect(session.url).toBe('/api/v1/patients/42/care-sessions');
        expect(session.dependsOn).toEqual([]);
        // The unrelated salary item is untouched (its params survive as-is).
        const salary = items.find((i) => i.id === 'q-dep-4');
        expect(salary.params).toEqual({ user_id: 2, month: '2026-12', amount: 1 });
        expect(salary.dependsOn).toEqual([]);
    });

    it('rewrites nothing when the confirm carries no usable server id', async () => {
        const store = await makeStore();
        const create = await enqueue(store, { method: 'post', url: '/api/v1/patients', data: { name: 'Ahmed' } }, 'q-dep-5');
        await enqueue(store, { method: 'post', url: '/api/v1/payments', data: { patient_id: 'offline:q-dep-5', amount: 100 } }, 'q-dep-6');
        const result = await resolveDependentsAfterConfirm(store, create, { success: true });
        expect(result).toEqual({ resolved: 0, serverId: null });
        const [payment] = (await store.listOutbox()).filter((i) => i.id === 'q-dep-6');
        expect(payment.body.patient_id).toBe('offline:q-dep-5');
        expect(payment.dependsOn).toEqual(['q-dep-5']);
    });
});

describe('discardOutboxItem — user-initiated discard reverts the mirror', () => {
    it('discarding an update restores the previous mirror values', async () => {
        const store = await makeStore();
        const { mirrorGetResponse } = await import('./mirror');
        await mirrorGetResponse(store, { method: 'get', url: '/api/v1/patients' }, [{ id: 4, name: 'Ahmed', phone: '010' }]);
        const item = buildOutboxItem({ method: 'put', url: '/api/v1/patients/4', data: { phone: '012' } }, { id: 'q-dis-1' });
        await store.enqueueOutbox(item);
        const applied = await applyQueuedWriteToMirror(store, item);
        await store.updateOutbox(item.id, { mirrorBefore: applied.mirrorBefore });
        expect(await discardOutboxItem(store, 'q-dis-1')).toBe(true);
        expect(await store.countOutbox()).toBe(0);
        const record = await store.getMirror(MIRROR_PATIENTS_STORE, '4');
        expect(record.data).toEqual({ id: 4, name: 'Ahmed', phone: '010' });
    });

    it('discarding a create removes its temp mirror record', async () => {
        const store = await makeStore();
        const item = buildOutboxItem({ method: 'post', url: '/api/v1/patients', data: { name: 'Ahmed' } }, { id: 'q-dis-2' });
        await store.enqueueOutbox(item);
        const applied = await applyQueuedWriteToMirror(store, item);
        await store.updateOutbox(item.id, { mirrorBefore: applied.mirrorBefore });
        expect(await discardOutboxItem(store, 'q-dis-2')).toBe(true);
        expect(await store.getMirror(MIRROR_PATIENTS_STORE, 'offline:q-dis-2')).toBeNull();
    });

    it('discarding one of two updates to the same record leaves the mirror alone', async () => {
        const store = await makeStore();
        const { mirrorGetResponse } = await import('./mirror');
        await mirrorGetResponse(store, { method: 'get', url: '/api/v1/patients' }, [{ id: 4, name: 'Ahmed', phone: '010' }]);
        const first = buildOutboxItem({ method: 'put', url: '/api/v1/patients/4', data: { phone: '012' } }, { id: 'q-dis-3' });
        await store.enqueueOutbox(first);
        const appliedFirst = await applyQueuedWriteToMirror(store, first);
        await store.updateOutbox(first.id, { mirrorBefore: appliedFirst.mirrorBefore });
        const second = buildOutboxItem({ method: 'put', url: '/api/v1/patients/4', data: { phone: '013' } }, { id: 'q-dis-4' });
        await store.enqueueOutbox(second);
        const appliedSecond = await applyQueuedWriteToMirror(store, second);
        await store.updateOutbox(second.id, { mirrorBefore: appliedSecond.mirrorBefore });

        expect(await discardOutboxItem(store, 'q-dis-3')).toBe(true);
        // The second update still applies: the mirror keeps the latest value.
        const record = await store.getMirror(MIRROR_PATIENTS_STORE, '4');
        expect(record.data.phone).toBe('013');
        expect(await discardOutboxItem(store, 'no-such-id')).toBe(false);
    });

    it('queued items with dependencies survive a store reopen over the same backend (simulated restart)', async () => {
        const backend = new MemoryOfflineBackend();
        const storeA = await createOfflineStore({ backend });
        await enqueue(storeA, { method: 'post', url: '/api/v1/patients', data: { name: 'Ahmed' } }, 'q-restart-1');
        await enqueue(storeA, { method: 'post', url: '/api/v1/payments', data: { patient_id: 'offline:q-restart-1', amount: 100 } }, 'q-restart-2');

        const storeB = await createOfflineStore({ backend });
        const items = await storeB.listOutbox();
        expect(items.map((i) => i.id)).toEqual(['q-restart-1', 'q-restart-2']);
        expect(items[1].dependsOn).toEqual(['q-restart-1']);
        expect(items[0].tempId).toBe('offline:q-restart-1');
    });
});

describe('PR #391 H3 — sub-resource writes must NOT collapse the parent create', () => {
    it('a PUT on /patients/offline:q1/care-sessions/... stays a dependent item', async () => {
        const store = await makeStore();
        await enqueue(store, { method: 'post', url: '/api/v1/patients', data: { name: 'Ahmed' } }, 'q-h3-1');
        const sub = buildOutboxItem(
            { method: 'put', url: '/api/v1/patients/offline:q-h3-1/care-sessions/offline:q-h3-2', data: { notes: 'x' } },
            { id: 'q-h3-2' },
        );
        const outcome = await collapseEnqueue(store, sub);
        expect(outcome.action).toBe('enqueue');
        expect(await store.countOutbox()).toBe(1);
        expect((await store.listOutbox())[0].id).toBe('q-h3-1');
    });

    it('a DELETE on a care session of an offline-created patient does NOT delete the patient create', async () => {
        const store = await makeStore();
        const create = await enqueue(store, { method: 'post', url: '/api/v1/patients', data: { name: 'Ahmed' } }, 'q-h3-3');
        await applyQueuedWriteToMirror(store, create);
        const del = buildOutboxItem(
            { method: 'delete', url: '/api/v1/patients/offline:q-h3-3/care-sessions/9', data: null },
            { id: 'q-h3-4' },
        );
        const outcome = await collapseEnqueue(store, del);
        expect(outcome.action).toBe('enqueue');
        expect(await store.countOutbox()).toBe(1);
        expect(await store.getMirror(MIRROR_PATIENTS_STORE, 'offline:q-h3-3')).not.toBeNull();
    });

    it('a DELETE of the created entity itself still collapses it', async () => {
        const store = await makeStore();
        await enqueue(store, { method: 'post', url: '/api/v1/patients', data: { name: 'Ahmed' } }, 'q-h3-5');
        const del = buildOutboxItem({ method: 'delete', url: '/api/v1/patients/offline:q-h3-5', data: null }, { id: 'q-h3-6' });
        expect((await collapseEnqueue(store, del)).action).toBe('collapsed');
        expect(await store.countOutbox()).toBe(0);
    });

    it('a write with two prerequisites is orphaned when EITHER is missing', async () => {
        const store = await makeStore();
        await enqueue(store, { method: 'post', url: '/api/v1/patients', data: { name: 'Ahmed' } }, 'q-h3-7');
        const payment = buildOutboxItem(
            { method: 'post', url: '/api/v1/payments', data: { patient_id: 'offline:q-h3-7', lab_order_id: 'offline:q-gone' } },
            { id: 'q-h3-8' },
        );
        expect(payment.dependsOn.sort()).toEqual(['q-gone', 'q-h3-7']);
        const outcome = await collapseEnqueue(store, payment);
        expect(outcome.action).toBe('orphaned');
        expect(outcome.missingQueueId).toBe('q-gone');
    });
});
