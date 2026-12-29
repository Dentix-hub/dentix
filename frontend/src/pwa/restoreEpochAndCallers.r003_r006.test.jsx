import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor, renderHook, act } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import {
    acknowledgeFencedOperation,
    beginUnresolvedOperation,
    FencedOperationError,
    listFencedOperations,
    listUnresolvedOperations,
    OperationRecoveryConflictError,
    reconcileRestoreEpoch,
    RecoveryStorageError,
} from '@/pwa/operationRecoveryStore';
import {
    discoverAuthoritativeRestoreEpoch,
    resetRestoreEpochDiscovery,
    RestoreEpochUnavailableError,
} from '@/pwa/restoreEpoch';
import {
    CONNECTION_STATES,
    useConnectivityStore,
} from '@/pwa/connectivity/connectivityStore';
import {
    attachFinancialOpOptions,
    createExpense,
    createPatientCreditTransfer,
    createPatientGeneralDiscount,
    createPatientRefund,
    createPayment,
    executeFinancialOperation,
    voidPayment,
} from '@/api/billing';
import { createInstallmentPlan, collectInstallmentPayment } from '@/api/installments';
import { recordSalaryPayment, reverseSalaryPayment } from '@/api/financials';
import { createLabPayment } from '@/api/labs';
import { api } from '@/api/apiClient';
import { useAuthStore } from '@/store/auth.store';
import { useTenantStore } from '@/store/tenant.store';
import { resolveExpectedClinicFileNumber } from '@/utils/patientIdentity';
import { formatApiError } from '@/utils/formatApiError';
import FinancialReconciliationBanner from '@/shared/ui/FinancialReconciliationBanner';
import RecordPaymentModal from '@/features/finance/payments/components/RecordPaymentModal';
import PatientAccountAdjustmentModal from '@/features/patients/modals/PatientAccountAdjustmentModal';
import { usePatientRecordActions } from '@/features/patients/hooks/usePatientRecordActions';
import * as patientsApi from '@/api/patients';

vi.mock('@/api/apiClient', () => ({
    api: {
        get: vi.fn(),
        post: vi.fn(),
        put: vi.fn(),
        delete: vi.fn(),
    },
}));

vi.mock('@/api/patients', async (importOriginal) => {
    const actual = await importOriginal();
    return {
        ...actual,
        getPatients: vi.fn(),
        searchPatients: vi.fn(),
    };
});

vi.mock('@/api', async (importOriginal) => {
    const actual = await importOriginal();
    return {
        ...actual,
        getDoctors: vi.fn().mockResolvedValue({ data: { doctors: [] } }),
        getPatients: vi.fn().mockResolvedValue({ data: [] }),
    };
});

function setSessionIdentity({ userId = 10, tenantId = 1, role = 'admin', restoreEpoch = null } = {}) {
    useAuthStore.setState({
        user: userId !== null ? { id: userId, tenant_id: tenantId, role } : null,
        isAuthenticated: userId !== null,
        isAuthLoading: false,
    });
    useTenantStore.setState({
        tenant: tenantId !== null ? { id: tenantId, name: 'Clinic Synth', plan: 'business' } : null,
        entitlements: null,
        restoreEpoch,
        restoreEpochTenantId: restoreEpoch !== null && tenantId !== null ? String(tenantId) : null,
        features: {},
    });
}

function makeQueryClient() {
    return new QueryClient({
        defaultOptions: { queries: { retry: false } },
    });
}

