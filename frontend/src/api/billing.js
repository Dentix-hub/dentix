import { assertWriteOnline } from './offlineWriteGuard';
import { api } from './apiClient';
import {
    beginUnresolvedOperation,
    fenceOperation,
    markOperationResolved,
    markOperationUncertain,
} from '../pwa/operationRecoveryStore';
import {
    discoverAuthoritativeRestoreEpoch,
    RestoreEpochUnavailableError,
} from '../pwa/restoreEpoch';
import { publishDomainInvalidation } from '../pwa/crossTabSync';
import { normalizeRestoreEpoch, useTenantStore } from '../store/tenant.store';
import { useAuthStore } from '../store/auth.store';

export const FINANCIAL_OP_OPTIONS = Symbol('dentix.financialOpOptions');

export function attachFinancialOpOptions(payload, options) {
    if (!payload || typeof payload !== 'object' || !options || typeof options !== 'object') {
        return payload;
    }
    Object.defineProperty(payload, FINANCIAL_OP_OPTIONS, {
        value: options,
        enumerable: false,
        configurable: true,
        writable: true,
    });
    return payload;
}

export function extractFinancialOpOptions(payload, explicitOptions = {}) {
    const attached = payload && typeof payload === 'object' ? payload[FINANCIAL_OP_OPTIONS] : undefined;
    if (explicitOptions && typeof explicitOptions === 'object' && Object.keys(explicitOptions).length > 0) {
        return { ...(attached || {}), ...explicitOptions };
    }
    return attached || {};
}

function isRestoreEpochMismatchError(error) {
    return (
        error?.response?.status === 409
        && error?.response?.data?.detail?.code === 'restore_epoch_mismatch'
    );
}

function isIntentInProgressError(error) {
    return (
        error?.response?.status === 409
        && error?.response?.data?.detail?.code === 'financial_intent_in_progress'
    );
}

function isIntentPayloadConflictError(error) {
    return (
        error?.response?.status === 409
        && error?.response?.data?.detail?.code === 'financial_intent_payload_conflict'
    );
}

function isIntentReconciliationRequiredError(error) {
    return (
        error?.response?.status === 409
        && error?.response?.data?.detail?.code === 'financial_intent_reconciliation_required'
    );
}

function isOfflineWriteBlockError(error) {
    return error?.isOfflineWriteBlock === true;
}

function isConfirmedTerminalValidationError(error) {
    const status = error?.response?.status;
    if (typeof status !== 'number' || status < 400 || status >= 500) return false;
    if (status === 401 || status === 403 || status === 408 || status === 429) return false;
    if (
        isRestoreEpochMismatchError(error)
        || isIntentInProgressError(error)
        || isIntentPayloadConflictError(error)
        || isIntentReconciliationRequiredError(error)
    ) {
        return false;
    }
    return true;
}

function resolveCurrentAuthScope() {
    let user = null;
    let tenant = null;
    try {
        user = typeof useAuthStore.getState === 'function' ? useAuthStore.getState()?.user : null;
    } catch {
        user = null;
    }
    try {
        tenant = typeof useTenantStore.getState === 'function' ? useTenantStore.getState()?.tenant : null;
    } catch {
        tenant = null;
    }
    const rawTenantId = tenant?.id ?? tenant?.tenant_id ?? user?.tenant_id ?? null;
    const rawUserId = user?.id ?? null;
    return {
        tenantId: rawTenantId === null || rawTenantId === undefined || rawTenantId === '' ? null : String(rawTenantId),
        userId: rawUserId === null || rawUserId === undefined || rawUserId === '' ? null : String(rawUserId),
    };
}

function isSameActiveScope(opScope) {
    const current = resolveCurrentAuthScope();
    return current.tenantId === opScope.tenantId && current.userId === opScope.userId;
}

function resolveCurrentTenantId() {
    try {
        const tenant = useTenantStore.getState?.()?.tenant;
        const user = useAuthStore.getState?.()?.user;
        return tenant?.id ?? tenant?.tenant_id ?? user?.tenant_id ?? null;
    } catch {
        return null;
    }
}

function getKnownCurrentRestoreEpoch(tenantId) {
    if (tenantId === null || tenantId === undefined || tenantId === '') return null;
    try {
        const tenantState = typeof useTenantStore.getState === 'function' ? useTenantStore.getState() : null;
        const cachedTenantId = tenantState?.restoreEpochTenantId;
        if (
            cachedTenantId === null
            || cachedTenantId === undefined
            || String(cachedTenantId) !== String(tenantId)
        ) {
            return null;
        }
        return normalizeRestoreEpoch(tenantState?.restoreEpoch);
    } catch {
        return null;
    }
}

