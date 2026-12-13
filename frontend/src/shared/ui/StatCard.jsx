import { isValidElement } from 'react';

const TONE_MAP = {
    emerald: 'text-emerald-600 dark:text-emerald-400',
    success: 'text-emerald-600 dark:text-emerald-400',
    amber: 'text-amber-600 dark:text-amber-400',
    warning: 'text-amber-600 dark:text-amber-400',
    red: 'text-red-600 dark:text-red-400',
    rose: 'text-red-600 dark:text-red-400',
    danger: 'text-red-600 dark:text-red-400',
    neutral: 'text-text-muted',
};

const StatCard = ({ icon: Icon, title, value, subtext, label, color = 'neutral', onClick }) => {
    const iconTone = TONE_MAP[color] || TONE_MAP.neutral;

    return (
        <div
            onClick={(e) => {
                if (onClick) {
                    onClick(e);
                }
            }}
            className={`bg-surface p-5 rounded-card border border-border transition-colors duration-fast ${
                onClick ? 'cursor-pointer hover:border-border-strong' : ''
            }`}
        >
            <div className="flex items-start justify-between gap-3">
                <div className="min-w-0">
                    <h3 className="text-text-secondary text-sm font-semibold mb-1">{title || label}</h3>
                    <p className="text-2xl font-bold text-text-primary tabular-nums tracking-tight mb-1">{value}</p>
                    {subtext && <p className="text-xs font-medium text-text-muted">{subtext}</p>}
                </div>
                {Icon && (
                    <span className={`shrink-0 ${iconTone}`}>
                        {isValidElement(Icon) ? Icon : <Icon size={18} strokeWidth={1.75} aria-hidden="true" />}
                    </span>
                )}
            </div>
        </div>
    );
};

export default StatCard;
