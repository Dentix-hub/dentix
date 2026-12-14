import { useState, useEffect, useCallback } from 'react';
import logger from '@/utils/logger';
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
    Cell,
    AreaChart,
    Area,
    LazyChart
} from '@/components/charts/LazyChart';
import {
    TrendingUp,
    AlertTriangle,
    BarChart3 as ChartBarIcon,
    Download,
    Users,
    ShieldCheck
} from 'lucide-react';
import { toast } from '@/shared/ui';
import { buildCsvContent } from '@/shared/utils/csv';

const COLORS = ['#10b981', '#6366f1', '#f59e0b', '#ef4444', '#8b5cf6', '#ec4899'];

export default function FinanceReports() {
    const { t, i18n } = useTranslation();
    const isRtl = i18n.language?.startsWith('ar');
    const [data, setData] = useState(null);
    const [loading, setLoading] = useState(true);

    const fetchReports = useCallback(async () => {
        setLoading(true);
        try {
            const res = await api.get('/api/v1/admin/finance/reports');
            const payload = res?.data?.data || res?.data || {};
            setData(payload);
        } catch (err) {

            logger.error('Failed to fetch finance reports:', err);
            toast.error(t('super_admin.finance.error_fetch') || 'فشل تحميل التقارير المالية');
        } finally {
            setLoading(false);
        }
    }, [t]);

    useEffect(() => {
        fetchReports();
    }, [fetchReports]);

    const handleExport = (type) => {
        if (!data) return;
        
        let exportData = [];
        const filename = `report_${type}_${new Date().toISOString().split('T')[0]}.csv`;
        
        if (type === 'revenue_by_plan') {
            exportData = (data.revenue_by_plan || []).map(p => ({
                [t('super_admin.tenants.plan') || 'Plan']: p.name || 'Unknown',
                [t('super_admin.finance.revenue_col') || 'Revenue']: p.value != null ? p.value : 0
            }));
        } else if (type === 'overdue_clinics') {
            exportData = (data.overdue_clinics || []).map(c => ({
                [t('super_admin.tenants.title') || 'Clinic']: c.name || 'Unknown',
                [t('super_admin.plans.expiry') || 'Expiry']: c.expiry_date || '',
                [t('super_admin.finance.days_overdue') || 'Days Overdue']: c.days_overdue != null ? c.days_overdue : 0
            }));
        } else if (type === 'churn_risks') {
            exportData = (data.churn_risks || []).map(c => ({
                [t('super_admin.tenants.title') || 'Clinic']: c.name || 'Unknown',
                [t('super_admin.finance.last_active_col') || 'Last Active']: c.last_active || '',
                [t('super_admin.tenants.plan') || 'Plan']: c.plan_name || ''
            }));
        }

        if (exportData.length === 0) {
            toast.error(t('common.no_results') || 'لا توجد بيانات للتصدير');
            return;
        }

        const headers = Object.keys(exportData[0]);
        const rows = exportData.map((row) => Object.values(row));
        const csvContent = buildCsvContent(headers, rows);
        
        const blob = new Blob([csvContent], { type: 'text/csv;charset=utf-8;' });
        const url = URL.createObjectURL(blob);
        const link = document.createElement("a");
        link.setAttribute("href", url);
        link.setAttribute("download", filename);
        document.body.appendChild(link);
        link.click();
        document.body.removeChild(link);
        window.URL.revokeObjectURL(url);
        toast.success(t('super_admin.finance.export_success', { type }) || 'تم التصدير بنجاح');
    };

    if (loading) return (
        <div className="flex flex-col items-center justify-center h-64 space-y-3">
            <div className="animate-spin rounded-full h-10 w-10 border-b-2 border-emerald-600"></div>
            <p className="text-slate-500 dark:text-slate-400 font-semibold text-sm">{t('super_admin.finance.loading') || 'جاري التحميل...'}</p>
        </div>
    );

    const monthlyForecast = data?.monthly_forecast != null ? Number(data.monthly_forecast).toLocaleString(isRtl ? 'ar-EG' : 'en-US') : '0';
    const overdueClinics = Array.isArray(data?.overdue_clinics) ? data.overdue_clinics : [];
    const churnRisks = Array.isArray(data?.churn_risks) ? data.churn_risks : [];
    const revenueByPlan = Array.isArray(data?.revenue_by_plan) ? data.revenue_by_plan : [];
    const growthTrends = Array.isArray(data?.growth_trends) ? data.growth_trends : [];

    return (
        <div className="space-y-6 animate-in fade-in slide-in-from-bottom-4 duration-300" dir={isRtl ? 'rtl' : 'ltr'}>
            {/* Header / Stats Summary */}
            <div className="grid grid-cols-1 md:grid-cols-4 gap-4">
                <div className="bg-emerald-50 dark:bg-emerald-950/30 p-6 rounded-card border border-emerald-200 dark:border-emerald-800/60 col-span-1 md:col-span-2 flex flex-col justify-between">
                    <div className="text-start">
                        <p className="text-emerald-700 dark:text-emerald-300 font-bold text-xs mb-1.5">{t('super_admin.finance.monthly_forecast_title')}</p>
                        <div className="flex items-baseline gap-2">
                            <h3 className="text-3xl font-bold text-emerald-950 dark:text-white tabular-nums">{monthlyForecast}</h3>
                            <span className="text-lg font-bold text-emerald-700 dark:text-emerald-300">{t('super_admin.finance.currency')}</span>
                        </div>
                        <div className="mt-4 inline-flex items-center gap-2 text-xs font-semibold bg-emerald-100 dark:bg-emerald-900/50 text-emerald-800 dark:text-emerald-200 px-3 py-1.5 rounded-full">
                            <TrendingUp size={14} />
                            <span>{t('super_admin.finance.mrr_desc')}</span>
                        </div>
                    </div>
                </div>

                <div className="bg-white dark:bg-slate-900 p-6 rounded-card border border-slate-200/80 dark:border-slate-800 flex flex-col justify-between">
                    <div className="flex justify-between items-start gap-3">
                        <div className="text-start">
                            <p className="text-slate-500 dark:text-slate-400 font-semibold text-xs mb-1">{t('super_admin.finance.overdue_clinics')}</p>
                            <h3 className="text-3xl font-bold text-slate-900 dark:text-white tabular-nums">{overdueClinics.length}</h3>
                        </div>
                        <div className="p-2.5 bg-rose-50 dark:bg-rose-950/30 text-rose-600 dark:text-rose-400 rounded-xl shrink-0">
                            <AlertTriangle size={22} />
                        </div>
                    </div>
                    <div className="mt-4 text-xs font-semibold text-rose-600 dark:text-rose-400 text-start">{t('super_admin.finance.collection_alert')}</div>
                </div>

                <div className="bg-white dark:bg-slate-900 p-6 rounded-card border border-slate-200/80 dark:border-slate-800 flex flex-col justify-between">
                    <div className="flex justify-between items-start gap-3">
                        <div className="text-start">
                            <p className="text-slate-500 dark:text-slate-400 font-semibold text-xs mb-1">{t('super_admin.finance.churn_risk_title')}</p>
                            <h3 className="text-3xl font-bold text-slate-900 dark:text-white tabular-nums">{churnRisks.length}</h3>
                        </div>
                        <div className="p-2.5 bg-amber-50 dark:bg-amber-950/30 text-amber-600 dark:text-amber-400 rounded-xl shrink-0">
                            <Users size={22} />
                        </div>
                    </div>
                    <div className="mt-4 text-xs font-semibold text-amber-600 dark:text-amber-400 text-start">{t('super_admin.finance.inactive_clinics')}</div>
                </div>
            </div>

            <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
                {/* Revenue by Plan Chart */}
                <div className="bg-white dark:bg-slate-900 p-6 rounded-card border border-slate-200/80 dark:border-slate-800">
                    <div className="flex justify-between items-center mb-6">
                        <div className="flex items-center gap-3">
                            <ChartBarIcon className="text-emerald-600 dark:text-emerald-400" size={20} aria-hidden="true" />
                            <h3 className="text-lg font-bold text-slate-900 dark:text-white">{t('super_admin.finance.revenue_by_plan')}</h3>
                        </div>
                        <button type="button" onClick={() => handleExport('revenue_by_plan')} className="p-2 hover:bg-slate-100 dark:hover:bg-slate-800 rounded-xl transition-colors cursor-pointer" aria-label="Export Revenue by Plan">
                            <Download size={18} className="text-slate-500 dark:text-slate-400" />
                        </button>
                    </div>
                    
                    <div className="h-80">
                        <LazyChart>
                            <ResponsiveContainer width="100%" height="100%">
                                <BarChart
                                    data={[...revenueByPlan].sort((a, b) => Number(b?.value || 0) - Number(a?.value || 0))}
                                    layout="vertical"
                                    margin={{ top: 8, right: 16, left: 8, bottom: 8 }}
                                >
                                    <CartesianGrid strokeDasharray="3 3" horizontal={false} stroke="#E2E8F0" />
                                    <XAxis
                                        type="number"
                                        axisLine={false}
                                        tickLine={false}
                                        tick={{ fill: '#64748b', fontSize: 12, fontWeight: 600 }}
                                        tickFormatter={(value) => `${value >= 1000 ? `${value / 1000}k` : value}`}
                                    />
                                    <YAxis
                                        type="category"
                                        dataKey="name"
                                        width={96}
                                        axisLine={false}
                                        tickLine={false}
                                        tick={{ fill: '#64748b', fontSize: 12, fontWeight: 600 }}
                                        orientation={isRtl ? 'right' : 'left'}
                                    />
                                    <Tooltip 
                                        cursor={{ fill: 'rgba(16, 185, 129, 0.06)' }}
                                        contentStyle={{borderRadius: '16px', border: 'none', boxShadow: '0 10px 15px -3px rgb(0 0 0 / 0.1)', direction: isRtl ? 'rtl' : 'ltr'}}
                                        formatter={(value) => `${(value != null ? Number(value) : 0).toLocaleString(isRtl ? 'ar-EG' : 'en-US')} ${t('super_admin.finance.currency')}`}
                                    />
                                    <Bar dataKey="value" radius={[0, 6, 6, 0]} barSize={24}>
                                        {[...revenueByPlan].sort((a, b) => Number(b?.value || 0) - Number(a?.value || 0)).map((entry, index) => (
                                            <Cell key={`cell-${index}`} fill={COLORS[index % COLORS.length]} />
                                        ))}
                                    </Bar>
                                </BarChart>
                            </ResponsiveContainer>
                        </LazyChart>
                    </div>

                    <div className="grid grid-cols-2 gap-3 mt-4 text-start">
                        {[...revenueByPlan].sort((a, b) => Number(b?.value || 0) - Number(a?.value || 0)).map((p, i) => (
                            <div key={i} className="flex items-center gap-2 text-sm font-semibold text-slate-600 dark:text-slate-300 tabular-nums">
                                <div className="w-2.5 h-2.5 rounded-full shrink-0" style={{ backgroundColor: COLORS[i % COLORS.length] }}></div>
                                <span>{p.name || 'Plan'}: {(p.value != null ? Number(p.value) : 0).toLocaleString(isRtl ? 'ar-EG' : 'en-US')} {t('super_admin.finance.currency')}</span>
                            </div>
                        ))}
                    </div>
                </div>

                {/* Overdue Clinics List */}
                <div className="bg-white dark:bg-slate-900 p-6 rounded-card border border-slate-200/80 dark:border-slate-800 flex flex-col">
                    <div className="flex justify-between items-center mb-6">
                        <div className="flex items-center gap-3">
                            <AlertTriangle className="text-rose-500" size={20} />
                            <h3 className="text-lg font-bold text-slate-900 dark:text-white">{t('super_admin.finance.overdue_clinics')}</h3>
                        </div>
                        <button type="button" onClick={() => handleExport('overdue_clinics')} className="p-2 hover:bg-slate-100 dark:hover:bg-slate-800 rounded-xl transition-colors cursor-pointer" aria-label="Export Overdue Clinics">
                            <Download size={18} className="text-slate-500 dark:text-slate-400" />
                        </button>
                    </div>

                    <div className="flex-1 space-y-3 overflow-y-auto max-h-[400px] pe-2 custom-scrollbar">
                        {overdueClinics.length > 0 ? overdueClinics.map((clinic, idx) => (
                            <div key={clinic.id || idx} className="flex items-center justify-between p-4 rounded-xl bg-rose-50/50 dark:bg-rose-950/20 border border-rose-200/70 dark:border-rose-900/30 hover:bg-rose-50 dark:hover:bg-rose-950/30 transition-colors gap-3">
                                <div className="flex items-center gap-3 text-start">
                                    <div className="w-11 h-11 rounded-xl bg-rose-500/10 text-rose-600 dark:text-rose-400 flex items-center justify-center font-bold tabular-nums shrink-0">
                                        {clinic.days_overdue != null ? clinic.days_overdue : 0}
                                    </div>
                                    <div>
                                        <div className="font-bold text-slate-800 dark:text-white text-sm">{clinic.name || 'Unknown Clinic'}</div>
                                        <div className="text-xs text-slate-500 dark:text-slate-400 font-semibold">{t('super_admin.tenants.plan')}: {clinic.plan_name || '-'}</div>
                                    </div>
                                </div>
                                <div className="text-end shrink-0 tabular-nums">
                                    <div className="text-sm font-bold text-rose-600 dark:text-rose-400">{t('super_admin.finance.overdue_clinics')} {clinic.days_overdue != null ? clinic.days_overdue : 0} {t('common.days')}</div>
                                    <div className="text-xs text-slate-500 dark:text-slate-400 font-medium">
                                        {t('super_admin.plans.expiry')}: {clinic.expiry_date && !isNaN(new Date(clinic.expiry_date).getTime()) ? new Date(clinic.expiry_date).toLocaleDateString(isRtl ? 'ar-EG' : 'en-US') : '-'}
                                    </div>
                                </div>
                            </div>
                        )) : (
                            <div className="h-full flex flex-col items-center justify-center text-slate-500 dark:text-slate-400 py-12">
                                <ShieldCheck size={40} className="mb-3 opacity-50 text-emerald-500" />
                                <p className="text-sm font-semibold">{t('super_admin.finance.no_overdue') || 'لا توجد عيادات متأخرة في السداد'}</p>
                            </div>
                        )}
                    </div>
                </div>
            </div>

            {/* Churn Risk Section */}
            <div className="bg-white dark:bg-slate-900 p-6 rounded-card border border-slate-200/80 dark:border-slate-800">
                <div className="flex justify-between items-center mb-6">
                    <div className="flex items-center gap-3">
                        <Users className="text-amber-500" size={20} />
                        <h3 className="text-lg font-bold text-slate-900 dark:text-white">{t('super_admin.finance.churn_risk_title')} ({t('super_admin.finance.inactive_clinics')})</h3>
                    </div>
                    <button type="button" onClick={() => handleExport('churn_risks')} className="p-2 hover:bg-slate-100 dark:hover:bg-slate-800 rounded-xl transition-colors cursor-pointer" aria-label="Export Churn Risks">
                        <Download size={18} className="text-slate-500 dark:text-slate-400" />
                    </button>
                </div>

                <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
                    {churnRisks.length > 0 ? churnRisks.map((clinic, idx) => (
                        <div key={clinic.id || idx} className="p-5 rounded-card border border-slate-200/80 dark:border-slate-800 bg-slate-50/50 dark:bg-slate-800/30 hover:border-amber-300 dark:hover:border-amber-800 transition-colors">
                            <div className="flex items-start justify-between mb-3">
                                <div className="p-2.5 bg-white dark:bg-slate-800 rounded-xl border border-slate-200/60 dark:border-slate-700">
                                    <Users size={20} className="text-amber-500" />
                                </div>
                                <div className="px-2.5 py-1 bg-amber-100 dark:bg-amber-900/30 text-amber-700 dark:text-amber-300 text-xs font-bold rounded-full">{t('super_admin.finance.high_risk')}</div>
                            </div>
                            <h4 className="font-bold text-slate-900 dark:text-white mb-1 text-start">{clinic.name || 'Unknown Clinic'}</h4>
                            <p className="text-xs text-slate-500 dark:text-slate-400 font-semibold mb-4 text-start">{clinic.plan_name || '-'}</p>
                            <div className="flex items-center justify-between text-xs pt-3 border-t border-slate-200/60 dark:border-slate-700/60">
                                <span className="text-slate-500 dark:text-slate-400 font-semibold">{t('super_admin.finance.last_active_col', 'آخر نشاط')}:</span>
                                <span className="text-slate-700 dark:text-slate-300 font-bold tabular-nums">
                                    {clinic.last_active && !isNaN(new Date(clinic.last_active).getTime()) ? new Date(clinic.last_active).toLocaleDateString(isRtl ? 'ar-EG' : 'en-US') : (t('common.no_results') || '-')}
                                </span>
                            </div>
                        </div>
                    )) : (

                        <div className="col-span-full h-28 flex flex-col items-center justify-center text-slate-500 dark:text-slate-400">
                            <p className="text-sm font-medium">{t('super_admin.finance.no_churn') || 'لا توجد عيادات معرضة للتوقف'}</p>
                        </div>
                    )}
                </div>
            </div>

            {/* Growth Trends Chart */}
            <div className="bg-white dark:bg-slate-900 p-6 rounded-card border border-slate-200/80 dark:border-slate-800">
                <div className="flex items-center gap-3 text-start">
                    <TrendingUp className="text-indigo-500" size={20} />
                    <h3 className="text-lg font-bold text-slate-900 dark:text-white">{t('super_admin.finance.growth_trends')}</h3>
                </div>

                <div className="h-80 mt-6">
                    <LazyChart>
                        <ResponsiveContainer width="100%" height="100%">
                            <AreaChart data={growthTrends}>
                                <CartesianGrid strokeDasharray="3 3" vertical={false} stroke="#E2E8F0" />
                                <XAxis 
                                    dataKey="month" 
                                    axisLine={false} 
                                    tickLine={false} 
                                    tick={{fill: '#64748b', fontSize: 12, fontWeight: 700}} 
                                    dy={10} 
                                />
                                <YAxis 
                                    axisLine={false} 
                                    tickLine={false} 
                                    tick={{fill: '#64748b', fontSize: 12, fontWeight: 700}} 
                                    formatter={(value) => `${value / 1000}k`}
                                />
                                <Tooltip 
                                    contentStyle={{borderRadius: '16px', border: 'none', boxShadow: '0 10px 15px -3px rgb(0 0 0 / 0.1)', direction: isRtl ? 'rtl' : 'ltr'}}
                                    formatter={(value) => [`${(value != null ? Number(value) : 0).toLocaleString(isRtl ? 'ar-EG' : 'en-US')} ${t('super_admin.finance.currency')}`, t('super_admin.finance.title')] }
                                />
                                <Area 
                                    type="monotone" 
                                    dataKey="revenue" 
                                    stroke="#6366f1" 
                                    strokeWidth={2}
                                    fillOpacity={0.12} 
                                    fill="#6366f1" 
                                />
                            </AreaChart>
                        </ResponsiveContainer>
                    </LazyChart>
                </div>
            </div>
        </div>
    );
}
