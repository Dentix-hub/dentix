import { api } from './apiClient';
import { executeFinancialOperation, extractFinancialOpOptions } from './billing';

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

export const cancelInstallmentPlan = (planId) =>
    api.post(`/api/v1/installments/plans/${planId}/cancel`).then((res) => res.data);
