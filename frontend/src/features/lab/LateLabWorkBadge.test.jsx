import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import LateLabWorkBadge, { UpcomingLabAlertsPanel } from './LateLabWorkBadge';

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key, arg2, arg3) => {
            if (typeof arg2 === 'object' && arg2 !== null && 'defaultValue' in arg2) {
                return arg2.defaultValue;
            }
            if (typeof arg2 === 'string') return arg2;
            if (typeof arg3 === 'string') return arg3;
            return key;
        },
        i18n: { language: 'ar', resolvedLanguage: 'ar' },
    }),
}));

const SAMPLE_ALERT = {
    appointment_id: 11,
    appointment_date_time: '2026-01-16T10:30:00',
    appointment_status: 'Scheduled',
    patient_id: 42,
    patient_name: 'Ahmed Ali',
    order_id: 77,
    work_type: 'Zirconia Crown',
    status: 'in_progress',
    delivery_date: '2026-01-15T00:00:00',
    laboratory_id: 5,
    laboratory_name: 'Elite Dental Lab',
    laboratory_phone: '+20 101 234 5678',
};

describe('LateLabWorkBadge', () => {
    it('renders nothing when alerts is empty or null', () => {
        const { container, rerender } = render(<LateLabWorkBadge alerts={[]} />);
        expect(container.firstChild).toBeNull();
        rerender(<LateLabWorkBadge alerts={null} />);
        expect(container.firstChild).toBeNull();
    });

    it('renders per-patient copy, tel link, and open-order link', () => {
        render(<LateLabWorkBadge alerts={[SAMPLE_ALERT]} />);

        expect(screen.getByTestId('late-lab-work-badge')).toBeInTheDocument();
        expect(screen.getByText('شغل المعمل لسه عند المعمل')).toBeInTheDocument();
        expect(screen.getByText('لهذا المريض طلب معمل لم يصل للعيادة بعد')).toBeInTheDocument();
        expect(screen.getByText(/Zirconia Crown · Elite Dental Lab/)).toBeInTheDocument();

        const telLink = screen.getByRole('link', { name: /اتصال بالمعمل/ });
        expect(telLink).toHaveAttribute('href', 'tel:+20 101 234 5678');

        const orderLink = screen.getByRole('link', { name: /فتح الطلب/ });
        expect(orderLink).toHaveAttribute('href', '/patients/42?tab=labs');
    });

    it('omits tel link when laboratory_phone is missing', () => {
        render(
            <LateLabWorkBadge
                alerts={[{ ...SAMPLE_ALERT, laboratory_phone: null }]}
            />,
        );
        expect(screen.queryByRole('link', { name: /اتصال بالمعمل/ })).not.toBeInTheDocument();
        expect(screen.getByRole('link', { name: /فتح الطلب/ })).toHaveAttribute('href', '/patients/42?tab=labs');
    });

    it('calls onOpenOrder without bubbling click to parent', () => {
        const parentClick = vi.fn();
        const onOpenOrder = vi.fn();
        render(
            <div onClick={parentClick}>
                <LateLabWorkBadge alerts={[SAMPLE_ALERT]} onOpenOrder={onOpenOrder} />
            </div>,
        );

        fireEvent.click(screen.getByRole('link', { name: /فتح الطلب/ }));
        expect(onOpenOrder).toHaveBeenCalledTimes(1);
        expect(onOpenOrder).toHaveBeenCalledWith(SAMPLE_ALERT);
        expect(parentClick).not.toHaveBeenCalled();
    });

    it('renders UpcomingLabAlertsPanel only when alerts exist', () => {
        const { container, rerender } = render(<UpcomingLabAlertsPanel alerts={[]} />);
        expect(container.firstChild).toBeNull();

        const onOpenOrder = vi.fn();
        rerender(<UpcomingLabAlertsPanel alerts={[SAMPLE_ALERT]} onOpenOrder={onOpenOrder} />);
        expect(screen.getByTestId('upcoming-lab-alerts-panel')).toBeInTheDocument();
        expect(screen.getByText('Ahmed Ali')).toBeInTheDocument();
        fireEvent.click(screen.getByRole('link', { name: /فتح الطلب/ }));
        expect(onOpenOrder).toHaveBeenCalledWith(SAMPLE_ALERT);
    });
});
