import { useTranslation } from 'react-i18next';
import { RefreshCw, AlertCircle } from 'lucide-react';
import { exportFinanceSummary } from '@/api/financials';
import { useFinanceOverview } from '../overview/hooks/useFinanceOverview';
import { useFinancePermissions } from '../useFinancePermissions';
import HeadlineMetrics from '../overview/components/HeadlineMetrics';
import AccrualSummarySection from '../overview/components/AccrualSummarySection';
import ObligationsSection from '../overview/components/ObligationsSection';
import FinancialTrendChart from '../overview/components/FinancialTrendChart';
import RecentActivityPreview from '../overview/components/RecentActivityPreview';
import ExportCsvButton from '../components/ExportCsvButton';

/**
 * Finance Overview V2 Page.
 * Headline values remain server-owned; PR6 moves the canonical summary export
 * here instead of maintaining a duplicate Summary report tab.
 */
export default function OverviewPage() {
    const { t, i18n } = useTranslation();
    const { canExportReports } = useFinancePermissions();

    const {
        from,
        to,
        statsQuery,
        netInvoiced,
        collected,
        totalDeductions,
        netResult,
        allTimeOutstanding,
        totalCreditBalance,
        doctorDuesTotal,
        staffDuesTotal,
        labDebtTotal,
        accrualView,
        cashView,
        timeline,
        recentActivity,
        isLoading,
        isError,
        refetch,
    } = useFinanceOverview();

    if (isError) {
        return (
            <div
                role="alert"
                className="p-8 rounded-card border border-rose-200 dark:border-rose-900/50 bg-card text-center space-y-4"
            >
                <div className="w-12 h-12 rounded-full bg-rose-100 dark:bg-rose-950/50 text-rose-600 dark:text-rose-400 mx-auto flex items-center justify-center">
                    <AlertCircle className="w-6 h-6" aria-hidden="true" />
                </div>
                <div className="space-y-1">
                    <h3 className="text-base font-bold text-text-primary">
                        {t('common.error_loading_data', 'حدث خطأ أثناء تحميل المؤشرات المالية')}
                    </h3>
                    <p className="text-xs text-text-secondary">
                        {t('common.try_again_later', 'يرجى المحاولة مرة أخرى أو التحقق من الاتصال بالخادم')}
                    </p>
                </div>
                <button
                    type="button"
                    onClick={refetch}
                    className="inline-flex min-h-10 items-center gap-1.5 px-4 py-2 text-xs font-bold text-white bg-primary-700 hover:bg-primary-800 rounded-control transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary-700 focus-visible:ring-offset-2"
                >
                    <RefreshCw className="w-3.5 h-3.5" aria-hidden="true" />
                    <span>{t('common.retry', 'إعادة المحاولة')}</span>
                </button>
            </div>
        );
    }

    const exportSummary = () => exportFinanceSummary({
        start_date: from,
        end_date: to,
        locale: i18n.language?.startsWith('ar') ? 'ar' : 'en',
    });

    return (
        <div className="space-y-8">
            {canExportReports && (
                <div className="flex justify-end">
                    <ExportCsvButton
                        onExport={exportSummary}
                        filename="finance-summary.csv"
                        disabled={isLoading || !statsQuery.isSuccess || !statsQuery.data}
                        label={t('finance.reports.export_summary', 'تصدير الملخص')}
                    />
                </div>
            )}

            <HeadlineMetrics
                netInvoiced={netInvoiced}
                collected={collected}
                totalDeductions={totalDeductions}
                netResult={netResult}
                totalCreditBalance={totalCreditBalance}
                isLoading={isLoading}
            />

            <AccrualSummarySection
                accrualView={accrualView}
                cashView={cashView}
                isLoading={isLoading}
            />

            <ObligationsSection
                allTimeOutstanding={allTimeOutstanding}
                doctorDuesTotal={doctorDuesTotal}
                staffDuesTotal={staffDuesTotal}
                labDebtTotal={labDebtTotal}
                isLoading={isLoading}
            />

            <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
                <div className="lg:col-span-2">
                    <FinancialTrendChart timeline={timeline} isLoading={isLoading} />
                </div>
                <div className="lg:col-span-1">
                    <RecentActivityPreview activities={recentActivity} isLoading={isLoading} />
                </div>
            </div>
        </div>
    );
}
