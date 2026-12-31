import { api } from './apiClient';
import { useAuthStore } from '../store/auth.store';
import { useTenantStore } from '../store/tenant.store';

export const getCareSessionMaterialSuggestions = (patientId, workItemId) =>
    api.get(`/api/v1/patients/${patientId}/clinical-work-items/${workItemId}/material-suggestions`);
export const getCareSessionMaterialCost = (patientId, workItemId) =>
    api.get(`/api/v1/patients/${patientId}/clinical-work-items/${workItemId}/material-cost`);
export const recordCareSessionMaterials = (patientId, sessionId, data) =>
    api.post(`/api/v1/patients/${patientId}/care-sessions/${sessionId}/material-usages`, data);
export const addCareSessionAddendum = (patientId, sessionId, data) =>
    api.post(`/api/v1/patients/${patientId}/care-sessions/${sessionId}/addenda`, data);

export const normalizeSearchDigits = (value = '') =>
    String(value ?? '').replace(/[٠-٩۰-۹]/g, (ch) => {
        const code = ch.charCodeAt(0);
        if (code >= 0x0660 && code <= 0x0669) return String(code - 0x0660);
        if (code >= 0x06f0 && code <= 0x06f9) return String(code - 0x06f0);
        return ch;
    });

export const getPatients = () => api.get('/api/v1/patients');
export const searchFinancePatients = ({ q = '', limit = 25 } = {}) =>
    api.get('/api/v1/patients/finance-lookup', {
        params: {
            q: normalizeSearchDigits(q).trim() || undefined,
            limit,
        },
    });
export const getPatientDirectory = ({ q = '', cursor = null, limit = 30, scope = 'all' } = {}) =>
    api.get('/api/v1/patients/directory', {
        params: {
            q: q || undefined,
            cursor: cursor || undefined,
            limit,
            scope,
        },
    });
export const getRecentPatientDirectory = ({ ids = [], q = '' } = {}) =>
    api.get('/api/v1/patients/directory/recent', {
        params: {
            ids: ids.join(','),
            q: q || undefined,
        },
    });
export const getPatient = (id) => api.get(`/api/v1/patients/${id}`);
export const createPatient = (data) => api.post('/api/v1/patients', data);
export const updatePatient = (id, data) => api.put(`/api/v1/patients/${id}`, data);
export const deletePatient = (id) => api.delete(`/api/v1/patients/${id}`);
export const restorePatient = (id) => api.post(`/api/v1/patients/${id}/restore`);

export const getPatientTeeth = (patientId) => api.get(`/api/v1/patients/${patientId}/tooth_status`);
export const getPatientClinicalWorkspace = (patientId) => api.get(`/api/v1/patients/${patientId}/clinical-workspace`);
export const getPatientPayments = (patientId) => api.get(`/api/v1/patients/${patientId}/payments`);
export const getPatientInvoice = (patientId) => api.get(`/api/v1/patients/${patientId}/invoice`);

export const getPrescriptionPrint = (prescriptionId) => api.get(`/api/v1/prescriptions/${prescriptionId}/print`);
export const createPrescription = (data) => api.post('/api/v1/prescriptions', data);

export const getAttachments = (patientId) => api.get(`/api/v1/patients/${patientId}/attachments`);
const MAX_PENDING_ATTACHMENT_RECORDS = 64;
const MAX_FINGERPRINT_BYTES = 10 * 1024 * 1024;
const MAX_PENDING_BYTE_BYTES = 16 * 1024 * 1024;
const pendingAttachmentRecords = [];
const fallbackAttachmentUploads = new WeakMap();
const inFlightByFile = new WeakMap();

const normalizeScopePart = (value) => (
    value === null || value === undefined || value === '' ? '' : String(value)
);

const readState = (store, key) => {
    try {
        return store?.getState?.()?.[key] ?? null;
    } catch {
        return null;
    }
};

const resolveAttachmentAuthScope = () => {
    const user = readState(useAuthStore, 'user');
    const tenant = readState(useTenantStore, 'tenant');
    return {
        tenantId: normalizeScopePart(tenant?.id ?? tenant?.tenant_id ?? user?.tenant_id),
        actorId: normalizeScopePart(user?.id),
    };
};

const assertAttachmentScope = (expected) => {
    const current = resolveAttachmentAuthScope();
    if (current.tenantId !== expected.tenantId || current.actorId !== expected.actorId) {
        throw new Error('Attachment upload cancelled: active actor or tenant changed');
    }
};

