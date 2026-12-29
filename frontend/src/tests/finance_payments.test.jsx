import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';
import { MemoryRouter, useNavigate } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

import PaymentsPage from '../features/finance/pages/PaymentsPage';
import PaymentDetailDrawer from '../features/finance/payments/components/PaymentDetailDrawer';
import RecordPaymentModal from '../features/finance/payments/components/RecordPaymentModal';
import * as billingApi from '../api/billing';
import * as patientsApi from '../api/patients';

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
        isDoctor: false,
        isReceptionist: false,
    }),
}));

vi.mock('../api/billing', () => ({
    getPayments: vi.fn(),
    getAllPayments: vi.fn(),
    createPayment: vi.fn(),
    deletePayment: vi.fn(),
}));

vi.mock('../api/patients', async (importOriginal) => {
    const actual = await importOriginal();
    return {
        ...actual,
        getPatients: vi.fn(),
    };
});

function createTestQueryClient() {
    return new QueryClient({
        defaultOptions: {
            queries: { retry: false },
        },
    });
}

const targetPayment = {
    id: 101,
    patient_id: 1,
    patient_name: 'أحمد علي',
    patient_file_number: 1,
    amount: 750,
    date: '2026-08-15T10:30:00',
    notes: 'دفعة جلسة تنظيف',
};

