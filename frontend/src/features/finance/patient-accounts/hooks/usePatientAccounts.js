import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { useSearchParams } from 'react-router-dom';
import { getPatientsReport, getFinanceSummary } from '@/api/financials';
import { createPayment } from '@/api/billing';
import { normalizeSearchDigits } from '@/api/patients';
import { financeKeys } from '../../queryKeys';
import { getPresetDates } from '../../utils/datePresets';
import {
    attachPostCommitRefreshStatus,
    extractPaymentReceipt,
    refreshAfterConfirmedPayment,
    upsertConfirmedPaymentInCache,
} from '../../utils/paymentPostCommitRefresh';

const PG_INT32_MAX = 2147483647;

export const parseExplicitFileNumberParam = (value) => {
    if (value === null || value === undefined) return null;
    const normalized = normalizeSearchDigits(String(value)).trim().replace(/^#/, '').trim();
    if (!normalized || !/^\d+$/.test(normalized)) return null;
    const parsed = Number.parseInt(normalized, 10);
    if (!Number.isSafeInteger(parsed) || parsed <= 0 || parsed > PG_INT32_MAX) return null;
    return String(parsed);
};

const parsePositivePatientId = (value) => {
    if (value === null || value === undefined) return null;
    const trimmed = String(value).trim();
    if (!trimmed || !/^\d+$/.test(trimmed)) return null;
    const parsed = Number.parseInt(trimmed, 10);
    if (!Number.isSafeInteger(parsed) || parsed <= 0 || parsed > PG_INT32_MAX) return null;
    return parsed;
};

export const classifyAccountsSearchInput = (value) => {
    const raw = String(value ?? '').trim();
    if (!raw) return { kind: 'empty', value: '' };

    const normalized = normalizeSearchDigits(raw).trim();
    if (normalized.startsWith('#')) {
        const parsedHash = parseExplicitFileNumberParam(normalized);
        if (parsedHash) return { kind: 'file_number', value: parsedHash };
        return { kind: 'search', value: raw };
    }

    const hasLetters = /[a-zA-Z\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF]/.test(normalized);
    const digits = normalized.replace(/\D/g, '');
    if (!hasLetters && digits) {
        if (
            normalized.startsWith('+')
            || normalized.startsWith('00')
            || normalized.startsWith('01')
            || (digits.length >= 10 && digits.length <= 15)
        ) {
            return { kind: 'search', value: raw };
        }
        if (digits.length <= 9 && /^\d+$/.test(normalized)) {
            const parsedFile = parseExplicitFileNumberParam(normalized);
            if (parsedFile) return { kind: 'file_number', value: parsedFile };
        }
    }

    return { kind: 'search', value: raw };
};

/**
 * Hook for managing Patient Accounts & Receivables data.
 * Keeps internal patient_id strictly separate from tenant-scoped
 * clinic_file_number (file_number query param, supporting ASCII/Arabic/Persian
 * digits). Invalid explicit file_number values are forwarded verbatim so the
 * server rejects them instead of silently broadening results.
 */
export function usePatientAccounts(pageSize = 20) {
    const queryClient = useQueryClient();
    const [searchParams, setSearchParams] = useSearchParams();

    const textSearch = searchParams.get('q') || '';
    const hasRawFileNumber = searchParams.has('file_number');
    const rawFileNumber = searchParams.get('file_number');
    const fileNumber = hasRawFileNumber ? parseExplicitFileNumberParam(rawFileNumber) : null;
    const hasInvalidFileNumber = hasRawFileNumber && fileNumber === null;
    const patientId = parsePositivePatientId(searchParams.get('patient_id'));
    const search = fileNumber ?? (hasRawFileNumber ? (rawFileNumber ?? '') : textSearch);
    const from = searchParams.get('from') || '';
    const to = searchParams.get('to') || '';
    const outstandingOnly = searchParams.get('filter') === 'debtors';
    const pageParam = Number.parseInt(searchParams.get('page') || '1', 10);
    const currentPage = Number.isNaN(pageParam) || pageParam < 1 ? 1 : pageParam;

    const skip = (currentPage - 1) * pageSize;
    const defaultStatsRange = getPresetDates('this_month');
    const statsFrom = from || defaultStatsRange.from;
    const statsTo = to || defaultStatsRange.to;

    const accountsQuery = useQuery({
        queryKey: financeKeys.receivables({
            search: textSearch,
            fileNumber,
            hasInvalidFileNumber,
            rawFileNumber: hasInvalidFileNumber ? (rawFileNumber ?? '') : null,
            patientId,
            from,
            to,
            outstandingOnly,
            skip,
            limit: pageSize,
        }),
        queryFn: async () => {
            const params = {
                skip,
                limit: pageSize,
                outstanding_only: outstandingOnly,
            };
            if (patientId) params.patient_id = patientId;
            if (hasRawFileNumber) params.file_number = fileNumber ?? (rawFileNumber ?? '');
            else if (textSearch.trim()) params.search = textSearch.trim();
            if (from) params.start_date = from;
            if (to) params.end_date = to;

            const res = await getPatientsReport(params);
            return res.data?.data || res.data || { total: 0, patients: [] };
        },
        staleTime: 30 * 1000,
    });

    const accountsData = accountsQuery.data || { total: 0, patients: [] };
    const items = accountsData.patients || [];
    const totalCount = accountsData.total || 0;
    const accountsSummaryOutstanding = accountsData?.summary?.total_outstanding;

    const statsQuery = useQuery({
        queryKey: financeKeys.summary({ from: statsFrom, to: statsTo }),
        queryFn: async () => {
            const res = await getFinanceSummary(statsFrom, statsTo);
            return res.data?.data || res.data;
        },
        enabled: accountsQuery.isSuccess && accountsSummaryOutstanding == null,
        staleTime: 60 * 1000,
    });

    const statsData = statsQuery.data;
    const allTimeOutstanding = accountsQuery.isSuccess
        ? Number(
            accountsSummaryOutstanding
            ?? statsData?.income?.all_time_outstanding
            ?? statsData?.income?.outstanding
            ?? 0
        )
        : 0;

    const updateSearch = (newSearch) => {
        const params = new URLSearchParams(searchParams);
        params.delete('patient_id');
        const classified = classifyAccountsSearchInput(newSearch);
        if (classified.kind === 'file_number') {
            params.set('file_number', classified.value);
            params.delete('q');
        } else {
            params.delete('file_number');
            if (classified.kind === 'search') params.set('q', classified.value);
            else params.delete('q');
        }
        params.delete('page');
        setSearchParams(params);
    };

    const updateFilter = (filterType) => {
        const params = new URLSearchParams(searchParams);
        if (filterType === 'debtors') params.set('filter', 'debtors');
        else params.delete('filter');
        params.delete('page');
        setSearchParams(params);
    };

    const setPage = (newPage) => {
        const params = new URLSearchParams(searchParams);
        if (newPage > 1) params.set('page', String(newPage));
        else params.delete('page');
        setSearchParams(params);
    };

    const createMutation = useMutation({
        networkMode: 'always',
        mutationFn: (data) => createPayment(data),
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

    return {
        items,
        totalCount,
        allTimeOutstanding,
        search,
        fileNumber,
        patientId,
        hasInvalidFileNumber,
        from,
        to,
        outstandingOnly,
        currentPage,
        pageSize,
        isLoading: accountsQuery.isLoading || (accountsQuery.isSuccess && accountsSummaryOutstanding == null && statsQuery.isLoading),
        isError: accountsQuery.isError,
        refetch: () => {
            accountsQuery.refetch();
            statsQuery.refetch();
        },
        updateSearch,
        updateFilter,
        setPage,
        createPayment: createMutation.mutateAsync,
        isCreating: createMutation.isPending,
    };
}
