import { api } from './apiClient';
import { isCapacitorNative } from './capacitorAuth';
import { getOfflineStore, MIRROR_TREATMENTS_STORE } from '../pwa/offline/offlineDb';
import { getMirrorPatientRecords, isTransientReadError } from '../pwa/offline/mirror';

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

export const getPatientTreatments = async (patientId) => {
    try {
        return await api.get(`/api/v1/patients/${patientId}/treatments`);
    } catch (error) {
        if (!isCapacitorNative()) throw error;
        return mirrorFallback(error, (store) => getMirrorPatientRecords(store, MIRROR_TREATMENTS_STORE, patientId));
    }
};
export const createTreatment = (data) => api.post('/api/v1/treatments', data);
export const updateTreatment = (id, data) => api.put(`/api/v1/treatments/${id}`, data);
export const deleteTreatment = (id) => api.delete(`/api/v1/treatments/${id}`);
export const updateToothStatus = (data) => api.post('/api/v1/treatments/tooth_status', data);

export const addTreatmentSession = (treatmentId, data) => api.post(`/api/v1/treatments/${treatmentId}/sessions`, data);

export const deleteTreatmentSession = (treatmentId, sessionId) => api.delete(`/api/v1/treatments/${treatmentId}/sessions/${sessionId}`);

// Clinical surface and multi-procedure endpoints (PR 1/2)
export const createMultiProcedureTreatment = (data) => api.post('/api/v1/treatments/multi-procedure', data);
export const recordToothFinding = (data) => api.post('/api/v1/treatments/finding', data);
export const recordToothSymptom = (data) => api.post('/api/v1/treatments/symptom', data);
export const getToothClinicalRecords = (patientId, toothStr) => api.get(`/api/v1/treatments/tooth/${patientId}/${toothStr}`);
