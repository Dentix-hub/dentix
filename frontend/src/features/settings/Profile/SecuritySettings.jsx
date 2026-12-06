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
            <div className="p-8 text-center text-slate-500 dark:text-slate-400">
                {t('settings.security.loading')}
            </div>
        );
    }

    if (loadError || !user) {
        return (
            <div
                className="bg-white dark:bg-slate-900 p-8 rounded-3xl shadow-sm border border-slate-100 dark:border-slate-800 text-center space-y-4"
                dir={isRtl ? 'rtl' : 'ltr'}
            >
                <p className="text-slate-600 dark:text-slate-300 font-medium">
                    {t('settings.security.load_error')}
                </p>
                <Button type="button" onClick={fetchSecurityData} className="inline-flex items-center gap-2">
                    <RefreshCw size={16} />
                    {t('settings.security.retry')}
                </Button>
            </div>
        );
    }

    return (
        <div className="space-y-8 animate-fade-in-up" dir={isRtl ? 'rtl' : 'ltr'}>
            <TwoFactorSetup isEnabled={Boolean(user?.is_2fa_enabled)} onToggle={handleToggle2FA} />

            {/* Active Sessions List */}
            <div className="bg-white dark:bg-slate-900 rounded-3xl shadow-sm border border-slate-100 dark:border-slate-800 overflow-hidden">
                <div className="p-6 border-b border-slate-100 dark:border-slate-800">
                    <h3 className="text-xl font-bold text-slate-800 dark:text-white flex items-center gap-2">
                        <Monitor className="text-indigo-500" />
                        {t('settings.security.active_sessions')}
                    </h3>
                </div>
                <div className="divide-y divide-slate-100 dark:divide-slate-800">
                    {sessions.map((session) => (
                        <div
                            key={session.id}
                            className="p-6 flex justify-between items-center gap-4 hover:bg-slate-50 dark:hover:bg-slate-800/50 transition-colors"
                        >
                            <div className="flex items-center gap-4 min-w-0">
                                <div className="p-3 bg-slate-100 dark:bg-slate-800 rounded-xl text-slate-500 dark:text-slate-400 shrink-0">
                                    {session.device_info?.toLowerCase().includes('mobile') ? (
                                        <PhoneIcon />
                                    ) : (
                                        <Monitor />
                                    )}
                                </div>
                                <div className="min-w-0">
                                    <p className="font-bold text-slate-800 dark:text-white">
                                        <span dir="ltr" className="inline-block">
                                            {session.ip_address || t('settings.security.unknown_ip')}
                                        </span>{' '}
                                        · {t('settings.security.session_id', { id: session.id })}
                                    </p>
                                    {session.last_active_at && (
                                        <p className="text-sm text-slate-500 dark:text-slate-400 mt-1">
                                            {t('settings.security.last_active')}{' '}
                                            <span dir="ltr" className="inline-block">
                                                {new Date(session.last_active_at).toLocaleString(i18n.language || 'en')}
                                            </span>
                                        </p>
                                    )}
                                    {session.user_agent && (
                                        <p
                                            className="text-xs text-slate-500 dark:text-slate-400 mt-0.5 truncate max-w-md"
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
                                className="text-red-500 hover:bg-red-50 dark:hover:bg-red-900/20 px-4 py-2 rounded-lg font-bold text-sm transition-colors shrink-0 disabled:opacity-50"
                            >
                                {t('settings.security.logout_device')}
                            </button>
                        </div>
                    ))}
                    {sessions.length === 0 && (
                        <div className="p-8 text-center text-slate-500 dark:text-slate-400">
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
