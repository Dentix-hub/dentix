import { passwordPolicyError } from '@/auth/passwordPolicy';
import { Save } from 'lucide-react';
import * as api from '@/api';
import { useTranslation } from 'react-i18next';
import { Button } from '@/shared/ui';

const GeneralSettings = ({ currentUser, loadUserInfo, setMessage }) => {
    const { t } = useTranslation();

    return (
        <form onSubmit={async (e) => {
            e.preventDefault();
            const elements = e.currentTarget.elements;
            const usernameForPolicy = currentUser?.username || elements.username?.value || '';
            const newEmail = elements.email.value;
            const currentPassword = elements.current_password.value;
            const newPassword = elements.password.value;
            if (newPassword) {
                if (!currentPassword) {
                    setMessage({ type: 'error', text: t('settings.general.current_password_required') });
                    return;
                }
                const policyError = passwordPolicyError(newPassword, usernameForPolicy);
                if (policyError) {
                    setMessage({ type: 'error', text: t(`auth.register.errors.${policyError}`) });
                    return;
                }
            }
            try {
                await api.updateProfile({
                    email: newEmail.trim() || null,
                    password: newPassword || undefined,
                    ...(newPassword ? { current_password: currentPassword } : {}),
                });
                setMessage({ type: 'success', text: t('settings.general.success') });
                loadUserInfo();
                elements.current_password.value = '';
                elements.password.value = '';
            } catch (err) {
                setMessage({ type: 'error', text: err.response?.data?.detail || t('settings.general.error') });
            }
        }} className="max-w-2xl space-y-5">
            <div className="space-y-1.5">
                <label htmlFor="general-username" className="block text-sm font-bold text-text-secondary">{t('settings.general.username')}</label>
                <input
                    id="general-username"
                    name="username"
                    key={`username-${currentUser?.id || 'loading'}`}
                    defaultValue={currentUser?.username}
                    readOnly
                    disabled
                    className="w-full cursor-not-allowed rounded-control border border-border bg-surface-subtle px-4 py-3 font-bold text-text-muted outline-none"
                />
            </div>
            <div className="space-y-1.5">
                <label htmlFor="general-email" className="block text-sm font-bold text-text-secondary">{t('settings.general.email')}</label>
                <input
                    id="general-email"
                    name="email"
                    type="email"
                    key={`email-${currentUser?.id || 'loading'}`}
                    defaultValue={currentUser?.email || ''}
                    className="w-full rounded-control border border-border bg-surface px-4 py-3 font-bold text-text-primary outline-none transition-colors focus:border-primary focus:ring-2 focus:ring-primary/20"
                    dir="ltr"
                />
            </div>
            <div className="space-y-1.5">
                <label htmlFor="general-current-password" className="block text-sm font-bold text-text-secondary">{t('settings.general.current_password')}</label>
                <input
                    id="general-current-password"
                    name="current_password"
                    type="password"
                    autoComplete="current-password"
                    placeholder="••••••••"
                    className="w-full rounded-control border border-border bg-surface px-4 py-3 font-bold text-text-primary outline-none transition-colors focus:border-primary focus:ring-2 focus:ring-primary/20"
                />
                <p className="text-xs text-text-muted">{t('settings.general.current_password_hint')}</p>
            </div>
            <div className="space-y-1.5">
                <label htmlFor="general-new-password" className="block text-sm font-bold text-text-secondary">{t('settings.general.new_password')}</label>
                <input
                    id="general-new-password"
                    name="password"
                    type="password"
                    autoComplete="new-password"
                    placeholder="••••••••"
                    className="w-full rounded-control border border-border bg-surface px-4 py-3 font-bold text-text-primary outline-none transition-colors focus:border-primary focus:ring-2 focus:ring-primary/20"
                />
                <p className="text-xs text-text-muted">{t('settings.general.password_hint')}</p>
            </div>
            <div className="pt-2">
                <Button type="submit" variant="primary" icon={Save} className="px-6 py-2.5">
                    {t('settings.general.save')}
                </Button>
            </div>
        </form>
    );
};

export default GeneralSettings;
