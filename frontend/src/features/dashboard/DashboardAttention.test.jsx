import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import i18n from '@/i18n';
import DashboardAttention from './DashboardAttention';

const alert = {
    appointment_id: 11,
    appointment_date_time: '2026-02-14T11:00:00',
    order_id: 15,
    patient_id: 22,
    patient_name: 'Sample patient',
    laboratory_phone: '+20 000 000',
};
const summary = {
    enabled: true,
    patients_count: 12,
    is_approximate: true,
    parked_value_egp: '57000.00',
    attributed_revenue_egp: '1100.00',
    attribution_window_days: 30,
};

describe('Dashboard attention strip', () => {
    beforeEach(async () => { await i18n.changeLanguage('en'); });
    afterEach(() => vi.restoreAllMocks());

    it('does not show an alert when both sources are empty or disabled', () => {
        const { container, rerender } = render(<DashboardAttention />);
        expect(container).toBeEmptyDOMElement();
        rerender(<DashboardAttention alerts={[]} summary={{ ...summary, enabled: false }} />);
        expect(container).toBeEmptyDOMElement();
    });

    it('counts orders once and keeps each appointment, contact and order action in the drawer', async () => {
        const onOpenOrder = vi.fn();
        const alerts = [
            alert,
            { ...alert, appointment_id: 12, appointment_date_time: '2026-02-14T14:30:00', laboratory_phone: null },
        ];
        render(<DashboardAttention alerts={alerts} onOpenOrder={onOpenOrder} />);
        const trigger = screen.getByRole('button', { name: /pending lab orders.*1/i });
        expect(screen.queryByText(alert.patient_name)).not.toBeInTheDocument();
        trigger.focus();
        fireEvent.click(trigger);
        const drawer = screen.getByRole('dialog');
        expect(drawer).toHaveAttribute('data-dentix-overlay', 'drawer');
        expect(within(drawer).getAllByText(alert.patient_name)).toHaveLength(2);
        expect(within(drawer).getByRole('link', { name: 'Call lab' })).toHaveAttribute('href', 'tel:+20 000 000');
        const orders = within(drawer).getAllByRole('link', { name: 'Open order' });
        expect(orders[1]).toHaveAttribute('href', '/patients/22?tab=labs');
        fireEvent.click(orders[1]);
        expect(onOpenOrder).toHaveBeenCalledWith(alerts[1]);
        fireEvent.keyDown(drawer, { key: 'Escape' });
        await waitFor(() => expect(trigger).toHaveFocus());
        expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    });

    it('uses a phone sheet for Arabic treatment follow-up and unmounts details when disabled', async () => {
        await i18n.changeLanguage('ar');
        vi.spyOn(window, 'matchMedia').mockReturnValue({ matches: true });
        const { rerender } = render(<DashboardAttention alerts={[alert]} summary={summary} />, { wrapper: MemoryRouter });
        expect(screen.queryByTestId('parked-revenue-card')).not.toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: /١٢/ }));
        const sheet = screen.getByRole('dialog');
        expect(sheet).toHaveAttribute('data-dentix-overlay', 'bottom-sheet');
        expect(within(sheet).getByText('تقدير تقريبي')).toBeInTheDocument();
        expect(sheet).toHaveTextContent('٥٧٬٠٠٠');
        expect(sheet).toHaveTextContent('١٬١٠٠');
        expect(within(sheet).getByRole('link')).toHaveAttribute('href', '/recovery');
        rerender(<DashboardAttention alerts={[alert]} summary={{ enabled: false }} />);
        expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    });

    it('keeps follow-up history reachable without flagging zero candidates for attention', () => {
        render(<DashboardAttention summary={{ ...summary, patients_count: 0 }} />, { wrapper: MemoryRouter });
        expect(screen.queryByText('Needs attention')).not.toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Treatment follow-up' }));
        expect(screen.getByRole('link')).toHaveAttribute('href', '/recovery');
    });
});
