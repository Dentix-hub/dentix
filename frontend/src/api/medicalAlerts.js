import { api } from './apiClient';

/**
 * Evaluate Phase 1B medical alert rules for a patient and clinical context.
 * Returns { enabled, alerts, requires_confirmation, disclaimer_key }.
 */
export const evaluateMedicalAlerts = (payload) =>
    api.post('/api/v1/medical-alerts/evaluate', payload).then((res) => res.data);

/**
 * Record an explicit clinician acknowledgement for a CONFIRM medical alert.
 * Stores IDs and structured keys only (zero free text / PHI).
 */
export const confirmMedicalAlert = (payload) =>
    api.post('/api/v1/medical-alerts/confirm', payload).then((res) => res.data);

/**
 * Fetch structured confirmation audit rows for a patient.
 */
export const getPatientMedicalAlertConfirmations = (patientId) =>
    api.get(`/api/v1/medical-alerts/patients/${patientId}/confirmations`).then((res) => res.data);
