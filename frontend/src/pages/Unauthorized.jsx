import { Link } from 'react-router-dom';
import { ShieldAlert } from 'lucide-react';
import { useTranslation } from 'react-i18next';

export default function Unauthorized() {
    const { t, i18n } = useTranslation();
    const isRtl = Boolean(i18n?.language?.startsWith('ar'));

    return (
        <div
            className="min-h-screen flex items-center justify-center bg-background p-6"
            dir={isRtl ? 'rtl' : 'ltr'}
        >
            <div className="w-full max-w-md rounded-card border border-border bg-surface p-8 text-center">
                <div className="mx-auto mb-4 flex h-12 w-12 items-center justify-center rounded-card bg-red-50 text-red-600 dark:bg-red-950/40 dark:text-red-400">
                    <ShieldAlert size={24} aria-hidden="true" />
                </div>
                <h1 className="text-type-page text-text-primary">
                    {t('static.unauthorized.title')}
                </h1>
                <p className="mt-2 text-sm text-text-secondary">
                    {t('static.unauthorized.message')}
                </p>
                <div className="mt-6">
                    <Link
                        to="/"
                        className="inline-flex min-h-10 items-center justify-center rounded-control bg-primary-700 px-5 py-2 text-sm font-medium text-white transition-colors duration-fast hover:bg-primary-800 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40"
                    >
                        {t('static.unauthorized.home_button')}
                    </Link>
                </div>
            </div>
        </div>
    );
}
