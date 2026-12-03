import { beforeEach, describe, expect, it, vi } from 'vitest';

// The engine only flushes in Capacitor native mode; force it on for these
// tests (jsdom is a plain web context, where isCapacitorNative() is false).
vi.mock('../../api/capacitorAuth', () => ({
    isCapacitorNative: () => true,
}));

import { createOfflineStore, MemoryOfflineBackend, newOutboxId, MIRROR_PATIENTS_STORE } from './offlineDb';
import { flushOutbox, computeBackoffMs, replayBody } from './syncEngine';
import { buildOutboxItem } from './queueable';
import { mirrorGetResponse, applyQueuedWriteToMirror } from './mirror';
import { resetSyncStatusForTests, getSyncStatus } from './offlineStatus';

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
        // C1: items are stamped with the session identity, as
        // buildOutboxItem does in production. The flush refuses any
        // item whose stamp does not match the active session
        // (fail-closed) — so every flush test records the matching
        // identity first (see the top-level beforeEach below). The
        // C1 identity-gate describe sets its own identity per test.
        tenantId: 7,
        userId: 2,
        ...overrides,
    };
}

// Every flush in this file runs under a recorded session identity
// (tenant 7, user 2) matching the makeItem stamp — otherwise the
// fail-closed identity gate would refuse every fixture item.
beforeEach(async () => {
    const { resetOfflineIdentityForTests, setOfflineIdentity } = await import('./sessionScope');
    resetOfflineIdentityForTests();
    window.localStorage.clear();
    setOfflineIdentity(7, 2);
});

function httpError(status, detail) {
    const error = new Error(`Request failed with status code ${status}`);
    error.response = { status, data: { detail } };
    return error;
}

describe('replayBody', () => {
    it('rebuilds each stored body kind', () => {
        expect(replayBody({ bodyKind: 'empty', body: null })).toBeUndefined();
        expect(replayBody({ bodyKind: 'json', body: { a: 1 } })).toEqual({ a: 1 });
        expect(replayBody({ bodyKind: 'text', body: 'raw' })).toBe('raw');
        const form = replayBody({ bodyKind: 'form', body: [['note', 'hi']] });
        expect(form instanceof FormData).toBe(true);
        expect(form.get('note')).toBe('hi');
    });
});

describe('computeBackoffMs', () => {
    it('backs off exponentially and caps at 5 minutes', () => {
        expect(computeBackoffMs(0)).toBe(5000);
        expect(computeBackoffMs(1)).toBe(10000);
        expect(computeBackoffMs(2)).toBe(20000);
        expect(computeBackoffMs(99)).toBe(300000);
    });
});

