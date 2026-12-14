import { Link } from 'react-router-dom';
import { Home, ArrowRight } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { Button } from '@/shared/ui';

export default function NotFound() {
    const { t, i18n } = useTranslation();
    const isRtl = Boolean(i18n?.language?.startsWith('ar'));

    return (
        <div
            className="min-h-screen flex items-center justify-center bg-background p-6"
            dir={isRtl ? 'rtl' : 'ltr'}
        >
            <div className="w-full max-w-md rounded-card border border-border bg-surface p-8 text-center">
                <p className="font-mono text-sm font-semibold text-primary tabular-nums">
                    404
                </p>
                <h1 className="mt-2 text-type-page text-text-primary">
                    {t('static.not_found.title')}
                </h1>
                <p className="mt-2 text-sm text-text-secondary">
                    {t('static.not_found.message')}
                </p>

                <div className="mt-6 flex flex-wrap items-center justify-center gap-3">
                    <Link
                        to="/dashboard"
                        className="inline-flex min-h-10 items-center justify-center gap-2 rounded-control bg-primary-700 px-4 py-2 text-sm font-medium text-white transition-colors duration-fast hover:bg-primary-800 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40"
                    >
                        <Home size={16} aria-hidden="true" />
                        {t('static.not_found.home_button')}
                    </Link>
                    <Button
                        type="button"
                        variant="secondary"
                        onClick={() => window.history.back()}
                    >
                        <ArrowRight size={16} className={isRtl ? '' : 'rotate-180'} aria-hidden="true" />
                        {t('static.not_found.back_button')}
                    </Button>
                </div>
            </div>
        </div>
    );
}
