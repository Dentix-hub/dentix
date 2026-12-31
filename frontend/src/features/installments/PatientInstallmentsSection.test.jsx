import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import PatientInstallmentsSection from './PatientInstallmentsSection';

const mockGetPatientInstallments = vi.fn();
const mockCreateInstallmentPlan = vi.fn();
const mockCollectInstallmentPayment = vi.fn();
const mockCancelInstallmentPlan = vi.fn();

vi.mock('@/api/installments', () => ({
    getPatientInstallments: (...args) => mockGetPatientInstallments(...args),
    createInstallmentPlan: (...args) => mockCreateInstallmentPlan(...args),
    collectInstallmentPayment: (...args) => mockCollectInstallmentPayment(...args),
    cancelInstallmentPlan: (...args) => mockCancelInstallmentPlan(...args),
}));

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key, fallback) => (typeof fallback === 'string' ? fallback : key),
    }),
}));

const renderWithClient = (ui) => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
};

describe('PatientInstallmentsSection', () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    it('renders nothing when installments flag is disabled', async () => {
        mockGetPatientInstallments.mockResolvedValue({ data: { enabled: false, plans: [] } });
        renderWithClient(<PatientInstallmentsSection patientId={5} defaultTotal={1000} />);
        await waitFor(() => expect(mockGetPatientInstallments).toHaveBeenCalledWith(5));
        expect(screen.queryByTestId('patient-installments-section')).not.toBeInTheDocument();
    });

    it('renders schedule, refund notice, and triggers collect modal', async () => {
        mockGetPatientInstallments.mockResolvedValue({
            data: {
                enabled: true,
                plans: [
                    {
                        id: 10,
                        title: 'Implant Plan',
                        status: 'active',
                        total_amount: '1000.00',
                        paid_amount: '0.00',
                        remaining_amount: '1000.00',
                        items: [
                            {
                                id: 101,
                                sequence_no: 1,
                                due_date: '2026-12-10',
                                amount: '500.00',
                                paid_amount: '0.00',
                                remaining_amount: '500.00',
                                status: 'overdue',
                            },
                            {
                                id: 102,
                                sequence_no: 2,
                                due_date: '2027-01-10',
                                amount: '500.00',
                                paid_amount: '0.00',
                                remaining_amount: '500.00',
                                status: 'pending',
                            },
                        ],
                    },
                ],
            },
        });
        mockCollectInstallmentPayment.mockResolvedValue({ data: { payment_id: 77 } });

        renderWithClient(<PatientInstallmentsSection patientId={5} defaultTotal={1000} />);

        expect(await screen.findByTestId('patient-installments-section')).toBeInTheDocument();
        expect(screen.getByTestId('installments-refund-notice')).toHaveTextContent('المرتجعات');
        expect(screen.getByTestId('installment-item-101')).toBeInTheDocument();

        fireEvent.click(screen.getByTestId('btn-collect-item-101'));
        fireEvent.click(screen.getByRole('button', { name: 'تأكيد التحصيل' }));

        await waitFor(() => {
            expect(mockCollectInstallmentPayment).toHaveBeenCalledWith(10, expect.objectContaining({
                amount: '500.00',
                allocations: [{ installment_item_id: 101, amount: '500.00' }],
            }));
        });
    });

    it('immediately updates plan status in cache on cancel without waiting for refetch', async () => {
        mockGetPatientInstallments.mockResolvedValueOnce({
            data: {
                enabled: true,
                plans: [
                    {
                        id: 12,
                        title: 'Ortho Plan',
                        status: 'active',
                        total_amount: '2000.00',
                        paid_amount: '500.00',
                        remaining_amount: '1500.00',
                        items: [
                            {
                                id: 201,
                                sequence_no: 1,
                                due_date: '2026-12-21',
                                amount: '500.00',
                                paid_amount: '500.00',
                                remaining_amount: '0.00',
                                status: 'paid',
                            },
                            {
                                id: 202,
                                sequence_no: 2,
                                due_date: '2027-01-21',
                                amount: '1500.00',
                                paid_amount: '0.00',
                                remaining_amount: '1500.00',
                                status: 'pending',
                            },
                        ],
                    },
                ],
            },
        });
        // Keep subsequent background refetch pending to prove immediate cache patch.
        mockGetPatientInstallments.mockImplementation(() => new Promise(() => {}));
        mockCancelInstallmentPlan.mockResolvedValue({
            id: 12,
            title: 'Ortho Plan',
            status: 'cancelled',
            total_amount: '2000.00',
            paid_amount: '500.00',
            remaining_amount: '1500.00',
            items: [
                {
                    id: 201,
                    sequence_no: 1,
                    due_date: '2026-12-21',
                    amount: '500.00',
                    paid_amount: '500.00',
                    remaining_amount: '0.00',
                    status: 'paid',
                },
                {
                    id: 202,
                    sequence_no: 2,
                    due_date: '2027-01-21',
                    amount: '1500.00',
                    paid_amount: '0.00',
                    remaining_amount: '1500.00',
                    status: 'cancelled',
                },
            ],
        });

        renderWithClient(<PatientInstallmentsSection patientId={5} defaultTotal={2000} />);
        expect(await screen.findByTestId('installment-plan-12')).toBeInTheDocument();

        fireEvent.click(screen.getByRole('button', { name: 'إلغاء الخطة' }));
        const dialog = await screen.findByRole('dialog');
        expect(within(dialog).getByText('تأكيد إلغاء خطة الأقساط')).toBeInTheDocument();
        expect(mockCancelInstallmentPlan).not.toHaveBeenCalled();

        fireEvent.click(within(dialog).getByRole('button', { name: 'إلغاء الخطة' }));

        await waitFor(() => {
            expect(screen.queryByRole('button', { name: 'إلغاء الخطة' })).not.toBeInTheDocument();
        });
        expect(screen.getByTestId('installment-plan-12')).toHaveTextContent('cancelled');
    });

    it('collapses pre-existing cancelled plans by default and expands on toggle', async () => {
        mockGetPatientInstallments.mockResolvedValueOnce({
            data: {
                enabled: true,
                plans: [
                    {
                        id: 21,
                        title: 'Active Plan',
                        status: 'active',
                        total_amount: '1000.00',
                        paid_amount: '0.00',
                        remaining_amount: '1000.00',
                        items: [],
                    },
                    {
                        id: 22,
                        title: 'Old Cancelled Plan',
                        status: 'cancelled',
                        total_amount: '500.00',
                        paid_amount: '0.00',
                        remaining_amount: '500.00',
                        items: [],
                    },
                ],
            },
        });

        renderWithClient(<PatientInstallmentsSection patientId={5} defaultTotal={1000} />);
        expect(await screen.findByTestId('installment-plan-21')).toBeInTheDocument();
        expect(screen.queryByTestId('installment-plan-22')).not.toBeInTheDocument();

        const toggleBtn = screen.getByTestId('toggle-cancelled-installments');
        expect(toggleBtn).toHaveAttribute('aria-expanded', 'false');
        fireEvent.click(toggleBtn);
        expect(toggleBtn).toHaveAttribute('aria-expanded', 'true');
        expect(screen.getByTestId('installment-plan-22')).toBeInTheDocument();
    });

    it('invalidates normalized patient adjustments and payments queries on installment collection and disables split when balance is untrusted', async () => {
        mockGetPatientInstallments.mockResolvedValue({
            data: {
                enabled: true,
                plans: [
                    {
                        id: 30,
                        title: 'Plan 30',
                        status: 'active',
                        total_amount: '1000.00',
                        paid_amount: '0.00',
                        remaining_amount: '1000.00',
                        items: [
                            {
                                id: 301,
                                sequence_no: 1,
                                due_date: '2026-12-20',
                                amount: '75.00',
                                paid_amount: '0.00',
                                remaining_amount: '75.00',
                                status: 'pending',
                            },
                        ],
                    },
                ],
            },
        });
        mockCollectInstallmentPayment.mockResolvedValue({ data: { payment_id: 99 } });

        const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        const invalidateSpy = vi.spyOn(qc, 'invalidateQueries');

        render(
            <QueryClientProvider client={qc}>
                <PatientInstallmentsSection patientId={5} defaultTotal={1000} disableCreatePlan />
            </QueryClientProvider>,
        );

        expect(await screen.findByTestId('btn-split-installments')).toBeDisabled();

        fireEvent.click(screen.getByTestId('btn-collect-item-301'));
        fireEvent.click(screen.getByRole('button', { name: 'تأكيد التحصيل' }));

        await waitFor(() => {
            expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['patient', '5', 'adjustments'] });
            expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['patient', 5, 'adjustments'] });
            expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['patient', '5', 'payments'] });
            expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['patient', 5, 'payments'] });
        });
    });
});
