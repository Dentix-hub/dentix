import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from './apiClient';
import { cancelInstallmentPlan } from './installments';
import { publishDomainInvalidation } from '../pwa/crossTabSync';
import { useAuthStore } from '../store/auth.store';
import { useTenantStore } from '../store/tenant.store';

vi.mock('../pwa/crossTabSync', () => ({
    publishDomainInvalidation: vi.fn(),
}));

function createDeferred() {
    let resolve;
    let reject;
    const promise = new Promise((res, rej) => {
        resolve = res;
        reject = rej;
    });
    return { promise, resolve, reject };
}

function setScope({ userId = 10, tenantId = 7, restoreEpoch = 3 } = {}) {
    useAuthStore.setState({
        user: userId === null ? null : { id: userId, tenant_id: tenantId, role: 'clinic_owner' },
        isAuthenticated: userId !== null,
        isLoading: false,
    });
    useTenantStore.setState({
        tenant: tenantId === null ? null : { id: tenantId, name: 'Synthetic Clinic' },
        restoreEpoch,
        restoreEpochTenantId: tenantId === null ? null : String(tenantId),
    });
}

describe('BUG-01 cancelInstallmentPlan cross-tab invalidation scoping', () => {
    let postSpy;

    beforeEach(() => {
        vi.clearAllMocks();
        setScope({ userId: 10, tenantId: 7, restoreEpoch: 3 });
        postSpy = vi.spyOn(api, 'post');
    });

    afterEach(() => {
        postSpy?.mockRestore();
        useAuthStore.setState({ user: null, isAuthenticated: false, isLoading: false });
        useTenantStore.getState().clearTenant();
    });

    it('publishes finance invalidation scoped with initiating tenantId and restoreEpoch when scope is unchanged', async () => {
        postSpy.mockResolvedValueOnce({
            data: { data: { id: 42, patient_id: 55, status: 'cancelled' } },
        });

        const result = await cancelInstallmentPlan(42);

        expect(result).toEqual({ data: { id: 42, patient_id: 55, status: 'cancelled' } });
        expect(publishDomainInvalidation).toHaveBeenCalledTimes(1);
        expect(publishDomainInvalidation).toHaveBeenCalledWith({
            scope: 'finance',
            patientId: 55,
            tenantId: 7,
            restoreEpoch: 3,
        });
    });

    it('does NOT publish invalidation if tenant or user changes while cancel request is in flight', async () => {
        const deferred = createDeferred();
        postSpy.mockReturnValueOnce(deferred.promise);

        const promise = cancelInstallmentPlan(42);

        // Switch clinic/user before the response arrives.
        setScope({ userId: 20, tenantId: 8, restoreEpoch: 0 });
        deferred.resolve({
            data: { data: { id: 42, patient_id: 55, status: 'cancelled' } },
        });

        await promise;
        expect(publishDomainInvalidation).not.toHaveBeenCalled();
    });

    it('does NOT publish invalidation if restoreEpoch changes while cancel request is in flight', async () => {
        const deferred = createDeferred();
        postSpy.mockReturnValueOnce(deferred.promise);

        const promise = cancelInstallmentPlan(42);

        // Restore advances epoch for the same tenant mid-request.
        setScope({ userId: 10, tenantId: 7, restoreEpoch: 4 });
        deferred.resolve({
            data: { data: { id: 42, patient_id: 55, status: 'cancelled' } },
        });

        await promise;
        expect(publishDomainInvalidation).not.toHaveBeenCalled();
    });

    it('does NOT publish an unscoped invalidation event when initiating tenant or restoreEpoch is unavailable', async () => {
        setScope({ userId: 10, tenantId: 7, restoreEpoch: null });
        postSpy.mockResolvedValueOnce({
            data: { data: { id: 42, patient_id: 55, status: 'cancelled' } },
        });

        await cancelInstallmentPlan(42);
        expect(publishDomainInvalidation).not.toHaveBeenCalled();

        setScope({ userId: null, tenantId: null, restoreEpoch: null });
        postSpy.mockResolvedValueOnce({
            data: { data: { id: 42, patient_id: 55, status: 'cancelled' } },
        });

        await cancelInstallmentPlan(42);
        expect(publishDomainInvalidation).not.toHaveBeenCalled();
    });
});