describe('flushOutbox', () => {
    let store;
    let api;

    beforeEach(async () => {
        store = await createOfflineStore({ backend: new MemoryOfflineBackend() });
        api = { request: vi.fn() };
    });

    it('flushes strictly FIFO and drops items ONLY after 2xx', async () => {
        const seenOrder = [];
        api.request.mockImplementation(async (config) => {
            seenOrder.push(config.url);
            return { status: 200, data: {} };
        });
        await store.enqueueOutbox(makeItem({ createdAt: 1000, url: '/api/v1/appointments', label: 'first' }));
        await store.enqueueOutbox(makeItem({ createdAt: 2000, url: '/api/v1/patients', label: 'second' }));
        await store.enqueueOutbox(makeItem({ createdAt: 3000, url: '/api/v1/payments', label: 'third' }));

        const result = await flushOutbox({ api, store });
        expect(result).toMatchObject({ attempted: 3, confirmed: 3, failed: 0 });
        expect(seenOrder).toEqual(['/api/v1/appointments', '/api/v1/patients', '/api/v1/payments']);
        expect(await store.countOutbox()).toBe(0);
    });

    it('replays through the normal axios instance with replay flags (no re-queue)', async () => {
        api.request.mockResolvedValue({ status: 201, data: {} });
        await store.enqueueOutbox(makeItem({ method: 'PUT', url: '/api/v1/patients/4', body: { phone: '010' } }));
        await flushOutbox({ api, store });
        expect(api.request).toHaveBeenCalledWith(expect.objectContaining({
            method: 'PUT',
            url: '/api/v1/patients/4',
            data: { phone: '010' },
            _allowOffline: true,
            _offlineReplay: true,
        }));
    });

    it('keeps a failed item queued on 5xx and STOPS the flush (no hammering)', async () => {
        api.request
            .mockResolvedValueOnce({ status: 200, data: {} })
            .mockRejectedValueOnce(httpError(500, 'boom'))
            .mockResolvedValueOnce({ status: 200, data: {} });
        await store.enqueueOutbox(makeItem({ createdAt: 1000, label: 'ok' }));
        await store.enqueueOutbox(makeItem({ createdAt: 2000, label: 'server-down' }));
        await store.enqueueOutbox(makeItem({ createdAt: 3000, label: 'never-attempted' }));

        const result = await flushOutbox({ api, store });
        expect(result).toMatchObject({ attempted: 2, confirmed: 1, failed: 1, stopped: 'server-500' });
        expect(api.request).toHaveBeenCalledTimes(2);
        const remaining = await store.listOutbox();
        expect(remaining.map((i) => i.label)).toEqual(['server-down', 'never-attempted']);
        expect(remaining[0].status).toBe('failed');
        expect(remaining[0].retryCount).toBe(1);
        expect(remaining[0].lastError).toBe('boom');
        expect(remaining[1].status).toBe('pending');
    });

    it('keeps a failed item queued on network error and stops', async () => {
        api.request.mockRejectedValue(new Error('Network Error'));
        await store.enqueueOutbox(makeItem({ label: 'offline-again' }));
        const result = await flushOutbox({ api, store });
        expect(result.stopped).toBe('network');
        expect(result.failed).toBe(1);
        expect(await store.countOutbox()).toBe(1);
        const [item] = await store.listOutbox();
        expect(item.status).toBe('failed');
        expect(item.retryCount).toBe(1);
    });

    it('marks a 409/422 item failed and CONTINUES past it (never silently drops)', async () => {
        api.request
            .mockRejectedValueOnce(httpError(409, 'already exists'))
            .mockResolvedValueOnce({ status: 200, data: {} });
        await store.enqueueOutbox(makeItem({ createdAt: 1000, label: 'conflict' }));
        await store.enqueueOutbox(makeItem({ createdAt: 2000, label: 'after-conflict' }));

        const result = await flushOutbox({ api, store });
        expect(result).toMatchObject({ attempted: 2, confirmed: 1, failed: 1, stopped: null });
        const remaining = await store.listOutbox();
        expect(remaining).toHaveLength(1);
        expect(remaining[0].label).toBe('conflict');
        expect(remaining[0].status).toBe('failed');
        expect(remaining[0].lastError).toBe('already exists');
    });

    it('STOPS on 401 without marking the item failed (re-login required)', async () => {
        api.request.mockRejectedValue(httpError(401, 'Could not validate credentials'));
        await store.enqueueOutbox(makeItem({ label: 'needs-auth' }));
        await store.enqueueOutbox(makeItem({ createdAt: 2000, label: 'also-waiting' }));

        const result = await flushOutbox({ api, store });
        expect(result.stopped).toBe('auth');
        expect(result.failed).toBe(0);
        expect(api.request).toHaveBeenCalledTimes(1);
        const remaining = await store.listOutbox();
        expect(remaining).toHaveLength(2);
        expect(remaining[0].status).toBe('pending');
        expect(remaining[0].retryCount).toBe(0);
    });

    it('retries previously failed items on the next flush', async () => {
        api.request.mockRejectedValueOnce(httpError(500, 'down')).mockResolvedValue({ status: 200, data: {} });
        await store.enqueueOutbox(makeItem({ label: 'flaky' }));
        const first = await flushOutbox({ api, store });
        expect(first.failed).toBe(1);
        const second = await flushOutbox({ api, store });
        expect(second.confirmed).toBe(1);
        expect(await store.countOutbox()).toBe(0);
    });

    it('refuses to run without an api instance or store', async () => {
        const result = await flushOutbox({ api: null, store: null });
        expect(result.skipped).toBe('missing-api-or-store');
    });
});

