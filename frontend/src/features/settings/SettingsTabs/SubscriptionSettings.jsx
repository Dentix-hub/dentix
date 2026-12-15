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
            <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
                <div className="rounded-card border border-border bg-surface-subtle/40 p-5">
                    <div className="mb-1.5 flex items-center gap-2 text-sm text-text-secondary">
                        <Shield size={18} aria-hidden="true" />
                        <span className="font-bold">{t('settings.subscription.clinic_name')}</span>
                    </div>
                    <p className="text-xl font-bold text-text-primary sm:text-2xl">{clinicName}</p>
                </div>

                <div className="rounded-card border border-border bg-surface-subtle/40 p-5">
                    <div className="mb-1.5 flex items-center gap-2 text-sm text-text-secondary">
                        <CreditCard size={18} aria-hidden="true" />
                        <span className="font-bold">{t('settings.subscription.current_plan')}</span>
                    </div>
                    <div className="flex flex-wrap items-center gap-3">
                        <p className={`text-xl font-bold sm:text-2xl ${tenant.plan === 'premium' ? 'text-amber-600 dark:text-amber-400' : 'text-primary'}`}>
                            {planLabel}
                        </p>
                        {effectiveStatus && (
                            <span
                                aria-label={t('settings.subscription.status_label')}
                                className="rounded-full bg-primary/10 px-2.5 py-0.5 text-xs font-bold text-primary"
                            >
                                {effectiveStatus}
                            </span>
                        )}
                    </div>
                </div>

                <div className="rounded-card border border-border bg-surface-subtle/40 p-5 md:col-span-2">
                    <div className="flex flex-col items-start justify-between gap-4 md:flex-row md:items-center">
                        <div>
                            <div className="mb-1 flex items-center gap-2 text-sm text-text-secondary">
                                <Calendar size={18} aria-hidden="true" />
                                <span className="font-bold">{t('settings.subscription.expiry_date')}</span>
                            </div>
                            <p className="text-xl font-bold tabular-nums text-text-primary">
                                {expiryDate
                                    ? new Date(expiryDate).toLocaleDateString(dateLocale, { year: 'numeric', month: 'long', day: 'numeric' })
                                    : t('settings.subscription.unlimited')}
                            </p>
                        </div>

                        {expiryDate && (() => {
                            const daysLeft = Math.ceil((new Date(expiryDate) - new Date()) / (1000 * 60 * 60 * 24));
                            return (
                                <div className={`rounded-control px-4 py-2 text-sm font-bold tabular-nums ${daysLeft < 7 ? 'bg-rose-100 text-rose-700 dark:bg-rose-950/50 dark:text-rose-300' : 'bg-emerald-100 text-emerald-700 dark:bg-emerald-950/50 dark:text-emerald-300'}`}>
                                    {daysLeft <= 0 ? (isGrace ? t('settings.subscription.grace_period') : t('settings.subscription.expired')) : t('settings.subscription.days_remaining', { count: daysLeft })}
                                </div>
                            );
                        })()}
                    </div>
                </div>
            </div>

            {(seats || aiQuota) && (
                <div className="space-y-4 rounded-card border border-border bg-surface-subtle/40 p-5">
                    <h3 className="text-sm font-bold text-text-primary">
                        {t('settings.subscription.capacities_title')}
                    </h3>
                    <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
                        {seats && (
                            <div className="rounded-control border border-border bg-surface p-4">
                                <div className="mb-1 flex items-center gap-2 text-xs font-bold text-text-secondary">
                                    <Users size={16} aria-hidden="true" />
                                    <span>{t('settings.subscription.seats_label')}</span>
                                </div>
                                <p className="text-sm font-bold tabular-nums text-text-primary">
                                    {seats.limit !== null && seats.limit !== undefined
                                        ? t('settings.subscription.seats_usage', { used: seats.used ?? 0, limit: seats.limit })
                                        : t('settings.subscription.seats_unlimited', { used: seats.used ?? 0 })}
                                </p>
                            </div>
                        )}
                        {aiQuota && (
                            <div className="rounded-control border border-border bg-surface p-4">
                                <div className="mb-1 flex items-center gap-2 text-xs font-bold text-text-secondary">
                                    <Sparkles size={16} aria-hidden="true" />
                                    <span>{t('settings.subscription.ai_quota_label')}</span>
                                </div>
                                <p className="text-sm font-bold tabular-nums text-text-primary">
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
                <div className="space-y-4 rounded-card border border-border bg-surface-subtle/40 p-5">
                    <h3 className="text-sm font-bold text-text-primary">
                        {t('settings.subscription.capabilities_title')}
                    </h3>
                    <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
                        {sellableCapabilities.map((cap) => {
                            const allowed = Boolean(cap.effective_allowed);
                            const label = isAr
                                ? (cap.display_name_ar || cap.display_name_en || cap.key)
                                : (cap.display_name_en || cap.display_name_ar || cap.key);
                            return (
                                <div
                                    key={cap.key}
                                    className="flex items-center justify-between gap-2 rounded-control border border-border bg-surface px-3 py-2.5 text-xs font-bold"
                                >
                                    <span className="truncate text-text-primary">{label}</span>
                                    <span className={`inline-flex shrink-0 items-center gap-1 ${allowed ? 'text-emerald-600 dark:text-emerald-400' : 'text-text-muted'}`}>
                                        {allowed ? <CheckCircle2 size={14} aria-hidden="true" /> : <Lock size={14} aria-hidden="true" />}
                                        {allowed ? t('settings.subscription.capability_enabled') : t('settings.subscription.capability_locked')}
                                    </span>
                                </div>
                            );
                        })}
                    </div>
                </div>
            )}

            {/* Policy & Invariant Card */}
            <div className="rounded-card border border-primary/20 bg-primary/5 p-5">
                <div className="flex items-start gap-3">
                    <Info size={20} className="mt-0.5 shrink-0 text-primary" aria-hidden="true" />
                    <div className="space-y-2 text-sm text-text-secondary">
                        <p className="font-bold text-text-primary">
                            {t('settings.subscription.policy_title')}
                        </p>
                        <div className="flex items-center gap-2 text-xs">
                            <CheckCircle2 size={16} className="shrink-0 text-emerald-600 dark:text-emerald-400" aria-hidden="true" />
                            <span>{t('settings.subscription.policy_read_access')}</span>
                        </div>
                        <div className="flex items-center gap-2 text-xs">
                            <CheckCircle2 size={16} className="shrink-0 text-emerald-600 dark:text-emerald-400" aria-hidden="true" />
                            <span>{t('settings.subscription.policy_renewal')}</span>
                        </div>
                    </div>
                </div>
            </div>
        </div>
    );
};

export default SubscriptionSettings;
