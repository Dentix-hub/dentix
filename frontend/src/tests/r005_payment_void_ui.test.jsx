import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

import PaymentsPage from '../features/finance/pages/PaymentsPage';
import PatientBilling from '../features/patients/PatientTabs/PatientBilling';
import { useVoidPayment } from '@/hooks/usePatientDetails';
import * as billingApi from '../api/billing';
import * as rootApi from '@/api';
import { financeKeys } from '@/features/finance/queryKeys';
import { queryKeys } from '@/lib/queryClient';

const mockPermissions = vi.hoisted(() => ({
    canReadFinance: true,
    canWriteFinance: true,
    canConfigFinance: true,
    canAdjustPatientAccount: true,
    canVoidPayment: true,
    isDoctor: false,
    isReceptionist: false,
}));

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key, fallback) => (typeof fallback === 'string' ? fallback : key),
        i18n: { language: 'en', resolvedLanguage: 'en' },
    }),
}));

vi.mock('../features/finance/useFinancePermissions', () => ({
    useFinancePermissions: () => mockPermissions,
}));

vi.mock('../api/billing', () => ({
    getPayments: vi.fn(),
    getAllPayments: vi.fn(),
    createPayment: vi.fn(),
    voidPayment: vi.fn(),
    deletePayment: vi.fn(),
}));

vi.mock('@/api', async (importOriginal) => {
    const actual = await importOriginal();
    return {
        ...actual,
        voidPayment: vi.fn(),
        deletePayment: vi.fn(),
        getPatientAccountAdjustments: vi.fn(),
    };
});

vi.mock('@/shared/ui', () => {
    return {
        toast: {
            success: vi.fn(),
            error: vi.fn(),
        },
        Modal: ({ isOpen, title, children }) =>
            isOpen ? (
                <div role="dialog" aria-label={title}>
                    <h2>{title}</h2>
                    {children}
                </div>
            ) : null,
        Button: ({ children, ...props }) => <button {...props}>{children}</button>,
        Input: ({ label, ...props }) => (
            <label>
                {label && <span>{label}</span>}
                <input aria-label={label} {...props} />
            </label>
        ),
        DateTimePicker: ({ label, value, onChange }) => (
            <label>
                {label && <span>{label}</span>}
                <input aria-label={label || 'date'} value={value || ''} onChange={(e) => onChange?.(e.target.value)} />
            </label>
        ),
        PatientSelect: () => null,
        DentixMenu: ({ trigger, children }) => <div>{trigger}{children}</div>,
        DentixMenuItem: ({ children, ...props }) => <button type="button" {...props}>{children}</button>,
        TabGroup: ({ tabs = [], activeTab, onChange }) => (
            <div role="tablist">
                {tabs.map((tab) => (
                    <button
                        key={tab.id}
                        type="button"
                        role="tab"
                        aria-selected={activeTab === tab.id}
                        onClick={() => onChange(tab.id)}
                    >
                        {tab.label}
                    </button>
                ))}
            </div>
        ),
        EmptyState: ({ title }) => <div>{title}</div>,
    };
});

function createQc() {
    return new QueryClient({
        defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    });
}

