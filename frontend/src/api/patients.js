import { api } from './apiClient';
import { isCapacitorNative } from './capacitorAuth';
import { getOfflineStore } from '../pwa/offline/offlineDb';
import {
    MIRROR_PATIENTS_STORE,
    MIRROR_TOOTH_STATUS_STORE,
    MIRROR_CLINICAL_WORKSPACE_STORE,
    MIRROR_CLINICAL_WORK_ITEMS_STORE,
    MIRROR_CARE_SESSIONS_STORE,
    MIRROR_CLINICAL_PLANS_STORE,
    MIRROR_PRESCRIPTIONS_STORE,
} from '../pwa/offline/offlineDb';
import { getCachedRead, isReadCacheStale, toCachedResponse } from '../pwa/offline/readCache';
import {
    getMirrorList,
    getMirrorRecord,
    getMirrorPatientRecord,
    getMirrorPatientRecords,
    getMirrorPatientValue,
    getMirrorDirectoryPage,
    searchMirrorPatients,
    queryMirrorPayments,
    isTransientReadError,
} from '../pwa/offline/mirror';

// Capacitor-only mirror fallback: serve the request from the local data
// mirror when the server read failed; rethrow the original error when
// the mirror has nothing usable (never seeded, or stale). `read` is a
// mirror.js reader taking the offline store.
async function mirrorFallback(error, read) {
    // C3 (PR #391): fall back to cached/mirrored data ONLY on
    // network/unreachable/5xx errors. A 4xx (401/403/404) is the server
    // refusing — rethrow it, never serve cached PHI as if success.
    if (!isTransientReadError(error)) throw error;
    const res = await read(await getOfflineStore());
    if (!res) throw error;
    return res;
}

export const getCareSessionMaterialSuggestions = (patientId, workItemId) =>
    api.get(`/api/v1/patients/${patientId}/clinical-work-items/${workItemId}/material-suggestions`);
export const getCareSessionMaterialCost = (patientId, workItemId) =>
    api.get(`/api/v1/patients/${patientId}/clinical-work-items/${workItemId}/material-cost`);
export const recordCareSessionMaterials = (patientId, sessionId, data) =>
    api.post(`/api/v1/patients/${patientId}/care-sessions/${sessionId}/material-usages`, data);
export const addCareSessionAddendum = (patientId, sessionId, data) =>
    api.post(`/api/v1/patients/${patientId}/care-sessions/${sessionId}/addenda`, data);

export const searchPatients = async (query) => {
    try {
        return await api.get('/api/v1/patients/search', { params: { q: query } });
    } catch (error) {
        if (!isCapacitorNative()) throw error;
        return mirrorFallback(error, (store) => searchMirrorPatients(store, query));
    }
};
export const getPatients = async () => {
    try {
        return await api.get('/api/v1/patients');
    } catch (error) {
        if (!isCapacitorNative()) throw error;
        // H5 (PR #391): the mirror takes priority over the read cache
        // for this list — offline edits update the mirror only, so the
        // read cache (checked first before this fix) served pre-edit
        // data for up to 24h. The read cache stays as second fallback.
        // C3: a 4xx rethrows immediately, never serves cached data.
        if (!isTransientReadError(error)) throw error;
        const store = await getOfflineStore();
        const mirrored = await getMirrorList(store, MIRROR_PATIENTS_STORE);
        if (mirrored) return mirrored;
        const entry = await getCachedRead(store, '/api/v1/patients');
        if (entry && !isReadCacheStale(entry)) return toCachedResponse(entry);
        throw error;
    }
};
export const getPatientDirectory = async ({ q = '', cursor = null, limit = 30, scope = 'all' } = {}) => {
    const params = {
        q: q || undefined,
        cursor: cursor || undefined,
        limit,
        scope,
    };
    try {
        return await api.get('/api/v1/patients/directory', { params });
    } catch (error) {
        if (!isCapacitorNative()) throw error;
        if (!isTransientReadError(error)) throw error;
        const store = await getOfflineStore();
        // H5: mirror first (fresher — includes offline edits), read
        // cache second. The mirror cannot reproduce the 'today'/'mine'
        // scopes, so those use the (scoped) read cache only.
        if (scope === 'all') {
            const mirrored = await getMirrorDirectoryPage(store, { q, limit });
            if (mirrored) return mirrored;
        }
        const entry = await getCachedRead(store, '/api/v1/patients/directory', params);
        if (entry && !isReadCacheStale(entry)) return toCachedResponse(entry);
        throw error;
    }
};
export const getRecentPatientDirectory = ({ ids = [], q = '' } = {}) =>
    api.get('/api/v1/patients/directory/recent', {
        params: {
            ids: ids.join(','),
            q: q || undefined,
        },
    });