export async function executeFinancialOperation({
    operation,
    targetId = null,
    operationId = null,
    idempotencyKey = null,
    restoreEpoch = undefined,
    confirmNewAfterFenced = false,
    requestFn,
}) {
    // Offline clicks must not advance a prior attempt or initiate epoch discovery.
    assertWriteOnline();
    const initiatingScope = resolveCurrentAuthScope();

    let resolvedRestoreEpoch;
    if (restoreEpoch !== undefined) {
        const validated = normalizeRestoreEpoch(restoreEpoch);
        if (validated === null) {
            throw new RestoreEpochUnavailableError(
                'Invalid restore epoch provided. Financial operation aborted.',
            );
        }
        resolvedRestoreEpoch = validated;
    } else {
        resolvedRestoreEpoch = await discoverAuthoritativeRestoreEpoch();
        if (!isSameActiveScope(initiatingScope)) {
            throw new RestoreEpochUnavailableError(
                'Authenticated account changed while verifying the clinic restore epoch. Financial operation aborted.',
            );
        }
    }

    const knownCurrentEpoch = getKnownCurrentRestoreEpoch(initiatingScope.tenantId);
    if (knownCurrentEpoch !== null && resolvedRestoreEpoch < knownCurrentEpoch) {
        const staleErr = new RestoreEpochUnavailableError(
            'Refusing to dispatch financial operation with a stale restore epoch older than the current tenant epoch.',
        );
        staleErr.staleRestoreEpoch = true;
        staleErr.discoveredEpoch = resolvedRestoreEpoch;
        staleErr.currentRestoreEpoch = knownCurrentEpoch;
        throw staleErr;
    }

    const ref = beginUnresolvedOperation({
        operationId,
        idempotencyKey,
        operation,
        targetId,
        restoreEpoch: resolvedRestoreEpoch,
        scope: initiatingScope,
        confirmNewAfterFenced: Boolean(confirmNewAfterFenced),
    });

    const opScope = { tenantId: ref.tenantId, userId: ref.userId };
    const attemptId = ref.lastAttemptId;
    const wasFreshAttempt = ref.attemptCount === 1 && ref.outcomeUncertain === false;
    const exactIdentity = {
        scope: opScope,
        idempotencyKey: ref.idempotencyKey,
        restoreEpoch: resolvedRestoreEpoch,
    };

    const headers = {
        'X-Client-Contract-Version': '2',
        'Idempotency-Key': ref.idempotencyKey,
        'X-Tenant-Restore-Epoch': String(resolvedRestoreEpoch),
    };

    try {
        const res = await requestFn(headers, ref);
        markOperationResolved(ref.entryKey, exactIdentity);
        if (isSameActiveScope(opScope)) {
            const tenantId = resolveCurrentTenantId();
            if (operation === 'payment.create' || operation === 'payment.void' || operation === 'payment.allocate') {
                publishDomainInvalidation({
                    scope: 'payment',
                    patientId: operation === 'payment.create' ? targetId : null,
                    tenantId,
                    restoreEpoch: resolvedRestoreEpoch,
                });
            } else if (
                operation === 'adjustment.discount'
                || operation === 'adjustment.refund'
                || operation === 'installment.plan.create'
            ) {
                publishDomainInvalidation({
                    scope: 'finance',
                    patientId: targetId ?? null,
                    tenantId,
                    restoreEpoch: resolvedRestoreEpoch,
                });
            } else if (operation === 'adjustment.transfer') {
                const pair = String(targetId ?? '')
                    .split(':')
                    .map((part) => part.trim())
                    .filter(Boolean);
                if (pair.length > 0) {
                    for (const pid of new Set(pair)) {
                        publishDomainInvalidation({
                            scope: 'finance',
                            patientId: pid,
                            tenantId,
                            restoreEpoch: resolvedRestoreEpoch,
                        });
                    }
                } else {
                    publishDomainInvalidation({
                        scope: 'finance',
                        patientId: null,
                        tenantId,
                        restoreEpoch: resolvedRestoreEpoch,
                    });
                }
            } else if (operation === 'installment.collect') {
                publishDomainInvalidation({
                    scope: 'finance',
                    patientId: null,
                    tenantId,
                    restoreEpoch: resolvedRestoreEpoch,
                });
            }
        }
        return res;
    } catch (error) {
        if (isRestoreEpochMismatchError(error)) {
            // Preserve the failed pre-restore operation as fenced (NEVER delete or auto-retry).
            let fencedRef = fenceOperation(ref.entryKey, {
                reason: 'restore_epoch_mismatch',
                ...exactIdentity,
            });
            let refreshedEpoch = null;
            if (isSameActiveScope(opScope) && fencedRef !== null) {
                try {
                    refreshedEpoch = await discoverAuthoritativeRestoreEpoch({ forceRefresh: true });
                    if (refreshedEpoch !== null && isSameActiveScope(opScope)) {
                        fencedRef = fenceOperation(ref.entryKey, {
                            reason: 'restore_epoch_mismatch',
                            currentRestoreEpoch: refreshedEpoch,
                            ...exactIdentity,
                        });
                    }
                } catch {
                    // Keep entry fenced without guessing epoch + 1.
                }
            }
            if (error && typeof error === 'object') {
                error.restoreEpochMismatch = true;
                error.refreshedRestoreEpoch = refreshedEpoch;
                error.fencedOperation = fencedRef || ref;
            }
            throw error;
        }

        if (isIntentPayloadConflictError(error)) {
            // Preserve the unresolved ref as fenced for manual reconciliation (NEVER wipe it).
            const fencedRef = fenceOperation(ref.entryKey, {
                reason: 'payload_conflict',
                currentRestoreEpoch: resolvedRestoreEpoch,
                ...exactIdentity,
            });
            if (error && typeof error === 'object') {
                error.payloadConflict = true;
                error.fencedOperation = fencedRef || ref;
            }
            throw error;
        }

        if (isIntentReconciliationRequiredError(error)) {
            // Preserve the ambiguous Idempotency-Key as fenced for manual reconciliation (NEVER wipe it).
            const fencedRef = fenceOperation(ref.entryKey, {
                reason: 'reconciliation_required',
                currentRestoreEpoch: resolvedRestoreEpoch,
                ...exactIdentity,
            });
            if (error && typeof error === 'object') {
                error.reconciliationRequired = true;
                error.fencedOperation = fencedRef || ref;
            }
            throw error;
        }

        // Only clear an entry on offline block or terminal 4xx when it was a fresh,
        // non-concurrent, never-previously-dispatched attempt. Reused/uncertain retries
        // preserve their Idempotency-Key intact to prevent duplicate persisted writes.
        if (isOfflineWriteBlockError(error) || isConfirmedTerminalValidationError(error)) {
            if (wasFreshAttempt) {
                markOperationResolved(ref.entryKey, {
                    ...exactIdentity,
                    onlyIfFreshAttemptId: attemptId,
                });
            }
            throw error;
        }

        // Network/timeout/5xx/401/403/408/429/in-progress/unknown outcome: mark uncertain
        // and keep the exact Idempotency-Key persisted for safe reload + retry.
        markOperationUncertain(ref.entryKey, exactIdentity);
        throw error;
    }
}

