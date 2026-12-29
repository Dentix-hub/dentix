import { create } from 'zustand';
import logger from '@/utils/logger';
import { api } from '@/api/apiClient';
import { reconcileRestoreEpoch } from '@/pwa/operationRecoveryStore';
import { useAuthStore } from '@/store/auth.store';

export const normalizeRestoreEpoch = (value) => (
    typeof value === 'number' && Number.isInteger(value) && value >= 0
        ? value
        : null
);

let tenantStoreGeneration = 0;

const normalizeIdKey = (value) => (
    value === null || value === undefined || value === '' ? null : String(value)
);

const extractTenantId = (data) => (
    data?.id ?? data?.tenant_id ?? data?.tenant?.id ?? data?.tenant?.tenant_id ?? null
);

const extractIncomingEpoch = (data) => (
    normalizeRestoreEpoch(data?.restore_epoch ?? data?.tenant?.restore_epoch)
);

const readCurrentAuthIdentity = (state) => {
    let user = null;
    try {
        user = typeof useAuthStore?.getState === 'function' ? useAuthStore.getState()?.user : null;
    } catch {
        user = null;
    }
    const rawUserId = user?.id ?? null;
    const rawTenantId = state?.tenant?.id ?? state?.tenant?.tenant_id ?? user?.tenant_id ?? state?.restoreEpochTenantId ?? null;
    return {
        userId: normalizeIdKey(rawUserId),
        tenantId: normalizeIdKey(rawTenantId),
    };
};

const isStaleTenantResponse = (startGen, startIdentity, currentIdentity, responseTenantKey) => {
    if (startGen !== tenantStoreGeneration) return true;
    if (startIdentity.userId !== null && currentIdentity.userId !== startIdentity.userId) return true;
    if (startIdentity.tenantId !== null && currentIdentity.tenantId !== startIdentity.tenantId) return true;
    if (currentIdentity.tenantId !== null && responseTenantKey !== null && responseTenantKey !== currentIdentity.tenantId) {
        return true;
    }
    return false;
};

