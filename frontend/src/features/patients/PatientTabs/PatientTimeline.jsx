import { useMemo } from 'react';
import { motion } from '@/lib/motion';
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
            <div className="py-20 text-center">
                 <div className="w-16 h-16 bg-slate-50 dark:bg-slate-800 rounded-full flex items-center justify-center mx-auto mb-4 shadow-inner">
                     <Clock className="text-slate-300" size={32} />
                 </div>
                 <p className="text-slate-500 font-bold">{t('patients.history.no_data')}</p>
            </div>
        );
    }

    return (
        <div className="p-4 md:p-8 space-y-10 relative">
            {/* Vertical Line */}
            <div className="absolute top-0 bottom-0 start-[35px] md:start-[51px] w-1 bg-gradient-to-b from-slate-100 via-slate-200 to-transparent dark:from-slate-800 dark:via-slate-800 dark:to-transparent" />

            {events.map((event, idx) => (
                <motion.div
                    key={`${event.type}-${event.id}`}
                    initial={{ opacity: 0, x: -10 }}
                    whileInView={{ opacity: 1, x: 0 }}
                    viewport={{ once: true }}
                    transition={{ delay: idx * 0.05 }}
                    className="flex gap-6 md:gap-8 relative"
                >
                    {/* Icon Container */}
                    <div className={`relative z-10 w-10 h-10 md:w-12 md:h-12 rounded-2xl ${event.bg} ${event.color} flex items-center justify-center border-4 border-white dark:border-slate-900 shadow-xl group hover:scale-110 transition-transform`}>
                        <event.icon size={20} className="group-hover:rotate-12 transition-transform" />
                    </div>

                    {/* Content Card */}
                    <div className="flex-1 bg-white/50 dark:bg-slate-800/50 backdrop-blur-sm p-5 md:p-6 rounded-[2rem] border border-slate-100 dark:border-white/5 shadow-sm hover:shadow-md transition-shadow">
                        <div className="flex flex-col md:flex-row md:items-center justify-between gap-2 mb-3">
                            <h4 className="font-bold text-slate-800 dark:text-slate-100 text-sm md:text-base tracking-tight leading-none">
                                {event.title}
                            </h4>
                            {event.date && (
                                <div className="px-3 py-1 bg-slate-100 dark:bg-slate-900 rounded-lg text-[10px] font-bold text-slate-500 uppercase tracking-widest whitespace-nowrap self-start">
                                    {event.date.toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' })}
                                </div>
                            )}
                        </div>
                        {event.subtitle && (
                            <p className="text-xs md:text-sm font-medium text-slate-500 dark:text-slate-400 leading-relaxed border-t border-slate-100 dark:border-white/5 pt-3 mt-3 italic">
                                {event.subtitle}
                            </p>
                        )}
                    </div>
                </motion.div>
            ))}
        </div>
    );
};

export default PatientTimeline;
