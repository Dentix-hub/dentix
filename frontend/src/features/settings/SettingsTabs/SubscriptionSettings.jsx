import { useEffect, useState } from 'react';
import { Shield, CreditCard, Calendar, Info, CheckCircle2, Users, Sparkles, Lock } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { getTenantEntitlements } from '@/api/settings';

const SubscriptionSettings = ({ currentUser }) => {
    const { t, i18n } = useTranslation();
    const [entitlements, setEntitlements] = useState(null);
    const tenant = currentUser?.tenant;
    const isAr = i18n.language?.startsWith('ar');

    useEffect(() => {
        if (!tenant) return undefined;
        let cancelled = false;
        getTenantEntitlements()
            .then((res) => {
                if (cancelled) return;
                const payload = res?.data?.data ?? res?.data ?? null;
                if (payload && typeof payload === 'object') {
                    setEntitlements(payload);
                }
            })
            .catch(() => {
                // Keep basic tenant metadata when diagnostics fail.
            });
        return () => {
            cancelled = true;
        };
    }, [tenant]);

    if (!tenant) return null;

    const clinicName = entitlements?.tenant_name || tenant.name;
    const planLabel = entitlements
        ? (isAr
            ? (entitlements.plan_display_name_ar || entitlements.plan_name)
            : (entitlements.plan_display_name_en || entitlements.plan_name))
        : (tenant.plan === 'premium' ? t('settings.subscription.premium') : (tenant.plan || t('settings.subscription.basic')));
    const effectiveStatus = entitlements?.effective_subscription_status || tenant.subscription_status;
    const isGrace = Boolean(entitlements?.is_in_grace || tenant.subscription_status === 'grace');
    const expiryDate = entitlements?.subscription_end_date ?? tenant.subscription_end_date;
    const dateLocale = isAr ? 'ar-EG' : 'en-US';
    const seats = entitlements?.capacities?.seats;
    const aiQuota = entitlements?.capacities?.ai;
    const sellableCapabilities = Object.values(entitlements?.capabilities || {}).filter((cap) => cap?.is_sellable);

    return (
        <div className="space-y-6">
            <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
                <div className="p-6 bg-slate-50 dark:bg-slate-900/30 rounded-2xl border border-slate-100 dark:border-white/5">
                    <div className="flex items-center gap-3 text-slate-500 mb-2">
                        <Shield size={20} />
                        <span className="font-bold">{t('settings.subscription.clinic_name')}</span>
                    </div>
                    <p className="text-2xl font-bold text-slate-800 dark:text-white">{clinicName}</p>
                </div>

                <div className="p-6 bg-slate-50 dark:bg-slate-900/30 rounded-2xl border border-slate-100 dark:border-white/5">
                    <div className="flex items-center gap-3 text-slate-500 mb-2">
                        <CreditCard size={20} />
                        <span className="font-bold">{t('settings.subscription.current_plan')}</span>
                    </div>
                    <div className="flex flex-wrap items-center gap-3">
                        <p className={`text-2xl font-bold ${tenant.plan === 'premium' ? 'text-amber-500' : 'text-blue-600'}`}>
                            {planLabel}
                        </p>
                        {effectiveStatus && (
                            <span
                                aria-label={t('settings.subscription.status_label')}
                                className="px-2.5 py-0.5 rounded-full text-xs font-bold bg-indigo-100 text-indigo-700 dark:bg-indigo-900/40 dark:text-indigo-300 uppercase"
                            >
                                {effectiveStatus}
                            </span>
                        )}
                    </div>
                </div>

                <div className="p-6 bg-slate-50 dark:bg-slate-900/30 rounded-2xl border border-slate-100 dark:border-white/5 md:col-span-2">
                    <div className="flex flex-col md:flex-row justify-between items-center gap-4">
                        <div>
                            <div className="flex items-center gap-2 text-slate-500 mb-1">
                                <Calendar size={18} />
                                <span className="font-bold">{t('settings.subscription.expiry_date')}</span>
                            </div>
                            <p className="text-xl font-bold text-slate-800 dark:text-white">
                                {expiryDate
                                    ? new Date(expiryDate).toLocaleDateString(dateLocale, { year: 'numeric', month: 'long', day: 'numeric' })
                                    : t('settings.subscription.unlimited')}
                            </p>
                        </div>

                        {expiryDate && (() => {
                            const daysLeft = Math.ceil((new Date(expiryDate) - new Date()) / (1000 * 60 * 60 * 24));
                            return (
                                <div className={`px-4 py-2 rounded-lg font-bold ${daysLeft < 7 ? 'bg-red-100 text-red-700 dark:bg-red-900/30 dark:text-red-400' : 'bg-green-100 text-green-700 dark:bg-green-900/30 dark:text-green-400'}`}>
                                    {daysLeft <= 0 ? (isGrace ? t('settings.subscription.grace_period') : t('settings.subscription.expired')) : t('settings.subscription.days_remaining', { count: daysLeft })}
                                </div>
                            );
                        })()}
                    </div>
                </div>
            </div>

            {(seats || aiQuota) && (
                <div className="p-6 bg-slate-50 dark:bg-slate-900/30 rounded-2xl border border-slate-100 dark:border-white/5 space-y-4">
                    <h3 className="font-bold text-slate-800 dark:text-white text-sm">
                        {t('settings.subscription.capacities_title')}
                    </h3>
                    <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                        {seats && (
                            <div className="p-4 rounded-xl bg-white dark:bg-slate-900/50 border border-slate-100 dark:border-white/5">
                                <div className="flex items-center gap-2 text-slate-500 text-xs font-bold mb-1">
                                    <Users size={16} />
                                    <span>{t('settings.subscription.seats_label')}</span>
                                </div>
                                <p className="text-sm font-bold text-slate-800 dark:text-slate-100">
                                    {seats.limit !== null && seats.limit !== undefined
                                        ? t('settings.subscription.seats_usage', { used: seats.used ?? 0, limit: seats.limit })
                                        : t('settings.subscription.seats_unlimited', { used: seats.used ?? 0 })}
                                </p>
                            </div>
                        )}
                        {aiQuota && (
                            <div className="p-4 rounded-xl bg-white dark:bg-slate-900/50 border border-slate-100 dark:border-white/5">
                                <div className="flex items-center gap-2 text-slate-500 text-xs font-bold mb-1">
                                    <Sparkles size={16} />
                                    <span>{t('settings.subscription.ai_quota_label')}</span>
                                </div>
                                <p className="text-sm font-bold text-slate-800 dark:text-slate-100">
                                    {aiQuota.is_enabled
                                        ? t('settings.subscription.ai_quota_usage', {
                                            remaining: aiQuota.remaining_quota ?? 0,
                                            limit: aiQuota.daily_limit ?? 0,
                                        })
                                        : t('settings.subscription.ai_disabled')}
                                </p>
                            </div>
                        )}
                    </div>
                </div>
            )}

            {sellableCapabilities.length > 0 && (
                <div className="p-6 bg-slate-50 dark:bg-slate-900/30 rounded-2xl border border-slate-100 dark:border-white/5 space-y-4">
                    <h3 className="font-bold text-slate-800 dark:text-white text-sm">
                        {t('settings.subscription.capabilities_title')}
                    </h3>
                    <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
                        {sellableCapabilities.map((cap) => {
                            const allowed = Boolean(cap.effective_allowed);
                            const label = isAr
                                ? (cap.display_name_ar || cap.display_name_en || cap.key)
                                : (cap.display_name_en || cap.display_name_ar || cap.key);
                            return (
                                <div
                                    key={cap.key}
                                    className="flex items-center justify-between gap-2 px-3 py-2.5 rounded-xl bg-white dark:bg-slate-900/50 border border-slate-100 dark:border-white/5 text-xs font-bold"
                                >
                                    <span className="text-slate-700 dark:text-slate-200 truncate">{label}</span>
                                    <span className={`inline-flex items-center gap-1 shrink-0 ${allowed ? 'text-emerald-600 dark:text-emerald-400' : 'text-slate-400'}`}>
                                        {allowed ? <CheckCircle2 size={14} /> : <Lock size={14} />}
                                        {allowed ? t('settings.subscription.capability_enabled') : t('settings.subscription.capability_locked')}
                                    </span>
                                </div>
                            );
                        })}
                    </div>
                </div>
            )}

            {/* Policy & Invariant Card */}
            <div className="p-6 bg-indigo-50/50 dark:bg-indigo-950/20 rounded-2xl border border-indigo-100 dark:border-indigo-900/30">
                <div className="flex items-start gap-3">
                    <Info size={20} className="text-indigo-600 dark:text-indigo-400 mt-1 shrink-0" />
                    <div className="space-y-2 text-sm text-slate-700 dark:text-slate-300">
                        <p className="font-bold text-indigo-950 dark:text-indigo-200">
                            {t('settings.subscription.policy_title')}
                        </p>
                        <div className="flex items-center gap-2 text-xs">
                            <CheckCircle2 size={16} className="text-emerald-600 dark:text-emerald-400 shrink-0" />
                            <span>{t('settings.subscription.policy_read_access')}</span>
                        </div>
                        <div className="flex items-center gap-2 text-xs">
                            <CheckCircle2 size={16} className="text-emerald-600 dark:text-emerald-400 shrink-0" />
                            <span>{t('settings.subscription.policy_renewal')}</span>
                        </div>
                    </div>
                </div>
            </div>
        </div>
    );
};

export default SubscriptionSettings;
