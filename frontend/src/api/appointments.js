import { api } from './apiClient';
import { isCapacitorNative } from './capacitorAuth';
import { getOfflineStore, MIRROR_APPOINTMENTS_STORE } from '../pwa/offline/offlineDb';
import { getCachedRead, isReadCacheStale, toCachedResponse } from '../pwa/offline/readCache';
import { getMirrorList, isTransientReadError, queryMirrorNextVisitRequests } from '../pwa/offline/mirror';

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

export const getAppointments = async () => {
    try {
        return await api.get('/api/v1/appointments');
    } catch (error) {
        if (!isCapacitorNative()) throw error;
        // H5 (PR #391): mirror first (includes offline edits), read
        // cache second. C3: a 4xx rethrows immediately.
        if (!isTransientReadError(error)) throw error;
        const store = await getOfflineStore();
        const mirrored = await getMirrorList(store, MIRROR_APPOINTMENTS_STORE, { sortKey: 'date_time' });
        if (mirrored) return mirrored;
        const entry = await getCachedRead(store, '/api/v1/appointments');
        if (entry && !isReadCacheStale(entry)) return toCachedResponse(entry);
        throw error;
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
