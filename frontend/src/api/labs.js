import { api } from './apiClient';
import { executeFinancialOperation } from './billing';

export const getLaboratories = () => api.get('/api/v1/laboratories');
export const createLaboratory = (data) => api.post('/api/v1/laboratories', data);
export const updateLaboratory = (id, data) => api.put(`/api/v1/laboratories/${id}`, data);
export const deleteLaboratory = (id) => api.delete(`/api/v1/laboratories/${id}`);

export const getLabOrders = (params = {}) => api.get('/api/v1/lab-orders', { params });
export const getPatientLabOrders = (patientId) => api.get(`/api/v1/patients/${patientId}/lab_orders`);
export const createLabOrder = (data) => api.post('/api/v1/lab-orders', data);
export const dispatchLabHandoff = (patientId, workItemId, data) =>
    api.post(`/api/v1/patients/${patientId}/clinical-work-items/${workItemId}/lab-handoff`, data);
export const updateLabOrder = (id, data) => api.put(`/api/v1/lab-orders/${id}`, data);
export const deleteLabOrder = (id) => api.delete(`/api/v1/lab-orders/${id}`);
export const getLabOrdersStats = () => api.get('/api/v1/lab-orders/stats/summary');
export const getUpcomingLabAlerts = () => api.get('/api/v1/lab-orders/alerts/upcoming');
export const getLaboratoriesPerformance = () => api.get('/api/v1/laboratories/performance/summary');
export const getLabStats = (labId) => api.get(`/api/v1/laboratories/${labId}/stats`);
export const getLabPayments = (labId) => api.get(`/api/v1/laboratories/${labId}/payments`);
export const createLabPayment = (labId, data, options = {}) =>
    executeFinancialOperation({
        operation: 'lab_payment.create',
        targetId: data?.lab_order_id ? `${labId}:${data.lab_order_id}` : labId,
        operationId: options.operationId,
        idempotencyKey: options.idempotencyKey,
        restoreEpoch: options.restoreEpoch,
        confirmNewAfterFenced: Boolean(options.confirmNewAfterFenced),
        requestFn: (headers) => api.post(`/api/v1/laboratories/${labId}/payments`, data, { headers }),
    });
export const allocateLabPayment = (labId, paymentId, labOrderId) =>
    api.post(`/api/v1/laboratories/${labId}/payments/${paymentId}/allocate`, { lab_order_id: labOrderId });
export const deallocateLabPayment = (labId, paymentId) =>
    api.delete(`/api/v1/laboratories/${labId}/payments/${paymentId}/allocation`);

