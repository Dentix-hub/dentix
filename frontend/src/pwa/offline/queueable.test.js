import { describe, expect, it } from 'vitest';
import {
    classifyWrite,
    serialiseRequestBody,
    serialiseParams,
    nonQueueableReason,
    describeWrite,
    buildOutboxItem,
    createQueuedResponse,
    isQueuedResponse,
    isAuthExempt,
    tempIdFor,
    isTempId,
    tempQueueIdFromUrl,
    collectTempQueueIds,
    rewriteTempReferences,
    extractServerId,
    createOrphanedWriteError,
} from './queueable';
import { newOutboxId } from './offlineDb';

describe('classifyWrite — what may be queued', () => {
    it('queues a plain JSON POST', () => {
        const result = classifyWrite({ method: 'post', url: '/api/v1/appointments', data: { patient_id: 3 } });
        expect(result.queueable).toBe(true);
        expect(result.reason).toBeNull();
        expect(result.bodyKind).toBe('json');
    });

    it('queues PUT/PATCH/DELETE with empty bodies', () => {
        expect(classifyWrite({ method: 'put', url: '/api/v1/appointments/5/status?status=completed' }).queueable).toBe(true);
        expect(classifyWrite({ method: 'delete', url: '/api/v1/patients/9' }).queueable).toBe(true);
        expect(classifyWrite({ method: 'patch', url: '/api/v1/patients/9', data: { phone: '010' } }).queueable).toBe(true);
    });

    it('never queues GETs', () => {
        const result = classifyWrite({ method: 'get', url: '/api/v1/patients' });
        expect(result.queueable).toBe(false);
        expect(result.reason).toBe('not-a-write');
    });

    it('never queues auth endpoints', () => {
        for (const url of [
            '/api/v1/auth/token',
            '/api/v1/auth/refresh',
            '/api/v1/auth/logout',
            '/api/v1/auth/login/2fa',
            '/api/v1/auth/register',
        ]) {
            expect(isAuthExempt(url)).toBe(true);
            expect(classifyWrite({ method: 'post', url, data: {} }).queueable).toBe(false);
            expect(classifyWrite({ method: 'post', url, data: {} }).reason).toBe('auth-exempt');
        }
    });

    it('never queues FormData containing a file', () => {
        const form = new FormData();
        form.append('file', new File(['bytes'], 'xray.png', { type: 'image/png' }));
        const result = classifyWrite({ method: 'post', url: '/api/v1/upload', data: form });
        expect(result.queueable).toBe(false);
        expect(result.reason).toBe('formdata-with-files');
    });

    it('queues string-only FormData as a serialised form', () => {
        const form = new FormData();
        form.append('patient_id', '7');
        form.append('note', 'hello');
        const result = classifyWrite({ method: 'post', url: '/api/v1/patients/7/notes', data: form });
        expect(result.queueable).toBe(true);
        expect(result.bodyKind).toBe('form');
        expect(result.body).toEqual([['patient_id', '7'], ['note', 'hello']]);
    });

    it('rejects unserialisable bodies (Blob)', () => {
        const result = serialiseRequestBody(new Blob(['x']));
        expect(result.queueable).toBe(false);
        expect(result.reason).toBe('unserialisable-body');
    });

    it('serialises URLSearchParams as text', () => {
        const result = serialiseRequestBody(new URLSearchParams({ a: '1' }));
        expect(result.queueable).toBe(true);
        expect(result.bodyKind).toBe('urlencoded');
        expect(result.body).toBe('a=1');
    });
});

describe('describeWrite — human labels for the pending-sync UI', () => {
    it('labels the main daily flows in Arabic', () => {
        expect(describeWrite('POST', '/api/v1/appointments').label).toBe('حجز موعد جديد');
        expect(describeWrite('PUT', '/api/v1/appointments/12/status?status=cancelled').label).toBe('تغيير حالة موعد');
        expect(describeWrite('PUT', '/api/v1/appointments/12', {}).label).toBe('تعديل موعد');
        expect(describeWrite('DELETE', '/api/v1/appointments/12').label).toBe('حذف موعد');
        expect(describeWrite('POST', '/api/v1/patients').label).toBe('تسجيل مريض جديد');
        expect(describeWrite('PUT', '/api/v1/patients/4', {}).label).toBe('تعديل بيانات مريض');
        expect(describeWrite('POST', '/api/v1/payments').label).toBe('تسجيل دفعة');
        expect(describeWrite('POST', '/api/v1/expenses').label).toBe('تسجيل مصروف');
        expect(describeWrite('POST', '/api/v1/next-visit-requests/3/schedule', {}).label).toBe('جدولة زيارة متابعة');
    });

    it('extracts the entity id from the URL', () => {
        expect(describeWrite('PUT', '/api/v1/patients/42', {}).entityId).toBe('42');
        expect(describeWrite('POST', '/api/v1/appointments').entityId).toBeNull();
    });

    it('still labels unknown JSON writes generically (they queue)', () => {
        const described = describeWrite('POST', '/api/v1/inventory/movements', {});
        expect(described.label).toContain('POST');
        expect(classifyWrite({ method: 'post', url: '/api/v1/inventory/movements', data: { qty: 2 } }).queueable).toBe(true);
    });
});

