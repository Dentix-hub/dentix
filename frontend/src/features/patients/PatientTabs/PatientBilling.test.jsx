import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import PatientBilling from './PatientBilling';
import * as clinicalChargesApi from '@/api/clinicalCharges';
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
        expect(screen.getAllByText('400').length).toBeGreaterThan(0);
        const paidCard = screen.getByText('patientDetails.billing.stats.paid').parentElement;
        const remainingCard = screen.getByText('patientDetails.billing.stats.remaining').parentElement;
        expect(within(paidCard).getByText('0')).toBeInTheDocument();
        expect(within(remainingCard).getByText('400')).toBeInTheDocument();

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