export const createPayment = (data, options = {}) => {
    const opOptions = extractFinancialOpOptions(data, options);
    return executeFinancialOperation({
        operation: 'payment.create',
        targetId: data?.patient_id ?? null,
        operationId: opOptions.operationId,
        idempotencyKey: opOptions.idempotencyKey,
        restoreEpoch: opOptions.restoreEpoch,
        confirmNewAfterFenced: Boolean(opOptions.confirmNewAfterFenced),
        requestFn: (headers) => api.post('/api/v1/payments', data, { headers }),
    });
};

export const voidPayment = (id, reason = null, options = {}) =>
    executeFinancialOperation({
        operation: 'payment.void',
        targetId: id,
        operationId: options.operationId,
        idempotencyKey: options.idempotencyKey,
        restoreEpoch: options.restoreEpoch,
        confirmNewAfterFenced: Boolean(options.confirmNewAfterFenced),
        requestFn: (headers) => api.post(`/api/v1/payments/${id}/void`, reason ? { reason } : {}, { headers }),
    });

export const getPayments = (params) => (params && Object.keys(params).length > 0 ? api.get('/api/v1/payments', { params }) : api.get('/api/v1/payments'));
export const getAllPayments = (params) => (params && Object.keys(params).length > 0 ? api.get('/api/v1/payments', { params }) : api.get('/api/v1/payments'));
export const getDashboardStats = () => api.get('/api/v1/stats/dashboard');
export const getTodayPayments = () => api.get('/api/v1/payments/today/payments');
export const getTodayDebtors = () => api.get('/api/v1/payments/today/debtors');
export const deletePayment = async (id) => {
    const res = await api.delete(`/api/v1/payments/${id}`);
    publishDomainInvalidation({
        scope: 'payment',
        patientId: null,
        tenantId: resolveCurrentTenantId(),
    });
    return res;
};

