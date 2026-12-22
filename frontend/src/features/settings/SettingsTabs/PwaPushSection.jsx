import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Bell, BellOff } from 'lucide-react';
import { Button, toast } from '@/shared/ui';
import {
    PUSH_SUPPORT_STATE,
    evaluatePushStatus,
    subscribeToPush,
    unsubscribeFromPush,
} from '@/pwa/push/pushClient';

/**
 * Settings → About App: explicit, user-initiated push opt-in (plan §12.4).
 * Permission is NEVER requested at page load — only from the button click.
 */
export default function PwaPushSection() {
    const { t } = useTranslation();
    const [status, setStatus] = useState(null);
    const [busy, setBusy] = useState(false);

    const refresh = () => {
        evaluatePushStatus()
            .then(setStatus)
            .catch(() => setStatus({ state: PUSH_SUPPORT_STATE.UNSUPPORTED }));
    };

    useEffect(() => {
        refresh();
    }, []);

    const handleEnable = async () => {
        setBusy(true);
        try {
            const result = await subscribeToPush();
            if (result?.ok) {
                toast.success(t('settings.push.enabled_toast'));
            } else if (result?.reason === 'denied') {
                toast.error(t('settings.push.permission_denied_toast'));
            } else {
                toast.error(t('settings.push.enable_error'));
            }
        } catch {
            toast.error(t('settings.push.enable_error'));
        } finally {
            setBusy(false);
            refresh();
        }
    };

    const handleDisable = async () => {
        setBusy(true);
        try {
            await unsubscribeFromPush();
            toast.success(t('settings.push.disabled_toast'));
        } catch {
            toast.error(t('settings.push.disable_error'));
        } finally {
            setBusy(false);
            refresh();
        }
    };

    if (!status || status.state === PUSH_SUPPORT_STATE.UNSUPPORTED) return null;

    const stateKey = `settings.push.state_${status.state}`;
    const subscribed = status.state === PUSH_SUPPORT_STATE.SUBSCRIBED;

    return (
        <div className="rounded-card border border-border bg-surface-subtle/50 p-5">
            <div className="mb-2 flex items-center gap-3 text-text-primary">
                {subscribed ? <Bell size={20} className="text-primary" aria-hidden="true" /> : <BellOff size={20} className="text-text-secondary" aria-hidden="true" />}
                <span className="font-bold">{t('settings.push.title')}</span>
            </div>
            <p className="mb-4 text-sm text-text-secondary">
                {t('settings.push.description')}
            </p>
            <div className="flex flex-wrap items-center gap-3">
                <span
                    className={`rounded-full px-3 py-1 text-xs font-bold ${
                        subscribed
                            ? 'bg-emerald-500/15 text-emerald-600 dark:text-emerald-400'
                            : 'bg-surface text-text-secondary border border-border'
                    }`}
                >
                    {t(stateKey)}
                </span>
                {subscribed ? (
                    <Button
                        type="button"
                        variant="secondary"
                        size="sm"
                        onClick={handleDisable}
                        disabled={busy}
                    >
                        {t('settings.push.disable')}
                    </Button>
                ) : (
                    <Button
                        type="button"
                        variant="primary"
                        size="sm"
                        onClick={handleEnable}
                        disabled={busy || status.state === PUSH_SUPPORT_STATE.PERMISSION_DENIED
                            || status.state === PUSH_SUPPORT_STATE.REQUIRES_INSTALL}
                    >
                        {t('settings.push.enable')}
                    </Button>
                )}
            </div>
            {status.state === PUSH_SUPPORT_STATE.PERMISSION_DENIED && (
                <p className="mt-3 text-xs text-amber-600 dark:text-amber-400">
                    {t('settings.push.denied_hint')}
                </p>
            )}
            {status.state === PUSH_SUPPORT_STATE.REQUIRES_INSTALL && (
                <p className="mt-3 text-xs text-text-secondary">
                    {t('settings.push.install_hint')}
                </p>
            )}
        </div>
    );
}
