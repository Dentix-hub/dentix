import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
    getTreatmentMiningCandidates,
    getTreatmentMiningSummary,
    recordTreatmentMiningOutreach,
    updateTreatmentMiningOutreach,
} from '@/api/treatmentMining';
import { queryKeys } from '@/lib/queryClient';

function unwrapEnvelope(res) {
    if (res?.data && typeof res.data === 'object' && 'data' in res.data) {
        return res.data.data;
    }
    return res?.data ?? null;
}

export function useTreatmentMiningSummary({ enabled = true, daysThreshold = 14, attributionWindowDays = 30 } = {}) {
    return useQuery({
        queryKey: [...queryKeys.treatmentMiningSummary, { daysThreshold, attributionWindowDays }],
        queryFn: async () => unwrapEnvelope(
            await getTreatmentMiningSummary({
                days_threshold: daysThreshold,
                attribution_window_days: attributionWindowDays,
            }),
        ),
        enabled: Boolean(enabled),
        staleTime: 60 * 1000,
        retry: false,
    });
}

export function useTreatmentMiningCandidates(filters = {}, { enabled = true } = {}) {
    const params = {
        days_threshold: filters.daysThreshold ?? 14,
        attribution_window_days: filters.attributionWindowDays ?? 30,
        ...(filters.ruleKey && filters.ruleKey !== 'all' ? { rule_key: filters.ruleKey } : {}),
        ...(filters.status && filters.status !== 'all' ? { status: filters.status } : {}),
    };
    return useQuery({
        queryKey: queryKeys.treatmentMiningCandidates(params),
        queryFn: async () => unwrapEnvelope(await getTreatmentMiningCandidates(params)),
        enabled: Boolean(enabled),
        staleTime: 30 * 1000,
        retry: false,
    });
}

export function useRecordTreatmentOutreach() {
    const queryClient = useQueryClient();
    return useMutation({
        mutationFn: recordTreatmentMiningOutreach,
        onSuccess: () => {
            queryClient.invalidateQueries({ queryKey: queryKeys.treatmentMiningSummary });
            queryClient.invalidateQueries({ queryKey: ['treatment-mining', 'candidates'] });
        },
    });
}

export function useUpdateTreatmentOutreach() {
    const queryClient = useQueryClient();
    return useMutation({
        mutationFn: ({ outreachId, data }) => updateTreatmentMiningOutreach(outreachId, data),
        onSuccess: () => {
            queryClient.invalidateQueries({ queryKey: queryKeys.treatmentMiningSummary });
            queryClient.invalidateQueries({ queryKey: ['treatment-mining', 'candidates'] });
        },
    });
}
