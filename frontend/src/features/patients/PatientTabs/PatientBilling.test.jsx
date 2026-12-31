import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import PatientBilling from './PatientBilling';
import * as clinicalChargesApi from '@/api/clinicalCharges';
import * as installmentsApi from '@/api/installments';
import * as rootApi from '@/api';
import { usePatientPayments, useCreatePayment, useDeletePayment } from '@/hooks/usePatientDetails';
import { financeKeys } from '@/features/finance/queryKeys';
import enTranslations from '@/locales/en/translation.json';
import arTranslations from '@/locales/ar/translation.json';

const { mockUseTenantFeatures, mockAuthState } = vi.hoisted(() => ({
    mockUseTenantFeatures: vi.fn(),
    mockAuthState: { user: { role: 'doctor' } },
}));

vi.mock('@/auth/useAuth', () => ({
    useAuth: () => ({ user: mockAuthState.user }),
}));

vi.mock('@/hooks/usePatientDetails', async (importOriginal) => {
    const actual = await importOriginal();
    return {
        ...actual,
        useTenantFeatures: () => mockUseTenantFeatures(),
    };
});

vi.mock('@/api', async (importOriginal) => {
    const actual = await importOriginal();
    return {
        ...actual,
        createPayment: vi.fn(),
        deletePayment: vi.fn(),
        getPatientPayments: vi.fn(),
        getPatientAccountAdjustments: vi.fn(),
        createPatientGeneralDiscount: vi.fn(),
        createPatientRefund: vi.fn(),
        createPatientCreditTransfer: vi.fn(),
        voidPatientAccountAdjustment: vi.fn(),
        getDoctors: vi.fn(),
        getPatients: vi.fn(),
    };
});

vi.mock('@/api/clinicalCharges', () => ({
    getPatientClinicalCharges: vi.fn(),
    invoiceClinicalCharge: vi.fn(),
    voidClinicalCharge: vi.fn(),
}));

vi.mock('@/api/installments', () => ({
    getPatientInstallments: vi.fn(),
    createInstallmentPlan: vi.fn(),
    collectInstallmentPayment: vi.fn(),
    cancelInstallmentPlan: vi.fn(),
}));

vi.mock('@/shared/ui', async () => {
    const React = await import('react');
    const DentixMenu = ({ trigger, children }) => {
        const [open, setOpen] = React.useState(false);
        return (
            <div>
                <div onClick={() => setOpen((prev) => !prev)}>{trigger}</div>
                {open && <div role="menu">{children}</div>}
            </div>
        );
    };
    const DentixMenuItem = ({ children, onSelect, onClick, ...props }) => (
        <button
            type="button"
            role="menuitem"
            onClick={(e) => {
                onSelect?.(e);
                onClick?.(e);
            }}
            {...props}
        >
            {children}
        </button>
    );
    const TabGroup = ({ tabs = [], activeTab, onChange }) => (
        <div role="tablist">
            {tabs.map((tab) => (
                <button
                    key={tab.id}
                    type="button"
                    role="tab"
                    aria-selected={activeTab === tab.id}
                    data-testid={tab.testId}
                    onClick={() => onChange(tab.id)}
                >
                    <span>{tab.label}</span>
                    {tab.badge !== undefined && tab.badge !== null && <span>{tab.badge}</span>}
                </button>
            ))}
        </div>
    );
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
                <input
                    aria-label={label || 'date'}
                    value={value || ''}
                    onChange={(e) => onChange?.(e.target.value)}
                />
            </label>
        ),
        PatientSelect: ({ patients = [], value, onChange, label }) => (
            <label>
                {label && <span>{label}</span>}
                <select
                    aria-label={label}
                    value={value || ''}
                    onChange={(e) => onChange?.({ target: { value: e.target.value } })}
                >
                    <option value="">Select patient</option>
                    {patients.map((p) => (
                        <option key={p.id} value={String(p.id)}>
                            {p.name}
                        </option>
                    ))}
                </select>
            </label>
        ),
        DentixMenu,
        DentixMenuItem,
        TabGroup,
        EmptyState: ({ title, action }) => <div><span>{title}</span>{action}</div>,
        ConfirmDialog: ({ isOpen, title, message, onConfirm, confirmText }) =>
            isOpen ? (
                <div role="dialog" aria-label={title}>
                    <p>{message}</p>
                    <button type="button" onClick={onConfirm}>{confirmText}</button>
                </div>
            ) : null,
    };
});

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key, fallback, options) => {
            let res = typeof fallback === 'string' ? fallback : key;
            if (options && typeof options === 'object') {
                for (const [k, v] of Object.entries(options)) {
                    res = res.replaceAll(`{{${k}}}`, v);
                }
            }
            return res;
        },
        i18n: { language: 'en' },
    }),
}));

const createWrapper = () => {
    const queryClient = new QueryClient({
        defaultOptions: {
            queries: { retry: false },
        },
    });
    const Wrapper = ({ children }) => (
        <QueryClientProvider client={queryClient}>
            {children}
        </QueryClientProvider>
    );
    Wrapper.displayName = 'TestQueryClientWrapper';
    return Wrapper;
};

