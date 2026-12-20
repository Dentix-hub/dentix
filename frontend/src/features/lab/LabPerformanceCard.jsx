import { Clock, RotateCcw } from 'lucide-react';
import { useTranslation } from 'react-i18next';

/**
 * Read-only laboratory performance card (Phase 1A PR-C, amended O4).
 * Uses div-only markup so it can safely render inside clickable card buttons.
 */
const LabPerformanceCard = ({ performance, variant = 'compact', t: tProp }) => {
    const { t: tHook } = useTranslation();
    const t = tProp || tHook;

    if (!performance) return null;

    const hasDelay = performance.average_delay_days !== null && performance.average_delay_days !== undefined;
    const delayLabel = hasDelay
        ? t('labs.performance.delay_days_value', {
            days: performance.average_delay_days,
            defaultValue: `${performance.average_delay_days} يوم`,
        })
        : t('labs.performance.no_data', 'غير متاح');

    const totalOrders = Number(performance.non_cancelled_orders_count || 0);
    const revisedOrders = Number(performance.revised_orders_count || 0);
    const revisionPercent = Math.round(Number(performance.revision_rate || 0) * 100);
    const revisionLabel = totalOrders > 0 ? `${revisionPercent}%` : t('labs.performance.no_data', 'غير متاح');

    if (variant === 'compact') {
        return (
            <div
                data-testid="lab-performance-card-compact"
                className="mb-3 space-y-1.5 rounded-control border border-border bg-surface-subtle/70 p-2.5 text-xs"
            >
                <div className="grid grid-cols-2 gap-2">
                    <div className="min-w-0">
                        <div className="flex items-center gap-1 text-text-secondary">
                            <Clock size={12} className="shrink-0" aria-hidden="true" />
                            <span className="truncate">{t('labs.performance.avg_delay', 'متوسط التأخير')}</span>
                        </div>
                        <div className="mt-0.5 font-semibold tabular-nums text-text-primary">{delayLabel}</div>
                    </div>
                    <div className="min-w-0">
                        <div className="flex items-center gap-1 text-text-secondary">
                            <RotateCcw size={12} className="shrink-0" aria-hidden="true" />
                            <span className="truncate">{t('labs.performance.revision_rate', 'نسبة التعديلات')}</span>
                        </div>
                        <div className="mt-0.5 font-semibold tabular-nums text-text-primary">
                            {revisionLabel}
                            {totalOrders > 0 && (
                                <span className="ms-1 text-xs font-normal text-text-muted">
                                    ({revisedOrders}/{totalOrders})
                                </span>
                            )}
                        </div>
                    </div>
                </div>
                <p className="text-xs text-text-muted">
                    {t('labs.performance.historic_note', 'الطلبات القديمة قبل تفعيل المتابعة تُحتسب بدون تعديلات.')}
                </p>
            </div>
        );
    }

    return (
        <div
            data-testid="lab-performance-card-detailed"
            className="space-y-3 rounded-card border border-border bg-surface p-4"
        >
            <div className="flex flex-wrap items-center justify-between gap-2">
                <h4 className="text-sm font-semibold text-text-primary">
                    {t('labs.performance.title', 'أداء المعمل')}
                </h4>
                <span className="text-xs text-text-muted">
                    {t('labs.performance.historic_note', 'الطلبات القديمة قبل تفعيل المتابعة تُحتسب بدون تعديلات.')}
                </span>
            </div>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <div className="rounded-control border border-border bg-surface-subtle/60 p-3">
                    <div className="flex items-center gap-1.5 text-xs text-text-secondary">
                        <Clock size={14} className="shrink-0" aria-hidden="true" />
                        <span>{t('labs.performance.avg_delay', 'متوسط التأخير')}</span>
                    </div>
                    <div className="mt-1 text-xl font-bold tabular-nums text-text-primary">{delayLabel}</div>
                    {Number(performance.delay_sample_size || 0) > 0 && (
                        <div className="mt-0.5 text-xs text-text-muted tabular-nums">
                            {t('labs.performance.delay_sample', {
                                count: performance.delay_sample_size,
                                defaultValue: `بناءً على ${performance.delay_sample_size} طلب`,
                            })}
                        </div>
                    )}
                </div>
                <div className="rounded-control border border-border bg-surface-subtle/60 p-3">
                    <div className="flex items-center gap-1.5 text-xs text-text-secondary">
                        <RotateCcw size={14} className="shrink-0" aria-hidden="true" />
                        <span>{t('labs.performance.revision_rate', 'نسبة التعديلات')}</span>
                    </div>
                    <div className="mt-1 text-xl font-bold tabular-nums text-text-primary">
                        {revisionLabel}
                        {totalOrders > 0 && (
                            <span className="ms-1.5 text-xs font-normal text-text-muted">
                                ({revisedOrders}/{totalOrders})
                            </span>
                        )}
                    </div>
                </div>
            </div>
        </div>
    );
};

export default LabPerformanceCard;