describe('flushOutbox — Phase B dependencies, params and mirror confirmation', () => {
    let store;
    let api;

    beforeEach(async () => {
        store = await createOfflineStore({ backend: new MemoryOfflineBackend() });
        api = { request: vi.fn() };
    });

    it('replays stored params (salary payments carry their payload in params)', async () => {
        api.request.mockResolvedValue({ status: 201, data: { id: 9 } });
        await store.enqueueOutbox(makeItem({
            method: 'POST',
            url: '/api/v1/accounting/salaries',
            body: null,
            bodyKind: 'empty',
            params: { user_id: 2, month: '2026-12', amount: 5000, is_partial: false },
            label: 'تسجيل صرف راتب',
            entityKind: 'salary-payment',
        }));
        const result = await flushOutbox({ api, store });
        expect(result.confirmed).toBe(1);
        expect(api.request).toHaveBeenCalledWith(expect.objectContaining({
            url: '/api/v1/accounting/salaries',
            params: { user_id: 2, month: '2026-12', amount: 5000, is_partial: false },
        }));
    });

    it('never sends a dependent while its prerequisite failed — marks it FAILED loudly instead', async () => {
        api.request
            .mockRejectedValueOnce(httpError(409, 'patient already exists'))
            .mockResolvedValue({ status: 200, data: {} });
        await store.enqueueOutbox(makeItem({ id: 'q-prereq', createdAt: 1000, label: 'patient create', tempId: 'offline:q-prereq', dependsOn: [] }));
        await store.enqueueOutbox(makeItem({
            id: 'q-dependent', createdAt: 2000, label: 'payment', url: '/api/v1/payments',
            body: { patient_id: 'offline:q-prereq', amount: 100 },
            dependsOn: ['q-prereq'],
        }));

        const result = await flushOutbox({ api, store });
        expect(result).toMatchObject({ attempted: 1, confirmed: 0, failed: 2 });
        // Only the prerequisite was ever sent; the dependent never left the device.
        expect(api.request).toHaveBeenCalledTimes(1);
        const remaining = await store.listOutbox();
        expect(remaining.map((i) => i.id)).toEqual(['q-prereq', 'q-dependent']);
        expect(remaining[1].status).toBe('failed');
        expect(remaining[1].lastError).toMatch(/العنصر المرتبط/);
    });

    it('fails a dependent loudly when its prerequisite is gone (discarded, no server id)', async () => {
        api.request.mockResolvedValue({ status: 200, data: {} });
        await store.enqueueOutbox(makeItem({
            id: 'q-orphan', createdAt: 1000, label: 'payment', url: '/api/v1/payments',
            body: { patient_id: 'offline:q-missing', amount: 100 },
            dependsOn: ['q-missing'],
        }));
        const result = await flushOutbox({ api, store });
        expect(result).toMatchObject({ attempted: 0, confirmed: 0, failed: 1 });
        expect(api.request).not.toHaveBeenCalled();
        const [item] = await store.listOutbox();
        expect(item.status).toBe('failed');
        expect(item.lastError).toMatch(/غير موجود على الخادم/);
    });

    it('rewrites a dependent to the real server id after its prerequisite confirms', async () => {
        const seen = [];
        api.request.mockImplementation(async (config) => {
            seen.push(config);
            if (config.url === '/api/v1/patients') return { status: 201, data: { id: 42, name: 'Ahmed' } };
            return { status: 201, data: { id: 7 } };
        });
        await store.enqueueOutbox(makeItem({ id: 'q-p', createdAt: 1000, label: 'patient', url: '/api/v1/patients', body: { name: 'Ahmed' }, tempId: 'offline:q-p', dependsOn: [] }));
        await store.enqueueOutbox(makeItem({
            id: 'q-pay', createdAt: 2000, label: 'payment', url: '/api/v1/payments',
            body: { patient_id: 'offline:q-p', amount: 100 },
            dependsOn: ['q-p'],
        }));

        const result = await flushOutbox({ api, store });
        expect(result).toMatchObject({ attempted: 2, confirmed: 2, failed: 0 });
        expect(seen[1].data).toEqual({ patient_id: 42, amount: 100 });
        expect(seen[1].url).not.toContain('offline:');
        expect(await store.countOutbox()).toBe(0);
    });

    it('replaces the pending mirror entry with the server record on confirm', async () => {
        await mirrorGetResponse(store, { method: 'get', url: '/api/v1/patients' }, []);
        const item = buildOutboxItem({ method: 'post', url: '/api/v1/patients', data: { name: 'Ahmed' } }, { id: 'q-mirror-1' });
        await store.enqueueOutbox(item);
        await applyQueuedWriteToMirror(store, item);
        expect(await store.getMirror(MIRROR_PATIENTS_STORE, 'offline:q-mirror-1')).not.toBeNull();

        api.request.mockResolvedValue({ status: 201, data: { id: 42, name: 'Ahmed' } });
        const result = await flushOutbox({ api, store });
        expect(result.confirmed).toBe(1);
        expect(await store.getMirror(MIRROR_PATIENTS_STORE, 'offline:q-mirror-1')).toBeNull();
        const confirmed = await store.getMirror(MIRROR_PATIENTS_STORE, '42');
        expect(confirmed.data).toEqual({ id: 42, name: 'Ahmed' });
    });

    it('marks a 422 item failed and CONTINUES past it (never silently drops)', async () => {
        api.request
            .mockRejectedValueOnce(httpError(422, 'validation failed'))
            .mockResolvedValueOnce({ status: 200, data: {} });
        await store.enqueueOutbox(makeItem({ createdAt: 1000, label: 'invalid' }));
        await store.enqueueOutbox(makeItem({ createdAt: 2000, label: 'after-invalid' }));
        const result = await flushOutbox({ api, store });
        expect(result).toMatchObject({ attempted: 2, confirmed: 1, failed: 1, stopped: null });
        const remaining = await store.listOutbox();
        expect(remaining).toHaveLength(1);
        expect(remaining[0].label).toBe('invalid');
        expect(remaining[0].status).toBe('failed');
    });
});

