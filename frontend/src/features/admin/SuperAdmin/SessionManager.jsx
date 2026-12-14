import { useState, useEffect, useCallback, useTransition } from 'react';
import logger from '@/utils/logger';
import { api } from '@/api';
import {
    Monitor,
    LogOut,
    Search,
    RefreshCw,
    Smartphone,
    Laptop,
    Globe,
    Clock,
    Calendar,
    ShieldAlert,
} from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { toast, ConfirmDialog } from '@/shared/ui';

export default function SessionManager() {
    const { t, i18n } = useTranslation();
    const isRtl = i18n.language?.startsWith('ar');
    const [, startTransition] = useTransition();

    const [sessions, setSessions] = useState([]);
    const [loading, setLoading] = useState(true);
    const [isRefreshing, setIsRefreshing] = useState(false);
    const [searchTerm, setSearchTerm] = useState('');

    // Terminate Session Modal State
    const [targetSession, setTargetSession] = useState(null);
    const [isTerminating, setIsTerminating] = useState(false);

    const fetchSessions = useCallback(async (isBackground = false) => {
        if (isBackground) {
            setIsRefreshing(true);
        } else {
            setLoading(true);
        }

        try {
            const res = await api.get('/api/v1/admin/security/sessions');
            const data = res?.data?.data || res?.data;
            setSessions(Array.isArray(data) ? data : []);
        } catch (err) {
            logger.error('Failed to fetch sessions:', err);
            toast.error(t('super_admin.sessions.fetch_error') || 'فشل تحميل الجلسات النشطة');
        } finally {
            setLoading(false);
            setIsRefreshing(false);
        }
    }, [t]);

    useEffect(() => {
        fetchSessions();
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, []);

    const handleConfirmTerminate = async () => {
        const session = targetSession;
        if (!session) return;
        setIsTerminating(true);
        try {
            await api.delete(`/api/v1/admin/security/sessions/${session.id}`);
            toast.success(t('super_admin.sessions.terminate_success') || 'تم إنهاء الجلسة بنجاح');
            setSessions(prev => prev.filter(s => s.id !== session.id));
        } catch (err) {
            logger.error('Failed to terminate session:', err);
            const detail = err.response?.data?.detail || err.message || t('super_admin.sessions.terminate_failed') || 'فشل إنهاء الجلسة';
            toast.error(detail);
        } finally {
            setIsTerminating(false);
            setTargetSession(null);
        }
    };

    const getDeviceIcon = (userAgent) => {
        const ua = (userAgent || '').toLowerCase();
        if (ua.includes('mobi') || ua.includes('android') || ua.includes('iphone') || ua.includes('ipad')) {
            return <Smartphone size={22} />;
        }
        return <Laptop size={22} />;
    };

    const term = (searchTerm || '').toLowerCase().trim();
    const filteredSessions = sessions.filter(s => {
        if (!term) return true;
        const username = (s.username || '').toLowerCase();
        const tenant = (s.tenant || '').toLowerCase();
        const ip = (s.ip_address || '').toLowerCase();
        const city = (s.location?.city || '').toLowerCase();
        const country = (s.location?.country_code || '').toLowerCase();
        return username.includes(term) || tenant.includes(term) || ip.includes(term) || city.includes(term) || country.includes(term);
    });

    if (loading && sessions.length === 0) {
        return (
            <div className="flex flex-col items-center justify-center h-64 space-y-3" dir={isRtl ? 'rtl' : 'ltr'}>
                <div className="animate-spin rounded-full h-10 w-10 border-b-2 border-indigo-600"></div>
                <p className="text-slate-500 dark:text-slate-400 font-semibold text-sm">{t('super_admin.sessions.loading') || 'جاري جلب الجلسات النشطة...'}</p>
            </div>
        );
    }

    return (
        <div className="space-y-6 animate-in fade-in duration-300" dir={isRtl ? 'rtl' : 'ltr'}>
            {/* Header / Search Controls */}
            <div className="flex flex-col md:flex-row justify-between items-start md:items-center gap-4">
                <div className="text-start">
                    <h2 className="text-xl font-bold text-slate-900 dark:text-white flex items-center gap-2">
                        <Monitor className="text-indigo-500" size={20} />
                        {t('super_admin.sessions.title') || 'إدارة الجلسات النشطة'}
                    </h2>
                    <p className="text-slate-500 dark:text-slate-400 font-medium text-sm">
                        {t('super_admin.sessions.subtitle') || 'مراقبة وإنهاء جلسات المستخدمين في جميع العيادات'}
                    </p>
                </div>
                <div className="flex gap-2 w-full md:w-auto">
                    <button 
                        type="button"
                        onClick={() => fetchSessions(true)}
                        disabled={loading || isRefreshing}
                        className="p-2.5 bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 rounded-xl hover:bg-slate-50 dark:hover:bg-slate-800 transition-colors cursor-pointer disabled:opacity-50"
                        title={t('common.refresh') || 'تحديث'}
                        aria-label={t('common.refresh') || 'تحديث'}
                    >
                        <RefreshCw size={18} className={isRefreshing ? 'animate-spin text-indigo-600' : 'text-slate-600 dark:text-slate-300'} />
                    </button>
                    <div className="relative flex-1 md:w-80">
                        <Search className={`absolute ${isRtl ? 'start-3.5' : 'end-3.5'} top-1/2 -translate-y-1/2 text-text-muted`} size={18} />
                        <input 
                            type="text"
                            placeholder={t('super_admin.sessions.search_placeholder') || 'بحث بالاسم، العيادة، أو IP...'}
                            value={searchTerm}
                            onChange={(e) => {
                                const val = e.target.value;
                                startTransition(() => setSearchTerm(val));
                            }}
                            className={`w-full ${isRtl ? 'ps-10 pe-3.5' : 'pe-10 ps-3.5'} py-2.5 bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 rounded-xl outline-none focus:ring-2 focus:ring-indigo-500 text-sm font-semibold text-slate-800 dark:text-slate-200 text-start`}
                        />
                    </div>
                </div>
            </div>

            {/* Compact Sessions Table */}
            {filteredSessions.length > 0 && (
                <div className="bg-white dark:bg-slate-900 rounded-card border border-slate-200/80 dark:border-slate-800 overflow-hidden">
                    <div className="overflow-x-auto">
                        <table className="w-full border-collapse">
                            <thead>
                                <tr className="bg-slate-50/70 dark:bg-slate-800/40 text-slate-500 dark:text-slate-400 text-xs font-bold text-start border-b border-slate-100 dark:border-slate-800">
                                    <th className="px-4 py-3 text-start">{t('super_admin.audit.admin', isRtl ? 'المستخدم / العيادة' : 'User / Clinic')}</th>
                                    <th className="px-4 py-3 text-start">{t('super_admin.sessions.ip_location', isRtl ? 'عنوان IP والموقع' : 'IP & Location')}</th>
                                    <th className="px-4 py-3 text-start">{t('super_admin.sessions.last_active') || 'آخر نشاط'}</th>
                                    <th className="px-4 py-3 text-start">{t('super_admin.sessions.start_time') || 'تاريخ البدء'}</th>
                                    <th className="px-4 py-3 text-end">{t('super_admin.security.actions', isRtl ? 'الإجراء' : 'Action')}</th>
                                </tr>
                            </thead>
                            <tbody className="divide-y divide-slate-100 dark:divide-slate-800">
                                {filteredSessions.map((session) => (
                                    <tr key={session.id} className="hover:bg-slate-50/60 dark:hover:bg-slate-800/30 transition-colors">
                                        <td className="px-4 py-3.5 text-start">
                                            <div className="flex items-center gap-3">
                                                <div className="w-9 h-9 rounded-xl bg-slate-100 dark:bg-slate-800 flex items-center justify-center text-slate-500 dark:text-slate-400 shrink-0">
                                                    {getDeviceIcon(session.user_agent)}
                                                </div>
                                                <div className="min-w-0">
                                                    <div className="font-bold text-sm text-slate-900 dark:text-white leading-tight">
                                                        {session.username || t('super_admin.sessions.anonymous_user') || 'مستخدم غير معروف'}
                                                    </div>
                                                    <div className="text-xs font-semibold text-emerald-600 dark:text-emerald-400 mt-0.5">
                                                        {session.tenant || (isRtl ? 'النظام' : 'System')}
                                                    </div>
                                                    <div
                                                        className="text-xs text-text-muted truncate max-w-xs mt-0.5"
                                                        title={session.user_agent || t('super_admin.sessions.unknown_device', isRtl ? 'جهاز غير معروف' : 'Unknown device')}
                                                    >
                                                        {session.user_agent || t('super_admin.sessions.unknown_user_agent', isRtl ? 'متصفح غير معروف' : 'Unknown user agent')}
                                                    </div>
                                                </div>
                                            </div>
                                        </td>
                                        <td className="px-4 py-3.5 text-start">
                                            <div className="flex flex-col">
                                                <span className="text-xs text-slate-700 dark:text-slate-300 font-mono tabular-nums flex items-center gap-1" dir="ltr">
                                                    <Globe size={12} className="text-text-muted shrink-0" />
                                                    {session.ip_address || '—'}
                                                </span>
                                                {session.location && (
                                                    <span className="text-xs text-emerald-600 dark:text-emerald-400 font-semibold mt-0.5">
                                                        {session.location.city}, {session.location.country_code}
                                                    </span>
                                                )}
                                            </div>
                                        </td>
                                        <td className="px-4 py-3.5 text-xs font-semibold text-slate-600 dark:text-slate-300 tabular-nums whitespace-nowrap">
                                            <span className="inline-flex items-center gap-1.5">
                                                <Clock size={13} className="text-text-muted" />
                                                {session.last_active ? new Date(session.last_active).toLocaleString(i18n.language) : '—'}
                                            </span>
                                        </td>
                                        <td className="px-4 py-3.5 text-xs font-semibold text-slate-600 dark:text-slate-300 tabular-nums whitespace-nowrap">
                                            <span className="inline-flex items-center gap-1.5">
                                                <Calendar size={13} className="text-text-muted" />
                                                {session.created_at ? new Date(session.created_at).toLocaleDateString(i18n.language) : '—'}
                                            </span>
                                        </td>
                                        <td className="px-4 py-3.5 text-end">
                                            <button 
                                                type="button"
                                                onClick={() => setTargetSession(session)}
                                                disabled={isTerminating && targetSession?.id === session.id}
                                                className="p-2 text-text-muted hover:text-rose-600 hover:bg-rose-50 dark:hover:bg-rose-950/30 rounded-xl transition-colors cursor-pointer disabled:opacity-40"
                                                title={t('super_admin.sessions.terminate_btn') || 'إنهاء الجلسة'}
                                                aria-label={`${t('super_admin.sessions.terminate_btn') || 'إنهاء الجلسة'} ${session.username || ''}`}
                                            >
                                                <LogOut size={18} />
                                            </button>
                                        </td>
                                    </tr>
                                ))}
                            </tbody>
                        </table>
                    </div>
                </div>
            )}

            {/* Empty State */}
            {filteredSessions.length === 0 && !loading && (
                <div className="text-center py-16 bg-slate-50 dark:bg-slate-800/20 rounded-card border border-dashed border-slate-200 dark:border-slate-800">
                    <ShieldAlert size={40} className="mx-auto text-slate-300 dark:text-slate-600 mb-3" />
                    <p className="text-slate-500 dark:text-slate-400 font-bold text-sm">
                        {searchTerm ? (t('super_admin.sessions.no_search_matches') || 'لا توجد جلسات نشطة تطابق البحث') : (t('super_admin.sessions.no_active_sessions') || 'لا توجد جلسات نشطة حالياً')}
                    </p>
                </div>
            )}

            {/* Confirm Terminate Dialog */}
            <ConfirmDialog
                isOpen={!!targetSession}
                onClose={() => setTargetSession(null)}
                onConfirm={handleConfirmTerminate}
                title={t('super_admin.sessions.terminate_confirm_title') || 'تأكيد إنهاء الجلسة'}
                message={t('super_admin.sessions.terminate_confirm_msg', { username: targetSession?.username || 'المستخدم' }) || `هل أنت متأكد من رغبتك في إنهاء جلسة ${targetSession?.username || ''}؟ سيتم تسجيل خروج المستخدم فوراً.`}
                confirmText={t('super_admin.sessions.terminate_confirm_btn') || 'إنهاء الجلسة'}
                cancelText={t('common.cancel') || 'إلغاء'}
                variant="danger"
                isLoading={isTerminating}
            />
        </div>
    );
}
