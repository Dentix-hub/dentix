import { describe, expect, it, vi } from 'vitest';
import { QueryClient, QueryObserver } from '@tanstack/react-query';
import { queryKeys } from '@/lib/queryClient';
import { financeKeys } from '@/features/finance/queryKeys';
import {
    belongsToOwner,
    invalidateSavedActionQueries,
    isAuthoritativeSavedReceipt,
    ownerScopeOf,
    planSavedActionInvalidations,
    retireStaleOwnerActionQueries,
} from './invalidateSavedActionQueries';

const receipt = (overrides = {}) => ({
    action_id: 'act-1',
    draft_id: 'draft-1',
    conversation_id: 'conv-1',
    version: 2,
    state: 'succeeded',
    saved: true,
    executed: true,
    execution_status: 'succeeded',
    execution_id: 'exec-1',
    target_entity_type: 'payment',
    target_entity_id: '551',
    patient_id: 1001,
    ...overrides,
});

const draft = (overrides = {}) => ({
    action_id: 'act-1',
    draft_id: 'draft-1',
    conversation_id: 'conv-1',
    version: 2,
    patient_id: 1001,
    tool_name: 'create_payment',
    ...overrides,
});

const scope = (overrides = {}) => ({
    ownerKey: '1:201',
    contextKind: 'patient',
    contextPatientId: 1001,
    ...overrides,
});

function seed(client, keys, ownerKey) {
    for (const key of keys) {
        client.setQueryData(ownerKey ? [...key, { ownerKey }] : key, { synthetic: true });
    }
}

function invalidated(client, key, ownerKey) {
    const state = client.getQueryState(ownerKey ? [...key, { ownerKey }] : key);
    return Boolean(state?.isInvalidated);
}

describe('isAuthoritativeSavedReceipt', () => {
    it('accepts only a verified, bound domain commit', () => {
        expect(isAuthoritativeSavedReceipt(receipt(), draft())).toBe(true);
        expect(isAuthoritativeSavedReceipt(receipt({ saved: false }), draft())).toBe(false);
        expect(isAuthoritativeSavedReceipt(receipt({ state: 'succeeded', execution_status: 'execution_deferred' }), draft())).toBe(false);
        expect(isAuthoritativeSavedReceipt(receipt({ execution_id: null }), draft())).toBe(false);
        expect(isAuthoritativeSavedReceipt(receipt({ draft_id: 'other-draft' }), draft())).toBe(false);
        expect(isAuthoritativeSavedReceipt(receipt({ version: 3 }), draft())).toBe(false);
        expect(isAuthoritativeSavedReceipt(receipt({ conversation_id: 'other-conv' }), draft())).toBe(false);
        expect(isAuthoritativeSavedReceipt(null, draft())).toBe(false);
    });
});

describe('planSavedActionInvalidations', () => {
    it('returns an empty plan for validation-only, stale and unsuccessful receipts', () => {
        expect(planSavedActionInvalidations({ result: receipt({ saved: false }), draft: draft(), scope: scope() }).keys).toEqual([]);
        expect(planSavedActionInvalidations({ result: receipt({ state: 'failed' }), draft: draft(), scope: scope() }).keys).toEqual([]);
        expect(planSavedActionInvalidations({ result: receipt({ execution_id: null }), draft: draft(), scope: scope() }).keys).toEqual([]);
        expect(planSavedActionInvalidations({ result: receipt({ version: 99 }), draft: draft(), scope: scope() }).keys).toEqual([]);
    });

    it('uses the authoritative patient id and only the four affected entity domains', () => {
        const plan = planSavedActionInvalidations({
            result: receipt({ target_entity_type: 'patient', target_entity_id: 9001, patient_id: 9001 }),
            draft: draft({ patient_id: 1001 }),
            scope: scope({ contextKind: 'general', contextPatientId: null }),
        });
        expect(plan.keys).toContainEqual(queryKeys.patient(9001));
        expect(plan.keys).toContainEqual(queryKeys.patients);
        expect(plan.keys).not.toContainEqual(queryKeys.patient(1001));
        expect(plan.keys.some((key) => key[0] === 'finance')).toBe(false);
    });

    it('does not accept a draft patient id that is outside the current context', () => {
        const plan = planSavedActionInvalidations({
            result: receipt({ target_entity_type: 'payment', patient_id: undefined }),
            draft: draft({ patient_id: 2002 }),
            scope: scope({ contextPatientId: 1001 }),
        });
        expect(plan.patientId).toBe(null);
        expect(plan.keys).toEqual([financeKeys.paymentsRoot()]);
    });

    it('plans care-session and clinical invalidation only for the authorized patient', () => {
        const plan = planSavedActionInvalidations({
            result: receipt({ target_entity_type: 'care_session', target_entity_id: '77', patient_id: undefined }),
            draft: draft({ patient_id: 1001 }),
            scope: scope(),
        });
        expect(plan.clinical).toBe(true);
        expect(plan.keys).toContainEqual(queryKeys.patientCareSessionsRoot(1001));
    });
});

