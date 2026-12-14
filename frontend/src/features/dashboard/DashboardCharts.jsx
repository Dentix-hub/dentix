import {
    AreaChart, Area, XAxis, YAxis, Tooltip, ResponsiveContainer,
    PieChart, Pie, Cell, Legend,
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
            <AreaChart data={data} margin={{ top: 10, right: 8, left: -18, bottom: 0 }}>
                <XAxis dataKey="name" interval="preserveStartEnd" axisLine={false} tickLine={false} tick={{ fill: '#64748b', fontSize: 11, fontWeight: 500 }} dy={8} minTickGap={18} />
                <YAxis axisLine={false} tickLine={false} tick={{ fill: '#64748b', fontSize: 11, fontWeight: 500 }} width={44} />
                <Tooltip
                    contentStyle={TOOLTIP_CONTENT_STYLE}
                    itemStyle={{ color: 'var(--text-primary)', fontWeight: 600, fontSize: '12px' }}
                    formatter={value => [formatCurrency(value), revenueLabel]}
                    cursor={{ stroke: '#0891B2', strokeWidth: 1.5, strokeDasharray: '4 4' }}
                />
                <Area
                    type="monotone"
                    dataKey="revenue"
                    stroke="#0891B2"
                    strokeWidth={2}
                    fill="#0891B2"
                    fillOpacity={0.08}
                    activeDot={{ r: 4, strokeWidth: 0, fill: '#0891B2' }}
                />
            </AreaChart>
        </ResponsiveContainer>
    );
}

export function StatusChart({ data }) {
    return (
        <ResponsiveContainer width="100%" height="100%">
            <PieChart>
                <Pie data={data} innerRadius="48%" outerRadius="68%" paddingAngle={3} dataKey="value">
                    {data.map(item => <Cell key={item.name} fill={item.fill} />)}
                </Pie>
                <Tooltip contentStyle={TOOLTIP_CONTENT_STYLE} />
                <Legend wrapperStyle={{ fontSize: '12px' }} />
            </PieChart>
        </ResponsiveContainer>
    );
}
