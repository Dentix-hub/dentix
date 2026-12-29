import React, { useMemo, useCallback, useRef } from 'react';
import FullCalendar from '@fullcalendar/react';
import arLocale from '@fullcalendar/core/locales/ar';
import dayGridPlugin from '@fullcalendar/daygrid';
import timeGridPlugin from '@fullcalendar/timegrid';
import interactionPlugin from '@fullcalendar/interaction';
import listPlugin from '@fullcalendar/list';
import { FlaskConical } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { computeWallClockEndIso, getClinicWallClockIso } from '@/utils/dateTime';
import './WeeklyCalendar.css';

const _pad2 = (value) => String(value).padStart(2, '0');

const _parseWallClockParts = (value) => {
    if (!value || typeof value !== 'string') return null;
    const match = /^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2}))?/.exec(value.trim());
    if (!match) return null;
    return {
        year: Number(match[1]),
        month: Number(match[2]),
        day: Number(match[3]),
        hour: Number(match[4]),
        minute: Number(match[5]),
        second: Number(match[6] || 0),
    };
};

const _parseWallClockMs = (value) => {
    const parts = _parseWallClockParts(value);
    if (!parts) return null;
    return Date.UTC(parts.year, parts.month - 1, parts.day, parts.hour, parts.minute, parts.second);
};

const _hasDurationDelta = (delta) => (
    delta != null
    && typeof delta === 'object'
    && ['years', 'months', 'days', 'milliseconds'].some((key) => typeof delta[key] === 'number' && Number.isFinite(delta[key]))
);

const _applyDurationToWallClock = (wallClockIso, delta) => {
    const parts = _parseWallClockParts(wallClockIso);
    if (!parts) return null;
    const years = typeof delta.years === 'number' && Number.isFinite(delta.years) ? delta.years : 0;
    const months = typeof delta.months === 'number' && Number.isFinite(delta.months) ? delta.months : 0;
    const days = typeof delta.days === 'number' && Number.isFinite(delta.days) ? delta.days : 0;
    const milliseconds = typeof delta.milliseconds === 'number' && Number.isFinite(delta.milliseconds) ? delta.milliseconds : 0;

    let year = parts.year;
    let monthIndex = parts.month - 1;
    let day = parts.day;
    if (years !== 0 || months !== 0) {
        const totalMonths = year * 12 + monthIndex + years * 12 + months;
        year = Math.floor(totalMonths / 12);
        monthIndex = ((totalMonths % 12) + 12) % 12;
        const maxDay = new Date(Date.UTC(year, monthIndex + 1, 0)).getUTCDate();
        day = Math.min(day, maxDay);
    }

    const baseMs = Date.UTC(year, monthIndex, day, parts.hour, parts.minute, parts.second);
    return _formatWallClockMs(baseMs + days * 86400000 + milliseconds);
};

const resolveDroppedDateTime = (info, segmentsById) => {
    const { event, oldEvent, delta } = info;
    const originalDateTime = event.extendedProps?.date_time;
    if (originalDateTime && _hasDurationDelta(delta)) {
        const shifted = _applyDurationToWallClock(originalDateTime, delta);
        if (shifted) return shifted;
    }

    const newSegmentMs = _parseWallClockMs(event.startStr);
    if (originalDateTime) {
        const originalMs = _parseWallClockMs(originalDateTime);
        const oldSegmentStart = oldEvent?.startStr ?? segmentsById?.get(String(event.id))?.start;
        const oldSegmentMs = _parseWallClockMs(oldSegmentStart);
        if (originalMs != null && newSegmentMs != null && oldSegmentMs != null) {
            return _formatWallClockMs(originalMs + (newSegmentMs - oldSegmentMs));
        }
    }

    if (newSegmentMs != null) {
        return _formatWallClockMs(newSegmentMs);
    }
    return event.startStr;
};

const _formatWallClockMs = (ms) => {
    const date = new Date(ms);
    return `${date.getUTCFullYear()}-${_pad2(date.getUTCMonth() + 1)}-${_pad2(date.getUTCDate())}T${_pad2(date.getUTCHours())}:${_pad2(date.getUTCMinutes())}:${_pad2(date.getUTCSeconds())}`;
};

const buildCalendarSegments = (appt, endIso, extendedProps, className) => {
    const base = {
        title: appt.patient_name || '',
        extendedProps,
        className,
    };
    const startMs = _parseWallClockMs(appt.date_time);
    const endMs = _parseWallClockMs(endIso);
    if (startMs == null || endMs == null || endMs <= startMs) {
        return [{ ...base, id: String(appt.id), start: appt.date_time, end: endIso }];
    }

    // Day-grid treats a multi-day segment as one absolutely-positioned block inside
    // its first day cell. Split overnight appointments at local midnight so each
    // clinic day gets a visible segment in its own cell.
    const segments = [];
    let cursor = startMs;
    while (cursor < endMs) {
        const nextMidnight = Math.floor(cursor / 86400000) * 86400000 + 86400000;
        const segmentEnd = Math.min(endMs, nextMidnight);
        const index = segments.length;
        segments.push({
            ...base,
            id: index === 0 ? String(appt.id) : `${appt.id}:segment:${index}`,
            start: _formatWallClockMs(cursor),
            end: _formatWallClockMs(segmentEnd),
        });
        cursor = segmentEnd;
    }
    return segments;
};

