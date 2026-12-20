import { api } from './apiClient';

export const getPatientInstallments = (patientId) =>
    api.get(`/api/v1/installments/patients/${patientId}`).then((res) => res.data);

export const getDueInstallments = (daysAhead = 7) =>
    api.get(`/api/v1/installments/due?days_ahead=${daysAhead}`).then((res) => res.data);

export const createInstallmentPlan = (payload) =>
    api.post('/api/v1/installments/plans', payload).then((res) => res.data);

export const collectInstallmentPayment = (planId, payload) =>
    api.post(`/api/v1/installments/plans/${planId}/collect`, payload).then((res) => res.data);

export const cancelInstallmentPlan = (planId) =>
    api.post(`/api/v1/installments/plans/${planId}/cancel`).then((res) => res.data);
