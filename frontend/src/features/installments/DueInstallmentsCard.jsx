import { useTranslation } from 'react-i18next';
import { useQuery } from '@tanstack/react-query';
import { CalendarClock, MessageCircle } from 'lucide-react';
import { getDueInstallments } from '@/api/installments';
import { buildWhatsAppHref } from '@/utils/whatsapp';

export default function DueInstallmentsCard() {
    const { t } = useTranslation();

    const { data: resp } = useQuery({
        queryKey: ['installments-due', 7],
        queryFn: () => getDueInstallments(7),
    });

    const payload = resp?.data || resp;
    if (!payload?.enabled) {
        return null;
    }

    const items = Array.isArray(payload.items) ? payload.items : [];
    if (items.length === 0) {
        return null;
    }

    return (
        <section
            data-testid="due-installments-card"
            className="space-y-3 rounded-card border border-border bg-surface p-4"
        >
            <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                    <CalendarClock size={18} className="text-amber-700 dark:text-amber-300" aria-hidden="true" />
                    <h3 className="font-semibold text-text-primary">
                        {t('installments.due_title', 'أقساط مستحقة أو متأخرة')}
                    </h3>
                </div>
                <span className="rounded-control border border-amber-200 bg-amber-50 px-2 py-0.5 text-xs font-semibold text-amber-800 dark:border-amber-800 dark:bg-amber-950/40 dark:text-amber-300 tabular-nums">
                    {items.length}
                </span>
            </div>

            <div className="divide-y divide-border">
                {items.map((item) => {
                    const message = t(
                        'installments.whatsapp_reminder',
                        'مرحباً {{name}}، نود تذكيرك باستحقاق قسط بقيمة {{amount}} ج.م بتاريخ {{date}}.',
                        { name: item.patient_name, amount: item.remaining_amount, date: item.due_date }
                    );
                    const href = buildWhatsAppHref(item.patient_phone, message);
                    return (
                        <div key={item.item_id} className="flex flex-wrap items-center justify-between gap-2 py-2.5">
                            <div className="min-w-0">
                                <p className="font-semibold text-text-primary">{item.patient_name}</p>
                                <p className="text-xs text-text-secondary tabular-nums">
                                    {item.plan_title || t('installments.default_plan_title', 'خطة تقسيط')} · #{item.sequence_no} · <span dir="ltr">{item.due_date}</span> · <span dir="ltr">{item.remaining_amount} EGP</span>
                                </p>
                            </div>
                            <div className="flex items-center gap-2">
                                <span
                                    className={`inline-flex rounded-control border px-2 py-0.5 text-xs font-semibold ${
                                        item.status === 'overdue'
                                            ? 'border-rose-200 bg-rose-50 text-rose-800 dark:border-rose-800 dark:bg-rose-950/40 dark:text-rose-300'
                                            : 'border-amber-200 bg-amber-50 text-amber-800 dark:border-amber-800 dark:bg-amber-950/40 dark:text-amber-300'
                                    }`}
                                >
                                    {t(`installments.item_status.${item.status}`, item.status)}
                                </span>
                                {href && (
                                    <a
                                        href={href}
                                        target="_blank"
                                        rel="noopener noreferrer"
                                        className="inline-flex min-h-9 items-center gap-1 rounded-control border border-emerald-300 bg-emerald-50 px-2.5 py-1 text-xs font-semibold text-emerald-800 transition-colors hover:bg-emerald-100 dark:border-emerald-800 dark:bg-emerald-950/40 dark:text-emerald-300"
                                    >
                                        <MessageCircle size={14} aria-hidden="true" />
                                        <span>{t('installments.remind_whatsapp', 'تذكير واتساب')}</span>
                                    </a>
                                )}
                            </div>
                        </div>
                    );
                })}
            </div>
        </section>
    );
}
