import { memo } from 'react';
import { useTranslation } from 'react-i18next';
import {
    AreaChart,
    Area,
    XAxis,
    YAxis,
    CartesianGrid,
    Tooltip,
    ResponsiveContainer,
    BarChart,
    Bar,
    PieChart,
    Pie,
    Cell,
    LazyChart
} from '@/components/charts/LazyChart';

function formatMonthLabel(monthKey, isRtl) {
    if (!monthKey || typeof monthKey !== 'string') return monthKey || '';
    const parts = monthKey.split('-');
    if (parts.length !== 2) return monthKey;
    const year = parseInt(parts[0], 10);
    const month = parseInt(parts[1], 10);
    if (isNaN(year) || isNaN(month)) return monthKey;

    const date = new Date(year, month - 1, 1);
    return date.toLocaleDateString(isRtl ? 'ar-EG' : 'en-US', { month: 'short', year: '2-digit' });
}

const AdminCharts = memo(function AdminCharts({ stats }) {
    const { t, i18n } = useTranslation();
    const isRtl = i18n?.language?.startsWith('ar');

    // Process Revenue Data with formatted labels
    const revenueData = Object.entries(stats?.monthly_revenue || {})
        .map(([name, value]) => ({ 
            name, 
            label: formatMonthLabel(name, isRtl),
            value: value != null ? Number(value) : 0 
        }))
        .sort((a, b) => a.name.localeCompare(b.name));

    // Process Growth Data with formatted labels
    const growthData = Object.entries(stats?.clinic_growth || {})
        .map(([name, count]) => ({ 
            name, 
            label: formatMonthLabel(name, isRtl),
            count: count != null ? Number(count) : 0 
        }))
        .sort((a, b) => a.name.localeCompare(b.name));

    // Process Plan Data
    const planData = Object.entries(stats?.plan_distribution || {})
        .map(([name, value]) => ({ 
            name, 
            value: value != null ? Number(value) : 0 
        }));

    const COLORS = ['#6366f1', '#14b8a6', '#f59e0b', '#ef4444', '#8b5cf6', '#ec4899'];

    return (
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-2" dir={isRtl ? 'rtl' : 'ltr'}>
            {/* Revenue Trend */}
            <div className="rounded-card border border-border bg-surface p-5 sm:p-6">
                <h3 className="mb-5 text-lg font-bold text-text-primary">{t('super_admin.charts.revenue_title') || 'إيرادات الاشتراكات (آخر 12 شهر)'}</h3>
                <div className="h-[300px] w-full">
                    <LazyChart>
                        <ResponsiveContainer width="100%" height="100%">
                            <AreaChart data={revenueData} layout="horizontal">
                                <CartesianGrid strokeDasharray="3 3" vertical={false} stroke="#94a3b820" />
                                <XAxis 
                                    dataKey="label" 
                                    axisLine={false} 
                                    tickLine={false} 
                                    tick={{ fill: '#94a3b8', fontSize: 11, fontWeight: 600 }}
                                    orientation="bottom"
                                    reversed={isRtl}
                                />
                                <YAxis 
                                    axisLine={false} 
                                    tickLine={false} 
                                    tick={{ fill: '#94a3b8', fontSize: 11, fontWeight: 600 }}
                                    orientation={isRtl ? 'right' : 'left'}
                                    tickFormatter={(value) => `${value >= 1000 ? `${value / 1000}k` : value}`}
                                />
                                <Tooltip 
                                    contentStyle={{ 
                                        borderRadius: '12px', 
                                        border: '1px solid rgba(148, 163, 184, 0.2)', 
                                        backgroundColor: '#0f172a',
                                        color: '#f8fafc',
                                        textAlign: isRtl ? 'right' : 'left'
                                    }}
                                    formatter={(value) => [`${Number(value).toLocaleString(isRtl ? 'ar-EG' : 'en-US')} ${t('super_admin.finance.currency') || 'ج.م'}`, t('super_admin.finance.title') || 'الإيرادات'] }
                                />
                                <Area 
                                    type="monotone" 
                                    dataKey="value" 
                                    stroke="#0ea5e9" 
                                    strokeWidth={2.5}
                                    fillOpacity={0.12} 
                                    fill="#0ea5e9" 
                                />
                            </AreaChart>
                        </ResponsiveContainer>
                    </LazyChart>
                </div>
            </div>

            {/* Clinic Growth */}
            <div className="rounded-card border border-border bg-surface p-5 sm:p-6">
                <h3 className="mb-5 text-lg font-bold text-text-primary">{t('super_admin.charts.growth_title') || 'نمو العيادات (آخر 12 شهر)'}</h3>
                <div className="h-[300px] w-full">
                    <LazyChart>
                        <ResponsiveContainer width="100%" height="100%">
                            <BarChart data={growthData}>
                                <CartesianGrid strokeDasharray="3 3" vertical={false} stroke="#94a3b820" />
                                <XAxis 
                                    dataKey="label" 
                                    axisLine={false} 
                                    tickLine={false} 
                                    tick={{ fill: '#94a3b8', fontSize: 11, fontWeight: 600 }}
                                    reversed={isRtl}
                                />
                                <YAxis 
                                    axisLine={false} 
                                    tickLine={false} 
                                    tick={{ fill: '#94a3b8', fontSize: 11, fontWeight: 600 }}
                                    orientation={isRtl ? 'right' : 'left'}
                                    allowDecimals={false}
                                />
                                <Tooltip 
                                    cursor={{ fill: 'rgba(20, 184, 166, 0.05)' }}
                                    contentStyle={{ 
                                        borderRadius: '12px', 
                                        border: '1px solid rgba(148, 163, 184, 0.2)', 
                                        backgroundColor: '#0f172a',
                                        color: '#f8fafc',
                                        textAlign: isRtl ? 'right' : 'left'
                                    }}
                                    formatter={(value) => [`${value} ${t('super_admin.tenants.title') || 'عيادة'}`, t('super_admin.charts.growth_title') || 'النمو'] }
                                />
                                <Bar 
                                    dataKey="count" 
                                    fill="#14b8a6" 
                                    radius={[6, 6, 0, 0]} 
                                    barSize={32}
                                />
                            </BarChart>
                        </ResponsiveContainer>
                    </LazyChart>
                </div>
            </div>

            {/* Plan Distribution */}
            <div className="rounded-card border border-border bg-surface p-5 sm:p-6 lg:col-span-2">
                <h3 className="mb-5 text-lg font-bold text-text-primary">{t('super_admin.charts.distribution_title') || 'توزيع الخطط'}</h3>
                <div className="flex min-h-[300px] w-full flex-col items-center justify-around gap-8 md:flex-row">
                    <div className="h-[280px] w-full max-w-md">
                        <LazyChart>
                            <ResponsiveContainer width="100%" height="100%">
                                <PieChart>
                                    <Pie
                                        data={planData}
                                        cx="50%"
                                        cy="50%"
                                        innerRadius={65}
                                        outerRadius={105}
                                        paddingAngle={5}
                                        dataKey="value"
                                    >
                                        {planData.map((entry, index) => (
                                            <Cell key={`cell-${index}`} fill={COLORS[index % COLORS.length]} />
                                        ))}
                                    </Pie>
                                    <Tooltip 
                                        contentStyle={{ 
                                            borderRadius: '12px', 
                                            border: '1px solid rgba(148, 163, 184, 0.2)', 
                                            backgroundColor: '#0f172a',
                                            color: '#f8fafc',
                                            textAlign: isRtl ? 'right' : 'left'
                                        }}
                                        formatter={(value) => [`${value} ${t('super_admin.tenants.title') || 'عيادة'}`, t('super_admin.tenants.plan') || 'الخطة'] }
                                    />
                                </PieChart>
                            </ResponsiveContainer>
                        </LazyChart>
                    </div>
                    
                    {/* Custom Non-Duplicated Legend Cards */}
                    <div className="grid w-full max-w-md grid-cols-1 gap-3 sm:grid-cols-2">
                        {planData.length > 0 ? planData.map((plan, idx) => (
                            <div key={idx} className="flex items-center justify-between gap-3 rounded-control border border-border bg-surface-subtle/50 p-4">
                                <div className="flex items-center gap-2.5">
                                    <span className="h-3 w-3 shrink-0 rounded-full" style={{ backgroundColor: COLORS[idx % COLORS.length] }} />
                                    <span className="max-w-[120px] truncate text-xs font-bold text-text-secondary">{plan.name}</span>
                                </div>
                                <span className="text-base font-bold tabular-nums text-text-primary">{plan.value}</span>
                            </div>
                        )) : (
                            <div className="col-span-full py-6 text-center text-sm italic text-text-muted">
                                {t('common.no_results') || 'لا توجد بيانات متاحة'}
                            </div>
                        )}
                    </div>
                </div>
            </div>
        </div>
    );
});

export default AdminCharts;
