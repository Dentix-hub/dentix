import { useCallback, useEffect, useState } from 'react';
import { Shield, CreditCard, Calendar, Info, CheckCircle2, Users, Sparkles, Lock, Building2, Save } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { getTenantEntitlements, updateTenantSettings } from '@/api/settings';
import { useTenantStore } from '@/store/tenant.store';

const SubscriptionSettings = ({ currentUser }) => {
    const { t, i18n } = useTranslation();
    const [entitlements, setEntitlements] = useState(null);
    const [clinicForm, setClinicForm] = useState({ name: '', phone: '', address: '', logo: '' });
    const [clinicSaveState, setClinicSaveState] = useState('idle');
    const [clinicError, setClinicError] = useState('');
    const tenant = currentUser?.tenant;
    const isAr = i18n.language?.startsWith('ar');
    const canEditClinic = Boolean(currentUser && ['admin', 'super_admin'].includes(currentUser.role));

    const loadEntitlements = useCallback(async () => {
        try {
            const res = await getTenantEntitlements();
            const payload = res?.data?.data ?? res?.data ?? null;
            if (payload && typeof payload === 'object') {
                setEntitlements(payload);
            }
        } catch {
            // Keep basic tenant metadata when diagnostics fail.
        }
    }, []);

    useEffect(() => {
        if (!tenant) return undefined;
        loadEntitlements();
        return undefined;
    }, [tenant, loadEntitlements]);

    useEffect(() => {
        if (!tenant) return;
        setClinicForm({
            name: tenant.name || '',
            phone: tenant.clinic_phone || tenant.contact_phone || '',
            address: tenant.clinic_address || '',
            logo: tenant.logo || '',
        });
        // Sync only when the persisted clinic fields change, never on every
        // keystroke or unrelated parent render.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [
        tenant?.id,
        tenant?.name,
        tenant?.clinic_phone,
        tenant?.contact_phone,
        tenant?.clinic_address,
        tenant?.logo,
    ]);

    if (!tenant) return null;

    const handleClinicField = (field) => (event) => {
        const value = event.target.value;
        setClinicForm((previous) => ({ ...previous, [field]: value }));
        if (clinicSaveState !== 'idle') setClinicSaveState('idle');
        if (clinicError) setClinicError('');
    };

    const handleClinicSave = async (event) => {
        event.preventDefault();
        if (!canEditClinic || clinicSaveState === 'saving') return;
        const name = clinicForm.name.trim();
        if (!name) {
            setClinicSaveState('error');
            setClinicError(t('settings.subscription.clinic_profile.name_required'));
            return;
        }
        setClinicSaveState('saving');
        setClinicError('');
        try {
            await updateTenantSettings({
                name,
                clinic_phone: clinicForm.phone.trim() || null,
                clinic_address: clinicForm.address.trim() || null,
                logo: clinicForm.logo.trim() || null,
            });
            await Promise.allSettled([
                useTenantStore.getState().fetchTenant(),
                loadEntitlements(),
            ]);
            setClinicSaveState('success');
        } catch (err) {
            setClinicSaveState('error');
            setClinicError(err?.response?.data?.detail || t('settings.subscription.clinic_profile.save_error'));
        }
    };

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
            {canEditClinic && (
                <form
                    onSubmit={handleClinicSave}
                    className="space-y-4 rounded-card border border-border bg-surface-subtle/40 p-5"
                >
                    <div className="flex flex-wrap items-center justify-between gap-3">
                        <h3 className="flex items-center gap-2 text-sm font-bold text-text-primary">
                            <Building2 size={18} aria-hidden="true" />
                            {t('settings.subscription.clinic_profile.title')}
                        </h3>
                        {clinicSaveState === 'success' && (
                            <span className="inline-flex items-center gap-1 text-xs font-bold text-emerald-600 dark:text-emerald-400">
                                <CheckCircle2 size={14} aria-hidden="true" />
                                {t('settings.subscription.clinic_profile.saved')}
                            </span>
                        )}
                    </div>
                    <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
                        <label className="space-y-1.5 text-sm font-bold text-text-secondary">
                            <span>{t('settings.subscription.clinic_profile.name')}</span>
                            <input
                                type="text"
                                value={clinicForm.name}
                                onChange={handleClinicField('name')}
                                maxLength={200}
                                required
                                className="w-full rounded-control border border-border bg-surface px-4 py-2.5 text-sm font-medium text-text-primary outline-none transition-colors focus:border-primary focus:ring-2 focus:ring-primary/20"
                            />
                        </label>
                        <label className="space-y-1.5 text-sm font-bold text-text-secondary">
                            <span>{t('settings.subscription.clinic_profile.phone')}</span>
                            <input
                                type="tel"
                                value={clinicForm.phone}
                                onChange={handleClinicField('phone')}
                                maxLength={50}
                                dir="ltr"
                                className="w-full rounded-control border border-border bg-surface px-4 py-2.5 text-sm font-medium text-text-primary outline-none transition-colors focus:border-primary focus:ring-2 focus:ring-primary/20"
                            />
                        </label>
                        <label className="space-y-1.5 text-sm font-bold text-text-secondary md:col-span-2">
                            <span>{t('settings.subscription.clinic_profile.address')}</span>
                            <input
                                type="text"
                                value={clinicForm.address}
                                onChange={handleClinicField('address')}
                                maxLength={500}
                                className="w-full rounded-control border border-border bg-surface px-4 py-2.5 text-sm font-medium text-text-primary outline-none transition-colors focus:border-primary focus:ring-2 focus:ring-primary/20"
                            />
                        </label>
                        <label className="space-y-1.5 text-sm font-bold text-text-secondary md:col-span-2">
                            <span>{t('settings.subscription.clinic_profile.logo')}</span>
                            <input
                                type="url"
                                value={clinicForm.logo}
                                onChange={handleClinicField('logo')}
                                maxLength={2048}
                                placeholder="https://..."
                                dir="ltr"
                                className="w-full rounded-control border border-border bg-surface px-4 py-2.5 text-sm font-medium text-text-primary outline-none transition-colors focus:border-primary focus:ring-2 focus:ring-primary/20"
                            />
                            <span className="block text-xs font-normal text-text-muted">
                                {t('settings.subscription.clinic_profile.logo_hint')}
                            </span>
                        </label>
                    </div>
                    {clinicForm.logo.trim() && (
                        <img
                            src={clinicForm.logo.trim()}
                            alt={t('settings.subscription.clinic_profile.logo_preview')}
                            className="h-16 w-16 rounded-control border border-border bg-surface object-contain p-1"
                        />
                    )}
                    {clinicSaveState === 'error' && clinicError && (
                        <p role="alert" className="text-sm font-bold text-danger">{clinicError}</p>
                    )}
                    <button
                        type="submit"
                        disabled={clinicSaveState === 'saving'}
                        className="inline-flex items-center gap-2 rounded-control bg-primary-700 px-4 py-2 text-sm font-bold text-white transition-colors hover:bg-primary-800 disabled:opacity-50"
                    >
                        <Save size={16} aria-hidden="true" />
                        {clinicSaveState === 'saving'
                            ? t('settings.subscription.clinic_profile.saving')
                            : t('settings.subscription.clinic_profile.save')}
                    </button>
                </form>
            )}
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
