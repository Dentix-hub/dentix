import { useQuery, useQueryClient } from '@tanstack/react-query';
import { getPatientAccountAdjustments } from '@/api';

const toFiniteMoney = (value) => {
    if (value === null || value === undefined || value === '') return null;
    const num = Number(value);
    return Number.isFinite(num) ? num : null;
};

const roundMoney = (val) => Math.round((Number(val) + Number.EPSILON) * 100) / 100;

/**
 * Extracts authoritative server-computed account balances from the
 * `/api/v1/patient-adjustments/patient/{id}` payload.
 * Returns `null` if the summary is missing or incomplete so callers never
 * fall back to zero or client-side sums over partial records.
 */
export function parseAuthoritativeAccountSummary(adjustmentsData) {
    const summary = adjustmentsData?.summary;
    if (!summary || typeof summary !== 'object') return null;

    const netInvoiced = toFiniteMoney(summary.net_invoiced);
    const netPaid = toFiniteMoney(summary.net_paid);
    const outstandingBalance = toFiniteMoney(summary.outstanding_balance);
    const creditBalance = toFiniteMoney(summary.credit_balance);

    if (
        netInvoiced === null
        || netPaid === null
        || outstandingBalance === null
        || creditBalance === null
    ) {
        return null;
    }

    const generalDiscounts = roundMoney(toFiniteMoney(summary.general_discounts) ?? 0);
    const refunds = roundMoney(toFiniteMoney(summary.refunds) ?? 0);
    const transfersOut = roundMoney(toFiniteMoney(summary.transfers_out) ?? 0);
    const transfersIn = roundMoney(toFiniteMoney(summary.transfers_in) ?? 0);

    return {
        ...summary,
        net_invoiced: roundMoney(netInvoiced),
        net_paid: roundMoney(netPaid),
        outstanding_balance: roundMoney(Math.max(0, outstandingBalance)),
        credit_balance: roundMoney(Math.max(0, creditBalance)),
        general_discounts: generalDiscounts,
        refunds,
        transfers_out: transfersOut,
        transfers_in: transfersIn,
        transfer_net: roundMoney(transfersIn - transfersOut),
    };
}

/**
 * Single shared React Query hook for the authoritative patient account summary
 * and adjustments payload (also re-exported as `usePatientAccountAdjustments`
 * from `@/hooks/usePatientDetails`) so PatientDetails and PatientBilling
 * deduplicate and stay in sync.
 */
export function usePatientAccountSummary(
    patientId,
    { includeVoided = false, enabled = true } = {},
) {
    const queryClient = useQueryClient();
    const defaultRetry = queryClient.getDefaultOptions()?.queries?.retry;
    return useQuery({
        queryKey: ['patient', String(patientId), 'adjustments', includeVoided],
        queryFn: async () => {
            const res = await getPatientAccountAdjustments(patientId, includeVoided);
            return res?.data?.data ?? res?.data ?? null;
        },
        enabled: Boolean(patientId && enabled),
        staleTime: 30 * 1000,
        retry: (failureCount, error) => {
            if (defaultRetry === false) return false;
            const status = Number(error?.response?.status ?? error?.status);
            if (status === 401 || status === 403 || status === 404) return false;
            return failureCount < 1;
        },
    });
}
