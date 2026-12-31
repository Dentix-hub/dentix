import {
    AreaChart, Area, BarChart, Bar, Cell, XAxis, YAxis, Tooltip, ResponsiveContainer,
} from 'recharts';

const TOOLTIP_CONTENT_STYLE = {
    backgroundColor: 'var(--surface-elevated)',
    color: 'var(--text-primary)',
    borderRadius: '10px',
    border: '1px solid var(--border)',
    boxShadow: '0 4px 12px rgba(15, 23, 42, 0.08)',
    padding: '8px 12px',
    fontSize: '12px',
    fontVariantNumeric: 'tabular-nums',
};

// Load the complete chart together: Recharts inspects its direct children's
// component types, which React.lazy wrappers around Area/Pie/axes conceal.
export function RevenueChart({ data, formatCurrency, revenueLabel }) {
    return (
        <ResponsiveContainer width="100%" height="100%">
            <AreaChart data={data} margin={{ top: 10, right: 8, left: 2, bottom: 0 }}>
                <XAxis dataKey="name" interval="preserveStartEnd" axisLine={false} tickLine={false} tick={{ fill: 'var(--text-secondary)', fontSize: 12, fontWeight: 500 }} dy={8} minTickGap={18} />
                <YAxis axisLine={false} tickLine={false} tick={{ fill: 'var(--text-secondary)', fontSize: 12, fontWeight: 500 }} width={54} />
                <Tooltip
                    contentStyle={TOOLTIP_CONTENT_STYLE}
                    itemStyle={{ color: 'var(--text-primary)', fontWeight: 600, fontSize: '12px' }}
                    formatter={value => [formatCurrency(value), revenueLabel]}
                    cursor={{ stroke: 'var(--primary-text)', strokeWidth: 1.5, strokeDasharray: '4 4' }}
                />
                <Area
                    type="linear"
                    dot={{ r: 3, fill: 'var(--surface)', strokeWidth: 2 }}
                    dataKey="revenue"
                    stroke="var(--primary-text)"
                    strokeWidth={2}
                    fill="var(--primary-text)"
                    fillOpacity={0.08}
                    activeDot={{ r: 4, strokeWidth: 0, fill: 'var(--primary-text)' }}
                />
            </AreaChart>
        </ResponsiveContainer>
    );
}

export function StatusChart({ data = [] }) {
    const sortedData = [...data].sort((a, b) => Number(b?.value || 0) - Number(a?.value || 0));
    return (
        <ResponsiveContainer width="100%" height="100%">
            <BarChart data={sortedData} layout="vertical" margin={{ top: 4, right: 16, left: 4, bottom: 4 }}>
                <XAxis
                    type="number"
                    allowDecimals={false}
                    axisLine={false}
                    tickLine={false}
                    tick={{ fill: 'var(--text-secondary)', fontSize: 12, fontWeight: 500 }}
                />
                <YAxis
                    type="category"
                    dataKey="name"
                    width={92}
                    axisLine={false}
                    tickLine={false}
                    tick={{ fill: 'var(--text-secondary)', fontSize: 12, fontWeight: 600 }}
                />
                <Tooltip contentStyle={TOOLTIP_CONTENT_STYLE} />
                <Bar dataKey="value" radius={[0, 6, 6, 0]} barSize={22}>
                    {sortedData.map((item) => <Cell key={item.name} fill={item.fill} />)}
                </Bar>
            </BarChart>
        </ResponsiveContainer>
    );
}
