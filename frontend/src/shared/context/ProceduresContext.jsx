import { createContext, useCallback, useContext } from 'react';
import { useQuery } from '@tanstack/react-query';
import { queryKeys } from '@/lib/queryClient';
import { getProcedures } from '@/api';
import { useAuth } from '@/auth/useAuth';
const ProceduresContext = createContext(null);
export function ProceduresProvider({ children }) {
    const { user } = useAuth();
    const tenantId = user?.tenant_id;
    // React Query owns freshness now: procedure edits invalidate this key and
    // every screen reflects the change immediately instead of waiting for the
    // old 5-minute in-memory cache to expire.
    const proceduresQuery = useQuery({
        queryKey: [...queryKeys.procedures, tenantId ?? null],
        queryFn: async () => {
            const res = await getProcedures();
            return res.data || [];
        },
        // Platform users have no clinic tenant; the backend rejects tenant-scoped
        // procedure reads for them, so the query stays disabled.
        enabled: tenantId != null,
        staleTime: 30 * 1000,
    });
    const refetchProcedures = proceduresQuery.refetch;
    const refresh = useCallback(async () => {
        if (tenantId == null) return [];
        const result = await refetchProcedures();
        return result.data ?? [];
    }, [refetchProcedures, tenantId]);
    const value = {
        procedures: tenantId == null ? [] : (proceduresQuery.data || []),
        loading: tenantId != null && proceduresQuery.isLoading,
        refresh,
    };
    return (
        <ProceduresContext.Provider value={value}>
            {children}
        </ProceduresContext.Provider>
    );
}
export function useProcedures() {
    const context = useContext(ProceduresContext);
    if (!context) {
        throw new Error('useProcedures must be used within a ProceduresProvider');
    }
    return context;
}
export default ProceduresContext;
