import { api } from './apiClient';
import {
    beginUnresolvedOperation,
    markOperationResolved,
} from '../pwa/operationRecoveryStore';
import { publishDomainInvalidation } from '../pwa/crossTabSync';

function isTerminalClientError(error) {
    const status = error?.response?.status;
    return typeof status === 'number' && status >= 400 && status < 500 && status !== 408 && status !== 429;
}

export async function executeFinancialOperation({
    operation,
    targetId = null,
    operationId = null,
    idempotencyKey = null,
    restoreEpoch = 0,
    requestFn,
}) {
    const ref = beginUnresolvedOperation({
        operationId,
        idempotencyKey,
        operation,
        targetId,
        restoreEpoch,
    });
    const headers = {
        'X-Client-Contract-Version': '2',
        'Idempotency-Key': ref.idempotencyKey,
    };
    if (restoreEpoch !== undefined && restoreEpoch !== null) {
        headers['X-Tenant-Restore-Epoch'] = String(restoreEpoch);
    }
    try {
        const res = await requestFn(headers, ref);
        markOperationResolved(ref.operationId);
        if (operation === 'payment.create' || operation === 'payment.void') {
            publishDomainInvalidation({
                scope: 'payment',
                patientId: operation === 'payment.create' ? targetId : null,
                restoreEpoch,
            });
        }
        return res;
    } catch (error) {
        // Keep unresolved operation ref on network/timeout/5xx disconnects so
        // reload + reconnect safely replays the exact same Idempotency-Key.
        if (isTerminalClientError(error)) {
            markOperationResolved(ref.operationId);
        }
        throw error;
    }
}

export const createPayment = (data, options = {}) =>
    executeFinancialOperation({
        operation: 'payment.create',
        targetId: data?.patient_id ?? null,
        operationId: options.operationId,
        idempotencyKey: options.idempotencyKey,
        restoreEpoch: options.restoreEpoch ?? 0,
        requestFn: (headers) => api.post('/api/v1/payments', data, { headers }),
    });

export const voidPayment = (id, reason = null, options = {}) =>
    executeFinancialOperation({
        operation: 'payment.void',
        targetId: id,
        operationId: options.operationId,
        idempotencyKey: options.idempotencyKey,
        restoreEpoch: options.restoreEpoch ?? 0,
        requestFn: (headers) => api.post(`/api/v1/payments/${id}/void`, reason ? { reason } : {}, { headers }),
    });

export const getPayments = (params) => (params && Object.keys(params).length > 0 ? api.get('/api/v1/payments', { params }) : api.get('/api/v1/payments'));
export const getAllPayments = (params) => (params && Object.keys(params).length > 0 ? api.get('/api/v1/payments', { params }) : api.get('/api/v1/payments'));
export const getDashboardStats = () => api.get('/api/v1/stats/dashboard');
export const getTodayPayments = () => api.get('/api/v1/payments/today/payments');
export const getTodayDebtors = () => api.get('/api/v1/payments/today/debtors');
export const deletePayment = (id) => api.delete(`/api/v1/payments/${id}`);

export const getExpenses = (params) => (params && Object.keys(params).length > 0 ? api.get('/api/v1/expenses', { params }) : api.get('/api/v1/expenses'));
export const createExpense = (data, options = {}) =>
    executeFinancialOperation({
        operation: 'expense.create',
        targetId: 'clinic',
        operationId: options.operationId,
        idempotencyKey: options.idempotencyKey,
        restoreEpoch: options.restoreEpoch ?? 0,
        requestFn: (headers) => api.post('/api/v1/expenses', data, { headers }),
    });
export const deleteExpense = (id) => api.delete(`/api/v1/expenses/${id}`);

export const getPatientAccountAdjustments = (patientId, includeVoided = false) =>
    api.get(
        `/api/v1/patient-adjustments/patient/${patientId}`,
        includeVoided ? { params: { include_voided: true } } : undefined,
    );
export const createPatientGeneralDiscount = (data, options = {}) =>
    executeFinancialOperation({
        operation: 'adjustment.discount',
        targetId: data?.patient_id ?? null,
        operationId: options.operationId,
        idempotencyKey: options.idempotencyKey,
        restoreEpoch: options.restoreEpoch ?? 0,
        requestFn: (headers) => api.post('/api/v1/patient-adjustments/discount', data, { headers }),
    });
export const createPatientRefund = (data, options = {}) =>
    executeFinancialOperation({
        operation: 'adjustment.refund',
        targetId: data?.patient_id ?? null,
        operationId: options.operationId,
        idempotencyKey: options.idempotencyKey,
        restoreEpoch: options.restoreEpoch ?? 0,
        requestFn: (headers) => api.post('/api/v1/patient-adjustments/refund', data, { headers }),
    });
export const createPatientCreditTransfer = (data, options = {}) =>
    executeFinancialOperation({
        operation: 'adjustment.transfer',
        targetId: `${data?.source_patient_id ?? ''}:${data?.destination_patient_id ?? ''}`,
        operationId: options.operationId,
        idempotencyKey: options.idempotencyKey,
        restoreEpoch: options.restoreEpoch ?? 0,
        requestFn: (headers) => api.post('/api/v1/patient-adjustments/transfer', data, { headers }),
    });
export const voidPatientAccountAdjustment = (adjustmentId, reason) =>
    api.delete(
        `/api/v1/patient-adjustments/${adjustmentId}`,
        reason ? { params: { reason } } : undefined,
    );
