import { useTranslation } from 'react-i18next';
import { ShieldCheck } from 'lucide-react';

export default function AuthLayout({
    children,
    title,
    subtitle,
    topStart,
    topEnd,
    footer,
    logoAlt = 'DENTIX Logo',
    className = '',
}) {
    const { t, i18n } = useTranslation();
    const lang = i18n?.resolvedLanguage || i18n?.language || 'ar';
    const isArabic = String(lang).toLowerCase().startsWith('ar');

    return (
        <div
            dir={isArabic ? 'rtl' : 'ltr'}
            className="min-h-[100dvh] flex items-center justify-center bg-background px-4 pt-[max(2rem,env(safe-area-inset-top))] pb-[max(2rem,env(safe-area-inset-bottom))]"
        >
            <div className={`w-full max-w-md overflow-hidden rounded-card border border-border bg-surface shadow-medium ${className}`}>
                <div className="h-1.5 w-full bg-primary-700" aria-hidden="true" />
                <div className="p-6 sm:p-8">
                    <div className="mb-6">
                        {(topStart || topEnd) ? (
                            <div className="mb-4 flex items-center justify-between gap-2">
                                <div>{topStart}</div>
                                <div>{topEnd}</div>
                            </div>
                        ) : null}

                        <div className="flex flex-col items-center text-center">
                            <img
                                src="/logo.webp"
                                alt={logoAlt}
                                className="h-16 sm:h-20 w-auto object-contain"
                            />
                            {title ? (
                                <h1 className="mt-4 text-xl font-bold tracking-tight text-text-primary">
                                    {title}
                                </h1>
                            ) : null}
                            {subtitle ? (
                                <p className="mt-1 text-sm text-text-secondary">
                                    {subtitle}
                                </p>
                            ) : null}
                        </div>
                    </div>

                    {children}

                    {footer ? (
                        <div className="mt-6 border-t border-border pt-5">
                            {footer}
                        </div>
                    ) : null}

                    <div className="mt-5 flex items-center justify-center gap-2 border-t border-border pt-4 text-xs text-text-muted">
                        <ShieldCheck size={14} className="shrink-0 text-primary-700 dark:text-primary-400" aria-hidden="true" />
                        <span>{t('auth.clinical_trust_cue', isArabic ? 'مساحة عمل سريرية مؤمنة لعيادات الأسنان' : 'Secure clinical workspace for dental teams')}</span>
                    </div>
                </div>
            </div>
        </div>
    );
}