describe('R-005 UI Payment Void Flows', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        mockPermissions.canVoidPayment = true;
        mockPermissions.canWriteFinance = true;
        rootApi.getPatientAccountAdjustments.mockRejectedValue(new Error('not needed'));
    });

    it('PaymentsPage calls voidPayment with reason, never deletePayment, excludes voided from visible total, and displays voided badge', async () => {
        const activePayment = {
            id: 501,
            receipt_number: 71,
            patient_id: 1,
            patient_name: 'Active Receipt Patient',
            patient_clinic_file_number: 101,
            amount: 1000,
            date: '2026-10-10T10:00:00',
            is_voided: false,
            notes: 'First payment',
        };
        const voidedPayment = {
            id: 502,
            receipt_number: 72,
            patient_id: 1,
            patient_name: 'Voided Receipt Patient',
            patient_clinic_file_number: 101,
            amount: 500,
            date: '2026-10-10T11:00:00',
            is_voided: true,
            voided_at: '2026-10-10T12:00:00',
            void_reason: 'Entered twice',
            notes: 'Second payment',
        };

        billingApi.getPayments.mockResolvedValue({ data: { data: [activePayment, voidedPayment] } });
        billingApi.voidPayment.mockResolvedValue({
            data: { data: { ...activePayment, is_voided: true, void_reason: 'Duplicate' } },
        });

        render(
            <QueryClientProvider client={createQc()}>
                <MemoryRouter>
                    <PaymentsPage />
                </MemoryRouter>
            </QueryClientProvider>,
        );

        await waitFor(() => {
            expect(screen.getAllByText('Active Receipt Patient').length).toBeGreaterThan(0);
            expect(screen.getAllByText('Voided Receipt Patient').length).toBeGreaterThan(0);
        });

        // Visible total counts only the active 1,000 receipt (excludes voided 500).
        expect(screen.getAllByLabelText('1000 EGP').length).toBeGreaterThan(0);
        expect(screen.getByTestId('payment-voided-badge-502')).toBeInTheDocument();

        // Opening voided payment shows reason & hides void action button.
        fireEvent.click(screen.getAllByText('Voided Receipt Patient')[0]);
        await waitFor(() => {
            expect(screen.getByTestId('drawer-voided-status-banner')).toBeInTheDocument();
        });
        expect(screen.getByText(/Entered twice/)).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: /Void Receipt/i })).not.toBeInTheDocument();

        // Close drawer first (Radix marks background inert/aria-hidden while open), then open active row.
        const voidedDialog = screen.getByRole('dialog');
        fireEvent.keyDown(voidedDialog, { key: 'Escape' });
        await waitFor(() => {
            expect(screen.queryByTestId('drawer-voided-status-banner')).not.toBeInTheDocument();
        });
        fireEvent.click(screen.getAllByText('Active Receipt Patient')[0]);
        const voidTrigger = await screen.findByRole('button', { name: /Void Receipt|إلغاء سند التحصيل/i });
        fireEvent.click(voidTrigger);

        const alertBox = screen.getByRole('alert');
        fireEvent.change(within(alertBox).getByRole('textbox'), {
            target: { value: 'Duplicate' },
        });
        fireEvent.click(within(alertBox).getByRole('button', { name: /Confirm Void|تأكيد الإلغاء/i }));

        await waitFor(() => {
            expect(billingApi.voidPayment).toHaveBeenCalledWith(501, 'Duplicate', undefined);
        });
        expect(billingApi.deletePayment).not.toHaveBeenCalled();
    });

    it('PaymentsPage hides void action for roles without PAYMENT_VOID (receptionist)', async () => {
        mockPermissions.canVoidPayment = false;
        billingApi.getPayments.mockResolvedValue({
            data: {
                data: [
                    {
                        id: 601,
                        receipt_number: 81,
                        patient_id: 2,
                        patient_name: 'Reception View Patient',
                        patient_clinic_file_number: 102,
                        amount: 400,
                        date: '2026-10-10T10:00:00',
                        is_voided: false,
                    },
                ],
            },
        });

        render(
            <QueryClientProvider client={createQc()}>
                <MemoryRouter>
                    <PaymentsPage />
                </MemoryRouter>
            </QueryClientProvider>,
        );

        await waitFor(() => {
            expect(screen.getAllByText('Reception View Patient').length).toBeGreaterThan(0);
        });
        expect(screen.queryByRole('button', { name: /Void Receipt|إلغاء سند التحصيل/i })).not.toBeInTheDocument();

        fireEvent.click(screen.getAllByText('Reception View Patient')[0]);
        expect(screen.queryByRole('button', { name: /Void Receipt|إلغاء سند التحصيل/i })).not.toBeInTheDocument();
    });

    it('PatientBilling calls onVoidPayment with reason, excludes voided receipts from summary totals, and preserves voided rows', async () => {
        const onVoidPayment = vi.fn().mockResolvedValue(true);
        const onDeletePayment = vi.fn();
        const history = [{ id: 1, date: '2026-10-01', procedure: 'Crown', cost: 1000, discount: 0 }];
        const payments = [
            { id: 701, receipt_number: 7, date: '2026-10-02', amount: 400, is_voided: false, notes: 'Active pay' },
            { id: 702, receipt_number: 8, date: '2026-10-03', amount: 250, is_voided: true, void_reason: 'Typo', notes: 'Voided pay' },
        ];
        rootApi.getPatientAccountAdjustments.mockResolvedValue({
            data: {
                data: {
                    summary: {
                        patient_id: 101,
                        gross_treatments: 1000,
                        treatment_discounts: 0,
                        general_discounts: 0,
                        total_discounts: 0,
                        net_invoiced: 1000,
                        gross_paid: 400,
                        refunds: 0,
                        transfers_out: 0,
                        transfers_in: 0,
                        net_paid: 400,
                        account_balance: 600,
                        outstanding_balance: 600,
                        credit_balance: 0,
                    },
                    adjustments: [],
                },
            },
        });

        render(
            <QueryClientProvider client={createQc()}>
                <PatientBilling
                    patientId={101}
                    history={history}
                    payments={payments}
                    onVoidPayment={onVoidPayment}
                    onDeletePayment={onDeletePayment}
                    tenantFeatures={[]}
                />
            </QueryClientProvider>,
        );

        // Summary excludes voided 250 -> Paid = 400, Remaining = 600.
        await waitFor(() => {
            expect(screen.getByText('400')).toBeInTheDocument();
            expect(screen.getByText('600')).toBeInTheDocument();
        });

        fireEvent.click(screen.getByRole('tab', { name: /payments/i }));
        expect(screen.getByText('#7')).toBeInTheDocument();
        expect(screen.getByText('#8')).toBeInTheDocument();
        expect(screen.getByTestId('patient-payment-voided-702')).toBeInTheDocument();
        expect(screen.getByText('Typo')).toBeInTheDocument();
        expect(screen.queryByTestId('void-payment-702')).not.toBeInTheDocument();

        fireEvent.click(screen.getByTestId('void-payment-701'));
        const dialog = screen.getByRole('dialog');
        fireEvent.change(within(dialog).getByTestId('void-payment-reason-input'), {
            target: { value: 'Wrong patient' },
        });
        fireEvent.click(within(dialog).getByTestId('confirm-void-payment-btn'));

        await waitFor(() => {
            expect(onVoidPayment).toHaveBeenCalledWith(701, 'Wrong patient');
        });
        expect(onDeletePayment).not.toHaveBeenCalled();
    });

    it('useVoidPayment calls voidPayment, preserves receipt row optimistically, and invalidates all related queries', async () => {
        rootApi.voidPayment.mockResolvedValue({ data: { data: { id: 801, is_voided: true } } });
        const qc = createQc();
        qc.setQueryData(['patient', '101', 'payments'], [
            { id: 801, receipt_number: 15, amount: 300, is_voided: false },
        ]);
        const invalidateSpy = vi.spyOn(qc, 'invalidateQueries');
        let voidMut;

        function Harness() {
            voidMut = useVoidPayment();
            return null;
        }

        render(
            <QueryClientProvider client={qc}>
                <Harness />
            </QueryClientProvider>,
        );

        await voidMut.mutateAsync({ paymentId: 801, patientId: 101, reason: 'Duplicate entry' });

        expect(rootApi.voidPayment).toHaveBeenCalledWith(801, 'Duplicate entry', {});
        expect(rootApi.deletePayment).not.toHaveBeenCalled();

        const cachedPayments = qc.getQueryData(['patient', '101', 'payments']);
        expect(cachedPayments).toHaveLength(1);
        expect(cachedPayments[0].receipt_number).toBe(15);
        expect(cachedPayments[0].is_voided).toBe(true);

        expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['patient', '101', 'payments'] });
        expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['patient', '101', 'adjustments'] });
        expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['patient-installments', '101'] });
        expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['installments-due'] });
        expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: queryKeys.dashboardStats });
        expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: financeKeys.all });
    });
});
