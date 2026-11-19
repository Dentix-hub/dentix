import { queryKeys } from '@/lib/queryClient';

/**
 * Centrally invalidates all clinical-related queries for a given patient.
 * Ensures odontogram, clinical workspace, treatment plans, plan overlays,
 * care sessions, teeth statuses, and treatment history stay strictly consistent
 * after any clinical mutation (treatments, findings, procedures, lab handoffs).
 *
 * @param {import('@tanstack/react-query').QueryClient} queryClient
 * @param {string|number} patientId
 * @param {import('@tanstack/react-query').QueryFilters['predicate']} [predicate]
 */
export const invalidatePatientClinicalQueries = (queryClient, patientId, predicate) => {
    if (!queryClient || !patientId) return;

    const invalidate = (queryKey) => queryClient.invalidateQueries(
        predicate ? { queryKey, predicate } : { queryKey },
    );
    const pid = String(patientId);
    const pidNum = Number(patientId);

    // 1. Clinical Workspace (odontogram projection)
    invalidate(queryKeys.patientClinicalWorkspace(pid));
    if (!Number.isNaN(pidNum) && pidNum !== pid) {
        invalidate(queryKeys.patientClinicalWorkspace(pidNum));
    }

    // 2. Clinical Treatment Plans & candidates
    invalidate(queryKeys.patientClinicalPlans(pid));
    if (!Number.isNaN(pidNum) && pidNum !== pid) {
        invalidate(queryKeys.patientClinicalPlans(pidNum));
    }
    invalidate(['patient', pid, 'clinical-plans']);
    invalidate(['patient', pidNum, 'clinical-plans']);

    // 3. Care Sessions (active, resumable, list)
    invalidate(['patient', pid, 'care-sessions']);
    invalidate(['patient', pidNum, 'care-sessions']);

    // 4. Treatments history
    invalidate(queryKeys.patientTreatments(pid));
    if (!Number.isNaN(pidNum) && pidNum !== pid) {
        invalidate(queryKeys.patientTreatments(pidNum));
    }

    // 5. Patient Teeth status
    invalidate(queryKeys.patientTeeth(pid));
    if (!Number.isNaN(pidNum) && pidNum !== pid) {
        invalidate(queryKeys.patientTeeth(pidNum));
    }

    // 6. Plan overlay query / cache if any
    invalidate(['patientPlanOverlay', pid]);
    invalidate(['patientPlanOverlay', pidNum]);
};

/**
 * Invalidates all cached patient clinical queries across any patient when a
 * clinic-wide setting (such as procedure chart appearance styles) changes.
 *
 * @param {import('@tanstack/react-query').QueryClient} queryClient
 */
export const invalidateAllPatientsClinicalQueries = (queryClient) => {
    if (!queryClient) return;
    queryClient.invalidateQueries({
        predicate: (query) => {
            const key = query.queryKey;
            if (!Array.isArray(key) || key[0] !== 'patient') return false;
            return [
                'clinical-workspace',
                'clinical-plans',
                'care-sessions',
                'treatments',
                'teeth',
            ].includes(key[2]);
        },
    });
    queryClient.invalidateQueries({ queryKey: ['patientPlanOverlay'] });
};
