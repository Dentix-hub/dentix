import { queryKeys } from '@/lib/queryClient';
import { financeKeys } from '@/features/finance/queryKeys';
import { publishDomainInvalidation } from '@/pwa/crossTabSync';

/**
 * Centrally invalidates all clinical-related queries for a given patient.
 * Ensures odontogram, clinical workspace, treatment plans, plan overlays,
 * care sessions, teeth statuses, billing/lab caches, finance summaries,
 * and inventory caches stay strictly consistent after any clinical mutation.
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
    const hasNumericPid = !Number.isNaN(pidNum) && pidNum !== pid;

    // 1. Clinical Workspace (odontogram projection)
    invalidate(queryKeys.patientClinicalWorkspace(pid));
    if (hasNumericPid) {
        invalidate(queryKeys.patientClinicalWorkspace(pidNum));
    }

    // 2. Clinical Treatment Plans & candidates
    invalidate(queryKeys.patientClinicalPlans(pid));
    if (hasNumericPid) {
        invalidate(queryKeys.patientClinicalPlans(pidNum));
    }
    invalidate(['patient', pid, 'clinical-plans']);
    invalidate(['patient', pidNum, 'clinical-plans']);

    // 3. Care Sessions (active, resumable, list)
    invalidate(['patient', pid, 'care-sessions']);
    invalidate(['patient', pidNum, 'care-sessions']);

    // 4. Treatments history, clinical work items, lab orders, & payments
    invalidate(queryKeys.patientTreatments(pid));
    if (hasNumericPid) {
        invalidate(queryKeys.patientTreatments(pidNum));
    }
    invalidate(['patient', pid, 'clinical-work-items']);
    if (hasNumericPid) {
        invalidate(['patient', pidNum, 'clinical-work-items']);
    }
    invalidate(['patient', pid, 'lab-orders']);
    if (hasNumericPid) {
        invalidate(['patient', pidNum, 'lab-orders']);
    }
    invalidate(['patient', pid, 'payments']);
    if (hasNumericPid) {
        invalidate(['patient', pidNum, 'payments']);
    }
    invalidate(['patient-clinical-charges', pid]);
    if (hasNumericPid) {
        invalidate(['patient-clinical-charges', pidNum]);
    }
    invalidate(['patient', pid, 'adjustments']);
    if (hasNumericPid) {
        invalidate(['patient', pidNum, 'adjustments']);
    }
    if (typeof queryClient.invalidateQueries === 'function') {
        queryClient.invalidateQueries({
            predicate: (query) => {
                const key = query.queryKey;
                const matchesIdentity = (
                    Array.isArray(key)
                    && key[0] === 'patient'
                    && String(key[1]) === pid
                    && (key.length === 2 || key[2] === 'identity')
                );
                return matchesIdentity && (predicate ? predicate(query) : true);
            },
        });
    }
    invalidate(['patient-installments', pid]);
    invalidate(['installments-due']);

    // 5. Patient Teeth status
    invalidate(queryKeys.patientTeeth(pid));
    if (hasNumericPid) {
        invalidate(queryKeys.patientTeeth(pidNum));
    }

    // 6. Plan overlay query / cache if any
    invalidate(['patientPlanOverlay', pid]);
    invalidate(['patientPlanOverlay', pidNum]);

    // 7. Finance & Dashboard & Inventory caches
    invalidate(financeKeys.all);
    invalidate(queryKeys.dashboardStats);
    invalidate(['inventory-stock']);
    invalidate(['active-sessions']);
    invalidate(['material-stock']);
    publishDomainInvalidation({ scope: 'finance', patientId: pid });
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
                'clinical-work-items',
                'clinical-plans',
                'care-sessions',
                'treatments',
                'teeth',
            ].includes(key[2]);
        },
    });
    queryClient.invalidateQueries({ queryKey: ['patientPlanOverlay'] });
};
