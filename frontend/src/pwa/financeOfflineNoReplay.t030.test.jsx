import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider, onlineManager } from '@tanstack/react-query';
import { api, OFFLINE_WRITE_BLOCKED_EVENT } from '@/api/apiClient';
import {
    CONNECTION_STATES,
    useConnectivityStore,
} from '@/pwa/connectivity/connectivityStore';
import { resetRestoreEpochDiscovery } from '@/pwa/restoreEpoch';
import { useAuthStore } from '@/store/auth.store';
import { useTenantStore } from '@/store/tenant.store';
import AuthContext from '@/auth/useAuth';
import { usePatientAccounts } from '@/features/finance/patient-accounts/hooks/usePatientAccounts';
import { usePayments } from '@/features/finance/payments/hooks/usePayments';
import { useExpenses } from '@/features/finance/expenses/hooks/useExpenses';
import { usePayroll } from '@/features/finance/payroll/hooks/usePayroll';
import { useDoctorCompensation } from '@/features/finance/compensation/hooks/useDoctorCompensation';
import { useDoctorDetails } from '@/features/finance/compensation/hooks/useDoctorDetails';
import {
    useCreatePayment,
    useVoidPayment,
    useDeletePayment,
    useCreatePatientGeneralDiscount,
    useCreatePatientRefund,
    useCreatePatientCreditTransfer,
    useVoidPatientAccountAdjustment,
} from '@/hooks/usePatientDetails';
import AllocateCreditModal from '@/features/patients/modals/AllocateCreditModal';
import PatientInstallmentsSection from '@/features/installments/PatientInstallmentsSection';

const WRITE_METHODS = new Set(['post', 'put', 'patch', 'delete']);
const ORIGINAL_ADAPTER = api.defaults.adapter;

function setBrowserOnlineState(isOnline) {
    Object.defineProperty(window.navigator, 'onLine', {
        configurable: true,
        value: isOnline,
    });
    onlineManager.setOnline(isOnline);
    useConnectivityStore
        .getState()
        .setState(isOnline ? CONNECTION_STATES.ONLINE : CONNECTION_STATES.OFFLINE);
    window.dispatchEvent(new Event(isOnline ? 'online' : 'offline'));
}

function goOffline() {
    setBrowserOnlineState(false);
}

function goOnline() {
    setBrowserOnlineState(true);
}

function setSessionIdentity({ userId = 10, tenantId = 1, role = 'admin', restoreEpoch = 0 } = {}) {
    useAuthStore.setState({
        user: { id: userId, tenant_id: tenantId, role },
        isAuthenticated: true,
        isAuthLoading: false,
    });
    useTenantStore.setState({
        tenant: { id: tenantId, name: 'Clinic T030', plan: 'business', restore_epoch: restoreEpoch },
        entitlements: null,
        restoreEpoch,
        restoreEpochTenantId: String(tenantId),
        features: {},
    });
}

function makeRealQueryClient() {
    return new QueryClient({
        defaultOptions: {
            queries: { retry: false },
            mutations: { retry: false },
        },
    });
}

function makeWrapper(queryClient, initialEntry = '/') {
    const authValue = {
        user: useAuthStore.getState().user,
        isAuthenticated: true,
        isLoading: false,
    };
    return function Wrapper({ children }) {
        return (
            <AuthContext.Provider value={authValue}>
                <MemoryRouter initialEntries={[initialEntry]}>
                    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
                </MemoryRouter>
            </AuthContext.Provider>
        );
    };
}

function pausedMutationCount(queryClient) {
    return queryClient.getMutationCache().getAll().filter((m) => m.state.isPaused).length;
}

function makeNetworkError(config) {
    const err = new Error('Network Error');
    err.code = 'ERR_NETWORK';
    err.isAxiosError = true;
    err.config = config;
    return err;
}

function makeOkResponse(config, data = { ok: true, id: 1 }) {
    return {
        data,
        status: 200,
        statusText: 'OK',
        headers: {},
        config,
    };
}

function getHeader(headers, name) {
    if (!headers) return undefined;
    if (typeof headers.get === 'function') return headers.get(name);
    const target = name.toLowerCase();
    for (const [key, value] of Object.entries(headers)) {
        if (key.toLowerCase() === target) return value;
    }
    return undefined;
}

async function waitForReconnectSettlement(ms = 150) {
    await act(async () => {
        await Promise.resolve();
        await new Promise((resolve) => setTimeout(resolve, ms));
    });
}

