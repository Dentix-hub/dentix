import { useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { CreditCard, CheckCircle2, Clock, FlaskConical, FileText } from 'lucide-react';
import { formatTreatmentNotesForDisplay } from '@/utils/formatClinicalNotes';
import { formatTreatmentTeeth } from '@/utils/toothUtils';

const toValidDate = (value) => {
    if (!value) return null;
    const parsed = new Date(value);
    return Number.isNaN(parsed.getTime()) ? null : parsed;
};

const ICON_WELL_STYLES = {
    treatment: 'bg-emerald-50 border-emerald-200/70 text-emerald-700 dark:bg-emerald-950/50 dark:border-emerald-800/60 dark:text-emerald-300',
    payment: 'bg-blue-50 border-blue-200/70 text-blue-700 dark:bg-blue-950/50 dark:border-blue-800/60 dark:text-blue-300',
    lab_order: 'bg-teal-50 border-teal-200/70 text-teal-700 dark:bg-teal-950/50 dark:border-teal-800/60 dark:text-teal-300',
    attachment: 'bg-amber-50 border-amber-200/70 text-amber-800 dark:bg-amber-950/50 dark:border-amber-800/60 dark:text-amber-300',
};

const PatientTimeline = ({ history = [], payments = [], labOrders = [], attachments = [], t: tProp }) => {
    const { t: i18nT, i18n } = useTranslation();
    const t = tProp || i18nT;
    const [activeFilter, setActiveFilter] = useState('all');

    const safeLabel = (key, fallback) => {
        const translated = t(key);
        return translated && translated !== key ? translated : fallback;
    };

    const lang = i18n?.resolvedLanguage || i18n?.language || 'en';
    const dateLocale = String(lang).toLowerCase().startsWith('ar') ? 'ar-EG' : 'en-US';

    // Merge and sort clinical, financial, lab, and attachment events newest-first.
    const events = useMemo(() => {
        const items = [];
        const currencyLabel = t('print_invoice.currency_egp');

        history.forEach((h, i) => {
            const teethLabel = formatTreatmentTeeth(h, { empty: '' });
            const notesLabel = formatTreatmentNotesForDisplay(h.notes, t);
            items.push({
                id: h.id ?? `h-${i}`,
                date: toValidDate(h.date || h.created_at),
                type: 'treatment',
                title: h.procedure || h.procedure_name || t('patients.history.treatment'),
                subtitle: [teethLabel ? `(${teethLabel})` : '', notesLabel].filter(Boolean).join(' • '),
                icon: CheckCircle2,
                iconWellClass: ICON_WELL_STYLES.treatment,
            });
        });

        payments.forEach((p, i) => {
            items.push({
                id: p.id ?? `p-${i}`,
                date: toValidDate(p.date || p.created_at),
                type: 'payment',
                title: t('billing.payment_received'),
                subtitle: `${p.amount} ${currencyLabel}`,
                icon: CreditCard,
                iconWellClass: ICON_WELL_STYLES.payment,
            });
        });

        labOrders.forEach((order, i) => {
            const titleLabel = t('patients.timeline.lab_order');
            const normalizedStatus = String(order.status || '').trim().toLowerCase().replace(/[\s-]+/g, '_');
            const statusKey = normalizedStatus ? `patients.timeline.lab_status.${normalizedStatus}` : '';
            const statusText = statusKey ? t(statusKey) : '';
            const resolvedStatus = statusText && statusText !== statusKey ? statusText : order.status;
            const detailParts = [order.work_type, resolvedStatus].filter(Boolean);
            items.push({
                id: order.id ?? `l-${i}`,
                date: toValidDate(order.order_date || order.created_at),
                type: 'lab_order',
                title: order.work_type ? `${titleLabel}: ${order.work_type}` : titleLabel,
                subtitle: detailParts.join(' • '),
                icon: FlaskConical,
                iconWellClass: ICON_WELL_STYLES.lab_order,
            });
        });

        attachments.forEach((file, i) => {
            const titleLabel = t('patients.timeline.attachment');
            items.push({
                id: file.id ?? `a-${i}`,
                date: toValidDate(file.created_at || file.uploaded_at || file.date),
                type: 'attachment',
                title: file.filename ? `${titleLabel}: ${file.filename}` : titleLabel,
                subtitle: file.file_type || file.category || '',
                icon: FileText,
                iconWellClass: ICON_WELL_STYLES.attachment,
            });
        });

        return items.sort((a, b) => (b.date?.getTime() ?? 0) - (a.date?.getTime() ?? 0));
    }, [history, payments, labOrders, attachments, t]);

    const filters = [
        { id: 'all', label: safeLabel('patients.timeline.filters.all', 'All') },
        { id: 'treatment', label: safeLabel('patients.timeline.filters.clinical', 'Clinical') },
        { id: 'payment', label: safeLabel('patients.timeline.filters.payments', 'Payments') },
        { id: 'lab_order', label: safeLabel('patients.timeline.filters.labs', 'Labs') },
        { id: 'attachment', label: safeLabel('patients.timeline.filters.files', 'Files') },
    ];

    const filteredEvents = useMemo(
        () => (activeFilter === 'all' ? events : events.filter((event) => event.type === activeFilter)),
        [events, activeFilter],
    );

    if (events.length === 0) {
        return (
            <div className="py-12 text-center">
                <div className="w-12 h-12 bg-surface-subtle border border-border rounded-control flex items-center justify-center mx-auto mb-3">
                    <Clock className="text-text-muted" size={24} aria-hidden="true" />
                </div>
                <p className="text-text-secondary font-semibold">{t('patients.history.no_data')}</p>
            </div>
        );
    }

    return (
        <div className="space-y-4">
            <div className="flex flex-wrap items-center gap-2 px-4 pt-4 md:px-6 md:pt-6" role="group" aria-label={safeLabel('patients.timeline.filters.all', 'Timeline filters')}>
                {filters.map((filter) => {
                    const isSelected = activeFilter === filter.id;
                    return (
                        <button
                            key={filter.id}
                            type="button"
                            aria-pressed={isSelected}
                            onClick={() => setActiveFilter(filter.id)}
                            className={`inline-flex min-h-9 items-center rounded-pill border px-3 py-1 text-xs font-semibold transition-colors duration-fast focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus ${
                                isSelected
                                    ? 'border-primary-700 bg-primary-700 text-white'
                                    : 'border-border bg-surface text-text-secondary hover:bg-surface-hover hover:text-text-primary'
                            }`}
                        >
                            {filter.label}
                        </button>
                    );
                })}
            </div>

            {filteredEvents.length === 0 ? (
                <div className="py-10 text-center">
                    <p className="text-sm font-medium text-text-secondary">{t('patients.history.no_data')}</p>
                </div>
            ) : (
                <div className="p-4 md:p-6 space-y-6 relative">
                    {/* Vertical Line */}
                    <div className="absolute top-0 bottom-0 start-[35px] md:start-[51px] w-px bg-border" />

                    {filteredEvents.map((event) => (
                        <div
                            key={`${event.type}-${event.id}`}
                            className="flex gap-4 md:gap-6 relative"
                        >
                            {/* Semantic Icon Well */}
                            <div className={`relative z-10 flex h-9 w-9 shrink-0 items-center justify-center rounded-control border ${event.iconWellClass}`}>
                                <event.icon size={18} aria-hidden="true" />
                            </div>

                            {/* Content Card */}
                            <div className="flex-1 rounded-card border border-border bg-surface p-4 shadow-low">
                                <div className="flex flex-col md:flex-row md:items-center justify-between gap-2 mb-2">
                                    <h4 className="font-semibold text-text-primary text-sm md:text-base tracking-tight leading-snug">
                                        {event.title}
                                    </h4>
                                    {event.date && (
                                        <div className="px-2.5 py-1 bg-surface-subtle rounded-md text-xs font-medium text-text-secondary tabular-nums whitespace-nowrap self-start">
                                            {event.date.toLocaleDateString(dateLocale, { day: 'numeric', month: 'short', year: 'numeric' })}
                                        </div>
                                    )}
                                </div>
                                {event.subtitle && (
                                    <p className="text-xs md:text-sm text-text-secondary tabular-nums leading-relaxed border-t border-border pt-2.5 mt-2.5">
                                        {event.subtitle}
                                    </p>
                                )}
                            </div>
                        </div>
                    ))}
                </div>
            )}
        </div>
    );
};

export default PatientTimeline;