describe('buildOutboxItem', () => {
    it('strips the Authorization header — the token is re-attached at replay', () => {
        const item = buildOutboxItem({
            method: 'post',
            url: '/api/v1/payments',
            data: { amount: 100 },
            headers: { Authorization: 'Bearer stale-token', 'X-Custom': 'keep' },
        }, { id: newOutboxId() });
        expect(item).not.toBeNull();
        expect(item.headers.Authorization).toBeUndefined();
        expect(item.headers['X-Custom']).toBe('keep');
        expect(item.status).toBe('pending');
        expect(item.retryCount).toBe(0);
        expect(item.url).toBe('/api/v1/payments');
    });

    it('returns null for a non-queueable request', () => {
        expect(buildOutboxItem({ method: 'get', url: '/api/v1/patients' })).toBeNull();
        expect(buildOutboxItem({ method: 'post', url: '/api/v1/auth/logout', data: null })).toBeNull();
    });
});

describe('queued-response contract', () => {
    it('is a 202 pseudo-response marked _offlineQueued, not a server envelope', () => {
        const item = buildOutboxItem(
            { method: 'post', url: '/api/v1/appointments', data: { patient_id: 1 } },
            { id: 'q-1', createdAt: 1000 },
        );
        const response = createQueuedResponse(item, { method: 'post' });
        expect(response.status).toBe(202);
        expect(isQueuedResponse(response)).toBe(true);
        expect(response.data._offlineQueued).toBe(true);
        expect(response.data.queueId).toBe('q-1');
        // Not shaped like the {success, data} envelope, so the response
        // interceptor's unwrap step passes it through unchanged.
        expect('success' in response.data).toBe(false);
        expect(isQueuedResponse({ data: { amount: 5 } })).toBe(false);
    });
});

describe('classifyWrite — Phase B deny-list (deliberately unqueueable)', () => {
    const denied = [
        ['/api/v1/ai/query', 'ai-request'],
        ['/api/v1/admin/ai/analyze-clinic', 'ai-request'],
        ['/api/v1/ocr', 'ai-request'],
        ['/api/v1/settings/backup/confirm', 'backup-restore'],
        ['/api/v1/settings/backup/upload', 'backup-restore'],
        ['/api/v1/settings/backup/callback', 'backup-restore'],
        ['/api/v1/settings/backup/now', 'backup-restore'],
        ['/api/v1/settings/drive/connection', 'backup-restore'],
        ['/api/v1/settings/drive/backups/abc/preview', 'backup-restore'],
        ['/api/v1/admin/subscriptions/payments/preview', 'preview-only'],
        ['/api/v1/admin/tenants/9/purge-deleted-patients', 'destructive-admin'],
        ['/api/v1/admin/subscriptions/plans', 'admin-security'],
        ['/api/v1/admin/subscriptions/payments', 'admin-security'],
        ['/api/v1/admin/system/config', 'admin-security'],
        ['/api/v1/expenses', 'non-idempotent-financial'],
        ['/api/v1/accounting/salaries', 'non-idempotent-financial'],
        ['/api/v1/laboratories/2/payments', 'non-idempotent-financial'],
        ['/api/v1/inventory/receive', 'non-idempotent-financial'],
        ['/api/v1/inventory/consume', 'non-idempotent-financial'],
        ['/api/v1/clinical-charges/8/invoice', 'non-idempotent-financial'],
        ['/push/subscriptions', 'push-registration'],
        ['/push/subscriptions/refresh', 'push-registration'],
        ['/push/subscriptions/123', 'push-registration'],
        ['/api/v1/users/me/fcm-token', 'push-registration'],
    ];
    it.each(denied)('never queues %s (%s)', (url, reason) => {
        expect(nonQueueableReason(url, 'POST')).toBe(reason);
        const result = classifyWrite({ method: 'post', url, data: { a: 1 } });
        expect(result.queueable).toBe(false);
        expect(result.reason).toBe(reason);
        expect(buildOutboxItem({ method: 'post', url, data: { a: 1 } })).toBeNull();
    });

    it('denies PATCH /users/* and nested /users/*/* (admin-security)', () => {
        // PR #391 H4 follow-up: ALL /api/v1/users/ routes are denied
        // except PUT /api/v1/users/me — including PATCH and nested
        // sub-routes.
        for (const [method, url] of [
            ['patch', '/api/v1/users/9'],
            ['patch', '/api/v1/users/9/settings'],
            ['post', '/api/v1/users/9/roles'],
            ['delete', '/api/v1/users/9/sessions/1'],
        ]) {
            expect(classifyWrite({ method, url, data: { a: 1 } }).queueable).toBe(false);
            expect(classifyWrite({ method, url, data: { a: 1 } }).reason).toBe('admin-security');
            expect(nonQueueableReason(url, method.toUpperCase())).toBe('admin-security');
        }
    });

    it('still queues the user’s own profile edit (PUT /users/me) and nothing else under /users/', () => {
        expect(classifyWrite({ method: 'PUT', url: '/api/v1/users/me', data: { name: 'x' } }).queueable).toBe(true);
        // PATCH /users/me is NOT the exempt PUT — it is denied too.
        expect(classifyWrite({ method: 'PATCH', url: '/api/v1/users/me', data: { name: 'x' } }).queueable).toBe(false);
    });
});

