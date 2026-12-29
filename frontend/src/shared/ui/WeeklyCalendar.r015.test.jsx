import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';

const captured = vi.hoisted(() => ({
    props: null,
    mountCount: 0,
    unmountCount: 0,
}));

vi.mock('@fullcalendar/react', async () => {
    const React = await import('react');
    return {
        default: function MockFullCalendar(props) {
            captured.props = props;
            const [view, setView] = React.useState('dayGridMonth');
            const [date, setDate] = React.useState('2027-01-15');
            React.useEffect(() => {
                captured.mountCount += 1;
                return () => {
                    captured.unmountCount += 1;
                };
            }, []);
            return (
                <div data-testid="mock-fullcalendar">
                    <span data-testid="mock-fc-state">{view}:{date}</span>
                    <button
                        type="button"
                        onClick={() => {
                            setView('timeGridWeek');
                            setDate('2027-01-20');
                        }}
                    >
                        navigate custom
                    </button>
                </div>
            );
        },
    };
});

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key, fallback) => (typeof fallback === 'string' ? fallback : key),
        i18n: { language: 'en', resolvedLanguage: 'en' },
    }),
}));

import WeeklyCalendar from './WeeklyCalendar';

describe('R-015 WeeklyCalendar overnight spillover', () => {
    beforeEach(() => {
        captured.props = null;
        captured.mountCount = 0;
        captured.unmountCount = 0;
    });

    afterEach(() => {
        vi.useRealTimers();
    });

    it('sets nextDayThreshold to midnight so overnight appointments spill into the next day cell', () => {
        render(<WeeklyCalendar appointments={[]} />);
        expect(captured.props).not.toBeNull();
        expect(captured.props.nextDayThreshold).toBe('00:00:00');
    });

    it('splits a crossing-midnight appointment into one visible segment per clinic day', () => {
        render(
            <WeeklyCalendar
                appointments={[
                    {
                        id: 77,
                        patient_name: 'Overnight Patient',
                        date_time: '2026-12-28T23:30:00',
                        duration_minutes: 60,
                        status: 'Scheduled',
                    },
                ]}
            />,
        );

        expect(screen.getByTestId('mock-fullcalendar')).toBeInTheDocument();
        expect(captured.props.events).toHaveLength(2);
        expect(captured.props.events[0]).toMatchObject({
            id: '77',
            title: 'Overnight Patient',
            start: '2026-12-28T23:30:00',
            end: '2026-12-29T00:00:00',
        });
        expect(captured.props.events[1]).toMatchObject({
            id: '77:segment:1',
            title: 'Overnight Patient',
            start: '2026-12-29T00:00:00',
            end: '2026-12-29T00:30:00',
        });
        expect(captured.props.events[0].extendedProps.id).toBe(77);
        expect(captured.props.events[1].extendedProps.id).toBe(77);
    });

    it('uses a live advancing clinic wall clock at non-noon instead of a fixed 12:00:00 anchor', () => {
        vi.useFakeTimers();
        vi.setSystemTime(new Date('2026-12-29T08:10:30Z')); // Cairo 10:10:30 (UTC+2)

        render(
            <WeeklyCalendar
                appointments={[]}
                clinicTimeZone="Africa/Cairo"
                clinicToday="2026-12-29"
            />,
        );

        expect(typeof captured.props.now).toBe('function');
        expect(captured.props.now()).toBe('2026-12-29T10:10:30');

        vi.setSystemTime(new Date('2026-12-29T09:40:30Z')); // Cairo 11:40:30
        expect(captured.props.now()).toBe('2026-12-29T11:40:30');

        // Viewer UTC/New York is still on Dec 29 while Cairo has crossed to Dec 30.
        vi.setSystemTime(new Date('2026-12-29T22:10:30Z'));
        expect(captured.props.now()).toBe('2026-12-30T00:10:30');
    });

    it('preserves custom navigation and week view across clinic midnight without remounting', () => {
        const { rerender } = render(
            <WeeklyCalendar
                appointments={[]}
                clinicTimeZone="Africa/Cairo"
                clinicToday="2027-01-15"
            />,
        );

        expect(captured.mountCount).toBe(1);
        fireEvent.click(screen.getByRole('button', { name: 'navigate custom' }));
        expect(screen.getByTestId('mock-fc-state')).toHaveTextContent('timeGridWeek:2027-01-20');

        rerender(
            <WeeklyCalendar
                appointments={[]}
                clinicTimeZone="Africa/Cairo"
                clinicToday="2027-01-16"
            />,
        );

        expect(captured.mountCount).toBe(1);
        expect(captured.unmountCount).toBe(0);
        expect(screen.getByTestId('mock-fc-state')).toHaveTextContent('timeGridWeek:2027-01-20');
    });
});
