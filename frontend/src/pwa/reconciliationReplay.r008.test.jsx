import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import {
    FencedOperationError,
    listFencedOperations,
    listUnresolvedOperations,
} from '@/pwa/operationRecoveryStore';
import { resetRestoreEpochDiscovery } from '@/pwa/restoreEpoch';
import { executeFinancialOperation } from '@/api/billing';
import { formatApiError } from '@/utils/formatApiError';
import FinancialReconciliationBanner from '@/shared/ui/FinancialReconciliationBanner';
import { useAuthStore } from '@/store/auth.store';
import { useTenantStore } from '@/store/tenant.store';

vi.mock('@/api/apiClient', () => ({
    api: {
        get: vi.fn(),
        post: vi.fn(),
        put: vi.fn(),
        delete: vi.fn(),
    },
}));

function setSession({ userId = 10, tenantId = 1, restoreEpoch = 0 } = {}) {
    useAuthStore.setState({
        user: { id: userId, tenant_id: tenantId, role: 'admin' },
        isAuthenticated: true,
        isAuthLoading: false,
    });
    useTenantStore.setState({
        tenant: { id: tenantId, name: 'R008 Clinic', plan: 'business' },
        entitlements: null,
        restoreEpoch,
        restoreEpochTenantId: String(tenantId),
        features: {},
    });
}

function makeReconciliationError(operation = 'adjustment.discount') {
    const err = new Error('Reconciliation required');
    err.response = {
        status: 409,
        data: {
            detail: {
                code: 'financial_intent_reconciliation_required',
                reason: 'original_record_unavailable',
                operation,
                reconciliation_required: true,
                message: 'Original financial record for this Idempotency-Key cannot be reconciled; manual review is required before retrying.',
            },
        },
    };
    return err;
}

describe('R-008 client reconciliation error handling', () => {
    beforeEach(() => {
        window.localStorage.clear();
        vi.clearAllMocks();
        resetRestoreEpochDiscovery();
        setSession({ userId: 10, tenantId: 1, restoreEpoch: 0 });
    });

    it('fences unresolved key instead of deleting it on fresh 409 financial_intent_reconciliation_required', async () => {
        const err409 = makeReconciliationError('adjustment.discount');
        let sentKey = null;

        await expect(
            executeFinancialOperation({
                operation: 'adjustment.discount',
                targetId: 77,
                requestFn: async (headers) => {
                    sentKey = headers['Idempotency-Key'];
                    throw err409;
                },
            }),
        ).rejects.toThrow('Reconciliation required');

        expect(listUnresolvedOperations()).toHaveLength(0);
        const fenced = listFencedOperations({ operation: 'adjustment.discount', targetId: 77 });
        expect(fenced).toHaveLength(1);
        expect(fenced[0].idempotencyKey).toBe(sentKey);
        expect(fenced[0].restoreEpoch).toBe(0);
        expect(fenced[0].status).toBe('fenced');
        expect(fenced[0].reconciliationRequired).toBe(true);
        expect(fenced[0].fencedReason).toBe('reconciliation_required');
        expect(err409.reconciliationRequired).toBe(true);
        expect(err409.fencedOperation?.idempotencyKey).toBe(sentKey);

        // Subsequent submit without explicit confirmation must fail closed with FencedOperationError
        await expect(
            executeFinancialOperation({
                operation: 'adjustment.discount',
                targetId: 77,
                requestFn: vi.fn(),
            }),
        ).rejects.toBeInstanceOf(FencedOperationError);
    });

    it('preserves exact Idempotency-Key as fenced when 409 reconciliation happens on retry after network drop', async () => {
        const seenKeys = [];
        const netErr = Object.assign(new Error('Network Error'), { isAxiosError: true, code: 'ERR_NETWORK' });

        await expect(
            executeFinancialOperation({
                operation: 'payment.create',
                targetId: 88,
                requestFn: async (headers) => {
                    seenKeys.push(headers['Idempotency-Key']);
                    throw netErr;
                },
            }),
        ).rejects.toThrow('Network Error');

        expect(listUnresolvedOperations()).toHaveLength(1);
        const err409 = makeReconciliationError('payment.create');
        await expect(
            executeFinancialOperation({
                operation: 'payment.create',
                targetId: 88,
                requestFn: async (headers) => {
                    seenKeys.push(headers['Idempotency-Key']);
                    throw err409;
                },
            }),
        ).rejects.toThrow('Reconciliation required');

        expect(seenKeys).toHaveLength(2);
        expect(seenKeys[1]).toBe(seenKeys[0]);
        expect(listUnresolvedOperations()).toHaveLength(0);
        const fenced = listFencedOperations({ operation: 'payment.create', targetId: 88 });
        expect(fenced).toHaveLength(1);
        expect(fenced[0].idempotencyKey).toBe(seenKeys[0]);
        expect(fenced[0].fencedReason).toBe('reconciliation_required');
    });

    it('formats bilingual AR and EN reconciliation errors explicitly', () => {
        const err409 = makeReconciliationError('payment.create');
        const prevDir = document.documentElement.dir;
        const prevLang = document.documentElement.lang;
        try {
            document.documentElement.dir = 'ltr';
            document.documentElement.lang = 'en';
            expect(formatApiError(err409)).toMatch(/could not be reconciled/i);

            document.documentElement.dir = 'rtl';
            document.documentElement.lang = 'ar';
            expect(formatApiError(err409)).toMatch(/مطابقة|المراجعة اليدوية/);
        } finally {
            document.documentElement.dir = prevDir;
            document.documentElement.lang = prevLang;
        }
    });

    it('renders reconciliation tag in FinancialReconciliationBanner', async () => {
        const err409 = makeReconciliationError('adjustment.refund');
        await expect(
            executeFinancialOperation({
                operation: 'adjustment.refund',
                targetId: 91,
                requestFn: async () => {
                    throw err409;
                },
            }),
        ).rejects.toThrow();

        render(<FinancialReconciliationBanner />);
        expect(screen.getByTestId('fenced-operations-banner')).toBeInTheDocument();
        expect(screen.getByText(/Reconciliation required|مراجعة مطلوبة/i)).toBeInTheDocument();
    });
});