describe('Finance Payments V2 Components & Page', () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    describe('<PaymentsPage />', () => {
        it('renders payments list, summary totals, and action buttons', async () => {
            billingApi.getPayments.mockResolvedValueOnce({
                data: {
                    data: [
                        targetPayment,
                        {
                            id: 102,
                            patient_id: 2,
                            patient_name: 'سارة محمد',
                            patient_file_number: 2,
                            amount: 1200,
                            date: '2026-08-15T11:00:00',
                            notes: 'دفعة تركيب تقويم',
                        },
                    ],
                },
            });

            render(
                <QueryClientProvider client={createTestQueryClient()}>
                    <MemoryRouter>
                        <PaymentsPage />
                    </MemoryRouter>
                </QueryClientProvider>
            );

            expect(screen.getByText('سجل التحصيلات النقدية')).toBeDefined();
            expect(screen.getByText('تسجيل دفعة جديدة')).toBeDefined();

            await waitFor(() => {
                expect(screen.getAllByText('أحمد علي').length).toBeGreaterThan(0);
                expect(screen.getAllByText('سارة محمد').length).toBeGreaterThan(0);
            });

            expect(screen.getAllByLabelText('750 EGP').length).toBeGreaterThan(0);
            expect(screen.getAllByLabelText('1200 EGP').length).toBeGreaterThan(0);
        });

        it('honors patient and receipt deep-link filters and opens the exact receipt', async () => {
            billingApi.getPayments.mockResolvedValue({
                data: { data: [targetPayment] },
            });

            render(
                <QueryClientProvider client={createTestQueryClient()}>
                    <MemoryRouter initialEntries={['/finance/payments?patient_id=1&payment_id=101&from=2026-08-01&to=2026-08-15']}>
                        <PaymentsPage />
                    </MemoryRouter>
                </QueryClientProvider>
            );

            await waitFor(() => {
                expect(billingApi.getPayments).toHaveBeenCalledWith(expect.objectContaining({
                    patient_id: 1,
                    payment_id: 101,
                    start_date: '2026-08-01',
                    end_date: '2026-08-15',
                    skip: 0,
                    limit: 21,
                }));
                expect(screen.getAllByText('#101').length).toBeGreaterThan(0);
            });
            expect(screen.getByText('patient #1')).toBeDefined();
            expect(screen.getByText('receipt #101')).toBeDefined();
            expect(screen.getAllByText('دفعة جلسة تنظيف').length).toBeGreaterThan(0);
        });

        it('renders empty state when no payments are returned', async () => {
            billingApi.getPayments.mockResolvedValueOnce({
                data: { data: [] },
            });

            render(
                <QueryClientProvider client={createTestQueryClient()}>
                    <MemoryRouter>
                        <PaymentsPage />
                    </MemoryRouter>
                </QueryClientProvider>
            );

            await waitFor(() => {
                expect(screen.getByText('لا توجد سندات تحصيل')).toBeDefined();
            });
        });

        it('keeps file_number filter separate from initialPatientId and displays unassigned label without PK fallback', async () => {
            const unassignedPayment = {
                id: 103,
                patient_id: 200,
                patient_name: 'مريض بدون ملف',
                patient_clinic_file_number: null,
                patient_file_number: 200,
                amount: 300,
                date: '2026-08-15T12:00:00',
                notes: 'دفعة غير مخصصة',
            };
            billingApi.getPayments.mockResolvedValue({
                data: { data: [unassignedPayment] },
            });
            patientsApi.getPatients.mockResolvedValue({
                data: { data: [{ id: 200, name: 'مريض متصادم', clinic_file_number: 198 }] },
            });

            render(
                <QueryClientProvider client={createTestQueryClient()}>
                    <MemoryRouter initialEntries={['/finance/payments?file_number=٢٠٠']}>
                        <PaymentsPage />
                    </MemoryRouter>
                </QueryClientProvider>
            );

            await waitFor(() => {
                expect(billingApi.getPayments).toHaveBeenCalledWith(expect.objectContaining({
                    file_number: '200',
                }));
                expect(screen.getAllByText(/غير مخصص/).length).toBeGreaterThan(0);
            });
            expect(billingApi.getPayments.mock.calls[0][0].patient_id).toBeUndefined();

            fireEvent.click(screen.getByText('تسجيل دفعة جديدة'));
            await waitFor(() => expect(screen.getByRole('combobox')).toHaveValue(''));
        });

        it('distinguishes absent vs explicit empty file_number in the same QueryClient warm cache', async () => {
            const pay5 = {
                id: 511,
                patient_id: 501,
                patient_name: 'Cache Pay File 5',
                patient_clinic_file_number: 5,
                patient_file_number: 5,
                amount: 111,
                date: '2026-08-15T10:00:00',
                notes: 'file 5 payment',
            };
            const payUnassigned = {
                id: 512,
                patient_id: 502,
                patient_name: 'Cache Pay Unassigned',
                patient_clinic_file_number: null,
                patient_file_number: 502,
                amount: 222,
                date: '2026-08-15T11:00:00',
                notes: 'unassigned payment',
            };

            billingApi.getPayments.mockImplementation(async (params) => {
                if (Object.prototype.hasOwnProperty.call(params, 'file_number')) {
                    if (params.file_number === '5') {
                        return { data: { data: [pay5] } };
                    }
                    throw { response: { status: 400 } };
                }
                return { data: { data: [pay5, payUnassigned] } };
            });

            let navFn;
            function NavHarness() {
                navFn = useNavigate();
                return null;
            }

            const sharedQc = createTestQueryClient();
            render(
                <QueryClientProvider client={sharedQc}>
                    <MemoryRouter initialEntries={['/finance/payments']}>
                        <NavHarness />
                        <PaymentsPage />
                    </MemoryRouter>
                </QueryClientProvider>,
            );

            await waitFor(() => {
                expect(screen.getAllByText('Cache Pay File 5').length).toBeGreaterThan(0);
                expect(screen.getAllByText('Cache Pay Unassigned').length).toBeGreaterThan(0);
            });

            await act(async () => {
                navFn('/finance/payments?file_number=5');
            });
            await waitFor(() => {
                expect(screen.getAllByText('Cache Pay File 5').length).toBeGreaterThan(0);
                expect(screen.queryAllByText('Cache Pay Unassigned')).toHaveLength(0);
            });

            billingApi.getPayments.mockClear();
            await act(async () => {
                navFn('/finance/payments?file_number=');
            });
            await waitFor(() => {
                expect(billingApi.getPayments).toHaveBeenCalledWith(
                    expect.objectContaining({ file_number: '' }),
                );
                expect(screen.queryAllByText('Cache Pay File 5')).toHaveLength(0);
                expect(screen.queryAllByText('Cache Pay Unassigned')).toHaveLength(0);
                expect(screen.getByLabelText('0 EGP')).toBeInTheDocument();
            });

            fireEvent.click(screen.getByRole('button', { name: /مسح/ }));
            await waitFor(() => {
                expect(screen.getAllByText('Cache Pay File 5').length).toBeGreaterThan(0);
                expect(screen.getAllByText('Cache Pay Unassigned').length).toBeGreaterThan(0);
            });
        });
    });

    describe('<PaymentDetailDrawer />', () => {
        it('renders payment details and allows deletion when confirmed', async () => {
            const payment = {
                id: 45,
                patient_id: 10,
                patient_name: 'محمود حسن',
                patient_file_number: 1045,
                amount: 500,
                date: '2026-08-15T14:00:00',
                notes: 'سند قبض نقدي',
                doctor_name: 'طارق',
            };

            const onDelete = vi.fn().mockResolvedValue(true);
            const onClose = vi.fn();

            render(
                <MemoryRouter>
                    <PaymentDetailDrawer
                        payment={payment}
                        isOpen={true}
                        onClose={onClose}
                        onDelete={onDelete}
                    />
                </MemoryRouter>
            );

            expect(screen.getByText('#45')).toBeDefined();
            expect(screen.getByText('محمود حسن')).toBeDefined();
            expect(screen.getByLabelText('500 EGP')).toBeDefined();
            expect(screen.getByText('د. طارق')).toBeDefined();

            fireEvent.click(screen.getByText('حذف سند التحصيل'));
            expect(screen.getByText('تأكيد حذف سند التحصيل؟')).toBeDefined();
            fireEvent.click(screen.getByText('حذف'));

            await waitFor(() => {
                expect(onDelete).toHaveBeenCalledWith(45);
            });
        });
    });

    describe('<RecordPaymentModal />', () => {
        it('validates amount and calls onSubmit with correct payload', async () => {
            patientsApi.getPatients.mockResolvedValueOnce({
                data: {
                    data: [
                        { id: 1, name: 'خالد عمر', clinic_file_number: 201, file_number: 201 },
                        { id: 2, name: 'منى جمال', clinic_file_number: 202, file_number: 202 },
                    ],
                },
            });

            const onSubmit = vi.fn().mockResolvedValue(true);

            render(
                <QueryClientProvider client={createTestQueryClient()}>
                    <RecordPaymentModal
                        isOpen={true}
                        initialPatientId={1}
                        onClose={vi.fn()}
                        onSubmit={onSubmit}
                    />
                </QueryClientProvider>
            );

            expect(screen.getByText('تسجيل دفعة مريض')).toBeDefined();
            const select = screen.getByRole('combobox');
            await waitFor(() => expect(select.value).toBe('خالد عمر'));

            fireEvent.change(screen.getByPlaceholderText('0.00'), { target: { value: '650' } });
            fireEvent.change(
                screen.getByPlaceholderText('مثال: دفعة تحت حساب تقويم الأسنان / جلسة حشو...'),
                { target: { value: 'دفعة نقدية' } },
            );
            fireEvent.click(screen.getByText('تسجيل السند'));

            await waitFor(() => {
                expect(onSubmit).toHaveBeenCalledWith({
                    patient_id: 1,
                    expected_clinic_file_number: 201,
                    amount: 650,
                    notes: 'دفعة نقدية',
                });
            });
        });
    });
});
