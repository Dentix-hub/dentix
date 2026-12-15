import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

import PayrollPage from '../features/finance/pages/PayrollPage';
import MonthPicker from '../features/finance/payroll/components/MonthPicker';
import SalaryPaymentDrawer from '../features/finance/payroll/components/SalaryPaymentDrawer';
import StaffSettingsDrawer from '../features/finance/payroll/components/StaffSettingsDrawer';
import * as financialsApi from '../api/financials';

// Mock react-i18next
vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key, fallback) => (typeof fallback === 'string' ? fallback : key),
        i18n: { language: 'ar' },
    }),
}));

// Mock permissions hook
vi.mock('../features/finance/useFinancePermissions', () => ({
    useFinancePermissions: () => ({
        canReadFinance: true,
        canWriteFinance: true,
        canConfigFinance: true,
        isAdmin: true,
        isAccountant: false,
    }),
}));

// Mock financials APIs
vi.mock('../api/financials', () => ({
    getSalariesStatus: vi.fn(),
    recordSalaryPayment: vi.fn(),
    reverseSalaryPayment: vi.fn(),
    deleteSalaryPayment: vi.fn(),
    updateStaffCompensation: vi.fn(),
    updateHireDate: vi.fn(),
    patchStaffCompensation: vi.fn(),
}));

function createTestQueryClient() {
    return new QueryClient({
        defaultOptions: {
            queries: { retry: false },
        },
    });
}

