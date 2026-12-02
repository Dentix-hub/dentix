import { api } from './apiClient';
import { isCapacitorNative } from './capacitorAuth';
import { getOfflineStore, MIRROR_APPOINTMENTS_STORE } from '../pwa/offline/offlineDb';
import { getCachedRead, isReadCacheStale, toCachedResponse } from '../pwa/offline/readCache';
import { getMirrorList, queryMirrorNextVisitRequests } from '../pwa/offline/mirror';

// Capacitor-only mirror fallback: serve the request from the local data
// mirror when the server read failed; rethrow the original error when
// the mirror has nothing usable (never seeded, or stale).
async function mirrorFallback(error, read) {
    const res = await read(await getOfflineStore());
    if (!res) throw error;
    return res;
}

export const getAppointments = async () => {
    try {
        return await api.get('/api/v1/appointments');
    } catch (error) {
        if (!isCapacitorNative()) throw error;
        const store = await getOfflineStore();
        const entry = await getCachedRead(store, '/api/v1/appointments');
        if (entry && !isReadCacheStale(entry)) return toCachedResponse(entry);
        // Second fallback: the mirror holds the same records.
        return mirrorFallback(error, (mirrorStore) => getMirrorList(mirrorStore, MIRROR_APPOINTMENTS_STORE, { sortKey: 'date_time' }));
    }
};
export const createAppointment = (data) => api.post('/api/v1/appointments', data);
export const updateAppointmentStatus = (id, status) => api.put(`/api/v1/appointments/${id}/status?status=${status}`);
export const updateAppointment = (id, data) => api.put(`/api/v1/appointments/${id}`, data);
export const deleteAppointment = (id) => api.delete(`/api/v1/appointments/${id}`);

export const getReceptionNextVisitRequests = async (params) => {
    try {
        return await api.get('/api/v1/next-visit-requests', { params });
    } catch (error) {
        if (!isCapacitorNative()) throw error;
        return mirrorFallback(error, (store) => queryMirrorNextVisitRequests(store, params));
    }
};
export const getFollowUpDashboard = (params) => api.get('/api/v1/next-visit-requests/dashboard', { params });
export const scheduleNextVisitRequest = (requestId, data) => api.post(`/api/v1/next-visit-requests/${requestId}/schedule`, data);
export const cancelNextVisitRequest = (requestId, data) => api.post(`/api/v1/next-visit-requests/${requestId}/cancel`, data);
