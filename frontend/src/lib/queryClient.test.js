import { describe, expect, it } from 'vitest';

import { getSessionQueryClient, queryClient, queryKeys, setQueryClientOwner } from './queryClient';
import { financeKeys } from '@/features/finance/queryKeys';


describe('queryClient mutation safety', () => {
    it('does not retry state-changing requests by default', () => {
        expect(queryClient.getDefaultOptions().mutations.retry).toBe(false);
    });
});

describe('authenticated query cache isolation', () => {
    it.each([
        ['user', { id: 2, tenant_id: 10, role: 'doctor' }, 10],
        ['clinic', { id: 1, tenant_id: 20, role: 'doctor' }, 20],
        ['role', { id: 1, tenant_id: 10, role: 'assistant' }, 10],
        ['logout', null, null],
    ])('isolates real clinical and financial queries after a %s change', (_, nextUser, nextTenant) => {
        const user = { id: 1, tenant_id: 10, role: 'doctor' };
        setQueryClientOwner(user, 10);
        const original = getSessionQueryClient();
        const clinical = queryKeys.patientClinicalWorkspace('45');
        const financial = financeKeys.patientAccount(45);
        original.setQueryData(clinical, { synthetic: 'initial' });
        original.setQueryData(financial, { synthetic: 'initial' });

        setQueryClientOwner({ ...user }, 10);
        expect(getSessionQueryClient()).toBe(original);
        expect(original.getQueryData(clinical)).toEqual({ synthetic: 'initial' });
        setQueryClientOwner(nextUser, nextTenant);
        const current = getSessionQueryClient();
        expect(current).not.toBe(original);
        expect(original.getQueryData(clinical)).toBeUndefined();
        // An earlier mutation may still settle against its original client.
        original.setQueryData(financial, { synthetic: 'late' });
        expect(current.getQueryData(clinical)).toBeUndefined();
        expect(current.getQueryData(financial)).toBeUndefined();
        original.clear();
        setQueryClientOwner(null, null);
    });
});
