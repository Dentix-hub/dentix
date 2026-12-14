import { Inbox } from 'lucide-react';

const EmptyState = ({
    title,
    description,
    icon: Icon = Inbox,
    action,
    className = ''
}) => {
    return (
        <div
            className={`flex flex-col items-center justify-center py-12 px-6 text-center bg-surface-subtle border border-dashed border-border rounded-card ${className}`}
        >
            <div className="mb-4 flex h-12 w-12 items-center justify-center rounded-control border border-primary-200/80 bg-primary-50 text-primary-700 dark:border-primary-800/60 dark:bg-primary-950/50 dark:text-primary-300">
                <Icon size={24} aria-hidden="true" />
            </div>

            <h3 className="text-base font-semibold text-text-primary mb-1.5">
                {title}
            </h3>

            {description && (
                <p className="text-sm text-text-secondary max-w-sm mb-6 leading-relaxed">
                    {description}
                </p>
            )}

            {action && <div>{action}</div>}
        </div>
    );
};

export default EmptyState;
