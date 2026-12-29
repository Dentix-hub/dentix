import { useEffect, useState } from 'react';
import {
    listFencedOperations,
    subscribeOperationRecovery,
} from './operationRecoveryStore';
import { useAuthStore } from '@/store/auth.store';
import { useTenantStore } from '@/store/tenant.store';

export function useFencedOperations({ operation = null, targetId = null } = {}) {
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

    return listFencedOperations({ operation, targetId });
}
