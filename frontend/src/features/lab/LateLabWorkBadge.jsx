import { useTranslation } from 'react-i18next';
import { ExternalLink, FlaskConical, Phone } from 'lucide-react';

function sanitizeTelHref(rawPhone) {
    if (!rawPhone) return null;
    const cleaned = String(rawPhone).replace(/[^+\d\-\s()]/g, '').trim();
    if (!/\d/.test(cleaned)) return null;
    return `tel:${cleaned}`;
}

function formatExpectedDate(isoValue, isArabic) {
    if (!isoValue) return null;
    const datePart = String(isoValue).split('T')[0];
    const parsed = new Date(`${datePart}T00:00:00`);
    if (Number.isNaN(parsed.getTime())) return datePart;
    try {
        return new Intl.DateTimeFormat(isArabic ? 'ar-EG' : 'en-US', {
            month: 'short',
            day: 'numeric',
        }).format(parsed);
    } catch {
        return datePart;
    }
}

function formatAppointmentTime(isoValue, isArabic) {
    if (!isoValue) return null;
    const parsed = new Date(isoValue);
    if (Number.isNaN(parsed.getTime())) return null;
    try {
        return parsed.toLocaleString(isArabic ? 'ar-EG' : 'en-US', {
            month: 'short',
            day: 'numeric',
            hour: '2-digit',
            minute: '2-digit',
        });
    } catch {
        return String(isoValue);
    }
}

export default function LateLabWorkBadge({
    alerts = [],
    compact = false,
    className = '',
    onOpenOrder,
}) {
    const { t, i18n } = useTranslation();
    const isArabic = String(i18n?.resolvedLanguage || i18n?.language || 'ar')
        .toLowerCase()
        .startsWith('ar');

    if (!Array.isArray(alerts) || alerts.length === 0) {
        return null;
    }

    const handleOpenOrder = (event, alert) => {
        event.stopPropagation();
        if (typeof onOpenOrder === 'function') {
            event.preventDefault();
            onOpenOrder(alert);
        }
    };

    const stopOnly = (event) => {
        event.stopPropagation();
    };

    return (
        <div
            role="note"
            data-testid="late-lab-work-badge"
            onPointerDown={stopOnly}
            onClick={stopOnly}
            className={`min-w-0 rounded-control border border-amber-200 bg-amber-50 text-amber-900 dark:border-amber-800/60 dark:bg-amber-950/40 dark:text-amber-200 ${compact ? 'px-2.5 py-2' : 'p-3'} ${className}`}
        >
            <div className="flex min-w-0 items-start gap-2">
                <FlaskConical
                    size={compact ? 14 : 16}
                    className="mt-0.5 shrink-0 text-amber-700 dark:text-amber-300"
                    aria-hidden="true"
                />
                <div className="min-w-0 flex-1 space-y-1">
                    <p className="text-xs font-semibold leading-snug">
                        {t('labs.late_badge.title', 'شغل المعمل لسه عند المعمل')}
                    </p>
                    <p className="text-xs leading-snug text-amber-800 dark:text-amber-300">
                        {t(
                            'labs.late_badge.per_patient_note',
                            'لهذا المريض طلب معمل لم يصل للعيادة بعد',
                        )}
                    </p>
                    <ul className="space-y-1.5 pt-1">
                        {alerts.map((alert) => {
                            const telHref = sanitizeTelHref(alert.laboratory_phone);
                            const expectedDate = formatExpectedDate(alert.delivery_date, isArabic);
                            const orderHref = `/patients/${alert.patient_id}?tab=labs`;
                            return (
                                <li
                                    key={`${alert.appointment_id}-${alert.order_id}`}
                                    className="flex min-w-0 flex-wrap items-center justify-between gap-x-3 gap-y-1 border-t border-amber-200/80 pt-1.5 text-xs dark:border-amber-800/50"
                                >
                                    <div className="min-w-0 flex-1 space-y-0.5">
                                        <span className="block truncate font-medium" dir="auto">
                                            {[alert.work_type, alert.laboratory_name]
                                                .filter(Boolean)
                                                .join(' · ') || `#${alert.order_id}`}
                                        </span>
                                        {expectedDate && (
                                            <span className="block text-xs text-amber-800 dark:text-amber-300 tabular-nums">
                                                {t('labs.late_badge.expected_date', {
                                                    date: expectedDate,
                                                    defaultValue: `موعد الاستلام: ${expectedDate}`,
                                                })}
                                            </span>
                                        )}
                                    </div>
                                    <div className="flex shrink-0 flex-wrap items-center gap-2">
                                        {telHref && (
                                            <a
                                                href={telHref}
                                                onPointerDown={stopOnly}
                                                onClick={stopOnly}
                                                className="inline-flex min-h-7 items-center gap-1 rounded-control border border-amber-300 bg-surface px-2 py-0.5 text-xs font-medium text-amber-900 transition-colors hover:bg-amber-100 dark:border-amber-700 dark:bg-amber-950/60 dark:text-amber-100 dark:hover:bg-amber-900/60"
                                                dir="ltr"
                                            >
                                                <Phone size={12} aria-hidden="true" />
                                                <span>{t('labs.late_badge.call_lab', 'اتصال بالمعمل')}</span>
                                            </a>
                                        )}
                                        <a
                                            href={orderHref}
                                            onPointerDown={stopOnly}
                                            onClick={(event) => handleOpenOrder(event, alert)}
                                            className="inline-flex min-h-7 items-center gap-1 rounded-control border border-amber-300 bg-surface px-2 py-0.5 text-xs font-medium text-amber-900 transition-colors hover:bg-amber-100 dark:border-amber-700 dark:bg-amber-950/60 dark:text-amber-100 dark:hover:bg-amber-900/60"
                                        >
                                            <span>{t('labs.late_badge.open_order', 'فتح الطلب')}</span>
                                            <ExternalLink size={12} aria-hidden="true" />
                                        </a>
                                    </div>
                                </li>
                            );
                        })}
                    </ul>
                </div>
            </div>
        </div>
    );
}