function makeReadResponseData(url = '') {
    if (url.includes('/accounting/patients-report')) {
        return { total: 0, patients: [], summary: { total_outstanding: 0 } };
    }
    if (url.includes('/accounting/salaries')) {
        return { employees: [] };
    }
    if (url.includes('/accounting/doctor-revenue')) {
        return { doctors: [] };
    }
    if (url.includes('/accounting/doctor-details')) {
        return { doctor_id: 7, cases: [] };
    }
    if (url.includes('/expenses')) {
        return { items: [], total: 0 };
    }
    if (url.includes('/allocation-options')) {
        return { 101: '200.00' };
    }
    if (url.includes('/installments/patients/')) {
        return {
            enabled: true,
            plans: [
                {
                    id: 55,
                    title: 'Ortho Plan',
                    status: 'active',
                    total_amount: '300.00',
                    down_payment: '0.00',
                    remaining_amount: '300.00',
                    items: [
                        {
                            id: 551,
                            sequence_no: 1,
                            due_date: '2027-01-15',
                            amount: '100.00',
                            paid_amount: '0.00',
                            remaining_amount: '100.00',
                            status: 'pending',
                        },
                    ],
                },
            ],
        };
    }
    return [];
}

describe('T-030 offline fail-closed & zero auto-replay on reconnect (real QueryClient + real apiClient guard)', () => {
    let writeCalls;
    let writeHandler;
    let blockedEvents;
    let onBlocked;

    beforeEach(() => {
        window.localStorage.clear();
        vi.clearAllMocks();
        resetRestoreEpochDiscovery();
        setSessionIdentity({ userId: 10, tenantId: 1, role: 'admin', restoreEpoch: 0 });
        setBrowserOnlineState(true);

        writeCalls = [];
        writeHandler = async (config) => makeOkResponse(config, { ok: true, id: 1 });
        api.defaults.adapter = async (config) => {
            const method = (config.method || 'get').toLowerCase();
            if (WRITE_METHODS.has(method)) {
                writeCalls.push({
                    method: method.toUpperCase(),
                    url: config.url || '',
                    headers: config.headers,
                    data: config.data,
                });
                return writeHandler(config);
            }
            return makeOkResponse(config, makeReadResponseData(config.url || ''));
        };

        blockedEvents = 0;
        onBlocked = () => {
            blockedEvents += 1;
        };
        window.addEventListener(OFFLINE_WRITE_BLOCKED_EVENT, onBlocked);
    });

    afterEach(() => {
        window.removeEventListener(OFFLINE_WRITE_BLOCKED_EVENT, onBlocked);
        api.defaults.adapter = ORIGINAL_ADAPTER;
        Reflect.deleteProperty(window.navigator, 'onLine');
        onlineManager.setOnline(true);
        useConnectivityStore.getState().resetForTests();
        window.localStorage.clear();
        resetRestoreEpochDiscovery();
    });

    async function assertOfflineBlockedWithNoReplay(queryClient, invokeWrite, label) {
        const callsBefore = writeCalls.length;
        const eventsBefore = blockedEvents;

        act(() => {
            goOffline();
        });

        let outcome = 'PENDING';
        let caught = null;
        await act(async () => {
            const pending = Promise.resolve()
                .then(() => invokeWrite())
                .then(
                    (value) => {
                        outcome = 'RESOLVED';
                        return value;
                    },
                    (err) => {
                        outcome = 'REJECTED';
                        caught = err;
                    },
                );
            await Promise.race([
                pending,
                new Promise((resolve) => setTimeout(() => {
                    if (outcome === 'PENDING') outcome = 'PAUSED_OR_HUNG';
                    resolve();
                }, 200)),
            ]);
        });

        const outcomeWhileOffline = outcome;
        const pausedWhileOffline = pausedMutationCount(queryClient);
        const eventsOffline = blockedEvents - eventsBefore;
        const writesOffline = writeCalls.length - callsBefore;

        act(() => {
            goOnline();
        });
        await waitForReconnectSettlement();

        const writesAfterReconnect = writeCalls.length - callsBefore;
        const pausedAfterReconnect = pausedMutationCount(queryClient);

        expect(outcomeWhileOffline, `${label}: must reject immediately offline (not pause)`).toBe('REJECTED');
        expect(caught, `${label}: must reject with OFFLINE_WRITE_BLOCKED`).toMatchObject({
            isOfflineWriteBlock: true,
            code: 'OFFLINE_WRITE_BLOCKED',
        });
        expect(eventsOffline, `${label}: must emit dentix:offline-write-blocked`).toBe(1);
        expect(writesOffline, `${label}: must send zero HTTP writes offline`).toBe(0);
        expect(pausedWhileOffline, `${label}: must enqueue zero paused mutations`).toBe(0);
        expect(writesAfterReconnect, `${label}: must send zero auto-writes on reconnect`).toBe(0);
        expect(pausedAfterReconnect, `${label}: still zero paused mutations after reconnect`).toBe(0);
    }

    it('usePatientAccounts.createPayment fails closed offline, sends zero auto-POST on reconnect, and succeeds on explicit online submit', async () => {
        const queryClient = makeRealQueryClient();
        const { result } = renderHook(() => usePatientAccounts(20), {
            wrapper: makeWrapper(queryClient, '/finance/patient-accounts'),
        });

        await assertOfflineBlockedWithNoReplay(
            queryClient,
            () => result.current.createPayment({
                patient_id: 42,
                expected_clinic_file_number: 401,
                amount: 175,
            }),
            'usePatientAccounts.createPayment',
        );
        expect(window.localStorage.getItem('dentix:v2:unresolved-ops')).toBeNull();

        await act(async () => {
            await result.current.createPayment({
                patient_id: 42,
                expected_clinic_file_number: 401,
                amount: 175,
            });
        });

        expect(writeCalls).toHaveLength(1);
        expect(writeCalls[0].method).toBe('POST');
        expect(writeCalls[0].url).toBe('/api/v1/payments');
        expect(getHeader(writeCalls[0].headers, 'X-Client-Contract-Version')).toBe('2');
        expect(getHeader(writeCalls[0].headers, 'X-Tenant-Restore-Epoch')).toBe('0');
        expect(String(getHeader(writeCalls[0].headers, 'Idempotency-Key') || '').length).toBeGreaterThanOrEqual(8);
        expect(window.localStorage.getItem('dentix:v2:unresolved-ops')).toBeNull();
    });

    it('usePatientAccounts.createPayment preserves exact Idempotency-Key across lost response -> offline retry -> reconnect -> explicit replay', async () => {
        const queryClient = makeRealQueryClient();
        const { result } = renderHook(() => usePatientAccounts(20), {
            wrapper: makeWrapper(queryClient, '/finance/patient-accounts'),
        });

        // Attempt 1 online: transport fails after dispatch -> key K0 retained.
        writeHandler = async (config) => {
            throw makeNetworkError(config);
        };
        await act(async () => {
            await expect(
                result.current.createPayment({
                    patient_id: 42,
                    expected_clinic_file_number: 401,
                    amount: 175,
                }),
            ).rejects.toThrow('Network Error');
        });
        expect(writeCalls).toHaveLength(1);
        const key0 = getHeader(writeCalls[0].headers, 'Idempotency-Key');
        expect(key0).toBeTruthy();
        expect(window.localStorage.getItem('dentix:v2:unresolved-ops')).toContain(key0);

        // Attempt 2 offline: blocked immediately, zero extra write, zero paused mutation, K0 retained.
        await assertOfflineBlockedWithNoReplay(
            queryClient,
            () => result.current.createPayment({
                patient_id: 42,
                expected_clinic_file_number: 401,
                amount: 175,
            }),
            'usePatientAccounts.createPayment offline retry',
        );
        expect(writeCalls).toHaveLength(1);
        expect(window.localStorage.getItem('dentix:v2:unresolved-ops')).toContain(key0);

        // Attempt 3 explicit online replay: reuses exact K0 and clears store on 2xx.
        writeHandler = async (config) => makeOkResponse(config, { id: 99 });
        await act(async () => {
            await result.current.createPayment({
                patient_id: 42,
                expected_clinic_file_number: 401,
                amount: 175,
            });
        });

        expect(writeCalls).toHaveLength(2);
        expect(getHeader(writeCalls[1].headers, 'Idempotency-Key')).toBe(key0);
        expect(window.localStorage.getItem('dentix:v2:unresolved-ops')).toBeNull();
    });

    it('usePayments (createPayment, voidPayment) fail closed offline with zero auto-replay on reconnect', async () => {
        const queryClient = makeRealQueryClient();
        const { result } = renderHook(() => usePayments(20), {
            wrapper: makeWrapper(queryClient, '/finance/payments'),
        });

        await assertOfflineBlockedWithNoReplay(
            queryClient,
            () => result.current.createPayment({
                patient_id: 42,
                expected_clinic_file_number: 401,
                amount: 120,
            }),
            'usePayments.createPayment',
        );
        await assertOfflineBlockedWithNoReplay(
            queryClient,
            () => result.current.voidPayment({ id: 77, reason: 'duplicate' }),
            'usePayments.voidPayment',
        );
        expect(window.localStorage.getItem('dentix:v2:unresolved-ops')).toBeNull();
    });

    it('usePatientDetails finance hooks fail closed offline, roll back optimistic payment, and never auto-replay', async () => {
        const queryClient = makeRealQueryClient();
        const initialPayments = [{ id: 1, amount: 50, is_voided: false }];
        queryClient.setQueryData(['patient', '42', 'payments'], initialPayments);
        const wrapper = makeWrapper(queryClient, '/patients/42?tab=billing');

        const createPay = renderHook(() => useCreatePayment(), { wrapper });
        const voidPay = renderHook(() => useVoidPayment(), { wrapper });
        const deletePay = renderHook(() => useDeletePayment(), { wrapper });
        const createDisc = renderHook(() => useCreatePatientGeneralDiscount(), { wrapper });
        const createRefund = renderHook(() => useCreatePatientRefund(), { wrapper });
        const createTransfer = renderHook(() => useCreatePatientCreditTransfer(), { wrapper });
        const voidAdj = renderHook(() => useVoidPatientAccountAdjustment(), { wrapper });

        await assertOfflineBlockedWithNoReplay(
            queryClient,
            () => createPay.result.current.mutateAsync({
                patient_id: 42,
                expected_clinic_file_number: 401,
                amount: 130,
            }),
            'useCreatePayment',
        );
        expect(queryClient.getQueryData(['patient', '42', 'payments'])).toEqual(initialPayments);

        await assertOfflineBlockedWithNoReplay(
            queryClient,
            () => voidPay.result.current.mutateAsync({ paymentId: 1, patientId: 42, reason: 'dup' }),
            'useVoidPayment',
        );
        await assertOfflineBlockedWithNoReplay(
            queryClient,
            () => deletePay.result.current.mutateAsync({ paymentId: 1, patientId: 42 }),
            'useDeletePayment',
        );
        await assertOfflineBlockedWithNoReplay(
            queryClient,
            () => createDisc.result.current.mutateAsync({
                patient_id: 42,
                expected_clinic_file_number: 401,
                amount: 20,
            }),
            'useCreatePatientGeneralDiscount',
        );
        await assertOfflineBlockedWithNoReplay(
            queryClient,
            () => createRefund.result.current.mutateAsync({
                patient_id: 42,
                expected_clinic_file_number: 401,
                amount: 20,
            }),
            'useCreatePatientRefund',
        );
        await assertOfflineBlockedWithNoReplay(
            queryClient,
            () => createTransfer.result.current.mutateAsync({
                source_patient_id: 42,
                source_expected_clinic_file_number: 401,
                destination_patient_id: 43,
                destination_expected_clinic_file_number: 402,
                amount: 15,
            }),
            'useCreatePatientCreditTransfer',
        );
        await assertOfflineBlockedWithNoReplay(
            queryClient,
            () => voidAdj.result.current.mutateAsync({ adjustmentId: 9, patientId: 42, reason: 'fix' }),
            'useVoidPatientAccountAdjustment',
        );
        expect(window.localStorage.getItem('dentix:v2:unresolved-ops')).toBeNull();
    });

    it('useExpenses, usePayroll, useDoctorCompensation, and useDoctorDetails fail closed offline with zero auto-replay', async () => {
        const queryClient = makeRealQueryClient();
        const wrapper = makeWrapper(queryClient, '/finance');

        const expenses = renderHook(() => useExpenses(25), { wrapper });
        const payroll = renderHook(() => usePayroll(), { wrapper });
        const doctorComp = renderHook(() => useDoctorCompensation(), { wrapper });
        const doctorDetails = renderHook(() => useDoctorDetails(7), { wrapper });

        await assertOfflineBlockedWithNoReplay(
            queryClient,
            () => expenses.result.current.createExpense({ item_name: 'Gloves', cost: 50 }),
            'useExpenses.createExpense',
        );
        await assertOfflineBlockedWithNoReplay(
            queryClient,
            () => expenses.result.current.deleteExpense(12),
            'useExpenses.deleteExpense',
        );
        await assertOfflineBlockedWithNoReplay(
            queryClient,
            () => payroll.result.current.recordPayment({ userId: 7, amount: 1000 }),
            'usePayroll.recordPayment',
        );
        await assertOfflineBlockedWithNoReplay(
            queryClient,
            () => payroll.result.current.reversePayment({ paymentId: 88, reason: 'err' }),
            'usePayroll.reversePayment',
        );
        await assertOfflineBlockedWithNoReplay(
            queryClient,
            () => payroll.result.current.updateStaffRules({ userId: 7, salary: 5000 }),
            'usePayroll.updateStaffRules',
        );
        await assertOfflineBlockedWithNoReplay(
            queryClient,
            () => doctorComp.result.current.updateCompensation({
                doctorId: 7,
                data: { commission_percent: 40 },
            }),
            'useDoctorCompensation.updateCompensation',
        );
        await assertOfflineBlockedWithNoReplay(
            queryClient,
            () => doctorDetails.result.current.updateCompensation({ commission_percent: 40 }),
            'useDoctorDetails.updateCompensation',
        );
        expect(window.localStorage.getItem('dentix:v2:unresolved-ops')).toBeNull();
    });

    it('AllocateCreditModal and PatientInstallmentsSection fail closed offline with zero auto-replay on reconnect', async () => {
        const queryClient = makeRealQueryClient();
        const { unmount } = render(
            <MemoryRouter>
                <QueryClientProvider client={queryClient}>
                    <AllocateCreditModal
                        payment={{ id: 8, receipt_number: 8 }}
                        patientId={42}
                        fileNumber={401}
                        history={[{ id: 101, procedure: 'Crown', date: '2026-12-01' }]}
                        timeZone="Africa/Cairo"
                        onClose={vi.fn()}
                    />
                </QueryClientProvider>
            </MemoryRouter>,
        );

        await waitFor(() => expect(screen.getByRole('combobox')).toBeInTheDocument());
        fireEvent.change(screen.getByRole('combobox'), { target: { value: '101' } });
        fireEvent.change(screen.getByRole('spinbutton'), { target: { value: '100' } });

        act(() => {
            goOffline();
        });
        const eventsBeforeAlloc = blockedEvents;
        fireEvent.submit(screen.getByRole('spinbutton').closest('form'));

        await waitFor(() => expect(blockedEvents).toBe(eventsBeforeAlloc + 1));
        expect(writeCalls).toHaveLength(0);
        expect(pausedMutationCount(queryClient)).toBe(0);

        act(() => {
            goOnline();
        });
        await waitForReconnectSettlement();
        expect(writeCalls).toHaveLength(0);
        unmount();

        // PatientInstallmentsSection: create, collect, and cancel plan while offline
        const instClient = makeRealQueryClient();
        render(
            <MemoryRouter>
                <QueryClientProvider client={instClient}>
                    <PatientInstallmentsSection patientId={42} defaultTotal={300} />
                </QueryClientProvider>
            </MemoryRouter>,
        );
        await waitFor(() => expect(screen.getByTestId('btn-collect-item-551')).toBeInTheDocument());

        act(() => {
            goOffline();
        });
        const eventsBeforeCollect = blockedEvents;
        fireEvent.click(screen.getByTestId('btn-collect-item-551'));
        fireEvent.submit(screen.getByRole('spinbutton').closest('form'));
        await waitFor(() => expect(blockedEvents).toBe(eventsBeforeCollect + 1));
        expect(writeCalls).toHaveLength(0);
        expect(pausedMutationCount(instClient)).toBe(0);

        act(() => {
            goOnline();
        });
        await waitForReconnectSettlement();
        expect(writeCalls).toHaveLength(0);
    });

    it('never auto-retries online failed financial mutations (retry regression guard)', async () => {
        const queryClient = makeRealQueryClient();
        const wrapper = makeWrapper(queryClient, '/finance/patient-accounts');
        const accounts = renderHook(() => usePatientAccounts(20), { wrapper });
        const payments = renderHook(() => usePayments(20), { wrapper });
        const createPay = renderHook(() => useCreatePayment(), { wrapper });

        // Network error -> exactly 1 call each
        writeHandler = async (config) => {
            throw makeNetworkError(config);
        };
        await act(async () => {
            await expect(
                accounts.result.current.createPayment({
                    patient_id: 1,
                    expected_clinic_file_number: 101,
                    amount: 10,
                }),
            ).rejects.toThrow();
        });
        expect(writeCalls).toHaveLength(1);

        // HTTP 500 -> exactly 1 call each
        writeHandler = async (config) => {
            const err = new Error('Internal Server Error');
            err.isAxiosError = true;
            err.config = config;
            err.response = { status: 500, data: { detail: 'boom' } };
            throw err;
        };
        await act(async () => {
            await expect(
                payments.result.current.createPayment({
                    patient_id: 2,
                    expected_clinic_file_number: 102,
                    amount: 20,
                }),
            ).rejects.toThrow();
            await expect(
                createPay.result.current.mutateAsync({
                    patient_id: 3,
                    expected_clinic_file_number: 103,
                    amount: 30,
                }),
            ).rejects.toThrow();
        });
        expect(writeCalls).toHaveLength(3);
    });
});
