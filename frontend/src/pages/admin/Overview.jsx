import { useEffect, useState, useCallback } from 'react';
import logger from '@/utils/logger';
import { api } from '@/api';
import DashboardStats from '@/features/admin/SuperAdmin/DashboardStats';
import SystemHealth from '@/features/admin/SuperAdmin/SystemHealth';
import ActivityFeed from '@/features/admin/SuperAdmin/ActivityFeed';
import AdminCharts from '@/features/admin/SuperAdmin/AdminCharts';
import { ShieldCheck, AlertCircle, RefreshCw } from 'lucide-react';
import { SkeletonStatCard } from '@/shared/ui/Skeleton';
import { useTranslation } from 'react-i18next';

export default function Overview() {
    const { t } = useTranslation();
    const [stats, setStats] = useState(null);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState(null);

    const fetchStats = useCallback(async () => {
        setLoading(true);
        setError(null);
        try {
            const res = await api.get('/api/v1/admin/stats');
            setStats(res.data?.data || res.data);
        } catch (err) {
            logger.error('Failed to fetch admin stats', err);
            setError(err);
            setStats(null);
        } finally {
            setLoading(false);
        }
    }, []);

    useEffect(() => {
        fetchStats();
    }, [fetchStats]);

    if (loading) {
        return (
            <div className="space-y-6 animate-pulse">
                <div className="flex items-center gap-4 border-b border-border pb-4">
                    <SkeletonStatCard />
                </div>
                <div className="grid grid-cols-1 gap-4 md:grid-cols-4">
                    <SkeletonStatCard />
                    <SkeletonStatCard />
                    <SkeletonStatCard />
                    <SkeletonStatCard />
                </div>
                <div className="grid grid-cols-1 gap-6 md:grid-cols-2">
                    <div className="h-80 rounded-card border border-border bg-surface p-6" />
                    <div className="h-80 rounded-card border border-border bg-surface p-6" />
                </div>
            </div>
        );
    }

    return (
        <div className="space-y-6 pb-12">
            {/* Clean Flat Header */}
            <div className="flex items-start gap-3 border-b border-border pb-4">
                <ShieldCheck size={24} className="mt-0.5 shrink-0 text-primary" aria-hidden="true" />
                <div className="min-w-0">
                    <h1 className="text-2xl font-bold text-text-primary">
                        {t('super_admin.overview.title', 'مركز القيادة')}
                    </h1>
                    <p className="mt-1 text-sm font-medium text-text-secondary">
                        {t('super_admin.overview.subtitle', 'إدارة وتحليلات النظام المركزية')}
                    </p>
                </div>
            </div>

            {/* Error Banner when stats request fails */}
            {error && (
                <div className="flex flex-wrap items-center justify-between gap-3 rounded-card border border-rose-200 bg-rose-50/70 p-4 dark:border-rose-900/50 dark:bg-rose-950/20">
                    <div className="flex items-center gap-3 text-rose-700 dark:text-rose-300">
                        <AlertCircle size={20} aria-hidden="true" />
                        <span className="text-sm font-medium">
                            {t('super_admin.overview.stats_error', 'تعذر تحميل إحصائيات مركز القيادة')}
                        </span>
                    </div>
                    <button
                        type="button"
                        onClick={fetchStats}
                        className="flex cursor-pointer items-center gap-1.5 rounded-control bg-rose-600 px-4 py-1.5 text-sm font-bold text-white transition-colors hover:bg-rose-700"
                    >
                        <RefreshCw size={14} aria-hidden="true" />
                        {t('common.retry', 'إعادة المحاولة')}
                    </button>
                </div>
            )}

            {/* 1. Main Stats KPIs (4 metrics) */}
            {stats && <DashboardStats stats={stats} />}
            
            {/* 2. Primary Analytics & Activity Grid */}
            <div className="grid grid-cols-1 xl:grid-cols-3 gap-8">
                {/* Visualizations & Analytics */}
                <div className="xl:col-span-2 space-y-8">
                    {stats && <AdminCharts stats={stats} />}
                </div>

                {/* Activity Feed */}
                <div className="xl:col-span-1 space-y-8">
                    {stats && <ActivityFeed activities={stats.activity_feed} />}
                </div>
            </div>

            {/* 3. System Health & Infrastructure Monitoring */}
            <div>
                <SystemHealth />
            </div>
        </div>
    );
}
