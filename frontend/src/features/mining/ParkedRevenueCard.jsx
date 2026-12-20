import { Link } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { ArrowLeft, ArrowRight, TrendingUp } from 'lucide-react';
import { formatDashboardCurrency } from '@/features/dashboard/dashboardDataState';

export default function ParkedRevenueCard({ summary }) {
    const { t, i18n } = useTranslation();
    const uiLanguage = i18n?.resolvedLanguage || i18n?.language || 'ar';
    const isArabic = String(uiLanguage).toLowerCase().startsWith('ar');
    const ArrowIcon = isArabic ? ArrowLeft : ArrowRight;

    if (!summary || !summary.enabled) {
        return null;
    }

    const parkedFormatted = formatDashboardCurrency(summary.parked_value_egp || 0, uiLanguage);
    const attributedFormatted = formatDashboardCurrency(summary.attributed_revenue_egp || 0, uiLanguage);
    const patientsCount = Number(summary.patients_count || 0);
    const windowDays = Number(summary.attribution_window_days || 30);

    return (
        <section
            data-testid="parked-revenue-card"
            className="min-w-0 rounded-card border border-primary-200 bg-surface p-4 shadow-low sm:p-5 dark:border-primary-800/60"
        >
            <div className="flex flex-wrap items-center justify-between gap-4">
                <div className="flex min-w-0 items-start gap-3">
                    <span className="inline-flex h-10 w-10 shrink-0 items-center justify-center rounded-control border border-primary-200/70 bg-primary-50 text-primary-700 dark:border-primary-800/60 dark:bg-primary-950/50 dark:text-primary-300">
                        <TrendingUp size={18} aria-hidden="true" />
                    </span>
                    <div className="min-w-0 space-y-1">
                        <div className="flex flex-wrap items-center gap-2">
                            <h3 className="text-sm font-semibold text-text-primary sm:text-base">
                                {t('mining.card.title', 'قيمة العلاجات المتوقفة')}
                            </h3>
                            {summary.is_approximate && (
                                <span className="inline-flex items-center rounded-control border border-amber-200 bg-amber-50 px-2 py-0.5 text-xs font-medium text-amber-800 dark:border-amber-800/60 dark:bg-amber-950/40 dark:text-amber-300">
                                    {t('mining.card.approximate_badge', 'تقدير تقريبي')}
                                </span>
                            )}
                        </div>
                        <p className="text-sm font-bold text-text-primary tabular-nums" dir="auto">
                            {t('mining.card.parked_headline', {
                                amount: parkedFormatted,
                                count: patientsCount,
                                defaultValue: `${parkedFormatted} متوقفة لدى ${patientsCount} مريض`,
                            })}
                        </p>
                        <p className="text-xs text-text-secondary tabular-nums">
                            {t('mining.card.attributed_label', {
                                amount: attributedFormatted,
                                days: windowDays,
                                defaultValue: `إيراد منسوب للمتابعة (نافذة ${windowDays} يوماً): ${attributedFormatted}`,
                            })}
                        </p>
                    </div>
                </div>

                <Link
                    to="/recovery"
                    className="inline-flex min-h-10 shrink-0 items-center gap-1.5 rounded-control bg-primary-700 px-4 py-2 text-xs font-semibold text-white transition-colors hover:bg-primary-800"
                >
                    <span>{t('mining.card.open_list', 'فتح قائمة المتابعة')}</span>
                    <ArrowIcon size={14} aria-hidden="true" />
                </Link>
            </div>
        </section>
    );
}