export const getExpenses = (params) => (params && Object.keys(params).length > 0 ? api.get('/api/v1/expenses', { params }) : api.get('/api/v1/expenses'));
export const createExpense = (data, options = {}) => {
    const opOptions = extractFinancialOpOptions(data, options);
    return executeFinancialOperation({
        operation: 'expense.create',
        targetId: 'clinic',
        operationId: opOptions.operationId,
        idempotencyKey: opOptions.idempotencyKey,
        restoreEpoch: opOptions.restoreEpoch,
        confirmNewAfterFenced: Boolean(opOptions.confirmNewAfterFenced),
        requestFn: (headers) => api.post('/api/v1/expenses', data, { headers }),
    });
};
export const deleteExpense = (id) => api.delete(`/api/v1/expenses/${id}`);

export const getPatientAccountAdjustments = (patientId, includeVoided = false) =>
    api.get(
        `/api/v1/patient-adjustments/patient/${patientId}`,
        includeVoided ? { params: { include_voided: true } } : undefined,
    );
export const createPatientGeneralDiscount = (data, options = {}) => {
    const opOptions = extractFinancialOpOptions(data, options);
    return executeFinancialOperation({
        operation: 'adjustment.discount',
        targetId: data?.patient_id ?? null,
        operationId: opOptions.operationId,
        idempotencyKey: opOptions.idempotencyKey,
        restoreEpoch: opOptions.restoreEpoch,
        confirmNewAfterFenced: Boolean(opOptions.confirmNewAfterFenced),
        requestFn: (headers) => api.post('/api/v1/patient-adjustments/discount', data, { headers }),
    });
};
export const createPatientRefund = (data, options = {}) => {
    const opOptions = extractFinancialOpOptions(data, options);
    return executeFinancialOperation({
        operation: 'adjustment.refund',
        targetId: data?.patient_id ?? null,
        operationId: opOptions.operationId,
        idempotencyKey: opOptions.idempotencyKey,
        restoreEpoch: opOptions.restoreEpoch,
        confirmNewAfterFenced: Boolean(opOptions.confirmNewAfterFenced),
        requestFn: (headers) => api.post('/api/v1/patient-adjustments/refund', data, { headers }),
    });
};
export const createPatientCreditTransfer = (data, options = {}) => {
    const opOptions = extractFinancialOpOptions(data, options);
    return executeFinancialOperation({
        operation: 'adjustment.transfer',
        targetId: `${data?.source_patient_id ?? ''}:${data?.destination_patient_id ?? ''}`,
        operationId: opOptions.operationId,
        idempotencyKey: opOptions.idempotencyKey,
        restoreEpoch: opOptions.restoreEpoch,
        confirmNewAfterFenced: Boolean(opOptions.confirmNewAfterFenced),
        requestFn: (headers) => api.post('/api/v1/patient-adjustments/transfer', data, { headers }),
    });
};
export const voidPatientAccountAdjustment = async (adjustmentId, reason) => {
    const res = await api.delete(
        `/api/v1/patient-adjustments/${adjustmentId}`,
        reason ? { params: { reason } } : undefined,
    );
    const rows = res?.data?.data ?? res?.data;
    const patientIds = Array.isArray(rows)
        ? [...new Set(rows.map((r) => r?.patient_id).filter((pid) => pid !== undefined && pid !== null))]
        : [];
    const tenantId = resolveCurrentTenantId();
    if (patientIds.length > 0) {
        for (const pid of patientIds) {
            publishDomainInvalidation({ scope: 'finance', patientId: pid, tenantId });
        }
    } else {
        publishDomainInvalidation({ scope: 'finance', patientId: null, tenantId });
    }
    return res;
};

export const getCreditOptions = (paymentId, patientId) =>
    api.get(`/api/v1/payments/${paymentId}/allocation-options`, { params: { patient_id: patientId } });

export const allocateCredit = (paymentId, payload) =>
    executeFinancialOperation({
        operation: 'payment.allocate',
        targetId: paymentId,
        requestFn: (headers) => api.post(`/api/v1/payments/${paymentId}/allocations`, payload, { headers }),
    });