describe('flushOutbox — Phase C conflict capture (NEEDS-REVIEW)', () => {
    let store;
    let api;

    beforeEach(async () => {
        store = await createOfflineStore({ backend: new MemoryOfflineBackend() });
        api = { request: vi.fn() };
    });

    it('flags a 409 clinical item NEEDS-REVIEW with the captured server version', async () => {
        const serverRecord = { id: 3, status: 'in-progress', tooth_number: 11 };
        api.request.mockImplementation(async (config) => {
            if (config.method === 'get') return { status: 200, data: serverRecord };
            if (config.url.includes('clinical-work-items')) throw httpError(409, 'already modified on server');
            return { status: 200, data: {} };
        });
        await store.enqueueOutbox(makeItem({
            createdAt: 1000,
            method: 'PUT',
            url: '/api/v1/patients/5/clinical-work-items/3',
            body: { status: 'done' },
            label: 'تغيير حالة عنصر سريري',
            entityKind: 'clinical-work-item',
            entityId: '3',
        }));
        await store.enqueueOutbox(makeItem({ createdAt: 2000, label: 'after-conflict' }));

        const result = await flushOutbox({ api, store });
        expect(result).toMatchObject({ attempted: 2, confirmed: 1, failed: 1, stopped: null });
        const [item] = await store.listOutbox();
        expect(item.status).toBe('failed');
        expect(item.needsReview).toBe(true);
        expect(item.conflictKind).toBe('clinical');
        expect(item.serverVersion).toEqual(serverRecord);
        expect(item.conflictAt).toEqual(expect.any(Number));
        // The server version was fetched with a plain GET of the same URL.
        expect(api.request).toHaveBeenCalledWith(expect.objectContaining({ method: 'get', url: '/api/v1/patients/5/clinical-work-items/3' }));
    });

    it('flags a 422 financial create NEEDS-REVIEW without a server version (no record to fetch)', async () => {
        api.request.mockImplementation(async (config) => {
            if (config.method === 'get') return { status: 200, data: {} };
            throw httpError(422, 'amount exceeds balance');
        });
        await store.enqueueOutbox(makeItem({
            method: 'POST',
            url: '/api/v1/payments',
            body: { patient_id: 1, amount: 99999 },
            label: 'تسجيل دفعة',
            entityKind: 'payment',
            entityId: null,
        }));

        const result = await flushOutbox({ api, store });
        expect(result).toMatchObject({ attempted: 1, confirmed: 0, failed: 1 });
        const [item] = await store.listOutbox();
        expect(item.needsReview).toBe(true);
        expect(item.conflictKind).toBe('financial');
        expect(item.serverVersion).toBeNull();
        // No GET was attempted for a POST create.
        expect(api.request.mock.calls.filter(([config]) => config.method === 'get')).toHaveLength(0);
    });

    it('does NOT flag other 4xx as needs-review (plain FAILED only)', async () => {
        api.request.mockRejectedValue(httpError(400, 'bad request'));
        await store.enqueueOutbox(makeItem({ method: 'PUT', url: '/api/v1/patients/9', label: 'bad' }));
        await flushOutbox({ api, store });
        const [item] = await store.listOutbox();
        expect(item.status).toBe('failed');
        expect(item.needsReview).toBeUndefined();
        expect(item.serverVersion).toBeUndefined();
    });

    it('still flags the conflict when the server-version fetch itself fails', async () => {
        api.request.mockImplementation(async (config) => {
            if (config.method === 'get') throw httpError(404, 'gone');
            throw httpError(409, 'conflict');
        });
        await store.enqueueOutbox(makeItem({ method: 'PUT', url: '/api/v1/patients/9', label: 'gone-record' }));
        await flushOutbox({ api, store });
        const [item] = await store.listOutbox();
        expect(item.needsReview).toBe(true);
        expect(item.serverVersion).toBeNull();
    });

    it('reports flush progress per item when onProgress is given', async () => {
        api.request.mockResolvedValue({ status: 200, data: {} });
        await store.enqueueOutbox(makeItem({ createdAt: 1000, label: 'one' }));
        await store.enqueueOutbox(makeItem({ createdAt: 2000, label: 'two' }));
        const seen = [];
        await flushOutbox({ api, store, onProgress: (progress) => seen.push({ ...progress }) });
        expect(seen[0]).toMatchObject({ phase: 'flush', attempted: 0, total: 2 });
        expect(seen[seen.length - 1]).toMatchObject({ phase: 'flush', attempted: 2, confirmed: 2, total: 2 });
    });

    it('leaves state transitions to the caller when reportState is false', async () => {
        resetSyncStatusForTests();
        api.request.mockResolvedValue({ status: 200, data: {} });
        await store.enqueueOutbox(makeItem({ label: 'one' }));
        const result = await flushOutbox({ api, store, reportState: false });
        expect(result.confirmed).toBe(1);
        // The flush confirmed the item but must not have touched the
        // state machine — the coordinator owns those transitions.
        expect(getSyncStatus().syncState).toBe('idle');
    });
});

