import { useCallback, useEffect, useState } from 'react';
import { Monitor, Smartphone as PhoneIcon, RefreshCw } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import logger from '@/utils/logger';
import { api } from '@/api';
import { Button, ConfirmDialog, toast } from '@/shared/ui';
import TwoFactorSetup from '@/features/admin/SuperAdmin/TwoFactorSetup';

export default function SecuritySettings() {
    const { t, i18n } = useTranslation();
    const isRtl = i18n.language?.startsWith('ar');

    const [sessions, setSessions] = useState([]);
    const [loading, setLoading] = useState(true);
    const [loadError, setLoadError] = useState(false);
    const [user, setUser] = useState(null);
    const [revokeTargetId, setRevokeTargetId] = useState(null);
    const [revoking, setRevoking] = useState(false);

    const fetchSecurityData = useCallback(async () => {
        setLoading(true);
        setLoadError(false);
        try {
            const [userRes, sessionRes] = await Promise.all([
                api.get('/api/v1/users/me'),
                api.get('/api/v1/auth/sessions'),
            ]);
            const userData = userRes.data?.data ?? userRes.data ?? null;
            const sessionPayload = sessionRes.data?.data ?? sessionRes.data;
            setUser(userData);
            setSessions(Array.isArray(sessionPayload) ? sessionPayload : []);
        } catch (error) {
            logger.error('Failed to fetch security settings:', error);
            setLoadError(true);
        } finally {
            setLoading(false);
        }
    }, []);

    useEffect(() => {
        fetchSecurityData();
    }, [fetchSecurityData]);

    const handleConfirmRevoke = async () => {
        if (!revokeTargetId) return;
        const targetId = revokeTargetId;
        setRevoking(true);
        try {
            await api.delete(`/api/v1/auth/sessions/${targetId}`);
            toast.success(t('settings.security.revoke_success'));
            setSessions((prev) => prev.filter((session) => session.id !== targetId));
        } catch (error) {
            logger.error('Failed to revoke session:', error);
            toast.error(error.response?.data?.detail || t('settings.security.revoke_error'));
        } finally {
            setRevoking(false);
            setRevokeTargetId(null);
        }
    };

    const handleToggle2FA = (nextEnabled) => {
        setUser((prev) => (prev ? { ...prev, is_2fa_enabled: Boolean(nextEnabled) } : prev));
    };

    if (loading) {
        return (
            <div className="p-8 text-center text-text-secondary">
                {t('settings.security.loading')}
            </div>
        );
    }

    if (loadError || !user) {
        return (
            <div
                className="space-y-4 rounded-card border border-border bg-surface p-8 text-center"
                dir={isRtl ? 'rtl' : 'ltr'}
            >
                <p className="font-medium text-text-secondary">
                    {t('settings.security.load_error')}
                </p>
                <Button type="button" onClick={fetchSecurityData} className="inline-flex items-center gap-2">
                    <RefreshCw size={16} aria-hidden="true" />
                    {t('settings.security.retry')}
                </Button>
            </div>
        );
    }

    return (
        <div className="space-y-6" dir={isRtl ? 'rtl' : 'ltr'}>
            <TwoFactorSetup isEnabled={Boolean(user?.is_2fa_enabled)} onToggle={handleToggle2FA} />

            {/* Active Sessions List */}
            <div className="overflow-hidden rounded-card border border-border bg-surface">
                <div className="border-b border-border p-5">
                    <h3 className="flex items-center gap-2 text-lg font-bold text-text-primary">
                        <Monitor className="text-primary" aria-hidden="true" />
                        {t('settings.security.active_sessions')}
                    </h3>
                </div>
                <div className="divide-y divide-border">
                    {sessions.map((session) => (
                        <div
                            key={session.id}
                            className="flex items-center justify-between gap-4 p-5 transition-colors hover:bg-surface-hover/50"
                        >
                            <div className="flex min-w-0 items-center gap-4">
                                <div className="shrink-0 rounded-control bg-surface-subtle p-3 text-text-secondary">
                                    {session.device_info?.toLowerCase().includes('mobile') ? (
                                        <PhoneIcon aria-hidden="true" />
                                    ) : (
                                        <Monitor aria-hidden="true" />
                                    )}
                                </div>
                                <div className="min-w-0">
                                    <p className="font-bold tabular-nums text-text-primary">
                                        <span dir="ltr" className="inline-block font-mono tabular-nums">
                                            {session.ip_address || t('settings.security.unknown_ip')}
                                        </span>{' '}
                                        · {t('settings.security.session_id', { id: session.id })}
                                    </p>
                                    {session.last_active_at && (
                                        <p className="mt-1 text-sm text-text-secondary">
                                            {t('settings.security.last_active')}{' '}
                                            <span dir="ltr" className="inline-block tabular-nums">
                                                {new Date(session.last_active_at).toLocaleString(i18n.language || 'en')}
                                            </span>
                                        </p>
                                    )}
                                    {session.user_agent && (
                                        <p
                                            className="mt-0.5 max-w-md truncate text-xs text-text-muted"
                                            dir="ltr"
                                        >
                                            {session.user_agent}
                                        </p>
                                    )}
                                </div>
                            </div>
                            <button
                                type="button"
                                onClick={() => setRevokeTargetId(session.id)}
                                disabled={revoking && revokeTargetId === session.id}
                                className="shrink-0 rounded-control px-4 py-2 text-sm font-bold text-rose-600 transition-colors hover:bg-rose-50 disabled:opacity-50 dark:text-rose-400 dark:hover:bg-rose-950/30"
                            >
                                {t('settings.security.logout_device')}
                            </button>
                        </div>
                    ))}
                    {sessions.length === 0 && (
                        <div className="p-8 text-center text-text-secondary">
                            {t('settings.security.no_sessions')}
                        </div>
                    )}
                </div>
            </div>

            <ConfirmDialog
                isOpen={revokeTargetId !== null}
                onClose={() => {
                    if (!revoking) setRevokeTargetId(null);
                }}
                onConfirm={handleConfirmRevoke}
                title={t('settings.security.revoke_confirm_title')}
                message={t('settings.security.revoke_confirm_msg')}
                confirmText={t('settings.security.revoke_confirm_btn')}
                cancelText={t('settings.security.revoke_cancel_btn')}
                variant="danger"
                isLoading={revoking}
            />
        </div>
    );
}
