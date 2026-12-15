import { passwordPolicyError } from '@/auth/passwordPolicy';
import { useState } from 'react';
import logger from '@/utils/logger';
import { useTranslation } from 'react-i18next';
import { useNavigate, Link } from 'react-router-dom';
import { registerClinic } from '../api';
import AuthLayout from '@/components/auth/AuthLayout';
import { Button } from '@/shared/ui';
import { Building2, User, Lock, AlertCircle, Phone, Eye, EyeOff } from 'lucide-react';

const inputBaseClass = 'w-full rounded-control border border-border bg-input py-2.5 text-sm text-text-primary placeholder:text-text-muted outline-none transition-colors focus:border-primary focus:ring-2 focus:ring-primary/20';

const RegisterClinic = ({ isDarkMode: _isDarkMode }) => {
    const { t } = useTranslation();
    const [formData, setFormData] = useState({
        clinic_name: '',
        admin_username: '',
        admin_email: '',
        admin_password: '',
        confirm_password: '',
        contact_phone: ''
    });
    const [showPassword, setShowPassword] = useState(false);
    const [error, setError] = useState('');
    const [loading, setLoading] = useState(false);
    const navigate = useNavigate();

    const handleChange = (e) => {
        setFormData({ ...formData, [e.target.name]: e.target.value });
    };

    const handleSubmit = async (e) => {
        e.preventDefault();
        setError('');
        // Frontend validations
        if (!formData.clinic_name.trim() || formData.clinic_name.trim().length < 2) {
            setError(t('auth.register.errors.clinic_name_short'));
            return;
        }
        if (!formData.admin_email.includes('@') || !formData.admin_email.includes('.')) {
            setError(t('auth.register.errors.invalid_email'));
            return;
        }
        if (!formData.admin_username.trim() || formData.admin_username.trim().length < 3) {
            setError(t('auth.register.errors.username_short'));
            return;
        }
        if (!formData.contact_phone.trim()) {
            setError(t('auth.register.errors.phone_required'));
            return;
        }
        if (formData.contact_phone.trim().length < 5) {
            setError(t('auth.register.errors.phone_short'));
            return;
        }
        const policyError = passwordPolicyError(formData.admin_password, formData.admin_username);
        if (policyError) {
            setError(t(`auth.register.errors.${policyError}`));
            return;
        }
        if (formData.admin_password !== formData.confirm_password) {
            setError(t('auth.register.errors.password_mismatch'));
            return;
        }
        setLoading(true);
        try {
            const data = new FormData();
            data.append('clinic_name', formData.clinic_name.trim());
            data.append('admin_username', formData.admin_username.trim());
            data.append('admin_email', formData.admin_email.trim().toLowerCase());
            data.append('admin_password', formData.admin_password);
            data.append('contact_phone', formData.contact_phone.trim());
            await registerClinic(data);
            navigate('/login', { state: { message: t('auth.register.success') } });
        } catch (err) {
            logger.error(err);
            const serverDetail = err.response?.data?.detail;

            if (serverDetail) {
                if (typeof serverDetail === 'string') {
                    setError(serverDetail);
                } else if (Array.isArray(serverDetail)) {
                    const messages = serverDetail.map(d => d.msg || d.message || JSON.stringify(d)).join(' | ');
                    setError(messages);
                } else if (typeof serverDetail === 'object') {
                    setError(JSON.stringify(serverDetail));
                } else {
                    setError(t('auth.register.errors.generic'));
                }
            } else if (err.code === 'ERR_NETWORK' || !err.response) {
                setError(t('auth.register.errors.connection'));
            } else {
                setError(t('auth.register.errors.generic'));
            }
        } finally {
            setLoading(false);
        }
    };

    return (
        <AuthLayout
            title={t('auth.register.title')}
            subtitle={t('auth.register.subtitle')}
            footer={
                <div className="text-center">
                    <Link to="/login" className="text-sm font-medium text-primary-700 hover:underline dark:text-primary-300">
                        {t('auth.register.login_link')}
                    </Link>
                </div>
            }
        >
            {error && (
                <div role="alert" className="mb-5 flex items-center gap-2.5 rounded-control border border-red-200 bg-red-50 px-3.5 py-3 text-sm font-medium text-red-700 dark:border-red-800 dark:bg-red-950/60 dark:text-red-200">
                    <AlertCircle size={18} className="shrink-0" aria-hidden="true" />
                    <span>{error}</span>
                </div>
            )}
            <form onSubmit={handleSubmit} className="space-y-4">
                <div className="space-y-1.5">
                    <label className="block text-sm font-medium text-text-primary">{t('auth.register.clinic_name')}</label>
                    <div className="relative">
                        <Building2 className="pointer-events-none absolute end-3 top-1/2 h-4 w-4 -translate-y-1/2 text-text-muted" aria-hidden="true" />
                        <input
                            type="text"
                            name="clinic_name"
                            required
                            value={formData.clinic_name}
                            onChange={handleChange}
                            className={`${inputBaseClass} pe-9 ps-3.5`}
                            placeholder={t('auth.register.clinic_name_placeholder')}
                        />
                    </div>
                </div>
                <div className="space-y-1.5">
                    <label className="block text-sm font-medium text-text-primary">{t('auth.register.contact_phone')}</label>
                    <div className="relative">
                        <Phone className="pointer-events-none absolute end-3 top-1/2 h-4 w-4 -translate-y-1/2 text-text-muted" aria-hidden="true" />
                        <input
                            type="tel"
                            name="contact_phone"
                            required
                            value={formData.contact_phone}
                            onChange={handleChange}
                            className={`${inputBaseClass} pe-9 ps-3.5 tabular-nums`}
                            placeholder={t('auth.register.contact_phone_placeholder')}
                            dir="ltr"
                        />
                    </div>
                </div>
                <div className="space-y-1.5">
                    <label className="block text-sm font-medium text-text-primary">{t('auth.register.email')}</label>
                    <input
                        type="email"
                        name="admin_email"
                        required
                        value={formData.admin_email}
                        onChange={handleChange}
                        className={`${inputBaseClass} px-3.5`}
                        placeholder="example@email.com"
                        dir="ltr"
                    />
                    <p className="text-xs text-text-muted">{t('auth.register.email_hint')}</p>
                </div>
                <div className="space-y-1.5">
                    <label className="block text-sm font-medium text-text-primary">{t('auth.register.username')}</label>
                    <div className="relative">
                        <User className="pointer-events-none absolute end-3 top-1/2 h-4 w-4 -translate-y-1/2 text-text-muted" aria-hidden="true" />
                        <input
                            type="text"
                            name="admin_username"
                            required
                            value={formData.admin_username}
                            onChange={handleChange}
                            className={`${inputBaseClass} pe-9 ps-3.5`}
                            placeholder={t('auth.register.username_placeholder')}
                        />
                    </div>
                </div>
                <div className="space-y-1.5">
                    <label className="block text-sm font-medium text-text-primary">{t('auth.register.password')}</label>
                    <div className="relative">
                        <Lock className="pointer-events-none absolute end-3 top-1/2 h-4 w-4 -translate-y-1/2 text-text-muted" aria-hidden="true" />
                        <input
                            type={showPassword ? "text" : "password"}
                            name="admin_password"
                            required
                            value={formData.admin_password}
                            onChange={handleChange}
                            className={`${inputBaseClass} pe-9 ps-12`}
                            placeholder="••••••••"
                        />
                        <button
                            type="button"
                            aria-label={t(showPassword ? 'auth.hide_password' : 'auth.show_password')}
                            aria-pressed={showPassword}
                            onClick={() => setShowPassword(!showPassword)}
                            className="absolute start-1 top-1/2 flex h-9 w-9 -translate-y-1/2 items-center justify-center rounded-control text-text-secondary hover:bg-surface-hover hover:text-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
                        >
                            {showPassword ? <EyeOff size={18} aria-hidden="true" /> : <Eye size={18} aria-hidden="true" />}
                        </button>
                    </div>
                </div>
                <div className="space-y-1.5">
                    <label className="block text-sm font-medium text-text-primary">{t('auth.register.confirm_password')}</label>
                    <div className="relative">
                        <Lock className="pointer-events-none absolute end-3 top-1/2 h-4 w-4 -translate-y-1/2 text-text-muted" aria-hidden="true" />
                        <input
                            type={showPassword ? "text" : "password"}
                            name="confirm_password"
                            required
                            value={formData.confirm_password}
                            onChange={handleChange}
                            className={`${inputBaseClass} pe-9 ps-3.5`}
                            placeholder="••••••••"
                        />
                    </div>
                </div>
                <div className="flex items-start gap-2.5 pt-1">
                    <input
                        type="checkbox"
                        required
                        id="terms"
                        className="mt-0.5 h-4 w-4 shrink-0 cursor-pointer rounded accent-primary-700 dark:accent-primary-400 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
                    />
                    <label htmlFor="terms" className="cursor-pointer select-none text-xs leading-relaxed text-text-secondary">
                        {t('auth.register.agree_pre')}{' '}
                        <Link to="/terms" className="font-semibold text-primary-700 hover:underline dark:text-primary-300" target="_blank">
                            {t('auth.register.agree_terms')}
                        </Link>{' '}
                        {t('auth.register.agree_and')}{' '}
                        <Link to="/privacy" className="font-semibold text-primary-700 hover:underline dark:text-primary-300" target="_blank">
                            {t('auth.register.agree_privacy')}
                        </Link>{' '}
                        {t('auth.register.agree_post')}
                    </label>
                </div>
                <Button
                    type="submit"
                    variant="primary"
                    isLoading={loading}
                    className="w-full"
                >
                    {loading ? t('auth.register.submitting') : t('auth.register.submit')}
                </Button>
            </form>
        </AuthLayout>
    );
};

export default RegisterClinic;

