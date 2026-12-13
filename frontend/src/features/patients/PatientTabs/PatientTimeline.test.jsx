import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import PatientTimeline from './PatientTimeline';

const createT = (lang = 'en') => (key) => {
    const dict = {
        en: {
            'patients.history.treatment': 'Treatment',
            'patients.history.no_data': 'No records found yet',
            'billing.payment_received': 'Payment Received',
            'print_invoice.currency_egp': 'EGP',
            'patients.timeline.lab_order': 'Lab Order',
            'patients.timeline.attachment': 'Attachment Uploaded',
        },
        ar: {
            'patients.history.treatment': 'إجراء علاجي',
            'patients.history.no_data': 'لا يوجد سجلات حتى الآن',
            'billing.payment_received': 'تم استلام الدفعة',
            'print_invoice.currency_egp': 'ج.م',
            'patients.timeline.lab_order': 'طلب معمل',
            'patients.timeline.attachment': 'ملف مرفق',
        },
    };
    return dict[lang]?.[key] ?? key;
};

describe('PatientTimeline (PR-13)', () => {
    it('renders empty state when there are no timeline events', () => {
        render(<PatientTimeline history={[]} payments={[]} labOrders={[]} attachments={[]} t={createT('en')} />);
        expect(screen.getByText('No records found yet')).toBeInTheDocument();
    });

    it('merges treatments, payments, lab orders, and attachments sorted newest-first without Invalid Date', () => {
        const { container } = render(
            <PatientTimeline
                history={[{ id: 1, date: '2026-01-10T10:00:00Z', procedure: 'Composite Filling', notes: 'Tooth 14' }]}
                payments={[{ id: 2, date: '2026-03-01T12:00:00Z', amount: 1500 }]}
                labOrders={[{ id: 3, order_date: '2026-02-15T09:00:00Z', work_type: 'Zirconia Crown', status: 'Pending' }]}
                attachments={[{ id: 4, created_at: 'not-a-date', filename: 'xray-14.png', file_type: 'image/png' }]}
                t={createT('en')}
            />
        );

        const headings = screen.getAllByRole('heading', { level: 4 }).map((el) => el.textContent);
        expect(headings).toEqual([
            'Payment Received',
            'Lab Order: Zirconia Crown',
            'Composite Filling',
            'Attachment Uploaded: xray-14.png',
        ]);
        expect(screen.getByText('1500 EGP')).toBeInTheDocument();
        expect(container.textContent).not.toContain('Invalid Date');
        expect(container.querySelector('.start-\\[35px\\]')).toBeInTheDocument();
    });

    it('uses localized Arabic strings including currency label', () => {
        render(
            <PatientTimeline
                history={[]}
                payments={[{ id: 9, date: '2026-05-05T08:00:00Z', amount: 750 }]}
                labOrders={[{ id: 10, order_date: '2026-05-04T08:00:00Z', work_type: 'Crown' }]}
                attachments={[{ id: 11, created_at: '2026-05-03T08:00:00Z', filename: 'panoramic.jpg' }]}
                t={createT('ar')}
            />
        );

        expect(screen.getByText('750 ج.م')).toBeInTheDocument();
        expect(screen.getByText('طلب معمل: Crown')).toBeInTheDocument();
        expect(screen.getByText('ملف مرفق: panoramic.jpg')).toBeInTheDocument();
    });
});
