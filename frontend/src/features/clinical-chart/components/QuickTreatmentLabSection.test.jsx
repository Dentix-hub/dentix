import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import QuickTreatmentLabSection from './QuickTreatmentLabSection';

const baseProps = {
    laboratories: [],
    labData: { cost: '100', delivery_date: '', status: 'pending' },
    setLabData: vi.fn(),
    setValidationError: vi.fn(),
    isNativeWritesEnabled: false,
    isRecordingPayment: false,
    setIsRecordingPayment: vi.fn(),
    paymentAmount: '',
    setPaymentAmount: vi.fn(),
    paymentNotes: '',
    setPaymentNotes: vi.fn(),
    isSubmittingPayment: false,
    paymentError: '',
    setPaymentError: vi.fn(),
    handleRecordLabPayment: vi.fn(),
    t: (key, fallback) => (typeof fallback === 'string' ? fallback : key),
};

const renderLinked = (status) => render(
    <QuickTreatmentLabSection
        {...baseProps}
        linkedLabOrder={{
            id: 5,
            status,
            laboratory_name: 'Dental Art Lab',
            cost: 100,
            paid_amount: 0,
            remaining_amount: 100,
            payment_status: 'unpaid',
        }}
    />
);

describe('QuickTreatmentLabSection status labels', () => {
    it.each([
        ['pending', 'معلق'],
        ['in_progress', 'قيد التنفيذ'],
        ['try_in', 'تجربة'],
        ['completed', 'مكتمل'],
        ['delivered', 'تم التسليم'],
        ['cancelled', 'ملغي'],
    ])('renders %s as %s', (status, label) => {
        renderLinked(status);
        expect(screen.getAllByText(label).length).toBeGreaterThanOrEqual(1);
    });

    it('normalizes TitleCase statuses before labelling', () => {
        renderLinked('In Progress');
        expect(screen.getAllByText('قيد التنفيذ').length).toBeGreaterThanOrEqual(1);
    });
});