describe('PatientBilling Component - Pending Clinical Charges', () => {
    const sampleCharges = [
        {
            id: 1,
            tenant_id: 1,
            patient_id: 101,
            work_item_id: 501,
            care_session_id: 201,
            doctor_id: 10,
            amount: '150.00',
            discount: '0.00',
            status: 'pending',
            version_id: 1,
            created_at: '2026-10-23T10:00:00Z',
        },
        {
            id: 2,
            tenant_id: 1,
            patient_id: 101,
            work_item_id: 502,
            care_session_id: 201,
            doctor_id: 10,
            amount: '200.00',
            discount: '0.00',
            status: 'invoiced',
            version_id: 2,
            created_at: '2026-10-23T10:05:00Z',
        },
        {
            id: 3,
            tenant_id: 1,
            patient_id: 101,
            work_item_id: 503,
            care_session_id: 201,
            doctor_id: 10,
            amount: '75.00',
            discount: '0.00',
            status: 'voided',
            version_id: 2,
            created_at: '2026-10-23T10:10:00Z',
        },
    ];

    beforeEach(() => {
        vi.clearAllMocks();
        mockAuthState.user = { role: 'doctor' };
        mockUseTenantFeatures.mockReturnValue({ data: [] });
        rootApi.getPatientAccountAdjustments.mockRejectedValue(new Error('not mocked'));
        installmentsApi.getPatientInstallments.mockResolvedValue({ data: { enabled: false, plans: [] } });
        rootApi.getDoctors.mockResolvedValue({ data: { doctors: [{ id: 10, full_name: 'Dr. Ali' }] } });
        rootApi.getPatients.mockResolvedValue({ data: [{ id: 202, name: 'Son Patient' }] });
        clinicalChargesApi.getPatientClinicalCharges.mockResolvedValue({
            data: {
                data: {
                    charges: sampleCharges,
                    projection: [],
                },
            },
        });
        clinicalChargesApi.invoiceClinicalCharge.mockResolvedValue({
            data: {
                status: 'success',
                data: { ...sampleCharges[0], status: 'invoiced', version_id: 2 },
            },
        });
        clinicalChargesApi.voidClinicalCharge.mockResolvedValue({
            data: {
                status: 'success',
                data: { ...sampleCharges[0], status: 'voided', version_id: 2 },
            },
        });
    });

    it('does NOT render Pending Clinical Charges card when clinical_vnext_finance_read flag is OFF', () => {
        mockUseTenantFeatures.mockReturnValue({ data: [] });

        render(
            <PatientBilling
                patientId={101}
                tenantFeatures={[]}
            />,
            { wrapper: createWrapper() }
        );

        expect(screen.queryByTestId('pending-clinical-charges-card')).not.toBeInTheDocument();
        expect(clinicalChargesApi.getPatientClinicalCharges).not.toHaveBeenCalled();
    });

    it('does NOT fetch or render Pending Clinical Charges for clinical:none even when clinical_vnext_finance_read is ON', async () => {
        mockUseTenantFeatures.mockReturnValue({ data: ['clinical_vnext_finance_read'] });
        mockAuthState.user = {
            role: 'receptionist',
            module_access: { clinical: 'none', finance: 'write' },
            effective_permissions: ['patient:read', 'finance:receivable:read', 'finance:payment:read'],
        };

        // 1. Explicit canViewClinical={false}
        const { unmount } = render(
            <PatientBilling
                patientId={101}
                canViewClinical={false}
                tenantFeatures={['clinical_vnext_finance_read']}
            />,
            { wrapper: createWrapper() }
        );

        expect(screen.queryByTestId('pending-clinical-charges-card')).not.toBeInTheDocument();
        expect(screen.queryByText('#501')).not.toBeInTheDocument();
        expect(clinicalChargesApi.getPatientClinicalCharges).not.toHaveBeenCalled();
        unmount();

        // 2. Derived from authUser with clinical:none when canViewClinical prop is omitted
        render(
            <PatientBilling
                patientId={101}
                tenantFeatures={['clinical_vnext_finance_read']}
            />,
            { wrapper: createWrapper() }
        );

        expect(screen.queryByTestId('pending-clinical-charges-card')).not.toBeInTheDocument();
        expect(screen.queryByText('#501')).not.toBeInTheDocument();
        expect(clinicalChargesApi.getPatientClinicalCharges).not.toHaveBeenCalled();
    });

    it('renders Pending Clinical Charges card and rows when clinical_vnext_finance_read flag is ON', async () => {
        mockUseTenantFeatures.mockReturnValue({ data: ['clinical_vnext_finance_read'] });

        render(
            <PatientBilling
                patientId={101}
                tenantFeatures={['clinical_vnext_finance_read']}
            />,
            { wrapper: createWrapper() }
        );

        const card = screen.getByTestId('pending-clinical-charges-card');
        expect(card).toBeInTheDocument();

        await waitFor(() => {
            expect(within(card).getByText('#501')).toBeInTheDocument();
            expect(within(card).getByText('150.00')).toBeInTheDocument();
            expect(within(card).getByText('#502')).toBeInTheDocument();
            expect(within(card).getByText('#503')).toBeInTheDocument();
        });

        // Pending charge has Invoice and Void buttons inside the card
        expect(within(card).getByRole('button', { name: /^Invoice$/i })).toBeInTheDocument();
        expect(within(card).getByRole('button', { name: /^Void$/i })).toBeInTheDocument();
    });

    it('calls invoiceClinicalCharge with expected_version_id when Invoice button is clicked', async () => {
        mockUseTenantFeatures.mockReturnValue({ data: ['clinical_vnext_finance_read'] });

        render(
            <PatientBilling
                patientId={101}
                tenantFeatures={['clinical_vnext_finance_read']}
            />,
            { wrapper: createWrapper() }
        );

        const card = screen.getByTestId('pending-clinical-charges-card');
        await waitFor(() => {
            expect(within(card).getByText('#501')).toBeInTheDocument();
        });

        const invoiceBtn = within(card).getByRole('button', { name: /^Invoice$/i });
        fireEvent.click(invoiceBtn);

        await waitFor(() => {
            expect(clinicalChargesApi.invoiceClinicalCharge).toHaveBeenCalledWith(1, {
                expected_version_id: 1,
            });
        });
    });

    it('calls voidClinicalCharge with expected_version_id when Void button is clicked', async () => {
        mockUseTenantFeatures.mockReturnValue({ data: ['clinical_vnext_finance_read'] });

        render(
            <PatientBilling
                patientId={101}
                tenantFeatures={['clinical_vnext_finance_read']}
            />,
            { wrapper: createWrapper() }
        );

        const card = screen.getByTestId('pending-clinical-charges-card');
        await waitFor(() => {
            expect(within(card).getByText('#501')).toBeInTheDocument();
        });

        const voidBtn = within(card).getByRole('button', { name: /^Void$/i });
        fireEvent.click(voidBtn);

        await waitFor(() => {
            expect(clinicalChargesApi.voidClinicalCharge).toHaveBeenCalledWith(1, {
                expected_version_id: 1,
            });
        });
    });

    it('invalidates patient treatments queries alongside charges on invoice success (F-16)', async () => {
        mockUseTenantFeatures.mockReturnValue({ data: ['clinical_vnext_finance_read'] });
        const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');

        render(
            <PatientBilling
                patientId={101}
                tenantFeatures={['clinical_vnext_finance_read']}
            />,
            {
                wrapper: ({ children }) => (
                    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
                ),
            }
        );

        const card = screen.getByTestId('pending-clinical-charges-card');
        await waitFor(() => {
            expect(within(card).getByText('#501')).toBeInTheDocument();
        });

        const invoiceBtn = within(card).getByRole('button', { name: /^Invoice$/i });
        fireEvent.click(invoiceBtn);

        await waitFor(() => {
            expect(invalidateSpy).toHaveBeenCalledWith(
                expect.objectContaining({ queryKey: ['patient-clinical-charges', 101] })
            );
            expect(invalidateSpy).toHaveBeenCalledWith(
                expect.objectContaining({ queryKey: ['patient', '101', 'treatments'] })
            );
        });
    });

    it('has required English and Arabic i18n keys configured', () => {
        const enPending = enTranslations.patientDetails?.billing?.pending_charges;
        const arPending = arTranslations.patientDetails?.billing?.pending_charges;

        expect(enPending).toBeDefined();
        expect(arPending).toBeDefined();

        expect(enPending.title).toBe('Pending Clinical Charges');
        expect(arPending.title).toBe('الرسوم السريرية المعلقة');

        expect(enPending.invoice_btn).toBe('Invoice');
        expect(arPending.invoice_btn).toBe('فوترة');

        expect(enPending.void_btn).toBe('Void');
        expect(arPending.void_btn).toBe('إلغاء');

        expect(enPending.status_pending).toBe('Pending');
        expect(arPending.status_pending).toBe('معلق');

        expect(enPending.status_invoiced).toBe('Invoiced');
        expect(arPending.status_invoiced).toBe('تمت الفوترة');

        expect(enPending.status_voided).toBe('Voided');
        expect(arPending.status_voided).toBe('ملغي');
    });

    it('normalizes string/number patient keys in useCreatePayment, prevents string concatenation, and invalidates finance queries', async () => {
        const paymentsOnServer = [];
        rootApi.getPatientPayments.mockImplementation(async () => ({ data: [...paymentsOnServer] }));
        rootApi.getPatientAccountAdjustments.mockImplementation(async () => {
            const paid = paymentsOnServer.reduce((sum, p) => sum + Number(p.amount || 0), 0);
            const remaining = Math.max(0, 400 - paid);
            const credit = Math.max(0, paid - 400);
            return {
                data: {
                    data: {
                        summary: {
                            patient_id: 398,
                            gross_treatments: 400,
                            treatment_discounts: 0,
                            general_discounts: 0,
                            total_discounts: 0,
                            net_invoiced: 400,
                            gross_paid: paid,
                            refunds: 0,
                            transfers_out: 0,
                            transfers_in: 0,
                            net_paid: paid,
                            account_balance: 400 - paid,
                            outstanding_balance: remaining,
                            credit_balance: credit,
                        },
                        adjustments: [],
                    },
                },
            };
        });
        rootApi.createPayment.mockImplementation(async (payload) => {
            const created = { id: 91, ...payload, amount: Number(payload.amount), date: '2026-11-28T10:00:00Z' };
            paymentsOnServer.push(created);
            return { data: created };
        });

        const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');

        function BillingPaymentHarness() {
            const { data: payments = [] } = usePatientPayments('398', true);
            const { mutateAsync } = useCreatePayment();
            return (
                <>
                    <button
                        type="button"
                        onClick={() => mutateAsync({ patient_id: 398, amount: '150', notes: 'Cash' })}
                    >
                        record-payment-398
                    </button>
                    <PatientBilling
                        patientId="398"
                        tenantFeatures={[]}
                        history={[{ id: 1, cost: 400, discount: 0, procedure: 'Filling', date: '2026-11-28' }]}
                        payments={payments}
                    />
                </>
            );
        }

        render(
            <QueryClientProvider client={queryClient}>
                <BillingPaymentHarness />
            </QueryClientProvider>
        );

        await waitFor(() => expect(rootApi.getPatientPayments).toHaveBeenCalledWith('398'));
        const paidCard = screen.getByText('patientDetails.billing.stats.paid').parentElement;
        const remainingCard = screen.getByText('patientDetails.billing.stats.remaining').parentElement;
        await waitFor(() => {
            expect(screen.getAllByText('400').length).toBeGreaterThan(0);
            expect(within(paidCard).getByText('0')).toBeInTheDocument();
            expect(within(remainingCard).getByText('400')).toBeInTheDocument();
        });

        fireEvent.click(screen.getByRole('button', { name: 'record-payment-398' }));

        await waitFor(() => {
            expect(within(paidCard).getByText('150')).toBeInTheDocument();
        });
        expect(within(remainingCard).getByText('250')).toBeInTheDocument();
        expect(screen.queryByText('0150')).not.toBeInTheDocument();
        expect(invalidateSpy).toHaveBeenCalledWith(expect.objectContaining({ queryKey: ['patient', '398', 'payments'] }));
        expect(invalidateSpy).toHaveBeenCalledWith(expect.objectContaining({ queryKey: financeKeys.all }));
    });
});

