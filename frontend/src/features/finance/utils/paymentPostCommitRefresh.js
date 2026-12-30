import { financeKeys } from '@/features/finance/queryKeys';
import { queryKeys } from '@/lib/queryClient';
import { useAuthStore } from '@/store/auth.store';
import { normalizeRestoreEpoch, useTenantStore } from '@/store/tenant.store';

const POST_COMMIT_REFRESH_STATUS = Symbol('dentix.postCommitRefreshStatus');
const PAYMENT_COMMIT_SCOPE = Symbol('dentix.paymentCommitScope');
const receiptCommitScopes = new WeakMap();

function normalizeScopeId(value) {
    if (value === undefined || value === null || value === '') return null;
    return String(value);
}

function resolveCurrentSessionIdentity() {
    let user = null;
    let tenantState = null;
    try {
        user = typeof useAuthStore?.getState === 'function' ? useAuthStore.getState()?.user : null;
    } catch {
        user = null;
    }
    try {
        tenantState = typeof useTenantStore?.getState === 'function' ? useTenantStore.getState() : null;
    } catch {
        tenantState = null;
    }
    const tenant = tenantState?.tenant ?? null;
    const tenantId = normalizeScopeId(tenant?.id ?? tenant?.tenant_id ?? user?.tenant_id ?? null);
    const userId = normalizeScopeId(user?.id ?? null);

    let restoreEpoch = null;
    const cachedEpochTenantId = normalizeScopeId(tenantState?.restoreEpochTenantId);
    if (tenantId !== null && cachedEpochTenantId !== null && cachedEpochTenantId === tenantId) {
        restoreEpoch = normalizeRestoreEpoch(tenantState?.restoreEpoch);
    } else if (tenantId === null && cachedEpochTenantId === null) {
        restoreEpoch = normalizeRestoreEpoch(tenantState?.restoreEpoch);
    }
    if (restoreEpoch === null && tenant && tenantId !== null) {
        const tenantObjId = normalizeScopeId(tenant.id ?? tenant.tenant_id);
        if (tenantObjId !== null && tenantObjId === tenantId) {
            restoreEpoch = normalizeRestoreEpoch(tenant.restore_epoch);
        }
    }

    return { tenantId, userId, restoreEpoch };
}

export function capturePaymentCommitScope(overrides = null) {
    const current = resolveCurrentSessionIdentity();
    if (!overrides || typeof overrides !== 'object') {
        return current;
    }
    return {
        tenantId: 'tenantId' in overrides ? normalizeScopeId(overrides.tenantId) : current.tenantId,
        userId: 'userId' in overrides ? normalizeScopeId(overrides.userId) : current.userId,
        restoreEpoch: 'restoreEpoch' in overrides
            ? normalizeRestoreEpoch(overrides.restoreEpoch)
            : current.restoreEpoch,
    };
}

export function matchesPaymentCommitScope(expectedScope) {
    if (!expectedScope || typeof expectedScope !== 'object') return true;
    const current = resolveCurrentSessionIdentity();
    if (current.tenantId !== normalizeScopeId(expectedScope.tenantId)) return false;
    if (current.userId !== normalizeScopeId(expectedScope.userId)) return false;
    const expectedEpoch = normalizeRestoreEpoch(expectedScope.restoreEpoch);
    if (expectedEpoch !== null && current.restoreEpoch !== expectedEpoch) {
        return false;
    }
    return true;
}

export function attachPaymentCommitScope(response, scope) {
    if (!response || typeof response !== 'object' || !scope || typeof scope !== 'object') {
        return response;
    }
    const normalizedScope = {
        tenantId: normalizeScopeId(scope.tenantId),
        userId: normalizeScopeId(scope.userId),
        restoreEpoch: normalizeRestoreEpoch(scope.restoreEpoch),
    };
    try {
        Object.defineProperty(response, PAYMENT_COMMIT_SCOPE, {
            value: normalizedScope,
            enumerable: false,
            configurable: true,
            writable: true,
        });
    } catch {
        // Ignore non-extensible objects.
    }
    const candidate = response?.data?.data ?? response?.data ?? response;
    if (candidate && typeof candidate === 'object') {
        receiptCommitScopes.set(candidate, normalizedScope);
    }
    return response;
}

