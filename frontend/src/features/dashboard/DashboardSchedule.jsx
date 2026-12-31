import { useState } from 'react';
import { Link } from 'react-router-dom';
import { ChevronRight, FlaskConical } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { Badge } from '@/shared/ui';

// Keep the same groups for filter counts and row badges, including legacy aliases.
const groups = {
    waiting: { variant: 'warning', statuses: ['Waiting', 'Arrived'] },
    in_chair: { variant: 'info', statuses: ['In-Chair', 'In Chair', 'In Progress'] },
    scheduled: { variant: 'default', statuses: ['Scheduled'] },
    completed: { variant: 'success', statuses: ['Completed'] },
    postponed: { variant: 'warning', statuses: ['Postponed'] },
    no_show: { variant: 'danger', statuses: ['No Show'] },
};
const statusGroups = new Map(Object.entries(groups).flatMap(([key, group]) =>
    group.statuses.map(status => [status, key])
));

export default function DashboardSchedule({ appointments, alertsByAppointmentId, countLabel, onOpenSchedule }) {
    const { t, i18n } = useTranslation();
    const [filter, setFilter] = useState('all');
    const locale = i18n.resolvedLanguage?.startsWith('ar') ? 'ar-EG' : 'en-US';

    const counts = new Map();
    for (const appointment of appointments) {
        const key = statusGroups.get(appointment.status);
        if (key) counts.set(key, (counts.get(key) || 0) + 1);
    }
    const selected = counts.has(filter) ? filter : 'all';
    const visible = selected === 'all' ? appointments :
        appointments.filter(appointment => statusGroups.get(appointment.status) === selected);

    return (
        <>
            <div role="group" aria-label={t('dashboard.schedule_filter')}
                className="flex min-w-0 items-center gap-2 overflow-x-auto border-b border-border px-3 sm:gap-6 sm:px-5">
                {['all', ...Object.keys(groups).filter(key => counts.has(key))].map(key => (
                    <button
                        key={key}
                        type="button"
                        aria-pressed={selected === key}
                        onClick={() => setFilter(key)}
                        className={`min-h-11 shrink-0 border-b-2 px-1 text-xs font-semibold tabular-nums focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-focus sm:text-sm ${
                            selected === key ? 'border-primary-700 text-primary-700 dark:border-primary-400 dark:text-primary-300' :
                                'border-transparent text-text-secondary hover:text-text-primary'
                        }`}
                    >
                        {key === 'all' ? t('common.all') : t(`appointments.status.${key}`)}
                        {' '}
                        <span className="rounded-control bg-surface-subtle px-1 py-0.5 text-xs">
                            {key === 'all' ? <span data-testid="dashboard-today-count">{countLabel}</span> : counts.get(key)}
                        </span>
                    </button>
                ))}
            </div>
            <div data-testid="dashboard-today-list"
                className="max-h-[32rem] min-w-0 divide-y divide-border overflow-y-auto">
                {visible.map(appointment => {
                    const key = statusGroups.get(appointment.status);
                    const waiting = key === 'waiting';
                    const alert = alertsByAppointmentId?.get(appointment.id)?.[0];
                    return (
                        <div className="group relative flex min-w-0 items-center hover:bg-surface-hover" key={appointment.id}>
                            <button
                                type="button"
                                onClick={onOpenSchedule}
                                className="flex min-h-[68px] min-w-0 flex-1 items-center gap-2 ps-2 pe-1 sm:min-h-[72px] text-start focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-focus sm:gap-3 sm:px-5"
                            >
                                <time dateTime={appointment.date_time} dir="ltr"
                                    className={`w-14 shrink-0 text-center text-xs font-bold tabular-nums sm:w-[70px] sm:text-sm ${waiting ? 'text-teal-700 dark:text-teal-300' : 'text-text-primary'}`}>
                                    {new Date(appointment.date_time).toLocaleTimeString(locale, { hour: 'numeric', minute: '2-digit' })}
                                </time>
                                <span aria-hidden="true" className="flex w-2 shrink-0 flex-col items-center self-stretch">
                                    <span className="w-px flex-1 bg-border group-first:invisible" />
                                    <span className={`my-1 h-2.5 w-2.5 rounded-full border-2 ${waiting ? 'border-teal-600 bg-teal-600 ring-2 ring-teal-100 dark:ring-teal-900' : 'border-border-strong'}`} />
                                    <span className="w-px flex-1 bg-border group-last:invisible" />
                                </span>
                                <span className="min-w-0 flex-1 py-2">
                                    <strong className="block break-words text-sm text-text-primary [overflow-wrap:anywhere] sm:text-base" dir="auto">
                                        {appointment.patient_name}
                                    </strong>
                                    <span className="mt-1 line-clamp-2 break-words text-xs text-text-secondary" dir="auto">
                                        {appointment.notes || t('appointments.table.regular_visit')}
                                    </span>
                                </span>
                                <Badge variant={groups[key]?.variant} size="xs" shape="square" className="max-w-[35%] shrink-0 break-words text-center">
                                    {key ? t(`appointments.status.${key}`) : appointment.status || t('appointments.status.scheduled')}
                                </Badge>
                                {!alert && <ChevronRight className="mx-1.5 shrink-0 text-text-muted rtl:rotate-180" size={16} aria-hidden="true" />}
                            </button>
                            {alert && (
                                <Link
                                    to={`/patients/${alert.patient_id}?tab=labs`}
                                    aria-label={`${appointment.patient_name} — ${t('labs.late_badge.open_order')}`}
                                    title={t('labs.late_badge.per_patient_note')}
                                    className="flex h-11 w-11 shrink-0 items-center justify-center rounded-control text-amber-800 hover:bg-amber-50 focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-focus dark:text-amber-300 dark:hover:bg-amber-950"
                                >
                                    <FlaskConical size={17} aria-hidden="true" />
                                </Link>
                            )}
                        </div>
                    );
                })}
            </div>
        </>
    );
}