export function UpcomingLabAlertsPanel({ alerts = [], onOpenOrder }) {
    const { t, i18n } = useTranslation();
    const isArabic = String(i18n?.resolvedLanguage || i18n?.language || 'ar')
        .toLowerCase()
        .startsWith('ar');

    if (!Array.isArray(alerts) || alerts.length === 0) {
        return null;
    }

    const handleOpenOrder = (event, alert) => {
        event.stopPropagation();
        if (typeof onOpenOrder === 'function') {
            event.preventDefault();
            onOpenOrder(alert);
        }
    };

    return (
        <section
            aria-label={t('labs.late_badge.dashboard_title', 'طلبات معمل لم تصل لمواعيد الـ 24 ساعة القادمة')}
            data-testid="upcoming-lab-alerts-panel"
            className="min-w-0 rounded-card border border-amber-200 bg-amber-50 p-4 text-amber-900 shadow-low dark:border-amber-800/60 dark:bg-amber-950/40 dark:text-amber-100"
        >
            <div className="mb-3 flex flex-wrap items-start justify-between gap-2">
                <div className="flex min-w-0 items-start gap-2.5">
                    <span className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-control border border-amber-300 bg-surface text-amber-700 dark:border-amber-700 dark:bg-amber-950/60 dark:text-amber-300">
                        <FlaskConical size={16} aria-hidden="true" />
                    </span>
                    <div className="min-w-0">
                        <h3 className="text-sm font-semibold">
                            {t('labs.late_badge.dashboard_title', 'طلبات معمل لم تصل لمواعيد الـ 24 ساعة القادمة')}
                        </h3>
                        <p className="mt-0.5 text-xs text-amber-800 dark:text-amber-300">
                            {t(
                                'labs.late_badge.per_patient_note',
                                'لهذا المريض طلب معمل لم يصل للعيادة بعد',
                            )}
                        </p>
                    </div>
                </div>
                <span className="shrink-0 rounded-control border border-amber-300 bg-surface px-2 py-0.5 text-xs font-semibold text-amber-900 tabular-nums dark:border-amber-700 dark:bg-amber-950/60 dark:text-amber-200">
                    {t('labs.late_badge.orders_count', {
                        count: alerts.length,
                        defaultValue: `${alerts.length} تنبيه`,
                    })}
                </span>
            </div>

            <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
                {alerts.map((alert) => {
                    const telHref = sanitizeTelHref(alert.laboratory_phone);
                    const apptTime = formatAppointmentTime(alert.appointment_date_time, isArabic);
                    const expectedDate = formatExpectedDate(alert.delivery_date, isArabic);
                    const orderHref = `/patients/${alert.patient_id}?tab=labs`;
                    return (
                        <div
                            key={`${alert.appointment_id}-${alert.order_id}`}
                            className="flex min-w-0 flex-wrap items-center justify-between gap-2 rounded-control border border-amber-200 bg-surface p-3 text-xs text-text-primary dark:border-amber-800/60 dark:bg-surface-subtle"
                        >
                            <div className="min-w-0 flex-1 space-y-0.5">
                                <p className="truncate font-semibold" dir="auto">
                                    {alert.patient_name}
                                </p>
                                <p className="truncate text-text-secondary" dir="auto">
                                    {[alert.work_type, alert.laboratory_name].filter(Boolean).join(' · ')}
                                </p>
                                <p className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-text-muted tabular-nums">
                                    {apptTime && <span dir="ltr">{apptTime}</span>}
                                    {expectedDate && (
                                        <span>
                                            {t('labs.late_badge.expected_date', {
                                                date: expectedDate,
                                                defaultValue: `موعد الاستلام: ${expectedDate}`,
                                            })}
                                        </span>
                                    )}
                                </p>
                            </div>
                            <div className="flex shrink-0 flex-wrap items-center gap-1.5">
                                {telHref && (
                                    <a
                                        href={telHref}
                                        className="inline-flex min-h-8 items-center gap-1 rounded-control border border-border bg-surface-subtle px-2.5 py-1 text-xs font-medium text-text-primary transition-colors hover:bg-surface-hover"
                                        dir="ltr"
                                    >
                                        <Phone size={12} aria-hidden="true" />
                                        <span>{t('labs.late_badge.call_lab', 'اتصال بالمعمل')}</span>
                                    </a>
                                )}
                                <a
                                    href={orderHref}
                                    onClick={(event) => handleOpenOrder(event, alert)}
                                    className="inline-flex min-h-8 items-center gap-1 rounded-control border border-amber-300 bg-amber-50 px-2.5 py-1 text-xs font-medium text-amber-900 transition-colors hover:bg-amber-100 dark:border-amber-700 dark:bg-amber-950/60 dark:text-amber-100 dark:hover:bg-amber-900/60"
                                >
                                    <span>{t('labs.late_badge.open_order', 'فتح الطلب')}</span>
                                    <ExternalLink size={12} aria-hidden="true" />
                                </a>
                            </div>
                        </div>
                    );
                })}
            </div>
        </section>
    );
}
