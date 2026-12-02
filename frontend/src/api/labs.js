import { api } from './apiClient';
import { isCapacitorNative } from './capacitorAuth';
import {
    getOfflineStore,
    MIRROR_LABORATORIES_STORE,
} from '../pwa/offline/offlineDb';
import { getMirrorList, queryMirrorLabOrders } from '../pwa/offline/mirror';

// Capacitor-only mirror fallback: serve the request from the local data
// mirror when the server read failed; rethrow the original error when
// the mirror has nothing usable (never seeded, or stale).
async function mirrorFallback(error, read) {
    const res = await read(await getOfflineStore());
    if (!res) throw error;
    return res;
}

export const getLaboratories = async () => {
    try {
        return await api.get('/api/v1/laboratories');
    } catch (error) {
        if (!isCapacitorNative()) throw error;
        return mirrorFallback(error, (store) => getMirrorList(store, MIRROR_LABORATORIES_STORE));
    }
};
export const createLaboratory = (data) => api.post('/api/v1/laboratories', data);
export const updateLaboratory = (id, data) => api.put(`/api/v1/laboratories/${id}`, data);
export const deleteLaboratory = (id) => api.delete(`/api/v1/laboratories/${id}`);

export const getLabOrders = async (params = {}) => {
    try {
        return await api.get('/api/v1/lab-orders', { params });
    } catch (error) {
        if (!isCapacitorNative()) throw error;
        return mirrorFallback(error, (store) => queryMirrorLabOrders(store, params));
    }
};
export const getPatientLabOrders = async (patientId) => {
    try {
        return await api.get(`/api/v1/patients/${patientId}/lab_orders`);
    } catch (error) {
        if (!isCapacitorNative()) throw error;
        return mirrorFallback(error, (store) => queryMirrorLabOrders(store, { patient_id: patientId }));
    }
};
export const createLabOrder = (data) => api.post('/api/v1/lab-orders', data);
export const dispatchLabHandoff = (patientId, workItemId, data) =>
    api.post(`/api/v1/patients/${patientId}/clinical-work-items/${workItemId}/lab-handoff`, data);
export const updateLabOrder = (id, data) => api.put(`/api/v1/lab-orders/${id}`, data);
export const deleteLabOrder = (id) => api.delete(`/api/v1/lab-orders/${id}`);
export const getLabOrdersStats = () => api.get('/api/v1/lab-orders/stats/summary');
export const getLabStats = (labId) => api.get(`/api/v1/laboratories/${labId}/stats`);
export const getLabPayments = (labId) => api.get(`/api/v1/laboratories/${labId}/payments`);
export const createLabPayment = (labId, data) => api.post(`/api/v1/laboratories/${labId}/payments`, data);
export const allocateLabPayment = (labId, paymentId, labOrderId) =>
    api.post(`/api/v1/laboratories/${labId}/payments/${paymentId}/allocate`, { lab_order_id: labOrderId });
export const deallocateLabPayment = (labId, paymentId) =>
    api.delete(`/api/v1/laboratories/${labId}/payments/${paymentId}/allocation`);