const createAttachmentIdempotencyKey = () => globalThis.crypto.randomUUID();

const readFileBytes = async (file, preferFileReader) => {
    if (!(file.size <= MAX_FINGERPRINT_BYTES)) return null;
    const readArrayBuffer = async () => {
        if (typeof file.arrayBuffer !== 'function') return null;
        try {
            const buffer = await file.arrayBuffer();
            return buffer ? new Uint8Array(buffer) : null;
        } catch {
            return null;
        }
    };
    const readWithFileReader = () => new Promise((resolve) => {
        if (typeof FileReader === 'undefined') return resolve(null);
        try {
            const reader = new FileReader();
            reader.onload = () => {
                try {
                    resolve(reader.result ? new Uint8Array(reader.result) : null);
                } catch {
                    resolve(null);
                }
            };
            reader.onerror = reader.onabort = () => resolve(null);
            reader.readAsArrayBuffer(file);
        } catch {
            resolve(null);
        }
    });
    const readers = preferFileReader ? [readWithFileReader, readArrayBuffer] : [readArrayBuffer, readWithFileReader];
    for (const read of readers) {
        const bytes = await read();
        if (bytes) return bytes;
    }
    return null;
};

const digestFileBytes = async (bytes) => {
    const subtle = globalThis.crypto?.subtle;
    if (typeof subtle?.digest !== 'function') return null;
    try {
        const digest = await subtle.digest('SHA-256', bytes);
        return Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, '0')).join('');
    } catch {
        return null;
    }
};

const bytesEqual = (a, b) => a.length === b.length && a.every((byte, index) => byte === b[index]);

const createRecordSlot = (key, bytes = null) => {
    const find = () => pendingAttachmentRecords.find((record) => (
        record.key === key && (bytes === null ? record.bytes === null : bytesEqual(record.bytes, bytes))
    ));
    return {
        get: () => find()?.entry,
        set: (entry) => {
            const existing = find();
            if (existing) {
                existing.entry = entry;
                return;
            }
            const incomingBytes = bytes?.length ?? 0;
            let totalBytes = pendingAttachmentRecords.reduce((sum, record) => sum + (record.bytes?.length ?? 0), 0);
            while (
                pendingAttachmentRecords.length >= MAX_PENDING_ATTACHMENT_RECORDS
                || totalBytes + incomingBytes > MAX_PENDING_BYTE_BYTES
            ) {
                const index = pendingAttachmentRecords.findIndex((record) => !record.entry?.inFlight);
                if (index === -1) return;
                totalBytes -= pendingAttachmentRecords[index].bytes?.length ?? 0;
                pendingAttachmentRecords.splice(index, 1);
            }
            pendingAttachmentRecords.push({ key, bytes, entry });
        },
        clear: (entry) => {
            const index = pendingAttachmentRecords.findIndex((record) => (
                record.key === key && record.entry === entry
            ));
            if (index !== -1) pendingAttachmentRecords.splice(index, 1);
        },
    };
};

const createWeakSlot = (file, scopeKey) => ({
    get: () => fallbackAttachmentUploads.get(file)?.get(scopeKey),
    set: (entry) => {
        const scopeMap = fallbackAttachmentUploads.get(file) ?? new Map();
        fallbackAttachmentUploads.set(file, scopeMap);
        scopeMap.set(scopeKey, entry);
    },
    clear: (entry) => {
        const scopeMap = fallbackAttachmentUploads.get(file);
        if (scopeMap?.get(scopeKey) !== entry) return;
        scopeMap.delete(scopeKey);
        if (scopeMap.size === 0) fallbackAttachmentUploads.delete(file);
    },
});

const isDefinitiveAttachmentError = (error, wasAmbiguous) => {
    if (error?.isOfflineWriteBlock === true) return !wasAmbiguous;
    const status = error?.response?.status;
    if (typeof status !== 'number' || status < 400 || status >= 500) return false;
    if (status === 408 || status === 429) return false;
    return !((status === 401 || status === 403) && wasAmbiguous);
};

