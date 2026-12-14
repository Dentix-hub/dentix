import { cn } from '@/utils/cn';

const IconButton = ({
    icon,
    onClick,
    variant = 'ghost', // ghost, outline, primary, danger
    size = 'md', // sm, md, lg
    className,
    disabled = false,
    type = 'button',
    ...props
}) => {
    const baseStyles = "inline-flex items-center justify-center rounded-full transition-colors duration-fast focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus disabled:opacity-50 disabled:cursor-not-allowed";

    const variants = {
        primary: "bg-primary-700 text-white hover:bg-primary-800 shadow-low",
        outline: "border border-border bg-surface text-text-secondary hover:bg-surface-hover hover:text-text-primary",
        ghost: "text-text-secondary hover:bg-surface-hover hover:text-text-primary",
        danger: "bg-red-50 text-red-700 hover:bg-red-100 dark:bg-red-950/40 dark:text-red-300 dark:hover:bg-red-950/60"
    };

    const sizes = {
        sm: "min-h-9 min-w-9 p-1.5",
        md: "min-h-11 min-w-11 p-2",
        lg: "min-h-12 min-w-12 p-3"
    };

    return (
        <button
            type={type}
            onClick={onClick}
            disabled={disabled}
            className={cn(baseStyles, variants[variant] || variants.ghost, sizes[size] || sizes.md, className)}
            {...props}
        >
            {icon}
        </button>
    );
};

export default IconButton;
