import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent, waitFor, act, renderHook } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query';

import { api } from '@/api/apiClient';
import { createPayment, createExpense, voidPayment } from '@/api/billing';
import * as patientsApi from '@/api/patients';
import * as financialsApi from '@/api/financials';
import { usePatientPayments, useCreatePayment } from '@/hooks/usePatientDetails';
import { usePatientRecordActions } from '@/features/patients/hooks/usePatientRecordActions';
import PaymentModal from '@/shared/ui/modals/PaymentModal';
import RecordPaymentModal from '@/features/finance/payments/components/RecordPaymentModal';
import { usePatientAccounts } from '@/features/finance/patient-accounts/hooks/usePatientAccounts';
import { usePayments } from '@/features/finance/payments/hooks/usePayments';
import { refreshAfterConfirmedPayment } from '@/features/finance/utils/paymentPostCommitRefresh';
import { financeKeys } from '@/features/finance/queryKeys';
import { queryKeys } from '@/lib/queryClient';
import { formatApiError } from '@/utils/formatApiError';
import { createOfflineWriteError } from '@/api/offlineWriteGuard';
import { useAuthStore } from '@/store/auth.store';
import { useTenantStore } from '@/store/tenant.store';
import { toast } from '@/shared/ui';
import {
    CONNECTION_STATES,
    useConnectivityStore,
} from '@/pwa/connectivity/connectivityStore';
import {
    beginUnresolvedOperation,
    listFencedOperations,
    listUnresolvedOperations,
} from '@/pwa/operationRecoveryStore';
import { resetRestoreEpochDiscovery } from '@/pwa/restoreEpoch';

vi.mock('@/shared/ui', async (importOriginal) => {
    const actual = await importOriginal();
    return {
        ...actual,
        toast: {
            success: vi.fn(),
            error: vi.fn(),
            info: vi.fn(),
            loading: vi.fn(),
        },
    };
});

vi.mock('@/shared/ui/DateTimePicker', () => ({
    default: ({ value, onChange, disabled }) => (
        <input
            aria-label="Payment date"
            value={value}
            onChange={onChange}
            disabled={disabled}
        />
    ),
}));

vi.mock('@/api/patients', async (importOriginal) => {
    const actual = await importOriginal();
    return {
        ...actual,
        getPatients: vi.fn(),
    };
});

vi.mock('@/api/financials', async (importOriginal) => {
    const actual = await importOriginal();
    return {
        ...actual,
        getPatientsReport: vi.fn(),
        getFinanceSummary: vi.fn(),
    };
});

function createDeferred() {
    let resolve;
    let reject;
    const promise = new Promise((res, rej) => {
        resolve = res;
        reject = rej;
    });
    return { promise, resolve, reject };
}

function createTestQueryClient() {
    return new QueryClient({
        defaultOptions: {
            queries: { retry: false, refetchOnReconnect: false, refetchOnWindowFocus: false },
            mutations: { retry: false },
        },
    });
}

function setSessionIdentity({ userId = 10, tenantId = 1, restoreEpoch = 0 } = {}) {
    useAuthStore.setState({
        user: { id: userId, tenant_id: tenantId, role: 'clinic_owner' },
        isAuthenticated: true,
        isLoading: false,
    });
    useTenantStore.setState({
        tenant: { id: tenantId, name: 'Synthetic Clinic' },
        restoreEpoch,
        restoreEpochTenantId: String(tenantId),
        restoreEpochUserId: String(userId),
    });
}

function makeNetworkDropError() {
    const err = new Error('Network Error');
    err.code = 'ERR_NETWORK';
    err.isAxiosError = true;
    return err;
}

function makePeriodClosedError(periodMonth = '2026-01') {
    const err = new Error('Request failed with status code 409');
    err.isAxiosError = true;
    err.response = {
        status: 409,
        data: {
            detail: {
                code: 'payment_period_closed',
                period_month: periodMonth,
                message: 'Payment date falls in a closed period. Choose a date in an open period.',
            },
        },
    };
    return err;
}

function getHeader(headers, name) {
    if (!headers) return undefined;
    const lower = name.toLowerCase();
    for (const [key, val] of Object.entries(headers)) {
        if (key.toLowerCase() === lower) return val;
    }
    return undefined;
}

