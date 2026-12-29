/**
 * Authoritative tenant restore_epoch discovery (R-006 / Amendment 3).
 *
 * Financial writes must NEVER guess restore_epoch=0 when unloaded or unavailable.
 * A server-confirmed integer 0 IS valid; missing/invalid/failed discovery fails
 * fast with RestoreEpochUnavailableError.
 */
import { api } from '@/api/apiClient';
import { useAuthStore } from '@/store/auth.store';
import { normalizeRestoreEpoch, useTenantStore } from '@/store/tenant.store';

export class RestoreEpochUnavailableError extends Error {
    constructor(message = 'Unable to verify the clinic restore epoch from the server. Please refresh and try again.') {
        super(message);
        this.name = 'RestoreEpochUnavailableError';
        this.code = 'restore_epoch_unavailable';
        this.isRestoreEpochUnavailable = true;
    }
}

let inFlightDiscovery = null;
let discoveryGeneration = 0;

function readAuthIdentity() {
    let user = null;
    let tenant = null;
    try {
        user = typeof useAuthStore?.getState === 'function' ? useAuthStore.getState()?.user : null;
    } catch {
        user = null;
    }
    try {
        tenant = typeof useTenantStore?.getState === 'function' ? useTenantStore.getState()?.tenant : null;
    } catch {
        tenant = null;
    }
    const rawUserId = user?.id ?? null;
    const rawTenantId = tenant?.id ?? tenant?.tenant_id ?? user?.tenant_id ?? null;
    return {
        userId: rawUserId !== null && rawUserId !== undefined && rawUserId !== '' ? String(rawUserId) : null,
        tenantId: rawTenantId !== null && rawTenantId !== undefined && rawTenantId !== '' ? String(rawTenantId) : null,
    };
}

function unwrapPayload(res) {
    if (!res) return null;
    if (res.data && typeof res.data === 'object' && 'data' in res.data && res.data.data && typeof res.data.data === 'object') {
        return res.data.data;
    }
    return res.data && typeof res.data === 'object' ? res.data : null;
}

export function resetRestoreEpochDiscovery() {
    discoveryGeneration += 1;
    inFlightDiscovery = null;
}

function hydrateStoreEpoch(epoch, tenantId, userId) {
    try {
        const tenantState = typeof useTenantStore?.getState === 'function' ? useTenantStore.getState() : null;
        if (typeof tenantState?.setRestoreEpoch === 'function') {
            const result = tenantState.setRestoreEpoch(epoch, tenantId, userId);
            if (result && typeof result === 'object' && 'accepted' in result) {
                return result;
            }
            const latestState = typeof useTenantStore?.getState === 'function' ? useTenantStore.getState() : null;
            const latestEpoch = normalizeRestoreEpoch(latestState?.restoreEpoch);
            const latestTenantId = latestState?.restoreEpochTenantId;
            if (
                tenantId !== null
                && tenantId !== undefined
                && latestTenantId !== null
                && latestTenantId !== undefined
                && String(latestTenantId) === String(tenantId)
                && latestEpoch !== null
                && epoch < latestEpoch
            ) {
                return { accepted: false, stale: true, epoch: latestEpoch };
            }
            return { accepted: true, stale: false, epoch: latestEpoch ?? epoch };
        }
    } catch {
        // Store hydration failure should not mask an authoritative epoch value.
    }
    return { accepted: true, stale: false, epoch };
}

function makeStaleEpochError(discoveredEpoch, currentRestoreEpoch) {
    const err = new RestoreEpochUnavailableError(
        'Server returned a stale clinic restore epoch older than the current tenant epoch. Financial operation aborted.',
    );
    err.staleRestoreEpoch = true;
    err.discoveredEpoch = discoveredEpoch;
    err.currentRestoreEpoch = currentRestoreEpoch;
    return err;
}