const sanitizeTenantEpochFields = (tenantObj, effectiveEpoch) => {
    if (!tenantObj || typeof tenantObj !== 'object' || normalizeRestoreEpoch(effectiveEpoch) === null) {
        return tenantObj;
    }
    let next = tenantObj;
    const topEpoch = normalizeRestoreEpoch(tenantObj.restore_epoch);
    if (topEpoch !== null && topEpoch < effectiveEpoch) {
        next = { ...next, restore_epoch: effectiveEpoch };
    }
    if (tenantObj.tenant && typeof tenantObj.tenant === 'object') {
        const nestedEpoch = normalizeRestoreEpoch(tenantObj.tenant.restore_epoch);
        if (nestedEpoch !== null && nestedEpoch < effectiveEpoch) {
            next = { ...next, tenant: { ...tenantObj.tenant, restore_epoch: effectiveEpoch } };
        }
    }
    return next;
};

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
    restoreEpoch: null,
    restoreEpochTenantId: null,
    loading: false,
    error: null,
    features: {},

    // Actions
    setRestoreEpoch: (epoch, tenantId = null, userId = null) => {
        const normalized = normalizeRestoreEpoch(epoch);
        if (normalized === null) {
            return { accepted: false, stale: false, epoch: normalizeRestoreEpoch(get().restoreEpoch) };
        }
        const resolvedTenantId = tenantId ?? get().tenant?.id ?? get().tenant?.tenant_id ?? null;
        const resolvedTenantKey = normalizeIdKey(resolvedTenantId);
        const currentEpoch = normalizeRestoreEpoch(get().restoreEpoch);
        const currentTenantKey = normalizeIdKey(get().restoreEpochTenantId);
        // Tenant restore epochs are monotonically non-decreasing; reject stale delayed downgrades.
        if (
            resolvedTenantKey !== null
            && currentTenantKey === resolvedTenantKey
            && currentEpoch !== null
            && normalized < currentEpoch
        ) {
            return { accepted: false, stale: true, epoch: currentEpoch };
        }
        set({
            restoreEpoch: normalized,
            restoreEpochTenantId: resolvedTenantKey,
        });
        reconcileRestoreEpoch(
            normalized,
            resolvedTenantKey !== null && userId !== null && userId !== undefined
                ? { scope: { tenantId: resolvedTenantId, userId } }
                : undefined,
        );
        return { accepted: true, stale: false, epoch: normalized };
    },

    setTenant: (data) => {
        const features = deriveFeatures(data?.plan);
        const incomingEpoch = extractIncomingEpoch(data);
        const resolvedTenantId = extractTenantId(data);
        const resolvedTenantKey = normalizeIdKey(resolvedTenantId);
        const currentTenantKey = normalizeIdKey(get().restoreEpochTenantId ?? get().tenant?.id ?? get().tenant?.tenant_id);
        const currentIdentity = readCurrentAuthIdentity(get());
        const isTenantSwitch = (
            currentTenantKey !== null
            && resolvedTenantKey !== null
            && currentTenantKey !== resolvedTenantKey
        );

        let effectiveEpoch = null;
        if (incomingEpoch !== null) {
            const result = get().setRestoreEpoch(incomingEpoch, resolvedTenantId, currentIdentity.userId);
            effectiveEpoch = result.epoch;
        } else if (isTenantSwitch) {
            set({ restoreEpoch: null, restoreEpochTenantId: null });
        } else if (resolvedTenantKey !== null && normalizeIdKey(get().restoreEpochTenantId) === resolvedTenantKey) {
            effectiveEpoch = normalizeRestoreEpoch(get().restoreEpoch);
        }

        set({
            tenant: sanitizeTenantEpochFields(data, effectiveEpoch),
            features,
        });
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

    clearTenant: () => {
        tenantStoreGeneration += 1;
        set({
            tenant: null,
            entitlements: null,
            restoreEpoch: null,
            restoreEpochTenantId: null,
            loading: false,
            error: null,
            features: {},
        });
    },

    fetchTenant: async () => {
        const startGen = tenantStoreGeneration;
        const startIdentity = readCurrentAuthIdentity(get());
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
            const resolvedTenantId = extractTenantId(tenantData);
            const responseTenantKey = normalizeIdKey(resolvedTenantId);
            const currentIdentity = readCurrentAuthIdentity(get());
            if (isStaleTenantResponse(startGen, startIdentity, currentIdentity, responseTenantKey)) {
                return;
            }

            const incomingEpoch = extractIncomingEpoch(tenantData);
            let effectiveEpoch = null;
            if (incomingEpoch !== null) {
                const result = get().setRestoreEpoch(incomingEpoch, resolvedTenantId, currentIdentity.userId);
                effectiveEpoch = result.epoch;
            } else if (responseTenantKey !== null && normalizeIdKey(get().restoreEpochTenantId) === responseTenantKey) {
                effectiveEpoch = normalizeRestoreEpoch(get().restoreEpoch);
            }
            const safeTenantData = sanitizeTenantEpochFields(tenantData, effectiveEpoch);

            // Strict, fail-closed feature set: unknown plan NEVER grants commercial features
            const features = deriveFeatures(safeTenantData?.plan);

            if (entitlementsResult.status === 'fulfilled') {
                const entRes = entitlementsResult.value;
                const entData = entRes.data?.data || entRes.data;
                if (entData && typeof entData === 'object') {
                    get().setEntitlements(entData);
                    set({ tenant: safeTenantData, loading: false });
                    return;
                }
            } else {
                logger.warn("[TenantStore] Entitlements endpoint unavailable or failed; maintaining strict fail-closed state:", entitlementsResult.reason);
            }

            set({ tenant: safeTenantData, entitlements: null, features, loading: false });
        } catch (err) {
            if (startGen !== tenantStoreGeneration) return;
            logger.error("Failed to fetch tenant settings", err);
            // Snapshot error is NOT an all-access state: fail-closed with empty features
            set({ error: err, entitlements: null, features: {}, loading: false });
        }
    },

    updateTenant: async (data) => {
        const startGen = tenantStoreGeneration;
        const startIdentity = readCurrentAuthIdentity(get());
        set({ loading: true });
        try {
            const res = await api.put('/api/v1/settings/tenant', data);
            const updatedTenant = res.data;
            const resolvedTenantId = extractTenantId(updatedTenant);
            const responseTenantKey = normalizeIdKey(resolvedTenantId);
            const currentIdentity = readCurrentAuthIdentity(get());
            if (isStaleTenantResponse(startGen, startIdentity, currentIdentity, responseTenantKey)) {
                return updatedTenant;
            }

            const incomingEpoch = extractIncomingEpoch(updatedTenant);
            let effectiveEpoch = null;
            if (incomingEpoch !== null) {
                const result = get().setRestoreEpoch(incomingEpoch, resolvedTenantId, currentIdentity.userId);
                effectiveEpoch = result.epoch;
            } else if (responseTenantKey !== null && normalizeIdKey(get().restoreEpochTenantId) === responseTenantKey) {
                effectiveEpoch = normalizeRestoreEpoch(get().restoreEpoch);
            }
            const safeUpdatedTenant = sanitizeTenantEpochFields(updatedTenant, effectiveEpoch);

            set({
                tenant: safeUpdatedTenant,
                loading: false,
            });
            return safeUpdatedTenant;
        } catch (err) {
            if (startGen === tenantStoreGeneration) {
                set({ loading: false });
            }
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