describe('BUG-05: Confirmed-only payment display & recovery across all 3 entry paths', () => {
    let originalOnlineDescriptor;
    let postSpy;
    let getSpy;

    beforeEach(() => {
        vi.clearAllMocks();
        window.localStorage.clear();
        document.documentElement.dir = 'rtl';
        document.documentElement.lang = 'ar';
        resetRestoreEpochDiscovery();
        useConnectivityStore.getState().resetForTests();
        useConnectivityStore.getState().setState(CONNECTION_STATES.ONLINE);
        setSessionIdentity({ userId: 10, tenantId: 1, restoreEpoch: 0 });

        originalOnlineDescriptor = Object.getOwnPropertyDescriptor(window.navigator, 'onLine');
        Object.defineProperty(window.navigator, 'onLine', {
            configurable: true,
            get: () => useConnectivityStore.getState().state !== CONNECTION_STATES.OFFLINE,
        });

        patientsApi.getPatients.mockResolvedValue({
            data: {
                data: [
                    { id: 42, name: 'مريض اختباري', clinic_file_number: 401, file_number: 401 },
                ],
            },
        });

        postSpy = vi.spyOn(api, 'post');
        getSpy = vi.spyOn(api, 'get');
    });

    afterEach(() => {
        postSpy?.mockRestore();
        getSpy?.mockRestore();
        if (originalOnlineDescriptor) {
            Object.defineProperty(window.navigator, 'onLine', originalOnlineDescriptor);
        } else {
            delete window.navigator.onLine;
        }
        window.localStorage.clear();
        useConnectivityStore.getState().resetForTests();
        resetRestoreEpochDiscovery();
    });

    describe('Path 1: Patient Profile (useCreatePayment + PaymentModal + usePatientRecordActions)', () => {
        it('slow request keeps paid=75 with zero temporary receipt until confirmed, shows جارٍ تسجيل الدفعة, blocks duplicate clicks, then updates to 130 with 1 receipt', async () => {
            const { useState } = await import('react');
            const queryClient = createTestQueryClient();
            const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');
            const initialReceipt = { id: 1, patient_id: 42, amount: 75, receipt_number: 1, date: '2026-08-01T00:00:00', is_voided: false };
            const serverPayments = [initialReceipt];
            const deferredPost = createDeferred();

            getSpy.mockImplementation(async (url) => {
                if (url === '/api/v1/tenants/me') return { data: { id: 1, restore_epoch: 0 } };
                if (url === '/api/v1/patients/42/payments') return { data: [...serverPayments] };
                return { data: [] };
            });
            postSpy.mockImplementation(async (url) => {
                if (url === '/api/v1/payments') {
                    return deferredPost.promise;
                }
                throw new Error(`Unexpected POST ${url}`);
            });

            function PatientProfileTestHarness() {
                const [isOpen, setIsOpen] = useState(true);
                const { data: payments = [] } = usePatientPayments('42', true);
                const { mutateAsync: createPaymentMutate } = useCreatePayment();
                const { handleSavePayment } = usePatientRecordActions({
                    id: '42',
                    patient: { id: 42, clinic_file_number: 401, name: 'مريض اختباري' },
                    navigate: vi.fn(),
                    t: (_k, d) => (typeof d === 'string' ? d : _k),
                    refetchPatient: vi.fn(),
                    refetchAttachments: vi.fn(),
                    refetchHistory: vi.fn(),
                    refetchWorkspace: vi.fn(),
                    createPaymentMutate,
                    deletePaymentMutate: vi.fn(),
                    setIsEditPatientOpen: vi.fn(),
                    setIsPaymentModalOpen: setIsOpen,
                    setIsTreatmentSheetOpen: vi.fn(),
                    setIsRxModalOpen: vi.fn(),
                    setEditingTreatmentId: vi.fn(),
                    setNewTreatment: vi.fn(),
                    getInitialTreatment: vi.fn(),
                });

                const totalPaid = payments.reduce((sum, p) => sum + (p.is_voided ? 0 : Number(p.amount)), 0);

                return (
                    <div>
                        <div data-testid="paid-total">{totalPaid}</div>
                        <div data-testid="receipt-count">{payments.length}</div>
                        <ul data-testid="receipt-list">
                            {payments.map((p) => (
                                <li key={p.id} data-testid={`receipt-${p.id}`}>{`${p.id}:${p.amount}`}</li>
                            ))}
                        </ul>
                        <PaymentModal
                            isOpen={isOpen}
                            onClose={() => setIsOpen(false)}
                            onAdd={handleSavePayment}
                            patientId="42"
                            remainingBalance={200}
                        />
                    </div>
                );
            }

            render(
                <QueryClientProvider client={queryClient}>
                    <PatientProfileTestHarness />
                </QueryClientProvider>,
            );

            // Hand-worked baseline: paid starts at 75 with 1 receipt.
            await waitFor(() => expect(screen.getByTestId('paid-total')).toHaveTextContent('75'));
            expect(screen.getByTestId('receipt-count')).toHaveTextContent('1');

            fireEvent.change(screen.getByRole('spinbutton', { name: 'المبلغ المدفوع' }), {
                target: { value: '55' },
            });

            const submitBtn = screen.getByRole('button', { name: 'إضافة' });
            // Rapid double-click must NOT submit twice.
            fireEvent.click(submitBtn);
            fireEvent.click(submitBtn);

            // While request is pending: paid stays 75, ZERO temporary receipt, shows "جارٍ تسجيل الدفعة".
            await waitFor(() => {
                expect(screen.getAllByText(/جارٍ تسجيل الدفعة/).length).toBeGreaterThan(0);
            });
            expect(postSpy).toHaveBeenCalledTimes(1);
            expect(screen.getByTestId('paid-total')).toHaveTextContent('75');
            expect(screen.getByTestId('receipt-count')).toHaveTextContent('1');
            const cachedWhilePending = queryClient.getQueryData(['patient', '42', 'payments']);
            expect(cachedWhilePending).toHaveLength(1);
            expect(cachedWhilePending.some((row) => String(row.id).startsWith('temp-'))).toBe(false);

            // Confirm server response: 75 + 55 = 130 with exactly 1 new authoritative receipt.
            const confirmedReceipt = {
                id: 2,
                patient_id: 42,
                amount: 55,
                receipt_number: 2,
                date: '2026-08-18T00:00:00',
                is_voided: false,
            };
            serverPayments.push(confirmedReceipt);
            await act(async () => {
                deferredPost.resolve({ data: confirmedReceipt });
            });

            await waitFor(() => expect(screen.getByTestId('paid-total')).toHaveTextContent('130'));
            expect(screen.getByTestId('receipt-count')).toHaveTextContent('2');
            expect(screen.getByTestId('receipt-2')).toHaveTextContent('2:55');
            expect(invalidateSpy).toHaveBeenCalledWith(expect.objectContaining({ queryKey: ['patient', '42', 'payments'] }));
            expect(invalidateSpy).toHaveBeenCalledWith(expect.objectContaining({ queryKey: ['patient-installments', '42'] }));
            expect(invalidateSpy).toHaveBeenCalledWith(expect.objectContaining({ queryKey: ['installments-due'] }));
            expect(invalidateSpy).toHaveBeenCalledWith(expect.objectContaining({ queryKey: financeKeys.all }));
        });

        it('offline before send sends zero POST, keeps amount=55 and paid=75 across reconnect, then manual submit succeeds once', async () => {
            const { useState } = await import('react');
            const queryClient = createTestQueryClient();
            const serverPayments = [{ id: 1, patient_id: 42, amount: 75, receipt_number: 1, is_voided: false }];

            getSpy.mockImplementation(async (url) => {
                if (url === '/api/v1/tenants/me') return { data: { id: 1, restore_epoch: 0 } };
                if (url === '/api/v1/patients/42/payments') return { data: [...serverPayments] };
                return { data: [] };
            });
            postSpy.mockImplementation(async (url, payload) => {
                const created = { id: 2, patient_id: 42, amount: Number(payload.amount), receipt_number: 2, is_voided: false };
                serverPayments.push(created);
                return { data: created };
            });

            function Harness() {
                const [isOpen, setIsOpen] = useState(true);
                const { data: payments = [] } = usePatientPayments('42', true);
                const { mutateAsync: createPaymentMutate } = useCreatePayment();
                const { handleSavePayment } = usePatientRecordActions({
                    id: '42',
                    patient: { id: 42, clinic_file_number: 401, name: 'مريض اختباري' },
                    navigate: vi.fn(),
                    t: (_k, d) => (typeof d === 'string' ? d : _k),
                    refetchPatient: vi.fn(),
                    refetchAttachments: vi.fn(),
                    refetchHistory: vi.fn(),
                    refetchWorkspace: vi.fn(),
                    createPaymentMutate,
                    deletePaymentMutate: vi.fn(),
                    setIsEditPatientOpen: vi.fn(),
                    setIsPaymentModalOpen: setIsOpen,
                    setIsTreatmentSheetOpen: vi.fn(),
                    setIsRxModalOpen: vi.fn(),
                    setEditingTreatmentId: vi.fn(),
                    setNewTreatment: vi.fn(),
                    getInitialTreatment: vi.fn(),
                });
                const totalPaid = payments.reduce((sum, p) => sum + Number(p.amount), 0);
                return (
                    <div>
                        <div data-testid="paid-total">{totalPaid}</div>
                        <PaymentModal isOpen={isOpen} onClose={() => setIsOpen(false)} onAdd={handleSavePayment} patientId="42" />
                    </div>
                );
            }

            render(
                <QueryClientProvider client={queryClient}>
                    <Harness />
                </QueryClientProvider>,
            );
            await waitFor(() => expect(screen.getByTestId('paid-total')).toHaveTextContent('75'));

            // Disconnect before sending.
            act(() => {
                useConnectivityStore.getState().setState(CONNECTION_STATES.OFFLINE);
            });

            const amountInput = screen.getByRole('spinbutton', { name: 'المبلغ المدفوع' });
            fireEvent.change(amountInput, { target: { value: '55' } });
            fireEvent.click(screen.getByRole('button', { name: 'إضافة' }));

            // Modal stays open, amount preserved, inline alert explains payment was NOT sent.
            await waitFor(() => expect(screen.getByRole('alert')).toBeInTheDocument());
            expect(screen.getByRole('alert').textContent).toMatch(/لم تُرسل|not sent/i);
            expect(amountInput).toHaveValue(55);
            expect(postSpy).not.toHaveBeenCalled();
            expect(screen.getByTestId('paid-total')).toHaveTextContent('75');

            // Reconnect: MUST NOT auto-send.
            act(() => {
                useConnectivityStore.getState().setState(CONNECTION_STATES.ONLINE);
                window.dispatchEvent(new Event('online'));
            });
            await act(async () => {
                await new Promise((r) => setTimeout(r, 30));
            });
            expect(postSpy).not.toHaveBeenCalled();
            expect(screen.getByTestId('paid-total')).toHaveTextContent('75');

            // Explicit manual submit now succeeds once (75 + 55 = 130).
            fireEvent.click(screen.getByRole('button', { name: 'إضافة' }));
            await waitFor(() => expect(screen.getByTestId('paid-total')).toHaveTextContent('130'));
            expect(postSpy).toHaveBeenCalledTimes(1);
        });

        it('lost response after commit shows نتيجة التحصيل غير مؤكدة and retries with the exact same Idempotency-Key returning 1 receipt', async () => {
            const { useState } = await import('react');
            const queryClient = createTestQueryClient();
            const serverPayments = [{ id: 1, patient_id: 42, amount: 75, receipt_number: 1, is_voided: false }];
            const seenKeys = [];
            let committedReceipt = null;

            getSpy.mockImplementation(async (url) => {
                if (url === '/api/v1/tenants/me') return { data: { id: 1, restore_epoch: 0 } };
                if (url === '/api/v1/patients/42/payments') return { data: [...serverPayments] };
                return { data: [] };
            });
            postSpy.mockImplementation(async (_url, payload, config) => {
                const key = getHeader(config?.headers, 'Idempotency-Key');
                seenKeys.push(key);
                if (seenKeys.length === 1) {
                    // Server commits receipt #2, but network response is lost.
                    committedReceipt = { id: 2, patient_id: 42, amount: Number(payload.amount), receipt_number: 2, is_voided: false };
                    serverPayments.push(committedReceipt);
                    throw makeNetworkDropError();
                }
                // Replay with same Idempotency-Key returns the exact same receipt.
                expect(key).toBe(seenKeys[0]);
                return { data: committedReceipt };
            });

            function Harness() {
                const [isOpen, setIsOpen] = useState(true);
                const { data: payments = [] } = usePatientPayments('42', true);
                const { mutateAsync: createPaymentMutate } = useCreatePayment();
                const { handleSavePayment } = usePatientRecordActions({
                    id: '42',
                    patient: { id: 42, clinic_file_number: 401, name: 'مريض اختباري' },
                    navigate: vi.fn(),
                    t: (_k, d) => (typeof d === 'string' ? d : _k),
                    refetchPatient: vi.fn(),
                    refetchAttachments: vi.fn(),
                    refetchHistory: vi.fn(),
                    refetchWorkspace: vi.fn(),
                    createPaymentMutate,
                    deletePaymentMutate: vi.fn(),
                    setIsEditPatientOpen: vi.fn(),
                    setIsPaymentModalOpen: setIsOpen,
                    setIsTreatmentSheetOpen: vi.fn(),
                    setIsRxModalOpen: vi.fn(),
                    setEditingTreatmentId: vi.fn(),
                    setNewTreatment: vi.fn(),
                    getInitialTreatment: vi.fn(),
                });
                const totalPaid = payments.reduce((sum, p) => sum + Number(p.amount), 0);
                return (
                    <div>
                        <div data-testid="paid-total">{totalPaid}</div>
                        <div data-testid="receipt-count">{payments.length}</div>
                        <PaymentModal isOpen={isOpen} onClose={() => setIsOpen(false)} onAdd={handleSavePayment} patientId="42" />
                    </div>
                );
            }

            render(
                <QueryClientProvider client={queryClient}>
                    <Harness />
                </QueryClientProvider>,
            );
            await waitFor(() => expect(screen.getByTestId('paid-total')).toHaveTextContent('75'));

            fireEvent.change(screen.getByRole('spinbutton', { name: 'المبلغ المدفوع' }), {
                target: { value: '55' },
            });
            fireEvent.click(screen.getByRole('button', { name: 'إضافة' }));

            // Lost response: show "نتيجة التحصيل غير مؤكدة", keep inputs, keep exact Idempotency-Key.
            await waitFor(() => {
                expect(screen.getByText(/نتيجة التحصيل غير مؤكدة/)).toBeInTheDocument();
            });
            expect(screen.getByRole('spinbutton', { name: 'المبلغ المدفوع' })).toHaveValue(55);
            expect(screen.getByTestId('paid-total')).toHaveTextContent('75');
            expect(listUnresolvedOperations()).toHaveLength(1);
            expect(listUnresolvedOperations()[0].idempotencyKey).toBe(seenKeys[0]);

            // Retry with exact same data -> reuses exact K0 and adopts receipt #2 once.
            fireEvent.click(screen.getByRole('button', { name: 'إضافة' }));
            await waitFor(() => expect(screen.getByTestId('paid-total')).toHaveTextContent('130'));
            expect(screen.getByTestId('receipt-count')).toHaveTextContent('2');
            expect(seenKeys).toHaveLength(2);
            expect(seenKeys[1]).toBe(seenKeys[0]);
            expect(listUnresolvedOperations()).toHaveLength(0);
        });

        it('closed period 409 sends date, keeps inputs and paid=75, then open-month attempt succeeds with a new key', async () => {
            const { useState } = await import('react');
            const queryClient = createTestQueryClient();
            const serverPayments = [{ id: 1, patient_id: 42, amount: 75, receipt_number: 1, is_voided: false }];
            const seenCalls = [];

            getSpy.mockImplementation(async (url) => {
                if (url === '/api/v1/tenants/me') return { data: { id: 1, restore_epoch: 0 } };
                if (url === '/api/v1/patients/42/payments') return { data: [...serverPayments] };
                return { data: [] };
            });
            postSpy.mockImplementation(async (_url, payload, config) => {
                seenCalls.push({ payload, key: getHeader(config?.headers, 'Idempotency-Key') });
                if (String(payload.date).startsWith('2026-01-')) {
                    throw makePeriodClosedError('2026-01');
                }
                const created = { id: 2, patient_id: 42, amount: Number(payload.amount), date: payload.date, receipt_number: 2, is_voided: false };
                serverPayments.push(created);
                return { data: created };
            });

            function Harness() {
                const [isOpen, setIsOpen] = useState(true);
                const { data: payments = [] } = usePatientPayments('42', true);
                const { mutateAsync: createPaymentMutate } = useCreatePayment();
                const { handleSavePayment } = usePatientRecordActions({
                    id: '42',
                    patient: { id: 42, clinic_file_number: 401, name: 'مريض اختباري' },
                    navigate: vi.fn(),
                    t: (_k, d) => (typeof d === 'string' ? d : _k),
                    refetchPatient: vi.fn(),
                    refetchAttachments: vi.fn(),
                    refetchHistory: vi.fn(),
                    refetchWorkspace: vi.fn(),
                    createPaymentMutate,
                    deletePaymentMutate: vi.fn(),
                    setIsEditPatientOpen: vi.fn(),
                    setIsPaymentModalOpen: setIsOpen,
                    setIsTreatmentSheetOpen: vi.fn(),
                    setIsRxModalOpen: vi.fn(),
                    setEditingTreatmentId: vi.fn(),
                    setNewTreatment: vi.fn(),
                    getInitialTreatment: vi.fn(),
                });
                const totalPaid = payments.reduce((sum, p) => sum + Number(p.amount), 0);
                return (
                    <div>
                        <div data-testid="paid-total">{totalPaid}</div>
                        <PaymentModal isOpen={isOpen} onClose={() => setIsOpen(false)} onAdd={handleSavePayment} patientId="42" />
                    </div>
                );
            }

            render(
                <QueryClientProvider client={queryClient}>
                    <Harness />
                </QueryClientProvider>,
            );
            await waitFor(() => expect(screen.getByTestId('paid-total')).toHaveTextContent('75'));

            fireEvent.change(screen.getByRole('spinbutton', { name: 'المبلغ المدفوع' }), { target: { value: '55' } });
            fireEvent.change(screen.getByLabelText('Payment date'), { target: { value: '2026-01-15' } });
            fireEvent.click(screen.getByRole('button', { name: 'إضافة' }));

            await waitFor(() => expect(screen.getByRole('alert')).toBeInTheDocument());
            expect(seenCalls[0].payload.date).toBe('2026-01-15T00:00:00');
            expect(screen.getByRole('alert').textContent).toMatch(/مقفولة|closed period/i);
            expect(screen.getByRole('spinbutton', { name: 'المبلغ المدفوع' })).toHaveValue(55);
            expect(screen.getByTestId('paid-total')).toHaveTextContent('75');

            // Switch to open month -> new independent attempt succeeds.
            fireEvent.change(screen.getByLabelText('Payment date'), { target: { value: '2026-02-15' } });
            fireEvent.click(screen.getByRole('button', { name: 'إضافة' }));

            await waitFor(() => expect(screen.getByTestId('paid-total')).toHaveTextContent('130'));
            expect(seenCalls).toHaveLength(2);
            expect(seenCalls[1].payload.date).toBe('2026-02-15T00:00:00');
            expect(seenCalls[1].key).not.toBe(seenCalls[0].key);
        });

        it('two intentional independent payments of 50 with distinct keys produce 2 receipts (75 + 50 + 50 = 175)', async () => {
            const queryClient = createTestQueryClient();
            const serverPayments = [{ id: 1, patient_id: 42, amount: 75, receipt_number: 1, is_voided: false }];
            const seenKeys = [];
            let nextId = 2;

            getSpy.mockImplementation(async (url) => {
                if (url === '/api/v1/tenants/me') return { data: { id: 1, restore_epoch: 0 } };
                if (url === '/api/v1/patients/42/payments') return { data: [...serverPayments] };
                return { data: [] };
            });
            postSpy.mockImplementation(async (_url, payload, config) => {
                seenKeys.push(getHeader(config?.headers, 'Idempotency-Key'));
                const created = { id: nextId++, patient_id: 42, amount: Number(payload.amount), receipt_number: nextId, is_voided: false };
                serverPayments.push(created);
                return { data: created };
            });

            const wrapper = ({ children }) => (
                <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
            );
            const { result: payList } = renderHook(() => usePatientPayments('42', true), { wrapper });
            const { result: createPay } = renderHook(() => useCreatePayment(), { wrapper });

            await waitFor(() => expect(payList.current.data).toHaveLength(1));

            await act(async () => {
                await createPay.current.mutateAsync({ patient_id: 42, expected_clinic_file_number: 401, amount: 50 });
            });
            await act(async () => {
                await createPay.current.mutateAsync({ patient_id: 42, expected_clinic_file_number: 401, amount: 50 });
            });

            await waitFor(() => expect(payList.current.data).toHaveLength(3));
            const totalPaid = payList.current.data.reduce((sum, p) => sum + Number(p.amount), 0);
            expect(totalPaid).toBe(175);
            expect(seenKeys).toHaveLength(2);
            expect(seenKeys[1]).not.toBe(seenKeys[0]);
        });

        it('post-commit refresh failure allows reloading figures without re-submitting POST /api/v1/payments', async () => {
            const { useState } = await import('react');
            const queryClient = createTestQueryClient();
            const serverPayments = [{ id: 1, patient_id: 42, amount: 75, receipt_number: 1, is_voided: false }];
            let paymentFetchCalls = 0;

            getSpy.mockImplementation(async (url) => {
                if (url === '/api/v1/tenants/me') return { data: { id: 1, restore_epoch: 0 } };
                if (url === '/api/v1/patients/42/payments') {
                    paymentFetchCalls += 1;
                    // 1st call: initial load succeeds; 2nd call: post-commit refresh fails; 3rd call: manual reload succeeds.
                    if (paymentFetchCalls === 2) {
                        const err = new Error('Refresh temporarily failed');
                        err.response = { status: 503 };
                        throw err;
                    }
                    return { data: [...serverPayments] };
                }
                return { data: [] };
            });
            postSpy.mockImplementation(async (_url, payload) => {
                const created = { id: 2, patient_id: 42, amount: Number(payload.amount), receipt_number: 2, is_voided: false };
                serverPayments.push(created);
                return { data: created };
            });

            function Harness() {
                const [isOpen, setIsOpen] = useState(true);
                const { data: payments = [] } = usePatientPayments('42', true);
                const { mutateAsync: createPaymentMutate } = useCreatePayment();
                const { handleSavePayment } = usePatientRecordActions({
                    id: '42',
                    patient: { id: 42, clinic_file_number: 401, name: 'مريض اختباري' },
                    navigate: vi.fn(),
                    t: (_k, d) => (typeof d === 'string' ? d : _k),
                    refetchPatient: vi.fn(),
                    refetchAttachments: vi.fn(),
                    refetchHistory: vi.fn(),
                    refetchWorkspace: vi.fn(),
                    createPaymentMutate,
                    deletePaymentMutate: vi.fn(),
                    setIsEditPatientOpen: vi.fn(),
                    setIsPaymentModalOpen: setIsOpen,
                    setIsTreatmentSheetOpen: vi.fn(),
                    setIsRxModalOpen: vi.fn(),
                    setEditingTreatmentId: vi.fn(),
                    setNewTreatment: vi.fn(),
                    getInitialTreatment: vi.fn(),
                });
                const totalPaid = payments.reduce((sum, p) => sum + Number(p.amount), 0);
                return (
                    <div>
                        <div data-testid="paid-total">{totalPaid}</div>
                        <PaymentModal isOpen={isOpen} onClose={() => setIsOpen(false)} onAdd={handleSavePayment} patientId="42" />
                    </div>
                );
            }

            render(
                <QueryClientProvider client={queryClient}>
                    <Harness />
                </QueryClientProvider>,
            );
            await waitFor(() => expect(screen.getByTestId('paid-total')).toHaveTextContent('75'));

            fireEvent.change(screen.getByRole('spinbutton', { name: 'المبلغ المدفوع' }), { target: { value: '55' } });
            fireEvent.click(screen.getByRole('button', { name: 'إضافة' }));

            // Payment confirmed, refresh failed -> reload button shown, submit payment button hidden/gone.
            const reloadBtn = await screen.findByRole('button', { name: /إعادة تحميل الأرقام|Reload figures/i });
            expect(reloadBtn).toBeInTheDocument();
            expect(screen.queryByRole('button', { name: 'إضافة' })).not.toBeInTheDocument();
            expect(postSpy).toHaveBeenCalledTimes(1);

            // Click reload figures -> refetches without creating a 2nd POST!
            fireEvent.click(reloadBtn);
            await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
            expect(postSpy).toHaveBeenCalledTimes(1);
            expect(screen.getByTestId('paid-total')).toHaveTextContent('130');
        });
    });

    describe('Path 2: Patient Accounts (usePatientAccounts + RecordPaymentModal)', () => {
        it('covers slow request, offline no-replay, lost response replay, closed period date + open retry, and post-commit refresh reload', async () => {
            const { useState } = await import('react');
            const queryClient = createTestQueryClient();
            const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');
            let currentPaid = 75;
            let accountsFetchCount = 0;
            let failNextAccountsFetch = false;

            financialsApi.getPatientsReport.mockImplementation(async () => {
                accountsFetchCount += 1;
                if (failNextAccountsFetch) {
                    failNextAccountsFetch = false;
                    const err = new Error('Temporary accounts refresh failure');
                    err.response = { status: 503 };
                    throw err;
                }
                return {
                    data: {
                        data: {
                            total: 1,
                            summary: { total_outstanding: 300 - currentPaid },
                            patients: [
                                {
                                    patient_id: 42,
                                    clinic_file_number: 401,
                                    patient_name: 'مريض اختباري',
                                    total_invoiced: 300,
                                    total_paid: currentPaid,
                                    all_time_outstanding: 300 - currentPaid,
                                },
                            ],
                        },
                    },
                };
            });
            financialsApi.getFinanceSummary.mockResolvedValue({ data: { data: { income: { all_time_outstanding: 225 } } } });
            getSpy.mockImplementation(async (url) => {
                if (url === '/api/v1/tenants/me') return { data: { id: 1, restore_epoch: 0 } };
                return { data: [] };
            });

            function AccountsPaymentHarness() {
                const [isOpen, setIsOpen] = useState(true);
                const { items, createPayment, isCreating } = usePatientAccounts(20);
                return (
                    <div>
                        <div data-testid="accounts-paid">{items[0]?.total_paid ?? 'loading'}</div>
                        <button type="button" onClick={() => setIsOpen(true)}>open-modal</button>
                        <RecordPaymentModal
                            isOpen={isOpen}
                            initialPatientId={42}
                            initialPatient={{ id: 42, name: 'مريض اختباري', clinic_file_number: 401 }}
                            remainingBalance={300 - currentPaid}
                            onClose={() => setIsOpen(false)}
                            onSubmit={createPayment}
                            isSubmitting={isCreating}
                        />
                    </div>
                );
            }

            render(
                <QueryClientProvider client={queryClient}>
                    <MemoryRouter initialEntries={['/finance/patient-accounts']}>
                        <AccountsPaymentHarness />
                    </MemoryRouter>
                </QueryClientProvider>,
            );

            await waitFor(() => expect(screen.getByTestId('accounts-paid')).toHaveTextContent('75'));

            // 1. Offline before send -> zero POST, keeps amount=55, no auto-replay on reconnect.
            act(() => {
                useConnectivityStore.getState().setState(CONNECTION_STATES.OFFLINE);
            });
            fireEvent.change(screen.getByPlaceholderText('0.00'), { target: { value: '55' } });
            fireEvent.click(screen.getByRole('button', { name: 'تسجيل السند' }));

            await waitFor(() => expect(screen.getByRole('alert')).toBeInTheDocument());
            expect(screen.getByRole('alert').textContent).toMatch(/لم تُرسل|not sent/i);
            expect(screen.getByPlaceholderText('0.00')).toHaveValue(55);
            expect(postSpy).not.toHaveBeenCalled();

            act(() => {
                useConnectivityStore.getState().setState(CONNECTION_STATES.ONLINE);
                window.dispatchEvent(new Event('online'));
            });
            await act(async () => {
                await new Promise((r) => setTimeout(r, 20));
            });
            expect(postSpy).not.toHaveBeenCalled();

            // 2. Closed period 409: set closed-month date -> sends date, keeps inputs, then open-month date succeeds.
            const closedAttemptCalls = [];
            postSpy.mockImplementationOnce(async (_url, payload, config) => {
                closedAttemptCalls.push({ payload, key: getHeader(config?.headers, 'Idempotency-Key') });
                throw makePeriodClosedError('2026-01');
            });

            const dateInput = screen.getByLabelText(/تاريخ التحصيل|Payment Date/i);
            fireEvent.change(dateInput, { target: { value: '2026-01-15' } });
            fireEvent.click(screen.getByRole('button', { name: 'تسجيل السند' }));

            await waitFor(() => expect(screen.getByRole('alert').textContent).toMatch(/مقفولة|closed period/i));
            expect(closedAttemptCalls[0].payload.date).toBe('2026-01-15T00:00:00');
            expect(screen.getByPlaceholderText('0.00')).toHaveValue(55);
            expect(screen.getByTestId('accounts-paid')).toHaveTextContent('75');

            // 3. Slow request on open-month date + duplicate click block + post-commit refresh failure recovery.
            const slowDeferred = createDeferred();
            postSpy.mockImplementationOnce(async (_url, payload, config) => {
                closedAttemptCalls.push({ payload, key: getHeader(config?.headers, 'Idempotency-Key') });
                return slowDeferred.promise;
            });

            fireEvent.change(dateInput, { target: { value: '2026-02-15' } });
            const submitBtn = screen.getByRole('button', { name: 'تسجيل السند' });
            fireEvent.click(submitBtn);
            fireEvent.click(submitBtn);

            await waitFor(() => {
                expect(screen.getAllByText(/جارٍ تسجيل الدفعة/).length).toBeGreaterThan(0);
            });
            expect(closedAttemptCalls).toHaveLength(2);
            expect(closedAttemptCalls[1].payload.date).toBe('2026-02-15T00:00:00');
            expect(closedAttemptCalls[1].key).not.toBe(closedAttemptCalls[0].key);
            expect(screen.getByTestId('accounts-paid')).toHaveTextContent('75');

            // Confirm payment on server, but fail the first post-commit accounts refresh.
            currentPaid = 130;
            failNextAccountsFetch = true;
            await act(async () => {
                slowDeferred.resolve({
                    data: { id: 2, patient_id: 42, amount: 55, receipt_number: 2, date: '2026-02-15T00:00:00' },
                });
            });

            const reloadBtn = await screen.findByRole('button', { name: /إعادة تحميل الأرقام|Reload figures/i });
            expect(reloadBtn).toBeInTheDocument();
            expect(postSpy).toHaveBeenCalledTimes(2); // 1 closed-period + 1 open-period, zero re-charge

            fireEvent.click(reloadBtn);
            await waitFor(() => expect(screen.getByTestId('accounts-paid')).toHaveTextContent('130'));
            expect(postSpy).toHaveBeenCalledTimes(2); // still zero re-charge!
            expect(accountsFetchCount).toBeGreaterThanOrEqual(3);
            expect(invalidateSpy).toHaveBeenCalledWith(expect.objectContaining({ queryKey: ['installments-due'] }));
            expect(invalidateSpy).toHaveBeenCalledWith(expect.objectContaining({ queryKey: ['patient-installments'] }));
            expect(invalidateSpy).toHaveBeenCalledWith(expect.objectContaining({ queryKey: queryKeys.dashboardStats }));
            // 4. Lost response -> shows "نتيجة التحصيل غير مؤكدة" and replays exact Idempotency-Key -> then two independent payments of 50 with distinct keys.
            fireEvent.click(screen.getByRole('button', { name: 'open-modal' }));
            await waitFor(() => expect(screen.getByPlaceholderText('0.00')).toBeInTheDocument());

            const replayKeys = [];
            postSpy.mockImplementationOnce(async (_url, _payload, config) => {
                replayKeys.push(getHeader(config?.headers, 'Idempotency-Key'));
                throw makeNetworkDropError();
            });
            postSpy.mockImplementationOnce(async (_url, payload, config) => {
                replayKeys.push(getHeader(config?.headers, 'Idempotency-Key'));
                currentPaid += Number(payload.amount);
                return { data: { id: 3, patient_id: 42, amount: Number(payload.amount), receipt_number: 3 } };
            });

            fireEvent.change(screen.getByPlaceholderText('0.00'), { target: { value: '50' } });
            fireEvent.click(screen.getByRole('button', { name: 'تسجيل السند' }));

            await waitFor(() => {
                expect(screen.getByText(/نتيجة التحصيل غير مؤكدة/)).toBeInTheDocument();
            });
            expect(screen.getByPlaceholderText('0.00')).toHaveValue(50);

            fireEvent.click(screen.getByRole('button', { name: 'تسجيل السند' }));
            await waitFor(() => expect(screen.getByTestId('accounts-paid')).toHaveTextContent('180'));
            expect(replayKeys).toHaveLength(2);
            expect(replayKeys[1]).toBe(replayKeys[0]);

            // Second independent intentional payment of 50 gets a distinct Idempotency-Key -> 180 + 50 = 230.
            fireEvent.click(screen.getByRole('button', { name: 'open-modal' }));
            await waitFor(() => expect(screen.getByPlaceholderText('0.00')).toBeInTheDocument());

            let secondIndependentKey = null;
            postSpy.mockImplementationOnce(async (_url, payload, config) => {
                secondIndependentKey = getHeader(config?.headers, 'Idempotency-Key');
                currentPaid += Number(payload.amount);
                return { data: { id: 4, patient_id: 42, amount: Number(payload.amount), receipt_number: 4 } };
            });
            fireEvent.change(screen.getByPlaceholderText('0.00'), { target: { value: '50' } });
            fireEvent.click(screen.getByRole('button', { name: 'تسجيل السند' }));
            await waitFor(() => expect(screen.getByTestId('accounts-paid')).toHaveTextContent('230'));
            expect(secondIndependentKey).toBeTruthy();
            expect(secondIndependentKey).not.toBe(replayKeys[0]);
        });
    });

    describe('Path 3: Cash Movements / Payments (usePayments + RecordPaymentModal)', () => {
        it('covers slow request, offline no-replay, closed period date + open retry, lost response replay, two independent 50 payments, post-commit refresh reload, and tenant/user fence isolation', async () => {
            const { useState } = await import('react');
            const queryClient = createTestQueryClient();
            const receipts = [
                { id: 1, patient_id: 42, patient_name: 'مريض اختباري', amount: 75, receipt_number: 1, date: '2026-08-01T00:00:00', is_voided: false },
            ];
            const seenKeys = [];
            let committedReceipt = null;
            let failNextPaymentsFetch = false;
            const slowReplayDeferred = createDeferred();

            getSpy.mockImplementation(async (url) => {
                if (url === '/api/v1/tenants/me') return { data: { id: 1, restore_epoch: 0 } };
                if (url === '/api/v1/payments') {
                    if (failNextPaymentsFetch) {
                        failNextPaymentsFetch = false;
                        const err = new Error('Temporary payments refresh failure');
                        err.response = { status: 503 };
                        throw err;
                    }
                    return { data: [...receipts] };
                }
                return { data: [] };
            });

            postSpy.mockImplementation(async (_url, payload, config) => {
                const key = getHeader(config?.headers, 'Idempotency-Key');
                seenKeys.push({ key, date: payload.date, amount: Number(payload.amount) });
                if (String(payload.date || '').startsWith('2026-01-')) {
                    throw makePeriodClosedError('2026-01');
                }
                if (seenKeys.length === 2) {
                    committedReceipt = {
                        id: 2,
                        patient_id: 42,
                        patient_name: 'مريض اختباري',
                        amount: Number(payload.amount),
                        receipt_number: 2,
                        date: payload.date || '2026-08-18T00:00:00',
                        is_voided: false,
                    };
                    receipts.push(committedReceipt);
                    throw makeNetworkDropError();
                }
                if (seenKeys.length === 3) {
                    return slowReplayDeferred.promise;
                }
                const nextReceipt = {
                    id: receipts.length + 1,
                    patient_id: 42,
                    patient_name: 'مريض اختباري',
                    amount: Number(payload.amount),
                    receipt_number: receipts.length + 1,
                    date: payload.date || '2026-08-18T00:00:00',
                    is_voided: false,
                };
                receipts.push(nextReceipt);
                return { data: nextReceipt };
            });

            function PaymentsHarness() {
                const [isOpen, setIsOpen] = useState(true);
                const { items, createPayment, isCreating } = usePayments(20);
                const total = items.reduce((s, r) => s + Number(r.amount), 0);
                return (
                    <div>
                        <div data-testid="payments-total">{total}</div>
                        <div data-testid="payments-count">{items.length}</div>
                        <button type="button" onClick={() => setIsOpen(true)}>open-payments-modal</button>
                        <RecordPaymentModal
                            isOpen={isOpen}
                            initialPatientId={42}
                            initialPatient={{ id: 42, name: 'مريض اختباري', clinic_file_number: 401 }}
                            onClose={() => setIsOpen(false)}
                            onSubmit={createPayment}
                            isSubmitting={isCreating}
                        />
                    </div>
                );
            }

            render(
                <QueryClientProvider client={queryClient}>
                    <MemoryRouter initialEntries={['/finance/payments']}>
                        <PaymentsHarness />
                    </MemoryRouter>
                </QueryClientProvider>,
            );

            await waitFor(() => expect(screen.getByTestId('payments-total')).toHaveTextContent('75'));

            // 1. Offline before send -> zero POST, preserves amount, zero auto-POST on reconnect.
            act(() => {
                useConnectivityStore.getState().setState(CONNECTION_STATES.OFFLINE);
            });
            fireEvent.change(screen.getByPlaceholderText('0.00'), { target: { value: '55' } });
            fireEvent.click(screen.getByRole('button', { name: 'تسجيل السند' }));
            await waitFor(() => expect(screen.getByRole('alert').textContent).toMatch(/لم تُرسل|not sent/i));
            expect(screen.getByPlaceholderText('0.00')).toHaveValue(55);
            expect(postSpy).not.toHaveBeenCalled();

            act(() => {
                useConnectivityStore.getState().setState(CONNECTION_STATES.ONLINE);
                window.dispatchEvent(new Event('online'));
            });
            await act(async () => {
                await new Promise((r) => setTimeout(r, 20));
            });
            expect(postSpy).not.toHaveBeenCalled();

            // 2. Closed period 409 sends date and keeps inputs; paid stays 75.
            const dateInput = screen.getByLabelText(/تاريخ التحصيل|Payment Date/i);
            fireEvent.change(dateInput, { target: { value: '2026-01-15' } });
            fireEvent.click(screen.getByRole('button', { name: 'تسجيل السند' }));
            await waitFor(() => expect(screen.getByRole('alert').textContent).toMatch(/مقفولة|closed period/i));
            expect(seenKeys[0].date).toBe('2026-01-15T00:00:00');
            expect(screen.getByTestId('payments-total')).toHaveTextContent('75');

            // 3. Open month lost response -> shows "نتيجة التحصيل غير مؤكدة" and keeps inputs + Idempotency-Key.
            fireEvent.change(dateInput, { target: { value: '2026-02-15' } });
            fireEvent.click(screen.getByRole('button', { name: 'تسجيل السند' }));

            await waitFor(() => {
                expect(screen.getByText(/نتيجة التحصيل غير مؤكدة/)).toBeInTheDocument();
            });
            expect(seenKeys[1].date).toBe('2026-02-15T00:00:00');
            expect(seenKeys[1].key).not.toBe(seenKeys[0].key);
            expect(screen.getByTestId('payments-total')).toHaveTextContent('75');
            expect(screen.getByPlaceholderText('0.00')).toHaveValue(55);

            // 4. Slow replay -> shows "جارٍ تسجيل الدفعة", reuses exact K1, blocks duplicate clicks, post-commit refresh failure -> reload without re-charge.
            const submitBtn = screen.getByRole('button', { name: 'تسجيل السند' });
            fireEvent.click(submitBtn);
            fireEvent.click(submitBtn);

            await waitFor(() => {
                expect(screen.getAllByText(/جارٍ تسجيل الدفعة/).length).toBeGreaterThan(0);
            });
            expect(seenKeys).toHaveLength(3);
            expect(seenKeys[2].key).toBe(seenKeys[1].key);
            expect(screen.getByTestId('payments-total')).toHaveTextContent('75');

            failNextPaymentsFetch = true;
            await act(async () => {
                slowReplayDeferred.resolve({ data: committedReceipt });
            });

            const reloadBtn = await screen.findByRole('button', { name: /إعادة تحميل الأرقام|Reload figures/i });
            expect(reloadBtn).toBeInTheDocument();
            expect(postSpy).toHaveBeenCalledTimes(3);

            fireEvent.click(reloadBtn);
            await waitFor(() => expect(screen.getByTestId('payments-total')).toHaveTextContent('130'));
            expect(screen.getByTestId('payments-count')).toHaveTextContent('2');
            expect(postSpy).toHaveBeenCalledTimes(3);
            expect(listUnresolvedOperations()).toHaveLength(0);

            // 5. Two intentional independent payments of 50 with distinct keys produce 2 new receipts (130 + 50 + 50 = 230).
            for (const expectedTotal of ['180', '230']) {
                fireEvent.click(screen.getByRole('button', { name: 'open-payments-modal' }));
                await waitFor(() => expect(screen.getByPlaceholderText('0.00')).toBeInTheDocument());
                fireEvent.change(screen.getByPlaceholderText('0.00'), { target: { value: '50' } });
                fireEvent.click(screen.getByRole('button', { name: 'تسجيل السند' }));
                await waitFor(() => expect(screen.getByTestId('payments-total')).toHaveTextContent(expectedTotal));
            }
            expect(screen.getByTestId('payments-count')).toHaveTextContent('4');
            expect(seenKeys).toHaveLength(5);
            expect(seenKeys[4].key).not.toBe(seenKeys[3].key);

            // 6. Verify tenant/user isolation and restore-epoch fencing are preserved.
            act(() => {
                beginUnresolvedOperation({ operation: 'payment.create', targetId: 42, restoreEpoch: 0 });
                useTenantStore.getState().setRestoreEpoch(1, 1, 10);
            });
            expect(listFencedOperations({ operation: 'payment.create', targetId: 42 })).toHaveLength(1);

            // Another tenant/user must NOT see tenant 1's fenced op.
            act(() => {
                setSessionIdentity({ userId: 20, tenantId: 2, restoreEpoch: 1 });
            });
            expect(listFencedOperations({ operation: 'payment.create', targetId: 42 })).toHaveLength(0);
        });
    });

    describe('Reviewer findings regressions (Findings 1–4)', () => {
        it('Finding 1: scopes payment-specific offline and uncertain copy strictly to payment.create without regressing other operations', async () => {
            // Non-payment offline write error (e.g., patient edit / generic write) must NOT mention payment.
            const genericOffline = createOfflineWriteError();
            document.documentElement.dir = 'rtl';
            document.documentElement.lang = 'ar';
            expect(formatApiError(genericOffline)).not.toMatch(/الدفعة|التحصيل|payment/i);
            document.documentElement.dir = 'ltr';
            document.documentElement.lang = 'en';
            expect(formatApiError(genericOffline)).not.toMatch(/payment|receipt/i);

            // Offline expense.create and payment.void must NOT carry payment-create copy.
            act(() => {
                useConnectivityStore.getState().setState(CONNECTION_STATES.OFFLINE);
            });
            let expenseOfflineErr = null;
            try {
                await createExpense({ item_name: 'Synthetic Gloves', cost: 25 });
            } catch (err) {
                expenseOfflineErr = err;
            }
            let voidOfflineErr = null;
            try {
                await voidPayment(77, 'synthetic');
            } catch (err) {
                voidOfflineErr = err;
            }
            let paymentOfflineErr = null;
            try {
                await createPayment({ patient_id: 42, expected_clinic_file_number: 401, amount: 55 });
            } catch (err) {
                paymentOfflineErr = err;
            }

            expect(expenseOfflineErr?.isOfflineWriteBlock).toBe(true);
            expect(voidOfflineErr?.isOfflineWriteBlock).toBe(true);
            expect(paymentOfflineErr?.isOfflineWriteBlock).toBe(true);

            document.documentElement.dir = 'rtl';
            document.documentElement.lang = 'ar';
            expect(formatApiError(expenseOfflineErr)).not.toMatch(/الدفعة|التحصيل|payment/i);
            expect(formatApiError(voidOfflineErr)).not.toMatch(/الدفعة|التحصيل|payment/i);
            expect(formatApiError(paymentOfflineErr)).toMatch(/الدفعة/);

            document.documentElement.dir = 'ltr';
            document.documentElement.lang = 'en';
            expect(formatApiError(expenseOfflineErr)).not.toMatch(/payment|receipt/i);
            expect(formatApiError(voidOfflineErr)).not.toMatch(/payment|receipt/i);
            expect(formatApiError(paymentOfflineErr)).toMatch(/payment was not sent/i);

            // Online network drop on expense.create and payment.void must NOT mark payment outcomeUncertain or emit payment wording.
            act(() => {
                useConnectivityStore.getState().setState(CONNECTION_STATES.ONLINE);
            });
            postSpy.mockImplementation(() => Promise.reject(makeNetworkDropError()));

            let expenseNetErr = null;
            try {
                await createExpense({ item_name: 'Synthetic Masks', cost: 30 });
            } catch (err) {
                expenseNetErr = err;
            }
            let voidNetErr = null;
            try {
                await voidPayment(77, 'synthetic');
            } catch (err) {
                voidNetErr = err;
            }
            let paymentNetErr = null;
            try {
                await createPayment({ patient_id: 42, expected_clinic_file_number: 401, amount: 55 });
            } catch (err) {
                paymentNetErr = err;
            }

            expect(expenseNetErr?.outcomeUncertain).not.toBe(true);
            expect(voidNetErr?.outcomeUncertain).not.toBe(true);
            expect(paymentNetErr?.outcomeUncertain).toBe(true);

            expect(formatApiError(expenseNetErr)).not.toMatch(/payment|receipt|الدفعة|التحصيل/i);
            expect(formatApiError(voidNetErr)).not.toMatch(/payment|receipt|الدفعة|التحصيل/i);
            expect(formatApiError(paymentNetErr)).toMatch(/Payment outcome is uncertain/i);
            document.documentElement.dir = 'rtl';
            document.documentElement.lang = 'ar';
            expect(formatApiError(paymentNetErr)).toMatch(/نتيجة التحصيل غير مؤكدة/);
        });

        it('Finding 2A: uncertain outcome freezes modal fields, rejects changed payload retries under same key without storing PHI in localStorage, and unlocks after resolution', async () => {
            const seenCalls = [];
            postSpy.mockImplementation(async (_url, payload, config) => {
                const key = getHeader(config?.headers, 'Idempotency-Key');
                seenCalls.push({ payload, key });
                if (seenCalls.length === 1) {
                    throw makeNetworkDropError();
                }
                return {
                    data: {
                        id: seenCalls.length,
                        patient_id: payload.patient_id,
                        amount: Number(payload.amount),
                        receipt_number: seenCalls.length,
                    },
                };
            });

            // 1. Direct API / billing.js guard: uncertain attempt with amount=55 & sensitive note.
            let deterministicUuidSeq = 0;
            const randomUuidSpy = vi.spyOn(globalThis.crypto, 'randomUUID').mockImplementation(() => {
                let uuid;
                do {
                    deterministicUuidSeq += 1;
                    uuid = `11111111-2222-4000-8000-${deterministicUuidSeq.toString(16).padStart(12, '0')}`;
                } while (uuid.includes('401'));
                return uuid;
            });
            try {
                vi.setSystemTime(new Date('2026-03-08T10:00:00.000Z'));
                await expect(
                    createPayment({
                        patient_id: 42,
                        expected_clinic_file_number: 401,
                        amount: 55,
                        notes: 'Synthetic Private Note XYZ',
                        date: '2026-02-15T00:00:00',
                    }),
                ).rejects.toMatchObject({ outcomeUncertain: true });
            } finally {
                vi.useRealTimers();
                randomUuidSpy.mockRestore();
            }

            expect(seenCalls).toHaveLength(1);
            const originalKey = seenCalls[0].key;

            // Keep PHI and payment payload completely OUT of localStorage.
            const rawStorage = JSON.stringify(window.localStorage);
            expect(rawStorage).not.toContain('Synthetic Private Note XYZ');
            expect(rawStorage).not.toContain('401');
            expect(rawStorage).not.toContain('2026-02-15');
            expect(rawStorage).not.toContain('"amount"');

            // Attempting to retry under the same key with a CHANGED amount must be rejected BEFORE HTTP dispatch.
            await expect(
                createPayment({
                    patient_id: 42,
                    expected_clinic_file_number: 401,
                    amount: 80,
                    notes: 'Synthetic Private Note XYZ',
                    date: '2026-02-15T00:00:00',
                }),
            ).rejects.toMatchObject({ code: 'payment_retry_payload_mismatch' });
            expect(seenCalls).toHaveLength(1);
            expect(listUnresolvedOperations()).toHaveLength(1);
            expect(listUnresolvedOperations()[0].idempotencyKey).toBe(originalKey);

            // Retrying with the EXACT original payload reuses originalKey and resolves cleanly.
            await createPayment({
                patient_id: 42,
                expected_clinic_file_number: 401,
                amount: 55,
                notes: 'Synthetic Private Note XYZ',
                date: '2026-02-15T00:00:00',
            });
            expect(seenCalls).toHaveLength(2);
            expect(seenCalls[1].key).toBe(originalKey);
            expect(listUnresolvedOperations()).toHaveLength(0);

            // Independent subsequent payment with a different amount gets a new key and succeeds.
            await createPayment({
                patient_id: 42,
                expected_clinic_file_number: 401,
                amount: 90,
                date: '2026-02-16T00:00:00',
            });
            expect(seenCalls).toHaveLength(3);
            expect(seenCalls[2].key).not.toBe(originalKey);

            // 2. UI freeze check in PaymentModal and RecordPaymentModal on uncertain outcome.
            const uncertainSubmit = vi.fn().mockImplementation(async (payload) =>
                createPayment({
                    ...payload,
                    patient_id: 42,
                    expected_clinic_file_number: 401,
                }),
            );
            postSpy.mockRejectedValueOnce(makeNetworkDropError());

            const { unmount } = render(
                <PaymentModal
                    isOpen={true}
                    onClose={vi.fn()}
                    onAdd={uncertainSubmit}
                    patientId="42"
                    remainingBalance={200}
                />,
            );
            const modalAmount = screen.getByRole('spinbutton', { name: 'المبلغ المدفوع' });
            fireEvent.change(modalAmount, { target: { value: '55' } });
            fireEvent.click(screen.getByRole('button', { name: 'إضافة' }));

            await waitFor(() => expect(screen.getByTestId('payment-uncertain-notice')).toBeInTheDocument());
            expect(modalAmount).toBeDisabled();
            expect(screen.getByLabelText('طريقة الدفع')).toBeDisabled();
            expect(screen.getByLabelText('Payment date')).toBeDisabled();
            expect(screen.getByLabelText('ملاحظات')).toBeDisabled();
            // Retry button stays enabled so user can safely retry the exact frozen submission.
            expect(screen.getByRole('button', { name: 'إضافة' })).not.toBeDisabled();
            unmount();

            // Clean unresolved entry before checking RecordPaymentModal freeze.
            window.localStorage.clear();
            const queryClient = createTestQueryClient();
            postSpy.mockRejectedValueOnce(makeNetworkDropError());
            render(
                <QueryClientProvider client={queryClient}>
                    <RecordPaymentModal
                        isOpen={true}
                        initialPatientId={42}
                        initialPatient={{ id: 42, name: 'مريض اختباري', clinic_file_number: 401 }}
                        onClose={vi.fn()}
                        onSubmit={(payload) => createPayment(payload)}
                    />
                </QueryClientProvider>,
            );
            const recordAmount = screen.getByPlaceholderText('0.00');
            fireEvent.change(recordAmount, { target: { value: '55' } });
            fireEvent.click(screen.getByRole('button', { name: 'تسجيل السند' }));

            await waitFor(() => expect(screen.getByTestId('payment-uncertain-notice')).toBeInTheDocument());
            expect(recordAmount).toBeDisabled();
            expect(screen.getByLabelText(/تاريخ التحصيل|Payment Date/i)).toBeDisabled();
            expect(screen.getByLabelText(/ملاحظات وسند التحصيل/)).toBeDisabled();
            expect(screen.getByRole('button', { name: 'تسجيل السند' })).not.toBeDisabled();
        });

        it('Finding 2B: blocks cross-tenant, cross-user, and post-restore-epoch cache updates on late payment responses and preserves fenced entries', async () => {
            // (a) Tenant switch while POST /api/v1/payments is in flight.
            {
                const queryClient = createTestQueryClient();
                const tenant2Seed = [{ id: 901, patient_id: 42, amount: 100, receipt_number: 901 }];
                queryClient.setQueryData(['patient', '42', 'payments'], tenant2Seed);
                const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');
                const deferred = createDeferred();
                postSpy.mockImplementationOnce(() => deferred.promise);

                const wrapper = ({ children }) => (
                    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
                );
                const { result: createPay } = renderHook(() => useCreatePayment(), { wrapper });
                const setIsPaymentModalOpen = vi.fn();
                const { result: actions } = renderHook(
                    () => usePatientRecordActions({
                        id: '42',
                        patient: { id: 42, clinic_file_number: 401, name: 'مريض اختباري' },
                        navigate: vi.fn(),
                        t: (_k, d) => (typeof d === 'string' ? d : _k),
                        refetchPatient: vi.fn(),
                        refetchAttachments: vi.fn(),
                        refetchHistory: vi.fn(),
                        refetchWorkspace: vi.fn(),
                        createPaymentMutate: createPay.current.mutateAsync,
                        deletePaymentMutate: vi.fn(),
                        setIsEditPatientOpen: vi.fn(),
                        setIsPaymentModalOpen,
                        setIsTreatmentSheetOpen: vi.fn(),
                        setIsRxModalOpen: vi.fn(),
                        setEditingTreatmentId: vi.fn(),
                        setNewTreatment: vi.fn(),
                        getInitialTreatment: vi.fn(),
                    }),
                    { wrapper },
                );

                let pendingPromise;
                act(() => {
                    pendingPromise = actions.current.handleSavePayment({ amount: 55 });
                });
                await waitFor(() => expect(postSpy).toHaveBeenCalledTimes(1));

                // Switch to Tenant 2 before late response arrives.
                act(() => {
                    setSessionIdentity({ userId: 20, tenantId: 2, restoreEpoch: 0 });
                });
                await act(async () => {
                    deferred.resolve({ data: { id: 2, patient_id: 42, amount: 55, receipt_number: 2 } });
                    await pendingPromise;
                });

                expect(queryClient.getQueryData(['patient', '42', 'payments'])).toEqual(tenant2Seed);
                expect(invalidateSpy).not.toHaveBeenCalled();
                expect(setIsPaymentModalOpen).not.toHaveBeenCalled();
                expect(toast.success).not.toHaveBeenCalled();
            }

            // (b) Same tenant, user switch while POST is in flight.
            {
                vi.clearAllMocks();
                window.localStorage.clear();
                setSessionIdentity({ userId: 10, tenantId: 1, restoreEpoch: 0 });
                const queryClient = createTestQueryClient();
                const user20Seed = [{ id: 902, patient_id: 42, amount: 120, receipt_number: 902 }];
                queryClient.setQueryData(['patient', '42', 'payments'], user20Seed);
                const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');
                const deferred = createDeferred();
                postSpy.mockImplementationOnce(() => deferred.promise);

                const wrapper = ({ children }) => (
                    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
                );
                const { result: createPay } = renderHook(() => useCreatePayment(), { wrapper });

                let pendingPromise;
                act(() => {
                    pendingPromise = createPay.current.mutateAsync({
                        patient_id: 42,
                        expected_clinic_file_number: 401,
                        amount: 55,
                    });
                });
                await waitFor(() => expect(postSpy).toHaveBeenCalledTimes(1));

                act(() => {
                    setSessionIdentity({ userId: 20, tenantId: 1, restoreEpoch: 0 });
                });
                await act(async () => {
                    deferred.resolve({ data: { id: 3, patient_id: 42, amount: 55, receipt_number: 3 } });
                    await pendingPromise;
                });

                expect(queryClient.getQueryData(['patient', '42', 'payments'])).toEqual(user20Seed);
                expect(invalidateSpy).not.toHaveBeenCalled();
            }

            // (c) Same tenant & user, restore epoch advances while POST is in flight -> fenced op preserved & no cache pollution.
            {
                vi.clearAllMocks();
                window.localStorage.clear();
                setSessionIdentity({ userId: 10, tenantId: 1, restoreEpoch: 0 });
                const queryClient = createTestQueryClient();
                const epoch1Seed = [{ id: 903, patient_id: 42, amount: 200, receipt_number: 903 }];
                queryClient.setQueryData(['patient', '42', 'payments'], epoch1Seed);
                const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');
                const deferred = createDeferred();
                postSpy.mockImplementationOnce(() => deferred.promise);

                const wrapper = ({ children }) => (
                    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
                );
                const { result: createPay } = renderHook(() => useCreatePayment(), { wrapper });

                let pendingPromise;
                act(() => {
                    pendingPromise = createPay.current.mutateAsync({
                        patient_id: 42,
                        expected_clinic_file_number: 401,
                        amount: 55,
                    });
                });
                await waitFor(() => expect(postSpy).toHaveBeenCalledTimes(1));

                // Restore epoch advances to 1 (fencing the in-flight epoch-0 operation).
                act(() => {
                    useTenantStore.getState().setRestoreEpoch(1, 1, 10);
                });
                await act(async () => {
                    deferred.resolve({ data: { id: 4, patient_id: 42, amount: 55, receipt_number: 4 } });
                    await pendingPromise;
                });

                expect(queryClient.getQueryData(['patient', '42', 'payments'])).toEqual(epoch1Seed);
                expect(invalidateSpy).not.toHaveBeenCalled();
                // Fenced operation must remain preserved and block unconfirmed replay.
                expect(listFencedOperations({ operation: 'payment.create', targetId: 42 })).toHaveLength(1);
                await expect(
                    createPayment({ patient_id: 42, expected_clinic_file_number: 401, amount: 55 }),
                ).rejects.toMatchObject({ isFencedOperationError: true });
            }
        });

        it('Finding 3: PaymentModal blocks submission when balanceUnavailable=true while keeping confirmed figures reload reachable', async () => {
            const onAdd = vi.fn();
            const { rerender } = render(
                <PaymentModal
                    isOpen={true}
                    onClose={vi.fn()}
                    onAdd={onAdd}
                    patientId="42"
                    remainingBalance={200}
                    balanceUnavailable={true}
                />,
            );

            expect(screen.getByTestId('payment-balance-unavailable-notice')).toBeInTheDocument();
            fireEvent.change(screen.getByRole('spinbutton', { name: 'المبلغ المدفوع' }), {
                target: { value: '55' },
            });
            const submitBtn = screen.getByRole('button', { name: 'إضافة' });
            expect(submitBtn).toBeDisabled();
            fireEvent.click(submitBtn);
            expect(onAdd).not.toHaveBeenCalled();

            // When balanceUnavailable=false, submit works; if post-commit refresh fails and parent flips
            // balanceUnavailable=true while untrusted, reload figures remains reachable and does not re-submit.
            const retryRefresh = vi.fn().mockResolvedValue({ ok: true });
            const confirmedRes = { data: { id: 11, receipt_number: 11, amount: 55 } };
            const { attachPostCommitRefreshStatus } = await import('@/features/finance/utils/paymentPostCommitRefresh');
            attachPostCommitRefreshStatus(confirmedRes, {
                ok: false,
                receipt: confirmedRes.data,
                retryRefresh,
            });
            onAdd.mockResolvedValueOnce(confirmedRes);

            rerender(
                <PaymentModal
                    isOpen={true}
                    onClose={vi.fn()}
                    onAdd={onAdd}
                    patientId="42"
                    remainingBalance={200}
                    balanceUnavailable={false}
                />,
            );
            fireEvent.click(screen.getByRole('button', { name: 'إضافة' }));

            const reloadBtn = await screen.findByRole('button', { name: /إعادة تحميل الأرقام|Reload figures/i });
            // Simulate parent setting balanceUnavailable=true because balance query refresh failed.
            rerender(
                <PaymentModal
                    isOpen={true}
                    onClose={vi.fn()}
                    onAdd={onAdd}
                    patientId="42"
                    remainingBalance={200}
                    balanceUnavailable={true}
                />,
            );

            expect(reloadBtn).toBeInTheDocument();
            expect(reloadBtn).not.toBeDisabled();
            fireEvent.click(reloadBtn);
            await waitFor(() => expect(retryRefresh).toHaveBeenCalledTimes(1));
            expect(onAdd).toHaveBeenCalledTimes(1);
        });

        it('Finding 4: refreshAfterConfirmedPayment never invalidates the entire cache when a global query key is undefined', async () => {
            const queryClient = createTestQueryClient();
            let unrelatedFetches = 0;
            let patientPaymentFetches = 0;

            function CacheProbe() {
                useQuery({
                    queryKey: ['unrelated', 'settings'],
                    queryFn: async () => {
                        unrelatedFetches += 1;
                        return { theme: 'light' };
                    },
                });
                useQuery({
                    queryKey: ['patient', '42', 'payments'],
                    queryFn: async () => {
                        patientPaymentFetches += 1;
                        return [];
                    },
                });
                return null;
            }

            render(
                <QueryClientProvider client={queryClient}>
                    <CacheProbe />
                </QueryClientProvider>,
            );
            await waitFor(() => {
                expect(unrelatedFetches).toBe(1);
                expect(patientPaymentFetches).toBe(1);
            });

            const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');
            const originalFinancialStats = queryKeys.financialStats;
            const originalAllPayments = queryKeys.allPayments;
            try {
                queryKeys.financialStats = undefined;
                queryKeys.allPayments = undefined;
                await act(async () => {
                    await refreshAfterConfirmedPayment(queryClient, { patientId: '42' });
                });
            } finally {
                queryKeys.financialStats = originalFinancialStats;
                queryKeys.allPayments = originalAllPayments;
            }

            for (const [filter] of invalidateSpy.mock.calls) {
                if (Object.prototype.hasOwnProperty.call(filter || {}, 'queryKey')) {
                    expect(filter.queryKey).toBeDefined();
                    expect(Array.isArray(filter.queryKey)).toBe(true);
                }
            }
            expect(unrelatedFetches).toBe(1);
            expect(patientPaymentFetches).toBe(2);
        });
    });
});
