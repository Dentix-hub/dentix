import { QueryClient } from '@tanstack/react-query';
import { coldStartRetry, coldStartRetryDelay } from '@/pwa/offline/retryPolicy';

function createQueryClient() {
    return new QueryClient({
        defaultOptions: {
            queries: {
                staleTime: 30 * 1000,
                gcTime: 5 * 60 * 1000,
                refetchOnWindowFocus: false,
                // Cold-start-aware retry (was a flat `retry: 1`): a waking HF
                // Space can outlast one 90s request, so transient failures
                // (network/timeout/5xx) get up to 3 attempts in the Capacitor
                // app and 1 on the web; 4xx never retries. This lives here —
                // not on individual hooks — so a QueryClient that sets its
                // own `retry` (e.g. `retry: false` in tests) still wins.
                retry: coldStartRetry,
                retryDelay: coldStartRetryDelay,
                refetchOnReconnect: false,
            },
            mutations: {
                // Mutations can create duplicate payments, stock movements, or deletes.
                // Call sites may opt in only when they carry an idempotency guarantee.
                retry: false,
            },
        },
    });
}

export let queryClient = createQueryClient();
export let sessionQueryClientVersion = 0;
let owner = null;
const listeners = new Set();

export function getSessionQueryClient() {
    return queryClient;
}

export function subscribeToSessionQueryClient(listener) {
    listeners.add(listener);
    return () => listeners.delete(listener);
}

export function setQueryClientOwner(user, tenantId) {
    const nextOwner = user?.id == null
        ? null
        : JSON.stringify([String(user.id), String(tenantId ?? user.tenant_id ?? ''), user.role ?? '']);
    if (nextOwner === owner) return;

    owner = nextOwner;
    const previousClient = queryClient;
    queryClient = createQueryClient();
    sessionQueryClientVersion += 1;
    previousClient.clear();
    for (const listener of listeners) listener();
}

export const queryKeys = {
    patients: ['patients'],
    patientDirectory: (filters = {}) => ['patients', 'directory', filters],
    patientRecent: (filters = {}) => ['patients', 'recent', filters],
    patientSearch: (query) => ['patients', 'search', query],
    patient: (id) => ['patient', id],
    patientIdentity: (id, tenantKey) => ['patient', id, 'identity', tenantKey ?? 'session'],
    patientIdentityDenial: (id, tenantKey) => ['patientIdentityDenial', tenantKey ?? 'session', id],
    patientTeeth: (id) => ['patient', id, 'teeth'],
    patientClinicalWorkspace: (id) => ['patient', id, 'clinical-workspace'],
    patientTreatments: (id) => ['patient', id, 'treatments'],
    patientClinicalPlans: (id) => ['patient', id, 'clinical-plans'],
    patientClinicalPlanCandidates: (patientId, planId) => ['patient', patientId, 'clinical-plans', planId, 'candidates'],
    patientActiveCareSession: (id) => ['patient', id, 'care-sessions', 'active'],
    patientResumableCareSession: (id) => ['patient', id, 'care-sessions', 'resumable'],
    patientCareSessions: (id, filters = {}) => [...queryKeys.patientCareSessionsRoot(id), filters],
    // Unfiltered root for targeted prefix invalidation across filter variants.
    patientCareSessionsRoot: (id) => ['patient', id, 'care-sessions'],
    patientPayments: (id) => ['patient', id, 'payments'],
    patientAttachments: (id) => ['patient', id, 'attachments'],
    patientClinicalAttachmentLinks: (id, filters = {}) => ['patient', id, 'clinical-attachment-links', filters],
    tenantFeatures: ['tenant', 'features'],
    tenantEntitlements: ['tenant', 'entitlements'],



    dashboardStats: ['dashboard', 'stats'],
    todayPayments: ['dashboard', 'todayPayments'],
    todayDebtors: ['dashboard', 'todayDebtors'],
    appointments: ['appointments'],
    nextVisitRequestsRoot: ['next-visit-requests'],
    nextVisitRequests: (filters = {}) => [...queryKeys.nextVisitRequestsRoot, filters],
    financialStats: ['financial', 'stats'],
    allPayments: ['payments'],
    expenses: ['expenses'],
    procedures: ['procedures'],
    users: ['users'],
    labs: ['labs'],

    admin: {
        stats: ['admin', 'stats'],
        health: ['admin', 'health', 'alerts'],
        security: ['admin', 'security'],
        sessions: ['admin', 'sessions'],
        tenants: (filters = {}) => ['admin', 'tenants', filters],
        tenant: (id) => ['admin', 'tenant', id],
        users: (filters = {}) => ['admin', 'users', filters],
        finance: (period = 'month') => ['admin', 'finance', period],
        aiStats: (period = 'month') => ['admin', 'ai', 'stats', period],
        aiLogs: (filters = {}) => ['admin', 'ai', 'logs', filters],
        logs: (page = 1, limit = 50) => ['admin', 'system', 'logs', page, limit],
    },
};
