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
            const pageLimit = 100;
            const maxPages = 50;
            const all = [];
            const seenIds = new Set();
            let skip = 0;

            for (let page = 0; page < maxPages; page += 1) {
                const res = skip === 0 ? await getProcedures() : await getProcedures({ skip, limit: pageLimit });
                const rows = Array.isArray(res?.data) ? res.data : [];
                for (const row of rows) {
                    if (row?.id !== undefined && seenIds.has(row.id)) continue;
                    if (row?.id !== undefined) seenIds.add(row.id);
                    all.push(row);
                }
                if (rows.length < pageLimit) break;
                skip += pageLimit;
            }
            return all;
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
