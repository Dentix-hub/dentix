import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';

const captured = vi.hoisted(() => ({ props: null }));

vi.mock('@fullcalendar/react', () => ({
    default: (props) => {
        captured.props = props;
        return <div data-testid="mock-fullcalendar" />;
    },
}));

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key, fallback) => (typeof fallback === 'string' ? fallback : key),
        i18n: { language: 'en', resolvedLanguage: 'en' },
    }),
}));

import WeeklyCalendar from './WeeklyCalendar';

const OVERNIGHT_APPT = {
    id: 77,
    patient_name: 'Overnight Patient',
    date_time: '2026-12-28T23:30:00',
    duration_minutes: 60,
    status: 'Scheduled',
};

const REGULAR_APPT = {
    id: 501,
    patient_name: 'Regular Patient',
    date_time: '2026-12-28T10:00:00',
    duration_minutes: 30,
    status: 'Scheduled',
};

describe('R-015 WeeklyCalendar overnight drag resolution', () => {
    beforeEach(() => {
        captured.props = null;
    });

    it('moves second segment forward one day relative to original clinic wall-clock start (reported defect)', () => {
        const onEventDrop = vi.fn();
        render(<WeeklyCalendar appointments={[OVERNIGHT_APPT]} onEventDrop={onEventDrop} />);

        const secondSegment = captured.props.events[1];
        expect(secondSegment).toMatchObject({
            id: '77:segment:1',
            start: '2026-12-29T00:00:00',
            end: '2026-12-29T00:30:00',
        });

        captured.props.eventDrop({
            event: { ...secondSegment, startStr: '2026-12-30T00:00:00' },
            delta: { years: 0, months: 0, days: 1, milliseconds: 0 },
        });

        expect(onEventDrop).toHaveBeenCalledTimes(1);
        expect(onEventDrop).toHaveBeenCalledWith(77, '2026-12-29T23:30:00');
    });

    it('moves second segment backward one day including across month/year boundary', () => {
        const onEventDrop = vi.fn();
        const yearEndOvernight = {
            id: 78,
            patient_name: 'New Year Overnight',
            date_time: '2027-01-01T23:30:00',
            duration_minutes: 60,
            status: 'Scheduled',
        };
        const { rerender } = render(
            <WeeklyCalendar appointments={[OVERNIGHT_APPT]} onEventDrop={onEventDrop} />,
        );

        const seg1Dec = captured.props.events[1];
        captured.props.eventDrop({
            event: { ...seg1Dec, startStr: '2026-12-28T00:00:00' },
            delta: { years: 0, months: 0, days: -1, milliseconds: 0 },
        });
        expect(onEventDrop).toHaveBeenLastCalledWith(77, '2026-12-27T23:30:00');

        rerender(<WeeklyCalendar appointments={[yearEndOvernight]} onEventDrop={onEventDrop} />);
        const seg1Jan = captured.props.events[1];
        expect(seg1Jan.start).toBe('2027-01-02T00:00:00');
        captured.props.eventDrop({
            event: { ...seg1Jan, startStr: '2027-01-01T00:00:00' },
            delta: { years: 0, months: 0, days: -1, milliseconds: 0 },
        });
        expect(onEventDrop).toHaveBeenLastCalledWith(78, '2026-12-31T23:30:00');
    });

    it('moves first segment forward and backward by full days', () => {
        const onEventDrop = vi.fn();
        render(<WeeklyCalendar appointments={[OVERNIGHT_APPT]} onEventDrop={onEventDrop} />);

        const firstSegment = captured.props.events[0];
        captured.props.eventDrop({
            event: { ...firstSegment, startStr: '2026-12-29T23:30:00' },
            delta: { days: 1 },
        });
        expect(onEventDrop).toHaveBeenLastCalledWith(77, '2026-12-29T23:30:00');

        captured.props.eventDrop({
            event: { ...firstSegment, startStr: '2026-12-26T23:30:00' },
            delta: { days: -2 },
        });
        expect(onEventDrop).toHaveBeenLastCalledWith(77, '2026-12-26T23:30:00');
    });

    it('handles sub-day and combined day+sub-day drags on both segments', () => {
        const onEventDrop = vi.fn();
        render(<WeeklyCalendar appointments={[OVERNIGHT_APPT]} onEventDrop={onEventDrop} />);

        const [firstSegment, secondSegment] = captured.props.events;

        // Second segment +30m
        captured.props.eventDrop({
            event: { ...secondSegment, startStr: '2026-12-29T00:30:00' },
            delta: { days: 0, milliseconds: 1800000 },
        });
        expect(onEventDrop).toHaveBeenLastCalledWith(77, '2026-12-29T00:00:00');

        // Second segment -15m
        captured.props.eventDrop({
            event: { ...secondSegment, startStr: '2026-12-28T23:45:00' },
            delta: { days: 0, milliseconds: -900000 },
        });
        expect(onEventDrop).toHaveBeenLastCalledWith(77, '2026-12-28T23:15:00');

        // Second segment +1 day +30m
        captured.props.eventDrop({
            event: { ...secondSegment, startStr: '2026-12-30T00:30:00' },
            delta: { days: 1, milliseconds: 1800000 },
        });
        expect(onEventDrop).toHaveBeenLastCalledWith(77, '2026-12-30T00:00:00');

        // First segment +45m
        captured.props.eventDrop({
            event: { ...firstSegment, startStr: '2026-12-29T00:15:00' },
            delta: { days: 0, milliseconds: 2700000 },
        });
        expect(onEventDrop).toHaveBeenLastCalledWith(77, '2026-12-29T00:15:00');

        // First segment -90m
        captured.props.eventDrop({
            event: { ...firstSegment, startStr: '2026-12-28T22:00:00' },
            delta: { days: 0, milliseconds: -5400000 },
        });
        expect(onEventDrop).toHaveBeenLastCalledWith(77, '2026-12-28T22:00:00');
    });

    it('preserves clinic wall clock without timezone drift or DST shift', () => {
        const onEventDrop = vi.fn();
        const usDstAppt = {
            id: 79,
            patient_name: 'US DST Overnight',
            date_time: '2026-03-07T23:30:00',
            duration_minutes: 60,
            status: 'Scheduled',
        };
        const cairoDstAppt = {
            id: 80,
            patient_name: 'Cairo DST Overnight',
            date_time: '2026-04-23T23:30:00',
            duration_minutes: 60,
            status: 'Scheduled',
        };
        const { rerender } = render(
            <WeeklyCalendar appointments={[OVERNIGHT_APPT]} onEventDrop={onEventDrop} />,
        );

        captured.props.eventDrop({
            event: { ...captured.props.events[1], startStr: '2026-12-30T00:00:00-05:00' },
            delta: { days: 1 },
        });
        expect(onEventDrop).toHaveBeenLastCalledWith(77, '2026-12-29T23:30:00');

        rerender(<WeeklyCalendar appointments={[usDstAppt]} onEventDrop={onEventDrop} />);
        captured.props.eventDrop({
            event: { ...captured.props.events[1], startStr: '2026-03-09T00:00:00-04:00' },
            delta: { days: 1 },
        });
        expect(onEventDrop).toHaveBeenLastCalledWith(79, '2026-03-08T23:30:00');

        rerender(<WeeklyCalendar appointments={[cairoDstAppt]} onEventDrop={onEventDrop} />);
        captured.props.eventDrop({
            event: { ...captured.props.events[1], startStr: '2026-04-25T00:00:00+03:00' },
            delta: { days: 1 },
        });
        expect(onEventDrop).toHaveBeenLastCalledWith(80, '2026-04-24T23:30:00');
    });

    it('falls back to oldEvent.startStr or rendered segment start when delta is omitted', () => {
        const onEventDrop = vi.fn();
        render(<WeeklyCalendar appointments={[OVERNIGHT_APPT]} onEventDrop={onEventDrop} />);

        const secondSegment = captured.props.events[1];

        captured.props.eventDrop({
            oldEvent: { startStr: '2026-12-29T00:00:00' },
            event: { ...secondSegment, startStr: '2026-12-30T00:00:00' },
        });
        expect(onEventDrop).toHaveBeenLastCalledWith(77, '2026-12-29T23:30:00');

        captured.props.eventDrop({
            event: { ...secondSegment, startStr: '2026-12-30T00:00:00' },
        });
        expect(onEventDrop).toHaveBeenLastCalledWith(77, '2026-12-29T23:30:00');
    });

    it('handles normal single-day appointment drags accurately', () => {
        const onEventDrop = vi.fn();
        render(<WeeklyCalendar appointments={[REGULAR_APPT]} onEventDrop={onEventDrop} />);

        expect(captured.props.events).toHaveLength(1);
        const event = captured.props.events[0];

        captured.props.eventDrop({
            event: { ...event, startStr: '2026-12-30T10:00:00' },
            delta: { days: 2 },
        });
        expect(onEventDrop).toHaveBeenLastCalledWith(501, '2026-12-30T10:00:00');

        captured.props.eventDrop({
            event: { ...event, startStr: '2026-12-27T10:00:00' },
            delta: { days: -1 },
        });
        expect(onEventDrop).toHaveBeenLastCalledWith(501, '2026-12-27T10:00:00');

        captured.props.eventDrop({
            event: { ...event, startStr: '2026-12-28T11:30:00' },
            delta: { days: 0, milliseconds: 5400000 },
        });
        expect(onEventDrop).toHaveBeenLastCalledWith(501, '2026-12-28T11:30:00');
    });

    it('preserves overnight visibility, appointment metadata, and existing callbacks', () => {
        const onEventClick = vi.fn();
        const onSelectSlot = vi.fn();
        const onRangeChange = vi.fn();
        render(
            <WeeklyCalendar
                appointments={[OVERNIGHT_APPT]}
                onEventClick={onEventClick}
                onSelectSlot={onSelectSlot}
                onRangeChange={onRangeChange}
            />,
        );

        expect(screen.getByTestId('mock-fullcalendar')).toBeInTheDocument();
        expect(captured.props.nextDayThreshold).toBe('00:00:00');
        expect(captured.props.events).toHaveLength(2);
        expect(captured.props.events[0].extendedProps.id).toBe(77);
        expect(captured.props.events[0].extendedProps.duration_minutes).toBe(60);
        expect(captured.props.events[1].extendedProps.id).toBe(77);
        expect(captured.props.events[1].extendedProps.duration_minutes).toBe(60);

        captured.props.eventClick({ event: captured.props.events[1] });
        expect(onEventClick).toHaveBeenCalledWith(captured.props.events[1].extendedProps);

        captured.props.select({ startStr: '2026-12-30T09:00:00' });
        expect(onSelectSlot).toHaveBeenCalledWith('2026-12-30T09:00:00');

        captured.props.datesSet({ startStr: '2026-11-29T00:00:00', endStr: '2027-01-10T00:00:00' });
        expect(onRangeChange).toHaveBeenCalledWith({ startDate: '2026-11-29', endDate: '2027-01-10' });
    });
});
