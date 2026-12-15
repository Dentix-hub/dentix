import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import PrintInvoice from './PrintInvoice';
import { getPatientInvoice } from '../api';

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key, fallback) => (typeof fallback === 'string' ? fallback : key),
        i18n: { language: 'en' },
    }),
}));

vi.mock('../api', () => ({
    getPatientInvoice: vi.fn(),
}));

const invoiceFixture = {
    clinic_name: 'Dentix Clinic',
    clinic_tagline: 'Care you can trust',
    clinic_address: 'Cairo',
    clinic_phone: '01000000000',
    currency: 'EGP',
    invoice_number: 'INV-1',
    data_as_of: '2026-12-01T10:00:00',
    patient_name: 'Jane Doe',
    patient_phone: '01011111111',
    line_items: [
        {
            id: 1,
            diagnosis: 'Caries',
            procedure: 'Filling',
            tooth_number: '11',
            date: '2026-12-01',
            cost: 100,
            discount: 10,
            net_amount: 90,
        },
    ],
    totals: {
        gross_total: 100,
        discount_total: 10,
        net_total: 90,
        paid_total: 50,
        remaining_total: 40,
    },
};

describe('PrintInvoice', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        vi.stubGlobal('print', vi.fn());
        getPatientInvoice.mockResolvedValue({ data: invoiceFixture });
    });

    it('renders on a print-light surface so dark mode never prints white on white', async () => {
        const { container } = render(
            <MemoryRouter initialEntries={['/print/invoice/1']}>
                <Routes>
                    <Route path="/print/invoice/:id" element={<PrintInvoice />} />
                </Routes>
            </MemoryRouter>,
        );

        await waitFor(() => {
            expect(container.textContent).toContain('Dentix Clinic');
        });

        const surface = container.firstChild;
        expect(surface).toHaveClass('print-light-surface');
        expect(surface).toHaveClass('dark:text-slate-900');
    });
});
