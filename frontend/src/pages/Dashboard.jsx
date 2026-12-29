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
    Home,
    Clock,
    BarChart3,
} from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { LazyChart } from '@/components/charts/LazyChart';
import { motion } from '@/lib/motion';
import { queryKeys } from '@/lib/queryClient';
import { getTodayPayments, getTodayDebtors } from '@/api';
import { useDashboardStats } from '@/hooks/useDashboard';
import { useAppointments } from '@/hooks/useAppointments';
import { useAuth } from '@/auth/useAuth';
import { usePermissions } from '@/auth/usePermissions';
import { useTenantStore } from '@/store/tenant.store';
import { Card, Button, Badge, Modal, PageHeader, toast, AdvancedTable } from '@/shared/ui';
import DashboardQuickActions from '@/features/dashboard/DashboardQuickActions';
import PatientPositionCard from '@/features/dashboard/PatientPositionCard';
import OnboardingChecklistWidget from '@/features/onboarding/components/OnboardingChecklistWidget';
import LateLabWorkBadge, { UpcomingLabAlertsPanel } from '@/features/lab/LateLabWorkBadge';
import ParkedRevenueCard from '@/features/mining/ParkedRevenueCard';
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
const StatusChart = lazy(() => import('@/features/dashboard/DashboardCharts').then(module => ({ default: module.StatusChart })));

// Tracks only the last clinic/actor scope key seen per QueryClient instance (never stores data).
const lastDashboardScopeByClient = new WeakMap();

const KPI_ICON_WELLS = {
    primary: 'bg-primary-50 border-primary-200/70 text-primary-700 dark:bg-primary-950/50 dark:border-primary-800/60 dark:text-primary-300',
    emerald: 'bg-emerald-50 border-emerald-200/70 text-emerald-700 dark:bg-emerald-950/50 dark:border-emerald-800/60 dark:text-emerald-300',
    amber: 'bg-amber-50 border-amber-200/70 text-amber-800 dark:bg-amber-950/50 dark:border-amber-800/60 dark:text-amber-300',
    teal: 'bg-teal-50 border-teal-200/70 text-teal-700 dark:bg-teal-950/50 dark:border-teal-800/60 dark:text-teal-300',
};

function getAppointmentStatusBadge(status, t) {
    switch (status) {
        case 'Completed':
            return { variant: 'success', label: t('appointments.status.completed', 'Completed') };
        case 'In-Chair':
        case 'In Chair':
        case 'In Progress':
            return { variant: 'info', label: t('appointments.status.in_chair', 'In-Chair') };
        case 'Waiting':
        case 'Arrived':
            return { variant: 'warning', label: t('appointments.status.waiting', 'Waiting') };
        case 'Cancelled':
            return { variant: 'danger', label: t('appointments.status.cancelled', 'Cancelled') };
        case 'Postponed':
            return { variant: 'warning', label: t('appointments.status.postponed', 'Postponed') };
        case 'No Show':
            return { variant: 'danger', label: t('appointments.status.no_show', 'No Show') };
        default:
            return { variant: 'primary', label: t('appointments.status.scheduled', status || 'Scheduled') };
    }
}

