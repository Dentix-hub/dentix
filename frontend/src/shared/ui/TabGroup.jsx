import { useId } from 'react';
import { motion } from '@/lib/motion';

function resolveIcon(icon) {
    if (typeof icon === 'string') return null;
    return icon || null;
}

function selectTab(event, id, onChange) {
    event.currentTarget.scrollIntoView({ behavior: 'smooth', block: 'nearest', inline: 'nearest' });
    onChange(id);
}

export default function TabGroup({ tabs, activeTab, onChange, variant = 'pill', className = '' }) {
    const groupId = useId();

    if (variant === 'underline') {
        return (
            <div
                role="tablist"
                className={`scrollbar-none relative flex w-full max-w-full min-w-0 flex-nowrap overflow-x-auto overscroll-x-contain border-b border-border ${className}`}
            >
                {tabs.map((tab) => {
                    const isActive = activeTab === tab.id;
                    const Icon = resolveIcon(tab.icon);
                    return (
                        <button
                            key={tab.id}
                            type="button"
                            role="tab"
                            aria-selected={isActive}
                            data-testid={tab.testId}
                            onClick={(event) => selectTab(event, tab.id, onChange)}
                            className={`relative -mb-px inline-flex min-h-11 shrink-0 items-center gap-2 whitespace-nowrap px-3 py-2.5 text-sm font-semibold transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus focus-visible:ring-inset sm:px-5 sm:py-3 lg:px-6 ${isActive ? 'text-primary-700 dark:text-primary-400' : 'text-text-secondary hover:text-text-primary'}`}
                        >
                            {Icon && <Icon size={18} className="shrink-0" aria-hidden="true" />}
                            <span>{tab.label}</span>
                            {isActive && (
                                <motion.div
                                    layoutId={`${groupId}-underline`}
                                    className="absolute inset-x-0 bottom-0 h-0.5 rounded-full bg-primary"
                                    transition={{ type: 'spring', stiffness: 500, damping: 35 }}
                                />
                            )}
                        </button>
                    );
                })}
            </div>
        );
    }

    if (variant === 'vertical') {
        return (
            <nav role="tablist" className={`space-y-1 ${className}`}>
                {tabs.map((tab) => {
                    const isActive = activeTab === tab.id;
                    const Icon = resolveIcon(tab.icon);
                    return (
                        <button
                            key={tab.id}
                            type="button"
                            role="tab"
                            aria-selected={isActive}
                            data-testid={tab.testId}
                            onClick={(event) => selectTab(event, tab.id, onChange)}
                            className={`relative flex min-h-11 w-full items-center gap-3 rounded-control px-4 py-2.5 text-sm font-semibold transition-colors duration-fast focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus ${isActive ? 'text-white' : 'text-text-secondary hover:bg-surface-hover hover:text-text-primary'}`}
                        >
                            {isActive && (
                                <motion.div
                                    layoutId={`${groupId}-vertical`}
                                    className="absolute inset-0 rounded-control bg-primary-700"
                                    transition={{ type: 'spring', stiffness: 500, damping: 35 }}
                                />
                            )}
                            <span className="relative z-10 flex min-w-0 items-center gap-3">
                                {Icon && <Icon size={18} aria-hidden="true" className={`shrink-0 ${isActive ? 'text-white' : 'text-text-muted'}`} />}
                                <span className="min-w-0 break-words text-start">{tab.label}</span>
                            </span>
                        </button>
                    );
                })}
            </nav>
        );
    }

    return (
        <div
            role="tablist"
            className={`scrollbar-none flex max-w-full min-w-0 flex-nowrap gap-1.5 overflow-x-auto overscroll-x-contain rounded-control border border-border bg-surface-subtle p-1 ${className}`}
        >
            {tabs.map((tab) => {
                const isActive = activeTab === tab.id;
                const Icon = resolveIcon(tab.icon);
                return (
                    <button
                        key={tab.id}
                        type="button"
                        role="tab"
                        aria-selected={isActive}
                        data-testid={tab.testId}
                        onClick={(event) => selectTab(event, tab.id, onChange)}
                        className={`relative inline-flex min-h-11 shrink-0 items-center gap-2 whitespace-nowrap rounded-md px-3 py-2 text-sm font-semibold transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus sm:px-4 ${isActive ? 'text-white' : 'text-text-secondary hover:bg-surface-hover hover:text-text-primary'}`}
                    >
                        {isActive && (
                            <motion.div
                                layoutId={`${groupId}-pill`}
                                className="absolute inset-0 rounded-md bg-primary-700"
                                transition={{ type: 'spring', stiffness: 500, damping: 35 }}
                            />
                        )}
                        <span className="relative z-10 flex items-center gap-2">
                            {Icon && <Icon size={16} className="shrink-0" aria-hidden="true" />}
                            <span>{tab.label}</span>
                            {tab.badge !== undefined && tab.badge !== null && (
                                <span
                                    className={`rounded px-1.5 py-0.5 text-xs font-bold tabular-nums ${
                                        isActive
                                            ? 'bg-white/20 text-white'
                                            : 'border border-primary-200 bg-primary-50 text-primary-800 dark:border-primary-800/60 dark:bg-primary-950/50 dark:text-primary-200'
                                    }`}
                                >
                                    {tab.badge}
                                </span>
                            )}
                        </span>
                    </button>
                );
            })}
        </div>
    );
}
