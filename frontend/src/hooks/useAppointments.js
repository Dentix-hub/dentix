import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import {
    fetchAppointmentsRangeAll,
    createAppointment,
    updateAppointmentStatus,
    updateAppointment,
    deleteAppointment,
    getReceptionNextVisitRequests,
    scheduleNextVisitRequest,
    cancelNextVisitRequest
} from '@/api';
import { queryKeys } from '@/lib/queryClient';
import { useTenantFeatures } from '@/hooks/usePatientDetails';

const fetchAllAppointments = () => fetchAppointmentsRangeAll({ limit: 100 });

/**
 * Hook for fetching appointments with caching
 */
export function useAppointments(options = {}) {
    const queryClient = useQueryClient();
    return useQuery({
        queryKey: queryKeys.appointments,
        queryFn: fetchAllAppointments,
        staleTime: 30 * 1000, // 30 seconds
        retry: (failureCount, error) => {
            if (error?.code === 'APPOINTMENTS_RANGE_INCOMPLETE' && (error.failedPage ?? 1) > 1) {
                return false;
            }
            const defaultRetry = queryClient.getDefaultOptions().queries?.retry;
            if (defaultRetry === false) return false;
            if (typeof defaultRetry === 'function') return defaultRetry(failureCount, error);
            const maxRetries = typeof defaultRetry === 'number' ? defaultRetry : 3;
            return failureCount < maxRetries;
        },
        ...options
    });
}

/**
 * Hook for creating an appointment
 */
export function useCreateAppointment() {
    const queryClient = useQueryClient();

    return useMutation({
        mutationFn: createAppointment,
        onSuccess: async () => {
            await Promise.all([
                queryClient.invalidateQueries({ queryKey: queryKeys.appointments }),
                queryClient.invalidateQueries({ queryKey: queryKeys.dashboardStats }),
                queryClient.invalidateQueries({ queryKey: ['follow-up-dashboard'] }),
            ]);
        },
    });
}

/**
 * Hook for updating appointment status
 */
export function useUpdateAppointmentStatus() {
    const queryClient = useQueryClient();

    return useMutation({
        mutationKey: ['appointment-status'],
        mutationFn: ({ id, status }) => updateAppointmentStatus(id, status),
        onMutate: async ({ id, status }) => {
            await queryClient.cancelQueries({ queryKey: queryKeys.appointments });
            const previousAppointments = queryClient.getQueryData(queryKeys.appointments);
            
            if (previousAppointments) {
                queryClient.setQueryData(queryKeys.appointments, old => 
                    old.map(app => app.id === id ? { ...app, status } : app)
                );
            }
            return { previousAppointments };
        },
        onError: (err, variables, context) => {
            if (context?.previousAppointments) {
                queryClient.setQueryData(queryKeys.appointments, context.previousAppointments);
            }
        },
        onSettled: async () => {
            // Rapid sequential status changes share the same mutation key. Only reconcile
            // server state once the last in-flight status mutation settles so an earlier
            // settle cannot clobber a later optimistic update.
            if (queryClient.isMutating({ mutationKey: ['appointment-status'] }) <= 1) {
                await Promise.all([
                    queryClient.invalidateQueries({ queryKey: queryKeys.appointments }),
                    queryClient.invalidateQueries({ queryKey: queryKeys.dashboardStats }),
                    queryClient.invalidateQueries({ queryKey: ['follow-up-dashboard'] }),
                ]);
            }
        },
    });
}

/**
 * Hook for general appointment update (rescheduling, notes, etc.)
 */
export function useUpdateAppointment() {
    const queryClient = useQueryClient();

    return useMutation({
        mutationFn: ({ id, data }) => updateAppointment(id, data),
        onSuccess: async () => {
            await Promise.all([
                queryClient.invalidateQueries({ queryKey: queryKeys.appointments }),
                queryClient.invalidateQueries({ queryKey: queryKeys.dashboardStats }),
                queryClient.invalidateQueries({ queryKey: ['follow-up-dashboard'] }),
            ]);
        },
    });
}

/**
 * Hook for deleting an appointment
 */
export function useDeleteAppointment() {
    const queryClient = useQueryClient();

    return useMutation({
        mutationFn: deleteAppointment,
        onSuccess: async () => {
            await Promise.all([
                queryClient.invalidateQueries({ queryKey: queryKeys.appointments }),
                queryClient.invalidateQueries({ queryKey: queryKeys.dashboardStats }),
                queryClient.invalidateQueries({ queryKey: ['follow-up-dashboard'] }),
            ]);
        },
    });
}

/**
 * Prefetch appointments
 */
export function usePrefetchAppointments() {
    const queryClient = useQueryClient();

    return () => {
        queryClient.prefetchQuery({
            queryKey: queryKeys.appointments,
            queryFn: fetchAllAppointments,
            staleTime: 30 * 1000,
        });
    };
}

/**
 * Hook for fetching next-visit requests queue (G11-M04)
 */
export function useNextVisitRequests(filters = {}, options = {}) {
    const { data: tenantFeatures = [] } = useTenantFeatures();
    const isNativeWritesEnabled = Array.isArray(tenantFeatures) && tenantFeatures.includes('clinical_vnext_native_writes');

    return useQuery({
        queryKey: queryKeys.nextVisitRequests(filters),
        queryFn: async () => {
            const pageLimit = 50;
            const maxPages = 50;
            const collected = [];
            const seenIds = new Set();
            let skip = 0;

            for (let page = 0; page < maxPages; page += 1) {
                const res = await getReceptionNextVisitRequests({
                    ...filters,
                    skip,
                    limit: pageLimit,
                });
                const rows = Array.isArray(res?.data) ? res.data : [];
                for (const row of rows) {
                    if (row?.id !== undefined && seenIds.has(row.id)) continue;
                    if (row?.id !== undefined) seenIds.add(row.id);
                    collected.push(row);
                }
                if (rows.length < pageLimit) break;
                skip += pageLimit;
            }
            return collected;
        },
        enabled: isNativeWritesEnabled && (options.enabled !== false),
        staleTime: 15 * 1000,
        ...options
    });
}

/**
 * Hook for converting next-visit request to appointment (G11-M05)
 */
export function useScheduleNextVisitRequest() {
    const queryClient = useQueryClient();

    return useMutation({
        mutationFn: ({ requestId, data }) => scheduleNextVisitRequest(requestId, data),
        onSuccess: () => {
            queryClient.invalidateQueries({ queryKey: queryKeys.appointments });
            queryClient.invalidateQueries({ queryKey: ['next-visit-requests'] });
            queryClient.invalidateQueries({ queryKey: queryKeys.dashboardStats });
        },
    });
}

/**
 * Hook for cancelling a next-visit request
 */
export function useCancelNextVisitRequest() {
    const queryClient = useQueryClient();

    return useMutation({
        mutationFn: ({ requestId, data }) => cancelNextVisitRequest(requestId, data),
        onSuccess: async () => {
            await Promise.all([
                queryClient.invalidateQueries({ queryKey: ['next-visit-requests'] }),
                queryClient.invalidateQueries({ queryKey: ['follow-up-dashboard'] }),
            ]);
        },
    });
}