const KpiMetricCard = memo(({ title, value, meta, icon: Icon, hero = false, tone = 'primary', valueClassName = 'text-text-primary', onClick }) => {
    const iconWellClass = KPI_ICON_WELLS[tone] || KPI_ICON_WELLS.primary;
    return (
        <button
            type="button"
            onClick={onClick}
            className={`group flex w-full min-w-0 flex-col justify-between rounded-card border border-border text-start shadow-low transition-colors duration-fast hover:border-primary-300 dark:hover:border-primary-700 hover:shadow-low focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus ${
                hero
                    ? 'border-t-[3px] border-t-primary-700 dark:border-t-primary-400 bg-primary-50/40 dark:bg-primary-950/20 min-h-[124px] p-5 lg:col-span-2'
                    : 'bg-surface min-h-[112px] p-4'
            }`}
        >
            <span className="flex w-full items-center justify-between gap-2">
                <span className="min-w-0 break-words text-xs font-medium text-text-secondary sm:text-sm">
                    {title}
                </span>
                <span className={`inline-flex h-10 w-10 shrink-0 items-center justify-center rounded-control border ${iconWellClass}`}>
                    <Icon size={18} aria-hidden="true" />
                </span>
            </span>
            <span className="mt-3 min-w-0">
                <strong
                    className={`block min-w-0 break-words font-bold tracking-tight tabular-nums ${
                        hero ? 'text-2xl sm:text-3xl' : 'text-xl sm:text-2xl'
                    } ${valueClassName}`}
                    dir="auto"
                >
                    {value}
                </strong>
                {meta ? (
                    <span className="mt-1 block truncate text-xs text-text-muted">
                        {meta}
                    </span>
                ) : null}
            </span>
        </button>
    );
});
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

    return (
        <div className="min-w-0 space-y-5 pb-8 sm:space-y-6 sm:pb-10">
            <PageHeader
                title={tenant?.name || t('sidebar.dashboard')}
                subtitle={formattedBusinessDate || t('dashboard.clinic_overview_today')}
                breadcrumbs={[{ label: t('sidebar.dashboard'), icon: Home }]}
                actions={<DashboardQuickActions onAddPatient={() => setIsPatientModalOpen(true)} />}
            />

            <OnboardingChecklistWidget />

            {scopeMatches && upcomingLabAlerts.length > 0 && (
                <UpcomingLabAlertsPanel
                    alerts={upcomingLabAlerts}
                    onOpenOrder={(alert) => navigate(`/patients/${alert.patient_id}?tab=labs`)}
                />
            )}

            {scopeMatches && <ParkedRevenueCard summary={miningSummary} />}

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

            <div className="stats-grid grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-5 lg:gap-4">
                {statsState.status === 'loading' ? (
                    Array.from({ length: 4 }).map((_, index) => (
                        <div
                            key={index}
                            className={`flex min-h-[112px] min-w-0 flex-col justify-between rounded-card border border-border bg-surface p-4 ${
                                index === 0 ? 'sm:min-h-[124px] lg:col-span-2 lg:p-5' : ''
                            }`}
                        >
                            <div className="flex items-center justify-between gap-2">
                                <div className="h-3.5 w-24 rounded bg-surface-hover animate-pulse" />
                                <div className="h-4 w-4 rounded bg-surface-hover animate-pulse" />
                            </div>
                            <div className="mt-4 space-y-2">
                                <div className="h-7 w-1/2 rounded bg-surface-hover animate-pulse" />
                                <div className="h-3 w-1/3 rounded bg-surface-hover animate-pulse" />
                            </div>
                        </div>
                    ))
                ) : statsState.status === 'error' ? (
                    <div className="sm:col-span-2 lg:col-span-5">
                        <DashboardSourceError
                            testId="dashboard-stats-error"
                            title={statsState.isAuthError ? t('common.access_denied') : t('dashboard.stats_load_error_title')}
                            description={statsState.isAuthError ? t('dashboard.access_denied_stats') : t('dashboard.stats_load_error_desc')}
                            actions={[statsRetryAction]}
                        />
                    </div>
                ) : (
                    <>
                        {canViewFinancialData && (
                            <>
                                <KpiMetricCard
                                    hero
                                    tone="emerald"
                                    title={t('dashboard.daily_income')}
                                    value={formatCurrency(statsMetrics.revenue)}
                                    meta={t('dashboard.cash_collection')}
                                    icon={Wallet}
                                    onClick={handleRevenueClick}
                                />
                                <KpiMetricCard
                                    tone="amber"
                                    title={t('dashboard.outstanding_today')}
                                    value={formatCurrency(statsMetrics.outstanding)}
                                    meta={t('dashboard.to_collect')}
                                    icon={Activity}
                                    valueClassName={Number(statsMetrics.outstanding) > 0 ? 'text-amber-700 dark:text-amber-400' : 'text-text-primary'}
                                    onClick={handleOutstandingClick}
                                />
                            </>
                        )}
                        <KpiMetricCard
                            tone="primary"
                            title={t('dashboard.appointments_today')}
                            value={statsMetrics.appointments}
                            meta={t('dashboard.confirmed_booking')}
                            icon={Calendar}
                            onClick={() => navigate('/appointments')}
                        />
                        <KpiMetricCard
                            tone="teal"
                            title={t('dashboard.new_patients_today')}
                            value={statsMetrics.new_patients_today}
                            meta={t('dashboard.registered_today')}
                            icon={Users}
                            onClick={() => navigate('/patients')}
                        />
                    </>
                )}
            </div>

            {canViewPatientPosition && statsState.status !== 'loading' && statsState.status !== 'error' && statsMetrics?.patientPosition && (
                <PatientPositionCard
                    grossReceivables={statsMetrics.patientPosition.grossReceivables}
                    patientCreditLiabilities={statsMetrics.patientPosition.patientCreditLiabilities}
                    netPosition={statsMetrics.patientPosition.netPosition}
                    canOpenAccounts={canViewModule('finance') && canViewModule('reports')}
                    onOpenAccounts={() => navigate('/finance/patient-accounts')}
                />
            )}

            <div className="grid min-w-0 grid-cols-1 gap-5 lg:grid-cols-3 lg:gap-6">
                <div className="min-w-0 space-y-5 lg:col-span-2 lg:space-y-6">
                    {canViewFinancialData && (
                    <Card className="min-w-0 sm:min-h-[380px] lg:min-h-[420px]">
                        <div className="mb-4 flex min-w-0 items-start justify-between gap-3 sm:mb-6">
                            <div className="min-w-0">
                                <h3 className="flex min-w-0 items-center gap-2 text-base font-semibold text-text-primary sm:text-lg">
                                    <TrendingUp size={18} className="shrink-0 text-primary-700 dark:text-primary-400" aria-hidden="true" />
                                    <span className="min-w-0 break-words">{t('dashboard.revenue_analysis')}</span>
                                </h3>
                                <p className="mt-0.5 break-words text-xs text-text-secondary sm:text-sm">{t('dashboard.revenue_growth')}</p>
                            </div>
                        </div>
                        <div className="h-[230px] min-w-0 w-full sm:h-[280px] lg:h-[310px]">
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

                    <div className="grid min-w-0 grid-cols-1 gap-4 md:grid-cols-2 lg:gap-5">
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

                        <Card className="flex min-w-0 flex-col justify-between p-5">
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
                                            <span className="shrink-0 text-2xl font-bold text-text-primary tabular-nums">
                                                {todayState.efficiency}%
                                            </span>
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
                </div>

                <div className="order-first min-w-0 space-y-5 lg:order-none lg:space-y-6">
                    <Card className="relative flex h-full min-w-0 flex-col overflow-hidden">
                        <div className="mb-4 flex min-w-0 items-center justify-between gap-2">
                            <h3 className="flex min-w-0 items-center gap-2 text-base font-semibold text-text-primary">
                                <Calendar className="shrink-0 text-primary-700 dark:text-primary-400" size={18} aria-hidden="true" />
                                <span className="break-words">{t('dashboard.appointments_today')}</span>
                            </h3>
                            {todayState.status !== 'loading' && (
                                <span
                                    data-testid="dashboard-today-count"
                                    className="shrink-0 rounded-control border border-primary-200 bg-primary-50 px-2.5 py-1 text-xs font-semibold text-primary-800 dark:border-primary-800/60 dark:bg-primary-950/50 dark:text-primary-300 tabular-nums"
                                >
                                    {todayCountLabel}
                                </span>
                            )}
                        </div>

                        <div
                            data-testid="dashboard-today-list"
                            className="max-h-[420px] min-w-0 flex-1 space-y-2 overflow-y-auto overscroll-contain pe-1 sm:max-h-[500px]"
                        >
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
                            ) : todayState.todaysAppointments.length > 0 ? (
                                todayState.todaysAppointments.map((appointment) => {
                                    const statusBadge = getAppointmentStatusBadge(appointment.status, t);
                                    const apptLabAlerts = scopeMatches ? alertsByAppointmentId.get(appointment.id) : null;
                                    return (
                                        <div key={appointment.id} className="space-y-1.5">
                                            <button
                                                type="button"
                                                onClick={() => navigate('/appointments')}
                                                className="flex min-h-16 w-full min-w-0 items-start gap-3 rounded-card border border-border bg-surface-subtle p-3 text-start transition-colors duration-fast hover:border-border-strong hover:bg-surface-hover"
                                            >
                                                <span className="min-w-0 flex-1">
                                                    <span className="flex min-w-0 flex-wrap items-center justify-between gap-1.5">
                                                        <strong className="min-w-0 break-words text-sm font-semibold text-text-primary" dir="auto">{appointment.patient_name}</strong>
                                                        <span className="inline-flex shrink-0 items-center gap-1.5">
                                                            <Badge size="xs" variant={statusBadge.variant}>
                                                                {statusBadge.label}
                                                            </Badge>
                                                            <span className="inline-flex items-center gap-1 rounded-control border border-border bg-surface px-2 py-0.5 text-xs font-medium text-text-secondary tabular-nums" dir="ltr">
                                                                <Clock size={12} aria-hidden="true" />
                                                                {new Date(appointment.date_time).toLocaleTimeString(isArabic ? 'ar-EG' : 'en-US', { hour: '2-digit', minute: '2-digit' })}
                                                            </span>
                                                        </span>
                                                    </span>
                                                    <span className="mt-1 line-clamp-2 block break-words text-xs text-text-secondary">{appointment.notes || t('appointments.table.regular_visit')}</span>
                                                </span>
                                            </button>
                                            {apptLabAlerts && apptLabAlerts.length > 0 && (
                                                <LateLabWorkBadge
                                                    alerts={apptLabAlerts}
                                                    compact
                                                    onOpenOrder={(alert) => navigate(`/patients/${alert.patient_id}?tab=labs`)}
                                                />
                                            )}
                                        </div>
                                    );
                                })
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

                        {(todayState.status === 'ready') && todayState.todaysAppointments.length > 0 && (
                            <Button variant="secondary" className="mt-4 min-h-10 w-full justify-center" onClick={() => navigate('/appointments')}>
                                {t('dashboard.view_full_schedule')}
                                <ChevronLeft size={16} className="me-2 rtl:rotate-180" aria-hidden="true" />
                            </Button>
                        )}
                    </Card>
                </div>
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