describe('flushOutbox — PR #391 C1 identity gate', () => {
    let store;
    let api;

    beforeEach(async () => {
        const { resetOfflineIdentityForTests } = await import('./sessionScope');
        resetOfflineIdentityForTests();
        window.localStorage.clear();
        store = await createOfflineStore({ backend: new MemoryOfflineBackend() });
        api = { request: vi.fn().mockResolvedValue({ status: 200, data: {} }) };
    });

    it('never replays an item stamped for a different tenant/user', async () => {
        const { setOfflineIdentity } = await import('./sessionScope');
        setOfflineIdentity(7, 2);
        await store.enqueueOutbox(makeItem({
            id: 'q-foreign', createdAt: 1000, label: 'foreign payment',
            url: '/api/v1/payments', tenantId: 8, userId: 2,
        }));
        const result = await flushOutbox({ api, store });
        expect(result).toMatchObject({ attempted: 0, confirmed: 0, failed: 1 });
        expect(api.request).not.toHaveBeenCalled();
        const [item] = await store.listOutbox();
        expect(item.status).toBe('failed');
        expect(item.lastError).toMatch(/مستخدمًا أو عيادة أخرى/);
    });

    it('refuses an unstamped item (fail-closed) instead of adopting it', async () => {
        const { setOfflineIdentity } = await import('./sessionScope');
        setOfflineIdentity(7, 2);
        await store.enqueueOutbox(makeItem({
            id: 'q-legacy', createdAt: 1000, label: 'legacy',
            tenantId: null, userId: null,
        }));
        const result = await flushOutbox({ api, store });
        expect(result).toMatchObject({ attempted: 0, confirmed: 0, failed: 1 });
        expect(api.request).not.toHaveBeenCalled();
        const [item] = await store.listOutbox();
        expect(item.status).toBe('failed');
        expect(item.lastError).toMatch(/مستخدمًا أو عيادة أخرى/);
    });
});

