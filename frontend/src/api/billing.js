import { api } from './apiClient';

export const createPayment = (data) => api.post('/api/v1/payments', data);
export const getPayments = (params) => (params && Object.keys(params).length > 0 ? api.get('/api/v1/payments', { params }) : api.get('/api/v1/payments'));
export const getAllPayments = (params) => (params && Object.keys(params).length > 0 ? api.get('/api/v1/payments', { params }) : api.get('/api/v1/payments'));
export const getFinancialStats = () => api.get('/api/v1/expenses/stats');
export const getDashboardStats = () => api.get('/api/v1/stats/dashboard');
export const getTodayPayments = () => api.get('/api/v1/payments/today/payments');
export const getTodayDebtors = () => api.get('/api/v1/payments/today/debtors');
export const deletePayment = (id) => api.delete(`/api/v1/payments/${id}`);

export const getExpenses = (params) => (params && Object.keys(params).length > 0 ? api.get('/api/v1/expenses', { params }) : api.get('/api/v1/expenses'));
export const createExpense = (data) => api.post('/api/v1/expenses', data);
export const deleteExpense = (id) => api.delete(`/api/v1/expenses/${id}`);

export const getPatientAccountAdjustments = (patientId, includeVoided = false) =>
    api.get(
        `/api/v1/patient-adjustments/patient/${patientId}`,
        includeVoided ? { params: { include_voided: true } } : undefined,
    );
export const createPatientGeneralDiscount = (data) =>
    api.post('/api/v1/patient-adjustments/discount', data);
export const createPatientRefund = (data) =>
    api.post('/api/v1/patient-adjustments/refund', data);
export const createPatientCreditTransfer = (data) =>
    api.post('/api/v1/patient-adjustments/transfer', data);
export const voidPatientAccountAdjustment = (adjustmentId, reason) =>
    api.delete(
        `/api/v1/patient-adjustments/${adjustmentId}`,
        reason ? { params: { reason } } : undefined,
    );
