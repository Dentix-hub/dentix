import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Info } from 'lucide-react';
import { BUILD_INFO, getBuildLabel } from '@/config/buildInfo';
import { useAuth } from '@/auth/useAuth';
import { useAuthStore } from '@/store/auth.store';

const formatTimestamp = (value) => {
    if (!value) return '—';
    const parsed = new Date(value);
    return Number.isNaN(parsed.getTime()) ? value : parsed.toISOString();
};

/**
 * Support-facing PWA/build diagnostics.
 * Deliberately excludes secrets, tokens, user-agent fingerprints and PHI.
 */
export default function PwaDiagnostics() {
    const { t } = useTranslation();
    const [swState, setSwState] = useState('unsupported');
    const [online, setOnline] = useState(typeof navigator !== 'undefined' ? navigator.onLine : true);

    useEffect(() => {
        if (!('serviceWorker' in navigator)) return undefined;
        let cancelled = false;

        navigator.serviceWorker.getRegistration().then((registration) => {
            if (cancelled) return;
            if (!registration) {
                setSwState('none');
                return;
            }
            if (registration.waiting) setSwState('waiting');
            else if (registration.active) setSwState('active');
            else setSwState('preparing');
        }).catch(() => {
            if (!cancelled) setSwState('none');
        });

        return () => {
            cancelled = true;
        };
    }, []);

    useEffect(() => {
        const goOnline = () => setOnline(true);
        const goOffline = () => setOnline(false);
        window.addEventListener('online', goOnline);
        window.addEventListener('offline', goOffline);
        return () => {
            window.removeEventListener('online', goOnline);
            window.removeEventListener('offline', goOffline);
        };
    }, []);

    const standalone = typeof window !== 'undefined' && (
        window.matchMedia?.('(display-mode: standalone)').matches ||
        window.navigator.standalone === true
    );

    const notificationPermission = typeof window !== 'undefined' && 'Notification' in window
        ? Notification.permission
        : 'unsupported';

    let user = null;
    try {
        const auth = useAuth();
        user = auth?.user;
    } catch {
        user = useAuthStore.getState?.()?.user || null;
    }
    const isAdmin = user?.role === 'admin' || user?.role === 'super_admin';

    const baseRows = [
        { label: t('settings.pwa.build'), value: getBuildLabel(), copyable: true },
        { label: t('settings.pwa.built_at'), value: formatTimestamp(BUILD_INFO.builtAt), mono: true },
        {
            label: t('settings.pwa.environment'),
            value: t(`settings.pwa.env_${BUILD_INFO.environment}`, BUILD_INFO.environment || 'unknown'),
        },
        { label: t('settings.pwa.connection'), value: online ? t('settings.pwa.online') : t('settings.pwa.offline') },
    ];

    const adminRows = [
        { label: t('settings.pwa.commit_sha'), value: BUILD_INFO.sha || 'unknown', mono: true },
        { label: t('settings.pwa.origin'), value: typeof window !== 'undefined' ? window.location.origin : 'unknown', mono: true },
        { label: t('settings.pwa.display_mode'), value: standalone ? t('settings.pwa.mode_standalone') : t('settings.pwa.mode_browser') },
        { label: t('settings.pwa.service_worker'), value: t(`settings.pwa.sw_${swState}`) },
        { label: t('settings.pwa.notification_permission'), value: t(`settings.pwa.notif_${notificationPermission}`, notificationPermission) },
    ];

    const rows = isAdmin ? [
        baseRows[0],
        adminRows[0],
        baseRows[1],
        baseRows[2],
        adminRows[1],
        adminRows[2],
        adminRows[3],
        baseRows[3],
        adminRows[4],
    ] : baseRows;

    return (
        <div className="space-y-4">
            <div className="rounded-card border border-border bg-surface-subtle/50 p-5">
                <div className="mb-3 flex items-center gap-3 text-text-primary">
                    <Info size={20} className="text-primary" aria-hidden="true" />
                    <span className="font-bold">{t('settings.pwa.title')}</span>
                </div>
                <p className="mb-4 text-sm text-text-secondary">
                    {t('settings.pwa.description')}
                </p>
                <dl className="divide-y divide-border">
                    {rows.map((row) => (
                        <div key={row.label} className="flex flex-col gap-1 py-3 sm:flex-row sm:items-center sm:gap-4">
                            <dt className="flex-shrink-0 text-sm font-semibold text-text-secondary sm:w-56">
                                {row.label}
                            </dt>
                            <dd
                                dir={row.mono ? 'ltr' : undefined}
                                className={`break-all text-start text-sm tabular-nums text-text-primary ${row.mono ? 'font-mono' : ''}`}
                            >
                                {row.value}
                            </dd>
                        </div>
                    ))}
                </dl>
            </div>
        </div>
    );
}