export function getPaymentCommitScope(target) {
    if (!target || typeof target !== 'object') return null;
    return target[PAYMENT_COMMIT_SCOPE] ?? receiptCommitScopes.get(target) ?? null;
}

export function getNormalizedPatientKeys(patientId) {
    if (patientId === undefined || patientId === null || patientId === '') return [];
    const strId = String(patientId);
    const numId = Number(patientId);
    if (!Number.isNaN(numId) && numId !== strId) {
        return [strId, numId];
    }
    return [patientId];
}

export function extractPaymentReceipt(response) {
    const candidate = response?.data?.data ?? response?.data ?? response;
    if (candidate && typeof candidate === 'object' && candidate.id !== undefined && candidate.id !== null) {
        const scope = getPaymentCommitScope(response);
        if (scope) {
            receiptCommitScopes.set(candidate, scope);
        }
        return candidate;
    }
    return null;
}

export function attachPostCommitRefreshStatus(response, status) {
    if (!response || typeof response !== 'object' || !status || typeof status !== 'object') {
        return response;
    }
    try {
        Object.defineProperty(response, POST_COMMIT_REFRESH_STATUS, {
            value: status,
            enumerable: false,
            configurable: true,
            writable: true,
        });
    } catch {
        // Ignore non-extensible objects.
    }
    return response;
}

export function getPostCommitRefreshStatus(response) {
    if (!response || typeof response !== 'object') return null;
    return response[POST_COMMIT_REFRESH_STATUS] ?? null;
}

/**
 * Adopts the authoritative server-confirmed payment receipt into cached
 * patient payment lists exactly once (idempotent by receipt id).
 * Never inserts synthetic/temporary rows prior to server confirmation.
 */
export function upsertConfirmedPaymentInCache(queryClient, patientId, receipt) {
    if (!queryClient || !receipt || receipt.id === undefined || receipt.id === null) {
        return;
    }
    const commitScope = getPaymentCommitScope(receipt);
    if (commitScope && !matchesPaymentCommitScope(commitScope)) {
        return;
    }
    if (
        patientId !== undefined
        && patientId !== null
        && patientId !== ''
        && receipt.patient_id !== undefined
        && receipt.patient_id !== null
        && String(patientId) !== String(receipt.patient_id)
    ) {
        return;
    }
    const targetPatientId = patientId ?? receipt.patient_id;
    const normalizedKeys = getNormalizedPatientKeys(targetPatientId);
    const receiptId = String(receipt.id);

    for (const keyId of normalizedKeys) {
        queryClient.setQueryData(['patient', keyId, 'payments'], (old) => {
            if (!Array.isArray(old)) return old;
            const existingIndex = old.findIndex((item) => item && String(item.id) === receiptId);
            if (existingIndex >= 0) {
                const next = [...old];
                next[existingIndex] = { ...next[existingIndex], ...receipt };
                return next;
            }
            return [...old, receipt];
        });
    }
}

function isPatientQuery(query) {
    return Array.isArray(query?.queryKey) && query.queryKey[0] === 'patient';
}

function isValidQueryKey(queryKey) {
    return (
        Array.isArray(queryKey)
        && queryKey.length > 0
        && queryKey.every((part) => part !== undefined)
    );
}

function pushQueryKeyFilter(filters, queryKey) {
    if (isValidQueryKey(queryKey)) {
        filters.push({ queryKey });
    }
}

function isValidInvalidationFilter(filter) {
    if (!filter || typeof filter !== 'object') return false;
    if (Object.prototype.hasOwnProperty.call(filter, 'queryKey')) {
        return isValidQueryKey(filter.queryKey);
    }
    return typeof filter.predicate === 'function';
}

