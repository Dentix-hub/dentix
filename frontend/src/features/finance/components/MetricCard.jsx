import { Link } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { ArrowUpRight, ArrowDownRight, ArrowRight } from 'lucide-react';
import Money from './Money';
import ScopeBadge from './ScopeBadge';

/**
 * MetricCard component for displaying headline financial KPIs.
 * Built without superfluous decoration; clean, readable typography and strict hierarchy.
 */
export default function MetricCard({
    title,
    amount = 0,
    currency = 'EGP',
    isCurrency = true,
    suffix = '',
    scope, // undefined unless explicitly passed: 'period' | 'all_time' | 'custom'
    scopeLabel,
    subtitle,
    trend, // { value: number, direction: 'up' | 'down', label: string, isPositive: boolean }
    icon: Icon,
    to,
    isLoading = false,
    colored = false,
    tone, // 'neutral' | 'positive' | 'negative' | 'warning'
    emphasis = 'default', // 'default' | 'hero'
    maximumFractionDigits = 2,
    className = '',
}) {
    const { i18n } = useTranslation();
    const isArabic = (i18n.resolvedLanguage || i18n.language || 'ar').startsWith('ar');
    const isHero = emphasis === 'hero';

    if (isLoading) {
        return (
            <div className={`p-5 rounded-card border border-border bg-card animate-pulse space-y-3 ${className}`}>
                <div className="flex items-center justify-between">
                    <div className="h-4 w-28 bg-muted rounded"></div>
                    <div className="h-4 w-16 bg-muted rounded-full"></div>
                </div>
                <div className="h-8 w-36 bg-muted rounded"></div>
                <div className="h-3 w-24 bg-muted rounded"></div>
            </div>
        );
    }

    const numericAmount = Number(amount) || 0;
    let plainColorClass = 'text-text-primary';
    if (tone === 'positive') {
        plainColorClass = numericAmount > 0 ? 'text-emerald-600 dark:text-emerald-400' : 'text-text-secondary';
    } else if (tone === 'negative') {
        plainColorClass = numericAmount !== 0 ? 'text-rose-600 dark:text-rose-400' : 'text-text-secondary';
    } else if (tone === 'warning') {
        plainColorClass = numericAmount > 0 ? 'text-amber-700 dark:text-amber-400' : 'text-text-secondary';
    } else if (tone === 'neutral') {
        plainColorClass = 'text-text-primary';
    } else if (colored) {
        plainColorClass = numericAmount > 0
            ? 'text-emerald-600 dark:text-emerald-400'
            : numericAmount < 0
                ? 'text-rose-600 dark:text-rose-400'
                : 'text-text-secondary';
    }

    const formattedPlain = new Intl.NumberFormat(isArabic ? 'ar-EG' : 'en-US', {
        maximumFractionDigits,
    }).format(numericAmount);

    const hasFooter = Boolean(trend || subtitle || to);

    const CardContent = (
        <div
            className={`p-5 rounded-card border transition-colors flex flex-col justify-between group ${
                isHero
                    ? 'border-primary/30 bg-surface-subtle/40 hover:border-primary/50'
                    : 'border-border bg-card hover:border-border-strong'
            } ${to ? 'cursor-pointer' : ''} ${className}`}
        >
            <div className="space-y-3">
                {/* Header: Title + Optional Scope Badge */}
                <div className="flex items-center justify-between gap-2">
                    <div className="flex min-w-0 flex-1 items-center gap-2">
                        {Icon && (
                            <Icon className="h-4 w-4 shrink-0 text-text-muted" aria-hidden="true" />
                        )}
                        <h3 className="min-w-0 line-clamp-2 text-sm font-semibold text-text-secondary sm:line-clamp-1">
                            {title}
                        </h3>
                    </div>
                    {scope && <ScopeBadge scope={scope} label={scopeLabel} />}
                </div>

                {/* Amount */}
                <div className="pt-0.5">
                    {isCurrency ? (
                        <Money
                            amount={amount}
                            currency={currency}
                            colored={colored}
                            tone={tone}
                            size={isHero ? '2xl' : 'xl'}
                            maximumFractionDigits={maximumFractionDigits}
                        />
                    ) : (
                        <span
                            dir="ltr"
                            aria-label={`${numericAmount}${suffix}`}
                            className={`inline-flex items-baseline whitespace-nowrap font-mono tabular-nums ${
                                isHero ? 'text-2xl lg:text-3xl' : 'text-xl lg:text-2xl'
                            } font-bold tracking-tight ${plainColorClass}`}
                        >
                            {formattedPlain}{suffix}
                        </span>
                    )}
                </div>
            </div>

            {/* Footer: Trend / Subtitle / Action */}
            {hasFooter && (
                <div className="mt-3.5 pt-2.5 border-t border-border/50 flex items-center justify-between text-xs text-text-secondary">
                    {trend ? (
                        <div className="flex items-center gap-1.5">
                            <span
                                className={`inline-flex items-center font-bold font-mono tabular-nums ${
                                    trend.isPositive
                                        ? 'text-emerald-600 dark:text-emerald-400'
                                        : 'text-rose-600 dark:text-rose-400'
                                }`}
                            >
                                {trend.direction === 'up' ? (
                                    <ArrowUpRight className="w-3.5 h-3.5" aria-hidden="true" />
                                ) : (
                                    <ArrowDownRight className="w-3.5 h-3.5" aria-hidden="true" />
                                )}
                                {trend.value}%
                            </span>
                            <span>{trend.label}</span>
                        </div>
                    ) : (
                        <span>{subtitle || ''}</span>
                    )}

                    {to && (
                        <span className="inline-flex items-center gap-0.5 text-primary font-semibold group-hover:translate-x-0.5 rtl:group-hover:-translate-x-0.5 transition-transform">
                            <ArrowRight className="w-3.5 h-3.5 rtl:rotate-180" aria-hidden="true" />
                        </span>
                    )}
                </div>
            )}
        </div>
    );

    if (to) {
        return (
            <Link to={to} className="block h-full focus:outline-none focus:ring-2 focus:ring-primary rounded-card">
                {CardContent}
            </Link>
        );
    }

    return CardContent;
}