describe('Finance Payroll V2', () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    describe('<PayrollPage />', () => {
        it('renders monthly payroll summary cards, employee list, and status badges', async () => {
            financialsApi.getSalariesStatus.mockResolvedValue({
                data: {
                    data: {
                        month: '2026-08',
                        employees: [
                            {
                                id: 1,
                                username: 'أحمد محمود',
                                role: 'receptionist',
                                base_salary: 5000,
                                days_in_month: 31,
                                is_new_this_month: false,
                                days_worked: 31,
                                prorated_salary: 5000,
                                hire_date: '2025-01-01',
                                payment: {
                                    id: 10,
                                    amount: 5000,
                                    payment_date: '2026-08-01',
                                    is_partial: false,
                                    notes: 'راتب شهر أغسطس',
                                },
                                is_paid: true,
                            },
                            {
                                id: 2,
                                username: 'مروة علي',
                                role: 'nurse',
                                base_salary: 4000,
                                days_in_month: 31,
                                is_new_this_month: true,
                                days_worked: 15,
                                prorated_salary: 1935.48,
                                hire_date: '2026-08-17',
                                payment: null,
                                is_paid: false,
                            },
                        ],
                    },
                },
            });

            const queryClient = createTestQueryClient();

            render(
                <QueryClientProvider client={queryClient}>
                    <MemoryRouter initialEntries={['/finance/compensation/payroll?month=2026-08']}>
                        <PayrollPage />
                    </MemoryRouter>
                </QueryClientProvider>
            );

            await waitFor(() => {
                expect(screen.getByText('إجمالي الرواتب المستحقة')).toBeDefined();
                expect(screen.getAllByText('أحمد محمود').length).toBeGreaterThan(0);
                expect(screen.getAllByText('مروة علي').length).toBeGreaterThan(0);
            });

            expect(screen.getAllByText('مسدد بالكامل').length).toBeGreaterThan(0);
            expect(screen.getAllByText('غير مسدد').length).toBeGreaterThan(0);
        });

        it('uses cumulative paid and remaining amounts in the mobile payroll card', async () => {
            financialsApi.getSalariesStatus.mockResolvedValue({
                data: {
                    data: {
                        employees: [{
                            id: 3,
                            username: 'موظف متعدد الدفعات',
                            role: 'assistant',
                            prorated_salary: 5000,
                            payable_amount: 5000,
                            paid_amount: 5000,
                            remaining_amount: 0,
                            status: 'paid',
                            payment: { id: 12, amount: 3000, is_partial: false },
                        }],
                    },
                },
            });

            render(
                <QueryClientProvider client={createTestQueryClient()}>
                    <MemoryRouter initialEntries={['/finance/compensation/payroll?month=2026-08']}>
                        <PayrollPage />
                    </MemoryRouter>
                </QueryClientProvider>
            );

            await waitFor(() => expect(screen.getAllByText('موظف متعدد الدفعات').length).toBeGreaterThan(0));
            expect(screen.getAllByLabelText('5000 EGP').length).toBeGreaterThan(1);
            expect(screen.queryByLabelText('3000 EGP')).toBeNull();
        });
    });

    describe('<MonthPicker />', () => {
        it('navigates to previous and next month correctly', () => {
            const onChange = vi.fn();
            render(<MonthPicker month="2026-08" onChange={onChange} />);

            const prevBtn = screen.getByTitle('الشهر السابق');
            fireEvent.click(prevBtn);
            expect(onChange).toHaveBeenCalledWith('2026-07');

            const nextBtn = screen.getByTitle('الشهر التالي');
            fireEvent.click(nextBtn);
            expect(onChange).toHaveBeenCalledWith('2026-09');
        });
    });

    describe('<SalaryPaymentDrawer />', () => {
        it('submits salary payment payload with partial flag and notes', async () => {
            const onSave = vi.fn().mockResolvedValue({});
            const onClose = vi.fn();

            const employee = {
                id: 2,
                username: 'مروة علي',
                role: 'nurse',
                prorated_salary: 4000,
                days_worked: 30,
                payment: null,
            };

            render(
                <SalaryPaymentDrawer
                    employee={employee}
                    month="2026-08"
                    isOpen={true}
                    onClose={onClose}
                    onSave={onSave}
                    isSaving={false}
                />
            );

            expect(screen.getByText('صرف راتب الموظف')).toBeDefined();
            expect(screen.getByText(/مروة علي/)).toBeDefined();

            const amountInput = screen.getByDisplayValue('4000');
            fireEvent.change(amountInput, { target: { value: '2000' } });

            const partialCheckbox = screen.getByLabelText(/دفعة جزئية/);
            fireEvent.click(partialCheckbox);

            const notesInput = screen.getByPlaceholderText(/سلفة، مكافأة/);
            fireEvent.change(notesInput, { target: { value: 'سلفة منتصف الشهر' } });

            const confirmBtn = screen.getByText('تأكيد تسجيل الصرف');
            fireEvent.click(confirmBtn);

            await waitFor(() => {
                expect(onSave).toHaveBeenCalledWith({
                    userId: 2,
                    amount: 2000,
                    isPartial: true,
                    daysWorked: 30,
                    notes: 'سلفة منتصف الشهر',
                });
            });
        });
    });

    describe('<StaffSettingsDrawer />', () => {
        it('submits updated salary and hire date rules when configured', async () => {
            const onSave = vi.fn().mockResolvedValue({});
            const onClose = vi.fn();

            const employee = {
                id: 2,
                username: 'مروة علي',
                role: 'nurse',
                base_salary: 4000,
                hire_date: '2026-01-15',
            };

            render(
                <StaffSettingsDrawer
                    employee={employee}
                    isOpen={true}
                    onClose={onClose}
                    onSave={onSave}
                    isSaving={false}
                />
            );

            expect(screen.getByText('قواعد راتب الموظف')).toBeDefined();
            expect(screen.getByText(/مروة علي/)).toBeDefined();

            const salaryInput = screen.getByDisplayValue('4000');
            fireEvent.change(salaryInput, { target: { value: '5500' } });

            const saveBtn = screen.getByText('حفظ التعديلات');
            fireEvent.click(saveBtn);

            await waitFor(() => {
                expect(onSave).toHaveBeenCalledWith({
                    userId: 2,
                    salary: 5500,
                    hireDate: '2026-01-15',
                });
            });
        });
    });

    describe('Mid-month salary proration clarity (2000 -> 1,600)', () => {
        it('shows hire date and proration formula on PayrollPage and SalaryPaymentDrawer', async () => {
            const proratedEmployee = {
                id: 9,
                username: 'سارة حسن',
                role: 'receptionist',
                base_salary: 2000,
                days_in_month: 30,
                is_new_this_month: true,
                days_worked: 24,
                prorated_salary: 1600,
                payable_amount: 1600,
                paid_amount: 0,
                remaining_amount: 1600,
                hire_date: '2026-08-07',
                payment: null,
                is_paid: false,
            };

            financialsApi.getSalariesStatus.mockResolvedValue({
                data: {
                    data: {
                        month: '2026-08',
                        employees: [proratedEmployee],
                    },
                },
            });

            render(
                <QueryClientProvider client={createTestQueryClient()}>
                    <MemoryRouter initialEntries={['/finance/compensation/payroll?month=2026-08']}>
                        <PayrollPage />
                    </MemoryRouter>
                </QueryClientProvider>
            );

            await waitFor(() => expect(screen.getAllByText('سارة حسن').length).toBeGreaterThan(0));
            expect(screen.getByTestId('payroll-proration-formula')).toHaveTextContent('2,000 × 24 / 30');
            expect(screen.getByTestId('mobile-payroll-proration-info')).toHaveTextContent('2026-08-07');

            render(
                <SalaryPaymentDrawer
                    employee={proratedEmployee}
                    month="2026-08"
                    isOpen={true}
                    onClose={vi.fn()}
                    onSave={vi.fn()}
                    isSaving={false}
                />
            );

            expect(screen.getByTestId('salary-drawer-proration-breakdown')).toHaveTextContent('2026-08-07');
            expect(screen.getByTestId('salary-drawer-proration-breakdown')).toHaveTextContent('2,000 × 24 / 30');
        });
    });

    describe('PR-4C salary adjustments and non-destructive reversal', () => {
        it('computes net_amount live and submits adjustments from SalaryPaymentDrawer', async () => {
            const onSave = vi.fn().mockResolvedValue({});
            const employee = {
                id: 14,
                username: 'أحمد فني',
                role: 'assistant',
                prorated_salary: 3000,
                days_worked: 30,
                payment: null,
            };

            render(
                <SalaryPaymentDrawer
                    employee={employee}
                    month="2026-08"
                    isOpen={true}
                    onClose={vi.fn()}
                    onSave={onSave}
                    isSaving={false}
                />
            );

            fireEvent.change(screen.getByLabelText('بدلات'), { target: { value: '300' } });
            fireEvent.change(screen.getByLabelText('مكافآت'), { target: { value: '200' } });
            fireEvent.change(screen.getByLabelText('إضافي'), { target: { value: '100' } });
            fireEvent.change(screen.getByLabelText('خصومات'), { target: { value: '150' } });

            expect(screen.getByTestId('salary-drawer-net-preview')).toBeInTheDocument();
            fireEvent.click(screen.getByText('تأكيد تسجيل الصرف'));

            await waitFor(() => {
                expect(onSave).toHaveBeenCalledWith(
                    expect.objectContaining({
                        userId: 14,
                        amount: 3000,
                        allowances: 300,
                        bonuses: 200,
                        overtime: 100,
                        deductions: 150,
                    }),
                );
            });
        });

        it('triggers non-destructive reversal modal and renders reversed badge', async () => {
            financialsApi.reverseSalaryPayment.mockResolvedValue({ data: { success: true } });
            financialsApi.getSalariesStatus.mockResolvedValue({
                data: {
                    data: {
                        month: '2026-08',
                        employees: [
                            {
                                id: 15,
                                username: 'ندى حسن',
                                role: 'nurse',
                                base_salary: 4000,
                                days_in_month: 30,
                                days_worked: 30,
                                prorated_salary: 4000,
                                payable_amount: 4000,
                                paid_amount: 2000,
                                remaining_amount: 2000,
                                status: 'partial',
                                payment: { id: 77, amount: 2000, net_amount: 2000, is_partial: true },
                                payments: [
                                    { id: 77, amount: 2000, net_amount: 2000, is_partial: true, is_reversed: false, payment_date: '2026-08-10' },
                                    { id: 76, amount: 1000, net_amount: 1000, is_partial: true, is_reversed: true, reversal_reason: 'خطأ إدخال', payment_date: '2026-08-05' },
                                ],
                            },
                        ],
                    },
                },
            });

            render(
                <QueryClientProvider client={createTestQueryClient()}>
                    <MemoryRouter initialEntries={['/finance/compensation/payroll?month=2026-08']}>
                        <PayrollPage />
                    </MemoryRouter>
                </QueryClientProvider>
            );

            await waitFor(() => expect(screen.getByTestId('payroll-reversed-badge-76')).toHaveTextContent('خطأ إدخال'));

            fireEvent.click(screen.getByTestId('reverse-salary-payment-77'));
            expect(screen.getByText('عكس صرف الراتب')).toBeInTheDocument();
            fireEvent.change(screen.getByPlaceholderText('مثال: خطأ في المبلغ المصروف'), {
                target: { value: 'تصحيح صرف' },
            });
            fireEvent.click(screen.getByText('تأكيد عكس الصرف'));

            await waitFor(() => {
                expect(financialsApi.reverseSalaryPayment).toHaveBeenCalledWith(77, 'تصحيح صرف');
            });
        });
    });
});
