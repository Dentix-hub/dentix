import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useNavigate } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

import PatientAccountsPage from '../features/finance/pages/PatientAccountsPage';
import PatientStatementDrawer from '../features/finance/patient-accounts/components/PatientStatementDrawer';
import { queryKeys } from '../lib/queryClient';
import * as billingApi from '../api/billing';
import * as financialsApi from '../api/financials';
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

vi.mock('../api/financials', () => ({
    getPatientsReport: vi.fn(),
    getFinanceSummary: vi.fn(),
    getPatientReportDetails: vi.fn(),
}));

vi.mock('../api/billing', () => ({
    createPayment: vi.fn(),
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

const accountRow = {
    patient_id: 7,
    clinic_file_number: 7,
    file_number: 7,
    patient_name: 'يوسف محمود',
    patient_phone: '01234567890',
    total_invoiced: 6000,
    total_paid: 4500,
    all_time_outstanding: 1500,
};

const statementPayload = {
    patient_id: 7,
    clinic_file_number: 7,
    file_number: 7,
    patient_name: 'يوسف محمود',
    patient_phone: '01234567890',
    total_invoiced: 2000,
    total_paid: 500,
    period_balance: 1500,
    payment_history: [
        { id: 71, date: '2026-08-10T10:00:00', amount: 500, notes: 'دفعة الفترة' },
    ],
    treatment_history: [
        { id: 72, date: '2026-08-08T10:00:00', procedure: 'Crown', diagnosis: 'Missing tooth', cost: 2200, discount: 200, net: 2000 },
    ],
};

describe('Finance Patient Accounts & Receivables V2', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        financialsApi.getFinanceSummary.mockResolvedValue({
            data: { data: { income: { all_time_outstanding: 85000 } } },
        });
    });

    describe('<PatientAccountsPage />', () => {
        it('renders headline debt summary and paginated patient accounts table', async () => {
            financialsApi.getPatientsReport.mockResolvedValueOnce({
                data: {
                    data: {
                        total: 2,
                        patients: [
                            {
                                patient_id: 1,
                                file_number: 101,
                                patient_name: 'طارق علي',
                                patient_phone: '01012345678',
                                total_invoiced: 5000,
                                total_paid: 3000,
                                outstanding_balance: 2000,
                                all_time_outstanding: 2000,
                            },
                            {
                                patient_id: 2,
                                file_number: 102,
                                patient_name: 'فاطمة أحمد',
                                patient_phone: '01198765432',
                                total_invoiced: 4000,
                                total_paid: 4000,
                                outstanding_balance: 0,
                                all_time_outstanding: 0,
                            },
                        ],
                    },
                },
            });

            render(
                <QueryClientProvider client={createTestQueryClient()}>
                    <MemoryRouter>
                        <PatientAccountsPage />
                    </MemoryRouter>
                </QueryClientProvider>
            );

            await waitFor(() => {
                expect(screen.getByText('إجمالي الديون التراكمية على المرضى')).toBeDefined();
                expect(screen.getAllByText('طارق علي').length).toBeGreaterThan(0);
                expect(screen.getAllByText('فاطمة أحمد').length).toBeGreaterThan(0);
            });
            expect(screen.getAllByLabelText('2000 EGP').length).toBeGreaterThan(0);
            expect(screen.getByText('المدينون فقط')).toBeDefined();
        });

        it('opens a direct patientId route and loads the real period statement', async () => {
            financialsApi.getPatientsReport.mockImplementation(async (params) => ({
                data: {
                    data: params?.patient_id
                        ? { total: 1, patients: [accountRow] }
                        : { total: 1, patients: [accountRow] },
                },
            }));
            financialsApi.getPatientReportDetails.mockResolvedValue({
                data: { data: statementPayload },
            });

            render(
                <QueryClientProvider client={createTestQueryClient()}>
                    <MemoryRouter initialEntries={['/finance/patient-accounts/7?from=2026-08-01&to=2026-08-15']}>
                        <Routes>
                            <Route path="/finance/patient-accounts/:patientId" element={<PatientAccountsPage />} />
                        </Routes>
                    </MemoryRouter>
                </QueryClientProvider>
            );

            await waitFor(() => {
                expect(screen.getByText('دفعة الفترة')).toBeDefined();
                expect(screen.getByText('Crown')).toBeDefined();
                expect(screen.getByText('2026-08-01 – 2026-08-15')).toBeDefined();
            });
            expect(financialsApi.getPatientReportDetails).toHaveBeenCalledWith(7, {
                start_date: '2026-08-01',
                end_date: '2026-08-15',
            });
            expect(financialsApi.getPatientsReport).toHaveBeenCalledWith(expect.objectContaining({
                patient_id: 7,
                skip: 0,
                limit: 1,
            }));
            expect(screen.getAllByLabelText('1500 EGP').length).toBeGreaterThan(0);
        });

        it('sends file_number URL filter as file_number (not patient_id)', async () => {
            financialsApi.getPatientsReport.mockResolvedValue({
                data: { data: { total: 1, patients: [accountRow] } },
            });

            render(
                <QueryClientProvider client={createTestQueryClient()}>
                    <MemoryRouter initialEntries={['/finance/patient-accounts?file_number=7']}>
                        <PatientAccountsPage />
                    </MemoryRouter>
                </QueryClientProvider>
            );

            await waitFor(() => {
                expect(financialsApi.getPatientsReport).toHaveBeenCalledWith(expect.objectContaining({
                    file_number: '7',
                }));
            });
            expect(financialsApi.getPatientsReport.mock.calls[0][0].patient_id).toBeUndefined();
        });

        it('preserves explicit patient_id filter, normalizes Arabic/Persian file numbers, keeps phone search on search, and rejects invalid file_number without broadening', async () => {
            financialsApi.getPatientsReport.mockResolvedValue({
                data: { data: { total: 1, patients: [accountRow] } },
            });

            const qc1 = createTestQueryClient();
            const { unmount: u1 } = render(
                <QueryClientProvider client={qc1}>
                    <MemoryRouter initialEntries={['/finance/patient-accounts?patient_id=7']}>
                        <PatientAccountsPage />
                    </MemoryRouter>
                </QueryClientProvider>
            );
            await waitFor(() => {
                expect(financialsApi.getPatientsReport).toHaveBeenCalledWith(expect.objectContaining({
                    patient_id: 7,
                }));
            });
            u1();

            vi.clearAllMocks();
            financialsApi.getPatientsReport.mockResolvedValue({
                data: { data: { total: 1, patients: [accountRow] } },
            });
            const { unmount: u2 } = render(
                <QueryClientProvider client={createTestQueryClient()}>
                    <MemoryRouter initialEntries={['/finance/patient-accounts?file_number=٢٠٠']}>
                        <PatientAccountsPage />
                    </MemoryRouter>
                </QueryClientProvider>
            );
            await waitFor(() => {
                expect(financialsApi.getPatientsReport).toHaveBeenCalledWith(expect.objectContaining({
                    file_number: '200',
                }));
            });
            expect(financialsApi.getPatientsReport.mock.calls[0][0].patient_id).toBeUndefined();
            u2();

            vi.clearAllMocks();
            financialsApi.getPatientsReport.mockResolvedValue({
                data: { data: { total: 1, patients: [accountRow] } },
            });
            const { unmount: u3 } = render(
                <QueryClientProvider client={createTestQueryClient()}>
                    <MemoryRouter initialEntries={['/finance/patient-accounts?file_number=۲۰۰']}>
                        <PatientAccountsPage />
                    </MemoryRouter>
                </QueryClientProvider>
            );
            await waitFor(() => {
                expect(financialsApi.getPatientsReport).toHaveBeenCalledWith(expect.objectContaining({
                    file_number: '200',
                }));
            });
            u3();

            // Phone input stays on `search` param (never diverted to file_number).
            vi.clearAllMocks();
            financialsApi.getPatientsReport.mockResolvedValue({
                data: { data: { total: 1, patients: [accountRow] } },
            });
            const { unmount: u4 } = render(
                <QueryClientProvider client={createTestQueryClient()}>
                    <MemoryRouter initialEntries={['/finance/patient-accounts']}>
                        <PatientAccountsPage />
                    </MemoryRouter>
                </QueryClientProvider>
            );
            await waitFor(() => expect(screen.getAllByText('يوسف محمود').length).toBeGreaterThan(0));
            const searchInput = screen.getByPlaceholderText('البحث برقم الملف، اسم المريض، أو رقم الهاتف...');
            fireEvent.change(searchInput, { target: { value: '٠١٠١٢٣٤٥٦٧٨' } });
            await waitFor(() => {
                const calls = financialsApi.getPatientsReport.mock.calls.map(([p]) => p);
                expect(calls.some((p) => p.search === '٠١٠١٢٣٤٥٦٧٨' && p.file_number === undefined && p.patient_id === undefined)).toBe(true);
            });
            u4();

            // Invalid explicit file_number forwards raw value so server rejects 400 and keeps summary at 0.
            vi.clearAllMocks();
            financialsApi.getPatientsReport.mockRejectedValueOnce({ response: { status: 400 } });
            render(
                <QueryClientProvider client={createTestQueryClient()}>
                    <MemoryRouter initialEntries={['/finance/patient-accounts?file_number=abc']}>
                        <PatientAccountsPage />
                    </MemoryRouter>
                </QueryClientProvider>
            );
            await waitFor(() => {
                expect(financialsApi.getPatientsReport).toHaveBeenCalledWith(expect.objectContaining({
                    file_number: 'abc',
                }));
                expect(screen.getByLabelText('0 EGP')).toBeInTheDocument();
            });
        });

        it('displays unassigned label (never patient_id) and sends expected_clinic_file_number="unassigned" when paying', async () => {
            const unassignedRow = {
                patient_id: 303,
                clinic_file_number: null,
                file_number: 303,
                patient_name: 'مريض غير مخصص',
                patient_phone: '01033330303',
                total_invoiced: 500,
                total_paid: 0,
                all_time_outstanding: 500,
            };
            financialsApi.getPatientsReport.mockResolvedValue({
                data: {
                    data: {
                        total: 1,
                        summary: { total_outstanding: 500 },
                        patients: [unassignedRow],
                    },
                },
            });
            patientsApi.getPatients.mockResolvedValue({
                data: { data: [{ id: 303, name: 'مريض غير مخصص', clinic_file_number: null, file_number: 303 }] },
            });
            billingApi.createPayment.mockResolvedValue({ data: { data: { id: 999 } } });

            render(
                <QueryClientProvider client={createTestQueryClient()}>
                    <MemoryRouter>
                        <PatientAccountsPage />
                    </MemoryRouter>
                </QueryClientProvider>
            );

            await waitFor(() => expect(screen.getAllByText('غير مخصص').length).toBeGreaterThan(0));
            expect(screen.queryByText('#303')).toBeNull();

            fireEvent.click(screen.getByTitle('تسجيل دفعة'));
            await waitFor(() => expect(screen.getByRole('combobox')).toHaveValue('مريض غير مخصص'));
            fireEvent.change(screen.getByPlaceholderText('0.00'), { target: { value: '50' } });
            fireEvent.click(screen.getByText('تسجيل السند'));

            await waitFor(() => {
                expect(billingApi.createPayment).toHaveBeenCalledWith({
                    patient_id: 303,
                    expected_clinic_file_number: 'unassigned',
                    amount: 50,
                    notes: undefined,
                });
            });
        });

        it('distinguishes absent vs explicit empty/whitespace file_number in the same QueryClient warm cache', async () => {
            const file5Row = {
                patient_id: 501,
                clinic_file_number: 5,
                file_number: 5,
                patient_name: 'Zeta Single File 5',
                patient_phone: '01044440005',
                total_invoiced: 300,
                total_paid: 0,
                all_time_outstanding: 300,
            };
            const unassignedRow = {
                patient_id: 502,
                clinic_file_number: null,
                file_number: 502,
                patient_name: 'Zeta Unassigned Patient',
                patient_phone: '01044440099',
                total_invoiced: 500,
                total_paid: 0,
                all_time_outstanding: 500,
            };

            financialsApi.getPatientsReport.mockImplementation(async (params) => {
                if (Object.prototype.hasOwnProperty.call(params, 'file_number')) {
                    if (params.file_number === '5') {
                        return { data: { data: { total: 1, summary: { total_outstanding: 300 }, patients: [file5Row] } } };
                    }
                    throw { response: { status: 400 } };
                }
                return { data: { data: { total: 2, summary: { total_outstanding: 800 }, patients: [file5Row, unassignedRow] } } };
            });

            let navFn;
            function NavHarness() {
                navFn = useNavigate();
                return null;
            }

            const sharedQc = createTestQueryClient();
            render(
                <QueryClientProvider client={sharedQc}>
                    <MemoryRouter initialEntries={['/finance/patient-accounts']}>
                        <NavHarness />
                        <PatientAccountsPage />
                    </MemoryRouter>
                </QueryClientProvider>,
            );

            await waitFor(() => {
                expect(screen.getAllByText('Zeta Single File 5').length).toBeGreaterThan(0);
                expect(screen.getAllByText('Zeta Unassigned Patient').length).toBeGreaterThan(0);
                expect(screen.getByLabelText('800 EGP')).toBeInTheDocument();
            });

            // Navigate to valid filter ?file_number=5
            await act(async () => {
                navFn('/finance/patient-accounts?file_number=5');
            });
            await waitFor(() => {
                expect(screen.getAllByText('Zeta Single File 5').length).toBeGreaterThan(0);
                expect(screen.queryAllByText('Zeta Unassigned Patient')).toHaveLength(0);
                expect(screen.getAllByLabelText('300 EGP').length).toBeGreaterThan(0);
            });

            // Navigate to explicit empty ?file_number= within 30s warm staleTime
            financialsApi.getPatientsReport.mockClear();
            await act(async () => {
                navFn('/finance/patient-accounts?file_number=');
            });
            await waitFor(() => {
                expect(financialsApi.getPatientsReport).toHaveBeenCalledWith(
                    expect.objectContaining({ file_number: '' }),
                );
                expect(screen.queryAllByText('Zeta Single File 5')).toHaveLength(0);
                expect(screen.queryAllByText('Zeta Unassigned Patient')).toHaveLength(0);
                expect(screen.getByLabelText('0 EGP')).toBeInTheDocument();
            });

            // Navigate to whitespace-only ?file_number=%20%20 (distinct key from '' and absent)
            financialsApi.getPatientsReport.mockClear();
            await act(async () => {
                navFn('/finance/patient-accounts?file_number=%20%20');
            });
            await waitFor(() => {
                expect(financialsApi.getPatientsReport).toHaveBeenCalledWith(
                    expect.objectContaining({ file_number: '  ' }),
                );
                expect(screen.queryAllByText('Zeta Single File 5')).toHaveLength(0);
                expect(screen.queryAllByText('Zeta Unassigned Patient')).toHaveLength(0);
                expect(screen.getByLabelText('0 EGP')).toBeInTheDocument();
            });

            // Navigate back to unfiltered view -> warm cache restores both rows & 800 EGP
            await act(async () => {
                navFn('/finance/patient-accounts');
            });
            await waitFor(() => {
                expect(screen.getAllByText('Zeta Single File 5').length).toBeGreaterThan(0);
                expect(screen.getAllByText('Zeta Unassigned Patient').length).toBeGreaterThan(0);
                expect(screen.getByLabelText('800 EGP')).toBeInTheDocument();
            });
        });

        it('uses summary.total_outstanding directly even if getFinanceSummary fails and displays account count without currency', async () => {
            financialsApi.getPatientsReport.mockResolvedValueOnce({
                data: {
                    data: {
                        total: 3,
                        summary: { total_outstanding: 4250 },
                        patients: [
                            { ...accountRow, patient_id: 1, all_time_outstanding: 1500 },
                            { ...accountRow, patient_id: 2, all_time_outstanding: 2500 },
                            { ...accountRow, patient_id: 3, all_time_outstanding: 250 },
                        ],
                    },
                },
            });
            financialsApi.getFinanceSummary.mockRejectedValueOnce({ response: { status: 403 } });

            render(
                <QueryClientProvider client={createTestQueryClient()}>
                    <MemoryRouter>
                        <PatientAccountsPage />
                    </MemoryRouter>
                </QueryClientProvider>
            );

            await waitFor(() => {
                expect(screen.getByLabelText('4250 EGP')).toBeInTheDocument();
            });
            const countMetric = screen.getByLabelText('3');
            expect(countMetric).toBeInTheDocument();
            expect(countMetric.textContent).not.toMatch(/EGP|جنيه|ج\.م/);
        });

        it('invalidates patient and dashboardStats queries when recording a payment from PatientAccountsPage', async () => {
            financialsApi.getPatientsReport.mockResolvedValue({
                data: {
                    data: {
                        total: 1,
                        summary: { total_outstanding: 1500 },
                        patients: [accountRow],
                    },
                },
            });
            patientsApi.getPatients.mockResolvedValue({
                data: { data: [{ id: 7, name: 'يوسف محمود', clinic_file_number: 7, file_number: 7 }] },
            });
            billingApi.createPayment.mockResolvedValue({ data: { data: { id: 888 } } });

            const queryClient = createTestQueryClient();
            const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');

            render(
                <QueryClientProvider client={queryClient}>
                    <MemoryRouter>
                        <PatientAccountsPage />
                    </MemoryRouter>
                </QueryClientProvider>
            );

            await waitFor(() => expect(screen.getAllByText('يوسف محمود').length).toBeGreaterThan(0));
            fireEvent.click(screen.getByTitle('تسجيل دفعة'));

            await waitFor(() => expect(screen.getByRole('combobox')).toHaveValue('يوسف محمود'));
            fireEvent.change(screen.getByPlaceholderText('0.00'), { target: { value: '500' } });
            fireEvent.click(screen.getByText('تسجيل السند'));

            await waitFor(() => {
                expect(billingApi.createPayment).toHaveBeenCalledWith({
                    patient_id: 7,
                    expected_clinic_file_number: 7,
                    amount: 500,
                    notes: undefined,
                });
            });

            expect(invalidateSpy).toHaveBeenCalledWith(expect.objectContaining({ queryKey: queryKeys.dashboardStats }));
            const predicateCall = invalidateSpy.mock.calls
                .map(([arg]) => arg)
                .find((arg) => typeof arg?.predicate === 'function');
            expect(predicateCall).toBeDefined();
            expect(predicateCall.predicate({ queryKey: ['patient', 7, 'payments'] })).toBe(true);
            expect(predicateCall.predicate({ queryKey: ['finance'] })).toBe(false);
        });
    });

    describe('<PatientStatementDrawer />', () => {
        it('renders server statement history in the canonical drawer and triggers record payment callback', async () => {
            financialsApi.getPatientsReport.mockResolvedValue({
                data: { data: { total: 1, patients: [accountRow] } },
            });
            financialsApi.getPatientReportDetails.mockResolvedValue({
                data: { data: statementPayload },
            });
            const onRecordPayment = vi.fn();

            render(
                <QueryClientProvider client={createTestQueryClient()}>
                    <MemoryRouter>
                        <PatientStatementDrawer
                            patient={accountRow}
                            patientId={7}
                            from="2026-08-01"
                            to="2026-08-15"
                            isOpen={true}
                            onClose={vi.fn()}
                            onRecordPayment={onRecordPayment}
                        />
                    </MemoryRouter>
                </QueryClientProvider>
            );

            await waitFor(() => expect(screen.getByText('دفعة الفترة')).toBeDefined());
            expect(screen.getByText('يوسف محمود')).toBeDefined();
            expect(screen.getByText('01234567890')).toBeDefined();
            expect(screen.getAllByLabelText('1500 EGP').length).toBeGreaterThan(0);
            expect(document.querySelector('[data-dentix-overlay="drawer"]')).not.toBeNull();
            expect(document.querySelector('[data-dentix-overlay="backdrop"]')).not.toBeNull();
            expect(screen.getByTestId('patient-statement-panel')).toBeDefined();

            fireEvent.click(screen.getByText('تسجيل دفعة لهذا المريض'));
            expect(onRecordPayment).toHaveBeenCalledWith(expect.objectContaining({ patient_id: 7 }));
        });
    });
});