const resolveAttachmentSlot = async (patientId, file, scope) => {
    const { tenantId, actorId } = scope;
    const patientPart = normalizeScopePart(patientId);
    const filenamePart = typeof file?.name === 'string' ? file.name : '';
    if (typeof Blob !== 'undefined' && file instanceof Blob) {
        const hasSubtle = typeof globalThis.crypto?.subtle?.digest === 'function';
        const bytes = await readFileBytes(file, !hasSubtle);
        if (bytes !== null) {
            const digest = await digestFileBytes(bytes);
            const scopeParts = [tenantId, actorId, patientPart, filenamePart, bytes.length];
            if (digest !== null) {
                return createRecordSlot(JSON.stringify([...scopeParts, digest]));
            }
            return createRecordSlot(JSON.stringify(scopeParts), bytes);
        }
    }
    if (file && typeof file === 'object') {
        return createWeakSlot(file, JSON.stringify([tenantId, actorId, patientPart, filenamePart]));
    }
    return null;
};

export const uploadAttachment = (patientId, file) => {
    const scope = resolveAttachmentAuthScope();
    const fileScopeKey = `${scope.tenantId}\0${scope.actorId}\0${normalizeScopePart(patientId)}`;
    if (file && typeof file === 'object') {
        const existing = inFlightByFile.get(file)?.get(fileScopeKey);
        if (existing) return existing;
    }

    const run = (async () => {
        const slot = await resolveAttachmentSlot(patientId, file, scope);
        assertAttachmentScope(scope);
        let entry = slot?.get();
        if (entry?.inFlight) return entry.inFlight;
        if (!entry) {
            entry = { key: createAttachmentIdempotencyKey(), ambiguous: false, inFlight: null };
            slot?.set(entry);
        }

        const formData = new FormData();
        formData.append('file', file);
        const wasAmbiguous = entry.ambiguous;
        let rawRequest;
        try {
            rawRequest = Promise.resolve(api.post('/api/v1/upload', formData, {
                params: { patient_id: patientId },
                headers: { 'Content-Type': 'multipart/form-data', 'Idempotency-Key': entry.key },
            }));
        } catch (syncError) {
            rawRequest = Promise.reject(syncError);
        }

        const trackedRequest = rawRequest.then(
            (response) => {
                entry.inFlight = null;
                slot?.clear(entry);
                return response;
            },
            (error) => {
                entry.inFlight = null;
                if (isDefinitiveAttachmentError(error, wasAmbiguous)) slot?.clear(entry);
                else entry.ambiguous = true;
                throw error;
            },
        );
        entry.inFlight = trackedRequest;
        return trackedRequest;
    })();

    if (file && typeof file === 'object') {
        const scopeMap = inFlightByFile.get(file) ?? new Map();
        inFlightByFile.set(file, scopeMap);
        scopeMap.set(fileScopeKey, run);
        const cleanup = () => {
            if (scopeMap.get(fileScopeKey) !== run) return;
            scopeMap.delete(fileScopeKey);
            if (scopeMap.size === 0) inFlightByFile.delete(file);
        };
        run.then(cleanup, cleanup);
    }
    return run;
};
export const deleteAttachment = (id) => api.delete(`/api/v1/attachments/${id}`);
export const getDriveImageStatus = (filePath) => {
    if (!/^\/api\/v1\/upload\/drive\/[a-f0-9-]+\/content$/i.test(filePath)) throw new Error('Invalid attachment path');
    return api.get(filePath.replace(/\/content$/, '/status'));
};
export const getPatientClinicalPlans = (patientId) => api.get(`/api/v1/patients/${patientId}/clinical-plans`);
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

export const getPatientClinicalWorkItems = (patientId, { includeCorrected = false } = {}) =>
    api.get(`/api/v1/patients/${patientId}/clinical-work-items`, { params: { include_corrected: includeCorrected } });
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

// Care Session APIs (Slices S18, S19, S20, S21)
export const getActiveCareSession = (patientId) =>
    api.get(`/api/v1/patients/${patientId}/care-sessions/active`);
export const getResumableCareSessionContext = (patientId) =>
    api.get(`/api/v1/patients/${patientId}/care-sessions/resumable`);
export const getPatientCareSessions = (patientId, params = {}) =>
    api.get(`/api/v1/patients/${patientId}/care-sessions`, { params });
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
export const recordCareObservation = (patientId, sessionId, data) =>
    api.post(`/api/v1/patients/${patientId}/care-sessions/${sessionId}/observations`, data);

// Clinical Attachment Context Links (Slice S23 / G15)
export const createClinicalAttachmentLink = (patientId, data) =>
    api.post(`/api/v1/patients/${patientId}/clinical-attachment-links`, data);
export const getClinicalAttachmentLinks = (patientId, params = {}) =>
    api.get(`/api/v1/patients/${patientId}/clinical-attachment-links`, { params });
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



