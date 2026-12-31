import { useState } from 'react';
import { ChevronRight, FlaskConical, PhoneCall } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { DentixBottomSheet, DentixDrawer } from '@/shared/ui';
import { UpcomingLabAlertsPanel } from '@/features/lab/LateLabWorkBadge';
import ParkedRevenueCard from '@/features/mining/ParkedRevenueCard';

function AttentionAction({ icon: Icon, label, title, children, className }) {
    const { t } = useTranslation();
    const [surface, setSurface] = useState(null);
    const Panel = surface === 'sheet' ? DentixBottomSheet : DentixDrawer;

    return (
        <>
            <button
                type="button"
                aria-haspopup="dialog"
                aria-expanded={Boolean(surface)}
                onClick={() => setSurface(window.matchMedia('(max-width: 767px)').matches ? 'sheet' : 'drawer')}
                className={`flex min-h-11 min-w-0 flex-1 items-center gap-2 rounded-control px-3 py-2 text-start text-sm font-medium hover:bg-surface focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-focus ${className}`}
            >
                <Icon size={17} aria-hidden="true" className="shrink-0" />
                <span className="min-w-0 flex-1 break-words">{label}</span>
                <ChevronRight size={16} aria-hidden="true" className="shrink-0 rtl:rotate-180" />
            </button>
            {surface && (
                <Panel
                    open
                    title={title}
                    closeLabel={t('common.close')}
                    onOpenChange={(open) => { if (!open) setSurface(null); }}
                >
                    {children}
                </Panel>
            )}
        </>
    );
}

export default function DashboardAttention({ alerts = [], summary, onOpenOrder }) {
    const { t, i18n } = useTranslation();
    // A single lab order can be flagged for multiple appointments in the next 24 hours.
    const pendingOrders = new Set(alerts.map((alert) => alert.order_id)).size;
    const followUp = summary?.enabled;
    if (!pendingOrders && !followUp) return null;

    const patients = Number(summary?.patients_count);
    const needsAttention = pendingOrders > 0 || patients > 0;
    const formatCount = (value) => value.toLocaleString(i18n.resolvedLanguage === 'ar' ? 'ar-EG' : 'en-US');
    const title = t('dashboard.attention.title');
    const followUpTitle = t('dashboard.attention.follow_up_title');

    return (
        <section
            aria-label={needsAttention ? title : followUpTitle}
            className={`flex min-w-0 flex-col divide-y rounded-card border md:flex-row md:items-center md:divide-x md:divide-y-0 md:py-1 rtl:md:divide-x-reverse ${
                needsAttention
                    ? 'divide-amber-200 border-amber-200 bg-amber-50 dark:divide-amber-800 dark:border-amber-800 dark:bg-amber-950/40'
                    : 'border-border bg-surface'
            }`}
        >
            {needsAttention && (
                <h2 className="hidden px-4 text-sm font-bold text-amber-900 dark:text-amber-200 md:block">{title}</h2>
            )}
            {pendingOrders > 0 && (
                <AttentionAction
                    icon={FlaskConical}
                    label={t('dashboard.attention.pending', { total: formatCount(pendingOrders) })}
                    title={t('dashboard.attention.lab')}
                    className="text-amber-900 dark:text-amber-200"
                >
                    <UpcomingLabAlertsPanel alerts={alerts} onOpenOrder={onOpenOrder} />
                </AttentionAction>
            )}
            {followUp && (
                <AttentionAction
                    icon={PhoneCall}
                    label={patients > 0 ? t('dashboard.attention.follow_up', { total: formatCount(patients) }) : followUpTitle}
                    title={followUpTitle}
                    className="text-text-primary [&>svg:first-child]:text-teal-700 dark:[&>svg:first-child]:text-teal-300"
                >
                    <ParkedRevenueCard summary={summary} />
                </AttentionAction>
            )}
        </section>
    );
}
