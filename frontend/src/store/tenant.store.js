import { create } from 'zustand';
import logger from '@/utils/logger';
import { api } from '@/api';

const resolveCapability = (capabilities, canonicalKey, legacyKey) => {
    if (!capabilities || typeof capabilities !== 'object') return undefined;
    if (Object.prototype.hasOwnProperty.call(capabilities, canonicalKey)) {
        return capabilities[canonicalKey];
    }
    if (legacyKey && Object.prototype.hasOwnProperty.call(capabilities, legacyKey)) {
        return capabilities[legacyKey];
    }
    return undefined;
};

export const useTenantStore = create((set, get) => ({
    tenant: null,
    entitlements: null,
    loading: false,
    error: null,
    features: {},

    // Actions
    setTenant: (data) => {
        const features = deriveFeatures(data?.plan);
        set({ tenant: data, features });
    },

    setEntitlements: (entitlementsData) => {
        if (!entitlementsData || typeof entitlementsData !== 'object') {
            set({ entitlements: null, features: {} });
            return;
        }

        const features = {};
        if (entitlementsData.capabilities) {
            for (const [key, cap] of Object.entries(entitlementsData.capabilities)) {
                features[key] = !!cap?.effective_allowed;
            }
        }

        const capabilities = entitlementsData.capabilities || {};

        // Direct clinical/appointment/billing operational capabilities
        if (entitlementsData.can_read_clinical || entitlementsData.can_write_clinical) {
            features['PATIENTS'] = true;
        }
        if (entitlementsData.can_create_appointments || entitlementsData.can_read_clinical) {
            features['APPOINTMENTS'] = true;
        }
        const billingCap = resolveCapability(capabilities, 'billing', 'BILLING');
        const isBillingAllowed = Boolean(entitlementsData.can_write_billable || billingCap?.effective_allowed);
        features['BILLING'] = isBillingAllowed;
        features['billing'] = isBillingAllowed;

        const labsCap = resolveCapability(capabilities, 'laboratories', 'LABORATORIES');
        const isLabsAllowed = Boolean(labsCap?.effective_allowed);
        features['LABORATORIES'] = isLabsAllowed;
        features['LAB_INTEGRATION'] = isLabsAllowed;
        features['laboratories'] = isLabsAllowed;

        const inventoryCap = resolveCapability(capabilities, 'inventory', 'INVENTORY');
        const isInventoryAllowed = Boolean(inventoryCap?.effective_allowed);
        features['INVENTORY'] = isInventoryAllowed;
        features['inventory'] = isInventoryAllowed;

        // Map canonical server capability 'ai_insights' (or legacy 'AI_ASSISTANT' when 'ai_insights' is absent)
        // gated strictly by capacities.ai.is_enabled === true (fail-closed on missing/denied snapshot)
        const hasCanonicalAi = Object.prototype.hasOwnProperty.call(capabilities, 'ai_insights');
        const aiCapability = hasCanonicalAi ? capabilities.ai_insights : capabilities.AI_ASSISTANT;
        const isAiAllowed = aiCapability?.effective_allowed === true && entitlementsData.capacities?.ai?.is_enabled === true;
        features['AI_ASSISTANT'] = isAiAllowed;
        if (hasCanonicalAi) {
            features['ai_insights'] = isAiAllowed;
        }

        const exportCap = resolveCapability(capabilities, 'export_reports', 'EXPORT_REPORTS');
        const isExportAllowed = Boolean(exportCap?.effective_allowed);
        features['EXPORT_REPORTS'] = isExportAllowed;
        features['export_reports'] = isExportAllowed;

        const backupsCap = resolveCapability(capabilities, 'tenant_backups', 'TENANT_BACKUPS');
        const isBackupsAllowed = Boolean(backupsCap?.effective_allowed);
        features['TENANT_BACKUPS'] = isBackupsAllowed;
        features['tenant_backups'] = isBackupsAllowed;

        set({ entitlements: entitlementsData, features });
    },

    clearTenant: () => set({
        tenant: null,
        entitlements: null,
        loading: false,
        error: null,
        features: {},
    }),

    fetchTenant: async () => {
        set({ loading: true, error: null });
        try {
            // Independent reads: run them together so startup latency is the
            // slower request, not the sum of both.
            const [meResult, entitlementsResult] = await Promise.allSettled([
                api.get('/api/v1/users/me'),
                api.get('/api/v1/settings/entitlements'),
            ]);
            if (meResult.status === 'rejected') throw meResult.reason;

            const tenantData = meResult.value.data?.tenant || meResult.value.data;

            // Strict, fail-closed feature set: unknown plan NEVER grants commercial features
            let features = deriveFeatures(tenantData?.plan);

            if (entitlementsResult.status === 'fulfilled') {
                const entRes = entitlementsResult.value;
                const entData = entRes.data?.data || entRes.data;
                if (entData && typeof entData === 'object') {
                    get().setEntitlements(entData);
                    set({ tenant: tenantData, loading: false });
                    return;
                }
            } else {
                logger.warn("[TenantStore] Entitlements endpoint unavailable or failed; maintaining strict fail-closed state:", entitlementsResult.reason);
            }

            set({ tenant: tenantData, entitlements: null, features, loading: false });
        } catch (err) {
            logger.error("Failed to fetch tenant settings", err);
            // Snapshot error is NOT an all-access state: fail-closed with empty features
            set({ error: err, entitlements: null, features: {}, loading: false });
        }
    },

    updateTenant: async (data) => {
        set({ loading: true });
        try {
            const res = await api.put('/api/v1/settings/tenant', data);
            set({ tenant: res.data, loading: false });
            return res.data;
        } catch (err) {
            set({ loading: false });
            throw err;
        }
    },

    // Selectors
    hasFeature: (featureKey) => {
        const { features } = get();
        return !!features[featureKey];
    },

    getAIQuota: () => {
        const { entitlements } = get();
        return entitlements?.capacities?.ai || null;
    },

    getSeatsQuota: () => {
        const { entitlements } = get();
        return entitlements?.capacities?.seats || null;
    },

    getEffectiveStatus: () => {
        const { entitlements, tenant } = get();
        return entitlements?.effective_subscription_status || (tenant?.plan ? 'UNKNOWN' : 'NONE');
    },
}));

