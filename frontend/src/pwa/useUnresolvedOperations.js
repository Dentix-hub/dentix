import { useEffect, useState } from 'react';
import {
    listUnresolvedOperations,
    subscribeOperationRecovery,
} from './operationRecoveryStore';
import { useAuthStore } from '@/store/auth.store';
import { useTenantStore } from '@/store/tenant.store';

export function useUnresolvedOperations({ operation = null, targetId = null, uncertainOnly = false } = {}) {
    const userId = useAuthStore((s) => s.user?.id ?? null);
    const tenantId = useTenantStore((s) => s.tenant?.id ?? s.tenant?.tenant_id ?? null);
    const restoreEpoch = useTenantStore((s) => s.restoreEpoch ?? null);
    const [tick, setTick] = useState(0);

    useEffect(() => {
        return subscribeOperationRecovery(() => {
            setTick((value) => value + 1);
        });
    }, []);

    // Re-read on storage/store notifications, identity changes, and epoch changes.
    void userId;
    void tenantId;
    void restoreEpoch;
    void tick;

    const normalizedTarget = targetId === null || targetId === undefined ? null : String(targetId);
    return listUnresolvedOperations().filter((entry) => {
        if (operation && entry.operation !== String(operation)) return false;
        if (normalizedTarget !== null && entry.targetId !== normalizedTarget) return false;
        if (uncertainOnly && entry.outcomeUncertain !== true) return false;
        return true;
    });
}