const WeeklyCalendar = ({
    appointments,
    alertsByAppointmentId = null,
    clinicToday = null,
    clinicTimeZone = null,
    onEventClick,
    onEventDrop,
    onSelectSlot,
    onRangeChange,
}) => {
    const { t, i18n } = useTranslation();
    const isRtl = i18n.language?.startsWith('ar');
    const clinicTimeZoneRef = useRef(clinicTimeZone);
    clinicTimeZoneRef.current = clinicTimeZone;
    const clinicNow = useCallback(() => getClinicWallClockIso(clinicTimeZoneRef.current), []);

    const { events, segmentsById } = useMemo(() => {
        const list = appointments.flatMap(appt => {
            const endIso = computeWallClockEndIso(appt.date_time, appt.duration_minutes || 30) || appt.date_time;
            const extendedProps = {
                ...appt,
                labAlerts: alertsByAppointmentId?.get?.(appt.id) || [],
            };
            const className = `appt-status-${String(appt.status || 'scheduled').toLowerCase().replace(/\s+/g, '-')}`;
            return buildCalendarSegments(appt, endIso, extendedProps, className)
                .map(segment => ({
                    ...segment,
                    title: appt.patient_name || t('appointments.table.patient'),
                }));
        });
        return {
            events: list,
            segmentsById: new Map(list.map(segment => [String(segment.id), segment])),
        };
    }, [appointments, alertsByAppointmentId, t]);

    const renderEventContent = useCallback((eventInfo) => {
        const labAlerts = eventInfo.event.extendedProps?.labAlerts || [];
        const hasLateLab = labAlerts.length > 0;
        const badgeLabel = t('labs.late_badge.title', 'شغل المعمل لسه عند المعمل');
        return (
            <div className="flex min-w-0 flex-col gap-0.5 overflow-hidden px-0.5 leading-tight">
                <div className="flex min-w-0 items-center gap-1 truncate">
                    {eventInfo.timeText ? (
                        <span className="shrink-0 font-semibold tabular-nums">{eventInfo.timeText}</span>
                    ) : null}
                    <span className="truncate font-medium">{eventInfo.event.title}</span>
                </div>
                {hasLateLab ? (
                    <span
                        data-testid="calendar-late-lab-badge"
                        title={badgeLabel}
                        className="inline-flex max-w-full items-center gap-1 truncate rounded bg-amber-100/95 px-1 py-0.5 text-xs font-bold text-amber-950"
                    >
                        <FlaskConical size={10} className="shrink-0" aria-hidden="true" />
                        <span className="truncate">{badgeLabel}</span>
                    </span>
                ) : null}
            </div>
        );
    }, [t]);

    return (
        <div className="weekly-calendar-container animate-in fade-in duration-500 h-[65dvh] min-h-[420px] md:h-[700px]">
            <FullCalendar
                plugins={[dayGridPlugin, timeGridPlugin, interactionPlugin, listPlugin]}
                initialView="dayGridMonth"
                initialDate={clinicToday || undefined}
                now={clinicNow}
                headerToolbar={{
                    left: isRtl ? 'timeGridWeek,dayGridMonth,listWeek' : 'prev,next today',
                    center: 'title',
                    right: isRtl ? 'prev,next today' : 'dayGridMonth,timeGridWeek,listWeek'
                }}
                direction={isRtl ? 'rtl' : 'ltr'}
                locales={[arLocale]}
                locale={i18n.language}
                buttonText={{
                    today: t('appointments.calendar.today', isRtl ? 'اليوم' : 'Today'),
                    month: t('appointments.calendar.month', isRtl ? 'شهر' : 'Month'),
                    week: t('appointments.calendar.week', isRtl ? 'أسبوع' : 'Week'),
                    list: t('appointments.calendar.list', isRtl ? 'قائمة' : 'List'),
                }}
                events={events}
                eventContent={renderEventContent}
                editable={true}
                selectable={true}
                selectMirror={true}
                dayMaxEvents={true}
                nextDayThreshold="00:00:00"
                weekends={true}
                nowIndicator={true}
                slotMinTime="08:00:00"
                slotMaxTime="24:00:00"
                allDaySlot={false}
                datesSet={(info) => {
                    if (onRangeChange) {
                        onRangeChange({
                            startDate: info.startStr?.slice(0, 10),
                            endDate: info.endStr?.slice(0, 10),
                        });
                    }
                }}
                eventClick={(info) => onEventClick && onEventClick(info.event.extendedProps)}
                eventDrop={(info) => {
                    const { event } = info;
                    const appointmentId = event.extendedProps?.id ?? event.id;
                    const droppedStart = resolveDroppedDateTime(info, segmentsById);
                    onEventDrop && onEventDrop(appointmentId, droppedStart);
                }}
                select={(info) => onSelectSlot && onSelectSlot(info.startStr)}
                height="100%"
                eventTimeFormat={{
                    hour: 'numeric',
                    minute: '2-digit',
                    meridiem: 'short'
                }}
                slotLabelFormat={{
                    hour: 'numeric',
                    minute: '2-digit',
                    omitZeroMinute: false,
                    meridiem: 'short'
                }}
            />
        </div>
    );
};

export default React.memo(WeeklyCalendar);
