import { lazy, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Activity, BarChart3, ChevronDown, TrendingUp } from 'lucide-react';
import { LazyChart } from '@/components/charts/LazyChart';
import { motion } from '@/lib/motion';
import { Card } from '@/shared/ui';
import { DashboardSourceError, DashboardUnavailableNotice } from './DashboardStateFeedback';

const StatusChart = lazy(() => import('@/features/dashboard/DashboardCharts').then(module => ({ default: module.StatusChart })));

export default function DashboardPerformance({
    collapsible,
    appointmentsState,
    appointmentsRetryAction,
    statusDistribution,
    todayState,
    todayErrorCopy,
    todayErrorActions,
    statsRetryAction,
}) {
    const { t } = useTranslation();
    const [expanded, setExpanded] = useState(false);

    return (
        <>
            {collapsible && (
                <button
                    type="button"
                    aria-expanded={expanded}
                    aria-controls="dashboard-performance"
                    onClick={() => setExpanded(open => !open)}
                    className="flex min-h-14 w-full items-center gap-2 rounded-card border border-border bg-surface px-4 py-3 text-start text-sm font-semibold text-text-primary hover:bg-surface-hover focus-visible:ring-2 focus-visible:ring-focus"
                >
                    <BarChart3 size={18} className="shrink-0 text-primary-700 dark:text-primary-400" aria-hidden="true" />
                    {t('dashboard.performance')}
                    <span className="ms-auto tabular-nums" dir="ltr">{todayState.efficiency}%</span>
                    <ChevronDown size={16} className={expanded ? 'rotate-180' : ''} aria-hidden="true" />
                </button>
            )}
            <div id="dashboard-performance" hidden={collapsible && !expanded}>
                {(!collapsible || expanded) && (
                    <div className={`grid min-w-0 grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-1 ${collapsible ? 'xl:grid-cols-2' : ''}`}>
                        <Card className="min-w-0">
                            <h4 className="mb-4 flex min-w-0 items-center gap-2 text-base font-semibold text-text-primary">
                                <Activity className="shrink-0 text-primary-700 dark:text-primary-400" size={18} aria-hidden="true" />
                                <span className="break-words">{t('dashboard.status_distribution')}</span>
                            </h4>
                            <div className="min-h-[180px] min-w-0 w-full sm:min-h-[200px]">
                                {appointmentsState.status === 'loading' ? (
                                    <div className="h-[180px] w-full rounded-card bg-surface-subtle animate-pulse sm:h-[200px]" />
                                ) : appointmentsState.status === 'error' ? (
                                    <div className="flex min-h-[180px] items-center justify-center sm:min-h-[200px]">
                                        <DashboardSourceError
                                            testId="dashboard-status-error"
                                            compact
                                            title={appointmentsState.isAuthError ? t('common.access_denied') : t('dashboard.appointments_load_error_title')}
                                            description={appointmentsState.isAuthError ? t('dashboard.access_denied_appointments') : t('dashboard.status_load_error_desc')}
                                            actions={[appointmentsRetryAction]}
                                        />
                                    </div>
                                ) : statusDistribution.length > 0 ? (
                                    <div className="h-[180px] w-full sm:h-[200px]" style={{ direction: 'ltr' }}>
                                        <LazyChart>
                                            <StatusChart data={statusDistribution} />
                                        </LazyChart>
                                    </div>
                                ) : (
                                    <div className="flex h-[180px] items-center justify-center text-sm text-text-secondary sm:h-[200px]">
                                        {t('dashboard.no_data')}
                                    </div>
                                )}
                            </div>
                        </Card>

                        <Card className="flex min-w-0 flex-col justify-between">
                            <div>
                                <h4 className="flex min-w-0 items-center gap-2 text-base font-semibold text-text-primary">
                                    <TrendingUp size={18} className="shrink-0 text-primary-700 dark:text-primary-400" aria-hidden="true" />
                                    <span className="break-words">{t('dashboard.clinic_efficiency')}</span>
                                </h4>
                                <p className="mt-1 break-words text-xs text-text-secondary sm:text-sm">
                                    {t('dashboard.efficiency_description')}
                                </p>
                            </div>
                            <div className="mt-5">
                                {todayState.status === 'loading' ? (
                                    <div className="w-full space-y-2" data-testid="dashboard-efficiency-loading">
                                        <div className="h-7 w-16 rounded bg-surface-hover animate-pulse" />
                                        <div className="h-2 w-full rounded-full bg-surface-hover animate-pulse" />
                                        <div className="h-3 w-24 rounded bg-surface-hover animate-pulse" />
                                    </div>
                                ) : todayState.status === 'error' ? (
                                    <DashboardSourceError
                                        testId="dashboard-efficiency-error"
                                        compact
                                        title={todayErrorCopy.title}
                                        description={todayErrorCopy.efficiencyDesc}
                                        actions={todayErrorActions}
                                    />
                                ) : todayState.status === 'missing_business_date' ? (
                                    <DashboardUnavailableNotice
                                        testId="dashboard-efficiency-unavailable"
                                        compact
                                        title={t('dashboard.business_date_unavailable_title')}
                                        description={t('dashboard.business_date_unavailable_efficiency')}
                                        action={statsRetryAction}
                                    />
                                ) : (
                                    <div className="space-y-3">
                                        <div className="flex items-baseline justify-between gap-2">
                                            <span className="min-w-0 break-words text-xs font-medium text-text-secondary">
                                                {t('dashboard.efficiency_rate')}
                                            </span>
                                            {!collapsible && (
                                                <span className="shrink-0 text-2xl font-bold text-text-primary tabular-nums">
                                                    {todayState.efficiency}%
                                                </span>
                                            )}
                                        </div>
                                        <div className="h-2 w-full overflow-hidden rounded-full bg-surface-subtle">
                                            <motion.div
                                                initial={{ width: 0 }}
                                                animate={{ width: `${todayState.efficiency}%` }}
                                                className="h-full rounded-full bg-primary-700 dark:bg-primary-400"
                                            />
                                        </div>
                                    </div>
                                )}
                            </div>
                        </Card>
                    </div>
                )}
            </div>
        </>
    );
}