export async function discoverAuthoritativeRestoreEpoch({ forceRefresh = false } = {}) {
    const startIdentity = readAuthIdentity();

    if (!forceRefresh) {
        let tenantState = null;
        try {
            tenantState = typeof useTenantStore?.getState === 'function' ? useTenantStore.getState() : null;
        } catch {
            tenantState = null;
        }
        if (startIdentity.tenantId !== null) {
            const cachedEpoch = normalizeRestoreEpoch(tenantState?.restoreEpoch);
            const cachedTenantId = tenantState?.restoreEpochTenantId;
            if (
                cachedEpoch !== null
                && cachedTenantId !== null
                && cachedTenantId !== undefined
                && String(cachedTenantId) === startIdentity.tenantId
            ) {
                return cachedEpoch;
            }
            const tenantObjEpoch = normalizeRestoreEpoch(tenantState?.tenant?.restore_epoch);
            const tenantObjId = tenantState?.tenant?.id ?? tenantState?.tenant?.tenant_id ?? null;
            if (
                tenantObjEpoch !== null
                && tenantObjId !== null
                && String(tenantObjId) === startIdentity.tenantId
            ) {
                const hydrated = hydrateStoreEpoch(tenantObjEpoch, tenantObjId, startIdentity.userId);
                if (hydrated?.stale) {
                    throw makeStaleEpochError(tenantObjEpoch, hydrated.epoch);
                }
                return tenantObjEpoch;
            }
        }
        if (inFlightDiscovery && inFlightDiscovery.generation === discoveryGeneration) {
            return inFlightDiscovery.promise;
        }
    }

    const activeGen = discoveryGeneration;
    const run = async () => {
        let sessionPayload = null;
        try {
            const sessionRes = await api.get('/api/auth/session', {
                headers: { 'Cache-Control': 'no-cache' },
                params: { _ts: Date.now() },
            });
            sessionPayload = unwrapPayload(sessionRes);
        } catch (err) {
            if (activeGen !== discoveryGeneration) {
                throw new RestoreEpochUnavailableError('Account changed while verifying clinic restore epoch.');
            }
            const wrapped = new RestoreEpochUnavailableError();
            wrapped.cause = err;
            throw wrapped;
        }

        if (activeGen !== discoveryGeneration) {
            throw new RestoreEpochUnavailableError('Account changed while verifying clinic restore epoch.');
        }

        const currentIdentity = readAuthIdentity();
        const sessionUserId = sessionPayload?.id !== null && sessionPayload?.id !== undefined
            ? String(sessionPayload.id)
            : null;
        const sessionTenantId = sessionPayload?.tenant_id !== null && sessionPayload?.tenant_id !== undefined
            ? String(sessionPayload.tenant_id)
            : null;

        if (
            (startIdentity.userId && currentIdentity.userId !== startIdentity.userId)
            || (startIdentity.tenantId && currentIdentity.tenantId !== startIdentity.tenantId)
            || (startIdentity.userId && sessionUserId && startIdentity.userId !== sessionUserId)
            || (startIdentity.tenantId && sessionTenantId && startIdentity.tenantId !== sessionTenantId)
        ) {
            throw new RestoreEpochUnavailableError('Authenticated account changed during restore epoch verification.');
        }

        let epoch = normalizeRestoreEpoch(sessionPayload?.restore_epoch);
        let resolvedTenantId = sessionTenantId ?? startIdentity.tenantId ?? null;

        // Secondary authoritative source if session response omitted restore_epoch.
        if (epoch === null) {
            try {
                const tenantRes = await api.get('/api/v1/settings/tenant', {
                    headers: { 'Cache-Control': 'no-cache' },
                    params: { _ts: Date.now() },
                });
                const tenantPayload = unwrapPayload(tenantRes);
                if (activeGen !== discoveryGeneration) {
                    throw new RestoreEpochUnavailableError('Account changed while verifying clinic restore epoch.');
                }
                const afterFallbackIdentity = readAuthIdentity();
                if (
                    (startIdentity.userId && afterFallbackIdentity.userId !== startIdentity.userId)
                    || (startIdentity.tenantId && afterFallbackIdentity.tenantId !== startIdentity.tenantId)
                ) {
                    throw new RestoreEpochUnavailableError('Authenticated account changed during restore epoch verification.');
                }
                const fallbackTenantId = tenantPayload?.id !== null && tenantPayload?.id !== undefined
                    ? String(tenantPayload.id)
                    : null;
                if (startIdentity.tenantId && fallbackTenantId && startIdentity.tenantId !== fallbackTenantId) {
                    throw new RestoreEpochUnavailableError('Tenant mismatch during restore epoch verification.');
                }
                epoch = normalizeRestoreEpoch(tenantPayload?.restore_epoch);
                resolvedTenantId = fallbackTenantId ?? resolvedTenantId;
            } catch (fallbackErr) {
                if (fallbackErr instanceof RestoreEpochUnavailableError) {
                    throw fallbackErr;
                }
                // 403 for non-admin roles or transient errors leave epoch as null -> fail fast below.
            }
        }

        if (epoch === null) {
            throw new RestoreEpochUnavailableError(
                'Server did not provide an authoritative clinic restore epoch. Financial operation aborted.',
            );
        }

        const hydrated = hydrateStoreEpoch(epoch, resolvedTenantId, sessionUserId ?? startIdentity.userId ?? null);
        if (hydrated?.stale) {
            throw makeStaleEpochError(epoch, hydrated.epoch);
        }
        return epoch;
    };

    const promise = run();
    if (!forceRefresh) {
        inFlightDiscovery = { generation: activeGen, promise };
        promise.finally(() => {
            if (inFlightDiscovery && inFlightDiscovery.promise === promise) {
                inFlightDiscovery = null;
            }
        }).catch(() => {});
    }
    return promise;
}
