import { useState, useEffect } from 'react';
import logger from '@/utils/logger';
import {
    Cpu,
    Activity,
    DollarSign,
    Users,
    ShieldCheck,
    BarChart3,
    Clock,
    AlertCircle,
    Terminal,
} from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { api } from '@/api';
import {
    XAxis,
    YAxis,
    CartesianGrid,
    Tooltip,
    ResponsiveContainer,
    BarChart,
    Bar,
    AreaChart,
    Area,
    LazyChart
} from '@/components/charts/LazyChart';

export default function AIAdminDashboard() {
    const { t, i18n } = useTranslation();
    const isRtl = i18n.language?.startsWith('ar');
    const [stats, setStats] = useState(null);
    const [logs, setLogs] = useState([]);
    const [loading, setLoading] = useState(true);
    const [period, setPeriod] = useState('month');

    useEffect(() => {
        const fetchData = async () => {
            setLoading(true);
            try {
                const [statsRes, logsRes] = await Promise.all([
                    api.get(`/api/v1/ai/admin/stats?period=${period}`),
                    api.get(`/api/v1/ai/admin/logs?limit=10`)
                ]);
                setStats(statsRes.data?.data || statsRes.data);
                const logsData = logsRes.data?.data || logsRes.data;
                setLogs(Array.isArray(logsData) ? logsData : []);
            } catch (error) {
                logger.error("AI Analytics error:", error);
            } finally {
                setLoading(false);
            }
        };
        fetchData();
    }, [period]);

    if (loading && !stats) return <LoadingPulse />;

    const successRateFormatted = stats?.success_rate !== null && stats?.success_rate !== undefined
        ? `${stats.success_rate}%`
        : '—';

    const costFormatted = stats?.estimated_cost !== null && stats?.estimated_cost !== undefined
        ? `$${Number(stats.estimated_cost).toFixed(4)}`
        : '$0.0000';

    return (
        <div className="space-y-6" dir={isRtl ? 'rtl' : 'ltr'}>
            {/* Clean Flat Header */}
            <div className="flex flex-col items-start justify-between gap-4 border-b border-border pb-5 md:flex-row md:items-center">
                <div className="min-w-0 text-start">
                    <h1 className="flex items-center gap-2.5 text-2xl font-bold text-text-primary">
                        <Cpu className="shrink-0 text-primary" size={24} aria-hidden="true" />
                        <span>{t('super_admin.ai.title') || 'تحليلات واستهلاك الذكاء الاصطناعي'}</span>
                    </h1>
                    <p className="mt-1 max-w-xl text-sm font-medium text-text-secondary">
                        {t('super_admin.ai.subtitle') || 'مراقبة دقيقة للأداء والتكاليف ومعدلات النجاح لخدمات الذكاء الاصطناعي'}
                    </p>
                </div>

                <div className="flex shrink-0 rounded-control border border-border bg-surface-subtle p-1">
                    {[
                        { id: 'today', label: t('super_admin.ai.periods.today') || 'اليوم' },
                        { id: 'week', label: t('super_admin.ai.periods.week') || 'الأسبوع' },
                        { id: 'month', label: t('super_admin.ai.periods.month') || 'الشهر' }
                    ].map((p) => (
                        <button
                            key={p.id}
                            type="button"
                            onClick={() => setPeriod(p.id)}
                            className={`cursor-pointer rounded-control px-4 py-1.5 text-sm font-bold transition-colors ${
                                period === p.id ? 'border border-border bg-surface text-primary' : 'text-text-secondary hover:text-text-primary'
                            }`}
                        >
                            {p.label}
                        </button>
                    ))}
                </div>
            </div>

            {/* Flat Top Metrics Strip */}
            <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
                <div className="rounded-card border border-border bg-surface p-5">
                    <div className="mb-2 flex items-center justify-between text-text-secondary">
                        <span className="text-xs font-bold">
                            {t('super_admin.ai.stats.total_requests') || 'إجمالي الطلبات'}
                        </span>
                        <Activity size={18} className="text-text-muted" aria-hidden="true" />
                    </div>
                    <h3 className="text-2xl font-bold tabular-nums text-text-primary sm:text-3xl">{stats?.total_requests ?? 0}</h3>
                </div>

                <div className="rounded-card border border-border bg-surface p-5">
                    <div className="mb-2 flex items-center justify-between text-text-secondary">
                        <span className="text-xs font-bold">
                            {t('super_admin.ai.stats.success_rate') || 'نسبة النجاح'}
                        </span>
                        <ShieldCheck size={18} className="text-emerald-600 dark:text-emerald-400" aria-hidden="true" />
                    </div>
                    <h3 className="text-2xl font-bold tabular-nums text-text-primary sm:text-3xl">{successRateFormatted}</h3>
                </div>

                <div className="rounded-card border border-border bg-surface p-5">
                    <div className="mb-2 flex items-center justify-between text-text-secondary">
                        <span className="text-xs font-bold">
                            {t('super_admin.ai.stats.estimated_cost') || 'التكلفة المقدرة'}
                        </span>
                        <DollarSign size={18} className="text-amber-600 dark:text-amber-400" aria-hidden="true" />
                    </div>
                    <h3 className="text-2xl font-bold tabular-nums text-text-primary sm:text-3xl">{costFormatted}</h3>
                </div>
            </div>

            {/* Charts Section */}
            <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
                {/* Tool Usage Chart */}
                <div className="rounded-card border border-border bg-surface p-5 sm:p-6">
                    <div className="mb-6 flex items-center justify-between">
                        <div className="text-start">
                            <h3 className="text-lg font-bold text-text-primary">{t('super_admin.ai.charts.tool_usage') || 'استخدام الأدوات'}</h3>
                            <p className="mt-1 text-sm font-medium text-text-secondary">{t('super_admin.ai.charts.most_used') || 'أكثر الأدوات طلباً في الفترة المحددة'}</p>
                        </div>
                        <BarChart3 className="shrink-0 text-primary" size={20} aria-hidden="true" />
                    </div>
                    
                    <div className="h-80 w-full" dir="ltr">
                        <LazyChart>
                            <ResponsiveContainer width="100%" height="100%">
                                <BarChart data={stats?.tool_usage || []}>
                                    <CartesianGrid strokeDasharray="3 3" vertical={false} stroke="currentColor" className="text-border" opacity={0.6} />
                                    <XAxis dataKey="name" axisLine={false} tickLine={false} tick={{fill: '#94A3B8', fontSize: 11, fontWeight: 600}} />
                                    <YAxis axisLine={false} tickLine={false} tick={{fill: '#94A3B8', fontSize: 11, fontWeight: 600}} />
                                    <Tooltip 
                                        cursor={{fill: 'rgba(14, 165, 233, 0.06)'}}
                                        contentStyle={{
                                            borderRadius: '12px', 
                                            border: '1px solid rgba(148, 163, 184, 0.2)', 
                                            backgroundColor: '#0f172a',
                                            color: '#f8fafc'
                                        }}
                                        itemStyle={{ fontWeight: 700, color: '#f8fafc' }}
                                    />
                                    <Bar dataKey="value" fill="#0ea5e9" radius={[6, 6, 0, 0]} barSize={36} />
                                </BarChart>
                            </ResponsiveContainer>
                        </LazyChart>
                    </div>
                </div>

                {/* Trend Chart */}
                <div className="rounded-card border border-border bg-surface p-5 sm:p-6">
                    <div className="mb-6 flex items-center justify-between">
                        <div className="text-start">
                            <h3 className="text-lg font-bold text-text-primary">{t('super_admin.ai.charts.usage_trends') || 'اتجاهات الاستخدام'}</h3>
                            <p className="mt-1 text-sm font-medium text-text-secondary">{t('super_admin.ai.charts.daily_activity') || 'النشاط اليومي حسب الفترة'}</p>
                        </div>
                        <Activity className="shrink-0 text-emerald-600 dark:text-emerald-400" size={20} aria-hidden="true" />
                    </div>
                    
                    <div className="h-80 w-full" dir="ltr">
                        <LazyChart>
                            <ResponsiveContainer width="100%" height="100%">
                                <AreaChart data={stats?.usage_trends || []}>
                                    <CartesianGrid strokeDasharray="3 3" vertical={false} stroke="currentColor" className="text-border" opacity={0.6} />
                                    <XAxis 
                                        dataKey="date" 
                                        axisLine={false} 
                                        tickLine={false} 
                                        tick={{fill: '#94A3B8', fontSize: 11, fontWeight: 600}}
                                        tickFormatter={(val) => {
                                            try {
                                                return new Date(val).toLocaleDateString(i18n?.language || 'en', {day: 'numeric', month: 'short'});
                                            } catch {
                                                return val;
                                            }
                                        }}
                                    />
                                    <YAxis axisLine={false} tickLine={false} tick={{fill: '#94A3B8', fontSize: 11, fontWeight: 600}} />
                                    <Tooltip 
                                        contentStyle={{
                                            borderRadius: '12px', 
                                            border: '1px solid rgba(148, 163, 184, 0.2)', 
                                            backgroundColor: '#0f172a',
                                            color: '#f8fafc'
                                        }}
                                        itemStyle={{ fontWeight: 700, color: '#f8fafc' }}
                                    />
                                    <Area type="monotone" dataKey="count" stroke="#10b981" strokeWidth={2.5} fillOpacity={0.12} fill="#10b981" />
                                </AreaChart>
                            </ResponsiveContainer>
                        </LazyChart>
                    </div>
                </div>
            </div>

            {/* Bottom Grid: Top Users & Recent Logs */}
            <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
                {/* Top Engaged Users */}
                <div className="flex flex-col rounded-card border border-border bg-surface p-5 sm:p-6 lg:col-span-1">
                    <div className="mb-4 flex items-center gap-2.5 border-b border-border pb-3">
                        <Users className="text-emerald-600 dark:text-emerald-400" size={20} aria-hidden="true" />
                        <h3 className="text-lg font-bold text-text-primary">{t('super_admin.ai.users.top_engaged') || 'أكثر المستخدمين تفاعلاً'}</h3>
                    </div>
                    
                    <div className="divide-y divide-border">
                        {stats?.top_users?.length > 0 ? stats.top_users.map((u, i) => (
                            <div key={i} className="flex items-center justify-between py-3">
                                <div className="flex items-center gap-3 text-start">
                                    <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-control bg-emerald-500/10 text-sm font-bold text-emerald-600 dark:text-emerald-400">
                                        {u.name ? u.name.charAt(0).toUpperCase() : '?'}
                                    </div>
                                    <div className="text-sm font-bold text-text-primary">{u.name || t('common.unknown', 'Unknown')}</div>
                                </div>
                                <div className="text-base font-bold tabular-nums text-primary">{u.count}</div>
                            </div>
                        )) : (
                            <div className="p-8 text-center text-sm font-medium text-text-muted">
                                {t('super_admin.ai.users.no_users') || 'لا يوجد نشاط مستخدمين مسجل'}
                            </div>
                        )}
                    </div>
                </div>

                {/* Recent Activity Log */}
                <div className="overflow-hidden rounded-card border border-border bg-surface p-5 sm:p-6 lg:col-span-2">
                    <div className="mb-4 flex items-center gap-2.5 border-b border-border pb-3">
                        <Terminal className="text-primary" size={20} aria-hidden="true" />
                        <h3 className="text-lg font-bold text-text-primary">{t('super_admin.ai.logs.title') || 'سجل العمليات الأخير'}</h3>
                    </div>

                    <div className="min-w-full overflow-x-auto">
                        <table className="w-full text-start tabular-nums">
                            <thead>
                                <tr className="border-b border-border text-start text-xs font-bold text-text-secondary">
                                    <th className="pb-3 pe-4 text-start">{t('super_admin.ai.logs.user') || 'المستخدم'}</th>
                                    <th className="pb-3 text-start">{t('super_admin.ai.logs.tool') || 'الأداة'}</th>
                                    <th className="pb-3 text-start">{t('super_admin.ai.logs.status') || 'الحالة'}</th>
                                    <th className="pb-3 text-start">{t('super_admin.ai.logs.time') || 'الوقت'}</th>
                                </tr>
                            </thead>
                            <tbody className="divide-y divide-border">
                                {logs.length === 0 ? (
                                    <tr>
                                        <td colSpan={4} className="p-8 text-center text-sm font-medium text-text-muted">
                                            {t('super_admin.ai.logs.no_logs') || 'لا توجد سجلات ذكاء اصطناعي حديثة'}
                                        </td>
                                    </tr>
                                ) : (
                                    logs.map((log, idx) => (
                                        <tr key={log.id || idx} className="transition-colors hover:bg-surface-hover/50">
                                            <td className="py-3.5 pe-4 text-start">
                                                <div className="text-sm font-bold text-text-primary">{log.username || t('super_admin.users.system', 'System')}</div>
                                                <div className="text-xs font-medium text-text-muted">
                                                    {log.tenant_id ? t('super_admin.tenant_detail.clinic_number', { id: log.tenant_id, defaultValue: `#${log.tenant_id}` }) : t('super_admin.audit.system_global', 'Global')}
                                                </div>
                                            </td>
                                            <td className="py-3.5 text-start">
                                                <span className="rounded-control bg-primary/10 px-2.5 py-1 text-xs font-bold text-primary">
                                                    {log.tool || log.response_tool || '—'}
                                                </span>
                                            </td>
                                            <td className="py-3.5 text-start">
                                                {(log.status === 'SUCCESS' || log.success) ? (
                                                    <div className="flex items-center gap-1.5 text-xs font-bold text-emerald-600 dark:text-emerald-400">
                                                        <ShieldCheck size={15} aria-hidden="true" />
                                                        <span>{t('super_admin.ai.logs.success') || 'ناجح'}</span>
                                                    </div>
                                                ) : (
                                                    <div className="flex items-center gap-1.5 text-xs font-bold text-rose-600 dark:text-rose-400">
                                                        <AlertCircle size={15} aria-hidden="true" />
                                                        <span>{t('super_admin.ai.logs.failed') || 'فاشل'}</span>
                                                    </div>
                                                )}
                                            </td>
                                            <td className="py-3.5 text-start">
                                                <div className="flex items-center gap-1.5 text-xs font-medium tabular-nums text-text-secondary">
                                                    <Clock size={14} aria-hidden="true" />
                                                    <span>{log.created_at ? new Date(log.created_at).toLocaleTimeString(i18n?.language) : '—'}</span>
                                                </div>
                                            </td>
                                        </tr>
                                    ))
                                )}
                            </tbody>
                        </table>
                    </div>
                </div>
            </div>
        </div>
    );
}

function LoadingPulse() {
    return (
        <div className="space-y-6 animate-pulse">
            <div className="h-24 rounded-card border border-border bg-surface" />
            <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
                {[1, 2, 3].map(i => <div key={i} className="h-28 rounded-card border border-border bg-surface" />)}
            </div>
            <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
                <div className="h-80 rounded-card border border-border bg-surface" />
                <div className="h-80 rounded-card border border-border bg-surface" />
            </div>
        </div>
    );
}