describe('R-003 / R-006 authoritative restore_epoch, fencing, and caller invariants', () => {
    beforeEach(() => {
        window.localStorage.clear();
        vi.clearAllMocks();
        resetRestoreEpochDiscovery();
        setSessionIdentity({ userId: 10, tenantId: 1, restoreEpoch: null });
    });

    describe('authoritative restore_epoch discovery (never guesses 0)', () => {
        it('accepts authoritative integer 0 from /api/auth/session and sends X-Tenant-Restore-Epoch: 0', async () => {
            api.get.mockResolvedValueOnce({ data: { data: { id: 10, tenant_id: 1, restore_epoch: 0 } } });
            const requestFn = vi.fn().mockResolvedValueOnce({ data: { id: 1 } });

            await executeFinancialOperation({
                operation: 'payment.create',
                targetId: 42,
                requestFn,
            });

            expect(api.get).toHaveBeenCalledWith('/api/auth/session', expect.any(Object));
            expect(requestFn).toHaveBeenCalledTimes(1);
            const headers = requestFn.mock.calls[0][0];
            expect(headers['X-Client-Contract-Version']).toBe('2');
            expect(headers['X-Tenant-Restore-Epoch']).toBe('0');
            expect(headers['Idempotency-Key']).toBeTruthy();
        });

        it('fails fast with RestoreEpochUnavailableError and never calls requestFn when discovery fails or omits epoch', async () => {
            // Case 1: network error
            api.get.mockRejectedValueOnce(new Error('Network down'));
            const req1 = vi.fn();
            await expect(executeFinancialOperation({ operation: 'payment.create', targetId: 1, requestFn: req1 }))
                .rejects.toBeInstanceOf(RestoreEpochUnavailableError);
            expect(req1).not.toHaveBeenCalled();

            // Case 2: session omits epoch and /settings/tenant returns 403
            api.get.mockImplementation(async (url) => {
                if (url === '/api/auth/session') return { data: { data: { id: 10, tenant_id: 1 } } };
                if (url === '/api/v1/settings/tenant') {
                    const err = new Error('Forbidden');
                    err.response = { status: 403 };
                    throw err;
                }
                throw new Error(`unexpected ${url}`);
            });
            const req2 = vi.fn();
            await expect(executeFinancialOperation({ operation: 'payment.create', targetId: 1, requestFn: req2 }))
                .rejects.toBeInstanceOf(RestoreEpochUnavailableError);
            expect(req2).not.toHaveBeenCalled();

            // Case 3: invalid epoch string or negative integer
            api.get.mockResolvedValue({ data: { data: { id: 10, tenant_id: 1, restore_epoch: '0' } } });
            const req3 = vi.fn();
            await expect(executeFinancialOperation({ operation: 'payment.create', targetId: 1, requestFn: req3 }))
                .rejects.toBeInstanceOf(RestoreEpochUnavailableError);
            expect(req3).not.toHaveBeenCalled();

            // Case 4: explicit null/invalid restoreEpoch argument never defaults to 0
            const req4 = vi.fn();
            await expect(executeFinancialOperation({ operation: 'payment.create', targetId: 1, restoreEpoch: null, requestFn: req4 }))
                .rejects.toBeInstanceOf(RestoreEpochUnavailableError);
            expect(req4).not.toHaveBeenCalled();
        });

        it('falls back to /api/v1/settings/tenant only when /api/auth/session omits restore_epoch', async () => {
            api.get.mockImplementation(async (url) => {
                if (url === '/api/auth/session') return { data: { data: { id: 10, tenant_id: 1 } } };
                if (url === '/api/v1/settings/tenant') return { data: { data: { id: 1, restore_epoch: 5 } } };
                throw new Error(`unexpected ${url}`);
            });
            const epoch = await discoverAuthoritativeRestoreEpoch();
            expect(epoch).toBe(5);
            expect(useTenantStore.getState().restoreEpoch).toBe(5);
        });

        it('discards discovery response if the authenticated account changes mid-flight', async () => {
            let resolveReq;
            api.get.mockReturnValueOnce(new Promise((res) => { resolveReq = res; }));

            const pending = discoverAuthoritativeRestoreEpoch({ forceRefresh: true });
            // Switch user/tenant while discovery is still in flight
            setSessionIdentity({ userId: 99, tenantId: 2, restoreEpoch: null });
            resolveReq({ data: { data: { id: 10, tenant_id: 1, restore_epoch: 7 } } });

            await expect(pending).rejects.toBeInstanceOf(RestoreEpochUnavailableError);
            expect(useTenantStore.getState().restoreEpoch).toBeNull();
        });
    });

    describe('all financial API helpers route through v2 executeFinancialOperation', () => {
        it('sends v2 headers, Idempotency-Key, and authoritative epoch across billing, installments, payroll, and labs', async () => {
            setSessionIdentity({ userId: 10, tenantId: 1, restoreEpoch: 2 });
            api.post.mockResolvedValue({ data: { ok: true } });

            await createPayment({ patient_id: 1, expected_clinic_file_number: 101, amount: 50 });
            await voidPayment(11, 'dup');
            await createExpense({ item_name: 'Paper', cost: 20 });
            await createPatientGeneralDiscount({ patient_id: 1, expected_clinic_file_number: 101, amount: 10 });
            await createPatientRefund({ patient_id: 1, expected_clinic_file_number: 101, amount: 10 });
            await createPatientCreditTransfer({
                source_patient_id: 1,
                source_expected_clinic_file_number: 101,
                destination_patient_id: 2,
                destination_expected_clinic_file_number: 102,
                amount: 10,
            });
            await createInstallmentPlan({ patient_id: 1, total_amount: 100 });
            await collectInstallmentPayment(5, { amount: 25 });
            await recordSalaryPayment(20, '2026-12', 500);
            await reverseSalaryPayment(77, 'correction');
            await createLabPayment(33, { amount: 120 });

            expect(api.post).toHaveBeenCalledTimes(11);
            for (const call of api.post.mock.calls) {
                const config = call[2];
                expect(config?.headers?.['X-Client-Contract-Version']).toBe('2');
                expect(config?.headers?.['X-Tenant-Restore-Epoch']).toBe('2');
                expect(String(config?.headers?.['Idempotency-Key'] || '').length).toBeGreaterThanOrEqual(8);
            }
        });
    });

    describe('epoch transitions, fencing, 409 refresh, legacy unknown-epoch, and isolation', () => {
        it('preserves unresolved epoch=0 ops as fenced across restore, refreshes epoch on 409 without auto-retry, and requires confirmation for new op', async () => {
            setSessionIdentity({ userId: 10, tenantId: 1, restoreEpoch: 0 });
            const err409 = new Error('Conflict');
            err409.response = { status: 409, data: { detail: { code: 'restore_epoch_mismatch' } } };

            // Server actually jumped to epoch 3 (proves we never guess epoch + 1).
            api.get.mockResolvedValueOnce({ data: { data: { id: 10, tenant_id: 1, restore_epoch: 3 } } });
            const requestFn = vi.fn().mockRejectedValueOnce(err409);

            await expect(
                executeFinancialOperation({
                    operation: 'payment.create',
                    targetId: 55,
                    requestFn,
                }),
            ).rejects.toThrow('Conflict');

            // NEVER auto-retries!
            expect(requestFn).toHaveBeenCalledTimes(1);
            const oldKey = requestFn.mock.calls[0][0]['Idempotency-Key'];
            expect(useTenantStore.getState().restoreEpoch).toBe(3);

            // Entry preserved as fenced with original key & epoch 0.
            expect(listUnresolvedOperations()).toHaveLength(0);
            const fenced = listFencedOperations({ operation: 'payment.create', targetId: 55 });
            expect(fenced).toHaveLength(1);
            expect(fenced[0].idempotencyKey).toBe(oldKey);
            expect(fenced[0].restoreEpoch).toBe(0);
            expect(fenced[0].fencedByEpoch).toBe(3);
            expect(fenced[0].fencedReason).toBe('restore_epoch_mismatch');

            // Re-submitting without explicit confirmation MUST throw FencedOperationError.
            const blockedReq = vi.fn();
            await expect(
                executeFinancialOperation({
                    operation: 'payment.create',
                    targetId: 55,
                    requestFn: blockedReq,
                }),
            ).rejects.toBeInstanceOf(FencedOperationError);
            expect(blockedReq).not.toHaveBeenCalled();

            // Explicit confirmation mints a NEW key under epoch=3 while leaving old fenced entry intact.
            const newReq = vi.fn().mockResolvedValueOnce({ data: { id: 900 } });
            await executeFinancialOperation({
                operation: 'payment.create',
                targetId: 55,
                confirmNewAfterFenced: true,
                requestFn: newReq,
            });
            const newHeaders = newReq.mock.calls[0][0];
            expect(newHeaders['X-Tenant-Restore-Epoch']).toBe('3');
            expect(newHeaders['Idempotency-Key']).not.toBe(oldKey);

            // Old fenced entry STILL present until manually acknowledged.
            const stillFenced = listFencedOperations({ operation: 'payment.create', targetId: 55 });
            expect(stillFenced).toHaveLength(1);
            expect(stillFenced[0].idempotencyKey).toBe(oldKey);

            acknowledgeFencedOperation(stillFenced[0].entryKey);
            expect(listFencedOperations()).toHaveLength(0);
        });

        it('preserves 409 financial_intent_in_progress as active unresolved for exact-key retry', async () => {
            setSessionIdentity({ userId: 10, tenantId: 1, restoreEpoch: 0 });
            const errInProgress = new Error('In progress');
            errInProgress.response = { status: 409, data: { detail: { code: 'financial_intent_in_progress' } } };
            const keys = [];

            await expect(
                executeFinancialOperation({
                    operation: 'payment.create',
                    targetId: 88,
                    requestFn: async (headers) => {
                        keys.push(headers['Idempotency-Key']);
                        throw errInProgress;
                    },
                }),
            ).rejects.toThrow('In progress');

            expect(listUnresolvedOperations()).toHaveLength(1);
            await executeFinancialOperation({
                operation: 'payment.create',
                targetId: 88,
                requestFn: async (headers) => {
                    keys.push(headers['Idempotency-Key']);
                    return { data: { id: 1 } };
                },
            });
            expect(keys[0]).toBe(keys[1]);
            expect(listUnresolvedOperations()).toHaveLength(0);
        });

        it('preserves legacy unknown-epoch localStorage entries as fenced with restoreEpoch=null (never coerces to 0)', () => {
            setSessionIdentity({ userId: 10, tenantId: 1, restoreEpoch: 1 });
            const legacyKey = crypto.randomUUID();
            window.localStorage.setItem('dentix:v2:unresolved-ops', JSON.stringify({
                'legacy-op': {
                    operationId: 'legacy-op',
                    idempotencyKey: legacyKey,
                    operation: 'payment.create',
                    targetId: '77',
                    tenantId: '1',
                    userId: '10',
                    // restoreEpoch intentionally missing
                },
            }));

            const fenced = listFencedOperations();
            expect(fenced).toHaveLength(1);
            expect(fenced[0].idempotencyKey).toBe(legacyKey);
            expect(fenced[0].restoreEpoch).toBeNull();
            expect(fenced[0].fencedReason).toBe('unknown_restore_epoch');
        });

        it('isolates unresolved and fenced operations strictly by (tenantId, userId)', () => {
            setSessionIdentity({ userId: 10, tenantId: 1, restoreEpoch: 0 });
            const op1 = beginUnresolvedOperation({
                operation: 'payment.create',
                targetId: 1,
                restoreEpoch: 0,
            });

            // Different user in same tenant cannot see or reuse op1.
            setSessionIdentity({ userId: 11, tenantId: 1, restoreEpoch: 0 });
            expect(listUnresolvedOperations()).toHaveLength(0);
            const op2 = beginUnresolvedOperation({
                operation: 'payment.create',
                targetId: 1,
                restoreEpoch: 0,
            });
            expect(op2.idempotencyKey).not.toBe(op1.idempotencyKey);

            // Different tenant cannot see op1 or op2.
            setSessionIdentity({ userId: 10, tenantId: 2, restoreEpoch: 0 });
            expect(listUnresolvedOperations()).toHaveLength(0);
            expect(listFencedOperations()).toHaveLength(0);

            // Returning to original user/tenant restores op1 intact.
            setSessionIdentity({ userId: 10, tenantId: 1, restoreEpoch: 0 });
            const orig = listUnresolvedOperations();
            expect(orig).toHaveLength(1);
            expect(orig[0].idempotencyKey).toBe(op1.idempotencyKey);
        });
    });

    describe('strict patient identity & reconciliation UI components', () => {
        it('resolveExpectedClinicFileNumber distinguishes assigned, explicit null, and missing/legacy-only', () => {
            expect(resolveExpectedClinicFileNumber({ id: 9, clinic_file_number: 200 })).toBe(200);
            expect(resolveExpectedClinicFileNumber({ id: 9, clinic_file_number: null, file_number: 999 })).toBe('unassigned');
            expect(resolveExpectedClinicFileNumber({ id: 9, clinic_file_number: '' })).toBe('unassigned');
            expect(resolveExpectedClinicFileNumber({ id: 9, file_number: 200 })).toBeUndefined();
            expect(resolveExpectedClinicFileNumber({ id: 9 })).toBeUndefined();
            expect(resolveExpectedClinicFileNumber(null)).toBeUndefined();
        });

        it('usePatientRecordActions.handleSavePayment blocks unloaded identity and sends unassigned for null clinic_file_number', async () => {
            const createPaymentMutate = vi.fn().mockResolvedValue({ data: { id: 1 } });
            const setIsPaymentModalOpen = vi.fn();

            const unloaded = renderHook(() => usePatientRecordActions({
                id: 5,
                patient: { id: 5, file_number: 555 },
                navigate: vi.fn(),
                t: (_k, d) => d || _k,
                refetchPatient: vi.fn(),
                refetchAttachments: vi.fn(),
                refetchHistory: vi.fn(),
                refetchWorkspace: vi.fn(),
                createPaymentMutate,
                deletePaymentMutate: vi.fn(),
                setIsEditPatientOpen: vi.fn(),
                setIsPaymentModalOpen,
                setIsTreatmentSheetOpen: vi.fn(),
                setIsRxModalOpen: vi.fn(),
                setEditingTreatmentId: vi.fn(),
                setNewTreatment: vi.fn(),
                getInitialTreatment: vi.fn(),
            }));

            await expect(unloaded.result.current.handleSavePayment({ amount: 50 })).rejects.toThrow();
            expect(createPaymentMutate).not.toHaveBeenCalled();

            const unassigned = renderHook(() => usePatientRecordActions({
                id: 5,
                patient: { id: 5, clinic_file_number: null, file_number: 555 },
                navigate: vi.fn(),
                t: (_k, d) => d || _k,
                refetchPatient: vi.fn(),
                refetchAttachments: vi.fn(),
                refetchHistory: vi.fn(),
                refetchWorkspace: vi.fn(),
                createPaymentMutate,
                deletePaymentMutate: vi.fn(),
                setIsEditPatientOpen: vi.fn(),
                setIsPaymentModalOpen,
                setIsTreatmentSheetOpen: vi.fn(),
                setIsRxModalOpen: vi.fn(),
                setEditingTreatmentId: vi.fn(),
                setNewTreatment: vi.fn(),
                getInitialTreatment: vi.fn(),
            }));

            await act(async () => {
                await unassigned.result.current.handleSavePayment({ amount: 50 });
            });
            expect(createPaymentMutate).toHaveBeenCalledWith(expect.objectContaining({
                patient_id: 5,
                expected_clinic_file_number: 'unassigned',
                amount: 50,
            }));
        });

        it('RecordPaymentModal blocks legacy file_number-only identity and requires explicit checkbox for fenced ops', async () => {
            patientsApi.getPatients.mockResolvedValue({
                data: { data: [{ id: 1, name: 'Legacy Only', file_number: 111 }] },
            });
            const onSubmit = vi.fn().mockResolvedValue(true);

            const { unmount } = render(
                <QueryClientProvider client={makeQueryClient()}>
                    <RecordPaymentModal isOpen initialPatientId={1} onClose={vi.fn()} onSubmit={onSubmit} />
                </QueryClientProvider>,
            );
            await waitFor(() => expect(screen.getByRole('combobox').value).toBe('Legacy Only'));
            fireEvent.change(screen.getByPlaceholderText('0.00'), { target: { value: '100' } });
            fireEvent.click(screen.getByText('تسجيل السند'));
            await waitFor(() => expect(screen.getByRole('alert')).toBeInTheDocument());
            expect(onSubmit).not.toHaveBeenCalled();
            unmount();

            // Fenced op notice + explicit confirmation required
            setSessionIdentity({ userId: 10, tenantId: 1, restoreEpoch: 0 });
            beginUnresolvedOperation({ operation: 'payment.create', targetId: 2, restoreEpoch: 0 });
            useTenantStore.getState().setRestoreEpoch(1, 1, 10);

            patientsApi.getPatients.mockResolvedValue({
                data: { data: [{ id: 2, name: 'Valid Patient', clinic_file_number: 202 }] },
            });
            render(
                <QueryClientProvider client={makeQueryClient()}>
                    <RecordPaymentModal isOpen initialPatientId={2} onClose={vi.fn()} onSubmit={onSubmit} />
                </QueryClientProvider>,
            );
            await waitFor(() => expect(screen.getByTestId('fenced-operation-notice')).toBeInTheDocument());
            const submitBtn = screen.getByRole('button', { name: 'تسجيل السند' });
            expect(submitBtn).toBeDisabled();
            fireEvent.click(screen.getByTestId('fenced-op-confirm-checkbox'));
            expect(submitBtn).toBeEnabled();
        });

        it('FinancialReconciliationBanner renders non-PHI details and removes entry only on acknowledge', () => {
            setSessionIdentity({ userId: 10, tenantId: 1, restoreEpoch: 0 });
            const ref = beginUnresolvedOperation({
                operation: 'payment.create',
                targetId: 99,
                restoreEpoch: 0,
                patient_name: 'SHOULD_NOT_APPEAR',
                phone: '01099999999',
            });
            useTenantStore.getState().setRestoreEpoch(1, 1, 10);

            render(<FinancialReconciliationBanner />);
            const banner = screen.getByTestId('fenced-operations-banner');
            expect(banner).toBeInTheDocument();
            expect(banner.textContent).not.toContain('SHOULD_NOT_APPEAR');
            expect(banner.textContent).not.toContain('01099999999');
            expect(banner.textContent).toContain('epoch 0 → 1');

            fireEvent.click(screen.getByTestId(`acknowledge-fenced-op-${ref.operationId}`));
            expect(screen.queryByTestId('fenced-operations-banner')).not.toBeInTheDocument();
            expect(listFencedOperations()).toHaveLength(0);
        });

        it('PatientAccountAdjustmentModal blocks unloaded source identity cleanly', () => {
            render(
                <QueryClientProvider client={makeQueryClient()}>
                    <PatientAccountAdjustmentModal
                        isOpen
                        mode="general_discount"
                        patientId={5}
                        patient={null}
                        summary={{ net_invoiced: 500, net_paid: 500 }}
                        onClose={vi.fn()}
                    />
                </QueryClientProvider>,
            );
            fireEvent.change(screen.getByRole('spinbutton'), { target: { value: '50' } });
            fireEvent.click(screen.getByRole('button', { name: /Save|حفظ/i }));
            expect(api.post).not.toHaveBeenCalled();
        });

        it('attachFinancialOpOptions attaches non-enumerable options and formatApiError formats epoch/fenced errors', () => {
            const payload = { amount: 10 };
            attachFinancialOpOptions(payload, { confirmNewAfterFenced: true });
            expect(JSON.stringify(payload)).toBe('{"amount":10}');
            expect(Object.keys(payload)).toEqual(['amount']);

            expect(formatApiError(new RestoreEpochUnavailableError())).toMatch(/restore epoch|نسخة بيانات العيادة/i);
            expect(formatApiError(new FencedOperationError())).toMatch(/fenced|موقوفة/i);
        });
    });

    describe('Pass 2 recovery invariants: stable logical identity, conflict preservation, and fail-closed storage', () => {
        it.each([null, 'order-a'])(
            'preserves identical Idempotency-Key on post-restore lost-response retry (operationId=%s), after acknowledge, and mints fresh key only after completion',
            async (explicitOpId) => {
                const scope = { tenantId: 1, userId: 10 };
                setSessionIdentity({ userId: 10, tenantId: 1, restoreEpoch: 0 });

                const old = beginUnresolvedOperation({
                    scope,
                    operation: 'payment.create',
                    targetId: 3,
                    operationId: explicitOpId,
                    restoreEpoch: 0,
                });
                reconcileRestoreEpoch(1, { scope });
                setSessionIdentity({ userId: 10, tenantId: 1, restoreEpoch: 1 });

                // First confirmed epoch=1 attempt loses response
                const seenKeys = [];
                await expect(
                    executeFinancialOperation({
                        operation: 'payment.create',
                        targetId: 3,
                        operationId: explicitOpId,
                        restoreEpoch: 1,
                        confirmNewAfterFenced: true,
                        requestFn: async (headers) => {
                            seenKeys.push(headers['Idempotency-Key']);
                            throw new Error('lost response');
                        },
                    }),
                ).rejects.toThrow('lost response');

                expect(seenKeys[0]).not.toBe(old.idempotencyKey);
                expect(listUnresolvedOperations({ scope })).toHaveLength(1);
                expect(listFencedOperations({ scope })).toHaveLength(1);

                // Retry while old fence still exists (even with confirmNewAfterFenced: true)
                const retry1 = beginUnresolvedOperation({
                    scope,
                    operation: 'payment.create',
                    targetId: 3,
                    operationId: explicitOpId,
                    restoreEpoch: 1,
                    confirmNewAfterFenced: true,
                });
                expect(retry1.idempotencyKey).toBe(seenKeys[0]);
                expect(listUnresolvedOperations({ scope })).toHaveLength(1);
                expect(listFencedOperations({ scope })).toHaveLength(1);

                // Acknowledge old fence: pending epoch=1 entry must remain untouched
                const oldFenced = listFencedOperations({ scope })[0];
                expect(oldFenced.idempotencyKey).toBe(old.idempotencyKey);
                expect(oldFenced.restoreEpoch).toBe(0);
                expect(oldFenced.fencedByEpoch).toBe(1);
                acknowledgeFencedOperation(oldFenced.entryKey, { scope });
                expect(listFencedOperations({ scope })).toHaveLength(0);
                expect(listUnresolvedOperations({ scope })).toHaveLength(1);

                // Retry after acknowledge completes with the EXACT same epoch=1 key
                await executeFinancialOperation({
                    operation: 'payment.create',
                    targetId: 3,
                    operationId: explicitOpId,
                    restoreEpoch: 1,
                    requestFn: async (headers) => {
                        seenKeys.push(headers['Idempotency-Key']);
                        return { data: { id: 501 } };
                    },
                });
                expect(seenKeys[1]).toBe(seenKeys[0]);
                expect(listUnresolvedOperations({ scope })).toHaveLength(0);

                // Intentional subsequent new payment mints a distinct fresh key
                await executeFinancialOperation({
                    operation: 'payment.create',
                    targetId: 3,
                    operationId: explicitOpId,
                    restoreEpoch: 1,
                    requestFn: async (headers) => {
                        seenKeys.push(headers['Idempotency-Key']);
                        return { data: { id: 502 } };
                    },
                });
                expect(seenKeys[2]).not.toBe(seenKeys[0]);
                expect(seenKeys[2]).not.toBe(old.idempotencyKey);
            },
        );

        it('does not match distinct explicit operationIds by target alone', () => {
            const scope = { tenantId: 1, userId: 10 };
            setSessionIdentity({ userId: 10, tenantId: 1, restoreEpoch: 0 });

            const orderA = beginUnresolvedOperation({
                scope,
                operation: 'payment.create',
                targetId: 3,
                operationId: 'order-a',
                restoreEpoch: 0,
            });
            reconcileRestoreEpoch(1, { scope });

            // Different explicit opId for same (operation, targetId) is NOT blocked by order-a's fence
            const orderB = beginUnresolvedOperation({
                scope,
                operation: 'payment.create',
                targetId: 3,
                operationId: 'order-b',
                restoreEpoch: 1,
            });
            expect(orderB.idempotencyKey).not.toBe(orderA.idempotencyKey);
            expect(listFencedOperations({ scope })).toHaveLength(1);
            expect(listUnresolvedOperations({ scope })).toHaveLength(1);
        });

        it('rejects reusing a fenced/prior-epoch idempotencyKey even when supplied explicitly', () => {
            const scope = { tenantId: 1, userId: 10 };
            setSessionIdentity({ userId: 10, tenantId: 1, restoreEpoch: 0 });

            const old = beginUnresolvedOperation({
                scope,
                operation: 'payment.create',
                targetId: 7,
                restoreEpoch: 0,
            });
            reconcileRestoreEpoch(1, { scope });

            expect(() => beginUnresolvedOperation({
                scope,
                operation: 'payment.create',
                targetId: 7,
                restoreEpoch: 1,
                confirmNewAfterFenced: true,
                idempotencyKey: old.idempotencyKey,
            })).toThrow(OperationRecoveryConflictError);

            // Old frozen record remains completely immutable
            const fenced = listFencedOperations({ scope });
            expect(fenced).toHaveLength(1);
            expect(fenced[0].idempotencyKey).toBe(old.idempotencyKey);
            expect(fenced[0].restoreEpoch).toBe(0);
            expect(fenced[0].fencedByEpoch).toBe(1);
        });

        it('preserves existing unresolved ref on same-epoch key conflict or target mismatch without wiping it', () => {
            const scope = { tenantId: 1, userId: 10 };
            setSessionIdentity({ userId: 10, tenantId: 1, restoreEpoch: 1 });

            const existing = beginUnresolvedOperation({
                scope,
                operation: 'payment.create',
                targetId: 12,
                operationId: 'explicit-op-12',
                restoreEpoch: 1,
            });

            expect(() => beginUnresolvedOperation({
                scope,
                operation: 'payment.create',
                targetId: 12,
                operationId: 'explicit-op-12',
                idempotencyKey: 'different-explicit-key',
                restoreEpoch: 1,
            })).toThrow(OperationRecoveryConflictError);

            expect(() => beginUnresolvedOperation({
                scope,
                operation: 'payment.create',
                targetId: 99,
                operationId: 'explicit-op-12',
                restoreEpoch: 1,
            })).toThrow(OperationRecoveryConflictError);

            const stillPending = listUnresolvedOperations({ scope });
            expect(stillPending).toHaveLength(1);
            expect(stillPending[0].idempotencyKey).toBe(existing.idempotencyKey);
            expect(stillPending[0].targetId).toBe('12');
        });

        it('fences unresolved ref on 409 financial_intent_payload_conflict instead of deleting it', async () => {
            setSessionIdentity({ userId: 10, tenantId: 1, restoreEpoch: 1 });
            const errConflict = new Error('Payload conflict');
            errConflict.response = {
                status: 409,
                data: { detail: { code: 'financial_intent_payload_conflict' } },
            };

            let sentKey = null;
            await expect(
                executeFinancialOperation({
                    operation: 'payment.create',
                    targetId: 64,
                    requestFn: async (headers) => {
                        sentKey = headers['Idempotency-Key'];
                        throw errConflict;
                    },
                }),
            ).rejects.toThrow('Payload conflict');

            expect(listUnresolvedOperations()).toHaveLength(0);
            const fenced = listFencedOperations({ operation: 'payment.create', targetId: 64 });
            expect(fenced).toHaveLength(1);
            expect(fenced[0].idempotencyKey).toBe(sentKey);
            expect(fenced[0].fencedReason).toBe('payload_conflict');
            expect(formatApiError(errConflict)).toMatch(/payload|تعارض|reconciliation|المراجعة/i);
        });

        it('shares exact Idempotency-Key across concurrent same-epoch calls', async () => {
            setSessionIdentity({ userId: 10, tenantId: 1, restoreEpoch: 1 });
            const seen = [];
            let release;
            const gate = new Promise((res) => { release = res; });

            const p1 = executeFinancialOperation({
                operation: 'payment.create',
                targetId: 45,
                requestFn: async (headers) => {
                    seen.push(headers['Idempotency-Key']);
                    await gate;
                    return { data: { id: 1 } };
                },
            });
            const p2 = executeFinancialOperation({
                operation: 'payment.create',
                targetId: 45,
                requestFn: async (headers) => {
                    seen.push(headers['Idempotency-Key']);
                    await gate;
                    return { data: { id: 1 } };
                },
            });
            release();
            await Promise.all([p1, p2]);
            expect(seen).toHaveLength(2);
            expect(seen[0]).toBe(seen[1]);
        });

        it('aborts pre-dispatch and resolves/fences under initiating user scope when account changes mid-flight without polluting new user', async () => {
            // Case 1: Account changes while awaiting restore epoch discovery -> aborts BEFORE requestFn runs.
            setSessionIdentity({ userId: 10, tenantId: 1, restoreEpoch: 0 });
            const abortedReq = vi.fn();
            const preDispatchPromise = executeFinancialOperation({
                operation: 'payment.create',
                targetId: 32,
                requestFn: abortedReq,
            });
            setSessionIdentity({ userId: 20, tenantId: 2, restoreEpoch: 5 });
            await expect(preDispatchPromise).rejects.toBeInstanceOf(RestoreEpochUnavailableError);
            expect(abortedReq).not.toHaveBeenCalled();
            expect(listUnresolvedOperations()).toHaveLength(0);
            expect(listFencedOperations()).toHaveLength(0);

            // Case 2: Account changes while requestFn is actually in flight -> fences strictly under User A.
            setSessionIdentity({ userId: 10, tenantId: 1, restoreEpoch: 0 });
            let markStarted;
            const started = new Promise((res) => { markStarted = res; });
            let rejectReq;
            const reqPromise = new Promise((_res, rej) => { rejectReq = rej; });

            const err409 = new Error('Mismatch');
            err409.response = { status: 409, data: { detail: { code: 'restore_epoch_mismatch' } } };

            const opPromise = executeFinancialOperation({
                operation: 'payment.create',
                targetId: 33,
                requestFn: () => {
                    markStarted();
                    return reqPromise;
                },
            });

            await started;
            // Switch to User B (Tenant 2) mid-flight while requestFn is pending
            setSessionIdentity({ userId: 20, tenantId: 2, restoreEpoch: 5 });
            api.get.mockResolvedValue({ data: { data: { id: 20, tenant_id: 2, restore_epoch: 5 } } });
            rejectReq(err409);

            await expect(opPromise).rejects.toThrow('Mismatch');

            // User B sees ZERO fenced entries and epoch remains untouched
            expect(listFencedOperations()).toHaveLength(0);
            expect(useTenantStore.getState().restoreEpoch).toBe(5);
            // Discovery was NOT called to overwrite Tenant 2 with Tenant 1's error
            expect(api.get).not.toHaveBeenCalled();

            // Switching back to User A shows fenced entry intact
            setSessionIdentity({ userId: 10, tenantId: 1, restoreEpoch: 0 });
            expect(listFencedOperations({ operation: 'payment.create', targetId: 33 })).toHaveLength(1);
        });

        it('preserves legacy unscoped and partial-scope entries read-only without reassigning scope or storing PHI', () => {
            window.localStorage.setItem('dentix:v2:unresolved-ops', JSON.stringify({
                'legacy-unscoped': {
                    operationId: 'payment.create:15',
                    idempotencyKey: 'legacy-unscoped-key',
                    operation: 'payment.create',
                    targetId: '15',
                    restoreEpoch: 0,
                    status: 'unresolved',
                    patient_name: 'LEAKED_NAME',
                    amount: 777,
                    notes: 'LEAKED_NOTES',
                },
                'legacy-partial': {
                    operationId: 'payment.create:16',
                    idempotencyKey: 'legacy-partial-key',
                    operation: 'payment.create',
                    targetId: '16',
                    tenantId: '1',
                    userId: null,
                    restoreEpoch: 0,
                    status: 'unresolved',
                },
            }));

            const scope = { tenantId: 1, userId: 10 };
            setSessionIdentity({ userId: 10, tenantId: 1, restoreEpoch: 1 });
            reconcileRestoreEpoch(1, { scope });

            const newOp = beginUnresolvedOperation({
                scope,
                operation: 'payment.create',
                targetId: 15,
                restoreEpoch: 1,
            });
            expect(newOp.idempotencyKey).not.toBe('legacy-unscoped-key');

            const raw = window.localStorage.getItem('dentix:v2:unresolved-ops');
            expect(raw).not.toContain('LEAKED_NAME');
            expect(raw).not.toContain('LEAKED_NOTES');
            expect(raw).not.toContain('777');
            const parsed = JSON.parse(raw);
            expect(parsed['legacy-unscoped'].tenantId).toBeNull();
            expect(parsed['legacy-unscoped'].userId).toBeNull();
            expect(parsed['legacy-unscoped'].status).toBe('fenced');
            expect(parsed['legacy-unscoped'].fencedReason).toBe('unknown_scope');
            expect(parsed['legacy-partial'].tenantId).toBe('1');
            expect(parsed['legacy-partial'].userId).toBeNull();
            expect(parsed['legacy-partial'].status).toBe('fenced');
        });

        it('fails closed pre-flight when localStorage throws QuotaExceededError/SecurityError, is unavailable, or is corrupted (0 HTTP writes, preexisting preserved)', async () => {
            setSessionIdentity({ userId: 10, tenantId: 1, restoreEpoch: 1 });
            const existing = beginUnresolvedOperation({
                operation: 'payment.create',
                targetId: 9,
                restoreEpoch: 1,
            });
            const snapshot = window.localStorage.getItem('dentix:v2:unresolved-ops');
            const requestFn = vi.fn();

            // 1. QuotaExceededError on setItem
            const quotaSpy = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
                throw new DOMException('Full', 'QuotaExceededError');
            });
            try {
                await expect(
                    executeFinancialOperation({
                        operation: 'payment.create',
                        targetId: 71,
                        restoreEpoch: 1,
                        requestFn,
                    }),
                ).rejects.toBeInstanceOf(RecoveryStorageError);
                expect(requestFn).not.toHaveBeenCalled();
            } finally {
                quotaSpy.mockRestore();
            }
            expect(window.localStorage.getItem('dentix:v2:unresolved-ops')).toBe(snapshot);

            // 2. SecurityError on setItem
            const secSpy = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
                throw new DOMException('Blocked', 'SecurityError');
            });
            try {
                await expect(
                    executeFinancialOperation({
                        operation: 'payment.create',
                        targetId: 72,
                        restoreEpoch: 1,
                        requestFn,
                    }),
                ).rejects.toBeInstanceOf(RecoveryStorageError);
                expect(requestFn).not.toHaveBeenCalled();
            } finally {
                secSpy.mockRestore();
            }

            // 3. Corrupted JSON never wiped or bypassed
            window.localStorage.setItem('dentix:v2:unresolved-ops', '{corrupt-json');
            await expect(
                executeFinancialOperation({
                    operation: 'payment.create',
                    targetId: 73,
                    restoreEpoch: 1,
                    requestFn,
                }),
            ).rejects.toBeInstanceOf(RecoveryStorageError);
            expect(requestFn).not.toHaveBeenCalled();
            expect(window.localStorage.getItem('dentix:v2:unresolved-ops')).toBe('{corrupt-json');

            // 4. Unavailable localStorage
            const origStorageDesc = Object.getOwnPropertyDescriptor(window, 'localStorage');
            Object.defineProperty(window, 'localStorage', {
                configurable: true,
                get: () => { throw new DOMException('Denied', 'SecurityError'); },
            });
            try {
                await expect(
                    executeFinancialOperation({
                        operation: 'payment.create',
                        targetId: 74,
                        restoreEpoch: 1,
                        requestFn,
                    }),
                ).rejects.toBeInstanceOf(RecoveryStorageError);
                expect(requestFn).not.toHaveBeenCalled();
            } finally {
                if (origStorageDesc) {
                    Object.defineProperty(window, 'localStorage', origStorageDesc);
                }
            }

            // Restore snapshot & verify existing ref unaffected
            window.localStorage.setItem('dentix:v2:unresolved-ops', snapshot);
            expect(listUnresolvedOperations()[0].idempotencyKey).toBe(existing.idempotencyKey);
            expect(formatApiError(new RecoveryStorageError())).toMatch(/storage|التخزين/i);
        });

        it('does not turn post-commit storage failure into an error or new write, and shows localized storage error in RecordPaymentModal', async () => {
            setSessionIdentity({ userId: 10, tenantId: 1, restoreEpoch: 1 });
            const warnSpy = vi.spyOn(console, 'warn').mockImplementation(() => {});
            const reqSpy = vi.fn().mockImplementation(async () => {
                // Storage breaks AFTER the request commits on server
                vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
                    throw new DOMException('Full', 'QuotaExceededError');
                });
                vi.spyOn(Storage.prototype, 'removeItem').mockImplementation(() => {
                    throw new DOMException('Full', 'QuotaExceededError');
                });
                return { data: { id: 888 } };
            });

            try {
                const res = await executeFinancialOperation({
                    operation: 'payment.create',
                    targetId: 75,
                    restoreEpoch: 1,
                    requestFn: reqSpy,
                });
                expect(res.data.id).toBe(888);
                expect(reqSpy).toHaveBeenCalledTimes(1);
                expect(warnSpy).toHaveBeenCalled();
            } finally {
                vi.restoreAllMocks();
            }

            // RecordPaymentModal displays actionable localized storage error when pre-flight fails
            patientsApi.getPatients.mockResolvedValue({
                data: { data: [{ id: 2, name: 'Storage Patient', clinic_file_number: 202 }] },
            });
            const onSubmit = vi.fn().mockRejectedValue(new RecoveryStorageError());
            render(
                <QueryClientProvider client={makeQueryClient()}>
                    <RecordPaymentModal isOpen initialPatientId={2} onClose={vi.fn()} onSubmit={onSubmit} />
                </QueryClientProvider>,
            );
            await waitFor(() => expect(screen.getByRole('combobox').value).toBe('Storage Patient'));
            fireEvent.change(screen.getByPlaceholderText('0.00'), { target: { value: '100' } });
            fireEvent.click(screen.getByRole('button', { name: 'تسجيل السند' }));
            await waitFor(() => expect(screen.getByRole('alert')).toBeInTheDocument());
            expect(screen.getByRole('alert').textContent).toMatch(/storage|التخزين/i);
        });
    });

    describe('Pass 3 recovery invariants: uncertain-intent preservation and late-response isolation', () => {
        it('preserves the uncertain key across offline-blocked retry after a lost response', async () => {
            setSessionIdentity({ userId: 10, tenantId: 1, restoreEpoch: 1 });
            const keys = [];
            const opts = {
                operation: 'payment.create',
                targetId: 71,
                restoreEpoch: 1,
                requestFn: async (headers) => {
                    keys.push(headers['Idempotency-Key']);
                    throw new Error('lost response');
                },
            };

            await expect(executeFinancialOperation(opts)).rejects.toThrow('lost response');
            expect(keys).toHaveLength(1);

            useConnectivityStore.getState().setState(CONNECTION_STATES.OFFLINE);
            const offlineErr = new Error('OFFLINE_WRITE_BLOCKED');
            offlineErr.code = 'OFFLINE_WRITE_BLOCKED';
            offlineErr.isOfflineWriteBlock = true;
            api.post.mockRejectedValueOnce(offlineErr);
            try {
                await expect(
                    createPayment(
                        { patient_id: 71, amount: 175, expected_clinic_file_number: 611 },
                        { restoreEpoch: 1 },
                    ),
                ).rejects.toMatchObject({ isOfflineWriteBlock: true });
            } finally {
                useConnectivityStore.getState().resetForTests();
            }

            // Still persisted with exact original key across retry.
            const pending = listUnresolvedOperations();
            expect(pending).toHaveLength(1);
            expect(pending[0].idempotencyKey).toBe(keys[0]);

            await expect(executeFinancialOperation(opts)).rejects.toThrow('lost response');
            expect(keys).toHaveLength(2);
            expect(new Set(keys).size).toBe(1);
        });

        it.each([422, 401, 403])(
            'preserves uncertain key when a subsequent retry fails with HTTP %s (including across reload lookup)',
            async (status) => {
                setSessionIdentity({ userId: 10, tenantId: 1, restoreEpoch: 1 });
                const keys = [];

                await expect(
                    executeFinancialOperation({
                        operation: 'payment.create',
                        targetId: 80 + status,
                        restoreEpoch: 1,
                        requestFn: async (headers) => {
                            keys.push(headers['Idempotency-Key']);
                            throw new Error('lost response');
                        },
                    }),
                ).rejects.toThrow('lost response');

                const err = new Error(`HTTP ${status}`);
                err.response = { status };
                await expect(
                    executeFinancialOperation({
                        operation: 'payment.create',
                        targetId: 80 + status,
                        restoreEpoch: 1,
                        requestFn: async (headers) => {
                            keys.push(headers['Idempotency-Key']);
                            throw err;
                        },
                    }),
                ).rejects.toThrow(`HTTP ${status}`);

                // Simulate reload: entry must still be persisted in localStorage.
                const stored = JSON.parse(window.localStorage.getItem('dentix:v2:unresolved-ops') || '{}');
                const entries = Object.values(stored);
                expect(entries).toHaveLength(1);
                expect(entries[0].idempotencyKey).toBe(keys[0]);

                await executeFinancialOperation({
                    operation: 'payment.create',
                    targetId: 80 + status,
                    restoreEpoch: 1,
                    requestFn: async (headers) => {
                        keys.push(headers['Idempotency-Key']);
                        return { data: { id: 1 } };
                    },
                });
                expect(new Set(keys).size).toBe(1);
                expect(listUnresolvedOperations()).toHaveLength(0);
            },
        );

        it('blocks offline before discovery or changing an unresolved payment attempt', async () => {
            setSessionIdentity({ userId: 10, tenantId: 1, restoreEpoch: 1 });
            const requestFn = vi.fn().mockRejectedValue(new Error('lost response'));
            const payment = { operation: 'payment.create', targetId: 83, requestFn };
            await expect(executeFinancialOperation({ ...payment, restoreEpoch: 1 })).rejects.toThrow('lost response');
            const prior = localStorage.getItem('dentix:v2:unresolved-ops');
            expect(prior).toBeTruthy();
            const offline = vi.spyOn(window.navigator, 'onLine', 'get').mockReturnValue(false);
            try {
                await expect(executeFinancialOperation(payment)).rejects.toMatchObject({ isOfflineWriteBlock: true });
                expect(requestFn).toHaveBeenCalledTimes(1);
                expect(localStorage.getItem('dentix:v2:unresolved-ops')).toEqual(prior);
            } finally {
                offline.mockRestore();
            }
        });

        it('still cleans up fresh never-dispatched offline block and fresh terminal 422, but protects concurrent attempts', async () => {
            setSessionIdentity({ userId: 10, tenantId: 1, restoreEpoch: 1 });

            // Fresh offline block cleans up.
            const offlineErr = new Error('OFFLINE_WRITE_BLOCKED');
            offlineErr.code = 'OFFLINE_WRITE_BLOCKED';
            offlineErr.isOfflineWriteBlock = true;
            await expect(
                executeFinancialOperation({
                    operation: 'payment.create',
                    targetId: 91,
                    restoreEpoch: 1,
                    requestFn: async () => { throw offlineErr; },
                }),
            ).rejects.toMatchObject({ isOfflineWriteBlock: true });
            expect(listUnresolvedOperations()).toHaveLength(0);

            // Fresh 422 cleans up.
            const err422 = new Error('Invalid');
            err422.response = { status: 422 };
            await expect(
                executeFinancialOperation({
                    operation: 'payment.create',
                    targetId: 92,
                    restoreEpoch: 1,
                    requestFn: async () => { throw err422; },
                }),
            ).rejects.toThrow('Invalid');
            expect(listUnresolvedOperations()).toHaveLength(0);

            // Concurrent attempt sharing the same key: neither offline block nor 422 may erase the active key.
            let rejectFirst;
            const firstKeys = [];
            const first = executeFinancialOperation({
                operation: 'payment.create',
                targetId: 93,
                restoreEpoch: 1,
                requestFn: (headers) => {
                    firstKeys.push(headers['Idempotency-Key']);
                    return new Promise((_res, rej) => { rejectFirst = rej; });
                },
            });
            await expect(
                executeFinancialOperation({
                    operation: 'payment.create',
                    targetId: 93,
                    restoreEpoch: 1,
                    requestFn: async (headers) => {
                        firstKeys.push(headers['Idempotency-Key']);
                        throw offlineErr;
                    },
                }),
            ).rejects.toMatchObject({ isOfflineWriteBlock: true });
            expect(listUnresolvedOperations()).toHaveLength(1);
            expect(listUnresolvedOperations()[0].idempotencyKey).toBe(firstKeys[0]);

            // Even if the first caller also fails with 422 now, entry is uncertain because attemptCount > 1.
            rejectFirst(err422);
            await expect(first).rejects.toThrow('Invalid');
            expect(listUnresolvedOperations()).toHaveLength(1);
            expect(listUnresolvedOperations()[0].idempotencyKey).toBe(firstKeys[0]);
        });

        it('does not allow a late 2xx response from an earlier key to erase a newer pending key at the same logical ID', async () => {
            setSessionIdentity({ userId: 10, tenantId: 1, restoreEpoch: 1 });
            const keys = [];
            const opts = { operation: 'payment.create', targetId: 71, restoreEpoch: 1 };
            let finishSlow;
            const record = (h) => keys.push(h['Idempotency-Key']);

            const slow = executeFinancialOperation({
                ...opts,
                requestFn: (h) => {
                    record(h);
                    return new Promise((resolve) => { finishSlow = resolve; });
                },
            });
            // Concurrent fast call shares K0 and resolves it.
            await executeFinancialOperation({
                ...opts,
                requestFn: async (h) => { record(h); return { data: { id: 1 } }; },
            });
            // New intentional payment starts K2 and loses its response.
            const lost = {
                ...opts,
                requestFn: async (h) => { record(h); throw new Error('lost'); },
            };
            await expect(executeFinancialOperation(lost)).rejects.toThrow('lost');

            // Late slow response for K0 arrives NOW — must NOT delete pending K2!
            finishSlow({ data: { id: 1 } });
            await slow;

            // Retrying lost MUST reuse K2.
            await expect(executeFinancialOperation(lost)).rejects.toThrow('lost');
            expect(keys[0]).toBe(keys[1]);
            expect(keys[1]).not.toBe(keys[2]);
            expect(keys[3]).toBe(keys[2]);

            // Completing K2 clears it, and a later intentional payment gets a distinct K4.
            await executeFinancialOperation({
                ...opts,
                requestFn: async (h) => { record(h); return { data: { id: 2 } }; },
            });
            await executeFinancialOperation({
                ...opts,
                requestFn: async (h) => { record(h); return { data: { id: 3 } }; },
            });
            expect(keys[4]).toBe(keys[2]);
            expect(keys[5]).not.toBe(keys[2]);
            expect(keys[5]).not.toBe(keys[0]);
        });

        it('does not allow late 422, 409 restore_epoch_mismatch (with stale refresh), or 409 payload_conflict to erase/fence newer pending K2 or downgrade epoch', async () => {
            setSessionIdentity({ userId: 10, tenantId: 1, restoreEpoch: 1 });
            // Pre-existing old epoch=0 fence must stay untouched throughout.
            const oldFence = beginUnresolvedOperation({
                operation: 'payment.create',
                targetId: 72,
                restoreEpoch: 0,
            });
            reconcileRestoreEpoch(1);

            const makeLateTest = async (makeError, label) => {
                const targetId = 100 + label;
                const opts = { operation: 'payment.create', targetId, restoreEpoch: 1 };
                let rejectSlow;
                const keys = [];

                const slow = executeFinancialOperation({
                    ...opts,
                    requestFn: (h) => {
                        keys.push(h['Idempotency-Key']);
                        return new Promise((_res, rej) => { rejectSlow = rej; });
                    },
                });
                // Fast succeeds and clears K0.
                await executeFinancialOperation({
                    ...opts,
                    requestFn: async (h) => { keys.push(h['Idempotency-Key']); return { data: { id: 1 } }; },
                });
                // Newer K2 fails with lost response and stays pending.
                await expect(
                    executeFinancialOperation({
                        ...opts,
                        requestFn: async (h) => { keys.push(h['Idempotency-Key']); throw new Error('lost'); },
                    }),
                ).rejects.toThrow('lost');

                const err = makeError();
                rejectSlow(err);
                await expect(slow).rejects.toBe(err);

                const pending = listUnresolvedOperations().filter((e) => e.targetId === String(targetId));
                expect(pending).toHaveLength(1);
                expect(pending[0].idempotencyKey).toBe(keys[2]);
                expect(pending[0].status).toBe('unresolved');
                const fenced = listFencedOperations({ operation: 'payment.create', targetId });
                expect(fenced).toHaveLength(0);
            };

            await makeLateTest(() => Object.assign(new Error('422'), { response: { status: 422 } }), 1);
            api.get.mockResolvedValue({ data: { data: { id: 10, tenant_id: 1, restore_epoch: 0 } } });
            await makeLateTest(
                () => Object.assign(new Error('Mismatch'), { response: { status: 409, data: { detail: { code: 'restore_epoch_mismatch' } } } }),
                2,
            );
            await makeLateTest(
                () => Object.assign(new Error('Conflict'), { response: { status: 409, data: { detail: { code: 'financial_intent_payload_conflict' } } } }),
                3,
            );

            // Stale downgrade to epoch 0 MUST be ignored.
            useTenantStore.getState().setRestoreEpoch(0, 1, 10);
            expect(useTenantStore.getState().restoreEpoch).toBe(1);

            // Original epoch=0 fence on target 72 remains untouched.
            const origFenced = listFencedOperations({ operation: 'payment.create', targetId: 72 });
            expect(origFenced).toHaveLength(1);
            expect(origFenced[0].idempotencyKey).toBe(oldFence.idempotencyKey);
            expect(origFenced[0].restoreEpoch).toBe(0);
            expect(origFenced[0].fencedByEpoch).toBe(1);
        });
    });

    describe('Pass 4 recovery invariants: monotonic same-tenant epoch & stale delayed refresh protection', () => {
        it.each(['fetchTenant', 'discovery', 'different-target'])(
            'delayed %s returning stale epoch 0 cannot rewind epoch, fence newer pending payment, or dispatch stale header 0',
            async (kind) => {
                useAuthStore.setState({ user: { id: 3, tenant_id: 7 } });
                useTenantStore.setState({ tenant: { id: 7 }, restoreEpoch: null, restoreEpochTenantId: null });
                resetRestoreEpochDiscovery();

                let finish;
                api.get.mockImplementation((url) => (
                    url.includes('entitlements')
                        ? Promise.resolve({ data: {} })
                        : new Promise((resolve) => { finish = resolve; })
                ));

                const opts = {
                    operation: 'payment.create',
                    targetId: 71,
                    requestFn: async () => { throw new Error('lost'); },
                };
                const sent = [];
                let caughtSlow = null;
                const slow = kind === 'fetchTenant'
                    ? useTenantStore.getState().fetchTenant()
                    : executeFinancialOperation({
                        ...opts,
                        ...(kind === 'different-target' ? { targetId: 72 } : {}),
                        requestFn: async (h) => sent.push(h['X-Tenant-Restore-Epoch']),
                    }).catch((err) => { caughtSlow = err; });

                useTenantStore.getState().setRestoreEpoch(1, 7, 3);
                await expect(executeFinancialOperation(opts)).rejects.toThrow('lost');

                finish({ data: { id: 3, tenant_id: 7, restore_epoch: 0, tenant: { id: 7, restore_epoch: 0 } } });
                await slow;

                expect({
                    epoch: useTenantStore.getState().restoreEpoch,
                    fenced: listFencedOperations().length,
                    stale: sent.includes('0'),
                }).toEqual({ epoch: 1, fenced: 0, stale: false });

                if (kind === 'fetchTenant') {
                    // Nested tenant object must not persist rewound restore_epoch: 0
                    const storedTenant = useTenantStore.getState().tenant;
                    expect(storedTenant?.restore_epoch ?? 1).toBe(1);
                    expect(storedTenant?.tenant?.restore_epoch ?? 1).toBe(1);
                } else {
                    // Stale discovery must fail closed without silently promoting to epoch 1
                    expect(caughtSlow).toBeInstanceOf(RestoreEpochUnavailableError);
                    expect(sent).toEqual([]);
                }

                // Genuine epoch=1 pending entry stays intact
                const pending = listUnresolvedOperations();
                expect(pending).toHaveLength(1);
                expect(pending[0].restoreEpoch).toBe(1);
            },
        );

        it('stale setTenant and updateTenant (including nested tenant.restore_epoch) cannot rewind same-tenant epoch or fence epoch=1 pending op', async () => {
            setSessionIdentity({ userId: 3, tenantId: 7, restoreEpoch: 1 });
            await expect(
                executeFinancialOperation({
                    operation: 'payment.create',
                    targetId: 71,
                    requestFn: async () => { throw new Error('lost'); },
                }),
            ).rejects.toThrow('lost');

            // Stale setTenant with direct restore_epoch: 0
            useTenantStore.getState().setTenant({ id: 7, name: 'Clinic 7', restore_epoch: 0 });
            expect(useTenantStore.getState().restoreEpoch).toBe(1);
            expect(useTenantStore.getState().tenant.restore_epoch).toBe(1);
            expect(listFencedOperations()).toHaveLength(0);

            // Stale setTenant with nested tenant.restore_epoch: 0
            useTenantStore.getState().setTenant({ id: 7, name: 'Clinic 7', tenant: { id: 7, restore_epoch: 0 } });
            expect(useTenantStore.getState().restoreEpoch).toBe(1);
            expect(useTenantStore.getState().tenant.tenant.restore_epoch).toBe(1);
            expect(listFencedOperations()).toHaveLength(0);

            // Stale updateTenant returning restore_epoch: 0
            api.put.mockResolvedValueOnce({ data: { id: 7, name: 'Clinic 7 Updated', restore_epoch: 0 } });
            await useTenantStore.getState().updateTenant({ name: 'Clinic 7 Updated' });
            expect(useTenantStore.getState().restoreEpoch).toBe(1);
            expect(useTenantStore.getState().tenant.restore_epoch).toBe(1);
            expect(listFencedOperations()).toHaveLength(0);
            expect(listUnresolvedOperations()).toHaveLength(1);
        });

        it('stale /api/v1/settings/tenant fallback and stale 409 refresh cannot rewind epoch or return stale 0', async () => {
            setSessionIdentity({ userId: 3, tenantId: 7, restoreEpoch: 1 });
            resetRestoreEpochDiscovery();

            api.get.mockImplementation(async (url) => {
                if (url === '/api/auth/session') return { data: { data: { id: 3, tenant_id: 7 } } };
                if (url === '/api/v1/settings/tenant') return { data: { data: { id: 7, restore_epoch: 0 } } };
                throw new Error(`unexpected ${url}`);
            });

            await expect(discoverAuthoritativeRestoreEpoch({ forceRefresh: true }))
                .rejects.toBeInstanceOf(RestoreEpochUnavailableError);
            expect(useTenantStore.getState().restoreEpoch).toBe(1);

            // Stale 409 refresh returning epoch=0 when store already knows epoch=2
            setSessionIdentity({ userId: 3, tenantId: 7, restoreEpoch: 2 });
            let caughtErr = null;
            api.get.mockResolvedValueOnce({ data: { data: { id: 3, tenant_id: 7, restore_epoch: 0 } } });
            const err409 = Object.assign(new Error('Mismatch'), {
                response: { status: 409, data: { detail: { code: 'restore_epoch_mismatch' } } },
            });
            try {
                await executeFinancialOperation({
                    operation: 'payment.create',
                    targetId: 75,
                    requestFn: async () => { throw err409; },
                });
            } catch (e) {
                caughtErr = e;
            }
            expect(caughtErr).toBe(err409);
            expect(useTenantStore.getState().restoreEpoch).toBe(2);
            expect(caughtErr.refreshedRestoreEpoch).toBeNull();
        });

        it('rejects stale explicit restoreEpoch lower than known current epoch before dispatch without modifying existing pending op', async () => {
            setSessionIdentity({ userId: 3, tenantId: 7, restoreEpoch: 1 });
            const pending1 = beginUnresolvedOperation({
                operation: 'payment.create',
                targetId: 71,
                restoreEpoch: 1,
            });
            const reqFn = vi.fn();

            await expect(
                executeFinancialOperation({
                    operation: 'payment.create',
                    targetId: 71,
                    restoreEpoch: 0,
                    requestFn: reqFn,
                }),
            ).rejects.toBeInstanceOf(RestoreEpochUnavailableError);
            expect(reqFn).not.toHaveBeenCalled();

            // Existing epoch=1 key remains completely untouched and unfenced
            expect(listFencedOperations()).toHaveLength(0);
            const stillPending = listUnresolvedOperations();
            expect(stillPending).toHaveLength(1);
            expect(stillPending[0].idempotencyKey).toBe(pending1.idempotencyKey);
            expect(stillPending[0].restoreEpoch).toBe(1);
        });

        it('reconcileRestoreEpoch and beginUnresolvedOperation never fence genuine newer epoch=1 entries on stale epoch=0, while still fencing older/unknown entries', () => {
            const scope = { tenantId: 7, userId: 3 };
            setSessionIdentity({ userId: 3, tenantId: 7, restoreEpoch: 1 });

            // Genuine newer epoch=1 unresolved entry
            const newer = beginUnresolvedOperation({
                scope,
                operation: 'payment.create',
                targetId: 71,
                restoreEpoch: 1,
            });

            // Stale reconcileRestoreEpoch(0) must NOT fence newer epoch=1 entry
            expect(reconcileRestoreEpoch(0, { scope })).toBe(0);
            expect(listFencedOperations({ scope })).toHaveLength(0);
            expect(listUnresolvedOperations({ scope })[0].idempotencyKey).toBe(newer.idempotencyKey);

            // Stale beginUnresolvedOperation(restoreEpoch: 0) throws conflict without touching newer entry
            expect(() => beginUnresolvedOperation({
                scope,
                operation: 'payment.create',
                targetId: 71,
                restoreEpoch: 0,
            })).toThrow(OperationRecoveryConflictError);
            expect(listFencedOperations({ scope })).toHaveLength(0);
            expect(listUnresolvedOperations({ scope })[0].idempotencyKey).toBe(newer.idempotencyKey);

            // Genuine forward advance 1 -> 2 DOES fence epoch=1 entry
            expect(reconcileRestoreEpoch(2, { scope })).toBe(1);
            const fenced = listFencedOperations({ scope });
            expect(fenced).toHaveLength(1);
            expect(fenced[0].restoreEpoch).toBe(1);
            expect(fenced[0].fencedByEpoch).toBe(2);
        });

        it('allows legitimate epoch=0 on a different tenant and discards delayed responses after logout or tenant switch', async () => {
            // Start on Tenant 7 at epoch=1
            setSessionIdentity({ userId: 3, tenantId: 7, restoreEpoch: 1 });
            resetRestoreEpochDiscovery();

            let resolveDelayedFetch;
            let resolveDelayedUpdate;
            let resolveDelayedDiscovery;
            api.get.mockImplementation((url) => {
                if (url === '/api/v1/users/me') return new Promise((r) => { resolveDelayedFetch = r; });
                if (url === '/api/auth/session') return new Promise((r) => { resolveDelayedDiscovery = r; });
                return Promise.resolve({ data: {} });
            });
            api.put.mockImplementationOnce(() => new Promise((r) => { resolveDelayedUpdate = r; }));

            const slowFetch = useTenantStore.getState().fetchTenant();
            const slowUpdate = useTenantStore.getState().updateTenant({ name: 'Old' });
            const slowDiscovery = discoverAuthoritativeRestoreEpoch({ forceRefresh: true }).catch((e) => e);

            // Switch to DIFFERENT Tenant 8 legitimately at epoch=0
            resetRestoreEpochDiscovery();
            useTenantStore.getState().clearTenant();
            setSessionIdentity({ userId: 8, tenantId: 8, restoreEpoch: null });
            useTenantStore.getState().setRestoreEpoch(0, 8, 8);
            expect(useTenantStore.getState().restoreEpoch).toBe(0);
            expect(useTenantStore.getState().restoreEpochTenantId).toBe('8');

            // Old Tenant 7 delayed responses arrive now -> MUST be discarded completely!
            resolveDelayedFetch({ data: { id: 3, tenant_id: 7, tenant: { id: 7, name: 'Old 7', restore_epoch: 5 } } });
            resolveDelayedUpdate({ data: { id: 7, name: 'Old 7 Upd', restore_epoch: 5 } });
            resolveDelayedDiscovery({ data: { data: { id: 3, tenant_id: 7, restore_epoch: 5 } } });
            await Promise.all([slowFetch, slowUpdate]);
            const discoveryResult = await slowDiscovery;

            expect(discoveryResult).toBeInstanceOf(RestoreEpochUnavailableError);
            expect(useTenantStore.getState().restoreEpoch).toBe(0);
            expect(useTenantStore.getState().restoreEpochTenantId).toBe('8');
            expect(useTenantStore.getState().tenant?.id).toBe(8);

            // Different tenant legitimate epoch=0 via setTenant works too
            useTenantStore.getState().setTenant({ id: 9, name: 'Clinic 9', restore_epoch: 0 });
            expect(useTenantStore.getState().restoreEpoch).toBe(0);
            expect(useTenantStore.getState().restoreEpochTenantId).toBe('9');

            // Mid-flight logout discards discovery response (currentIdentity becomes null)
            useAuthStore.setState({ user: { id: 9, tenant_id: 9 }, isAuthenticated: true });
            resetRestoreEpochDiscovery();
            let resolveLogoutSession;
            api.get.mockImplementationOnce(() => new Promise((r) => { resolveLogoutSession = r; }));
            const logoutDiscovery = discoverAuthoritativeRestoreEpoch({ forceRefresh: true }).catch((e) => e);
            useAuthStore.setState({ user: null, isAuthenticated: false });
            useTenantStore.getState().clearTenant();
            resolveLogoutSession({ data: { data: { id: 9, tenant_id: 9, restore_epoch: 0 } } });
            expect(await logoutDiscovery).toBeInstanceOf(RestoreEpochUnavailableError);
            expect(useTenantStore.getState().restoreEpoch).toBeNull();
        });
    });
});