describe('PatientBilling Component - Account Adjustments & Role Gating', () => {
    const ledgerFixture = {
        summary: {
            patient_id: 101,
            gross_treatments: 500,
            treatment_discounts: 0,
            general_discounts: 100,
            total_discounts: 100,
            net_invoiced: 400,
            gross_paid: 600,
            refunds: 50,
            transfers_out: 0,
            transfers_in: 0,
            net_paid: 550,
            account_balance: -150,
            outstanding_balance: 0,
            credit_balance: 150,
            suggested_doctor_id: 10,
        },
        adjustments: [
            {
                id: 77,
                tenant_id: 1,
                patient_id: 101,
                adjustment_type: 'general_discount',
                amount: 100,
                doctor_id: 10,
                doctor_name: 'Dr. Ali',
                counterparty_patient_id: null,
                counterparty_patient_name: null,
                transfer_group_id: null,
                date: '2026-12-01T10:00:00',
                notes: 'Loyalty discount',
                is_voided: false,
            },
        ],
    };

    beforeEach(() => {
        vi.clearAllMocks();
        mockUseTenantFeatures.mockReturnValue({ data: [] });
        rootApi.getPatientAccountAdjustments.mockResolvedValue({ data: { data: ledgerFixture } });
        installmentsApi.getPatientInstallments.mockResolvedValue({ data: { enabled: false, plans: [] } });
        rootApi.getDoctors.mockResolvedValue({
            data: { doctors: [{ id: 10, full_name: 'Dr. Ali' }] },
        });
        rootApi.getPatients.mockResolvedValue({
            data: [{ id: 101, name: 'Father' }, { id: 202, name: 'Son Patient' }],
        });
        rootApi.createPatientGeneralDiscount.mockResolvedValue({ data: { data: { id: 88 } } });
        rootApi.createPatientRefund.mockResolvedValue({ data: { data: { id: 89 } } });
        rootApi.createPatientCreditTransfer.mockResolvedValue({ data: { data: [{ id: 90 }] } });
        rootApi.voidPatientAccountAdjustment.mockResolvedValue({
            data: { data: [{ id: 77, patient_id: 101 }] },
        });
    });

    it('hides adjustment action buttons and void controls for receptionist, doctor, and accountant', async () => {
        for (const role of ['receptionist', 'doctor', 'accountant']) {
            mockAuthState.user = { role };
            const { unmount } = render(
                <PatientBilling patientId={101} tenantFeatures={[]} />,
                { wrapper: createWrapper() },
            );

            await waitFor(() => {
                expect(screen.getByTestId('credit-balance-badge')).toBeInTheDocument();
            });
            expect(screen.queryByTestId('btn-account-adjustments-menu')).not.toBeInTheDocument();
            expect(screen.queryByTestId('btn-general-discount')).not.toBeInTheDocument();
            expect(screen.queryByTestId('btn-refund')).not.toBeInTheDocument();
            expect(screen.queryByTestId('btn-credit-transfer')).not.toBeInTheDocument();

            fireEvent.click(screen.getByTestId('tab-adjustments'));
            expect(screen.getByText('Loyalty discount')).toBeInTheDocument();
            expect(screen.queryByTestId('void-adjustment-77')).not.toBeInTheDocument();
            unmount();
        }
    });

    it('allows admin and manager to submit discount, refund, transfer, and void an adjustment', async () => {
        mockAuthState.user = { role: 'manager' };

        render(<PatientBilling patientId={101} tenantFeatures={[]} />, {
            wrapper: createWrapper(),
        });

        await waitFor(() => {
            expect(screen.getByTestId('btn-account-adjustments-menu')).toBeInTheDocument();
            expect(screen.getByTestId('credit-balance-badge')).toHaveTextContent('150');
        });

        // 1. General discount submission
        fireEvent.click(screen.getByTestId('btn-account-adjustments-menu'));
        fireEvent.click(screen.getByTestId('btn-general-discount'));
        const discountDialog = screen.getByRole('dialog');
        fireEvent.change(within(discountDialog).getByLabelText('Amount'), {
            target: { value: '50' },
        });
        fireEvent.click(within(discountDialog).getByRole('button', { name: 'Save' }));
        await waitFor(() => {
            expect(rootApi.createPatientGeneralDiscount).toHaveBeenCalledWith(
                expect.objectContaining({
                    patient_id: 101,
                    amount: 50,
                    doctor_id: 10,
                }),
            );
        });

        // 1b. Refund submission
        if (!screen.queryByTestId('btn-refund')) {
            fireEvent.click(screen.getByTestId('btn-account-adjustments-menu'));
        }
        fireEvent.click(screen.getByTestId('btn-refund'));
        const refundDialog = screen.getByRole('dialog');
        fireEvent.change(within(refundDialog).getByLabelText('Amount'), {
            target: { value: '25' },
        });
        fireEvent.click(within(refundDialog).getByRole('button', { name: 'Save' }));
        await waitFor(() => {
            expect(rootApi.createPatientRefund).toHaveBeenCalledWith(
                expect.objectContaining({
                    patient_id: 101,
                    amount: 25,
                    doctor_id: 10,
                }),
            );
        });

        // 2. Credit transfer submission
        if (!screen.queryByTestId('btn-credit-transfer')) {
            fireEvent.click(screen.getByTestId('btn-account-adjustments-menu'));
        }
        fireEvent.click(screen.getByTestId('btn-credit-transfer'));
        const transferDialog = screen.getByRole('dialog');
        await waitFor(() => {
            expect(within(transferDialog).getByText('Son Patient')).toBeInTheDocument();
        });
        fireEvent.change(
            within(transferDialog).getByLabelText('Destination Patient (Recipient)'),
            { target: { value: '202' } },
        );
        fireEvent.change(within(transferDialog).getByLabelText('Amount'), {
            target: { value: '100' },
        });
        fireEvent.click(within(transferDialog).getByRole('button', { name: 'Save' }));
        await waitFor(() => {
            expect(rootApi.createPatientCreditTransfer).toHaveBeenCalledWith(
                expect.objectContaining({
                    source_patient_id: 101,
                    destination_patient_id: 202,
                    amount: 100,
                }),
            );
        });

        // 3. Void via modal confirmation
        fireEvent.click(screen.getByTestId('tab-adjustments'));
        fireEvent.click(screen.getByTestId('void-adjustment-77'));
        const voidDialog = screen.getByRole('dialog');
        fireEvent.change(within(voidDialog).getByLabelText('Void Reason (Optional)'), {
            target: { value: 'Duplicate' },
        });
        fireEvent.click(within(voidDialog).getByRole('button', { name: 'Void' }));
        await waitFor(() => {
            expect(rootApi.voidPatientAccountAdjustment).toHaveBeenCalledWith(77, 'Duplicate');
        });
    });

    it('invalidates patient installments and due installments when deleting a payment', async () => {
        rootApi.deletePayment.mockResolvedValue({ data: { deleted: true } });
        const queryClient = new QueryClient({
            defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
        });
        const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');
        let deleteMut;

        function Harness() {
            deleteMut = useDeletePayment();
            return null;
        }

        render(
            <QueryClientProvider client={queryClient}>
                <Harness />
            </QueryClientProvider>,
        );

        await deleteMut.mutateAsync({ paymentId: 757, patientId: 101 });

        expect(invalidateSpy).toHaveBeenCalledWith({
            queryKey: ['patient-installments', '101'],
        });
        expect(invalidateSpy).toHaveBeenCalledWith({
            queryKey: ['installments-due'],
        });
    });
});

