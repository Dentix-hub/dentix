import { describe, expect, it, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import PatientAccountsPage from './PatientAccountsPage';

const exportPatientAccountsMock = vi.fn();

vi.mock('@/api/financials', () => ({
    exportPatientAccounts: (...args) => exportPatientAccountsMock(...args),
}));

vi.mock('../patient-accounts/hooks/usePatientAccounts', () => ({
    usePatientAccounts: () => ({
        items: [
            {
                patient_id: 202,
                clinic_file_number: 200,
                file_number: 200,
                patient_name: 'Patient B',
                patient_phone: '••••4444',
                total_invoiced: 500,
                total_paid: 50,
                all_time_outstanding: 450,
                credit_balance: 0,
            },
        ],
        totalCount: 1,
        allTimeOutstanding: 450,
        search: '',
        fileNumber: '200',
        from: '',
        to: '',
        outstandingOnly: false,
        currentPage: 1,
        pageSize: 20,
        isLoading: false,
        isError: false,
        refetch: vi.fn(),
        updateSearch: vi.fn(),
        updateFilter: vi.fn(),
        setPage: vi.fn(),
        createPayment: vi.fn(),
        isCreating: false,
    }),
}));

vi.mock('../useFinancePermissions', () => ({
    useFinancePermissions: () => ({
        canWriteFinance: true,
        canExportReports: true,
    }),
}));

vi.mock('@/features/installments/DueInstallmentsCard', () => ({
    default: () => null,
}));

vi.mock('../patient-accounts/components/PatientStatementDrawer', () => ({
    default: () => null,
}));

vi.mock('../payments/components/RecordPaymentModal', () => ({
    default: ({ isOpen, initialPatient }) =>
        isOpen ? (
            <div data-testid="record-payment-modal">
                {`${initialPatient?.id}:${initialPatient?.clinic_file_number}`}
            </div>
        ) : null,
}));

vi.mock('../components/ExportCsvButton', () => ({
    default: ({ onExport }) => (
        <button type="button" onClick={onExport}>
            Export CSV
        </button>
    ),
}));

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (_key, fallback) => (typeof fallback === 'string' ? fallback : _key),
        i18n: { language: 'en', resolvedLanguage: 'en' },
    }),
}));

describe('PR-07 T-021 PatientAccountsPage identity alignment', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        exportPatientAccountsMock.mockResolvedValue({ data: new Blob(['csv']) });
    });

    it('passes file_number (not patient_id) to CSV export and row plus uses exact clinic_file_number', () => {
        const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        render(
            <QueryClientProvider client={qc}>
                <MemoryRouter initialEntries={['/finance/patient-accounts?file_number=200']}>
                    <Routes>
                        <Route path="/finance/patient-accounts" element={<PatientAccountsPage />} />
                    </Routes>
                </MemoryRouter>
            </QueryClientProvider>,
        );

        fireEvent.click(screen.getByText('Export CSV'));
        expect(exportPatientAccountsMock).toHaveBeenCalledWith(
            expect.objectContaining({ file_number: '200' }),
        );
        expect(exportPatientAccountsMock.mock.calls[0][0].patient_id).toBeUndefined();

        const plusBtn = screen.getAllByRole('button', { name: 'تسجيل دفعة' })[0];
        fireEvent.click(plusBtn);
        expect(screen.getByTestId('record-payment-modal').textContent).toBe('202:200');
    });
});
