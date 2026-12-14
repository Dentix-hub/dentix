
const Badge = ({ children, variant = 'default', size = 'md', shape = 'pill', className = '', ...props }) => {
    const variants = {
        default: 'bg-slate-100 text-slate-800 border border-slate-200 dark:bg-slate-800 dark:text-slate-200 dark:border-slate-700',
        neutral: 'bg-slate-100 text-slate-800 border border-slate-200 dark:bg-slate-800 dark:text-slate-200 dark:border-slate-700',
        primary: 'bg-primary-50 text-primary-800 border border-primary-200 dark:bg-primary-950/60 dark:text-primary-300 dark:border-primary-800/60',
        success: 'bg-emerald-50 text-emerald-800 border border-emerald-200 dark:bg-emerald-950/60 dark:text-emerald-300 dark:border-emerald-800/60',
        warning: 'bg-amber-50 text-amber-900 border border-amber-200 dark:bg-amber-950/60 dark:text-amber-300 dark:border-amber-800/60',
        danger: 'bg-red-50 text-red-800 border border-red-200 dark:bg-red-950/60 dark:text-red-300 dark:border-red-800/60',
        destructive: 'bg-red-50 text-red-800 border border-red-200 dark:bg-red-950/60 dark:text-red-300 dark:border-red-800/60',
        info: 'bg-blue-50 text-blue-800 border border-blue-200 dark:bg-blue-950/60 dark:text-blue-300 dark:border-blue-800/60',
    };

    const sizes = {
        xs: 'px-2 py-0.5 text-xs',
        sm: 'px-2.5 py-0.5 text-xs',
        md: 'px-2.5 py-0.5 text-xs',
        lg: 'px-3 py-1 text-sm',
    };

    const shapeClass = shape === 'square' ? 'rounded-md' : 'rounded-full';
    const variantClass = variants[variant] || variants.default;
    const sizeClass = sizes[size] || sizes.md;

    return (
        <span className={`inline-flex items-center justify-center font-bold ${shapeClass} ${variantClass} ${sizeClass} ${className}`} {...props}>
            {children}
        </span>
    );
};

export default Badge;