describe('flushOutbox — PR #391 H4 idempotency', () => {
    let store;
    let api;

    beforeEach(async () => {
        store = await createOfflineStore({ backend: new MemoryOfflineBackend() });
        api = { request: vi.fn() };
    });

    it('sends Idempotency-Key: <item id> on every replay', async () => {
        api.request.mockResolvedValue({ status: 200, data: {} });
        await store.enqueueOutbox(makeItem({ id: 'q-pay-1', createdAt: 1000, url: '/api/v1/payments', label: 'payment' }));
        await flushOutbox({ api, store });
        expect(api.request).toHaveBeenCalledWith(expect.objectContaining({
            headers: expect.objectContaining({ 'Idempotency-Key': 'q-pay-1' }),
        }));
    });

    it('treats a 409 "Duplicate request detected" as confirmed, not failed', async () => {
        api.request.mockRejectedValue(httpError(409, 'Duplicate request detected. An operation with this Idempotency-Key is already being processed or completed.'));
        await store.enqueueOutbox(makeItem({ id: 'q-pay-2', createdAt: 1000, url: '/api/v1/payments', label: 'payment' }));
        const result = await flushOutbox({ api, store });
        expect(result).toMatchObject({ attempted: 1, confirmed: 1, failed: 0 });
        expect(await store.countOutbox()).toBe(0);
    });

    it('still treats a real 409 conflict as FAILED + NEEDS-REVIEW', async () => {
        api.request.mockRejectedValue(httpError(409, 'patient already exists'));
        await store.enqueueOutbox(makeItem({ id: 'q-pay-3', createdAt: 1000, url: '/api/v1/payments', label: 'payment' }));
        const result = await flushOutbox({ api, store });
        expect(result).toMatchObject({ attempted: 1, confirmed: 0, failed: 1 });
        const [item] = await store.listOutbox();
        expect(item.status).toBe('failed');
        expect(item.needsReview).toBe(true);
    });
});

describe('flushOutbox — PR #391 H6 multiple prerequisites', () => {
    let store;
    let api;

    beforeEach(async () => {
        store = await createOfflineStore({ backend: new MemoryOfflineBackend() });
        api = { request: vi.fn() };
    });

    it('sends a dependent only after BOTH prerequisites confirm', async () => {
        api.request.mockImplementation(async (config) => {
            if (config.url === '/api/v1/patients') return { status: 201, data: { id: 42 } };
            if (config.url === '/api/v1/lab-orders') return { status: 201, data: { id: 77 } };
            return { status: 201, data: { id: 9 } };
        });
        await store.enqueueOutbox(makeItem({ id: 'q-mp-1', createdAt: 1000, label: 'patient', url: '/api/v1/patients', body: { name: 'A' }, tempId: 'offline:q-mp-1', dependsOn: [] }));
        await store.enqueueOutbox(makeItem({ id: 'q-mp-2', createdAt: 2000, label: 'lab order', url: '/api/v1/lab-orders', body: { patient_id: 'offline:q-mp-1' }, tempId: 'offline:q-mp-2', dependsOn: ['q-mp-1'] }));
        await store.enqueueOutbox(makeItem({
            id: 'q-mp-3', createdAt: 3000, label: 'payment', url: '/api/v1/payments',
            body: { patient_id: 'offline:q-mp-1', lab_order_id: 'offline:q-mp-2', amount: 50 },
            dependsOn: ['q-mp-1', 'q-mp-2'],
        }));

        const result = await flushOutbox({ api, store });
        expect(result).toMatchObject({ attempted: 3, confirmed: 3, failed: 0, deferred: 0 });
        const paymentCall = api.request.mock.calls.find(([c]) => c.url === '/api/v1/payments');
        expect(paymentCall[0].data).toEqual({ patient_id: 42, lab_order_id: 77, amount: 50 });
        expect(await store.countOutbox()).toBe(0);
    });

    it('fails a dependent when ANY prerequisite fails', async () => {
        api.request
            .mockRejectedValueOnce(httpError(409, 'patient already exists'))
            .mockResolvedValue({ status: 200, data: {} });
        await store.enqueueOutbox(makeItem({ id: 'q-mf-1', createdAt: 1000, label: 'patient', url: '/api/v1/patients', body: { name: 'A' }, tempId: 'offline:q-mf-1', dependsOn: [] }));
        await store.enqueueOutbox(makeItem({ id: 'q-mf-2', createdAt: 2000, label: 'lab order', url: '/api/v1/lab-orders', body: {}, tempId: 'offline:q-mf-2', dependsOn: [] }));
        await store.enqueueOutbox(makeItem({
            id: 'q-mf-3', createdAt: 3000, label: 'payment', url: '/api/v1/payments',
            body: { patient_id: 'offline:q-mf-1', lab_order_id: 'offline:q-mf-2', amount: 50 },
            dependsOn: ['q-mf-1', 'q-mf-2'],
        }));
        const result = await flushOutbox({ api, store });
        expect(result.failed).toBe(2);
        // Only the two prerequisites were attempted; the dependent never left the device.
        expect(api.request).toHaveBeenCalledTimes(2);
    });
});