describe('classifyWrite — full mutation coverage (Phase B audit)', () => {
    // Every mutation in frontend/src/api/*.js, audited 2026-12-02. Each
    // entry is [method, url, data]; the deny-listed ones live in the
    // describe above, not here.
    const queueableMutations = [
        ['post', '/api/v1/appointments', { patient_id: 1 }],
        ['put', '/api/v1/appointments/5', { notes: 'x' }],
        ['put', '/api/v1/appointments/5/status?status=completed', null],
        ['delete', '/api/v1/appointments/5', null],
        ['post', '/api/v1/patients', { name: 'A' }],
        ['put', '/api/v1/patients/4', { phone: '010' }],
        ['delete', '/api/v1/patients/4', null],
        ['delete', '/api/v1/attachments/9', null],
        ['post', '/api/v1/payments', { patient_id: 4, amount: 100 }],
        ['delete', '/api/v1/payments/7', null],
        // PR #391 H4 follow-up: POST /api/v1/expenses is NOT queueable
        // (non-idempotent-financial — no backend @idempotent); only
        // the DELETE below stays queueable.
        ['delete', '/api/v1/expenses/7', null],
        ['post', '/api/v1/prescriptions', { patient_id: 4 }],
        ['delete', '/api/v1/prescriptions/7', null],
        ['post', '/api/v1/treatments', { patient_id: 4 }],
        ['put', '/api/v1/treatments/9', { notes: 'x' }],
        ['delete', '/api/v1/treatments/9', null],
        ['post', '/api/v1/treatments/tooth_status', { patient_id: 4, tooth_number: 16, condition: 'Decayed' }],
        ['post', '/api/v1/treatments/9/sessions', { notes: 'x' }],
        ['delete', '/api/v1/treatments/9/sessions/3', null],
        ['post', '/api/v1/treatments/multi-procedure', { patient_id: 4 }],
        ['post', '/api/v1/treatments/finding', { patient_id: 4 }],
        ['post', '/api/v1/treatments/symptom', { patient_id: 4 }],
        ['post', '/api/v1/treatments/9/materials', [{ material_id: 1, quantity: 2 }]],
        ['post', '/api/v1/patients/4/clinical-findings', { tooth_number: 16 }],
        ['post', '/api/v1/patients/4/clinical-findings/bulk', { items: [{ tooth_number: 16 }] }],
        ['post', '/api/v1/patients/4/clinical-procedures', { procedure_id: 2 }],
        ['post', '/api/v1/patients/4/clinical-procedures/bulk', { items: [{}] }],
        ['patch', '/api/v1/patients/4/clinical-work-items/9', { notes: 'x' }],
        ['post', '/api/v1/patients/4/clinical-work-items/9/correct', { notes: 'x' }],
        ['patch', '/api/v1/patients/4/clinical-work-items/9/status', { status: 'completed' }],
        ['post', '/api/v1/patients/4/clinical-work-items/9/lab-handoff', { laboratory_id: 2 }],
        ['post', '/api/v1/patients/4/care-sessions', { notes: 'x' }],
        ['post', '/api/v1/patients/4/care-sessions/8/finish', { notes: 'x' }],
        ['post', '/api/v1/patients/4/care-sessions/8/transition', { status: 'completed' }],
        ['post', '/api/v1/patients/4/care-sessions/8/steps', { title: 's' }],
        ['patch', '/api/v1/patients/4/care-sessions/8/steps/2', { title: 's2' }],
        ['post', '/api/v1/patients/4/care-sessions/8/steps/from-template', { template_id: 1 }],
        ['post', '/api/v1/patients/4/care-sessions/8/observations', { text: 'o' }],
        ['post', '/api/v1/patients/4/care-sessions/8/observations/3/amend', { text: 'o2' }],
        ['post', '/api/v1/patients/4/care-sessions/8/link-appointment', { appointment_id: 5 }],
        ['post', '/api/v1/patients/4/care-sessions/8/next-visit-requests', { date: '2026-12-10' }],
        ['post', '/api/v1/patients/4/care-sessions/8/material-usages', { material_id: 1 }],
        ['post', '/api/v1/patients/4/care-sessions/8/addenda', { text: 'a' }],
        ['post', '/api/v1/patients/4/care-sessions/8/procedures/9', {}],
        ['delete', '/api/v1/patients/4/care-sessions/8/procedures/9', null],
        ['patch', '/api/v1/patients/4/care-sessions/8/procedures/9', { notes: 'x' }],
        ['put', '/api/v1/patients/4/care-sessions/draft', { notes: 'x' }],
        ['delete', '/api/v1/patients/4/care-sessions/draft', null],
        ['post', '/api/v1/patients/4/clinical-plans', { name: 'p' }],
        ['post', '/api/v1/patients/4/clinical-plans/2/phases', { name: 'ph' }],
        ['patch', '/api/v1/patients/4/clinical-plans/2/phases/3', { name: 'ph2' }],
        ['post', '/api/v1/patients/4/clinical-plans/2/phases/reorder', { phase_ids: [3, 2] }],
        ['delete', '/api/v1/patients/4/clinical-plans/2/phases/3', null],
        ['post', '/api/v1/patients/4/clinical-plans/2/phases/3/items', { name: 'i' }],
        ['delete', '/api/v1/patients/4/clinical-plans/2/phases/3/items/5', null],
        ['post', '/api/v1/patients/4/clinical-plans/2/transition', { status: 'active' }],
        ['post', '/api/v1/patients/4/clinical-attachment-links', { attachment_id: 1 }],
        ['delete', '/api/v1/patients/4/clinical-attachment-links/6', null],
        ['post', '/api/v1/patients/4/next-visit-requests/7/stop', {}],
        ['post', '/api/v1/patients/4/next-visit-requests/7/postpone', { date: '2026-12-20' }],
        ['post', '/api/v1/patients/4/next-visit-requests/7/resume', null],
        ['post', '/api/v1/patients/4/next-visit-requests/7/handoff', { doctor_id: 2 }],
        ['post', '/api/v1/next-visit-requests/7/schedule', { date: '2026-12-10' }],
        ['post', '/api/v1/next-visit-requests/7/cancel', { reason: 'x' }],
        ['post', '/api/v1/inventory/materials', { name: 'm' }],
        ['put', '/api/v1/inventory/materials/3', { name: 'm2' }],
        ['delete', '/api/v1/inventory/materials/3', null],
        // PR #391 H4 follow-up: POST /inventory/receive and
        // POST /inventory/consume are NOT queueable
        // (non-idempotent-financial — no backend @idempotent).
        ['post', '/api/v1/inventory/sessions', { warehouse_id: 1 }],
        ['post', '/api/v1/inventory/sessions/2/close', { notes: 'x' }],
        ['post', '/api/v1/inventory/weights', { procedure_id: 1, material_id: 3, weight: 2 }],
        ['delete', '/api/v1/inventory/weights/4', null],
        ['post', '/api/v1/inventory/categories', { name_ar: 'x' }],
        ['post', '/api/v1/inventory/warehouses', { name: 'w' }],
        ['delete', '/api/v1/inventory/warehouses/2', null],
        ['post', '/api/v1/laboratories', { name: 'L' }],
        ['put', '/api/v1/laboratories/2', { name: 'L2' }],
        ['delete', '/api/v1/laboratories/2', null],
        ['post', '/api/v1/lab-orders', { patient_id: 4, laboratory_id: 2 }],
        ['put', '/api/v1/lab-orders/5', { status: 'sent' }],
        ['delete', '/api/v1/lab-orders/5', null],
        // PR #391 H4 follow-up: POST /laboratories/{id}/payments and
        // POST /clinical-charges/{id}/invoice are NOT queueable
        // (non-idempotent-financial — no backend @idempotent); the
        // allocate POST and the allocation DELETE below stay queueable.
        ['post', '/api/v1/laboratories/2/payments/6/allocate', { lab_order_id: 5 }],
        ['delete', '/api/v1/laboratories/2/payments/6/allocation', null],
        ['post', '/api/v1/clinical-charges/8/void', { reason: 'x' }],
        ['patch', '/api/v1/accounting/staff-compensation/2', { commission_percent: 10 }],
        // PR #391 H4 follow-up: POST /accounting/salaries is NOT
        // queueable (non-idempotent-financial); only the DELETE below
        // stays queueable.
        ['delete', '/api/v1/accounting/salaries/4', null],
        ['post', '/api/v1/price-lists', { name: 'p' }],
        ['put', '/api/v1/price-lists/2', { name: 'p2' }],
        ['delete', '/api/v1/price-lists/2', null],
        ['post', '/api/v1/price-lists/2/items', { procedure_id: 1, price: 100 }],
        ['post', '/api/v1/insurance-providers', { name: 'i' }],
        ['put', '/api/v1/insurance-providers/2', { name: 'i2' }],
        ['delete', '/api/v1/insurance-providers/2', null],
        ['post', '/api/v1/procedures', { name: 'pr' }],
        ['put', '/api/v1/procedures/2', { name: 'pr2' }],
        ['delete', '/api/v1/procedures/2', null],
        ['put', '/api/v1/procedure-chart-styles', { procedure_id: 1 }],
        ['delete', '/api/v1/procedure-chart-styles/2', null],
        ['post', '/api/v1/medications/saved', { name: 'm' }],
        ['delete', '/api/v1/medications/saved/2', null],
        ['post', '/api/v1/notifications/3/read', null],
        ['post', '/api/v1/notifications/3/dismiss', null],
        ['post', '/api/v1/notifications/broadcast', { message: 'hi' }],
        ['delete', '/api/v1/notifications/3', null],
        ['post', '/api/v1/onboarding/dismiss', { dismissed: true }],
        ['post', '/api/v1/onboarding/restore', null],
        ['post', '/api/v1/onboarding/tips/welcome', null],
        ['post', '/api/v1/onboarding/events', { event_key: 'seen' }],
        ['put', '/api/v1/settings/tenant', { name: 'c' }],
        ['put', '/api/v1/users/me', { full_name: 'x' }],
        // PR #391 H4: POST /users/register and PUT/DELETE /users/{id}
        // are admin-security writes and are NEVER queued — they live in
        // the H4 deny describe below, not in this queueable list.
        ['post', '/api/v1/support/feedback', { message: 'hi' }],
        ['put', '/api/v1/support/messages/2/status?status=resolved', null],
        ['delete', '/api/v1/support/messages/2', null],
        ['post', '/api/v1/workflow-templates', { name: 'w' }],
        ['put', '/api/v1/workflow-templates/abc', { name: 'w2' }],
        ['patch', '/api/v1/workflow-templates/2/status', { status: 'active' }],
        // PR #391 H4 follow-up: ALL /api/v1/admin/ routes are NOT
        // queueable (admin-security) — admin subscription plans and
        // payments moved to the deny-list describe above.
    ];
    it.each(queueableMutations)('queues %s %s', (method, url, data) => {
        const result = classifyWrite({ method, url, data });
        expect(result.queueable).toBe(true);
        expect(result.reason).toBeNull();
    });

    it('gives every queueable mutation a specific Arabic label (not the generic fallback)', () => {
        for (const [method, url, data] of queueableMutations) {
            const described = describeWrite(method.toUpperCase(), url, data);
            expect(described.label, `${method} ${url}`).not.toContain('تغيير معلّق');
            expect(described.entityKind, `${method} ${url}`).not.toBe('unknown');
        }
    });

    it('labels the new clinical/financial routes distinctly', () => {
        expect(describeWrite('DELETE', '/api/v1/prescriptions/7', {}).label).toBe('حذف وصفة طبية');
        expect(describeWrite('DELETE', '/api/v1/expenses/7', {}).label).toBe('حذف مصروف');
        expect(describeWrite('POST', '/api/v1/treatments', {}).label).toBe('إنشاء علاج');
        expect(describeWrite('POST', '/api/v1/treatments/tooth_status', {}).label).toBe('تحديث حالة سن');
        expect(describeWrite('POST', '/api/v1/inventory/receive', { material_id: 3 }).entityId).toBe('3');
        expect(describeWrite('POST', '/api/v1/patients/4/clinical-findings/bulk', {}).label).toContain('مجموعة');
        expect(describeWrite('PATCH', '/api/v1/patients/4/clinical-work-items/9/status', {}).label).toBe('تغيير حالة عنصر سريري');
        expect(describeWrite('POST', '/api/v1/patients/4/clinical-plans/2/phases/reorder', {}).label).toBe('إعادة ترتيب مراحل خطة العلاج');
        expect(describeWrite('POST', '/api/v1/laboratories/2/payments/6/allocate', {}).label).toBe('تخصيص دفعة معمل لطلب');
        expect(describeWrite('PATCH', '/api/v1/accounting/staff-compensation/2', {}).label).toBe('تعديل تعويض موظف');
    });
});

