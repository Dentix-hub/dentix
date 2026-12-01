/**
 * T033 — targeted cache refresh after an authoritative saved execution receipt.
 *
 * Only a server-confirmed domain commit may invalidate anything. Entity ids
 * are taken from the receipt (never from a client/draft parameter where an
 * authoritative value exists), and patient ids are accepted only when they
 * belong to the actor/clinic scope that issued the confirmation.
 *
 * The helper deliberately never calls `invalidateQueries()` without a key:
 * unrelated entities and views keep their cache. Scoped key variants (a key
 * with an explicit owner marker) are refreshed only for the current owner.
 * Existing view keys are isolated by the session's QueryClient.
 */
import { queryKeys } from '@/lib/queryClient';
import { financeKeys } from '@/features/finance/queryKeys';
import { invalidatePatientClinicalQueries } from '@/features/patients/utils/invalidatePatientClinicalQueries';

const CLINICAL_ENTITY_TYPES = new Set([
    'care_session', 'medical_note', 'treatment', 'tooth_status',
]);

/** Return the owner marker of a scoped key variant, or null for unscoped keys. */
export function ownerScopeOf(queryKey) {
    if (!Array.isArray(queryKey)) return null;
    for (const segment of queryKey) {
        if (segment && typeof segment === 'object' && !Array.isArray(segment)
            && Object.prototype.hasOwnProperty.call(segment, 'ownerKey')) {
            return segment.ownerKey == null ? null : String(segment.ownerKey);
        }
    }
    return null;
}

/** A scoped key may only be refreshed for the actor/clinic that owns it. */
export function belongsToOwner(queryKey, ownerKey) {
    const marker = ownerScopeOf(queryKey);
    if (marker == null) return true; // today's unscoped view keys
    if (ownerKey == null) return false; // never guess an owner
    return marker === String(ownerKey);
}

export function keyStartsWith(queryKey, prefix) {
    if (!Array.isArray(queryKey) || !Array.isArray(prefix)) return false;
    return prefix.every((segment, index) => {
        const actual = queryKey[index];
        if (actual === segment) return true;
        // Patient ids are numbers in receipts and often strings in URL-based views.
        return typeof segment === 'number' && actual === String(segment);
    });
}

function uniqueKeys(keys) {
    const seen = new Set();
    return keys.filter((key) => {
        const id = JSON.stringify(key);
        if (seen.has(id)) return false;
        seen.add(id);
        return true;
    });
}

/**
 * T031 receipt semantics restated as a pure guard: a green message without a
 * verified domain commit is not a save and must never invalidate a cache.
 */
export function isAuthoritativeSavedReceipt(result, current = {}) {
    if (!result || result.state !== 'succeeded') return false;
    if (result.saved !== true || result.executed !== true) return false;
    if (String(result.execution_status || '').toLowerCase() !== 'succeeded') return false;
    if (!result.execution_id) return false;
    if (current.action_id && result.action_id !== current.action_id) return false;
    if (current.draft_id && result.draft_id !== current.draft_id) return false;
    if (current.version != null && Number(result.version) !== Number(current.version)) return false;
    if (current.conversation_id && result.conversation_id !== current.conversation_id) return false;
    return true;
}

// The authoritative receipt may carry a new patient id (create_patient). A
// draft-supplied id is only ever accepted when it matches the context patient
// that the current actor is already authorized to see (T030 scope guard).
function authorizedPatientId(result, draft, scope = {}) {
    const fromReceipt = result?.patient_id ?? result?.resolved_patient_id
        ?? (result?.target_entity_type === 'patient' ? result?.target_entity_id : null);
    const candidate = fromReceipt ?? draft?.patient_id ?? draft?.resolved_patient_id;
    const id = Number(candidate);
    if (!Number.isSafeInteger(id) || id <= 0) return null;
    if (scope.contextKind === 'patient' && Number(scope.contextPatientId) === id) return id;
    if (scope.contextKind === 'general' && fromReceipt != null) return id;
    return null;
}

/**
 * Compute the explicit, entity-scoped set of query keys a saved write affects.
 * Returns `{ keys, clinical, patientId }`; a non-authoritative receipt yields
 * an empty plan. This function is pure so tests can assert it independently.
 */
export function planSavedActionInvalidations({ result, draft, scope }) {
    if (!isAuthoritativeSavedReceipt(result, draft)) {
        return { keys: [], clinical: false, patientId: null };
    }
    const entityType = String(result.target_entity_type || '').toLowerCase();
    const patientId = authorizedPatientId(result, draft, scope);
    const keys = [];

    if (scope?.contextKind === 'patient' && result.patient_id != null && patientId == null) {
        return { keys, clinical: false, patientId };
    }

    if (entityType === 'patient') {
        if (patientId != null) {
            keys.push(queryKeys.patient(patientId));
            keys.push(queryKeys.patientTeeth(patientId));
        }
        // The patient directory/recent lists are the views that change when a
        // patient is registered; no other entity cache is touched.
        keys.push(queryKeys.patients);
    } else if (entityType === 'appointment' || entityType === 'next_visit_request') {
        keys.push(entityType === 'appointment' ? queryKeys.appointments : queryKeys.nextVisitRequestsRoot);
        if (patientId != null) keys.push(queryKeys.patient(patientId));
    } else if (entityType === 'payment') {
        if (patientId != null) {
            keys.push(queryKeys.patientPayments(patientId));
            keys.push(financeKeys.patientAccountRoot(patientId));
            keys.push(financeKeys.patientStatementRoot(patientId));
        }
        keys.push(financeKeys.paymentsRoot());
    } else if (CLINICAL_ENTITY_TYPES.has(entityType)) {
        if (patientId != null) {
            keys.push(queryKeys.patientCareSessionsRoot(patientId));
            keys.push(queryKeys.patientActiveCareSession(patientId));
            keys.push(queryKeys.patientResumableCareSession(patientId));
        }
    }
    // knowledge_entry and unknown target types have no clinic-data view in
    // these caches: they intentionally produce no invalidation.

    return {
        keys: uniqueKeys(keys),
        clinical: patientId != null && CLINICAL_ENTITY_TYPES.has(entityType),
        patientId,
    };
}

/**
 * Apply a plan to a real QueryClient. Unscoped keys (current views) and
 * same-owner scoped variants are refreshed; a different owner's scoped cache
 * is left untouched. No global refetch is performed.
 */
export function invalidateSavedActionQueries(queryClient, plan, ownerKey) {
    if (!queryClient || !plan || !Array.isArray(plan.keys) || plan.keys.length === 0) return;
    for (const baseKey of plan.keys) {
        queryClient.invalidateQueries({
            predicate: (query) => keyStartsWith(query.queryKey, baseKey)
                && belongsToOwner(query.queryKey, ownerKey),
        });
    }
    if (plan.clinical && plan.patientId != null) {
        invalidatePatientClinicalQueries(
            queryClient,
            plan.patientId,
            (query) => belongsToOwner(query.queryKey, ownerKey),
        );
    }
}

/**
 * Called when the authenticated owner changes (logout, user/tenant switch).
 * Removes cached scoped result variants that belong to a previous actor so a
 * role/tenant/user switch cannot expose stale results.
 */
export function retireStaleOwnerActionQueries(queryClient, currentOwnerKey) {
    if (!queryClient) return;
    queryClient.removeQueries({
        predicate: (query) => {
            const marker = ownerScopeOf(query.queryKey);
            return marker != null && (currentOwnerKey == null || marker !== String(currentOwnerKey));
        },
    });
}
