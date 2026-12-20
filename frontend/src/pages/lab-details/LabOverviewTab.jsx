import { AlertCircle } from 'lucide-react';
import LabPerformanceCard from '@/features/lab/LabPerformanceCard';

/** Overview tab showing lab summary financials and unallocated payment banner. */
const LabOverviewTab = ({ stats, onNavigatePayments, t }) => {
    if (!stats) return null;
    return (
        <div className="space-y-6">
            {Number(stats.unallocated_payments_total || 0) > 0 && (
                <div
                    data-testid="unallocated-banner"
                    className="flex flex-col justify-between gap-3 rounded-card border border-amber-200 bg-amber-50 p-4 text-amber-900 sm:flex-row sm:items-center dark:border-amber-800/70 dark:bg-amber-950/30 dark:text-amber-200"
                >
                    <div className="flex items-center gap-3">
                        <AlertCircle size={20} className="shrink-0 text-amber-600 dark:text-amber-400" aria-hidden="true" />
                        <span className="text-sm font-medium tabular-nums">
                            {t(
                                'labs.details.overview.unallocated_alert',
                                'عندك دفعات على الحساب لسه ما اتربطتش بحالات: {{amount}}',
                                { amount: stats.unallocated_payments_total }
                            )}
                        </span>
                    </div>
                    <button
                        type="button"
                        onClick={onNavigatePayments}
                        className="shrink-0 rounded-control bg-amber-600 px-3.5 py-1.5 text-xs font-bold text-white transition-colors hover:bg-amber-700"
                    >
                        {t('labs.details.overview.view_unallocated', 'عرض المدفوعات')}
                    </button>
                </div>
            )}

            <div className="grid grid-cols-1 gap-4 md:grid-cols-4">
                <div className="rounded-card border border-border bg-surface p-4">
                    <div className="mb-1 text-sm text-text-secondary">{t('labs.details.overview.total_cost')}</div>
                    <div className="text-2xl font-bold text-text-primary tabular-nums">{stats.total_cost}</div>
                </div>
                <div className="rounded-card border border-border bg-surface p-4">
                    <div className="mb-1 text-sm text-text-secondary">{t('labs.details.overview.paid')}</div>
                    <div className="text-2xl font-bold text-emerald-600 tabular-nums dark:text-emerald-400">{stats.total_paid}</div>
                </div>
                <div className={`rounded-card border p-4 ${stats.balance > 0 ? 'border-rose-200 bg-rose-50/70 dark:border-rose-900/60 dark:bg-rose-950/25' : 'border-emerald-200 bg-emerald-50/70 dark:border-emerald-900/60 dark:bg-emerald-950/25'}`}>
                    <div className="mb-1 text-sm text-text-secondary">
                        {stats.balance < 0
                            ? t('labs.details.overview.clinic_credit', 'رصيد لصالح العيادة')
                            : t('labs.details.overview.balance', 'المستحق للمعمل (مديونية)')}
                    </div>
                    <div className={`text-2xl font-bold tabular-nums ${stats.balance > 0 ? 'text-rose-600 dark:text-rose-400' : 'text-emerald-600 dark:text-emerald-400'}`}>
                        {stats.balance < 0 ? Math.abs(stats.balance) : stats.balance}
                    </div>
                </div>
                <div className="rounded-card border border-border bg-surface p-4">
                    <div className="mb-1 text-sm text-text-secondary">{t('labs.details.overview.order_status')}</div>
                    <div className="mt-1.5 flex flex-wrap gap-2 text-sm">
                        <span className="rounded-full bg-amber-100 px-2.5 py-0.5 text-xs font-bold tabular-nums text-amber-800 dark:bg-amber-950/60 dark:text-amber-300">{stats.pending_orders} {t('labs.details.overview.status_pending')}</span>
                        <span className="rounded-full bg-emerald-100 px-2.5 py-0.5 text-xs font-bold tabular-nums text-emerald-800 dark:bg-emerald-950/60 dark:text-emerald-300">{stats.completed_orders} {t('labs.details.overview.status_completed')}</span>
                    </div>
                </div>
            </div>

            {(stats.average_delay_days !== undefined || stats.revision_rate !== undefined) && (
                <LabPerformanceCard performance={stats} variant="detailed" t={t} />
            )}
        </div>
    );
};

export default LabOverviewTab;