describe('serialiseParams', () => {
    it('keeps axios params for replay (salary payments carry their payload in params)', () => {
        const result = serialiseParams({ user_id: 2, month: '2026-12', amount: 5000, is_partial: false });
        expect(result.queueable).toBe(true);
        expect(result.params).toEqual({ user_id: 2, month: '2026-12', amount: 5000, is_partial: false });
    });

    it('normalises empty params to null', () => {
        expect(serialiseParams(undefined).params).toBeNull();
        expect(serialiseParams({}).params).toBeNull();
    });

    it('rejects unserialisable params', () => {
        const circular = {};
        circular.self = circular;
        expect(serialiseParams(circular).queueable).toBe(false);
        expect(serialiseParams(circular).reason).toBe('unserialisable-params');
        expect(classifyWrite({ method: 'post', url: '/api/v1/x', data: {}, params: circular }).queueable).toBe(false);
    });
});

describe('temp ids and dependencies', () => {
    it('buildOutboxItem assigns a temp id to creates and records the patient scope', () => {
        const item = buildOutboxItem(
            { method: 'post', url: '/api/v1/patients', data: { name: 'Ahmed' } },
            { id: 'q-create-1', createdAt: 1000 },
        );
        expect(item.tempId).toBe('offline:q-create-1');
        expect(item.entityId).toBe('offline:q-create-1');
        expect(item.dependsOn).toEqual([]);
        expect(isTempId(item.tempId)).toBe(true);
        expect(tempIdFor('q-create-1')).toBe('offline:q-create-1');
    });

    it('detects a dependency when a write references a temp id in the body', () => {
        const item = buildOutboxItem({
            method: 'post',
            url: '/api/v1/payments',
            data: { patient_id: 'offline:q-create-1', amount: 100 },
        });
        expect(item.dependsOn).toEqual(['q-create-1']);
        expect(item.tempId).toBeTruthy();
        expect(item.patientId).toBe('offline:q-create-1');
    });

    it('detects a dependency when a write targets a temp id in the URL', () => {
        const item = buildOutboxItem({
            method: 'put',
            url: '/api/v1/patients/offline:q-create-1',
            data: { phone: '010' },
        });
        expect(item.dependsOn).toEqual(['q-create-1']);
        expect(tempQueueIdFromUrl('/api/v1/patients/offline:q-create-1')).toBe('q-create-1');
        expect(tempQueueIdFromUrl('/api/v1/patients/42')).toBeNull();
    });

    it('does not create a temp id for non-create writes', () => {
        const item = buildOutboxItem({ method: 'put', url: '/api/v1/patients/42', data: { phone: '010' } });
        expect(item.tempId).toBeNull();
        expect(item.entityId).toBe('42');
        expect(item.dependsOn).toEqual([]);
    });

    it('collects temp queue ids from nested bodies', () => {
        const found = collectTempQueueIds({ a: [{ patient_id: 'offline:q-1' }], b: 'offline:q-2', c: 5 });
        expect([...found].sort()).toEqual(['q-1', 'q-2']);
        expect(collectTempQueueIds({ a: 1 }).size).toBe(0);
    });

    it('rewrites temp references to the real server id (numbers stay numbers in bodies)', () => {
        expect(rewriteTempReferences('/api/v1/patients/offline:q-1/payments', 'offline:q-1', '42'))
            .toBe('/api/v1/patients/42/payments');
        expect(rewriteTempReferences({ patient_id: 'offline:q-1', amount: 5 }, 'offline:q-1', '42'))
            .toEqual({ patient_id: 42, amount: 5 });
        expect(rewriteTempReferences([{ treatment_id: 'offline:q-9' }], 'offline:q-9', '7'))
            .toEqual([{ treatment_id: 7 }]);
        // A non-numeric server id stays a string.
        expect(rewriteTempReferences({ id: 'offline:q-1' }, 'offline:q-1', 'abc-123')).toEqual({ id: 'abc-123' });
    });

    it('extracts the server id from a confirmed create response', () => {
        expect(extractServerId({ id: 42, name: 'x' })).toBe(42);
        expect(extractServerId({ data: { id: 7 } })).toBe(7);
        expect(extractServerId({})).toBeNull();
        expect(extractServerId(null)).toBeNull();
        // Bulk creates have no single server id — dependents must fail loudly, not guess.
        expect(extractServerId([{ id: 1 }, { id: 2 }])).toBeNull();
    });

    it('creates the orphaned-write error with its code', () => {
        const error = createOrphanedWriteError('q-missing');
        expect(error.code).toBe('OFFLINE_ORPHANED_WRITE');
        expect(error.isOfflineOrphanedWrite).toBe(true);
        expect(error.missingQueueId).toBe('q-missing');
    });

    it('queued responses carry the temp id for chained writes', () => {
        const item = buildOutboxItem(
            { method: 'post', url: '/api/v1/patients', data: { name: 'A' } },
            { id: 'q-1', createdAt: 1000 },
        );
        const response = createQueuedResponse(item, { method: 'post' });
        expect(response.data.tempId).toBe('offline:q-1');
        expect(response.data.collapsed).toBe(false);
        const collapsed = createQueuedResponse(item, { method: 'delete' }, { collapsed: true });
        expect(collapsed.data.collapsed).toBe(true);
    });
});

