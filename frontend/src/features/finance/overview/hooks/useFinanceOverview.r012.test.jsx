import { renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';

import i18n from '@/i18n';
import * as financialsApi from '@/api/financials';
import * as billingApi from '@/api/billing';
import { visibleAssistantErrorMessage } from '@/features/ai/safeAssistantErrors';
import { useFinanceOverview } from './useFinanceOverview';

function createWrapper() {
    const queryClient = new QueryClient({
        defaultOptions: {
            queries: { retry: false },
        },
    });
    return function Wrapper({ children }) {
        return (
            <QueryClientProvider client={queryClient}>
                <MemoryRouter initialEntries={['/finance/overview?from=2026-12-01&to=2026-12-31']}>
                    {children}
                </MemoryRouter>
            </QueryClientProvider>
        );
    };
}

function mockOverviewApis(summaryPayload) {
    vi.spyOn(financialsApi, 'getFinanceSummary').mockResolvedValue({ data: { data: summaryPayload } });
    vi.spyOn(financialsApi, 'getFinanceProfitabilityTrend').mockResolvedValue({ data: { data: { timeline: [] } } });
    vi.spyOn(billingApi, 'getAllPayments').mockResolvedValue({ data: { data: [] } });
    vi.spyOn(billingApi, 'getExpenses').mockResolvedValue({ data: { data: [] } });
}

const BASE_SUMMARY = {
    income: {
        net_revenue: 1600,
        total_revenue: 1600,
        total_collected: 400,
        all_time_outstanding: 1600,
        outstanding: 1600,
        period_balance: 1200,
    },
    deductions: {
        total_deductions: 150,
        doctor_dues: { total: 50 },
        staff_dues: { total: 25 },
    },
    obligations: {
        lab_debt: 75,
    },
    net_operational_result: 250,
};

describe('useFinanceOverview patient credit balance (R012)', () => {
    afterEach(() => {
        vi.restoreAllMocks();
    });

    it('reads authoritative income.patient_credit_liabilities and preserves all existing metrics', async () => {
        mockOverviewApis({
            ...BASE_SUMMARY,
            income: {
                ...BASE_SUMMARY.income,
                patient_credit_liabilities: 400,
                total_credit_balance: 400,
            },
        });

        const { result } = renderHook(() => useFinanceOverview(), { wrapper: createWrapper() });

        await waitFor(() => expect(result.current.isLoading).toBe(false));
        expect(result.current.totalCreditBalance).toBe(400);
        expect(result.current.netInvoiced).toBe(1600);
        expect(result.current.collected).toBe(400);
        expect(result.current.totalDeductions).toBe(150);
        expect(result.current.netResult).toBe(250);
        expect(result.current.allTimeOutstanding).toBe(1600);
        expect(result.current.periodBalance).toBe(1200);
        expect(result.current.doctorDuesTotal).toBe(50);
        expect(result.current.staffDuesTotal).toBe(25);
        expect(result.current.labDebtTotal).toBe(75);
    });

    it('preserves valid 0 from income.patient_credit_liabilities over legacy fallback fields', async () => {
        mockOverviewApis({
            ...BASE_SUMMARY,
            income: {
                ...BASE_SUMMARY.income,
                patient_credit_liabilities: 0,
                total_credit_balance: 999,
            },
            receivables: {
                total_credit_balance: 888,
            },
            total_credit_balance: 777,
        });

        const { result } = renderHook(() => useFinanceOverview(), { wrapper: createWrapper() });

        await waitFor(() => expect(result.current.isLoading).toBe(false));
        expect(result.current.totalCreditBalance).toBe(0);
    });

    it('falls back to income.total_credit_balance when patient_credit_liabilities is absent', async () => {
        mockOverviewApis({
            ...BASE_SUMMARY,
            income: {
                ...BASE_SUMMARY.income,
                total_credit_balance: 325.5,
            },
            receivables: {
                total_credit_balance: 999,
            },
        });

        const { result } = renderHook(() => useFinanceOverview(), { wrapper: createWrapper() });

        await waitFor(() => expect(result.current.isLoading).toBe(false));
        expect(result.current.totalCreditBalance).toBe(325.5);
    });

    it('supports backwards-compatible receivables and top-level shapes when income credit fields are absent', async () => {
        mockOverviewApis({
            ...BASE_SUMMARY,
            receivables: { total_credit_balance: 210 },
        });
        const r1 = renderHook(() => useFinanceOverview(), { wrapper: createWrapper() });
        await waitFor(() => expect(r1.result.current.isLoading).toBe(false));
        expect(r1.result.current.totalCreditBalance).toBe(210);

        vi.restoreAllMocks();
        mockOverviewApis({
            ...BASE_SUMMARY,
            total_credit_balance: 180,
        });
        const r2 = renderHook(() => useFinanceOverview(), { wrapper: createWrapper() });
        await waitFor(() => expect(r2.result.current.isLoading).toBe(false));
        expect(r2.result.current.totalCreditBalance).toBe(180);
    });
});

describe('AI i18n keys, interpolation, and R006 fallback messages', () => {
    it('resolves the 3 localized AI keys in EN and AR without raw keys or missing Arabic', async () => {
        const arabicRe = /[\u0600-\u06FF]/;
        const keys = [
            'ai_chat.errors.operation_fenced',
            'ai_chat.errors.client_upgrade_required',
            'ai_chat.action_draft.retry_confirm',
        ];

        for (const key of keys) {
            const enVal = i18n.getResource('en', 'translation', key);
            const arVal = i18n.getResource('ar', 'translation', key);
            expect(enVal, `en missing ${key}`).toBeTruthy();
            expect(enVal).not.toBe(key);
            expect(arVal, `ar missing ${key}`).toBeTruthy();
            expect(arVal).not.toBe(key);
            expect(arabicRe.test(arVal), `ar value for ${key} must contain Arabic`).toBe(true);
            expect(arVal).not.toBe(enVal);
        }
    });

    it('preserves interpolation in existing AI quota keys for EN and AR', () => {
        const enT = i18n.getFixedT('en');
        const arT = i18n.getFixedT('ar');

        expect(enT('ai_chat.quota_status', { remaining: 7, total: 20 })).toContain('7');
        expect(enT('ai_chat.quota_status', { remaining: 7, total: 20 })).toContain('20');
        expect(arT('ai_chat.quota_status', { remaining: 7, total: 20 })).toContain('7');
        expect(arT('ai_chat.quota_status', { remaining: 7, total: 20 })).toContain('20');

        expect(enT('ai_chat.quota_exhausted', { timezone: 'Africa/Cairo' })).toContain('Africa/Cairo');
        expect(arT('ai_chat.quota_exhausted', { timezone: 'Africa/Cairo' })).toContain('Africa/Cairo');
    });

    it('preserves R006 visibleAssistantErrorMessage fallbacks including restore_epoch_unknown', () => {
        const enT = i18n.getFixedT('en');
        const arT = i18n.getFixedT('ar');

        const epochUnknownErr = {
            response: { status: 503, data: { detail: { code: 'restore_epoch_unknown' } } },
        };
        expect(visibleAssistantErrorMessage(epochUnknownErr, enT)).toMatch(/no verified restore epoch|نسخة استعادة السجل السابق/i);
        expect(visibleAssistantErrorMessage(epochUnknownErr, arT)).toMatch(/no verified restore epoch|نسخة استعادة السجل السابق/i);

        const fencedErr = {
            response: { status: 409, data: { detail: { code: 'operation_fenced_reconciliation_required' } } },
        };
        expect(visibleAssistantErrorMessage(fencedErr, enT)).toMatch(/fenced/i);
        expect(visibleAssistantErrorMessage(fencedErr, arT)).toMatch(/[\u0600-\u06FF]/);

        const upgradeErr = {
            response: { status: 426, data: { detail: { code: 'client_upgrade_required' } } },
        };
        expect(visibleAssistantErrorMessage(upgradeErr, enT)).toMatch(/updated client/i);
        expect(visibleAssistantErrorMessage(upgradeErr, arT)).toMatch(/تحديث التطبيق/);
    });
});