describe('invalidateSavedActionQueries with a real query cache', () => {
    it('refreshes only the saved entity view and leaves other patients and entities fresh', () => {
        const client = new QueryClient();
        const patientA = [queryKeys.patientPayments(1001)];
        const patientB = [queryKeys.patientPayments(2002), queryKeys.patient(2002)];
        const unrelated = [queryKeys.expenses, queryKeys.allPayments, queryKeys.labs];
        seed(client, [...patientA, ...patientB, ...unrelated]);

        const plan = planSavedActionInvalidations({ result: receipt(), draft: draft(), scope: scope() });
        invalidateSavedActionQueries(client, plan, '1:201');

        for (const key of patientA) expect(invalidated(client, key)).toBe(true);
        expect(invalidated(client, ['dashboard', 'stats'])).toBe(false); // other view not mounted
        for (const key of patientB) expect(invalidated(client, key)).toBe(false);
        // The patient summary and other patient views stay fresh: only the
        // payment view was affected by this receipt.
        expect(invalidated(client, queryKeys.patient(1001))).toBe(false);
        for (const key of unrelated) expect(invalidated(client, key)).toBe(false);
    });

    it('refreshes filtered view variants of the saved entity by prefix', () => {
        const client = new QueryClient();
        const filteredPayments = financeKeys.payments({ search: 'synthetic', page: 2 });
        const filteredAccount = financeKeys.patientAccount(1001, { scope: 'all_time' });
        seed(client, [filteredPayments, filteredAccount]);
        const plan = planSavedActionInvalidations({ result: receipt(), draft: draft(), scope: scope() });
        invalidateSavedActionQueries(client, plan, '1:201');
        expect(invalidated(client, filteredPayments)).toBe(true);
        expect(invalidated(client, filteredAccount)).toBe(true);
    });

    it('refreshes live string-id views and rejects conflicting receipt patient ids', () => {
        const client = new QueryClient();
        const key = queryKeys.patientPayments('1001');
        seed(client, [key]);
        const mismatched = planSavedActionInvalidations({
            result: receipt({ patient_id: 2002 }), draft: draft(), scope: scope(),
        });
        invalidateSavedActionQueries(client, mismatched, '1:201');
        expect(invalidated(client, key)).toBe(false);

        const matching = planSavedActionInvalidations({ result: receipt(), draft: draft(), scope: scope() });
        invalidateSavedActionQueries(client, matching, '1:201');
        expect(invalidated(client, key)).toBe(true);
    });

    it('scopes existing clinical invalidation to the current owner and receipt patient', () => {
        const client = new QueryClient();
        const key = queryKeys.patientClinicalWorkspace('1001');
        seed(client, [key], '1:201');
        seed(client, [key], '2:201');
        seed(client, [queryKeys.patientClinicalWorkspace('2002')]);
        const plan = planSavedActionInvalidations({
            result: receipt({ target_entity_type: 'care_session' }), draft: draft(), scope: scope(),
        });
        invalidateSavedActionQueries(client, plan, '1:201');
        expect(invalidated(client, key, '1:201')).toBe(true);
        expect(invalidated(client, key, '2:201')).toBe(false);
        expect(invalidated(client, queryKeys.patientClinicalWorkspace('2002'))).toBe(false);
    });

    it('does not perform a global refresh', () => {
        const client = new QueryClient();
        const untouched = ['dashboard', 'stats'];
        seed(client, [queryKeys.patientPayments(1001), untouched]);
        const plan = planSavedActionInvalidations({ result: receipt(), draft: draft(), scope: scope() });
        invalidateSavedActionQueries(client, plan, '1:201');
        expect(invalidated(client, untouched)).toBe(false);
        expect(client.getQueryCache().getAll().every((q) => q.queryKey[0] !== 'patient' || invalidated(client, q.queryKey))).toBe(true);
    });

    it('refetches the mounted appointment view while unrelated mounted views retain data', async () => {
        const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } });
        const target = queryKeys.appointments;
        const unrelated = queryKeys.patientClinicalWorkspace('2002');
        client.setQueryData(target, ['prior booking']);
        client.setQueryData(unrelated, ['prior chart']);
        const refreshAppointments = vi.fn(async () => ['prior booking', 'saved booking']);
        const refreshOtherChart = vi.fn(async () => []);
        const stopAppointments = new QueryObserver(client, {
            queryKey: target, queryFn: refreshAppointments,
        }).subscribe(() => {});
        const stopChart = new QueryObserver(client, {
            queryKey: unrelated, queryFn: refreshOtherChart,
        }).subscribe(() => {});

        try {
            const plan = planSavedActionInvalidations({
                result: receipt({ target_entity_type: 'appointment' }), draft: draft(), scope: scope(),
            });
            invalidateSavedActionQueries(client, plan, '1:201');
            await vi.waitFor(() => expect(client.getQueryData(target)).toContain('saved booking'));
            expect(refreshAppointments).toHaveBeenCalledTimes(1);
            expect(refreshOtherChart).not.toHaveBeenCalled();
            expect(client.getQueryData(unrelated)).toEqual(['prior chart']);
        } finally {
            stopAppointments();
            stopChart();
            client.clear();
        }
    });

    it('refreshes the current owner scoped variant but never another owner cache', () => {
        const client = new QueryClient();
        const key = queryKeys.appointments;
        seed(client, [key], '1:201');
        seed(client, [key], '2:999');
        const plan = planSavedActionInvalidations({
            result: receipt({ target_entity_type: 'appointment' }),
            draft: draft(),
            scope: scope(),
        });
        invalidateSavedActionQueries(client, plan, '1:201');
        expect(invalidated(client, key, '1:201')).toBe(true);
        expect(invalidated(client, key, '2:999')).toBe(false);
        expect(ownerScopeOf([...key, { ownerKey: '1:201' }])).toBe('1:201');
        expect(belongsToOwner([...key, { ownerKey: '2:999' }], '1:201')).toBe(false);
    });

    it('never invalidates on an unsuccessful receipt', () => {
        const client = new QueryClient();
        seed(client, [queryKeys.patientPayments(1001)]);
        const plan = planSavedActionInvalidations({
            result: receipt({ state: 'execution_deferred', saved: false, executed: false, execution_status: 'execution_deferred', execution_id: null }),
            draft: draft(),
            scope: scope(),
        });
        invalidateSavedActionQueries(client, plan, '1:201');
        expect(invalidated(client, queryKeys.patientPayments(1001))).toBe(false);
    });

    it('removes only a previous owner scoped cache on role/tenant/user switch', () => {
        const client = new QueryClient();
        seed(client, [queryKeys.patient(1001)], '1:201');
        seed(client, [queryKeys.patient(1001)], '7:555');
        seed(client, [queryKeys.patient(1001)]);
        retireStaleOwnerActionQueries(client, '1:201');
        expect(client.getQueryState([...queryKeys.patient(1001), { ownerKey: '7:555' }])).toBeUndefined();
        expect(client.getQueryState([...queryKeys.patient(1001), { ownerKey: '1:201' }])).toBeDefined();
        expect(client.getQueryState(queryKeys.patient(1001))).toBeDefined();
    });
});
