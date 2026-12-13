import { Link } from 'react-router-dom';
import { ShieldAlert } from 'lucide-react';
import { useTranslation } from 'react-i18next';

export default function Unauthorized() {
    const { t, i18n } = useTranslation();
    const isRtl = i18n.language?.startsWith('ar');

    return (
        <div className="min-h-screen flex flex-col items-center justify-center gap-6 p-8 text-center" dir={isRtl ? 'rtl' : 'ltr'}>
            <div className="p-5 bg-red-50 text-red-500 rounded-3xl">
                <ShieldAlert size={56} />
            </div>
            <h1 className="text-3xl font-black text-slate-800 dark:text-white">{t('static.unauthorized.title')}</h1>
            <p className="text-slate-500 max-w-md">
                {t('static.unauthorized.message')}
            </p>
            <Link
                to="/"
                className="px-8 py-3 bg-slate-800 hover:bg-slate-900 text-white rounded-xl font-bold shadow-lg transition-colors"
            >
                {t('static.unauthorized.home_button')}
            </Link>
        </div>
    );
}
