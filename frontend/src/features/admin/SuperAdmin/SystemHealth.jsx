import { useState, useEffect, useCallback } from 'react';
import logger from '@/utils/logger';
import { api } from '@/api';
import { Activity, Server, Clock, CheckCircle, AlertTriangle, Play, RefreshCw, XCircle } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { toast } from '@/shared/ui';
import { useSystemHealth, useInvalidateSystemHealth, HEALTH_STATUS_CLASS_MAP } from './hooks/useSystemHealth';

export default function SystemHealth() {
    const { t, i18n } = useTranslation();
    const isRtl = i18n.language?.startsWith('ar');
    const [jobs, setJobs] = useState([]);
    const [jobsLoading, setJobsLoading] = useState(true);
    const [jobsError, setJobsError] = useState(null);
    const [runningHealthCheck, setRunningHealthCheck] = useState(false);
    const [runningBusinessCheck, setRunningBusinessCheck] = useState(false);

    // Shared Health Query Hook
    const { data: health, isLoading: healthLoading, error: healthError } = useSystemHealth();
    const invalidateHealth = useInvalidateSystemHealth();

    const fetchJobs = useCallback(async () => {
        setJobsLoading(true);
        try {
            const res = await api.get('/api/v1/admin/security/jobs');
            setJobs(Array.isArray(res.data) ? res.data : []);
            setJobsError(null);
        } catch (error) {
            logger.error("Failed to fetch jobs", error);
            setJobsError(error.message || 'فشل تحميل سجل المهام');
            setJobs([]);
        } finally {
            setJobsLoading(false);
        }
    }, []);

    useEffect(() => {
        fetchJobs();
        const interval = setInterval(fetchJobs, 30000);
        return () => clearInterval(interval);
    }, [fetchJobs]);

    const runHealthCheck = async () => {
        setRunningHealthCheck(true);
        try {
            const res = await api.post('/api/v1/admin/health/check');
            invalidateHealth();
            if (res.data?.notification_sent) {
                toast.success(t('super_admin.health.check_success_alerts') || 'تم الفحص وتم إرسال تنبيهات');
            } else {
                toast.success(t('super_admin.health.check_success_stable') || 'النظام مستقر تماماً');
            }
            await fetchJobs();
        } catch (err) {
            toast.error(t('common.error') || 'حدث خطأ أثناء فحص النظام');
        } finally {
            setRunningHealthCheck(false);
        }
    };

    const runBusinessCheck = async () => {
        setRunningBusinessCheck(true);
        try {
            const res = await api.post('/api/v1/admin/business/check');
            const { expiring_alerts, churn_alerts } = res.data || {};
            invalidateHealth();
            toast.success(t('super_admin.health.business_check_success', { expiring: expiring_alerts || 0, churn: churn_alerts || 0 }) || `تم فحص الأعمال: ${expiring_alerts || 0} منتهي، ${churn_alerts || 0} ركود`);
            await fetchJobs();
        } catch (error) {
            toast.error(t('super_admin.health.business_check_error') || 'فشل فحص الأعمال');
        } finally {
            setRunningBusinessCheck(false);
        }
    };

    const totalJobs = jobs.length;
    const successJobs = jobs.filter(j => j.status === 'success').length;
    const stats = {
        // When zero jobs exist, rate is "—" rather than a fake 100% or 0%
        successRate: totalJobs > 0 ? `${((successJobs / totalJobs) * 100).toFixed(1)}%` : (jobsLoading ? '...' : '—'),
        lastBackup: jobs.find(j => (j.job_name || '').toLowerCase().includes('backup'))?.started_at || null,
        avgLatency: totalJobs > 0 ? `${(jobs.reduce((acc, j) => acc + (Number(j.duration_seconds) || 0), 0) / totalJobs).toFixed(2)}s` : '—'
    };

    const healthScore = health?.score !== null && health?.score !== undefined ? health.score : 0;
    const statusKey = healthError ? 'unknown' : (health?.status || (healthScore >= 90 ? 'healthy' : (healthScore >= 70 ? 'warning' : 'critical')));
    const classes = HEALTH_STATUS_CLASS_MAP[statusKey] || HEALTH_STATUS_CLASS_MAP.unknown;

    const getJobStatusBadge = (status) => {
        const normalized = (status || '').toLowerCase();
        switch (normalized) {
            case 'success':
                return {
                    label: t('super_admin.health.status_success') || 'ناجح',
                    className: 'bg-emerald-100 text-emerald-700 dark:bg-emerald-950/40 dark:text-emerald-400',
                    icon: CheckCircle
                };
            case 'running':
                return {
                    label: t('super_admin.health.status_running') || 'قيد التشغيل',
                    className: 'bg-blue-100 text-blue-700 dark:bg-blue-950/40 dark:text-blue-400',
                    icon: Play
                };
            case 'pending':
                return {
                    label: t('super_admin.health.status_pending') || 'قيد الانتظار',
                    className: 'bg-amber-100 text-amber-700 dark:bg-amber-950/40 dark:text-amber-400',
                    icon: Clock
                };
            case 'failed':
            default:
                return {
                    label: t('super_admin.health.status_failed') || 'فاشل',
                    className: 'bg-rose-100 text-rose-700 dark:bg-rose-950/40 dark:text-rose-400',
                    icon: XCircle
                };
        }
    };

    return (
        <div className="space-y-6" dir={isRtl ? 'rtl' : 'ltr'}>
            <div className="flex flex-col items-start justify-between gap-4 md:flex-row md:items-center">
                <h3 className="flex items-center gap-2 text-xl font-bold text-text-primary">
                    <Activity className="text-primary" aria-hidden="true" />
                    {t('super_admin.health.background_jobs') || 'المهام الخلفية وصحة النظام'}
                </h3>
                <div className="flex w-full gap-3 md:w-auto">
                    {/* Secondary Action: Business Check */}
                    <button
                        type="button"
                        onClick={runBusinessCheck}
                        disabled={runningBusinessCheck || runningHealthCheck}
                        className="flex flex-1 cursor-pointer items-center justify-center gap-2 rounded-control border border-border bg-surface-subtle px-4 py-2.5 text-sm font-bold text-text-primary transition-colors hover:bg-surface-hover disabled:opacity-50 md:flex-none"
                    >
                        <RefreshCw size={15} className={runningBusinessCheck ? 'animate-spin' : ''} aria-hidden="true" />
                        {runningBusinessCheck ? (t('super_admin.health.checking') || 'جاري الفحص...') : (t('super_admin.health.run_business_check') || 'فحص الأعمال')}
                    </button>
                    {/* Primary Action: Run System Health Check */}
                    <button
                        type="button"
                        onClick={runHealthCheck}
                        disabled={runningHealthCheck || runningBusinessCheck}
                        className="flex flex-1 cursor-pointer items-center justify-center gap-2 rounded-control bg-primary-700 px-5 py-2.5 text-sm font-bold text-white transition-colors hover:bg-primary-800 disabled:opacity-50 md:flex-none"
                    >
                        <Activity size={16} aria-hidden="true" />
                        {runningHealthCheck ? (t('super_admin.health.checking') || 'جاري الفحص...') : (t('super_admin.health.run_system_check') || 'فحص شامل للنظام')}
                    </button>
                </div>
            </div>

            {/* Health Score Overview */}
            <div className="flex flex-col items-center gap-6 rounded-card border border-border bg-surface p-6 md:flex-row">
                <div className="relative flex-shrink-0">
                    <svg className="h-32 w-32 -rotate-90 transform" aria-hidden="true">
                        <circle
                            cx="64"
                            cy="64"
                            r="58"
                            stroke="currentColor"
                            strokeWidth="12"
                            className="text-surface-subtle"
                            fill="transparent"
                        />
                        <circle
                            cx="64"
                            cy="64"
                            r="58"
                            stroke="currentColor"
                            strokeWidth="12"
                            strokeDasharray={364.4}
                            strokeDashoffset={364.4 - (364.4 * (healthScore || 0)) / 100}
                            strokeLinecap="round"
                            className={classes.text}
                            fill="transparent"
                        />
                    </svg>
                    <div className="absolute inset-0 flex flex-col items-center justify-center">
                        <span className="text-3xl font-bold tabular-nums text-text-primary">
                            {healthLoading ? '...' : (healthError ? '—' : `${healthScore}%`)}
                        </span>
                        <span className="text-[11px] font-bold text-text-muted">
                            {t('super_admin.health.health_score') || 'الصحة'}
                        </span>
                    </div>
                </div>

                <div className="flex-1 space-y-3 text-start">
                    <div>
                        <div className="flex items-center gap-2">
                            <h4 className="text-lg font-bold text-text-primary">
                                {t('super_admin.health.overall_status') || 'الحالة العامة للنظام'}
                            </h4>
                            <span className={`rounded-full px-3 py-0.5 text-xs font-bold ${classes.bgLight} ${classes.text}`}>
                                {healthError ? (t('super_admin.health.unknown') || 'غير محدد') : (statusKey === 'healthy' ? (t('super_admin.health.stable') || 'مستقر') : (statusKey === 'warning' ? (t('super_admin.health.warning') || 'تحذير') : (t('super_admin.health.critical') || 'حرج')))}
                            </span>
                        </div>
                        <p className="mt-1 text-sm text-text-secondary">
                            {t('super_admin.health.overview_desc') || 'تحليل دائم لأداء المهام وقاعدة البيانات والأمان'}
                        </p>
                    </div>

                    {/* Alerts Summary list */}
                    <div className="space-y-1.5">
                        {(!health?.alerts || health.alerts.length === 0) ? (
                            <div className="flex items-center gap-2 text-sm font-medium text-emerald-600 dark:text-emerald-400">
                                <CheckCircle size={16} aria-hidden="true" />
                                <span>{t('super_admin.health.no_active_alerts') || 'لا توجد تنبيهات حرجة نشطة'}</span>
                            </div>
                        ) : (
                            health.alerts.slice(0, 3).map((alert, idx) => (
                                <div key={idx} className="flex items-center gap-2 text-sm font-medium text-rose-600 dark:text-rose-400">
                                    <AlertTriangle size={16} aria-hidden="true" />
                                    <span>{typeof alert === 'string' ? alert : (alert?.message || alert?.title || 'System Alert')}</span>
                                </div>
                            ))
                        )}
                    </div>
                </div>

                {/* Micro Stats */}
                <div className="flex w-full justify-between gap-4 border-t border-border pt-4 md:w-auto md:flex-col md:border-s md:border-t-0 md:ps-6 md:pt-0">
                    <div>
                        <span className="block text-xs font-bold text-text-secondary">{t('super_admin.health.job_success_rate') || 'نسبة نجاح المهام'}</span>
                        <span className="text-xl font-bold tabular-nums text-text-primary">{stats.successRate}</span>
                    </div>
                    <div>
                        <span className="block text-xs font-bold text-text-secondary">{t('super_admin.health.avg_latency') || 'متوسط زمن التنفيذ'}</span>
                        <span className="text-xl font-bold tabular-nums text-text-primary">{stats.avgLatency}</span>
                    </div>
                </div>
            </div>

            {/* Jobs Telemetry Table */}
            <div className="overflow-hidden rounded-card border border-border bg-surface">
                <div className="flex items-center justify-between border-b border-border px-5 py-4">
                    <div className="flex items-center gap-2.5">
                        <Server size={18} className="text-text-muted" aria-hidden="true" />
                        <h4 className="font-bold text-text-primary">{t('super_admin.health.recent_jobs') || 'سجل المهام الأخيرة'}</h4>
                    </div>
                    <button
                        type="button"
                        onClick={fetchJobs}
                        disabled={jobsLoading}
                        className="flex cursor-pointer items-center gap-1 text-xs font-bold text-primary hover:underline disabled:opacity-50"
                    >
                        <Clock size={12} aria-hidden="true" />
                        {jobsLoading ? (t('common.loading') || 'جاري التحديث...') : (t('common.refresh') || 'تحديث')}
                    </button>
                </div>

                <div className="min-w-full overflow-x-auto">
                    <table className="w-full text-start">
                        <thead>
                            <tr className="border-b border-border bg-surface-subtle text-start text-xs text-text-secondary">
                                <th className="px-4 py-3 text-start font-bold">{t('super_admin.health.job_name') || 'اسم المهمة'}</th>
                                <th className="px-4 py-3 text-start font-bold">{t('super_admin.health.job_status') || 'الحالة'}</th>
                                <th className="px-4 py-3 text-start font-bold">{t('super_admin.health.job_duration') || 'المدة'}</th>
                                <th className="px-4 py-3 text-start font-bold">{t('super_admin.health.job_triggered_by') || 'المُشغّل'}</th>
                                <th className="px-4 py-3 text-start font-bold">{t('super_admin.health.job_started_at') || 'وقت البدء'}</th>
                            </tr>
                        </thead>
                        <tbody className="divide-y divide-border">
                            {jobsLoading && jobs.length === 0 ? (
                                <tr>
                                    <td colSpan={5} className="p-8 text-center font-bold text-text-secondary">
                                        {t('super_admin.health.loading_jobs') || 'جاري تحميل المهام...'}
                                    </td>
                                </tr>
                            ) : jobsError ? (
                                <tr>
                                    <td colSpan={5} className="p-8 text-center font-bold text-rose-600 dark:text-rose-400">
                                        <div className="flex flex-col items-center justify-center gap-2">
                                            <span>{jobsError}</span>
                                            <button
                                                type="button"
                                                onClick={fetchJobs}
                                                className="rounded-control bg-rose-100 px-4 py-1.5 text-xs font-bold text-rose-700 transition-colors hover:bg-rose-200 dark:bg-rose-950/40 dark:text-rose-300"
                                            >
                                                {t('common.retry') || 'إعادة المحاولة'}
                                            </button>
                                        </div>
                                    </td>
                                </tr>
                            ) : jobs.length === 0 ? (
                                <tr>
                                    <td colSpan={5} className="p-8 text-center font-bold text-text-secondary">
                                        {t('super_admin.health.no_jobs') || 'لا توجد مهام مسجلة'}
                                    </td>
                                </tr>
                            ) : (
                                jobs.map((job, idx) => {
                                    const badge = getJobStatusBadge(job.status);
                                    const BadgeIcon = badge.icon;
                                    const durationSec = job.duration_seconds !== null && job.duration_seconds !== undefined
                                        ? `${Number(job.duration_seconds).toFixed(2)}s`
                                        : '—';
                                    return (
                                        <tr key={job.id || idx} className="text-sm hover:bg-surface-hover/50">
                                            <td className="px-4 py-3 text-start font-mono font-bold text-text-primary">
                                                {job.job_name || t('super_admin.health.unnamed_job') || 'مهمة بدون اسم'}
                                            </td>
                                            <td className="px-4 py-3 text-start">
                                                <span className={`inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-xs font-bold ${badge.className}`}>
                                                    <BadgeIcon size={12} aria-hidden="true" />
                                                    {badge.label}
                                                </span>
                                            </td>
                                            <td className="px-4 py-3 text-start font-mono tabular-nums text-text-secondary">{durationSec}</td>
                                            <td className="px-4 py-3 text-start text-xs font-medium text-text-secondary">
                                                {job.triggered_by || 'system'}
                                            </td>
                                            <td className="px-4 py-3 text-start text-xs tabular-nums text-text-muted">
                                                {job.started_at ? new Date(job.started_at).toLocaleString(i18n?.language) : '—'}
                                            </td>
                                        </tr>
                                    );
                                })
                            )}
                        </tbody>
                    </table>
                </div>
            </div>
        </div>
    );
}
