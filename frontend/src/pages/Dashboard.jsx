import { lazy, memo, useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import {
    Users,
    Calendar,
    Activity,
    TrendingUp,
    Wallet,
    ChevronLeft,
    BarChart3,
} from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { LazyChart } from '@/components/charts/LazyChart';
import DashboardPerformance from '@/features/dashboard/DashboardPerformance';
import { queryKeys } from '@/lib/queryClient';
import { getTodayPayments, getTodayDebtors } from '@/api';
import { useDashboardStats } from '@/hooks/useDashboard';
import { useAppointments } from '@/hooks/useAppointments';
import { useAuth } from '@/auth/useAuth';
import { usePermissions } from '@/auth/usePermissions';
import { useTenantStore } from '@/store/tenant.store';
import { Card, Button, Modal, PageHeader, toast, AdvancedTable } from '@/shared/ui';
import DashboardQuickActions from '@/features/dashboard/DashboardQuickActions';
import PatientPositionCard from '@/features/dashboard/PatientPositionCard';
import OnboardingChecklistWidget from '@/features/onboarding/components/OnboardingChecklistWidget';
import DashboardAttention from '@/features/dashboard/DashboardAttention';
import DashboardSchedule from '@/features/dashboard/DashboardSchedule';
import { useUpcomingLabAlerts } from '@/hooks/useUpcomingLabAlerts';
import { useTreatmentMiningSummary } from '@/hooks/useTreatmentMining';
import {
    DashboardSourceError,
    DashboardStaleWarning,
    DashboardUnavailableNotice,
} from '@/features/dashboard/DashboardStateFeedback';
import {
    buildDashboardSessionScopeKey,
    computeStatusDistribution,
    discardDeniedData,
    formatDashboardCurrency,
    isAuthorizationError,
    isUsableAppointmentsData,
    isUsableStatsData,
    resolveSourceState,
    resolveTodaySectionState,
} from '@/features/dashboard/dashboardDataState';
import PatientModal from '@/features/patients/modals/PatientModal.jsx';
import { msUntilNextClinicMidnight } from '@/utils/dateTime';

const RevenueChart = lazy(() => import('@/features/dashboard/DashboardCharts').then(module => ({ default: module.RevenueChart })));

// Tracks only the last clinic/actor scope key seen per QueryClient instance (never stores data).
const lastDashboardScopeByClient = new WeakMap();

const KpiMetricCard = memo(({ title, value, meta, icon: Icon, iconClassName, onClick }) => (
    <button
        type="button"
        onClick={onClick}
        className="flex min-w-0 flex-col items-start justify-center gap-1 bg-surface px-3 py-2 text-start hover:bg-surface-hover focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-focus sm:px-5 sm:py-4"
    >
        <span className="flex items-center gap-1.5 text-xs font-medium text-text-secondary sm:text-sm">
            <Icon size={16} aria-hidden="true" className={`shrink-0 ${iconClassName}`} />
            {title}
        </span>
        <strong className="max-w-full break-words text-xl font-bold tabular-nums text-text-primary sm:text-2xl" dir="auto">
            {value}
        </strong>
        <span className="sr-only">{meta}</span>
    </button>
));
KpiMetricCard.displayName = 'KpiMetricCard';

export default function Dashboard() {
    const navigate = useNavigate();
    const queryClient = useQueryClient();
    const { user } = useAuth();
    const { canViewModule, hasPermission } = usePermissions();
    const canViewFinancialData = canViewModule('finance') || canViewModule('reports');
    const isDoctorRole = String(user?.role || '').toLowerCase() === 'doctor';
    const canViewPatientPosition =
        canViewModule('reports')
        || hasPermission('finance:overview:read')
        || (Array.isArray(user?.effective_permissions) && hasPermission('financial:read'))
        || isDoctorRole;
    const tenant = useTenantStore((state) => state.tenant);
    const { t, i18n } = useTranslation();

    const sessionScopeKey = buildDashboardSessionScopeKey({ user, tenant });
    const [activeScopeKey, setActiveScopeKey] = useState(
        () => lastDashboardScopeByClient.get(queryClient) ?? sessionScopeKey,
    );
    const scopeMatches = activeScopeKey === sessionScopeKey;

    const statsQuery = useDashboardStats();
    const appointmentsQuery = useAppointments();
    const { alerts: upcomingLabAlerts, alertsByAppointmentId } = useUpcomingLabAlerts({
        enabled: scopeMatches && canViewModule('labs'),
    });
    const { data: miningSummary } = useTreatmentMiningSummary({
        enabled: scopeMatches && canViewModule('patients'),
    });
    const { refetch: refetchStats, error: statsError, failureReason: statsFailure } = statsQuery;
    const { refetch: refetchAppointments, error: appointmentsError, failureReason: appointmentsFailure } = appointmentsQuery;
    const isStatsDataRevoked = isAuthorizationError(statsError) || isAuthorizationError(statsFailure);
    const isAppointmentsDataRevoked = isAuthorizationError(appointmentsError) || isAuthorizationError(appointmentsFailure);

    useEffect(() => {
        if (!scopeMatches) {
            queryClient.resetQueries({ queryKey: queryKeys.dashboardStats, exact: true });
            queryClient.resetQueries({ queryKey: queryKeys.appointments, exact: true });
            queryClient.resetQueries({ queryKey: queryKeys.upcomingLabAlerts, exact: true });
            queryClient.resetQueries({ queryKey: queryKeys.treatmentMiningSummary });
            setActiveScopeKey(sessionScopeKey);
        }
        lastDashboardScopeByClient.set(queryClient, sessionScopeKey);
    }, [scopeMatches, sessionScopeKey, queryClient]);

    useEffect(() => {
        if (isStatsDataRevoked) discardDeniedData(queryClient, queryKeys.dashboardStats);
        if (isAppointmentsDataRevoked) discardDeniedData(queryClient, queryKeys.appointments);
    }, [isStatsDataRevoked, isAppointmentsDataRevoked, queryClient]);

    const tenantTimezone = tenant?.timezone;
    useEffect(() => {
        let timerId;
        const scheduleNextMidnight = () => {
            const delay = msUntilNextClinicMidnight(tenantTimezone);
            timerId = window.setTimeout(() => {
                queryClient.invalidateQueries({ queryKey: queryKeys.dashboardStats });
                queryClient.invalidateQueries({ queryKey: queryKeys.appointments });
                scheduleNextMidnight();
            }, delay);
        };
        scheduleNextMidnight();
        return () => {
            if (timerId) window.clearTimeout(timerId);
        };
    }, [tenantTimezone, queryClient]);

    const [modalOpen, setModalOpen] = useState(false);
    const [modalTitle, setModalTitle] = useState('');
    const [modalData, setModalData] = useState([]);
    const [modalLoading, setModalLoading] = useState(false);
    const [modalType, setModalType] = useState(null);
    const [isPatientModalOpen, setIsPatientModalOpen] = useState(false);

    const uiLanguage = i18n.resolvedLanguage || i18n.language || 'ar';
    const isArabic = String(uiLanguage).toLowerCase().startsWith('ar');

    const formatCurrency = useCallback(
        (amount) => formatDashboardCurrency(amount, uiLanguage),
        [uiLanguage],
    );

    const statsState = useMemo(() => resolveSourceState({
        data: statsQuery.data,
        isPending: statsQuery.isPending,
        isError: statsQuery.isError,
        error: statsQuery.error,
        isFetching: statsQuery.isFetching,
        isUsable: isUsableStatsData,
        scopeMatches,
        isDataRevoked: isStatsDataRevoked,
    }), [
        statsQuery.data,
        statsQuery.isPending,
        statsQuery.isError,
        statsQuery.error,
        statsQuery.isFetching,
        scopeMatches,
        isStatsDataRevoked,
    ]);

    const appointmentsState = useMemo(() => resolveSourceState({
        data: appointmentsQuery.data,
        isPending: appointmentsQuery.isPending,
        isError: appointmentsQuery.isError,
        error: appointmentsQuery.error,
        isFetching: appointmentsQuery.isFetching,
        isUsable: isUsableAppointmentsData,
        scopeMatches,
        isDataRevoked: isAppointmentsDataRevoked,
    }), [
        appointmentsQuery.data,
        appointmentsQuery.isPending,
        appointmentsQuery.isError,
        appointmentsQuery.error,
        appointmentsQuery.isFetching,
        scopeMatches,
        isAppointmentsDataRevoked,
    ]);

    const statsMetrics = useMemo(() => {
        if (!statsState.data) return null;
        const grossReceivables = statsState.data.gross_receivables;
        const patientCreditLiabilities = statsState.data.patient_credit_liabilities;
        const netPosition = statsState.data.net_position;
        const hasPositionMetrics =
            Number.isFinite(grossReceivables)
            && Number.isFinite(patientCreditLiabilities)
            && Number.isFinite(netPosition);
        return {
            new_patients_today: statsState.data.new_patients_today,
            appointments: statsState.data.total_appointments_today,
            revenue: statsState.data.today_received,
            outstanding: statsState.data.today_outstanding,
            chartData: Array.isArray(statsState.data.revenue_chart) ? statsState.data.revenue_chart : [],
            patientPosition: hasPositionMetrics
                ? {
                    grossReceivables,
                    patientCreditLiabilities,
                    netPosition,
                }
                : null,
        };
    }, [statsState.data]);

    const todayState = useMemo(
        () => resolveTodaySectionState({ statsState, appointmentsState }),
        [statsState, appointmentsState],
    );

    const statusDistribution = useMemo(
        () => (appointmentsState.data ? computeStatusDistribution(appointmentsState.data, t) : []),
        [appointmentsState.data, t],
    );

    const handleRetryStats = useCallback(() => {
        refetchStats();
    }, [refetchStats]);

    const handleRetryAppointments = useCallback(() => {
        refetchAppointments();
    }, [refetchAppointments]);

    const statsRetryAction = useMemo(() => ({
        key: 'retry-stats',
        label: t('dashboard.retry_stats'),
        loadingLabel: t('dashboard.retrying'),
        loading: statsState.isRetrying,
        onClick: handleRetryStats,
    }), [t, statsState.isRetrying, handleRetryStats]);

    const appointmentsRetryAction = useMemo(() => ({
        key: 'retry-appointments',
        label: t('dashboard.retry_appointments'),
        loadingLabel: t('dashboard.retrying'),
        loading: appointmentsState.isRetrying,
        onClick: handleRetryAppointments,
    }), [t, appointmentsState.isRetrying, handleRetryAppointments]);

    const todayErrorActions = useMemo(() => {
        const actions = [];
        if (todayState.statsFailed) actions.push(statsRetryAction);
        if (todayState.appointmentsFailed) actions.push(appointmentsRetryAction);
        return actions;
    }, [todayState.statsFailed, todayState.appointmentsFailed, statsRetryAction, appointmentsRetryAction]);

    const handleRevenueClick = useCallback(async () => {
        setModalTitle(t('dashboard.daily_income_details'));
        setModalOpen(true);
        setModalLoading(true);
        setModalType('payments');
        try {
            const res = await getTodayPayments();
            setModalData(res.data);
        } catch {
            toast.error(t('common.error_loading_data'));
        } finally {
            setModalLoading(false);
        }
    }, [t]);

    const handleOutstandingClick = useCallback(async () => {
        setModalTitle(t('dashboard.outstanding_today'));
        setModalOpen(true);
        setModalLoading(true);
        setModalType('debtors');
        try {
            const res = await getTodayDebtors();
            setModalData(res.data);
        } catch {
            toast.error(t('common.error_loading_data'));
        } finally {
            setModalLoading(false);
        }
    }, [t]);

    const modalColumns = useMemo(() => {
        const columns = [
            {
                header: t('common.patient', 'Patient'),
                accessorKey: modalType === 'payments' ? 'patient_name' : 'name',
                cell: ({ row }) => (
                    <div className="flex min-w-0 items-center gap-2 sm:gap-3">
                        <div className={`flex h-8 w-8 shrink-0 items-center justify-center rounded-control ${modalType === 'payments' ? 'bg-emerald-50 text-emerald-700 dark:bg-emerald-950/40 dark:text-emerald-400' : 'bg-amber-50 text-amber-700 dark:bg-amber-950/40 dark:text-amber-400'}`}>
                            {modalType === 'payments'
                                ? <Wallet size={15} aria-hidden="true" />
                                : <TrendingUp size={15} aria-hidden="true" />}
                        </div>
                        <span className="min-w-0 break-words font-semibold text-text-primary" dir="auto">{row.original.patient_name || row.original.name}</span>
                    </div>
                )
            }
        ];

        if (modalType === 'payments') {
            columns.push({
                header: t('common.time', 'Time'),
                accessorKey: 'date',
                cell: ({ getValue }) => {
                    const value = getValue();
                    return (
                        <span className="font-medium text-text-secondary tabular-nums" dir="ltr">
                            {value ? new Date(value).toLocaleTimeString(isArabic ? 'ar-EG' : 'en-US', { hour: '2-digit', minute: '2-digit' }) : '-'}
                        </span>
                    );
                }
            });
        }

        columns.push({
            header: t('common.amount', 'Amount'),
            accessorKey: 'amount',
            cell: ({ getValue }) => <span className="break-words text-sm font-semibold text-text-primary tabular-nums sm:text-base" dir="auto">{formatCurrency(getValue())}</span>
        });

        return columns;
    }, [modalType, t, formatCurrency, isArabic]);

    const todayCountLabel = useMemo(() => {
        if (todayState.status === 'loading') {
            return t('dashboard.appointments_count', { val: '...' });
        }
        if (todayState.status === 'ready') {
            return t('dashboard.appointments_count', { val: todayState.todaysAppointments.length });
        }
        return t('dashboard.unavailable');
    }, [todayState, t]);

    const todayErrorCopy = useMemo(() => {
        if (todayState.statsFailed && todayState.appointmentsFailed) {
            return {
                title: t('common.error_loading_data'),
                scheduleDesc: t('dashboard.today_both_error_desc'),
                efficiencyDesc: t('dashboard.efficiency_both_error_desc'),
            };
        }
        if (todayState.statsFailed) {
            return {
                title: todayState.statsAuthError ? t('common.access_denied') : t('dashboard.stats_load_error_title'),
                scheduleDesc: todayState.statsAuthError
                    ? t('dashboard.access_denied_stats')
                    : t('dashboard.today_stats_error_desc'),
                efficiencyDesc: todayState.statsAuthError
                    ? t('dashboard.access_denied_stats')
                    : t('dashboard.efficiency_stats_error_desc'),
            };
        }
        return {
            title: todayState.appointmentsAuthError ? t('common.access_denied') : t('dashboard.appointments_load_error_title'),
            scheduleDesc: todayState.appointmentsAuthError
                ? t('dashboard.access_denied_appointments')
                : t('dashboard.appointments_load_error_desc'),
            efficiencyDesc: todayState.appointmentsAuthError
                ? t('dashboard.access_denied_appointments')
                : t('dashboard.efficiency_appointments_error_desc'),
        };
    }, [todayState, t]);

    const formattedBusinessDate = useMemo(() => {
        const rawDate = statsState.data?.business_date;
        if (!rawDate || typeof rawDate !== 'string') return null;
        const parsed = new Date(`${rawDate}T00:00:00`);
        if (Number.isNaN(parsed.getTime())) return null;
        try {
            return new Intl.DateTimeFormat(isArabic ? 'ar-EG' : 'en-US', {
                weekday: 'long',
                year: 'numeric',
                month: 'long',
                day: 'numeric',
            }).format(parsed);
        } catch {
            return rawDate;
        }
    }, [statsState.data?.business_date, isArabic]);

    const hasPosition = canViewPatientPosition && Boolean(statsMetrics?.patientPosition);
    const hasSummary = canViewFinancialData || hasPosition;
    const showSchedule = todayState.status === 'ready' && todayState.todaysAppointments.length > 0;

    const performance = (
        <DashboardPerformance
            collapsible={hasSummary && showSchedule && statusDistribution.length > 0}
            appointmentsState={appointmentsState}
            appointmentsRetryAction={appointmentsRetryAction}
            statusDistribution={statusDistribution}
            todayState={todayState}
            todayErrorCopy={todayErrorCopy}
            todayErrorActions={todayErrorActions}
            statsRetryAction={statsRetryAction}
        />
    );

    return (
        <div className="min-w-0 space-y-3 pb-8 sm:space-y-4 sm:pb-10 max-sm:[&_h1]:text-xl">
            <PageHeader
                title={tenant?.name || t('sidebar.dashboard')}
                subtitle={formattedBusinessDate || t('dashboard.clinic_overview_today')}
                actions={<DashboardQuickActions onAddPatient={() => setIsPatientModalOpen(true)} />}
            />

            <OnboardingChecklistWidget />

            {(statsState.isStale || appointmentsState.isStale) && (
                <div className="space-y-2.5">
                    {statsState.isStale && (
                        <DashboardStaleWarning
                            testId="dashboard-stats-stale-warning"
                            retryTestId="dashboard-retry-stats-stale"
                            message={t('dashboard.stale_stats_warning')}
                            retryLabel={t('dashboard.retry_stats')}
                            retryingLabel={t('dashboard.retrying')}
                            isRetrying={statsState.isRetrying}
                            onRetry={handleRetryStats}
                        />
                    )}
                    {appointmentsState.isStale && (
                        <DashboardStaleWarning
                            testId="dashboard-appointments-stale-warning"
                            retryTestId="dashboard-retry-appointments-stale"
                            message={t('dashboard.stale_appointments_warning')}
                            retryLabel={t('dashboard.retry_appointments')}
                            retryingLabel={t('dashboard.retrying')}
                            isRetrying={appointmentsState.isRetrying}
                            onRetry={handleRetryAppointments}
                        />
                    )}
                </div>
            )}

            <div className={`stats-grid grid min-w-0 grid-cols-2 gap-px overflow-hidden rounded-card border border-border bg-border shadow-low ${canViewFinancialData ? 'md:grid-cols-4' : ''}`}>
                {statsState.status === 'loading' ? (
                    Array.from({ length: canViewFinancialData ? 4 : 2 }, (_, index) => (
                        <div key={index} className="h-[68px] animate-pulse bg-surface sm:h-[88px]" />
                    ))
                ) : statsState.status === 'error' ? (
                    <div className="col-span-full bg-surface">
                        <DashboardSourceError
                            testId="dashboard-stats-error"
                            title={statsState.isAuthError ? t('common.access_denied') : t('dashboard.stats_load_error_title')}
                            description={statsState.isAuthError ? t('dashboard.access_denied_stats') : t('dashboard.stats_load_error_desc')}
                            actions={[statsRetryAction]}
                        />
                    </div>
                ) : (
                    <>
                        <KpiMetricCard
                            iconClassName="text-primary-700 dark:text-primary-300"
                            title={t('dashboard.appointments_today')}
                            value={statsMetrics.appointments}
                            meta={t('dashboard.confirmed_booking')}
                            icon={Calendar}
                            onClick={() => navigate('/appointments')}
                        />
                        <KpiMetricCard
                            iconClassName="text-teal-700 dark:text-teal-300"
                            title={t('dashboard.new_patients_today')}
                            value={statsMetrics.new_patients_today}
                            meta={t('dashboard.registered_today')}
                            icon={Users}
                            onClick={() => navigate('/patients')}
                        />
                        {canViewFinancialData && (
                            <>
                                <KpiMetricCard
                                    iconClassName="text-emerald-700 dark:text-emerald-300"
                                    title={t('dashboard.daily_income')}
                                    value={formatCurrency(statsMetrics.revenue)}
                                    meta={t('dashboard.cash_collection')}
                                    icon={Wallet}
                                    onClick={handleRevenueClick}
                                />
                                <KpiMetricCard
                                    iconClassName="text-amber-700 dark:text-amber-300"
                                    title={t('dashboard.due_today')}
                                    value={formatCurrency(statsMetrics.outstanding)}
                                    meta={t('dashboard.to_collect')}
                                    icon={Activity}
                                    onClick={handleOutstandingClick}
                                />
                            </>
                        )}
                    </>
                )}
            </div>

            {scopeMatches && (
                <DashboardAttention
                    alerts={canViewModule('labs') ? upcomingLabAlerts : []}
                    summary={canViewModule('patients') ? miningSummary : null}
                    onOpenOrder={(alert) => navigate(`/patients/${alert.patient_id}?tab=labs`)}
                />
            )}

            <div className="grid min-w-0 grid-cols-1 items-start gap-4 lg:grid-cols-[minmax(0,1.64fr)_minmax(0,1fr)]">
                <div className="min-w-0 space-y-4">
                    <section className="min-w-0 overflow-hidden rounded-card border border-border bg-surface shadow-low">
                        <div className="flex min-w-0 flex-wrap items-center justify-between gap-1 px-3 pt-2 sm:px-5 sm:pt-3">
                            <h2 className="text-sm font-bold text-text-primary min-[380px]:text-base sm:text-lg">{t('dashboard.appointments_today')}</h2>
                            <Button variant="ghost" size="sm" className="min-h-10 gap-1 max-sm:px-1 text-primary-700 dark:text-primary-300" onClick={() => navigate('/appointments')}>
                                {t('dashboard.view_full_schedule')}
                                <ChevronLeft size={16} className="ltr:rotate-180" aria-hidden="true" />
                            </Button>
                        </div>
                        {showSchedule ? (
                            <DashboardSchedule
                                key={statsState.data.business_date}
                                appointments={todayState.todaysAppointments}
                                alertsByAppointmentId={scopeMatches && canViewModule('labs') ? alertsByAppointmentId : null}
                                countLabel={todayCountLabel}
                                onOpenSchedule={() => navigate('/appointments')}
                            />
                        ) : (
                            <div data-testid="dashboard-today-list" className="space-y-2 p-4">
                                {todayState.status !== 'loading' && (
                                    <span data-testid="dashboard-today-count" className="text-sm text-text-secondary">{todayCountLabel}</span>
                                )}
                                {todayState.status === 'loading' ? (
                                    Array.from({ length: 5 }).map((_, index) => <div key={index} className="h-16 w-full rounded-card bg-surface-subtle animate-pulse" />)
                                ) : todayState.status === 'error' ? (
                                    <DashboardSourceError
                                        testId="dashboard-today-error"
                                        compact
                                        title={todayErrorCopy.title}
                                        description={todayErrorCopy.scheduleDesc}
                                        actions={todayErrorActions}
                                    />
                                ) : todayState.status === 'missing_business_date' ? (
                                    <DashboardUnavailableNotice
                                        testId="dashboard-today-unavailable"
                                        compact
                                        title={t('dashboard.business_date_unavailable_title')}
                                        description={t('dashboard.business_date_unavailable_schedule')}
                                        action={statsRetryAction}
                                    />
                                ) : (
                                    <div className="flex flex-col items-center justify-center py-8 text-center sm:py-12">
                                        <div className="mb-3 flex h-11 w-11 items-center justify-center rounded-control bg-surface-subtle text-text-muted">
                                            <Calendar size={20} aria-hidden="true" />
                                        </div>
                                        <p className="text-sm font-medium text-text-secondary">{t('dashboard.no_appointments_today')}</p>
                                        <Button variant="ghost" size="sm" onClick={() => navigate('/appointments')} className="mt-2 min-h-10">
                                            + {t('dashboard.add_new_appointment')}
                                        </Button>
                                    </div>
                                )}
                            </div>
                        )}
                    </section>
                    {hasSummary && performance}
                </div>
                {hasSummary ? (
                    <div className="min-w-0 space-y-4">
                        {canViewFinancialData && (
                            <Card className="min-w-0">
                                <div className="mb-3 flex min-w-0 flex-wrap items-start justify-between gap-1">
                                    <div className="min-w-0 flex-1">
                                        <h3 className="flex min-w-0 items-center gap-2 text-base font-semibold text-text-primary sm:text-lg">
                                            <TrendingUp size={18} className="shrink-0 text-primary-700 dark:text-primary-400" aria-hidden="true" />
                                            <span className="min-w-0 break-words">{t('dashboard.revenue_analysis')}</span>
                                        </h3>
                                        <p className="mt-0.5 break-words text-xs text-text-secondary sm:text-sm">{t('dashboard.revenue_growth')}</p>
                                    </div>
                                    {canViewModule('reports') && (
                                        <Button variant="ghost" size="sm" onClick={() => navigate('/finance/reports')}>
                                            {t('dashboard.actions.view_analytics')}
                                        </Button>
                                    )}
                                </div>
                                <div className={statsState.status === 'error' ? 'min-w-0' : 'h-40 min-w-0 w-full'}>
                                    {statsState.status === 'loading' ? (
                                        <div className="h-full w-full rounded-card bg-surface-subtle animate-pulse" />
                                    ) : statsState.status === 'error' ? (
                                        <div className="flex h-full items-center justify-center">
                                            <DashboardSourceError
                                                testId="dashboard-revenue-error"
                                                compact
                                                title={statsState.isAuthError ? t('common.access_denied') : t('dashboard.stats_load_error_title')}
                                                description={statsState.isAuthError ? t('dashboard.access_denied_stats') : t('dashboard.revenue_load_error_desc')}
                                                actions={[statsRetryAction]}
                                            />
                                        </div>
                                    ) : statsMetrics.chartData.some(point => Number(point.revenue) !== 0) ? (
                                        <div className="h-full w-full" style={{ direction: 'ltr' }}>
                                            <LazyChart>
                                                <RevenueChart data={statsMetrics.chartData} formatCurrency={formatCurrency} revenueLabel={t('dashboard.revenue')} />
                                            </LazyChart>
                                        </div>
                                    ) : (
                                        <div className="flex h-full flex-col items-center justify-center gap-2.5 text-center text-text-secondary">
                                            <div className="flex h-11 w-11 items-center justify-center rounded-control bg-surface-subtle text-text-muted">
                                                <BarChart3 size={20} aria-hidden="true" />
                                            </div>
                                            <p className="text-sm">{t('dashboard.no_financial_data')}</p>
                                        </div>
                                    )}
                                </div>
                            </Card>
                        )}
                        {hasPosition && (
                            <PatientPositionCard
                                grossReceivables={statsMetrics.patientPosition.grossReceivables}
                                patientCreditLiabilities={statsMetrics.patientPosition.patientCreditLiabilities}
                                netPosition={statsMetrics.patientPosition.netPosition}
                                canOpenAccounts={canViewModule('finance') && canViewModule('reports')}
                                onOpenAccounts={() => navigate('/finance/patient-accounts')}
                            />
                        )}
                    </div>
                ) : performance}
            </div>

            <PatientModal isOpen={isPatientModalOpen} onClose={() => setIsPatientModalOpen(false)} />

            <Modal isOpen={modalOpen} onClose={() => setModalOpen(false)} title={modalTitle} size="lg">
                <AdvancedTable
                    data={modalData}
                    columns={modalColumns}
                    isLoading={modalLoading}
                    emptyMessage={t('dashboard.no_data')}
                    pagination={modalData.length > 5}
                    pageSize={5}
                />
            </Modal>
        </div>
    );
}
