import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import PatientDetails from './PatientDetails';
import { usePatientAccountSummary } from '@/features/patients/hooks/usePatientAccountSummary';
import { usePatientAccountAdjustments } from '@/hooks/usePatientDetails';

const {
    mockRoute,
    mockAuthState,
    mockUsePatient,
    mockUsePatientTreatments,
    mockUsePatientPayments,
    mockGetPatientAccountAdjustments,
    mockPaymentModalProps,
} = vi.hoisted(() => ({
    mockRoute: { id: '123', tab: 'billing' },
    mockAuthState: { user: { id: 10, role: 'receptionist', tenant_id: 1 } },
    mockUsePatient: vi.fn(),
    mockUsePatientTreatments: vi.fn(),
    mockUsePatientPayments: vi.fn(),
    mockGetPatientAccountAdjustments: vi.fn(),
    mockPaymentModalProps: vi.fn(),
}));

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key, fallback) => (typeof fallback === 'string' ? fallback : key),
        i18n: { language: 'en' },
    }),
}));

vi.mock('@/auth/useAuth', () => ({
    useAuth: () => ({ user: mockAuthState.user }),
}));

vi.mock('@/store/auth.store', () => {
    const fn = (selector) => (selector ? selector({ user: mockAuthState.user }) : { user: mockAuthState.user });
    fn.getState = () => ({ user: mockAuthState.user });
    fn.subscribe = vi.fn();
    return { useAuthStore: fn };
});

vi.mock('react-router-dom', async (importOriginal) => {
    const actual = await importOriginal();
    return {
        ...actual,
        useParams: () => ({ id: mockRoute.id }),
        useSearchParams: () => [new URLSearchParams({ tab: mockRoute.tab }), vi.fn()],
        useNavigate: () => vi.fn(),
    };
});

vi.mock('@/shared/context/ProceduresContext', () => ({
    useProcedures: () => ({ procedures: [], loading: false }),
}));

vi.mock('@/features/patients/modals/EditPatientModal.jsx', () => ({ default: () => null }));
vi.mock('@/features/clinical-chart/components/QuickTreatmentSheet', () => ({ default: () => null }));
vi.mock('@/shared/ui/modals/PrescriptionModal', () => ({ default: () => null }));
vi.mock('@/shared/ui/modals/PaymentModal', () => ({
    default: (props) => {
        mockPaymentModalProps(props);
        return props.isOpen ? (
            <div
                data-testid="mock-payment-modal"
                data-remaining-balance={String(props.remainingBalance)}
                data-balance-unavailable={String(props.balanceUnavailable)}
            >
                remaining:{String(props.remainingBalance)}
            </div>
        ) : null;
    },
}));

vi.mock('@/api', async (importOriginal) => {
    const actual = await importOriginal();
    return {
        ...actual,
        getPatientAccountAdjustments: (...args) => mockGetPatientAccountAdjustments(...args),
    };
});

vi.mock('@/api/installments', () => ({
    getPatientInstallments: vi.fn().mockResolvedValue({ data: { enabled: false, plans: [] } }),
    createInstallmentPlan: vi.fn(),
    collectInstallmentPayment: vi.fn(),
    cancelInstallmentPlan: vi.fn(),
}));

vi.mock('@/hooks/usePatientDetails', async (importOriginal) => {
    const actual = await importOriginal();
    return {
        ...actual,
        usePatient: (...args) => mockUsePatient(...args),
        usePatientTeeth: () => ({ data: {}, isLoading: false, refetch: vi.fn() }),
        usePatientClinicalWorkspace: () => ({ data: null, isLoading: false, isError: false, error: null, refetch: vi.fn() }),
        usePatientTreatments: (...args) => mockUsePatientTreatments(...args),
        usePatientPayments: (...args) => mockUsePatientPayments(...args),
        usePatientAttachments: () => ({ data: [], isLoading: false, refetch: vi.fn(), isPollingStalled: false }),
        usePatientLabOrders: () => ({ data: [], isLoading: false }),
        usePatientClinicalAttachmentLinks: () => ({ data: [], isLoading: false, refetch: vi.fn() }),
        useCreateClinicalAttachmentLink: () => ({ mutateAsync: vi.fn(), isPending: false }),
        useDeleteClinicalAttachmentLink: () => ({ mutateAsync: vi.fn(), isPending: false }),
        useTenantFeatures: () => ({ data: [], isLoading: false, refetch: vi.fn() }),
        usePatientClinicalPlans: () => ({ data: [], isLoading: false }),
        useActiveCareSession: () => ({ data: null, isLoading: false, refetch: vi.fn() }),
        useResumableCareSession: () => ({ data: { has_resumable: false, items: [] }, isLoading: false, refetch: vi.fn() }),
        useStartCareSession: () => ({ mutateAsync: vi.fn(), isPending: false }),
        useFinishCareSession: () => ({ mutateAsync: vi.fn(), isPending: false }),
        useTransitionCareSession: () => ({ mutateAsync: vi.fn(), isPending: false }),
        useUpdateCareSessionStep: () => ({ mutateAsync: vi.fn(), isPending: false }),
        useApplyCareSessionTemplate: () => ({ mutateAsync: vi.fn(), isPending: false }),
        useRecordCareObservation: () => ({ mutateAsync: vi.fn(), isPending: false }),
    };
});

