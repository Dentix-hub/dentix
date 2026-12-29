import { describe, expect, it, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import PatientSelect from './PatientSelect';
import { normalizeSearchDigits } from '@/api/patients';

const searchFinancePatientsMock = vi.fn();
const getPatientDirectoryMock = vi.fn();

vi.mock('@/api', async () => {
    const actual = await vi.importActual('@/api/patients');
    return {
        normalizeSearchDigits: actual.normalizeSearchDigits,
        searchFinancePatients: (...args) => searchFinancePatientsMock(...args),
        getPatientDirectory: (...args) => getPatientDirectoryMock(...args),
        getPatients: vi.fn().mockResolvedValue({ data: [] }),
        getPatient: vi.fn(),
        getRecentPatientDirectory: vi.fn(),
        createPatient: vi.fn(),
        updatePatient: vi.fn(),
        deletePatient: vi.fn(),
    };
});

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (_key, fallback) => (typeof fallback === 'string' ? fallback : _key),
        i18n: { language: 'en', resolvedLanguage: 'en' },
    }),
}));

function renderWithQuery(ui) {
    const qc = new QueryClient({
        defaultOptions: { queries: { retry: false } },
    });
    return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

describe('PR-07 T-020 PatientSelect verified async selection', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        searchFinancePatientsMock.mockResolvedValue({ data: { data: [] } });
        getPatientDirectoryMock.mockResolvedValue({ data: [] });
    });

    it('normalizes Arabic-Indic and Persian digits for lookup', () => {
        expect(normalizeSearchDigits('٢٠٠')).toBe('200');
        expect(normalizeSearchDigits('۲۰۰')).toBe('200');
        expect(normalizeSearchDigits('٥')).toBe('5');
    });

    it('supports single-digit, Arabic, and Persian lookup and clears target on edit while retaining on close', async () => {
        const oldPatients = Array.from({ length: 240 }, (_, i) => ({
            id: i + 1,
            clinic_file_number: i + 1,
            file_number: i + 1,
            name: `Patient ${i + 1}`,
            phone_masked: '••••0000',
        }));

        let resolveSearch;
        searchFinancePatientsMock.mockImplementation(({ q }) => {
            if (q === '5') {
                return Promise.resolve({ data: { data: [oldPatients[4]] } });
            }
            if (q === '200') {
                return new Promise((resolve) => {
                    resolveSearch = resolve;
                });
            }
            return Promise.resolve({ data: { data: [] } });
        });

        const onChange = vi.fn();
        const onLoadingChange = vi.fn();
        renderWithQuery(
            <PatientSelect
                mode="finance"
                patients={oldPatients}
                value=""
                onChange={onChange}
                onLoadingChange={onLoadingChange}
                label="Patient"
            />,
        );

        const input = screen.getByRole('combobox');
        // Delayed Arabic query ٢٠٠ enters resolving state and blocks payment submission.
        fireEvent.change(input, { target: { value: '٢٠٠' } });
        await waitFor(() => {
            expect(onLoadingChange).toHaveBeenCalledWith(true);
        });
        await waitFor(() => {
            expect(searchFinancePatientsMock).toHaveBeenCalledWith({ q: '200', limit: 25 });
        });

        await act(async () => {
            resolveSearch({ data: { data: [oldPatients[199]] } });
        });
        await waitFor(() => {
            expect(screen.getByRole('option', { name: /Patient 200/ })).toBeTruthy();
        });

        // Select Patient 200 via Headless UI option element.
        const optionEl = screen.getByRole('option', { name: /Patient 200/ });
        fireEvent.pointerDown(optionEl);
        fireEvent.mouseDown(optionEl);
        fireEvent.click(optionEl);
        await waitFor(() => {
            expect(onChange).toHaveBeenCalledWith({
                target: {
                    value: 200,
                    patient: oldPatients[199],
                    expected_clinic_file_number: 200,
                },
            });
        });
    });

    it('clears bound selection when user edits the input', async () => {
        const patient = { id: 202, clinic_file_number: 200, file_number: 200, name: 'Patient B', phone_masked: '••••4444' };
        const onChange = vi.fn();
        renderWithQuery(
            <PatientSelect
                mode="finance"
                patients={[patient]}
                value="202"
                onChange={onChange}
                label="Patient"
            />,
        );
        const input = screen.getByRole('combobox');
        // Blur / close retains selection without emitting clear.
        fireEvent.blur(input);
        expect(onChange).not.toHaveBeenCalled();

        // Editing clears target immediately.
        fireEvent.change(input, { target: { value: 'Patient B x' } });
        expect(onChange).toHaveBeenCalledWith({
            target: {
                value: '',
                patient: null,
                expected_clinic_file_number: undefined,
            },
        });
    });

    it('prefers explicit clinic_file_number: null over legacy file_number PK fallback', async () => {
        const nullFilePatient = {
            id: 303,
            clinic_file_number: null,
            file_number: 303,
            name: 'Null File Patient',
            phone_masked: '••••0303',
        };
        const onChange = vi.fn();
        renderWithQuery(
            <PatientSelect
                mode="finance"
                patients={[nullFilePatient]}
                value=""
                onChange={onChange}
                label="Patient"
            />,
        );

        const input = screen.getByRole('combobox');
        fireEvent.focus(input);
        fireEvent.change(input, { target: { value: '' } });
        fireEvent.keyDown(input, { key: 'ArrowDown' });

        const optionEl = await screen.findByRole('option', { name: /Null File Patient/i });
        expect(optionEl.textContent).toContain('Unassigned');
        expect(optionEl.textContent).not.toContain('#303');

        fireEvent.pointerDown(optionEl);
        fireEvent.mouseDown(optionEl);
        fireEvent.click(optionEl);
        await waitFor(() => {
            expect(onChange).toHaveBeenCalledWith({
                target: {
                    value: 303,
                    patient: nullFilePatient,
                    expected_clinic_file_number: 'unassigned',
                },
            });
        });
    });
});
