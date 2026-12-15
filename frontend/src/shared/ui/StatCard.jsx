import { isValidElement } from 'react';

const TONE_MAP = {
    primary: 'bg-primary-50 border-primary-200/70 text-primary-700 dark:bg-primary-950/50 dark:border-primary-800/60 dark:text-primary-300',
    emerald: 'bg-emerald-50 border-emerald-200/70 text-emerald-700 dark:bg-emerald-950/50 dark:border-emerald-800/60 dark:text-emerald-300',
    success: 'bg-emerald-50 border-emerald-200/70 text-emerald-700 dark:bg-emerald-950/50 dark:border-emerald-800/60 dark:text-emerald-300',
    amber: 'bg-amber-50 border-amber-200/70 text-amber-800 dark:bg-amber-950/50 dark:border-amber-800/60 dark:text-amber-300',
    warning: 'bg-amber-50 border-amber-200/70 text-amber-800 dark:bg-amber-950/50 dark:border-amber-800/60 dark:text-amber-300',
    teal: 'bg-teal-50 border-teal-200/70 text-teal-700 dark:bg-teal-950/50 dark:border-teal-800/60 dark:text-teal-300',
    red: 'bg-red-50 border-red-200/70 text-red-700 dark:bg-red-950/50 dark:border-red-800/60 dark:text-red-300',
    rose: 'bg-red-50 border-red-200/70 text-red-700 dark:bg-red-950/50 dark:border-red-800/60 dark:text-red-300',
    danger: 'bg-red-50 border-red-200/70 text-red-700 dark:bg-red-950/50 dark:border-red-800/60 dark:text-red-300',
    neutral: 'bg-surface-subtle border-border text-text-muted',
};

const StatCard = ({ icon: Icon, title, value, subtext, label, color = 'neutral', onClick }) => {
    const iconTone = TONE_MAP[color] || TONE_MAP.neutral;

    const content = (
        <div className="flex items-start justify-between gap-3">
            <div className="min-w-0">
                <h3 className="text-text-secondary text-sm font-semibold mb-1">{title || label}</h3>
                <p className="text-2xl font-bold text-text-primary tabular-nums tracking-tight mb-1">{value}</p>
                {subtext && <p className="text-xs font-medium text-text-muted">{subtext}</p>}
            </div>
            {Icon && (
                <span className={`inline-flex h-10 w-10 shrink-0 items-center justify-center rounded-control border ${iconTone}`}>
                    {isValidElement(Icon) ? Icon : <Icon size={18} strokeWidth={1.75} aria-hidden="true" />}
                </span>
            )}
        </div>
    );

    if (onClick) {
        return (
            <button
                type="button"
                onClick={onClick}
                className="w-full text-start bg-surface p-5 rounded-card border border-border shadow-low transition-colors duration-fast cursor-pointer hover:border-primary-300 dark:hover:border-primary-700 hover:shadow-low focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus"
            >
                {content}
            </button>
        );
    }

    return (
        <div className="bg-surface p-5 rounded-card border border-border shadow-low transition-colors duration-fast">
            {content}
        </div>
    );
};

export default StatCard;