// Helper to derive baseline features for offline/pre-snapshot states
// Strictly fail-closed: unknown plans or missing plans NEVER grant commercial access
const deriveFeatures = (planName) => {
    // Only non-commercial clinical viewing/entry is allowed offline without snapshot
    const baseline = {
        'PATIENTS': true,
        'APPOINTMENTS': true,
        'DASHBOARD': true,
        'BILLING': false,
        'INVENTORY': false,
        'LAB_INTEGRATION': false,
        'LABORATORIES': false,
        'AI_ASSISTANT': false,
        'REPORTS_ADVANCED': false,
        'EXPORT_REPORTS': false,
        'TENANT_BACKUPS': false,
    };

    if (!planName) {
        return baseline;
    }

    const normalizedPlan = planName.toLowerCase();
    // Only known verified plans can receive initial baseline hints prior to snapshot
    if (normalizedPlan === 'basic' || normalizedPlan === 'starter') {
        return {
            ...baseline,
            'BILLING': true,
        };
    }
    if (
        normalizedPlan === 'essential' ||
        normalizedPlan === 'business' ||
        normalizedPlan === 'premium' ||
        normalizedPlan === 'enterprise' ||
        normalizedPlan === 'professional'
    ) {
        return {
            ...baseline,
            'BILLING': true,
            'INVENTORY': true,
            'LAB_INTEGRATION': true,
            'LABORATORIES': true,
            // AI_ASSISTANT stays fail-closed until verified canonical entitlements snapshot arrives
            'AI_ASSISTANT': false,
            'REPORTS_ADVANCED': true,
            'EXPORT_REPORTS': true,
            'TENANT_BACKUPS': true,
        };
    }

    // Default Fallback: STRICTLY FAIL-CLOSED (Unknown Plan Name -> Baseline Only)
    return baseline;
};