export const getPatient = async (id) => {
    try {
        return await api.get(`/api/v1/patients/${id}`);
    } catch (error) {
        if (!isCapacitorNative()) throw error;
        return mirrorFallback(error, (store) => getMirrorRecord(store, MIRROR_PATIENTS_STORE, id));
    }
};
export const createPatient = (data) => api.post('/api/v1/patients', data);
export const updatePatient = (id, data) => api.put(`/api/v1/patients/${id}`, data);
export const deletePatient = (id) => api.delete(`/api/v1/patients/${id}`);

export const getPatientTeeth = async (patientId) => {
    try {
        return await api.get(`/api/v1/patients/${patientId}/tooth_status`);
    } catch (error) {
        if (!isCapacitorNative()) throw error;
        return mirrorFallback(error, (store) => getMirrorPatientValue(store, MIRROR_TOOTH_STATUS_STORE, patientId));
    }
};
export const getPatientClinicalWorkspace = async (patientId) => {
    try {
        return await api.get(`/api/v1/patients/${patientId}/clinical-workspace`);
    } catch (error) {
        if (!isCapacitorNative()) throw error;
        return mirrorFallback(error, (store) => getMirrorPatientValue(store, MIRROR_CLINICAL_WORKSPACE_STORE, patientId));
    }
};
export const getPatientPayments = async (patientId) => {
    try {
        return await api.get(`/api/v1/patients/${patientId}/payments`);
    } catch (error) {
        if (!isCapacitorNative()) throw error;
        return mirrorFallback(error, (store) => queryMirrorPayments(store, { patient_id: patientId }));
    }
};
export const getPatientInvoice = (patientId) => api.get(`/api/v1/patients/${patientId}/invoice`);

export const getPrescriptions = async (patientId) => {
    try {
        return await api.get(`/api/v1/patients/${patientId}/prescriptions`);
    } catch (error) {
        if (!isCapacitorNative()) throw error;
        return mirrorFallback(error, (store) => getMirrorPatientRecords(store, MIRROR_PRESCRIPTIONS_STORE, patientId));
    }
};
export const getPrescriptionPrint = (prescriptionId) => api.get(`/api/v1/prescriptions/${prescriptionId}/print`);
export const createPrescription = (data) => api.post('/api/v1/prescriptions', data);
export const deletePrescription = (id) => api.delete(`/api/v1/prescriptions/${id}`);

export const getAttachments = (patientId) => api.get(`/api/v1/patients/${patientId}/attachments`);
const attachmentRequestKeys = new WeakMap();
export const uploadAttachment = (patientId, file) => {
    if (!attachmentRequestKeys.has(file)) attachmentRequestKeys.set(file, globalThis.crypto.randomUUID());
    const formData = new FormData();
    formData.append('file', file);
    return api.post('/api/v1/upload', formData, {
        params: { patient_id: patientId },
        headers: { 'Content-Type': 'multipart/form-data', 'Idempotency-Key': attachmentRequestKeys.get(file) },
    });
};
export const deleteAttachment = (id) => api.delete(`/api/v1/attachments/${id}`);
export const getDriveImageStatus = (filePath) => {
    if (!/^\/api\/v1\/upload\/drive\/[a-f0-9-]+\/content$/i.test(filePath)) throw new Error('Invalid attachment path');
    return api.get(filePath.replace(/\/content$/, '/status'));
};

export const getPatientClinicalPlans = async (patientId) => {
    try {
        return await api.get(`/api/v1/patients/${patientId}/clinical-plans`);
    } catch (error) {
        if (!isCapacitorNative()) throw error;
        return mirrorFallback(error, (store) => getMirrorPatientRecords(store, MIRROR_CLINICAL_PLANS_STORE, patientId));
    }
};
export const createPatientClinicalPlan = (patientId, data) => api.post(`/api/v1/patients/${patientId}/clinical-plans`, data);
export const getPatientClinicalPlanCandidates = (patientId, planId) =>
    api.get(`/api/v1/patients/${patientId}/clinical-plans/${planId}/candidate-work-items`);
export const addPatientClinicalPlanPhase = (patientId, planId, data) =>
    api.post(`/api/v1/patients/${patientId}/clinical-plans/${planId}/phases`, data);
export const updatePatientClinicalPlanPhase = (patientId, planId, phaseId, data) =>
    api.patch(`/api/v1/patients/${patientId}/clinical-plans/${planId}/phases/${phaseId}`, data);
