import { cn } from '@/utils/cn';
import { AlertCircle, AlertTriangle, CheckCircle, Info } from 'lucide-react';

const Alert = ({
    children,
    variant = 'info', // info, warning, error, success
    title,
    className,
    ...props
}) => {
    const variants = {
        info: 'bg-primary-50 text-primary-900 border-primary-200 dark:bg-primary-950/40 dark:text-primary-200 dark:border-primary-800',
        warning: 'bg-amber-50 text-amber-900 border-amber-200 dark:bg-amber-950/40 dark:text-amber-200 dark:border-amber-800',
        error: 'bg-red-50 text-red-900 border-red-200 dark:bg-red-950/40 dark:text-red-200 dark:border-red-800',
        success: 'bg-emerald-50 text-emerald-900 border-emerald-200 dark:bg-emerald-950/40 dark:text-emerald-200 dark:border-emerald-800',
    };

    const icons = {
        info: Info,
        warning: AlertTriangle,
        error: AlertCircle,
        success: CheckCircle
    };

    const Icon = icons[variant] || Info;

    return (
        <div
            className={cn(
                'p-4 rounded-card border flex items-start gap-3',
                variants[variant],
                className
            )}
            {...props}
        >
            <Icon className="w-5 h-5 shrink-0 mt-0.5" aria-hidden="true" />
            <div className="flex-1 min-w-0">
                {title && <h5 className="font-semibold mb-1">{title}</h5>}
                <div className="text-sm opacity-90">{children}</div>
            </div>
        </div>
    );
};

export default Alert;
