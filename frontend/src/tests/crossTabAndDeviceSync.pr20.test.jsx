import { describe, expect, it, vi } from 'vitest';
import { QueryClient, QueryObserver } from '@tanstack/react-query';
import { queryKeys } from '@/lib/queryClient';
import {
    publishDomainInvalidation,
    refetchAuthoritativeOnFocus,
    subscribeCrossTabSync,
} from '@/pwa/crossTabSync';

class MockBroadcastChannel {
    static channels = new Map();

    constructor(name) {
        this.name = name;
        this.onmessage = null;
        if (!MockBroadcastChannel.channels.has(name)) {
            MockBroadcastChannel.channels.set(name, new Set());
        }
        MockBroadcastChannel.channels.get(name).add(this);
    }

    postMessage(data) {
        const peers = MockBroadcastChannel.channels.get(this.name) || new Set();
        for (const peer of peers) {
            if (peer !== this && typeof peer.onmessage === 'function') {
                peer.onmessage({ data });
            }
        }
    }

    close() {
        const peers = MockBroadcastChannel.channels.get(this.name);
        if (peers) peers.delete(this);
    }
}

describe('Cross-tab invalidation & independent device refetch (PR-20 / T-068)', () => {
    it('invalidates Tab 2 patient balance and refetches authoritative state after Tab 1 payment', async () => {
        MockBroadcastChannel.channels.clear();
        let serverBalance = 500;
        const fetchBalance = vi.fn(async () => ({ balance: serverBalance }));

        const tab2Client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        const observerCleanup = tab2Client.mount();
        const cleanupSync = subscribeCrossTabSync(tab2Client, {
            BroadcastChannelCtor: MockBroadcastChannel,
            senderId: 'tab-2',
            windowObj: {
                addEventListener: vi.fn(),
                removeEventListener: vi.fn(),
            },
        });

        // Tab 2 primes cached balance = 500 with an active observer
        const observer = new QueryObserver(tab2Client, {
            queryKey: queryKeys.patientPayments(77),
            queryFn: fetchBalance,
        });
        const unsubscribeQuery = observer.subscribe(() => {});
        await vi.waitFor(() => {
            expect(tab2Client.getQueryData(queryKeys.patientPayments(77))?.balance).toBe(500);
        });

        // Tab 1 commits a payment of 200 -> server balance is now 300, publishes invalidation
        serverBalance = 300;
        publishDomainInvalidation(
            { scope: 'payment', patientId: 77, tenantId: 1, restoreEpoch: 0 },
            {
                BroadcastChannelCtor: MockBroadcastChannel,
                senderId: 'tab-1',
                storage: { setItem: vi.fn() },
            },
        );

        // Wait for triggered refetch to complete on Tab 2
        await vi.waitFor(() => {
            const cached = tab2Client.getQueryData(queryKeys.patientPayments(77));
            expect(cached?.balance).toBe(300);
        });
        expect(fetchBalance).toHaveBeenCalledTimes(2);

        unsubscribeQuery();
        cleanupSync();
        observerCleanup?.();
    });

    it('independent device with no shared BroadcastChannel/storage refetches authoritative balance on focus', async () => {
        let serverBalance = 500;
        const deviceBFetch = vi.fn(async () => ({ balance: serverBalance }));
        const deviceBClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });

        const observer = new QueryObserver(deviceBClient, {
            queryKey: queryKeys.patientPayments(88),
            queryFn: deviceBFetch,
        });
        const unsubscribe = observer.subscribe(() => {});
        await vi.waitFor(() => {
            expect(deviceBClient.getQueryData(queryKeys.patientPayments(88))?.balance).toBe(500);
        });

        // Payment occurred on Device A (completely separate browser/storage)
        serverBalance = 300;
        await refetchAuthoritativeOnFocus(deviceBClient);

        expect(deviceBClient.getQueryData(queryKeys.patientPayments(88))?.balance).toBe(300);
        expect(deviceBFetch).toHaveBeenCalledTimes(2);
        unsubscribe();
    });

    it('invalidates Tab 2 patient account summary and installments on cross-tab finance and installment broadcasts', async () => {
        MockBroadcastChannel.channels.clear();
        let serverNetPaid = 100;
        let serverPlanPaid = 0;
        const fetchSummary = vi.fn(async () => ({ summary: { net_invoiced: 1000, net_paid: serverNetPaid, outstanding_balance: 1000 - serverNetPaid, credit_balance: 0 } }));
        const fetchInstallments = vi.fn(async () => ({ enabled: true, plans: [{ id: 1, paid_amount: String(serverPlanPaid) }] }));

        const tab2Client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        const observerCleanup = tab2Client.mount();
        const cleanupSync = subscribeCrossTabSync(tab2Client, {
            BroadcastChannelCtor: MockBroadcastChannel,
            senderId: 'tab-2',
            windowObj: {
                addEventListener: vi.fn(),
                removeEventListener: vi.fn(),
            },
        });

        const summaryObserver = new QueryObserver(tab2Client, {
            queryKey: ['patient', '77', 'adjustments', false],
            queryFn: fetchSummary,
        });
        const installmentsObserver = new QueryObserver(tab2Client, {
            queryKey: ['patient-installments', '77'],
            queryFn: fetchInstallments,
        });
        const unsubSummary = summaryObserver.subscribe(() => {});
        const unsubInst = installmentsObserver.subscribe(() => {});

        await vi.waitFor(() => {
            expect(tab2Client.getQueryData(['patient', '77', 'adjustments', false])?.summary?.net_paid).toBe(100);
            expect(tab2Client.getQueryData(['patient-installments', '77'])?.plans?.[0]?.paid_amount).toBe('0');
        });

        // Tab 1 collects an installment (broadcasts finance/payment invalidation without patientId)
        serverNetPaid = 175;
        serverPlanPaid = 75;
        publishDomainInvalidation(
            { scope: 'finance', patientId: null, tenantId: 1, restoreEpoch: 0 },
            {
                BroadcastChannelCtor: MockBroadcastChannel,
                senderId: 'tab-1',
                storage: { setItem: vi.fn() },
            },
        );

        await vi.waitFor(() => {
            expect(tab2Client.getQueryData(['patient', '77', 'adjustments', false])?.summary?.net_paid).toBe(175);
            expect(tab2Client.getQueryData(['patient-installments', '77'])?.plans?.[0]?.paid_amount).toBe('75');
        });
        expect(fetchSummary).toHaveBeenCalledTimes(2);
        expect(fetchInstallments).toHaveBeenCalledTimes(2);

        unsubSummary();
        unsubInst();
        cleanupSync();
        observerCleanup?.();
    });
});
