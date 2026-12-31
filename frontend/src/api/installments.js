import { api } from './apiClient';
import { executeFinancialOperation, extractFinancialOpOptions } from './billing';
import { publishDomainInvalidation } from '../pwa/crossTabSync';
import { useAuthStore } from '../store/auth.store';
import { normalizeRestoreEpoch, useTenantStore } from '../store/tenant.store';

function readActiveTenantScope() {
    let user = null;
    let tenantState = null;
    try {
        user = typeof useAuthStore.getState === 'function' ? useAuthStore.getState()?.user : null;
    } catch {
        user = null;
    }
    try {
        tenantState = typeof useTenantStore.getState === 'function' ? useTenantStore.getState() : null;
    } catch {
        tenantState = null;
    }
    const tenant = tenantState?.tenant ?? null;
    const rawTenantId = tenant?.id ?? tenant?.tenant_id ?? user?.tenant_id ?? null;
    const rawUserId = user?.id ?? null;
    const tenantId = rawTenantId === null || rawTenantId === undefined || rawTenantId === ''
        ? null
        : String(rawTenantId);
    const userId = rawUserId === null || rawUserId === undefined || rawUserId === ''
        ? null
        : String(rawUserId);

    let restoreEpoch = null;
    if (tenantId !== null) {
        const cachedTenantId = tenantState?.restoreEpochTenantId;
        if (
            cachedTenantId !== null
            && cachedTenantId !== undefined
            && String(cachedTenantId) === tenantId
        ) {
            restoreEpoch = normalizeRestoreEpoch(tenantState?.restoreEpoch);
        }
        if (restoreEpoch === null) {
            const tenantObjId = tenant?.id ?? tenant?.tenant_id ?? null;
            if (tenantObjId !== null && String(tenantObjId) === tenantId) {
                restoreEpoch = normalizeRestoreEpoch(tenant?.restore_epoch ?? tenant?.tenant?.restore_epoch);
            }
        }
        if (restoreEpoch === null) {
            const userTenantId = user?.tenant_id ?? null;
            if (userTenantId !== null && String(userTenantId) === tenantId) {
                restoreEpoch = normalizeRestoreEpoch(user?.restore_epoch);
            }
        }
    }

    return {
        rawTenantId,
        tenantId,
        userId,
        restoreEpoch,
    };
}

export const getPatientInstallments = (patientId) =>
    api.get(`/api/v1/installments/patients/${patientId}`).then((res) => res.data);

export const getDueInstallments = (daysAhead = 7) =>
    api.get(`/api/v1/installments/due?days_ahead=${daysAhead}`).then((res) => res.data);

export const createInstallmentPlan = (payload, options = {}) => {
    const opOptions = extractFinancialOpOptions(payload, options);
    return executeFinancialOperation({
        operation: 'installment.plan.create',
        targetId: payload?.patient_id ?? null,
        operationId: opOptions.operationId,
        idempotencyKey: opOptions.idempotencyKey,
        restoreEpoch: opOptions.restoreEpoch,
        confirmNewAfterFenced: Boolean(opOptions.confirmNewAfterFenced),
        requestFn: (headers) => api.post('/api/v1/installments/plans', payload, { headers }),
    }).then((res) => res.data);
};

export const collectInstallmentPayment = (planId, payload, options = {}) => {
    const opOptions = extractFinancialOpOptions(payload, options);
    return executeFinancialOperation({
        operation: 'installment.collect',
        targetId: planId,
        operationId: opOptions.operationId,
        idempotencyKey: opOptions.idempotencyKey,
        restoreEpoch: opOptions.restoreEpoch,
        confirmNewAfterFenced: Boolean(opOptions.confirmNewAfterFenced),
        requestFn: (headers) => api.post(`/api/v1/installments/plans/${planId}/collect`, payload, { headers }),
    }).then((res) => res.data);
};

export const cancelInstallmentPlan = async (planId) => {
    const initiatingScope = readActiveTenantScope();
    const res = await api.post(`/api/v1/installments/plans/${planId}/cancel`);
    const payload = res.data;
    const currentScope = readActiveTenantScope();
    const isSameScope = (
        initiatingScope.tenantId !== null
        && initiatingScope.restoreEpoch !== null
        && currentScope.tenantId === initiatingScope.tenantId
        && currentScope.userId === initiatingScope.userId
        && currentScope.restoreEpoch === initiatingScope.restoreEpoch
    );
    if (isSameScope) {
        publishDomainInvalidation({
            scope: 'finance',
            patientId: payload?.data?.patient_id ?? payload?.patient_id ?? null,
            tenantId: initiatingScope.rawTenantId,
            restoreEpoch: initiatingScope.restoreEpoch,
        });
    }
    return payload;
};