describe('PatientBilling Component - BUG-01 Authoritative Summary, Restricted Clinical History & Refresh', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        mockUseTenantFeatures.mockReturnValue({ data: [] });
        installmentsApi.getPatientInstallments.mockResolvedValue({ data: { enabled: false, plans: [] } });
        rootApi.getDoctors.mockResolvedValue({
            data: { doctors: [{ id: 10, full_name: 'Dr. Ali' }] },
        });
        rootApi.getPatients.mockResolvedValue({
            data: [{ id: 101, name: 'Source Patient' }, { id: 202, name: 'Dest Patient' }],
        });
    });

    it('uses authoritative server summary for both manager and finance receptionist without clinical:read (treatment 1000, paid 250 -> remaining 750, credit 0)', async () => {
        // Hand-worked arithmetic:
        // gross_treatments = 1000, discounts = 0 -> net_invoiced = 1000
        // gross_paid = 250, refunds = 0, transfers = 0 -> net_paid = 250
        // account_balance = 1000 - 250 = 750 -> outstanding_balance = 750, credit_balance = 0
        const summary = {
            patient_id: 101,
            gross_treatments: 1000,
            treatment_discounts: 0,
            general_discounts: 0,
            total_discounts: 0,
            net_invoiced: 1000,
            gross_paid: 250,
            refunds: 0,
            transfers_out: 0,
            transfers_in: 0,
            net_paid: 250,
            account_balance: 750,
            outstanding_balance: 750,
            credit_balance: 0,
            suggested_doctor_id: 10,
        };
        rootApi.getPatientAccountAdjustments.mockResolvedValue({
            data: { data: { summary, adjustments: [] } },
        });

        // 1. Finance receptionist WITHOUT clinical:read (empty history, 1 payment of 250)
        mockAuthState.user = {
            role: 'receptionist',
            module_access: { clinical: 'none', finance: 'write' },
        };
        const { unmount } = render(
            <PatientBilling
                patientId={101}
                canViewClinical={false}
                history={[]}
                payments={[{ id: 1, receipt_number: 1, amount: 250, date: '2026-12-01', is_voided: false }]}
                onAddPayment={vi.fn()}
                tenantFeatures={[]}
            />,
            { wrapper: createWrapper() },
        );

        const totalCard = screen.getByText('patientDetails.billing.stats.total_treatments').parentElement;
        const paidCard = screen.getByText('patientDetails.billing.stats.paid').parentElement;
        const remainingCard = screen.getByText('patientDetails.billing.stats.remaining').parentElement;

        await waitFor(() => {
            expect(within(totalCard).getByText('1,000')).toBeInTheDocument();
            expect(within(paidCard).getByText('250')).toBeInTheDocument();
            expect(within(remainingCard).getByText('750')).toBeInTheDocument();
        });
        expect(screen.queryByTestId('credit-balance-badge')).not.toBeInTheDocument();

        // Receptionist sees restricted clinical notice (NOT empty state and NOT medical details)
        fireEvent.click(screen.getByRole('tab', { name: 'patientDetails.billing.tabs.invoices' }));
        expect(screen.getByTestId('billing-treatments-restricted')).toBeInTheDocument();
        expect(screen.queryByText('patientDetails.billing.empty_treatments')).not.toBeInTheDocument();
        unmount();

        // 2. Manager WITH clinical:read sees identical server totals plus treatment details
        mockAuthState.user = { role: 'manager' };
        render(
            <PatientBilling
                patientId={101}
                canViewClinical
                history={[{ id: 11, date: '2026-12-01', procedure: 'Zirconia Crown', cost: 1000, discount: 0 }]}
                payments={[{ id: 1, receipt_number: 1, amount: 250, date: '2026-12-01', is_voided: false }]}
                onAddPayment={vi.fn()}
                tenantFeatures={[]}
            />,
            { wrapper: createWrapper() },
        );

        const mgrTotalCard = screen.getByText('patientDetails.billing.stats.total_treatments').parentElement;
        const mgrPaidCard = screen.getByText('patientDetails.billing.stats.paid').parentElement;
        const mgrRemainingCard = screen.getByText('patientDetails.billing.stats.remaining').parentElement;
        await waitFor(() => {
            expect(within(mgrTotalCard).getByText('1,000')).toBeInTheDocument();
            expect(within(mgrPaidCard).getByText('250')).toBeInTheDocument();
            expect(within(mgrRemainingCard).getByText('750')).toBeInTheDocument();
        });
        expect(screen.queryByTestId('credit-balance-badge')).not.toBeInTheDocument();
        expect(screen.getByText(/Zirconia Crown/)).toBeInTheDocument();
    });

    it('uses server summary directly for invoice 1000, discount 100, paid 950 -> net 900, credit 50, remaining 0 without double-applying adjustments', async () => {
        // Hand-worked arithmetic:
        // gross_treatments = 1000, general_discounts = 100 -> net_invoiced = 900
        // gross_paid = 950 -> net_paid = 950
        // account_balance = 900 - 950 = -50 -> outstanding_balance = 0, credit_balance = 50
        mockAuthState.user = { role: 'manager' };
        rootApi.getPatientAccountAdjustments.mockResolvedValue({
            data: {
                data: {
                    summary: {
                        patient_id: 101,
                        gross_treatments: 1000,
                        treatment_discounts: 0,
                        general_discounts: 100,
                        total_discounts: 100,
                        net_invoiced: 900,
                        gross_paid: 950,
                        refunds: 0,
                        transfers_out: 0,
                        transfers_in: 0,
                        net_paid: 950,
                        account_balance: -50,
                        outstanding_balance: 0,
                        credit_balance: 50,
                        suggested_doctor_id: 10,
                    },
                    adjustments: [],
                },
            },
        });

        render(
            <PatientBilling
                patientId={101}
                canViewClinical
                history={[{ id: 1, date: '2026-12-01', procedure: 'Crown', cost: 1000, discount: 0 }]}
                payments={[{ id: 2, receipt_number: 2, date: '2026-12-01', amount: 950, is_voided: false }]}
                tenantFeatures={[]}
            />,
            { wrapper: createWrapper() },
        );

        const totalCard = screen.getByText('patientDetails.billing.stats.total_treatments').parentElement;
        const paidCard = screen.getByText('patientDetails.billing.stats.paid').parentElement;
        const remainingCard = screen.getByText('patientDetails.billing.stats.remaining').parentElement;

        await waitFor(() => {
            expect(within(totalCard).getByText('900')).toBeInTheDocument();
            expect(within(paidCard).getByText('950')).toBeInTheDocument();
            expect(within(remainingCard).getByText('0')).toBeInTheDocument();
            expect(screen.getByTestId('credit-balance-badge')).toHaveTextContent('50');
        });
    });

    it('shows error + retry and disables balance-dependent actions without showing zero or fake credit when summary fails while payments succeed', async () => {
        mockAuthState.user = { role: 'manager' };
        installmentsApi.getPatientInstallments.mockResolvedValue({
            data: { enabled: true, plans: [] },
        });
        rootApi.getPatientAccountAdjustments
            .mockRejectedValueOnce(new Error('Summary service unavailable'))
            .mockResolvedValueOnce({
                data: {
                    data: {
                        summary: {
                            patient_id: 101,
                            gross_treatments: 1000,
                            treatment_discounts: 0,
                            general_discounts: 0,
                            total_discounts: 0,
                            net_invoiced: 1000,
                            gross_paid: 250,
                            refunds: 0,
                            transfers_out: 0,
                            transfers_in: 0,
                            net_paid: 250,
                            account_balance: 750,
                            outstanding_balance: 750,
                            credit_balance: 0,
                            suggested_doctor_id: 10,
                        },
                        adjustments: [],
                    },
                },
            });

        const onAddPayment = vi.fn();
        render(
            <PatientBilling
                patientId={101}
                canViewClinical={false}
                history={[]}
                payments={[{ id: 1, receipt_number: 5, date: '2026-12-01', amount: 250, is_voided: false }]}
                onAddPayment={onAddPayment}
                tenantFeatures={[]}
            />,
            { wrapper: createWrapper() },
        );

        await waitFor(() => {
            expect(screen.getByTestId('billing-summary-error')).toBeInTheDocument();
        });

        // Never assume zero or synthesize a fake 250 credit balance from incomplete data
        expect(screen.queryByTestId('credit-balance-badge')).not.toBeInTheDocument();
        const totalCard = screen.getByText('patientDetails.billing.stats.total_treatments').parentElement;
        const paidCard = screen.getByText('patientDetails.billing.stats.paid').parentElement;
        const remainingCard = screen.getByText('patientDetails.billing.stats.remaining').parentElement;
        expect(within(totalCard).queryByText('0')).not.toBeInTheDocument();
        expect(within(paidCard).queryByText('250')).not.toBeInTheDocument();
        expect(within(remainingCard).queryByText('0')).not.toBeInTheDocument();

        // Balance-dependent actions are disabled until summary recovers
        expect(screen.getByRole('button', { name: 'patientDetails.billing.add_payment' })).toBeDisabled();
        expect(screen.getByTestId('btn-account-adjustments-menu')).toBeDisabled();
        await waitFor(() => {
            expect(screen.getByTestId('btn-split-installments')).toBeDisabled();
        });

        // Payments list still shows the loaded payment receipt
        expect(screen.getByText('#5')).toBeInTheDocument();

        // Clicking Retry recovers authoritative summary and re-enables actions
        fireEvent.click(screen.getByTestId('btn-retry-billing-summary'));
        await waitFor(() => {
            expect(screen.queryByTestId('billing-summary-error')).not.toBeInTheDocument();
            expect(within(totalCard).getByText('1,000')).toBeInTheDocument();
            expect(within(paidCard).getByText('250')).toBeInTheDocument();
            expect(within(remainingCard).getByText('750')).toBeInTheDocument();
        });
        expect(screen.getByRole('button', { name: 'patientDetails.billing.add_payment' })).not.toBeDisabled();
        expect(screen.getByTestId('btn-account-adjustments-menu')).not.toBeDisabled();
        expect(screen.getByTestId('btn-split-installments')).not.toBeDisabled();
    });

    it('refreshes server summary after collecting 75 installment following two 50 payments on 1000 treatment (paid 175, remaining 825, plan paid 75)', async () => {
        // Hand-worked arithmetic:
        // Treatment = 1000; prior regular payments = 50 + 50 = 100 -> initial net_paid = 100, remaining = 900
        // Collect 75 on installment plan -> total net_paid = 100 + 75 = 175, remaining = 1000 - 175 = 825
        // Installment plan's own paid_amount = 75.00 (remaining_amount = 925.00)
        mockAuthState.user = {
            role: 'receptionist',
            module_access: { clinical: 'none', finance: 'write' },
        };
        let collected = false;
        rootApi.getPatientAccountAdjustments.mockImplementation(async () => ({
            data: {
                data: {
                    summary: {
                        patient_id: 101,
                        gross_treatments: 1000,
                        treatment_discounts: 0,
                        general_discounts: 0,
                        total_discounts: 0,
                        net_invoiced: 1000,
                        gross_paid: collected ? 175 : 100,
                        refunds: 0,
                        transfers_out: 0,
                        transfers_in: 0,
                        net_paid: collected ? 175 : 100,
                        account_balance: collected ? 825 : 900,
                        outstanding_balance: collected ? 825 : 900,
                        credit_balance: 0,
                        suggested_doctor_id: 10,
                    },
                    adjustments: [],
                },
            },
        }));

        const buildPlan = (isCollected) => ({
            id: 55,
            title: 'Treatment Plan',
            status: 'active',
            total_amount: '1000.00',
            paid_amount: isCollected ? '75.00' : '0.00',
            remaining_amount: isCollected ? '925.00' : '1000.00',
            items: [
                {
                    id: 551,
                    sequence_no: 1,
                    due_date: '2026-12-20',
                    amount: '75.00',
                    paid_amount: isCollected ? '75.00' : '0.00',
                    remaining_amount: isCollected ? '0.00' : '75.00',
                    status: isCollected ? 'paid' : 'pending',
                },
            ],
        });

        installmentsApi.getPatientInstallments.mockImplementation(async () => ({
            data: { enabled: true, plans: [buildPlan(collected)] },
        }));
        installmentsApi.collectInstallmentPayment.mockImplementation(async () => {
            collected = true;
            return { data: { payment_id: 901, plan: buildPlan(true) } };
        });

        render(
            <PatientBilling
                patientId={101}
                canViewClinical={false}
                history={[]}
                payments={[
                    { id: 1, receipt_number: 1, amount: 50, date: '2026-12-01', is_voided: false },
                    { id: 2, receipt_number: 2, amount: 50, date: '2026-12-02', is_voided: false },
                ]}
                tenantFeatures={[]}
            />,
            { wrapper: createWrapper() },
        );

        const paidCard = screen.getByText('patientDetails.billing.stats.paid').parentElement;
        const remainingCard = screen.getByText('patientDetails.billing.stats.remaining').parentElement;

        await waitFor(() => {
            expect(within(paidCard).getByText('100')).toBeInTheDocument();
            expect(within(remainingCard).getByText('900')).toBeInTheDocument();
        });

        fireEvent.click(await screen.findByTestId('btn-collect-item-551'));
        fireEvent.click(screen.getByRole('button', { name: 'تأكيد التحصيل' }));

        await waitFor(() => {
            expect(within(paidCard).getByText('175')).toBeInTheDocument();
            expect(within(remainingCard).getByText('825')).toBeInTheDocument();
        });
        expect(screen.queryByTestId('credit-balance-badge')).not.toBeInTheDocument();
        const planCard = screen.getByTestId('installment-plan-55');
        expect(planCard).toHaveTextContent('75.00');
        expect(planCard).not.toHaveTextContent('175');
    });

    it('shows loading state and disables balance-dependent actions while summary is pending (never assumes zero)', async () => {
        mockAuthState.user = { role: 'manager' };
        installmentsApi.getPatientInstallments.mockResolvedValue({
            data: { enabled: true, plans: [] },
        });
        rootApi.getPatientAccountAdjustments.mockImplementation(() => new Promise(() => {}));

        render(
            <PatientBilling
                patientId={101}
                canViewClinical={false}
                history={[]}
                payments={[{ id: 1, receipt_number: 1, amount: 250, date: '2026-12-01', is_voided: false }]}
                onAddPayment={vi.fn()}
                tenantFeatures={[]}
            />,
            { wrapper: createWrapper() },
        );

        expect(screen.getByTestId('billing-summary-loading')).toBeInTheDocument();
        expect(screen.queryByTestId('credit-balance-badge')).not.toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'patientDetails.billing.add_payment' })).toBeDisabled();
        expect(screen.getByTestId('btn-account-adjustments-menu')).toBeDisabled();
        await waitFor(() => {
            expect(screen.getByTestId('btn-split-installments')).toBeDisabled();
        });
    });

    it('refreshes server summary without manual reload after applying general discount and does not double-apply discounts/transfers', async () => {
        // Hand-worked arithmetic:
        // Initial: gross_treatments=1000, general_discounts=0 -> net_invoiced=1000;
        //          gross_paid=500, refunds=50, transfers_in=200, transfers_out=100 -> net_paid=550;
        //          outstanding_balance=450, credit_balance=0
        // After 100 general discount: net_invoiced=900, net_paid=550, outstanding_balance=350, credit_balance=0
        mockAuthState.user = { role: 'manager' };
        let discountApplied = false;
        rootApi.getPatientAccountAdjustments.mockImplementation(async () => ({
            data: {
                data: {
                    summary: {
                        patient_id: 101,
                        gross_treatments: 1000,
                        treatment_discounts: 0,
                        general_discounts: discountApplied ? 100 : 0,
                        total_discounts: discountApplied ? 100 : 0,
                        net_invoiced: discountApplied ? 900 : 1000,
                        gross_paid: 500,
                        refunds: 50,
                        transfers_out: 100,
                        transfers_in: 200,
                        net_paid: 550,
                        account_balance: discountApplied ? 350 : 450,
                        outstanding_balance: discountApplied ? 350 : 450,
                        credit_balance: 0,
                        suggested_doctor_id: 10,
                    },
                    adjustments: [],
                },
            },
        }));
        rootApi.createPatientGeneralDiscount.mockImplementation(async () => {
            discountApplied = true;
            return { data: { data: { id: 99 } } };
        });

        render(
            <PatientBilling
                patientId={101}
                canViewClinical
                history={[{ id: 1, date: '2026-12-01', procedure: 'Crown', cost: 1000, discount: 0 }]}
                payments={[{ id: 2, receipt_number: 2, date: '2026-12-01', amount: 500, is_voided: false }]}
                tenantFeatures={[]}
            />,
            { wrapper: createWrapper() },
        );

        const totalCard = screen.getByText('patientDetails.billing.stats.total_treatments').parentElement;
        const paidCard = screen.getByText('patientDetails.billing.stats.paid').parentElement;
        const remainingCard = screen.getByText('patientDetails.billing.stats.remaining').parentElement;

        await waitFor(() => {
            expect(within(totalCard).getByText('1,000')).toBeInTheDocument();
            expect(within(paidCard).getByText('550')).toBeInTheDocument();
            expect(within(remainingCard).getByText('450')).toBeInTheDocument();
        });

        fireEvent.click(screen.getByTestId('btn-account-adjustments-menu'));
        fireEvent.click(screen.getByTestId('btn-general-discount'));
        const dialog = screen.getByRole('dialog');
        fireEvent.change(within(dialog).getByLabelText('Amount'), { target: { value: '100' } });
        fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }));

        await waitFor(() => {
            expect(within(totalCard).getByText('900')).toBeInTheDocument();
            expect(within(paidCard).getByText('550')).toBeInTheDocument();
            expect(within(remainingCard).getByText('350')).toBeInTheDocument();
        });
    });
});
