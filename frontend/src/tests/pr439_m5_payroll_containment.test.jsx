import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

import PayrollPage from '../features/finance/pages/PayrollPage';
import * as financialsApi from '../api/financials';

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key, fallback) => (typeof fallback === 'string' ? fallback : key),
        i18n: { language: 'ar' },
    }),
}));

vi.mock('../features/finance/useFinancePermissions', () => ({
    useFinancePermissions: () => ({
        canReadFinance: true,
        canWriteFinance: true,
        canConfigFinance: true,
        isAdmin: true,
        isAccountant: false,
    }),
}));

vi.mock('../api/financials', () => ({
    getSalariesStatus: vi.fn(),
    recordSalaryPayment: vi.fn(),
    reverseSalaryPayment: vi.fn(),
    updateStaffCompensation: vi.fn(),
    updateHireDate: vi.fn(),
    patchStaffCompensation: vi.fn(),
}));

function createTestQueryClient() {
    return new QueryClient({
        defaultOptions: {
            queries: { retry: false },
            mutations: { retry: false },
        },
    });
}

describe('PR-439 M.5 Payroll Physical-Deletion Containment', () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    it('financials API module removes deleteSalaryPayment and preserves reverseSalaryPayment', async () => {
        const realFinancials = await vi.importActual('../api/financials');
        expect('deleteSalaryPayment' in realFinancials).toBe(false);
        expect(realFinancials.deleteSalaryPayment).toBeUndefined();
        expect(typeof realFinancials.reverseSalaryPayment).toBe('function');
    });

    it('renders zero delete/trash actions for partial and full salary payments on desktop and mobile', async () => {
        financialsApi.getSalariesStatus.mockResolvedValue({
            data: {
                data: {
                    month: '2026-12',
                    employees: [
                        {
                            id: 21,
                            username: 'سلمى المحاسبة',
                            role: 'receptionist',
                            base_salary: 5000,
                            days_in_month: 31,
                            days_worked: 31,
                            prorated_salary: 5000,
                            payable_amount: 5000,
                            paid_amount: 5000,
                            remaining_amount: 0,
                            status: 'paid',
                            is_paid: true,
                            payment: { id: 82, amount: 3000, net_amount: 3000, is_partial: false, is_reversed: false },
                            payments: [
                                { id: 81, amount: 2000, net_amount: 2000, is_partial: true, is_reversed: false, payment_date: '2026-12-02' },
                                { id: 82, amount: 3000, net_amount: 3000, is_partial: false, is_reversed: false, payment_date: '2026-12-10' },
                            ],
                        },
                    ],
                },
            },
        });

        const { container } = render(
            <QueryClientProvider client={createTestQueryClient()}>
                <MemoryRouter initialEntries={['/finance/team/payroll?month=2026-12']}>
                    <PayrollPage />
                </MemoryRouter>
            </QueryClientProvider>,
        );

        await waitFor(() => expect(screen.getAllByText('سلمى المحاسبة').length).toBeGreaterThan(0));

        expect(screen.queryByTitle(/إلغاء الصرف|إلغاء هذه الدفعة|Cancel this payment|Void Payment/i)).toBeNull();
        expect(screen.queryByRole('button', { name: /إلغاء الصرف|إلغاء هذه الدفعة|Cancel this payment|Void Payment/i })).toBeNull();
        expect(container.querySelector('.lucide-trash-2, .lucide-trash2')).toBeNull();
        // Both installments have explicit reversal triggers on desktop.
        expect(screen.getByTestId('reverse-salary-payment-81')).toBeInTheDocument();
        expect(screen.getByTestId('reverse-salary-payment-82')).toBeInTheDocument();
        // Mobile history also exposes reversal triggers with mobile-prefixed test IDs.
        expect(screen.getByTestId('mobile-reverse-salary-payment-81')).toBeInTheDocument();
        expect(screen.getByTestId('mobile-reverse-salary-payment-82')).toBeInTheDocument();
    });

    it('never auto-reverses a partial payment; requires explicit modal confirmation with reason', async () => {
        financialsApi.reverseSalaryPayment.mockResolvedValue({ data: { success: true } });
        financialsApi.getSalariesStatus.mockResolvedValue({
            data: {
                data: {
                    month: '2026-12',
                    employees: [
                        {
                            id: 22,
                            username: 'كريم جزئي',
                            role: 'assistant',
                            base_salary: 5000,
                            days_in_month: 31,
                            days_worked: 31,
                            prorated_salary: 5000,
                            payable_amount: 5000,
                            paid_amount: 2000,
                            remaining_amount: 3000,
                            status: 'partial',
                            is_paid: false,
                            payment: { id: 83, amount: 2000, net_amount: 2000, is_partial: true, is_reversed: false },
                            payments: [
                                { id: 83, amount: 2000, net_amount: 2000, is_partial: true, is_reversed: false, payment_date: '2026-12-03' },
                            ],
                        },
                    ],
                },
            },
        });

        render(
            <QueryClientProvider client={createTestQueryClient()}>
                <MemoryRouter initialEntries={['/finance/team/payroll?month=2026-12']}>
                    <PayrollPage />
                </MemoryRouter>
            </QueryClientProvider>,
        );

        await waitFor(() => expect(screen.getByTestId('reverse-salary-payment-83')).toBeInTheDocument());
        expect(financialsApi.reverseSalaryPayment).not.toHaveBeenCalled();

        fireEvent.click(screen.getByTestId('reverse-salary-payment-83'));
        expect(screen.getByText('عكس صرف الراتب')).toBeInTheDocument();
        expect(financialsApi.reverseSalaryPayment).not.toHaveBeenCalled();

        fireEvent.change(screen.getByPlaceholderText('مثال: خطأ في المبلغ المصروف'), {
            target: { value: 'تصحيح دفعة جزئية' },
        });
        fireEvent.click(screen.getByText('تأكيد عكس الصرف'));

        await waitFor(() => {
            expect(financialsApi.reverseSalaryPayment).toHaveBeenCalledWith(83, 'تصحيح دفعة جزئية');
        });
    });

    it('supports explicit reversal of a full salary payment', async () => {
        financialsApi.reverseSalaryPayment.mockResolvedValue({ data: { success: true } });
        financialsApi.getSalariesStatus.mockResolvedValue({
            data: {
                data: {
                    month: '2026-12',
                    employees: [
                        {
                            id: 23,
                            username: 'منى كامل',
                            role: 'nurse',
                            base_salary: 5000,
                            days_in_month: 31,
                            days_worked: 31,
                            prorated_salary: 5000,
                            payable_amount: 5000,
                            paid_amount: 5000,
                            remaining_amount: 0,
                            status: 'paid',
                            is_paid: true,
                            payment: { id: 84, amount: 5000, net_amount: 5000, is_partial: false, is_reversed: false },
                            payments: [
                                { id: 84, amount: 5000, net_amount: 5000, is_partial: false, is_reversed: false, payment_date: '2026-12-05' },
                            ],
                        },
                    ],
                },
            },
        });

        render(
            <QueryClientProvider client={createTestQueryClient()}>
                <MemoryRouter initialEntries={['/finance/team/payroll?month=2026-12']}>
                    <PayrollPage />
                </MemoryRouter>
            </QueryClientProvider>,
        );

        await waitFor(() => expect(screen.getByTestId('reverse-salary-payment-84')).toBeInTheDocument());
        fireEvent.click(screen.getByTestId('reverse-salary-payment-84'));
        fireEvent.change(screen.getByPlaceholderText('مثال: خطأ في المبلغ المصروف'), {
            target: { value: 'Full undo' },
        });
        fireEvent.click(screen.getByText('تأكيد عكس الصرف'));

        await waitFor(() => {
            expect(financialsApi.reverseSalaryPayment).toHaveBeenCalledWith(84, 'Full undo');
        });
    });

    it('shows reversed badge and restores Pay action when full payment is reversed', async () => {
        financialsApi.getSalariesStatus.mockResolvedValue({
            data: {
                data: {
                    month: '2026-12',
                    employees: [
                        {
                            id: 24,
                            username: 'هالة معكوس',
                            role: 'receptionist',
                            base_salary: 5000,
                            days_in_month: 31,
                            days_worked: 31,
                            prorated_salary: 5000,
                            payable_amount: 5000,
                            paid_amount: 0,
                            remaining_amount: 5000,
                            status: 'unpaid',
                            is_paid: false,
                            payment: null,
                            payments: [
                                {
                                    id: 88,
                                    amount: 5000,
                                    net_amount: 5000,
                                    is_partial: false,
                                    is_reversed: true,
                                    reversal_reason: 'Full undo',
                                    payment_date: '2026-12-06',
                                },
                            ],
                        },
                    ],
                },
            },
        });

        render(
            <QueryClientProvider client={createTestQueryClient()}>
                <MemoryRouter initialEntries={['/finance/team/payroll?month=2026-12']}>
                    <PayrollPage />
                </MemoryRouter>
            </QueryClientProvider>,
        );

        await waitFor(() => expect(screen.getByTestId('payroll-reversed-badge-88')).toHaveTextContent('Full undo'));
        expect(screen.queryByTestId('reverse-salary-payment-88')).toBeNull();
        expect(screen.getAllByTitle('صرف الراتب').length).toBeGreaterThan(0);
    });
});
