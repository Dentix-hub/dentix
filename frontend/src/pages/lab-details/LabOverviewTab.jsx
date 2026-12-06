import { AlertCircle } from 'lucide-react';

/** Overview tab showing lab summary financials and unallocated payment banner. */
const LabOverviewTab = ({ stats, onNavigatePayments, t }) => {
    if (!stats) return null;
    return (
        <div className="space-y-6 animate-in slide-in-from-bottom-2 fade-in duration-300">
            {Number(stats.unallocated_payments_total || 0) > 0 && (
                <div
                    data-testid="unallocated-banner"
                    className="bg-amber-50 dark:bg-amber-950/40 border border-amber-200 dark:border-amber-800 rounded-xl p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3 text-amber-900 dark:text-amber-200 shadow-sm"
                >
                    <div className="flex items-center gap-3">
                        <AlertCircle size={22} className="text-amber-600 dark:text-amber-400 shrink-0" />
                        <span className="text-sm font-medium">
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
                        className="px-3.5 py-1.5 bg-amber-600 hover:bg-amber-700 text-white rounded-lg text-xs font-bold transition-colors shrink-0 shadow-sm"
                    >
                        {t('labs.details.overview.view_unallocated', 'عرض المدفوعات')}
                    </button>
                </div>
            )}

            <div className="grid grid-cols-1 md:grid-cols-4 gap-4">
                <div className="bg-white dark:bg-slate-900 p-4 rounded-xl border border-slate-200 dark:border-slate-800 shadow-sm">
                    <div className="text-sm text-slate-500 dark:text-slate-400 mb-1">{t('labs.details.overview.total_cost')}</div>
                    <div className="text-2xl font-bold text-slate-800 dark:text-slate-100">{stats.total_cost}</div>
                </div>
                <div className="bg-white dark:bg-slate-900 p-4 rounded-xl border border-slate-200 dark:border-slate-800 shadow-sm">
                    <div className="text-sm text-slate-500 dark:text-slate-400 mb-1">{t('labs.details.overview.paid')}</div>
                    <div className="text-2xl font-bold text-emerald-600 dark:text-emerald-400">{stats.total_paid}</div>
                </div>
                <div className={`p-4 rounded-xl border shadow-sm ${stats.balance > 0 ? 'border-red-200 bg-red-50 dark:border-red-900 dark:bg-red-950/30' : 'border-emerald-200 bg-emerald-50 dark:border-emerald-900 dark:bg-emerald-950/30'}`}>
                    <div className="text-sm text-slate-600 dark:text-slate-300 mb-1">
                        {stats.balance < 0
                            ? t('labs.details.overview.clinic_credit', 'رصيد لصالح العيادة')
                            : t('labs.details.overview.balance', 'المستحق للمعمل (مديونية)')}
                    </div>
                    <div className={`text-2xl font-bold ${stats.balance > 0 ? 'text-red-600 dark:text-red-400' : 'text-emerald-600 dark:text-emerald-400'}`}>
                        {stats.balance < 0 ? Math.abs(stats.balance) : stats.balance}
                    </div>
                </div>
                <div className="bg-white dark:bg-slate-900 p-4 rounded-xl border border-slate-200 dark:border-slate-800 shadow-sm">
                    <div className="text-sm text-slate-500 dark:text-slate-400 mb-1">{t('labs.details.overview.order_status')}</div>
                    <div className="flex gap-2 text-sm mt-1">
                        <span className="bg-amber-100 text-amber-700 dark:bg-amber-950/60 dark:text-amber-300 px-2 py-0.5 rounded text-xs font-bold">{stats.pending_orders} {t('labs.details.overview.status_pending')}</span>
                        <span className="bg-emerald-100 text-emerald-700 dark:bg-emerald-950/60 dark:text-emerald-300 px-2 py-0.5 rounded text-xs font-bold">{stats.completed_orders} {t('labs.details.overview.status_completed')}</span>
                    </div>
                </div>
            </div>
        </div>
    );
};

export default LabOverviewTab;
