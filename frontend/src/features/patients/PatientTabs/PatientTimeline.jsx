import { useMemo } from 'react';
import { CreditCard, CheckCircle2, Clock, FlaskConical, FileText } from 'lucide-react';
import { formatTreatmentNotesForDisplay } from '@/utils/formatClinicalNotes';

const toValidDate = (value) => {
    if (!value) return null;
    const parsed = new Date(value);
    return Number.isNaN(parsed.getTime()) ? null : parsed;
};

const PatientTimeline = ({ history = [], payments = [], labOrders = [], attachments = [], t }) => {
    // Merge and sort clinical, financial, lab, and attachment events newest-first.
    const events = useMemo(() => {
        const items = [];
        const currencyLabel = t('print_invoice.currency_egp');

        history.forEach((h, i) => {
            items.push({
                id: h.id ?? `h-${i}`,
                date: toValidDate(h.date || h.created_at),
                type: 'treatment',
                title: h.procedure || h.procedure_name || t('patients.history.treatment'),
                subtitle: formatTreatmentNotesForDisplay(h.notes, t),
                icon: CheckCircle2,
                color: 'text-emerald-500',
                bg: 'bg-emerald-500/10',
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
                color: 'text-blue-500',
                bg: 'bg-blue-500/10',
            });
        });

        labOrders.forEach((order, i) => {
            const titleLabel = t('patients.timeline.lab_order');
            const detailParts = [order.work_type, order.status].filter(Boolean);
            items.push({
                id: order.id ?? `l-${i}`,
                date: toValidDate(order.order_date || order.created_at),
                type: 'lab_order',
                title: order.work_type ? `${titleLabel}: ${order.work_type}` : titleLabel,
                subtitle: detailParts.join(' • '),
                icon: FlaskConical,
                color: 'text-teal-500',
                bg: 'bg-teal-500/10',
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
                color: 'text-amber-500',
                bg: 'bg-amber-500/10',
            });
        });

        return items.sort((a, b) => (b.date?.getTime() ?? 0) - (a.date?.getTime() ?? 0));
    }, [history, payments, labOrders, attachments, t]);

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
        <div className="p-4 md:p-6 space-y-6 relative">
            {/* Vertical Line */}
            <div className="absolute top-0 bottom-0 start-[35px] md:start-[51px] w-px bg-border" />

            {events.map((event) => (
                <div
                    key={`${event.type}-${event.id}`}
                    className="flex gap-4 md:gap-6 relative"
                >
                    {/* Icon Container */}
                    <div className="relative z-10 flex h-9 w-9 shrink-0 items-center justify-center rounded-control border border-border bg-surface-subtle text-text-secondary">
                        <event.icon size={18} aria-hidden="true" />
                    </div>

                    {/* Content Card */}
                    <div className="flex-1 rounded-card border border-border bg-surface p-4">
                        <div className="flex flex-col md:flex-row md:items-center justify-between gap-2 mb-2">
                            <h4 className="font-semibold text-text-primary text-sm md:text-base tracking-tight leading-snug">
                                {event.title}
                            </h4>
                            {event.date && (
                                <div className="px-2.5 py-1 bg-surface-subtle rounded-md text-xs font-medium text-text-secondary tabular-nums whitespace-nowrap self-start">
                                    {event.date.toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' })}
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
    );
};

export default PatientTimeline;
