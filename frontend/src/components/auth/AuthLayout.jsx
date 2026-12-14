import { useTranslation } from 'react-i18next';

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
    const { i18n } = useTranslation();
    const lang = i18n?.resolvedLanguage || i18n?.language || 'ar';
    const isArabic = String(lang).toLowerCase().startsWith('ar');

    return (
        <div
            dir={isArabic ? 'rtl' : 'ltr'}
            className="min-h-screen flex items-center justify-center bg-background px-4 py-8"
        >
            <div className={`w-full max-w-md rounded-card border border-border bg-surface p-6 sm:p-8 shadow-low ${className}`}>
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
            </div>
        </div>
    );
}