function renderPage() {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const rendered = render(
        <QueryClientProvider client={qc}>
            <MemoryRouter>
                <PatientDetails />
            </MemoryRouter>
        </QueryClientProvider>,
    );
    return { ...rendered, queryClient: qc };
}

describe('PatientDetails BUG-01 Billing Permissions, Treatment Fetch Guard & Summary Balance', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        mockRoute.id = '123';
        mockRoute.tab = 'billing';
        mockUsePatient.mockReturnValue({
            data: { id: 123, name: 'Synthetic Billing Patient', clinic_file_number: 42 },
            isLoading: false,
            isError: false,
            error: null,
            refetch: vi.fn(),
        });
        mockUsePatientTreatments.mockReturnValue({ data: [], isLoading: false, refetch: vi.fn() });
        mockUsePatientPayments.mockReturnValue({
            data: [{ id: 1, receipt_number: 1, amount: 250, date: '2026-12-01', is_voided: false }],
            isLoading: false,
        });
        mockGetPatientAccountAdjustments.mockResolvedValue({
            data: {
                data: {
                    summary: {
                        patient_id: 123,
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
                    },
                    adjustments: [],
                },
            },
        });
    });

    it('does not fetch treatments when clinical:read is absent, displays server summary 1000/250/750/0, and feeds 750 to PaymentModal', async () => {
        mockAuthState.user = {
            id: 10,
            role: 'receptionist',
            tenant_id: 1,
            module_access: { clinical: 'none', finance: 'write', labs: 'none' },
            effective_permissions: ['patient:read', 'finance:receivable:read', 'finance:payment:read', 'finance:payment:create'],
        };

        renderPage();

        await waitFor(() => {
            expect(mockGetPatientAccountAdjustments).toHaveBeenCalledWith('123', false);
        });

        // Treatments query MUST stay disabled whenever clinical:read is absent
        for (const call of mockUsePatientTreatments.mock.calls) {
            expect(call[1]).toBe(false);
        }

        const totalCard = (await screen.findByText('patientDetails.billing.stats.total_treatments')).parentElement;
        const paidCard = screen.getByText('patientDetails.billing.stats.paid').parentElement;
        const remainingCard = screen.getByText('patientDetails.billing.stats.remaining').parentElement;
        await waitFor(() => {
            expect(within(totalCard).getByText('1,000')).toBeInTheDocument();
            expect(within(paidCard).getByText('250')).toBeInTheDocument();
            expect(within(remainingCard).getByText('750')).toBeInTheDocument();
        });
        expect(screen.queryByTestId('credit-balance-badge')).not.toBeInTheDocument();

        // Opening PaymentModal passes the authoritative server outstanding_balance (750)
        fireEvent.click(screen.getByRole('button', { name: 'patientDetails.billing.add_payment' }));
        const modal = screen.getByTestId('mock-payment-modal');
        expect(modal).toHaveAttribute('data-remaining-balance', '750');
        expect(modal).toHaveAttribute('data-balance-unavailable', 'false');
    });

    it('never falls back to stale patient outstanding in PaymentModal when summary is lost, passes balanceUnavailable=true, and keeps modal open for figures recovery', async () => {
        mockAuthState.user = {
            id: 10,
            role: 'receptionist',
            tenant_id: 1,
            module_access: { clinical: 'none', finance: 'write', labs: 'none' },
            effective_permissions: ['patient:read', 'finance:receivable:read', 'finance:payment:read', 'finance:payment:create'],
        };
        mockUsePatient.mockReturnValue({
            data: {
                id: 123,
                name: 'Synthetic Billing Patient',
                clinic_file_number: 42,
                all_time_outstanding: 999,
                outstanding_balance: 888,
            },
            isLoading: false,
            isError: false,
            error: null,
            refetch: vi.fn(),
        });

        const { queryClient } = renderPage();

        await waitFor(() => {
            expect(screen.getByRole('button', { name: 'patientDetails.billing.add_payment' })).not.toBeDisabled();
        });

        fireEvent.click(screen.getByRole('button', { name: 'patientDetails.billing.add_payment' }));
        expect(screen.getByTestId('mock-payment-modal')).toHaveAttribute('data-remaining-balance', '750');
        expect(screen.getByTestId('mock-payment-modal')).toHaveAttribute('data-balance-unavailable', 'false');

        // Summary becomes unavailable (e.g. post-commit refresh failure) while PaymentModal is open.
        mockGetPatientAccountAdjustments.mockRejectedValueOnce(new Error('Summary service unavailable'));
        await act(async () => {
            await queryClient.invalidateQueries({ queryKey: ['patient', '123', 'adjustments'] });
        });

        // Modal MUST stay open for figures recovery, NEVER fall back to stale patient 999/888, and mark balanceUnavailable=true.
        await waitFor(() => {
            const modal = screen.getByTestId('mock-payment-modal');
            expect(modal).toHaveAttribute('data-remaining-balance', 'null');
            expect(modal).toHaveAttribute('data-balance-unavailable', 'true');
        });

        // Recovering the authoritative summary restores balance and clears balanceUnavailable.
        mockGetPatientAccountAdjustments.mockResolvedValueOnce({
            data: {
                data: {
                    summary: {
                        patient_id: 123,
                        gross_treatments: 1000,
                        treatment_discounts: 0,
                        general_discounts: 0,
                        total_discounts: 0,
                        net_invoiced: 1000,
                        gross_paid: 500,
                        refunds: 0,
                        transfers_out: 0,
                        transfers_in: 0,
                        net_paid: 500,
                        account_balance: 500,
                        outstanding_balance: 500,
                        credit_balance: 0,
                    },
                    adjustments: [],
                },
            },
        });
        await act(async () => {
            await queryClient.invalidateQueries({ queryKey: ['patient', '123', 'adjustments'] });
        });

        await waitFor(() => {
            const modal = screen.getByTestId('mock-payment-modal');
            expect(modal).toHaveAttribute('data-remaining-balance', '500');
            expect(modal).toHaveAttribute('data-balance-unavailable', 'false');
        });
    });

    it('shares a single query hook implementation between usePatientAccountAdjustments and usePatientAccountSummary', () => {
        expect(usePatientAccountAdjustments).toBe(usePatientAccountSummary);
    });

    it('does not fetch summary or payments and hides billing tab for a user without financial permission', async () => {
        mockAuthState.user = {
            id: 11,
            role: 'doctor',
            tenant_id: 1,
            module_access: { clinical: 'write', finance: 'none', labs: 'none' },
            effective_permissions: ['patient:read', 'clinical:read', 'clinical:write'],
        };

        renderPage();

        expect(screen.queryByRole('tab', { name: 'patients.tabs.billing' })).not.toBeInTheDocument();
        expect(mockGetPatientAccountAdjustments).not.toHaveBeenCalled();
        for (const call of mockUsePatientPayments.mock.calls) {
            expect(call[1]).toBe(false);
        }
    });

    it('blocks clinical access when explicit effective_permissions omit clinical:read even if clinical module is writable', async () => {
        mockRoute.tab = 'chart';
        mockAuthState.user = {
            id: 12,
            role: 'doctor',
            tenant_id: 1,
            module_access: { clinical: 'write', finance: 'none', labs: 'none' },
            effective_permissions: ['patient:read', 'clinical:write'],
        };

        renderPage();

        expect(screen.queryByRole('tab', { name: 'patients.tabs.chart' })).not.toBeInTheDocument();
        expect(screen.queryByRole('tab', { name: 'patients.tabs.history' })).not.toBeInTheDocument();
        await waitFor(() => expect(mockUsePatientTreatments).toHaveBeenCalled());
        for (const call of mockUsePatientTreatments.mock.calls) {
            expect(call[1]).toBe(false);
        }
    });

    it('keeps legacy doctor clinical:write access when effective_permissions is absent and module_access allows clinical', async () => {
        mockRoute.tab = 'chart';
        mockAuthState.user = {
            id: 13,
            role: 'doctor',
            tenant_id: 1,
            permissions: ['clinical:write'],
        };

        renderPage();

        expect(screen.getByRole('tab', { name: 'patients.tabs.chart' })).toBeInTheDocument();
        expect(screen.getByRole('tab', { name: 'patients.tabs.history' })).toBeInTheDocument();
        await waitFor(() => {
            expect(mockUsePatientTreatments.mock.calls.some((call) => call[1] === true)).toBe(true);
        });
    });

    it('still blocks legacy doctor clinical:write when module_access explicitly denies clinical', async () => {
        mockRoute.tab = 'chart';
        mockAuthState.user = {
            id: 14,
            role: 'doctor',
            tenant_id: 1,
            permissions: ['clinical:write'],
            module_access: { clinical: 'none', finance: 'none', labs: 'none' },
        };

        renderPage();

        expect(screen.queryByRole('tab', { name: 'patients.tabs.chart' })).not.toBeInTheDocument();
        expect(screen.queryByRole('tab', { name: 'patients.tabs.history' })).not.toBeInTheDocument();
        await waitFor(() => expect(mockUsePatientTreatments).toHaveBeenCalled());
        for (const call of mockUsePatientTreatments.mock.calls) {
            expect(call[1]).toBe(false);
        }
    });

    it('blocks patient details and summary requests when another clinic user receives 404/403', () => {
        mockAuthState.user = {
            id: 99,
            role: 'admin',
            tenant_id: 2,
        };
        mockUsePatient.mockReturnValue({
            data: undefined,
            isLoading: false,
            isError: true,
            error: { response: { status: 404, data: { detail: 'Patient not found' } } },
            refetch: vi.fn(),
        });

        renderPage();

        expect(screen.getByTestId('patient-identity-error')).toBeInTheDocument();
        expect(mockGetPatientAccountAdjustments).not.toHaveBeenCalled();
        expect(mockUsePatientTreatments).not.toHaveBeenCalled();
        expect(mockUsePatientPayments).not.toHaveBeenCalled();
    });
});
