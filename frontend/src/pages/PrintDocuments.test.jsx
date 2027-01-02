import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { getPatientInvoice, getPrescriptionPrint } from '../api';
import PrintInvoice from './PrintInvoice';
import PrintRx from './PrintRx';

vi.mock('../api', () => ({ getPatientInvoice: vi.fn(), getPrescriptionPrint: vi.fn() }));
vi.mock('react-i18next', () => {
    const t = key => key;
    return { useTranslation: () => ({ t, i18n: { language: 'ar' } }) };
});

function openPrint(view) {
    return render(
        <MemoryRouter initialEntries={['/print/41']}>
            <Routes><Route path="/print/:id" element={view} /></Routes>
        </MemoryRouter>,
    );
}

beforeEach(() => {
    vi.stubGlobal('print', vi.fn());
});

afterEach(() => {
    vi.unstubAllGlobals();
    vi.clearAllMocks();
});

describe('Printable clinic documents', () => {
    it('keeps each medication with its own dose, notes and the prescribing doctor', async () => {
        getPrescriptionPrint.mockResolvedValueOnce({ data: {
            patient: { name: 'مريض تجريبي' },
            clinic: { doctor_name: 'طبيب تجريبي', doctor_title: 'طب الأسنان', clinic_phone: '0000' },
            prescription: {
                date: '2027-01-02T12:00:00',
                medications: JSON.stringify([{ name: 'Sample A', dose: 'تعليمات أ' }, { name: 'Sample B', dose: 'تعليمات ب' }]),
                notes: 'ملاحظات تجريبية',
            },
        } });
        openPrint(<PrintRx />);
        await screen.findByText('مريض تجريبي');
        expect(getPrescriptionPrint).toHaveBeenCalledWith('41');
        expect(screen.getByRole('main')).toHaveAttribute('dir', 'rtl');
        expect(screen.getByText('طبيب تجريبي')).toBeVisible();
        const items = screen.getAllByRole('listitem');
        expect(items).toHaveLength(2);
        expect(within(items[0]).getByText('Sample A')).toBeVisible();
        expect(within(items[0]).getByText('تعليمات أ')).toBeVisible();
        expect(within(items[1]).getByText('تعليمات ب')).toBeVisible();
        expect(screen.getByText('ملاحظات تجريبية')).toBeVisible();
        expect(screen.getByText('print_rx.signature')).toBeVisible();
        await waitFor(() => expect(window.print).toHaveBeenCalledTimes(1));
        fireEvent.click(screen.getByRole('button', { name: 'print_rx.reprint' }));
        expect(window.print).toHaveBeenCalledTimes(2);
    });

    it('prints the supplied credit and adjustments without summing displayed items or leaking fallback IDs', async () => {
        getPatientInvoice.mockResolvedValueOnce({ data: {
            clinic_name: 'Test Clinic', invoice_number: 'INV-100', currency: 'EGP',
            clinic_file_number: null, patient_file_number: 'legacy-id', patient_name: 'Example',
            line_items: [{ id: 5, diagnosis: 'Exam', procedure: 'Checkup', tooth_numbers: '14, 15',
                cost: 100, discount: 10, net_amount: 90 }],
            totals: { gross_total: 100, discount_total: 15, general_discount_total: 5, net_total: 85,
                paid_total: 125.25, refund_total: 2.25, transfer_net: -3.50, remaining_total: -40.25 },
        } });
        openPrint(<PrintInvoice />);
        await screen.findByText('INV-100');
        expect(screen.getAllByRole('columnheader')).toHaveLength(5);
        expect(screen.getByText('14, 15')).toBeVisible();
        expect(screen.queryByText(/legacy-id/)).toBeNull();
        for (const [label, value] of [['credit_balance', '40.25'], ['refund_total', '2.25'],
            ['general_discount_total', '5.00'], ['transfer_net', '-3.50']]) {
            expect(screen.getByText(`print_invoice.${label}`).nextElementSibling).toHaveTextContent(value);
        }
        expect(screen.queryByText('print_invoice.remaining_total')).toBeNull();
        await waitFor(() => expect(window.print).toHaveBeenCalledTimes(1));
    });

    it('never opens print on a denied invoice', async () => {
        getPatientInvoice.mockRejectedValueOnce({ response: { status: 403 } });
        openPrint(<PrintInvoice />);
        await screen.findByText('print_invoice.error_forbidden');
        expect(screen.queryByRole('article')).toBeNull();
        expect(window.print).not.toHaveBeenCalled();
    });
});