function buildInvalidationFilters({ patientId = null, includeAllPatientQueries = false } = {}) {
    const normalizedKeys = getNormalizedPatientKeys(patientId);
    const filters = [];
    const installmentIds = new Set();

    if (includeAllPatientQueries || normalizedKeys.length === 0) {
        filters.push({ predicate: isPatientQuery });
        pushQueryKeyFilter(filters, ['patient-installments']);
    } else {
        for (const keyId of normalizedKeys) {
            pushQueryKeyFilter(filters, ['patient', keyId, 'payments']);
            pushQueryKeyFilter(filters, ['patient', keyId, 'adjustments']);
            filters.push({
                queryKey: ['patient', keyId],
                predicate: (query) => (
                    Array.isArray(query?.queryKey)
                    && query.queryKey[2] !== 'payments'
                    && query.queryKey[2] !== 'adjustments'
                ),
            });
            installmentIds.add(String(keyId));
        }
        for (const strId of installmentIds) {
            pushQueryKeyFilter(filters, ['patient-installments', strId]);
        }
    }

    pushQueryKeyFilter(filters, ['installments-due']);
    pushQueryKeyFilter(filters, queryKeys?.dashboardStats);
    pushQueryKeyFilter(filters, queryKeys?.todayPayments);
    pushQueryKeyFilter(filters, queryKeys?.todayDebtors);
    pushQueryKeyFilter(filters, queryKeys?.allPayments);
    pushQueryKeyFilter(filters, queryKeys?.financialStats);
    pushQueryKeyFilter(filters, financeKeys?.all);

    return filters.filter(isValidInvalidationFilter);
}

function collectMatchingActiveQueries(queryClient, filters) {
    const cache = typeof queryClient?.getQueryCache === 'function' ? queryClient.getQueryCache() : null;
    if (!cache || typeof cache.findAll !== 'function') return [];

    const byHash = new Map();
    for (const filter of filters) {
        if (!isValidInvalidationFilter(filter)) continue;
        const matches = cache.findAll({ ...filter, type: 'active' });
        for (const query of matches) {
            if (query && !query.isDisabled?.() && !query.isStatic?.()) {
                byHash.set(query.queryHash, query);
            }
        }
    }
    return Array.from(byHash.values());
}

/**
 * Refreshes payments, patient summary, installments, and treasury/finance views
 * after server payment confirmation. Detects active refetch failures so the UI
 * can offer a safe reload-only action without re-submitting the payment.
 */
export async function refreshAfterConfirmedPayment(
    queryClient,
    { patientId = null, includeAllPatientQueries = false, receipt = null, commitScope = null } = {},
) {
    const resolvedScope = commitScope ?? getPaymentCommitScope(receipt) ?? null;

    const runRefresh = async () => {
        if (resolvedScope && !matchesPaymentCommitScope(resolvedScope)) {
            return { ok: true, staleScope: true, receipt: null, retryRefresh: runRefresh };
        }
        if (!queryClient || typeof queryClient.invalidateQueries !== 'function') {
            return { ok: true, receipt, retryRefresh: runRefresh };
        }

        const filters = buildInvalidationFilters({ patientId, includeAllPatientQueries });
        const activeQueriesBefore = collectMatchingActiveQueries(queryClient, filters);
        const priorErrorCounts = new Map(
            activeQueriesBefore.map((query) => [query.queryHash, query.state?.errorUpdateCount ?? 0]),
        );

        const settled = await Promise.allSettled(
            filters.map((filter) => queryClient.invalidateQueries(filter)),
        );

        if (resolvedScope && !matchesPaymentCommitScope(resolvedScope)) {
            return { ok: true, staleScope: true, receipt: null, retryRefresh: runRefresh };
        }

        let failed = settled.some((outcome) => outcome.status === 'rejected');
        if (!failed) {
            const activeQueriesAfter = collectMatchingActiveQueries(queryClient, filters);
            for (const query of activeQueriesAfter) {
                const prevCount = priorErrorCounts.get(query.queryHash) ?? 0;
                const nextCount = query.state?.errorUpdateCount ?? 0;
                if (nextCount > prevCount || (query.state?.status === 'error' && query.state?.error != null)) {
                    failed = true;
                    break;
                }
            }
        }

        return {
            ok: !failed,
            receipt,
            retryRefresh: runRefresh,
        };
    };

    return runRefresh();
}