describe('PR #391 H6 — dependsOn is an array (a second temp-id dependency is kept)', () => {
    it('records every temp id a write references, not just the first', () => {
        const item = buildOutboxItem({
            method: 'post',
            url: '/api/v1/payments',
            data: { patient_id: 'offline:q-p1', lab_order_id: 'offline:q-lab1', amount: 100 },
        });
        expect(item.dependsOn.sort()).toEqual(['q-lab1', 'q-p1']);
    });

    it('records dependencies from URL and body together', () => {
        const item = buildOutboxItem({
            method: 'post',
            url: '/api/v1/patients/offline:q-p1/care-sessions',
            data: { template_id: 'offline:q-t1' },
        });
        expect(item.dependsOn.sort()).toEqual(['q-p1', 'q-t1']);
    });

    it('records no dependency on its own temp id', () => {
        const item = buildOutboxItem(
            { method: 'post', url: '/api/v1/patients', data: { name: 'A' } },
            { id: 'q-self', createdAt: 1000 },
        );
        expect(item.dependsOn).toEqual([]);
    });
});

describe('PR #391 H3 — tempQueueIdForExactEntity', () => {
    it('returns the id only when the temp id is the last path segment', async () => {
        const { tempQueueIdForExactEntity } = await import('./queueable');
        expect(tempQueueIdForExactEntity('/api/v1/patients/offline:q1')).toBe('q1');
        expect(tempQueueIdForExactEntity('/api/v1/patients/offline:q1/care-sessions')).toBeNull();
        expect(tempQueueIdForExactEntity('/api/v1/patients/offline:q1/care-sessions/5')).toBeNull();
        expect(tempQueueIdForExactEntity('/api/v1/patients/42')).toBeNull();
        expect(tempQueueIdForExactEntity('/api/v1/patients/offline:q1?x=1')).toBe('q1');
    });
});

