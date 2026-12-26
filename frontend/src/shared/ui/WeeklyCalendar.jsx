import React, { useMemo, useCallback } from 'react';
import FullCalendar from '@fullcalendar/react';
import arLocale from '@fullcalendar/core/locales/ar';
import dayGridPlugin from '@fullcalendar/daygrid';
import timeGridPlugin from '@fullcalendar/timegrid';
import interactionPlugin from '@fullcalendar/interaction';
import listPlugin from '@fullcalendar/list';
import { FlaskConical } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { computeWallClockEndIso } from '@/utils/dateTime';
import './WeeklyCalendar.css';

const WeeklyCalendar = ({
    appointments,
    alertsByAppointmentId = null,
    onEventClick,
    onEventDrop,
    onSelectSlot,
    onRangeChange,
}) => {
    const { t, i18n } = useTranslation();
    const isRtl = i18n.language?.startsWith('ar');

    const events = useMemo(() => {
        return appointments.map(appt => ({
            id: appt.id.toString(),
            title: appt.patient_name || t('appointments.table.patient'),
            start: appt.date_time,
            end: computeWallClockEndIso(appt.date_time, appt.duration_minutes || 30) || appt.date_time,
            extendedProps: {
                ...appt,
                labAlerts: alertsByAppointmentId?.get?.(appt.id) || [],
            },
            className: `appt-status-${String(appt.status || 'scheduled').toLowerCase().replace(/\s+/g, '-')}`
        }));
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
                    onEventDrop && onEventDrop(event.id, event.startStr);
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
