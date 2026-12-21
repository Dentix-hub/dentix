import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import WeeklyCalendar from './WeeklyCalendar';

vi.mock('@fullcalendar/react', () => ({
    default: ({ events = [], eventContent }) => (
        <div data-testid="mock-fullcalendar">
            {events.map((ev) => (
                <div key={ev.id} data-testid={`calendar-event-${ev.id}`}>
                    {eventContent
                        ? eventContent({ timeText: '11:00', event: ev })
                        : ev.title}
                </div>
            ))}
        </div>
    ),
}));

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key, fallback) => (typeof fallback === 'string' ? fallback : key),
        i18n: { language: 'ar', resolvedLanguage: 'ar' },
    }),
}));

describe('WeeklyCalendar late lab badge', () => {
    it('renders late lab badge on calendar events with matching alerts and omits it on others', () => {
        const alertsMap = new Map([
            [239, [{ order_id: 24, appointment_id: 239, status: 'in_progress' }]],
        ]);
        render(
            <WeeklyCalendar
                appointments={[
                    { id: 239, patient_name: 'مريض اختبار QA', date_time: '2026-12-21T11:00:00', status: 'Scheduled' },
                    { id: 240, patient_name: 'مريض آخر', date_time: '2026-12-21T12:00:00', status: 'Scheduled' },
                ]}
                alertsByAppointmentId={alertsMap}
            />,
        );

        const eventWithAlert = screen.getByTestId('calendar-event-239');
        expect(eventWithAlert).toHaveTextContent('مريض اختبار QA');
        expect(eventWithAlert.querySelector('[data-testid="calendar-late-lab-badge"]')).not.toBeNull();
        expect(eventWithAlert).toHaveTextContent('شغل المعمل لسه عند المعمل');

        const eventWithoutAlert = screen.getByTestId('calendar-event-240');
        expect(eventWithoutAlert).toHaveTextContent('مريض آخر');
        expect(eventWithoutAlert.querySelector('[data-testid="calendar-late-lab-badge"]')).toBeNull();
    });
});