describe('PR #391 H4 — admin/security routes are never queued', () => {
    it.each([
        ['POST', '/api/v1/admin/tenants/5/impersonate'],
        ['POST', '/api/v1/admin/tenants/5/suspend'],
        ['POST', '/api/v1/admin/tenants/5/plan'],
        ['POST', '/api/v1/admin/subscriptions/plans'],
        ['PUT', '/api/v1/admin/subscriptions/plans/2'],
        ['DELETE', '/api/v1/admin/subscriptions/payments/2'],
        ['POST', '/api/v1/admin/system/config'],
        ['POST', '/api/v1/users/register'],
        ['PUT', '/api/v1/users/9'],
        ['DELETE', '/api/v1/users/9'],
        ['PATCH', '/api/v1/users/9'],
    ])('denies %s %s with admin-security', (method, url) => {
        const result = classifyWrite({ method, url, data: {} });
        expect(result.queueable).toBe(false);
        expect(result.reason).toBe('admin-security');
        expect(nonQueueableReason(url, method)).toBe('admin-security');
    });

    it('still queues the user’s own profile edit (PUT /users/me)', () => {
        expect(classifyWrite({ method: 'PUT', url: '/api/v1/users/me', data: { name: 'x' } }).queueable).toBe(true);
    });
});

describe('PR #391 H4 follow-up — non-idempotent financial/inventory POSTs are never queued', () => {
    // Verified 2026-12-03: only POST /api/v1/payments has backend
    // @idempotent (expire=120). These POSTs have none, so a replay
    // whose 2xx was lost would double-apply them.
    it.each([
        ['POST', '/api/v1/expenses'],
        ['POST', '/api/v1/accounting/salaries'],
        ['POST', '/api/v1/laboratories/2/payments'],
        ['POST', '/api/v1/inventory/receive'],
        ['POST', '/api/v1/inventory/consume'],
        ['POST', '/api/v1/clinical-charges/8/invoice'],
    ])('denies %s %s with non-idempotent-financial', (method, url) => {
        const result = classifyWrite({ method, url, data: {} });
        expect(result.queueable).toBe(false);
        expect(result.reason).toBe('non-idempotent-financial');
        expect(nonQueueableReason(url, method)).toBe('non-idempotent-financial');
        expect(buildOutboxItem({ method, url, data: {} })).toBeNull();
    });

    it('still denies a non-idempotent POST when the URL carries a query string', () => {
        // Follow-up review of 93ef59c6 (2026-12-03): the $-anchored deny
        // patterns must match before any ?query — a query string must not
        // let a non-idempotent financial POST slip into the outbox.
        expect(nonQueueableReason('/api/v1/expenses?source=mobile', 'POST')).toBe('non-idempotent-financial');
        expect(classifyWrite({ method: 'POST', url: '/api/v1/inventory/receive?batch=3', data: {} }).queueable).toBe(false);
        expect(classifyWrite({ method: 'POST', url: '/api/v1/inventory/receive?batch=3', data: {} }).reason).toBe('non-idempotent-financial');
    });

    it('still queues the idempotent-adjacent writes (DELETEs and the protected payment POST)', () => {
        // DELETE is idempotent by nature; POST /payments is protected
        // by backend @idempotent(expire=120).
        for (const [method, url] of [
            ['post', '/api/v1/payments'],
            ['delete', '/api/v1/expenses/7'],
            ['delete', '/api/v1/accounting/salaries/4'],
            ['delete', '/api/v1/laboratories/2/payments/6/allocation'],
            ['post', '/api/v1/laboratories/2/payments/6/allocate'],
        ]) {
            expect(classifyWrite({ method, url, data: {} }).queueable).toBe(true);
        }
    });
});

describe('PR #391 C1 — outbox items are stamped with the session identity', () => {
    it('stamps tenantId/userId from the recorded offline identity', async () => {
        const { setOfflineIdentity, resetOfflineIdentityForTests } = await import('./sessionScope');
        resetOfflineIdentityForTests();
        window.localStorage.clear();
        setOfflineIdentity(7, 2);
        const item = buildOutboxItem({ method: 'post', url: '/api/v1/patients', data: { name: 'A' } }, { id: 'q-id-1' });
        expect(item.tenantId).toBe(7);
        expect(item.userId).toBe(2);
        resetOfflineIdentityForTests();
        window.localStorage.clear();
    });

    it('stamps nulls when no identity was ever recorded', async () => {
        const { resetOfflineIdentityForTests } = await import('./sessionScope');
        resetOfflineIdentityForTests();
        window.localStorage.clear();
        const item = buildOutboxItem({ method: 'post', url: '/api/v1/patients', data: { name: 'A' } }, { id: 'q-id-2' });
        expect(item.tenantId).toBeNull();
        expect(item.userId).toBeNull();
    });
});
