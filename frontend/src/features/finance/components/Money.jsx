import { useTranslation } from 'react-i18next';
import { formatMoney } from '../utils/currencyFormatter';

/**
 * Shared Money/Currency display component.
 * Uses Intl.NumberFormat via formatMoney with semantic styling and RTL awareness.
 */
export default function Money({
    amount = 0,
    currency = 'EGP',
    compact = false,
    colored = false,
    tone, // 'neutral' | 'positive' | 'negative' | 'warning'
    showSign = false,
    minimumFractionDigits = 0,
    maximumFractionDigits = 2,
    size = 'md',
    className = '',
}) {
    const { i18n } = useTranslation();
    const isArabic = (i18n.resolvedLanguage || i18n.language || 'ar').startsWith('ar');
    const num = Number(amount) || 0;

    const formatted = formatMoney(Math.abs(num), {
        currency,
        locale: isArabic ? 'ar-EG' : 'en-US',
        compact,
        minimumFractionDigits,
        maximumFractionDigits,
    });

    const accessibleAmount = maximumFractionDigits === 0 ? Math.round(num) : num;

    const isPositive = num > 0;
    const isNegative = num < 0;
    const sizeClasses = {
        xs: 'text-xs',
        sm: 'text-sm font-medium',
        md: 'text-base font-bold',
        lg: 'text-lg font-bold',
        xl: 'text-xl font-bold tracking-tight',
        '2xl': 'text-2xl lg:text-3xl font-bold tracking-tight',
    }[size] || 'text-base font-bold';

    let colorClass = 'text-text-primary';
    if (tone === 'positive') {
        colorClass = isPositive ? 'text-emerald-600 dark:text-emerald-400' : 'text-text-secondary';
    } else if (tone === 'negative') {
        colorClass = num !== 0 ? 'text-rose-600 dark:text-rose-400' : 'text-text-secondary';
    } else if (tone === 'warning') {
        colorClass = isPositive ? 'text-amber-700 dark:text-amber-400' : 'text-text-secondary';
    } else if (tone === 'neutral') {
        colorClass = 'text-text-primary';
    } else if (colored) {
        if (isPositive) colorClass = 'text-emerald-600 dark:text-emerald-400';
        else if (isNegative) colorClass = 'text-rose-600 dark:text-rose-400';
        else colorClass = 'text-text-secondary';
    }

    const signPrefix = showSign && isPositive ? '+' : isNegative ? '-' : '';

    return (
        <span
            className={`inline-flex items-baseline whitespace-nowrap font-mono tabular-nums ${sizeClasses} ${colorClass} ${className}`}
            dir="ltr"
            aria-label={`${accessibleAmount} ${currency}`}
        >
            {signPrefix}{formatted}
        </span>
    );
}