export const reorderPatientClinicalPlanPhases = (patientId, planId, phaseIds) =>
    api.post(`/api/v1/patients/${patientId}/clinical-plans/${planId}/phases/reorder`, { phase_ids: phaseIds });
export const deletePatientClinicalPlanPhase = (patientId, planId, phaseId) =>
    api.delete(`/api/v1/patients/${patientId}/clinical-plans/${planId}/phases/${phaseId}`);
export const addPatientClinicalPlanItem = (patientId, planId, phaseId, data) =>
    api.post(`/api/v1/patients/${patientId}/clinical-plans/${planId}/phases/${phaseId}/items`, data);
export const removePatientClinicalPlanItem = (patientId, planId, phaseId, itemId) =>
    api.delete(`/api/v1/patients/${patientId}/clinical-plans/${planId}/phases/${phaseId}/items/${itemId}`);
export const transitionPatientClinicalPlan = (patientId, planId, data) =>
    api.post(`/api/v1/patients/${patientId}/clinical-plans/${planId}/transition`, data);

export const getPatientClinicalWorkItems = async (patientId, { includeCorrected = false } = {}) => {
    try {
        return await api.get(`/api/v1/patients/${patientId}/clinical-work-items`, { params: { include_corrected: includeCorrected } });
    } catch (error) {
        if (!isCapacitorNative()) throw error;
        return mirrorFallback(error, (store) => getMirrorPatientRecords(store, MIRROR_CLINICAL_WORK_ITEMS_STORE, patientId));
    }
};
export const createPatientClinicalFinding = (patientId, data, headers = {}) =>
    api.post(`/api/v1/patients/${patientId}/clinical-findings`, data, { headers });
export const createPatientClinicalFindingsBulk = (patientId, data, headers = {}) =>
    api.post(`/api/v1/patients/${patientId}/clinical-findings/bulk`, data, { headers });
export const createPatientClinicalProcedure = (patientId, data, headers = {}) =>
    api.post(`/api/v1/patients/${patientId}/clinical-procedures`, data, { headers });
export const createPatientClinicalProceduresBulk = (patientId, data, headers = {}) =>
    api.post(`/api/v1/patients/${patientId}/clinical-procedures/bulk`, data, { headers });
export const updatePatientClinicalWorkItem = (patientId, workItemId, data) =>
    api.patch(`/api/v1/patients/${patientId}/clinical-work-items/${workItemId}`, data);
export const correctPatientClinicalWorkItem = (patientId, workItemId, data, headers = {}) =>
    api.post(`/api/v1/patients/${patientId}/clinical-work-items/${workItemId}/correct`, data, { headers });

// Care Session APIs (Slices S18, S19, S20, S21)
export const getActiveCareSession = (patientId) =>
    api.get(`/api/v1/patients/${patientId}/care-sessions/active`);
export const getResumableCareSessionContext = (patientId) =>
    api.get(`/api/v1/patients/${patientId}/care-sessions/resumable`);
export const getPatientCareSessions = async (patientId, params = {}) => {
    try {
        return await api.get(`/api/v1/patients/${patientId}/care-sessions`, { params });
    } catch (error) {
        if (!isCapacitorNative()) throw error;
        return mirrorFallback(error, (store) => getMirrorPatientRecords(store, MIRROR_CARE_SESSIONS_STORE, patientId));
    }
};
export const getCareSession = async (patientId, sessionId) => {
    try {
        return await api.get(`/api/v1/patients/${patientId}/care-sessions/${sessionId}`);
    } catch (error) {
        if (!isCapacitorNative()) throw error;
        return mirrorFallback(error, (store) => getMirrorPatientRecord(store, MIRROR_CARE_SESSIONS_STORE, patientId, sessionId));
    }
};
export const startCareSession = (patientId, data) =>
    api.post(`/api/v1/patients/${patientId}/care-sessions`, data);
export const finishCareSession = (patientId, sessionId, data) =>
    api.post(`/api/v1/patients/${patientId}/care-sessions/${sessionId}/finish`, data);
export const transitionCareSession = (patientId, sessionId, data) =>
    api.post(`/api/v1/patients/${patientId}/care-sessions/${sessionId}/transition`, data);
export const addCareSessionStep = (patientId, sessionId, data) =>
    api.post(`/api/v1/patients/${patientId}/care-sessions/${sessionId}/steps`, data);
export const updateCareSessionStep = (patientId, sessionId, stepId, data) =>
    api.patch(`/api/v1/patients/${patientId}/care-sessions/${sessionId}/steps/${stepId}`, data);
