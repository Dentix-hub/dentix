import { api } from './apiClient';
import { executeFinancialOperation } from './billing';

export const getPatientInstallments = (patientId) =>
    api.get(`/api/v1/installments/patients/${patientId}`).then((res) => res.data);

export const getDueInstallments = (daysAhead = 7) =>
    api.get(`/api/v1/installments/due?days_ahead=${daysAhead}`).then((res) => res.data);

export const createInstallmentPlan = (payload, options = {}) =>
    executeFinancialOperation({
        operation: 'installment.plan.create',
        targetId: payload?.patient_id ?? null,
        operationId: options.operationId,
        idempotencyKey: options.idempotencyKey,
        restoreEpoch: options.restoreEpoch ?? 0,
        requestFn: (headers) => api.post('/api/v1/installments/plans', payload, { headers }),
    }).then((res) => res.data);

export const collectInstallmentPayment = (planId, payload, options = {}) =>
    executeFinancialOperation({
        operation: 'installment.collect',
        targetId: planId,
        operationId: options.operationId,
        idempotencyKey: options.idempotencyKey,
        restoreEpoch: options.restoreEpoch ?? 0,
        requestFn: (headers) => api.post(`/api/v1/installments/plans/${planId}/collect`, payload, { headers }),
    }).then((res) => res.data);

export const cancelInstallmentPlan = (planId) =>
    api.post(`/api/v1/installments/plans/${planId}/cancel`).then((res) => res.data);
