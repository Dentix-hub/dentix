import PropTypes from 'prop-types';

const UPPER_ARCH = ['18', '17', '16', '15', '14', '13', '12', '11', '21', '22', '23', '24', '25', '26', '27', '28'];
const LOWER_ARCH = ['48', '47', '46', '45', '44', '43', '42', '41', '31', '32', '33', '34', '35', '36', '37', '38'];

/**
 * Minimal client-side SVG tooth chart driven strictly by `{ tooth_key, procedure_name }`.
 * Zero clinical images, zero PHI, zero server-rendered markup.
 */
export default function MinimalToothChartSvg({ items = [], label = 'Dental Arch Overview' }) {
    const byTooth = new Map();
    for (const item of items) {
        if (!item?.tooth_key) continue;
        const key = String(item.tooth_key);
        const list = byTooth.get(key) || [];
        if (item.procedure_name) list.push(item.procedure_name);
        byTooth.set(key, list);
    }

    const renderArch = (arch, y) =>
        arch.map((toothKey, idx) => {
            const x = 20 + idx * 38;
            const procedures = byTooth.get(toothKey);
            const active = Boolean(procedures && procedures.length > 0);
            const tooltip = active ? `${toothKey}: ${procedures.join(', ')}` : toothKey;
            return (
                <g key={toothKey} data-testid={`share-tooth-${toothKey}`} data-active={active ? 'true' : 'false'}>
                    <title>{tooltip}</title>
                    <rect
                        x={x}
                        y={y}
                        width={30}
                        height={34}
                        rx={8}
                        fill={active ? '#0369a1' : '#f1f5f9'}
                        stroke={active ? '#0c4a6e' : '#cbd5e1'}
                        strokeWidth={1.5}
                    />
                    <text
                        x={x + 15}
                        y={y + 21}
                        textAnchor="middle"
                        fontSize={11}
                        fontWeight={active ? 700 : 500}
                        fill={active ? '#ffffff' : '#334155'}
                    >
                        {toothKey}
                    </text>
                </g>
            );
        });

    return (
        <div className="overflow-x-auto rounded-card border border-border bg-surface p-3" dir="ltr">
            <svg
                viewBox="0 0 648 112"
                role="img"
                aria-label={label}
                data-testid="minimal-tooth-chart-svg"
                className="mx-auto h-auto w-full max-w-2xl"
            >
                {renderArch(UPPER_ARCH, 14)}
                <line x1={16} y1={56} x2={632} y2={56} stroke="#cbd5e1" strokeDasharray="4 4" strokeWidth={1} />
                {renderArch(LOWER_ARCH, 64)}
            </svg>
        </div>
    );
}

MinimalToothChartSvg.propTypes = {
    items: PropTypes.arrayOf(
        PropTypes.shape({
            tooth_key: PropTypes.string,
            procedure_name: PropTypes.string,
        })
    ),
    label: PropTypes.string,
};
