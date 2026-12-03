import { api } from './apiClient';
import { isCapacitorNative } from './capacitorAuth';
import {
    getOfflineStore,
    MIRROR_MATERIALS_STORE,
    MIRROR_STOCK_STORE,
    MIRROR_CATEGORIES_STORE,
    MIRROR_WAREHOUSES_STORE,
} from '../pwa/offline/offlineDb';
import { getMirrorList, getMirrorRecord, isTransientReadError } from '../pwa/offline/mirror';

// Capacitor-only mirror fallback: serve the request from the local data
// mirror when the server read failed; rethrow the original error when
// the mirror has nothing usable (never seeded, or stale).
async function mirrorFallback(error, read) {
    // C3 (PR #391): fall back to cached/mirrored data ONLY on
    // network/unreachable/5xx errors. A 4xx (401/403/404) is the server
    // refusing — rethrow it, never serve cached PHI as if success.
    if (!isTransientReadError(error)) throw error;
    const res = await read(await getOfflineStore());
    if (!res) throw error;
    return res;
}

// Warehouses
export const getWarehouses = async () => {
    try {
        return await api.get('/api/v1/inventory/warehouses');
    } catch (error) {
        if (!isCapacitorNative()) throw error;
        return mirrorFallback(error, (store) => getMirrorList(store, MIRROR_WAREHOUSES_STORE));
    }
};
export const createWarehouse = (data) => api.post('/api/v1/inventory/warehouses', data);
export const deleteWarehouse = (id) => api.delete(`/api/v1/inventory/warehouses/${id}`);

// Materials
export const getMaterials = async () => {
    try {
        return await api.get('/api/v1/inventory/materials');
    } catch (error) {
        if (!isCapacitorNative()) throw error;
        return mirrorFallback(error, (store) => getMirrorList(store, MIRROR_MATERIALS_STORE));
    }
};
export const createMaterial = (data) => api.post('/api/v1/inventory/materials', data);
export const updateMaterial = (id, data) => api.put(`/api/v1/inventory/materials/${id}`, data);
export const deleteMaterial = (id) => api.delete(`/api/v1/inventory/materials/${id}`);

// Stock
export const getStockSummary = async () => {
    try {
        return await api.get('/api/v1/inventory/stock');
    } catch (error) {
        if (!isCapacitorNative()) throw error;
        return mirrorFallback(error, (store) => getMirrorList(store, MIRROR_STOCK_STORE));
    }
};
export const receiveStock = (data) => api.post('/api/v1/inventory/receive', data);
export const consumeStock = (items) => api.post('/api/v1/inventory/consume', items);

// Alerts
// Alerts
// Alerts
export const getExpiryAlerts = (days = 30) => api.get('/api/v1/inventory/alerts/expiry?days=' + days);

// Smart Learning
export const openSession = (data) => api.post('/api/v1/inventory/sessions', data);
export const closeSession = (sessionId, data) => api.post(`/api/v1/inventory/sessions/${sessionId}/close`, data);
export const getActiveSessions = () => api.get('/api/v1/inventory/sessions/active');
export const getMaterialStock = async (materialId) => {
    try {
        return await api.get(`/api/v1/inventory/materials/${materialId}/stock`);
    } catch (error) {
        if (!isCapacitorNative()) throw error;
        return mirrorFallback(error, (store) => getMirrorRecord(store, MIRROR_STOCK_STORE, materialId));
    }
};
export const getProcedureWeights = (arg) => {
    const params = typeof arg === 'object' ? arg : { material_id: arg };
    return api.get('/api/v1/inventory/weights', { params });
};
export const setProcedureWeight = (data) => api.post('/api/v1/inventory/weights', data);
export const deleteProcedureWeight = (id) => api.delete(`/api/v1/inventory/weights/${id}`);

// Material Categories (Phase 3)
export const getCategories = async () => {
    try {
        return await api.get('/api/v1/inventory/categories');
    } catch (error) {
        if (!isCapacitorNative()) throw error;
        return mirrorFallback(error, (store) => getMirrorList(store, MIRROR_CATEGORIES_STORE));
    }
};
export const createCategory = (data) => api.post('/api/v1/inventory/categories', data);
export const getCategoryMaterials = (categoryId) => api.get(`/api/v1/inventory/categories/${categoryId}/materials`);

// Category-based Suggestions (Phase 3)
export const getSuggestedMaterials = (procedureId, doctorId = null) => {
    const params = doctorId ? { doctor_id: doctorId } : {};
    return api.get(`/api/v1/inventory/smart/suggestions-categories/${procedureId}`, { params });
};

// Treatment Material Usage (Phase 3)
export const getTreatmentMaterials = (treatmentId) => api.get(`/api/v1/treatments/${treatmentId}/materials`);
export const saveTreatmentMaterials = (treatmentId, materials) => api.post(`/api/v1/treatments/${treatmentId}/materials`, materials);
