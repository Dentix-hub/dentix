import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { useSearchParams } from 'react-router-dom';
import * as billingApi from '@/api/billing';
import { parseExplicitFileNumberParam } from '../../patient-accounts/hooks/usePatientAccounts';
import { queryKeys } from '@/lib/queryClient';
import { financeKeys } from '../../queryKeys';
import {
    attachPostCommitRefreshStatus,
    extractPaymentReceipt,
    refreshAfterConfirmedPayment,
    upsertConfirmedPaymentInCache,
} from '../../utils/paymentPostCommitRefresh';

const positiveIntParam = (value) => {
    if (!value) return null;
    const parsed = Number.parseInt(value, 10);
    return Number.isInteger(parsed) && parsed > 0 ? parsed : null;
};

/**
 * Payments V2 query state is URL-owned so filters/deep links survive refresh
 * and browser navigation. Server filtering remains authoritative.
 */
export function usePayments(pageSize = 20) {
    const queryClient = useQueryClient();
    const [searchParams, setSearchParams] = useSearchParams();

    const search = searchParams.get('q') || '';
    const from = searchParams.get('from') || '';
    const to = searchParams.get('to') || '';
    const patientId = positiveIntParam(searchParams.get('patient_id'));
    const hasRawFileNumber = searchParams.has('file_number');
    const rawFileNumber = searchParams.get('file_number');
    const fileNumber = hasRawFileNumber ? parseExplicitFileNumberParam(rawFileNumber) : null;
    const hasInvalidFileNumber = hasRawFileNumber && fileNumber === null;
    const paymentId = positiveIntParam(searchParams.get('payment_id'));
    const doctorId = positiveIntParam(searchParams.get('doctor_id'));
    const pageParam = Number.parseInt(searchParams.get('page') || '1', 10);
    const currentPage = Number.isNaN(pageParam) || pageParam < 1 ? 1 : pageParam;

    const skip = (currentPage - 1) * pageSize;
    const queryFilters = {
        search,
        from,
        to,
        patientId,
        fileNumber,
        hasInvalidFileNumber,
        rawFileNumber: hasInvalidFileNumber ? (rawFileNumber ?? '') : null,
        paymentId,
        doctorId,
        skip,
        limit: pageSize,
    };

    const paymentsQuery = useQuery({
        queryKey: financeKeys.payments(queryFilters),
        queryFn: async () => {
            const params = {
                skip,
                limit: pageSize + 1,
            };
            if (search.trim()) params.search = search.trim();
            if (from) params.start_date = from;
            if (to) params.end_date = to;
            if (patientId) params.patient_id = patientId;
            if (hasRawFileNumber) params.file_number = fileNumber ?? (rawFileNumber ?? '');
            if (paymentId) params.payment_id = paymentId;
            if (doctorId) params.doctor_id = doctorId;

            const res = await billingApi.getPayments(params);
            return Array.isArray(res.data?.data)
                ? res.data.data
                : Array.isArray(res.data)
                ? res.data
                : [];
        },
        staleTime: 30 * 1000,
    });

    const rawData = paymentsQuery.data || [];
    const hasNextPage = rawData.length > pageSize;
    const items = hasNextPage ? rawData.slice(0, pageSize) : rawData;

    const updateParams = (updater, { resetPage = true, replace = false } = {}) => {
        const params = new URLSearchParams(searchParams);
        updater(params);
        if (resetPage) params.delete('page');
        setSearchParams(params, { replace });
    };

    const updateSearch = (newSearch) => {
        updateParams((params) => {
            if (newSearch) params.set('q', newSearch);
            else params.delete('q');
        });
    };

    const updateDateRange = (newFrom, newTo) => {
        updateParams((params) => {
            if (newFrom) params.set('from', newFrom);
            else params.delete('from');
            if (newTo) params.set('to', newTo);
            else params.delete('to');
        });
    };

    const setPage = (newPage) => {
        updateParams(
            (params) => {
                if (newPage > 1) params.set('page', String(newPage));
                else params.delete('page');
            },
            { resetPage: false },
        );
    };

    const setPaymentSelection = (id) => {
        updateParams(
            (params) => {
                if (id) params.set('payment_id', String(id));
                else params.delete('payment_id');
            },
            { resetPage: false },
        );
    };

    const clearPaymentSelection = () => {
        updateParams(
            (params) => params.delete('payment_id'),
            { resetPage: false, replace: true },
        );
    };

    const clearIdentifierFilters = () => {
        updateParams((params) => {
            params.delete('patient_id');
            params.delete('file_number');
            params.delete('payment_id');
            params.delete('doctor_id');
        });
    };

    const invalidatePaymentTruth = async () => {
        await Promise.all([
            queryClient.invalidateQueries({ queryKey: financeKeys.paymentsRoot() }),
            queryClient.invalidateQueries({ queryKey: financeKeys.receivablesRoot() }),
            queryClient.invalidateQueries({ queryKey: financeKeys.summaryRoot() }),
            queryClient.invalidateQueries({ queryKey: financeKeys.activityRoot() }),
            queryClient.invalidateQueries({ queryKey: financeKeys.reportsRoot() }),
            queryClient.invalidateQueries({ queryKey: financeKeys.overviewTrends() }),
            queryClient.invalidateQueries({ queryKey: financeKeys.compensationRoot() }),
            queryClient.invalidateQueries({ queryKey: queryKeys.dashboardStats }),
            queryClient.invalidateQueries({ queryKey: queryKeys.todayPayments }),
            queryClient.invalidateQueries({ queryKey: queryKeys.todayDebtors }),
            queryClient.invalidateQueries({ queryKey: ['patient-installments'] }),
            queryClient.invalidateQueries({ queryKey: ['installments-due'] }),
            queryClient.invalidateQueries({
                predicate: (query) => Array.isArray(query.queryKey) && query.queryKey[0] === 'patient',
            }),
        ]);
    };

    const createMutation = useMutation({
        networkMode: 'always',
        mutationFn: (data) => billingApi.createPayment(data),
        onSuccess: async (response, variables) => {
            const receipt = extractPaymentReceipt(response);
            const targetPatientId = variables?.patient_id ?? receipt?.patient_id ?? null;
            upsertConfirmedPaymentInCache(queryClient, targetPatientId, receipt);
            const refreshStatus = await refreshAfterConfirmedPayment(queryClient, {
                patientId: targetPatientId,
                includeAllPatientQueries: true,
                receipt,
            });
            attachPostCommitRefreshStatus(response, refreshStatus);
        },
    });

    const voidMutation = useMutation({
        networkMode: 'always',
        mutationFn: (payload) => {
            if (payload && typeof payload === 'object') {
                const targetId = payload.id ?? payload.paymentId;
                return billingApi.voidPayment(targetId, payload.reason ?? null, payload.options);
            }
            return billingApi.voidPayment(payload, null);
        },
        onSuccess: invalidatePaymentTruth,
    });

    return {
        items,
        search,
        from,
        to,
        patientId,
        fileNumber,
        hasInvalidFileNumber,
        paymentId,
        doctorId,
        currentPage,
        pageSize,
        hasNextPage,
        hasPrevPage: currentPage > 1,
        hasIdentifierFilters: Boolean(patientId || hasRawFileNumber || paymentId || doctorId),
        isLoading: paymentsQuery.isLoading,
        isError: paymentsQuery.isError,
        refetch: paymentsQuery.refetch,
        updateSearch,
        updateDateRange,
        setPage,
        setPaymentSelection,
        clearPaymentSelection,
        clearIdentifierFilters,
        createPayment: createMutation.mutateAsync,
        isCreating: createMutation.isPending,
        voidPayment: voidMutation.mutateAsync,
        isVoiding: voidMutation.isPending,
        deletePayment: voidMutation.mutateAsync,
        isDeleting: voidMutation.isPending,
    };
}