export const applyCareSessionTemplate = (patientId, sessionId, data) =>
    api.post(`/api/v1/patients/${patientId}/care-sessions/${sessionId}/steps/from-template`, data);
export const getCareSessionSteps = (patientId, sessionId) =>
    api.get(`/api/v1/patients/${patientId}/care-sessions/${sessionId}/steps`);
export const recordCareObservation = (patientId, sessionId, data) =>
    api.post(`/api/v1/patients/${patientId}/care-sessions/${sessionId}/observations`, data);
export const getCareObservations = (patientId, sessionId, params = {}) =>
    api.get(`/api/v1/patients/${patientId}/care-sessions/${sessionId}/observations`, { params });

// Appointment Integration & Next-Visit Requests (Slice S22 / G11)
export const linkCareSessionAppointment = (patientId, sessionId, data) =>
    api.post(`/api/v1/patients/${patientId}/care-sessions/${sessionId}/link-appointment`, data);
export const suggestNextVisit = (patientId, sessionId) =>
    api.get(`/api/v1/patients/${patientId}/care-sessions/${sessionId}/suggest-next-visit`);
export const createNextVisitRequest = (patientId, sessionId, data) =>
    api.post(`/api/v1/patients/${patientId}/care-sessions/${sessionId}/next-visit-requests`, data);
export const getNextVisitRequests = (patientId, params = {}) =>
    api.get(`/api/v1/patients/${patientId}/next-visit-requests`, { params });

// Clinical Attachment Context Links (Slice S23 / G15)
export const createClinicalAttachmentLink = (patientId, data) =>
    api.post(`/api/v1/patients/${patientId}/clinical-attachment-links`, data);
export const getClinicalAttachmentLinks = (patientId, params = {}) =>
    api.get(`/api/v1/patients/${patientId}/clinical-attachment-links`, { params });
export const getClinicalAttachmentLink = (patientId, linkId) =>
    api.get(`/api/v1/patients/${patientId}/clinical-attachment-links/${linkId}`);
export const deleteClinicalAttachmentLink = (patientId, linkId) =>
    api.delete(`/api/v1/patients/${patientId}/clinical-attachment-links/${linkId}`);

// Status-Only Procedure Command (Slice S25 / G10-M16)
export const updateClinicalWorkItemStatus = (patientId, workItemId, data, options = {}) =>
    api.patch(`/api/v1/patients/${patientId}/clinical-work-items/${workItemId}/status`, data, options);

// Care Session Server Drafts (Slice S25 / G10-M17)
export const getCareSessionDraft = (patientId) =>
    api.get(`/api/v1/patients/${patientId}/care-sessions/draft`);
export const saveCareSessionDraft = (patientId, data) =>
    api.put(`/api/v1/patients/${patientId}/care-sessions/draft`, data);
export const deleteCareSessionDraft = (patientId) =>
    api.delete(`/api/v1/patients/${patientId}/care-sessions/draft`);

// Care Observation Amendment (Slice S25 / G10-M18)
export const amendCareObservation = (patientId, sessionId, observationId, data) =>
    api.post(`/api/v1/patients/${patientId}/care-sessions/${sessionId}/observations/${observationId}/amend`, data);

// Next-Visit Request Lifecycle Actions (Slice S25 / G11-M10..M13)
export const stopNextVisitRequest = (patientId, requestId, data) =>
    api.post(`/api/v1/patients/${patientId}/next-visit-requests/${requestId}/stop`, data);
export const postponeNextVisitRequest = (patientId, requestId, data) =>
    api.post(`/api/v1/patients/${patientId}/next-visit-requests/${requestId}/postpone`, data);
export const resumeNextVisitRequest = (patientId, requestId) =>
    api.post(`/api/v1/patients/${patientId}/next-visit-requests/${requestId}/resume`);
export const handoffNextVisitRequest = (patientId, requestId, data) =>
    api.post(`/api/v1/patients/${patientId}/next-visit-requests/${requestId}/handoff`, data);

// Multi-Procedure Care Session Management
export const addCareSessionProcedure = (patientId, sessionId, workItemId, data = {}) =>
    api.post(`/api/v1/patients/${patientId}/care-sessions/${sessionId}/procedures/${workItemId}`, data);
export const removeCareSessionProcedure = (patientId, sessionId, workItemId) =>
    api.delete(`/api/v1/patients/${patientId}/care-sessions/${sessionId}/procedures/${workItemId}`);
export const updateCareSessionProcedure = (patientId, sessionId, workItemId, data) =>
    api.patch(`/api/v1/patients/${patientId}/care-sessions/${sessionId}/procedures/${workItemId}`, data);



